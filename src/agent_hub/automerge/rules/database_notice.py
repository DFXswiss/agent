"""The database change notice of the private API repository, judged by the hub (ADR-3826): a copy of the rule of that
repository's `scripts/db-schema/pr-check.js` (`evaluate`, `MARKER`) and of the treatment of a cut file list by its
workflow `.github/workflows/db-change-notice.yaml`, in Python and with the JavaScript's behaviour kept exactly.

Why the hub judges it: that repository's trusted `.github/pr-guard.json` requires that workflow and its check
`Database change notice`, but the platform runs the light checks of that repository itself
(`agent_hub.coordinator.light.PLATFORM`), the hub dispatches no GitHub workflow there, and no runner takes its jobs. The
check would never run, so every head of the repository waited for it for ever. The hub decides it instead from the
pull request text and the changed files of the very build of the facts (`agent_hub.automerge.hubfacts`, "Control checks
judged by the hub"), so it neither reads GitHub once more nor runs any code of the pull request.

The rule (`evaluate`):

- A trigger is a changed `migration/<name>.js` directly in `migration/`, not below `migration/seed/`; a rename counts
  under its old name too. Each trigger is named once, by its new name, in the order of the list.
- A list of changed files that may be cut or did not read (`judge` with `files` None, `hubfacts.changed_files`) is a
  trigger as well (`TRUNCATED_FILE_LIST`, the name the workflow adds for it).
- With a trigger the exact line `MARKER` must stand in the visible part of the text (`marker_is_visible`): text inside
  `<details>`, HTML comments, fenced and indented code, inline code spans, an HTML tag's attributes and an image's alt
  text does not count; the variation selector 16 (`U+FE0F`) is left out on both sides.
- A pull request into another base than the one the workflow judges needs no notice (`judge`): the workflow passes it.

Where the hub judges it is no constant of this module but the organization's setting per repository and target branch
(`agent_hub.automerge.mergerules`, the field `database_notice` of the merge rule, ADR-3826 amendment of 2026-12-28):
the bases whose rule selects the notice are the bases the workflow judges, and a pull request of that repository into any
other base passes, as the workflow passes it. A repository without such a rule is judged not at all (`judge` answers
None). The build of the facts, the light-check rule of the gate and, through the facts, the coordinator take the one
selection the build read (`mergerules.noticing`).

The judgement stands in for the run of the workflow only while the trusted lifecycle names exactly the one check this
module implements for it (`stands_for`): with another job beside it, or a renamed one, the workflow stays required and
the head waits for its run.

What is JavaScript and not Python, kept: `\\s` and `trim()` are JavaScript's whitespace (`WS`, `_trim`), not Python's
`str.isspace`; `.` stops at every line terminator of JavaScript and `$` without the flag `m` is the end of the text
only; `/i` folds ASCII letters only (`re.ASCII`); `split(/\\r?\\n/)` is no `splitlines`. The JavaScript's regular
expressions that may backtrack over a whole 64 KiB text are written out as scans that read each character a bounded
number of times (`_fence_marker`, `_strip_tags`, `_strip_images`, `_Runs`, `_Ahead`), so a text of 64 KiB is judged in
linear time.

`CHECK`: the one control check this module implements, the path of the workflow the trusted lifecycle may require and
the name of its check.
"""

from __future__ import annotations

import re
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

MARKER = "\u26a0\ufe0f \U0001f5c4\ufe0f Attention: database change"
"""The line the visible text must hold, with its variation selectors (`pr-check.js`, `MARKER`)."""
SELECTOR = "\ufe0f"
TRUNCATED_FILE_LIST = "src/(file list truncated by the GitHub API).ts"
"""The name the workflow adds to a file list that may be cut (`pr-check.js`, `TRUNCATED_FILE_LIST`)."""
MISSING = "notice_missing"
"""The reason of a failed judgement, as the tree of the merge conditions names it."""


@dataclass(frozen=True)
class Check:
    """A control check the hub judges: the workflow file and the name of its check run."""

    path: str
    name: str


CHECK = Check(".github/workflows/db-change-notice.yaml", "Database change notice")
"""The control check this module implements (module docstring); which repositories and bases it judges is the
organization's setting (`agent_hub.automerge.mergerules.noticing`)."""


