"""The layout of Markdown files (ADR-1040): one sentence per line, a bound on every line, no prose in table cells.

    python3 scripts/check_markdown.py [--root DIR] [FILE ...]

Two pull requests that change different sentences of the same paragraph, or different facts of the same entry, merge
without conflict only when each sentence and each fact has a line of its own: git merges by line. The check runs in
`make platform-lint` (the light job `platform-static`) over every git-tracked `*.md` file, or over the files named,
and prints one line `<file>:<line>: <rule>: <reason>` per finding; the exit code is 1 when there is one.

The rules (ADR-1040 section 2 states them; the functions below are their exact definition):

- `line-length`: a physical line has at most `LINE_BOUND` characters. Exempt: a line inside a fenced or indented code
  block, and a line whose content (behind its block quote and list markers) is one single token without whitespace,
  such as a long URL.
- `one-sentence-per-line`: a prose line (a line of a paragraph, also inside a list item or a block quote) holds no
  sentence boundary (`boundaries`): a `.`, `!` or `?` outside code spans, link destinations, HTML tags and autolinks,
  optionally followed by closing quotes, brackets or emphasis, then a space, then the start of a new sentence - an
  upper-case letter or a backtick, optionally behind opening quotes, brackets or emphasis. A `.` does not end a
  sentence after an abbreviation of `ABBREVIATIONS`, after a single letter (`z. B.`, initials) or after a number of one
  or two digits (German ordinals and dates, `12. Dezember`); an escaped `\\.` never does. Headings, table rows, HTML
  blocks, code, front matter and link reference definitions are no prose lines.
- `table-prose`: a table holds short facts only: no cell has more than `CELL_BOUND` characters or a sentence boundary.
- `data-table`: an entry of `DATA_TABLES` names a table its file does not have.

Exempt files (`exempt`): the files named `agents.md` in any case, which a platform session can neither write nor
commit (protected names, ADR-045), and the legacy files outside the platform areas (ADR-001), which change only by an
order of the owner. Exempt tables (`DATA_TABLES`): the tables a test reads row by row as data.
"""

from __future__ import annotations

import argparse
import re
import subprocess
import sys
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass, field
from pathlib import Path

LINE_BOUND = 400
CELL_BOUND = 120

# Abbreviations after which a `.` does not end a sentence (compared without case).
ABBREVIATIONS = frozenset(
    {
        *("e.g", "i.e", "vs", "cf", "approx", "incl", "excl", "resp", "no", "nr", "fig", "ca", "al", "inc", "ltd"),
        *("co", "bzw", "ggf", "inkl", "vgl", "sog", "abs", "art", "ziff", "lit", "kap"),
        *("mr", "mrs", "ms", "dr", "prof", "st"),
        *("jan", "feb", "mär", "apr", "jun", "jul", "aug", "sep", "sept", "okt", "oct", "nov", "dez", "dec"),
    }
)

