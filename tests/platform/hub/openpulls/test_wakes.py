"""U-HUB-openpulls-wakes: whether a wake of the guard helps, what it names and how often one state gets it (ADR-1517
section 10; `agent_hub.openpulls.wakes`, `agent_hub.openpulls.store`), against a real PostgreSQL.

The cases follow four pull requests of 2026-12-30 and 2026-12-31 (names, numbers and heads are invented): a finished
release that only a person may merge was told five times, an unchanged head was told again and again although its task
had answered, a head other people moved was told once per head, and nobody ever saw that the wakes changed nothing."""

from __future__ import annotations

import json
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import pytest

from agent_hub.attention import jobs as attention_jobs
from agent_hub.attention import store as attention_store
from agent_hub.attention.derive import NO_AGENT_STEP
from agent_hub.autofix.delivery import prompt_id
from agent_hub.automerge import ignores
from agent_hub.coordinator import store as coordinator
from agent_hub.crypto.ids import uuid7
from agent_hub.db.pool import transaction
from agent_hub.mergepolicy import tree
from agent_hub.notices import pull
from agent_hub.notices.routes import NOTICE_HINT
from agent_hub.openpulls import jobs, store, wakes
from agent_hub.pulls import shown
from agent_hub.sessions.effects import Effects
from agent_hub.sessions.prompts import TYPED_TURN
from agent_hub.sessions.taskstate import read_task
from agent_hub.stream.publish import MemoryPublisher
from agent_hub.supervision import facts, rules
from tests.platform.hub import person_waits
from tests.platform.hub.held_lock import brief, held, passes_until, queued
from tests.platform.hub.openpulls.test_openpulls import (
    HEAD,
    LATER,
    NEXT_HEAD,
    NUMBER,
    REPO,
    _asked,
    _delivered,
    _link,
    _main_sessions,
    _notices,
    _now,
    _post,
    _pull,
    _refused,
    _session,
    _steps,
    _sweep,
    _task_state,
)
from tests.platform.hub.operations.support import Ops
from tests.platform.hub.tasks.support import audit_rows

AGAIN = store.REPEAT_AFTER + LATER
"""The time from one wake to the next: the hour of "Again" and the rest after the turn the wake started."""
UNFINISHED, UNHEARD = ("blocked", "pulls_unfinished"), ("blocked", "pulls_unheard")
APP, OTHER = "dfx-agent[bot]", "dev-one"
ACCOUNT = 7001
"""The GitHub account of the admin in the cases of a merge owner's own account."""


@pytest.fixture(autouse=True)
def _first_pass() -> None:
    """Every test starts the sweep at the first pull request (the position is the process's own)."""
    jobs._after[0] = store.FIRST
    jobs.LEFT.clear()


@dataclass(frozen=True)
class Scene:
    """An idle task with one open pull request it created an hour before its turn ended at `ended`."""

    task: str
    session: str
    repo: str
    ended: datetime


def _opened_by(ops: Ops, repo: str, author: str) -> str:
    ops.desk.execute("UPDATE hub.core_pull SET author = %s WHERE repo_id = %s", author, repo)
    return repo


def _opened_by_the_admin(ops: Ops, repo: str, case: str) -> None:
    """The admin's GitHub account `ACCOUNT` opened the pull request, and the admin is a merge owner of the organization
    (`hub.org_merge_owner`): `confirmed`, `unconfirmed` (the account is only named) or `ended` (the setting is)."""
    admin = ops.scene.admin.id
    _opened_by(ops, repo, "the-owner")
    ops.desk.execute("UPDATE hub.core_repo SET github_id = 9001 WHERE id = %s", repo)
    ops.desk.execute(
        "INSERT INTO hub.gh_pull (id, owner, repository_id, number, state, merged, draft, author_id, author_login,"
        " head_ref, head_sha, base_ref, base_sha, label_ids, labels, created_at, auto_merge, declared_switches,"
        " text_seq, text_digest, fact_digest, seq, as_of, written_at, source) SELECT 424242, %s, 9001, p.number,"
        " 'open', false, false, %s, 'the-owner', 'feature', %s, 'develop', %s, '{}', '{}', p.created_at, false, '{}',"
        " 1, decode(repeat('00', 32), 'hex'), decode(repeat('00', 32), 'hex'), 1, now(), now(), 'delivery'"
        " FROM hub.core_pull p WHERE p.repo_id = %s",
        REPO.split("/", maxsplit=1)[0].lower(),
        ACCOUNT,
        HEAD,
        "b" * 40,
        repo,
    )
    ops.desk.execute(
        "INSERT INTO hub.github_account (user_id, account_id, named_at, confirmed_at)"
        " VALUES (%s, %s, now(), CASE WHEN %s THEN now() END)",
        admin,
        ACCOUNT,
        case != "unconfirmed",
    )
    ops.desk.execute(
        "INSERT INTO hub.org_merge_owner (org_id, person_id, set_by, set_at, ended_at)"
        " VALUES (%s, %s, %s, now(), CASE WHEN %s THEN now() END)",
        ops.desk.org,
        admin,
        admin,
        case == "ended",
    )


def _own(ops: Ops, repo: str) -> bool:
    with ops.hub.pool.connection() as connection:
        found = store.read_pull(connection, UUID(repo), NUMBER)
    assert found is not None
    return found.own


def _idle(ops: Ops, author: str = APP, name: str = REPO, *, unchanged: bool = False) -> Scene:
    """The scene; with `unchanged` the newest change of the pull request is no later than the end of the turn, so the
    guard no longer waits for facts the hub still builds of it (ADR-1517 section 12)."""
    ended = _now(ops)
    task, session = ops.session()
    ops.desk.transition(session, "idle")
    repo = _pull(ops, task, role=None, name=name, changed=ended if unchanged else None)
    scene = Scene(task, session, _opened_by(ops, repo, author), ended)
    _head(ops, scene, "created", ended - timedelta(hours=1))
    return scene


def _shown(
    ops: Ops,
    scene: Scene,
    *blockers: str,
    actor: str = "session",
    kind: str = "idle",
    by: str | None = None,
    hold: tuple[str, str] | None = None,
) -> None:
    """The stored next step of the pull request as it is now (`agent_hub.coordinator.nextstore`), its field `work`
    naming the session `by`, and the condition `hold` (kind and code) that holds its merge."""
    work = {"kind": kind, "by": None if by is None else {"kind": "session", "id": by}}
    kept = None if hold is None else json.dumps({"kind": hold[0], "found": {"code": hold[1], "values": {}}})
    ops.desk.execute(
        "INSERT INTO hub.core_pull_shown (pull_id, org_id, repo_id, number, counted, state, rank, blockers, next,"
        " age_hours, release, created_at, changed_at, wgs, work, outside, merge_hold, stored_at)"
        " SELECT p.id, p.org_id, p.repo_id, p.number, true, 'waiting', 1, %s, %s, 0, false, p.created_at,"
        " coalesce(p.changed_at, p.read_at), '{}', %s, '{}', %s, now() FROM hub.core_pull p WHERE p.repo_id = %s"
        " ON CONFLICT (pull_id) DO UPDATE SET blockers = EXCLUDED.blockers, next = EXCLUDED.next,"
        " work = EXCLUDED.work, changed_at = EXCLUDED.changed_at, merge_hold = EXCLUDED.merge_hold",
        list(blockers),
        actor,
        json.dumps(work),
        kept,
        scene.repo,
    )


def _rows(ops: Ops, scene: Scene, state: str, *, light_red: bool = False) -> None:
    """The kept facts of the head: the state of the rows of its heavy runs and whether a light check is red."""
    kept = {"heavy_rows_v2": state, "light_alone": {"red": light_red, "checks": "success"}}
    ops.desk.execute(
        "INSERT INTO hub.core_pull_facts (repo_id, number, org_id, head_sha, base_ref, facts, checks_read, built_at,"
        " source_read_at) VALUES (%s, %s, %s, %s, 'develop', %s, true, now(), now())",
        scene.repo,
        NUMBER,
        ops.desk.org,
        HEAD,
        json.dumps(kept),
    )


def _check_runs(ops: Ops, scene: Scene, started: datetime) -> None:
    """A check run of the head that began at `started` and has not ended."""
    ops.desk.execute(
        "INSERT INTO hub.core_check (id, org_id, repo_id, head_sha, kind, name, status, github_id, started_at, read_at)"
        " VALUES (%s, %s, %s, %s, 'check_run', 'tests', 'in_progress', 9, %s, now())",
        str(uuid7()),
        ops.desk.org,
        scene.repo,
        HEAD,
        started,
    )


def _moved(ops: Ops, scene: Scene, *blockers: str) -> None:
    """The head moved to `NEXT_HEAD`, and the hub worked its next step out again."""
    ops.desk.execute("UPDATE hub.core_pull SET head_sha = %s WHERE repo_id = %s", NEXT_HEAD, scene.repo)
    _shown(ops, scene, *blockers)


def _base_moved(ops: Ops, scene: Scene) -> None:
    """A push to the base: the newest change of the pull request moves, and its stored next step is outdated until the
    hub works it out again (`_shown`). It moves on from the stored time, which is the database's own and later than the
    test's clock: the trigger `core_pull_changed` never sets it back."""
    ops.desk.execute(
        "UPDATE hub.core_pull SET changed_at = changed_at + interval '1 second' WHERE repo_id = %s", scene.repo
    )


def _waits(ops: Ops) -> tuple[Any, ...]:
    """The head, what is awaited there and since when, as the guard keeps it."""
    [found] = ops.desk.rows("SELECT head_sha, awaited, since FROM hub.core_pull_wait")
    return tuple(found)


def _on_offer(ops: Ops) -> tuple[Any, ...]:
    """What is awaited, since when, and for how many seconds the notice was on offer before."""
    [found] = ops.desk.rows("SELECT awaited, since, offered_seconds FROM hub.core_pull_wait")
    return tuple(found)


def _head(ops: Ops, scene: Scene, role: str, at: datetime) -> None:
    """The link of the task's own operation that gave the pull request its head at `at`."""
    ops.desk.execute(
        "INSERT INTO hub.core_pull_task (id, org_id, repo_id, number, task_id, role, source, operation_id, at)"
        " VALUES (%s, %s, %s, %s, %s, %s, 'operation', %s, %s)",
        str(uuid7()),
        ops.desk.org,
        scene.repo,
        NUMBER,
        scene.task,
        role,
        str(uuid7()),
        at,
    )


def _commit(ops: Ops, scene: Scene, at: datetime) -> None:
    """A commit the task made at `at`, the one of a merge or one of its own."""
    ops.desk.execute(
        "INSERT INTO hub.operation (id, org_id, wg_id, task_id, session_id, device_id, actor_id, type, state,"
        " created_at, finished_at) VALUES (%s, %s, %s, %s, %s, %s, %s, 'github.commit', 'succeeded', %s, %s)",
        str(uuid7()),
        ops.desk.org,
        ops.scene.wg,
        scene.task,
        scene.session,
        ops.device.id,
        ops.scene.writer.id,
        at,
        at,
    )


def _opened_again(ops: Ops, scene: Scene, at: datetime) -> None:
    """The change the reader records when it sees the closed pull request open again."""
    ops.desk.execute(
        "INSERT INTO hub.core_pull_change (id, org_id, repo_id, number, at, kind, cause)"
        " VALUES (%s, %s, %s, %s, %s, 'reopened', 'read')",
        str(uuid7()),
        ops.desk.org,
        scene.repo,
        NUMBER,
        at,
    )


def _typed(ops: Ops, scene: Scene, at: datetime) -> None:
    """A person typed into the session at `at`, and its turn ended at once."""
    ops.desk.execute(
        "INSERT INTO hub.session_transition (session_id, seq, state, reason, at, received_at) SELECT %s, max(seq) + 1,"
        " 'working', %s, %s, %s FROM hub.session_transition WHERE session_id = %s",
        scene.session,
        TYPED_TURN,
        at,
        at,
        scene.session,
    )
    _session(ops, scene.session, "idle", at)


def _woken(ops: Ops, scene: Scene, at: datetime) -> tuple[datetime, str]:
    """One wake at `at`, handed to the session, whose turn on it ended without a change: when the next one is due, and
    the text."""
    assert _sweep(ops, at) == {"notice": 1}
    return at + AGAIN, str(_delivered(ops, scene.session, at)["text"])


def _used_up(ops: Ops, scene: Scene) -> datetime:
    """Both wakes of the state: when the next one would be due."""
    at = scene.ended + LATER
    for _ in range(wakes.MAX_WAKES):
        at, _text = _woken(ops, scene, at)
    return at


def _kinds(ops: Ops, scene: Scene) -> list[tuple[Any, ...]]:
    found: list[tuple[Any, ...]] = ops.desk.rows(
        "SELECT kind, next_step FROM hub.core_pull_order WHERE repo_id = %s ORDER BY ordered_at, id", scene.repo
    )
    return found


def _record(ops: Ops, scene: Scene) -> tuple[Any, ...]:
    [found] = ops.desk.rows("SELECT category, reason FROM hub.task_attention WHERE task_id = %s", scene.task)
    return tuple(found)


def _recheck(ops: Ops) -> None:
    attention_jobs.recheck(ops.hub.app.state.hub)


def test_the_words_are_those_of_the_neighbours() -> None:
    assert {*wakes.WORK, *wakes.BASE_TAKEN} == set(facts.HEAD_ROLES)
    assert wakes.MAX_WAKES == rules.MAX_WAKES
    own = {wakes.NO_CHANGE, wakes.MERGE, wakes.HEAVY_RUNS, wakes.HEAVY_ROWS}
    assert set(wakes.STEPS) == own | set(shown.BLOCKERS)
    assert set(pull.NEXT) == set(wakes.STEPS)
    assert wakes.UNKNOWN not in wakes.STEPS
    assert wakes.PERSON in shown.NEXT
    assert {*wakes.HUB_HOLDS, *wakes.PERSON_HOLDS} <= set(tree.PLACES.values())
    assert not set(wakes.HUB_HOLDS) & set(wakes.PERSON_HOLDS)


