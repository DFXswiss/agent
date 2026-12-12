"""The guest side of the wires of the further agent programs (ADR-1027 sections 7 and 9).

A *wire* is the HTTP protocol between an agent program and its provider family. The central model relay of ADR-538
section 3 (pull request #1030) owns the upstream: the grant, the access order, the credential injection, streaming and
reporting. The guest gateway's part of a wire is only what it checks before a request leaves the VM; this module holds
that part for the two further families, as plug-ins the gateway's per-family interface of #1030 takes:

* ``openai-responses`` (program ``codex-app-server``) - route ``POST /v1/responses``; the body is a JSON object with a
  string ``model``, ``store`` false (the provider keeps no conversation) and ``stream`` true, as the program sends it
  with its model provider pointed at ``http://127.0.0.1:7700/model/openai/v1`` (carried over from #431 by
  joshuakrueger-dfx); no query parameter is passed on.
* ``gemini`` (program ``antigravity-cli``) - routes ``POST /v1beta/models/<model>:generateContent``,
  ``:streamGenerateContent`` and ``:countTokens``, the model in the path; only ``alt`` (``alt=sse``) is passed on. The
  program reaches it only in its API-key mode (settings ``modelProvider`` ``gemini``, ``GOOGLE_GEMINI_BASE_URL``
  ``http://127.0.0.1:7700/model/google``), the only mode that can be pointed at a gateway; it sends the session token
  as ``x-goog-api-key``.

Interface:

* ``WIRES`` - family -> ``Wire``; ``wire_for(family)``
* ``Wire.request(path, body) -> WireRequest`` - the checked request (model, forwarded query keys) or ``WireRefused``
  with an HTTP status and code
* ``Wire.token_headers`` - where the program carries the session token besides ``Authorization: Bearer``
* ``Wire.counts_usage(path)`` - whether the gateway journals ``usage`` for the route (``countTokens`` bills nothing)

Pure module, standard library only.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from dataclasses import dataclass


class WireRefused(ValueError):
    def __init__(self, status: int, code: str) -> None:
        super().__init__(code)
        self.status = status
        self.code = code


@dataclass(frozen=True)
class WireRequest:
    model: str
    forwarded_query: frozenset[str]


@dataclass(frozen=True)
class Wire:
    name: str
    family: str
    gateway_prefix: str
    """The program's base below the gateway's ``/model`` (``/openai/v1`` for the Responses wire is ``/openai``)."""
    token_headers: tuple[str, ...]

    def request(self, path: str, raw: bytes) -> WireRequest:
        try:
            body = json.loads(raw)
        except ValueError:
            body = None
        if not isinstance(body, dict):
            raise WireRefused(400, "request_invalid")
        if self.name == "openai-responses":
            model = body.get("model")
            if path != "/v1/responses":
                raise WireRefused(404, "not_found")
            if not isinstance(model, str) or not MODEL_RE.fullmatch(model):
                raise WireRefused(400, "request_invalid")
            if body.get("store") is not False or body.get("stream") is not True:
                raise WireRefused(400, "request_invalid")
            return WireRequest(model, frozenset())
        match = GEMINI_PATH_RE.fullmatch(path)
        if match is None:
            raise WireRefused(404, "not_found")
        return WireRequest(match.group(1), frozenset({"alt"}))

    def counts_usage(self, path: str) -> bool:
        return not path.endswith(":countTokens")


MODEL_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/@+-]{0,127}")
GEMINI_PATH_RE = re.compile(
    r"/v1beta/models/([A-Za-z0-9][A-Za-z0-9._-]{0,127}):(generateContent|streamGenerateContent|countTokens)"
)
WIRES: Mapping[str, Wire] = {
    "openai": Wire("openai-responses", "openai", "/openai", ()),
    "google": Wire("gemini", "google", "/google", ("x-goog-api-key",)),
}


def wire_for(family: str) -> Wire:
    found = WIRES.get(family)
    if found is None:
        raise WireRefused(404, "not_found")
    return found
