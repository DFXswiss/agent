"""U-HUB-automerge (ADR-695 section 10 point 9): the hub decides a finished link itself - right after a facts build that
finds its pull request finished and in a short sweep - with the report's decision, and keeps only an order it handed to
its merge executor (`agent_hub.automerge.hubdecide`).

Red on the old state: auto-merge was decided only inside a device's report; without a report nothing was ordered, so a
finished pull request waited for the next tick of a device of its task (two minutes), or for ever without one."""

from __future__ import annotations

import itertools
import logging
import threading
import time
from collections.abc import Callable, Collection, Iterator
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

import psycopg
import pytest

from agent_hub.audit.chain import AUDIT_LOCK
from agent_hub.automerge import basestate, hubdecide, hubfacts, jobs, review_columns, selfmerge, store
from agent_hub.contexts import linkstates
from agent_hub.crypto.encoding import parse_time
from agent_hub.crypto.ids import uuid7
from agent_hub.merging import basetake, executor, policy
from agent_hub.operations import readying
from tests.platform.hub.automerge.support import NUMBER, by_admin, kept_facts
from tests.platform.hub.automerge.test_decision import READ, facts, full, merge_item, ready, setting, switch
from tests.platform.hub.automerge.test_executor_handover import core_repo, kept, request_of
from tests.platform.hub.automerge.test_hubdecide_timing import FINISHED
from tests.platform.hub.automerge.test_hubfacts_lifecycle import BUILT, RECORDS, REVIEWED, Scene, built
from tests.platform.hub.automerge.test_merge_orders import UNCLASSED, order, owner
from tests.platform.hub.automerge.test_opt_out_per_pull import other_link
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.contexts.support import Checkpoints
from tests.platform.hub.contexts.test_pr_links import TAG
from tests.platform.hub.contexts.test_pr_watch import item, report
from tests.platform.hub.merging.support import Engine, Writer
from tests.platform.hub.pulls.routes.test_pulls_read_timing import V7
from tests.platform.hub.tasks.support import audit_rows


@pytest.fixture(autouse=True)
def fresh_memory() -> Iterator[None]:
    hubdecide.WAITING.clear()
    yield
    hubdecide.WAITING.clear()
    policy.set_hand_over(False)
    policy.configure()


def waits(checkpoints: Checkpoints) -> set[tuple[Any, int]]:
    """The pull requests of the waiting list a pass decided and that wait now (`hubdecide.TRIED_SECONDS`)."""
    return waiting_at(checkpoints.outbox.desk.hub.clock())


def waiting_at(now: datetime) -> set[tuple[Any, int]]:
    return {
        pull
        for pull, entry in hubdecide.WAITING.items()
        if not entry.live and entry.until is not None and entry.until > now
    }


def due(checkpoints: Checkpoints) -> set[tuple[Any, int]]:
    """The pull requests of the waiting list due now."""
    now = checkpoints.outbox.desk.hub.clock()
    return {pull for pull, entry in hubdecide.WAITING.items() if hubdecide._due(entry, now)}


def put_to_wait(
    pull: tuple[Any, int], now: datetime, wgs: Collection[str] = ("wg",), built: datetime | None = None
) -> None:
    """The pull request `pull` decided at `now` and waiting, with links of the workgroups `wgs`."""
    until = now + timedelta(seconds=hubdecide.TRIED_SECONDS)
    entry = hubdecide.Waiting(built or now, next(hubdecide._TURNS), again=True, until=until, wgs=frozenset(wgs))
    hubdecide.WAITING[pull] = entry


def finished(checkpoints: Checkpoints, found: dict[str, Any]) -> None:
    """The hub's facts of the link's head (`support.kept_facts`) and the reader's row of its pull request finished:
    Review 1 and Review 2 of exactly the head without a defect, no failed check."""
    kept_facts(checkpoints, TAG, found)
    checkpoints.outbox.desk.execute(
        "UPDATE hub.core_pull SET review1_on_head = true, review1_result = 'no_defect', review2_on_head = true,"
        " review2_result = 'no_defect', ci = 'success' WHERE number = %s",
        NUMBER,
    )


def hub_pass(checkpoints: Checkpoints, **options: Any) -> int:
    desk = checkpoints.outbox.desk
    return hubdecide.decide_finished(desk.hub.pool, desk.hub.clock, **options)


def state_of(checkpoints: Checkpoints) -> tuple[Any, ...]:
    [row] = checkpoints.outbox.desk.rows(
        "SELECT state, reason, attempt IS NOT NULL, handed IS NOT NULL AND handed = attempt, readied, dispatched,"
        " told_key, updated_at FROM hub.auto_merge_state WHERE tag = %s",
        TAG,
    )
    return tuple(row)


def hub_rows(checkpoints: Checkpoints) -> list[tuple[Any, ...]]:
    """The `pr.auto_merge` rows the hub wrote as its own actor: `(event, actor_kind, device, session)`."""
    rows = checkpoints.outbox.desk.rows(
        "SELECT detail ->> 'event', actor_kind, device_id, session_id FROM hub.audit WHERE action = %s ORDER BY seq",
        store.AUDIT,
    )
    return [tuple(row) for row in rows if row[1] == "hub"]


