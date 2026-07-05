"""Drives Medium's editor via Playwright: new story creation, block insertion, publish flow.

Interaction strategy: keyboard/mouse-driven, mirroring a real user, rather than direct
DOM manipulation -- Medium's React-based editor can silently discard externally-set
DOM state on its next re-render (no synthetic events fired), so typing/clicking is the
most change-resistant approach available. Every raw selector lives in selectors.py.
"""

from __future__ import annotations

import re
from pathlib import Path
from types import TracebackType

from playwright.sync_api import Page, sync_playwright
from playwright.sync_api import TimeoutError as PlaywrightTimeoutError

from publisher import selectors
from publisher.config import Settings
from publisher.login import SessionExpiredError, load_storage_state, require_valid_session
from publisher.logger import get_logger
from publisher.models import (
    Article,
    BlockquoteBlock,
    BulletListBlock,
    CodeBlock,
    ContentBlock,
    DividerBlock,
    HeadingBlock,
    ImageBlock,
    InlineRun,
    NumberedListBlock,
    ParagraphBlock,
)
from publisher.retry import RetryConfig, call_with_retry
from publisher.utils import (
    STEALTH_INIT_SCRIPT,
    browser_launch_kwargs,
    human_pause,
    human_type_delay,
    timestamp_for_filename,
    truncate_tags,
)

logger = get_logger("medium")

_PUBLISHED_URL_RE = re.compile(r"^https://medium\.com/(@[^/]+|[^/]+)/[^/]+-[0-9a-f]+$")


