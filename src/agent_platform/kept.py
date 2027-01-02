"""What the hub answered, kept on this computer for the commands that only read (11-agent-access.md section 8.1).

Every command is a process of its own and would read the same logs, wraps and configuration again. Within
`Account.kept_reads` a command takes them from `kept/` of the state directory instead:

- the membership log of an organization, as long as its head is the one `GET /v1/me` named in this command; with
  another head only the entries after the kept ones are read;
- the platform log, which never counts by its age: every command that uses it asks the hub for the entries after the
  kept ones (one request) and verifies the kept and the new ones to the head the hub names;
- the answers of `ANSWERS`, until they are `KEPT_S` old.

Nothing here is trusted more than an answer of the hub: a kept log is verified from its first entry on every use, a wrap
by its signature and against the log of this command. A file names the agent and the hub it was read for; for another
pairing it does not count. With its first write a command forgets everything it took from a kept file
(`Account._end_kept`): the logs, the wraps and what was derived from them are read from the hub again, so a write never
builds on a kept answer.

So membership, rights, revocations and everything the platform log says (a decertified platform device, a withdrawn
platform access, a decertified user) are those of the hub in every command. What a reading command can show late, for
up to `KEPT_S`, and only that:

- a changed configuration of the hub (`GET /v1/config`);
- a wrap of an earlier epoch of an organization or workgroup key made since (catch-up): events of that epoch show as
  locked until then. Wraps that lack the current key of a scope the user reads are read again at once (`Account.keys`).

The credential keys of the user and of an organization are never taken from kept wraps (`Account._asked_wraps`): no log
names their current epoch, so the command that needs one reads the wraps from the hub. A kept wrap never opens more
than the hub's answer would: each one is checked against the log of this command (`Account._ring`).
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
    """The routes of `ANSWERS` answered from a file in this command without asking the hub."""
    asked: set[str] = field(default_factory=set)
    """The routes of `ANSWERS` the hub answered in this command."""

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

    def drop_read(self, path: str) -> None:
        self.used.discard(path)
        with contextlib.suppress(OSError):
            self.home.drop_kept(file_name(path))

    def answered(self, path: str) -> dict[str, Any] | None:
        """The kept answer of a route of `ANSWERS` while it is fresh."""
        found = self.load(path)
        if found is None or not found["fresh"]:
            return None
        self.used.add(path)
        value: dict[str, Any] = found["value"]
        return value

    def kept_log(self, path: str) -> tuple[list[object], dict[str, Any]] | None:
        """The kept log of the route, its entries and its head, whatever its age. One without entries or without a
        position the hub can be asked to go on from (a whole number from 0) does not count."""
        found = self.load(path)
        if found is None:
            return None
        entries, head = found["value"].get("entries"), found["value"].get("head")
        if not isinstance(entries, list) or not entries or not isinstance(head, dict):
            return None
        seq = head.get("seq")
        return (entries, head) if type(seq) is int and seq >= 0 else None
