"""MCP tool ``request_operation`` (03-api.md §8.1, §12; 05-runner.md §12 steps 1 and 7; ADR-012).

The guest decides and executes nothing. It gives the call a new ``operation_id`` (UUIDv7) and journals it as
``operation.request {pending_id, operation_id, type, params, idempotency_key?, requested_at, local_check,
local_error?}`` (pending call of kind
``operation``) for the runner, then:

* local check (05 §12 step 1): a ``type`` that is not in ``ops/INDEX.json`` is ``unknown_type``; ``params`` that do not
  match ``ops/<type>.params.json`` (closed objects, integers never booleans) are ``params_invalid`` with the JSON
  pointers below ``/params``. Such a request is still forwarded with ``local_check:"rejected"`` and the error as
  ``local_error`` (binding for the runner: it records the operation at the hub as rejected and never executes it,
  contract change GST-07), and the tool returns ``{operation_id, status:"rejected", error}`` at once; any other
  request carries ``local_check:"passed"`` (a hint: the runner repeats the formal checks)
* otherwise the tool waits up to ``WAIT_SECONDS`` (20 s, 03 §12) for the runner's answer to the pending call (sent when
  the operation is final, 05 §12 step 7) and returns it; no answer in time is ``{operation_id, status:"pending"}``
  (the runner pings ``operation.finished`` later; ``get_operation`` reads the result). ``mail.find`` waits for a mail
  on the device (ADR-099 section 5), so the tool waits ``WAIT_SECONDS`` plus its ``wait_seconds`` (at most
  ``MAIL_WAIT_SECONDS``, in steps of at most ``STEP_SECONDS`` of the control socket) - the session does not poll
* the draft pull request before the code (``agent_guest.draftpr``): a ``github.commit`` with a change the platform
  accepted tells the control process that the session changed that repository, and a ``github.create_pull_request``
  answered ``succeeded`` or ``duplicate`` that the task's pull request for it exists (``draft_kind``, ``draft_event``,
  api.sock op ``draft_pr.event``); the empty initial commit, refused, denied and failed answers tell nothing

Tool arguments that do not match ``mcp/tools/request_operation.input.json`` are refused by the MCP server
(``params_invalid``) before this handler runs: without a valid ``type`` and ``params`` object there is no
``operation.request`` body to record (decisions GST-07).
"""

from __future__ import annotations

import json
import sys
import threading
import time
from typing import Any

from agent_guest.clock import Clock, SystemClock, iso_ms, uuid7
from agent_guest.mcp import Tool, ToolCall
from agent_guest.mcp_tools import _forward
from agent_guest.schema import SchemaSet, pointers

WAIT_SECONDS = 20.0
MAIL_WAIT_SECONDS = 320.0
STEP_SECONDS = 25.0
"""One wait of the control socket (`journal.MAX_WAIT_SECONDS`)."""
MAX_POINTER_LENGTH = 256
PULL_TYPE = "github.create_pull_request"
clock: Clock = SystemClock()

_types: dict[str, frozenset[str]] = {}
_types_lock = threading.Lock()


def known_types(schemas: SchemaSet) -> frozenset[str]:
    """The operation types of ``ops/INDEX.json`` (read once per contract directory)."""
    key = str(schemas.root)
    with _types_lock:
        found = _types.get(key)
        if found is None:
            index = json.loads((schemas.root / "ops" / "INDEX.json").read_text(encoding="utf-8"))
            found = _types[key] = frozenset(str(entry["type"]) for entry in index["types"])
        return found


def local_check(schemas: SchemaSet, kind: str, params: dict[str, Any]) -> dict[str, Any] | None:
    """The operation error of a request the guest already knows to be invalid, else ``None``."""
    if kind not in known_types(schemas):
        return {"code": "unknown_type", "message": "The operation type is not known."}
    violations = schemas.errors(f"ops/{kind}.params.json", params)
    if not violations:
        return None
    error: dict[str, Any] = {"code": "params_invalid", "message": "The parameters do not match the operation type."}
    found = [f"/params{pointer}" for pointer in pointers(violations)]
    found = [pointer for pointer in found if len(pointer) <= MAX_POINTER_LENGTH]
    if found:
        error["pointers"] = found
    return error


