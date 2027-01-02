"""The steps of production an agent with full access takes with its own key (ADR-5312, `agent_platform.ownkey`), as the
agent runs them through the tool against the hub double: the approval key, the deploy signature, the release approval
with the request of the GitHub approval, and the canary.

No command reads a terminal, a key file or a browser. The double verifies as the hub does: the proof with the agent's
key over the statement of its own challenge, the SSHSIG with the agent's key over exactly the text, and that the agent
stored its signature entry before it approves. The tool signs a challenge only when it names the tool's own values."""

from __future__ import annotations

import hashlib
import json
import secrets
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any, cast

import pytest
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey

from agent_hub.deploy import mailbox, sshsig
from agent_platform import deploy, devicereq, ownkey
from agent_runner.crypto import agent as agent_format
from agent_runner.crypto.deploy import approval
from agent_runner.crypto.encoding import b64u_decode, b64u_encode, canonical, format_time
from agent_runner.crypto.ids import uuid7
from agent_runner.crypto.keys import x25519_public_raw
from agent_runner.crypto.log import verify
from agent_runner.crypto.log.vectors import ORG, access_builder, sig_pk
from agent_runner.crypto.request import open_request

from .conftest import Tool
from .fakes.deploy import UUID, state_of
from .hubfake import HubFake, Json, Request, User, now_ms_text
from .test_deploy_sign import Device, request_text
from .test_release_request import PULL, Gate, release_text


class Steps:
    """The hub's side of the agent's proofs, its approval key and its release approvals."""

    def __init__(self, hub: HubFake) -> None:
        self.hub = hub
        self.asked: dict[str, Json] = {}
        self.keys: set[str] = set()
        self.approved: list[Json] = []
        self.reviews: list[Json] = []
        self.change: Json = {}
        """Fields of the next challenge the hub answers otherwise than the act asks."""
        hub.add_route("POST", r"/v1/me/approval-passkeys/register/begin", self.begin)
        hub.add_route("POST", r"/v1/me/approval-passkeys/register/finish", self.finish)
        hub.add_route("DELETE", r"/v1/me/approval-passkeys/(?P<credential>[A-Za-z0-9_-]+)", self.retire)
        hub.add_route("POST", rf"/v1/workgroups/(?P<wg>{UUID})/release-approvals", self.approve)

    def key(self, request: Request) -> bytes:
        return self.hub.agents[str(request.agent)].sig

    def said(self, request: Request, act: str, target: str, content: bytes) -> Json:
        said = {
            "proof_id": uuid7(),
            "act": act,
            "agent": str(request.agent),
            "challenge": b64u_encode(secrets.token_bytes(32)),
            "content": b64u_encode(hashlib.sha256(content).digest()),
            "expires": format_time(datetime.now(UTC) + timedelta(minutes=5)),
            "person": str(request.user),
            "target": target,
            **self.change,
        }
        self.asked[said["proof_id"]] = said
        return said

    def proven(self, request: Request, proof: Json) -> Json | None:
        """The challenge the agent's signature verifies over, taken once."""
        said = self.asked.pop(str(proof.get("proof_id")), None)
        if said is None:
            return None
        text = agent_format.act_text(
            act=said["act"],
            agent_id=said["agent"],
            challenge=b64u_decode(said["challenge"]),
            content=b64u_decode(said["content"]),
            expires=said["expires"],
            person=said["person"],
            target=said["target"],
        )
        agent_format.verify_text(self.key(request), proof["signature"], text)
        return said

    def begin(self, request: Request, body: Json) -> tuple[int, Any]:
        if body != {"own_key": True}:
            return 400, {"error": "request_invalid"}
        line = sshsig.ed25519_key_line(self.key(request))
        content = canonical({"agent": str(request.agent), "key": line, "person": str(request.user)})
        return 200, {"proof": self.said(request, ownkey.KEY_ADD, str(request.agent), content)}

    def credential(self, request: Request) -> str:
        return b64u_encode(hashlib.sha256(sshsig.ed25519_key_blob(self.key(request))).digest())

    def finish(self, request: Request, body: Json) -> tuple[int, Any]:
        if set(body) != {"proof_id", "signature"} or self.proven(request, body) is None:
            return 400, {"error": "challenge_mismatch"}
        self.keys.add(self.credential(request))
        return 200, {"credential_id": self.credential(request)}

    def retire(self, request: Request, body: Any, credential: str) -> tuple[int, Any]:
        if credential not in self.keys:
            return 404, {"error": "not_found"}
        self.keys.discard(credential)
        return 200, {}

    def approve(self, request: Request, body: Json, wg: str) -> tuple[int, Any]:
        text = str(body["text"])
        ident = mailbox.request_id(text)
        org = next(org.id for org in self.hub.orgs.values() if wg in org.log.state.workgroups)
        if "signature" not in body:
            if set(body) != {"target", "seq", "text", "proposal_sig"}:
                return 400, {"error": "request_invalid"}
            return 200, {"proof": self.said(request, ownkey.APPROVE, f"{org}/{ident}", text.encode("ascii"))}
        if self.credential(request) not in self.keys:
            return 400, {"error": "credential_invalid"}
        key = self.key(request)
        sshsig.verify_ed25519(sshsig.blob_of_armored(body["signature"]), text.encode("ascii"), key, sshsig.NS_PRD)
        fingerprint = sshsig.key_fingerprint_of(body["signature"])
        mine = {"fingerprint": fingerprint, "request": ident}
        entries = state_of(self.hub).entries.get(str(body["target"]), [])
        if not any(entry["header"]["kind"] == "signature" and entry["header"]["meta"] == mine for entry in entries):
            return 409, {"error": "conflict", "detail": {"reason": "signature_undelivered"}}
        said = self.proven(request, body["agent_proof"])
        if said is None or said["target"] != f"{org}/{ident}":
            return 400, {"error": "challenge_mismatch"}
        self.approved.append({**body, "said": said})
        if "review" in body:
            self.reviews.append(body["review"])
        given = {"fingerprint": fingerprint, "person_id": str(request.user), "at": now_ms_text()}
        return 200, {
            "request_id": ident,
            "pull": PULL,
            "approvals": [given],
            "count": 1,
            "state": "ordered",
            "merge_request": {"origin": "release"},
            "github_approval": {"state": "waiting", "reason": None, "at": None},
        }


