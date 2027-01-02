"""Test support of the contexts suites (U-HUB-contexts): sealed checkpoints of a session of the outbox scene, uploads
and commits signed by the device's own key (`tests/platform/hub/outbox/support.py`), and logs (ADR-080 section 3) as
a hub before 2026-12-12 stored them (`Checkpoints.stored`)."""

from __future__ import annotations

import itertools
import os
import time
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import timedelta
from types import SimpleNamespace
from typing import Any, Protocol
from uuid import UUID

import httpx
from psycopg.types.json import Jsonb

from agent_hub.contexts.linkstates import LinkStates, shown_of
from agent_hub.crypto import context, runlog
from agent_hub.crypto.encoding import b64u_decode, b64u_encode, canonical
from agent_hub.crypto.ids import uuid7
from agent_hub.storage import blobs
from tests.platform.hub.events.support import Json
from tests.platform.hub.orgs.support import Actor
from tests.platform.hub.outbox.support import Outbox
from tests.platform.hub.pulls.routes.support import Seed

NOT_CONTRACT = {"contract": False}
NO_AUTO_MERGE = {
    "setting": "inherit",
    "conditions": {"github_approvals": 0, "checks": [], "quiet_minutes": 0},
    "effective": False,
    "state": None,
    "reason": None,
    "refusals": 0,
    "updated_at": None,
}
"""The auto-merge of a link nothing wants or whose pull request or task ended (ADR-695 section 10 point 7); `detail`
is present only with a reason without facts (ADR-1316 P5)."""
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

    def outside(self, sealed: Sealed) -> Sealed:
        """The pieces of an object of `stored` as the hub keeps those it takes since ADR-5846: the bytes in its store,
        their reference in the row."""
        blob = blobs.of(self.outbox.hub.config.blob_store_dir)
        for index, chunk in enumerate(sealed.chunks):
            blob.put(blobs.CONTEXT.name, sealed.object_id, index, chunk)
            self.outbox.desk.execute(
                "UPDATE hub.context_chunk SET place = 'store', ct = NULL, size = %s WHERE object_id = %s"
                " AND chunk_index = %s",
                len(chunk),
                sealed.object_id,
                index,
            )
        return sealed


# --- the stored states of the linked pull requests (contracts/changes/PULLS-LINK-STATES.md) --------------------------

NO_REASONS = dict.fromkeys(("not_core", "not_tied", "not_read_yet", "read_failed"), 0)
INVOLVED = "I" * 378 + "Q"
"""A sealed body of an involvement row of the contract's form."""


class HasOutbox(Protocol):
    """A scene with an outbox: `Checkpoints` and `tests.platform.hub.operations.support.Ops`."""

    @property
    def outbox(self) -> Outbox: ...


def job_context(checkpoints: HasOutbox) -> Any:
    """What the job `contexts.link_states` takes of the hub: its pool, its clock and when a device counts as online."""
    hub = checkpoints.outbox.hub
    return SimpleNamespace(pool=hub.pool, clock=hub.clock, config=hub.app.state.hub.config)


def shown_now(checkpoints: HasOutbox) -> None:
    """Store what a row shows of every link (its watch, `untold`, auto-merge and obligation) as the next pass would, and
    nothing else: for the tests of the rules of these facts, which change them between two reads of a list."""
    hub, wg = checkpoints.outbox.hub, UUID(str(checkpoints.outbox.scene.wg))
    online = hub.app.state.hub.config.device_online_seconds
    with hub.pool.connection() as connection:
        found = connection.execute("SELECT epoch, tag FROM hub.pr_link WHERE wg_id = %s", (wg,)).fetchall()
        shown = shown_of(connection, wg, [(row[0], row[1]) for row in found], hub.clock(), online)
        for (epoch, tag), facts in shown.items():
            connection.execute(
                "UPDATE hub.pr_link_state SET shown = %s WHERE wg_id = %s AND epoch = %s AND tag = %s",
                (Jsonb(facts), wg, epoch, tag),
            )


def link_pass(checkpoints: HasOutbox) -> int:
    """One pass of the job `contexts.link_states`, which the test's hub does not run by itself; the changed rows."""
    return LinkStates()(job_context(checkpoints))


def held_open(checkpoints: HasOutbox, *, one: bool = False) -> None:
    """The hub's own read of the pull request of every link that has none yet (`hub.pr_link_pull`), as old as the link:
    open, or the end the link reports by its outcome or its watch; `one`: every link is one pull request, which a link's
    own `closed` does not end, else each its own."""
    checkpoints.outbox.desk.execute(
        "INSERT INTO hub.pr_link_pull (wg_id, epoch, tag, org_id, repo, number, source, named_at, state, github_at,"
        " read_at) SELECT l.wg_id, l.epoch, l.tag, %s, 'example-org/held',"
        " CASE WHEN %s THEN 4212 ELSE (SELECT count(*) FROM hub.pr_link_pull) + row_number() OVER () END, 'device',"
        " l.created_at, CASE WHEN %s AND l.outcome IS DISTINCT FROM 'merged' THEN 'open' ELSE coalesce(l.outcome,"
        " (SELECT w.state FROM hub.pr_link_watch w WHERE w.wg_id = l.wg_id AND w.epoch = l.epoch AND w.tag = l.tag"
        " AND w.state IN ('merged', 'closed')), 'open') END, l.created_at, l.created_at FROM hub.pr_link l"
        " WHERE NOT EXISTS (SELECT 1 FROM hub.pr_link_pull p WHERE p.wg_id = l.wg_id AND p.epoch = l.epoch"
        " AND p.tag = l.tag)",
        checkpoints.outbox.scene.org,
        one,
        one,
    )


