"""The stream of a placed work VM's calls between the session's device and the VM's device (ML-18 of
docs/platform/runner-host-inventory.md, "Stream"; ADR-2020 D-2020-13 and D-2020-14; the hub's side:
`agent_hub.runplace.stream`, phase `calls`, and `agent_hub.workplace.stream`).

`agent_runner.workvm.remote` holds the calls themselves - `RemoteShell` on the source, `RemoteServer` on the target,
their sealed and numbered records over an abstract `Link`. This module is that `Link`: the phase `calls` of the
placement on the daemon's `Channel` (`agent_runner.runplace.stream`: the device socket, or the hub's relay process when
both runners know it), the same fragments of at most 40 KiB and the same credit window as a placed run's workspace. No
process, socket, file or account of its own: nothing new on macOS (D-2020-14).

**The call key.** Each placement's records are sealed with one call key (`remote.RecordSeal`), which the source makes
(`remote.new_key`). Each stream the source opens begins with one record `K` that hands the key to the target: the
single-shot HPKE seal of `{"key"}` to the target's certified X25519 device key, `info = P || "work-call-key\\0" ||
canonical(F)`, signed with the source's Ed25519 device key over `P || "work-call-key-sig\\0" || canonical(F +
{"sha256"})`, where `F = {"placement_id", "session_id", "source", "target", "v": 1}` (`call_fields`). The keys of the
peer come from each runner's verified logs, as for a placed run (`agent_runner.runplace.wiring`), never from the hub. A
key record of another placement or device does not open, and a target that serves the placement already takes only the
same key again - a stream with another key ends at once.

**On demand.** The source opens its end (`source_opener`) when its session makes a call and keeps it while calls come
(`RemoteShell` closes it `IDLE_SECONDS` after the last answer); the hub then sends the target the hint `work.call`, and
the target's end joins (`Calls.join`), serves the stream (`RemoteServer.serve`) and leaves with it. A target holds no
end while nobody calls, so its socket keeps its places for calls (`CALL_ENDS_PER_SOCKET` of the hub, apart from those of
placed runs) for the streams in use; a long-lived process (`remote.PROCESSES`) keeps the placement's one stream, and
with it one place at each end, for as long as it runs. An end the hub refuses `busy` (the socket's places are taken) is
opened again after `BUSY_SECONDS`: the source's at most `BUSY_TRIES` times, the target's for as long as the source's end
waits for it (`JOIN_TRIES`); anything else that breaks the stream is the `LinkBroken` of `RemoteShell`, which repeats
its open calls under their IDs on a new stream, each run once by the target.

The daemon's wiring is `placed_source` on the source (`Deps.shell_for`), and `placed_target` (the placements of the
desired state) and `hints` (the hint `work.call`) on the target. The hub places a work VM only while its switch
`work_vm_anywhere` is on (its environments in `src/agent_hub/features.json`); while it is off, none of them calls
anything here.
"""

from __future__ import annotations

import asyncio
import contextlib
import hmac
import time
from collections.abc import AsyncIterator, Callable, Mapping
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey

from agent_runner.crypto import aead, fields, hpke
from agent_runner.crypto.encoding import (
    P,
    b64u_decode,
    b64u_encode,
    body_json,
    canonical,
    parse_json,
    require_bytes,
    require_keys,
)
from agent_runner.crypto.errors import CryptoError, fail
from agent_runner.crypto.keys import ed25519_sign, ed25519_verify_b64u
from agent_runner.runplace import stream
from agent_runner.runplace.seal import digest
from agent_runner.runplace.source import Keys
from agent_runner.workvm import jobs, pieces, remote

PHASE = remote.PHASE
KEY = b"K"
"""The first record of every stream of the phase `calls`: the call key for the target (module docstring)."""
VERSION = 1
LABEL_KEY = b"work-call-key\x00"
LABEL_KEY_SIG = b"work-call-key-sig\x00"
KEY_RECORD_BYTES = 4096
"""The largest sealed key (`enc`, the sealed JSON of one key and the tag stay far below)."""
KEY_SECONDS = 30.0
"""How long the target waits for the key record after the pairing before it leaves the stream."""
BUSY_TRIES = 30
"""How often the source opens an end the hub refuses `busy`, for each attempt of a call (`remote.ATTEMPTS`): a place
comes free when another VM's stream goes idle (`remote.IDLE_SECONDS`), so an attempt waits longer than that. The call's
own time ends the wait earlier (`placed_source.PlacedShell`), also when the answer of its tool call is due."""
BUSY_SECONDS = 2.0
JOIN_TRIES = round(stream.PAIR_SECONDS / BUSY_SECONDS)
"""How often the target opens an end the hub refuses `busy`: about as long as the source's end waits for its pairing."""
FIELD_KEYS = frozenset({"placement_id", "session_id", "source", "target", "v"})


