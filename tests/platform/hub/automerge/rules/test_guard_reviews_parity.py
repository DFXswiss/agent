"""Parity of the hub's copy of the A38 guard's review selection (`agent_hub.automerge.rules.guard_copy`,
`agent_hub.automerge.rules.guard_reviews`, ADR-1316 P5) with the originals (`agent_cli.a38_review`,
`agent_cli.readme_only` and `agent_runner.github.automerge.guard_sync`), as ADR-1137 section 5 does for
`pulls.a38_reviews`: every comment of the shared fixture set `tests/platform/fixtures/a38_review_comments/` under every
value the guard takes from the pull request, lists of such comments by the author, the guard and others around the
head's commit time, and the same answers of GitHub give the same reasons, the same chosen comments and the same facts.
"""

from __future__ import annotations

import asyncio
import itertools
import random
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import pytest

from agent_cli import a38_review as guard
from agent_cli import readme_only
from agent_cli.a38_errors import RateLimitError
from agent_hub.automerge.rules import guard_copy as copy
from agent_hub.automerge.rules import guard_reviews as hub
from agent_hub.automerge.rules import review as review_rule
from agent_hub.automerge.rules import visual_copy
from agent_hub.pulls import a38_reviews as pulls
from agent_runner.github import review_rule as device_review_rule
from tests.platform.hub.automerge.rules import device_original as device

FIXTURES = Path(__file__).resolve().parents[3] / "fixtures" / "a38_review_comments"
BODIES = [path.read_text(encoding="utf-8") for path in sorted(FIXTURES.glob("*.txt"))]
HEAD = "4c1f0e6a9b2d3c5e7f8091a2b3c4d5e6f7a8b9c0"
HEAD64 = "ab" * 32
OTHER = "f" * 40
BASE = "0" * 40
REPO, NUMBER = "o/r", 7
AUTHOR, GUARD, STRANGER = 11, 99, 12
COMMITTED = "2026-12-15T10:00:00Z"
TIMES = ("2026-12-15T09:00:00Z", "2026-12-15T10:00:00Z", "2026-12-15T11:00:00Z", "2026-12-15T12:00:00+01:00",
         "2026-12-15T13:00:00Z", "yesterday", None)  # fmt: skip


VARIANTS = [body.replace(HEAD, sha) for body in BODIES for sha in (HEAD64, OTHER) if HEAD in body]
"""The comments of the fixture set naming an older head (`HEAD64`, `OTHER`): a review the guard may let cover the
head, find stale or of another pull request."""


def test_the_fixture_set_is_there() -> None:
    assert len(BODIES) >= 150


@pytest.mark.parametrize("body", BODIES)
def test_a_comment_alone_reads_alike(body: str) -> None:
    for name in ("looks_like_review", "mixes_report_and_review", "_declared_sha", "_lane_ids_of"):
        assert getattr(copy, name)(body) == getattr(guard, name)(body), name
    try:
        expected: Any = guard.parse_review_block(body)
    except guard.ReviewError as error:
        expected = ("error", str(error))
    try:
        found: Any = copy.parse_review_block(body)
    except copy.ReviewError as error:
        found = ("error", str(error))
    assert found == expected
    declared = guard._declared_sha(body) or HEAD
    # `classes`: the switch `finding_classes` (ADR-2294), `merge_blockers` in place of `blocks_merge`
    for head, markdown_only, rules_bound, covered, classes in itertools.product(
        (declared, OTHER, "short"),
        (False, True),
        (False, True),
        (None, frozenset({declared}), frozenset({HEAD})),
        (False, True),
    ):
        named: dict[str, Any] = {
            "head": head,
            "markdown_only": markdown_only,
            "rules_bound": rules_bound,
            "covered_heads": covered,
        }
        assert copy._declaration_reasons(body, **named, classes=classes) == guard._declaration_reasons(
            body, **named, classes=classes
        ), (head, markdown_only, rules_bound, covered, classes)


SESSION_NAMED = "01a27476-3fa3-7a69-99dc-a9f86364b961"
"""The review session the fixture `first-no-defect.txt` names as its model."""


