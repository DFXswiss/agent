"""ADR-1153: the A38 review rule of every merge (`agent_runner.github.review_rule`) on its own - the words of the facts,
the refusal codes in their order, where the rule applies, and every read that fails closed. The rule through
`github.merge` against the GitHub double, with the guard's real readers, is `test_merge_reviews.py`."""

from __future__ import annotations

import asyncio
import base64
import json
from pathlib import Path
from typing import Any

import pytest

from agent_cli import a38_guard, a38_review, readme_only
from agent_cli.a38_errors import GuardError
from agent_runner.github import approval_policy, review_rule
from agent_runner.github.a38 import Transient
from agent_runner.github.client import GitHubError
from agent_runner.github.quota import ResponseCache

from .run10_kit import NoGit

REPO = "octo-org/hello"
HEAD = "a" * 40
OLD = "b" * 40
FABLE = "claude-fable-5-2"
SHIPPED = json.loads(approval_policy.PATH.read_text("utf-8"))


def second(
    defects: Any = 0, model: str = FABLE, schema: str = "a38-review/v2", head: str | None = HEAD
) -> dict[str, Any]:
    """A second-run comment whose machine block carries `defects`, the pass lanes of `model` and `head` (none: None)."""
    lanes = [{"id": lane, "result": "pass", "model_number": model} for lane in ("conformity-b", "logic-b")]
    found: dict[str, Any] = {"schema": schema, "defects": defects, "lanes": lanes}
    if head is not None:
        found["head"] = head
    block = json.dumps(found)
    return {"body": f"<!-- A38-REVIEW:v1 -->\n```json\n{block}\n```\n<!-- /A38-REVIEW:v1 -->"}


STALE = f"review head {OLD[:12]} is not the current head {HEAD[:12]}"
WRONG = a38_review.wrong_head_reason(OLD, HEAD)


@pytest.mark.parametrize(
    ("first", "reasons", "expected"),
    [
        ({"body": "first"}, [], "ok"),
        (None, ["review completion comment missing"], "missing"),
        (None, [STALE], "stale"),
        (None, [WRONG], "stale"),
        (None, [], "missing"),
        (None, [STALE, "review ancestry unavailable"], "unread"),  # what was not read is no missing review
    ],
)
def test_review_1_is_the_guards_choice_of_the_first_run(first: Any, reasons: list[str], expected: str) -> None:
    assert review_rule.review1_of(first, reasons) == expected


@pytest.mark.parametrize("second", ["clear", review_rule.ANCESTRY_UNAVAILABLE])
def test_an_unreadable_ancestry_refuses_as_unreadable_and_reports_unread(second: str) -> None:
    """The guard could not read which heads a review covers: the merge is refused `review_unreadable`, never
    `review1_missing` or `review2_missing`, and the device reports `unread`, on which the hub opens no obligation."""
    unavailable = [review_rule.ANCESTRY_UNAVAILABLE]
    reviews = review_rule.Reviews(review_rule.review1_of(None, unavailable), "clean")
    if second == review_rule.ANCESTRY_UNAVAILABLE:
        reviews = review_rule.Reviews("ok", review_rule.review2_of(second, None, FABLE, head=HEAD))
    assert review_rule.code(reviews) == "review_unreadable"
    assert review_rule.refusal_text("review_unreadable").startswith("review_rule=review_unreadable: ")
    assert "unread" in review_rule.report(reviews).values()


@pytest.mark.parametrize(
    ("status", "comment", "model", "expected"),
    [
        ("clear", second(), FABLE, "clean"),
        ("clear", second(), None, "clean"),
        ("clear", second(2), FABLE, "defects"),  # defects that do not block the merge still count
        ("blocking", None, FABLE, "defects"),
        ("clear", second(model="claude-opus-5-5"), FABLE, "model"),
        ("clear", second(schema="a38-review/v1"), FABLE, "model"),  # the guard records no model in a v1 lane
        ("clear", second(schema="a38-review/v1"), None, "clean"),  # no model named by the base: v1 is enough
        ("clear", {"body": "no block"}, FABLE, "missing"),
        ("clear", None, FABLE, "missing"),
        ("absent", None, FABLE, "missing"),
        (STALE, None, FABLE, "stale"),
        ("review ancestry unavailable", None, FABLE, "unread"),
        # the one rule of github.merge and auto-merge: exactly the head, the integer defects 0
        ("clear", second(head=OLD), FABLE, "stale"),  # an older head the guard lets cover the head
        ("clear", second(head=HEAD.upper()), FABLE, "clean"),
        ("clear", second(head=None), FABLE, "missing"),
        ("clear", second(False), FABLE, "missing"),  # `false == 0` in Python: no result
        ("clear", second(0.0), FABLE, "missing"),
        ("clear", second(2, head=OLD), FABLE, "defects"),  # defects stay defects, whichever head
    ],
)
def test_review_2_is_the_guards_newest_second_run_judged_strictly(
    status: str, comment: Any, model: str | None, expected: str
) -> None:
    assert review_rule.review2_of(status, comment, model, head=HEAD) == expected


