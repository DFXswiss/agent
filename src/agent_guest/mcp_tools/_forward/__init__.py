"""Forwarding helpers of the platform tools (GST-07; 03-api.md §8.1, §12; 05-runner.md §12 step 1).

A sub-package, so the tool registry (``registry.modules`` lists plain modules only) does not take it for a tool.

* ``read_tool(name, description)`` - a read tool: ``mcp.forward_query`` (journal ``platform.query``) with the handler
  limit ``READ_WAIT_SECONDS`` (05 §5.1: 10 s); no answer is the tool error ``timeout``
* ``waiting_read(call)`` - a read whose arguments carry ``wait_seconds`` (``get_operation``, ``get_subagent_result``):
  the runner holds its answer up to ``wait_seconds`` (``DEFAULT_WAIT_SECONDS``, 30, when the call gives none: the
  guest forwards that value); the guest waits that long plus ``READ_WAIT_SECONDS``, at most ``MAX_WAIT_SECONDS``
  (below the ``/mcp`` route limit of 35 s)
* ``NoAnswer`` - the ``timeout`` tool error of a read the runner did not answer in time
* ``checked_read(call, wait, **identity)`` - a read whose result must name the object asked for (``get_task``)
* ``forward(call, kind, body) -> pending_id`` - create the pending call (journal record) without waiting
* ``ask(call, kind, body, wait)`` - create the pending call and wait for the answer (``None``: none in time; the
  call then ends at once with ``guest.error pending_unanswered``, not an hour later as ``pending_expired``)
* ``outcome(call, answer, **identity)`` - the checked result of an answer: an error answer is passed on, a result
  that does not match ``mcp/tools/<tool>.output.json`` or names another object than asked for is ``unavailable``
* ``workvm_tool(name, description)`` - a work VM tool (13-work-vm.md §3, KOR-29): the call becomes the pending kind
  ``workvm`` (journal ``workvm.call {pending_id, tool, arguments}``, no read audit); the guest waits the call's
  ``wait_seconds`` (default ``WORKVM_WAIT_SECONDS``, 30) plus ``WORKVM_MARGIN_SECONDS`` (5 s), at most
  ``MAX_WAIT_SECONDS``; the tools without ``wait_seconds`` (``workvm_kill``, ``workvm_status``, ``workvm_sync``,
  ``workvm_browse``) so wait ``MAX_WAIT_SECONDS``. No answer in time is the tool error ``timeout``
  (``WorkvmNoAnswer``, ``WORKVM_NO_ANSWER``: not to repeat at once, but to look with ``workvm_status`` whether the
  command started, and to repeat only when it did not)
* ``browser_tool(name, description)`` - a platform browser tool (13-work-vm.md section 13.4, KOR-44): forwarded
  exactly like a work VM tool (pending kind ``workvm``, journal ``workvm.call``, wait ``MAX_WAIT_SECONDS``); the
  description ends with ``BROWSER_ANSWER`` (the answer every browser tool shares) and no answer in time is
  ``BrowserNoAnswer`` (the tool error ``timeout`` pointing to ``browser_snapshot``)
* ``storable(value)`` - no NUL character or lone surrogate in any string (keys included) and at most ``MAX_DEPTH``
  levels of nesting: the runner's rule for journal records (``agent_runner.operations.journal.storable``, PostgreSQL
  ``jsonb``), which skips any other record without an answer. ``read`` and ``forward`` (so ``ask`` and every read)
  refuse a call whose arguments break it with ``ToolRefused`` (``params_invalid``, journaled ``platform.refused``
  without the arguments) before anything is journaled for the runner (KOR-09, AUD-02 NA-11)

The session is always ``call.session_id``, which the MCP route resolved from the bearer token; no tool takes a session
from its arguments (a ``session_id`` argument of ``get_subagent_result`` names the child to read).
"""

from __future__ import annotations

import re
from dataclasses import replace
from typing import Any

from agent_guest.apisock import ApiSockError
from agent_guest.mcp import Tool, ToolCall, ToolError, ToolRefused, forward_query

READ_WAIT_SECONDS = 10.0
MAX_WAIT_SECONDS = 33.0
DEFAULT_WAIT_SECONDS = 30
"""The `wait_seconds` of a waiting read that gives none: a read waits, it is not repeated in short intervals."""
WORKVM_WAIT_SECONDS = 30
WORKVM_MARGIN_SECONDS = 5.0
MAX_DEPTH = 64
BROWSER_PREFIX = "browser_"
_UNSTORABLE_RE = re.compile("[\\x00\\ud800-\\udfff]")


def storable(value: object, depth: int = 0) -> bool:
    if depth > MAX_DEPTH:
        return False
    if isinstance(value, str):
        return _UNSTORABLE_RE.search(value) is None
    if isinstance(value, dict):
        return all(storable(k, depth + 1) and storable(v, depth + 1) for k, v in value.items())
    if isinstance(value, list):
        return all(storable(item, depth + 1) for item in value)
    return True


def _storable_arguments(call: ToolCall) -> None:
    if not storable(call.arguments):
        raise ToolRefused()


