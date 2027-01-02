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

from agent_hub.agents import acceptance, combinations, review2_fallback, review_child
from agent_hub.automerge.rules import draft_hold, guard, guard_reviews, policy
from agent_hub.coordinator import carry, writes
from agent_hub.coordinator import store as coordinator_store
from agent_hub.device.features import OWN_RECORDS, PROGRAM_PERSONAL, PROGRAM_RECORDS
from agent_hub.openpulls import store as openpulls_store
from agent_hub.pulls import store as pulls_store
from agent_hub.subscription_kinds import BY_KIND
from tests.platform.kind_cases import each_kind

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
WINDOW = {"window": "five_hour", "used_percent": 100, "resets_at": "2026-12-23T05:00:00.000Z"}


def test_a_subscription_used_up_by_its_newest_reading_is_too_little_quota(monkeypatch: pytest.MonkeyPatch) -> None:
    """`review2_fallback.quota_used_up` holds an own subscription used up by its newest reading as the access decision
    does (`quotas.subscription_state`); without a reading and without a limit it is not used up. A limit of the
    subscription's state counts before any reading, a refused model only for the model asked."""
    from agent_hub.models import limits  # noqa: PLC0415
    from agent_hub.subscriptions import store as subscriptions  # noqa: PLC0415

    readings: list[Any] = [{"windows": [WINDOW]}]
    monkeypatch.setattr(subscriptions, "family_reading", lambda *_: readings[0])

    def used_up(*held: Any) -> bool:
        return review2_fallback.quota_used_up(
            object(),  # type: ignore[arg-type]
            owner=UUID(int=12),
            held=held,
            family="openai",
            model=ASTRA,
            now=NOW,
        )

    assert used_up()
    readings[0] = None
    assert not used_up()
    for kind in limits.STATE_KINDS:
        assert used_up(SimpleNamespace(kind=kind, model=None))
    assert used_up(SimpleNamespace(kind=limits.REFUSED_MODEL, model=ASTRA))
    assert not used_up(SimpleNamespace(kind=limits.REFUSED_MODEL, model=FABLE))


