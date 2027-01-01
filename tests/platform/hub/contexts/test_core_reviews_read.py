"""U-HUB-pulls (pull request records, switch `records_decide`): `GET /v1/device/core-reviews/{owner}/{name}/{head}`
answers the review facts of one head as the hub counts them from the review records, on a real PostgreSQL
(`agent_hub.pulls.device_reviews`): the one read of every place of a device that waits for Review 1 or Review 2.
Both states of the switch, a head without a record, a record of an earlier head and a comment without a record."""

from __future__ import annotations

from dataclasses import replace
from datetime import timedelta
from typing import Any

import pytest

from agent_hub import features
from agent_hub.crypto.encoding import format_time
from agent_hub.features import Switches
from agent_hub.pulls import device_reviews, store
from tests.platform.hub.automerge.support import merge_rule, pull_release, task_release
from tests.platform.hub.contexts.support import NOT_CONTRACT, error
from tests.platform.hub.contexts.test_core_pull_task import (
    SHA,
    CoreOrg,
    core_org,
    fresh_budget,
    link,
    ops,
    pull_row,
    repo,
)
from tests.platform.hub.contexts.test_pr_involvement import REPO
from tests.platform.hub.operations.support import Ops
from tests.platform.hub.orgs.support import new_id
from tests.platform.hub.pulls.routes.support import Seed
from tests.platform.hub.tasks.support import audit_rows

__all__ = ["core_org", "fresh_budget", "ops"]  # the fixtures of the module they come from
EARLIER = "c" * 40
"""A head the pull request had before its current one (`SHA`)."""
NUMBER = 7
COMMENTS = {"records": False, "reason": "not_core"}


def path(head: str = SHA, number: int | None = NUMBER, repo_name: str = REPO) -> str:
    return f"/v1/device/core-reviews/{repo_name}/{head}" + ("" if number is None else f"?number={number}")


def record(ops: Ops, repo_id: str, head: str, run: int, *, defects: int = 0, model: str | None = None) -> str:
    """A review record of run `run` of `head` of pull request #7 and the review row it decided
    (`records.store.decide_review`): `defects` merge blockers; the row's time is `at`."""
    record_id, now = new_id(), ops.hub.clock()
    ops.desk.execute(
        "INSERT INTO hub.pull_record (id, org_id, wg_id, repo_id, number, kind, head_sha, session_id, task_id, at, run,"
        " passes, models, blockers, todos, hints) VALUES (%s, %s, %s, %s, %s, 'review', %s, %s, %s, %s, %s, 1,"
        " ARRAY['model-lane'], %s, 0, 0)",
        record_id,
        ops.scene.org,
        ops.desk.wg,
        repo_id,
        NUMBER,
        head,
        new_id(),
        new_id(),
        now,
        run,
        defects,
    )
    ops.desk.execute(
        "INSERT INTO hub.core_review (id, org_id, repo_id, number, run, head_sha, result, defects, author, at, read_at,"
        " record_id, model, model_read) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, 'someone', %s, %s, %s, %s, %s)",
        new_id(),
        ops.scene.org,
        repo_id,
        NUMBER,
        run,
        head,
        "defects" if defects else "no_defect",
        defects,
        now,
        now,
        record_id,
        model,
        model is not None,
    )
    return format_time(now)


def comment_row(ops: Ops, repo_id: str, head: str, run: int) -> None:
    """A clean review row of a comment (no record): history that authorizes nothing while the records decide."""
    now = ops.hub.clock()
    ops.desk.execute(
        "INSERT INTO hub.core_review (id, org_id, repo_id, number, comment_id, run, head_sha, result, defects, author,"
        " at, read_at) VALUES (%s, %s, %s, %s, %s, %s, %s, 'no_defect', 0, 'someone', %s, %s)",
        new_id(),
        ops.scene.org,
        repo_id,
        NUMBER,
        100 + run,
        run,
        head,
        now - timedelta(minutes=1),
        now,
    )


def switch_off(ops: Ops) -> None:
    """The hub with `records_decide` off and every other feature as before (after `core_org`, which restores it)."""
    state = ops.hub.app.state
    on = state.hub.config.features.on - {features.RECORDS_DECIDE}
    switches = Switches(state.hub.config.features.environment, on)
    state.hub = replace(state.hub, config=replace(state.hub.config, features=switches))


def run(at: str, *, defects: int = 0, model: str | None = None, counts: bool = True) -> dict[str, Any]:
    return {"at": at, "defects": defects, "model": model, "counts": counts, "clean": counts and defects == 0}


@pytest.fixture(autouse=True)
def no_policy_model(monkeypatch: pytest.MonkeyPatch) -> None:
    """The approval policy names no model for the base, unless a test says otherwise."""
    monkeypatch.setattr(store, "review2_model", lambda repo_name, base: None)
    monkeypatch.setattr(store, "fallback_of", lambda *_args: None)


