"""Test support of the contexts suites (U-HUB-contexts): sealed checkpoints of a session of the outbox scene, uploads
and commits signed by the device's own key (`tests/platform/hub/outbox/support.py`), and logs (ADR-080 section 3) as
a hub before 2026-12-12 stored them (`Checkpoints.stored`)."""

from __future__ import annotations

import itertools
import os
import time
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from typing import Any

import httpx

from agent_hub.crypto import context, runlog
from agent_hub.crypto.encoding import b64u_decode, b64u_encode, canonical
from agent_hub.crypto.ids import uuid7
from tests.platform.hub.events.support import Json
from tests.platform.hub.orgs.support import Actor
from tests.platform.hub.outbox.support import Outbox

NOT_CONTRACT = {"contract": False}
NO_AUTO_MERGE = {
    "setting": "inherit",
    "conditions": {"github_approvals": 0, "checks": [], "quiet_minutes": 0},
    "effective": False,
    "state": None,
    "reason": None,
    "detail": None,
    "refusals": 0,
    "updated_at": None,
}
"""The auto-merge of a link nothing wants or whose pull request or task ended (ADR-695 section 10 point 7); `detail`
only with a reason without facts (ADR-1316 P5)."""
DEFAULT_AUTO_MERGE = {**NO_AUTO_MERGE, "state": "waiting", "reason": "no_merge_account"}
"""The auto-merge of a link nobody set of an open task in a workgroup that names no merge account: every link is a
candidate by default (owner decision of 2026-12-14), and the merge account of ADR-695 D4 holds it."""
WK = bytes(range(32))
Limits = Callable[..., None]
"""The fixture `limits`: run the hub with other quota settings (`HubConfig.context_*`)."""


@dataclass
class Sealed:
    """One checkpoint ready to upload: its object ID, manifest, signature and sealed chunks."""

    object_id: str
    manifest: dict[str, object]
    sig: str
    chunks: list[bytes] = field(default_factory=list)
    kind: str = "context"

    def resigned(self, device: Actor, **changes: object) -> Sealed:
        """The same object with a changed (and newly signed) manifest."""
        manifest = {**self.manifest, **changes}
        sign = context.sign_manifest if self.kind == "context" else runlog.sign_manifest
        return replace(self, manifest=manifest, sig=sign(device.identity.sig, manifest))


