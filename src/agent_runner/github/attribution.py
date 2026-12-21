"""The attribution patterns of the approval gate's own A38 assessment (ADR-871, addendum of 2026-12-19): pure, no I/O.

The A38 guard's attribution scan needs its patterns (`docs/a38-guard.md`, "Attribution patterns"): one JSON object with
`tool_tokens`, `session_headers` and `noreply_emails`. The guard workflows of the adopters took them from the Actions
variable `A38_ATTRIBUTION_PATTERNS`; the live App cannot read the organization's variable (no permission Variables
read, and the owner decided on 2026-12-19 that no permission, App, installation, secret or key changes). So the gate
takes its patterns from a reviewed, versioned source of this repository: the list of AI vendor and model names that
the platform already keeps for its own texts (`vendor_names`, ADR-657, the owner's permanent rule).

**Derived** (`TRUSTED`): `tool_tokens` are the names of `vendor_names.TERMS`; `session_headers` are `<Name>-Session`
for each of them; `noreply_emails` are `noreply@<domain>` and `no-reply@<domain>` for each of `vendor_names.AI_DOMAINS`.
The guard compares an address with an entry as a whole (`fullmatch`), so an entry is a whole address, never a domain
alone. Stricter than needed is safe here: an extra match only flags attribution of AI.

**Merged** (`merged`): a variable the gate can read is added to the trusted lists, key by key, without duplicates (an
entry is a duplicate only where a kept entry matches it as a whole as the guard's `re` does, ignoring case). A
variable that is not valid for the guard, or a union that exceeds the guard's limits, is handed to the guard as it
is, which then refuses every assessment with its own reason: nothing of a readable variable is dropped silently, and
nothing passes on a pattern source the guard refuses.

**Unverifiable** (`unverified`, `acknowledged`): a variable that may exist but cannot be read (403, 401) is no absent
variable. The gate then fails closed with the reason `Patterns.unverifiable`, unless the approval policy records that
a person with access verified the organization's variable is covered by exactly this trusted set (`a38.attribution`,
`verified_digest` equal to `TRUSTED_PATTERNS.version`). The evidence for that record is a passing run of `agent a38
attribution-parity`, which counts what `uncovered` finds and never shows an entry.

**Version** (`Patterns.version`): the SHA-256 of the exact value handed to the guard, with the state of an unverifiable
or acknowledged source. The gate keeps it with every verdict (`approval_gate.Facts.patterns_version`, `Gate.judged`),
so a verdict never outlives a change of its patterns.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any

from agent_runner.github import vendor_names

KEYS = ("tool_tokens", "session_headers", "noreply_emails")
"""The keys of the guard's pattern object (`agent_cli.a38_guard._ATTRIBUTION_PATTERN_KEYS`), in its order."""
MAILBOXES = ("noreply", "no-reply")
"""The local parts of a vendor's no-reply address."""


@dataclass(frozen=True)
class Patterns:
    """The value handed to the guard (`A38_ATTRIBUTION_PATTERNS`), its version, and why the source of the patterns is
    unverifiable (empty: verified, or acknowledged by the policy)."""

    value: str
    version: str
    unverifiable: str = ""


def version_of(value: str) -> str:
    """The version of a pattern value: the SHA-256 of its UTF-8 bytes, in hex."""
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def canonical(data: Mapping[str, list[str]]) -> str:
    """The pattern object as compact JSON with its keys in the guard's order."""
    return json.dumps({key: list(data[key]) for key in KEYS}, separators=(",", ":"), ensure_ascii=True)


def _unique(values: Iterable[str]) -> list[str]:
    """`values` in their order, without an entry that an entry already kept matches as a whole the way the guard
    matches (`re` ignoring case). Never `str.casefold`: it maps text the guard's `re` does not (a ligature such as
    U+FB06 to `st`), and dropping such an entry would drop a rule of a readable variable."""
    found: list[str] = []
    for value in values:
        if not any(re.fullmatch(re.escape(kept), value, re.IGNORECASE) for kept in found):
            found.append(value)
    return found


