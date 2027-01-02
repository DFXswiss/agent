"""The device's reader of the hub's decisions (ADR-820, rule E-76, work package WP-00; `agent_runner.decisions`) and its
reconcile step (`agent_runner.decisions.reconcile`): the device holds what the last verified device state named, keeps
it in its home, refuses what it was not named and holds no default of its own."""

from __future__ import annotations

import asyncio
import json
import stat
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from agent_hub.device import decisions as hub_decisions
from agent_runner import decisions
from agent_runner.config import Config
from agent_runner.decisions import reconcile
from agent_runner.doctor import cli as doctor_cli
from agent_runner.doctor import storage
from agent_runner.selfcheck import check
from agent_runner.vm.pool import DecidedVmSettings
from tests.platform.runner import decided

REPO_ROOT = Path(__file__).resolve().parents[3]


def section(leaves: dict[str, object]) -> dict[str, Any]:
    """The device state's form of dotted leaves."""
    out: dict[str, Any] = {}
    for name, value in leaves.items():
        group, _, key = name.partition(".")
        if key:
            out.setdefault(group, {})[key] = value
        else:
            out[group] = value
    return out


def test_the_device_reads_exactly_the_leaves_the_hub_sends_and_the_contract_declares() -> None:
    """One list of leaves on both sides: the hub's stored leaves and the device's, plus the RAM and disk of `vm_size`
    that the hub computes from the class and the first program's default models and the guest changes of the models it
    takes from its catalog (decisions/CLI-355.md decision 9 and its amendment), and whether a person set the largest
    size for this one device; each declared in the device state's contract."""
    computed = {
        "vm_size.memory_mib",
        "vm_size.disk_gib",
        "default_models.opus",
        "default_models.sonnet",
        "model_guest_changes",
        "workvm.max_size_by_person",
        "vm_held_warn_s",  # the hub's own figure (`agent_hub.vmswitch.decisions`)
    }
    assert set(decisions.LEAVES) == set(hub_decisions.LEAVES) | computed
    assert set(decided.PLATFORM) == set(decisions.LEAVES)
    contract = json.loads((REPO_ROOT / "contracts/api/device-state.response.json").read_text(encoding="utf-8"))
    (active,) = [entry for entry in contract["oneOf"] if entry["properties"]["state"].get("const") == "active"]
    declared = active["properties"]["decisions"]["properties"]
    for name in decisions.LEAVES:
        group, _, key = name.partition(".")
        assert group in declared, name
        if key:
            assert key in declared[group]["properties"], name


def test_parse_keeps_the_leaves_of_their_form() -> None:
    assert decisions.parse(None) is None
    assert decisions.parse([]) is None
    assert decisions.parse({}) == {}
    assert decisions.parse(section(dict(decided.PLATFORM))) == dict(decided.PLATFORM)
    # a later package's field is not read here; a leaf outside its form counts as none
    found = decisions.parse(
        {"vm_health": {"free_frac": 0.1}, "idle": {"session_s": 59, "vm_s": "1800", "mac_s": True, "browser_s": 600}}
    )
    assert found == {"idle.browser_s": 600}
    # the hub still names the former size of a reserve for released runners: this one reads none
    former = {"pool": {"session": 0, "workvm": 0}}
    assert decisions.parse({**section(dict(decided.PLATFORM)), **former}) == dict(decided.PLATFORM)
    # a size is its cores with their RAM and disk, never one of them alone
    assert decisions.parse({"vm_size": {"cpus": 4, "memory_mib": 8192}}) == {}
    # the first program's default models: both or none, each a model ID (decisions/CLI-355.md decision 9)
    models = {"opus": "claude-opus-5-5", "sonnet": "claude-sonnet-5-5"}
    assert decisions.parse({"default_models": models}) == {
        "default_models.opus": "claude-opus-5-5",
        "default_models.sonnet": "claude-sonnet-5-5",
    }
    assert decisions.parse({"default_models": {"opus": "claude-opus-5-5"}}) == {}
    assert decisions.parse({"default_models": {**models, "sonnet": "not a model id"}}) == {}
    assert decisions.parse({"default_models": {**models, "opus": 5}}) == {}


