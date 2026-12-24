"""Resource declarations of the scripts a work VM runs (13-work-vm.md section 2.1, ADR-390).

A work VM has exactly 1 CPU core, 2 GiB RAM and 15 GiB disk by the owner's rule (owner decision of 2026-12-22, KONZEPT
E-97, ADR-2054; `work_vm` of the catalogue): no larger work VM is offered. The test VM of `test.run` is none and takes
the sizes of the class table (corrected on 2026-12-24). The parser below reads every size of a
device class's table, so a declaration of a repository is judged and refused by the hub's cap (`work_cap`) with a
sentence that names the rule, and a declaration that names more is never silently rounded. The script a job runs may
state its size itself - for the implicit start of `workvm_exec`, for `workvm.request` with a `command` and for
`test.run`.

**Declaration** - one line, the same in every language:

    agent-resources: cpus=1 memory=2GiB disk=15GiB

- in a script file (shell, Python, JS/TS, Ruby, ...; also `pytest.ini`, `pyproject.toml`, `tox.ini`, `setup.cfg`): a
  comment line within the first `HEADER_LINES` lines. The line starts with a comment marker (`#`, `//`, `--`, `;`, `%`,
  `/*`, `*`, `<!--`, `'`, `rem`), then `agent-resources:`; a closing `*/` or `-->` at its end is allowed. A shebang may
  come first. Lines further down are not read.
- in a `package.json`: the top-level key `"agent-resources"`, an object from script name to the same text,
  `{"test": "cpus=1"}`.
- in a Makefile: a comment line in the comment block directly above the target's rule line (a recipe line, which
  starts with a tab, is no part of it). A declaration in the first `HEADER_LINES` lines whose comment block is not
  directly above a rule applies to every target without its own.

`cpus` (a size of the device class's table) is required; `memory` (`<n>MiB` or `<n>GiB`) and `disk` (`<n>GiB`) are
optional and, when given, exactly the RAM and disk of that row (`vm_size.memory_of`, `vm_size.disk_of`); every key at
most once, nothing else on the line. **Strict**: a declaration line that does not follow this format (also
`agent-resources` without its colon, `agent-resources=` or in another casing), two declarations in one header or
comment block, or an `agent-resources` entry of a `package.json` that is not a text in this format is an error that
names the file and the line (`DeclarationError`); it is never ignored. A `cpus` that is no such size or a `memory` or
`disk` that is not the row's is the error `vm_size_invalid` (`DeclarationError.code`, the message of `vm_size`), any
other the error
`params_invalid`.

**Resolution** (`declared`): the command of the job is split like the shell splits it (`_tokens`: quotes, lines,
operators `;`, `&&`, `||`, `|`, `&` outside quotes, also written together, sub-shells, redirections dropped; a command
substitution `$(...)` or process substitution `<(...)` is resolved on its own and stays a word of the command around
it; a line continuation joins lines,
a `#` that starts a word outside quotes begins a comment, the lines of a here-document are text); `cd`, `cd -`,
`pushd` and `popd` move the working directory of the following commands (inside a sub-shell only until it closes; a
brace group `{ ...; }` and the words of `if`/`while` keep it; an absolute path inside `/workspace` needs no known
directory).
Prefixes are skipped (`VAR=value`, `sudo`, `env`, `time`, `nice`,
`nohup`, `exec`, `command`, `timeout`, `uv run`, `poetry run`, `pipenv run`, `pdm run`, `npx`). Then per simple
command, as far as it can be resolved deterministically:

- `bash|sh|zsh|dash|ksh FILE` and `python FILE`, `node|tsx|ts-node|bun|deno run|ruby|perl|php|Rscript|lua|pwsh FILE`:
  the header of FILE - a shell's FILE when it has a file extension or a `/`, an interpreter's only with a file
  extension (`python app`, `node ./server` name a directory or a module); `bash -c TEXT` resolves TEXT,
  `bash -eo pipefail FILE` skips the option's name;
- a command word with a `/` (`./run.sh`, `scripts/ci.py`): the header of that file;
- `npm|yarn|pnpm run NAME` (also `npm test`, `npm start`, `yarn NAME`; `--prefix`/`-C`/`--dir`/`--cwd` before or
  after NAME, up to `--`; the value of an option of `_PACKAGE_WITH_VALUE` is no name): the
  `agent-resources` entry of NAME in `package.json`, else the script's own command, resolved the same way;
- `make [TARGET...]` (`-C`, `-f`): the declaration above each target's rule, else the file's own; no target is the
  default goal (`.DEFAULT_GOAL`, else the first rule);
- `pytest` and `python -m pytest`: the header of the `-c`/`--config-file` file, else of the configuration file pytest
  finds upwards from the common ancestor of its path arguments (`_pytest_start`), else from the working directory
  (`--rootdir` does not choose it): `pytest.ini`, `.pytest.ini`, `pyproject.toml` with `[tool.pytest.ini_options]`,
  `tox.ini` with `[pytest]`, `setup.cfg` with `[tool:pytest]`.

Anything else (a program on the PATH, inline code, a path outside `/workspace`) has no declaration. Several commands
with declarations need the largest value of each (`Need.merge`). Files are read from the session's workspace (the
files `workvm_sync` mirrors into the VM's `/workspace`), not from the VM: a file only in the VM has no declaration.

**Choice** (`choose`): the cores of the declaration and the cores the request names (`cpus`), the larger of both;
`declared` when the declaration chose them, else `requested`; neither is no choice (None: the caller takes the
default size the hub names, `default_cpus`, KONZEPT E-84 point 2); more cores than the device gives fail (`TooLarge`).
`enlarged` is a VM that was too small and replaced (`enlarged`); `not_declared` is history only.
"""

from __future__ import annotations

import json
import posixpath
import re
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from typing import Any

from agent_runner import vm_size

