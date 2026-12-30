"""The target's reconcile step of a placed CI check through its real path (ML-20, `agent_runner.ci.placed.device_step`,
step 77), like the tests of `central_build.device_step`: no desired state, no list, no work VMs or service, the first
order, a later pass and a list the hub no longer sends (Review 2 pass 2, defects 3 and 5); `state_of`, `keys_of`,
`_no_audit` and `_line`; and the bound of the sealed result with the logged refusal of a report (defect 2). No
database, no VM: the carrier of a check (`placed.carry`) and the extension points are replaced at their seams."""

from __future__ import annotations

import asyncio
import contextlib
import io
from collections.abc import AsyncIterator, Mapping
from types import SimpleNamespace
from typing import Any, cast

import pytest

from agent_runner.ci import placed
from agent_runner.ci.area import Area
from agent_runner.credentials import cache
from agent_runner.reconcile.engine import Run
from agent_runner.sessions import service as sessions_service
from agent_runner.sync.http import HubRefusal
from agent_runner.workvm import service as workvm_service

WG = "01a2a049-0000-7000-8000-0000000000a1"
WG_KEY = bytes(range(32, 64))
KEY = "example-org/example-repo#7@" + "a" * 40 + "/unit"
NONCE = "0f" * 16


def order(ident: str = "p1", state: str = "placed") -> dict[str, Any]:
    ticket = placed.ticket_of(KEY, NONCE)
    body = {"key": KEY, "nonce": NONCE, "owner": {"wg_id": WG}, "url": "https://codeload.github.com/x"}
    return {
        "id": ident,
        "wg_id": WG,
        "epoch": 1,
        "ticket": ticket,
        "cpus": 2,
        "state": state,
        "cancel": None,
        "order_sealed": placed.seal(WG_KEY, 1, body, kind=placed.ORDER, wg_id=WG, ref=ticket),
    }


class Hub:
    """The hub client of the device (`cache._sync(context).client`): every report recorded; `refuse` answers each
    report with that refusal instead."""

    def __init__(self, refuse: HubRefusal | None = None) -> None:
        self.reports: list[dict[str, Any]] = []
        self.refuse = refuse

    async def request(self, method: str, target: str, body: object | None = None) -> dict[str, object]:
        await asyncio.sleep(0)
        assert (method, target) == ("POST", placed.REPORT)
        assert isinstance(body, dict)
        self.reports.append(dict(body))
        if self.refuse is not None:
            raise self.refuse
        return {"state": "ended", "cancel": None, "claimed": False}


async def _keys(wg_id: str, epoch: int | None) -> tuple[int, bytes] | None:
    assert wg_id == WG
    return (epoch or 1), WG_KEY


class Context:
    """The daemon's context as the step reads it: its log."""

    def __init__(self) -> None:
        self.log = io.StringIO()


@pytest.fixture
def hub(monkeypatch: pytest.MonkeyPatch) -> Hub:
    found = Hub()
    monkeypatch.setattr(cache, "_sync", lambda context: SimpleNamespace(client=found))
    monkeypatch.setattr(placed, "_state", {})
    return found


def _devices(monkeypatch: pytest.MonkeyPatch, *, workvms: Any, service: Any) -> list[tuple[Any, ...]]:
    """The work VMs and the session service of the device; the calls of `keys_of`, which gives `_keys`."""
    made: list[tuple[Any, ...]] = []

    def keys_of(db: Any, storage_key: bytes) -> placed.Keys:
        made.append((db, storage_key))
        return _keys

    monkeypatch.setattr(workvm_service, "workvms_for", lambda context: workvms)
    monkeypatch.setattr(workvm_service, "kept_files", lambda context, found: None)
    monkeypatch.setattr(sessions_service, "service_for", lambda context: service)
    monkeypatch.setattr(placed, "keys_of", keys_of)
    return made


async def _pass(context: Context, desired: Mapping[str, Any] | None) -> None:
    await placed.device_step(cast(Run, SimpleNamespace(context=context, desired=desired)))
    await asyncio.sleep(0)


