"""The provider families of ADR-1027 in the central model relay: ``openai`` and ``google`` (ADR-1027 section 7).

The relay owns the generic part: a registry of families (``families``), each with exactly one *wire* (``wires``) and,
per access kind, an *injection*. ADR-1027 adds its two rows as plug-ins of that interface and changes nothing of the
relay's protocol: ``ensure_registered`` enters the two wires into ``wires.WIRES`` and the two families into
``families.FAMILIES`` with the relay's own ``Family`` and ``Injection`` types (``register``), once, when the central
executor builds its relay (``tasks.build``). This module runs only in a central executor (it is part of the relay's
package; ``tests/platform/runner/test_model_credentials_never.py``).

The wires (the relay asks a wire ``route``, ``model_of``, ``refusal_of``, ``windows`` and ``error``; it streams every
body unchanged):

* ``openai-responses`` - ``POST /v1/responses``; the model is the body's ``model``; the relay's own answers in the
  Responses error shape ``{"error": {"message", "type", "code"}}``.
* ``gemini`` - ``POST /v1beta/models/<model>:generateContent``, ``:streamGenerateContent`` (``alt=sse``) and
  ``:countTokens``; the model is the path's; the relay's own answers in the Gemini error shape ``{"error": {"code",
  "message", "status"}}``.

Neither provider names quota windows in its answer headers, so ``windows`` is empty for both (the hub keeps measuring
their usage from the relay's usage reports).

The injections (ADR-1027 section 7; ADR-538 section 3a, the rows ``openai`` and ``google``):

* ``openai`` / ``api_key`` -> the owner's record ``openai_api_key`` under ``CK``, upstream ``MODEL_UPSTREAM_OPENAI``
  (the direct path's base, ``model.access.UPSTREAMS``), ``Authorization: Bearer <key>``;
* ``openai`` / ``subscription`` -> the owner's record ``openai_subscription`` under ``CK`` (an order ``own``), or the
  organization's record of the kind under the organization's credential key (an order ``shared`` with its ID, ADR-1882
  as amended on 2026-12-21, ``relay.resolver.ExecutorResolver._organization``), upstream
  ``MODEL_UPSTREAM_OPENAI_SUBSCRIPTION`` (the direct path's base, ``model.access.UPSTREAMS``), ``Authorization: Bearer
  <access token>`` and ``chatgpt-account-id: <account>`` (the headers of the direct path, ``model.provision``), the
  wire's ``/v1/responses`` sent to ``/responses`` (the direct path's ``agent_guest.relay_gateway.UPSTREAM_PATHS``);
* ``google`` / ``api_key`` -> the record ``google_api_key`` sealed only to the central executors, upstream
  ``MODEL_UPSTREAM_GOOGLE``, ``x-goog-api-key: <key>``. The ``google`` ``subscription`` row is not registered: whether
  that plan login may and can be carried through the relay is the owner's open point (ADR-1027 section 12 b and c), so
  a session of that kind finds no injection - the hub never orders it (``combination_unavailable`` ``relay``) and the
  guest refuses to start it.

How the executor opens such a record (``resolver.ExecutorResolver``):

* the family ``openai`` (owner decision of 2026-12-14, ADR-538 section 3 as amended: "the relay opens them as it opens
  the Claude records"): its records are the owner's under ``CK``, opened exactly as the first program's own records -
  the executor's credential cache (``credentials.cache.opened_header``) for an ``own`` order,
  ``provision.owner_secret`` and ``provision.owner_account`` for the value and the login's account; never
  ``central_models.records`` (the old
  central-sealed rows of these kinds are kept by the hub but never written again and count for no access,
  ``agent_hub.model_credentials.store.MOVED_KINDS``).
* the family ``google`` (``KINDS``, ``upstream``, ``secret``): the record is no runner credential but one sealed only
  to the central executors (``agent_runner.central_models.records``); the upstream is the provider's base of
  ``central_models.checks.PROVIDERS`` (its setting, else its default).

Every failure is a reason of ``access_refused``: ``missing`` (no record, or not sealed to this executor) or
``unreadable``.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from agent_guest.relay_gateway import UPSTREAM_PATHS
from agent_runner.central_models import checks, records
from agent_runner.crypto import central_credential as fmt
from agent_runner.model import orders, provision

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
    "model is not supported when using",
    "model requires a newer version of",
)
"""Parts of a provider's error message (lower case) that say the access does not cover the requested model; the last
two are the subscription endpoint's answers for a model the provider retired for its own sign-in and for one that needs
a newer version of the program than the pinned one, as the guest's direct path reads them
(``agent_guest.responses_usage.REFUSAL_PARTS``)."""
UPSTREAM_OPENAI = "MODEL_UPSTREAM_OPENAI"
UPSTREAM_OPENAI_SUBSCRIPTION = "MODEL_UPSTREAM_OPENAI_SUBSCRIPTION"
OWN_UPSTREAMS = {UPSTREAM_OPENAI: "api_key", UPSTREAM_OPENAI_SUBSCRIPTION: "subscription"}
"""The upstreams of the second program's injections -> their access kind: the direct path's fixed base of that kind,
no device setting (``model.access.upstream_of``, read by ``resolver.ExecutorResolver.upstream``)."""
UPSTREAM_GOOGLE = "MODEL_UPSTREAM_GOOGLE"
UPSTREAMS = {UPSTREAM_GOOGLE: checks.PROVIDERS[fmt.GOOGLE_API_KEY]}
"""The upstream setting of the relay-only family's injection -> the provider whose base it names (the base the key
check uses)."""
KINDS = frozenset({fmt.GOOGLE_API_KEY})
"""The record kinds the relay opens from the records sealed only to the central executors (``secret``): the family
``google``'s API key (ADR-1027 section 12 b and c). The family ``openai``'s kinds are the owner's records under ``CK``
and the organization's subscription under its credential key (``OWN_KINDS``), never these."""
OWN_KINDS = frozenset(provision.CREDENTIAL_KINDS[provision.OPENAI].values())
"""The second program's record kinds (``openai_api_key``, ``openai_subscription``): owner records under ``CK``, opened
by the relay exactly as the first program's own records, and the organization's ``openai_subscription`` under its
credential key, opened as the first program's organization subscriptions are for an order ``shared`` (module
docstring); disjoint from ``KINDS``."""


