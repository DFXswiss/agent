"""U-RUN-github (pull request records, switch `records_decide`): the merge pre-check and the facts of a merge
obligation (`review_rule.facts`, `obligations.read`), the approval gate (`approval_gate`) and the CI controller with
the runner's answer of `review` (`ci.area.Area.review`, `ci.controller.Controller._runner_review`) take the hub's review
facts of a head while the review records decide, and decide by the comments as before while the hub says so. Each with
a head without a record, a record that counts and a read of the hub that failed."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

import pytest

from agent_runner.ci.area import Area
from agent_runner.ci.controller import Controller
from agent_runner.ci.link import LinkDown
from agent_runner.contexts import obligations
from agent_runner.github import approval_gate, review_records, review_rule

REPO = "octo-org/hello"
HEAD = "a" * 40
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


def test_the_merge_pre_check_reads_the_comments_while_they_decide(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(review_rule, "read_sync", lambda *_args, **_kwargs: review_rule.Reviews("ok", "clean"))
    found = merge_facts(answering(review_records.COMMENTS))
    assert (found.review1, found.review2) == ("ok", "clean")


@pytest.mark.parametrize(("found", "recorded"), [(NONE, True), (UNREAD, True), (review_records.COMMENTS, False)])
def test_the_obligation_asks_for_review_verdict_while_the_records_decide(
    monkeypatch: pytest.MonkeyPatch, found: Any, recorded: bool
) -> None:
    env: Any = SimpleNamespace(sessions=SimpleNamespace(context=object()))
    obligations.remember(env, "op", {"read_reviews": True})

    async def read(_context: Any, repo: str, head: str, number: int | None = None) -> review_records.Reviews:
        assert (repo, head, number) == (REPO, HEAD, 7)
        return found

    async def facts_of(_client: Any, repo: str, number: int, **named: Any) -> Any:
        facts = review_rule.from_records(await named["reviews"](repo, HEAD, number))
        words = {"review1": "ok", "review2": "clean"} if facts is None else review_rule.report(facts)
        return words, HEAD, "develop"

    monkeypatch.setattr(review_records, "read", read)
    monkeypatch.setattr(obligations, "facts_of", facts_of)
    asyncio.run(obligations.read(env, "op", object(), REPO, 7))  # type: ignore[arg-type]
    assert ("op" in obligations.kept(env).recorded) is recorded
    owed = obligations.kept(env).owed["op"]
    text = obligations.text(REPO, 7, owed, obligations.kept(env).facts["op"], records=recorded)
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


class Comments:
    """The GitHub client of the gate: the comments of the pull request, for the owner's waiver."""

    def __init__(self, comments: list[dict[str, Any]]) -> None:
        self.comments = comments
        self.paths: list[str] = []

    async def items(self, path: str, max_pages: int) -> list[dict[str, Any]]:
        self.paths.append(path)
        return self.comments


def test_the_gate_keeps_the_threads_and_the_waiver_while_the_records_decide(monkeypatch: pytest.MonkeyPatch) -> None:
    def no_comments(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("the review comments were read")

    monkeypatch.setattr(approval_gate, "reviews_sync", no_comments)
    monkeypatch.setattr(approval_gate, "threads_sync", lambda _api, _repo, _number: ("unresolved review threads",))
    waiver = {"user": {"id": 5}, "body": f"waive {HEAD[:8]}"}
    client = Comments([waiver])
    rule: Any = SimpleNamespace(waiver_accounts=frozenset({5}), waiver_prefix="waive")
    pull = (REPO, 7, HEAD)

    async def facts(found: Any) -> Any:
        return await approval_gate._review_facts(
            client,  # type: ignore[arg-type]
            rule,
            pull,
            inline=False,
            named={},
            reviews=answering(found),
        )

    reasons, waived, records = asyncio.run(facts(NONE))
    assert reasons == (approval_gate.RECORD1_MISSING, approval_gate.SECOND_REVIEW_MISSING, "unresolved review threads")
    assert (waived, records, client.paths) == (True, True, [f"/repos/{REPO}/issues/7/comments"])
    monkeypatch.setattr(approval_gate, "reviews_sync", lambda *_args, **_kwargs: (("a reason",), False, HEAD))
    assert asyncio.run(facts(review_records.COMMENTS)) == (("a reason",), False, False)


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


# -- the CI controller ------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(("found", "answer"), [(NONE, False), (BOTH, True), (UNREAD, False)])
def test_the_runner_answers_the_controller_from_the_records(found: Any, answer: bool) -> None:
    async def facts(repo: str, sha: str) -> review_records.Reviews:
        assert (repo, sha) == (REPO, HEAD)
        return found

    area: Any = SimpleNamespace(workvms=SimpleNamespace(deps=SimpleNamespace(review_facts=facts)))
    assert asyncio.run(Area.review(area, {"repo": REPO, "sha": HEAD})) == {"first": answer, "records": True}


class Runner:
    """The controller's side of the runner's `review`: one answer, or the link down."""

    def __init__(self, answer: dict[str, Any] | None) -> None:
        self.answer = answer
        self.records_repos: set[str] = set()
        self.lines: list[str] = []

    async def _call(self, op: str, **_body: Any) -> dict[str, Any]:
        assert op == "review"
        if self.answer is None:
            raise LinkDown
        return self.answer

    def log(self, line: str) -> None:
        self.lines.append(line)


HEAD_OF = SimpleNamespace(repository=SimpleNamespace(key=REPO, repo=REPO), number=7, sha=HEAD)


def reviewed(runner: Runner) -> bool | None:
    return asyncio.run(Controller._runner_review(runner, HEAD_OF))  # type: ignore[arg-type]


def test_the_controller_takes_the_record_and_holds_when_the_runner_is_away() -> None:
    runner = Runner({"first": False, "records": True})
    assert (reviewed(runner), runner.records_repos) == (False, {REPO})  # no comment is read
    runner.answer = {"first": True, "records": True}
    assert reviewed(runner) is True
    assert runner.lines[-1] == "ci.review_found number=7 source=records"
    runner.answer = None
    assert reviewed(runner) is False  # fail closed for a repository whose records decided
    runner.answer = {"first": False}
    assert (reviewed(runner), runner.records_repos) == (None, set())  # the comments decide: GitHub is read
    runner.answer = None
    assert reviewed(runner) is None  # as before: GitHub is read
    runner.answer = {"first": True}
    assert reviewed(runner) is True
    assert runner.lines[-1] == "ci.review_found number=7 source=runner"
