"""What the hub answered, kept on this computer for the commands that only read (11-agent-access.md section 8.1).

Every command is a process of its own and would read the same logs, wraps and configuration again. Within
`Account.kept_reads` a command takes them from `kept/` of the state directory instead:

- the membership log of an organization, as long as its head is the one `GET /v1/me` named in this command; with
  another head only the entries after the kept ones are read;
- the platform log, asked for its new entries when it is older than `KEPT_S`;
- the answers of `ANSWERS`, until they are `KEPT_S` old.

Nothing here is trusted more than an answer of the hub: a kept log is verified from its first entry on every use, a wrap
by its signature. A file names the agent and the hub it was read for; for another pairing it does not count. A command
that writes ends the use for its rest (`Account.call`), so a write never builds on a kept answer.

What a reading command can miss for up to `KEPT_S`, and only that: a platform entry (a platform device decertified
since is still taken as certified), a changed configuration, and a wrap made since. Wraps that lack the current key of
a scope the user reads are read again at once (`Account.keys`), and so is a platform log that lacks what a membership
log names (`Account._log`); a new epoch of the user's own credential key is not seen earlier, so a record sealed under
it shows as not opened until then. Who is a member and what a member may read always follows the head the hub names.
"""

from __future__ import annotations

import contextlib
import hashlib
import time
from dataclasses import dataclass, field
from typing import Any

from agent_platform.state import Home

KEPT_S = 60.0
"""How long an answer without a head to compare counts, in seconds."""
WRAPS = "/v1/wraps"
ANSWERS = frozenset({"/v1/config", WRAPS})
"""The `GET` routes whose whole answer is kept."""
VERSION = 1


def file_name(path: str) -> str:
    """The file of a route: a digest, so no part of a path ever names a file."""
    return hashlib.sha256(path.encode()).hexdigest()[:32] + ".json"


@dataclass
class Kept:
    """The kept reads of one command of the agent `agent_id` at the hub `origin`."""

    home: Home
    agent_id: str
    origin: str
    heads: dict[str, object] = field(default_factory=dict)
    """Organization -> the log head `GET /v1/me` named in this command."""
    used: set[str] = field(default_factory=set)
    """The routes answered from a file in this command without asking the hub: those of `ANSWERS`, and the platform
    log while it is fresh."""

    def load(self, path: str) -> dict[str, Any] | None:
        """The kept value of the route, with `fresh` (not older than `KEPT_S`; a time in the future is not fresh)."""
        found = self.home.load_kept(file_name(path))
        named = (found.get("v"), found.get("agent_id"), found.get("hub"), found.get("path"))
        at, value = found.get("at"), found.get("value")
        if named != (VERSION, self.agent_id, self.origin, path) or not isinstance(value, dict):
            return None
        fresh = isinstance(at, int | float) and 0 <= time.time() - at < KEPT_S
        return {"value": value, "fresh": fresh}

    def keep_read(self, path: str, value: dict[str, Any]) -> None:
        """Keep the value of the route; a write that fails costs only the next read."""
        named = {"v": VERSION, "agent_id": self.agent_id, "hub": self.origin, "path": path}
        with contextlib.suppress(OSError):
            self.home.save_kept(file_name(path), {**named, "at": time.time(), "value": value})

    def unasked(self, path: str) -> None:
        """The route was answered from its file in this command without asking the hub (`used`)."""
        self.used.add(path)

    def drop_read(self, path: str) -> None:
        self.used.discard(path)
        with contextlib.suppress(OSError):
            self.home.drop_kept(file_name(path))

    def answered(self, path: str) -> dict[str, Any] | None:
        """The kept answer of a route of `ANSWERS` while it is fresh."""
        found = self.load(path)
        if found is None or not found["fresh"]:
            return None
        self.unasked(path)
        value: dict[str, Any] = found["value"]
        return value

    def kept_log(self, path: str) -> tuple[list[object], dict[str, Any], bool] | None:
        """The kept log of the route: its entries, its head and whether it is fresh. One without entries or without a
        position the hub can be asked to go on from (a whole number from 0) does not count."""
        found = self.load(path)
        if found is None:
            return None
        entries, head = found["value"].get("entries"), found["value"].get("head")
        if not isinstance(entries, list) or not entries or not isinstance(head, dict):
            return None
        seq = head.get("seq")
        return (entries, head, found["fresh"]) if type(seq) is int and seq >= 0 else None
