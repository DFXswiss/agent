"""U-HUB-workflowruns (ADR-3800, KONZEPT E-93): whether a run is a branch's or a tag's, proven by the deliveries the hub
keeps, with nothing read at GitHub. Without a proof the answer is None, which the hub's decision on a session's re-run
refuses as `unknown` (`agent_hub.operations.rerun`)."""

from __future__ import annotations

import json
from datetime import timedelta
from typing import Any

import pytest

from agent_hub.deliveryledger import ledger
from agent_hub.workflowruns import origin

from .support import FORK, IDS, LEAD, OUTSIDE, Estate

OTHER = "e" * 40
HEADS, TAGS = "refs/heads/develop", "refs/tags/develop"


@pytest.fixture
def mirrored(estate: Estate) -> Estate:
    """The mirror keeps `OUTSIDE` with `develop` as its default branch, and the ledger looked just now."""
    estate.reach(OUTSIDE)
    compared(estate)
    return estate


def compared(
    estate: Estate, hook: str = "app:1", *, ago: float = 0, floor: float = 86_400, unlisted: float | None = None
) -> None:
    """GitHub's list of `hook` was compared `ago` seconds ago and from `floor` seconds ago on; what was sent before
    `unlisted` seconds ago can be missing without a gap."""
    now = estate.hub.clock()
    estate.desk.execute(
        "INSERT INTO hub.gh_hook_health (hook, kind, created_at, updated_at, compared_at, first_floor, unlisted_until)"
        " VALUES (%s, 'app', %s, %s, %s, %s, %s)",
        hook,
        now,
        now,
        now - timedelta(seconds=ago),
        now - timedelta(seconds=floor),
        None if unlisted is None else now - timedelta(seconds=unlisted),
    )


def missed(
    estate: Estate,
    *,
    event: str | None = "push",
    repository: int | None = IDS[OUTSIDE],
    reason: str = "failed",
    closed_by: str | None = None,
    ago: float = 301,
) -> None:
    """GitHub sent a delivery `ago` seconds ago that the hub did not hold when the ledger looked."""
    now = estate.hub.clock()
    estate.desk.execute(
        "INSERT INTO hub.gh_delivery_gap (hook, delivery_id, event, http_status, reason, delivered_at, listed_at,"
        " closed_at, closed_by, repository_id) VALUES ('app:1', gen_random_uuid()::text, %s, 500, %s, %s, %s, %s, %s,"
        " %s)",
        event,
        reason,
        now - timedelta(seconds=ago),
        now,
        None if closed_by is None else now,
        closed_by,
        repository,
    )


def body(ref: str, after: str = LEAD) -> bytes:
    """A push as GitHub writes it, its text far longer than what is read of it."""
    found = {"ref": ref, "before": "0" * 40, "after": after, "repository": {"id": 4713}, "text": "x" * 5000}
    return json.dumps(found, separators=(",", ":"), ensure_ascii=False).encode()


def pushed(estate: Estate, ref: str, after: str = LEAD, *, name: str = OUTSIDE, ago: float = 301) -> None:
    """A stored push, by default one second before GitHub made the run of `ran`."""
    estate.delivery("push", name=name, ago=ago, body=body(ref, after))


def ran(estate: Estate, **more: Any) -> int:
    """A push run on `develop`, made five minutes ago."""
    return estate.run(name=OUTSIDE, **{"event": "push", **more})


def kind(estate: Estate, run: int, *, event: str = "push", branch: str = "develop", repo: str = OUTSIDE) -> str | None:
    with estate.hub.pool.connection() as connection:
        return origin.kind(connection, repo=repo, run_id=run, event=event, branch=branch)


def test_a_push_run_is_a_branch_s_by_the_push_that_started_it(mirrored: Estate) -> None:
    """The ordered case: a run on `develop` of a repository outside the list, whose deliveries the hub has."""
    run = ran(mirrored)
    assert kind(mirrored, run) is None  # no push is kept
    pushed(mirrored, HEADS)
    assert kind(mirrored, run) == kind(mirrored, run, repo="DFXswiss/Example") == "branch"
    ran(mirrored, ident=run, attempt=2, ago=timedelta(minutes=5))
    assert kind(mirrored, run) == "branch"


