"""U-HUB-models: a Review 2 reviewer goes only to a device that opens a subscription it can use, whichever program its
task runs and whichever subscription kind serves it (ADR-1882 as amended on 2026-12-27, Review 2 of #4167).

The task runs the second program. Its reviewer on the preferred model keeps the task's own combination and stores none
(`review_child.Kept`); its reviewer on the base's model runs the first program on a combination of its own
(`review_child.on_first`). Two devices fit both; the organization's one usable subscription opens on one of them alone.
"""

from __future__ import annotations

import json
from typing import Any

import pytest

from agent_hub import subscription_kinds
from agent_hub.device.features import CAPACITY_MOVE, MODEL_ACCESS_ORDER, SUBAGENT_BESIDE, SUBAGENT_RETRY
from tests.platform.hub.models.support import Keys
from tests.platform.hub.models.test_access import T0, org_credential
from tests.platform.hub.models.test_pinned import CODEX_KEY, CODEX_LOGIN, _desk, _order, _pinned, _put, _record
from tests.platform.hub.models.test_program_choice import _one_vm_per_task
from tests.platform.hub.models.test_review_child import (
    ASTRA,
    CODEX,
    CODEX_RUNTIME,
    FABLE,
    ROOM,
    _accepted,
    _attempts_of,
    _features,
    _review,
)
from tests.platform.hub.models.test_review_child_org import KIND, _wrap
from tests.platform.kind_cases import each_kind

FEATURES = (MODEL_ACCESS_ORDER, CAPACITY_MOVE, SUBAGENT_RETRY, SUBAGENT_BESIDE, CODEX_RUNTIME, "child.program")


def _second_program_task(
    keys: Keys, monkeypatch: pytest.MonkeyPatch, kind: str, *, own_keys: bool = False
) -> tuple[str, str, Any]:
    """A task of the second program whose main session works on the scene's device, two devices with room for a child
    that announced the same, and the organization's records: one of `kind` its reviewer can use, and one of the second
    program for the main session. `own_keys`: no subscription at all, but the owner's API key of every program, on
    which the task runs. Task, session, operations."""
    _accepted(monkeypatch, accepted=True)
    desk = _desk(keys)
    keys.execute("DELETE FROM hub.credential WHERE kind = ANY(%s)", ["claude_subscription", KIND])
    for device in (keys.device, keys.issuer):
        _features(keys, device, *FEATURES)
        desk.online(device, ROOM)
        desk.set_capacity(device, ROOM)
    assert _put(keys, CODEX_KEY if own_keys else CODEX_LOGIN).status_code == 200
    if own_keys:
        for entry in subscription_kinds.BY_PROGRAM.values():
            _record(keys, keys.bill.scene.writer.id, entry.api_key_kind)
    else:
        org_credential(keys, desk.org, KIND, primary=True)
    if kind != KIND and not own_keys:
        record = org_credential(keys, desk.org, kind)
        keys.execute(
            "INSERT INTO hub.subscription_use (credential_id, owner_id, pool, orgs, set_at)"
            " VALUES (%s, %s, false, %s::jsonb, %s)"
            " ON CONFLICT (credential_id) DO UPDATE SET orgs = EXCLUDED.orgs",
            record, desk.org, json.dumps([desk.org]), T0,
        )  # fmt: skip
    _wrap(keys, keys.device, keys.issuer)
    task, session = desk.started()
    assert _pinned(keys, task) == [(CODEX, "openai", "api_key" if own_keys else "subscription")]
    desk.walk(session, "vm_assigning", "prompt_delivering", "working")
    keys.bill.scene.sessions[session] = (task, desk.wg)
    return task, session, keys.bill.meter.ops


def _opens_only(keys: Keys, device: Any) -> None:
    """Only `device` keeps the organization's credential key."""
    keys.execute("DELETE FROM hub.key_wrap WHERE scope = 'cred' AND scope_id = %s", _desk(keys).org)
    _wrap(keys, device)


def _reviewer(keys: Keys, ops: Any, session: str, kind: str) -> str:
    """The reviewer `kind` serves: on the preferred model for the second program, on the base's for the first."""
    operation, answer = _review(ops, session, ASTRA if kind == KIND else FABLE)
    assert ops.operation(operation)[:2] == ("accepted", None)
    return str(answer["child_session_id"])


