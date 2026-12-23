"""U-HUB-mergepolicy (ADR-1688): the merge assessment as the merge executor's assessor - the pinned policy version,
the read of the kept facts of exactly the requested head, fail-closed for every missing or stale fact, the verdicts
that let a person's request and the hub's own requests pass, and its installation at the hub's start.

Red on the old state: the executor's assessor was `policy.Unassessed`, which passed nothing.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any, cast
from uuid import UUID

import pytest

from agent_hub.automerge import review_columns
from agent_hub.automerge.rules import policy as approval
from agent_hub.crypto.encoding import format_time
from agent_hub.features import FINDING_CLASSES, MERGE_CRITERIA_HUB, MERGE_EXECUTOR, RECORDS_DECIDE, Switches
from agent_hub.mergepolicy import engine
from agent_hub.mergepolicy.constraints import KeptCriteria
from agent_hub.mergepolicy.inputs import KEY, config_subset
from agent_hub.merging import policy
from agent_hub.merging.policy import FACTS_PENDING, Pinned
from tests.platform.hub.mergepolicy.corpus import HEAD, NOW, REPOS, feature_facts, release_facts

APP = REPOS[1]
REPO_ID = UUID("01a28a0c-0000-7000-8000-000000000001")


@pytest.fixture(autouse=True)
def fail_closed() -> Iterator[None]:
    policy.configure()
    yield
    policy.configure()


def stored(facts: Any, gate: str | None = None, config: Any = ...) -> dict[str, Any]:
    """The facts as `hub.core_pull_facts.facts` keeps them, with the inputs of the merge assessment."""
    data = dataclasses.asdict(facts)
    for name in ("head_key", "facts_key", "head_sha", "named_checks"):
        data.pop(name)
    data["head_at"] = format_time(facts.head_at)
    data["merge_methods"] = list(facts.merge_methods)
    data[KEY] = {"config": config_subset(APP.config()) if config is ... else config, "release_gate": gate}
    return data


def row(
    facts: Any,
    *,
    origin: str = "api",
    head_ref: str = "feature/x",
    built_head: str = HEAD,
    failure: str | None = None,
    built_at: Any = None,
    open_blockers: int | None = None,
) -> tuple[Any, ...]:
    """A row of `engine._ROW`, or with `open_blockers` one of `engine._ROW_BLOCKERS` (the switch `finding_classes`)."""
    built = NOW - timedelta(minutes=1) if built_at is None else built_at
    count = () if open_blockers is None else (open_blockers,)
    return (origin, "develop", head_ref, HEAD, built_head, facts, True, failure, built, built, None, "ok", None, None,
            REPO_ID, 42, *count)  # fmt: skip


class FakePool:
    def __init__(self, found: tuple[Any, ...] | None) -> None:
        self.found = found
        self.asked: list[tuple[str, Any]] = []

    @contextmanager
    def connection(self) -> Iterator[Any]:
        pool = self

        class Connection:
            def execute(self, sql: str, params: Any) -> Any:
                pool.asked.append((sql, params))
                return SimpleNamespace(fetchone=lambda: pool.found)

        yield Connection()


def request(base: str = "develop", head: str = HEAD) -> Pinned:
    return Pinned("01a28a0c-0000-7000-8000-0000000000aa", APP.name.lower(), 42, base, head, engine.VERSION, 0)


def held(connection: Any, request: Pinned) -> str | None:
    """A check of the workgroup's kept constraints that finds them holding (the tests of the assessment itself)."""
    return None


def assessor(found: tuple[Any, ...] | None) -> engine.HubAssessor:
    return engine.HubAssessor(FakePool(found), lambda: NOW, criteria_on_hub=True, criteria=held)


