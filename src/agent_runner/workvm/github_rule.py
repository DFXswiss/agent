"""Only the hub talks to GitHub: a session's direct GitHub access is refused before it runs (ADR-1695).

The hub names the rule in the device state (`github_rule`, `agent_hub.sessions.github_rule`: GitHub's command line
clients, the words that make such a client only print about itself, GitHub's hosts, the commands whose words are text
and the platform operations to name); the runner applies it and has no rule of its own (rule E-76, ADR-538 section 4a
as amended by ADR-820). Without the field (an older hub) or with null (the switch `github_hub_only` off) nothing is
checked; a value in another form is a visible failure (`RuleMissing`, `decision_missing github_rule`), never a silent
default.

`command_access` reads a command as the shell splits it, with the reader of the test rule (`test_rule`: the tokenizer of
the resource declarations, its prefixes, `bash -c`, every substitution, backticks and `$(...)` inside double quotes) and
answers the first direct access it finds:

- a simple command whose program the rule names (`gh pr view 1`, `sudo -E gh api /user`), unless an exempt word
  follows it (`gh --version`);
- a word of any other simple command that addresses one of the rule's hosts (`addresses`): a URL with that host
  (`https://api.github.com/user`, `git+https://github.com/o/r`, `ssh://git@github.com/o/r`, also behind `--url=` or
  inside inline code such as `python -c "urlopen('https://api.github.com')"`), the form `git@github.com:o/r.git`, or the
  host followed by a path (`github.com/o/r`).
  The words of a command the rule names as text (`echo`, `grep`, `git commit`, ...: `text`) are not read, so a search
  for a URL or a commit message that names one is no access.

`url_access` judges the URL of `workvm_browse`, `browser_navigate` and `browser.open`. `refusal` is the message of the
tool error `params_invalid`; nothing runs in place of the refused command (no fallback, no other tree, no other host).
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from urllib.parse import urlsplit

from agent_runner.workvm import resources
from agent_runner.workvm import test_rule as words_rule

MESSAGE = (
    "{access} reaches GitHub directly, and only the platform's hub talks to GitHub (ADR-1695): no gh, no git remote,"
    " no API call, no page of GitHub from a session, also not anonymously. Ask the hub instead with its operations"
    " ({operations}). If none of them gives what you need, say so in your answer as a missing hub capability; never"
    " call GitHub yourself."
)
"""The sentence of the refusal (printable ASCII, at most `resources.MESSAGE_LIMIT` characters)."""
ACCESS_CHARS = 120
"""Characters of the named access at most."""
OPERATIONS_CHARS = 420
"""Characters of the named operations at most."""


@dataclass(frozen=True)
class Rule:
    """The hub's rule (module docstring)."""

    programs: words_rule.Rule
    text: words_rule.Rule
    hosts: tuple[str, ...]
    operations: tuple[str, ...]


class RuleMissing(Exception):
    """The device state names `github_rule` in a form the runner cannot apply (rule E-76, ADR-820 §4 and §5): the call
    is refused visibly (`decision_missing github_rule`), never run with a rule of the device's own or without a
    check."""


MISSING = (
    "decision_missing github_rule: the platform's rule of direct GitHub access is unreadable on this device, so"
    " nothing runs now. Try again in a minute; when it stays, tell the person."
)
"""The sentence of the tool error of a malformed rule (printable ASCII)."""
_HOST_RE = re.compile(r"^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?(\.[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?)+$")
"""A host of the rule: lower case labels, at least two."""


def of(desired: Mapping[str, object] | None) -> Rule | None:
    """The rule the device state names (`github_rule`): None when the hub names none - null, the switch
    `github_hub_only` off, or absent, a hub older than the rule -, then nothing is checked. `RuleMissing` for a value
    in another form: the runner never makes up a rule and never drops the check silently."""
    found = (desired or {}).get("github_rule")
    if found is None:
        return None
    if not isinstance(found, Mapping):
        raise RuleMissing("github_rule is no object")
    programs, text = _programs(found.get("programs")), _programs(found.get("text"))
    exempt, hosts = words_rule._texts(found.get("exempt")), words_rule._texts(found.get("hosts"))
    operations = words_rule._texts(found.get("operations"))
    if programs is None or text is None or exempt is None or hosts is None or operations is None:
        raise RuleMissing("github_rule misses programs, text, exempt, hosts or operations")
    if not hosts or not all(_HOST_RE.fullmatch(host) for host in hosts):
        raise RuleMissing("a host of github_rule is no lower case host name")
    return Rule(
        programs=words_rule.Rule(programs, frozenset(), frozenset(exempt)),
        text=words_rule.Rule(text, frozenset(), frozenset()),
        hosts=tuple(hosts),
        operations=tuple(operations),
    )