@pytest.mark.parametrize(
    ("model", "label"), [("claude-opus-5-6", "Claude Opus 5.6"), ("claude-sonnet-5-6", "Claude Sonnet 5.6")]
)
def test_a_review_on_a_5_6_model_reads_as_with_any_other_model(model: str, label: str) -> None:
    """A review record whose lanes name one of the two models of 2026-12-22 (provider, label, model number) reads on
    the hub - its copy of the guard and `pulls.a38_reviews` - exactly as the guard reads it, and as the same record
    with the model the fixture names: neither side knows a list of models that could refuse it."""
    original = (FIXTURES / "first-no-defect.txt").read_text(encoding="utf-8")
    body = (
        original.replace("Provider: agent", "Provider: Anthropic")
        .replace('"provider":"agent"', '"provider":"Anthropic"')
        .replace(f"Review session {SESSION_NAMED}", label)
        .replace(SESSION_NAMED, model)
    )
    payload = guard.parse_review_block(body)
    assert {(lane["provider"], lane["model"], lane["model_number"]) for lane in payload["lanes"]} == {
        ("Anthropic", label, model)
    }
    assert copy.parse_review_block(body) == payload
    assert pulls.parse_review_block(body) == payload
    before = guard.parse_review_block(original)
    for rules_bound in (False, True):
        found = copy.validate_review_record(body, payload, rules_bound=rules_bound)
        assert found == guard.validate_review_record(body, payload, rules_bound=rules_bound)
        assert found == guard.validate_review_record(original, before, rules_bound=rules_bound)
        assert copy._declaration_reasons(
            body, head=HEAD, markdown_only=False, rules_bound=rules_bound, covered_heads=None
        ) == guard._declaration_reasons(
            original, head=HEAD, markdown_only=False, rules_bound=rules_bound, covered_heads=None
        )
    assert pulls.validate_review_record(body, payload) == pulls.validate_review_record(original, before) == []
    # the hub's Review 2 rule finds the model by its model number, as for any other model
    assert review_rule.model_named(payload, model)
    assert not review_rule.model_named(payload, model.replace("5-6", "5-5"))


REVERSED = f"{guard.REVIEW_END}\nx\n{guard.REVIEW_BEGIN}"
ODD_CALLS: list[tuple[str, tuple[Any, ...], dict[str, Any]]] = [
    ("parse_review_block", (None,), {}),
    ("parse_review_block", ("",), {}),
    ("_visible_lines", (REVERSED,), {}),
    ("_title_model", ("no block",), {}),
    ("validate_visible", (None, 1), {}),
    ("validate_visible", ("x", True), {}),
    ("validate_visible", ("x", 0), {}),
    ("validate_declaration", ([],), {"head": HEAD, "markdown_only": False, "rules_bound": True}),
    ("_utc", ("2026-12-15T10:00:00",), {}),
    ("_utc", ("2026-12-15T10:00:00+02:00",), {}),
    ("_is_na_result", ("n/a",), {}),
    ("_is_na_result", ("not n/a",), {}),
    ("_is_na_result", ("n_a, not applicable",), {}),
    ("_one_sha", (f"Head: `{HEAD}`", None), {}),
    ("_expected_pairs", ([],), {}),
    ("_expected_pairs", (["first-quality"],), {}),
    ("_expected_pairs", ([*guard.RUNS[0], "extra"],), {}),
    ("_expected_pairs", (list(guard.RUNS[0]),), {}),
    ("_final_result_ok", ("Final result: 2 passes", "x"), {}),
    ("_final_result_ok", ("Other: 2 passes", 2), {}),
    ("_looks_like_record", (["Final result: x"],), {}),
    ("_looks_like_record", (["Set aside: x"],), {}),
    ("_looks_like_record", (["nothing"],), {}),
    ("validate_review_record", (None, {}), {}),
    ("validate_review_record", ("x", []), {}),
    ("_second_run_merge_signal", ({"schema": "x"},), {}),
    ("_changes_after_are_markdown", ("x",), {}),
    ("_changes_after_are_markdown", ([{"status": "modified", "filename": "a.md"}] * 300,), {}),
    ("_changes_after_are_markdown", ([{"status": "odd", "filename": "a.md"}],), {}),
    ("_changes_after_are_markdown", ([{"status": "modified", "filename": "a.md"}],), {}),
    ("github_file_paths", (["x"],), {}),
    ("_is_na_result", ("it is not n_a",), {}),
    ("_record_items", (f"Head: x\n```\n{guard.REVIEW_BEGIN}\n```\n",), {}),
    (
        "_second_run_merge_signal",
        ({"schema": "a38-review/v2", "blocks_merge": True, "defects": 2, "lanes": [{"id": i} for i in guard.RUNS[1]]},),
        {},
    ),
    # the switch `finding_classes` (ADR-2294): the count of merge blockers is the signal of a v2 block
    *(
        ("_second_run_merge_signal", ({"schema": "a38-review/v2", **signal, "defects": defects},), {"classes": on})
        for signal, defects in (
            ({"merge_blockers": 2}, 2),
            ({"merge_blockers": 0}, 0),
            ({"merge_blockers": 1}, 2),
            ({"merge_blockers": -1}, 0),
            ({"merge_blockers": True}, 1),
            ({"blocks_merge": False}, 0),
            ({"blocks_merge": False, "merge_blockers": 0}, 0),
            ({}, 0),
        )
        for on in (False, True)
    ),
    ("_second_run_merge_signal", ({"schema": "a38-review/v1", "merge_blockers": 1, "defects": 1},), {"classes": True}),
]


