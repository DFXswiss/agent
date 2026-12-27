"""U-HUB-agents (the claim of a session orchestrator in its VM, ADR-320 section 4; 05-runner.md section 17.7): the
session's device reports what it measured of the active orchestrator's claim in the session's VM (outbox item
`orchestrator_claim`, through the real push route). While it is `missing` the hub orders the restore (`orchestrators`
step `restore`) and the hosted orchestrator's status is `connecting`, not `running`; `claimed` ends both. A claim that
is missing with nothing kept is `lost`: the agent is revoked, its streams are closed, the device is hinted, and the
owner's page connects the session anew. A report of another device, of a pairing that is not the active one, or older
than the stored one changes nothing."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from agent_hub.agents import hosted, orchestrator
from agent_hub.agents import jobs as agent_jobs
from agent_hub.crypto.encoding import format_time
from agent_hub.failover import watchdog
from agent_hub.stream.publish import CLOSE_KEYS, MemoryPublisher
from tests.platform.hub.agents.support import TestAgent, agent_row, rows
from tests.platform.hub.agents.test_hosted import hosted_scene, status_of
from tests.platform.hub.agents.test_orchestrator import Scene, build, hints, orchestrator_of, state_work, transition
from tests.platform.hub.conftest import HubHarness, contracts_registry
from tests.platform.hub.device.support import Fleet
from tests.platform.hub.orgs.support import Actor, World

Json = dict[str, Any]


@pytest.fixture
def world(hub: HubHarness) -> World:
    return World(hub)


@pytest.fixture
def fleet(world: World) -> Fleet:
    return Fleet(world)


class Device:
    """The pushes of one device (its own origin sequence)."""

    def __init__(self, scene: Scene, device: Actor | None = None) -> None:
        self.scene = scene
        self.device = device or scene.device
        self.seq = 0

    def claim(
        self, agent: TestAgent, claim: str, *, kept: bool = True, outcome: str | None = None, at: float = 0
    ) -> Json:
        self.seq += 1
        moment = self.scene.hub.clock() + timedelta(seconds=at)
        item = {
            "origin_seq": self.seq,
            "item_kind": "orchestrator_claim",
            "body": {
                "session_id": self.scene.session,
                "pairing_id": str(agent.agent_id),
                "claim": claim,
                "kept": kept,
                "outcome": outcome,
                "at": format_time(moment),
            },
        }
        contracts_registry().validate("outbox/item.json", item)
        self.scene.hub.clock.advance(0.3)
        response = self.scene.fleet.client(self.device).post("/v1/device/outbox", json={"items": [item]})
        assert response.status_code == 200, response.text
        (result,) = response.json()["results"]
        return dict(result)


def claim_of(scene: Scene, agent: TestAgent) -> tuple[Any, ...]:
    (found,) = rows(scene.hub, "SELECT vm_claim, vm_claim_outcome FROM hub.agent WHERE id = %s", agent.agent_id)
    return tuple(found)


def restore(scene: Scene, agent: TestAgent) -> list[Json]:
    return [{"session_id": scene.session, "step": "restore", "pairing_id": str(agent.agent_id)}]


def test_a_missing_claim_is_restored_on_the_hubs_order_and_the_status_follows(
    world: World, fleet: Fleet, published: MemoryPublisher
) -> None:
    scene = hosted_scene(world, fleet)
    agent = orchestrator_of(scene)
    device = Device(scene)
    assert status_of(scene)["phase"] == "running"
    assert claim_of(scene, agent) == (None, None)
    published.clear()
    assert device.claim(agent, "claimed")["status"] == "ok"
    assert claim_of(scene, agent) == ("claimed", None)
    assert state_work(scene) == []
    assert hints(published, scene.device) == []  # nothing ordered: no hint
    # the session moved to another VM (golden switch, VM made anew, move for lack of room): the claim is missing
    assert device.claim(agent, "missing")["status"] == "ok"
    assert claim_of(scene, agent) == ("missing", None)
    # the hub orders the restore and hints the device at once, so it does not wait for its next reconcile
    assert hints(published, scene.device) == [{"type": "session.orchestrator", "session_id": scene.session}]
    reconnecting = status_of(scene)
    assert (reconnecting["phase"], reconnecting["reason"]) == ("connecting", "claim_missing")
    assert reconnecting["since"] == format_time(since_of(scene, agent))
    assert me_agent(scene)["state"] == "active"
    assert state_work(scene) == restore(scene, agent)
    assert state_work(scene) == restore(scene, agent)  # repeated until the device reports it claimed
    # a restore that failed keeps the order
    assert device.claim(agent, "missing", outcome="restore_failed")["status"] == "ok"
    assert claim_of(scene, agent) == ("missing", "restore_failed")
    assert state_work(scene) == restore(scene, agent)
    # the new guest took the state: running again, no more order
    assert device.claim(agent, "claimed", outcome="restored")["status"] == "ok"
    assert claim_of(scene, agent) == ("claimed", "restored")
    assert status_of(scene)["phase"] == "running"
    assert state_work(scene) == []
    # the row history keeps every change of the claim (rule E-66)
    kept = rows(
        scene.hub,
        "SELECT count(*) FROM hub.row_history WHERE table_name = 'agent' AND row_key ->> 'id' = %s"
        " AND old_values ? 'vm_claim'",
        str(agent.agent_id),
    )
    assert kept[0][0] >= 3


def me_agent(scene: Scene) -> Json:
    found: Json = scene.user.browser.get("/v1/me/orchestrator").json()["orchestrator"]["agent"]
    return found


def test_a_lost_claim_revokes_the_agent_and_the_page_connects_anew(
    world: World, fleet: Fleet, published: MemoryPublisher
) -> None:
    scene = hosted_scene(world, fleet)
    agent = orchestrator_of(scene)
    device = Device(scene)
    published.clear()
    assert device.claim(agent, "missing", kept=False, outcome="state_missing")["status"] == "ok"
    row = agent_row(scene.hub, agent.agent_id)
    assert row is not None
    assert (row["state"], row["revoked_reason"], row["vm_claim"]) == ("revoked", "session_ended", "lost")
    assert [item.data for item in published.items() if item.frame == CLOSE_KEYS] == [{"key_ids": [agent.key_id]}]
    assert hints(published, scene.device) == [{"type": "session.orchestrator", "session_id": scene.session}]
    # the guest ends the revoked orchestrator, and the owner's page can connect the session anew
    revoked = {"session_id": scene.session, "step": "revoked", "pairing_id": str(agent.agent_id)}
    assert state_work(scene) == [revoked]
    after = status_of(scene)
    assert (after["phase"], after["reason"]) == ("connecting", "claim_lost")  # said, and the page pairs anew
    assert after["since"] == format_time(since_of(scene, agent))
    scene.hub.clock.advance(1)
    assert scene.request().json()["available"] is True
    assert state_work(scene) == [revoked, {"session_id": scene.session, "step": "keys", "pairing_id": None}]
    # a later report of the revoked pairing changes nothing
    assert device.claim(agent, "claimed")["status"] == "ok"
    assert claim_of(scene, agent) == ("lost", "state_missing")


def test_reports_that_do_not_fit_change_nothing(world: World, fleet: Fleet) -> None:
    scene = hosted_scene(world, fleet)
    agent = orchestrator_of(scene)
    device = Device(scene)
    assert device.claim(agent, "missing", at=10)["status"] == "ok"
    # an older report (the device time of a report pushed late) does not overwrite a newer one
    assert device.claim(agent, "claimed", at=-10)["status"] == "ok"
    assert claim_of(scene, agent) == ("missing", None)
    # another device may not report for the session
    other = world.device("platform")
    result = Device(scene, other).claim(agent, "claimed", at=20)
    assert (result["status"], result["error"]) == ("rejected", "forbidden")
    # another session's pairing, or one of another device's session, is not this session's active orchestrator
    second = build(world, fleet)
    foreign = orchestrator_of(second)
    assert device.claim(foreign, "claimed", at=30)["status"] == "ok"
    assert claim_of(second, foreign) == (None, None)
    assert claim_of(scene, agent) == ("missing", None)


def test_the_end_of_the_session_ends_the_order(world: World, fleet: Fleet) -> None:
    scene = hosted_scene(world, fleet)
    agent = orchestrator_of(scene)
    Device(scene).claim(agent, "missing")
    transition(scene, "idle")
    transition(scene, "suspended")
    assert state_work(scene) == []  # a paused session takes no restore
    assert status_of(scene)["phase"] == "paused"
    transition(scene, "resuming")
    transition(scene, "working")
    assert state_work(scene) == restore(scene, agent)


def test_the_device_view_names_the_stored_claim(world: World, fleet: Fleet) -> None:
    """The device view of the session's live pairing names the hub's stored claim (`pairing.claim`): null before any
    report, then `claimed` or `missing` - the measurement the Telegram channel needs before it answers a text
    "reconnecting" (ADR-820: the device does not decide that the VM was switched)."""
    scene = hosted_scene(world, fleet)
    agent = orchestrator_of(scene)
    device = Device(scene)
    assert scene.device_view()["pairing"]["claim"] is None
    device.claim(agent, "claimed")
    assert scene.device_view()["pairing"]["claim"] == "claimed"
    device.claim(agent, "missing")
    view = scene.device_view()
    contracts_registry().validate("api/device-session-orchestrator-get.response.json", view)
    assert (view["pairing"]["state"], view["pairing"]["claim"]) == ("active", "missing")
    # a lost claim revokes the agent: no live pairing any more
    device.claim(agent, "missing", kept=False, outcome="cred_key_missing")
    assert scene.device_view()["pairing"] is None


def since_of(scene: Scene, agent: TestAgent) -> Any:
    (found,) = rows(scene.hub, "SELECT vm_claim_missing_since FROM hub.agent WHERE id = %s", agent.agent_id)
    return found[0]


BOUND = orchestrator.RESTORE_BOUND_SECONDS


def test_a_restore_that_keeps_failing_is_lost_at_the_next_report_after_the_bound(
    world: World, fleet: Fleet, published: MemoryPublisher
) -> None:
    """The hub bounds a restore that keeps failing (`RESTORE_BOUND_SECONDS` from the hub's time of the first `missing`
    report): reports within the bound keep ordering the restore and keep the first time; a `claimed` report clears it,
    so a later move starts a new bound; a report after the bound is `lost`, revokes the agent and lets the page pair
    anew."""
    scene = hosted_scene(world, fleet)
    agent = orchestrator_of(scene)
    device = Device(scene)
    device.claim(agent, "missing")
    first = since_of(scene, agent)
    assert first is not None
    scene.hub.clock.advance(BOUND - 10)
    device.claim(agent, "missing", outcome="restore_failed")
    assert (claim_of(scene, agent), since_of(scene, agent)) == (("missing", "restore_failed"), first)
    assert state_work(scene) == restore(scene, agent)
    # claimed in between: the bound starts anew with the next missing claim
    device.claim(agent, "claimed", outcome="restored")
    assert since_of(scene, agent) is None
    device.claim(agent, "missing")
    second = since_of(scene, agent)
    assert second > first
    scene.hub.clock.advance(BOUND - 1)
    device.claim(agent, "missing", outcome="restore_failed")
    assert claim_of(scene, agent) == ("missing", "restore_failed")
    published.clear()
    # the push takes 0.3 s of the clock (`Device.claim`): this report arrives exactly at the bound
    scene.hub.clock.advance(0.4)
    device.claim(agent, "missing", outcome="import_failed")
    row = agent_row(scene.hub, agent.agent_id)
    assert row is not None
    assert (row["state"], row["revoked_reason"], row["vm_claim"]) == ("revoked", "session_ended", "lost")
    assert since_of(scene, agent) == second  # kept with the lost claim (rule E-66)
    assert [item.data for item in published.items() if item.frame == CLOSE_KEYS] == [{"key_ids": [agent.key_id]}]
    assert state_work(scene) == [{"session_id": scene.session, "step": "revoked", "pairing_id": str(agent.agent_id)}]
    after = status_of(scene)
    assert (after["phase"], after["reason"], after["since"]) == ("connecting", "claim_lost", format_time(second))


def test_the_job_bounds_a_restore_that_reports_nothing_more(
    world: World, fleet: Fleet, published: MemoryPublisher
) -> None:
    """The device reports a claim only when it or its outcome changed, so a restore that keeps failing alike reports
    nothing more: the job `agents.restore_bound` makes a claim still `missing` at the bound `lost`, revokes the agent,
    closes its streams and hints the device, and leaves a claimed or younger missing one alone."""
    scene = hosted_scene(world, fleet)
    agent = orchestrator_of(scene)
    other = hosted_scene(world, fleet)
    younger = orchestrator_of(other)
    context = scene.hub.app.state.hub
    device = Device(scene)
    device.claim(agent, "missing", outcome="restore_failed")
    scene.hub.clock.advance(BOUND - 1)
    assert agent_jobs.restore_bound(context) == 0
    Device(other).claim(younger, "missing")
    assert claim_of(scene, agent) == ("missing", "restore_failed")
    # exactly at the bound (the push above took 0.3 s of the clock)
    scene.hub.clock.advance(0.7)
    published.clear()
    assert agent_jobs.restore_bound(context) == 1
    row = agent_row(scene.hub, agent.agent_id)
    assert row is not None
    assert (row["state"], row["revoked_reason"], row["vm_claim"]) == ("revoked", "session_ended", "lost")
    assert claim_of(scene, agent) == ("lost", "restore_failed")
    assert [item.data for item in published.items() if item.frame == CLOSE_KEYS] == [{"key_ids": [agent.key_id]}]
    assert hints(published, scene.device) == [{"type": "session.orchestrator", "session_id": scene.session}]
    assert state_work(scene) == [{"session_id": scene.session, "step": "revoked", "pairing_id": str(agent.agent_id)}]
    # the younger missing claim keeps its order; a second run revokes nothing more
    assert claim_of(other, younger) == ("missing", None)
    assert agent_jobs.restore_bound(context) == 0


def test_a_pause_does_not_run_out_the_bound(world: World, fleet: Fleet) -> None:
    """The bound counts only while the hub orders the restore (`pending`: the session `working` or `idle`). A session
    paused longer than the bound (credit, quota, idle suspend) keeps its agent - neither the job nor a report revokes
    it, the device still keeps the state; its resume orders the restore again and starts the bound anew, a move
    between `working` and `idle` does not, and only a further full bound while it runs revokes the agent."""
    scene = hosted_scene(world, fleet)
    agent = orchestrator_of(scene)
    context = scene.hub.app.state.hub
    device = Device(scene)
    device.claim(agent, "missing", outcome="restore_failed")
    first = since_of(scene, agent)
    transition(scene, "idle")
    transition(scene, "suspended")
    assert state_work(scene) == []  # no restore is ordered while paused
    scene.hub.clock.advance(BOUND + 100)
    assert agent_jobs.restore_bound(context) == 0
    device.claim(agent, "missing", outcome="import_failed")
    assert (claim_of(scene, agent), since_of(scene, agent)) == (("missing", "import_failed"), first)
    paused = agent_row(scene.hub, agent.agent_id)
    assert paused is not None
    assert paused["state"] == "active"
    transition(scene, "resuming")
    assert since_of(scene, agent) == first  # not yet running: no order, no new bound
    resumed_at = scene.hub.clock()
    transition(scene, "working")
    assert since_of(scene, agent) == resumed_at
    assert state_work(scene) == restore(scene, agent)
    scene.hub.clock.advance(10)
    transition(scene, "idle")  # running before and after: the bound runs on
    assert since_of(scene, agent) == resumed_at
    scene.hub.clock.advance(BOUND - 20)
    assert agent_jobs.restore_bound(context) == 0
    device.claim(agent, "missing", outcome="restore_failed")
    assert claim_of(scene, agent) == ("missing", "restore_failed")
    assert state_work(scene) == restore(scene, agent)
    scene.hub.clock.advance(10)
    assert agent_jobs.restore_bound(context) == 1
    row = agent_row(scene.hub, agent.agent_id)
    assert row is not None
    assert (row["state"], row["revoked_reason"], row["vm_claim"]) == ("revoked", "session_ended", "lost")


def test_a_report_after_the_bound_while_paused_keeps_the_agent(world: World, fleet: Fleet) -> None:
    """A report at the bound revokes only while the session runs: the same report of a paused session keeps the agent,
    the same report after a full bound since the resume revokes it."""
    scene = hosted_scene(world, fleet)
    agent = orchestrator_of(scene)
    device = Device(scene)
    device.claim(agent, "missing")
    transition(scene, "idle")
    transition(scene, "suspended")
    scene.hub.clock.advance(BOUND + 1)
    device.claim(agent, "missing", outcome="restore_failed")
    assert claim_of(scene, agent) == ("missing", "restore_failed")
    transition(scene, "resuming")
    transition(scene, "working")
    scene.hub.clock.advance(BOUND)
    device.claim(agent, "missing", outcome="import_failed")
    row = agent_row(scene.hub, agent.agent_id)
    assert row is not None
    assert (row["state"], row["revoked_reason"], row["vm_claim"]) == ("revoked", "session_ended", "lost")


def test_the_status_function_needs_the_claim_for_running() -> None:
    now = datetime(2026, 12, 12, 10, 0, tzinfo=UTC)
    facts = hosted.Facts("working", None, now, session_state="working", agent_state="active")
    assert hosted.status(facts, now).phase == "running"
    missing = hosted.status(replace(facts, claim_missing=True), now)
    assert (missing.phase, missing.reason) == ("connecting", hosted.CLAIM_MISSING)
    # no agent yet: connecting without a reason, the page pairs
    unpaired = hosted.status(replace(facts, agent_state=None, claim_missing=True), now)
    assert (unpaired.phase, unpaired.reason) == ("connecting", None)
    # both reasons say since when the claim is missing; without that time the session's own
    earlier = now - timedelta(minutes=3)
    assert missing.since == now
    assert hosted.status(replace(facts, claim_missing=True, missing_since=earlier), now).since == earlier
    lost = replace(facts, agent_state="revoked", claim_lost=True)
    assert [
        (found.phase, found.reason, found.since)
        for found in (hosted.status(lost, now), hosted.status(replace(lost, missing_since=earlier), now))
    ] == [("connecting", hosted.CLAIM_LOST, now), ("connecting", hosted.CLAIM_LOST, earlier)]
    # connected again: the earlier claim says nothing more
    assert hosted.status(replace(lost, agent_state="active"), now).phase == "running"


def assigned(scene: Scene) -> Scene:
    """The scene with its device assigned to the workgroup in the organization's log: only then the device state lists
    the workgroup's sessions (`DeviceView.reads_wg`)."""
    scene.world.join(scene.draft, scene.device, wgs={scene.draft.default_wg: "device"})
    return scene


