"""The external image rules at the central executor (ADR-538 section 4c, amendment of #1632; spec 16 section 18.8).

An external image rule (`kind` `external`, `agent_runner.crypto.centralsecrets.buildrule`) builds a third party's
source from a recipe directory of the rule's repository (`path`): its `Dockerfile` and its `build.conf`. The executor
checks everything before it builds and after the build, and every check fails closed with its code:

- **build.conf** (`parse_conf`): UTF-8 lines `KEY=VALUE` (blank lines and `#` comments of any text), read and never
  sourced; exactly the keys `REPO`, `TAG`, `COMMIT`, `REVISION` and `IMAGE`, each once - `REPO` a git URL of the form
  of the rule's `sources`, `TAG` a tag name, `COMMIT` the full 40 hex of a commit (a short SHA is refused), `REVISION`
  a number from 1, `IMAGE` the image repository `<namespace>/<name>` (`build_conf_invalid`). `REPO` must be one of the
  rule's signed `sources` (`source_not_allowed`) and `IMAGE` the rule's `image` (`build_conf_image`).
- **The Dockerfile** (`check_dockerfile`): every `FROM`, `COPY --from`, `ADD --from`, `RUN --mount=...,from=` and
  the frontend a syntax directive names - found as BuildKit v0.29.0 finds it (`syntax_of`: after a BOM and a `#!`
  line, `#` and `//` directives, a JSON object's `syntax`) - names its image by digest (`@sha256:<64 hex>`, no
  variable) or an earlier stage (`from_unpinned`); a mount spec is read as BuildKit's CSV (`mount_fields`, its keys in
  any case), and one BuildKit could not read is refused; a JSON object or a Dockerfile without `FROM` is refused
  (`build_conf_invalid`); every `cargo build` or `cargo install`, in a `RUN` of the shell or the exec form, passes
  `--locked` or `--frozen` (`cargo_unlocked`).
- **The source** (`Git`): the tag `TAG` on the source remote resolves - peeled, as `git ls-remote` names an annotated
  tag's commit - to exactly `COMMIT` (`source_tag_moved`; a tag that does not exist is `source_tag_missing`); the source
  is fetched at `COMMIT` and its checked-out head must be `COMMIT` (`source_commit_mismatch`). The fetch is anonymous
  over `https`; no credential is used.
- **The head archive** (`head_archive`): `build/source/` (the source tree without `.git`) and `build/recipe/` (the
  recipe directory of the rule's head, `extract_recipe`) as one `.tar.gz`, at most `HEAD_BYTES`; the build VM unpacks it
  without the top directory (`agent_runner.ci.area.UNPACK_SCRIPT`) and runs `agent_runner.ci.build.external_command`.
- **The image** (`check_image`, after `publish.check_archive` with its `linux/arm64` check): the configuration's `User`
  is a numeric uid other than 0, optionally with a numeric gid, never a name (`is_root`, `image_user_root`); the
  labels `org.opencontainers.image.revision`, `.version` and `.source` are `COMMIT`, `TAG` and `REPO`
  (`image_label_mismatch`); the index names an SPDX or CycloneDX SBOM (`sbom_missing`) and a scan (`scan_missing`)
  by its annotations, both blobs of the archive; the scan (`grype`'s JSON) has no finding of the rule's `fail_on` or
  above (`scan_finding`).
- **The revision tag** (`revision_tag`): `<TAG>-<COMMIT[:8]>-r<REVISION>`, immutable: written once, never with another
  digest (`revision_tag_bound`), never `latest`.
"""

from __future__ import annotations

import gzip
import io
import json
import os
import re
import shutil
import subprocess
import tarfile
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import IO, Any

from agent_runner.central.builds import UNREACHABLE, Refused
from agent_runner.ci import publish
from agent_runner.ci.build import (
    REVISION_LABEL,
    SBOM_ANNOTATION,
    SCAN_ANNOTATION,
    SOURCE_LABEL,
    VERSION_LABEL,
)
from agent_runner.crypto.centralsecrets import buildrule

