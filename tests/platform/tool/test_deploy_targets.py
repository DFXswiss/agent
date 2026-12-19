"""`agent-platform deploy targets|target-add|target-retire|target-ask` (ADR-849 section 4, `agent_platform.deploy`) as
its user runs them, through the tool and its signed requests against the hub double (`fakes/deploy.py`): the record
sealed under the workgroup key and signed by the actor, the reader key made here and kept only inside the record, the
three fingerprints as the hub's reference computes them (`agent_hub.deploy.sshsig`), the release mark only for the
release target, the people to ask at the version read, retiring, and strict refusals of drafts and of answers."""

from __future__ import annotations

import base64
import json
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any, cast

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey

from agent_hub.deploy import sshsig
from agent_platform import deploy
from agent_platform.account import Account
from agent_runner.crypto import signed
from agent_runner.crypto.encoding import b64u_decode, b64u_encode, body_json, format_time, parse_json
from agent_runner.crypto.errors import CryptoError
from agent_runner.crypto.ids import uuid7
from agent_runner.crypto.keys import ed25519_public_raw, x25519_private, x25519_public_raw
from agent_runner.crypto.log.state import WG

from .conftest import Tool
from .fakes.deploy import state_of
from .hubfake import HubFake, Json, User, now_ms_text
from .seeding import default_wg, private_org

RELEASE = ("DFXswiss/agent", "agent-core/agent-hub")


def device() -> tuple[Ed25519PrivateKey, X25519PrivateKey]:
    return Ed25519PrivateKey.generate(), X25519PrivateKey.generate()


def draft(
    wg: str,
    sig: Ed25519PrivateKey,
    kem: X25519PrivateKey,
    *extra: str,
    label: str = "Hub",
    repository: str = "acme/app",
    target: str = "acme/app-prd",
) -> list[str]:
    line = sshsig.ed25519_key_line(ed25519_public_raw(sig)) + " gate@device"
    return [
        "deploy",
        "target-add",
        f"--wg={wg}",
        f"--label={label}",
        f"--repository={repository}",
        f"--target={target}",
        f"--device-sig={line}",
        f"--device-kem={b64u_encode(x25519_public_raw(kem))}",
        *extra,
    ]


def add(tool: Tool, hub: HubFake, account: User, *extra: str, **values: str) -> tuple[Json, Ed25519PrivateKey]:
    sig, kem = device()
    code, added = tool.run(*draft(default_wg(hub, account), sig, kem, *extra, **values))
    assert code == 0, added
    return added, sig


def body_of(hub: HubFake, account: User, target: str) -> Json:
    """The sealed body of a stored target, opened with the workgroup key as another member opens it."""
    row = state_of(hub).targets[target]
    header = row["record"]["header"]
    author = header["author"]
    key = account.identity.sig_public() if author == account.id else hub.agents[author].sig
    scope_key = hub.org_key(private_org(hub, account), account, WG, row["wg"])
    return cast(Json, parse_json(signed.open_(deploy.FORMAT, scope_key, row["record"], key)))


def test_check_answers_the_reference_fingerprints_and_stores_nothing(tool: Tool, hub: HubFake, account: User) -> None:
    sig, kem = device()
    code, checked = tool.run(*draft(default_wg(hub, account), sig, kem, "--check"))
    assert code == 0, checked
    assert checked["stored"] is False
    found = checked["fingerprints"]
    assert found["device_sig"] == sshsig.fingerprint(sshsig.ed25519_key_blob(ed25519_public_raw(sig)))
    assert found["device_kem"] == sshsig.raw_fingerprint(x25519_public_raw(kem))
    assert found["reader"].startswith("SHA256:")
    assert state_of(hub).bodies == []


