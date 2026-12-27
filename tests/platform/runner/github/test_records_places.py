"""U-RUN-github (pull request records, switch `records_decide`): the merge pre-check and the facts of a merge
obligation (`review_rule.facts`, `obligations.read`), the approval gate (`approval_gate`) and the CI controller with
the runner's answer of `review` (`ci.area.Area.review`; `ci.controller.Controller._review1`, the one rule of `_gate`
and of every queued check) take the hub's review facts of a head while the review records decide, and decide by the
comments as before while the hub says so. The obligation and the gate run through their real call chains with GitHub,
the hub's client and the A38 guard's assessment as the only fakes: each with both states of the switch, a head without
a record, a record of an earlier head and a hub out of reach. The controller is driven through its real tick and poll
as a table: source (comment, record) x answer (clean, none, no longer counts, unreadable) x head (a queued check, only
started or ended checks, a head it does not follow), the runner (answers, away, `not_ready`, `internal`, `unknown_op`)
and the change of the source in both directions."""

from __future__ import annotations

import asyncio
import functools
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from agent_cli import a38_guard, a38_review
from agent_runner.ci.area import NOT_READY, Area
from agent_runner.ci.controller import BY_COMMENT, BY_RECORD, BY_RELEASE, HELD, HELD_RECORD, Controller
from agent_runner.ci.github import Pull
from agent_runner.ci.link import LinkDown, LinkRefused
from agent_runner.contexts import obligations
from agent_runner.github import approval_gate, review_records, review_rule
from agent_runner.github.a38 import Transient
from agent_runner.github.client import GitHubError
from agent_runner.sync.http import HubRefusal, HubTransportError
from tests.platform.runner.ci.kit import SHA
from tests.platform.runner.ci.test_again import ONE_HEAVY
from tests.platform.runner.ci.test_controller import (
    HEAVY_DEFINITION,
    NEW,
    SINCE,
    _controller,
    _head,
    _release_controller,
    _statuses,
    _tick,
)
from tests.platform.runner.ci.test_controller import _by_hand as _both_by_hand
from tests.platform.runner.github.test_approval_gate import POLICY, FakeClient, comment, round_context, routes_of
from tests.platform.runner.github.test_approval_gate import pull as gate_pull
from tests.platform.runner.github.test_approval_gate import run as gate_run
from tests.platform.runner.github.test_review_records import Hub
from tests.platform.runner.github.test_review_rule import A38 as A38_BASE
from tests.platform.runner.github.test_review_rule import PullGitHub, serve

REPO = "octo-org/hello"
HEAD = "a" * 40
EARLIER = "b" * 40
AT = "2026-12-23T10:00:00.000Z"


def run(*, defects: int = 0, counts: bool = True) -> review_records.Run:
    return review_records.Run(at=AT, defects=defects, model=None, counts=counts, clean=counts and defects == 0)


NONE = review_records.Reviews(records=True, head=HEAD, pull=7, current=HEAD)
"""The records decide and the head has no record."""
BOTH = review_records.Reviews(records=True, head=HEAD, pull=7, current=HEAD, review1=run(), review2=run())
UNREAD = review_records.Reviews(records=True, unread=review_records.UNREACHABLE)


class Answering:
    """The hub's review facts of a head (`review_records.read` with the runner's context): one answer, the asks kept."""

    def __init__(self, found: review_records.Reviews) -> None:
        self.found = found
        self.asked: list[tuple[Any, ...]] = []

    async def __call__(self, *args: Any) -> review_records.Reviews:
        self.asked.append(args)
        return self.found


def answering(found: review_records.Reviews) -> Answering:
    return Answering(found)


def published(monkeypatch: pytest.MonkeyPatch, answers: Any, *, switch: bool, api: int = 14) -> Hub:
    """The device's hub client (`Hub`: the answer per head, or the error it raises) and the switch as the hub's
    device state names it."""
    hub = Hub(answers)
    monkeypatch.setattr(review_records, "runtime", lambda _context: SimpleNamespace(client=hub))
    monkeypatch.setattr(review_records, "ASKS", [False])  # restored after the test, as `publish` sets them
    monkeypatch.setattr(review_records, "NAMES_BASE", [False])
    review_records.publish({"limits": {"api": api, "records_decide": switch}})
    return hub


CLEAN_RUN = {"at": AT, "defects": 0, "model": None, "counts": True, "clean": True}


def record(number: int, *, review1: Any = None, review2: Any = None, head: str = HEAD) -> dict[str, Any]:
    """The hub's answer for `head` of the pull request `number` (`contracts/api/device-core-reviews.response.json`)."""
    pulled = {"number": number, "head_sha": HEAD}
    return {"records": True, "head_sha": head, "pull": pulled, "review1": review1, "review2": review2}


# -- the merge pre-check and the facts of a merge obligation -----------------------------------------------------------


@pytest.mark.parametrize(
    ("found", "words"),
    [
        (review_records.COMMENTS, None),
        (NONE, ("missing", "missing")),
        (BOTH, ("ok", "clean")),
        (review_records.Reviews(records=True, head=HEAD, review1=run(), review2=run(defects=2)), ("ok", "defects")),
        (review_records.Reviews(records=True, head=HEAD, review1=run(), review2=run(counts=False)), ("ok", "model")),
        (review_records.Reviews(records=True, head=HEAD, review1=run(defects=1), review2=run()), ("missing", "clean")),
        (UNREAD, ("unread", "unread")),
    ],
)
def test_the_facts_of_a_merge_are_the_records_of_the_head(found: Any, words: tuple[str, str] | None) -> None:
    facts = review_rule.from_records(found)
    assert (None if facts is None else (facts.review1, facts.review2)) == words


def merge_facts(reviews: Any) -> review_rule.Reviews:
    client: Any = object()  # read only while the comments decide
    return asyncio.run(review_rule.facts(client, REPO, 7, HEAD, review_rule.Requirement(), reviews=reviews))