@pytest.mark.parametrize(
    ("holds", "used_up", "crosses", "refusal", "expected"),
    [
        # the owner's own subscription first, then the organization's, then the API key, as the access walk takes them
        ("own org", "", False, None, ("subscription", None, "own")),
        ("org", "", False, None, ("subscription", None, "org")),
        # a used-up own one leaves the organization's only to an owner who may cross
        ("own org", "own", True, None, ("subscription", None, "org")),
        ("own org", "own", False, None, (None, "quota", None)),
        ("own org key", "own", False, None, ("api_key", None, None)),
        # a further one of the own sessions, with or without a marked one, serves and bars like it
        ("further org", "", False, None, ("subscription", None, "further")),
        ("own further org", "own", False, None, ("subscription", None, "further")),
        ("own further org", "", False, "token", ("subscription", None, "further")),
        ("further org", "further", False, None, (None, "quota", None)),
        ("own further org", "further", False, "blocked", (None, "quota", None)),
        ("further org", "further", True, None, ("subscription", None, "org")),
        # one its provider refused or that needs a login bars nothing
        ("own org", "", False, "blocked", ("subscription", None, "org")),
        ("own org", "", False, "token", ("subscription", None, "org")),
        ("own", "", False, "blocked", (None, "quota", None)),
        ("own", "", False, "token", (None, "credential", None)),
        ("org", "org", False, None, (None, "quota", None)),
        ("own org", "own org", True, None, (None, "quota", None)),
        ("own", "own", False, None, (None, "quota", None)),
        ("org key", "org", False, None, ("api_key", None, None)),  # every subscription used up: the API key serves
        ("key", "", False, None, ("api_key", None, None)),
        ("", "", False, None, (None, "credential", None)),
    ],
)
def test_the_reviewers_access_follows_the_access_walk(  # noqa: PLR0917 - the parameters of the cases
    monkeypatch: pytest.MonkeyPatch,
    holds: str,
    used_up: str,
    crosses: bool,
    refusal: str | None,
    expected: tuple[str | None, str | None, str | None],
) -> None:
    """`review_child._access` judges the accesses in the order of the walk of both programs (`access.walk`): the owner's
    own subscription, the organization's where the crossing rules allow it, the owner's API key. It falls back for
    `quota` only when a subscription is there that could serve later, for `credential` when none is."""
    from agent_hub.models import access, limits  # noqa: PLC0415
    from agent_hub.subscriptions import opening, shared, verdict  # noqa: PLC0415

    org, owner, record, task = UUID(int=11), UUID(int=12), UUID(int=13), UUID(int=14)
    mine = [shared.Release(UUID(int=15), owner, "openai_subscription", (str(owner),), ())]
    asked: list[Any] = []

    def judged(_connection: Any, records: Any, primary: Any, key: str, **_named: Any) -> tuple[set[UUID], bool]:
        if records == [item.id for item in mine]:
            return (set(), True) if "further" in used_up.split() else (set(records), False)
        asked.append((records, primary, key))
        return (set(), True) if "org" in used_up.split() else (set(records), False)

    def has_record(_connection: Any, holder: UUID, kind: str) -> bool:
        assert holder == owner
        return ("own" if kind == "openai_subscription" else "key") in holds.split()

    def may_cross(_connection: Any, who: UUID, where: UUID) -> bool:
        assert (who, where) == (owner, task)
        return crosses

    monkeypatch.setattr(limits, "active", lambda *_: {})
    monkeypatch.setattr(shared, "org_further", lambda *_: ())
    _opening(monkeypatch)  # no device opens a further or a released record
    monkeypatch.setattr(review_child, "_platform", lambda _connection: None)  # and nothing is released
    # the own login is no duplicate, and the one device opens every record
    monkeypatch.setattr(opening, "yields_in", lambda *_, **_switch: opening.Yields())
    device = frozenset({"device"})
    monkeypatch.setattr(opening, "of_org", lambda *_: [opening.Machine("device", frozenset(), False)])
    monkeypatch.setattr(opening, "reach", lambda *_: opening.Reach(device, device))
    everywhere = {org: {record: verdict.ANYWHERE}} if "org" in holds.split() else {org: {}}
    monkeypatch.setattr(review_child, "_verified", lambda *_: everywhere)
    monkeypatch.setattr(review2_fallback, "judged", judged)
    monkeypatch.setattr(review2_fallback, "quota_used_up", lambda *_, **_named: "own" in used_up.split())
    monkeypatch.setattr(access, "org_record", lambda *_: record if "org" in holds.split() else None)
    monkeypatch.setattr(access, "has_record", has_record)
    monkeypatch.setattr(access, "own_refusal", lambda *_: refusal)
    monkeypatch.setattr(access, "crosses", may_cross)
    monkeypatch.setattr(access, "own_serving", lambda *_, **_named: mine if "further" in holds.split() else [])
    monkeypatch.setattr(shared, "takes_own", lambda _connection, devices: set(devices))
    monkeypatch.setattr(review_child, "_platform", lambda _connection: None)

    def found(now: datetime | None) -> tuple[Any, str | None]:
        return review_child._access(object(), CODEX, task=task, owner=owner, org=org, model=ASTRA, now=now)  # type: ignore[arg-type]

    kind, reason, served = expected
    combination, why = found(NOW)
    assert (None if combination is None else combination.kind, why) == (kind, reason)
    assert (None if combination is None else combination.needs) == (OWN_RECORDS if served == "further" else None)
    if served in ("own", "further"):
        assert asked == []
    elif served == "org":
        assert asked == [([record], record, limits.own_key(org, "openai"))]
    # without a clock no limit is judged: the first record that is there
    combination, why = found(None)
    first = next((name for name in ("own", "org", "key") if name in holds.split()), None)
    kinds = {"own": "subscription", "org": "subscription", "key": "api_key", None: None}
    assert (None if combination is None else combination.kind, why) == (
        kinds[first],
        "credential" if first is None else None,
    )