def outcome(call: Any) -> Any:
    try:
        return ("value", call())
    except Exception as error:  # the copy must fail where the guard fails, with the same text
        return ("error", type(error).__name__, str(error))


@pytest.mark.parametrize(("name", "args", "kwargs"), ODD_CALLS)
def test_odd_inputs_agree(name: str, args: tuple[Any, ...], kwargs: dict[str, Any]) -> None:
    original = getattr(readme_only if name == "github_file_paths" else guard, name)
    assert outcome(lambda: getattr(copy, name)(*args, **kwargs)) == outcome(lambda: original(*args, **kwargs))


def test_a_record_with_odd_lanes_reads_alike() -> None:
    for body in BODIES:
        try:
            payload = guard.parse_review_block(body)
        except guard.ReviewError:
            continue
        for lanes in (["x", {"id": 5, "result": 1}], "x", [{"id": "first-quality", "result": "pass"}]):
            changed = {**payload, "lanes": lanes}
            for rules_bound in (True, False):
                assert copy.validate_review_record(body, changed, rules_bound=rules_bound) == (
                    guard.validate_review_record(body, changed, rules_bound=rules_bound)
                )


def comments(rng: random.Random, count: int) -> list[dict[str, Any]]:
    found: list[dict[str, Any]] = []
    for ident in range(1, count + 1):
        user: Any = rng.choice(({"id": AUTHOR}, {"id": AUTHOR}, {"id": GUARD}, {"id": STRANGER}, {}, None, "x"))
        found.append(
            {
                "id": rng.choice((ident, ident, "x")),
                "user": user,
                "created_at": rng.choice(TIMES),
                "body": rng.choice((*BODIES, *VARIANTS, None)),
            }
        )
    return found


SELECTIONS: list[dict[str, Any]] = [
    {"covered_at": None},
    {"covered_at": {HEAD: COMMITTED}},
    {"covered_at": {HEAD: COMMITTED, HEAD64: "2026-12-15T08:00:00Z"}},
    {"covered_at": {HEAD: COMMITTED, HEAD64: "not a time"}},
    {"covered_at": {OTHER: COMMITTED}},
    {"covered_at": {HEAD: COMMITTED}, "ancestry_unavailable": frozenset({HEAD64})},
    {"covered_at": {HEAD: COMMITTED}, "stale_heads": frozenset({HEAD64})},
    {"covered_at": {HEAD: COMMITTED}, "ancestry_unavailable": frozenset({HEAD64}), "stale_heads": frozenset({OTHER})},
]


def ident(comment: Mapping[str, Any] | None) -> object:
    return None if comment is None else id(comment)


