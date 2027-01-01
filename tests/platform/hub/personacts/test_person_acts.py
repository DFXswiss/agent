"""U-HUB-personacts (ADR-3726, rule E-102): what the platform refuses a person, the person may order through their own
GitHub account where GitHub gives that account the right, with every condition of the platform named and passed over,
once, and in the audit. Without the right, with a state GitHub refuses, for an agent or a session it stays refused.

Red on the old state: no such route; a merge past a condition, Ready, an approval, a close and a reopening were possible
only on github.com."""

from __future__ import annotations

from datetime import timedelta
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import psycopg
import pytest

from agent_hub.automerge import selfmerge
from agent_hub.crypto.encoding import b64u_decode, format_time
from agent_hub.crypto.ids import uuid7
from agent_hub.errors import HubError
from agent_hub.personacts import offers, rights, store
from agent_hub.workflowruns import store as runs
from tests.platform.hub.automerge.support import merge_rule, pull_release
from tests.platform.hub.contexts.support import NOT_CONTRACT, Checkpoints, error
from tests.platform.hub.merging.support import (
    HEAD,
    freeze_path,
    local_client,
    manage,
    repo_id,
    reviewed,
    session_client,
)
from tests.platform.hub.model_credentials.test_store import executor as central_executor
from tests.platform.hub.model_credentials.test_store import runner
from tests.platform.hub.personacts.support import (
    ACCOUNT,
    AUTHOR,
    GITHUB,
    KEPT,
    NUMBER,
    REPO,
    Acts,
    conditions_of,
    named,
    reason,
    right,
)

OTHER = "4" * 40
STORED = {
    "act": "merge",
    "repo": KEPT,
    "number": NUMBER,
    "base": "develop",
    "head_sha": HEAD,
    "method": "squash",
    "run_id": None,
    "workflow": None,
    "branch": None,
}


def freeze(checkpoints: Checkpoints) -> None:
    manage(checkpoints)
    answer = error(checkpoints.scene.admin.browser.put(freeze_path(checkpoints), json={"frozen": True}))
    assert answer[0] == 200, answer


def test_the_page_names_every_act_with_what_holds_it(checkpoints: Checkpoints) -> None:
    acts = Acts(checkpoints)
    conditions_of(checkpoints, ["checks", "review2"])
    acts.set_pull(draft=True)
    freeze(checkpoints)
    status, body = acts.page()
    assert status == 200
    assert {key: body[key] for key in ("repo", "number", "state", "draft", "base", "head_sha")} == {
        "repo": KEPT,
        "number": NUMBER,
        "state": "open",
        "draft": True,
        "base": "develop",
        "head_sha": HEAD,
    }
    assert (body["right"]["account_id"], body["right"]["role"], body["right"]["reason"]) == (ACCOUNT, "write", None)
    assert {item["act"]: (item["refusal"], item["conditions"]) for item in body["acts"]} == {
        "merge": (None, ["draft", "frozen", "checks", "review2"]),
        "ready": (None, ["review1_missing", "review2_missing"]),
        "approve": (None, []),
        "close": (None, []),
        "reopen": ("not_closed", []),
    }
    assert (body["newest"], body["release_wg"]) == ([], None)


def test_a_merge_past_the_conditions_is_written_once_and_audited(checkpoints: Checkpoints) -> None:
    acts = Acts(checkpoints)
    conditions_of(checkpoints, ["checks"])
    request = acts.ordered("merge", "checks")
    status, answer = acts.may(request)
    assert (status, answer) == (200, {"state": "write", "reason": None, "act": STORED, "node_id": None})
    # a second question gets no second permission, so nothing is ever written blindly again
    assert acts.may(request)[1] == {"state": "ended", "reason": "written", "act": None, "node_id": None}
    assert acts.answer(request, "done") == (200, {})
    [shown] = acts.page()[1]["newest"]
    assert (shown["act"], shown["state"], shown["outcome"], shown["passed_over"]) == (
        "merge",
        "done",
        "done",
        ["checks"],
    )
    assert shown["person_id"] == acts.writer.id
    assert acts.audit() == [
        ("ok", "ordered", "merge", '["checks"]', "write", None),
        ("ok", "ended", "merge", '["checks"]', "write", "done"),
    ]
    # the reader looks at the pull request anew
    moved = acts.desk.rows("SELECT changed_at FROM hub.core_pull WHERE number = %s", NUMBER)
    assert moved[0][0] >= acts.hub.clock() - timedelta(seconds=1)


