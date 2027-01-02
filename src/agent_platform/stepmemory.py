"""The writes of the tool's own upkeep around a command, which never hold the command (ADR-5858, 11-agent-access.md
section 8.4).

Within `Account.unattended` every write goes through `StepMemory.send`. The act is not the one the caller asked for, so:

- a `403 confirmation_required` is the write's failure at once; nobody waits for the person (`AgentClient.call` waits
  only for a command whose own act is the step);
- the confirmation of a step of `KEPT`, whose body differs at every attempt, is remembered per method and route path in
  `steps.json` of the pairing's home: its ID, its `expires_at` and the local time it was stored. While it is open, no
  further command of this pairing sends that request again, whatever its body: the step fails with the remembered
  refusal, in the same form as a fresh one. A declined one fails as declined until it expires. Its state is the hub's
  (`AgentClient.confirmation_state`);
- it is forgotten, and the request is sent as if there were none, when it is used, expired or unknown to the hub, and
  by the local clock alone once its `expires_at` passed, once it is `TTL` old, or when it was stored in the local
  future. So no clock, however wrong, suppresses a step for longer than the confirmation may live;
- the exact body is kept with it: the caller sends it once the person confirmed it (`confirmed`, `credkey._attempt`).
  Such a body holds wraps and sealed records, no plain key. One over `BODY_MAX` is not kept: no later command completes
  that step, and its `next` names the command that waits for the decision;
- every other write is always sent. The hub binds a confirmation to the exact body, so it answers the same request with
  the confirmation that is open already, and another body to the same path is another request.

The check and the request of a step of `KEPT` hold a lock of the home (`steps.lock`, `held`), so of several processes
that share a pairing one asks and the others find what it stored. The rotation also decides and builds its body under
the lock: it reads the wraps and the confirmation's state and seals the wraps and records (`credkey._attempt`). The
command never runs under it. A process waits at most `LOCK_WAIT_S` for it; then, and where the home takes no lock, it
goes on without: one confirmation too many is better than a command that hangs or a key change that is never asked for.
For the same reason a `steps.json` that does not read counts as empty.
"""

from __future__ import annotations

import contextlib
import fcntl
import json
import os
import sys
import time
from collections.abc import Iterator, Mapping
from datetime import UTC, datetime, timedelta
from typing import Any

from agent_platform import refusals
from agent_platform.errors import PlatformError, unanswered
from agent_platform.hub import CONFIRMED, DECLINED, OPEN, AgentClient, declined, refused
from agent_platform.state import Home
from agent_runner.crypto.encoding import format_time, parse_time
from agent_runner.crypto.errors import CryptoError
from agent_runner.sync.http import encode_body

ROTATE = "/v1/me/credentials/rotate"
KEPT = frozenset({f"POST {ROTATE}"})
"""The steps whose confirmation is remembered, with the refused body (module docstring)."""
TTL = timedelta(seconds=300)
"""How long a confirmation lives at the hub (`agent_hub.stepconfirm.gate.TTL`)."""
BODY_MAX = 1024 * 1024
LOCK_FILE = "steps.lock"
LOCK_WAIT_S = 10.0
LOCK_POLL_S = 0.05
WHERE = 'in the web client (Settings, "Confirmations", with the passkey) before `expires_at`'
NEXT = (
    "Only this step of the tool's own upkeep waits for your user; the command itself went on without it, so do not "
    "repeat the command for it. "
)
NEXT_KEPT = (
    f"Ask your user to confirm the step {WHERE}; the next command that writes before then, also `agent-platform "
    "status`, completes it. Later, run `agent-platform credentials rotate`, which waits for the decision."
)
NEXT_NOT_KEPT = (
    "Its request is too large to be kept for a later command, so confirming it now completes nothing: run "
    "`agent-platform credentials rotate` when your user is there, which asks for a confirmation of its own and waits "
    "for the decision."
)
NEXT_AGAIN = f"Ask your user to confirm the step {WHERE}; the next command that writes takes the step again."
NEXT_DECLINED = (
    "Your user declined this step of the tool's own upkeep; the command itself went on without it, so do not repeat "
    "the command for it. While the step is owed, a later command asks again after this confirmation expired."
)


def _key(method: str, path: str) -> str:
    return f"{method} {path.partition('?')[0]}"


def _usable(entry: object, now: datetime) -> bool:
    """Whether a stored confirmation may still hold a step back, by the local clock alone (module docstring)."""
    if not isinstance(entry, dict) or not isinstance(entry.get("confirmation_id"), str):
        return False
    try:
        stored, expires = parse_time(entry.get("stored_at")), parse_time(entry.get("expires_at"))
    except CryptoError:
        return False
    return stored <= now < min(expires, stored + TTL)