@pytest.mark.parametrize(
    ("payload", "expected"),
    [
        ({"lanes": [{"result": "pass", "model_number": FABLE}, {"result": "n_a"}]}, True),
        ({"lanes": [{"result": "pass", "model_number": FABLE}, {"result": "pass", "model_number": "x"}]}, False),
        ({"lanes": [{"result": "n_a"}]}, False),  # no pass lane names any model
        ({"lanes": ["not a lane"]}, False),
        ({"lanes": "none"}, False),
        ({}, False),
    ],
)
def test_the_model_must_be_named_on_every_pass_lane(payload: dict[str, Any], expected: bool) -> None:
    assert review_rule.model_named({"schema": "a38-review/v2", **payload}, FABLE) is expected
    # a v1 block names no model the guard recorded, whatever its lanes carry
    assert review_rule.model_named({"schema": "a38-review/v1", **payload}, FABLE) is False


@pytest.mark.parametrize(
    ("review1", "review2", "expected"),
    [
        ("ok", "clean", None),
        ("ok", "waived", "review2_missing"),  # an older runner's word for a one-review opener lets nothing merge
        ("unread", "clean", "review_unreadable"),
        ("ok", "unread", "review_unreadable"),
        ("missing", "missing", "review1_missing"),
        ("stale", "clean", "review_head_mismatch"),
        ("ok", "missing", "review2_missing"),
        ("ok", "stale", "review_head_mismatch"),
        ("ok", "defects", "review2_defects"),
        ("ok", "model", "review2_model"),
    ],
)
def test_the_first_code_that_holds_is_the_refusal(review1: str, review2: str, expected: str | None) -> None:
    assert review_rule.code(review_rule.Reviews(review1, review2)) == expected


def test_every_code_has_its_sentence_and_the_model_is_named() -> None:
    for found in review_rule.CODES:
        assert review_rule.refusal_text(found).startswith(f"review_rule={found}: ")
    assert FABLE in review_rule.refusal_text("review2_model", FABLE)
    assert review_rule.report(review_rule.Reviews("ok", "defects", {"body": "x"})) == {
        "review1": "ok",
        "review2": "defects",
    }


# --- the guard's readers ---------------------------------------------------------------------------------------------

SNAP = a38_guard.PullSnapshot(
    repo=REPO,
    number=1,
    state="closed",
    head_sha=HEAD,
    base_sha=OLD,
    base_ref="main",
    private=False,
    author_id=3,
    author_login="solo",
)
FIRST = {"body": "first", "user": {"id": 3}}


def readers(monkeypatch: pytest.MonkeyPatch, **answers: Any) -> list[tuple[str, Any]]:
    """The guard's readers answering a head with a first and a clean second run; `answers` replaces one."""
    seen: list[tuple[str, Any]] = []

    def answer(name: str, default: Any) -> Any:
        def reader(*args: Any, **kwargs: Any) -> Any:
            seen.append((name, kwargs))
            found = answers.get(name, default)
            if isinstance(found, BaseException):
                raise found
            return found

        return reader

    monkeypatch.setattr(a38_guard, "fetch_pull", answer("fetch_pull", SNAP))
    monkeypatch.setattr(a38_guard, "collect_comments", answer("collect_comments", [FIRST]))
    monkeypatch.setattr(readme_only, "pull_markdown_and_guard_docs", answer("markdown", (False, False)))
    monkeypatch.setattr(a38_review, "review_rules_bound", answer("rules_bound", True))
    monkeypatch.setattr(a38_review, "_head_committed_at", answer("committed_at", "2026-12-11T09:00:00Z"))
    monkeypatch.setattr(a38_review, "_covering_review_heads", answer("covering", ({}, set(), set())))
    monkeypatch.setattr(a38_review, "select_review_comment", answer("select", (FIRST, [])))
    monkeypatch.setattr(a38_review, "_second_run_selection", answer("second", ("clear", second())))
    return seen