def test_the_page_holds_the_first_conditions_of_an_act_and_their_stored_number(checkpoints: Checkpoints) -> None:
    """contracts/changes/LISTS-CONDITIONS.md. Red without the change: the parameter was refused by the contract and the
    page held every condition."""
    acts = Acts(checkpoints)
    held = [f"condition_{number:02d}" for number in range(12)]
    conditions_of(checkpoints, held)
    acts.ordered("merge", *held)
    [whole] = acts.page()[1]["newest"]
    assert whole["passed_over"] == held
    assert "passed_over_total" not in whole
    status, body = acts.page(conditions=10)
    assert (status, body["newest"]) == (200, [{**whole, "passed_over": held[:10], "passed_over_total": 12}])
    # what an offered act passes over stays whole: the person confirms exactly that list
    assert body["acts"][0]["conditions"] == held
    # the answer that names a pull request is the same page
    sent = {"repo": REPO, "number": NUMBER}
    named_again = f"/v1/orgs/{acts.org}/person-pulls"
    short = error(acts.writer.browser.post(named_again, json={**sent, "conditions": 1}))
    assert short[1]["newest"] == [{**whole, "passed_over": held[:1], "passed_over_total": 12}]
    assert error(acts.writer.browser.post(named_again, json=sent))[1]["newest"] == [whole]
    for value in ("0", "81", "all"):
        asked = acts.writer.browser.get(acts.path, params={**sent, "conditions": value}, extensions=NOT_CONTRACT)
        assert (error(asked)[0], error(asked)[1]["error"]) == (400, "request_invalid")
    for number in (0, 81):
        refused = acts.writer.browser.post(named_again, json={**sent, "conditions": number}, extensions=NOT_CONTRACT)
        assert (error(refused)[0], error(refused)[1]["error"]) == (400, "request_invalid")


def test_the_number_of_conditions_is_kept_when_an_act_is_stored(checkpoints: Checkpoints) -> None:
    """KONZEPT E-101, migration 20261229050500_condition_totals: the row holds the number, whatever a writer sends for
    it, also the previous hub code, which names no number."""
    acts = Acts(checkpoints)
    conditions_of(checkpoints, ["checks", "review2"])
    acts.ordered("merge", "checks", "review2")
    kept = "SELECT passed_over_total FROM hub.person_act"
    assert acts.desk.rows(kept) == [(2,)]
    sent = "UPDATE hub.person_act SET passed_over_total = 9 RETURNING passed_over_total"
    assert acts.desk.rows(sent) == [(2,)]
    acts.desk.execute("UPDATE hub.person_act SET passed_over = '{}'")
    assert acts.desk.rows(kept) == [(0,)]


def test_a_failed_act_is_shown_and_audited_as_failed(checkpoints: Checkpoints) -> None:
    acts = Acts(checkpoints)
    request = acts.ordered("close")
    assert acts.may(request)[1]["state"] == "write"
    assert acts.answer(request, "act_refused") == (200, {})
    [shown] = acts.page()[1]["newest"]
    assert (shown["state"], shown["outcome"]) == ("failed", "act_refused")
    assert acts.audit()[-1] == ("failed", "ended", "close", "[]", "write", "act_refused")


def test_an_act_nobody_answers_is_shown_unanswered(checkpoints: Checkpoints) -> None:
    acts = Acts(checkpoints)
    acts.ordered("close")
    acts.hub.clock.advance(store.ANSWER_WITHIN.total_seconds() + 1)
    created = acts.desk.rows("SELECT created_at FROM hub.person_act")[0][0]
    [shown] = acts.page()[1]["newest"]
    ended = format_time(created + store.ANSWER_WITHIN)
    assert (shown["state"], shown["outcome"], shown["outcome_at"]) == ("failed", "act_unanswered", ended)
    assert acts.audit()[-1] == ("failed", "ended", "close", "[]", "write", "act_unanswered")


def test_an_act_the_previous_hub_ended_is_no_longer_waiting(checkpoints: Checkpoints) -> None:
    """During a rollout it writes the outcome and knows no state."""
    acts = Acts(checkpoints)
    acts.ordered("close")
    acts.desk.execute("UPDATE hub.person_act SET outcome = 'act_refused', outcome_at = now()")
    assert acts.page(fresh=False)[1]["newest"][0]["state"] == "waiting"
    assert acts.page()[1]["newest"][0]["state"] == "failed"


def test_an_answer_for_an_older_head_is_not_shown(checkpoints: Checkpoints) -> None:
    acts = Acts(checkpoints)
    conditions_of(checkpoints, ["checks"])
    assert acts.shown("merge") == (None, ["checks"])
    acts.set_pull(head_sha="9" * 40)
    assert {item["refusal"] for item in acts.page(fresh=False)[1]["acts"]} == {"facts_missing"}
    assert acts.shown("merge")[0] is None


