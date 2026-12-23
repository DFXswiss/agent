"""Reads a shell line for an A38 run and for the repositories it names (ADR-655).

The hold of the full test suite before Review 1 (`full_suite`) asks it which commands run the A38 local CI report or a
job of the A38 manifest (`is_a38_run`), which repository such a run measures (`a38_target`) and which repositories of
the workspace a command names (`concerned`). It reads text only and refuses nothing.
"""

from __future__ import annotations

import re
import shlex

_NAME = r"[A-Za-z0-9_.-]{1,100}"
_PATH_RE = re.compile(rf"(?<![A-Za-z0-9_.-])(?:repos|bundles)/({_NAME})/({_NAME})")
_REPOSITORY_RE = re.compile(rf"--repository(?:=|\s+)['\"]?({_NAME})/({_NAME})")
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
