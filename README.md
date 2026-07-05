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

# Review recent publish/draft attempts
python -m publisher.app history --limit 20
python -m publisher.app history --status failed
```

Run `python -m publisher.app --help` or `python -m publisher.app <command> --help` for
the full flag list (`--force`, `--headless/--no-headless`, etc.).

### Writing an article

`articles/article.md` is a working sample that exercises every supported Markdown
construct (headings, lists, blockquotes, code blocks, bold/italic/links, a horizontal
rule, and a local image) -- use it as a template. Optional YAML frontmatter controls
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

## How it works (and its limits)

- **Interaction style**: typing and clicking, not direct DOM manipulation. Medium's
  editor is a React app that can silently discard externally-injected DOM state on its
  next re-render, so this tool drives it the same way a human would -- via Medium's own
  markdown-shortcut autoformatting (`## `, `> `, `* `, `` ``` ``, `---`) and keyboard
  shortcuts for bold/italic/links, falling back to Medium's "+" insert menu when a
  shortcut doesn't seem to have worked.
- **No arbitrary sleeps**: every wait is an explicit Playwright condition (a selector
  becoming visible, a URL pattern, an image's `src` changing away from a `blob:` URL).
  Flaky steps (selector resolution, image upload, navigation) retry with exponential
  backoff (`publisher/retry.py`).
- **Code block language**: Medium's editor has no language picker, so a fenced code
  block's language tag is dropped from the published post (with a logged warning). It's
  still recoverable from your original `.md` file and from the history database.
- **Subtitle**: if Medium's editor doesn't expose a dedicated subtitle field at the time
  you run this, the subtitle is rendered as an italic first paragraph instead of being
  silently dropped.
- **Known gaps**: nested lists, tables, and multiple images in one figure aren't
  modeled. Unsupported Markdown constructs degrade to a plain paragraph with a logged
  warning rather than failing the whole article.

## Troubleshooting

Every failed run prints the paths of the artifacts it captured before exiting:

- `screenshots/<timestamp>_<slug>.png` -- a full-page screenshot at the moment of failure.
- `logs/<timestamp>_<slug>.html` -- the full page HTML at that moment.
- `logs/publisher.log` -- a rotating log of every run (5 files x 5MB).

Start with the screenshot -- it usually shows exactly what Medium's UI looked like when
a selector failed to resolve.

## Updating selectors when Medium's UI changes

Every CSS/text/role selector this project uses lives in **`publisher/selectors.py`**,
nowhere else. Each UI element is a `SelectorGroup` with a primary selector plus one or
more fallbacks (e.g. ARIA role/label, then visible text, then a CSS class substring, then
DOM position as a last resort). `python -m publisher.app test` resolves every pre-editor
selector group without creating a story and prints an OK/FAIL table -- run it first when
something breaks. The logs also warn whenever a fallback selector had to be used instead
of the primary one, which is your early signal that `primary` is stale even before
something fully breaks.

To fix a broken selector: open the failure screenshot/HTML dump (or inspect Medium live
in a browser's DevTools), find the new selector, and update the relevant `SelectorGroup`
in `selectors.py`. Nothing else in the codebase needs to change.

## Testing

```bash
pytest
```

Covers Markdown parsing (every block type + frontmatter), the selector registry's
structural invariants (every group has a primary and a fallback, no duplicate
selectors), the content model, and the SQLite history's dedup/resume logic. There are
deliberately no tests that drive a real logged-in Medium session (too flaky to be
useful in CI) -- `python -m publisher.app test` is the manual equivalent for live
verification.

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
