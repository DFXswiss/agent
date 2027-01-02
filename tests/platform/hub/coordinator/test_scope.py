"""U-HUB-coordinator scope: the hub's scope of Review 1 of a later round - the interdiff since the last reviewed head,
the touched files and the earlier findings (ADR-1476; `agent_hub.coordinator.scope`) - and the job `review_1` that names
it through the sweep, against a real PostgreSQL, GitHub as the double of `tests.platform.hub.pulls.test_github_app`."""

from __future__ import annotations

import asyncio
import json
from datetime import datetime, timedelta
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import httpx
import pytest

from agent_hub.coordinator import carry, machine, scope, store
from agent_hub.crypto.ids import uuid7
from agent_hub.features import COORDINATOR_REVIEW1_SCOPE, COORDINATOR_REVIEW_CARRY, RECORDS_DECIDE, Switches
from agent_hub.pulls.github_app import GitHubApp, GitHubAppError
from agent_hub.records import store as records_store
from tests.platform.hub.coordinator.test_carry import (
    BASE,
    CUT,
    JUDGED,
    MB,
    MOVED,
    OLD,
    PREFIX,
    _observed,
    _record,
    _reviewed,
    app,
    changed_file,
    changed_though_a_commit_fails,
    comments_decide,
    github,
    key,
    ok,
)
from tests.platform.hub.coordinator.test_coordinator import HEAD, NUMBER, REPO, _another, _session, _state, _sweep
from tests.platform.hub.operations.support import Ops
from tests.platform.hub.pulls.test_github_app import NOW, GitHub

__all__ = ["app", "comments_decide", "github", "key"]  # the fixtures of the carry-over suite
ON = Switches("local", frozenset({COORDINATOR_REVIEW1_SCOPE}))
AT = datetime.fromtimestamp(NOW).astimezone()


@pytest.fixture(autouse=True)
def fresh_pass() -> None:
    """Every test starts with a process that has scoped nothing yet (`scope._last`, `scope._after`)."""
    scope._last[0] = None
    scope._after[0] = store.FIRST


def compare(github: GitHub, range_: str, files: Any, *, merge_base: str | None = MB, link: str | None = None) -> None:
    data = {"merge_base_commit": None if merge_base is None else {"sha": merge_base}, "files": files}
    github.queue(f"{PREFIX}/compare/{range_}", ok(data, link=link))


def comparisons(github: GitHub, interdiff: Any, own: Any, reviewed_own: Any = None, **interdiff_options: Any) -> None:
    """The three comparisons of a scope: the interdiff, the own diff of the head (on the moved merge base) and of the
    reviewed head (`src/a.py` unless named)."""
    compare(github, f"{OLD}...{HEAD}", interdiff, **interdiff_options)
    compare(github, f"{BASE}...{HEAD}", own, merge_base=MOVED)
    compare(github, f"{BASE}...{OLD}", [changed_file()] if reviewed_own is None else reviewed_own)


def due(*found: int) -> scope.Due:
    return scope.Due(UUID(int=1), REPO, NUMBER, BASE, HEAD, carry.Candidate(1, 301, OLD, AT), found)


def judge(app: GitHubApp, item: scope.Due) -> machine.Scope | None:
    return asyncio.run(scope.judge(app, item, AT))


def test_the_scope_names_the_touched_files_of_the_pull_request(app: GitHubApp, github: GitHub) -> None:
    """The touched files are the interdiff's files that the own diff changes at the head or changed at the reviewed head
    (also under a former name), so a file the head reverted to the base is one: a file that changed only with the merge
    of the moved base is none; the counts and both merge bases are named."""
    interdiff = [
        changed_file(name="src/a.py", changes=7),
        changed_file(name="src/base_only.py", changes=50),  # came in with the base only
        changed_file(name="src/new_name.py", previous_filename="src/old_name.py", status="renamed", changes=0),
        changed_file(name="tests/test_fix.py", changes=9),  # the head reverted the reviewed head's change of it
    ]
    own = [changed_file(name="src/a.py", changes=20), changed_file(name="src/old_name.py", changes=3)]
    comparisons(github, interdiff, own, [changed_file(), changed_file(name="tests/test_fix.py")])
    found = judge(app, due(52, 41))
    assert found == machine.Scope(
        "scoped",
        OLD,
        301,
        AT,
        base_from=MB,
        base_to=MOVED,
        files=("src/a.py", "src/new_name.py", "tests/test_fix.py"),
        interdiff_lines=16,
        own_lines=23,
        findings=(52, 41),
    )
    assert not [key for key in app.etags if "/compare/" in key[0]]  # no patch stays in the process (E-67)