def _json(body: bytes) -> object:
    try:
        return json.loads(body)
    except (ValueError, UnicodeDecodeError):
        return None


def _message(body: bytes) -> str | None:
    """The message of an error answer: ``error.message``, else a top-level ``detail`` text (the subscription
    endpoint's form)."""
    data = _json(body)
    error = data.get("error") if isinstance(data, dict) else None
    message = error.get("message") if isinstance(error, dict) else None
    if not isinstance(message, str) and isinstance(data, dict):
        message = data.get("detail")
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
SUBSCRIPTION_PATHS = tuple(
    (path, target)
    for (wire, access, path), target in sorted(UPSTREAM_PATHS.items())
    if (wire, access) == (OPENAI_RESPONSES.name, "subscription")
)
"""The wire path -> the backend path of the second program's subscription login: the direct path's own table
(``agent_guest.relay_gateway.UPSTREAM_PATHS``), never a copy."""


def bearer(secret: Any) -> list[tuple[str, str]]:
    return [("authorization", f"Bearer {secret.value}")]


def bearer_account(secret: Any) -> list[tuple[str, str]]:
    """The headers of the second program's subscription login, as its direct path sends them (``model.provision``):
    the access token and the login's account. A secret without a well-formed account is a programming error (the
    resolver opens none, ``provision.owner_secret``): no header is sent without it."""
    account = secret.fields.get(provision.ACCOUNT_FIELD)
    if not isinstance(account, str) or not account:
        raise ValueError("account missing")
    return [("authorization", f"Bearer {secret.value}"), (provision.ACCOUNT_HEADER, account)]


def goog_api_key(secret: Any) -> list[tuple[str, str]]:
    return [("x-goog-api-key", secret.value)]


def register(families: Any, wires: Any) -> None:
    """Enter the two wires into the relay's wire table and the two families into its registry (module docstring):
    ``wires.WIRES`` takes the wires by name, ``families.register`` takes ``families.Family(name, wire, {kind:
    families.Injection(credential_kind, upstream, headers, ...)})``."""
    for wire in (OPENAI_RESPONSES, GEMINI):
        wires.WIRES.setdefault(wire.name, wire)
    kinds = provision.CREDENTIAL_KINDS[provision.OPENAI]
    families.register(
        families.Family(
            "openai",
            OPENAI_RESPONSES,
            {
                "api_key": families.Injection(kinds["api_key"], UPSTREAM_OPENAI, bearer),
                "subscription": families.Injection(
                    kinds["subscription"], UPSTREAM_OPENAI_SUBSCRIPTION, bearer_account, paths=SUBSCRIPTION_PATHS
                ),
            },
        )
    )
    families.register(
        families.Family(
            "google",
            GEMINI,
            {"api_key": families.Injection(fmt.GOOGLE_API_KEY, UPSTREAM_GOOGLE, goog_api_key)},
        )
    )


def ensure_registered(families: Any, wires: Any) -> None:
    """``register`` once per process: the relay's registry refuses a family that exists already."""
    if "openai" not in families.FAMILIES:
        register(families, wires)


def upstream(context: Any, setting: str) -> str | None:
    """The provider base of an injection's upstream setting (module docstring); None for any other setting."""
    provider = UPSTREAMS.get(setting)
    if provider is None:
        return None
    value = getattr(getattr(context, "config", None), provider.setting, None)
    return (value if isinstance(value, str) and value else provider.default).rstrip("/")


async def secret(context: Any, owner: str, kind: str) -> tuple[str, dict[str, Any]] | str:
    """The owner's key of `kind` and the record's further fields, opened at this central executor (module
    docstring); else the reason of ``access_refused``."""
    if kind not in KINDS:
        return orders.ORDER_INVALID
    try:
        body = await records.opened(context, owner, kind)
    except records.NotCentral:
        return orders.ORDER_INVALID
    except records.Unavailable as unavailable:
        return orders.ABSENT if unavailable.reason == "missing" else orders.UNREADABLE
    value = records.secret(kind, body)
    return orders.UNREADABLE if not value else (value, {"owner_id": owner})
