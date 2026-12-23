"""U-RUN-github (pull request records, switch `records_decide`): the merge pre-check and the facts of a merge
obligation (`review_rule.facts`, `obligations.read`), the approval gate (`approval_gate`) and the CI controller with
the runner's answer of `review` (`ci.area.Area.review`; `ci.controller.Controller._reviewed`, `_confirm` and `_gate`)
take the hub's review facts of a head while the review records decide, and decide by the comments as before while the
hub says so. The obligation and the gate run through their real call chains with GitHub, the hub's client and the A38
guard's assessment as the only fakes: each with both states of the switch, a head without a record, a record of an
earlier head and a hub out of reach. The controller asks the runner afresh before anything a comment would release,
also for a head it follows, and holds while the runner does not answer."""

from __future__ import annotations

import asyncio
import functools
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from agent_cli import a38_guard, a38_review
from agent_runner.ci.area import Area
from agent_runner.ci.controller import BY_COMMENT, BY_RECORD, BY_RELEASE, HELD, Head
from agent_runner.ci.github import Pull
from agent_runner.ci.link import LinkDown, LinkRefused
from agent_runner.contexts import obligations
from agent_runner.github import approval_gate, review_records, review_rule
from agent_runner.github.a38 import Transient
from agent_runner.github.client import GitHubError
from agent_runner.sync.http import HubRefusal, HubTransportError
from tests.platform.runner.ci.test_controller import NEW, SHA, _by_hand, _controller, _head, _statuses, _tick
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


