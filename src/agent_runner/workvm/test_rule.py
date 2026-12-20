"""Agent tests run in a test VM of `test.run`, not in the development VM (ADR-1594; 13-work-vm.md section 12).

The hub names the rule in the device state (`test_rule`, `agent_hub.sessions.test_rule`: the test programs, the
options whose value is the next word and the words that make a matched command no test run); the runner applies it
and has no rule of its own (rule E-76, ADR-538 section 4a as amended by ADR-820). Without the field (an older hub,
which has no such decision) or with null (the switch `tests_in_run_vm` off) nothing is checked; a value in another
form is a visible failure (`RuleMissing`, `decision_missing test_rule`), never a silent default.

`program` reads the command as the shell splits it, with the tokenizer the resource declarations use
(`resources._tokens`: quotes, operators, sub-shells, redirections, comments, here-documents, command and process
substitutions), drops the prefixes the declarations drop (`resources._strip`: `VAR=value`, `sudo`, `env`, `timeout`,
`npx`, `uv run`, ..., and `xargs` with its options) and follows `bash -c TEXT` (any shell, also `-lc` and
`-o pipefail -c`) and every substitution up to `resources.MAX_DEPTH`: `$(...)`, `<(...)` and `>(...)` through the
tokenizer, and a backtick substitution, a `$(...)` inside double quotes and a process substitution inside a word,
which the tokenizer keeps as text or misses, through `hidden` (with the tokenizer's helper for here-documents). It
answers the first simple command the
rule names, or None. No text is searched: a quoted argument of another command is no command (`grep -rn "pytest"
docs`), a command that cannot be split (an open quote) is none. `refusal` is the message of the tool error
`params_invalid` that `WorkVms` answers before any VM is used or started, so the development VM is neither started
nor enlarged for it.

A test the rule names is refused only where `test.run` would take it: a command of a public repository stays in the
development VM (`public_ci.decide` answers a refusal for it), because `test.run` refuses that repository
(`repo_not_allowed`, ADR-552) and a targeted test of it may still be debugged there. That exemption is the existing
decision WV-38 of the device (`docs/platform/runner-logic-inventory.md`, verdict `moves`), used here as `test.run`
uses it; it moves with WV-38 and adds no rule.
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


class RuleMissing(Exception):
    """The device state names `test_rule` in a form the runner cannot apply (rule E-76, ADR-820 §4 and §5): the call is
    refused visibly (`decision_missing test_rule`), never run with a rule of the device's own or without a check."""


MISSING = (
    "decision_missing test_rule: the platform's rule of the tests that run in a test VM is unreadable on this device,"
    " so nothing runs in the work VM now. Try again in a minute; when it stays, tell the person."
)
"""The sentence of the tool error of a malformed rule (printable ASCII)."""


def of(desired: Mapping[str, object] | None) -> Rule | None:
    """The rule the device state names (`test_rule`): None when the hub names none - null, the switch
    `tests_in_run_vm` off, or absent, a hub older than the rule, which has no such decision -, then nothing is
    checked. `RuleMissing` for a value in another form: the runner never makes up a rule and never drops the check
    silently."""
    found = (desired or {}).get("test_rule")
    if found is None:
        return None
    if not isinstance(found, Mapping):
        raise RuleMissing("test_rule is no object")
    programs = found.get("programs")
    valued, exempt = _texts(found.get("valued_options")), _texts(found.get("exempt"))
    if not isinstance(programs, list) or valued is None or exempt is None:
        raise RuleMissing("test_rule misses programs, valued_options or exempt")
    named = [_texts(words) for words in programs]
    if not all(named):
        raise RuleMissing("a program of test_rule is no list of words")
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
    """The command line of a shell's `-c` (`bash -c TEXT`, `sh -lc TEXT`, `bash -o pipefail -c TEXT`, `bash -euo
    pipefail -c TEXT`: a group of short options that ends in `o` or `O` takes the next word as its name, as
    `resources._Resolver._shell` reads it), None for anything else."""
    if posixpath.basename(words[0]) not in resources._SHELLS:
        return None
    index = 1
    while index < len(words):
        word = words[index]
        if not word.startswith(("-", "+")):
            return None
        short = not word.startswith("--")
        if short and "c" in word[1:]:
            return words[index + 1] if index + 1 < len(words) else None
        index += 2 if short and word[-1] in "oO" else 1
    return None


XARGS_VALUED = frozenset({"-I", "-n", "-P", "-L", "-d", "-s", "-E", "-a", "--max-args", "--max-procs", "--delimiter"})
"""The options of `xargs` whose value is the next word (`xargs -n 1 pytest`)."""


def _unwrapped(words: list[str]) -> list[str]:
    """The simple command without its prefixes (`resources._strip`) and, for `xargs`, without `xargs` and its options:
    the program it runs is the command (`find . -name 'test_*.py' | xargs pytest`)."""
    words = resources._strip(words)
    while words and posixpath.basename(words[0]) == "xargs":
        index = 1
        while index < len(words) and words[index].startswith("-"):
            index += 2 if words[index] in XARGS_VALUED else 1
        words = resources._strip(words[index:])
    return words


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
            simple = _unwrapped(words)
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
    return _substituted(command, rule, depth)


def _substituted(command: str, rule: Rule, depth: int) -> str | None:
    """The first test program of a substitution the tokenizer keeps as text (`hidden`)."""
    for part in hidden(command):
        named = program(part, rule, depth + 1)
        if named is not None:
            return named
    return None


