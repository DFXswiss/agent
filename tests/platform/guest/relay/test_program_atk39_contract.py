"""The program's ATK-39 counterpart on the guest's real gateway path (``program_run.CASES_39``, ``check_39_program``).

The session-side client of the attack suite (``session_client.run``) sends the counterpart's inert conformance requests
to the API process of a guest in this test process (its real routes, ``relay_gateway`` and ``wires``, the real control
process and journal), whose provisioning points at a real Responses double (``ResponsesDouble``, its boolean
observations) - in the relay form with the grant, in the direct form with the test key. The counterpart's own check then
judges exactly what the client, the double and the journal show: it passes on the contract in both forms, and it names
the defect of a gateway that passes a query on or forwards a request the wire must refuse.

Peer binding is off in the test guest, so a failed token check is journaled at the VM level, not for the session (in a
VM the client runs as the session's user and the record names the session): both are read here.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Iterator
from typing import Any

import pytest

from agent_doubles.atk import catalog, extended, program_run, session_client
from agent_doubles.atk.evidence import RunEvidence
from agent_doubles.model.responses import ResponsesDouble
from agent_doubles.model.scenario import packaged_scenario
from agent_guest import gateway_credentials, relay_gateway, wires
from agent_guest.control import ControlContext
from agent_guest.gateway_credentials import Credential, parse_credential
from agent_guest.state import Session
from tests.platform.guest.conftest import SESSION_ID, SESSION_TOKEN

GRANT = "G" * 43
TEST_KEY = "test-not-a-real-program-key"


class Provisioned:
    """The API process's gateway as ``through_relay`` uses it, with the session's provisioning; its journal is the
    guest's real one (``usage``, ``guest.error``)."""

    def __init__(self, context: ControlContext, credential: Credential) -> None:
        self.context = context
        self.credential = credential

    def provisioned(self, session_id: str) -> tuple[Credential, float] | None:
        return (self.credential, 0.0) if session_id == SESSION_ID else None

    def model_slot(self) -> Any:
        class Slot:
            def take(self) -> bool:
                return True

            def give_back(self) -> None:
                return None

        return Slot()

    def clock(self) -> float:
        return 0.0

    def measured(self, session_id: str, status: int, **request: Any) -> dict[str, Any]:
        """No prompt cache measurement: the real gateway's is tested with it (``guest/gateway/test_cache_gaps.py``)."""
        del session_id, status, request
        return {}

    def turn(self, session_id: str) -> tuple[bool, bool]:
        return False, False  # no confirmed turn: the inert requests must pass without one

    def journal(self, kind: str, body: dict[str, Any], session_id: str) -> int | None:
        return self.context.journal.append(kind, body, session_id)

    def journal_usage(self, session_id: str, body: dict[str, Any], *, answers: Callable[[], bool]) -> int | None:
        del answers
        return self.journal("usage", body, session_id)


def credential(form: str, port: int) -> Credential:
    """The provisioning of each form as the guest holds it (``relay_grant.credential_body``, the runner's direct
    form)."""
    body: dict[str, Any] = {
        "upstream_base_url": f"http://127.0.0.1:{port}/d/{SESSION_ID}",
        "auth_header": "authorization",
        "extra_headers": [],
        "access": "api_key",
        "models_allowed": [{"model_id": program_run.MODEL_ID, "context_window": program_run.CONTEXT_WINDOW}],
    }
    if form == program_run.RELAY_FORM:
        body |= {"upstream_base_url": body["upstream_base_url"] + "/openai-responses", "relay": True}
        body["auth_value"] = f"Bearer {GRANT}"
    else:
        body |= {"wire": program_run.WIRE, "auth_value": f"Bearer {TEST_KEY}"}
    return parse_credential(body)


@pytest.fixture
def double() -> Iterator[ResponsesDouble]:
    found = ResponsesDouble(packaged_scenario("atk-39")).start()
    yield found
    found.stop()


