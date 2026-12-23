"""ADR-1882 as amended on 2026-12-23 through the real hub: a base's decided Review 2 model is always startable.

For every base of the shipped policy whose preferred Review 2 model is in effect, and for a task in each case in which
it could not start that reviewer itself before - it read production logs (ADR-775 section 3), its owner holds no record
of the family, no device takes the reviewer -, the platform starts the Review 2 of exactly that model on the
organization's record of the family: the reviewer as the task's child for the missing record (the owner's decision of
2026-12-23: the organization holds the subscription), an isolated review task on any device that runs the program for
the other two. It is refused with its reason only while the organization holds no record, or no device runs the program
anywhere - never silently, never on a person's own record for another task and never with another model.

Simulated, as in `test_review_child`: the release's acceptance, the records (rows of `hub.credential`), the devices'
announced features and the pull request rows the hub's reader keeps (`hub.core_pull`, ADR-1137). The registration
(H4b and the child's placement), the order, the decision of the job, the isolated task, its pin, its main session's
placement, its scope and its notices are the hub's own code against PostgreSQL.
"""

from __future__ import annotations

import hashlib
from datetime import timedelta
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import pytest

from agent_hub.automerge.rules import policy
from agent_hub.crypto.encoding import b64u_encode
from agent_hub.crypto.ids import uuid7
from agent_hub.db.pool import transaction
from agent_hub.device.features import CAPACITY_MOVE, MODEL_ACCESS_ORDER, TASK_MODEL
from agent_hub.profiles import store as profiles
from agent_hub.reviewisolated import notices, store
from agent_hub.sessions.effects import Effects
from tests.platform.hub.models.support import Keys
from tests.platform.hub.models.test_pinned import _desk, _record
from tests.platform.hub.models.test_review_child import ASTRA, CODEX, CODEX_RUNTIME, FABLE, _accepted, _main, _review
from tests.platform.hub.models.test_review_child_org import _org_record
from tests.platform.hub.orgs.support import new_id

REPO = "dfxswiss/agent"
"""A repository the shipped policy serves (`policy.Loaded.serves`), as the hub keeps its name (lower case)."""
HEAD = "b" * 40
NUMBER = 77
KIND = "openai_subscription"


def _bases() -> list[str]:
    """The bases of the shipped policy that name a preferred Review 2 model (the test makes it in effect)."""
    found = [name for name, base in policy.load().rule.bases.items() if base.review2_preferred is not None]
    assert found, "the shipped policy names no preferred Review 2 model: nothing to start"
    return sorted(found)


BASES = _bases()
CASES = ("logs_read", "credential_missing", "no_device")
ISOLATED = ("logs_read", "no_device")
"""The cases the isolated review task serves; `credential_missing` is served by the organization's record directly."""


def _pull(keys: Keys, task: str, base: str) -> str:
    """An open pull request of `REPO` into `base`, linked to the task as its author's (ADR-1137); the repository's
    row."""
    desk = _desk(keys)
    repo = str(uuid7())
    desk.execute(
        "INSERT INTO hub.core_repo (id, org_id, full_name, listed_at, reader, reconcile_seconds, private)"
        " VALUES (%s, %s, %s, now(), 'ok', 60, false)",
        repo, desk.org, REPO,
    )  # fmt: skip
    desk.execute(
        "INSERT INTO hub.core_pull (id, org_id, repo_id, number, title, author, draft, state, base, head, head_sha,"
        " created_at, updated_at, class, counted, merge_ready, release, read_at, written_by, labels)"
        " VALUES (%s, %s, %s, %s, 'Invented change', 'dev-one', true, 'open', %s, 'feature', %s, now(), now(),"
        " 'draft', true, false, false, now(), 'reconcile', '{}')",
        str(uuid7()), desk.org, repo, NUMBER, base, HEAD,
    )  # fmt: skip
    desk.execute(
        "INSERT INTO hub.core_pull_task (id, org_id, repo_id, number, task_id, role, source, operation_id, at)"
        " VALUES (%s, %s, %s, %s, %s, 'created', 'operation', %s, now())",
        str(uuid7()), desk.org, repo, NUMBER, task, str(uuid7()),
    )  # fmt: skip
    return repo