CONF = "build.conf"
DOCKERFILE = "Dockerfile"
CONF_KEYS = frozenset({"REPO", "TAG", "COMMIT", "REVISION", "IMAGE"})
CONF_BYTES = 4096
DOCKERFILE_BYTES = 256 * 1024
RECIPE_BYTES = 16 * 1024 * 1024
"""The largest recipe directory (all its files together)."""
RECIPE_FILES = 256
SBOM_BYTES = 64 * 1024 * 1024
SCAN_BYTES = 64 * 1024 * 1024
TAG_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,99}$")
COMMIT_RE = re.compile(r"^[0-9a-f]{40}$")
REVISION_RE = re.compile(r"^[1-9][0-9]{0,5}$")
DIGEST_RE = re.compile(r"^sha256:[0-9a-f]{64}$")
DIRECTIVE_RE = re.compile(r"([a-zA-Z][a-zA-Z0-9]*)[\t\n\f\r ]*=")
DIRECTIVE_SPACE = "\t\n\f\r "
"""BuildKit's directive after its comment prefix: `directiveRegexp` of `frontend/dockerfile/parser/directives.go` at
v0.29.0, `^([a-zA-Z][a-zA-Z0-9]*)\\s*=\\s*(.+?)\\s*$`, where Go's `\\s` is `[\\t\\n\\f\\r ]` (`DIRECTIVE_SPACE`). Read
in linear time (`directive`): the key and `=` by `DIRECTIVE_RE`, the value stripped of that space (Review 1 of #1771
at 9d5963cf: the whole pattern with `fullmatch` backtracked quadratically over a value's inner space)."""
DIRECTIVES = frozenset({"syntax", "escape", "check"})
"""BuildKit's `validDirectives`: any other key ends the directives."""
DIRECTIVE_PREFIXES = ("#", "//")
"""BuildKit's comment prefixes of `DetectSyntax`, in its order: `#`, then the C-style `//` (`anyFormat`)."""
GO_SPACE = (
    "\t\n\v\f\r \x85\xa0\u1680"
    + "".join(chr(code) for code in range(0x2000, 0x200B))
    + "\u2028\u2029\u202f\u205f\u3000"
)
"""The characters Go's `unicode.IsSpace` takes (`bytes.TrimLeftFunc` after the prefix)."""
CONTINUATION_RE = re.compile(r"([^\\])\\[ \t]*\Z|^\\[ \t]*\Z")
"""BuildKit's `lineContinuationRegex` for the escape `\\` (the only escape a recipe may name, `_check_escape`;
`setEscapeToken` of `frontend/dockerfile/parser/parser.go` at v0.29.0): a final `\\` after another character, or
alone."""
SPLIT_RE = re.compile(r"[\t\v\f\r ]+")
"""BuildKit's `reWhitespace`, which splits an instruction's word from its arguments."""
HEREDOC_RE = re.compile(r"<<")
"""A heredoc of `RUN`, `COPY` or `ADD`: its lines are no instructions to BuildKit, so a recipe takes none."""
FROM_IMAGE_RE = re.compile(r"^[a-z0-9][a-z0-9._/:-]*@sha256:[0-9a-f]{64}$")
CARGO_RE = re.compile(r"(?<![\w-])cargo(?![\w-])")
CARGO_BUILD_RE = re.compile(r"(?<![\w-])(?:build|install|b)(?![\w-])")
"""A cargo build of one command (`cargo_build`): the word `cargo` (`CARGO_RE`) and, anywhere after it, the word
`build`, `install` or `b` - fail closed, so global options before the subcommand (`cargo -q build`, `cargo --color never
build`, `cargo +nightly b`) count as well (Review 1 of #1771); such a command needs `--locked` or `--frozen` as a word
of its own (`LOCKED_WORDS`)."""
LOCKED_WORDS = frozenset({"--locked", "--frozen"})
UNSAFE_MARKS = ("<", ">", "`", "$(", "${")
"""A word holding one of these is a redirection or an expansion: `locked` counts no `--locked` after it."""
COMMAND_RE = re.compile(
    r"""(?:[^;&|\n'"\\# \t\r\f\v]|[ \t\r\f\v]|\\[\s\S]|'[^']*'|"(?:[^"\\]|\\[\s\S])*"|(?<=[^ \t\r\f\v\n;&|])#)*"""
)
"""One command of a shell text (`shell_commands`): everything up to a `;`, `&`, `|` or newline outside quotes or a `#`
that starts a word there (a comment); its alternatives start with different characters, so it never backtracks."""
SHELLS = frozenset({"sh", "bash", "ash", "dash", "zsh", "ksh", "mksh"})
"""The shells whose `-c` makes `shell_parts` check every later word."""
SHELL_SPACE_RE = re.compile(r"[ \t\r\n]*")
SHELL_WORD_RE = re.compile(r"""(?:[^ \t\r\n'"\\]|\\[\s\S]|'[^']*'|"(?:[^"\\]|\\[\s\S])*")+""")
SHELL_PART_RE = re.compile(r"""\\([\s\S])|'([^']*)'|"((?:[^"\\]|\\[\s\S])*)\"""")
SHELL_DOUBLE_ESCAPE_RE = re.compile(r"""\\(["\\])""")
"""`shell_words`: the space between words, one word (its alternatives start with different characters, so the regular
expression never backtracks), its quoted parts and escapes, and the escapes inside `"..."`."""
USER_RE = re.compile(r"([0-9]{1,10})(?::([0-9]{1,10}))?")
"""The only `User` an image may run as: a numeric uid, optionally `:` and a numeric gid, digits only. A name is never
taken - its uid is whatever the image's own `/etc/passwd` says, so `toor` may be uid 0 - nor a sign or a space."""
ID_MAX = 2**31 - 1
"""The largest uid or gid taken: a larger number the runtime cannot read as one is looked up as a name instead."""
SEVERITY_ORDER = {"negligible": 0, "unknown": 0, "low": 1, "medium": 2, "high": 3, "critical": 4}
"""A scan's severities by rank (`grype`'s names, in any case); `negligible` and `unknown` are below `low`."""
CONF_INVALID = "build_conf_invalid"
RECIPE_MISSING = "recipe_missing"
SOURCE_NOT_ALLOWED = "source_not_allowed"
CONF_IMAGE = "build_conf_image"
FROM_UNPINNED = "from_unpinned"
CARGO_UNLOCKED = "cargo_unlocked"
TAG_MISSING = "source_tag_missing"
TAG_MOVED = "source_tag_moved"
COMMIT_MISMATCH = "source_commit_mismatch"
USER_ROOT = "image_user_root"
LABEL_MISMATCH = "image_label_mismatch"
SBOM_MISSING = "sbom_missing"
SCAN_MISSING = "scan_missing"
SCAN_FINDING = "scan_finding"
TAG_BOUND = "revision_tag_bound"
"""The refusal of a revision tag that names another digest already: an immutable tag is never written again."""
OVERSIZED = "oversized"
GIT_TIMEOUT_S = 600.0


@dataclass(frozen=True)
class Conf:
    """The values of a `build.conf` (module docstring)."""

    repo: str
    tag: str
    commit: str
    revision: int
    image: str