def derived() -> dict[str, list[str]]:
    """The patterns derived from `vendor_names` (module docstring, "Derived")."""
    return {
        "tool_tokens": _unique(vendor_names.TERMS),
        "session_headers": _unique(f"{term.capitalize()}-Session" for term in vendor_names.TERMS),
        "noreply_emails": _unique(f"{box}@{domain}" for domain in vendor_names.AI_DOMAINS for box in MAILBOXES),
    }


TRUSTED = derived()
"""The trusted pattern lists, derived once at import."""
TRUSTED_PATTERNS = Patterns(canonical(TRUSTED), version_of(canonical(TRUSTED)))
"""The patterns of the gate when every variable is verified absent; its version is the digest an acknowledgement
names (`a38.attribution.verified_digest`)."""


def merged(variable: str | None) -> Patterns:
    """The patterns of one assessment: `TRUSTED_PATTERNS` with the readable variable `variable` added (module
    docstring, "Merged"); None: every variable is verified absent."""
    if variable is None:
        return TRUSTED_PATTERNS
    from agent_cli.a38_guard import AttributionPatternsError, parse_attribution_patterns  # noqa: PLC0415

    try:
        parse_attribution_patterns(variable)
    except AttributionPatternsError:
        # the guard refuses the variable with its own reason on every assessment: fail closed, never drop it
        return Patterns(variable, version_of(variable))
    data = json.loads(variable)  # the guard parsed it: an object with exactly `KEYS`, each a list of strings
    value = canonical({key: _unique([*TRUSTED[key], *data[key]]) for key in KEYS})
    # a union over the guard's limits is refused by the guard with its own reason, like an invalid variable
    return Patterns(value, version_of(value))


def unverified(reason: str) -> Patterns:
    """The trusted patterns with the reason the gate fails closed with: a variable may exist but cannot be read."""
    value = TRUSTED_PATTERNS.value
    return Patterns(value, version_of(f"{value}\nunverifiable: {reason}"), reason)


def acknowledged(digest: str) -> Patterns:
    """The trusted patterns where the policy records that the unreadable organization variable is covered by the
    trusted set of `digest` (the caller checked that it is the current one)."""
    value = TRUSTED_PATTERNS.value
    return Patterns(value, version_of(f"{value}\nacknowledged: {digest}"))


_TRUSTED_TOKENS = "|".join(re.escape(token) for token in TRUSTED["tool_tokens"])
_COVERED_TOKEN = re.compile(rf"(?i)(?<![^\x00-\x7f]|\w)(?:{_TRUSTED_TOKENS})(?![^\x00-\x7f]|\w)")
"""A trusted token inside a token entry, bounded on each side by the entry's start or end or by an ASCII character that
is no word character. Never the guard's `\\b`: a non-ASCII character that is no word character (the combining
character U+0345) is a boundary for `\\b`, yet the guard's case-insensitive `re` also matches it as a letter (U+0399,
U+03B9, U+1FBE), so the entry would match text the trusted tokens do not. Coverage that is not proved fails closed."""


def uncovered(variable: Mapping[str, Any]) -> dict[str, tuple[int, int]]:
    """Per key of a variable the guard accepts (`parse_attribution_patterns`, the caller's check): how many entries it
    has and how many of them the trusted set does not cover, as the guard matches them - a token whose every match
    the trusted `tool_tokens` also match (a trusted token inside it, bounded on each side by the entry's start or end
    or by an ASCII character that is no word character; a non-ASCII neighbour never counts as a boundary), a header
    the trusted headers match, an address the trusted addresses match as a whole. Counts only: no entry leaves this
    function."""
    from agent_cli.a38_guard import parse_attribution_patterns  # noqa: PLC0415

    trusted = parse_attribution_patterns(TRUSTED_PATTERNS.value)
    checks = {
        "tool_tokens": lambda entry: _COVERED_TOKEN.search(entry) is not None,
        "session_headers": lambda entry: trusted.session_header.search(f"{entry}:") is not None,
        "noreply_emails": lambda entry: trusted.noreply_email.fullmatch(entry) is not None,
    }
    found: dict[str, tuple[int, int]] = {}
    for key in KEYS:
        entries = [entry for entry in variable[key] if isinstance(entry, str)]
        found[key] = (len(entries), sum(1 for entry in entries if not checks[key](entry)))
    return found
