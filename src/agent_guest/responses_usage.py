"""The ``usage`` of a Responses-wire answer on the direct path of the second agent program (owner decision of
2026-12-14: it runs exactly like the first program, whose gateway journals one ``usage`` record per forwarded request,
``gateway.Gateway._usage``).

``ResponsesMeter`` reads the answer as it is streamed to the program, without changing a byte:

* a server-sent event stream: the ``usage`` of the event that ends the response (``response.completed``,
  ``response.incomplete`` or ``response.failed``: ``{"response": {"usage": ...}}``);
* a JSON answer: its top-level ``usage``;
* an error answer: ``refusal`` ``model_not_in_plan`` when the provider's message says the access does not cover the
  model (``refused_model``; the parts of the central relay's Responses wire,
  ``agent_runner.relay.program_families.REFUSAL_PARTS``, hold the same). As for the first program's gateway
  (``gateway.refusal_of``) the record names the classification and the model, never the provider's text: a journal
  record holds no answer text, and an error message may repeat parts of the request;
* ``overflow``: the provider refused the request as too long (``too_long``), in the event that ends a stream or in an
  error answer, and ``accepted``: it answered the request without an error.

Which of the two forms an answer has, and where its events begin and end, is read as for the first program
(``answers.AnswerReader``). A stream that names no ``Content-Type`` was read as JSON before and had zero tokens. That
the provider's endpoint for a subscription login answers so is inferred from reports of other projects, not captured in
the platform's own traffic.

The Responses usage counts cached input inside ``input_tokens`` and reasoning inside ``output_tokens``
(``input_tokens_details.cached_tokens``, ``output_tokens_details.reasoning_tokens``); the record keeps the first
program's meaning: ``input_tokens`` without the cached part, which is ``cache_read_tokens``, and ``thinking_tokens``
the reasoning part.

A JSON answer or an event above ``MAX_ANSWER_BYTES`` is not read (``unread``; the event that ends a stream carries the
whole answer, so both have one bound). An answer whose usage was not read has zero tokens, never a guess.

Reading never interrupts the answer: data that is no JSON, is nested too deeply or has another shape names no usage,
and whoever feeds the meter ends its reading (``lose``) should it fail in any other way (``gateway.guarded``).

``WindowMeter`` reads the same way the answer that reaches the program only when it holds no tool call.

Pure module, standard library only.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterator, Mapping
from typing import Any

from agent_guest.answers import AnswerReader, Event
from agent_guest.routing import parse_json

MAX_ANSWER_BYTES = 4 * 1024 * 1024
COUNT_MAX = 9007199254740991
"""The largest count a journal record takes (``gateway.COUNT_MAX``)."""
END_EVENTS = frozenset({"response.completed", "response.incomplete", "response.failed"})
REFUSAL_PARTS = (
    "does not have access to model",
    "do not have access to the model",
    "model is not available",
    "not available for your plan",
    "model is not supported when using",
    "model requires a newer version of",
)
"""Parts of the provider's error message (lower case) that say the access does not cover the requested model. The
next to last is the answer of the subscription endpoint for a model the provider retired for its own sign-in (`400`,
"The '<model>' model is not supported when using ... with a ... account."), the case of 2026-12-28 in which every
session of the family's former default failed at its start. The last is its answer for a model that needs a newer
version of the program than the pinned one (`400`, "The '<model>' model requires a newer version of ... Please upgrade
to the latest app or CLI."): the pinned program cannot run that model, which for the hub is the same as a refused
model until a newer program is pinned."""
MODEL_NOT_IN_PLAN = "model_not_in_plan"
CONTEXT_OVERFLOW = "context_length_exceeded"
"""The provider's error code for a request that does not fit the model's context window. The pinned program (0.166.0)
decides by the same code, not by the message - but only in a stream's ``response.failed``: the same code in an error
answer (`400`) is an error without a class for it, so the program's own error class does not name every refusal."""


def _count(value: object) -> int:
    return value if type(value) is int and 0 <= value <= COUNT_MAX else 0


def refused_model(answer: object) -> bool:
    """The error answer says the access does not cover the requested model (`REFUSAL_PARTS`): its message in
    ``error.message``, the form of the API, or in a top-level ``detail`` text, the form of the subscription endpoint.
    Only the classification leaves this function: the message itself is never journaled (module docstring)."""
    if not isinstance(answer, dict):
        return False
    error = answer.get("error")
    message = error.get("message") if isinstance(error, dict) else None
    if not isinstance(message, str):
        detail = answer.get("detail")
        message = detail if isinstance(detail, str) else None
    return isinstance(message, str) and any(part in message.lower() for part in REFUSAL_PARTS)


def too_long(answer: object) -> bool:
    """``answer``, an error answer or the response of a stream's last event, names `CONTEXT_OVERFLOW` as its error."""
    error = answer.get("error") if isinstance(answer, dict) else None
    return isinstance(error, dict) and error.get("code") == CONTEXT_OVERFLOW


class ResponsesMeter:
    """Reads the usage of one answer (module docstring)."""

    def __init__(self, *, status: int) -> None:
        self.status = status
        self.size = 0
        self.unread = False
        """A part of the answer was too long or nested too deeply to read, or its reading failed (``lose``)."""
        self.usage: dict[str, Any] | None = None
        self.refusal: str | None = None
        self.overflow = False
        """The provider refused the request as too long for the model's context window (``too_long``)."""
        self.accepted = False
        """The answer ended as a response of the model, not as an error; False for one broken off before its end."""
        self._lost = False
        self._reader = AnswerReader(max_json=MAX_ANSWER_BYTES, max_event=MAX_ANSWER_BYTES)

    def feed(self, chunk: bytes) -> None:
        self.size += len(chunk)
        if not self._lost:
            self._read(self._reader.feed(chunk))

    def lose(self) -> None:
        """Reading failed: nothing more of the answer is read, only its size is counted on. What was read before
        stays; without it the answer names no usage."""
        self._lost = self.unread = True
        self._reader.clear()

    def _read(self, events: list[Event]) -> None:
        self.unread = self.unread or self._reader.unread
        for _name, data in events:
            event = self._parse(data)
            kind = event.get("type")
            if isinstance(kind, str) and kind in END_EVENTS:
                response = event.get("response")
                self.accepted = kind != "response.failed"
                self.overflow = not self.accepted and too_long(response)
                usage = response.get("usage") if isinstance(response, dict) else None
                if isinstance(usage, dict):
                    self.usage = usage

    def _parse(self, data: bytes | None) -> dict[str, Any]:
        """The JSON object ``data`` is; an empty one for anything else."""
        try:
            found = json.loads(data) if data else None
        except RecursionError:
            self.unread = True
            return {}
        except ValueError:
            return {}
        return found if isinstance(found, dict) else {}

    def finish(self) -> None:
        """The end of the answer: a JSON answer (or the last event of a stream without its empty line) is read now."""
        if self._lost:
            return
        self._read(self._reader.finish())
        answer = self._parse(self._reader.text)
        self._reader.clear()
        usage = answer.get("usage")
        if isinstance(usage, dict):
            self.usage = usage
            self.accepted = self.status < 400
        if self.status >= 400 and refused_model(answer):
            self.refusal = MODEL_NOT_IN_PLAN
        if self.status >= 400 and too_long(answer):
            self.overflow = True

    def tokens(self) -> dict[str, int]:
        """The token counts of the record in the first program's meaning (module docstring)."""
        usage = self.usage or {}
        given = usage.get("input_tokens_details")
        said = usage.get("output_tokens_details")
        cached = _count(given.get("cached_tokens")) if isinstance(given, dict) else 0
        reasoning = _count(said.get("reasoning_tokens")) if isinstance(said, dict) else 0
        total_in = _count(usage.get("input_tokens"))
        return {
            "input_tokens": max(total_in - cached, 0),
            "output_tokens": _count(usage.get("output_tokens")),
            "cache_read_tokens": min(cached, total_in) if total_in else cached,
            "cache_write_tokens": 0,
            "thinking_tokens": reasoning,
        }


EVENT_TYPE_RE = re.compile(r"[a-z][a-z0-9_.]{0,127}")
"""The ``type`` of an event the gateway writes again (``gateway.window_stream``)."""
SPOKEN_ITEMS = frozenset({"message", "reasoning"})
"""The output items that are only text. Every other one, also one not known here, may make the program act."""


def _output(body: Mapping[str, Any]) -> Iterator[object]:
    """The output items ``body`` names: the one of an event, those of a response."""
    if "item" in body:
        yield body["item"]
    output = body.get("output")
    yield from output if isinstance(output, list) else ([] if output is None else [output])


def calls_a_tool(body: Mapping[str, Any]) -> bool:
    """Whether an event or a JSON answer holds anything but text and reasoning: an output item outside
    ``SPOKEN_ITEMS``, in itself or in the response it carries, or the event of a part of a call."""
    kind, response = body.get("type"), body.get("response")
    items = [*_output(body), *(_output(response) if isinstance(response, dict) else ())]
    spoken = all(isinstance(item, dict) and item.get("type") in SPOKEN_ITEMS for item in items)
    return not spoken or (isinstance(kind, str) and ("_call" in kind or ".mcp_" in kind))


class WindowMeter(ResponsesMeter):
    """Reads the answer to a request forwarded outside a confirmed turn (``relay_gateway._window_answer``): every event
    or the JSON object is kept as parsed, for the program gets nothing but these, and checked for a tool call. What
    cannot be read, or may be cut off, is ``unread``, by the rules of the first program's (``gateway.UsageMeter``); so
    is a stream without an event that ends the response (``END_EVENTS``), also when its last event is whole."""

    def __init__(self, *, status: int) -> None:
        super().__init__(status=status)
        self.events: list[dict[str, Any]] = []
        self.answer: dict[str, Any] | None = None
        self.tool_call = False

    def _parse(self, data: bytes | None) -> dict[str, Any]:
        """Read strictly, as the first program's window answer (``routing.parse_json``): one that repeats a field is not
        readable, so ``unread``."""
        try:
            found = parse_json(data) if data else None
        except ValueError:
            return {}
        return found if isinstance(found, dict) else {}

    def _read(self, events: list[Event]) -> None:
        super()._read(events)
        for _name, data in events:
            if data is None:
                continue
            event = self._parse(data)
            kind = event.get("type")
            if not isinstance(kind, str) or not EVENT_TYPE_RE.fullmatch(kind):
                self.unread = True
                continue
            self.events.append(event)
            self.tool_call = self.tool_call or calls_a_tool(event)

    def finish(self) -> None:
        if self._reader.json:
            self.answer = self._parse(self._reader.text)
            self.tool_call = self.tool_call or calls_a_tool(self.answer)
            self.unread = self.unread or not self.answer or self._reader.marked or self._reader.unread
        else:
            ended = any(event["type"] in END_EVENTS for event in self.events)
            bare_error = self.status >= 400 and not self.events  # an error answer without a body keeps its status
            self.unread = self.unread or self._reader.unfinished or not (ended or bare_error)
        super().finish()