def gate_of(scene: Scene) -> Any:
    """`orchestrator_gate` of the session in the device state (absent: None)."""
    state = scene.fleet.client(scene.device).get("/v1/device/state").json()
    contracts_registry().validate("api/device-state.response.json", state)
    (item,) = [entry for entry in state["sessions"] if entry["session_id"] == scene.session]
    return item.get("orchestrator_gate")


def test_the_device_state_names_the_rule_for_the_prompts_after_a_move(world: World, fleet: Fleet) -> None:
    """`orchestrator_gate` (`hosted.prompt_gate`): the hub decides how long the device holds the prompts while the
    session's present VM serves no claim. It names the rule for every active orchestrator, also while it still stores
    `claimed` from the former VM; the device compares with its own VM."""
    scene = assigned(hosted_scene(world, fleet))
    assert gate_of(scene) is None  # a first pairing: no orchestrator yet
    agent = orchestrator_of(scene)
    device = Device(scene)
    held = {"hold_s": hosted.PROMPT_HOLD_SECONDS, "since": None}
    assert gate_of(scene) == held
    device.claim(agent, "claimed")
    assert gate_of(scene) == held
    device.claim(agent, "missing")
    assert gate_of(scene) == {**held, "since": format_time(since_of(scene, agent))}
    # nothing is restored any more: the prompts go on at once, with the sentence that names the missing tools
    device.claim(agent, "missing", kept=False, outcome="state_missing")
    assert gate_of(scene) == {"hold_s": 0, "since": format_time(since_of(scene, agent))}


def test_an_ordinary_task_has_no_rule_for_its_prompts(world: World, fleet: Fleet) -> None:
    scene = assigned(build(world, fleet))
    orchestrator_of(scene)
    assert gate_of(scene) is None


def test_the_rule_of_the_prompts_and_its_bound() -> None:
    """The hold ends before the watchdog ends a session that takes no prompt, and long before the restore's bound."""
    now = datetime(2026, 12, 26, 9, 48, tzinfo=UTC)
    hold = hosted.PROMPT_HOLD_SECONDS
    assert 31 * 3 < hold < watchdog.PROMPT_SECONDS < BOUND
    assert hosted.prompt_gate("active", "claimed", None) == {"hold_s": hold, "since": None}
    assert hosted.prompt_gate("active", "missing", now) == {"hold_s": hold, "since": format_time(now)}
    assert hosted.prompt_gate("revoked", "lost", now) == {"hold_s": 0, "since": format_time(now)}
    for state, claim in ((None, None), ("revoked", "claimed"), ("revoked", None), ("confirmed", None)):
        assert hosted.prompt_gate(state, claim, None) is None
