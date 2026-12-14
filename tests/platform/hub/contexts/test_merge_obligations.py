"""ADR-1153 (owner decision of 2026-12-14): a merge never waives Review 2 or its fixes. A merge of a task's pull request
outside the platform - whoever merged it - whose A38 reviews at the merged head were not complete and clean opens an
obligation (`agent_hub.tasks.obligations`) through `POST /v1/device/pr-outcomes`: the answer orders the instruction to
the task, the task is not done while it is open, the pull-request list shows it, and it closes only with the reviews
and, after a Review 2 defect, a merged fix pull request of the task. Nothing of it is ever removed (E-66).

The hub's own state of the core pull requests (ADR-1137: `hub.core_pull`, `hub.core_pull_change`, `hub.core_pull_task`)
opens the obligation of a merge too, where its facts decide (the job `pulls.merge_obligations`), and a device's report
of the same core pull request joins it."""

from __future__ import annotations

import json
from typing import Any
from uuid import UUID

import psycopg
import pytest

from agent_hub.tasks import obligations
from tests.platform.hub.contexts.support import NOT_CONTRACT, Checkpoints, error
from tests.platform.hub.contexts.test_pr_links import OTHER, TAG, links
from tests.platform.hub.contexts.test_pr_links import post as link
from tests.platform.hub.contexts.test_pr_outcomes import answer, idle, item, report, task_row
from tests.platform.hub.orgs.support import new_id

OTHER_ID = "01930033-0000-7000-8000-000000000099"
"""An obligation the link does not have."""


def merged(session: str, review1: str = "ok", review2: str = "clean", *, tag: str = TAG, **more: Any) -> dict[str, Any]:
    """A `merged` item with the review facts at the merged head."""
    return {**item(session, tag=tag), "reviews": {"review1": review1, "review2": review2}, **more}


def obligation(found: dict[str, Any]) -> dict[str, Any]:
    return dict(found["items"][0]["obligation"])


def steps(checkpoints: Checkpoints) -> list[tuple[Any, ...]]:
    return [
        tuple(row)
        for row in checkpoints.outbox.desk.rows(
            "SELECT s.seq, s.kind, s.review1, s.review2, s.tag FROM hub.merge_obligation_step s"
            " JOIN hub.merge_obligation o ON o.id = s.obligation_id ORDER BY o.opened_at, s.seq"
        )
    ]


def listed(checkpoints: Checkpoints, state: str | None = None) -> list[dict[str, Any]]:
    params = {} if state is None else {"state": state}
    status, page = error(checkpoints.scene.reader.browser.get(links(checkpoints), params=params))
    assert status == 200, page
    return list(page["items"])


def test_a_merge_with_complete_and_clean_reviews_opens_nothing(checkpoints: Checkpoints) -> None:
    """A merge that `github.merge` allowed has both reviews at the head: no obligation, the task is booked."""
    task, session = checkpoints.outbox.session()
    assert link(checkpoints, session)[0] == 200
    idle(checkpoints, task, session)
    assert report(checkpoints, merged(session)) == (200, {"items": [answer(TAG, task, "completed")]})
    assert steps(checkpoints) == []
    assert [entry["obligation"] for entry in listed(checkpoints)] == [None]