@pytest.mark.parametrize(
    "value",
    [
        [],
        "CLI-355-default-models",
        {"claude-opus-5-6": 5},
        {"claude-opus-5-6": "lower-case-start"},
        {"claude-opus-5-6": "A/B"},
        {"not a model id": "CLI-355-default-models"},
        {f"model-{index}": "CLI-355-default-models" for index in range(decisions.MODEL_CHANGES_MAX + 1)},
    ],
)
def test_guest_changes_outside_their_form_are_none(value: object) -> None:
    """The amendment of decisions/CLI-355.md decision 9: `model_guest_changes` is one leaf, an object of at most
    `MODEL_CHANGES_MAX` model IDs, each with the name of a guest contract change; any other form counts as none, so a
    start that needs it is refused (`decision_missing model_guest_changes`)."""
    assert decisions.parse({"model_guest_changes": value}) == {}


@pytest.mark.parametrize("value", [{}, {"claude-opus-5-6": "CLI-355-default-models", "m-2": "ADR-1.x_y"}])
def test_guest_changes_of_their_form_are_kept_whole(value: dict[str, str]) -> None:
    assert decisions.parse({"model_guest_changes": value}) == {"model_guest_changes": value}


@pytest.mark.parametrize(
    "value",
    [
        "https://search.example/?q=x",
        "ftp://search.example/{q}",
        "https:///{q}",
        "https://user:pw@search.example/{q}",
        "https://search.example:0/{q}",
        "https://search.example:99999/{q}",
        "https://search.example/ {q}",
        "https://search.example/{q}" + "x" * 2048,
        5,
    ],
)
def test_a_search_url_outside_its_form_is_none(value: object) -> None:
    assert decisions.parse({"browser": {"search_url": value}}) == {}


@pytest.mark.parametrize("value", ["", "https://search.example/?q={q}&lang=en", "http://127.0.0.1:8/{q}"])
def test_a_search_url_of_its_form_is_kept(value: str) -> None:
    assert decisions.parse({"browser": {"search_url": value}}) == {"browser.search_url": value}


def test_require_names_what_is_missing() -> None:
    decided.install(None, base=None)
    with pytest.raises(decisions.DecisionMissing) as caught:
        decisions.require("idle.session_s")
    assert str(caught.value) == "decision_missing decisions"
    decided.install(None, base={"idle.session_s": 900})
    assert decisions.require("idle.session_s") == 900
    with pytest.raises(decisions.DecisionMissing) as caught:
        decisions.require("idle.vm_s")
    assert (caught.value.code, caught.value.name, caught.value.field) == ("decision_missing", "idle.vm_s", "idle.vm_s")
    with pytest.raises(KeyError):
        decisions.require("idle.nothing")


def test_the_home_keeps_the_last_verified_decisions(tmp_path: Path) -> None:
    assert decisions.read(tmp_path) is None
    decisions.write(tmp_path, dict(decided.PLATFORM))
    assert stat.S_IMODE((tmp_path / decisions.FILE).stat().st_mode) == 0o600
    assert decisions.read(tmp_path) == dict(decided.PLATFORM)
    decided.install(None, base=None)
    assert decisions.load(tmp_path) == dict(decided.PLATFORM)
    assert decisions.current() == dict(decided.PLATFORM)
    # a broken or foreign file is no value, never a crash at a start
    (tmp_path / decisions.FILE).write_text('{"idle.session_s": 59, "x": 1}', encoding="utf-8")
    assert decisions.read(tmp_path) == {}
    (tmp_path / decisions.FILE).write_text('[["idle.session_s", 900]]', encoding="utf-8")
    assert decisions.read(tmp_path) is None  # valid JSON that is no object: no value
    (tmp_path / decisions.FILE).write_text("not json", encoding="utf-8")
    assert decisions.load(tmp_path) == dict(decided.PLATFORM)  # the process keeps what it holds
    decided.install(None, base=None)
    assert decisions.load(tmp_path) is None  # nothing at the start of a process
    assert decisions.current() is None
    decisions.write(tmp_path, None)
    assert not (tmp_path / decisions.FILE).exists()
    decisions.write(tmp_path, None)  # nothing to remove


class Recorder:
    def __init__(self) -> None:
        self.lines: list[str] = []

    def write(self, text: str) -> None:
        self.lines.append(text)

    def flush(self) -> None:
        pass


def _run(home: Path, desired: dict[str, Any] | None, enqueued: list[dict[str, Any]]) -> Any:
    class Connection:
        async def __aenter__(self) -> Connection:
            return self

        async def __aexit__(self, *_exc: object) -> None:
            return None

        def transaction(self) -> Connection:
            return self

    class Pool:
        def connection(self) -> Connection:
            return Connection()

    async def enqueue(_conn: object, kind: str, body: dict[str, Any]) -> int:
        assert kind == "audit"
        enqueued.append(body)
        return 1

    identity = SimpleNamespace(device=SimpleNamespace(id="0193002d-0000-7000-8000-0000000000d1"))
    context = SimpleNamespace(config=SimpleNamespace(home=home), log=Recorder(), identity=identity, pool=Pool())
    return SimpleNamespace(desired=desired, context=context, pool=context.pool, sync=SimpleNamespace(enqueue=enqueue))


