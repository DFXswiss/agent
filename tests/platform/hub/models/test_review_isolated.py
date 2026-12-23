"""ADR-1882 as amended on 2026-12-23 through the real hub: a base's decided Review 2 model is always startable.

For every base of the shipped policy whose preferred Review 2 model is in effect, and for a task in each case in which
it may not start that reviewer itself - it read production logs (ADR-775 section 3), no record of the family serves it,
no device takes the reviewer -, the platform starts the Review 2 of exactly that model in an isolated review task: on
the organization's record of the family, else on a member's recorded consent, on any device that runs the program. It
is refused with its reason only while the organization has neither a record nor a consent, or no device runs the
program anywhere - never silently and never with another model.

Simulated, as in `test_review_child`: the release's acceptance, the records (rows of `hub.credential`), the devices'
announced features and the pull request rows the hub's reader keeps (`hub.core_pull`, ADR-1137). The registration
(H4b and the child's placement), the order, the decision of the job, the isolated task, its pin, its main session's
placement, its scope and its notices are the hub's own code against PostgreSQL.
"""

from __future__ import annotations

from datetime import timedelta
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import pytest

from agent_hub.automerge.rules import policy
from agent_hub.crypto.ids import uuid7
from agent_hub.db.pool import transaction
from agent_hub.device.features import CAPACITY_MOVE, MODEL_ACCESS_ORDER, TASK_MODEL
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


def _refused_parent(keys: Keys, monkeypatch: pytest.MonkeyPatch, case: str, base: str) -> tuple[str, str]:
    """A first-program task with an open pull request into `base` whose reviewer of the decided model the hub does not
    start, for `case`; its task and session. The registration orders the isolated review."""
    _accepted(monkeypatch, accepted=True)
    task, session, ops = _main(keys)
    _devices(keys, runtime=True)
    _pull(keys, task, base)
    if case == "logs_read":
        _record(keys, keys.bill.scene.writer.id, KIND)
        _logs(keys, task, session)
    elif case == "no_device":
        _record(keys, keys.bill.scene.writer.id, KIND)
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


def _consent(keys: Keys) -> str:
    """The scene's admin holds an own record of the family and consents through the route (03-api.md §4.15b)."""
    admin = keys.bill.scene.admin
    _record(keys, admin.id, KIND)
    org = _desk(keys).org
    answer = admin.browser.put(f"/v1/orgs/{org}/review-consent", json={"family": "openai", "given": True})
    assert answer.status_code == 200, answer.text
    assert answer.json()["consents"][0]["given_at"] is not None
    return str(admin.id)


def _without_owner_record(keys: Keys) -> None:
    """The parent's owner holds no own record of the family (after the parent's refusal)."""
    keys.execute("DELETE FROM hub.credential WHERE owner_id = %s AND kind = %s", keys.bill.scene.writer.id, KIND)


@pytest.mark.parametrize("base", BASES)
@pytest.mark.parametrize("case", CASES)
@pytest.mark.parametrize("access", ["org", "owner", "consent"])
def test_the_decided_model_is_started_for_a_task_that_cannot_start_it(
    keys: Keys, monkeypatch: pytest.MonkeyPatch, base: str, case: str, access: str
) -> None:
    """The path the platform starts: the isolated review of exactly the decided model is ordered, captured as a task of
    the parent's owner pinned to the program, and its main session placed on a device that runs the program - on the
    organization's record, the owner's own record for the owner's own task, or a member's recorded consent."""
    task, session = _refused_parent(keys, monkeypatch, case, base)
    [(review, model, program, reason, state, head, ordered_base, number)] = _ordered(keys, task)
    assert (model, program, reason, state) == (ASTRA, CODEX, case, store.ORDERED)
    assert (head, ordered_base, number) == (HEAD, base, NUMBER)
    _without_owner_record(keys)
    person = None
    if access == "org":
        _org_record(keys)
    elif access == "owner":
        _record(keys, keys.bill.scene.writer.id, KIND)
    else:
        person = _consent(keys)
    if case == "no_device":
        _devices(keys, runtime=False)  # only the parent's device runs the program: the isolated task may use it
    assert _step(keys, review) == store.STARTED
    [(isolated, kind, consented)] = keys.rows(
        "SELECT task_id::text, access, access_person::text FROM hub.review_isolated WHERE id = %s", review
    )
    assert (kind, consented) == (access, person)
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
    assert runs_as == (person or keys.bill.scene.writer.id)
    assert reason_of == store.REASON
    assert device is not None
    [(features,)] = keys.rows("SELECT features FROM hub.device WHERE id = %s", device)
    assert CODEX_RUNTIME in features
    # ADR-775 section 3: the isolated task read no production logs, and nothing of the parent is its own
    assert keys.rows("SELECT count(*) FROM hub.log_query WHERE task_id = %s", isolated) == [(0,)]
    assert (isolated, main) != (task, session)
    # never another model: no isolated review and no reviewer of the base's other model
    assert keys.rows("SELECT count(*) FROM hub.review_isolated WHERE model_id <> %s", ASTRA) == [(0,)]


