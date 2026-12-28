"""`agent-platform release rollout` (ADR-1821 section 11, `agent_platform.release_rollout`) as its user runs it, through
the tool against the hub double: the steps in the newest status the device signed, for the pull request's newest ordered
release and the bound target only, what is ignored or answered as not readable, and every case shared with the web
client (`contracts/release/rollout-status.json`)."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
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
    assert (code, answer["target"], answer["request_id"], answer["flow"], answer["steps"]) == (
        0,
        None,
        ID,
        "unbound",
        [],
    )
    gate = Gate(tool, hub, account)
    order(gate, "open")
    nothing = rollout(tool, gate)
    assert (nothing["target"], nothing["request_id"], nothing["flow"]) == (gate.id, None, "not_ordered")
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
    # the report's fixed time is long past, so a step that still runs in it is no news
    assert (silent["flow"], answer["flow"]) == ("unreported", "stale")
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


SHARED: Json = json.loads(
    (Path(__file__).resolve().parents[3] / "contracts" / "release" / "rollout-status.json").read_text(encoding="utf-8")
)


def shared_text(case: Json) -> str:
    """The status text of a shared case, built as its `about` says."""
    head = {**SHARED["head"], **case.get("head", {})}
    lines = [
        line if isinstance(line, str) else json.dumps({**SHARED["record"], "n": place, **line})
        for place, line in enumerate(case["lines"], start=1)
    ]
    text = "\n".join(["dfx-deploy-status-v1", *(f"{name} {value}" for name, value in head.items()), *lines, ""])
    return filled(text)


def filled(text: str) -> str:
    return text.replace("$ID", SHARED["request"]).replace("$OTHER", SHARED["other"])


@pytest.mark.parametrize("case", SHARED["cases"], ids=lambda case: case["name"])
def test_every_shared_case_reads_as_in_the_web_client(case: Json) -> None:
    text = shared_text(case)
    time = release_rollout._status_time(text)
    if case["flow"] is None:
        assert time is None
        return
    assert time is not None
    now = datetime.strptime(SHARED["now"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)
    found = release_rollout.report_of(text, SHARED["request"], now)
    steps = [[row["n"], row["record"] is not None] for row in found["steps"]]
    why = None if case["why"] is None else filled(case["why"])
    assert (found["flow"], steps, found["lost"], found["why"]) == (case["flow"], case["steps"], case["lost"], why)


def test_only_the_bound_target_reports_a_rollout(tool: Tool, hub: HubFake, account: User) -> None:
    gate = Gate(tool, hub, account)
    order(gate)
    report(gate, status(record()))
    rogue = Gate(tool, hub, account)  # a newer target a member added with their own device key
    report(rogue, status(record(step="hub"), record(n=2, step="done")))
    state_of(hub).bound = gate.id
    answer = rollout(tool, gate)
    assert (answer["target"], answer["flow"], len(answer["steps"])) == (gate.id, "stale", 1)
    # no bound target: none is picked, and no mailbox is read
    state_of(hub).bound = None
    state_of(hub).queries.clear()
    answer = rollout(tool, gate)
    assert (answer["target"], answer["request_id"], answer["flow"], answer["steps"]) == (None, ID, "unbound", [])
    assert [name for name, _query in state_of(hub).queries] == ["approvals"]
    # an older hub names none, and a name of another form is refused
    state_of(hub).answers["approvals"] = (200, {"requests": []})
    assert rollout(tool, gate)["flow"] == "not_ordered"
    refusals: tuple[dict[str, Any], ...] = (
        {"requests": [], "target": "x"},
        {"requests": [], "target": None, "x": 1},
        {"target": None},
    )
    for bad in refusals:
        state_of(hub).answers["approvals"] = (200, bad)
        code, refused = tool.run("release", "rollout", f"--wg={gate.wg}", f"--pull={PULL}")
        assert (code != 0, refused["reason"]) == (True, "response_invalid")


def test_a_bound_target_that_is_not_the_releases_or_does_not_open_shows_nothing(
    tool: Tool, hub: HubFake, account: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    gate = Gate(tool, hub, account)
    order(gate)
    report(gate, status(record()))
    monkeypatch.setattr(deploy, "is_release", lambda repository, target: False)
    assert (rollout(tool, gate)["flow"], rollout(tool, gate)["steps"]) == ("unopened", [])
    monkeypatch.undo()
    state_of(hub).targets[gate.id]["record"] = {}
    assert rollout(tool, gate)["flow"] == "unopened"


def test_a_report_older_than_the_last_approval_says_so(tool: Tool, hub: HubFake, account: User) -> None:
    gate = Gate(tool, hub, account)
    order(gate)
    assert rollout(tool, gate)["before_approval"] is False  # no report was read
    report(gate, status(f"rejected {ID} 1 of 2 keys"))
    [given] = approval(TEXT)["approvals"]
    for at, before in (("2026-12-19T09:30:00.000Z", False), ("2026-12-19T09:30:00.001Z", True)):
        ordered = approval(TEXT, state="ordered", approvals=[{**given, "at": at}])
        state_of(hub).approvals[(gate.wg, PULL)] = [ordered]
        assert rollout(tool, gate)["before_approval"] is before


def test_every_key_of_the_hubs_answer_is_read(tool: Tool, hub: HubFake, account: User) -> None:
    """Red without the change: `response_invalid` for `canary` and for `github_approval` and `own_act` of a request."""
    gate = Gate(tool, hub, account)
    listed = [approval(TEXT, state="ordered", github_approval=None, own_act=True)]
    answer = {"requests": listed, "target": gate.id, "canary": {"model_access": True}}
    state_of(hub).answers["approvals"] = (200, answer)
    assert rollout(tool, gate)["flow"] == "unreported"


def test_a_request_of_another_pull_is_no_order(tool: Tool, hub: HubFake, account: User) -> None:
    gate = Gate(tool, hub, account)
    state_of(hub).approvals[(gate.wg, PULL)] = [approval(TEXT, state="ordered", pull=PULL + 1)]
    assert rollout(tool, gate)["flow"] == "not_ordered"


def test_a_cut_read_says_that_it_may_be_out_of_date(
    tool: Tool, hub: HubFake, account: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    gate = Gate(tool, hub, account)
    order(gate)
    report(gate, status(record()))
    assert rollout(tool, gate)["note"] is None
    report(gate, status(record(), record(n=2, step="hub")))
    monkeypatch.setattr(deploy, "PAGE", 1)
    monkeypatch.setattr(deploy, "ENTRY_PAGES", 1)
    answer = rollout(tool, gate)
    assert (answer["cut"], len(answer["steps"])) == (True, 1)
    assert "may be out of date" in answer["note"]