def test_the_page_shows_what_the_jobs_stored(checkpoints: Checkpoints) -> None:
    """KONZEPT E-101: the request only selects; until the first pass every act is refused `facts_missing`, a right that
    became too old counts until the job marked it, and an unchanged answer is not written again."""
    acts = Acts(checkpoints)
    conditions_of(checkpoints, ["checks"])
    unread = {item["refusal"] for item in acts.page(fresh=False)[1]["acts"]}
    assert unread == {"facts_missing"}
    assert acts.shown("merge") == (None, ["checks"])
    [written] = acts.desk.rows("SELECT changed_at FROM hub.core_pull_acts")
    conditions_of(checkpoints, ["checks", "text"])
    stored = {item["act"]: item["conditions"] for item in acts.page(fresh=False)[1]["acts"]}
    assert stored["merge"] == ["checks"]
    acts.hub.clock.advance(5)
    assert acts.shown("merge") == (None, ["checks", "text"])
    [moved] = acts.desk.rows("SELECT changed_at FROM hub.core_pull_acts")
    assert moved > written
    acts.hub.clock.advance(5)
    acts.page()
    assert acts.desk.rows("SELECT changed_at FROM hub.core_pull_acts") == [moved]
    acts.hub.clock.advance(rights.MAX_AGE.total_seconds() + 1)
    assert acts.page(fresh=False)[1]["right"]["reason"] is None
    assert acts.page()[1]["right"]["reason"] == "right_unread"
    # the order is judged from the tables themselves, whatever the page showed
    assert reason(acts.ask("merge", "checks", "text"))[2] == "right_unread"


def test_a_page_that_fails_holds_back_no_other(checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch) -> None:
    acts = Acts(checkpoints)
    context = SimpleNamespace(pool=acts.hub.pool, clock=acts.hub.clock, config=acts.hub.config)
    kept = store.pulls

    def broken(*asked: Any, **named: Any) -> Any:
        raise ValueError("a pull request that does not read")

    monkeypatch.setattr(store, "pulls", broken)
    assert offers.run_job(context) == 0
    monkeypatch.setattr(store, "pulls", kept)
    assert offers.run_job(context) == 1

    def gone(*asked: Any, **named: Any) -> Any:
        raise psycopg.OperationalError("the connection is lost")

    monkeypatch.setattr(store, "pulls", gone)
    with pytest.raises(psycopg.OperationalError):
        offers.run_job(context)


def test_each_page_reads_one_snapshot(checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch) -> None:
    """Red before: a head that moved between two statements of a page mixed the facts of both."""
    acts = Acts(checkpoints)
    levels = []
    kept = store.pulls

    def seen(connection: Any, *asked: Any, **named: Any) -> Any:
        levels.append(connection.execute("SHOW transaction_isolation").fetchone()[0])
        return kept(connection, *asked, **named)

    monkeypatch.setattr(store, "pulls", seen)
    acts.page()
    assert levels == ["repeatable read"]


def test_a_condition_the_person_did_not_name_refuses(checkpoints: Checkpoints) -> None:
    acts = Acts(checkpoints)
    conditions_of(checkpoints, ["checks", "text"])
    status, body = acts.ask("merge", "checks")
    assert (status, body["detail"]) == (
        409,
        {"reason": "conditions_changed", "open_conditions": ["checks", "text"]},
    )
    assert acts.desk.rows("SELECT count(*) FROM hub.person_act") == [(0,)]
    assert acts.desk.rows("SELECT count(*) FROM hub.device_request") == [(0,)]
    assert acts.audit() == []


@pytest.mark.parametrize(
    ("present", "given", "asks", "stops"),
    [
        (["checks_red", "failed: a"], ["checks_running", "running: a"], False, False),
        (["running: b\nc", "checks_running"], ["checks"], False, False),
        (["release_gate"], ["missing: a"], False, False),
        (["checks_red"], ["text"], True, False),
        (["checks", "text"], ["checks"], True, True),
        (["release_reviews"], ["checks_red"], True, True),
        (["checks_unread"], ["checks_red"], True, False),
        (["checks_red"], ["checks_unread"], False, False),
        ([], [], False, False),
    ],
)
def test_an_open_check_covers_the_checks_and_nothing_else(
    present: list[str], given: list[str], asks: bool, stops: bool
) -> None:
    assert (store.uncovered(present, given), store.uncovered(present, given, ordered=True)) == (asks, stops)