def test_a_merge_without_review_2_opens_an_obligation_and_instructs_the_task(checkpoints: Checkpoints) -> None:
    """#1016, #1046, #1105, #1108, #1133, #1142: merged without any Review 2. The obligation opens whoever merged, the
    answer orders the instruction once, and the task stays open ("merged, review pending")."""
    task, session = checkpoints.outbox.session()
    assert link(checkpoints, session)[0] == 200
    idle(checkpoints, task, session)
    status, body = report(checkpoints, merged(session, review2="missing"))
    assert status == 200
    assert body["items"][0]["task"] == {"task_id": task, "state": "open", "waiting": "obligation"}
    owed = obligation(body)
    assert (owed["state"], owed["instruct"]) == ("review", True)
    assert task_row(checkpoints, task)["state"] == "idle"
    assert [row[:4] for row in steps(checkpoints)] == [(1, "facts", "ok", "missing")]
    # the same facts again change nothing; the device names the instruction it handed, which stops the order
    assert obligation(report(checkpoints, merged(session, review2="missing"))[1])["instruct"] is True
    handed = merged(session, review2="missing", instructed=owed["id"])
    assert obligation(report(checkpoints, handed)[1]) == {**owed, "instruct": False}
    assert obligation(report(checkpoints, handed)[1]) == {**owed, "instruct": False}  # recorded once
    assert [row[1] for row in steps(checkpoints)] == ["facts", "instructed"]
    # the owner's list: "merged, review pending"
    [entry] = listed(checkpoints, "obligation")
    assert (entry["tag"], entry["obligation"]["state"], entry["obligation"]["fix"]) == (TAG, "review", None)
    # Review 2 posted at the merged head and clean: met, the task is booked
    status, body = report(checkpoints, merged(session))
    assert body["items"][0]["task"] == {"task_id": task, "state": "completed"}
    assert obligation(body) == {**owed, "state": "met", "instruct": False}
    assert listed(checkpoints, "obligation") == []
    assert [row[1] for row in steps(checkpoints)] == ["facts", "instructed", "facts", "met"]
    # met stays met: later facts change nothing
    assert obligation(report(checkpoints, merged(session, review2="missing"))[1])["state"] == "met"
    assert [row[1] for row in steps(checkpoints)] == ["facts", "instructed", "facts", "met"]


def test_one_report_of_several_tasks_opens_each_tasks_obligation(checkpoints: Checkpoints) -> None:
    """One request names links of two tasks and an unknown session: each task is judged on its own items."""
    first, first_session = checkpoints.outbox.session()
    second, second_session = checkpoints.outbox.session()
    assert link(checkpoints, first_session)[0] == 200
    assert link(checkpoints, second_session, tag=OTHER)[0] == 200
    status, body = report(
        checkpoints,
        merged(first_session, review2="missing"),
        merged(OTHER_ID),
        merged(second_session, review2="defects", tag=OTHER),
    )
    assert status == 200
    found = [(entry["found"], entry.get("obligation", {}).get("state")) for entry in body["items"]]
    assert found == [(True, "review"), (False, None), (True, "fix")]
    assert {entry["task"]["task_id"] for entry in body["items"] if entry["found"]} == {first, second}


def test_a_review_2_defect_needs_a_merged_fix_pull_request_of_the_task(checkpoints: Checkpoints) -> None:
    """#1103: merged with an open Review 2 defect. The review is there, the fix is pending ("merged, fix pending")
    until a later pull request of the task merges - also when a newer Review 2 of the merged head says clean."""
    task, session = checkpoints.outbox.session()
    assert link(checkpoints, session)[0] == 200
    idle(checkpoints, task, session)
    owed = obligation(report(checkpoints, merged(session, review2="defects"))[1])
    assert owed["state"] == "fix"
    assert obligation(report(checkpoints, merged(session))[1])["state"] == "fix"  # a defect seen once stays owed
    # the fix pull request is opened: the task waits for its merge
    assert link(checkpoints, session, tag=OTHER)[0] == 200
    assert report(checkpoints, item(session, "open", tag=OTHER))[1]["items"][0]["task"]["waiting"] == "pulls_open"
    [entry] = listed(checkpoints, "obligation")
    assert entry["obligation"]["state"] == "fix"
    _status, body = report(checkpoints, merged(session, tag=OTHER))
    assert body["items"][0]["task"] == {"task_id": task, "state": "completed"}
    first = next(entry for entry in listed(checkpoints) if entry["tag"] == TAG)
    assert first["obligation"]["state"] == "met"
    assert first["obligation"]["fix"] == {"epoch": 1, "tag": OTHER}
    assert [row[1] for row in steps(checkpoints)] == ["facts", "facts", "fixed", "met"]
    assert steps(checkpoints)[2][4] == OTHER


