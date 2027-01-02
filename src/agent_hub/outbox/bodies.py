"""The request and item bodies of `POST /v1/device/outbox` (03-api.md section 6.1, `contracts/outbox/objects.json`).

The envelope (`items` with `origin_seq`, `item_kind` and an object `body`) is checked by FastAPI: a broken envelope is
`400 request_invalid` for the whole push, because without a valid `origin_seq` nothing can be sequenced. Each item body
is checked here when the item is processed (`parse`): a body that breaks its contract is a content refusal of that item
(`rejected` with `request_invalid`), and the sequence continues (a poison item must not block the stream). The models
are strict, refuse unknown fields and use the patterns of `contracts/common.json#/$defs`. Integers that land in
`integer` columns (`vm.memory_mib`, `vm.disk_gib`, `access_observation.record_version`) are capped at 2^31 - 1, at or
below the contract's maximum, so that a too large value is a refusal instead of a database error.

`event` and `wrap` bodies keep their inner object as it is: the event rules (`agent_hub.events.store`) and the wrap
rules (`agent_hub.wraps.rules`) check them, as they do for `POST /v1/events` and `POST /v1/device/wraps`.
"""

from __future__ import annotations

import re
from typing import Annotated, Any, Literal, cast

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    ValidationError,
    field_validator,
    model_validator,
)

from agent_hub import vm_size
from agent_hub.auth.fields import ModelId, Strict, Uuid7
from agent_hub.crypto.encoding import MAX_SAFE_INTEGER, is_b64u
from agent_hub.errors import HubError

MAX_ITEMS = 500
MAX_INT4 = 2**31 - 1
ITEM_KINDS = (
    "event",
    "session_transition",
    "vm_state",
    "operation_transition",
    "usage",
    "quota",
    "metrics",
    "audit",
    "wrap",
    "runtime",
    "operator_quota",
    "dfx_key_state",
    "dfx_key_issued",
    "dfx_key_usage",
    "session_wait",
    "session_release",
    "child_prompt",
    "access_observation",
    "access_refused",
    "job_memory",
    "orchestrator_claim",
    "relay_key",
    "central_channel",
    "run_usage",
)
"""A copy of `contracts/enums/outbox-item-kinds.json` (a test compares them)."""
OUTBOX_AUDIT_ACTIONS = (
    "hook.denied",
    "read.session.get_context",
    "read.session.list_workgroups",
    "read.session.list_members",
    "read.session.list_tasks",
    "read.session.get_task",
    "read.session.get_task_messages",
    "read.session.get_whiteboard",
    "read.session.get_notifications",
    "read.session.get_operation",
    "read.session.list_operations",
    "read.session.get_usage",
    "read.session.list_audit",
    "read.session.list_workgroup_operations",
    "read.session.get_metrics",
    "read.session.get_subagent_result",
    "ping.delivered",
    "session.prompt_refused",
    "session.prompt_withdrawn",
    "model.provider_outside_allowlist",
    "runner.inbound_rejected",
    "runner.log_rollback",
    "runner.log_fork",
    "runner.alert",
    "session.context_restored",
    "session.context_fallback",
    "runner.operator_github_users",
    "session.model_switched",
    "mail.read",
    "dfx.read",
    "session.continued",
    "ci.job",
    "session.pr_missing",
    "runner.task_wiped",
    "cloudflare.pages",
    "session.skills",
    "vault.web_request",
    "session.context_fact",
    "session.target_moved",
    "session.stopped_early",
    "session.turn_checked",
    "session.rest",
    "vault.ssh",
    "vault.telegram",
    "mail.write",
    "read.session.read_skill",
)
"""A copy of `contracts/enums/outbox-audit-actions.json` (a test compares them)."""
OPERATION_ERROR_CODES = (
    "unknown_type",
    "params_invalid",
    "repo_not_allowed",
    "repo_not_accessible",
    "branch_protected",
    "branch_exists",
    "non_fast_forward",
    "path_invalid",
    "secret_detected",
    "size_exceeded",
    "github_not_connected",
    "not_found",
    "limit_exceeded",
    "budget_exceeded",
    "credit_exhausted",
    "rights_denied",
    "hub_unreachable",
    "upstream_error",
    "timeout",
    "model_not_allowed",
    "combination_unavailable",
    "tree_mismatch",
    "no_changes",
    "workvm_unavailable",
    "identity_forbidden",
    "identity_unavailable",
    "conflict_markers",
    "conflicts_unresolved",
    "merge_outdated",
    "merge_pending",
    "merge_unsupported",
    "workspace_dirty",
    "device_failed",
    "repo_read_only",
    "mode_not_instructed",
    "mode_needs",
    "device_short",
    "host_offline",
    "label_forbidden",
    "review_duplicate",
    "vm_size_invalid",
    "merge_release_base",
    "runner_outdated",
    "params_lost",
    "question_needs_reason",
)
"""A copy of `contracts/enums/operation-error-codes.json` (a test compares them)."""

ItemKind = Literal[
    "event",
    "session_transition",
    "vm_state",
    "operation_transition",
    "usage",
    "quota",
    "metrics",
    "audit",
    "wrap",
    "runtime",
    "operator_quota",
    "dfx_key_state",
    "dfx_key_issued",
    "dfx_key_usage",
    "session_wait",
    "session_release",
    "child_prompt",
    "access_observation",
    "access_refused",
    "job_memory",
    "orchestrator_claim",
    "relay_key",
    "central_channel",
    "run_usage",
]
Time = Annotated[
    str,
    StringConstraints(
        pattern=r"^[0-9]{4}-(0[1-9]|1[0-2])-(0[1-9]|[12][0-9]|3[01])T([01][0-9]|2[0-3]):[0-5][0-9]:[0-5][0-9]\.[0-9]{3}Z$"
    ),
]
ErrorCode = Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_]{0,63}$")]
VersionText = Annotated[str, StringConstraints(pattern=r"^[0-9A-Za-z][0-9A-Za-z.+_-]{0,63}$")]
VmId = Annotated[str, StringConstraints(pattern=r"^vm-[0-9a-f]{8}$")]
LabelText = Annotated[str, StringConstraints(pattern=r"^[ -~]{1,64}$")]
StateText = Annotated[str, StringConstraints(pattern=r"^[a-z_]{1,32}$")]
Count = Annotated[int, Field(ge=0, le=MAX_SAFE_INTEGER)]
Positive = Annotated[int, Field(ge=1, le=MAX_SAFE_INTEGER)]
Int4Positive = Annotated[int, Field(ge=1, le=MAX_INT4)]
Ratio = Annotated[float, Field(ge=0, le=1, allow_inf_nan=False)]
Psi = Annotated[float, Field(ge=0, le=100, allow_inf_nan=False)]
"""Pressure (PSI) in percent of wall time, as the kernel reports it: the memory's and the CPU's (CPU-HEALTH)."""
ModelAccess = Literal["subscription", "api_key", "platform"]
OperationErrorCode = Literal[
    "unknown_type",
    "params_invalid",
    "repo_not_allowed",
    "repo_not_accessible",
    "branch_protected",
    "branch_exists",
    "non_fast_forward",
    "path_invalid",
    "secret_detected",
    "size_exceeded",
    "github_not_connected",
    "not_found",
    "limit_exceeded",
    "budget_exceeded",
    "credit_exhausted",
    "rights_denied",
    "hub_unreachable",
    "upstream_error",
    "timeout",
    "model_not_allowed",
    "combination_unavailable",
    "tree_mismatch",
    "no_changes",
    "workvm_unavailable",
    "identity_forbidden",
    "identity_unavailable",
    "conflict_markers",
    "conflicts_unresolved",
    "merge_outdated",
    "merge_pending",
    "merge_unsupported",
    "workspace_dirty",
    "device_failed",
    "repo_read_only",
    "mode_not_instructed",
    "mode_needs",
    "device_short",
    "host_offline",
    "label_forbidden",
    "review_duplicate",
    "vm_size_invalid",
    "merge_release_base",
    "runner_outdated",
    "params_lost",
    "question_needs_reason",
]


# --- envelope ---------------------------------------------------------------------------------------------------------


class RawItem(BaseModel):
    """One item of the push as sent: its body is checked later, per item."""

    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)
    origin_seq: Positive
    item_kind: ItemKind
    body: dict[str, Any]


class OutboxRequest(BaseModel):
    """Body of `POST /v1/device/outbox`: 1 to 500 items; with `ahead` the steps of one start before the older items of
    the device (`agent_hub.outbox.ahead`).

    `needs` names what a hub must take to read the items: `ticks`, the field of a combined `runtime` item, and `cache`,
    the prompt cache measurement of a `usage` item, each at most once. A hub that does not know the field or a name in
    it refuses the whole push and stores no receipt, so the runner never has to guess whether an item was refused or
    charged (ADR-062 section 3, ADR-5789 section 2). A runner from before the field sends none."""

    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)
    needs: list[Literal["cache", "ticks"]] = Field(default=[], min_length=1, max_length=2)
    items: list[RawItem] = Field(min_length=1, max_length=MAX_ITEMS)
    ahead: bool = False

    @model_validator(mode="after")
    def _each_need_once(self) -> OutboxRequest:
        if len(set(self.needs)) != len(self.needs):
            raise ValueError("a need is named twice")
        return self


# --- item bodies ------------------------------------------------------------------------------------------------------


class EventBody(Strict):
    """`event`: one device-authored event, checked by the event rules."""

    event: dict[str, Any]


def _absent_not_null(model: BaseModel, names: tuple[str, ...]) -> None:
    """Optional fields may be left out, never sent as `null` (the contract has no `null` for them)."""
    if any(name in model.model_fields_set and getattr(model, name) is None for name in names):
        raise ValueError("an optional field is null")


