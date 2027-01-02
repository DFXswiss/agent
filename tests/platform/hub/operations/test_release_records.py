"""U-HUB-operations (docs/platform/pull-request-records.md, kind `release`): check H3f of `POST /v1/device/operations`
for a `github.comment` of the task of a release review or security review a person started, and for one of any other
task that names `release_record` (`agent_hub.operations.release_records`).

The comment of a started review is its result or refused, in every state of the switches, and never posted: its text is
the report of a review. Only the main session of its task gives the result, once, for exactly the repository, pull
request, head and type it was started for. No other task stores a release record; its comment is answered as before
while the hub takes none (`pull_records` or `pull_records_release` off). How a review is started:
`tests/platform/hub/release/test_release_reviews.py`."""

from __future__ import annotations

import json
from datetime import timedelta
from pathlib import Path
from typing import Any, cast
from uuid import UUID

import psycopg
import pytest

from agent_hub import features
from agent_hub.features import Switches
from agent_hub.operations import release_records, review_records
from agent_hub.records import lists, store
from agent_hub.release import review_runs
from agent_runner.operations import checks, record_fields
from agent_runner.operations import release_record as runner_record
from agent_runner.operations.register import parse_decision
from tests.platform.hub.operations.support import NOT_CONTRACT, Ops
from tests.platform.hub.operations.test_review_records import HEAD, IN_ADDITION, RECORDS_OFF, REPO, seed
from tests.platform.hub.orgs.support import new_id
from tests.platform.hub.records.test_store import HEAD as SCENE_HEAD
from tests.platform.hub.records.test_store import NOW, NUMBER, Explaining, make_scene

TYPE = "github.comment"
in_addition = pytest.mark.parametrize("switches", [IN_ADDITION], ids=["records-in-addition"])
CONTRACT = Path(__file__).resolve().parents[4] / "contracts" / "api" / "device-operations.response.json"
ALONE = ("accepted", None, {"accepted": True, "post": False}, False)
PLAIN = ("accepted", None, None, False)
BASE = "e" * 40
"""The tip of `main` the reviews of these tests start from."""
START = (
    "INSERT INTO hub.release_review_run (task_id, org_id, wg_id, repo_id, number, type, base, base_sha, head_sha,"
    " from_sha, person_id, state, created_at, updated_at)"
    " VALUES (%s, %s, %s, %s, 7, %s, 'main', %s, %s, %s, %s, 'running', %s, %s)"
)


def release_pull(ops: Ops, task: str | None, *, head: str = HEAD, release: bool = True) -> UUID:
    """`seed` with #7 as the release pull request `staging` -> `main` (`release` False: a feature pull request)."""
    repo = seed(ops, task, head=head)
    if release:
        ops.desk.execute(
            "UPDATE hub.core_pull SET release = true, head = 'staging', base = 'main' WHERE repo_id = %s", repo
        )
    return repo


def start(ops: Ops, repo: UUID, task: str, *, type: str = "release_review", head: str = HEAD) -> None:
    """The running review of #7 at `head` a person started with `task`, as `POST /v1/tasks` stores it."""
    ops.desk.execute(
        START,
        *(task, ops.desk.org, ops.desk.wg, repo, type, BASE, head, BASE, ops.scene.writer.id),
        *(ops.hub.clock(), ops.hub.clock()),
    )


def review(ops: Ops, **options: Any) -> tuple[str, str]:
    """The release pull request #7 and a running review of it: its task and its main session."""
    task, session = ops.session()
    start(ops, release_pull(ops, None), task, **options)
    return task, session


def run(ops: Ops, task: str) -> tuple[Any, ...]:
    """State, findings and whether a record is linked of the review of `task`."""
    [found] = ops.desk.rows(
        "SELECT state, findings, record_id IS NOT NULL FROM hub.release_review_run WHERE task_id = %s", task
    )
    return tuple(found)


