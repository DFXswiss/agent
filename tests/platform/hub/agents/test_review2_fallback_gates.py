"""ADR-1882 amendment of 2026-12-23: every gate of the hub counts a Review 2 of the base's `review2_model` for a pull
request one of whose tasks fell back, and only for it (`agent_hub.agents.review2_fallback.for_pulls`).

Each gate's own fallback branch on its own, without a database: the task's fallback is the stand-in of
`review2_fallback.for_pull` / `of_tasks` (their statements run against PostgreSQL in
`tests/platform/hub/models/test_review2_fallback.py`), the decision of the preferred model the simulated release facts
of `tests/platform/hub/models/test_review_child.py`. A policy that does not load names no fallback anywhere. The same
guard hands the switch `finding_classes` (ADR-2294) to its reader the way it hands the fallback."""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import pytest

from agent_hub.agents import acceptance, review2_fallback, review_child
from agent_hub.automerge.rules import draft_hold, guard, guard_reviews, policy
from agent_hub.coordinator import carry, writes
from agent_hub.coordinator import store as coordinator_store
from agent_hub.openpulls import store as openpulls_store
from agent_hub.pulls import store as pulls_store

ASTRA, FABLE, CODEX = "gpt-6.3-astra", "claude-fable-5-2", "codex-app-server"
REPO, BASE = "DFXswiss/agent", "develop"
REPO_ID = UUID(int=7)
HEAD = "a" * 40


@pytest.fixture(autouse=True)
def _decided(monkeypatch: pytest.MonkeyPatch) -> None:
    """The hub decides the preferred model for `develop` (the release accepts its program, every device given gate
    work takes the decision)."""
    monkeypatch.setattr(acceptance, "accepted", lambda program: program == CODEX)
    monkeypatch.setattr(policy, "gates_take_decision", lambda: True)


def _fell_back(monkeypatch: pytest.MonkeyPatch, fell: bool) -> list[Any]:
    """`review2_fallback.for_pull` and `of_tasks` answer whether the pull request's task fell back; the calls."""
    calls: list[Any] = []

    def for_pull(connection: Any, repo_id: UUID, number: int) -> bool:
        calls.append((repo_id, number))
        return fell

    def of_tasks(connection: Any, tasks: Any) -> dict[str, Any]:
        calls.append(list(tasks))
        return {str(task): {"model": FABLE} for task in tasks} if fell else {}

    monkeypatch.setattr(review2_fallback, "for_pull", for_pull)
    monkeypatch.setattr(review2_fallback, "of_tasks", of_tasks)
    return calls


def _broken(monkeypatch: pytest.MonkeyPatch) -> None:
    def load(*_: Any) -> Any:
        raise ValueError("does not load")

    monkeypatch.setattr(policy, "load", load)


def _block(*models: str) -> str:
    names = models if len(models) == 2 else models * 2
    lanes = [
        {"id": lane, "result": "pass", "model_number": model}
        for lane, model in zip(("conformity-b", "logic-b"), names, strict=True)
    ]
    block = json.dumps({"schema": "a38-review/v2", "defects": 0, "head": HEAD, "lanes": lanes})
    return f"<!-- A38-REVIEW:v1 -->\n```json\n{block}\n```\n<!-- /A38-REVIEW:v1 -->"


