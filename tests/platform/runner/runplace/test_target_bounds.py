"""The placed side of a run (`agent_runner.runplace.target.Target`) against a scripted hub, scripted streams and a
stand-in of `TestRuns`: what it does when the hub is away or says no, when a peer is not verified, when an order or a
part does not open, and when nobody takes its result. Nothing here starts a command; the run itself is covered with
the real `TestRuns` in `tests/platform/runner/workvm/test_placed_run.py`.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey

from agent_runner import sealfile
from agent_runner.crypto.encoding import b64u_encode
from agent_runner.crypto.errors import CryptoError
from agent_runner.operations.extensions import OperationFailed
from agent_runner.runplace import seal, stream, target
from agent_runner.runplace.source import Keys
from agent_runner.runplace.target import Target
from agent_runner.sync.http import HubRefusal, HubTransportError
from agent_runner.workvm import resultfiles, runremains
from tests.platform.runner.runplace.test_source_bounds import End as Socket

SESSION, TASK, OPERATION, PLACEMENT, SOURCE, OWN, ORG, WG = (
    f"0193002d-0000-7000-8000-00000000001{n}" for n in range(8)
)
ORDER = {
    "placement_id": PLACEMENT,
    "operation_id": OPERATION,
    "session_id": SESSION,
    "task_id": TASK,
    "org_id": ORG,
    "wg_id": WG,
    "source": SOURCE,
    "cpus": 1,
}
OWN_KEM = X25519PrivateKey.generate()
SOURCE_SIG = Ed25519PrivateKey.generate()
SOURCE_KEYS = Keys(
    kem=X25519PrivateKey.generate().public_key().public_bytes_raw(), sig=SOURCE_SIG.public_key().public_bytes_raw()
)
NOW = datetime(2026, 12, 19, 12, 0, tzinfo=UTC)


class Hub:
    """Each report takes the next answer (the last one repeats); an exception is raised instead."""

    def __init__(self, answers: list[Any]) -> None:
        self.answers = list(answers)
        self.events: list[str] = []
        self.bodies: list[Mapping[str, Any]] = []

    async def post(self, path: str, body: Mapping[str, Any]) -> Mapping[str, Any]:
        assert path == target.REPORT
        self.events.append(str(body["event"]))
        self.bodies.append(dict(body))
        answer = self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]
        if isinstance(answer, Exception):
            raise answer
        return dict(answer)


async def _no_job(*_args: Any, **_kwargs: Any) -> None:
    raise AssertionError("no job runs in this test")


async def _no_result(*_args: Any, **_kwargs: Any) -> dict[str, Any]:
    raise AssertionError("no result is concluded in this test")


class Runs:
    """The parts of `TestRuns` a target uses before and after the job: its work VMs, its store, its scratch."""

    def __init__(self, scratch: Path, *, refuse: Exception | None = None, policy: Any = None) -> None:
        self.refuse = refuse
        self.policy = policy
        self.deleted: list[str] = []
        self.clock: Callable[[], float] = lambda: 0.0
        self.tick: Callable[[float], Awaitable[None]] = asyncio.sleep
        self.spool_keep = 0
        # the job and its end, replaced by a test that runs `Target._run` (`TestRuns._execute_job`, `TestRuns.conclude`)
        self._execute_job: Callable[..., Awaitable[None]] = _no_job
        self.conclude: Callable[..., Awaitable[dict[str, Any]]] = _no_result

        async def obtain(holder: Any, **_kwargs: Any) -> Any:
            if self.refuse is not None:
                raise self.refuse
            return SimpleNamespace(id="vm-1", holder=holder)

        async def open_volume(_vm: Any, _task_id: str) -> None:
            """The task volume opens."""

        async def delete(vm: Any, *, reason: str) -> None:
            self.deleted.append(reason)

        def run_lifetime() -> Any:
            """The hub's lifetime of a run VM (ADR-1849): none, or `PolicyMissing` raised as the manager does."""
            if isinstance(self.policy, Exception):
                raise self.policy
            return self.policy

        self.workvms = SimpleNamespace(
            obtain=obtain,
            open_volume=open_volume,
            delete=delete,
            deps=SimpleNamespace(scratch=scratch),
            run_lifetime=run_lifetime,
            allocated_at=lambda _vm_id: None,
        )
        self.store = SimpleNamespace(now=lambda: NOW, db=Db())
        # nothing kept and nothing left by a runner before this one
        self.keep = None
        self.held = runremains.Held()
        self.placed_known, self.placed_news = asyncio.Event(), asyncio.Event()
        self.placed_here: dict[str, Any] = {}
        self.carrying: set[str] = set()


class Db:
    def __init__(self) -> None:
        self.statements: list[str] = []

    @contextlib.asynccontextmanager
    async def connection(self) -> AsyncIterator[Any]:
        async def execute(sql: str, params: Any = None) -> None:
            self.statements.append(sql.split(maxsplit=1)[0])

        yield SimpleNamespace(execute=execute)


def streams(*sockets: Socket) -> Any:
    queue = list(sockets)

    def connect(placement: str, phase: str, role: str) -> Any:
        @contextlib.asynccontextmanager
        async def opened() -> AsyncIterator[Socket]:
            yield queue.pop(0)

        return opened()

    return connect