@pytest.mark.parametrize("selection", SELECTIONS)
def test_the_choice_of_the_comments_agrees(selection: dict[str, Any]) -> None:
    rng = random.Random(str(selection))
    for _ in range(150):
        found = comments(rng, rng.randint(0, 6))
        for head, committed, markdown_only, rules_bound, classes in (
            (HEAD, COMMITTED, False, True, False),
            (HEAD, COMMITTED, True, False, False),
            (HEAD64, COMMITTED, False, True, False),
            ("short", COMMITTED, False, True, False),
            (HEAD, "not a time", False, True, False),
            (HEAD, COMMITTED, False, True, True),  # the switch `finding_classes` on (ADR-2294)
            (HEAD64, COMMITTED, True, False, True),
        ):
            args = {
                "author_id": AUTHOR,
                "guard_user_id": GUARD,
                "committed_at": committed,
                "head": head,
                "markdown_only": markdown_only,
                "rules_bound": rules_bound,
                **({"classes": True} if classes else {}),
                **selection,
            }
            first, reasons = copy.select_review_comment(found, **args)
            expected_first, expected_reasons = guard.select_review_comment(found, **args)
            assert (ident(first), reasons) == (ident(expected_first), expected_reasons)
            status, second = copy._second_run_selection(found, **args)
            expected_status, expected_second = guard._second_run_selection(found, **args)
            assert (status, ident(second)) == (expected_status, ident(expected_second))
        for author in (AUTHOR, GUARD):
            assert copy._second_run_heads(found, author_id=author, guard_user_id=GUARD) == guard._second_run_heads(
                found, author_id=author, guard_user_id=GUARD
            )
        for comment, which in itertools.product(found, ("first", "second")):
            record: dict[str, Any] = {}
            expected_record: dict[str, Any] = {}
            copy._record_review_comment(record, which, comment)
            guard._record_review_comment(expected_record, which, comment)
            assert record == expected_record


# -- the guard's reads -------------------------------------------------------------------------------------------------


class RateLimit(RateLimitError):
    """What the guard's API raises for a rate limit (`a38_errors.RateLimitError`)."""

    def __init__(self) -> None:
        super().__init__("GitHub API rate limit exceeded", retry_at=None)


class Api:
    """The guard's interface over fixed answers: `request("GET", path)`; a path not listed is `404`, an exception is
    raised; `paginate`, `get_json` and `iter_pages_newest_first` of the same answers."""

    def __init__(self, answers: dict[str, Any], *, user: int = GUARD) -> None:
        self.answers = answers
        self.user = user

    def request(self, method: str, path: str, **_: Any) -> tuple[int, Any, dict[str, str]]:
        found = self.answers.get(path, (404, {"message": "Not Found"}))
        if isinstance(found, Exception):
            raise found
        return found[0], found[1], {}

    async def aget(self, path: str) -> tuple[int, Any]:
        found = self.answers.get(path, (404, {"message": "Not Found"}))
        if isinstance(found, RateLimit):
            raise hub.RateLimited
        if isinstance(found, Exception):
            raise found
        return found[0], found[1]

    def get_json(self, path: str) -> Any:
        return self.request("GET", path)[1]

    def paginate(self, path: str, **_: Any) -> list[Any]:
        found = self.answers.get(path, [])
        if isinstance(found, Exception):
            raise found
        return list(found)

    def iter_pages_newest_first(self, path: str, **_: Any) -> Any:
        found = self.answers.get(path, [])
        if isinstance(found, Exception):
            raise found
        yield from found

    def resolve_own_user(self) -> tuple[int, str]:
        return self.user, "merger"


class _Sync:
    """The hub's reads of `guard_reviews` (coroutines) run to their answer, to compare them with the guard's."""

    def __getattr__(self, name: str) -> Any:
        found = getattr(hub, name)
        return lambda *args, **kwargs: asyncio.run(found(*args, **kwargs))


H = _Sync()


def commit(date: object) -> tuple[int, Any]:
    return 200, {"commit": {"committer": {"date": date}}}


def compare(status: str, files: object = (), behind: object = 0) -> tuple[int, Any]:
    return 200, {"status": status, "files": list(files) if isinstance(files, tuple) else files, "behind_by": behind}


MD = {"status": "modified", "filename": "README.md"}
PY = {"status": "modified", "filename": "a.py"}
RELATIONS: list[Any] = [
    compare("ahead", (MD,)),
    compare("ahead", (PY,)),
    compare("ahead", ()),
    compare("ahead", "x"),
    compare("ahead", (MD,), 2),
    compare("identical"),
    compare("behind"),
    compare("diverged"),
    compare("odd"),
    (404, {}),
    (500, {}),
    (200, "x"),
    RuntimeError("boom"),
]


