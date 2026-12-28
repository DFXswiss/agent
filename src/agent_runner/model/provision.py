"""Credential provisioning of the guest model gateway (docs/platform/spec/05-runner.md sections 10.1-10.3, 2.6;
03-api.md section 7.1 `PUT /v1/sessions/{id}/credential`; ADR-010).

The provider credential never enters the session sandbox: the runner hands it to the gateway of the session's VM,
which keeps it in memory only. This module builds that request for every access kind:

- `platform` (DFX OpenRouter key, platform devices only): upstream `MODEL_UPSTREAM_OPENROUTER`, header
  `Authorization: Bearer <key>`, the catalog's platform models, the provider allow-list and the daily budget;
- `api_key` (the owner's `anthropic_api_key`): upstream `MODEL_UPSTREAM_ANTHROPIC`, header `x-api-key: <key>`, the
  catalog's API-key models;
- `subscription` (the owner's `claude_subscription`): upstream `MODEL_UPSTREAM_ANTHROPIC`, header `Authorization:
  Bearer <token>` (the gateway adds `oauth-2025-04-20` to `anthropic-beta`), the catalog's subscription models.

The second agent program (`codex-app-server`, provider family `openai`) takes the same direct path (owner decision of
2026-12-14, ADR-1027 and ADR-538 as amended): its records are owner records under `CK` like the first program's
(`CREDENTIAL_KINDS` per family), and the body names the program's wire (`wire: "openai-responses"`), so the guest
gateway forwards it only on that program's route (`agent_guest.relay_gateway`). The upstreams are fixed in the code, no
device setting (`model.access.UPSTREAMS`):

- `api_key` (the owner's `openai_api_key`): upstream `https://api.openai.com` (`config.PROGRAM_API_UPSTREAM`, also the
  relay's base, `relay.program_families.OWN_UPSTREAMS`), header `Authorization: Bearer <key>`;
- `subscription` (the owner's `openai_subscription`, the program's device-code login, `login.program_login`): upstream
  `https://chatgpt.com/backend-api/codex` (`config.PROGRAM_SUBSCRIPTION_UPSTREAM`), header `Authorization:
  Bearer <access token>` and `chatgpt-account-id: <account>` - what the pinned program sends for such a login
  (openai/codex tag `rust-v0.166.0`, `codex-rs/model-provider/src/bearer_auth_provider.rs` lines 34-50, the header
  name `codex-rs/http-client/src/openai_headers.rs` line 3). As for the first program's subscription token, the token
  never enters the program's sandbox: the gateway injects it on the program's route (security exception kept, PR-0).
  The model allow-list of such a session is the hub's for the family (`Desired.program`), never the catalog's.

- `read_platform_key(path)`: the key in `AGENT_RUNNER_OPENROUTER_KEY_FILE`. The file must be a regular file of this
  user, not a symbolic link, readable by nobody else (0600 or stricter) and contain one printable token; otherwise
  `None` (the session then fails with `model_access_unavailable`). The value is read for each provisioning and kept
  only in memory; it is never logged, never written to the store and never part of an error.
- `platform_credential(...)`: `{upstream_base_url, auth_header:"authorization", auth_value:"Bearer <key>",
  extra_headers:[], provider_allowlist, access:"platform", models_allowed, budget?}` with the catalog's platform
  allow-list and context windows and the organization's daily platform budget from `GET /v1/device/state`.
- `owner_credential(kind, secret, upstream, catalog)`: the body of `api_key` or `subscription` from the owner's
  decrypted credential (`anthropic_api_key.key`, `claude_subscription.token`).
- `withdrawn_credential(kind, upstream)`: the body that takes the access away from a running session (05 section 2.6:
  the credential was deleted): no secret and an empty model allow-list, so every further request of the session is
  refused by the gateway (`model_not_allowed`) until the runner has stopped it.
- `budget_exhausted(budget)`: the organization has spent its daily platform budget (new platform sessions and
  subagents are refused with `budget_exceeded`).
"""

from __future__ import annotations

import math
import os
import re
import stat
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from agent_runner.model.catalog import Catalog

