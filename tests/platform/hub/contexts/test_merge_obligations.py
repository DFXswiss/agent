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
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import psycopg
import pytest

from agent_hub.agents import acceptance, review2_fallback
from agent_hub.automerge.rules import policy
from agent_hub.crypto import context
from agent_hub.db.pool import transaction
from agent_hub.pulls import handoff, result_rows, store
from agent_hub.pulls.graphql import Comment, Pull
from agent_hub.tasks import obligations
from tests.platform.fixtures.a38_review_comments import generate as reviews
from tests.platform.hub.contexts.support import NOT_CONTRACT, WK, Checkpoints, error, link_pass
from tests.platform.hub.contexts.test_pr_links import OTHER, TAG, links
from tests.platform.hub.contexts.test_pr_links import post as link
from tests.platform.hub.contexts.test_pr_outcomes import answer, idle, item, report, task_row
from tests.platform.hub.held_lock import brief, held, passes_until, queued
from tests.platform.hub.orgs.support import new_id

OTHER_ID = "01930033-0000-7000-8000-000000000099"
"""An obligation the link does not have."""
LIVE_TASKS, LIVE_PULLS = review2_fallback.task_models, review2_fallback.unstartable_pulls
"""The live reads of ADR-1882's second amendment of 2026-12-23."""