def reads(rng: random.Random) -> dict[str, Any]:
    """GitHub's answers for the head, the base and the other heads a review may name."""
    answers: dict[str, Any] = {}
    for sha in (HEAD, HEAD64, OTHER):
        answers[f"/repos/{REPO}/commits/{sha}"] = rng.choice(
            (
                commit("2026-12-15T08:00:00Z"),
                commit("2026-12-15T08:00:00Z"),
                commit(COMMITTED),
                commit("x"),
                commit(None),
                (500, {}),
                (200, "x"),
                RuntimeError("x"),
            )
        )
        for earlier, later in ((sha, HEAD), (BASE, sha)):
            answers[f"/repos/{REPO}/compare/{earlier}...{later}"] = rng.choice(RELATIONS)
    answers[f"/repos/{REPO}/contents/REVIEW.md?ref={BASE}"] = rng.choice(
        ((200, {}), (200, {}), (404, {}), (500, {}), RuntimeError("x"))
    )
    answers[f"/repos/{REPO}/commits/{BASE}"] = rng.choice(((200, {}), (404, {}), (200, "x"), RuntimeError("x")))
    return answers


def test_the_reads_agree() -> None:
    rng = random.Random(3)
    for _ in range(400):
        answers = reads(rng)
        api = Api(answers)
        found = comments(rng, rng.randint(0, 6))
        assert H.review_rules_bound(api.aget, REPO, BASE) == guard.review_rules_bound(api, REPO, BASE)
        for sha in (HEAD, HEAD64, OTHER, "short"):
            assert H.head_committed_at(api.aget, REPO, sha) == guard._head_committed_at(api, REPO, sha)
            for earlier in (sha, BASE):
                assert H.history_relation(api.aget, REPO, earlier, HEAD) == guard._history_relation(
                    api, REPO, earlier, HEAD
                )
        for author in (AUTHOR, GUARD):
            assert H.covering_review_heads(
                api.aget, REPO, HEAD, found, base_sha=BASE, author_id=author, guard_user_id=GUARD
            ) == guard._covering_review_heads(
                api, REPO, HEAD, found, base_sha=BASE, author_id=author, guard_user_id=GUARD
            )
    assert H.history_relation(Api({}).aget, "bad", HEAD, OTHER) == guard._history_relation(Api({}), "bad", HEAD, OTHER)
    assert H.review_rules_bound(Api({}).aget, REPO, "x") == guard.review_rules_bound(Api({}), REPO, "x")


RULES = f"/repos/{REPO}/contents/REVIEW.md?ref={BASE}"


@pytest.mark.parametrize(
    ("answers", "device_read", "hub_read"),
    [
        (
            {f"/repos/{REPO}/commits/{HEAD}": RateLimit()},
            lambda api: guard._head_committed_at(api, REPO, HEAD),
            lambda get: H.head_committed_at(get, REPO, HEAD),
        ),
        ({RULES: RateLimit()}, lambda api: guard.review_rules_bound(api, REPO, BASE), None),
        (
            {RULES: (404, {}), f"/repos/{REPO}/commits/{BASE}": RateLimit()},
            lambda api: guard.review_rules_bound(api, REPO, BASE),
            None,
        ),
        (
            {f"/repos/{REPO}/compare/{OTHER}...{HEAD}": RateLimit()},
            lambda api: guard._history_relation(api, REPO, OTHER, HEAD),
            lambda get: H.history_relation(get, REPO, OTHER, HEAD),
        ),
    ],
)
def test_a_rate_limit_is_passed_on(answers: dict[str, Any], device_read: Any, hub_read: Any) -> None:
    api = Api(answers)
    with pytest.raises(RateLimit):
        device_read(api)
    with pytest.raises(hub.RateLimited):
        (hub_read or (lambda get: H.review_rules_bound(get, REPO, BASE)))(api.aget)


SECOND_RUNS = [body for body in VARIANTS if guard._lane_ids_of(body) == set(guard.RUNS[1])]


