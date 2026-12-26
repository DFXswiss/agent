"""MCP tool ``get_reference`` (03-api.md section 8.1, ADR-2944): the rules a session reads on demand.

Answered by the guest itself from the files of the image (``agent_guest.reference``); nothing goes to the runner or the
hub. Exactly one of ``operation`` and ``topic`` (a tool input schema is a plain object, so the handler checks it like
``get_whiteboard``). The answer is filtered with the audience and the switches of the session's start (api.sock op
``reference.reader``). It holds no platform data, so the call is neither journaled nor audited
(``mcp.UNJOURNALED_TOOLS``).
"""

from __future__ import annotations

from typing import Any

from agent_guest import harness, reference
from agent_guest.apisock import ApiSockError
from agent_guest.mcp import Tool, ToolCall, ToolError, ToolRefused

ANSWERS = {"operation": reference.operation, "topic": reference.topic}
"""The kinds of the reference, each an argument of the tool."""


def reader_of(call: ToolCall) -> reference.Reader:
    """The session of the call as a reader of the installed reference; ``ToolError`` when either cannot be read.
    ``request_operation`` asks the same way for the message of a refusal."""
    try:
        session = call.control.call("reference.reader", {"session_id": call.session_id})
        rules = reference.installed()
    except (ApiSockError, harness.HarnessError):
        raise ToolError("unavailable", "The reference cannot be read right now. Try again later.") from None
    audience = harness.Audience.of(session["depth"], session["profile"])
    return reference.Reader(rules, call.schemas, audience, frozenset(session["switches"]))


def get_reference(call: ToolCall) -> Any:
    if len(call.arguments) != 1:
        raise ToolRefused(message=f"Give exactly one of {' and '.join(ANSWERS)}.")
    [(kind, name)] = call.arguments.items()
    return ANSWERS[kind](reader_of(call), name)


TOOL = Tool(
    name="get_reference",
    description="Read a part of this session's rules that is not in your instructions: operation (an operation type, "
    "for example github.commit) returns its rules, its example, its parameters and whether this session may request "
    "it; topic returns the rules of that topic. Give exactly one of them. An unknown name returns the names that "
    "exist, each with when to read it. Read the entry of an operation type before you first request it.",
    handler=get_reference,
)