@pytest.mark.parametrize(
    ("found", "holder", "word"),
    [
        (None, None, None),
        (wakes.Known("person", "idle", ("release",)), wakes.PERSON, "release"),
        (wakes.Known("release", "owner", ("release",)), wakes.PERSON, "release"),
        (wakes.Known("ci", "running", ("draft", "checks_running")), wakes.RUNS, "checks_running"),
        (wakes.Known("hub", "ordered"), wakes.RUNS, "merge"),
        (wakes.Known("merge", "waiting"), wakes.RUNS, "merge"),
        (wakes.Known("session", "idle", ("draft", "review1_missing", "checks_red")), None, "checks_red"),
        (wakes.Known("session", "idle", ("draft",)), None, "draft"),
        (wakes.Known("session", "idle", ("draft",), unchanged=True), None, "no_change"),
        (wakes.Known("session", "idle", ("superseded",), unchanged=True), None, "superseded"),
        # a result the next step waits for wakes nobody, whatever the field `work` says (KONZEPT E-106)
        (wakes.Known("session", "idle", ("draft", "checks_running")), wakes.RUNS, "checks_running"),
        (wakes.Known("session", "idle", ("draft", "merge_state")), wakes.RUNS, "merge_state"),
        (wakes.Known("session", "idle", ("draft", "checks_none")), wakes.RUNS, "checks_none"),  # they start themselves
        # ... but what comes before it is worked on meanwhile
        (wakes.Known("session", "idle", ("review1_missing", "checks_running")), None, "review1_missing"),
        # Review 1, the light checks, the heavy runs, their rows, Review 2
        (wakes.Known("session", "idle", ("draft", "review1_missing"), rows="open"), None, "review1_missing"),
        (wakes.Known("session", "idle", ("draft", "review2_missing"), rows="open"), None, "heavy_runs"),
        (
            wakes.Known("session", "idle", ("checks_red", "review2_missing"), rows="failure", light_red=False),
            None,
            "heavy_rows",
        ),
        (wakes.Known("session", "idle", ("checks_red",), rows="failure"), None, "checks_red"),
        (wakes.Known("session", "idle", ("draft", "review2_missing"), rows="success"), None, "review2_missing"),
        (wakes.Known("session", "idle", ("draft",), rows="pending"), wakes.RUNS, "heavy_rows"),
        # a Review 2 the merge refuses for its model: a new one is missing, after what comes before it
        (wakes.Known("session", "idle", ("draft",), again=True), None, "review2_missing"),
        (wakes.Known("session", "idle", ("draft", "review2_defects"), again=True), None, "review2_missing"),
        (wakes.Known("session", "idle", ("draft",), rows="open", again=True), None, "heavy_runs"),
        (wakes.Known("session", "idle", ("draft", "checks_red"), again=True), None, "checks_red"),
        # a merge the hub holds until it judged, read or assessed the head again; any other condition is the session's
        *((wakes.Known("session", "idle", hold=hold), wakes.RUNS, "merge") for hold in wakes.HUB_HOLDS),
        (wakes.Known("session", "idle", hold="github_approvals"), None, "merge"),
        (wakes.Known("session", "idle", ("draft",), hold="fresh_facts"), None, "draft"),
        # only a person ends a merge freeze, and only of a head whose merge is all that is open
        (wakes.Known("session", "idle", hold="no_freeze"), wakes.PERSON, "merge"),
        (wakes.Known("session", "idle", ("release",), hold="no_freeze"), wakes.PERSON, "release"),
        (wakes.Known("session", "idle", ("draft",), hold="no_freeze"), None, "draft"),
        (wakes.Known("person", "owner", ("release",), hold="fresh_facts"), wakes.PERSON, "release"),
    ],
)
def test_who_has_the_next_step_and_its_word(found: wakes.Known | None, holder: str | None, word: str | None) -> None:
    assert (wakes.holder(found), wakes.step(found)) == (holder, word)


RUN, SEEN = (datetime(2026, 12, 31, hour, tzinfo=UTC) for hour in (8, 9))
"""When a check run began, and when a pass of the guard first saw the wait."""
WORKER = "01a2ccc3-0000-7000-8000-000000000001"
"""A session that works on the pull request."""


@pytest.mark.parametrize(
    ("found", "awaited", "began"),
    [
        (wakes.Known("ci", "running", ("checks_running",), running_since=RUN), "checks_running", RUN),
        (wakes.Known("ci", "running", ("checks_running",)), "checks_running", SEEN),  # queued checks name no start
        (wakes.Known("session", "idle", ("checks_running",)), "checks_running", SEEN),
        (wakes.Known("hub", "waiting", ("checks_running",), running_since=RUN), "checks_running", RUN),
        (wakes.Known("session", "running", ("checks_running",), running_since=RUN, by=WORKER), WORKER, SEEN),
        (wakes.Known("session", "running", ("merge_state",), by=WORKER), WORKER, SEEN),
        (wakes.Known("session", "idle", ("draft",), rows="pending"), "heavy_rows", SEEN),
        (wakes.Known("hub", "waiting", ("review1_missing",)), "review1_missing", SEEN),
        # a push to the base takes a finished head from any of these to any other: one wait
        (wakes.Known("session", "idle", ("draft", "merge_state")), "merge", SEEN),
        (wakes.Known("merge", "waiting", ("draft",)), "merge", SEEN),
        (wakes.Known("merge", "waiting"), "merge", SEEN),
    ],
)
def test_what_is_awaited_and_since_when(found: wakes.Known, awaited: str, began: datetime) -> None:
    assert wakes.awaited(found) == awaited
    assert wakes.began(replace(found, waited=SEEN)) == began


def test_nothing_is_awaited_where_a_session_or_a_person_has_the_step() -> None:
    assert wakes.awaited(wakes.Known("session", "idle", ("draft",))) is None
    assert wakes.awaited(wakes.Known("person", "owner", ("release",))) is None
    assert wakes.began(None) is None


@pytest.mark.parametrize(
    ("found", "word", "said"),
    [
        (None, "draft", wakes.STANDS),
        (wakes.Known("session", "idle", ("draft",)), "draft", wakes.STANDS),
        (wakes.Known("session", "idle", ("draft",)), wakes.UNKNOWN, wakes.STANDS),
        (wakes.Known("session", "idle", ("draft",)), "review1_missing", wakes.OBSOLETE),
        (wakes.Known("person", "owner", ("release",)), "release", wakes.OBSOLETE),
        (wakes.Known("session", "idle", hold="no_freeze"), "merge", wakes.OBSOLETE),
        (wakes.Known("ci", "running", ("checks_running",), waited=SEEN), "review1_missing", wakes.OBSOLETE),
        (wakes.Known("ci", "running", ("checks_running",), waited=SEEN), wakes.UNKNOWN, wakes.OBSOLETE),
        # every push to the base brings this wait, and the same step follows it
        (wakes.Known("merge", "waiting", waited=SEEN), "merge", wakes.WITHHELD),
        (wakes.Known("session", "idle", ("draft", "merge_state"), waited=SEEN), "draft", wakes.WITHHELD),
        # what runs longer than an hour counts as lost, so the order of it stands
        (wakes.Known("merge", "waiting", waited=SEEN - wakes.REPEAT_AFTER), "merge", wakes.STANDS),
        (wakes.Known("session", "idle", ("draft",), outdated=SEEN), "review1_missing", wakes.WITHHELD),
        (wakes.Known("session", "idle", ("draft",), outdated=SEEN - wakes.GUARD_AFTER), "merge", wakes.STANDS),
    ],
)
def test_whether_an_order_nobody_took_still_holds(found: wakes.Known | None, word: str, said: str) -> None:
    assert wakes.offer(found, word, SEEN + timedelta(minutes=5)) == said


@pytest.mark.parametrize("word", wakes.STEPS)
def test_a_notice_names_each_next_step(word: str) -> None:
    named = pull.text("notice", REPO, NUMBER, HEAD, next_step=word)
    assert f"Its next step: {pull.NEXT[word]}.\n" in named
    assert "Its next step" not in pull.text("notice", REPO, NUMBER, HEAD)
    for unnamed in ("a_later_word", wakes.UNKNOWN):
        assert "Its next step" not in pull.text("notice", REPO, NUMBER, HEAD, next_step=unnamed)
    held_by = pull.text("notice", REPO, NUMBER, HEAD, next_step=word, hold=("no_freeze", "frozen"))
    assert ("The condition that holds it: `no_freeze`, `frozen`." in held_by) is (word in wakes.HELD)
    assert pull.text("notice", REPO, NUMBER, HEAD, next_step=word, hold=(None, None)) == named


def test_the_word_draft_claims_no_more_than_the_draft_state() -> None:
    """The hub knows of no other step, not that none is left: the notice asks for what Ready still needs. Red before:
    the text said that only the draft state was open."""
    named = pull.text("notice", REPO, NUMBER, HEAD, next_step="draft")
    assert "meet what its Ready still needs" in named
    assert "only" not in pull.NEXT["draft"]


def test_no_session_is_told_to_start_the_light_checks() -> None:
    """They start by themselves after Review 1. Red before: the notice asked the session to start them."""
    named = pull.NEXT["checks_none"]
    assert "start by themselves once Review 1 of exactly this head stands without a defect" in named
    assert "start none by hand" in named


def test_the_words_of_the_rows_claim_no_red_row() -> None:
    """The rows do not pass, which is all the hub knows. Red before: a judgement that was only pending read as a row
    that is missing or did not pass."""
    assert "is not judged yet" in pull.NEXT["heavy_rows"]
    assert "only wait for a judgement that is pending" in pull.NEXT["heavy_rows"]


@pytest.mark.parametrize(
    ("author", "own"),
    [(APP, True), (APP.upper(), True), ("dfx-agent", False), ("the-owner", False), (OTHER, False)],
)
def test_the_platforms_app_opens_own_pull_requests(ops: Ops, author: str, *, own: bool) -> None:
    task, _session_id = ops.session()
    assert _own(ops, _opened_by(ops, _pull(ops, task), author)) is own


@pytest.mark.parametrize(("case", "own"), [("confirmed", True), ("unconfirmed", False), ("ended", False)])
def test_whose_account_opens_own_pull_requests_is_a_setting(ops: Ops, case: str, *, own: bool) -> None:
    """The confirmed account of a merge owner (`hub.org_merge_owner`, audited), never a login in the code. Red before:
    the logins were a constant."""
    scene = _idle(ops, OTHER)
    _opened_by_the_admin(ops, scene.repo, case)
    assert _own(ops, scene.repo) is own
    _shown(ops, scene, "draft")
    assert _sweep(ops, _used_up(ops, scene)) == ({"limit": 1} if own else {"notice": 1})


def test_a_pull_request_of_another_author_keeps_the_hourly_notice(ops: Ops) -> None:
    """No next step, no rest for a person's step and no limit: the notices follow as before section 10."""
    scene = _idle(ops, OTHER)
    _shown(ops, scene, "release", actor="person", kind="owner")
    at = scene.ended + LATER
    for _ in range(wakes.MAX_WAKES + 2):
        at, text = _woken(ops, scene, at)
        assert text == pull.text("notice", REPO, NUMBER, HEAD, recorded=True)
    assert _kinds(ops, scene) == [("notice", None)] * (wakes.MAX_WAKES + 2)
    assert _record(ops, scene) != UNFINISHED


@pytest.mark.parametrize("column", ["wait_until", "github_wait_until", "retry_wait_until"])
def test_a_session_that_goes_on_by_itself_is_not_woken_before(ops: Ops, column: str) -> None:
    """KONZEPT E-106: a wait alone never starts work. The session continues at a time the hub knows."""
    scene = _idle(ops)
    _shown(ops, scene, "draft")
    until = scene.ended + timedelta(hours=3)
    ops.desk.execute(f"UPDATE hub.session SET {column} = %s WHERE id = %s", until, scene.session)
    for at in (scene.ended + LATER, until - timedelta(minutes=1)):
        assert _sweep(ops, at) == {"left": 1}
    assert _kinds(ops, scene) == []
    assert _sweep(ops, until + timedelta(minutes=1)) == {"notice": 1}


def test_a_session_that_waits_for_quota_without_a_known_end_is_left_alone(ops: Ops) -> None:
    """Red before: its device was called silent although the attention record names the wait. Once the record names it
    no more, the session's reason alone, which outlives the wait, hides no silent device."""
    scene = _idle(ops)
    _shown(ops, scene, "draft")
    at = scene.ended + LATER
    assert _sweep(ops, at) == {"notice": 1}
    _session(ops, scene.session, "suspended", at)
    ops.desk.execute(
        "UPDATE hub.session SET state_reason = 'model_quota_exhausted' WHERE id = %s AND wait_until IS NULL",
        scene.session,
    )
    record = "UPDATE hub.task_attention SET category = %s, reason = %s WHERE task_id = %s"
    ops.desk.execute(record, "blocked", "quota_wait", scene.task)
    for hours in (2, 5):
        assert _sweep(ops, at + timedelta(hours=hours)) == {"left": 1}
    assert _kinds(ops, scene) == [("notice", "draft")]
    ops.desk.execute(record, "done", "idle", scene.task)
    assert _sweep(ops, at + timedelta(hours=5)) == {"unheard": 1}


def test_a_silence_is_shown_for_the_present_head_only(ops: Ops) -> None:
    """Red before: the record showed the silence at a head that is gone, and then called the device silent a minute
    after the notice of the new head, which it had no time to take. After `GUARD_AFTER` it is still silent, since the
    time the silence really began."""
    scene = _idle(ops)
    _shown(ops, scene, "draft")
    ordered = scene.ended + LATER
    assert _sweep(ops, ordered) == {"notice": 1}
    at = ordered + store.REPEAT_AFTER
    assert _sweep(ops, at) == {"unheard": 1}
    assert _record(ops, scene) == UNHEARD
    _moved(ops, scene, "draft")
    _recheck(ops)
    assert _record(ops, scene) != UNHEARD
    assert _sweep(ops, at + timedelta(minutes=1)) == {"notice": 1}
    assert _record(ops, scene) != UNHEARD
    assert _sweep(ops, at + timedelta(minutes=2)) == {"told": 1}
    assert _record(ops, scene) != UNHEARD
    assert _sweep(ops, at + timedelta(minutes=1) + store.GUARD_AFTER) == {"unheard": 1}
    assert _record(ops, scene) == UNHEARD
    silences = ops.desk.rows("SELECT silent_since FROM hub.core_pull_order WHERE kind = 'unheard'")
    assert silences == [(ordered,), (ordered,)]


def test_a_head_somebody_else_moves_does_not_hide_a_silent_device(ops: Ops) -> None:
    """Red before: each new head brought a new notice, whose hour began anew, so the silence was never seen."""
    scene = _idle(ops)
    _shown(ops, scene, "draft")
    ordered = scene.ended + LATER
    assert _sweep(ops, ordered) == {"notice": 1}
    _moved(ops, scene, "draft")
    assert _sweep(ops, ordered + timedelta(minutes=40)) == {"notice": 1}
    assert _sweep(ops, ordered + timedelta(minutes=59)) == {"told": 1}
    assert _sweep(ops, ordered + store.REPEAT_AFTER) == {"unheard": 1}
    assert ops.desk.rows("SELECT silent_since FROM hub.core_pull_order WHERE kind = 'unheard'") == [(ordered,)]


