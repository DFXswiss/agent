"""U-HUB-urgency (ADR-1148 sections 7 and 8): what the hub shows of a hold - the attention record of a held task
(`blocked/urgency_hold`, credit first, before the quota wait of its held order) through the real routes, `urgency_hold`
of `GET /v1/tasks/{task}`, `urgency_holds` of `GET /v1/me/subscriptions/summary` and the two lines of the hub's
textfile - and that the switch `urgency_quota_pause` off answers nothing new and asks the rule nothing. Every answer of
a route is checked against its contract by the test client (`tests/platform/hub/conftest.py`)."""

from __future__ import annotations

import dataclasses
from dataclasses import replace
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest

from agent_hub.config import HubConfig, load_config
from agent_hub.crypto.encoding import format_time
from agent_hub.crypto.ids import uuid7
from agent_hub.device.features import MODEL_ACCESS_ORDER
from agent_hub.features import Switches
from agent_hub.sessions.effects import Effects
from agent_hub.sessions.taskstate import HUB, lock_task, refresh_task
from agent_hub.storage import textfile
from agent_hub.storage.sizes import Sizes
from agent_hub.urgency import jobs, rule
from agent_hub.urgency import store as urgency
from tests.platform.hub.conftest import HubDatabase, hub_environ, switched_off
from tests.platform.hub.models.support import Keys
from tests.platform.hub.models.test_access import _further
from tests.platform.hub.urgency.support import holds, now, recorded, started, subject
from tests.platform.hub.urgency.test_task_fields import _put

Json = dict[str, Any]
QUOTA = "model_quota_exhausted"


@pytest.fixture
def hub_config(scene_db: HubDatabase, start_credit: str, switches: Switches | None) -> HubConfig:
    """The billing suites' hub configuration with the feature switches of the test (`switched_off`)."""
    config = load_config(
        hub_environ(
            scene_db,
            AGENT_HUB_BILLING_START_CREDIT_USD=start_credit,
            AGENT_HUB_PLATFORM_BUDGET_USD_PER_ORG_DAY="",
        )
    )
    return config if switches is None else dataclasses.replace(config, features=switches)


def _waiting(keys: Keys) -> Json:
    """The columns of a main session the runner suspended for the wait of its held order (`until`: the next look)."""
    return {"state": "suspended", "state_reason": QUOTA, "wait_until": now(keys) + rule.HOLD_NEXT}


def _held(keys: Keys, **columns: Any) -> tuple[str, str]:
    """A task whose main session the rule holds now (normal urgency, 5 percent); `(task, session)`."""
    task, session = started(keys, **columns)
    assert recorded(keys, subject(keys, session, task), 5.0).hold
    return task, session


def _derived(keys: Keys, task: str) -> None:
    """Derive the task and its attention record as every writer does at the end of its transaction: a held turn is a
    wait of the task (ADR-4759), so the task's state is derived with the record."""
    with keys.hub.pool.connection() as connection, connection.transaction():
        row = lock_task(connection, task)
        assert row is not None
        refresh_task(connection, row, now(keys), HUB, Effects())


def _task(keys: Keys, task: str) -> Json:
    response = keys.bill.scene.writer.browser.get(f"/v1/tasks/{task}")
    assert response.status_code == 200, response.text
    found: Json = response.json()
    return found


def _summary(keys: Keys) -> Json:
    response = keys.bill.scene.writer.browser.get("/v1/me/subscriptions/summary")
    assert response.status_code == 200, response.text
    found: Json = response.json()
    return found


def _situation(keys: Keys, task: str, situation: str) -> list[str]:
    """The tasks of the task's workgroup in one situation of the start page (the task list's filter)."""
    [(wg,)] = keys.rows("SELECT wg_id::text FROM hub.task WHERE id = %s", task)
    response = keys.bill.scene.writer.browser.get(f"/v1/workgroups/{wg}/tasks", params={"situation": situation})
    assert response.status_code == 200, response.text
    return [row["task_id"] for row in response.json()["tasks"]]