def test_what_changed_until_the_write_ends_the_act(checkpoints: Checkpoints) -> None:
    acts = Acts(checkpoints)
    request = acts.ordered("merge")
    conditions_of(checkpoints, ["text"])
    assert acts.may(request)[1]["reason"] == "conditions_changed"
    conditions_of(checkpoints, [])
    acts.set_pull(head_sha=OTHER)
    assert acts.may(request)[1]["reason"] == "stale_head"
    assert acts.desk.rows("SELECT written_at FROM hub.person_act") == [(None,)]


@pytest.mark.parametrize(
    ("change", "wanted"),
    [
        ({"head_sha": OTHER}, "stale_head"),
        ({"base": "staging"}, "base_mismatch"),
        ({"state": "closed"}, "not_open"),
        ({"mergeable": "conflict", "mergeable_current": True}, "not_mergeable"),
    ],
)
def test_what_github_refuses_too_stays_refused(checkpoints: Checkpoints, change: dict[str, Any], wanted: str) -> None:
    acts = Acts(checkpoints)
    acts.set_pull(**change)
    assert reason(acts.ask("merge", "checks_unread")) == (409, "conflict", wanted)


def test_an_unread_head_is_a_condition_like_any_other(checkpoints: Checkpoints) -> None:
    acts = Acts(checkpoints)
    acts.desk.execute("UPDATE hub.core_pull_decision SET head_sha = %s", OTHER)
    assert acts.shown("merge") == (None, ["checks_unread"])


@pytest.mark.parametrize(("state", "code"), [("blocked", "github_blocked"), ("behind", "github_behind")])
def test_what_githubs_own_rule_holds_github_judges_at_the_write(
    checkpoints: Checkpoints, state: str, code: str
) -> None:
    """A ruleset's bypass list names others than administrators, and the hub does not see it."""
    acts = Acts(checkpoints, role="triage")
    conditions_of(checkpoints, [], state=state)
    assert acts.shown("merge") == ("right_missing", [code])
    assert reason(acts.ask("merge", code)) == (409, "conflict", "right_missing")
    right(checkpoints, "write")
    assert acts.shown("merge") == (None, [code])
    assert reason(acts.ask("merge"))[2] == "conditions_changed"
    assert acts.ask("merge", code)[0] == 200


@pytest.mark.parametrize(
    ("role", "allowed"),
    [
        ("none", set()),
        ("read", {"approve"}),
        ("triage", {"approve", "close"}),
        ("write", {"approve", "close", "merge", "ready"}),
        ("admin", {"approve", "close", "merge", "ready"}),
    ],
)
def test_each_act_needs_the_role_github_asks_for(checkpoints: Checkpoints, role: str, allowed: set[str]) -> None:
    acts = Acts(checkpoints, role=role)
    acts.set_pull(draft=True)
    shown = {act: acts.shown(act)[0] for act in ("merge", "ready", "approve", "close")}
    assert {act for act, refusal in shown.items() if refusal is None} == allowed
    assert set(shown.values()) <= {None, "right_missing"}


def test_the_author_readies_closes_and_reopens_without_a_role_and_approves_nothing(checkpoints: Checkpoints) -> None:
    acts = Acts(checkpoints, role=None)
    named(checkpoints, acts.writer.id, AUTHOR)
    right(checkpoints, "read", AUTHOR)
    acts.set_pull(draft=True)
    assert [acts.shown(act)[0] for act in ("ready", "close", "approve", "merge")] == [
        None,
        None,
        "own_pull",
        "right_missing",
    ]
    acts.set_pull(state="closed")
    assert acts.shown("reopen") == (None, [])


def test_an_author_who_becomes_known_after_the_end_may_reopen(checkpoints: Checkpoints) -> None:
    """Red before: the stored answer of an ended pull request was worked out again only for a new state or head."""
    acts = Acts(checkpoints, role=None)
    named(checkpoints, acts.writer.id, AUTHOR)
    right(checkpoints, "read", AUTHOR)
    acts.set_pull(state="closed")
    acts.desk.execute("UPDATE hub.gh_pull SET author_id = NULL WHERE number = %s", NUMBER)
    assert acts.shown("reopen")[0] == "right_missing"
    acts.desk.execute("UPDATE hub.gh_pull SET author_id = %s WHERE number = %s", AUTHOR, NUMBER)
    assert acts.shown("reopen") == (None, [])


def test_the_authors_own_right_ages_out_as_every_other(checkpoints: Checkpoints) -> None:
    acts = Acts(checkpoints, role=None)
    named(checkpoints, acts.writer.id, AUTHOR)
    assert acts.shown("close")[0] == "right_unread"
    assert reason(acts.ask("close")) == (409, "conflict", "right_unread")