def test_the_comments_decide_outside_the_coordinated_core_repositories(ops: Ops, core_org: CoreOrg) -> None:
    client = ops.fleet.client(ops.device)
    assert error(client.get(path())) == (200, COMMENTS)  # no core organization
    repo_id = repo(ops, REPO.lower())
    pull_row(ops, repo_id, NUMBER, "01a2a474 - Records decide")
    record(ops, repo_id, SHA, 1)
    core_org(new_id())  # the device belongs to no workgroup of the core organization
    assert error(client.get(path())) == (200, COMMENTS)
    core_org(ops.scene.org)
    ops.desk.execute("UPDATE hub.core_repo SET coordinated = false WHERE id = %s", repo_id)
    assert error(client.get(path())) == (200, COMMENTS)  # a repository the hub reads only for the overview
    ops.desk.execute("UPDATE hub.core_repo SET coordinated = true, unlisted_at = now() WHERE id = %s", repo_id)
    assert error(client.get(path())) == (200, COMMENTS)  # no longer listed
    assert error(client.get(path(repo_name="example-org/other"))) == (200, COMMENTS)
    assert {row[0] for row in audit_rows(ops.desk, "read.device.core_reviews")} == {"device"}


def test_with_the_switch_off_the_hub_reads_nothing_and_the_comments_decide(ops: Ops, core_org: CoreOrg) -> None:
    client = ops.fleet.client(ops.device)
    repo_id = repo(ops, REPO.lower())
    pull_row(ops, repo_id, NUMBER, "01a2a474 - Records decide")
    record(ops, repo_id, SHA, 1)
    core_org(ops.scene.org)
    switch_off(ops)
    switch = (200, {"records": False, "reason": "switch"})
    assert error(client.get(path())) == switch
    assert error(client.get(path(EARLIER))) == switch
    assert error(client.get(path(number=None))) == switch


def test_the_records_of_the_head_decide(ops: Ops, core_org: CoreOrg) -> None:
    client = ops.fleet.client(ops.device)
    repo_id = repo(ops, REPO.lower())
    pull_row(ops, repo_id, NUMBER, "01a2a474 - Records decide")
    core_org(ops.scene.org)
    pull = {"number": NUMBER, "head_sha": SHA}
    nothing = {"records": True, "head_sha": SHA, "pull": pull, "review1": None, "review2": None}
    # a head without a record; a clean comment of the head counts for nothing
    assert error(client.get(path())) == (200, nothing)
    comment_row(ops, repo_id, SHA, 1)
    comment_row(ops, repo_id, SHA, 2)
    assert error(client.get(path())) == (200, nothing)
    # a record of an earlier head is no record of the current one
    earlier = record(ops, repo_id, EARLIER, 1)
    assert error(client.get(path())) == (200, nothing)
    answer = {"records": True, "head_sha": EARLIER, "pull": pull, "review1": run(earlier), "review2": None}
    assert error(client.get(path(EARLIER))) == (200, answer)
    # without a number the head names the pull request whose current head it is: the earlier head none
    assert error(client.get(path(EARLIER, None)))[1]["pull"] is None
    # the records of the current head
    first = record(ops, repo_id, SHA, 1)
    second = record(ops, repo_id, SHA, 2, defects=2, model="model-two")
    found = {**nothing, "review1": run(first), "review2": run(second, defects=2, model="model-two")}
    assert error(client.get(path())) == (200, found)
    assert error(client.get(path(number=None))) == (200, found)
    # the pull request the hub does not keep
    assert error(client.get(path(number=8)))[1] == {**nothing, "pull": None}


def test_a_device_asks_whether_review_2_follows_the_merge_of_the_pull_request(ops: Ops, core_org: CoreOrg) -> None:
    """`follows=1` (ADR-1153, amendment of 2026-12-26): the setting of the pull request's repository and base as it is
    now, only for its current head and only while the hub merges by itself; a rule for admins holds for the pull
    request of an admin's task alone. Without the query the answer is the one of before."""
    client = ops.fleet.client(ops.device)
    repo_id = repo(ops, REPO.lower())
    pull_row(ops, repo_id, NUMBER, "01a2a474 - Records decide")
    core_org(ops.scene.org)

    def follows(head: str = SHA, number: int = NUMBER) -> Any:
        return error(client.get(path(head, number) + "&follows=1"))[1]["review2_follows"]

    assert follows() is False  # no rule: both reviews hold
    merge_rule(ops.desk, REPO, base="next")
    assert follows() is False  # a rule of another base
    merge_rule(ops.desk, REPO)
    assert follows() is True
    assert follows(EARLIER) is False  # another head than the current one
    assert follows(number=8) is False  # no such pull request
    assert "review2_follows" not in error(client.get(path()))[1]

    # the base the device judges (`base`): a pull request GitHub shows with another one than the hub keeps
    def judged(base: str) -> Any:
        return error(client.get(f"{path()}&follows=1&base={base}"))[1]["review2_follows"]

    assert [judged(base) for base in ("develop", "main", "next", "Develop")] == [True, False, False, False]
    merge_rule(ops.desk, REPO, pulls_of="admins")
    assert follows() is False  # nobody's task created it
    task = Seed(ops.hub.pool, ops.scene.org, ops.hub.clock()).task(ops.desk.wg, str(ops.scene.admin.id))
    link(ops, repo_id, NUMBER, task, role="created", at=0)
    assert follows() is True
    state = ops.hub.app.state
    on = state.hub.config.features.on - {features.HUB_SELF_MERGE}
    state.hub = replace(
        state.hub, config=replace(state.hub.config, features=Switches(state.hub.config.features.environment, on))
    )
    assert follows() is False