class SessionTransitionBody(Strict):
    """`session_transition`; the reason per state is checked by `agent_hub.sessions.transitions.apply`."""

    session_id: Uuid7
    state: Literal[
        "requested",
        "vm_assigning",
        "vm_ready",
        "sandbox_ready",
        "agent_starting",
        "prompt_delivering",
        "working",
        "idle",
        "suspended",
        "resuming",
        "stopping",
        "stopped",
        "failed",
    ]
    reason: ErrorCode | None
    at: Time
    agent_version: VersionText | None = None
    model_access: ModelAccess | None = None
    model_id: ModelId | None = None
    """Null for `agent_version` and `model_id` says "none any more" and clears the stored one, absent is unchanged
    (`resets`); a device sends null only to a hub whose device state names `transition_resets`."""
    claude_session_id_present: bool | None = None
    vm_id: VmId | None = None
    wait_until: Time | None = None
    """KOR-50, ADR-081 section 4: when a session suspended for `model_quota_exhausted` continues by itself."""
    dfx_choice: bool | None = None
    """KOR-50, ADR-081 section 3: DFX access would be available but the owner's setting does not allow it."""
    resync: Literal[True] | None = None
    """HOT-44: the runner's full current state of the session after the hub refused one of its transitions."""
    restored_object: Uuid7 | None = None
    """The checkpoint a failed start had restored (`agent_hub.contexts.start_failures`); only with `failed`."""
    jobs: bool | None = None
    """ADR-631 section 5: a child placed for a parent on another device has a job running in one of its work VMs
    (`agent_hub.operations.remote.jobs`); absent: unchanged."""
    cut: Literal[True] | None = None
    """ADR-631 section 6 step 3: the `stopping` and the `stopped` with `device_short` of a session whose waiting turn
    the device cut."""
    prompt_event_id: Uuid7 | None = None
    """With `cut` and only then: the queue prompt that started the cut turn."""

    @model_validator(mode="after")
    def _optional_fields(self) -> SessionTransitionBody:
        _absent_not_null(
            self,
            (
                "model_access",
                "claude_session_id_present",
                "vm_id",
                "dfx_choice",
                "resync",
                "restored_object",
                "jobs",
            ),
        )
        if self.state == "failed" and {"wait_until", "dfx_choice"} & self.model_fields_set:
            raise ValueError("a failed session does not wait")
        if self.state != "failed" and "restored_object" in self.model_fields_set:
            raise ValueError("only a failed start names its restored checkpoint")
        _absent_not_null(self, ("cut", "prompt_event_id"))
        if (self.cut is None) != (self.prompt_event_id is None):
            raise ValueError("a cut names its prompt, and a prompt only a cut")
        if self.cut and (self.state not in ("stopping", "stopped") or self.reason != "device_short"):
            raise ValueError("only the stopping and the end of a session with device_short name a cut")
        if self.cut and {"wait_until", "dfx_choice", "resync"} & self.model_fields_set:
            raise ValueError("the stopping and the end of a cut session carry no wait, choice or resync")
        if "jobs" in self.model_fields_set and (self.state == "failed" or self.cut):
            raise ValueError("jobs goes with a child's state that has not failed, not with a cut")
        return self

    def resets(self) -> frozenset[str]:
        """The fields sent as null to say that the session has none any more."""
        names = ("agent_version", "model_id")
        return frozenset(name for name in names if name in self.model_fields_set and getattr(self, name) is None)


class VmUpgradeHold(Strict):
    """`vm_upgrade_hold` (ADR-093 section 1; `checkpoint_impossible` and `checkpoint_at`: addendum HOT-24)."""

    reason: Literal[
        "session_active",
        "subagent",
        "checkpoint_due",
        "checkpoint_missing",
        "workspace_incomplete",
        "checkpoint_impossible",
        "capacity",
        "switch_failed",
    ]
    session_id: Uuid7 | None = None
    since: Time
    checkpoint_at: Time | None = None
    """HOT-24: with `checkpoint_impossible`, the checkpoint the session would continue from after a switch by hand."""

    @model_validator(mode="after")
    def _optional(self) -> VmUpgradeHold:
        _absent_not_null(self, ("session_id", "checkpoint_at"))
        return self


class VmUpgrade(Strict):
    """`vm_upgrade`: the switch status of an outdated workgroup VM (ADR-093 section 3)."""

    golden_version: VersionText
    golden_built_at: Time | None
    state: Literal["waiting", "switching"]
    holds: Annotated[list[VmUpgradeHold], Field(max_length=64)]
    sessions: Annotated[list[Uuid7], Field(max_length=64)]


class VmStateBody(Strict):
    """`vm_state`: the VM row as the runner reports it; `upgrade` (absent: unchanged, null: current) and
    `replaced_by` (ADR-093 section 3) are optional."""

    vm_id: VmId
    wg_id: Uuid7 | None
    state: Literal["pool", "assigning", "running", "stopping", "stopped", "deleted"]
    golden_version: VersionText
    cpus: Annotated[int, Field(ge=1, le=1024)]
    memory_mib: Int4Positive
    disk_gib: Int4Positive
    at: Time
    upgrade: VmUpgrade | None = None
    replaced_by: VmId | None = None

    @model_validator(mode="after")
    def _optional(self) -> VmStateBody:
        _absent_not_null(self, ("replaced_by",))
        return self


class WrittenHead(Strict):
    """The head a succeeded `github.push`, `github.rebase` or `github.create_branch` published on a listed core
    repository of the core organization (`agent_hub.automerge.heads`): the repository, the branch, the head and the head
    the branch was at before (`before_sha`: null when the write created the branch, absent when the device cannot name
    it), in the clear as the device names a pull request of such a repository in its involvement rows (ADR-1137 section
    6)."""

    repo: Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_.-]{1,100}/[A-Za-z0-9_.-]{1,100}$")]
    branch: Annotated[str, StringConstraints(min_length=1, max_length=255)]
    """Characters, as `hub.core_head_write.branch` counts them (`char_length`), so a name of letters outside ASCII the
    model takes never fails the row and with it the operation's end."""
    head_sha: Annotated[str, StringConstraints(pattern=r"^(?:[0-9a-f]{40}|[0-9a-f]{64})$")]
    before_sha: Annotated[str, StringConstraints(pattern=r"^(?:[0-9a-f]{40}|[0-9a-f]{64})$")] | None = None
    boundaries: (
        Annotated[
            list[Annotated[str, StringConstraints(pattern=r"^(?:[0-9a-f]{40}|[0-9a-f]{64})$")]], Field(max_length=4)
        ]
        | None
    ) = None
    """A push's boundary commits (`agent_runner.github.push.boundaries`), the proof of the head's content; absent: the
    device could not name them, so the head has no proof."""
    base_sha: Annotated[str, StringConstraints(pattern=r"^(?:[0-9a-f]{40}|[0-9a-f]{64})$")] | None = None
    """The head of the default branch the walk of the boundaries passed over (`agent_runner.github.push.walked`): the
    boundaries count only while a kept answer of GitHub names it contained in the default branch since the last doubt
    (`hub.core_default_answer`, `agent_hub.automerge.heads`); absent: they prove nothing."""


class NoHead(Strict):
    """`{}`: the write named no listed core repository of the core organization, or moved nothing."""


class OperationTransitionBody(Strict):
    """`operation_transition` with the fields each state requires (contract `oneOf`); `written` only on `succeeded`
    (`agent_hub.automerge.heads`)."""

    operation_id: Uuid7
    state: Literal["executing", "succeeded", "failed", "expired"]
    error_code: OperationErrorCode | None = None
    retryable: bool | None = None
    result_event_id: Uuid7 | None = None
    written: WrittenHead | NoHead | None = None
    test_vm: Literal["waiting", "running"] | None = None
    """Only on `executing`, of a `test.run` the runner carries out on its own device (ADR-4759): whether the test waits
    for its VM or its command runs there now."""
    at: Time

    @model_validator(mode="after")
    def _fields_of_the_state(self) -> OperationTransitionBody:
        _absent_not_null(self, ("error_code", "retryable", "result_event_id", "written", "test_vm"))
        if self.test_vm is not None and self.state != "executing":
            raise ValueError("only an executing test names its VM")
        if self.written is not None and self.state != "succeeded":
            raise ValueError("only a succeeded write names its head")
        given = {name for name in ("error_code", "retryable", "result_event_id") if getattr(self, name) is not None}
        required, allowed = {
            "executing": (set(), set()),
            "succeeded": ({"result_event_id"}, {"result_event_id"}),
            "failed": ({"error_code", "retryable", "result_event_id"}, {"error_code", "retryable", "result_event_id"}),
            "expired": ({"error_code"}, {"error_code", "result_event_id"}),
        }[self.state]
        if not required <= given <= allowed:
            raise ValueError("fields do not fit the state")
        if self.state == "expired" and self.error_code not in ("hub_unreachable", "timeout"):
            raise ValueError("an expiry is hub_unreachable or timeout")
        return self


class UsageDelta(Strict):
    """The counters since the previous `usage` item of the session."""

    requests: Count
    input_tokens: Count
    output_tokens: Count
    cache_read_tokens: Count
    cache_write_tokens: Count
    thinking_tokens: Count
    cost_micro_usd: Count


MAX_PARTS = 100
"""The most requests one `usage` item names on its own (`UsageBody.parts`)."""


class UsagePart(Strict):
    """One request of a `usage` item that adds up several: when it was made and what it used."""

    at: Time
    delta: UsageDelta


MAX_CACHE_ROWS = 48
"""The most rows of `UsageBody.cache`: the combinations of gap, change of the subscription and lifetime."""


class UsageCacheRow(Strict):
    """The prompt cache measurement of the requests of a `usage` item that share a gap, a change of the subscription
    and a cache lifetime (contract change CACHE-LIFETIME): how many they are and their cache tokens."""

    gap: Literal["first", "lt5m", "5m_60m", "gt60m"]
    """The class of the time from the sending of the session's previous accepted request of the same model to the
    sending of this one."""
    subscription_changed: bool | None
    """Whether another subscription record served the request than that previous request of the same model; null when
    that is not known."""
    cache_ttl: Literal["none", "5m", "1h", "mixed"]
    """The cache lifetime the request asked for."""
    requests: Count
    cache_read_tokens: Count
    cache_write_tokens: Count
    cache_write_5m_tokens: Count
    cache_write_1h_tokens: Count


