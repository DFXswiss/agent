"""U-HUB-pulls (pull request records outside the core list, #2433): `GET /v1/device/core-reviews/{owner}/{name}/{head}`
answers a pull request of a repository the organization does not list from its row of `hub.pull_record_pull` while
the switch `pull_records_all_repositories` is on (`agent_hub.pulls.device_reviews`), on a real PostgreSQL: the review
records of exactly the row's head count, as the review records of a core pull request do, so the hold of the full suite
and the facts of the label `ci` follow the Review 1 record there. Both states of the switch: off, and without a row or
for a repository the organization lists, the answer stays `not_core` as before."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import pytest

from agent_hub import features
from agent_hub.crypto.encoding import format_time
from agent_hub.operations import limits
from tests.platform.feature_switches import without
from tests.platform.hub.contexts.support import Checkpoints, error
from tests.platform.hub.contexts.test_records_outside import HEAD, NEWER, REPO, noted, overview
from tests.platform.hub.device.support import Fleet
from tests.platform.hub.operations.support import Ops
from tests.platform.hub.operations.test_review_records import ACCEPTED, told, verdict
from tests.platform.hub.orgs.support import new_id

NUMBER = 544
COMMENTS = {"records": False, "reason": "not_core"}
OTHER = "b" * 40
"""A head no row of the repository has."""
outside_off = pytest.mark.parametrize(
    "switches", [without(features.PULL_RECORDS_ALL_REPOSITORIES)], ids=["outside-off"]
)
decide_off = pytest.mark.parametrize("switches", [without(features.RECORDS_DECIDE)], ids=["decide-off"])


@pytest.fixture(autouse=True)
def fresh_budget() -> Iterator[None]:
    limits.configure()
    yield
    limits.configure()


@pytest.fixture
def ops(checkpoints: Checkpoints, fleet: Fleet) -> Ops:
    return Ops(checkpoints.outbox, fleet)


def path(head: str = HEAD, number: int | None = NUMBER, repo: str = REPO) -> str:
    return f"/v1/device/core-reviews/{repo}/{head}" + ("" if number is None else f"?number={number}")


def read(ops: Ops, head: str = HEAD, number: int | None = NUMBER, repo: str = REPO) -> dict[str, Any]:
    """The answer of the device's read, which is always `200`."""
    status, answer = error(ops.fleet.client(ops.device).get(path(head, number, repo)))
    assert status == 200, answer
    return answer


def kept_row(ops: Ops, task: str) -> None:
    """A row of `REPO` #544 at `HEAD` written by hand, as one from before a switch went off or a listing began."""
    now = ops.hub.clock()
    ops.desk.execute(
        "INSERT INTO hub.pull_record_pull (id, org_id, wg_id, repo, number, head_sha, task_id, head_at, created_at,"
        " updated_at) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
        new_id(),
        ops.desk.org,
        ops.desk.wg,
        REPO.lower(),
        NUMBER,
        HEAD,
        task,
        now,
        now,
        now,
    )


def recorded_at(ops: Ops, run: int) -> str:
    """The time of the review record of run `run` at `HEAD`, as the answer names it."""
    found = ops.desk.rows("SELECT at FROM hub.pull_record WHERE run = %s AND head_sha = %s", run, HEAD)
    return format_time(found[0][0])


def run(at: str, *, defects: int = 0, model: str | None = None) -> dict[str, Any]:
    return {"at": at, "defects": defects, "model": model, "counts": True, "clean": defects == 0}


@outside_off
def test_with_the_switch_off_the_answer_stays_not_core(ops: Ops) -> None:
    task, _session = ops.session()
    kept_row(ops, task)
    assert read(ops) == COMMENTS
    assert read(ops, number=None) == COMMENTS


@decide_off
def test_while_the_records_do_not_decide_nothing_is_read(ops: Ops) -> None:
    task, _session = ops.session()
    kept_row(ops, task)
    assert read(ops) == {"records": False, "reason": "switch"}


