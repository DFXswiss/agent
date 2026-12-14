"""The laptop bridge end to end against the real hub (ADR-904 section 4, stage S4a): the owner's agent tool, paired to
the owner's private organization, switches the bridge on, releases it to the default workgroup, takes the host
operation an own device of the organization registered for a session with the parameters the device sealed for it
(relayed by the hub from its memory, checked against the stored form in the device's sealed `operation.params` event;
the hub stores no file contents, owner decision of 2026-12-12), asks the owner (a fake confirmer program on this
computer), runs the command and answers with the result sealed under the workgroup key - which the device opens with
the owner agent's key. The hub stores no command, no input and no output. A denied question, a refused credential
tool and `host off` reach the device as the hub's sentences."""

from __future__ import annotations

import json
import secrets
import stat
import threading
import time
from datetime import timedelta
from pathlib import Path
from typing import Any, cast
from uuid import UUID

import pytest

from agent_hub.agents import store as agents_store
from agent_hub.crypto import wrap as wrap_format
from agent_hub.crypto.encoding import format_time
from agent_hub.crypto.event import new_header, open_event, seal_event
from agent_hub.crypto.ids import uuid7
from agent_hub.hostbridge import routes, service
from agent_platform import hostgate
from agent_runner.crypto.encoding import body_json, parse_json
from agent_runner.operations import contentfree
from tests.platform.hub.orgs.support import OrgDraft
from tests.platform.tool.conftest import make_tool

from .support import Person, RealHub, pair, run_ok

Json = dict[str, Any]


def _owner(real: RealHub, name: str) -> tuple[Person, OrgDraft]:
    """A registered user with its private organization (kept as a draft), `CK_1` and its own computer."""
    actor = real.world.user()
    draft = real.world.private_org(actor)
    key = secrets.token_bytes(32)
    with real.harness.pool.connection() as connection, connection.transaction():
        connection.execute(
            "INSERT INTO hub.scope_epoch (scope, scope_id, epoch, created_at) VALUES ('cred', %s, 1, %s)",
            (actor.id, real.harness.clock()),
        )
    fields: dict[str, Any] = {"scope": "cred", "scope_id": actor.id, "epoch": 1, "recipient": actor.id}
    sealed = wrap_format.wrap_key(actor.identity.kem_public(), **fields, key=key)
    signature = wrap_format.sign_wrap(actor.identity.sig, **fields, wrap=sealed)
    wrap = {"scope": "cred", "scope_id": actor.id, "epoch": 1, "recipient_id": actor.id, "wrap": sealed}
    assert actor.browser.post("/v1/wraps", json={"wraps": [{**wrap, "sig": signature}]}).status_code == 200
    return Person(actor, make_tool(real.root / name.lower()), key), draft


def _confirmer(root: Path, allow: bool) -> str:
    """A confirmer program that records the question and allows (exit 0) or denies."""
    program = root / ("allow.sh" if allow else "deny.sh")
    program.write_text(f"#!/bin/sh\ncat > '{root}/question.txt'\nexit {0 if allow else 1}\n")
    program.chmod(program.stat().st_mode | stat.S_IXUSR)
    return str(program)


