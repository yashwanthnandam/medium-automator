"""Drives Medium's editor via Playwright: new story creation, block insertion, publish flow.

Interaction strategy: keyboard/mouse-driven, mirroring a real user, rather than direct
DOM manipulation -- Medium's React-based editor can silently discard externally-set
DOM state on its next re-render (no synthetic events fired), so typing/clicking is the
most change-resistant approach available. Every raw selector lives in selectors.py.

Three small helpers carry most of the repetition: :meth:`~MediumPublisher._type` and
:meth:`~MediumPublisher._press` for input, and :meth:`~MediumPublisher._find` /
:meth:`~MediumPublisher._find_optional` for elements that must exist versus ones that
legitimately may not.
"""

from __future__ import annotations

import re
from pathlib import Path
from types import TracebackType

from playwright.sync_api import Locator, Page, sync_playwright
from playwright.sync_api import TimeoutError as PlaywrightTimeoutError

from publisher import selectors
from publisher.config import Settings
from publisher.login import SessionExpiredError, load_storage_state, require_valid_session
from publisher.logger import get_logger
from publisher.models import (
    Article,
    BlockquoteBlock,
    BlockType,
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
from publisher.retry import RetryConfig, RetryExhaustedError, call_with_retry
from publisher.utils import (
    STEALTH_INIT_SCRIPT,
    browser_launch_kwargs,
    human_pause,
    random_delay_ms,
    timestamp_for_filename,
)

logger = get_logger("medium")

_PUBLISHED_URL_RE = re.compile(r"^https://medium\.com/(@[^/]+|[^/]+)/[^/]+-[0-9a-f]+$")
_EDITOR_URL_RE = re.compile(r".*/(new-story|p/[^/]+/edit)")

_BULLET_MARKER = "* "
_NUMBERED_MARKER = "1. "
_DIVIDER_SHORTCUT = "---"


class MediumPublisher:
    """Owns a single Playwright browser session and drives Medium's editor through it."""

    def __init__(self, settings: Settings, headless: bool | None = None) -> None:
        self.settings = settings
        self._headless = settings.browser.headless if headless is None else headless
        self._playwright = None
        self._browser = None
        self._context = None
        self.page: Page | None = None
        self._retry_config = RetryConfig(**settings.retry.model_dump())
        self._block_handlers = {
            BlockType.HEADING: self._insert_heading,
            BlockType.PARAGRAPH: self._insert_paragraph,
            BlockType.BULLET_LIST: self._insert_list,
            BlockType.NUMBERED_LIST: self._insert_list,
            BlockType.BLOCKQUOTE: self._insert_blockquote,
            BlockType.CODE_BLOCK: self._insert_code_block,
            BlockType.DIVIDER: self._insert_divider,
            BlockType.IMAGE: self._insert_image,
        }

    # -- lifecycle -------------------------------------------------------------------

    def __enter__(self) -> "MediumPublisher":
        storage_state = load_storage_state(self.settings)
        if storage_state is None:
            raise SessionExpiredError("No saved session found. Run: python -m publisher.app login")

        try:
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
        except BaseException:
            # __exit__ is never called when __enter__ raises, so a browser or Playwright
            # process started before the failure would be left running otherwise.
            self._shutdown()
            raise
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self._shutdown()

    def _shutdown(self) -> None:
        """Tear down whatever was started, in order, without letting one failure
        strand the rest (a context that won't close used to leak the whole browser)."""
        for name, close in (
            ("context", getattr(self._context, "close", None)),
            ("browser", getattr(self._browser, "close", None)),
            ("playwright", getattr(self._playwright, "stop", None)),
        ):
            if close is None:
                continue
            try:
                close()
            except Exception as exc:  # noqa: BLE001 - best-effort cleanup
                logger.warning("Could not close the %s cleanly: %s", name, exc)
        self._context = self._browser = self._playwright = None
        self.page = None

    # -- page access / input ----------------------------------------------------------

    @property
    def _page(self) -> Page:
        """The live page, or a clear error instead of an AssertionError from deep in a
        block handler. Only ``None`` outside the ``with`` block."""
        if self.page is None:
            raise RuntimeError("No browser page; use MediumPublisher as a context manager.")
        return self.page

    def _type(self, text: str) -> None:
        self._page.keyboard.type(text, delay=random_delay_ms(self.settings.pacing.type_delay_ms))

    def _press(self, *keys: str) -> None:
        for key in keys:
            self._page.keyboard.press(key)

    def _find(self, group: selectors.SelectorGroup, timeout: int | None = None) -> Locator:
        """Resolve a required element, defaulting to the standard element timeout."""
        return selectors.resolve(
            self._page, group, timeout=timeout or self.settings.timeouts.element_ms
        )

    def _find_optional(self, group: selectors.SelectorGroup) -> Locator | None:
        """Resolve an element that legitimately may not exist, on the shorter
        ``optional_element_ms`` budget. Returns None instead of raising."""
        try:
            return self._find(group, timeout=self.settings.timeouts.optional_element_ms)
        except selectors.SelectorResolutionError:
            return None

    # -- session -------------------------------------------------------------------

    def ensure_session_valid(self) -> None:
        require_valid_session(self._page, timeout=self.settings.timeouts.element_ms)

    # -- story lifecycle -------------------------------------------------------------

    def new_story(self) -> None:
        logger.info("Opening Medium...")
        self.ensure_session_valid()
        logger.info("Creating new story...")
        self._find(selectors.NEW_STORY_BUTTON).click()
        self._page.wait_for_url(_EDITOR_URL_RE, timeout=self.settings.timeouts.navigation_ms)
        self._find(selectors.EDITOR_ROOT, timeout=self.settings.timeouts.navigation_ms)
        self._find(selectors.TITLE_FIELD).click()

    def enter_title(self, title: str) -> None:
        logger.info("Entering title...")
        self._type(title)
        self._press("Enter")

    def enter_subtitle(self, subtitle: str | None) -> None:
        if not subtitle:
            return
        subtitle_field = self._find_optional(selectors.SUBTITLE_FIELD)
        if subtitle_field is None:
            logger.warning(
                "No dedicated subtitle field found; rendering subtitle as an italic first paragraph."
            )
            self._type_inline_runs([InlineRun(text=subtitle, italic=True)])
        else:
            subtitle_field.click()
            self._type(subtitle)
            logger.info("Entered subtitle via dedicated field.")
        self._press("Enter")

    # -- block dispatch --------------------------------------------------------------

    def insert_block(self, block: ContentBlock) -> None:
        self._block_handlers[block.type](block)

    def insert_blocks(self, blocks: list[ContentBlock]) -> None:
        for index, block in enumerate(blocks, start=1):
            logger.info("Inserting block %d/%d (%s)...", index, len(blocks), block.type.value)
            self.insert_block(block)
            if index < len(blocks):
                human_pause(self.settings.pacing.block_pause_s)

    # -- inline text / formatting ------------------------------------------------------

    def _type_inline_runs(self, runs: list[InlineRun]) -> int:
        """Type a block's runs, applying each run's formatting immediately after it.

        A run's text is split on any embedded newline and typed one segment at a time:
        ``page.keyboard.type()`` sends a literal "\n" as an Enter keypress, which would
        end the block mid-sentence. The parser normalizes source wrapping away already,
        so this is the belt-and-braces half of that fix -- and it is what makes an
        explicit <br> hard break (a lone "\n" run) come out as Shift+Enter.

        Returns the number of characters now sitting on the current line, so a caller
        that has to select what it just typed (a heading, a quote's first line) counts
        what actually landed rather than re-deriving it from the model -- those differ
        whenever a link falls back to appending its URL as visible text.
        """
        typed_on_line = 0
        for run in runs:
            for index, segment in enumerate(run.text.split("\n")):
                if index > 0:
                    self._press("Shift+Enter")
                    typed_on_line = 0
                if not segment:
                    continue
                self._type(segment)
                typed_on_line += len(segment) + self._apply_run_formatting(run, segment)
        return typed_on_line

    def _select_previous(self, length: int) -> None:
        """Select the ``length`` characters just typed, leaving the caret at their end."""
        self._press(*["Shift+ArrowLeft"] * length)

    def _apply_run_formatting(self, run: InlineRun, text: str) -> int:
        """Apply one run's formatting to the text just typed. Returns the number of
        *extra* characters it typed on top of it (only ever the link fallback's URL)."""
        if run.bold or run.italic:
            toggles = [key for key, on in (("b", run.bold), ("i", run.italic)) if on]
            toggles = [f"ControlOrMeta+{key}" for key in toggles]
            self._select_previous(len(text))
            self._press(*toggles)
            self._press("ArrowRight")
            # Collapsing the selection can leave the *typing caret* still in the format
            # just applied (bold/italic otherwise "leaks" into every run typed afterward
            # for the rest of the document) -- toggle back off.
            self._press(*toggles)

        if run.link_href and not self._apply_link(len(text), run.link_href):
            # Better a visible URL the reader can copy than a href silently discarded.
            fallback = f" ({run.link_href})"
            self._type(fallback)
            return len(fallback)
        return 0

    def _apply_link(self, length: int, href: str) -> bool:
        """Turn the ``length`` characters just typed into a link via Ctrl/Cmd+K.

        Nothing is typed until the popup's URL field is confirmed *visible*: typing a
        URL blindly while a selection was active is what corrupted unrelated fields in
        earlier testing. The applied link is then verified in the DOM before being
        reported as successful, so a silent no-op falls back to plain text instead of
        being mistaken for a working link. Returns True only when the link landed.
        """
        already_linked = selectors.link_locator(self._page, href).count()

        self._select_previous(length)
        self._press("ControlOrMeta+k")
        link_input = self._find_optional(selectors.LINK_INPUT)
        if link_input is None:
            logger.warning("Link popup did not open; keeping %r as plain text.", href)
            self._press("Escape", "ArrowRight")
            return False

        link_input.fill(href)
        self._press("Enter")
        applied = self._wait_for_count_increase(
            selectors.link_css(href), already_linked, self.settings.timeouts.link_popup_ms
        )
        if not applied:
            logger.warning(
                "Link popup accepted %r but no matching anchor appeared; keeping it as "
                "plain text.",
                href,
            )
        self._press("ArrowRight")
        return applied

    # -- page state ---------------------------------------------------------------------

    def _wait_for_count_increase(self, css: str, baseline: int, timeout: int) -> bool:
        """Wait for more elements matching ``css`` than ``baseline``.

        Counting rather than checking existence matters because an earlier block of the
        same kind is usually already on the page.
        """
        try:
            self._page.wait_for_function(
                "([css, before]) => document.querySelectorAll(css).length > before",
                arg=[css, baseline],
                timeout=timeout,
            )
            return True
        except PlaywrightTimeoutError:
            return False

    def _caret_inside(self, container_css: str) -> bool:
        """True when the caret currently sits inside an element matching ``container_css``.

        Read-only DOM inspection (never mutation), used to check what Medium's editor
        actually did rather than assuming a keypress had the intended effect.
        """
        return bool(
            self._page.evaluate(
                """(css) => {
                    const sel = window.getSelection();
                    if (!sel || sel.rangeCount === 0) return false;
                    let node = sel.getRangeAt(0).startContainer;
                    if (node.nodeType === Node.TEXT_NODE) node = node.parentElement;
                    return !!(node && node.closest(css));
                }""",
                container_css,
            )
        )

    def _exit_container(self, container_css: str, escape_keys: tuple[str, ...]) -> None:
        """Get the caret out of a list/quote/heading before the next block is typed.

        Each container exits differently (an empty list item takes a Backspace, an empty
        quote line takes a second Enter), so the caller passes the sequence to try; each
        key is only sent while the caret is still inside ``container_css``. Without this,
        a following paragraph is silently absorbed into the previous block -- the single
        biggest source of mangled published output.
        """
        for key in escape_keys:
            if not self._caret_inside(container_css):
                return
            self._press(key)
        if self._caret_inside(container_css):
            logger.warning(
                "Caret is still inside <%s> after trying %s; the next block may inherit "
                "its formatting.",
                container_css,
                " then ".join(escape_keys),
            )

    # -- block insertion --------------------------------------------------------------

    def _insert_heading(self, block: HeadingBlock) -> None:
        """Type the text as a normal paragraph, select it, then apply the heading via
        the selection toolbar's h3/h4 button -- typed '## '/'### ' shortcuts don't
        auto-convert on this editor (confirmed live: they show up as literal text).

        The text goes through the same inline pipeline as body copy, so a heading's own
        bold/italic survives instead of being flattened out on the way in.
        """
        typed = self._type_inline_runs(block.runs)
        if not typed:
            logger.warning("Skipping an empty heading.")
            return
        self._select_previous(typed)
        toolbar = selectors.TOOLBAR_H3 if block.level == 1 else selectors.TOOLBAR_H4
        self._find(toolbar).click()
        self._press("ArrowRight", "Enter")
        self._exit_container(selectors.HEADING_CONTAINER, ("Enter",))

    def _insert_paragraph(self, block: ParagraphBlock) -> None:
        self._type_inline_runs(block.runs)
        self._press("Enter")

    def _insert_list(self, block: BulletListBlock | NumberedListBlock) -> None:
        """'* '/'1. ' reliably converts to a real <li> on this editor (confirmed live).

        Only the first marker is typed: the editor continues the list itself on each
        Enter. The list is then explicitly exited (verified, not assumed) so the next
        block doesn't become another bullet.
        """
        ordered = block.type is BlockType.NUMBERED_LIST
        if not block.items:
            logger.warning("Skipping an empty %s list.", "numbered" if ordered else "bullet")
            return

        self._type(_NUMBERED_MARKER if ordered else _BULLET_MARKER)
        for index, item_runs in enumerate(block.items):
            self._type_inline_runs(item_runs)
            if index < len(block.items) - 1:
                self._press("Enter")
        self._press("Enter")
        self._exit_container(selectors.LIST_ITEM_CONTAINER, ("Backspace", "Enter"))

    def _insert_blockquote(self, block: BlockquoteBlock) -> None:
        """Apply the quote *once*, to the first line, then continue inside it.

        The toolbar button is ``cycle-quote``: it rotates a block through Medium's quote
        styles rather than setting one. Clicking it per line (as this used to) therefore
        pushed every line after the first -- already a quote, because Enter continues the
        block -- on to the *next* style instead. So the quote is applied a single time and
        the remaining lines are added as soft breaks within it, then the quote is
        explicitly exited so the following paragraph isn't swallowed by it.
        """
        if not block.lines:
            return

        first, *rest = block.lines
        typed = self._type_inline_runs(first)
        if not typed:
            logger.warning("Skipping a blockquote whose first line is empty.")
            return
        self._select_previous(typed)
        self._find(selectors.TOOLBAR_QUOTE).click()
        self._press("ArrowRight")

        for line_runs in rest:
            self._press("Shift+Enter")
            self._type_inline_runs(line_runs)

        self._press("Enter")
        self._exit_container(selectors.BLOCKQUOTE_CONTAINER, ("Enter", "Backspace"))

    def _insert_code_block(self, block: CodeBlock) -> None:
        """No ```-style shortcut or menu on this editor converts to a real code block
        (confirmed live) -- insert as a plain paragraph instead."""
        if block.language:
            logger.warning(
                "Dropping code language %r -- Medium's editor has no language picker.",
                block.language,
            )
        for index, line in enumerate(lines := block.code.split("\n")):
            self._type(line)
            if index < len(lines) - 1:
                self._press("Shift+Enter")
        self._press("Enter")

    def _insert_divider(self, block: DividerBlock) -> None:
        """The --- shortcut is the only known way to insert a real divider on this
        editor; skip with a warning if it doesn't convert rather than leave literal
        '---' text or a raw <hr> attempt sitting half-applied."""
        if not self._probe_shortcut(_DIVIDER_SHORTCUT, selectors.HORIZONTAL_RULE):
            logger.warning("Divider shortcut did not convert on this editor; skipping it.")

    def _probe_shortcut(self, shortcut_text: str, resulting_css: str) -> bool:
        """Type a markdown-shortcut prefix and report whether Medium's autoformat fired.

        On failure the typed text is undone, leaving the caller on a clean, empty line.
        The count is re-checked once before backspacing: a conversion that merely landed
        slower than ``probe_ms`` would otherwise have its replacement block deleted along
        with the shortcut, eating real content.
        """
        before = self._page.locator(resulting_css).count()
        self._type(shortcut_text)
        self._press("Enter")

        if self._wait_for_count_increase(
            resulting_css, before, self.settings.timeouts.probe_ms
        ):
            return True
        if self._page.locator(resulting_css).count() > before:
            logger.info("Shortcut %r converted just after the probe window.", shortcut_text)
            return True

        self._press(*["Backspace"] * (len(shortcut_text) + 1))
        return False

    def _insert_image(self, block: ImageBlock) -> None:
        """Upload by setting the file on the editor's own hidden <input type="file">.

        The insert ("+") menu route can't be driven here: its popup is hidden by CSS
        (``visibility: hidden; opacity: 0``) until an ``is-active`` class is added by an
        interaction that click(), hover(), and a stepped mouse move all failed to trigger
        under automation. Playwright's ``set_input_files`` deliberately works on hidden
        inputs, so it reaches the same upload the menu would have opened without needing
        the popup at all. The menu is still tried as a fallback in case Medium ever
        stops rendering that input up front, and an image that can't be uploaded is
        skipped with debug artifacts rather than failing the whole article.
        """
        logger.info("Uploading image %s...", block.source_path.name)

        if not self._set_image_file(block):
            self._skip_image(block, "could not start the upload")
            return

        try:
            call_with_retry(
                self._wait_for_image_upload,
                config=self._retry_config,
                exceptions=(PlaywrightTimeoutError,),
                op_name="wait_for_image_upload",
            )
        except RetryExhaustedError as exc:
            self._skip_image(block, f"the upload never completed ({exc})")
            return

        if block.caption:
            caption_field = self._find_optional(selectors.CAPTION_FIELD)
            if caption_field is None:
                logger.warning("No caption field found; caption %r was not applied.", block.caption)
            else:
                caption_field.click()
                self._type(block.caption)

        self._press("ArrowDown", "Enter")

    def _skip_image(self, block: ImageBlock, reason: str) -> None:
        screenshot, html = self.capture_failure_artifacts(f"image-{block.source_path.stem}")
        logger.warning(
            "Skipping image %s -- %s. Debug artifacts: %s, %s",
            block.source_path.name,
            reason,
            screenshot,
            html,
        )

    def _set_image_file(self, block: ImageBlock) -> bool:
        """Hand the file to the editor. Returns False if neither route was available."""
        try:
            # Not self._find(): that waits for "visible", and the whole point of this
            # route is that the input is deliberately hidden. Wait for "attached".
            file_input = self._page.locator(selectors.FILE_INPUT.primary).first
            file_input.wait_for(state="attached", timeout=self.settings.timeouts.element_ms)
            file_input.set_input_files(str(block.source_path))
            return True
        except PlaywrightTimeoutError:
            logger.warning(
                "No upload input present; falling back to the insert menu for %s.",
                block.source_path.name,
            )

        try:
            self._find(selectors.INSERT_MENU_BUTTON).click()
            with self._page.expect_file_chooser(
                timeout=self.settings.timeouts.element_ms
            ) as chooser:
                self._find(selectors.INSERT_MENU_IMAGE_ITEM).click()
            chooser.value.set_files(str(block.source_path))
            return True
        except (selectors.SelectorResolutionError, PlaywrightTimeoutError) as exc:
            logger.warning("Insert-menu fallback also failed for %s: %s", block.source_path.name, exc)
            return False

    def _wait_for_image_upload(self) -> None:
        self._page.wait_for_function(
            """(css) => {
                const imgs = document.querySelectorAll(css);
                const img = imgs[imgs.length - 1];
                return !!(img && img.src && !img.src.startsWith('blob:') && img.complete);
            }""",
            arg=selectors.FIGURE_IMAGE,
            timeout=self.settings.timeouts.upload_ms,
        )

    # -- publish / draft ---------------------------------------------------------------

    def publish_article(self, article: Article) -> str:
        self._compose(article)
        return self._confirm_publish(article)

    def save_draft(self, article: Article) -> str:
        self._compose(article)
        if self._find_optional(selectors.DRAFT_SAVED_INDICATOR) is None:
            logger.warning(
                "Could not confirm Medium's autosave indicator; draft may still have saved."
            )
        return self._page.url

    def _compose(self, article: Article) -> None:
        """Everything both publish and draft do: a new story with the article typed in."""
        self.new_story()
        self.enter_title(article.title)
        self.enter_subtitle(article.subtitle)
        self.insert_blocks(article.blocks)

    def _confirm_publish(self, article: Article) -> str:
        logger.info("Opening publish dialog...")
        self._find(selectors.PUBLISH_BUTTON).click()
        self._find(selectors.PUBLISH_DIALOG_ROOT)

        # article.tags is already capped at Medium's limit by the parser. Enter alone
        # commits a tag: an Escape in between (intended to dismiss the autocomplete
        # dropdown) is read by the dialog itself as "close me", which dropped the
        # remaining tags and left the story unpublished.
        for tag in article.tags:
            self._find(selectors.TAG_INPUT).click()
            self._type(tag)
            self._press("Enter")

        if article.canonical_url:
            self._set_canonical_url(article.canonical_url)

        logger.info("Publishing article...")
        self._find(selectors.PUBLISH_DIALOG_CONFIRM_BUTTON).click()

        url = self._published_url()
        logger.info("Done. Published: %s", url)
        return url

    def _set_canonical_url(self, canonical_url: str) -> None:
        toggle = self._find_optional(selectors.ADVANCED_SETTINGS_TOGGLE)
        if toggle is not None:
            toggle.click()
            try:
                self._find(selectors.CANONICAL_URL_INPUT).fill(canonical_url)
                return
            except selectors.SelectorResolutionError:
                pass
        logger.warning("Could not find canonical URL field; %r was not set.", canonical_url)

    def _published_url(self) -> str:
        """The story's URL: from the address bar if it settles there, else the
        confirmation toast's link."""
        try:
            self._page.wait_for_url(
                _PUBLISHED_URL_RE, timeout=self.settings.timeouts.publish_confirm_ms
            )
            return self._page.url
        except PlaywrightTimeoutError:
            link = self._find(
                selectors.PUBLISHED_URL_LINK, timeout=self.settings.timeouts.publish_confirm_ms
            )
            return link.get_attribute("href") or self._page.url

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
