"""ADR-1759 section 3: the executor hands the writer the kept fact whether exactly the pinned head changes a file below
`.github/workflows/` (`executor.scoped`), for a pull request of the core repositories and one outside them alike, in
three states: yes, no, and not known (facts of another head or base, none at all, a cut or unread file list, or an
older build without the fact). A merge refused for the missing permission `workflows` ends `refused` with that
reason at once, never put back without end; a dequeue changes no file and carries no fact. No refusal reads GitHub
(KONZEPT E-93, Review 2 of #4187 at 515e2272): one that may hide a merge waits for the hub's own synced facts."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

import pytest
from psycopg.types.json import Jsonb

from agent_hub.automerge import asked, mergestore
from agent_hub.crypto.ids import uuid7
from agent_hub.merging import basewait, executor, policy, requests
from agent_hub.merging.github_writer import SCOPE_REFUSED, WriterError
from agent_hub.merging.policy import Pinned, Written
from agent_hub.pulls import told
from agent_hub.records import outside_read
from tests.platform.hub.contexts.support import Checkpoints, error
from tests.platform.hub.merging.support import (
    GITHUB_REPO_ID,
    HEAD,
    Engine,
    Writer,
    ask,
    grant,
    merged_in_facts,
    pull,
    repo_id,
    requests_path,
)
from tests.platform.hub.tasks.support import audit_rows


@dataclass
class Scoped(Writer):
    """The fake writer, recording the fact `workflows` of each write, and answering `written` when set."""

    workflows: list[bool | None] = field(default_factory=list)
    written: Written | None = None

    def merge(self, request: Pinned, method: str) -> Written:
        self.workflows.append(request.workflows)
        found = super().merge(request, method)
        return found if self.written is None else self.written


def queued(checkpoints: Checkpoints, number: int, engine: Engine) -> str:
    """A queued request of the scene's writer for pull request `number` at `HEAD`."""
    policy.configure(assessor=engine)
    writer = checkpoints.scene.writer
    pull(checkpoints, number)
    if not checkpoints.outbox.desk.rows("SELECT 1 FROM hub.merge_grant WHERE person_id = %s", writer.id):
        assert grant(checkpoints, writer.id)[0] == 200
    status, body = ask(checkpoints, writer, number)
    assert status == 200, body
    return str(body["id"])


def kept(checkpoints: Checkpoints, number: int, facts: dict[str, Any], head: str = HEAD, base: str = "develop") -> None:
    """The hub's kept facts of pull request `number`, built at `head` against `base`; it changes no rules document
    unless `facts` say so (ADR-4767)."""
    desk = checkpoints.outbox.desk
    desk.execute(
        "INSERT INTO hub.core_pull_facts (repo_id, number, org_id, head_sha, base_ref, facts, checks_read, built_at,"
        " source_read_at) VALUES (%s, %s, %s, %s, %s, %s, true, now(), now())",
        repo_id(checkpoints),
        number,
        desk.org,
        head,
        base,
        Jsonb({"rules_files": "none"} | facts),
    )


def run(checkpoints: Checkpoints, engine: Engine, writer: Writer) -> int:
    hub = checkpoints.outbox.hub
    return executor.run_pass(hub.pool, hub.clock, assessor=engine, writer=writer)


def state(checkpoints: Checkpoints, ident: str) -> tuple[Any, ...]:
    [row] = checkpoints.outbox.desk.rows("SELECT state, reason, attempts FROM hub.merge_request WHERE id = %s", ident)
    return tuple(row)


def row_of(checkpoints: Checkpoints, ident: str) -> tuple[Any, ...]:
    [row] = checkpoints.outbox.desk.rows(f"SELECT {requests.COLUMNS} FROM hub.merge_request WHERE id = %s", ident)
    return tuple(row)


def test_a_head_that_changes_no_workflow_file_is_written_with_the_smaller_token(checkpoints: Checkpoints) -> None:
    engine, writer = Engine(), Scoped()
    ident = queued(checkpoints, 61, engine)
    kept(checkpoints, 61, {"changes_workflows": False})
    assert run(checkpoints, engine, writer) == 1
    assert state(checkpoints, ident)[:2] == ("merged", None)
    assert writer.workflows == [False]


def test_a_head_that_changes_a_workflow_file_is_written_with_the_workflows_token(checkpoints: Checkpoints) -> None:
    engine, writer = Engine(), Scoped()
    ident = queued(checkpoints, 62, engine)
    kept(checkpoints, 62, {"changes_workflows": True})
    assert run(checkpoints, engine, writer) == 1
    assert state(checkpoints, ident)[:2] == ("merged", None)
    assert writer.workflows == [True]


def test_facts_that_do_not_tell_are_not_known(checkpoints: Checkpoints) -> None:
    """No kept facts, facts of another head, a build from before the fact (no key) and a cut or unread file list
    (null): the third state, in which the writer asks for `merge.workflows` first and lets GitHub decide."""
    engine = Engine()
    cases: tuple[tuple[int, dict[str, Any] | None, str], ...] = (
        (63, None, HEAD),
        (64, {"changes_workflows": False}, "d" * 40),
        (65, {}, HEAD),
        (70, {"changes_workflows": None}, HEAD),
    )
    for number, facts, head in cases:
        writer = Scoped()
        ident = queued(checkpoints, number, engine)
        if facts is not None:
            kept(checkpoints, number, facts, head)
        assert run(checkpoints, engine, writer) == 1
        assert state(checkpoints, ident)[:2] == ("merged", None)
        assert writer.workflows == [None], number


def test_facts_against_another_base_are_not_known(checkpoints: Checkpoints) -> None:
    """The file list of a pull request is that of its head against its base: facts built against another base than the
    request's pinned one (`core_pull_facts.base_ref`, `pull_record_pull.merge_base`) say nothing about this merge."""
    engine = Engine()
    ident = queued(checkpoints, 72, engine)
    row = row_of(checkpoints, ident)
    assert row[executor.BASE] == "develop"
    kept(checkpoints, 72, {"changes_workflows": False}, base="main")
    pool = checkpoints.outbox.hub.pool
    assert executor.scoped(pool, row).workflows is None
    checkpoints.outbox.desk.execute(
        "UPDATE hub.core_pull_facts SET base_ref = 'develop' WHERE repo_id = %s AND number = 72", repo_id(checkpoints)
    )
    assert executor.scoped(pool, row).workflows is False


def test_an_unlisted_repository_row_never_tells(checkpoints: Checkpoints) -> None:
    """`_WORKFLOWS_AT_HEAD` reads only a listed `hub.core_repo` row (`core_repo_listed_name`): the facts kept under an
    unlisted row of the same name are not known."""
    engine = Engine()
    ident = queued(checkpoints, 71, engine)
    kept(checkpoints, 71, {"changes_workflows": False})
    pool = checkpoints.outbox.hub.pool
    assert executor.scoped(pool, row_of(checkpoints, ident)).workflows is False
    checkpoints.outbox.desk.execute("UPDATE hub.core_repo SET unlisted_at = now() WHERE id = %s", repo_id(checkpoints))
    assert executor.scoped(pool, row_of(checkpoints, ident)).workflows is None


def test_a_repository_read_only_for_the_overview_never_tells(checkpoints: Checkpoints) -> None:
    """ADR-1516 section 2: a listed repository the hub reads only for the overview (`coordinated` false) is for
    coordination what an unlisted one is, so its kept facts are not known to the merge writer."""
    engine = Engine()
    ident = queued(checkpoints, 73, engine)
    kept(checkpoints, 73, {"changes_workflows": False})
    pool = checkpoints.outbox.hub.pool
    assert executor.scoped(pool, row_of(checkpoints, ident)).workflows is False
    desk = checkpoints.outbox.desk
    desk.execute("UPDATE hub.core_repo SET coordinated = false WHERE id = %s", repo_id(checkpoints))
    assert executor.scoped(pool, row_of(checkpoints, ident)).workflows is None