def test_without_a_row_the_comments_decide(ops: Ops) -> None:
    _task, session = ops.session()
    assert read(ops) == COMMENTS
    assert read(ops, number=None) == COMMENTS  # no row has the head
    assert noted(ops, session, "github.create_pull_request", "created") == (200, {"replayed": False})
    assert read(ops, number=NUMBER + 1) == COMMENTS  # another pull request of the repository has no row
    assert read(ops, repo="example-org/elsewhere", number=None) == COMMENTS


def test_a_repository_the_organization_lists_keeps_the_comments(ops: Ops) -> None:
    task, _session = ops.session()
    overview(ops)
    kept_row(ops, task)  # a row from before the listing is not read
    assert read(ops) == COMMENTS
    assert read(ops, number=None) == COMMENTS


def test_the_review_records_of_the_rows_head_decide(ops: Ops) -> None:
    _task, session = ops.session()
    assert noted(ops, session, "github.create_pull_request", "created") == (200, {"replayed": False})
    pull = {"number": NUMBER, "head_sha": HEAD}
    nothing = {"records": True, "head_sha": HEAD, "pull": pull, "review1": None, "review2": None}
    assert read(ops) == nothing
    assert read(ops, number=None) == nothing
    facts: dict[str, Any] = {"repo": REPO, "number": NUMBER, "head_sha": HEAD}
    assert told(ops.register(verdict(ops, session, **facts, findings=[])).json()) == ACCEPTED
    first = run(recorded_at(ops, 1))
    assert read(ops) == {**nothing, "review1": first}
    second = {**facts, "run": 2, "models": ["model-b", "model-b"]}
    assert told(ops.register(verdict(ops, session, **second)).json()) == ACCEPTED
    found = {**nothing, "review1": first, "review2": run(recorded_at(ops, 2), defects=1, model="model-b")}
    assert read(ops) == found
    assert read(ops, number=None) == found
    # a head other than the row's: no review counts; without a number no row has it, so the comments decide
    assert read(ops, OTHER) == {**nothing, "head_sha": OTHER}
    assert read(ops, OTHER, None) == COMMENTS


def test_a_record_of_an_earlier_head_counts_for_nothing(ops: Ops) -> None:
    _task, session = ops.session()
    assert noted(ops, session, "github.create_pull_request", "created") == (200, {"replayed": False})
    facts: dict[str, Any] = {"repo": REPO, "number": NUMBER, "head_sha": HEAD, "findings": []}
    assert told(ops.register(verdict(ops, session, **facts)).json()) == ACCEPTED
    ops.hub.clock.advance(5)
    assert noted(ops, session, "github.push", "pushed", head=NEWER) == (200, {"replayed": False})
    moved = {"records": True, "head_sha": HEAD, "pull": {"number": NUMBER, "head_sha": NEWER}}
    assert read(ops) == {**moved, "review1": None, "review2": None}
    # without a number the earlier head is the current head of no row: the comments decide
    assert read(ops, number=None) == COMMENTS


def test_a_pull_request_without_a_row_beside_a_kept_one_keeps_the_comments(ops: Ops) -> None:
    """A pull request of the repository that has no row - its head is the head of none - follows the comment
    procedure, also read without a number while another pull request of the repository has a row; the kept one at its
    current head still answers from its records."""
    _task, session = ops.session()
    assert noted(ops, session, "github.create_pull_request", "created") == (200, {"replayed": False})
    assert read(ops, OTHER, None) == COMMENTS
    assert read(ops, OTHER, NUMBER + 1) == COMMENTS
    assert read(ops, number=None)["pull"] == {"number": NUMBER, "head_sha": HEAD}


def test_two_pull_requests_of_one_head_need_the_number(ops: Ops) -> None:
    _task, session = ops.session()
    assert noted(ops, session, "github.create_pull_request", "created") == (200, {"replayed": False})
    created = noted(ops, session, "github.create_pull_request", "created", number=NUMBER + 1)
    assert created == (200, {"replayed": False})
    assert read(ops, number=None)["pull"] is None
    assert read(ops)["pull"] == {"number": NUMBER, "head_sha": HEAD}
