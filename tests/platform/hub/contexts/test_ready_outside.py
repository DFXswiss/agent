"""U-HUB-ready outside the core repositories (docs/platform/pull-request-records.md, "Ready from the records outside the
core repositories"; contracts/changes/PULL-RECORDS-OUTSIDE-READY.md), check H3e through the device API on a real
PostgreSQL (`agent_hub.operations.readying.outside_decision`, `agent_hub.records.outside_ready`):

- with the switch `pull_records_all_repositories` on, a Ready of a pull request with a row of `hub.pull_record_pull` is
  decided from that row, its Review 1 and Review 2 records of the row's head and the facts the device names
  (`ready_target.outside`); accepted, the hub records no intent and answers the device to write it at exactly the
  row's head (`writer` `device`), also on a repetition;
- every reason in its order: `not_own`, `guard_sets_ready`, `facts_unavailable`, `not_open`, `stale_head`,
  `draft_hold` (the draft events of the account the operation acts as hold nothing), `review1_missing`,
  `review2_defects`, `review2_missing`, `merge_blockers`, `checks_not_green`, `mergeability_unknown` and `conflict`;
  a refusal stays one on a repetition (`replayed`);
- a pull request without a row and one of a repository listed for the overview stay `not_coordinated`;
- with the switch off the answer is `not_coordinated` exactly as before, also for a pull request with a row."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import pytest

from agent_hub import features
from agent_hub.operations import limits
from tests.platform.feature_switches import without
from tests.platform.hub.contexts.support import Checkpoints
from tests.platform.hub.contexts.test_records_outside import HEAD, NEWER, REPO, noted, overview
from tests.platform.hub.device.support import Fleet
from tests.platform.hub.operations.support import Ops, tag
from tests.platform.hub.operations.test_review_records import ACCEPTED, told, verdict

TYPE = "github.update_pull_request"
NUMBER = 544
PERSON = 4711
"""A person's GitHub account, whose `convert_to_draft` holds the draft."""
OWN = 4242
"""The account the operation acts as (`ready_target.actor`): its draft events hold nothing."""
CLEAN: dict[str, Any] = {
    "open": True,
    "checks": "success",
    "mergeable": True,
    "draft_events": [],
    "auto_ready": False,
}
"""The facts of a pull request that may leave draft, as the device names them."""
OUTSIDE_OFF = without(features.PULL_RECORDS_ALL_REPOSITORIES)
outside_off = pytest.mark.parametrize("switches", [OUTSIDE_OFF], ids=["outside-off"])


@pytest.fixture(autouse=True)
def fresh_budget() -> Iterator[None]:
    limits.configure()
    yield
    limits.configure()


@pytest.fixture
def ops(checkpoints: Checkpoints, fleet: Fleet) -> Ops:
    return Ops(checkpoints.outbox, fleet)


def target(outside: dict[str, Any] | None = CLEAN, *, head: str = HEAD) -> dict[str, Any]:
    """The target of a Ready of `REPO#544` at `head` with the device's facts (`outside`, none for None)."""
    found: dict[str, Any] = {
        "wanted": True,
        "repo": REPO,
        "number": NUMBER,
        "head_sha": head,
        "pull": {"epoch": 1, "tag": tag("outside-544")},
        "actor": {"id": OWN, "login": "agent-account"},
    }
    return found if outside is None else {**found, "outside": outside}


def kept(ops: Ops, *, review1: bool = True, review2: bool = True) -> tuple[str, str]:
    """A task whose session created `REPO#544` at `HEAD` (its row) and recorded a clean Review 1 and Review 2 there."""
    task, session = ops.session()
    assert noted(ops, session, "github.create_pull_request", "created") == (200, {"replayed": False})
    for run, wanted in ((1, review1), (2, review2)):
        if wanted:
            recorded = ops.register(verdict(ops, session, repo=REPO, number=NUMBER, run=run, findings=[])).json()
            assert told(recorded) == ACCEPTED
    return task, session


def asked(ops: Ops, session: str, ready_target: dict[str, Any]) -> dict[str, Any]:
    answer: dict[str, Any] = ops.register(ops.request(session, TYPE, ready_target=ready_target)).json()
    return answer


def refusal(reason: str) -> dict[str, Any]:
    return {"state": "rejected", "error_code": "rights_denied", "ready_target": {"refused": reason}}


def intents(ops: Ops) -> list[tuple[Any, ...]]:
    found: list[tuple[Any, ...]] = ops.desk.rows("SELECT kind FROM hub.core_pull_intent")
    return found


def writers(ops: Ops) -> list[tuple[Any, ...]]:
    """The writers the audit rows of accepted Ready registrations keep (`ready_writer`, `register.REPLAY_AUDIT`)."""
    found: list[tuple[Any, ...]] = ops.desk.rows(
        "SELECT detail->>'ready_writer' FROM hub.audit WHERE action = 'operation.accepted' AND detail->>'type' = %s",
        TYPE,
    )
    return found


def event(kind: str, account: int, *, actor_type: str | None = "User") -> dict[str, Any]:
    login = "agent-account" if account == OWN else "a-person"
    return {"event": kind, "actor_type": actor_type, "actor_id": account, "login": login, "at": "2026-12-24T09:00:00Z"}