@dataclass(frozen=True)
class Judged:
    """The hub's judgement of the check of one head: `ok` passes it; `triggers` are the files that require the notice,
    `required` whether any does."""

    check: Check
    required: bool
    ok: bool
    triggers: tuple[str, ...]


WS = (
    "\t\n\v\f\r \u00a0\u1680"
    + "".join(chr(code) for code in range(0x2000, 0x200B))
    + "\u2028\u2029\u202f\u205f\u3000\ufeff"
)
"""JavaScript's `\\s` and the characters its `trim()` removes (WhiteSpace and LineTerminator of ECMAScript)."""
_WS_CLASS = "[" + "".join(f"\\u{ord(char):04x}" for char in WS) + "]"
TERMINATORS = "\n\r\u2028\u2029"
"""What JavaScript's `.` does not match and before which its `$` matches with the flag `m`."""


def _trim(text: str) -> str:
    """JavaScript's `String.prototype.trim`."""
    return text.strip(WS)


def _lines(text: str) -> list[str]:
    """JavaScript's `text.split(/\\r?\\n/)`."""
    return re.split(r"\r?\n", text)


# ---------------------------------------------------------------------------------------------- the files


def is_migration_script(filename: str) -> bool:
    """`isMigrationScript`: `migration/<name>.js`, not below `migration/seed/`."""
    if filename.startswith("migration/seed/"):
        return False
    return re.fullmatch(r"migration/[^/]+\.js", filename) is not None


def triggers_database_change(file: object) -> bool:
    """`triggersDatabaseChange`: a migration under its name or the old name of a rename, or the cut list."""
    if not isinstance(file, Mapping):
        return False
    filename = file.get("filename")
    if not isinstance(filename, str) or not filename:
        return False
    if filename == TRUNCATED_FILE_LIST:
        return True
    names = [name for name in (filename, file.get("previous_filename")) if isinstance(name, str) and name]
    return any(is_migration_script(name) for name in names)


# ---------------------------------------------------------------------------------------------- fences


_MARKS = frozenset("-*+>")
_DIGITS = frozenset("0123456789")


_AFTER = ("t", 0)
"""The state after a mark of a unit: its `\\s*`, from which the next unit or the final spaces may begin."""


def _prefix_step(state: tuple[str, int], char: str) -> tuple[str, int] | None:
    """The state of `_container_prefix` after one more character, None where the prefix cannot go on: ("u", k) k
    leading whitespace of a unit, ("d", j) j digits of a number, `_AFTER`, ("f", k) k final spaces."""
    kind, count = state
    found: tuple[str, int] | None = None
    if kind == "t":
        found = _AFTER if char in WS else None
    elif kind == "u":
        if char in WS and count < 3:
            found = ("u", count + 1)
        elif char in _MARKS:
            found = _AFTER
        elif char in _DIGITS:
            found = ("d", 1)
    elif kind == "d":
        if char in _DIGITS and count < 9:
            found = ("d", count + 1)
        elif char in ".)":
            found = _AFTER
    elif char == " " and count < 3:
        found = ("f", count + 1)
    return found


def _container_prefix(text: str) -> bool:
    """Whether all of `text` matches `(?:\\s{0,3}(?:[-*+]|\\d{1,9}[.)]|>)\\s*)*?( {0,3})` of `fenceMarker`, as a set of
    states read once per character (the regular expression may backtrack exponentially in Python)."""
    states: set[tuple[str, int]] = {("u", 0), ("f", 0)}
    for char in text:
        found = {step for state in states if (step := _prefix_step(state, char)) is not None}
        if _AFTER in found:  # a finished unit may start the next one or the final spaces
            found |= {("u", 0), ("f", 0)}
        if not found:
            return False
        states = found
    return any(kind == "f" for kind, _count in states)


@dataclass(frozen=True)
class Fence:
    char: str
    length: int
    info: str