def test_the_version_is_pinned_and_follows_the_shipped_policy(monkeypatch: pytest.MonkeyPatch) -> None:
    assert engine.VERSION.startswith("mp-")
    assert len(engine.VERSION) == 67  # within the 128 of `hub.merge_request.policy_version`
    assert engine._version() == engine.VERSION
    assert assessor(None).version(None, "dfxswiss/app", "develop") == engine.VERSION
    monkeypatch.setattr(approval, "SHIPPED", {**approval.SHIPPED, "check_name": "other"})
    assert engine._version() != engine.VERSION


def test_a_persons_request_of_a_clean_head_passes_with_the_method() -> None:
    found = assessor(row(stored(feature_facts(APP, change_class="none")))).assess(request())
    assert (found.passes, found.head_sha, found.policy_version, found.method) == (True, HEAD, engine.VERSION, "squash")
    assert found.reasons == ()


def test_the_read_is_one_statement_by_the_requests_key() -> None:
    pool = FakePool(row(stored(feature_facts(APP))))
    engine.HubAssessor(pool, lambda: NOW, criteria_on_hub=True, criteria=held).assess(request())
    assert pool.asked == [(engine._ROW, ("01a28a0c-0000-7000-8000-0000000000aa",))]


def test_the_count_of_open_blockers_is_read_only_with_the_switch() -> None:
    """`inputs_of` hands the count to the assessment only with the switch on; a row without it is `unknown`."""
    off, _origin = engine.inputs_of(row(stored(feature_facts(APP)), open_blockers=3), request(), NOW)
    on, _origin = engine.inputs_of(row(stored(feature_facts(APP)), open_blockers=3), request(), NOW, classes=True)
    short, _origin = engine.inputs_of(row(stored(feature_facts(APP))), request(), NOW, classes=True)
    assert (off.classes, off.open_blockers) == (False, None)
    assert (on.classes, on.open_blockers) == (True, 3)
    assert (short.classes, short.open_blockers) == (True, None)


@pytest.mark.parametrize(
    ("origin", "change_class", "passes", "reason"),
    [
        ("auto_merge", "tests", True, None),
        ("auto_merge", "none", False, "person"),
        ("coordinator", "none", False, "person"),
        ("merge_order", "none", True, None),
    ],
)
def test_the_hubs_own_requests_pass_only_unattended(
    origin: str, change_class: str, passes: bool, reason: str | None
) -> None:
    found = assessor(row(stored(feature_facts(APP, change_class=change_class)), origin=origin)).assess(request())
    assert found.passes is passes
    assert found.reasons == (() if reason is None else (reason,))


def test_a_failing_rule_refuses_with_its_code() -> None:
    found = assessor(row(stored(feature_facts(APP, review2="defects")))).assess(request())
    assert (found.passes, found.method, found.reasons) == (False, None, ("review2",))
    assert found.head_sha == HEAD


@pytest.mark.parametrize("origin", ["auto_merge", "merge_order", "api"])
def test_a_head_agent_ci_s_merge_gate_holds_is_refused(origin: str) -> None:
    """Review 2 of #1938 at ab9f92d: since WP-29a no device's check runs agent CI's merge gate right before a merge;
    the build folds a head the gate holds in a gated repository to `checks` `failure` (`hubfacts.MERGE_GATE`,
    `tests/platform/hub/automerge/test_hubfacts_build.py`), and the executor refuses such a head on every path."""
    facts = feature_facts(APP, change_class="tests", checks="failure")
    found = assessor(row(stored(facts), origin=origin)).assess(request())
    assert (found.passes, found.method, found.reasons) == (False, None, ("checks",))


def test_a_refused_head_names_every_blocker_in_the_order_of_the_stage() -> None:
    """ADR-1822: the reason stays the first failing rule; `blockers` names every rule that fails, so a person who asked
    for the merge sees each one at once. A pass has none."""
    facts = feature_facts(APP, draft=True, review2="defects", checks="failure")
    found = assessor(row(stored(facts))).assess(request())
    assert (found.passes, found.reasons) == (False, ("draft",))
    assert found.blockers[0] == "draft"
    assert {"draft", "review2", "checks"} <= set(found.blockers)
    assert len(found.blockers) == len(set(found.blockers))
    clean = assessor(row(stored(feature_facts(APP, change_class="none")))).assess(request())
    assert (clean.passes, clean.blockers) == (True, ())


