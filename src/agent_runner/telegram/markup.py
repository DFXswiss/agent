"""The orchestrator's Markdown as Telegram HTML, in parts Telegram accepts (ADR-706 section 5 as amended on 2026-12-10;
05-runner.md section 17.8 item 7).

The hosted orchestrator writes Markdown; Telegram shows it literally unless a message names a parse mode. `parts(text)`
turns one assistant text into the parts the mirror sends, each a `Part` with its HTML (`parse_mode` `HTML`) and the
same part as it was written (`plain`), which goes instead when Telegram refuses the HTML of that part as unparsable
(`client.unparsable`: `400` "can't parse entities"). Both forms of a part have at most `client.TEXT_MAX_UNITS` UTF-16
code units, and the result depends on the text alone (the mirror stores how many parts went out and sends the rest
later).

**Rendering** (`html`), the way nanobot does it (its `_markdown_to_telegram_html`), with the elements OpenClaw renders
in addition (its `format.ts`): code is kept out of every other rule first - fenced blocks (``` or ~~~, a closing fence
of the same character at least as long; `<pre><code class="language-x">` when the fence names a language, as
OpenClaw) and inline code (`<code>`, also triple backticks on one line, as nanobot); a Markdown table becomes an
aligned text table in `<pre>` (nanobot); then the text is escaped (`&`, `<`, `>`), so nothing the orchestrator
writes becomes a tag of its own; then headings (`#` to `######`, bold, as nanobot), quotes (`>` lines, one
`<blockquote>` per run of lines, as OpenClaw), links `[label](url)` (only `http`, `https`, `tg`, `mailto` and
`tel`, as OpenClaw: any other target keeps only its label; an address written as it is stays as it is, without
emphasis inside it), bold and italic (`***`, `___`), bold (`**`, `__`), italic (`*`, `_`, not inside a word,
so `snake_case` stays), strikethrough (`~~`), and list items (`-`, `*`, `+` become `•` with their indentation kept, so
nested lists stay nested; numbered items stay as written). A text that mixes these in a way Telegram cannot parse is
sent as written (above).

**Splitting** (`parts`): the written text is cut first, at most `limit` UTF-16 code units a part, at the same places as
`client.split_text` (a blank line, a line break, a space, else the limit, never inside a character), and never inside
a fenced code block: a cut inside one closes the block at the end of the part and opens it again, with the same fence
line, at the start of the next (nanobot's `_split_telegram_markdown`) - also a hard cut of a code line longer than a
part; only a fence line that alone fills a part is cut without that. The HTML of a part can be longer than its
Markdown (tags, escapes); a part whose HTML is over the limit is cut again, smaller, until it fits (nanobot's
`_split_telegram_markdown_html_chunks`), so a tag is never cut. A part that cannot be made to fit that way (one word
whose escapes alone exceed the limit) goes as written, without a parse mode (`Part.html` None).

Adapted code. The rendering and splitting above follow nanobot and OpenClaw, both under the MIT License:

    nanobot - https://github.com/HKUDS/nanobot, nanobot/channels/telegram/runtime.py (commit af5a464)
    MIT License
    Copyright (c) 2025-present Xubin Ren and the nanobot contributors

    OpenClaw - https://github.com/openclaw/openclaw, extensions/telegram/src/format.ts (commit acea002)
    MIT License
    Copyright (c) 2026 OpenClaw Foundation

    Permission is hereby granted, free of charge, to any person obtaining a copy of this software and associated
    documentation files (the "Software"), to deal in the Software without restriction, including without limitation
    the rights to use, copy, modify, merge, publish, distribute, sublicense, and/or sell copies of the Software, and to
    permit persons to whom the Software is furnished to do so, subject to the following conditions:

    The above copyright notice and this permission notice shall be included in all copies or substantial portions of
    the Software.

    THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR IMPLIED, INCLUDING BUT NOT LIMITED TO THE
    WARRANTIES OF MERCHANTABILITY, FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE AUTHORS
    OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR
    OTHERWISE, ARISING FROM, OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE SOFTWARE.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Callable
from dataclasses import dataclass
from html import unescape

from agent_runner.telegram.client import TEXT_MAX_UNITS, cut_at, units

_FENCE_OPEN_RE = re.compile(r"^[ \t]*(`{3,}|~{3,})(.*)$")
_LANGUAGE_RE = re.compile(r"^[A-Za-z0-9_+#.-]{1,32}$")
_TABLE_LINE_RE = re.compile(r"^\s*\|.+\|\s*$")
_TABLE_RULE_RE = re.compile(r"^:?-+:?$")
_INLINE_CODE_RE = re.compile(r"`([^`\n]+)`")
_ONE_LINE_FENCE_RE = re.compile(r"```([^`\n]+)```")
"""Code between triple backticks on one line (nanobot's `_INLINE_FENCE_RE` for one line): inline code."""
_HEADING_RE = re.compile(r"^[ \t]{0,3}#{1,6}[ \t]+(.+?)(?:[ \t]+#+)?[ \t]*$", re.MULTILINE)
"""A heading; a closing run of `#` counts only after a space (CommonMark), so `# C#` keeps its `#`."""
_LINK_RE = re.compile(r"\[([^\]\n]+)\]\(([^()\s]+)\)")
_BARE_ADDRESS_RE = re.compile(r"(?<![\w(\"'=/])(?:https?://|tg://)[^\s<>()\[\]`\x00*]*[^\s<>()\[\]`\x00*_.,;:!?]")
"""An address written as it is (not the target of a link): kept out of the emphasis rules, so `_` inside it stays. It
ends before a space, a bracket, a backtick, held code (`_HOLD`), a `*`, and before trailing `_` or punctuation, so
emphasis or code written right after it still applies."""
_BOLD_ITALIC_RE = (
    re.compile(r"(?<!\*)\*\*\*(?=[^\s*])(.+?)(?<=[^\s*])\*\*\*(?!\*)"),
    re.compile(r"(?<![\w_])___(?=[^\s_])(.+?)(?<=[^\s_])___(?![\w_])"),
)
_BOLD_RE = (re.compile(r"\*\*(?=\S)(.+?)(?<=\S)\*\*"), re.compile(r"(?<!\w)__(?=\S)(.+?)(?<=\S)__(?!\w)"))
_ITALIC_RE = (
    re.compile(r"(?<![\w*])\*(?=[^\s*])([^*\n]+?)(?<=[^\s*])\*(?![\w*])"),
    re.compile(r"(?<![\w_])_(?=[^\s_])([^_\n]+?)(?<=[^\s_])_(?![\w_])"),
)
_STRIKE_RE = re.compile(r"~~(?=\S)(.+?)(?<=\S)~~")
_BULLET_RE = re.compile(r"^([ \t]*)[-*+][ \t]+(?=\S)", re.MULTILINE)
_SCHEMES = ("http://", "https://", "tg://", "mailto:", "tel:")
_TAG_RE = re.compile(r"<[^>]*>")
_HOLD = "\x00"
"""Marks a stretch kept out of the Markdown rules (`_Held`); taken out of the text before anything else."""


@dataclass(frozen=True)
class Part:
    """One message of an answer: its Telegram HTML (None: it goes as written, `parts`) and the part as written."""

    html: str | None
    plain: str


def escape(text: str) -> str:
    """`text` with the three characters Telegram's HTML parse mode reads as markup escaped."""
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _fence(line: str) -> tuple[str, str] | None:
    """The fence (```` ``` ```` or `~~~`, as long as written) and the rest of a line that opens a fenced block, else
    None (a backtick fence whose rest holds a backtick is inline code, as CommonMark reads it)."""
    found = _FENCE_OPEN_RE.match(line)
    if found is None or (found.group(1)[0] == "`" and "`" in found.group(2)):
        return None
    return found.group(1), found.group(2).strip()


def _closes(line: str, fence: str) -> bool:
    closing = line.strip()
    return len(closing) >= len(fence) and closing == fence[0] * len(closing)


class _Held:
    """The stretches kept out of the Markdown rules, by number, put back as HTML at the end (`html`)."""

    def __init__(self) -> None:
        self.items: list[str] = []

    def hold(self, html: str) -> str:
        self.items.append(html)
        return f"{_HOLD}{len(self.items) - 1}{_HOLD}"

    def restore(self, text: str) -> str:
        return re.sub(f"{_HOLD}([0-9]+){_HOLD}", lambda m: self.items[int(m.group(1))], text)


def _code_blocks(text: str, held: _Held) -> str:
    """Every closed fenced block replaced by its held `<pre>`; an unclosed fence stays text."""
    lines = text.split("\n")
    out: list[str] = []
    index = 0
    while index < len(lines):
        opened = _fence(lines[index])
        end = None
        if opened is not None:
            end = next((j for j in range(index + 1, len(lines)) if _closes(lines[j], opened[0])), None)
        if opened is None or end is None:
            out.append(lines[index])
            index += 1
            continue
        code = "\n".join(lines[index + 1 : end])
        language = opened[1].split()[0] if opened[1] else ""
        attribute = f' class="language-{language}"' if _LANGUAGE_RE.fullmatch(language) else ""
        out.append(held.hold(f"<pre><code{attribute}>{escape(code)}</code></pre>"))
        index = end + 1
    return "\n".join(out)


def _width(text: str) -> int:
    return sum(2 if unicodedata.east_asian_width(char) in ("W", "F") else 1 for char in text)


def _cell(text: str) -> str:
    """A table cell without the Markdown of emphasis and code, which a `<pre>` would show literally."""
    for pattern in (*_BOLD_RE, _STRIKE_RE):
        text = pattern.sub(r"\1", text)
    return _INLINE_CODE_RE.sub(r"\1", text).strip()


def _table(lines: list[str]) -> str | None:
    """A Markdown table as aligned text (nanobot's `_render_table_box`), None when it has no rule line (not a
    table)."""
    rows: list[list[str]] = []
    ruled = False
    for line in lines:
        cells = [_cell(cell) for cell in line.strip().strip("|").split("|")]
        if all(_TABLE_RULE_RE.match(cell.strip()) for cell in cells if cell.strip()):
            ruled = True
            continue
        rows.append(cells)
    if not rows or not ruled:
        return None
    columns = max(len(row) for row in rows)
    for row in rows:
        row.extend([""] * (columns - len(row)))
    widths = [max(_width(row[column]) for row in rows) for column in range(columns)]

    def line_of(cells: list[str]) -> str:
        padded = (cell + " " * (width - _width(cell)) for cell, width in zip(cells, widths, strict=True))
        return "  ".join(padded).rstrip()

    rule = "  ".join("─" * width for width in widths)
    return "\n".join([line_of(rows[0]), rule, *(line_of(row) for row in rows[1:])])


def _tables(text: str, held: _Held) -> str:
    lines = text.split("\n")
    out: list[str] = []
    index = 0
    while index < len(lines):
        if not _TABLE_LINE_RE.match(lines[index]):
            out.append(lines[index])
            index += 1
            continue
        start = index
        while index < len(lines) and _TABLE_LINE_RE.match(lines[index]):
            index += 1
        table = _table(lines[start:index])
        if table is None:
            out.extend(lines[start:index])
        else:
            out.append(held.hold(f"<pre>{escape(table)}</pre>"))
    return "\n".join(out)


def _quotes(text: str) -> str:
    """Runs of `>` lines (already escaped: `&gt;`) as one `<blockquote>` each."""
    out: list[str] = []
    run: list[str] = []
    for line in [*text.split("\n"), None]:
        quoted = line is not None and line.startswith("&gt;")
        if quoted:
            assert line is not None
            run.append(line[4:].removeprefix(" "))
            continue
        if run:
            out.append("<blockquote>" + "\n".join(run) + "</blockquote>")
            run = []
        if line is not None:
            out.append(line)
    return "\n".join(out)


def _link(held: _Held) -> Callable[[re.Match[str]], str]:
    def replace(found: re.Match[str]) -> str:
        label, target = found.group(1), found.group(2)
        if not target.lower().startswith(_SCHEMES) or _HOLD in target:  # a target with code in it is no address
            return label
        return f'<a href="{held.hold(target.replace(chr(34), "&quot;"))}">{label}</a>'

    return replace


def html(text: str) -> str:
    """`text` (Markdown) as Telegram HTML (module docstring)."""
    held = _Held()
    text = text.replace(_HOLD, "")
    text = _code_blocks(text, held)
    text = _tables(text, held)
    for pattern in (_ONE_LINE_FENCE_RE, _INLINE_CODE_RE):
        text = pattern.sub(lambda found: held.hold(f"<code>{escape(found.group(1))}</code>"), text)
    text = escape(text)
    # a heading is bold as a whole: its own bold marks would nest `<b>` in `<b>`
    text = _HEADING_RE.sub(lambda found: "<b>" + re.sub(r"\*\*|__", "", found.group(1)) + "</b>", text)
    text = _quotes(text)
    text = _LINK_RE.sub(_link(held), text)  # first: an address inside a link's target stays the target
    text = _BARE_ADDRESS_RE.sub(lambda found: held.hold(found.group(0)), text)
    for pattern in _BOLD_ITALIC_RE:  # before bold and italic, which would nest them the wrong way round
        text = pattern.sub(r"<b><i>\1</i></b>", text)
    for pattern in _BOLD_RE:
        text = pattern.sub(r"<b>\1</b>", text)
    text = _BULLET_RE.sub(r"\1• ", text)
    for pattern in _ITALIC_RE:
        text = pattern.sub(r"<i>\1</i>", text)
    text = _STRIKE_RE.sub(r"<s>\1</s>", text)
    return held.restore(text)


def _open_fence(text: str) -> str | None:
    """The fence line of the fenced block `text` ends inside, else None. Only complete lines count: a part cut inside a
    line (its last one, after the last line break) neither opens nor closes a block with it."""
    opened: tuple[str, str] | None = None
    line_of = ""
    for line in text.split("\n")[:-1]:
        if opened is None:
            found = _fence(line)
            if found is not None:
                opened, line_of = found, line.strip()
        elif _closes(line, opened[0]):
            opened = None
    return line_of if opened is not None else None


def _closing(fence: str) -> str:
    """The line that closes the block `fence` opens, with the line break before it."""
    opened = _fence(fence)
    assert opened is not None  # `_open_fence` names a line `_fence` opens
    return "\n" + opened[0]


def _window(text: str, limit: int) -> int:
    """How many characters of `text` fit in `limit` UTF-16 code units (never half a surrogate pair)."""
    used = end = 0
    while end < len(text) and used + units(text[end]) <= limit:
        used += units(text[end])
        end += 1
    return end


def _fence_line_end(rest: str, fence: str | None) -> int:
    """Where the first line of `rest` ends when it is the fence line `fence` as written (its indentation included):
    a cut up to there, or right after its line break, holds nothing of the block. -2 otherwise (no cut is that
    small)."""
    end = rest.find("\n")
    return end if fence is not None and end >= 0 and rest[:end].strip() == fence else -2


def split_markdown(text: str, limit: int = TEXT_MAX_UNITS) -> list[str]:
    """`text` in parts of at most `limit` UTF-16 code units, cut at the places of `client.split_text` and never inside a
    fenced code block (module docstring); a part of whitespace only is left out."""
    if limit < 16:
        raise ValueError("the limit must hold a fence and a character")
    parts: list[str] = []
    rest = text
    while units(rest) > limit:
        cut = cut_at(rest[: _window(rest, limit)])
        fence = first = _open_fence(rest[:cut])
        if first is not None:  # room for the closing fence, and the fence of the cut that is taken
            budget = _window(rest, limit - units(_closing(first)))
            cut = cut_at(rest[:budget])
            fence = _open_fence(rest[:cut])
            if fence is not None and cut == _fence_line_end(rest, fence) + 1:
                # a soft cut makes no progress inside the block (a code line longer than the part): cut it hard there,
                # still closed at the end of the part and opened again
                cut = budget
                fence = _open_fence(rest[:cut])
        opening = cut <= _fence_line_end(rest, first)  # inside the fence line `rest` starts with
        if fence is None and not opening:
            parts.append(rest[:cut])
            rest = rest[cut:]
            continue
        reopen = (fence or "") + "\n"
        head = rest[:cut].removesuffix("\n") + (_closing(fence) if fence is not None else "")
        if opening or cut <= _fence_line_end(rest, fence) + 1 or units(head) > limit:
            # the fence line alone fills the part: no progress by reopening, so it is cut at the bound
            cut = _window(rest, limit)
            parts.append(rest[:cut])
            rest = rest[cut:]
            continue
        parts.append(head)
        rest = reopen + rest[cut:]
    if rest:
        parts.append(rest)
    return [part for part in parts if part.strip()]


def parts(text: str, limit: int = TEXT_MAX_UNITS) -> list[Part]:
    """The messages of one answer (module docstring): each part as Telegram HTML and as written, both at most `limit`
    UTF-16 code units, in order. A part whose HTML would show nothing (an empty code block: Telegram refuses an empty
    text) goes as written."""
    found: list[Part] = []
    pending = split_markdown(text, limit)
    while pending:
        written = pending.pop(0)
        rendered = html(written)
        if not unescape(_TAG_RE.sub("", rendered)).strip():  # nothing to show (an empty block): Telegram refuses it
            found.append(Part(None, written))
            continue
        if units(rendered) <= limit:
            found.append(Part(rendered, written))
            continue
        smaller = min(units(written) - 1, units(written) * limit // units(rendered) - 8)
        again = split_markdown(written, smaller) if smaller >= 16 else [written]
        if len(again) <= 1:
            found.append(Part(None, written))
            continue
        pending = again + pending
    return found