def test_the_step_takes_each_device_state(tmp_path: Path) -> None:
    """First values: held and kept, no restart (the areas that need them start now); new ones: the daemon restarts so
    every area reads them; the same: nothing; none (an older hub): nothing is held, the file goes, a visible alert."""
    asked: list[str] = []

    async def ask(_context: object, reason: str, _failed: float) -> bool:
        asked.append(reason)
        return True

    enqueued: list[dict[str, Any]] = []
    decided.install(None, base=None)
    run = _run(tmp_path, {"state": "active", "decisions": section(dict(decided.PLATFORM))}, enqueued)
    asyncio.run(reconcile.decisions_step(run, ask=ask))
    assert decisions.current() == dict(decided.PLATFORM)
    assert decisions.read(tmp_path) == dict(decided.PLATFORM)
    assert (asked, enqueued) == ([], [])
    assert run.context.log.lines == [f"runner.decisions changed leaves={len(decided.PLATFORM)}\n"]

    asyncio.run(reconcile.decisions_step(run, ask=ask))  # the same again
    assert (asked, len(run.context.log.lines)) == ([], 1)

    changed = {**decided.PLATFORM, "idle.workvm_s": 900}
    run.desired = {"state": "active", "decisions": section(changed)}
    asyncio.run(reconcile.decisions_step(run, ask=ask))
    assert (decisions.require("idle.workvm_s"), decisions.read(tmp_path)) == (900, changed)
    assert run.context.log.lines[-1] == f"runner.decisions changed leaves={len(changed)} names=idle.workvm_s\n"
    assert asked == [reconcile.REASON]
    assert reconcile.REASON in check.ASKED_REASONS

    run.desired = {"state": "active"}  # an older hub
    asyncio.run(reconcile.decisions_step(run, ask=ask))
    assert decisions.current() is None
    assert not (tmp_path / decisions.FILE).exists()
    assert run.context.log.lines[-1] == "runner.decisions decision_missing field=decisions leaves=1\n"
    assert enqueued == [
        {
            "action": "runner.alert",
            "result": "failed",
            "target_kind": "device",
            "target_id": "0193002d-0000-7000-8000-0000000000d1",
            "detail": {"alert": "decision_missing", "value": 1},
        }
    ]
    assert asked == [reconcile.REASON]  # running work is left alone: no restart for a missing section

    run.desired = None  # a pending device: nothing to take
    asyncio.run(reconcile.decisions_step(run, ask=ask))
    assert decisions.current() is None


def test_the_idle_times_that_give_way_to_waiting_sessions_restart_nothing(tmp_path: Path) -> None:
    """2026-12-31: the hub shortens `idle.session_s` and `idle.vm_s` while sessions wait for room and names the stored
    ones afterwards (ADR-4588); no decision changed, and yet every runner restarted itself up to three times an hour.
    The values are held and kept at once, and only another changed leaf asks for the restart."""
    asked: list[str] = []

    async def ask(_context: object, reason: str, _failed: float) -> bool:
        asked.append(reason)
        return True

    decided.install()
    stored = dict(decided.PLATFORM)
    pressed = {**stored, "idle.session_s": 300, "idle.vm_s": 300}
    run = _run(tmp_path, None, [])
    for values in (pressed, stored, pressed, stored):
        run.desired = {"state": "active", "decisions": section(values)}
        asyncio.run(reconcile.decisions_step(run, ask=ask))
        assert decisions.current() == decisions.read(tmp_path) == values
    assert asked == []
    named = f"runner.decisions changed leaves={len(stored)} names=idle.session_s,idle.vm_s\n"
    assert run.context.log.lines == [named] * 4

    run.desired = {"state": "active", "decisions": section({**pressed, "queue.workvm_s": 60})}
    asyncio.run(reconcile.decisions_step(run, ask=ask))
    assert asked == [reconcile.REASON]