def test_the_workgroups_refusal_comes_first_and_the_failing_rules_follow_it() -> None:
    """ADR-1822 on ADR-1316 D-7: a refusal of the workgroup's constraints stays the reason, and the rules of the
    assessment that fail as well follow it in `blockers`."""

    def unmet(connection: Any, asked: Pinned) -> str | None:
        return "checks_not_green"

    pool = FakePool(row(stored(feature_facts(APP, review2="defects"))))
    found = engine.HubAssessor(pool, lambda: NOW, criteria_on_hub=True, criteria=unmet).assess(request())
    assert (found.passes, found.reasons) == (False, ("checks_not_green",))
    assert found.blockers[0] == "checks_not_green"
    assert "review2" in found.blockers[1:]


def test_a_release_needs_its_gate() -> None:
    facts = release_facts(APP)
    passed = assessor(row(stored(facts, "success"), head_ref="staging")).assess(request("main"))
    assert (passed.passes, passed.method) == (True, "merge")
    held = assessor(row(stored(facts, "pending"), head_ref="staging")).assess(request("main"))
    assert (held.passes, held.reasons) == (False, ("release_gate",))
    unread = assessor(row(stored(facts, None), head_ref="staging")).assess(request("main"))
    assert (unread.passes, unread.reasons) == (False, ("release_gate",))


def test_a_release_of_the_hubs_own_path_never_passes() -> None:
    facts = release_facts(APP)
    found = assessor(row(stored(facts, "success"), origin="auto_merge", head_ref="staging")).assess(request("main"))
    assert (found.passes, found.reasons) == (False, ("person",))


@pytest.mark.parametrize(
    "changes",
    [
        {"built_head": "b" * 40},
        {"failure": "moved"},
        {"built_at": NOW - timedelta(hours=1)},
    ],
)
def test_stale_facts_wait_for_the_facts(changes: dict[str, Any]) -> None:
    """Without fresh facts the head is not judged: the executor waits for them (`policy.FACTS_PENDING`, incident of
    2026-12-22) instead of refusing the request."""
    found = assessor(row(stored(feature_facts(APP)), **changes)).assess(request())
    assert found.passes is False
    assert found.reasons == (FACTS_PENDING,)
    assert found.head_sha == ""


def test_stale_facts_wait_also_where_the_workgroups_criteria_found_none_to_judge() -> None:
    """Review 2 of #2043: a workgroup whose kept criteria ask for green checks or approvals refuses stale facts with
    `facts_unread` before the hub's own rules; the request still waits for the facts instead of ending
    `assessment_failed`. Any other refusal of the criteria stays the request's reason, and with fresh facts
    `facts_unread` stays as well."""

    def unread(_connection: Any, _request: Pinned) -> str:
        return "facts_unread"

    def unmet(_connection: Any, _request: Pinned) -> str:
        return "checks_not_green"

    stale = row(stored(feature_facts(APP)), built_at=NOW - timedelta(hours=1))
    for criteria, reasons in ((unread, (FACTS_PENDING,)), (unmet, ("checks_not_green",))):
        found = engine.HubAssessor(FakePool(stale), lambda: NOW, criteria_on_hub=True, criteria=criteria).assess(
            request()
        )
        assert (found.passes, found.reasons) == (False, reasons)
    fresh = row(stored(feature_facts(APP)))
    kept = engine.HubAssessor(FakePool(fresh), lambda: NOW, criteria_on_hub=True, criteria=unread).assess(request())
    assert (kept.passes, kept.reasons) == (False, ("facts_unread",))


def test_facts_without_the_inputs_wait() -> None:
    facts = stored(feature_facts(APP))
    facts.pop(KEY)
    found = assessor(row(facts)).assess(request())
    assert (found.passes, found.reasons) == (False, ("stage",))
    odd = {**stored(feature_facts(APP)), KEY: {"config": "x", "release_gate": 1}}
    assert assessor(row(odd)).assess(request()).reasons == ("stage",)


