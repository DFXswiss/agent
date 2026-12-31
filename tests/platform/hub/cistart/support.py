"""Helpers of the starts of checks: a pull request the hub's reader keeps, linked to a task of the scene's
workgroup, with a defect-free Review 1 of its head; the routes."""

from __future__ import annotations

from typing import Any

import psycopg

from agent_hub.pulls import leftovers
from tests.platform.hub.cistart.test_routes_timing import VOLUME
from tests.platform.hub.contexts.support import Checkpoints, error
from tests.platform.hub.merging.support import HEAD, pull, repo_id, set_pull
from tests.platform.hub.orgs.support import new_id
from tests.platform.hub.pulls.routes.test_pulls_read_timing import V7

REPO = "DFXswiss/agent"
"""The scene's kept repository, in another case: the hub stores it in lower case."""
DEVICE = "/v1/device/ci-starts"


def starts_path(checkpoints: Checkpoints) -> str:
    return f"/v1/workgroups/{checkpoints.scene.wg}/ci-starts"


REVIEW_ROW = (
    "INSERT INTO hub.core_review (id, org_id, repo_id, number, comment_id, record_id, run, head_sha, result, defects,"
    " author, at, read_at) SELECT gen_random_uuid(), p.org_id, p.repo_id, p.number, %s, %s, 1, %s, %s, %s, 'dev-one',"
    " now(), now() FROM hub.core_pull p WHERE p.repo_id = %s AND p.number = %s"
)
RECORD_ROW = (
    "INSERT INTO hub.pull_record (id, org_id, wg_id, repo_id, number, kind, head_sha, session_id, task_id, at, run,"
    " passes, models, blockers, todos, hints) SELECT gen_random_uuid(), p.org_id, gen_random_uuid(), p.repo_id,"
    " p.number, 'review', %s, gen_random_uuid(), gen_random_uuid(), now(), 1, 1, ARRAY['model-one'], %s, 0, 0"
    " FROM hub.core_pull p WHERE p.repo_id = %s AND p.number = %s RETURNING id"
)
_comments = [900]
"""The comment ID of the next review comment row (`review_row`), unique in the test's database."""


def review_row(
    checkpoints: Checkpoints, number: int, *, head: str = HEAD, result: str = "no_defect", record: bool = True
) -> None:
    """A Review 1 row of `head` of pull request `number` as the hub keeps it: of a review record (`record`, the source
    that counts while `records_decide` is on, as in the test hub) or of a review comment (the source that counts while
    it is off, `agent_hub.pulls.review_source`)."""
    desk = checkpoints.outbox.desk
    repo = repo_id(checkpoints)
    defects = 0 if result == "no_defect" else 2
    record_id, comment = None, None
    if record:
        record_id = desk.rows(RECORD_ROW, head, defects, repo, number)[0][0]
    else:
        _comments[0] += 1
        comment = _comments[0]
    desk.execute(REVIEW_ROW, comment, record_id, head, result, defects, repo, number)


def reviewed(checkpoints: Checkpoints, number: int, *, head: str = HEAD) -> str:
    """Pull request `number` open at `head` with a defect-free Review 1 of that head, of a review record (`review_row`);
    the linked task."""
    task = pull(checkpoints, number, head=head)
    review_row(checkpoints, number, head=head)
    set_pull(checkpoints, number, review1_result="no_defect", review1_head_sha=head, review1_count=1)
    return task