def test_the_leaves_that_need_no_restart_are_read_at_each_use() -> None:
    """`decisions.READ_AT_USE` is only right while the areas read these values anew: the configuration and the settings
    of the daemon's VM manager, built once, follow a changed value. They are the leaves the hub shortens and the one
    only `agent-runner doctor` reads."""
    config = object.__new__(Config)
    settings = object.__new__(DecidedVmSettings)
    object.__setattr__(settings, "_config", config)
    for seconds in (300, 1800):
        decided.install({"idle.session_s": seconds, "idle.vm_s": seconds})
        assert (config.session_idle_seconds, settings.vm_idle_seconds) == (seconds, seconds)
        decided.install({storage.AFTER_FIELD: 24 * seconds})
        assert doctor_cli.held_after() == 24 * seconds
    assert {f"idle.{name}" for name in hub_decisions.GIVES_WAY} | {storage.AFTER_FIELD} == decisions.READ_AT_USE


def test_a_pending_restart_is_asked_for_when_only_the_idle_times_change(tmp_path: Path) -> None:
    """A restart for a changed decision the bound held back stays pending over a change that needs none itself."""
    answers = [False, True]
    asked: list[str] = []

    async def ask(_context: object, reason: str, _failed: float) -> bool:
        asked.append(reason)
        return answers.pop(0)

    decided.install()
    run = _run(tmp_path, None, [])
    for changes in ({"queue.workvm_s": 60}, {"queue.workvm_s": 60, "idle.vm_s": 300}):
        run.desired = {"state": "active", "decisions": section({**decided.PLATFORM, **changes})}
        asyncio.run(reconcile.decisions_step(run, ask=ask))
    assert asked == [reconcile.REASON] * 2
    assert getattr(run.context, reconcile.PENDING) is False


def test_a_new_daemon_beside_an_older_hub_reports_the_missing_decisions_once(tmp_path: Path) -> None:
    """A runner of this release beside a hub without the field: nothing is held, new work is refused, and the device
    says so visibly - once, not at every reconcile run."""
    enqueued: list[dict[str, Any]] = []
    decided.install(None, base=None)
    run = _run(tmp_path, {"state": "active"}, enqueued)
    for _ in range(3):
        asyncio.run(reconcile.decisions_step(run, ask=None))
    assert decisions.current() is None
    assert run.context.log.lines == ["runner.decisions decision_missing field=decisions leaves=1\n"]
    assert [body["detail"] for body in enqueued] == [{"alert": "decision_missing", "value": 1}]
    with pytest.raises(decisions.DecisionMissing, match="decision_missing decisions"):
        decisions.require("vm_size.cpus")


def test_a_restart_the_bound_holds_back_is_asked_for_again_until_it_comes(tmp_path: Path) -> None:
    """`selfcheck.check.SelfCheck.ask` answers False while the restarts of the last hour are spent: the restart stays
    pending and the step asks again at each run, also while the values stay the same, until it comes."""
    answers = [False, False, True]
    asked: list[str] = []

    async def ask(_context: object, reason: str, _failed: float) -> bool:
        asked.append(reason)
        return answers.pop(0)

    decided.install()
    run = _run(tmp_path, {"state": "active", "decisions": section({**decided.PLATFORM, "queue.workvm_s": 60})}, [])
    for _ in range(4):
        asyncio.run(reconcile.decisions_step(run, ask=ask))
    assert asked == [reconcile.REASON] * 3
    assert getattr(run.context, reconcile.PENDING) is False


def test_an_alert_the_store_cannot_take_leaves_a_line(tmp_path: Path) -> None:
    """The audit row `runner.alert` is best effort: a store that refuses it leaves `alert_unrecorded`, and the step
    goes on (the values are still dropped)."""

    async def broken(_conn: object, _kind: str, _body: dict[str, Any]) -> int:
        raise OSError("store gone")

    decided.install()
    run = _run(tmp_path, {"state": "active"}, [])
    run.sync = SimpleNamespace(enqueue=broken)
    asyncio.run(reconcile.decisions_step(run, ask=None))
    assert decisions.current() is None
    assert run.context.log.lines == [
        "runner.decisions decision_missing field=decisions leaves=1\n",
        "runner.decisions alert_unrecorded field=decisions error=OSError\n",
    ]


def test_a_partial_section_holds_what_it_names(tmp_path: Path) -> None:
    enqueued: list[dict[str, Any]] = []
    decided.install(None, base=None)
    run = _run(tmp_path, {"state": "active", "decisions": {"idle": {"session_s": 600}}}, enqueued)
    asyncio.run(reconcile.decisions_step(run, ask=None))
    assert decisions.current() == {"idle.session_s": 600}
    gaps = len(decisions.LEAVES) - 1
    assert run.context.log.lines == [f"runner.decisions decision_missing field=browser.live_max_kbps leaves={gaps}\n"]
    assert [body["detail"] for body in enqueued] == [{"alert": "decision_missing", "value": gaps}]
    assert reconcile.missing(None) == ["decisions"]
    assert reconcile.missing(dict(decided.PLATFORM)) == []


