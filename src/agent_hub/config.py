"""Fail-closed configuration of the hub process (03-api.md section 2, `AGENT_HUB_*`).

Missing, empty or malformed values stop the start with a `ConfigError` whose message names the variable and the
rule, never the value (pattern of the legacy `agent_core.config`). `AGENT_HUB_OWNER_DATABASE` belongs to
`agent-hub migrate` only; the hub process refuses to start while it is set, so the owner credentials never live in the
long-running process. The public-URL checks are adapted from `agent_core.config.public_url_host` and
`refuse_relying_party_host` (copied: that module names the legacy variables in its messages).
"""

from __future__ import annotations

import ipaddress
import json
import math
import os
import re
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path
from types import MappingProxyType
from typing import TYPE_CHECKING, Any, cast
from urllib.parse import urlsplit

from agent_core.record.connection import ConnectionString, ConnectionStringError, parse_connection_string
from agent_core.signing import SEED_RE, HubSigner, b64url_decode, ed25519_public_key_valid, valid_key_id
from agent_hub import features as feature_file
from agent_hub.agents import programs, retirement
from agent_hub.http.forwarded import HEADERS as FORWARDING_HEADERS
from agent_hub.http.forwarded import X_FORWARDED_FOR, Network
from agent_hub.pulls import core_repos

if TYPE_CHECKING:
    from agent_hub.dfx_app import DfxAppDelivery
    from agent_hub.github_access import Admission
    from agent_hub.pulls.github_app import AppCredentials

PREFIX = "AGENT_HUB_"
PUBLIC_URL = "AGENT_HUB_PUBLIC_URL"
DATABASE = "AGENT_HUB_DATABASE"
OWNER_DATABASE = "AGENT_HUB_OWNER_DATABASE"
SIGNING_KEY = "AGENT_HUB_SIGNING_KEY"
HUB_KEY_ID = "AGENT_HUB_HUB_KEY_ID"
PLATFORM_ROOT_KEY = "AGENT_HUB_PLATFORM_ROOT_KEY"
HOST = "AGENT_HUB_HOST"
PORT = "AGENT_HUB_PORT"
STATIC_DIR = "AGENT_HUB_STATIC_DIR"
DOWNLOADS_DIR = "AGENT_HUB_DOWNLOADS_DIR"
TEXTFILE_DIR = "AGENT_HUB_TEXTFILE_DIR"
DATA_VOLUME_DIR = "AGENT_HUB_DATA_VOLUME_DIR"
BLOB_STORE_DIR = "AGENT_HUB_BLOB_STORE_DIR"
"""The directory of the hub's store for large bytes, outside the database (ADR-5846, `agent_hub.storage.blobs`)."""
BACKUP_STATUS_DIR = "AGENT_HUB_BACKUP_STATUS_DIR"
RELEASE_TRUST_DIR = "AGENT_HUB_RELEASE_TRUST_DIR"
"""The trusted configuration of the release gate of ADR-1821 (`agent_hub.release.trust`): a root-owned, read-only
directory of the hub's host; the hub only reads it in the background."""
RELEASE_TRUST_FIXTURE = "AGENT_HUB_RELEASE_TRUST_FIXTURE"
"""`1` lets a test hub read a trusted configuration its test wrote into a temporary directory: the files are then owned
by the hub process's own user instead of root. Refused at the start of the production hub (ADR-1821, the browser
regression of the release gate); every other check of `agent_hub.release.trust` stays."""
HEALTH_SUBSCRIPTION_ORG = "AGENT_HUB_HEALTH_SUBSCRIPTION_ORG"
"""The one organization whose subscriptions `GET /v1/health/subscriptions` counts (`agent_hub.health.subscriptions`)."""
HEALTH_SUBSCRIPTION_TOKEN_SHA256 = "AGENT_HUB_HEALTH_SUBSCRIPTION_TOKEN_SHA256"
"""The SHA-256 (64 lower-case hex) of the read token of `GET /v1/health/subscriptions`; the token itself is only in the
environment of the monitor that reads the route, never in the hub's."""
DEVICE_ONLINE_SECONDS = "AGENT_HUB_DEVICE_ONLINE_SECONDS"
PLATFORM_BUDGET = "AGENT_HUB_PLATFORM_BUDGET_USD_PER_ORG_DAY"
START_CREDIT = "AGENT_HUB_BILLING_START_CREDIT_USD"
DFX_KEY_HEADROOM = "AGENT_HUB_DFX_KEY_HEADROOM_USD"
MODEL_CATALOG = "AGENT_HUB_MODEL_CATALOG"
TRUSTED_PROXIES = "AGENT_HUB_TRUSTED_PROXIES"
IPV4_MAPPED = ipaddress.IPv6Network("::ffff:0:0/96")
FORWARDED_HEADER = "AGENT_HUB_FORWARDED_HEADER"
CONTEXT_MAX_OBJECT_BYTES = "AGENT_HUB_CONTEXT_MAX_OBJECT_BYTES"
CONTEXT_KEEP = "AGENT_HUB_CONTEXT_KEEP"
CONTEXT_ORG_BYTES = "AGENT_HUB_CONTEXT_ORG_BYTES"
LOG_KEEP = "AGENT_HUB_LOG_KEEP"
LOG_ORG_BYTES = "AGENT_HUB_LOG_ORG_BYTES"
LOG_MAX_OBJECT_BYTES = "AGENT_HUB_LOG_MAX_OBJECT_BYTES"
ATTACHMENT_ORG_BYTES = "AGENT_HUB_ATTACHMENT_ORG_BYTES"
CAPACITY_REFUSALS = "AGENT_HUB_CAPACITY_REFUSALS"
REFUSAL_HOLD_SECONDS = "AGENT_HUB_REFUSAL_HOLD_SECONDS"
DEVICE_FAILOVER_SECONDS = "AGENT_HUB_DEVICE_FAILOVER_SECONDS"
SUBAGENT_MAX_DEPTH = "AGENT_HUB_SUBAGENT_MAX_DEPTH"
SUBAGENT_MAX_TOTAL = "AGENT_HUB_SUBAGENT_MAX_TOTAL"
SUBAGENT_MAX_RUNTIME_SECONDS = "AGENT_HUB_SUBAGENT_MAX_RUNTIME_SECONDS"
SUBAGENT_MAX_TASK_LIVE = "AGENT_HUB_SUBAGENT_MAX_TASK_LIVE"
SUBAGENT_MAX_DEVICE_WAITING = "AGENT_HUB_SUBAGENT_MAX_DEVICE_WAITING"
CONTEXT_CLOSED_DAYS = "AGENT_HUB_CONTEXT_CLOSED_DAYS"
MODES_TEST = "AGENT_HUB_MODES_TEST"
LOKI_URL = "AGENT_HUB_LOKI_URL"
LOKI_USER = "AGENT_HUB_LOKI_USER"
LOKI_PASSWORD = "AGENT_HUB_LOKI_PASSWORD"
LOKI_ACCESS_CLIENT_ID = "AGENT_HUB_LOKI_ACCESS_CLIENT_ID"
LOKI_ACCESS_CLIENT_SECRET = "AGENT_HUB_LOKI_ACCESS_CLIENT_SECRET"
COMMIT = "AGENT_HUB_COMMIT"
CORE_REPOS_ORG = "AGENT_HUB_CORE_REPOS_ORG"
CORE_REPO_ALIASES = "AGENT_HUB_CORE_REPO_ALIASES"
GITHUB_APP_ID = "AGENT_HUB_GITHUB_APP_ID"
GITHUB_APP_INSTALLATION_ID = "AGENT_HUB_GITHUB_APP_INSTALLATION_ID"
GITHUB_APP_KEY = "AGENT_HUB_GITHUB_APP_KEY"
"""The hub's read-only GitHub App of ADR-1137 section 2; read by `agent_hub.pulls.github_app.credentials`."""
GITHUB_APP_PROVISIONED = "AGENT_HUB_GITHUB_APP_PROVISIONED"
"""The provisioning record of that App's credential, `origin=...;org=...;key=...;api=...;writer=yes|no`: the credential
is loaded only on the hub, for the organization, at the API and with the key it names (`agent_hub.github_access`,
ADR-1778)."""
GITHUB_API_URL = "AGENT_HUB_GITHUB_API_URL"
"""The GitHub API the organization's installation lives at; no default - a credential needs it, equal to its record's
`api` (a DEV or STG hub names a test endpoint such as the GitHub double, ADR-1778)."""
GITHUB_CREDENTIAL_VARIABLES = (GITHUB_APP_ID, GITHUB_APP_INSTALLATION_ID, GITHUB_APP_KEY)
DFX_APP_INSTALLATION_ID = "AGENT_HUB_DFX_APP_INSTALLATION_ID"
DFX_APP_KEY_SOCKET = "AGENT_HUB_DFX_APP_KEY_SOCKET"
"""The installation of the one GitHub App of DFX Agent (App 6080269, `agent_hub/dfx_app/dfx_app.json`) and the path of
the per-device secrets socket that hands the hub its own key of it, both or neither (ADR-1759 section 5); read by
`agent_hub.dfx_app.credentials`. Neither is a secret."""
DFX_APP_KEY = "AGENT_HUB_DFX_APP_KEY"
"""Never a setting: the start refuses it, because the key comes only from the socket (`agent_hub.dfx_app.socket_key`),
never from the environment."""
GIT_MIRROR_ORIGIN = "AGENT_HUB_GIT_MIRROR_ORIGIN"
"""The origin of the Git mirror of the runner devices' network (ADR-4717, `agent_hub.gitmirror`), `https://<host>[:<port>]`
without a path; unset, no registration is answered a ticket and no signal is sent."""
GIT_MIRROR_REPOS = "AGENT_HUB_GIT_MIRROR_REPOS"
"""Further repositories the Git mirror covers beside the core repositories, comma-separated `owner/name`."""
SLOW_REQUEST_MS = "AGENT_HUB_SLOW_REQUEST_MS"
"""The bound of a slow request's line `hub.slow` and of a stalled event loop's line `hub.stall`."""
RELAY_ORIGIN = "AGENT_HUB_RELAY_ORIGIN"
"""The public origin of the hub's relay process (`agent_hub.relay.server`, its `AGENT_RELAY_ORIGIN`)."""

