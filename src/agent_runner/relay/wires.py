"""The wires of the central model relay (ADR-538 section 3a, step P3 part 2).

A *wire* is the HTTP protocol between an agent program and a provider. The relay treats every family the same way and
asks its wire only what is specific to the protocol:

- `route(method, path)` - whether the relay serves the request at all (a path outside the wire's routes is `404`);
- `model_of(path, body)` - the model the request names (the body's `model` or a segment of the path), for the
  observation of a refused model;
- `refusal_of(status, body)` - what an error answer says about the access: `model_not_in_plan` (the access does not
  cover the model, HOT-26) or None;
- `windows(headers, now)` - the quota windows an answer carries in its headers (the `quota_window` objects of the
  outbox contract), empty when it names none;
- `error(status, kind, message)` - an answer of the relay itself in the wire's error shape, so the agent program shows
  the message as it shows a provider's.

The relay never changes a request body or an answer body (it streams both unchanged); a wire therefore holds no
transformation. `anthropic-messages` is built here; ADR-1027 adds `openai-responses` and `gemini` as further `Wire`
instances in this module (the table of ADR-538 section 3a) and registers their families in `families`.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Protocol

MODEL_NOT_IN_PLAN = "model_not_in_plan"
MODEL_REFUSALS = (
    "usage credits are required",
    "not available on your plan",
    "not included in your plan",
    "does not have access to this model",
    "do not have access to this model",
)
"""Parts of a provider's error message (lower case) that say the access does not cover the requested model; the same
list as the guest gateway's (`agent_guest.gateway.MODEL_REFUSALS`), so both sides read the same fact."""
MODEL_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/@+-]{0,127}")
WINDOW_HEADERS = {
    "five_hour": "anthropic-ratelimit-unified-5h",
    "seven_day": "anthropic-ratelimit-unified-7d",
}
"""The windows a subscription's answer names in its headers: `<prefix>-utilization` (a share 0..1) and
`<prefix>-reset` (Unix seconds)."""


class Wire(Protocol):
    """What the relay asks of a wire (module docstring)."""

    @property
    def name(self) -> str: ...

    def route(self, method: str, path: str) -> bool: ...

    def model_of(self, path: str, body: bytes) -> str | None: ...

    def refusal_of(self, status: int, body: bytes) -> str | None: ...

    def windows(self, headers: Mapping[str, str], now: datetime) -> list[dict[str, Any]]: ...

    def error(self, status: int, kind: str, message: str) -> bytes: ...


def _json(body: bytes) -> object:
    try:
        return json.loads(body)
    except (ValueError, UnicodeDecodeError):
        return None


def _share(value: str | None) -> float | None:
    """A share of `0..10` (a window can be overdrawn) from a header, None for anything else."""
    try:
        share = float(value) if value is not None else None
    except ValueError:
        return None
    return share if share is not None and 0.0 <= share <= 10.0 else None


def _reset(value: str | None) -> str | None:
    """The time of a Unix-seconds header in the form of 04-crypto.md section 1, None for anything else."""
    if value is None or not value.strip().isdigit() or len(value.strip()) > 12:
        return None
    moment = datetime.fromtimestamp(int(value.strip()), UTC)
    return moment.strftime("%Y-%m-%dT%H:%M:%S.") + f"{moment.microsecond // 1000:03d}Z"


@dataclass(frozen=True)
class AnthropicMessages:
    """The Messages wire (`POST /v1/messages`, `POST /v1/messages/count_tokens`), spoken by the families `claude` and
    `openrouter`."""

    name: str = "anthropic-messages"
    paths: frozenset[str] = frozenset({"/v1/messages", "/v1/messages/count_tokens"})

    def route(self, method: str, path: str) -> bool:
        return method == "POST" and path in self.paths

    def model_of(self, path: str, body: bytes) -> str | None:
        del path
        data = _json(body)
        model = data.get("model") if isinstance(data, dict) else None
        return model if isinstance(model, str) and MODEL_RE.fullmatch(model) else None

    def refusal_of(self, status: int, body: bytes) -> str | None:
        if status < 400:
            return None
        data = _json(body)
        error = data.get("error") if isinstance(data, dict) and data.get("type") == "error" else None
        message = error.get("message") if isinstance(error, dict) else None
        if not isinstance(message, str):
            return None
        lowered = message.lower()
        return MODEL_NOT_IN_PLAN if any(part in lowered for part in MODEL_REFUSALS) else None

    def windows(self, headers: Mapping[str, str], now: datetime) -> list[dict[str, Any]]:
        del now
        lowered = {name.lower(): value for name, value in headers.items()}
        found = []
        for window, prefix in WINDOW_HEADERS.items():
            share = _share(lowered.get(f"{prefix}-utilization"))
            if share is None:
                continue
            found.append(
                {
                    "window": window,
                    "used_percent": round(share * 100.0, 3),
                    "resets_at": _reset(lowered.get(f"{prefix}-reset")),
                    "severity": None,
                }
            )
        return found

    def error(self, status: int, kind: str, message: str) -> bytes:
        del status
        return json.dumps({"type": "error", "error": {"type": kind, "message": message}}).encode()


ANTHROPIC_MESSAGES = AnthropicMessages()
WIRES: dict[str, Wire] = {ANTHROPIC_MESSAGES.name: ANTHROPIC_MESSAGES}
"""Every wire of this release, by name (ADR-1027 adds `openai-responses` and `gemini`)."""
