"""The runner device's job of a central image build (ADR-538 section 4c point 3; `agent_runner.ci.central_build`):
the reports, the `ci.job` rows billed to the rule's task, the build in its own task and the upload, with the archive
channel and the build driven through their seams (the build itself: `test_area.py`, central image builds)."""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey

from agent_runner.central import archive, buildrun, buildseams, role
from agent_runner.central import builds as central_builds
from agent_runner.ci import central_build
from agent_runner.credentials import cache
from agent_runner.model import gateways
from agent_runner.reconcile.engine import Run
from agent_runner.sync.http import HubTransportError

BUILD_ID = "01a27e33-0000-7000-8000-0000000000b1"
TASK_ID = "01a27e33-0000-7000-8000-0000000000e2"
ORDER = {"build_id": BUILD_ID, "task_id": TASK_ID, "cpus": 4, "placement": 2, "state": "building"}


class Hub:
    def __init__(self, failing: int = 0) -> None:
        self.posted: list[Mapping[str, Any]] = []
        self.failing = failing

    async def request(self, method: str, target: str, body: Mapping[str, Any]) -> Mapping[str, Any]:
        if self.failing:
            self.failing -= 1
            raise HubTransportError("down")
        self.posted.append(body)
        return {"state": "building"}


@pytest.fixture
def hub(monkeypatch: pytest.MonkeyPatch) -> Hub:
    found = Hub()
    monkeypatch.setattr(cache, "_sync", lambda context: SimpleNamespace(client=found))
    return found


@pytest.fixture
def audited(monkeypatch: pytest.MonkeyPatch) -> list[Mapping[str, Any]]:
    rows: list[Mapping[str, Any]] = []

    async def audit(context: Any, item: Mapping[str, Any]) -> None:
        rows.append(item)

    monkeypatch.setattr(central_build, "audit", audit)
    return rows


def _device(monkeypatch: pytest.MonkeyPatch, executors: dict[str, Any]) -> Any:

    service = SimpleNamespace(env=SimpleNamespace(desired={"central": {}}))
    monkeypatch.setattr(gateways, "running_service", lambda context: service)
    monkeypatch.setattr(role, "executors", lambda context, desired: executors)
    keys = SimpleNamespace(signing_key=Ed25519PrivateKey.generate, kem_key=X25519PrivateKey.generate)
    return SimpleNamespace(identity=SimpleNamespace(device=SimpleNamespace(device_id=DEVICE), keys=keys))


EXECUTOR = "01a27e33-0000-7000-8000-0000000000e1"
DEVICE = "01a27e33-0000-7000-8000-0000000000c1"
CHANNEL_ORDER = {**ORDER, "executor": EXECUTOR, "channel": "https://archive.example:8443"}


def test_the_device_takes_the_executor_only_from_its_own_verified_log(monkeypatch: pytest.MonkeyPatch) -> None:

    certified = role.Executor(EXECUTOR, b"k" * 32, b"s" * 32, 3)
    context = _device(monkeypatch, {EXECUTOR: certified})
    found = buildseams.peer(context, CHANNEL_ORDER)
    assert (found.device, found.executor, found.url) == (DEVICE, EXECUTOR, "https://archive.example:8443")
    assert (found.executor_keys.kem, found.executor_keys.sig) == (b"k" * 32, b"s" * 32)
    for order in (
        {**CHANNEL_ORDER, "channel": "http://archive.example"},
        {**CHANNEL_ORDER, "channel": None},
        {**CHANNEL_ORDER, "executor": DEVICE},
    ):
        with pytest.raises(central_builds.Refused, match=buildseams.EXECUTOR_UNKNOWN):
            buildseams.peer(context, order)
    with pytest.raises(central_builds.Refused, match=buildseams.EXECUTOR_UNKNOWN):
        buildseams.peer(_device(monkeypatch, {}), CHANNEL_ORDER)