class Checkpoints:
    """Uploads of the outbox scene's devices (module docstring)."""

    def __init__(self, outbox: Outbox) -> None:
        self.outbox = outbox
        # object IDs in the order of sealing (UUIDv7 of strictly increasing milliseconds), as one device makes them
        self._ms = itertools.count(time.time_ns() // 1_000_000)

    @property
    def scene(self) -> Any:
        return self.outbox.scene

    def client(self, device: Actor | None = None) -> Any:
        return self.outbox.fleet.client(device or self.outbox.device)

    def seal(self, task: str, session: str, parts: list[bytes] | None = None, device: Actor | None = None) -> Sealed:
        """A checkpoint of the session sealed under `WK` (one chunk per part); a later seal has the greater ID."""
        author = device or self.outbox.device
        object_id = uuid7(next(self._ms))
        salt = os.urandom(32)
        key = context.context_key(WK, salt, object_id)
        found = [
            context.seal_chunk(key, object_id, index, part) for index, part in enumerate(parts or [b"one", b"two"])
        ]
        manifest: dict[str, object] = {
            "v": 1,
            "object": object_id,
            "org": self.scene.org,
            "wg": self.scene.wg,
            "task": task,
            "session": session,
            "author": author.id,
            "epoch": 1,
            "salt": b64u_encode(salt),
            "chunks": len(found),
            "size": sum(len(item) for item in found),
            "digest": context.digest(found),
            "ts": self.outbox.now(),
        }
        return Sealed(object_id, manifest, context.sign_manifest(author.identity.sig, manifest), found)

    def seal_log(
        self,
        task: str,
        session: str,
        output: bytes = b"collected 2 items\n2 passed\n",
        device: Actor | None = None,
        *,
        ref: str = "tr-0123456789ab",
        total: int | None = None,
    ) -> Sealed:
        """A log of the session sealed under `WK` (`runlog.seal_log`); a later seal has the greater ID."""
        author = device or self.outbox.device
        ids = {
            "object": uuid7(next(self._ms)),
            "org": self.scene.org,
            "wg": self.scene.wg,
            "task": task,
            "session": session,
            "author": author.id,
        }
        manifest, sig, found = runlog.seal_log(
            WK,
            ids,
            ref=ref,
            epoch=1,
            ts=self.outbox.now(),
            output=output,
            total=len(output) if total is None else total,
            author=author.identity.sig,
            salt=os.urandom(32),
        )
        return Sealed(ids["object"], manifest, sig, found, kind="log")

    def put(
        self,
        object_id: str,
        index: int | str,
        session: str,
        ct: bytes | str,
        device: Actor | None = None,
        *,
        kind: str | None = None,
        size: int | None = None,
        **options: Any,
    ) -> httpx.Response:
        """`kind` None sends none (a checkpoint); `size` None declares no object size."""
        text = ct if isinstance(ct, str) else b64u_encode(ct)
        body: dict[str, Any] = {"session_id": session, "ct": text}
        if kind is not None:
            body["kind"] = kind
        if size is not None:
            body["size"] = size
        response: httpx.Response = self.client(device).put(
            f"/v1/device/contexts/{object_id}/chunks/{index}", json=body, **options
        )
        return response

    def commit(self, sealed: Sealed, device: Actor | None = None, **options: Any) -> httpx.Response:
        response: httpx.Response = self.client(device).post(
            f"/v1/device/contexts/{sealed.object_id}/commit",
            json={"manifest": sealed.manifest, "sig": sealed.sig},
            **options,
        )
        return response

    def upload(self, sealed: Sealed, session: str, device: Actor | None = None) -> None:
        kind = None if sealed.kind == "context" else sealed.kind
        for index, chunk in enumerate(sealed.chunks):
            response = self.put(sealed.object_id, index, session, chunk, device, kind=kind)
            assert response.status_code == 200, response.text

    def saved(self, task: str, session: str, parts: list[bytes] | None = None, device: Actor | None = None) -> Sealed:
        """A committed checkpoint."""
        sealed = self.seal(task, session, parts, device)
        self.upload(sealed, session, device)
        response = self.commit(sealed, device)
        assert response.status_code == 200, response.text
        return sealed

    def stored(self, sealed: Sealed, *, kind: str | None = None, complete: bool = True) -> Sealed:
        """`sealed` written straight into the store as a hub before 2026-12-12 kept it - a log or a workspace copy
        (`kind`, default the object's own) with its chunks, complete or still uploading. Since the owner's decision of
        that day no route takes such an object (ADR-080 and ADR-631, addenda); what was stored stays (E-66)."""
        desk, manifest = self.outbox.desk, sealed.manifest
        now = desk.hub.clock()
        desk.execute(
            "INSERT INTO hub.context_object (id, org_id, wg_id, task_id, session_id, author_id, state, chunks, size,"
            " epoch, digest, manifest_text, sig, created_at, updated_at, completed_at, kind) VALUES (%s, %s, %s, %s,"
            " %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
            sealed.object_id,
            manifest["org"],
            manifest["wg"],
            manifest["task"],
            manifest["session"],
            manifest["author"],
            "complete" if complete else "uploading",
            len(sealed.chunks),
            sum(map(len, sealed.chunks)),
            manifest["epoch"] if complete else None,
            manifest["digest"] if complete else None,
            canonical(manifest).decode("ascii") if complete else None,
            b64u_decode(sealed.sig) if complete else None,
            now,
            now,
            now if complete else None,
            kind or sealed.kind,
        )
        for index, chunk in enumerate(sealed.chunks):
            desk.execute(
                "INSERT INTO hub.context_chunk (object_id, chunk_index, ct, sha256) VALUES (%s, %s, %s, %s)",
                sealed.object_id,
                index,
                chunk,
                context.chunk_hash(chunk),
            )
        return sealed

    def logged(self, task: str, session: str, output: bytes = b"1 passed\n", device: Actor | None = None) -> Sealed:
        """A complete log stored before 2026-12-12 (`stored`)."""
        return self.stored(self.seal_log(task, session, output, device))


def error(response: httpx.Response) -> tuple[int, Json]:
    return response.status_code, dict(response.json())


def rounds_within(
    read: Callable[[], object],
    budget_ms: float,
    *,
    percentile: int = 95,
    warmup: int = 5,
    runs: int = 40,
    rounds: int = 3,
) -> list[float]:
    """The `percentile` (50: the median) in ms of `runs` calls of `read` after `warmup`, per round, until a round is
    within `budget_ms` (at most `rounds`; the last entry is the round that decides). CI runs the tests marked `timing`
    one at a time on a runner of their own (`-n 0`, job `timing` of `.github/workflows/platform-runner.yml`), and a
    local `make platform-ci` runs them beside other workers; a round slowed by another process of the machine is
    measured again: a slow route misses the budget in every round, a busy machine not in all of them. The budget of
    each round is unchanged."""
    found: list[float] = []
    for _ in range(rounds):
        for _ in range(warmup):
            read()
        timings = []
        for _ in range(runs):
            start = time.perf_counter()
            read()
            timings.append((time.perf_counter() - start) * 1000)
        timings.sort()
        found.append(timings[-(-len(timings) * percentile // 100) - 1])
        if found[-1] <= budget_ms:
            break
    return found