def _logs(keys: Keys, task: str, session: str) -> None:
    """The task read production logs (a log query that answered, `review_child.LOGS_READ`)."""
    desk = _desk(keys)
    now = desk.hub.clock()
    desk.execute(
        "INSERT INTO hub.log_query (operation_id, attempt, org_id, wg_id, task_id, session_id, owner_id, device_id,"
        " logql, range_start, range_end, row_limit, direction, outcome, entries, started_at, finished_at)"
        " VALUES (%s, 1, %s, %s, %s, %s, %s, %s, '{app=\"api\"}', %s, %s, 100, 'backward', 'ok', 3, %s, %s)",
        new_id(), desk.org, desk.wg, task, session, desk.scene.writer.id, desk.scene.device.id,
        now - timedelta(hours=1), now, now, now,
    )  # fmt: skip


def _devices(keys: Keys, *, runtime: bool, parent_runtime: bool = True) -> None:
    """The features of the scene's two devices: the parent's (`keys.device`) and the other one (`keys.issuer`), each
    with or without the program's runtime; both take a chosen model and remote children."""
    base = [MODEL_ACCESS_ORDER, CAPACITY_MOVE, TASK_MODEL]
    keys.execute(
        "UPDATE hub.device SET features = %s WHERE id = %s",
        [*base, *([CODEX_RUNTIME] * parent_runtime)],
        keys.device.id,
    )
    keys.execute(
        "UPDATE hub.device SET features = %s WHERE id = %s", [*base, *([CODEX_RUNTIME] * runtime)], keys.issuer.id
    )


def _parent(keys: Keys, monkeypatch: pytest.MonkeyPatch, base: str) -> tuple[str, str, Any]:
    """A first-program task with an open pull request into `base`, on devices that both run the program; its task,
    session and operations."""
    _accepted(monkeypatch, accepted=True)
    task, session, ops = _main(keys)
    _devices(keys, runtime=True)
    _pull(keys, task, base)
    return task, session, ops


def _refused_parent(
    keys: Keys, monkeypatch: pytest.MonkeyPatch, case: str, base: str, *, org: bool = True
) -> tuple[str, str]:
    """A first-program task with an open pull request into `base` whose reviewer of the decided model the hub does not
    start, for the isolated `case`; its task and session. With `org` the organization holds the record of the family,
    else only the parent's owner holds an own one (so H4b passes the credential for `no_device`). The registration
    orders the isolated review."""
    task, session, ops = _parent(keys, monkeypatch, base)
    if org:
        _org_record(keys)
    else:
        _record(keys, keys.bill.scene.writer.id, KIND)
    if case == "logs_read":
        _logs(keys, task, session)
    else:
        # the reviewer never starts on its parent's device, and the other device does not run the program
        _devices(keys, runtime=False)
    operation, _answer = _review(ops, session, ASTRA)
    state = ops.operation(operation)[:2]
    assert state == (
        ("denied", "model_not_allowed") if case == "no_device" else ("rejected", "combination_unavailable")
    )
    assert keys.rows("SELECT count(*) FROM hub.session_combination") == [(0,)]  # the parent never got the reviewer
    return task, session


def _ordered(keys: Keys, task: str) -> list[tuple[Any, ...]]:
    return keys.rows(
        "SELECT id::text, model_id, agent_program, reason, state, head_sha, base, number FROM hub.review_isolated"
        " WHERE parent_task_id = %s",
        task,
    )


def _step(keys: Keys, review: str) -> str:
    hub = keys.hub
    with transaction(hub.pool) as connection:
        return store.step(
            connection, UUID(review), hub.clock(), online_seconds=hub.config.device_online_seconds, effects=Effects()
        )


def _reviewer_starts_on_the_organizations_record(keys: Keys, monkeypatch: pytest.MonkeyPatch, base: str) -> None:
    """The case `credential_missing`, solved by the organization's record (the owner's decision of 2026-12-23): the
    owner holds no own record, the organization holds one, and the reviewer of the decided model starts directly as
    the task's child on the second program's subscription; no isolated review is ordered."""
    task, session, ops = _parent(keys, monkeypatch, base)
    _org_record(keys)
    operation, answer = _review(ops, session, ASTRA)
    assert ops.operation(operation)[:2] == ("accepted", None)
    child = str(answer["child_session_id"])
    assert keys.rows(
        "SELECT agent_program, provider_family, access_kind, model_id FROM hub.session_combination"
        " WHERE session_id = %s",
        child,
    ) == [(CODEX, "openai", "subscription", ASTRA)]
    assert _ordered(keys, task) == []