def test_the_merge_pre_check_reads_no_comment_while_the_records_decide(monkeypatch: pytest.MonkeyPatch) -> None:
    def no_comments(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("a comment was read")

    monkeypatch.setattr(review_rule, "read_sync", no_comments)
    reviews = answering(NONE)
    found = merge_facts(reviews)
    assert (found.review1, found.review2, reviews.asked) == ("missing", "missing", [(REPO, HEAD, 7)])
    assert review_rule.code(found) == "review1_missing"
    assert review_rule.code(merge_facts(answering(BOTH))) is None
    assert review_rule.code(merge_facts(answering(UNREAD))) == "review_unreadable"


def test_the_refusal_asks_for_the_record_while_the_records_decide() -> None:
    facts = review_rule.from_records(review_records.Reviews(records=True, head=HEAD, review1=run(defects=1)))
    assert facts is not None
    assert facts.records
    found = "review1_missing"
    assert review_rule.code(facts) == found
    text = review_rule.refusal_text(found, records=facts.records)
    assert text.startswith("review_rule=review1_missing: ")
    assert "review.verdict" in text
    assert "comment" not in review_rule.refusal_text("review2_missing", records=True)
    assert review_rule.refusal_text(found) == f"review_rule={found}: {review_rule.CODES[found]}"
    assert set(review_rule.RECORD_CODES) < set(review_rule.CODES)


def test_the_merge_pre_check_reads_the_comments_while_they_decide(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(review_rule, "read_sync", lambda *_args, **_kwargs: review_rule.Reviews("ok", "clean"))
    found = merge_facts(answering(review_records.COMMENTS))
    assert (found.review1, found.review2) == ("ok", "clean")


OK_CLEAN = {"review1": "ok", "review2": "clean"}
MISSING = {"review1": "missing", "review2": "missing"}
UNREAD_WORDS = {"review1": "unread", "review2": "unread"}
ASKED = [f"GET /v1/device/core-reviews/{REPO}/{HEAD}?number=1"]


@pytest.mark.parametrize(
    ("switch", "answers", "expected"),
    [
        (False, {HEAD: record(1)}, (OK_CLEAN, False, [])),  # the switch off: the comments, the hub not asked
        (False, HubTransportError("unreachable"), (OK_CLEAN, False, [])),
        (True, {HEAD: record(1)}, (MISSING, True, ASKED)),  # no record of the merged head: no comment counts
        (True, {HEAD: record(1), EARLIER: record(1, review1=CLEAN_RUN, head=EARLIER)}, (MISSING, True, ASKED)),
        (True, {HEAD: record(1, review1=CLEAN_RUN, review2=CLEAN_RUN)}, (OK_CLEAN, True, ASKED)),
        (True, HubTransportError("unreachable"), (UNREAD_WORDS, True, ASKED)),
        (True, HubRefusal(503, "unavailable"), (UNREAD_WORDS, True, ASKED)),
        (True, {HEAD: record(2)}, (UNREAD_WORDS, True, ASKED)),  # the answer of another pull request
        (True, {HEAD: {"records": False, "reason": "not_core"}}, (OK_CLEAN, False, ASKED)),
    ],
)
def test_the_obligation_reads_the_records_through_the_rule_of_the_merged_base(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, switch: bool, answers: Any, expected: tuple[Any, bool, list[str]]
) -> None:
    """`obligations.read` -> `facts_of` -> `review_rule.requirement` (the policy, GitHub's repository and override) ->
    `review_rule.facts` -> `review_records.read`; only GitHub, the hub's client and the comments' reader are fakes.
    `expected`: the two words, whether the records gave them and the hub's reads."""
    _words, recorded, _asked = expected
    serve(tmp_path, monkeypatch, {"main": A38_BASE})
    hub = published(monkeypatch, answers, switch=switch)
    comments: list[tuple[Any, ...]] = []

    def read_sync(_api: Any, repo: str, number: int, head: str, **_kwargs: Any) -> review_rule.Reviews:
        comments.append((repo, number, head))
        return review_rule.Reviews("ok", "clean")

    monkeypatch.setattr(review_rule, "read_sync", read_sync)
    env: Any = SimpleNamespace(sessions=SimpleNamespace(context=object()))
    obligations.remember(env, "op", {"read_reviews": True})
    client: Any = PullGitHub()
    asyncio.run(obligations.read(env, "op", client, REPO, 1))
    found = obligations.kept(env)
    assert (found.facts["op"], "op" in found.recorded, hub.calls) == expected
    assert comments == ([] if recorded else [(REPO, 1, HEAD)])
    text = obligations.text(REPO, 1, found.owed["op"], found.facts["op"], records=recorded)
    assert ("review.verdict" in text) is recorded
    assert ("A38 review comments" in text) is not recorded
    assert text.isascii()


# -- the approval gate ------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("found", "reasons"),
    [
        (NONE, (approval_gate.RECORD1_MISSING, approval_gate.SECOND_REVIEW_MISSING)),
        (BOTH, ()),
        (
            review_records.Reviews(records=True, head=HEAD, review1=run(), review2=run(counts=False)),
            (approval_gate.RECORD2_NOT_CLEAN,),
        ),
        (UNREAD, (f"{approval_gate.RECORDS_UNREAD}: {review_records.UNREACHABLE}",)),
    ],
)
def test_the_gate_judges_the_records_of_the_head(found: Any, reasons: tuple[str, ...]) -> None:
    assert approval_gate.record_reasons(found) == reasons


@pytest.mark.parametrize(
    ("found", "reasons"),
    [
        (NONE, (approval_gate.RECORD1_MISSING,)),
        (review_records.Reviews(records=True, head=HEAD, review1=run()), ()),
        (review_records.Reviews(records=True, head=HEAD, review1=run(), review2=run(counts=False)), ()),
        (
            review_records.Reviews(records=True, head=HEAD, review1=run(), review2=run(defects=1)),
            (approval_gate.RECORD2_NOT_CLEAN,),
        ),
        (
            review_records.Reviews(records=True, head=HEAD, review1=run(), review2=run(defects=1, counts=False)),
            (approval_gate.RECORD2_NOT_CLEAN,),
        ),
        (UNREAD, (f"{approval_gate.RECORDS_UNREAD}: {review_records.UNREACHABLE}",)),
    ],
    ids=["none", "review1-only", "review2-uncounted", "review2-blocker", "uncounted-blocker", "unread"],
)
def test_where_review_2_follows_the_merge_only_its_blocker_holds(found: Any, reasons: tuple[str, ...]) -> None:
    """ADR-1153, amendments of 2026-12-24 and 2026-12-27 (switch `hub_self_merge`): a missing Review 2 holds nothing,
    one with a merge blocker holds whoever reviewed (red before), and an unread answer holds everything (fail
    closed)."""
    assert approval_gate.record_reasons(found, after=True) == reasons


def test_the_pairs_whose_review_2_follows_come_with_the_device_state() -> None:
    """`limits.review2_after` names the pairs only while the hub's switch `hub_self_merge` is on; an entry outside the
    contract, an older hub and no device state name none."""
    pairs = [{"repo": "DFXswiss/Agent", "base": "develop"}, {"repo": 1, "base": "develop"}, "develop"]
    try:
        review_records.publish({"limits": {"review2_after": pairs}})
        assert review_records.follows("dfxswiss/agent", "develop")
        assert not review_records.follows("dfxswiss/agent", "staging")
        review_records.publish({"limits": {"review2_after": "dfxswiss/agent"}})
        assert not review_records.follows("dfxswiss/agent", "develop")
        review_records.publish({"limits": {}})
        assert not review_records.follows("dfxswiss/agent", "develop")
    finally:
        review_records.publish(None)
        review_records.PUBLISHED[0] = None


def test_the_gates_assessment_leaves_out_the_review_comments_while_the_records_decide() -> None:
    reviews = ["second review comment missing"]
    found = SimpleNamespace(ok=False, report_gate_ok=True, reasons=reviews, review_reasons=reviews, status="fail")
    assert approval_gate._without_reviews(found) == ()
    found = SimpleNamespace(
        ok=False, report_gate_ok=False, reasons=["report missing", *reviews], review_reasons=reviews, status="fail"
    )
    assert approval_gate._without_reviews(found) == ("report missing",)
    found = SimpleNamespace(ok=False, report_gate_ok=False, reasons=reviews, review_reasons=reviews, status="fail")
    assert approval_gate._without_reviews(found) == (f"{approval_gate.REPORT_GATE_UNNAMED}: status fail",)


GATE_REPO = "DFXswiss/app"
"""A repository the shipped policy judges inline without its guard (`a38.inline`, `a38.guard_removed`)."""
THREADS: dict[str, Any] = {"reviewThreads": {"nodes": [], "pageInfo": {"hasNextPage": False}}}
NO_THREADS: tuple[dict[str, Any], list[Any]] = ({"repository": {"pullRequest": THREADS}}, [])
"""GitHub's answer of the pull request's review threads (`a38_review._load_threads`): none open."""
UNREAD_THREADS: tuple[dict[str, Any], list[Any]] = ({"repository": None}, [])
"""An answer of the review threads the guard cannot read."""
COMMENT_REASON = "a reason of the review comments"
GATE_ASKED = [f"GET /v1/device/core-reviews/{GATE_REPO}/{HEAD}?number=5"]


def gate_client(threads: Any) -> FakeClient:
    """GitHub of the gate's round: the pull request 5 of `GATE_REPO`, its repository, its review threads and the writes
    of the gate (its check run; no held run to release)."""
    routes = routes_of(gate_pull(), [gate_run("build")])
    routes[("GET", f"/repos/{GATE_REPO}")] = {"default_branch": "develop"}
    routes[("POST", f"/repos/{GATE_REPO}/check-runs")] = {}
    routes[("GET", f"/repos/{GATE_REPO}/actions/runs")] = {"workflow_runs": []}
    client = FakeClient(routes)
    client.graphql = threads
    return client


def gate_round(
    monkeypatch: pytest.MonkeyPatch, answers: Any, *, switch: bool, threads: Any = NO_THREADS, api: int = 14
) -> tuple[approval_gate.Facts, Hub, list[tuple[str, int]], FakeClient]:
    """One round of the gate through its real chain (`judge_repo` -> `judge` -> `read_facts` -> `_review_facts` ->
    `threads_sync`, and `_assessed` -> `assess_sync`): GitHub (`FakeClient`), the hub's client (`Hub`), the comments'
    reader of the guard and the guard's own assessment (`a38_guard.assess_pull`, failing on the review comment only,
    its report gate passed) are the fakes. The facts the gate judged, the hub, the comments read and GitHub."""
    hub = published(monkeypatch, answers, switch=switch, api=api)
    comments: list[tuple[str, int]] = []

    def reviews_sync(_api: Any, _rule: Any, repo: str, number: int, *_args: Any, **_kwargs: Any) -> Any:
        comments.append((repo, number))
        return (COMMENT_REASON,), False, HEAD

    second = approval_gate.SECOND_REVIEW_MISSING
    assessed = SimpleNamespace(
        ok=False, status="fail", reasons=[second], review_reasons=[second], report_gate_ok=True, head_sha=HEAD
    )
    current = SimpleNamespace(head_sha=HEAD, base_sha=EARLIER)
    monkeypatch.setattr(approval_gate, "reviews_sync", reviews_sync)
    monkeypatch.setattr(approval_gate, "current_pull", lambda _api, _repo, _number: current)

    def assess(*_args: Any, **named: Any) -> Any:
        ASSESSED.append(named)
        return assessed

    monkeypatch.setattr(a38_guard, "assess_pull", assess)
    seen: list[approval_gate.Facts] = []
    evaluate = approval_gate.evaluate

    def judged(rule: Any, facts: approval_gate.Facts) -> approval_gate.Decision:
        seen.append(facts)
        return evaluate(rule, facts)

    monkeypatch.setattr(approval_gate, "evaluate", judged)
    client = gate_client(threads)
    fake: Any = client
    count = asyncio.run(
        approval_gate.judge_repo(round_context(), fake, POLICY, GATE_REPO, numbers={5}, commits=set(), sweep=False)
    )
    assert count == 1
    assert len(seen) == 1
    return seen[0], hub, comments, client


UNREAD_REASON = approval_gate.RECORDS_UNREAD
ASSESSED: list[dict[str, Any]] = []
"""The named arguments of each call of the guard's assessment in `gate_round`."""
NOT_CLEAN = {**CLEAN_RUN, "defects": 1, "clean": False}


@pytest.mark.parametrize(
    ("answers", "switch", "review_at"),
    [
        ({HEAD: record(5, review1=CLEAN_RUN)}, True, AT),
        ({HEAD: record(5)}, True, ""),
        ({HEAD: record(5, review1=NOT_CLEAN)}, True, ""),
        ({HEAD: record(5, review1=CLEAN_RUN)}, False, None),
    ],
    ids=["clean-record", "no-record", "record-with-defects", "comments-decide"],
)
def test_the_guard_orders_the_report_after_the_review_1_record_while_the_records_decide(
    monkeypatch: pytest.MonkeyPatch, answers: Any, switch: bool, review_at: str | None
) -> None:
    """While the review records decide, the gate hands the guard the time of the clean, counting Review 1 record of
    the head (`Reviews.review1_at` -> `read_facts` -> `assess_sync` -> `assess_pull` `review_at`), '' without one, so
    the guard fails closed with its own reason; while the comments decide it names none."""
    ASSESSED.clear()
    gate_round(monkeypatch, answers, switch=switch)
    assert [named.get("review_at") for named in ASSESSED] == [review_at]


@pytest.mark.parametrize(
    ("answers", "reasons"),
    [
        ({HEAD: record(5)}, (approval_gate.RECORD1_MISSING, approval_gate.SECOND_REVIEW_MISSING)),
        (  # a record of an earlier head counts nothing for the head
            {HEAD: record(5), EARLIER: record(5, review1=CLEAN_RUN, review2=CLEAN_RUN, head=EARLIER)},
            (approval_gate.RECORD1_MISSING, approval_gate.SECOND_REVIEW_MISSING),
        ),
        ({HEAD: record(5, review1=CLEAN_RUN, review2=CLEAN_RUN)}, ()),
        ({HEAD: record(5, review1=CLEAN_RUN)}, (approval_gate.SECOND_REVIEW_MISSING,)),
        (HubTransportError("unreachable"), (f"{UNREAD_REASON}: {review_records.UNREACHABLE}",)),
        (HubRefusal(503, "unavailable"), (f"{UNREAD_REASON}: {review_records.REFUSED.format(code='unavailable')}",)),
        ({HEAD: record(6)}, (f"{UNREAD_REASON}: {review_records.BROKEN}",)),  # the answer of another pull request
    ],
)
def test_the_gate_judges_the_records_in_its_round_while_the_switch_is_on(
    monkeypatch: pytest.MonkeyPatch, answers: Any, reasons: tuple[str, ...]
) -> None:
    """No comment is read; the guard's assessment counts without its review evaluation of the comments
    (`assess_sync` with `records`), so a missing review comment turns nothing red that the records hold."""
    facts, hub, comments, client = gate_round(monkeypatch, answers, switch=True)
    assert (facts.review_reasons, facts.a38_reasons, comments, hub.calls) == (reasons, (), [], GATE_ASKED)
    posted = client.posted()[-1]  # the gate's check run of the head: green only without a reason of the reviews
    assert posted["head_sha"] == HEAD
    assert not reasons or posted["conclusion"] != "success"


@pytest.mark.parametrize(
    ("follows", "reasons"),
    [(True, ()), (False, (approval_gate.SECOND_REVIEW_MISSING,))],
    ids=["review2-follows", "review2-holds"],
)
def test_the_gates_round_asks_whether_review_2_follows_the_merge_of_its_base(
    monkeypatch: pytest.MonkeyPatch, follows: bool, reasons: tuple[str, ...]
) -> None:
    """ADR-1153, amendment of 2026-12-24: `read_facts` asks `review_records.follows` with the repository and the base
    of the pull request and hands the answer to the records rule, so a clean Review 1 record alone passes only where
    Review 2 follows the merge."""
    asked: list[tuple[str, str]] = []

    def follows_of(repo: str, base: str) -> bool:
        asked.append((repo, base))
        return follows

    monkeypatch.setattr(review_records, "follows", follows_of)
    facts, _hub, _comments, _client = gate_round(monkeypatch, {HEAD: record(5, review1=CLEAN_RUN)}, switch=True)
    assert (facts.review_reasons, asked) == (reasons, [(GATE_REPO, facts.base_ref)])


@pytest.mark.parametrize(
    ("follows", "reasons"),
    [(True, ()), (False, (approval_gate.SECOND_REVIEW_MISSING,))],
    ids=["review2-follows", "review2-holds"],
)
def test_the_gates_round_takes_the_hubs_answer_for_the_one_pull_request(
    monkeypatch: pytest.MonkeyPatch, follows: bool, reasons: tuple[str, ...]
) -> None:
    """ADR-1153, amendment of 2026-12-26: a rule for the pull requests of admins is in no pair of the device state, so
    the gate asks the hub about the pull request it judges, and a clean Review 1 record alone passes where the hub says
    that Review 2 follows its merge."""
    answers = {HEAD: {**record(5, review1=CLEAN_RUN), "review2_follows": follows}}
    facts, hub, _comments, _client = gate_round(monkeypatch, answers, switch=True, api=review_records.FOLLOWS_API)
    assert not review_records.follows(GATE_REPO, facts.base_ref)
    assert (facts.review_reasons, hub.calls) == (reasons, [f"{GATE_ASKED[0]}&follows=1"])


@pytest.mark.parametrize(
    ("follows", "reasons"),
    [(True, ()), (False, (approval_gate.SECOND_REVIEW_MISSING,))],
    ids=["review2-follows", "review2-holds"],
)
def test_the_hubs_answer_for_the_pull_request_wins_over_the_last_device_state(
    monkeypatch: pytest.MonkeyPatch, follows: bool, reasons: tuple[str, ...]
) -> None:
    """The device state read before an admin's change says the opposite of the hub's answer just read: the answer
    decides, and the hub is told the base GitHub names. Red before: a pair of the old device state let a pull request
    pass without Review 2 although the hub answered that Review 2 holds it."""
    monkeypatch.setattr(review_records, "follows", lambda _repo, _base: not follows)
    answers = {HEAD: {**record(5, review1=CLEAN_RUN), "review2_follows": follows}}
    facts, hub, _comments, _client = gate_round(monkeypatch, answers, switch=True, api=review_records.BASE_API)
    asked = f"{GATE_ASKED[0]}&follows=1&base={facts.base_ref}"
    assert (facts.review_reasons, hub.calls) == (reasons, [asked])


def test_the_gate_holds_on_review_threads_it_cannot_read_while_the_switch_is_on(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    answers = {HEAD: record(5, review1=CLEAN_RUN, review2=CLEAN_RUN)}
    facts, _hub, comments, _client = gate_round(monkeypatch, answers, switch=True, threads=UNREAD_THREADS)
    assert (facts.review_reasons, comments) == (("review thread query failed",), [])


def test_the_gate_fails_closed_on_an_unexpected_error_of_the_guards_thread_reader(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`threads_sync` in the gate's round: an error the guard's code raises on an answer it does not expect is a
    reason, never a pass."""

    def odd(*_args: Any) -> Any:
        raise ValueError("an answer the guard does not expect")

    monkeypatch.setattr(a38_review, "_load_threads", odd)
    answers = {HEAD: record(5, review1=CLEAN_RUN, review2=CLEAN_RUN)}
    facts, _hub, comments, client = gate_round(monkeypatch, answers, switch=True)
    assert (facts.review_reasons, comments) == (("review threads unreadable: ValueError",), [])
    assert client.posted()[-1]["conclusion"] != "success"


def test_a_transient_github_failure_of_the_threads_reaches_the_round_as_githubs_own_error() -> None:
    """`threads_sync` raises the transient failure (`Transient`) instead of a reason, and `_record_review` hands the
    round GitHub's own error, so the round tries again."""
    error = GitHubError("rate_limited", status=403, retryable=True)
    client = gate_client(NO_THREADS)
    client.graphql = error
    found = review_records.Reviews(records=True, head=HEAD, pull=5, current=HEAD)
    fake: Any = client

    async def main() -> None:
        api = approval_gate.GateApi(fake, asyncio.get_running_loop())
        with pytest.raises(Transient) as raised:
            await asyncio.to_thread(approval_gate.threads_sync, api, GATE_REPO, 5)
        assert raised.value.error is error
        with pytest.raises(GitHubError) as passed:
            await approval_gate._record_review(fake, POLICY.rule, (GATE_REPO, 5, HEAD), found)
        assert passed.value is error

    asyncio.run(main())


@pytest.mark.parametrize(
    ("switch", "answers", "asked"),
    [
        (False, {HEAD: record(5)}, []),  # the switch off: the hub is not asked
        (False, {HEAD: record(5, review1=CLEAN_RUN, review2=CLEAN_RUN)}, []),
        (False, HubTransportError("unreachable"), []),
        (True, {HEAD: {"records": False, "reason": "not_core"}}, GATE_ASKED),  # the hub lets the comments decide
    ],
)
def test_the_gate_judges_the_comments_as_before_while_they_decide(
    monkeypatch: pytest.MonkeyPatch, switch: bool, answers: Any, asked: list[str]
) -> None:
    facts, hub, comments, _client = gate_round(monkeypatch, answers, switch=switch)
    assert (facts.review_reasons, facts.a38_reasons) == ((COMMENT_REASON,), (approval_gate.SECOND_REVIEW_MISSING,))
    assert (comments, hub.calls) == ([(GATE_REPO, 5)], asked)


def test_the_owners_waiver_is_read_beside_the_records(monkeypatch: pytest.MonkeyPatch) -> None:
    """`read_facts` of a base with A38 reviews while the records decide: the record's reasons, the open threads and the
    owner's waiver of Review 2 from the comments of the pull request."""
    published(monkeypatch, {HEAD: record(5, review1=CLEAN_RUN)}, switch=True)
    client = gate_client(NO_THREADS)
    client.routes[("ITEMS", f"/repos/{GATE_REPO}/issues/5/comments")] = [comment(42, f"ohne review 2: {HEAD[:7]}")]
    rule = replace(POLICY.rule, waiver_accounts=frozenset({42}))
    reviews = functools.partial(review_records.read, object())
    fake: Any = client
    found = asyncio.run(approval_gate.read_facts(fake, rule, GATE_REPO, 5, "agent/approval", reviews=reviews))
    assert (found.review_reasons, found.waiver) == ((approval_gate.SECOND_REVIEW_MISSING,), True)


# -- the CI controller ------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("found", "answer"),
    [
        (NONE, {"first": False, "records": True, "record": "missing"}),
        (BOTH, {"first": True, "records": True, "record": "clean"}),
        (replace(BOTH, review1=run(defects=1)), {"first": False, "records": True, "record": "not_clean"}),
        (UNREAD, {"first": False, "records": True, "record": "unread", "unread": "unreachable"}),
        (
            review_records.Reviews(records=True, unread=review_records.REFUSED.format(code="not_found")),
            {"first": False, "records": True, "record": "unread", "unread": "refused"},
        ),
        (
            review_records.Reviews(records=True, unread=review_records.BROKEN),
            {"first": False, "records": True, "record": "unread", "unread": "broken"},
        ),
    ],
)
def test_the_runner_answers_the_controller_from_the_records_of_the_pull_request(
    found: review_records.Reviews, answer: dict[str, Any]
) -> None:
    facts = answering(found)
    area: Any = SimpleNamespace(workvms=SimpleNamespace(deps=SimpleNamespace(review_facts=facts)))
    assert asyncio.run(Area.review(area, {"repo": REPO, "sha": HEAD, "number": 7})) == answer
    assert asyncio.run(Area.review(area, {"repo": REPO, "sha": HEAD})) == answer  # a controller before `number`
    assert facts.asked == [(REPO, HEAD, 7), (REPO, HEAD, None)]


@pytest.mark.parametrize("number", [True, 0, -1, "7", 7.5, 2**31])
def test_the_runner_refuses_a_review_of_an_invalid_number(number: Any) -> None:
    facts = answering(BOTH)
    area: Any = SimpleNamespace(workvms=SimpleNamespace(deps=SimpleNamespace(review_facts=facts)))
    with pytest.raises(LinkRefused):
        asyncio.run(Area.review(area, {"repo": REPO, "sha": HEAD, "number": number}))
    assert facts.asked == []


COMMENT, RECORD = "comment", "record"
"""What decides Review 1 in a cell of the table: the comments (the switch off) or the review records (the switch on)."""
CLEAN, ABSENT, NO_LONGER, UNREADABLE = "clean", "none", "no_longer", "unreadable"
"""The answer of the deciding source for the head: its clean Review 1, none, a record that no longer counts (a record
with a merge blocker), or an answer that cannot be read (the hub's answer; for the comments: the runner away and GitHub
failing)."""
QUEUED, RUNNING, GATE = "queued", "running", "gate"
"""The head of a cell: one the controller follows with a check queued for room, one whose checks all started or ended
(only the gate asks), and one it does not follow (only the gate asks)."""


def answer(link: Any, github: Any, source: str, found: str, sha: str) -> None:
    """Let the deciding source answer `found` for the head `sha`: the runner's `review` with the hub's record while the
    records decide; this device's record of the comment and GitHub's comments while the comments decide."""
    link.unread = "unreachable" if source == RECORD and found == UNREADABLE else None
    link.record = "not_clean" if found == NO_LONGER else "missing"
    link.first[sha] = found == CLEAN
    if found == CLEAN:
        github.reviewed.add(sha)
    else:
        github.reviewed.discard(sha)
    link.fail.pop("review", None)
    github.fail.pop("first_review", None)
    if source == COMMENT and found == UNREADABLE:
        link.fail["review"] = [LinkDown("x")] * 4
        github.fail["first_review"] = ["x"] * 4


def _by_hand(control: Controller, github: Any) -> None:
    """A person's manual command as in the controller's tests, with `unit` heavy and `lint` light (`ONE_HEAVY`): of two
    heavy checks of a pull request one runs at a time, and here both start on the head's Review 1 alone."""
    _both_by_hand(control, github)
    for ref, raw in list(github.files.items()):
        if raw == HEAVY_DEFINITION:
            github.files[ref] = ONE_HEAVY


def started(link: Any) -> list[str]:
    return sorted(body["check"]["name"] for body in link.ops("check"))


HELD_WHY = {ABSENT: "missing", NO_LONGER: "not_clean", UNREADABLE: "unreachable"}
"""The reason a record's Review 1 is taken back with (`ci.review_revoked ... why=`)."""
BY_OF = {COMMENT: BY_COMMENT, RECORD: BY_RECORD}
"""What counts the head's Review 1 when the source counts it (`Head.reviewed_by`)."""


def counted(source: str, found: str) -> bool:
    """Whether a Review 1 the source counted still counts once it answers `found`: a clean answer; for the comments
    every answer of a runner that answers, since a counted comment stays counted (`_by_comments`)."""
    return found == CLEAN or (source == COMMENT and found != UNREADABLE)


def held_why(source: str, found: str) -> str:
    """Why the Review 1 is taken back: the runner that did not answer for the comments, else the record's reason."""
    return "runner" if source == COMMENT else HELD_WHY[found]


def _round(control: Controller) -> None:
    """One round of the service (`serve`): the poll, then exactly one tick. The poll's own tick between heads
    (`_between`) is not due, since the last tick is set to now before it; `_tick` would run it once the clock moved by
    `TICK_S`, and its second read of `review` would count twice or use up a failure meant for the tick."""

    async def main_() -> None:
        control.advanced_at = control.clock()
        await control.poll()
        await control.advance()

    asyncio.run(main_())


RUNNER_WAIT = f"queued: runner not reachable since {SINCE}"
"""The status of a held check while the runner is away for its Review 1 read (`WAIT_RUNNER`, `Controller._hold`)."""


@pytest.mark.parametrize("found", [CLEAN, ABSENT, NO_LONGER, UNREADABLE])
@pytest.mark.parametrize("source", [COMMENT, RECORD])
def test_a_queued_check_starts_only_on_the_fresh_answer_of_the_deciding_source(
    tmp_path: Path, source: str, found: str
) -> None:
    """The table, head with a queued check: its Review 1 counted (`lint` started, `unit` waits for room), then the
    source answers `found` and room is free. The runner is asked afresh either way. The records: the hub's answer
    alone - only a clean record starts `unit`, any other answer holds it with its reason, and the next clean answer
    starts it. The comments: a counted comment stays counted without a read at GitHub and `unit` starts, unless the
    runner does not answer: then `unit` waits until it does."""
    control, link, github, clock, logs = _controller(tmp_path)
    _by_hand(control, github)
    link.records, link.fits[4] = source == RECORD, False
    answer(link, github, source, CLEAN, SHA)
    _round(control)
    assert started(link) == ["lint"]
    asked, reads = len(link.ops("review")), list(github.reviews)
    answer(link, github, source, found, SHA)
    link.fits[4] = True
    clock[0] += control.config.poll_seconds
    _tick(control, poll=False)
    by, counts = BY_OF[source], counted(source, found)
    assert (len(link.ops("review")) - asked, github.reviews) == (1, reads)
    assert _head(control).reviewed_by == (by if counts else None)
    assert started(link) == (["lint", "unit"] if counts else ["lint"])
    if counts:
        assert not any(line.startswith("ci.review_revoked") for line in logs)
        return
    assert f"ci.review_revoked number=7 by={by} why={held_why(source, found)}" in logs
    # the comments hold here only for a runner away, which the held check names; the records name the record
    assert _statuses(github, "agent/unit")[-1] == ("pending", RUNNER_WAIT if source == COMMENT else HELD_RECORD)
    answer(link, github, source, CLEAN, SHA)
    _tick(control, poll=False)  # asked again: the clean answer starts the held check
    assert started(link) == ["lint", "unit"]


@pytest.mark.parametrize("found", [CLEAN, ABSENT, NO_LONGER, UNREADABLE])
@pytest.mark.parametrize("source", [COMMENT, RECORD])
def test_the_gate_of_a_head_without_a_queued_check_asks_the_deciding_source(
    tmp_path: Path, source: str, found: str
) -> None:
    """The table, head whose checks all started or ended: no tick asks for it, the gate does at every poll and asks the
    runner afresh. The records: the hub's answer keeps or takes back the Review 1, and the gate starts nothing (the hub
    dispatches). The comments: a counted comment stays counted without a read at GitHub and the gate is dispatched as
    before, unless the runner does not answer: then the gate waits for the next poll that it answers in."""
    control, link, github, clock, logs = _controller(tmp_path)
    _by_hand(control, github)
    link.records, github.due = source == RECORD, False  # the gate starts nothing in the first poll
    answer(link, github, source, CLEAN, SHA)
    _round(control)
    assert started(link) == ["lint", "unit"]
    link.finish("ck-000000000001")
    _tick(control, poll=False)
    asked = len(link.ops("review"))
    answer(link, github, source, found, SHA)
    github.due = True
    clock[0] += control.config.poll_seconds
    _round(control)
    by, counts = BY_OF[source], counted(source, found)
    dispatched = [(7, "develop")] if source == COMMENT else []
    assert len(link.ops("review")) - asked == 1
    assert github.gates == (dispatched if counts else [])
    assert _head(control).reviewed_by == (by if counts else None)
    if counts:
        return
    assert f"ci.review_revoked number=7 by={by} why={held_why(source, found)}" in logs
    answer(link, github, source, CLEAN, SHA)
    clock[0] += control.config.poll_seconds
    _round(control)  # the next poll asks again, without a queued check
    assert _head(control).reviewed_by == by
    assert (len(link.ops("review")) - asked, github.gates) == (2, dispatched)


@pytest.mark.parametrize("found", [CLEAN, ABSENT, NO_LONGER, UNREADABLE])
@pytest.mark.parametrize("source", [COMMENT, RECORD])
def test_the_gate_of_a_head_the_controller_does_not_follow_asks_the_deciding_source(
    tmp_path: Path, source: str, found: str
) -> None:
    """The table, head the controller does not follow (no session created its pull request): only the gate asks, and it
    asks the runner first. The records: no comment is read and the gate starts nothing. The comments: GitHub's
    comment, read as before, dispatches the gate; none starts nothing until a later poll finds it, and a runner that
    does not answer holds the gate before any read at GitHub."""
    control, link, github, clock, _logs = _controller(tmp_path)
    link.records = source == RECORD
    github.open = [Pull(9, NEW, "develop")]
    answer(link, github, source, found, NEW)
    _round(control)
    assert control.heads == {}
    asked: list[dict[str, Any]] = [{"repo": control.config.repositories[0].repo, "sha": NEW, "number": 9}]
    assert link.ops("review") == asked
    read = source == COMMENT and found != UNREADABLE
    assert github.reviews == ([(9, NEW)] if read else [])
    dispatched = source == COMMENT and found == CLEAN
    assert github.gates == ([(9, "develop")] if dispatched else [])
    if dispatched:
        return
    answer(link, github, source, CLEAN, NEW)
    clock[0] += control.config.poll_seconds
    _round(control)  # the next poll asks again
    assert link.ops("review") == asked * 2
    assert github.gates == ([(9, "develop")] if source == COMMENT else [])


@pytest.mark.parametrize("head", [QUEUED, RUNNING])
@pytest.mark.parametrize(("before", "after"), [(COMMENT, RECORD), (RECORD, COMMENT)])
def test_a_change_of_the_deciding_source_holds_the_head_until_the_new_source_counts_it(
    tmp_path: Path, before: str, after: str, head: str
) -> None:
    """The table, the source changes in both directions (docs/platform/pull-request-records.md, "The one activation"):
    a Review 1 the old source counted is taken back once the new one decides and has none - by the poll's gate, which
    asks the runner before it may dispatch, before the tick of the same round -; the queued check and the gate start
    only on the new source's Review 1, picked up at the next tick or poll. Real rounds only (poll, then advance)."""
    control, link, github, clock, logs = _controller(tmp_path)
    _by_hand(control, github)
    link.records, link.fits[4], github.due = before == RECORD, head == RUNNING, False
    answer(link, github, before, CLEAN, SHA)
    _round(control)
    assert started(link) == (["lint"] if head == QUEUED else ["lint", "unit"])
    assert _head(control).reviewed_by == before
    link.records, link.fits[4], github.due = after == RECORD, True, True
    answer(link, github, after, ABSENT, SHA)
    clock[0] += control.config.poll_seconds
    asked = len(link.ops("review"))
    _round(control)  # the poll's gate asks the runner first, then the tick asks for the queued check
    why = "missing" if after == RECORD else "no_comment"
    assert f"ci.review_revoked number=7 by={before} why={why}" in logs
    assert len(link.ops("review")) - asked == (2 if head == QUEUED else 1)
    assert _head(control).reviewed_by is None
    assert (started(link), github.gates) == ((["lint"] if head == QUEUED else ["lint", "unit"]), [])
    answer(link, github, after, CLEAN, SHA)
    for _ in range(2):  # a held check is the tick's to read, and the next poll's gate dispatches
        clock[0] += control.config.poll_seconds
        _round(control)
    assert _head(control).reviewed_by == after
    assert started(link) == ["lint", "unit"]
    assert github.gates == ([(7, "develop")] if after == COMMENT else [])


def test_while_the_switch_stays_off_the_controller_reads_dispatches_and_starts_as_before(tmp_path: Path) -> None:
    """The runner's `review` names no records (the switch off): GitHub's Review 1 comment is read once per poll interval
    while it is missing and never again once it counted, it releases the held checks, a check queued for room starts
    on the next tick, and the gate of the reviewed head is dispatched without a read of the comment - with the same
    reads at GitHub as before the records, one request of `review` for every decision, and nothing is taken back."""
    control, link, github, clock, logs = _controller(tmp_path)
    _by_hand(control, github)
    link.first[SHA], link.fits[4] = False, False
    _round(control)
    assert (link.ops("check"), github.reviews, github.gates) == ([], [(7, SHA)], [])  # held; GitHub read once
    github.reviewed.add(SHA)  # the Review 1 comment, posted on another device
    _tick(control, poll=False)
    assert (link.ops("check"), github.reviews) == ([], [(7, SHA)])  # GitHub at most once per poll interval
    clock[0] += control.config.poll_seconds
    _tick(control, poll=False)
    assert github.reviews == [(7, SHA), (7, SHA)]
    assert [body["check"]["name"] for body in link.ops("check")] == ["lint"]  # released; `unit` waits for room
    link.fits[4] = True
    _tick(control, poll=False)
    assert [body["check"]["name"] for body in link.ops("check")] == ["lint", "unit"]
    asyncio.run(control._gate(control.config.repositories[0], Pull(7, SHA, "develop")))
    assert (github.reviews, github.gates) == ([(7, SHA), (7, SHA)], [(7, "develop")])  # no read of a counted comment
    assert len(link.ops("review")) == 5  # three ticks while held, the tick that started `unit`, the gate
    assert _head(control).reviewed_by == BY_COMMENT
    assert not any(line.startswith(("ci.review_revoked", "ci.review_unread")) for line in logs)


def test_a_release_head_is_not_asked_while_the_records_decide(tmp_path: Path) -> None:
    control, link, github, _clock, _logs = _release_controller(tmp_path)
    link.records, link.first = True, {SHA: False}
    github.open = [Pull(9, SHA, "main", head_ref="develop", same_repository=True)]
    _round(control)
    assert (link.ops("review"), github.reviews, github.gates) == ([], [], [])
    assert started(link) == ["lint", "unit"]
    assert control.heads[(control.config.repositories[0].key, 9)].reviewed_by == BY_RELEASE


def test_a_switch_turned_on_right_before_a_poll_dispatches_no_gate_on_a_comment(tmp_path: Path) -> None:
    """Review 2 at 8cba8a17: a head the comment counted, its checks all started, the gate not due; the switch turns on
    right before the next poll, whose gate would dispatch. The gate asks the runner first: the hub keeps no record of
    the head, so the comment's Review 1 is taken back and nothing is dispatched."""
    control, link, github, clock, logs = _controller(tmp_path)
    _by_hand(control, github)
    github.due = False
    _round(control)
    assert (started(link), _head(control).reviewed_by) == (["lint", "unit"], BY_COMMENT)
    link.records, link.first[SHA], github.due = True, False, True
    clock[0] += control.config.poll_seconds
    _round(control)
    assert github.gates == []
    assert f"ci.review_revoked number=7 by={BY_COMMENT} why=missing" in logs


DOWN = {"away": LinkDown("x"), "not_ready": LinkRefused(NOT_READY), "internal": LinkRefused("internal")}
"""A runner that does not answer `review`: away, without its device state, or any refusal but `unknown_op`."""
DOWN_WHY = {
    "away": "runner not reachable",
    "not_ready": f"runner refused review ({NOT_READY})",
    "internal": "runner refused review (internal)",
}
"""What the status of a check held by such a runner names (`WAIT_RUNNER`, `controller.runner_text`)."""


@pytest.mark.parametrize("head", [QUEUED, RUNNING, GATE])
@pytest.mark.parametrize("source", [COMMENT, RECORD])
@pytest.mark.parametrize("failure", sorted(DOWN))
def test_a_runner_that_does_not_answer_holds_whatever_decides(
    tmp_path: Path, failure: str, source: str, head: str
) -> None:
    """The table, the runner's cells, in real rounds (poll, then advance): the Review 1 counted by the source on a
    followed head - a check queued for room, or all checks started - or GitHub shows the comment of a head the
    controller does not follow; then the runner does not answer `review`. Whatever decides, nothing starts and nothing
    is read at GitHub: the Review 1 is taken back with `why=runner` (among them an `internal` refusal while the records
    decide, and a runner away after the comments decided), and the next rounds in which it answers start what waited."""
    control, link, github, clock, logs = _controller(tmp_path)
    sha, number = (NEW, 9) if head == GATE else (SHA, 7)
    link.records = source == RECORD
    answer(link, github, source, CLEAN, sha)
    if head == GATE:
        github.open = [Pull(9, NEW, "develop")]  # no session and no person's command: not followed
    else:
        _by_hand(control, github)
        link.fits[4], github.due = head == RUNNING, False
        _round(control)
        assert _head(control).reviewed_by == BY_OF[source]
    link.fail["review"] = [DOWN[failure]] * 2
    link.fits[4], github.due = True, True
    reads = list(github.reviews)
    clock[0] += control.config.poll_seconds
    _round(control)
    assert (github.gates, github.reviews) == ([], reads)
    assert started(link) == ([] if head == GATE else ["lint"] if head == QUEUED else ["lint", "unit"])
    assert f"ci.review_unknown number={number} error={type(DOWN[failure]).__name__}" in logs
    assert link.fail["review"] == ([] if head == QUEUED else [DOWN[failure]])  # the gate's read, one tick's read
    if head != GATE:
        assert f"ci.review_revoked number=7 by={BY_OF[source]} why=runner" in logs
        assert _head(control).reviewed_by is None
    if head == QUEUED:
        assert _statuses(github, "agent/unit")[-1] == ("pending", f"queued: {DOWN_WHY[failure]} since {SINCE}")
    link.fail.clear()
    for _ in range(2):  # a held check is the tick's to read, and the gate reads at the next poll
        clock[0] += control.config.poll_seconds
        _round(control)
    assert github.gates == ([(number, "develop")] if source == COMMENT else [])
    if head != GATE:
        assert _head(control).reviewed_by == BY_OF[source]
        assert started(link) == ["lint", "unit"]


@pytest.mark.parametrize("source", [COMMENT, RECORD])
def test_a_held_check_names_the_runner_while_it_does_not_answer_and_its_hold_once_it_does(
    tmp_path: Path, source: str
) -> None:
    """In real rounds: a head without its Review 1 whose `review` the runner does not answer - each held check names
    the runner's reason (`WAIT_RUNNER`) instead of the general hold, one status per change, and `agent/ci` names it
    behind its hold; once the runner answers that the source has no Review 1, the checks show the hold again - `HELD`
    for the comments, `HELD_RECORD` for the records -, and a clean answer starts them."""
    control, link, github, clock, _logs = _controller(tmp_path)
    _by_hand(control, github)
    link.records = source == RECORD
    answer(link, github, source, ABSENT, SHA)
    link.fail["review"] = [LinkDown("x")]
    _round(control)
    assert (started(link), link.fail["review"]) == ([], [])  # the gate leaves a held head to the tick
    shown = [("pending", "queued"), ("pending", RUNNER_WAIT)]
    assert (_statuses(github, "agent/lint"), _statuses(github, "agent/unit")) == (shown, shown)
    assert _statuses(github, "agent/ci")[-1] == ("pending", f"{HELD}: runner not reachable since {SINCE}")
    link.fail["review"] = [LinkDown("x")]
    clock[0] += control.config.poll_seconds
    _round(control)  # the same reason again: no new status
    assert (link.fail["review"], _statuses(github, "agent/unit")) == ([], shown)
    clock[0] += control.config.poll_seconds
    _round(control)  # the runner answers: no Review 1 of the head
    held = HELD_RECORD if source == RECORD else HELD
    assert (started(link), _statuses(github, "agent/unit")) == ([], [*shown, ("pending", held)])
    assert (_statuses(github, "agent/lint")[-1], _statuses(github, "agent/ci")[-1]) == (("pending", held),) * 2
    answer(link, github, source, CLEAN, SHA)
    clock[0] += control.config.poll_seconds
    _round(control)
    assert started(link) == ["lint", "unit"]


def test_an_older_runner_without_review_means_the_comment_rule(tmp_path: Path) -> None:
    """The refusal `unknown_op` of `review` is the one refusal that means the comment rule: GitHub's comment, read once
    per poll interval, releases the checks, and the gate of the counted comment is dispatched without a new read."""
    control, link, github, clock, logs = _controller(tmp_path)
    _by_hand(control, github)
    link.fail["review"] = [LinkRefused("unknown_op")]
    github.reviewed.add(SHA)
    _round(control)
    assert "ci.review_unknown number=7 error=LinkRefused" in logs
    assert (github.reviews, _head(control).reviewed_by, started(link)) == ([(7, SHA)], BY_COMMENT, ["lint", "unit"])
    link.fail["review"] = [LinkRefused("unknown_op")]
    clock[0] += control.config.poll_seconds
    _round(control)
    assert (github.reviews, github.gates) == ([(7, SHA)], [(7, "develop")])


def test_a_head_held_while_its_checks_all_started_is_read_by_the_gate_again(tmp_path: Path) -> None:
    """Review 2 at 8cba8a17, in real rounds: Review 1 counted by the comment, the checks started, the gate not due;
    the switch turns on and the runner's `review` fails, so the head is held; the switch turns off again. No check of
    the head is queued, so no tick reads it: the gate does at the next poll, finds the comment and dispatches."""
    control, link, github, clock, logs = _controller(tmp_path)
    _by_hand(control, github)
    github.due = False
    _round(control)
    assert (started(link), _head(control).reviewed_by) == (["lint", "unit"], BY_COMMENT)
    link.records, github.due = True, True
    link.fail["review"] = [LinkDown("x")]
    clock[0] += control.config.poll_seconds
    _round(control)
    assert f"ci.review_revoked number=7 by={BY_COMMENT} why=runner" in logs
    assert (_head(control).reviewed_by, github.gates) == (None, [])
    link.records = False  # the switch is off again
    clock[0] += control.config.poll_seconds
    _round(control)
    assert (_head(control).reviewed_by, github.gates) == (BY_COMMENT, [(7, "develop")])


@pytest.mark.parametrize(("unread", "why"), [("unreachable", "unreachable"), ("the hub said no", "unknown")])
def test_the_controller_logs_why_the_runner_could_not_read_the_record(tmp_path: Path, unread: str, why: str) -> None:
    control, link, github, _clock, logs = _controller(tmp_path)
    _by_hand(control, github)
    link.records, link.unread = True, unread
    _round(control)
    assert f"ci.review_unread number=7 why={why}" in logs
    assert (link.ops("check"), github.reviews) == ([], [])
    assert _statuses(github, "agent/unit")[-1] == ("pending", HELD_RECORD)
    assert _statuses(github, "agent/ci")[-1] == ("pending", HELD_RECORD)


def test_a_clean_record_starts_the_light_checks_of_a_draft_without_the_label_or_a_comment(tmp_path: Path) -> None:
    """The case replayed: the review records decide for a pull request outside the core list (the hub answers the
    pool device of the controller from the one organization that keeps the pull request, `device_reviews`); the clean
    Review 1 record comes first, the draft gets the label `ci` after it, and no Review 1 comment is ever posted. Until
    the record a held check names the record, not a comment, and the draft without the label starts nothing; the light
    checks start on the record alone - no comment is read at GitHub and no gate is dispatched - and the label after it
    starts nothing twice."""
    control, link, github, clock, _logs = _controller(tmp_path)
    link.records, link.first[SHA] = True, False
    _round(control)  # a pull request that is no draft yet: its light checks wait for the record
    assert (started(link), _statuses(github, "agent/ci")[-1]) == ([], ("pending", HELD_RECORD))
    github.open = [Pull(7, SHA, "develop", draft=True)]
    clock[0] += control.config.poll_seconds
    _round(control)  # back to draft without the label
    assert started(link) == []
    link.first[SHA] = True  # the clean Review 1 record of the head
    clock[0] += control.config.poll_seconds
    _round(control)
    assert started(link) == ["lint", "unit"]
    github.open = [Pull(7, SHA, "develop", draft=True, labels=("ci",))]  # the label after the record
    clock[0] += control.config.poll_seconds
    _round(control)
    assert started(link) == ["lint", "unit"]
    assert (_head(control).reviewed_by, github.reviews, github.gates) == (BY_RECORD, [], [])
    assert _statuses(github, "agent/ci")[-1] != ("pending", HELD_RECORD)
