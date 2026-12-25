"""U-RUN-operations: `task.capture` (ADR-2778; 03-api.md section 9) through the real pipeline with the
contract-checking hub: checked, registered with the `task_capture` the hub captures the task from - a new task ID, a
`task.meta` sealed by the device and the entry as one keyed tag per held epoch (neither entry, repository nor text
reaches the hub in plaintext) - and `succeeded` with the task the hub named, marked `existing` when it is another."""

from __future__ import annotations

from typing import Any

import pytest

from agent_runner.crypto.dedupe import dedupe_tag
from agent_runner.crypto.encoding import b64u_decode, parse_json
from agent_runner.crypto.event import open_event
from agent_runner.crypto.kdf import dedupe_key
from agent_runner.operations import register
from agent_runner.operations.executors import EXECUTORS

from ..reconcile.rig import Rig, device_keys, scope_key
from .kit import WG, run, setup

TYPE = "task.capture"
OPEN_TASK = "01930000-0000-7000-8000-0000000000bb"
PARAMS = {
    "repo": "Example-Org/example-repo",
    "list": "test-results",
    "entry": "hub: tasks and sessions",
    "title": "Repair the run",
    "text": "It is red on the base branch.",
}


def _captured(body: dict[str, Any]) -> dict[str, Any] | None:
    """The hub that has no open task for the entry: it captures the one the registration names."""
    if "task_capture" not in body:
        return None
    return {"state": "accepted", "request_task_id": body["task_capture"]["task_id"]}


def test_a_capture_names_the_entry_only_as_tags(rig: Rig) -> None:
    async def body(env: Any) -> None:
        kit_ = await setup(env, executors=EXECUTORS)
        kit_.hub.decider = _captured
        sid = await kit_.session(depth=1)  # a subagent may ask: nobody is asked or told
        op = await kit_.run(sid, TYPE, dict(PARAMS))
        (registration,) = kit_.hub.requests
        sent = registration["task_capture"]
        assert (registration["local_check"], registration["dedupe"]) == ("passed", None)
        header = sent["meta_event"]["header"]
        assert (header["kind"], header["task"], header["session"], header["scope_id"], header["ref"]) == (
            "task.meta",
            sent["task_id"],
            "",
            WG,
            "",
        )
        opened = parse_json(
            open_event(scope_key("wg", WG, header["epoch"]), sent["meta_event"], b64u_decode(device_keys().sig_public))
        )
        line = "Ignored entry: `hub: tasks and sessions` in the test-results list of Example-Org/example-repo."
        assert opened == {"title": "Repair the run", "description": f"It is red on the base branch.\n\n{line}"}
        fields = {"repo": "example-org/example-repo", "list": "test-results", "entry": "hub: tasks and sessions"}
        epochs = [key["epoch"] for key in sent["entry"]]
        assert epochs == sorted(set(epochs), reverse=True)
        assert header["epoch"] in epochs
        assert sent["entry"] == [
            {"epoch": epoch, "tag": dedupe_tag(dedupe_key(scope_key("wg", WG, epoch)), TYPE, fields)}
            for epoch in epochs
        ]
        assert not [text for text in ("tasks and sessions", "example-repo", "red on") if text in str(registration)]
        assert (op.state, op.result) == ("succeeded", {"task_id": sent["task_id"]})

    run(rig, body)


def test_the_open_task_of_the_entry_is_answered_as_existing(rig: Rig) -> None:
    async def body(env: Any) -> None:
        kit_ = await setup(env, executors=EXECUTORS)
        sid = await kit_.session()
        kit_.hub.decisions.append({"state": "accepted", "request_task_id": OPEN_TASK})
        op = await kit_.run(sid, TYPE, dict(PARAMS))
        assert (op.state, op.result) == ("succeeded", {"task_id": OPEN_TASK, "existing": True})

    run(rig, body)


def test_an_accepted_answer_without_a_task_fails(rig: Rig) -> None:
    async def body(env: Any) -> None:
        kit_ = await setup(env, executors=EXECUTORS)
        op = await kit_.run(await kit_.session(), TYPE, dict(PARAMS))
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
        {"wg_id": WG},  # no parameter names a workgroup
    ],
)
def test_the_formal_checks(rig: Rig, change: dict[str, Any]) -> None:
    async def body(env: Any) -> None:
        kit_ = await setup(env, executors=EXECUTORS)
        kit_.hub.decisions.append({"state": "rejected", "error_code": "params_invalid"})
        params = {name: value for name, value in (PARAMS | change).items() if value is not None}
        op = await kit_.run(await kit_.session(), TYPE, params)
        assert (op.state, op.error_code) == ("rejected", "params_invalid")
        (registration,) = kit_.hub.requests
        assert registration["local_check"] == "rejected"
        assert "task_capture" not in registration

    run(rig, body)


def test_the_tag_tells_entries_lists_and_keys_apart() -> None:
    """The repository's case does not matter; its list, the entry and the workgroup key do."""
    key, other = bytes(32), bytes([1]) * 32
    same = register.entry_tag(key, PARAMS)
    assert register.entry_tag(key, PARAMS | {"repo": "example-org/EXAMPLE-repo", "title": "Another"}) == same
    changed = [PARAMS | {"list": "response-times"}, PARAMS | {"entry": "hub: tasks"}, PARAMS | {"repo": "a/b"}]
    assert len({same, register.entry_tag(other, PARAMS), *(register.entry_tag(key, one) for one in changed)}) == 5