HEADER_LINES = 20
"""Lines of a file read for its declaration."""
READ_LIMIT = 1024 * 1024
"""Bytes of a file read at most."""
MAX_DEPTH = 4
"""How deep wrappers are followed (`npm run` of a script that runs `bash x.sh` is depth 2)."""
MAX_SOURCES = 16
MESSAGE_LIMIT = 1024
"""Characters of a `resources` message and of a tool error sentence (`mcp/objects.json#/$defs/tool_error`)."""
WORKSPACE = "/workspace"
DECLARED = "declared"
REQUESTED = "requested"
NOT_DECLARED = "not_declared"
"""History only: the reason of a record written before the sizes in cores (no declaration: `standard`)."""
ENLARGED = "enlarged"
KEYWORD = "agent-resources"

Read = Callable[[Sequence[str]], Awaitable[Mapping[str, bytes]]]
"""Reads workspace files (paths relative to the workspace root); a missing file is absent from the answer."""

_MARKERS = ("<!--", "/*", "//", "--", "#", ";", "%", "*", "'")
_MALFORMED = "\0"
_LINE = "\x1e"
"""The word a line end of a command becomes (`_tokens`)."""
_ASSIGNMENT = re.compile(r"^[^:=#\s][^:=]*?\s*(?:::=|:::=|:=|\?=|\+=|!=|=)")
"""A Makefile variable assignment (`VAR ::= 1`, `VAR := 1`, `VAR ?= 1`): no rule, whatever colons it has."""
_REM = re.compile(r"(?i)rem(?=\s)")
_DIGITS = 12
"""Digits of a declared number at most (every bound has fewer)."""
_ITEM = re.compile(r"^([a-z]+)=([0-9]+)([A-Za-z]*)$")
_RULE = re.compile(r"^([^\s:=#][^:=]*?)\s*::?(?!=)")
_GOAL = re.compile(r"^\.DEFAULT_GOAL\s*[:?+]?=\s*(\S+)")
_PYTHON = re.compile(r"^(python|pypy)[0-9.]*$")
_SHELLS = frozenset({"bash", "sh", "zsh", "dash", "ksh"})
_INTERPRETERS = frozenset(
    {"node", "nodejs", "tsx", "ts-node", "bun", "deno", "ruby", "perl", "php", "Rscript", "lua", "pwsh"}
)
_INLINE = frozenset({"-e", "-p", "--eval", "--print", "-c", "-Command", "-command"})
_WITH_ARGUMENT = frozenset({"-r", "--require", "--import", "--loader", "-I", "-W", "-X"})
"""Options of an interpreter (`node -r`, `ruby -I`) that take the next word."""
_PYTHON_WITH_ARGUMENT = frozenset({"-W", "-X", "--check-hash-based-pycs"})
"""Options of Python that take the next word (`-I` is isolated mode and takes none)."""
_PREFIXES = frozenset({"sudo", "env", "time", "nice", "nohup", "exec", "command", "timeout", "npx", "pnpx"})
_RUNNERS = frozenset({"uv", "poetry", "pipenv", "pdm"})
_GROUPING = frozenset({"{", "}", "!", "if", "then", "else", "elif", "fi", "do", "done", "while", "until"})
"""Words of a brace group or a compound command that run the command after them in the same directory."""
_PUNCTUATION = ";&|()<>"
"""The characters of the shell's operators (`_tokens`)."""
_OPERATORS = (
    *("<<<", "&>>", ";;&", "&&", "||", ";;", ";&", "|&", ">>", "<<", "<&", ">&", "<>", ">|", "&>"),
    *(";", "&", "|", "(", ")", "<", ">"),
)
"""The shell's operators, longer before shorter (the first one that starts there is the one)."""
_HEREDOC = re.compile(r"<<(-?)[ \t]*(?:'([^'\n]*)'|\"([^\"\n]*)\"|\\?([^\s;&|()<>'\"]+))")
_EXTENSION = re.compile(r"\.[A-Za-z0-9]{1,8}$")
_ARGUMENTS: Mapping[str, frozenset[str]] = {
    "sudo": frozenset({"-u", "-g", "-C", "-D", "-h", "-p", "-r", "-t", "-U"}),
    "env": frozenset({"-u", "-C", "-S", "--unset", "--chdir"}),
    "nice": frozenset({"-n", "--adjustment"}),
    "timeout": frozenset({"-s", "-k", "--signal", "--kill-after"}),
    "run": frozenset({"--with", "--python", "-p", "--project", "--directory", "--extra", "--group", "--env-file"}),
}
"""The options of a prefix that take the next word (`sudo -u USER`, `nice -n 10`, `uv run --with PACKAGE`)."""
_NPM_ALIASES = {"run": None, "run-script": None, "rum": None, "urn": None, "test": "test", "t": "test", "tst": "test"}
_NPM_LIFECYCLE = frozenset({"start", "stop", "restart"})
_YARN_BUILTINS = frozenset(
    {"add", "remove", "install", "i", "ci", "upgrade", "up", "dlx", "exec", "create", "init", "info", "why", "link"}
)
_PACKAGE_WITH_VALUE = frozenset(
    {"--loglevel", "--registry", "--cache", "--userconfig", "--globalconfig", "--tag", "--script-shell", "--reporter"}
    | {"--network-timeout", "--cache-folder", "--modules-folder", "--mutex", "--store-dir", "--virtual-store-dir"}
)
"""Options of npm, yarn and pnpm whose value is the next word (it is no script name)."""
_PYTEST_WITH_VALUE = frozenset(
    {"-k", "-m", "-p", "-n", "-o", "-W", "-r", "--deselect", "--ignore", "--ignore-glob", "--maxfail", "--durations"}
    | {"--tb", "--cov", "--cov-report", "--junitxml", "--basetemp", "--log-level", "--timeout", "--dist"}
)
"""Options of pytest whose value is the next word (it is no path argument)."""
_PYTEST_CONFIGS = (
    ("pytest.ini", None),
    (".pytest.ini", None),
    ("pyproject.toml", "[tool.pytest.ini_options]"),
    ("tox.ini", "[pytest]"),
    ("setup.cfg", "[tool:pytest]"),
)


class DeclarationError(Exception):
    """A declaration that does not follow the format: the file and the line are named. `code` is `vm_size_invalid`
    for a size that is in no class's table (cores not offered, RAM or disk that does not follow from the cores), else
    `params_invalid`."""

    def __init__(self, path: str, line: int, detail: str, *, code: str = "params_invalid") -> None:
        self.path, self.line, self.detail, self.code = path, line, detail, code
        if code == vm_size.CODE:
            super().__init__(f"{vm_size.work_message(detail)} Resource declaration {path}:{line}.")
        else:
            super().__init__(f"Invalid resource declaration in {path}:{line}: {detail}")


