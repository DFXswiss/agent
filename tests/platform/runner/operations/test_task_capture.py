"""U-RUN-operations: `task.capture` (ADR-2778; 03-api.md section 9) through the real pipeline with the
contract-checking hub: checked, registered with `task_capture` - the entry in the clear and the target the request
names, or a new task ID with a `task.meta` sealed by the device - and `succeeded` with the hub's answer as it is."""

from __future__ import annotations

from typing import Any

import pytest

from agent_runner.crypto.encoding import b64u_decode, parse_json
from agent_runner.crypto.event import open_event
from agent_runner.operations import checks, rules
from agent_runner.operations.executors import EXECUTORS
from agent_runner.operations.extensions import CheckFailed

from ..reconcile.rig import Rig, device_keys, scope_key
from .kit import WG, run, setup

TYPE = "task.capture"
TASK = "01930000-0000-7000-8000-0000000000bb"
ENTRY = {"repo": "Example-Org/example-repo", "list": "test-results", "entry": "hub: tasks and sessions"}
NEW = {"title": "Repair the run", "text": "It is red on the base branch."}
PULL = {"kind": "pull", "repo": "example-org/example-repo", "number": 42}


def _captured(body: dict[str, Any]) -> dict[str, Any] | None:
    """The hub that has no open target for the entry: it captures the task the registration names."""
    if "task_capture" not in body:
        return None
    task = body["task_capture"]["new"]["task_id"]
    return {"state": "accepted", "capture": {"target": {"kind": "task", "task_id": task}}}


def test_a_new_task_is_sealed_and_the_entry_is_in_the_clear(rig: Rig) -> None:
    async def body(env: Any) -> None:
        kit_ = await setup(env, executors=EXECUTORS)
        kit_.hub.decider = _captured
        sid = await kit_.session(depth=1)  # a subagent may ask: nobody is asked or told
        op = await kit_.run(sid, TYPE, ENTRY | NEW)
        (registration,) = kit_.hub.requests
        sent = registration["task_capture"]
        assert (registration["local_check"], registration["dedupe"]) == ("passed", None)
        assert {name: sent[name] for name in sent if name != "new"} == ENTRY
        header = sent["new"]["meta_event"]["header"]
        assert (header["kind"], header["task"], header["session"], header["scope_id"], header["ref"]) == (
            "task.meta",
            sent["new"]["task_id"],
            "",
            WG,
            "",
        )
        key = scope_key("wg", WG, header["epoch"])
        opened = parse_json(open_event(key, sent["new"]["meta_event"], b64u_decode(device_keys().sig_public)))
        line = "Ignored entry: `hub: tasks and sessions` in the test-results list of Example-Org/example-repo."
        assert opened == {"title": "Repair the run", "description": f"It is red on the base branch.\n\n{line}"}
        assert not [text for text in NEW.values() if text in str(registration)]
        assert (op.state, op.result) == (
            "succeeded",
            {"target": {"kind": "task", "task_id": sent["new"]["task_id"]}},
        )

    run(rig, body)


@pytest.mark.parametrize("target", [{"task_id": TASK}, {"number": 42}])
def test_an_existing_target_is_only_named(rig: Rig, target: dict[str, Any]) -> None:
    async def body(env: Any) -> None:
        kit_ = await setup(env, executors=EXECUTORS)
        answer = {"target": PULL if "number" in target else {"kind": "task", "task_id": TASK}}
        kit_.hub.decisions.append({"state": "accepted", "capture": answer})
        op = await kit_.run(await kit_.session(), TYPE, ENTRY | target)
        (registration,) = kit_.hub.requests
        assert registration["task_capture"] == ENTRY | target
        assert (op.state, op.result) == ("succeeded", answer)

    run(rig, body)


@pytest.mark.parametrize("target", [PULL, {"kind": "task", "task_id": None}])
def test_the_open_target_of_the_entry_is_answered_as_existing(rig: Rig, target: dict[str, Any]) -> None:
    async def body(env: Any) -> None:
        kit_ = await setup(env, executors=EXECUTORS)
        kit_.hub.decisions.append({"state": "accepted", "capture": {"target": target, "existing": True}})
        op = await kit_.run(await kit_.session(), TYPE, ENTRY | NEW)
        assert (op.state, op.result) == ("succeeded", {"target": target, "existing": True})

    run(rig, body)