@pytest.fixture
def steps(hub: HubFake) -> Steps:
    return Steps(hub)


def registered(tool: Tool) -> Json:
    code, answer = tool.run("release", "key-register")
    assert code == 0, answer
    return answer


def test_the_agent_registers_and_retires_its_own_key(tool: Tool, hub: HubFake, account: User, steps: Steps) -> None:
    answer = registered(tool)
    [agent] = [row for row in hub.agents.values() if row.user == account.id and row.state == "active"]
    blob = sshsig.ed25519_key_blob(agent.sig)
    assert answer["fingerprint"] == sshsig.fingerprint(blob)
    assert answer["credential_id"] == b64u_encode(hashlib.sha256(blob).digest())
    assert answer["line"] == f'<principal> namespaces="dfx-deploy-prd" {sshsig.ed25519_key_line(agent.sig)}'
    assert steps.keys == {answer["credential_id"]}
    assert steps.asked == {}  # the challenge was taken
    code, retired = tool.run("release", "key-retire")
    assert (code, retired["retired"], steps.keys) == (0, answer["credential_id"], set())


@pytest.mark.parametrize(
    "change",
    [
        {"act": "release_approve"},
        {"target": uuid7()},
        {"person": uuid7()},
        {"agent": uuid7()},
        {"content": b64u_encode(hashlib.sha256(b"another key").digest())},
        {"expires": format_time(datetime.now(UTC) - timedelta(seconds=1))},
        {"challenge": "short"},
        {"more": "field"},
    ],
)
def test_the_tool_signs_no_challenge_that_names_another_act(
    tool: Tool, hub: HubFake, account: User, steps: Steps, change: Json
) -> None:
    """What the tool signs it builds itself: a challenge for another act, target, person, agent or content, an ended
    one or one out of form is `response_invalid`, and nothing is signed or registered."""
    steps.change = change
    code, refused = tool.run("release", "key-register")
    assert (code, refused["error"], refused["reason"]) == (1, "hub_refused", "response_invalid"), refused
    assert steps.keys == set()
    assert b'"signature"' not in b"".join(hub.bodies)


