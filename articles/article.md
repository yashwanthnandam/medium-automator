---
title: A Tour of Every Supported Block Type
subtitle: This sample article doubles as a manual smoke test and a parser test fixture
tags: [python, automation, testing, medium, playwright]
canonical_url: https://example.com/original-post
---

# A Tour of Every Supported Block Type

This paragraph exercises **bold text**, *italic text*, and a [hyperlink](https://www.anthropic.com)
all inside a single sentence, to check that inline runs are parsed and applied in order.

## A Second-Level Heading

Here is a plain paragraph with no formatting at all, just to confirm baseline
paragraph handling works before the more interesting cases below.

### A Third-Level Heading (downgrades to Medium's smaller heading size)

* First bullet point
* Second bullet point with **bold** inside it
* Third bullet point with a [link](https://example.com) inside it
* Fourth bullet point with a nested list under it, which flattens to one level
    * A nested child item
    * Another nested child item

1. First numbered step
2. Second numbered step
3. Third numbered step

> A short single-line blockquote.

> A blockquote with a first paragraph.
>
> And a second paragraph, to exercise multi-paragraph blockquote handling.

```python
def greet(name: str) -> str:
    return f"Hello, {name}!"
```

---

![A simple placeholder diagram](images/diagram.png)

That divider above and the image before this paragraph confirm horizontal
rules and local image resolution both work end to end.

This last paragraph is deliberately hard-wrapped across several source
lines, with a heading above it that contains **bold** words, so that a
published run shows at a glance whether soft line breaks are being
collapsed to spaces and whether `inline code` survives the trip.