def facts(**change: Any) -> dict[str, Any]:
    """The clear facts of a passed release review of #7 at `HEAD`."""
    found: dict[str, Any] = {
        "repo": REPO,
        "number": 7,
        "head_sha": HEAD,
        "type": "release_review",
        "outcome": "pass",
        "findings": 0,
    }
    found.update(change)
    return found


def comment(ops: Ops, session: str, *, dedupe: str | None = None, **change: Any) -> dict[str, Any]:
    """A registration of `github.comment` with the facts of `facts`, with the dedupe tag of `dedupe` (none for None)."""
    body = ops.request(session, TYPE, dedupe=dedupe)
    body["release_record"] = facts(**change)
    return body


def told(answer: dict[str, Any]) -> tuple[Any, ...]:
    """What H3f decides of an answer: its state, code, field `release_record` and whether it is a repetition."""
    return answer["state"], answer.get("error_code"), answer.get("release_record"), answer.get("replayed", False)


def refused(reason: str) -> tuple[Any, ...]:
    return "rejected", "params_invalid", {"refused": reason}, False


def stored_none(reason: str) -> tuple[Any, ...]:
    """An accepted comment for which the hub stored no record (`release_records.ACCEPTING`): it is posted."""
    return "accepted", None, {"refused": reason}, False


def again(expected: tuple[Any, ...]) -> tuple[Any, ...]:
    """The answer of a repetition of a registration answered `expected`."""
    return (*expected[:3], True)


def records(ops: Ops) -> list[tuple[Any, ...]]:
    return cast(
        list[tuple[Any, ...]],
        ops.desk.rows(
            "SELECT kind, head_sha, release_type, release_outcome, release_findings, release_base, run, blockers"
            " FROM hub.pull_record ORDER BY release_type"
        ),
    )


def audited(ops: Ops) -> list[tuple[Any, ...]]:
    """What H3f decided per registration of a comment, as the decision's audit row keeps it, in their order."""
    return cast(
        list[tuple[Any, ...]],
        ops.desk.rows(
            "SELECT action, detail->>'release_record', detail->>'review_record' FROM hub.audit"
            " WHERE target_kind = 'operation' AND detail->>'type' = 'github.comment' ORDER BY seq"
        ),
    )


STORED = [("release", HEAD, "release_review", "pass", 0, "main", None, None)]
"""The release record of `facts` with the base its review was started for."""


RELEASE_OFF = Switches("dev", frozenset(features.FEATURES) - {features.PULL_RECORDS_RELEASE})
"""Every feature on but the kind's own switch, `records_decide` included: the comment as before."""
RELEASE_OFF_IN_ADDITION = Switches(
    "dev", frozenset(features.FEATURES) - {features.PULL_RECORDS_RELEASE, features.RECORDS_DECIDE}
)
"""`pull_records` on, the kind's switch and `records_decide` off: the comment as before."""
RELEASE_ONLY = Switches("dev", frozenset(features.FEATURES) - {features.PULL_RECORDS})
"""The kind's switch and `records_decide` on, `pull_records` off: the comment as before."""


TAKEN = [(IN_ADDITION, True), (None, True)]
NOT_TAKEN = [(RECORDS_OFF, False), (RELEASE_ONLY, False), (RELEASE_OFF_IN_ADDITION, False), (RELEASE_OFF, False)]
SWITCH_IDS = ["records-in-addition", "decide", "records-off", "release-only", "release-off-in-addition", "release-off"]
every_state = pytest.mark.parametrize(("switches", "taken"), [*TAKEN, *NOT_TAKEN], ids=SWITCH_IDS)
"""Every state of the switches, and whether the hub takes release records in it."""


@every_state
def test_the_result_of_a_started_review_is_a_record_and_never_a_comment(ops: Ops, taken: bool) -> None:
    """While the hub takes release records the result is stored and nothing is posted, also with `records_decide` off;
    while it takes none the comment is refused, never posted without its record. A repetition answers the same."""
    task, session = review(ops)
    body = comment(ops, session)
    expected = ALONE if taken else refused("record_required")
    assert told(ops.register(body).json()) == expected
    assert told(ops.register(body).json()) == again(expected)
    assert records(ops) == (STORED if taken else [])
    assert run(ops, task) == (("passed", 0, True) if taken else ("running", None, False))
    outcome = ("operation.accepted", "alone", None) if taken else ("operation.rejected", "record_required", None)
    assert audited(ops) == [outcome]
    state = ops.fleet.client(ops.device).get("/v1/device/state").json()
    assert state["limits"]["release_record"] is taken