class Bench:
    """The owner, the owner's device and a session of a task of the owner on it."""

    def __init__(self, real: RealHub) -> None:
        self.real = real
        self.owner, self.draft = _owner(real, "Owner")
        self.wg = self.draft.default_wg
        self.device = real.fleet.org_device(self.draft)
        # the device knows agents added alongside (ADR-432): the owner's agent tool can be paired
        real.fleet.execute("UPDATE hub.device SET features = array_append(features, 'log.agents_alongside')")
        pair(real, self.owner)
        self.task, self.session = uuid7(), uuid7()
        self.whole: dict[str, Json] = {}
        now = real.harness.clock()
        real.fleet.execute(
            "INSERT INTO hub.task (id, org_id, wg_id, owner_id, state, created_at, state_at, last_activity_at)"
            " VALUES (%s, %s, %s, %s, 'working', %s, %s, %s)",
            self.task,
            self.draft.id,
            self.wg,
            self.owner.id,
            now,
            now,
            now,
        )
        real.fleet.execute(
            "INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, device_id, depth, state, created_at)"
            " VALUES (%s, %s, %s, %s, %s, %s, 0, 'working', %s)",
            self.session,
            self.task,
            self.draft.id,
            self.wg,
            self.owner.id,
            self.device.id,
            now,
        )

    @property
    def client(self) -> Any:
        return self.real.fleet.client(self.device)

    def sealed(self, operation: str, kind: str, body: Json) -> Json:
        """An envelope of the device: `body` sealed under the workgroup key, signed by the device."""
        header = new_header(
            id=uuid7(),
            org=self.draft.id,
            scope="wg",
            scope_id=self.wg,
            epoch=1,
            author=self.device.id,
            kind=kind,
            ts=format_time(self.real.harness.clock()),
            lh=len(self.draft.entries) - 1,
            wg=self.wg,
            task=self.task,
            session=self.session,
            ref=operation,
        )
        return cast(
            Json, seal_event(self.draft.key("wg", self.wg, 1), header, body_json(body), self.device.identity.sig)
        )

    def register(self, op_type: str, params: Json) -> str:
        """The device registers a host operation of the session with its sealed `operation.params` event, which holds
        the parameters' stored form (owner decision of 2026-12-12); the whole parameters go with the first ask."""
        operation = uuid7()
        self.whole[operation] = {"operation_id": operation, "type": op_type, "params": params}
        event = self.sealed(
            operation,
            "operation.params",
            {"operation_id": operation, "type": op_type, "params": contentfree.params(op_type, params)},
        )
        registration = {
            "operation_id": operation,
            "session_id": self.session,
            "task_id": self.task,
            "wg_id": self.wg,
            "type": op_type,
            "requested_at": format_time(self.real.harness.clock() - timedelta(milliseconds=50)),
            "local_check": "passed",
            "dedupe": None,
            "params_event": event,
        }
        response = self.client.post("/v1/device/operations", json=registration)
        assert (response.status_code, response.json()["state"]) == (200, "accepted"), response.text
        return operation

    def ask(self, operation: str) -> Json:
        body: Json = {"operation_id": operation, "session_id": self.session, "attempt": 1, "wait_seconds": 0}
        whole = self.whole.pop(operation, None)
        if whole is not None:  # the first ask: the whole parameters, sealed by the device
            body["params"] = self.sealed(operation, "host.params", whole)
        response = self.client.post("/v1/device/host/request", json=body)
        assert response.status_code == 200, response.text
        return dict(response.json())

    def opened(self, envelope: Json) -> Json:
        """The device's view: the answer opens with the workgroup key under the owner agent's key."""
        assert envelope["header"]["author"] == self.owner.agent_id
        return cast(Json, parse_json(open_event(self.draft.key("wg", self.wg, 1), envelope, self.owner.agent_sig)))

    def serve(self, confirm: bool = True, *argv: str) -> Json:
        tool = self.owner.tool
        env = {"AGENT_PLATFORM_HOST_CONFIRMER": _confirmer(tool.root, confirm)}
        code, document = tool.run("host", "on", "--once", *argv, env=env)
        assert code == 0, document
        return document


@pytest.fixture
def bench(real: RealHub, monkeypatch: pytest.MonkeyPatch) -> Bench:
    monkeypatch.setattr(routes, "HOLD", 0.0)
    monkeypatch.setattr(routes, "STEP", 0.0)
    return Bench(real)


def test_the_bridge_runs_the_owners_command_and_only_the_session_device_opens_the_result(bench: Bench) -> None:
    tool = bench.owner.tool
    assert run_ok(tool, "host", "release", "--wg", bench.wg)["enabled"] is True
    bench.serve()
    work = tool.root / "work"
    work.mkdir()
    operation = bench.register(
        "host.exec", {"command": "printf 'hello %s' \"$(cat)\"", "cwd": str(work), "stdin": "laptop"}
    )
    assert bench.ask(operation) == {"outcome": "pending"}
    served = bench.serve()
    assert served["handled"] == {"ok": 1}
    question = (tool.root / "question.txt").read_text()
    assert "printf 'hello %s'" in question
    assert bench.task in question
    found = bench.ask(operation)
    assert found["outcome"] == "ok"
    result = bench.opened(found["answer"])
    assert (result["exit_code"], result["stdout"], result["stderr"], result["timed_out"]) == (
        0,
        "hello laptop",
        "",
        False,
    )
    # the hub's rows hold no content: the parameters and the sealed answer passed through its memory only
    assert bench.real.fleet.rows("SELECT sealed FROM hub.host_request") == [(None,)]
    rows = bench.real.fleet.rows("SELECT to_jsonb(r)::text FROM hub.host_request r")
    assert "laptop" not in str(rows)
    assert "printf" not in str(rows)
    audit = bench.real.fleet.rows("SELECT detail::text FROM hub.audit WHERE action = 'host.use'")
    assert len(audit) == 3  # started, taken, ok
    assert "printf" not in str(audit)
    assert "hello" not in str(audit)
    # a file the session reads through the bridge
    (work / "note.txt").write_text("a note")
    read = bench.register("host.file", {"action": "read", "path": str(work / "note.txt")})
    bench.ask(read)
    assert bench.serve()["handled"] == {"ok": 1}
    assert bench.opened(bench.ask(read)["answer"])["content"] == "a note"


