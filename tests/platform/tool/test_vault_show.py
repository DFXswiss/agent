"""`vault show` (ADR-4749 D7, ADR-101 decision 5 as amended): one value of an item of the caller's own personal
collection, given out only after the hub answered - to the person's own identity with its request alone, to the
person's agent with its own identity after it signed the hub's statement with its own key.

The value is in the command's answer on standard output, or with `--output` in that file, and nowhere else: no
request, no error and no log line carries it. The person's own identity runs the command through the tool's entry
(`cli.run`) against the hub double; the agent with its own identity against a double of the proof
(`agent_hub.agents.proof`, whose real course `tests/platform/hub/vault/test_vault_reveal.py` and the real-hub suite
hold)."""

from __future__ import annotations

import hashlib
import json
import logging
import secrets
import stat
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest

from agent_platform import vault
from agent_platform.errors import PlatformError
from agent_platform.hub import refused as hub_refused
from agent_runner.crypto import agent as agent_crypto
from agent_runner.crypto import vault as vault_format
from agent_runner.crypto.encoding import b64u_decode, b64u_encode, body_json, canonical
from agent_runner.crypto.ids import uuid7
from agent_runner.crypto.log import vectors as v

from .conftest import Tool
from .fakes.vault import state_of
from .hubfake import HubFake, User
from .seeding import default_wg
from .test_vault import SECRET, add

Json = dict[str, Any]
TS = "2026-12-31T12:00:00.000Z"
ALICE, BOT = v.pid("alice"), v.pid("bot")


def _texts(tool: Tool) -> str:
    """Every file below the tool's own directory, as text: its state, its ledger and its logs."""
    found = [path.read_bytes().decode("utf-8", "replace") for path in tool.root.rglob("*") if path.is_file()]
    return "\n".join(found)


# --- the person's own identity, through the tool's entry ---


