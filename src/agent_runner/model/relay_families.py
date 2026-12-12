"""The provider families of ADR-1027 for the central model relay: ``openai`` and ``google`` (ADR-1027 section 7).

The relay of pull request #1030 owns the generic part: a registry of families (``agent_runner.relay.families``), each
with exactly one *wire* (``agent_runner.relay.wires``) and, per access kind, an *injection*. ADR-1027 adds its two rows
as plug-ins of that interface and changes nothing of the relay. This module holds them without importing the relay:
``register(families)`` takes the relay's ``families`` module once both pull requests are merged and enters the two
families with that module's own ``Family`` and ``Injection`` types, so this pull request carries no copy of the relay.

The wires (the relay asks a wire ``route``, ``model_of``, ``refusal_of``, ``windows`` and ``error``; it streams every
body unchanged):

* ``openai-responses`` - ``POST /v1/responses``; the model is the body's ``model``; the relay's own answers in the
  Responses error shape ``{"error": {"message", "type", "code"}}``.
* ``gemini`` - ``POST /v1beta/models/<model>:generateContent``, ``:streamGenerateContent`` (``alt=sse``) and
  ``:countTokens``; the model is the path's; the relay's own answers in the Gemini error shape ``{"error": {"code",
  "message", "status"}}``.

Neither provider names quota windows in its answer headers, so ``windows`` is empty for both (the hub keeps measuring
their usage from the relay's usage reports).

The injections (ADR-1027 section 7, the rows #1030 reserves): ``openai`` / ``api_key`` -> record ``openai_api_key``,
upstream ``MODEL_UPSTREAM_OPENAI``, ``Authorization: Bearer <key>``; ``google`` / ``api_key`` -> record
``google_api_key``, upstream ``MODEL_UPSTREAM_GOOGLE``, ``x-goog-api-key: <key>``. The ``subscription`` rows are not
registered: whether a plan login may and can be carried through the relay is the owner's open point (ADR-1027 section
12 b and c), so a session of that kind finds no injection and fails ``combination_unavailable`` ``relay`` - also the
guest refuses to start it.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any

MODEL_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/@+-]{0,127}")
GEMINI_PATH_RE = re.compile(
    r"/v1beta/models/([A-Za-z0-9][A-Za-z0-9._-]{0,127}):(generateContent|streamGenerateContent|countTokens)"
)
MODEL_NOT_IN_PLAN = "model_not_in_plan"
REFUSAL_PARTS = (
    "does not have access to model",
    "do not have access to the model",
    "model is not available",
    "not available for your plan",
    "permission denied on resource project",
)
"""Parts of a provider's error message (lower case) that say the access does not cover the requested model."""


def _json(body: bytes) -> object:
    try:
        return json.loads(body)
    except (ValueError, UnicodeDecodeError):
        return None


def _message(body: bytes) -> str | None:
    data = _json(body)
    error = data.get("error") if isinstance(data, dict) else None
    message = error.get("message") if isinstance(error, dict) else None
    return message if isinstance(message, str) else None


def _refusal(status: int, body: bytes) -> str | None:
    if status < 400:
        return None
    message = _message(body)
    if message is None:
        return None
    lowered = message.lower()
    return MODEL_NOT_IN_PLAN if any(part in lowered for part in REFUSAL_PARTS) else None


@dataclass(frozen=True)
class OpenaiResponses:
    """The Responses wire of the second agent program."""

    name: str = "openai-responses"

    def route(self, method: str, path: str) -> bool:
        return method == "POST" and path == "/v1/responses"

    def model_of(self, path: str, body: bytes) -> str | None:
        del path
        data = _json(body)
        model = data.get("model") if isinstance(data, dict) else None
        return model if isinstance(model, str) and MODEL_RE.fullmatch(model) else None

    def refusal_of(self, status: int, body: bytes) -> str | None:
        return _refusal(status, body)

    def windows(self, headers: Mapping[str, str], now: datetime) -> list[dict[str, Any]]:
        del headers, now
        return []

    def error(self, status: int, kind: str, message: str) -> bytes:
        del status
        return json.dumps({"error": {"message": message, "type": kind, "code": kind}}).encode()


@dataclass(frozen=True)
class Gemini:
    """The Gemini wire of the third agent program (its API-key mode)."""

    name: str = "gemini"

    def route(self, method: str, path: str) -> bool:
        return method == "POST" and GEMINI_PATH_RE.fullmatch(path) is not None

    def model_of(self, path: str, body: bytes) -> str | None:
        del body
        match = GEMINI_PATH_RE.fullmatch(path)
        return None if match is None else match.group(1)

    def refusal_of(self, status: int, body: bytes) -> str | None:
        return _refusal(status, body)

    def windows(self, headers: Mapping[str, str], now: datetime) -> list[dict[str, Any]]:
        del headers, now
        return []

    def error(self, status: int, kind: str, message: str) -> bytes:
        return json.dumps({"error": {"code": status, "message": message, "status": kind}}).encode()


OPENAI_RESPONSES = OpenaiResponses()
GEMINI = Gemini()
WIRES = {OPENAI_RESPONSES.name: OPENAI_RESPONSES, GEMINI.name: GEMINI}


def bearer(secret: Any) -> list[tuple[str, str]]:
    return [("authorization", f"Bearer {secret.value}")]


def goog_api_key(secret: Any) -> list[tuple[str, str]]:
    return [("x-goog-api-key", secret.value)]


def register(families: Any, wires: Any) -> None:
    """Enter the two wires into the relay's wire table and the two families into its registry (module docstring):
    ``wires.WIRES`` takes the wires by name, ``families.register`` takes ``families.Family(name, wire, {kind:
    families.Injection(credential_kind, upstream, headers)})``."""
    for wire in (OPENAI_RESPONSES, GEMINI):
        wires.WIRES.setdefault(wire.name, wire)
    families.register(
        families.Family(
            "openai",
            OPENAI_RESPONSES,
            {"api_key": families.Injection("openai_api_key", "MODEL_UPSTREAM_OPENAI", bearer)},
        )
    )
    families.register(
        families.Family(
            "google",
            GEMINI,
            {"api_key": families.Injection("google_api_key", "MODEL_UPSTREAM_GOOGLE", goog_api_key)},
        )
    )
