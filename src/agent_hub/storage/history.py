"""What the hub keeps of a row it deletes or overwrites (rule E-66: the hub does not delete).

The live tables keep their rows, columns, indexes and readers. What the hub deletes or overwrites is copied by a
database trigger into an append-only keep table before it is lost, so the rule holds for every writer: the current
code, the previous hub code during a rollout and the `ON DELETE CASCADE` children (each child fires its own trigger).
No API answers with a row of a keep table and nothing puts one back: a removed passkey, credential, agent or link stays
unusable. The hub reads `hub.row_history` for five things, the first four through an index:

- whether a credential record was removed or replaced before (`agent_hub.subscriptions.outcomes`, `.need` and
  `agent_hub.credentials.records`), and the owner of a removed one for the rows that go with it (`hub.keep_row()`);
- the replaced decisions of the last days (`agent_hub.evaluation.replay`);
- the use a subscription had at the time of a request reported later (`agent_hub.subscriptions.shared.own_times`);
- when the firing period of an alert ended that another takes the place of (`agent_hub.alerts.evaluate.store`);
- the operator's measurement and cleanup of the keep tables themselves (`agent_hub.storage.measure`, `.classes`).

- `HISTORY` (pattern H, migration `20261210092540_row_history`): small and medium tables. The trigger
  `hub.keep_row()` writes one row of `hub.row_history` per deleted row (the whole old row without its secrets) and per
  update that changed a watched column (only the changed watched columns, never a secret). `Kept` gives the trigger's
  arguments. The updates of `credential` have a trigger per statement of their own (`CREDENTIAL_UPDATES`).
- `ARCHIVED` (pattern A, migration `20261210092541_removed_archives`): the bulk tables. Every deleted row moves to its
  typed twin `hub.<table>_removed` (same columns and types, `removed_seq`, `removed_at`). The retention jobs stay as
  they are and are moves now: a live table stays small for its readers. Since migration `NARROWED_BY` (owner's
  decision B of 2026-12-14, KONZEPT E-66 amendment B) the archives of `ARCHIVED_WHEN` receive only the rows named
  there; the others go without a copy.
- `EXEMPT`: tables the hub deletes or overwrites without a copy, each with its class and the reason. Class
  `not-archived` holds `NOT_ARCHIVED`, the receipts and nonces whose copy trigger `NARROWED_BY` dropped; their archives
  and the rows in them stay keep tables. Class `owner-exception` holds a table whose named rows the owner explicitly
  excepted from E-66 (KONZEPT part D): the executors' GitHub budget reports, deleted by the fold that folded them.

Every table of the schema `hub` is in exactly one of these three, or append-only: a table whose `hub.refuse_change()`
trigger guards its deletes or its truncation. A table whose only such trigger guards its updates is no append-only
table but in `EXEMPT` (`github_budget_report`: inserted, locked and deleted by the fold, never changed). The
catalog test (`tests/platform/hub/storage/test_history.py`) compares them with the migrated schema and the triggers,
and the static guard there fails for a `DELETE FROM hub.<t>`, an `ON CONFLICT ... DO UPDATE` or a `SET <col> = NULL`
of `src/agent_hub` whose table none of them covers.

Trigger arguments of `hub.keep_row()` (each a comma-separated list, empty for none):

0. the kinds of the selection (`row_history.sel_kind`), one per column of argument 1, the first with a value wins:
   a kind (`org`, `wg`, `user`, `device`, `task`, `session`, `hub`), `=<column>` (the kind is that column's value;
   `cred` counts as `owner`, `platform` as `hub`), `owner` (`org` when the ID is an org's, else `user`),
   `credential` (the ID is a credential record's: its owner, also when a cascade of the record's delete removed it -
   then the owner its own history row names, which the record's BEFORE DELETE trigger wrote), `agent` (a pairing's
   agent: its user, else the session of an orchestrator pairing, live or from its kept delete row) or `invite` (an
   invitation: its org; a platform invitation: `hub`). `hub` is only what a trigger names (a hub-wide table), and a
   trigger names `none` for the rows of a table of the platform alone (`alert_state`);
1. the columns of the selected ID (`row_history.sel_id`; empty for `hub` and `none`), read from the old row: the old
   values belong to the scope the row had; a row that had no owner yet takes the new row's (a confirmed pairing belongs
   to its new user); a row without any owner is kept as `none`, which no export selects (it belongs to no org and may
   carry a network address or another org's IDs: KONZEPT part D, E-66 (f));
2. the key columns (`row_history.row_key`);
3. the excluded columns (secrets, and what the hub derives from other kept rows): never written;
4. the watched columns: an update writes a row only when one of them changed (empty: every column);
5. the digested columns: written as `<column>_sha256`, the hex SHA-256 of the UTF-8 text, instead of the value;
6. optional (migration `20261212095639_row_history_bumps`, task 01a2699c): the bump columns, a time the writer sets
   anew with every write - an update whose changed kept columns are all bump columns writes no row (the same values
   written again); any other change keeps the bump columns' old values with the rest. Only a trigger with bump columns
   passes this seventh argument.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType

SEL_KINDS = ("org", "wg", "user", "device", "task", "session", "hub", "none")
"""The kinds a `row_history` row is selected by (export scope, `agent_hub.backup.tables`; `none`: no export)."""
RESOLVED_KINDS = ("owner", "credential", "agent", "invite")
"""Kinds the trigger resolves to one of `SEL_KINDS` (module docstring)."""


@dataclass(frozen=True)
class Kept:
    """One trigger of `hub.keep_row()` on a table (module docstring)."""

    sel: tuple[tuple[str, str], ...]
    """(kind, column) in order; the first column with a value wins."""
    keys: tuple[str, ...]
    excluded: tuple[str, ...] = ()
    watched: tuple[str, ...] = ()
    digested: tuple[str, ...] = ()
    bumped: tuple[str, ...] = ()
    """Bump columns (module docstring, argument 6): a change of these alone keeps nothing."""
    events: str = "UPDATE OR DELETE"
    timing: str = "AFTER"
    """`BEFORE` only where a cascade child must find the row's history (`credential`); the row is changed alike."""
    when: str = ""
    """A trigger condition on `OLD` (empty: none)."""
    changed: bool = False
    """The trigger fires only for an update that changed a watched column (`changed_condition`), so an update that
    changes none of them does not call `hub.keep_row()`, which keeps nothing for it (migration
    `20261216070634_task_history_when`, ADR-1191). Only for a trigger of updates alone with watched columns and no
    other condition."""
    suffix: str = "history"
    """The trigger is named `<table>_<suffix>`."""

    def arguments(self) -> tuple[str, ...]:
        """The trigger arguments (module docstring): six, and the bump columns as a seventh where there are some."""
        found = (
            ",".join(kind for kind, _ in self.sel),
            ",".join(column for _, column in self.sel),
            ",".join(self.keys),
            ",".join(self.excluded),
            ",".join(self.watched),
            ",".join(self.digested),
        )
        return (*found, ",".join(self.bumped)) if self.bumped else found

    def columns(self) -> frozenset[str]:
        """Every column the arguments name (the catalog test checks that each exists)."""
        named = {column for _, column in self.sel if column}
        named |= {kind[1:] for kind, _ in self.sel if kind.startswith("=")}
        named |= set(self.bumped)
        return frozenset(named | set(self.keys) | set(self.excluded) | set(self.watched) | set(self.digested))

    def changed_condition(self) -> str:
        """The trigger condition of `changed` as PostgreSQL shows it (`pg_get_triggerdef`); empty without one."""
        if not self.changed:
            return ""
        found = " OR ".join(f"(old.{column} IS DISTINCT FROM new.{column})" for column in self.watched)
        # one comparison stands in the condition's parentheses, several stand in those of their OR
        return f"WHEN ({found})" if len(self.watched) == 1 else f"WHEN (({found}))"

    def covers_update(self) -> bool:
        return "UPDATE" in self.events

    def covers_delete(self) -> bool:
        return "DELETE" in self.events


def _user(column: str = "user_id") -> tuple[tuple[str, str], ...]:
    return (("user", column),)


ORG = (("org", "org_id"),)
WG = (("wg", "wg_id"),)
TASK = (("task", "task_id"),)
DEVICE = (("device", "device_id"),)
HUB = (("hub", ""),)
OWNER = (("owner", "owner_id"),)
"""The owner of a subscription's row: a user or an organization (ADR-1892)."""

_OWN_TEXT_KINDS = (
    "'orchestrator_instructions', 'orchestrator_mission', 'orchestrator_repositories',"
    " 'orchestrator_state', 'personal_rules'"
)
"""The credential kinds that are the user's own text, no secret: their history keeps the sealed text
(`credential`)."""
CREDENTIAL_UPDATES = ("address,ct,record_digest", _OWN_TEXT_KINDS.replace("'", "").replace(" ", ""))
"""The arguments of `hub.keep_credential_updates()`, the history of every updated credential record of another kind: the
excluded columns, and the kinds it leaves to `credential_history_rules`. It runs once per statement, since the end of a
rotation updates up to 422 records in one (ADR-1191, migration `20261227125214_credential_update_history`)."""

AGENT_SECRETS = ("bundle_ct", "user_ct", "handover_ct", "handover_sig", "claim_hash", "nonce")
AGENT_WATCHED = (
    "user_id",
    "kem_pub",
    "sig_pub",
    "state",
    "label_ct",
    "claim_misses",
    "source",
    "source_net",
    "created_at",
    "expires_at",
    "confirmed_at",
    "claimed_at",
    "revoked_at",
    "replaces",
    "remote",
    "own_identity",
    "held_identity",
    "gen",
    "cert",
    "session_id",
    "revoked_reason",
    "device_id",
    "device_sig",
    "vm_claim",
    "vm_claim_at",
    "vm_claim_outcome",
    "vm_claim_missing_since",
)
"""Every column of `agent` but its secrets and `last_used_at` (moved by every use)."""
DEVICE_WATCHED = (
    "kind",
    "kem_pub",
    "sig_pub",
    "owner_org",
    "state",
    "certified_seq",
    "agent_version",
    "os",
    "arch",
    "capacity",
    "features",
    "offline_since",
    "name_hint",
    "placement_paused_at",
    "placement_paused_by",
    "placement_pause_reason",
    "placement_paused_release",
    "runner_commit",
    "host_name",
)
"""Every column of `device` but its key, `updated_at`/`enrolled_at` and `load_score`/`load_measured_at`/`free_milli`/
`free_binding` (a copy of the newest row of the append-only `device_load`, written with it on every heartbeat: the
history is that table)."""
PLATFORM_LOG_COLUMNS = frozenset({"kem_pub", "sig_pub", "state", "certified_seq"})
"""What the platform log decides of a platform device (`agent_hub.platform.projection`)."""
SESSION_PLACEMENT = (
    "device_id",
    "vm_id",
    "estimate_ms",
    "placed_at",
    "wait_until",
    "wait_at",
    "github_wait_until",
    "github_wait_at",
    "not_before",
    "retry_wait_until",
    "retry_wait_at",
)
SESSION_RELEASE = (
    "release_requested_at",
    "release_closed_at",
    "release_target",
    "release_cut",
    "release_event_id",
    "release_outcome",
    "release_need_mib",
)
"""The newest release mark of a session (0103_task_move_marks); `session_release` [AO] holds every step of it, the
history keeps what a new request or a clearing replaces on the row itself."""
SESSION_OUTSIDE_CLAIM = ("outside_claimed_at", "outside_claim_position")
"""The newest claim of a start outside the permitted model access (0108_outside_claims, loki/claims.py): a new claim
replaces it and a later transition clears its position; the history keeps every value replaced or cleared."""
SESSION_REASON = ("state_reason",)
"""Why a session is in its state (20261227221201_session_history_state_reason): why a child waits without a device is
replaced by the next judgement and cleared by its placement (`sessions/child_retry.py` `keep_reason`, `place`) without a
transition or an audit row, so only the history keeps it."""
SESSION_WATCHED = SESSION_PLACEMENT + SESSION_RELEASE + SESSION_OUTSIDE_CLAIM + SESSION_REASON

