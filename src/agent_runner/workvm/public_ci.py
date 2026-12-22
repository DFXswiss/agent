"""Tests and A38 of a public repository run on GitHub Actions, never in a work VM (ADR-552).

The tests and checks of a pull request in a public repository run on GitHub-hosted runners; a work VM of the platform
would only repeat them at the platform's cost. Two places start a work VM for them, and both ask `refusal` first:

- the operation `test.run` (its pre-check, `op_prechecks.py`): refused `repo_not_allowed` with `MESSAGE`;
- `workvm_exec` of the A38 local CI report (`agent a38 run`, also `python -m agent_cli.a38 run`): refused
  `params_invalid` with the same message (`WorkVms.call`). Every other command of the work VM stays allowed.

Which repositories a command concerns (`concerned`): every `repos/<owner>/<name>` and `bundles/<owner>/<name>` of the
workspace that the command or its working directory names (not inside a URL), and the `--repository <owner>/<name>`
of an A38 run, which alone decides for that run. Whether a repository is public the platform knows from GitHub's
answer to the pre-check of its `github.checkout`, `github.bundle` or `github.merge_base` in this task (`visibility`:
the data `public` of the newest such operation that succeeded; a repository the task never fetched through the
platform, or fetched before this rule, counts as not public).

A run is refused (`refusal`) when it concerns a public repository and no private one, or when it concerns none while
every repository the task fetched is public (the run then can only be for them, for example in a clone of a bundle
outside `/workspace`). A38 with `--public` is refused as well: that flag reports a public repository. Private
repositories are never refused - also a private repository's run that installs a public one: their tests stay in the
work VMs, because GitHub-hosted runners cost minutes there.

`workvm_exec` of anything else stays allowed, also for a public repository: building, trying things out and
debugging a single test. A command cannot be told apart reliably from a full test suite (`pytest tests/x.py` is both),
so a full suite of a public repository in `workvm_exec` is left to the session rules, which forbid it (ADR-552).
"""

from __future__ import annotations

import re
import shlex
from collections.abc import Mapping
from typing import Any

MESSAGE = (
    "{repo} is public: its tests and checks run on GitHub Actions, never in a work VM of the platform. Push the head,"
    " wait for the checks of the pull request with github.get_checks and name that result as evidence (a review"
    " verdict takes the check run's URL); read the logs of failed jobs with github.get_job_logs and re-run a run of"
    " your pull request with github.rerun only where the repository permits it. DFXswiss/agent leaves retries to a"
    " person. A38 needs no local CI report for a public repository."
)
"""The sentence of every refusal (printable ASCII, at most 1024 characters with any repository name)."""
MESSAGE_LIMIT = 1024
"""The longest message of an operation error or a tool error."""
EVERY_FETCHED = "Every repository of this task"
"""The `{repo}` of `MESSAGE` when the run names no repository and every one the task fetched is public."""
A38_PUBLIC = "The repository of this A38 run (--public)"
"""The `{repo}` of `MESSAGE` for an A38 run with `--public` that names no repository the task fetched."""

FETCH_TYPES = ("github.checkout", "github.bundle", "github.merge_base")
"""The operations that fill `repos/` or `bundles/` of the workspace; their pre-checks note `public`."""
_NAME = r"[A-Za-z0-9_.-]{1,100}"
_PATH_RE = re.compile(rf"(?<![A-Za-z0-9_.-])(?:repos|bundles)/({_NAME})/({_NAME})")
_REPOSITORY_RE = re.compile(rf"--repository(?:=|\s+)['\"]?({_NAME})/({_NAME})")
_PUBLIC_FLAG_RE = re.compile(r"(?<![A-Za-z0-9_-])--public(?![A-Za-z0-9_-])")
_OPERATOR_CHARS = ";&|()<>`"
"""What separates the commands of a shell line (`;`, `&&`, `||`, `|`, `&`, subshells, `$(`, backquotes) and
redirections."""
_SUBSTITUTION_RE = re.compile(r"\$\(([^()]*)\)|`([^`]*)`")
"""A command substitution that stays inside one word (in double quotes the shell still runs it)."""
_RESERVED = frozenset({"if", "then", "elif", "else", "while", "until", "do", "!", "{", "}"})
"""Reserved words of the shell that stand in front of a command (`if ! agent a38 run; then`, `{ agent a38 run; }`)."""
_ASSIGNMENT_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*=\S*")
_WRAPPERS = frozenset({"sudo", "env", "nohup", "time", "nice", "exec", "command", "xargs", "stdbuf", "timeout"})
"""Commands that run the command after their options (`timeout` also after its duration, `uv run` likewise)."""
_VALUED_OPTIONS = frozenset(
    {"-n", "-s", "-k", "-u", "-g", "-I", "-p", "--with", "--python", "--project", "--directory", "--group", "--extra"}
)
"""Options of the wrappers that take the next word as their value (`nice -n 10`, `sudo -u user`, `uv run --with x`)."""
_SHELLS = frozenset({"bash", "sh", "zsh", "dash", "su"})
"""Commands whose `-c` argument is a command line of its own."""
_PYTHON_RE = re.compile(r"python3?(?:\.\d+)?")
_C_FLAG_RE = re.compile(r"-[A-Za-z]*c[A-Za-z]*")
"""The `-c` of a shell, also in a group of short options (`bash -lc`)."""
_DEPTH = 3
"""How deep `bash -c "..."` and `eval` are followed."""