@pytest.mark.parametrize("which", ["ancestry_unavailable", "stale_heads"])
def test_two_forced_second_runs_and_a_head_named_twice_agree(which: str) -> None:
    """Two second runs of a head whose ancestry does not read, or that is stale: the first reason is kept."""
    named = [body for body in SECOND_RUNS if HEAD64 in body]
    found = [
        {"id": index, "user": {"id": AUTHOR}, "created_at": f"2026-12-15T1{index}:00:00Z", "body": body}
        for index, body in enumerate(named[:3], start=1)
    ]
    args: dict[str, Any] = {
        "author_id": AUTHOR,
        "guard_user_id": GUARD,
        "committed_at": COMMITTED,
        "head": HEAD,
        "markdown_only": False,
        "rules_bound": True,
        "covered_at": {HEAD: COMMITTED},
        which: frozenset({HEAD64}),
    }
    assert len(found) >= 2
    assert copy._second_run_selection(found, **args) == guard._second_run_selection(found, **args)
    assert copy._second_run_heads(found, author_id=AUTHOR, guard_user_id=GUARD) == guard._second_run_heads(
        found, author_id=AUTHOR, guard_user_id=GUARD
    )


@pytest.mark.parametrize("files", [(MD,), (PY,), "x"])
def test_a_named_head_after_the_base_agrees(files: Any) -> None:
    """A review that names `OTHER`, after the base and contained in the head: covered when only Markdown changed after
    it, stale after another change, unavailable when the change list does not read."""
    answers: dict[str, Any] = {
        f"/repos/{REPO}/compare/{OTHER}...{HEAD}": compare("ahead", files),
        f"/repos/{REPO}/compare/{BASE}...{OTHER}": compare("ahead", ()),
        f"/repos/{REPO}/commits/{OTHER}": commit("2026-12-15T08:00:00Z"),
    }
    api = Api(answers)
    found = [{"id": 1, "user": {"id": AUTHOR}, "created_at": COMMITTED, "body": SECOND_RUNS[0].replace(HEAD64, OTHER)}]
    expected = guard._covering_review_heads(
        api, REPO, HEAD, found, base_sha=BASE, author_id=AUTHOR, guard_user_id=GUARD
    )
    assert expected != ({}, frozenset(), frozenset())
    assert (
        H.covering_review_heads(api.aget, REPO, HEAD, found, base_sha=BASE, author_id=AUTHOR, guard_user_id=GUARD)
        == expected
    )


FILE_LISTS: list[Any] = [
    None,
    [],
    [MD],
    [MD, PY],
    [{"status": "renamed", "filename": "b.md", "previous_filename": "a.md"}],
    [{"status": "renamed", "filename": "b.md", "previous_filename": "a.py"}],
    [{"status": "renamed", "filename": "b.md"}],
    [{"status": "unknown", "filename": "b.md"}],
    [{"status": "added", "filename": ""}],
    [{"status": 5, "filename": "a.md"}],
    ["x"],
    [MD] * 501,
    [{"status": "renamed", "filename": "b.md", "previous_filename": "a.md"}] * 300,
]


@pytest.mark.parametrize("files", FILE_LISTS)
def test_markdown_only_agrees(files: Any) -> None:
    api = Api({f"/repos/{REPO}/pulls/{NUMBER}/files": RuntimeError("x") if files is None else files})
    expected = readme_only.pull_markdown_and_guard_docs(api, REPO, NUMBER)[0]
    entries = None if files is None or not all(isinstance(item, Mapping) for item in files) else files
    assert hub.markdown_only(entries) == expected


# -- the facts ---------------------------------------------------------------------------------------------------------


def pull(head: str, draft: bool) -> dict[str, Any]:
    return {
        "state": "open",
        "draft": draft,
        "title": "t",
        "body": "",
        "user": {"id": AUTHOR, "login": "author", "type": "User"},
        "head": {"sha": head, "ref": "feat", "repo": {"full_name": REPO}},
        "base": {
            "sha": BASE,
            "ref": "develop",
            "repo": {"full_name": REPO, "private": False, "default_branch": "develop"},
        },
    }


def test_the_facts_agree() -> None:
    rng = random.Random(9)
    model = device_review_rule.central_model(REPO, "develop")
    for _ in range(600):
        answers = reads(rng)
        found = comments(rng, rng.randint(0, 6))
        files = rng.choice([item for item in FILE_LISTS if item is not None][:6])
        answers[f"/repos/{REPO}/issues/{NUMBER}/comments"] = found
        answers[f"/repos/{REPO}/pulls/{NUMBER}/files"] = files
        answers[f"/repos/{REPO}/issues/{NUMBER}/timeline"] = []
        snap_head = rng.choice((HEAD, HEAD, OTHER))
        answers[f"/repos/{REPO}/pulls/{NUMBER}"] = (200, pull(snap_head, False))
        api: Any = Api(answers)
        expected = device.guard_sync(api, REPO, NUMBER, HEAD, {})
        result = H.guard_reviews(
            api.aget,
            REPO,
            HEAD,
            hub.Snapshot(AUTHOR, snap_head, BASE),
            comments=[item for item in found if isinstance(item, dict)],
            files=files,
            guard_user_id=GUARD,
            model=model,
        )
        assert (result.review1, result.review2, result.people) == (
            expected.review1,
            expected.review2,
            expected.people,
        )