TEST_PREFIX = "AGENT_HUB_TEST_"
KNOWN_VARIABLES = frozenset(
    {
        PUBLIC_URL,
        DATABASE,
        SIGNING_KEY,
        HUB_KEY_ID,
        PLATFORM_ROOT_KEY,
        HOST,
        PORT,
        STATIC_DIR,
        DOWNLOADS_DIR,
        TEXTFILE_DIR,
        DATA_VOLUME_DIR,
        BLOB_STORE_DIR,
        BACKUP_STATUS_DIR,
        RELEASE_TRUST_DIR,
        RELEASE_TRUST_FIXTURE,
        HEALTH_SUBSCRIPTION_ORG,
        HEALTH_SUBSCRIPTION_TOKEN_SHA256,
        DEVICE_ONLINE_SECONDS,
        PLATFORM_BUDGET,
        START_CREDIT,
        DFX_KEY_HEADROOM,
        MODEL_CATALOG,
        TRUSTED_PROXIES,
        FORWARDED_HEADER,
        CONTEXT_MAX_OBJECT_BYTES,
        CONTEXT_KEEP,
        CONTEXT_ORG_BYTES,
        LOG_KEEP,
        LOG_ORG_BYTES,
        LOG_MAX_OBJECT_BYTES,
        ATTACHMENT_ORG_BYTES,
        CAPACITY_REFUSALS,
        REFUSAL_HOLD_SECONDS,
        DEVICE_FAILOVER_SECONDS,
        SUBAGENT_MAX_DEPTH,
        SUBAGENT_MAX_TOTAL,
        SUBAGENT_MAX_RUNTIME_SECONDS,
        SUBAGENT_MAX_TASK_LIVE,
        SUBAGENT_MAX_DEVICE_WAITING,
        CONTEXT_CLOSED_DAYS,
        MODES_TEST,
        LOKI_URL,
        LOKI_USER,
        LOKI_PASSWORD,
        LOKI_ACCESS_CLIENT_ID,
        LOKI_ACCESS_CLIENT_SECRET,
        COMMIT,
        CORE_REPOS_ORG,
        CORE_REPO_ALIASES,
        GITHUB_APP_ID,
        GITHUB_APP_INSTALLATION_ID,
        GITHUB_APP_KEY,
        GITHUB_APP_PROVISIONED,
        GITHUB_API_URL,
        DFX_APP_INSTALLATION_ID,
        DFX_APP_KEY,
        DFX_APP_KEY_SOCKET,
        GIT_MIRROR_ORIGIN,
        GIT_MIRROR_REPOS,
        SLOW_REQUEST_MS,
        RELAY_ORIGIN,
    }
)
RETIRED_VARIABLES = frozenset({"AGENT_HUB_VMS_PER_WG", "AGENT_HUB_SUBAGENT_MAX_RUNNING", "AGENT_HUB_CAPACITY_MOVE"})
"""Settings that no longer exist: the fixed numbers of what may run at once (ADR-075 addendum 2) and the former gate of
ADR-631 `AGENT_HUB_CAPACITY_MOVE` (a bug fix never sits behind a switch, owner rule of 2026-12-15, ADR-1284: the moves,
the child placement and the release requests are always on). Set in an older configuration they are ignored - no start
failure - and named once at the start (`HubConfig.retired`, `serve`)."""

DEFAULT_PORT = 8788
DEFAULT_DEVICE_ONLINE_SECONDS = 30
MAX_DEVICE_ONLINE_SECONDS = 3600
DEFAULT_CAPACITY_REFUSALS = 3
"""Refusals in a row after which the next attempt is held back (ADR-075 section 7, ADR-049)."""
MAX_CAPACITY_REFUSALS = 1000
DEFAULT_REFUSAL_HOLD_SECONDS = 60
DEFAULT_DFX_KEY_HEADROOM = Decimal(5)
MAX_REFUSAL_HOLD_SECONDS = 86400
DEFAULT_DEVICE_FAILOVER_SECONDS = 300
"""How long a device stays away before its sessions count as interrupted and may move (ADR-087 section 1)."""
MAX_DEVICE_FAILOVER_SECONDS = 86400
DEFAULT_STATIC_DIR = Path(__file__).resolve().parent / "static"
MAX_CATALOG_BYTES = 1024 * 1024
MIB = 1024**2
GIB = 1024**3
DEFAULT_CONTEXT_MAX_OBJECT_BYTES = 32 * MIB
"""A checkpoint holds the conversation, not copies of files (ADR-111 addendum 2026-12-08, rule E-67)."""
DEFAULT_CONTEXT_KEEP = 1
"""Only the newest complete checkpoint of a task is needed to continue it (HOT-37, ADR-111 section 1)."""
MAX_CONTEXT_KEEP = 1000
DEFAULT_CONTEXT_CLOSED_DAYS = 30
"""Days a closed task keeps its checkpoints and logs (ADR-111 section 1)."""
MAX_CONTEXT_CLOSED_DAYS = 3650
DEFAULT_CONTEXT_ORG_BYTES = 200 * GIB
DEFAULT_LOG_KEEP = 500
"""Complete logs kept per task (ADR-080 section 3)."""
MAX_LOG_KEEP = 999_999
DEFAULT_LOG_ORG_BYTES = 100 * GIB
DEFAULT_LOG_MAX_OBJECT_BYTES = 8 * GIB
"""The sealed bytes of one log: the object limit logs had before the checkpoints got 32 MiB (ADR-111 addendum
2026-12-08), so the limit of a checkpoint never cuts a log."""
DEFAULT_ATTACHMENT_ORG_BYTES = 50 * GIB
"""The sealed bytes of every attachment of prompts of one organisation (ADR-109 section 3)."""
MAX_CONTEXT_BYTES = 2**53 - 1
DEFAULT_SUBAGENT_MAX_DEPTH = 5
"""Nesting depth of subagents (ADR-088 section 2; main session 0; 0 = no limit)."""
DEFAULT_SUBAGENT_MAX_TOTAL = 0
"""Children of one task in total (ADR-088 section 2; 0 = no limit)."""
DEFAULT_SUBAGENT_MAX_RUNTIME_SECONDS = 0
"""Seconds since a child's creation after which it is failed `runtime_exceeded` (ADR-088 section 2; 0 = no limit)."""
MAX_SUBAGENT_SETTING = 1_000_000
MAX_SUBAGENT_RUNTIME_SECONDS = 31_536_000
DEFAULT_SUBAGENT_MAX_TASK_LIVE = 20
"""While the hub switch `child_anywhere` is on, a first child waits for a device only while its task has fewer
sessions that have not ended than this (rule E-92, `agent_hub.operations.placement.task_full`); at it the request is
denied `limit_exceeded` (`agent_hub.operations.register.TASK_LIVE_REFUSAL`). Why a bound per task: Review 1 of #2046 at
f128e74b (pass 23) found the former bound per device unbounded in what it read and offered a bound per task as one of
two fixes; it was chosen as the form that needs no migration, and it counts every session of the task that has not
ended (no index holds the waiting first children by task). 20, the figure of the bound of before on the waiting first
children of a device, is the default for the owner's decision; unlike the other subagent limits it has no 0 (no
limit), since the count must stop at a bound."""
MAX_SUBAGENT_TASK_LIVE = 1_000
"""The largest `AGENT_HUB_SUBAGENT_MAX_TASK_LIVE`: the count stops at the setting, so it reads at most this many
entries of the partial index `session_task_live` (`agent_hub.operations.placement.LIVE_OF_TASK_SQL`, ADR-1191) - the
bound of the children a task's answer names (`contracts/api/session-get.response.json` `children`, KOR-45)."""
DEFAULT_SUBAGENT_MAX_DEVICE_WAITING = 100
"""While the hub switch `child_anywhere` is on, a first child waits for a device only while fewer first children of
the sessions of its parent's device wait without a device than this (rule E-92,
`agent_hub.operations.placement.device_full`); at it the request is denied `limit_exceeded`
(`agent_hub.operations.register.DEVICE_WAITING_REFUSAL`). Why a bound per device beside the one per task: the device
state of the parent's device lists every such child of all its tasks (`remote_children`,
`agent_hub.operations.remote.listing`), and the bound per task bounds none of that across tasks (Review 2 of #2046 at
eb162196, finding 2). 100, five tasks at the default of `AGENT_HUB_SUBAGENT_MAX_TASK_LIVE`, is the default for the
owner's decision; like that setting it has no 0, since the count must stop at a bound."""
MAX_SUBAGENT_DEVICE_WAITING = 1_000
"""The largest `AGENT_HUB_SUBAGENT_MAX_DEVICE_WAITING`: the count stops at the setting, so it reads at most this many
entries of the partial index `session_waiting_parent_device` (`agent_hub.operations.placement.WAITING_OF_DEVICE_SQL`,
ADR-1191). The one place of the arithmetic of the device state: a device's `remote_children` carry at most this many
waiting first children, a tenth of the contract's `maxItems` of 10000, and the other 9000 entries stay for what the
listing carries without this change (children placed on another device, the attempts of
`agent_hub.sessions.child_retry` and children ended within `agent_hub.operations.remote.RECENT`)."""
DEFAULT_SLOW_REQUEST_MS = 1000
"""A request that took longer writes its line `hub.slow`, and an event loop that does not answer for longer writes
`hub.stall` (`agent_hub.http.timing`, `agent_hub.http.loadwatch`)."""
MAX_SLOW_REQUEST_MS = 600_000
UNKNOWN_COMMIT = "unknown"
"""`GET /v1/health` `commit` when `AGENT_HUB_COMMIT` is unset or no full commit SHA (03-api.md section 4.1)."""

# Limits of 03-api.md section 12 and section 1 that the hub enforces and `/v1/config` publishes.
LIMITS: Mapping[str, int] = MappingProxyType(
    {
        "request_body_bytes": 1024 * 1024,
        "event_batch_bytes": 4 * 1024 * 1024,
        "events_per_request": 100,
        "event_ct_bytes": 256 * 1024,
        "whiteboard_text_bytes": 64 * 1024,
        "session_certificate_seconds": 43080,
        "invite_user_seconds": 72 * 3600,
        "invite_device_seconds": 24 * 3600,
        "invite_max_seconds": 30 * 24 * 3600,
        "device_request_seconds": 15 * 60,
    }
)
"""The fixed limits; the subagent limits are settings (`SubagentLimits`, ADR-088 section 2) published beside them."""


