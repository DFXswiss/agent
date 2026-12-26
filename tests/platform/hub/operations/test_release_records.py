"""U-HUB-operations (docs/platform/pull-request-records.md, kind `release`): check H3f of `POST /v1/device/operations`
for a `github.comment` that names `release_record` - the release review or security review of a release pull request's
head, named in clear by the runner beside the sealed parameters, checked and stored by the hub in the accepting
transaction (`agent_hub.operations.release_records`).

The states of the owner's decision of 2026-12-23, one hard switch and no comparison, with the kind's own switch
`pull_records_release`: with `pull_records` or `pull_records_release` off the field is ignored and the comment is
answered exactly as before; with both on the record is stored and the comment is still posted (`post` true); with
`records_decide` on as well the record alone counts (`post` false) and the device posts no comment."""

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
from agent_runner.operations import checks, record_fields
from agent_runner.operations import release_record as runner_record
from agent_runner.operations.register import parse_decision
from tests.platform.hub.operations.support import NOT_CONTRACT, Ops
from tests.platform.hub.operations.test_review_records import HEAD, IN_ADDITION, RECORDS_OFF, REPO, seed
from tests.platform.hub.records.test_store import HEAD as SCENE_HEAD
from tests.platform.hub.records.test_store import NOW, NUMBER, Explaining, make_scene

TYPE = "github.comment"
in_addition = pytest.mark.parametrize("switches", [IN_ADDITION], ids=["records-in-addition"])
CONTRACT = Path(__file__).resolve().parents[4] / "contracts" / "api" / "device-operations.response.json"
POSTED = ("accepted", None, {"accepted": True, "post": True}, False)
ALONE = ("accepted", None, {"accepted": True, "post": False}, False)
PLAIN = ("accepted", None, None, False)
DUPLICATE = ("duplicate", None, None, False)


def release_pull(ops: Ops, task: str | None, *, head: str = HEAD, release: bool = True) -> UUID:
    """`seed` with #7 as the release pull request `develop` -> `staging` (`release` False: a feature pull request)."""
    repo = seed(ops, task, head=head)
    if release:
        ops.desk.execute(
            "UPDATE hub.core_pull SET release = true, head = 'develop', base = 'staging' WHERE repo_id = %s", repo
        )
    return repo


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


STORED = [("release", HEAD, "release_review", "pass", 0, "staging", None, None)]
"""The release record of `facts` with the base the hub keeps for #7."""


RELEASE_OFF = Switches("dev", frozenset(features.FEATURES) - {features.PULL_RECORDS_RELEASE})
"""Every feature on but the kind's own switch, `records_decide` included: the comment as before."""
RELEASE_OFF_IN_ADDITION = Switches(
    "dev", frozenset(features.FEATURES) - {features.PULL_RECORDS_RELEASE, features.RECORDS_DECIDE}
)
"""`pull_records` on, the kind's switch and `records_decide` off: the comment as before."""
RELEASE_ONLY = Switches("dev", frozenset(features.FEATURES) - {features.PULL_RECORDS})
"""The kind's switch and `records_decide` on, `pull_records` off: the comment as before."""


@pytest.mark.parametrize(
    ("switches", "expected", "stored", "audit"),
    [
        (RECORDS_OFF, PLAIN, [], None),
        (RELEASE_ONLY, PLAIN, [], None),
        (RELEASE_OFF_IN_ADDITION, PLAIN, [], None),
        (RELEASE_OFF, PLAIN, [], None),
        (IN_ADDITION, POSTED, STORED, "accepted"),
        (None, ALONE, STORED, "alone"),
    ],
    ids=["records-off", "release-only", "release-off-in-addition", "release-off", "records-in-addition", "decide"],
)
def test_the_states_of_the_switches(
    ops: Ops, switches: Switches | None, expected: tuple[Any, ...], stored: list[Any], audit: str | None
) -> None:
    """`pull_records` or `pull_records_release` off: nothing is stored and the answer names nothing, exactly as before,
    whatever `records_decide` says. Both on: the record is stored and the comment still posted. `records_decide` on as
    well (the test hub's own state, every feature on): the record alone counts. Each state answers its repetition the
    same, and the device state says whether the hub takes the field."""
    task, session = ops.session()
    release_pull(ops, task)
    body = comment(ops, session)
    assert told(ops.register(body).json()) == expected
    assert records(ops) == stored
    assert told(ops.register(body).json()) == again(expected)
    assert audited(ops) == [("operation.accepted", audit, None)]
    hub_switches = switches or Switches("dev", frozenset(features.FEATURES))
    assert release_records.taken(hub_switches) is (expected != PLAIN)
    state = ops.fleet.client(ops.device).get("/v1/device/state").json()
    assert state["limits"]["release_record"] is (expected != PLAIN)