# Tables a test reads row by row as data: (file, header row) -> the test. They keep their form; `table-prose` and
# `line-length` skip their rows. The list only shrinks: an entry leaves it in the change that makes its test read a
# list.
_PARITY = "docs/platform/agent-parity.md"
_INVENTORY = "docs/platform/runner-logic-inventory.md"
_REQUIREMENTS = "docs/platform/spec/01-requirements.md"
_KEY_MODEL = "docs/platform/key-model.md"
_CI_START_RULE = "tests/platform/test_ci_start_rule.py"
_RUNNER_DECISIONS = "tests/platform/test_runner_decisions.py"
DATA_TABLES: dict[tuple[str, str], str] = {
    (_PARITY, "| Action | Screen | Command | State |"): "tests/platform/test_agent_parity.py",
    (_PARITY, "| Route | Actions |"): "tests/platform/test_agent_parity.py",
    (_PARITY, "| Step | Way without a person | Kind |"): "tests/platform/test_without_person.py",
    (_INVENTORY, "| ID | Risk | Verdict | Kind | Where | Decides | Package |"): _RUNNER_DECISIONS,
    (_INVENTORY, "| Module | Items |"): _RUNNER_DECISIONS,
    (_REQUIREMENTS, "| ID | Ref | Requirement | Decision / interpretation | Comp | Spec | Tests |"): (
        "tests/platform/test_konzept.py"
    ),
    (_REQUIREMENTS, "| ID | Ref | Decision | ADR | Comp | Spec | Tests |"): "tests/platform/test_konzept.py",
    (_REQUIREMENTS, "| ID | Ref | Requirement | Status | As built today | Package |"): "tests/platform/test_konzept.py",
    (_REQUIREMENTS, "| ID | Ref | Rule (short) | Status | Where |"): "tests/platform/test_konzept.py",
    (_REQUIREMENTS, "| ID | Requirement | Comp | Spec | Tests |"): "tests/platform/test_konzept.py",
    (_KEY_MODEL, "| Rule | Statement | Enforced by | Evidence |"): "tests/platform/test_key_model.py",
    (_KEY_MODEL, "| Concept | Bearing on the key model | Status | Section |"): "tests/platform/test_key_model.py",
    (
        "docs/platform/spec/15-prerequisites.md",
        "| Code | Where | Class | Why it is needed | Handling: the step the platform starts (E-05) | Started by |",
    ): "tests/platform/test_prerequisites.py",
    ("docs/platform/spec/08-monitoring.md", "| Metric | Type | Labels |"): "tests/platform/monitoring/test_assets.py",
    ("docs/platform/KONZEPT.md", "| Regel / Stelle | Gebauter Stand heute | Schließt |"): (
        "tests/platform/test_konzept_part_d.py"
    ),
    ("docs/platform/adr/902-no-ci-before-review-1.md", "| Workflow | Before | Now | Reason |"): _CI_START_RULE,
    ("docs/a38.md", "| Path | Role |"): _CI_START_RULE,
    # a legacy test (ADR-001), which stays as it is
    ("DESIGN.md", "| Type | Tag | Who writes | Who executes |"): "tests/test_order_docs.py",
    ("DESIGN.md", "| Draft idea | Why refused |"): "tests/test_order_docs.py",
}

# Protected names (ADR-045, ADR-492): a platform session can neither check out nor write nor commit them.
EXEMPT_NAMES = frozenset({"agents.md"})
# Legacy files outside the platform areas (ADR-001), which change only by an order of the owner
# (tests/platform/test_legacy_untouched.py); the Browser Use pilot also keeps the exact bytes its results were measured
# with. An entry leaves the list in the change that converts the file by such an order.
EXEMPT_PREFIXES = ("pilots/browser_use/",)
EXEMPT_FILES = frozenset(
    {
        *("KEY-PROTOCOL.md", "PROTOCOL.md", "README.md", "RECORD-PROTOCOL.md"),
        *("docs/a38-job-adapters.md", "docs/conflict-mandate.md", "docs/device-protocol.md"),
        *("docs/github-accounts.md", "docs/github-app-company-identity.md", "docs/team-record.md"),
        "skills/session-store/SKILL.md",
        *(f"src/agent_cli/skills/{name}/SKILL.md" for name in ("conflicts", "error-fix", "review-loop", "spine")),
        "src/agent_cli/skills/session-store/SKILL.md",
    }
)