def call_fields(*, placement_id: str, session_id: str, source: str, target: str) -> dict[str, object]:
    """The checked fields `F` of one placement's calls (`header_invalid` for an ID that is no UUID). Source and target
    may be one device: a work VM the hub placed on the session's own device takes the same sealed path (rule E-92)."""
    return {
        "placement_id": fields.uuid(placement_id),
        "session_id": fields.uuid(session_id),
        "source": fields.uuid(source),
        "target": fields.uuid(target),
        "v": VERSION,
    }


def _checked(value: Mapping[str, object]) -> dict[str, object]:
    found = require_keys(dict(value), FIELD_KEYS)
    fields.literal(found["v"], VERSION)
    return call_fields(
        placement_id=str(found["placement_id"]),
        session_id=str(found["session_id"]),
        source=str(found["source"]),
        target=str(found["target"]),
    )


def _info(placement: Mapping[str, object]) -> bytes:
    return P + LABEL_KEY + canonical(_checked(placement))


def _signed_text(placement: Mapping[str, object], sealed: bytes) -> bytes:
    return P + LABEL_KEY_SIG + canonical({**_checked(placement), "sha256": digest(sealed)})


def seal_key(
    target_kem: bytes, placement: Mapping[str, object], key: bytes, *, ephemeral: X25519PrivateKey | None = None
) -> bytes:
    """`enc || ct` of the call key to the target's device key."""
    body = body_json({"key": b64u_encode(require_bytes(key, aead.KEY_BYTES))})
    return hpke.seal(target_kem, _info(placement), body, ephemeral)


def open_key(target_key: X25519PrivateKey, placement: Mapping[str, object], sealed: bytes) -> bytes:
    """The call key at the target (`size_exceeded`, `hpke_short`, `decrypt_failed`, `header_invalid`)."""
    if len(sealed) > KEY_RECORD_BYTES:
        fail("size_exceeded")
    body = require_keys(parse_json(hpke.open_(target_key, _info(placement), sealed)), frozenset({"key"}))
    return require_bytes(b64u_decode(body["key"]), aead.KEY_BYTES)


def sign_key(source_key: Ed25519PrivateKey, placement: Mapping[str, object], sealed: bytes) -> str:
    return b64u_encode(ed25519_sign(source_key, _signed_text(placement, sealed)))


def verify_key(source_public: bytes, placement: Mapping[str, object], sealed: bytes, sig: object) -> None:
    """The target's check that the placement's source sealed this key (`signature_invalid`)."""
    ed25519_verify_b64u(source_public, sig, _signed_text(placement, sealed))


@contextlib.asynccontextmanager
async def _end(
    client: Any,
    placement: str,
    role: str,
    tries: int,
    connect: stream.Connect | None,
    *,
    stale: Callable[[], bool] = lambda: False,
) -> AsyncIterator[stream.Socket]:
    """One paired end of the phase `calls`, opened up to `tries` times while the hub refuses it `busy`, and no more once
    it is `stale`."""
    while True:
        tries -= 1
        manager = stream.opened(client, placement, PHASE, role, connect=connect)
        try:
            link = await manager.__aenter__()
        except stream.StreamBroken as error:
            if str(error) != "busy" or tries < 1:
                raise
            await asyncio.sleep(BUSY_SECONDS)
            if stale():
                raise
            continue
        break
    try:
        yield link
    finally:
        await manager.__aexit__(None, None, None)


# -- the session's device ----------------------------------------------------------------------------------------------


def source_opener(
    client: Any,
    placement: Mapping[str, object],
    key: bytes,
    *,
    target_kem: bytes,
    signing: Ed25519PrivateKey,
    connect: stream.Connect | None = None,
) -> remote.Opener:
    """The `remote.Opener` of `RemoteShell` for one placement (module docstring): each stream it opens is the phase
    `calls` in the role `source` on `client` (the daemon's `Channel`), paired, and begins with the key record."""
    found = _checked(placement)
    name = str(found["placement_id"])
    sealed = seal_key(target_kem, found, key)
    first = stream.sealed_record(KEY, sealed, sign_key(signing, found, sealed))

    @contextlib.asynccontextmanager
    async def opened() -> AsyncIterator[remote.Link]:
        async with _end(client, name, "source", BUSY_TRIES, connect) as link:
            await link.send(first)
            yield link

    return opened


# -- the target device -------------------------------------------------------------------------------------------------


@dataclass
class _Placed:
    fields: dict[str, object]
    org: str
    shell: jobs.Shell
    scratch: Path
    spawn: remote.Spawn | None = None
    hold: remote.Hold = contextlib.nullcontext
    now: Callable[[], datetime] = jobs.utc_now
    moved: Callable[[], None] = lambda: None
    contents: pieces.Task | None = None
    server: remote.RemoteServer | None = None
    task: asyncio.Task[None] | None = None
    again: bool = False
    """A hint came while the previous end still served: the target joins once more when it ended."""


