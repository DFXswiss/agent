"""The attribution patterns of the approval gate's own A38 assessment (ADR-871, addendum of 2026-12-19): pure, no I/O.

The A38 guard's attribution scan needs its patterns (`docs/a38-guard.md`, "Attribution patterns"): one JSON object with
`tool_tokens`, `session_headers` and `noreply_emails`. The guard workflows of the adopters take them from the Actions
variable `A38_ATTRIBUTION_PATTERNS`; the gate cannot read that variable with the live App (no permission Variables
read, and the owner decided on 2026-12-19 that no permission, App, installation, secret or key changes). So the gate
takes its patterns from a reviewed, versioned source of this repository: the list of AI vendor and model names that
the platform already keeps for its own texts (`vendor_names`, ADR-657, the owner's permanent rule).

**Derived** (`TRUSTED`): `tool_tokens` are the names of `vendor_names.TERMS`; `session_headers` are `<Name>-Session`
for each of them; `noreply_emails` are `noreply@<domain>` and `no-reply@<domain>` for each of `vendor_names.AI_DOMAINS`.
The guard compares an address with an entry as a whole (`fullmatch`), so an entry is a whole address, never a domain
alone. Stricter than needed is safe here: an extra match only flags attribution of AI.

**Merged** (`merged`): a variable the gate can read is added to the trusted lists, key by key, without duplicates (the
guard ignores case, so duplicates are found ignoring case). A variable that is not valid for the guard, or a union that
exceeds the guard's limits, is handed to the guard as it is, which then refuses every assessment with its own reason:
nothing of a readable variable is dropped silently, and nothing passes on a pattern source the guard refuses. An
unreadable variable leaves the trusted lists alone; they are never empty.

**Version** (`Patterns.version`): the SHA-256 of the exact value handed to the guard. The gate keeps it with every
verdict (`approval_gate.Facts.patterns_version`, `Gate.judged`), so a verdict never outlives a change of its patterns.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable, Mapping
from dataclasses import dataclass

from agent_runner.github import vendor_names

KEYS = ("tool_tokens", "session_headers", "noreply_emails")
"""The keys of the guard's pattern object (`agent_cli.a38_guard._ATTRIBUTION_PATTERN_KEYS`), in its order."""
MAILBOXES = ("noreply", "no-reply")
"""The local parts of a vendor's no-reply address."""


@dataclass(frozen=True)
class Patterns:
    """The value handed to the guard (`A38_ATTRIBUTION_PATTERNS`) and its version (`version_of`)."""

    value: str
    version: str


def version_of(value: str) -> str:
    """The version of a pattern value: the SHA-256 of its UTF-8 bytes, in hex."""
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def canonical(data: Mapping[str, list[str]]) -> str:
    """The pattern object as compact JSON with its keys in the guard's order."""
    return json.dumps({key: list(data[key]) for key in KEYS}, separators=(",", ":"), ensure_ascii=True)


def _unique(values: Iterable[str]) -> list[str]:
    """`values` in their order, without a repetition ignoring case (the guard matches ignoring case)."""
    seen: set[str] = set()
    found: list[str] = []
    for value in values:
        if value.casefold() not in seen:
            seen.add(value.casefold())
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
"""The patterns of the gate when no variable is readable."""


def merged(variable: str | None) -> Patterns:
    """The patterns of one assessment: `TRUSTED_PATTERNS` with the readable variable `variable` added (module
    docstring, "Merged"); None: no variable was readable."""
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
