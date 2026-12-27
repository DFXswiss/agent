"""U-HUB-merging (ADR-1822): a refused merge request names every blocker, one line each, and a blocked pull request is
never merged; a person without a grant and a session are refused before anything is queued.

Red on the old state: a refused request named only its first reason (`reason`), so `pr merge` could not tell a person
everything that blocks the head."""

from __future__ import annotations

from typing import Any

import pytest

from agent_hub.crypto.ids import uuid7
from agent_hub.mergepolicy import assess
from agent_hub.merging import executor, requests
from agent_hub.release import exception, merge_word
from tests.platform.hub.contexts.support import Checkpoints, error
from tests.platform.hub.merging.support import HEAD, Engine, Writer, ask, pull, requests_path, reviewed, set_pull
from tests.platform.hub.merging.test_executor import enqueued, queued, run, state


def listed(checkpoints: Checkpoints, ident: str) -> dict[str, Any]:
    """The request as `GET .../merge-requests` answers it to the person who asked."""
    status, body = error(checkpoints.scene.writer.browser.get(requests_path(checkpoints)))
    assert status == 200, body
    [found] = [item for item in body["requests"] if item["id"] == ident]
    return dict(found)


def test_a_refused_request_keeps_every_failing_rule_and_merges_nothing(checkpoints: Checkpoints) -> None:
    engine, writer = Engine(), Writer()
    ident = queued(checkpoints, 61, engine)
    engine.refuse = ("draft", "review2", "checks")
    run(checkpoints, engine, writer)
    assert state(checkpoints, ident)[:2] == ("refused", "assessment_failed")
    assert writer.calls == []  # a blocked pull request is never written
    found = listed(checkpoints, ident)
    assert [item["code"] for item in found["blockers"]] == ["draft", "review2", "checks"]
    assert [item["text"] for item in found["blockers"]] == [
        assess.SOURCES[code][2] for code in ("draft", "review2", "checks")
    ]


def test_a_refusal_of_the_workgroups_criteria_names_it_first(checkpoints: Checkpoints) -> None:
    engine, writer = Engine(), Writer()
    ident = queued(checkpoints, 62, engine)
    engine.refuse = ("checks_not_green", "review1")
    run(checkpoints, engine, writer)
    assert state(checkpoints, ident)[:2] == ("refused", "checks_not_green")
    found = listed(checkpoints, ident)
    assert found["blockers"] == [
        {"code": "checks_not_green", "text": requests.REASON_TEXTS["checks_not_green"]},
        {"code": "review1", "text": assess.SOURCES["review1"][2]},
    ]


def test_a_check_before_the_assessment_is_the_one_blocker(checkpoints: Checkpoints) -> None:
    engine, writer = Engine(), Writer()
    ident = queued(checkpoints, 63, engine)
    set_pull(checkpoints, 63, head_sha="f" * 40)
    run(checkpoints, engine, writer)
    assert state(checkpoints, ident)[:2] == ("refused", "stale_head")
    assert [item["code"] for item in listed(checkpoints, ident)["blockers"]] == ["stale_head"]


@pytest.mark.parametrize("review", [1, 2])
def test_a_blocker_recorded_after_the_assessment_is_never_merged_over(checkpoints: Checkpoints, review: int) -> None:
    """Owner decision of 2026-12-27 (DFXswiss/agent#3120): the records of the head are read right before the write.
    Red before: the assessment passed, so the head was written whatever a review had recorded since."""
    engine, writer = Engine(), Writer()
    ident = queued(checkpoints, 66, engine)
    engine.during = lambda: reviewed(checkpoints, 66, review, 1)
    run(checkpoints, engine, writer)
    assert engine.assessed == [ident]
    assert state(checkpoints, ident)[:2] == ("refused", "assessment_failed")
    assert writer.calls == []
    assert listed(checkpoints, ident)["blockers"] == [
        {"code": "merge_blockers", "text": assess.SOURCES["merge_blockers"][2]}
    ]