def test_a_wide_cut_or_unread_change_keeps_the_whole_diff(
    app: GitHubApp, github: GitHub, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(scope, "FILES_MAX", 0)
    comparisons(github, [changed_file()], [changed_file()])
    assert judge(app, due()) == machine.Scope("full", OLD, 301, AT, reason="wide")
    monkeypatch.setattr(scope, "FILES_MAX", 100)
    for interdiff, own, reviewed_own, options in (
        ([changed_file()], [changed_file()], None, {"link": CUT}),  # the interdiff may be cut
        ([changed_file()] * carry.MAX_FILES, [changed_file()], None, {}),
        ([{"status": "modified"}], [changed_file()], None, {}),  # a file without a name
        ([changed_file()], {"src/a.py": 1}, None, {}),  # the own diff out of form
        ([changed_file()], [changed_file()], [changed_file()] * carry.MAX_FILES, {}),  # the reviewed head's may be cut
    ):
        comparisons(github, interdiff, own, reviewed_own, **options)
        assert judge(app, due()) == machine.Scope("full", OLD, 301, AT, reason="cut"), interdiff
    github.queue(f"{PREFIX}/compare/{OLD}...{HEAD}", ok([]))  # an answer out of form
    compare(github, f"{BASE}...{HEAD}", [])
    compare(github, f"{BASE}...{OLD}", [])
    assert judge(app, due()) == machine.Scope("full", OLD, 301, AT, reason="cut")


def test_a_failed_read_ends_holds_or_keeps_the_whole_diff(app: GitHubApp, github: GitHub) -> None:
    interdiff = f"{PREFIX}/compare/{OLD}...{HEAD}"
    github.queue(interdiff, httpx.Response(429, headers={"retry-after": "30"}))
    with pytest.raises(GitHubAppError):
        judge(app, due())
    app.guard.hold_until = None
    github.queue(interdiff, httpx.Response(502))
    assert judge(app, due()) is None
    github.queue(interdiff, httpx.Response(404, json={"message": "Not Found"}))
    assert judge(app, due()) == machine.Scope("full", OLD, 301, AT, reason="unread")


def test_a_scoped_review_1_comment_counts_as_review_1_of_the_head() -> None:
    """The record line of a scoped Review 1 (`texts.SCOPE_LINE`, after the `Runs` line) keeps the comment a valid
    first run of the full head for the hub's parser and for the A38 guard's own (docs/a38.md, "Scoped Review 1 of a
    later round")."""
    from agent_cli import a38_review  # noqa: PLC0415 - the guard's parser, as the parity suite reads it
    from agent_hub.coordinator import texts  # noqa: PLC0415
    from agent_hub.pulls import a38_reviews  # noqa: PLC0415
    from tests.platform.fixtures.a38_review_comments import generate  # noqa: PLC0415

    data = generate.payload(generate.FIRST)
    record = generate.record_lines(data)
    runs = next(index for index, line in enumerate(record) if line.startswith("Runs:"))
    record.insert(runs + 1, texts.SCOPE_LINE.format(reviewed=generate.OTHER[:12], head=generate.HEAD[:12], files=3))
    body = generate.comment(data, record=record)
    assert a38_reviews.read_comment(body) == a38_reviews.Review(1, generate.HEAD, "no_defect", 0)
    assert a38_review._declaration_reasons(body, head=generate.HEAD, rules_bound=True, markdown_only=False) == []


def test_a_scope_whose_commit_fails_is_no_changed_task(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """Red on the old state: the pass counted the task before the commit, so it reported two changed tasks."""
    assert changed_though_a_commit_fails(monkeypatch, scope, [due(), due()], ON) == 1
    assert f"review scope task={UUID(int=1)} failed" in caplog.text


# ------------------------------------------------------------------------------------------------- on the hub


def _context(ops: Ops, now: datetime, switches: Switches = ON) -> Any:
    return SimpleNamespace(pool=ops.hub.pool, clock=lambda: now, config=SimpleNamespace(features=switches))


def test_a_later_head_is_due_with_its_reviewed_head_and_findings(ops: Ops) -> None:
    """Due: the last clean Review 1 of the author on another head, the review comments with defects since it on other
    heads; also with a carried Review 1, not once the head has its own Review 1."""
    task, _session_id, repo, now = _observed(ops)
    earlier = now - timedelta(hours=1)
    _reviewed(ops, repo, 2, "defects", comment=303, head="d" * 40, at=earlier + timedelta(minutes=5), author="dev-x")
    _reviewed(ops, repo, 2, "defects", comment=304, head="e" * 40, at=earlier - timedelta(minutes=5), author="dev-x")
    with ops.hub.pool.connection() as connection:
        [item], after = scope.due(connection)
        assert after == store.FIRST
        assert (str(item.task_id), item.repo, item.base, item.head, item.reviewed, item.findings) == (
            task,
            REPO,
            "develop",
            HEAD,
            carry.Candidate(1, 301, OLD),
            (303,),  # 304 came before the reviewed Review 1
        )
        assert scope.due(connection, 1) == ([item], UUID(task))
    carried = machine.Carry(1, "carried", OLD, 301, store.in_ms(now), "tree", "1" * 40)
    with ops.hub.pool.connection() as connection, connection.transaction():
        assert carry.keep(connection, UUID(task), (REPO, NUMBER, HEAD), [carried], now)
        # a carried Review 1 is scoped too: its head may yet need its own Review 1 (`own_review1`)
        assert scope.due(connection) == ([item], store.FIRST)
    _reviewed(ops, repo, 1, "no_defect", comment=305, head=HEAD, at=now, author="dev-four")
    with ops.hub.pool.connection() as connection:
        assert scope.due(connection) == ([], store.FIRST)  # a Review 1 comment of the head


def test_the_findings_are_review_comments_only(ops: Ops) -> None:
    """A review row whose source is a review record (pull request records: `record_id`, no comment ID) is no finding of
    the scope: the findings name comment IDs only, so such a row is left out instead of breaking the read."""
    _task, _session_id, repo, now = _observed(ops)
    earlier = now - timedelta(hours=1)
    _reviewed(ops, repo, 2, "defects", comment=303, head="d" * 40, at=earlier + timedelta(minutes=5), author="dev-x")
    with ops.hub.pool.connection() as connection, connection.transaction():
        record = records_store.insert_record(
            connection,
            records_store.NewRecord(
                org=UUID(str(ops.desk.org)),
                wg=UUID(str(ops.desk.wg)),
                repo=UUID(repo),
                number=NUMBER,
                kind="notice",
                head="f" * 40,
                session=None,
                task=None,
                at=now,
            ),
        ).record
    ops.desk.execute(
        "INSERT INTO hub.core_review (id, org_id, repo_id, number, comment_id, record_id, run, head_sha, result,"
        " defects, author, at, read_at) VALUES (%s, %s, %s, %s, NULL, %s, 2, %s, 'defects', 1, 'record', %s, %s)",
        str(uuid7()),
        ops.desk.org,
        repo,
        NUMBER,
        record.id,
        "f" * 40,
        now,
        now,
    )
    with ops.hub.pool.connection() as connection:
        assert scope.findings(connection, UUID(repo), NUMBER, HEAD, earlier) == (303,)
        [item], _after = scope.due(connection)
    assert item.findings == (303,)


def test_with_the_records_deciding_the_scope_comes_from_the_records(ops: Ops) -> None:
    """docs/platform/pull-request-records.md, "With the record deciding" (ADR-1476): with `records` the reviewed head is
    the newest clean Review 1 record on another head - the clean Review 1 comments of `_observed` from before count for
    nothing - and the findings are the review records with merge blockers since it, Review 2 included, newest first;
    without it the scope reads the comments as before."""
    task, session, repo, now = _observed(ops)
    ids = (task, session, repo)
    reviewed = _record(ops, ids, 1, OLD, blockers=0, at=now - timedelta(minutes=30))
    _record(ops, ids, 2, OLD, blockers=3, at=now - timedelta(minutes=40))  # before the reviewed Review 1
    older = _record(ops, ids, 2, "d" * 40, blockers=2, at=now - timedelta(minutes=20))
    newer = _record(ops, ids, 2, "e" * 40, blockers=1, at=now - timedelta(minutes=10))
    with ops.hub.pool.connection() as connection:
        [item], _after = scope.due(connection, records=True)
        [before], _after = scope.due(connection)
    assert item.reviewed == carry.Candidate(1, None, OLD, record_id=UUID(reviewed))
    assert item.records == (machine.Found(newer, 2, "e" * 40, 1), machine.Found(older, 2, "d" * 40, 2))
    assert item.findings == ()
    assert (before.reviewed, before.records) == (carry.Candidate(1, 301, OLD), ())
    with ops.hub.pool.connection() as connection:
        on = store.facts(connection, UUID(task), Switches("local", ON.on | {RECORDS_DECIDE}), now)
    assert on is not None
    assert on[0].scopable  # the clean Review 1 record makes the head scopable


def test_a_scope_names_a_bounded_number_of_earlier_records_the_newest_first(ops: Ops) -> None:
    """Of 22 earlier review records with merge blockers a scope names the newest 20 (`scope.FINDINGS_MAX`); a newer
    record without merge blockers and a newer one of the head itself take no place."""
    task, session, repo, now = _observed(ops)
    ids, since = (task, session, repo), now - timedelta(minutes=50)
    heads = [f"{number:040x}" for number in range(1, 23)]  # the newest first
    records = [
        _record(ops, ids, 2, head, blockers=1, at=now - timedelta(minutes=10 + number))
        for number, head in enumerate(heads, 1)
    ]
    _record(ops, ids, 1, heads[0], blockers=0, at=now - timedelta(minutes=9))
    _record(ops, ids, 2, HEAD, blockers=1, at=now - timedelta(minutes=8))
    with ops.hub.pool.connection() as connection:
        found = scope.record_findings(connection, UUID(repo), NUMBER, HEAD, since)
    assert len(found) == 20
    assert found == tuple(machine.Found(*item, 1) for item in zip(records[:20], [2] * 20, heads[:20], strict=True))


def test_a_scope_of_records_names_the_record_and_its_findings(app: GitHubApp, github: GitHub) -> None:
    """A scope judged for a candidate of the records names the reviewed Review 1 record and the earlier records with
    merge blockers, and no comment (`machine.Scope.record_id`, `machine.Scope.records`); a `full` one too."""
    record = UUID(int=7)
    found = (machine.Found(str(UUID(int=8)), 2, "d" * 40, 2),)
    reviewed = carry.Candidate(1, None, OLD, AT, record)
    item = scope.Due(UUID(int=1), REPO, NUMBER, BASE, HEAD, reviewed, (), records=found)
    comparisons(github, [changed_file(changes=4)], [changed_file(changes=40)])
    judged = judge(app, item)
    assert judged is not None
    assert (judged.outcome, judged.comment_id, judged.record_id, judged.records) == ("scoped", None, str(record), found)
    github.queue(f"{PREFIX}/compare/{OLD}...{HEAD}", httpx.Response(404, json={"message": "Not Found"}))
    unread = machine.Scope("full", OLD, None, AT, reason="unread", record_id=str(record), records=found)
    assert judge(app, item) == unread


def test_without_a_clean_review_1_record_the_records_scope_nothing(ops: Ops) -> None:
    """With `records` the clean Review 1 comment of `_observed` is no reviewed head: without a record nothing is due and
    the facts name no scopable Review 1, so the head waits for no scope that cannot come."""
    task, _session_id, _repo, now = _observed(ops)
    with ops.hub.pool.connection() as connection:
        assert scope.due(connection, records=True) == ([], store.FIRST)
        on = store.facts(connection, UUID(task), Switches("local", ON.on | {RECORDS_DECIDE}), now)
    assert on is not None
    assert not on[0].scopable


def test_a_first_head_is_not_due(ops: Ops) -> None:
    _task, _session_id, repo, _now = _observed(ops)
    ops.desk.execute("UPDATE hub.core_review SET author = 'dev-x' WHERE repo_id = %s AND run = 1", repo)
    with ops.hub.pool.connection() as connection:
        assert scope.due(connection) == ([], store.FIRST)  # no Review 1 of the author on another head


@pytest.mark.usefixtures("comments_decide")
def test_a_pass_scopes_and_the_job_names_the_scope(ops: Ops, app: GitHubApp, github: GitHub) -> None:
    """The switch on: the pass keeps the scope in the driver state, and the job `review_1` of the head names it. The
    comments decide in the reader's pass (`ON`) and in the hub's sweep (`comments_decide`), so the scope of comments
    is the one of the job's source (`State.scoped`)."""
    task, session, _repo, now = _observed(ops)
    comparisons(github, [changed_file(changes=4)], [changed_file(changes=40)])
    assert asyncio.run(scope.judge_due(_context(ops, now), app)) == 1
    kept = _state(ops, task).scope
    assert kept is not None
    assert (kept.outcome, kept.files, kept.interdiff_lines, kept.own_lines) == ("scoped", ("src/a.py",), 4, 40)
    assert asyncio.run(scope.judge_due(_context(ops, now + timedelta(minutes=1)), app)) == 0  # nothing due any more
    _session(ops, session, "idle")
    # the carry-over of the hub's test switches is on as well: once its wait passed, the job comes with the scope
    assert _sweep(ops, now + machine.CARRY_WAIT + timedelta(seconds=1)) == 1
    order = _state(ops, task).order
    assert order is not None
    assert (order.kind, order.scope) == ("review_1", kept)


def test_a_pass_waits_holds_back_and_takes_every_task_in_turn(
    ops: Ops, app: GitHubApp, github: GitHub, monkeypatch: pytest.MonkeyPatch
) -> None:
    task, _session_id, _repo, now = _observed(ops)
    assert asyncio.run(scope.judge_due(_context(ops, now, Switches("local")), app)) == 0  # the switch off
    assert scope._last[0] is None
    interdiff = f"{PREFIX}/compare/{OLD}...{HEAD}"
    github.queue(interdiff, httpx.Response(502))
    assert asyncio.run(scope.judge_due(_context(ops, now), app)) == 0  # transient: nothing kept
    assert asyncio.run(scope.judge_due(_context(ops, now + timedelta(seconds=10)), app)) == 0  # within the pass time
    assert _state(ops, task).scope is None
    monkeypatch.setattr(carry, "PER_PASS", 1)
    github.queue(interdiff, httpx.Response(404, json={"message": "Not Found"}))
    assert asyncio.run(scope.judge_due(_context(ops, now + timedelta(minutes=1)), app)) == 1
    assert scope._after[0] == UUID(task)
    assert _state(ops, task).scope == machine.Scope(
        "full", OLD, 301, store.in_ms(now + timedelta(minutes=1)), reason="unread"
    )


def test_while_the_records_decide_the_pass_reads_no_scope(ops: Ops, app: GitHubApp, github: GitHub) -> None:
    """ADR-3099 point 5: no job would carry it, so the pass asks GitHub nothing."""
    task, session, repo, now = _observed(ops)
    _record(ops, (task, session, repo), 1, OLD, blockers=0, at=now)
    records = Switches("local", ON.on | {RECORDS_DECIDE})
    assert asyncio.run(scope.judge_due(_context(ops, now, records), app)) == 0
    assert github.paths() == []
    assert _state(ops, task).scope is None


def test_a_scope_is_kept_only_at_its_head_and_once(ops: Ops) -> None:
    task, _session_id, _repo, now = _observed(ops)
    found = machine.Scope("full", OLD, 301, store.in_ms(now), reason="wide")
    # the state of another open pull request of the task (ADR-1417 addendum "Every open pull request")
    older = {"invented-org/invented-older#7": {"step": "checks", "rounds": 3}}
    ops.desk.execute(
        "UPDATE hub.task_mode SET driver_state = driver_state || jsonb_build_object('others', %s::jsonb)"
        " WHERE task_id = %s",
        json.dumps(older),
        task,
    )
    with ops.hub.pool.connection() as connection, connection.transaction():
        # the state is at another head, of another repository and of another pull request
        for other in ((REPO, NUMBER, "f" * 40), ("invented-org/other", NUMBER, HEAD), (REPO, NUMBER + 1, HEAD)):
            assert not scope.keep(connection, UUID(task), other, found, now)
        assert not scope.keep(connection, UUID(str(uuid7())), JUDGED, found, now)  # no such task
        assert scope.keep(connection, UUID(task), JUDGED, found, now)
        assert not scope.keep(connection, UUID(task), JUDGED, found, now)  # scoped before
    assert _state(ops, task).scope == found
    [(value,)] = ops.desk.rows("SELECT driver_state FROM hub.task_mode WHERE task_id = %s", task)
    assert value[store.OTHERS] == older  # Review 1 of #1958: the other pull requests' states stay


@pytest.mark.usefixtures("comments_decide")
def test_a_scope_is_never_kept_for_another_pull_request_at_the_same_head(ops: Ops) -> None:
    """Review 1 of #4833: the hub scopes pull request A while a second one, B, opened from the same commit becomes the
    task's. A's scope names A's base, reviewed head and findings, so B keeps none of it and is scoped for itself."""
    task, _session_id, repo, now = _observed(ops)
    with ops.hub.pool.connection() as connection:
        [item], _after = scope.due(connection)
    assert (item.repo, item.number, item.head) == JUDGED
    newer = NUMBER + 1
    _another(ops, task, repo, newer, HEAD)
    _reviewed(ops, repo, 1, "no_defect", comment=311, head="e" * 40, at=now, author="dev-one", number=newer)
    _sweep(ops, now)
    assert (_state(ops, task).number, _state(ops, task).head) == (newer, HEAD)
    found = machine.Scope("full", OLD, 301, store.in_ms(now), reason="wide")
    with ops.hub.pool.connection() as connection, connection.transaction():
        assert not scope.keep(connection, item.task_id, (item.repo, item.number, item.head), found, now)
    assert _state(ops, task).scope is None
    with ops.hub.pool.connection() as connection:
        [own], _after = scope.due(connection)
    assert (own.number, own.reviewed) == (newer, carry.Candidate(1, 311, "e" * 40))


def test_the_facts_name_whether_review_1_can_be_scoped(ops: Ops) -> None:
    task, _session_id, repo, now = _observed(ops)
    with ops.hub.pool.connection() as connection:
        on = store.facts(connection, UUID(task), ON, now)
        both = store.facts(connection, UUID(task), Switches("local", ON.on | {COORDINATOR_REVIEW_CARRY}), now)
        off = store.facts(connection, UUID(task), Switches("local"), now)
    assert on is not None
    assert both is not None
    assert off is not None
    assert (on[0].scopable, on[0].scope_on, on[0].carriable) == (True, True, frozenset())
    assert (both[0].scopable, both[0].carriable) == (True, frozenset({1, 2}))
    assert (off[0].scopable, off[0].scope_on) == (False, False)
    ops.desk.execute("UPDATE hub.core_repo SET private = true WHERE id = %s", repo)
    with ops.hub.pool.connection() as connection:
        private = store.facts(connection, UUID(task), Switches("local", ON.on | {COORDINATOR_REVIEW_CARRY}), now)
    assert private is not None
    assert (private[0].scopable, private[0].carriable) == (True, frozenset())  # scoped, but carried never