def read(call: ToolCall) -> Any:
    _storable_arguments(call)
    return forward_query(call, READ_WAIT_SECONDS)


def read_tool(name: str, description: str) -> Tool:
    return Tool(name=name, description=description, handler=read)


def forward(call: ToolCall, kind: str, body: dict[str, Any]) -> str:
    _storable_arguments(call)
    try:
        return call.control.pending_create(call.session_id, kind, body)
    except ApiSockError:
        raise _unreachable() from None


def ask(call: ToolCall, kind: str, body: dict[str, Any], wait: float) -> dict[str, Any] | None:
    """Its one wait is the last: a call unanswered then ends at once (`final`, `guest.error pending_unanswered`)."""
    return wait_answer(call, forward(call, kind, body), wait, final=True)


def wait_answer(call: ToolCall, pending_id: str, seconds: float, final: bool = False) -> dict[str, Any] | None:
    """The runner's answer to a pending call within `seconds` (at most the control socket's 33 s), else None; `final`
    ends a read or work VM call still unanswered then (`agent_guest.state.Pending.unanswered`)."""
    try:
        return call.control.pending_wait(pending_id, call.session_id, seconds, final=final)
    except ApiSockError:
        raise _unreachable() from None


def _unreachable() -> ToolError:
    return ToolError("unavailable", "The platform is not reachable right now. Try again later.")


def outcome(call: ToolCall, answer: dict[str, Any], **identity: str) -> Any:
    if answer["status"] == "error":
        raise ToolError(str(answer["error"]["error"]), str(answer["error"]["message"]))
    result = answer["result"]
    if call.schemas.errors(f"mcp/tools/{call.tool}.output.json", result) or any(
        result[key] != value for key, value in identity.items()
    ):
        raise ToolError("unavailable", "The platform answered with an invalid result.")
    return result


class NoAnswer(ToolError):
    """The runner did not answer a forwarded read in time (tool error ``timeout``)."""

    def __init__(self) -> None:
        super().__init__("timeout", "The platform did not answer in time. Try again later.")


def checked_read(call: ToolCall, wait: float, **identity: str) -> Any:
    answer = ask(call, "query", {"tool": call.tool, "arguments": call.arguments}, wait)
    if answer is None:
        raise NoAnswer
    return outcome(call, answer, **identity)


def waiting_read(call: ToolCall, **identity: str) -> Any:
    if "wait_seconds" not in call.arguments:
        call = replace(call, arguments={**call.arguments, "wait_seconds": DEFAULT_WAIT_SECONDS})
    wait = min(READ_WAIT_SECONDS + call.arguments["wait_seconds"], MAX_WAIT_SECONDS)
    return checked_read(call, wait, **identity)


WORKVM_NO_ANSWER = (
    "The work VM did not answer in time. Do not repeat the call yet: it may still be working (HOT-60). For "
    "workvm_exec call workvm_status: a job with this command started - follow it with workvm_output; if none is "
    "listed a minute later, nothing started and you may repeat the call. Another call may be repeated after a minute."
)
"""The `timeout` of a work VM tool: whether to repeat it (HOT-60). A runner from HOT-60 on answers a mirror that
outlasts the call itself (`unavailable`, nothing started); this sentence remains for a VM or runner that did not answer
at all."""


class WorkvmNoAnswer(ToolError):
    """The runner did not answer a work VM call in time (tool error ``timeout``); the work may still go on."""

    def __init__(self) -> None:
        super().__init__("timeout", WORKVM_NO_ANSWER)


class BrowserNoAnswer(ToolError):
    """The runner did not answer a platform browser call in time (tool error ``timeout``)."""

    def __init__(self) -> None:
        super().__init__(
            "timeout",
            "The platform browser did not answer in time; the action may still have happened. Look at the page "
            "with browser_snapshot before you repeat it.",
        )


def workvm(call: ToolCall) -> Any:
    wait = min(WORKVM_MARGIN_SECONDS + call.arguments.get("wait_seconds", WORKVM_WAIT_SECONDS), MAX_WAIT_SECONDS)
    answer = ask(call, "workvm", {"tool": call.tool, "arguments": call.arguments}, wait)
    if answer is None:
        raise BrowserNoAnswer if call.tool.startswith(BROWSER_PREFIX) else WorkvmNoAnswer
    return outcome(call, answer)


def workvm_tool(name: str, description: str) -> Tool:
    return Tool(name=name, description=description, handler=workvm)


BROWSER_ANSWER = (
    ' Every answer is the page after the action: url, title, tabs and a snapshot whose lines \'- role "name" '
    "[ref=e12]' name the elements; target is such a ref (f1e3 inside a frame) or a Playwright selector (text=Sign in, "
    "#user). snapshot false leaves the snapshot out. A failed action is ok false with error and the current page, so "
    "correct it and go on. The first browser call opens the platform browser (recorded and watched live by the user, "
    "unlike the work VM's browser); close it with request_operation browser.close when you are done."
)


def browser_tool(name: str, description: str) -> Tool:
    return workvm_tool(name, description + BROWSER_ANSWER)