class TooLarge(Exception):
    """A number of cores above the largest work VM of the device (`decisions.workvm.max_size`)."""


@dataclass(frozen=True)
class Need:
    """What the declarations of a job ask for; `sources` names each as `path:line`. `memory_mib` is the declared RAM,
    else the RAM of the cores in the class sold when read (`parse`) and in the device's class once `choose` judged it
    (`vm_size.memory_mib`)."""

    cpus: int
    memory_mib: int
    disk_gib: int | None
    sources: tuple[str, ...]
    declared_memory_mib: int | None = None
    """The RAM the declaration names itself (None without `memory=`): `choose` checks it against the table of the
    device's class."""

    def merge(self, other: Need) -> Need:
        """The larger declaration (a job runs every command it names): its cores, RAM and disk - the disk and a declared
        RAM follow the cores, so they are those of the declaration with the most cores, or of either when both name the
        same cores."""
        sources = tuple(dict.fromkeys(self.sources + other.sources))[:MAX_SOURCES]
        larger, smaller = (self, other) if self.cpus >= other.cpus else (other, self)
        same = larger.cpus == smaller.cpus
        return Need(
            larger.cpus,
            max(self.memory_mib, other.memory_mib),
            larger.disk_gib if larger.disk_gib is not None or not same else smaller.disk_gib,
            sources,
            larger.declared_memory_mib
            if larger.declared_memory_mib is not None or not same
            else smaller.declared_memory_mib,
        )

    def text(self) -> str:
        """The declaration as it is read (`cpus=1 memory=2GiB disk=15GiB`)."""
        disk = "" if self.disk_gib is None else f" disk={self.disk_gib}GiB"
        memory = self.memory_mib if self.declared_memory_mib is None else self.declared_memory_mib
        return f"cpus={self.cpus} memory={memory // 1024}GiB{disk}"

    def body(self) -> dict[str, Any]:
        return {
            "cpus": self.cpus,
            "memory_mib": self.memory_mib,
            "disk_gib": self.disk_gib,
            "sources": list(self.sources),
        }


@dataclass(frozen=True)
class Choice:
    """The cores a job's VM has and why (`declared`, `requested`, `enlarged`), with the sentence shown for it.
    `memory_mib` is the VM's RAM: that of its row in the device class's table for every new VM (`vm_size.memory_mib`),
    the stored value of an older VM a job runs on (`on_vm`)."""

    cpus: int
    reason: str
    need: Need | None
    memory_mib: int
    previous: int | None = None
    """The cores of the VM that was too small (`enlarged`)."""

    def message(self) -> str:
        given = vm_size.label(self.cpus, self.memory_mib)
        if self.need is None:
            return f"No resource declaration - {given}."
        declared = f"Resource declaration {', '.join(self.need.sources)}: {self.need.text()}"
        if self.reason == ENLARGED:
            return f"{declared} - the {self.previous} CPU work VM was too small; a {given} VM is used instead."
        return f"{declared} - {given}."

    def body(self) -> dict[str, Any]:
        """The `resources` object of the contracts (`ops/objects.json#/$defs/workvm_resources`)."""
        return {
            "declared": None if self.need is None else self.need.body(),
            "cpus": self.cpus,
            "reason": self.reason,
            "message": printable(self.message()),
        }


def printable(text: str) -> str:
    """A sentence for a tool error or a `resources` message: printable ASCII only (any other character, such as one of
    a file name, becomes `?`), at most `MESSAGE_LIMIT` characters."""
    cleaned = "".join(char if " " <= char <= "~" else "?" for char in text)
    return cleaned if len(cleaned) <= MESSAGE_LIMIT else cleaned[: MESSAGE_LIMIT - 3] + "..."


# -- the format ------------------------------------------------------------------------------------------------------


def parse(text: str, path: str, line: int) -> Need:
    """The declaration text after `agent-resources:` (`cpus=1 [memory=2GiB] [disk=15GiB]`), strictly (module
    docstring)."""
    values: dict[str, tuple[int, str]] = {}
    items = text.split()
    if not items:
        raise DeclarationError(path, line, "it names no value; write cpus=<n>")
    for item in items:
        match = _ITEM.fullmatch(item)
        if match is None:
            raise DeclarationError(path, line, f"'{item}' is not key=value (cpus=1, memory=2GiB, disk=15GiB)")
        key, digits, unit = match.group(1), match.group(2), match.group(3)
        if key not in ("cpus", "memory", "disk"):
            raise DeclarationError(path, line, f"unknown key {key} (allowed: cpus, memory, disk)")
        if len(digits.lstrip("0")) > _DIGITS:  # far above every bound; `int` refuses very long numbers
            raise DeclarationError(path, line, f"the number of {key} is too large")
        if key in values:
            raise DeclarationError(path, line, f"{key} is given twice")
        values[key] = (int(digits), unit)
    if "cpus" not in values:
        raise DeclarationError(path, line, vm_size.CORES_MISSING, code=vm_size.CODE)
    cpus = _cpus(*values["cpus"], path, line)
    memory = None if "memory" not in values else _memory(cpus, *values["memory"], path, line)
    disk = None if "disk" not in values else _disk(cpus, *values["disk"], path, line)
    return Need(cpus, vm_size.memory_mib(cpus), disk, (f"{path}:{line}",), memory)


def _cpus(number: int, unit: str, path: str, line: int) -> int:
    """The cores: a size of some class's table (`choose` checks the device's class), else `vm_size_invalid`."""
    if unit:
        raise DeclarationError(path, line, "cpus is a whole number without a unit (cpus=1)")
    try:
        return vm_size.cpus(number)
    except vm_size.VmSizeInvalid as error:
        raise DeclarationError(path, line, error.reason, code=vm_size.CODE) from None