@pytest.mark.parametrize("base", BASES)
@pytest.mark.parametrize("case", CASES)
def test_without_a_record_or_a_consent_it_is_refused_with_its_reason(
    keys: Keys, monkeypatch: pytest.MonkeyPatch, base: str, case: str
) -> None:
    """Neither the organization's record nor a consent: refused `credential_missing`, the parent's session is told the
    next step, and the next pass starts it once a record exists."""
    task, session = _refused_parent(keys, monkeypatch, case, base)
    [(review, *_rest)] = _ordered(keys, task)
    _without_owner_record(keys)
    # a person's own record without that person's consent never serves another person's task
    _record(keys, keys.bill.scene.admin.id, KIND)
    assert _step(keys, review) == store.REFUSED
    assert keys.rows("SELECT state, refusal, task_id FROM hub.review_isolated WHERE id = %s", review) == [
        ("refused", "credential_missing", None)
    ]
    keys.execute("UPDATE hub.session SET state = 'idle' WHERE id = %s", session)
    with keys.hub.pool.connection() as connection:
        told = [item for item in notices.listed(connection, UUID(keys.device.id), 10) if item["session_id"] == session]
    [notice] = told
    assert "credential_missing" in notice["text"]
    assert "review consent give" in notice["text"]
    _org_record(keys)
    if case == "no_device":
        _devices(keys, runtime=False)
    assert _step(keys, review) == store.STARTED


@pytest.mark.parametrize("case", CASES)
def test_without_any_device_of_the_program_it_is_refused_no_device(
    keys: Keys, monkeypatch: pytest.MonkeyPatch, case: str
) -> None:
    task, _session = _refused_parent(keys, monkeypatch, case, BASES[0])
    [(review, *_rest)] = _ordered(keys, task)
    _without_owner_record(keys)
    _org_record(keys)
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
    _org_record(keys)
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
        assert not out("subagent.request", child_model=ASTRA, child_profile="review")
        assert out("subagent.request", child_model=FABLE, child_profile="review")
        assert out("subagent.request", child_model=ASTRA, child_profile="development")
        assert not out("github.comment", review_once=second)
        assert out("github.comment", review_once=SimpleNamespace(review=True, run="second", head="c" * 40, model=ASTRA))
        assert out("github.comment", review_once=SimpleNamespace(review=True, run="second", head=HEAD, model=FABLE))
        assert out("github.comment", review_once=SimpleNamespace(review=False, run=None, head=None, model=None))
        assert out("github.comment")
        # every other session keeps its scope
        assert not store.out_of_scope(connection, session, SimpleNamespace(type="loki.query"))


def test_a_consent_is_given_and_revoked_by_the_person_only(keys: Keys) -> None:
    """`PUT /v1/orgs/{org}/review-consent`: refused without an own record, given and revoked by the person, audited."""
    admin, org = keys.bill.scene.admin, _desk(keys).org
    path = f"/v1/orgs/{org}/review-consent"
    refused = admin.browser.put(path, json={"family": "openai", "given": True})
    assert refused.status_code == 409
    assert refused.json()["detail"]["reason"] == "no_record"
    _record(keys, admin.id, KIND)
    assert admin.browser.put(path, json={"family": "openai", "given": True}).json()["consenting"] == 1
    assert admin.browser.put(path, json={"family": "openai", "given": True}).json()["consenting"] == 1
    shown = admin.browser.get(path).json()
    assert shown["consents"][0]["holds_record"] is True
    assert admin.browser.put(path, json={"family": "openai", "given": False}).json()["consenting"] == 0
    steps = keys.rows(
        "SELECT detail->>'step' FROM hub.audit WHERE action = 'org.review_consent' AND actor_id = %s ORDER BY seq",
        admin.id,
    )
    assert steps == [("given",), ("revoked",)]