@each_kind()
@pytest.mark.parametrize(
    ("there", "elsewhere", "kinds", "devices"),
    [
        (True, True, (True, False), {"platform", "other"}),
        (False, True, (True, False), {"other"}),
        (True, False, (True, False), {"platform"}),
        (False, False, (True, False), None),
        # one that verifies on no device the organization has, whatever program it runs, serves no reviewer
        (False, True, (True,), None),
        (True, False, (False,), None),
        # without any device it is judged as on one that is no platform device, and no device takes the reviewer
        (False, True, (), None),
    ],
)
def test_the_reviewer_goes_to_a_device_whose_verdict_verifies_the_record(  # noqa: PLR0917 - the cases
    monkeypatch: pytest.MonkeyPatch,
    there: bool,
    elsewhere: bool,
    kinds: tuple[bool, ...],
    devices: set[str] | None,
    subscription_kind: str,
) -> None:
    """The walk judges a platform device with the verified platform state and every other one without it. The
    subscriptions of either program are judged before the reviewer exists, so for each kind of the organization's
    devices. Red before: with the platform state alone, so a record that verifies on the organization's own devices led
    to the fallback. A reviewer of the first program asks for its subscription alone (`review_child.opened`)."""
    from agent_hub.models import access  # noqa: PLC0415
    from agent_hub.subscriptions import opening, shared, verdict  # noqa: PLC0415

    org, owner, record = UUID(int=11), UUID(int=12), UUID(int=13)
    state = SimpleNamespace(operator_subscribed=lambda _org: False)
    names = {True: "platform", False: "other"}

    def judged(_connection: Any, records: Any, platform: Any, *, kinds: Any) -> dict[UUID, str]:
        assert kinds == (subscription_kind,)
        found = verdict.VERIFIED if (elsewhere if platform is None else there) else verdict.UNVERIFIABLE
        return {asked: found for asked, _owner in records}

    machines = [opening.Machine(names[kind], frozenset(), kind) for kind in kinds]
    monkeypatch.setattr(review_child, "_platform", lambda _connection: state)
    monkeypatch.setattr(verdict, "of_records", judged)
    monkeypatch.setattr(shared, "org_further", lambda *_: ())
    _opening(monkeypatch)
    monkeypatch.setattr(opening, "of_org", lambda *_: machines)
    monkeypatch.setattr(opening, "owners_by_device", lambda _c, asked, owners: {key: set(owners) for key in asked})
    monkeypatch.setattr(access, "org_record", lambda *_: record)
    monkeypatch.setattr(access, "has_record", lambda *_: False)
    monkeypatch.setattr(shared, "released_in", lambda *_, **_named: [])  # no person released one
    program = BY_KIND[subscription_kind].program
    first = program == combinations.CLAUDE_CODE
    connection: Any = object()
    found, why = review_child._access(
        connection,
        program,
        task=UUID(int=14),
        owner=owner,
        org=org,
        model=FABLE if first else ASTRA,
        now=None,
        only=combinations.SUBSCRIPTION if first else None,
    )
    if devices is None:
        assert (found, why) == (None, "credential" if kinds else "no_device")
        return
    assert found is not None
    assert (found.program, found.kind, why) == (program, "subscription", None)
    assert found.devices == frozenset(devices)


@each_kind()
@pytest.mark.parametrize("subscribed", [True, False])
@pytest.mark.parametrize("verified", [True, False])
@pytest.mark.parametrize(
    ("devices", "opens"),
    [
        # no platform device is assigned: no device at all, one that opens a person's records and one that does not
        ((), False),
        ((False,), True),
        ((False,), False),
        # a platform device that does not open them, and one that does
        ((True,), False),
        ((False, True), True),
    ],
)
def test_a_reviewer_the_pool_alone_could_serve_learns_that_a_device_is_missing(  # noqa: PLR0917 - the cases
    monkeypatch: pytest.MonkeyPatch,
    devices: tuple[bool, ...],
    opens: bool,
    verified: bool,
    subscribed: bool,
    subscription_kind: str,
) -> None:
    """The operator's pool reaches a platform device alone. Without one that takes the record the answer is `no_device`
    and not `credential`, which says that nobody holds a record; the placement never gets another device for it."""
    from agent_hub.models import access  # noqa: PLC0415
    from agent_hub.subscriptions import opening, shared, verdict  # noqa: PLC0415

    org, owner, person, record = UUID(int=11), UUID(int=12), UUID(int=17), UUID(int=13)
    program = BY_KIND[subscription_kind].program
    first = program == combinations.CLAUDE_CODE
    feature = None if first else PROGRAM_PERSONAL
    opens = opens or first  # every device opens the first program's records
    names = {True: "platform", False: "other"}
    features = frozenset({PROGRAM_PERSONAL} if opens else ())
    machines = [opening.Machine(names[kind], features, kind) for kind in devices]
    release = shared.Release(record, person, subscription_kind, (), (str(org),))
    state = SimpleNamespace(operator_subscribed=lambda _org: subscribed)

    def judged(_connection: Any, records: Any, platform: Any, *, kinds: Any) -> dict[UUID, str]:
        assert (kinds, records) == ((subscription_kind,), [(record, person)] if platform is not None else [])
        answer = verdict.VERIFIED if verified else verdict.UNVERIFIABLE
        return {asked: answer for asked, _owner in records}

    announced: list[Any] = [(feature, on_platform, org) for on_platform in {False, *devices} if devices and opens]
    _opening(monkeypatch, *announced)
    monkeypatch.setattr(review_child, "_platform", lambda _connection: state)
    monkeypatch.setattr(verdict, "of_records", judged)
    monkeypatch.setattr(shared, "org_further", lambda *_: ())
    monkeypatch.setattr(opening, "of_org", lambda *_: machines)
    monkeypatch.setattr(opening, "owners_by_device", lambda _c, asked, owners: {key: set(owners) for key in asked})
    monkeypatch.setattr(access, "org_record", lambda *_: None)
    monkeypatch.setattr(access, "has_record", lambda *_: False)
    monkeypatch.setattr(shared, "released_in", lambda *_, **_named: [release] if subscribed else [])
    connection: Any = object()
    found, why = review_child._access(
        connection,
        program,
        task=UUID(int=14),
        owner=owner,
        org=org,
        model=FABLE if first else ASTRA,
        now=None,
        only=combinations.SUBSCRIPTION if first else None,
    )
    if not (subscribed and verified):
        assert (found, why) == (None, "credential")
    elif opens and True in devices:
        assert found is not None
        assert (found.program, found.devices, why) == (program, frozenset({"platform"}), None)
    else:
        assert (found, why) == (None, "no_device")