HISTORY: Mapping[str, tuple[Kept, ...]] = MappingProxyType(
    {
        # --- readings and settings replaced by the newest ---
        "quota_snapshot": (
            Kept(_user("owner_id"), ("owner_id", "window"), watched=("used_percent", "resets_at", "severity")),
        ),
        # a further refusal only moves `refused_at` (migration 20261229080600_quota_unreadable_refused_at)
        "quota_unreadable": (Kept(_user("owner_id"), ("owner_id",), bumped=("refused_at",)),),
        "quota_limit": (Kept(_user("owner_id"), ("owner_id",), watched=("until", "readable")),),
        "operator_quota": (Kept(DEVICE, ("device_id",), watched=("snapshot",)),),
        # a subscription's rows belong to its owner, a user or (ADR-1892, migration
        # 20261221110000_subscription_transfer) an organization: kind `owner`
        "subscription_quota": (Kept(OWNER, ("credential_id",), watched=("windows", "unreadable")),),
        # no bump column: `set_at` is when the release began (no insert is kept, the first update's version keeps it);
        # the writer updates the row only when a value other than `set_at` changed (subscriptions/store.py `set_use`)
        "subscription_use": (Kept(OWNER, ("credential_id",)),),
        "subscription_account": (Kept(OWNER, ("credential_id",), watched=("account_ref", "source")),),
        "subscription_need": (Kept(OWNER, ("credential_id",), watched=("cause", "blocker", "device_id")),),
        "subscription_failure": (Kept(OWNER, ("credential_id",), watched=("cause", "device_id")),),
        # tokens per person and slot: an update only adds to the counters, so it keeps only a changed attribution
        "subscription_usage": (
            Kept(OWNER, ("credential_id", "slot", "user_id", "session_id"), watched=("owner_id", "org_id")),
        ),
        "subscription_sample": (Kept(OWNER, ("credential_id", "bucket")),),
        # ADR-1892: a transfer job belongs to its organization, an item to the owner its record moves to
        "subscription_transfer": (Kept(ORG, ("id",), watched=("items", "done", "failed")),),
        "subscription_transfer_item": (
            Kept(
                (("owner", "to_owner"),),
                ("transfer_id", "credential_id"),
                watched=("from_owner", "to_owner", "state", "reason"),
            ),
        ),
        "operator_sample": (Kept(DEVICE, ("device_id", "label", "bucket")),),
        "device_vm_queue": (Kept(DEVICE, ("device_id",), watched=("counts", "entries")),),
        # FLEET-ASSIGNMENT: what a work VM carries, kept when it changes (a newer `ts` alone keeps nothing)
        "workvm_assignment": (
            Kept(
                DEVICE,
                ("vm_id", "session_id"),
                watched=("role", "image", "executing", "check_id", "check_name", "head_sha"),
                events="UPDATE",
                changed=True,
            ),
        ),
        # the former device settings the hub decides (ADR-820, 20261221211500_device_decision): every value kept
        # updates only: the writer deletes no row, and the restore's replacement of the seeded defaults keeps nothing
        "device_decision": (Kept(DEVICE, ("id",), watched=("value",), events="UPDATE"),),
        # a delete keeps the row itself since 0095_device_presence_kept; the trigger keeps what a connect replaces
        "device_presence": (
            Kept(
                DEVICE,
                ("device_id",),
                watched=("hub_instance", "connected_at", "inbox_drained", "disconnected_at"),
                events="UPDATE",
            ),
        ),
        "charge_pending": (Kept(ORG, ("charge_id",)),),
        "dfx_key_cost": (Kept(ORG, ("device_id", "session_id"), watched=("cost_micro_usd",)),),
        "usage_counter": (
            Kept(
                (("session", "session_id"),),
                ("session_id",),
                watched=("cost_basis", "last_provider", "context_window_tokens", "context_used_tokens"),
            ),
        ),
        # --- identities, access and records ---
        "principal": (Kept((("=kind", "id"),), ("id",)),),
        "user_identity": (Kept(_user(), ("user_id",)),),
        "user_settings": (Kept(_user(), ("user_id",)),),
        "identity_bundle": (Kept(_user(), ("user_id", "slot"), excluded=("ct",)),),
        "passkey": (Kept(_user(), ("credential_id",), watched=("public_key", "transports", "prf_seen", "removed_at")),),
        # an approval passkey of deploy approvals (ADR-849 section 5): retired; deleted only with an unaccepted
        # registration that is released (auth/jobs.py), and the trigger keeps that row
        "approval_passkey": (Kept(_user(), ("credential_id",), watched=("public_key", "retired_at")),),
        # a deploy target (ADR-849 section 4): a change of the people to ask is a new version, a retirement a mark; the
        # time of the newest refused device request (`refused_at`) is no part of its history
        "deploy_target": (Kept(WG, ("id",), watched=("ask", "version", "updated_by", "retired_at")),),
        "browser_session": (Kept(_user(), ("key_id",)),),
        # a ceremony: its user, the user or session of the pairing it confirms, the org of its invitation
        "ceremony": (
            Kept(
                (("user", "user_id"), ("agent", "pairing_id"), ("invite", "invite_id")),
                ("id",),
                excluded=("challenge", "hub_value"),
            ),
        ),
        # a pairing: its user, else the session of an orchestrator pairing
        "agent": (
            Kept(
                (("user", "user_id"), ("session", "session_id")),
                ("id",),
                excluded=AGENT_SECRETS,
                watched=AGENT_WATCHED,
            ),
        ),
        # a credential key epoch of a user or of an org's company records (`cred` scope of the owner's ID)
        "scope_epoch": (Kept((("owner", "scope_id"),), ("scope", "scope_id", "epoch"), when="OLD.scope = 'cred'"),),
        "key_wrap": (
            Kept((("=scope", "scope_id"),), ("scope", "scope_id", "epoch", "recipient_id"), excluded=("wrap",)),
        ),
        "platform_cred_wrap": (Kept(_user(), ("user_id", "cred_epoch", "platform_epoch"), excluded=("wrap",)),),
        "credential": (
            # the personal rules and the mission of the user's orchestrators are the user's own text and stay complete
            # (sealed); every other kind is a secret.
            # BEFORE: the history row exists before the cascade removes the record's children, which name their
            # owner through it (`github_app`)
            Kept(
                (("owner", "owner_id"),),
                ("id",),
                excluded=("record_digest",),
                when=f"OLD.kind IN ({_OWN_TEXT_KINDS})",
                suffix="history_rules",
                timing="BEFORE",
            ),
            # their updates write the same rows once per statement, not once per record: the trigger
            # `credential_history_updates` of `hub.keep_credential_updates()` (`CREDENTIAL_UPDATES`)
            Kept(
                (("owner", "owner_id"),),
                ("id",),
                excluded=("address", "ct", "record_digest"),
                events="DELETE",
                when=f"OLD.kind NOT IN ({_OWN_TEXT_KINDS})",
                timing="BEFORE",
            ),
        ),
        "credential_notice": (Kept((("owner", "owner_id"),), ("device_id", "owner_id", "kind")),),
        # a model-access record sealed only to the central executor (ADR-1027): its user's; the ciphertext is a secret
        "central_credential": (Kept(_user("owner_id"), ("id",), excluded=("ct",)),),
        # an org's notification belongs to the org, an account notification (no org) to its user
        "notification": (Kept((("org", "org_id"), ("user", "recipient_id")), ("id",)),),
        "push_subscription": (
            Kept(
                _user(),
                ("id",),
                excluded=("p256dh", "auth"),
                watched=("user_id", "endpoint", "service", "lang"),
                digested=("endpoint",),
            ),
        ),
        "invite": (Kept((("=scope", "org_id"),), ("id",), excluded=("package_ct",)),),
        # no bump column, as `subscription_use` (mailboxes/store.py `set_use` updates only a changed release)
        "mailbox_use": (Kept(_user("owner_id"), ("credential_id",)),),
        # ADR-904 stage S2a: the owner's settings of the writing mail operations
        "mailbox_write": (Kept(OWNER, ("credential_id",)),),
        # a new version of personal rules for the same workgroup only moves `set_at` (credentials/personal_rules.py)
        "personal_rules_use": (Kept(_user("owner_id"), ("credential_id",), bumped=("set_at",)),),
        # an item of the agent vault belongs to its collection (`cred`: the owner), its sealed body is a secret
        "vault_item": (Kept((("=scope", "scope_id"),), ("id",), excluded=("ct",)),),
        # ADR-904 stages S2b and S2a: a telegram.send the hub was asked about (held or not) and a held mail.send
        # belong to their operation's workgroup (`agent_hub.vault.hold`)
        "vault_send": (Kept(WG, ("operation_id", "subject_id")),),
        # a company GitHub App belongs to the owner of its record (the org, as GITHUB_APP_ROWS of the export)
        "github_app": (Kept((("credential", "identity_id"),), ("identity_id",)),),
        "github_default": (Kept((("=scope", "scope_id"),), ("scope", "scope_id")),),
        "github_enablement": (Kept(WG, ("identity_id", "wg_id")),),
        "agent_profile": (Kept(ORG, ("scope", "scope_id", "name")),),
        # the org's role models and preselected handling, overwritten by an admin's change (ADR-1012 section 4)
        "org_task_handling": (Kept(ORG, ("org_id",)),),
        # the org's list of the open pull request overview, overwritten by an admin's change (ADR-1516 section 1)
        "core_pull_overview": (Kept(ORG, ("org_id",)),),
        # the org's current unique name, overwritten by an admin's change (ADR-2813)
        "org_current_name": (Kept(ORG, ("org_id",)),),
        # when the hub merges, per repository and base, overwritten by an admin's change (ADR-1153)
        "core_merge_rule": (Kept(ORG, ("org_id", "repo", "base")),),
        # whose pull requests the hub merges at once, overwritten or ended by an admin's change (ADR-695)
        "org_merge_owner": (Kept(ORG, ("org_id", "person_id")),),
        "core_pull_merge_release": (Kept(ORG, ("repo_id", "number")),),
        "task_merge_release": (Kept(ORG, ("task_id",)),),
        # the org's release branches, overwritten by an admin's change (ADR-3800)
        "org_release_branches": (Kept(ORG, ("org_id",)),),
        # who a pull request waits for, ended by a person (`agent_hub.personwaits`)
        "pull_person_wait": (Kept(ORG, ("pull_id",)),),
        # a repeated announcement of an issuer only moves `announced_at` (models/outbox.py `dfx_key_state`)
        "dfx_issuer": (Kept(DEVICE, ("device_id",), bumped=("announced_at",)),),
        "dfx_key": (Kept(ORG, ("request_id",), excluded=("envelope",)),),
        # --- devices, VMs, placement ---
        "device": (
            Kept((("device", "id"),), ("id",), watched=DEVICE_WATCHED, when="OLD.kind <> 'platform'"),
            # a platform device's keys, state and certification are a projection of the platform log
            # (platform/projection.py), which keeps them; a rebuild replays them without a history row
            Kept(
                (("device", "id"),),
                ("id",),
                watched=tuple(name for name in DEVICE_WATCHED if name not in PLATFORM_LOG_COLUMNS),
                when="OLD.kind = 'platform'",
                suffix="history_platform",
            ),
        ),
        # `state_at` is no bump column: a repeated `vm_state` moves it (outbox/handlers_vm.py), and its version keeps
        # the time the VM entered its state, which no other place holds once a later update replaces the row (task
        # 01a2699c); `upgrade_shown` follows from `upgrade` and never changes without it
        # (20261229181000_vm_upgrade_shown)
        "vm": (Kept((("wg", "wg_id"), ("device", "device_id")), ("id",), bumped=("upgrade_shown",)),),
        # the work VM starts of a session (WORK-START, 20261218024906_work_start_history): the table is the only record
        # of a ticket's grant and close (no audit row per poll, audit/generic_routes.py), so an overwritten grant is
        # kept; the trigger fires only for a change of what it watches (`changed`), so a poll that only renews the lease
        # or moves the retry time calls no trigger function (M44); the hub deletes no row. A ticket judged again loses
        # its grant time with its grant (`granted_at`, #1855, 20261222143700_work_start_history_granted_at); a grant, a
        # placement or a new judgement overwrites the wait reason and the size, which the history keeps as well
        # (20261222151509_work_start_history_reason, ADR-1776)
        "work_start": (
            Kept(
                (("session", "session_id"),),
                ("seq",),
                watched=("target", "closed_at", "granted_at", "reason", "memory_mib"),
                events="UPDATE",
                changed=True,
            ),
        ),
        # the attempts of a placed test run (ADR-1776, 20261219103000_run_placement): a change of state or target keeps
        # their old values; a renewed lease or a report that changes neither calls no trigger function; never deleted
        "run_placement": (
            Kept(
                (("session", "session_id"),),
                ("id",),
                watched=("state", "target"),
                events="UPDATE",
                changed=True,
            ),
        ),
        # the placements of a work VM on a device (ML-18, 20261222222426_work_placement): the table is the only record
        # of a placement's life (no audit row of its own, audit/generic_routes.py), so every change of its state is
        # kept, and so is the time since when its source no longer named it, which a later list of the source clears
        # (`missing_since`, 20261227132217_work_placement_missing), and what a stop and a resume overwrite: until when
        # the disk was kept, the time of the resume and the reason (20261227192456_work_placement_stopped); a
        # report that only renews the lease calls no trigger function; the hub deletes no row
        "work_placement": (
            Kept(
                (("session", "session_id"),),
                ("id",),
                watched=("state", "missing_since", "kept_until", "resumed_at", "reason"),
                events="UPDATE",
                changed=True,
            ),
        ),
        # the minimal VM launcher (ADR-2020, ML-03, 20261222201830_launcher_orders): an order ends once (its state), and
        # the boot data of a start are cleared then and never kept (a single-use enrollment code, D-2020-9); the newest
        # report of a device keeps what changes the device's state (version, instances, images, evidence snapshot),
        # never the moving figures the next report carries again; the hub deletes no row of either
        "launcher_order": (
            Kept(DEVICE, ("id",), excluded=("boot",), watched=("state",), events="UPDATE", changed=True),
        ),
        "launcher_report": (
            Kept(
                DEVICE,
                ("device_id",),
                watched=("version", "instances", "images", "evidence"),
                events="UPDATE",
                changed=True,
            ),
        ),
        # the guest's own link to the hub (ML-06, 20261223113814_guest_link): its enrollment and its end happen once and
        # are kept, the hash of the single-use code never; the newest health report is a moving figure the next one
        # carries again, so a report calls no trigger function; the hub deletes no row
        "guest_link": (
            Kept(
                DEVICE,
                ("id",),
                excluded=("enroll_hash",),
                watched=("enrolled_at", "ended_at", "end_reason"),
                events="UPDATE",
                changed=True,
            ),
        ),
        # the images of the VMs (ADR-2020 D-2020-8, ML-05, 20261223114500_vm_images): hub-wide like the central builds;
        # the tables are the only record of a build and an image (no audit row of their own, audit/generic_routes.py),
        # so every change of a build's state and placement and an image's retirement is kept; the hub deletes no row
        "vm_image_build": (
            Kept(
                HUB,
                ("id",),
                watched=("state", "reason", "device_id", "executor_id", "sha256"),
                events="UPDATE",
                changed=True,
            ),
        ),
        "vm_image": (Kept(HUB, ("sha256",), watched=("retired_at",), events="UPDATE", changed=True),),
        # the CI checks the hub placed on a device with room (ML-20, 20261222190103_ci_placement): the table is the only
        # record of where a check ran, so a changed target, state or cancel is kept; the hub deletes no row; the claim's
        # time a refusal or cancel after it clears and the placement's time and VM size a placement anew overwrites
        # (20261223022051_ci_placement_history_started_at) as well, and the devices that refused it, which a check of
        # the hub's own queue forgets when no other one takes it (20261230133000_hub_ci_controller)
        "ci_placement": (
            Kept(
                (("session", "session_id"),),
                ("id",),
                watched=("target_id", "state", "cancel", "started_at", "placed_at", "memory_mib", "refused"),
                events="UPDATE",
                changed=True,
            ),
        ),
        # each period in which an alert rule or one of its series fired (ADR-4754), kept with its end: the old `since`
        # is its begin, the time of the history row its end, never before the begin (migration
        # `20270101172500_alert_period_end`), and the period that runs is the live row. The other states
        # say less than their rule's input and are computed again. The rows are the platform's alone and name devices by
        # their ID, so they go into no export
        "alert_state": (
            Kept(
                (("none", ""),),
                ("rule", "labels"),
                watched=("state", "since"),
                events="UPDATE",
                when="OLD.state = 'firing'",
            ),
        ),
        # the newest result of a registered operations source (ADR-4755): every replaced one but the moving figures of a
        # host, of which only a change of state is kept, and the passed single tests of a run (`passed_tests`), which
        # are never kept; selected by the source's own ID, which is no device's, so no organization's export carries
        # it; the hub deletes no row
        "ops_report": (
            Kept(
                (("device", "source_id"),),
                ("source_id", "kind"),
                watched=("state", "colour", "value"),
                events="UPDATE",
                when="OLD.kind <> 'host'",
            ),
            Kept(
                (("device", "source_id"),),
                ("source_id", "kind"),
                watched=("state", "colour"),
                events="UPDATE",
                when="OLD.kind = 'host'",
                suffix="history_host",
            ),
        ),
        # the CI controller of the hub (20261230133000_hub_ci_controller): the time a device's controller last asked,
        # the time the hub last looked and the claim of a pass, move alone; the short-lived download link of a check is
        # never kept
        "ci_controller": (Kept(HUB, ("id",), bumped=("heard_at", "seen_at")),),
        "ci_head": (Kept(ORG, ("id",), bumped=("post_after", "base_sha")),),
        # and neither is that of the merge base, whose commit stands on the head (20270101124500_ci_check_base)
        "ci_check": (Kept(ORG, ("id",), excluded=("url", "base_url"), bumped=("url", "url_at", "base_url")),),
        # the check runs of those heads (20261230184500_hub_ci_report): a creation only sent again is no new version
        "ci_report": (Kept(ORG, ("id",), bumped=("asked_at", "failure")),),
        # the creations of a device's CI controller without an answer (20261231083000_ci_creation): every attempt and
        # every authorization is a version
        "ci_creation": (Kept(DEVICE, ("id",)),),
        # an update fires only for a change of what is watched (`changed`): a transition that leaves the reason of the
        # state as it is changes none of these columns; a delete keeps the whole row, as before
        "session": (
            Kept(
                (("session", "id"),),
                ("id",),
                watched=SESSION_WATCHED,
                events="UPDATE",
                changed=True,
            ),
            Kept(
                (("session", "id"),),
                ("id",),
                watched=SESSION_WATCHED,
                events="DELETE",
                suffix="history_delete",
            ),
        ),
        # the current model access order of a session, replaced by its next order (ADR-818 section 5); the history
        # keeps every order it replaced, with `cause` and `placed_at`, which the decision log does not hold
        "session_access": (Kept((("session", "session_id"),), ("session_id",)),),
        # the own combination of a subagent (ADR-1882; ADR-1027 section 5, 20261221084416_session_combination):
        # never changed (its trigger refuses it), it goes only with its session
        "session_combination": (Kept((("session", "session_id"),), ("session_id",)),),
        "wg_placement": (Kept(WG, ("wg_id",)),),
        # the production-log release of a workgroup: a switch overwrites enabled, set_by and set_at (loki/release.py)
        "logs_release": (Kept(WG, ("wg_id",)),),
        # the laptop bridge (ADR-904 stage S4a, 20261212012623_host_bridge): a switch overwrites the owner's row; a poll
        # (`seen_at` and the polling agent `agent_id`) is no change worth a row - two agents of one owner polling in
        # turn would write rows without end (Review 2 of #998 at 4652180, defect 2; the trigger since
        # 20261212134333_host_bridge_history_polls); a release overwrites enabled and set_at (hostbridge/service.py)
        "host_bridge": (Kept(_user(), ("user_id",), watched=("enabled", "switched_at")),),
        "host_release": (Kept(WG, ("user_id", "wg_id")),),
        "wg_vm_policy": (Kept(WG, ("wg_id",)),),
        # --- tasks and pull requests ---
        # a task is never deleted (its states are in task_transition, its field changes in the audit); the move marks
        # of 0103_task_move_marks are replaced by the next move or cleared by a new request without an audit row
        # the own status and the resolution are also changed by the row's trigger (a repair for a writer that knows
        # only the status code) and by a change of configuration; every overwrite is kept (ADR-906 section 1)
        # every trigger of a task fires only for an update that changed what it watches (`changed`): most updates of a
        # task - a state change, a close, its last activity - change none of these columns
        "task": (
            Kept((("task", "id"),), ("id",), watched=("moved_at", "move_after_turn"), events="UPDATE", changed=True),
            Kept(
                (("task", "id"),),
                ("id",),
                watched=("status_id", "resolution_id"),
                events="UPDATE",
                changed=True,
                suffix="history_workflow",
            ),
            # the type, the parent, the epic's colour and the topic (ADR-906 section 2): also changed by the row's
            # triggers (a sub-task follows its parent's topic, a colour stays only on an epic); every overwrite is kept
            Kept(
                (("task", "id"),),
                ("id",),
                watched=("issue_type", "type_id", "parent_id", "color", "topic_id"),
                events="UPDATE",
                changed=True,
                suffix="history_tree",
            ),
            # the rank (ADR-906 section 3): a move, a move of many and a spread overwrite it; every overwrite is kept
            Kept((("task", "id"),), ("id",), watched=("rank",), events="UPDATE", changed=True, suffix="history_rank"),
            # the two time estimates (ADR-906 section 9): overwritten by the fields route and by a work log or its
            # void that changes the remaining estimate; every overwrite is kept (20261214072516_work_logs)
            Kept(
                (("task", "id"),),
                ("id",),
                watched=("estimate_seconds", "remaining_seconds"),
                events="UPDATE",
                changed=True,
                suffix="history_time",
            ),
            # the sprint and the story points (ADR-906 section 4): overwritten by the fields route, by an act on a
            # sprint or a board that moves its tasks, and by the triggers task_tree_sprint and task_reopen_sprint;
            # every overwrite is kept (20261216091619_sprints)
            Kept(
                (("task", "id"),),
                ("id",),
                watched=("sprint_id", "points"),
                events="UPDATE",
                changed=True,
                suffix="history_sprint",
            ),
            # the start and the due date (ADR-906 section 5): overwritten by the fields route, a cleared date included;
            # every overwrite is kept (20261216091853_work_dates); the trigger fires only for an update that changed
            # one of them (20261219004512_task_close_triggers, ADR-1191)
            Kept(
                (("task", "id"),),
                ("id",),
                watched=("start_date", "due_date"),
                events="UPDATE",
                changed=True,
                suffix="history_dates",
            ),
        ),
        # --- workflows, statuses, transitions and resolutions (ADR-906 section 1): archived, never deleted ---
        "workflow": (Kept(ORG, ("id",)),),
        "workflow_status": (Kept(ORG, ("id",)),),
        "workflow_transition": (Kept(ORG, ("id",)),),
        "resolution": (Kept(ORG, ("id",)),),
        "topic_workflow": (Kept(ORG, ("topic_id",)),),
        # --- own issue types, the types of a topic and the keys of its tasks (ADR-906 section 2): an own type is
        # archived, a type a topic offers is hidden, a key is ended - never deleted ---
        "issue_type": (Kept(ORG, ("id",)),),
        "topic_type": (Kept(ORG, ("id",)),),
        "task_key": (Kept(ORG, ("topic_id", "number")),),
        # the follow of a parent's sub-tasks after its move to another topic (V39, 20261222125420_task_follow): a new
        # move, a failed step and the end overwrite it; every overwrite is kept
        "task_follow": (Kept(ORG, ("task_id",)),),
        # the move of a topic's tasks after a change of its workflow or an archive (V-PR2190-b,
        # 20261223205700_topic_move): a change, a step, a failed step, the end and a retry overwrite it; every overwrite
        # is kept
        "topic_move": (Kept(ORG, ("topic_id",)),),
        # --- the boards of a topic (ADR-906 section 3): a board and a column are archived, a status leaves a column by
        # an ended row - never deleted ---
        "board": (Kept(ORG, ("id",)),),
        "board_column": (Kept(ORG, ("id",)),),
        "board_column_status": (Kept(ORG, ("id",)),),
        # --- the sprints of a board (ADR-906 section 4): a planned sprint is archived, a closed one stays - never
        # deleted ---
        "sprint": (Kept(ORG, ("id",)),),
        # --- automation (ADR-906 section 8): a rule is replaced, disabled or archived, an offer answered - never
        # deleted ---
        "automation_rule": (Kept(ORG, ("id",)),),
        "automation_offer": (Kept(ORG, ("id",)),),
        "task_mode": (Kept(TASK, ("task_id", "mode"), watched=("reason", "driver_state")),),
        # a monitor's state and settings, replaced by a person, a report or the sweep (ADR-940, monitor/store.py)
        "monitor": (
            Kept(
                TASK,
                ("task_id",),
                watched=(
                    "state",
                    "reason",
                    "interval_s",
                    "wakes_per_hour",
                    "daily_cost_cap_micro_usd",
                    "check_version",
                    "last_error_code",
                    "paused_by",
                    "cap_since",
                    "cost_day",
                    "cost_base_micro_usd",
                    "asked_at",
                    "asked_event",
                    "asked_session",
                    "asked_ended_at",
                    "asked_end_reason",
                    "down_since",
                    "down_restart",
                    "down_ok_at",
                ),
            ),
        ),
        # a hit of a monitor: a changed fingerprint or severity, an acknowledgement, a mute and a wake overwrite it
        "monitor_hit": (
            Kept(
                TASK,
                ("id",),
                watched=("fingerprint", "severity", "acked", "muted_until", "told_at", "told_wake"),
            ),
        ),
        "task_link": (Kept(ORG, ("id",)),),
        # the mapping of a GitHub owner to an organization (ADR-2032 S3b, 20261223224127_github_mirror_owner): a
        # confirmation or an end overwrites its row once
        "gh_owner_map": (Kept(ORG, ("id",)),),
        # milestones (ADR-1049 section 1, 20261212151830_milestones): an edit overwrites the target or the responsible
        # person, the hub sets reached and cancelled; unlinking and removing end a row, a tick taken back clears it
        # (milestones/service.py); `milestone_transition` is append-only
        "milestone": (
            Kept(
                ORG,
                ("id",),
                watched=(
                    "responsible_id",
                    "target_day",
                    "target_time",
                    "target_zone",
                    "due_at",
                    "reached_at",
                    "cancelled_at",
                    "cancelled_by",
                ),
            ),
        ),
        # Mac bookings (ADR-1106, 20261214091252_mac_booking, 20261214170512_mac_booking_duration): a request extends
        # the end and the longest requested duration, the start moves the minimum period and the end, a member's end
        # overwrites the end (macbooking/store.py)
        "mac_booking": (
            Kept(
                WG,
                ("id",),
                watched=("state", "minimum_until", "ends_at", "ended_at", "ended_by", "duration_minutes"),
            ),
        ),
        "milestone_pr": (Kept(WG, ("id",), watched=("ended_at", "ended_by")),),
        "milestone_task": (Kept(TASK, ("id",), watched=("ended_at", "ended_by")),),
        "milestone_item": (Kept(ORG, ("id",), watched=("position", "done_at", "done_by", "ended_at", "ended_by")),),
        "hosted_orchestrator": (Kept(TASK, ("user_id",)),),
        "hosted_orchestrator_task": (Kept(TASK, ("task_id",)),),
        "prompt_withdrawal": (Kept(TASK, ("event_id",)),),
        "pr_link": (Kept(WG, ("wg_id", "epoch", "tag")),),
        # the pull request of a tag in the clear and the hub's own read of it (ADR-1316 D-2, migration
        # 20261222193000_pr_link_pull): a member's new name or a new state overwrites the row; a read that only moves
        # the times of the read or the mark of a claim keeps nothing (bump columns)
        "pr_link_pull": (Kept(WG, ("wg_id", "epoch", "tag"), bumped=("read_at", "tried_at", "claim_id")),),
        "pr_link_watch": (
            Kept(
                WG,
                ("wg_id", "epoch", "tag"),
                watched=(
                    "state",
                    "conflict_key",
                    "conflict_since",
                    "told_key",
                    "told_at",
                    "told_session_id",
                    # columns a write of the hub (`watch.reader_ended` clears `reason` and `conflict_at`) or a device's
                    # report overwrites, kept since migration 20261222225014_pr_link_watch_reader (E-66); also the
                    # columns `agent_hub.pulls.linked` clears (ADR-1316 D-2, migration 20261222193000_pr_link_pull,
                    # the same trigger: whichever of the two ran first)
                    "reason",
                    "conflict_at",
                    "repo_id",
                    "number",
                    "text_codes",
                    "text_at",
                ),
            ),
        ),
        "pr_link_notice": (Kept(WG, ("wg_id", "epoch", "tag")),),
        # the hub's own outcome of a link beside the booked one (ADR-1316 P8, 20261223040233_pr_outcome_compare):
        # every change of the comparison and the removal with its link; `changed_at` moves with them
        "pr_link_outcome_compare": (
            Kept(
                WG,
                ("wg_id", "epoch", "tag"),
                watched=(
                    "task_id",
                    "kind",
                    "covered",
                    "left_reason",
                    "hub_outcome",
                    "hub_at",
                    "booked_outcome",
                    "booked_at",
                    "booked_seen_at",
                    "hub_changed_at",
                    "hub_since",
                    "kind_since",
                ),
            ),
        ),
        # the hub's booking of a link's outcome from its own state (ADR-1316 P8, 20261223171153_pr_outcome_booking):
        # every rebooking and the removal with its link
        "pr_link_outcome_booking": (
            Kept(WG, ("wg_id", "epoch", "tag"), watched=("outcome", "outcome_at", "booked_at")),
        ),
        # auto-merge (ADR-695 section 10, 20261211124936_auto_merge): the workgroup switch, the setting of a link and
        # the hub's decision state; each is overwritten by its next change (automerge/store.py)
        "auto_merge_release": (Kept(WG, ("wg_id",)),),
        "pr_link_auto_merge": (Kept(WG, ("wg_id", "epoch", "tag")),),
        "auto_merge_state": (Kept(WG, ("wg_id", "epoch", "tag")),),
        # whether the hub leads the pull requests of a workgroup (20261228084800_wg_hub_leads): overwritten by its next
        # change (coordinator/hubleads.py), switching off keeps the row
        "wg_hub_leads": (Kept(WG, ("wg_id",)),),
        # a question for figures of the pull request process (20261231080000_coordinator_figures): each try of its
        # job and its end are updates, the answer is written once; asked again it is a new row
        "coordinator_figures": (Kept(WG, ("id",)),),
        # the merge orders of a person (ADR-1433, 20261216200512_auto_merge_orders): ended, never deleted
        "auto_merge_order": (Kept(WG, ("id",)),),
        # merge grants, merge requests and the merge freeze (ADR-1660, 20261218170000_merge_requests): a grant is
        # revoked and a request ends, never deleted; the freeze of an organization is overwritten by its next change
        "merge_grant": (Kept(WG, ("id",)),),
        # a look at a request in the merge queue moves only `looked_at` (20261219035921_merge_request_enqueued)
        "merge_request": (Kept(WG, ("id",), bumped=("looked_at",)),),
        # the hub's merge of the base into a finished pull request (ADR-1660 section 4, 20261231040500_base_take): its
        # answer is written once, a call that never left the hub is ordered again on the same row
        "base_take": (Kept(ORG, ("id",)),),
        "merge_freeze": (Kept(ORG, ("org_id",)),),
        # a start of checks as a platform action (20261223180000_ci_start): ended once, never deleted
        "ci_start": (Kept(WG, ("id",)),),
        # a user's start or re-run of a workflow (20261226100904_workflow_run_request): ended once, never deleted
        "workflow_run_request": (Kept(ORG, ("id",)),),
        # an admin's re-run outside the coordinated repositories (20261228190500_workflow_run_outside): likewise
        "workflow_run_outside": (Kept(ORG, ("id",)),),
        # the merge managers of an organization (ADR-1660 amendment of 2026-12-18, 20261218190121_merge_managers):
        # ended, never deleted
        "merge_manager": (Kept(ORG, ("id",)),),
        # the person's step confirmations (ADR-1750 gap G1, 20261219174500_step_confirmation): decided and used,
        # never deleted
        "step_confirmation": (Kept(_user(), ("id",)),),
        # the agent's own proofs (ADR-4880, 20261231210000_agent_proof): signed, acted on or voided, never deleted
        "agent_proof": (Kept(_user(), ("id",)),),
        # the orchestrators of a user (20261226100731_orchestrator_claim_and_leads): the claim, the leads and the
        # watched tasks end or change their holder, never deleted; the renewal of a claim alone keeps nothing
        "orchestrator_claim": (Kept(_user(), ("user_id",), bumped=("expires_at",)),),
        "orchestrator_lead": (Kept(_user(), ("user_id", "target")),),
        # the passes of the hosted orchestrator (20261226180220_orchestrator_passes)
        "orchestrator_passes": (Kept(_user(), ("user_id",)),),
        "orchestrator_watch": (Kept(_user(), ("user_id", "task_id")),),
        # the release gate of ADR-1821 (20261219170459_release_approvals): a release request turns ordered or void,
        # never deleted; the facts of a release pull request are overwritten by the job `release.facts`, whose read
        # time alone keeps nothing (`release_approval` and `release_approval_again` are append-only)
        "release_request": (Kept(WG, ("id",)),),
        "release_fact": (Kept(ORG, ("org_id", "number"), bumped=("read_at", "error_at")),),
        # what a release pull request brings (20261224111936_release_page): overwritten by the job `release.overview`,
        # whose times alone keep nothing (`release_exception` is append-only)
        "release_overview": (
            Kept(ORG, ("org_id", "number"), bumped=("read_at", "error_at", "rules_read_at", "rules_error_at")),
        ),
        # the GitHub approval a release approval ordered (20261224102037_release_review): its outcome is set once,
        # `written_at` with every write the hub lets the central executor make
        "release_review": (Kept(WG, ("release_id",)),),
        # the acts of a person on GitHub (20261228123000_person_acts): the write and the outcome are set once each; the
        # account when the person names another or an executor confirms it; the read time of a right alone keeps nothing
        "person_act": (Kept(ORG, ("id",)),),
        "github_account": (Kept(_user(), ("user_id",)),),
        "github_right": (Kept(ORG, ("repo_id", "account_id"), bumped=("read_at",)),),
        # a pull request a person named (20261228191500_person_acts_any_repository): overwritten by each read of the job
        # `personacts.pulls`; the times of asking and reading and the wait alone keep nothing
        "person_pull": (
            Kept(ORG, ("person_id", "org_id", "repo", "number"), bumped=("asked_at", "read_at", "waiting")),
        ),
        # the canary task of a release request (ADR-1821 section 13, 20261224114757_release_canary): bound once and
        # ended once, never deleted; the job `release.facts` overwrites the branch head it read, whose read time alone
        # keeps nothing
        "release_canary": (Kept(WG, ("task_id",), bumped=("read_at", "error_at")),),
        # a review of a release a person started (20261226105959_release_review_run): it gets its result or its end
        # once, then the time its result was written on GitHub (20261226121000_release_review_posted) or, when it was
        # replaced, the closing of its task, never deleted
        "release_review_run": (Kept(WG, ("task_id",)),),
        # the update of a runner device in a rollout (ADR-1821 section 14, 20261225105448_release_update): ordered once,
        # ended once, never deleted
        "release_update": (Kept(WG, ("release_id", "device_id")),),
        # who repairs an ignored entry of a repository's lists (ADR-2778, 20261225111114_entry_repair): taken over by
        # the entry's next target once its target is closed or merged, never deleted
        "entry_repair": (Kept(ORG, ("repo_id", "list", "entry")),),
        # the measuring runs (ADR-2852, 20261226105500_measuring_runs): a run and its VMs move from state to state, a
        # row gets its report once
        "measuring_run": (Kept(ORG, ("id",)),),
        "measuring_job": (Kept(ORG, ("id",)),),
        "measuring_row": (Kept(ORG, ("run_id", "list", "entry")),),
        # 20261227073000_measuring_sources: a link opens a private repository for some minutes, so it is never kept
        "measuring_source": (Kept(ORG, ("job_id", "placement"), excluded=("links",)),),
        # 20261226190000_measuring_placements: the setting is overwritten by an admin's next change; the rows the hub
        # stores beside it for the pages (20261231184500_measuring_renewal) follow from tables with a history of their
        # own, and each change would copy the whole list
        "measuring_setting": (Kept(ORG, ("org_id",), excluded=("given_up", "given_up_at")),),
        # 20261230102058_measuring_nights: a night is opened, gets what its passes found and is closed
        "measuring_night": (Kept(ORG, ("id",)),),
        # the notes of tasks about a pull request (ADR-2925, 20261226153000_pull_note): only their delivery to the
        # responsible task changes them, once, never deleted
        "pull_note": (Kept(ORG, ("id",)),),
        # the merge constraints the hub keeps of a workgroup (ADR-1316 D-7, 20261219132049_wg_merge_constraints): one
        # row per workgroup, overwritten by the next publication, never deleted
        "wg_merge_constraints": (Kept(WG, ("wg_id",)),),
        # auto-fix of conflicts (ADR-1088, 20261214082911_pr_auto_fix): the setting of a pull request, overwritten by
        # a person's next change, and the hub's orders, which end by their state (autofix/store.py)
        "pr_fix_setting": (Kept(ORG, ("pull_id",)),),
        "pr_fix": (Kept(ORG, ("id",), bumped=("checked_at",)),),
        # the orders of the guard of open pull requests (ADR-1517, 20261217203000_core_pull_orders): delivered once, and
        # before that retired at most once (20270101090000_core_pull_order_retired)
        "core_pull_order": (Kept(ORG, ("id",)),),
        # the intents of the shadow of the hub's pull request orchestration (ADR-1661, 20261218175158_pr_flow_intent):
        # the writer only inserts; a change of the owner is kept
        "core_pull_intent": (Kept(ORG, ("id",)),),
        # the runs of the recorded GitHub writes (ADR-1661 step 5, 20261218193540_core_pull_intent_run): inserted once
        "core_pull_intent_run": (Kept(ORG, ("id",)),),
        "pr_involvement": (Kept(WG, ("id",)),),
        # the pull requests of the core repositories (ADR-1137 section 4, 20261214110324_core_pulls): the sync job and
        # the reader overwrite the current rows; a re-read that changes nothing but its time and source keeps nothing;
        # `core_pull_change` and `core_pull_task` are append-only
        # `reconciled_at` moves with every completed reconciliation (ADR-1490, 20261217214854_core_repo_reconciled)
        "core_repo": (
            Kept(
                ORG,
                ("id",),
                # the answer of the default branch's ancestry of each read and the newest doubt of it (ADR-695 addendum
                # of 2026-12-30, 20261230100000_core_default_ancestry) keep no row alone, as the read's time
                bumped=(
                    "read_at",
                    "reconciled_at",
                    "ancestry_read_at",
                    "ancestry_github_id",
                    "ancestry_branch",
                    "ancestry_tip",
                    "ancestry_doubt_at",
                    "ancestry_void_at",
                    "ancestry_cursor",
                    "ancestry_cycle",
                ),
            ),
        ),
        # the repositories an organization's installation reaches as GitHub last answered (ADR-1316 D-2, migration
        # 20261222193000_pr_link_pull): a new list is kept, an answer or failed ask that moves only its times is not
        "installation_reach": (Kept(ORG, ("org_id",), bumped=("read_at", "failed_at", "writes_at")),),
        "core_branch": (Kept(ORG, ("id",), bumped=("read_at",)),),
        # whether a branch is in the repository (HOT-33, 20270101060000_core_branch_place): a push to a branch that is
        # there moves only the times
        "core_branch_place": (
            Kept(
                ORG,
                ("repo_id", "name"),
                bumped=("at", "pushed_at", "pushed_from", "pushed_until", "deleted_from", "deleted_until", "judged_at"),
            ),
        ),
        # the red branches (ADR-4679, 20261231070500_core_branch_red): the judge writes only what changed
        "core_branch_head": (Kept(ORG, ("branch_id", "head_sha")),),
        "core_branch_red": (Kept(ORG, ("id",)),),
        "core_branch_red_cause": (Kept(ORG, ("id",)),),
        # the repairs the hub orders for them (ADR-4983, 20270101035000_core_branch_repair): only a changed state is
        # written
        "core_branch_repair": (Kept(ORG, ("id",)),),
        "core_branch_repair_order": (Kept(ORG, ("id",)),),
        "core_branch_repair_owner": (Kept(ORG, ("repo_id",)),),
        # the notices of a red phase (ADR-4979, 20270101040000_core_branch_notice)
        "core_branch_notice": (Kept(ORG, ("red_id", "side")),),
        # the row for every organization has none and is kept as `none`
        "core_branch_rule": (Kept(ORG, ("id",), events="UPDATE"),),
        # the lists of test runs and response times (ADR-2784, 20261226090000_core_lists): only a changed file or row is
        # written
        "core_list": (Kept(ORG, ("repo_id", "branch", "list"), bumped=("asked_at",)),),
        "core_list_row": (Kept(ORG, ("repo_id", "branch", "list", "entry")),),
        # the tests the code skips by a marker (ADR-3234, 20261227094500_core_skips)
        "core_skip_read": (Kept(ORG, ("repo_id",), bumped=("started_at",)),),
        "core_skip": (Kept(ORG, ("repo_id", "path", "line")),),
        # `claimed` is derived from the append-only links (migration 20261214231556_core_pull_claimed), `changed_at`
        # from the writes of the row, its checks and its review comments (20261215213012_core_pull_facts)
        # `claimed` and `responsible_task` are derived by the database (20261214231556_core_pull_claimed,
        # 20261222190503_core_pull_responsible_task), the last four from the row and the stored merge decision
        # (20261231145500_core_pull_merge_state): a change of them alone keeps no version
        "core_pull": (
            Kept(
                ORG,
                ("id",),
                bumped=(
                    *("read_at", "written_by", "delivery_seq", "claimed", "changed_at", "responsible_task"),
                    *("decision_hold", "merge_hold", "shown_merge_ready", "shown_class"),
                ),
            ),
        ),
        # the covered repositories and their pull requests (ADR-4518, 20261230120622_covered_pulls): a read, its lane
        # and its next time alone keep nothing, nor does the responsible task, which is worked out from other tables
        "covered_repo": (Kept(ORG, ("id",), bumped=("read_at", "reconciled_at", "interval_seconds", "due_at")),),
        "covered_pull": (
            Kept(ORG, ("id",), bumped=("responsible_task", "changed_at", "read_at", "asked_at", "due_at")),
        ),
        # `counted_at`, `known_at` and `paired_at`: 20270102084700_core_check_counted_at
        "core_check": (Kept(ORG, ("id",), bumped=("read_at", "counted_at", "known_at", "paired_at")),),
        "core_review": (Kept(ORG, ("id",), bumped=("read_at",)),),
        # the to-dos of a task (docs/platform/pull-request-records.md, 20261223134000_pull_records): done, dropped and
        # opened again by `agent_hub.records.store`, never deleted; `pull_record` and `pull_finding` are append-only
        "task_todo_item": (
            Kept(
                TASK,
                ("id",),
                watched=(
                    "state",
                    "state_at",
                    "done_repo_id",
                    "done_pull_id",
                    "done_number",
                    "done_head_sha",
                    "done_session_id",
                    "done_by",
                    "dropped_by",
                ),
            ),
        ),
        # the pull requests outside the core repositories (docs/platform/pull-request-records.md, last step,
        # 20261223213000_pull_record_pull): overwritten by the next registration and by a stored review record, never
        # deleted; a change of `updated_at` alone keeps nothing, nor one of the time of the hub's own read
        # (`read_at`, 20261224101011_pull_record_pull_hub) or of the time it names for the next one (`read_due_at`,
        # 20261224111500_pull_record_pull_light), nor one of the hub's build of its facts of auto-merge or of the head
        # it asked the merge executor for (20261224121328_pull_record_pull_merge), as `core_pull_facts` keeps none,
        # nor one of the times of the newest reads that named the kept head (20261229161742_pull_record_pull_head_read),
        # nor the hold the page shows, which its trigger derives from the others, and who can merge
        # (20261231183000_pull_record_pull_hold, 20270101014500_pull_record_pull_by_person)
        "pull_record_pull": (
            Kept(
                ORG,
                ("id",),
                bumped=(
                    "updated_at",
                    "read_at",
                    "read_due_at",
                    "merge_head",
                    "merge_base",
                    "merge_facts",
                    "merge_failure",
                    "merge_built_at",
                    "merge_asked",
                    "head_read_at",
                    "head_confirmed_at",
                    "hold",
                    "hold_at",
                    "hold_by",
                    "merge_by",
                    "refused_by",
                    "hold_moved_at",
                    "by_person",
                ),
            ),
        ),
        # the facts of auto-merge the hub built (ADR-1316 P5, 20261215213012_core_pull_facts): a build that changes
        # nothing but its times keeps nothing (`proven_at`: 20261231132600_core_pull_facts_proven_at)
        "core_pull_facts": (Kept(ORG, ("repo_id", "number"), bumped=("built_at", "source_read_at", "proven_at")),),
        # the stored decision of a pull request (E-93, ADR-1869 part 1, 20261222132748_e93_pull_decision): a pass that
        # changes nothing but its times keeps nothing; the number of the blockers never changes without them
        # (20261229125830_decision_blockers_total), and what the page shows of facts too old to decide on decides
        # nothing (20261230223000_pull_decision_shown)
        "core_pull_decision": (
            Kept(
                ORG,
                ("repo_id", "number"),
                bumped=(
                    "assessed_at",
                    "facts_built_at",
                    "source_changed_at",
                    "blockers_total",
                    "shown_rules",
                    "shown_facts_built_at",
                ),
            ),
        ),
        # the CI entry posted on a head (PR-2915, 20261226132046_core_head_light): a failed post that changes only its
        # retry keeps nothing
        "core_head_light": (Kept(ORG, ("repo_id", "head_sha"), bumped=("posted_at", "tries", "next_at", "failure")),),
        # the check run that shows a dispatched run (ADR-3794, 20261228095911_core_run_check): a change of only its
        # retry keeps nothing
        "core_run_check": (Kept(ORG, ("repo_id", "run_id"), bumped=("posted_at", "tries", "next_at", "failure")),),
        # the newest move of a branch (ADR-3826, 20261231205000_core_base_move): a count and its time, which no earlier
        # one explains
        "core_base_move": (Kept(ORG, ("repo_id", "name"), bumped=("moved", "moved_at")),),
        # the check results the pull readers still wait for (ADR-4716, 20270102084109_core_pull_awaited): what a
        # reader goes on from after a restart, which an answer of GitHub settles; no earlier one explains anything
        "core_pull_awaited": (Kept(ORG, ("repo_id", "number"), bumped=("head_sha", "runs", "unordered", "at")),),
        # the stages of a merged core pull request (TASK-GLANCE, 20261214173809_core_pull_stages): the job
        # `glance.stages` overwrites the current row; a re-check that changes only its time and the branch head it saw
        # keeps nothing; `core_pull_revert` is append-only
        "core_pull_stage": (Kept(ORG, ("id",), bumped=("checked_at", "branch_sha")),),
        # agent combinations (ADR-1027, 20261212110500_agent_combinations): a task's combination never changes (its
        # trigger refuses it) and goes only with its task; a workgroup's default is overwritten by an admin
        # (agents/defaults.py)
        "task_combination": (Kept(TASK, ("task_id",)),),
        "wg_agent_default": (Kept(WG, ("wg_id",)),),
        # --- the community (hub-wide, ADR-069) ---
        "community_member": (Kept(HUB, ("user_id",), watched=("muted_at", "muted_by")),),
        "community_moderator": (Kept(HUB, ("user_id",)),),
        "community_request": (Kept(HUB, ("user_id",), excluded=("wrap", "wrap_sig")),),
    }
)
"""Pattern H: table -> its triggers of `hub.keep_row()` (module docstring)."""