def _fence_marker(line: str) -> Fence | None:
    """`fenceMarker`. A fence can only begin at the first backtick or tilde of the line, since the container prefix
    holds neither; its run is the whole run of that character, and the rest of the line must hold no line terminator
    of JavaScript (`(.*)$`)."""
    at = min((found for found in (line.find("`"), line.find("~")) if found >= 0), default=-1)
    if at < 0:
        return None
    char = line[at]
    end = at
    while end < len(line) and line[end] == char:
        end += 1
    if end - at < 3 or not _container_prefix(line[:at]):
        return None
    info = line[end:]
    if any(terminator in info for terminator in TERMINATORS):
        return None
    if char == "`" and "`" in info:
        return None
    return Fence(char, end - at, info)


# ---------------------------------------------------------------------------------------------- backtick runs


class _Runs:
    """The maximal runs of backticks of a text, each with the start of the next run of the same length: the closer of
    a code span (`advanceHidden`, `stripInlineCode`), found without scanning the rest of the text again."""

    def __init__(self, text: str) -> None:
        self.length: dict[int, int] = {}
        self.closer: dict[int, int] = {}
        starts: list[int] = []
        index = 0
        while True:
            index = text.find("`", index)
            if index < 0:
                break
            end = index
            while end < len(text) and text[end] == "`":
                end += 1
            self.length[index] = end - index
            starts.append(index)
            index = end
        newest: dict[int, int] = {}
        for start in reversed(starts):
            size = self.length[start]
            self.closer[start] = newest.get(size, -1)
            newest[size] = start


# ---------------------------------------------------------------------------------------------- details tags


_DETAILS_ALL_RE = re.compile(
    r"<details(?:" + _WS_CLASS + r"[^>\n]*)?(?:>|(?=[\n\r\u2028\u2029])|\Z)|</details" + _WS_CLASS + r"*>",
    re.IGNORECASE | re.ASCII,
)
"""`stripDetails`' expression over the whole text (flag `m`: `$` also before each line terminator of JavaScript). Each
match ends at the first `>`, line feed or the end, and a start that fails reads only its own whitespace, so `finditer`
reads the text once."""
_DETAILS_BLOCK_RE = re.compile(r" {0,3}<details(?:[\t\n\f />]|\Z)", re.IGNORECASE | re.ASCII)
"""`startsDetailsHtmlBlock`."""
_WORD = "details"


def _word_at(line: str, at: int) -> bool:
    """`details` at `at`, its ASCII letters in any case (JavaScript's `/i` without `u` folds no other letter to
    them)."""
    found = line[at : at + len(_WORD)]
    return len(found) == len(_WORD) and all(
        char.isascii() and char.lower() == want for char, want in zip(found, _WORD, strict=True)
    )


def _tag_end(line: str, at: int, closers: list[int]) -> int | None:
    """The end of the tag of `nextDetailsTag`'s expression on one line (no flag `m`) that starts at `at`, None for
    none: `<details` then `>`, the end of the line, or whitespace and everything up to the first `>` or the end; or
    `</details`, whitespace and `>`. `closers` holds for each position the first `>` at or after it."""
    if line.startswith("</", at) and _word_at(line, at + 2):
        index = at + 2 + len(_WORD)
        while index < len(line) and line[index] in WS:
            index += 1
        return index + 1 if index < len(line) and line[index] == ">" else None
    if not _word_at(line, at + 1):
        return None
    index = at + 1 + len(_WORD)
    if index == len(line):
        return index
    if line[index] == ">":
        return index + 1
    if line[index] in WS:
        close = closers[index + 1]
        return close + 1 if close < len(line) else len(line)
    return None


class _Ahead:
    """The next place of something in one line at or after an index (`find`: its place and end, or None), searched
    again only once the index passed the place found last: the loop of `advanceHidden` asks after every step, and a
    search each time would read the line again and again."""

    def __init__(self, find: Any) -> None:
        self.find = find
        self.since = -1
        self.found: tuple[int, int] | None = None

    def at(self, index: int) -> tuple[int, int] | None:
        if self.since < 0 or (self.found is not None and self.found[0] < index):
            self.since, self.found = index, self.find(index)
        return self.found