def requests(checkpoints: Checkpoints) -> int:
    [(count,)] = checkpoints.outbox.desk.rows("SELECT count(*) FROM hub.merge_request")
    return int(count)


def test_a_finished_link_is_handed_to_the_executor_without_a_report(checkpoints: Checkpoints) -> None:
    ready(checkpoints)
    core_repo(checkpoints)  # a first report maps the link (guard pending) and switches the hand-over on
    finished(checkpoints, facts())
    assert hub_pass(checkpoints) == 1
    _ident, origin, kind, state, key, repo, number, base = request_of(checkpoints)
    attempt = checkpoints.outbox.desk.rows("SELECT attempt::text FROM hub.auto_merge_state WHERE tag = %s", TAG)[0][0]
    assert (origin, kind, state, key, repo, number, base) == (
        "auto_merge",
        "hub",
        "queued",
        f"auto-{attempt}",
        "dfxswiss/agent",
        NUMBER,
        "develop",
    )
    assert state_of(checkpoints)[:4] == ("merging", None, True, True)
    assert hub_rows(checkpoints) == [("ordered", "hub", None, None)]  # audited as the hub's, no device, no session
    rows = audit_rows(checkpoints.outbox.desk, store.AUDIT)  # every row checked against its contract
    assert rows[-1][3]["event"] == "ordered"
    # nothing is due any more: a second pass decides nothing, and the device's next report orders nothing again
    assert hub_pass(checkpoints) == 0
    [found] = full(checkpoints, merge_item(facts()))
    assert (found["state"], found["attempt"], found["ready"], found["dispatch"]) == ("merging", None, None, None)
    assert requests(checkpoints) == 1


def test_the_job_runs_the_pass_every_few_seconds(checkpoints: Checkpoints) -> None:
    [job] = [job for job in jobs.JOBS if job.name == "automerge.hub_decide"]
    assert job.interval_seconds == hubdecide.SWEEP_SECONDS <= 5
    ready(checkpoints)
    core_repo(checkpoints)
    finished(checkpoints, facts())
    desk = checkpoints.outbox.desk
    assert job.run(type("Context", (), {"pool": desk.hub.pool, "clock": desk.hub.clock})()) == 1
    assert requests(checkpoints) == 1