ARCHIVED: tuple[str, ...] = (
    "context_object",
    "context_chunk",
    "attachment_object",
    "attachment_chunk",
    "metric_sample",
    "metric_rollup",
)
"""Pattern A: tables whose deleted rows move to `hub.<table>_removed` (module docstring)."""

ARCHIVES_RESTORED_BY = "20261214151831_restore_archives"
"""The migration that creates the six archives again wherever `20261214104832_drop_unneeded_archives` (#1133) dropped
them (DEV and STG); on a database that kept them it changes nothing. Where both are pending (production, a fresh
database) `agent-hub migrate` records the drop without running it (`agent_hub.db.migrate.RECORDED_ONLY`)."""

NARROWED_BY = "20261214164822_narrow_archives"
"""The migration of the owner's decision B of 2026-12-14 (KONZEPT E-66 amendment B, ADR-111 addendum B 2026-12-14),
after `ARCHIVES_RESTORED_BY`, which it requires and checks is applied: the archives of `ARCHIVED_WHEN` receive only
the rows named there, and the copy triggers of `NOT_ARCHIVED` are dropped. It deletes no stored row itself; the rows
of before went once with `20261215011719_empty_six_archives` (#1256, the owner's decision of 2026-12-15, applied on
production on 2026-12-15 before this migration), and this migration, applied late after it, keeps the emptied archives
from refilling at the old rate; the two end in the same state in either order."""

