# medium-publisher

Publishes Markdown articles to [Medium](https://medium.com) by driving a real browser
with [Playwright](https://playwright.dev/python/) -- there is no official Medium API
for this, so this project automates Medium's own web editor the same way a human would:
by typing, clicking, and using Medium's own keyboard shortcuts.

Built for repeated, unattended use (hundreds/thousands of articles over time), not a
one-off script: every risky operation has an explicit wait and a fallback selector,
failures capture a screenshot + HTML dump before crashing, and a local SQLite history
prevents re-publishing unchanged content.

**This automates an undocumented, unversioned UI.** Medium can change its editor's DOM
or keyboard shortcuts at any time without notice. When that happens, `python -m
publisher.app test` will show you exactly which selector broke -- see
[Updating selectors when Medium's UI changes](#updating-selectors-when-mediums-ui-changes).

## Installation

Requires **Python 3.12+**.

```bash
cd medium-publisher
python3.12 -m venv .venv
source .venv/bin/activate        # on Windows: .venv\Scripts\activate
pip install -r requirements.txt
```

### Install Playwright's browser

Playwright needs its own downloaded browser binary (separate from the `pip install`):

```bash
playwright install chromium
```

### Configure (optional)

Copy `.env.example` to `.env` and adjust as needed -- every setting also has a default
in `config/settings.yaml` and in code, so this step is optional:

```bash
cp .env.example .env
```

Precedence, highest to lowest: CLI flags > `MEDIUM_PUBLISHER_*` environment variables >
`.env` > `config/settings.yaml` > built-in defaults.

`config/settings.yaml` is looked up in the current directory first, then next to the
installation -- so a per-project `config/settings.yaml` wins where you have one, and
running the CLI from outside the project root still picks up the shipped defaults
instead of silently dropping the whole YAML layer.

Settings are grouped into sections, each overridable via
`MEDIUM_PUBLISHER_<SECTION>__<FIELD>`:

| Section | Controls |
| --- | --- |
| `browser` | headless, viewport, Chrome channel, where the session is stored |
| `timeouts` | per-operation waits, including the short budgets for optional elements and shortcut probes |
| `pacing` | typing speed and the pauses between blocks and between articles |
| `retry` | backoff for flaky Playwright operations |
| `paths` | articles, logs, screenshots, history database |
| `generation` | `generate`'s OpenAI model and temperature |
| `importing` | `import-url`'s HTTP/render timeouts and image size cap |
| `login` | how long the sign-in window stays open, and its poll interval |
| `logging` | log rotation size and backup count |

Nothing in the code carries a tuning number of its own -- if you want slower, more
human-looking typing to avoid bot challenges, raise `pacing.type_delay_max_ms` and the
pause ranges rather than editing `medium.py`.

## Logging in

Medium doesn't have a username/password login -- it authenticates via Google OAuth or
an emailed magic link. This tool **never stores or touches credentials**. Instead:

```bash
python -m publisher.app login
```

This opens a real, visible browser window. Complete Medium's sign-in there yourself;
the command polls in the background and detects when you're done, then saves the
resulting session (cookies) to `~/.medium_publisher/storage_state.json`. Every later
command reuses that file instead of logging in again.

If a later command fails with a session-expired message, just run `login` again.

## Publishing

```bash
python -m publisher.app publish articles/article.md
```

## Draft mode

Runs through the exact same editor flow but stops before the publish dialog, relying
on Medium's own autosave:

```bash
python -m publisher.app draft articles/article.md
```

## Other commands

```bash
# Sanity-check your session and Medium's current DOM without creating a story
python -m publisher.app test

# Publish (or draft) every .md file under a folder; skips unchanged articles that
# already succeeded, retries any that previously failed, and shows a progress bar
python -m publisher.app bulk-publish articles/ --mode publish
python -m publisher.app bulk-publish articles/ --mode draft --force   # reprocess everything

# Block until a given time, then publish/draft
python -m publisher.app schedule articles/article.md --at "2026-08-01 09:00" --mode publish

# Import a web page as a local Markdown article (optionally publish/draft right away)
python -m publisher.app import-url https://example.com/some-post --draft

# Generate an article from a topic with OpenAI, then publish/draft it (prompts for
# confirmation before it goes live -- pass --yes to skip that and fully automate it)
python -m publisher.app generate "why code review matters" --tags engineering,culture
python -m publisher.app generate "a topic" --mode draft --yes

# Review recent publish/draft attempts
python -m publisher.app history --limit 20
python -m publisher.app history --status failed
```

Run `python -m publisher.app --help` or `python -m publisher.app <command> --help` for
the full flag list (`--force`, `--headless/--no-headless`, etc.).

### Writing an article

`articles/article.md` is a working sample that exercises every supported Markdown
construct (headings, flat and nested lists, blockquotes, code blocks, bold/italic/inline
code/links, a hard-wrapped paragraph, a horizontal rule, and a local image) -- use it as
a template, and as the article to publish as a draft when you want to check the whole
pipeline end to end. Optional YAML frontmatter controls
metadata Markdown itself has no syntax for:

```markdown
---
title: My Post Title
subtitle: An optional one-line subtitle
tags: [python, automation]
canonical_url: https://my-blog.example.com/original-post
---

# My Post Title

Body content starts here...
```

Local images use a normal relative Markdown link: `![alt text](images/diagram.png)`.
Supported formats: PNG, JPG/JPEG, WebP.

### Generating an article with AI

`generate` calls OpenAI (requires `OPENAI_API_KEY` in `.env`) to write an article from
a topic, saves it to `articles/<slug>/article.md` just like a hand-written one, then
runs it through the same publish/draft pipeline. Generating twice on one topic writes
`<slug>-2/` rather than overwriting the first article.

The prompt asks for headings, paragraphs, bold/italic, lists, blockquotes, and links --
the constructs this pipeline renders (see below) -- and steers away only from what it
genuinely degrades (code blocks, images, tables, nested lists), explaining why for each.
The rest of the prompt is about substance rather than format: a concrete opening, a
specific argument with supporting detail, a real counterargument, and no filler.

The model's raw reply is never trusted to be a clean document. A whole-reply ```markdown
fence is unwrapped, and a missing frontmatter block is synthesized from the first
heading -- without that, a fenced reply parses as one giant code block with no title and
the publish fails outright.

By default it shows you the generated title/subtitle and asks for confirmation before
publishing; pass `--yes` to skip that and fully automate it, understanding that means
AI-written text can reach your public profile with no human review step at all.

## How it works (and its limits)

Since Medium's editor is undocumented and can change without notice, treat everything
below as current findings, not guarantees.

Two of these routes -- **link insertion** and **image upload** -- have not yet been
confirmed against a live session; they replace paths that previously gave up outright.
Both are written to verify their own effect (the popup opened, the anchor exists, the
`src` stopped being a `blob:` URL) and fall back to the old behaviour when that check
fails, so the worst case is what you had before plus a warning in the log. Run
`python -m publisher.app draft articles/article.md` and read the result before trusting
either on a real post.

- **Interaction style**: typing and clicking, not direct DOM manipulation -- Medium's
  editor can silently discard externally-injected DOM state on its next re-render, so
  this tool drives it the same way a human would. This extends to pacing: randomized
  per-keystroke delay, a randomized pause between blocks within an article, and a
  longer randomized pause between articles in `bulk-publish` -- on top of the stealth
  measures in `login`/`medium.py` (`navigator.webdriver` override, disabling Chromium's
  `AutomationControlled` flag, a persistent login session reused across runs).
- **Headings and blockquotes**: typed `## `/`> ` shortcuts do **not** auto-convert on
  this editor (they show up as literal text). Instead, the text is typed as a normal
  paragraph, selected, and the selection's floating toolbar button (large/small heading,
  or quote) is clicked. Headings keep their inline bold/italic.
- **The quote button is `cycle-quote`** -- it rotates a block through Medium's quote
  styles rather than setting one. It is therefore clicked exactly once, on a
  blockquote's first line; the remaining lines continue inside that same quote as soft
  breaks. Clicking it per line pushes every line after the first on to the *next* style.
- **Lists**: typed `* `/`1. ` shortcuts **do** reliably convert to a real list. Only the
  first marker is typed -- the editor continues the list itself on each Enter.
- **Every block is explicitly exited before the next one starts**, and the caret's
  position is checked in the DOM to confirm it worked rather than assumed. A list or
  quote that isn't exited silently swallows the paragraphs after it, which is the
  single biggest source of mangled output.
- **Source line wrapping is collapsed to spaces before typing.** Markdown treats a
  single newline inside a paragraph as a space, but `keyboard.type()` sends a literal
  `\n` as an Enter keypress -- so a hard-wrapped paragraph would otherwise arrive on
  Medium chopped into one fragment per source line. An explicit `<br>` (two trailing
  spaces) still becomes a real Shift+Enter line break.
- **Bold/italic**: applied via `Ctrl/Cmd+B`/`+I` on the selection, then explicitly
  toggled back off afterward -- otherwise the formatting "leaks" into everything typed
  next.
- **Links are applied via Ctrl+K, but only once the popup is confirmed open.** The
  earlier failure here was typing the URL blindly while a selection was active, which
  corrupted unrelated fields. Now nothing is typed until the popup's URL field resolves
  as visible, and the resulting anchor is verified in the DOM before the link is treated
  as applied. If either check fails, the URL is appended as visible text -- e.g.
  `the docs (https://example.com/docs)` -- so the destination reaches the reader instead
  of being silently discarded.
- **Code blocks have no working shortcut or menu path on this editor**, so they're
  inserted as a plain paragraph. Medium's own smart-quote autoformatting will also
  convert straight quotes to typographic ones inside that text, which can make the
  result invalid as literal code if copied out.
- **Dividers**: the `---` shortcut is attempted once; if it doesn't convert, the
  divider is skipped with a warning rather than left as literal text.
- **Images upload through the editor's own hidden file input.** Medium's "+" insert
  menu can't be driven here -- its popup stays `visibility: hidden; opacity: 0` until an
  `is-active` class is added by an interaction that click(), hover(), and a stepped
  mouse-move all failed to trigger under automation. Playwright's `set_input_files`
  deliberately works on hidden inputs, so the file goes straight to the
  `input[type="file"]` the menu would have opened, skipping the popup entirely. The
  insert-menu route is still tried as a fallback, and an image that can't be uploaded is
  skipped with a warning plus a screenshot/HTML dump rather than failing the article.
- **Code block language**: Medium's editor has no language picker, so a fenced code
  block's language tag is dropped (with a logged warning either way, on top of the
  smart-quotes issue above). It's still recoverable from your original `.md` file and
  the history database.
- **Subtitle**: no dedicated subtitle field exists on this editor, so it's rendered as
  an italic first paragraph instead of being silently dropped.
- **Tables become bullet lists**, one item per row with the cells joined by `--`,
  since Medium's editor has no table block. Letting a table fall through to the generic
  unsupported-tag path ran every cell together into one paragraph.
- **Known gaps**: multiple images in one figure aren't modeled. Nested lists
  are *flattened* into a single level with a warning (Medium's editor has no nested-list
  model) rather than being run together into their parent item's text. Two adjacent
  blockquotes separated by a blank line arrive as one multi-line quote, because
  Python-Markdown merges them into a single `<blockquote>` before this code sees them.
  An image sharing a paragraph with prose is emitted as its own block above that
  paragraph. Anything else unsupported degrades to a plain paragraph with a logged
  warning rather than failing the whole article.
- **No arbitrary sleeps**: every wait is an explicit Playwright condition (a selector
  becoming visible, a URL pattern, an image's `src` changing away from a `blob:` URL).
  Flaky steps (selector resolution, image upload, navigation) retry with exponential
  backoff (`publisher/retry.py`).

## Troubleshooting

Every failed run prints the paths of the artifacts it captured before exiting:

- `screenshots/<timestamp>_<slug>.png` -- a full-page screenshot at the moment of failure.
- `logs/<timestamp>_<slug>.html` -- the full page HTML at that moment.
- `logs/publisher.log` -- a rotating log of every run (5 files x 5MB).

Start with the screenshot -- it usually shows exactly what Medium's UI looked like when
a selector failed to resolve.

## Updating selectors when Medium's UI changes

Every CSS/text/role selector this project uses lives in **`publisher/selectors.py`**,
nowhere else. Each UI element is a `SelectorGroup` with a primary selector and, where a
genuinely distinct alternative exists, one fallback -- most primaries are Medium's own
`data-testid`/`data-action` attributes, confirmed against a live session, so most groups
don't need one. `python -m publisher.app test` resolves every pre-editor selector group
without creating a story and prints an OK/FAIL table -- run it first when something
breaks. The logs also warn whenever a fallback had to be used instead of the primary,
which is your early signal that `primary` is stale even before something fully breaks.

To fix a broken selector: open the failure screenshot/HTML dump (or inspect Medium live
in a browser's DevTools), find the new selector, and update the relevant `SelectorGroup`
in `selectors.py`. Nothing else in the codebase needs to change.

## Testing

```bash
pytest
```

Covers Markdown parsing (every block type + frontmatter, and the whitespace/nesting
cases that used to mangle text), config layering and YAML discovery, the AI generator's
normalization contract, the selector registry's structural invariants, the content
model, and the SQLite history's dedup/resume logic.

`tests/test_medium_blocks.py` tests the editor driver against a fake page
(`tests/fake_page.py`) that records keystrokes and clicks: what a block *emits* is
exactly what used to be wrong, and it's checkable without a browser. It also covers
session teardown and the markdown-shortcut probe's recovery path. It cannot tell you a
sequence works against the real editor -- there are deliberately no tests that drive a
live Medium session (too flaky to be useful in CI). `python -m publisher.app test` is
the manual equivalent for live verification.

## Docker

```bash
docker build -t medium-publisher .
```

`login` needs a real, visible browser window and a human, so it **cannot run inside the
container** -- run it on the host first:

```bash
python -m publisher.app login
```

Then run any other command in the container, mounting the session file it just
produced plus your working directories:

```bash
docker run --rm \
  -v ~/.medium_publisher:/root/.medium_publisher \
  -v $(pwd)/articles:/app/articles \
  -v $(pwd)/logs:/app/logs \
  -v $(pwd)/screenshots:/app/screenshots \
  medium-publisher publish articles/article.md
```

## CI

`.github/workflows/ci.yml` installs dependencies and Playwright's Chromium, then runs
`pytest` on every push/PR. It never touches a live Medium session.

## Disclaimer

This tool automates Medium's own web UI on your behalf, using your own logged-in
session -- it does not bypass authentication, scrape other users' private data, or use
Medium's internal APIs directly. It is intended for publishing your own content under
your own account. Because it depends on Medium's current, undocumented editor markup
and keyboard shortcuts, expect occasional breakage when Medium changes its UI; that's
what the fallback selectors, `test` command, and failure artifacts above are for.