def test_a_pull_request_outside_the_core_reads_the_fact_of_its_own_row(checkpoints: Checkpoints) -> None:
    """A request of `requests.OUTSIDE` takes the fact of the build kept on its `hub.pull_record_pull` row, of exactly
    its pinned head (`executor._WORKFLOWS_OUTSIDE`)."""
    engine = Engine()
    ident = queued(checkpoints, 66, engine)
    row = list(row_of(checkpoints, ident))
    row[executor.ORIGIN] = requests.OUTSIDE
    outside = tuple(row)
    desk = checkpoints.outbox.desk
    task, _session = checkpoints.outbox.session()
    pull_id = uuid7()
    desk.execute(
        "INSERT INTO hub.pull_record_pull (id, org_id, wg_id, repo, number, head_sha, task_id, head_at, created_at,"
        " updated_at) VALUES (%s, %s, %s, %s, 66, %s, %s, now(), now(), now())",
        pull_id,
        desk.org,
        desk.wg,
        outside[executor.REPO],
        HEAD,
        task,
    )
    pool = checkpoints.outbox.hub.pool
    assert executor.scoped(pool, outside).workflows is None  # no build kept yet
    for facts, head, base, expected in (
        ({"changes_workflows": False}, HEAD, "develop", False),
        ({"changes_workflows": True}, HEAD, "develop", True),
        ({"changes_workflows": None}, HEAD, "develop", None),  # a cut or unread file list
        ({"changes_workflows": False}, "d" * 40, "develop", None),  # the build of another head
        ({"changes_workflows": False}, HEAD, "main", None),  # the build against another base
    ):
        desk.execute(
            "UPDATE hub.pull_record_pull SET merge_head = %s, merge_base = %s, merge_facts = %s WHERE id = %s",
            head,
            base,
            Jsonb(facts),
            pull_id,
        )
        assert executor.scoped(pool, outside).workflows is expected
    # a core row of the same number says nothing about the request outside, and the reverse
    kept(checkpoints, 66, {"changes_workflows": False})
    assert executor.scoped(pool, row_of(checkpoints, ident)).workflows is False


def test_a_refusal_for_the_missing_workflows_permission_ends_the_request_by_name(checkpoints: Checkpoints) -> None:
    """GitHub's refusal, or a `merge.workflows` the installation does not grant for good: `refused` with
    `workflows_permission_missing` in the first pass, no second write in later passes."""
    engine = Engine()
    writer = Scoped(written=Written("refused", code=policy.WORKFLOWS_REFUSED))
    ident = queued(checkpoints, 67, engine)
    kept(checkpoints, 67, {"changes_workflows": True})
    assert run(checkpoints, engine, writer) == 1
    assert state(checkpoints, ident) == ("refused", policy.WORKFLOWS_REFUSED, 0)
    for _ in range(2):
        assert run(checkpoints, engine, writer) == 0
    assert writer.workflows == [True]
    assert requests.REASON_TEXTS[policy.WORKFLOWS_REFUSED]
    # every other refusal keeps its reason as before
    other = Scoped(written=Written("refused", code="http_422"))
    ident = queued(checkpoints, 68, engine)
    assert run(checkpoints, engine, other) == 1
    assert state(checkpoints, ident)[:2] == ("refused", "github_refused")


@dataclass
class Counted(Scoped):
    """The fake writer, recording every read of GitHub's merge state (`merged_at`)."""

    reads: list[str] = field(default_factory=list)

    def merged_at(self, request: Pinned) -> str | None:
        self.reads.append(request.id)
        return super().merged_at(request)


def merge_sha(checkpoints: Checkpoints, ident: str) -> str | None:
    [(found,)] = checkpoints.outbox.desk.rows("SELECT merge_sha FROM hub.merge_request WHERE id = %s", ident)
    return None if found is None else str(found)


def later(checkpoints: Checkpoints, seconds: float) -> None:
    """The hub's clock `seconds` later."""
    checkpoints.outbox.hub.clock.advance(seconds)


DUE_AGAIN = executor.FACTS_RECHECK_SECONDS + 1
"""Seconds after which a request that waits is looked at again (`executor._wait_queued`)."""


def read_again(checkpoints: Checkpoints, number: int) -> None:
    """The reader reads core pull request `number` again now, by the hub's clock (`hub.core_pull.read_at`)."""
    checkpoints.outbox.desk.execute(
        "UPDATE hub.core_pull SET read_at = %s WHERE number = %s", checkpoints.outbox.hub.clock(), number
    )


def test_a_refusal_where_no_write_could_have_merged_reads_nothing_at_github(checkpoints: Checkpoints) -> None:
    """Review 2 of #4187 at 515e2272, finding 1 (KONZEPT E-93 points 3 and 8): the first write's definite refusal - for
    the missing permission `workflows` or another one - and a refusal before any write ended at once, with no read of
    GitHub: no write of the request can have merged. Red at 515e2272: every refusal of the first attempt sent a direct
    read to GitHub and ended `merged` on what it said."""
    engine = Engine()
    cases = ((74, policy.WORKFLOWS_REFUSED, policy.WORKFLOWS_REFUSED), (75, "http_422", "github_refused"))
    for number, code, reason in cases:
        writer = Counted(written=Written("refused", code=code), done="c" * 40)  # what a read would say: never asked
        ident = queued(checkpoints, number, engine)
        assert run(checkpoints, engine, writer) == 1
        assert state(checkpoints, ident) == ("refused", reason, 0)
        assert writer.reads == [], number


def test_a_refusal_that_may_hide_a_merge_ends_merged_by_the_hubs_own_facts(checkpoints: Checkpoints) -> None:
    """Review 2 of #4187 at 515e2272, finding 1: the enqueue's answer was unclear and the writer's settling read found
    no entry (`queue_refused`) - GitHub may have merged it meanwhile. The executor reads nothing at GitHub: the request
    waits `queued` with `merge_unconfirmed`, without an attempt and without a write, until the hub's own synced facts
    (the reader's row and the mirror of GitHub's delivery) show the merge at the pinned head; then it ends `merged` with
    the commit the mirror names, never refused. Red at 515e2272: the executor asked GitHub directly."""
    engine = Engine()
    writer = Counted(written=Written("refused", code="queue_refused"), done="d" * 40)
    ident = queued(checkpoints, 76, engine)
    run(checkpoints, engine, writer)
    assert state(checkpoints, ident) == ("queued", executor.MERGE_UNCONFIRMED, 0)
    for _ in range(3):  # looked at in every pass, claimed by none while the facts show nothing
        later(checkpoints, DUE_AGAIN)
        run(checkpoints, engine, writer)
        assert state(checkpoints, ident) == ("queued", executor.MERGE_UNCONFIRMED, 0)
    merged_in_facts(checkpoints, 76, commit="e" * 40)
    later(checkpoints, DUE_AGAIN)
    assert run(checkpoints, engine, writer) == 1
    assert (state(checkpoints, ident), merge_sha(checkpoints, ident)) == (("merged", None, 0), "e" * 40)
    assert (writer.reads, len(writer.calls)) == ([], 1)  # no read of GitHub, one write
    assert requests.REASON_TEXTS[executor.MERGE_UNCONFIRMED]


def test_without_the_facts_of_a_merge_the_request_ends_failed_after_the_wait(checkpoints: Checkpoints) -> None:
    """Review 2 of #4187 at 515e2272, finding 1, and Review 1 of #4332 at c75779de: a refusal that may hide a merge
    waits `CONFIRM_SECONDS` for the hub's facts and then ends `failed` with `merge_unconfirmed`, never `refused` - while
    the facts show the pull request open at its head, also on a read after GitHub's answer; where the reader shows the
    merge and the mirror never names its commit; and for the refusal for `workflows` after an earlier write, with only
    the read before that further write. A merge the hub cannot rule out is never recorded as refused."""
    engine = Engine()
    writer = Counted(written=Written("refused", code="queue_refused"))
    ident = queued(checkpoints, 77, engine)
    run(checkpoints, engine, writer)
    later(checkpoints, executor.CONFIRM_SECONDS - DUE_AGAIN)
    read_again(checkpoints, 77)
    run(checkpoints, engine, writer)
    assert state(checkpoints, ident) == ("queued", executor.MERGE_UNCONFIRMED, 0)
    later(checkpoints, 2 * DUE_AGAIN)
    assert run(checkpoints, engine, writer) == 1
    assert state(checkpoints, ident) == ("failed", executor.MERGE_UNCONFIRMED, 0)
    # the reader shows the merge, the mirror names no commit of it
    unseen = queued(checkpoints, 78, engine)
    run(checkpoints, engine, writer)
    merged_in_facts(checkpoints, 78, commit=None)
    later(checkpoints, executor.CONFIRM_SECONDS + DUE_AGAIN)
    run(checkpoints, engine, writer)
    assert state(checkpoints, unseen) == ("failed", executor.MERGE_UNCONFIRMED, 0)
    # a refusal for `workflows` after an earlier write of the request
    lacking = Counted(written=Written("refused", code=policy.WORKFLOWS_REFUSED))
    third = queued(checkpoints, 79, engine)
    checkpoints.outbox.desk.execute("UPDATE hub.merge_request SET attempts = 1 WHERE id = %s", third)
    run(checkpoints, engine, lacking)
    assert state(checkpoints, third) == ("queued", executor.UNCONFIRMED[policy.WORKFLOWS_REFUSED], 1)
    later(checkpoints, executor.CONFIRM_SECONDS + DUE_AGAIN)
    read_again(checkpoints, 79)
    run(checkpoints, engine, lacking)
    assert state(checkpoints, third) == ("failed", executor.MERGE_UNCONFIRMED, 1)
    assert lacking.reads == [third]  # only the read before the further write (`executor._retried`)
    assert writer.reads == []


