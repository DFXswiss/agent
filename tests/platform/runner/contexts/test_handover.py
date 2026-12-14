"""U-RUN-handover (ADR-631 section 8): the sealed object a test run or CI check is handed over with, and the CI
handover between the short device and the device with room (`agent_runner.handover`). The hub is the in-memory hub of
the context suites (`kit.HubContexts`); its answers to the CI handover routes stand in through `FlakyHub.answers`.
"""

from __future__ import annotations

import asyncio
import hashlib
import io
import json
import tarfile
from collections.abc import Mapping
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest

from agent_hub.contexts.device_state import EXCLUDE
from agent_runner import sealfile
from agent_runner.crypto import context as context_crypto
from agent_runner.crypto.encoding import b64u_decode
from agent_runner.crypto.errors import CryptoError
from agent_runner.handover import ci, objects
from agent_runner.handover import runs as handed_runs
from agent_runner.handover.ci import CiHandover
from agent_runner.handover.objects import HandoverFailed, Owner
from agent_runner.handover.reconcile import handover_for, step
from agent_runner.operations.extensions import OperationFailed
from agent_runner.sync.http import HubRefusal

from ..prompts.kit import run
from ..reconcile.rig import Rig, scope_key
from ..sessions.kit import ORG, TASK, WG
from .kit import CKit, ckit, transport_error

TARGET = "01930015-0000-7000-8000-000000000015"
SPEC = {"name": "unit", "command": "pytest -q", "cwd": ".", "size": "standard", "timeout_seconds": 600}
MOVE = {"capacity_move": {"api": 1}, "contexts": {"exclude": dict(EXCLUDE)}}
"""A hub that hands runs over (ADR-631 §8) and sends its rule of what leaves into its storage (ADR-072 addendum)."""
TRANSFER_FAILED = {**ci.WAITING, "state": "error", "reason": "transfer_failed"}
KEY = "o/r#7@0123456789abcdef0123456789abcdef01234567/unit"
HAND = "/v1/device/ci-handovers"


class Runs:
    """The test runs as `handover.runs.copy_for` drives them (their own tests: `workvm/test_handed_testrun.py`)."""

    def __init__(self, scratch: Path, *, starts: bool = False, refuse: bool = False, excluded: int = 0) -> None:
        self.workvms = SimpleNamespace(deps=SimpleNamespace(scratch=scratch), can_start=self.can_start)
        self.starts = starts
        self.refuse = refuse
        self.excluded = excluded
        """How many entries the guest reports the rule left out (the manifest's `excluded`)."""
        self.rules: list[Any] = []
        """The hub's rule each export named (`exclude`, ADR-072 addendum 2026-12-12)."""

    async def can_start(self, _size: str) -> bool:
        return self.starts

    async def export(self, _env: Any, _session: Any, exported: Path, *, exclude: Any = None) -> None:
        self.rules.append(exclude)
        if self.refuse:
            raise OperationFailed("upstream_error", retryable=True)
        # an export with an executable and a plain file, sealed in a task's scratch as the guest export writes it: its
        # manifest first, with `excluded` for an export that names the rule
        listed = (("repos/o/r/run.sh", b"#!/bin/sh\n", 0o755), ("repos/o/r/a.py", b"x = 1\n", 0o644))
        manifest: dict[str, Any] = {
            "files": [
                {
                    "path": name,
                    "size": len(data),
                    "sha256": hashlib.sha256(data).hexdigest(),
                    "mode": "100755" if mode & 0o111 else "100644",
                }
                for name, data, mode in listed
            ],
            "skipped": [],
        }
        if exclude is not None:
            manifest["excluded"] = self.excluded
        head = json.dumps(manifest, sort_keys=True, separators=(",", ":")).encode()
        with sealfile.open_write(exported) as sink, tarfile.open(fileobj=sink, mode="w") as out:
            for name, data, mode in ((".agent-export-manifest.json", head, 0o644), *listed):
                info = tarfile.TarInfo(name)
                info.size, info.mode = len(data), mode
                out.addfile(info, io.BytesIO(data))

    async def choose(self, _exported: Path, _params: Any, size: str) -> Any:
        return SimpleNamespace(size=size)

    @staticmethod
    def memory_mib(_size: str) -> int:
        return 8192


def files(path: Path) -> list[tuple[str, int, bytes]]:
    with tarfile.open(path) as found:
        listed = []
        for member in found.getmembers():
            reader = found.extractfile(member)
            assert reader is not None
            listed.append((member.name, member.mode, reader.read()))
        return sorted(listed)