@dataclass(frozen=True)
class SubagentLimits:
    """The subagent limits of this hub (ADR-088 section 2): one setting each, 0 = no limit (except `max_task_live` and
    `max_device_waiting`, below, which have no 0). The hub enforces depth and
    total (check H4) and publishes them with the runtime in `GET /v1/config` and the device state section `limits`, the
    one source of every runner. How many run at once is no fixed number (ADR-075 addendum 2): the devices' free
    resources decide; `subagent_max_running` stays in the contracts for older runners and clients and is always 0
    (no limit). `max_task_live` (`DEFAULT_SUBAGENT_MAX_TASK_LIVE`, 1 to `MAX_SUBAGENT_TASK_LIVE`, no 0) bounds the
    sessions of a task while a first child of it waits for a device; the hub enforces it at the registration
    (`agent_hub.operations.placement.task_full`) and publishes it beside the others as `subagent_max_task_live`;
    `max_device_waiting` (`DEFAULT_SUBAGENT_MAX_DEVICE_WAITING`, 1 to `MAX_SUBAGENT_DEVICE_WAITING`, no 0) bounds the
    first children that wait without a device for the sessions of one device, enforced there as well
    (`agent_hub.operations.placement.device_full`) and published as `subagent_max_device_waiting`."""

    max_depth: int = DEFAULT_SUBAGENT_MAX_DEPTH
    max_total: int = DEFAULT_SUBAGENT_MAX_TOTAL
    max_runtime_seconds: int = DEFAULT_SUBAGENT_MAX_RUNTIME_SECONDS
    max_task_live: int = DEFAULT_SUBAGENT_MAX_TASK_LIVE
    max_device_waiting: int = DEFAULT_SUBAGENT_MAX_DEVICE_WAITING

    def published(self) -> dict[str, int]:
        return {
            "subagent_max_depth": self.max_depth,
            "subagent_max_running": 0,
            "subagent_max_total": self.max_total,
            "subagent_max_runtime_seconds": self.max_runtime_seconds,
            "subagent_max_task_live": self.max_task_live,
            "subagent_max_device_waiting": self.max_device_waiting,
        }


_HUB_KEY_ID_RE = re.compile(r"[a-z0-9-]{1,64}")
_LABEL = r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
_HOST_NAME_RE = re.compile(rf"{_LABEL}(?:\.{_LABEL})*")
_NUMERIC_LABEL_RE = re.compile(r"[0-9]+|0x.*")
_PORT_RE = re.compile(r"[0-9]{1,5}")
_SECONDS_RE = re.compile(r"[0-9]{1,6}")
_BYTES_RE = re.compile(r"[0-9]{1,16}")
_BUDGET_RE = re.compile(r"(?:0|[1-9][0-9]{0,8})(?:\.[0-9]{1,6})?")
_MODEL_ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/@+-]{0,127}")
_LABEL_TEXT_RE = re.compile(r"[ -~]{1,64}")
_DAY_RE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
_GUEST_CHANGE_RE = re.compile(r"[A-Z0-9][A-Za-z0-9._-]{0,63}")
"""The name of a guest contract change (`agent_guest.contract_version.NAME_RE`, the hub imports nothing of the guest):
`requires_guest_change` of a model entry."""
GUEST_CHANGES_MAX = 64
"""The most models of a catalog that may name `requires_guest_change`: the map the hub sends
(`decisions.model_guest_changes`) holds at most as many entries as its contract (`maxProperties`) and the runner
(`agent_runner.decisions.MODEL_CHANGES_MAX`) take."""
_COMMIT_RE = re.compile(r"[0-9a-fA-F]{40}")
RETIRED = "retired"
WITHHELD_REASONS = ("verified_organizations_only", RETIRED)
DEFAULT_PORTS = {"http": 80, "https": 443}
MAX_HOST_NAME = 253
ACCESS_KINDS = ("platform", "api_key", "subscription")
MAX_LIST = 64
MAX_TOKENS = 100_000_000
PRICE_KEYS = frozenset({"input", "output", "cache_read", "cache_write"})
LONG_CONTEXT_KEYS = PRICE_KEYS | {"above_input_tokens"}
"""The keys of `long_context_price` of a model entry (decisions/CTR-02.md decision 31a)."""
FIRST_PROGRAM_DEFAULT_KEYS = frozenset({"opus", "sonnet"})
"""The keys of `first_program_defaults` of the catalog (decisions/CLI-355.md decision 9)."""
FIRST_PROGRAM_ACCESS = ("api_key", "subscription")
"""The access kinds on which the first agent program runs without a chosen model and takes its own defaults."""
_ABSENT = object()
"""An optional key of the catalog that is not there (a null value is no absence)."""


class ConfigError(Exception):
    """The configuration is incomplete or malformed; the message names the variable and the rule, never the value."""


class CatalogInvalid(ValueError):
    """The model catalog breaks `contracts/model-catalog.json` or its rules; the message names the place only."""


@dataclass(frozen=True)
class PublicOrigin:
    """The parts of `AGENT_HUB_PUBLIC_URL`.

    `origin` is `scheme://host[:port]` without a default port (WebAuthn origin, `/v1/config.origin`), `rp_id` the host
    name (WebAuthn relying-party ID) and `host` the host line of every signed request (`agent-request-v1`).
    """

    origin: str
    rp_id: str
    host: str


class Allowed(Mapping[str, tuple[str, ...]]):
    """The allow-lists of the catalog per access kind without the models whose end day came (`retires`,
    `agent_hub.agents.retirement`): the one place that takes a retired model of the first program out, as
    `programs.FamilyModel.runs` does for the others."""

    def __init__(self, listed: Mapping[str, tuple[str, ...]], days: Mapping[str, str]) -> None:
        self._listed = dict(listed)
        self._days = {model: day for model, day in days.items() if any(model in kind for kind in listed.values())}

    def ended(self) -> frozenset[str]:
        """The models an access kind lists whose end day came."""
        return frozenset(model for model, day in self._days.items() if retirement.ended(day))

    def __getitem__(self, kind: str) -> tuple[str, ...]:
        listed, ended = self._listed[kind], self.ended()
        return tuple(model for model in listed if model not in ended) if ended else listed

    def __iter__(self) -> Iterator[str]:
        return iter(self._listed)

    def __len__(self) -> int:
        return len(self._listed)


@dataclass(frozen=True)
class ModelCatalog:
    """The model allow-lists per access kind and the platform default (source of `/v1/config.models`); `withheld` the
    models the provider does not offer at all, with their label and reason (ADR-641 section 5)."""

    platform_default: str
    allowed: Mapping[str, tuple[str, ...]]
    document: Mapping[str, Any] = field(repr=False)
    guest_change_of: Mapping[str, str] = field(default_factory=lambda: MappingProxyType({}))
    """`requires_guest_change` by model (`guest_changes`), taken from `document` once by `parse_model_catalog`."""

    def models(self) -> Mapping[str, Mapping[str, Any]]:
        """Every model of the catalog in catalog order with its entry (context window, output limit, prices and,
        when the catalog names them, `label` and `retires`)."""
        return cast(Mapping[str, Mapping[str, Any]], self.document["models"])

    def labels(self) -> dict[str, str]:
        """The name of every model the catalog names one for, of every provider alike, the withheld ones included: a
        session on a model that is no longer offered keeps its name (`model_label`, kept in `hub.model_name`)."""
        named = {**cast(Mapping[str, Mapping[str, Any]], self.document.get("withheld", {})), **self.models()}
        return {model: entry["label"] for model, entry in named.items() if entry.get("label")}

    def withheld(self) -> Mapping[str, Mapping[str, str]]:
        """The models the provider does not offer at all: `withheld` of the catalog (empty without it), then with the
        reason `retired` the models whose end day came (`Allowed`)."""
        named = cast(Mapping[str, Mapping[str, str]], self.document.get("withheld", {}))
        ended = self.allowed.ended() if isinstance(self.allowed, Allowed) else frozenset()
        if not ended:
            return named
        gone = ((model, entry) for model, entry in self.models().items() if model in ended)
        return {**named, **{model: {"label": entry.get("label", model), "reason": RETIRED} for model, entry in gone}}

    def retired(self, model_id: str) -> bool:
        """The provider retired `model_id`, a model of the first program: the catalog withholds it for that reason, or
        its end day came."""
        entry = self.withheld().get(model_id)
        return entry is not None and entry["reason"] == RETIRED

    def first_program_defaults(self) -> Mapping[str, str] | None:
        """The models the first agent program takes for its own Opus and Sonnet choice in a session on `subscription`
        or `api_key` access (`first_program_defaults` of the catalog, `{opus, sonnet}`; decisions/CLI-355.md decision
        9); None when the catalog names none. The hub sends them to every device (`decisions.default_models`,
        `agent_hub.models.decisions`)."""
        return cast(Mapping[str, str] | None, self.document.get("first_program_defaults"))

    def guest_changes(self) -> Mapping[str, str]:
        """Each model of the catalog that names `requires_guest_change`, with that guest contract change: the change a
        VM's golden must hold for the first agent program to know the model (decisions/CLI-355.md decision 9, amendment
        of 2026-12-23). The hub sends it to every device (`decisions.model_guest_changes`,
        `agent_hub.models.decisions`); empty when no model names one. Computed once when the catalog is read
        (`parse_model_catalog`), so a device state repeats no work for it (ADR-1191)."""
        return self.guest_change_of

    def offered(self, model_id: str) -> bool:
        """The catalog allows `model_id` for at least one access kind (the check of `PUT /v1/me/settings` with `auto`
        and of the model of a task, ADR-641 section 1)."""
        return any(model_id in models for models in self.allowed.values())


DEFAULT_SUBAGENT_LIMITS = SubagentLimits()
"""The subagent limits without settings (ADR-088 section 2)."""

DEFAULT_LOKI_USER = "agent-hub"
"""The hub's one read login at the log store (ADR-775 section 2)."""
_LOKI_URL_RE = re.compile(r"https://[A-Za-z0-9.-]{1,253}(:[0-9]{1,5})?(/[A-Za-z0-9._~-]{1,64}){0,8}/?")
_LOKI_USER_RE = re.compile(r"[A-Za-z0-9._-]{1,64}")
_LOKI_PASSWORD_RE = re.compile(r"[ -~]{1,256}")
_LOKI_ACCESS_RE = re.compile(r"[!-~]{1,256}")
"""A value of the Cloudflare Access service token: printable ASCII without spaces (it travels in an HTTP header)."""