def test_a_denied_question_and_a_credential_tool_reach_the_session_as_refusals(bench: Bench) -> None:
    tool = bench.owner.tool
    run_ok(tool, "host", "release", "--wg", bench.wg)
    bench.serve()
    denied = bench.register("host.exec", {"command": "ls"})
    bench.ask(denied)
    assert bench.serve(confirm=False)["handled"] == {"denied": 1}
    assert bench.ask(denied) == {"outcome": "failed", "code": "rights_denied", "message": service.REASONS["denied"][1]}
    refused = bench.register("host.exec", {"command": "gh auth token"})
    bench.ask(refused)
    assert bench.serve()["handled"] == {"refused_tool": 1}
    assert bench.ask(refused)["message"] == service.REFUSED_TOOL
    assert not (tool.root / "question.txt").exists() or "gh auth" not in (tool.root / "question.txt").read_text()


def test_a_file_whose_answer_would_not_fit_its_seal_reaches_the_session_as_too_large(bench: Bench) -> None:
    """Review 2 of #998, defect 3: a binary file read as text grows past the seal's limit; the bridge answers
    `too_large` (the session gets `size_exceeded`) and serves on - before, the seal's error ended the bridge and the
    request stayed open until its time ran out."""
    tool = bench.owner.tool
    run_ok(tool, "host", "release", "--wg", bench.wg)
    bench.serve()
    binary = tool.root / "binary.bin"
    binary.write_bytes(b"\xff" * 131072)
    read = bench.register("host.file", {"action": "read", "path": str(binary)})
    bench.ask(read)
    assert bench.serve()["handled"] == {"too_large": 1}
    assert bench.ask(read) == {"outcome": "failed", "code": "size_exceeded", "message": service.REASONS["too_large"][1]}
    # the same file as base64 fits and arrives whole
    encoded = bench.register("host.file", {"action": "read", "path": str(binary), "encoding": "base64"})
    bench.ask(encoded)
    assert bench.serve()["handled"] == {"ok": 1}
    assert bench.opened(bench.ask(encoded)["answer"])["bytes"] == 131072


def test_the_owner_switches_the_bridge_off_and_the_session_carries_on(bench: Bench) -> None:
    tool = bench.owner.tool
    run_ok(tool, "host", "release", "--wg", bench.wg)
    bench.serve()
    waiting = bench.register("host.exec", {"command": "ls"})
    bench.ask(waiting)
    view = run_ok(tool, "host", "off")
    assert (view["enabled"], view["online"]) == (False, False)
    assert bench.ask(waiting)["message"] == service.REASONS["off"][1]
    late = bench.register("host.exec", {"command": "ls"})
    assert bench.ask(late)["code"] == "host_offline"  # at once, never queued
    status = run_ok(tool, "host", "status")
    assert (status["enabled"], status["laptop"]["off"]) == (False, True)
    assert [(item["wg_id"], item["enabled"]) for item in status["releases"]] == [(bench.wg, True)]