def test_a_notice_no_device_takes_is_shown_to_a_person(ops: Ops) -> None:
    """Red before: the record said that the agent had stopped after its reminders, although its device never took one.
    Now it says since when the device is silent. Handed later, the wakes go on."""
    scene = _idle(ops)
    _shown(ops, scene, "draft")
    ordered = scene.ended + LATER
    assert _sweep(ops, ordered) == {"notice": 1}
    assert _sweep(ops, ordered + store.REPEAT_AFTER - timedelta(minutes=1)) == {"told": 1}
    assert _record(ops, scene) != UNHEARD
    at = ordered + store.REPEAT_AFTER
    assert _sweep(ops, at) == {"unheard": 1}
    assert _record(ops, scene) == UNHEARD
    [(since,)] = ops.desk.rows("SELECT since FROM hub.task_attention WHERE task_id = %s", scene.task)
    assert since == ordered  # the beginning of the silence, not the time the hub noticed it
    assert _sweep(ops, at + AGAIN) == {"left": 1}  # once per silence
    _recheck(ops)
    assert _record(ops, scene) == UNHEARD
    at += AGAIN
    [notice] = _notices(ops)  # the device takes it: a session that works is offered none
    _session(ops, scene.session, "working", at)
    assert _post(ops, notice["id"], scene.session, covers=notice["covers"]).json() == {"state": "delivered"}
    _session(ops, scene.session, "idle", at)
    _recheck(ops)
    assert _record(ops, scene) != UNHEARD
    assert _sweep(ops, at + LATER) == {"notice": 1}
    assert _kinds(ops, scene) == [("notice", "draft"), ("unheard", "draft"), ("notice", "draft")]
    assert _steps(ops, scene.task) == ["notice", "unheard", "delivered", "notice"]


def test_a_notice_of_a_closed_pull_request_says_nothing_of_the_device(ops: Ops) -> None:
    """Red before: closed a minute after its notice and opened again hours later at the same head, the pull request
    showed its device as silent at once, although the notice had been on offer for a minute only."""
    scene = _idle(ops)
    _shown(ops, scene, "draft")
    ordered = scene.ended + LATER
    assert _sweep(ops, ordered) == {"notice": 1}
    state = "UPDATE hub.core_pull SET state = %s WHERE repo_id = %s"
    ops.desk.execute(state, "closed", scene.repo)
    assert _sweep(ops, ordered + timedelta(hours=1)) == {}
    ops.desk.execute(state, "open", scene.repo)
    again = ordered + timedelta(hours=5)
    _opened_again(ops, scene, again)
    _shown(ops, scene, "draft")
    for minutes in (1, 59):
        assert _sweep(ops, again + timedelta(minutes=minutes)) == {"told": 1}
        assert _record(ops, scene) != UNHEARD
    assert _sweep(ops, again + store.REPEAT_AFTER) == {"unheard": 1}
    assert _record(ops, scene) == UNHEARD
    assert ops.desk.rows("SELECT silent_since FROM hub.core_pull_order WHERE kind = 'unheard'") == [(again,)]
    assert _sweep(ops, again + store.REPEAT_AFTER + timedelta(minutes=1)) == {"left": 1}  # once per silence


def test_a_notice_a_wait_kept_back_is_on_offer_again_before_its_device_is_silent(ops: Ops) -> None:
    """Red before: the wait for GitHub's merge state kept the notice back for nearly the whole hour, and the first pass
    after it called the device silent, although the notice was on offer for a moment only."""
    scene = _idle(ops)
    _shown(ops, scene, "draft")
    ordered = scene.ended + LATER
    assert _sweep(ops, ordered) == {"notice": 1}
    _shown(ops, scene, "draft", "merge_state")
    assert _sweep(ops, ordered + timedelta(minutes=5)) == {"told": 1}
    assert _sweep(ops, ordered + timedelta(minutes=61)) == {"left": 1}  # kept back all the time
    _shown(ops, scene, "draft")
    free = ordered + timedelta(minutes=62)
    for at in (free, free + store.GUARD_AFTER - timedelta(minutes=1)):
        assert _sweep(ops, at) == {"told": 1}
        assert _record(ops, scene) != UNHEARD
    assert _sweep(ops, free + store.GUARD_AFTER) == {"unheard": 1}
    assert _record(ops, scene) == UNHEARD
    assert ops.desk.rows("SELECT silent_since FROM hub.core_pull_order WHERE kind = 'unheard'") == [(ordered,)]


def test_short_waits_do_not_start_the_time_on_offer_anew(ops: Ops) -> None:
    """Red before: on a busy base every push kept the notice back for a moment and started its ten minutes again, so a
    silent device was never shown while the pushes came closer together than that."""
    scene = _idle(ops)
    _shown(ops, scene, "draft")
    ordered = scene.ended + LATER
    assert _sweep(ops, ordered) == {"notice": 1}
    _shown(ops, scene, "draft", "merge_state")
    assert _sweep(ops, ordered + timedelta(minutes=5)) == {"told": 1}
    at = ordered + timedelta(minutes=62)
    for _push in range(2):  # four minutes on offer, then one kept back
        _shown(ops, scene, "draft")
        assert _sweep(ops, at) == {"told": 1}
        _shown(ops, scene, "draft", "merge_state")
        assert _sweep(ops, at + timedelta(minutes=4)) == {"left": 1}
        at += BASE_MOVES
    _shown(ops, scene, "draft")
    assert _sweep(ops, at) == {"told": 1}
    assert _on_offer(ops) == (wakes.FREE, at, 8 * 60)
    written = ops.desk.rows("SELECT xmin::text FROM hub.core_pull_wait")
    assert _sweep(ops, at + timedelta(minutes=1)) == {"told": 1}
    assert ops.desk.rows("SELECT xmin::text FROM hub.core_pull_wait") == written  # nothing changed, nothing written
    assert _record(ops, scene) != UNHEARD
    assert _sweep(ops, at + timedelta(minutes=2)) == {"unheard": 1}
    assert _record(ops, scene) == UNHEARD
    assert ops.desk.rows("SELECT silent_since FROM hub.core_pull_order WHERE kind = 'unheard'") == [(ordered,)]


def test_the_time_on_offer_is_bounded_and_begins_anew_with_a_new_notice(ops: Ops) -> None:
    """What an earlier notice had of it says nothing of the device's chance to take the present one."""
    scene = _idle(ops)
    _shown(ops, scene, "draft")
    at = scene.ended + LATER
    assert _sweep(ops, at) == {"notice": 1}
    _shown(ops, scene, "draft", "merge_state")
    assert _sweep(ops, at + timedelta(minutes=1)) == {"told": 1}
    _shown(ops, scene, "draft")
    assert _sweep(ops, at + timedelta(minutes=2)) == {"told": 1}
    _shown(ops, scene, "draft", "merge_state")
    assert _sweep(ops, at + timedelta(minutes=40)) == {"told": 1}
    most = int(store.GUARD_AFTER.total_seconds())
    assert _on_offer(ops) == ("merge", at + timedelta(minutes=40), most)
    _shown(ops, scene, "draft")
    assert _sweep(ops, at + timedelta(minutes=41)) == {"told": 1}
    _delivered(ops, scene.session, at + timedelta(minutes=41))
    again = at + timedelta(minutes=41) + AGAIN
    assert _sweep(ops, again) == {"notice": 1}
    assert _on_offer(ops) == (wakes.FREE, again, 0)
    _shown(ops, scene, "draft", "merge_state")
    assert _sweep(ops, again + timedelta(minutes=5)) == {"told": 1}
    assert _on_offer(ops) == ("merge", again + timedelta(minutes=5), 5 * 60)


def test_an_outdated_moment_is_no_time_on_offer(ops: Ops) -> None:
    """The notice is kept back while the stored next step is outdated (`wakes.offer`)."""
    scene = _idle(ops)
    _shown(ops, scene, "draft", "checks_running", actor="ci", kind="running")
    assert _sweep(ops, scene.ended) == {"left": 1}
    _shown(ops, scene, "draft")
    at = scene.ended + LATER
    assert _sweep(ops, at) == {"notice": 1}
    _base_moved(ops, scene)
    assert _sweep(ops, at + timedelta(minutes=4)) == {"left": 1}
    _shown(ops, scene, "draft")
    assert _sweep(ops, at + timedelta(minutes=7)) == {"told": 1}
    assert _on_offer(ops) == (wakes.FREE, at + timedelta(minutes=7), 4 * 60)


def test_a_device_that_is_silent_after_a_turn_is_silent_since_that_turn(ops: Ops) -> None:
    """Red before: a session that ran a turn while its notice was undelivered, and whose device then went silent, was
    never shown as unknown, neither the first time nor after the device had recovered and run another turn."""
    scene = _idle(ops)
    _shown(ops, scene, "draft")
    at = scene.ended + LATER
    assert _sweep(ops, at) == {"notice": 1}
    for _ in range(2):  # the device works again, then goes silent: twice
        began = at + timedelta(minutes=30)
        _session(ops, scene.session, "working", began)
        _recheck(ops)
        assert _record(ops, scene) != UNHEARD
        ended = began + timedelta(minutes=20)
        _session(ops, scene.session, "idle", ended)
        assert _sweep(ops, ended + store.REPEAT_AFTER - timedelta(minutes=1)) == {"told": 1}
        assert _record(ops, scene) != UNHEARD
        at = ended + store.REPEAT_AFTER
        assert _sweep(ops, at) == {"unheard": 1}
        assert _record(ops, scene) == UNHEARD
        [(since,)] = ops.desk.rows("SELECT since FROM hub.task_attention WHERE task_id = %s", scene.task)
        assert since == ended
        assert _sweep(ops, at + timedelta(minutes=1)) == {"left": 1}  # once per silence
    assert _kinds(ops, scene) == [("notice", "draft"), ("unheard", "draft"), ("unheard", "draft")]


def test_a_notice_no_device_took_is_no_wake(ops: Ops) -> None:
    """Red before: it counted, so the agent got one wake less than the limit allows."""
    scene = _idle(ops)
    _shown(ops, scene, "draft")
    at = scene.ended + LATER
    assert _sweep(ops, at) == {"notice": 1}
    _moved(ops, scene, "draft")  # somebody else moved the head before the device took the notice
    for _ in range(wakes.MAX_WAKES):
        at, _text = _woken(ops, scene, at)
    assert _sweep(ops, at) == {"limit": 1}
    assert _kinds(ops, scene) == [("notice", "draft")] * (wakes.MAX_WAKES + 1) + [("limit", "draft")]


def test_a_wake_names_the_open_step_and_its_audit_row_too(ops: Ops) -> None:
    scene = _idle(ops)
    _shown(ops, scene, "draft", "review2_missing", "review1_missing")
    assert _sweep(ops, scene.ended + LATER) == {"notice": 1}
    [notice] = _notices(ops)
    assert pull.NEXT["review1_missing"] in notice["text"]
    assert _kinds(ops, scene) == [("notice", "review1_missing")]
    [row] = audit_rows(ops.desk, store.AUDIT)
    assert (row[3]["step"], row[3]["next_step"]) == ("notice", "review1_missing")


def test_a_step_only_a_person_can_take_wakes_nobody(ops: Ops) -> None:
    """A finished pull request whose merge the hub may not carry out. Red before: a notice every hour, each answered
    with the same sentence."""
    scene = _idle(ops)
    _shown(ops, scene, "release", actor="person", kind="owner")
    for hours in (0, 1, 2, 30):
        assert _sweep(ops, scene.ended + LATER + timedelta(hours=hours)) == {"left": 1}
    assert _kinds(ops, scene) == []


@pytest.mark.parametrize("rested", [timedelta(0), timedelta(hours=5)], ids=["at once", "after a long rest"])
def test_a_running_step_is_not_disturbed_and_counts_as_lost_after_an_hour(ops: Ops, rested: timedelta) -> None:
    """Red before: a step that began while the task rested for hours counted as lost at once."""
    scene = _idle(ops)
    began = scene.ended + rested
    _shown(ops, scene, "draft", "checks_running", actor="ci", kind="running")
    for minutes in (0, 11, 59):
        assert _sweep(ops, began + timedelta(minutes=minutes)) == {"left": 1}
    assert _sweep(ops, began + store.REPEAT_AFTER) == {"notice": 1}
    assert _kinds(ops, scene) == [("notice", "checks_running")]


def test_the_same_wait_begins_anew_on_a_task_that_rests_for_long(ops: Ops) -> None:
    """The checks of the head ran once and end; hours later they run again at the same head, and the task is not told
    at once that they are overdue."""
    scene = _idle(ops)
    _shown(ops, scene, "draft", "checks_running", actor="ci", kind="running")
    assert _sweep(ops, scene.ended) == {"left": 1}
    _shown(ops, scene, "release", actor="person", kind="owner")
    assert _sweep(ops, scene.ended + timedelta(minutes=20)) == {"left": 1}
    assert _waits(ops) == (HEAD, wakes.FREE, scene.ended + timedelta(minutes=20))
    began = scene.ended + timedelta(hours=5)
    _shown(ops, scene, "draft", "checks_running", actor="ci", kind="running")
    for minutes in (0, 59):
        assert _sweep(ops, began + timedelta(minutes=minutes)) == {"left": 1}
    assert _waits(ops) == (HEAD, "checks_running", began)
    assert _sweep(ops, began + store.REPEAT_AFTER) == {"notice": 1}


def test_a_wait_is_dated_while_the_task_works(ops: Ops) -> None:
    """A wait that hangs since the middle of a turn is no new one when the turn ends."""
    scene = _idle(ops)
    _session(ops, scene.session, "working", scene.ended)
    _shown(ops, scene, "draft", "checks_running", actor="ci", kind="running")
    assert _sweep(ops, scene.ended) == {"left": 1}
    _session(ops, scene.session, "idle", scene.ended + timedelta(minutes=45))
    assert _sweep(ops, scene.ended + timedelta(minutes=59)) == {"left": 1}
    assert _sweep(ops, scene.ended + store.REPEAT_AFTER) == {"notice": 1}


BASE_MOVES = timedelta(minutes=5)
"""The time between two pushes to the base, as on a busy `develop`."""


