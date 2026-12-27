"""MCP tool ``request_operation`` (03-api.md §8.1, §12; 05-runner.md §12 steps 1 and 7; ADR-012).

The guest decides and executes nothing. It gives the call a new ``operation_id`` (UUIDv7) and journals it as
``operation.request {pending_id, operation_id, type, params, idempotency_key?, requested_at, local_check,
local_error?}`` (pending call of kind
``operation``) for the runner, then:

* local check (05 §12 step 1): a ``type`` that is not in ``ops/INDEX.json`` is ``unknown_type``; ``params`` that do not
  match ``ops/<type>.params.json`` (closed objects, integers never booleans) are ``params_invalid`` with the JSON
  pointers below ``/params``; a ``workvm.request`` or ``test.run`` that names a size name or a ``cpus`` that is no
  size on offer is ``vm_size_invalid`` first (``agent_guest.vmsize``: the fixed sentence and one reason); a
  ``test.run`` whose ``timeout_seconds`` is above the work time of its VM is ``params_invalid`` with the fixed
  sentence that names the limit (``agent_guest.run_timeout``, ADR-1849) before the schema check. Such a
  request is still forwarded with ``local_check:"rejected"`` and the error as ``local_error`` (binding for the
  runner: it records the operation at the hub as rejected and never executes it, contract change GST-07), and the
  tool returns ``{operation_id, status:"rejected", error}`` at once - the session's copy of an ``unknown_type`` or a
  ``params_invalid`` of the schema also names the closest types or the type's example and the next step (``explained``,
  ADR-2944); the runner gets the plain error; any other request carries
  ``local_check:"passed"`` (a hint: the runner repeats the formal checks)
* otherwise the tool waits up to ``WAIT_SECONDS`` (20 s, 03 §12) for the runner's answer to the pending call (sent when
  the operation is final, 05 §12 step 7) and returns it; no answer in time is ``{operation_id, status:"pending"}``
  (the runner pings ``operation.finished`` later; ``get_operation`` reads the result). ``mail.find`` waits for a mail
  on the device (ADR-099 section 5), so the tool waits ``WAIT_SECONDS`` plus its ``wait_seconds`` (at most
  ``MAIL_WAIT_SECONDS``, in steps of at most ``STEP_SECONDS`` of the control socket) - the session does not poll
* the draft pull request before the code (``agent_guest.draftpr``): a ``github.commit`` with a change the platform
  accepted tells the control process that the session changed that repository, and a ``github.create_pull_request``
  answered ``succeeded`` or ``duplicate`` that the task's pull request for it exists (``draft_kind``, ``draft_event``,
  api.sock op ``draft_pr.event``); the empty initial commit, refused, denied and failed answers tell nothing

Tool arguments that do not match ``mcp/tools/request_operation.input.json`` (no valid ``type``, a wrong type, an
extra key) are refused by the MCP server (``params_invalid``) before this handler runs; the handler itself refuses a
call without a ``params`` object or ``params_json`` the same way: without them there is no ``operation.request`` body
to record (decisions GST-07). Both messages carry the example of the type and the next step (``unmatched``,
``reference.params_invalid``), and so does an answer ``rejected`` with ``params_invalid`` that the platform gives within
the wait, after its own words. An answer read later with ``get_operation`` and an operation that ends ``failed`` keep
the platform's words alone.

``params_json`` (task #813): the parameters may also come as the text of one JSON object. A tool input that is an
object of free keys (``params`` has no properties) arrives empty on a model path that cannot produce such an object
(the platform model: every call arrived as ``{"params": {}}`` and was refused ``params_invalid``), while a string field
arrives as it was written. ``object_argument`` decodes it before anything else, with the checks the object form gets:
the strict parser of ``/mcp`` (``routing.parse_json``: no duplicate keys, no ``NaN``/``Infinity``, bounded nesting)
and the runner's storable rule (``_forward.storable``); so the local check, the journal and the runner see the same
``params`` object as with the object form. An absent or empty ``params`` next to it is ignored (such a path sends the
empty object as well). Both forms with content, neither form, or a text that is not one such JSON object are refused
like arguments that break the input schema (``ToolRefused``, ``params_invalid``, journaled ``platform.refused``):
nothing is forwarded. Their texts say which form to send, which the general text of ``ToolRefused`` ("The arguments
do not match the tool.") cannot. ``dfx_debug`` takes its ``where`` the same way (``where_json``).
"""

from __future__ import annotations

import json
import sys
import threading
import time
from typing import Any

from agent_guest import reference, run_timeout, vmsize
from agent_guest.clock import Clock, SystemClock, iso_ms, uuid7
from agent_guest.mcp import NO_MATCH, Tool, ToolCall, ToolError, ToolRefused
from agent_guest.mcp_tools import _forward, get_reference
from agent_guest.routing import parse_json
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
        return {"code": "unknown_type", "message": reference.UNKNOWN_TYPE}
    sized = vmsize.operation_error(kind, params)
    if sized is not None:
        return sized
    longer = run_timeout.operation_error(kind, params)
    if longer is not None:
        return longer
    violations = schemas.errors(f"ops/{kind}.params.json", params)
    if not violations:
        return None
    error: dict[str, Any] = {"code": "params_invalid", "message": reference.PARAMS_INVALID}
    found = [f"/params{pointer}" for pointer in pointers(violations)]
    found = [pointer for pointer in found if len(pointer) <= MAX_POINTER_LENGTH]
    if found:
        error["pointers"] = found
    return error