def test_the_readers_give_both_reviews_and_skip_no_comment_as_a_guards(monkeypatch: pytest.MonkeyPatch) -> None:
    seen = readers(monkeypatch)
    found = review_rule.read_sync(object(), REPO, 1, HEAD, model=FABLE)
    assert (found.review1, found.review2, found.first) == ("ok", "clean", FIRST)
    covering = next(kwargs for name, kwargs in seen if name == "covering")
    assert covering == {"base_sha": OLD, "author_id": 3, "guard_user_id": review_rule.NO_GUARD, "visual": set()}
    chosen = next(kwargs for name, kwargs in seen if name == "second")
    assert chosen["covered_at"] == {HEAD: "2026-12-11T09:00:00Z"}
    assert (chosen["guard_user_id"], chosen["head"]) == (0, HEAD)


def test_no_opener_is_waived_review_2(monkeypatch: pytest.MonkeyPatch) -> None:
    """ADR-1153: `one_review_authors` waives no Review 2 for a merge - the rule does not read the trusted file, so an
    opener listed there (`solo`) without a second run has Review 2 `missing`, refused `review2_missing`."""
    readers(monkeypatch, second=("absent", None))
    found = review_rule.read_sync(object(), REPO, 1, HEAD, model=FABLE)
    assert (found.review1, found.review2) == ("ok", "missing")
    assert review_rule.code(found) == "review2_missing"
    assert "does not waive Review 2" in review_rule.refusal_text("review2_missing")


@pytest.mark.parametrize(
    "answers",
    [
        {"fetch_pull": GuardError("gone")},
        {"collect_comments": RuntimeError("unexpected")},
        {"rules_bound": None},
        {"committed_at": None},
        {"fetch_pull": a38_guard.PullSnapshot(REPO, 1, "open", OLD, OLD, "main", False, 3, "solo")},
        {"select": ValueError("odd")},
    ],
)
def test_facts_that_do_not_read_are_unread(monkeypatch: pytest.MonkeyPatch, answers: dict[str, Any]) -> None:
    readers(monkeypatch, **answers)
    assert review_rule.read_sync(object(), REPO, 1, HEAD) == review_rule.UNREAD_FACTS


def test_a_transient_failure_is_raised(monkeypatch: pytest.MonkeyPatch) -> None:
    readers(monkeypatch, collect_comments=Transient(GitHubError("rate_limited", retryable=True)))
    with pytest.raises(Transient):
        review_rule.read_sync(object(), REPO, 1, HEAD)


# --- where it applies ------------------------------------------------------------------------------------------------


class Answer:
    def __init__(self, data: Any) -> None:
        self.data = data
        self.status = 200
        self.headers: dict[str, str] = {}


class FakeGitHub(NoGit):
    """GitHub as the rule reads it: the repository and its trusted files by path; anything else is GitHub's 404."""

    api_url = "https://api.github.com"

    def __init__(self, files: dict[str, Any] | None = None, repo: Any = None) -> None:
        self.files = files or {}
        self.repo = repo if repo is not None else {"default_branch": "main"}
        self.calls: list[str] = []
        self.cache_key, self.cache = "rule", ResponseCache()  # what the device keeps of missing files (`absent`)

    async def request(self, method: str, path: str, **_: Any) -> Answer:
        self.calls.append(path)
        if isinstance(self.repo, BaseException) and path == f"/repos/{REPO}":
            raise self.repo
        if path == f"/repos/{REPO}":
            return Answer(self.repo)
        name = path.removeprefix(f"/repos/{REPO}/contents/")
        if name in self.files:
            found = self.files[name]
            if isinstance(found, BaseException):
                raise found
            return Answer(found)
        raise GitHubError("not_found", status=404)

    async def items(self, path: str, **_: Any) -> list[Any]:
        """A paged list: the issue timeline the Ready rule reads first (ADR-1905) is empty, a pull request without a
        person's draft hold; anything else is GitHub's 404."""
        self.calls.append(path)
        if path.endswith("/timeline"):
            return []
        raise GitHubError("not_found", status=404)


def github(files: dict[str, Any] | None = None, repo: Any = None) -> Any:
    """`FakeGitHub` as the client the rule takes."""
    return FakeGitHub(files, repo)


def serve(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, bases: dict[str, Any]) -> None:
    data = {**SHIPPED, "repositories": ["octo-org/*"], "bases": bases}
    path = tmp_path / "policy.json"
    path.write_text(json.dumps(data), "utf-8")
    monkeypatch.setattr(approval_policy, "PATH", path)


class Refused(Exception):
    """The `failure` of a merge's check (`CheckFailed`, `OperationFailed`): its code and message."""

    def __init__(self, code: str, *, message: str) -> None:
        super().__init__(message)
        self.code = code


