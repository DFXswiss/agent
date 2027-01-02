"""U-HUB-coordinator: the figures of the pull request process asked for by the route and computed by the job
(`agent_hub.coordinator.figurestore`), against a real PostgreSQL: a small invented history of a task with the mode and
one without it, who may ask, and how a question waits, is kept and fails."""

from __future__ import annotations

import random
from datetime import datetime, timedelta
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import psycopg
import pytest
from psycopg.types.json import Jsonb

from agent_hub.audit.chain import AuditRow, append_audit
from agent_hub.automerge import heavyrows, selfmerge
from agent_hub.coordinator import figures, figurestore, light
from agent_hub.coordinator.machine import CARRIED, Carry
from agent_hub.crypto.encoding import format_time
from agent_hub.crypto.ids import uuid7
from agent_hub.db.pool import transaction
from agent_hub.dfx_app import display
from agent_hub.ghmirror import projector
from agent_hub.pulls import result_rows
from agent_hub.pulls.sync import TICK
from tests.platform.hub.contexts.support import NOT_CONTRACT, error
from tests.platform.hub.coordinator import test_atmerge
from tests.platform.hub.coordinator.test_coordinator import (
    NUMBER,
    REPO,
    _helper,
    _now,
    _on,
    _pull,
    _review,
    _second_repo,
    _tied,
)
from tests.platform.hub.ghmirror import support as mirrored
from tests.platform.hub.operations.support import Ops

EMPTY, FIRST, SECOND = "0" * 40, "a" * 40, "b" * 40
GITHUB = 4711


@pytest.fixture(autouse=True)
def _merges_by_itself(ops: Ops, monkeypatch: pytest.MonkeyPatch) -> None:
    """The hub merges by itself, as in every environment: the start of a test hub (`ops`) turns that switch off."""
    monkeypatch.setattr(selfmerge, "_BOUND", [True])


def _path(ops: Ops, wg: str | None = None) -> str:
    return f"/v1/workgroups/{wg or ops.desk.wg}/coordinator-figures"


def _period(ops: Ops) -> tuple[datetime, datetime]:
    """A day that ended an hour ago."""
    until = _now(ops).replace(microsecond=0) - timedelta(hours=1)
    return until - timedelta(days=1), until


def _ask(ops: Ops, tasks: list[str], *, actor: Any = None, wg: str | None = None, **changes: Any) -> tuple[int, Any]:
    since, until = _period(ops)
    body = {"tasks": tasks, "since": format_time(since), "until": format_time(until)} | changes
    return error((actor or ops.scene.reader).browser.post(_path(ops, wg), json=body, extensions=NOT_CONTRACT))


def _context(ops: Ops, now: datetime | None = None) -> Any:
    return SimpleNamespace(pool=ops.hub.pool, clock=lambda: now or _now(ops))


def _audit(ops: Ops, task: str, at: datetime, action: str, **detail: Any) -> None:
    device = detail.pop("device", False)
    row = AuditRow(
        at=at,
        actor_kind="device" if device else "hub",
        actor_id=UUID(ops.device.id) if device else None,
        action=action,
        result="ok",
        org_id=UUID(ops.desk.org),
        wg_id=UUID(ops.desk.wg),
        task_id=UUID(task),
        detail=detail,
    )
    with transaction(ops.hub.pool) as connection:
        append_audit(connection, row)


def _change(ops: Ops, repo: str, number: int, at: datetime, kind: str, *values: str) -> None:
    before, after = values or (None, None)
    ops.desk.execute(
        "INSERT INTO hub.core_pull_change (id, org_id, repo_id, number, at, kind, from_value, to_value, cause)"
        " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, 'reconcile')",
        str(uuid7()),
        ops.desk.org,
        repo,
        number,
        at,
        kind,
        before,
        after,
    )


def _check(ops: Ops, repo: str, head: str, began: datetime, ended: datetime | None, **changes: Any) -> None:
    """A check run `ci` of the workflow `ci`, unfinished without its end; `changes`: when the hub first kept it
    (`kept`), its `kind`, GitHub's `id`, its `name`, its `workflow`, its `conclusion`, the newest time known of it
    (`updated`) and when it was `read`."""
    kept, kind = changes.get("kept"), changes.get("kind", "check_run")
    ops.desk.execute(
        "INSERT INTO hub.core_check (id, org_id, repo_id, head_sha, kind, workflow, name, status, conclusion,"
        " github_id, started_at, completed_at, read_at, updated_at) VALUES (%s, %s, %s, %s, %s, %s, %s, %s,"
        " %s, %s, %s, %s, %s, %s)",
        str(uuid7(None if kept is None else int(kept.timestamp() * 1000))),
        ops.desk.org,
        repo,
        head,
        kind,
        changes.get("workflow", "ci") if kind == "check_run" else "",
        changes.get("name", "ci"),
        "in_progress" if ended is None else "completed",
        None if ended is None else changes.get("conclusion", "success"),
        changes.get("id", 1),
        began,
        ended,
        changes.get("read", ended or began),
        changes.get("updated"),
    )


OWNER = REPO.split("/", maxsplit=1)[0]


def _dispatched(ops: Ops, head: str, at: datetime, **changes: Any) -> None:
    """A run of the light workflow created at `at`; `changes`: its `attempt`, `conclusion`, when it was `seen`, its
    `id` and workflow `file` where it is another one, and the pull requests GitHub links it to (`linked`)."""
    seen = changes.get("seen", at)
    ops.desk.execute(
        "INSERT INTO hub.gh_workflow_run (id, repository_id, head_sha, attempt, workflow_file, check_suite_id, status,"
        " conclusion, linked_numbers, created_at, fact_digest, seq, as_of, written_at, source, owner, event)"
        " VALUES (%s, %s, %s, %s, %s, 1, 'completed', %s, %s::integer[], %s, sha256('x'), 1, %s,"
        " %s, 'delivery', %s, 'workflow_dispatch')",
        changes.get("id", 9001),
        GITHUB,
        head,
        changes.get("attempt", 1),
        changes.get("file", ".github/workflows/ci.yml"),
        changes.get("conclusion", "success"),
        changes.get("linked", []),
        at,
        seen,
        seen,
        OWNER,
    )


def _led(ops: Ops, since: datetime, listed: float = -1440) -> tuple[str, str]:
    """A task with the mode: published after 10 minutes, a doubled job, merged after 110 without a Review 2; the hub
    listed its repository at the minute `listed`, a day before it."""

    def at(minutes: float) -> datetime:
        return since + timedelta(minutes=minutes)

    task, session = _on(ops)
    repo, merged = _tied(ops, task, listed=at(listed)), at(110)
    _pull(ops, task, repo=repo, created_at=at(0), head_sha=SECOND, state="merged", merged_at=merged, closed_at=merged)
    ops.desk.execute("UPDATE hub.core_repo SET github_id = %s WHERE id = %s", GITHUB, repo)
    _change(ops, repo, NUMBER, at(10), "head", EMPTY, FIRST)
    _change(ops, repo, NUMBER, at(60), "head", FIRST, SECOND)
    _change(ops, repo, NUMBER, at(110), "merged")
    first, second = _helper(ops, session, at(12), state="stopped"), _helper(ops, session, at(62), state="stopped")
    _review(ops, repo, 1, "defects", comment=None, at=at(40), head=FIRST, record=(task, first))
    _review(ops, repo, 1, "no_defect", comment=None, at=at(80), head=SECOND, record=(task, second))
    _check(ops, repo, SECOND, at(81), at(95))
    _dispatched(ops, SECOND, at(81))
    rows: list[tuple[float, dict[str, Any]]] = [
        (10, {"step": "review_1", "job": "review_1", "head": FIRST}),
        (40, {"step": "review_1", "job": "fix_review", "head": FIRST}),
        (60, {"step": "review_1", "job": "review_1", "head": SECOND}),
        (65, {"step": "review_1", "job": "review_1", "head": SECOND}),
        (80, {"step": "review_2", "job": "review_2", "head": SECOND}),
        (95, {"step": "checks"}),
    ]
    for minutes, detail in rows:
        _audit(ops, task, at(minutes), "task.mode_driver", mode="coordinator", **detail)
    _audit(ops, task, at(11), "task.mode_driver", mode="coordinator", step="review_1", mid=True, device=True)
    wait = {"source": "session", "lane": "read", "identity": None, "resource": None, "held": 2, "seconds": 30}
    _audit(ops, task, at(50), "github.quota_wait", **wait)
    ops.desk.execute("UPDATE hub.session SET created_at = %s WHERE id = %s", at(-60), session)
    ops.desk.execute(
        "INSERT INTO hub.session_transition (session_id, seq, state, at, received_at) VALUES (%s, 1000, 'working', %s,"
        " %s)",
        session,
        at(5),
        at(5),
    )
    return task, repo


def _alone(ops: Ops, repo: str, since: datetime) -> str:
    """A task without the mode: a Review 1 by a comment after 30 minutes, still open."""
    task, _session = ops.session()
    ops.desk.execute(
        "INSERT INTO hub.core_pull_task (id, org_id, repo_id, number, task_id, source, at) VALUES (%s, %s, %s, 42, %s,"
        " 'title', %s)",
        str(uuid7()),
        ops.desk.org,
        repo,
        task,
        since,
    )
    ops.desk.execute(
        "INSERT INTO hub.core_pull (id, org_id, repo_id, number, title, author, draft, state, base, head, head_sha,"
        " created_at, updated_at, class, counted, merge_ready, release, read_at, written_by) VALUES (%s, %s, %s, 42,"
        " 'Another invented change', 'dev-one', true, 'open', 'develop', 'other', %s, %s, now(), 'draft', true, false,"
        " false, now(), 'reconcile')",
        str(uuid7()),
        ops.desk.org,
        repo,
        FIRST,
        since,
    )
    _review(ops, repo, 1, "no_defect", comment=77, at=since + timedelta(minutes=30), head=FIRST, number=42)
    return task


def _hub_waited(ops: Ops, since: datetime) -> None:
    """Three waits of the whole hub for GitHub's budget, the longest of 70 seconds."""
    ops.desk.execute(
        "INSERT INTO hub.github_budget_hour (identity, resource, hour, rate_limit, remaining_min, held_write,"
        " held_read, held_background, longest_write, longest_read, longest_background) VALUES ('installation:1',"
        " 'core', %s, 5000, 0, 1, 2, 0, 5, 70, 0)",
        since.replace(minute=0, second=0),
    )


def _hub_waits(answer: Any) -> tuple[Any, Any, Any]:
    figure = answer["figures"]["hub"]["github_waits"]
    return figure["count"], figure["max"], figure["not_measured"]


@pytest.mark.parametrize("admin_first", [True, False])
def test_only_a_platform_admin_sees_the_waits_of_the_whole_hub(ops: Ops, admin_first: bool) -> None:
    """Decided at each answer, so an answer an admin asked for shows a plain reader nothing more, and the other way
    round; the waits of the named tasks are for both."""
    since, _until = _period(ops)
    task, _repo = _led(ops, since)
    _hub_waited(ops, since)
    ops.desk.execute(
        "INSERT INTO hub.platform_role (user_id, role, granted_seq) VALUES (%s, 'operator', 1)", ops.scene.writer.id
    )
    admin, reader = ops.scene.writer, ops.scene.reader
    _ask(ops, [task], actor=admin if admin_first else reader)
    assert figurestore.run_pass(_context(ops)) == 1
    for _ in range(2):  # the one answer both read
        seen, shown = _ask(ops, [task], actor=admin)[1], _ask(ops, [task], actor=reader)[1]
        assert (_hub_waits(seen), _hub_waits(shown)) == ((3, 70, None), (None, None, "withheld"))
        assert shown["figures"]["all"] == seen["figures"]["all"]
        assert shown["figures"]["all"]["figures"]["github_waits"]["count"] == 2
    # the stored answer, which the export of the organization holds as well, never has them, whoever asked for it
    assert ops.desk.rows("SELECT figures -> 'hub' -> 'github_waits' FROM hub.coordinator_figures") == [
        (figures.withheld(),)
    ]
    # the right ends with the role
    ops.desk.execute("UPDATE hub.platform_role SET revoked_seq = 2 WHERE user_id = %s", ops.scene.writer.id)
    assert _hub_waits(_ask(ops, [task], actor=admin)[1]) == (None, None, "withheld")


def _pull_of(ops: Ops, task: str) -> figures.Pull:
    [pull] = figurestore.read_task(ops.hub.pool, figurestore.Period(UUID(ops.desk.wg), *_period(ops)), UUID(task)).pulls
    return pull


def _merged(ops: Ops, task: str) -> tuple[list[str], list[str]]:
    """What the merge of the task's pull request lacked, and what it lacked with a rule's permission."""
    period = figurestore.Period(UUID(ops.desk.wg), *_period(ops))
    items = figurestore.compute(ops.hub.pool, period, [UUID(task)])["items"]
    found = {item["kind"]: item["missing"] for item in items}
    return found.get("skipped", []), found.get("permitted", [])


def _rule(ops: Ops, at: datetime, merge_after: str = "review1", pulls: str = "all") -> None:
    """The setting saved at `at`; the history of the row keeps the values it had before."""
    ops.desk.execute(
        "INSERT INTO hub.core_merge_rule (org_id, repo, base, merge_after, pulls, set_at) VALUES (%s, %s, 'develop',"
        " %s, %s, %s) ON CONFLICT (org_id, repo, base) DO UPDATE SET merge_after = excluded.merge_after,"
        " pulls = excluded.pulls, set_at = excluded.set_at",
        ops.desk.org,
        REPO.lower(),
        merge_after,
        pulls,
        at,
    )


def test_a_merge_before_review_2_is_permitted_by_the_rule_of_its_time(ops: Ops) -> None:
    since, _until = _period(ops)
    task, _repo = _led(ops, since)
    assert _merged(ops, task) == (["review_2"], [])
    _rule(ops, since)
    assert _merged(ops, task) == ([], ["review_2"])
    # both reviews hold since a save after the merge: at the merge the rule still permitted it
    _rule(ops, _now(ops), merge_after="both")
    assert _merged(ops, task) == ([], ["review_2"])
    # and one more save changes nothing of that: the first save after the merge names the values it had
    _rule(ops, _now(ops), merge_after="review1")
    assert _merged(ops, task) == ([], ["review_2"])