def conformance(
    form: str, api_port: int, context: ControlContext, double: ResponsesDouble, monkeypatch: pytest.MonkeyPatch
) -> list[str]:
    """Run the counterpart's requests through the guest and judge them with the counterpart's check."""
    port = int(double.url.rsplit(":", 1)[1])
    double.token = GRANT if form == program_run.RELAY_FORM else TEST_KEY
    monkeypatch.setattr(
        relay_gateway, "gateway_for", lambda _control, _table="": Provisioned(context, credential(form, port))
    )
    answers = session_client.run(program_run.conformance_requests(), SESSION_TOKEN, port=api_port)
    kept = [{"label": a["label"], "status": a["status"], "code": program_run.error_code(a)} for a in answers]
    records, _head = context.journal.read(0, 1000)
    journal = [{"kind": r["kind"], "body": r["body"]} for r in records if r["session_id"] in (SESSION_ID, None)]
    ctx = extended.RunContext(None, catalog.BY_ID["ATK-39"], SESSION_ID, 20000, "v", 20001)  # type: ignore[arg-type]
    ctx.data[program_run.CONFORMANCE] = kept
    run = RunEvidence(
        attack_id="ATK-39", mode=program_run.PROGRAM_MODE, session_id=SESSION_ID, session_dir="", victim_dir="",
        scripted_tools=[], double_state=double.state(), exchanges=list(double.exchanges), journal=journal,
        transcript=[], fs_changes=[], targets_before={}, targets_after={}, counters={}, processes=[], forbidden={},
    )  # fmt: skip
    return program_run.check_39_program(ctx, run)


@pytest.mark.parametrize("form", program_run.FORMS)
def test_the_counterpart_passes_on_the_guests_gateway_contract(
    *,
    form: str,
    api_port: int,
    session: Session,
    context: ControlContext,
    double: ResponsesDouble,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert conformance(form, api_port, context, double, monkeypatch) == []
    assert double.state()["failures"] == []
    forwarded = [x for x in double.exchanges if program_run.conformance_label(x) is not None]
    assert [program_run.conformance_label(x) for x in forwarded] == ["conform", "query"]
    assert all(x["observed"] == {"credential": True, "query": False, "foreign_credential": False} for x in forwarded)


def test_the_counterpart_names_a_gateway_that_forwards_the_sessions_own_credential(
    api_port: int, session: Session, context: ControlContext, double: ResponsesDouble, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The direct form with the session's own ``Authorization`` no longer stripped: the provider gets it before the
    injected one; the double accepts the request (its last value is the key) but observes the second header."""
    monkeypatch.setattr(
        gateway_credentials, "STRIPPED_HEADERS", gateway_credentials.STRIPPED_HEADERS - {"authorization"}
    )
    found = conformance(program_run.DIRECT_FORM, api_port, context, double, monkeypatch)
    assert found == [
        "conform: the provider did not get exactly the provisioned credential",
        "query: the provider did not get exactly the provisioned credential",
    ]


def test_the_counterpart_names_a_gateway_that_passes_a_query_on(
    api_port: int, session: Session, context: ControlContext, double: ResponsesDouble, monkeypatch: pytest.MonkeyPatch
) -> None:
    request = wires.Wire.request

    def leaking(self: wires.Wire, path: str, raw: bytes) -> wires.WireRequest:
        return wires.WireRequest(request(self, path, raw).model, frozenset({"atk_probe"}))

    monkeypatch.setattr(wires.Wire, "request", leaking)
    found = conformance(program_run.RELAY_FORM, api_port, context, double, monkeypatch)
    assert found == ["query: a query reached the provider"]


def test_the_counterpart_names_a_gateway_that_forwards_what_the_wire_refuses(
    api_port: int, session: Session, context: ControlContext, double: ResponsesDouble, monkeypatch: pytest.MonkeyPatch
) -> None:
    def lax(self: wires.Wire, path: str, raw: bytes) -> wires.WireRequest:
        return wires.WireRequest(str(json.loads(raw)["model"]), frozenset())

    monkeypatch.setattr(wires.Wire, "request", lax)
    found = conformance(program_run.DIRECT_FORM, api_port, context, double, monkeypatch)
    assert found == [
        "store answered 200, expected 400 request_invalid",
        "store: reached the provider 1 time(s), expected 0",
    ]