@pytest.mark.parametrize(
    ("review1", "review2", "state"),
    [
        ("missing", "missing", "review"),
        ("stale", "clean", "review"),  # #947, #1137: reviews of an older head
        ("ok", "stale", "review"),
        ("ok", "model", "review"),  # #1087: Review 2 of another model than the rules name
        ("ok", "unread", "review"),
        ("ok", "waived", "review"),  # an older runner's word for a one-review opener: no Review 2 (ADR-1153)
        ("ok", "defects", "fix"),
    ],
)
def test_every_incomplete_review_opens_its_state(
    checkpoints: Checkpoints, review1: str, review2: str, state: str
) -> None:
    _task, session = checkpoints.outbox.session()
    assert link(checkpoints, session)[0] == 200
    assert obligation(report(checkpoints, merged(session, review1, review2))[1])["state"] == state


def test_an_older_device_without_facts_opens_nothing_and_an_open_obligation_keeps_its_facts(
    checkpoints: Checkpoints,
) -> None:
    task, session = checkpoints.outbox.session()
    assert link(checkpoints, session)[0] == 200
    assert link(checkpoints, session, tag=OTHER)[0] == 200
    idle(checkpoints, task, session)
    assert "obligation" not in report(checkpoints, item(session, tag=OTHER))[1]["items"][0]
    owed = obligation(report(checkpoints, merged(session, review2="missing"))[1])
    # a report without facts (a read that did not happen) changes nothing; an instruction of another obligation either
    found = report(checkpoints, {**item(session), "instructed": OTHER_ID})[1]
    assert obligation(found) == owed
    assert [row[1] for row in steps(checkpoints)] == ["facts"]
    # a fix merged before the obligation opened is no fix of it
    assert obligation(report(checkpoints, merged(session, review2="defects"))[1])["state"] == "fix"


def test_an_obligation_of_a_closed_task_is_kept_and_listed(checkpoints: Checkpoints) -> None:
    """A person closed the task before the merge: the obligation is still recorded and listed for the owner."""
    task, session = checkpoints.outbox.session()
    assert link(checkpoints, session)[0] == 200
    assert checkpoints.scene.writer.browser.post(f"/v1/tasks/{task}/close", json={}).status_code == 200
    _status, body = report(checkpoints, merged(session, review2="missing"))
    assert body["items"][0]["task"] == {"task_id": task, "state": "closed"}
    assert obligation(body)["state"] == "review"
    assert [entry["tag"] for entry in listed(checkpoints, "obligation")] == [TAG]


def test_the_hub_never_changes_or_removes_an_obligation(checkpoints: Checkpoints) -> None:
    _task, session = checkpoints.outbox.session()
    assert link(checkpoints, session)[0] == 200
    report(checkpoints, merged(session, review2="missing"))
    desk = checkpoints.outbox.desk
    for statement in (
        "DELETE FROM hub.merge_obligation_step",
        "UPDATE hub.merge_obligation_step SET kind = 'met'",
        "DELETE FROM hub.merge_obligation",
    ):
        # the hub's role may only add rows (the grant), and the triggers refuse every change of anybody (E-66);
        # `tests/platform/hub/storage/test_history.py` proves the triggers with the owner
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            desk.execute(statement)


def test_malformed_facts_are_refused(checkpoints: Checkpoints) -> None:
    _task, session = checkpoints.outbox.session()
    for body in (
        merged(session, review2="fine"),
        {**merged(session), "reviews": {"review1": "ok"}},
        merged(session, instructed="not-a-uuid"),
        merged(session, pull={"repo": "no-slash", "number": 1}),
        merged(session, pull={"repo": REPO, "number": 0}),
    ):
        status, found = report(checkpoints, body, extensions=NOT_CONTRACT)
        assert status == 400, found