@pytest.mark.parametrize(
    ("blockers", "actor", "kind", "rows", "word"),
    [
        (("draft", "checks_running"), "ci", "running", None, "checks_running"),
        (("draft", "checks_none"), "session", "idle", None, "checks_none"),
        (("draft", "merge_state"), "ci", "waiting", None, "merge_state"),
        (("draft",), "session", "idle", "pending", "heavy_rows"),
        ((), "merge", "waiting", None, "merge"),
    ],
)
def test_a_wait_that_hangs_ends_while_the_base_moves(  # noqa: PLR0917 - the cases
    ops: Ops, blockers: tuple[str, ...], actor: str, kind: str, rows: str | None, word: str
) -> None:
    """Red before: every push to the base moved the beginning of the wait, so with one an hour the task was never woken
    and never reached the limit. Now it is woken after the hour, and the limit names the step."""
    scene = _idle(ops)
    if rows is not None:
        _rows(ops, scene, rows)

    def moved(at: datetime) -> dict[str, int]:
        _base_moved(ops, scene)
        _shown(ops, scene, *blockers, actor=actor, kind=kind)
        return _sweep(ops, at)

    def quiet_until(at: datetime, end: datetime) -> datetime:
        while at < end:
            assert set(moved(at)) <= {"left", "told"}
            at += BASE_MOVES
        return end

    at = quiet_until(scene.ended, scene.ended + store.REPEAT_AFTER)
    for _ in range(wakes.MAX_WAKES):
        assert moved(at) == {"notice": 1}
        _delivered(ops, scene.session, at)
        at = quiet_until(at + BASE_MOVES, at + store.REPEAT_AFTER)
    assert moved(at) == {"limit": 1}
    assert _kinds(ops, scene) == [("notice", word)] * wakes.MAX_WAKES + [("limit", word)]
    assert _record(ops, scene) == UNFINISHED
    assert _waits(ops)[2] == scene.ended


def test_a_merge_that_hangs_ends_while_the_base_sends_it_back_to_its_merge_state(ops: Ops) -> None:
    """Each push to the base makes GitHub work out the merge state again, and the guard may see that instead of the
    merge of the hub: both are the end of the work, so the wait keeps its beginning."""
    scene = _idle(ops)
    for number in range(12):
        at = scene.ended + number * BASE_MOVES
        _base_moved(ops, scene)
        _shown(ops, scene, *(("merge_state",) if number % 2 else ()), actor="hub", kind="waiting")
        assert _sweep(ops, at) == {"left": 1}
    assert _sweep(ops, scene.ended + store.REPEAT_AFTER) == {"notice": 1}


@pytest.mark.parametrize(
    ("blockers", "actor", "kind"),
    [(("release",), "person", "owner"), (("draft", "checks_running"), "ci", "running")],
    ids=["a person has it", "it runs"],
)
def test_a_next_step_that_is_outdated_for_a_moment_orders_nothing(
    ops: Ops, blockers: tuple[str, ...], actor: str, kind: str
) -> None:
    """Red before: a pass between a push to the base and the hub's next look at the pull request gave a wake with the
    general text for a step no session has."""
    scene = _idle(ops)
    _shown(ops, scene, *blockers, actor=actor, kind=kind)
    assert _sweep(ops, scene.ended) == {"left": 1}
    for minutes in (11, 25, 40):  # each time outdated anew, never for long
        at = scene.ended + timedelta(minutes=minutes)
        _base_moved(ops, scene)
        assert _sweep(ops, at) == {"left": 1}
        assert _sweep(ops, at + store.GUARD_AFTER - timedelta(minutes=1)) == {"left": 1}
        _shown(ops, scene, *blockers, actor=actor, kind=kind)
        assert _sweep(ops, at + store.GUARD_AFTER) == {"left": 1}
    assert _kinds(ops, scene) == []


def test_an_outdated_next_step_records_no_limit_without_a_step(ops: Ops) -> None:
    """Red before: the limit fell into the moment in which the step was not known, and named none."""
    scene = _idle(ops)
    _shown(ops, scene, "draft")
    at = _used_up(ops, scene)
    _base_moved(ops, scene)
    assert _sweep(ops, at) == {"left": 1}
    _shown(ops, scene, "draft")
    assert _sweep(ops, at + timedelta(minutes=1)) == {"limit": 1}
    assert _kinds(ops, scene)[-1] == ("limit", "draft")


@pytest.mark.parametrize("began", [timedelta(minutes=-55), timedelta(hours=2)], ids=["before the turn ended", "later"])
def test_a_check_run_is_lost_by_its_own_age(ops: Ops, began: timedelta) -> None:
    """Red before: its age was that of the task's last turn, so an old run was waited for too long and a run that had
    just begun woke the task."""
    scene = _idle(ops)
    started = scene.ended + began
    _check_runs(ops, scene, started)  # before the next step: a new check is a change of the pull request
    _shown(ops, scene, "draft", "checks_running", actor="ci", kind="running")
    lost = started + store.REPEAT_AFTER
    if lost - timedelta(minutes=1) > scene.ended + LATER:
        assert _sweep(ops, lost - timedelta(minutes=1)) == {"left": 1}
    assert _sweep(ops, max(lost, scene.ended + LATER) + timedelta(minutes=1)) == {"notice": 1}
    assert _kinds(ops, scene) == [("notice", "checks_running")]


@pytest.mark.parametrize(
    ("state", "blockers", "word"),
    [
        ("open", ("draft", "review2_missing"), "heavy_runs"),
        ("failure", ("draft", "checks_red", "review2_missing"), "heavy_rows"),
        ("success", ("draft", "review2_missing"), "review2_missing"),
    ],
)
def test_the_heavy_runs_and_their_rows_come_before_review_2(
    ops: Ops, state: str, blockers: tuple[str, ...], word: str
) -> None:
    """Red before: a head that owed its heavy runs was sent to Review 2, and one with a red row to its light checks."""
    scene = _idle(ops)
    _shown(ops, scene, *blockers)
    _rows(ops, scene, state)
    assert _sweep(ops, scene.ended + LATER) == {"notice": 1}
    [notice] = _notices(ops)
    assert pull.NEXT[word] in notice["text"]
    assert _kinds(ops, scene) == [("notice", word)]


def test_the_wakes_of_one_state_end_and_a_person_sees_it(ops: Ops) -> None:
    """An unchanged head whose task answers every wake. Red before: a wake every hour without end, and the task showed
    only what its pull request lacks. A restart of the hub (the position of the pass starts over) changes nothing."""
    scene = _idle(ops)
    _shown(ops, scene, "draft", "review1_missing")
    at = _used_up(ops, scene)
    assert _record(ops, scene) != UNFINISHED
    assert _sweep(ops, at) == {"limit": 1}
    assert _record(ops, scene) == UNFINISHED
    kinds = [("notice", "review1_missing")] * wakes.MAX_WAKES + [("limit", "review1_missing")]
    assert _kinds(ops, scene) == kinds
    for hours in (0, 1, 2, 48):
        jobs._after[0] = store.FIRST
        assert _sweep(ops, at + timedelta(hours=hours)) == {"left": 1}
    _recheck(ops)
    assert (_kinds(ops, scene), _record(ops, scene)) == (kinds, UNFINISHED)
    assert _steps(ops, scene.task) == ["notice", "delivered", "notice", "delivered", "limit"]
    assert _notices(ops) == []


def test_two_passes_at_once_record_the_limit_once(ops: Ops) -> None:
    scene = _idle(ops)
    _shown(ops, scene, "draft")
    at = _used_up(ops, scene)
    together = threading.Barrier(2)

    def decide() -> str:
        effects = Effects()
        together.wait(timeout=30)
        with transaction(ops.hub.pool) as connection:
            return store.step(connection, UUID(scene.repo), NUMBER, at, online_seconds=60, effects=effects).kind

    with ThreadPoolExecutor(max_workers=2) as executor:
        found = [item.result(timeout=60) for item in [executor.submit(decide) for _ in range(2)]]
    assert found.count("limit") == 1
    assert set(found) <= {"limit", "left", "busy"}
    assert [kind for kind, _step in _kinds(ops, scene)].count("limit") == 1


def test_a_head_somebody_else_moved_starts_no_new_state(ops: Ops) -> None:
    """Red before: every new head of another author woke the task again for the same open step."""
    scene = _idle(ops)
    _shown(ops, scene, "draft")
    at = _used_up(ops, scene)
    _moved(ops, scene, "draft")
    assert _sweep(ops, at) == {"limit": 1}
    assert _sweep(ops, at + AGAIN) == {"left": 1}


@pytest.mark.parametrize("role", wakes.BASE_TAKEN)
def test_a_head_that_only_took_the_base_in_starts_no_new_state(ops: Ops, role: str) -> None:
    """Red before: each merge of the base and its push gave the task its wakes again. Work of its own does."""
    scene = _idle(ops)
    _shown(ops, scene, "draft")
    at = _used_up(ops, scene)
    _head(ops, scene, role, at)
    if role == wakes.MERGED:  # a rebase moves the branch itself, a merge is committed and pushed
        _commit(ops, scene, at + timedelta(seconds=15))
        _head(ops, scene, "pushed", at + timedelta(seconds=30))
    _moved(ops, scene, "draft")
    assert _sweep(ops, at + LATER) == {"limit": 1}
    assert _record(ops, scene) == UNFINISHED
    _head(ops, scene, "pushed", at + timedelta(hours=1))
    assert _sweep(ops, at + timedelta(hours=1) + LATER) == {"notice": 1}


@pytest.mark.parametrize(
    ("role", "commits"),
    [("rebased", (60,)), (wakes.MERGED, (30, 60)), (wakes.MERGED, (-60, 30))],
    ids=["after a rebase", "after the merge", "before the merge"],
)
def test_a_repair_beside_the_base_is_progress(ops: Ops, role: str, commits: tuple[int, ...]) -> None:
    """Red before: the first push after the base was taken in never counted, so a task that repaired its pull request
    beside it met the limit. The commits are made `commits` seconds after the base was taken in."""
    scene = _idle(ops)
    _shown(ops, scene, "draft")
    at = _used_up(ops, scene)
    _head(ops, scene, role, at)
    for seconds in commits:
        _commit(ops, scene, at + timedelta(seconds=seconds))
    _head(ops, scene, "pushed", at + timedelta(seconds=90))
    _moved(ops, scene, "draft")
    assert _sweep(ops, at + timedelta(seconds=90) + LATER) == {"notice": 1}


def test_steps_that_take_turns_do_not_wake_a_task_for_ever(ops: Ops) -> None:
    """Red before: another open step always had wakes of its own."""
    scene = _idle(ops)
    at = scene.ended + LATER
    words = ("draft", "checks_red", "review1_missing")
    for number in range(wakes.MAX_TOTAL):
        _shown(ops, scene, words[number % len(words)])
        at, _text = _woken(ops, scene, at)
    _shown(ops, scene, "conflict")
    assert _sweep(ops, at) == {"limit": 1}
    assert _record(ops, scene) == UNFINISHED
    assert _sweep(ops, at + AGAIN) == {"left": 1}


def test_the_limit_of_a_closed_task_is_seen(ops: Ops) -> None:
    """Red before: the limit stood on a closed task, whose record says only that it is closed. It is opened again
    without a session; a person who closes it once more is not overruled."""
    scene = _idle(ops)
    _shown(ops, scene, "draft")
    at = _used_up(ops, scene)
    _session(ops, scene.session, "stopped", at - AGAIN)

    def close() -> None:
        answer = ops.scene.writer.browser.post(f"/v1/tasks/{scene.task}/close", json={})
        assert answer.status_code == 200, answer.text
        assert _task_state(ops, scene.task) == "closed"

    close()
    assert _sweep(ops, at) == {"limit": 1}
    assert (_task_state(ops, scene.task), _record(ops, scene)) == ("idle", UNFINISHED)
    assert len(_main_sessions(ops, scene.task)) == 1
    close()
    assert _sweep(ops, at + AGAIN) == {"left": 1}
    assert _task_state(ops, scene.task) == "closed"
    assert [kind for kind, _step in _kinds(ops, scene)].count("limit") == 1


@pytest.mark.parametrize("change", ["push", "person", "step"])
def test_progress_starts_the_wakes_anew(ops: Ops, change: str) -> None:
    """The task moved the head, a person wrote to it, or another step is open: a new state with wakes of its own, and
    the record of the old one ends."""
    scene = _idle(ops)
    _shown(ops, scene, "draft", "review1_missing")
    at = _used_up(ops, scene)
    assert _sweep(ops, at) == {"limit": 1}
    later = at + timedelta(minutes=1)
    if change == "push":
        _head(ops, scene, "pushed", later)
        _moved(ops, scene, "draft", "review1_missing")
    elif change == "person":
        _typed(ops, scene, later)
    else:
        _shown(ops, scene, "draft", "checks_red")
    assert _sweep(ops, later + LATER) == {"notice": 1}
    _recheck(ops)
    assert _record(ops, scene) != UNFINISHED
    open_step = "checks_red" if change == "step" else "review1_missing"
    assert _kinds(ops, scene)[-1] == ("notice", open_step)


def test_the_record_ends_with_the_pull_request(ops: Ops) -> None:
    """Nothing is written to the task when its pull request is closed: the recheck ends the record."""
    scene = _idle(ops)
    _shown(ops, scene, "draft")
    assert _sweep(ops, _used_up(ops, scene)) == {"limit": 1}
    ops.desk.execute("UPDATE hub.core_pull SET state = 'closed' WHERE repo_id = %s", scene.repo)
    assert _record(ops, scene) == UNFINISHED
    _recheck(ops)
    assert _record(ops, scene) != UNFINISHED


def test_the_record_ends_only_with_a_step_no_agent_has() -> None:
    assert all(attention_jobs._differs("pulls_unfinished", lack) for lack in NO_AGENT_STEP)
    assert not attention_jobs._differs("pulls_unfinished", "pull_review_missing")
    assert not attention_jobs._differs("pulls_unfinished", None)
    assert attention_jobs._differs("idle", "pull_review_missing")
    assert not attention_jobs._differs("idle", None)
    # the record of a failed task that does not say it: it begins with a step an agent has
    assert not any(attention_jobs._differs(attention_jobs._UNSAID, lack) for lack in NO_AGENT_STEP)
    assert attention_jobs._differs(attention_jobs._UNSAID, "pull_review_missing")
    assert attention_jobs._differs(attention_jobs._UNSAID, None)