def test_the_step_runs_before_the_areas_that_need_the_values() -> None:
    """After the logs and wraps were verified (20, 30), before the assignments (40) and the sessions (50), whose
    services read the values when they start."""
    (step,) = reconcile.STEPS
    assert (step.order, step.name) == (35, "decisions")


def test_the_former_settings_a_device_still_sets_are_reported_once(tmp_path: Path) -> None:
    """A device whose environment still sets a former setting (for example `GUEST_OPERATOR_ROOT=on` of an
    organisation's device) says so at the hub once per daemon, so its admin sets the value at the hub instead."""
    enqueued: list[dict[str, Any]] = []
    decided.install()
    run = _run(tmp_path, {"state": "active", "decisions": section(dict(decided.PLATFORM))}, enqueued)
    run.context.config.moved = ("GUEST_OPERATOR_ROOT", "SESSION_IDLE_SECONDS")
    for _ in range(2):
        asyncio.run(reconcile.decisions_step(run, ask=None))
    assert run.context.log.lines == ["runner.decisions config_moved names=GUEST_OPERATOR_ROOT,SESSION_IDLE_SECONDS\n"]
    # by name, not only a count; an `off` operator root asks the hub for nothing
    assert [body["detail"] for body in enqueued] == [
        {"alert": "config_moved", "value": 2, "names": "GUEST_OPERATOR_ROOT,SESSION_IDLE_SECONDS"}
    ]


@pytest.mark.parametrize(
    ("former", "alert", "value"), [(True, "guest_operator_root_on", 1), (False, "guest_operator_root_off", 0)]
)
def test_a_former_explicit_operator_root_is_reported_once_for_the_hub_to_carry_over(
    tmp_path: Path, former: bool, alert: str, value: int
) -> None:
    """An explicit `GUEST_OPERATOR_ROOT` (`on` or `off`) decides nothing on the device: it is reported once per daemon
    as `runner.alert guest_operator_root_on` or `guest_operator_root_off`, and the hub carries the earlier choice over
    where it differs from the device kind's default (`agent_hub.device.decisions`, Review 1 of #1966)."""
    enqueued: list[dict[str, Any]] = []
    decided.install()
    run = _run(tmp_path, {"state": "active", "decisions": section(dict(decided.PLATFORM))}, enqueued)
    run.context.config.moved = ("GUEST_OPERATOR_ROOT",)
    run.context.config.moved_operator_root = former
    for _ in range(2):
        asyncio.run(reconcile.decisions_step(run, ask=None))
    assert [body["detail"] for body in enqueued] == [
        {"alert": "config_moved", "value": 1, "names": "GUEST_OPERATOR_ROOT"},
        {"alert": alert, "value": value},
    ]
    assert run.context.log.lines[-1] == f"runner.decisions {alert} reported\n"


def test_the_restart_asks_the_self_check_by_default(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Without an injected `ask` the step asks the daemon's own self-check (`agent_runner.selfcheck.tasks.ask`), the
    production path: the restart stays pending while it answers False and ends once it answers True."""
    from agent_runner.selfcheck import tasks as selfcheck_tasks  # noqa: PLC0415 - the module the step imports late

    answers = [False, True]
    asked: list[tuple[str, float]] = []

    async def ask(_context: object, reason: str, failed: float) -> bool:
        asked.append((reason, failed))
        return answers.pop(0)

    monkeypatch.setattr(selfcheck_tasks, "ask", ask)
    run = _run(tmp_path, {"state": "active"}, [])
    asyncio.run(reconcile._restart(run, None))
    assert getattr(run.context, reconcile.PENDING) is True
    asyncio.run(reconcile._restart(run, None))
    assert getattr(run.context, reconcile.PENDING) is False
    assert asked == [(reconcile.REASON, 0.0)] * 2


def test_the_names_fit_the_flat_audit_value() -> None:
    """At most 256 characters of whole names; the count names how many there are."""
    names = tuple(f"SETTING_NUMBER_{index:02d}" for index in range(24))
    text = reconcile.names_text(names)
    assert len(text) <= reconcile.NAMES_CHARS
    assert text.split(",") == list(names[: len(text.split(","))])
    assert reconcile.names_text(("A", "B")) == "A,B"