def test_a_test_run_copy_keeps_files_and_modes_and_needs_the_workgroup_key(rig: Rig, tmp_path: Path) -> None:
    async def body(env: Any) -> None:
        ck, owner = await setup(env)
        scratch = tmp_path / "scratch"
        scratch.mkdir()
        session = owner.bearer(ck.contexts.now())
        params = {"kind": "unit", "command": "pytest -q", "size": "standard"}

        async def copy(runs: Runs, desired: Any = MOVE) -> Any:
            return await handed_runs.copy_for(runs, ck.contexts, desired, env=None, session=session, params=params)

        assert await copy(Runs(scratch), desired=None) is None  # the hub sends no capacity_move
        unruled = Runs(scratch)
        assert await copy(unruled, desired={"capacity_move": {"api": 1}}) is None  # and no rule of what leaves
        assert unruled.rules == []  # nothing is exported, the run stays here
        assert any("handover_copy_refused" in line and "decision_missing" in line for line in ck.lines)
        ruled = Runs(scratch, starts=True)
        await copy(ruled)
        assert ruled.rules == [dict(EXCLUDE)]  # the export names the hub's rule
        # the rule left something out: the handed run would get another workspace, so it stays here
        assert await copy(Runs(scratch, excluded=2)) is None
        assert any("handover_copy_refused" in line and "excluded=2" in line for line in ck.lines)
        assert await handed_runs.copy_for(None, ck.contexts, MOVE, env=None, session=session, params=params) is None
        assert await copy(Runs(scratch, starts=True)) is None  # a VM of the run's size would start here now
        assert await copy(Runs(scratch, refuse=True)) is None  # the export failed: the local run fails the same way
        made = await copy(Runs(scratch))
        assert made is not None
        assert made["memory_mib"] == 8192
        exported = tmp_path / "exported.tar"
        assert await handed_runs.fetch_export(ck.contexts, owner, made["object_id"], exported) == params
        expected = tmp_path / "expected.tar"
        await Runs(scratch).export(None, None, expected, exclude=dict(EXCLUDE))
        assert files(exported) == files(expected)  # the same files, contents and execute bits
        # without the workgroup's scope key the copy is unreadable
        manifest = ck.store.committed[made["object_id"]]["manifest"]
        chunk = b64u_decode(ck.store.chunks[(made["object_id"], 0)])
        salt = b64u_decode(manifest["salt"])
        good = context_crypto.context_key(scope_key("wg", WG, 1), salt, made["object_id"])
        assert context_crypto.open_chunk(good, made["object_id"], 0, chunk)
        with pytest.raises(CryptoError):
            context_crypto.open_chunk(
                context_crypto.context_key(bytes(32), salt, made["object_id"]), made["object_id"], 0, chunk
            )
        with pytest.raises(OperationFailed, match="upstream_error"):  # a copy of another task
            await handed_runs.fetch_export(
                ck.contexts, Owner(ORG, WG, TARGET, owner.session_id), made["object_id"], exported
            )
        stranger = Owner(ORG, "01930098-0000-7000-8000-000000000098", TASK, owner.session_id)
        assert await copy(Runs(scratch)) is not None
        assert (
            await handed_runs.copy_for(
                Runs(scratch), ck.contexts, MOVE, env=None, session=stranger.bearer(ck.contexts.now()), params=params
            )
            is None
        )  # no key of that workgroup on this device
        ck.store.refuse["put"] = (503, "unavailable")
        assert await copy(Runs(scratch)) is None  # the upload failed: the run stays here

    run(rig, body)