@pytest.mark.parametrize("stored", ["none", "outdated"])
def test_without_a_present_next_step_the_notice_keeps_its_text_and_the_limit_holds(ops: Ops, stored: str) -> None:
    """One that stays outdated, while the base goes on moving, silences the task for no longer than `GUARD_AFTER`."""
    scene = _idle(ops)
    at = scene.ended + LATER
    if stored == "outdated":
        _shown(ops, scene, "release", actor="person", kind="owner")
        for minutes in (0, 4, 9):
            _base_moved(ops, scene)
            assert _sweep(ops, at + timedelta(minutes=minutes)) == {"left": 1}
        at += store.GUARD_AFTER
    at, text = _woken(ops, scene, at)
    assert text == pull.text("notice", REPO, NUMBER, HEAD, recorded=True)
    at, _text = _woken(ops, scene, at)
    assert _sweep(ops, at) == {"limit": 1}
    unknown = wakes.UNKNOWN
    assert _kinds(ops, scene) == [("notice", unknown), ("notice", unknown), ("limit", unknown)]
    assert not any("next_step" in row[3] for row in audit_rows(ops.desk, store.AUDIT))


def test_wakes_from_before_the_limit_do_not_use_it_up(ops: Ops) -> None:
    """The hourly notices the guard gave before the release keep no step. Red before: six of them were every wake of the
    pull request, so its first pass after the release recorded the limit and woke nobody again."""
    scene = _idle(ops)
    _shown(ops, scene, "draft")
    for minutes in range(wakes.MAX_TOTAL):
        at = scene.ended + timedelta(minutes=minutes)
        ops.desk.execute(
            "INSERT INTO hub.core_pull_order (id, org_id, repo_id, number, head_sha, task_id, kind, session_id,"
            " ordered_at, delivered_at, delivered_by) VALUES (%s, %s, %s, %s, %s, %s, 'notice', %s, %s, %s, %s)",
            str(uuid7()),
            ops.desk.org,
            scene.repo,
            NUMBER,
            HEAD,
            scene.task,
            scene.session,
            at,
            at,
            ops.device.id,
        )
    at = scene.ended + AGAIN
    for _ in range(wakes.MAX_WAKES):
        at, _text = _woken(ops, scene, at)
    assert _sweep(ops, at) == {"limit": 1}


def test_the_guard_holds_no_lock_a_review_waits_for(ops: Ops) -> None:
    """The registration of a review record holds the audit lock and takes the row of the pull request `FOR UPDATE`
    (`agent_hub.pulls.records.PULL`), while the guard writes its first wait and then takes the audit lock. Red before:
    the foreign key of `hub.core_pull_wait` locked that row to the end of the guard's transaction, so each waited for
    the other."""
    scene = _idle(ops)
    _shown(ops, scene, "draft", "checks_running", actor="ci", kind="running")
    [(pull_id,)] = ops.desk.rows("SELECT id FROM hub.core_pull WHERE repo_id = %s", scene.repo)
    with transaction(ops.hub.pool) as guard:
        assert wakes.seen(guard, pull_id, scene.ended) is not None
        assert guard.execute("SELECT count(*) FROM hub.core_pull_wait").fetchone() == (1,)
        with transaction(ops.hub.pool) as review:
            row = review.execute("SELECT id FROM hub.core_pull WHERE id = %s FOR UPDATE NOWAIT", (pull_id,)).fetchone()
        assert row == (pull_id,)


def test_a_held_audit_lock_neither_holds_the_sweep_nor_loses_an_order(ops: Ops) -> None:
    """ADR-4716 section 7. Red before: the pass waited for the audit lock without a bound."""
    scene = _idle(ops)
    _shown(ops, scene, "draft")
    at = scene.ended + LATER
    with held(ops.hub.pool):
        assert brief(lambda: _sweep(ops, at)) == {}
    assert jobs.LEFT.left() == {(UUID(scene.repo), NUMBER): 1}
    assert _kinds(ops, scene) == []
    assert _sweep(ops, at) == {"notice": 1}
    assert jobs.LEFT.left() == {}
    assert _kinds(ops, scene) == [("notice", "draft")]


def test_the_sweep_gives_every_order_once_while_writers_queue_for_the_audit_lock(ops: Ops) -> None:
    """ADR-4716 section 7: the audit lock is never free and several writers wait for it; every pull request gets its
    notice all the same, and none a second one. Red before: a decision only tried the lock, so it ended as `busy`
    and was not left over for a pass that waits longer."""
    scenes = [_idle(ops, name=f"{REPO}-{index}") for index in range(3)]
    for scene in scenes:
        _shown(ops, scene, "draft")
    at = scenes[-1].ended + LATER
    with queued(ops.hub.config.database):
        passes_until(lambda: all(_kinds(ops, scene) for scene in scenes), lambda: _sweep(ops, at))
    assert _sweep(ops, at) == {"told": len(scenes)}
    assert jobs.LEFT.left() == {}
    assert [_kinds(ops, scene) for scene in scenes] == [[("notice", "draft")]] * len(scenes)