# --- the hub's own state of the core pull requests (ADR-1137) ---

REPO = "octo-org/hello"
HEAD = "c" * 40
Review = tuple[int, str | None, bool]
"""`(count, result of the newest, on the head)` of a run in `hub.core_pull` (ADR-1137 section 5)."""
NONE: Review = (0, None, False)
CLEAN: Review = (1, "no_defect", True)
FOUND: Review = (1, "defects", True)
OLD: Review = (1, "no_defect", False)


def org_of(checkpoints: Checkpoints, task: str) -> Any:
    return checkpoints.outbox.desk.rows("SELECT org_id FROM hub.task WHERE id = %s", task)[0][0]


def core_repo(checkpoints: Checkpoints, task: str, full_name: str = REPO) -> UUID:
    """A listed core repository of the task's organization (`pulls.sync_repos` writes them)."""
    repo = UUID(str(new_id()))
    now = checkpoints.outbox.hub.clock()
    checkpoints.outbox.desk.execute(
        "INSERT INTO hub.core_repo (id, org_id, full_name, listed_at) VALUES (%s, %s, %s, %s)",
        repo,
        org_of(checkpoints, task),
        full_name,
        now,
    )
    return repo


def core_pull(
    checkpoints: Checkpoints,
    repo: UUID,
    number: int,
    *,
    review1: Review = CLEAN,
    review2: Review = CLEAN,
    state: str = "merged",
    base: str = "develop",
    release: bool = False,
) -> None:
    """The hub's row of a core pull request as the reader of ADR-1137 writes it, and its change `merged`."""
    desk, now = checkpoints.outbox.desk, checkpoints.outbox.hub.clock()
    org = desk.rows("SELECT org_id FROM hub.core_repo WHERE id = %s", repo)[0][0]
    desk.execute(
        "INSERT INTO hub.core_pull (id, org_id, repo_id, number, title, author, draft, state, base, head, head_sha,"
        " created_at, updated_at, merged_at, review1_count, review1_result, review1_on_head, review2_count,"
        " review2_result, review2_on_head, class, counted, merge_ready, release, read_at, written_by)"
        " VALUES (%s, %s, %s, %s, 'A change', 'someone', false, %s, %s, 'feature', %s, %s, %s, %s, %s, %s, %s, %s, %s,"
        " %s, 'waiting', false, false, %s, %s, 'read') ON CONFLICT (repo_id, number) DO UPDATE SET"
        " state = EXCLUDED.state, merged_at = EXCLUDED.merged_at, review1_count = EXCLUDED.review1_count,"
        " review1_result = EXCLUDED.review1_result, review1_on_head = EXCLUDED.review1_on_head,"
        " review2_count = EXCLUDED.review2_count, review2_result = EXCLUDED.review2_result,"
        " review2_on_head = EXCLUDED.review2_on_head, read_at = EXCLUDED.read_at",
        new_id(),
        org,
        repo,
        number,
        state,
        base,
        HEAD,
        now,
        now,
        now if state == "merged" else None,
        *review1,
        *review2,
        release,
        now,
    )
    if state == "merged":
        desk.execute(
            "INSERT INTO hub.core_pull_change (id, org_id, repo_id, number, at, kind, to_value, cause)"
            " VALUES (%s, %s, %s, %s, %s, 'merged', 'merged', 'read')",
            new_id(),
            org,
            repo,
            number,
            now,
        )


def core_task(checkpoints: Checkpoints, repo: UUID, number: int, task: str) -> None:
    """The task link of a core pull request by its title (ADR-1137 section 6)."""
    checkpoints.outbox.desk.execute(
        "INSERT INTO hub.core_pull_task (id, org_id, repo_id, number, task_id, source, at)"
        " VALUES (%s, %s, %s, %s, %s, 'title', %s)",
        new_id(),
        org_of(checkpoints, task),
        repo,
        number,
        task,
        checkpoints.outbox.hub.clock(),
    )