MAX_KEY_BYTES = 4096
WITHDRAWN = "withdrawn"
CLAUDE, OPENAI = "claude", "openai"
FIRST_PROGRAM = "claude-code"
PROGRAM_FAMILIES = {FIRST_PROGRAM: CLAUDE, "codex-app-server": OPENAI}
"""Agent program -> the provider family of its direct path. A program without an entry (`antigravity-cli`, family
`google`) has no direct path: it runs only through the central relay (`model.ordered.provide` refuses it)."""
CREDENTIAL_KINDS = {
    CLAUDE: {"api_key": "anthropic_api_key", "subscription": "claude_subscription"},
    OPENAI: {"api_key": "openai_api_key", "subscription": "openai_subscription"},
}
"""Per provider family: the credential kind of the owner behind an access kind."""
ACCESS_KINDS = frozenset(CREDENTIAL_KINDS[CLAUDE])
"""The access kinds of an owner's own record (`api_key`, `subscription`), the same for every family."""
LOG_PROVIDERS = frozenset({CLAUDE, OPENAI})
"""The closed list of the provider families whose sessions may run once their task has read production logs, and may
read them (ADR-775 section 3 as amended on 2026-12-23: the first and the second agent program's provider
families are treated alike): the
first
program's family and the second program's, each on its own access kinds (`ACCESS_KINDS`). DFX access (`platform`,
family `openrouter`), the relayed family `google` and any unknown family stay outside, fail closed. The runner's twin
of `agent_hub.agents.combinations.LOG_PROVIDERS` - the import boundaries let hub and runner share no module, so a test
keeps both equal (`model.access.logs_permitted`, `loki.access`, `loki.reads.task_outside`)."""
LOG_PROGRAMS = frozenset(program for program, family in PROGRAM_FAMILIES.items() if family in LOG_PROVIDERS)
"""The agent programs whose direct path runs a family of `LOG_PROVIDERS` (`runner.session.agent_program`,
`loki.reads.task_outside`): the first and the second program; a program without a direct path (the relayed third)
is not one."""
SECRET_FIELDS = {
    "anthropic_api_key": "key",
    "claude_subscription": "token",
    "openai_api_key": "key",
    "openai_subscription": "token",
}
OPENAI_WIRE = "openai-responses"
"""The wire a family-`openai` provisioning names (`agent_guest.wires`, the guest's `/model/openai` route)."""
ACCOUNT_HEADER = "chatgpt-account-id"
ACCOUNT_FIELD = "account_id"
"""The account of an `openai_subscription` login (its ID token's `chatgpt_account_id`, `codex-rs/login/src/server.rs`
lines 866-871 of the pinned tag), sent with every request of such a login."""
_TOKEN_RE = re.compile(r"^[!-~]{1,4096}$")
_ACCOUNT_RE = re.compile(r"^[A-Za-z0-9._:-]{1,128}$")


def family_of(program: str | None) -> str | None:
    """The provider family of the direct path of an agent program: `claude` for the first program and for a session
    that names none, `openai` for the second; None for a program that has no direct path (module docstring)."""
    return CLAUDE if program is None else PROGRAM_FAMILIES.get(program)


def credential_kind(family: str, kind: str) -> str:
    """The owner's credential kind behind the access kind `kind` of `family` (`KeyError` for one that has none)."""
    return CREDENTIAL_KINDS[family][kind]


def family_of_kind(credential: str) -> tuple[str, str] | None:
    """`(family, access kind)` of an owner's credential kind, None for any other kind."""
    for family, kinds in CREDENTIAL_KINDS.items():
        for kind, found in kinds.items():
            if found == credential:
                return family, kind
    return None


def read_platform_key(path: Path | None) -> str | None:
    """The platform key, or None when it is not configured or not usable (see the module docstring)."""
    if path is None:
        return None
    try:
        descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError:
        return None
    try:
        info = os.fstat(descriptor)
        if not stat.S_ISREG(info.st_mode) or info.st_mode & 0o077 or info.st_uid != os.geteuid():
            return None
        data = os.read(descriptor, MAX_KEY_BYTES + 1)
    finally:
        os.close(descriptor)
    try:
        text = data.decode("ascii").strip()
    except UnicodeDecodeError:
        return None
    return text if len(data) <= MAX_KEY_BYTES and _TOKEN_RE.fullmatch(text) else None