A38 = {"heads": "feature", "reviews": "a38", "merge": "agent", "review2_model": FABLE}
NONE = {"heads": ["develop"], "reviews": "none", "merge": "human"}


def test_the_rule_applies_to_a_base_with_a38_reviews_of_a_repository_the_policy_serves(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    serve(tmp_path, monkeypatch, {"main": A38, "staging": NONE})

    async def body() -> None:
        assert await review_rule.requirement(github(), REPO, "main") == review_rule.Requirement(FABLE)
        assert await review_rule.requirement(github(), REPO, "staging") is None  # a release pull request
        assert await review_rule.requirement(github(), REPO, "topic") is None  # no base of the policy
        unserved = github()
        assert await review_rule.requirement(unserved, "other-org/x", "main") is None
        assert unserved.calls == []  # nothing is read for a repository the policy does not serve

    asyncio.run(body())
    assert review_rule.central_model(REPO, "main") == FABLE
    assert review_rule.central_model(REPO, "staging") is None
    assert review_rule.central_model("other-org/x", "main") is None


def na_second() -> dict[str, Any]:
    """An `n_a` second run of a Markdown-only pull request as the guard counts it: its lanes `id`, `result` and
    `evidence` only, no model number (docs/a38.md, `agent_cli.a38_review._NA_KEYS`)."""
    evidence = f"markdown-only rebase, previously approved at {OLD}"
    lanes = [{"id": lane, "result": "n_a", "evidence": evidence} for lane in ("conformity-b", "logic-b")]
    block = json.dumps({"schema": "a38-review/v2", "defects": 0, "head": HEAD, "lanes": lanes})
    return {"body": f"<!-- A38-REVIEW:v1 -->\n```json\n{block}\n```\n<!-- /A38-REVIEW:v1 -->"}


def test_an_n_a_review_2_names_no_model_and_is_refused_with_a_sentence_that_says_so() -> None:
    """A valid `n_a` Review 2 has no pass lane and its lanes carry no model number: where the base names a model it does
    not count (fail closed), and the refusal asks for pass lanes of that model; a base without a model takes it."""
    assert review_rule.review2_of("clear", na_second(), FABLE, head=HEAD) == "model"
    assert review_rule.review2_of("clear", na_second(), None, head=HEAD) == "clean"
    text = review_rule.refusal_text("review2_model", FABLE)
    assert "n_a review" in text
    assert "with pass lanes" in text


class PullGitHub(FakeGitHub):
    """`FakeGitHub` that also answers the merged pull request into `main` (the facts of an obligation)."""

    async def request(self, method: str, path: str, **kwargs: Any) -> Answer:
        if path == f"/repos/{REPO}/pulls/1":
            return Answer({"head": {"sha": HEAD}, "base": {"ref": "main"}})
        return await super().request(method, path, **kwargs)


def test_an_override_that_leaves_out_a_base_keeps_its_central_reviews_and_model(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 2 of #1153: an override naming fewer bases (`staging` only) narrows the bases it names; it does not switch
    off the reviews of the base it leaves out. The merge into `main` is still refused, and the obligation's device
    facts are read with the central base's model, never `none`."""
    from agent_runner.contexts import obligations  # noqa: PLC0415

    serve(tmp_path, monkeypatch, {"main": A38, "staging": NONE})
    data = {"schema": approval_policy.SCHEMA, "bases": {"staging": NONE}}
    files = {approval_policy.OVERRIDE_PATH: {"content": base64.b64encode(json.dumps(data).encode()).decode()}}
    asked: list[Any] = []

    def read_sync(*args: Any, **kwargs: Any) -> review_rule.Reviews:
        asked.append(kwargs)
        return review_rule.Reviews("ok", "missing")

    monkeypatch.setattr(review_rule, "read_sync", read_sync)

    async def body() -> None:
        assert await review_rule.requirement(github(files), REPO, "main") == review_rule.Requirement(FABLE)
        assert await review_rule.requirement(github(files), REPO, "staging") is None
        with pytest.raises(Refused, match="review_rule=review2_missing"):
            await review_rule.refusal(github(files), REPO, 1, head=HEAD, base_ref="main", failure=Refused)
        facts = await obligations.facts_of(PullGitHub(files), REPO, 1)  # type: ignore[arg-type]
        assert facts == ({"review1": "ok", "review2": "missing"}, HEAD, "main")
        # ADR-1882 amendment of 2026-12-23: the model the hub's answer names for a task that fell back reaches the read
        await obligations.facts_of(PullGitHub(files), REPO, 1, fallback="base-model-1")  # type: ignore[arg-type]

    asyncio.run(body())
    assert asked == [
        {"model": FABLE, "fallback": None},
        {"model": FABLE, "fallback": None},
        {"model": FABLE, "fallback": "base-model-1"},
    ]


def test_a_review_2_of_the_fallback_model_counts_only_where_the_hub_named_it(monkeypatch: pytest.MonkeyPatch) -> None:
    """ADR-1882 amendment of 2026-12-23: the facts of a merged link count a Review 2 of the model the hub named for a
    task that fell back (`read_sync` with `fallback`); without it, or for another model, it is `model`."""
    readers(monkeypatch)  # a clean second run whose lanes name FABLE
    preferred = "gpt-6.3-astra"
    assert review_rule.read_sync(object(), REPO, 1, HEAD, model=preferred).review2 == "model"
    assert review_rule.read_sync(object(), REPO, 1, HEAD, model=preferred, fallback=FABLE).review2 == "clean"
    assert review_rule.read_sync(object(), REPO, 1, HEAD, model=preferred, fallback="other-1").review2 == "model"
    payload = a38_review.parse_review_block(second()["body"])  # the block, as `_counted` reads it
    assert review_rule.models_named(payload, preferred, FABLE)
    assert not review_rule.models_named(payload, preferred)


def test_a_policy_that_does_not_load_names_no_model_and_refuses_the_merge(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    broken = tmp_path / "broken.json"
    broken.write_text("[]", "utf-8")
    monkeypatch.setattr(approval_policy, "PATH", broken)
    assert review_rule.central_model(REPO, "main") is None

    async def body() -> None:
        with pytest.raises(Refused, match="review_rule=review_unreadable"):
            await review_rule.refusal(github(), REPO, 1, head=HEAD, base_ref="main", failure=Refused)

    asyncio.run(body())


def test_the_refusal_reads_the_facts_of_the_head_and_no_waiver(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The trusted file names the opener in `one_review_authors`; the rule reads the head's facts with the model of the
    base and nothing of that file (ADR-1153)."""
    serve(tmp_path, monkeypatch, {"main": A38})
    trusted = {
        "schema": "pr-guard/v1",
        "a38": {"enforce": ["main"], "exclude": [], "default": "enforce"},
        "one_review_authors": ["solo"],
    }
    content = {"content": base64.b64encode(json.dumps(trusted).encode()).decode()}
    client = github({".github/pr-guard.json": content})
    asked: list[tuple[Any, ...]] = []

    def read(api: Any, repo: str, number: int, head: str, **kwargs: Any) -> review_rule.Reviews:
        asked.append((repo, number, head, kwargs))
        return review_rule.Reviews("ok", "defects")

    monkeypatch.setattr(review_rule, "read_sync", read)

    async def body() -> None:
        with pytest.raises(Refused, match="review_rule=review2_defects: ") as found:
            await review_rule.refusal(client, REPO, 1, head=HEAD, base_ref="main", failure=Refused)
        assert found.value.code == "rights_denied"
        monkeypatch.setattr(review_rule, "read_sync", lambda *args, **kwargs: review_rule.Reviews("ok", "clean"))
        await review_rule.refusal(client, REPO, 1, head=HEAD, base_ref="main", failure=Refused)
        await review_rule.refusal(client, REPO, 1, head=HEAD, base_ref="topic", failure=Refused)  # no rule

    asyncio.run(body())
    assert asked == [(REPO, 1, HEAD, {"model": FABLE, "fallback": None})]  # no fallback the hub named (ADR-1882)


def test_a_trusted_file_out_of_form_changes_nothing_and_a_transient_failure_is_githubs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    serve(tmp_path, monkeypatch, {"main": A38})
    need = review_rule.Requirement(FABLE)

    def transient(*args: Any, **kwargs: Any) -> review_rule.Reviews:
        raise Transient(GitHubError("rate_limited", retryable=True))

    async def body() -> None:
        monkeypatch.setattr(review_rule, "read_sync", lambda *args, **kwargs: review_rule.Reviews("ok", "missing"))
        broken = github({".github/pr-guard.json": {"type": "dir"}})
        assert await review_rule.facts(broken, REPO, 1, HEAD, need) == review_rule.Reviews("ok", "missing")
        monkeypatch.setattr(review_rule, "read_sync", transient)
        with pytest.raises(GitHubError, match="rate_limited"):
            await review_rule.facts(github(), REPO, 1, HEAD, need)

    asyncio.run(body())