def test_the_facts_of_a_failing_read_and_a_rate_limit() -> None:
    class Broken(Mapping[str, Any]):
        def __getitem__(self, key: str) -> Any:
            raise KeyError(key)

        def __iter__(self) -> Any:
            return iter(())

        def __len__(self) -> int:
            return 0

        def get(self, key: str, default: Any = None) -> Any:
            raise ValueError("odd")

    answers = {
        f"/repos/{REPO}/contents/REVIEW.md?ref={BASE}": (200, {}),
        f"/repos/{REPO}/commits/{HEAD}": commit(COMMITTED),
    }
    result = H.guard_reviews(
        Api(answers).aget,
        REPO,
        HEAD,
        hub.Snapshot(AUTHOR, HEAD, BASE),
        comments=[Broken()],
        files=[],
        guard_user_id=GUARD,
        model=None,
    )
    assert result == hub.GuardReviews()
    with pytest.raises(hub.RateLimited):
        H.guard_reviews(
            Api({f"/repos/{REPO}/contents/REVIEW.md?ref={BASE}": RateLimit()}).aget,
            REPO,
            HEAD,
            hub.Snapshot(AUTHOR, HEAD, BASE),
            comments=[],
            files=[],
            guard_user_id=GUARD,
            model=None,
        )


def test_the_review_rules_bind_at_the_tip_of_the_base_the_build_names() -> None:
    """#4601: GitHub's `base.sha` does not follow the branch, so whether REVIEW.md binds is asked at the tip where the
    build knows it. The history of a reviewed head stays compared with the recorded base, after which every commit of
    the pull request is."""
    tip = "1" * 40
    review = {"id": 1, "user": {"id": AUTHOR}, "created_at": COMMITTED, "body": SECOND_RUNS[0].replace(HEAD64, OTHER)}
    asked: list[str] = []

    class Noting(Api):
        async def aget(self, path: str) -> tuple[int, Any]:
            asked.append(path)
            return await super().aget(path)

    api = Noting(
        {
            f"/repos/{REPO}/commits/{HEAD}": commit(COMMITTED),
            f"/repos/{REPO}/commits/{OTHER}": commit("2026-12-15T08:00:00Z"),
            f"/repos/{REPO}/contents/REVIEW.md?ref={tip}": (200, {}),
            f"/repos/{REPO}/compare/{OTHER}...{HEAD}": compare("ahead", (PY,)),
            f"/repos/{REPO}/compare/{BASE}...{OTHER}": compare("ahead", ()),
        }
    )
    H.guard_reviews(
        api.aget,
        REPO,
        HEAD,
        hub.Snapshot(AUTHOR, HEAD, BASE),
        comments=[review],
        files=[PY],
        guard_user_id=GUARD,
        model=None,
        rules_at=tip,
    )
    assert asked[0] == f"/repos/{REPO}/contents/REVIEW.md?ref={tip}"
    assert f"/repos/{REPO}/compare/{BASE}...{OTHER}" in asked
    assert [path for path in asked if tip in path] == asked[:1]