def test_the_person_is_shown_one_value_in_the_answer_alone(
    tool: Tool, hub: HubFake, account: User, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    item = add(tool, kind="login")[1]["item_id"]
    code, shown = tool.run("vault", "show", "--id", item, "--field", "password")
    assert code == 0, shown
    assert {key: shown[key] for key in ("item_id", "kind", "version", "field", "value")} == {
        "item_id": item,
        "kind": "login",
        "version": 1,
        "field": "password",
        "value": SECRET,
    }
    # the hub was asked with the version and the name of the field, never the value
    assert state_of(hub).reveals == [(item, {"version": 1, "field": "password"})]
    assert SECRET not in caplog.text
    assert SECRET not in _texts(tool)
    # a field that is no secret is given out the same way, and the answer names nothing else of the item
    assert tool.run("vault", "show", "--id", item, "--field", "username")[1]["value"] == "bot"
    assert "fields" not in shown


def test_the_value_goes_into_a_file_and_not_into_the_answer(tool: Tool, hub: HubFake, account: User) -> None:
    item = add(tool, kind="login")[1]["item_id"]
    target = tool.root / "value.txt"
    target.write_text("older")
    target.chmod(0o644)
    code, shown = tool.run("vault", "show", "--id", item, "--field", "password", "--output", str(target))
    assert code == 0, shown
    assert (shown["file"], shown["bytes"]) == (str(target), len(SECRET))
    assert SECRET not in json.dumps(shown)
    assert target.read_text() == SECRET
    assert stat.S_IMODE(target.stat().st_mode) == 0o600
    # a file that cannot be written names the file, never the value
    code, failed = tool.run("vault", "show", "--id", item, "--field", "password", "--output", str(tool.root / "no/x"))
    assert (code, failed["error"], failed["reason"]) == (1, "invalid_argument", "output_unwritable")
    assert SECRET not in json.dumps(failed)


def test_nothing_is_shown_unless_the_hub_answered(tool: Tool, hub: HubFake, account: User) -> None:
    """The agent of an ordinary session (`human_only`), a field the item has not, an item of a workgroup and an item
    that is gone: no answer carries a value, and the hub is asked only for a field the item has."""
    item = add(tool, kind="login")[1]["item_id"]
    state_of(hub).refuse_reveal = True
    code, refused = tool.run("vault", "show", "--id", item, "--field", "password")
    assert (code, refused["error"], refused["hub_error"], refused["reason"]) == (
        1,
        "hub_refused",
        "forbidden",
        "human_only",
    )
    assert "vault show" in refused["next"]
    assert SECRET not in json.dumps(refused)
    state_of(hub).refuse_reveal = False
    asked = len(state_of(hub).reveals)
    code, unknown = tool.run("vault", "show", "--id", item, "--field", "pin")
    assert (code, unknown["error"], unknown["reason"]) == (1, "invalid_argument", "vault_field")
    assert unknown["known"] == ["password", "username"]
    assert SECRET not in json.dumps(unknown)
    code, missing = tool.run("vault", "show", "--id", uuid7(), "--field", "password")
    assert code == 1
    assert "not_found" in json.dumps(missing)
    assert len(state_of(hub).reveals) == asked


def test_an_item_of_a_workgroup_is_never_shown(tool: Tool, hub: HubFake, account: User) -> None:
    item = add(tool, "--wg", default_wg(hub, account))[1]["item_id"]
    code, refused = tool.run("vault", "show", "--id", item, "--field", "key")
    assert (code, refused["error"], refused["reason"]) == (1, "invalid_argument", "vault_personal_only")
    assert state_of(hub).reveals == []
    assert SECRET not in json.dumps(refused)


# --- an agent with its own identity: the proof of its own key ---


class Proofs:
    """The hub for an agent with its own identity: one personal item of alice, and the course of
    `agent_hub.vault.reveal` - the statement for the agent's first request, `{}` for the one with its signature."""

    def __init__(self) -> None:
        self.key = secrets.token_bytes(32)
        self.item_id = uuid7()
        self.calls: list[tuple[str, str, Any]] = []
        self.open: dict[str, bytes] = {}
        self.shown: list[Json] = []
        self.asks: Json = {}
        """What a hub that asks the agent for another act changes of its statement."""
        self.refusal: PlatformError | None = None
        fields = vault_format.new_header(
            id=self.item_id, scope="cred", scope_id=ALICE, kind="login", version=3, epoch=1, author=ALICE, ts=TS
        )
        body = {"name": "tracker", "fields": {"password": SECRET, "username": "bot"}}
        self.record = vault_format.seal_item(self.key, fields, body_json(body), v.identity("alice").sig)

    @property
    def meta(self) -> Json:
        return {
            "id": self.item_id,
            "scope": "cred",
            "scope_id": ALICE,
            "org_id": None,
            "kind": "login",
            "version": 3,
            "policy": {"wgs": [], "tasks": None, "tools": None},
            "record": self.record,
        }

    def _statement(self, body: Json, challenge: bytes) -> Json:
        content = canonical({"field": body["field"], "item_id": self.item_id, "version": body["version"]})
        return {
            "act": "vault_reveal",
            "agent": BOT,
            "challenge": b64u_encode(challenge),
            "content": b64u_encode(hashlib.sha256(content).digest()),
            "expires": TS,
            "person": ALICE,
            "target": self.item_id,
            **self.asks,
        }

    def call(self, method: str, path: str, body: Any = None) -> Json:
        self.calls.append((method, path, body))
        if method == "GET":
            assert path == f"/v1/vault/items/{self.item_id}"
            return self.meta
        assert (method, path) == ("POST", f"/v1/vault/items/{self.item_id}/reveal")
        assert set(body) <= {"version", "field", "proof"}
        if self.refusal is not None:
            raise self.refusal
        proof = body.get("proof")
        if proof is None:
            ident, challenge = uuid7(), secrets.token_bytes(32)
            self.open[ident] = challenge
            return {"proof": {"proof_id": ident, **self._statement(body, challenge)}}
        said = self._statement(body, self.open.pop(proof["proof_id"]))
        text = agent_crypto.act_text(
            act=said["act"],
            agent_id=said["agent"],
            challenge=b64u_decode(said["challenge"]),
            content=b64u_decode(said["content"]),
            expires=said["expires"],
            person=said["person"],
            target=said["target"],
        )
        agent_crypto.verify_text(v.identity("bot").sig_public(), proof["signature"], text)
        self.shown.append({"version": body["version"], "field": body["field"]})
        return {}


def _agent(hub: Proofs) -> Any:
    """The parts of `agent_platform.account.Account` the command uses, for alice's agent `bot` with its own identity."""
    bot = v.identity("bot")
    return SimpleNamespace(
        user_id=ALICE,
        agent_id=BOT,
        actor=BOT,
        agent=bot,
        signer=bot,
        identity=None,
        call=hub.call,
        cred_keys=lambda: {1: hub.key},
        key_of=lambda principal: (v.identity("alice") if principal == ALICE else bot).sig_public(),
        sibling_key=lambda author: None,
    )


def _show(hub: Proofs, field: str = "password", output: str | None = None) -> Json:
    args = SimpleNamespace(id=hub.item_id, field=field, output=output)
    return vault.show(_agent(hub), args, cast(Any, None))


def test_an_agent_with_its_own_identity_is_shown_the_value_on_its_own_proof(caplog: pytest.LogCaptureFixture) -> None:
    """ADR-4749 D7: the agent is answered the statement, signs it with its own key and gives the value out only after
    the request with that proof answered; no request carries the value."""
    caplog.set_level(logging.DEBUG)
    hub = Proofs()
    shown = _show(hub)
    assert shown == {"item_id": hub.item_id, "kind": "login", "version": 3, "field": "password", "value": SECRET}
    assert hub.shown == [{"version": 3, "field": "password"}]
    assert [call[:2] for call in hub.calls] == [
        ("GET", f"/v1/vault/items/{hub.item_id}"),
        ("POST", f"/v1/vault/items/{hub.item_id}/reveal"),  # the statement
        ("POST", f"/v1/vault/items/{hub.item_id}/reveal"),  # the proof: the last call before the value
    ]
    assert hub.open == {}
    assert SECRET not in json.dumps([call[2] for call in hub.calls])
    assert SECRET not in caplog.text


@pytest.mark.parametrize(
    "asks",
    [
        {"act": "kas_reveal"},
        {"target": "01930001-0000-7000-8000-00000000c0de"},
        {"person": "01930001-0000-7000-8000-00000000c0de"},
        {"agent": "01930001-0000-7000-8000-00000000c0de"},
        {"content": "A" * 43},
        {"more": "field"},
    ],
)
def test_the_agent_signs_no_statement_but_the_one_of_its_own_request(asks: Json) -> None:
    """A hub answer that names another act, item, person, agent or content, or a further field, is signed by nobody:
    `response_invalid`, no second request, no value."""
    hub = Proofs()
    hub.asks = asks
    with pytest.raises(PlatformError) as failed:
        _show(hub)
    assert failed.value.fields["reason"] == "response_invalid"
    assert len(hub.calls) == 2
    assert hub.shown == []
    assert SECRET not in json.dumps(failed.value.to_json())


def test_an_agent_the_hub_refuses_is_shown_nothing(tmp_path: Path) -> None:
    """The hub's own refusal (the agent of an ordinary session, an agent without full access, a revoked agent): no
    value in the error and no file."""
    hub = Proofs()
    target = tmp_path / "value.txt"
    hub.refusal = hub_refused("forbidden", 403, detail={"reason": "human_only"})
    with pytest.raises(PlatformError) as refused:
        _show(hub, output=str(target))
    assert (refused.value.code, refused.value.fields["reason"]) == ("hub_refused", "human_only")
    hub.refusal = hub_refused("key_revoked", 401, detail={})
    with pytest.raises(PlatformError) as revoked:
        _show(hub, output=str(target))
    assert revoked.value.fields["hub_error"] == "key_revoked"
    assert not target.exists()
    for error in (refused.value, revoked.value):
        assert SECRET not in json.dumps(error.to_json())
