"""U-HUB-openpulls-wakes: whether a wake of the guard helps, what it names and how often one state gets it (ADR-1517
section 10; `agent_hub.openpulls.wakes`, `agent_hub.openpulls.store`), against a real PostgreSQL.

The cases follow four pull requests of 2026-12-30 and 2026-12-31 (names, numbers and heads are invented): a finished
release that only a person may merge was told five times, an unchanged head was told again and again although its task
had answered, a head other people moved was told once per head, and nobody ever saw that the wakes changed nothing."""

from __future__ import annotations

import json
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import pytest

from agent_hub.attention import jobs as attention_jobs
from agent_hub.attention.derive import NO_AGENT_STEP
from agent_hub.automerge import ignores
from agent_hub.crypto.ids import uuid7
from agent_hub.db.pool import transaction
from agent_hub.notices import pull
from agent_hub.openpulls import jobs, store, wakes
from agent_hub.pulls import shown
from agent_hub.sessions.effects import Effects
from agent_hub.sessions.prompts import TYPED_TURN
from agent_hub.supervision import facts, rules
from tests.platform.hub.openpulls.test_openpulls import (
    HEAD,
    LATER,
    NEXT_HEAD,
    NUMBER,
    REPO,
    _delivered,
    _main_sessions,
    _notices,
    _now,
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
        " text_seq, text_digest, fact_digest, seq, as_of, written_at, source) VALUES (424242, %s, 9001, %s, 'open',"
        " false, false, %s, 'the-owner', 'feature', %s, 'develop', %s, '{}', '{}', now(), false, '{}', 1,"
        " decode(repeat('00', 32), 'hex'), decode(repeat('00', 32), 'hex'), 1, now(), now(), 'delivery')",
        REPO.split("/", maxsplit=1)[0].lower(),
        NUMBER,
        ACCOUNT,
        HEAD,
        "b" * 40,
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


def _idle(ops: Ops, author: str = APP) -> Scene:
    ended = _now(ops)
    task, session = ops.session()
    ops.desk.transition(session, "idle")
    scene = Scene(task, session, _opened_by(ops, _pull(ops, task, role=None), author), ended)
    _head(ops, scene, "created", ended - timedelta(hours=1))
    return scene


def _shown(
    ops: Ops,
    scene: Scene,
    *blockers: str,
    actor: str = "session",
    kind: str = "idle",
    since: datetime | None = None,
) -> None:
    """The stored next step of the pull request as it is now (`agent_hub.coordinator.nextstore`), its field `work`
    holding since `since`."""
    work = {"kind": kind, "since": None if since is None else since.isoformat()}
    ops.desk.execute(
        "INSERT INTO hub.core_pull_shown (pull_id, org_id, repo_id, number, counted, state, rank, blockers, next,"
        " age_hours, release, created_at, changed_at, wgs, work, outside, stored_at)"
        " SELECT p.id, p.org_id, p.repo_id, p.number, true, 'waiting', 1, %s, %s, 0, false, p.created_at,"
        " coalesce(p.changed_at, p.read_at), '{}', %s, '{}', now() FROM hub.core_pull p WHERE p.repo_id = %s"
        " ON CONFLICT (pull_id) DO UPDATE SET blockers = EXCLUDED.blockers, next = EXCLUDED.next,"
        " work = EXCLUDED.work, changed_at = EXCLUDED.changed_at",
        list(blockers),
        actor,
        json.dumps(work),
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
    assert wakes.PERSON in shown.NEXT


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
    ],
)
def test_who_has_the_next_step_and_its_word(found: wakes.Known | None, holder: str | None, word: str | None) -> None:
    assert (wakes.holder(found), wakes.step(found)) == (holder, word)


RUN, SINCE, CHANGED = (datetime(2026, 12, 31, hour, tzinfo=UTC) for hour in (8, 9, 10))
"""When a check run began, since when the field `work` holds, and the newest change of the pull request."""