# Block structure (the CommonMark subset with GitHub tables that the files of this repository use).
QUOTE_RE = re.compile(r" {0,3}> ?")
ITEM_RE = re.compile(r"( {0,3})([-+*]|\d{1,9}[.)])( +|$)")
FENCE_RE = re.compile(r" {0,3}(`{3,}|~{3,})")
HEADING_RE = re.compile(r" {0,3}#{1,6}(?:[ \t]|$)")
THEMATIC_RE = re.compile(r" {0,3}(?:(?:\*[ \t]*){3,}|(?:-[ \t]*){3,}|(?:_[ \t]*){3,})$")
SETEXT_RE = re.compile(r" {0,3}(?:=+|-+)[ \t]*$")
LINK_DEFINITION_RE = re.compile(
    r" {0,3}\[[^\]]+\]:[ \t]*(?:<[^<>\n]*>|[^\s<]\S*)(?:[ \t]+(?:\"[^\"]*\"|'[^']*'|\([^()]*\)))?[ \t]*$"
)
DELIMITER_ROW_RE = re.compile(r" {0,3}\|?[ \t]*:?-+:?[ \t]*(?:\|[ \t]*:?-+:?[ \t]*)*\|?[ \t]*$")
HTML_BLOCK_TAGS = (
    "address|article|aside|base|basefont|blockquote|body|caption|center|col|colgroup|dd|details|dialog|dir|div|dl|dt|"
    "fieldset|figcaption|figure|footer|form|frame|frameset|h1|h2|h3|h4|h5|h6|head|header|hr|html|iframe|legend|li|"
    "link|main|menu|menuitem|nav|noframes|ol|optgroup|option|p|param|search|section|summary|table|tbody|td|tfoot|"
    "th|thead|title|tr|track|ul"
)
_ATTRIBUTE = r"\s+[A-Za-z_:][\w.:-]*(?:\s*=\s*(?:\"[^\"]*\"|'[^']*'|[^\s\"'=<>`]+))?"


@dataclass(frozen=True)
class HtmlBlock:
    """An HTML block kind of CommonMark: how it starts, how it ends (None: at the next blank line) and whether it may
    interrupt a paragraph."""

    start: re.Pattern[str]
    end: re.Pattern[str] | None
    interrupts: bool


HTML_BLOCKS = (
    HtmlBlock(
        re.compile(r" {0,3}<(?:script|pre|style|textarea)(?:\s|>|$)", re.I),
        re.compile(r"</(?:script|pre|style|textarea)>", re.I),
        True,
    ),
    HtmlBlock(re.compile(r" {0,3}<!--"), re.compile(r"-->"), True),
    HtmlBlock(re.compile(r" {0,3}<\?"), re.compile(r"\?>"), True),
    HtmlBlock(re.compile(r" {0,3}<![A-Za-z]"), re.compile(r">"), True),
    HtmlBlock(re.compile(r" {0,3}<!\[CDATA\["), re.compile(r"\]\]>"), True),
    HtmlBlock(re.compile(rf" {{0,3}}</?(?:{HTML_BLOCK_TAGS})(?:\s|/?>|$)", re.I), None, True),
    HtmlBlock(
        re.compile(rf" {{0,3}}(?:<[A-Za-z][A-Za-z0-9-]*(?:{_ATTRIBUTE})*\s*/?>|</[A-Za-z][A-Za-z0-9-]*\s*>)\s*$"),
        None,
        False,
    ),
)

# Inline spans no sentence boundary lies in: link destinations with their title, HTML tags and autolinks.
DESTINATION_RE = re.compile(
    r"\]\((?:<[^>\n]*>|(?:[^()\s]|\([^()\s]*\))*)(?:\s+(?:\"[^\"]*\"|'[^']*'|\([^()]*\)))?\s*\)"
)
TAG_RE = re.compile(
    r"<(?:[A-Za-z][A-Za-z0-9-]*(?:\s[^<>]*)?/?|/[A-Za-z][A-Za-z0-9-]*\s*|!--.*?--"
    r"|[A-Za-z][A-Za-z0-9+.-]{1,31}:[^<>\s]*|[^<>\s@]+@[^<>\s@]+)>",
    re.S,
)
BACKTICKS_RE = re.compile(r"`+")
# Closing and opening quotes, brackets and emphasis around a sentence boundary (typographic quotes as escapes).
CLOSERS = frozenset(")]\"'\u201d\u2019\u00bb*_")
OPENERS = frozenset("*_\"'([\u201c\u201e\u2018\u00ab")
# What separates the word before a `.` from the text before it: whitespace, opening brackets, quotes and emphasis.
WORD_SPLIT_RE = re.compile("[\\s(\\[\"'\u201c\u201e\u2018\u00ab*_]")