def test_the_agent_signs_a_deploy_request_with_its_own_key(
    tool: Tool, hub: HubFake, account: User, steps: Steps
) -> None:
    device = Device(tool, hub, account)
    text = request_text()
    rid = device.propose(text)
    fingerprint = registered(tool)["fingerprint"]
    code, signed = tool.run("deploy", "sign-own", rid)  # no terminal, no key file, no confirmation
    assert code == 0, signed
    assert (signed["stored"], signed["seq"], signed["request_id"], signed["target"]) == (True, 2, rid, device.id)
    assert signed["fingerprint"] == fingerprint
    stored = device.entries[-1]
    assert stored["header"]["meta"] == {"fingerprint": fingerprint, "request": rid}
    [agent] = [row for row in hub.agents.values() if row.user == account.id and row.state == "active"]
    armored = str(device.device_body(stored)["sig"])
    sshsig.verify_ed25519(sshsig.blob_of_armored(armored), text.encode("ascii"), agent.sig, sshsig.NS_PRD)
    # only the sealed signature left the computer
    assert text.encode() not in b"".join(hub.bodies)
    # a request the approval page refuses is refused here as well, and nothing is stored
    before = len(device.entries)
    device.deployed(rid)
    code, refused = tool.run("deploy", "sign-own", rid)
    assert (code, refused["error"], refused["reason"]) == (1, "deploy_refused", "request_deployed")
    code, refused = tool.run("deploy", "sign-own", "0" * 64)
    assert (code, refused["error"]) == (1, "not_found")
    assert len(device.entries) == before + 1