@pytest.mark.parametrize("level", ["pull", "task"])
def test_a_device_is_told_that_an_admin_released_the_pull_request(ops: Ops, core_org: CoreOrg, level: str) -> None:
    """The answer the approval gate `agent/approval` and the merge pre-check of a device follow (ADR-1153, amendment of
    2026-12-30): a release of the pull request or of its task, without any rule of the repository; taken back it is
    gone, and never for a base that takes no release."""
    client = ops.fleet.client(ops.device)
    repo_id = repo(ops, REPO.lower())
    pull_row(ops, repo_id, NUMBER, "01a2a474 - Records decide")
    core_org(ops.scene.org)
    admin = str(ops.scene.admin.id)
    task = Seed(ops.hub.pool, ops.scene.org, ops.hub.clock()).task(ops.desk.wg, admin)
    link(ops, repo_id, NUMBER, task, role="created", at=0)

    def follows(query: str = "") -> Any:
        return error(client.get(f"{path()}&follows=1{query}"))[1]["review2_follows"]

    def release(*, released: bool) -> None:
        if level == "pull":
            pull_release(ops.desk, repo_id, NUMBER, admin, released=released)
        else:
            task_release(ops.desk, task, admin, released=released)

    assert follows() is False
    release(released=True)
    assert follows() is True
    assert [follows(f"&base={base}") for base in ("develop", "main")] == [True, False]
    ops.desk.execute("UPDATE hub.core_pull SET base = 'staging' WHERE repo_id = %s", repo_id)
    assert follows() is False
    ops.desk.execute("UPDATE hub.core_pull SET base = 'develop' WHERE repo_id = %s", repo_id)
    release(released=False)
    assert follows() is False


def test_a_review_2_of_another_model_does_not_count(
    ops: Ops, core_org: CoreOrg, monkeypatch: pytest.MonkeyPatch
) -> None:
    client = ops.fleet.client(ops.device)
    repo_id = repo(ops, REPO.lower())
    pull_row(ops, repo_id, NUMBER, "01a2a474 - Records decide")
    core_org(ops.scene.org)
    first = record(ops, repo_id, SHA, 1)
    second = record(ops, repo_id, SHA, 2, model="model-other")
    monkeypatch.setattr(store, "review2_model", lambda repo_name, base: "model-policy")
    answer = error(client.get(path()))[1]
    assert (answer["review1"], answer["review2"]) == (run(first), run(second, model="model-other", counts=False))
    # the fallback model of a task that fell back counts (`store.fallback_of`)
    monkeypatch.setattr(store, "fallback_of", lambda *_args: "model-other")
    assert error(client.get(path()))[1]["review2"] == run(second, model="model-other")


def test_two_pull_requests_of_one_head_need_the_number(ops: Ops, core_org: CoreOrg) -> None:
    client = ops.fleet.client(ops.device)
    repo_id = repo(ops, REPO.lower())
    pull_row(ops, repo_id, NUMBER, "01a2a474 - Records decide")
    pull_row(ops, repo_id, NUMBER + 1, "01a2a474 - The same head")
    core_org(ops.scene.org)
    first = record(ops, repo_id, SHA, 1)
    assert error(client.get(path(number=None)))[1]["pull"] is None
    assert error(client.get(path()))[1]["review1"] == run(first)
    assert device_reviews.SAME_HEAD == 2


def test_a_malformed_request_names_nothing(ops: Ops, core_org: CoreOrg) -> None:
    client = ops.fleet.client(ops.device)
    core_org(ops.scene.org)
    for bad in (f"-x/r/{SHA}", "o/r/" + "a" * 39, "o/r/" + "A" * 40, "o/r/x"):
        assert error(client.get(f"/v1/device/core-reviews/{bad}", extensions=NOT_CONTRACT))[0] == 404
    refused = (400, {"error": "request_invalid", "detail": {"pointers": ["/number"]}})
    for number in ("0", "01", "2147483648", "x"):
        found = client.get(f"/v1/device/core-reviews/{REPO}/{SHA}?number={number}", extensions=NOT_CONTRACT)
        assert error(found) == refused
    refused = (400, {"error": "request_invalid", "detail": {"pointers": ["/follows"]}})
    for follows in ("", "0", "01", "true"):
        assert error(client.get(f"{path()}&follows={follows}", extensions=NOT_CONTRACT)) == refused
    refused = (400, {"error": "request_invalid", "detail": {"pointers": ["/base"]}})
    for base in ("", "b" * (device_reviews.BASE_MAX + 1)):
        assert error(client.get(f"{path()}&follows=1&base={base}", extensions=NOT_CONTRACT)) == refused