def parse_conf(raw: bytes) -> Conf:
    """The values of `build.conf` (module docstring); `Refused(build_conf_invalid)` for any other text."""
    if len(raw) > CONF_BYTES:
        raise Refused(CONF_INVALID)
    try:
        text = raw.decode("utf-8")  # a comment may hold any text; every value is checked against its ASCII form below
    except UnicodeDecodeError:
        raise Refused(CONF_INVALID) from None
    values: dict[str, str] = {}
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        key, sign, value = line.partition("=")
        if not sign or key not in CONF_KEYS or key in values or value != value.strip() or not value:
            raise Refused(CONF_INVALID)
        values[key] = value
    if set(values) != CONF_KEYS:
        raise Refused(CONF_INVALID)
    if (
        buildrule.SOURCE_RE.fullmatch(values["REPO"]) is None
        or TAG_RE.fullmatch(values["TAG"]) is None
        or COMMIT_RE.fullmatch(values["COMMIT"]) is None
        or REVISION_RE.fullmatch(values["REVISION"]) is None
        or buildrule.IMAGE_RE.fullmatch(values["IMAGE"]) is None
    ):
        raise Refused(CONF_INVALID)
    return Conf(values["REPO"], values["TAG"], values["COMMIT"], int(values["REVISION"]), values["IMAGE"])


def check_conf(conf: Conf, rule: Mapping[str, Any]) -> None:
    """`REPO` is one of the rule's signed sources and `IMAGE` its image (module docstring)."""
    if conf.repo not in rule["sources"]:
        raise Refused(SOURCE_NOT_ALLOWED)
    if conf.image != rule["image"]:
        raise Refused(CONF_IMAGE)


def _continued(line: str) -> tuple[str, bool]:
    """BuildKit's `trimContinuationCharacter`: the line without a final `\\` (then blanks or tabs) that is not escaped
    itself, and whether the instruction ends with it."""
    found = CONTINUATION_RE.search(line)
    return (line, True) if found is None else (line[: found.start()] + (found.group(1) or ""), False)


def instructions(text: str) -> Iterator[tuple[str, str]]:
    """`(instruction, arguments)` of each instruction of a Dockerfile as BuildKit v0.29.0 reads them
    (`frontend/dockerfile/parser/parser.go`, `Parse`): lines split at `\\n` only (`scanLines` - never at `\\f`, `\\v`
    or a `\\r`), then every trailing `\\r` and `\\n` dropped before anything else (`processLine`, `trimNewline`:
    `bytes.TrimRight(src, "\\r\\n")`, so a final `\\` before `\\r\\r` still continues); a line's leading space dropped
    and a `#` line dropped (`processLine`, `trimComments`); a final `\\` continues the instruction on the next line,
    where a comment line and a line of space only are skipped (`isComment`, `isEmptyContinuationLine`); the instruction
    word split off at `[\\t\\v\\f\\r ]` (`splitCommand`, `reWhitespace`), in any case."""
    lines = [line.rstrip("\r") for line in text.split("\n")]
    index = 0
    while index < len(lines):
        first = lines[index].lstrip(GO_SPACE)
        index += 1
        line, ended = _continued("" if first.startswith("#") else first)
        if ended and not line:
            continue
        while not ended and index < len(lines):
            raw = lines[index]
            index += 1
            stripped = raw.lstrip(GO_SPACE)
            if not stripped or stripped.startswith("#"):
                continue
            part, ended = _continued(raw)
            line += part
        found = SPLIT_RE.split(line.strip(GO_SPACE), maxsplit=1)
        if found[0]:
            yield found[0].upper(), found[1] if len(found) > 1 else ""


GO_BYTE_SPACE = frozenset({0x09, 0x0A, 0x0B, 0x0C, 0x0D, 0x20, 0x85, 0xA0})
"""The bytes Go's `unicode.IsSpace(rune(byte))` takes: BuildKit reads a flag byte by byte."""


def builder_flags(line: str) -> tuple[str, list[str]]:
    """BuildKit v0.29.0's `extractBuilderFlags` (`frontend/dockerfile/parser/parser.go`): the leading `--` words of an
    instruction's arguments, read byte by byte as BuildKit reads them - a word ends at a byte Go takes for space,
    quotes group, a `\\` takes the next byte, a byte is a character of its own - and the rest of the line after them."""
    data = line.encode("utf-8")
    words: list[str] = []
    pos = 0
    while True:
        while pos < len(data) and data[pos] in GO_BYTE_SPACE:
            pos += 1
        if pos == len(data):
            return "", words
        if data[pos : pos + 2] != b"--":  # the arguments after the flags
            return data[pos:].decode("utf-8", "replace"), words
        word, pos = _flag_word(data, pos)
        if word == "--":  # the end of the flags
            return data[pos:].decode("utf-8", "replace"), words
        words.append(word)  # never empty: it starts with `--`


def _flag_word(data: bytes, pos: int) -> tuple[str, int]:
    """One word of `builder_flags` from `pos`: the word, and the position of the space (or the end) after it."""
    word, quote = "", 0
    while pos < len(data):
        ch = data[pos]
        pos += 1
        if not quote and ch in GO_BYTE_SPACE:
            return word, pos - 1
        if not quote and ch in (0x22, 0x27):
            quote = ch
            continue
        if quote and ch == quote:
            quote = 0
            continue
        if ch == 0x5C:  # `\`: the next byte as it is; a `\` at the end is dropped (and ends a quote)
            if pos == len(data):
                continue
            ch = data[pos]
            pos += 1
        word += chr(ch)
    return word, pos


def _check_source(image: str, stages: set[str], *, index: bool = True) -> None:
    """An image a Dockerfile builds on or copies from: pinned by digest, or an earlier stage by its name (or, where
    `index`, its index); `from_unpinned` otherwise, also for a variable."""
    if "$" in image or (FROM_IMAGE_RE.fullmatch(image) is None and image.casefold() not in stages):
        raise Refused(FROM_UNPINNED)
    if not index and image.isdigit():
        raise Refused(FROM_UNPINNED)