def test_a_cancel_ends_a_request_that_waits_for_the_facts_at_the_end_of_the_wait(checkpoints: Checkpoints) -> None:
    """Review 1 of #4445: a request that waits after a refusal that may hide a merge keeps waiting for the hub's facts
    once a cancel marked it, and ends `cancelled` instead of `failed` once `CONFIRM_SECONDS` passed, with no read and no
    write. Red at b489e9dc: it ended `cancelled` at the next pass, before late facts of a merge could arrive."""
    engine = Engine()
    writer = Counted(written=Written("refused", code="queue_refused"))
    ident = queued(checkpoints, 81, engine)
    run(checkpoints, engine, writer)
    checkpoints.outbox.desk.execute(
        "UPDATE hub.merge_request SET cancel_requested = true, looked_at = NULL WHERE id = %s", ident
    )
    run(checkpoints, engine, writer)
    assert state(checkpoints, ident) == ("queued", executor.MERGE_UNCONFIRMED, 0)
    later(checkpoints, executor.CONFIRM_SECONDS + DUE_AGAIN)
    run(checkpoints, engine, writer)
    assert state(checkpoints, ident) == ("cancelled", "cancelled", 0)
    assert (writer.reads, len(writer.calls)) == ([], 1)


def waiting(checkpoints: Checkpoints, number: int, engine: Engine) -> tuple[str, datetime]:
    """A request for core pull request `number` that waits after a refusal that may hide a merge (the answer to a sent
    enqueue was unclear, `queue_refused`), and the hub's time of the writer's answer."""
    writer = Counted(written=Written("refused", code="queue_refused"))
    ident = queued(checkpoints, number, engine)
    answered = checkpoints.outbox.hub.clock()
    run(checkpoints, engine, writer)
    assert state(checkpoints, ident) == ("queued", executor.MERGE_UNCONFIRMED, 0)
    return ident, answered


def test_after_a_sent_write_with_an_unclear_answer_a_refusal_is_never_recorded(checkpoints: Checkpoints) -> None:
    """Review 1 of #4332 at c75779de: the hub keeps the time it wrote a pull request's facts, not the time GitHub was
    asked, so no read of its facts rules a merge out. After a sent write with an unclear answer the refusal ends
    `failed` with `merge_unconfirmed` after `CONFIRM_SECONDS` whether the open row was read before or after the answer,
    inside and outside the core repositories, or no row is kept; a merge the facts show meanwhile ends it `merged`;
    GitHub's clear refusal with no write sent before is recorded `refused` at once. Red at c75779de: the open row read
    after the answer ended `refused`."""
    engine = Engine()
    desk = checkpoints.outbox.desk
    clear = queued(checkpoints, 90, engine)
    assert run(checkpoints, engine, Counted(written=Written("refused", code="http_422"))) == 1
    assert state(checkpoints, clear) == ("refused", "github_refused", 0)
    stale, answered = waiting(checkpoints, 91, engine)
    desk.execute("UPDATE hub.core_pull SET read_at = %s WHERE number = 91", answered - timedelta(seconds=1))
    fresh, answered = waiting(checkpoints, 92, engine)
    desk.execute("UPDATE hub.core_pull SET read_at = %s WHERE number = 92", answered + timedelta(seconds=1))
    gone, _answered = waiting(checkpoints, 93, engine)
    # the hub keeps no row of pull request 93 any more (the hub's role may not delete it: moved to another number)
    desk.execute("UPDATE hub.core_pull SET number = 9093 WHERE number = 93")
    shown, answered = waiting(checkpoints, 97, engine)
    desk.execute("UPDATE hub.core_pull SET read_at = %s WHERE number = 97", answered + timedelta(seconds=1))
    # the same open rows outside the core repositories: the request's own row of `hub.pull_record_pull`
    task, _session = checkpoints.outbox.session()
    outside: dict[int, str] = {}
    for number, offset in ((94, -1), (95, 1), (96, None)):
        ident, answered = waiting(checkpoints, number, engine)
        desk.execute(  # the hub's own request, as `records.outside_merge` asks for it
            "UPDATE hub.merge_request SET origin = %s, actor_kind = 'hub', actor_id = NULL, grant_id = NULL"
            " WHERE id = %s",
            requests.OUTSIDE,
            ident,
        )
        outside[number] = ident
        if offset is None:
            continue
        desk.execute(
            "INSERT INTO hub.pull_record_pull (id, org_id, wg_id, repo, number, head_sha, task_id, head_at,"
            " created_at, updated_at, state, read_at) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, 'open', %s)",
            uuid7(),
            desk.org,
            desk.wg,
            row_of(checkpoints, ident)[executor.REPO],
            number,
            HEAD,
            task,
            answered,
            answered,
            answered,
            answered + timedelta(seconds=offset),
        )
    # the merge of 97 reaches the hub's facts within the wait, after an open read newer than the answer
    later(checkpoints, DUE_AGAIN)
    merged_in_facts(checkpoints, 97, commit="f" * 40)
    later(checkpoints, executor.CONFIRM_SECONDS)
    writer = Counted()
    for _ in range(9):  # one request of the base per pass
        run(checkpoints, engine, writer)
        later(checkpoints, DUE_AGAIN)
    for ident in (stale, fresh, gone, outside[94], outside[95], outside[96]):
        assert state(checkpoints, ident) == ("failed", executor.MERGE_UNCONFIRMED, 0), ident
    assert (state(checkpoints, shown), merge_sha(checkpoints, shown)) == (("merged", None, 0), "f" * 40)
    assert (writer.reads, writer.calls) == ([], [])  # no read and no write at GitHub