@each_kind()
@pytest.mark.parametrize("released", ["to the organization", "through the pool"])
@pytest.mark.parametrize("works", [True, False])
def test_a_login_that_works_only_where_the_program_does_not_run_is_no_missing_login(
    monkeypatch: pytest.MonkeyPatch, subscription_kind: str, *, released: str, works: bool
) -> None:
    """The organization's platform device lacks the second program's runtime and its other device has it, while the only
    login verifies on a platform device alone: the login is there and no device takes the reviewer (`no_device`), never
    `credential`, which is the reason of a login that verifies nowhere. Every device runs the first program, so its
    reviewer goes to the platform device. Red before: the login was judged only for the kinds of devices that run the
    program."""
    from agent_hub.models import access  # noqa: PLC0415
    from agent_hub.subscriptions import opening, shared, verdict  # noqa: PLC0415

    org, holder, record, state = UUID(ORG), UUID(int=15), UUID(int=13), object()
    pooled = released == "through the pool"
    lent = [shared.Release(record, holder, subscription_kind, (), (ORG,))] if pooled else []
    program = BY_KIND[subscription_kind].program
    first = subscription_kind in shared.walk_kinds()
    other = opening.Machine("other", frozenset({PROGRAM_PERSONAL}), False)
    platform = opening.Machine("platform", frozenset({PROGRAM_PERSONAL}), True)

    def of_org(_connection: Any, _org: Any, family: str | None) -> list[opening.Machine]:
        return [other, platform] if family is None else [other]

    def judged(_connection: Any, records: Any, given: Any, **_kinds: Any) -> dict[UUID, str]:
        found = verdict.VERIFIED if works and given is not None else verdict.UNVERIFIABLE
        return {asked: found for asked, _owner in records}

    monkeypatch.setattr(review_child, "_platform", lambda _connection: state)
    monkeypatch.setattr(verdict, "of_records", judged)
    monkeypatch.setattr(shared, "takes_further", lambda *_: True)  # both devices announced what a released one needs
    monkeypatch.setattr(shared, "org_further", lambda *_: ())
    monkeypatch.setattr(shared, "lent", lambda *_args, **_options: lent)
    monkeypatch.setattr(shared, "released_in", lambda *_args, **_options: lent)
    monkeypatch.setattr(shared, "startable", lambda _connection, _org, releases: list(releases))
    monkeypatch.setattr(opening, "of_org", of_org)
    monkeypatch.setattr(opening, "owners_by_device", lambda _c, asked, owners: {key: set(owners) for key in asked})
    monkeypatch.setattr(access, "org_record", lambda *_: None if pooled else record)
    monkeypatch.setattr(access, "has_record", lambda *_: False)
    connection: Any = object()
    found, why = review_child._access(
        connection, program, task=UUID(int=14), owner=UUID(int=12), org=org, model=None, now=None
    )
    if works and first:
        assert found is not None
        assert (found.devices, why) == (frozenset({"platform"}), None)
    else:
        assert (found, why) == (None, "no_device" if works else "credential")


@each_kind()
def test_a_record_of_the_pool_alone_is_judged_with_the_platform_state_only(
    monkeypatch: pytest.MonkeyPatch, subscription_kind: str
) -> None:
    """The operator's pool reaches a platform device alone, so without the platform state such a record is not asked."""
    from agent_hub.subscriptions import verdict  # noqa: PLC0415

    owner, named, pooled = UUID(int=12), UUID(int=15), UUID(int=16)
    asked: list[tuple[bool, list[UUID]]] = []

    def judged(_connection: Any, records: Any, platform: Any, *, kinds: Any) -> dict[UUID, str]:
        assert kinds == (subscription_kind,)
        asked.append((platform is not None, [record for record, _owner in records]))
        return {record: verdict.VERIFIED for record, _owner in records}

    monkeypatch.setattr(review_child, "_platform", lambda _connection: object())
    monkeypatch.setattr(verdict, "of_records", judged)
    both: Any = (None, {owner: [named, pooled]}, subscription_kind, lambda: {True, False}, {pooled})
    assert review_child._verified(*both) == {
        owner: {named: verdict.ANYWHERE, pooled: verdict.Where(there=True, elsewhere=False)}
    }
    assert asked == [(True, [named, pooled]), (False, [named])]
    nothing: Any = (None, {owner: []}, subscription_kind, lambda: {True, False})
    assert review_child._verified(*nothing) == {owner: {}}
    assert len(asked) == 2