def test_a_pull_request_left_over_is_decided_although_the_pass_went_on(
    ops: Ops, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The next pass starts after the last pull request of this one, and takes what this one left over with it."""
    scene = _idle(ops)
    _shown(ops, scene, "draft")
    at = scene.ended + LATER
    monkeypatch.setattr(jobs, "SWEEP_LIMIT", 1)
    with held(ops.hub.pool):
        assert _sweep(ops, at) == {}
    assert jobs._after[0] == (UUID(scene.repo), NUMBER)
    assert _sweep(ops, at) == {"notice": 1}


def test_a_pull_request_that_was_closed_meanwhile_waits_anew(ops: Ops) -> None:
    """Red before: no pass saw the closed pull request, so its wait from before the close counted as lost at once when
    it was opened again at the same head."""
    scene = _idle(ops)
    _shown(ops, scene, "draft", "checks_running", actor="ci", kind="running")
    assert _sweep(ops, scene.ended) == {"left": 1}
    state = "UPDATE hub.core_pull SET state = %s WHERE repo_id = %s"
    ops.desk.execute(state, "closed", scene.repo)
    assert _sweep(ops, scene.ended + timedelta(hours=1)) == {}
    ops.desk.execute(state, "open", scene.repo)
    again = scene.ended + timedelta(hours=5)
    _opened_again(ops, scene, again)
    _shown(ops, scene, "draft", "checks_running", actor="ci", kind="running")
    seen = again + timedelta(minutes=1)
    for minutes in (0, 59):
        assert _sweep(ops, seen + timedelta(minutes=minutes)) == {"left": 1}
    assert _waits(ops) == (HEAD, "checks_running", seen)
    assert _sweep(ops, seen + store.REPEAT_AFTER) == {"notice": 1}


def test_a_merge_the_hub_holds_itself_wakes_nobody_for_an_hour(ops: Ops) -> None:
    """Red before: a finished head the hub had yet to judge woke its session, which can do nothing about it."""
    scene = _idle(ops)
    _shown(ops, scene, hold=("fresh_facts", "facts_waiting"))
    for minutes in (0, 11, 59):
        assert _sweep(ops, scene.ended + timedelta(minutes=minutes)) == {"left": 1}
    assert _sweep(ops, scene.ended + store.REPEAT_AFTER) == {"notice": 1}
    [notice] = _notices(ops)
    assert "The condition that holds it: `fresh_facts`, `facts_waiting`." in notice["text"]


def test_a_notice_names_the_condition_that_holds_the_merge(ops: Ops) -> None:
    """Red before: the notice said only that some condition of the merge is not met."""
    scene = _idle(ops)
    _shown(ops, scene, hold=("github_approvals", "approvals_missing"))
    assert _sweep(ops, scene.ended + LATER) == {"notice": 1}
    [notice] = _notices(ops)
    assert "The condition that holds it: `github_approvals`, `approvals_missing`." in notice["text"]
    assert _kinds(ops, scene) == [("notice", "merge")]


def test_a_refused_row_is_told_beyond_the_limit(ops: Ops) -> None:
    """The session never heard of it, so the wakes before could not have named it (ADR-1517 section 9)."""
    scene = _idle(ops)
    _shown(ops, scene, "draft")
    at = _used_up(ops, scene)
    assert _sweep(ops, at) == {"limit": 1}
    row = ("web", ignores.UNNAMED)
    _refused(ops, scene.repo, row)
    assert _sweep(ops, at) == {"notice": 1}
    assert ignores.told([row]) in _delivered(ops, scene.session, at)["text"]
    assert "notice" not in _sweep(ops, at + timedelta(minutes=1))


def _left_by_the_hub(
    ops: Ops,
    scene: Scene,
    at: datetime,
    repo: str = REPO,
    *,
    task: str | None = None,
    state: str = "off",
    others: bool = False,
) -> None:
    """The mode `coordinator` of the task (or of another one, `task`) went to `state` at `at`, after the hub had driven
    the pull request of `repo` for it, as its newest one or among its `others`."""
    writer = ops.scene.writer.id
    driven = {"repo": repo, "number": NUMBER}
    ops.desk.execute(
        "INSERT INTO hub.task_mode (task_id, mode, version, state, chosen_by, way, changed_at, changed_by, reason,"
        " driver_state) VALUES (%s, 'coordinator', 1, %s, %s, 'web', %s, %s, %s, %s)",
        task or scene.task,
        state,
        writer,
        at,
        writer,
        "person" if state == "off" else None,
        json.dumps({coordinator.OTHERS: {coordinator.key_of(repo, NUMBER): driven}} if others else driven),
    )


@pytest.mark.parametrize("held", ["limit", "person", "outdated"])
def test_a_pull_request_the_hub_left_is_told_whoever_has_its_step(ops: Ops, held: str) -> None:
    """The session believes that the hub leads (ADR-1517 section 13), so the word comes once, beyond the limit, while a
    person has the next step and while the stored step is outdated, as after every switch-off."""
    scene = _idle(ops)
    at = scene.ended + LATER
    if held == "limit":
        _shown(ops, scene, "draft")
        at = _used_up(ops, scene)
        assert _sweep(ops, at) == {"limit": 1}
    else:
        _shown(ops, scene, "release", actor="person", kind="owner")
        if held == "outdated":
            _base_moved(ops, scene)
        assert _sweep(ops, at) == {"left": 1}
    at += timedelta(minutes=1)
    _left_by_the_hub(ops, scene, at)
    assert _sweep(ops, at) == {"notice": 1}
    text = _delivered(ops, scene.session, at)["text"]
    assert pull.LEFT_BY_HUB in text
    assert ("Its next step: " in text) is (held != "outdated")
    assert "notice" not in _sweep(ops, at + timedelta(minutes=1))


@pytest.mark.parametrize("held", ["person", "runs", "outdated", "limit"])
@pytest.mark.parametrize("closed", [False, True], ids=["an ended session", "a closed task"])
def test_a_new_session_of_a_left_pull_request_needs_a_step_of_a_session(ops: Ops, held: str, *, closed: bool) -> None:
    """It never believed that the hub leads (ADR-1517 section 13), so nothing starts for it while a person has the next
    step, while something runs, while the stored step is outdated or beyond the limit, and a closed task stays closed.
    Once a session has the step, the start does not wait for the hour. Red before: a new session at once."""
    scene = _idle(ops)
    _shown(ops, scene, "draft")
    _session(ops, scene.session, "stopped", scene.ended)
    at = scene.ended + LATER
    assert _sweep(ops, at) == {"start": 1}
    _session(ops, _main_sessions(ops, scene.task)[-1][0], "failed", at)
    at += LATER
    assert _sweep(ops, at) == {"gave_up": 1}
    if held == "limit":
        at += store.REPEAT_AFTER
        assert _sweep(ops, at) == {"start": 1}
        _session(ops, _main_sessions(ops, scene.task)[-1][0], "failed", at)
        at += AGAIN
        assert _sweep(ops, at) == {"limit": 1}
    elif held == "runs":
        _shown(ops, scene, "draft", "checks_running", actor="ci", kind="running")
    else:
        _shown(ops, scene, "release", actor="person", kind="owner")
    if closed:
        ops.desk.execute("UPDATE hub.task SET state = 'closed', closed_at = now() WHERE id = %s", scene.task)
    _left_by_the_hub(ops, scene, at)
    if held == "outdated":
        _base_moved(ops, scene)
    at += timedelta(minutes=1)
    before = (_task_state(ops, scene.task), _main_sessions(ops, scene.task))
    assert _sweep(ops, at) == {"left": 1}
    assert (_task_state(ops, scene.task), _main_sessions(ops, scene.task)) == before
    _shown(ops, scene, "conflict")
    assert _sweep(ops, at) == {"start": 1}


@pytest.mark.parametrize("reader", ["a resting session", "an ended session", "a closed task"])
def test_the_first_order_after_the_hub_left_waits_for_no_base_merge(ops: Ops, reader: str) -> None:
    """While the hub takes the base in (ADR-1517 section 11) nothing is ordered, but the first order after the hub
    stopped leading is given all the same (section 13): the notice, or the start for a task without a session."""
    scene = _idle(ops, unchanged=True)
    _shown(ops, scene, "draft")
    at = scene.ended + LATER
    _asked(ops, "base_taking")
    if reader != "a resting session":
        _session(ops, scene.session, "stopped", scene.ended)
    if reader == "a closed task":
        ops.desk.execute("UPDATE hub.task SET state = 'closed', closed_at = now() WHERE id = %s", scene.task)
    assert _sweep(ops, at) == {"left": 1}
    _left_by_the_hub(ops, scene, at)
    at += timedelta(minutes=1)
    if reader == "a resting session":
        assert _sweep(ops, at) == {"notice": 1}
        assert pull.LEFT_BY_HUB in _delivered(ops, scene.session, at)["text"]
    else:
        assert _sweep(ops, at) == {"start": 1}


SILENCES = "SELECT silent_since FROM hub.core_pull_order WHERE kind = 'unheard' ORDER BY ordered_at"


@pytest.mark.parametrize("led", ["own", "own older", "other task", "closed task"])
def test_a_notice_that_waited_while_the_hub_led_is_no_silence(ops: Ops, led: str) -> None:
    """The hub lists no order of a pull request it leads, for the task or for another one, so the device could not take
    it. Red before: the device counted as silent since the order as soon as the hub left."""
    scene = _idle(ops)
    _shown(ops, scene, "draft")
    ordered = scene.ended + LATER
    assert _sweep(ops, ordered) == {"notice": 1}
    left = ordered + timedelta(hours=3)
    if led in ("own", "own older"):
        _left_by_the_hub(ops, scene, left, others=led == "own older")
    else:
        other, _other_session = ops.session()
        _link(ops, scene.repo, other, None)
        if led == "other task":
            _left_by_the_hub(ops, scene, left, task=other)
        else:  # its mode stays on
            _left_by_the_hub(ops, scene, ordered, task=other, state="on")
            ops.desk.execute("UPDATE hub.task SET state = 'closed', closed_at = %s WHERE id = %s", left, other)
    for minutes in (1, 59):
        assert _sweep(ops, left + timedelta(minutes=minutes)) == {"told": 1}
    assert _record(ops, scene) != UNHEARD
    assert _sweep(ops, left + store.REPEAT_AFTER) == {"unheard": 1}
    assert ops.desk.rows(SILENCES) == [(left,)]


def test_a_silence_before_the_lead_does_not_go_on_after_it(ops: Ops) -> None:
    """The device was silent, the hub led, the head moved, and the hub left: the silence at the new head begins with
    the end of the lead. Red before: with the first order, hours before."""
    scene = _idle(ops)
    _shown(ops, scene, "draft")
    ordered = scene.ended + LATER
    assert _sweep(ops, ordered) == {"notice": 1}
    assert _sweep(ops, ordered + store.REPEAT_AFTER) == {"unheard": 1}
    left = ordered + timedelta(hours=3)
    _moved(ops, scene, "draft")
    _left_by_the_hub(ops, scene, left)
    assert _sweep(ops, left) == {"notice": 1}
    assert _sweep(ops, left + timedelta(minutes=59)) == {"told": 1}
    assert _sweep(ops, left + store.REPEAT_AFTER) == {"unheard": 1}
    assert ops.desk.rows(SILENCES) == [(ordered,), (left,)]


def test_a_word_taken_back_with_its_former_task_is_still_owed(ops: Ops) -> None:
    """Another task becomes responsible before a device took the word that the hub stopped leading, so the word is taken
    back and told nobody. Once the first task is responsible again it gets the word, although a person has the step."""
    scene = _titled(ops)
    _shown(ops, scene, "release", actor="person", kind="owner")
    at = scene.ended + LATER
    _left_by_the_hub(ops, scene, at)
    assert _sweep(ops, at) == {"notice": 1}
    task, session = _adopted(ops, scene)
    at += timedelta(minutes=1)
    assert _sweep(ops, at) == {"left": 1}
    assert _steps(ops, scene.task) == ["notice", "retired"]
    assert _notices(ops) == []
    _session(ops, session, "idle", at)
    _closed(ops, task)
    at += timedelta(minutes=1)
    assert _sweep(ops, at) == {"notice": 1}
    assert pull.LEFT_BY_HUB in _delivered(ops, scene.session, at)["text"]
    assert "notice" not in _sweep(ops, at + timedelta(minutes=1))


def test_a_word_whose_head_moved_before_it_was_handed_is_still_owed(ops: Ops) -> None:
    """Red before: the word of the earlier head counted as told, so while a person had the next step the session never
    learnt that the hub no longer leads."""
    scene = _idle(ops)
    _shown(ops, scene, "release", actor="person", kind="owner")
    at = scene.ended + LATER
    _left_by_the_hub(ops, scene, at)
    assert _sweep(ops, at) == {"notice": 1}
    _moved(ops, scene)
    _shown(ops, scene, "release", actor="person", kind="owner")
    at += timedelta(minutes=1)
    assert _sweep(ops, at) == {"notice": 1}
    assert _steps(ops, scene.task) == ["notice", "retired", "notice"]
    notice = _delivered(ops, scene.session, at)
    assert pull.LEFT_BY_HUB in notice["text"]
    assert NEXT_HEAD[:12] in notice["text"]
    assert "notice" not in _sweep(ops, at + timedelta(minutes=1))


def _started(ops: Ops, scene: Scene, at: datetime) -> str:
    """The newest session of the task, which the hub started, rests on the measured device since `at`."""
    session = str(_main_sessions(ops, scene.task)[-1][0])
    ops.desk.execute("UPDATE hub.session SET device_id = %s WHERE id = %s", ops.device.id, session)
    _session(ops, session, "idle", at)
    return session


def test_a_word_whose_session_failed_before_it_was_handed_is_still_owed(ops: Ops) -> None:
    """The new session does not wait for the hour of the start before. Red before: the word of the failed session
    counted as told."""
    scene = _idle(ops)
    _shown(ops, scene, "draft")
    _session(ops, scene.session, "stopped", scene.ended)
    at = scene.ended + LATER
    assert _sweep(ops, at) == {"start": 1}
    session = _started(ops, scene, at)
    _delivered(ops, session, at)
    at += timedelta(minutes=1)
    _left_by_the_hub(ops, scene, at)
    assert _sweep(ops, at) == {"notice": 1}
    _session(ops, session, "failed", at)
    at += LATER
    assert _sweep(ops, at) == {"gave_up": 1}
    assert _sweep(ops, at) == {"start": 1}
    assert _steps(ops, scene.task) == ["start", "delivered", "notice", "retired", "gave_up", "start"]
    assert _sweep(ops, at + timedelta(minutes=1)) != {"start": 1}


@pytest.mark.parametrize("over", ["done", "runs"])
def test_a_start_taken_back_for_its_step_gives_its_session_no_word(ops: Ops, over: str) -> None:
    """A new session never believed that the hub leads (ADR-1517 section 13). Red before: once its start was taken back
    it got the word, although a person had the next step or something ran."""
    scene = _idle(ops)
    _shown(ops, scene, "draft")
    _session(ops, scene.session, "stopped", scene.ended)
    at = scene.ended + LATER
    _left_by_the_hub(ops, scene, at)
    assert _sweep(ops, at) == {"start": 1}
    _started(ops, scene, at)
    if over == "done":
        _shown(ops, scene, "release", actor="person", kind="owner")
    else:
        _shown(ops, scene, "draft", "checks_running", actor="ci", kind="running")
    assert _sweep(ops, at + LATER) == {"left": 1}
    assert _steps(ops, scene.task) == ["start", "retired"]
    assert _notices(ops) == []


def _start_taken_back(ops: Ops, scene: Scene, at: datetime) -> datetime:
    """The guard starts a session for the task at `at`, and takes its start back before a device took it, since checks
    run by then: the time of that."""
    assert _sweep(ops, at) == {"start": 1}
    _started(ops, scene, at)
    _shown(ops, scene, "draft", "checks_running", actor="ci", kind="running")
    at += LATER
    assert _sweep(ops, at) == {"left": 1}
    assert _steps(ops, scene.task) == ["start", "retired"]
    return at


def test_a_start_of_another_task_taken_back_leaves_the_word_owed(ops: Ops) -> None:
    """The hub stopped leading the pull request for a task while another one was responsible, whose start was taken
    back. Once the first task is responsible again it gets the word, although a person has the step, and the next pass
    leaves it on offer. Red before: the start of the other task counted as told."""
    scene = _titled(ops)
    other, session = _adopted(ops, scene)
    _session(ops, session, "stopped", scene.ended)
    _shown(ops, scene, "draft")
    at = scene.ended + LATER
    _left_by_the_hub(ops, scene, at)
    at = _start_taken_back(ops, Scene(other, session, scene.repo, scene.ended), at)
    _closed(ops, other)
    _shown(ops, scene, "release", actor="person", kind="owner")
    at += timedelta(minutes=1)
    assert _sweep(ops, at) == {"notice": 1}
    at += timedelta(minutes=1)
    assert _sweep(ops, at) == {"told": 1}
    assert _steps(ops, scene.task) == ["notice"]
    notice = _delivered(ops, scene.session, at)
    assert notice["session_id"] == scene.session
    assert pull.LEFT_BY_HUB in notice["text"]
    assert "notice" not in _sweep(ops, at + timedelta(minutes=1))


def test_a_start_of_the_task_itself_taken_back_ends_its_debt(ops: Ops) -> None:
    """Also after another task was responsible in between: the new session never believed that the hub leads, so it gets
    no word while a person has the step."""
    scene = _titled(ops)
    _session(ops, scene.session, "stopped", scene.ended)
    _shown(ops, scene, "draft")
    at = scene.ended + LATER
    _left_by_the_hub(ops, scene, at)
    at = _start_taken_back(ops, scene, at)
    other, session = _adopted(ops, scene)
    _session(ops, session, "idle", at)
    _closed(ops, other)
    _shown(ops, scene, "release", actor="person", kind="owner")
    assert _sweep(ops, at + timedelta(minutes=1)) == {"left": 1}
    assert _steps(ops, scene.task) == ["start", "retired"]
    assert _notices(ops) == []


def test_the_device_is_told_again_of_the_word_also_while_something_runs(ops: Ops, published: MemoryPublisher) -> None:
    """The word that the hub stopped leading stays on offer whoever has the step, so a pass that finds it not taken
    names its device again, where every other notice would be kept back."""
    scene = _idle(ops)
    _shown(ops, scene, "draft")
    at = scene.ended + LATER
    _left_by_the_hub(ops, scene, at)
    assert _sweep(ops, at) == {"notice": 1}
    published.clear()
    _shown(ops, scene, "draft", "checks_running", actor="ci", kind="running")
    assert _sweep(ops, at + timedelta(minutes=1)) == {"told": 1}
    assert [item.audience.id for item in published.items() if item.frame == NOTICE_HINT] == [UUID(ops.device.id)]
    assert len(_notices(ops)) == 1


def test_a_device_that_could_not_take_the_word_is_not_silent(ops: Ops) -> None:
    """An operation of the task hides the word that the hub stopped leading until a second before the hour, while a
    person has the next step: the device had no time to take it. Red while the word alone counted from its order on."""
    scene = _idle(ops)
    _shown(ops, scene, "release", actor="person", kind="owner")
    at = scene.ended + LATER
    _left_by_the_hub(ops, scene, at)
    assert _sweep(ops, at) == {"notice": 1}
    running = _running(ops, scene, at)
    assert _notices(ops) == []
    assert _sweep(ops, at + timedelta(minutes=1)) == {"left": 1}
    ended = at + store.REPEAT_AFTER - timedelta(seconds=1)
    ops.desk.execute("UPDATE hub.operation SET state = 'succeeded', finished_at = %s WHERE id = %s", ended, running)
    assert _sweep(ops, at + store.REPEAT_AFTER) == {"left": 1}
    assert _record(ops, scene) != UNHEARD
    assert _kinds(ops, scene) == [("notice", "release")]
    assert pull.LEFT_BY_HUB in _delivered(ops, scene.session, at)["text"]


@pytest.mark.parametrize("waits", ["person", "runs"])
def test_a_refused_row_waits_for_a_person_or_a_run_as_well(ops: Ops, waits: str) -> None:
    """Red before: an order beyond the limit skipped these checks too, so the session was woken for a row while only a
    person had the next step or a check ran."""
    scene = _idle(ops)
    if waits == "person":
        _shown(ops, scene, "release", actor="person", kind="owner")
    else:
        _shown(ops, scene, "draft", "checks_running", actor="ci", kind="running")
    row = ("web", ignores.UNNAMED)
    _refused(ops, scene.repo, row)
    at = scene.ended + LATER
    assert _sweep(ops, at) == {"left": 1}
    assert _kinds(ops, scene) == []
    _shown(ops, scene, "draft")
    assert _sweep(ops, at) == {"notice": 1}
    assert ignores.told([row]) in _delivered(ops, scene.session, at)["text"]


def test_a_merge_freeze_wakes_nobody_until_it_ends(ops: Ops) -> None:
    """Only a person ends it. Red before: the session was told twice to meet the condition, then the limit said that it
    had stopped although work was open."""
    scene = _idle(ops)
    _shown(ops, scene, hold=("no_freeze", "frozen"))
    at = scene.ended + LATER
    for hours in (0, 1, 30):
        assert _sweep(ops, at + timedelta(hours=hours)) == {"left": 1}
    assert _kinds(ops, scene) == []
    _shown(ops, scene)
    assert _sweep(ops, at + timedelta(hours=30)) == {"notice": 1}


def test_an_order_whose_step_was_done_is_replaced_before_it_is_handed(ops: Ops) -> None:
    """A device that fetches late. Red before: it still got the order to run Review 1, which had passed meanwhile."""
    scene = _idle(ops)
    _shown(ops, scene, "draft", "review1_missing")
    at = scene.ended + LATER
    assert _sweep(ops, at) == {"notice": 1}
    _shown(ops, scene, "draft", "review2_missing")
    assert _notices(ops) == []
    assert _steps(ops, scene.task) == ["notice"]  # the listing writes nothing
    assert _sweep(ops, at + timedelta(minutes=1)) == {"notice": 1}
    [notice] = _notices(ops)
    assert pull.NEXT["review2_missing"] in notice["text"]
    assert _steps(ops, scene.task) == ["notice", "retired", "notice"]
    assert [row[3].get("next_step") for row in audit_rows(ops.desk, store.AUDIT)] == [
        "review1_missing",
        "review1_missing",
        "review2_missing",
    ]
    retired = ops.desk.rows("SELECT retired_at, delivered_at FROM hub.core_pull_order ORDER BY ordered_at, id")
    assert retired == [(at + timedelta(minutes=1), None), (None, None)]


_FORMER_LISTING = (
    "SELECT o.id, o.kind, o.session_id, o.number, o.head_sha, r.full_name, o.review2_model, r.coordinated, o.next_step,"
    " (SELECT f.facts -> 'check_details' -> 'ignores' FROM hub.core_pull_facts f WHERE f.repo_id = o.repo_id"
    " AND f.number = o.number AND f.head_sha = o.head_sha),"
    " (SELECT ARRAY[h.merge_hold ->> 'kind', h.merge_hold #>> '{found,code}'] FROM hub.core_pull_shown h"
    " WHERE h.pull_id = p.id AND h.changed_at = coalesce(p.changed_at, p.read_at)) FROM hub.session s"
    " JOIN hub.core_pull_order o ON o.session_id = s.id AND o.delivered_at IS NULL AND o.kind IN ('notice', 'start')"
    " JOIN hub.task t ON t.id = o.task_id AND t.state <> 'closed' JOIN hub.core_repo r ON r.id = o.repo_id"
    " JOIN hub.core_pull p ON p.repo_id = o.repo_id AND p.number = o.number AND p.state = 'open'"
    " AND p.head_sha = o.head_sha WHERE s.device_id = %s AND s.depth = 0 AND s.state IN ('idle', 'suspended')"
    " AND NOT EXISTS (SELECT 1 FROM hub.pull_person_wait pw WHERE pw.pull_id = p.id AND pw.ended_at IS NULL)"
    " AND NOT EXISTS (SELECT 1 FROM hub.task_mode m WHERE m.task_id = o.task_id AND m.mode = 'coordinator'"
    " AND m.state = 'on' AND NOT (EXISTS (SELECT 1 FROM hub.task_mode hm"
    " CROSS JOIN LATERAL jsonb_each(coalesce(hm.driver_state -> 'others', '{}'::jsonb)) ho"
    " WHERE hm.task_id = o.task_id AND hm.mode = 'coordinator' AND hm.state = 'on' AND left(ho.key, 5) = 'link:'"
    " AND ((ho.value ->> 'repo' = r.full_name AND ho.value ->> 'number' = (o.number)::text)"
    " OR EXISTS (SELECT 1 FROM hub.core_pull_task hc JOIN hub.pr_involvement hi ON hi.id = hc.id"
    " WHERE hc.repo_id = o.repo_id AND hc.number = o.number AND ho.key = ('link:' || hi.epoch || ':' || hi.tag))))"
    " OR EXISTS (SELECT 1 FROM hub.core_pull lp WHERE lp.repo_id = o.repo_id AND lp.number = o.number"
    " AND coalesce(lp.changed_files = 0 AND lp.changed_files_head = lp.head_sha, false))))"
    " AND s.id = (SELECT n.id FROM hub.session n WHERE n.task_id = s.task_id AND n.depth = 0"
    " ORDER BY n.created_at DESC, n.id DESC LIMIT 1) ORDER BY o.ordered_at, o.id LIMIT %s"
)
"""The listing of the release before `retired_at`, word for word (`agent_hub.notices.pull._OPEN` of 9c9efae3): during a
deployment a hub of that release may still serve devices on the present schema."""


def _former_prompts(ops: Ops) -> list[str]:
    """The prompts the hub of the release before `retired_at` hands the device now."""
    return [str(prompt_id(row[0], row[2])) for row in ops.desk.rows(_FORMER_LISTING, ops.device.id, 100)]


def _prompts(ops: Ops) -> list[str]:
    return [notice["prompt_id"] for notice in _notices(ops)]


def test_a_hub_of_the_release_before_lists_no_order_that_was_taken_back(ops: Ops) -> None:
    """A device that asks both hubs of a deployment in turn. Red before: the former one listed the retired order beside
    the one that replaced it, each with a prompt of its own, so the session could be told to run Review 1 again."""
    scene = _idle(ops)
    _shown(ops, scene, "draft", "review1_missing")
    at = scene.ended + LATER
    assert _sweep(ops, at) == {"notice": 1}
    [obsolete] = _prompts(ops)
    assert _former_prompts(ops) == [obsolete]
    _shown(ops, scene, "draft", "review2_missing")
    assert _sweep(ops, at + timedelta(minutes=1)) == {"notice": 1}
    [replacement] = _prompts(ops)
    assert replacement != obsolete
    for _ in range(2):
        assert _former_prompts(ops) == [replacement]
        assert _prompts(ops) == [replacement]
    _shown(ops, scene, "draft", "checks_running", actor="ci", kind="running")
    assert _sweep(ops, at + timedelta(minutes=2)) == {"left": 1}  # retired, and nothing replaces it
    assert _former_prompts(ops) == []
    assert _prompts(ops) == []
    kept = ops.desk.rows("SELECT session_id, retired_session::text FROM hub.core_pull_order")
    assert kept == [(None, scene.session), (None, scene.session)]


_FORMER_RETIRE = (
    "UPDATE hub.core_pull_order SET retired_at = %s WHERE id IN (SELECT id FROM hub.core_pull_order WHERE id = ANY(%s)"
    " AND delivered_at IS NULL AND retired_at IS NULL FOR UPDATE SKIP LOCKED) RETURNING id"
)
"""The retirement of the releases that know `retired_at` and not `retired_session`, word for word (`store._RETIRE` of
aaacb268): it runs unchanged on the present schema."""


def test_an_order_a_guard_without_the_retired_session_took_back_is_listed_by_the_oldest_hub_alone(
    ops: Ops, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The pairs of releases ADR-1517 section 10 names: an order retired by such a guard keeps its session. Every hub
    that reads `retired_at` lists the replacement alone, one from before lists both, also after a pass of the present
    guard. The report of the retired one still counts, and then it is listed by none."""
    scene = _idle(ops)
    _shown(ops, scene, "draft", "review1_missing")
    at = scene.ended + LATER
    assert _sweep(ops, at) == {"notice": 1}
    [taken] = _notices(ops)
    _shown(ops, scene, "draft", "review2_missing")
    with monkeypatch.context() as former:
        former.setattr(store, "_RETIRE", _FORMER_RETIRE)
        assert _sweep(ops, at + timedelta(minutes=1)) == {"notice": 1}
    [replacement] = _prompts(ops)
    assert replacement != taken["prompt_id"]
    assert _former_prompts(ops) == [taken["prompt_id"], replacement]
    assert _sweep(ops, at + timedelta(minutes=2)) == {"told": 1}
    assert _former_prompts(ops) == [taken["prompt_id"], replacement]
    assert _prompts(ops) == [replacement]
    assert _post(ops, taken["id"], scene.session, covers=taken["covers"]).json() == {"state": "delivered"}
    assert _former_prompts(ops) == [replacement]
    assert _prompts(ops) == [replacement]


def test_an_order_that_was_taken_back_still_says_that_the_device_is_silent(ops: Ops) -> None:
    """It was on offer for longer than `GUARD_AFTER`, so the silence began with it and not with its replacement."""
    scene = _idle(ops)
    _shown(ops, scene, "draft", "review1_missing")
    ordered = scene.ended + LATER
    assert _sweep(ops, ordered) == {"notice": 1}
    _shown(ops, scene, "draft", "review2_missing")
    assert _sweep(ops, ordered + timedelta(minutes=40)) == {"notice": 1}
    at = ordered + store.REPEAT_AFTER
    assert _sweep(ops, at) == {"unheard": 1}
    assert ops.desk.rows("SELECT silent_since FROM hub.core_pull_order WHERE kind = 'unheard'") == [(ordered,)]
    assert _record(ops, scene) == UNHEARD
    _shown(ops, scene, "draft", "checks_running", actor="ci", kind="running")
    assert _sweep(ops, at + timedelta(minutes=1)) == {"left": 1}
    with ops.hub.pool.connection() as connection:  # the newest notice is a retired one now, and nobody took it
        assert wakes.silent_since(connection, UUID(scene.task), UUID(scene.session)) == ordered


def test_an_order_that_was_taken_back_is_no_wake(ops: Ops) -> None:
    """Red before: the order stayed on offer while the checks ran, and no other one followed for an hour."""
    scene = _idle(ops)
    at = scene.ended + LATER
    for _ in range(wakes.MAX_WAKES + 1):
        _shown(ops, scene, "draft", "review1_missing")
        assert _sweep(ops, at) == {"notice": 1}
        assert len(_notices(ops)) == 1
        _shown(ops, scene, "draft", "checks_running", actor="ci", kind="running")
        assert _notices(ops) == []
        at += timedelta(minutes=1)
        assert _sweep(ops, at) == {"left": 1}
        assert _steps(ops, scene.task)[-1] == "retired"
        at += timedelta(minutes=1)
    _shown(ops, scene, "draft", "review1_missing")
    for _ in range(wakes.MAX_WAKES):
        at, _text = _woken(ops, scene, at)
    assert _sweep(ops, at) == {"limit": 1}


def test_a_push_to_the_base_keeps_the_order_of_a_finished_head(ops: Ops) -> None:
    """Every push to the base asks GitHub for the merge state again: the order is kept back for that moment, not
    replaced each time."""
    scene = _idle(ops)
    _shown(ops, scene, "draft")
    at = scene.ended + LATER
    assert _sweep(ops, at) == {"notice": 1}
    _shown(ops, scene, "draft", "merge_state")
    assert _notices(ops) == []
    assert _sweep(ops, at + timedelta(minutes=1)) == {"told": 1}
    _shown(ops, scene, "draft")
    assert len(_notices(ops)) == 1
    assert _steps(ops, scene.task) == ["notice"]


def test_a_late_report_of_an_order_that_was_taken_back_still_counts(ops: Ops) -> None:
    """The device had fetched the notice a moment before: its session did get it, so it is one of its wakes."""
    scene = _idle(ops)
    _shown(ops, scene, "draft", "review1_missing")
    at = scene.ended + LATER
    assert _sweep(ops, at) == {"notice": 1}
    [taken] = _notices(ops)
    _shown(ops, scene, "draft", "review2_missing")
    assert _sweep(ops, at) == {"notice": 1}
    assert _post(ops, taken["id"], scene.session, covers=taken["covers"]).json() == {"state": "delivered"}
    [(both, *sessions)] = ops.desk.rows(
        "SELECT retired_at IS NOT NULL AND delivered_at IS NOT NULL, session_id::text, retired_session"
        " FROM hub.core_pull_order WHERE id = %s",
        taken["id"],
    )
    assert both
    assert sessions == [scene.session, None]  # the order is the session's again
    again = _post(ops, taken["id"], scene.session, covers=taken["covers"])
    assert again.json() == {"state": "delivered"}  # a repeated report changes nothing
    assert _steps(ops, scene.task) == ["notice", "retired", "notice", "delivered"]
    _delivered(ops, scene.session, at)
    _shown(ops, scene, "draft", "review1_missing")
    at += AGAIN
    assert _sweep(ops, at) == {"notice": 1}
    _delivered(ops, scene.session, at)
    assert _sweep(ops, at + AGAIN) == {"limit": 1}  # the second wake for Review 1 was the last one


def _running(ops: Ops, scene: Scene, at: datetime) -> str:
    """An operation of the resting session that runs since `at`."""
    running = str(uuid7())
    ops.desk.execute(
        "INSERT INTO hub.operation (id, org_id, wg_id, task_id, session_id, device_id, actor_id, type, state,"
        " created_at) VALUES (%s, %s, %s, %s, %s, %s, %s, 'test.run', 'executing', %s)",
        running,
        ops.desk.org,
        ops.scene.wg,
        scene.task,
        scene.session,
        ops.device.id,
        ops.scene.writer.id,
        at,
    )
    return running


def test_an_order_is_taken_back_while_a_step_of_the_task_runs(ops: Ops) -> None:
    """Red before: a session that rests while its operation runs was handed the order of a step it is at."""
    scene = _idle(ops)
    _shown(ops, scene, "draft")
    at = scene.ended + LATER
    assert _sweep(ops, at) == {"notice": 1}
    running = _running(ops, scene, at)
    assert _notices(ops) == []
    assert _sweep(ops, at) == {"left": 1}
    assert _steps(ops, scene.task) == ["notice", "retired"]
    ops.desk.execute("UPDATE hub.operation SET state = 'succeeded', finished_at = %s WHERE id = %s", at, running)
    assert _sweep(ops, at) == {"notice": 1}
    assert len(_notices(ops)) == 1


def _titled(ops: Ops) -> Scene:
    """An idle task whose own pull request names it by the title alone, so a task that works on it becomes the
    responsible one."""
    ended = _now(ops)
    task, session = ops.session()
    ops.desk.transition(session, "idle")
    return Scene(task, session, _opened_by(ops, _pull(ops, task, role=None), APP), ended)


def _adopted(ops: Ops, scene: Scene, wg: str | None = None) -> tuple[str, str]:
    """A task (of the workgroup `wg`) that pushed the pull request's present head itself, with its working session."""
    task, session = ops.scene.start_session(wg=wg)
    _link(ops, scene.repo, task, "pushed")
    return str(task), str(session)


def _closed(ops: Ops, task: str) -> None:
    """A person closes the task: the one its pull request names by the title is responsible again."""
    answer = ops.scene.writer.browser.post(f"/v1/tasks/{task}/close", json={})
    assert answer.status_code == 200, answer.text


def _second_workgroup(ops: Ops) -> str:
    wg = str(uuid7())
    ops.desk.execute(
        "INSERT INTO hub.wg (id, org_id, is_default, created_seq) VALUES (%s, %s, false, 0)", wg, ops.desk.org
    )
    return wg


def _audited(ops: Ops) -> list[tuple[Any, ...]]:
    """Each audit row of the guard with a session: its step, its session, and whether its task and its workgroup are
    the ones of that session."""
    found: list[tuple[Any, ...]] = ops.desk.rows(
        "SELECT a.detail ->> 'step', s.id::text, a.task_id = s.task_id AND a.target_id = s.task_id::text,"
        " a.wg_id = s.wg_id FROM hub.audit a JOIN hub.session s ON s.id = a.session_id WHERE a.action = %s"
        " ORDER BY a.seq",
        store.AUDIT,
    )
    return found


@pytest.mark.parametrize("waits", [False, True])
def test_an_order_is_taken_back_and_recorded_by_the_task_it_was_made_for(ops: Ops, *, waits: bool) -> None:
    """Another task adopts the unchanged head and works, or the pull request waits for a person from then on. Red
    before: the order was recorded for the adopting task, and stayed on offer when a rule left the pull request alone
    earlier."""
    scene = _titled(ops)
    _shown(ops, scene, "draft")
    at = scene.ended + LATER
    assert _sweep(ops, at) == {"notice": 1}
    task, session = _adopted(ops, scene, _second_workgroup(ops))
    if waits:
        person_waits.wait(ops.desk, login="dev-one", repo_id=scene.repo)
    _shown(ops, scene, "draft")
    at += timedelta(minutes=1)
    assert "notice" not in _sweep(ops, at)
    assert _audited(ops) == [("notice", scene.session, True, True), ("retired", scene.session, True, True)]
    assert _steps(ops, scene.task) == ["notice", "retired"]
    assert "retired" not in _steps(ops, task)
    assert _notices(ops) == []
    person_waits.end(ops.desk, repo_id=scene.repo)
    _session(ops, session, "idle", at)
    assert _sweep(ops, at + LATER) == {"notice": 1}
    assert [notice["session_id"] for notice in _notices(ops)] == [session]
    assert _audited(ops)[2:] == [("notice", session, True, True)]


def test_an_order_being_reported_is_left_to_its_report(ops: Ops) -> None:
    """The report holds the order while it waits for the audit lock, which the pass has: the pass neither waits for it
    nor takes the order back."""
    scene = _titled(ops)
    _shown(ops, scene, "draft")
    at = scene.ended + LATER
    assert _sweep(ops, at) == {"notice": 1}
    _adopted(ops, scene)
    with ops.hub.pool.connection() as connection, connection.transaction():
        connection.execute("SELECT 1 FROM hub.core_pull_order WHERE session_id = %s FOR UPDATE", (scene.session,))
        assert _sweep(ops, at) == {"left": 1}
        assert _steps(ops, scene.task) == ["notice"]
    assert _sweep(ops, at) == {"left": 1}
    assert _steps(ops, scene.task) == ["notice", "retired"]


def _former_orders(ops: Ops, scene: Scene, count: int) -> list[str]:
    """`count` orders nobody took at the head of the pull request, each of another task that is responsible for it no
    longer and rests: their sessions, in the order of the orders."""
    sessions = []
    for index in range(count):
        task, session = ops.session()
        ops.desk.transition(session, "idle")
        ops.desk.execute(
            "INSERT INTO hub.core_pull_order (id, org_id, repo_id, number, head_sha, task_id, kind, session_id,"
            " ordered_at, next_step) VALUES (%s, %s, %s, %s, %s, %s, 'notice', %s, %s, 'draft')",
            str(uuid7()),
            ops.desk.org,
            scene.repo,
            NUMBER,
            HEAD,
            task,
            session,
            scene.ended + timedelta(seconds=index),
        )
        sessions.append(session)
    return sessions


def _left_to_retire(ops: Ops) -> int:
    [(count,)] = ops.desk.rows("SELECT count(*) FROM hub.core_pull_order WHERE retired_at IS NULL")
    return int(count)


def test_many_orders_of_former_tasks_are_retired_in_parts_before_the_replacement(
    ops: Ops, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Each transaction retires a bounded number, the oldest first, and commits it; the responsible task gets its notice
    only with the last of them. Red before: one transaction retired them all while it held the global audit lock."""
    monkeypatch.setattr(store, "FORMER_LIMIT", 2)
    scene = _idle(ops)
    _shown(ops, scene, "draft")
    sessions = _former_orders(ops, scene, 5)
    at = scene.ended + LATER
    for left in (3, 1):
        assert _sweep(ops, at) == {"busy": 1}
        assert _left_to_retire(ops) == left
        assert _steps(ops, scene.task) == []
    assert _sweep(ops, at) == {"notice": 1}
    assert [notice["session_id"] for notice in _notices(ops)] == [scene.session]
    retired = [("retired", session, True, True) for session in sessions]
    assert _audited(ops) == [*retired, ("notice", scene.session, True, True)]
    assert _sweep(ops, at) == {"told": 1}


def test_as_many_orders_of_former_tasks_as_one_transaction_retires_hold_nothing_up(
    ops: Ops, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(store, "FORMER_LIMIT", 2)
    scene = _idle(ops)
    _shown(ops, scene, "draft")
    _former_orders(ops, scene, 2)
    assert _sweep(ops, scene.ended + LATER) == {"notice": 1}
    assert _left_to_retire(ops) == 1  # the notice itself


def test_the_orders_of_former_tasks_are_each_retired_once_while_writers_queue_for_the_audit_lock(
    ops: Ops, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Other writers of the audit take its lock between the parts, and every pass stays brief: no order is retired or
    recorded twice, and the replacement follows once."""
    monkeypatch.setattr(store, "FORMER_LIMIT", 2)
    scene = _idle(ops)
    _shown(ops, scene, "draft")
    sessions = _former_orders(ops, scene, 5)
    at = scene.ended + LATER
    with queued(ops.hub.config.database):
        passes_until(lambda: _steps(ops, scene.task) == ["notice"], lambda: _sweep(ops, at))
    retired = [("retired", session, True, True) for session in sessions]
    assert _audited(ops) == [*retired, ("notice", scene.session, True, True)]


def test_the_start_of_a_formerly_responsible_task_is_not_the_one_of_the_next(ops: Ops) -> None:
    """Red before: the next task, whose session had ended, was recorded as given up at its first decision, because a
    session had been started at this head for the task before it."""
    scene = _titled(ops)
    _shown(ops, scene, "draft")
    _session(ops, scene.session, "stopped", scene.ended)
    at = scene.ended + LATER
    assert _sweep(ops, at) == {"start": 1}
    started = _main_sessions(ops, scene.task)[-1][0]
    task, session = _adopted(ops, scene)
    _session(ops, session, "stopped", scene.ended)
    _shown(ops, scene, "draft")
    assert _sweep(ops, at + timedelta(minutes=1)) == {"start": 1}
    assert _steps(ops, scene.task) == ["start", "retired"]
    assert _steps(ops, task) == ["start"]
    own = _main_sessions(ops, task)[-1][0]
    places = [("start", started), ("retired", started), ("start", own)]
    assert _audited(ops) == [(step, of, True, True) for step, of in places]


def test_the_start_of_a_formerly_responsible_task_ends_for_a_pull_request_of_another_author(ops: Ops) -> None:
    """Red before: only the orders of an own pull request were taken back, so the session started for the former task
    was handed the same work as the one of the task that is responsible now."""
    ended = _now(ops)
    former, session = ops.session()
    scene = Scene(former, session, _pull(ops, former, role=None), ended)
    _session(ops, session, "stopped", ended)
    at = ended + LATER
    assert _sweep(ops, at) == {"start": 1}
    assert _own(ops, scene.repo) is False
    started = _main_sessions(ops, former)[-1][0]
    task, adopting = _adopted(ops, scene)
    _session(ops, adopting, "stopped", ended)
    assert _sweep(ops, at + timedelta(minutes=1)) == {"start": 1}
    for one in (former, task):
        new = _main_sessions(ops, one)[-1][0]
        ops.desk.execute("UPDATE hub.session SET device_id = %s WHERE id = %s", ops.device.id, new)
        _session(ops, new, "idle", at)
    assert [notice["session_id"] for notice in _notices(ops)] == [_main_sessions(ops, task)[-1][0]]
    assert _steps(ops, former) == ["start", "retired"]
    assert _steps(ops, task) == ["start"]
    assert _audited(ops)[1] == ("retired", started, True, True)


def _row_told_to_another_task(ops: Ops) -> tuple[Scene, str, datetime]:
    """Two tasks at one unchanged head. The session the hub started for the first one ended again, then another task
    adopted the head and was told of a refused row. The first task, the other one and the time. Any author's pull
    request will do, so no stored next step is needed."""
    ended = _now(ops)
    task, session = ops.session()
    scene = Scene(task, session, _pull(ops, task, role=None), ended)
    _session(ops, session, "stopped", ended)
    at = ended + LATER
    assert _sweep(ops, at) == {"start": 1}
    _session(ops, _main_sessions(ops, task)[-1][0], "stopped", ended)
    at += LATER
    assert _sweep(ops, at) == {"gave_up": 1}
    other, adopting = _adopted(ops, scene)
    _session(ops, adopting, "idle", ended)
    _refused(ops, scene.repo, ("web", ignores.UNNAMED))
    at += timedelta(minutes=1)
    assert _sweep(ops, at) == {"notice": 1}
    _delivered(ops, adopting, ended)
    return scene, other, at + timedelta(minutes=1)


def test_a_refused_row_another_task_was_told_of_still_starts_a_session(ops: Ops) -> None:
    """Red without the task in the question of `store._takeover`: the row counted as told, so the task that is
    responsible again waited for the hour of its own last start."""
    scene, other, at = _row_told_to_another_task(ops)
    _closed(ops, other)
    assert _sweep(ops, at) == {"start": 1}
    assert _steps(ops, scene.task) == ["start", "gave_up", "start"]


def test_a_refused_row_is_owed_to_each_task_of_the_head(ops: Ops) -> None:
    """Asked of `store._owes` itself: a pass asks it only for a head of the supervision the guard ordered nothing
    for (`store._rule_5`), so no pass shows the difference between two tasks."""
    scene, other, _at = _row_told_to_another_task(ops)
    with ops.hub.pool.connection() as connection:
        found = store.read_pull(connection, UUID(scene.repo), NUMBER)
        assert found is not None
        owed = []
        for task in (scene.task, other):
            row = read_task(connection, task)
            assert row is not None
            owed.append(store._owes(connection, found, row, None))
    assert owed == [True, False]


def test_a_start_that_was_taken_back_still_counts_as_a_wake(ops: Ops) -> None:
    """Its session ran, whether its notice was handed or not. A notice nobody took that was taken back does not."""
    scene = _idle(ops)
    _shown(ops, scene, "draft", "review1_missing")
    _session(ops, scene.session, "stopped", scene.ended)
    at = scene.ended + LATER
    assert _sweep(ops, at) == {"start": 1}
    session = _main_sessions(ops, scene.task)[-1][0]
    ops.desk.execute("UPDATE hub.session SET device_id = %s WHERE id = %s", ops.device.id, session)
    _session(ops, session, "idle", at)
    _shown(ops, scene, "draft", "review2_missing")
    at += LATER
    assert _sweep(ops, at) == {"notice": 1}  # the start is taken back: its step was done
    _shown(ops, scene, "draft", "review1_missing")
    assert _sweep(ops, at) == {"notice": 1}  # and so is the notice for Review 2
    assert _steps(ops, scene.task) == ["start", "retired", "notice", "retired", "notice"]
    _delivered(ops, session, at)
    assert _sweep(ops, at + AGAIN) == {"limit": 1}  # the start and this notice were the two wakes for the step


def test_a_pass_reads_nothing_of_a_pull_request_another_one_decides(ops: Ops) -> None:
    """Two hubs of a deployment pass at once. Red before: the pass that had read first wrote its older wait over the
    newer one, and only then saw that the task was busy."""
    scene = _idle(ops)
    at = scene.ended + LATER
    _shown(ops, scene, "draft", "checks_running", actor="ci", kind="running")
    assert _sweep(ops, at) == {"left": 1}
    kept = _waits(ops)
    _shown(ops, scene, "draft")
    with ops.hub.pool.connection() as connection, connection.transaction():
        assert store._turn(connection, UUID(scene.repo), NUMBER)
        assert _sweep(ops, at) == {"busy": 1}
        assert _waits(ops) == kept
    assert _sweep(ops, at) == {"notice": 1}
    assert _waits(ops) == (HEAD, wakes.FREE, at)


def _fails(ops: Ops, scene: Scene) -> None:
    """The newest main session of the task works and then fails, as its device reports it, so the task fails."""
    session = _main_sessions(ops, scene.task)[-1][0]
    ops.desk.execute("UPDATE hub.session SET device_id = %s, state = 'working' WHERE id = %s", ops.device.id, session)
    ops.desk.transition(session, "failed", "agent_exited")
    assert _task_state(ops, scene.task) == "failed"


def _served(ops: Ops, scene: Scene) -> dict[str, Any]:
    with ops.hub.pool.connection() as connection:
        return attention_store.row_json(connection, scene.task) or {}


def test_a_failed_task_shows_its_failure_and_that_its_wakes_are_used_up(ops: Ops) -> None:
    """Red before: the task of two failed starts showed the failure alone, as if the hub went on starting sessions."""
    scene = _idle(ops)
    _shown(ops, scene, "draft")
    _session(ops, scene.session, "stopped", scene.ended)
    at = scene.ended + LATER
    assert _sweep(ops, at) == {"start": 1}
    _fails(ops, scene)
    assert _sweep(ops, at + LATER) == {"gave_up": 1}
    at += AGAIN
    assert _sweep(ops, at) == {"start": 1}
    _fails(ops, scene)
    before = _served(ops, scene)
    assert "pulls_unfinished" not in before
    assert _sweep(ops, at + AGAIN) == {"limit": 1}
    shown_now = _served(ops, scene)
    assert shown_now["pulls_unfinished"] is True
    assert shown_now["seq"] == before["seq"] + 1
    told = ("category", "reason", "ref_id", "since", "agent_state")
    assert {key: shown_now[key] for key in told} == {key: before[key] for key in told}
    assert (shown_now["category"], shown_now["reason"]) == ("blocked", "session_failed")
    _recheck(ops)
    assert _served(ops, scene) == shown_now  # nothing changed
    ops.desk.execute("UPDATE hub.core_pull SET state = 'closed' WHERE repo_id = %s", scene.repo)
    _recheck(ops)
    after = _served(ops, scene)
    assert "pulls_unfinished" not in after
    assert after["reason"] == "session_failed"


def test_the_coordinator_reads_four_columns_of_the_guards_statement(ops: Ops) -> None:
    """`coordinator.store.newest_main` runs the statement of the guard and its readers unpack the row by position, so
    a column the guard adds must not reach them."""
    scene = _idle(ops)
    with ops.hub.pool.connection() as connection:
        newest = coordinator.newest_main(connection, UUID(scene.task))
        own = connection.execute(store._NEWEST, (scene.task,)).fetchone()
    [(ended,)] = ops.desk.rows("SELECT max(at) FROM hub.session_transition WHERE session_id = %s", scene.session)
    assert newest == (UUID(scene.session), "idle", UUID(str(ops.device.id)), ended)
    assert own is not None
    assert own[:4] == newest


def test_the_starts_of_a_task_whose_sessions_end_have_the_same_limit(ops: Ops) -> None:
    scene = _idle(ops)
    _shown(ops, scene, "draft")
    _session(ops, scene.session, "stopped", scene.ended)
    at = scene.ended + LATER
    assert _sweep(ops, at) == {"start": 1}
    _session(ops, _main_sessions(ops, scene.task)[-1][0], "failed", at)
    assert _sweep(ops, at + LATER) == {"gave_up": 1}
    at += AGAIN
    assert _sweep(ops, at) == {"start": 1}
    _session(ops, _main_sessions(ops, scene.task)[-1][0], "failed", at)
    at += AGAIN
    assert _sweep(ops, at) == {"limit": 1}
    assert _sweep(ops, at + AGAIN) == {"left": 1}
    assert len(_main_sessions(ops, scene.task)) == 1 + wakes.MAX_WAKES
    assert _kinds(ops, scene) == [("start", "draft"), ("gave_up", None), ("start", "draft"), ("limit", "draft")]


@pytest.mark.parametrize(("action", "state"), [("stop", "stopped"), ("interrupt", "idle")])
def test_a_person_who_stopped_the_task_is_not_overruled(ops: Ops, action: str, state: str) -> None:
    """Red before: ten minutes after a person's stop the hub started the task again. Closing the task is no stop of
    this kind: its open pull request is still taken over."""
    ended = _now(ops)
    task, session = ops.session()
    repo = _opened_by(ops, _pull(ops, task), APP)
    answer = ops.scene.writer.browser.post(f"/v1/sessions/{session}/control", json={"action": action})
    assert answer.status_code == 200, answer.text
    _session(ops, session, state, ended)
    for hours in (0, 1, 24):
        assert _sweep(ops, ended + LATER + timedelta(hours=hours)) == {"left": 1}
    assert ops.desk.rows("SELECT 1 FROM hub.core_pull_order WHERE repo_id = %s", repo) == []
    if action == "interrupt":  # the next turn of the session: the person let it go on
        _session(ops, session, "working", ended + timedelta(minutes=1))
        _session(ops, session, "idle", ended + timedelta(minutes=1))
        assert _sweep(ops, ended + timedelta(minutes=1) + LATER) == {"notice": 1}
        return
    closed = ops.scene.writer.browser.post(f"/v1/tasks/{task}/close", json={})
    assert closed.status_code == 200, closed.text
    assert _sweep(ops, ended + LATER) == {"start": 1}