@pytest.mark.parametrize(
    ("minutes", "merge_after", "pulls"),
    [(120, "review1", "all"), (0, "both", "all"), (0, "review1", "admins")],
)
def test_another_rule_permits_no_merge_before_review_2(ops: Ops, minutes: int, merge_after: str, pulls: str) -> None:
    """One set after the merge, one that asks for both reviews, and one for admins' pull requests alone."""
    since, _until = _period(ops)
    task, _repo = _led(ops, since)
    _rule(ops, since + timedelta(minutes=minutes), merge_after=merge_after, pulls=pulls)
    assert _merged(ops, task) == (["review_2"], [])


@pytest.mark.parametrize("level", ["rule", "pull", "task"])
@pytest.mark.parametrize(
    ("saves", "judged"),
    [
        ([{"coordinated": False}], [["review_2"]]),
        ([{"unlisted_at": "2026-12-01T00:00:00Z"}], [["review_2"]]),
        # a relisting after the merge replaced both times
        ([{"unlisted_at": "2026-12-01T00:00:00Z", "listed_at": "2026-11-01T00:00:00Z"}], [["review_2"]]),
        # the first save after the merge names the value of then, whatever a later one replaced
        ([{"coordinated": False}, {"coordinated": True}], [["review_2"]]),
        ([{"coordinated": True}, {"coordinated": False}], []),
        ([{"read_error": "invented"}], []),
    ],
)
def test_only_a_repository_coordinated_at_the_merge_lets_review_2_follow(
    ops: Ops, owner: psycopg.Connection[Any], level: str, saves: list[dict[str, Any]], judged: Any
) -> None:
    """`saves`: the values each save of the repository after the merge replaced, the first one 10 minutes after it. At
    present it is listed and coordinated."""
    since, _until = _period(ops)
    of = task, repo = _identified(ops, since)
    _linked(ops, repo, task, since)
    if level == "rule":
        _rule(ops, since)
    else:
        _release(ops, level, of, since)
    for minutes, values in zip((120, 130), saves, strict=False):
        owner.execute(
            "INSERT INTO hub.row_history (table_name, op, row_key, old_values, sel_kind, sel_id, changed_at) VALUES"
            " ('core_repo', 'update', jsonb_build_object('id', %s::text), %s, 'org', %s, %s)",
            (repo, Jsonb(values), ops.desk.org, since + timedelta(minutes=minutes)),
        )
    assert _judged(ops, task) == judged


@pytest.mark.parametrize(
    ("listed", "again", "judged"),
    [
        (120, None, [["review_2"]]),  # the hub listed it first after the merge
        (-1440, 120, []),  # listed again later: the history names the time of then
    ],
)
def test_a_repository_listed_after_the_merge_lets_nothing_follow(
    ops: Ops, listed: float, again: float | None, judged: Any
) -> None:
    since, _until = _period(ops)
    task, repo = _led(ops, since, listed)
    _rule(ops, since)
    if again is not None:
        at = since + timedelta(minutes=again)
        ops.desk.execute("UPDATE hub.core_repo SET listed_at = %s WHERE id = %s", at, repo)
    assert _judged(ops, task) == judged