def hidden(command: str) -> list[str]:  # noqa: PLR0912 - one branch per kind of character, as `resources._tokens`
    """The commands of the substitutions the shell runs but `resources._tokens` keeps as text: a backtick substitution
    (`` `pytest` ``, also inside double quotes), and the text of every `$(...)`, `<(...)` and `>(...)` when its `)`
    closes it (`_after_char`): a `$(...)` inside double quotes (`"$(pytest)"`) and a process substitution inside a
    word (`echo a<(pytest)`), which the tokenizer misses. Every substitution is walked like the rest, also inside
    double quotes, so its here-documents stay text. What the shell does not run is skipped: single-quoted text, a
    character after a backslash (`` \\`pytest\\` `` is a word), a comment (`#` at the start of a word outside quotes,
    to the line end; a line continuation keeps the word state, and a substitution outside quotes is part of its word)
    and the text lines of a here-document (`resources._HEREDOC`, `resources._past_bodies`; also of an unquoted
    delimiter, whose substitutions the shell would run: a limit of ADR-1594). Arithmetic `$((...))` is skipped whole
    and a here-string `<<<` is no here-document, so neither hides the lines after it. An open quote or backtick ends
    the scan (the shell refuses such a line)."""
    found: list[str] = []
    heredocs: list[tuple[str, bool]] = []
    parens: list[Paren] = []
    double = False
    word_start = True
    index, length = 0, len(command)
    while index < length:
        char = command[index]
        if char == "\\":
            # a line continuation is removed before the words are split, so the word state goes on unchanged
            # (`resources._tokens` does the same); any other escaped character is part of a word
            word_start = word_start and command.startswith("\n", index + 1)
            index += 2
        elif char == "'" and not double:
            end = command.find("'", index + 1)
            if end < 0:
                break
            index, word_start = end + 1, False
        elif char == '"':
            double, word_start = not double, False
            index += 1
        elif char == "`":
            closing = _backtick_end(command, index + 1)
            if closing is None:
                break
            found.append(command[index + 1 : closing])
            index, word_start = closing + 1, False
        elif double and command.startswith("$(", index) and not command.startswith("$((", index):
            # walked like an unquoted one (its here-documents stay text); its `)` resumes the double quotes
            parens.append(Paren(substitution=True, quoted=True, start=index + 2))
            double, word_start, index = False, True, index + 2
        elif double:
            index += 1
        elif char == "#" and word_start:
            newline = command.find("\n", index)
            index = length if newline < 0 else newline
        elif char == "\n":
            index, word_start = resources._past_bodies(command, index + 1, heredocs), True
            heredocs = []
        elif (skipped := _past_operator(command, index, heredocs)) is not None:
            if skipped < 0:
                break
            index, word_start = skipped, False
        else:
            word_start, double, inner = _after_char(command, index, parens)
            if inner is not None:
                found.append(inner)
            index += 1
    return found


@dataclass(frozen=True)
class Paren:
    """An open `(` of `hidden`: whether it opened a substitution (`$(`, `<(`, `>(`), whether that substitution stands
    inside double quotes, and where its text starts."""

    substitution: bool
    quoted: bool
    start: int


def _after_char(command: str, index: int, parens: list[Paren]) -> tuple[bool, bool, str | None]:
    """After the unquoted character at `index`: whether the next character starts a word, whether the double quotes
    resume, and the text of the substitution it closes (None when it closes none). A separator starts a word (blank,
    `;`, `&`, `|`, `<`, `>`, `(`), and so does a `)` that closes a sub-shell; a `)` that closes a command or process
    substitution does not: the substitution is part of its word, so a `#` right after it is no comment (`echo
    $(true)#x` is one word). Its text goes to `program`, because the tokenizer misses a process substitution inside a
    word (`echo a<(pytest)`) and keeps a substitution inside double quotes as text."""
    char = command[index]
    if char == "(":
        substitution = index > 0 and command[index - 1] in "$<>"
        parens.append(Paren(substitution=substitution, quoted=False, start=index + 1))
    elif char == ")" and parens:
        closed = parens.pop()
        if closed.substitution:
            return False, closed.quoted, command[closed.start : index]
    return char in " \t;&|()<>", False, None


def _past_operator(command: str, index: int, heredocs: list[tuple[str, bool]]) -> int | None:
    """Where `hidden` goes on after an arithmetic or a redirection that starts at `index`, outside quotes; None for
    anything else, -1 for an arithmetic that does not close. Arithmetic `$((...))` is no command and is skipped whole,
    as `resources._tokens` does, so its `<<` is no here-document; a here-string `<<<` has no text lines; a
    here-document `<<WORD` notes its delimiter in `heredocs`, whose text lines the next line end skips."""
    if command.startswith("$((", index):
        arithmetic = resources._matching(command, index + 1)
        return -1 if arithmetic is None else arithmetic + 1
    if command.startswith("<<<", index):
        return index + 3
    match = resources._HEREDOC.match(command, index) if command.startswith("<<", index) else None
    if match is None:
        return None
    heredocs.append((next(text for text in match.groups()[1:] if text is not None), match[1] == "-"))
    return match.end()


def _backtick_end(command: str, start: int) -> int | None:
    """The index of the backtick that closes the one before `start` (an escaped backtick inside it is text)."""
    index = start
    while index < len(command):
        if command[index] == "\\":
            index += 2
            continue
        if command[index] == "`":
            return index
        index += 1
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