def mount_fields(spec: str) -> list[str]:
    """The fields of a `RUN --mount=` spec as BuildKit v0.29.0 reads them (`instructions.ParseMount`:
    `csvvalue.Fields`, Go's `encoding/csv` rules with the comma `,`): a field that starts with `"` is quoted up to the
    `"` before a `,` or the end, `""` inside it is one `"`; a `"` anywhere else, or text after a closing `"`, is
    BuildKit's parse error, refused here (`build_conf_invalid`, fail closed: Review 2 of #1632, D1)."""
    fields: list[str] = []
    pos, end = 0, len(spec)
    while True:
        if spec.startswith('"', pos):
            field, pos = "", pos + 1
            while True:
                close = spec.find('"', pos)
                if close < 0:
                    raise Refused(CONF_INVALID)
                field += spec[pos:close]
                pos = close + 1
                if spec.startswith('"', pos):  # `""`: one `"`
                    field += '"'
                    pos += 1
                    continue
                if pos != end and spec[pos] != ",":
                    raise Refused(CONF_INVALID)
                break
        else:
            comma = spec.find(",", pos)
            field = spec[pos : end if comma < 0 else comma]
            if '"' in field:
                raise Refused(CONF_INVALID)
            pos = end if comma < 0 else comma
        fields.append(field)
        if pos == end:
            return fields
        pos += 1  # the `,`


def _check_mount(spec: str, stages: set[str], *, flag: bool = True) -> None:
    """`RUN --mount=...,from=<image>`: the image a mount takes its files from (`_check_source`), each field as BuildKit
    reads it (`mount_fields`) and its key in any case, as BuildKit lower-cases it. A word of the line that is no flag to
    BuildKit (`flag` false, the stricter reading of `_check_instruction`) still holds the shell's quotes: its fields are
    split at every `,` with every quote dropped, and never refused as unreadable."""
    fields = mount_fields(spec) if flag else [field.replace('"', "").replace("'", "") for field in spec.split(",")]
    for option in fields:
        key, sign, value = option.partition("=")
        if sign and key.strip().casefold() == "from":
            _check_source(value.strip(), stages)


def _directives(text: str, prefix: str, *, parse: bool = False) -> list[tuple[str, str]]:
    """The directives BuildKit's `DirectiveParser.ParseAll` reads with the comment `prefix`: lines split as Go's
    `bufio.ScanLines` does (at `\n`, a trailing `\r` dropped); each line must start with exactly the prefix, then Go's
    space is trimmed and `DIRECTIVE_RE` must match a known key (`DIRECTIVES`, any case); the first other line ends them,
    and a key seen before ends them too (BuildKit's error, whose directives so far count). With `parse`, each line as
    `parser.Parse` hands it to `possibleParserDirective` (v0.29.0, `processLine`): every trailing `\\r` dropped
    (`trimNewline`), then the line's leading Go space (`trimLeadingWhitespace`), so ` # escape=` is a directive
    there."""
    found: list[tuple[str, str]] = []
    for raw_line in text.split("\n"):
        line = raw_line.rstrip("\r").lstrip(GO_SPACE) if parse else raw_line.removesuffix("\r")
        if not line.startswith(prefix):
            break
        match = directive(line.removeprefix(prefix).lstrip(GO_SPACE))
        key = match[0].lower() if match is not None else None
        if match is None or key not in DIRECTIVES or any(key == seen for seen, _ in found):
            break
        found.append((str(key), match[1]))
    return found


def directive(line: str) -> tuple[str, str] | None:
    """`(key, value)` of a directive line after its prefix, as BuildKit's `directiveRegexp` matches the whole line
    (`DIRECTIVE_RE`), None for no directive: the value is the rest after `=` stripped of `DIRECTIVE_SPACE`; a rest of
    that space only gives its last character other than `\\n` (the pattern's `(.+?)` takes one, and `.` takes no
    `\\n`), an empty rest or a value with a `\\n` inside no directive."""
    match = DIRECTIVE_RE.match(line)
    if match is None:
        return None
    rest = line[match.end() :]
    value = rest.strip(DIRECTIVE_SPACE)
    if not value:
        value = rest.replace("\n", "")[-1:]
    if not value or "\n" in value:
        return None
    return match.group(1), value


def syntax_of(text: str) -> str | None:
    """The frontend image BuildKit v0.29.0 runs for a Dockerfile, as `parser.DetectSyntax` finds it
    (`frontend/dockerfile/parser/directives.go`, `parseDirective(keySyntax, dt, anyFormat=true)`, called by
    `frontend/dockerfile/builder/build.go`): a leading UTF-8 BOM is dropped (`discardBOM`, done by the `utf-8-sig`
    decode of `check_dockerfile`), a first line starting with `#!` is skipped (`discardShebang`), then the `syntax`
    directive of the `#` prefix, else of the `//` prefix - its value up to the first blank -, else the string `syntax`
    of a JSON object document, taken whole; None without one."""
    first, _newline, rest = text.partition("\n")
    body = rest if first.startswith("#!") else text
    for prefix in DIRECTIVE_PREFIXES:
        for key, value in _directives(body, prefix):
            if key == "syntax":
                return value.split(" ", 1)[0]
    document = _json(body.encode("utf-8"))
    if isinstance(document, dict) and isinstance(document.get("syntax"), str):
        return str(document["syntax"])
    return None


def _check_syntax(text: str) -> None:
    """The frontend a Dockerfile names (`syntax_of`) is pinned by digest (`from_unpinned` otherwise), and a JSON
    object is no Dockerfile of a recipe (`build_conf_invalid`): BuildKit would read its `syntax` and nothing else."""
    frontend = syntax_of(text)
    if frontend is not None and FROM_IMAGE_RE.fullmatch(frontend) is None:
        raise Refused(FROM_UNPINNED)
    if isinstance(_json(text.encode("utf-8")), dict):
        raise Refused(CONF_INVALID)


def _check_escape(text: str) -> None:
    """A Dockerfile whose `escape` directive names another character than `\\` is no recipe (`build_conf_invalid`):
    BuildKit then continues lines with that character (`#` directives of `parser.Parse`, v0.29.0), and `instructions`
    joins lines at `\\` only, so an instruction split with it would escape the checks. Looked for wherever BuildKit
    reads directives (`_directives`, both prefixes, with and without a first `#!` line), each line as it is
    (`DetectSyntax`) and without its leading space (`Parse`, which sets the escape: Review 2 at d73d54d5), so fail
    closed."""
    first, _newline, rest = text.partition("\n")
    bodies = (text, rest) if first.startswith("#!") else (text,)
    for body in bodies:
        for prefix in DIRECTIVE_PREFIXES:
            for parse in (False, True):
                found = _directives(body, prefix, parse=parse)
                if any(key == "escape" and value != "\\" for key, value in found):
                    raise Refused(CONF_INVALID)