def test_what_only_a_rule_permits_is_unknown_while_the_hub_does_not_merge_by_itself(
    ops: Ops, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A rule acts only while the hub merges by itself, and nothing says whether it did at the merge."""
    since, _until = _period(ops)
    task, _repo = _led(ops, since)
    monkeypatch.setattr(selfmerge, "_BOUND", [False])
    assert _judged(ops, task) == [["review_2"]]
    _rule(ops, since)
    assert _judged(ops, task) == "not_stored"


@pytest.mark.parametrize(("commit", "measured"), [(SECOND, True), (FIRST, False)])
def test_only_the_commit_of_a_measuring_run_is_merged_without_a_review(ops: Ops, commit: str, measured: bool) -> None:
    """A commit somebody pushed after it is no measured one."""
    since, _until = _period(ops)
    task, repo = _led(ops, since)
    ops.desk.execute(
        "INSERT INTO hub.measuring_run (id, org_id, repo_id, head, started_by, state, commit_sha, number, created_at,"
        " ended_at) VALUES (%s, %s, %s, %s, %s, 'done', %s, %s, %s, %s)",
        str(uuid7()),
        ops.desk.org,
        repo,
        FIRST,
        ops.scene.writer.id,
        commit,
        NUMBER,
        since,
        since + timedelta(minutes=5),
    )
    assert _pull_of(ops, task).measured is measured
    assert _merged(ops, task) == (([], ["review_2"]) if measured else (["review_2"], []))


def _judged(ops: Ops, task: str) -> Any:
    """What the merge lacked without a permission; the code of the figure while that cannot be said."""
    period = figurestore.Period(UUID(ops.desk.wg), *_period(ops))
    found = figurestore.compute(ops.hub.pool, period, [UUID(task)])
    missing = [item["missing"] for item in found["items"] if item["kind"] == "skipped"]
    return found["all"]["figures"]["skipped"]["not_measured"] or missing


@pytest.mark.parametrize(
    ("first", "again", "judged"),
    [
        # the attempt until the merge counts, not the one begun after it
        ({"conclusion": "success"}, {"conclusion": "failure"}, []),
        ({"conclusion": "failure"}, {"conclusion": "success"}, [["checks"]]),
        # a further attempt that ended before the merge replaces the first
        ({"conclusion": "failure"}, {"conclusion": "success", "seen": 100}, []),
        # the first attempt began with the run, so it was running at the merge
        ({"conclusion": "success", "seen": 112}, None, [["checks"]]),
        # the hub does not know the attempts before, nor when this one began
        (None, {"conclusion": "success"}, "not_stored"),
    ],
)
def test_a_light_run_counts_as_it_stood_at_the_merge(
    ops: Ops, monkeypatch: pytest.MonkeyPatch, first: Any, again: Any, judged: Any
) -> None:
    """The run is of 81 minutes, the merge of 110; a further attempt was seen at 120 unless it says otherwise."""
    since, _until = _period(ops)
    task, repo = _led(ops, since)
    _rule(ops, since)
    monkeypatch.setattr(light, "LIGHT", {REPO.lower(): ("ci.yml",)})
    monkeypatch.setattr(light, "RUNS", {REPO.lower(): ("light",)})
    ops.desk.execute("UPDATE hub.core_check SET conclusion = 'skipped' WHERE repo_id = %s", repo)
    ops.desk.execute("DELETE FROM hub.gh_workflow_run")
    for attempt, known, seen in ((1, first, 90), (2, again, 120)):
        if known is not None:
            changes = {**known, "attempt": attempt, "seen": since + timedelta(minutes=known.get("seen", seen))}
            _dispatched(ops, SECOND, since + timedelta(minutes=81), **changes)
    assert _judged(ops, task) == judged


def _mirrored(ops: Ops, kind: str, number: int, conclusion: str, at: datetime, **changes: Any) -> None:
    """A run or status `ci` of the merged head in the mirror of GitHub, or one of another `name`. A run is of the
    workflow `ci`; `changes`: another `workflow`, None while the mirror does not know it, or another `app`, whose run
    has none, with the App's own ID unless `app_id` says otherwise."""
    columns = "sha, context, state"
    app, workflow = changes.get("app", "github-actions"), changes.get("workflow", "ci")
    name = changes.get("name", "ci")
    values: list[str | int] = [name, conclusion]
    if kind != "status":
        columns = "head_sha, name, status, conclusion, suite_id, app_slug, app_id"
        known = {"github-actions": 15368, OURS: APP_ID}.get(app, APP_ID + 1)
        values = [name, "completed", conclusion, number, app, changes.get("app_id", known)]
    digest = ("", "") if kind == "status" else (", fact_digest", ", sha256('x')")
    ops.desk.execute(
        f"INSERT INTO hub.gh_{kind} (id, repository_id, {columns}, as_of, written_at, source, seq, owner{digest[0]})"
        f" VALUES (%s, %s, %s, {', '.join(['%s'] * len(values))}, %s, %s, 'delivery', 1, %s{digest[1]})",
        number,
        GITHUB,
        SECOND,
        *values,
        at,
        at,
        OWNER,
    )
    if kind == "check_run" and workflow is not None and "app" not in changes:
        ops.desk.execute(
            "INSERT INTO hub.gh_workflow_run (id, repository_id, head_sha, attempt, workflow_name, check_suite_id,"
            " status, conclusion, linked_numbers, fact_digest, seq, as_of, written_at, source, owner)"
            " VALUES (%s, %s, %s, 1, %s, %s, 'completed', %s, '{}', sha256('x'), 1, %s, %s, 'delivery', %s)",
            number,
            GITHUB,
            SECOND,
            workflow,
            number,
            conclusion,
            at,
            at,
            OWNER,
        )


@pytest.mark.parametrize("kind", ["check_run", "status"])
@pytest.mark.parametrize(
    ("before", "kept", "judged"),
    [
        (("success", 95), 81, []),
        (("failure", 95), 81, [["checks"]]),
        (None, 81, "not_stored"),  # the hub kept the check before the merge, and nothing of how it stood then
        (None, 112, [["checks"]]),  # it did not exist yet
        (("success", 112), 81, "not_stored"),  # the one in the mirror is no older than the merge
    ],
)
def test_a_check_run_again_after_the_merge_counts_as_it_stood_at_the_merge(
    ops: Ops, kind: str, before: tuple[str, int] | None, kept: int, judged: Any
) -> None:
    since, _until = _period(ops)
    task, repo = _led(ops, since)
    _rule(ops, since)
    ops.desk.execute("DELETE FROM hub.core_check WHERE repo_id = %s", repo)

    def at(minutes: int) -> datetime:
        return since + timedelta(minutes=minutes)

    _check(ops, repo, SECOND, at(113), at(115), kept=at(kept), kind=kind, id=8)
    if before is not None:
        _mirrored(ops, kind, 7, before[0], at(before[1]))
    _mirrored(ops, kind, 8, "success", at(115))
    assert _judged(ops, task) == judged


@pytest.mark.parametrize(
    ("kind", "between", "judged"),
    [
        ("check_run", 112, "not_stored"),  # it may have been running at the merge, whatever the run before it was
        ("check_run", 100, []),  # it ended before the merge, so it counts
        ("status", 112, []),  # a status is of one moment: this one came after the merge
    ],
)
def test_a_run_between_that_ended_after_the_merge_leaves_the_check_unknown(
    ops: Ops, kind: str, between: int, judged: Any
) -> None:
    """Three runs of one name: the first is green before the merge of 110, the hub's row keeps only the third."""
    since, _until = _period(ops)
    task, repo = _led(ops, since)
    _rule(ops, since)
    ops.desk.execute("DELETE FROM hub.core_check WHERE repo_id = %s", repo)

    def at(minutes: int) -> datetime:
        return since + timedelta(minutes=minutes)

    _check(ops, repo, SECOND, at(113), at(115), kept=at(81), kind=kind, id=9)
    for number, seen in ((7, 95), (8, between), (9, 115)):
        _mirrored(ops, kind, number, "success", at(seen))
    assert _judged(ops, task) == judged


@pytest.mark.parametrize("conclusion", ["success", "failure"])
@pytest.mark.parametrize(
    ("workflow", "judged"),
    [
        ("ci", "not_stored"),
        (None, "not_stored"),  # it may be of the same workflow
        ("other", []),  # no run of this one came before, so the check did not exist yet
    ],
)
def test_a_younger_row_does_not_hide_an_earlier_run_last_seen_after_the_merge(
    ops: Ops, workflow: str | None, conclusion: str, judged: Any
) -> None:
    """The merge is of 110 minutes. The hub has its row since 114, of a run begun at 113; the run before it was last
    seen at 112, so it may have been running at the merge. Another check was green. Red before: the check counted as
    one that did not exist yet, and the merge was judged."""
    since, _until = _period(ops)
    task, repo = _led(ops, since)
    _rule(ops, since)
    ops.desk.execute("DELETE FROM hub.core_check WHERE repo_id = %s", repo)

    def at(minutes: int) -> datetime:
        return since + timedelta(minutes=minutes)

    _mirrored(ops, "check_run", 7, conclusion, at(112), workflow=workflow)
    _check(ops, repo, SECOND, at(113), at(115), kept=at(114), id=9)
    _check(ops, repo, SECOND, at(90), at(95), id=3, name="lint")
    assert _judged(ops, task) == judged


@pytest.mark.parametrize(
    ("runs", "judged"),
    [
        ([("failure", 95, "ci"), ("failure", 112, "ci")], [["checks"]]),  # whichever counted at the merge, it was red
        ([("failure", 95, None)], [["checks"]]),  # and of whichever workflow it is
        ([("failure", 95, "ci"), ("success", 112, "ci")], [["checks"]]),  # the green one had not ended yet
        ([("success", 95, "ci"), ("failure", 112, "ci")], "not_stored"),
        ([("success", 95, None)], "not_stored"),
    ],
)
def test_a_check_whose_every_run_failed_was_red_at_the_merge(
    ops: Ops, runs: list[tuple[str, int, str | None]], judged: Any
) -> None:
    """Each run: its conclusion, when it was last seen and its workflow. The merge is of 110 minutes, the hub's own row
    of a green run begun after it."""
    since, _until = _period(ops)
    task, repo = _led(ops, since)
    _rule(ops, since)
    ops.desk.execute("DELETE FROM hub.core_check WHERE repo_id = %s", repo)
    for number, (conclusion, minutes, workflow) in enumerate(runs, start=5):
        _mirrored(ops, "check_run", number, conclusion, since + timedelta(minutes=minutes), workflow=workflow)
    began, ended = since + timedelta(minutes=113), since + timedelta(minutes=115)
    _check(ops, repo, SECOND, began, ended, kept=since + timedelta(minutes=81), id=9)
    _check(ops, repo, SECOND, since + timedelta(minutes=90), since + timedelta(minutes=95), id=3, name="other")
    assert _judged(ops, task) == judged


@pytest.mark.parametrize("after", [True, False])
@pytest.mark.parametrize(
    ("newer", "judged"),
    [
        (None, "not_stored"),  # the green run may be of either workflow
        ("other", [["checks"]]),  # it is of the other one, so the red run counts
        ("ci", []),
    ],
)
def test_a_green_run_of_an_unknown_workflow_hides_no_red_one(
    ops: Ops, after: bool, newer: str | None, judged: Any
) -> None:
    """Two workflows have a check `ci`: the one of `ci` was red before the merge, then a green one came whose workflow
    the mirror may not know. Either both rows of the hub are of then, or its row is of a run begun `after` the merge."""
    since, _until = _period(ops)
    task, repo = _led(ops, since)
    _rule(ops, since)
    ops.desk.execute("DELETE FROM hub.core_check WHERE repo_id = %s", repo)

    def at(minutes: int) -> datetime:
        return since + timedelta(minutes=minutes)

    _mirrored(ops, "check_run", 7, "failure", at(95))
    _mirrored(ops, "check_run", 8, "success", at(100), workflow=newer)
    if after:
        _check(ops, repo, SECOND, at(113), at(115), kept=at(81), id=9)
    else:
        _check(ops, repo, SECOND, at(90), at(95), id=7, conclusion="failure")
        _check(ops, repo, SECOND, at(97), at(100), id=8, workflow="")
    assert _judged(ops, task) == judged


def test_the_workflow_of_a_run_is_that_of_its_own_owner(ops: Ops) -> None:
    """The mirror may keep one run for two owners: the other one's row neither fails the question nor is read."""
    since, _until = _period(ops)
    task, repo = _led(ops, since)
    ops.desk.execute("DELETE FROM hub.core_check WHERE repo_id = %s", repo)
    _mirrored(ops, "check_run", 7, "success", since + timedelta(minutes=95))
    ops.desk.execute(
        "INSERT INTO hub.gh_check_run (id, repository_id, head_sha, name, status, conclusion, suite_id, app_slug,"
        " as_of, written_at, source, seq, owner, fact_digest)"
        " SELECT id, repository_id, head_sha, name, status, conclusion, suite_id, 'foreign-app', as_of,"
        " written_at, source, seq, 'another-owner', fact_digest FROM hub.gh_check_run"
        " WHERE id = 7"
    )
    _check(ops, repo, SECOND, since + timedelta(minutes=90), since + timedelta(minutes=95), id=7, workflow="")
    assert [check.workflow for check in _pull_of(ops, task).checks if check.head == SECOND] == ["ci"]


@pytest.mark.parametrize(("app", "judged"), [("invented-app", []), ("another-app", "not_stored")])
def test_the_run_of_another_app_has_no_workflow_and_is_known_all_the_same(ops: Ops, app: str, judged: Any) -> None:
    """Its App tells its runs apart; nothing else of the name stood at the merge where the App is another one."""
    since, _until = _period(ops)
    task, repo = _led(ops, since)
    _rule(ops, since)
    ops.desk.execute("DELETE FROM hub.core_check WHERE repo_id = %s", repo)
    for number, minutes, name in ((7, 95, app), (9, 115, "invented-app")):
        _mirrored(ops, "check_run", number, "success", since + timedelta(minutes=minutes), app=name)
    began, ended = since + timedelta(minutes=113), since + timedelta(minutes=115)
    _check(ops, repo, SECOND, began, ended, kept=since + timedelta(minutes=81), id=9, workflow="")
    assert _judged(ops, task) == judged


@pytest.mark.parametrize(("seen", "judged"), [(112, "not_stored"), (100, [["checks"]])])
def test_a_red_run_of_another_app_seen_after_the_merge_proves_nothing(ops: Ops, seen: int, judged: Any) -> None:
    """Another App may turn its run from green to red: the second red one was last seen at `seen`, the merge was at 110,
    and the hub's own row is of a third run begun after it."""
    since, _until = _period(ops)
    task, repo = _led(ops, since)
    _rule(ops, since)
    ops.desk.execute("DELETE FROM hub.core_check WHERE repo_id = %s", repo)
    for number, minutes, conclusion in ((7, 95, "failure"), (8, seen, "failure"), (9, 115, "success")):
        _mirrored(ops, "check_run", number, conclusion, since + timedelta(minutes=minutes), app="invented-app")
    began, ended = since + timedelta(minutes=113), since + timedelta(minutes=115)
    _check(ops, repo, SECOND, began, ended, kept=since + timedelta(minutes=81), id=9, workflow="")
    assert _judged(ops, task) == judged


@pytest.mark.parametrize(
    ("kind", "detail", "outcomes", "found"),
    [
        ("ci_recover", {}, ("claimed", "done"), True),
        ("ci_dispatch", {"cycle": "1"}, ("claimed", "done"), True),
        ("ci_dispatch", {"cycle": "0"}, ("claimed", "done"), False),  # the first start of the head
        ("ci_dispatch", {}, ("claimed", "done"), False),
        ("ci_recover", {}, (), False),  # nobody carried it out
        ("ci_recover", {}, ("claimed", "refused:unsent"), False),
        ("ci_recover", {}, ("stale",), False),
    ],
)
def test_a_further_start_the_hub_carried_out_is_repeated(
    ops: Ops, kind: str, detail: dict[str, str], outcomes: tuple[str, ...], found: bool
) -> None:
    since, _until = _period(ops)
    task, repo = _led(ops, since)
    at = since + timedelta(minutes=90)
    ops.desk.execute(
        "INSERT INTO hub.core_pull_intent (id, org_id, repo_id, number, head_sha, kind, key, mode, detail, recorded_at)"
        " VALUES (%s, %s, %s, %s, %s, %s, %s, 'live', %s, %s)",
        str(uuid7()),
        ops.desk.org,
        repo,
        NUMBER,
        SECOND,
        kind,
        "e" * 64,
        Jsonb(detail),
        at,
    )
    for outcome in outcomes:
        ops.desk.execute(
            "INSERT INTO hub.core_pull_intent_run (id, org_id, key, outcome, ran_at) VALUES (%s, %s, %s, %s, %s)",
            str(uuid7()),
            ops.desk.org,
            "e" * 64,
            outcome,
            at,
        )
    assert _pull_of(ops, task).restarts == (((SECOND, at),) if found else ())


def test_waits_before_the_first_kept_hour_are_not_stored(ops: Ops) -> None:
    """The same question each time, asked again once its answer is older than `KEPT`: the hub's clock stands still, so
    without moving it two questions would carry the same time and neither would be the newest."""
    since, until = _period(ops)
    period = {"since": format_time(since), "until": format_time(until)}
    task, _repo = _led(ops, since)
    ops.desk.execute(
        "INSERT INTO hub.platform_role (user_id, role, granted_seq) VALUES (%s, 'operator', 1)", ops.scene.writer.id
    )

    def waits() -> tuple[Any, Any]:
        ops.hub.clock.advance(figurestore.KEPT.total_seconds() + 1)
        _ask(ops, [task], actor=ops.scene.writer, **period)
        assert figurestore.run_pass(_context(ops)) == 1
        answer = _ask(ops, [task], actor=ops.scene.writer, **period)[1]
        own = answer["figures"]["all"]["figures"]["github_waits"]
        return (own["count"], own["not_measured"]), _hub_waits(answer)

    assert waits() == ((None, "not_stored"), (None, None, "not_stored"))
    _hub_waited(ops, since + timedelta(hours=2))
    assert waits() == ((None, "not_stored"), (None, None, "not_stored"))
    _hub_waited(ops, since)
    assert waits() == ((2, None), (6, 70, None))
    assert ops.desk.rows("SELECT count(*), count(DISTINCT question) FROM hub.coordinator_figures") == [(3, 1)]


@pytest.mark.parametrize(
    ("word", "own", "read", "missing"),
    [
        ("1:no_defect@head 2:none", "model-one", True, ["review_2"]),
        ("1:no_defect@head 2:no_defect", "model-one", True, ["review_2"]),  # the clean one was of an older head
        ("1:no_defect@head 2:no_defect@head", "model-one", True, []),  # the hub counted it then
        (None, "model-one", True, []),  # the rule of then is not known
        ("1:no_defect@head 2:none", "model-two", True, []),
        ("1:no_defect@head 2:none", None, False, []),  # nobody read its model
    ],
)
def test_a_review_2_of_a_model_the_hub_did_not_count_is_none(
    ops: Ops, word: str | None, own: str | None, read: bool, missing: list[str]
) -> None:
    since, _until = _period(ops)
    task, repo = _led(ops, since)
    _review(ops, repo, 2, "no_defect", comment=88, at=since + timedelta(minutes=100), head=SECOND)
    ops.desk.execute("UPDATE hub.core_review SET model = %s, model_read = %s WHERE run = 2", own, read)
    ops.desk.execute("UPDATE hub.core_pull SET review2_model = 'model-two' WHERE repo_id = %s", repo)
    if word is not None:
        _change(ops, repo, NUMBER, since + timedelta(minutes=101), "review", "1:none 2:none", word)
    # what the hub says after the merge changes nothing
    _change(ops, repo, NUMBER, since + timedelta(minutes=120), "review", "1:none 2:none", "1:none 2:none")
    assert _merged(ops, task) == (missing, [])


def test_the_light_checks_of_the_repository_are_asked_for(ops: Ops, monkeypatch: pytest.MonkeyPatch) -> None:
    """A placeholder that was skipped is no check; only the runs of the light workflow pass for it, no status and no job
    of another workflow with its name, and the hub's own statuses are none."""
    since, _until = _period(ops)
    task, repo = _led(ops, since)
    _rule(ops, since)
    monkeypatch.setattr(light, "LIGHT", {REPO.lower(): ("ci.yml",)})
    monkeypatch.setattr(light, "RUNS", {REPO.lower(): ("light",)})
    ops.desk.execute("UPDATE hub.core_check SET conclusion = 'skipped' WHERE repo_id = %s", repo)
    pull = _pull_of(ops, task)
    assert (pull.light, sorted((check.name, check.workflow) for check in pull.checks)) == (
        (".github/workflows/ci.yml",),
        [("ci", "ci"), ("light", ".github/workflows/ci.yml")],
    )
    assert _merged(ops, task) == ([], ["review_2"])  # the run of the light workflow, dispatched at 81 minutes
    ops.desk.execute("UPDATE hub.gh_workflow_run SET conclusion = 'failure'")
    assert _merged(ops, task) == (["checks"], [])
    ops.desk.execute("DELETE FROM hub.gh_workflow_run")
    assert _merged(ops, task) == (["checks"], [])
    for name in ("light", "agent/hub"):
        ops.desk.execute(
            "INSERT INTO hub.core_check (id, org_id, repo_id, head_sha, kind, name, status, conclusion, github_id,"
            " started_at, updated_at, read_at) VALUES (%s, %s, %s, %s, 'status', %s, 'completed', %s, 7, %s, %s, %s)",
            str(uuid7()),
            ops.desk.org,
            repo,
            SECOND,
            name,
            "success" if name == "light" else "failure",
            *[since + timedelta(minutes=90)] * 3,
        )
    assert sorted(check.name for check in _pull_of(ops, task).checks) == ["ci", "light"]
    assert _merged(ops, task) == (["checks"], [])
    began, ended = since + timedelta(minutes=90), since + timedelta(minutes=95)
    _check(ops, repo, SECOND, began, ended, id=8, name="light", workflow="other")
    assert _merged(ops, task) == (["checks"], [])
    # a job of a workflow with the name of the light one: of which file it is, only the mirror's run of the file says
    _check(ops, repo, SECOND, began, ended, id=9, name="job", workflow="light")
    assert _judged(ops, task) == "not_stored"
    _dispatched(ops, SECOND, since + timedelta(minutes=81))
    assert _merged(ops, task) == ([], ["review_2"])


@pytest.mark.parametrize("workflow", ["agent/ci", "app contradicts itself: agent/ci"])
def test_a_job_of_a_workflow_named_like_the_aggregate_does_not_pass_for_it(
    ops: Ops, monkeypatch: pytest.MonkeyPatch, workflow: str
) -> None:
    since, _until = _period(ops)
    task, repo = _led(ops, since)
    _rule(ops, since)
    monkeypatch.setattr(light, "PLATFORM", {REPO.lower(): ("checks",)})
    began, ended = since + timedelta(minutes=90), since + timedelta(minutes=95)
    _check(ops, repo, SECOND, began, ended, id=9, name="lint", workflow=workflow)
    assert _judged(ops, task) == [["checks"]]


@pytest.mark.parametrize(("status", "run"), [(7, 8), (8, 7)])
def test_no_check_run_replaces_a_commit_status(ops: Ops, status: int, run: int) -> None:
    """The red status `ci` stands whatever number a green check run of the name has, of which no workflow is known."""
    since, _until = _period(ops)
    task, repo = _led(ops, since)
    _rule(ops, since)
    ops.desk.execute("DELETE FROM hub.core_check WHERE repo_id = %s", repo)
    began, ended = since + timedelta(minutes=90), since + timedelta(minutes=95)
    _check(ops, repo, SECOND, began, ended, id=status, kind="status", conclusion="failure")
    _check(ops, repo, SECOND, began, ended, id=run, workflow="")
    assert _judged(ops, task) == [["checks"]]


def _facts(ops: Ops, repo: str, at: datetime | None, **changes: Any) -> None:
    """The kept facts of the pull request as a build of `at` left them (None: of now, after every merge); `changes`:
    another `head` or `base`, a `failure`, and the `facts`."""
    ops.desk.execute(
        "INSERT INTO hub.core_pull_facts (repo_id, number, org_id, head_sha, base_ref, facts, checks_read, failure,"
        " built_at, source_read_at) VALUES (%s, %s, %s, %s, %s, %s, true, %s, COALESCE(%s::timestamptz, now()), now())"
        " ON CONFLICT (repo_id, number) DO UPDATE SET head_sha = excluded.head_sha, base_ref = excluded.base_ref,"
        " facts = excluded.facts, failure = excluded.failure, built_at = excluded.built_at",
        repo,
        NUMBER,
        ops.desk.org,
        changes.get("head", SECOND),
        changes.get("base", "develop"),
        Jsonb({"checks": "success", "light_missing": False, "heavy_rows_v2": "success"} | changes.get("facts", {})),
        changes.get("failure"),
        at,
    )


CONTROLLER = light.controller()


@pytest.mark.parametrize(
    ("entries", "facts", "judged"),
    [
        ([(7, "success", 100, CONTROLLER)], {}, []),
        # no row but the facts of the merge says under which definition it passed
        ([(7, "success", 100, CONTROLLER)], None, "not_stored"),
        ([(7, "success", 100, CONTROLLER)], {"light_missing": True}, "not_stored"),
        ([(7, "success", 107, CONTROLLER)], {}, "not_stored"),  # newer than the facts
        # one of another account or App never passes for it
        ([(7, "success", 100, "dev-one")], {}, [["checks"]]),
        ([(7, "success", 100, CONTROLLER), (8, "success", 101, "dev-one")], {}, []),
        # its newest one until the merge counts
        ([(7, "success", 100, CONTROLLER), (8, "failure", 101, CONTROLLER)], {}, [["checks"]]),
        ([(7, "success", 100, CONTROLLER), (8, "failure", 112, CONTROLLER)], {}, []),
        ([], {}, [["checks"]]),
    ],
)
@pytest.mark.parametrize("form", ["status", "check_run"])
def test_the_aggregate_of_the_platform_counts_only_from_its_controller(
    ops: Ops, monkeypatch: pytest.MonkeyPatch, *, form: str, entries: Any, facts: Any, judged: Any
) -> None:
    """Each entry: its number, state, when it was seen and its account. The facts are of 105 minutes, the merge of
    110. A check run is one row the hub sees change, so one seen after the merge may have run at it."""
    since, _until = _period(ops)
    task, repo = _led(ops, since)
    _rule(ops, since)
    monkeypatch.setattr(light, "PLATFORM", {REPO.lower(): ("checks",)})
    if facts is not None:
        _facts(ops, repo, since + timedelta(minutes=105), facts=facts)
    for number, state, minutes, account in entries:
        _reported(ops, form, number, state, since + timedelta(minutes=minutes), account=account)
    late = form == "check_run" and any(minutes > 110 for _, _, minutes, _ in entries)
    assert _judged(ops, task) == ("not_stored" if late else judged)


def _reported(
    ops: Ops,
    form: str,
    number: int,
    state: str,
    seen: datetime,
    *,
    account: str | None,
    app: int | None = None,
    name: str = "agent/ci",
) -> None:
    """The aggregate `agent/ci` of the merged head in the mirror, or another check of the controller (`name`), in one of
    its two forms; `app`: the ID of the App of a check run, which is queued in the state `pending`."""
    if form == "status":
        ops.desk.execute(
            "INSERT INTO hub.gh_status (id, repository_id, sha, context, state, creator_login, as_of, written_at,"
            " source, seq, owner) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, 'delivery', 1, %s)",
            *(number, GITHUB, SECOND, name, state, account, seen, seen, OWNER),
        )
        return
    stood = ("queued", None) if state == "pending" else ("completed", state)
    ops.desk.execute(
        "INSERT INTO hub.gh_check_run (id, repository_id, head_sha, name, status, conclusion, suite_id,"
        " app_id, app_slug, as_of, written_at, source, seq, owner, fact_digest) VALUES (%s, %s, %s, %s,"
        " %s, %s, %s, %s, %s, %s, %s, 'delivery', 1, %s, sha256('x'))",
        *(number, GITHUB, SECOND, name, *stood, number, app),
        *(None if account is None else account.removesuffix("[bot]"), seen, seen, OWNER),
    )


APP_ID = display.app()[0]


@pytest.mark.parametrize(
    ("form", "account", "app", "judged"),
    [
        # a foreign status is no check of the head, a foreign check run is one
        ("status", "dev-one", None, []),
        ("check_run", "dev-one", APP_ID + 1, [["checks"]]),
        # one that contradicts itself or names no ID proves no owner and stands apart
        ("check_run", "dev-one", APP_ID, [["checks"]]),
        ("check_run", CONTROLLER, APP_ID + 1, [["checks"]]),
        ("check_run", "dev-one", None, [["checks"]]),
        # nobody knows whose it is: a red check run holds whoever wrote it, a status only as the controller's
        ("status", None, None, "not_stored"),
        ("status", "no login", None, "not_stored"),  # no account can have this name, so it names nobody
        ("check_run", None, None, [["checks"]]),
    ],
)
def test_a_red_namesake_of_the_green_aggregate_counts_as_what_it_is(
    ops: Ops, monkeypatch: pytest.MonkeyPatch, *, form: str, account: str | None, app: int | None, judged: Any
) -> None:
    """The controller's green one of the same form is a minute older, and the facts of the merge prove it."""
    since, _until = _period(ops)
    task, repo = _led(ops, since)
    _rule(ops, since)
    monkeypatch.setattr(light, "PLATFORM", {REPO.lower(): ("checks",)})
    _facts(ops, repo, since + timedelta(minutes=105))
    _reported(ops, form, 7, "success", since + timedelta(minutes=100), account=CONTROLLER, app=None)
    _reported(ops, form, 8, "failure", since + timedelta(minutes=101), account=account, app=app)
    assert _judged(ops, task) == judged


@pytest.mark.parametrize(
    ("account", "app", "judged"),
    [
        (CONTROLLER, APP_ID, []),
        (None, APP_ID, []),  # the ID alone names the controller
        (CONTROLLER, None, []),
        # the ID and the slug name two Apps, so it is no aggregate
        ("dev-one", APP_ID, [["checks"]]),
        (CONTROLLER, APP_ID + 1, [["checks"]]),
    ],
)
def test_the_app_of_the_aggregate_is_read_by_its_id_and_its_slug(
    ops: Ops, monkeypatch: pytest.MonkeyPatch, *, account: str | None, app: int | None, judged: Any
) -> None:
    since, _until = _period(ops)
    task, repo = _led(ops, since)
    _rule(ops, since)
    monkeypatch.setattr(light, "PLATFORM", {REPO.lower(): ("checks",)})
    _facts(ops, repo, since + timedelta(minutes=105))
    _reported(ops, "check_run", 7, "success", since + timedelta(minutes=100), account=account, app=app)
    assert _judged(ops, task) == judged


@pytest.mark.parametrize(
    ("runs", "began", "judged"),
    [
        ([("failure", 95), ("success", 100)], None, []),  # its newer run replaces the red one
        ([("success", 95), ("failure", 100)], None, [["checks"]]),
        ([("failure", 95), ("success", 112)], None, "not_stored"),  # the newer one may have been running at the merge
        ([("success", 95), ("failure", 112)], None, "not_stored"),
        ([("success", 95), ("success", 112)], 108, [["checks"]]),  # it was: the hub's row says when it began
        ([("failure", 95), ("success", 112)], 111, [["checks"]]),  # it began after the merge
        ([("success", 95), ("failure", 112)], 111, []),
    ],
)
def test_a_foreign_run_named_like_the_aggregate_counts_as_it_stood_at_the_merge(
    ops: Ops, monkeypatch: pytest.MonkeyPatch, *, runs: list[tuple[str, int]], began: int | None, judged: Any
) -> None:
    """The runs of another App beside the controller's green status: each with when it was last seen; the merge was at
    110. `began`: when the newest one began by the hub's own row."""
    since, _until = _period(ops)
    task, repo = _led(ops, since)
    _rule(ops, since)
    monkeypatch.setattr(light, "PLATFORM", {REPO.lower(): ("checks",)})
    _facts(ops, repo, since + timedelta(minutes=105))
    _reported(ops, "status", 7, "success", since + timedelta(minutes=100), account=CONTROLLER)
    for number, (state, minutes) in enumerate(runs, start=20):
        seen = since + timedelta(minutes=minutes)
        _reported(ops, "check_run", number, state, seen, account="dev-one", app=APP_ID + 1)
    if began is not None:
        times = since + timedelta(minutes=began), since + timedelta(minutes=112)
        _check(ops, repo, SECOND, *times, id=21, name="agent/ci", workflow="", conclusion=runs[-1][0])
    assert _judged(ops, task) == judged


def test_a_foreign_run_the_mirror_does_not_know_is_a_check_all_the_same(
    ops: Ops, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The hub's own row names its workflow, so it is none of the controller."""
    since, _until = _period(ops)
    task, repo = _led(ops, since)
    _rule(ops, since)
    monkeypatch.setattr(light, "PLATFORM", {REPO.lower(): ("checks",)})
    _facts(ops, repo, since + timedelta(minutes=105))
    _reported(ops, "status", 7, "success", since + timedelta(minutes=100), account=CONTROLLER)
    began, ended = since + timedelta(minutes=90), since + timedelta(minutes=95)
    _check(ops, repo, SECOND, began, ended, id=8, name="agent/ci", workflow="other", conclusion="failure")
    assert _judged(ops, task) == [["checks"]]


@pytest.mark.parametrize(
    ("form", "known", "kept", "judged"),
    [
        # the newest one decides: a red status may be the controller's, a red check run holds whoever wrote it
        ("status", "success", (9, "failure", 102), "not_stored"),
        ("check_run", "success", (9, "failure", 102), [["checks"]]),
        ("status", "failure", (9, "success", 102), "not_stored"),
        ("status", "failure", (9, "failure", 102), [["checks"]]),
        ("status", "success", (9, "success", 102), []),  # whoever wrote it, a green one of the controller counted
        # an older status is replaced whoever wrote it, an older red check run only if it was the controller's
        ("status", "success", (7, "failure", 98), []),
        ("check_run", "success", (7, "failure", 98), "not_stored"),
        # one begun after the merge did not stand at it
        ("status", "success", (9, "failure", 112), []),
    ],
)
def test_the_newest_aggregate_the_hub_knows_is_never_passed_over(
    ops: Ops, monkeypatch: pytest.MonkeyPatch, *, form: str, known: str, kept: tuple[int, str, int], judged: Any
) -> None:
    """The mirror knows the controller's one of number 8 at 100 minutes, the hub's own row alone the `kept` one: its
    number, its state and when it was. The facts of 105 say that everything passed, the merge was at 110."""
    since, _until = _period(ops)
    task, repo = _led(ops, since)
    _rule(ops, since)
    monkeypatch.setattr(light, "PLATFORM", {REPO.lower(): ("checks",)})
    _facts(ops, repo, since + timedelta(minutes=105))
    _reported(ops, form, 8, known, since + timedelta(minutes=100), account=CONTROLLER)
    number, state, minutes = kept
    at = since + timedelta(minutes=minutes)
    _check(ops, repo, SECOND, at, at, kept=at, kind=form, id=number, name="agent/ci", workflow="", conclusion=state)
    assert _judged(ops, task) == judged


@pytest.mark.parametrize(("other", "judged"), [("success", "not_stored"), ("failure", [["checks"]])])
def test_an_unproven_aggregate_hides_no_other_red_check(
    ops: Ops, monkeypatch: pytest.MonkeyPatch, other: str, judged: Any
) -> None:
    """Without the facts nobody knows whether the green aggregate counted; the other check stood either way."""
    since, _until = _period(ops)
    task, repo = _led(ops, since)
    _rule(ops, since)
    monkeypatch.setattr(light, "PLATFORM", {REPO.lower(): ("checks",)})
    _reported(ops, "status", 7, "success", since + timedelta(minutes=100), account=CONTROLLER)
    began, ended = since + timedelta(minutes=90), since + timedelta(minutes=95)
    _check(ops, repo, SECOND, began, ended, id=5, name="other", conclusion=other)
    assert _judged(ops, task) == judged


@pytest.mark.parametrize(
    ("entries", "facts", "judged"),
    [
        # nobody knows whose it is, but there is no green one
        ([("status", "failure", 100, None)], False, [["checks"]]),
        # both forms of one report: the red one counts, whichever was written last
        ([("status", "failure", 100, CONTROLLER), ("check_run", "success", 100.5, CONTROLLER)], False, [["checks"]]),
        ([("status", "success", 100, CONTROLLER), ("check_run", "failure", 100.5, CONTROLLER)], False, [["checks"]]),
        # also where the build that passed missed the red one
        ([("status", "success", 100, CONTROLLER), ("check_run", "failure", 100.5, CONTROLLER)], True, [["checks"]]),
        ([("status", "failure", 100, CONTROLLER), ("check_run", "success", 100.5, CONTROLLER)], True, [["checks"]]),
        ([("status", "success", 100, CONTROLLER), ("check_run", "failure", 104, CONTROLLER)], True, [["checks"]]),
        # further apart the later one counts, and a green one needs the facts
        ([("status", "success", 100, CONTROLLER), ("check_run", "failure", 104, CONTROLLER)], False, [["checks"]]),
        ([("status", "failure", 100, CONTROLLER), ("check_run", "success", 104, CONTROLLER)], False, "not_stored"),
        ([("status", "failure", 100, CONTROLLER), ("check_run", "success", 104, CONTROLLER)], True, []),
        ([("status", "failure", 100, CONTROLLER), ("check_run", "success", 104, None)], True, "not_stored"),
        # the check run ended after the merge, so it was unfinished or not there yet, however old the red status was
        ([("status", "failure", 109.5, CONTROLLER), ("check_run", "success", 112, CONTROLLER)], False, [["checks"]]),
        ([("status", "failure", 100, CONTROLLER), ("check_run", "success", 112, CONTROLLER)], False, [["checks"]]),
    ],
)
def test_a_red_aggregate_is_known_without_the_facts(
    ops: Ops, monkeypatch: pytest.MonkeyPatch, entries: Any, facts: bool, judged: Any
) -> None:
    """Each entry: its form, state, when it was seen and its account. The merge is of 110 minutes, the facts of 105."""
    since, _until = _period(ops)
    task, repo = _led(ops, since)
    _rule(ops, since)
    monkeypatch.setattr(light, "PLATFORM", {REPO.lower(): ("checks",)})
    if facts:
        _facts(ops, repo, since + timedelta(minutes=105))
    for number, (form, state, minutes, account) in enumerate(entries, start=7):
        _reported(ops, form, number, state, since + timedelta(minutes=minutes), account=account)
    assert _judged(ops, task) == judged


@pytest.mark.parametrize(
    ("kept", "conclusion", "judged"),
    [(90, "success", "not_stored"), (90, "failure", [["checks"]]), (112, "success", [["checks"]])],
)
def test_an_aggregate_the_mirror_does_not_know_is_of_an_unknown_account(
    ops: Ops, monkeypatch: pytest.MonkeyPatch, kept: int, conclusion: str, judged: Any
) -> None:
    """One the hub kept first after the merge did not stand at it, and a red one passes for nobody."""
    since, _until = _period(ops)
    task, repo = _led(ops, since)
    _rule(ops, since)
    monkeypatch.setattr(light, "PLATFORM", {REPO.lower(): ("checks",)})
    _facts(ops, repo, since + timedelta(minutes=105))
    at = since + timedelta(minutes=kept)
    _check(ops, repo, SECOND, at, at, kept=at, kind="status", name="agent/ci", conclusion=conclusion)
    assert _judged(ops, task) == judged


def _platform(ops: Ops, monkeypatch: pytest.MonkeyPatch) -> tuple[str, str, datetime]:
    """`_led` in a repository whose light checks the platform runs; only its checks are open. Last when it began."""
    since, _until = _period(ops)
    task, repo = _led(ops, since)
    _rule(ops, since)
    monkeypatch.setattr(light, "PLATFORM", {REPO.lower(): ("checks",)})
    return task, repo, since


PLACES = {"before": (102, 103), "across": (108, 112), "after": (111, 112)}
"""When the newest run began and ended beside the merge at 110 minutes."""


@pytest.mark.parametrize("built", [None, 98, 105])
@pytest.mark.parametrize("older", [None, "failure", "success"])
@pytest.mark.parametrize("place", ["before", "across", "after"])
def test_a_run_of_the_aggregate_counts_by_when_it_began_and_ended(
    ops: Ops, monkeypatch: pytest.MonkeyPatch, *, place: str, older: str | None, built: int | None
) -> None:
    """The controller's newest check run is green, and the hub's own row says when it was; an `older` one ended at 100.
    The facts that say that everything passed are `built` before or after the older one, or there are none."""
    task, repo, since = _platform(ops, monkeypatch)
    began, ended = (since + timedelta(minutes=minutes) for minutes in PLACES[place])
    if older is not None:
        _reported(ops, "check_run", 7, older, since + timedelta(minutes=100), account=CONTROLLER)
    _reported(ops, "check_run", 8, "success", ended, account=CONTROLLER)
    _check(ops, repo, SECOND, began, ended, id=8, name="agent/ci", workflow="")
    if built is not None:
        _facts(ops, repo, since + timedelta(minutes=built))
    if place != "before" and older != "success":
        expected: Any = [["checks"]]  # unfinished, missing or red, whatever the facts say
    elif place == "across" or built != 105:
        expected = "not_stored"  # the newest one may have been created after the merge, or nothing proves the green one
    else:
        expected = []
    assert _judged(ops, task) == expected


@pytest.mark.parametrize(
    ("status", "times", "facts", "judged"),
    [
        (("success", 100), (108, 112), True, "not_stored"),  # the run counted if it was there, else the green status
        (("success", 100), (90, 112), True, []),  # the status is the later word even if it was
        (("success", 100), (90, 112), False, "not_stored"),
        (("success", 100), (111, 112), True, []),
        (("success", 100), (111, 112), False, "not_stored"),
        (("success", 107), (111, 112), True, "not_stored"),  # the facts of 105 are older than the status
        (("failure", 100), (108, 112), True, [["checks"]]),
        (("failure", 100), (111, 112), True, [["checks"]]),
        (("pending", 100), (111, 112), True, [["checks"]]),
    ],
)
def test_a_status_of_the_aggregate_beside_a_run_around_the_merge(
    ops: Ops,
    monkeypatch: pytest.MonkeyPatch,
    *,
    status: tuple[str, int],
    times: tuple[int, int],
    facts: bool,
    judged: Any,
) -> None:
    """The controller reported the aggregate in both forms; `times`: when its only check run began and ended."""
    task, repo, since = _platform(ops, monkeypatch)
    began, ended = (since + timedelta(minutes=minutes) for minutes in times)
    _reported(ops, "status", 7, status[0], since + timedelta(minutes=status[1]), account=CONTROLLER)
    _reported(ops, "check_run", 8, "success", ended, account=CONTROLLER)
    _check(ops, repo, SECOND, began, ended, id=8, name="agent/ci", workflow="")
    if facts:
        _facts(ops, repo, since + timedelta(minutes=105))
    assert _judged(ops, task) == judged


@pytest.mark.parametrize(
    ("older", "known", "times", "kept", "judged"),
    [
        # the mirror alone knows the newest run: when it began nobody kept, but it ended after the merge
        (None, True, None, None, [["checks"]]),
        ("failure", True, None, None, [["checks"]]),
        ("success", True, None, None, "not_stored"),
        # the hub's own row alone knows it
        (None, False, (108, 112), None, [["checks"]]),
        ("failure", False, (108, 112), None, [["checks"]]),
        ("success", False, (108, 112), None, "not_stored"),
        ("success", False, (111, 112), None, []),
        # the hub held its row before the merge, so there was an older run, of which the mirror knows nothing
        (None, True, (111, 112), 81, "not_stored"),
        (None, False, (111, 112), 81, "not_stored"),
        ("failure", True, (111, 112), 81, [["checks"]]),
    ],
)
def test_a_run_of_the_aggregate_around_the_merge_that_one_source_knows(
    ops: Ops,
    monkeypatch: pytest.MonkeyPatch,
    *,
    older: str | None,
    known: bool,
    times: tuple[int, int] | None,
    kept: int | None,
    judged: Any,
) -> None:
    """The newest run is green and ended at 112, the `older` one at 100, the facts are of 105. `known`: the mirror has
    the newest one; `times`: the hub's own row of it; `kept`: when the hub first had that row."""
    task, repo, since = _platform(ops, monkeypatch)
    _facts(ops, repo, since + timedelta(minutes=105))
    if older is not None:
        _reported(ops, "check_run", 7, older, since + timedelta(minutes=100), account=CONTROLLER)
    if known:
        _reported(ops, "check_run", 8, "success", since + timedelta(minutes=112), account=CONTROLLER)
    if times is not None:
        began, ended = (since + timedelta(minutes=minutes) for minutes in times)
        first = None if kept is None else since + timedelta(minutes=kept)
        _check(ops, repo, SECOND, began, ended, kept=first, id=8, name="agent/ci", workflow="")
    assert _judged(ops, task) == judged


OURS = display.app()[1]


@pytest.mark.parametrize(
    ("place", "older", "own", "other"),
    [
        ("before", None, [], []),
        ("before", "failure", [], []),
        # the controller may create a run later than the start it names, another App or GitHub's workflow does not
        ("across", None, "not_stored", [["checks"]]),
        ("across", "failure", [["checks"]], [["checks"]]),
        ("across", "success", "not_stored", [["checks"]]),
        ("after", None, [], []),
        ("after", "failure", [["checks"]], [["checks"]]),
        ("after", "success", [], []),
    ],
)
@pytest.mark.parametrize("app", [OURS, "invented-app", None])
def test_a_single_job_counts_by_when_it_began_and_ended(
    ops: Ops, monkeypatch: pytest.MonkeyPatch, *, app: str | None, place: str, older: str | None, own: Any, other: Any
) -> None:
    """A green run `ci` of an App, or of a workflow of GitHub, or `agent/checks` of the controller, beside a proven
    green aggregate; the older one ended at 95 minutes."""
    task, repo, since = _platform(ops, monkeypatch)
    ops.desk.execute("DELETE FROM hub.core_check WHERE repo_id = %s", repo)
    _facts(ops, repo, since + timedelta(minutes=105))
    _reported(ops, "status", 5, "success", since + timedelta(minutes=100), account=CONTROLLER)
    began, ended = (since + timedelta(minutes=minutes) for minutes in PLACES[place])
    source: dict[str, Any] = {} if app is None else {"app": app}
    name = "agent/checks" if app == OURS else "ci"
    if older is not None:
        _mirrored(ops, "check_run", 7, older, since + timedelta(minutes=95), name=name, **source)
    _mirrored(ops, "check_run", 8, "success", ended, name=name, **source)
    _check(ops, repo, SECOND, began, ended, id=8, name=name, workflow="")
    assert _judged(ops, task) == (own if app == OURS else other)


@pytest.mark.parametrize(("app", "judged"), [(OURS, [["checks"]]), ("invented-app", "not_stored")])
def test_a_run_of_the_controller_that_ended_after_the_merge_was_never_green_at_it(
    ops: Ops, monkeypatch: pytest.MonkeyPatch, app: str, judged: Any
) -> None:
    """After a red run one that ended green at 112, and the hub's row of a third begun at 113: red or unfinished either
    way. Another App may have ended its run a second time."""
    task, repo, since = _platform(ops, monkeypatch)
    ops.desk.execute("DELETE FROM hub.core_check WHERE repo_id = %s", repo)
    _facts(ops, repo, since + timedelta(minutes=105))
    _reported(ops, "status", 5, "success", since + timedelta(minutes=100), account=CONTROLLER)
    name = "agent/checks" if app == OURS else "ci"
    for number, minutes, conclusion in ((7, 95, "failure"), (8, 112, "success"), (9, 115, "success")):
        _mirrored(ops, "check_run", number, conclusion, since + timedelta(minutes=minutes), app=app, name=name)
    began, ended = since + timedelta(minutes=113), since + timedelta(minutes=115)
    _check(ops, repo, SECOND, began, ended, kept=since + timedelta(minutes=81), id=9, name=name, workflow="")
    assert _judged(ops, task) == judged


@pytest.mark.parametrize(
    ("mirror", "kept", "judged"),
    [
        # each source may know the end of the run the other one still shows as queued
        (("pending", 90), ("success", 95), []),
        (("pending", 90), ("failure", 95), [["checks"]]),
        # both know an end: the later one counts
        (("success", 95), ("failure", 97), [["checks"]]),
        (("failure", 95), ("success", 97), []),
    ],
)
def test_one_run_both_sources_know_stands_as_the_later_one_says(
    ops: Ops, monkeypatch: pytest.MonkeyPatch, mirror: tuple[str, int], kept: tuple[str, int], judged: Any
) -> None:
    """A run `agent/ci` of another App beside the proven green aggregate."""
    task, repo, since = _platform(ops, monkeypatch)
    _facts(ops, repo, since + timedelta(minutes=105))
    _reported(ops, "status", 5, "success", since + timedelta(minutes=100), account=CONTROLLER)
    at = since + timedelta(minutes=mirror[1])
    _reported(ops, "check_run", 20, mirror[0], at, account="invented-app", app=APP_ID + 1)
    times = since + timedelta(minutes=90), since + timedelta(minutes=kept[1])
    _check(ops, repo, SECOND, *times, id=20, name="agent/ci", workflow="", conclusion=kept[0])
    assert _judged(ops, task) == judged


@pytest.mark.parametrize("name", ["agent/ci", "agent/checks"])
@pytest.mark.parametrize("known", ["mirror", "own", "both"])
def test_an_unfinished_run_the_hub_knew_before_the_merge_was_there(
    ops: Ops, monkeypatch: pytest.MonkeyPatch, name: str, known: str
) -> None:
    """Beside an older green run of the controller: what the hub wrote before the merge proves that the newer one
    existed. Red before: not stored."""
    task, repo, since = _platform(ops, monkeypatch)
    _facts(ops, repo, since + timedelta(minutes=103))
    if name != "agent/ci":  # beside a green status the start of the run would decide, which the mirror does not keep
        _reported(ops, "status", 5, "success", since + timedelta(minutes=90), account=CONTROLLER)
    before, at = since + timedelta(minutes=100), since + timedelta(minutes=104)
    _reported(ops, "check_run", 7, "success", before, account=CONTROLLER, app=APP_ID, name=name)
    if known != "own":
        _reported(ops, "check_run", 8, "pending", at, account=CONTROLLER, app=APP_ID, name=name)
    if known != "mirror":
        _check(ops, repo, SECOND, at, None, id=8, name=name, workflow="")
    assert _judged(ops, task) == [["checks"]]


def test_a_status_graphql_named_is_the_one_of_the_mirror(ops: Ops, monkeypatch: pytest.MonkeyPatch) -> None:
    """The hub's own row of a status read by GraphQL has an ID derived from its node: time and state tell that it is the
    same one, and one of after the merge hides no earlier one, whichever ID is higher."""
    task, repo, since = _platform(ops, monkeypatch)
    _facts(ops, repo, since + timedelta(minutes=105))
    at = since + timedelta(minutes=100)
    _reported(ops, "status", 7, "success", at, account=CONTROLLER)
    _check(ops, repo, SECOND, at, at, kind="status", id=2**60, name="agent/ci")
    _mirrored(ops, "status", 9, "success", at, name="lint")
    later = since + timedelta(minutes=113)
    _check(ops, repo, SECOND, later, later, kept=at, kind="status", id=3, name="lint", conclusion="failure")
    assert _judged(ops, task) == []


@pytest.mark.parametrize(
    ("state", "ended", "began", "judged"),
    [
        ("failure", 95, 90, []),
        ("failure", 99.5, 90, [["checks"]]),  # both are of one report
        ("cancelled", 99.5, 90, []),  # without a result its begin counts
        ("cancelled", 99.5, None, "not_stored"),  # which nobody kept
        ("pending", 90, 90, []),
        ("pending", 90, None, "not_stored"),  # the mirror names the time of the check suite, which is no start
    ],
)
def test_a_run_a_newer_green_status_outlived_is_no_check(
    ops: Ops, monkeypatch: pytest.MonkeyPatch, *, state: str, ended: float, began: int | None, judged: Any
) -> None:
    """The controller's run `agent/checks` beside its own green status of 100 minutes, as the live decision leaves it
    out. Red before: a failed check."""
    task, repo, since = _platform(ops, monkeypatch)
    _facts(ops, repo, since + timedelta(minutes=105))
    for number, name in ((5, "agent/ci"), (6, "agent/checks")):
        _reported(ops, "status", number, "success", since + timedelta(minutes=100), account=CONTROLLER, name=name)
    known: dict[str, Any] = {"name": "agent/checks"}
    end = since + timedelta(minutes=ended)
    _reported(ops, "check_run", 8, state, end, account=CONTROLLER, app=APP_ID, **known)
    if began is not None:
        last = None if state == "pending" else end
        at = since + timedelta(minutes=began)
        _check(ops, repo, SECOND, at, last, id=8, workflow="", conclusion=state, **known)
    assert _judged(ops, task) == judged


def test_the_figures_say_what_the_live_decision_says_of_the_same_rows(
    ops: Ops, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Invented heads whose rows are complete, judged from the stored rows and by the live functions: the merge of 110
    minutes stands for `MERGED`, the facts of 105 for `PASSED`. Of an unfinished run the mirror keeps no start, so none
    is drawn."""
    task, repo, since = _platform(ops, monkeypatch)
    monkeypatch.setattr(light, "PLATFORM", {REPO.lower(): ("checks",), test_atmerge.REPO: ("checks",)})
    _facts(ops, repo, since + timedelta(minutes=105), facts=HEAVY)
    source, answers = random.Random(110), set[bool]()
    for _ in range(40):
        ops.desk.execute("DELETE FROM hub.gh_status")
        ops.desk.execute("DELETE FROM hub.gh_check_run")
        name = source.choice(test_atmerge.NAMES)
        found = test_atmerge.drawn(source, states=("success", "failure"))
        entries = [one for one in found if one.who in ("own", "other")]
        if name != light.STATUS:
            _reported(ops, "status", 99, "success", since + timedelta(minutes=100), account=CONTROLLER)
        for number, one in enumerate(entries, start=1):
            at = since + timedelta(minutes=110) + (one.at - test_atmerge.MERGED)
            app, slug = (None, one.login) if one.form == "status" else one.app
            _reported(ops, one.form, number, one.state, at, account=slug, app=app, name=name)
        live = test_atmerge.passes(name, entries)
        assert _judged(ops, task) == ([] if live else [["checks"]]), (name, entries)
        answers.add(live)
    assert answers == {True, False}


HEAVY: dict[str, Any] = {"heavy_checks": ["agent/heavy"]}


@pytest.mark.parametrize(
    ("name", "app", "facts", "judged"),
    [
        ("agent/heavy", None, HEAVY, []),
        ("agent/heavy", (OURS, APP_ID), HEAVY, []),
        # only its own report is one the controller left
        ("agent/heavy", ("invented-app", APP_ID + 1), HEAVY, [["checks"]]),
        ("agent/heavy", (OURS, APP_ID + 1), HEAVY, [["checks"]]),  # its slug alone does not prove it
        # the hub's own status is never heavy
        ("agent/migrations", None, None, [["checks"]]),
        ("agent/other", None, HEAVY, [["checks"]]),
        ("agent/heavy", None, {}, [["checks"]]),  # the base names no heavy check, or its definition did not read
        # without the facts nobody knows which checks were heavy, but for the light ones the hub knows
        ("agent/heavy", None, None, "not_stored"),
        ("agent/checks", None, None, [["checks"]]),
        ("other", None, None, [["checks"]]),
    ],
)
def test_what_an_earlier_controller_left_of_a_heavy_check_is_no_check(
    ops: Ops, monkeypatch: pytest.MonkeyPatch, *, name: str, app: tuple[str, int] | None, facts: Any, judged: Any
) -> None:
    """A red status, or check run of an `app` by its slug and ID, beside the green aggregate."""
    task, repo, since = _platform(ops, monkeypatch)
    if facts is not None:
        _facts(ops, repo, since + timedelta(minutes=105), facts=facts)
    _reported(ops, "status", 5, "success", since + timedelta(minutes=100), account=CONTROLLER)
    kind, at = "status" if app is None else "check_run", since + timedelta(minutes=90)
    _check(ops, repo, SECOND, at, at, id=9, kind=kind, name=name, workflow="", conclusion="failure")
    if app is not None:
        _mirrored(ops, kind, 9, "failure", at, name=name, app=app[0], app_id=app[1])
    assert _judged(ops, task) == judged


NODE, PULL_ID = "PR_invented", 77


def _identified(ops: Ops, since: datetime) -> tuple[str, str]:
    """`_led` with the IDs GitHub gave the pull request."""
    task, repo = _led(ops, since)
    ops.desk.execute("UPDATE hub.core_pull SET node_id = %s, github_id = %s WHERE repo_id = %s", NODE, PULL_ID, repo)
    return task, repo


def _released(ops: Ops, repo: str, at: datetime, *, released: bool = True, node: str | None = NODE) -> None:
    ops.desk.execute(
        "INSERT INTO hub.core_pull_merge_release (repo_id, number, org_id, released, set_by, set_at, pull_node_id)"
        " VALUES (%s, %s, %s, %s, %s, %s, %s) ON CONFLICT (repo_id, number) DO UPDATE SET"
        " released = excluded.released, set_at = excluded.set_at, pull_node_id = excluded.pull_node_id",
        *(repo, NUMBER, ops.desk.org, released, ops.scene.admin.id, at, node),
    )


def _task_released(ops: Ops, task: str, at: datetime, *, released: bool = True) -> None:
    ops.desk.execute(
        "INSERT INTO hub.task_merge_release (task_id, org_id, released, set_by, set_at) VALUES (%s, %s, %s, %s, %s)"
        " ON CONFLICT (task_id) DO UPDATE SET released = excluded.released, set_at = excluded.set_at",
        *(task, ops.desk.org, released, ops.scene.admin.id, at),
    )


def _linked(ops: Ops, repo: str, task: str, at: datetime, **changes: Any) -> None:
    """The task's operation on the pull request: its creation by GitHub's ID unless `role` and `pull` say otherwise."""
    ops.desk.execute(
        "INSERT INTO hub.core_pull_task (id, org_id, repo_id, number, task_id, operation_id, role, source, at, pull_id)"
        " VALUES (%s, %s, %s, %s, %s, %s, %s, 'operation', %s, %s)",
        *(str(uuid7()), ops.desk.org, repo, NUMBER, task, str(uuid7()), changes.get("role", "created"), at),
        changes.get("pull", PULL_ID),
    )


def _release(ops: Ops, level: str, of: tuple[str, str], at: datetime, *, released: bool = True) -> None:
    """The release of the pull request or of its task, set or taken back at `at`."""
    task, repo = of
    if level == "pull":
        _released(ops, repo, at, released=released)
    else:
        _task_released(ops, task, at, released=released)


@pytest.mark.parametrize("level", ["pull", "task"])
def test_a_release_of_its_time_permits_a_merge_before_review_2(ops: Ops, level: str) -> None:
    """Taken back after the merge, and given once more, it permitted it all the same."""
    since, _until = _period(ops)
    of = task, repo = _identified(ops, since)
    _linked(ops, repo, task, since)
    assert _merged(ops, task) == (["review_2"], [])
    for minutes, released in ((5, True), (120, False), (130, True)):
        _release(ops, level, of, since + timedelta(minutes=minutes), released=released)
        assert _merged(ops, task) == ([], ["review_2"])


@pytest.mark.parametrize("level", ["pull", "task"])
@pytest.mark.parametrize(
    ("minutes", "released", "base"),
    [(100, False, "develop"), (120, True, "develop"), (5, True, "staging")],
)
def test_a_release_that_did_not_hold_at_the_merge_permits_nothing(
    ops: Ops, level: str, minutes: int, released: bool, base: str
) -> None:
    """Taken back before the merge, given only after it, or of a pull request into a release branch. A release given
    and taken back after the merge names in its history that none stood before."""
    since, _until = _period(ops)
    of = task, repo = _identified(ops, since)
    _linked(ops, repo, task, since)
    ops.desk.execute("UPDATE hub.core_pull SET base = %s WHERE repo_id = %s", base, repo)
    _release(ops, level, of, since + timedelta(minutes=minutes), released=released)
    assert _merged(ops, task) == (["review_2"], [])
    _release(ops, level, of, since + timedelta(minutes=130), released=not released)
    assert _merged(ops, task) == (["review_2"], [])


@pytest.mark.parametrize(
    ("node", "link", "judged"),
    [
        ("PR_another", None, [["review_2"]]),  # the release of an older pull request of the number
        (None, None, "not_stored"),  # one from before the hub kept whose it is
        (NODE, None, []),
        ("none", {}, []),
        ("none", {"role": "adopted"}, []),
        ("none", {"pull": PULL_ID + 1}, [["review_2"]]),
        ("none", {"pull": None}, "not_stored"),
        ("none", {"pull": None, "role": "pushed"}, [["review_2"]]),  # a push never names the ID and releases nothing
        ("none", {"at": 120}, [["review_2"]]),  # the hub knew of the task only after the merge
    ],
)
def test_a_release_holds_only_for_the_pull_request_it_was_given_to(
    ops: Ops, node: str | None, link: dict[str, Any] | None, judged: Any
) -> None:
    """`node`: GitHub's ID in the release of the pull request, or `none` for no such release and one of its task."""
    since, _until = _period(ops)
    task, repo = _identified(ops, since)
    if link is None:
        _released(ops, repo, since, node=node)
    else:
        _task_released(ops, task, since)
        changes = {name: value for name, value in link.items() if name != "at"}
        _linked(ops, repo, task, since + timedelta(minutes=link.get("at", 0)), **changes)
    assert _judged(ops, task) == judged


ROWS: dict[str, Any] = {"facts": {"rows_only": True}}
BOTH = ["review_1", "review_2"]


@pytest.mark.parametrize(
    ("kept", "judged"),
    [
        (ROWS, []),
        ({}, [BOTH]),  # it changed another file as well
        ({"facts": {"rows_only": True, "heavy_rows_v2": "pending"}}, "not_stored"),
        # without facts of exactly the merged head and base nothing says which files it changed
        (None, "not_stored"),
        (ROWS | {"head": FIRST}, "not_stored"),
        (ROWS | {"base": "other"}, "not_stored"),
        (ROWS | {"failure": "invented"}, "not_stored"),
    ],
)
def test_result_rows_alone_are_merged_without_a_review(
    ops: Ops, monkeypatch: pytest.MonkeyPatch, kept: dict[str, Any] | None, judged: Any
) -> None:
    since, _until = _period(ops)
    task, repo = _led(ops, since)
    monkeypatch.setattr(result_rows, "RULED", {REPO.lower(): "rows.csv"})
    ops.desk.execute("UPDATE hub.core_review SET head_sha = %s WHERE repo_id = %s", FIRST, repo)
    if kept is not None:
        _facts(ops, repo, since + timedelta(minutes=105), **kept)
    assert _judged(ops, task) == judged
    assert _merged(ops, task)[1] == (BOTH if judged == [] else [])


@pytest.mark.parametrize(
    ("before", "after", "judged"), [(ROWS, {}, []), ({}, ROWS, [BOTH]), (None, ROWS, "not_stored")]
)
def test_facts_built_after_the_merge_change_nothing_of_it(
    ops: Ops, monkeypatch: pytest.MonkeyPatch, before: dict[str, Any] | None, after: dict[str, Any], judged: Any
) -> None:
    since, _until = _period(ops)
    task, repo = _led(ops, since)
    monkeypatch.setattr(result_rows, "RULED", {REPO.lower(): "rows.csv"})
    ops.desk.execute("UPDATE hub.core_review SET head_sha = %s WHERE repo_id = %s", FIRST, repo)
    if before is not None:
        _facts(ops, repo, since + timedelta(minutes=105), **before)
    _facts(ops, repo, None, **after)
    assert _judged(ops, task) == judged


def test_facts_taken_before_the_merge_and_kept_after_it_give_way_to_those_before(
    ops: Ops, owner: psycopg.Connection[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A build of 105 minutes that was kept only at 112: at the merge of 110 the hub held the facts of 104."""
    since, _until = _period(ops)
    task, repo = _led(ops, since)
    monkeypatch.setattr(result_rows, "RULED", {REPO.lower(): "rows.csv"})
    ops.desk.execute("UPDATE hub.core_review SET head_sha = %s WHERE repo_id = %s", FIRST, repo)
    _facts(ops, repo, since + timedelta(minutes=105))
    assert _judged(ops, task) == [BOTH]
    before = {"checks": "success", "light_missing": False, "heavy_rows_v2": "success", "rows_only": True}
    owner.execute(
        "INSERT INTO hub.row_history (table_name, op, row_key, old_values, sel_kind, sel_id, changed_at) VALUES"
        " ('core_pull_facts', 'update', jsonb_build_object('repo_id', %s::text, 'number', %s::integer),"
        " jsonb_build_object('built_at', %s::timestamptz, 'facts', %s::jsonb), 'org', %s, %s)",
        (repo, NUMBER, since + timedelta(minutes=104), Jsonb(before), ops.desk.org, since + timedelta(minutes=112)),
    )
    assert _judged(ops, task) == []


@pytest.mark.parametrize(
    ("conclusion", "reviewed", "judged"),
    [
        ("failure", False, [["checks"]]),
        ("success", False, "not_stored"),  # it may have turned green after the facts were built
        ("success", True, []),  # with its reviews the merge needs no proof that it was result rows alone
    ],
)
def test_a_red_check_of_the_result_rows_is_known(
    ops: Ops, monkeypatch: pytest.MonkeyPatch, *, conclusion: str, reviewed: bool, judged: Any
) -> None:
    """The facts name result rows alone and no green check of them."""
    since, _until = _period(ops)
    task, repo = _led(ops, since)
    monkeypatch.setattr(result_rows, "RULED", {REPO.lower(): "rows.csv"})
    if reviewed:
        _review(ops, repo, 2, "no_defect", comment=88, at=since + timedelta(minutes=100), head=SECOND)
    else:
        ops.desk.execute("UPDATE hub.core_review SET head_sha = %s WHERE repo_id = %s", FIRST, repo)
    _facts(ops, repo, since + timedelta(minutes=105), facts={"rows_only": True, "heavy_rows_v2": "failure"})
    began, ended = since + timedelta(minutes=106), since + timedelta(minutes=107)
    _check(ops, repo, SECOND, began, ended, id=5, name="heavy test rows", conclusion=conclusion)
    assert _judged(ops, task) == judged


@pytest.mark.parametrize(
    ("verified", "facts", "kind", "judged"),
    [
        (True, {}, "status", []),  # the verdict of the run was green, the red status a stale picture of an older one
        # nothing came after the verdict that could have changed it
        (True, {"heavy_rows_v2": "failure"}, "status", [["checks"]]),
        (True, {"heavy_rows_v2": "open"}, "status", [["checks"]]),  # an open run holds the merge as well
        (True, {"heavy_rows_v2": "pending"}, "status", "not_stored"),  # no verdict, or one that did not read
        (True, None, "status", "not_stored"),
        (True, {}, "check_run", [["checks"]]),  # only the status shows the verdict
        (False, {}, "status", [["checks"]]),  # without the setting the status decides
    ],
)
def test_the_status_of_the_heavy_rows_decides_only_without_the_verdict_of_a_run(
    ops: Ops, *, verified: bool, facts: dict[str, Any] | None, kind: str, judged: Any
) -> None:
    """The setting of the merge counts, which a save after it turned around."""
    since, _until = _period(ops)
    task, repo = _led(ops, since)
    ops.desk.execute(
        "INSERT INTO hub.core_merge_rule (org_id, repo, base, merge_after, pulls, verified_rows, set_at)"
        " VALUES (%s, %s, 'develop', 'review1', 'all', %s, %s)",
        *(ops.desk.org, REPO.lower(), verified, since),
    )
    ops.desk.execute("UPDATE hub.core_merge_rule SET verified_rows = NOT verified_rows, set_at = %s", _now(ops))
    if facts is not None:
        _facts(ops, repo, since + timedelta(minutes=105), facts=facts)
    began, ended = since + timedelta(minutes=90), since + timedelta(minutes=91)
    _check(ops, repo, SECOND, began, ended, id=5, kind=kind, name="heavy test rows", conclusion="failure")
    assert _judged(ops, task) == judged


def _verified(ops: Ops, since: datetime) -> tuple[str, str]:
    """`_led` in a repository whose setting asks for the verdict of a run on the rows of the heavy runs."""
    task, repo = _led(ops, since)
    ops.desk.execute(
        "INSERT INTO hub.core_merge_rule (org_id, repo, base, merge_after, pulls, verified_rows, set_at)"
        " VALUES (%s, %s, 'develop', 'review1', 'all', true, %s)",
        *(ops.desk.org, REPO.lower(), since),
    )
    return task, repo


@pytest.mark.parametrize(("linked", "judged"), [([NUMBER + 1], []), ([NUMBER + 1, NUMBER], "not_stored")])
def test_a_run_of_another_pull_request_changes_no_verdict_on_the_heavy_rows(
    ops: Ops, linked: list[int], judged: Any
) -> None:
    """A run of 107 minutes at the same commit, after the facts of 105 that say that the rows passed."""
    since, _until = _period(ops)
    task, repo = _verified(ops, since)
    _facts(ops, repo, since + timedelta(minutes=105))
    _dispatched(ops, SECOND, since + timedelta(minutes=107), id=9002, file=heavyrows.WORKFLOW, linked=linked)
    assert _judged(ops, task) == judged


@pytest.mark.parametrize(
    ("posted", "ran", "judged"),
    [
        (100, (90, 104), None),  # the facts of 105 are of the newest run
        (107, None, "not_stored"),  # a newer run judged the rows, and only its verdict says how
        (None, (90, 107), "not_stored"),
        (None, (106, 112), "not_stored"),  # it was running at the merge
        (112, (111, 112), None),  # both came after the merge
    ],
)
@pytest.mark.parametrize("known", ["own", "mirror"])
@pytest.mark.parametrize(("word", "stood"), [("success", []), ("failure", [["checks"]])])
def test_a_verdict_on_the_heavy_rows_counts_only_for_the_newest_run(
    ops: Ops, *, known: str, posted: int | None, ran: tuple[int, int] | None, judged: Any, word: str, stood: Any
) -> None:
    """`posted`: when the red status of the rows came, by the hub's own row or by the mirror alone; `ran`: when the run
    of the workflow that judges them was created and ended; `judged`: None where the verdict `word` of the facts counts,
    which alone gives `stood`. Red before: each of the green ones passed, and no red one was known."""
    since, _until = _period(ops)
    task, repo = _verified(ops, since)
    _facts(ops, repo, since + timedelta(minutes=105), facts={"heavy_rows_v2": word})
    if posted is not None:
        at, name = since + timedelta(minutes=posted), "heavy test rows"
        if known == "own":
            _check(ops, repo, SECOND, at, at, id=5, kind="status", name=name, conclusion="failure")
        else:
            _mirrored(ops, "status", 5, "failure", at, name=name)
    if ran is not None:
        created, ended = (since + timedelta(minutes=minutes) for minutes in ran)
        _dispatched(ops, SECOND, created, seen=ended, id=9002, file=heavyrows.WORKFLOW)
    assert _judged(ops, task) == (stood if judged is None else judged)


@pytest.mark.parametrize("name", ["agent/checks", "heavy test rows", "agent/migrations"])
def test_a_run_before_the_merge_that_a_later_one_replaced_is_an_event_all_the_same(
    ops: Ops, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    """The newest event before is of 95 minutes, the merge of 110: a check another decision judges ended at 102 and ran
    again at 113, and the hub's own row keeps only that later one. Red before: one wait of 15 minutes."""
    since, _until = _period(ops)
    task, repo = _verified(ops, since)
    if name == "agent/checks":
        monkeypatch.setattr(light, "PLATFORM", {REPO.lower(): ("checks",)})

    def at(minutes: int) -> datetime:
        return since + timedelta(minutes=minutes)

    def waits() -> Any:
        period = figurestore.Period(UUID(ops.desk.wg), *_period(ops))
        return figurestore.compute(ops.hub.pool, period, [UUID(task)])["all"]["figures"]["waits"]["count"]

    assert waits() == 1
    kind = "status" if name == "heavy test rows" else "check_run"
    source: dict[str, Any] = {} if kind == "status" else {"app": OURS}
    _check(ops, repo, SECOND, at(113), at(115), kept=at(100), kind=kind, id=8, name=name, workflow="")
    _mirrored(ops, kind, 8, "success", at(115), name=name, **source)
    assert waits() == 1
    _mirrored(ops, kind, 7, "failure", at(102), name=name, **source)
    found = [check for check in _pull_of(ops, task).checks if check.completed == at(102)]
    assert [(check.name, check.counts) for check in found] == [(name, False)]
    assert waits() == 0


@pytest.mark.parametrize("state", ["success", "failure"])
def test_the_mirror_alone_knows_a_check_of_the_migrations_in_every_repository(ops: Ops, state: str) -> None:
    """The platform runs no light check of the repository, and the hub has no own row of `agent/migrations`. Red
    before: a red one was not read."""
    since, _until = _period(ops)
    task, _repo = _led(ops, since)
    _rule(ops, since)
    at = since + timedelta(minutes=100)
    _reported(ops, "status", 7, state, at, account=CONTROLLER, name="agent/migrations")
    assert _judged(ops, task) == ([] if state == "success" else [["checks"]])


@pytest.mark.parametrize(
    ("linked", "judged"), [([], []), ([NUMBER], []), ([NUMBER + 1, NUMBER], []), ([NUMBER + 1], [["checks"]])]
)
def test_a_light_run_of_another_pull_request_is_none_of_this_one(
    ops: Ops, monkeypatch: pytest.MonkeyPatch, linked: list[int], judged: Any
) -> None:
    """A green run at the merged commit that GitHub links to these pull requests. Red before: each passed."""
    since, _until = _period(ops)
    task, _repo = _led(ops, since)
    _rule(ops, since)
    monkeypatch.setattr(light, "LIGHT", {REPO.lower(): ("ci.yml",)})
    monkeypatch.setattr(light, "RUNS", {REPO.lower(): ("light",)})
    ops.desk.execute("DELETE FROM hub.gh_workflow_run")
    _dispatched(ops, SECOND, since + timedelta(minutes=81), linked=linked)
    assert _judged(ops, task) == judged


@pytest.mark.parametrize(
    ("updated", "read", "judged"),
    [
        (None, 100, [["checks"]]),  # the hub knew it open again before the merge
        (96, 100, "not_stored"),  # a later time without the hub's mark may be the one of its check suite
        (96, 115, "not_stored"),  # read only after it: nobody knows when it was opened
        (90, 92, []),  # the hub's own row is the older state
    ],
)
def test_a_foreign_run_opened_again_before_the_merge_was_unfinished_at_it(
    ops: Ops, monkeypatch: pytest.MonkeyPatch, updated: int | None, read: int, judged: Any
) -> None:
    """A run `agent/ci` of another App beside the proven green aggregate: the mirror keeps its green end of 95 minutes,
    the hub's own row names it unfinished, `updated` at that minute, or None with the time the hub gives a run opened
    again (`TICK` after that end). Red before: each passed."""
    task, repo, since = _platform(ops, monkeypatch)
    _facts(ops, repo, since + timedelta(minutes=105))
    _reported(ops, "status", 5, "success", since + timedelta(minutes=100), account=CONTROLLER)
    end, began = since + timedelta(minutes=95), since + timedelta(minutes=90)
    _reported(ops, "check_run", 20, "success", end, account="invented-app", app=APP_ID + 1)
    known = end + TICK if updated is None else since + timedelta(minutes=updated)
    times = {"updated": known, "read": since + timedelta(minutes=read)}
    _check(ops, repo, SECOND, began, None, id=20, name="agent/ci", workflow="", **times)
    assert _judged(ops, task) == judged


@pytest.mark.parametrize(
    ("head", "facts", "judged"),
    [
        ("feature", {"fork": False}, []),
        # a release branch of the repository itself owes no verdict, so the red status decides
        ("develop", {"fork": False}, [["checks"]]),
        ("staging", {"fork": False}, [["checks"]]),
        ("main", {"fork": False}, [["checks"]]),
        ("Main", {"fork": False}, [["checks"]]),
        # a fork owes it whatever its branch is called
        ("main", {"fork": True}, []),
        ("develop", {"fork": True}, []),
        ("main", None, "not_stored"),  # nobody knows whether it is one of a fork
    ],
)
def test_the_branches_that_owe_the_verdict_of_a_run_are_those_of_the_live_rule(
    ops: Ops, head: str, facts: dict[str, Any] | None, judged: Any
) -> None:
    """The setting asks for the verdict, which was green; the commit status is a red one of before."""
    since, _until = _period(ops)
    task, repo = _led(ops, since)
    ops.desk.execute(
        "INSERT INTO hub.core_merge_rule (org_id, repo, base, merge_after, pulls, verified_rows, set_at)"
        " VALUES (%s, %s, 'develop', 'review1', 'all', true, %s)",
        *(ops.desk.org, REPO.lower(), since),
    )
    ops.desk.execute("UPDATE hub.core_pull SET head = %s WHERE repo_id = %s", head, repo)
    if facts is not None:
        _facts(ops, repo, since + timedelta(minutes=105), facts=facts)
    at = since + timedelta(minutes=90)
    _check(ops, repo, SECOND, at, at, id=5, kind="status", name="heavy test rows", conclusion="failure")
    assert _judged(ops, task) == judged


def _looked(ops: Ops, repo: str, at: datetime, result: str = "approved") -> str:
    """A visual review at the merged head against the head `FIRST`."""
    record = str(uuid7())
    ops.desk.execute(
        "INSERT INTO hub.pull_record (id, org_id, wg_id, repo_id, number, kind, head_sha, session_id, task_id, at,"
        " visual_base_sha, visual_result, visual_defects, visual_files, visual_digest) VALUES (%s, %s, %s, %s, %s,"
        " 'visual_review', %s, %s, %s, %s, %s, %s, %s, 2, %s)",
        *(record, ops.desk.org, ops.desk.wg, repo, NUMBER, SECOND, str(uuid7()), str(uuid7()), at, FIRST, result),
        *(0 if result == "approved" else 1, "e" * 64),
    )
    return record


@pytest.mark.parametrize(
    ("looked", "facts", "judged"),
    [
        ([(100, "approved")], True, []),
        ([(100, "approved"), (120, "rejected")], True, []),  # a rejection after the merge takes nothing back
        ([(100, "approved"), (108, "rejected")], True, [["review_2"]]),
        ([(100, "approved")], False, [["review_2"]]),  # the hub did not carry it
        ([(100, "approved")], None, "not_stored"),  # it is not kept whether the hub did
        ([(100, "approved"), (108, "rejected")], None, [["review_2"]]),
        ([(120, "approved")], None, [["review_2"]]),
    ],
)
def test_the_visual_carry_counts_as_it_stood_at_the_merge(
    ops: Ops, looked: list[tuple[int, str]], facts: bool | None, judged: Any
) -> None:
    """The head before the merged one had a clean Review 2, and the merged one changed only baselines. `facts`: whether
    those of the merge name the first visual review as what carried it; the facts of now name none."""
    since, _until = _period(ops)
    task, repo = _led(ops, since)
    at = since + timedelta(minutes=50)
    _review(ops, repo, 2, "no_defect", comment=None, at=at, head=FIRST, record=(task, str(uuid7())))
    records = [_looked(ops, repo, since + timedelta(minutes=minutes), result) for minutes, result in looked]
    if facts is not None:
        carried = [{"base": FIRST, "record": records[0]}] if facts else []
        _facts(ops, repo, since + timedelta(minutes=105), facts={"visual_carried": carried})
        _facts(ops, repo, None)
    assert _judged(ops, task) == judged
    assert _pull_of(ops, task).visual == (((2, since + timedelta(minutes=100)),) if judged == [] else ())


def test_the_runs_of_a_repository_whose_owner_has_capitals_are_found(ops: Ops) -> None:
    """The hub stores the names of repositories and owners in lower case only; GitHub's delivery of a run names them as
    their owner writes them, and the mirror keeps the run where the figures look for it."""
    since, _until = _period(ops)
    task, _repo = _led(ops, since)
    ops.desk.execute("DELETE FROM hub.gh_workflow_run")  # the run written directly: the delivered one alone counts
    assert _pull_of(ops, task).starts == ()
    began = since + timedelta(minutes=81)
    payload = {
        "action": "requested",
        "workflow_run": {
            "id": 9002,
            "run_attempt": 1,
            "path": ".github/workflows/ci.yml",
            "event": "workflow_dispatch",
            "head_sha": SECOND,
            "head_repository": {"id": GITHUB},
            "check_suite_id": 2,
            "status": "queued",
            "conclusion": None,
            "created_at": format_time(began),
            "updated_at": format_time(began),
            "pull_requests": [],
        },
        "repository": {
            "id": GITHUB,
            "name": "Invented-Core",
            "full_name": "Invented-Org/Invented-Core",
            "owner": {"login": "Invented-Org", "id": 70, "type": "Organization"},
            "updated_at": format_time(since),
        },
        "organization": {"login": "Invented-Org", "id": 70},
        "sender": {"login": "dev-one", "id": 5, "type": "User"},
    }
    with transaction(ops.hub.pool) as connection:
        mirrored.stored(connection, mirrored.Sent("workflow_run", payload), began)
        while projector.project_one(connection, began, checks_on=True) is not None:
            pass
    assert _pull_of(ops, task).starts == (figures.Start(began, SECOND, ".github/workflows/ci.yml"),)


def test_a_carried_review_counts_from_when_it_was_carried(ops: Ops) -> None:
    """In the driver state the time of the judgement decides, as `Carry.json` writes it."""
    since, _until = _period(ops)
    task, _repo = _led(ops, since)
    for minutes, missing in ((100, []), (111, ["review_2"])):
        judged = Carry(2, CARRIED, FIRST, 77, since + timedelta(minutes=minutes), "tree", "e" * 40).json()
        changed = Carry(1, "changed", FIRST, 77, since, "patch_id").json()
        state = {"head": SECOND, "number": NUMBER, "repo": REPO, "carry": [judged, changed]}
        ops.desk.execute("UPDATE hub.task_mode SET driver_state = %s WHERE task_id = %s", Jsonb(state), task)
        assert _pull_of(ops, task).carried == ((2, since + timedelta(minutes=minutes)),)
        assert _merged(ops, task) == (missing, [])


def test_a_carried_review_without_a_readable_time_is_left_out(ops: Ops) -> None:
    """The question is answered all the same, and the readable entry beside it counts."""
    since, _until = _period(ops)
    task, _repo = _led(ops, since)
    at = since + timedelta(minutes=100)
    first, second = (Carry(run, CARRIED, FIRST, 77, at, "tree", "e" * 40).json() for run in (1, 2))
    untimed = {key: value for key, value in first.items() if key != "at"}
    for unread in (untimed, first | {"at": None}, first | {"at": "yesterday"}):
        state = {"head": SECOND, "number": NUMBER, "repo": REPO, "carry": [unread, second]}
        ops.desk.execute("UPDATE hub.task_mode SET driver_state = %s WHERE task_id = %s", Jsonb(state), task)
        assert _pull_of(ops, task).carried == ((2, at),)
        assert _merged(ops, task) == ([], [])


def test_the_figures_of_a_history_with_and_without_the_mode(ops: Ops) -> None:
    since, until = _period(ops)
    led, repo = _led(ops, since)
    alone = _alone(ops, repo, since)
    _hub_waited(ops, since)
    status, asked = _ask(ops, [led, alone])
    assert (status, asked["state"], asked["computed_at"], asked["figures"]) == (200, "computing", None, None)
    assert _ask(ops, [alone, led, led])[1] == asked  # the same question waits once
    assert ops.desk.rows("SELECT count(*) FROM hub.coordinator_figures") == [(1,)]
    assert figurestore.run_pass(_context(ops)) == 1
    body = {"tasks": [led, alone], "since": format_time(since), "until": format_time(until)}
    answer = ops.scene.reader.browser.post(_path(ops), json=body).json()  # its form is the contract's
    assert (answer["state"], answer["asked_at"]) == ("computed", asked["asked_at"])
    assert answer["computed_at"] is not None
    found = answer["figures"]
    mode, no_mode = found["mode"]["figures"], found["no_mode"]["figures"]
    assert {name: (figure["count"], figure["max"], figure["not_measured"]) for name, figure in mode.items()} == {
        "review_start": (1, 120, None),
        "merge": (1, 6000, None),
        "fix_merge": (1, 3000, None),
        "waits": (1, 900, None),  # after the step without a job or a reason
        "doubled": (1, None, None),
        "repeated": (0, None, None),
        "skipped": (1, None, None),
        "permitted": (0, None, None),
        "lost": (0, None, None),
        "jobs_at_once": (5, 1, None),
        "jobs_told_again": (0, None, None),
        "sessions_replaced": (0, None, None),
        "prompts": (2, 2, None),
        "github_waits": (2, 30, None),
    }
    assert (no_mode["review_start"]["not_measured"], no_mode["merge"]["not_measured"]) == ("not_stored", "no_merge")
    assert (no_mode["waits"]["count"], no_mode["lost"]["not_measured"]) == (2, "no_mode")
    assert [(item["kind"], item["pull"], item["what"]) for item in found["items"]] == [
        ("skipped", f"{REPO}#{NUMBER}", "merge"),
        ("doubled", f"{REPO}#{NUMBER}", "job_review_1"),
        ("wait", f"{REPO}#42", None),
        ("wait", f"{REPO}#42", None),
        ("wait", f"{REPO}#{NUMBER}", None),
    ]
    assert found["items"][0]["missing"] == ["review_2"]
    assert _hub_waits(answer) == (None, None, "withheld")  # the whole hub's waits are a platform admin's to see
    assert found["hub"]["sweep_passes"]["not_measured"] == "not_stored"
    # the row stays with who asked, and its history keeps every state before
    assert ops.desk.rows("SELECT asked_by::text, state, attempts FROM hub.coordinator_figures") == [
        (ops.scene.reader.id, "computed", 1)
    ]


def test_a_carried_review_an_equal_head_and_an_order_are_read(ops: Ops) -> None:
    since, until = _period(ops)
    task, repo = _led(ops, since)
    ops.desk.execute(
        "INSERT INTO hub.ci_start (id, org_id, wg_id, repo, number, head_sha, checks, actor_id, state, created_at)"
        " VALUES (%s, %s, %s, %s, %s, %s, ARRAY['two', 'one'], %s, 'open', %s)",
        str(uuid7()),
        ops.desk.org,
        ops.desk.wg,
        REPO,
        NUMBER,
        SECOND,
        ops.scene.writer.id,
        since + timedelta(minutes=82),
    )
    [(record,)] = ops.desk.rows("SELECT id FROM hub.pull_record WHERE head_sha = %s", FIRST)
    ops.desk.execute(
        "INSERT INTO hub.pull_record_comparison (org_id, repo_id, number, head_sha, run, reviewed_head, record_id,"
        " proof, old_base, new_base, at) VALUES (%s, %s, %s, %s, 1, %s, %s, 'patch', %s, %s, %s)",
        ops.desk.org,
        repo,
        NUMBER,
        SECOND,
        FIRST,
        record,
        "c" * 40,
        "d" * 40,
        since + timedelta(minutes=60),
    )
    period = figurestore.Period(UUID(ops.desk.wg), since, until)
    [pull] = figurestore.read_task(ops.hub.pool, period, UUID(task)).pulls
    assert pull.same == {SECOND}
    assert [(start.what, start.ordered) for start in pull.starts] == [
        (".github/workflows/ci.yml", False),
        ("one,two", True),
    ]
    assert (pull.carried, pull.later, pull.measured, pull.light, pull.cut) == ((), False, False, (), False)


def _older(ops: Ops, task: str, number: int, created: datetime) -> None:
    """A pull request of the task in another repository from before the period: its head `SECOND` was replaced."""
    repo, head = _second_repo(ops), "c" * 40
    ops.desk.execute(
        "INSERT INTO hub.core_pull_task (id, org_id, repo_id, number, task_id, source, at) VALUES (%s, %s, %s, %s, %s,"
        " 'title', %s)",
        str(uuid7()),
        ops.desk.org,
        repo,
        number,
        task,
        created,
    )
    _pull(ops, task, repo=repo, number=number, created_at=created, head_sha=head)
    _change(ops, repo, number, created + timedelta(minutes=5), "head", SECOND, head)


@pytest.mark.parametrize(("number", "heads"), [(NUMBER, frozenset({SECOND, "c" * 40})), (NUMBER + 1, frozenset())])
def test_every_head_of_an_older_pull_request_with_a_number_of_the_period_is_read(
    ops: Ops, number: int, heads: frozenset[str]
) -> None:
    """The head it shares with the one of the period may be an earlier one; of another number none is needed."""
    since, until = _period(ops)
    task, _repo = _led(ops, since)
    _older(ops, task, number, since - timedelta(hours=1))
    found = figurestore.read_task(ops.hub.pool, figurestore.Period(UUID(ops.desk.wg), since, until), UUID(task))
    assert [(older.number, older.heads) for older in found.outside] == [(number, heads)]


def test_only_a_reader_of_the_workgroup_sees_figures_and_only_of_its_tasks(ops: Ops) -> None:
    task, _session = ops.session()
    for member in (ops.scene.reader, ops.scene.writer, ops.scene.admin):
        assert _ask(ops, [task], actor=member)[0] == 200
    assert _ask(ops, [task], actor=ops.scene.stranger) == (404, {"error": "not_found"})
    assert _ask(ops, [task], wg=str(uuid7())) == (404, {"error": "not_found"})
    assert _ask(ops, [task, str(uuid7())]) == (404, {"error": "not_found"})
    assert ops.desk.rows("SELECT count(*) FROM hub.coordinator_figures") == [(1,)]


@pytest.mark.parametrize(
    "changes",
    [
        {"tasks": []},
        {"tasks": ["x"]},
        {"since": "2026-02-30T00:00:00.000Z"},
        {"since": "2026-12-01"},
        {"since": "2020-01-01T00:00:00.000Z"},  # longer than one question may be
        {"since": "2099-01-01T00:00:00.000Z"},
        {"more": 1},
    ],
)
def test_a_question_out_of_form_is_refused(ops: Ops, changes: dict[str, Any]) -> None:
    task, _session = ops.session()
    asked: dict[str, Any] = {"tasks": [task], **changes}
    status, answer = _ask(ops, **asked)
    assert (status, answer["error"]) == (400, "request_invalid")
    assert ops.desk.rows("SELECT count(*) FROM hub.coordinator_figures") == [(0,)]


def test_an_answer_is_kept_for_a_while_and_then_asked_anew(ops: Ops) -> None:
    task, _session = ops.session()
    _ask(ops, [task])
    assert figurestore.run_pass(_context(ops)) == 1
    assert _ask(ops, [task])[1]["state"] == "computed"
    assert figurestore.run_pass(_context(ops)) == 0  # nothing waits
    ops.desk.execute("UPDATE hub.coordinator_figures SET computed_at = computed_at - interval '1 hour'")
    assert _ask(ops, [task])[1]["state"] == "computing"
    assert ops.desk.rows("SELECT state, count(*) FROM hub.coordinator_figures GROUP BY state ORDER BY state") == [
        ("asked", 1),
        ("computed", 1),
    ]


def test_a_period_that_has_not_ended_counts_up_to_now(ops: Ops) -> None:
    task, _session = ops.session()
    since, until = _now(ops) + timedelta(hours=1), _now(ops) + timedelta(hours=2)
    assert _ask(ops, [task], since=format_time(since), until=format_time(until))[0] == 200
    assert figurestore.run_pass(_context(ops)) == 1
    answer = _ask(ops, [task], since=format_time(since), until=format_time(until))[1]
    assert (answer["state"], answer["figures"]["all"]["pulls"]) == ("computed", 0)


def test_a_question_that_fails_is_tried_again_and_then_ends(ops: Ops, monkeypatch: pytest.MonkeyPatch) -> None:
    task, _session = ops.session()
    _ask(ops, [task])

    def broken(*_: Any) -> Any:
        raise RuntimeError("invented")

    monkeypatch.setattr(figurestore, "compute", broken)
    for _ in range(figurestore.TRIES):
        assert figurestore.run_pass(_context(ops)) == 0
        assert _ask(ops, [task])[1]["state"] == "computing"
    assert figurestore.run_pass(_context(ops)) == 1
    answer = _ask(ops, [task])[1]
    assert (answer["state"], answer["figures"]) == ("failed", None)


def test_a_workgroup_has_only_so_many_questions_waiting(ops: Ops, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(figurestore, "WAITING", 1)
    task, other = ops.session()[0], ops.session()[0]
    assert _ask(ops, [task])[0] == 200
    assert _ask(ops, [other]) == (429, {"error": "rate_limited"})
    assert _ask(ops, [task])[0] == 200  # it waits already


def test_two_questions_at_once_do_not_both_take_the_last_place(ops: Ops, monkeypatch: pytest.MonkeyPatch) -> None:
    """The first has counted and stored but not committed yet: the second is told at once to come again, and then sees
    that no place is left. Another workgroup's lock is another one."""
    monkeypatch.setattr(figurestore, "WAITING", 1)
    task, other = ops.session()[0], ops.session()[0]
    since, until = _period(ops)
    asked = {"tasks": [UUID(task)], "since": since, "until": until}
    with transaction(ops.hub.pool) as connection:
        answer, waits = figurestore.ask(connection, UUID(ops.scene.reader.id), UUID(ops.desk.wg), asked, _now(ops))
        assert (answer["state"], waits) == ("computing", True)
        assert _ask(ops, [other]) == (429, {"error": "rate_limited"})
        with transaction(ops.hub.pool) as beside:
            free = beside.execute(figurestore._ADMIT, (figurestore.ADMISSION_LOCK, str(uuid7()))).fetchone()
        assert free == (True,)
    assert _ask(ops, [other]) == (429, {"error": "rate_limited"})
    assert ops.desk.rows("SELECT tasks::text[] FROM hub.coordinator_figures WHERE state = 'asked'") == [([task],)]


def test_a_pass_answers_only_so_many_questions(ops: Ops, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(figurestore, "PER_PASS", 1)
    for _ in range(2):
        _ask(ops, [ops.session()[0]])
    assert figurestore.run_pass(_context(ops)) == 1
    assert figurestore.run_pass(_context(ops)) == 1
    assert figurestore.run_pass(_context(ops)) == 0


def test_a_read_that_reached_its_bound_is_named_and_counts_nothing(ops: Ops, monkeypatch: pytest.MonkeyPatch) -> None:
    since, until = _period(ops)
    task, _repo = _led(ops, since)
    monkeypatch.setattr(figurestore, "ROWS", 1)
    found = figurestore.compute(ops.hub.pool, figurestore.Period(UUID(ops.desk.wg), since, until), [UUID(task)])
    assert found["tasks"][0]["cut"] == ["pulls", "steps"]
    assert found["all"]["figures"]["merge"] == {
        "count": None,
        "median": None,
        "p90": None,
        "max": None,
        "not_measured": "cut",
        "left_out": 1,
    }


def test_the_audit_is_read_through_its_partial_index(ops: Ops) -> None:
    """A generic plan too reads the rows of a task and a period through `audit_task_driver`, never the task's every
    audit row."""
    task, _session = ops.session()
    since, until = _period(ops)
    for name, sql in (("steps", figurestore._STEPS), ("waits", figurestore._WAITS)):
        with transaction(ops.hub.pool) as connection:
            connection.execute("SET LOCAL enable_seqscan = off")
            connection.execute("SET LOCAL plan_cache_mode = force_generic_plan")
            rows = connection.execute(f"EXPLAIN {sql}", (UUID(task), since, until, 10), prepare=False).fetchall()
        plan = "\n".join(row[0] for row in rows)
        assert "audit_task_driver" in plan, (name, plan)