def test_without_a_desired_state_or_a_list_the_step_does_nothing(hub: Hub, monkeypatch: pytest.MonkeyPatch) -> None:
    """No desired state read yet, a desired state without the list (nothing kept) and a list that is no list: nothing
    starts, nothing is reported, no area is made."""
    made = _devices(monkeypatch, workvms=None, service=SimpleNamespace(env=SimpleNamespace(db="db", storage_key=b"s")))
    context = Context()

    async def passes() -> None:
        for desired in (None, {}, {"ci_place": False}, {"ci_placements": "p1"}):
            await _pass(context, desired)

    asyncio.run(passes())
    kept = placed.state_of(context)
    assert (kept.area, kept.keys, kept.tasks, kept.outcomes) == (None, None, {}, {})
    assert made == []
    assert hub.reports == []


@pytest.mark.parametrize("missing", ["workvms", "service"])
def test_a_device_without_work_vms_refuses_a_placed_check_so_the_next_device_gets_it(
    hub: Hub, monkeypatch: pytest.MonkeyPatch, missing: str
) -> None:
    """Every device announces the feature, so the hub may choose one that cannot run a check. It claims nothing and
    refuses the `placed` order; a `running` one may have run, so it is never given back to the hub this way."""
    parts = {"workvms": SimpleNamespace(), "service": SimpleNamespace(), missing: None}
    _devices(monkeypatch, workvms=parts["workvms"], service=parts["service"])
    context = Context()
    asyncio.run(_pass(context, {"ci_placements": [order("p1"), order("p2", state="running")]}))
    assert hub.reports == [{"id": "p1", "state": "refused"}]
    assert placed.state_of(context).area is None


@pytest.mark.parametrize("listed", [True, False])
def test_a_device_whose_work_vms_come_later_refuses_first_and_then_takes_its_checks_up(
    hub: Hub, monkeypatch: pytest.MonkeyPatch, listed: bool
) -> None:
    """Both halves of the step in one runner (#4531, #4528): without work VMs it refuses each `placed` order and takes
    nothing up; its first pass with them takes up what the runner before began, with or without a list, and then starts
    the orders."""
    taken: list[bool] = []
    carried: list[str] = []

    async def take_up(area: Area, *, placed: bool = False) -> list[Any]:
        del area
        taken.append(placed)
        return []

    async def carry(client: Any, keys: Any, item: Mapping[str, Any], kept: placed.TargetState) -> None:
        del client, keys, kept
        carried.append(str(item["id"]))

    monkeypatch.setattr(Area, "take_up", take_up)
    monkeypatch.setattr(placed, "carry", carry)
    context = Context()
    desired = {"ci_placements": [order()]} if listed else {}
    refused = [{"id": "p1", "state": "refused"}] if listed else []
    service = SimpleNamespace(env=SimpleNamespace(db="db", storage_key=b"s" * 32))

    async def passes() -> None:
        _devices(monkeypatch, workvms=None, service=service)
        await _pass(context, desired)
        assert (hub.reports, taken, carried) == (refused, [], [])
        _devices(monkeypatch, workvms=SimpleNamespace(), service=service)
        await _pass(context, desired)

    asyncio.run(passes())
    assert (hub.reports, taken, carried) == (refused, [True], ["p1"] if listed else [])