@pytest.fixture
def quick(monkeypatch: pytest.MonkeyPatch) -> None:
    """The target's own waits (2 s between two reports to a hub that is away) pass at once."""
    real = asyncio.sleep

    async def sleep(seconds: float, *args: Any) -> Any:
        return await real(0, *args)

    monkeypatch.setattr(asyncio, "sleep", sleep)


def make(tmp_path: Path, hub: Hub, *, keys: Keys | None = SOURCE_KEYS, **extra: Any) -> tuple[Target, list[str]]:
    clock = [0.0]
    logs: list[str] = []

    def tick() -> float:
        clock[0] += 60.0
        return clock[0]

    made = Target(
        device=OWN,
        runs=extra.pop("runs", None) or Runs(tmp_path),
        post=hub.post,
        client=None,
        peer_keys=lambda _device, _org: keys,
        kem=OWN_KEM,
        signing=Ed25519PrivateKey.generate(),
        scratch=tmp_path,
        log=logs.append,
        clock=tick,
        pause=0.0,
        **extra,
    )
    return made, logs


def test_a_target_works_on_an_attempt_until_its_task_ended_or_leaves_it_to_the_next_runner(tmp_path: Path) -> None:
    """ADR-5898 step 2: what an attempt holds is no remain of an ended run while this says so."""

    async def main() -> None:
        made, _logs = make(tmp_path, Hub([{}]))
        assert made.runs.held.placed == made.works_on
        assert not made.works_on(PLACEMENT)
        goes = asyncio.Event()
        made.tasks[PLACEMENT] = task = asyncio.ensure_future(_wait(goes))
        assert made.works_on(PLACEMENT)
        goes.set()
        await task
        assert not made.works_on(PLACEMENT)
        made.left.add(PLACEMENT)
        assert made.works_on(PLACEMENT)

    asyncio.run(main())


async def _wait(event: asyncio.Event) -> None:
    await event.wait()


def fields() -> dict[str, object]:
    return seal.placement_fields(
        placement_id=PLACEMENT, operation_id=OPERATION, session_id=SESSION, source=SOURCE, target=OWN
    )