@every_state
def test_a_task_nobody_started_a_review_with_stores_none(ops: Ops, taken: bool) -> None:
    """Also a task linked to the pull request: before, that alone let it pass the release."""
    task, session = ops.session()
    release_pull(ops, task)
    body = comment(ops, session)
    expected = refused("not_started") if taken else PLAIN
    assert told(ops.register(body).json()) == expected
    assert told(ops.register(body).json()) == again(expected)
    assert records(ops) == []
    # a plain acceptance leaves no row of its own (ADR-063 section 4)
    assert audited(ops) == ([("operation.rejected", "not_started", None)] if taken else [])


@every_state
def test_no_other_comment_leaves_a_started_review(ops: Ops, taken: bool) -> None:
    """Its text never reaches GitHub: a comment without the record is refused, also after the review ended."""
    del taken
    task, session = review(ops)
    assert told(ops.register(ops.request(session, TYPE)).json()) == refused("record_required")
    ops.desk.execute("UPDATE hub.release_review_run SET state = 'ended', reason = 'task_closed'")
    assert told(ops.register(ops.request(session, TYPE)).json()) == refused("record_required")
    assert run(ops, task) == ("ended", None, False)


@in_addition
def test_a_review_has_one_result(ops: Ops) -> None:
    """Every later comment is refused, whatever it says, also the same one under a new operation ID, and changes
    nothing. The other type is a review of its own."""
    task, session = review(ops)
    other_task, other = ops.session()
    [(repo,)] = ops.desk.rows("SELECT id FROM hub.core_repo WHERE full_name = %s", REPO)
    start(ops, repo, other_task, type="security_review")
    first = comment(ops, session, dedupe="one", outcome="fail", findings=2)
    assert told(ops.register(first).json()) == ALONE
    same = comment(ops, session, dedupe="one", outcome="fail", findings=2)
    assert told(ops.register(same).json()) == refused("release_recorded")
    assert told(ops.register(first).json()) == again(ALONE)  # the same operation answers as before
    assert told(ops.register(comment(ops, session, dedupe="two")).json()) == refused("release_recorded")
    assert run(ops, task) == ("failed", 2, True)
    assert told(ops.register(comment(ops, other, type="security_review")).json()) == ALONE
    assert run(ops, other_task) == ("passed", 0, True)
    assert [row[2:5] for row in records(ops)] == [("release_review", "fail", 2), ("security_review", "pass", 0)]
    assert audited(ops) == [
        ("operation.accepted", "alone", None),
        ("operation.rejected", "release_recorded", None),
        ("operation.rejected", "release_recorded", None),
        ("operation.accepted", "alone", None),
    ]


@in_addition
def test_a_second_review_of_a_head_after_a_failed_one_stores_its_own_record(ops: Ops) -> None:
    _task, session = review(ops)
    assert told(ops.register(comment(ops, session, outcome="fail", findings=1)).json()) == ALONE
    next_task, following = ops.session()
    [(repo,)] = ops.desk.rows("SELECT id FROM hub.core_repo WHERE full_name = %s", REPO)
    start(ops, repo, next_task)
    assert told(ops.register(comment(ops, following)).json()) == ALONE
    assert sorted(row[3] for row in records(ops)) == ["fail", "pass"]
    assert run(ops, next_task) == ("passed", 0, True)


