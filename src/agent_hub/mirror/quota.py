"""The GitHub quota the hub and the mirror process share (ADR-4716 section 4).

Both read GitHub through the same installations, and GitHub counts their requests together.
Each keeps its own `RateGuard` per installation in memory, so each tells the other what its guards know: the windows
GitHub's answers named and the holds of its rate limit answers, and the hold of the ledger's requests.
Taking such a word is the guard's own rule for an answer (`RateGuard.observe`: the lowest remaining of a window counts,
and `hold`: the latest end counts), so a word that arrives late or twice changes nothing, and both guards pause at the
same reading.
"""

from __future__ import annotations

from typing import Any

from agent_hub import github_access
from agent_hub.dfx_app import shared
from agent_hub.pulls import reader, reconciler
from agent_hub.pulls.github_app import RateGuard

Word = dict[str, Any]
"""What one process says of its guards: `g`, a row per installation of its ID, the hold and the windows by resource
(remaining, reset, limit), and `l`, the hold of the ledger."""


def _guards(config: Any) -> dict[int, RateGuard]:
    """The guards of this process by installation: the provider's of the one App, else the one of the reader App."""
    provider = shared.current()
    if provider is not None:
        return provider.guards()
    installation = github_access.installation_of(config)
    if installation is None:
        return {}
    found = [item.app.guard for item in (reader.current(), reconciler.current()) if item is not None and item.app]
    return {installation.credentials.installation_id: found[0]} if found else {}


def word(config: Any) -> Word:
    """What the guards of this process know now, from memory."""
    provider = shared.current()
    rows = [
        [
            installation,
            guard.hold_until,
            {
                name: [[item.remaining, item.reset_at, item.limit] for item in windows]
                for name, windows in guard.windows.items()
                if windows
            },
        ]
        for installation, guard in sorted(_guards(config).items())
    ]
    return {"g": rows, "l": 0.0 if provider is None else provider.ledger_hold}


def take(config: Any, said: Word, now: float) -> None:
    """Take what the other process's guards know into this one's (module docstring)."""
    provider = shared.current()
    known = _guards(config)
    for installation, hold_until, windows in said["g"]:
        guard = known.get(installation) if provider is None else provider.guard_of(installation)
        if guard is None:
            continue
        for resource, readings in windows.items():
            for remaining, reset_at, limit in readings:
                guard.observe(remaining, reset_at, resource, now=now, limit=limit)
        if hold_until is not None and hold_until > now:
            guard.hold(hold_until)
    if provider is not None and said["l"] > now:
        provider.hold_ledger(said["l"])