class UsageBody(Strict):
    """`usage`: counters to add, the latest context fill and the provider."""

    session_id: Uuid7
    delta: UsageDelta
    cost_basis: Literal["provider", "list_price", "subscription_equivalent"]
    context_used_tokens: Count
    context_window_tokens: Count
    last_provider: LabelText | None
    model: ModelId | None = None
    """The model of the request (KOR-31; an older runner omits it: the session's model counts)."""
    access_origin: Literal["own", "operator", "platform"] | None = None
    """Whose model access the request used (KOR-31, ADR-062, AUD-04 W10): `own` (the user's own subscription or API
    key), `operator` (an operator subscription, ADR-052) or `platform` (the platform key); an older runner omits it."""
    at: Time | None = None
    """When the request was made (selects the price list version; an older runner omits it)."""
    triggered_by: Uuid7 | None = None
    """The person whose turn made the request (ADR-083 section 2); null for several authors or none, absent from an
    older runner."""
    subscription_id: Uuid7 | None = None
    """The subscription record that served the request (ADR-103 section 1); null when the access was no subscription
    record or it is not known (`subscription_unknown`), absent from an older runner."""
    subscription_unknown: Literal[True] | None = None
    """A subscription may have served the request and the runner cannot say which (ADR-103 section 1; only towards a hub
    with `subscriptions.usage_unknown`): the access kind of the request is not known either."""
    parts: list[UsagePart] | None = Field(default=None, min_length=2, max_length=MAX_PARTS)
    """The requests `delta` adds up, each with its time (only towards a hub with `subscriptions.usage_parts`): whether a
    subscription was its owner's own is judged for each of them. Absent for a single request, where nothing is charged
    by the subscription, and from an older runner. They are exactly the item: their counters add up to `delta`, capped
    as the runner caps it, and the last one was made at `at`; else what is charged would not be what is counted."""
    cache: list[UsageCacheRow] | None = Field(default=None, min_length=1, max_length=MAX_CACHE_ROWS)
    """The prompt cache measurement of the requests of `delta` that carry one (only towards a hub with
    `subscriptions.usage_cache`; `agent_hub.subscriptions.cache`). Requests without one are in no row. Nothing of it is
    counted or charged: `delta` alone is."""

    @model_validator(mode="after")
    def _optional_not_null(self) -> UsageBody:
        _absent_not_null(self, ("subscription_unknown", "parts", "cache"))
        return self

    @model_validator(mode="after")
    def _parts_are_the_item(self) -> UsageBody:
        if self.parts is None:
            return self
        if self.at != self.parts[-1].at:
            raise ValueError("the item was made at the time of its last part")
        for name in UsageDelta.model_fields:
            total = sum(getattr(part.delta, name) for part in self.parts)
            if getattr(self.delta, name) != min(total, MAX_SAFE_INTEGER):
                raise ValueError("the parts do not add up to delta")
        return self


class RunUsageBody(Strict):
    """`run_usage` (ADR-2970): what a placed test run used of one model through its own grant of the central model relay
    since the previous item, reported by the executor that issued the grant (`agent_hub.central.runs.facts`)."""

    placement_id: Uuid7
    model: ModelId
    delta: UsageDelta
    cost_basis: Literal["provider", "list_price", "subscription_equivalent"]
    access_origin: Literal["own", "operator", "platform"]
    subscription_id: Uuid7 | None = None
    """The subscription record that served the requests (only towards a hub with `subscriptions.run_usage_records`)."""
    at: Time

    @model_validator(mode="after")
    def _optional_not_null(self) -> RunUsageBody:
        _absent_not_null(self, ("subscription_id",))
        return self


BEARER_IDS: dict[str, str] = {"session": "session_id", "workgroup": "wg_id", "device": "device_id", "mac": "mac_id"}
"""The id field each bearer kind of a `runtime` item names, and only that one (`contracts/outbox/objects.json`)."""
MAX_TICKS = 1000
"""The most measurements one `runtime` item combines; the runner ends an item there (`agent_runner.billing.meter`)."""
MeasuredTick = Annotated[list[Annotated[int, Field(ge=1, le=3_600_000)]], Field(min_length=2, max_length=2)]


class RuntimeBody(Strict):
    """`runtime` (KOR-31, ADR-062, ADR-477 section 7): the time a VM was held, from every device of billing api 2, and
    who bore it (`bearer_kind`, default `session`): a session (a platform device's item is also charged), a workgroup
    whose VM no session held, the pushing device for a VM no workgroup held (the warm pool), or a dedicated Mac no
    session held. The reserved capacity of every item is recorded for the USD equivalent (owner decision of
    2026-12-14: every consumption is computed)."""

    bearer_kind: Literal["session", "workgroup", "device", "mac"] = "session"
    session_id: Uuid7 | None = None
    wg_id: Uuid7 | None = None
    device_id: Uuid7 | None = None
    mac_id: Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9-]{1,62}$")] | None = None
    vm_class: Annotated[str, StringConstraints(pattern=r"^[A-Z][A-Z0-9]{0,15}$")] | None = None
    """The device's class as the runner reported it, a name of the form of a class (`agent_hub.vm_size.CLASS_FORMAT`,
    ADR-1085 D16); the hub reads it nowhere: it prices, charges and records by `hub.device.vm_class` (E-76)."""
    vm_id: Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9-]{1,62}$")]
    vm_kind: Literal["session", "work", "ci", "mac"]
    """`ci`: a CI VM (spec 16 section 17), priced by its packages like a work VM and booked to the session's task;
    `mac`: a dedicated Mac (ADR-325)."""
    size: Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_]{0,31}$")] | None = None
    """The size name of an item of an older runner (history, `agent_hub.vm_size.OLD_NAMES`); a runner of the VM
    packages names the capacity (`cpus`, `memory_mib`, `disk_gib`) instead and leaves it out. Never null; an item
    names the one or the other."""
    from_: Time = Field(alias="from")
    to: Time
    runtime_ms: Annotated[int, Field(ge=1, le=3_600_000)]
    triggered_by: Uuid7 | None = None
    """The person whose turn requested the VM (a work VM) or who acted while it was metered (a session VM; ADR-083
    section 2); null for several authors or none, absent from an older runner."""
    cpus: Annotated[int, Field(ge=1, le=1024)] | None = None
    memory_mib: Annotated[int, Field(ge=1, le=16_777_216)] | None = None
    disk_gib: Annotated[int, Field(ge=1, le=1_048_576)] | None = None
    """The VM's reserved capacity (ADR-477 section 7: the USD equivalent prices it); absent from an older runner and
    for a dedicated Mac, never null."""
    booking_id: Uuid7 | None = None
    """The workgroup's booking whose Mac the item measures (ADR-1106, `billing.api >= 4`,
    contracts/changes/MAC-BOOKING-RUNTIME.md): only on an item of a dedicated Mac that `names_booking`, absent for a
    Mac of no booking and from an older runner, never null (`agent_hub.billing.mac.booking_of`)."""
    names_booking: Literal[True] | None = None
    """`true` on every item of a dedicated Mac the runner metered towards a hub of `billing.api >= 4`: the item names
    its booking in `booking_id`, and one without it is a Mac of no booking. Absent on an item metered before (an older
    runner, or one that read `billing.api` 3), which the hub matches by workgroup and device as before; never false or
    null (`agent_hub.billing.mac.booking_of`)."""
    ticks: list[MeasuredTick] | None = Field(default=None, min_length=2, max_length=MAX_TICKS)
    """The measurements the item combines, `[length, share]` each in milliseconds, one after the other from `from` to
    `to` (`agent_hub.billing.ticks`, only towards a hub of `billing.api >= 5`). Absent for a single measurement and
    from an older runner. They are exactly the item: the shares add up to `runtime_ms`, the lengths to the interval
    (`agent_hub.billing.outbox.book_runtime`); else what is charged would not be what is counted."""

    @model_validator(mode="after")
    def _ticks_are_the_item(self) -> RuntimeBody:
        if self.ticks is not None:
            if any(share > length for length, share in self.ticks):
                raise ValueError("a tick's share is no longer than the tick")
            if sum(share for _length, share in self.ticks) != self.runtime_ms:
                raise ValueError("the shares of the ticks are the item's runtime")
        return self

    @model_validator(mode="after")
    def _optional(self) -> RuntimeBody:
        optional = (
            "bearer_kind",
            *BEARER_IDS.values(),
            "vm_class",
            "size",
            "cpus",
            "memory_mib",
            "disk_gib",
            "booking_id",
            "names_booking",
            "ticks",
        )
        _absent_not_null(self, optional)
        if self.size is None and self.cpus is None:
            raise ValueError("a runtime item names its size or its capacity")
        if (self.booking_id is not None or self.names_booking is not None) and self.vm_kind != "mac":
            raise ValueError("only a dedicated Mac names its booking")
        if self.booking_id is not None and self.names_booking is None:
            raise ValueError("an item that names its booking says so (names_booking)")
        named = {kind for kind, field in BEARER_IDS.items() if getattr(self, field) is not None}
        if named != {self.bearer_kind}:
            raise ValueError("a runtime item names exactly the id of its bearer")
        if self.bearer_kind != "session" and "triggered_by" in self.model_fields_set:
            raise ValueError("only a session bearer names triggered_by")
        if self.bearer_kind == "mac" and (self.vm_kind != "mac" or self.mac_id != self.vm_id):
            raise ValueError("a Mac bearer is the item's dedicated Mac")
        if self.bearer_kind in ("workgroup", "device") and self.vm_kind == "mac":
            raise ValueError("a dedicated Mac no session held is borne by the Mac")
        if self.bearer_kind == "workgroup" and self.vm_kind != "session":
            raise ValueError("a workgroup bears only its workgroup VM")
        return self

    @property
    def bearer_id(self) -> str:
        """The id of the item's bearer (the field `BEARER_IDS` names)."""
        return str(getattr(self, BEARER_IDS[self.bearer_kind]))


class QuotaWindow(Strict):
    """One quota window of a subscription owner."""

    window: Annotated[str, StringConstraints(pattern=r"^(five_hour|seven_day|weekly:[A-Za-z0-9._-]{1,64})$")]
    used_percent: Annotated[float, Field(ge=0, le=1000, allow_inf_nan=False)]
    resets_at: Time | None
    severity: Annotated[str, StringConstraints(pattern=r"^[a-z_]{1,32}$")] | None


class QuotaLimited(Strict):
    """The latest observed limit of the owner's subscription (KOR-50, ADR-081 section 6)."""

    at: Time
    until: Time | None
    readable: bool