@dataclass(frozen=True)
class Line:
    """One physical line: its number (1-based), its text, its kind and where its content starts."""

    number: int
    text: str
    kind: str  # prose, heading, code, html, table, blank, front-matter, link-definition, break
    start: int  # index of the content in `text` (behind block quote and list markers)
    paragraph: int = -1  # the paragraph a prose line belongs to


@dataclass
class _Container:
    quote: bool
    indent: int = 0  # the content indent of a list item


def _indent(text: str) -> int:
    return len(text) - len(text.lstrip(" "))


def _item_allowed(item: re.Match[str], rest: str, leaf: str | None) -> bool:
    """A list item may start here: no thematic break, and inside a paragraph only a non-empty one, an ordered one only
    at 1."""
    if THEMATIC_RE.match(rest):
        return False
    if leaf != "paragraph":
        return True
    return bool(rest[item.end() :].strip()) and (item.group(2) in "-+*" or item.group(2)[:-1] == "1")


def block_start(rest: str) -> bool:
    """`rest` is blank or starts a block that interrupts a paragraph, so it is no continuation line of one."""
    item = ITEM_RE.match(rest)
    return bool(
        not rest.strip()
        or QUOTE_RE.match(rest)
        or (item is not None and _item_allowed(item, rest, "paragraph"))
        or FENCE_RE.match(rest)
        or HEADING_RE.match(rest)
        or THEMATIC_RE.match(rest)
        or any(kind.interrupts and kind.start.match(rest) for kind in HTML_BLOCKS)
    )