def test_a_decision_without_an_order_is_rolled_back_and_left_to_the_report(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The guard is red in the hub's facts, and the link waits for it already: the decision would wait, so the hub keeps
    nothing of it - no state, no audit row, no notice marked told - and does not decide the same build again."""
    ready(checkpoints)
    core_repo(checkpoints)
    finished(checkpoints, facts(guard="failure"))
    before = state_of(checkpoints)
    audited = len(audit_rows(checkpoints.outbox.desk, store.AUDIT))
    calls: list[Any] = []
    real = store.decide

    def counted(*args: Any, **kwargs: Any) -> Any:
        calls.append(args)
        return real(*args, **kwargs)

    monkeypatch.setattr(store, "decide", counted)
    assert hub_pass(checkpoints) == 0
    assert state_of(checkpoints) == before
    assert len(audit_rows(checkpoints.outbox.desk, store.AUDIT)) == audited
    assert requests(checkpoints) == 0
    assert hub_pass(checkpoints) == 0
    assert len(calls) == 1  # the same build is not decided again
    # the device's report tells the task as before: nothing was marked told by the hub
    [found] = full(checkpoints, merge_item(facts(guard="failure")))
    assert found["tell"] is not None
    assert found["tell"]["reason"] == "guard"
    assert len(calls) == 2


def test_only_a_decision_that_shows_something_new_begins_the_pass_of_the_links_states(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch
) -> None:
    """contracts/changes/PULLS-LINKS-FRAME.md: the lists show the auto-merge the decision stored."""
    ready(checkpoints)
    core_repo(checkpoints)
    woken: list[str] = []
    monkeypatch.setattr(linkstates, "wake_job", woken.append)
    finished(checkpoints, facts(guard="failure"))
    assert (hub_pass(checkpoints), woken) == (0, [])
    hubdecide.WAITING.clear()
    finished(checkpoints, facts())
    assert (hub_pass(checkpoints), woken) == (1, [linkstates.JOB])
    assert (hub_pass(checkpoints), woken) == (0, [linkstates.JOB])


def test_a_build_decides_its_pull_request_also_on_the_facts_decided_before(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADR-3487: a Ready keeps the facts with the time of their build. Red on the old state: the link was left alone for
    `TRIED_SECONDS` on that build, so the decision after the Ready came a minute later."""
    ready(checkpoints)
    core_repo(checkpoints)
    finished(checkpoints, facts(guard="failure"))
    desk = checkpoints.outbox.desk
    [(repo,)] = desk.rows("SELECT repo_id FROM hub.core_pull WHERE number = %s", NUMBER)
    calls: list[Any] = []
    real = store.decide

    def counted(*args: Any, **kwargs: Any) -> Any:
        calls.append(args)
        return real(*args, **kwargs)

    monkeypatch.setattr(store, "decide", counted)
    assert hub_pass(checkpoints) == 0
    assert hub_pass(checkpoints, pulls=[(repo, NUMBER)]) == 0
    assert len(calls) == 2
    assert hub_pass(checkpoints) == 0  # the sweep leaves it alone again
    assert len(calls) == 2
    with desk.hub.pool.connection() as holder, holder.transaction():
        holder.execute("SELECT pg_catalog.pg_advisory_xact_lock(%s)", (AUDIT_LOCK,))
        assert hub_pass(checkpoints, pulls=[(repo, NUMBER)]) == 0
    assert (repo, NUMBER) in due(checkpoints)  # the lock kept it from the build's decision: the next sweep decides it


def test_no_merge_is_decided_while_github_computes_the_merge_state(checkpoints: Checkpoints) -> None:
    """ADR-3487: facts whose merge state is not computed yet order nothing, whatever else they say."""
    ready(checkpoints)
    core_repo(checkpoints)
    finished(checkpoints, facts())
    flag = "UPDATE hub.core_pull_facts SET facts = facts || jsonb_build_object(%s::text, true)"
    checkpoints.outbox.desk.execute(flag, hubfacts.MERGEABLE_UNREAD)
    assert hub_pass(checkpoints) == 0
    assert requests(checkpoints) == 0
    hubdecide.WAITING.clear()
    checkpoints.outbox.desk.execute("UPDATE hub.core_pull_facts SET facts = facts - %s", hubfacts.MERGEABLE_UNREAD)
    assert hub_pass(checkpoints) == 1


def test_a_rolled_back_ready_names_its_reason_in_the_log(caplog: pytest.LogCaptureFixture) -> None:
    key, tell = ("wg", 1, "tag"), {"event": store.NOT_READY, "reason": "draft_held"}
    with caplog.at_level(logging.INFO, logger="agent_hub.automerge"):
        hubdecide._dropped(key, {"tell": None}, ["waiting"])
        assert caplog.records == []
        hubdecide._dropped(key, {"tell": tell}, [store.NOT_READY])
        hubdecide._dropped(key, {}, [store.READIED, "dispatched"])
    start = "automerge.hub_decide ready dropped link=tag"
    assert [record.getMessage() for record in caplog.records] == [
        f"{start} events=not_ready tell=not_ready reason=draft_held",
        f"{start} events=readied,dispatched tell=None reason=None",
    ]


def test_a_finished_draft_is_left_to_the_devices_report_for_its_ready(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The Ready of a draft is decided in the device's report, which tells the task: since WP-29b (#1939) the hub writes
    it itself there (`readying.ordered`) and orders the device nothing. The hub's own pass keeps nothing of it but the
    reason the link waits for - it marks nothing readied, its Ready intent is rolled back with the decision -, and the
    device's next report records it."""
    recorded: list[str] = []

    def ordered(*_args: Any, **_kwargs: Any) -> str:
        recorded.append("ready")
        return readying.RECORDED

    monkeypatch.setattr(readying, "writes_for", lambda _org: True)
    monkeypatch.setattr(readying, "ordered", ordered)
    ready(checkpoints)
    core_repo(checkpoints)
    finished(checkpoints, facts(draft=True, checks="pending", **READ))
    assert hub_pass(checkpoints) == 0
    assert state_of(checkpoints)[:7] == ("waiting", "draft", False, False, None, None, None)  # nothing readied or told
    recorded.clear()
    [found] = full(checkpoints, merge_item(facts(draft=True, checks="pending")))
    assert (found["ready"], found["tell"]["event"], recorded) == (None, "readied", ["ready"])


@pytest.mark.parametrize("held", ["off", "workgroup_off", "frozen", "no_class", "not_finished", "hand_over_off"])
def test_every_rule_of_the_report_holds(checkpoints: Checkpoints, held: str) -> None:
    """Nothing gets easier to merge: the link's `off`, the workgroup switch, a freeze and a head in no class without a
    merge order order nothing; a pull request the reader's rows do not show finished is not decided; without the
    hand-over to the executor the pass reads nothing."""
    ready(checkpoints)
    core_repo(checkpoints)
    finished(checkpoints, facts(**(UNCLASSED if held == "no_class" else {})))
    desk = checkpoints.outbox.desk
    if held == "off":
        assert setting(checkpoints, "off")[0] == 200
    elif held == "workgroup_off":
        assert switch(checkpoints, enabled=False)[0] == 200
    elif held == "frozen":
        desk.execute(
            "INSERT INTO hub.merge_freeze (org_id, frozen, set_by, set_at) VALUES (%s, true, %s, now())"
            " ON CONFLICT (org_id) DO UPDATE SET frozen = true",
            desk.org,
            checkpoints.scene.admin.id,
        )
    elif held == "not_finished":
        desk.execute("UPDATE hub.core_pull SET review2_result = 'defects' WHERE number = %s", NUMBER)
    elif held == "hand_over_off":
        policy.set_hand_over(False)
    assert hub_pass(checkpoints) == 0
    assert requests(checkpoints) == 0
    # the head in no class waits for another reason than the report before named: said once, and nothing ordered
    assert hub_rows(checkpoints) == ([("waiting", "hub", None, None)] if held == "no_class" else [])
    if held == "frozen":  # nothing is missing: the order was taken back, which no audit row says
        assert state_of(checkpoints)[1] == "outdated"


def test_an_off_of_another_link_of_the_pull_request_holds_the_hubs_path(checkpoints: Checkpoints) -> None:
    """ADR-695 section 1 (amendment of 2026-12-22, #2085): an `off` of any link of the pull request - here an older
    session's link of the same task - holds it on the hub's path as on the report's, also under a merge order."""
    task, _session, _identity = ready(checkpoints)
    core_repo(checkpoints)
    status, body = order(checkpoints, person_id=owner(checkpoints, task), repo="dfxswiss/agent")
    assert status == 200, body
    finished(checkpoints, facts())
    other_link(checkpoints, task, epoch=2, value="off")
    assert hub_pass(checkpoints) == 0
    assert requests(checkpoints) == 0
    assert hub_rows(checkpoints) == []


def test_a_merge_order_covers_a_head_in_no_class_on_the_hubs_path(checkpoints: Checkpoints) -> None:
    """The person's merge order (ADR-1433) is the same level on the hub's path: it lifts the class, nothing else."""
    task, _session, _identity = ready(checkpoints)
    core_repo(checkpoints)
    status, body = order(checkpoints, person_id=owner(checkpoints, task), repo="dfxswiss/agent")
    assert status == 200, body
    finished(checkpoints, facts(**UNCLASSED))
    assert hub_pass(checkpoints) == 1
    assert request_of(checkpoints)[1] == "merge_order"


def released(checkpoints: Checkpoints, head: str | None = None) -> Any:
    """A kept release of the pull request's present head (or of `head`) by an admin of the repository (ADR-4767); the
    repository's row ID."""
    desk, now = checkpoints.outbox.desk, checkpoints.outbox.hub.clock()
    [(repo, present)] = desk.rows("SELECT repo_id, head_sha FROM hub.core_pull WHERE number = %s", NUMBER)
    desk.execute(
        "INSERT INTO hub.github_right (repo_id, account_id, org_id, role, read_at) VALUES (%s, 101, %s, 'admin', %s)"
        " ON CONFLICT DO NOTHING",
        repo,
        desk.org,
        now,
    )
    release = uuid7()
    desk.execute(
        "INSERT INTO hub.rules_release (id, org_id, repo_id, number, head_sha, person_id, account_id, role_read_at,"
        " released_at) VALUES (%s, %s, %s, %s, %s, %s, 101, %s, %s)",
        release,
        desk.org,
        repo,
        NUMBER,
        head or present,
        checkpoints.scene.admin.id,
        now,
        now,
    )
    desk.execute(
        "INSERT INTO hub.rules_release_scope (release_id, base, head_generation, org_id, released_at)"
        " SELECT %s, base, head_generation, org_id, %s FROM hub.core_pull WHERE number = %s",
        release,
        now,
        NUMBER,
    )
    return repo


def test_the_release_of_rules_documents_merges_a_members_pull_request(checkpoints: Checkpoints) -> None:
    """ADR-4767: an admin decided on exactly this change, so the hub's own pass selects and merges it though its task is
    a member's and its head in no class. Without the release, and with one of another head, it waits: the pass does not
    select it (`hubdecide.BY_ADMIN`), and the report names the reason."""
    task, _session, _identity = ready(checkpoints)
    core_repo(checkpoints)
    by_admin(checkpoints, task, admin=False)
    finished(checkpoints, facts(**UNCLASSED, rules_files="only"))
    assert hub_pass(checkpoints) == 0
    assert report(checkpoints, item("clean", auto_merge={"attempt": None}))[0] == 200
    assert state_of(checkpoints)[1] == "not_admin"
    hubdecide.again(repo=released(checkpoints, "e" * 40))
    assert hub_pass(checkpoints) == 0
    assert requests(checkpoints) == 0
    hubdecide.again(repo=released(checkpoints))
    assert hub_pass(checkpoints) == 1
    assert request_of(checkpoints)[1] == "auto_merge"


@pytest.mark.parametrize("held", ["protected", "mixed"])
def test_the_release_of_rules_documents_lifts_nothing_else(checkpoints: Checkpoints, held: str) -> None:
    task, _session, _identity = ready(checkpoints)
    core_repo(checkpoints)
    by_admin(checkpoints, task, admin=False)
    changes: dict[str, Any] = {"rules_files": "mixed"}
    if held == "protected":
        changes = {"rules_files": "only", "protected": True}
    finished(checkpoints, facts(**UNCLASSED, **changes))
    released(checkpoints)
    assert hub_pass(checkpoints) == 0
    assert requests(checkpoints) == 0


def test_a_reader_pass_that_builds_finished_facts_hands_the_merge_over_at_once(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The real path (`pulls.reader`, `hubfacts.build_due`): the pass that builds the facts of a finished pull request
    hands its merge to the executor in the same pass, without a report and before any sweep."""
    scene = Scene(checkpoints, monkeypatch)
    kept(checkpoints)
    policy.set_hand_over(True)
    checkpoints.outbox.desk.execute(
        "UPDATE hub.core_pull SET review1_on_head = true, review1_result = 'no_defect', review2_on_head = true,"
        " review2_result = 'no_defect', ci = 'success' WHERE repo_id = %s",
        str(scene.repo.id),
    )
    scene.run(built())
    assert requests(checkpoints) == 1
    assert hub_rows(checkpoints) == [("ordered", "hub", None, None)]


@pytest.mark.parametrize("common", [[], ["src/app.py"]], ids=["merged", "the base is taken in"])
def test_a_review_record_that_arrives_last_brings_the_pull_request_to_its_end(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch, common: list[str]
) -> None:
    """ADR-1660 section 4: everything else held already, so no event follows the record. The record alone makes the
    facts due (`core_review_changed`), the build's pass orders the merge, and the executor writes it, or takes the base
    in first where the base changed a file of the pull request."""
    scene, engine = Scene(checkpoints, monkeypatch), Engine()
    monkeypatch.setattr(review_columns, "_BOUND", [True])
    kept(checkpoints)
    policy.configure(assessor=engine)  # the request is pinned to its version
    policy.set_hand_over(True)
    desk, repo = checkpoints.outbox.desk, str(scene.repo.id)
    desk.execute("UPDATE hub.core_pull SET ci = 'success', author = 'dfx-agent[bot]' WHERE repo_id = %s", repo)
    state = {"tip": "d" * 40, "merge_base": "e" * 40, "common": common, "total": len(common), "paths": ["src/app.py"]}
    state |= {"parents": ["e" * 40], "verified": True, "by_app": False}
    late = built({**BUILT, "review1": "missing", "review2": "missing", basestate.KEY: state})
    scene.run(late)
    assert requests(checkpoints) == 0
    desk.execute(REVIEWED, repo)
    desk.execute(RECORDS, repo)
    scene.run(late)
    assert requests(checkpoints) == 1
    calls: list[str] = []

    def send(call: basetake.Call, check: Callable[[], None]) -> None:
        check()
        calls.append(call.head_sha)

    monkeypatch.setattr(basetake, "SENDER", [send])
    writer = Writer()
    executor.run_pass(desk.hub.pool, desk.hub.clock, assessor=engine, writer=writer)
    [(ended, reason, head)] = desk.rows("SELECT state, reason, head_sha FROM hub.merge_request")
    assert (ended, reason) == (("queued", basetake.TAKING) if common else ("merged", None))
    assert (calls, [call[1] for call in writer.calls]) == (([head], []) if common else ([], [head]))


def test_a_build_is_finished_only_without_draft_and_with_both_reviews_clean() -> None:
    """`finished_of` chooses which pull requests a build hands to the decision at once (the sweep looks at every
    one); the decision checks every condition again."""
    assert hubdecide.finished_of(built())
    for changes in ({"draft": True}, {"review1": "missing"}, {"review2": "defects"}):
        assert not hubdecide.finished_of(built({**BUILT, **changes}))
    assert not hubdecide.finished_of(built({name: value for name, value in BUILT.items() if name != "draft"}))
    # switch `records_decide`: the comments the build parsed decide nothing; the selection reads the review columns
    unreviewed = built({**BUILT, "review1": "missing", "review2": "missing"})
    assert hubdecide.finished_of(unreviewed, records=True)
    assert not hubdecide.finished_of(built({**BUILT, "draft": True}), records=True)


@pytest.mark.parametrize(("per_report", "per_pass", "handed"), [(0, 10, 1), (2, 0, 0)])
def test_a_pass_tries_its_own_hand_overs_not_a_reports(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch, per_report: int, per_pass: int, handed: int
) -> None:
    """The report's bound (`store.HAND_OVERS_PER_REPORT`) is lifted only on the hub's path, which has its own bound per
    pass (`HAND_OVERS_PER_PASS`): with no turn left for a report the hub still hands over, and with no turn left for
    the pass it hands over nothing."""
    monkeypatch.setattr(store, "HAND_OVERS_PER_REPORT", per_report)
    monkeypatch.setattr(hubdecide, "HAND_OVERS_PER_PASS", per_pass)
    ready(checkpoints)
    core_repo(checkpoints)
    finished(checkpoints, facts())
    assert hub_pass(checkpoints) == handed
    assert requests(checkpoints) == handed


def test_a_report_and_the_hub_at_the_same_moment_order_one_merge(checkpoints: Checkpoints) -> None:
    """Never two orders for one head: while the audit lock is held (here), the device's report waits for it and the
    hub's pass, which never waits for it (Review 2 of #2083 at 8f80b55a, ADR-1191), ends at once and remembers nothing;
    once the lock is let go the report orders, and the hub's next pass finds the link `merging` and orders nothing.
    Every hub statement of the pass stays within the maximum (`tests/platform/hub/statement_budget.py`)."""
    ready(checkpoints)
    core_repo(checkpoints)
    finished(checkpoints, facts())
    desk = checkpoints.outbox.desk
    results: dict[str, Any] = {}

    def by_device() -> None:
        results["device"] = report(checkpoints, item("clean", auto_merge={"attempt": None}))

    device = threading.Thread(target=by_device)
    with desk.hub.pool.connection() as holder, holder.transaction():
        holder.execute("SELECT pg_catalog.pg_advisory_xact_lock(%s)", (AUDIT_LOCK,))
        device.start()
        deadline = time.monotonic() + 20
        waiting = 0
        while time.monotonic() < deadline:
            [(waiting,)] = holder.execute(
                "SELECT count(*) FROM pg_catalog.pg_locks WHERE locktype = 'advisory' AND NOT granted"
            ).fetchall()
            if waiting >= 1:
                break
            time.sleep(0.02)
        assert waiting >= 1, "the report waits for the audit lock"
        started = time.monotonic()
        assert hub_pass(checkpoints) == 0  # the lock is held: the hub's pass ends, it does not wait
        assert time.monotonic() - started < 1
        assert waits(checkpoints) == set()  # nothing waits: the next pass decides the link
    device.join(30)
    status, body = results["device"]
    assert status == 200, body
    assert hub_pass(checkpoints) == 0
    assert requests(checkpoints) == 1
    ordered = [row for row in audit_rows(desk, store.AUDIT) if row[3]["event"] == "ordered"]
    assert len(ordered) == 1
    assert state_of(checkpoints)[:4] == ("merging", None, True, True)


def test_a_held_audit_lock_leaves_the_link_to_the_next_pass(checkpoints: Checkpoints) -> None:
    """The hub's pass takes the audit lock without waiting (`audit.chain.try_audit_lock`): while another transaction
    holds it the pass hands nothing over and remembers nothing, and the next pass hands the link over."""
    ready(checkpoints)
    core_repo(checkpoints)
    finished(checkpoints, facts())
    desk = checkpoints.outbox.desk
    with desk.hub.pool.connection() as holder, holder.transaction():
        holder.execute("SELECT pg_catalog.pg_advisory_xact_lock(%s)", (AUDIT_LOCK,))
        assert hub_pass(checkpoints) == 0
    assert waits(checkpoints) == set()
    assert requests(checkpoints) == 0
    assert hub_pass(checkpoints) == 1
    assert requests(checkpoints) == 1


def test_a_held_link_row_leaves_the_link_to_the_next_pass(checkpoints: Checkpoints) -> None:
    """Review 1 of #2083 at 89229700: a writer that holds the link's row `FOR UPDATE` (`pr link`, `pr unlink`, an
    assignee) waits for the audit lock while it holds the row; the hub's key share does not wait for it
    (`FOR KEY SHARE NOWAIT`), the pass ends at once and remembers nothing, every statement within the maximum
    (`tests/platform/hub/statement_budget.py`), and the next pass hands the link over."""
    ready(checkpoints)
    core_repo(checkpoints)
    finished(checkpoints, facts())
    desk = checkpoints.outbox.desk
    with desk.hub.pool.connection() as holder, holder.transaction():
        holder.execute("SELECT 1 FROM hub.pr_link WHERE tag = %s FOR UPDATE", (TAG,))
        started = time.monotonic()
        assert hub_pass(checkpoints) == 0
        assert time.monotonic() - started < 1
    assert waits(checkpoints) == set()
    assert requests(checkpoints) == 0
    assert hub_pass(checkpoints) == 1


def test_a_link_removed_after_the_candidates_were_read_is_passed_over(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 1 of #2083 at 89229700: a person's `pr unlink` deletes the link between the read of the candidates and
    its decision; the pass decides nothing for it and goes on."""
    ready(checkpoints)
    core_repo(checkpoints)
    finished(checkpoints, facts())
    desk = checkpoints.outbox.desk
    real = hubdecide._candidates

    def then_unlinked(*args: Any, **kwargs: Any) -> Any:
        read = real(*args, **kwargs)
        assert read.found
        desk.execute("DELETE FROM hub.pr_link WHERE tag = %s", TAG)
        return read

    monkeypatch.setattr(hubdecide, "_candidates", then_unlinked)
    assert hub_pass(checkpoints) == 0
    assert requests(checkpoints) == 0


def test_a_link_left_alone_is_decided_again_after_its_time(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A decision without an order leaves the link alone only for `TRIED_SECONDS` (Review 2 of #2083 at 8f80b55a: what
    held it - a freeze, a busy pull request, a person's new merge order - may pass without a new build)."""
    monkeypatch.setattr(hubdecide, "TRIED_SECONDS", 0.0)
    ready(checkpoints)
    core_repo(checkpoints)
    finished(checkpoints, facts(guard="failure"))
    calls: list[Any] = []
    real = store.decide

    def counted(*args: Any, **kwargs: Any) -> Any:
        calls.append(args)
        return real(*args, **kwargs)

    monkeypatch.setattr(store, "decide", counted)
    assert hub_pass(checkpoints) == 0
    assert hub_pass(checkpoints) == 0
    assert len(calls) == 2


def test_the_memory_is_safe_for_the_job_and_the_readers_pass_at_once(monkeypatch: pytest.MonkeyPatch) -> None:
    """Review 2 of #2083 at aa7aca36: the job `automerge.hub_decide`, the reader's pass and the writers that call
    `again` run in several threads of the hub; one takes the due pull requests of the waiting list (`_taken`) while the
    others put pull requests into it, leave them and wake them. Red without `_WAITING_LOCK`: `RuntimeError('dictionary
    changed size during iteration')`."""
    monkeypatch.setattr(hubdecide, "wake", lambda _job: None)
    stamp = parse_time("2026-12-22T10:00:00.000Z")
    repo = UUID(int=1)
    errors: list[BaseException] = []
    stop = threading.Event()

    def writer() -> None:
        index = 0
        while not stop.is_set():
            hubdecide._enter({(repo, index % 500): stamp + timedelta(seconds=index)}, stamp)
            with hubdecide._WAITING_LOCK:  # as `_settle` leaves a pull request no longer finished
                hubdecide.WAITING.pop((repo, (index + 250) % 500), None)
            if index % 50 == 0:
                hubdecide.again(every=True)
            index += 1

    def reader() -> None:
        try:
            while not stop.is_set():
                hubdecide._taken(stamp)
        except BaseException as error:  # the test collects what the other thread raised
            errors.append(error)

    threads = [threading.Thread(target=writer), threading.Thread(target=reader)]
    for thread in threads:
        thread.start()
    time.sleep(2)
    stop.set()
    for thread in threads:
        thread.join(10)
    assert errors == []


def test_the_waiting_list_is_bounded_and_drops_what_it_would_take_last(monkeypatch: pytest.MonkeyPatch) -> None:
    """Review 2 of #4209 at 75dffb98, finding 4: past `WAITING_MAX` (here two, with three pull requests) the list drops
    first one with a live attempt, then one that waits, then the due one of the latest turn; what it drops is still
    finished, so the windows find it again (`test_hubdecide_progress.py` decides every one past the bound)."""
    monkeypatch.setattr(hubdecide, "WAITING_MAX", 2)
    stamp = parse_time("2026-12-22T10:00:00.000Z")
    first, second, third = ((UUID(int=1), number) for number in (1, 2, 3))
    hubdecide._enter({first: stamp, second: stamp + timedelta(seconds=1)}, stamp)
    hubdecide._enter({third: stamp + timedelta(seconds=2)}, stamp)
    assert set(hubdecide.WAITING) == {first, second}  # all due: the latest turn goes
    hubdecide.WAITING[first] = hubdecide.WAITING[first]._replace(live=True)
    hubdecide._enter({third: stamp}, stamp)
    assert set(hubdecide.WAITING) == {second, third}  # the live one goes first
    put_to_wait(second, stamp)
    hubdecide._enter({first: stamp}, stamp)
    assert set(hubdecide.WAITING) == {third, first}  # then the one that waits
    assert hubdecide._taken(stamp) == [third, first]  # due in the order they became due


REPOS, PULLS = 50, 50
"""The open pull requests of `many_pulls`: few enough to seed in a moment, enough that the planner prefers an index."""
MANY = f"""
INSERT INTO hub.core_repo (id, org_id, full_name, listed_at, read_at, open_issues, reader, reconcile_seconds)
SELECT {V7}, %(org)s, 'dfxswiss/repo-' || r, %(now)s, %(now)s, 0, 'ok', 60 FROM generate_series(1, {REPOS}) r;
INSERT INTO hub.core_pull (id, org_id, repo_id, number, title, author, draft, labels, state, base, head, head_sha,
  created_at, updated_at, mergeable, mergeable_head_sha, ci, class, counted, merge_ready, release, read_at, written_by)
SELECT {V7}, %(org)s, r.id, n, 'Pull ' || n, 'author', false, ARRAY['label'], 'open', 'develop', 'feature-' || n,
  repeat('b', 40), %(now)s, %(now)s, 'clean', repeat('b', 40), 'success', 'waiting', true, false, false, %(now)s,
  'reconcile'
FROM hub.core_repo r CROSS JOIN generate_series(1, {PULLS}) n WHERE r.org_id = %(org)s;
INSERT INTO hub.core_pull_task (id, org_id, repo_id, number, task_id, operation_id, role, source, at)
SELECT {V7}, %(org)s, repo_id, number, %(task)s, {V7}, 'created', 'operation', %(now)s
FROM hub.core_pull WHERE org_id = %(org)s;
{FINISHED};
INSERT INTO hub.core_merge_rule (org_id, repo, base, merge_after, pulls, set_at)
SELECT org_id, full_name, 'develop', 'review1', 'all', %(now)s FROM hub.core_repo WHERE org_id = %(org)s
"""
"""`REPOS` repositories with `PULLS` open pull requests each, all of the task's, every fourth finished, with kept facts,
a link and the rule that Review 2 follows the merge."""


def many_pulls(admin: psycopg.Connection[Any], values: dict[str, Any]) -> None:
    for statement in MANY.split(";"):
        admin.execute(statement, values if "%(" in statement else None)
    analyzed(admin)


def analyzed(admin: psycopg.Connection[Any]) -> None:
    admin.execute("VACUUM (ANALYZE) hub.core_repo, hub.core_pull, hub.core_pull_facts, hub.core_merge_rule")


def plan(admin: psycopg.Connection[Any], statement: str, now: datetime) -> list[str]:
    """The lines of the plan of one statement of the pull requests to decide, as a sweep that leaves none alone asks
    it for its first window."""
    values = {
        "fresh": now - timedelta(seconds=hubfacts.MAX_AGE_S),
        "after_repo": hubdecide.FINISHED_START[0],
        "after_number": hubdecide.FINISHED_START[1],
    }
    text = statement.replace("{pulls}", "").replace("{window}", str(hubdecide.FINISHED_WINDOW_LIMIT))
    return [line for (line,) in admin.execute("EXPLAIN " + text, values).fetchall()]


def reads_facts_by_key(lines: list[str]) -> None:
    """The facts are read by the key of each pull request, never all fresh ones from the newest build on (#3304)."""
    text = "\n".join(lines)
    [(read, key)] = [(line, after) for line, after in itertools.pairwise(lines) if " on core_pull_facts" in line]
    assert "Index Scan using core_pull_facts_pkey" in read, text
    assert "Index Cond" in key, text
    assert "repo_id = " in key, text
    assert "number = " in key, text


def reads_by_partial_indexes(admin: psycopg.Connection[Any], now: datetime) -> None:
    """Each statement finds its pull requests by its own partial index, whether none, one of each repository or
    every 25th of the open ones is finished."""
    for finished_ones in ("false", f"number = {PULLS}", "number % 25 = 0"):
        for draft, statement, index in (
            (False, hubdecide._FINISHED_PULLS, "core_pull_finished"),
            (True, hubdecide._FINISHED_DRAFTS, "core_pull_finished_draft"),
            (False, hubdecide._REVIEWED_ONCE, "core_pull_review1_clean"),
        ):
            admin.execute(
                "UPDATE hub.core_pull SET review1_on_head = f.done, review1_result = 'no_defect',"
                " review2_on_head = f.done, review2_result = 'no_defect', draft = f.done AND %s"
                f" FROM (SELECT id, {finished_ones.replace('%', '%%')} AS done FROM hub.core_pull) f"
                " WHERE f.id = core_pull.id",
                (draft,),
            )
            analyzed(admin)
            lines = plan(admin, statement, now)
            text = "\n".join(lines)
            assert f" {index} " in text, (finished_ones, text)
            assert "Seq Scan on core_pull " not in text, (finished_ones, text)
            reads_facts_by_key(lines)


def reads_facts_by_key_under_old_statistics(admin: psycopg.Connection[Any], now: datetime) -> None:
    """The statistics say that no fact is fresh, and all are: the index on `built_at` looks cheapest then, and it would
    read all fresh facts for each pull request (#3323)."""
    admin.execute(
        "UPDATE hub.core_pull SET review1_on_head = true, review1_result = 'no_defect', review2_on_head = false,"
        " review2_result = NULL, draft = false"
    )
    admin.execute("ALTER TABLE hub.core_pull_facts SET (autovacuum_enabled = false)")
    admin.execute("UPDATE hub.core_pull_facts SET built_at = built_at - interval '1 day'")
    admin.execute("VACUUM (FULL, ANALYZE) hub.core_pull_facts")
    admin.execute("VACUUM (ANALYZE) hub.core_pull")
    admin.execute("UPDATE hub.core_pull_facts SET built_at = built_at + interval '1 day'")
    lines = plan(admin, hubdecide._REVIEWED_ONCE, now)
    reads_facts_by_key(lines)
    assert not [line for line in lines if "core_pull_facts_built" in line], lines


def found(connection: psycopg.Connection[Any], now: datetime) -> None:
    """A sweep's windows from the start into an empty waiting list (`hubdecide._scan`), as after a restart."""
    hubdecide.WAITING.clear()
    hubdecide._FINISHED_AFTER.clear()
    hubdecide._scan(connection, now)


def test_the_pull_requests_to_decide_are_found_by_their_indexes(
    checkpoints: Checkpoints, migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Among many open pull requests a pass finds the finished ones by the partial indexes, takes at most
    `DECIDE_PER_PASS` links of them, none of a member's, and after a build only links of the pull requests it names."""
    hub, scene = checkpoints.outbox.hub, checkpoints.scene
    task, _session = checkpoints.outbox.session()
    now = hub.clock()
    with migrated_db.admin() as admin:
        many_pulls(
            admin, {"org": str(scene.org), "wg": str(scene.wg), "user": scene.reader.id, "now": now, "task": task}
        )
        named = admin.execute("SELECT repo_id, number FROM hub.core_pull WHERE number = 4 LIMIT 5").fetchall()
        for self_merge in (False, True):
            monkeypatch.setattr(selfmerge, "_BOUND", [self_merge])
            by_admin(checkpoints, task)
            with hub.pool.connection() as connection:
                found(connection, now)
                assert len(hubdecide._candidates(connection, now, None).found) == hubdecide.DECIDE_PER_PASS
                by_name = hubdecide._candidates(connection, now, [(repo, number) for repo, number in named])
                assert len(by_name.found) == 5
            by_admin(checkpoints, task, admin=False)
            with hub.pool.connection() as connection:
                found(connection, now)
                assert hubdecide._candidates(connection, now, None).found == []
        reads_by_partial_indexes(admin, now)
        reads_facts_by_key_under_old_statistics(admin, now)