@dataclass(frozen=True)
class LokiAccess:
    """The service token in front of the log store (`AGENT_HUB_LOKI_ACCESS_CLIENT_ID`, `…_SECRET`, ADR-775 section 2):
    sent as `CF-Access-Client-Id` and `CF-Access-Client-Secret` on every request of `loki.query`; never printed."""

    client_id: str = field(repr=False)
    client_secret: str = field(repr=False)


@dataclass(frozen=True)
class LokiLogin:
    """The hub's read login at the log store (`AGENT_HUB_LOKI_*`, ADR-775 section 2): the base URL (https), the
    login and, when the store sits behind Cloudflare Access, the service token; user, password and token are never
    printed."""

    url: str
    user: str = field(repr=False)
    password: str = field(repr=False)
    access: LokiAccess | None = field(default=None, repr=False)
    """None: the requests carry no Access headers."""


@dataclass(frozen=True)
class GitMirror:
    """The Git mirror of the runner devices' network (ADR-4717, `agent_hub.gitmirror`)."""

    origin: str
    """`AGENT_HUB_GIT_MIRROR_ORIGIN`: `http(s)://host[:port]` in lower case without a path."""
    repos: frozenset[str]
    """The covered repositories, `owner/name` in lower case: those `core_repos.json` names, those of
    `AGENT_HUB_CORE_REPO_ALIASES` and those of `AGENT_HUB_GIT_MIRROR_REPOS`."""


@dataclass(frozen=True)
class HubConfig:
    """The validated configuration of one hub process."""

    public: PublicOrigin
    database: ConnectionString = field(repr=False)
    signing_key: str = field(repr=False)
    hub_key_id: str
    platform_root_key: bytes
    bind_host: str
    bind_port: int
    static_dir: Path
    device_online_seconds: int
    platform_budget_usd_per_org_day: Decimal | None
    model_catalog: ModelCatalog
    billing_start_credit_usd: Decimal = Decimal(0)
    """`AGENT_HUB_BILLING_START_CREDIT_USD`: the balance of a new credit account (KOR-31, ADR-062; default 0)."""
    dfx_key_headroom_usd: Decimal = DEFAULT_DFX_KEY_HEADROOM
    """`AGENT_HUB_DFX_KEY_HEADROOM_USD`: the most a per-device DFX key may spend beyond its booked spend (KOR-50,
    ADR-081 section 7; default 5)."""
    trusted_proxies: tuple[Network, ...] = ()
    forwarded_header: str = X_FORWARDED_FOR
    context_max_object_bytes: int = DEFAULT_CONTEXT_MAX_OBJECT_BYTES
    """`AGENT_HUB_CONTEXT_MAX_OBJECT_BYTES`: the sealed bytes of one context checkpoint (ADR-072 section 6)."""
    context_keep: int = DEFAULT_CONTEXT_KEEP
    """`AGENT_HUB_CONTEXT_KEEP`: complete checkpoints kept per task; older ones are deleted on a commit."""
    context_org_bytes: int = DEFAULT_CONTEXT_ORG_BYTES
    """`AGENT_HUB_CONTEXT_ORG_BYTES`: the sealed checkpoint bytes of all tasks of one organisation."""
    log_keep: int = DEFAULT_LOG_KEEP
    """`AGENT_HUB_LOG_KEEP`: bounds nothing since the hub stores no log (ADR-080, addendum of 2026-12-12); still read
    and checked so a deployment that sets it keeps starting."""
    log_org_bytes: int = DEFAULT_LOG_ORG_BYTES
    """`AGENT_HUB_LOG_ORG_BYTES`: bounds nothing since the hub stores no log (ADR-080, addendum of 2026-12-12)."""
    log_max_object_bytes: int = DEFAULT_LOG_MAX_OBJECT_BYTES
    """`AGENT_HUB_LOG_MAX_OBJECT_BYTES`: bounds nothing since the hub stores no log (ADR-080, addendum of
    2026-12-12); still named as `log_max_object_bytes` in the device state's `contexts` for older runners."""
    attachment_org_bytes: int = DEFAULT_ATTACHMENT_ORG_BYTES
    """`AGENT_HUB_ATTACHMENT_ORG_BYTES`: the sealed bytes of every attachment of prompts of one organisation (ADR-109
    section 3)."""
    downloads_dir: Path | None = None
    """`AGENT_HUB_DOWNLOADS_DIR`: the download area of an own device (ADR-074 section 7); None = no downloads."""
    textfile_dir: Path | None = None
    """`AGENT_HUB_TEXTFILE_DIR`: the host node_exporter's textfile directory for `agent_hub.prom` (HOT-37, ADR-111
    section 4); None = no file."""
    data_volume_dir: Path | None = None
    """`AGENT_HUB_DATA_VOLUME_DIR`: a directory on the file system of the hub database (ADR-111 addendum 2026-12-07);
    `agent_hub.prom` then names that file system's size and free bytes. None = not measured."""
    blob_store_dir: Path | None = None
    """`AGENT_HUB_BLOB_STORE_DIR`: the directory of a data volume of the hub that holds its large bytes, today those of
    the context objects (ADR-5846, `agent_hub.storage.blobs`). None = this process has no store: `agent-hub serve`
    refuses to start (`agent_hub.cli.serve_command`), and any other process that needs a piece fails on it; nothing
    falls back to the database."""
    release_trust_dir: Path | None = None
    """`AGENT_HUB_RELEASE_TRUST_DIR`: the absolute path of the release gate's trusted configuration (ADR-1821,
    `agent_hub.release.trust`); None = no release ever counts. Not checked at start: a missing or unsafe directory is
    fail-closed at each background reload."""
    release_trust_owner: int = 0
    """The user that must own the trusted configuration's directory and files: root (0), or the hub process's own user
    on a test hub with `AGENT_HUB_RELEASE_TRUST_FIXTURE=1` (never on the production hub)."""
    backup_status_dir: Path | None = None
    """`AGENT_HUB_BACKUP_STATUS_DIR`: the directory, mounted read-only, in which the backup script of the hub host
    writes `agent_hub_backup.prom`; the job `health.backup_state` reads it for `GET /v1/health/backup`
    (`agent_hub.health.backup`). None = the job reads nothing and the route answers `404 not_found`."""
    health_subscription_org: str | None = None
    """`AGENT_HUB_HEALTH_SUBSCRIPTION_ORG`: the ID (lower-case UUID) of the one organization whose subscriptions the job
    `health.subscription_state` counts for `GET /v1/health/subscriptions` (`agent_hub.health.subscriptions`): only the
    subscriptions the organization owns itself, never a member's or another organization's. None = the job reads
    nothing and the route answers `404 not_found`. Set only together with `health_subscription_token_sha256`."""
    health_subscription_token_sha256: bytes | None = field(default=None, repr=False)
    """`AGENT_HUB_HEALTH_SUBSCRIPTION_TOKEN_SHA256`: the SHA-256 of the dedicated read-only token the route
    `GET /v1/health/subscriptions` requires as `Authorization: Bearer <token>` (`agent_hub.health.routes`). Both
    settings or neither, else the hub does not start (fail closed)."""
    capacity_refusals: int = DEFAULT_CAPACITY_REFUSALS
    refusal_hold_seconds: int = DEFAULT_REFUSAL_HOLD_SECONDS
    device_failover_seconds: int = DEFAULT_DEVICE_FAILOVER_SECONDS
    """`AGENT_HUB_DEVICE_FAILOVER_SECONDS`: a device offline this long has failed (ADR-087 section 1; default 300, at
    least twice `device_online_seconds`)."""
    subagent_limits: SubagentLimits = DEFAULT_SUBAGENT_LIMITS
    """`AGENT_HUB_SUBAGENT_MAX_DEPTH`, `…_TOTAL`, `…_RUNTIME_SECONDS`, `…_TASK_LIVE`, `…_DEVICE_WAITING` (ADR-088
    section 2)."""
    retired: tuple[str, ...] = ()
    """Names of `RETIRED_VARIABLES` set in the environment: ignored, named once at the start."""
    context_closed_days: int = DEFAULT_CONTEXT_CLOSED_DAYS
    """`AGENT_HUB_CONTEXT_CLOSED_DAYS`: a task closed this many days ago loses its checkpoints and logs (ADR-111
    section 1; default 30)."""
    modes_test: bool = False
    """`AGENT_HUB_MODES_TEST` (`1`): the hub offers the catalogue's test modes (KOR-75; E2E and development only)."""
    loki: LokiLogin | None = None
    """`AGENT_HUB_LOKI_URL`, `…_USER` (default `agent-hub`), `…_PASSWORD` and the optional pair
    `…_ACCESS_CLIENT_ID`/`…_ACCESS_CLIENT_SECRET`: the hub's read login at the log store for `loki.query` (ADR-775
    section 2); None = every log query is refused `upstream_error`, nothing is read."""
    features: feature_file.Switches = feature_file.OFF
    """The feature switches of this hub's environment, from the versioned file `agent_hub/features.json` and the
    host of `AGENT_HUB_PUBLIC_URL` (ADR-906 section 11, `agent_hub.features`); a configuration built without the file
    has every feature off."""
    commit: str = UNKNOWN_COMMIT
    """`AGENT_HUB_COMMIT`: the full SHA (40 lower-case hex) of the commit the hub image was built from, set in the image
    from its build argument; `unknown` when unset or malformed (`parse_commit`). Reported by `GET /v1/health`."""
    core_repos_org: str | None = None
    """`AGENT_HUB_CORE_REPOS_ORG`: the ID (lower-case UUID) of the organization the core repositories belong to
    (ADR-1137 section 1); None = the job `pulls.sync_repos` writes no list."""
    core_repo_aliases: Mapping[str, str] = field(default_factory=lambda: MappingProxyType({}))
    """`AGENT_HUB_CORE_REPO_ALIASES`: alias -> `owner/name` in lower case, from `api=DFXswiss/<name>,internal=...`
    (ADR-1137 section 1); an alias of `core_repos.json` without a mapping is kept with `read_error` `alias_unmapped`."""
    github_app: AppCredentials | None = field(default=None, repr=False)
    """`AGENT_HUB_GITHUB_APP_ID`, `…_INSTALLATION_ID` and `…_KEY`: the hub's read-only GitHub App (ADR-1137 section 2),
    checked at the start (`agent_hub.pulls.github_app.credentials`: all three or none, a malformed value stops the
    start without naming it); None = the pull reader does not run and every repository says `not_configured`. Read
    only on the production hub while the containment of ADR-1759 section 0 holds, and there loaded only when
    `AGENT_HUB_GITHUB_APP_PROVISIONED` names this hub's public origin, `core_repos_org`, the API and the key
    (`agent_hub.github_access.admit`, ADR-1778); otherwise None and `github_refused` says why."""
    github_refused: str | None = None
    """Why credential variables that are set were not loaded (`agent_hub.github_access.REASONS`), None when they were
    loaded or none is set; named once at the start (`agent_hub.cli`), never a value."""
    github_api_url: str | None = None
    """The GitHub API of the organization's installation: `AGENT_HUB_GITHUB_API_URL` as the loaded credential's
    record names it (ADR-1778); None without a loaded credential. There is no default."""
    github_writer: bool = False
    """The loaded record's `writer=yes`: the operator's decision that the organization's own installation is the merge
    executor's token source where no shared provider is configured (`merging.jobs.wire`, ADR-1778)."""
    dfx_app: DfxAppDelivery | None = None
    """`AGENT_HUB_DFX_APP_INSTALLATION_ID` and `…_KEY_SOCKET`: where the hub's key of the one GitHub App of DFX Agent
    comes from (ADR-1759 section 5), checked at the start (`agent_hub.dfx_app.credentials`: both or neither, only with
    `AGENT_HUB_CORE_REPOS_ORG`, never the key itself); None = no provider, every user of it stays fail-closed. The
    provider acts for that organization only while the organization itself holds the App in a company record
    (`agent_hub.dfx_app.binding`). Read only on the production hub while the containment of ADR-1759 section 0 holds;
    elsewhere always None."""
    real_access_ignored: tuple[str, ...] = ()
    """The names of the settings of real credentials set on a hub that is not the production hub: never read, also not
    checked, named once at the start (`agent_hub.dfx_app.boundary`, ADR-1759 section 0, a containment, no authorization
    decision); the hub starts with every feature as usual."""
    slow_request_ms: int = DEFAULT_SLOW_REQUEST_MS
    """`AGENT_HUB_SLOW_REQUEST_MS`: the bound of a slow request's line `hub.slow` and of a stalled event loop's line
    `hub.stall` (1 to 600000 ms; default 1000)."""
    git_mirror: GitMirror | None = None
    """`AGENT_HUB_GIT_MIRROR_ORIGIN` and `…_REPOS`: the Git mirror the runner devices read commits from (ADR-4717);
    None = no ticket, no signal, every read goes to GitHub."""

    relay_origin: str | None = None
    """`AGENT_HUB_RELAY_ORIGIN`: `wss://<host>` of the hub's relay process; None = the streams between two devices pass
    over the device sockets of this process."""

    def signer(self) -> HubSigner:
        """The hub's response and checkpoint signer (reused `agent_core.signing.HubSigner`)."""
        return HubSigner.from_seed_hex(self.hub_key_id, self.signing_key)