@in_addition
def test_the_same_comment_under_a_new_operation_id_is_a_duplicate(ops: Ops) -> None:
    """H3f decides after the dedupe slot: the same comment under a new operation ID is the first one's `duplicate`,
    never `release_recorded`; under another tag the second record of the type is refused, another type passes."""
    task, session = ops.session()
    release_pull(ops, task)
    assert told(ops.register(comment(ops, session, dedupe="one")).json()) == POSTED
    assert told(ops.register(comment(ops, session, dedupe="one")).json()) == DUPLICATE
    assert told(ops.register(comment(ops, session, dedupe="two")).json()) == refused("release_recorded")
    assert told(ops.register(comment(ops, session, type="security_review")).json()) == POSTED
    assert [row[2] for row in records(ops)] == ["release_review", "security_review"]
    assert audited(ops) == [
        ("operation.accepted", "accepted", None),
        ("operation.duplicate", None, None),
        ("operation.rejected", "release_recorded", None),
        ("operation.accepted", "accepted", None),
    ]


@in_addition
@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ({"type": "suites"}, "release_facts"),
        ({"outcome": "maybe"}, "release_facts"),
        ({"findings": 2}, "release_facts"),  # a pass names no findings
        ({"head_sha": "b" * 40}, "stale_head"),
    ],
)
def test_a_record_out_of_the_rules_is_refused_with_its_reason(ops: Ops, change: dict[str, Any], reason: str) -> None:
    task, session = ops.session()
    release_pull(ops, task)
    body = comment(ops, session, **change)
    assert told(ops.register(body).json()) == refused(reason)
    assert told(ops.register(body).json()) == again(refused(reason))
    assert records(ops) == []
    assert audited(ops) == [("operation.rejected", reason, None)]


@in_addition
def test_a_failed_review_names_its_findings(ops: Ops) -> None:
    task, session = ops.session()
    release_pull(ops, task)
    assert told(ops.register(comment(ops, session, outcome="fail", findings=3)).json()) == POSTED
    assert [row[3:5] for row in records(ops)] == [("fail", 3)]


@in_addition
def test_a_feature_pull_request_takes_no_release_record(ops: Ops) -> None:
    task, session = ops.session()
    release_pull(ops, task, release=False)
    assert told(ops.register(comment(ops, session)).json()) == refused("not_release")
    assert records(ops) == []


@in_addition
def test_a_session_whose_task_has_no_link_of_the_pull_request_is_refused(ops: Ops) -> None:
    other_task, _other = ops.session()
    _task, session = ops.session()
    release_pull(ops, other_task)
    assert told(ops.register(comment(ops, session)).json()) == refused("not_preparer")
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