def _words(line: str) -> list[str]:
    """The words of a shell line with quotes removed and every operator a word of its own (unbalanced quotes: the
    plain split)."""
    lexer = shlex.shlex(line.replace("\n", " ; "), posix=True, punctuation_chars=_OPERATOR_CHARS)
    lexer.whitespace_split = True
    try:
        return list(lexer)
    except ValueError:
        return line.split()


def _commands(words: list[str]) -> list[list[str]]:
    """The commands of a line: the words between operators."""
    found: list[list[str]] = [[]]
    for word in words:
        if word and all(char in _OPERATOR_CHARS for char in word):
            found.append([])
        else:
            found[-1].append(word)
    return [command for command in found if command]


def _unwrapped(words: list[str]) -> list[str]:
    """The command without the reserved words, assignments and wrappers in front of it."""
    while words:
        word = words[0]
        if _ASSIGNMENT_RE.fullmatch(word) or word in _RESERVED:
            words = words[1:]
        elif word in _WRAPPERS or (word == "uv" and words[1:2] == ["run"]):
            words = words[2:] if word == "uv" else words[1:]
            while words and (words[0].startswith("-") or _ASSIGNMENT_RE.fullmatch(words[0])):
                words = words[2:] if words[0] in _VALUED_OPTIONS else words[1:]
            if word == "timeout" and words:
                words = words[1:]  # the duration
        else:
            break
    return words


RUN = frozenset({"run"})
"""The A38 subcommand of the local CI report; `full_suite` also counts `job`."""


def _runs_a38(words: list[str], depth: int, subcommands: frozenset[str] = RUN) -> bool:
    """Whether one command runs `agent a38 <sub>`, `python -m agent_cli.a38 <sub>`, `python -m agent_cli[.main] a38
    <sub>` or `python .../a38.py <sub>` (any path of the program) for a `<sub>` of `subcommands` (`run` unless named),
    or a shell or `eval` whose command line does."""
    words = _unwrapped(words)
    if not words:
        return False
    program = words[0].rsplit("/", 1)[-1]
    rest = words[1:]
    if program == "agent":
        return rest[:1] == ["a38"] and rest[1:2] != [] and rest[1] in subcommands
    if _PYTHON_RE.fullmatch(program):
        return _python_a38(rest, subcommands)
    line = _shell_line(program, rest)
    return line is not None and depth < _DEPTH and is_a38_run(line, depth + 1, subcommands=subcommands)


def _python_a38(rest: list[str], subcommands: frozenset[str] = RUN) -> bool:
    """Whether the arguments of a Python interpreter run an A38 subcommand of `subcommands` (`_runs_a38`)."""
    while rest and rest[0].startswith("-") and rest[0] != "-m":
        rest = rest[1:]

    def sub(word: list[str]) -> bool:
        return bool(word) and word[0] in subcommands

    return (
        (rest[:2] == ["-m", "agent_cli.a38"] and sub(rest[2:3]))
        or (
            rest[:1] == ["-m"]
            and rest[1:2] in (["agent_cli"], ["agent_cli.main"])
            and rest[2:3] == ["a38"]
            and sub(rest[3:4])
        )
        or (bool(rest) and rest[0].endswith("a38.py") and sub(rest[1:2]))
    )