def _advance_hidden(line: str, in_comment: bool, depth: int) -> tuple[bool, int]:
    """`advanceHidden`: whether a comment stays open after the line and the depth of the disclosures."""
    runs = _Runs(line)
    closers = _next_of(line, ">")

    def seek(text: str) -> Any:
        def find(index: int) -> tuple[int, int] | None:
            found = line.find(text, index)
            return None if found < 0 else (found, found + len(text))

        return find

    def tag_from(index: int) -> tuple[int, int] | None:
        while (at := line.find("<", index)) >= 0:
            end = _tag_end(line, at, closers)
            if end is not None:
                return at, end
            index = at + 1
        return None

    comments, ticks, tags = _Ahead(seek("<!--")), _Ahead(seek("`")), _Ahead(tag_from)
    index = 0
    while index < len(line):
        if not in_comment and line[index] == "`":
            size, close = runs.length[index], runs.closer[index]
            index = index + size if close < 0 else close + size
            continue
        if in_comment:
            end = line.find("-->", index)
            if end < 0:
                return True, depth
            in_comment = False
            index = end + 3
            continue
        comment, tag, tick = comments.at(index), tags.at(index), ticks.at(index)
        places = [found[0] for found in (comment, tag, tick) if found is not None]
        if not places:
            break
        first = min(places)
        if tick is not None and tick[0] == first:
            index = first
            continue
        if comment is not None and comment[0] == first:
            in_comment = True
            index = first + 4
            continue
        assert tag is not None
        depth = depth + 1 if line[tag[0] + 1] != "/" else max(depth - 1, 0)
        index = tag[1]
    return in_comment, depth


# ---------------------------------------------------------------------------------------------- the strips


def _strip_fences(text: str) -> str:
    """`stripFences`."""
    kept: list[str] = []
    open_fence: Fence | None = None
    in_comment, depth, raw_html = False, 0, False
    after_blank, after_indented = True, False
    for line in _lines(text):
        marker = _fence_marker(line)
        if open_fence is not None:
            closes = (
                marker is not None
                and marker.char == open_fence.char
                and marker.length >= open_fence.length
                and _trim(marker.info) == ""
            )
            if closes:
                open_fence = None
            continue
        blank = _trim(line) == ""
        if blank:
            raw_html = False
        indented = line.startswith(("\t", "    "))
        if not blank and indented and (after_blank or after_indented):
            kept.append(line)
            after_blank, after_indented = False, True
            continue
        comment_at_start = in_comment
        if marker is not None and not in_comment and not raw_html:
            open_fence = marker
            continue
        kept.append(line)
        in_comment, depth = _advance_hidden(line, in_comment, depth)
        if not blank and not comment_at_start and _DETAILS_BLOCK_RE.match(line) is not None:
            raw_html = True
        after_blank, after_indented = blank, False
    return "\n".join(kept)


def _strip_inline_code(text: str) -> str:
    """`stripInlineCode`: each closed span removed, a NUL between text on both sides of it."""
    runs = _Runs(text)
    kept: list[str] = []
    length = 0
    index = 0
    while index < len(text):
        tick = text.find("`", index)
        if tick < 0:
            kept.append(text[index:])
            break
        if tick > index:
            kept.append(text[index:tick])
            length += tick - index
            index = tick
        size = runs.length[index]
        close = runs.closer[index]
        if close < 0:
            kept.append(text[index : index + size])
            length += size
            index += size
            continue
        after = close + size
        if length > 0 and after < len(text):
            kept.append("\0")
            length += 1
        index = after
    return "".join(kept)


def _atx_heading(line: str) -> bool:
    return re.match(r" {0,3}#{1,6}(?:[ \t]|\Z)", line) is not None


def _leading_spaces(line: str) -> int | None:
    """The spaces before the first other character, None for more than three (` {0,3}` then a character that is no
    space)."""
    count = len(line) - len(line.lstrip(" "))
    return count if count <= 3 else None


def _thematic_break(line: str) -> bool:
    """`isThematicBreak`: three or more of one of `-`, `_`, `*`, with spaces and tabs between and after them only."""
    spaces = _leading_spaces(line)
    if spaces is None:
        return False
    rest = line[spaces:]
    if not rest or rest[0] not in "-_*":
        return False
    return all(char in (rest[0], " ", "\t") for char in rest) and rest.count(rest[0]) >= 3