def _runs(keys: Keys, child: str, kind: str) -> None:
    """The reviewer keeps its model, and stores a combination only when it is not its task's."""
    [(model,)] = keys.rows("SELECT requested_model FROM hub.session WHERE id = %s", child)
    stored = keys.rows("SELECT agent_program FROM hub.session_combination WHERE session_id = %s", child)
    assert (model, stored) == ((ASTRA, []) if kind == KIND else (FABLE, [("claude-code",)]))
    assert keys.rows("SELECT reason FROM hub.review2_fallback") == []


@pytest.mark.parametrize("opens", ["parent", "other"])
@each_kind()
def test_a_reviewer_starts_only_where_its_subscription_opens(
    keys: Keys, monkeypatch: pytest.MonkeyPatch, subscription_kind: str, opens: str
) -> None:
    """The first placement: the other device is empty and the parent's carries the task's session, but the one that
    does not open the subscription gets no reviewer, whichever of the two it is."""
    _task, session, ops = _second_program_task(keys, monkeypatch, subscription_kind)
    only = keys.device if opens == "parent" else keys.issuer
    _opens_only(keys, only)
    child = _reviewer(keys, ops, session, subscription_kind)
    assert keys.rows("SELECT device_id::text FROM hub.session WHERE id = %s", child) == [(only.id,)]
    _runs(keys, child, subscription_kind)


@pytest.mark.parametrize("opens", [True, False])
@each_kind()
def test_the_next_attempt_of_a_reviewer_goes_only_where_its_subscription_opens(
    keys: Keys, monkeypatch: pytest.MonkeyPatch, subscription_kind: str, opens: bool
) -> None:
    """A retry judges the devices again: the parent's device refused the reviewer for lack of capacity. The other one
    takes the attempt while it opens the subscription; once it does not, the attempt waits for the parent's instead of
    starting where its access would be refused, and the sweep leaves it there as well."""
    from agent_hub.scheduler import jobs  # noqa: PLC0415

    task, session, ops = _second_program_task(keys, monkeypatch, subscription_kind)
    _opens_only(keys, keys.device)
    child = _reviewer(keys, ops, session, subscription_kind)
    if opens:
        _wrap(keys, keys.issuer)
    desk = _desk(keys)
    keys.bill.scene.sessions[child] = (task, desk.wg)
    desk.walk(child, "vm_assigning")
    full = {**ROOM, "memory_free_mib": 0}
    desk.online(keys.device, full)
    desk.set_capacity(keys.device, full)
    desk.transition(child, "failed", "capacity_exhausted")
    [(attempt, device)] = _attempts_of(keys, child)
    assert device == (keys.issuer.id if opens else None)
    _runs(keys, attempt, subscription_kind)
    if not opens:
        jobs.sweep(keys.hub.app.state.hub)
        assert _attempts_of(keys, child) == [(attempt, None)]


def _refused(keys: Keys, task: str, child: str) -> tuple[str, list[tuple[str, str | None]]]:
    """The device of `child` refuses it for lack of capacity: the ID of the other device, and the attempts."""
    desk = _desk(keys)
    keys.bill.scene.sessions[child] = (task, desk.wg)
    [(device,)] = keys.rows("SELECT device_id::text FROM hub.session WHERE id = %s", child)
    placed, other = (keys.device, keys.issuer) if device == keys.device.id else (keys.issuer, keys.device)
    desk.walk(child, "vm_assigning", device=placed)
    desk.transition(child, "failed", "capacity_exhausted", device=placed)
    return other.id, _attempts_of(keys, child)


@each_kind()
def test_the_next_attempt_of_a_reviewer_on_an_api_key_keeps_that_key(
    keys: Keys, monkeypatch: pytest.MonkeyPatch, subscription_kind: str
) -> None:
    """The owner has only API keys: the attempt of a reviewer of either program runs on the key its first one had and
    is never turned to a subscription nobody holds."""
    task, session, ops = _second_program_task(keys, monkeypatch, subscription_kind, own_keys=True)
    child = _reviewer(keys, ops, session, subscription_kind)
    stored = "SELECT access_kind FROM hub.session_combination WHERE session_id = %s"
    expected = [] if subscription_kind == KIND else [("api_key",)]
    assert keys.rows(stored, child) == expected
    other, [(attempt, device)] = _refused(keys, task, child)
    assert device == other
    _runs(keys, attempt, subscription_kind)
    assert keys.rows(stored, attempt) == expected
    assert _order(keys, attempt)[:2] == ("api_key", "own")