class QuotaNeed(Strict):
    """What the subscription needs before it can be measured again (05-runner.md section 10.6a): the cause and what
    stops the platform (null: the platform logs it in again by itself)."""

    cause: Literal[
        "token_expiring", "token_expired", "token_refused", "renewal_failed", "address_unknown", "login_incomplete"
    ]
    blocker: Literal["mailbox_missing", "human_check", "login_failed", "manual"] | None
    version: Annotated[int, Field(ge=1)] | None = None
    """The version of the record the device opened (ADR-1892 section 6e): with `login_incomplete`, and only with it."""

    @model_validator(mode="after")
    def _version_of_the_removed(self) -> QuotaNeed:
        _absent_not_null(self, ("version",))
        if (self.cause == "login_incomplete") != (self.version is not None):
            raise ValueError("login_incomplete names the version of its record, no other cause does")
        return self


class QuotaCopy(Strict):
    """The very record a device measured (ADR-1892 section 6d): its ID and its signature, which no other stored version
    of any record has (`agent_hub.subscriptions.outcomes.of_former`)."""

    id: Uuid7
    sig: Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_-]{85}[AQgw]$")]


class QuotaBody(Strict):
    """`quota`: the windows of one owner as fetched by the device (each window at most once), or `unavailable: true`
    without windows when the usage endpoint refused the owner's token (KOR-05); either form may carry the latest
    observed limit (`limited`, KOR-50) and the subscription's need (`need`, only towards `subscriptions.api >= 4`). The
    third form is no reading: `unopened` names the version of `subscription_id` the device repeatedly could not open
    (only towards `subscriptions.renewal_claims`)."""

    owner_id: Uuid7
    subscription_id: Uuid7 | None = None
    """A further subscription of the owner (KOR-69, ADR-090 section 4); absent: the owner's primary record."""
    windows: list[QuotaWindow] = Field(default_factory=list, max_length=16)
    unavailable: Literal[True] | None = None
    unopened: Annotated[int, Field(strict=True, ge=1, le=2**31 - 1)] | None = None
    """The version of the record the elected device could not open (`agent_hub.usage.polling`)."""
    failure: (
        Literal["rate_limited", "unreachable", "provider_error", "invalid_answer", "no_windows", "unopened", "no_login"]
        | None
    ) = None
    """Why the measurement gave no reading (ADR-1892 section 6d, only towards `subscriptions.outcomes`), the third form
    beside windows and `unavailable`: it replaces no reading the hub holds (`agent_hub.subscriptions.outcomes`)."""
    fetched_at: Time
    limited: QuotaLimited | None = None
    account_ref: Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")] | None = None
    """The account behind the measured token (HOT-39, ADR-081 section 8); only with windows, and with
    `family` only towards `subscriptions.api >= 11`."""
    need: QuotaNeed | None = None
    """What the subscription needs (2026-12-01); absent: nothing, or an older runner."""
    family: Literal["openai"] | None = None
    """A subscription login of the second agent program (owner decision of 2026-12-14, only towards
    `subscriptions.api >= 8`): with `subscription_id` (only towards `subscriptions.api >= 10`) exactly that record of
    the owner, without it the one record a runner before that level reads; absent: the first program's records."""
    read_copy: QuotaCopy | None = None
    """The record the device measured (only towards `subscriptions.read_copies`), of either program."""

    @model_validator(mode="after")
    def _windows_once(self) -> QuotaBody:
        optional = ("subscription_id", "unavailable", "failure", "unopened", "limited", "account_ref", "need", "family")
        _absent_not_null(self, (*optional, "read_copy"))
        named = self.subscription_id
        if self.read_copy is not None and named is not None and self.read_copy.id != named:
            raise ValueError("the copy that was read is one of the record the item names")
        if self.unopened is not None:
            if self.model_fields_set != {"owner_id", "subscription_id", "unopened", "fetched_at"}:
                raise ValueError("an unopened record names itself, its version and the time alone")
            return self
        if self.failure is not None:
            others = (self.account_ref, self.limited, self.need, self.unavailable)
            if "windows" in self.model_fields_set or any(value is not None for value in others):
                raise ValueError("a failed measurement names only its cause")
            return self
        if self.account_ref is not None and self.unavailable is not None:
            raise ValueError("an unavailable quota names no account")
        if self.family is not None and (self.limited is not None or self.need is not None):
            raise ValueError("a reading of a family's login names no limit or need")
        # exactly one of the two forms of the contract: windows (at least one), or the marker without `windows`
        if ("unavailable" in self.model_fields_set) == ("windows" in self.model_fields_set) or (
            self.unavailable is None and not self.windows
        ):
            raise ValueError("a quota has windows or is unavailable")
        names = [window.window for window in self.windows]
        if len(set(names)) != len(names):
            raise ValueError("a window is listed twice")
        return self


SubscriptionName = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")]
KeyRef = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_-]{8,128}$")]
Envelope = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_-]+$", max_length=8192)]


class OperatorSubscription(Strict):
    """One operator subscription file of a platform device (KOR-50, ADR-081 section 6): its name, never a token."""

    name: SubscriptionName
    state: Literal["usable", "exhausted", "blocked", "deferred", "ignored"]
    readable: bool
    windows: list[QuotaWindow] = Field(max_length=16)
    limited_at: Time | None
    until: Time | None
    fetched_at: Time | None


class OperatorQuotaBody(Strict):
    """`operator_quota`: the complete snapshot of a platform device's operator subscriptions (names once each)."""

    at: Time
    subscriptions: list[OperatorSubscription] = Field(max_length=64)

    @model_validator(mode="after")
    def _names_once(self) -> OperatorQuotaBody:
        names = [entry.name for entry in self.subscriptions]
        if len(set(names)) != len(names):
            raise ValueError("a subscription is listed twice")
        return self


class DfxKeyStateBody(Strict):
    """`dfx_key_state`: whether the platform device can issue per-device DFX keys (ADR-081 section 7)."""

    issuer: bool


class DfxKeyIssuedBody(Strict):
    """`dfx_key_issued`: the sealed key of a request (the envelope is opaque to the hub; canonical b64u)."""

    request_id: Uuid7
    org_id: Uuid7
    device_id: Uuid7
    key_ref: KeyRef
    envelope: Envelope

    @model_validator(mode="after")
    def _canonical(self) -> DfxKeyIssuedBody:
        if not is_b64u(self.envelope):
            raise ValueError("the envelope is no canonical b64u")
        return self


class DfxKeyUsageBody(Strict):
    """`dfx_key_usage`: the provider's cumulative spend of one per-device key."""

    key_ref: KeyRef
    org_id: Uuid7
    device_id: Uuid7
    spent_micro_usd: Count
    at: Time


class SessionWaitBody(Strict):
    """`session_wait` (KOR-50, ADR-081 sections 3 and 4): the model-quota wait of a session (null clears it); with
    `cause: github_quota` the GitHub quota wait of its operations (HOT-52); with `cause: model_retry` when the platform
    continues a turn a model error ended (FIX-02 amendment 2026-12-11)."""

    session_id: Uuid7
    wait_until: Time | None
    dfx_choice: bool
    cause: Literal["model_quota", "github_quota", "model_retry"] = "model_quota"
    at: Time


class OrchestratorClaimBody(Strict):
    """`orchestrator_claim` (ADR-320 section 4): what the device measured of the claim of the session's orchestrator
    `pairing_id` in the session's VM - `claimed`, or `missing` with `kept` (the device keeps the orchestrator's state
    for a restore) - and `outcome`, the outcome of the device's last restore the hub ordered (null: none)."""

    session_id: Uuid7
    pairing_id: Uuid7
    claim: Literal["claimed", "missing"]
    kept: bool
    outcome: ErrorCode | None
    at: Time


class AccessObservationBody(Strict):
    """`access_observation` (ADR-818 section 6): the provider's answer to a request a session sent on the access of
    its order `seq` - a refused credential (`401`, `403`), a limit (`429`), the limit of the per-device DFX key (`402`)
    or a model the access does not cover (`model_not_in_plan`, then with `model`)."""

    session_id: Uuid7
    seq: Annotated[int, Field(ge=1, le=MAX_SAFE_INTEGER, strict=True)]
    status: Literal["401", "403", "429", "402", "model_not_in_plan"]
    model: ModelId | None = None
    retry_after: Annotated[int, Field(ge=0, le=999_999_999, strict=True)] | None = None
    """The provider's `Retry-After` of a `429` in seconds (FIX-02 amendment 2026-12-11), and only of a `429`."""
    record_version: Annotated[int, Field(ge=1, le=MAX_INT4, strict=True)] | None = None
    """The version of the subscription record the session's gateway was provisioned from, only with a `401`, `403`
    or `402` (ADR-818 section 6, amendment 2026-12-14): at most the record's `integer` column, and a version the hub
    does not hold blocks nothing (`agent_hub.models.limits`)."""
    at: Time

    @model_validator(mode="after")
    def _model_of_a_refused_model(self) -> AccessObservationBody:
        _absent_not_null(self, ("model", "retry_after", "record_version"))
        if (self.model is not None) != (self.status == "model_not_in_plan"):
            raise ValueError("model names the model of a refused model, and only that")
        if self.retry_after is not None and self.status != "429":
            raise ValueError("retry_after is the provider's wait of a 429, and only of that")
        if self.record_version is not None and self.status not in ("401", "403", "402"):
            raise ValueError("record_version names the record of a refused credential, and only that")
        return self


class AccessRefusedBody(Strict):
    """`access_refused` (ADR-818 section 5): the runner's own check refused the access order `seq` of a session, so
    it provisioned nothing for it. `reason`: `not_released` (the list of the device state does not release the
    subscription for the session's organization), `sealed_use` (the sealed use of the record does not allow it),
    `record_invalid` (the record does not verify), `token_expired`, `unreadable` (the record does not open on the
    device, or the token file is not the runner's own or not readable), `missing` (no such record, file or key),
    `order_invalid` (the order names nothing the runner can provision), `model_not_served` (the ordered access does
    not serve the session's model) or `logs_read` (an order outside the permitted provider families - DFX access, or
    from a runner older than 2026-12-23 an own access of the second program's family - for a task that has read
    production logs, or whose claim the hub refused, ADR-775 section 3)."""

    session_id: Uuid7
    seq: Annotated[int, Field(ge=1, le=MAX_SAFE_INTEGER, strict=True)]
    reason: Literal[
        "not_released",
        "sealed_use",
        "record_invalid",
        "token_expired",
        "unreadable",
        "missing",
        "order_invalid",
        "model_not_served",
        "logs_read",
    ]


