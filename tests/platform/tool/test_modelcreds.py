"""`credentials provider list|set|remove|check` (ADR-1027, `agent_platform.modelcreds`) against the hub double: the
records of the family `google` are sealed to the central executors the hub lists, each verified by the tool against
the platform log and the central certificate, as the web client's `core/credentials/central.ts` does; a kept row of
the second program's family `openai` is listed and removable."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from agent_platform import devicereq, modelcreds
from agent_platform.errors import PlatformError
from agent_runner.crypto import central, central_credential
from agent_runner.crypto.encoding import parse_json
from agent_runner.crypto.ids import uuid7
from agent_runner.crypto.keys import Identity
from agent_runner.crypto.log.entries import entry_hash

from .conftest import Tool
from .fakes.relay import opened, relay, respond
from .hubfake import HubFake, Request, User, now_ms_text
from .seeding import assign_device

ROOT = Path(__file__).resolve().parents[3]


@pytest.fixture(autouse=True)
def fast_polls(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(devicereq, "POLL_S", 0.01)


class Records:
    """`/v1/me/model-credentials` of the hub double: it checks the author's signature and the version like
    `agent_hub.model_credentials.store` and keeps the sealed record; `executors` is what `GET` lists."""

    def __init__(self, hub: HubFake) -> None:
        self.hub = hub
        self.stored: dict[str, dict[str, Any]] = {}
        self.executors: list[dict[str, Any]] = []
        self.refusals: list[tuple[int, str]] = []
        self.deleted: list[str] = []
        hub.add_route("GET", r"/v1/me/model-credentials", self.list)
        hub.add_route("PUT", r"/v1/me/model-credentials/(?P<kind>[a-z_]+)", self.put)
        hub.add_route("DELETE", r"/v1/me/model-credentials/(?P<kind>[a-z_]+)", self.delete)

    def list(self, request: Request, body: Any) -> tuple[int, Any]:
        rows = [
            {
                "id": item["id"],
                "kind": kind,
                "version": item["version"],
                "recipients": item["recipients"],
                "usable": True,
                "created_at": item["at"],
                "updated_at": item["at"],
            }
            for kind, item in self.stored.items()
        ]
        return 200, {"credentials": rows, "executors": self.executors}

    def put(self, request: Request, body: Any, kind: str) -> tuple[int, Any]:
        if self.refusals:
            status, code = self.refusals.pop(0)
            return status, {"error": code}
        # the author of a write of the user (`user_author`): the user's identity or the agent's own one (ADR-082)
        writer = body["record"]["header"]["author"]
        assert writer in (request.user, request.agent)
        user = self.hub.users[str(request.user)]
        author = user.identity.sig_public() if writer == user.id else self.hub.agents[str(request.agent)].sig
        header = central_credential.verify(body["record"], author)
        current = self.stored.get(kind)
        version = 0 if current is None else current["version"]
        if body["expected_version"] != version or header["version"] != version + 1:
            return 409, {"error": "version_conflict"}
        assert current is None or header["id"] == current["id"]
        self.stored[kind] = {
            "id": header["id"],
            "version": version + 1,
            "record": body["record"],
            "recipients": central_credential.recipients(header),
            "author": author,
            "at": now_ms_text(),
        }
        return 200, {"version": version + 1}

    def delete(self, request: Request, body: Any, kind: str) -> tuple[int, Any]:
        if self.refusals:
            status, code = self.refusals.pop(0)
            return status, {"error": code}
        if self.stored.pop(kind, None) is None:
            return 404, {"error": "not_found"}
        self.deleted.append(kind)
        return 200, {}


def executor(hub: HubFake, device: str, *, seq: int | None = None, root: Any = None) -> dict[str, Any]:
    """The listed item of a central executor: its X25519 key from the platform log and its central certificate."""
    state = hub.platform_state()
    certified = state.certification(state.devices[device])
    assert certified is not None
    certificate = central.make_certificate(root or hub.root, device=device, seq=seq or len(hub.platform_entries))
    return {"device": device, "kem": certified.kem, "certificate": certificate}


def answering(answer: dict[str, Any]) -> Any:
    """A hook of the hub double that answers `answer` (200)."""
    return lambda body, request: (200, answer)


def central_device(hub: HubFake) -> str:
    device, _seq = hub.certify_device()
    return device


def opened_key(hub: HubFake, records: Records, kind: str, device: str) -> object:
    stored = records.stored[kind]
    body = central_credential.open_(
        stored["record"], stored["author"], device=device, device_kem=hub.platform_devices[device].kem
    )
    return parse_json(body)


def test_the_kinds_are_the_contracts() -> None:
    common = json.loads((ROOT / "contracts/common.json").read_text(encoding="utf-8"))
    assert list(modelcreds.KINDS) == sorted(common["$defs"]["model_credential_kind"]["enum"])
    check = json.loads((ROOT / "contracts/requests/model.check.request.json").read_text(encoding="utf-8"))
    assert list(modelcreds.KINDS) == sorted(check["properties"]["kind"]["enum"])
    # the second program's kinds are owner records under `CK` (the owner decision of 2026-12-14): stored and checked
    # here only for the family `google`; a kept row of `openai` is still listed and removed (`KINDS`)
    assert modelcreds.API_KEY_KINDS == ("google_api_key",)
    assert modelcreds.CHECK_KINDS == ("google_api_key", "google_subscription")


def test_the_second_programs_kinds_are_neither_stored_nor_checked_here(hub: HubFake) -> None:
    """The hub answers a write of the second program's kinds here with `404` (they are records under `CK`): the tool
    offers neither `set` nor `check` for them and refuses them before it asks the hub; `remove` takes a kept row."""
    for kind in ("openai_api_key", "openai_subscription"):
        with pytest.raises(PlatformError) as refused:
            modelcreds.model_set(None, kind, "sk-x")  # type: ignore[arg-type]
        assert refused.value.code == "invalid_argument"
        with pytest.raises(PlatformError) as refused:
            modelcreds.model_check(None, kind, None, 0)  # type: ignore[arg-type]
        assert refused.value.code == "invalid_argument"
    assert not any(request.path.startswith("/v1/me/model-credentials") for request in hub.requests)


def test_set_list_replace_and_remove(tool: Tool, hub: HubFake, account: User) -> None:
    records = Records(hub)
    assert tool.run("credentials", "provider", "list")[1] == {"ok": True, "credentials": [], "central_executors": 0}
    first, second = central_device(hub), central_device(hub)
    records.executors = [executor(hub, first), executor(hub, second)]
    code, stored = tool.run("credentials", "provider", "set", "--kind", "google_api_key", stdin="sk-proj-abc\n")
    assert code == 0, stored
    assert (stored["stored"], stored["kind"], stored["version"]) == (True, "google_api_key", 1)
    assert "sk-proj-abc" not in json.dumps(stored)
    for device in (first, second):
        assert opened_key(hub, records, "google_api_key", device) == {"key": "sk-proj-abc"}
    assert sorted(records.stored["google_api_key"]["recipients"]) == sorted([first, second])
    record_id = records.stored["google_api_key"]["id"]
    # a replacement keeps the record ID and takes the next version
    replaced = tool.run("credentials", "provider", "set", "--kind", "google_api_key", stdin="sk-proj-new")[1]
    assert replaced["version"] == 2
    assert records.stored["google_api_key"]["id"] == record_id
    assert opened_key(hub, records, "google_api_key", first) == {"key": "sk-proj-new"}
    listed = tool.run("credentials", "provider", "list")[1]
    assert listed["central_executors"] == 2
    assert [(row["kind"], row["version"], row["usable"]) for row in listed["credentials"]] == [
        ("google_api_key", 2, True)
    ]
    assert "sk-proj" not in json.dumps(listed)
    records.stored["openai_api_key"] = dict(records.stored["google_api_key"])
    assert tool.run("credentials", "provider", "remove", "--kind", "google_api_key")[1] == {
        "ok": True,
        "removed": True,
        "kind": "google_api_key",
    }
    # gone already: nothing was removed
    assert tool.run("credentials", "provider", "remove", "--kind", "google_api_key")[1]["error"] == "not_found"
    assert records.deleted == ["google_api_key"]
    # a row of the second program's family stored here before the owner decision of 2026-12-14 stays removable
    assert tool.run("credentials", "provider", "remove", "--kind", "openai_api_key")[1] == {
        "ok": True,
        "removed": True,
        "kind": "openai_api_key",
    }
    records.refusals = [(403, "forbidden")]
    assert tool.run("credentials", "provider", "remove", "--kind", "google_api_key")[1]["hub_error"] == "forbidden"


def test_a_conflict_is_tried_once_more_with_a_fresh_list(tool: Tool, hub: HubFake, account: User) -> None:
    records = Records(hub)
    records.executors = [executor(hub, central_device(hub))]
    records.refusals = [(409, "conflict")]
    assert tool.run("credentials", "provider", "set", "--kind", "google_api_key", stdin="AIza-1")[1]["version"] == 1
    records.refusals = [(409, "version_conflict")]
    assert tool.run("credentials", "provider", "set", "--kind", "google_api_key", stdin="AIza-2")[1]["version"] == 2
    # twice in a row: the second refusal stands
    records.refusals = [(409, "conflict"), (409, "conflict")]
    assert tool.run("credentials", "provider", "set", "--kind", "google_api_key", stdin="AIza-3")[1]["hub_error"] == (
        "conflict"
    )
    # any other refusal is not retried
    records.refusals = [(403, "forbidden"), (409, "conflict")]
    assert tool.run("credentials", "provider", "set", "--kind", "google_api_key", stdin="AIza-4")[1]["hub_error"] == (
        "forbidden"
    )
    assert records.stored["google_api_key"]["version"] == 2


def test_keys_and_answers_that_are_refused(tool: Tool, hub: HubFake, account: User) -> None:
    records = Records(hub)
    for key in ("", "  ", "has space", "x" * 4097):
        assert tool.run("credentials", "provider", "set", "--kind", "google_api_key", stdin=key)[1]["error"] == (
            "invalid_argument"
        )
    # a subscription login is not stored by this tool (argparse offers only the API key kinds; the function says so too)
    with pytest.raises(PlatformError) as refused:
        modelcreds.model_set(None, "openai_subscription", "sk-x")  # type: ignore[arg-type]
    assert refused.value.code == "invalid_argument"
    # no central executor: nothing is sealed or sent
    refusal = tool.run("credentials", "provider", "set", "--kind", "google_api_key", stdin="sk-x")[1]
    assert (refusal["error"], refusal["reason"]) == ("no_device", "central_unavailable")
    assert records.stored == {}
    # an answer of another version than the next one
    records.executors = [executor(hub, central_device(hub))]
    hub.hooks[("PUT", "/v1/me/model-credentials/google_api_key")] = lambda body, request: (200, {"version": 7})
    assert tool.run("credentials", "provider", "set", "--kind", "google_api_key", stdin="sk-x")[1]["reason"] == (
        "response_invalid"
    )
    del hub.hooks[("PUT", "/v1/me/model-credentials/google_api_key")]
    # a malformed list
    for item in (
        {"id": 1, "kind": "google_api_key", "version": 1, "usable": True},
        {"id": "x", "kind": "openai_other", "version": 1, "usable": True},
        {"id": "x", "kind": "google_api_key", "version": True, "usable": True},
        {"id": "x", "kind": "google_api_key", "version": "1", "usable": True},
        {"id": "x", "kind": "google_api_key", "version": 0, "usable": True},
        {"id": "x", "kind": "google_api_key", "version": 1, "usable": "yes"},
    ):
        hub.hooks[("GET", "/v1/me/model-credentials")] = answering({"credentials": [item], "executors": []})
        assert tool.run("credentials", "provider", "list")[1]["reason"] == "response_invalid"
    good: dict[str, Any] = {"device": uuid7(), "kem": "k", "certificate": {"cert": {}, "sig": "s"}}
    malformed: tuple[dict[str, Any], ...] = (
        {"credentials": {}, "executors": []},
        {"executors": []},
        {"credentials": ["x"], "executors": []},
        {"credentials": []},
        {"credentials": [], "executors": {}},
        {"credentials": [], "executors": [good, "x"]},
        # the shape of `isListedExecutor` of the web client: device and kem texts, a certificate object
        {"credentials": [], "executors": [{"kem": "k", "certificate": {}}]},
        {"credentials": [], "executors": [{**good, "device": 7}]},
        {"credentials": [], "executors": [{"device": good["device"], "certificate": {}}]},
        {"credentials": [], "executors": [{**good, "kem": None}]},
        {"credentials": [], "executors": [{"device": good["device"], "kem": "k"}]},
        {"credentials": [], "executors": [{**good, "certificate": "c"}]},
    )
    for answer in malformed:
        hub.hooks[("GET", "/v1/me/model-credentials")] = answering(answer)
        assert tool.run("credentials", "provider", "list")[1]["reason"] == "response_invalid", answer
        # nothing is sealed or sent on such an answer
        unsent = tool.run("credentials", "provider", "set", "--kind", "google_api_key", stdin="sk-x")[1]
        assert unsent["reason"] == "response_invalid", answer
    hub.hooks[("GET", "/v1/me/model-credentials")] = answering({"credentials": [], "executors": [good]})
    assert tool.run("credentials", "provider", "list")[1]["central_executors"] == 1


def test_every_central_executor_is_verified_before_anything_is_sealed(tool: Tool, hub: HubFake, account: User) -> None:
    records = Records(hub)
    good = central_device(hub)

    def refused(*items: dict[str, Any]) -> None:
        records.executors = [executor(hub, good), *items]
        answer = tool.run("credentials", "provider", "set", "--kind", "google_api_key", stdin="sk-x")[1]
        assert (answer["error"], answer["reason"]) == ("hub_refused", "device_not_assigned"), answer
        assert records.stored == {}

    other = central_device(hub)
    # a certificate the platform root did not sign
    refused(executor(hub, other, root=Identity.generate().sig))
    # a malformed certificate
    refused({**executor(hub, other), "certificate": {"cert": {}}})
    # a certificate of another device
    refused({**executor(hub, other), "device": good})
    # a device the platform log does not know
    unknown = uuid7()
    refused(
        {
            "device": unknown,
            "kem": executor(hub, other)["kem"],
            "certificate": central.make_certificate(hub.root, device=unknown, seq=len(hub.platform_entries)),
        }
    )
    # a certificate made before the device's certification
    certified = hub.platform_state().devices[other]
    refused(executor(hub, other, seq=certified - 1))
    # another X25519 key than the one the platform log certifies
    refused({**executor(hub, other), "kem": executor(hub, good)["kem"]})
    # a certification that ended
    listed = executor(hub, other)
    head = hub.platform_entries[-1]
    hub._platform_append(
        {
            "seq": len(hub.platform_entries),
            "prev": entry_hash(head),
            "type": "device_decertify",
            "device": other,
            "by": "platform-root",
            "ts": now_ms_text(),
            "v": 1,
        }
    )
    refused(listed)
    # the verified ones alone are sealed to
    records.executors = [executor(hub, good)]
    assert tool.run("credentials", "provider", "set", "--kind", "google_api_key", stdin="sk-x")[1]["version"] == 1
    assert records.stored["google_api_key"]["recipients"] == [good]


def test_check_on_the_central_executor(tool: Tool, hub: HubFake, account: User) -> None:
    _org, _wg, device = assign_device(tool, hub, account)
    assert tool.run("credentials", "provider", "check")[1]["error"] == "invalid_argument"
    # the hub prefers no central executor (none takes device requests): nothing is sent
    refusal = tool.run("credentials", "provider", "check", "--kind", "google_api_key")[1]
    assert (refusal["error"], refusal["reason"]) == ("no_device", "central_unavailable")
    assert [request.query.get("purpose") for request in hub.requests if request.path == "/v1/me/devices"][-1] == (
        "model_access"
    )
    original = hub.r_devices_chosen

    def chosen(request: Request, body: Any) -> tuple[int, Any]:
        status, answer = original(request, body)
        return status, {**answer, "preferred": device} if request.query.get("purpose") == "model_access" else answer

    hub.override("r_devices_chosen", chosen)
    relay(hub).script["model.check"] = [[({"step": "done", "valid": True}, True)]]
    code, checked = tool.run("credentials", "provider", "check", "--kind", "google_api_key", "--wait", "5")
    assert code == 0, checked
    assert (checked["step"], checked["valid"], checked["device_id"]) == ("done", True, device)
    assert opened(hub, checked["request_id"]) == {"kind": "google_api_key"}
    started = tool.run("credentials", "provider", "check", "--kind", "google_api_key", "--wait", "0")[1]
    respond(hub, started["request_id"], {"step": "done", "valid": False}, final=True)
    resumed = tool.run("credentials", "provider", "check", "--request", started["request_id"], "--wait", "0")[1]
    assert (resumed["step"], resumed["valid"]) == ("done", False)