def test_a_blocker_outside_the_core_repositories_holds_as_well(checkpoints: Checkpoints) -> None:
    """The records of a pull request outside the core repositories hang on its own row (`hub.pull_record_pull`)."""
    engine, writer = Engine(), Writer()
    ident = queued(checkpoints, 70, engine)
    desk, row = checkpoints.outbox.desk, str(uuid7())
    [(task,)] = desk.rows("SELECT task_id::text FROM hub.core_pull_task WHERE number = 70")
    desk.execute(
        "INSERT INTO hub.pull_record_pull (id, org_id, wg_id, repo, number, head_sha, head_at, task_id, created_at,"
        " updated_at) VALUES (%s, %s, %s, 'dfxswiss/agent', 70, %s, now(), %s, now(), now())",
        row,
        desk.org,
        desk.wg,
        HEAD,
        task,
    )
    reviewed(checkpoints, 70, 2, 1, outside=row)
    run(checkpoints, engine, writer)
    assert state(checkpoints, ident)[:2] == ("refused", "assessment_failed")
    assert writer.calls == []


def test_no_other_record_holds_the_write(checkpoints: Checkpoints) -> None:
    """A Review 2 that still runs, a clean record of the head, and a blocker of an earlier head or another pull request
    hold nothing."""
    engine, writer = Engine(), Writer()
    ident = queued(checkpoints, 67, engine)
    reviewed(checkpoints, 67, 1)
    reviewed(checkpoints, 67, 2, 3, head="e" * 40)
    reviewed(checkpoints, 68, 2, 1)
    run(checkpoints, engine, writer)
    assert state(checkpoints, ident)[0] == "merged"


def test_a_blocker_takes_a_request_out_of_the_merge_queue(checkpoints: Checkpoints) -> None:
    """Red before: GitHub merged it from the queue although a review had recorded a merge blocker meanwhile."""
    engine, writer = Engine(), Writer()
    ident = enqueued(checkpoints, 69, engine, writer)
    reviewed(checkpoints, 69, 2, 1)
    run(checkpoints, engine, writer)
    assert state(checkpoints, ident)[:2] == ("refused", "assessment_failed")
    assert (writer.dequeued, len(writer.calls)) == ([ident], 1)
    assert [item["code"] for item in listed(checkpoints, ident)["blockers"]] == ["merge_blockers"]


def test_every_reason_of_a_release_has_its_own_sentence() -> None:
    """Red without the change: the person read "See the hub's reason code."."""
    codes = [exception.MISMATCH, exception.NOT_ADMIN, exception.RULES_UNREAD, exception.REQUIRED]
    codes += [merge_word.UNCLEAR, merge_word.BLOCKED, merge_word.BEHIND, merge_word.REVIEW]
    lines = requests.blocker_lines(codes)
    assert lines is not None
    texts = [line["text"] for line in lines]
    assert requests.UNKNOWN_TEXT not in texts
    assert len(set(texts)) == len(codes)


def test_a_merged_request_names_its_commit_and_no_blocker(checkpoints: Checkpoints) -> None:
    engine, writer = Engine(), Writer()
    ident = queued(checkpoints, 64, engine)
    run(checkpoints, engine, writer)
    found = listed(checkpoints, ident)
    assert (found["state"], found["merge_sha"], found["blockers"]) == ("merged", "c" * 40, None)


def test_a_person_without_a_grant_is_refused_and_nothing_is_queued(checkpoints: Checkpoints) -> None:
    """An unauthorized caller: a member of the workgroup with write rights but no merge grant."""
    pull(checkpoints, 65)
    assert ask(checkpoints, checkpoints.scene.writer, 65) == (
        403,
        {"error": "forbidden", "detail": {"reason": "no_grant"}},
    )
    assert checkpoints.outbox.desk.rows("SELECT 1 FROM hub.merge_request WHERE number = 65") == []


def test_blockers_are_codes_of_their_form_and_bounded() -> None:
    assert executor.blockers_of("stale_head") == ["stale_head"]
    assert executor.blockers_of("assessment_failed", ("draft", "draft", "Bad Code", "review2")) == ["draft", "review2"]
    assert executor.blockers_of(None) is None
    many = tuple(f"rule_{index}" for index in range(30))
    assert executor.blockers_of("x", many) == list(many[: requests.BLOCKERS_MAX])
    assert requests.blocker_lines(None) is None
    assert requests.blocker_lines(["unknown_code"]) == [{"code": "unknown_code", "text": "See the hub's reason code."}]
    [named] = requests.blocker_lines(["rule_required_signatures"]) or []
    assert "(required_signatures)" in named["text"]
    assert requests.blocker_lines(["facts_pending"]) == [
        {"code": "facts_pending", "text": "The hub had no fresh facts of this head within 30 minutes."}
    ]