def test_add_seals_the_record_and_keeps_the_reader_key_inside(tool: Tool, hub: HubFake, account: User) -> None:
    wg = default_wg(hub, account)
    added, sig = add(tool, hub, account, f"--ask={account.id}")
    assert added["stored"] is True
    shown = added["target"]
    row = state_of(hub).targets[shown["id"]]
    body = body_of(hub, account, shown["id"])
    assert {key: body[key] for key in ("label", "repository", "environment", "branch", "target")} == {
        "label": "Hub",
        "repository": "acme/app",
        "environment": "prd",
        "branch": "main",
        "target": "acme/app-prd",
    }
    assert "release" not in body
    reader = x25519_private(b64u_decode(body["reader_sk"], 32))
    assert b64u_encode(x25519_public_raw(reader)) == row["reader_kem"] == shown["reader_line"]
    assert row["device_sig"] == sshsig.ed25519_key_line(ed25519_public_raw(sig))
    assert row["record"]["header"]["author"] in (account.id, *hub.agents)
    assert (row["ask"], shown["ask"], shown["opened"], shown["release"]) == ([account.id], [account.id], True, False)
    assert shown["fingerprints"]["reader"] == sshsig.raw_fingerprint(b64u_decode(row["reader_kem"], 32))
    assert (shown["wg"], shown["label"], shown["target"]) == (wg, "Hub", "acme/app-prd")
    listed = tool.run("deploy", "targets", f"--wg={wg}")[1]
    assert [item["id"] for item in listed["targets"]] == [shown["id"]]
    assert body["reader_sk"] not in json.dumps([added, listed])


def test_add_marks_only_the_release_target(tool: Tool, hub: HubFake, account: User) -> None:
    added, _ = add(tool, hub, account, repository=RELEASE[0], target=RELEASE[1])
    assert added["target"]["release"] is True
    assert body_of(hub, account, added["target"]["id"])["release"] is True
    other, _ = add(tool, hub, account, repository=RELEASE[0], target="agent-core/agent-web")
    assert other["target"]["release"] is False