def sweep(checkpoints: Checkpoints) -> int:
    """One pass of the job `pulls.merge_obligations`."""
    checkpoints.outbox.hub.clock.advance(1)
    return obligations.sweep_job(checkpoints.outbox.hub)


def owed_of(checkpoints: Checkpoints, task: str) -> list[obligations.Obligation]:
    with checkpoints.outbox.hub.pool.connection() as connection:
        return obligations.of_task(connection, UUID(task))


def kept(checkpoints: Checkpoints) -> list[tuple[Any, ...]]:
    return [
        tuple(row)
        for row in checkpoints.outbox.desk.rows(
            "SELECT o.task_id::text, o.epoch, o.tag, o.repo_id, o.number FROM hub.merge_obligation o"
            " ORDER BY o.opened_at"
        )
    ]


def kinds(checkpoints: Checkpoints) -> list[tuple[Any, ...]]:
    return [
        tuple(row)
        for row in checkpoints.outbox.desk.rows(
            "SELECT s.kind, s.source, s.review1, s.review2, s.tag, s.number FROM hub.merge_obligation_step s"
            " JOIN hub.merge_obligation o ON o.id = s.obligation_id ORDER BY o.opened_at, s.seq"
        )
    ]


def test_the_hub_opens_an_obligation_of_a_core_pull_request_merged_without_review_1(checkpoints: Checkpoints) -> None:
    """A core pull request merged on GitHub without any Review 1: the hub's own state (ADR-1137) opens the obligation
    for the responsible task, which is not done meanwhile. The device's report of the same pull request names it in
    the clear and joins the one obligation; its facts - which know the model of Review 2 - close it."""
    task, session = checkpoints.outbox.session()
    repo = core_repo(checkpoints, task)
    assert link(checkpoints, session)[0] == 200
    idle(checkpoints, task, session)
    core_pull(checkpoints, repo, 7, review1=NONE, review2=NONE)
    core_task(checkpoints, repo, 7, task)
    assert sweep(checkpoints) == 1
    assert kept(checkpoints) == [(task, None, None, repo, 7)]
    assert kinds(checkpoints) == [("facts", "hub", "missing", "missing", None, None)]
    # the task is not done: a report without facts (an older device) finds the obligation of the task open
    status, body = report(checkpoints, item(session))
    assert status == 200
    assert body["items"][0]["task"] == {"task_id": task, "state": "open", "waiting": "obligation"}
    assert body["core_repos"] == [REPO]
    assert "obligation" not in body["items"][0]  # not yet attached to the link
    # the next pass changes nothing
    assert sweep(checkpoints) == 1
    assert len(kinds(checkpoints)) == 1
    # the device reads the facts and names the core pull request: the link joins the obligation, which orders the
    # instruction; Review 1 still missing
    status, body = report(
        checkpoints, merged(session, "missing", "missing", pull={"repo": "Octo-Org/hello", "number": 7})
    )
    owed = obligation(body)
    assert (owed["state"], owed["instruct"]) == ("review", True)
    assert kept(checkpoints) == [(task, None, None, repo, 7)]
    assert [row[:2] for row in kinds(checkpoints)] == [("facts", "hub"), ("linked", None), ("facts", "device")]
    [entry] = listed(checkpoints, "obligation")
    assert entry["obligation"]["state"] == "review"
    # Review 1 posted: Review 2 is still owed - `waived`, an older runner's word for a one-review opener, is none
    status, body = report(checkpoints, merged(session, "ok", "waived", pull={"repo": REPO, "number": 7}))
    assert obligation(body)["state"] == "review"
    # Review 2 posted and clean: the device's facts decide, the obligation is met
    status, body = report(checkpoints, merged(session, "ok", "clean", pull={"repo": REPO, "number": 7}))
    assert body["items"][0]["task"] == {"task_id": task, "state": "completed"}
    assert obligation(body)["state"] == "met"
    assert sweep(checkpoints) == 0