@pytest.mark.parametrize("after", [LEAD, OTHER])
@pytest.mark.parametrize("both", [False, True])
def test_a_push_of_a_tag_of_that_name_is_a_tag_s(mirrored: Estate, after: str, both: bool) -> None:
    """Of an annotated tag GitHub names the tag's own object as `after`, not the commit."""
    run = ran(mirrored)
    if both:
        pushed(mirrored, HEADS)
    pushed(mirrored, TAGS, after)
    assert kind(mirrored, run) == "tag"


@pytest.mark.parametrize(
    "push",
    [
        {"after": OTHER},  # another commit
        {"after": "0" * 40},  # the branch was deleted
        {"ref": "refs/heads/develop-2"},
        {"ref": "refs/tags/v1"},
        {"name": "dfxswiss/other"},
        {"ago": 300 + origin.BEFORE.total_seconds() + 1},
        {"ago": 300 - origin.AFTER.total_seconds() - 1},
    ],
)
def test_another_push_proves_nothing(mirrored: Estate, push: dict[str, Any]) -> None:
    pushed(mirrored, **{"ref": HEADS, **push})
    assert kind(mirrored, ran(mirrored)) is None


@pytest.mark.parametrize("unreadable", [b"{}", b"no json", b'{"after": "x", "ref": "refs/heads/develop"}'])
def test_a_push_that_cannot_be_read_may_be_the_tag_s(mirrored: Estate, unreadable: bytes) -> None:
    pushed(mirrored, HEADS)
    mirrored.delivery("push", name=OUTSIDE, ago=300, body=unreadable)
    assert kind(mirrored, ran(mirrored)) is None


@pytest.mark.parametrize(
    "gap",
    [
        {},  # still open
        {"closed_by": "stored"},  # delivered again, more than `AFTER` later
        {"reason": "size", "closed_by": "settled"},  # refused for its size
        {"reason": "owner", "closed_by": "settled"},
        {"closed_by": "expired"},
        {"event": None},  # GitHub's list named no event
        {"repository": None},
        {"event": None, "repository": None},
        {"ago": 300 + origin.BEFORE.total_seconds() - 1},
        {"ago": 300 - origin.AFTER.total_seconds() + 1},
    ],
)
def test_a_push_the_hub_missed_may_be_the_tag_s(mirrored: Estate, gap: dict[str, Any]) -> None:
    """The branch was pushed at the run's commit, and so was a tag of the same name, whose delivery the hub did not
    hold: the run may be the tag's. Red without `COMPLETE`: the run counted as the branch's."""
    run = ran(mirrored)
    pushed(mirrored, HEADS)
    assert kind(mirrored, run) == "branch"
    missed(mirrored, **gap)
    assert kind(mirrored, run) is None
    pushed(mirrored, TAGS)
    assert kind(mirrored, run) == "tag"


@pytest.mark.parametrize(
    "gap",
    [
        {"event": "check_run"},
        {"repository": FORK},
        {"ago": 300 + origin.BEFORE.total_seconds() + 1},
        {"ago": 300 - origin.AFTER.total_seconds() - 1},
    ],
)
def test_another_missed_delivery_takes_no_proof_away(mirrored: Estate, gap: dict[str, Any]) -> None:
    pushed(mirrored, HEADS)
    missed(mirrored, **gap)
    assert kind(mirrored, ran(mirrored)) == "branch"


def test_the_ledger_must_have_looked_at_the_time_of_the_push(estate: Estate) -> None:
    """A push GitHub's list was not compared for may be missing without a gap."""
    estate.reach(OUTSIDE)
    pushed(estate, HEADS)
    run = ran(estate)
    assert kind(estate, run) is None  # no webhook was compared
    compared(estate)
    assert kind(estate, run) == "branch"
    compared(estate, "app:2", ago=2 * 86_400, floor=3 * 86_400)  # a former webhook
    assert kind(estate, run) == "branch"
    before, seen = 300 + origin.BEFORE.total_seconds(), 300 - origin.LISTED.total_seconds()
    for number, (looked, found) in enumerate(
        [
            ({"ago": seen}, "branch"),
            ({"ago": seen + 1}, None),  # too soon after the run was made
            ({"floor": before - 1}, None),  # compared only from later on
            ({"unlisted": before - 1}, None),  # a pause longer than GitHub keeps its list
            ({"unlisted": before + 1}, "branch"),
        ]
    ):
        hook = f"app:{number + 3}"
        compared(estate, hook, **looked)
        assert kind(estate, run) == found, looked
        estate.desk.execute("UPDATE hub.gh_hook_health SET compared_at = NULL WHERE hook = %s", hook)


