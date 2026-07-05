"""Every Playwright selector used against Medium's UI, in one place.

Medium's editor is an unversioned, unofficial automation target: its DOM can change
without notice. Each :class:`SelectorGroup` below declares a primary selector plus,
where genuinely warranted, a fallback. :func:`resolve` tries them in order and logs
which one actually worked, so a warning in the logs is the signal that ``primary``
needs to be updated to match Medium's current markup.

When Medium changes its UI: run ``python -m publisher.app test`` to see which groups
fail to resolve, inspect the live page (or a saved failure screenshot/HTML dump), and
update the affected group's ``primary``/``fallbacks`` here -- nowhere else in the
codebase should contain a raw selector string.
"""

from __future__ import annotations

from typing import Union

from playwright.sync_api import Locator, Page
from playwright.sync_api import TimeoutError as PlaywrightTimeoutError
from pydantic import BaseModel, Field

from publisher.logger import get_logger

logger = get_logger("selectors")

Scope = Union[Page, Locator]

_REGISTRY: dict[str, "SelectorGroup"] = {}


class SelectorGroup(BaseModel):
    name: str
    primary: str
    fallbacks: list[str] = Field(default_factory=list)
    notes: str = ""


class SelectorResolutionError(Exception):
    """Raised when neither the primary selector nor any fallback resolved in time."""

    def __init__(self, group_name: str, tried: list[str]) -> None:
        self.group_name = group_name
        self.tried = tried
        super().__init__(f"Could not resolve selector group {group_name!r}; tried: {tried}")


def _register(group: SelectorGroup) -> SelectorGroup:
    if group.name in _REGISTRY:
        raise ValueError(f"Duplicate selector group name: {group.name!r}")
    _REGISTRY[group.name] = group
    return group


def all_groups() -> dict[str, SelectorGroup]:
    """Return every registered SelectorGroup, keyed by name. Used by test_selectors.py."""
    return dict(_REGISTRY)