@pytest.fixture
def woken(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The passes of the merge executor an event began (`basewait.moved`)."""
    found: list[str] = []

    def wake(name: str) -> bool:
        found.append(name)
        return True

    monkeypatch.setattr(basewait, "wake", wake)
    return found


@pytest.mark.parametrize("source", ["reader", "mirror"])
def test_a_proof_ends_a_waiting_request_at_once(checkpoints: Checkpoints, woken: list[str], source: str) -> None:
    """Review 2 of #5209 (KONZEPT E-105): the commit of what proves the merge - a change of the reader's row or the
    merge commit the mirror stored - begins the executor's next pass, and that pass ends the request although it looked
    at it a moment ago. The clock moves by a millisecond alone, so no timer helps. Red before: the pass the event began
    left the request out, and the merge commit of a known pull request began none."""
    asked.ASKED.clear()
    engine = Engine()
    ident, _answered = waiting(checkpoints, 98, engine)
    merged_in_facts(checkpoints, 98, commit="e" * 40)
    later(checkpoints, 0.001)
    run(checkpoints, engine, Counted())  # a pass no event began: looked at a moment ago
    assert state(checkpoints, ident) == ("queued", executor.MERGE_UNCONFIRMED, 0)
    woken.clear()
    if source == "reader":
        told.announce(())
    else:
        asked.mirrored([(GITHUB_REPO_ID, 98)])
        mergestore.run_job(checkpoints.outbox.desk.hub.app.state.hub)
    assert woken == [basewait.EXECUTE_JOB]
    later(checkpoints, 0.001)
    writer = Counted()
    assert run(checkpoints, engine, writer) == 1
    assert (state(checkpoints, ident), merge_sha(checkpoints, ident)) == (("merged", None, 0), "e" * 40)
    assert (writer.reads, writer.calls) == ([], [])


@pytest.mark.parametrize("cancelled", [False, True])
def test_a_late_merge_outside_the_core_ends_merged_with_its_commit(
    checkpoints: Checkpoints, woken: list[str], cancelled: bool
) -> None:
    """Review 2 of #5209: a request outside the core repositories waits after a refusal that may hide a merge, with or
    without a cancel. The hub's own read of the pull request shows the merge at the pinned head later and names its
    commit (`outside_read.facts_of`): the request ends `merged` with it, and nothing is read at GitHub. A merge at
    another head proves nothing. Red before: no commit was kept, so it ended `failed` or `cancelled`."""
    engine = Engine()
    ident, answered = waiting(checkpoints, 99, engine)
    desk = checkpoints.outbox.desk
    desk.execute(
        "UPDATE hub.merge_request SET origin = %s, actor_kind = 'hub', actor_id = NULL, grant_id = NULL,"
        " cancel_requested = %s WHERE id = %s",
        requests.OUTSIDE,
        cancelled,
        ident,
    )
    repo = str(row_of(checkpoints, ident)[executor.REPO])
    task, _session = checkpoints.outbox.session()
    desk.execute(
        "INSERT INTO hub.pull_record_pull (id, org_id, wg_id, repo, number, head_sha, task_id, head_at, created_at,"
        " updated_at, state, read_at) VALUES (%s, %s, %s, %s, 99, %s, %s, %s, %s, %s, 'open', %s)",
        uuid7(),
        desk.org,
        desk.wg,
        repo,
        HEAD,
        task,
        answered,
        answered,
        answered,
        answered,
    )
    writer = Counted()
    for head, ends in (("d" * 40, False), (HEAD, True)):
        pull_request = {"id": "PR_1", "isDraft": False, "headRefOid": head, "state": "MERGED"}
        answer = {"repository": {"guard": None, "pullRequest": {**pull_request, "mergeCommit": {"oid": "e" * 40}}}}
        shown, facts = outside_read.facts_of(answer, repo, 99)
        desk.execute("UPDATE hub.pull_record_pull SET state = %s, facts = %s WHERE number = 99", shown, Jsonb(facts))
        woken.clear()
        told.announce(())
        assert woken == [basewait.EXECUTE_JOB]
        later(checkpoints, 30)
        run(checkpoints, engine, writer)
        assert state(checkpoints, ident) == (
            ("merged", None, 0) if ends else ("queued", executor.MERGE_UNCONFIRMED, 0)
        ), head
    assert merge_sha(checkpoints, ident) == "e" * 40
    assert (writer.reads, writer.calls) == ([], [])


def test_one_pass_ends_every_request_of_a_base_whose_merge_is_known(checkpoints: Checkpoints, woken: list[str]) -> None:
    """Follow-up of #5251: two merges become known before one pass, both younger than seven requests of the same base
    that still wait. That pass ends both and none of the seven. Red before: it looked at the six oldest alone, and a
    pass ended one request of a base."""
    engine = Engine()
    idents: list[str] = []
    for number in range(141, 150):
        idents.append(waiting(checkpoints, number, engine)[0])
        later(checkpoints, 0.001)  # the order of the requests is the order of their creation
    for number, commit in ((148, "e" * 40), (149, "f" * 40)):
        merged_in_facts(checkpoints, number, commit=commit)
    told.announce(())
    later(checkpoints, 0.001)
    off = Counted(on=False)
    assert run(checkpoints, engine, off) == 2
    assert [merge_sha(checkpoints, ident) for ident in idents[7:]] == ["e" * 40, "f" * 40]
    assert {state(checkpoints, ident) for ident in idents[:7]} == {("queued", executor.MERGE_UNCONFIRMED, 0)}
    assert (off.reads, off.calls) == ([], [])


def test_a_claim_looks_at_the_waiting_requests_in_short_transactions(
    checkpoints: Checkpoints, woken: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Follow-up of #5291: a base holds more waiting requests than one transaction looks at (`executor.LOOKS`), and only
    the youngest one's merge is known. One claim reaches it over several transactions, each of which holds no more rows
    than its bound, so a cancel waits for a few looks and not for all of them. Red before: one transaction looked at
    every one."""
    monkeypatch.setattr(executor, "LOOKS", 2)
    engine = Engine()
    idents: list[str] = []
    for number in range(161, 166):
        idents.append(waiting(checkpoints, number, engine)[0])
        later(checkpoints, 0.001)
    merged_in_facts(checkpoints, 165, commit="e" * 40)
    told.announce(())
    later(checkpoints, 0.001)
    looked: list[tuple[str, str]] = []
    waits = executor._unconfirmed_waits

    def seen(connection: Any, row: tuple[Any, ...], now: datetime) -> bool:
        [(held,)] = connection.execute("SELECT pg_current_xact_id()::text").fetchall()
        looked.append((held, str(row[executor.ID])))
        return waits(connection, row, now)

    monkeypatch.setattr(executor, "_unconfirmed_waits", seen)
    off = Counted(on=False)
    assert run(checkpoints, engine, off) == 1
    assert merge_sha(checkpoints, idents[-1]) == "e" * 40
    assert [ident for _held, ident in looked] == idents  # each once, the oldest first
    holders = [held for held, _ident in looked]
    assert [holders.count(held) for held in dict.fromkeys(holders)] == [2, 2, 1]


def test_a_proof_right_after_the_first_look_at_the_facts_begins_a_pass(
    checkpoints: Checkpoints, woken: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 2 of #5251: the proof of the merge commits after the executor read the facts and before its request was
    put back to wait. Its event begins the next pass, which ends the request. Red before: no wait was known yet, so the
    event began none and a timer settled the request."""
    basewait.clear()
    engine, known = Engine(), executor._merge_known
    begun: list[list[str]] = []

    def late(connection: Any, row: tuple[Any, ...]) -> tuple[bool | None, str | None]:
        found = known(connection, row)
        if not begun:
            merged_in_facts(checkpoints, 155, commit="e" * 40)
            woken.clear()
            told.announce(())
            begun.append(list(woken))
        return found

    monkeypatch.setattr(executor, "_merge_known", late)
    ident, _answered = waiting(checkpoints, 155, engine)
    assert begun == [[basewait.EXECUTE_JOB]]
    later(checkpoints, 0.001)
    assert run(checkpoints, engine, Counted(on=False)) == 1
    assert (state(checkpoints, ident), merge_sha(checkpoints, ident)) == (("merged", None, 0), "e" * 40)


def test_a_proof_during_the_first_look_of_a_new_process_begins_a_pass(
    checkpoints: Checkpoints, woken: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 2 of #5291: a new process looks at a request the one before it left waiting, and the proof commits right
    after that read. Its event begins the next pass, which ends the request. Red before: the process learned only later
    in the pass that a request waits, so the event began none."""
    engine, off = Engine(), Counted(on=False)
    ident, _answered = waiting(checkpoints, 167, engine)
    later(checkpoints, DUE_AGAIN)
    basewait.forget()
    known, begun = executor._merge_known, list[list[str]]()

    def late(connection: Any, row: tuple[Any, ...]) -> tuple[bool | None, str | None]:
        found = known(connection, row)
        if not begun:
            merged_in_facts(checkpoints, 167, commit="e" * 40)
            woken.clear()
            told.announce(())
            begun.append(list(woken))
        return found

    monkeypatch.setattr(executor, "_merge_known", late)
    assert run(checkpoints, engine, off) == 0
    assert begun == [[basewait.EXECUTE_JOB]]
    later(checkpoints, 0.001)
    assert run(checkpoints, engine, off) == 1
    assert (state(checkpoints, ident), merge_sha(checkpoints, ident)) == (("merged", None, 0), "e" * 40)


@pytest.mark.parametrize("tried", ["lease_expired", "unclear"])
def test_the_proof_of_a_tried_request_begins_a_pass(checkpoints: Checkpoints, woken: list[str], tried: str) -> None:
    """Review 2 of #5291: the only open request has an attempt - its worker stopped, or its write got no clear answer -
    and no writer is available. A pass finds no proof; the merge known later begins the next pass, which ends the
    request. Red before: the pass forgot that a request waits for the proof, and an unclear answer never said so."""
    basewait.clear()
    engine, off = Engine(), Counted(on=False)
    ident = queued(checkpoints, 168, engine)
    if tried == "unclear":
        run(checkpoints, engine, Counted(written=Written("unclear", code="timeout")))
        woken.clear()
        told.announce(())
        assert woken == [basewait.EXECUTE_JOB]
    else:
        checkpoints.outbox.desk.execute(
            "UPDATE hub.merge_request SET attempts = 1, reason = %s WHERE id = %s", tried, ident
        )
    assert run(checkpoints, engine, off) == 0
    assert state(checkpoints, ident) == ("queued", tried, 1)
    woken.clear()
    merged_in_facts(checkpoints, 168, commit="e" * 40)
    told.announce(())
    assert woken == [basewait.EXECUTE_JOB]
    later(checkpoints, 0.001)
    assert run(checkpoints, engine, off) == 1
    assert (state(checkpoints, ident), merge_sha(checkpoints, ident)) == (("merged", None, 1), "e" * 40)
    assert run(checkpoints, engine, off) == 0
    woken.clear()
    told.announce(())
    assert woken == []  # no request waits any more


@pytest.mark.parametrize("cancelled", [False, True])
def test_a_proof_while_the_writer_waits_for_its_answer_ends_merged(
    checkpoints: Checkpoints, woken: list[str], cancelled: bool
) -> None:
    """Follow-up of #5402 (KONZEPT E-105): no request waits, and the first write of one merges the pull request. The
    proof commits and is announced while the writer still waits for GitHub's answer, so its event begins no pass; then
    the answer is unclear. The request ends `merged` in that pass, also where a cancel marked it meanwhile. Red before:
    it went back to wait, and only a timer settled it."""
    basewait.clear()
    engine, told_then = Engine(), list[list[str]]()
    ident = queued(checkpoints, 171, engine)

    def proven() -> None:
        if cancelled:
            checkpoints.outbox.desk.execute("UPDATE hub.merge_request SET cancel_requested = true WHERE id = %s", ident)
        merged_in_facts(checkpoints, 171, commit="e" * 40)
        woken.clear()
        told.announce(())
        told_then.append(list(woken))

    writer = Counted(written=Written("unclear", code="timeout"), during=proven)
    assert run(checkpoints, engine, writer) == 1
    assert told_then == [[]]  # no wait was told yet
    assert (state(checkpoints, ident), merge_sha(checkpoints, ident)) == (("merged", None, 1), "e" * 40)
    assert (len(writer.calls), writer.reads) == (1, [])


def test_a_proof_during_the_answered_read_of_the_last_attempt_ends_merged(checkpoints: Checkpoints) -> None:
    """Follow-up of #5402: GitHub's read at the last attempt shows no merge yet, and the proof commits before the
    request is locked for its end. It ends `merged`. Red before: it ended `failed`, where no later proof reaches it."""

    class Answered(Counted):
        def merged_at(self, request: Pinned) -> str | None:
            merged_in_facts(checkpoints, 172, commit="e" * 40)
            return super().merged_at(request)

    engine, writer = Engine(), Answered()
    ident = queued(checkpoints, 172, engine)
    checkpoints.outbox.desk.execute(
        "UPDATE hub.merge_request SET attempts = %s, reason = 'unclear' WHERE id = %s", executor.MAX_ATTEMPTS, ident
    )
    assert run(checkpoints, engine, writer) == 1
    assert (writer.reads, writer.calls) == ([ident], [])
    assert state(checkpoints, ident) == ("merged", None, executor.MAX_ATTEMPTS)
    assert merge_sha(checkpoints, ident) == "e" * 40


def test_the_first_pass_of_a_process_looks_at_a_request_looked_at_a_moment_ago(checkpoints: Checkpoints) -> None:
    """Follow-up of #5402: the process before this one looked at a request a moment ago and stopped, and the event of
    its proof was lost with it. The first pass ends the request. Red before: it left the request out until the time
    after its last look had passed."""
    engine, off = Engine(), Counted(on=False)
    ident, _answered = waiting(checkpoints, 173, engine)
    merged_in_facts(checkpoints, 173, commit="e" * 40)
    basewait.forget()
    later(checkpoints, 0.001)
    assert run(checkpoints, engine, off) == 1
    assert (state(checkpoints, ident), merge_sha(checkpoints, ident)) == (("merged", None, 0), "e" * 40)


def test_a_proof_before_the_first_pass_reads_the_bases_begins_the_next_one(
    checkpoints: Checkpoints, woken: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Follow-up of #5402: the first pass of a process tells that a request waits before it reads the database, so an
    event from then on begins the next pass. Red before: the wait was told only at the look at a request."""
    engine, off = Engine(), Counted(on=False)
    waiting(checkpoints, 174, engine)
    basewait.forget()
    news, begun = basewait.news, list[list[str]]()

    def late() -> bool:
        found = news()
        woken.clear()
        told.announce(())
        begun.append(list(woken))
        return found

    monkeypatch.setattr(basewait, "news", late)
    run(checkpoints, engine, off)
    assert begun == [[basewait.EXECUTE_JOB]]


def test_a_proof_during_the_failed_read_of_the_last_attempt_ends_merged(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 2 of #5291: the read of GitHub fails at the last attempt, and the proof of the merge commits right before
    the request is locked for its end. It ends `merged`. Red before: the facts were read before that lock, and the
    request ended `failed` with `read_failed`, where no later proof reaches it."""

    class Failing(Counted):
        def merged_at(self, request: Pinned) -> str | None:
            self.reads.append(request.id)
            raise WriterError("http_502")

    engine, writer = Engine(), Failing()
    ident = queued(checkpoints, 169, engine)
    checkpoints.outbox.desk.execute(
        "UPDATE hub.merge_request SET attempts = %s, reason = 'read_failed' WHERE id = %s", executor.MAX_ATTEMPTS, ident
    )
    fresh, proven = executor._fresh, list[str]()

    def late(connection: Any, row: tuple[Any, ...]) -> tuple[Any, ...] | None:
        if not proven:
            merged_in_facts(checkpoints, 169, commit="e" * 40)
            proven.append(str(row[executor.ID]))
        return fresh(connection, row)

    monkeypatch.setattr(executor, "_fresh", late)
    assert run(checkpoints, engine, writer) == 1
    assert (proven, writer.reads, writer.calls) == ([ident], [ident], [])
    assert state(checkpoints, ident) == ("merged", None, executor.MAX_ATTEMPTS)
    assert merge_sha(checkpoints, ident) == "e" * 40


def test_a_pass_that_stops_at_its_bound_begins_the_next_one(
    checkpoints: Checkpoints, woken: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Follow-up of #5251: a base with more settled requests than a pass ends (`PENDING_PER_BASE`) gets the next pass
    at once, without a timer and until none is left."""
    monkeypatch.setattr(executor, "PENDING_PER_BASE", 0)
    engine, off = Engine(), Counted(on=False)
    idents = [waiting(checkpoints, number, engine)[0] for number in (151, 152)]
    for number in (151, 152):
        merged_in_facts(checkpoints, number, commit="e" * 40)
    told.announce(())
    for left in (1, 0):
        woken.clear()
        later(checkpoints, 0.001)
        assert run(checkpoints, engine, off) == 1
        assert [state(checkpoints, ident)[0] for ident in idents].count("queued") == left
        assert woken == [basewait.EXECUTE_JOB]
    woken.clear()
    later(checkpoints, 0.001)
    assert (run(checkpoints, engine, off), woken) == (0, [])


def test_a_cancel_after_an_unclear_answer_is_looked_at_by_the_next_event(
    checkpoints: Checkpoints, woken: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Follow-up of #5251: a write got an unclear answer a moment ago, and a cancel makes its request wait for the
    hub's facts. The wait is told once the cancel is committed and begins a pass, and the pass of the next event ends
    the request. Red before: the wait was told before the commit, and the time of the unclear answer kept that pass
    from looking at it."""
    engine = Engine()
    ident = queued(checkpoints, 153, engine)
    checkpoints.outbox.desk.execute(
        "UPDATE hub.merge_request SET attempts = 1, reason = 'unclear', looked_at = %s WHERE id = %s",
        checkpoints.outbox.hub.clock(),
        ident,
    )
    seen: list[tuple[Any, ...]] = []
    waits = basewait.waits

    def told_now() -> None:
        seen.append(state(checkpoints, ident))  # read on a connection of its own
        waits()

    monkeypatch.setattr(basewait, "waits", told_now)
    cancelled_by_api(checkpoints, ident)
    assert seen == [("queued", executor.MERGE_UNCONFIRMED, 1)]
    assert woken == [basewait.EXECUTE_JOB]
    merged_in_facts(checkpoints, 153, commit="e" * 40)
    told.announce(())
    later(checkpoints, 0.001)
    off = Counted(on=False)
    assert run(checkpoints, engine, off) == 1
    assert (state(checkpoints, ident), merge_sha(checkpoints, ident)) == (("merged", None, 1), "e" * 40)
    assert (off.reads, off.calls) == ([], [])


@pytest.mark.parametrize("proven", [True, False])
def test_a_merge_outside_the_core_ends_a_tried_request_without_a_writer(checkpoints: Checkpoints, proven: bool) -> None:
    """Follow-up of #5251: a request outside the core repositories whose worker stopped went back with an attempt, and
    no writer is available. The hub's own read shows the merge at the pinned head with its commit: it ends `merged`.
    A merge at another head proves nothing, and it waits on. Red before: only the core's rows were read for it."""
    engine = Engine()
    ident = queued(checkpoints, 154, engine)
    desk, now = checkpoints.outbox.desk, checkpoints.outbox.hub.clock()
    desk.execute(
        "UPDATE hub.merge_request SET origin = %s, actor_kind = 'hub', actor_id = NULL, grant_id = NULL,"
        " attempts = 1, reason = 'lease_expired' WHERE id = %s",
        requests.OUTSIDE,
        ident,
    )
    task, _session = checkpoints.outbox.session()
    desk.execute(
        "INSERT INTO hub.pull_record_pull (id, org_id, wg_id, repo, number, head_sha, task_id, head_at, created_at,"
        " updated_at, state, read_at, facts) VALUES (%s, %s, %s, %s, 154, %s, %s, %s, %s, %s, 'merged', %s, %s)",
        uuid7(),
        desk.org,
        desk.wg,
        str(row_of(checkpoints, ident)[executor.REPO]),
        HEAD,
        task,
        now,
        now,
        now,
        now,
        Jsonb({"head_sha": HEAD if proven else "d" * 40, "merge_commit": "e" * 40}),
    )
    off = Counted(on=False)
    assert run(checkpoints, engine, off) == int(proven)
    assert state(checkpoints, ident) == (("merged", None, 1) if proven else ("queued", "lease_expired", 1))
    assert merge_sha(checkpoints, ident) == ("e" * 40 if proven else None)
    assert (off.reads, off.calls) == ([], [])


def test_the_facts_of_a_pull_request_outside_the_core_prove_a_merge_of_its_head_alone(checkpoints: Checkpoints) -> None:
    """A request of `requests.OUTSIDE` is decided by the hub's own read of its row (`hub.pull_record_pull`,
    `executor._OUTSIDE_MERGED_KNOWN`): no facts at all tell nothing (None), so such a request is never recorded
    refused; a merge they show at the pinned head names its commit, one at another head is no merge of this request,
    and one whose commit GitHub did not name proves nothing."""
    engine = Engine()
    ident = queued(checkpoints, 80, engine)
    row = list(row_of(checkpoints, ident))
    row[executor.ORIGIN] = requests.OUTSIDE
    outside = tuple(row)
    desk, pool = checkpoints.outbox.desk, checkpoints.outbox.hub.pool
    with pool.connection() as connection:
        assert executor._merge_known(connection, outside) == (None, None)
        assert executor._merge_known(connection, row_of(checkpoints, ident)) == (False, None)  # the core row: open
    task, _session = checkpoints.outbox.session()
    desk.execute(
        "INSERT INTO hub.pull_record_pull (id, org_id, wg_id, repo, number, head_sha, task_id, head_at, created_at,"
        " updated_at, state) VALUES (%s, %s, %s, %s, 80, %s, %s, now(), now(), now(), 'open')",
        uuid7(),
        desk.org,
        desk.wg,
        outside[executor.REPO],
        HEAD,
        task,
    )
    with pool.connection() as connection:
        assert executor._merge_known(connection, outside) == (False, None)
    named = {"head_sha": HEAD, "merge_commit": "e" * 40}
    for facts, known in (
        (named, (True, "e" * 40)),
        ({"head_sha": HEAD}, (True, None)),
        ({**named, "head_sha": "d" * 40}, (False, None)),
    ):
        desk.execute("UPDATE hub.pull_record_pull SET state = 'merged', facts = %s WHERE number = 80", Jsonb(facts))
        with pool.connection() as connection:
            assert executor._merge_known(connection, outside) == known


def test_the_dequeue_carries_no_fact(checkpoints: Checkpoints) -> None:
    """A dequeue changes no file: the executor reads no fact for it, and the writer takes it out with `merge`."""

    @dataclass
    class Queue(Scoped):
        out: list[bool | None] = field(default_factory=list)

        def dequeue(self, request: Pinned) -> str | None:
            self.out.append(request.workflows)
            return super().dequeue(request)

    engine, writer = Engine(), Queue(answer="enqueued")
    ident = queued(checkpoints, 69, engine)
    kept(checkpoints, 69, {"changes_workflows": True})
    assert run(checkpoints, engine, writer) == 1
    assert state(checkpoints, ident)[:2] == ("queued", "enqueued")
    checkpoints.outbox.desk.execute(
        "UPDATE hub.merge_request SET cancel_requested = true, looked_at = NULL WHERE id = %s", ident
    )
    writer.done = None
    run(checkpoints, engine, writer)
    assert writer.out == [None]  # `pinned` alone: the default, which the writer's dequeue does not read
    assert state(checkpoints, ident)[:2] == ("cancelled", "cancelled")


def crashed(checkpoints: Checkpoints, ident: str) -> None:
    """The hub stopped while it held the request under a claim (`executor._confirmed` never ran to its end): running,
    with a lease that ran out a second ago."""
    hub = checkpoints.outbox.hub
    checkpoints.outbox.desk.execute(
        "UPDATE hub.merge_request SET state = 'running', claim_id = %s, lease_until = %s WHERE id = %s",
        uuid7(),
        hub.clock() - timedelta(seconds=1),
        ident,
    )


def test_a_stop_of_the_hub_while_it_settles_a_wait_keeps_the_wait(checkpoints: Checkpoints) -> None:
    """Review 2 of #4332 at ac68ad7f, finding 1 (the table of ADR-1660 section 4, rows of a stop and a start): the hub
    stops while it holds a request that waits after a refusal that may hide a merge, and starts again with nothing in
    memory. The expiry of the lease keeps the waiting reason and adds no attempt, so the next pass neither reads GitHub
    nor writes again, and the wait still counts from the refusal (`unconfirmed_at`): it ends `failed` 600 seconds after
    it, not after the last stop. Red at ac68ad7f: the expiry set `lease_expired` with an attempt, and the next pass read
    GitHub (`_retried`) and wrote the merge a second time."""
    ident, _answered = waiting(checkpoints, 120, Engine())
    for _ in range(2):  # two stops in a row, each followed by a start with a new writer and a new assessor
        crashed(checkpoints, ident)
        later(checkpoints, DUE_AGAIN)
        writer = Counted()
        run(checkpoints, Engine(), writer)
        assert state(checkpoints, ident) == ("queued", executor.MERGE_UNCONFIRMED, 0)
        assert (writer.reads, writer.calls) == ([], [])
    later(checkpoints, executor.CONFIRM_SECONDS - 3 * DUE_AGAIN)
    run(checkpoints, Engine(), Counted())
    assert state(checkpoints, ident) == ("queued", executor.MERGE_UNCONFIRMED, 0)
    later(checkpoints, 2 * DUE_AGAIN)
    writer = Counted()
    run(checkpoints, Engine(), writer)
    assert state(checkpoints, ident) == ("failed", executor.MERGE_UNCONFIRMED, 0)
    assert (writer.reads, writer.calls) == ([], [])


def test_a_refusal_of_a_check_after_an_unclear_write_never_ends_refused(checkpoints: Checkpoints) -> None:
    """Review 2 of #4332 at ac68ad7f, finding 2, and the scope end of the same class (the table of ADR-1660 section 4,
    first row): the write timed out, GitHub merged it, and the synchronizer recorded the merge before the retry, whose
    read of GitHub still says open. The hub's facts already prove the merge: the request ends `merged` with their
    commit at once, without a second write, without a read of GitHub (`_settle_tried`, follow-up of #4452) and without
    a wait a cancel could end (Review 2 of #4418 at fb803c50, finding 1). A retry whose read is
    refused outside the known scope (`not_found`) waits for the facts and ends `failed` after the wait, never `refused`.
    Red at ac68ad7f: both ended `refused` (`not_open`, `not_found`)."""
    engine, writer = Engine(), Counted(answer="unclear")
    ident = queued(checkpoints, 121, engine)
    run(checkpoints, engine, writer)
    assert state(checkpoints, ident) == ("queued", "unclear", 1)
    merged_in_facts(checkpoints, 121, commit="e" * 40)  # the synchronizer's facts; GitHub's read says not yet
    run(checkpoints, engine, writer)
    assert (state(checkpoints, ident), merge_sha(checkpoints, ident)) == (("merged", None, 1), "e" * 40)
    # the facts settle the tried request before any claim reads GitHub (`_settle_tried`, follow-up of #4452): one write
    assert (writer.reads, len(writer.calls)) == ([], 1)
    # outside the known scope after an unclear write
    outside = Counted(answer="unclear")
    scoped_out = queued(checkpoints, 122, engine)
    run(checkpoints, engine, outside)
    assert state(checkpoints, scoped_out) == ("queued", "unclear", 1)

    def refused_scope(request: Pinned) -> str | None:
        raise WriterError(SCOPE_REFUSED)

    outside.merged_at = refused_scope  # type: ignore[method-assign]
    later(checkpoints, executor.RECHECK_SECONDS + 1)
    run(checkpoints, engine, outside)
    assert state(checkpoints, scoped_out) == ("queued", executor.MERGE_UNCONFIRMED, 1)
    later(checkpoints, executor.CONFIRM_SECONDS + DUE_AGAIN)
    run(checkpoints, engine, outside)
    assert state(checkpoints, scoped_out) == ("failed", executor.MERGE_UNCONFIRMED, 1)
    assert len(outside.calls) == 1


def test_a_merge_the_facts_prove_before_queue_refused_ends_merged_despite_a_cancel(checkpoints: Checkpoints) -> None:
    """Review 2 of #4418 at fb803c50, finding 1: GitHub merged the pinned head out of its merge queue, the hub's facts
    (the reader's row and the mirror's merge commit) are both there and a cancel arrives, all before the writer answers
    `queue_refused`. The one rule (`_unsettled_end`) reads the facts first: the request ends `merged` with their commit,
    never `cancelled`, and without the cancel it never goes back to the queue, where a cancel would end it at once
    (`requests.cancel`). Red at fb803c50: `cancelled` without a merge commit, and `merge_unconfirmed` without the
    cancel."""
    engine, desk = Engine(), checkpoints.outbox.desk
    ident = queued(checkpoints, 124, engine)

    def published() -> None:  # while the writer still waits for GitHub's answer
        merged_in_facts(checkpoints, 124, commit="e" * 40)
        desk.execute("UPDATE hub.merge_request SET cancel_requested = true WHERE id = %s", ident)

    writer = Counted(written=Written("refused", code="queue_refused"), during=published)
    run(checkpoints, engine, writer)
    assert (state(checkpoints, ident), merge_sha(checkpoints, ident)) == (("merged", None, 0), "e" * 40)
    assert (writer.reads, len(writer.calls)) == ([], 1)  # no read of GitHub, one write
    other = queued(checkpoints, 125, engine)
    quiet = Counted(
        written=Written("refused", code="queue_refused"), during=lambda: merged_in_facts(checkpoints, 125, "f" * 40)
    )
    run(checkpoints, engine, quiet)
    assert (state(checkpoints, other), merge_sha(checkpoints, other)) == (("merged", None, 0), "f" * 40)


def test_facts_gone_between_the_claim_and_its_read_keep_the_wait(checkpoints: Checkpoints) -> None:
    """Review 2 of #4332 at ac68ad7f, finding 3 (the table of ADR-1660 section 4): the hub's facts show the merge, so
    the request is claimed before its wait ran out; the repository's coordination ends before the claim reads them
    again. The request waits on rather than ending `failed` early. Then it is claimed on the facts again and the hub
    stops before the read: after the lease and a start it ends `merged` by the facts, with no read and no write at
    GitHub. Red at ac68ad7f: the second read found no facts and ended the request `failed` within its first seconds."""
    engine = Engine()
    ident, _answered = waiting(checkpoints, 123, engine)
    merged_in_facts(checkpoints, 123, commit="e" * 40)
    later(checkpoints, DUE_AGAIN)
    hub, desk = checkpoints.outbox.hub, checkpoints.outbox.desk
    org = UUID(str(desk.org))
    claimed = executor._claim(hub.pool, hub.clock(), org, "dfxswiss/agent", "develop")
    assert claimed is not None
    assert str(claimed[executor.ID]) == ident
    desk.execute("UPDATE hub.core_repo SET coordinated = false WHERE id = %s", repo_id(checkpoints))
    writer = Counted()
    assert executor._run(hub.pool, hub.clock, claimed, engine, writer) == executor.MERGE_UNCONFIRMED
    assert state(checkpoints, ident) == ("queued", executor.MERGE_UNCONFIRMED, 0)
    desk.execute("UPDATE hub.core_repo SET coordinated = true WHERE id = %s", repo_id(checkpoints))
    later(checkpoints, DUE_AGAIN)
    assert executor._claim(hub.pool, hub.clock(), org, "dfxswiss/agent", "develop") is not None
    later(checkpoints, executor.LEASE_SECONDS + 1)  # the hub stopped before it read the facts again
    run(checkpoints, Engine(), writer)
    assert (state(checkpoints, ident), merge_sha(checkpoints, ident)) == (("merged", None, 0), "e" * 40)
    assert (writer.reads, writer.calls) == ([], [])


def details(checkpoints: Checkpoints, ident: str) -> list[dict[str, Any]]:
    """The audit details of request `ident`, each checked against the contract (`audit_rows`)."""
    return [row[3] for row in audit_rows(checkpoints.outbox.desk, requests.AUDIT) if str(row[2]) == ident]


def test_facts_gone_after_a_proven_merge_begin_the_wait_with_its_reason(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 1 of #4428 at 02b3ad7a, finding 2: the hub's facts prove the merge when GitHub's refusal comes
    (`PROVEN`), and the repository's coordination ends before `_confirmed` reads them again. The request waits `queued`
    with its waiting reason - `merge_unconfirmed`, or `merge_unconfirmed_workflows` for the refusal for `workflows` -,
    audited `requeued` with what GitHub said, and ends `merged` by the facts later, with no further read and no second
    write at GitHub. Red at 02b3ad7a: `PROVEN` wrote nothing, so the request went back with its old reason (none),
    unaudited."""
    engine, desk = Engine(), checkpoints.outbox.desk
    original = executor._confirmed

    def gone(pool: Any, clock: Any, row: tuple[Any, ...], **kwargs: Any) -> str:  # coordination ends right before
        desk.execute("UPDATE hub.core_repo SET coordinated = false WHERE id = %s", repo_id(checkpoints))
        return original(pool, clock, row, **kwargs)

    monkeypatch.setattr(executor, "_confirmed", gone)
    ident = queued(checkpoints, 126, engine)
    writer = Counted(
        written=Written("refused", code="queue_refused", status=422, cause="queue"),
        during=lambda: merged_in_facts(checkpoints, 126, commit="e" * 40),
    )
    run(checkpoints, engine, writer)
    assert state(checkpoints, ident) == ("queued", executor.MERGE_UNCONFIRMED, 0)
    last = details(checkpoints, ident)[-1]
    told = ("requeued", executor.MERGE_UNCONFIRMED, 422, "queue")
    assert (last["event"], last["reason"], last["github_status"], last["github_cause"]) == told
    # the refusal for `workflows` after an earlier write keeps its own waiting reason
    desk.execute("UPDATE hub.core_repo SET coordinated = true WHERE id = %s", repo_id(checkpoints))
    lacking = Counted(
        written=Written("refused", code=policy.WORKFLOWS_REFUSED, status=403, cause="workflows"),
        during=lambda: merged_in_facts(checkpoints, 127, commit="f" * 40),
    )
    other = queued(checkpoints, 127, engine)
    desk.execute("UPDATE hub.merge_request SET attempts = 1 WHERE id = %s", other)
    run(checkpoints, engine, lacking)
    assert state(checkpoints, other) == ("queued", executor.UNCONFIRMED[policy.WORKFLOWS_REFUSED], 1)
    assert details(checkpoints, other)[-1]["github_cause"] == "workflows"
    monkeypatch.setattr(executor, "_confirmed", original)
    desk.execute("UPDATE hub.core_repo SET coordinated = true WHERE id = %s", repo_id(checkpoints))
    for _ in range(2):  # one request of the base per pass
        later(checkpoints, DUE_AGAIN)
        run(checkpoints, engine, writer)
    assert (state(checkpoints, ident), merge_sha(checkpoints, ident)) == (("merged", None, 0), "e" * 40)
    assert (state(checkpoints, other), merge_sha(checkpoints, other)) == (("merged", None, 1), "f" * 40)
    # only the read before the further write of 127 (`executor._retried`), one write each
    assert (writer.reads, len(writer.calls), lacking.reads, len(lacking.calls)) == ([], 1, [other], 1)


def test_a_lease_that_runs_out_after_a_proven_merge_keeps_the_wait(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 1 of #4428 at 02b3ad7a, finding 2: the hub stops between `PROVEN` and `_confirmed`, still holding the
    claim. The expiry of the lease keeps the waiting reason written with `PROVEN` and adds no attempt (`_EXPIRED`,
    audited `lease_expired` with `merge_unconfirmed`), so the next claim ends the request `merged` by the facts, with
    no read and no second write at GitHub. What GitHub said lives in memory only and is lost with the stop. Red at
    02b3ad7a: the expiry set `lease_expired` with an attempt, and the next pass read GitHub (`_retried`)."""
    engine = Engine()
    original = executor._confirmed

    def stopped(pool: Any, clock: Any, row: tuple[Any, ...], **kwargs: Any) -> str:  # the hub stops right before
        return "lost"

    monkeypatch.setattr(executor, "_confirmed", stopped)
    ident = queued(checkpoints, 128, engine)
    writer = Counted(
        written=Written("refused", code="queue_refused"), during=lambda: merged_in_facts(checkpoints, 128, "e" * 40)
    )
    run(checkpoints, engine, writer)
    assert state(checkpoints, ident) == ("running", executor.MERGE_UNCONFIRMED, 0)
    monkeypatch.setattr(executor, "_confirmed", original)
    later(checkpoints, executor.LEASE_SECONDS + 1)
    for _ in range(2):  # the expiry, then the claim on the facts
        run(checkpoints, Engine(), writer)
        later(checkpoints, DUE_AGAIN)
    assert (state(checkpoints, ident), merge_sha(checkpoints, ident)) == (("merged", None, 0), "e" * 40)
    assert (writer.reads, len(writer.calls)) == ([], 1)
    expired = [row for row in details(checkpoints, ident) if row["event"] == "lease_expired"]
    assert [row["reason"] for row in expired] == [executor.MERGE_UNCONFIRMED]


def test_a_merge_the_facts_prove_at_githubs_refusal_keeps_what_github_said(checkpoints: Checkpoints) -> None:
    """Follow-up of #4428 (Review 2, `executor._confirmed`): GitHub refuses (`queue_refused`) while the hub's facts
    already prove the merge; the request ends `merged` at once, and its `merged` row keeps GitHub's status and class.
    Red before: the row of `_merged` carried neither."""
    engine = Engine()
    ident = queued(checkpoints, 131, engine)
    writer = Counted(
        written=Written("refused", code="queue_refused", status=200, cause="queue"),
        during=lambda: merged_in_facts(checkpoints, 131, commit="e" * 40),
    )
    run(checkpoints, engine, writer)
    assert (state(checkpoints, ident), merge_sha(checkpoints, ident)) == (("merged", None, 0), "e" * 40)
    last = details(checkpoints, ident)[-1]
    assert (last["event"], last["github_status"], last["github_cause"]) == ("merged", 200, "queue")


def test_an_enqueue_github_refused_after_it_was_sent_keeps_its_status_and_class(checkpoints: Checkpoints) -> None:
    """Follow-up of #4428 (Review 2, `github_writer._send`): the enqueue mutation was answered `403` (no rate limit),
    which the writer keeps unclear (`enqueued`, code `unclear`): the request waits in the merge queue as before, without
    an attempt, and its `requeued` row keeps GitHub's status and class. Red before: the row carried neither."""
    engine = Engine()
    ident = queued(checkpoints, 132, engine)
    writer = Counted(written=Written("enqueued", code="unclear", status=403, cause="forbidden"))
    run(checkpoints, engine, writer)
    assert state(checkpoints, ident) == ("queued", "enqueued", 0)
    last = details(checkpoints, ident)[-1]
    assert (last["event"], last["github_status"], last["github_cause"]) == ("requeued", 403, "forbidden")


def cancelled_by_api(checkpoints: Checkpoints, *idents: str) -> None:
    """The scene's writer cancels each request of `idents` that waits for the hub's facts: only marked, answered
    `queued` with its waiting reason and the mark (`requests.cancel`)."""
    browser = checkpoints.scene.writer.browser
    for ident in idents:
        status, body = error(browser.post(f"{requests_path(checkpoints)}/{ident}/cancel", json={}))
        marked = (status, body["state"], body["reason"], body["cancel_requested"])
        assert marked == (200, "queued", executor.MERGE_UNCONFIRMED, True)


def test_a_cancel_of_a_request_that_waits_for_the_facts_lets_the_facts_decide_first(checkpoints: Checkpoints) -> None:
    """Follow-up of #4428 (Review 1, `requests.cancel`) and Review 1 of #4445: a request that waits after a refusal
    that may hide a merge is only marked `cancel_requested` by a cancel, answered `queued` with the mark; a repeated
    cancel writes nothing. It keeps waiting for the hub's facts: where they arrive after the first pass (a delivery 30
    seconds late) it ends `merged` with their commit; without them it ends `cancelled` once `CONFIRM_SECONDS` passed,
    not one pass earlier - never a read or a write at GitHub. Meanwhile a new request for its pull request is refused
    `duplicate`, and accepted once it ended. Red at b489e9dc: the next pass ended both `cancelled`."""
    engine = Engine()
    merging, _answered = waiting(checkpoints, 129, engine)
    stopped, _answered = waiting(checkpoints, 130, engine)
    cancelled_by_api(checkpoints, merging, stopped)
    browser = checkpoints.scene.writer.browser
    rows = len(details(checkpoints, merging))
    status, again = error(browser.post(f"{requests_path(checkpoints)}/{merging}/cancel", json={}))
    assert (status, again["state"], again["cancel_requested"]) == (200, "queued", True)
    assert len(details(checkpoints, merging)) == rows  # settled: no write, no row (`requests._settled`)
    writer = Counted()
    for _ in range(3):  # the facts lag: every pass looks, none ends either request
        run(checkpoints, engine, writer)
        later(checkpoints, 10)
    assert state(checkpoints, merging) == state(checkpoints, stopped) == ("queued", executor.MERGE_UNCONFIRMED, 0)
    status, body = ask(checkpoints, checkpoints.scene.writer, 130)
    assert (status, "duplicate" in str(body)) == (409, True)  # the stopped request still holds its pull request
    merged_in_facts(checkpoints, 129, commit="e" * 40)
    later(checkpoints, DUE_AGAIN)
    run(checkpoints, engine, writer)
    assert (state(checkpoints, merging), merge_sha(checkpoints, merging)) == (("merged", None, 0), "e" * 40)
    later(checkpoints, executor.CONFIRM_SECONDS - 30 - 2 * DUE_AGAIN)  # just before the end of its wait
    run(checkpoints, engine, writer)
    assert state(checkpoints, stopped) == ("queued", executor.MERGE_UNCONFIRMED, 0)
    later(checkpoints, 2 * DUE_AGAIN)
    run(checkpoints, engine, writer)
    assert state(checkpoints, stopped) == ("cancelled", "cancelled", 0)
    assert (writer.reads, writer.calls) == ([], [])
    assert ask(checkpoints, checkpoints.scene.writer, 130)[0] == 200


def test_a_stopped_request_is_settled_behind_a_freeze_and_without_a_writer(checkpoints: Checkpoints) -> None:
    """Review 1 of #4445: a request a cancel stopped while it waits for the hub's facts never writes to GitHub, so
    neither a freeze of its organization nor a missing writer holds it (`executor.WAITING`, `_settle_waiting`): it ends
    `merged` by the facts or `cancelled` at the end of its wait, and a new request for its pull request is accepted
    afterwards. The freeze and the missing writer still hold every other request: no claim, no write, no change. Red at
    b489e9dc: both kept the stopped request live, refusing a new request `duplicate`."""
    engine = Engine()
    desk = checkpoints.outbox.desk
    merging, _answered = waiting(checkpoints, 134, engine)
    stopped, _answered = waiting(checkpoints, 135, engine)
    other = queued(checkpoints, 133, engine)  # an ordinary request of the same base, never written while held
    cancelled_by_api(checkpoints, merging, stopped)
    held = state(checkpoints, other)
    assert held[0] == "queued"
    # without a writer: the facts of 134 end it `merged`, the ordinary request stays as it is
    off = Counted(on=False)
    merged_in_facts(checkpoints, 134, commit="e" * 40)
    later(checkpoints, DUE_AGAIN)
    assert run(checkpoints, engine, off) == 1
    assert (state(checkpoints, merging), merge_sha(checkpoints, merging)) == (("merged", None, 0), "e" * 40)
    # behind a freeze, with a writer: 135 ends `cancelled` at the end of its wait, nothing else moves
    desk.execute(
        "INSERT INTO hub.merge_freeze (org_id, frozen, set_by, set_at) VALUES (%s, true, %s, now())",
        desk.org,
        checkpoints.scene.admin.id,
    )
    writer = Counted()
    later(checkpoints, executor.CONFIRM_SECONDS + DUE_AGAIN)
    run(checkpoints, engine, writer)
    assert state(checkpoints, stopped) == ("cancelled", "cancelled", 0)
    assert state(checkpoints, other) == held
    assert (off.reads, off.calls, writer.reads, writer.calls) == ([], [], [], [])
    desk.execute("UPDATE hub.merge_freeze SET frozen = false WHERE org_id = %s", desk.org)
    assert ask(checkpoints, checkpoints.scene.writer, 135)[0] == 200


def test_a_stopped_request_the_hub_stopped_holding_is_settled_without_a_writer(checkpoints: Checkpoints) -> None:
    """Review 1 of #4445 at ef785eed: the hub stops during `_confirmed` of a request a cancel stopped while the writer
    is off, so it stays `running` with a lease that runs out. Without a writer the pass still returns it to the queue
    with its waiting reason and no attempt (`_EXPIRED`, audited `lease_expired`) and settles it and the other stopped
    request of its base by the hub's facts (`_settle_waiting`). Red at ef785eed: it stayed `running` and held its
    base."""
    engine = Engine()
    held, _answered = waiting(checkpoints, 136, engine)
    other, _answered = waiting(checkpoints, 137, engine)
    cancelled_by_api(checkpoints, held, other)
    crashed(checkpoints, held)
    merged_in_facts(checkpoints, 136, commit="e" * 40)
    merged_in_facts(checkpoints, 137, commit="f" * 40)
    off = Counted(on=False)
    for _ in range(2):  # the expiry and the first claim of the base, then its other stopped request
        later(checkpoints, DUE_AGAIN)
        run(checkpoints, engine, off)
    assert (state(checkpoints, held), merge_sha(checkpoints, held)) == (("merged", None, 0), "e" * 40)
    assert (state(checkpoints, other), merge_sha(checkpoints, other)) == (("merged", None, 0), "f" * 40)
    expired = [row for row in details(checkpoints, held) if row["event"] == "lease_expired"]
    assert [row["reason"] for row in expired] == [executor.MERGE_UNCONFIRMED]
    assert (off.reads, off.calls) == ([], [])