def test_the_seams_of_the_device_carry_the_archives_over_the_channel(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:

    calls: list[tuple[Any, ...]] = []
    peer = object()
    monkeypatch.setattr(buildseams, "peer", lambda context, order: peer)

    async def fetch(client: Any, found: Any, build_id: str, placement: int, target: Path) -> int:
        calls.append(("fetch", found, build_id, placement, target, client.follow_redirects))
        return 1

    async def upload(client: Any, found: Any, build_id: str, placement: int, path: Path) -> int:
        calls.append(("upload", found, build_id, placement, path))
        return 1

    monkeypatch.setattr(archive, "fetch_head", fetch)
    monkeypatch.setattr(archive, "upload_image", upload)
    asyncio.run(buildseams.fetch_head(None, CHANNEL_ORDER, tmp_path / "h"))
    asyncio.run(buildseams.upload_image(None, CHANNEL_ORDER, tmp_path / "i"))
    assert calls == [
        ("fetch", peer, BUILD_ID, 2, tmp_path / "h", False),
        ("upload", peer, BUILD_ID, 2, tmp_path / "i"),
    ]


def test_the_area_of_a_central_build_writes_no_audit_row_of_its_own() -> None:
    """The `ci.job` rows of a central build come from `carry`; the area's own `audit` operation writes nothing."""
    assert asyncio.run(central_build._no_audit({"action": "ci.job"})) is None


def test_the_job_item_names_the_task_never_the_repository() -> None:
    item = central_build.job_item(ORDER, stage="accepted", built=None, duration_ms=None)
    assert item["task_id"] == TASK_ID
    assert item["target_id"].startswith("ci:")
    assert item["target_id"].endswith(":00000002")
    assert item["detail"]["basis"] == "repository_task"
    assert (item["result"], item["detail"]["result"], item["detail"]["cpus"]) == ("ok", None, 4)
    failed = central_build.Built("failed", reason="timeout", workvm_id="wvm-0123abcd")
    ended = central_build.job_item(ORDER, stage="ended", built=failed, duration_ms=7)
    assert (ended["result"], ended["detail"]["reason"], ended["detail"]["workvm_id"]) == (
        "failed",
        "timeout",
        "wvm-0123abcd",
    )


@pytest.mark.parametrize(
    ("built", "body"),
    [
        (
            central_build.Built("built", size=9, sha256="c" * 64),
            {"build_id": BUILD_ID, "outcome": "built", "size": 9, "sha256": "c" * 64},
        ),
        (central_build.Built("failed", reason="exit"), {"build_id": BUILD_ID, "outcome": "failed", "reason": "exit"}),
    ],
)
def test_a_build_is_carried_out_and_reported(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    hub: Hub,
    audited: list[Mapping[str, Any]],
    *,
    built: central_build.Built,
    body: Mapping[str, Any],
) -> None:
    async def fetch(context: Any, order: Mapping[str, Any], target: Path) -> None:
        target.write_bytes(b"head")

    async def build(context: Any, order: Mapping[str, Any], head: Path) -> central_build.Built:
        assert head.read_bytes() == b"head"
        return built

    monkeypatch.setattr(buildseams, "fetch_head", fetch)
    monkeypatch.setattr(buildseams, "run_build", build)
    ticks = iter([1.0, 3.5])
    kept = central_build.State()
    asyncio.run(central_build.carry(None, ORDER, tmp_path, kept, clock=lambda: next(ticks)))
    assert hub.posted == [{"build_id": BUILD_ID, "outcome": "started"}, body]
    assert kept.outcomes == {(BUILD_ID, 2): body}  # kept for the next passes
    assert [row["detail"]["stage"] for row in audited] == ["accepted", "ended"]
    assert audited[-1]["detail"]["duration_ms"] == 2500
    assert not (tmp_path / f"{BUILD_ID}.head").exists()


def test_a_device_without_work_vms_refuses_the_build(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(central_build, "workvms_for", lambda context: None)
    built = asyncio.run(central_build.build(None, ORDER, tmp_path / "head"))
    assert built == central_build.Built("failed", reason=central_build.REFUSED)


@pytest.mark.parametrize("failing", ["fetch_head", "run_build"])
def test_every_failure_of_a_build_is_reported_failed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, hub: Hub, audited: list[Mapping[str, Any]], failing: str
) -> None:
    async def fetch(context: Any, order: Mapping[str, Any], target: Path) -> None:
        target.write_bytes(b"head")

    async def build(context: Any, order: Mapping[str, Any], head: Path) -> central_build.Built:
        return central_build.Built("built", size=9, sha256="c" * 64)

    monkeypatch.setattr(buildseams, "fetch_head", fetch)
    monkeypatch.setattr(buildseams, "run_build", build)
    monkeypatch.setattr(buildseams, failing, _missing)  # one of both fails (here: the missing archive channel)
    asyncio.run(central_build.carry(None, ORDER, tmp_path, central_build.State()))
    assert hub.posted[-1] == {"build_id": BUILD_ID, "outcome": "failed", "reason": central_build.ERROR}
    assert audited[-1]["detail"]["result"] == "failed"
    assert not (tmp_path / f"{BUILD_ID}.head").exists()


@pytest.mark.parametrize(
    ("replaces", "body"),
    [
        (True, {"build_id": BUILD_ID, "outcome": "failed", "reason": "refused", "placement": 2}),
        (None, {"build_id": BUILD_ID, "outcome": "failed", "reason": "error"}),  # an older hub: no field
        (False, {"build_id": BUILD_ID, "outcome": "failed", "reason": "error"}),
    ],
)
def test_a_refused_vm_is_reported_with_its_placement_only_to_a_hub_that_takes_it(  # noqa: PLR0917 - fixtures, case
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    hub: Hub,
    audited: list[Mapping[str, Any]],
    replaces: bool | None,
    body: Mapping[str, Any],
) -> None:
    """ADR-1774 section 1.4 and mixed versions: `refused` with the placement it was ordered, so the hub places just
    this VM elsewhere; to a hub whose order does not name `replace_refused` (which would refuse the reason and leave
    the build waiting) `error` as before. The outcome is kept and sent again unchanged until the hub moved on."""

    async def fetch(context: Any, order: Mapping[str, Any], target: Path) -> None:
        target.write_bytes(b"head")

    async def build(context: Any, order: Mapping[str, Any], head: Path) -> central_build.Built:
        return central_build.Built("failed", reason=central_build.REFUSED)

    monkeypatch.setattr(buildseams, "fetch_head", fetch)
    monkeypatch.setattr(buildseams, "run_build", build)
    order = dict(ORDER) if replaces is None else {**ORDER, central_build.REPLACES: replaces}
    kept = central_build.State()
    asyncio.run(central_build.carry(None, order, tmp_path, kept))
    assert hub.posted == [{"build_id": BUILD_ID, "outcome": "started"}, body]
    assert kept.outcomes == {(BUILD_ID, 2): body}
    assert (audited[-1]["detail"]["reason"], audited[-1]["detail"]["workvm_id"]) == (body["reason"], None)


def test_a_kept_refusal_is_sent_again_as_the_current_order_takes_it(tmp_path: Path, hub: Hub) -> None:
    """Lost and sent again: a kept `refused` goes out unchanged while the order names `replace_refused`; once the hub
    was rolled back to a version without the reason (its order no longer names it), the device sends `error` instead,
    so that hub ends the build rather than refusing the report every pass (Review 2 at 9119d8a4)."""
    context = SimpleNamespace(config=SimpleNamespace(home=tmp_path))
    refused = {"build_id": BUILD_ID, "outcome": "failed", "reason": "refused", "placement": 2}

    async def passes() -> None:
        kept = central_build.state_of(context)
        kept.outcomes[(BUILD_ID, 2)] = dict(refused)
        for order in ({**ORDER, central_build.REPLACES: True}, ORDER, ORDER):
            run = SimpleNamespace(context=context, desired={"central_builds": [order]})
            await central_build.device_step(cast(Run, run))
        kept.outcomes.clear()

    asyncio.run(passes())
    error = {"build_id": BUILD_ID, "outcome": "failed", "reason": "error"}
    assert hub.posted == [refused, error, error]
    built = {"build_id": BUILD_ID, "outcome": "built", "size": 1, "sha256": "c" * 64}
    assert central_build.offered(built, ORDER) == built  # every other kept report goes out as it is


def test_only_the_proven_refusal_before_the_vm_is_refused() -> None:
    """`refused_before_start`: the work VMs' own cause, no VM, no job, no start - never another `error` (a credit or
    rights refusal, a lost VM, a failed transfer or start of the command), never a state after the VM existed."""
    proven = SimpleNamespace(state="error", reason="placed_refused", workvm_id=None, job_id=None, started=None)
    assert central_build.refused_before_start(proven)
    for change in (
        {"reason": "workvm_unavailable"},
        {"reason": "credit_exhausted"},
        {"reason": "device_short"},
        {"reason": "transfer_failed"},
        {"reason": "vm_lost"},
        {"workvm_id": "wvm-0123abcd"},
        {"job_id": "j-0123456789ab"},
        {"started": "2026-12-19T18:00:00.000Z"},
        {"state": "failed"},
        {"state": "cancelled"},
        {"state": "timed_out"},
    ):
        assert not central_build.refused_before_start(SimpleNamespace(**{**vars(proven), **change})), change


@pytest.mark.parametrize(("stopped", "workvm_id"), [("fetch_head", None), ("run_build", "wvm-0123abcd")])
def test_a_build_the_hub_no_longer_orders_ends_its_job_row_withdrawn(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    hub: Hub,
    audited: list[Mapping[str, Any]],
    *,
    stopped: str,
    workvm_id: str | None,
) -> None:
    """`_forget` cancels the build while its head is fetched (no VM yet) or while it runs in its VM: the `ci.job` row
    ends `failed` with the reason `withdrawn`, the duration and the VM the build had, before the cancel goes on; the
    hub gets no report (it moved the placement on already) and the head leaves the spool."""
    begun = asyncio.Event()

    async def fetch(context: Any, order: Mapping[str, Any], target: Path) -> None:
        target.write_bytes(b"head")
        if stopped == "fetch_head":
            begun.set()
            await asyncio.Event().wait()

    async def build(context: Any, order: Mapping[str, Any], head: Path) -> central_build.Built:
        begun.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError as cancelled:
            raise central_build.Withdrawn("wvm-0123abcd") from cancelled
        raise AssertionError("never ends")

    monkeypatch.setattr(buildseams, "fetch_head", fetch)
    monkeypatch.setattr(buildseams, "run_build", build)
    ticks = iter([1.0, 4.25])

    async def main() -> None:
        running = asyncio.ensure_future(
            central_build.carry(None, ORDER, tmp_path, central_build.State(), clock=lambda: next(ticks))
        )
        await begun.wait()
        running.cancel()
        with pytest.raises(asyncio.CancelledError):
            await running

    asyncio.run(main())
    assert hub.posted == [{"build_id": BUILD_ID, "outcome": "started"}]
    assert [row["detail"]["stage"] for row in audited] == ["accepted", "ended"]
    ended = audited[-1]
    assert (ended["result"], ended["detail"]["result"], ended["detail"]["reason"]) == ("failed", "failed", "withdrawn")
    assert (ended["detail"]["duration_ms"], ended["detail"]["workvm_id"]) == (3250, workvm_id)
    assert not (tmp_path / f"{BUILD_ID}.head").exists()


async def _missing(*args: Any) -> Any:
    raise RuntimeError("archive_channel")


def test_a_report_the_hub_did_not_take(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cache, "_sync", lambda context: SimpleNamespace(client=Hub(failing=1)))
    assert asyncio.run(central_build.report(None, {"build_id": BUILD_ID, "outcome": "started"})) is False


def test_the_passes_of_a_build_and_its_upload(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, hub: Hub) -> None:
    """A build starts once per placement and its outcome is sent again each pass until the hub moved on; an upload
    that failed is sent again, one that succeeded never."""
    carried: list[str] = []
    uploads: list[bool] = []
    ended = {"build_id": BUILD_ID, "outcome": "built", "size": 9, "sha256": "c" * 64}

    async def carry(context: Any, order: Mapping[str, Any], spool: Path, kept: central_build.State) -> None:
        carried.append(str(order["build_id"]))
        kept.outcomes[(BUILD_ID, 2)] = ended

    archive = tmp_path / central_build.SPOOL / f"{BUILD_ID}.image"

    async def upload(context: Any, order: Mapping[str, Any], path: Path) -> None:
        uploads.append(path == archive and path.exists())  # a failed upload keeps the archive for the next one
        if len(uploads) == 1:
            raise RuntimeError("archive_channel")  # the first one fails

    monkeypatch.setattr(central_build, "carry", carry)
    monkeypatch.setattr(buildseams, "upload_image", upload)
    context = SimpleNamespace(config=SimpleNamespace(home=tmp_path))

    async def passes() -> None:
        async def one(desired: Any) -> None:
            await central_build.device_step(cast(Run, SimpleNamespace(context=context, desired=desired)))
            # the build or upload this pass started ends before the next pass, as between two passes of the daemon:
            # an upload removes its archive in the file pool (`bulkio`), which one turn of the loop need not finish
            await asyncio.gather(*central_build.state_of(context).tasks.values(), return_exceptions=True)

        await one(None)
        archive.parent.mkdir(mode=0o700)
        archive.write_bytes(b"image")
        building = {"central_builds": [ORDER]}
        await one(building)
        await one(building)  # the outcome is sent again
        await one(building)
        uploading = {"central_builds": [{**ORDER, "state": "upload"}]}
        for _ in range(4):
            await one(uploading)
        assert central_build.state_of(context).uploaded == {(BUILD_ID, 2)}
        await one({})

    asyncio.run(passes())
    assert carried == [BUILD_ID]
    assert hub.posted == [ended, ended]
    assert uploads == [True, True]  # failed once, sent again once, then done
    assert not archive.exists()  # the executor has it
    kept = central_build.state_of(context)
    assert kept.uploaded == set()  # the hub orders it no more: forgotten
    assert kept.outcomes == {}
    assert kept.tasks == {}


def test_a_fresh_daemon_removes_the_archives_an_earlier_one_left_behind(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, hub: Hub
) -> None:
    """After a restart the daemon's memory knows no placement, yet the spool may hold a head of a killed build or an
    image archive of up to 64 GiB: every one whose build the hub no longer orders goes, an ordered build's stays, and a
    file of another kind is left alone."""

    async def slow(context: Any, order: Mapping[str, Any], path: Path, kept: central_build.State) -> None:
        await asyncio.Event().wait()

    monkeypatch.setattr(central_build, "upload", slow)
    context = SimpleNamespace(config=SimpleNamespace(home=tmp_path))
    spool = tmp_path / central_build.SPOOL
    spool.mkdir(mode=0o700)
    left = ["01a27e33-0000-7000-8000-0000000000b7.head", "01a27e33-0000-7000-8000-0000000000b8.image"]
    for name in (*left, f"{BUILD_ID}.image", "notes.txt"):
        (spool / name).write_bytes(b"x")
    (spool / "01a27e33-0000-7000-8000-0000000000b9.image").mkdir()  # no file: left alone

    async def one() -> None:
        uploading = {"central_builds": [{**ORDER, "state": "upload"}]}
        await central_build.device_step(cast(Run, SimpleNamespace(context=context, desired=uploading)))
        for task in central_build.state_of(context).tasks.values():
            task.cancel()
        await asyncio.sleep(0)

    asyncio.run(one())
    assert sorted(path.name for path in spool.iterdir()) == sorted(
        [f"{BUILD_ID}.image", "notes.txt", "01a27e33-0000-7000-8000-0000000000b9.image"]
    )


def test_the_executors_spool_survives_the_pass_on_the_central_executor(tmp_path: Path, hub: Hub) -> None:
    """The pass runs on the central executor too, whose desired state orders it steps but no build: its fetched heads,
    received images and partial uploads stay, because the device's spool is a directory of its own."""
    assert central_build.SPOOL != buildrun.SPOOL
    context = SimpleNamespace(config=SimpleNamespace(home=tmp_path))
    executor_spool = tmp_path / buildrun.SPOOL
    executor_spool.mkdir(mode=0o700)
    kept = [f"{BUILD_ID}.head", f"{BUILD_ID}.image", "01a27e33-0000-7000-8000-0000000000b3.image.part"]
    for name in kept:
        (executor_spool / name).write_bytes(b"x")
    executor = {"central": {"builds": [{"build_id": BUILD_ID, "step": "publish"}], "build_rules": []}}

    async def passes() -> None:
        for desired in (executor, {**executor, "central_builds": []}):
            await central_build.device_step(cast(Run, SimpleNamespace(context=context, desired=desired)))

    asyncio.run(passes())
    assert sorted(path.name for path in executor_spool.iterdir()) == sorted(kept)
    assert list((tmp_path / central_build.SPOOL).iterdir()) == []


def test_a_placement_the_hub_no_longer_orders_is_cancelled_and_its_files_go(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, hub: Hub
) -> None:
    """Lost and placed elsewhere, or `executor_lost`: the build stops (its VM goes with it), its kept outcome is
    forgotten and its archives leave the spool; another placement's files of a build still ordered stay."""
    cancelled: list[str] = []

    async def slow(context: Any, order: Mapping[str, Any], spool: Path, kept: central_build.State) -> None:
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            cancelled.append(str(order["build_id"]))
            raise

    monkeypatch.setattr(central_build, "carry", slow)
    context = SimpleNamespace(config=SimpleNamespace(home=tmp_path))
    spool = tmp_path / central_build.SPOOL
    other = "01a27e33-0000-7000-8000-0000000000b2"

    async def passes() -> central_build.State:
        async def one(desired: Any) -> None:
            await central_build.device_step(cast(Run, SimpleNamespace(context=context, desired=desired)))
            await asyncio.sleep(0)

        kept = central_build.state_of(context)
        await one({"central_builds": [ORDER, {**ORDER, "build_id": other, "state": "upload"}]})
        for name in (f"{BUILD_ID}.head", f"{BUILD_ID}.image", f"{other}.image"):
            (spool / name).write_bytes(b"x")
        kept.outcomes[(other, 2)] = {"build_id": other, "outcome": "built"}
        kept.uploaded.add((other, 1))  # an earlier placement of the build still ordered
        await one({"central_builds": [{**ORDER, "build_id": other, "state": "upload"}]})
        return kept

    kept = asyncio.run(passes())
    assert cancelled == [BUILD_ID]
    assert not (spool / f"{BUILD_ID}.head").exists()
    assert not (spool / f"{BUILD_ID}.image").exists()
    assert (spool / f"{other}.image").exists()  # its placement 2 is still ordered
    assert (BUILD_ID, 2) not in kept.tasks
    assert kept.uploaded == set()  # placement 1 of the other build is no longer ordered


def test_a_pass_while_a_build_or_its_upload_still_runs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A running build or upload is not started twice; a cancelled one is started again."""
    started: list[str] = []

    async def slow(*args: Any) -> None:
        started.append("task")
        await asyncio.Event().wait()  # runs until cancelled

    monkeypatch.setattr(central_build, "carry", slow)
    monkeypatch.setattr(central_build, "upload", slow)
    context = SimpleNamespace(config=SimpleNamespace(home=tmp_path))

    async def passes() -> None:
        async def one(desired: Any) -> None:
            await central_build.device_step(cast(Run, SimpleNamespace(context=context, desired=desired)))
            await asyncio.sleep(0)

        kept = central_build.state_of(context)
        await one({"central_builds": [ORDER]})
        await one({"central_builds": [ORDER]})  # still running: not started again
        kept.tasks[(BUILD_ID, 2)].cancel()
        await asyncio.sleep(0)
        await one({"central_builds": [ORDER]})  # the cancelled one is started again
        uploading = {"central_builds": [{**ORDER, "state": "upload"}]}
        kept.tasks[(BUILD_ID, 2)].cancel()
        await asyncio.sleep(0)
        await one(uploading)
        await one(uploading)  # the upload still runs
        for task in kept.tasks.values():
            task.cancel()
        await asyncio.sleep(0)

    asyncio.run(passes())
    assert started == ["task", "task", "task"]


def test_the_audit_row_goes_through_the_outbox(monkeypatch: pytest.MonkeyPatch) -> None:
    queued: list[tuple[str, Mapping[str, Any]]] = []
    notified: list[bool] = []

    class Conn:
        def transaction(self) -> Any:
            return self

        async def __aenter__(self) -> Conn:
            return self

        async def __aexit__(self, *args: object) -> None:
            return None

    class Sync:
        pusher = SimpleNamespace(notify=lambda: notified.append(True))

        async def enqueue(self, conn: Any, kind: str, body: Mapping[str, Any]) -> None:
            queued.append((kind, body))

    monkeypatch.setattr(central_build, "runtime", lambda context: None)
    asyncio.run(central_build.audit(None, {"action": "ci.job"}))
    assert queued == []
    monkeypatch.setattr(central_build, "runtime", lambda context: Sync())
    monkeypatch.setattr(central_build, "store_session", lambda pool: Conn())
    asyncio.run(central_build.audit(SimpleNamespace(pool=None), {"action": "ci.job"}))
    assert queued == [("audit", {"action": "ci.job"})]
    assert notified == [True]