def _value(environ: Mapping[str, str], name: str) -> str | None:
    value = environ.get(name)
    return None if value is None or value == "" else value


def _require(environ: Mapping[str, str], name: str) -> str:
    value = _value(environ, name)
    if value is None:
        raise ConfigError(f"{name} is not set")
    return value


def parse_public_url(url: str, name: str = PUBLIC_URL) -> PublicOrigin:
    """Check the public URL: http(s), a DNS host name (it is the relying-party ID), no user information, path, query
    or fragment; one trailing `/` is allowed."""
    if "?" in url or "#" in url:
        raise ConfigError(f"{name} must not have a query or a fragment")
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError:
        raise ConfigError(f"{name} is not a valid URL") from None
    if parts.scheme not in DEFAULT_PORTS:
        raise ConfigError(f"{name} must be an http or https URL")
    if "@" in parts.netloc:
        raise ConfigError(f"{name} must not have user information")
    if parts.path not in ("", "/"):
        raise ConfigError(f"{name} must not have a path")
    hostname = parts.hostname or ""
    if (
        len(hostname) > MAX_HOST_NAME
        or _HOST_NAME_RE.fullmatch(hostname) is None
        or _is_ip_address(hostname)
        or _NUMERIC_LABEL_RE.fullmatch(hostname.rsplit(".", 1)[-1]) is not None
    ):
        raise ConfigError(f"{name} must have a lower-case DNS host name, not an IP address")
    host = hostname if port is None or port == DEFAULT_PORTS[parts.scheme] else f"{hostname}:{port}"
    return PublicOrigin(origin=f"{parts.scheme}://{host}", rp_id=hostname, host=host)


def _is_ip_address(text: str) -> bool:
    try:
        ipaddress.ip_address(text)
    except ValueError:
        return False
    return True


def _bind_host(value: str) -> str:
    if _is_ip_address(value) or (len(value) <= MAX_HOST_NAME and _HOST_NAME_RE.fullmatch(value) is not None):
        return value
    raise ConfigError(f"{HOST} must be an IP address or a lower-case host name")


def _bounded_int(environ: Mapping[str, str], name: str, default: int, pattern: re.Pattern[str], maximum: int) -> int:
    value = _value(environ, name)
    if value is None:
        return default
    if pattern.fullmatch(value) is None or not 1 <= int(value) <= maximum:
        raise ConfigError(f"{name} must be an integer from 1 to {maximum}")
    return int(value)


def _failover_seconds(environ: Mapping[str, str]) -> int:
    """`AGENT_HUB_DEVICE_FAILOVER_SECONDS`, at least twice the online window (ADR-087 section 1: a short outage or a
    runner restart never moves a session)."""
    online = _bounded_int(
        environ, DEVICE_ONLINE_SECONDS, DEFAULT_DEVICE_ONLINE_SECONDS, _SECONDS_RE, MAX_DEVICE_ONLINE_SECONDS
    )
    value = _bounded_int(
        environ, DEVICE_FAILOVER_SECONDS, DEFAULT_DEVICE_FAILOVER_SECONDS, _SECONDS_RE, MAX_DEVICE_FAILOVER_SECONDS
    )
    if value < 2 * online:
        raise ConfigError(f"{DEVICE_FAILOVER_SECONDS} must be at least twice {DEVICE_ONLINE_SECONDS} ({2 * online})")
    return value


def _setting(environ: Mapping[str, str], name: str, default: int, maximum: int) -> int:
    """A count setting of 0 to `maximum` (0 = no limit or no hold, ADR-075 section 1)."""
    value = _value(environ, name)
    if value is None:
        return default
    if _BYTES_RE.fullmatch(value) is None or int(value) > maximum:
        raise ConfigError(f"{name} must be an integer from 0 to {maximum}")
    return int(value)


def _relay_origin(environ: Mapping[str, str]) -> str | None:
    value = _value(environ, RELAY_ORIGIN)
    if value is not None and re.fullmatch(r"(wss|ws)://[a-z0-9.-]+(:[0-9]{1,5})?", value) is None:
        raise ConfigError(f"{RELAY_ORIGIN} must be a ws or wss origin without a path")
    return value


def _budget(environ: Mapping[str, str]) -> Decimal | None:
    value = _value(environ, PLATFORM_BUDGET)
    if value is None:
        return None
    if _BUDGET_RE.fullmatch(value) is None:
        raise ConfigError(f"{PLATFORM_BUDGET} must be empty or a non-negative amount with at most 6 decimals")
    return Decimal(value)


def _start_credit(environ: Mapping[str, str]) -> Decimal:
    value = _value(environ, START_CREDIT)
    if value is None:
        return Decimal(0)
    if _BUDGET_RE.fullmatch(value) is None:
        raise ConfigError(f"{START_CREDIT} must be empty or a non-negative amount with at most 6 decimals")
    return Decimal(value)


def _dfx_key_headroom(environ: Mapping[str, str]) -> Decimal:
    value = _value(environ, DFX_KEY_HEADROOM)
    if value is None:
        return DEFAULT_DFX_KEY_HEADROOM
    if _BUDGET_RE.fullmatch(value) is None:
        raise ConfigError(f"{DFX_KEY_HEADROOM} must be empty or a non-negative amount with at most 6 decimals")
    return Decimal(value)


def _trusted_proxies(environ: Mapping[str, str]) -> tuple[Network, ...]:
    """The reverse proxies whose forwarding header names the client (`agent_hub.http.forwarded`); empty = none."""
    value = _value(environ, TRUSTED_PROXIES)
    if value is None:
        return ()
    try:
        networks = tuple(ipaddress.ip_network(item.strip()) for item in value.split(","))
    except ValueError:
        raise ConfigError(
            f"{TRUSTED_PROXIES} must be a comma-separated list of IP addresses or networks (address/prefix length)"
        ) from None
    if any(network.prefixlen == 0 for network in networks):
        raise ConfigError(f"{TRUSTED_PROXIES} must not trust every address (prefix length 0)")
    if any(network.subnet_of(IPV4_MAPPED) for network in networks if network.version == 6):
        # forwarding entries and peers in that range are compared as IPv4, so such a network would never match
        raise ConfigError(f"{TRUSTED_PROXIES} must name IPv4-mapped addresses (::ffff:a.b.c.d) as IPv4")
    return networks


def _forwarded_header(environ: Mapping[str, str], trusted: tuple[Network, ...]) -> str:
    value = _value(environ, FORWARDED_HEADER)
    if value is None:
        return X_FORWARDED_FOR
    if not trusted:
        raise ConfigError(f"{FORWARDED_HEADER} needs {TRUSTED_PROXIES}")
    if value.lower() not in FORWARDING_HEADERS:
        raise ConfigError(f"{FORWARDED_HEADER} must be {' or '.join(FORWARDING_HEADERS)}")
    return value.lower()


def _static_dir(environ: Mapping[str, str]) -> Path:
    value = _value(environ, STATIC_DIR)
    path = DEFAULT_STATIC_DIR if value is None else Path(value)
    if not path.is_dir():
        raise ConfigError(f"{STATIC_DIR} is not a directory")
    return path.resolve()


def _downloads_dir(environ: Mapping[str, str], name: str = DOWNLOADS_DIR) -> Path | None:
    value = _value(environ, name)
    if value is None:
        return None
    path = Path(value)
    if not path.is_absolute() or not path.is_dir():
        raise ConfigError(f"{name} must be the absolute path of an existing directory")
    return path.resolve()