def _memory(cpus: int, number: int, unit: str, path: str, line: int) -> int:
    """A declared RAM in MiB: exactly the RAM of that size in the table of a class that offers it (`choose` checks the
    device's class), else `vm_size_invalid`."""
    if unit not in ("MiB", "GiB"):
        raise DeclarationError(path, line, "memory needs the unit MiB or GiB (memory=2GiB)")
    try:
        return vm_size.memory_of(cpus, number * 1024 if unit == "GiB" else number, f"{number}{unit}", None)
    except vm_size.VmSizeInvalid as error:
        raise DeclarationError(path, line, error.reason, code=vm_size.CODE) from None


def _disk(cpus: int, number: int, unit: str, path: str, line: int) -> int:
    """A declared disk in GiB: exactly the disk of that size in the table of a class that offers it (ADR-1085 D1 and
    D3: the disk follows the cores and is never chosen on its own; `choose` checks the device's class), else
    `vm_size_invalid`."""
    if unit != "GiB":
        raise DeclarationError(path, line, "disk needs the unit GiB (disk=15GiB)")
    try:
        return vm_size.disk_of(cpus, number, f"{number}{unit}", None)
    except vm_size.VmSizeInvalid as error:
        raise DeclarationError(path, line, error.reason, code=vm_size.CODE) from None


def _declaration(raw: str) -> str | None:
    """The text after `agent-resources:` of a comment line, or None when the line is no declaration."""
    rest = raw.strip()
    marker = next((marker for marker in _MARKERS if rest.startswith(marker)), None)
    if marker is not None:
        rest = rest[len(marker) :]
    elif _REM.match(rest):
        rest = rest[3:]
    else:
        return None
    rest = rest.lstrip("#/;%*-!' \t")
    if not rest.lower().startswith(KEYWORD):
        return None
    word, tail = rest[: len(KEYWORD)], rest[len(KEYWORD) :]
    if tail[:1] not in ("", ":", "=") and not tail[0].isspace():
        return None  # another word (`agent-resources-docs`)
    if word != KEYWORD or not tail.startswith(":"):
        # `agent-resources cpus=1`, `agent-resources= ...`, `Agent-Resources: ...`: a declaration written wrongly
        return _MALFORMED
    rest = tail[1:].strip()
    for closing in ("*/", "-->"):
        rest = rest.removesuffix(closing).rstrip()
    return rest


def _lines(data: bytes) -> list[str]:
    """The lines of a file (a UTF-8 byte-order mark at its start is no part of the first line)."""
    return data[:READ_LIMIT].decode("utf-8-sig", errors="replace").splitlines()


def _one_of(path: str, lines: Sequence[tuple[int, str]]) -> Need | None:
    """The declaration among `lines` (`(number, text)`); two are an error."""
    found: Need | None = None
    first = 0
    for number, raw in lines:
        text = _declaration(raw)
        if text is None:
            continue
        if text == _MALFORMED:
            raise DeclarationError(path, number, f"write {KEYWORD}: in lower case with a colon, then the values")
        if found is not None:
            raise DeclarationError(path, number, f"a second declaration (the first is line {first})")
        found, first = parse(text, path, number), number
    return found


def header(path: str, data: bytes) -> Need | None:
    """The declaration in the first `HEADER_LINES` lines of a file."""
    lines = _lines(data)[:HEADER_LINES]
    return _one_of(path, list(enumerate(lines, start=1)))


def package(path: str, data: bytes, script: str) -> tuple[Need | None, str | None]:
    """The `agent-resources` entry of `script` in a `package.json` (every entry is checked) and the script's command;
    a file that is not a JSON object has neither (a UTF-8 byte-order mark at its start is no part of it)."""
    text = data[:READ_LIMIT].decode("utf-8-sig", errors="replace")
    try:
        document = json.loads(text)
    except ValueError:
        return None, None
    if not isinstance(document, dict):
        return None, None
    scripts = document.get("scripts")
    command = scripts.get(script) if isinstance(scripts, dict) else None
    command = command if isinstance(command, str) else None
    entries = document.get(KEYWORD)
    if entries is None:
        return None, command
    line = _line_of(text, f'"{KEYWORD}"')
    if not isinstance(entries, dict):
        raise DeclarationError(path, line, f'"{KEYWORD}" must be an object from script name to declaration text')
    found: Need | None = None
    for name, value in entries.items():
        entry_line = _line_of(text, json.dumps(name), after=line)
        if not isinstance(value, str):
            raise DeclarationError(path, entry_line, f'the entry "{name}" must be a text like "cpus=1 memory=2GiB"')
        need = parse(value, path, entry_line)
        if name == script:
            found = need
    return found, command


def _line_of(text: str, needle: str, after: int = 1) -> int:
    """The number of the first line at or after `after` that holds `needle` (`after` when none does)."""
    for number, line in enumerate(text.splitlines(), start=1):
        if number >= after and needle in line:
            return number
    return after


def makefile(path: str, data: bytes, targets: Sequence[str]) -> Need | None:
    """The declarations of `targets` of a Makefile (none: the default goal), merged (module docstring)."""
    lines = _lines(data)
    rules: dict[str, int] = {}
    goal: str | None = None
    for index, line in enumerate(lines):
        if line.startswith("\t"):
            continue
        if goal is None and (found := _GOAL.match(line)):
            goal = found.group(1)
        rule = None if _ASSIGNMENT.match(line) else _RULE.match(line)
        if rule is None:
            continue
        for name in rule.group(1).split():
            rules.setdefault(name, index)
    if not targets:
        first = next((name for name in rules if not name.startswith(".") and "%" not in name), None)
        targets = [name for name in (goal or first,) if name is not None]
    # the comment block above a special target (`.PHONY: ...`) belongs to the file, not to a target
    default = _make_default(path, lines, {index for name, index in rules.items() if not name.startswith(".")})
    need: Need | None = None
    for target in targets or [""]:
        rule_index = rules.get(target)
        own = None if rule_index is None else _one_of(path, _block_above(lines, rule_index))
        chosen = own or default
        if chosen is not None:
            need = chosen if need is None else need.merge(chosen)
    return need