@pytest.mark.parametrize("base", BASES)
@pytest.mark.parametrize("case", CASES)
def test_the_decided_model_is_started_for_a_task_in_every_case(
    keys: Keys, monkeypatch: pytest.MonkeyPatch, base: str, case: str
) -> None:
    """The path the platform starts on the organization's record: for `credential_missing` the reviewer as the task's
    child; for `logs_read` and `no_device` the isolated review of exactly the decided model, captured as a task of the
    parent's owner pinned to the program, its main session placed on a device that runs the program."""
    if case == "credential_missing":
        _reviewer_starts_on_the_organizations_record(keys, monkeypatch, base)
        return
    task, session = _refused_parent(keys, monkeypatch, case, base)
    [(review, model, program, reason, state, head, ordered_base, number)] = _ordered(keys, task)
    assert (model, program, reason, state) == (ASTRA, CODEX, case, store.ORDERED)
    assert (head, ordered_base, number) == (HEAD, base, NUMBER)
    assert _step(keys, review) == store.STARTED
    [(isolated, kind)] = keys.rows("SELECT task_id::text, access FROM hub.review_isolated WHERE id = %s", review)
    assert kind == store.ORG
    [(owner, model_id, by_role)] = keys.rows(
        "SELECT owner_id::text, model_id, model_by_role FROM hub.task WHERE id = %s", isolated
    )
    assert (owner, model_id, by_role) == (keys.bill.scene.writer.id, ASTRA, False)
    [(pinned_program, family, access_kind)] = keys.rows(
        "SELECT agent_program, provider_family, access_kind FROM hub.task_combination WHERE task_id = %s", isolated
    )
    assert (pinned_program, family, access_kind) == (CODEX, "openai", "subscription")
    [(main, runs_as, device, reason_of)] = keys.rows(
        "SELECT s.id::text, s.owner_id::text, s.device_id::text, (SELECT t.reason FROM hub.session_transition t"
        " WHERE t.session_id = s.id AND t.seq = 1) FROM hub.session s WHERE s.task_id = %s AND s.depth = 0",
        isolated,
    )
    assert runs_as == keys.bill.scene.writer.id
    assert reason_of == store.REASON
    assert device is not None
    [(features,)] = keys.rows("SELECT features FROM hub.device WHERE id = %s", device)
    assert CODEX_RUNTIME in features
    # ADR-775 section 3: the isolated task read no production logs, and nothing of the parent is its own
    assert keys.rows("SELECT count(*) FROM hub.log_query WHERE task_id = %s", isolated) == [(0,)]
    assert (isolated, main) != (task, session)
    # never another model: no isolated review and no reviewer of the base's other model
    assert keys.rows("SELECT count(*) FROM hub.review_isolated WHERE model_id <> %s", ASTRA) == [(0,)]