def wait_for(kind: str, params: dict[str, Any]) -> float:
    """How long the tool waits for the answer of an operation (module docstring)."""
    if kind != "mail.find":
        return WAIT_SECONDS
    return min(WAIT_SECONDS + float(params.get("wait_seconds", 0)), MAIL_WAIT_SECONDS)


def ask(call: ToolCall, body: dict[str, Any]) -> dict[str, Any] | None:
    """Forward a checked request and wait for the runner's answer (module docstring); None when it is not final in
    time. ``dfx_debug`` asks the same way."""
    deadline = time.monotonic() + wait_for(body["type"], body["params"])
    pending_id = _forward.forward(call, "operation", {**body, "local_check": "passed"})
    while True:
        step = min(max(deadline - time.monotonic(), 0.0), STEP_SECONDS)
        answer = _forward.wait_answer(call, pending_id, step)
        if answer is not None or time.monotonic() >= deadline:
            return answer


def request_operation(call: ToolCall) -> Any:
    now = clock.now()
    operation_id = uuid7(now)
    body: dict[str, Any] = {
        "operation_id": operation_id,
        "type": call.arguments["type"],
        "params": call.arguments["params"],
        "requested_at": iso_ms(now),
    }
    if "idempotency_key" in call.arguments:
        body["idempotency_key"] = call.arguments["idempotency_key"]
    error = local_check(call.schemas, body["type"], body["params"])
    if error is not None:
        _forward.forward(call, "operation", {**body, "local_check": "rejected", "local_error": error})
        return {"operation_id": operation_id, "status": "rejected", "error": error}
    answer = ask(call, body)
    if answer is None:
        result: dict[str, Any] = {"operation_id": operation_id, "status": "pending"}
    else:
        result = _forward.outcome(call, answer, operation_id=operation_id)
    draft_event(call, body, result)
    return result


COMMIT_TYPE = "github.commit"
DONE_STATUSES = frozenset({"succeeded", "duplicate"})


def draft_kind(body: dict[str, Any], result: dict[str, Any]) -> str | None:
    """The ``draft_pr.event`` kind of an answer (``agent_guest.draftpr``), None when it tells nothing: ``opened`` for a
    ``github.create_pull_request`` that succeeded (or was a duplicate of one); ``commit`` for a ``github.commit`` with a
    change the platform accepted - done with ``files_changed`` above 0, or ``pending`` without ``allow_empty`` (the
    signed empty initial commit of the draft is no change); refused, denied and failed answers tell nothing."""
    status = result.get("status")
    if body["type"] == PULL_TYPE:
        return "opened" if status in DONE_STATUSES else None
    if body["type"] != COMMIT_TYPE:
        return None
    if status == "pending":
        return None if body["params"].get("allow_empty") is True else "commit"
    done = result.get("result")
    changed = isinstance(done, dict) and done.get("files_changed", 0) > 0
    return "commit" if status in DONE_STATUSES and changed else None


def draft_event(call: ToolCall, body: dict[str, Any], result: dict[str, Any]) -> None:
    """Tell the control process about a change or an opened pull request of the session (api.sock op
    ``draft_pr.event``, module docstring). A failure of that op is only written to stderr: the answer of the operation
    matters more than the guest's note of it."""
    kind = draft_kind(body, result)
    if kind is None:
        return
    try:
        call.control.call(
            "draft_pr.event", {"session_id": call.session_id, "kind": kind, "repo": body["params"]["repo"]}
        )
    except Exception as exc:
        sys.stderr.write(f"agent-guest-api: draft_pr.event failed: {type(exc).__name__}\n")


TOOL = Tool(
    name="request_operation",
    description="Request a platform operation (for example github.checkout, github.commit, github.create_pull_request, "
    "subagent.request, human.question, mail.find) with its parameters; returns the result, or status pending after "
    "20 s (then use get_operation); mail.find waits for its wait_seconds on the platform. GitHub writes to a "
    "repository the account may only read go through the account's fork by themselves (the result names it as fork); "
    "always name the original repository.",
    handler=request_operation,
)