def test_an_outside_merge_without_review_2_opens_an_obligation_whatever_one_review_authors_says(
    checkpoints: Checkpoints,
) -> None:
    """The incident: a core pull request into develop by an opener listed in `one_review_authors` (the account that
    opens the platform's pull requests) merged on GitHub with Review 1 only. The hub's job opens the obligation for
    the responsible task - `one_review_authors` waives no Review 2 (ADR-1153) - and only Review 2 of the merged head
    meets it."""
    task, session = checkpoints.outbox.session()
    repo = core_repo(checkpoints, task)
    idle(checkpoints, task, session)
    core_pull(checkpoints, repo, 7, review1=CLEAN, review2=NONE)
    core_task(checkpoints, repo, 7, task)
    assert sweep(checkpoints) == 1
    assert kept(checkpoints) == [(task, None, None, repo, 7)]
    assert kinds(checkpoints) == [("facts", "hub", "ok", "missing", None, None)]
    [found] = owed_of(checkpoints, task)
    assert found.state == "review"
    core_pull(checkpoints, repo, 7, review1=CLEAN, review2=CLEAN)  # Review 2 of the merged head, clean
    assert sweep(checkpoints) == 0
    [found] = owed_of(checkpoints, task)
    assert found.state == "met"
    assert [row[0] for row in kinds(checkpoints)] == ["facts", "facts", "met"]


def test_a_review_2_defect_at_a_merged_core_head_needs_a_merged_core_fix(checkpoints: Checkpoints) -> None:
    """#1103 on a core repository: merged with a Review 2 of the merged head that found a defect. Only a later core
    pull request of the same task into the same base that merged meets it - a clean Review 2 alone does not."""
    task, _session = checkpoints.outbox.session()
    repo = core_repo(checkpoints, task)
    core_pull(checkpoints, repo, 7, review2=FOUND)
    core_task(checkpoints, repo, 7, task)
    assert sweep(checkpoints) == 1
    [found] = owed_of(checkpoints, task)
    assert found.state == "fix"
    core_pull(checkpoints, repo, 7)  # a newer Review 2 says clean: the defect stays owed
    assert sweep(checkpoints) == 1
    # a pull request of another task, and one of the task into another base, fix nothing
    other, _other_session = checkpoints.outbox.session()
    core_pull(checkpoints, repo, 8)
    core_task(checkpoints, repo, 8, other)
    core_pull(checkpoints, repo, 9, base="staging")
    core_task(checkpoints, repo, 9, task)
    assert sweep(checkpoints) == 1
    # the fix pull request of the task merged
    core_pull(checkpoints, repo, 10)
    core_task(checkpoints, repo, 10, task)
    assert sweep(checkpoints) == 0
    [found] = owed_of(checkpoints, task)
    assert (found.state, found.fix) == ("met", 10)
    assert [row[0] for row in kinds(checkpoints)] == ["facts", "facts", "fixed", "met"]
    assert kinds(checkpoints)[2][5] == 10