def test_a_held_task_is_paused_through_the_real_routes(keys: Keys) -> None:
    """Section 7 point 1: the record of a held task in the task answer, the attention list and the tile "Paused"."""
    task, session = _held(keys, **_waiting(keys))
    _derived(keys, task)
    record = _task(keys, task)["attention"]
    assert (record["category"], record["reason"], record["ref_kind"], record["ref_id"]) == (
        "blocked",
        "urgency_hold",
        "session",
        session,
    )
    assert (record["agent_state"], record["since_kind"], record["overview"]) == ("paused", "paused", "no_agent")
    assert (record["situation"], record["next_action"]) == ("paused", "urgency")
    assert "wait_until" not in record  # the next look of the hub is no time the task continues
    org = keys.org
    listed = keys.bill.scene.writer.browser.get(f"/v1/orgs/{org}/attention", params={"category": "blocked"})
    assert listed.status_code == 200, listed.text
    [item] = [item for item in listed.json()["items"] if item["attention"]["task_id"] == task]
    assert item["attention"]["reason"] == "urgency_hold"
    assert task in _situation(keys, task, "paused")
    assert task not in _situation(keys, task, "stuck")


def test_the_hold_comes_before_the_quota_wait_and_ends_with_it(keys: Keys) -> None:
    """Section 7 point 1 and section 5: the wait of the held order is no quota wait while the hold is open; once the
    hold ended the session's wait is the quota wait it is (rule 2a b), and an ended main session is never held."""
    task, session = _held(keys, **_waiting(keys))
    _derived(keys, task)
    assert _task(keys, task)["attention"]["reason"] == "urgency_hold"
    keys.hub.clock.advance(rule.HOLD_MIN.total_seconds())
    assert recorded(keys, subject(keys, session, task), 7.5).cause == rule.FIGURE
    _derived(keys, task)
    record = _task(keys, task)["attention"]
    [(waits,)] = keys.rows("SELECT wait_until FROM hub.session WHERE id = %s", session)
    assert (record["reason"], record["wait_until"]) == ("quota_wait", format_time(waits))
    # an open hold of a main session that ended holds nothing
    ended, gone = _held(keys)
    keys.execute("UPDATE hub.session SET state = 'stopped' WHERE id = %s", gone)
    _derived(keys, ended)
    assert _task(keys, ended)["attention"]["reason"] != "urgency_hold"
    assert _task(keys, ended)["urgency_hold"] is None


def test_credit_first(keys: Keys) -> None:
    """Section 5 point 4 and section 7 point 1: while the organization's credit is used up a held task shows the
    credit (`needs_decision/credit_empty`, ref the session, next step `continue`), afterwards the hold again."""
    task, session = _held(keys, **_waiting(keys))
    keys.bill.add_prices()
    keys.execute("INSERT INTO hub.credit_account (org_id, balance_micro_usd) VALUES (%s, 0)", keys.org)
    _derived(keys, task)
    found = _task(keys, task)
    record = found["attention"]
    assert (record["category"], record["reason"], record["ref_kind"], record["ref_id"]) == (
        "needs_decision",
        "credit_empty",
        "session",
        session,
    )
    assert (record["agent_state"], record["next_action"]) == ("question", "continue")
    assert "wait_until" not in record
    assert found["urgency_hold"]["session_id"] == session  # the hold stands, the credit is shown first
    # also before the runner carried the held order out (no wait of the session yet): the credit is read for a hold
    working, working_session = _held(keys)
    _derived(keys, working)
    assert _task(keys, working)["attention"]["reason"] == "credit_empty"
    assert _task(keys, working)["attention"]["ref_id"] == working_session
    keys.execute("UPDATE hub.credit_account SET balance_micro_usd = 5000000 WHERE org_id = %s", keys.org)
    _derived(keys, task)
    assert _task(keys, task)["attention"]["reason"] == "urgency_hold"


def test_the_task_answer_names_the_hold_of_a_held_task_only(keys: Keys) -> None:
    """Section 7 point 2: `urgency_hold` of a held task with the figure now, null for a task without a hold."""
    _further(keys, keys.bill.scene.writer.id, 95.0)
    task, session = _held(keys)
    held_at = now(keys)
    # no figure until the job's next pass stores the organization's
    assert _task(keys, task)["urgency_hold"]["figure"] is None
    keys.hub.clock.advance(60)
    jobs.sweep(keys.hub)
    found = _task(keys, task)["urgency_hold"]
    assert {key: value for key, value in found.items() if key != "figure"} == {
        "session_id": session,
        "urgency": "normal",
        "threshold": 6.0,
        "variant": "general",
        "held_since": format_time(held_at),
    }
    assert found["figure"]["free_percent"] == pytest.approx(5.0)
    assert set(found["figure"]) == {"free_percent", "measured_at"}
    free, _main = started(keys)
    _derived(keys, free)
    assert _task(keys, free)["urgency_hold"] is None
    assert _task(keys, free)["attention"]["reason"] != "urgency_hold"
    unknown = keys.bill.scene.writer.browser.get(f"/v1/tasks/{uuid7()}")
    assert unknown.status_code == 404, unknown.text


