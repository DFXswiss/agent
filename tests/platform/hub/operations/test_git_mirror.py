"""U-HUB-operations (ADR-4717): the ticket of the Git mirror in the answer of `POST /v1/device/operations` - for the
types that read whole commits, a covered repository, a platform device and an accepted operation -, and the flag the
device's desired state says it with."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import replace
from typing import Any

import pytest

from agent_hub.config import GitMirror
from agent_hub.gitmirror import grant
from agent_hub.operations.device_state import API
from tests.platform.hub.gitmirror.test_settings_and_ticket import claims
from tests.platform.hub.operations.support import NOT_CONTRACT, Ops
from tests.platform.hub.orgs.support import Actor

MIRROR = GitMirror("https://mirror.example:8443", frozenset({"example-org/one"}))
NAMED = {"repo": "Example-Org/One"}


@pytest.fixture
def mirrored(ops: Ops) -> Iterator[Ops]:
    """The scene's hub with a Git mirror and its device as a platform device."""
    ops.desk.execute("UPDATE hub.device SET kind = 'platform', owner_org = NULL WHERE id = %s", ops.device.id)
    state = ops.hub.app.state
    original = state.hub
    state.hub = replace(original, config=replace(original.config, git_mirror=MIRROR))
    yield ops
    state.hub = original


def registered(ops: Ops, op_type: str = "github.checkout", named: Any = NAMED, **options: Any) -> tuple[Any, Any]:
    device: Actor | None = options.pop("device", None)
    _task, session = ops.session(device)
    body = ops.request(session, op_type, device=device, **options)
    if named is not None:
        body["git_mirror"] = named
    response = ops.register(body, device)
    assert response.status_code == 200, response.text
    return body, response.json()


@pytest.mark.parametrize("op_type", sorted(grant.TYPES))
def test_a_read_of_a_covered_repository_gets_a_ticket_for_its_operation(mirrored: Ops, op_type: str) -> None:
    body, answer = registered(mirrored, op_type)
    assert (answer["state"], answer["git_mirror"]["url"]) == ("accepted", MIRROR.origin)
    ticket = claims(answer["git_mirror"]["ticket"], mirrored.hub.config.signer())
    now = int(mirrored.hub.clock().timestamp())
    assert ticket == {
        "v": 1,
        "use": "git.fetch",
        "repo": "example-org/one",
        "device": mirrored.device.id,
        "op": body["operation_id"],
        "exp": now + 300,
    }
    mirrored.hub.clock.advance(30)
    again = mirrored.register(body).json()  # a repetition gets a ticket of its own time
    assert (again["state"], again["replayed"]) == ("accepted", True)
    assert claims(again["git_mirror"]["ticket"], mirrored.hub.config.signer()) == {**ticket, "exp": now + 330}


def test_every_other_registration_is_answered_without_a_ticket(mirrored: Ops) -> None:
    assert registered(mirrored, named=None)[1] == {"state": "accepted"}
    assert registered(mirrored, named={"repo": "example-org/other"})[1] == {"state": "accepted"}
    _body, refused = registered(mirrored, named=None, local_check="rejected", error_code="not_found")
    assert refused == {"state": "rejected", "error_code": "not_found"}


def test_a_device_of_an_organization_gets_no_ticket(mirrored: Ops) -> None:
    assert registered(mirrored, device=mirrored.scene.other_device)[1] == {"state": "accepted"}


def test_without_a_mirror_the_field_is_taken_and_nothing_answered(ops: Ops) -> None:
    assert registered(ops)[1] == {"state": "accepted"}


@pytest.mark.parametrize(
    ("op_type", "named", "options"),
    [
        ("github.comment", NAMED, {}),
        ("github.checkout", NAMED, {"local_check": "rejected", "error_code": "not_found"}),
        ("github.checkout", {"repo": "one"}, {}),
        ("github.checkout", {**NAMED, "ref": "main"}, {}),
    ],
)
def test_the_field_belongs_to_a_passed_read_of_a_commit(
    ops: Ops, op_type: str, named: dict[str, Any], options: dict[str, Any]
) -> None:
    _task, session = ops.session()
    body = {**ops.request(session, op_type, **options), "git_mirror": named}
    response = ops.register(body, extensions=NOT_CONTRACT)
    assert response.status_code == 400, response.text