def explained(kind: str, error: dict[str, Any], reader: reference.Reader | None) -> dict[str, Any]:
    """The local error as the session reads it: with what helps it to request again (``reference``), None as the reader
    when the reference cannot be read. An error that names its own remedy (``vmsize``, ``run_timeout``) stays as it
    is."""
    if error.get("message") == reference.UNKNOWN_TYPE:
        return {**error, "message": reference.unknown_type(kind, reader)}
    if error.get("message") == reference.PARAMS_INVALID:
        return {**error, "message": reference.params_invalid(kind, reader)}
    return error


def reader_of(call: ToolCall) -> reference.Reader | None:
    """The session as a reader of the reference; None when it cannot be read: a refusal never fails for that."""
    try:
        return get_reference.reader_of(call)
    except ToolError:
        return None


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


def object_argument(arguments: dict[str, Any], name: str) -> dict[str, Any] | None:
    """The object argument ``name``, given as an object or as JSON text in ``<name>_json`` (module docstring): the
    text wins over an absent or empty object; ``ToolRefused`` (``params_invalid``) when both carry something or the
    text is not one JSON object; None when neither is given."""
    encoded = f"{name}_json"
    given = arguments.get(name)
    if encoded not in arguments:
        return given
    if given:
        raise ToolRefused(message=f"Give {name} or {encoded}, not both.")
    try:
        value = parse_json(arguments[encoded].encode("utf-8"), gated=False)
    except ValueError:  # also a lone surrogate (UnicodeEncodeError) and a nesting too deep to parse
        value = None
    # the object form's checks: the strict parser of `/mcp` above, the runner's storable rule here (at the depth the
    # object has among the arguments)
    if not isinstance(value, dict) or not _forward.storable(value, 1):
        raise ToolRefused(message=f"{encoded} is not the text of one JSON object (/{encoded}).")
    return value


def unmatched(call: ToolCall) -> str:
    """The message for arguments the input schema refuses, for example ``params`` that is no object: the help of the
    type when the call names one."""
    kind = call.arguments.get("type")
    return reference.params_invalid(kind, reader_of(call), NO_MATCH) if isinstance(kind, str) else NO_MATCH


NO_PARAMS = "The arguments need params (an object) or params_json (that object as JSON text)."


def request_operation(call: ToolCall) -> Any:
    kind = call.arguments["type"]
    try:
        params = object_argument(call.arguments, "params")
        if params is None:
            raise ToolRefused(message=NO_PARAMS)
    except ToolRefused as refused:
        raise ToolRefused(message=reference.params_invalid(kind, reader_of(call), refused.message)) from None
    now = clock.now()
    operation_id = uuid7(now)
    body: dict[str, Any] = {
        "operation_id": operation_id,
        "type": call.arguments["type"],
        "params": params,
        "requested_at": iso_ms(now),
    }
    if "idempotency_key" in call.arguments:
        body["idempotency_key"] = call.arguments["idempotency_key"]
    error = local_check(call.schemas, body["type"], body["params"])
    if error is not None:
        _forward.forward(call, "operation", {**body, "local_check": "rejected", "local_error": error})
        return {
            "operation_id": operation_id,
            "status": "rejected",
            "error": explained(body["type"], error, reader_of(call)),
        }
    answer = ask(call, body)
    if answer is None:
        result: dict[str, Any] = {"operation_id": operation_id, "status": "pending"}
    else:
        result = _forward.outcome(call, answer, operation_id=operation_id)
        if result["status"] == "rejected" and result.get("error", {}).get("code") == "params_invalid":
            said = result["error"].get("message", reference.PARAMS_INVALID)
            told = reference.params_invalid(kind, reader_of(call), said, elsewhere=True)
            result = {**result, "error": {**result["error"], "message": told}}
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
    "subagent.request, person.request, mail.find) with its parameters; returns the result, or status pending after "
    "20 s (then use get_operation); mail.find waits for its wait_seconds on the platform. A session asks no question "
    "(human.question and human.approval are refused): decide yourself, record the decision and its reason, go on. "
    "person.request records an open step for a person, the task owner included, with its reason: sign_in, "
    "missing_access, reserved_approval, order_conflict or security. GitHub writes to a "
    "repository the account may only read go through the account's fork by themselves (the result names it as fork); "
    "always name the original repository. Give the parameters as the object params, or as params_json, the same "
    'object as JSON text (e.g. "{\\"repo\\":\\"example-org/example-repo\\",\\"number\\":42}"), when your params '
    "object arrives empty (params_invalid with an empty params).",
    handler=request_operation,
    refusal=unmatched,
)