@pytest.fixture(autouse=True)
def _startable(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every task here can start the preferred Review 2 model, as if its owner held a record of the family; the case of
    a task that cannot is `test_the_answer_names_the_base_model_for_a_task_that_cannot_start_the_preferred_one`."""
    monkeypatch.setattr(review2_fallback, "task_models", lambda _connection, _tasks: {})
    monkeypatch.setattr(review2_fallback, "unstartable_pulls", lambda _connection, _pulls: {})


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
    link_pass(checkpoints)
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
    # the hub names the session to instruct (the task's main session on the reporting device) and asks the device to
    # read the facts again while the reviews are owed
    assert (owed["state"], owed["instruct"], owed["session_id"]) == ("review", True, session)
    assert body["items"][0]["read_reviews"] is True
    assert task_row(checkpoints, task)["state"] == "idle"
    assert [row[:4] for row in steps(checkpoints)] == [(1, "facts", "ok", "missing")]
    # the same facts again change nothing; the device names the instruction it handed, which stops the order
    assert obligation(report(checkpoints, merged(session, review2="missing"))[1])["instruct"] is True
    handed = merged(session, review2="missing", instructed=owed["id"])
    told = {"id": owed["id"], "state": "review", "instruct": False}
    assert obligation(report(checkpoints, handed)[1]) == told
    assert obligation(report(checkpoints, handed)[1]) == told  # recorded once
    assert [row[1] for row in steps(checkpoints)] == ["facts", "instructed"]
    # the owner's list: "merged, review pending"
    [entry] = listed(checkpoints, "obligation")
    assert (entry["tag"], entry["obligation"]["state"], entry["obligation"]["fix"]) == (TAG, "review", None)
    # Review 2 posted at the merged head and clean: met, the task is booked
    status, body = report(checkpoints, merged(session))
    assert body["items"][0]["task"] == {"task_id": task, "state": "completed"}
    assert obligation(body) == {**told, "state": "met"}
    assert "read_reviews" not in body["items"][0]
    assert listed(checkpoints, "obligation") == []
    assert [row[1] for row in steps(checkpoints)] == ["facts", "instructed", "facts", "met"]
    # met stays met: later facts change nothing
    assert obligation(report(checkpoints, merged(session, review2="missing"))[1])["state"] == "met"
    assert [row[1] for row in steps(checkpoints)] == ["facts", "instructed", "facts", "met"]


def test_the_answer_names_the_fallback_model_of_a_task_that_fell_back(checkpoints: Checkpoints) -> None:
    """ADR-1882 amendment of 2026-12-23: where the hub asks the device to read the facts of a merged link
    (`read_reviews`) of a task whose Review 2 fell back to the base's model, the answer names that model
    (`review2_fallback`), so the device's facts count a Review 2 of it; a task without a fallback gets no such
    field."""
    task, session = checkpoints.outbox.session()
    assert link(checkpoints, session)[0] == 200
    idle(checkpoints, task, session)
    status, body = report(checkpoints, merged(session, review2="missing"))
    assert status == 200
    assert body["items"][0]["read_reviews"] is True
    assert "review2_fallback" not in body["items"][0]
    checkpoints.outbox.desk.execute(
        "INSERT INTO hub.review2_fallback (id, task_id, program, preferred, model, reason, created_at)"
        " VALUES (%s, %s, 'codex-app-server', 'gpt-6.3-astra', 'claude-fable-5-2', 'credential', now())",
        new_id(),
        task,
    )
    status, body = report(checkpoints, merged(session, review2="missing"))
    assert status == 200
    assert body["items"][0]["read_reviews"] is True
    assert body["items"][0]["review2_fallback"] == "claude-fable-5-2"


def test_the_answer_names_the_base_model_for_a_task_that_cannot_start_the_preferred_one(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADR-1882 second amendment of 2026-12-23: while the preferred model is in effect, a task whose organization and
    owner hold no record of its family gets the base's model named without a recorded fallback; once its owner holds
    one, nothing is named."""
    monkeypatch.setattr(acceptance, "accepted", lambda program: program == "codex-app-server")
    monkeypatch.setattr(policy, "gates_take_decision", lambda: True)
    monkeypatch.setattr(review2_fallback, "task_models", LIVE_TASKS)
    monkeypatch.setattr(review2_fallback, "unstartable_pulls", LIVE_PULLS)
    task, session = checkpoints.outbox.session()
    assert link(checkpoints, session)[0] == 200
    idle(checkpoints, task, session)
    status, body = report(checkpoints, merged(session, review2="missing"))
    assert status == 200
    assert body["items"][0]["read_reviews"] is True
    assert body["items"][0]["review2_fallback"] == "claude-fable-5-2"
    [(owner,)] = checkpoints.outbox.desk.rows("SELECT owner_id::text FROM hub.task WHERE id = %s", task)
    checkpoints.outbox.desk.execute(
        "INSERT INTO hub.credential (id, owner_id, kind, version, epoch, header_text, ct, sig, updated_at, created_at,"
        " is_primary) VALUES (%s, %s, 'openai_api_key', 1, 1, 'h', %s, %s, now(), now(), true)",
        new_id(),
        owner,
        b"ct",
        bytes(64),
    )
    status, body = report(checkpoints, merged(session, review2="missing"))
    assert status == 200
    assert "review2_fallback" not in body["items"][0]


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


def test_the_single_read_and_the_involvement_read_name_the_obligation(checkpoints: Checkpoints) -> None:
    """ADR-1153 decision 8: what a merge left open is shown where `pr show` and the web read one link - the single read
    `GET .../pr-links/{epoch}/{tag}` and the link of the involvement read (`GET .../pr-involvement/{epoch}/{tag}`, each
    place of `GET /v1/me/pr-involvement`) - as in the rows of the list; null for a link without one."""
    _task, session = checkpoints.outbox.session()
    assert link(checkpoints, session)[0] == 200
    assert link(checkpoints, session, tag=OTHER)[0] == 200
    report(checkpoints, merged(session, review2="missing"), merged(session, tag=OTHER))
    browser, wg = checkpoints.scene.reader.browser, checkpoints.scene.wg
    [row] = [entry for entry in listed(checkpoints) if entry["tag"] == TAG]
    owed = row["obligation"]
    assert owed["state"] == "review"

    def read(path: str, **params: str) -> dict[str, Any]:
        status, body = error(browser.get(path, params=params))
        assert status == 200, body
        return dict(body)

    assert read(f"/v1/workgroups/{wg}/pr-links/1/{TAG}")["obligation"] == owed
    assert read(f"/v1/workgroups/{wg}/pr-links/1/{OTHER}")["obligation"] is None
    assert read(f"/v1/workgroups/{wg}/pr-involvement/1/{TAG}")["link"]["obligation"] == owed
    places = read("/v1/me/pr-involvement", at=f"{wg}.1.{TAG}")["places"]
    assert [place["answer"]["link"]["obligation"] for place in places] == [owed]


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


THIRD = "B" * 42 + "A"
BEFORE = "2026-11-20T00:00:00.000Z"
"""A merge at GitHub before the hub's clock of the tests: before any defect was seen."""


def test_only_a_merge_after_the_defect_was_seen_is_its_fix(checkpoints: Checkpoints) -> None:
    """A pull request of the task that merged while the obligation still waited for its reviews fixes nothing: the
    defect was not known yet. A pull request that merges after the defect was first seen is the fix."""
    _task, session = checkpoints.outbox.session()
    for tag in (TAG, OTHER, THIRD):
        assert link(checkpoints, session, tag=tag)[0] == 200
    assert obligation(report(checkpoints, merged(session, review2="missing"))[1])["state"] == "review"
    report(checkpoints, item(session, tag=OTHER, at=BEFORE))  # an unrelated merge while Review 2 was owed
    assert obligation(report(checkpoints, merged(session, review2="defects"))[1])["state"] == "fix"
    report(checkpoints, merged(session, tag=THIRD))
    first = next(entry for entry in listed(checkpoints) if entry["tag"] == TAG)
    assert (first["obligation"]["state"], first["obligation"]["fix"]) == ("met", {"epoch": 1, "tag": THIRD})


def test_a_fix_opened_before_the_first_report_counts_once_it_merges_after_the_defect(checkpoints: Checkpoints) -> None:
    """The fix pull request was opened between the merge and the first report of the merge: it counts, since its merge
    comes after the defect was seen."""
    _task, session = checkpoints.outbox.session()
    assert link(checkpoints, session)[0] == 200
    assert link(checkpoints, session, tag=OTHER)[0] == 200  # opened before the obligation
    assert obligation(report(checkpoints, merged(session, review2="defects"))[1])["state"] == "fix"
    report(checkpoints, merged(session, tag=OTHER))
    first = next(entry for entry in listed(checkpoints) if entry["tag"] == TAG)
    assert (first["obligation"]["state"], first["obligation"]["fix"]) == ("met", {"epoch": 1, "tag": OTHER})


def test_a_core_pull_request_merged_before_the_defect_was_seen_is_no_fix(checkpoints: Checkpoints) -> None:
    task, _session = checkpoints.outbox.session()
    repo = core_repo(checkpoints, task)
    core_pull(checkpoints, repo, 11)  # merged first, into the same base
    core_task(checkpoints, repo, 11, task)
    core_pull(checkpoints, repo, 7, review2=FOUND)
    core_task(checkpoints, repo, 7, task)
    assert sweep(checkpoints) == 1
    [found] = owed_of(checkpoints, task)
    assert (found.state, found.fix) == ("fix", None)
    assert found.defect_at is not None


@pytest.mark.parametrize(
    ("review1", "review2", "state"),
    [
        ("missing", "missing", "review"),
        ("stale", "clean", "review"),  # #947, #1137: reviews of an older head
        ("ok", "stale", "review"),
        ("ok", "model", "review"),  # #1087: Review 2 of another model than the rules name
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
    assert "obligation" not in report(checkpoints, item(session, tag=OTHER, at=BEFORE))[1]["items"][0]
    owed = obligation(report(checkpoints, merged(session, review2="missing"))[1])
    # a report without facts (a read that did not happen) changes nothing; an instruction of another obligation either
    found = report(checkpoints, {**item(session), "instructed": OTHER_ID})[1]
    assert obligation(found) == owed
    assert [row[1] for row in steps(checkpoints)] == ["facts"]
    # a pull request merged before the defect was seen is no fix of it
    assert obligation(report(checkpoints, merged(session, review2="defects"))[1])["state"] == "fix"


def reviews_kept(checkpoints: Checkpoints) -> list[tuple[Any, ...]]:
    return [
        tuple(row)
        for row in checkpoints.outbox.desk.rows(
            "SELECT tag, seq, review1, review2 FROM hub.merge_review ORDER BY tag, seq"
        )
    ]


def test_a_merge_whose_facts_were_never_read_keeps_the_task_open(checkpoints: Checkpoints) -> None:
    """The first round of a device after its restart: the merge is reported before the device read its facts
    (`unread`). The absence of facts is no clean review: the task stays open (`reviews`), the hub asks for the facts,
    opens nothing and instructs nobody; the facts the device then reads decide."""
    task, session = checkpoints.outbox.session()
    assert link(checkpoints, session)[0] == 200
    idle(checkpoints, task, session)
    for _round in range(2):
        status, body = report(checkpoints, merged(session, "unread", "unread"))
        assert status == 200
        assert body["items"][0] == {**answer(TAG, task, "open", "reviews"), "read_reviews": True}
        assert task_row(checkpoints, task)["state"] == "idle"
    assert steps(checkpoints) == []
    # the link waits for its facts; the second report of the merge is kept once (`obligations.confirmed`)
    assert reviews_kept(checkpoints) == [(TAG, 1, None, None), (TAG, 2, None, None)]
    # one word unread (also a review ancestry the guard could not read), or `none` for one review only, is no read
    # fact either: no obligation opens on it
    for facts in (("ok", "unread"), ("unread", "missing"), ("none", "clean")):
        assert report(checkpoints, merged(session, *facts))[1]["items"][0]["task"]["waiting"] == "reviews"
    assert steps(checkpoints) == []
    assert reviews_kept(checkpoints) == [(TAG, 1, None, None), (TAG, 2, None, None)]
    # the facts arrive, complete and clean: the task is booked
    status, body = report(checkpoints, merged(session))
    assert body["items"][0] == answer(TAG, task, "completed")
    read = [(TAG, 1, None, None), (TAG, 2, None, None), (TAG, 3, "ok", "clean")]
    assert reviews_kept(checkpoints) == read
    # a later report without read facts (the device started again) keeps what was read and asks for nothing
    body = report(checkpoints, merged(session, "unread", "unread"))[1]
    assert "read_reviews" not in body["items"][0]
    assert reviews_kept(checkpoints) == read


def test_a_merge_into_a_base_without_a38_reviews_opens_nothing(checkpoints: Checkpoints) -> None:
    """Both words `none`: the base's rule asks no A38 reviews (a release pull request, a repository the approval
    policy does not serve); the hub decides that nothing is owed."""
    task, session = checkpoints.outbox.session()
    assert link(checkpoints, session)[0] == 200
    idle(checkpoints, task, session)
    assert report(checkpoints, merged(session, "none", "none")) == (200, {"items": [answer(TAG, task, "completed")]})
    assert steps(checkpoints) == []
    assert reviews_kept(checkpoints) == [(TAG, 1, "none", "none")]


def test_facts_not_read_change_no_obligation(checkpoints: Checkpoints) -> None:
    """An open obligation keeps its facts when a report carries none read (a restart of the device); the hub asks
    for the facts again while the reviews are owed."""
    _task, session = checkpoints.outbox.session()
    assert link(checkpoints, session)[0] == 200
    owed = obligation(report(checkpoints, merged(session, review2="missing"))[1])
    body = report(checkpoints, merged(session, "unread", "unread"))[1]
    assert obligation(body)["state"] == owed["state"] == "review"
    assert body["items"][0]["read_reviews"] is True
    assert [row[1] for row in steps(checkpoints)] == ["facts"]


def test_an_answer_asks_for_a_bounded_number_of_facts(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch
) -> None:
    """At most `FACTS_PER_ANSWER` merged links per answer; an older device (no `reviews`) is asked for none."""
    monkeypatch.setattr(obligations, "FACTS_PER_ANSWER", 1)
    task, session = checkpoints.outbox.session()
    assert link(checkpoints, session)[0] == 200
    assert link(checkpoints, session, tag=OTHER)[0] == 200
    unread = ("unread", "unread")
    body = report(checkpoints, item(session, tag=OTHER), merged(session, *unread), merged(session, *unread, tag=OTHER))[
        1
    ]
    assert ["read_reviews" in entry for entry in body["items"]] == [False, True, False]
    assert body["items"][0]["task"] == {"task_id": task, "state": "open", "waiting": "reviews"}


def test_a_link_never_read_is_asked_before_the_re_reads(checkpoints: Checkpoints) -> None:
    """Review 2 of #1153: more re-read links than `FACTS_PER_ANSWER` (obligations waiting for their reviews) ahead of
    a link whose facts were never read: the never-read link is asked first, then re-reads up to the bound."""
    _task, session = checkpoints.outbox.session()
    reread = [context.pr_link_tag(context.pr_link_key(WK), "example-org/example-repo", 100 + n) for n in range(11)]
    for tag in reread:
        assert link(checkpoints, session, tag=tag)[0] == 200
        assert obligation(report(checkpoints, merged(session, review2="missing", tag=tag))[1])["state"] == "review"
    assert link(checkpoints, session, tag=OTHER)[0] == 200
    unread = ("unread", "unread")
    sent = [*(merged(session, *unread, tag=tag) for tag in reread), merged(session, *unread, tag=OTHER)]
    asked = ["read_reviews" in entry for entry in report(checkpoints, *sent)[1]["items"]]
    assert asked[-1] is True  # never read: first, though it comes last
    assert sum(asked) == obligations.FACTS_PER_ANSWER == 10
    assert asked[:9] == [True] * 9  # then the re-reads in the order asked
    assert asked[9:11] == [False, False]


def test_every_page_names_the_core_repositories_of_the_devices_organizations(checkpoints: Checkpoints) -> None:
    """Review 2 of #1153: a report goes in pages; a page without an item of an organization of the device (here only
    an item of no link) still names that organization's core repositories, so the device's newest list never drops
    one and a merged core pull request is named in the clear on every page."""
    task, session = checkpoints.outbox.session()
    core_repo(checkpoints, task)
    assert link(checkpoints, session)[0] == 200
    status, first = report(checkpoints, merged(session, "unread", "unread"))
    assert (status, first["core_repos"]) == (200, [REPO])
    status, second = report(checkpoints, item(session, tag=OTHER))  # no link: no organization of an item
    assert second["items"][0]["found"] is False
    assert second["core_repos"] == [REPO]


def test_the_instruction_names_a_session_only_on_the_reporting_device(checkpoints: Checkpoints) -> None:
    task, session = checkpoints.outbox.session()
    assert link(checkpoints, session)[0] == 200
    report(checkpoints, merged(session, review2="missing"))
    elsewhere = UUID(str(new_id()))
    with checkpoints.outbox.hub.pool.connection() as connection:
        [owed] = obligations.of_task(connection, UUID(task))
        assert obligations.main_session(connection, UUID(task), elsewhere) is None
        assert obligations.answer(connection, owed, elsewhere) == {
            "id": str(owed.id),
            "state": "review",
            "instruct": True,
        }
        assert obligations.answer(connection, None, elsewhere) is None
        assert obligations.holds(connection, UUID(task)) == "obligation"


def test_a_conflict_of_two_requests_opens_one_obligation(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Another request opened the obligation of the same link or core pull request first: `_open` answers None and
    the caller reads the one that exists; when it cannot read one either, nothing is opened."""
    task, session = checkpoints.outbox.session()
    repo = core_repo(checkpoints, task)
    assert link(checkpoints, session)[0] == 200
    report(checkpoints, merged(session, review2="missing"))
    now = checkpoints.outbox.hub.clock()
    with checkpoints.outbox.hub.pool.connection() as connection:
        [owed] = obligations.of_task(connection, UUID(task))
        owner = (owed.org_id, owed.wg_id, owed.task_id)
        assert obligations._open(connection, owner, (1, TAG), None, now) is None
        link_of = obligations.Link(*owner, 1, OTHER)
        monkeypatch.setattr(obligations, "_open", lambda *args: None)
        assert obligations.observe(connection, link_of, obligations.Facts("ok", "missing"), now) is None
        # the core pull request: a merge the reader recorded, its obligation opened meanwhile by another pass
        core_pull(checkpoints, repo, 7, review1=NONE)
        core_task(checkpoints, repo, 7, task)
        assert obligations.observe_core(connection, (repo, 7), now) is None
        connection.rollback()


def test_the_hub_reads_every_word_of_its_review_state() -> None:
    """`core_facts` of `hub.core_pull` (ADR-1137 section 5): a result it could not parse is `unread`, a review of an
    older head `stale`; and the view of an obligation whose fix is a core pull request names its number."""
    assert obligations.core_facts((1, "no_defect", True, 1, "invalid", True)) == obligations.Facts("ok", "unread")
    assert obligations.core_facts((1, None, True, 1, "no_defect", False)) == obligations.Facts("unread", "stale")
    assert obligations.core_facts((1, "no_defect", False, 0, None, False)) == obligations.Facts("stale", "missing")
    # a Review 1 with defects at the head is no Review 1 that counts: `unread`, never `ok`
    assert obligations.core_facts((1, "defects", True, 1, "no_defect", True)) == obligations.Facts("unread", "clean")
    assert obligations.core_facts((1, "defects", False, 1, "defects", True)) == obligations.Facts("unread", "defects")
    at = datetime(2026, 12, 14, tzinfo=UTC)
    some = UUID(int=1)
    owed = obligations.Obligation(some, some, some, some, None, (some, 7), at, None, None, True, 10, False, True, 3)
    assert obligations.view(owed) == {"state": "met", "opened_at": "2026-12-14T00:00:00.000Z", "fix": {"number": 10}}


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
        merged(session, review2="waived"),  # no word for a waived Review 2: one_review_authors waives none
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
    written_by: str = "read",
) -> None:
    """The hub's row of a core pull request as the reader of ADR-1137 writes it (`written_by`), and its change
    `merged`."""
    desk, now = checkpoints.outbox.desk, checkpoints.outbox.hub.clock()
    org = desk.rows("SELECT org_id FROM hub.core_repo WHERE id = %s", repo)[0][0]
    desk.execute(
        "INSERT INTO hub.core_pull (id, org_id, repo_id, number, title, author, draft, state, base, head, head_sha,"
        " created_at, updated_at, merged_at, review1_count, review1_result, review1_on_head, review2_count,"
        " review2_result, review2_on_head, class, counted, merge_ready, release, read_at, written_by, delivery_seq)"
        " VALUES (%s, %s, %s, %s, 'A change', 'someone', false, %s, %s, 'feature', %s, %s, %s, %s, %s, %s, %s, %s, %s,"
        " %s, 'waiting', false, false, %s, %s, %s, %s) ON CONFLICT (repo_id, number) DO UPDATE SET"
        " state = EXCLUDED.state, merged_at = EXCLUDED.merged_at, review1_count = EXCLUDED.review1_count,"
        " review1_result = EXCLUDED.review1_result, review1_on_head = EXCLUDED.review1_on_head,"
        " review2_count = EXCLUDED.review2_count, review2_result = EXCLUDED.review2_result,"
        " review2_on_head = EXCLUDED.review2_on_head, read_at = EXCLUDED.read_at, written_by = EXCLUDED.written_by,"
        " delivery_seq = EXCLUDED.delivery_seq",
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
        written_by,
        1 if written_by == "delivery" else None,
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
    # Review 1 posted: Review 2 is still owed, also for an opener of `one_review_authors`
    status, body = report(checkpoints, merged(session, "ok", "missing", pull={"repo": REPO, "number": 7}))
    assert obligation(body)["state"] == "review"
    # Review 2 posted and clean: the device's facts decide, the obligation is met
    status, body = report(checkpoints, merged(session, "ok", "clean", pull={"repo": REPO, "number": 7}))
    assert body["items"][0]["task"] == {"task_id": task, "state": "completed"}
    assert obligation(body)["state"] == "met"
    assert sweep(checkpoints) == 0


def test_a_held_audit_lock_neither_holds_the_job_nor_loses_an_obligation(checkpoints: Checkpoints) -> None:
    """ADR-4716 section 7: a merge that owes something new is left over within a moment and booked by the next pass;
    once it is booked, a pass that would write nothing asks for no lock at all."""
    task, session = checkpoints.outbox.session()
    repo = core_repo(checkpoints, task)
    assert link(checkpoints, session)[0] == 200
    idle(checkpoints, task, session)
    core_pull(checkpoints, repo, 7, review1=NONE, review2=NONE)
    core_task(checkpoints, repo, 7, task)
    pool = checkpoints.outbox.hub.pool
    with held(pool):
        assert brief(lambda: sweep(checkpoints)) == 0
    assert kinds(checkpoints) == []
    assert obligations.SWEEP.left() == {(repo, 7): 1}
    assert sweep(checkpoints) == 1
    assert kinds(checkpoints) == [("facts", "hub", "missing", "missing", None, None)]
    assert obligations.SWEEP.left() == {}
    with held(pool), held(pool, obligations.LOCK_KEY):
        assert brief(lambda: sweep(checkpoints)) == 1
        assert obligations.SWEEP.left() == {}


def _moves_before(connection: Any, pull: obligations.Pull) -> tuple[bool, obligations.Obligation | None]:
    """`obligations.moves` of one pull request as it was before the pass looked at several together."""
    row = connection.execute(obligations._CORE_PULL, pull).fetchone()
    if row is None or row[0] != "merged" or row[2] or row[1] not in obligations.REVIEWED_BASES or not row[10]:
        return False, None
    facts = obligations._hub_facts(connection, pull, row)
    found = obligations.find_pull(connection, pull)
    if found is None:
        return facts.decisive and connection.execute(obligations._RESPONSIBLE, pull).fetchone() is not None, None
    if not found.met and facts != found.hub:
        return True, found
    owed = obligations.of_task(connection, found.task_id)
    fixes = obligations._fixes_sent(connection, owed)()
    return any(not each.met and (each.id in fixes or each.state == obligations.MET) for each in owed), found


def test_a_look_at_many_pull_requests_answers_as_one_look_each(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADR-1191: the pass looks at many pull requests in a fixed number of statements, with the answers of one look per
    pull request, and a pass cut into pieces counts the same obligations."""
    task, session = checkpoints.outbox.session()
    repo = core_repo(checkpoints, task)
    assert link(checkpoints, session)[0] == 200
    idle(checkpoints, task, session)
    stale: Review = (1, "no_defect", False)
    defect: Review = (1, "defects", True)
    reviews = [(CLEAN, CLEAN), (NONE, NONE), (CLEAN, NONE), (CLEAN, defect), (stale, CLEAN), (defect, CLEAN)]
    for place, (review1, review2) in enumerate(reviews):
        for number in (10 + place, 20 + place, 30 + place):
            core_pull(checkpoints, repo, number, review1=review1, review2=review2)
        core_task(checkpoints, repo, 10 + place, task)  # booked by the pass below
    core_pull(checkpoints, repo, 40, review1=NONE, state="open")
    core_pull(checkpoints, repo, 41, review1=NONE, base="main")
    core_pull(checkpoints, repo, 42, review1=NONE, release=True)
    core_pull(checkpoints, repo, 43, review1=NONE, written_by="delivery")
    open_ones = sweep(checkpoints)
    assert open_ones > 0
    for place in range(len(reviews)):
        core_task(checkpoints, repo, 20 + place, task)  # owed, not booked yet; those from 30 on have no task
    core_pull(checkpoints, repo, 11, review1=CLEAN, review2=NONE)  # booked, and its facts moved since
    pulls = [(repo, number) for number in (*range(10, 16), *range(20, 26), *range(30, 36), *range(40, 45))]

    class Counted:
        statements = 0

        def __init__(self, connection: Any) -> None:
            self.connection = connection

        def execute(self, *args: Any, **options: Any) -> Any:
            self.statements += 1
            return self.connection.execute(*args, **options)

    with checkpoints.outbox.hub.pool.connection() as connection:
        counted: Any = Counted(connection)
        found = obligations.moves(counted, pulls)
        assert found == {pull: _moves_before(connection, pull) for pull in pulls}
        assert obligations.moves(connection, []) == {}
    assert counted.statements <= 9
    writing = {number for (_repo, number), (writes, _found) in found.items() if writes}
    assert 11 in writing
    assert writing & set(range(20, 26))
    assert not writing & set(range(30, 45))
    assert {number for (_repo, number), (_writes, owed) in found.items() if owed is not None} < set(range(10, 16))
    booked = sweep(checkpoints)
    assert booked > open_ones
    monkeypatch.setattr(obligations, "LOOKED", 2)
    assert sweep(checkpoints) == booked


def test_the_job_books_every_obligation_while_writers_queue_for_the_audit_lock(checkpoints: Checkpoints) -> None:
    """ADR-4716 section 7: the audit lock is never free and several writers wait for it; every merge that owes a
    review is booked all the same, each once."""
    task, session = checkpoints.outbox.session()
    repo = core_repo(checkpoints, task)
    assert link(checkpoints, session)[0] == 200
    idle(checkpoints, task, session)
    numbers = [7, 8, 9]
    for number in numbers:
        core_pull(checkpoints, repo, number, review1=NONE, review2=NONE)
        core_task(checkpoints, repo, number, task)

    def booked() -> list[int]:
        return sorted(row[4] for row in kept(checkpoints))

    with queued(checkpoints.outbox.hub.config.database):
        passes_until(lambda: booked() == numbers, lambda: sweep(checkpoints))
    assert sweep(checkpoints) == len(numbers)
    assert booked() == numbers
    assert kinds(checkpoints) == [("facts", "hub", "missing", "missing", None, None)] * len(numbers)
    assert obligations.SWEEP.left() == {}


def test_the_fallback_of_another_task_of_the_core_pull_request_reaches_the_reporting_link(
    checkpoints: Checkpoints,
) -> None:
    """ADR-1882 amendment of 2026-12-23, two tasks: the core pull request is linked to the reporting task and to a
    second task, and only the second one fell back. The answer to the reporting link names the fallback model all the
    same (`completion._fallbacks`, `review2_fallback.models_of_pulls`), as the merge facts count it for the pull
    request, so the reporting task gets no obligation for a Review 2 of the base's model."""
    task, session = checkpoints.outbox.session()
    other, _other_session = checkpoints.outbox.session()
    repo = core_repo(checkpoints, task)
    assert link(checkpoints, session)[0] == 200
    idle(checkpoints, task, session)
    core_pull(checkpoints, repo, 7, review2=NONE)
    core_task(checkpoints, repo, 7, task)
    core_task(checkpoints, repo, 7, other)
    pull = {"repo": REPO, "number": 7}
    status, body = report(checkpoints, merged(session, "ok", "missing", pull=pull))
    assert status == 200
    assert body["items"][0]["read_reviews"] is True
    assert "review2_fallback" not in body["items"][0]
    checkpoints.outbox.desk.execute(
        "INSERT INTO hub.review2_fallback (id, task_id, program, preferred, model, reason, created_at)"
        " VALUES (%s, %s, 'codex-app-server', 'gpt-6.3-astra', 'claude-fable-5-2', 'quota', now())",
        new_id(),
        other,
    )
    status, body = report(checkpoints, merged(session, "ok", "missing", pull=pull))
    assert status == 200
    assert body["items"][0]["review2_fallback"] == "claude-fable-5-2"
    # the device's facts, read with that model, count the Review 2: the obligation is met
    status, body = report(checkpoints, merged(session, "ok", "clean", pull=pull))
    assert obligation(body)["state"] == "met"


def test_an_outside_merge_without_review_2_opens_an_obligation_whatever_one_review_authors_says(
    checkpoints: Checkpoints,
) -> None:
    """The incident: a core pull request into develop by an opener listed in `one_review_authors` (the account that
    opens the platform's pull requests) merged on GitHub with Review 1 only. The hub's job opens the obligation for
    the responsible task - `one_review_authors` waives no Review 2 (ADR-1153) - and only Review 2 of the merged head
    meets it - of the model `develop` names, which only the device's facts know."""
    task, session = checkpoints.outbox.session()
    repo = core_repo(checkpoints, task)
    assert link(checkpoints, session)[0] == 200
    idle(checkpoints, task, session)
    core_pull(checkpoints, repo, 7, review1=CLEAN, review2=NONE)
    core_task(checkpoints, repo, 7, task)
    assert sweep(checkpoints) == 1
    assert kept(checkpoints) == [(task, None, None, repo, 7)]
    assert kinds(checkpoints) == [("facts", "hub", "ok", "missing", None, None)]
    [found] = owed_of(checkpoints, task)
    assert found.state == "review"
    core_pull(checkpoints, repo, 7, review1=CLEAN, review2=CLEAN)  # a Review 2 of the merged head, clean
    # the hub knows no model: its clean facts keep the obligation open, never met
    assert sweep(checkpoints) == 1
    [found] = owed_of(checkpoints, task)
    assert found.state == "review"
    assert [row[0] for row in kinds(checkpoints)] == ["facts", "facts"]
    # the device reads the model `develop` names on Review 2: met
    status, body = report(checkpoints, merged(session, "ok", "clean", pull={"repo": REPO, "number": 7}))
    assert status == 200
    assert obligation(body)["state"] == "met"
    assert body["items"][0]["task"] == {"task_id": task, "state": "completed"}
    assert [row[:2] for row in kinds(checkpoints)][-3:] == [("linked", None), ("facts", "device"), ("met", None)]
    assert sweep(checkpoints) == 0


def test_a_review_2_of_another_model_keeps_open_what_the_hub_saw_clean(checkpoints: Checkpoints) -> None:
    """The hub saw a clean Review 2 of the merged head, the device reads it as of another model than `develop` names
    (`model`): the obligation stays `review` and the task open, until a Review 2 of that model is there."""
    task, session = checkpoints.outbox.session()
    repo = core_repo(checkpoints, task)
    assert link(checkpoints, session)[0] == 200
    idle(checkpoints, task, session)
    core_pull(checkpoints, repo, 7, review1=CLEAN, review2=NONE)
    core_task(checkpoints, repo, 7, task)
    assert sweep(checkpoints) == 1
    core_pull(checkpoints, repo, 7, review1=CLEAN, review2=CLEAN)
    assert sweep(checkpoints) == 1
    status, body = report(checkpoints, merged(session, "ok", "model", pull={"repo": REPO, "number": 7}))
    assert status == 200
    owed = obligation(body)
    assert (owed["state"], owed["instruct"]) == ("review", True)
    assert body["items"][0]["task"] == {"task_id": task, "state": "open", "waiting": "obligation"}
    assert kinds(checkpoints)[-1][:4] == ("facts", "device", "ok", "model")
    assert "met" not in [row[0] for row in kinds(checkpoints)]
    assert sweep(checkpoints) == 1  # the hub's clean facts do not lift the device's
    [found] = owed_of(checkpoints, task)
    assert found.state == "review"
    # Review 2 again, with the model: met
    status, body = report(checkpoints, merged(session, "ok", "clean", pull={"repo": REPO, "number": 7}))
    assert obligation(body)["state"] == "met"
    assert body["items"][0]["task"] == {"task_id": task, "state": "completed"}


def test_the_hub_names_the_bases_whose_review_2_model_the_approval_policy_names(repo_root: Any) -> None:
    """`MODEL_BASES` equals the bases of the shipped approval policy that name `review2_model`; an obligation of
    another base closes on the hub's clean facts."""
    policy = json.loads((repo_root / "src/agent_runner/github/approval-policy.json").read_text("utf-8"))
    bases = sorted(name for name, base in policy["bases"].items() if base.get("review2_model"))
    assert sorted(obligations.MODEL_BASES) == bases
    clean = obligations.Facts("ok", "clean")
    assert obligations.state_of(clean, defect_seen=False, fixed=False, met=False) == "met"
    assert obligations.state_of(clean, defect_seen=False, fixed=False, met=False, model_unknown=True) == "review"
    # after a defect, the merged fix closes it whatever the model
    found = obligations.Facts("ok", "defects")
    assert obligations.state_of(found, defect_seen=True, fixed=True, met=False, model_unknown=True) == "met"
    assert obligations.state_of(found, defect_seen=True, fixed=False, met=False, model_unknown=True) == "fix"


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


def test_a_review_1_with_defects_keeps_the_obligation_open_after_a_merged_fix(checkpoints: Checkpoints) -> None:
    """The hub's facts of a merged core head with a Review 1 that found defects and a Review 2 defect: Review 1 does not
    count (`unread`), so a merged fix pull request of the task does not reach `met` - the reviews are still owed."""
    task, _session = checkpoints.outbox.session()
    repo = core_repo(checkpoints, task)
    core_pull(checkpoints, repo, 7, review1=FOUND, review2=FOUND)
    core_task(checkpoints, repo, 7, task)
    assert sweep(checkpoints) == 1
    assert kinds(checkpoints) == [("facts", "hub", "unread", "defects", None, None)]
    core_pull(checkpoints, repo, 10)  # the fix pull request of the task merged
    core_task(checkpoints, repo, 10, task)
    assert sweep(checkpoints) == 1
    [found] = owed_of(checkpoints, task)
    assert found.state == "review"
    assert [row[0] for row in kinds(checkpoints)] == ["facts"]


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


def test_review_counts_nobody_read_after_the_merge_open_nothing(checkpoints: Checkpoints) -> None:
    """A row written only from the merge's delivery has review counts 0 that nobody read: no false "merged, review
    pending". Once the reader wrote the row at or after the merge, its counts decide."""
    task, _session = checkpoints.outbox.session()
    repo = core_repo(checkpoints, task)
    core_pull(checkpoints, repo, 7, review1=NONE, review2=NONE, written_by="delivery")
    core_task(checkpoints, repo, 7, task)
    assert sweep(checkpoints) == 0
    assert kept(checkpoints) == []
    core_pull(checkpoints, repo, 7, review1=NONE, review2=NONE, written_by="reconcile")
    assert sweep(checkpoints) == 1
    assert kinds(checkpoints) == [("facts", "hub", "missing", "missing", None, None)]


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


def test_two_merges_of_one_core_repository_in_one_report_each_open_their_own(checkpoints: Checkpoints) -> None:
    """Two links of one task, both merged in one report naming pull requests of the same core repository of its
    organization: the report looks the repository up once and each link opens its own obligation, which names its
    pull request."""
    task, session = checkpoints.outbox.session()
    repo = core_repo(checkpoints, task)
    assert link(checkpoints, session)[0] == 200
    assert link(checkpoints, session, tag=OTHER)[0] == 200
    status, body = report(
        checkpoints,
        merged(session, review2="missing", pull={"repo": REPO, "number": 7}),
        merged(session, review2="missing", tag=OTHER, pull={"repo": REPO, "number": 8}),
    )
    assert status == 200
    assert [entry["obligation"]["state"] for entry in body["items"]] == ["review", "review"]
    assert body["items"][0]["obligation"]["id"] != body["items"][1]["obligation"]["id"]
    assert sorted(kept(checkpoints), key=str) == sorted([(task, 1, TAG, repo, 7), (task, 1, OTHER, repo, 8)], key=str)


def test_an_obligation_of_another_workgroup_never_answers_for_the_same_tag(checkpoints: Checkpoints) -> None:
    """Links of two workgroups may share `(epoch, tag)`: an obligation of workgroup A that attached its link
    (`linked`) is no obligation of the link of workgroup B, neither in a report nor in the list."""
    task, session = checkpoints.outbox.session()
    repo = core_repo(checkpoints, task)
    desk, now = checkpoints.outbox.desk, checkpoints.outbox.hub.clock()
    foreign, foreign_wg = new_id(), new_id()
    desk.execute(
        "INSERT INTO hub.merge_obligation (id, org_id, wg_id, task_id, repo_id, number, opened_at)"
        " VALUES (%s, %s, %s, %s, %s, 9, %s)",
        foreign,
        org_of(checkpoints, task),
        foreign_wg,
        new_id(),
        repo,
        now,
    )
    desk.execute(
        "INSERT INTO hub.merge_obligation_step (obligation_id, seq, at, kind, source, review1, review2)"
        " VALUES (%s, 1, %s, 'facts', 'hub', 'ok', 'missing')",
        foreign,
        now,
    )
    desk.execute(
        "INSERT INTO hub.merge_obligation_step (obligation_id, seq, at, kind, epoch, tag)"
        " VALUES (%s, 2, %s, 'linked', 1, %s)",
        foreign,
        now,
        TAG,
    )
    assert link(checkpoints, session)[0] == 200
    idle(checkpoints, task, session)
    status, body = report(checkpoints, merged(session))
    assert (status, body["items"]) == (200, [answer(TAG, task, "completed")])
    assert [entry["obligation"] for entry in listed(checkpoints)] == [None]
    with checkpoints.outbox.hub.pool.connection() as connection:
        assert obligations.find(connection, UUID(str(checkpoints.scene.wg)), 1, TAG) is None
        found = obligations.find(connection, UUID(str(foreign_wg)), 1, TAG)
    assert found is not None
    assert str(found.id) == str(foreign)


OPEN_LINKS = (
    "SELECT o.id, o.wg_id, o.epoch, o.tag FROM hub.merge_obligation o WHERE o.tag IS NOT NULL AND NOT EXISTS (SELECT 1"
    " FROM hub.merge_obligation_step m WHERE m.obligation_id = o.id AND m.kind = 'met') UNION SELECT o.id, o.wg_id,"
    " s.epoch, s.tag FROM hub.merge_obligation o JOIN hub.merge_obligation_step s ON s.obligation_id = o.id"
    " AND s.kind = 'linked' WHERE NOT EXISTS (SELECT 1 FROM hub.merge_obligation_step m WHERE m.obligation_id = o.id"
    " AND m.kind = 'met') ORDER BY 1, 3, 4"
)
"""The links of the open obligations by the rule itself, which `hub.merge_obligation_open` holds."""


def test_the_kept_links_are_those_of_the_open_obligations_in_every_order_of_the_rows(checkpoints: Checkpoints) -> None:
    """`hub.merge_obligation_open` (migration `20261226171500_merge_obligation_open`) after every insert, whatever its
    order: an obligation with a link of its own, one a link is attached to later, one whose steps come before it - as a
    restore may write them -, and each of them met, in one statement with its link and alone."""
    task, _session = checkpoints.outbox.session()
    repo = core_repo(checkpoints, task)
    desk, now = checkpoints.outbox.desk, checkpoints.outbox.hub.clock()
    org, wg = org_of(checkpoints, task), checkpoints.scene.wg
    own, attached, late, at_once = (new_id() for _ in range(4))

    def owed(key: str, number: int, tag: str | None) -> None:
        desk.execute(
            "INSERT INTO hub.merge_obligation (id, org_id, wg_id, task_id, epoch, tag, repo_id, number, opened_at)"
            " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)",
            *(key, org, wg, task, None if tag is None else 1, tag, repo, number, now),
        )

    def steps(key: str, *kinds: tuple[str, str | None]) -> None:
        desk.execute(
            "INSERT INTO hub.merge_obligation_step (obligation_id, seq, at, kind, epoch, tag)"
            " SELECT %s, 100 * length(k) + n, %s, k, CASE WHEN t IS NOT NULL THEN 1 END, t"
            " FROM unnest(%s::text[], %s::text[]) WITH ORDINALITY AS x(k, t, n)",
            *(key, now, [kind for kind, _tag in kinds], [tag for _kind, tag in kinds]),
        )

    def held() -> list[str]:
        query = "SELECT obligation_id, wg_id, epoch, tag FROM hub.merge_obligation_open ORDER BY 1, 3, 4"
        kept_rows = desk.rows(query)
        assert [tuple(row) for row in kept_rows] == [tuple(row) for row in desk.rows(OPEN_LINKS)]
        return sorted(str(row[0]) for row in kept_rows)

    owed(own, 1, TAG)
    assert held() == [str(own)]
    owed(attached, 2, None)
    assert held() == [str(own)]  # no link yet
    steps(attached, ("linked", OTHER))
    assert held() == sorted([str(own), str(attached)])
    steps(late, ("linked", TAG))
    assert held() == sorted([str(own), str(attached)])  # its obligation is not written yet
    owed(late, 3, None)
    assert held() == sorted([str(own), str(attached), str(late)])
    owed(at_once, 4, None)
    steps(at_once, ("linked", OTHER), ("met", None))
    assert held() == sorted([str(own), str(attached), str(late)])
    steps(own, ("instructed", None))
    assert held() == sorted([str(own), str(attached), str(late)])
    for key, left in ((own, [attached, late]), (attached, [late]), (late, [])):
        steps(key, ("met", None))
        assert held() == sorted(str(other) for other in left)


def merged_pull(number: int, comments: tuple[Comment, ...], at: datetime) -> Pull:
    """A pull request into develop merged at `at` with `comments`, as the reader's GraphQL read parses it."""
    return Pull(
        number, f"Change {number}", "someone", False, (), "merged", "develop", f"feature-{number}", reviews.HEAD,
        "d" * 40, "someone", at, at, at, at, None, "UNKNOWN", "SUCCESS", len(comments), comments, None, (), None,
    )  # fmt: skip


def delivery(number: int, at: datetime) -> dict[str, Any]:
    """The `pull_request` payload of the merge's webhook delivery (`handoff.pull_fields` reads it)."""
    stamp = at.isoformat().replace("+00:00", "Z")
    return {
        "pull_request": {
            "number": number, "title": f"Change {number}", "user": {"login": "someone"}, "draft": False,
            "labels": [], "state": "closed", "merged": True, "merged_at": stamp, "merged_by": {"login": "someone"},
            "base": {"ref": "develop"}, "head": {"ref": f"feature-{number}", "sha": reviews.HEAD},
            "created_at": stamp, "updated_at": stamp, "closed_at": stamp,
        }
    }  # fmt: skip


def test_rows_the_real_reader_writes_at_a_merge_open_only_what_the_reviews_owe(checkpoints: Checkpoints) -> None:
    """The rows exactly as ADR-1137's writers write them (`handoff.write_pull` for the merge's delivery,
    `store.write_pull` for the reader's read): the delivery's row with review counts 0 opens nothing; the reader's read
    after the merge opens the obligation of a merge without reviews, and none of a merge with both reviews clean at
    the merged head."""
    task, _session = checkpoints.outbox.session()
    repo = core_repo(checkpoints, task)
    hub = checkpoints.outbox.hub
    at = hub.clock() - timedelta(minutes=1)
    first = reviews.comment(reviews.payload(reviews.FIRST, head=reviews.HEAD))
    second = reviews.comment(reviews.payload(reviews.SECOND, head=reviews.HEAD))
    reviewed = (Comment(101, "dev-one", at, first), Comment(102, "dev-one", at, second))
    for number in (7, 8):
        core_task(checkpoints, repo, number, task)
        with transaction(hub.pool) as connection:
            [handed] = handoff.listed_repos(connection, REPO)
            fields = handoff.pull_fields(delivery(number, at))
            assert fields is not None
            assert handoff.write_pull(connection, handed, number, fields=fields, seq=number, now=hub.clock())
    rows = checkpoints.outbox.desk.rows(
        "SELECT number, written_by, review1_count, review2_count FROM hub.core_pull ORDER BY number"
    )
    assert [tuple(row) for row in rows] == [(7, "delivery", 0, 0), (8, "delivery", 0, 0)]
    assert sweep(checkpoints) == 0  # counts nobody read: no false "merged, review pending"
    assert kept(checkpoints) == []
    with transaction(hub.pool) as connection:
        [listed_repo] = [found for found in store.listed(connection) if found.id == repo]
        context_of, now = store.Context(), hub.clock()
        cases: tuple[tuple[int, tuple[Comment, ...]], ...] = ((7, ()), (8, reviewed))
        for number, comments in cases:
            pull = merged_pull(number, comments, at)
            store.write_pull(connection, listed_repo, pull, context_of, cause="read", now=now)
    rows = checkpoints.outbox.desk.rows(
        "SELECT number, written_by, review1_count, review1_on_head, review2_count, review2_on_head,"
        " read_at >= merged_at FROM hub.core_pull ORDER BY number"
    )
    assert [tuple(row) for row in rows] == [(7, "read", 0, False, 0, False, True), (8, "read", 1, True, 1, True, True)]
    changes = checkpoints.outbox.desk.rows("SELECT number, cause FROM hub.core_pull_change WHERE kind = 'merged'")
    assert sorted(tuple(row) for row in changes) == [(7, "delivery"), (8, "delivery")]
    assert sweep(checkpoints) == 1
    assert kept(checkpoints) == [(task, None, None, repo, 7)]
    assert kinds(checkpoints) == [("facts", "hub", "missing", "missing", None, None)]
    # the merge whose reviews were complete and clean at the merged head stays without an obligation
    assert sweep(checkpoints) == 1
    assert len(kept(checkpoints)) == 1


ROWS: tuple[dict[str, Any], ...] = (
    {"filename": "docs/platform/test-results.csv", "status": "modified"},
    {"filename": "docs/platform/test-results/hub/contexts/test_merge_obligations.json", "status": "added"},
)
"""The changed files of a pull request of result rows alone, as GitHub lists them."""
MIXED = (*ROWS, {"filename": "src/agent_hub/tasks/obligations.py", "status": "modified"})
"""The same rows together with one other file."""


def kept_facts(checkpoints: Checkpoints, repo: UUID, number: int, files: tuple[dict[str, Any], ...], head: str) -> None:
    """The kept facts of a head of the pull request as the facts build writes them (`agent_hub.automerge.hubfacts`):
    the fact `rows_only` only while its changed files are result rows alone (`result_rows.alone`)."""
    facts = {result_rows.KEY: True} if result_rows.alone(files, "DFXswiss/agent") else {}
    checkpoints.outbox.desk.execute(
        "INSERT INTO hub.core_pull_facts (repo_id, number, org_id, head_sha, base_ref, facts, checks_read, built_at,"
        " source_read_at) SELECT repo_id, number, org_id, %s, base, %s::jsonb, true, now(), now()"
        " FROM hub.core_pull WHERE repo_id = %s AND number = %s ON CONFLICT (repo_id, number) DO UPDATE"
        " SET head_sha = EXCLUDED.head_sha, facts = EXCLUDED.facts",
        head,
        json.dumps(facts),
        repo,
        number,
    )


def test_the_hub_opens_no_obligation_of_a_merged_pull_request_of_result_rows_alone(checkpoints: Checkpoints) -> None:
    """A pull request whose whole change is result rows of test runs gets no review (CONTRIBUTING.md, "A merge never
    waives Review 2 or any fix"), so its merge without any review leaves no obligation: the kept facts of exactly the
    merged head say so. Rows together with any other file, and facts of another head, owe both reviews as before.

    Red on the old state: the merge of rows alone opened "merged, review pending" and kept its task open."""
    task, _session = checkpoints.outbox.session()
    repo = core_repo(checkpoints, task)
    core_pull(checkpoints, repo, 7, review1=NONE, review2=NONE)
    core_task(checkpoints, repo, 7, task)
    kept_facts(checkpoints, repo, 7, ROWS, HEAD)
    assert sweep(checkpoints) == 0
    assert kept(checkpoints) == []
    assert owed_of(checkpoints, task) == []
    kept_facts(checkpoints, repo, 7, ROWS, "e" * 40)  # the facts of an older head say nothing of the merged one
    assert sweep(checkpoints) == 1
    assert kinds(checkpoints) == [("facts", "hub", "missing", "missing", None, None)]


def test_facts_of_result_rows_built_against_another_base_still_open_the_hubs_obligation(
    checkpoints: Checkpoints,
) -> None:
    """The same head against another base is another change, which may hold any file: the kept fact counts only for
    the base it was built for (`result_rows.KEPT`, read here as `obligations.ROWS_ONLY`), so both reviews are owed.

    Red without the base in the statement: the merge opened nothing."""
    task, _session = checkpoints.outbox.session()
    repo = core_repo(checkpoints, task)
    core_pull(checkpoints, repo, 7, review1=NONE, review2=NONE)
    core_task(checkpoints, repo, 7, task)
    kept_facts(checkpoints, repo, 7, ROWS, HEAD)
    checkpoints.outbox.desk.execute(
        "UPDATE hub.core_pull_facts SET base_ref = %s WHERE repo_id = %s AND number = %s", "another-base", repo, 7
    )
    assert sweep(checkpoints) == 1
    assert kept(checkpoints) == [(task, None, None, repo, 7)]
    assert kinds(checkpoints) == [("facts", "hub", "missing", "missing", None, None)]


def test_rows_together_with_any_other_file_still_open_the_hubs_obligation(checkpoints: Checkpoints) -> None:
    task, _session = checkpoints.outbox.session()
    repo = core_repo(checkpoints, task)
    core_pull(checkpoints, repo, 7, review1=NONE, review2=NONE)
    core_task(checkpoints, repo, 7, task)
    kept_facts(checkpoints, repo, 7, MIXED, HEAD)
    assert sweep(checkpoints) == 1
    assert kept(checkpoints) == [(task, None, None, repo, 7)]
    assert kinds(checkpoints) == [("facts", "hub", "missing", "missing", None, None)]


def test_a_review_2_with_a_defect_of_a_pull_request_of_result_rows_alone_still_opens(checkpoints: Checkpoints) -> None:
    """No review of it is owed, but one that was given all the same and names a defect holds as for any merge."""
    task, _session = checkpoints.outbox.session()
    repo = core_repo(checkpoints, task)
    core_pull(checkpoints, repo, 7, review1=NONE, review2=FOUND)
    core_task(checkpoints, repo, 7, task)
    kept_facts(checkpoints, repo, 7, ROWS, HEAD)
    assert sweep(checkpoints) == 1
    assert kinds(checkpoints) == [("facts", "hub", "ok", "defects", None, None)]


@pytest.mark.parametrize("facts", [("missing", "missing"), ("ok", "missing"), ("stale", "stale"), ("ok", "model")])
def test_a_devices_report_of_a_merged_pull_request_of_result_rows_alone_opens_nothing(
    checkpoints: Checkpoints, facts: tuple[str, str]
) -> None:
    """The device reads the reviews of the merged head as for every merge and names the core pull request; the hub
    knows that its whole change is result rows, so nothing is owed: no obligation, no instruction, the task is booked.
    The words are kept as the device read them.

    Red on the old state: the report opened the obligation and ordered the instruction to run the reviews."""
    task, session = checkpoints.outbox.session()
    repo = core_repo(checkpoints, task)
    assert link(checkpoints, session)[0] == 200
    idle(checkpoints, task, session)
    core_pull(checkpoints, repo, 7, review1=NONE, review2=NONE)
    kept_facts(checkpoints, repo, 7, ROWS, HEAD)
    status, body = report(checkpoints, merged(session, *facts, pull={"repo": REPO, "number": 7}))
    assert (status, body["items"]) == (200, [answer(TAG, task, "completed")])
    assert steps(checkpoints) == []
    assert reviews_kept(checkpoints) == [(TAG, 1, *facts)]


@pytest.mark.parametrize(
    "case",
    [
        (MIXED, ("missing", "missing"), "review", ("missing", "missing")),  # rows together with another file
        (ROWS, ("missing", "defects"), "fix", ("ok", "defects")),  # a Review 2 given all the same names a defect
    ],
)
def test_a_devices_report_still_opens_the_obligation_of_rows_with_another_file_or_with_a_defect(
    checkpoints: Checkpoints, case: tuple[tuple[dict[str, Any], ...], tuple[str, str], str, tuple[str, str]]
) -> None:
    """`case`: the changed files, the facts the device read, the state of the obligation and the facts it is opened
    with. Rows together with any other file owe both reviews as before; a defect holds whatever the files are."""
    files, facts, state, opened = case
    task, session = checkpoints.outbox.session()
    repo = core_repo(checkpoints, task)
    assert link(checkpoints, session)[0] == 200
    idle(checkpoints, task, session)
    core_pull(checkpoints, repo, 7, review1=NONE, review2=NONE)
    kept_facts(checkpoints, repo, 7, files, HEAD)
    status, body = report(checkpoints, merged(session, *facts, pull={"repo": REPO, "number": 7}))
    assert status == 200
    assert (obligation(body)["state"], obligation(body)["instruct"]) == (state, True)
    assert [row[1:4] for row in steps(checkpoints)] == [("facts", *opened)]
    assert reviews_kept(checkpoints) == [(TAG, 1, *facts)]


def test_the_hub_names_the_bases_the_approval_policy_asks_reviews_for(repo_root: Any) -> None:
    """`REVIEWED_BASES` equals the bases of the shipped approval policy whose reviews are `a38` (the hub may not import
    the runner)."""
    policy = json.loads((repo_root / "src/agent_runner/github/approval-policy.json").read_text("utf-8"))
    bases = sorted(name for name, base in policy["bases"].items() if base.get("reviews") == "a38")
    assert sorted(obligations.REVIEWED_BASES) == bases