def test_two_acts_run_side_by_side_and_the_same_one_replaces_itself(checkpoints: Checkpoints) -> None:
    acts = Acts(checkpoints)
    first, other = acts.ordered("close"), acts.ordered("approve")
    states = "SELECT id::text FROM hub.device_request WHERE state NOT IN ('failed', 'expired')"
    assert {row[0] for row in acts.desk.rows(states)} == {first, other}
    again = acts.ordered("close")
    assert {row[0] for row in acts.desk.rows(states)} == {other, again}


def test_the_same_act_ends_the_unwritten_one_of_another_executor(checkpoints: Checkpoints) -> None:
    """Red before: only a request to the same device was replaced, and its act stayed waiting without an end."""
    acts = Acts(checkpoints)
    first = acts.ordered("close")
    former, acts.device = acts.device, central_executor(acts.sealer)
    acts.announce(["central.requests", store.KIND])
    acts.hub.clock.advance(1)
    second = acts.ordered("close")
    assert acts.may(first, device=former)[0] == 403
    states = "SELECT request_id::text, state, outcome FROM hub.person_act ORDER BY created_at, id"
    assert acts.desk.rows(states) == [(first, "failed", "act_stale"), (second, "waiting", None)]
    assert [(row[1], row[5]) for row in acts.audit()] == [("ordered", None), ("ended", "act_stale"), ("ordered", None)]
    # one that has its permission may have been written, so the next one leaves it to its executor
    assert acts.may(second)[1]["state"] == "write"
    acts.device = former
    acts.hub.clock.advance(1)
    third = acts.ordered("close")
    assert acts.desk.rows(states)[1:] == [(second, "waiting", None), (third, "waiting", None)]


def test_the_same_act_again_leaves_the_written_one_its_result(checkpoints: Checkpoints) -> None:
    """Red before: the request of a written act on the same executor was ended, and its result was refused."""
    acts = Acts(checkpoints)
    first = acts.ordered("close")
    assert acts.may(first)[1]["state"] == "write"
    acts.hub.clock.advance(1)
    second = acts.ordered("close")
    states = "SELECT id::text FROM hub.device_request WHERE state NOT IN ('failed', 'expired')"
    assert {row[0] for row in acts.desk.rows(states)} == {first, second}
    assert acts.answer(first, "done")[0] == 200
    states = "SELECT request_id::text, state, outcome FROM hub.person_act ORDER BY created_at, id"
    assert acts.desk.rows(states) == [(first, "done", "done"), (second, "waiting", None)]


def test_an_act_offered_for_another_account_is_refused(checkpoints: Checkpoints) -> None:
    """The person connected another account in another window since the page named theirs."""
    acts = Acts(checkpoints)
    named(checkpoints, acts.writer.id, 303)
    right(checkpoints, "admin", 303)
    assert reason(acts.ask("close", account_id=ACCOUNT)) == (409, "conflict", "account_changed")
    assert acts.desk.rows("SELECT count(*) FROM hub.person_act") == [(0,)]
    assert acts.ask("close", account_id=303)[0] == 200


def test_who_left_the_organization_writes_nothing(checkpoints: Checkpoints) -> None:
    acts = Acts(checkpoints)
    request = acts.ordered("close")
    left = "UPDATE hub.org_member SET removed_seq = joined_seq + 1000 WHERE principal_id = %s"
    acts.desk.execute(left, acts.writer.id)
    # the request of a person who left reaches no executor, and the act itself refuses it too
    assert acts.may(request) == (404, {"error": "not_found"})
    switches = runs.Switches(records=False, mirror=False)
    with acts.hub.pool.connection() as connection:
        record = b64u_decode(acts.record["sig"])
        answer = store.ask(connection, UUID(request), ACCOUNT, record, switches=switches, now=acts.hub.clock())
    assert answer["reason"] == "rights_lost"
    assert acts.desk.rows("SELECT written_at FROM hub.person_act") == [(None,)]


def test_without_a_known_right_nothing_is_offered(checkpoints: Checkpoints) -> None:
    acts = Acts(checkpoints, role=None)
    assert acts.shown("close")[0] == "account_unknown"
    named(checkpoints, acts.writer.id)
    assert acts.shown("close")[0] == "right_unread"
    right(checkpoints, "admin", at=acts.hub.clock() - rights.MAX_AGE - timedelta(seconds=1))
    assert acts.page()[1]["right"]["reason"] == "right_unread"
    assert reason(acts.ask("close")) == (409, "conflict", "right_unread")