def test_a_ready_the_records_allow_is_written_by_the_sessions_device(ops: Ops) -> None:
    _task, session = kept(ops)
    request = ops.request(session, TYPE, ready_target=target())
    answer = ops.register(request).json()
    assert answer == {"state": "accepted", "ready_target": {"accepted": True, "writer": "device", "head_sha": HEAD}}
    assert intents(ops) == []  # the hub's own writer writes nothing outside the list
    # the decision's audit row keeps the writer; a repetition answers it from there and records nothing either
    assert writers(ops) == [("device",)]
    assert ops.register(request).json() == {**answer, "replayed": True}
    assert intents(ops) == []


def test_the_draft_events_of_the_account_the_operation_acts_as_hold_nothing(ops: Ops) -> None:
    _task, session = kept(ops)
    own = {**CLEAN, "draft_events": [event("convert_to_draft", OWN), event("ready_for_review", PERSON)]}
    assert asked(ops, session, target(own))["state"] == "accepted"
    released = {**CLEAN, "draft_events": [event("ready_for_review", PERSON), event("convert_to_draft", PERSON)]}
    assert asked(ops, session, target(released))["state"] == "accepted"
    by_bot = {**CLEAN, "draft_events": [event("convert_to_draft", 99, actor_type="Bot")]}
    assert asked(ops, session, target(by_bot))["state"] == "accepted"


@pytest.mark.parametrize(
    ("outside", "reason"),
    [
        (None, "facts_unavailable"),
        ({**CLEAN, "auto_ready": True}, "guard_sets_ready"),
        ({**CLEAN, "auto_ready": None}, "facts_unavailable"),
        ({**CLEAN, "open": False}, "not_open"),
        ({**CLEAN, "draft_events": [event("convert_to_draft", PERSON)]}, "draft_hold"),
        ({**CLEAN, "draft_events": None}, "facts_unavailable"),
        ({**CLEAN, "draft_events": [event("convert_to_draft", PERSON, actor_type=None)]}, "facts_unavailable"),
        ({**CLEAN, "checks": "pending"}, "checks_not_green"),
        ({**CLEAN, "checks": "failure"}, "checks_not_green"),
        ({**CLEAN, "checks": "none"}, "checks_not_green"),
        ({**CLEAN, "mergeable": None}, "mergeability_unknown"),
        ({**CLEAN, "mergeable": False}, "conflict"),
    ],
)
def test_the_facts_of_the_device_refuse_with_their_reason(
    ops: Ops, outside: dict[str, Any] | None, reason: str
) -> None:
    _task, session = kept(ops)
    request = ops.request(session, TYPE, ready_target=target(outside))
    assert ops.register(request).json() == refusal(reason)
    assert intents(ops) == []
    # a repetition keeps the refusal
    assert ops.register(request).json() == {**refusal(reason), "replayed": True}


@pytest.mark.parametrize(
    ("review1", "review2", "blocked", "reason"),
    [
        (False, False, None, "review1_missing"),
        (False, False, 1, "review1_missing"),  # a Review 1 record with a merge blocker
        (True, False, None, "review2_missing"),
        (True, False, 2, "review2_defects"),  # a Review 2 record with a merge blocker
    ],
)
def test_the_records_refuse_with_their_reason(
    ops: Ops, review1: bool, review2: bool, blocked: int | None, reason: str
) -> None:
    _task, session = kept(ops, review1=review1, review2=review2)
    if blocked is not None:  # the default findings of a verdict name a merge blocker
        recorded = ops.register(verdict(ops, session, repo=REPO, number=NUMBER, run=blocked)).json()
        assert told(recorded) == ACCEPTED
    assert asked(ops, session, target()) == refusal(reason)
    assert intents(ops) == []


def test_an_open_merge_blocker_of_the_row_refuses(ops: Ops) -> None:
    _task, session = kept(ops)
    ops.desk.execute("UPDATE hub.pull_record_pull SET open_blockers = 1")
    assert asked(ops, session, target()) == refusal("merge_blockers")


def test_another_head_or_another_task_is_refused(ops: Ops) -> None:
    _task, session = kept(ops)
    assert asked(ops, session, target(head=NEWER)) == refusal("stale_head")
    _other, stranger = ops.session()
    assert asked(ops, stranger, target()) == refusal("not_own")
    # a later push of the stranger's task moves the row: the first session's task is no longer its own
    ops.hub.clock.advance(5)
    assert noted(ops, stranger, "github.push", "pushed", head=NEWER) == (200, {"replayed": False})
    assert asked(ops, session, target(head=NEWER)) == refusal("not_own")


def test_without_a_row_or_in_a_repository_listed_for_the_overview_it_stays_not_coordinated(ops: Ops) -> None:
    _task, session = ops.session()
    assert asked(ops, session, target()) == refusal("not_coordinated")
    overview(ops)
    assert asked(ops, session, target()) == refusal("not_coordinated")


@outside_off
def test_with_the_switch_off_it_stays_not_coordinated(ops: Ops) -> None:
    task, session = ops.session()
    wg = ops.scene.sessions[session][1]
    ops.desk.execute(
        "INSERT INTO hub.pull_record_pull (id, org_id, wg_id, repo, number, head_sha, task_id, head_at, created_at,"
        " updated_at) VALUES (gen_random_uuid(), %s, %s, %s, %s, %s, %s, now(), now(), now())",
        ops.desk.org,
        wg,
        REPO.lower(),
        NUMBER,
        HEAD,
        task,
    )
    assert asked(ops, session, target()) == refusal("not_coordinated")
    assert asked(ops, session, target(None)) == refusal("not_coordinated")
    assert intents(ops) == []