@in_addition
@pytest.mark.parametrize("other", ["type", "head", "second-run"])
def test_the_same_words_are_the_result_of_each_review(ops: Ops, other: str) -> None:
    """The dedupe tag knows only repository, number and text: the same words of another type, of a review of the next
    head or of the one after a failed review are its result, never the first one's `duplicate`."""
    _task, session = review(ops)
    failed: dict[str, Any] = {"outcome": "fail", "findings": 1}
    assert told(ops.register(comment(ops, session, dedupe="words", **failed)).json()) == ALONE
    next_task, following = ops.session()
    [(repo,)] = ops.desk.rows("SELECT id FROM hub.core_repo WHERE full_name = %s", REPO)
    changes: dict[str, dict[str, Any]] = {"type": {"type": "security_review"}, "head": {"head": "b" * 40}}
    change = changes.get(other, {})
    start(ops, repo, next_task, **change)
    named = {"head_sha" if name == "head" else name: value for name, value in change.items()}
    assert told(ops.register(comment(ops, following, dedupe="words", **failed, **named)).json()) == ALONE
    assert run(ops, next_task) == ("failed", 1, True)
    assert len(records(ops)) == 2


@in_addition
def test_a_comment_of_a_review_takes_no_slot_from_another_task(ops: Ops) -> None:
    """An ordinary comment of the same tag is decided by the slots of ordinary comments alone."""
    _task, session = review(ops)
    (_first, plain), (_second, later) = ops.session(), ops.session()
    assert told(ops.register(comment(ops, session, dedupe="words")).json()) == ALONE
    assert told(ops.register(ops.request(plain, TYPE, dedupe="words")).json()) == PLAIN
    assert ops.register(ops.request(later, TYPE, dedupe="words")).json()["state"] == "duplicate"


@in_addition
def test_an_ended_review_takes_no_result(ops: Ops) -> None:
    task, session = review(ops)
    ops.desk.execute("UPDATE hub.release_review_run SET state = 'ended', reason = 'session_idle'")
    assert told(ops.register(comment(ops, session)).json()) == refused("release_recorded")
    assert records(ops) == []
    assert run(ops, task) == ("ended", None, False)


@in_addition
def test_only_the_main_session_gives_the_result(ops: Ops) -> None:
    """A subagent of the review's task: refused, with and without the record."""
    task, main = review(ops)
    child = new_id()
    ops.desk.execute(
        "INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, device_id, parent_session_id, depth, state,"
        " created_at) VALUES (%s, %s, %s, %s, %s, %s, %s, 1, 'working', %s)",
        *(child, task, ops.desk.org, ops.desk.wg, ops.scene.writer.id, ops.device.id, main, ops.hub.clock()),
    )
    ops.scene.sessions[child] = (task, ops.desk.wg)
    assert told(ops.register(comment(ops, child)).json()) == refused("not_started")
    assert told(ops.register(ops.request(child, TYPE)).json()) == refused("record_required")
    assert (records(ops), run(ops, task)) == ([], ("running", None, False))
    assert told(ops.register(comment(ops, main)).json()) == ALONE


@in_addition
def test_a_result_counts_for_the_head_the_review_was_started_for(ops: Ops) -> None:
    """The pull request moved during the review: its record is stored for its own head, never for the new one."""
    task, session = review(ops)
    ops.desk.execute("UPDATE hub.core_pull SET head_sha = %s", "b" * 40)
    assert told(ops.register(comment(ops, session, head_sha="b" * 40)).json()) == refused("not_started")
    assert told(ops.register(comment(ops, session)).json()) == ALONE
    assert records(ops) == STORED
    assert run(ops, task) == ("passed", 0, True)


@in_addition
@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ({"outcome": "maybe"}, "release_facts"),
        ({"findings": 2}, "release_facts"),  # a pass names no findings
        ({"type": "suites"}, "not_started"),
        ({"type": "security_review"}, "not_started"),
        ({"head_sha": "b" * 40}, "not_started"),
        ({"number": 8}, "not_started"),
        ({"repo": "invented-org/elsewhere"}, "not_started"),  # never posted, as another task's would be (`not_core`)
    ],
)
def test_a_record_out_of_the_rules_is_refused_with_its_reason(ops: Ops, change: dict[str, Any], reason: str) -> None:
    task, session = review(ops)
    body = comment(ops, session, **change)
    assert told(ops.register(body).json()) == refused(reason)
    assert told(ops.register(body).json()) == again(refused(reason))
    assert (records(ops), run(ops, task)) == ([], ("running", None, False))
    assert audited(ops) == [("operation.rejected", reason, None)]