def test_a_slow_check_of_the_hub_never_breaks_the_answer_or_the_next_poll(
    bench: Bench, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 1 of #998 at b02d17f, defect 1, with the real hub client: the off watch's `GET /v1/me/host` takes 3 s,
    longer than the wait right before the start (`HUB_CHECK_SECONDS`, 0.5 s here); the command ends while the watch
    still asks. The answer and the next `host on` (switch and poll) run on the account's client meanwhile - before
    the fix both shared one event loop and failed with `RuntimeError: This event loop is already running` (the
    request was answered `error`, the session waited 900 s, and the next `host on` ended with a traceback)."""
    tool = bench.owner.tool
    run_ok(tool, "host", "release", "--wg", bench.wg)
    run_ok(tool, "host", "confirm", "off")
    bench.serve()
    original = routes._view
    asking = [0]
    lock = threading.Lock()

    def slow(context: Any, user: Any) -> Json:
        with lock:
            asking[0] += 1
        try:
            time.sleep(3)
            return original(context, user)
        finally:
            with lock:
                asking[0] -= 1

    monkeypatch.setattr(routes, "_view", slow)
    monkeypatch.setattr(hostgate, "HUB_CHECK_SECONDS", 0.5)
    operation = bench.register("host.exec", {"command": "printf done"})
    bench.ask(operation)
    try:
        assert bench.serve()["handled"] == {"ok": 1}
        assert asking[0] == 1  # the answer went out while the watch's question was still open
        assert bench.serve()["handled"] == {}  # the next `host on`: switch and poll
        assert asking[0] == 1  # ... while the watch's question was still open
        found = bench.ask(operation)
        assert found["outcome"] == "ok"
        assert bench.opened(found["answer"])["stdout"] == "done"
    finally:
        deadline = time.monotonic() + 10
        while asking[0] and time.monotonic() < deadline:
            time.sleep(0.05)


def test_a_key_revoked_while_a_command_runs_deletes_the_revoked_state_and_keys(
    bench: Bench, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 1 pass 2 of #998 at ad2eab0: the owner's agent is revoked at the hub while a command runs. Only the off
    watch's question learns of it (`key_revoked`): the command is stopped, nothing is answered for off and the bridge
    ends at the off marker - no further request of the account's client follows. The watch's client runs the same
    `on_revoked`, so the revoked agent's state and keys are gone from this computer and the deletion is journaled
    (ADR-082 section 9.14); before, they stayed, and a LaunchAgent's restart with `--respect-off` kept them."""
    tool = bench.owner.tool
    run_ok(tool, "host", "release", "--wg", bench.wg)
    run_ok(tool, "host", "confirm", "off")
    bench.serve()
    monkeypatch.setattr(hostgate, "HUB_CHECK_SECONDS", 0.2)
    monkeypatch.setattr(hostgate, "STEP", 0.01)
    stored = json.loads((tool.home / "state.json").read_text())
    agent = stored["agent_id"]
    keychain_item = tool.keychain / f"agent-platform__{agent}"
    keys = keychain_item if stored["key_store"] == "keychain" else tool.home / "agent.key"
    assert keys.exists()
    work = tool.root / "work"
    work.mkdir()
    operation = bench.register("host.exec", {"command": "touch started; sleep 20", "cwd": str(work)})
    bench.ask(operation)

    def revoke() -> None:
        deadline = time.monotonic() + 10
        while not (work / "started").exists() and time.monotonic() < deadline:
            time.sleep(0.01)
        # as the hub revokes it for the web or another computer of the owner (`agents revoke`)
        harness = bench.real.harness
        with harness.pool.connection() as connection, connection.transaction():
            agents_store.revoke(connection, UUID(stored["user_id"]), UUID(agent), harness.clock())

    revoking = threading.Thread(target=revoke, daemon=True)
    revoking.start()
    started = time.monotonic()
    tool.run("host", "on", "--once", env={"AGENT_PLATFORM_HOST_CONFIRMER": _confirmer(tool.root, True)})
    revoking.join(10)
    assert (work / "started").exists()
    assert time.monotonic() - started < 15  # stopped by the revocation, not ended by its own sleep
    assert not (tool.home / "state.json").exists()
    assert not keys.exists()
    journal = [json.loads(line) for line in (tool.home / "replacements.jsonl").read_text().splitlines()]
    assert (journal[-1]["replaced"], journal[-1]["agent_id"]) == (agent, None)
    assert "key_revoked" in journal[-1]["reason"]


def test_the_release_is_refused_outside_the_owners_private_workgroup(bench: Bench, real: RealHub) -> None:
    team = real.world.public_org(bench.owner.actor)
    code, document = bench.owner.tool.run("host", "release", "--wg", team.default_wg)
    assert (code, document["ok"]) == (1, False), document
