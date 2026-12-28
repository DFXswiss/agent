"""ADR-1759 section 3: the executor hands the writer the kept fact whether exactly the pinned head changes a file below
`.github/workflows/` (`executor.scoped`), for a pull request of the core repositories and one outside them alike, so
the writer asks for `merge.workflows` exactly then; facts of another head, none at all or an older build without the
fact count as a change. A merge refused for the missing permission `workflows` ends `refused` with that reason at once,
never put back without end."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from psycopg.types.json import Jsonb

from agent_hub.crypto.ids import uuid7
from agent_hub.merging import executor, policy, requests
from agent_hub.merging.policy import Pinned, Written
from tests.platform.hub.contexts.support import Checkpoints
from tests.platform.hub.merging.support import HEAD, Engine, Writer, ask, grant, pull, repo_id


@dataclass
class Scoped(Writer):
    """The fake writer, recording the fact `workflows` of each write and dequeue, and answering `written` when set."""

    workflows: list[bool] = field(default_factory=list)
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


def kept(checkpoints: Checkpoints, number: int, facts: dict[str, Any], head: str = HEAD) -> None:
    """The hub's kept facts of pull request `number`, built at `head`."""
    desk = checkpoints.outbox.desk
    desk.execute(
        "INSERT INTO hub.core_pull_facts (repo_id, number, org_id, head_sha, base_ref, facts, checks_read, built_at,"
        " source_read_at) VALUES (%s, %s, %s, %s, 'develop', %s, true, now(), now())",
        repo_id(checkpoints),
        number,
        desk.org,
        head,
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


def test_facts_that_do_not_rule_a_workflow_file_out_count_as_a_change(checkpoints: Checkpoints) -> None:
    """No kept facts, facts of another head, and a build from before the fact (no key): the writer asks for
    `merge.workflows` - an unknown file list never gets the smaller token."""
    engine = Engine()
    for number, facts, head in ((63, None, HEAD), (64, {"changes_workflows": False}, "d" * 40), (65, {}, HEAD)):
        writer = Scoped()
        ident = queued(checkpoints, number, engine)
        if facts is not None:
            kept(checkpoints, number, facts, head)
        assert run(checkpoints, engine, writer) == 1
        assert state(checkpoints, ident)[:2] == ("merged", None)
        assert writer.workflows == [True], number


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
    assert executor.scoped(pool, outside).workflows is True  # no build kept yet
    for facts, head, expected in (
        ({"changes_workflows": False}, HEAD, False),
        ({"changes_workflows": True}, HEAD, True),
        ({"changes_workflows": False}, "d" * 40, True),  # the build of another head
    ):
        desk.execute(
            "UPDATE hub.pull_record_pull SET merge_head = %s, merge_base = %s, merge_facts = %s WHERE id = %s",
            head,
            "develop",
            Jsonb(facts),
            pull_id,
        )
        assert executor.scoped(pool, outside).workflows is expected
    # a core row of the same number says nothing about the request outside, and the reverse
    kept(checkpoints, 66, {"changes_workflows": False})
    assert executor.scoped(pool, row_of(checkpoints, ident)).workflows is False


def test_a_refusal_for_the_missing_workflows_permission_ends_the_request_by_name(checkpoints: Checkpoints) -> None:
    """GitHub's refusal, or a `merge.workflows` the installation does not grant: `refused` with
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


def test_the_dequeue_carries_the_fact_of_the_pinned_head(checkpoints: Checkpoints) -> None:
    """A request in the merge queue whose check fails is taken out with the permissions of its enqueue."""

    @dataclass
    class Queue(Scoped):
        out: list[bool] = field(default_factory=list)

        def dequeue(self, request: Pinned) -> bool:
            self.out.append(request.workflows)
            return super().dequeue(request)

    engine, writer = Engine(), Queue(answer="enqueued")
    ident = queued(checkpoints, 69, engine)
    kept(checkpoints, 69, {"changes_workflows": False})
    assert run(checkpoints, engine, writer) == 1
    assert state(checkpoints, ident)[:2] == ("queued", "enqueued")
    checkpoints.outbox.desk.execute(
        "UPDATE hub.merge_request SET cancel_requested = true, looked_at = NULL WHERE id = %s", ident
    )
    writer.done = None
    run(checkpoints, engine, writer)
    assert writer.out == [False]
    assert state(checkpoints, ident)[:2] == ("cancelled", "cancelled")