NOT_ARCHIVED: tuple[str, ...] = ("outbox_receipt", "request_nonce")
"""Tables whose deleted rows no archive receives since `NARROWED_BY` (class `not-archived`); their archives stay as
tables; rows archived before went with `20261215011719_empty_six_archives` (#1256), those archived after it go with the
classes `receipt-archive` and `nonce-archive` of `agent-hub storage-cleanup`."""

ARCHIVED_WHEN: Mapping[str, str] = MappingProxyType(
    {
        "context_chunk": (
            "the chunk of an object that no newer complete context checkpoint of the same session supersedes (live or"
            " archived): the last checkpoint of each session, logs and uploads; decided at"
            " the commit (deferred constraint trigger), the inverse of the class checkpoint-superseded"
        ),
        "metric_sample": (
            "a sample the rollup of its 5-minute bucket did not take in: a work VM sample that did not run"
            " (rollup.ran), a sample received after the newest sample its bucket's live rollup took in under the"
            " pass's late-commit bound (metric_rollup.received_through, at most the pass's start minus"
            " rollup.LATE_COMMIT_SECONDS; NULL for a rollup written before the column counts as not known),"
            " a sample of a bucket without a live rollup; kept 90 days (class sample-unrolled-expired)"
        ),
    }
)
"""Tables of `ARCHIVED` whose archive `NARROWED_BY` lets receive only some deleted rows (module docstring); every other
table of `ARCHIVED` moves every deleted row."""

