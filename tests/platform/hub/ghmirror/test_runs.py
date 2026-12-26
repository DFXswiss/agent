"""The workflow runs of a pull request as the hub's own writes read them from the mirror (`agent_hub.ghmirror.runs`),
on a real PostgreSQL, from deliveries in GitHub's documented shape: every field of a run and of its pull request, the
newest attempt, the newest reopening or change of base, a branch two pull requests share, and None for everything that
is not current - never a guess (KONZEPT E-93)."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import pytest

from agent_doubles.github import webhooks as gh
from agent_hub.ghmirror import ci, cli, runs
from tests.platform.hub.ghmirror.support import BASE, Connection, Sent, double, one, pull, stored
from tests.platform.hub.ghmirror.test_checks import HEAD, NOW, REPO_ID, deliver, forged, when, workflow_run

REPO = "Invented-Org/Mirror"


def opened(number: int = 12, action: str = "opened", at: int = 1000, **extra: Any) -> Sent:
    return Sent("pull_request", gh.pull_request(double(), pull(number), action, at, **extra))


def flow(attempt: int = 1, action: str = "requested", minute: int = 1, **changes: Any) -> Sent:
    """A run of the head with where it comes from; `changes` replace fields of the run."""
    payload = workflow_run(attempt, action, minute, conclusion=changes.pop("conclusion", None))
    link = {"number": 12, "id": 1212, "head": {"sha": HEAD}, "base": {"sha": BASE}}
    fields = {"head_branch": "feature", "pull_requests": [link], **changes}
    return Sent("workflow_run", {**payload, "workflow_run": {**payload["workflow_run"], **fields}})


def read(writer: Connection, **changes: Any) -> runs.PullRuns | None:
    asked: dict[str, Any] = {"number": 12, "head_sha": HEAD, "now": NOW, "enabled": True, **changes}
    enabled = asked.pop("enabled")
    return runs.pull_runs(writer, asked.pop("name", REPO), **asked, enabled=enabled)


def test_the_pull_request_and_its_runs_are_read_with_every_field(writer: Connection) -> None:
    with writer.transaction(force_rollback=True):
        deliver(writer, [opened(), flow(), flow(2, "completed", 5, conclusion="action_required")])
        found = read(writer)
        assert found is not None
        assert found.runs == (
            runs.Run(
                id=900,
                attempt=2,
                workflow_file=".github/workflows/ci.yml",
                status="completed",
                conclusion="action_required",
                linked_numbers=(12,),
                created_at=when(0),
                event="pull_request",
                head_branch="feature",
                head_repository_id=REPO_ID,
                linked_head_sha=HEAD,
                linked_base_sha=BASE,
            ),
        )
        row = one(writer, "SELECT head_repository_id, base_sha, created_at FROM hub.gh_pull WHERE number = 12")
        assert (found.repository_id, found.state, found.head_ref, found.head_sha) == (REPO_ID, "open", "feature", HEAD)
        assert (found.head_repository_id, found.base_ref, found.base_sha, found.created_at) == (
            row[0],
            "develop",
            BASE,
            row[2],
        )
        assert (found.changed_at, found.shared, found.beside, found.past) == (None, False, False, False)
        assert read(writer, name=REPO.upper(), head_sha=HEAD.upper()) == found


@pytest.mark.parametrize(
    ("links", "kept"),
    [
        ([], ((), None, None)),
        ([{"number": 12, "id": 1212}], ((12,), None, None)),
        (
            [
                {"number": 12, "id": 1, "head": {"sha": HEAD}, "base": {"sha": BASE}},
                {"number": 13, "id": 2, "head": {"sha": HEAD}, "base": {"sha": BASE}},
            ],
            ((12, 13), None, None),
        ),
    ],
)
def test_the_linked_commits_are_kept_only_for_a_run_that_names_one_pull_request(
    writer: Connection, links: list[dict[str, Any]], kept: tuple[Any, ...]
) -> None:
    with writer.transaction(force_rollback=True):
        deliver(writer, [opened(), flow(pull_requests=links)])
        found = read(writer)
        assert found is not None
        assert (found.runs[0].linked_numbers, found.runs[0].linked_head_sha, found.runs[0].linked_base_sha) == kept


def test_a_run_whose_origin_a_delivery_does_not_name_keeps_nothing_for_it(writer: Connection) -> None:
    """Fail closed: the run is held in the mirror, and `agent_hub.prflow.runs` refuses it `run_unread`."""
    with writer.transaction(force_rollback=True):
        deliver(writer, [opened(), flow(event=None, head_branch=None, head_repository=None)])
        found = read(writer)
        assert found is not None
        assert found.runs[0][7:10] == (None, None, None)


def test_the_newest_reopening_or_change_of_base_is_named_and_no_other_edit(writer: Connection) -> None:
    with writer.transaction(force_rollback=True):
        deliver(writer, [opened(), opened(action="edited", at=2000, changes={"title": {"from": "old"}})])
        found = read(writer)
        assert found is not None
        assert found.changed_at is None
        deliver(writer, [opened(action="edited", at=3000, changes={"base": {"ref": {"from": "main"}}})])
        retargeted = read(writer)
        assert retargeted is not None
        assert retargeted.changed_at is not None
        deliver(writer, [opened(action="reopened", at=4000)])
        reopened = read(writer)
        assert reopened is not None
        assert reopened.changed_at is not None
        assert reopened.changed_at > retargeted.changed_at


def test_another_open_pull_request_of_the_same_branch_is_named(writer: Connection) -> None:
    with writer.transaction(force_rollback=True):
        deliver(writer, [opened(), opened(13)])
        found = read(writer)
        assert found is not None
        assert found.shared
        assert found.beside
        other = read(writer, head_sha="b" * 40)  # a commit no other open pull request is at
        assert other is not None
        assert not other.beside
        closed = gh.pull_request(double(), pull(13, state="closed"), "closed", 2000)
        deliver(writer, [Sent("pull_request", closed)])
        alone = read(writer)
        assert alone is not None
        assert not alone.shared
        assert not alone.beside


def test_an_ended_pull_request_of_the_same_branch_and_head_is_named_unless_it_ended_before_this_one(
    writer: Connection,
) -> None:
    """Whatever its base was: an unlinked run of this one's time may have been made for it."""
    with writer.transaction(force_rollback=True):
        closed = gh.pull_request(double(), pull(13, state="closed"), "closed", 2000)
        deliver(writer, [opened(), opened(13), Sent("pull_request", closed)])

        def past() -> bool:
            found = read(writer)
            assert found is not None
            return found.past

        assert past()
        ended = "UPDATE hub.gh_pull o SET closed_at = p.created_at - interval '1 second' FROM hub.gh_pull p"
        writer.execute(ended + " WHERE o.number = 13 AND p.number = 12")
        assert not past()
        writer.execute("UPDATE hub.gh_pull SET closed_at = NULL WHERE number = 13")
        assert past()  # an unknown time proves nothing
        writer.execute("UPDATE hub.gh_pull SET base_ref = 'main' WHERE number = 13")
        assert past()
        for changed in ("head_ref = 'other'", f"head_ref = 'feature', head_sha = '{'b' * 40}'"):
            writer.execute(f"UPDATE hub.gh_pull SET {changed} WHERE number = 13")
            assert not past()