def published(monkeypatch: pytest.MonkeyPatch, answers: Any, *, switch: bool) -> Hub:
    """The device's hub client (`Hub`: the answer per head, or the error it raises) and the switch as the hub's
    device state names it."""
    hub = Hub(answers)
    monkeypatch.setattr(review_records, "runtime", lambda _context: SimpleNamespace(client=hub))
    review_records.publish({"limits": {"records_decide": switch}})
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
    monkeypatch: pytest.MonkeyPatch, answers: Any, *, switch: bool, threads: Any = NO_THREADS
) -> tuple[approval_gate.Facts, Hub, list[tuple[str, int]], FakeClient]:
    """One round of the gate through its real chain (`judge_repo` -> `judge` -> `read_facts` -> `_review_facts` ->
    `threads_sync`, and `_assessed` -> `assess_sync`): GitHub (`FakeClient`), the hub's client (`Hub`), the comments'
    reader of the guard and the guard's own assessment (`a38_guard.assess_pull`, failing on the review comment only,
    its report gate passed) are the fakes. The facts the gate judged, the hub, the comments read and GitHub."""
    hub = published(monkeypatch, answers, switch=switch)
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
    monkeypatch.setattr(a38_guard, "assess_pull", lambda *_args, **_kwargs: assessed)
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
        (NONE, {"first": False, "records": True}),
        (BOTH, {"first": True, "records": True}),
        (UNREAD, {"first": False, "records": True, "unread": "unreachable"}),
        (
            review_records.Reviews(records=True, unread=review_records.REFUSED.format(code="not_found")),
            {"first": False, "records": True, "unread": "refused"},
        ),
        (
            review_records.Reviews(records=True, unread=review_records.BROKEN),
            {"first": False, "records": True, "unread": "broken"},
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


def answered(tmp_path: Path, records: bool | None) -> tuple[Any, Any, Any, list[float]]:
    """A controller that follows no head, whose runner answers `review` with `records` (None: the runner does not
    answer); GitHub shows the defect-free Review 1 comment of every head."""
    control, link, github, clock, _logs = _controller(tmp_path)
    if records is None:
        link.fail["review"] = [LinkDown("x")]
    link.records = records is True
    github.reviewed.update({HEAD, NEW})
    return control, link, github, clock


@pytest.mark.parametrize(
    ("records", "first", "counted", "read"),
    [
        (True, False, None, []),  # the comment at GitHub counts nothing, and is not read
        (True, True, BY_RECORD, []),
        (False, False, BY_COMMENT, [(7, HEAD)]),  # the comments decide: GitHub's comment counts as before
        (None, False, None, []),  # the runner is away: no earlier answer is reused, nothing is read
    ],
)
def test_the_controller_counts_review_1_by_the_record_only_while_the_records_decide(
    tmp_path: Path, records: bool | None, first: bool, counted: str | None, read: list[tuple[int, str]]
) -> None:
    control, link, github, _clock = answered(tmp_path, records)
    link.first[HEAD] = first
    repository = control.config.repositories[0]
    assert asyncio.run(control._reviewed(Head(repository, 7, HEAD, None))) == counted
    assert github.reviews == read
    assert link.ops("review") == [{"repo": repository.repo, "sha": HEAD, "number": 7}]


@pytest.mark.parametrize("records", [True, False, None])
def test_the_controller_starts_the_gate_of_an_unfollowed_head_by_the_comment_only_while_the_comments_decide(
    tmp_path: Path, records: bool | None
) -> None:
    control, _link, github, clock = answered(tmp_path, records)
    repository = control.config.repositories[0]
    pull = Pull(9, NEW, "develop", draft=True, labels=("CI",))
    asyncio.run(control._gate(repository, pull))
    if records is False:
        assert (github.reviews, github.gates) == ([(9, NEW)], [(9, "develop")])
        return
    assert (github.reviews, github.gates) == ([], [])  # no comment is read and nothing is started
    clock[0] += control.config.poll_seconds
    asyncio.run(control._gate(repository, pull))  # the next poll asks the runner again
    started: list[tuple[int, str]] = [] if records else [(9, "develop")]  # the runner answers now: comments decide
    assert (github.reviews, github.gates) == ([(9, NEW)] if started else [], started)


def test_a_head_reviewed_by_a_comment_is_held_again_once_the_records_decide(tmp_path: Path) -> None:
    """A followed head whose Review 1 the comment counted, one check started and one queued for room: once the runner
    answers that the records decide, the queued check is held again and starts only on the hub's clean record."""
    control, link, github, _clock, logs = _controller(tmp_path)
    _by_hand(control, github)
    link.fits[4] = False
    _tick(control)
    head = _head(control)
    # read through `_head`: an assert on `head.reviewed_by` itself would narrow it to `str` for the type checker, which
    # does not see the next tick take the Review 1 back
    assert _head(control).reviewed_by == BY_COMMENT
    assert [body["check"]["name"] for body in link.ops("check")] == ["lint"]
    link.records, link.first[head.sha], link.fits[4] = True, False, True  # the hub keeps no record of the head
    _tick(control, poll=False)
    assert f"ci.review_revoked number={head.number} by={BY_COMMENT}" in logs
    assert (head.reviewed, head.reviewed_by) == (False, None)
    assert [body["check"]["name"] for body in link.ops("check")] == ["lint"]  # nothing released on the comment
    assert _statuses(github, "agent/unit")[-1] == ("pending", HELD)
    reviews = list(github.reviews)
    _tick(control, poll=False)
    assert (len(link.ops("check")), github.reviews) == (1, reviews)  # held: no comment is read
    link.first[head.sha] = True  # the hub counts the clean Review 1 record now
    _tick(control, poll=False)
    assert head.reviewed_by == BY_RECORD
    assert f"ci.review_found number={head.number} source=records" in logs
    assert [body["check"]["name"] for body in link.ops("check")] == ["lint", "unit"]


def test_the_gate_of_a_followed_head_reviewed_by_a_comment_asks_the_runner_afresh(tmp_path: Path) -> None:
    """The gate reuses no earlier answer for a head it follows: with the records deciding it starts nothing and takes
    the comment's Review 1 back; with the runner away it starts nothing in that poll."""
    control, link, github, clock, logs = _controller(tmp_path)
    repository = control.config.repositories[0]
    head = Head(repository, 9, NEW, None, reviewed=True, reviewed_by=BY_COMMENT)
    control.heads[(repository.key, 9)] = head
    pull = Pull(9, NEW, "develop", draft=True, labels=("CI",))
    link.records = True
    asyncio.run(control._gate(repository, pull))
    assert (github.reviews, github.gates, head.reviewed, head.reviewed_by) == ([], [], False, None)
    assert f"ci.review_revoked number=9 by={BY_COMMENT}" in logs
    head.reviewed, head.reviewed_by, link.records = True, BY_COMMENT, False
    link.fail["review"] = [LinkDown("x")]
    clock[0] += control.config.poll_seconds
    asyncio.run(control._gate(repository, pull))
    assert (github.reviews, github.gates) == ([], [])  # the runner is away: nothing is read or started
    clock[0] += control.config.poll_seconds
    asyncio.run(control._gate(repository, pull))  # the runner answers that the comments decide
    assert (github.reviews, github.gates) == ([], [(9, "develop")])


def test_a_head_reviewed_by_a_record_is_held_again_once_the_comments_decide(tmp_path: Path) -> None:
    """The switch turned off (docs/platform/pull-request-records.md, "The one activation"): a followed head whose
    Review 1 the hub's record counted, one check started and one queued for room, starts its queued check only once a
    Review 1 comment counts; the record counts for nothing."""
    control, link, github, _clock, logs = _controller(tmp_path)
    _by_hand(control, github)
    link.records, link.fits[4] = True, False
    _tick(control)
    head = _head(control)
    assert _head(control).reviewed_by == BY_RECORD  # read through `_head`, as above
    assert [body["check"]["name"] for body in link.ops("check")] == ["lint"]
    link.records, link.first[head.sha], link.fits[4] = False, False, True  # the switch is off; no comment yet
    _tick(control, poll=False)
    assert f"ci.review_revoked number={head.number} by={BY_RECORD}" in logs
    assert (head.reviewed, head.reviewed_by) == (False, None)
    assert [body["check"]["name"] for body in link.ops("check")] == ["lint"]  # nothing started on the record
    assert _statuses(github, "agent/unit")[-1] == ("pending", HELD)
    link.first[head.sha] = True  # this device's record of the head's Review 1 comment
    _tick(control, poll=False)
    assert head.reviewed_by == BY_COMMENT
    assert [body["check"]["name"] for body in link.ops("check")] == ["lint", "unit"]


def test_the_gate_of_a_followed_head_reviewed_by_a_record_waits_for_its_comment_once_the_comments_decide(
    tmp_path: Path,
) -> None:
    control, link, github, clock, logs = _controller(tmp_path)
    repository = control.config.repositories[0]
    head = Head(repository, 9, NEW, None, reviewed=True, reviewed_by=BY_RECORD)
    control.heads[(repository.key, 9)] = head
    pull = Pull(9, NEW, "develop", draft=True, labels=("CI",))
    link.records = True
    asyncio.run(control._gate(repository, pull))
    # the records decide: the hub dispatches the light checks, and the record's Review 1 stays
    assert (github.reviews, github.gates, head.reviewed, head.reviewed_by) == ([], [], True, BY_RECORD)
    link.records = False  # the switch is off: the record counts for nothing, the gate is not started on it
    clock[0] += control.config.poll_seconds
    asyncio.run(control._gate(repository, pull))
    assert (github.reviews, github.gates, head.reviewed, head.reviewed_by) == ([], [], False, None)
    assert f"ci.review_revoked number=9 by={BY_RECORD}" in logs
    head.reviewed, head.reviewed_by = True, BY_COMMENT  # `_reviewed` found the head's Review 1 comment
    clock[0] += control.config.poll_seconds
    asyncio.run(control._gate(repository, pull))
    assert (github.reviews, github.gates) == ([], [(9, "develop")])


def test_while_the_switch_stays_off_the_controller_reads_dispatches_and_starts_as_before(tmp_path: Path) -> None:
    """The runner answers that the comments decide (`records` false, as a runner before the records answers): GitHub's
    Review 1 comment is read once per poll interval while it is missing and never again once it counted, it releases
    the held checks, a check queued for room starts on the next tick, and the gate of the reviewed head is dispatched
    without a read of the comment - the reads, dispatches and starts of the controller before the records. Only the
    runner's `review` is asked more often; nothing is taken back."""
    control, link, github, clock, logs = _controller(tmp_path)
    _by_hand(control, github)
    link.first[SHA], link.fits[4] = False, False
    _tick(control)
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
    assert _head(control).reviewed_by == BY_COMMENT
    assert not any(line.startswith(("ci.review_revoked", "ci.review_unread")) for line in logs)


@pytest.mark.parametrize(("records", "kept"), [(True, [BY_RELEASE, BY_RECORD]), (False, [BY_RELEASE, BY_COMMENT])])
def test_an_answer_takes_back_only_the_review_1_the_other_side_counted(
    tmp_path: Path, records: bool, kept: list[str]
) -> None:
    control, link, _github, _clock, _logs = _controller(tmp_path)
    repository = control.config.repositories[0]
    for number, by in enumerate((BY_RELEASE, BY_RECORD, BY_COMMENT), start=20):
        control.heads[(repository.key, number)] = Head(repository, number, NEW, None, reviewed=True, reviewed_by=by)
    link.records = records
    asyncio.run(control._review_state(repository, 20, NEW))
    assert [head.reviewed_by for head in control.heads.values() if head.reviewed] == kept


def test_a_runner_away_holds_the_queued_checks_of_a_head_reviewed_by_a_comment(tmp_path: Path) -> None:
    control, link, github, _clock, logs = _controller(tmp_path)
    _by_hand(control, github)
    link.fits[4] = False
    _tick(control)
    link.fits[4] = True
    link.fail["review"] = [LinkDown("x")]
    _tick(control, poll=False)
    assert "ci.review_unknown number=7 error=LinkDown" in logs
    assert [body["check"]["name"] for body in link.ops("check")] == ["lint"]  # no cached answer starts the check
    assert _head(control).reviewed_by == BY_COMMENT  # and none takes the Review 1 back
    _tick(control, poll=False)
    assert [body["check"]["name"] for body in link.ops("check")] == ["lint", "unit"]


@pytest.mark.parametrize(("unread", "why"), [("unreachable", "unreachable"), ("the hub said no", "unknown")])
def test_the_controller_logs_why_the_runner_could_not_read_the_record(tmp_path: Path, unread: str, why: str) -> None:
    control, link, github, _clock, logs = _controller(tmp_path)
    _by_hand(control, github)
    link.records, link.unread = True, unread
    _tick(control)
    assert f"ci.review_unread number=7 why={why}" in logs
    assert (link.ops("check"), github.reviews) == ([], [])
    assert _statuses(github, "agent/unit")[-1] == ("pending", HELD)