class RelayKeyBody(Strict):
    """`relay_key` (ADR-538 section 3a): the public boot key the guest of a session named last (a start or resume
    answer, or a stale answer to a relay provisioning); the hub lists the session to the central executor for a grant
    sealed to it (`agent_hub.central.relay`)."""

    session_id: Uuid7
    boot_key: Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_-]{43}$")]
    at: Time


class CentralChannelBody(Strict):
    """`central_channel` (ADR-538 section 4b point 3): the URL of a central executor's archive channel, its setting
    `ARCHIVE_URL`; the hub keeps it as routing metadata of that executor (`agent_hub.central.channel`)."""

    url: Annotated[str, StringConstraints(pattern=r"^https://[!-~]+$", max_length=2048)]
    at: Time


class SessionReleaseBody(Strict):
    """`session_release` (ADR-631 sections 3 and 6): the device's answer to the release request of a main session."""

    session_id: Uuid7
    outcome: Literal["releasing", "cutting", "busy"]
    at: Time
    requested_at: Time
    """The release request's `requested_at`, echoed: the request this answer belongs to (ADR-631 section 3)."""
    prompt_event_id: Uuid7 | None = None
    """With `cutting` and only then: the queue prompt that started the cut turn (ADR-631 section 6 step 3)."""

    @model_validator(mode="after")
    def _cut_prompt(self) -> SessionReleaseBody:
        _absent_not_null(self, ("prompt_event_id",))
        if (self.outcome == "cutting") != (self.prompt_event_id is not None):
            raise ValueError("a cut names its prompt, and only a cut")
        return self


class ChildPromptBody(Strict):
    """`child_prompt` (ADR-631 section 7): an instruction of a child on another device than its parent, routed by the
    parent's device, or accepted or refused (with `code`) by the child's device (`agent_hub.operations.remote`)."""

    operation_id: Uuid7
    session_id: Uuid7
    step: Literal["routed", "accepted", "refused"]
    at: Time
    code: OperationErrorCode | None = None
    """Only with `refused`: why the child's device can never hand the instruction over."""

    @model_validator(mode="after")
    def _code_with_refused(self) -> ChildPromptBody:
        _absent_not_null(self, ("code",))
        if (self.step == "refused") != (self.code is not None):
            raise ValueError("a code comes exactly with step refused")
        return self


class VmQueueCounts(Strict):
    """The waiting VM starts of a device per kind (VM-QUEUE)."""

    session: Count
    work: Count
    ci: Count


class VmQueueEntry(Strict):
    """One waiting VM start (`contracts/outbox/objects.json#/$defs/vm_queue_entry`)."""

    kind: Literal["session", "work", "ci"]
    task_id: Uuid7 | None
    memory_mib: Count
    cpus: Annotated[int, Field(ge=1, le=1024)] | None
    since: Time
    reason: Literal["cpu", "memory", "disk", "macos", "turn"] | None
    hold: bool
    """A session the device refused: the hub places its next attempt, here or on another device."""


class VmQueue(Strict):
    """The VM start queue of a device sample (VM-QUEUE): counts per kind and the oldest 100 entries."""

    counts: VmQueueCounts
    entries: list[VmQueueEntry] = Field(max_length=100)


class VmAssignmentCheck(Strict):
    """The check a CI VM carries (`contracts/outbox/objects.json#/$defs/vm_assignment_check`): the runner's opaque
    check ID, the check's name and the head commit when the controller named it."""

    check_id: Annotated[str, StringConstraints(pattern=r"^ck-[0-9a-f]{12}$")]
    check: Annotated[str, StringConstraints(pattern=r"^[a-z0-9][a-z0-9_-]{0,39}$")]
    sha: Annotated[str, StringConstraints(pattern=r"^(?:[0-9a-f]{40}|[0-9a-f]{64})$")] | None = None


class VmAssignment(Strict):
    """What a work VM is assigned to (`contracts/outbox/objects.json#/$defs/vm_assignment`): its role (the scope the
    runner's own code set), its work image, whether a job runs in it now and, for a CI VM, its check."""

    role: Literal["task", "session", "run", "ci", "browser", "login"]
    executing: bool
    image: Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9][A-Za-z0-9._:+-]{0,99}$")] | None = None
    ci: VmAssignmentCheck | None = None


REAL_DECIMALS = 6
REAL_SAMPLE_FIELDS = (
    "cpu_ratio",
    "mem_psi_some_avg10",
    "mem_psi_some_avg60",
    "mem_psi_full_avg10",
    "mem_psi_full_avg60",
    "cpu_busy_ratio",
    "cpu_job_busy_ratio",
    "cpu_psi_some_avg10",
    "load1",
)
"""The float fields of `MetricSample` stored in `real` columns of `hub.metric_sample` (`MetricSample._real`)."""


GUEST_DISK_FIELDS = (
    "guest_root_total_bytes",
    "guest_root_used_bytes",
    "guest_root_avail_bytes",
    "guest_root_inodes_free",
    "guest_task_total_bytes",
    "guest_task_used_bytes",
    "guest_task_avail_bytes",
    "guest_task_inodes_free",
)
"""The guest's file systems of a VM or work VM sample (DISK-SERIES)."""
DEVICE_DISK_FIELDS = ("disk_avail_bytes", "host_work_total_bytes", "host_work_used_bytes", "host_work_avail_bytes")
"""The device's volume figures beside `disk_used_bytes` and `disk_limit_bytes` (DISK-SERIES): device samples only."""


def _guest_disk_consistent(sample: MetricSample) -> bool:
    """The guest figures follow their rules (`MetricSample._guest_disk`)."""
    figures = [getattr(sample, name) for name in GUEST_DISK_FIELDS]
    root = (sample.guest_root_total_bytes, sample.guest_root_used_bytes)
    task = (sample.guest_task_total_bytes, sample.guest_task_used_bytes)
    task_given = any(
        value is not None for value in (*task, sample.guest_task_avail_bytes, sample.guest_task_inodes_free)
    )
    read = sample.disk_guest_probe in ("ok", "task_unreadable")
    if any(value is not None for value in figures):
        if sample.entity_kind not in ("vm", "workvm") or not read or None in root:
            return False
        if task_given and (sample.entity_kind != "workvm" or None in task or sample.disk_guest_probe != "ok"):
            return False
    elif read:
        return False  # a read that names figures carries the root's
    for total, part in (
        (sample.guest_root_total_bytes, sample.guest_root_used_bytes),
        (sample.guest_root_total_bytes, sample.guest_root_avail_bytes),
        (sample.guest_task_total_bytes, sample.guest_task_used_bytes),
        (sample.guest_task_total_bytes, sample.guest_task_avail_bytes),
    ):
        if total is not None and part is not None and part > total:
            return False
    return True


def _device_volume_consistent(sample: MetricSample) -> bool:
    """A device's volume figures are at most their totals and its work volume comes whole."""
    work = (sample.host_work_total_bytes, sample.host_work_used_bytes, sample.host_work_avail_bytes)
    if any(value is not None for value in work) and None in work:
        return False
    for total, part in (
        (sample.disk_limit_bytes, sample.disk_avail_bytes),
        (sample.host_work_total_bytes, sample.host_work_used_bytes),
        (sample.host_work_total_bytes, sample.host_work_avail_bytes),
    ):
        if total is not None and part is not None and part > total:
            return False
    return True