@in_addition
@pytest.mark.parametrize(
    ("release", "change", "reason"),
    [
        (False, {}, "not_release"),
        (True, {"head_sha": "b" * 40}, "stale_head"),
        (True, {"type": "suites"}, "release_facts"),
        (True, {}, "not_started"),
    ],
)
def test_why_another_tasks_record_is_refused(ops: Ops, release: bool, change: dict[str, Any], reason: str) -> None:
    task, session = ops.session()
    release_pull(ops, task, release=release)
    assert told(ops.register(comment(ops, session, **change)).json()) == refused(reason)
    assert records(ops) == []


@in_addition
@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ({"repo": "invented-org/elsewhere"}, "not_core"),
        ({"repo": "invented-org/elsewhere", "type": "suites"}, "not_core"),  # the repository is checked first
        ({"number": 8}, "not_kept"),
    ],
)
def test_where_the_hub_keeps_no_row_the_comment_is_posted_without_a_record(
    ops: Ops, change: dict[str, Any], reason: str
) -> None:
    """`not_core` and `not_kept` refuse nothing: the comment is accepted and posted as without the facts, no record is
    stored, and the answer names the reason - also on a repetition."""
    task, session = ops.session()
    release_pull(ops, task)
    body = comment(ops, session, **change)
    assert told(ops.register(body).json()) == stored_none(reason)
    assert told(ops.register(body).json()) == again(stored_none(reason))
    assert records(ops) == []
    assert audited(ops) == [("operation.accepted", reason, None)]


@pytest.mark.parametrize("switches", [IN_ADDITION, None], ids=["records-in-addition", "decide"])
def test_the_accepting_path_from_the_session_to_the_page(ops: Ops) -> None:
    """The whole accepting path of a release record, each step the real one: the runner's formal check of the comment
    (`checks._schema`: `checks.RELEASE_RECORD`), the kinds the hub's device state says it takes and the facts of the
    registration (`record_fields.taken`, `record_fields.fields`), the hub's registration (H3f release,
    `release_records.decide`, stored by `review_records.record`), the runner's reading of the answer and what the
    pipeline keeps for the executor (`parse_decision`, `record_fields.kept`), the executor's decision whether the
    comment is posted (`release_record.posts`, never for a started review) and its result, and the readers:
    the page's records of the pull request (`store.records_of_pull`, the work of `GET .../records`) and the pull
    request's head records (`store.pull_extension`)."""
    task, session = ops.session()
    repo = release_pull(ops, None)
    start(ops, repo, task)
    given = {"head_sha": HEAD, "type": "release_review", "outcome": "pass", "findings": 0}
    params = {"repo": REPO, "number": 7, "body": "Release review: no findings.", "release_record": given}
    checks._schema(TYPE, params)
    state = ops.fleet.client(ops.device).get("/v1/device/state").json()
    sent = record_fields.fields(TYPE, params, record_fields.taken(state))
    assert sent == {"release_record": facts()}
    body = ops.request(session, TYPE)
    body.update(sent)
    decision = parse_decision(ops.register(body).json())
    assert (decision.state, decision.release_record) == ("accepted", {"accepted": True, "post": False})
    kept = record_fields.kept(TYPE, decision)
    assert runner_record.posts(kept) is False
    assert runner_record.result(kept, posted=False) == {"release_record": {"accepted": True, "posted": False}}
    org = UUID(str(ops.desk.org))
    with ops.hub.pool.connection() as connection:
        page = store.records_of_pull(connection, org, repo, 7)
        head = store.pull_extension(connection, org, REPO, 7, head=HEAD)["head_records"]
    assert [(row.kind, row.head, str(row.session), row.release) for row in page.rows] == [
        ("release", HEAD, session, store.Release("release_review", "pass", 0, "main"))
    ]
    assert [item["release"]["type"] for item in head] == ["release_review"]