def test_a_push_counts_as_lost_before_its_list_is_taken_for_compared() -> None:
    assert origin.LISTED > timedelta(seconds=ledger.SETTLE_SECONDS)


def test_more_deliveries_than_are_looked_through_prove_nothing(
    mirrored: Estate, monkeypatch: pytest.MonkeyPatch
) -> None:
    run = ran(mirrored)
    for ref in (HEADS, "refs/heads/a", "refs/heads/b"):
        pushed(mirrored, ref)
    for name in ("LOOK", "MOST"):
        with monkeypatch.context() as patch:
            patch.setattr(origin, name, 2)
            assert kind(mirrored, run) is None
    assert kind(mirrored, run) == "branch"


@pytest.mark.parametrize(
    "kept",
    [
        {"event": "workflow_dispatch"},
        {"event": None},
        {"branch": "feature"},
        {"branch": None},
        {"head_repository": FORK},
        {"head_repository": None},
    ],
)
def test_the_mirror_must_name_the_run_as_the_device_does(mirrored: Estate, kept: dict[str, Any]) -> None:
    pushed(mirrored, HEADS)
    assert kind(mirrored, ran(mirrored, **kept)) is None


def test_a_run_or_a_repository_the_hub_does_not_keep_proves_nothing(estate: Estate) -> None:
    compared(estate)
    pushed(estate, HEADS)
    run = ran(estate)
    assert kind(estate, run) is None
    estate.reach(OUTSIDE)
    assert kind(estate, run) == "branch"
    assert kind(estate, run + 1) is None
    estate.desk.execute("UPDATE hub.gh_repo SET deleted = true")
    assert kind(estate, run) is None


@pytest.mark.parametrize("event", sorted(origin.ON_DEFAULT))
def test_an_event_of_the_default_branch_needs_the_mirror_s_default_branch(mirrored: Estate, event: str) -> None:
    assert kind(mirrored, 1, event=event) == "branch"
    assert kind(mirrored, 1, event=event, branch="v1.0.0") is None
    assert kind(mirrored, 1, event=event, repo="dfxswiss/other") is None


def test_a_pull_request_s_run_is_always_a_branch_s_and_every_other_event_has_no_proof(mirrored: Estate) -> None:
    pushed(mirrored, HEADS)
    run = ran(mirrored)
    for event in ("pull_request", "pull_request_target", "pull_request_review"):
        assert kind(mirrored, run, event=event, branch="feature/x") == "branch"
    for event in ("workflow_dispatch", "create", "registry_package", "merge_group", "dynamic", "pull_requests"):
        assert kind(mirrored, run, event=event) is None


@pytest.mark.parametrize(
    ("head", "found"),
    [
        (body("refs/heads/a@b"), ("refs/heads/a@b", LEAD)),
        (body("refs/heads/" + "\u00e4" * 120), ("refs/heads/" + "\u00e4" * 120, LEAD)),
        (b'{ "ref" : "refs/heads/\\u00e4\\"x" , "after" : "' + LEAD.encode() + b'"}', ('refs/heads/\u00e4"x', LEAD)),
        (b'{"ref":"refs/heads/x","created":true', ("refs/heads/x", None)),
        (b'{"ref":"refs/heads/x', None),
        (b'{"ref":"\xff",', None),
        (b"", None),
    ],
)
def test_the_ref_and_the_commit_come_from_the_head_of_the_body(head: bytes, found: Any) -> None:
    assert origin.ref_of(head[: origin.HEAD]) == found