def test_any_failure_of_the_copy_keeps_the_run_here(rig: Rig, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    async def body(env: Any) -> None:
        ck, owner = await setup(env)
        scratch = tmp_path / "scratch"
        scratch.mkdir()
        session = owner.bearer(ck.contexts.now())
        params = {"kind": "unit", "command": "pytest -q"}

        async def copy(runs: Any) -> Any:
            return await handed_runs.copy_for(runs, ck.contexts, MOVE, env=None, session=session, params=params)

        assert await copy(Runs(tmp_path / "missing")) is None  # the scratch directory
        broken = Runs(scratch)

        async def admission(_size: str) -> bool:
            raise RuntimeError("admission")

        broken.workvms.can_start = admission
        assert await copy(broken) is None  # the admission's look

        def pack(*_args: Any) -> None:
            raise OSError("disk full")

        monkeypatch.setattr(objects, "pack", pack)
        assert await copy(Runs(scratch)) is None  # the pack
        monkeypatch.undo()

        async def key(*_args: Any) -> Any:
            raise RuntimeError("store")

        monkeypatch.setattr(objects, "current_key", key)
        assert await copy(Runs(scratch)) is None  # the workgroup key
        assert sum("handover_copy_failed" in line for line in ck.lines) == 4

    run(rig, body)


def test_a_copy_that_names_no_run_is_refused(rig: Rig, tmp_path: Path) -> None:
    async def body(env: Any) -> None:
        ck, owner = await setup(env)
        payload = tmp_path / "payload.tar"
        objects.pack(payload, {"params": "none"}, handed_runs.WORKSPACE_TAR, head(tmp_path / "in.tar"))
        object_id = await objects.upload(ck.contexts, owner, payload)
        assert object_id is not None
        with pytest.raises(OperationFailed, match="upstream_error"):
            await handed_runs.fetch_export(ck.contexts, owner, object_id, tmp_path / "out.tar")

    run(rig, body)


def state(handover: CiHandover, handed: str) -> str:
    found = handover.answer(handed)
    assert found is not None
    return str(found["state"])


def reconcile_run(context: Any, desired: Any) -> Any:
    """What the reconcile step reads of a run (`agent_runner.reconcile.engine.Run`)."""
    return SimpleNamespace(context=context, desired=desired)


async def setup(env: Any) -> tuple[CKit, Owner]:
    ck = await ckit(env)
    sid = await ck.pk.add_session(state="working")
    return ck, Owner(ORG, WG, TASK, sid)


def head(path: Path, data: bytes = b"head archive") -> Path:
    path.write_bytes(data)
    return path


def test_pack_and_unpack_keep_the_spec_and_the_file(tmp_path: Path) -> None:
    payload = tmp_path / "payload.tar"
    objects.pack(payload, SPEC, "head.tar.gz", head(tmp_path / "in.tar.gz"))
    assert objects.unpack(payload, "head.tar.gz", tmp_path / "out") == SPEC
    assert (tmp_path / "out").read_bytes() == b"head archive"
    with pytest.raises(HandoverFailed, match="payload_invalid"):
        objects.unpack(payload, "workspace.tar", tmp_path / "out")  # the file is missing
    (tmp_path / "broken.tar").write_bytes(b"not a tar")
    with pytest.raises(HandoverFailed, match="payload_invalid"):
        objects.unpack(tmp_path / "broken.tar", "head.tar.gz", tmp_path / "out")
    for spec in (b"[1]", b"x" * (objects.SPEC_MAX + 1)):
        odd = tmp_path / "odd.tar"
        with tarfile.open(odd, "w") as out:
            for name, data in ((objects.SPEC, spec), ("head.tar.gz", b"h")):
                info = tarfile.TarInfo(name)
                info.size = len(data)
                out.addfile(info, io.BytesIO(data))
        with pytest.raises(HandoverFailed, match="payload_invalid"):
            objects.unpack(odd, "head.tar.gz", tmp_path / "out")


def test_an_object_is_sealed_uploaded_and_read_back_only_with_the_workgroup_key(rig: Rig, tmp_path: Path) -> None:
    async def body(env: Any) -> None:
        ck, owner = await setup(env)
        payload = tmp_path / "payload.tar"
        objects.pack(payload, SPEC, "head.tar.gz", head(tmp_path / "in.tar.gz", b"x" * 300_000))
        object_id = await objects.upload(ck.contexts, owner, payload)
        assert object_id is not None
        assert ck.contexts.cache.read_chunk(TASK, object_id, 0) is None  # the cache copy went
        manifest = ck.store.committed[object_id]["manifest"]
        assert (manifest["task"], manifest["session"], manifest["author"]) == (
            TASK,
            owner.session_id,
            ck.contexts.device_id,
        )
        assert all(b"xxxx" not in chunk.encode() for (_found, _index), chunk in ck.store.chunks.items())
        back = tmp_path / "back.tar"
        await objects.fetch(ck.contexts, owner, object_id, back)
        assert objects.unpack(back, "head.tar.gz", tmp_path / "out") == SPEC
        assert (tmp_path / "out").read_bytes() == b"x" * 300_000
        foreign = Owner(ORG, WG, "01930099-0000-7000-8000-000000000099", owner.session_id)
        with pytest.raises(HandoverFailed, match="context_invalid"):  # the IDs of another task
            await objects.fetch(ck.contexts, foreign, object_id, back)

    run(rig, body)


def test_upload_without_a_key_or_with_a_refusing_hub(rig: Rig, tmp_path: Path) -> None:
    async def body(env: Any) -> None:
        ck, owner = await setup(env)
        payload = tmp_path / "payload.tar"
        objects.pack(payload, SPEC, "head.tar.gz", head(tmp_path / "in.tar.gz"))
        stranger = Owner(ORG, "01930098-0000-7000-8000-000000000098", TASK, owner.session_id)
        assert await objects.upload(ck.contexts, stranger, payload) is None  # no key of that workgroup
        ck.store.refuse["commit"] = (403, "forbidden")
        with pytest.raises(HandoverFailed, match="upload_failed"):
            await objects.upload(ck.contexts, owner, payload)

    run(rig, body)


class Area:
    """The CI area as the handover drives it (its own tests: `tests/platform/runner/ci/test_handover.py`)."""

    def __init__(self, refuse: bool = False) -> None:
        self.taken: dict[str, tuple[Owner, Mapping[str, Any], bytes]] = {}
        self.cancelled: list[tuple[str, str]] = []
        self.refuse = refuse
        self.reports: dict[str, Any] = {}
        self.handover: Any = None
        self.answers: dict[str, Mapping[str, Any]] = {}

    def handed(self, handover: str) -> bool:
        return handover in self.taken

    def taken_answer(self, handover: str) -> Mapping[str, Any]:
        return self.answers.get(handover, {"state": "queued"})

    def cancel_handed(self, handover: str, reason: str) -> None:
        self.cancelled.append((handover, reason))

    async def take(self, handover: str, owner: Owner, spec: Mapping[str, Any], archive: Path, report: Any) -> bool:
        if self.refuse:
            return False
        self.taken[handover] = (owner, spec, archive.read_bytes())
        self.reports[handover] = report
        return True


def test_the_target_reports_again_what_the_hub_missed_and_the_source_forgets_old_handovers(rig: Rig) -> None:
    async def body(env: Any) -> None:
        ck, owner = await setup(env)
        handover = CiHandover(ck.contexts, lambda: MOVE)
        area = Area()
        known = "01930070-0000-7000-8000-000000000070"
        area.taken[known] = (owner, SPEC, b"")
        item = {"handover_id": known, "state": "booked"}
        reports = f"/v1/device/ci-handovers/{known}/report"
        ck.hub.answers[reports] = [{}, {}, {}]
        await handover.reconcile({"ci_handovers": [item]}, area)  # queued here, booked there: nothing to report
        area.answers[known] = {**ci.WAITING, "state": "running"}
        await handover.reconcile({"ci_handovers": [item]}, area)  # the hub missed `running`
        await handover.reconcile({"ci_handovers": [{**item, "state": "running"}]}, area)  # it knows: nothing
        area.answers[known] = {**ci.WAITING, "state": "passed", "exit_code": 0}
        await handover.reconcile({"ci_handovers": [{**item, "state": "running"}]}, area)  # the hub missed `ended`
        assert ck.hub.targets.count(("POST", reports)) == 2
        cancelled = "01930071-0000-7000-8000-000000000071"
        early = f"/v1/device/ci-handovers/{cancelled}/report"
        ck.hub.answers[early] = [{}]
        booked = {"handover_id": cancelled, "state": "booked", "cancel": "superseded", "object_id": "x"}
        await handover.reconcile({"ci_handovers": [booked]}, area)  # cancelled before it was taken: never fetched
        assert ("POST", early) in ck.hub.targets
        assert cancelled not in area.taken
        # the source: a handover the hub no longer lists is forgotten; one it never listed running was never run
        old, new = "01930072-0000-7000-8000-000000000072", "01930073-0000-7000-8000-000000000073"
        handover.outgoing[old] = {"handover_id": old, "state": "ended", "result": None}
        handover.outgoing[new] = {"handover_id": new, "state": "booked", "result": None}
        handover.fresh.add(new)
        gone = {"handover_id": new, "target_id": TARGET, "state": "gone", "result": None}
        await handover.reconcile({"ci_handovers_out": [gone]}, area)
        assert old not in handover.outgoing
        assert handover.never_ran(new)
        assert not handover.never_ran(old)
        assert (handover.started(new), handover.started(old)) == (None, None)  # not started there; not listed
        started = {**gone, "started_at": "2026-11-21T12:00:00.000Z"}
        await handover.reconcile({"ci_handovers_out": [started]}, area)
        assert not handover.never_ran(new)  # the hub recorded its start there: lost, never taken back (D-14)
        assert handover.started(new) == "2026-11-21T12:00:00.000Z"  # the start the source's `ci.check` names
        assert not handover.room()  # no hint listed

    run(rig, body)


def test_ci_handover_from_the_short_device_to_the_one_with_room(rig: Rig, tmp_path: Path) -> None:
    async def body(env: Any) -> None:
        ck, owner = await setup(env)
        desired: dict[str, Any] = {}
        handover = CiHandover(ck.contexts, lambda: desired)
        archive = head(tmp_path / "in.tar.gz")
        assert await handover.hand(owner, SPEC, archive, 8192, key=KEY) is None  # the hub sends no capacity_move
        assert not handover.available()
        desired.update(MOVE)
        assert handover.available()
        desired["handover_room"] = True
        assert handover.room()
        ck.hub.answers["/v1/device/ci-handovers/room"] = [{"room": True}, {"room": True}]
        ck.hub.answers["/v1/device/ci-handovers"] = [{"target": None, "replayed": False}]
        assert await handover.hand(owner, SPEC, archive, 8192, key=KEY) is None  # no device with room: it stays here
        ck.hub.answers["/v1/device/ci-handovers"] = [{"target": TARGET, "replayed": False}]
        handed = await handover.hand(owner, SPEC, archive, 8192, key=KEY)
        assert handed is not None
        assert state(handover, handed) == "queued"
        object_id = list(ck.store.committed)[-1]
        # the device with room takes it from its listing, runs it and reports
        area = Area()
        item = {
            "handover_id": handed,
            "session_id": owner.session_id,
            "task_id": TASK,
            "wg_id": WG,
            "org_id": ORG,
            "object_id": object_id,
            "state": "booked",
        }
        reports = f"/v1/device/ci-handovers/{handed}/report"
        ck.hub.answers[reports] = [{}, {}]
        await handover.reconcile({"ci_handovers": [item]}, area)
        assert area.taken[handed][1] == SPEC
        assert area.taken[handed][2] == b"head archive"
        await area.reports[handed]("running", {})
        result = {**ci.WAITING, "state": "passed", "exit_code": 0}
        await area.reports[handed]("ended", result)
        assert ("POST", reports) in ck.hub.targets
        await handover.reconcile({"ci_handovers": [{**item, "state": "running", "cancel": "superseded"}]}, area)
        assert area.cancelled == [(handed, "superseded")]
        # the short device answers from its listing
        out = {"handover_id": handed, "target_id": TARGET, "state": "running", "result": None}
        await handover.reconcile({"ci_handovers_out": [out, "odd", {"handover_id": 5}]}, area)
        assert state(handover, handed) == "running"
        await handover.reconcile({"ci_handovers_out": [{**out, "state": "ended", "result": result}]}, area)
        assert handover.answer(handed) == result
        await handover.reconcile({"ci_handovers_out": [{**out, "state": "gone"}]}, area)
        assert handover.answer(handed) is None
        assert handover.answer("unknown") is None
        cancel = f"/v1/device/ci-handovers/{handed}/cancel"
        ck.hub.answers[cancel] = [{}]
        await handover.cancel(handed, "closed")
        assert ("POST", cancel) in ck.hub.targets

    run(rig, body)


class LostAnswers:
    """A `CiHandover` whose `POST /v1/device/ci-handovers` answers come from `outcomes` (an exception is raised: the
    hub may have booked it all the same); `sent` records each body. A forwarded cancel is taken unless the next of
    `ck.hub.errors` says otherwise."""

    def __init__(self, ck: CKit, owner: Owner, archive: Path) -> None:
        self.ck, self.owner, self.archive = ck, owner, archive
        self.desired: dict[str, Any] = dict(MOVE)
        self.handover = CiHandover(ck.contexts, lambda: self.desired)
        self.sent: list[Any] = []
        self.outcomes: list[BaseException | dict[str, object]] = []
        self.original = ck.hub.request
        ck.hub.request = self.request  # type: ignore[method-assign]
        ck.hub.answers["/v1/device/ci-handovers/room"] = [{"room": True}] * 4

    async def request(self, method: str, target: str, body: object | None = None) -> dict[str, object]:
        if target != HAND:
            if target.endswith("/cancel"):
                self.ck.hub.answers.setdefault(target, [{}])
            return await self.original(method, target, body)
        self.sent.append(body)
        found = self.outcomes.pop(0)
        if isinstance(found, BaseException):
            raise found
        return found

    async def hand(self) -> str | None:
        return await self.handover.hand(self.owner, SPEC, self.archive, 8192, key=KEY)


def test_a_handover_whose_answer_was_lost_is_sent_again_as_it_was(rig: Rig, tmp_path: Path) -> None:
    """L-1: the hub may have booked a handover whose answer was lost (a timeout, a transport error, a `5xx`): the next
    `hand` of the check's key sends the same body again - no room request, no upload - and the hub answers it as the
    first one. A `4xx` refusal of a first send booked nothing: nothing is kept or cancelled."""

    async def body(env: Any) -> None:
        ck, owner = await setup(env)
        lossy = LostAnswers(ck, owner, head(tmp_path / "in.tar.gz"))
        handover, sent = lossy.handover, lossy.sent
        room = ("POST", "/v1/device/ci-handovers/room")
        uploaded = len(ck.store.committed)
        lossy.outcomes.extend([transport_error(), HubRefusal(503, "unavailable"), {"target": TARGET, "replayed": True}])
        assert await lossy.hand() is None  # booked, the answer timed out
        assert handover.unanswered(KEY)
        assert await lossy.hand() is None  # a 5xx: maybe booked as well
        assert handover.unanswered(KEY)
        handed = await lossy.hand()
        assert sent[0] == sent[1] == sent[2]  # the same handover ID and object ID each time
        assert handed is not None
        assert handed == sent[0]["handover_id"]
        assert (len(ck.store.committed), ck.hub.targets.count(room)) == (uploaded + 1, 1)
        assert not handover.unanswered(KEY)
        assert state(handover, handed) == "queued"
        assert any(line.endswith(f"handed handover_id={handed} target_id={TARGET} replayed=yes") for line in ck.lines)
        lossy.outcomes.append(HubRefusal(400, "request_invalid"))
        assert await lossy.hand() is None  # a refused first send booked nothing: nothing kept, nothing cancelled
        assert not handover.unanswered(KEY)
        assert handover.cancels == {}
        assert not any("/cancel" in target for _method, target in ck.hub.targets)

    run(rig, body)


def test_a_lost_handover_the_source_gives_up_is_cancelled(rig: Rig, tmp_path: Path) -> None:
    """L-1: the source gives a kept handover up only when the hub refuses its repeat with a `4xx` - the first send may
    have left a booking, so that handover is recorded as handed away and cancelled - or answers it without a target
    (nothing booked, nothing cancelled). A kept handover is sent again also while the hub sends no `capacity_move`. A
    `404` to the cancel says the hub never booked it: a record the hub never listed goes, one it listed stays."""

    async def body(env: Any) -> None:
        ck, owner = await setup(env)
        lossy = LostAnswers(ck, owner, head(tmp_path / "in.tar.gz"))
        handover, sent, hand = lossy.handover, lossy.sent, lossy.hand
        lossy.outcomes.extend([transport_error(), HubRefusal(409, "conflict")])
        assert await hand() is None
        assert await hand() is None  # the repeat refused: the first send may have booked it
        lost = str(sent[-1]["handover_id"])
        assert sent[-1] == sent[-2]
        cancel = ("POST", f"/v1/device/ci-handovers/{lost}/cancel")
        assert ck.hub.targets.count(cancel) == 1
        assert (lost in handover.fresh, handover.outgoing[lost]["state"], handover.cancels) == (True, "booked", {})
        assert not handover.unanswered(KEY)
        lossy.outcomes.extend([transport_error(), HubRefusal(400, "request_invalid")])
        assert await hand() is None
        refused = str(sent[-1]["handover_id"])
        ck.hub.errors.append(HubRefusal(404, "not_found"))
        assert await hand() is None  # refused again, and the cancel says the hub never booked it: the record goes
        assert ("POST", f"/v1/device/ci-handovers/{refused}/cancel") in ck.hub.targets
        assert (refused in handover.fresh, refused in handover.outgoing, handover.cancels) == (False, False, {})
        lossy.outcomes.extend([transport_error(), {"target": None, "replayed": True}])
        assert await hand() is None
        kept = str(sent[-1]["handover_id"])
        lossy.desired.clear()  # the hub sends no capacity_move now: the kept handover is sent all the same
        before = (len(sent), len(ck.hub.targets))
        assert await hand() is None  # answered without a target: nothing booked, nothing to cancel
        assert sent[-1]["handover_id"] == kept
        assert not handover.unanswered(KEY)
        assert (kept in handover.outgoing, len(sent), len(ck.hub.targets)) == (False, before[0] + 1, before[1])
        assert await hand() is None  # nothing kept, no capacity_move: nothing sent
        assert (len(sent), len(ck.hub.targets)) == (before[0] + 1, before[1])
        handover.fresh.discard(lost)  # listed by the hub once: a 404 to its cancel keeps the record
        ck.hub.errors.append(HubRefusal(404, "not_found"))
        await handover.cancel(lost, "closed")
        assert (lost in handover.outgoing, handover.cancels) == (True, {})
        assert sum("given_up handover_id=" in line for line in ck.lines) == 2

    run(rig, body)


def test_a_kept_handover_the_hub_lists_is_joined_in_any_state_and_an_unlisted_one_expires(
    rig: Rig, tmp_path: Path
) -> None:
    """L-1: a kept handover holds its check's size (`waiting`: the area's capacity probe answers fits for it). Once the
    hub lists it in `ci_handovers_out` it was booked: the next `hand` of its key joins it without a request, in any
    state - one listed ended answers the target's result. A listed one the hub no longer lists goes (the hub lists a
    check only until an hour after its end); a listing without an unlisted one changes nothing."""

    async def body(env: Any) -> None:
        ck, owner = await setup(env)
        archive = head(tmp_path / "in.tar.gz")
        lossy = LostAnswers(ck, owner, archive)
        handover, sent = lossy.handover, lossy.sent
        now = [1000.0]
        handover.clock = lambda: now[0]
        other = "o/r#7@0123456789abcdef0123456789abcdef01234567/lint"
        lossy.outcomes.extend([transport_error()] * 3)
        assert await lossy.hand() is None
        assert await handover.hand(owner, {**SPEC, "size": "large"}, archive, 16384, key=other) is None
        assert handover.waiting("standard")
        assert handover.waiting("large")
        assert not handover.waiting("small")
        kept, delisted = str(sent[0]["handover_id"]), str(sent[1]["handover_id"])
        listed = {"handover_id": kept, "target_id": TARGET, "state": "running", "result": None}
        await handover.reconcile({**MOVE, "ci_handovers_out": []}, Area())  # not listed: kept as it was
        assert handover.unanswered(KEY)
        assert not handover.pending[KEY].listed
        gone = {**listed, "handover_id": delisted, "state": "gone"}
        await handover.reconcile({**MOVE, "ci_handovers_out": [listed, gone]}, Area())
        assert handover.pending[KEY].listed
        assert handover.pending[other].listed  # listed gone: still joined by its key (`never_ran` or `not_found`)
        assert await lossy.hand() == kept  # joined: nothing sent, the hub's listing answers
        assert len(sent) == 2
        assert state(handover, kept) == "running"
        assert not handover.waiting("standard")
        await handover.reconcile({**MOVE, "ci_handovers_out": [listed]}, Area())  # the hub no longer lists the gone one
        assert not handover.unanswered(other)
        assert not handover.waiting("large")
        assert await lossy.hand() is None  # a new handover of the key: lost again, kept
        again = str(sent[-1]["handover_id"])
        result = {**ci.WAITING, "state": "passed", "exit_code": 0}
        ended = {**listed, "handover_id": again, "state": "ended", "result": result}
        await handover.reconcile({**MOVE, "ci_handovers_out": [ended]}, Area())
        assert handover.unanswered(KEY)  # listed ended: kept until the key's check takes it
        assert await lossy.hand() == again
        assert handover.answer(again) == result  # the target's result, no second run
        assert len(sent) == 3
        assert any(line.endswith(f"joined handover_id={kept}") for line in ck.lines)
        assert any(line.endswith(f"kept_dropped handover_id={delisted} reason=delisted") for line in ck.lines)

    run(rig, body)


def test_a_kept_handover_the_hub_never_lists_goes_with_a_device_state_an_hour_after_its_last_loss(
    rig: Rig, tmp_path: Path
) -> None:
    """A kept handover the hub has not listed in a device state received `KEPT_S` (the hub's hour) after its last lost
    send was never booked: it goes, its size no longer fits and its key is decided anew. The clock alone drops
    nothing, and a state before that hour drops nothing either."""

    async def body(env: Any) -> None:
        ck, owner = await setup(env)
        lossy = LostAnswers(ck, owner, head(tmp_path / "in.tar.gz"))
        handover = lossy.handover
        now = [1000.0]
        handover.clock = lambda: now[0]
        lossy.outcomes.append(transport_error())
        assert await lossy.hand() is None
        unlisted = lossy.sent[-1]["handover_id"]
        now[0] += ci.KEPT_S - 1
        await handover.reconcile({**MOVE, "ci_handovers_out": []}, Area())
        assert handover.waiting("standard")
        now[0] += 1  # the hub's hour passed, but no device state since: still kept
        assert handover.waiting("standard")
        assert handover.unanswered(KEY)
        await handover.reconcile({**MOVE, "ci_handovers_out": []}, Area())  # a state an hour after: never booked
        assert not handover.waiting("standard")
        assert not handover.unanswered(KEY)
        assert any(line.endswith(f"kept_dropped handover_id={unlisted} reason=unlisted") for line in ck.lines)

    run(rig, body)


def test_a_repeat_lost_just_before_the_hour_keeps_the_handover_until_a_later_device_state(
    rig: Rig, tmp_path: Path
) -> None:
    """L-1: the first send times out at t=0; at t=`KEPT_S`-5 the repeat books at the hub, but its answer is lost too.
    The lost repeat restarts the entry's clock, so the device state 5 s later (and any before `KEPT_S` after the
    repeat) drops nothing; the next state lists the booking and the key's `check` joins it - one booking, one run."""

    async def body(env: Any) -> None:
        ck, owner = await setup(env)
        lossy = LostAnswers(ck, owner, head(tmp_path / "in.tar.gz"))
        handover, sent = lossy.handover, lossy.sent
        now = [0.0]
        handover.clock = lambda: now[0]
        lossy.outcomes.extend([transport_error(), transport_error()])
        assert await lossy.hand() is None  # t=0: lost before the hub booked it
        now[0] = ci.KEPT_S - 5
        assert await lossy.hand() is None  # the repeat books at the hub, its answer is lost
        assert handover.pending[KEY].at == ci.KEPT_S - 5
        now[0] = ci.KEPT_S
        await handover.reconcile({**MOVE, "ci_handovers_out": []}, Area())  # an hour after the first send only
        now[0] = 2 * ci.KEPT_S - 6
        await handover.reconcile({**MOVE, "ci_handovers_out": []}, Area())  # still before the repeat's hour
        assert handover.unanswered(KEY)
        assert handover.waiting("standard")
        booked = str(sent[-1]["handover_id"])
        listed = {"handover_id": booked, "target_id": TARGET, "state": "booked", "result": None}
        await handover.reconcile({**MOVE, "ci_handovers_out": [listed]}, Area())
        assert await lossy.hand() == booked  # joined: no third send
        assert len(sent) == 2
        assert not any("reason=unlisted" in line for line in ck.lines)

    run(rig, body)


def test_a_listed_kept_handover_whose_key_is_not_asked_again_is_cancelled(rig: Rig, tmp_path: Path) -> None:
    """N-1: the area never stored a check it refused `handover_deferred`, so no controller `cancel` reaches its kept
    handover. Listed open, and its key not asked for `UNASKED_S` since the hub first listed it (the controller dropped
    the key), it is cancelled `superseded` and the next `check` of the key is decided anew. One listed ended is not
    cancelled: it stays joinable until the hub no longer lists it."""

    async def body(env: Any) -> None:
        ck, owner = await setup(env)
        archive = head(tmp_path / "in.tar.gz")
        lossy = LostAnswers(ck, owner, archive)
        handover, sent = lossy.handover, lossy.sent
        now = [100.0]
        handover.clock = lambda: now[0]
        other = "o/r#7@0123456789abcdef0123456789abcdef01234567/lint"
        lossy.outcomes.extend([transport_error()] * 2)
        assert await lossy.hand() is None
        assert await handover.hand(owner, SPEC, archive, 8192, key=other) is None
        running, ended = str(sent[0]["handover_id"]), str(sent[1]["handover_id"])
        result = {**ci.WAITING, "state": "passed", "exit_code": 0}
        out = [
            {"handover_id": running, "target_id": TARGET, "state": "running", "result": None},
            {"handover_id": ended, "target_id": TARGET, "state": "ended", "result": result},
        ]
        await handover.reconcile({**MOVE, "ci_handovers_out": out}, Area())  # first listed at t=100
        now[0] += ci.UNASKED_S - 1
        await handover.reconcile({**MOVE, "ci_handovers_out": out}, Area())
        cancel = ("POST", f"/v1/device/ci-handovers/{running}/cancel")
        assert (handover.unanswered(KEY), cancel in ck.hub.targets) == (True, False)
        now[0] += 1
        await handover.reconcile({**MOVE, "ci_handovers_out": out}, Area())
        assert ck.hub.targets.count(cancel) == 1
        assert handover.cancels == {}
        assert not handover.unanswered(KEY)
        assert handover.unanswered(other)  # listed ended: joinable, never cancelled
        assert not any(f"/{ended}/cancel" in target for _method, target in ck.hub.targets)
        assert any(line.endswith(f"kept_cancelled handover_id={running} reason=unasked") for line in ck.lines)
        lossy.outcomes.append({"target": TARGET, "replayed": False})
        fresh = await lossy.hand()  # decided anew: a new handover
        assert fresh not in (None, running)
        assert await handover.hand(owner, SPEC, archive, 8192, key=other) == ended  # joined the ended one

    run(rig, body)


def test_a_failed_cancel_is_sent_again_until_the_hub_took_it(rig: Rig) -> None:
    """A forwarded cancel that did not reach the hub stays pending and goes again with every reconcile while the hub
    lists the check open (or has not listed it yet); one the hub lists ended, gone or not at all is dropped unsent."""

    async def body(env: Any) -> None:
        ck, _owner = await setup(env)
        handover = CiHandover(ck.contexts, lambda: MOVE)
        handed = "01930074-0000-7000-8000-000000000074"
        cancel = f"/v1/device/ci-handovers/{handed}/cancel"
        handover.outgoing[handed] = {"handover_id": handed, "target_id": TARGET, "state": "booked", "result": None}
        handover.fresh.add(handed)
        ck.hub.errors.append(transport_error())
        await handover.cancel(handed, "superseded")
        assert handover.cancels == {handed: "superseded"}
        ck.hub.errors.append(transport_error())
        await handover.reconcile({}, Area())  # not listed yet (fresh): sent again, failed again
        assert handover.cancels == {handed: "superseded"}
        out = {"handover_id": handed, "target_id": TARGET, "state": "running", "result": None}
        ck.hub.answers[cancel] = [{}]
        await handover.reconcile({"ci_handovers_out": [out]}, Area())  # listed running: sent, taken
        assert handover.cancels == {}
        assert ck.hub.targets.count(("POST", cancel)) == 3
        await handover.reconcile({"ci_handovers_out": [out]}, Area())  # nothing pending: nothing sent
        handover.cancels[handed] = "closed"
        await handover.reconcile({"ci_handovers_out": [{**out, "state": "ended"}]}, Area())  # ended: dropped
        handover.cancels[handed] = "closed"
        await handover.reconcile({"ci_handovers_out": []}, Area())  # no longer listed: dropped
        assert handover.cancels == {}
        assert ck.hub.targets.count(("POST", cancel)) == 3

    run(rig, body)


def test_a_check_the_hub_would_not_take_uploads_nothing(rig: Rig, tmp_path: Path) -> None:
    async def body(env: Any) -> None:
        ck, owner = await setup(env)
        handover = CiHandover(ck.contexts, lambda: MOVE)
        archive = head(tmp_path / "in.tar.gz")
        uploaded = len(ck.store.committed)
        asked: list[object] = []
        original = ck.hub.request

        async def recording(method: str, target: str, body: object | None = None) -> dict[str, object]:
            asked.append((method, target, body))
            return await original(method, target, body)

        ck.hub.request = recording  # type: ignore[method-assign]
        ck.hub.answers["/v1/device/ci-handovers/room"] = [{"room": False}, {"odd": True}]
        assert await handover.hand(owner, SPEC, archive, 8192, key=KEY) is None  # the hub would take none
        assert await handover.hand(owner, SPEC, archive, 4096, key=KEY) is None  # an answer without `room` is no room
        assert len(ck.store.committed) == uploaded  # nothing packed or uploaded
        room = "/v1/device/ci-handovers/room"
        assert asked == [
            ("POST", room, {"session_id": owner.session_id, "memory_mib": 8192}),
            ("POST", room, {"session_id": owner.session_id, "memory_mib": 4096}),
        ]

    run(rig, body)


def test_a_403_of_the_room_request_is_forbidden_and_uploads_nothing(rig: Rig, tmp_path: Path) -> None:
    """Spec 16 section 18.6: the hub hands only checks of the calling device's own sessions; its `403` raises
    `Forbidden` (the area keeps the check without a back-off), another refusal is no room."""

    async def body(env: Any) -> None:
        ck, owner = await setup(env)
        handover = CiHandover(ck.contexts, lambda: MOVE)
        archive = head(tmp_path / "in.tar.gz")
        uploaded = len(ck.store.committed)
        ck.hub.errors.append(HubRefusal(403, "forbidden"))
        with pytest.raises(ci.Forbidden):
            await handover.hand(owner, SPEC, archive, 8192, key=KEY)
        ck.hub.errors.append(HubRefusal(409, "conflict"))
        assert await handover.hand(owner, SPEC, archive, 8192, key=KEY) is None
        assert len(ck.store.committed) == uploaded  # nothing packed or uploaded
        assert any(line.endswith(f"room_forbidden session_id={owner.session_id}") for line in ck.lines)
        assert any(f"room_failed session_id={owner.session_id} error=HubRefusal" in line for line in ck.lines)

    run(rig, body)


def test_the_room_hint_counts_each_time_it_comes_on() -> None:
    """`room_epoch` ends the CI area's back-off after a refused handover (`agent_runner.ci.area.DEFER_S`): it counts a
    hint that came on again, also when only the device state saw it, never a hint read twice."""

    class Area:
        def handed(self, _handover: str) -> bool:
            return False

    desired: dict[str, Any] = dict(MOVE)
    handover = CiHandover(cast(Any, None), lambda: desired)
    assert not handover.room()
    assert handover.room_epoch == 0
    desired["handover_room"] = True
    assert handover.room()
    assert handover.room()
    assert handover.room_epoch == 1  # one hint, however often it is read
    desired.pop("handover_room")
    asyncio.run(handover.reconcile(desired, Area()))  # the state without the hint
    desired["handover_room"] = True
    asyncio.run(handover.reconcile(desired, Area()))  # and with it again, before any probe
    assert handover.room_epoch == 2


def test_ci_handover_failures_keep_the_check_or_end_it(rig: Rig, tmp_path: Path) -> None:
    async def body(env: Any) -> None:
        ck, owner = await setup(env)
        handover = CiHandover(ck.contexts, lambda: MOVE)
        archive = head(tmp_path / "in.tar.gz")
        uploaded = len(ck.store.committed)
        ck.hub.errors.append(transport_error())
        assert await handover.hand(owner, SPEC, archive, 8192, key=KEY) is None  # the room request failed: no upload
        assert len(ck.store.committed) == uploaded
        ck.hub.answers["/v1/device/ci-handovers/room"] = [{"room": True}] * 3
        ck.store.refuse["put"] = (503, "unavailable")
        assert await handover.hand(owner, SPEC, archive, 8192, key=KEY) is None  # the upload failed
        del ck.store.refuse["put"]
        stranger = Owner(ORG, "01930098-0000-7000-8000-000000000098", TASK, owner.session_id)
        assert await handover.hand(stranger, SPEC, archive, 8192, key=KEY) is None  # no key
        original = ck.hub.request

        async def refusing(method: str, target: str, body: object | None = None) -> dict[str, object]:
            if target == "/v1/device/ci-handovers":
                raise transport_error()
            return await original(method, target, body)

        ck.hub.request = refusing  # type: ignore[method-assign]
        assert await handover.hand(owner, SPEC, archive, 8192, key=KEY) is None  # the hub was not reached
        ck.hub.request = original  # type: ignore[method-assign]
        ck.hub.errors.append(transport_error())
        await handover.cancel("01930061-0000-7000-8000-000000000061", "closed")  # logged, not raised
        area = Area()
        lost = {"handover_id": "01930062-0000-7000-8000-000000000062", "state": "running"}
        ck.hub.errors.append(transport_error())
        await handover.reconcile({"ci_handovers": [lost, {"state": "booked"}]}, area)  # gone: the report failed
        broken = {
            "handover_id": "01930063-0000-7000-8000-000000000063",
            "session_id": owner.session_id,
            "task_id": TASK,
            "wg_id": WG,
            "org_id": ORG,
            "object_id": "01930064-0000-7000-8000-000000000064",
            "state": "booked",
        }
        ck.hub.answers["/v1/device/ci-handovers/01930063-0000-7000-8000-000000000063/report"] = [{}]
        await handover.reconcile({"ci_handovers": [broken]}, area)  # the object does not exist
        assert not area.taken
        payload = tmp_path / "payload.tar"
        objects.pack(payload, SPEC, "head.tar.gz", archive)
        object_id = await objects.upload(ck.contexts, owner, payload)
        refusing_area = Area(refuse=True)
        ck.hub.answers["/v1/device/ci-handovers/01930063-0000-7000-8000-000000000063/report"] = [{}]
        await handover.reconcile({"ci_handovers": [{**broken, "object_id": object_id}]}, refusing_area)
        assert any("report_failed" in line for line in ck.lines)

    run(rig, body)


@pytest.mark.parametrize(
    ("reason", "report"),
    [
        ("restore_failed", {"state": "gone"}),
        ("context_unavailable", {"state": "gone"}),
        ("context_invalid", {"state": "ended", "result": TRANSFER_FAILED}),
        ("payload_invalid", {"state": "ended", "result": TRANSFER_FAILED}),
    ],
)
def test_a_check_the_target_cannot_read_now_goes_back_and_a_broken_one_ends_error(
    rig: Rig, monkeypatch: pytest.MonkeyPatch, reason: str, report: Mapping[str, Any]
) -> None:
    """A fetch that fails for this device (`restore_failed`, `context_unavailable`: an unknown key epoch, the hub not
    reachable) is reported `gone` before a start, so the source takes the check back and keeps it queued
    (`never_ran`); a broken object or payload (`context_invalid`, `payload_invalid`) ends it `error`."""

    async def failing(_env: Any, _owner: Owner, _object_id: str, _payload: Path) -> None:
        raise HandoverFailed(reason)

    monkeypatch.setattr(objects, "fetch", failing)

    async def body(env: Any) -> None:
        ck, owner = await setup(env)
        handover = CiHandover(ck.contexts, lambda: MOVE)
        handed = "01930065-0000-7000-8000-000000000065"
        reports = f"/v1/device/ci-handovers/{handed}/report"
        sent: list[object] = []
        original = ck.hub.request

        async def recording(method: str, target: str, body: object | None = None) -> dict[str, object]:
            if target == reports:
                sent.append(body)
                return {}
            return await original(method, target, body)

        ck.hub.request = recording  # type: ignore[method-assign]
        item = {
            "handover_id": handed,
            "session_id": owner.session_id,
            "task_id": TASK,
            "wg_id": WG,
            "org_id": ORG,
            "object_id": "01930066-0000-7000-8000-000000000066",
            "state": "booked",
        }
        area = Area()
        await handover.reconcile({"ci_handovers": [item]}, area)
        assert sent == [report]
        assert not area.taken
        assert not list(ck.contexts.scratch.glob(f"handover-{handed}*"))  # nothing left in the scratch directory

    run(rig, body)


def test_the_daemon_keeps_one_handover(rig: Rig) -> None:
    async def body(env: Any) -> None:
        ck, owner = await setup(env)
        built = CiHandover(ck.contexts, lambda: MOVE)
        env.context.handover_ci = built
        assert handover_for(env.context) is built
        # the reconcile step: a device without a CI area reports every handed check gone at once
        gone = f"/v1/device/ci-handovers/{owner.session_id}/report"
        ck.hub.answers[gone] = [{}]
        handed = [{"handover_id": owner.session_id}, "odd", {"handover_id": 5}]
        await step(reconcile_run(env.context, {"ci_handovers": handed}))
        assert ("POST", gone) in ck.hub.targets
        area = Area()
        env.context.ci_area = area
        out = {"handover_id": owner.session_id, "target_id": TARGET, "state": "running", "result": None}
        await step(reconcile_run(env.context, {"ci_handovers_out": [out]}))
        assert built.answer(owner.session_id) is not None
        assert area.handover is built  # the area hands its checks over from now on
        await step(reconcile_run(env.context, {"ci_handovers_out": [out]}))  # it has it already
        assert area.handover is built
        await step(reconcile_run(env.context, None))  # no state yet: nothing

    run(rig, body)


def test_the_reconcile_step_without_a_session_service_or_a_handover(monkeypatch: pytest.MonkeyPatch) -> None:
    """A daemon that is not enrolled yet: no session service takes runs, no handover takes checks."""
    from agent_runner.handover import reconcile  # noqa: PLC0415
    from agent_runner.sessions import service  # noqa: PLC0415

    monkeypatch.setattr(service, "service_for", lambda _context: None)
    monkeypatch.setattr(reconcile, "handover_for", lambda _context: None)
    item = {"operation_id": "x", "handover_id": "y"}
    asyncio.run(reconcile.step(reconcile_run(SimpleNamespace(), {"handed_runs": [item], "ci_handovers": [item]})))