@pytest.mark.parametrize("switches", [None], ids=["decide"])
def test_while_the_record_alone_counts_a_pull_request_not_read_yet_is_refused(ops: Ops) -> None:
    """With `records_decide` on as well a listed coordinated core repository whose pull request the hub keeps no row
    of yet is `not_synced`: rejected, nothing stored, nothing for the device to post, and the session's sentence says
    to repeat it - also on a repetition. Outside the core it stays `not_core` and is posted as before."""
    task, session = ops.session()
    release_pull(ops, task)
    body = comment(ops, session, number=8)
    assert told(ops.register(body).json()) == refused(release_records.NOT_SYNCED)
    assert told(ops.register(body).json()) == again(refused(release_records.NOT_SYNCED))
    assert records(ops) == []
    assert audited(ops) == [("operation.rejected", "not_synced", None)]
    decision = parse_decision(ops.register(comment(ops, session, number=8)).json())
    assert (decision.state, decision.release_record) == ("rejected", {"refused": "not_synced"})
    assert "repeat" in runner_record.message("not_synced")
    elsewhere = comment(ops, session, repo="invented-org/elsewhere")
    assert told(ops.register(elsewhere).json()) == stored_none("not_core")
    assert told(ops.register(comment(ops, session)).json()) == refused("not_started")  # once the row is kept
    assert records(ops) == []


@pytest.mark.parametrize("switches", [IN_ADDITION, RECORDS_OFF], ids=["records-in-addition", "records-off"])
def test_the_field_belongs_to_a_comment_alone(ops: Ops) -> None:
    """`release_record` on another type is a malformed registration, in both states of the switch."""
    _task, session = ops.session()
    body = ops.request(session, "review.verdict")
    body["release_record"] = facts()
    response = ops.register(body, extensions=NOT_CONTRACT)
    assert response.status_code == 400, response.text
    assert response.json()["error"] == "request_invalid"


@in_addition
def test_the_pull_requests_head_records_name_both_types(ops: Ops) -> None:
    """`store.pull_extension`: the release record of each type at the head, with its clear facts."""
    repo = release_pull(ops, None)
    for kind in ("security_review", "release_review"):
        task, session = ops.session()
        start(ops, repo, task, type=kind)
        assert told(ops.register(comment(ops, session, type=kind)).json()) == ALONE
    with ops.hub.pool.connection() as connection:
        found = store.pull_extension(connection, UUID(str(ops.desk.org)), REPO, 7, head=HEAD)["head_records"]
    assert [(item["kind"], item["review"], item["release"]) for item in found] == [
        ("release", None, {"type": "release_review", "outcome": "pass", "findings": 0, "base": "main"}),
        ("release", None, {"type": "security_review", "outcome": "pass", "findings": 0, "base": "main"}),
    ]


@in_addition
def test_the_runner_reads_the_answers_of_the_hub(ops: Ops) -> None:
    """The runner's parser reads the hub's real answers, the executor's decision follows them and the session's
    sentence names the reason, also one its version does not know; the field it sends is the one the hub takes."""
    _task, session = review(ops)
    given = {"head_sha": HEAD.upper(), "type": "release_review", "outcome": "pass", "findings": 0}
    params = {"repo": REPO, "number": 7, "body": "Release review: no findings.", "release_record": given}
    sent = runner_record.field(TYPE, params, enabled=True)
    assert sent == {"release_record": facts()}
    assert runner_record.field(TYPE, params, enabled=False) == {}
    assert runner_record.field(TYPE, {**params, "a38_review": True}, enabled=True) == {}
    assert runner_record.field("review.verdict", params, enabled=True) == {}

    def answer(field: dict[str, Any], by: str = session) -> tuple[str, Any]:
        body = ops.request(by, TYPE)
        body.update(field)
        decision = parse_decision(ops.register(body).json())
        return decision.state, decision.release_record

    # a runner that names no record of a review's comment, and one that names a wrong one: nothing is posted
    assert answer({}) == ("rejected", {"refused": "record_required"})
    other = runner_record.field(TYPE, {**params, "number": 8}, enabled=True)
    assert answer(other) == ("rejected", {"refused": "not_started"})
    state, accepted = answer(sent)
    kept = runner_record.kept(accepted)
    assert (state, kept) == ("accepted", {"release_record": {"accepted": True, "post": False}})
    assert runner_record.posts(kept) is False
    assert answer(sent) == ("rejected", {"refused": "release_recorded"})
    _ordinary, unrelated = ops.session()
    assert answer(other, unrelated) == ("accepted", {"refused": "not_kept"})
    for reason in release_records.REASONS:
        assert runner_record.message(reason).startswith(f"release_record={reason}: ")


