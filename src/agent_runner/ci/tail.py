"""The failure tail of a CI check (ADR-080, clarification of 2026-12-16; spec 16 section 18.1).

Owner decision of 2026-12-16: per CI check the hub keeps only the step that failed, its exit code and the last 8 KiB of
that step's output, secrets masked, sealed with the workgroup key inside the `ci.check` event it already stores. A check
of `.agent/ci.json` is one step (its one command), so the step is the check itself; the tail is taken only when the
check ended red with a job (`TAIL_STATES`), never for one that passed or was cancelled. The rule of ADR-080 stays: the
hub stores no full log.

- `masked`: the output with every form of a secret this module knows replaced by `MASK` - private key blocks, the
  tokens of GitHub, GitLab, Slack, AWS, Stripe-like `sk-`/`rk-` keys, JSON Web Tokens, the password of a URL, a bearer
  or basic credential and the value of an assignment whose name says it holds a secret (`PASSWORD=`, `api_key: ...`).
  A check gets no credential from the platform (spec 16 section 18.1, step 3), so these are secrets a repository or
  its tools print; masking runs on the whole text read before the tail is cut, so a secret across the cut is masked too.
  A value is masked to its end however long it is, and a key block that began before the text read is masked up to its
  END line. Every pattern ends in one open character class after a bounded start, so untrusted output cannot slow the
  runner.
- `failure_tail`: the masked last `TAIL_BYTES` bytes of the output as text (a character cut at the start is dropped);
  None for empty output.
"""

from __future__ import annotations

import re

TAIL_BYTES = 8192
"""The bytes of output a failure tail keeps at most (8 KiB, owner decision of 2026-12-16)."""
TAIL_STATES = frozenset({"failed", "timed_out", "error"})
"""The end states of a check whose tail is kept: red by the check's own run, never `passed` or `cancelled`."""
MASK = "[masked]"
_BEGIN_KEY = re.compile(r"-----BEGIN [A-Z0-9 ]{0,40}PRIVATE KEY( BLOCK)?-----")
_END_KEY = re.compile(r"-----END [A-Z0-9 ]{0,40}PRIVATE KEY( BLOCK)?-----")
_TOKENS = re.compile(
    "|".join(
        (
            r"\bgh[pousr]_[A-Za-z0-9]{20,}",
            r"\bgithub_pat_[A-Za-z0-9_]{20,}",
            r"\bglpat-[A-Za-z0-9_-]{20,}",
            r"\bxox[abposr]-[A-Za-z0-9-]{10,}",
            r"\b(?:AKIA|ASIA)[A-Z0-9]{16}\b",
            r"\b(?:sk|rk)-[A-Za-z0-9_-]{20,}",
            # one start per run of the class (not after every `-` in it), so a run without a dot costs linear time
            r"(?<![A-Za-z0-9_-])eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}",
        )
    )
)
"""A token is masked to its last character, however long: each form is one character class after a fixed prefix, which
matches once it started, except the JSON Web Token, which may start only once in a run of its class."""
_URL_PASSWORD = re.compile(r"(://[^/\s:@]{1,256}:)[^@\s/]+(@)")
_AUTHORIZATION = re.compile(r"(?i)(\b(?:bearer|basic|token)\s{1,8})[A-Za-z0-9._~+/=-]{8,}")
_WORD = r"(?:password|passwd|secret|token|api[_-]?key|private[_-]?key|access[_-]?key|credential)"
_QUOTED = r"\"[^\"\n]*\"?|'[^'\n]*'?"
_ASSIGNMENT = re.compile(
    rf"(?i)((?<![A-Za-z0-9])[A-Za-z0-9_.-]{{0,64}}{_WORD}[A-Za-z0-9_.-]{{0,64}}[\"']?\s{{0,8}}=\s{{0,8}})"
    rf"({_QUOTED}|[^\s\"']+)"
)
"""The value of an assignment with `=` whose name holds a secret's word: to its closing quote, or unquoted to the next
whitespace or quote however long, `}`, `]`, `,` and `;` included (a generated password may hold them), also when a token
form masked its front already. The name may hold dots anywhere (`jwt.secret.key=`)."""
_FIELD = re.compile(
    rf"(?i)((?<![A-Za-z0-9])[A-Za-z0-9_.-]{{0,64}}{_WORD}[A-Za-z0-9_-]{{0,64}}[\"']?\s{{0,8}}:(?!:)\s{{0,8}})"
    rf"(\[masked\][^\s\"',;}}\]]*|{_QUOTED}|[^\s\"',;}}\]]+)"
)
"""The value of a field with `:` whose name holds a secret's word (YAML, JSON, a header): to its closing quote, or
unquoted to the next whitespace, quote or `,`, `;`, `}`, `]` (`{"api_key":12345}`) however long, also the rest of a
value whose front a token form masked. The name may hold dots only before the word (`db.password:`) and `::` is no
field, so a file name with such a word (`tests/test_token.py::test_refresh`, `src/credential.ts:12:5`) keeps its test
name and line.

In both forms the name starts after any character that is no letter or digit, so a part of a long dotted name
(`a.very.long.namespace.db.password=`) is one, and each start does bounded work (`{0,64}`), so a long run costs linear
time."""


def _keys_masked(text: str) -> str:
    """Every line from a private key's BEGIN line to its END line (or to the end of the text) as one `MASK`. An END line
    before any BEGIN line ends a block that began before the text (the 32 KiB the CI area reads): everything up to it is
    masked as well."""
    lines, out = text.split("\n"), []
    first_end = next((n for n, line in enumerate(lines) if _END_KEY.search(line)), None)
    first_begin = next((n for n, line in enumerate(lines) if _BEGIN_KEY.search(line)), None)
    inside = first_end is not None and (first_begin is None or first_end < first_begin)
    if inside:
        out.append(MASK)
    for line in lines:
        if not inside and _BEGIN_KEY.search(line):
            inside = True
            out.append(MASK)
        elif not inside:
            out.append(line)
        if inside and _END_KEY.search(line):
            inside = False
    return "\n".join(out)


def masked(text: str) -> str:
    """`text` with every known form of a secret replaced by `MASK` (module docstring)."""
    found = _keys_masked(text)
    found = _TOKENS.sub(MASK, found)
    found = _URL_PASSWORD.sub(lambda match: f"{match.group(1)}{MASK}{match.group(2)}", found)
    found = _AUTHORIZATION.sub(lambda match: f"{match.group(1)}{MASK}", found)
    found = _ASSIGNMENT.sub(lambda match: f"{match.group(1)}{MASK}", found)
    return _FIELD.sub(lambda match: f"{match.group(1)}{MASK}", found)


def failure_tail(text: str) -> str | None:
    """The masked last `TAIL_BYTES` bytes of `text` (module docstring); None when nothing is left."""
    data = masked(text).encode("utf-8")[-TAIL_BYTES:]
    cut = data.decode("utf-8", errors="ignore")
    return cut or None