class StepMemory:
    """The writes of one `Account.unattended` block (module docstring)."""

    def __init__(self, home: Home, agent_id: str, client: AgentClient) -> None:
        self._home, self._agent, self._client = home, agent_id, client
        self._holding = False
        self._gave_up = False
        self._seen: dict[str, str] = {}
        """The states read under the present lock, by confirmation."""

    # --- the lock ---

    @contextlib.contextmanager
    def held(self) -> Iterator[None]:
        """The lock of the home around a check and its request; within it, `send` takes none of its own."""
        if self._holding:
            yield
            return
        descriptor = self._lock()
        self._holding = True
        try:
            yield
        finally:
            self._holding = False
            self._seen.clear()
            if descriptor is not None:
                os.close(descriptor)

    def _lock(self) -> int | None:
        """The descriptor that holds the lock; None without it (module docstring), and after one wait in vain this
        block does not wait again."""
        if self._gave_up:
            return None
        self._home.ensure_dir()
        try:
            descriptor = os.open(self._home.path / LOCK_FILE, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        except OSError:
            return None
        until = time.monotonic() + LOCK_WAIT_S
        while True:
            try:
                fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
                return descriptor
            except BlockingIOError:
                if time.monotonic() < until:
                    time.sleep(LOCK_POLL_S)
                    continue
            except OSError:  # a file system without locks
                pass
            self._gave_up = True
            os.close(descriptor)
            return None

    # --- the file ---

    def _entries(self) -> dict[str, Any]:
        data = self._home.load_steps()
        steps = data.get("steps") if data.get("agent_id") == self._agent else None
        return steps if isinstance(steps, dict) else {}

    def _store(self, key: str, entry: Mapping[str, Any] | None) -> None:
        """Keep `entry` for `key` (None: forget it) and nothing that is over; a write that fails loses a memory only."""
        now = datetime.now(UTC)
        before = self._entries()
        after = {name: found for name, found in before.items() if name != key and _usable(found, now)}
        if entry is not None:
            after[key] = dict(entry)
        if after != before:
            with contextlib.suppress(OSError):
                self._home.save_steps({"agent_id": self._agent, "steps": after})

    def _known(self, key: str) -> dict[str, Any] | None:
        found = self._entries().get(key)
        return found if _usable(found, datetime.now(UTC)) else None

    def _state(self, known: Mapping[str, Any]) -> str:
        ident = str(known["confirmation_id"])
        if ident not in self._seen:
            self._seen[ident] = self._client.confirmation_state(ident, known["expires_at"])
        return self._seen[ident]

    # --- the writes ---

    def confirmed(self, method: str, path: str) -> dict[str, Any] | None:
        """The kept body of this request when the person confirmed it; None otherwise."""
        known = self._known(_key(method, path))
        if known is None or not isinstance(known.get("body"), str) or self._state(known) != CONFIRMED:
            return None
        try:
            body = json.loads(known["body"])
        except ValueError:
            return None
        return body if isinstance(body, dict) else None

    def send(self, method: str, path: str, body: object | None) -> dict[str, Any]:
        """One write of the upkeep: the hub's answer, or its failure at once (module docstring)."""
        key = _key(method, path)
        if key not in KEPT:
            try:
                return self._send(method, path, body)
            except PlatformError as error:
                if error.fields.get("reason") == "confirmation_required":
                    self._asked(key, error, NEXT_AGAIN)
                elif error.fields.get("reason") == "confirmation_declined":
                    error.fields["next"] = NEXT_DECLINED
                raise
        with self.held():
            held_back = self._held_back(key)
            if held_back is not None:  # not sent, and in the ledger like the refusal it repeats
                with refusals.recorded(method, path, body):
                    raise held_back
            try:
                answer = self._send(method, path, body)
            except PlatformError as error:
                reason = error.fields.get("reason")
                if reason == "confirmation_required":
                    kept = self._remember(key, error, body)
                    self._asked(key, error, NEXT_KEPT if kept else NEXT_NOT_KEPT)
                elif reason == "confirmation_declined":  # an older hub names a decline only here: kept until it expires
                    error.fields["next"] = NEXT_DECLINED
                elif not unanswered(error):  # a lost answer: the next command reads what became of the confirmation
                    self._store(key, None)
                raise
            self._store(key, None)
            return answer

    def _held_back(self, key: str) -> PlatformError | None:
        """The failure of a request the person is still asked about or declined; None when it is to be sent."""
        known = self._known(key)
        state = None if known is None else self._state(known)
        if known is not None and state == OPEN:
            named = {name: known[name] for name in ("confirmation_id", "expires_at")}
            error = refused("confirmation_required", 403, None, named)
            return self._asked(key, error, NEXT_KEPT if "body" in known else NEXT_NOT_KEPT)
        return self._declined() if state == DECLINED else None

    def _send(self, method: str, path: str, body: object | None) -> dict[str, Any]:
        before = self._client.wait_confirmation
        self._client.wait_confirmation = False
        try:
            return self._client.call(method, path, body)
        finally:
            self._client.wait_confirmation = before

    def _remember(self, key: str, error: PlatformError, body: object | None) -> bool:
        """Remember the confirmation `error` names; whether a later command may send the body again."""
        sent = encode_body(body)
        fits = len(sent) <= BODY_MAX
        ident, expires = error.fields.get("confirmation_id"), error.fields.get("expires_at")
        if ident is not None and expires is not None:
            entry = {"confirmation_id": ident, "expires_at": expires, "stored_at": format_time(datetime.now(UTC))}
            self._store(key, {**entry, "body": sent.decode("utf-8")} if fits else entry)
        return fits

    @staticmethod
    def _asked(key: str, error: PlatformError, how: str) -> PlatformError:
        """`error` with the next step of an upkeep step (`how` it is completed), which it also names on stderr."""
        error.fields["next"] = NEXT + how
        until = error.fields.get("expires_at", "it expires")
        print(f"agent-platform: {key} waits for your user until {until}. {error.fields['next']}", file=sys.stderr)
        return error

    @staticmethod
    def _declined() -> PlatformError:
        error = declined()
        error.fields["next"] = NEXT_DECLINED
        return error