def order_record(data: bytes, key: bytes, *, signer: Ed25519PrivateKey = SOURCE_SIG) -> tuple[bytes, dict[str, Any]]:
    workspace = {
        "bytes": len(data),
        "parts": -(-len(data) // seal.PART_BYTES),
        "sha256": b64u_encode(hashlib.sha256(data).digest()),
    }
    body = {
        "command": "pytest -q",
        "cpus": 1,
        "cwd": "/workspace",
        "digest": "d",
        "key": b64u_encode(key),
        "kind": "unit",
        "task_id": TASK,
        "timeout_seconds": 60,
        "vault": [],
        "workspace": workspace,
    }
    sealed = seal.seal_order(OWN_KEM.public_key().public_bytes_raw(), fields(), body)
    return stream.sealed_record(stream.ORDER, sealed, seal.sign_order(signer, fields(), sealed)), workspace


def carry(made: Target) -> None:
    asyncio.run(made.carry(ORDER))


@pytest.mark.usefixtures("quick")
def test_a_hub_that_is_away_or_busy_is_asked_again_and_a_refusal_means_the_attempt_is_gone(tmp_path: Path) -> None:
    hub = Hub(
        [HubTransportError("unreachable"), HubRefusal(503, "busy"), HubRefusal(429, "slow"), HubRefusal(404, "x")]
    )
    made, _logs = make(tmp_path, hub)
    assert asyncio.run(made._report(PLACEMENT, "alive")) == {"state": "gone", "go": False}
    assert hub.events == ["alive"] * 4


@pytest.mark.usefixtures("quick")
def test_a_hub_away_for_ten_reports_leaves_the_attempt_unknown(tmp_path: Path) -> None:
    hub = Hub([HubTransportError("unreachable")])
    made, _logs = make(tmp_path, hub)
    assert asyncio.run(made._report(PLACEMENT, "alive")) == {"state": "unknown", "go": False}
    assert len(hub.events) == 10


def test_a_vm_that_does_not_fit_is_refused_with_a_reason_the_hub_records(tmp_path: Path) -> None:
    hub = Hub([{"state": "refused"}])
    runs = Runs(tmp_path, refuse=OperationFailed("workvm-unavailable!"))
    made, _logs = make(tmp_path, hub, runs=runs)
    carry(made)
    assert hub.events == ["refused"]
    assert runs.deleted == []


@pytest.mark.parametrize(("code", "reason"), [("disk_full", "disk_full"), ("4xx", "refused"), ("", "refused")])
def test_a_refusal_code_becomes_a_recordable_reason(code: str, reason: str) -> None:
    assert target._reason(code) == reason


def test_an_unexpected_error_of_an_attempt_is_logged_and_the_attempt_forgotten(tmp_path: Path) -> None:
    made, logs = make(tmp_path, Hub([{}]), runs=Runs(tmp_path, refuse=RuntimeError("boom")))
    made.stops[PLACEMENT] = "withdrawn"
    carry(made)
    assert logs == [f"runner.runplace target_failed placement_id={PLACEMENT} error=RuntimeError"]
    assert made.stops == {}


@pytest.mark.parametrize("state", ["cancelled", "running"])
def test_an_attempt_the_hub_no_longer_holds_after_the_admission_deletes_the_vm(tmp_path: Path, state: str) -> None:
    """Only `accepted` lets the target go on: an attempt that ended meanwhile, or one that runs under an earlier daemon
    of this device (a restart), gets nothing transferred and nothing started, and its new VM goes."""
    hub = Hub([{"state": state}])
    runs = Runs(tmp_path)
    made, _logs = make(tmp_path, hub, runs=runs)
    carry(made)
    assert (hub.events, runs.deleted) == (["accepted"], ["run_ended"])


def test_without_the_hubs_go_nothing_runs(tmp_path: Path) -> None:
    hub = Hub([{"state": "accepted"}, {"state": "ended", "go": False}])
    runs = Runs(tmp_path)
    made, logs = make(tmp_path, hub, runs=runs)

    async def received(order: Any, exported: Path) -> dict[str, object]:
        return {"kind": "unit"}

    async def never(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("the job must not run")

    made._receive = received  # type: ignore[method-assign]
    made._run = never  # type: ignore[method-assign]
    carry(made)
    assert hub.events == ["accepted", "started"]
    assert logs == [f"runner.runplace not_started placement_id={PLACEMENT} state=ended"]
    assert runs.deleted == ["run_ended"]


def test_a_key_the_hub_refuses_for_another_one_is_told_apart_from_an_attempt_that_is_gone(tmp_path: Path) -> None:
    made, _logs = make(tmp_path, Hub([HubRefusal(409, "id_conflict")]))
    answer = asyncio.run(made._report(PLACEMENT, "alive", run_key="A" * 43))
    assert answer == {"state": "run_key_taken", "go": False}
    assert asyncio.run(made._report(PLACEMENT, "alive")) == {"state": "gone", "go": False}
    made, _logs = make(tmp_path, Hub([HubRefusal(404, "not_found")]))
    assert asyncio.run(made._report(PLACEMENT, "alive", run_key="A" * 43)) == {"state": "gone", "go": False}


def test_a_result_for_a_source_without_verified_keys_is_not_sealed(tmp_path: Path) -> None:
    hub = Hub([{"state": "accepted"}, {"state": "running", "go": True}, {"state": "ended"}])
    made, logs = make(tmp_path, hub)

    async def received(order: Any, exported: Path) -> dict[str, object]:
        return {"kind": "unit"}

    async def ran(*_args: Any, **_kwargs: Any) -> target.Kept | None:
        made.peer_keys = lambda _device, _org: None  # the source's keys are gone from the log meanwhile
        return await made._sealed(ORDER, {"state": "passed"})

    made._receive = received  # type: ignore[method-assign]
    made._run = ran  # type: ignore[method-assign]
    carry(made)
    assert hub.events == ["accepted", "started", "ended"]
    assert logs == [f"runner.runplace source_unverified placement_id={PLACEMENT}"]
    assert made.kept == set()


@pytest.mark.parametrize("state", ["cancelled", "lost", "ended", "refused", "gone"])
def test_the_lease_report_stops_an_attempt_the_hub_ended(tmp_path: Path, state: str) -> None:
    hub = Hub([{"state": "running"}, {"state": state}])
    made, _logs = make(tmp_path, hub, report_seconds=0.0)

    async def body() -> None:
        alive = asyncio.ensure_future(made._alive(PLACEMENT))
        while PLACEMENT not in made.stops:
            await asyncio.sleep(0)
        alive.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await alive

    asyncio.run(body())
    assert made.stops == {PLACEMENT: state}
    assert hub.events[:2] == ["alive", "alive"]


def test_an_order_from_an_unverified_source_is_not_received(tmp_path: Path) -> None:
    made, _logs = make(tmp_path, Hub([{}]), keys=None)
    assert asyncio.run(made._receive(ORDER, tmp_path / "export.tar")) is None


def until_stopped(made: Target, *sockets: Socket) -> Any:
    """A connect that opens the next socket, and once they are all used ends the attempt as the hub's lease report
    does (`stops`), so a target that keeps joining stops exactly when the hub ends the attempt."""
    queue = list(sockets)

    def connect(placement: str, phase: str, role: str) -> Any:
        @contextlib.asynccontextmanager
        async def opened() -> AsyncIterator[Socket]:
            if not queue:
                made.stops[PLACEMENT] = "lost"
                raise stream.StreamBroken("not_found")
            yield queue.pop(0)

        return opened()

    return connect


def test_a_workspace_stream_without_an_order_is_joined_again_until_the_hub_ends_the_attempt(tmp_path: Path) -> None:
    """The target keeps joining while the hub keeps the attempt; the hub's transfer window ends it (the lease report
    then answers `lost`), so no time of the device decides how long it waits."""
    made, logs = make(tmp_path, Hub([{}]))
    made.connect = until_stopped(made, *[Socket([stream.DONE]) for _ in range(7)])
    assert asyncio.run(made._receive(ORDER, tmp_path / "export.tar")) is None
    assert logs[0] == f"runner.runplace receive_broken placement_id={PLACEMENT} cause=record_invalid"
    assert len(logs) == 8  # seven broken tries and the one the ended attempt refused
    assert made.stops == {PLACEMENT: "lost"}


def test_an_order_for_another_task_or_size_than_the_hubs_is_refused(tmp_path: Path) -> None:
    """The order the source signed names the task and the cores; the target bills the VM by the hub's order, so a
    difference refuses the order and nothing runs."""
    for change in ({"task_id": OPERATION}, {"cpus": 2}):
        record, _workspace = order_record(b"data", seal.new_key())
        socket = Socket([record])
        made, logs = make(tmp_path, Hub([{}]), connect=streams(socket))
        assert asyncio.run(made._receive({**ORDER, **change}, tmp_path / "export.tar")) is None
        assert socket.sent == [stream.REFUSED + b"order_mismatch"]
        assert logs == [f"runner.runplace order_refused placement_id={PLACEMENT} code=order_mismatch"]


@pytest.mark.usefixtures("quick")
@pytest.mark.parametrize(
    ("event", "extra", "answer"),
    [
        ("started", {"token": "a" * 32}, {"state": "running", "go": True}),
        ("accepted", {}, {"state": "accepted", "go": False}),
    ],
)
def test_the_reports_that_decide_an_attempt_are_asked_until_the_hub_answers(
    tmp_path: Path, event: str, extra: dict[str, str], answer: dict[str, object]
) -> None:
    """A longer absence of the hub never ends an attempt by a count of this device (rule E-76): `started` is asked
    again with the same token until the hub answers, so a lost answer never ends a run the hub already started, and
    `accepted` likewise, so the hub's lease decides when an accepted attempt ends."""
    assert event in target.UNTIL_ANSWERED
    hub = Hub([HubTransportError("unreachable")] * (target.REPORT_TRIES + 5) + [answer])
    made, _logs = make(tmp_path, hub)
    assert asyncio.run(made._report(PLACEMENT, event, **extra)) == answer
    assert hub.events == [event] * (target.REPORT_TRIES + 6)


@pytest.mark.usefixtures("quick")
@pytest.mark.parametrize(("event", "extra"), [("accepted", {}), ("started", {"token": "a" * 32})])
def test_a_withdrawn_attempt_stops_asking_a_hub_that_does_not_answer(
    tmp_path: Path, event: str, extra: dict[str, str]
) -> None:
    """The hub's desired state no longer lists the attempt (`follow` stopped it) while the hub does not answer: the
    target asks once more and then stops, so it frees its VM instead of holding it for the whole outage; nothing
    started without a `go`."""
    hub = Hub([HubTransportError("unreachable")] * (target.REPORT_TRIES + 5))
    made, _logs = make(tmp_path, hub)
    made.stops[PLACEMENT] = "withdrawn"
    assert asyncio.run(made._report(PLACEMENT, event, **extra)) == {"state": "withdrawn", "go": False}
    assert hub.events == [event]


def test_an_order_signed_by_another_device_is_refused(tmp_path: Path) -> None:
    record, _workspace = order_record(b"data", seal.new_key(), signer=Ed25519PrivateKey.generate())
    socket = Socket([record])
    made, logs = make(tmp_path, Hub([{}]), connect=streams(socket))
    assert asyncio.run(made._receive(ORDER, tmp_path / "export.tar")) is None
    assert socket.sent == [stream.REFUSED + b"signature_invalid"]
    assert logs == [f"runner.runplace order_refused placement_id={PLACEMENT} code=signature_invalid"]


def test_a_part_of_another_form_breaks_the_stream(tmp_path: Path) -> None:
    record, _workspace = order_record(b"data", seal.new_key())
    made, logs = make(tmp_path, Hub([{}]))
    made.connect = until_stopped(made, Socket([record, stream.STORED]))
    assert asyncio.run(made._receive(ORDER, tmp_path / "export.tar")) is None
    assert logs[0] == f"runner.runplace receive_broken placement_id={PLACEMENT} cause=record_invalid"


def test_a_part_that_does_not_open_is_refused(tmp_path: Path) -> None:
    record, _workspace = order_record(b"data", seal.new_key())
    socket = Socket([record, stream.part_record(0, b"\x00" * 64)])
    made, _logs = make(tmp_path, Hub([{}]), connect=streams(socket))
    assert asyncio.run(made._receive(ORDER, tmp_path / "export.tar")) is None
    assert socket.sent[0][:1] == stream.REFUSED


def test_a_transfer_that_ends_before_its_last_part_is_refused(tmp_path: Path) -> None:
    record, _workspace = order_record(b"data", seal.new_key())
    socket = Socket([record, stream.DONE])
    made, _logs = make(tmp_path, Hub([{}]), connect=streams(socket))
    assert asyncio.run(made._receive(ORDER, tmp_path / "export.tar")) is None
    assert socket.sent == [stream.REFUSED + b"header_invalid"]


def ticking(made: Target) -> None:
    """The store's clock moves a minute at every read (the offers in between take their time)."""
    moments = iter(NOW + timedelta(minutes=minute) for minute in range(10_000))
    made.runs.store.now = lambda: next(moments)


def test_a_result_nobody_takes_is_offered_until_the_hubs_time_passed_and_then_dropped(tmp_path: Path) -> None:
    """The hub keeps the result open until `keep_until` (its answer to `ended`); the target keeps its copy that long and
    no longer - the hub's time, not the device's."""
    sockets = [Socket([stream.STORED]), Socket([], fail_send=ConnectionError("gone"))]
    made, logs = make(tmp_path, Hub([{}]), connect=streams(*sockets))
    ticking(made)
    made.kept.add(PLACEMENT)
    until = {"state": "ended", "go": False, "keep_until": (NOW + timedelta(minutes=3)).isoformat()}
    asyncio.run(made._offer(PLACEMENT, b"sealed", "sig", outcome="passed", answer=until))
    assert logs == [f"runner.runplace result_expired placement_id={PLACEMENT}"]
    assert made.kept == set()
    assert made.runs.store.db.statements == ["UPDATE", "UPDATE", "DELETE"]  # the hub's time, its end, the row


@pytest.mark.parametrize("state", ["cancelled", "lost", "refused", "gone"])
def test_a_result_the_hub_gave_up_is_dropped_without_another_offer(tmp_path: Path, state: str) -> None:
    """An attempt the hub ended otherwise or no longer knows admits no result: the copy goes at once, no stream is
    opened for it."""
    made, logs = make(tmp_path, Hub([{}]), connect=streams())
    made.kept.add(PLACEMENT)
    asyncio.run(made._offer(PLACEMENT, b"sealed", "sig", outcome="passed", answer={"state": state, "go": False}))
    assert logs == [f"runner.runplace result_dropped placement_id={PLACEMENT} state={state}"]
    assert made.kept == set()
    assert made.runs.store.db.statements == ["UPDATE", "DELETE"]


def test_an_end_without_the_hubs_time_is_reported_again_and_never_offered_on_a_default(tmp_path: Path) -> None:
    """An answer `ended` without `keep_until`: the device applies no time of its own (ADR-820 section 4); it reports
    again until the hub gives the time, and only then offers."""
    later = (NOW + timedelta(hours=1)).isoformat()
    hub = Hub([{"state": "ended", "go": False}, {"state": "ended", "go": False, "keep_until": later}])
    made, logs = make(tmp_path, hub, connect=streams(Socket([stream.TAKEN])))
    made.kept.add(PLACEMENT)
    asyncio.run(made._offer(PLACEMENT, b"sealed", "sig", outcome="passed", answer={"state": "ended", "go": False}))
    assert hub.events == ["ended", "ended"]
    assert logs[0] == f"runner.runplace decision_missing keep_until placement_id={PLACEMENT}"
    assert made.kept == set()


def test_the_cancel_watch_stops_the_job_once_its_attempt_ended() -> None:
    active = SimpleNamespace(cancel=None)
    stops: dict[str, str] = {}

    async def body() -> None:
        watch = asyncio.ensure_future(target._watch(stops, PLACEMENT, active, 0.0))
        await asyncio.sleep(0)
        stops[PLACEMENT] = "withdrawn"
        await asyncio.wait_for(watch, 5)

    asyncio.run(body())
    assert active.cancel == "cancelled"


def test_the_cancel_watch_ends_with_a_job_cancelled_otherwise() -> None:
    active = SimpleNamespace(cancel="timeout")
    asyncio.run(target._watch({PLACEMENT: "withdrawn"}, PLACEMENT, active, 0.0))
    assert active.cancel == "timeout"


def test_a_restarted_target_never_starts_an_attempt_again_that_runs(tmp_path: Path) -> None:
    """After a restart of the daemon the hub may still list an attempt `running` whose job this device does not know
    (no record): the target never carries it again - no VM, no report - so the lease ends it `lost` and the run never
    starts twice; an attempt still `placed` or `accepted` is carried as usual (nothing of it ran)."""
    made, _logs = make(tmp_path, Hub([{"state": "cancelled"}]))
    made.runs.placed_known.set()
    made.runs.placed_news.set()

    async def body() -> list[str]:
        made.resumed = asyncio.get_running_loop().create_future()  # no kept results in this scene
        made.resumed.set_result(None)
        made.follow([{**ORDER, "state": "running"}])
        other = {**ORDER, "placement_id": OWN, "state": "accepted"}
        made.follow([{**ORDER, "state": "running"}, other])
        names = sorted(made.tasks)
        for task in made.tasks.values():
            with contextlib.suppress(Exception):
                await task
        return names

    assert asyncio.run(body()) == [OWN]


@pytest.mark.parametrize("taken", [False, True])
def test_a_result_of_this_daemon_is_never_taken_for_one_of_the_daemon_before(tmp_path: Path, taken: bool) -> None:
    """A run ends and keeps its result while the results of the daemon before cannot be read: once they can, its own
    task goes on offering it. Red before: a second one offered it as well, in place of the first in `tasks`. `taken`:
    its source took it while the list that still names it was on its way."""
    made, _logs = make(tmp_path, Hub([]))
    offered: list[str] = []

    async def body() -> None:
        own = made.tasks[OWN] = asyncio.ensure_future(asyncio.sleep(0))
        reads = 0

        async def results() -> list[Any]:
            nonlocal reads
            reads += 1
            if reads == 1:
                await made._keep({**ORDER, "placement_id": OWN}, b"", "", "passed")  # its run ends now
                raise OSError("away")
            if taken:
                await made._drop(OWN)
            return [(placement, b"", "", "passed", False) for placement in (OWN, PLACEMENT)]

        async def offers(placement: str, sealed: bytes, sig: str, outcome: str) -> None:
            offered.append(placement)

        made._kept_results, made._resumed = results, offers  # type: ignore[method-assign]
        made.resumed = asyncio.ensure_future(made.resume())
        await made.resumed
        await asyncio.gather(*made.tasks.values())
        assert (made.tasks[OWN], made.before) == (own, {PLACEMENT})
        await made._keep({**ORDER, "placement_id": SOURCE}, b"", "", "passed")  # no later run is remembered either
        made.kept.remove(SOURCE)
        assert made.own == set()
        assert made.kept == ({PLACEMENT} if taken else {OWN, PLACEMENT})

    asyncio.run(body())
    assert offered == [PLACEMENT]


def test_a_result_is_offered_also_when_the_hubs_time_cannot_be_kept(tmp_path: Path) -> None:
    """Red before: a store that did not answer at that moment ended the attempt's task before its first offer, and the
    source never got the result of a run that had ended well."""
    later = (NOW + timedelta(hours=1)).isoformat()
    socket = Socket([stream.TAKEN])
    made, logs = make(tmp_path, Hub([{}]), connect=streams(socket))
    keeps, failures = made._until, [OSError("away")]

    async def fails(placement: str, keep_until: datetime) -> None:
        if failures:
            raise failures.pop()
        await keeps(placement, keep_until)

    made._until = fails  # type: ignore[method-assign]
    made.kept.add(PLACEMENT)
    answer = {"state": "ended", "go": False, "keep_until": later}
    asyncio.run(made._offer(PLACEMENT, b"sealed", "sig", outcome="passed", answer=answer))
    assert len(socket.sent) == 1
    assert logs == [f"runner.runplace time_unkept placement_id={PLACEMENT} error=OSError"]
    assert made.kept == set()


def test_an_attempt_whose_carry_ended_is_never_carried_again_while_the_hub_lists_it(tmp_path: Path) -> None:
    """Review 2 of #1776: a carry that ended while the hub still lists its attempt `running` (it failed after the hub's
    `go`, or the lifetime cut its setup after the start already counted) is never taken up again with a new VM - not
    on any later pass while the hub lists it; the hub's lease ends it `lost`. Once the hub no longer lists it, nothing
    of it stays (`carried`)."""
    made, _logs = make(tmp_path, Hub([{"state": "running"}]))
    carries: list[str] = []

    async def carry(order: Mapping[str, Any]) -> None:
        carries.append(str(order["placement_id"]))

    made.carry = carry  # type: ignore[method-assign]

    async def body() -> None:
        made.resumed = asyncio.get_running_loop().create_future()  # no kept results in this scene
        made.resumed.set_result(None)
        made.follow([{**ORDER, "state": "accepted"}])  # carried once
        await asyncio.sleep(0)
        for _ in range(6):  # the carry ended; the hub still lists the attempt, now `running`
            made.follow([{**ORDER, "state": "running"}])
            await asyncio.sleep(0)
        assert made.carried == {PLACEMENT}
        made.follow([])  # the lease ended it: the hub no longer lists it
        assert made.carried == set()

    asyncio.run(body())
    assert carries == [PLACEMENT]


def test_an_end_the_hub_did_not_confirm_is_reported_again_before_each_offer(tmp_path: Path) -> None:
    """The hub was away when the target reported `ended`: the report goes again before every offer of the
    result until the hub answers it, so the source learns the end and takes the result instead of `vm_lost`."""
    later = (NOW + timedelta(hours=1)).isoformat()
    hub = Hub([{"state": "unknown", "go": False}, {"state": "ended", "go": False, "keep_until": later}])
    sockets = [Socket([stream.STORED]), Socket([stream.STORED]), Socket([stream.TAKEN])]
    made, _logs = make(tmp_path, hub, connect=streams(*sockets))
    made.kept.add(PLACEMENT)
    asyncio.run(made._offer(PLACEMENT, b"sealed", "sig", outcome="passed", answer={"state": "unknown"}))
    assert hub.events == ["ended", "ended"]
    assert made.kept == set()


def test_a_lifetime_policy_the_runner_cannot_apply_refuses_the_attempt_before_any_vm(tmp_path: Path) -> None:
    """ADR-1849 on the target, which holds a placed run's VM: a malformed lifetime of the hub refuses the attempt
    visibly (`decision_missing`), never runs it with a bound of the device's own or without one, and obtains no VM;
    the hub gives the run to another device."""
    from agent_runner.workvm import lifetime  # noqa: PLC0415

    hub = Hub([{"state": "refused"}])
    obtained: list[str] = []
    runs = Runs(tmp_path, policy=lifetime.PolicyMissing("no object"))
    real = runs.workvms.obtain

    async def obtain(holder: Any, **kwargs: Any) -> Any:
        obtained.append("vm")
        return await real(holder, **kwargs)

    runs.workvms.obtain = obtain
    made, logs = make(tmp_path, hub, runs=runs)
    carry(made)
    assert hub.events == ["refused"]
    assert hub.bodies[-1]["reason"] == "decision_missing"
    assert obtained == []
    assert any("cause=decision_missing" in line for line in logs)


class Host:
    """The host's monotonic clock of a lifetime test: each read moves it `step` seconds, so `lifetime.bounded` reaches
    `work_until` within a few reads whatever the work does; its wait between two reads is one turn of the loop."""

    def __init__(self, step: float = 20.0) -> None:
        self.now = 0.0
        self.step = step

    def __call__(self) -> float:
        self.now += self.step
        return self.now

    @staticmethod
    async def tick(_seconds: float) -> None:
        await asyncio.sleep(0)


def short_life() -> Any:
    """A lifetime of 180 s with windows of 60 s: one minute for setup and job (`lifetime.Policy`)."""
    from agent_runner.workvm.lifetime import Policy  # noqa: PLC0415

    return Policy(limit=180, finalize=60, teardown=60)


def test_a_transfer_that_outlives_the_lifetime_gives_the_attempt_up_and_the_vm_goes(tmp_path: Path) -> None:
    """ADR-1849 on the target: from the VM's allocation the transfer of the workspace is setup, and setup ends by
    `work_until` - a stream that never delivers does not keep the VM. The attempt is given up `lifetime` before
    anything ran (no `started`), and the VM is deleted at once - before the report, which a hub that is away would
    keep waiting for."""
    hub = Hub([{"state": "accepted"}, {"state": "refused"}])
    runs = Runs(tmp_path, policy=short_life())
    host = Host()
    runs.clock = host
    runs.tick = Host.tick
    delete = runs.workvms.delete

    async def deleted_first(vm: Any, *, reason: str) -> None:
        hub.events.append("delete")
        await delete(vm, reason=reason)

    runs.workvms.delete = deleted_first

    def hanging(placement: str, phase: str, role: str) -> Any:
        @contextlib.asynccontextmanager
        async def opened() -> AsyncIterator[Socket]:
            await asyncio.Event().wait()  # the source never comes
            yield Socket([])

        return opened()

    made, logs = make(tmp_path, hub, runs=runs, connect=hanging)
    carry(made)
    assert [event for event in hub.events if event != "alive"] == ["accepted", "delete", "refused"]
    assert hub.bodies[-1]["reason"] == "lifetime"
    assert runs.deleted == ["run_ended"]
    assert any("lifetime_reached" in line and "phase=setup" in line for line in logs)


def test_a_job_that_outlives_the_lifetime_ends_timed_out_and_names_the_lifetime(tmp_path: Path) -> None:
    """ADR-1849 on the target, the job's phase: a job that is still running at `work_until` is ended by the host, the
    run is `timed_out` with the reason `lifetime`, its guest is not asked again (`unanswered`), and the result the
    target seals names the lifetime it reached (`TestRuns.conclude` with the lifetime)."""
    from agent_runner.workvm import lifetime  # noqa: PLC0415

    runs = Runs(tmp_path)
    host = Host()
    runs.clock = host
    runs.tick = Host.tick
    runs.spool_keep = 1024
    seen: dict[str, Any] = {}

    async def execute_job(vm: Any, holder: Any, **kwargs: Any) -> None:
        seen["life"] = kwargs["life"]
        await asyncio.Event().wait()  # a guest that never answers

    async def conclude(vm: Any, run: Any, outcome: Any, life: Any = None) -> dict[str, Any]:
        seen["outcome"] = (outcome.state, outcome.reason, outcome.unanswered)
        return {
            "run_id": run.run_id,
            "state": str(outcome.state),
            "reason": outcome.reason,
            "lifetime": life.body(reached=outcome.reason == lifetime.REASON, cleanup="deleted"),
        }

    runs._execute_job = execute_job
    runs.conclude = conclude
    made, logs = make(tmp_path, Hub([{"state": "running"}]), runs=runs)
    life = lifetime.lifetime_for(short_life(), None, now=host(), wall=NOW)
    opened = {
        "kind": "unit",
        "command": "forever",
        "cwd": "/workspace",
        "cpus": 1,
        "timeout_seconds": 3600,
        "vault": [],
    }
    exported = tmp_path / "scratch" / "export.tar"
    exported.parent.mkdir()
    holder = made._holder(ORDER)

    async def sealed(_order: Any, result: Mapping[str, Any]) -> None:
        seen["result"] = result

    made._sealed = sealed  # type: ignore[method-assign, assignment]
    asyncio.run(made._run(SimpleNamespace(id="vm-1"), holder, ORDER, opened, exported=exported, ready_ms=0, life=life))
    result = seen["result"]
    assert seen["life"] is life
    assert seen["outcome"] == ("timed_out", "lifetime", True)
    assert (result["state"], result["reason"]) == ("timed_out", "lifetime")
    assert result["lifetime"]["reached"] is True
    assert "run_id" not in result
    assert any("lifetime_reached" in line for line in logs)


def test_the_lease_is_reported_while_the_vm_starts_and_stops_with_a_refusal(tmp_path: Path) -> None:
    """A cold start may take longer than a lease: the target reports `alive` from the first moment,
    also before its VM is there, and stops reporting once the VM is refused."""
    hub = Hub([{"state": "placed"}])
    runs = Runs(tmp_path)

    async def obtain(holder: Any, **_kwargs: Any) -> Any:
        while "alive" not in hub.events:  # the VM takes its time; the lease goes on meanwhile
            await asyncio.sleep(0)
        raise OperationFailed("workvm-unavailable!")

    runs.workvms.obtain = obtain
    made, _logs = make(tmp_path, hub, runs=runs, report_seconds=0.0)
    carry(made)
    assert hub.events[0] == "alive"
    assert hub.events[-1] == "refused"
    assert all(event == "alive" for event in hub.events[:-1])


def test_the_kept_files_follow_the_result_until_taken_and_go_with_it(tmp_path: Path) -> None:
    """ADR-2488: the sealed parts are offered after the result, again on every offer, and dropped once taken."""
    root = resultfiles.directory(tmp_path / "tmp")
    root.mkdir()
    parts = root / f"{PLACEMENT}.{TASK}.parts"
    parts.write_bytes(b"x" * seal.PART_CT_BYTES + b"rest")
    broken, taken = Socket([]), Socket([stream.TAKEN])
    made, _logs = make(tmp_path, Hub([{}]), connect=streams(broken, taken))
    made.scratch = tmp_path / "tmp"
    made.kept.add(PLACEMENT)
    until = {"state": "ended", "go": False, "keep_until": (NOW + timedelta(minutes=3)).isoformat()}
    asyncio.run(made._offer(PLACEMENT, b"sealed", "sig", outcome="passed", answer=until))
    for socket in (broken, taken):
        assert [bytes(record)[:1] for record in socket.sent] == [  # type: ignore[arg-type]
            stream.RESULT,
            stream.PART,
            stream.PART,
            stream.DONE,
        ]
    assert not parts.exists()


def test_a_start_removes_the_files_of_results_it_no_longer_keeps(tmp_path: Path) -> None:
    kept, gone = (tmp_path / f"{placement}.{TASK}.parts" for placement in (PLACEMENT, OPERATION))
    for path in (kept, gone):
        path.write_bytes(b"x")
    target._sweep_parts(tmp_path, {PLACEMENT}.__contains__)
    assert (kept.exists(), gone.exists()) == (True, False)


def test_the_removal_of_left_files_spares_those_of_a_run_that_ends_meanwhile(tmp_path: Path) -> None:
    """A new run has sealed its files but not kept its result yet while the files of before are removed: only that it is
    carried (`Target.tasks`) says that they are needed."""
    archive = tmp_path / "files.tar"
    with sealfile.open_write(archive) as out:
        out.write(b"archive")
    made, _logs = make(tmp_path, Hub([{}]))
    made.scratch = tmp_path / "tmp"
    root = resultfiles.directory(made.scratch)
    root.mkdir(parents=True)
    (root / f"{OPERATION}.{TASK}.parts").write_bytes(b"x")
    result: dict[str, Any] = {}

    async def body() -> None:
        sealed, swept = asyncio.Event(), asyncio.Event()

        async def carry(order: Mapping[str, Any]) -> None:
            await made._seal_files(order, archive, result)
            sealed.set()
            await swept.wait()

        made.carry = carry  # type: ignore[method-assign]
        made.resumed = asyncio.get_running_loop().create_future()  # no kept results in this scene
        made.resumed.set_result(None)
        made.follow([{**ORDER, "state": "accepted"}])
        await sealed.wait()
        made.runs.placed_known.set()
        made.runs.placed_news.set()
        assert made.taking is not None
        await made.taking
        assert made.sweeping is not None
        await made.sweeping
        assert made.kept == set()
        swept.set()
        await made.tasks[PLACEMENT]

    asyncio.run(body())
    assert "files_transfer" in result
    assert [path.name for path in root.iterdir()] == [f"{PLACEMENT}.{TASK}.parts"]


def test_an_archive_that_does_not_open_leaves_no_parts(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    archive = tmp_path / "files.tar"
    with sealfile.open_write(archive) as out:
        out.write(b"archive")

    def broken(*_args: Any) -> bytes:
        raise CryptoError("size_exceeded")

    monkeypatch.setattr(seal, "seal_part", broken)
    made, logs = make(tmp_path, Hub([{}]))
    made.scratch = tmp_path / "tmp"
    result: dict[str, Any] = {}
    asyncio.run(made._seal_files(ORDER, archive, result))
    assert result == {}
    assert logs == [f"runner.runplace files_failed placement_id={PLACEMENT} error=CryptoError"]
    assert list(resultfiles.directory(made.scratch).iterdir()) == []