def test_an_executor_from_before_judges_the_account_it_opened(checkpoints: Checkpoints) -> None:
    """The client named an administrator's account; the record holds another one, which GitHub gives no right. Such an
    executor names no record, so in a kept repository the number it found counts, as it did."""
    acts = Acts(checkpoints, role="admin")
    request = acts.ordered("merge")
    right(checkpoints, "read", 303)
    assert acts.may(request, account=303, older=True)[1]["reason"] == "account_changed"
    assert acts.page()[1]["right"]["account_id"] == 303
    assert reason(acts.ask("merge")) == (409, "conflict", "right_missing")
    right(checkpoints, "write", 303)
    # the act stays bound to the account the person confirmed it for, also now that the other one has the right
    assert acts.may(request, account=303, older=True)[1]["reason"] == "account_changed"
    assert acts.may(acts.ordered("merge"), account=303, older=True)[1]["state"] == "write"
    written = "SELECT account_id, role FROM hub.person_act WHERE written_at IS NOT NULL"
    assert acts.desk.rows(written) == [(303, "write")]


def test_a_record_github_named_no_account_for_writes_nothing(checkpoints: Checkpoints) -> None:
    """Red before: the number of the record was enough, though the person writes it and the token may be another
    account's."""
    acts = Acts(checkpoints)
    named(checkpoints, acts.writer.id)  # named by the client alone
    request = acts.ordered("merge")
    ended = {"state": "ended", "reason": "account_unconfirmed", "act": None, "node_id": None}
    assert acts.may(request)[1] == ended
    assert acts.desk.rows("SELECT written_at FROM hub.person_act") == [(None,)]
    # the same request proves the record, and the executor asks again
    assert acts.prove(request) == (200, {})
    assert acts.may(request)[1]["state"] == "write"


def test_an_account_github_named_for_the_token_ends_the_act_of_another_one(checkpoints: Checkpoints) -> None:
    """The act was ordered for the number the client named; GitHub names another account for the token."""
    acts = Acts(checkpoints)
    named(checkpoints, acts.writer.id)
    request = acts.ordered("merge")
    assert acts.prove(request, 303) == (200, {})
    assert [acts.may(request, account)[1]["reason"] for account in (ACCOUNT, 303)] == ["account_changed"] * 2
    assert acts.desk.rows("SELECT written_at FROM hub.person_act") == [(None,)]


def test_ready_names_the_missing_reviews_and_the_draft(checkpoints: Checkpoints) -> None:
    acts = Acts(checkpoints)
    assert acts.shown("ready") == ("not_draft", [])
    acts.set_pull(draft=True)
    request = acts.ordered("ready", "review1_missing", "review2_missing")
    answer = acts.may(request)[1]
    assert (answer["state"], answer["node_id"], answer["act"]["act"]) == ("write", "PR_node1", "ready")
    acts.set_pull(node_id=None)
    assert acts.shown("ready") == ("facts_missing", [])
    assert acts.shown("merge") == ("facts_missing", [])


def test_a_merge_of_a_draft_names_its_node(checkpoints: Checkpoints) -> None:
    acts = Acts(checkpoints)
    acts.set_pull(draft=True)
    request = acts.ordered("merge", "draft")
    assert acts.may(request)[1]["node_id"] == "PR_node1"


def test_a_recorded_review_is_no_condition_of_ready(checkpoints: Checkpoints) -> None:
    acts = Acts(checkpoints)
    acts.set_pull(draft=True)
    before = acts.shown("ready")[1]
    reviewed(checkpoints, NUMBER, 1)
    assert set(acts.shown("ready")[1]) <= set(before)