def check_dockerfile(raw: bytes) -> None:
    """Every image the Dockerfile builds on or copies from - `FROM`, `COPY --from`, `ADD --from`, `RUN --mount=from=`
    and the parser directive `# syntax=` - pinned by digest or an earlier stage, every cargo build `--locked` (module
    docstring)."""
    if len(raw) > DOCKERFILE_BYTES:
        raise Refused(CONF_INVALID)
    try:
        text = raw.decode("utf-8-sig")  # BuildKit's `discardBOM`: one leading BOM is no part of the text
    except UnicodeDecodeError:
        raise Refused(CONF_INVALID) from None
    _check_syntax(text)
    _check_escape(text)
    stages: set[str] = set()
    count = 0
    for word, rest in instructions(text):
        if word == "ONBUILD" or (word in ("RUN", "COPY", "ADD") and HEREDOC_RE.search(rest) is not None):
            raise Refused(CONF_INVALID)  # an instruction inside another, or lines that are no instructions: no recipe
        if word == "FROM":
            _check_from(rest, stages, count)
            count += 1
        else:
            _check_instruction(word, rest, stages)
    if count == 0:
        raise Refused(CONF_INVALID)  # no FROM: nothing a recipe builds


def _check_from(rest: str, stages: set[str], count: int) -> None:
    """A `FROM` (`check_dockerfile`): its image, then its stage named by `AS <name>` and by its index `count`, its words
    as BuildKit reads them (`builder_flags`, then `parseStringsWhitespaceDelimited`: split at `[\\t\\v\\f\\r ]`); a flag
    other than `--platform=` is refused."""
    remaining, flags = builder_flags(rest)
    if any(not flag.startswith("--platform=") for flag in flags):
        raise Refused(FROM_UNPINNED)
    parts = SPLIT_RE.split(remaining) if remaining else []
    if not parts:
        raise Refused(FROM_UNPINNED)
    _check_source(parts[0], stages, index=False)
    if len(parts) == 3 and parts[1].casefold() == "as":
        stages.add(parts[2].casefold())
    elif len(parts) != 1:
        raise Refused(FROM_UNPINNED)
    stages.add(str(count))  # `COPY --from=0` names the first stage


def _check_instruction(word: str, rest: str, stages: set[str]) -> None:
    """Every other instruction (`check_dockerfile`): the images `COPY --from`, `ADD --from` and `RUN --mount=...,from=`
    take files from - each flag as BuildKit reads it (`builder_flags`) and, stricter, every word of the arguments that
    looks like such a flag - and the cargo builds of a `RUN`, in the shell form and in the exec form (`exec_words`)."""
    remaining, flags = builder_flags(rest)
    for index, flag in enumerate(flags + rest.split()):
        if word in ("COPY", "ADD") and flag.startswith("--from="):
            _check_source(flag.removeprefix("--from="), stages)
        if word == "RUN" and flag.startswith("--mount="):
            _check_mount(flag.removeprefix("--mount="), stages, flag=index < len(flags))
    if word != "RUN":
        return
    words = exec_words(remaining)
    if words is None:
        _check_cargo([rest])
        return
    parts = shell_parts(words)  # the exec form runs no shell of its own: its words go to the program as they are
    if parts is not None:
        _check_cargo(parts)
    elif cargo_build(" ".join(words)) and not LOCKED_WORDS.intersection(words):
        raise Refused(CARGO_UNLOCKED)


def _check_cargo(texts: list[str]) -> None:
    """Every cargo build (`cargo_build`) of the shell texts passes `--locked` or `--frozen` as a word of its own command
    (`cargo_unlocked`), fail closed (Reviews 1 of #1771 at 9d5963cf and 838ba3ea): a text is split into commands
    outside quotes, a comment dropped (`shell_commands`); a command's words are read as the shell reads them
    (`shell_words`), and of a command that runs a shell with a `c` option every later word is checked as a text of its
    own (`shell_parts`), so a `--locked` after a script counts for nothing. A cargo build whose words cannot be read -
    quotes that do not close for POSIX, or bash's `$'...'`, where `\\'` is a quote - is refused (Review 1 at 69a90092:
    another shell may read its quotes otherwise, so its `--locked` is no proof)."""
    pending = list(texts)
    while pending:
        for command in shell_commands(pending.pop()):
            if not cargo_build(command):
                continue
            if "$'" in command:  # bash's `$'...'` reads `\'` as a quote: its words cannot be read as POSIX reads them
                raise Refused(CARGO_UNLOCKED)
            try:
                words = shell_words(command)
            except ValueError:  # words that cannot be read: their `--locked` cannot be trusted either
                raise Refused(CARGO_UNLOCKED) from None
            parts = shell_parts(words)
            if parts is not None:
                pending.extend(parts)
            elif not locked(words):
                raise Refused(CARGO_UNLOCKED)


def locked(words: list[str]) -> bool:
    """A word of `LOCKED_WORDS` stands before the first word that holds a redirection or an expansion (`<`, `>`, a
    backtick, `$(` or `${`): after one, the shell may take `--locked` as a file name or expand it away (Review 1 of
    #1771 at f6e61b63), so it counts for nothing there (fail closed)."""
    for word in words:
        if any(mark in word for mark in UNSAFE_MARKS):
            return False
        if word in LOCKED_WORDS:
            return True
    return False