@pytest.mark.parametrize(
    "entry", [ENTRY, {"repo": f"{'o' * 39}/{'r' * 100}", "list": "response-times", "entry": "e" * 200}]
)
def test_the_text_and_the_entry_fit_the_description(rig: Rig, entry: dict[str, Any]) -> None:
    """The bound of `task.meta` holds the text with the line that names the entry: up to it the task is sealed, one
    character more is refused with the length this entry leaves."""

    async def body(env: Any) -> None:
        kit_ = await setup(env, executors=EXECUTORS)
        kit_.hub.decider = _captured
        sid = await kit_.session()
        room = min(4000, 4096 - len(rules.entry_line(entry)))
        op = await kit_.run(sid, TYPE, entry | {"title": "Repair", "text": "x" * room})
        assert op.state == "succeeded"
        meta = kit_.hub.requests[-1]["task_capture"]["new"]["meta_event"]
        key = scope_key("wg", WG, meta["header"]["epoch"])
        opened = parse_json(open_event(key, meta, b64u_decode(device_keys().sig_public)))
        assert isinstance(opened, dict)
        assert opened["description"] == "x" * room + rules.entry_line(entry)
        assert len(opened["description"]) == min(4096, 4000 + len(rules.entry_line(entry)))
        kit_.hub.decider = None
        kit_.hub.decisions.append({"state": "rejected", "error_code": "params_invalid"})
        op = await kit_.run(sid, TYPE, entry | {"title": "Repair", "text": "x" * (room + 1)})
        assert (op.state, op.error_code) == ("rejected", "params_invalid")
        assert "task_capture" not in kit_.hub.requests[-1]

    run(rig, body)


@pytest.mark.parametrize("text", [3705, 3706])
def test_a_long_entry_names_the_length_it_leaves(text: int) -> None:
    """4096 less the 391 characters of the longest line."""
    entry = {"repo": f"{'o' * 39}/{'r' * 100}", "list": "response-times", "entry": "e" * 200}
    params = entry | {"title": "Repair", "text": "x" * text}
    if text == 3705:
        checks._capture_check(params)
        return
    with pytest.raises(CheckFailed) as refused:
        checks._capture_check(params)
    assert refused.value.pointers == ["/params/text"]
    assert "at most 3705 characters" in str(refused.value.message)


def test_an_accepted_answer_without_a_target_fails(rig: Rig) -> None:
    async def body(env: Any) -> None:
        kit_ = await setup(env, executors=EXECUTORS)
        op = await kit_.run(await kit_.session(), TYPE, ENTRY | NEW)
        assert (op.state, op.error_code) == ("failed", "upstream_error")

    run(rig, body)


@pytest.mark.parametrize(
    "change",
    [
        {"repo": "no-slash"},
        {"list": "coverage"},
        {"entry": ""},
        {"entry": " padded"},
        {"entry": "two\nlines"},
        {"entry": "x" * 201},
        {"title": "x" * 121},
        {"text": ""},
        {"text": None},
        {"title": None, "text": None},  # no target
        {"task_id": TASK},  # a new task and an existing one
        {"title": None, "text": None, "task_id": TASK, "number": 42},
        {"title": None, "text": None, "task_id": "42"},
        {"title": None, "text": None, "number": 0},
        {"wg_id": WG},  # no parameter names a workgroup
    ],
)
def test_the_formal_checks(rig: Rig, change: dict[str, Any]) -> None:
    async def body(env: Any) -> None:
        kit_ = await setup(env, executors=EXECUTORS)
        kit_.hub.decisions.append({"state": "rejected", "error_code": "params_invalid"})
        params = {name: value for name, value in (ENTRY | NEW | change).items() if value is not None}
        op = await kit_.run(await kit_.session(), TYPE, params)
        assert (op.state, op.error_code) == ("rejected", "params_invalid")
        (registration,) = kit_.hub.requests
        assert registration["local_check"] == "rejected"
        assert "task_capture" not in registration

    run(rig, body)