ORG, OTHER_ORG = str(UUID(int=8)), str(UUID(int=9))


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
    assert review_child.preferred_models() == {ASTRA: (CODEX, FABLE)}


# -- ADR-1882 second amendment of 2026-12-23: a task that cannot start the preferred model ---------------------------


def test_the_live_read_asks_for_the_records_of_the_reviewers_access_walk() -> None:
    """The reason `credential` of `review_child._access`, read live: the organization's record of the family's
    subscription, the owner's own record of its subscription or API key."""
    assert review_child.record_kinds(CODEX) == ("openai_subscription", ("openai_subscription", "openai_api_key"))


def test_no_task_no_pull_request_and_no_preferred_model_in_effect_read_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    rows = _Rows(None)
    assert review2_fallback.task_models(rows, []) == {}  # type: ignore[arg-type]
    assert review2_fallback.unstartable_pulls(rows, []) == {}  # type: ignore[arg-type]
    assert review2_fallback.models_of_tasks(rows, []) == {}  # type: ignore[arg-type]
    assert rows.asked == []
    # the release does not accept the program: the base's model is the decision of every pull request anyway
    monkeypatch.setattr(acceptance, "accepted", lambda program: False)
    assert review2_fallback.task_models(rows, [UUID(int=1)]) == {}  # type: ignore[arg-type]
    assert review2_fallback.unstartable_pulls(rows, [(REPO_ID, 7)]) == {}  # type: ignore[arg-type]
    assert rows.asked == []


def _opening(
    monkeypatch: pytest.MonkeyPatch, *opened: tuple[str | None, bool, str], own: str | None = None
) -> list[Any]:
    """The organizations with a device that opens the records of a feature, as `(feature, platform, organization)`, and
    the one, `own`, whose device takes the records of the own sessions; the questions asked."""
    from agent_hub.subscriptions import shared  # noqa: PLC0415

    asked: list[Any] = []

    def taking(
        _connection: Any,
        orgs: Any,
        feature: str | None = PROGRAM_RECORDS,
        *,
        platform: bool = False,
        elsewhere: bool = False,
        wg: Any = None,
    ) -> set[str]:
        assert wg is None  # a review asks for the organization's devices, never for those of one workgroup
        assert not (elsewhere and orgs)  # no record of these cases verifies on one kind of device alone
        if orgs:
            asked.append((feature, platform, set(orgs)))
        return {org for name, on_platform, org in opened if (name, on_platform) == (feature, platform)} & set(orgs)

    def taking_own(_connection: Any, orgs: Any) -> set[str]:
        if orgs:
            asked.append((OWN_RECORDS, set(orgs)))
        return {org for org in orgs if org == own}

    monkeypatch.setattr(shared, "taking_further", taking)
    monkeypatch.setattr(shared, "taking_own", taking_own)
    return asked


