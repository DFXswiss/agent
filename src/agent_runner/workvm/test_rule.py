"""Agent tests run in a test VM of `test.run`, not in the development VM (ADR-1594; 13-work-vm.md section 12).

The hub names the rule in the device state (`test_rule`, `agent_hub.sessions.test_rule`: the test programs, the
options whose value is the next word and the words that make a matched command no test run); the runner applies it
and has no rule of its own (rule E-76, ADR-538 section 4a as amended by ADR-820). Without the field (an older hub) or
with null (the switch `tests_in_run_vm` off) nothing is checked.

`program` reads the command as the shell splits it, with the tokenizer the resource declarations use
(`resources._tokens`: quotes, operators, sub-shells, redirections, comments, here-documents, command and process
substitutions), drops the prefixes the declarations drop (`resources._strip`: `VAR=value`, `sudo`, `env`, `timeout`,
`npx`, `uv run`, ...) and follows `bash -c TEXT` (any shell, also `-lc`) and every substitution outside double quotes
(inside them the tokenizer keeps it as text, a limit of ADR-1594) up to `resources.MAX_DEPTH`. It answers the first simple command the rule names, or None. No text is searched: a quoted
argument of another command is no command (`grep -rn "pytest" docs`), a command that cannot be split (an open quote)
is none. `refusal` is the message of the tool error `params_invalid` that `WorkVms` answers before any VM is used or
started, so the development VM is neither started nor enlarged for it.

A test the rule names is refused only where `test.run` would take it: a command of a public repository stays in the
development VM (`public_ci.decide` answers a refusal for it), because `test.run` refuses that repository
(`repo_not_allowed`, ADR-552) and a targeted test of it may still be debugged there.
"""

from __future__ import annotations

import posixpath
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from agent_runner.workvm import resources

MESSAGE = (
    "{program} runs tests, and agent tests run in a fresh test VM, never in the development VM (ADR-1594). Request"
    " the operation test.run with this command, its cwd relative to the workspace and kind unit (or integration),"
    " and install what it needs in the same command; it tests your session workspace with its uncommitted edits."
    " Files you changed only inside the work VM are not in it: bring them back with workvm_sync direction from_vm"
    " first. Building, formatting, lint and everything else stay in the work VM."
)
"""The sentence of the refusal (printable ASCII, at most `resources.MESSAGE_LIMIT` characters with any program)."""
PROGRAM_CHARS = 120
"""Characters of the named program at most."""


@dataclass(frozen=True)
class Rule:
    """The hub's rule (module docstring)."""

    programs: tuple[tuple[str, ...], ...]
    valued_options: frozenset[str]
    exempt: frozenset[str]


def of(desired: Mapping[str, object] | None) -> Rule | None:
    """The rule the device state names (`test_rule`), None when it names none or a malformed one (then nothing is
    checked: the runner never makes up a rule)."""
    found = (desired or {}).get("test_rule")
    if not isinstance(found, Mapping):
        return None
    programs = found.get("programs")
    valued, exempt = _texts(found.get("valued_options")), _texts(found.get("exempt"))
    if not isinstance(programs, list) or valued is None or exempt is None:
        return None
    named = [_texts(words) for words in programs]
    if not all(named):
        return None
    return Rule(tuple(tuple(words) for words in named if words), frozenset(valued), frozenset(exempt))


def _texts(value: object) -> list[str] | None:
    """`value` as a list of words, None unless it is a list of non-empty texts (`of` refuses a program without words:
    the empty list is falsy)."""
    if not isinstance(value, list) or not all(isinstance(word, str) and word for word in value):
        return None
    return [str(word) for word in value]


def _same(pattern: str, word: str) -> bool:
    """A word of the rule names a word of the command: equal, or a prefix when it ends in `*`."""
    if pattern.endswith("*"):
        return word.startswith(pattern[:-1])
    return word == pattern


def _named(words: Sequence[str], rule: Rule) -> str | None:
    """The words of the program of `words` (a simple command without prefixes) when the rule names it."""
    head = posixpath.basename(words[0])
    if any(word in rule.exempt for word in words[1:]):
        return None
    for program in rule.programs:
        if not _same(program[0], head):
            continue
        index, matched = 1, [head]
        for pattern in program[1:]:
            while index < len(words) and words[index].startswith("-") and words[index] != pattern:
                index += 2 if words[index] in rule.valued_options else 1
            if index >= len(words) or not _same(pattern, words[index]):
                break
            matched.append(words[index])
            index += 1
        else:
            return " ".join(matched)
    return None


def _inline(words: Sequence[str]) -> str | None:
    """The command line of a shell's `-c` (`bash -c TEXT`, `sh -lc TEXT`), None for anything else."""
    if posixpath.basename(words[0]) not in resources._SHELLS:
        return None
    for index, word in enumerate(words[1:], start=1):
        if not word.startswith(("-", "+")):
            return None
        if not word.startswith("--") and "c" in word[1:]:
            return words[index + 1] if index + 1 < len(words) else None
    return None


def program(command: str, rule: Rule, depth: int = 0) -> str | None:
    """The first test program the rule names in `command` (module docstring), None when it names none."""
    tokens = resources._tokens(command)
    if tokens is None or depth > resources.MAX_DEPTH:
        return None
    words: list[str] = []
    skip = False
    for token in [*tokens, resources._LINE]:
        if isinstance(token, resources._Substitution):
            found = program(token, rule, depth + 1)
            if found is not None:
                return found
            continue
        if skip:  # the target of a redirection
            skip = False
            continue
        operator = isinstance(token, resources._Operator)
        if token == resources._LINE or (operator and "<" not in token and ">" not in token):
            simple = resources._strip(words)
            words = []
            if not simple:
                continue
            inline = _inline(simple)
            found = program(inline, rule, depth + 1) if inline is not None else _named(simple, rule)
            if found is not None:
                return found
        elif operator:
            skip = True
        else:
            words.append(token)
    return None


def refusal(command: str, rule: Rule | None) -> str | None:
    """The message of the refusal of a `workvm_exec` of `command` (module docstring), None when the rule names no test
    program in it or there is no rule."""
    if rule is None:
        return None
    found = program(command, rule)
    if found is None:
        return None
    return resources.printable(MESSAGE.format(program=found[:PROGRAM_CHARS]))
