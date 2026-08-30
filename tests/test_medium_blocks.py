"""Keystroke-level tests for the editor driver's block insertion.

These pin the behaviours that previously mangled published articles: a blockquote's
toolbar button being clicked once per line, blocks not being exited before the next one
started, and embedded newlines being typed as Enter presses mid-paragraph.
"""

from __future__ import annotations

import pytest

from publisher.config import Settings
from publisher.medium import MediumPublisher
from publisher.models import (
    BlockquoteBlock,
    BlockType,
    DividerBlock,
    BulletListBlock,
    HeadingBlock,
    InlineRun,
    NumberedListBlock,
    ParagraphBlock,
)
from tests.fake_page import FakePage


def _publisher(page: FakePage) -> MediumPublisher:
    """A MediumPublisher wired to a fake page, with no browser launched."""
    publisher = MediumPublisher(Settings())
    publisher.page = page
    return publisher


def _runs(*texts: str) -> list[InlineRun]:
    return [InlineRun(text=t) for t in texts]


# -- inline runs -----------------------------------------------------------------


def test_embedded_newline_is_a_soft_break_not_an_enter():
    """A "\\n" inside run text must never reach keyboard.type(), which sends it as
    Enter and would cut the paragraph in half mid-sentence."""
    page = FakePage()
    _publisher(page)._type_inline_runs([InlineRun(text="first line\nsecond line")])

    assert page.typed() == ["first line", "second line"]
    assert page.pressed() == ["Shift+Enter"]
    assert not any("\n" in typed for typed in page.typed())


def test_br_run_emits_a_single_soft_break():
    page = FakePage()
    _publisher(page)._type_inline_runs([InlineRun(text="a"), InlineRun(text="\n"), InlineRun(text="b")])

    assert page.typed() == ["a", "b"]
    assert page.pressed() == ["Shift+Enter"]


def test_bold_is_toggled_back_off_so_it_cannot_leak():
    page = FakePage()
    _publisher(page)._type_inline_runs([InlineRun(text="bold", bold=True)])

    presses = page.pressed()
    assert presses.count("Shift+ArrowLeft") == len("bold")
    # On for the selection, off again once the caret has collapsed past it.
    assert presses.count("ControlOrMeta+b") == 2
    assert presses[-1] == "ControlOrMeta+b"


def test_unapplied_link_keeps_the_url_visible_instead_of_dropping_it():
    """With no link popup available, the destination must survive as readable text."""
    page = FakePage(missing_selectors=("[data-default-value*=\"link\" i]", 'input[placeholder*="link" i]', 'input[placeholder*="url" i]'))
    _publisher(page)._type_inline_runs(
        [InlineRun(text="the docs", link_href="https://example.com/docs")]
    )

    assert "https://example.com/docs" in " ".join(page.typed())


# -- blockquote ------------------------------------------------------------------


def test_blockquote_clicks_the_cycle_button_exactly_once():
    """cycle-quote *rotates* quote styles. Clicking it per line pushed every line
    after the first on to the next style instead of quoting it."""
    page = FakePage(caret_inside_answers=[False])
    block = BlockquoteBlock(lines=[_runs("line one"), _runs("line two"), _runs("line three")])
    _publisher(page)._insert_blockquote(block)

    assert len(page.clicked()) == 1
    assert page.typed() == ["line one", "line two", "line three"]
    # Lines 2+ continue inside the same quote as soft breaks.
    assert page.pressed().count("Shift+Enter") == 2


def test_blockquote_exits_the_quote_before_the_next_block():
    """First _caret_inside says we're still in the blockquote, so an escape key fires;
    the second says we're out, so no further keys are sent."""
    page = FakePage(caret_inside_answers=[True, False])
    _publisher(page)._insert_blockquote(BlockquoteBlock(lines=[_runs("quoted")]))

    assert page.pressed().count("Enter") == 2  # end the line, then escape the quote


def test_blockquote_with_no_lines_is_a_no_op():
    page = FakePage()
    _publisher(page)._insert_blockquote(BlockquoteBlock(lines=[]))
    assert page.actions == []


# -- lists -----------------------------------------------------------------------


def test_bullet_list_types_one_marker_and_verifies_its_exit():
    page = FakePage(caret_inside_answers=[True, False])
    _publisher(page)._insert_list(BulletListBlock(items=[_runs("one"), _runs("two")]))

    assert page.typed() == ["* ", "one", "two"]
    assert "Backspace" in page.pressed()


def test_list_that_never_exits_warns_rather_than_silently_continuing(caplog):
    page = FakePage(caret_inside_answers=[True, True, True])
    with caplog.at_level("WARNING"):
        _publisher(page)._insert_list(BulletListBlock(items=[_runs("one")]))

    assert any("still inside" in record.message for record in caplog.records)


def test_empty_list_is_skipped_without_typing_a_stray_marker():
    page = FakePage()
    _publisher(page)._insert_list(BulletListBlock(items=[]))
    assert page.typed() == []


# -- heading ---------------------------------------------------------------------


def test_heading_selects_its_text_and_clicks_the_toolbar():
    page = FakePage(caret_inside_answers=[False])
    block = HeadingBlock(level=1, source_level=2, runs=_runs("A Heading"))
    _publisher(page)._insert_heading(block)

    assert page.typed() == ["A Heading"]
    assert page.pressed().count("Shift+ArrowLeft") == len("A Heading")
    assert page.clicked() == ['[data-action="h3"]']