def test_the_own_key_of_the_agent_signs_a_request_once_whoever_counts_the_entry(
    tool: Tool, hub: HubFake, account: User, steps: Steps, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADR-5312 section 6: the mailbox holds one signature entry of the agent's own key per request. A reader whose
    logs do not prove the agent counts no signature of it, and the key has signed the request all the same."""
    monkeypatch.setattr(deploy, "_agents", lambda _account, _org: lambda _raw: False)
    device = Device(tool, hub, account)
    rid = device.propose(request_text())
    fingerprint = registered(tool)["fingerprint"]
    code, signed = tool.run("deploy", "sign-own", rid)
    assert (code, signed["seq"], signed["signatures"]) == (0, 2, 1), signed
    code, again = tool.run("deploy", "sign-own", rid)
    assert (code, again["error"], again["reason"]) == (1, "deploy_refused", "key_signed"), again
    kinds = [(entry["header"]["kind"], entry["header"]["meta"].get("fingerprint")) for entry in device.entries]
    assert kinds == [("proposal", None), ("signature", fingerprint)]


def test_a_log_the_reader_could_not_read_is_named_as_that_and_never_as_the_agents_fault() -> None:
    """ADR-5312 section 9: while a log of the user could not be read (the hub did not answer), the reader counts no key
    of an agent, and says why: `log_unavailable`, never `agent_unproven`. A key of no agent is judged as before."""
    state = verify.verify_log(access_builder().entries, sig_pk("alice")).state

    class Reader:
        def __init__(self, logs: list[Any] | None) -> None:
            self.logs = logs

        def org_log(self, org: str) -> Any:
            return SimpleNamespace(state=state)

        def all_user_logs(self) -> list[Any] | None:
            return self.logs

    bot = b64u_decode(sig_pk("bot"))
    unread = deploy._agents(cast(Any, Reader(None)), ORG)
    with pytest.raises(approval.Refused) as refused:
        unread(bot)
    assert refused.value.code == "log_unavailable"
    assert unread(b"\x01" * 32) is None
    read = deploy._agents(cast(Any, Reader([SimpleNamespace(state=state)])), ORG)
    assert read(bot) is True


def approve(tool: Tool, gate: Gate) -> tuple[int, Json]:
    return tool.run("release", "approve", f"--wg={gate.wg}", f"--pull={PULL}")


def test_the_agent_approves_a_release_with_its_own_key(tool: Tool, hub: HubFake, account: User, steps: Steps) -> None:
    gate = Gate(tool, hub, account)
    text = release_text()
    gate.propose(text)
    ident = mailbox.request_id(text)
    fingerprint = registered(tool)["fingerprint"]
    code, answer = approve(tool, gate)
    assert code == 0, answer
    assert (answer["request_id"], answer["state"], answer["count"]) == (ident, "ordered", 1)
    assert (answer["fingerprint"], answer["pull"], answer["review"]) == (fingerprint, PULL, False)
    [sent] = steps.approved
    assert set(sent) == {"target", "seq", "text", "proposal_sig", "signature", "agent_proof", "said"}
    assert (sent["target"], sent["seq"], sent["text"]) == (gate.id, 1, text)
    assert sent["said"]["act"] == "release_approve"
    # its signature entry stands in the device's mailbox, once, also after a second approval
    entries = state_of(hub).entries[gate.id]
    mine = [entry for entry in entries if entry["header"]["kind"] == "signature"]
    assert [entry["header"]["meta"] for entry in mine] == [{"fingerprint": fingerprint, "request": ident}]
    assert approve(tool, gate)[0] == 0
    assert len([entry for entry in state_of(hub).entries[gate.id] if entry["header"]["kind"] == "signature"]) == 1


def test_the_approval_carries_the_review_the_agent_signed_itself(
    tool: Tool, hub: HubFake, account: User, steps: Steps, monkeypatch: pytest.MonkeyPatch
) -> None:
    """With a central executor whose keys the verified logs confirm, the approval hands in the sealed request of the
    GitHub approval: signed by the agent, named as its sender, with the statement the executor verifies."""
    gate = Gate(tool, hub, account)
    text = release_text()
    gate.propose(text)
    registered(tool)
    executor, kem = uuid7(), X25519PrivateKey.generate()
    asked: list[tuple[str, str | None]] = []

    def for_purpose(_account: Any, purpose: str, **where: Any) -> tuple[list[Json], str | None]:
        asked.append((purpose, where.get("wg")))
        return [], executor

    keys = (x25519_public_raw(kem), b"\x00" * 32)
    monkeypatch.setattr(devicereq, "for_purpose", for_purpose)
    monkeypatch.setattr(devicereq, "confirmed", lambda _account, chosen: None if chosen is None else (chosen, keys))
    code, answer = approve(tool, gate)
    assert (code, answer["review"]) == (0, True), answer
    assert asked == [("release_review", gate.wg)]
    [envelope] = steps.reviews
    [agent] = [row for row in hub.agents.values() if row.user == account.id and row.state == "active"]
    header = envelope["header"]
    assert (header["user"], header["device"], header["kind"]) == (agent.id, executor, "github.release_review")
    body = json.loads(open_request(kem, envelope, agent.sig))  # signed by the agent's own key
    assert set(body) == {"text", "signature", "key", "agent_proof"}
    assert (body["text"], body["key"]) == (text, b64u_encode(agent.sig))
    sshsig.verify_ed25519(sshsig.blob_of_armored(body["signature"]), text.encode("ascii"), agent.sig, sshsig.NS_PRD)
    # the statement is the one the hub took: the executor builds the same text from its own organization
    said = steps.approved[0]["said"]
    assert body["agent_proof"] == {
        "challenge": said["challenge"],
        "expires": said["expires"],
        "signature": steps.approved[0]["agent_proof"]["signature"],
    }


def test_nothing_is_approved_without_a_proposal_or_with_another_challenge(
    tool: Tool, hub: HubFake, account: User, steps: Steps
) -> None:
    gate = Gate(tool, hub, account)
    registered(tool)
    code, refused = approve(tool, gate)
    assert (code, refused["error"], refused["reason"]) == (1, "deploy_refused", "no_entries")
    gate.propose(release_text(PULL + 1))
    code, refused = approve(tool, gate)
    assert (code, refused["error"], refused["reason"]) == (1, "deploy_refused", "other_pull")
    gate.propose(release_text(issued=datetime.now(UTC) - timedelta(hours=2)))
    code, refused = approve(tool, gate)
    assert (code, refused["error"], refused["reason"]) == (1, "deploy_refused", "request_expired")
    gate.propose(release_text())
    steps.change = {"target": f"{uuid7()}/{'0' * 64}"}  # a challenge for another organization's request
    code, refused = approve(tool, gate)
    assert (code, refused["error"], refused["reason"]) == (1, "hub_refused", "response_invalid")
    assert steps.approved == []


def test_the_canary_of_the_release_is_one_task_with_the_fixed_instruction(
    tool: Tool, hub: HubFake, account: User, steps: Steps
) -> None:
    gate = Gate(tool, hub, account)
    text = release_text()
    gate.propose(text)
    code, made = tool.run("release", "canary", f"--wg={gate.wg}", f"--pull={PULL}")
    assert code == 0, made
    assert (made["request_id"], made["exists"]) == (mailbox.request_id(text), False)
    assert made["task_id"]
    sent = [json.loads(raw) for raw in hub.bodies if b'"release_request"' in raw]
    assert [body["release_request"] for body in sent] == [mailbox.request_id(text)]
    assert "start" not in sent[0]  # an ordinary task with its prompt
    assert "Release canary." in ownkey.CANARY_PROMPT