def test_lists_page_by_page_and_reads_one(
    tool: Tool, hub: HubFake, account: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(deploy, "PAGE", 2)
    ids = [add(tool, hub, account, label=f"T{n}")[0]["target"]["id"] for n in range(5)]
    wg = default_wg(hub, account)
    state_of(hub).queries.clear()
    listed = tool.run("deploy", "targets", f"--wg={wg}")[1]
    assert [item["label"] for item in listed["targets"]] == ["T4", "T3", "T2", "T1", "T0"]
    assert [query for name, query in state_of(hub).queries if name == "list"] == [
        {"limit": "2"},
        {"limit": "2", "before": ids[3]},
        {"limit": "2", "before": ids[1]},
    ]
    one = tool.run("deploy", "targets", f"--wg={wg}", f"--id={ids[2]}")[1]
    assert [item["label"] for item in one["targets"]] == ["T2"]
    monkeypatch.setattr(deploy, "MAX_PAGES", 1)
    assert len(tool.run("deploy", "targets", f"--wg={wg}")[1]["targets"]) == 2
    state_of(hub).answers["list"] = (200, {"targets": [], "more": True})
    assert tool.run("deploy", "targets", f"--wg={wg}")[1]["targets"] == []


def test_ask_and_retire(tool: Tool, hub: HubFake, account: User) -> None:
    wg = default_wg(hub, account)
    target = add(tool, hub, account)[0]["target"]["id"]
    other = uuid7()
    code, asked = tool.run("deploy", "target-ask", f"--wg={wg}", f"--id={target}", f"--ask={other}")
    assert code == 0, asked
    assert (asked["target"]["ask"], asked["target"]["version"]) == ([other], 2)
    assert state_of(hub).bodies[-1] == ("ask", {"ask": [other], "expected_version": 1})
    nobody = tool.run("deploy", "target-ask", f"--wg={wg}", f"--id={target}", "--nobody")[1]
    assert (nobody["target"]["ask"], nobody["target"]["version"]) == ([], 3)
    state_of(hub).answers["ask"] = (409, {"error": "version_conflict"})
    refused = tool.run("deploy", "target-ask", f"--wg={wg}", f"--id={target}", "--nobody")[1]
    assert refused["hub_error"] == "version_conflict"
    for answer in ({"version": 3}, {"version": True}, {"version": 9, "more": 1}):
        state_of(hub).answers["ask"] = (200, answer)
        assert tool.run("deploy", "target-ask", f"--wg={wg}", f"--id={target}", "--nobody")[1]["reason"] == (
            "response_invalid"
        )
    for argv in ((), (f"--ask={other}", "--nobody"), ("--ask=nope",), (f"--ask={other}", f"--ask={other}")):
        refused = tool.run("deploy", "target-ask", f"--wg={wg}", f"--id={target}", *argv)[1]
        assert refused["error"] == "invalid_argument", argv
    code, retired = tool.run("deploy", "target-retire", f"--wg={wg}", f"--id={target}")
    assert code == 0, retired
    assert retired["target"]["retired_at"] is not None
    fresh = add(tool, hub, account)[0]["target"]["id"]
    for retire_answer in ({"retired": True}, {}):
        state_of(hub).answers["retire"] = (200, retire_answer)
        assert tool.run("deploy", "target-retire", f"--wg={wg}", f"--id={fresh}")[1]["reason"] == "response_invalid"


def test_add_refuses_a_draft_before_anything_is_stored(
    tool: Tool, hub: HubFake, account: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    wg = default_wg(hub, account)
    sig, kem = device()
    for extra, values in (
        ((), {"label": ""}),
        ((), {"label": "a\tb"}),
        ((), {"repository": "no-slash"}),
        ((), {"target": "Upper/Case"}),
        (("--ask=x",), {}),
        ((f"--ask={account.id}", f"--ask={account.id}"), {}),
    ):
        refused = tool.run(*draft(wg, sig, kem, *extra, **values))[1]
        assert refused["error"] == "invalid_argument", (extra, values)
    argv = draft(wg, sig, kem)
    for index, value in ((6, "--device-sig=ssh-rsa AAAA"), (7, "--device-kem=short")):
        refused = tool.run(*argv[:index], value, *argv[index + 1 :])[1]
        assert (refused["error"], refused["reason"]) == ("invalid_argument", "draft"), value
    assert tool.run(*draft(uuid7(), sig, kem))[1]["reason"] == "wg"
    assert state_of(hub).bodies == []
    monkeypatch.setattr(Account, "keys", lambda _self, _org: {})
    refused = tool.run(*draft(wg, sig, kem))[1]
    assert (refused["error"], refused["reason"]) == ("hub_refused", "epoch_stale")


def test_add_refuses_a_wrong_answer_of_the_hub(
    tool: Tool, hub: HubFake, account: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    wg = default_wg(hub, account)
    sig, kem = device()
    with monkeypatch.context() as patched:
        # the stored record does not open again (its author no writer when read back)
        patched.setattr(deploy, "_writer_key", lambda *_args: None)
        assert tool.run(*draft(wg, sig, kem))[1]["reason"] == "response_invalid"
    state_of(hub).answers["create"] = (201, {"id": uuid7()})
    assert tool.run(*draft(wg, sig, kem))[1]["reason"] == "response_invalid"
    state_of(hub).answers["create"] = (403, {"error": "forbidden"})
    assert tool.run(*draft(wg, sig, kem))[1]["hub_error"] == "forbidden"
    del state_of(hub).answers["create"]
    state_of(hub).answers["get"] = (200, {"target": None})
    assert tool.run(*draft(wg, sig, kem))[1]["reason"] == "response_invalid"


def _row(hub: HubFake, account: User, **changes: Any) -> Json:
    """A stored row as another member's client wrote it, with `changes` applied to its record's body or header."""
    wg = default_wg(hub, account)
    sig, kem = device()
    reader = X25519PrivateKey.generate()
    target = changes.pop("id", uuid7())
    body = {
        "label": "Other",
        "repository": "acme/app",
        "environment": "prd",
        "branch": "main",
        "target": "acme/app-prd",
        "reader_sk": b64u_encode(reader.private_bytes_raw()),
        **changes.pop("body", {}),
    }
    epoch = hub.orgs[private_org(hub, account)].log.state.epoch(WG, wg)
    header = {
        "v": 1,
        "alg": "A256GCM-HKDF",
        "id": target,
        "wg": wg,
        "epoch": epoch,
        "author": account.id,
        "ts": format_time(datetime.now(UTC)),
        **changes.pop("header", {}),
    }
    key = changes.pop("key", hub.org_key(private_org(hub, account), account, WG, wg))
    record = signed.seal(deploy.FORMAT, key, header, body_json(body), changes.pop("signer", account.identity.sig))
    now = now_ms_text()
    row = {
        "id": target,
        "wg": wg,
        "device_sig": sshsig.ed25519_key_line(ed25519_public_raw(sig)),
        "device_kem": b64u_encode(x25519_public_raw(kem)),
        "reader_kem": b64u_encode(x25519_public_raw(changes.pop("reader", reader))),
        "ask": [],
        "version": 1,
        "record": record,
        "created_by": account.id,
        "created_at": now,
        "updated_by": account.id,
        "updated_at": now,
        "retired_at": None,
        **changes,
    }
    state_of(hub).targets[target] = row
    return row


def test_shows_a_record_that_does_not_open_with_its_reason(
    tool: Tool, hub: HubFake, account: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    wg = default_wg(hub, account)
    cases = [
        ("header_invalid", _row(hub, account, reader=X25519PrivateKey.generate())),
        ("header_invalid", _row(hub, account, body={"release": True})),
        ("author_not_writer", _row(hub, account, header={"author": uuid7()})),
        ("author_not_writer", _row(hub, account, header={"epoch": 7})),
        ("decrypt_failed", _row(hub, account, key=bytes(32))),
        ("signature_invalid", _row(hub, account, signer=Ed25519PrivateKey.generate())),
    ]
    for header in ({"id": uuid7()}, {"epoch": "1"}):
        row = _row(hub, account)
        row["record"] = {**row["record"], "header": {**row["record"]["header"], **header}}
        cases.append(("header_invalid", row))
    shown = {item["id"]: item for item in tool.run("deploy", "targets", f"--wg={wg}")[1]["targets"]}
    for code, row in cases:
        found = shown[row["id"]]
        assert (found["opened"], found["code"]) == (False, code), row["record"]["header"]
        assert "label" not in found
    monkeypatch.setattr(Account, "keys", lambda _self, _org: {})
    good = _row(hub, account)
    shown = {item["id"]: item for item in tool.run("deploy", "targets", f"--wg={wg}")[1]["targets"]}
    assert shown[good["id"]]["code"] == "epoch_stale"


@pytest.mark.parametrize(
    "change",
    [
        {"extra": 1},
        {"wg": "6a7f0000-0000-7000-8000-000000000000"},
        {"id": "nope"},
        {"device_sig": "ssh-ed25519 AAAA"},
        {"device_sig": 7},
        {"ask": ["nope"]},
        {"ask": "all"},
        {"version": 0},
        {"version": True},
        {"created_at": "today"},
        {"retired_at": "today"},
        {"device_kem": "short"},
        {"created_by": "someone"},
    ],
)
def test_refuses_a_malformed_row(tool: Tool, hub: HubFake, account: User, change: Json) -> None:
    row = {**_row(hub, account), **change}
    state_of(hub).answers["list"] = (200, {"targets": [row], "more": False})
    code, refused = tool.run("deploy", "targets", f"--wg={default_wg(hub, account)}")
    assert (code != 0, refused["reason"]) == (True, "response_invalid")


@pytest.mark.parametrize(
    ("route", "answer"),
    [
        ("list", {"targets": [], "more": "no"}),
        ("list", {"targets": {}, "more": False}),
        ("list", {"targets": [], "more": False, "extra": 1}),
        ("get", {"target": None, "extra": 1}),
    ],
)
def test_refuses_a_malformed_answer(tool: Tool, hub: HubFake, account: User, route: str, answer: Json) -> None:
    wg = default_wg(hub, account)
    target = _row(hub, account)["id"]
    state_of(hub).answers[route] = (200, answer)
    argv = ("deploy", "targets", f"--wg={wg}", *((f"--id={target}",) if route == "get" else ()))
    assert tool.run(*argv)[1]["reason"] == "response_invalid"


def test_refuses_another_target_than_asked(tool: Tool, hub: HubFake, account: User) -> None:
    wg = default_wg(hub, account)
    first, second = _row(hub, account), _row(hub, account)
    state_of(hub).answers["get"] = (200, {"target": second})
    assert tool.run("deploy", "targets", f"--wg={wg}", f"--id={first['id']}")[1]["reason"] == "response_invalid"


def test_writer_key_takes_a_state_with_write_access_at_the_epoch() -> None:
    """The newest state of the log in which the author wrote to the workgroup at the record's epoch; a state where it
    only reads, or of another epoch, does not count."""
    key = b64u_encode(bytes(32))

    def state(epoch: int, access: str) -> SimpleNamespace:
        return SimpleNamespace(
            principals={"author": SimpleNamespace(id="author", sig=key)},
            epoch=lambda _scope, _wg: epoch,
            wg_access=lambda _principal, _wg: access,
        )

    log = SimpleNamespace(states=[state(1, "write"), state(1, "read"), state(2, "write")])
    assert deploy._writer_key(cast(Any, log), "wg", "author", 1) == bytes(32)
    assert deploy._writer_key(cast(Any, log), "wg", "author", 3) is None
    assert deploy._writer_key(cast(Any, SimpleNamespace(states=[state(1, "read")])), "wg", "author", 1) is None


def test_record_format_refuses_what_the_hub_refuses() -> None:
    """`check_body` as `agent_hub.deploy.record.check_body`: the exact keys, the fixed values, the patterns and the
    release mark only true and only for the release target; and the key lines as the hub's reference reads them."""
    good = {
        "label": "Hub",
        "repository": "acme/app",
        "environment": "prd",
        "branch": "main",
        "target": "acme/app-prd",
        "reader_sk": b64u_encode(bytes(32)),
    }
    assert deploy.check_body(good) == good
    release = {**good, "repository": RELEASE[0], "target": RELEASE[1], "release": True}
    assert deploy.check_body(release) == release
    for bad in (
        None,
        {**good, "extra": 1},
        {**good, "environment": "stg"},
        {**good, "label": 7},
        {**good, "repository": 7},
        {**good, "reader_sk": 7},
        {**good, "reader_sk": b64u_encode(bytes(16))},
        {**good, "release": True},
        {**release, "release": False},
    ):
        with pytest.raises(CryptoError):
            deploy.check_body(bad)
    key = Ed25519PrivateKey.generate()
    line = sshsig.ed25519_key_line(ed25519_public_raw(key))
    assert deploy.parse_ed25519_line(line + " a comment") == sshsig.parse_ed25519_key_line(line)
    blob = base64.b64decode(line.split(" ")[1])
    for bad_line in (
        "ssh-ed25519",
        "ssh-ed25519 " + base64.b64encode(blob + b"x").decode(),
        "ssh-ed25519 " + base64.b64encode(blob[:-1]).decode(),
        "ssh-ed25519 " + base64.b64encode(blob[:4]).decode(),
        "ssh-ed25519 " + base64.b64encode(blob[:-1]).decode()[:-2] + "B=",
        "ssh-ed25519 AAA=",
    ):
        with pytest.raises(CryptoError):
            deploy.parse_ed25519_line(bad_line)
    with pytest.raises(CryptoError):
        deploy.ed25519_key_blob(bytes(31))
