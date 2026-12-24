"""`agent-platform release rollout` (ADR-1821 section 11, `agent_platform.release_rollout`) as its user runs it, through
the tool against the hub double: the steps in the newest status the device signed, for the pull request's newest ordered
release, and what is ignored or answered as not readable."""

from __future__ import annotations

import json
from typing import Any

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from agent_hub.deploy import mailbox, sshsig
from agent_platform import release_rollout
from agent_runner.crypto.ids import uuid7

from .conftest import Tool
from .fakes.deploy import state_of
from .hubfake import HubFake, Json, User
from .seeding import default_wg
from .test_release_request import PULL, Gate, approval, release_text

TEXT = release_text()
ID = mailbox.request_id(TEXT)
OTHER = "b" * 64


def record(**change: Any) -> Json:
    return {
        "v": 1,
        "request": ID,
        "n": 1,
        "step": "pause",
        "device": None,
        "state": "done",
        "started": "2026-12-19T09:10:00.000Z",
        "ended": "2026-12-19T09:10:05.250Z",
        "cause": None,
        **change,
    }


def status(*lines: str | Json, target: str = "agent-core/agent-hub", time: str = "2026-12-19T09:30:00Z") -> str:
    head = ["dfx-deploy-status-v1", f"target {target}", f"time {time}", "deployed none", "request none"]
    return "".join(f"{line if isinstance(line, str) else json.dumps(line)}\n" for line in [*head, *lines])


def report(gate: Gate, text: str, signer: Ed25519PrivateKey | None = None) -> None:
    sig = sshsig.sign_ed25519(signer or gate.sig, text.encode("ascii"), sshsig.NS_STATUS)
    gate.raw(gate.header("status", {"deployed": ""}), {"v": 1, "text": text, "sig": sig})


def rollout(tool: Tool, gate: Gate) -> Json:
    code, answer = tool.run("release", "rollout", f"--wg={gate.wg}", f"--pull={PULL}")
    assert code == 0, answer
    return answer


def order(gate: Gate, state: str = "ordered") -> None:
    state_of(gate.hub).approvals[(gate.wg, PULL)] = [
        approval(release_text(nonce="0" * 32)),
        approval(TEXT, state=state),
    ]


def test_nothing_before_a_request_is_ordered_and_nothing_without_a_target(
    tool: Tool, hub: HubFake, account: User
) -> None:
    wg = default_wg(hub, account)
    assert tool.run("release", "rollout", f"--wg={wg}", "--pull=0")[1]["reason"] == "pull"
    state_of(hub).approvals[(wg, PULL)] = [approval(TEXT, state="ordered")]
    code, answer = tool.run("release", "rollout", f"--wg={wg}", f"--pull={PULL}")
    assert (code, answer["target"], answer["request_id"], answer["steps"]) == (0, None, ID, [])
    gate = Gate(tool, hub, account)
    order(gate, "open")
    assert rollout(tool, gate)["request_id"] is None
    state_of(hub).answers["approvals"] = (200, {"requests": {}})
    code, refused = tool.run("release", "rollout", f"--wg={gate.wg}", f"--pull={PULL}")
    assert (code != 0, refused["reason"]) == (True, "response_invalid")


def test_the_steps_of_the_newest_status_the_device_signed(tool: Tool, hub: HubFake, account: User) -> None:
    gate = Gate(tool, hub, account)
    order(gate)
    silent = rollout(tool, gate)
    assert (silent["target"], silent["request_id"], silent["reported"], silent["steps"]) == (gate.id, ID, None, [])
    report(gate, status(record(state="failed"), time="2026-12-19T09:20:00Z"))
    report(
        gate, status(f"approved {ID} x ops=SHA256:x", record(), record(n=2, step="hub", state="running", ended=None))
    )
    # skipped: a stranger's status, one of another target, texts that are no status, and malformed entries
    report(gate, status(record(state="failed")), Ed25519PrivateKey.generate())
    report(gate, status(record(state="failed"), target="other/target"))
    for text in (
        "ok\n",
        "dfx-deploy-status-v1\nx\nx\nx\nx\n",
        status(time="2026-02-30T09:30:00Z"),
    ):
        report(gate, text)
    gate.propose(TEXT)
    gate.entry([])
    sig = sshsig.sign_ed25519(gate.sig, status().encode(), sshsig.NS_STATUS)
    body = {"v": 1, "text": status(), "sig": sig}
    gate.raw(gate.header("status", {"deployed": "x"}), body)
    gate.raw(gate.header("status", {"deployed": ""}, target=uuid7()), body)
    gate.raw(gate.header("status", {"deployed": ""}), {**body, "text": "no final line end"})
    answer = rollout(tool, gate)
    assert (answer["reported"], answer["lost"], answer["cut"]) == ("2026-12-19T09:30:00Z", 0, False)
    assert [(row["n"], row["record"]["step"], row["record"]["state"]) for row in answer["steps"]] == [
        (1, "pause", "done"),
        (2, "hub", "running"),
    ]


def read(*lines: str | Json) -> tuple[list[Json], int]:
    return release_rollout.parse_rollout(status(*lines), ID)


def test_what_replaces_what_is_ignored_and_what_is_lost() -> None:
    shown = {name: value for name, value in record().items() if name not in ("v", "request")}
    assert read(record(state="running", ended=None), record()) == ([{"n": 1, "record": shown}], 0)
    assert read(record(), record(state="paused")) == ([{"n": 1, "record": None}], 0)
    assert read(record(request=OTHER), record(request=OTHER, v=2)) == ([], 0)
    lost = (
        "{",
        '{"v":1}',
        f'{{"v":1,"v":1,"request":"{ID}"}}',
        record(n=0),
        record(n=100),
        record(n=True),
        record(request="x"),
    )
    assert read(*lost) == ([], len(lost))
    assert read(record(cause="é" * 200, device="unit 1", state="skipped"))[0][0]["record"]["cause"] == "é" * 200


@pytest.mark.parametrize(
    "change",
    [
        {"v": 2},
        {"v": True},
        {"step": "drain"},
        {"step": 1},
        {"state": "paused"},
        {"state": []},
        {"extra": 1},
        {"started": "2026-12-19T09:10:00Z"},
        {"started": "2026-02-30T09:10:00.000Z"},
        {"started": 1},
        {"ended": "later"},
        {"ended": "2026-12-19T09:09:59.999Z"},
        {"state": "running"},
        {"ended": None},
        {"state": "failed", "ended": None},
        {"cause": "x" * 201},
        {"cause": ""},
        {"cause": "a\u0007b"},
        {"device": 4},
        {"device": "x" * 101},
    ],
)
def test_a_record_of_another_form_is_not_readable(change: Json) -> None:
    assert read(record(**change)) == ([{"n": 1, "record": None}], 0)