def test_the_live_read_names_the_base_model_for_a_task_and_a_pull_request_without_access(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _opening(monkeypatch)
    task = UUID(int=5)
    kinds = {"org_kind": "openai_subscription", "owner_kinds": ["openai_subscription", "openai_api_key"]}
    rows = _Rows((str(task), ORG, False, False))
    assert review2_fallback.task_models(rows, [task, task]) == {str(task): {ASTRA: FABLE}}  # type: ignore[arg-type]
    assert rows.asked == [(review2_fallback.NO_ACCESS_OF_TASKS, {"tasks": [str(task)], **kinds})]
    pulls = _Rows((str(REPO_ID), 7, ORG, False, False))
    assert review2_fallback.unstartable_pulls(pulls, [(REPO_ID, 7)]) == {(REPO_ID, 7): FABLE}  # type: ignore[arg-type]
    assert pulls.asked == [(review2_fallback.NO_ACCESS_OF_PULLS, {"repos": [REPO_ID], "numbers": [7], **kinds})]


def test_a_further_record_alone_serves_only_while_a_device_of_the_organization_opens_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """ADR-1882, several subscriptions per organization: a task whose organization holds further records alone cannot
    start the preferred model while none of its devices opens one, as `review_child._access` decides; the devices are
    asked once for all such organizations, and never without one."""
    rows: Any = [("a", ORG, True, False), ("b", ORG, True, False), ("c", OTHER_ORG, True, False)]
    asked = _opening(monkeypatch)
    assert review2_fallback._unstartable(None, rows, CODEX) == ["a", "b", "c"]  # type: ignore[arg-type]
    both = {ORG, OTHER_ORG}
    assert asked == [(PROGRAM_RECORDS, False, both), (PROGRAM_PERSONAL, False, both)]
    asked = _opening(monkeypatch, (PROGRAM_RECORDS, False, ORG))
    assert review2_fallback._unstartable(None, rows, CODEX) == ["c"]  # type: ignore[arg-type]
    assert asked == [(PROGRAM_RECORDS, False, both), (PROGRAM_PERSONAL, False, {OTHER_ORG})]
    assert review2_fallback._unstartable(None, [], CODEX) == []  # type: ignore[arg-type]
    assert len(asked) == 2


def test_a_record_of_the_owners_own_sessions_serves_only_while_a_device_of_the_organization_takes_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """ADR-1882, "Built: the own sessions as a use": it serves its owner's tasks alone, never another one of the same
    organization, and no more devices are asked for those it serves."""
    rows: Any = [("mine", ORG, False, True), ("theirs", ORG, False, False), ("away", OTHER_ORG, False, True)]
    asked = _opening(monkeypatch, own=ORG)
    assert review2_fallback._unstartable(None, rows, CODEX) == ["theirs", "away"]  # type: ignore[arg-type]
    both = {ORG, OTHER_ORG}
    assert asked == [(OWN_RECORDS, both), (PROGRAM_PERSONAL, False, both)]
    asked = _opening(monkeypatch, own=ORG)
    assert review2_fallback._unstartable(None, rows[:1], CODEX) == []  # type: ignore[arg-type]
    assert asked == [(OWN_RECORDS, {ORG})]


@pytest.mark.parametrize("verified", [True, False])
@pytest.mark.parametrize(
    ("named", "pooled", "opened", "starts"),
    [
        ((ORG,), (), ((PROGRAM_PERSONAL, False, ORG),), True),
        ((ORG,), (), ((PROGRAM_RECORDS, False, ORG),), False),
        ((), (ORG,), ((PROGRAM_PERSONAL, False, ORG),), False),
        ((), (ORG,), ((PROGRAM_PERSONAL, False, ORG), (PROGRAM_PERSONAL, True, ORG)), True),
    ],
)
def test_a_released_record_starts_the_preferred_model_as_the_reviewers_request_counts_it(  # noqa: PLR0917 - the cases
    monkeypatch: pytest.MonkeyPatch,
    verified: bool,
    named: tuple[str, ...],
    pooled: tuple[str, ...],
    opened: tuple[tuple[str | None, bool, str], ...],
    starts: bool,
) -> None:
    """A record a person released for the organization counts while a device of it opens the released ones - of the
    operator's pool alone a platform device - and the hub's verdict verifies it, as in `review_child._access`."""
    from agent_hub.subscriptions import shared, verdict  # noqa: PLC0415

    release = shared.Release(UUID(int=8), UUID(int=9), "openai_subscription", named, pooled)
    judged = verdict.VERIFIED if verified else verdict.UNVERIFIABLE
    monkeypatch.setattr(review_child, "_platform", lambda _connection: object())
    monkeypatch.setattr(shared, "lent", lambda *_args, **_options: [release])
    monkeypatch.setattr(verdict, "of_records", lambda *_args, **_kinds: {release.id: judged})
    _opening(monkeypatch, *opened)
    rows = [("a", ORG, False, False), ("b", OTHER_ORG, False, False)]
    left = review2_fallback._unstartable(None, rows, CODEX)  # type: ignore[arg-type]
    assert left == (["b"] if starts and verified else ["a", "b"])


@pytest.mark.parametrize("there", [True, False])
@pytest.mark.parametrize("on_platform", [True, False])
def test_a_released_record_starts_the_preferred_model_on_a_device_whose_verdict_verifies_it(
    monkeypatch: pytest.MonkeyPatch, *, there: bool, on_platform: bool
) -> None:
    """A record that verifies with the platform state counts for a platform device alone, one that verifies only without
    it for every other device (`verdict.where`), as in `review_child._access`."""
    from agent_hub.subscriptions import shared, verdict  # noqa: PLC0415

    release = shared.Release(UUID(int=8), UUID(int=9), "openai_subscription", (ORG,), ())

    def judged(_connection: Any, records: Any, platform: Any, **_kinds: Any) -> dict[UUID, str]:
        found = verdict.VERIFIED if (platform is not None) is there else verdict.UNVERIFIABLE
        return {record: found for record, _owner in records}

    def taking(
        _connection: Any,
        orgs: Any,
        feature: str = PROGRAM_RECORDS,
        *,
        platform: bool = False,
        elsewhere: bool = False,
    ) -> set[str]:
        assert feature == PROGRAM_PERSONAL or not orgs
        return set() if (platform and not on_platform) or (elsewhere and on_platform) else set(orgs)

    monkeypatch.setattr(review_child, "_platform", lambda _connection: object())
    monkeypatch.setattr(shared, "lent", lambda *_args, **_options: [release])
    monkeypatch.setattr(verdict, "of_records", judged)
    monkeypatch.setattr(shared, "taking_further", taking)
    left = review2_fallback._unstartable(None, [("a", ORG, False, False)], CODEX)  # type: ignore[arg-type]
    assert left == ([] if there is on_platform else ["a"])


def test_the_device_state_reads_the_fallbacks_and_the_live_read_in_one_statement(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`of_tasks_and_models` (ADR-1191: the device state runs no statement more for the live read): one statement with
    a column per preferred model in effect; without one in effect, the statement of the fallbacks alone."""
    _opening(monkeypatch)
    task, other = UUID(int=5), UUID(int=6)
    at = datetime(2026, 12, 23, tzinfo=UTC)
    kinds = {"org_kind_0": "openai_subscription", "owner_kinds_0": ["openai_subscription", "openai_api_key"]}

    class _Both(_Rows):
        def fetchall(self) -> list[Any]:
            return [
                (str(task), None, None, None, None, ORG, [False, False]),
                (str(other), "quota", FABLE, ASTRA, at, ORG, None),
            ]

    rows = _Both(None)
    found = review2_fallback.of_tasks_and_models(rows, [other, task, task])  # type: ignore[arg-type]
    fallback = {"reason": "quota", "model": FABLE, "preferred": ASTRA, "at": at.isoformat()}
    assert found == ({str(other): fallback}, {str(task): {ASTRA: FABLE}})
    [(statement, params)] = rows.asked
    assert statement.startswith(
        "SELECT t.id::text, f.reason, f.model, f.preferred, f.created_at, t.org_id::text, CASE WHEN co0.found IS NULL"
    )
    assert "%(org_kind_0)s" in statement
    assert "%(owner_kinds_0)s" in statement
    assert params == {"tasks": sorted([str(task), str(other)]), **kinds}
    assert review2_fallback.of_tasks_and_models(rows, []) == ({}, {})  # type: ignore[arg-type]
    assert len(rows.asked) == 1
    monkeypatch.setattr(acceptance, "accepted", lambda program: False)
    plain = _Rows(None)
    assert review2_fallback.of_tasks_and_models(plain, [task]) == ({}, {})  # type: ignore[arg-type]
    assert plain.asked == [(review2_fallback.OF_TASKS, ([str(task)],))]


def test_a_model_that_comes_into_effect_during_the_read_changes_nothing_of_it(monkeypatch: pytest.MonkeyPatch) -> None:
    """`of_tasks_and_models` decides once which preferred models are in effect: the statement holds the flags of exactly
    those, also when a further one comes into effect right after."""
    _opening(monkeypatch)
    task, one = UUID(int=5), (ASTRA, CODEX, FABLE)
    answers = iter([[one], [one, ("a-later-model", CODEX, FABLE)]])
    monkeypatch.setattr(review2_fallback, "_in_effect", lambda: next(answers))

    class _Flags(_Rows):
        def fetchall(self) -> list[Any]:
            flags = str(self.asked[-1][0]).count(", CASE WHEN ")
            return [(str(task), None, None, None, None, ORG, *[[False, False]] * flags)]

    found = review2_fallback.of_tasks_and_models(_Flags(None), [task])  # type: ignore[arg-type]
    assert found == ({}, {str(task): {ASTRA: FABLE}})


def test_a_recorded_fallback_names_its_model_before_the_live_read(monkeypatch: pytest.MonkeyPatch) -> None:
    """`models_of_tasks`: the merge obligations of a link without a core pull request count the base's model for a task
    that fell back (its newest recorded model) or cannot start the preferred model."""
    other = "claude-other-1"
    monkeypatch.setattr(review2_fallback, "task_models", lambda _c, _t: {"a": {ASTRA: FABLE}, "b": {ASTRA: FABLE}})
    monkeypatch.setattr(review2_fallback, "of_tasks", lambda _c, _t: {"b": {"model": other}, "c": {"model": FABLE}})
    found = review2_fallback.models_of_tasks(None, ["a", "b", "c", "d"])  # type: ignore[arg-type]
    assert found == {"a": FABLE, "b": other, "c": FABLE}


def test_the_review_2_job_names_the_base_model_for_a_pull_request_whose_task_cannot_start_the_preferred_one(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from dataclasses import replace  # noqa: PLC0415

    from agent_hub.coordinator import machine, texts  # noqa: PLC0415

    monkeypatch.setattr(review2_fallback, "unstartable_pulls", lambda _c, _p: {(REPO_ID, 7): FABLE})
    assert coordinator_store.unstartable_model(None, REPO, BASE, REPO_ID, 7) == FABLE  # type: ignore[arg-type]
    assert coordinator_store.unstartable_model(None, REPO, "staging", REPO_ID, 7) is None  # type: ignore[arg-type]
    # the open-pull guard's due model reads the same (`openpulls.store._unstartable`)
    pull: Any = SimpleNamespace(repo=REPO, base=BASE, repo_id=REPO_ID, number=7)
    assert openpulls_store._unstartable(None, pull) == FABLE  # type: ignore[arg-type]
    staging: Any = SimpleNamespace(repo=REPO, base="staging", repo_id=REPO_ID, number=7)
    assert openpulls_store._unstartable(None, staging) is None  # type: ignore[arg-type]
    monkeypatch.setattr(review2_fallback, "unstartable_pulls", lambda _c, _p: {})
    assert coordinator_store.unstartable_model(None, REPO, BASE, REPO_ID, 7) is None  # type: ignore[arg-type]
    assert openpulls_store._unstartable(None, pull) is None  # type: ignore[arg-type]
    # a policy that does not load names no model apart: the job and the guard name the base's decision
    monkeypatch.setattr(review2_fallback, "unstartable_pulls", lambda _c, _p: {(REPO_ID, 7): FABLE})
    load = policy.load
    _broken(monkeypatch)
    assert coordinator_store.unstartable_model(None, REPO, BASE, REPO_ID, 7) is None  # type: ignore[arg-type]
    assert openpulls_store._unstartable(None, pull) is None  # type: ignore[arg-type]
    monkeypatch.setattr(policy, "load", load)
    at = datetime(2026, 12, 23, tzinfo=UTC)
    order = machine.Order(
        id=UUID(int=1), kind=machine.REVIEW_2, head=HEAD, at=at, run=2, comments=(11,), base=BASE, review2=FABLE
    )
    assert machine.Order.of(order.json()) == order
    assert f'model_id "{FABLE}"' in texts.text(order, REPO, 7)
    plain = replace(order, review2=None)
    assert "review2" not in plain.json()  # a job without it keeps the form of before
    assert machine.Order.of(plain.json()) == plain
    assert f'model_id "{ASTRA}"' in texts.text(plain, REPO, 7)


def test_the_device_names_the_base_model_for_a_task_the_hub_named(monkeypatch: pytest.MonkeyPatch) -> None:
    """`agent_runner.github.review2_decision.for_task`, which `github.get_pull_request` names (`review_rule.
    governed_model`): the base's model for a session of a task the device state names, else the base's decision."""
    from agent_runner.github import review2_decision, review_rule  # noqa: PLC0415

    task, other = str(UUID(int=5)), str(UUID(int=6))
    try:
        review2_decision.take({"review2_models": {BASE: ASTRA}, "review2_task_models": {task: {ASTRA: FABLE}}})
        assert review_rule.governed_model(REPO, BASE, task) == FABLE
        assert review_rule.governed_model(REPO, BASE, other) == ASTRA
        assert review_rule.governed_model(REPO, BASE) == ASTRA
        # the base decides the base's model anyway: nothing to name apart
        review2_decision.take({"review2_models": {BASE: FABLE}, "review2_task_models": {task: {ASTRA: FABLE}}})
        assert review_rule.governed_model(REPO, BASE, task) == FABLE
        # an older hub without the field, or one of another form, names the base's decision
        review2_decision.take({"review2_models": {BASE: ASTRA}})
        assert review_rule.governed_model(REPO, BASE, task) == ASTRA
        review2_decision.take({"review2_models": {BASE: ASTRA}, "review2_task_models": [task]})
        assert review_rule.governed_model(REPO, BASE, task) == ASTRA
        # an entry that names another model than the base's review2_model names nothing apart
        review2_decision.take({"review2_models": {BASE: ASTRA}, "review2_task_models": {task: {ASTRA: "x-1"}}})
        assert review_rule.governed_model(REPO, BASE, task) == ASTRA
        review2_decision.forget()
        assert review_rule.governed_model(REPO, BASE, task) == review_rule.GOVERNED_UNKNOWN
    finally:
        review2_decision.forget()