def _release_trust_owner(environ: Mapping[str, str], *, production: bool) -> int:
    """The owner of the release gate's trusted configuration (`RELEASE_TRUST_FIXTURE`): root unless a test hub names
    the fixture; the production hub refuses the fixture at its start."""
    value = _value(environ, RELEASE_TRUST_FIXTURE)
    if value is None:
        return 0
    if value != "1":
        raise ConfigError(f"{RELEASE_TRUST_FIXTURE} must be 1 or unset")
    if production:
        raise ConfigError(f"{RELEASE_TRUST_FIXTURE} is refused on the production hub")
    return os.geteuid()


def _absolute_path(environ: Mapping[str, str], name: str) -> Path | None:
    """An absolute path whose existence is not checked here (its reader checks it each time)."""
    value = _value(environ, name)
    if value is None:
        return None
    path = Path(value)
    if not path.is_absolute():
        raise ConfigError(f"{name} must be an absolute path")
    return path


def _object_without_repeated_key(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, value in pairs:
        if key in out:
            raise CatalogInvalid("the catalog repeats a key")
        out[key] = value
    return out


def _refuse_constant(_name: str) -> Any:
    raise CatalogInvalid("the catalog contains NaN or Infinity")


def _object(value: object, where: str, keys: frozenset[str], optional: frozenset[str] = frozenset()) -> dict[str, Any]:
    if not isinstance(value, dict) or not keys <= set(value) <= keys | optional:
        named = ", ".join(sorted(keys))
        more = f" (and optionally {', '.join(sorted(optional))})" if optional else ""
        raise CatalogInvalid(f"{where} must be an object with exactly the keys {named}{more}")
    return value


def _label(value: object, where: str) -> None:
    if not isinstance(value, str) or _LABEL_TEXT_RE.fullmatch(value) is None:
        raise CatalogInvalid(f"{where} must be a label of 1 to 64 printable characters")


def _withheld(value: object) -> None:
    """`withheld` of the catalog (ADR-641 section 5): model ID -> `{label, reason}`; never an allowed model."""
    if not isinstance(value, dict):
        raise CatalogInvalid("withheld must be an object")
    for entry in value.values():
        # keys are not checked beyond the schema, as those of `models`
        found = _object(entry, "a withheld entry", frozenset({"label", "reason"}))
        _label(found["label"], "withheld.label")
        if found["reason"] not in WITHHELD_REASONS:
            raise CatalogInvalid(f"withheld.reason must be one of {', '.join(WITHHELD_REASONS)}")


def _first_program_defaults(value: object, allowed: Mapping[str, tuple[str, ...]]) -> None:
    """`first_program_defaults` of the catalog (decisions/CLI-355.md decision 9): `{opus, sonnet}`, each a model the
    catalog allows for `api_key` and for `subscription`, the two access kinds on which the hub sends them; absent
    (`_ABSENT`) is valid, null is not."""
    if value is _ABSENT:
        return
    found = _object(value, "first_program_defaults", FIRST_PROGRAM_DEFAULT_KEYS)
    for key in sorted(FIRST_PROGRAM_DEFAULT_KEYS):
        model = _model_id(found[key], f"first_program_defaults.{key}")
        if not all(model in allowed[kind] for kind in FIRST_PROGRAM_ACCESS):
            raise CatalogInvalid(f"first_program_defaults.{key} must be allowed for api_key and subscription")


def _further_program_defaults() -> None:
    """The same rule for the further programs' platform defaults as `_first_program_defaults` for the first program's
    (ADR-1027 amendment of 2026-12-28): each named default (`agent_hub.agents.programs.FAMILY_DEFAULTS`) runs on every
    access kind of its family, so the hub does not start with a default an access refuses."""
    for family in sorted(programs.FAMILY_DEFAULTS):
        if not programs.default_runs_everywhere(family, programs.BOTH):
            raise CatalogInvalid(f"the default of the family {family} must run on api_key and subscription")


def _guest_change(entry: Mapping[str, Any]) -> None:
    """`requires_guest_change` of one model entry (decisions/CLI-355.md decision 9, amendment of 2026-12-23): absent, or
    the name of a guest contract change."""
    change = entry.get("requires_guest_change", _ABSENT)
    if change is not _ABSENT and (not isinstance(change, str) or not _GUEST_CHANGE_RE.fullmatch(change)):
        raise CatalogInvalid("requires_guest_change must be the name of a guest contract change")


def _guest_changes(models: Mapping[str, Any]) -> dict[str, str]:
    """The model ID -> guest change map of the checked `models` (`ModelCatalog.guest_changes`), at most
    `GUEST_CHANGES_MAX` entries; a key that is no model ID is never named by an access, so it needs no guest change
    either."""
    changes = {
        model: spec["requires_guest_change"]
        for model, spec in models.items()
        if "requires_guest_change" in spec and _MODEL_ID_RE.fullmatch(model)
    }
    if len(changes) > GUEST_CHANGES_MAX:
        raise CatalogInvalid(f"at most {GUEST_CHANGES_MAX} models may name requires_guest_change")
    return changes


def _model_id(value: object, where: str) -> str:
    if not isinstance(value, str) or _MODEL_ID_RE.fullmatch(value) is None:
        raise CatalogInvalid(f"{where} must be a model ID")
    return value


def _string_list(value: object, where: str, pattern: re.Pattern[str]) -> tuple[str, ...]:
    if not isinstance(value, list) or len(value) > MAX_LIST:
        raise CatalogInvalid(f"{where} must be a list of at most {MAX_LIST} entries")
    for item in value:
        if not isinstance(item, str) or pattern.fullmatch(item) is None:
            raise CatalogInvalid(f"{where} has an entry of the wrong form")
    return tuple(value)


def _token_count(value: object, where: str) -> None:
    if type(value) is not int or not 1 <= value <= MAX_TOKENS:
        raise CatalogInvalid(f"{where} must be an integer from 1 to {MAX_TOKENS}")


def _price(value: object, where: str) -> None:
    if isinstance(value, bool) or not isinstance(value, int | float) or not math.isfinite(value) or value < 0:
        raise CatalogInvalid(f"{where} must be a number of at least 0")


def _prices(entry: Mapping[str, Any]) -> None:
    """The list prices of one model entry: `price_per_mtok` and the optional `long_context_price`."""
    prices = _object(entry["price_per_mtok"], "price_per_mtok", PRICE_KEYS)
    for key in sorted(PRICE_KEYS):
        _price(prices[key], f"price_per_mtok.{key}")
    if "long_context_price" not in entry:
        return
    long = _object(entry["long_context_price"], "long_context_price", LONG_CONTEXT_KEYS)
    _token_count(long["above_input_tokens"], "long_context_price.above_input_tokens")
    for key in sorted(PRICE_KEYS):
        _price(long[key], f"long_context_price.{key}")


def parse_model_catalog(document: object) -> ModelCatalog:
    """Validate a decoded catalog against `contracts/model-catalog.json` and the catalog rules (every default and
    allowed model is listed under `models`; the platform default is allowed for platform access)."""
    top = _object(
        document,
        "the catalog",
        frozenset({"version", "access", "models"}),
        frozenset({"withheld", "first_program_defaults"}),
    )
    if type(top["version"]) is not int or top["version"] != 1:
        raise CatalogInvalid("version must be the integer 1")
    access = _object(top["access"], "access", frozenset(ACCESS_KINDS))
    platform = _object(access["platform"], "access.platform", frozenset({"default", "allowed", "providers_allowed"}))
    platform_default = _model_id(platform["default"], "access.platform.default")
    _string_list(platform["providers_allowed"], "access.platform.providers_allowed", _LABEL_TEXT_RE)
    allowed = {"platform": _string_list(platform["allowed"], "access.platform.allowed", _MODEL_ID_RE)}
    defaults = [platform_default]
    for kind in ACCESS_KINDS[1:]:
        entry = _object(access[kind], f"access.{kind}", frozenset({"default", "allowed"}))
        if entry["default"] is not None:
            defaults.append(_model_id(entry["default"], f"access.{kind}.default"))
        allowed[kind] = _string_list(entry["allowed"], f"access.{kind}.allowed", _MODEL_ID_RE)
    models = top["models"]
    if not isinstance(models, dict):
        raise CatalogInvalid("models must be an object")
    for spec in models.values():
        # Keys are not checked beyond the schema (it has no `propertyNames`): a key that is no model ID can never be
        # named by a default or an allowed list.
        entry = _object(
            spec,
            "a model entry",
            frozenset({"context_window", "max_output", "price_per_mtok"}),
            frozenset({"label", "retires", "requires_guest_change", "long_context_price"}),
        )
        if "label" in entry:
            _label(entry["label"], "label")
        if "retires" in entry and (not isinstance(entry["retires"], str) or not _DAY_RE.fullmatch(entry["retires"])):
            raise CatalogInvalid("retires must be a day YYYY-MM-DD")
        _guest_change(entry)
        _token_count(entry["context_window"], "context_window")
        _token_count(entry["max_output"], "max_output")
        _prices(entry)
    listed = set(defaults).union(*allowed.values())
    if not listed <= set(models):
        raise CatalogInvalid("every default and allowed model must be listed under models")
    if platform_default not in allowed["platform"]:
        raise CatalogInvalid("the platform default must be an allowed platform model")
    if "withheld" in top:
        _withheld(top["withheld"])
        if set(top["withheld"]) & listed:
            raise CatalogInvalid("a withheld model must not be a default or an allowed model")
    _first_program_defaults(top.get("first_program_defaults", _ABSENT), allowed)
    _further_program_defaults()
    return ModelCatalog(
        platform_default=platform_default,
        allowed=Allowed(allowed, {name: spec["retires"] for name, spec in models.items() if "retires" in spec}),
        document=MappingProxyType(top),
        guest_change_of=MappingProxyType(_guest_changes(models)),
    )


def load_model_catalog(path: Path) -> ModelCatalog:
    """Read and validate the catalog file (strict JSON: no repeated keys, no NaN or Infinity, at most 1 MiB)."""
    if not path.is_file():
        raise ConfigError(f"{MODEL_CATALOG} is not a file")
    raw = path.read_bytes()
    if len(raw) > MAX_CATALOG_BYTES:
        raise ConfigError(f"{MODEL_CATALOG} is larger than 1 MiB")
    try:
        document = json.loads(
            raw.decode("utf-8"),
            object_pairs_hook=_object_without_repeated_key,
            parse_constant=_refuse_constant,
        )
        return parse_model_catalog(document)
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise ConfigError(f"{MODEL_CATALOG} is not a UTF-8 JSON file") from None
    except CatalogInvalid as error:
        raise ConfigError(f"{MODEL_CATALOG} is not a valid model catalog: {error}") from None


def _switch(environ: Mapping[str, str], name: str) -> bool:
    """A switch setting: `0` or `1`, default `0`."""
    value = _value(environ, name)
    if value not in (None, "0", "1"):
        raise ConfigError(f"{name} must be 0 or 1")
    return value == "1"


def _loki_access(environ: Mapping[str, str]) -> LokiAccess | None:
    """The Cloudflare Access service token: both values or neither (no Access headers). The message names the
    variables and the rule, never a value."""
    client_id, secret = _value(environ, LOKI_ACCESS_CLIENT_ID), _value(environ, LOKI_ACCESS_CLIENT_SECRET)
    if client_id is None and secret is None:
        return None
    if client_id is None or secret is None:
        raise ConfigError(f"{LOKI_ACCESS_CLIENT_ID} and {LOKI_ACCESS_CLIENT_SECRET} must be set together")
    for name, value in ((LOKI_ACCESS_CLIENT_ID, client_id), (LOKI_ACCESS_CLIENT_SECRET, secret)):
        if _LOKI_ACCESS_RE.fullmatch(value) is None:
            raise ConfigError(f"{name} must be 1 to 256 printable ASCII characters without spaces")
    return LokiAccess(client_id=client_id, client_secret=secret)


def _loki(environ: Mapping[str, str]) -> LokiLogin | None:
    """The hub's login at the log store: URL and password together or neither (no log access); the user defaults to
    `agent-hub`; the Access service token (`_loki_access`) only together with them. The message names the variable
    and the rule, never the value."""
    url, user, password = _value(environ, LOKI_URL), _value(environ, LOKI_USER), _value(environ, LOKI_PASSWORD)
    access = _loki_access(environ)
    if url is None and password is None:
        if access is not None:
            raise ConfigError(
                f"{LOKI_ACCESS_CLIENT_ID} and {LOKI_ACCESS_CLIENT_SECRET} need {LOKI_URL} and {LOKI_PASSWORD}"
            )
        return None
    if url is None or password is None:
        raise ConfigError(f"{LOKI_URL} and {LOKI_PASSWORD} must be set together")
    if _LOKI_URL_RE.fullmatch(url) is None:
        raise ConfigError(f"{LOKI_URL} must be an https URL (host, optional port and path)")
    login = DEFAULT_LOKI_USER if user is None else user
    if _LOKI_USER_RE.fullmatch(login) is None:
        raise ConfigError(f"{LOKI_USER} must be 1 to 64 of A-Z, a-z, 0-9, '.', '_' and '-'")
    if _LOKI_PASSWORD_RE.fullmatch(password) is None:
        raise ConfigError(f"{LOKI_PASSWORD} must be 1 to 256 printable ASCII characters")
    return LokiLogin(url=url.rstrip("/"), user=login, password=password, access=access)


def _features(public: PublicOrigin, path: Path) -> feature_file.Switches:
    """The feature switches of the hub's environment (`agent_hub.features`); a file out of form stops the start."""
    try:
        return feature_file.switches(public.origin, path)
    except feature_file.FeaturesInvalid as error:
        raise ConfigError(f"{path.name}: {error}") from None


def parse_commit(value: str | None) -> str:
    """`AGENT_HUB_COMMIT`: the commit the running hub image was built from, in lower case, or `unknown`.

    Unlike the other settings it never stops the start: the commit only reports what runs, so an unset, empty, short,
    long or non-hex value (also one with surrounding spaces) is reported as `unknown` - never as anything else."""
    if value is None or _COMMIT_RE.fullmatch(value) is None:
        return UNKNOWN_COMMIT
    return value.lower()


_UUID_RE = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
_CORE_ALIAS_RE = re.compile(r"[a-z][a-z0-9_-]{0,31}")
_CORE_REPO_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]{0,38}/[A-Za-z0-9._-]{1,100}")


