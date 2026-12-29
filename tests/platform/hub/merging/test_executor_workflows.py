"""ADR-1759 section 3: the executor hands the writer the kept fact whether exactly the pinned head changes a file below
`.github/workflows/` (`executor.scoped`), for a pull request of the core repositories and one outside them alike, in
three states: yes, no, and not known (facts of another head or base, none at all, a cut or unread file list, or an
older build without the fact). A merge refused for the missing permission `workflows` ends `refused` with that
reason at once, never put back without end; a dequeue changes no file and carries no fact."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from psycopg.types.json import Jsonb

from agent_hub.crypto.ids import uuid7
from agent_hub.merging import executor, policy, requests
from agent_hub.merging.github_writer import WriterError
from agent_hub.merging.policy import Pinned, Written
from tests.platform.hub.contexts.support import Checkpoints
from tests.platform.hub.merging.support import HEAD, Engine, Writer, ask, grant, pull, repo_id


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
    """The hub's kept facts of pull request `number`, built at `head` against `base`."""
    desk = checkpoints.outbox.desk
    desk.execute(
        "INSERT INTO hub.core_pull_facts (repo_id, number, org_id, head_sha, base_ref, facts, checks_read, built_at,"
        " source_read_at) VALUES (%s, %s, %s, %s, %s, %s, true, now(), now())",
        repo_id(checkpoints),
        number,
        desk.org,
        head,
        base,
        Jsonb(facts),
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


def test_a_refusal_of_a_pull_request_github_merged_meanwhile_ends_merged_on_the_first_attempt(
    checkpoints: Checkpoints,
) -> None:
    """Review 2 of #4187 at 0e71c55e, finding 2: the enqueue answered a queue entry beside a workflow error, GitHub
    merged the entry before the writer's settling read, which found no entry (`queue_refused`). The executor reads the
    merge state before it records any refusal, on the first attempt too: `merged`, never `github_refused`. A read that
    fails records no refusal either: unclear, one attempt, read again before any write. Red at 0e71c55e: the read came
    only after an earlier attempt."""
    engine = Engine()
    writer = Scoped(written=Written("refused", code="queue_refused"), done="c" * 40)
    ident = queued(checkpoints, 74, engine)
    assert run(checkpoints, engine, writer) == 1
    assert state(checkpoints, ident) == ("merged", None, 0)
    lacking = Scoped(written=Written("refused", code=policy.WORKFLOWS_REFUSED), done="c" * 40)
    ident = queued(checkpoints, 75, engine)
    assert run(checkpoints, engine, lacking) == 1
    assert state(checkpoints, ident) == ("merged", None, 0)

    @dataclass
    class Unread(Scoped):
        def merged_at(self, request: Pinned) -> str | None:
            raise WriterError("http_502")

    unread = Unread(written=Written("refused", code="queue_refused"))
    ident = queued(checkpoints, 76, engine)
    assert run(checkpoints, engine, unread) == 1
    assert state(checkpoints, ident) == ("queued", "unclear", 1)


def test_the_dequeue_carries_no_fact(checkpoints: Checkpoints) -> None:
    """A dequeue changes no file: the executor reads no fact for it, and the writer takes it out with `merge`."""

    @dataclass
    class Queue(Scoped):
        out: list[bool | None] = field(default_factory=list)

        def dequeue(self, request: Pinned) -> bool:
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