@dataclass
class _Scanner:
    """The state of `scan` while it walks the lines."""

    raw: list[str]
    lines: list[Line] = field(default_factory=list)
    stack: list[_Container] = field(default_factory=list)
    leaf: str | None = None  # paragraph, fence, code, html, table
    fence: str = ""
    html_end: re.Pattern[str] | None = None
    paragraph: int = -1

    def run(self) -> list[Line]:
        index = 0
        if self.raw[:1] == ["---"]:
            end = next((i for i in range(1, len(self.raw)) if self.raw[i] in ("---", "...")), None)
            if end is not None:
                self.lines = [Line(i + 1, self.raw[i], "front-matter", 0) for i in range(end + 1)]
                index = end + 1
        for line in self.raw[index:]:
            self._line(line)
        return self.lines

    def _add(self, kind: str, start: int, paragraph: int = -1) -> None:
        number = len(self.lines)
        self.lines.append(Line(number + 1, self.raw[number], kind, start, paragraph))

    def _line(self, line: str) -> None:
        matched, pos = self._continued(line)
        rest = line[pos:]
        if self._leaf_goes_on(matched == len(self.stack), pos, rest):
            return
        if self.leaf == "paragraph" and matched < len(self.stack) and not block_start(rest):
            self._add("prose", pos + len(rest) - len(rest.lstrip()), self.paragraph)  # a lazy continuation line
            return
        if matched < len(self.stack):
            del self.stack[matched:]
            self.leaf = None
        pos = self._open(line, pos)
        rest = line[pos:]
        rules = (self._blank, self._indented_code, self._fence, self._setext, self._heading, self._html, self._row)
        if not any(rule(rest, pos) for rule in rules):
            self._prose(rest, pos)

    def _continued(self, text: str) -> tuple[int, int]:
        """How many open containers the line continues, and where its rest starts."""
        pos = 0
        for matched, container in enumerate(self.stack):
            rest = text[pos:]
            if container.quote:
                found = QUOTE_RE.match(rest)
                if found is None:
                    return matched, pos
                pos += found.end()
            elif rest.strip():
                if _indent(rest) < container.indent:
                    return matched, pos
                pos += container.indent
        return len(self.stack), pos

    def _leaf_goes_on(self, inside: bool, pos: int, rest: str) -> bool:
        """The line continues the open fence, HTML block or table."""
        if self.leaf == "fence" and inside:
            self._add("code", pos)
            closing = FENCE_RE.match(rest)
            if closing and closing.group(1)[0] == self.fence[0] and len(closing.group(1)) >= len(self.fence):
                self.leaf = None if not rest[closing.end() :].strip() else "fence"
            return True
        if self.leaf == "html" and inside and (self.html_end is not None or rest.strip()):
            self._add("html", pos)
            if self.html_end is not None and self.html_end.search(rest):
                self.leaf = None
            return True
        if self.leaf == "table" and inside and not block_start(rest):
            self._add("table", pos)
            return True
        if self.leaf in ("fence", "html", "table"):
            self.leaf = None
        return False

    def _open(self, line: str, pos: int) -> int:
        """Open the block quotes and list items the line starts; the position behind their markers."""
        while True:
            rest = line[pos:]
            quote = QUOTE_RE.match(rest)
            if quote is not None:
                self.stack.append(_Container(quote=True))
                pos += quote.end()
                self.leaf = None
                continue
            item = ITEM_RE.match(rest)
            if item is None or not _item_allowed(item, rest, self.leaf):
                return pos
            width = len(item.group(1)) + len(item.group(2))
            spaces = len(item.group(3))
            wide = spaces > 4 or not rest[item.end() :].strip()
            self.stack.append(_Container(quote=False, indent=width + (1 if wide else spaces)))
            pos += width + 1 if spaces > 4 else item.end()
            self.leaf = None

    def _blank(self, rest: str, pos: int) -> bool:
        if rest.strip():
            return False
        self._add("blank", pos)
        self.leaf = "code" if self.leaf == "code" else None
        return True

    def _indented_code(self, rest: str, pos: int) -> bool:
        if self.leaf == "paragraph" or _indent(rest) < 4:
            return False
        self._add("code", pos)
        self.leaf = "code"
        return True

    def _fence(self, rest: str, pos: int) -> bool:
        opening = FENCE_RE.match(rest)
        if opening is None or (opening.group(1)[0] == "`" and "`" in rest[opening.end() :]):
            return False
        self._add("code", pos)
        self.leaf, self.fence = "fence", opening.group(1)
        return True

    def _setext(self, rest: str, pos: int) -> bool:
        """A setext underline turns the open paragraph into a heading; a thematic break ends it."""
        if self.leaf == "paragraph" and SETEXT_RE.match(rest):
            for back, line in enumerate(self.lines):
                if line.paragraph == self.paragraph:
                    self.lines[back] = Line(line.number, line.text, "heading", line.start)
            self._add("heading", pos)
        elif THEMATIC_RE.match(rest):
            self._add("break", pos)
        else:
            return False
        self.leaf = None
        return True

    def _heading(self, rest: str, pos: int) -> bool:
        if HEADING_RE.match(rest):
            self._add("heading", pos)
        elif self.leaf != "paragraph" and LINK_DEFINITION_RE.match(rest):
            self._add("link-definition", pos)
        else:
            return False
        self.leaf = None
        return True

    def _html(self, rest: str, pos: int) -> bool:
        may = (k for k in HTML_BLOCKS if k.start.match(rest) and (k.interrupts or self.leaf != "paragraph"))
        kind = next(may, None)
        if kind is None:
            return False
        self._add("html", pos)
        self.html_end = kind.end
        self.leaf = None if kind.end is not None and kind.end.search(rest, 4) else "html"
        return True

    def _row(self, rest: str, pos: int) -> bool:
        """A delimiter row under the last line of the open paragraph makes that line the header of a table."""
        if self.leaf != "paragraph" or not DELIMITER_ROW_RE.match(rest):
            return False
        header = self.lines[-1]
        content = header.text[header.start :]
        if "|" not in content or len(cells(content)) != len(cells(rest)):
            return False
        self.lines[-1] = Line(header.number, header.text, "table", header.start)
        self._add("table", pos)
        self.leaf = "table"
        return True

    def _prose(self, rest: str, pos: int) -> None:
        if self.leaf != "paragraph":
            self.paragraph += 1
        self._add("prose", pos + _indent(rest), self.paragraph)
        self.leaf = "paragraph"