def shell_commands(text: str) -> list[str]:
    """The commands of a shell text in linear time (`COMMAND_RE`): split at `&&`, `||`, `;`, `|`, `&` and a newline
    outside quotes, a comment (a word starting with `#` outside quotes) dropped to the end of its line. From a quote
    that does not close or a final `\\`, the rest is one command."""
    commands: list[str] = []
    pos, end = 0, len(text)
    while True:
        found = COMMAND_RE.match(text, pos)  # `*`: it always matches
        stop = found.end() if found is not None else pos
        if stop == end:
            commands.append(text[pos:])
            return commands
        char = text[stop]
        if char == "#":
            commands.append(text[pos:stop])
            newline = text.find("\n", stop)
            if newline < 0:
                return commands
            pos = newline + 1
        elif char in ";&|\n":
            commands.append(text[pos:stop])
            pos = stop + (2 if text.startswith(("&&", "||"), stop) else 1)
        else:  # a quote that does not close or a final backslash
            commands.append(text[pos:])
            return commands


def shell_words(text: str) -> list[str]:
    """The words of a shell text as `shlex.split` (POSIX) reads them, in linear time (`shlex` reads character by
    character in Python, 0.75 s for one `sh -c` script at `DOCKERFILE_BYTES`): split at ` `, tab, `\\r` and `\\n`;
    outside quotes `\\` takes the next character, `'...'` is taken as it is, inside `"..."` only `\\"` and `\\\\` are
    escapes. A quote that does not close or a final `\\` is `ValueError`, as for `shlex`."""
    words: list[str] = []
    pos, end = 0, len(text)
    while True:
        space = SHELL_SPACE_RE.match(text, pos)  # `*`: it always matches
        pos = space.end() if space is not None else pos
        if pos == end:
            return words
        found = SHELL_WORD_RE.match(text, pos)
        if found is None or (found.end() < end and text[found.end()] not in " \t\r\n"):
            raise ValueError("a quote that does not close or a final backslash")
        words.append(SHELL_PART_RE.sub(_unquoted, found.group()))
        pos = found.end()


def _unquoted(part: re.Match[str]) -> str:
    escaped, single, double = part.groups()
    if escaped is not None:
        return escaped
    if single is not None:
        return single
    return SHELL_DOUBLE_ESCAPE_RE.sub(r"\1", double)


def shell_parts(words: list[str]) -> list[str] | None:
    """The texts to check of a command that runs a shell of `SHELLS` with a `c` option (`-c`, `-ec`, ...): every word
    before that option word as one text, and every word after it, each as a text of its own - whichever of them the
    shell runs as its script, its cargo builds must be locked within it (fail closed: `-c` takes no argument, so `--`,
    `-e` or `-o pipefail` may come before the script). The shell is the first word naming one (by any path, after `env`,
    `exec`, `nohup`, `busybox` or any other word), never an assignment (a word with `=`); the option is the first word
    after it that starts with one `-` and holds a `c`. Since everything before the option is checked as well, a word
    taken for a shell or an option that is none (`--manifest-path /x/sh`, `-pcore`) hides nothing (Review 1 at
    69a90092). None for any other command."""
    shell = next(
        (index for index, word in enumerate(words) if "=" not in word and word.rsplit("/", 1)[-1] in SHELLS), None
    )
    if shell is None:
        return None
    option = next(
        (
            index
            for index in range(shell + 1, len(words))
            if words[index].startswith("-") and not words[index].startswith("--") and "c" in words[index][1:]
        ),
        None,
    )
    if option is None:
        return None
    return [" ".join(words[:option]), *words[option + 1 :]]


def cargo_build(command: str) -> bool:
    """One command is a cargo build (`CARGO_BUILD_RE`), found in linear time: the first word `cargo`, then one search
    for the subcommand after it - never a scan to the end from every `cargo` (Review 2 of #1771: a lazy `cargo.*?build`
    took 56 s on a Dockerfile of `cargo ` words in the executor's event loop)."""
    found = CARGO_RE.search(command)
    return found is not None and CARGO_BUILD_RE.search(command, found.end()) is not None


def exec_words(arguments: str) -> list[str] | None:
    """The words of a `RUN` in the exec form, a JSON array of strings (BuildKit v0.29.0, `parseMaybeJSON`), None for
    the shell form: `RUN ["cargo", "build"]` runs cargo as well (Review 2 of #1632, D3). As BuildKit's `parseJSON`,
    the leading space of Go's `unicode.IsSpace` (`GO_SPACE`, also U+00A0 or U+3000) is dropped before the text is read
    as JSON (Review 1 of #1771)."""
    stripped = arguments.lstrip(GO_SPACE)
    if not stripped.startswith("["):
        return None
    try:
        found = json.loads(stripped)
    except (ValueError, RecursionError):  # nested too deep: BuildKit's decoder gives up too, the shell form is checked
        return None
    if not isinstance(found, list) or not all(isinstance(item, str) for item in found):
        return None
    return [str(item) for item in found]


def check_recipe(conf_raw: bytes | None, dockerfile_raw: bytes | None, rule: Mapping[str, Any]) -> Conf:
    """The checks of the recipe at the rule's head (module docstring): its values, or `Refused` with the code."""
    if conf_raw is None or dockerfile_raw is None:
        raise Refused(RECIPE_MISSING)
    conf = parse_conf(conf_raw)
    check_conf(conf, rule)
    check_dockerfile(dockerfile_raw)
    return conf


def check_bound(bound: str | None, digest: str) -> None:
    """The revision tag names no manifest yet, or exactly `digest` (module docstring); else `revision_tag_bound`."""
    if bound is not None and bound != digest:
        raise Refused(TAG_BOUND)


def revision_tag(conf: Conf) -> str:
    """The immutable revision tag of the image (module docstring)."""
    return f"{conf.tag}-{conf.commit[:8]}-r{conf.revision}"


# -- the source ------------------------------------------------------------------------------------------------------