def test_the_first_order_makes_the_area_once_and_a_later_pass_starts_nothing_twice(
    hub: Hub, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The first order makes the area over the device's work VMs and its keys (`keys_of` of the session service's
    store) and starts the order's carrier with the device's hub client; a later pass keeps the area, the keys and the
    running carrier. The area's log lines go to the daemon's log (`_line`)."""
    workvms = SimpleNamespace(deps=SimpleNamespace(db="runner-db"))
    made = _devices(
        monkeypatch, workvms=workvms, service=SimpleNamespace(env=SimpleNamespace(db="db", storage_key=b"s" * 32))
    )
    carried: list[tuple[str, Any, Any]] = []

    async def carry(client: Any, keys: Any, item: Mapping[str, Any], kept: placed.TargetState) -> None:
        carried.append((str(item["id"]), client, keys))
        await asyncio.Event().wait()

    monkeypatch.setattr(placed, "carry", carry)
    context = Context()

    async def passes() -> placed.TargetState:
        await _pass(context, {"ci_placements": [order()], "ci_place": True})
        kept = placed.state_of(context)
        area = kept.area
        await _pass(context, {"ci_placements": [order()], "ci_place": True})
        assert kept.area is area
        kept.area.log("runner.ci placed_test placement=p1")
        for task in kept.tasks.values():
            task.cancel()
        await asyncio.gather(*kept.tasks.values(), return_exceptions=True)
        return kept

    kept = asyncio.run(passes())
    assert carried == [("p1", hub, _keys)]
    assert kept.keys is _keys
    assert made == [("db", b"s" * 32)]
    assert kept.area.workvms is workvms
    assert kept.area.enqueue_audit is placed._no_audit
    assert context.log.getvalue() == "runner.ci placed_test placement=p1\n"


@pytest.mark.parametrize("listed", [True, False])
def test_the_first_pass_attends_the_checks_the_runner_before_began(
    hub: Hub, monkeypatch: pytest.MonkeyPatch, listed: bool
) -> None:
    """A restart of the target: a check still listed is reported with its own result; one the hub lists no more, also
    when it sends no list at all, is stopped, forgotten and never reported. The checks are taken up once."""
    _devices(
        monkeypatch,
        workvms=SimpleNamespace(),
        service=SimpleNamespace(env=SimpleNamespace(db="db", storage_key=b"s" * 32)),
    )
    ended = {**placed.ERROR_RESULT, "state": "passed", "reason": None, "exit_code": 0}
    found = SimpleNamespace(**ended, check_id="ck-000000000001", order="p1", cancel=None, task=None)
    calls: list[tuple[str, Any]] = []

    async def take_up(area: Area, *, placed: bool = False) -> list[Any]:
        calls.append(("take_up", placed))
        return [found]

    async def cancel(area: Area, body: Mapping[str, Any]) -> Mapping[str, Any]:
        calls.append(("cancel", dict(body)))
        return {}

    async def forget(area: Area, check: Any) -> None:
        calls.append(("forget", check.check_id))

    for name, double in (("take_up", take_up), ("cancel", cancel), ("forget", forget)):
        monkeypatch.setattr(Area, name, double)
    context = Context()

    async def passes() -> placed.TargetState:
        await _pass(context, {"ci_placements": [order(state="running")]} if listed else {})
        kept = placed.state_of(context)
        await asyncio.gather(*kept.tasks.values())
        await _pass(context, {"ci_placements": []})
        return kept

    kept = asyncio.run(passes())
    if listed:
        assert calls == [("take_up", True), ("forget", "ck-000000000001")]  # forgotten once it is listed no more
        [report] = hub.reports
        assert _opened(report["result_sealed"]) == ended
    else:
        stop = {"check_id": "ck-000000000001", "reason": placed.STOPPED}
        assert calls == [("take_up", True), ("cancel", stop), ("forget", "ck-000000000001")]
        assert hub.reports == []
    assert (kept.tasks, kept.checks, kept.outcomes, kept.done, kept.resumed) == ({}, {}, {}, {}, {})
    assert kept.dropped == set()


def test_a_list_the_hub_no_longer_sends_stops_the_kept_checks_and_forgets_them(
    hub: Hub, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 2 pass 2, defect 3 (spec 16 section 18.1a step 4): with the switch off and no open placement on the
    device the hub omits `ci_placements`. While the device still keeps a check or an end, the missing list counts as
    empty: the check is stopped and forgotten, the kept end dropped and not sent again. A pass without a desired state
    changes nothing, and once nothing is kept a missing list is a pass without work."""
    _devices(
        monkeypatch,
        workvms=SimpleNamespace(deps=SimpleNamespace(db=None)),
        service=SimpleNamespace(env=SimpleNamespace(db="db", storage_key=b"s" * 32)),
    )
    stopped: list[str] = []

    async def carry(client: Any, keys: Any, item: Mapping[str, Any], kept: placed.TargetState) -> None:
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            stopped.append(str(item["id"]))
            raise

    monkeypatch.setattr(placed, "carry", carry)
    context = Context()

    async def passes() -> placed.TargetState:
        await _pass(context, {"ci_placements": [order()], "ci_place": False})
        kept = placed.state_of(context)
        kept.outcomes["p2"] = {"id": "p2", "state": "refused"}
        await _pass(context, None)  # no desired state: nothing stopped
        assert list(kept.tasks) == ["p1"]
        assert not kept.tasks["p1"].done()
        assert "p2" in kept.outcomes
        await _pass(context, {})  # the hub no longer sends the list
        assert kept.dropped == {"p1"}
        assert kept.outcomes == {}
        await _pass(context, {})  # the carrier ended: forgotten
        assert (kept.tasks, kept.checks, kept.dropped) == ({}, {}, set())
        await _pass(context, {})  # nothing kept: no work
        return kept

    kept = asyncio.run(passes())
    assert stopped == ["p1"]
    assert (kept.tasks, kept.outcomes) == ({}, {})
    assert hub.reports == []  # neither the dropped end nor anything of the stopped check