def scan(text: str) -> list[Line]:
    """The lines of `text` with their kinds: a scanner of the CommonMark block structure (with GitHub tables)."""
    raw = text.split("\n")
    if raw[-1] == "":
        raw.pop()
    return _Scanner(raw).run()


def cells(row: str) -> list[str]:
    """The cells of a table row: split at every pipe that no backslash escapes, without the outer pipes."""
    text = row.strip()
    parts = [""]
    escaped = False
    for char in text:
        if char == "|" and not escaped:
            parts.append("")
        else:
            parts[-1] += char
        escaped = char == "\\" and not escaped
    if text.startswith("|"):
        parts = parts[1:]
    if text.endswith("|") and not text.endswith("\\|"):
        parts = parts[:-1]
    return [part.strip() for part in parts]


def _escaped(text: str, index: int) -> bool:
    """The character at `index` follows an odd number of backslashes."""
    count = len(text[:index]) - len(text[:index].rstrip("\\"))
    return count % 2 == 1


def code_spans(text: str) -> list[bool]:
    """For every character of `text`: whether it lies in a code span (its backticks included)."""
    mask = [False] * len(text)
    runs = list(BACKTICKS_RE.finditer(text))
    index = 0
    while index < len(runs):
        opener = runs[index]
        closer = next((j for j in range(index + 1, len(runs)) if len(runs[j].group()) == len(opener.group())), None)
        if closer is None or _escaped(text, opener.start()):
            index += 1
            continue
        for position in range(opener.start(), runs[closer].end()):
            mask[position] = True
        index = closer + 1
    return mask


def protected(text: str) -> list[bool]:
    """For every character of `text`: whether it lies in a code span, a link destination, an HTML tag or an autolink."""
    mask = code_spans(text)
    for pattern in (DESTINATION_RE, TAG_RE):
        for found in pattern.finditer(text):
            if not mask[found.start()]:
                for position in range(found.start() + 1, found.end()):
                    mask[position] = True
    return mask


def boundaries(text: str, mask: Sequence[bool] | None = None) -> list[tuple[int, int]]:
    """The sentence boundaries of `text` as (end of the sentence, start of the next one): the whitespace between."""
    mask = protected(text) if mask is None else mask
    found: list[tuple[int, int]] = []
    for index, char in enumerate(text):
        if char not in ".!?" or mask[index] or _escaped(text, index):
            continue
        end = index + 1
        while end < len(text) and text[end] in CLOSERS and not mask[end]:
            end += 1
        space = end
        while space < len(text) and text[space] in " \t":
            space += 1
        start = space
        while start < len(text) and text[start] in OPENERS:
            start += 1
        if space == end or start == len(text) or not (text[start] == "`" or text[start].isupper()):
            continue
        if char != "." or not _abbreviation(text[:index]):
            found.append((end, space))
    return found


def _abbreviation(before: str) -> bool:
    """The word before a `.` is an abbreviation, a single letter or a number of one or two digits."""
    token = WORD_SPLIT_RE.split(before)[-1]
    letter = len(token) == 1 and token.isalpha()
    return token.lower() in ABBREVIATIONS or letter or (token.isdigit() and len(token) < 3)


def exempt(path: str) -> bool:
    """A file the check skips (`EXEMPT_NAMES`, `EXEMPT_PREFIXES`, `EXEMPT_FILES`)."""
    return Path(path).name.lower() in EXEMPT_NAMES or path.startswith(EXEMPT_PREFIXES) or path in EXEMPT_FILES


def single_token(content: str) -> bool:
    """The content of a line is one token without whitespace (a long URL or path)."""
    return len(content.split()) == 1