@pytest.mark.parametrize(
    ("actor", "kind", "blockers", "started", "since", "began"),
    [
        ("ci", "running", ("checks_running",), RUN, SINCE, RUN),
        ("ci", "running", ("checks_running",), None, SINCE, SINCE),  # queued checks and commit statuses name no start
        ("ci", "running", ("checks_running",), None, None, CHANGED),
        ("session", "idle", ("checks_running",), None, SINCE, CHANGED),  # `since` is that of the rest, not of the wait
        ("session", "idle", ("merge_state",), None, SINCE, CHANGED),
        ("hub", "ordered", (), None, SINCE, SINCE),
        ("session", "running", ("checks_running",), RUN, SINCE, SINCE),  # a review runs beside the checks
    ],
)
def test_the_age_of_what_runs_is_its_own(  # noqa: PLR0917 - the cases
    actor: str,
    kind: str,
    blockers: tuple[str, ...],
    started: datetime | None,
    since: datetime | None,
    began: datetime,
) -> None:
    """Red before: all but a check run counted from the task's last turn."""
    found = wakes.Known(actor, kind, blockers, running_since=started, since=since, changed=CHANGED)
    assert wakes.began(found) == began
    assert wakes.began(None) is None


@pytest.mark.parametrize("word", wakes.STEPS)
def test_a_notice_names_each_next_step(word: str) -> None:
    named = pull.text("notice", REPO, NUMBER, HEAD, next_step=word)
    assert f"Its next step: {pull.NEXT[word]}.\n" in named
    assert "Its next step" not in pull.text("notice", REPO, NUMBER, HEAD)
    assert "Its next step" not in pull.text("notice", REPO, NUMBER, HEAD, next_step="a_later_word")


def test_the_word_draft_claims_no_more_than_the_draft_state() -> None:
    """The hub knows of no other step, not that none is left: the notice asks for what Ready still needs. Red before:
    the text said that only the draft state was open."""
    named = pull.text("notice", REPO, NUMBER, HEAD, next_step="draft")
    assert "meet what its Ready still needs" in named
    assert "only" not in pull.NEXT["draft"]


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
    _session(ops, scene.session, "working", at)
    _delivered(ops, scene.session, at)
    _recheck(ops)
    assert _record(ops, scene) != UNHEARD
    assert _sweep(ops, at + LATER) == {"notice": 1}
    assert _kinds(ops, scene) == [("notice", "draft"), ("unheard", "draft"), ("notice", "draft")]
    assert _steps(ops, scene.task) == ["notice", "unheard", "delivered", "notice"]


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
    _shown(ops, scene, "draft", "checks_running", actor="ci", kind="running", since=began)
    assert _sweep(ops, began + LATER) == {"left": 1}
    assert _sweep(ops, began + store.REPEAT_AFTER - timedelta(minutes=1)) == {"left": 1}
    assert _sweep(ops, began + store.REPEAT_AFTER + timedelta(minutes=1)) == {"notice": 1}
    assert _kinds(ops, scene) == [("notice", "checks_running")]


@pytest.mark.parametrize("began", [timedelta(minutes=-55), timedelta(hours=2)], ids=["before the turn ended", "later"])
def test_a_check_run_is_lost_by_its_own_age(ops: Ops, began: timedelta) -> None:
    """Red before: its age was that of the task's last turn, so an old run was waited for too long and a run that had
    just begun woke the task."""
    scene = _idle(ops)
    _shown(ops, scene, "draft", "checks_running", actor="ci", kind="running")
    started = scene.ended + began
    _check_runs(ops, scene, started)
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


@pytest.mark.parametrize("stored", ["none", "outdated"])
def test_without_a_present_next_step_the_notice_keeps_its_text_and_the_limit_holds(ops: Ops, stored: str) -> None:
    scene = _idle(ops)
    if stored == "outdated":
        _shown(ops, scene, "release", actor="person", kind="owner")
        ops.desk.execute("UPDATE hub.core_pull_shown SET changed_at = changed_at - interval '1 second'")
    at, text = _woken(ops, scene, scene.ended + LATER)
    assert text == pull.text("notice", REPO, NUMBER, HEAD, recorded=True)
    at, _text = _woken(ops, scene, at)
    assert _sweep(ops, at) == {"limit": 1}
    assert _kinds(ops, scene) == [("notice", None), ("notice", None), ("limit", None)]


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