@pytest.mark.parametrize(
    "case",
    [
        "switch_off",
        "no_pull",
        "other_repository",
        "projector_behind",
        "rebuilding",
        "unsettled_pull",
        "unsettled_repository",
        "unsettled_commit",
        "too_many",
    ],
)
def test_what_is_missing_or_not_current_answers_none(
    writer: Connection, case: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    with writer.transaction(force_rollback=True):
        deliver(writer, [opened(), flow(), flow(id=901)])
        assert read(writer) is not None
        others: dict[str, dict[str, Any]] = {
            "switch_off": {"enabled": False},
            "no_pull": {"number": 99},
            "other_repository": {"name": "Invented-Org/Unknown"},
        }
        asked = others.get(case, {})
        reason = (
            "INSERT INTO hub.gh_sync_reason (id, kind, object_id, repository_id, cause, seq, opened_at, head_sha,"
            " owner) VALUES (gen_random_uuid(), %s, %s, %s, 'field_missing', 1, %s, %s, 'invented-org')"
        )
        if case == "projector_behind":
            stored(writer, flow(minute=6), NOW)
            asked = {"now": NOW + timedelta(seconds=ci.LAG_SECONDS + 1)}
        elif case == "rebuilding":
            cli.request_rebuild(writer, NOW)
        elif case == "unsettled_pull":
            writer.execute(reason, ("pull", 1212, REPO_ID, NOW, None))
        elif case == "unsettled_repository":
            writer.execute(reason, ("repository", REPO_ID, REPO_ID, NOW, None))
        elif case == "unsettled_commit":
            writer.execute(reason, ("delivery", None, REPO_ID, NOW, HEAD))
        elif case == "too_many":
            monkeypatch.setattr(ci, "MAX_ROWS", 1)
        assert read(writer, **asked) is None


def test_another_owner_s_hook_changes_nothing_of_the_owner_s_runs(writer: Connection) -> None:
    with writer.transaction(force_rollback=True):
        deliver(writer, [opened(), flow()])
        before = read(writer)
        assert before is not None
        later = flow(1, "completed", 9, conclusion="action_required", head_branch="other")
        deliver(writer, [Sent("workflow_run", forged(dict(later.payload)))])
        assert read(writer) == before
