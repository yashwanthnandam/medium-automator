"""A minimal stand-in for a Playwright Page, for testing the editor driver's logic.

``medium.py``'s job is to emit the right *sequence of keystrokes and clicks* for a
block. That sequence is exactly what used to be wrong (a quote toolbar clicked once per
line, a list exited on faith), and it is testable without a browser: record what the
driver does against a fake page and assert on the transcript.

What this does NOT do is model Medium's editor. It cannot tell you a keystroke sequence
works against the real thing -- ``python -m publisher.app test`` and a live run remain
the only checks for that.
"""

from __future__ import annotations


class FakeLocator:
    def __init__(self, page: "FakePage", selector: str) -> None:
        self._page = page
        self._selector = selector

    @property
    def first(self) -> "FakeLocator":
        return self

    def wait_for(self, state: str = "visible", timeout: int | None = None) -> None:
        if self._selector in self._page.missing_selectors:
            from playwright.sync_api import TimeoutError as PlaywrightTimeoutError

            raise PlaywrightTimeoutError(f"fake: {self._selector} not present")

    def click(self) -> None:
        self._page.actions.append(("click", self._selector))

    def fill(self, value: str) -> None:
        self._page.actions.append(("fill", self._selector, value))

    def count(self) -> int:
        """A scripted count. A list value is consumed one entry per call (the last
        entry repeats), which is how a "converted just after the probe window" DOM is
        simulated: the same selector reads differently before and after the wait."""
        value = self._page.selector_counts.get(self._selector, 0)
        if isinstance(value, list):
            return value.pop(0) if len(value) > 1 else value[0]
        return value

    def set_input_files(self, files: str) -> None:
        self._page.actions.append(("set_input_files", files))


class FakeKeyboard:
    def __init__(self, page: "FakePage") -> None:
        self._page = page

    def type(self, text: str, delay: int | None = None) -> None:
        self._page.actions.append(("type", text))

    def press(self, key: str) -> None:
        self._page.actions.append(("press", key))


class FakePage:
    """Records every interaction; ``caret_inside_answers`` scripts _caret_inside()."""

    def __init__(
        self,
        caret_inside_answers: list[bool] | None = None,
        missing_selectors: tuple[str, ...] = (),
        selector_counts: dict[str, int | list[int]] | None = None,
        wait_succeeds: bool = True,
    ) -> None:
        self.actions: list[tuple] = []
        self.keyboard = FakeKeyboard(self)
        self.missing_selectors = set(missing_selectors)
        self.selector_counts: dict[str, int | list[int]] = selector_counts or {}
        self._caret_answers = list(caret_inside_answers or [])
        self.wait_succeeds = wait_succeeds
        self.url = "https://medium.com/p/abc/edit"

    def locator(self, selector: str) -> FakeLocator:
        return FakeLocator(self, selector)

    def evaluate(self, script: str, arg=None):
        # The only evaluate() the driver makes during block insertion is _caret_inside.
        return self._caret_answers.pop(0) if self._caret_answers else False

    def wait_for_function(self, script: str, arg=None, timeout: int | None = None) -> None:
        if not self.wait_succeeds:
            from playwright.sync_api import TimeoutError as PlaywrightTimeoutError

            raise PlaywrightTimeoutError("fake: condition never became true")
        return None

    # -- assertions helpers -------------------------------------------------------

    def typed(self) -> list[str]:
        return [a[1] for a in self.actions if a[0] == "type"]

    def pressed(self) -> list[str]:
        return [a[1] for a in self.actions if a[0] == "press"]

    def clicked(self) -> list[str]:
        return [a[1] for a in self.actions if a[0] == "click"]