def _setext_underline(line: str) -> bool:
    """`isSetextUnderline`: a run of `=` or one or two `-`, then spaces and tabs only."""
    spaces = _leading_spaces(line)
    if spaces is None:
        return False
    rest = line[spaces:]
    if not rest or rest[0] not in "=-":
        return False
    char = rest[0]
    end = len(rest) - len(rest.lstrip(char))
    if char == "-" and end > 2:
        return False
    return all(item in " \t" for item in rest[end:])


def _strip_code(text: str) -> str:
    """`stripCode`: indented code blocks emptied, then the inline code spans of each paragraph."""
    kept: list[str] = []
    after_blank, after_paragraph, after_indented = True, False, False
    for line in _lines(text):
        blank = _trim(line) == ""
        indented = line.startswith(("\t", "    "))
        if not blank and indented and (after_blank or after_indented):
            kept.append("")
            after_blank, after_paragraph, after_indented = False, False, True
            continue
        kept.append(line)
        heading, rule = _atx_heading(line), _thematic_break(line)
        closes = after_paragraph and _setext_underline(line)
        after_blank = blank or heading or rule or closes
        after_paragraph = not blank and not heading and not rule and not closes
        after_indented = False
    parts = re.split(r"(\n[ \t]*\n)", "\n".join(kept))
    return "".join(_strip_inline_code(part) if index % 2 == 0 else part for index, part in enumerate(parts))


def _strip_comments(text: str) -> str:
    """`stripComments`: an unclosed comment hides the rest."""
    kept: list[str] = []
    cursor = 0
    while cursor < len(text):
        start = text.find("<!--", cursor)
        if start < 0:
            kept.append(text[cursor:])
            break
        kept.append(text[cursor:start])
        end = text.find("-->", start + 4)
        if end < 0:
            return "".join(kept)
        cursor = end + 3
    return "".join(kept)


def _strip_details(text: str) -> str:
    """`stripDetails`: everything inside disclosures by depth; an unclosed one hides the rest."""
    kept: list[str] = []
    cursor = depth = 0
    for tag in _DETAILS_ALL_RE.finditer(text):
        if depth == 0:
            kept.append(text[cursor : tag.start()])
        depth = depth + 1 if tag.group(0)[1] != "/" else max(depth - 1, 0)
        cursor = tag.end()
    if depth == 0:
        kept.append(text[cursor:])
    return "".join(kept)


def _next_of(text: str, chars: str) -> list[int]:
    """For each position the first position at or after it that holds one of `chars`, `len(text)` for none."""
    found = [len(text)] * (len(text) + 1)
    for index in range(len(text) - 1, -1, -1):
        found[index] = index if text[index] in chars else found[index + 1]
    return found


def _strip_tags(text: str) -> str:
    """`.replace(/<\\/?[A-Za-z](?:"[^"]*"|'[^']*'|[^'"<>])*>/g, '')`. The attribute part is decided by its position
    alone (a quote jumps to its closer, `>` ends, `<` or the end fails), so its end is computed once per position from
    the end of the text."""
    size = len(text)
    double, single = _next_of(text, '"'), _next_of(text, "'")
    end = [-1] * (size + 1)  # the end of a tag whose attributes start at the position, -1 for none
    for index in range(size - 1, -1, -1):
        char = text[index]
        if char == ">":
            end[index] = index + 1
        elif char == "<":
            end[index] = -1
        elif char in "\"'":
            close = (double if char == '"' else single)[index + 1] if index + 1 <= size else size
            end[index] = end[close + 1] if close < size else -1
        else:
            end[index] = end[index + 1]
    kept: list[str] = []
    index = 0
    while index < size:
        at = text.find("<", index)
        if at < 0:
            kept.append(text[index:])
            break
        kept.append(text[index:at])
        start = at + 2 if at + 1 < size and text[at + 1] == "/" and at + 2 < size and _letter(text[at + 2]) else at + 1
        if start < size and _letter(text[start]) and end[start + 1] >= 0:
            index = end[start + 1]
            continue
        kept.append("<")
        index = at + 1
    return "".join(kept)


def _letter(char: str) -> bool:
    return ("a" <= char <= "z") or ("A" <= char <= "Z")