@pytest.mark.parametrize(
    ("at_tip", "at_base", "bound"),
    [(404, 200, [True]), (404, 404, [False]), (404, 500, []), (200, 404, [True]), (500, 200, [])],
    ids=["tip lags", "no rules", "base unread", "rules new at the tip", "tip unread"],
)
def test_a_tip_without_the_review_rules_binds_as_the_recorded_base(
    monkeypatch: pytest.MonkeyPatch, at_tip: int, at_base: int, bound: list[bool]
) -> None:
    """#4601: right after a push GitHub may answer `404` for a file that is there, and the hub keeps that answer for the
    commit. So a `404` at the tip alone never lifts the rules; an answer that does not read judges no review."""
    tip = "1" * 40
    seen: list[bool] = []
    select = copy.select_review_comment

    def noting(*args: Any, **named: Any) -> Any:
        seen.append(named["rules_bound"])
        return select(*args, **named)

    monkeypatch.setattr(hub, "select_review_comment", noting)
    answers = {
        f"/repos/{REPO}/commits/{HEAD}": commit(COMMITTED),
        f"/repos/{REPO}/commits/{tip}": (200, {}),
        f"/repos/{REPO}/commits/{BASE}": (200, {}),
        f"/repos/{REPO}/contents/REVIEW.md?ref={tip}": (at_tip, {}),
        RULES: (at_base, {}),
    }
    H.guard_reviews(
        Api(answers).aget,
        REPO,
        HEAD,
        hub.Snapshot(AUTHOR, HEAD, BASE),
        comments=[],
        files=[PY],
        guard_user_id=GUARD,
        model=None,
        rules_at=tip,
    )
    assert seen == bound


def test_a_review_the_visual_carry_keeps_counts_for_the_merge_and_is_named(monkeypatch: pytest.MonkeyPatch) -> None:
    """ADR-1525 while the switch `records_decide` is off: a review comment of an earlier head the visual baseline carry
    keeps counts as before, and `carried_review` says that it is none of exactly the head, so that no approval of a
    fork's held runs counts it (ADR-1661 step 5). Either run alone is enough; a review of the head itself is none."""

    def covered(*_args: Any, **_kwargs: Any) -> Any:
        yield f"/repos/{REPO}/commits/{HEAD}"  # one read, as the plan of a cover asks its reads
        return visual_copy.COVERED

    monkeypatch.setattr(visual_copy, "cover", covered)
    answers: dict[str, Any] = {
        RULES: (200, {}),
        f"/repos/{REPO}/commits/{HEAD}": commit(COMMITTED),
        f"/repos/{REPO}/commits/{OTHER}": commit("2026-12-15T08:00:00Z"),
        f"/repos/{REPO}/compare/{OTHER}...{HEAD}": compare("ahead", (PY,)),
        f"/repos/{REPO}/compare/{BASE}...{OTHER}": compare("ahead", ()),
    }

    def reviews(*bodies: str) -> hub.GuardReviews:
        found: hub.GuardReviews = H.guard_reviews(
            Api(answers).aget,
            REPO,
            HEAD,
            hub.Snapshot(AUTHOR, HEAD, BASE),
            comments=[
                {"id": index, "user": {"id": AUTHOR}, "created_at": f"2026-12-15T1{index}:00:00Z", "body": body}
                for index, body in enumerate(bodies, start=1)
            ],
            files=[PY],
            guard_user_id=GUARD,
            model=None,
        )
        return found

    first = (FIXTURES / "first-no-defect.txt").read_text(encoding="utf-8")
    seconds = [body for body in BODIES if HEAD in body and guard._lane_ids_of(body) == set(guard.RUNS[1])]
    second = next(body for body in seconds if reviews(first, body).review2 == "clean")
    earlier_first, earlier_second = first.replace(HEAD, OTHER), second.replace(HEAD, OTHER)
    for bodies, carried in (
        ((first, second), False),
        ((earlier_first, second), True),
        ((first, earlier_second), True),
        ((earlier_first, earlier_second), True),
    ):
        found = reviews(*bodies)
        assert (found.review1, found.review2, found.carried_review) == ("clean", "clean", carried)


def test_the_judgement_and_the_people_agree() -> None:
    for body in BODIES[:60]:
        comment = {"body": body, "user": {"id": AUTHOR}}
        for head in (HEAD, HEAD.upper(), OTHER):
            assert hub.judged(comment, head) == device.judged(comment, head)
            for status, model in itertools.product(("clear", "absent", "blocking"), (None, "m")):
                assert hub.review2_of(status, comment, head, model) == device.review2_of(status, comment, head, model)
    assert hub.judged(None, HEAD) == device.judged(None, HEAD)
    users: list[Any] = [{"user": {"id": 5}}, {"user": {"id": True}}, {"user": None}, None]
    for author in (AUTHOR, None, True):
        for chosen in itertools.product(users, repeat=2):
            assert hub.people_of(author, chosen) == device.people_of(author, chosen)