def _block_above(lines: Sequence[str], index: int) -> list[tuple[int, str]]:
    """The comment lines directly above line `index` (0-based), as `(number, text)`; a recipe line (it starts with a
    tab) ends the block: it is shell of the target before."""
    block: list[tuple[int, str]] = []
    cursor = index - 1
    while cursor >= 0 and not lines[cursor].startswith("\t") and lines[cursor].lstrip().startswith("#"):
        block.insert(0, (cursor + 1, lines[cursor]))
        cursor -= 1
    return block


def _make_default(path: str, lines: Sequence[str], rule_lines: set[int]) -> Need | None:
    """The declaration in the first `HEADER_LINES` lines that does not sit in the comment block above a rule; a recipe
    line (it starts with a tab) is shell, not a comment of the Makefile."""
    attached: set[int] = set()
    for index in rule_lines:
        attached.update(number for number, _text in _block_above(lines, index))
    head = [
        (number, text)
        for number, text in enumerate(lines[:HEADER_LINES], start=1)
        if number not in attached and not text.startswith("\t")
    ]
    return _one_of(path, head)


# -- the command -----------------------------------------------------------------------------------------------------


def relative(cwd: str) -> str | None:
    """The workspace path of a working directory of the work VM (`""`: the root), None outside `/workspace` (also
    when `..` leads out of it: the path is normalised first)."""
    if not cwd.startswith("/"):
        return None
    cwd = posixpath.normpath(cwd)
    if cwd != WORKSPACE and not cwd.startswith(WORKSPACE + "/"):
        return None
    return cwd[len(WORKSPACE) :].lstrip("/")


def join(base: str | None, path: str) -> str | None:
    """`path` seen from the workspace directory `base` (None: unknown), as a workspace path; None outside the workspace
    or when it depends on the unknown directory. An absolute path does not depend on it."""
    if not path or path.startswith("~") or "$" in path:
        return None
    if path.startswith("/"):
        return relative(path)
    if base is None:
        return None
    joined = posixpath.normpath(posixpath.join(base, path))
    if joined == ".":
        return ""
    return None if joined == ".." or joined.startswith("../") else joined


class _Operator(str):
    """An operator of a command (`;`, `&&`, `|`, `(`, `>`, `<<`, ...) - never a quoted word that looks like one."""

    __slots__ = ()


class _Substitution(str):
    """The command of a command substitution `$(...)` or a process substitution `<(...)`/`>(...)`: it runs on its own,
    and its text is a part of a word of the command around it (`_tokens`)."""

    __slots__ = ()


def _tokens(command: str) -> list[str] | None:  # noqa: PLR0912 - one branch per kind of character
    """The words, operators (`_Operator`) and substitutions (`_Substitution`) of `command` as the shell splits them;
    every line end is the word `_LINE`. A quoted text stays one word (an operator or a `#` in quotes is text); a
    substitution stays a part of its word, its command comes as a token of its own before that word (`$((...))` is
    arithmetic, no command); a line continuation joins its lines; a `#` that starts a word begins a comment up to the
    line end; the text lines of a here-document (`<<EOF` up to the line `EOF`) are left out. An open quote or
    parenthesis is None (the shell refuses it as well)."""
    tokens: list[str] = []
    word: str | None = None  # None: no word begun (`''` begins an empty one)
    heredocs: list[tuple[str, bool]] = []
    index, length = 0, len(command)
    while index < length:
        char = command[index]
        if char == "\\":
            if command.startswith("\n", index + 1):  # a line continuation
                index += 2
                continue
            word = (word or "") + command[index + 1 : index + 2]
            index += 2
        elif char in "'\"":
            end = _closing(command, index)
            if end is None:
                return None
            word = (word or "") + _unquoted(command[index + 1 : end], char)
            index = end + 1
        elif command.startswith("(", index + 1) and (char == "$" or (char in "<>" and word is None)):
            end = _matching(command, index + 1)
            if end is None:
                return None
            if not command.startswith("((", index + 1):
                tokens.append(_Substitution(command[index + 2 : end]))
            word = (word or "") + command[index : end + 1]
            index = end + 1
        elif char not in " \t\n" and char not in _PUNCTUATION and not (char == "#" and word is None):
            word = (word or "") + char
            index += 1
        else:
            if word is not None and not (char in "<>" and word.isdigit()):  # `2>`: the descriptor is no word
                tokens.append(word)
            word = None
            if char == "#":  # a comment, up to the line end
                newline = command.find("\n", index)
                index = length if newline < 0 else newline
            elif char == "\n":
                tokens.append(_LINE)
                index = _past_bodies(command, index + 1, heredocs)
                heredocs = []
            elif char in _PUNCTUATION:  # the longest operator of the shell here (`)>log`: `)`, then `>`)
                operator = next(operator for operator in _OPERATORS if command.startswith(operator, index))
                tokens.append(_Operator(operator))
                if operator == "<<" and (match := _HEREDOC.match(command, index)) is not None:
                    heredocs.append((next(text for text in match.groups()[1:] if text is not None), match[1] == "-"))
                index += len(operator)
            else:
                index += 1
    if word is not None:
        tokens.append(word)
    return tokens


def _closing(command: str, start: int) -> int | None:
    """The index of the quote that closes the one at `start` (a `\\` in double quotes escapes the next character)."""
    quote = command[start]
    index = start + 1
    while index < len(command):
        if command[index] == quote:
            return index
        index += 2 if quote == '"' and command[index] == "\\" else 1
    return None


def _matching(command: str, start: int) -> int | None:
    """The index of the `)` that closes the `(` at `start`; quotes, `\\` and inner parentheses are skipped."""
    depth = 0
    index = start
    while index < len(command):
        char = command[index]
        if char in "'\"":
            end = _closing(command, index)
            if end is None:
                return None
            index = end
        elif char == "\\":
            index += 1
        elif char in "()":
            depth += 1 if char == "(" else -1
            if depth == 0:
                return index
        index += 1
    return None


def _unquoted(text: str, quote: str) -> str:
    """The text of a quoted word: single quotes keep everything; in double quotes `\\` escapes `$`, `` ` ``, `"`, `\\`
    and a line end (which it removes)."""
    if quote == "'":
        return text
    return re.sub(r'\\([$`"\\\n])', lambda match: "" if match[1] == "\n" else match[1], text)