def test_ready_asks_for_no_review_2_of_a_released_pull_request(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADR-1153, amendment of 2026-12-30: a missing Review 2 is no condition of a person's Ready while an admin's
    release stands, as under the organization's setting; a missing Review 1 stays one."""
    monkeypatch.setattr(selfmerge, "_BOUND", [True])
    acts = Acts(checkpoints)
    acts.set_pull(draft=True)
    repo, admin = repo_id(checkpoints, name=KEPT), str(checkpoints.scene.admin.id)
    assert acts.shown("ready")[1] == ["review1_missing", "review2_missing"]
    pull_release(acts.desk, repo, NUMBER, admin)
    assert acts.shown("ready")[1] == ["review1_missing"]
    pull_release(acts.desk, repo, NUMBER, admin, released=False)
    assert acts.shown("ready")[1] == ["review1_missing", "review2_missing"]
    merge_rule(acts.desk, KEPT)
    assert acts.shown("ready")[1] == ["review1_missing"]


def test_an_agent_and_a_session_bring_no_request_of_the_person(checkpoints: Checkpoints) -> None:
    """A request the person signed counts for the person alone: an agent with full access signs its own
    (`test_agent_acts`) or asks for the act (`test_every_repository`), a session does neither."""
    acts = Acts(checkpoints)
    for client in (local_client(checkpoints, acts.writer.id), session_client(checkpoints, acts.writer.id)):
        assert acts.ask("close", actor=client)[0] in (401, 403)
    assert acts.desk.rows("SELECT count(*) FROM hub.person_act") == [(0,)]


def test_the_release_is_merged_only_by_its_approval(checkpoints: Checkpoints) -> None:
    acts = Acts(checkpoints)
    answer = acts.ask("merge", repo="DFXswiss/agent", base="main")
    assert reason(answer) == (403, "forbidden", "release_approval_required")
    assert acts.desk.rows("SELECT count(*) FROM hub.person_act") == [(0,)]


def test_another_organizations_member_sees_and_orders_nothing(checkpoints: Checkpoints) -> None:
    acts = Acts(checkpoints)
    stranger = checkpoints.scene.stranger
    named(checkpoints, stranger.id, 404)
    assert acts.page(stranger)[0] in (403, 404)
    assert acts.ask("close", actor=stranger, sealed=acts.sealed(by=stranger))[0] in (403, 404)


def test_an_unknown_pull_request_is_not_found(checkpoints: Checkpoints) -> None:
    acts = Acts(checkpoints)
    assert acts.page(number=NUMBER + 1)[0] == 404
    assert reason(acts.ask("close", number=NUMBER + 1)) == (409, "conflict", "pull_unknown")


def test_only_a_central_executor_takes_the_request(checkpoints: Checkpoints) -> None:
    acts = Acts(checkpoints)
    device = runner(acts.sealer)
    status, body = acts.ask("close", sealed=acts.sealed(to=device))
    assert (status, body["error"]) == (403, "device_not_assigned")
    acts.announce(["central.requests"])
    assert acts.ask("close")[1]["error"] == "peer_outdated"
    sent = acts.writer.browser.post("/v1/device-requests", json={"envelope": acts.sealed()})
    assert (sent.status_code, sent.json()) == (400, {"error": "header_invalid"})


def test_a_request_is_used_for_one_act(checkpoints: Checkpoints) -> None:
    acts = Acts(checkpoints)
    envelope = acts.sealed()
    assert acts.ask("close", sealed=envelope)[0] == 200
    assert acts.ask("approve", sealed=envelope) == (409, {"error": "id_conflict"})


@pytest.mark.parametrize(
    "body",
    [
        {"act": "delete"},
        {"method": None},
        {"run_id": 5},
        {"head_sha": "HEAD"},
        {"extra": 1},
        {"passed_over": ["x"] * 81},
    ],
)
def test_a_body_out_of_form_is_refused(checkpoints: Checkpoints, body: dict[str, Any]) -> None:
    acts = Acts(checkpoints)
    client = acts.writer.browser
    sent = {
        "act": "merge",
        "repo": REPO,
        "number": NUMBER,
        "base": "develop",
        "head_sha": HEAD,
        "method": "squash",
        "passed_over": [],
        "request": acts.sealed(),
        **body,
    }
    answer = client.post(acts.path, json=sent, extensions={"contract": False})
    assert (answer.status_code, answer.json()["error"]) == (400, "request_invalid")


def workflow_run(acts: Acts, status: str = "completed") -> int:
    now = acts.hub.clock() - timedelta(minutes=5)
    acts.desk.execute(
        "INSERT INTO hub.gh_workflow_run (id, owner, repository_id, head_sha, attempt, workflow_file, status,"
        " conclusion, linked_numbers, created_at, head_branch, head_repository_id, fact_digest, as_of, written_at,"
        " source) VALUES (77, 'dfxswiss', %s, %s, 1, '.github/workflows/ci.yaml', %s, %s, '{}', %s, 'feature', %s,"
        " sha256('a'), %s, %s, 'read')",
        GITHUB[KEPT],
        HEAD,
        status,
        "failure" if status == "completed" else None,
        now,
        GITHUB[KEPT],
        now,
        now,
    )
    return 77


def test_a_rerun_past_the_platforms_rule(checkpoints: Checkpoints) -> None:
    """The platform's own start of runs refuses it (no Review 1, no catalogue); GitHub lets the writer re-run it."""
    acts = Acts(checkpoints)
    run = workflow_run(acts)
    status, body = acts.ask("rerun", run_id=run)
    held = body["detail"]["open_conditions"]
    assert (status, body["detail"]["reason"], len(held)) == (409, "conditions_changed", 1)
    request = acts.ordered("rerun", *held, run_id=run)
    answer = acts.may(request)[1]
    assert (answer["state"], answer["act"]["run_id"], answer["act"]["number"]) == ("write", run, None)
    assert acts.answer(request, "done") == (200, {})
    assert acts.audit()[-1][:3] == ("ok", "ended", "rerun")


def test_a_run_github_cannot_run_again_stays_refused(checkpoints: Checkpoints) -> None:
    acts = Acts(checkpoints)
    assert acts.ask("rerun", run_id=12345)[0] == 409
    right(checkpoints, "read")
    assert reason(acts.ask("rerun", run_id=workflow_run(acts)))[2] in ("right_missing", "conditions_changed")


def test_a_start_past_the_platforms_rule(checkpoints: Checkpoints) -> None:
    acts = Acts(checkpoints)
    status, body = acts.ask("dispatch", workflow="ci.yaml", branch="feature")
    assert (status, body["detail"]["reason"]) == (409, "conditions_changed")
    held = body["detail"]["open_conditions"]
    request = acts.ordered("dispatch", *held, workflow="ci.yaml", branch="feature")
    assert acts.may(request)[1]["act"]["workflow"] == "ci.yaml"


def test_the_name_of_the_account_is_kept_once(checkpoints: Checkpoints) -> None:
    acts = Acts(checkpoints, role=None)
    browser = acts.writer.browser
    for account in (ACCOUNT, ACCOUNT, 303):
        sent = browser.put("/v1/me/github-account", json={"account_id": account})
        assert (sent.status_code, sent.json()) == (200, {})
    assert acts.desk.rows("SELECT account_id, confirmed_at FROM hub.github_account") == [(303, None)]


def test_many_names_go_on_in_the_next_audit_row(checkpoints: Checkpoints) -> None:
    acts = Acts(checkpoints)
    held = [f"condition_{number:02d}_{'x' * 40}" for number in range(12)]
    conditions_of(checkpoints, held)
    acts.ordered("merge", *held)
    rows = acts.audit()
    assert len(rows) > 1
    assert all(len(row[3]) <= 256 for row in rows)
    assert acts.desk.rows("SELECT passed_over FROM hub.person_act") == [(held,)]


def test_an_act_on_a_draft_waits_for_its_node(checkpoints: Checkpoints) -> None:
    """Ready and the merge of a draft need the pull request's GraphQL ID; the hub's reader may not have it yet."""
    acts = Acts(checkpoints)
    acts.set_pull(draft=True, node_id=None)
    assert acts.shown("merge")[0] == acts.shown("ready")[0] == "facts_missing"
    acts.set_pull(draft=False)
    assert acts.shown("merge") == (None, [])


def test_a_merge_a_conflict_holds_is_refused(checkpoints: Checkpoints) -> None:
    acts = Acts(checkpoints)
    acts.set_pull(mergeable="conflict", mergeable_head_sha=HEAD, mergeable_current=True)
    assert reason(acts.ask("merge")) == (409, "conflict", "not_mergeable")


def test_a_request_without_its_act_is_ended(checkpoints: Checkpoints) -> None:
    """Fail closed: an active request whose act is not kept gives no permission, and its outcome changes nothing."""
    acts = Acts(checkpoints)
    request = acts.ordered("close")
    acts.desk.execute("UPDATE hub.person_act SET request_id = %s", uuid7())
    assert acts.may(request)[1] == {"state": "ended", "reason": "replaced", "act": None, "node_id": None}
    assert acts.answer(request, "done") == (200, {})
    assert [row[1] for row in acts.audit()] == ["ordered"]


def test_a_start_in_an_unknown_repository_is_a_condition_or_refused(checkpoints: Checkpoints) -> None:
    acts = Acts(checkpoints)
    assert acts.ask("dispatch", repo="DFXswiss/unknown", workflow="ci.yaml", branch="feature")[0] in (404, 409)
    assert acts.desk.rows("SELECT count(*) FROM hub.person_act") == [(0,)]


@pytest.mark.parametrize(
    ("raised", "wanted"),
    [
        (HubError("forbidden", detail={"reason": "led_by_other"}), "led_by_other"),
        (HubError("forbidden"), "forbidden"),
        (None, None),
    ],
)
def test_what_the_platforms_own_start_refuses_is_the_condition(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch, raised: HubError | None, wanted: str | None
) -> None:
    acts = Acts(checkpoints)

    def judged(*_args: Any, **_named: Any) -> None:
        if raised is not None:
            raise raised

    monkeypatch.setattr(runs, "judge", judged)
    status, body = acts.ask("dispatch", workflow="ci.yaml", branch="feature")
    if wanted is None:
        assert (status, body["act"]["passed_over"]) == (200, [])
        return
    assert (status, body["detail"]) == (409, {"reason": "conditions_changed", "open_conditions": [wanted]})