KEEP_TABLES: tuple[str, ...] = ("row_history", *(f"{table}_removed" for table in (*ARCHIVED, *NOT_ARCHIVED)))
"""The append-only keep tables themselves."""

CLASSES = (
    "3a",
    "3b",
    "3c",
    "E-46",
    "projection",
    "seeded",
    "cursor",
    "additive",
    "kept",
    "not-archived",
    "owner-exception",
)
"""Why a table needs no copy: `3a` a secret, `3b` a privacy promise, `3c` derived at runtime (the reason says where
the information is), `E-46` screen content, `projection` rebuilt from an append-only log, `seeded` a migration seeds
it, `cursor` a position, `additive` an update only adds, `kept` the hub never deletes or overwrites the row,
`not-archived` the owner's decision B of 2026-12-14 names the rows as no information the hub must keep (KONZEPT E-66
amendment B), `owner-exception` an explicit exception of the owner to E-66 for exactly the rows its reason names,
recorded in KONZEPT part D."""

_DECISION_B = "not archived by the owner's decision B of 2026-12-14 (KONZEPT E-66 amendment B, ADR-111 addendum B)"
_MIRROR = (
    "rebuilt from the append-only github_delivery_raw in the order of seq by the projector itself on an operator's"
    " request (agent-hub ghmirror rebuild, ghmirror/rebuild.py), not by rebuild-projections: every overwritten fact is"
    " the delivery its row named in seq (ADR-2032 S3a, section 3.10 amendment of 2026-12-23)"
)