class MediumPublisher:
    """Owns a single Playwright browser session and drives Medium's editor through it."""

    def __init__(self, settings: Settings, headless: bool | None = None) -> None:
        self.settings = settings
        self._headless = settings.browser.headless if headless is None else headless
        self._playwright = None
        self._browser = None
        self._context = None
        self.page: Page | None = None
        self._retry_config = RetryConfig(
            max_attempts=settings.retry.max_attempts,
            base_delay=settings.retry.base_delay,
            max_delay=settings.retry.max_delay,
            jitter=settings.retry.jitter,
        )

    def __enter__(self) -> "MediumPublisher":
        storage_state = load_storage_state(self.settings)
        if storage_state is None:
            raise SessionExpiredError("No saved session found. Run: python -m publisher.app login")

        self._playwright = sync_playwright().start()
        self._browser = self._playwright.chromium.launch(
            headless=self._headless,
            slow_mo=self.settings.browser.slow_mo_ms,
            **browser_launch_kwargs(self.settings.browser.channel),
        )
        self._context = self._browser.new_context(
            storage_state=storage_state,
            viewport={
                "width": self.settings.browser.viewport_width,
                "height": self.settings.browser.viewport_height,
            },
        )
        self._context.add_init_script(STEALTH_INIT_SCRIPT)
        self.page = self._context.new_page()
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        try:
            if self._context is not None:
                self._context.close()
            if self._browser is not None:
                self._browser.close()
        finally:
            if self._playwright is not None:
                self._playwright.stop()

    # -- session -------------------------------------------------------------------

    def ensure_session_valid(self) -> None:
        assert self.page is not None
        require_valid_session(self.page, timeout=self.settings.timeouts.element_ms)

    # -- story lifecycle -------------------------------------------------------------

    def new_story(self) -> None:
        assert self.page is not None
        page = self.page
        logger.info("Opening Medium...")
        self.ensure_session_valid()
        logger.info("Creating new story...")
        new_story_btn = selectors.resolve(
            page, selectors.NEW_STORY_BUTTON, timeout=self.settings.timeouts.element_ms
        )
        new_story_btn.click()
        page.wait_for_url(
            re.compile(r".*/(new-story|p/[^/]+/edit)"), timeout=self.settings.timeouts.navigation_ms
        )
        selectors.resolve(page, selectors.EDITOR_ROOT, timeout=self.settings.timeouts.navigation_ms)
        title_field = selectors.resolve(
            page, selectors.TITLE_FIELD, timeout=self.settings.timeouts.element_ms
        )
        title_field.click()

    def enter_title(self, title: str) -> None:
        assert self.page is not None
        logger.info("Entering title...")
        self.page.keyboard.type(title, delay=human_type_delay())
        self.page.keyboard.press("Enter")

    def enter_subtitle(self, subtitle: str | None) -> None:
        if not subtitle:
            return
        assert self.page is not None
        page = self.page
        try:
            subtitle_field = selectors.resolve(page, selectors.SUBTITLE_FIELD, timeout=2000)
            subtitle_field.click()
            page.keyboard.type(subtitle, delay=human_type_delay())
            page.keyboard.press("Enter")
            logger.info("Entered subtitle via dedicated field.")
        except selectors.SelectorResolutionError:
            logger.warning(
                "No dedicated subtitle field found; rendering subtitle as an italic first paragraph."
            )
            self._type_inline_runs([InlineRun(text=subtitle, italic=True)])
            page.keyboard.press("Enter")

    # -- block dispatch --------------------------------------------------------------

    def insert_block(self, block: ContentBlock) -> None:
        handler = {
            "heading": self._insert_heading,
            "paragraph": self._insert_paragraph,
            "bullet_list": self._insert_bullet_list,
            "numbered_list": self._insert_numbered_list,
            "blockquote": self._insert_blockquote,
            "code_block": self._insert_code_block,
            "divider": self._insert_divider,
            "image": self._insert_image,
        }[block.type.value]
        handler(block)

    def insert_blocks(self, blocks: list[ContentBlock]) -> None:
        for index, block in enumerate(blocks, start=1):
            logger.info("Inserting block %d/%d (%s)...", index, len(blocks), block.type.value)
            self.insert_block(block)
            if index < len(blocks):
                human_pause(0.5, 1.5)

    # -- inline text / formatting ------------------------------------------------------

    def _type_inline_runs(self, runs: list[InlineRun]) -> None:
        assert self.page is not None
        page = self.page
        for run in runs:
            if run.text == "\n":
                page.keyboard.press("Shift+Enter")
                continue

            page.keyboard.type(run.text, delay=human_type_delay())

            if run.link_href:
                # Ctrl+K's link popup does not reliably receive keyboard focus via
                # Playwright's synthetic input, and typing the URL while a selection
                # was active corrupted unrelated fields in testing -- until a verified
                # mechanism exists, leave the run as plain text rather than risk that.
                logger.warning(
                    "Not applying link to %r -- link insertion is not yet verified "
                    "reliable on this Medium editor; href %r was dropped.",
                    run.text,
                    run.link_href,
                )

            if run.bold or run.italic:
                for _ in range(len(run.text)):
                    page.keyboard.press("Shift+ArrowLeft")
                if run.bold:
                    page.keyboard.press("ControlOrMeta+b")
                if run.italic:
                    page.keyboard.press("ControlOrMeta+i")
                page.keyboard.press("ArrowRight")
                # Collapsing the selection can leave the *typing caret* still in the
                # format just applied (bold/italic otherwise "leaks" into every run
                # typed afterward for the rest of the document) -- toggle back off.
                if run.bold:
                    page.keyboard.press("ControlOrMeta+b")
                if run.italic:
                    page.keyboard.press("ControlOrMeta+i")

    # -- block insertion --------------------------------------------------------------

    def _insert_heading(self, block: HeadingBlock) -> None:
        """Type the text as a normal paragraph, select it, then apply the heading via
        the selection toolbar's h3/h4 button -- typed '## '/'### ' shortcuts don't
        auto-convert on this editor (confirmed live: they show up as literal text)."""
        assert self.page is not None
        page = self.page
        text = "".join(run.text for run in block.runs)
        page.keyboard.type(text, delay=human_type_delay())
        for _ in range(len(text)):
            page.keyboard.press("Shift+ArrowLeft")
        toolbar_group = selectors.TOOLBAR_H3 if block.level == 1 else selectors.TOOLBAR_H4
        selectors.resolve(page, toolbar_group, timeout=self.settings.timeouts.element_ms).click()
        page.keyboard.press("ArrowRight")
        page.keyboard.press("Enter")

    def _insert_paragraph(self, block: ParagraphBlock) -> None:
        assert self.page is not None
        self._type_inline_runs(block.runs)
        self.page.keyboard.press("Enter")

    def _insert_bullet_list(self, block: BulletListBlock) -> None:
        self._insert_list(block.items, ordered=False)

    def _insert_numbered_list(self, block: NumberedListBlock) -> None:
        self._insert_list(block.items, ordered=True)

    def _insert_list(self, items: list[list[InlineRun]], ordered: bool) -> None:
        """'* '/'1. ' reliably converts to a real <li> on this editor (confirmed live)."""
        assert self.page is not None
        page = self.page
        marker = "1. " if ordered else "* "
        page.keyboard.type(marker, delay=human_type_delay())
        for item_runs in items:
            self._type_inline_runs(item_runs)
            page.keyboard.press("Enter")
        page.keyboard.press("Backspace")

    def _insert_blockquote(self, block: BlockquoteBlock) -> None:
        """Type each line as its own paragraph, select it, then apply the quote via
        the selection toolbar's cycle-quote button -- a typed '> ' shortcut doesn't
        auto-convert on this editor (confirmed live: it shows up as literal text)."""
        assert self.page is not None
        page = self.page
        for line_runs in block.lines:
            self._type_inline_runs(line_runs)
            text_len = sum(len(run.text) for run in line_runs)
            for _ in range(text_len):
                page.keyboard.press("Shift+ArrowLeft")
            selectors.resolve(page, selectors.TOOLBAR_QUOTE, timeout=self.settings.timeouts.element_ms).click()
            page.keyboard.press("ArrowRight")
            page.keyboard.press("Enter")

    def _insert_code_block(self, block: CodeBlock) -> None:
        """No ```-style shortcut or menu on this editor converts to a real code block
        (confirmed live) -- insert as a plain paragraph instead."""
        assert self.page is not None
        page = self.page
        if block.language:
            logger.warning(
                "Dropping code language %r -- Medium's editor has no language picker.",
                block.language,
            )
        lines = block.code.split("\n")
        for index, line in enumerate(lines):
            page.keyboard.type(line, delay=human_type_delay())
            if index < len(lines) - 1:
                page.keyboard.press("Shift+Enter")
        page.keyboard.press("Enter")

    def _insert_divider(self, block: DividerBlock) -> None:
        """The --- shortcut is the only known way to insert a real divider on this
        editor; skip with a warning if it doesn't convert rather than leave literal
        '---' text or a raw <hr> attempt sitting half-applied."""
        if not self._probe_shortcut("---", "hr"):
            logger.warning("Divider shortcut did not convert on this editor; skipping it.")

    def _probe_shortcut(self, shortcut_text: str, resulting_tag_selector: str) -> bool:
        """Type a markdown-shortcut prefix and check whether Medium's autoformat kicked in.

        Compares the count of ``resulting_tag_selector`` elements before/after, rather
        than just checking for its existence, since an earlier block of the same kind
        may already be on the page. On failure, undoes the typed text, leaving the
        caller on a clean, empty line.
        """
        assert self.page is not None
        page = self.page
        before_count = page.locator(resulting_tag_selector).count()
        page.keyboard.type(shortcut_text, delay=human_type_delay())
        page.keyboard.press("Enter")
        try:
            page.wait_for_function(
                "([sel, before]) => document.querySelectorAll(sel).length > before",
                arg=[resulting_tag_selector, before_count],
                timeout=1000,
            )
            return True
        except PlaywrightTimeoutError:
            for _ in range(len(shortcut_text) + 1):
                page.keyboard.press("Backspace")
            return False

    def _insert_image(self, block: ImageBlock) -> None:
        """Known unresolved limitation: the insert-menu popup is hidden by default
        (visibility:hidden; opacity:0 in its CSS) and needs an "is-active" class that
        neither click(), hover(), nor a stepped mouse move ever triggers here, despite
        working for a real user -- see README. Skip the image with a warning."""
        assert self.page is not None
        page = self.page
        logger.info("Uploading image %s...", block.source_path.name)

        try:
            menu_btn = selectors.resolve(
                page, selectors.INSERT_MENU_BUTTON, timeout=self.settings.timeouts.element_ms
            )
            menu_btn.click()
            with page.expect_file_chooser(timeout=self.settings.timeouts.element_ms) as fc_info:
                image_item = selectors.resolve(
                    page, selectors.INSERT_MENU_IMAGE_ITEM, timeout=self.settings.timeouts.element_ms
                )
                image_item.click()
            fc_info.value.set_files(str(block.source_path))
        except (selectors.SelectorResolutionError, PlaywrightTimeoutError) as exc:
            screenshot, html = self.capture_failure_artifacts(f"image-menu-{block.source_path.stem}")
            logger.warning(
                "Could not open the image insert menu (%s); skipping %s. Debug artifacts: %s, %s",
                exc,
                block.source_path.name,
                screenshot,
                html,
            )
            return

        call_with_retry(
            self._wait_for_image_upload,
            config=self._retry_config,
            exceptions=(PlaywrightTimeoutError,),
            op_name="wait_for_image_upload",
        )

        if block.caption:
            try:
                caption_field = selectors.resolve(page, selectors.CAPTION_FIELD, timeout=3000)
                caption_field.click()
                page.keyboard.type(block.caption, delay=human_type_delay())
            except selectors.SelectorResolutionError:
                logger.warning("No caption field found; caption %r was not applied.", block.caption)

        page.keyboard.press("ArrowDown")
        page.keyboard.press("Enter")

    def _wait_for_image_upload(self) -> None:
        assert self.page is not None
        self.page.wait_for_function(
            """() => {
                const imgs = document.querySelectorAll('figure img');
                const img = imgs[imgs.length - 1];
                return !!(img && img.src && !img.src.startsWith('blob:') && img.complete);
            }""",
            timeout=self.settings.timeouts.upload_ms,
        )

    # -- publish / draft ---------------------------------------------------------------

    def publish_article(self, article: Article) -> str:
        self.new_story()
        self.enter_title(article.title)
        self.enter_subtitle(article.subtitle)
        self.insert_blocks(article.blocks)
        return self._confirm_publish(article)

    def save_draft(self, article: Article) -> str:
        assert self.page is not None
        self.new_story()
        self.enter_title(article.title)
        self.enter_subtitle(article.subtitle)
        self.insert_blocks(article.blocks)
        try:
            selectors.resolve(self.page, selectors.DRAFT_SAVED_INDICATOR, timeout=3000)
        except selectors.SelectorResolutionError:
            logger.warning(
                "Could not confirm Medium's autosave indicator; draft may still have saved."
            )
        return self.page.url

    def _confirm_publish(self, article: Article) -> str:
        assert self.page is not None
        page = self.page
        logger.info("Opening publish dialog...")
        publish_btn = selectors.resolve(
            page, selectors.PUBLISH_BUTTON, timeout=self.settings.timeouts.element_ms
        )
        publish_btn.click()
        selectors.resolve(page, selectors.PUBLISH_DIALOG_ROOT, timeout=self.settings.timeouts.element_ms)

        for tag in truncate_tags(article.tags):
            tag_input = selectors.resolve(
                page, selectors.TAG_INPUT, timeout=self.settings.timeouts.element_ms
            )
            tag_input.click()
            page.keyboard.type(tag, delay=human_type_delay())
            page.keyboard.press("Escape")
            page.keyboard.press("Enter")

        if article.canonical_url:
            try:
                toggle = selectors.resolve(page, selectors.ADVANCED_SETTINGS_TOGGLE, timeout=3000)
                toggle.click()
                canonical_input = selectors.resolve(
                    page, selectors.CANONICAL_URL_INPUT, timeout=self.settings.timeouts.element_ms
                )
                canonical_input.fill(article.canonical_url)
            except selectors.SelectorResolutionError:
                logger.warning(
                    "Could not find canonical URL field; %r was not set.", article.canonical_url
                )

        logger.info("Publishing article...")
        confirm_btn = selectors.resolve(
            page, selectors.PUBLISH_DIALOG_CONFIRM_BUTTON, timeout=self.settings.timeouts.element_ms
        )
        confirm_btn.click()

        try:
            page.wait_for_url(_PUBLISHED_URL_RE, timeout=self.settings.timeouts.publish_confirm_ms)
            url = page.url
        except PlaywrightTimeoutError:
            link = selectors.resolve(
                page, selectors.PUBLISHED_URL_LINK, timeout=self.settings.timeouts.publish_confirm_ms
            )
            url = link.get_attribute("href") or page.url

        logger.info("Done. Published: %s", url)
        return url

    # -- failure capture -----------------------------------------------------------------

    def capture_failure_artifacts(self, slug: str) -> tuple[Path, Path]:
        timestamp = timestamp_for_filename()
        screenshots_dir = self.settings.paths.screenshots_dir
        logs_dir = self.settings.paths.logs_dir
        screenshots_dir.mkdir(parents=True, exist_ok=True)
        logs_dir.mkdir(parents=True, exist_ok=True)

        screenshot_path = screenshots_dir / f"{timestamp}_{slug}.png"
        html_path = logs_dir / f"{timestamp}_{slug}.html"

        if self.page is not None:
            try:
                self.page.screenshot(path=str(screenshot_path), full_page=True)
            except Exception as exc:  # noqa: BLE001 - best-effort artifact capture
                logger.error("Could not capture failure screenshot: %s", exc)
            try:
                html_path.write_text(self.page.content(), encoding="utf-8")
            except Exception as exc:  # noqa: BLE001
                logger.error("Could not capture failure HTML dump: %s", exc)

        return screenshot_path, html_path