def peeled(listing: str, tag: str) -> str | None:
    """The commit `git ls-remote <url> refs/tags/<tag> refs/tags/<tag>^{}` names for the tag: the peeled line of an
    annotated tag, else the tag's own; None when the tag is not listed."""
    found: dict[str, str] = {}
    for line in listing.splitlines():
        sha, _, ref = line.partition("\t")
        found[ref.strip()] = sha.strip()
    return found.get(f"refs/tags/{tag}^{{}}") or found.get(f"refs/tags/{tag}")


Runner = Callable[[Sequence[str], Path | None], str]
"""`run(argv, cwd)`: the output of a git command, `Refused(unreachable)` when it failed."""


def run_git(argv: Sequence[str], cwd: Path | None) -> str:
    """One anonymous git command over `https` only, without a terminal prompt or a credential helper and with a time
    limit (module docstring, **The source**)."""
    env = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "HOME": "/nonexistent",
        "GIT_TERMINAL_PROMPT": "0",
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": "/dev/null",
        "GIT_ASKPASS": "/bin/false",
    }
    command = [
        "git",
        "-c",
        "protocol.allow=never",
        "-c",
        "protocol.https.allow=always",
        "-c",
        "credential.helper=",
        *argv,
    ]
    try:
        done = subprocess.run(command, cwd=cwd, env=env, capture_output=True, timeout=GIT_TIMEOUT_S, check=False)
    except (OSError, subprocess.TimeoutExpired):
        raise Refused(UNREACHABLE) from None
    if done.returncode != 0:
        raise Refused(UNREACHABLE)
    return done.stdout.decode("utf-8", errors="replace")


@dataclass
class Git:
    """The source remote of an external rule, read anonymously (module docstring, **The source**)."""

    run: Runner = run_git

    def resolve(self, url: str, tag: str) -> str | None:
        """The commit the tag names on the remote (`peeled`), None for a tag that does not exist."""
        return peeled(self.run(["ls-remote", url, f"refs/tags/{tag}", f"refs/tags/{tag}^{{}}"], None), tag)

    def fetch(self, url: str, commit: str, target: Path) -> None:
        """The source at `commit` checked out into `target` (a new directory); its head must be `commit`."""
        target.mkdir(parents=True)
        self.run(["init", "-q"], target)
        self.run(["fetch", "-q", "--depth", "1", url, commit], target)
        self.run(["-c", "advice.detachedHead=false", "checkout", "-q", "FETCH_HEAD"], target)
        if self.run(["rev-parse", "HEAD"], target).strip() != commit:
            raise Refused(COMMIT_MISMATCH)


def verify_tag(git: Git, conf: Conf) -> None:
    """The tag resolves to `COMMIT` on the source remote (module docstring)."""
    found = git.resolve(conf.repo, conf.tag)
    if found is None:
        raise Refused(TAG_MISSING)
    if found != conf.commit:
        raise Refused(TAG_MOVED)


# -- the recipe and the head archive ---------------------------------------------------------------------------------


def _inside(name: str, prefix: PurePosixPath) -> PurePosixPath | None:
    """The path of a tarball entry below the recipe directory `prefix` (the tarball's top directory stripped), None
    for any other entry; `Refused(recipe_missing)` for a name that leaves it."""
    parts = PurePosixPath(name).parts
    if len(parts) < 2 or ".." in parts or name.startswith("/"):
        return None
    inner = PurePosixPath(*parts[1:])
    try:
        return inner.relative_to(prefix)
    except ValueError:
        return None


def extract_recipe(tarball: Path, path: str, target: Path) -> dict[str, bytes]:
    """The files of the recipe directory `path` of GitHub's tarball `tarball` (one top directory), written below
    `target` and returned by their relative name: regular files only, at most `RECIPE_FILES` files and `RECIPE_BYTES`
    bytes; it must hold `Dockerfile` and `build.conf` (`recipe_missing`)."""
    prefix, total = PurePosixPath(path), 0
    files: dict[str, bytes] = {}
    with tarfile.open(tarball, mode="r|gz") as archive:
        for member in archive:
            inner = _inside(member.name, prefix)
            if inner is None or member.isdir() or str(inner) == ".":
                continue
            if not member.isreg():
                raise Refused(RECIPE_MISSING)  # a link in a recipe is never followed
            total += member.size
            if total > RECIPE_BYTES or len(files) >= RECIPE_FILES:
                raise Refused(OVERSIZED)
            reader = archive.extractfile(member)
            assert reader is not None  # a regular file
            files[str(inner)] = reader.read()
    if CONF not in files or DOCKERFILE not in files:
        raise Refused(RECIPE_MISSING)
    for name, data in files.items():
        written = target / name
        written.parent.mkdir(parents=True, exist_ok=True)
        written.write_bytes(data)
    return files


class _Bounded(io.RawIOBase):
    """A file written through that refuses more than `limit` bytes (`oversized`)."""

    def __init__(self, handle: IO[bytes], limit: int) -> None:
        self.handle, self.limit, self.size = handle, limit, 0

    def writable(self) -> bool:
        return True

    def write(self, data: Any) -> int:
        self.size += len(data)
        if self.size > self.limit:
            raise Refused(OVERSIZED)
        return self.handle.write(data)


def head_archive(source: Path, recipe: Path, target: Path, limit: int) -> int:
    """The head archive of an external build (module docstring): `build/source/` without `.git` and `build/recipe/` as
    one `.tar.gz` of at most `limit` bytes into `target` (created anew, `O_NOFOLLOW`); its size. A refused archive is
    removed."""

    def keep(info: tarfile.TarInfo) -> tarfile.TarInfo | None:
        if "/.git/" in f"/{info.name}/" or not (info.isreg() or info.isdir() or info.issym()):
            return None
        info.uid = info.gid = 0
        info.uname = info.gname = ""
        return info

    descriptor = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
    try:
        with os.fdopen(descriptor, "wb") as handle:
            bounded = _Bounded(handle, limit)
            with (
                gzip.GzipFile(fileobj=bounded, mode="wb", mtime=0) as zipped,
                tarfile.open(fileobj=zipped, mode="w", format=tarfile.PAX_FORMAT) as archive,
            ):
                archive.add(source, arcname="build/source", filter=keep)
                archive.add(recipe, arcname="build/recipe", filter=keep)
            return bounded.size
    except Refused:
        target.unlink(missing_ok=True)
        raise