EXEMPT: Mapping[str, tuple[str, str]] = MappingProxyType(
    {
        "outbox_receipt": (
            "not-archived",
            f"{_DECISION_B}: a receipt 1 h below its device's position (outbox.prune_receipts); the resend check reads"
            " only the live table and answers a pruned origin_seq replayed. A receipt records only that and when an"
            " item of a device's outbox arrived (kind, SHA-256, status); what the item changed is in the rows its"
            " handler wrote, and an item that changed nothing - a repeated dfx_key_state announcement only moves"
            " dfx_issuer.announced_at, a bump column without a history row - leaves no other trace. Decision B names"
            f" these receipts, dfx_key_state included; {NARROWED_BY} dropped the copy trigger; outbox_receipt_removed"
            " keeps the rows archived before (20261215011719_empty_six_archives emptied it on 2026-12-15, #1256)"
            " until the class receipt-archive removes them",
        ),
        "request_nonce": (
            "not-archived",
            f"{_DECISION_B}: a request nonce outside the replay window of 600 s (request_nonce.purge; a use again past"
            " the window replaces its own row);"
            " the replay check reads only the live table. A nonce is a random value of the signer that guards against"
            " a replay; with its key and time it records only that a key signed a request, which for a read is no"
            f" other trace. Decision B names the nonces; {NARROWED_BY} dropped the copy trigger; request_nonce_removed"
            " keeps the rows archived before (20261215011719_empty_six_archives emptied it on 2026-12-15, #1256)"
            " until the class nonce-archive removes them",
        ),
        "push_key": ("3a", "the hub's private push key (ADR-456)"),
        "community_message": (
            "3b",
            "ADR-069 promises that a deletion erases the message: its content goes, its row with author, times and"
            " who deleted it stays in place (owner's decision pending)",
        ),
        "browser_live": ("E-46", "the newest live frame of a watched browser (REVIEW.md, Text only)"),
        "request_picture": (
            "E-46",
            "the newest picture of a check for humans, relayed only: the hub stores no pictures (owner's decision of"
            " 2026-12-12, ADR-100 amendment)",
        ),
        "event_pruned": (
            "E-46",
            "the counts of the removed terminal and browser events and of the stored event contents of before"
            " 2026-12-14 (class event-contents-2026-12, owner's decision of 2026-12-15); only grows",
        ),
        "renewal_claim": (
            "3c",
            "a claim of 15 min on the renewal of a subscription login, replaced by the device's next one; what it"
            " renewed is a version of the record, kept in credential's own history (migration"
            " 20261228114003_renewal_claim)",
        ),
        "quota_unopened": (
            "3c",
            "the newest version of a record a device could not open, counted for an hour by the election of the"
            " measuring device alone (migration 20261228114003_renewal_claim)",
        ),
        "sign_in_place": (
            "3c",
            "which automatic sign-ins of a device run or wait now, written anew by its next report; the login itself is"
            " its device request with every transition in the audit, or a version of the record (migration"
            " 20270102090112_sign_in_places)",
        ),
        "ci_wait": (
            "3c",
            "a lease of 60 s: when a CI controller last asked for room and found none, renewed by its next question;"
            " the check itself is in the events of its task (ADR-2852, 20261230110000_measuring_capacity_bound)",
        ),
        "browser_watch": ("3c", "watch leases of 30 s; who watched is in the audit (read.stream.browser)"),
        "access_pending": (
            "3c",
            "an open decision per occasion, subject and trigger, made open again by the next change and closed by its"
            " decision; the decisions are in session_access and the audit chain (models.pending, migration"
            " 20261218193348_access_pending)",
        ),
        "hub_wait": (
            "3c",
            "a measurement of the running process: which lock or queue its own work waited for, and which work held it;"
            " a ring that overwrites its oldest row, as the log of the process does (agent_hub.db.lockwatch, migration"
            " 20261231143000_hub_wait)",
        ),
        "access_candidate": (
            "3c",
            "derived from the records, uses and logs (ADR-1963, job access.candidate_rows): a rebuild overwrites a"
            " row and removes the row of a release that no longer exists, owner's decision of 2026-12-22 (migration"
            " 20261222133005_access_candidate)",
        ),
        "access_candidate_list": (
            "3c",
            "the versions of a prepared candidate list, overwritten by its rebuild (ADR-1963, migration"
            " 20261222133005_access_candidate)",
        ),
        "device_decision_carry": (
            "additive",
            "one row per device that reported a former operator root; the job only sets decided_at once, the decision"
            " is in device_decision and the audit chain (ADR-820, migration 20261221211500_device_decision)",
        ),
        "pr_fix_state": ("cursor", "the newest version of a pull request auto-fix decided, its lock row (ADR-1088)"),
        "subscription_address_head": (
            "3c",
            "the current row of subscription_address per record and organization, replaced only by the insert trigger"
            " of that append-only table, which keeps every row it replaces (ADR-1892 section 6c, migration"
            " 20261224090137_subscription_address_head)",
        ),
        "merge_obligation_open": (
            "3c",
            "the links of the open merge obligations, added and removed only by the insert triggers of merge_obligation"
            " and merge_obligation_step, whose append-only rows keep every change"
            " (20261226171500_merge_obligation_open)",
        ),
        "subscription_usage_hour": (
            "3c",
            "the sums of subscription_usage per UTC hour, kept by its trigger and its back-fill; the rows they sum keep"
            " their own history (20261225031248_subscription_usage_hour)",
        ),
        "token_usage_person_day": (
            "3c",
            "the sums of token_usage per day, added to by the job subscriptions.sum_usage_days alone; the rows they sum"
            " are never deleted (20261226115432_usage_day)",
        ),
        "token_usage_access_day": ("3c", "as token_usage_person_day, per access kind (20261226115432_usage_day)"),
        "subscription_usage_org_day": (
            "3c",
            "the sums of subscription_usage per day, added to by the job subscriptions.sum_usage_days alone, gone with"
            " their record; the rows they sum keep their own history (20261226115432_usage_day)",
        ),
        "subscription_usage_person_day": (
            "3c",
            "as subscription_usage_org_day, per person (20261226115432_usage_day)",
        ),
        "token_usage_late": (
            "3c",
            "a difference on its way into the day sums, deleted by the step that adds it there; the row it came from is"
            " in token_usage (20261226115432_usage_day)",
        ),
        "subscription_usage_late": ("3c", "as token_usage_late, of subscription_usage (20261226115432_usage_day)"),
        "schema_version": ("3c", "written by `agent-hub migrate` only"),
        "dedupe_slot": ("3c", "the operation keeps dedupe_epoch and dedupe_tag, its course is in operation_transition"),
        "task_attention": ("3c", "derived from the task's events and operations (ADR-076, job attention.backfill)"),
        "deploy_attention": (
            "3c",
            "derived from a deploy target, its mailbox and the workgroup's access (ADR-849 section 7, job"
            " deploy.attention)",
        ),
        "org_access_totals": (
            "3c",
            "the totals of an organization's members, passkeys, agents, sessions and devices, counted from those tables"
            " and replaced only by the job's own steps (orgs.access_totals, ADR-1811); never deleted, not exported",
        ),
        "task_count": (
            "3c",
            "the kept counts per workgroup and key, raised and lowered only by the job tasks.counts; every "
            "task is in hub.task (20261223094944_task_counts_kept)",
        ),
        "task_count_closed": (
            "3c",
            "the kept counts of the closed tasks per quarter hour, written only by the job tasks.counts "
            "(20261223094944_task_counts_kept)",
        ),
        "task_count_key": (
            "3c",
            "the key each task was last counted under, replaced only by the job tasks.counts "
            "(20261223094944_task_counts_kept)",
        ),
        "task_count_wg": (
            "3c",
            "the state of each workgroup's kept counts, written only by the job tasks.counts "
            "(20261223094944_task_counts_kept)",
        ),
        "release_todos_due": (
            "3c",
            "the open request of the count of a repository's release pull requests, overwritten by every new request"
            " and marked by the job records.contained; the count is a kept column of the release pull request's row"
            " of core_pull, whose changes core_pull keeps (20261224090000_release_todos_due)",
        ),
        "model_retry_due": (
            "3c",
            "the open mark of a model credential write that left tasks of its owner for after its answer, overwritten"
            " by every such write and marked done by the scheduler's worker or the job scheduler.reschedule; the"
            " attempts are in session, its transitions and the audit chain (20261224160512_model_retry_due)",
        ),
        "org_rotation_record": (
            "3c",
            "a record on its way into credential: the switch of the rotation copies it there, an upload no switch used"
            " never was a record of the organization; the rotation is in the audit chain, and no kept row of credential"
            " carries a ciphertext either (20261225014115_org_rotation_record)",
        ),
        "support_access_due": (
            "3c",
            "the first accesses of support persons still to be told: the job support.tell_access takes off what it"
            " told; each access stays in support_access, what was told in notification (ADR-096 section 5, migration"
            " 20261227101518_support_access_due)",
        ),
        "support_people_due": (
            "3c",
            "the organizations still to be told that a person joined or left support: the job support.tell_people takes"
            " off what it told; the change stays in platform_entry, what was told in audit and notification (ADR-096"
            " section 5, migration 20270102014000_support_people_due)",
        ),
        "task_count_job": (
            "3c",
            "the one row of the job tasks.counts: its watermark and failures (20261223094944_task_counts_kept)",
        ),
        "task_count_by": (
            "3c",
            "the kept counts per dimension, value and key, raised and lowered only by the job tasks.counts; every "
            "task is in hub.task (20261223162335_task_counts_by)",
        ),
        "task_count_by_closed": (
            "3c",
            "the kept counts of the closed tasks per dimension, value and quarter hour, written only by the job "
            "tasks.counts (20261223162335_task_counts_by)",
        ),
        "vm_image_executor": (
            "3c",
            "the central executors the job images.loop last verified as keepers of VM images, with the time of that"
            " verification, replaced by each pass, which deletes the rows of the executors it no longer verifies;"
            " derived from hub.central_certificate, the verified platform log and hub.device, which keep every change"
            " (ML-05, 20261223114500_vm_images)",
        ),
        "milestone_pr_check": (
            "3c",
            "the marks of the rows of milestone_pr whose kept state can be wrong, removed by the job"
            " milestones.evaluate after its last check of them; the state itself is in pr_link and pr_link_watch"
            " (20261226105659_milestone_pr_state)",
        ),
        "session_open_count": (
            "3c",
            "the folded number of open sessions per workgroup and VM, summed from session_open_delta by the job"
            " monitoring.session_counts and removed at 0; every session is in hub.session"
            " (20261222182519_session_active_order)",
        ),
        "audit_count_closed": (
            "3c",
            "the counts of audit_count_open whose UTC day or seven days are over, moved there by the job audit.counts;"
            " every row is in hub.audit (20261227073011_audit_count_closed)",
        ),
        "audit_count_open": (
            "3c",
            "the number of audit rows per workgroup, organization, action and result in ten minutes, a UTC day"
            " and seven days with their seq range, counted by the job audit.counts; every row is in hub.audit"
            " (20261226113000_audit_counts, 20261227042009_count_weeks)",
        ),
        "audit_prefix_count": (
            "3c",
            "the number of audit rows per workgroup, organization, prefix of an action, ten minutes and UTC day with"
            " their seq range, counted by the job audit.counts; every row is in hub.audit"
            " (20261226113000_audit_counts)",
        ),
        "session_figure": (
            "3c",
            "one row per session with the sums of its usage_counter, charge, session and operation rows, kept by their"
            " triggers and the job analysis.session_figures (20261226123000_session_figures)",
        ),
        "model_name": (
            "3c",
            "one row per model with its name in the catalog of the configuration, written by the job models.names"
            " (20261229060700_model_name)",
        ),
        "org_model_list": (
            "3c",
            "the model list of an organization for each of its members, computed from the model catalog, the settings,"
            " the records of model access, their readings and limits by the job models.lists"
            " (20270101113202_org_model_list)",
        ),
        "org_model_list_alive": (
            "3c",
            "one row, the mark by which the job models.lists says that it lives and since when without a gap,"
            " written again by each of its passes with the hub clock (20270102023127_org_model_list_alive)",
        ),
        "task_figure": (
            "3c",
            "one row per task with the sums of its sessions' usage_counter, metric_total, metric_rollup and"
            " reservation_counter rows, computed by the job consumption.task_figures (20261229023000_task_figures)",
        ),
        "pr_link_state": (
            "3c",
            "one row per link of a pull request with the state, reason, person, age class and facts the lists read,"
            " computed by the job contexts.link_states from pr_link, pr_link_watch, pr_link_pull, auto_merge_state,"
            " core_pull and core_repo (20261229143000_pr_link_state)",
        ),
        "pr_link_figure": (
            "3c",
            "the numbers of links per workgroup, person, age bound and figure, counted from pr_link_state by the job"
            " contexts.link_states (20261229143000_pr_link_state)",
        ),
        "pr_link_task_total": (
            "3c",
            "the number of links in the list of each task, counted from pr_link and pr_link_state by the job"
            " contexts.link_states and by a member's change of a link (20261229143000_pr_link_state)",
        ),
        "subscription_overview": (
            "3c",
            "the figures of a person's subscriptions a small view shows, computed from the subscriptions, their"
            " readings and their use by the job subscriptions.overview (20261230190000_subscription_overview)",
        ),
        "alert_input": (
            "3c",
            "measured values the job alerts.evaluate keeps while a window of an alert rule reads them (ADR-4754)",
        ),
        "list_total": (
            "3c",
            "the totals of the device lists and of a workgroup's outdated VMs, counted from device, org_member,"
            " wg_device and vm by the job workgroups.list_totals (20261229204500_list_totals)",
        ),
        "wg_merge_constraints_state": (
            "3c",
            "what the kept merge constraints of a workgroup are worth now, written by the triggers of event and"
            " wg_merge_constraints from the two (20261231214800_merge_constraints_state); what the admins were told is"
            " in notification, what was taken up again in merge_request",
        ),
        "community_reader": (
            "3c",
            "the community figures of each reader, written by the triggers of community_member and community_message"
            " from the two (20270101140428_community_reader)",
        ),
        "list_total_due": (
            "3c",
            "the marks of the totals a change moved, removed by the job workgroups.list_totals with its count; the"
            " changes are in their own tables (20261229204500_list_totals)",
        ),
        "attention_org_total": (
            "3c",
            "the open tasks of each person per organization and situation, counted from task_attention, org_member and"
            " wg_access by the job attention.organizations (20270102011540_attention_org_total)",
        ),
        "attention_org_due": (
            "3c",
            "the marks of the numbers a change moved, removed by the job attention.organizations with its count; the"
            " changes are in their own tables (20270102011540_attention_org_total)",
        ),
        "attention_org_day": (
            "3c",
            "the starts of a day a person's browsers named, which say when the tasks counted for them begin; the job"
            " attention.organizations removes them after two days (20270102100020_attention_org_done)",
        ),
        "attention_org_done": (
            "3c",
            "the tasks closed since such a start per person and organization, counted from task_attention, org_member"
            " and wg_access by the job attention.organizations (20270102100020_attention_org_done)",
        ),
        "attention_org_done_due": (
            "3c",
            "the marks of these numbers a change moved, removed by the job attention.organizations with its count; the"
            " changes are in their own tables (20270102100020_attention_org_done)",
        ),
        "pr_task_part": (
            "3c",
            "the tasks that took part in a pull request with their newest time, written by the triggers of"
            " pr_involvement and pr_link from the two (20270102011538_pr_task_part)",
        ),
        "pr_part_total": (
            "3c",
            "the number of these tasks per pull request, written by the same triggers (20270102011538_pr_task_part)",
        ),
        "pr_same_tag": (
            "3c",
            "the tags devices named as one pull request, each with the one that stands for all; every naming of links"
            " is in the audit (pr.same), and a device names them again with each row (20270102100010_pr_same_part)",
        ),
        "pr_same_part": (
            "3c",
            "the tasks that took part in such a pull request with their newest time, written by the triggers of"
            " pr_same_tag and pr_task_part from the two (20270102100010_pr_same_part)",
        ),
        "pr_same_total": (
            "3c",
            "the number of these tasks per such pull request, written by the same triggers"
            " (20270102100010_pr_same_part)",
        ),
        "release_total": (
            "3c",
            "the totals of the reviews and of the grants of each release per person, counted from org_member,"
            " core_repo, core_pull, core_pull_facts, wg, wg_access and merge_grant by the job release.totals"
            " (20270101203000_release_total)",
        ),
        "release_total_due": (
            "3c",
            "the marks of the totals of the releases a change moved, removed by the job release.totals with its"
            " count; the changes are in their own tables (20270101203000_release_total)",
        ),
        "session_figure_delta": (
            "3c",
            "the changes of the sessions' figures the triggers insert, deleted when the job analysis.session_figures"
            " folds them into session_figure; their rows are in usage_counter, charge, session and operation",
        ),
        "session_open_delta": (
            "3c",
            "the changes of the open sessions' numbers the triggers of hub.session insert, deleted when the job"
            " monitoring.session_counts folds them into session_open_count; every session is in hub.session",
        ),
        "cost_day_delta": (
            "3c",
            "the differences the triggers of hub.cost_hour insert, deleted when the job costs.days folds them into the"
            " kept sums; every hour row is in hub.cost_hour (ADR-1010 section 4a, 20261226115850_cost_day)",
        ),
        "cost_day": (
            "3c",
            "the computed costs summed per UTC day and type, written only by the job costs.days from the rows of"
            " hub.cost_hour, which are never deleted (ADR-1010 section 4a)",
        ),
        "cost_day_task": ("3c", "as cost_day, per UTC day and task (ADR-1010 section 4a)"),
        "cost_day_task_hours": (
            "3c",
            "as cost_day, per UTC day and task the running sums per hour (ADR-1010 section 4a)",
        ),
        "cost_day_session": ("3c", "as cost_day, the tokens per UTC day and session (ADR-1010 section 4a)"),
        "cost_day_model": ("3c", "as cost_day, the tokens per UTC day and model (ADR-1010 section 4a)"),
        "cost_day_task_model": ("3c", "as cost_day, the tokens per UTC day, task and model (ADR-1010 section 4a)"),
        "cost_day_org": (
            "3c",
            "the state of an organization's kept sums and the times and number of their checks, written by the job"
            " costs.days and a restore; a difference is also in the hub's log (ADR-1010 section 4a)",
        ),
        "operation_count": (
            "3c",
            "the folded number of operations per workgroup, UTC hour, day and seven days, type, state and error code,"
            " from operation_count_delta by the job analysis.operation_counts and removed at 0; every operation is in"
            " hub.operation (20261226160742_operation_counts, 20261227042009_count_weeks)",
        ),
        "operation_count_delta": (
            "3c",
            "the changes of the operations' numbers the triggers of hub.operation insert, deleted when the job"
            " analysis.operation_counts folds them into operation_count; every operation is in hub.operation",
        ),
        "core_pull_next": (
            "3c",
            "what happens next on an open pull request (20261228113748_core_pull_next), replaced by a hub from before"
            " core_pull_shown holds it (20261229140500_pull_figures); derived from tables that keep their own history",
        ),
        "core_pull_shown": (
            "3c",
            "what a list shows of an open pull request, replaced when the job coordinator.next_steps works out another"
            " answer (pulls.shown, 20261229140500_pull_figures); derived from tables that keep their own history",
        ),
        "core_pull_merge_after": (
            "3c",
            "by which level Review 2 follows the merge of a core pull request as its page shows it, replaced when the"
            " job automerge.merge_after, coordinator.next_steps or a changed release works out another answer"
            " (20261231233800_merge_after_stored); derived from tables that keep their own history",
        ),
        "core_pull_wait": (
            "3c",
            "what the next step of an open pull request waits for now, replaced when the job openpulls.sweep sees"
            " another wait (openpulls.wakes, 20261231071500_core_pull_order_limit); every order the guard made for it"
            " is in core_pull_order with its step",
        ),
        "covered_pull_shown": (
            "3c",
            "what a list shows of an open pull request of a covered repository, replaced as core_pull_shown"
            " (20261230120622_covered_pulls); derived from covered_pull, which keeps its own history",
        ),
        "covered_cursor": (
            "cursor",
            "the last stored delivery whose repository name the job pulls.covered_repos took over (ADR-4518), and"
            " what that job last worked out of the repositories outside the figures, derived from covered_repo and"
            " core_repo, which keep their own history (20261231013000_covered_follow_up)",
        ),
        "core_pull_counted": (
            "3c",
            "which repositories of the overview setting have a current count, replaced as core_pull_shown"
            " (20261229140500_pull_figures); the setting is in core_pull_overview, the read in core_repo",
        ),
        "core_repo_worked": (
            "3c",
            "when a pass last worked out every open pull request of a core repository, only moved forward"
            " (20270101172000_core_repo_worked); derived from core_pull and core_pull_shown",
        ),
        "core_pull_figure": (
            "3c",
            "the figures over the rows of core_pull_shown, replaced in the transaction that changes these"
            " (20261229140500_pull_figures); their course is in core_pull_open_snapshot and core_pull_open_person",
        ),
        "core_pull_person_figure": (
            "3c",
            "the figures per responsible person over the rows of core_pull_shown and covered_pull_shown, replaced as"
            " core_pull_figure and removed once nothing is counted (20261231092500_pull_person_figures); their course"
            " is in core_pull_open_person",
        ),
        "core_pull_open_window": (
            "3c",
            "what the chart of open pull requests says beside its line, replaced when the job pulls.open_history counts"
            " its slots again (20261229140500_pull_figures); derived from the append-only core_pull_open_slot",
        ),
        "pull_life": (
            "3c",
            "when a pull request of a counted repository was open, replaced when it ends, is reopened or GitHub names"
            " its times again, and removed once another repository took the name (20261231104300_pull_course); derived"
            " from GitHub, which the job pulls.lives asks again, and from core_pull and covered_pull, which keep their"
            " own history",
        ),
        "pull_life_repo": (
            "3c",
            "when GitHub was last asked for these times and is asked next, replaced by the job pulls.lives"
            " (20261231104300_pull_course); the state of its reads alone",
        ),
        "pull_course": (
            "3c",
            "what the course of the open pull requests counts, replaced by every count of the job pulls.course"
            " (20261231104300_pull_course); derived from pull_life, core_pull and covered_pull",
        ),
        "pull_course_line": (
            "3c",
            "the lines of that course, replaced when the job pulls.course counts another one and removed once nothing"
            " counts for one (20261231104300_pull_course); derived as pull_course",
        ),
        "core_pull_acts": (
            "3c",
            "what a person may do on a pull request as its page shows it, replaced when the job personacts.offers works"
            " out another answer (20261228164000_person_offers); derived from tables that keep their own history",
        ),
        "release_own": (
            "3c",
            "what a person may do with a release as its page shows it, replaced as core_pull_acts"
            " (20261228164000_person_offers); derived from tables that keep their own history",
        ),
        "core_default_answer": (
            "3c",
            "GitHub's answer per core repository and head of its default branch, replaced by the next read that asks it"
            " and removed beyond heads.ANSWERS_MAX by every read and push (ADR-695 addendum of 2026-12-30,"
            " 20261230100000_core_default_ancestry); derived from GitHub, which the reads ask again",
        ),
        "fleet_answer": (
            "3c",
            "one row, the newest answer of GET /v1/platform/fleet the hub built, replaced by the next build"
            " (platform.fleet_store, 20261226085904_fleet_answer); derived from the tables it reads, which keep their"
            " own history",
        ),
        "metric_latest": (
            "3c",
            "the key, device, session, state and six figures of the newest sample of each entity, replaced only by a"
            " newer sample;"
            " every sample is in metric_sample and metric_sample_removed (outbox.handlers_metrics.LATEST)",
        ),
        "metric_rollup_2h": (
            "3c",
            "the sums of the 5-minute rollups of a two-hour bucket, replaced only by their recomputation; the rollups"
            " are in metric_rollup and metric_rollup_removed (monitoring.rollup.COARSE_FILL)",
        ),
        "device_capacity_step": (
            "3c",
            "a device's averaged CPU and memory per chart step, replaced only by their recomputation; the rollups are"
            " in metric_rollup and metric_rollup_removed (monitoring.rollup.STEP_FILL)",
        ),
        "fleet_device_step": (
            "3c",
            "the sums of a device's load measurements per chart step, replaced only by their recomputation; the"
            " measurements are in the append-only device_load (platform.fleet_steps, 20261226213000_fleet_steps)",
        ),
        "fleet_platform_step": (
            "3c",
            "the load and the work of the platform per chart step, replaced only by their recomputation; the device"
            " steps are in fleet_device_step, the rollups in metric_rollup and metric_rollup_removed"
            " (platform.fleet_steps, 20261226213000_fleet_steps)",
        ),
        "subscription_step": (
            "3c",
            "the figure of a record's newest sample of an owner at the end of each step, as the previous hub code"
            " writes it; empty since its rows moved to subscription_course, written only by that code after a"
            " rollback; the samples are in subscription_sample and row_history (20261224091001_subscription_step,"
            " 20261226203500_subscription_course)",
        ),
        "operator_step": (
            "3c",
            "the same per device and token file, empty since 20261227165119_no_token_files; the samples are in"
            " operator_sample and row_history (20261224091001_subscription_step)",
        ),
        "subscription_course": (
            "3c",
            "the figure of a record's newest sample of an owner at the end of each step, packed per step length; an"
            " element replaced only by a sample that is not older and removed once its length no longer keeps it; the"
            " samples are in subscription_sample and row_history (subscriptions.steps,"
            " 20261226203500_subscription_course)",
        ),
        "operator_course": (
            "3c",
            "the same per device and token file, empty since 20261227165119_no_token_files; the samples are in"
            " operator_sample and row_history (20261226203500_subscription_course)",
        ),
        "subscription_step_gap": (
            "3c",
            "the key of a record's sample whose steps a request wrote only near it, deleted when the job"
            " subscriptions.fill_gaps has written the rest; the samples are in subscription_sample and row_history"
            " (subscriptions.steps, 20261226092037_subscription_step_gap)",
        ),
        "operator_step_gap": (
            "3c",
            "the same per device's sample of a token file, empty since 20261227165119_no_token_files; the samples are"
            " in operator_sample and row_history (20261226092037_subscription_step_gap)",
        ),
        "subscription_newest": (
            "3c",
            "the figures of an owner's newest sample of a record from its time on, replaced only by a sample that is"
            " not older; the samples are in subscription_sample and row_history (subscriptions.steps,"
            " 20261224221700_subscription_newest)",
        ),
        "operator_newest": (
            "3c",
            "the same per device, token file and whether the sample read it, empty since"
            " 20261227165119_no_token_files; the samples are in operator_sample and row_history"
            " (20261224221700_subscription_newest)",
        ),
        "runner_usage_entity": (
            "3c",
            "a session's or work VM's first and last measured 5-minute bucket and its person, widened only by the"
            " rollup pass; the rollups are in metric_rollup and metric_rollup_removed"
            " (monitoring.rollup.USAGE_ENTITY_FILL)",
        ),
        "runner_usage_last": (
            "3c",
            "how many entities of runner_usage_entity have their last measured bucket on a day, moved with them by the"
            " rollup pass (monitoring.rollup.USAGE_ENTITY_FILL)",
        ),
        "runner_usage_day": (
            "3c",
            "the sums of runner_usage_2h per UTC day, replaced only by their recomputation"
            " (monitoring.rollup.USAGE_DAYS_FILL)",
        ),
        "runner_usage_2h": (
            "3c",
            "the sums of the two-hour rollups per workgroup, person and kind, replaced only by their recomputation; the"
            " rollups are in metric_rollup_2h (monitoring.rollup.USAGE_FILL)",
        ),
        "runner_usage_hour": (
            "3c",
            "the core-seconds of the 5-minute rollups per workgroup, UTC hour, person and kind, replaced only by their"
            " recomputation; the rollups are in metric_rollup and metric_rollup_removed (monitoring.rollup.HOURS_FILL)",
        ),
        "runner_usage_hour_kind": (
            "3c",
            "the sums of runner_usage_hour per workgroup, UTC hour and kind, replaced only by their recomputation"
            " (monitoring.rollup.HOUR_KINDS_FILL)",
        ),
        "runner_usage_person_hour": (
            "3c",
            "the sums of runner_usage_hour per workgroup, UTC hour and person, replaced only by their recomputation"
            " (monitoring.rollup.PERSON_HOURS_FILL)",
        ),
        "runner_usage_person_day": (
            "3c",
            "the sums of runner_usage_hour per workgroup, UTC day and person, replaced only by their recomputation"
            " (monitoring.rollup.PERSON_DAYS_FILL)",
        ),
        "ci_vm": (
            "3c",
            "a work VM the runtime items named a CI VM, written once and never changed; the items are counted in"
            " reservation_counter (monitoring.rollup.CI_VMS_FILL)",
        ),
        "test_vm": (
            "3c",
            "a work VM whose samples named the purpose test_run or ci, written once and never changed"
            " (outbox.handlers_metrics, ADR-1836)",
        ),
        "org": ("projection", "rebuilt from membership_entry (orgs/projection.py)"),
        "org_member": ("projection", "rebuilt from membership_entry (orgs/projection.py)"),
        "org_member_span": ("projection", "rebuilt from membership_entry (orgs/projection.py)"),
        "org_device": ("projection", "rebuilt from membership_entry (orgs/projection.py)"),
        "wg": ("projection", "rebuilt from membership_entry (orgs/projection.py)"),
        "wg_access": ("projection", "rebuilt from membership_entry (orgs/projection.py)"),
        "wg_device": ("projection", "rebuilt from membership_entry (orgs/projection.py)"),
        "support_release": ("projection", "rebuilt from membership_entry (support/store.py)"),
        "support_person": ("projection", "rebuilt from platform_entry (support/projections.py)"),
        # the mirror of ADR-2032 S3a (20261222201947_github_mirror): written only from the append-only
        # github_delivery_raw, each row naming the delivery that wrote it (`seq`); a trigger of `hub.keep_row()` would
        # select these rows of no organization as `hub`, which every organization's export carries
        "gh_repo": ("projection", f"{_MIRROR} (ghmirror/store.py)"),
        "gh_pull": ("projection", f"{_MIRROR} (ghmirror/store.py)"),
        "gh_label": ("projection", f"{_MIRROR} (ghmirror/store.py)"),
        "gh_comment": ("projection", f"{_MIRROR} (ghmirror/store.py)"),
        "gh_a38_review": ("projection", f"{_MIRROR}, derived from the comment's text (ghmirror/store.py)"),
        "gh_check_run": ("projection", f"{_MIRROR} (ghmirror/checkstore.py)"),
        "gh_status": ("projection", f"{_MIRROR} (ghmirror/checkstore.py)"),
        "gh_workflow_run": ("projection", f"{_MIRROR} (ghmirror/checkstore.py)"),
        "gh_review": ("projection", f"{_MIRROR} (ghmirror/reviewstore.py)"),
        "gh_review_thread": ("projection", f"{_MIRROR} (ghmirror/reviewstore.py)"),
        "gh_compare": (
            "3c",
            "the comparison's current result per row of core_pull and core_review, recomputed by each pass of"
            " ghmirror.compare; each new difference is counted in gh_count (ADR-2032 S3a, ghmirror/compare.py)",
        ),
        "gh_position": (
            "cursor",
            "the projector's position in github_delivery_raw and the comparison's positions in core_pull and"
            " core_review, moved by their jobs (ADR-2032 S3a, ghmirror/projector.py, ghmirror/compare.py)",
        ),
        "gh_count": ("additive", "an update only adds (ADR-2032 S3a, ghmirror/projector.py)"),
        "gh_total": (
            "3c",
            "the running totals of gh_count, gh_compare and the open reasons of gh_sync_reason, moved with their rows;"
            " agent-hub ghmirror totals counts them again from those rows (ADR-2032 S3a, ghmirror/totals.py)",
        ),
        "gh_sync_reason": (
            "kept",
            "never deleted; closed_at and closed_seq are set once by a newer fact of the object, or as the reason is"
            " recorded for a delivery whose object cannot be read (ADR-2032 S3a, ghmirror/store.py)",
        ),
        "platform_role": ("projection", "rebuilt from platform_entry (platform/projections.py)"),
        "platform_policy": ("projection", "rebuilt from platform_entry (platform/projections.py)"),
        "whiteboard_entry": ("projection", "rebuilt from the whiteboard events (whiteboards/projection.py)"),
        "report_task": ("projection", "rebuilt from audit by the job reports.project (reports/projection.py)"),
        "report_topic": ("projection", "rebuilt from audit by the job reports.project (reports/projection.py)"),
        "report_sprint_series": (
            "projection",
            "rebuilt from audit by the job reports.project (reports/projection.py)",
        ),
        "report_sprint": ("projection", "rebuilt from audit by the job reports.project (reports/projection.py)"),
        "report_scope_wg": ("projection", "rebuilt from audit by the job reports.project (reports/projection.py)"),
        "report_worklog": ("projection", "rebuilt from audit by the job reports.project (reports/projection.py)"),
        "report_cursor": (
            "cursor",
            "one row, how far the job reports.project read the audit chain (ADR-906 section 7), written by its first"
            " step and moved by its steps, put back to seq 0 with the marker reset_at by agent-hub reports-reset;"
            " derived from hub.audit; not exported, so a restored hub projects again",
        ),
        "step_wake_cursor": (
            "cursor",
            "one row, up to which transition the job notifications.wake_steps looked for the ends of subagents nobody"
            " told, only moved forward (20270101012500_step_wake_ends, ADR-4685); not exported, so a restored hub looks"
            " back an hour",
        ),
        "device_ping_turn": (
            "cursor",
            "one row per device whose page of pings once left some out: which of them its last part shows now"
            " (20270101180000_device_ping_turn, ADR-4685 section 4), replaced by the next turn; not exported, so a"
            " restored hub begins a round",
        ),
        "metric_rollup_cursor": ("seeded", "one row, how far the rollup looked; restore replaces the seeded row"),
        "prompt_steps_by_time": ("seeded", "one row of the migration; restore replaces the seeded row"),
        "org_member_span_fill": (
            "cursor",
            "one row, the cursor of the one-time fill of the membership spans, seeded as done on a hub without an org"
            " (20261227003000_org_member_span_fill_seed), else written by the job's first pass and moved by the fill"
            " (orgs.fill_member_spans); no row: the fill has not started; not exported, so a restore keeps the seeded"
            " row",
        ),
        "fleet_step_cursor": (
            "cursor",
            "one row, the cursor of the pass of the fleet's steps and its back-fill, seeded by its migration and moved"
            " by each pass (platform.fleet_steps, 20261226213000_fleet_steps); not exported, so a restore keeps the"
            " seeded row and the hub computes the steps again",
        ),
        "fleet_work_mark": (
            "additive",
            "one row per 21600-s step whose work a rollup pass changed: an update only counts its marks up or raises"
            " the count of them done to one it read (rollup.mark_fleet_steps, platform.fleet_steps,"
            " 20261228004001_fleet_work_mark); never deleted",
        ),
        "subscription_step_fill": (
            "cursor",
            "one row, the cursor of the one-time backfill of the step tables, seeded by its migration and moved by"
            " each step (subscriptions.fill_steps, 20261224093006_subscription_step_fill); not exported, so a restore"
            " keeps the seeded row and the hub fills again",
        ),
        "subscription_usage_hour_fill": (
            "cursor",
            "one row, the mark of the one-time back-fill of subscription_usage_hour, written by the job's first pass"
            " and moved by each hour (subscriptions.fill_usage_hours, 20261225031248_subscription_usage_hour); no row:"
            " it has not started; not exported, so a restored hub fills again",
        ),
        "usage_day_fill": (
            "cursor",
            "one row per source, which hours are in the day sums, written by the job's first pass and moved by each"
            " hour (subscriptions.sum_usage_days, 20261226115432_usage_day); no row: none is; not exported, so a"
            " restored hub sums again",
        ),
        "audit_verify": (
            "cursor",
            "one row, how far the job audit.verify verified the audit chain (ADR-1191), written by its first step and"
            " moved by its steps; derived from hub.audit; not exported, so a restored hub verifies its chain again",
        ),
        "audit_count_cursor": (
            "cursor",
            "one row, the last audit row the job audit.counts took into audit_count_open, seeded by its migration and"
            " moved by its steps (V54, 20261226113000_audit_counts); not exported, a restore counts its audit again",
        ),
        "topic_move_scan": (
            "cursor",
            "one row, the place of the round of the job workflows.moves over every topic (V-PR2190-b), written by its"
            " first pass and moved by its passes; no row: the round starts at the first topic; not exported, so a"
            " restored hub starts the round again",
        ),
        "market_price": ("seeded", "append-only by grant; restore replaces the seeded rows"),
        "event_audit_cover": ("cursor", "how far the audit job summarised a scope"),
        "scope_head": ("cursor", "the newest seq of a scope"),
        "device_stream": ("cursor", "a device's outbox position"),
        "task_counter": ("cursor", "the next task number of an org"),
        "topic_key_counter": ("cursor", "the next key number of a topic and the start of its keys (ADR-906 section 2)"),
        "topic_type_list": ("cursor", "the version of a topic's list of types, counted up (ADR-906 section 2)"),
        "usage_daily": ("additive", "an update only adds"),
        "usage_model_counter": ("additive", "an update only adds"),
        "token_usage": ("additive", "an update only adds (ADR-896 section 8)"),
        "reservation_counter": ("additive", "an update only adds"),
        "cost_hour": ("additive", "an update only adds (ADR-1010 section 4)"),
        "unheld_cost_hour": ("additive", "an update only adds (ADR-1085 D15, 20261214122510_unheld_cost_hour)"),
        "metric_total": ("additive", "an update only folds new samples in"),
        "charge_daily": ("additive", "an update only adds; every charge is in charge"),
        "charge_person_daily": ("additive", "an update only adds; every charge is in charge"),
        "credit_account": ("additive", "the balance; every booking is in credit_entry"),
        "credit_origin": (
            "additive",
            "the purchased and other credit of an org; every change is a credit_entry or a charge_cover (ADR-1104)",
        ),
        "referral_earning": (
            "additive",
            "a referrer's earnings per invitation and UTC day: an update only adds until the row is booked, then the"
            " booking is set once; every earning's source is in charge_cover or referral_paid (ADR-1104)",
        ),
        "ui_health_daily": (
            "additive",
            "anonymous counters, an update only adds; the trigger ui_health_daily_kept refuses every delete",
        ),
        "ui_health_slot": (
            "additive",
            "anonymous counters, an update only adds; the trigger ui_health_slot_kept refuses every delete",
        ),
        "operation": (
            "kept",
            "never deleted; its states are in operation_transition, executor_id is set once with the decision"
            " (20261210111730_central_executor, operations/register.py)",
        ),
        "session_ping": ("kept", "never deleted; a delivered ping keeps delivered_at"),
        "core_head_write": (
            "kept",
            "never changed or deleted (no UPDATE or DELETE grant): one row per succeeded push or rebase in a core"
            " repository with the head it published (ADR-695 addendum of 2026-12-29, automerge/heads.py)",
        ),
        "rules_release": (
            "kept",
            "never changed or deleted (no UPDATE or DELETE grant): one row per release of a pull request that changes"
            " rules documents, which counts for its head alone (ADR-4767, personacts/rules.py)",
        ),
        "core_default_head": (
            "kept",
            "never changed or deleted (no UPDATE or DELETE grant): one row per delivered push to a listed core"
            " repository's default branch or read that added a head or a doubt, with the head and its line (ADR-695"
            " addendum of 2026-12-29, 20261229160000_core_default_head, 20261229214500_core_default_head_confirmed;"
            " written only by the hub of before since 20261230100000_core_default_ancestry)",
        ),
        "audit_read_wait": (
            "kept",
            "never deleted (no DELETE grant); chained_seq is set once when the read log's sweeper appends the row to"
            " the audit chain (ADR-063 section 3 amendment of 2026-12-18, agent_hub.audit.readwait)",
        ),
        "audit_piece_window": (
            "additive",
            "an accepted piece only adds its position; ended_at and written_at are set once, with the audit row that"
            " names every position; the trigger audit_piece_window_kept refuses every other change and every delete"
            " (ADR-063 section 1, amendment of 2026-12-25, agent_hub.audit.pieces)",
        ),
        "review_claim": (
            "kept",
            "never deleted; released_at is set once when its operation fails or expires (ADR-1145,"
            " 20261214181503_review_claims, operations/reviews.py)",
        ),
        "device_request": (
            "kept",
            "never deleted; its state moves forward, and the expiry of a login that waits for its place moves with the"
            " wait (agent_hub.requests.places)",
        ),
        "device_response": ("kept", "never deleted or changed"),
        "request_binding": (
            "kept",
            "never deleted or changed (no UPDATE or DELETE grant, 20261224005232_request_binding)",
        ),
        "device_enrollment": ("kept", "never deleted; certified_at is set once"),
        "context_start_failure": ("kept", "never deleted"),
        "community_epoch": ("kept", "never deleted or changed"),
        "community_wrap": ("kept", "never deleted or changed"),
        "community_reject": ("kept", "never deleted or changed"),
        "direct_message": (
            "kept",
            "never deleted; read_at is set once, the trigger direct_message_kept refuses every other change"
            " (20261212154500_direct_messages, ADR-1050)",
        ),
        "platform_key": ("kept", "never deleted or changed"),
        "platform_key_wrap": ("kept", "never deleted or changed"),
        "support_access": ("kept", "never deleted or changed"),
        "task_pin": ("kept", "never deleted; an unpin sets unpinned_at, pinning again adds a row (0096_task_pins)"),
        "repo_watch": (
            "kept",
            "never deleted; a removal sets removed_at, audited repo_watch.remove; read_* is the metadata of the newest"
            " report (20261212121117_repo_overview)",
        ),
        "repo_snapshot": (
            "kept",
            "never deleted; a newer snapshot marks the older one superseded_at (20261212121117_repo_overview)",
        ),
        "repo_item": (
            "kept",
            "never deleted; a newer version of a pull request marks the older one superseded_at"
            " (20261212121117_repo_overview)",
        ),
        "repo_change": ("kept", "never deleted or changed: the writer may only insert (20261212121117_repo_overview)"),
        "core_pull_ignore": (
            "kept",
            "never deleted; a removal sets removed_at and removed_by once, audited pull_ignore.remove, ignoring again"
            " adds a row (20261214222314_core_pull_ignore)",
        ),
        "task_watcher": (
            "kept",
            "never deleted; ending a watch sets ended_at and ended_by once, watching again adds a row, and every"
            " opened and ended watch is audited (task.watch, task.unwatch; 20261211180947_work_watchers,"
            " watchers/store.py)",
        ),
        "task_mention": (
            "kept",
            "never deleted or changed: the writer may only insert, a repeated mention changes nothing (ON CONFLICT DO"
            " NOTHING; 20261211180947_work_watchers, watchers/mentions.py)",
        ),
        "work_log": (
            "kept",
            "never deleted or changed: a void sets voided_at and voided_by once, an edit adds the log that replaces it,"
            " the trigger work_log_kept refuses every other change, and every log and void is audited (task.worklog,"
            " task.worklog_void; 20261214072516_work_logs, worklogs/store.py)",
        ),
        "automation_run": (
            "kept",
            "never deleted or changed: the writer may only insert, one row per run of a rule on a task and event,"
            " a second insert changes nothing (automation_run_once; 20261219174512_automation_rules,"
            " automation/engine.py)",
        ),
        "automation_cursor": (
            "kept",
            "one row, the job's place in the audit chain; it only moves forward (automation/engine.py)",
        ),
        "task_due_day": (
            "kept",
            "never deleted or changed: the writer may only insert, one row per task and UTC day its due day was"
            " reached, a second insert changes nothing (ON CONFLICT DO NOTHING) and every row is audited (task.due;"
            " 20261216091853_work_dates, dates/due.py)",
        ),
        "telegram_bot_use": (
            "kept",
            "never deleted; a removed or replaced bot keeps its row with removed_at, every change of the state, the"
            " claim, the device or the counters is audited as telegram.status with the values it replaced"
            " (0099_telegram_bot, telegram/store.py)",
        ),
        "github_hook": (
            "kept",
            "never deleted; retired_at is set by a retire or a rotation, both audited (github_hook.retire,"
            " github_hook.create with rotated; 0100_github_webhooks)",
        ),
        "ops_source": (
            "kept",
            "never deleted; retired_at is set once by a platform operator, audited (ops_source.retire, ADR-4755)",
        ),
        "github_delivery": ("kept", "never deleted or changed: the writer may only insert (0100_github_webhooks)"),
        "github_delivery_count": ("additive", "an update only adds (0100_github_webhooks)"),
        "pr_link_outcome_compare_cycle": (
            "cursor",
            "one row, the newest complete cycle of the job contexts.pr_outcomes_compare over every watch row, moved by"
            " the job alone (ADR-1316 P8, 20261223040233_pr_outcome_compare); not exported, so a restored hub's next"
            " complete cycle writes it again",
        ),
        "pr_link_outcome_compare_day": (
            "additive",
            "an update only adds: the changes of the outcome comparison's kinds per UTC day (ADR-1316 P8,"
            " 20261223040233_pr_outcome_compare)",
        ),
        "pr_link_outcome_report_day": (
            "additive",
            "an update only adds: the device's items for links the hub booked, agreeing or differing, per UTC day"
            " (ADR-1316 P8, 20261223171153_pr_outcome_booking)",
        ),
        "github_hook_delivered": (
            "additive",
            "an update only adds a delivery and raises the newest time (20261222203238_github_hook_delivered)",
        ),
        "github_delivery_relay": (
            "cursor",
            "the relay's position in the stored GitHub deliveries, moved forward only; the deliveries it passed stay in"
            " github_delivery_raw (ADR-1937 section 4.5, 20261221213000_github_delivery_raw)",
        ),
        "gh_hook_health": (
            "cursor",
            "one row per compared GitHub webhook, replaced by each pass of the ledger job: how far its list of"
            " deliveries was compared, its walk, its lease, its open gap counts and which hook signed it in GitHub's"
            " three days (20261231181500_github_hook_signing); what it compared stays in"
            " gh_delivery_gap and github_delivery_raw (ADR-2032 S1, 20261222182000_github_delivery_ledger)",
        ),
        "gh_delivery_gap": (
            "kept",
            "never deleted; a gap is appended once and closed_at and closed_by set once (ADR-2032 S1,"
            " 20261222182000_github_delivery_ledger); asks, asked_at, ask_at and ask_pending are the redelivery's"
            " cursor, every answer kept in gh_redelivery (ADR-2032 S1c, 20261223202833_github_delivery_redelivery);"
            " reason changes at most once, with the closing, to that of a refusal"
            " (20261231101500_github_delivery_gap_reason)",
        ),
        "gh_redelivery": (
            "kept",
            "never deleted or changed: the writer may only insert, one row per redelivery the hub asked GitHub for"
            " (ADR-2032 S1c, 20261223202833_github_delivery_redelivery)",
        ),
        "gh_redelivery_budget": (
            "cursor",
            "one row per identity, replaced by each redelivery: the asks of this hour and the hour before; every ask"
            " stays in gh_redelivery (ADR-2032 S1c, 20261223202833_github_delivery_redelivery)",
        ),
        "github_budget_word": (
            "cursor",
            "each executor's newest word on a GitHub budget, replaced by its next report; github_budget_count keeps"
            " each minute's limit and remaining of the word with the most used (20261212160512_github_budgets)",
        ),
        "github_budget_count": (
            "additive",
            "an update only adds counts and holds and takes the longer hold and the limit and remaining of the word"
            " with the most used (20261212160512_github_budgets); the lowest share left only falls"
            " (20261227150750_github_quota_shares)",
        ),
        "github_hub_word": (
            "cursor",
            "the hub's own newest word on a GitHub budget, replaced as GitHub's word moves; github_budget_hour keeps"
            " each hour's (20261227150750_github_quota_shares)",
        ),
        "github_held_total": (
            "additive",
            "an update only adds held requests, those of all identities per hour and per minute; each identity's stay"
            " in github_budget_hour and github_budget_count (20261227150750_github_quota_shares)",
        ),
        "github_quota_identity": (
            "cursor",
            "each identity's newest hour with a word of GitHub or a held request, only moved forward by the trigger"
            " github_budget_hour_kept; every hour is in github_budget_hour (20261227150750_github_quota_shares)",
        ),
        "github_quota_order": (
            "3c",
            "the generations of the order of the GitHub identities, computed by the job github_budgets.quota from the"
            " kept words, hours and minutes; a replaced one is removed after five minutes"
            " (20261228173500_github_quota_rows)",
        ),
        "github_quota_page": (
            "3c",
            "the identities of each generation of github_quota_order in their order, removed with it"
            " (20261228173500_github_quota_rows)",
        ),
        "github_quota_phase": (
            "3c",
            "until when the figures of github_quota_scarcest are the current ones, replaced by every pass of the job"
            " github_budgets.quota (20261228173500_github_quota_rows)",
        ),
        "github_quota_row": (
            "3c",
            "each identity's current share of a GitHub quota left with its name, computed anew from the kept words by"
            " the job github_budgets.quota (20261228173500_github_quota_rows)",
        ),
        "github_quota_scarcest": (
            "3c",
            "the identity with the smallest current share of a GitHub quota left and the free share of all of them,"
            " computed anew from the kept words by the job github_budgets.quota (20261227150750_github_quota_shares,"
            " 20261228161000_github_quota_free)",
        ),
        "ops_item": (
            "3c",
            "the state of each item of the operations page, found anew by its writer from what the hub knows elsewhere;"
            " what only the row held, whether the log store answers the hub, is in the audit on each change"
            " (ops.log_access); the row of an item that is gone is removed (20261231113500_ops_item)",
        ),
        "github_budget_window": ("additive", "an update only adds sessions (20261212160512_github_budgets)"),
        "github_budget_hour": (
            "additive",
            "an update only adds counts and holds and takes the longer hold, and the limit and remaining of the one"
            " word with the higher consumption; a limit and remaining only an older word set are replaced by the first"
            " live one, and the lowest share left only falls"
            " (20261221151506_github_capacity, 20261227150750_github_quota_shares)",
        ),
        "github_call_hour": ("additive", "an update only adds requests (20261221151507_github_breakdown)"),
        "core_pull_build_hour": (
            "additive",
            "an update only adds builds and requests (20261227154315_core_pull_build_hour)",
        ),
        "github_task_hour": ("additive", "an update only adds requests (20261221151507_github_breakdown)"),
        "github_budget_report": (
            "owner-exception",
            "the owner's explicit exception to E-66 of 2026-12-22 for exactly these rows (ADR-1914 gap G6, KONZEPT part"
            " D): the writer inserts a report, and the job github_budgets.fold deletes it in the transaction that"
            " folded it into github_budget_hour, github_limit_change, github_call_hour, github_task_hour and the defect"
            " signal, where what it held stays (20261221151506_github_capacity)",
        ),
        "github_limit_change": (
            "kept",
            "a change of a GitHub limit is appended and never changed (20261221151506_github_capacity)",
        ),
        "github_quota_wait": (
            "additive",
            "an update only adds waits and takes the longer wait (20261221151506_github_capacity)",
        ),
        "github_app_word": (
            "cursor",
            "each executor's newest word on a GitHub App's webhook events, replaced by its next report"
            " (20261212160512_github_budgets)",
        ),
        "github_owner_word": (
            "cursor",
            "each executor's newest count of a hooked owner's open pull requests, replaced by its next report"
            " (20261212160512_github_budgets)",
        ),
        "child_prompt": (
            "kept",
            "never deleted; accepted_at or refusal is set once, the first answer wins (0104_child_prompts,"
            " operations/remote.py); its operation and session are never deleted",
        ),
        "child_jobs": (
            "kept",
            "never deleted; a run is one row, ended_at is set once and a new run adds a row (0104_child_prompts,"
            " operations/remote.py); its session is never deleted",
        ),
        "ci_handover": (
            "kept",
            "never deleted (ON DELETE RESTRICT); no row is written or changed any more since the ADR-631 addendum"
            " of 2026-12-12 (0105_handed_runs); the rows written before stay as they are",
        ),
        "central_certificate": (
            "kept",
            "never deleted or changed: the writer may only insert, a new certificate adds a row"
            " (20261210111730_central_executor, central/store.py)",
        ),
        "central_secret": (
            "kept",
            "never deleted or changed: the writer may only insert, a new version of a secret adds rows"
            " (20261212130514_central_secrets, central/secrets.py)",
        ),
        "build_rule": (
            "kept",
            "never deleted or changed: the writer may only insert, a new version of a rule adds a row"
            " (20261216102453_central_build_records, central/build_rules.py)",
        ),
        "central_build": (
            "kept",
            "never deleted or changed: the writer may only insert, every state of a build adds a row"
            " (20261216134418_central_builds, ADR-538 section 4c)",
        ),
        "central_build_read": (
            "kept",
            "never deleted or changed: the writer may only insert, a read whose result differs adds a row"
            " (20261216134418_central_builds, ADR-538 section 4c)",
        ),
        "relay_key": (
            "kept",
            "never deleted or changed: the writer may only insert, a new boot key adds a row"
            " (20261212130513_relay_grants, central/relay.py)",
        ),
        "relay_grant": (
            "kept",
            "never deleted or changed: the writer may only insert, a new grant adds a row"
            " (20261212130513_relay_grants, central/relay.py)",
        ),
        "run_relay_ask": (
            "kept",
            "never deleted or changed: the writer may only insert, one row per operation"
            " (20261226141210_run_relay, runplace/relay.py)",
        ),
        "run_relay_key": (
            "kept",
            "never deleted or changed: the writer may only insert, one row per attempt"
            " (20261226141210_run_relay, runplace/relay.py)",
        ),
        "run_relay_grant": (
            "kept",
            "never deleted or changed: the writer may only insert, one row per attempt"
            " (20261226141210_run_relay, central/runs.py)",
        ),
        "review2_fallback": (
            "kept",
            "never deleted or changed: the writer may only read and insert, every fallback of a task's Review 2 to the"
            " base's model adds a row (ADR-1882 amendment of 2026-12-23, 20261223105019_review2_fallback,"
            " agents/review2_fallback.py)",
        ),
        "renewal_handover": (
            "kept",
            "never deleted: the writer may insert a row, set its confirmation (confirmed_at, confirmed_by, outcome,"
            " confirmed_generation) once and the kind of a row without one once, nothing else; every step is audited"
            " (renewal_handover.put, renewal_handover.confirm; 20261211140635_renewal_handover,"
            " 20261229075000_renewal_generation, 20261229090300_renewal_proof, central/renewals.py); the rows"
            " 20261229090300_renewal_proof opened again, 20261229104700_renewal_reopened_ended ended again and"
            " 20261229123000_renewal_reopened marked (reopened) are kept in hub.row_history by those migrations, so the"
            " confirmation that takes the place of a marked row's former one loses nothing; so are the open copies"
            " 20261229133000_renewal_reopened_at ended or marked like their sibling and those"
            " 20261229170000_renewal_settled ended, and reopened_at, set with the mark, is never cleared",
        ),
        "minted_handover": (
            "kept",
            "never deleted: the writer may insert a row and set its confirmation (confirmed_at, confirmed_by, outcome)"
            " once, nothing else; both steps are audited (minted_handover.put, minted_handover.confirm;"
            " 20261215193222_minted_handover, central/minted.py)",
        ),
        "central_route": (
            "kept",
            "never deleted or changed: the writer may only insert, a new route of an operation adds a row"
            " (20261216020141_central_transfer, central/transfers.py)",
        ),
        "central_transfer": (
            "kept",
            "never deleted or changed: the writer may only insert, every value that came, value taken and re-delivery"
            " asked adds a row (20261216020141_central_transfer, central/transfers.py)",
        ),
        "central_channel": (
            "kept",
            "never deleted or changed: the writer may only insert, every address a central executor reports adds a row"
            " (20261216122457_central_channel, central/channel.py)",
        ),
        "job_memory": (
            "kept",
            "never deleted or changed: the writer may only read and insert, a repeated item of the same job changes"
            " nothing (ON CONFLICT DO NOTHING) and no job prunes a row (20261210090918_cpu_health,"
            " outbox/handlers_job_memory.py)",
        ),
        "monitor_run": (
            "kept",
            "never deleted; the outcome, the times, the counts and the sealed parts are set once by the report or the"
            " sweep, `woke` once with the wake (20261211141501_monitor, monitor/store.py)",
        ),
        "monitor_wake": (
            "kept",
            "never deleted; delivered_at and delivered_by are set once by the device's report, or cancelled_at once"
            " when the mode went off or the task closed, turn_session with the delivery, turn_ended_at and"
            " turn_end_reason once by the device's report of the end of the turn the wake started or by the sweep when"
            " that session ended; the order is audited (monitor.wake; 20261211141501_monitor, monitor/store.py;"
            " 20261212065926_monitor_turn_end, monitorops/notices.py)",
        ),
        "monitor_notice": (
            "kept",
            "never deleted; delivered_at and delivered_by are set once by the device that served the owner's hosted"
            " orchestrator, audited (monitor.notice; 20261211195311_monitor_notice, monitorops/notices.py)",
        ),
        "monitor_message": (
            "kept",
            "never deleted; outcome, outcome_at and outcome_by are set once by the device that handed the message,"
            " the order and the outcome audited (monitor.message; 20261217171500_monitor_message,"
            " monitorops/messages.py)",
        ),
        "log_query": (
            "kept",
            "never deleted; outcome, entries and finished_at are set once when the query ends, the attempt is also"
            " in the audit (loki.read; 0106_production_logs, loki/service.py)",
        ),
        "host_request": (
            "kept",
            "never deleted; a request moves forward once per state (waiting, taken, answered or failed): taken_at,"
            " agent_id, outcome, sealed and finished_at are set once each, every step is also in the audit"
            " (host.use; 20261212012623_host_bridge, hostbridge/service.py)",
        ),
        "mac_booking_holder": (
            "kept",
            "never deleted; a holder row is ended once (unassigned_at, reason and the releasing operation set"
            " together), a new holder adds a row (20261214091252_mac_booking, macbooking/store.py)",
        ),
        "access_decision": (
            "kept",
            "never deleted or changed: the writer may only read and insert, every decision of the hub on the model"
            " access of a session adds a row (20261210100509_access_decisions, models/access.py)",
        ),
        "access_observation": (
            "kept",
            "never deleted or changed: the writer may only read and insert, every fact a runner reports about a model"
            " access adds a row (20261210100510_access_limits, models/limits.py)",
        ),
        "access_limit": (
            "kept",
            "never deleted; ended_at is set once by a newer fact (a reading, an answered request, a new login) with the"
            " fact in ended_by, a new limit adds a row (20261210100510_access_limits,"
            " 20261214163844_access_limit_ended_by, models/limits.py)",
        ),
        "urgency_hold": (
            "kept",
            "never deleted; released_at, release_cause and release_percent are set once at the hold's end, a new hold"
            " adds a row, and both are audited (session.urgency_held, session.urgency_released;"
            " 20261214121724_urgency_hold, urgency/store.py)",
        ),
        "urgency_figure": (
            "3c",
            "the figure of an organization per variant, computed from its subscription readings, which the hub keeps"
            " (subscriptions/summary.py); a newer computation overwrites it, and the figure a hold began at stays in"
            " urgency_hold and its audit (20261215092422_urgency_figure, urgency/store.py)",
        ),
    }
)
"""Tables without a copy: table -> (class, reason) (module docstring)."""


def trigger_names() -> dict[str, tuple[str, ...]]:
    """The names of the `hub.keep_row()` triggers per table."""
    return {table: tuple(f"{table}_{kept.suffix}" for kept in found) for table, found in HISTORY.items()}