def _past_bodies(command: str, index: int, heredocs: Sequence[tuple[str, bool]]) -> int:
    """Where the commands go on after the here-documents a line opened (their text starts at `index`): past the line of
    each delimiter (`<<-`: tabs before it allowed); an unterminated one runs to the end, as in the shell."""
    for delimiter, tabs in heredocs:
        while index < len(command):
            newline = command.find("\n", index)
            end = len(command) if newline < 0 else newline
            line = command[index:end]
            index = end + 1
            if (line.lstrip("\t") if tabs else line) == delimiter:
                break
    return min(index, len(command))


def _strip(words: list[str]) -> list[str]:
    """The words of a simple command without its prefixes (module docstring)."""
    while words:
        head = posixpath.basename(words[0])
        if words[0] in _GROUPING or ("=" in words[0] and not words[0].startswith(("=", "-"))):
            words = words[1:]
        elif head in _RUNNERS and len(words) > 1 and words[1] == "run":
            words = _options(words[2:], _ARGUMENTS["run"])
        elif head in _PREFIXES:
            words = _options(words[1:], _ARGUMENTS.get(head, frozenset()))
            if head == "timeout":
                words = words[1:]  # the duration
        else:
            break
    return words


def _options(words: list[str], with_argument: frozenset[str]) -> list[str]:
    """`words` without leading options; an option of `with_argument` takes the next word along."""
    while words and words[0].startswith("-"):
        words = words[2:] if words[0] in with_argument else words[1:]
    return words


class _Resolver:
    def __init__(self, read: Read) -> None:
        self.read = read
        self.dirs: list[str | None] = []
        """The directory stack of `pushd` and `popd`."""
        self.previous: str | None = None
        """The directory before the last `cd` (`cd -`)."""

    async def files(self, paths: Sequence[str]) -> Mapping[str, bytes]:
        return await self.read(list(dict.fromkeys(paths)))

    async def command(self, command: str, cwd: str | None, depth: int) -> Need | None:
        """The declaration of the simple commands of `command` (split by `_tokens`, which leaves out comments and the
        text of here-documents), the working directory followed from one to the next."""
        tokens = _tokens(command)
        if tokens is None or depth > MAX_DEPTH:
            return None
        need: Need | None = None
        stack: list[str | None] = []
        words: list[str] = []
        skip = False
        for token in [*tokens, _LINE]:
            if isinstance(token, _Substitution):  # its own commands, in a sub-shell; the word around it goes on
                need = _merged(need, await self.command(token, cwd, depth + 1))
                continue
            if skip:  # the target of a redirection; of `<<` the delimiter of a here-document
                skip = False
                continue
            if token == _LINE or (isinstance(token, _Operator) and "<" not in token and ">" not in token):
                cwd, found = await self._simple(words, cwd, depth)
                need = _merged(need, found)
                words = []
                for char in "" if token == _LINE else token:
                    if char == "(":
                        stack.append(cwd)
                    elif char == ")" and stack:
                        cwd = stack.pop()
            elif isinstance(token, _Operator):
                # a redirection and its target (`> out.log`; the descriptor of `2>&1` is no word, `_tokens`)
                skip = True
            else:
                words.append(token)
        return need

    async def _simple(self, words: list[str], cwd: str | None, depth: int) -> tuple[str | None, Need | None]:
        """One simple command: the working directory after it and its declaration (`cd`, `cd -`, `pushd`, `popd`
        move the directory)."""
        words = _strip(words)
        if not words:
            return cwd, None
        head = words[0]
        if head in ("cd", "pushd", "popd"):
            rest = words[1:]
            while rest and rest[0].startswith(("-", "+")) and rest[0] != "-":  # `cd -P dir`, `cd -- dir`, `pushd -n`
                if rest.pop(0) == "--":
                    break
            target = rest[0] if rest else None
            if head == "pushd":
                self.dirs.append(cwd)
            moved = self.previous if target == "-" else join(cwd, target) if target is not None else None
            if head == "popd":
                moved = self.dirs.pop() if self.dirs else None
            self.previous = cwd
            return moved, None
        return cwd, await self._program(words, cwd, depth)

    async def _program(  # noqa: PLR0911 - one return per kind of program
        self, words: list[str], cwd: str | None, depth: int
    ) -> Need | None:
        head = posixpath.basename(words[0])
        rest = words[1:]
        if head in _SHELLS:
            return await self._shell(rest, cwd, depth)
        if _PYTHON.fullmatch(head):
            return await self._python(rest, cwd, depth)
        if head in _INTERPRETERS:
            return await self._interpreter(head, rest, cwd)
        if head in ("npm", "yarn", "pnpm"):
            return await self._package(head, rest, cwd, depth)
        if head in ("make", "gmake"):
            return await self._make(rest, cwd)
        if head in ("pytest", "py.test"):
            return await self._pytest(rest, cwd)
        if "/" in words[0]:
            return await self._file(words[0], cwd)
        return None

    async def _file(self, path: str, cwd: str | None, *, named: str | None = None) -> Need | None:
        """The header of the script `path`. A script a shell names (`named="shell"`) is read when it has a file
        extension or a `/` (a shell cannot run a directory); one an interpreter names (`named="interpreter"`) only with
        a file extension (`python app`, `python src/app` and `node ./server` name a directory or a module: the guest
        would export a whole directory for it)."""
        found = join(cwd, path)
        extension = _EXTENSION.search(posixpath.basename(path)) is not None
        if (
            found is None
            or (named == "interpreter" and not extension)
            or (named == "shell" and not extension and "/" not in path)
        ):
            return None
        data = (await self.files([found])).get(found)
        return None if data is None else header(found, data)

    async def _shell(self, rest: list[str], cwd: str | None, depth: int) -> Need | None:
        index = 0
        while index < len(rest):
            word = rest[index]
            short = word.startswith(("-", "+")) and not word.startswith("--")
            if short and "c" in word[1:]:
                return await self.command(rest[index + 1], cwd, depth + 1) if index + 1 < len(rest) else None
            if short and word[-1] in "oO":  # `-o pipefail`, `-eo pipefail`: the option's name follows
                index += 2
            elif word.startswith(("-", "+")):
                index += 1
            else:
                return await self._file(word, cwd, named="shell")
        return None

    async def _python(self, rest: list[str], cwd: str | None, depth: int) -> Need | None:
        index = 0
        while index < len(rest):
            word = rest[index]
            if word == "-m":
                module = rest[index + 1] if index + 1 < len(rest) else ""
                return await self._pytest(rest[index + 2 :], cwd) if module == "pytest" else None
            if word in ("-c", "-"):
                return None
            if not word.startswith("-"):
                return await self._file(word, cwd, named="interpreter")
            index += 2 if word in _PYTHON_WITH_ARGUMENT else 1
        return None

    async def _interpreter(self, head: str, rest: list[str], cwd: str | None) -> Need | None:
        if head in ("deno", "bun") and rest[:1] == ["run"]:
            rest = rest[1:]
        index = 0
        while index < len(rest):
            word = rest[index]
            if word in _INLINE:
                return None
            if not word.startswith("-"):
                return await self._file(word, cwd, named="interpreter")
            index += 2 if word in _WITH_ARGUMENT else 1
        return None

    async def _package(self, tool: str, rest: list[str], cwd: str | None, depth: int) -> Need | None:
        directory = cwd
        names: list[str] = []
        index = 0
        # the options of the package directory may stand before or after the script's name, up to `--`
        while index < len(rest) and rest[index] != "--":
            word = rest[index]
            option, _, value = word.partition("=")
            if option in ("--prefix", "-C", "--dir", "--cwd"):
                if not value and index + 1 < len(rest):
                    value = rest[index + 1]
                    index += 1
                directory = join(cwd, value)
            elif option in ("--workspace", "-w", "--filter", "-F", "--workspaces", "-ws", "-r", "--recursive"):
                return None  # another package than the one in the directory
            elif word in _PACKAGE_WITH_VALUE:
                index += 1  # `--loglevel silent`: the value is no script name
            elif not word.startswith("-"):
                names.append(word)
            index += 1
        script = _script_of(tool, names)
        if script is None or directory is None:
            return None
        path = posixpath.join(directory, "package.json") if directory else "package.json"
        data = (await self.files([path])).get(path)
        if data is None:
            return None
        need, command = package(path, data, script)
        if need is not None or command is None:
            return need
        return await self.command(command, directory, depth + 1)

    async def _make(self, rest: list[str], cwd: str | None) -> Need | None:
        directory, file, targets = cwd, None, []
        index = 0
        while index < len(rest):
            word = rest[index]
            following = rest[index + 1] if index + 1 < len(rest) else ""
            if word in ("-C", "--directory", "-f", "--file", "--makefile") and following:
                if word in ("-C", "--directory"):
                    directory = join(directory, following)
                else:
                    file = following
                index += 2
                continue
            option, _, value = word.partition("=")
            if option in ("--directory",) and value:
                directory = join(directory, value)
            elif option in ("--file", "--makefile") and value:
                file = value
            elif word.startswith("-C") and len(word) > 2:
                directory = join(directory, word[2:])
            elif word.startswith("-f") and len(word) > 2:
                file = word[2:]
            elif word in ("-o", "-W", "-I", "--old-file", "--what-if", "--include-dir") or (
                word in ("-j", "-l", "--jobs", "--load-average") and following.isdigit()
            ):
                index += 1
            elif not word.startswith("-") and "=" not in word:
                targets.append(word)
            index += 1
        names = [file] if file is not None else ["GNUmakefile", "makefile", "Makefile"]
        candidates = [path for path in (join(directory, name) for name in names) if path is not None]
        found = await self.files(candidates)
        path = next((path for path in candidates if path in found), None)
        return None if path is None else makefile(path, found[path], targets)

    async def _pytest(self, rest: list[str], cwd: str | None) -> Need | None:
        for index, word in enumerate(rest):
            option, _, value = word.partition("=")
            if option in ("-c", "--config-file"):
                value = value or (rest[index + 1] if index + 1 < len(rest) else "")
                return await self._file(value, cwd) if value else None
        start = _pytest_start(rest, cwd)
        if start is None:
            return None
        directories = [start]
        while directories[-1]:
            directories.append(posixpath.dirname(directories[-1]))
        candidates = [
            (posixpath.join(directory, name) if directory else name, marker)
            for directory in directories
            for name, marker in _PYTEST_CONFIGS
        ]
        found = await self.files([path for path, _marker in candidates])
        for path, marker in candidates:
            data = found.get(path)
            if data is not None and (marker is None or any(line.strip() == marker for line in _lines(data))):
                return header(path, data)
        return None