def stored_states(checkpoints: HasOutbox, *, one: bool = False) -> None:
    """Every link's pull request read (`held_open`) and the states and figures stored: what a hub shows at rest."""
    held_open(checkpoints, one=one)
    link_pass(checkpoints)


def tied(
    checkpoints: HasOutbox, link: str, *, opened: float = 3600.0, epoch: int = 1, repo: str = "", **pull: Any
) -> tuple[str, str]:
    """The link tied to a pull request of the hub's reader: a repository with one pull request GitHub opened `opened`
    seconds before, and the device's involvement row that names it in the clear (`hub.core_pull_task` under the row's
    ID). `pull` changes columns of the pull request; the IDs of the repository and of the pull request."""
    desk, scene, now = checkpoints.outbox.desk, checkpoints.outbox.scene, checkpoints.outbox.hub.clock()
    seed = Seed(checkpoints.outbox.hub.pool, str(scene.org), now)
    task = desk.rows("SELECT task_id::text FROM hub.pr_link WHERE wg_id = %s AND tag = %s", scene.wg, link)[0][0]
    listed, row = uuid7(), uuid7()
    current = {"reader": "ok", "reconcile_seconds": 60, "read_at": now, "reconciled_at": now}
    seed.repo(repo or f"example-org/r{listed[-12:]}", id=listed, **current)
    values = {"id": uuid7(), "created_at": now - timedelta(seconds=opened), **pull}
    held = seed.pull(listed, 1, **values)
    desk.execute(
        "INSERT INTO hub.pr_involvement (id, wg_id, epoch, tag, task_id, session_id, role, sealed, at, created_at)"
        " VALUES (%s, %s, %s, %s, %s, %s, 'created', %s, %s, %s)",
        row,
        scene.wg,
        epoch,
        link,
        task,
        uuid7(),
        INVOLVED,
        now,
        now,
    )
    seed.insert(
        "core_pull_task",
        {
            "id": row,
            "org_id": seed.org,
            "repo_id": listed,
            "number": 1,
            "task_id": task,
            "operation_id": row,
            "role": "created",
            "source": "operation",
            "at": now,
        },
    )
    return listed, held


def merge_account(checkpoints: HasOutbox) -> None:
    """A merge account of the organization the workgroup may use, and the workgroup's auto-merge switched on; nothing
    where a test switched it before."""
    desk, scene, account = checkpoints.outbox.desk, checkpoints.outbox.scene, uuid7()
    if desk.rows("SELECT 1 FROM hub.auto_merge_release WHERE wg_id = %s", scene.wg):
        return
    desk.execute(
        "INSERT INTO hub.credential (id, owner_id, kind, version, epoch, header_text, ct, sig, updated_at, created_at,"
        " is_primary, owner_kind) VALUES (%s, %s, 'github', 1, 1, '{}', %s, %s, now(), now(), false, 'org')",
        account,
        scene.org,
        bytes(40),
        bytes(64),
    )
    desk.execute(
        "INSERT INTO hub.github_enablement (identity_id, wg_id, set_by, set_at) VALUES (%s, %s, %s, now())",
        account,
        scene.wg,
        scene.admin.id,
    )
    desk.execute(
        "INSERT INTO hub.auto_merge_release (wg_id, org_id, enabled, identity_id, set_by, set_at)"
        " VALUES (%s, %s, true, %s, %s, now())",
        scene.wg,
        scene.org,
        account,
        scene.admin.id,
    )


def auto_state(checkpoints: HasOutbox, link: str, state: str, reason: str | None = None) -> None:
    """The stored auto-merge state of a link, `merging` with its attempt."""
    attempt = state == "merging"
    checkpoints.outbox.desk.execute(
        "INSERT INTO hub.auto_merge_state (wg_id, epoch, tag, state, reason, head_key, facts_key, attempt, refusals,"
        " updated_at) VALUES (%s, 1, %s, %s, %s, %s, %s, %s, 0, now())",
        checkpoints.outbox.scene.wg,
        link,
        state,
        reason,
        "H" * 42 + "A" if attempt else None,
        "F" * 42 + "Q" if attempt else None,
        uuid7() if attempt else None,
    )


def waits(row: Json) -> bool:
    """Whether the auto-merge of the row waits for something the hub can act on, by what the row shows."""
    held = (None, "not_tied", "not_core", "not_read_yet", "workgroup_off", "no_merge_account")
    return row["auto_merge"]["state"] == "waiting" and row["auto_merge"]["reason"] not in held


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
    within `budget_ms` (at most `rounds`; the last entry is the round that decides). A round slowed by another
    process of the machine is measured again: a slow route misses the budget in every round, a busy machine not in
    all of them. The budget of each round is unchanged."""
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