def test_heading_level_two_uses_the_smaller_toolbar_button():
    page = FakePage(caret_inside_answers=[False])
    block = HeadingBlock(level=2, source_level=3, runs=_runs("Smaller"))
    _publisher(page)._insert_heading(block)

    assert page.clicked() == ['[data-action="h4"]']


# -- paragraph -------------------------------------------------------------------


def test_paragraph_ends_with_a_single_enter():
    page = FakePage()
    _publisher(page)._insert_paragraph(ParagraphBlock(runs=_runs("Just text.")))

    assert page.typed() == ["Just text."]
    assert page.pressed() == ["Enter"]


@pytest.mark.parametrize("block_type", list(BlockType))
def test_every_block_type_has_a_handler(block_type: BlockType):
    """insert_block indexes a dict by block.type -- an unmapped type is a KeyError at
    publish time, halfway through an article."""
    handlers = _publisher(FakePage())._block_handlers
    assert block_type in handlers, f"no handler registered for {block_type.value}"
    assert callable(handlers[block_type])


def test_numbered_list_uses_the_ordered_marker():
    """Both list types share one handler, so the marker has to come from the block."""
    page = FakePage(caret_inside_answers=[False])
    _publisher(page)._insert_list(NumberedListBlock(items=[_runs("one")]))
    assert page.typed() == ["1. ", "one"]


def test_heading_keeps_its_inline_formatting():
    """The heading text goes through the inline pipeline, so bold inside a heading is
    applied rather than flattened away on the way in."""
    page = FakePage(caret_inside_answers=[False])
    block = HeadingBlock(
        level=1,
        source_level=2,
        runs=[InlineRun(text="Plain "), InlineRun(text="bold", bold=True)],
    )
    _publisher(page)._insert_heading(block)

    assert page.typed() == ["Plain ", "bold"]
    assert "ControlOrMeta+b" in page.pressed()


def test_heading_selection_accounts_for_a_link_fallback():
    """When a link falls back to an appended URL, the heading must select what was
    actually typed -- selecting the model's length would leave the URL unconverted."""
    missing = (
        '[data-default-value*="link" i]',
        'input[placeholder*="link" i]',
        'input[placeholder*="url" i]',
    )
    page = FakePage(caret_inside_answers=[False], missing_selectors=missing)
    block = HeadingBlock(
        level=1, source_level=2, runs=[InlineRun(text="docs", link_href="https://e.com")]
    )
    _publisher(page)._insert_heading(block)

    typed_chars = sum(len(t) for t in page.typed())
    # The trailing Shift+ArrowLeft burst is the heading selection; earlier ones belong
    # to the link attempt, so compare against the run that precedes the toolbar click.
    presses_before_click = []
    for action in page.actions:
        if action[0] == "click":
            break
        presses_before_click.append(action)
    selection_burst = 0
    for action in reversed(presses_before_click):
        if action[0] == "press" and action[1] == "Shift+ArrowLeft":
            selection_burst += 1
        else:
            break
    assert selection_burst == typed_chars


def test_empty_heading_is_skipped():
    page = FakePage()
    block = HeadingBlock(level=1, source_level=2, runs=[InlineRun(text="")])
    _publisher(page)._insert_heading(block)
    assert page.clicked() == []


# -- shortcut probing ------------------------------------------------------------


def test_failed_shortcut_probe_undoes_what_it_typed():
    page = FakePage(wait_succeeds=False, selector_counts={"hr": [0, 0]})
    _publisher(page)._insert_divider(DividerBlock())
    assert page.typed() == ["---"]
    # One Backspace per typed character, plus one for the Enter.
    assert page.pressed().count("Backspace") == len("---") + 1


def test_late_shortcut_conversion_is_not_backspaced_away():
    """A conversion that lands just after the probe window used to have its replacement
    block deleted along with the shortcut, eating real content. The <hr> count reads 0
    before the wait and 1 on the re-read afterwards."""
    page = FakePage(wait_succeeds=False, selector_counts={"hr": [0, 1]})

    assert _publisher(page)._probe_shortcut("---", "hr") is True
    assert "Backspace" not in page.pressed()


# -- session teardown ------------------------------------------------------------


class _Closable:
    def __init__(self, raises: bool = False) -> None:
        self.closed = False
        self._raises = raises

    def close(self) -> None:
        self.closed = True
        if self._raises:
            raise RuntimeError("refused to close")

    stop = close


def test_shutdown_closes_everything_even_when_one_step_fails():
    """A context that wouldn't close used to strand the browser and the Playwright
    process behind it."""
    publisher = MediumPublisher(Settings())
    context, browser, playwright = _Closable(raises=True), _Closable(), _Closable()
    publisher._context, publisher._browser, publisher._playwright = context, browser, playwright

    publisher._shutdown()

    assert context.closed and browser.closed and playwright.closed
    assert publisher.page is None


def test_shutdown_is_safe_when_nothing_was_started():
    publisher = MediumPublisher(Settings())
    publisher._shutdown()
    assert publisher.page is None
