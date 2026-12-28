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
an object and begins with ``{``, which no line of an event stream does. A UTF-8 byte order mark and white space before
it are passed over. A stream that names no ``Content-Type`` was read as JSON before and had zero tokens. That the
provider's endpoint for a subscription login answers so is inferred from reports of other projects, not captured in the
platform's own traffic.

An event stream is read as its format says: a line ends at ``\\r\\n``, ``\\r`` or ``\\n``, an empty line ends an event,
and the ``data`` lines of an event are joined by ``\\n``. An event the answer ends in without its empty line is read
too, so its usage counts. The answer may arrive split at any byte.

The Responses usage counts cached input inside ``input_tokens`` and reasoning inside ``output_tokens``
(``input_tokens_details.cached_tokens``, ``output_tokens_details.reasoning_tokens``); the record keeps the first
program's meaning: ``input_tokens`` without the cached part, which is ``cache_read_tokens``, and ``thinking_tokens``
the reasoning part.

``MAX_ANSWER_BYTES`` bounds what is kept, before it is kept: a JSON answer by all its bytes, also the white space
before it, and an event by its data and the line being read, without line ends. What is above it is not read
(``unread``; the event that ends a stream carries the whole answer, so both have one bound). The events after such a
one are read on, as the first program's meter does (``gateway.UsageMeter``). An answer whose usage was not read has
zero tokens, never a guess.

Reading never interrupts the answer: data that is no JSON, is nested too deeply or has another shape names no usage,
and whoever feeds the meter ends its reading (``lose``) should it fail in any other way (``gateway.guarded``).

Pure module, standard library only.
"""

from __future__ import annotations

import json
import re
from typing import Any

MAX_ANSWER_BYTES = 4 * 1024 * 1024
COUNT_MAX = 9007199254740991
"""The largest count a journal record takes (``gateway.COUNT_MAX``)."""
BOM = b"\xef\xbb\xbf"
LINE_END_RE = re.compile(rb"\r\n|\r|\n")
END_EVENTS = frozenset({"response.completed", "response.incomplete", "response.failed"})
REFUSAL_PARTS = (
    "does not have access to model",
    "do not have access to the model",
    "model is not available",
    "not available for your plan",
)
MODEL_NOT_IN_PLAN = "model_not_in_plan"


def _count(value: object) -> int:
    return value if type(value) is int and 0 <= value <= COUNT_MAX else 0


class ResponsesMeter:
    """Reads the usage of one answer (module docstring)."""

    def __init__(self, *, status: int) -> None:
        self.status = status
        self.size = 0
        self.unread = False
        """A part of the answer was too long or nested too deeply to read, or its reading failed (``lose``)."""
        self.usage: dict[str, Any] | None = None
        self.refusal: str | None = None
        self._lost = False
        self._head: bytes | None = b""
        """The first bytes while they may still be a byte order mark; None once that is decided."""
        self._json: bool | None = None
        """The answer is a JSON object, not an event stream; None before its first byte that is no white space."""
        self._buffer = bytearray()
        """The JSON answer, or the line being read."""
        self._cr = False
        """The last chunk ended with ``\\r``: a ``\\n`` that follows belongs to the same line end."""
        self._empty = True
        """The line being read has no byte yet."""
        self._data: list[bytes] = []
        self._held = 0
        """The size of ``_data``, joined."""
        self._skipping = False
        """The rest of the event being read is not kept."""

    def feed(self, chunk: bytes) -> None:
        self.size += len(chunk)
        if self._lost:
            return
        if self._json is None:
            chunk = self._start(chunk)
        if not chunk:
            return
        if not self._json:
            self._lines(chunk)
        elif self.size > MAX_ANSWER_BYTES:
            self.unread = True
            self._buffer.clear()
        else:
            self._buffer += chunk

    def lose(self) -> None:
        """Reading failed: nothing more of the answer is read, only its size is counted on. What was read before
        stays; without it the answer names no usage."""
        self._lost = self.unread = True
        self._buffer.clear()
        self._data.clear()

    def _start(self, chunk: bytes) -> bytes:
        """The first bytes: passes over a byte order mark and white space, then decides the form. Returns what is left
        to read."""
        if self._head is not None:
            chunk = self._head + chunk
            if len(chunk) < len(BOM) and BOM.startswith(chunk):
                self._head = chunk
                return b""
            self._head = None
            chunk = chunk.removeprefix(BOM)
        chunk = chunk.lstrip()
        if chunk:
            self._json = chunk.startswith(b"{")
        return chunk

    def _lines(self, chunk: bytes) -> None:
        if self._cr and chunk.startswith(b"\n"):
            chunk = chunk[1:]
        self._cr = chunk.endswith(b"\r")
        *ended, rest = LINE_END_RE.split(chunk)
        for part in ended:
            self._keep(part)
            self._line()
        self._keep(rest)

    def _keep(self, part: bytes) -> None:
        self._empty = self._empty and not part
        if self._skipping:
            return
        if self._held + len(self._buffer) + len(part) > MAX_ANSWER_BYTES:
            self._skipping = self.unread = True
            self._buffer.clear()
            self._data.clear()
            return
        self._buffer += part

    def _line(self) -> None:
        """The end of a line."""
        line, empty = bytes(self._buffer), self._empty
        self._buffer.clear()
        self._empty = True
        if empty:
            self._event()
            return
        name, _, value = line.partition(b":")
        if name == b"data" and not self._skipping:
            self._held += len(value) + bool(self._data)
            self._data.append(value)

    def _event(self) -> None:
        """The end of an event."""
        data = b"\n".join(self._data)
        self._data.clear()
        self._held = 0
        self._skipping = False
        event = self._parse(data)
        kind = event.get("type")
        if isinstance(kind, str) and kind in END_EVENTS:
            response = event.get("response")
            usage = response.get("usage") if isinstance(response, dict) else None
            if isinstance(usage, dict):
                self.usage = usage

    def _parse(self, data: bytes) -> dict[str, Any]:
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
        if not self._json:
            if not self._empty:
                self._line()
            self._event()
            return
        answer = self._parse(bytes(self._buffer))
        self._buffer.clear()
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