def _script_of(tool: str, names: Sequence[str]) -> str | None:
    """The package script `npm|yarn|pnpm` runs, from the words that are no option (`run test`, `test`, `t`, `start`,
    for yarn and pnpm also a bare script name); None for a command of the tool (`install`, `ci`, `add`, ...)."""
    if not names:
        return None
    first = names[0]
    if first in _NPM_ALIASES:
        return _NPM_ALIASES[first] or (names[1] if len(names) > 1 else None)
    if first in _NPM_LIFECYCLE or (tool != "npm" and first not in _YARN_BUILTINS):
        return first
    return None


def _looks_like_path(word: str) -> bool:
    """A pytest argument that names tests: `.`, or a word with a `/`, a node ID (`::`) or a Python file whose last
    part is a directory or a `.py` file. The value of an option the list does not know is no path: a number
    (`--reruns 3`), a file of another kind (`--html reports/r.html`) or a hidden file (`--cov-config t/.coveragerc`).
    A bare name (`tests`) is a weaker sign (`_pytest_start`)."""
    if word == ".":
        return True
    last = posixpath.basename(word.split("::", 1)[0].rstrip("/"))
    if last.startswith(".") or (_EXTENSION.search(last) is not None and not last.endswith(".py")):
        return False
    return "/" in word or "::" in word or word.endswith(".py")