def release(
    checkpoints: Checkpoints,
    number: int,
    head: str,
    base: str,
    *,
    fork: bool | None,
    branch: str | None,
    task: str | None = None,
) -> None:
    """Pull request `number` from the branch `head` into `base` at `HEAD`, without a review, as the reader keeps it;
    with what proves whose branch it is: `fork` of its facts (None: no facts) and the commit the repository's own
    branch `head` stands at (None: no such branch); linked to `task` (None: a new one of the scene)."""
    desk = checkpoints.outbox.desk
    pull(checkpoints, number, task=task, base=base)
    set_pull(checkpoints, number, head=head, release=head in ("develop", "staging"))
    repo = repo_id(checkpoints)
    if branch is not None:
        desk.execute(
            "INSERT INTO hub.core_branch (id, org_id, repo_id, name, listed_at, head_sha)"
            " VALUES (gen_random_uuid(), %s, %s, %s, now(), %s)",
            str(desk.org),
            repo,
            head,
            branch,
        )
    if fork is not None:
        desk.execute(
            "INSERT INTO hub.core_pull_facts (repo_id, number, org_id, head_sha, base_ref, facts, checks_read,"
            " built_at, source_read_at) SELECT p.repo_id, p.number, p.org_id, p.head_sha, p.base,"
            " jsonb_build_object('fork', %s::boolean), true, now(), now() FROM hub.core_pull p"
            " WHERE p.repo_id = %s AND p.number = %s",
            fork,
            repo,
            number,
        )


def heavy_facts(checkpoints: Checkpoints, number: int, *, head: str = HEAD) -> None:
    """The kept facts of pull request `number` built at `head`, which name `agent/coverage` heavy."""
    checkpoints.outbox.desk.execute(
        "INSERT INTO hub.core_pull_facts (repo_id, number, org_id, head_sha, base_ref, facts, checks_read,"
        " built_at, source_read_at) SELECT p.repo_id, p.number, p.org_id, %s, p.base,"
        " jsonb_build_object(%s::text, ARRAY['agent/coverage']), true, now(), now() FROM hub.core_pull p"
        " WHERE p.repo_id = %s AND p.number = %s",
        head,
        leftovers.KEY,
        repo_id(checkpoints),
        number,
    )


def unled(checkpoints: Checkpoints, number: int, *, like: int) -> None:
    """Pull request `number` as the reader keeps `like`, linked to no task."""
    checkpoints.outbox.desk.execute(
        "INSERT INTO hub.core_pull (id, org_id, repo_id, number, title, author, draft, state, base, head, head_sha,"
        " created_at, updated_at, class, counted, merge_ready, release, read_at, written_by) SELECT %s, org_id,"
        " repo_id, %s, title, author, draft, state, base, head, head_sha, created_at, updated_at, class, counted,"
        " merge_ready, release, read_at, written_by FROM hub.core_pull WHERE repo_id = %s AND number = %s",
        new_id(),
        number,
        repo_id(checkpoints),
        like,
    )


def ask(checkpoints: Checkpoints, actor: Any, number: int, *, checked: bool = True, **extra: Any) -> tuple[int, Any]:
    """`POST .../ci-starts` by `actor` (an actor of the scene or an agent client) for the check `unit` of the head
    `HEAD`; `checked` false: a body out of form, whose refusal is the hub's to give (no check against the contract)."""
    checkpoints.outbox.hub.clock.advance(1)  # no two signed requests carry the same time
    body = {"repo": REPO, "number": number, "head_sha": HEAD, "checks": ["unit"], **extra}
    client = getattr(actor, "browser", actor)
    return error(client.post(starts_path(checkpoints), json=body, extensions={"contract": checked}))


def listed(checkpoints: Checkpoints, actor: Any, number: int, *, checked: bool = True, **query: str) -> tuple[int, Any]:
    """`GET .../ci-starts?repo=&number=` with the further `query` (`before`, `limit`) by `actor`; `checked` false: a
    query out of form, whose refusal is the hub's to give (no check against the contract)."""
    checkpoints.outbox.hub.clock.advance(1)
    client = getattr(actor, "browser", actor)
    params = {"repo": REPO, "number": str(number), **query}
    return error(client.get(starts_path(checkpoints), params=params, extensions={"contract": checked}))


def device_open(checkpoints: Checkpoints, device: Any = None) -> tuple[int, Any]:
    """`GET /v1/device/ci-starts` by the scene's device (or `device`)."""
    checkpoints.outbox.hub.clock.advance(1)
    return error(checkpoints.client(device).get(DEVICE))