def test_without_the_organizations_record_the_reviewer_is_refused_and_nothing_stands_in(
    keys: Keys, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`credential_missing` without the organization's record: refused with its reason, never another model, and no
    isolated review is ordered (it would run on the same organization's record)."""
    task, session, ops = _parent(keys, monkeypatch, BASES[0])
    operation, _answer = _review(ops, session, ASTRA)
    assert ops.operation(operation)[:2] == ("rejected", "combination_unavailable")
    assert keys.rows("SELECT count(*) FROM hub.session_combination") == [(0,)]
    assert _ordered(keys, task) == []


@pytest.mark.parametrize("base", BASES)
@pytest.mark.parametrize("case", ISOLATED)
def test_without_the_organizations_record_the_isolated_review_is_refused_with_its_reason(
    keys: Keys, monkeypatch: pytest.MonkeyPatch, base: str, case: str
) -> None:
    """No organization's record: refused `credential_missing` - also while the parent's owner holds an own record,
    which never serves the isolated task -, the parent's session is told the next step, and the next pass starts it
    once the organization holds the record."""
    task, session = _refused_parent(keys, monkeypatch, case, base, org=False)
    [(review, *_rest)] = _ordered(keys, task)
    assert _step(keys, review) == store.REFUSED
    assert keys.rows("SELECT state, refusal, task_id FROM hub.review_isolated WHERE id = %s", review) == [
        ("refused", "credential_missing", None)
    ]
    keys.execute("UPDATE hub.session SET state = 'idle' WHERE id = %s", session)
    with keys.hub.pool.connection() as connection:
        told = [item for item in notices.listed(connection, UUID(keys.device.id), 10) if item["session_id"] == session]
    [notice] = told
    assert "credential_missing" in notice["text"]
    assert "program login --org" in notice["text"]
    _org_record(keys)
    assert _step(keys, review) == store.STARTED


@pytest.mark.parametrize("case", ISOLATED)
def test_without_any_device_of_the_program_it_is_refused_no_device(
    keys: Keys, monkeypatch: pytest.MonkeyPatch, case: str
) -> None:
    task, _session = _refused_parent(keys, monkeypatch, case, BASES[0])
    [(review, *_rest)] = _ordered(keys, task)
    _devices(keys, runtime=False, parent_runtime=False)
    assert _step(keys, review) == store.REFUSED
    assert keys.rows("SELECT refusal FROM hub.review_isolated WHERE id = %s", review) == [("no_device",)]
    _devices(keys, runtime=True)
    assert _step(keys, review) == store.STARTED


def test_the_base_model_or_another_profile_orders_nothing(keys: Keys, monkeypatch: pytest.MonkeyPatch) -> None:
    """Only a reviewer of the decided preferred model orders an isolated review: the base's other model and another
    profile take their ordinary path and order nothing."""
    _accepted(monkeypatch, accepted=True)
    task, session, ops = _main(keys)
    _pull(keys, task, BASES[0])
    _logs(keys, task, session)
    _review(ops, session, FABLE)
    _review(ops, session, ASTRA, profile=None)
    assert _ordered(keys, task) == []


def test_the_isolated_task_gets_only_the_pull_request(keys: Keys, monkeypatch: pytest.MonkeyPatch) -> None:
    """The prompt names the pull request, the head, the base and the model and the fixed review prompt of run 2 -
    nothing of the parent; the parent is told the isolated task's ID; the isolated session registers only its scope."""
    task, session = _refused_parent(keys, monkeypatch, "logs_read", BASES[0])
    [(review, *_rest)] = _ordered(keys, task)
    assert _step(keys, review) == store.STARTED
    [(isolated, main, device)] = keys.rows(
        "SELECT i.task_id::text, s.id::text, s.device_id FROM hub.review_isolated i JOIN hub.session s"
        " ON s.task_id = i.task_id AND s.depth = 0 WHERE i.id = %s",
        review,
    )
    keys.execute("UPDATE hub.session SET state = 'idle' WHERE id = ANY(%s::uuid[])", [main, session])
    with keys.hub.pool.connection() as connection:
        listed = notices.listed(connection, UUID(str(device)), 10)
        if str(device) != keys.device.id:
            listed += notices.listed(connection, UUID(keys.device.id), 10)
    prompt = next(item for item in listed if item["session_id"] == main)
    told = next(item for item in listed if item["session_id"] == session)
    assert all(fact in prompt["text"] for fact in (f"{REPO}#{NUMBER}", HEAD, ASTRA))
    assert not any(fact in prompt["text"] for fact in (task, session))
    assert all(fact in told["text"] for fact in (isolated, "logs_read"))
    with keys.hub.pool.connection() as connection:

        def out(kind: str, **fields: Any) -> bool:
            named = {"review_once": None, "child_model": None, "child_profile": None, **fields}
            request = SimpleNamespace(type=kind, **named)
            return store.out_of_scope(connection, main, request)

        second = SimpleNamespace(review=True, run="second", head=HEAD, model=ASTRA)
        assert not any(out(kind) for kind in ("github.get_pull_request", "github.bundle", "task.complete"))
        refused = ("loki.query", "dfx.debug", "mail.send", "web.request", "host.exec", "github.push", "person.request")
        assert all(out(kind) for kind in refused)
        # the reviewer takes the isolated task's own rights (read reach `task`), never a profile of its own
        assert not out("subagent.request", child_model=ASTRA)
        assert out("subagent.request", child_model=FABLE)
        assert out("subagent.request", child_model=ASTRA, child_profile="review")
        assert out("subagent.request", child_model=ASTRA, child_profile="development")
        assert not out("github.comment", review_once=second)
        assert out("github.comment", review_once=SimpleNamespace(review=True, run="second", head="c" * 40, model=ASTRA))
        assert out("github.comment", review_once=SimpleNamespace(review=True, run="second", head=HEAD, model=FABLE))
        assert out("github.comment", review_once=SimpleNamespace(review=False, run=None, head=None, model=None))
        assert out("github.comment")
        # every other session keeps its scope
        assert not store.out_of_scope(connection, session, SimpleNamespace(type="loki.query"))


def test_no_session_of_the_isolated_task_reads_the_parent(keys: Keys, monkeypatch: pytest.MonkeyPatch) -> None:
    """ADR-775 section 3: every session of the isolated task - its main session and the reviewer it starts - has the
    read reach `task`, from the task's own profile (the runner refuses `get_task_messages`, `get_task`, `list_tasks` and
    the whiteboards of any other task), and the hub refuses such a session every device read of another task: the
    parent's task is unknown to it, and it lists no task of the workgroup. The parent's session reads as before."""
    task, session, isolated, main, actor = _isolated(keys, monkeypatch)
    [(child,)] = keys.rows("SELECT id::text FROM hub.session WHERE task_id = %s AND depth = 1", isolated)
    with keys.hub.pool.connection() as connection:
        effective = profiles.effective_many(connection, [main, child])
    assert {name: found.reads if found else None for name, found in effective.items()} == {main: "task", child: "task"}
    client = keys.bill.meter.ops.fleet.client(actor)
    for reader in (main, child):
        assert client.get(f"/v1/device/tasks/{task}?session={reader}").status_code == 404
        assert client.get(f"/v1/device/tasks/{isolated}?session={reader}").status_code == 200
        listed = client.get(f"/v1/device/workgroups/{_desk(keys).wg}/tasks?session={reader}")
        assert (listed.status_code, listed.json()["detail"]["reason"]) == (403, "reach")
    parent = keys.bill.meter.ops.fleet.client(keys.device)
    assert parent.get(f"/v1/device/tasks/{task}?session={session}").status_code == 200
    assert parent.get(f"/v1/device/workgroups/{_desk(keys).wg}/tasks?session={session}").status_code == 200


# --- the hand-over of the record to the pull request's own task ------------------------------------------------------

PULL_TAG = {"epoch": 1, "tag": b64u_encode(hashlib.sha256(b"dfxswiss/agent#77").digest())}
"""The pull request as a device names it in `review_once` (the link tag; the hub never reads repository or number)."""
FORK_AUTHOR = "a-persons-own-login"
"""The pull request's author: a person's own GitHub account that opened it from a fork (DFXswiss/app#2344)."""


RECORD = "<!-- A38-REVIEW:v1 --> the reviewer's record"
"""The body of the handed record; its digest binds the post of the pull request's own task (KONZEPT E-80)."""


def _digest(body: str = RECORD) -> str:
    return hashlib.sha256(body.strip().encode("utf-8")).hexdigest()


def _second(
    *, model: str = ASTRA, defects: int = 0, blocks_merge: bool | None = False, body: str | None = RECORD
) -> dict[str, Any]:
    """`review_once` of an A38 Review 2 record of `HEAD` with the digest of `body` (None: a runner that names none) as
    a current runner names it (ADR-1145, `limits.api` 10)."""
    return {
        "review": True,
        "run": "second",
        "head": HEAD,
        "defects": defects,
        "blocks_merge": blocks_merge,
        "posted": [],
        "pull": PULL_TAG,
        "model": model,
        "record_digest": None if body is None else _digest(body),
    }


def _isolated(keys: Keys, monkeypatch: pytest.MonkeyPatch) -> tuple[str, str, str, str, Any]:
    """A started isolated review of a pull request a person opened from a fork with an own account, for a parent that
    read production logs, whose isolated task's reviewer subagent ran with the decided model (the hub's record,
    `session.model_id`); the parent task and session, the isolated task, its main session and the device actor of that
    session."""
    task, session = _refused_parent(keys, monkeypatch, "logs_read", BASES[0])
    keys.execute("UPDATE hub.core_pull SET author = %s WHERE number = %s", FORK_AUTHOR, NUMBER)
    [(review, *_rest)] = _ordered(keys, task)
    assert _step(keys, review) == store.STARTED
    [(isolated, main, device)] = keys.rows(
        "SELECT i.task_id::text, s.id::text, s.device_id::text FROM hub.review_isolated i JOIN hub.session s"
        " ON s.task_id = i.task_id AND s.depth = 0 WHERE i.id = %s",
        review,
    )
    desk = _desk(keys)
    keys.execute(
        "INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, device_id, parent_session_id, depth, state,"
        " agent_kind, created_at, requested_model, model_id) SELECT %s, task_id, org_id, wg_id, owner_id, device_id,"
        " id, 1, 'requested', agent_kind, created_at, %s, %s FROM hub.session WHERE id = %s",
        str(uuid7()), ASTRA, ASTRA, main,
    )  # fmt: skip
    keys.bill.scene.sessions[main] = (isolated, desk.wg)
    actor = keys.device if device == keys.device.id else keys.issuer
    return task, session, isolated, main, actor


def _comment(keys: Keys, session: str, facts: dict[str, Any], device: Any = None) -> tuple[str, str | None]:
    """Register `github.comment` of an A38 record with `facts` for `session`; its state and error code."""
    ops = keys.bill.meter.ops
    body = ops.request(session, "github.comment", review_once=facts, device=device)
    response = ops.register(body, device=device)
    assert response.status_code == 200, response.text
    state, code = ops.operation(str(body["operation_id"]))[:2]
    return str(state), None if code is None else str(code)


def test_the_isolated_task_hands_its_record_over_and_never_posts_it(
    keys: Keys, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The A38 guard counts only the pull request author's comments: the isolated task's `github.comment` is refused
    and nothing is posted, and the hub keeps the record's facts once it verified the head and the model the isolated
    task's reviewer session ran with (KONZEPT E-80). A record of another head or model is refused without a trace."""
    task, session, isolated, main, device = _isolated(keys, monkeypatch)
    # another model than the decided one: outside the isolated task's scope
    assert _comment(keys, main, _second(model=FABLE), device) == ("denied", "rights_denied")
    assert keys.rows("SELECT handed_at FROM hub.review_isolated WHERE task_id = %s", isolated) == [(None,)]
    # a record without the digest of its text is not kept: nothing would bind the post to the reviewer's text
    assert _comment(keys, main, _second(body=None), device) == ("rejected", store.HANDED_CODE)
    assert keys.rows("SELECT handed_at FROM hub.review_isolated WHERE task_id = %s", isolated) == [(None,)]
    assert _comment(keys, main, _second(defects=2, blocks_merge=True), device) == ("rejected", store.HANDED_CODE)
    [(handed, defects, blocks, digest)] = keys.rows(
        "SELECT handed_at IS NOT NULL, defects, blocks_merge, record_digest FROM hub.review_isolated"
        " WHERE task_id = %s",
        isolated,
    )
    assert (handed, defects, blocks, digest) == (True, 2, True, _digest())
    # the device of the parent's session attests the model for exactly this head
    answer = keys.bill.meter.ops.fleet.client(keys.device).get(f"/v1/device/tasks/{task}")
    assert answer.status_code == 200, answer.text
    assert answer.json()["handed_reviews"] == [{"head_sha": HEAD, "model_id": ASTRA}]
    # the parent's session is told to post the record, read from the isolated task's last answer (after the notice
    # of the start, delivered here)
    keys.execute("UPDATE hub.review_isolated SET told_at = now() WHERE task_id = %s", isolated)
    keys.execute("UPDATE hub.session SET state = 'idle' WHERE id = %s", session)
    with keys.hub.pool.connection() as connection:
        listed = notices.listed(connection, UUID(keys.device.id), 10)
    told = [item["text"] for item in listed if item["session_id"] == session]
    assert any(isolated in text and "get_task_messages" in text and "a38_review" in text for text in told)


def test_the_pull_requests_own_task_posts_the_handed_record_of_a_fork_under_the_author(
    keys: Keys, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A pull request opened from a fork by a person's own account: the pull request's own task posts the handed
    record - its registration is accepted for its own session, whose GitHub identity is the author's - while the
    isolated task's post stays refused, and the parent's post of a record with other facts is refused."""
    task, session, _isolated_task, main, device = _isolated(keys, monkeypatch)
    assert _comment(keys, main, _second(), device) == ("rejected", store.HANDED_CODE)
    # the isolated task's own post stays refused, also when it tries again
    assert _comment(keys, main, _second(), device) == ("rejected", store.HANDED_CODE)
    # another result than the handed record is refused for the parent
    assert _comment(keys, session, _second(defects=1, blocks_merge=True)) == ("rejected", store.HANDED_CODE)
    # the same numbers with another text are refused (KONZEPT E-80: the reviewer's text, not only its numbers), and
    # so is a post that names no digest
    assert _comment(keys, session, _second(body=f"{RECORD} edited")) == ("rejected", store.HANDED_CODE)
    assert _comment(keys, session, _second(body=None)) == ("rejected", store.HANDED_CODE)
    # exactly the handed record passes: the pull request's own task posts it under its own identity
    assert _comment(keys, session, _second(body=f"\n{RECORD}\n")) == ("accepted", None)
    posted = keys.rows(
        "SELECT task_id::text, state FROM hub.operation WHERE type = 'github.comment' AND state = 'accepted'"
    )
    assert posted == [(task, "accepted")]
