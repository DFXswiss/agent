"""U-HUB-records without PostgreSQL (docs/platform/pull-request-records.md, "Shapes"; DFXswiss/agent#2425): the
auto-merge class a review record confirms, from the session's parameter `record` through the runner's check and facts
(`agent_runner.operations.checks`, `review_record.field`, `record_fields`) and the hub's form check and decision
(`agent_hub.operations.review_records.RecordFacts`, `decide`) to the record the store writes and answers
(`agent_hub.records.store`). The light check `platform-pr-check` runs it (`tests/platform/light-consistency.json`);
the stored row and the route's answer on PostgreSQL are `tests/platform/hub/operations/test_review_record_class.py`,
the database's checks `tests/platform/hub/records/test_store.py`.

One closed list: the classes a pull request may declare and a review confirms (`agent_hub.automerge.declared.DECLARED`)
are the list of the store (`lists.AUTOMERGE_CLASSES`), of the runner's check and of every contract that names it. A
runner names the class only towards a hub of `limits.api` 14; a record without one stores none."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, get_args
from uuid import UUID

import pytest
from pydantic import ValidationError

from agent_hub import features
from agent_hub.automerge import declared
from agent_hub.errors import HubError
from agent_hub.features import Switches
from agent_hub.operations import review_records
from agent_hub.operations.device_state import API
from agent_hub.records import lists, store
from agent_runner.operations import checks, record_fields, review_record
from tests.platform.hub.records.test_record_paths import connected

CONTRACTS = Path(__file__).resolve().parents[4] / "contracts"
TYPE = "review.verdict"
REPO = "invented-org/invented-core"
HEAD = "a" * 40
NOW = datetime(2026, 12, 24, 12, 0, tzinfo=UTC)
ORG, WG, TASK, SESSION, REPO_ID, RECORD_ID, OPERATION = (UUID(int=index) for index in range(1, 8))
IN_ADDITION = Switches("dev", frozenset(features.FEATURES) - {features.RECORDS_DECIDE})
"""`pull_records` on, `records_decide` off: the review record is stored beside its comment."""
IN_CORE_ONLY = Switches("dev", IN_ADDITION.on - {features.PULL_RECORDS_ALL_REPOSITORIES})
"""As `IN_ADDITION`, with `pull_records_all_repositories` off: the decision reads `REPO` (#2434)."""
FIRST_READ: dict[str, tuple[Switches, str, tuple[Any, ...]]] = {
    "listed": (IN_ADDITION, review_records.REPO_LISTED, (REPO_ID, True)),
    "core-only": (IN_CORE_ONLY, review_records.REPO, (REPO_ID,)),
}
"""Per state of `pull_records_all_repositories` the switches, the first statement of the decision and its answer for a
listed, coordinated core repository: on `REPO_LISTED` with the column `coordinated`, off `REPO` (#2434)."""
CLASS_HUB = {"limits": {"api": review_record.HUB_CLASS}}
OLDER_HUB = {"limits": {"api": review_record.HUB_CLASS - 1}}


def params(**record: Any) -> dict[str, Any]:
    """The parameters of a `review.verdict` with a record of one hint and the record's fields `record`."""
    given = {"run": 1, "passes": 1, "models": ["model-a"], "findings": [{"class": "hint"}], **record}
    return {"repo": REPO, "number": 7, "head_sha": HEAD, "outcome": "passed", "summary": "Fine.", "record": given}


def sent(given: dict[str, Any], desired: dict[str, Any]) -> dict[str, Any]:
    """The runner's `review_record` of `given` towards a hub of the device state `desired`, after its formal check."""
    checks._schema(TYPE, given)
    checks.BETWEEN[TYPE](given)
    found: dict[str, Any] = record_fields.fields(TYPE, given, record_fields.taken(desired))[review_record.DATA]
    return found


def _enum(node: dict[str, Any]) -> tuple[str, ...]:
    """The strings a schema of the class allows: its `enum`, or the `enum` of its string branch of `anyOf`."""
    for shape in [node, *node.get("anyOf", [])]:
        if "enum" in shape:
            return tuple(shape["enum"])
    return ()


def test_one_closed_list_names_the_classes() -> None:
    """The store's list is the classes a pull request declares, and the runner's check and every contract name it."""
    assert lists.AUTOMERGE_CLASSES == declared.DECLARED
    assert get_args(lists.AutomergeClass) == lists.AUTOMERGE_CLASSES
    assert frozenset(lists.AUTOMERGE_CLASSES) == checks.AUTOMERGE_CLASSES
    ops = json.loads((CONTRACTS / "ops" / "objects.json").read_text("utf-8"))
    request = json.loads((CONTRACTS / "api" / "device-operations.request.json").read_text("utf-8"))
    api = json.loads((CONTRACTS / "api" / "objects.json").read_text("utf-8"))
    named = [
        ops["$defs"]["review_record"]["properties"][review_record.CLASS],
        request["oneOf"][0]["properties"]["review_record"]["properties"][review_record.CLASS],
        api["$defs"]["pull_record"]["properties"]["review"]["anyOf"][0]["properties"][review_record.CLASS],
    ]
    assert [_enum(node) for node in named] == [lists.AUTOMERGE_CLASSES] * 3


@pytest.mark.parametrize("cls", lists.AUTOMERGE_CLASSES)
def test_the_runner_takes_a_class_of_the_list(cls: str) -> None:
    assert checks.RECORD(params(automerge_class=cls)["record"])


@pytest.mark.parametrize("value", ["refactor", "", None, ["bugfix"], 1, "Bugfix"])
def test_the_runner_refuses_any_other_class(value: object) -> None:
    """A value outside the list, of another type or null is out of form, never an error of the check."""
    assert not checks.RECORD(params(automerge_class=value)["record"])


def test_the_runner_names_the_class_only_towards_a_hub_that_takes_it() -> None:
    """Towards a hub of `limits.api` 14 the facts carry the class; towards an older one they go without it, as a
    record without a class always does."""
    assert review_record.HUB_CLASS <= API
    with_class = params(automerge_class="feature_off")
    assert sent(with_class, CLASS_HUB)[review_record.CLASS] == "feature_off"
    assert review_record.CLASS not in sent(with_class, OLDER_HUB)
    assert review_record.CLASS not in sent(params(), CLASS_HUB)
    assert sent(with_class, OLDER_HUB) == sent(params(), CLASS_HUB)
    assert record_fields.fields(TYPE, with_class, record_fields.taken({"limits": {"api": 11}})) == {}
    assert review_record.hub_takes_class(CLASS_HUB)
    assert not review_record.hub_takes_class(OLDER_HUB)


def test_the_hub_form_check_takes_the_class_or_none() -> None:
    facts = review_records.RecordFacts.model_validate(sent(params(automerge_class="tests"), CLASS_HUB))
    assert facts.automerge_class == "tests"
    assert review_records.RecordFacts.model_validate(sent(params(), CLASS_HUB)).automerge_class is None
    explicit = {**sent(params(), CLASS_HUB), review_record.CLASS: None}
    assert review_records.RecordFacts.model_validate(explicit).automerge_class is None


@pytest.mark.parametrize("value", ["refactor", "BUGFIX", 1, ["tests"]])
def test_the_hub_form_check_refuses_an_unknown_class(value: object) -> None:
    """A class outside the closed list is a malformed registration (`400 request_invalid`), never a stored value."""
    with pytest.raises(ValidationError):
        review_records.RecordFacts.model_validate({**sent(params(), CLASS_HUB), review_record.CLASS: value})


@pytest.mark.parametrize("state", FIRST_READ)
@pytest.mark.parametrize("cls", [*lists.AUTOMERGE_CLASSES, None])
def test_an_accepted_review_is_the_record_with_its_class(cls: str | None, state: str) -> None:
    """The decision of H3f builds the record with the class (None without one), the store's one check passes, and
    the insert writes it in its own column; the decision reads the same statements as without a class, in both states
    of `pull_records_all_repositories` (`FIRST_READ`)."""
    switches, first, listed = FIRST_READ[state]
    given = params() if cls is None else params(automerge_class=cls)
    facts = review_records.RecordFacts.model_validate(sent(given, CLASS_HUB))
    lane = (True, "model-a", "model-a")  # the reviewing session ran the model the record names
    rows = {first: listed, review_records.PULL_HELD: (HEAD, True, False), store.REVIEW_RECORDED: None}
    rows[review_records.RAN] = lane
    answers, connection = connected(rows)
    decision = review_records.decide(
        connection,
        TYPE,
        facts,
        switches=switches,
        org=ORG,
        wg=WG,
        task=TASK,
        session=SESSION,
        operation=OPERATION,
        now=NOW,
    )
    assert decision is not None
    assert decision.record is not None
    assert (decision.reason, decision.record.automerge_class) == (None, cls)
    store.check(decision.record)
    assert answers.statements() == [first, review_records.PULL_HELD, store.REVIEW_RECORDED, review_records.RAN]
    written = store._record_params(decision.record, RECORD_ID, {"merge_blocker": 0, "task_todo": 0, "hint": 1})
    assert written[review_record.CLASS] == cls


def review(cls: str | None, kind: str = "review") -> store.NewRecord:
    """A record of `kind` that names the class `cls`: a review with its facts, a session's notice, or the hub's closing
    without a session."""
    facts = kind == "review"
    giver = kind != "closing"
    return store.NewRecord(
        org=ORG,
        wg=WG,
        repo=REPO_ID,
        number=7,
        kind=kind,
        head=HEAD,
        session=SESSION if giver else None,
        task=TASK if giver else None,
        at=NOW,
        run=1 if facts else None,
        passes=1 if facts else None,
        models=("model-a",) if facts else (),
        automerge_class=cls,
    )


@pytest.mark.parametrize(
    "new",
    [review("refactor"), review("bugfix", kind="notice"), review("tests", kind="closing")],
    ids=["unknown-class", "class-on-a-notice", "class-on-a-closing"],
)
def test_the_store_refuses_a_class_outside_the_list_or_on_another_kind(new: store.NewRecord) -> None:
    """The store's check (`store.check`, as `insert_record` makes it first): `review_facts`, before any statement."""
    with pytest.raises(HubError) as refused:
        store.check(new)
    assert (refused.value.code, (refused.value.detail or {}).get("reason")) == ("params_invalid", "review_facts")


def test_the_record_answers_its_class_and_reads_it_from_its_column() -> None:
    """`Record.api` names the class of a review (null for none) and nothing of it for another kind; the read takes the
    column after the visual facts, before the codes, the login, the row of a pull request outside the core and the
    review a carried record names (ADR-2930)."""
    columns = store.READ_COLUMNS.split(", ")
    assert columns[36:] == [review_record.CLASS, "codes", "login", "pull_id", *store.CARRIED_COLUMNS.split(", ")]
    base: dict[str, Any] = {
        "id": RECORD_ID,
        "org": ORG,
        "wg": WG,
        "repo": REPO_ID,
        "number": 7,
        "kind": "review",
        "head": HEAD,
        "session": SESSION,
        "task": TASK,
        "at": NOW,
        "run": 2,
        "passes": 1,
        "models": ("model-a",),
        "counts": {"merge_blocker": 0, "task_todo": 0, "hint": 0},
    }
    found = store.Record(**base, automerge_class="bugfix").api()["review"]
    assert found[review_record.CLASS] == "bugfix"
    assert store.Record(**base).api()["review"][review_record.CLASS] is None
    notice = {**base, "kind": "notice", "run": None, "passes": None, "models": None, "counts": None}
    assert store.Record(**notice).api()["review"] is None