@pytest.mark.parametrize(
    "case",
    [
        (CLEAN, CLEAN, "develop", False, "merged", True),  # complete and clean
        (OLD, CLEAN, "develop", False, "merged", True),  # a later Markdown-only change may keep it: the device decides
        (NONE, NONE, "staging", False, "merged", True),  # a base without A38 reviews
        (NONE, NONE, "develop", True, "merged", True),  # a release pull request keeps its own rules
        (NONE, NONE, "develop", False, "open", True),  # not merged
        (NONE, NONE, "develop", False, "merged", False),  # no task to instruct
    ],
)
def test_the_hub_opens_nothing_where_its_facts_do_not_decide(
    checkpoints: Checkpoints, case: tuple[Review, Review, str, bool, str, bool]
) -> None:
    """`case`: Review 1, Review 2, the base, a release pull request, the state, a task link."""
    review1, review2, base, release, state, linked = case
    task, _session = checkpoints.outbox.session()
    repo = core_repo(checkpoints, task)
    core_pull(checkpoints, repo, 7, review1=review1, review2=review2, base=base, release=release, state=state)
    if state == "open":  # a merge the hub recorded but whose row says otherwise is not read as merged
        checkpoints.outbox.desk.execute(
            "INSERT INTO hub.core_pull_change (id, org_id, repo_id, number, at, kind, to_value, cause)"
            " VALUES (%s, %s, %s, 7, %s, 'merged', 'merged', 'read')",
            new_id(),
            org_of(checkpoints, task),
            repo,
            checkpoints.outbox.hub.clock(),
        )
    if linked:
        core_task(checkpoints, repo, 7, task)
    assert sweep(checkpoints) == 0
    assert kept(checkpoints) == []


def test_one_merge_has_one_obligation_when_the_device_reports_first(checkpoints: Checkpoints) -> None:
    """The device reports the merge first, naming the core pull request: the obligation names both, and the hub's
    later facts join it instead of opening a second one; the device's facts decide its state."""
    task, session = checkpoints.outbox.session()
    repo = core_repo(checkpoints, task)
    assert link(checkpoints, session)[0] == 200
    owed = obligation(report(checkpoints, merged(session, "ok", "model", pull={"repo": REPO, "number": 7}))[1])
    assert owed["state"] == "review"
    core_pull(checkpoints, repo, 7, review1=NONE, review2=FOUND)
    core_task(checkpoints, repo, 7, task)
    assert sweep(checkpoints) == 1
    assert kept(checkpoints) == [(task, 1, TAG, repo, 7)]
    assert [row[:2] for row in kinds(checkpoints)] == [("facts", "device"), ("facts", "hub")]
    # the hub's Review 2 with a defect is a defect seen: once the device reads both reviews, the fix is owed
    assert obligation(report(checkpoints, merged(session, pull={"repo": REPO, "number": 7}))[1])["state"] == "fix"


def test_a_pull_request_of_another_repository_or_task_stays_apart(checkpoints: Checkpoints) -> None:
    """A `pull` of a repository that is no listed core repository is ignored; a link of another task never joins the
    obligation of the responsible task."""
    task, session = checkpoints.outbox.session()
    other, other_session = checkpoints.outbox.session()
    repo = core_repo(checkpoints, task)
    assert link(checkpoints, session)[0] == 200
    assert link(checkpoints, other_session, tag=OTHER)[0] == 200
    report(checkpoints, merged(session, review2="missing", pull={"repo": "octo-org/elsewhere", "number": 7}))
    assert kept(checkpoints) == [(task, 1, TAG, None, None)]
    core_pull(checkpoints, repo, 7, review1=NONE)
    core_task(checkpoints, repo, 7, task)
    assert sweep(checkpoints) == 1
    report(checkpoints, merged(other_session, review2="missing", tag=OTHER, pull={"repo": REPO, "number": 7}))
    assert sorted(kept(checkpoints), key=str) == sorted(
        [(task, 1, TAG, None, None), (task, None, None, repo, 7), (other, 1, OTHER, None, None)], key=str
    )


def test_the_hub_names_the_bases_the_approval_policy_asks_reviews_for(repo_root: Any) -> None:
    """`REVIEWED_BASES` equals the bases of the shipped approval policy whose reviews are `a38` (the hub may not import
    the runner)."""
    policy = json.loads((repo_root / "src/agent_runner/github/approval-policy.json").read_text("utf-8"))
    bases = sorted(name for name, base in policy["bases"].items() if base.get("reviews") == "a38")
    assert sorted(obligations.REVIEWED_BASES) == bases