def device_end(
    checkpoints: Checkpoints,
    start: str,
    outcome: str,
    reason: str | None = None,
    device: Any = None,
    *,
    checked: bool = True,
) -> tuple[int, Any]:
    """`POST /v1/device/ci-starts/{start}` by the scene's device (or `device`); `checked` as of `listed`, for a body
    out of form."""
    checkpoints.outbox.hub.clock.advance(1)
    body = {"outcome": outcome, "reason": reason}
    return error(checkpoints.client(device).post(f"{DEVICE}/{start}", json=body, extensions={"contract": checked}))


def other_workgroup(checkpoints: Checkpoints, start: str) -> None:
    """Move the start into the organization's default workgroup, which the scene's devices are not assigned to (as
    `contexts/test_checkpoints.py` moves a checkpoint): a start of another workgroup of the same organization."""
    desk = checkpoints.outbox.desk
    desk.execute("UPDATE hub.ci_start SET wg_id = %s WHERE id = %s", checkpoints.scene.draft.default_wg, start)


def copies(checkpoints: Checkpoints, start: str, count: int) -> list[str]:
    """`count` ended copies of the start, each a second older than the one before, as the controller would have taken
    them; their IDs, newest first."""
    desk = checkpoints.outbox.desk
    made: list[str] = []
    for index in range(1, count + 1):
        row = desk.rows(
            "INSERT INTO hub.ci_start (id, org_id, wg_id, repo, number, head_sha, checks, actor_id, state, created_at,"
            " ended_at, device_id) SELECT %s, org_id, wg_id, repo, number, head_sha, checks, actor_id,"
            " 'taken', created_at - make_interval(secs => %s), created_at, actor_id FROM hub.ci_start WHERE id = %s"
            " RETURNING id",
            new_id(),
            index,
            start,
        )
        made.append(str(row[0][0]))
    return made


MANY = "dfxswiss/repo-25"
"""The repository of `estate`."""
OPEN_PULLS = 300
EXPIRED, SUPERSEDED, CURRENT = 100, 50, 150
"""The open starts of `estate` no controller took for an hour, whose head was pushed over, and of current heads."""


def estate(checkpoints: Checkpoints, owner: psycopg.Connection[Any]) -> dict[str, Any]:
    """`OPEN_PULLS` open pull requests of `MANY` at `HEAD` beside the starts of the timing test (`VOLUME`) in small
    numbers: more open ones than a pass of a job takes, and a history whose tables the planner reads by their indexes.
    Its parameters."""
    scene, now = checkpoints.scene, checkpoints.outbox.hub.clock()
    task, _session = checkpoints.outbox.session()
    repo_id(checkpoints, name=MANY)
    values = {
        "org": str(scene.org),
        "wg": str(scene.wg),
        "repo": MANY,
        "number": 1,
        "user": scene.writer.id,
        "now": now,
        "task": task,
        "pulls": OPEN_PULLS,
        "history": 5_000,
        "mine": 20,
        "expired": EXPIRED,
        "superseded": SUPERSEDED,
        "open": CURRENT,
        "others": 5_000,
    }
    owner.execute(
        "INSERT INTO hub.core_pull (id, org_id, repo_id, number, title, author, draft, labels, state, base, head,"
        " head_sha, created_at, updated_at, mergeable, mergeable_head_sha, ci, class, counted, merge_ready, release,"
        f" read_at, written_by) SELECT {V7}, org_id, id, n, 'Pull ' || n, 'dev-one', false, ARRAY['label'], 'open',"
        " 'develop', 'feature-' || n, repeat('b', 40), %(now)s, %(now)s, 'clean', repeat('b', 40), 'success',"
        " 'waiting', true, false, false, %(now)s, 'reconcile' FROM hub.core_repo, generate_series(1, %(pulls)s) n"
        " WHERE org_id = %(org)s AND full_name = %(repo)s",
        values,
    )
    for statement in VOLUME.split(";"):
        owner.execute(statement, values)
    return values


def plan(owner: psycopg.Connection[Any], statement: str, values: Any) -> str:
    """The plan of the statement after `ANALYZE` of the tables of `estate`, in lower case."""
    owner.execute("ANALYZE hub.core_repo, hub.core_pull, hub.core_check, hub.core_review, hub.ci_start, hub.task")
    return "\n".join(str(line) for (line,) in owner.execute("EXPLAIN " + statement, values).fetchall()).lower()