@pytest.mark.parametrize(
    ("switches", "post"), [(IN_ADDITION, True), (None, False)], ids=["records-in-addition", "decide"]
)
def test_the_accepting_path_from_the_session_to_the_page(ops: Ops, post: bool) -> None:
    """The whole accepting path of a release record, each step the real one: the runner's formal check of the comment
    (`checks._schema`: `checks.RELEASE_RECORD`), the kinds the hub's device state says it takes and the facts of the
    registration (`record_fields.taken`, `record_fields.fields`), the hub's registration (H3f release,
    `release_records.decide`, stored by `review_records.record`), the runner's reading of the answer and what the
    pipeline keeps for the executor (`parse_decision`, `record_fields.kept`), the executor's decision whether the
    comment is posted (`release_record.posts`, false while the record alone counts) and its result, and the readers:
    the page's records of the pull request (`store.records_of_pull`, the work of `GET .../records`) and the pull
    request's head records (`store.pull_extension`)."""
    task, session = ops.session()
    repo = release_pull(ops, task)
    given = {"head_sha": HEAD, "type": "release_review", "outcome": "pass", "findings": 0}
    params = {"repo": REPO, "number": 7, "body": "Release review: no findings.", "release_record": given}
    checks._schema(TYPE, params)
    state = ops.fleet.client(ops.device).get("/v1/device/state").json()
    sent = record_fields.fields(TYPE, params, record_fields.taken(state))
    assert sent == {"release_record": facts()}
    body = ops.request(session, TYPE)
    body.update(sent)
    decision = parse_decision(ops.register(body).json())
    assert (decision.state, decision.release_record) == ("accepted", {"accepted": True, "post": post})
    kept = record_fields.kept(TYPE, decision)
    assert runner_record.posts(kept) is post
    assert runner_record.result(kept, posted=post) == {"release_record": {"accepted": True, "posted": post}}
    org = UUID(str(ops.desk.org))
    with ops.hub.pool.connection() as connection:
        page = store.records_of_pull(connection, org, repo, 7)
        head = store.pull_extension(connection, org, REPO, 7, head=HEAD)["head_records"]
    assert [(row.kind, row.head, str(row.session), row.release) for row in page.rows] == [
        ("release", HEAD, session, store.Release("release_review", "pass", 0, "staging"))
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
    assert told(ops.register(comment(ops, session)).json()) == ALONE  # once the row is kept, the record alone counts
    assert records(ops) == STORED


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
    task, session = ops.session()
    release_pull(ops, task)
    assert told(ops.register(comment(ops, session, type="security_review")).json()) == POSTED
    assert told(ops.register(comment(ops, session)).json()) == POSTED
    with ops.hub.pool.connection() as connection:
        found = store.pull_extension(connection, UUID(str(ops.desk.org)), REPO, 7, head=HEAD)["head_records"]
    assert [(item["kind"], item["review"], item["release"]) for item in found] == [
        ("release", None, {"type": "release_review", "outcome": "pass", "findings": 0, "base": "staging"}),
        ("release", None, {"type": "security_review", "outcome": "pass", "findings": 0, "base": "staging"}),
    ]


@in_addition
def test_the_runner_reads_the_answers_of_the_hub(ops: Ops) -> None:
    """The runner's parser reads the hub's real answers, the executor's decision follows them and the session's
    sentence names the reason; the field it sends is the one the hub takes."""
    task, session = ops.session()
    release_pull(ops, task)
    given = {"head_sha": HEAD.upper(), "type": "release_review", "outcome": "pass", "findings": 0}
    params = {"repo": REPO, "number": 7, "body": "Release review: no findings.", "release_record": given}
    sent = runner_record.field(TYPE, params, enabled=True)
    assert sent == {"release_record": facts()}
    assert runner_record.field(TYPE, params, enabled=False) == {}
    assert runner_record.field(TYPE, {**params, "a38_review": True}, enabled=True) == {}
    assert runner_record.field("review.verdict", params, enabled=True) == {}
    body = ops.request(session, TYPE)
    body.update(sent)
    accepted = parse_decision(ops.register(body).json())
    kept = runner_record.kept(accepted.release_record)
    assert kept == {"release_record": {"accepted": True, "post": True}}
    assert runner_record.posts(kept) is True
    assert runner_record.result(kept, posted=True) == {"release_record": {"accepted": True, "posted": True}}
    body = ops.request(session, TYPE)
    body.update(sent)
    refusal = parse_decision(ops.register(body).json())
    assert (refusal.state, refusal.release_record) == ("rejected", {"refused": "release_recorded"})
    assert runner_record.message("release_recorded").startswith("release_record=release_recorded: ")
    body = ops.request(session, TYPE)
    body.update(runner_record.field(TYPE, {**params, "number": 8}, enabled=True))
    unrecorded = parse_decision(ops.register(body).json())
    assert (unrecorded.state, unrecorded.release_record) == ("accepted", {"refused": "not_kept"})
    assert set(runner_record.REFUSED_SENTENCES) == set(release_records.REASONS)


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
    """The reasons of an accepted answer and of a rejection; the audit details list the same with `accepted` and
    `alone` for a stored record."""
    refusing = tuple(reason for reason in release_records.REASONS if reason not in release_records.ACCEPTING)
    found = [tuple(reasons) for reasons in _refused_enums(json.loads(CONTRACT.read_text()))]
    assert found == [release_records.ACCEPTING, refusing]
    audit = CONTRACT.parents[1] / "audit"
    accepted = json.loads((audit / "operation.accepted.json").read_text())["properties"]["release_record"]["enum"]
    rejected = json.loads((audit / "operation.rejected.json").read_text())["properties"]["release_record"]["enum"]
    assert tuple(accepted) == ("accepted", release_records.ALONE, *release_records.ACCEPTING)
    assert tuple(rejected) == refusing
    checked_types = tuple(sorted(checks.RELEASE_TYPES))
    assert checked_types == lists.RELEASE_TYPES
    assert set(lists.RELEASE_OUTCOMES) == checks.RELEASE_OUTCOMES
    assert lists.MAX_RELEASE_FINDINGS == checks.RELEASE_FINDINGS


def test_the_base_is_the_hubs_text_never_a_stored_none() -> None:
    """`hub.core_pull.base` is NOT NULL; a row without it is broken and never stored as the text `None`."""
    assert release_records._base("staging") == "staging"
    with pytest.raises(TypeError, match="base"):
        release_records._base(None)


def test_the_field_for_each_outcome() -> None:
    """The answer of the field `release_record` on the one path of every kind (`review_records.field`)."""
    field = release_records.FIELD
    assert review_records.field(None, field) == {}
    assert review_records.field("accepted", field) == {"release_record": {"accepted": True, "post": True}}
    assert review_records.field("alone", field) == {"release_record": {"accepted": True, "post": False}}
    assert review_records.field("not_kept", field) == {"release_record": {"refused": "not_kept"}}
    assert review_records.field("accepted") == {"review_record": {"accepted": True}}


def test_the_release_statements_read_by_keys(writer: psycopg.Connection[Any], owner: psycopg.Connection[Any]) -> None:
    """ADR-1191: the probe of a release record of a type at a head (`RELEASE_RECORDED`) is one probe of
    `pull_record_release`, its insert a guarded write of the same index, and the records of a head stay one range of
    `pull_record_head` each - no sequential scan, no sort. The pull request has records of many earlier heads: on an
    almost empty table every index costs the same and the plan says nothing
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
    with writer.transaction():
        for setting in ("enable_seqscan", "enable_bitmapscan"):
            writer.execute(f"SET LOCAL {setting} = off")
        explaining: Any = Explaining(writer)
        assert not store.release_recorded(explaining, scene.repo, NUMBER, SCENE_HEAD, "security_review")
        stored = store.insert_record(explaining, new)
        assert store.release_recorded(explaining, scene.repo, NUMBER, SCENE_HEAD, "security_review")
        found = store.head_records(explaining, scene.org, scene.repo, NUMBER, SCENE_HEAD)
    assert stored.record.release == new.release
    assert [item.release for item in found] == [new.release]
    plans = dict(explaining.plans)
    for _query, plan in explaining.plans:
        assert "Seq Scan" not in plan, plan
        assert "Sort" not in plan, plan
    assert "pull_record_release" in plans[store.RELEASE_RECORDED]
    assert "pull_record_head" in plans[store.HEAD_RECORDS]