def parse_core_repos_org(value: str | None) -> str | None:
    """`AGENT_HUB_CORE_REPOS_ORG` (ADR-1137 section 1): an organization's ID, a UUID in lower case, or unset."""
    return parse_org_id(value, CORE_REPOS_ORG)


def parse_org_id(value: str | None, name: str) -> str | None:
    """An organization's ID setting (`name`): a UUID in lower case, or unset."""
    if value is None:
        return None
    if _UUID_RE.fullmatch(value) is None:
        raise ConfigError(f"{name} must be an organization ID (a UUID in lower case)")
    return value


_SHA256_HEX_RE = re.compile(r"[0-9a-f]{64}")


def _health_subscriptions(environ: Mapping[str, str]) -> dict[str, Any]:
    """`AGENT_HUB_HEALTH_SUBSCRIPTION_ORG` and `AGENT_HUB_HEALTH_SUBSCRIPTION_TOKEN_SHA256`: both or neither (an
    organization without a token would publish its counts, a token without an organization guards nothing); the
    message never names the value."""
    org = parse_org_id(_value(environ, HEALTH_SUBSCRIPTION_ORG), HEALTH_SUBSCRIPTION_ORG)
    digest = _value(environ, HEALTH_SUBSCRIPTION_TOKEN_SHA256)
    if (org is None) != (digest is None):
        raise ConfigError(f"{HEALTH_SUBSCRIPTION_ORG} and {HEALTH_SUBSCRIPTION_TOKEN_SHA256} must be set together")
    if digest is not None and _SHA256_HEX_RE.fullmatch(digest) is None:
        raise ConfigError(f"{HEALTH_SUBSCRIPTION_TOKEN_SHA256} must be a SHA-256 in 64 lower-case hex digits")
    return {
        "health_subscription_org": org,
        "health_subscription_token_sha256": None if digest is None else bytes.fromhex(digest),
    }


def parse_core_repo_aliases(value: str | None, named: frozenset[str] = frozenset()) -> Mapping[str, str]:
    """`AGENT_HUB_CORE_REPO_ALIASES` (ADR-1137 section 1): comma-separated `alias=owner/name`, each alias once and each
    repository once, none of `named` (the lower-case names `core_repos.json` lists itself: one repository has one row);
    the repository in lower case. The message names the variable and the rule, never a value (a private name)."""
    if value is None:
        return MappingProxyType({})
    found: dict[str, str] = {}
    for part in value.split(","):
        alias, separator, repo = part.strip().partition("=")
        if not separator or _CORE_ALIAS_RE.fullmatch(alias) is None or _CORE_REPO_RE.fullmatch(repo) is None:
            raise ConfigError(f"{CORE_REPO_ALIASES} must be comma-separated alias=owner/name")
        if alias in found:
            raise ConfigError(f"{CORE_REPO_ALIASES} names an alias twice")
        if repo.lower() in found.values():
            raise ConfigError(f"{CORE_REPO_ALIASES} maps two aliases to the same repository")
        if repo.lower() in named:
            raise ConfigError(f"{CORE_REPO_ALIASES} maps an alias to a repository core_repos.json names itself")
        found[alias] = repo.lower()
    return MappingProxyType(found)


def _core_repo_names(path: Path) -> frozenset[str]:
    """The lower-case names `core_repos.json` lists itself; a file out of form stops the start."""
    try:
        entries = core_repos.load(path)
    except core_repos.CoreReposInvalid as error:
        raise ConfigError(f"{path.name}: {error}") from None
    return frozenset(str(entry.repo).lower() for entry in entries if entry.repo is not None)


_GIT_MIRROR_RE = re.compile(rf"https?://[a-z0-9.-]{{1,{MAX_HOST_NAME}}}(?::[0-9]{{1,5}})?")
"""The form of the contract (`git_mirror.url`), which a runner takes as well: what it refuses must not start the hub."""


def _git_mirror(
    environ: Mapping[str, str], public: PublicOrigin, core: frozenset[str], aliases: Mapping[str, str]
) -> GitMirror | None:
    """The Git mirror (ADR-4717): None without an origin. The further repositories are checked either way, and they may
    stay set without the origin, so removing the origin alone switches the reads back to GitHub. An origin without TLS
    is accepted only on a hub that is itself reached without TLS (tests, development), as the runner accepts it. No
    message names a value (a repository may be private)."""
    further: set[str] = set()
    for part in (_value(environ, GIT_MIRROR_REPOS) or "").split(","):
        repo = part.strip()
        if repo and _CORE_REPO_RE.fullmatch(repo) is None:
            raise ConfigError(f"{GIT_MIRROR_REPOS} must be comma-separated owner/name")
        further.update([repo.lower()] if repo else [])
    origin = _value(environ, GIT_MIRROR_ORIGIN)
    if origin is None:
        return None
    if _GIT_MIRROR_RE.fullmatch(origin) is None:
        raise ConfigError(
            f"{GIT_MIRROR_ORIGIN} must be an http(s) origin without path, query or user, its host at most"
            f" {MAX_HOST_NAME} characters"
        )
    if public.origin.startswith("https://") and not origin.startswith("https://"):
        raise ConfigError(f"{GIT_MIRROR_ORIGIN} must be https on a hub whose {PUBLIC_URL} is https")
    return GitMirror(origin, core | frozenset(aliases.values()) | further)


