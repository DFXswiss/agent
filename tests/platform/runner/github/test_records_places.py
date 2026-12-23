"""U-RUN-github (pull request records, switch `records_decide`): the merge pre-check and the facts of a merge
obligation (`review_rule.facts`, `obligations.read`), the approval gate (`approval_gate`) and the CI controller with
the runner's answer of `review` (`ci.area.Area.review`; `ci.controller.Controller._reviewed` and `_gate`) take the hub's
review facts of a head while the review records decide, and decide by the comments as before while the hub says so.
Each with a head without a record, a record that counts and a read of the hub that failed; the controller also with an
empty `records_of` (after its start) and the runner away."""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from agent_runner.ci.area import Area
from agent_runner.ci.controller import Head
from agent_runner.ci.github import Pull
from agent_runner.ci.link import LinkDown
from agent_runner.contexts import obligations
from agent_runner.github import approval_gate, review_records, review_rule
from tests.platform.runner.ci.test_controller import NEW, _controller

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


def answered(tmp_path: Path, records: bool | None) -> tuple[Any, Any, Any, list[float]]:
    """A controller that follows no head and knows no repository's state (`records_of` empty, as after its start),
    whose runner answers `review` with `records` (None: the runner does not answer); GitHub shows the defect-free
    Review 1 comment of every head."""
    control, link, github, clock, _logs = _controller(tmp_path)
    if records is None:
        link.fail["review"] = [LinkDown("x")]
    link.records = records is True
    github.reviewed.update({HEAD, NEW})
    assert control.records_of == {}
    return control, link, github, clock


@pytest.mark.parametrize(
    ("records", "first", "released", "read"),
    [
        (True, False, False, []),  # the comment at GitHub releases nothing, and is not read
        (True, True, True, []),
        (False, False, True, [(7, HEAD)]),  # the comments decide: GitHub's comment releases the checks as before
        (None, False, False, []),  # the runner is away and the repository's state is not known: nothing is released
    ],
)
def test_the_controller_releases_held_checks_by_the_record_only(
    tmp_path: Path, records: bool | None, first: bool, released: bool, read: list[tuple[int, str]]
) -> None:
    control, link, github, _clock = answered(tmp_path, records)
    link.first[HEAD] = first
    head = Head(control.config.repositories[0], 7, HEAD, None)
    assert asyncio.run(control._reviewed(head)) is released
    assert github.reviews == read
    known: dict[str, bool | None] = {} if records is None else {control.config.repositories[0].key: records}
    assert control.records_of == known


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