def test_the_task_answer_names_the_threshold_of_the_current_urgency(keys: Keys) -> None:
    """Section 3 point 4 and section 7 point 2: an urgency lowered or raised through `PUT /v1/tasks/{task}/fields`
    while the hold stands - the hub decides again at once and the hold stays, as the figure is below both thresholds -
    shows the urgency and the threshold that decide the release now; the row keeps those it was held at. `urgent`
    ends the hold."""
    _further(keys, keys.bill.scene.writer.id, 98.0)
    task, session = _held(keys)
    keys.execute(
        "UPDATE hub.device SET features = %s WHERE id = (SELECT device_id FROM hub.session WHERE id = %s)",
        [MODEL_ACCESS_ORDER],
        session,
    )
    # the shown figure is the one the job stored: none until its next pass computes the organization's (2 percent)
    assert _task(keys, task)["urgency_hold"]["figure"] is None
    jobs.sweep(keys.hub)
    for changed, threshold in (("low", 10.0), ("high", 3.0)):
        _put(keys, task, urgency=changed)
        found = _task(keys, task)["urgency_hold"]
        assert (found["session_id"], found["urgency"], found["threshold"]) == (session, changed, threshold)
        assert found["figure"]["free_percent"] == pytest.approx(2.0)
        assert [(row[0], row[1], row[5]) for row in holds(keys, session)] == [("normal", 6.0, None)]
    _put(keys, task, urgency="urgent")
    assert _task(keys, task)["urgency_hold"] is None
    assert [(row[0], row[6]) for row in holds(keys, session)] == [("normal", rule.URGENCY)]


def test_my_subscriptions_name_the_holds_per_organization(keys: Keys) -> None:
    """Section 7 point 3: per organization of the caller how many tasks are held now and the stored figure of each
    variant, with the thresholds; read from the database at the request (a new hold is counted at once, the figures
    once the job's next pass stored them)."""
    _further(keys, keys.bill.scene.writer.id, 95.0)
    first = _summary(keys)["urgency_holds"]
    assert first["thresholds"] == {"low": 10.0, "normal": 6.0, "high": 3.0}
    assert first["orgs"] == []  # an organization that holds no task is left out
    _held(keys)
    task, session = _held(keys)
    [org] = _summary(keys)["urgency_holds"]["orgs"]
    assert org["held"] == 2
    # no figure until the job's next pass stores every variant
    assert org["general"] is org["fable"] is org["openai"] is None
    jobs.sweep(keys.hub)
    [org] = _summary(keys)["urgency_holds"]["orgs"]
    assert org["general"] == pytest.approx(5.0)
    assert org["fable"] == pytest.approx(5.0)
    keys.hub.clock.advance(rule.HOLD_MIN.total_seconds())
    assert recorded(keys, replace(subject(keys, session, task), now=now(keys)), 9.0).cause == rule.FIGURE
    assert _summary(keys)["urgency_holds"]["orgs"][0]["held"] == 1