def _amount(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value < 0:
        return None
    return float(value)


def platform_budget(desired: Mapping[str, Any] | None, org_id: str) -> dict[str, float] | None:
    """`{usd_per_day, spent_usd}` of the org from `platform_budget` of the desired state.

    `null` (or no desired state) is unlimited (None). A budget that is present but malformed fails closed: a missing
    or invalid limit is 0, an invalid spent amount counts as the whole limit, so the gateway refuses with
    `budget_exceeded` instead of spending without limit. An org without an entry has spent nothing today."""
    budget = None if desired is None else desired.get("platform_budget")
    if budget is None:
        return None
    if not isinstance(budget, dict):
        return {"usd_per_day": 0.0, "spent_usd": 0.0}
    limit = _amount(budget.get("usd_per_org_day"))
    if limit is None:
        return {"usd_per_day": 0.0, "spent_usd": 0.0}
    spent_by_org = budget.get("spent_today_by_org")
    if not isinstance(spent_by_org, dict):
        return {"usd_per_day": limit, "spent_usd": limit}
    spent = _amount(spent_by_org.get(org_id, 0))
    return {"usd_per_day": limit, "spent_usd": limit if spent is None else spent}


def platform_credential(
    *, key: str, upstream: str, catalog: Catalog, budget: Mapping[str, Any] | None
) -> dict[str, Any]:
    """The `PUT /v1/sessions/{id}/credential` body of the platform access kind."""
    body: dict[str, Any] = {
        "upstream_base_url": upstream.rstrip("/"),
        "auth_header": "authorization",
        "auth_value": f"Bearer {key}",
        "extra_headers": [],
        "access": "platform",
        "models_allowed": _models(catalog, "platform"),
    }
    body.update(platform_policy(catalog, budget))
    return body


def platform_policy(catalog: Catalog, budget: Mapping[str, Any] | None) -> dict[str, Any]:
    """The policy fields of the platform access without its key: the provider allow-list and the daily budget (also
    the relay form of ADR-538 section 3a, `model.relay`)."""
    policy: dict[str, Any] = {"provider_allowlist": list(catalog.policy("platform").providers_allowed)}
    if budget is not None:
        policy["budget"] = dict(budget)
    return policy


def models_of(catalog: Catalog, kind: str) -> list[dict[str, Any]]:
    """The catalog's allow-list of an access kind with each model's context window."""
    return _models(catalog, kind)


def _models(catalog: Catalog, kind: str) -> list[dict[str, Any]]:
    return [{"model_id": model, "context_window": window} for model, window in catalog.allowed_models(kind)]


FURTHER_FIELDS = frozenset({"name", "note", "use"})
"""Fields an owner's client seals into a `claude_subscription` it manages by its ID (ADR-090 section 1): such a body
serves the owner's own sessions only when it says so itself (`OWN_SESSIONS`)."""
PROGRAM_FURTHER_FIELDS = frozenset({"use"})
"""The same for an `openai_subscription`: one stored before the field `OWN_SESSIONS` may have a name or a note and serve
its owner's own sessions, so only the sharing with others tells it apart (ADR-1882)."""
OWN_SESSIONS = "own_sessions"
"""The sealed consent of a subscription of either program to serve its owner's own sessions (ADR-1882, owner decision of
2026-12-27): the hub names the record of an order, and only this field makes it one the owner released for that."""


def further(credential_kind: str, body: Mapping[str, Any]) -> bool:
    """The body of the owner's subscription, of either program, does not serve the owner's own sessions: it is measured
    only or shared with organizations. The field `OWN_SESSIONS` decides; a body without it serves them only when it
    carries none of the fields of its kind (`FURTHER_FIELDS`, `PROGRAM_FURTHER_FIELDS`: a login stored through a form
    without a record ID). So a hub cannot make a subscription serve sessions its owner did not release it for."""
    if credential_kind == CREDENTIAL_KINDS[CLAUDE]["subscription"]:
        fields = FURTHER_FIELDS
    elif credential_kind == CREDENTIAL_KINDS[OPENAI]["subscription"]:
        fields = PROGRAM_FURTHER_FIELDS
    else:
        return False
    if OWN_SESSIONS in body:
        return body[OWN_SESSIONS] is not True
    return bool(fields & set(body))


def sealed_use(credential_kind: str, body: Mapping[str, Any]) -> object:
    """The use by which a subscription of either program serves organizations. A body of the first program without one
    is measured only and names nobody; for one of the second program it is None, which allows its owner alone
    (`operator._use`): an organization's then serves that organization, a person's no organization (ADR-1882)."""
    if credential_kind == CREDENTIAL_KINDS[CLAUDE]["subscription"] and body.get("use") is None:
        return {"pool": False, "orgs": []}
    return body.get("use")


def owner_secret(credential_kind: str, body: Mapping[str, Any]) -> str | None:
    """The secret of a decrypted owner credential, or None when the body does not carry a usable one (or does not
    serve the owner's own sessions, `further`)."""
    return None if further(credential_kind, body) else record_secret(credential_kind, body)


def record_secret(credential_kind: str, body: Mapping[str, Any]) -> str | None:
    """The secret of a decrypted record whoever it serves: for a reading of its quota, and for a session of others,
    whose sealed `use` the caller checks (`owner_secret` is the one for the owner's own sessions). None when the body
    does not carry a usable one."""
    value = body.get(SECRET_FIELDS[credential_kind])
    if not isinstance(value, str) or not _TOKEN_RE.fullmatch(value):
        return None
    if credential_kind == CREDENTIAL_KINDS[OPENAI]["subscription"] and owner_account(credential_kind, body) is None:
        return None  # a login without its account cannot be sent (module docstring)
    return value


def owner_account(credential_kind: str, body: Mapping[str, Any]) -> str | None:
    """The account of an `openai_subscription` body (`ACCOUNT_FIELD`), None for any other kind or a malformed one."""
    if credential_kind != CREDENTIAL_KINDS[OPENAI]["subscription"]:
        return None
    value = body.get(ACCOUNT_FIELD)
    return value if isinstance(value, str) and _ACCOUNT_RE.fullmatch(value) else None


def owner_credential(
    *,
    kind: str,
    secret: str,
    upstream: str,
    catalog: Catalog,
    family: str = CLAUDE,
    models: list[dict[str, Any]] | None = None,
    account: str | None = None,
) -> dict[str, Any]:
    """The `PUT /v1/sessions/{id}/credential` body of the `api_key` or `subscription` access kind of `family`
    (module docstring); `models` replaces the catalog's allow-list (a session of a further program), `account` is the
    account of a family-`openai` subscription."""
    body = _injection(kind, family, secret, account)
    body.update(
        {
            "upstream_base_url": upstream.rstrip("/"),
            "access": kind,
            "models_allowed": _models(catalog, kind) if models is None else list(models),
        }
    )
    return body


def _injection(kind: str, family: str, secret: str, account: str | None) -> dict[str, Any]:
    """The header fields of a provisioning: `x-api-key` for the first program's API key, else `Authorization:
    Bearer`; a family-`openai` body names its wire, and its subscription carries the login's account."""
    if family == CLAUDE:
        api_key = kind == "api_key"
        return {
            "auth_header": "x-api-key" if api_key else "authorization",
            "auth_value": secret if api_key else f"Bearer {secret}",
            "extra_headers": [],
        }
    if family != OPENAI:
        raise ValueError(family)
    extra = [] if kind == "api_key" else [{"name": ACCOUNT_HEADER, "value": account or WITHDRAWN}]
    return {
        "auth_header": "authorization",
        "auth_value": f"Bearer {secret}",
        "extra_headers": extra,
        "wire": OPENAI_WIRE,
    }


def withdrawn_credential(*, kind: str, upstream: str, family: str = CLAUDE) -> dict[str, Any]:
    """A provisioning without secret and without allowed models (the access was taken away)."""
    body = _injection(kind, family, WITHDRAWN, None)
    body.update({"upstream_base_url": upstream.rstrip("/"), "access": kind, "models_allowed": []})
    return body


def budget_exhausted(budget: Mapping[str, Any] | None) -> bool:
    """True when a daily platform budget exists and is spent (the gateway's own rule, 05 section 10.2)."""
    return budget is not None and budget["spent_usd"] >= budget["usd_per_day"]