def _shell_line(program: str, rest: list[str]) -> str | None:
    """The command line a shell runs with `-c` (also in a group such as `-lc`), or the one of `eval`; else None."""
    if program == "eval":
        return " ".join(rest)
    if program not in _SHELLS:
        return None
    flag = next((index for index, word in enumerate(rest) if _C_FLAG_RE.fullmatch(word)), None)
    return None if flag is None or flag + 1 >= len(rest) else rest[flag + 1]


def concerned(command: str, cwd: str) -> frozenset[str]:
    """The repositories (`owner/name`, lower case) that the command and its working directory name; a URL
    (`https://api.github.com/repos/o/n`) names none."""
    words = [word for word in f"{cwd}\n{command}".split() if "://" not in word]
    found = {f"{owner}/{name}".lower() for owner, name in _PATH_RE.findall(" ".join(words))}
    found.update(f"{owner}/{name}".lower() for owner, name in _REPOSITORY_RE.findall(command))
    return frozenset(name.removesuffix(".git") for name in found)


def a38_target(command: str) -> str | None:
    """The `--repository` of an A38 run (`owner/name`, lower case), or None."""
    found = _REPOSITORY_RE.search(command)
    return None if found is None else f"{found.group(1)}/{found.group(2)}".lower().removesuffix(".git")


def is_a38_run(command: str, depth: int = 0, *, subcommands: frozenset[str] = RUN) -> bool:
    """Whether a command of the shell line runs the A38 local CI report (`_runs_a38`; with `subcommands` another A38
    subcommand as well): the line is read like a shell reads it (quotes, `;`, `&&`, `||`, `|`, `&`, subshells,
    redirections, newlines), each command counts with the assignments and wrappers in front of it removed
    (`PYTHONPATH=src timeout 1800 agent a38 run`), and the command line of `bash -c`, `su -c` or `eval` counts as well.
    A quoted argument of any other command is no command (`grep -rn "agent a38 run" docs`), but a command substitution
    inside a double-quoted word is (`echo "$(agent a38 run)"`)."""
    if any(_runs_a38(found, depth, subcommands) for found in _commands(_words(command))):
        return True
    inner = [part for found in _SUBSTITUTION_RE.findall(_without_single_quotes(command)) for part in found if part]
    return depth < _DEPTH and any(is_a38_run(part, depth + 1, subcommands=subcommands) for part in inner)


def _without_single_quotes(line: str) -> str:
    """The shell line without its single-quoted spans (the shell runs no substitution there, but in double quotes)."""
    kept: list[str] = []
    single = double = escaped = False
    for char in line:
        if escaped:
            escaped = False
        elif single:
            single = char != "'"
            continue
        elif char == "\\":
            escaped = True
        elif char == "'" and not double:
            single = True
            continue
        elif char == '"':
            double = not double
        kept.append(char)
    return "".join(kept)


async def visibility(conn: Any, task_id: str) -> dict[str, bool]:
    """Whether each repository the task fetched through the platform is public (module docstring)."""
    cursor = await conn.execute(
        "SELECT lower(params->>'repo'), checked->'data'->'public' FROM runner.operation"
        " WHERE task_id = %s AND type = ANY(%s) AND state = 'succeeded' ORDER BY created_at, id",
        (task_id, list(FETCH_TYPES)),
    )
    found: dict[str, bool] = {}
    for repo, public in await cursor.fetchall():
        if isinstance(repo, str):
            found[repo] = public is True  # the newest fetch wins
    return found


def decide(command: str, cwd: str, known: Mapping[str, bool], *, a38: bool = False) -> str | None:
    """The refusal message of the run, or None when it may run (module docstring)."""
    target = a38_target(command) if a38 else None
    named = concerned(command, cwd) if target is None else frozenset({target})
    if any(known.get(repo) is False for repo in named):
        return None  # a private repository's run (that may install a public one): its tests stay in the work VM
    public = sorted(repo for repo in named if known.get(repo) is True)
    if public:
        return MESSAGE.format(repo=", ".join(public))[:MESSAGE_LIMIT]
    if a38 and _PUBLIC_FLAG_RE.search(command) is not None:
        return MESSAGE.format(repo=A38_PUBLIC)
    if not named and known and all(known.values()):
        return MESSAGE.format(repo=EVERY_FETCHED)
    return None


async def refusal(conn: Any, task_id: str, command: str, cwd: str, *, a38: bool = False) -> str | None:
    """`decide` with the visibility of the task's repositories."""
    return decide(command, cwd, await visibility(conn, task_id), a38=a38)