def test_the_runner_takes_the_field_only_from_a_hub_that_publishes_it() -> None:
    assert runner_record.hub_takes({"limits": {"api": 12, "release_record": True}}) is True
    assert runner_record.hub_takes({"limits": {"api": 12, "release_record": False}}) is False
    assert runner_record.hub_takes({"limits": {"api": 12}}) is False
    assert runner_record.hub_takes(None) is False
    alone = {"release_record": {"accepted": True, "post": False}}
    assert runner_record.posts(alone) is False
    assert runner_record.result(alone, posted=False) == {"release_record": {"accepted": True, "posted": False}}
    assert runner_record.posts({}) is True
    assert runner_record.posts({"release_record": {"refused": "not_kept"}}) is True
    assert runner_record.result({"release_record": {"refused": "not_kept"}}, posted=True) == {
        "release_record": {"refused": "not_kept", "message": runner_record.message("not_kept")}
    }
    with pytest.raises(ValueError, match="decision"):
        runner_record.parse({"accepted": True, "post": "no"})


@pytest.mark.parametrize(
    ("change", "valid"),
    [
        ({}, True),
        ({"type": "security_review", "outcome": "fail", "findings": 4}, True),
        ({"findings": 2}, True),  # the hub refuses a pass with findings with its reason (`release_facts`)
        ({"type": "suites"}, False),
        ({"outcome": "maybe"}, False),
        ({"findings": 1001}, False),
        ({"findings": -1}, False),
        ({"findings": True}, False),
        ({"head_sha": "abc"}, False),
        ({"extra": 1}, False),
    ],
)
def test_the_runner_checks_the_form_of_the_record(change: dict[str, Any], valid: bool) -> None:
    """The local check of `release_record` (`agent_runner.operations.checks.RELEASE_RECORD`, the form of
    `contracts/ops/objects.json#/$defs/release_record`)."""
    value = {"head_sha": HEAD, "type": "release_review", "outcome": "pass", "findings": 0, **change}
    assert checks.RELEASE_RECORD(value) is valid


def _refused_enums(node: Any) -> list[list[str]]:
    """Every list of reasons of a `release_record.refused` in the schema."""
    found: list[list[str]] = []
    if isinstance(node, dict):
        field = node.get("release_record")
        if isinstance(field, dict):
            for shape in [field, *field.get("oneOf", [])]:
                reasons = shape.get("properties", {}).get("refused", {}).get("enum")
                if reasons is not None:
                    found.append(reasons)
        for value in node.values():
            found.extend(_refused_enums(value))
    elif isinstance(node, list):
        for value in node:
            found.extend(_refused_enums(value))
    return found