def _strip_images(text: str) -> str:
    """`.replace(/!\\[[^\\]]*\\](?:\\([^)]*\\)|\\[[^\\]]*\\])/g, '')`, each start decided by the next `]` and `)`."""
    size = len(text)
    bracket, paren = _next_of(text, "]"), _next_of(text, ")")
    kept: list[str] = []
    index = 0
    while index < size:
        at = text.find("![", index)
        if at < 0:
            kept.append(text[index:])
            break
        close = bracket[at + 2]
        after = close + 1
        end = -1
        if close < size and after < size:
            if text[after] == "(" and paren[after + 1] < size:
                end = paren[after + 1] + 1
            elif text[after] == "[" and bracket[after + 1] < size:
                end = bracket[after + 1] + 1
        if end < 0:
            kept.append(text[index : at + 1])
            index = at + 1
            continue
        kept.append(text[index:at])
        index = end
    return "".join(kept)


def marker_is_visible(body: str) -> bool:
    """`markerIsVisible`."""
    visible = _strip_images(_strip_tags(_strip_details(_strip_comments(_strip_code(_strip_fences(body))))))
    expected = MARKER.replace(SELECTOR, "")
    return any(_trim(line.replace(SELECTOR, "")) == expected for line in _lines(visible))


def evaluate(body: object, files: object) -> tuple[bool, bool, tuple[str, ...]]:
    """`evaluate`: `(required, ok, triggers)` of a text and a list of changed files as GitHub names them."""
    text = "" if body is None else body if isinstance(body, str) else str(body)
    listed = files if isinstance(files, Sequence) and not isinstance(files, str) else ()
    triggers: list[str] = []
    for file in listed:
        if triggers_database_change(file) and file["filename"] not in triggers:
            triggers.append(file["filename"])
    required = bool(triggers)
    return required, not required or marker_is_visible(text), tuple(triggers)


def stands_for(config: Mapping[str, Any], check: Check = CHECK) -> bool:
    """Whether the hub's judgement can stand in for the run of the workflow of `check` (module docstring): the trusted
    lifecycle names exactly the one check of that workflow the judgement implements among its `required_checks`. A
    workflow with another job beside it, a renamed job, or no named check at all stays required."""
    lifecycle = config.get("lifecycle")
    named = lifecycle.get("required_checks") if isinstance(lifecycle, Mapping) else None
    found = named.get(check.path) if isinstance(named, Mapping) else None
    return isinstance(found, (list, tuple)) and list(found) == [check.name]


def lifted(config: Mapping[str, Any], path: str) -> Mapping[str, Any]:
    """The trusted configuration without the workflow `path` among what its lifecycle requires (`required_workflows`,
    `conditional_workflows`, `required_checks`): what remains to be required once the hub's judgement stands in for
    the missing run of that workflow (`agent_hub.automerge.hubfacts`, `gate.light_passes`). Unchanged unless the
    judgement can stand in for it (`stands_for`), so an additional or renamed job keeps the workflow required."""
    lifecycle = config.get("lifecycle")
    if not isinstance(lifecycle, Mapping) or path != CHECK.path or not stands_for(config):
        return config
    named = lifecycle.get("required_checks", {})
    kept = {
        **lifecycle,
        "required_workflows": [found for found in lifecycle.get("required_workflows", []) if found != path],
        "conditional_workflows": [
            found
            for found in lifecycle.get("conditional_workflows", [])
            if not (isinstance(found, Mapping) and found.get("workflow") == path)
        ],
        "required_checks": {
            found: names for found, names in (named.items() if isinstance(named, Mapping) else ()) if found != path
        },
    }
    return {**config, "lifecycle": kept}


def judge(
    bases: Collection[str], *, base_ref: str, body: object, files: Sequence[Mapping[str, Any]] | None
) -> Judged | None:
    """The hub's judgement of `CHECK` for a pull request into `base_ref`, None where the repository's setting selects it
    for no base (`bases` empty, `mergerules.noticing`): a pull request into another base than the selected ones
    passes, as the workflow passes it; else the workflow's treatment of a cut list (`files` None), then `evaluate`."""
    if not bases:
        return None
    if base_ref not in bases:
        return Judged(CHECK, False, True, ())
    listed = [*(files or ()), *(() if files is not None else ({"filename": TRUNCATED_FILE_LIST},))]
    required, ok, triggers = evaluate(body, listed)
    return Judged(CHECK, required, ok, triggers)