def test_the_policy_names_the_base_model_as_the_fallback_only_while_the_preferred_one_is_decided(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert policy.load().review2_fallback(REPO, BASE) == FABLE
    assert policy.load().review2_fallback(REPO, "staging") is None  # a base without a Review 2 model
    assert policy.load().review2_fallback("someone/else", BASE) is None  # a repository the policy does not serve
    monkeypatch.setattr(acceptance, "accepted", lambda program: False)
    assert policy.load().review2_fallback(REPO, BASE) is None  # the base's own model is decided anyway


def test_the_guard_counts_the_base_models_review_2_only_when_asked(monkeypatch: pytest.MonkeyPatch) -> None:
    """`rules.guard.guarded` with `fell_back` hands the base's model to the guard's reader (merge executor, auto-merge,
    Ready); `guard_reviews.review2_of` counts it then, and mixed or third models never."""
    asked: list[Any] = []

    async def reviews(*_: Any, **named: Any) -> Any:
        asked.append((named["model"], named["fallback"]))
        return guard_reviews.GuardReviews()

    async def nothing(*_: Any) -> Any:
        return None

    async def items(*_: Any, **__: Any) -> list[Any]:
        return []

    monkeypatch.setattr(guard, "snapshot_of", lambda repo, pull: SimpleNamespace(draft=False))
    monkeypatch.setattr(guard_reviews, "guard_reviews", reviews)
    monkeypatch.setattr(guard, "_files", nothing)
    monkeypatch.setattr(guard, "_timeline", nothing)
    monkeypatch.setattr(draft_hold, "draft_hold", lambda *_, **__: "none")
    monkeypatch.setattr(draft_hold, "ready_hold", lambda *_: {})
    read: Any = SimpleNamespace(items=items)
    pull = {"base": {"ref": BASE}}
    asyncio.run(guard.guarded(read, REPO, 7, pull, HEAD))
    asyncio.run(guard.guarded(read, REPO, 7, pull, HEAD, fell_back=True))
    assert asked == [(ASTRA, None), (ASTRA, FABLE)]
    second = {"body": _block(FABLE)}
    assert guard_reviews.review2_of("clear", second, HEAD, ASTRA) == "missing"
    assert guard_reviews.review2_of("clear", second, HEAD, ASTRA, fallback=FABLE) == "clean"
    assert guard_reviews.review2_of("clear", {"body": _block(ASTRA, FABLE)}, HEAD, ASTRA, fallback=FABLE) == "missing"
    _broken(monkeypatch)
    assert guard._fallback(REPO, BASE) is None


def test_the_guard_hands_the_switch_finding_classes_to_its_reader(monkeypatch: pytest.MonkeyPatch) -> None:
    """Review 1 of #2294 (D3): `rules.guard.guarded` with `classes` (the switch `finding_classes` on) hands it to the
    guard's reader (`guard_reviews.guard_reviews`), which then reads a v2 Review 2 by its `merge_blockers`; without it
    the reader is asked as before, without the name."""
    asked: list[Any] = []

    async def reviews(*_: Any, **named: Any) -> Any:
        asked.append(named.get("classes", "unnamed"))
        return guard_reviews.GuardReviews()

    async def nothing(*_: Any) -> Any:
        return None

    async def items(*_: Any, **__: Any) -> list[Any]:
        return []

    monkeypatch.setattr(guard, "snapshot_of", lambda repo, pull: SimpleNamespace(draft=False))
    monkeypatch.setattr(guard_reviews, "guard_reviews", reviews)
    monkeypatch.setattr(guard, "_files", nothing)
    monkeypatch.setattr(guard, "_timeline", nothing)
    monkeypatch.setattr(draft_hold, "draft_hold", lambda *_, **__: "none")
    monkeypatch.setattr(draft_hold, "ready_hold", lambda *_: {})
    read: Any = SimpleNamespace(items=items)
    pull = {"base": {"ref": BASE}}
    asyncio.run(guard.guarded(read, REPO, 7, pull, HEAD, classes=True))
    asyncio.run(guard.guarded(read, REPO, 7, pull, HEAD))
    asyncio.run(guard.guarded(read, REPO, 7, pull, HEAD, classes=False))
    assert asked == [True, "unnamed", "unnamed"]


def test_the_coordinator_counts_it_for_a_task_that_fell_back(monkeypatch: pytest.MonkeyPatch) -> None:
    """`coordinator.store.reviews_of` with the base's model (`review2_fallback_of`), and the hub's own write of the
    review comment (`writes._fell_back`)."""
    at = datetime(2026, 12, 23, tzinfo=UTC)
    rows = [(2, "no_defect", 11, at, FABLE, True), (1, "no_defect", 10, at, None, True)]
    assert set(coordinator_store.reviews_of(rows, ASTRA)) == {1}  # the Review 2 of the base model counts for nothing
    assert set(coordinator_store.reviews_of(rows, ASTRA, FABLE)) == {1, 2}
    # Review 2 of #2218: a valid Review 2 whose model is not recorded never counts, with or without a fallback
    unnamed = [(2, "no_defect", 11, at, None, True)]
    assert set(coordinator_store.reviews_of(unnamed, ASTRA)) == set()
    assert set(coordinator_store.reviews_of(unnamed, ASTRA, FABLE)) == set()
    calls = _fell_back(monkeypatch, True)
    assert coordinator_store.review2_fallback_of(object(), REPO, BASE, REPO_ID, 7) == FABLE  # type: ignore[arg-type]
    state = SimpleNamespace(repo=REPO, number=7)
    pull = (None, None, None, None, BASE, None, str(REPO_ID))
    # pull-request scoped: any task linked to the pull request may have fallen back, not only the writing one
    assert writes._fell_back(object(), state, pull, FABLE)  # type: ignore[arg-type]
    assert not writes._fell_back(object(), state, pull, "claude-opus-5-5")  # type: ignore[arg-type]
    assert calls == [(REPO_ID, 7), (REPO_ID, 7)]
    _fell_back(monkeypatch, False)
    assert coordinator_store.review2_fallback_of(object(), REPO, BASE, REPO_ID, 7) is None  # type: ignore[arg-type]
    assert not writes._fell_back(object(), state, pull, FABLE)  # type: ignore[arg-type]
    _broken(monkeypatch)
    assert coordinator_store.review2_fallback_of(object(), REPO, BASE, REPO_ID, 7) is None  # type: ignore[arg-type]
    assert not writes._fell_back(object(), state, pull, FABLE)  # type: ignore[arg-type]


def test_the_carry_over_counts_an_older_heads_review_2_of_the_base_model_for_a_task_that_fell_back(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class App:
        async def rest(self, path: str, **_: Any) -> Any:
            return SimpleNamespace(data={"body": _block(FABLE)})

    found = carry.Candidate(run=2, comment_id=5, head=HEAD)

    def counts(fell: bool) -> bool:
        item = carry.Due(UUID(int=1), REPO, REPO_ID, 7, BASE, "b" * 40, (found,), None, fell)
        return asyncio.run(carry.Reads(App(), item).review2_counts(found))  # type: ignore[arg-type]

    assert not counts(False)
    assert counts(True)
    _broken(monkeypatch)
    assert carry._fallback(REPO, BASE) is None


def test_the_guard_of_open_pull_requests_and_the_pull_request_rows_count_it(monkeypatch: pytest.MonkeyPatch) -> None:
    """`openpulls.store._fallback_counts` (no new Review 2 is due) and `pulls.store.fallback_model` (`review2_result`)
    name the base's model only for a pull request whose task fell back."""
    pull: Any = SimpleNamespace(repo=REPO, base=BASE, repo_id=REPO_ID, number=7)
    repo: Any = SimpleNamespace(full_name=REPO, id=REPO_ID)
    row: Any = SimpleNamespace(base=BASE, number=7)
    _fell_back(monkeypatch, True)
    assert openpulls_store._fallback_counts(object(), pull, FABLE)  # type: ignore[arg-type]
    assert not openpulls_store._fallback_counts(object(), pull, "claude-opus-5-5")  # type: ignore[arg-type]
    assert pulls_store.fallback_model(object(), repo, row) == FABLE
    nameless: Any = SimpleNamespace(full_name=None, id=REPO_ID)
    assert pulls_store.fallback_model(object(), nameless, row) is None
    _fell_back(monkeypatch, False)
    assert not openpulls_store._fallback_counts(object(), pull, FABLE)  # type: ignore[arg-type]
    assert pulls_store.fallback_model(object(), repo, row) is None
    _broken(monkeypatch)
    assert not openpulls_store._fallback_counts(object(), pull, FABLE)  # type: ignore[arg-type]
    assert pulls_store.fallback_model(object(), repo, row) is None


NOW = datetime(2026, 12, 23, tzinfo=UTC)
WINDOW = {"window": "five_hour", "used_percent": 100, "resets_at": "2026-12-23T05:00:00Z"}


def test_a_subscription_used_up_by_its_newest_reading_is_too_little_quota(monkeypatch: pytest.MonkeyPatch) -> None:
    """`review2_fallback.quota_used_up` holds a subscription used up by its newest reading as the access decision does
    (`quotas.subscription_state`); without a reading and without a limit it is not used up."""
    from agent_hub.models import limits  # noqa: PLC0415
    from agent_hub.subscriptions import store as subscriptions  # noqa: PLC0415

    owner = UUID(int=12)
    monkeypatch.setattr(limits, "active", lambda *_: {})
    monkeypatch.setattr(subscriptions, "family_reading", lambda *_: {"windows": [WINDOW]})
    named: dict[str, Any] = {"owner_ref": owner, "keys": [], "family": "openai", "model": ASTRA, "now": NOW}
    assert review2_fallback.quota_used_up(object(), **named)  # type: ignore[arg-type]
    monkeypatch.setattr(subscriptions, "family_reading", lambda *_: None)
    assert not review2_fallback.quota_used_up(object(), **named)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("org_record", "own", "key", "used_up", "expected"),
    [
        # the organization's subscription first, then the owner's own one, as the access walk takes them
        (True, False, False, set(), ("subscription", None)),
        (True, True, False, {"org"}, ("subscription", None)),  # a free own subscription keeps the preferred model
        (True, False, False, {"org"}, (None, "quota")),
        (True, True, False, {"org", "owner"}, (None, "quota")),
        (False, True, False, {"owner"}, (None, "quota")),
        (True, False, True, {"org"}, ("api_key", None)),  # every subscription used up: the owner's API key serves
        (False, False, True, set(), ("api_key", None)),
        (False, False, False, set(), (None, "credential")),
    ],
)
def test_the_reviewers_access_follows_the_access_walk(  # noqa: PLR0917 - the parameters of the cases
    monkeypatch: pytest.MonkeyPatch,
    org_record: bool,
    own: bool,
    key: bool,
    used_up: set[str],
    expected: tuple[str | None, str | None],
) -> None:
    """Review 2 of #2218: `review_child._access` falls back for `quota` only when no subscription of the family the
    access walk would take (`access._program_order`: the organization's, then the owner's own) is free and the owner
    holds no API key of it; a free own subscription keeps the preferred model."""
    from agent_hub.models import access, limits  # noqa: PLC0415

    org, owner, record = UUID(int=11), UUID(int=12), UUID(int=13)
    seen: list[Any] = []

    def quota_used_up(connection: Any, **named: Any) -> bool:
        seen.append((named["owner_ref"], named["keys"]))
        return ("org" if named["owner_ref"] == org else "owner") in used_up

    def has_record(connection: Any, holder: UUID, kind: str) -> bool:
        return (kind == "openai_subscription" and own) or (kind == "openai_api_key" and key)

    monkeypatch.setattr(review2_fallback, "quota_used_up", quota_used_up)
    monkeypatch.setattr(access, "org_record", lambda *_: record if org_record else None)
    monkeypatch.setattr(access, "has_record", has_record)
    found, reason = review_child._access(object(), CODEX, owner=owner, org=org, model=ASTRA, now=NOW)  # type: ignore[arg-type]
    assert (None if found is None else found.kind, reason) == expected
    if org_record:
        assert seen[0] == (org, [str(record), limits.own_key(org, "openai")])
    without_now, _reason = review_child._access(object(), CODEX, owner=owner, org=org, model=ASTRA, now=None)  # type: ignore[arg-type]
    assert without_now is None or without_now.kind in ("subscription", "api_key")


class _Rows:
    """A connection whose every statement answers `row`; the statements it was asked."""

    def __init__(self, row: Any) -> None:
        self.row = row
        self.asked: list[Any] = []

    def execute(self, *args: Any) -> Any:
        self.asked.append(args)
        return self

    def fetchone(self) -> Any:
        return self.row

    def fetchall(self) -> list[Any]:
        return [] if self.row is None else [self.row]


def test_the_reads_of_no_task_or_pull_request_run_no_statement() -> None:
    """Review 2 of #2218: `of_tasks`, `models_of_pulls` and `for_pulls` of nothing answer nothing, without a
    statement."""
    rows = _Rows(None)
    assert review2_fallback.of_tasks(rows, []) == {}  # type: ignore[arg-type]
    assert review2_fallback.models_of_pulls(rows, []) == {}  # type: ignore[arg-type]
    assert review2_fallback.for_pulls(rows, []) == frozenset()  # type: ignore[arg-type]
    assert rows.asked == []


def test_the_operation_of_a_refused_child() -> None:
    """`child_retry._operation_of`: the `subagent.request` the refused child was created for; None for a session that is
    gone or was created for none."""
    from agent_hub.sessions import child_retry  # noqa: PLC0415

    session, operation = UUID(int=21), UUID(int=22)
    assert child_retry._operation_of(_Rows(None), session) is None  # type: ignore[arg-type]
    assert child_retry._operation_of(_Rows((None,)), session) is None  # type: ignore[arg-type]
    assert child_retry._operation_of(_Rows((str(operation),)), session) == operation  # type: ignore[arg-type]


def test_a_preferred_model_of_no_base_has_no_program() -> None:
    assert review_child.preferred_of(ASTRA) == (CODEX, FABLE)
    assert review_child.preferred_program(ASTRA) == CODEX
    assert review_child.preferred_of(FABLE) is None