def resolve(scope: Scope, group: SelectorGroup, timeout: int = 8000) -> Locator:
    """Resolve a SelectorGroup against ``scope`` (a Page or a Locator sub-scope).

    Tries ``group.primary`` first, then each fallback in order, giving each candidate
    an even share of ``timeout`` (floored at 1s so a long fallback list doesn't starve
    early candidates of a fair chance). Returns the first Locator that becomes visible.
    """
    candidates = [group.primary, *group.fallbacks]
    per_candidate_timeout = max(1000, timeout // len(candidates))
    tried: list[str] = []

    for index, selector in enumerate(candidates):
        tried.append(selector)
        locator = scope.locator(selector).first
        try:
            locator.wait_for(state="visible", timeout=per_candidate_timeout)
        except PlaywrightTimeoutError:
            continue
        if index > 0:
            logger.warning(
                "Selector group %r resolved via fallback #%d (%r) instead of its primary "
                "selector -- consider updating selectors.py.",
                group.name,
                index,
                selector,
            )
        return locator

    raise SelectorResolutionError(group.name, tried)


# --- Login / session -------------------------------------------------------------

SESSION_AVATAR = _register(
    SelectorGroup(
        name="SESSION_AVATAR",
        primary='[data-testid="headerUserIcon"]',
        fallbacks=['[data-testid="headerNotificationButton"]'],
        notes="data-testid attributes are Medium's own stable test hooks, confirmed live on 2026-07-05.",
    )
)

# --- Story creation / editor shell ------------------------------------------------

NEW_STORY_BUTTON = _register(
    SelectorGroup(
        name="NEW_STORY_BUTTON",
        primary='[data-testid="headerWriteButton"]',
        notes="Confirmed live on 2026-07-05.",
    )
)

EDITOR_ROOT = _register(
    SelectorGroup(
        name="EDITOR_ROOT",
        primary='[role="textbox"][contenteditable="true"]',
        notes="Confirmed working against a live editor session on 2026-07-05.",
    )
)

TITLE_FIELD = _register(
    SelectorGroup(
        name="TITLE_FIELD",
        primary='[data-testid="editorTitleParagraph"]',
        notes="Confirmed live on 2026-07-05.",
    )
)

SUBTITLE_FIELD = _register(
    SelectorGroup(
        name="SUBTITLE_FIELD",
        primary='[data-default-value="Subtitle" i]',
        notes=(
            "No dedicated subtitle field exists on this editor (confirmed live) -- "
            "the caller probes this briefly and falls back to an italic first "
            "paragraph rather than treating a miss here as a hard failure."
        ),
    )
)

# --- Insert ("+") menu -------------------------------------------------------------

INSERT_MENU_BUTTON = _register(
    SelectorGroup(
        name="INSERT_MENU_BUTTON",
        primary='[data-testid="editorAddButton"]',
        notes="Confirmed live on 2026-07-05.",
    )
)

INSERT_MENU_IMAGE_ITEM = _register(
    SelectorGroup(
        name="INSERT_MENU_IMAGE_ITEM",
        primary='[data-action="inline-menu-image"]',
        notes="Confirmed live on 2026-07-05.",
    )
)

CAPTION_FIELD = _register(
    SelectorGroup(
        name="CAPTION_FIELD",
        primary='figure [data-default-value="Type caption for image (optional)" i]',
        notes="Scoped under the freshly-inserted <figure>; not yet exercised live.",
    )
)

# --- Selection-triggered floating toolbar ------------------------------------------
# Appears when text is selected; typed '## '/'> ' shortcuts do NOT auto-convert on
# this editor (confirmed live on 2026-07-05), so headings/quotes are applied by
# selecting the text and clicking one of these buttons instead.

TOOLBAR_H3 = _register(
    SelectorGroup(
        name="TOOLBAR_H3",
        primary='[data-action="h3"]',
        fallbacks=[
            '[data-action-source="quote_menu"][data-action="h3"]',
        ],
        notes="Large-heading button, confirmed via live failure-HTML inspection on 2026-07-05.",
    )
)

TOOLBAR_H4 = _register(
    SelectorGroup(
        name="TOOLBAR_H4",
        primary='[data-action="h4"]',
        fallbacks=[
            '[data-action-source="quote_menu"][data-action="h4"]',
        ],
        notes="Small-heading button, confirmed via live failure-HTML inspection on 2026-07-05.",
    )
)

TOOLBAR_QUOTE = _register(
    SelectorGroup(
        name="TOOLBAR_QUOTE",
        primary='[data-action="cycle-quote"]',
        fallbacks=[
            '[data-action-source="quote_menu"][data-action="cycle-quote"]',
        ],
        notes="Blockquote button, confirmed via live failure-HTML inspection on 2026-07-05.",
    )
)

# --- Publish flow --------------------------------------------------------------

PUBLISH_BUTTON = _register(
    SelectorGroup(
        name="PUBLISH_BUTTON",
        primary='header >> role=button[name="Publish" i]',
        fallbacks=[
            "header >> text=Publish",
        ],
        notes="Scoped to the top toolbar so it can't match the dialog's own confirm button.",
    )
)

PUBLISH_DIALOG_ROOT = _register(
    SelectorGroup(
        name="PUBLISH_DIALOG_ROOT",
        primary='[role="dialog"]',
        fallbacks=[
            "[class*='publishDrawer' i]",
        ],
        notes="ARIA dialog role, else a drawer/modal class-name substring.",
    )
)

TAG_INPUT = _register(
    SelectorGroup(
        name="TAG_INPUT",
        primary='[role="dialog"] [placeholder*="topic" i]',
        fallbacks=[
            '[role="dialog"] [placeholder*="tag" i]',
        ],
        notes="Placeholder text inside the publish dialog (Medium currently labels tags as 'topics').",
    )
)

ADVANCED_SETTINGS_TOGGLE = _register(
    SelectorGroup(
        name="ADVANCED_SETTINGS_TOGGLE",
        primary='[role="dialog"] >> text=More settings',
        fallbacks=[
            '[role="dialog"] [aria-label*="settings" i]',
        ],
        notes="Text label, else a settings/gear aria-label, within the publish dialog.",
    )
)

CANONICAL_URL_INPUT = _register(
    SelectorGroup(
        name="CANONICAL_URL_INPUT",
        primary='[placeholder*="canonical" i]',
        fallbacks=[
            '[aria-label*="original" i]',
        ],
        notes="Placeholder mentioning 'canonical', else an 'originally published' aria-label.",
    )
)

PUBLISH_DIALOG_CONFIRM_BUTTON = _register(
    SelectorGroup(
        name="PUBLISH_DIALOG_CONFIRM_BUTTON",
        primary='[role="dialog"] >> role=button[name="Publish now" i]',
        fallbacks=[
            "[role='dialog'] button:last-of-type",
        ],
        notes="Text-scoped confirm button, else last button in the dialog footer (position fallback).",
    )
)

PUBLISHED_URL_LINK = _register(
    SelectorGroup(
        name="PUBLISHED_URL_LINK",
        primary="text=View story",
        fallbacks=[
            "a[href^='https://medium.com/']",
        ],
        notes="Post-publish confirmation toast link, else any medium.com anchor on the page.",
    )
)

DRAFT_SAVED_INDICATOR = _register(
    SelectorGroup(
        name="DRAFT_SAVED_INDICATOR",
        primary="text=Saved",
        fallbacks=[
            "[class*='saveStatus' i]",
        ],
        notes="Best-effort only; draft saving is Medium's autosave, this just confirms it fired.",
    )
)