class MetricSample(Strict):
    """One raw metric sample (02-data-model.md section 2.8)."""

    entity_kind: Literal["device", "vm", "session", "workvm"]
    entity_id: Annotated[
        str,
        StringConstraints(
            pattern=r"^(w?vm-[0-9a-f]{8}|[0-9a-f]{8}-[0-9a-f]{4}-7[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12})$"
        ),
    ]
    session_id: Uuid7 | None = None
    """Work VMs only (KOR-29): the session the work VM belongs to."""
    ts: Time
    cpu_ratio: Annotated[float, Field(ge=0, allow_inf_nan=False)] | None
    mem_used_bytes: Count | None
    mem_limit_bytes: Count | None
    disk_used_bytes: Count | None
    disk_limit_bytes: Count | None
    net_rx_bytes: Count | None
    net_tx_bytes: Count | None
    uptime_seconds: Count | None
    reachable: bool
    state: StateText
    free_vm_slots: Count | None = None
    """An older runner's count of VM slots: checked and dropped, so its queued samples are never refused
    (contracts/changes/VM-SLOTS.md)."""
    free_mem_bytes: Count | None
    cpus: Annotated[int, Field(strict=True, ge=1, le=1024)] | None = None
    """VMs and work VMs only (platform overview): the configured vCPUs."""
    # memory inside a VM or work VM and its light (08-monitoring.md section 1.1), all optional
    guest_mem_total_bytes: Count | None = None
    guest_mem_available_bytes: Count | None = None
    mem_reserve_bytes: Count | None = None
    swap_total_bytes: Count | None = None
    mem_psi_some_avg10: Psi | None = None
    mem_psi_some_avg60: Psi | None = None
    mem_psi_full_avg10: Psi | None = None
    mem_psi_full_avg60: Psi | None = None
    oom_kills: Count | None = None
    mem_state: Literal["ok", "tight", "full"] | None = None
    mem_alarms: list[Literal["reserve", "pressure", "oom"]] | None = Field(default=None, max_length=3)
    # CPU-HEALTH: optional (an older runner sends none of them), measured inside the guest of a VM or work VM
    cpu_busy_ratio: Ratio | None = None
    cpu_job_busy_ratio: Ratio | None = None
    cpu_psi_some_avg10: Psi | None = None
    cpu_psi_some_total_usec: Count | None = None
    load1: Annotated[float, Field(ge=0, le=1_000_000, allow_inf_nan=False)] | None = None
    cpu_probe: Literal["ok", "unavailable"] | None = None
    # DISK-SERIES (#1865): optional (an older runner sends none), the status of each disk read and the guest's file
    # systems of a VM or work VM (`agent_runner.metrics.guestdisk`)
    disk_host_probe: Literal["ok", "no_permission", "not_running", "failed"] | None = None
    disk_guest_probe: Literal["ok", "task_unreadable", "not_running", "timeout", "failed", "no_channel"] | None = None
    disk_avail_bytes: Count | None = None
    host_work_total_bytes: Count | None = None
    host_work_used_bytes: Count | None = None
    host_work_avail_bytes: Count | None = None
    guest_root_total_bytes: Count | None = None
    guest_root_used_bytes: Count | None = None
    guest_root_avail_bytes: Count | None = None
    guest_root_inodes_free: Count | None = None
    guest_task_total_bytes: Count | None = None
    guest_task_used_bytes: Count | None = None
    guest_task_avail_bytes: Count | None = None
    guest_task_inodes_free: Count | None = None
    vm_queue: VmQueue | None = None
    """Device samples only (VM-QUEUE): the device's VM start queue."""
    purpose: Literal["work", "test_run", "ci"] | None = None
    """Work VM samples only (ADR-1836): what the work VM is for, by the scope the runner's own executors set."""
    assignment: VmAssignment | None = None
    """Work VM samples only (contracts/changes/FLEET-ASSIGNMENT.md): what the work VM is assigned to now."""

    @field_validator(*REAL_SAMPLE_FIELDS)
    @classmethod
    def _real(cls, value: float | None) -> float | None:
        """Round to `REAL_DECIMALS`: a guest (root in a work VM can forge `/proc`) may send a tiny float such as 1e-50,
        which a `real` column refuses (the whole `metrics` item would be refused) or keeps as a subnormal whose
        average underflows in the rollup; rounded it is 0.0."""
        return None if value is None else round(value, REAL_DECIMALS)

    @model_validator(mode="after")
    def _guest_disk(self) -> MetricSample:
        """The disk reads (DISK-SERIES, #1865). A reading that breaks its rules - guest figures without an `ok` or
        `task_unreadable` read, a root without its total and used bytes, a task volume outside a work VM or without its
        own read, used or available bytes above the total, a device volume's figures on another entity - is not stored
        as a figure: its disk fields become a gap on this sample alone (with the status `failed` on a VM or work VM, no
        status on another kind), and the sample with its
        CPU and RAM and the rest of the item are kept (one bad reading never costs a batch). Only the status fields of
        another kind than a VM are refused, as a wrong form."""
        if self.disk_guest_probe is not None and self.entity_kind not in ("vm", "workvm"):
            raise ValueError("only a VM or work VM sample has a guest read")
        if not _guest_disk_consistent(self):
            for name in GUEST_DISK_FIELDS:
                object.__setattr__(self, name, None)
            # a VM's reading is a gap with its reason; another kind has no guest read at all (the contract: null)
            vm = self.entity_kind in ("vm", "workvm")
            object.__setattr__(self, "disk_guest_probe", "failed" if vm else None)
        if self.entity_kind != "device" or not _device_volume_consistent(self):
            given = any(getattr(self, name) is not None for name in DEVICE_DISK_FIELDS)
            for name in DEVICE_DISK_FIELDS:
                object.__setattr__(self, name, None)
            # a device's dropped volume figures are a gap of its host read, never an `ok` read without its figures
            if self.entity_kind == "device" and given:
                object.__setattr__(self, "disk_host_probe", "failed")
        if self.entity_kind == "session":
            # a session has no host read of a disk (the contract: null), whatever a runner sends
            object.__setattr__(self, "disk_host_probe", None)
        return self

    @model_validator(mode="after")
    def _id_of_the_kind(self) -> MetricSample:
        if (self.entity_kind == "vm") != self.entity_id.startswith("vm-"):
            raise ValueError("the entity ID does not fit the entity kind")
        if (self.entity_kind == "workvm") != self.entity_id.startswith("wvm-"):
            raise ValueError("the entity ID does not fit the entity kind")
        if (self.entity_kind == "workvm") != (self.session_id is not None):
            raise ValueError("a work VM sample names its session, no other sample does")
        if self.cpus is not None and self.entity_kind not in ("vm", "workvm"):
            raise ValueError("only a VM or work VM sample names its vCPUs")
        memory = [self.guest_mem_total_bytes, self.guest_mem_available_bytes, self.mem_reserve_bytes, self.mem_state]
        if any(value is not None for value in memory):
            if self.entity_kind not in ("vm", "workvm"):
                raise ValueError("only a VM or work VM sample has memory inside a VM")
            if any(value is None for value in memory) or self.mem_alarms is None:
                raise ValueError("the memory inside a VM comes with its total, available, reserve, light and alarms")
            if len(set(self.mem_alarms)) != len(self.mem_alarms):
                raise ValueError("each memory alarm at most once")
            available, total = self.guest_mem_available_bytes, self.guest_mem_total_bytes
            if available is not None and total is not None and available > total:
                raise ValueError("the memory available inside a VM is at most its total")
        elif self.mem_alarms is not None or any(
            value is not None
            for value in (
                self.swap_total_bytes,
                self.mem_psi_some_avg10,
                self.mem_psi_some_avg60,
                self.mem_psi_full_avg10,
                self.mem_psi_full_avg60,
                self.oom_kills,
            )
        ):
            raise ValueError("the parts of the memory inside a VM come only with its light")
        if self.vm_queue is not None and self.entity_kind != "device":
            raise ValueError("only a device sample carries the VM start queue")
        if self.purpose is not None and self.entity_kind != "workvm":
            raise ValueError("only a work VM sample names its purpose")
        self._assignment_fits()
        return self

    def _assignment_fits(self) -> None:
        """FLEET-ASSIGNMENT: only a work VM sample names an assignment, and only a CI VM's names a check."""
        if self.assignment is None:
            return
        if self.entity_kind != "workvm":
            raise ValueError("only a work VM sample names its assignment")
        if self.assignment.ci is not None and self.assignment.role != "ci":
            raise ValueError("only the VM of a CI check names a check")


class MetricsBody(Strict):
    """`metrics`: 1 to 1000 samples that name at most `METRICS_WORKVMS` distinct work VMs."""

    samples: list[MetricSample] = Field(min_length=1, max_length=1000)

    @model_validator(mode="after")
    def _workvms(self) -> MetricsBody:
        named = {sample.entity_id for sample in self.samples if sample.entity_kind == "workvm"}
        if len(named) > METRICS_WORKVMS:
            raise ValueError("the item names more work VMs than one push may lock")
        return self


METRICS_WORKVMS = 256
"""The most distinct work VMs one `metrics` item names (`agent_hub.outbox.process.WORKVM_CAP`, the same number)."""


JOB_MEMORY_POINTS = 4320
JobMemoryPoint = Annotated[list[int | float | None], Field(min_length=6, max_length=6)]
"""`[offset_ms, job_bytes, available_bytes, psi_some_avg10, psi_full_avg10, job_cpu_usec]`; every value but the offset
null: a missed point. The model checks each position (`_point_ok`): a count, two counts or null, two memory pressure
shares in percent 0..100 or null, a count or null (the job's CPU time so far)."""


def _point_ok(point: list[int | float | None]) -> bool:
    offset, job, available, some, full, cpu = point
    counts_ok = all(
        value is None or (type(value) is int and 0 <= value <= MAX_SAFE_INTEGER) for value in (job, available, cpu)
    )
    percents_ok = all(value is None or (type(value) is not bool and 0 <= value <= 100) for value in (some, full))
    return type(offset) is int and 0 <= offset <= MAX_SAFE_INTEGER and counts_ok and percents_ok


class JobDiskKind(Strict):
    """What ended on the VM's virtual disks during a job, and its slowest reading (null when nothing ended)."""

    count: Count
    total_ms: Count
    slowest_ms: Count | None
    slowest_at_ms: Count | None

    @model_validator(mode="after")
    def _agrees(self) -> JobDiskKind:
        if self.slowest_ms is None or self.slowest_at_ms is None:
            agrees = self.slowest_ms == self.slowest_at_ms and self.count == self.total_ms == 0
        else:
            agrees = self.count > 0 and self.slowest_ms <= self.total_ms
        if not agrees:
            raise ValueError("count, total and slowest reading contradict each other")
        return self


JOB_DISK_SLOW_MS = 100
"""The mean time from which a second counts as slow (`DISK_SLOW_MS` of the job helper)."""


class JobDisk(Strict):
    """The disk record of a job (JOB-DISK): its flushes, its writes, the seconds in which one of them was slow and the
    longest time in which requests waited at a disk and none ended."""

    flushes: JobDiskKind
    writes: JobDiskKind
    slow_seconds: Count
    stall_ms: Count | None
    stall_at_ms: Count | None

    @model_validator(mode="after")
    def _agrees(self) -> JobDisk:
        slowest = max(self.flushes.slowest_ms or 0, self.writes.slowest_ms or 0)
        if (self.slow_seconds > 0) != (slowest >= JOB_DISK_SLOW_MS):
            raise ValueError("slow seconds without a slow reading, or the other way round")
        if (self.stall_ms is None) != (self.stall_at_ms is None):
            raise ValueError("a stall and its moment come together")
        return self

    def within(self, length_ms: int) -> bool:
        """Every moment and the slow seconds lie within a job of `length_ms`."""
        moments = (
            self.flushes.slowest_at_ms or 0,
            self.writes.slowest_at_ms or 0,
            (self.stall_ms or 0) + (self.stall_at_ms or 0),
            self.slow_seconds * 1000 - 1000,
        )
        return max(moments) <= length_ms


class JobMemoryBody(Strict):
    """`job_memory` (JOB-TIMELINE): the memory and CPU timeline of one ended job of a work VM, offsets rising."""

    job_id: Annotated[str, StringConstraints(pattern=r"^j-[0-9a-f]{12}$")]
    run_id: Annotated[str, StringConstraints(pattern=r"^tr-[0-9a-f]{12}$")] | None
    workvm_id: Annotated[str, StringConstraints(pattern=r"^wvm-[0-9a-f]{8}$")]
    session_id: Uuid7
    started_at: Time
    ended_at: Time
    interval_ms: Annotated[int, Field(ge=1, le=3_600_000)]
    step_ms: Int4Positive
    peak_bytes: Count | None
    oom_kills: Count | None
    samples: list[JobMemoryPoint] = Field(max_length=JOB_MEMORY_POINTS)
    disk: JobDisk | None = None

    @model_validator(mode="after")
    def _ordered(self) -> JobMemoryBody:
        if self.step_ms < self.interval_ms or self.ended_at < self.started_at:
            raise ValueError("the step is shorter than the interval or the job ends before it starts")
        if not all(_point_ok(point) for point in self.samples):
            raise ValueError("a point breaks its format")
        offsets = [cast(int, point[0]) for point in self.samples]  # every offset is an int (`_point_ok`)
        if offsets != sorted(offsets):
            raise ValueError("the offsets of the points do not rise")
        if self.disk is not None and not self.disk.within((offsets[-1] if offsets else 0) + self.step_ms):
            raise ValueError("a moment of the disk record lies outside the job")
        return self