@pytest.mark.parametrize("gone", ["access", "device", None])
def test_a_retry_in_a_test_workgroup_never_falls_back_to_the_first_program(
    keys: Keys, monkeypatch: pytest.MonkeyPatch, gone: str | None
) -> None:
    """The one VM of the task holds the sessions of one program (ADR-112, ADR-3028), so a reviewer whose access is gone
    or that no device could ever start ends there, as its request would be denied; one with both gets its attempt."""
    task, session, ops = _second_program_task(keys, monkeypatch, KIND)
    _one_vm_per_task(keys)
    child = _reviewer(keys, ops, session, KIND)
    if gone == "access":
        keys.execute("DELETE FROM hub.credential WHERE kind = %s", KIND)
    if gone == "device":  # only the parent's opens it, and its runner starts no child placed there later
        _opens_only(keys, keys.device)
        _features(keys, keys.device, *(name for name in FEATURES if name != SUBAGENT_BESIDE))
    _other, attempts = _refused(keys, task, child)
    if gone is None:
        [(attempt, _device)] = attempts
        _runs(keys, attempt, KIND)
    else:
        assert attempts == []
    assert keys.rows("SELECT state FROM hub.session WHERE id = %s", child) == [("failed",)]
    assert keys.rows("SELECT count(*) FROM hub.session_combination") == [(0,)]
    assert keys.rows("SELECT reason FROM hub.review2_fallback") == []


def test_a_kept_reviewer_no_device_opens_a_subscription_for_falls_back_to_the_first_program(
    keys: Keys, monkeypatch: pytest.MonkeyPatch
) -> None:
    """No device that could start the reviewer opens the task's subscription kind: the reviewer runs the base's model
    on the first program with a combination of its own, since the task's pin does not allow that model."""
    task, session, ops = _second_program_task(keys, monkeypatch, "claude_subscription")
    keys.execute("DELETE FROM hub.credential WHERE kind = %s", KIND)
    operation, answer = _review(ops, session, ASTRA)
    assert ops.operation(operation)[:2] == ("accepted", None)
    child = str(answer["child_session_id"])
    assert keys.rows(
        "SELECT s.requested_model, c.agent_program FROM hub.session s"
        " JOIN hub.session_combination c ON c.session_id = s.id WHERE s.id = %s",
        child,
    ) == [(FABLE, "claude-code")]
    assert keys.rows("SELECT reason FROM hub.review2_fallback WHERE task_id = %s", task) == [("credential",)]


def test_the_next_attempt_of_a_kept_reviewer_without_an_access_falls_back_to_the_first_program(
    keys: Keys, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The task's subscription is gone when the attempt is made: the attempt runs the base's model on the first program
    with a combination of its own, as a request would now."""
    task, session, ops = _second_program_task(keys, monkeypatch, "claude_subscription")
    child = _reviewer(keys, ops, session, KIND)
    desk = _desk(keys)
    keys.bill.scene.sessions[child] = (task, desk.wg)
    [(device,)] = keys.rows("SELECT device_id::text FROM hub.session WHERE id = %s", child)
    placed = keys.device if device == keys.device.id else keys.issuer
    desk.walk(child, "vm_assigning", device=placed)
    keys.execute("DELETE FROM hub.credential WHERE kind = %s", KIND)
    desk.transition(child, "failed", "capacity_exhausted", device=placed)
    [(attempt, _device)] = _attempts_of(keys, child)
    assert keys.rows("SELECT requested_model FROM hub.session WHERE id = %s", attempt) == [(FABLE,)]
    assert keys.rows("SELECT agent_program FROM hub.session_combination WHERE session_id = %s", attempt) == [
        ("claude-code",)
    ]
    assert keys.rows("SELECT reason FROM hub.review2_fallback WHERE task_id = %s", task) == [("credential",)]