def test_my_subscriptions_count_only_the_held_tasks_in_the_workgroups_the_caller_reads(
    keys: Keys, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Section 7 point 3: `held` counts only the tasks of the workgroups the caller reads (the rule of every task count
    of the start page, `readable_workgroups`), so it names nothing of a workgroup the caller cannot read and matches
    the list it links to; an organization without such a held task is left out. No figure is computed at the request:
    the summary reads the stored one."""
    _further(keys, keys.bill.scene.writer.id, 95.0)
    readable, _session = _held(keys)
    hidden, _other = _held(keys)
    writer = keys.bill.scene.writer.id
    closed = str(uuid7())
    keys.execute("INSERT INTO hub.wg (id, org_id, is_default, created_seq) VALUES (%s, %s, false, 0)", closed, keys.org)

    def moved(task: str) -> None:
        # a task of the closed workgroup: the hub gives every session its task's workgroup when it creates it
        # (`agent_hub.sessions.lifecycle.create_main_session`) and never moves either, and the summary counts by the
        # session's (`agent_hub.urgency.store.ORGS_HELD`), so the task and its sessions are placed there together
        keys.execute("UPDATE hub.task SET wg_id = %s WHERE id = %s", closed, task)
        keys.execute("UPDATE hub.session SET wg_id = %s WHERE task_id = %s", closed, task)

    moved(hidden)

    def computed(*_args: Any) -> None:
        raise AssertionError("the summary computes the figure at the request")

    monkeypatch.setattr(rule, "org_figures", computed)
    # one held task in a workgroup the writer reads, one in a workgroup the writer does not read
    [org] = _summary(keys)["urgency_holds"]["orgs"]
    assert (org["org_id"], org["held"]) == (keys.org, 1)
    # both in the closed workgroup: the organization is left out
    moved(readable)
    assert _summary(keys)["urgency_holds"]["orgs"] == []
    # a member who reads every workgroup of the organization sees both
    keys.execute(
        "INSERT INTO hub.wg_access (wg_id, user_id, access, granted_seq) VALUES (%s, %s, 'read', 0)", closed, writer
    )
    [org] = _summary(keys)["urgency_holds"]["orgs"]
    assert org["held"] == 2
    # a revoked access reads nothing again
    keys.execute("UPDATE hub.wg_access SET revoked_seq = 1 WHERE wg_id = %s AND user_id = %s", closed, writer)
    assert _summary(keys)["urgency_holds"]["orgs"] == []


def test_the_metric_lines(keys: Keys, tmp_path: Path) -> None:
    """Section 8 point 3: the gauge counts the open holds of live sessions, the counter every hold so far, per
    urgency; the file names them in the form of the other hub metrics."""
    _held(keys)
    low_task, low = started(keys)
    recorded(keys, subject(keys, low, low_task, urgency="low"), 9.0)
    _ended_task, ended = _held(keys)
    keys.execute("UPDATE hub.session SET state = 'failed' WHERE id = %s", ended)
    with keys.hub.pool.connection() as connection:
        written = textfile.write(connection, tmp_path, now(keys).timestamp())
    text = written.read_text()
    assert (
        "# HELP agent_hub_urgency_holds Open holds of live main sessions by the urgency rule, by the task's urgency.\n"
        "# TYPE agent_hub_urgency_holds gauge\n"
        'agent_hub_urgency_holds{urgency="low"} 1\n'
        'agent_hub_urgency_holds{urgency="normal"} 1\n'
        'agent_hub_urgency_holds{urgency="high"} 0\n'
        "# HELP agent_hub_urgency_holds_total Holds by the urgency rule so far, by the task's urgency.\n"
        "# TYPE agent_hub_urgency_holds_total counter\n"
        'agent_hub_urgency_holds_total{urgency="low"} 1\n'
        'agent_hub_urgency_holds_total{urgency="normal"} 2\n'
        'agent_hub_urgency_holds_total{urgency="high"} 0\n'
    ) in text
    assert text.endswith('agent_hub_urgency_holds_total{urgency="high"} 0\n')
    assert "agent_hub_urgency" not in textfile.render(Sizes(1, ()), 1, 0.0)


@switched_off
def test_switched_off_nothing_new_is_answered_and_the_rule_is_not_asked(
    keys: Keys, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Section 7 point 6: with the switch off an open hold (written while it was on) shows nothing - the task's wait is
    the quota wait it is, the task answer has no `urgency_hold`, "My subscriptions" no `urgency_holds`, the textfile
    no line of the rule - and no read of the rule runs."""
    task, _session = _held(keys, **_waiting(keys))

    def asked(*_args: Any, **_kwargs: Any) -> None:
        raise AssertionError("the rule is asked while its switch is off")

    names = ("open_hold", "held_sessions", "held_sessions_sent", "task_hold", "summary_holds", "open_counts", "totals")
    for name in names:
        monkeypatch.setattr(urgency, name, asked)
    monkeypatch.setattr(rule, "org_figures", asked)
    monkeypatch.setattr(rule, "kept_figure", asked)
    _derived(keys, task)
    found = _task(keys, task)
    assert "urgency_hold" not in found
    assert found["attention"]["reason"] == "quota_wait"
    assert "urgency_holds" not in _summary(keys)
    with keys.hub.pool.connection() as connection:
        text = textfile.write(connection, tmp_path, now(keys).timestamp()).read_text()
    assert "agent_hub_urgency" not in text
    assert keys.rows("SELECT count(*) FROM hub.urgency_hold WHERE released_at IS NULL") == [(1,)]


def test_the_hold_of_a_task_is_read_at_the_request(keys: Keys) -> None:
    """No cache: the task answer names a hold written after an earlier read, and none after its end."""
    task, session = started(keys)
    assert _task(keys, task)["urgency_hold"] is None
    held = subject(keys, session, task)
    assert recorded(keys, held, 1.0).hold
    assert _task(keys, task)["urgency_hold"]["session_id"] == session
    keys.hub.clock.advance(1)
    assert recorded(keys, replace(held, now=now(keys) + timedelta(seconds=1)), None).cause == rule.NO_FIGURE
    assert _task(keys, task)["urgency_hold"] is None