class WrapBody(Strict):
    """`wrap`: one key wrap, checked by the wrap rules (W3)."""

    wrap: dict[str, Any]


# --- audit details (contracts/audit/<action>.json for the actions of enums/outbox-audit-actions.json) ----------------


class HookDenied(Strict):
    tool: Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_.:-]+$", min_length=1, max_length=128)]
    rule: Annotated[int, Field(ge=2, le=6)]


class ReadCount(Strict):
    """`contracts/audit/read.session.<tool>.json`: the workgroup read and the person of the turn (ADR-089 section 4)."""

    result_count: Count
    read_wg_id: Uuid7 | None = None
    triggered_by: Uuid7 | None = None


class PingDelivered(Strict):
    ping_id: Uuid7
    kind: Literal["whiteboard.entry", "subagent.finished", "operation.finished"]
    via: Literal["hook", "tool"]


class PromptRefused(Strict):
    reason: Literal["unregistered", "delivery_failed"]


class ProviderOutsideAllowlist(Strict):
    provider: Annotated[str, StringConstraints(pattern=r"^[ -~]+$", min_length=1, max_length=64)]
    model: ModelId


class InboundRejected(Strict):
    source: Literal["event", "log", "platform_log", "wrap", "request", "assignment", "setting", "credential"]
    code: ErrorCode


class LogMismatch(Strict):
    verified_seq: Count
    offered_seq: Count


class RunnerAlert(Strict):
    alert: Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_]*$", min_length=1, max_length=64)]
    value: Count | None
    names: (
        Annotated[str, StringConstraints(pattern=r"^[A-Z][A-Z0-9_]*(,[A-Z][A-Z0-9_]*)*$", min_length=1, max_length=256)]
        | None
    ) = None
    """`config_moved` (ADR-820): the former settings the device still sets, by name; absent for other alerts."""

    @model_validator(mode="after")
    def _optional(self) -> RunnerAlert:
        _absent_not_null(self, ("names",))
        return self


class ContextRestored(Strict):
    object_id: Uuid7
    workspace: Literal["full", "partial", "omitted", "empty", "git", "git_unsaved"]
    stale: bool
    moved: Literal["golden"] | None = None
    unsaved: Count | None = None
    """The files git did not hold (`git`/`git_unsaved`, ADR-072 addendum 2026-12-12); null: not counted."""

    @model_validator(mode="after")
    def _optional(self) -> ContextRestored:
        _absent_not_null(self, ("moved",))
        return self


class NoDetail(Strict):
    """An empty detail (`contracts/common.json#/$defs/empty`)."""


class ContextFallback(Strict):
    reason: Literal[
        "context_missing",
        "context_invalid",
        "context_unavailable",
        "version_incompatible",
        "restore_failed",
        "model_family_changed",
        "context_overflow",
    ]


class OperatorGithubUsers(Strict):
    count: Count
    added: Count
    removed: Count


ModelAccessKind = Literal["subscription", "api_key", "platform", "operator"]


class ModelSwitched(Strict):
    from_access: ModelAccessKind
    to_access: ModelAccessKind
    from_model: ModelId | None
    to_model: ModelId | None
    cause: Literal["exhausted", "unusable", "released", "renewed", "model_unavailable"]
    until: Time | None


class MailRead(Strict):
    """`mail.read` (ADR-099 section 7): a session read a mailbox - counts and times only, never content."""

    operation_id: Uuid7
    owner_id: Uuid7
    folder: Literal["inbox", "spam", "all"]
    count: Annotated[int, Field(ge=0, le=20)]
    waited_seconds: Annotated[int, Field(ge=0, le=330)]
    timed_out: bool
    result: Literal["ok", "not_found", "upstream_error", "timeout", "rights_denied", "hub_unreachable"]


class MailWrite(Strict):
    """`mail.write` (ADR-904 stage S2a): a session drafted, sent or labelled mail in a mailbox - which of the three,
    the number of recipients and the outcome, never an address, the subject, the body, a flag or a folder."""

    operation_id: Uuid7
    owner_id: Uuid7
    action: Literal["draft", "send", "label"]
    recipients: Annotated[int, Field(ge=0, le=50)]
    result: Literal[
        "ok", "params_invalid", "rights_denied", "not_found", "upstream_error", "timeout", "hub_unreachable"
    ]


class DfxRead(Strict):
    """`dfx.read` (ADR-110 section 6): a session queried the DFX debug endpoint - table, a filter summary of columns
    and operators, the number of rows and the outcome, never a value."""

    operation_id: Uuid7
    owner_id: Uuid7
    table: Annotated[str, StringConstraints(pattern=r"^[a-z_][a-z0-9_]{0,63}$")]
    filter: Annotated[str, StringConstraints(pattern=r"^[ -~]{0,256}$")]
    rows: Annotated[int, Field(ge=0, le=10000)]
    result: Literal["ok", "params_invalid", "limit_exceeded", "switched_off", "upstream_error", "timeout"]


_PAGES_ID = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")]


class CloudflarePages(Strict):
    """`cloudflare.pages` (ADR-524 section 6): a session deployed to Cloudflare Pages or rolled production back with
    the task owner's token - project, commit, deployments, digest, smoke test and outcome; never the token or the
    account."""

    operation_id: Uuid7
    owner_id: Uuid7
    kind: Literal["deploy", "rollback"]
    project: Annotated[str, StringConstraints(pattern=r"^[a-z0-9][a-z0-9-]{0,57}$")]
    commit_hash: Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{40}$")] | None
    deployment_id: _PAGES_ID | None
    previous_deployment_id: _PAGES_ID | None
    digest: Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")] | None
    smoke: Literal["ok", "failed"] | None
    result: Literal["ok", "params_invalid", "not_found", "upstream_error", "timeout", "workvm_unavailable"]


class VaultWebRequest(Strict):
    """`vault.web_request` (ADR-904 stage S1b): a session made an HTTPS request with an agent vault item - the
    item's scope, method, host, status, bytes read and outcome; never the secret, a header, the path or the body."""

    operation_id: Uuid7
    scope: Literal["cred", "wg", "org"]
    method: Literal["GET", "HEAD", "POST", "PUT", "PATCH", "DELETE"]
    host: Annotated[str, StringConstraints(pattern=r"^[a-z0-9.-]{0,253}$")]
    status: Annotated[int, Field(ge=100, le=999)] | None
    bytes: Annotated[int, Field(ge=0, le=1_048_576)]
    result: Literal["ok", "params_invalid", "rights_denied", "not_found", "upstream_error", "timeout"]


class VaultSsh(Strict):
    """`vault.ssh` (ADR-904 stage S1d): an SSH key of the agent vault was forwarded into a work VM job as an SSH agent
    connection - the job, the item's scope, the count of the owner's host entries, the job's agent connections, the
    signatures the key made and the ones refused, and how the forwarding ended; never the key, a host or a command."""

    job_id: Annotated[str, StringConstraints(pattern=r"^j-[0-9a-f]{12}$")]
    scope: Literal["cred", "wg", "org"]
    hosts: Annotated[int, Field(ge=0, le=64)]
    connections: Count
    signatures: Count
    refused: Count
    result: Literal["ended", "stopped", "not_started", "refused", "broken"]


class VaultTelegram(Strict):
    """`vault.telegram` (ADR-904 stage S2b): a session read or sent with the owner's Telegram account - the item's
    scope, find or send, the number of chats or messages answered or sent and the outcome; never a chat, a name, a
    username, a phone number or a text."""

    operation_id: Uuid7
    scope: Literal["cred", "wg", "org"]
    action: Literal["find", "send"]
    count: Annotated[int, Field(ge=0, le=50)]
    result: Literal["ok", "params_invalid", "rights_denied", "not_found", "limit_exceeded", "upstream_error", "timeout"]


class Continued(Strict):
    """`session.continued` (HOT-28): the runner continued an interrupted turn itself; the person of that turn."""

    cause: Literal["credit", "model"]
    continuation_id: Uuid7
    """The continuation prompt's ID; a detail key never names a prompt (`agent_hub.audit.chain`, HOT-41)."""
    triggered_by: Uuid7 | None


class CiJob(Strict):
    """`ci.job` (spec 16 section 18.1): one step of the platform's own checks of a pull request head, or of the image
    build of a branch head for a build rule (ADR-865 section 2, spec 16 section 18.8: event `push`, basis
    `repository_task`, under the repository's fixed task); IDs and closed codes only."""

    stage: Literal["accepted", "refused", "ended"]
    event: Annotated[str, StringConstraints(pattern=r"^[a-z_]{1,64}$")]
    basis: Literal["pull_request", "commit_pull_request", "repository_task"] | None
    reason: Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_]{0,63}$")] | None
    result: Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_]{0,31}$")] | None
    size: Literal["standard", "large", "xlarge"] | None = None
    """The size name of a row of an older runner (history); a runner of the VM packages leaves it out (or sends null)
    and sends `cpus`."""
    duration_ms: Count | None
    workvm_id: Annotated[str, StringConstraints(pattern=r"^wvm-[0-9a-f]{8}$")] | None
    job_id: Annotated[str, StringConstraints(pattern=r"^j-[0-9a-f]{12}$")] | None = None
    """The check's job in its work VM (JOB-TIMELINE: its timeline); absent from older runners."""
    cpus: Annotated[int, Field(ge=1, le=16)] | None = None
    """The cores of the check's VM, a size of its device's class (16 on M5; 13-work-vm.md section 2); absent from older
    runners and where `size` is null for
    another reason (no VM yet), never null."""
    check_id: Annotated[str, StringConstraints(pattern=r"^ck-[0-9a-f]{12}$")] | None = None
    """The row's log reference (stage `ended`): the check whose `ci.check` event of the task holds its state and, for a
    red check, the masked failure tail (ADR-080 clarification of 2026-12-16); absent from older controllers and from a
    check that never started, never null."""

    @model_validator(mode="after")
    def _optional(self) -> CiJob:
        _absent_not_null(self, ("cpus", "check_id"))
        if self.cpus is not None and self.cpus not in vm_size.ALL_SIZES:
            raise ValueError("cpus is no size of a class")  # `common.json#/$defs/vm_cpus` (ADR-1085 D1, D15)
        return self