def _pytest_start(rest: Sequence[str], cwd: str | None) -> str | None:
    """Where pytest starts to look for its configuration, as pytest does: the common ancestor of its path arguments (a
    file stands for its directory, a node ID `path::test` for its path), else the working directory; None outside the
    workspace. The arguments that look like a path (`_looks_like_path`) count; without one, the bare names (`pytest
    tests`: pytest takes every argument that exists). `--rootdir` sets the rootdir, not the configuration file."""
    strong: list[str] = []
    bare: list[str] = []
    index = 0
    while index < len(rest):
        word = rest[index]
        if word in _PYTEST_WITH_VALUE or word == "--rootdir":
            index += 2
            continue
        if not word.startswith("-"):
            if _looks_like_path(word):
                strong.append(word)
            elif not word.isdigit() and _EXTENSION.search(word) is None and "=" not in word:
                bare.append(word)
        index += 1
    paths: list[str] = []
    for word in strong or bare:
        path = join(cwd, word.split("::", 1)[0])
        if path is None:
            return None
        paths.append(posixpath.dirname(path) if _EXTENSION.search(path) else path)
    if not paths:
        return cwd
    common = posixpath.commonpath(paths) if all(paths) else ""
    return "" if common == "." else common


def _merged(first: Need | None, second: Need | None) -> Need | None:
    if first is None:
        return second
    return first if second is None else first.merge(second)


async def declared(command: str, cwd: str, read: Read) -> Need | None:
    """The declaration of the scripts `command` runs in the work VM directory `cwd` (module docstring); raises
    `DeclarationError` for an invalid one."""
    return await _Resolver(read).command(command, relative(cwd), 0)


# -- the size --------------------------------------------------------------------------------------------------------


def choose(
    need: Need | None,
    requested: int | None,
    *,
    max_cpus: int,
    vm_class: str | None = vm_size.DEFAULT_CLASS,
    test_vm: bool = False,
) -> Choice | None:
    """The cores for `need` and the cores a request names (`requested`, already checked as a size of some class): the
    larger of both, `declared` when the declaration chose them (also when both name the same), else `requested`; None
    when neither names any. The VM's RAM is the one of those cores on the device's class (`vm_class`).
    `vm_size.VmSizeInvalid` for cores, or a declared RAM or disk, that the table of the device's class does not hold;
    `TooLarge` above `max_cpus`, the largest work VM of the device (of any class for a placed run); its sentence names
    that size for a `test_vm`, the test VM of a `test.run`."""
    if need is None and requested is None:
        return None
    cpus = max(need.cpus if need is not None else 0, requested or 0)
    # the size, and a declared RAM or disk, must be those of the table of the device's class (ADR-1085 D15):
    # `VmSizeInvalid` (12 cores only on M6, 16 only on M5); `vm_class` None: a placed run (rule E-92, ADR-1776), judged
    # by the classes whose table holds the whole declaration - the hub places it only on a device of such a class
    # (`agent_hub.capacity.starts.run_classes`), never by this device's class
    vm_size.cpus(cpus, vm_class)
    if vm_class is None:
        vm_class = _holding_class(need, cpus)
    if need is not None:
        vm_size.cpus(need.cpus, vm_class)
        if need.declared_memory_mib is not None:
            vm_size.memory_of(need.cpus, need.declared_memory_mib, f"{need.declared_memory_mib}MiB", vm_class)
        if need.disk_gib is not None:
            vm_size.disk_of(need.cpus, need.disk_gib, f"{need.disk_gib}GiB", vm_class)
        # the RAM the declaration stands for on this device: the declared one, else its row in the class's table
        # (an M5 declaration `cpus=16` is 48 GiB, never the 2 GiB per core of the class sold)
        memory = need.declared_memory_mib or vm_size.memory_mib(need.cpus, vm_class)
        need = replace(need, memory_mib=memory)
    if cpus > max_cpus:
        asked = f"The resource declaration {', '.join(need.sources)} ({need.text()})" if need is not None else "It"
        # ADR-2054: the sentence names no larger work VM as one to get, only the rule of the work VMs
        given = f"test VM: at most {max_cpus} CPU cores." if test_vm else f"work VM. {vm_size.WORK_SENTENCE}"
        raise TooLarge(
            f"{asked} needs {vm_size.label(cpus, vm_size.memory_mib(cpus, vm_class))}, more than this device gives one"
            f" {given}"
        )
    reason = DECLARED if need is not None and need.cpus == cpus else REQUESTED
    return Choice(cpus, reason, need, vm_size.memory_mib(cpus, vm_class))


def _holding_class(need: Need | None, cpus: int) -> str:
    """The first class that offers `cpus` and whose table holds the whole declaration (its cores, and its RAM and disk
    where it names them). `vm_size.VmSizeInvalid` when none does: naming the RAM or disk no class holds, or - when each
    is in some class's table but no one table holds them together - the declaration's disk."""
    offering = [name for name, found in vm_size.CLASSES.items() if cpus in found.cpus]
    if need is None:
        return offering[0]
    holding = [
        name
        for name in offering
        if need.cpus in vm_size.CLASSES[name].cpus
        and need.declared_memory_mib in (None, vm_size.memory_mib(need.cpus, name))
        and need.disk_gib in (None, vm_size.disk_gib(need.cpus, name))
    ]
    if holding:
        return holding[0]
    vm_size.cpus(need.cpus, None)
    if need.declared_memory_mib is not None:
        vm_size.memory_of(need.cpus, need.declared_memory_mib, f"{need.declared_memory_mib}MiB", None)
    if need.disk_gib is not None:
        vm_size.disk_of(need.cpus, need.disk_gib, f"{need.disk_gib}GiB", None)
    raise vm_size.VmSizeInvalid(vm_size.disk_not_following(f"{need.disk_gib}GiB"))


def on_vm(need: Need | None, cpus: int, memory_mib: int) -> Choice:
    """What a job records that runs on a VM of `cpus` cores and `memory_mib` RAM (also an older VM): `declared` with a
    declaration, else `requested` (the cores the VM was requested with)."""
    return Choice(cpus, REQUESTED if need is None else DECLARED, need, memory_mib)


def enlarged(choice: Choice, previous: int) -> Choice:
    """`choice` as the replacement of a VM of `previous` cores that was too small."""
    return Choice(choice.cpus, ENLARGED, choice.need, choice.memory_mib, previous)