def tables(lines: Sequence[Line]) -> Iterator[list[Line]]:
    """The tables of `lines`: each a run of table lines (header, delimiter row, body rows)."""
    block: list[Line] = []
    for line in [*lines, None]:
        if line is not None and line.kind == "table":
            block.append(line)
        elif block:
            yield block
            block = []


def data_rows(path: str, lines: Sequence[Line]) -> tuple[set[int], list[str]]:
    """The line numbers of the data tables (`DATA_TABLES`) of `path`, and the findings of entries without a table."""
    rows: set[int] = set()
    seen: set[str] = set()
    for block in tables(lines):
        header = block[0].text[block[0].start :].strip()
        if (path, header) in DATA_TABLES:
            seen.add(header)
            rows |= {line.number for line in block}
    missing = [
        f"{path}:1: data-table: no table has the header {header!r}; remove its entry from DATA_TABLES"
        for (name, header) in DATA_TABLES
        if name == path and header not in seen
    ]
    return rows, missing


def prose_lines(
    lines: Sequence[Line], masker: Callable[[str], list[bool]] = protected
) -> Iterator[tuple[Line, list[bool]]]:
    """Every prose line with the protected characters of its content (`masker`: `protected` or `code_spans`), found
    in its whole paragraph (a code span or a link may continue on the next line)."""
    groups: dict[int, list[Line]] = {}
    for line in lines:
        if line.kind == "prose":
            groups.setdefault(line.paragraph, []).append(line)
    for group in groups.values():
        mask = masker("\n".join(line.text[line.start :] for line in group))
        offset = 0
        for line in group:
            size = len(line.text) - line.start
            yield line, mask[offset : offset + size]
            offset += size + 1


def findings(path: str, text: str) -> Iterator[str]:
    """`<path>:<line>: <rule>: <reason>` for every line of `text` that breaks a rule."""
    lines = scan(text)
    exempt_rows, missing = data_rows(path, lines)
    yield from missing
    for line in lines:
        long = len(line.text) > LINE_BOUND and line.kind != "code" and line.number not in exempt_rows
        if long and not single_token(line.text[line.start :]):
            yield f"{path}:{line.number}: line-length: {len(line.text)} characters (at most {LINE_BOUND})"
    for line, mask in prose_lines(lines):
        found = boundaries(line.text[line.start :], mask)
        if found:
            column = line.start + found[0][1] + 1
            yield f"{path}:{line.number}: one-sentence-per-line: a new sentence starts at column {column}"
    for line in lines:
        if line.kind != "table" or line.number in exempt_rows or DELIMITER_ROW_RE.match(line.text[line.start :]):
            continue
        for column, cell in enumerate(cells(line.text[line.start :]), 1):
            where = f"{path}:{line.number}: table-prose: cell {column}"
            if len(cell) > CELL_BOUND:
                yield f"{where} has {len(cell)} characters (at most {CELL_BOUND})"
            elif boundaries(cell):
                yield f"{where} holds more than one sentence"


def tracked(root: Path) -> list[str]:
    """Every git-tracked `*.md` file below `root`, or every `*.md` file when `root` is no git checkout."""
    listed = subprocess.run(
        ["git", "-C", str(root), "ls-files", "-z", "--", "*.md"], capture_output=True, check=False, text=True
    )
    if listed.returncode == 0:
        return sorted(name for name in listed.stdout.split("\0") if name)
    return sorted(
        path.relative_to(root).as_posix()
        for path in root.rglob("*.md")
        if not {".git", "node_modules"}.intersection(path.relative_to(root).parts)
    )


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="The layout of Markdown files (ADR-1040).")
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("files", nargs="*")
    args = parser.parse_args(argv)
    names = [name for name in args.files or tracked(args.root) if not exempt(name) and (args.root / name).is_file()]
    found = [line for name in names for line in findings(name, (args.root / name).read_text(encoding="utf-8"))]
    for line in found:
        print(line, file=sys.stderr)
    print(f"markdown: {len(names)} files, {len(found)} findings (ADR-1040)")
    return 1 if found else 0


if __name__ == "__main__":
    raise SystemExit(main())