def _programs(value: object) -> tuple[tuple[str, ...], ...] | None:
    """A list of programs (each a non-empty list of words) as a tuple, None in any other form."""
    if not isinstance(value, list):
        return None
    named = [words_rule._texts(words) for words in value]
    if not all(named):
        return None
    return tuple(tuple(words) for words in named if words)


def host_of(host: str, hosts: Sequence[str]) -> bool:
    """Whether `host` is one of `hosts` or below one of them (`api.github.com` below `github.com`), without case and a
    trailing dot."""
    name = host.strip().rstrip(".").lower()
    return any(name == known or name.endswith("." + known) for known in hosts)


_URL_RE = re.compile(r"(?i)[a-z][a-z0-9+.-]*://(?:[^\s/@'\"]*@)?\[?([^\s/:?#'\"\]\\]+)")
"""A URL anywhere in a word (also behind `--url=`, inside inline code): its host."""
_SCP_RE = re.compile(r"^(?:[A-Za-z0-9._-]+@)?([A-Za-z0-9.-]+\.[A-Za-z]{2,}):(?!//)")
"""The form `git@github.com:o/r.git` (and `github.com:o/r`): its host."""
_PATH_RE = re.compile(r"^(?:[A-Za-z0-9._-]+@)?([A-Za-z0-9.-]+\.[A-Za-z]{2,})/")
"""A host followed by a path (`github.com/o/r`, as `go get` takes it): its host."""


def addresses(word: str, hosts: Sequence[str]) -> bool:
    """Whether `word` addresses one of `hosts` (module docstring): a URL anywhere in it, or the whole word - or its
    value after `=` - in the form `user@host:path` or `host/path`."""
    if any(host_of(match.group(1), hosts) for match in _URL_RE.finditer(word)):
        return True
    for part in (word, word.split("=", 1)[1] if "=" in word else ""):
        for pattern in (_SCP_RE, _PATH_RE):
            match = pattern.match(part)
            if match is not None and "://" not in part and host_of(match.group(1), hosts):
                return True
    return False


def _simple(words: list[str], rule: Rule, depth: int) -> str | None:
    """The access of one simple command (its words without prefixes, `test_rule._unwrapped`)."""
    inline = words_rule._inline(words)
    if inline is not None:
        return command_access(inline, rule, depth + 1)
    named = words_rule._named(words, rule.programs)
    if named is not None:
        return named
    if words_rule._named(words, rule.text) is not None:
        return None
    for word in words:
        if addresses(word, rule.hosts):
            return f"{words[0].rsplit('/', 1)[-1]} {word}"
    return None


def command_access(command: str, rule: Rule, depth: int = 0) -> str | None:
    """The first direct GitHub access of `command` (module docstring), None when it has none."""
    tokens = resources._tokens(command)
    if tokens is None or depth > resources.MAX_DEPTH:
        return None
    words: list[str] = []
    skip = False
    for token in [*tokens, resources._LINE]:
        if isinstance(token, resources._Substitution):
            found = command_access(token, rule, depth + 1)
            if found is not None:
                return found
            continue
        if skip:  # the target of a redirection
            skip = False
            continue
        operator = isinstance(token, resources._Operator)
        if token == resources._LINE or (operator and "<" not in token and ">" not in token):
            simple = words_rule._unwrapped(words)
            words = []
            found = _simple(simple, rule, depth) if simple else None
            if found is not None:
                return found
        elif operator:
            skip = True
        else:
            words.append(token)
    for part in words_rule.hidden(command):
        found = command_access(part, rule, depth + 1)
        if found is not None:
            return found
    return None


def url_access(url: object, rule: Rule) -> str | None:
    """The URL itself when its host is one of the rule's (a page or an API of GitHub), else None."""
    if not isinstance(url, str):
        return None
    try:
        host = urlsplit(url.strip()).hostname
    except ValueError:
        return None
    return url.strip() if host is not None and host_of(host, rule.hosts) else None


def _message(access: str, rule: Rule) -> str:
    operations = ", ".join(rule.operations)[:OPERATIONS_CHARS]
    return resources.printable(MESSAGE.format(access=access[:ACCESS_CHARS], operations=operations))


def refusal(command: str, rule: Rule | None) -> str | None:
    """The message of the refusal of a `workvm_exec` or `test.run` of `command`, None when it reaches GitHub nowhere
    the rule sees or there is no rule."""
    if rule is None:
        return None
    found = command_access(command, rule)
    return None if found is None else _message(found, rule)


def url_refusal(url: object, rule: Rule | None) -> str | None:
    """The message of the refusal of a `workvm_browse`, `browser_navigate` or `browser.open` of `url`, None when its
    host is no GitHub host or there is no rule."""
    if rule is None:
        return None
    found = url_access(url, rule)
    return None if found is None else _message(found, rule)