@pytest.mark.parametrize("op_type", sorted(grant.SESSION_USES))
def test_the_ticket_for_git_data_names_the_session_of_the_hubs_own_row(mirrored: Ops, op_type: str) -> None:
    """ADR-5951: the namespace comes from the session's row, and a repetition opens the same one."""
    task, session = mirrored.session()
    body = {**mirrored.request(session, op_type), "git_session": NAMED}
    first = mirrored.register(body)
    assert first.status_code == 200, first.text
    row = mirrored.desk.rows(
        "SELECT w.org_id, w.id, s.task_id, s.id FROM hub.session AS s JOIN hub.task AS t ON t.id = s.task_id"
        " JOIN hub.workgroup AS w ON w.id = t.wg_id WHERE s.id = %s",
        session,
    )[0]
    assert str(row[2]) == str(task)
    signer, now = mirrored.hub.config.signer(), int(mirrored.hub.clock().timestamp())
    found = claims(first.json()["git_session"]["ticket"], signer)
    assert found == {
        "v": 1,
        "use": grant.SESSION_USES[op_type],
        "repo": "example-org/one",
        "device": mirrored.device.id,
        "op": body["operation_id"],
        "exp": now + 300,
        **dict(zip(("org", "wg", "task", "session"), map(str, row), strict=True)),
    }
    assert "git_mirror" not in first.json()  # each ticket only to a registration that asked for it
    mirrored.hub.clock.advance(30)
    again = mirrored.register(body).json()
    assert again["replayed"] is True
    assert claims(again["git_session"]["ticket"], signer) == {**found, "exp": now + 330}


def test_a_session_gets_no_ticket_for_git_data_outside_its_conditions(mirrored: Ops) -> None:
    def answered(named: Any, device: Actor | None = None, **options: Any) -> Any:
        _task, session = mirrored.session(device)
        body = mirrored.request(session, "github.commit", device=device, **options)
        return mirrored.register(body if named is None else {**body, "git_session": named}, device).json()

    assert answered(None) == {"state": "accepted"}
    assert answered({"repo": "example-org/other"}) == {"state": "accepted"}
    assert answered(NAMED, mirrored.scene.other_device) == {"state": "accepted"}


@pytest.mark.parametrize(
    ("op_type", "named", "options"),
    [
        ("github.rebase", NAMED, {}),
        ("github.commit", NAMED, {"local_check": "rejected", "error_code": "not_found"}),
        ("github.commit", {"repo": "one"}, {}),
        ("github.commit", {**NAMED, "session": "01a2cb43-0000-7000-8000-0000000000f1"}, {}),
    ],
)
def test_the_field_for_git_data_names_a_repository_and_nothing_else(
    ops: Ops, op_type: str, named: dict[str, Any], options: dict[str, Any]
) -> None:
    _task, session = ops.session()
    body = {**ops.request(session, op_type, **options), "git_session": named}
    response = ops.register(body, extensions=NOT_CONTRACT)
    assert response.status_code == 400, response.text


def test_the_desired_state_says_whether_this_device_gets_tickets(mirrored: Ops) -> None:
    def limits(device: Actor) -> dict[str, Any]:
        found = mirrored.fleet.client(device).get("/v1/device/state").json()["limits"]
        return {key: found[key] for key in ("api", "git_mirror")}

    assert API >= 26  # the runner names `git_mirror` to a hub with `limits.api` 24 or more, `git_session` from 26
    assert limits(mirrored.device) == {"api": API, "git_mirror": True}
    assert limits(mirrored.scene.other_device) == {"api": API, "git_mirror": False}