def test_the_reasons_are_those_of_the_contract() -> None:
    """The reasons of an accepted answer and of a rejection, with those only an audit row of an earlier hub still
    names; the audit details list the same with `accepted` and `alone` for a stored record."""
    refusing = {reason for reason in release_records.REASONS if reason not in release_records.ACCEPTING}
    refusing |= set(release_records.RETIRED)
    accepting, rejecting = _refused_enums(json.loads(CONTRACT.read_text()))
    assert (tuple(accepting), set(rejecting)) == (release_records.ACCEPTING, refusing)
    audit = CONTRACT.parents[1] / "audit"
    accepted = json.loads((audit / "operation.accepted.json").read_text())["properties"]["release_record"]["enum"]
    rejected = json.loads((audit / "operation.rejected.json").read_text())["properties"]["release_record"]["enum"]
    assert tuple(accepted) == ("accepted", release_records.ALONE, *release_records.ACCEPTING)
    assert rejected == rejecting
    checked_types = tuple(sorted(checks.RELEASE_TYPES))
    assert checked_types == lists.RELEASE_TYPES
    assert set(lists.RELEASE_OUTCOMES) == checks.RELEASE_OUTCOMES
    assert lists.MAX_RELEASE_FINDINGS == checks.RELEASE_FINDINGS


def test_the_field_for_each_outcome() -> None:
    """The answer of the field `release_record` on the one path of every kind (`review_records.field`)."""
    field = release_records.FIELD
    assert review_records.field(None, field) == {}
    assert review_records.field("accepted", field) == {"release_record": {"accepted": True, "post": True}}
    assert review_records.field("alone", field) == {"release_record": {"accepted": True, "post": False}}
    assert review_records.field("not_kept", field) == {"release_record": {"refused": "not_kept"}}
    assert review_records.field("accepted") == {"review_record": {"accepted": True}}


def test_the_release_statements_read_by_keys(writer: psycopg.Connection[Any], owner: psycopg.Connection[Any]) -> None:
    """ADR-1191: what a task was started to review (`review_runs._OF_TASK`), which every comment asks, is one probe of
    the primary key, whether one of some tasks is a running review reads that key or the few running reviews, and the
    records of a head stay one range of `pull_record_head` each - no sequential scan, no sort. The pull request has
    records of many earlier heads: on an almost empty table every index costs the same and the plan says nothing
    (`tests/platform/hub/records/test_store.py`)."""
    scene = make_scene(writer)
    writer.execute(
        "INSERT INTO hub.pull_record (id, org_id, wg_id, repo_id, number, kind, head_sha, at) SELECT gen_random_uuid(),"
        " %s, %s, %s, %s, 'notice', lpad(to_hex(n), 40, '0'), %s FROM generate_series(1, 400) AS n",
        (scene.org, scene.wg, scene.repo, NUMBER, NOW - timedelta(days=1)),
    )
    owner.execute("ANALYZE hub.pull_record")
    new = store.NewRecord(
        org=scene.org,
        wg=scene.wg,
        repo=scene.repo,
        number=NUMBER,
        kind="release",
        head=SCENE_HEAD,
        session=scene.session,
        task=scene.task,
        at=NOW,
        release=store.Release("security_review", "fail", 2, "main"),
    )
    values = (scene.task, scene.org, scene.wg, scene.repo, "security_review", BASE, SCENE_HEAD, BASE, scene.session)
    writer.execute(START, (*values, NOW, NOW))
    with writer.transaction():
        for setting in ("enable_seqscan", "enable_bitmapscan"):
            writer.execute(f"SET LOCAL {setting} = off")
        explaining: Any = Explaining(writer)
        started = review_runs.of_task(explaining, scene.task)
        assert started is not None
        assert (started.type, started.head, started.state) == ("security_review", SCENE_HEAD, "running")
        assert review_runs.running(explaining, [scene.task])
        stored = store.insert_record(explaining, new)
        found = store.head_records(explaining, scene.org, scene.repo, NUMBER, SCENE_HEAD)
    assert stored.record.release == new.release
    assert [item.release for item in found] == [new.release]
    plans = dict(explaining.plans)
    for _query, plan in explaining.plans:
        assert "Seq Scan" not in plan, plan
        assert "Sort" not in plan, plan
    assert "release_review_run_pkey" in plans[review_runs._OF_TASK]
    running = plans[review_runs._ANY_RUNNING]
    assert "release_review_run_pkey" in running or "release_review_running" in running
    assert "pull_record_head" in plans[store.HEAD_RECORDS]