class PrMissing(Strict):
    """`session.pr_missing` (contracts/changes/DRAFT-PR.md): the session's task made its first change of a repository
    without a pull request its guest knew; `since` is that change - never a repository, branch or path."""

    since: Time


class ContextFact(Strict):
    """`session.context_fact` (ADR-064 section 1a): a fact of the session's conversation the runner carries from its
    guest - the provider refused a request as too long, a compaction started or finished, a turn failed or finished,
    or (answered) the provider accepted a request of the agent's own loop again (a usage with context_answered) - and
    the time of the guest's record, by which the hub orders them; never the message or the conversation."""

    fact: Literal["overflow", "compaction_started", "compaction_finished", "turn_failed", "turn_finished", "answered"]
    at: Time


class TargetMoved(Strict):
    """`session.target_moved` (ADR-497, ADR-1316 P9b decision D-5): the final text of a main session's turn matched the
    hub's moved-target rule in its guest; `rule` the version the guest applied, `at` the time of its idle record -
    never the text."""

    rule: Annotated[int, Field(ge=1, le=2_147_483_647)]
    at: Time


class StoppedEarly(Strict):
    """`session.stopped_early` (#2194): the final text of a main session's turn matched the hub's early-stop rule in
    its guest - a question in plain text, an announced next step or open work (`cause`); `rule` the version the guest
    applied, `at` the time of its idle record, `turn` the runner's number of that turn (#2310) - never the text."""

    rule: Annotated[int, Field(ge=1, le=2_147_483_647)]
    cause: Literal["question", "announced", "open"]
    at: Time
    turn: Annotated[int, Field(ge=1, le=2_147_483_647)] | None = None
    """The runner's number of the reported turn (`runner.session_turn`, contracts/changes/EARLY-STOP-TURN.md); absent
    from a runner before #2310, never null."""

    @model_validator(mode="after")
    def _optional(self) -> StoppedEarly:
        _absent_not_null(self, ("turn",))
        return self


class TurnChecked(Strict):
    """`session.turn_checked` (ADR-4681 section 7): the guest of a main session applied the hub's early-stop rule to
    the final text of the turn that just ended and found no early stop; `rule` the version it applied, `scope` whether
    the last instruction of a person asked for work or only for an answer - never the text."""

    rule: Annotated[int, Field(ge=1, le=2_147_483_647)]
    scope: Literal["work", "only"] | None = None
    """Absent from an older guest or runner (contracts/changes/ADR-4681-early-stop-settled.md), never null."""

    @model_validator(mode="after")
    def _optional(self) -> TurnChecked:
        _absent_not_null(self, ("scope",))
        return self


class SessionRest(Strict):
    """`session.rest` (ADR-4681 section 8): what a device proves about a main session whose turn ended - whether git
    holds every file of it (`workspace`), whether a terminal is attached (`terminal`) and how many terminals it had
    until then (`attaches`) - never a path or a name."""

    workspace: Literal["git", "git_unsaved", "unknown"]
    terminal: bool
    attaches: Annotated[int, Field(ge=0, le=2_147_483_647)] | None = None
    """Absent from a runner that does not count them (contracts/changes/ADR-4681-session-rest.md), never null."""

    @model_validator(mode="after")
    def _optional(self) -> SessionRest:
        _absent_not_null(self, ("attaches",))
        return self


class TaskWiped(Strict):
    """`runner.task_wiped` (ADR-776): the device removed what a closed task left on it (`ok`) or an attempt failed
    (`failed`, retried); counts and a closed code only - never a path, a name or content."""

    rows: Count
    entries: Count
    bytes: Count
    guest: Count
    guest_left: Count
    attempts: Annotated[int, Field(ge=1, le=1_000_000)]
    reason: Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_]{0,63}$")] | None


SkillErrorCode = Literal[
    "settings_unreadable",
    "github_not_connected",
    "source_unreachable",
    "source_not_found",
    "tree_truncated",
    "manifest_invalid",
    "path_invalid",
    "symlink",
    "skill_invalid",
    "size_exceeded",
    "guest_outdated",
]
"""`skill_error` of `contracts/common.json` (ADR-433 section 5)."""


class SessionSkills(Strict):
    """`session.skills` (ADR-433 section 5): the organization's skill set of one start of a session - the commit it was
    pinned to, the setting's event ID and the number of skills, or the error; never the source itself."""

    outcome: Literal["loaded", "failed"]
    origin: Literal["org", "wg"]
    sha: Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{40}$")] | None
    setting: Uuid7 | None
    skills: Count
    error: SkillErrorCode | None


AUDIT_DETAILS: dict[str, type[Strict]] = {
    "hook.denied": HookDenied,
    **{action: ReadCount for action in OUTBOX_AUDIT_ACTIONS if action.startswith("read.session.")},
    "ping.delivered": PingDelivered,
    "session.prompt_refused": PromptRefused,
    "model.provider_outside_allowlist": ProviderOutsideAllowlist,
    "runner.inbound_rejected": InboundRejected,
    "runner.log_rollback": LogMismatch,
    "runner.log_fork": LogMismatch,
    "runner.alert": RunnerAlert,
    "session.context_restored": ContextRestored,
    "session.context_fallback": ContextFallback,
    "runner.operator_github_users": OperatorGithubUsers,
    "session.model_switched": ModelSwitched,
    "session.prompt_withdrawn": NoDetail,
    "mail.read": MailRead,
    "mail.write": MailWrite,
    "dfx.read": DfxRead,
    "cloudflare.pages": CloudflarePages,
    "vault.web_request": VaultWebRequest,
    "vault.ssh": VaultSsh,
    "vault.telegram": VaultTelegram,
    "session.continued": Continued,
    "ci.job": CiJob,
    "session.pr_missing": PrMissing,
    "session.context_fact": ContextFact,
    "session.target_moved": TargetMoved,
    "session.stopped_early": StoppedEarly,
    "session.turn_checked": TurnChecked,
    "session.rest": SessionRest,
    "runner.task_wiped": TaskWiped,
    "session.skills": SessionSkills,
}


CI_JOB_TARGET = re.compile(r"ci:[0-9a-f]{24}(?::[0-9a-f]{8})?")
"""The target of `ci.job` (spec 16 section 18.1): an opaque keyed ID of a head or check, never a pull request number,
commit or check name."""


class AuditBody(Strict):
    """`audit`: one runner-side audit row of the closed list; the detail is checked against its action's schema."""

    action: Literal[
        "hook.denied",
        "read.session.get_context",
        "read.session.list_workgroups",
        "read.session.list_members",
        "read.session.list_tasks",
        "read.session.get_task",
        "read.session.get_task_messages",
        "read.session.get_whiteboard",
        "read.session.get_notifications",
        "read.session.get_operation",
        "read.session.list_operations",
        "read.session.get_usage",
        "read.session.list_audit",
        "read.session.list_workgroup_operations",
        "read.session.get_metrics",
        "read.session.get_subagent_result",
        "ping.delivered",
        "session.prompt_refused",
        "session.prompt_withdrawn",
        "model.provider_outside_allowlist",
        "runner.inbound_rejected",
        "runner.log_rollback",
        "runner.log_fork",
        "runner.alert",
        "session.context_restored",
        "session.context_fallback",
        "runner.operator_github_users",
        "session.model_switched",
        "mail.read",
        "dfx.read",
        "session.continued",
        "ci.job",
        "session.pr_missing",
        "runner.task_wiped",
        "cloudflare.pages",
        "session.skills",
        "vault.web_request",
        "session.context_fact",
        "session.target_moved",
        "session.stopped_early",
        "session.turn_checked",
        "session.rest",
        "vault.ssh",
        "vault.telegram",
        "mail.write",
        "read.session.read_skill",
    ]
    result: Literal["ok", "denied", "rejected", "duplicate", "failed"]
    task_id: Uuid7 | None = None
    session_id: Uuid7 | None = None
    target_kind: Annotated[str, StringConstraints(pattern=r"^[a-z_]{1,32}$")]
    target_id: Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_.:-]{1,128}$")]
    detail: dict[str, Any]

    @model_validator(mode="after")
    def _detail_of_the_action(self) -> AuditBody:
        _absent_not_null(self, ("task_id", "session_id"))
        AUDIT_DETAILS[self.action].model_validate(self.detail)
        if self.action == "ci.job" and CI_JOB_TARGET.fullmatch(self.target_id) is None:
            raise ValueError("ci.job target is not opaque")
        return self


BODIES: dict[str, type[Strict]] = {
    "event": EventBody,
    "session_transition": SessionTransitionBody,
    "vm_state": VmStateBody,
    "operation_transition": OperationTransitionBody,
    "usage": UsageBody,
    "quota": QuotaBody,
    "metrics": MetricsBody,
    "audit": AuditBody,
    "wrap": WrapBody,
    "runtime": RuntimeBody,
    "operator_quota": OperatorQuotaBody,
    "dfx_key_state": DfxKeyStateBody,
    "dfx_key_issued": DfxKeyIssuedBody,
    "dfx_key_usage": DfxKeyUsageBody,
    "session_wait": SessionWaitBody,
    "session_release": SessionReleaseBody,
    "child_prompt": ChildPromptBody,
    "access_observation": AccessObservationBody,
    "access_refused": AccessRefusedBody,
    "job_memory": JobMemoryBody,
    "orchestrator_claim": OrchestratorClaimBody,
    "relay_key": RelayKeyBody,
    "central_channel": CentralChannelBody,
    "run_usage": RunUsageBody,
}


def parse(item_kind: str, body: dict[str, Any]) -> Strict:
    """The checked body of an item (`HubError("request_invalid")` when it breaks the contract of its kind)."""
    try:
        return BODIES[item_kind].model_validate(body)
    except ValidationError:
        raise HubError("request_invalid") from None
