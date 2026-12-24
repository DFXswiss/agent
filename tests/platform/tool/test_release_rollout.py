"""`agent-platform release rollout` (ADR-1821 section 11, `agent_platform.release_rollout`) as its user runs it, through
the tool against the hub double: the steps in the newest status the device signed, for the pull request's newest ordered
release, and what is ignored or answered as not readable."""

from __future__ import annotations

import json
from typing import Any

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from agent_hub.deploy import mailbox, sshsig
from agent_platform import deploy, release_rollout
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
    report(gate, status(record(state="failed", cause="x"), time="2026-12-19T09:20:00Z"))
    report(
        gate, status(f"approved {ID} x ops=SHA256:x", record(), record(n=2, step="hub", state="running", ended=None))
    )
    # skipped: a stranger's status, one of another target, texts that are no status, and malformed entries
    report(gate, status(record(state="failed", cause="x")), Ed25519PrivateKey.generate())
    report(gate, status(record(state="failed", cause="x"), target="other/target"))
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
    assert (silent["flow"], answer["flow"]) == ("unreported", "running")
    assert [(row["n"], row["record"]["step"], row["record"]["state"]) for row in answer["steps"]] == [
        (1, "pause", "done"),
        (2, "hub", "running"),
    ]


def test_it_names_what_was_read_of_the_mailbox(tool: Tool, hub: HubFake, account: User) -> None:
    """The three values of the real `deploy._entries`, as `release request` shows them (red before: it unpacked two and
    raised as soon as a release was ordered)."""
    gate = Gate(tool, hub, account)
    order(gate, "open")
    assert rollout(tool, gate)["device"] is None  # no request is ordered: the mailbox is not read
    order(gate)
    assert rollout(tool, gate)["device"] == {"entries": 0, "last_received": None}
    report(gate, status(record()))
    device = rollout(tool, gate)["device"]
    assert (set(device), device["entries"]) == ({"entries", "last_received"}, 1)
    assert deploy.MS_TIME_RE.fullmatch(device["last_received"])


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
    assert read(record(cause="é" * 200, device="runner-1", state="skipped"))[0][0]["record"]["cause"] == "é" * 200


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
        {"state": "failed", "cause": "x" * 201},
        {"state": "failed", "cause": ""},
        {"state": "failed", "cause": "a\u0007b"},
        {"state": "failed"},
        {"state": "not_permitted"},
        {"state": "skipped"},
        {"cause": "x"},
        {"state": "running", "ended": None, "cause": "x"},
        {"state": "not_permitted", "cause": "State unknown: x"},
        {"state": "failed", "cause": "Not available: x"},
        {"step": "done", "state": "running", "ended": None},
        {"step": "done", "state": "skipped", "cause": "x"},
        {"step": "reopen"},
        {"device": 4},
        {"device": "machine.example"},
        {"device": "runner-0"},
        {"device": "runner-1000"},
        {"device": "runner-1\n"},
    ],
)
def test_a_record_of_another_form_is_not_readable(change: Json) -> None:
    assert read(record(**change)) == ([{"n": 1, "record": None}], 0)


FAILED: Json = {"state": "failed", "cause": "x"}
REFUSED: Json = {"state": "not_permitted", "cause": "Not available: x"}
INCOMPLETE: Json = {"state": "not_permitted", "cause": "Incomplete: the devices are not updated yet"}
RUNNING: Json = {"state": "running", "ended": None}


@pytest.mark.parametrize(
    ("lines", "flow"),
    [
        ([], "unreported"),
        ([{}, {"step": "hub", **RUNNING}], "running"),
        ([{}, {"step": "hub"}], "between"),
        ([FAILED, {"step": "reopen", "device": "runner-1", **RUNNING}], "running_faulty"),
        ([{}, {"step": "done"}], "finished"),
        ([REFUSED, {"step": "done"}], "ended_faulty"),
        ([{}, {"step": "done", **INCOMPLETE}], "incomplete"),
        ([{"step": "hub", **INCOMPLETE}], "running_faulty"),
        ([{"step": "done", **FAILED}], "refused"),
        ([{"step": "done", **REFUSED}], "stopped"),
        ([{}, {"step": "done", **FAILED}], "stopped"),
        ([{"v": 2}, {"step": "done"}], "unclear"),
        ([{"n": 0}, {"step": "done"}], "unclear"),
        ([{}, {"step": "done", "n": 3}], "unclear"),
        ([{"step": "done"}, {}], "unclear"),
        ([{"step": "canary", "device": "runner-1"}, {"step": "device", "device": "runner-1"}], "unclear"),
        ([{"step": "canary", "device": "runner-1"}, {"step": "device", "device": "runner-2"}], "between"),
    ],
)
def test_what_the_records_together_say(lines: list[Json], flow: str) -> None:
    found = read(*(record(**{"n": index, **change}) for index, change in enumerate(lines, start=1)))
    assert release_rollout.flow_of(*found) == flow