def load_config(
    environ: Mapping[str, str], *, features_path: Path = feature_file.PATH, core_repos_path: Path = core_repos.PATH
) -> HubConfig:
    """The configuration of the hub process from the environment; raises `ConfigError` on the first problem.

    An unknown `AGENT_HUB_*` variable is refused (a misspelt optional setting must not silently fall back to its
    default); `AGENT_HUB_TEST_*` belongs to the test suites and is ignored. `features_path` is the versioned feature
    file (ADR-906 section 11); it is no setting of the environment, the tests name another file."""
    if OWNER_DATABASE in environ:
        raise ConfigError(f"{OWNER_DATABASE} must not be set in the hub process (it belongs to agent-hub migrate)")
    unknown = sorted(
        name
        for name in environ
        if name.startswith(PREFIX)
        and name not in KNOWN_VARIABLES
        and name not in RETIRED_VARIABLES
        and not name.startswith(TEST_PREFIX)
    )
    if unknown:
        raise ConfigError(f"{unknown[0]} is not a hub setting")
    public = parse_public_url(_require(environ, PUBLIC_URL))
    real_ignored = _real_access_ignored(environ, public.origin)
    real_access = _production(public.origin)
    try:
        database = parse_connection_string(_require(environ, DATABASE))
    except ConnectionStringError:
        raise ConfigError(
            f"{DATABASE} must have the form postgresql://<role>:<password>@<host>[:<port>]/<database>?sslmode=<mode>"
        ) from None
    signing_key = _require(environ, SIGNING_KEY)
    if SEED_RE.fullmatch(signing_key) is None:
        raise ConfigError(f"{SIGNING_KEY} must be 64 lower-case hex characters (an Ed25519 seed)")
    hub_key_id = _require(environ, HUB_KEY_ID)
    if _HUB_KEY_ID_RE.fullmatch(hub_key_id) is None or not valid_key_id(hub_key_id):
        raise ConfigError(
            f"{HUB_KEY_ID} must be 3 to 63 of a-z, 0-9 and '-', starting and ending with a letter or digit"
        )
    root = b64url_decode(_require(environ, PLATFORM_ROOT_KEY))
    if root is None or not ed25519_public_key_valid(root):
        raise ConfigError(f"{PLATFORM_ROOT_KEY} must be the b64u text of a valid Ed25519 public key")
    trusted = _trusted_proxies(environ)
    features = _features(public, features_path)
    core_repos_org = parse_core_repos_org(_value(environ, CORE_REPOS_ORG))
    core_names = _core_repo_names(core_repos_path)
    aliases = parse_core_repo_aliases(_value(environ, CORE_REPO_ALIASES), core_names)
    api_url = _github_api_url(environ)
    # both hold: the containment of ADR-1759 section 0 (only the production hub reads real credentials) and the
    # provisioning record of ADR-1778 (only on the hub, for the organization and at the API it names)
    admitted = _github_app(environ, public.origin, core_repos_org, api_url, readable=real_access)
    return HubConfig(
        public=public,
        database=database,
        signing_key=signing_key,
        hub_key_id=hub_key_id,
        platform_root_key=root,
        bind_host=_bind_host(_require(environ, HOST)),
        bind_port=_bounded_int(environ, PORT, DEFAULT_PORT, _PORT_RE, 65535),
        static_dir=_static_dir(environ),
        device_online_seconds=_bounded_int(
            environ, DEVICE_ONLINE_SECONDS, DEFAULT_DEVICE_ONLINE_SECONDS, _SECONDS_RE, MAX_DEVICE_ONLINE_SECONDS
        ),
        platform_budget_usd_per_org_day=_budget(environ),
        model_catalog=load_model_catalog(Path(_require(environ, MODEL_CATALOG))),
        billing_start_credit_usd=_start_credit(environ),
        dfx_key_headroom_usd=_dfx_key_headroom(environ),
        trusted_proxies=trusted,
        forwarded_header=_forwarded_header(environ, trusted),
        context_max_object_bytes=_bounded_int(
            environ, CONTEXT_MAX_OBJECT_BYTES, DEFAULT_CONTEXT_MAX_OBJECT_BYTES, _BYTES_RE, MAX_CONTEXT_BYTES
        ),
        context_keep=_bounded_int(environ, CONTEXT_KEEP, DEFAULT_CONTEXT_KEEP, _SECONDS_RE, MAX_CONTEXT_KEEP),
        context_org_bytes=_bounded_int(
            environ, CONTEXT_ORG_BYTES, DEFAULT_CONTEXT_ORG_BYTES, _BYTES_RE, MAX_CONTEXT_BYTES
        ),
        log_keep=_bounded_int(environ, LOG_KEEP, DEFAULT_LOG_KEEP, _SECONDS_RE, MAX_LOG_KEEP),
        log_org_bytes=_bounded_int(environ, LOG_ORG_BYTES, DEFAULT_LOG_ORG_BYTES, _BYTES_RE, MAX_CONTEXT_BYTES),
        log_max_object_bytes=_bounded_int(
            environ, LOG_MAX_OBJECT_BYTES, DEFAULT_LOG_MAX_OBJECT_BYTES, _BYTES_RE, MAX_CONTEXT_BYTES
        ),
        attachment_org_bytes=_bounded_int(
            environ, ATTACHMENT_ORG_BYTES, DEFAULT_ATTACHMENT_ORG_BYTES, _BYTES_RE, MAX_CONTEXT_BYTES
        ),
        downloads_dir=_downloads_dir(environ),
        textfile_dir=_downloads_dir(environ, TEXTFILE_DIR),
        data_volume_dir=_downloads_dir(environ, DATA_VOLUME_DIR),
        blob_store_dir=_downloads_dir(environ, BLOB_STORE_DIR),
        backup_status_dir=_downloads_dir(environ, BACKUP_STATUS_DIR),
        release_trust_dir=_absolute_path(environ, RELEASE_TRUST_DIR),
        release_trust_owner=_release_trust_owner(environ, production=real_access),
        **_health_subscriptions(environ),
        capacity_refusals=_bounded_int(
            environ, CAPACITY_REFUSALS, DEFAULT_CAPACITY_REFUSALS, _SECONDS_RE, MAX_CAPACITY_REFUSALS
        ),
        refusal_hold_seconds=_setting(
            environ, REFUSAL_HOLD_SECONDS, DEFAULT_REFUSAL_HOLD_SECONDS, MAX_REFUSAL_HOLD_SECONDS
        ),
        device_failover_seconds=_failover_seconds(environ),
        subagent_limits=SubagentLimits(
            max_depth=_setting(environ, SUBAGENT_MAX_DEPTH, DEFAULT_SUBAGENT_MAX_DEPTH, MAX_SUBAGENT_SETTING),
            max_total=_setting(environ, SUBAGENT_MAX_TOTAL, DEFAULT_SUBAGENT_MAX_TOTAL, MAX_SUBAGENT_SETTING),
            max_runtime_seconds=_setting(
                environ,
                SUBAGENT_MAX_RUNTIME_SECONDS,
                DEFAULT_SUBAGENT_MAX_RUNTIME_SECONDS,
                MAX_SUBAGENT_RUNTIME_SECONDS,
            ),
            max_task_live=_bounded_int(
                environ, SUBAGENT_MAX_TASK_LIVE, DEFAULT_SUBAGENT_MAX_TASK_LIVE, _SECONDS_RE, MAX_SUBAGENT_TASK_LIVE
            ),
            max_device_waiting=_bounded_int(
                environ,
                SUBAGENT_MAX_DEVICE_WAITING,
                DEFAULT_SUBAGENT_MAX_DEVICE_WAITING,
                _SECONDS_RE,
                MAX_SUBAGENT_DEVICE_WAITING,
            ),
        ),
        retired=tuple(sorted(name for name in environ if name in RETIRED_VARIABLES)),
        context_closed_days=_bounded_int(
            environ, CONTEXT_CLOSED_DAYS, DEFAULT_CONTEXT_CLOSED_DAYS, _SECONDS_RE, MAX_CONTEXT_CLOSED_DAYS
        ),
        modes_test=_switch(environ, MODES_TEST),
        loki=_loki(environ),
        relay_origin=_relay_origin(environ),
        features=features,
        commit=parse_commit(environ.get(COMMIT)),
        core_repos_org=core_repos_org,
        core_repo_aliases=aliases,
        # outside the production hub the settings of real DFX access are never read, also not checked (ADR-1759 s. 0);
        # on it the reader's credential also needs its provisioning record (ADR-1778)
        github_app=admitted.credentials,
        github_refused=admitted.reason,
        github_api_url=admitted.api_url,
        github_writer=admitted.writer,
        dfx_app=_dfx_app(environ) if real_access else None,
        real_access_ignored=real_ignored,
        slow_request_ms=_bounded_int(
            environ, SLOW_REQUEST_MS, DEFAULT_SLOW_REQUEST_MS, _SECONDS_RE, MAX_SLOW_REQUEST_MS
        ),
        git_mirror=_git_mirror(environ, public, core_names, aliases),
    )


def _github_app(
    environ: Mapping[str, str], origin: str, org_id: str | None, api_url: str | None, *, readable: bool
) -> Admission:
    """The App's credentials, checked at the start (ADR-1137 section 2): never read outside the production hub
    (`readable` false, the containment of ADR-1759 section 0, `agent_hub.dfx_app.boundary`), and on it loaded only on
    the hub, for the organization, at the API and with the key their provisioning record names
    (`agent_hub.github_access.admit`, ADR-1778). Imported here: the client module imports the names and `ConfigError`
    of this module."""
    from agent_hub.github_access import Admission, admit  # noqa: PLC0415
    from agent_hub.pulls.github_app import credentials  # noqa: PLC0415

    if not readable:  # named by `real_access_ignored` and the start's line of the containment, never read
        return Admission(None)
    credentials(environ)  # on the production hub the reader's own check of its settings' form stops a bad start
    return admit(
        environ,
        origin,
        org_id,
        api_url,
        variables=GITHUB_CREDENTIAL_VARIABLES,
        provisioned=GITHUB_APP_PROVISIONED,
        load=credentials,
    )


_API_URL_RE = re.compile(r"https?://[a-z0-9.-]+(?::[0-9]{1,5})?")


def _github_api_url(environ: Mapping[str, str]) -> str | None:
    """`AGENT_HUB_GITHUB_API_URL`: an `http(s)://host[:port]` in lower case without path, query or user; None unset (no
    default: a credential needs it and its record names it, ADR-1778)."""
    value = _value(environ, GITHUB_API_URL)
    if value is None:
        return None
    if _API_URL_RE.fullmatch(value) is None:
        raise ConfigError(f"{GITHUB_API_URL} must be an http(s) origin without path, query or user")
    return value


def _production(origin: str) -> bool:
    """Whether this hub is the production hub, the only one that reads a setting of real DFX access (ADR-1759 section
    0, `agent_hub.dfx_app.boundary`). Imported here: the package imports the names and `ConfigError` of this module."""
    from agent_hub.dfx_app import boundary  # noqa: PLC0415

    return boundary.production(origin)


def _real_access_ignored(environ: Mapping[str, str], origin: str) -> tuple[str, ...]:
    """The names of the settings of real DFX access set on a hub that is not the production hub (never their values,
    `agent_hub.dfx_app.boundary.ignored`)."""
    from agent_hub.dfx_app import boundary  # noqa: PLC0415

    return boundary.ignored(environ, origin)


def _dfx_app(environ: Mapping[str, str]) -> DfxAppDelivery | None:
    """The hub's credentials of the one GitHub App of DFX Agent, checked at the start (ADR-1759). Imported here: the
    package imports the names and `ConfigError` of this module."""
    from agent_hub.dfx_app import credentials  # noqa: PLC0415

    return credentials(environ)