class Calls:
    """The target's ends of the phase `calls` (module docstring, "On demand"): one `RemoteServer` per placement the
    target holds a VM for (`add`, `remove`), served on every stream its source opens (`join`, the hint `work.call`).
    The server and what it ran outlive each stream, so a call repeated on a new stream is answered from what it kept."""

    def __init__(
        self,
        client: Any,
        *,
        kem: X25519PrivateKey,
        peer_keys: Callable[[str, str], Keys | None],
        connect: stream.Connect | None = None,
        clock: Callable[[], float] = time.monotonic,
        log: Callable[[str], None] | None = None,
    ) -> None:
        self.client = client
        self.kem = kem
        self.peer_keys = peer_keys
        self.connect = connect
        self.clock = clock
        self.log = log or (lambda _line: None)
        self.placed: dict[str, _Placed] = {}

    def add(
        self,
        placement: Mapping[str, object],
        *,
        org: str,
        shell: jobs.Shell,
        scratch: Path,
        spawn: remote.Spawn | None = None,
        hold: remote.Hold = contextlib.nullcontext,
        now: Callable[[], datetime] = jobs.utc_now,
        moved: Callable[[], None] = lambda: None,
        contents: pieces.Task | None = None,
    ) -> None:
        """The target holds the VM of `placement` and serves its calls from now on (once; a repetition changes
        nothing). `spawn` starts its long-lived processes (`remote.PROCESSES`: `browser_live.spawn_process` of the same
        shell); without it each of them is refused. `hold` surrounds each while it lives. `now` is the clock `shell`
        measures the age of a call with (`jobs.CAME`). `moved` is called at every piece of a call's input or output.
        `contents` is what this device keeps of the workspace of the placement's task (`pieces.Store.open`); without it
        each push comes whole."""
        found = _checked(placement)
        name = str(found["placement_id"])
        if name not in self.placed:
            self.placed[name] = _Placed(found, org, shell, scratch, spawn, hold, now, moved, contents)

    def server(self, placement: str) -> remote.RemoteServer | None:
        """The placement's server once a stream brought its key (its `served` is the time of the last call)."""
        found = self.placed.get(placement)
        return None if found is None else found.server

    async def remove(self, placement: str) -> None:
        """The placement ended: its end leaves, then the calls and processes that still run in the VM end, and every
        kept output goes (`remote.RemoteServer.close`; the VM is deleted with the placement)."""
        found = self.placed.pop(placement, None)
        if found is None:
            return
        found.again = False
        if found.task is not None:
            found.task.cancel()
            with contextlib.suppress(BaseException):
                await found.task
        if found.server is not None:
            await found.server.close()

    def join(self, placement: str) -> asyncio.Task[None] | None:
        """The hint `work.call`: join the placement's stream as its target, unless the target holds no such VM. While
        an end serves already, the target joins again once it ended (the source opened a new stream meanwhile)."""
        found = self.placed.get(placement)
        if found is None:
            self.log(f"runner.workvm calls_unknown placement={placement}")
            return None
        if found.task is not None and not found.task.done():
            found.again = True
            return found.task
        found.again = False
        found.task = asyncio.ensure_future(self._serve(placement, found))
        found.task.add_done_callback(lambda _task: self._ended(placement, found))
        return found.task

    def _ended(self, placement: str, found: _Placed) -> None:
        if found.again and self.placed.get(placement) is found:
            self.join(placement)

    async def _serve(self, placement: str, found: _Placed) -> None:
        """One end of the target. A hint that comes while the hub still refuses it `busy` stands for a newer stream of
        the source: this end gives up and `_ended` joins for that hint, so no end is left over to wait for nobody. The
        end of the placement cancels it at once (`remove`)."""
        try:
            async with _end(
                self.client, placement, "target", JOIN_TRIES, self.connect, stale=lambda: found.again
            ) as link:
                kind, body = await stream.receive(link, KEY_SECONDS)
                if kind != KEY:
                    raise stream.StreamBroken("record_invalid")
                key = self._key(found, body)
                if found.server is None:
                    seal = remote.RecordSeal(key, placement)
                    found.server = remote.RemoteServer(
                        found.shell,
                        seal,
                        scratch=found.scratch,
                        clock=self.clock,
                        now=found.now,
                        spawn=found.spawn,
                        hold=found.hold,
                        moved=found.moved,
                        contents=found.contents,
                    )
                elif not hmac.compare_digest(found.server.seal.key, key):
                    raise stream.StreamBroken("key_changed")
                await found.server.serve(link)
        except (stream.StreamBroken, CryptoError) as error:  # both name only a code, never content
            self.log(f"runner.workvm calls_ended placement={placement} reason={error}")

    def _key(self, found: _Placed, body: bytes) -> bytes:
        sealed, sig = stream.sealed_body(body)
        keys = self.peer_keys(str(found.fields["source"]), found.org)
        if keys is None:
            raise stream.StreamBroken("source_unknown")
        verify_key(keys.sig, found.fields, sealed, sig)
        return open_key(self.kem, found.fields, sealed)
