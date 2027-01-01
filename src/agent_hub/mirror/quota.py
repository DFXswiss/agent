"""The GitHub quota the hub and the mirror process share (ADR-4716 section 4).

Both read GitHub through the same installations, and GitHub counts their requests together.
Each keeps its own `RateGuard` per installation in memory, so each tells the other what its guards know: the windows
GitHub's answers named and the holds of its rate limit answers, and the hold of the ledger's requests.
Taking such a word is the guard's own rule for an answer (`RateGuard.observe`: the lowest remaining of a window counts,
and `hold`: the latest end counts), so a word that arrives late or twice changes nothing, and both guards pause at the
same reading.
"""

from __future__ import annotations

import json
from typing import Any

from agent_hub import github_access
from agent_hub.dfx_app import shared
from agent_hub.dfx_app.provider import DfxAppProvider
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


def size(said: Word) -> int:
    """The bytes of a word in a message (`agent_hub.mirror.link`), all of them ASCII."""
    return len(json.dumps(said, separators=(",", ":")))


def parts(said: Word, room: int) -> list[Word]:
    """The word as words of at most `room` bytes each, itself while it is no longer than that. Each part is a word that
    `take` understands alone, and all of them together say the same as the whole: an installation's hold stands in each
    part that names the installation, and the hold of the ledger in every part."""
    if size(said) <= room:
        return [said]
    found: list[Word] = []
    rows: list[Any] = []
    for installation, hold_until, windows in said["g"]:
        pieces: list[Any] = [
            [installation, hold_until, {name: [reading]}] for name, readings in windows.items() for reading in readings
        ]
        for piece in pieces or [[installation, hold_until, {}]]:
            if rows and size({**said, "g": [*rows, piece]}) > room:
                found.append({**said, "g": rows})
                rows = []
            rows.append(piece)
    return [*found, {**said, "g": rows}]


def holder(config: Any) -> object | None:
    """What holds the guards of this process now, None before there is one: when it changes, the new guards know nothing
    of the others' words yet."""
    provider = shared.current()
    return provider if provider is not None else next(iter(_guards(config).values()), None)


def take(config: Any, said: Word, now: float) -> None:
    """Take what the other process's guards know into this one's (module docstring)."""
    provider = shared.current()
    _take(provider, _guards(config) if provider is None else {}, said, now)


def take_into(provider: DfxAppProvider, said: Word, now: float) -> None:
    """`take` for a provider this process does not use yet (`shared.before_use`)."""
    _take(provider, {}, said, now)


def _take(provider: DfxAppProvider | None, known: dict[int, RateGuard], said: Word, now: float) -> None:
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
