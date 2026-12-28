"""The ``usage`` of a Responses-wire answer on the direct path of the second agent program (owner decision of
2026-12-14: it runs exactly like the first program, whose gateway journals one ``usage`` record per forwarded request,
``gateway.Gateway._usage``).

``ResponsesMeter`` reads the answer as it is streamed to the program, without changing a byte:

* a server-sent event stream: the ``usage`` of the event that ends the response (``response.completed``,
  ``response.incomplete`` or ``response.failed``: ``{"response": {"usage": ...}}``);
* a JSON answer: its top-level ``usage``;
* an error answer: ``refusal`` ``model_not_in_plan`` when the provider's message says the access does not cover the
  model (the parts of the central relay's Responses wire, ``agent_runner.relay.program_families.REFUSAL_PARTS``).

Which of the two forms an answer has is read from the answer itself, never from its ``Content-Type``: a JSON answer is
an object and begins with ``{``, which no line of an event stream does. A stream that names no ``Content-Type`` was
read as JSON before and had zero tokens. That the provider's endpoint for a subscription login answers so is inferred
from reports of other projects, not captured in the platform's own traffic.

The Responses usage counts cached input inside ``input_tokens`` and reasoning inside ``output_tokens``
(``input_tokens_details.cached_tokens``, ``output_tokens_details.reasoning_tokens``); the record keeps the first
program's meaning: ``input_tokens`` without the cached part, which is ``cache_read_tokens``, and ``thinking_tokens``
the reasoning part. A JSON answer or one line of a stream above ``MAX_ANSWER_BYTES`` is not read (``unread``; the event
that ends a stream carries the whole answer, so both have one bound). The lines after such a line are read on, as the
first program's meter does (``gateway.UsageMeter``). An answer whose usage was not read has zero tokens, never a
guess.

Pure module, standard library only.
"""

from __future__ import annotations

import json
from typing import Any

MAX_ANSWER_BYTES = 4 * 1024 * 1024
END_EVENTS = frozenset({"response.completed", "response.incomplete", "response.failed"})
REFUSAL_PARTS = (
    "does not have access to model",
    "do not have access to the model",
    "model is not available",
    "not available for your plan",
)
MODEL_NOT_IN_PLAN = "model_not_in_plan"


def _count(value: object) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else 0


class ResponsesMeter:
    """Reads the usage of one answer (module docstring)."""

    def __init__(self, *, status: int) -> None:
        self.status = status
        self.size = 0
        self.unread = False
        """A part of the answer was too long to read."""
        self.usage: dict[str, Any] | None = None
        self.refusal: str | None = None
        self._json: bool | None = None
        """The answer is a JSON object, not an event stream; None before its first byte that is no white space."""
        self._buffer = bytearray()
        self._skipping = False
        """The rest of the JSON answer, or of the line being read, is not kept."""

    def feed(self, chunk: bytes) -> None:
        self.size += len(chunk)
        if self._json is None:
            chunk = chunk.lstrip()
            if not chunk:
                return
            self._json = chunk.startswith(b"{")
        if self._json:
            self._keep(chunk)
            return
        *ended, rest = chunk.split(b"\n")
        for part in ended:
            self._keep(part)
            self._line(bytes(self._buffer))
            self._buffer.clear()
            self._skipping = False
        self._keep(rest)

    def _keep(self, part: bytes) -> None:
        if self._skipping:
            return
        self._buffer += part
        if len(self._buffer) > MAX_ANSWER_BYTES:
            self._skipping = self.unread = True
            self._buffer.clear()

    def _line(self, line: bytes) -> None:
        if not line.startswith(b"data:"):
            return
        try:
            event = json.loads(line[5:].strip())
        except (ValueError, UnicodeDecodeError):
            return
        if isinstance(event, dict) and event.get("type") in END_EVENTS:
            response = event.get("response")
            usage = response.get("usage") if isinstance(response, dict) else None
            if isinstance(usage, dict):
                self.usage = usage

    def finish(self) -> None:
        """The end of the answer: a JSON answer (or the last line of a stream without a newline) is read now."""
        rest = bytes(self._buffer)
        self._buffer.clear()
        if not self._json:
            self._line(rest)
            return
        try:
            answer = json.loads(rest)  # begins with `{`: an object, or it does not parse (nothing kept, broken off)
        except (ValueError, UnicodeDecodeError):
            return
        usage = answer.get("usage")
        if isinstance(usage, dict):
            self.usage = usage
        error = answer.get("error")
        message = error.get("message") if isinstance(error, dict) else None
        if self.status >= 400 and isinstance(message, str) and any(p in message.lower() for p in REFUSAL_PARTS):
            self.refusal = MODEL_NOT_IN_PLAN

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