def test_state_of_keeps_one_state_per_context(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(placed, "_state", {})
    first, second = Context(), Context()
    assert placed.state_of(first) is placed.state_of(first)
    assert placed.state_of(first) is not placed.state_of(second)
    assert placed.state_of(first) == placed.TargetState()


def test_keys_of_reads_the_newest_key_or_the_key_of_an_epoch(monkeypatch: pytest.MonkeyPatch) -> None:
    """`keys_of`: the newest key of the workgroup with its epoch (`current_key`) for epoch None, else the key of that
    epoch (`load_scope_key`, scope `wg`), None when the device holds none; one connection of the store each."""
    from agent_runner.contexts import checkpoint  # noqa: PLC0415 - as the module under test imports it
    from agent_runner.orgs import keys as org_keys  # noqa: PLC0415

    calls: list[tuple[Any, ...]] = []

    async def current_key(conn: Any, storage_key: bytes, wg_id: str) -> tuple[int, bytes] | None:
        calls.append(("current", conn, storage_key, wg_id))
        return (3, b"k3") if wg_id == WG else None

    async def load_scope_key(conn: Any, storage_key: bytes, scope: str, scope_id: str, epoch: int) -> bytes | None:
        calls.append(("epoch", conn, storage_key, scope, scope_id, epoch))
        return b"k2" if epoch == 2 else None

    monkeypatch.setattr(checkpoint, "current_key", current_key)
    monkeypatch.setattr(org_keys, "load_scope_key", load_scope_key)

    class Db:
        @contextlib.asynccontextmanager
        async def connection(self) -> AsyncIterator[str]:
            yield "conn"

    keys = placed.keys_of(Db(), b"s" * 32)

    async def reads() -> list[Any]:
        return [await keys(WG, None), await keys("other", None), await keys(WG, 2), await keys(WG, 5)]

    assert asyncio.run(reads()) == [(3, b"k3"), None, (2, b"k2"), None]
    assert calls == [
        ("current", "conn", b"s" * 32, WG),
        ("current", "conn", b"s" * 32, "other"),
        ("epoch", "conn", b"s" * 32, "wg", WG, 2),
        ("epoch", "conn", b"s" * 32, "wg", WG, 5),
    ]


def test_a_placed_check_writes_no_audit_row_and_its_lines_go_to_the_daemon_s_log() -> None:
    assert asyncio.run(placed._no_audit({"action": "ci.job"})) is None
    context = Context()
    placed._line(context, "runner.ci placed placement=p1")
    placed._line(context, "runner.ci placed_ended placement=p1")
    assert context.log.getvalue() == "runner.ci placed placement=p1\nrunner.ci placed_ended placement=p1\n"


# -- the bound of the sealed result (Review 2 pass 2, defect 2) -------------------------------------------------------

RESULT = {**placed.ERROR_RESULT, "state": "failed", "reason": None, "exit_code": 1, "summary": {"failed": 1}}


def _opened(sealed: str) -> dict[str, Any]:
    value = placed.open_(WG_KEY, sealed, kind=placed.RESULT, wg_id=WG, ref="p1")
    assert isinstance(value, dict)
    return value


def test_the_result_bound_is_the_hub_s() -> None:
    from agent_hub.ciplace import store  # noqa: PLC0415 - the hub's side of the contract

    assert placed.RESULT_MAX == store.RESULT_MAX
    assert placed.UNSEALED == store.UNSEALED


def test_a_tail_of_8192_escape_bytes_is_cut_until_the_sealed_result_fits() -> None:
    """A failure tail of 8,192 ESC characters (what `failure_tail` keeps at most) takes six characters each in JSON
    (`\\u001b`), so the sealed result would exceed the hub's 32,768: the tail is cut from its start until it fits, as
    long as possible; the rest of the result stays as it was."""
    tail = "\x1b" * 8192
    whole = placed.seal(WG_KEY, 1, {**RESULT, "tail": tail}, kind=placed.RESULT, wg_id=WG, ref="p1")
    assert len(whole) > placed.RESULT_MAX
    sealed = placed.bounded(WG_KEY, 1, {**RESULT, "tail": tail}, wg_id=WG, ref="p1")
    assert len(sealed) <= placed.RESULT_MAX
    opened = _opened(sealed)
    assert {key: value for key, value in opened.items() if key != "tail"} == {
        key: value for key, value in RESULT.items() if key != "tail"
    }
    assert 0 < len(opened["tail"]) < 8192
    assert tail.endswith(opened["tail"])
    longer = placed.seal(
        WG_KEY, 1, {**RESULT, "tail": "\x1b" * (len(opened["tail"]) + 4)}, kind=placed.RESULT, wg_id=WG, ref="p1"
    )
    assert len(longer) > placed.RESULT_MAX  # a few characters more would not fit: as long as possible


def test_a_result_that_fits_is_sealed_as_it_is_and_one_too_large_without_its_tail_ends_error() -> None:
    fitting = {**RESULT, "tail": "E" * 8192}
    assert _opened(placed.bounded(WG_KEY, 1, fitting, wg_id=WG, ref="p1")) == fitting
    huge = {**RESULT, "summary": {"text": "\x1b" * 8192}, "tail": "x"}
    sealed = placed.bounded(WG_KEY, 1, huge, wg_id=WG, ref="p1")
    assert len(sealed) <= placed.RESULT_MAX
    assert _opened(sealed) == {**placed.ERROR_RESULT, "reason": placed.TOO_LARGE}


def test_a_report_the_hub_refuses_is_logged_and_the_sealed_end_is_bounded(monkeypatch: pytest.MonkeyPatch) -> None:
    """The end of a check with an 8,192-ESC tail is reported within the bound; a report the hub refuses (`400`) is
    logged with its status and code, and kept for the next pass."""
    hub = Hub(refuse=HubRefusal(400, "params_invalid"))
    logs: list[str] = []
    kept = placed.TargetState(area=SimpleNamespace(log=logs.append))
    asyncio.run(placed._ended(hub, _keys, order(), {**RESULT, "tail": "\x1b" * 8192}, kept))
    [report] = hub.reports
    assert report["state"] == "ended"
    assert len(report["result_sealed"]) <= placed.RESULT_MAX
    assert kept.outcomes == {"p1": report}
    assert logs == ["runner.ci placed_report_refused placement=p1 state=ended status=400 code=params_invalid"]