def assemble(
    git: Git, tarball: Path, rule: Mapping[str, Any], *, work: Path, target: Path, limit: int
) -> tuple[Conf, int]:
    """The step `fetch` of an external rule after the rule repository's tarball is in `tarball` (module docstring): the
    recipe extracted and checked, the tag verified, the source fetched at `COMMIT`, and the head archive written to
    `target`; `(conf, size)`. The working directory `work` is removed on every path."""
    try:
        recipe = work / "recipe"
        files = extract_recipe(tarball, str(rule["path"]), recipe)
        conf = check_recipe(files.get(CONF), files.get(DOCKERFILE), rule)
        verify_tag(git, conf)
        source = work / "source"
        git.fetch(conf.repo, conf.commit, source)
        return conf, head_archive(source, recipe, target, limit)
    finally:
        shutil.rmtree(work, ignore_errors=True)


# -- the image -------------------------------------------------------------------------------------------------------


def _blobs(path: Path, wanted: Mapping[str, int]) -> dict[str, bytes]:
    """The blobs `wanted` (digest -> bound) of the archive, read in one pass; a blob above its bound is left out."""
    found: dict[str, bytes] = {}
    with path.open("rb") as handle, tarfile.open(fileobj=handle, mode="r|") as archive:
        for member in archive:
            name = member.name.removeprefix("./")
            digest = "sha256:" + name.removeprefix("blobs/sha256/") if name.startswith("blobs/sha256/") else name
            if digest in wanted and member.isreg() and member.size <= wanted[digest]:
                reader = archive.extractfile(member)
                assert reader is not None  # a regular file
                found[digest] = reader.read()
    return found


def _json(data: bytes | None) -> Any:
    if data is None:
        return None
    try:
        return json.loads(data)
    # no JSON, or nested deeper than the parser goes: no document (Review 1 of #1771)
    except (ValueError, RecursionError):
        return None


def _sbom(found: Any) -> bool:
    """An SPDX or CycloneDX document in JSON that lists at least one package."""
    if not isinstance(found, dict):
        return False
    if str(found.get("spdxVersion", "")).startswith("SPDX-"):
        return isinstance(found.get("packages"), list) and bool(found["packages"])
    if found.get("bomFormat") == "CycloneDX":
        return isinstance(found.get("components"), list) and bool(found["components"])
    return False


def findings(scan: Any) -> list[str] | None:
    """The severities of a scan's findings (`grype`'s JSON: `matches[].vulnerability.severity`), lower case; None for a
    document that is no such scan."""
    if not isinstance(scan, dict) or not isinstance(scan.get("matches"), list):
        return None
    severities = []
    for match in scan["matches"]:
        vulnerability = match.get("vulnerability") if isinstance(match, dict) else None
        severity = vulnerability.get("severity") if isinstance(vulnerability, dict) else None
        if not isinstance(severity, str) or severity.casefold() not in SEVERITY_ORDER:
            return None
        severities.append(severity.casefold())
    return severities


def is_root(user: str) -> bool:
    """The image's configured `User` may run as root (`image_user_root`): everything but a numeric uid other than 0,
    optionally with a numeric gid (`USER_RE`, at most `ID_MAX` each). So empty, `root`, a uid 0 in any form (`0`, `00`,
    `0:10001`) and every name - also one that is no root by its name (`app`, `toor` with uid 0 in `/etc/passwd`), as the
    check cannot see the uid a name maps to - count as root."""
    found = USER_RE.fullmatch(user)
    return found is None or not 0 < int(found.group(1)) <= ID_MAX or int(found.group(2) or 0) > ID_MAX


def check_image(archive: Path, checked: publish.Image, conf: Conf, fail_on: str) -> None:
    """The checks of the image of an external rule after `publish.check_archive` (module docstring, **The image**)."""
    config_digest = checked.blobs[0].digest
    first = _blobs(archive, {"index.json": publish.MANIFEST_MAX, config_digest: publish.MANIFEST_MAX})
    config = _json(first.get(config_digest))
    index = _json(first.get("index.json"))
    inner = config.get("config") if isinstance(config, dict) else None
    inner = inner if isinstance(inner, dict) else {}
    if is_root(str(inner.get("User") or "")):
        raise Refused(USER_ROOT)
    found_labels = inner.get("Labels")
    labels: dict[str, Any] = found_labels if isinstance(found_labels, dict) else {}
    if (labels.get(REVISION_LABEL), labels.get(VERSION_LABEL), labels.get(SOURCE_LABEL)) != (
        conf.commit,
        conf.tag,
        conf.repo,
    ):
        raise Refused(LABEL_MISMATCH)
    annotations = index.get("annotations") if isinstance(index, dict) else None
    annotations = annotations if isinstance(annotations, dict) else {}
    sbom_digest, scan_digest = annotations.get(SBOM_ANNOTATION), annotations.get(SCAN_ANNOTATION)
    wanted = {
        str(digest): bound
        for digest, bound in ((sbom_digest, SBOM_BYTES), (scan_digest, SCAN_BYTES))
        if isinstance(digest, str) and DIGEST_RE.fullmatch(digest)
    }
    second = _blobs(archive, wanted) if wanted else {}
    if not _sbom(_json(second.get(str(sbom_digest)))):
        raise Refused(SBOM_MISSING)
    severities = findings(_json(second.get(str(scan_digest))))
    if severities is None:
        raise Refused(SCAN_MISSING)
    threshold = SEVERITY_ORDER[fail_on]
    if any(SEVERITY_ORDER[severity] >= threshold for severity in severities):
        raise Refused(SCAN_FINDING)