def test_a_moved_head_never_passes() -> None:
    found = assessor(row(stored(feature_facts(APP)))).assess(request(head="c" * 40))
    assert found.passes is False


def test_an_unknown_request_refuses() -> None:
    found = assessor(None).assess(request())
    assert (found.passes, found.head_sha, found.reasons) == (False, "", ("pull_unknown",))


def test_an_unloaded_policy_holds_a_release(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(approval, "SHIPPED", {"schema": "x"})
    found = assessor(row(stored(release_facts(APP), "success"), head_ref="staging")).assess(request("main"))
    assert (found.passes, found.reasons) == (False, ("release_head",))


def test_inputs_of_names_why_facts_are_missing() -> None:
    inputs, origin = engine.inputs_of(row(None), request(), NOW)
    assert (inputs.facts, inputs.unread, inputs.config, origin) == (None, "not_read_yet", None, "api")
    failed, _origin = engine.inputs_of(row(stored(feature_facts(APP)), failure="moved"), request(), NOW)
    assert failed.unread == "moved"


NO_RECORD = (None, None, None, None)
"""The review columns of a pull request without a review record (`review_columns.COLUMNS`)."""
RECORDED = ("no_defect", True, "no_defect", True)
"""The review columns of a clean Review 1 and Review 2 record of the head."""


@pytest.mark.parametrize("records", [False, True])
def test_with_records_the_executor_takes_the_reviews_of_the_review_columns(records: bool) -> None:
    """Switch `records_decide` (docs/platform/pull-request-records.md, "The record decides"): on, Review 1 and Review 2
    are those of the pull request's review columns, which only review records set, never those the kept facts carry
    from the comments; off, the comments decide as before and the columns are not read."""

    asked: list[str] = []

    def assessed(facts: Any, columns: tuple[Any, ...]) -> policy.Assessment:
        found = (*row(stored(facts)), *columns)
        pool = FakePool(found)
        hub = engine.HubAssessor(pool, lambda: NOW, criteria_on_hub=True, criteria=held, records=records)
        answer = hub.assess(request())
        asked.extend(sql for sql, _params in pool.asked)
        return answer

    commented = feature_facts(APP, change_class="none")  # the facts were built from clean review comments
    uncommented = feature_facts(APP, change_class="none", review1="missing", review2="missing")
    assert assessed(commented, NO_RECORD).passes is not records  # on: a comment without a record counts for nothing
    assert assessed(uncommented, RECORDED).passes is records  # on: the record decides without a comment
    # off: exactly the statement from before the switch; on: the same with the review columns appended
    assert set(asked) == {engine._ROW_RECORDED if records else engine._ROW}


def test_the_switched_statement_appends_the_review_columns_to_the_one_from_before() -> None:
    """Review 2 of #2296, defect 4: the executor's statement of the switch off is the one from before the switch."""
    columns, rest = engine._ROW.split(" FROM ", 1)
    assert "review" not in columns
    assert "open_blockers" not in engine._ROW + engine._ROW_RECORDED
    assert columns + ", " + review_columns.COLUMNS + " FROM " + rest == engine._ROW_RECORDED
    assert engine.row_statement(classes=False, records=False) == engine._ROW
    assert engine.row_statement(classes=False, records=True) == engine._ROW_RECORDED
    assert engine.row_statement(classes=True, records=False) == columns + ", p.open_blockers FROM " + rest
    assert engine.row_statement(classes=True, records=True) == (
        columns + ", p.open_blockers, " + review_columns.COLUMNS + " FROM " + rest
    )


SWITCHED = [(False, False), (False, True), (True, False), (True, True)]
"""Each state of the switches `finding_classes` and `records_decide`: off/off, records only, classes only, both."""


@pytest.mark.parametrize(("classes", "records"), SWITCHED)
def test_each_state_of_the_two_switches_reads_its_statement_and_its_columns(classes: bool, records: bool) -> None:
    """ADR-2294 beside the switch `records_decide`: the executor reads the one statement of the switches' state (both
    off: `engine._ROW`, the one from before both); the review record is the source of Review 1 and Review 2 with
    `records`, an open merge blocker holds the merge with `classes`, also when both are on."""
    # with `records` no comment of a review is read: Review 1 and Review 2 come from the record alone
    unread = feature_facts(APP, change_class="none", review1="missing", review2="missing")
    facts = unread if records else feature_facts(APP, change_class="none")
    reviews = RECORDED if records else ()
    asked: list[str] = []
    for blockers, passes in ((1, not classes), (0, True)):
        pool = FakePool((*row(stored(facts), open_blockers=blockers if classes else None), *reviews))
        hub = engine.HubAssessor(
            pool, lambda: NOW, criteria_on_hub=True, criteria=held, classes=classes, records=records
        )
        found = hub.assess(request())
        assert found.passes is passes
        assert found.reasons == (() if passes else ("merge_blockers",))
        asked.extend(sql for sql, _params in pool.asked)
    assert set(asked) == {engine.row_statement(classes=classes, records=records)}


def test_install_takes_the_switch_records_decide() -> None:
    assert engine.install(context(MERGE_EXECUTOR)) is True
    assert cast(engine.HubAssessor, policy.current()).records is False
    assert engine.install(context(MERGE_EXECUTOR, RECORDS_DECIDE)) is True
    assert cast(engine.HubAssessor, policy.current()).records is True
    engine.uninstall()


@pytest.mark.parametrize(("classes", "records"), SWITCHED)
def test_install_takes_both_switches(classes: bool, records: bool) -> None:
    on = (*((FINDING_CLASSES,) if classes else ()), *((RECORDS_DECIDE,) if records else ()))
    assert engine.install(context(MERGE_EXECUTOR, *on)) is True
    installed = cast(engine.HubAssessor, policy.current())
    assert (installed.classes, installed.records) == (classes, records)
    engine.uninstall()


def context(*features: str) -> Any:
    return SimpleNamespace(config=SimpleNamespace(features=Switches("dev", frozenset(features))), pool=FakePool(None),
                           clock=lambda: NOW)  # fmt: skip


def test_install_puts_the_assessor_in_place_and_keeps_the_writer() -> None:
    writer = policy.Unconfigured()
    policy.configure(writer_=writer)
    assert engine.install(context()) is False
    assert isinstance(policy.current(), policy.Unassessed)
    assert engine.install(context(MERGE_EXECUTOR)) is True
    assert isinstance(policy.current(), engine.HubAssessor)
    assert policy.writer() is writer
    engine.uninstall()
    assert isinstance(policy.current(), policy.Unassessed)
    assert policy.writer() is writer


def test_install_takes_the_switch_finding_classes_from_the_hubs_features() -> None:
    assert engine.install(context(MERGE_EXECUTOR)) is True
    assert cast(engine.HubAssessor, policy.current()).classes is False
    assert engine.install(context(MERGE_EXECUTOR, FINDING_CLASSES)) is True
    assert cast(engine.HubAssessor, policy.current()).classes is True
    engine.uninstall()


def test_without_the_owners_decision_d7_no_request_of_any_stage_passes() -> None:
    """ADR-1316 D-7 (ADR-1660 section 5): the workgroup's merge criteria live with the device; until the owner switched
    `merge_criteria_hub` on, every request fails on `merge_criteria` without a read - a feature, a release and a direct
    one alike - and `install` takes the switch from the hub's features."""
    pool = FakePool(row(stored(feature_facts(APP, change_class="none"))))
    for base in ("develop", "staging", "main"):
        found = engine.HubAssessor(pool, lambda: NOW).assess(request(base))
        assert (found.passes, found.reasons, found.policy_version) == (False, ("merge_criteria",), engine.VERSION)
    assert pool.asked == []
    assert engine.install(context(MERGE_EXECUTOR)) is True
    assert cast(engine.HubAssessor, policy.current()).criteria_on_hub is False
    hub = context(MERGE_EXECUTOR, MERGE_CRITERIA_HUB)
    assert engine.install(hub) is True
    assert cast(engine.HubAssessor, policy.current()).criteria_on_hub is True
    # the hub keeps the workgroups' constraints (ADR-1660 amendment of 2026-12-19): `install` binds its check to the
    # hub's clock, and the hand-over to the executor knows it
    installed = cast(engine.HubAssessor, policy.current()).criteria
    assert isinstance(engine.WORKGROUP_CRITERIA, KeptCriteria)
    assert isinstance(installed, KeptCriteria)
    assert installed is not engine.WORKGROUP_CRITERIA
    assert installed.clock is hub.clock
    assert engine.keeps_criteria() is True
    engine.uninstall()


def test_without_the_kept_check_the_default_refuses_and_nothing_is_handed_over(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The fail-closed default stays: with `WORKGROUP_CRITERIA` set back to `no_kept_criteria`, `keeps_criteria` is
    false and `install` gives the assessor the default as it is."""
    monkeypatch.setattr(engine, "WORKGROUP_CRITERIA", engine.no_kept_criteria)
    assert engine.keeps_criteria() is False
    assert engine.install(context(MERGE_EXECUTOR, MERGE_CRITERIA_HUB)) is True
    assert cast(engine.HubAssessor, policy.current()).criteria is engine.no_kept_criteria
    engine.uninstall()


def test_the_kept_check_without_a_clock_judges_on_the_wall_clock() -> None:
    unbound = KeptCriteria()
    before = datetime.now(UTC)
    assert before <= unbound.now() <= datetime.now(UTC)
    assert unbound.on(lambda: NOW).now() == NOW


def test_install_gives_the_assessor_the_hubs_check_of_the_kept_constraints(monkeypatch: pytest.MonkeyPatch) -> None:
    """`install` takes `WORKGROUP_CRITERIA`; `keeps_criteria` is true only once it is not the default."""
    monkeypatch.setattr(engine, "WORKGROUP_CRITERIA", held)
    assert engine.keeps_criteria() is True
    assert engine.install(context(MERGE_EXECUTOR, MERGE_CRITERIA_HUB)) is True
    assert cast(engine.HubAssessor, policy.current()).criteria is held
    engine.uninstall()


def test_the_hubs_own_conditions_never_stand_for_the_workgroups_constraints() -> None:
    """ADR-1316 D-7 with the switch on: a clean head that every condition of the hub passes still fails on
    `merge_criteria` while the hub keeps no constraints of the workgroup (the default check), and a kept constraint
    that does not hold refuses with its own reason; the check reads in the same connection as the request."""
    clean = row(stored(feature_facts(APP, change_class="none")))
    pool = FakePool(clean)
    found = engine.HubAssessor(pool, lambda: NOW, criteria_on_hub=True).assess(request())
    assert (found.passes, found.head_sha, found.reasons) == (False, "", ("merge_criteria",))
    assert engine.no_kept_criteria(None, request()) == "merge_criteria"
    seen: list[tuple[Any, Pinned]] = []

    def unmet(connection: Any, asked: Pinned) -> str | None:
        seen.append((connection, asked))
        return "merge_criteria_checks_green"

    refused = engine.HubAssessor(FakePool(clean), lambda: NOW, criteria_on_hub=True, criteria=unmet).assess(request())
    assert (refused.passes, refused.reasons) == (False, ("merge_criteria_checks_green",))
    assert [asked for _connection, asked in seen] == [request()]
    # an unknown request never reaches the check
    assert engine.HubAssessor(FakePool(None), lambda: NOW, criteria_on_hub=True, criteria=unmet).assess(
        request()
    ).reasons == ("pull_unknown",)
    assert len(seen) == 1
