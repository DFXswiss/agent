"""Test support of the backup suites (DR-01): a hub with a row in every table, export files and a second database.

`Estate.build` fills the running test hub through the real services where an area offers them - the events scene
(`tests.platform.hub.events.support.Scene`: a public org with an admin, a writer, a reader, two assigned org devices
and a stranger with an org of its own), whiteboard entries (`Board`), the platform log (`Platform`: a root, a role, an
org platform access, a certified platform device) and sealed events that carry canary plaintext - and writes the rows
of the remaining tables (tasks, sessions, VMs, operations, pings, notifications, credentials, device requests,
metrics, usage, quotas, passkeys, bundles, outbox receipts, ...) as their areas store them. Last it writes an audit
checkpoint. Every table of the export rules then holds at least one row of the scene's org (a test proves it).
"""

from __future__ import annotations

import base64
import hashlib
import io
import json
import secrets
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Any
from uuid import UUID

import psycopg
from psycopg import sql
from psycopg.types.json import Jsonb

from agent_hub.audit import prune
from agent_hub.audit.chain import AuditRow, append_audit
from agent_hub.audit.checkpoint import write_checkpoint
from agent_hub.audit.eventbatch import summarise
from agent_hub.backup.export import line, signed_text, write_export
from agent_hub.crypto import aead
from agent_hub.crypto import event as event_format
from agent_hub.crypto.encoding import b64u_encode, body_json, format_time
from agent_hub.http.nonces import insert_nonce
from agent_hub.storage import contents, terminal
from agent_hub.storage.counts import Pruned
from agent_hub.support import people
from tests.platform.hub.agents.support import stored_agent
from tests.platform.hub.billing.support import PRICES
from tests.platform.hub.conftest import (
    MIN_SERVER_VERSION,
    HubDatabase,
    HubHarness,
    admin_params,
    create_role,
    drop_database,
)
from tests.platform.hub.events.support import Scene
from tests.platform.hub.orgs.support import Actor, World, new_id
from tests.platform.hub.platform.conftest import Platform
from tests.platform.hub.whiteboards.support import Board

Json = dict[str, Any]
CANARIES = ("canary-prompt-7f3a", "canary-whiteboard-91bc", "canary-credential-0d2e", "canary-community-5c1d")
DIRECT_MESSAGE = "01930028-0000-7000-8000-0000000000d1"
"""The ID of the estate's direct message (ADR-1050)."""
LAUNCHER_ORDER = "01930028-0000-7000-8000-0000000000d2"
"""The ID of the estate's queued start of the minimal VM launcher, with boot data (ML-03)."""
GUEST_LINK = "01930028-0000-7000-8000-0000000000d3"
"""The ID of the estate's link of a work VM's guest to the hub (ML-06)."""
VM_IMAGE_BUILD = "01930028-0000-7000-8000-0000000000d4"
"""The build of the estate's published image of the VMs (ML-05)."""
CONTENT_SIZE = contents.CAP_BYTES + 1
"""The size of the estate's event content above the cap that the cleanup class removes (`Estate._stored_content`)."""


@dataclass
class Estate:
    """The filled hub (module docstring)."""

    hub: HubHarness
    scene: Scene
    board: Board
    platform: Platform
    platform_device: str
    task: str
    session: str
    charge: str = "01930028-0000-7000-8000-0000000000c1"
    """The ID of the estate's charge (KOR-31)."""
    subscription: str = "01930028-0000-7000-8000-0000000000c2"
    """The ID of the writer's further subscription (KOR-69)."""
    mailbox: str = "01930028-0000-7000-8000-0000000000c3"
    """The ID of the writer's further mailbox, released to a workgroup (KOR-74)."""
    rules: str = "01930028-0000-7000-8000-0000000000c4"
    """The ID of the writer's personal rules of a workgroup (ADR-478)."""
    bot: str = "01930028-0000-7000-8000-0000000000c5"
    """The ID of the writer's `telegram_bot` record (mirrored in `telegram_bot_use`)."""
    vault_item: str = "01930028-0000-7000-8000-0000000000c6"
    """The ID of an item of the writer's personal vault collection (ADR-904 S1a)."""
    org_subscription: str = "01930028-0000-7000-8000-0000000000c7"
    """The ID of a subscription the org owns (ADR-1892)."""
    transfer: str = "01930028-0000-7000-8000-0000000000c8"
    """The ID of a transfer job of the org (ADR-1892)."""

    @property
    def org(self) -> str:
        return self.scene.org

    @property
    def other_org(self) -> str:
        """The stranger's org (a second org of the hub)."""
        rows = self.rows("SELECT id::text FROM hub.org WHERE id <> %s", self.org)
        return str(rows[0][0])

    def rows(self, query: str, *params: object) -> list[tuple[Any, ...]]:
        with self.hub.pool.connection() as connection:
            return connection.execute(query, params).fetchall()

    def export(self, org: str | None = None) -> bytes:
        """The export file of `org` (default: the scene's org) at the hub clock."""
        out = io.BytesIO()
        with self.hub.pool.connection() as connection:
            connection.autocommit = True
            write_export(connection, UUID(org or self.org), self.hub.config.signer(), out, self.hub.clock())
        return out.getvalue()

    @classmethod
    def build(cls, hub: HubHarness) -> Estate:
        world = World(hub)
        scene = Scene.build(world)
        board = Board.build(scene)
        platform = Platform(hub)
        platform.append("role_grant", subject=scene.writer.id, role="inviter")
        platform.append("org_platform_access", org=scene.org, granted=True)
        # ADR-079: the scene's devices run this release (they announced `log.policy` and `log.capacity`), so the switch
        # and the certification of a device with the three counters (contracts/changes/VM-SLOTS.md) are appended
        with hub.pool.connection() as connection, connection.transaction():
            connection.execute("UPDATE hub.device SET features = features || ARRAY['log.policy', 'log.capacity']")
        platform.append("platform_policy", name="open_platform_invites", on=True)
        platform.invite_user()
        enrolled = platform.enroll()
        platform.certify(enrolled)
        # a device of the org given to the whole organization (ADR-075): rows in `org_device`
        scene.draft.add("device_assign_org", scene.admin, device=scene.other_device.id)
        scene.draft.append(scene.admin)
        # a support person and a release of the workgroup (ADR-096): rows in every support table
        person = scene.stranger  # exported with its own org, so every table restores completely
        with hub.pool.connection() as connection, connection.transaction():
            connection.execute("UPDATE hub.device SET features = features || ARRAY['log.admit', 'log.support']")
        platform.append("user_certify", user=person.id, pub=person.pub)
        platform.append("role_grant", subject=person.id, role="support")
        scene.draft.add("support_grant", scene.admin, wg=scene.wg, access="read")
        scene.draft.append(scene.admin, scene.draft.wraps(scene.admin, "wg", scene.wg, 1, [person]))
        assert person.browser.get(f"/v1/workgroups/{scene.wg}/tasks").status_code == 200
        with hub.pool.connection() as connection, connection.transaction():
            # a change of the roster the organization is still to be told of
            assert people.note(connection, [person.id], [], hub.clock())
        task, session = scene.start_session()
        estate = cls(hub, scene, board, platform, enrolled.device_id, task, session)
        estate._events()
        estate._rows()
        estate._kept()
        with hub.pool.connection() as connection:
            summarise(connection, hub.clock())  # the audit job's summary of the session's events (ADR-063)
        assert terminal.prune_all(hub.pool, hub.clock()).events == 2
        # the cleanup class of the owner's decision of 2026-12-15 removes the oversized content: its placeholder
        assert contents.prune_all(hub.pool, hub.clock()) == Pruned(1, CONTENT_SIZE)
        with hub.pool.connection() as connection:
            write_checkpoint(connection, hub.config.signer(), hub.clock())
        estate._anchored()
        return estate

    def _anchored(self) -> None:
        """The legacy read rows of the owner's decision of 2026-12-15 leave the audit behind a signed anchor (ADR-063
        addendum; the scene's clock lies before both cut-offs): a row in `audit_anchor` and gaps in the chain, which
        the restore verifies from the anchor."""
        with self.hub.pool.connection() as connection:
            for action in ("read.device.pull", "read.me"):
                append_audit(connection, AuditRow(at=self.hub.clock(), actor_kind="hub", action=action, result="ok"))
            database = connection.info.dbname
        with psycopg.connect(**{**admin_params(), "dbname": database}, autocommit=True) as admin:
            assert prune.apply(admin, self.hub.config.signer(), self.hub.clock()).created

    def _sealed(self, author: Actor, kind: str, plaintext: str, **extra: Any) -> Json:
        draft, wg = self.scene.draft, self.scene.wg
        header = event_format.new_header(
            id=new_id(),
            org=draft.id,
            scope="wg",
            scope_id=wg,
            epoch=1,
            author=author.id,
            kind=kind,
            ts=format_time(self.hub.clock()),
            lh=len(draft.entries) - 1,
            wg=wg,
            **extra,
        )
        return event_format.seal_event(
            draft.key("wg", wg, 1), header, body_json({"text": plaintext}), author.identity.sig
        )

    def _events(self) -> None:
        scene, board = self.scene, self.board
        prompt = self._sealed(scene.writer, "prompt", CANARIES[0], task=self.task)
        entry = self._sealed(scene.writer, "whiteboard.entry", CANARIES[1], ref=new_id())
        board.posted(scene.writer, prompt, entry)
        board.posted(scene.admin, board.entry(scene.admin, level="org"))
        written = board.posted(scene.writer, board.entry(scene.writer))
        board.posted(scene.writer, board.event(scene.writer, "whiteboard.delete", written[0]["header"]["ref"]))
        scene.append(scene.device, scene.session_event(scene.device, self.session), origin_seqs=[1])
        self._stored_terminal(2)
        self._stored_content()

    def _stored_content(self) -> None:
        """An `operation.result` an older runner stored before 2026-12-14 with a sealed content above the cap, which the
        cleanup class `event-contents-2026-12` removes before the export (migration
        20261215135002_event_contents_cleanup): a row in `event_removed`, the placeholder whose backup the export
        proves. The next seq of the session's scope, its header facts those of the session's newest event."""
        with self.hub.pool.connection() as connection, connection.transaction():
            connection.execute(
                "WITH newest AS (SELECT * FROM hub.event WHERE session_id = %(session)s"
                " ORDER BY scope_seq DESC LIMIT 1),"
                " head AS (UPDATE hub.scope_head h SET seq = h.seq + 1 FROM newest n WHERE h.scope_id = n.scope_id"
                " RETURNING h.seq)"
                " INSERT INTO hub.event (scope_id, scope_seq, id, scope, org_id, wg_id, task_id, session_id, author_id,"
                " author_kind, kind, ref, epoch, ts, lh, header_text, ct, sig, size, received_at)"
                " SELECT n.scope_id, head.seq, %(id)s, n.scope, n.org_id, n.wg_id, n.task_id, n.session_id,"
                " n.author_id, n.author_kind, 'operation.result', n.ref, n.epoch, n.ts, n.lh, n.header_text, %(ct)s,"
                " n.sig, %(size)s, n.received_at FROM newest n, head",
                {"session": self.session, "id": new_id(), "ct": bytes(CONTENT_SIZE), "size": CONTENT_SIZE},
            )

    def _stored_terminal(self, count: int) -> None:
        """Terminal output an older hub stored before E-46 refused the kind, which the cleanup prunes before the export
        (HOT-37): a scope with a pruned gap. The rows take the next seqs of the session's scope; their content is a copy
        of the session's newest event, never exported."""
        with self.hub.pool.connection() as connection, connection.transaction():
            for _ in range(count):
                connection.execute(
                    "WITH newest AS (SELECT * FROM hub.event WHERE session_id = %(session)s"
                    " ORDER BY scope_seq DESC LIMIT 1),"
                    " head AS (UPDATE hub.scope_head h SET seq = h.seq + 1 FROM newest n"
                    " WHERE h.scope_id = n.scope_id RETURNING h.seq)"
                    " INSERT INTO hub.event (scope_id, scope_seq, id, scope, org_id, wg_id, task_id, session_id,"
                    " author_id, author_kind, kind, ref, epoch, ts, lh, header_text, ct, sig, size, received_at)"
                    " SELECT n.scope_id, head.seq, %(id)s, n.scope, n.org_id, n.wg_id, n.task_id, n.session_id,"
                    " n.author_id, n.author_kind, 'session.terminal', n.ref, n.epoch, n.ts, n.lh, n.header_text, n.ct,"
                    " n.sig, n.size, n.received_at FROM newest n, head",
                    {"session": self.session, "id": new_id()},
                )

    def _monitor(self, now: datetime) -> list[tuple[str, tuple[object, ...]]]:
        """The task's monitor (ADR-940, migration 20261211141501_monitor): its record, a sealed check version, a run
        that opened a hit, the wake that told it and that telling, and a notice to the owner's hosted orchestrator
        (20261211195311_monitor_notice), with the ended watches of the wake's and the orchestrator's turn
        (20261212065926_monitor_turn_end)."""
        scene, run, hit, wake = self.scene, new_id(), new_id(), new_id()
        digest = "D" * 43
        return [
            (
                "INSERT INTO hub.monitor (task_id, org_id, wg_id, state, interval_s, wakes_per_hour,"
                " daily_cost_cap_micro_usd, check_version, last_started_at, last_ok_at, cost_day, cost_base_micro_usd,"
                " state_at, created_at, updated_at, asked_at, asked_event, asked_session, asked_ended_at,"
                " asked_end_reason) VALUES (%s, %s, %s, 'running', 180, 6, 10000000, 1, %s, %s, %s, 0, %s, %s, %s, %s,"
                " %s, %s, %s, 'reported')",
                (self.task, scene.org, scene.wg, now, now, now.date(), now, now, now, now, new_id(), self.session, now),
            ),
            (
                "INSERT INTO hub.monitor_check (task_id, version, sealed, sha256, size, set_by_session, set_at)"
                " VALUES (%s, 1, %s, %s, 6, %s, %s)",
                (self.task, b"sealed", "a" * 64, self.session, now),
            ),
            (
                "INSERT INTO hub.monitor_run (id, task_id, session_id, device_id, check_version, state, timeout_s,"
                " ordered_at, started_at, ended_at, reported_at, operations, hits, woke, result_sealed, state_sealed)"
                " VALUES (%s, %s, %s, %s, 1, 'ok', 90, %s, %s, %s, %s, 2, 1, true, %s, %s)",
                (run, self.task, self.session, scene.device.id, now, now, now, now, b"result", b"state"),
            ),
            (
                "INSERT INTO hub.monitor_hit (id, task_id, digest, fingerprint, severity, state, opened_run, opened_at,"
                " told_at, told_wake) VALUES (%s, %s, %s, %s, 'warn', 'open', %s, %s, %s, %s)",
                (hit, self.task, digest, digest, run, now, now, wake),
            ),
            (
                "INSERT INTO hub.monitor_wake (id, task_id, run_id, kind, new_hits, changed_hits, cleared_hits,"
                " ordered_at, delivered_at, delivered_by, turn_session, turn_ended_at, turn_end_reason)"
                " VALUES (%s, %s, %s, 'hits', 1, 0, 0, %s, %s, %s, %s, %s, 'session_ended')",
                (wake, self.task, run, now, now, scene.device.id, self.session, now),
            ),
            (
                "INSERT INTO hub.monitor_tell (wake_id, hit_id, task_id, before_at, before_wake, told_at)"
                " VALUES (%s, %s, %s, NULL, NULL, %s)",
                (wake, hit, self.task, now),
            ),
            (
                "INSERT INTO hub.monitor_notice (id, task_id, owner_id, event, ordered_at, delivered_at, delivered_by)"
                " VALUES (%s, %s, %s, 'turn_end', %s, %s, %s)",
                (new_id(), self.task, scene.writer.id, now, now, scene.device.id),
            ),
            (
                # a message of the dead-man alert, handed to the owner's orchestrator by the device (ADR-1495,
                # 20261217171500_monitor_message)
                "INSERT INTO hub.monitor_message (id, task_id, owner_id, channel, event, text, ordered_at, outcome,"
                " outcome_at, outcome_by) VALUES (%s, %s, %s, 'orchestrator', 'down', 'Monitor #1 läuft seit 01:15"
                " nicht mehr: keine Prüfung gemeldet. Neustart läuft.', %s, 'delivered', %s, %s)",
                (new_id(), self.task, scene.writer.id, now, now, scene.device.id),
            ),
        ]

    def _rows(self) -> None:
        scene, now = self.scene, self.hub.clock()
        writer, device, wg, org = scene.writer, scene.device, scene.wg, scene.org
        operation, request, context_object, company = new_id(), new_id(), new_id(), new_id()
        attachment_object, captured = new_id(), new_id()
        repo_watch, repo_item, core_repo, core_pull = new_id(), new_id(), new_id(), new_id()
        core_branch, core_red = new_id(), new_id()
        covered_repo = new_id()
        measuring_run, measuring_job = new_id(), new_id()
        red_cause, red_repair = new_id(), new_id()
        pull_record, todo_item = new_id(), new_id()
        outside_pull, outside_record = new_id(), new_id()
        merge_obligation, release_id, approval_id = new_id(), new_id(), new_id()
        automation_rule, automation_run = new_id(), new_id()
        workflow, statuses, moved_topic = new_id(), (new_id(), new_id()), new_id()
        own_type, keyed_topic = new_id(), new_id()
        board, board_column = new_id(), new_id()
        milestone, mac_booking = new_id(), new_id()
        mac_end = now + timedelta(hours=24)
        credential_key = secrets.token_bytes(32)
        statements: list[tuple[str, tuple[object, ...]]] = [
            (
                "INSERT INTO hub.user_settings (user_id, model_access, locale, updated_at)"
                " VALUES (%s, 'auto', 'de', %s)",
                (writer.id, now),
            ),
            (
                "INSERT INTO hub.identity_bundle (user_id, slot, ct, updated_at) VALUES (%s, 'recovery', %s, %s)",
                (writer.id, secrets.token_bytes(48), now),
            ),
            (
                "INSERT INTO hub.passkey (credential_id, user_id, public_key, sign_count, transports, prf_seen,"
                " created_at, last_used_at) VALUES (%s, %s, %s, 3, %s, true, %s, %s)",
                (
                    secrets.token_bytes(16),
                    writer.id,
                    b"\x04" + secrets.token_bytes(64),
                    ["internal", "hybrid"],
                    now,
                    now,
                ),
            ),
            # an approval passkey of deploy approvals (ADR-849 section 5)
            (
                "INSERT INTO hub.approval_passkey (credential_id, user_id, public_key, sign_count, created_at)"
                " VALUES (%s, %s, %s, 0, %s)",
                (secrets.token_bytes(16), writer.id, b"\x04" + secrets.token_bytes(64), now),
            ),
            # a used step confirmation of an agent's request, an act of the person, every column filled (ADR-1750 gap
            # G1, ADR-3819)
            (
                "INSERT INTO hub.step_confirmation (id, user_id, agent_id, method, route, target, request_sha256,"
                " created_at, expires_at, decided_at, outcome, proven_by, used_at, act, envelope)"
                " VALUES (%s, %s, %s, 'POST', '/v1/orgs/{org}/person-acts', '/v1/orgs/AAAA/person-acts', %s, %s, %s,"
                " %s, 'confirmed', 'AAAA', %s, '{\"act\": \"merge\"}', '{\"ct\": \"AAAA\"}')",
                (new_id(), writer.id, new_id(), secrets.token_bytes(32), now, now + timedelta(minutes=5), now, now),
            ),
            # two proofs of an agent's own key, one acted on and one voided, together every column filled (ADR-4880)
            (
                "INSERT INTO hub.agent_proof (id, agent_id, user_id, act, target, content_sha256, challenge,"
                " created_at, expires_at, signed_at, signature, acted_at)"
                " VALUES (%s, %s, %s, 'deploy_approve', 'target-1', %s, %s, %s, %s, %s, %s, %s)",
                (
                    new_id(),
                    new_id(),
                    writer.id,
                    secrets.token_bytes(32),
                    secrets.token_bytes(32),
                    now,
                    now + timedelta(minutes=5),
                    now,
                    "A" * 86,
                    now,
                ),
            ),
            (
                "INSERT INTO hub.agent_proof (id, agent_id, user_id, act, target, content_sha256, challenge,"
                " created_at, expires_at, voided_at)"
                " VALUES (%s, %s, %s, 'deploy_approve', 'target-2', %s, %s, %s, %s, %s)",
                (
                    new_id(),
                    new_id(),
                    writer.id,
                    secrets.token_bytes(32),
                    secrets.token_bytes(32),
                    now,
                    now + timedelta(minutes=5),
                    now,
                ),
            ),
            # a step confirmation an agent confirmed with its own proof, an agent's own passkey with an ended session
            # and a closed staged bundle, every column filled (ADR-5003)
            (
                "INSERT INTO hub.step_confirmation (id, user_id, method, route, target, request_sha256, created_at,"
                " expires_at, decided_at, outcome, used_at, agent_id, proven_agent, proof_id)"
                " SELECT %s, %s, 'DELETE', '/v1/me/approval-passkeys/{credential_id}',"
                " '/v1/me/approval-passkeys/AAAA', %s, %s, %s, %s, 'confirmed', %s, agent, agent, agent"
                " FROM (SELECT %s::uuid AS agent) a",
                (
                    new_id(),
                    writer.id,
                    secrets.token_bytes(32),
                    now,
                    now + timedelta(minutes=5),
                    now,
                    now,
                    new_id(),
                ),
            ),
            (
                "INSERT INTO hub.agent_passkey (credential_id, agent_id, user_id, public_key, sign_count, created_at,"
                " last_used_at, removed_at) VALUES (%s, %s, %s, %s, 3, %s, %s, %s)",
                (secrets.token_bytes(16), new_id(), writer.id, b"\x04" + secrets.token_bytes(64), now, now, now),
            ),
            (
                "INSERT INTO hub.agent_passkey_session (key_id, agent_id, user_id, credential_id, public_key,"
                " statement, created_at, expires_at, ended_at)"
                " VALUES (%s, %s, %s, %s, %s, 'agent-session-v1', %s, %s, %s)",
                (
                    "session." + secrets.token_hex(16),
                    new_id(),
                    writer.id,
                    secrets.token_bytes(16),
                    b"\x04" + secrets.token_bytes(64),
                    now,
                    now + timedelta(hours=1),
                    now,
                ),
            ),
            (
                "INSERT INTO hub.bundle_stage (id, user_id, slot, ct, agent_id, created_at, closed_at, outcome)"
                " VALUES (%s, %s, 'passkey:AAAA', %s, %s, %s, %s, 'kept')",
                (new_id(), writer.id, secrets.token_bytes(48), new_id(), now, now),
            ),
            # the claim, a lead and a watched task of the writer's orchestrators, ended, every column filled
            (
                "INSERT INTO hub.orchestrator_claim (user_id, holder_agent, holder_name, since, expires_at, way,"
                " ended_at) VALUES (%s, %s, 'orchestrator', %s, %s, 'taken', %s)",
                (writer.id, new_id(), now, now + timedelta(minutes=45), now),
            ),
            (
                "INSERT INTO hub.orchestrator_lead (user_id, target, repo, number, holder_agent, holder_name, since,"
                " until, way, ended_at) VALUES (%s, 'dfxswiss/agent#1', 'dfxswiss/agent', 1, %s, 'release-lead', %s,"
                " %s, 'set', %s)",
                (writer.id, new_id(), now, now + timedelta(hours=1), now),
            ),
            (
                "INSERT INTO hub.orchestrator_watch (user_id, task_id, since, ended_at, event, event_at)"
                " VALUES (%s, %s, %s, %s, 'idle', %s)",
                (writer.id, new_id(), now, now, now),
            ),
            # the passes of the writer's hosted orchestrator, paused, with an open and a last one, every column filled
            (
                "INSERT INTO hub.orchestrator_passes (user_id, paused_at, not_before, pass_id, cause, ordered_at,"
                " event_tasks, event_kinds, led_tasks, last_pass, last_cause, last_at, last_session)"
                " VALUES (%s, %s, %s, %s, 'event', %s, %s, '{idle}', '{}', %s, 'schedule', %s, %s)",
                (writer.id, now, now, new_id(), now, [new_id()], new_id(), now, new_id()),
            ),
            (
                "INSERT INTO hub.ceremony (id, kind, challenge, created_at, expires_at)"
                " VALUES (%s, 'login', %s, %s, %s)",
                (new_id(), secrets.token_bytes(32), now, now + timedelta(seconds=300)),
            ),
            (
                "INSERT INTO hub.device_presence (device_id, hub_instance, connected_at, last_heartbeat_at)"
                " VALUES (%s, 'hub-1', %s, %s)",
                (device.id, now, now),
            ),
            (
                # the enrollment of the org's own device (the platform's enrollment is in every org's file), so a rule
                # of `device_enrollment` that selected too much shows in the other org's file
                "INSERT INTO hub.device_enrollment (invite_id, device_id, request, created_at, certified_at)"
                " VALUES ('estate-org-device', %s, %s, %s, %s)",
                (device.id, Jsonb({"kind": "org"}), now, now),
            ),
            (
                "INSERT INTO hub.task_transition (task_id, seq, state, reason, at, by_id)"
                " VALUES (%s, 1, 'working', NULL, %s, %s)",
                (self.task, now, writer.id),
            ),
            (
                # the hosted orchestrator of the writer (ADR-320): exported with its task
                "INSERT INTO hub.hosted_orchestrator (user_id, task_id, created_at) VALUES (%s, %s, %s)",
                (writer.id, self.task, now),
            ),
            (
                "INSERT INTO hub.hosted_orchestrator_task (task_id, user_id, created_at, number)"
                " VALUES (%s, %s, %s, 1)",
                (self.task, writer.id, now),
            ),
            (
                "INSERT INTO hub.task_attention (task_id, org_id, wg_id, owner_id, category, reason, since, seq,"
                " subagents_total, subagents_active, updated_at)"
                " VALUES (%s, %s, %s, %s, 'working', 'working', %s, 1, 0, 0, %s)",
                (self.task, org, wg, writer.id, now, now),
            ),
            (
                # a working mode of the task (ADR-098 section 3)
                "INSERT INTO hub.task_mode (task_id, mode, version, state, chosen_by, way, changed_at, changed_by)"
                " VALUES (%s, 'test', 1, 'on', %s, 'web', %s, %s)",
                (self.task, writer.id, now, writer.id),
            ),
            *self._monitor(now),
            (
                # a captured task of the workgroup and its link to the task (ADR-455 section 4)
                "INSERT INTO hub.task (id, org_id, wg_id, owner_id, state, created_at, state_at, last_activity_at)"
                " SELECT %s, org_id, wg_id, owner_id, 'idle', created_at, state_at, last_activity_at FROM hub.task"
                " WHERE id = %s",
                (captured, self.task),
            ),
            (
                "INSERT INTO hub.task_link (id, org_id, from_task_id, to_task_id, kind, created_by, created_at)"
                " VALUES (%s, %s, %s, %s, 'blocks', %s, %s)",
                (new_id(), org, captured, self.task, writer.id, now),
            ),
            (
                # a finished follow of the sub-tasks of the captured task (ADR-906 section 2)
                "INSERT INTO hub.task_follow (task_id, org_id, wg_id, requested_by, requested_at, state, next_at,"
                " finished_at) SELECT id, org_id, wg_id, %s, %s, 'done', %s, %s FROM hub.task WHERE id = %s",
                (writer.id, now, now, now, captured),
            ),
            # a workflow of the org with a status and a transition, a resolution and a topic that uses the workflow
            # (ADR-906 section 1)
            (
                "INSERT INTO hub.workflow (id, org_id, created_by, created_at) VALUES (%s, %s, %s, %s)",
                (workflow, org, writer.id, now),
            ),
            *(
                (
                    "INSERT INTO hub.workflow_status (id, workflow_id, org_id, category, position, category_default)"
                    " VALUES (%s, %s, %s, 'todo', %s, %s)",
                    (status, workflow, org, position, position == 0),
                )
                for position, status in enumerate(statuses)
            ),
            (
                "INSERT INTO hub.workflow_transition (id, workflow_id, org_id, from_status_id, to_status_id, position)"
                " VALUES (%s, %s, %s, %s, %s, 0)",
                (new_id(), workflow, org, *statuses),
            ),
            (
                "INSERT INTO hub.resolution (id, org_id, position, created_by, created_at) VALUES (%s, %s, 0, %s, %s)",
                (new_id(), org, writer.id, now),
            ),
            (
                "INSERT INTO hub.topic_workflow (topic_id, org_id, workflow_id, updated_by, updated_at)"
                " VALUES (%s, %s, %s, %s, %s)",
                (moved_topic, org, workflow, writer.id, now),
            ),
            (
                # a finished move of the topic's tasks after its workflow was given (inventory V-PR2190-b)
                "INSERT INTO hub.topic_move (topic_id, org_id, requested_by, requested_at, state, next_at, finished_at)"
                " VALUES (%s, %s, %s, %s, 'done', %s, %s)",
                (moved_topic, org, writer.id, now, now, now),
            ),
            # an own issue type offered by a topic, and the keys of a topic with the task's key (ADR-906 section 2)
            (
                "INSERT INTO hub.issue_type (id, org_id, level, icon, created_by, created_at)"
                " VALUES (%s, %s, 'standard', 'feature', %s, %s)",
                (own_type, org, writer.id, now),
            ),
            (
                "INSERT INTO hub.topic_type (id, topic_id, org_id, issue_type, type_id, position)"
                " VALUES (%s, %s, %s, 'custom', %s, 0)",
                (new_id(), keyed_topic, org, own_type),
            ),
            (
                "INSERT INTO hub.topic_key_counter (topic_id, org_id, last, started_by, started_at)"
                " VALUES (%s, %s, 1, %s, %s)",
                (keyed_topic, org, writer.id, now),
            ),
            (
                "INSERT INTO hub.task_key (topic_id, number, task_id, org_id, assigned_at, ended_at)"
                " VALUES (%s, 1, %s, %s, %s, %s)",
                (keyed_topic, self.task, org, now, now),
            ),
            # a board of a topic with a column and the status it shows (ADR-906 section 3)
            (
                "INSERT INTO hub.board (id, org_id, topic_id, mode, swimlane, position, created_by, created_at,"
                " updated_by, updated_at) VALUES (%s, %s, %s, 'kanban', 'none', 0, %s, %s, %s, %s)",
                (board, org, keyed_topic, writer.id, now, writer.id, now),
            ),
            (
                "INSERT INTO hub.board_column (id, board_id, org_id, position, wip_max) VALUES (%s, %s, %s, 0, 5)",
                (board_column, board, org),
            ),
            (
                "INSERT INTO hub.board_column_status (id, board_id, column_id, org_id, category, added_at)"
                " VALUES (%s, %s, %s, %s, 'todo', %s)",
                (new_id(), board, board_column, org, now),
            ),
            (
                # a planned sprint of the board (ADR-906 section 4): exported after its board, before the task rows
                "INSERT INTO hub.sprint (id, org_id, board_id, number, created_by, created_at)"
                " VALUES (%s, %s, %s, 1, %s, %s)",
                (new_id(), org, board, writer.id, now),
            ),
            (
                # the writer's pin of the task (ADR-715)
                "INSERT INTO hub.task_pin (id, user_id, task_id, org_id, pinned_at) VALUES (%s, %s, %s, %s, %s)",
                (new_id(), writer.id, self.task, org, now),
            ),
            (
                # a watched repository of the org with what its reader reported (ADR-1035)
                "INSERT INTO hub.repo_watch (id, org_id, wg_id, epoch, sealed, added_by, added_at)"
                " VALUES (%s, %s, %s, 1, %s, %s, %s)",
                (repo_watch, org, wg, "A" * 250 + "Q", writer.id, now),
            ),
            (
                "INSERT INTO hub.repo_snapshot (id, org_id, watch_id, at, private, open_issues, ci_develop)"
                " VALUES (%s, %s, %s, %s, false, 2, 'success')",
                (new_id(), org, repo_watch, now),
            ),
            (
                "INSERT INTO hub.repo_item (id, org_id, watch_id, tag, at, state, class, draft, release, counted, ci,"
                " mergeable, review, epoch, sealed, fp, links) VALUES (%s, %s, %s, %s, %s, 'open', 'ready', false,"
                " false, true, 'success', 'clean', 'approved', 1, %s, %s, '[]')",
                (repo_item, org, repo_watch, "B" * 42 + "Q", now, "C" * 360, "D" * 42 + "Q"),
            ),
            (
                "INSERT INTO hub.repo_change (id, org_id, watch_id, at, kind, tag, item_id, to_value)"
                " VALUES (%s, %s, %s, %s, 'opened', %s, %s, 'ready')",
                (new_id(), org, repo_watch, now, "B" * 42 + "Q", repo_item),
            ),
            (
                # a core repository of the org with a branch, a pull request, its check, review comment, change and
                # task link, in the clear (ADR-1137 sections 4 and 8)
                "INSERT INTO hub.core_repo (id, org_id, full_name, listed_at, read_at, open_issues)"
                " VALUES (%s, %s, 'dfxswiss/agent', %s, %s, 3)",
                (core_repo, org, now, now),
            ),
            # who repairs an ignored entry of the repository's lists (ADR-2778)
            (
                "INSERT INTO hub.entry_repair (org_id, repo_id, list, entry, task_id, asking_task_id, operation_id,"
                " assigned_at) VALUES (%s, %s, 'test-results', 'hub/tasks', %s, %s, %s, %s)",
                (org, core_repo, self.task, self.task, new_id(), now),
            ),
            # a measuring run of the repository with one VM and one finished row (ADR-2852)
            (
                "INSERT INTO hub.measuring_run (id, org_id, repo_id, head, night, state, created_at)"
                " VALUES (%s, %s, %s, %s, '2026-12-27', 'measuring', %s)",
                (measuring_run, org, core_repo, "a" * 40, now),
            ),
            (
                "INSERT INTO hub.measuring_job (id, org_id, run_id, kind, state, cores, seconds)"
                " VALUES (%s, %s, %s, 'test', 'waiting', 4, 12.5)",
                (measuring_job, org, measuring_run),
            ),
            (
                "INSERT INTO hub.measuring_row (org_id, run_id, list, entry, job_id, report, verdict, at)"
                " VALUES (%s, %s, 'test-results', 'hub/tasks', %s, 'a line', 'pass', %s)",
                (org, measuring_run, measuring_job, now),
            ),
            # a night of the repository without a run (ADR-2852)
            (
                "INSERT INTO hub.measuring_night (id, org_id, repo_id, night, waits, reason, closed_at, left_at)"
                " VALUES (%s, %s, %s, '2026-12-28', 'not_read', 'not_read', %s, %s)",
                (new_id(), org, core_repo, now, now),
            ),
            # a note about a pull request of that repository (ADR-2925)
            (
                "INSERT INTO hub.pull_note (id, org_id, wg_id, repo_id, number, class, head_sha, session_id, task_id,"
                " at) VALUES (%s, %s, %s, %s, 7, 'hint', repeat('a', 40), %s, %s, %s)",
                (new_id(), org, wg, core_repo, self.session, self.task, now),
            ),
            (
                "INSERT INTO hub.measuring_setting (org_id, task_id, free_percent, set_by, set_at)"
                " VALUES (%s, %s, 30, %s, %s)",
                (org, self.task, new_id(), now),
            ),
            (
                # the repositories its installation reaches as GitHub last answered (ADR-1316 D-2)
                "INSERT INTO hub.installation_reach (org_id, repos, writable, read_at, writes_at)"
                " VALUES (%s, %s, %s, %s, %s)",
                (org, ["dfxswiss/agent", "dfxswiss/other"], ["dfxswiss/agent"], now, now),
            ),
            (
                "INSERT INTO hub.core_branch (id, org_id, repo_id, name, listed_at, head_sha, ci, ci_counts)"
                " VALUES (%s, %s, %s, 'develop', %s, %s, 'success', '{\"success\": 2}')",
                (core_branch, org, core_repo, now, "a" * 40),
            ),
            (
                # a branch deleted in that repository (HOT-33)
                "INSERT INTO hub.core_branch_place (repo_id, name, org_id, present, at, pushed_at, pushed_from,"
                " pushed_until, deleted_from, deleted_until, judged_at)"
                " VALUES (%s, 'gone', %s, false, %s, %s, %s, %s, %s, %s, %s)",
                (core_repo, org, *[now] * 7),
            ),
            (
                # a head of that branch, a red phase that ended and its cause (ADR-4679)
                "INSERT INTO hub.core_branch_head (branch_id, org_id, head_sha, before_sha, seen_at, kinds, unsure,"
                " green_kinds) VALUES (%s, %s, %s, %s, %s, '{code}', '{rows}', '{unclear}')",
                (core_branch, org, "a" * 40, "b" * 40, now),
            ),
            (
                "INSERT INTO hub.core_branch_red (id, org_id, branch_id, since, head_sha, checks, ended_at, green_sha)"
                " VALUES (%s, %s, %s, %s, %s, '{lint}', %s, %s)",
                (core_red, org, core_branch, now, "a" * 40, now, "c" * 40),
            ),
            (
                "INSERT INTO hub.core_branch_red_cause (id, org_id, red_id, kind, reason, since, ended_at, entries,"
                " entries_total, first_red_sha, last_good_sha, unjudged, pulls, pulls_unnamed, checks)"
                " VALUES (%s, %s, %s, 'code', 'failed_check', %s, %s, '[]', 0, %s, %s, 0, '{7}', 0, '{lint}')",
                (red_cause, org, core_red, now, now, "a" * 40, "b" * 40),
            ),
            (
                # its repair, the order to a task and who owns the repair tasks of the repository (ADR-4983)
                "INSERT INTO hub.core_branch_repair (id, org_id, repo_id, cause_id, state, reason, attempt, head_sha,"
                " since, ended_at) VALUES (%s, %s, %s, %s, 'ended', 'cause_ended', 1, %s, %s, %s)",
                (red_repair, org, core_repo, red_cause, "a" * 40, now, now),
            ),
            (
                "INSERT INTO hub.core_branch_repair_order (id, org_id, repair_id, kind, attempt, task_id, ordered_at,"
                " delivered_at, delivered_by, session_id) VALUES (%s, %s, %s, 'order', 1, %s, %s, %s, %s, %s)",
                (new_id(), org, red_repair, self.task, now, now, new_id(), self.session),
            ),
            (
                "INSERT INTO hub.core_branch_repair_owner (repo_id, org_id, owner_id, wg_id, set_by, set_at)"
                " VALUES (%s, %s, %s, %s, %s, %s)",
                (core_repo, org, writer.id, wg, writer.id, now),
            ),
            (
                # the notice of that red phase (ADR-4979)
                "INSERT INTO hub.core_branch_notice (red_id, side, org_id, at, ref, told, state, attempts, tried_at)"
                " VALUES (%s, 'red', %s, %s, %s, '{}', 'none', 0, NULL)",
                (core_red, org, now, f"{core_red}:code:dfxswiss/agent:develop"),
            ),
            (
                # its list of response times on that branch with one ignored row (ADR-2784)
                "INSERT INTO hub.core_list (org_id, repo_id, branch, list, path, seen_sha, seen_at, blob_sha,"
                " written_at) VALUES (%s, %s, 'develop', 'response-times', 'docs/response-times.csv', %s, %s, %s, %s)",
                (org, core_repo, "c" * 40, now, "c" * 40, now),
            ),
            (
                "INSERT INTO hub.core_list_row (org_id, repo_id, branch, list, entry, state, at, duration,"
                " ignored_until) VALUES (%s, %s, 'develop', 'response-times', 'GET /v1/me', 'run', %s, 12.5, %s)",
                (org, core_repo, now, now),
            ),
            (
                # the read of the tests its code skips, with one marker (ADR-3234)
                "INSERT INTO hub.core_skip_read (org_id, repo_id, branch, started_at, head_sha, markers, read_at)"
                " VALUES (%s, %s, 'develop', %s, %s, 1, %s)",
                (org, core_repo, now, "a" * 40, now),
            ),
            (
                "INSERT INTO hub.core_skip (org_id, repo_id, path, line, kind) VALUES (%s, %s, 'tests/a', 3, 'skip')",
                (org, core_repo),
            ),
            (
                "INSERT INTO hub.core_pull (id, org_id, repo_id, number, title, author, draft, labels, state, base,"
                " head, head_sha, created_at, updated_at, review_decision, mergeable, mergeable_head_sha, class,"
                " counted, merge_ready, release, read_at, written_by) VALUES (%s, %s, %s, 7, 'Fix a typo', 'someone',"
                " false, '{bug,\"needs review\"}', 'open', 'develop', 'fix-typo', %s, %s, %s, 'REVIEW_REQUIRED',"
                " 'clean', %s, 'waiting', true, false, false, %s, 'reconcile')",
                (core_pull, org, core_repo, "b" * 40, now, now, "b" * 40, now),
            ),
            (
                # a covered repository beside the core ones with its open pull request (ADR-4518)
                "INSERT INTO hub.covered_repo (id, org_id, full_name, github_id, private, default_branch, state,"
                " due_at, first_seen_at) VALUES (%s, %s, 'example-org/covered', 77, true, 'main', 'covered', %s, %s)",
                (covered_repo, org, now, now),
            ),
            (
                "INSERT INTO hub.covered_pull (id, org_id, repo_id, number, title, author, draft, labels, state, base,"
                " head, head_sha, created_at, updated_at, changed_at) VALUES (%s, %s, %s, 9, 'Add a page', 'someone',"
                " false, '{bug}', 'open', 'main', 'add-page', %s, %s, %s, %s)",
                (new_id(), org, covered_repo, "c" * 40, now, now, now),
            ),
            (
                # the wait of that pull request for a person (`agent_hub.personwaits`)
                "INSERT INTO hub.pull_person_wait (pull_id, org_id, login, set_at) VALUES (%s, %s, 'someone', %s)",
                (core_pull, org, now),
            ),
            (
                # the writer ignores that pull request in their own reads (ADR-1035 amendment 1)
                "INSERT INTO hub.core_pull_ignore (id, org_id, user_id, core_pull_id, created_at)"
                " VALUES (%s, %s, %s, %s, %s)",
                (new_id(), org, writer.id, core_pull, now),
            ),
            (
                "INSERT INTO hub.core_check (id, org_id, repo_id, head_sha, kind, workflow, name, status, conclusion,"
                " github_id, updated_at, read_at, counted_at, known_at, paired_at) VALUES (%s, %s, %s, %s,"
                " 'check_run', 'platform-static', 'lint', 'completed', 'success', 11, %s, %s, %s, %s, %s)",
                (new_id(), org, core_repo, "b" * 40, now, now, now, now, now),
            ),
            (
                "INSERT INTO hub.core_review (id, org_id, repo_id, number, comment_id, run, head_sha, result, defects,"
                " author, at, read_at) VALUES (%s, %s, %s, 7, 12, 1, %s, 'no_defect', 0, 'someone', %s, %s)",
                (new_id(), org, core_repo, "b" * 40, now, now),
            ),
            (
                # the review record of that pull request's head, the to-do its finding opened for the task and the
                # finding (docs/platform/pull-request-records.md)
                "INSERT INTO hub.pull_record (id, org_id, wg_id, repo_id, number, kind, head_sha, session_id, task_id,"
                " at, run, passes, models, blockers, todos, hints) VALUES (%s, %s, %s, %s, 7, 'review', %s, %s, %s, %s,"
                " 2, 1, '{model-x,model-y}', 0, 1, 0)",
                (pull_record, org, wg, core_repo, "b" * 40, self.session, self.task, now),
            ),
            (
                # the comparison that let that review lapse at a later head (ADR-2930)
                "INSERT INTO hub.pull_record_comparison (org_id, repo_id, number, head_sha, run, reviewed_head,"
                " record_id, reason, old_base, new_base, kept_base, at)"
                " VALUES (%s, %s, 7, %s, 2, %s, %s, 'own_change', %s, %s, %s, %s)",
                (org, core_repo, "e" * 40, "b" * 40, pull_record, "c" * 40, "d" * 40, "f" * 40, now),
            ),
            (
                # a verdict that waited for an observation of the hub (ADR-4405)
                "INSERT INTO hub.pull_record_wait (operation_id, org_id, first_at) VALUES (%s, %s, %s)",
                (new_id(), org, now),
            ),
            (
                "INSERT INTO hub.task_todo_item (id, org_id, wg_id, task_id, position, origin, record_id,"
                " record_position, repo_id, number, session_id, created_at, state, state_at, done_repo_id,"
                " done_number, done_head_sha, done_session_id)"
                " VALUES (%s, %s, %s, %s, 1, 'review', %s, 1, %s, 7, %s, %s, 'done', %s, %s, 8, %s, %s)",
                (
                    todo_item,
                    org,
                    wg,
                    self.task,
                    pull_record,
                    core_repo,
                    self.session,
                    now,
                    now,
                    core_repo,
                    "c" * 40,
                    self.session,
                ),
            ),
            (
                "INSERT INTO hub.pull_finding (record_id, position, org_id, class, harm, todo_id)"
                " VALUES (%s, 1, %s, 'task_todo', NULL, %s)",
                (pull_record, org, todo_item),
            ),
            (
                # a pull request outside the core repositories a session of the task pushed to and its review record
                # (docs/platform/pull-request-records.md, last step), with the hub's own read of it and a Ready it
                # accepted and wrote, the start of its light checks and the build and ask of its merge, every column
                # filled (migrations 20261224101011_pull_record_pull_hub, 20261224111500_pull_record_pull_light,
                # 20261224121328_pull_record_pull_merge and 20261229161742_pull_record_pull_head_read); the hold its
                # trigger derives from them needs a read of the head and the build's base
                # (20261231183000_pull_record_pull_hold)
                "INSERT INTO hub.pull_record_pull (id, org_id, wg_id, repo, number, head_sha, task_id, head_at,"
                " open_blockers, todos_left, created_at, updated_at, state, facts, read_at, ready_head,"
                " ready_operation, ready_actor, ready_at, ready_outcome, light_head, light_at, light_outcome,"
                " read_due_at, merge_head, merge_base, merge_facts, merge_failure, merge_built_at, merge_asked,"
                " head_read_at, head_seen_at, head_confirmed_at, head_moved_at, noted_by, head_observed,"
                " head_observed_at, registered_at, left_read_at, merge_by, refused_by)"
                " VALUES (%s, %s, %s, 'example-org/other', 3, %s, %s, %s, 1, 0, %s, %s, 'open',"
                " jsonb_build_object('draft', false, 'base_ref', 'develop', 'head_sha', repeat('d', 40)),"
                " %s, %s, %s, 7, %s, 'done', %s, %s, 'done', %s, %s, 'develop',"
                " '{\"open\": true}', 'held:review2', %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s,"
                " 'hub', 'person')",
                (
                    *(outside_pull, org, wg, "d" * 40, self.task, now, now, now, now, "d" * 40, outside_record, now),
                    *("d" * 40, now, now, "d" * 40, now, "d" * 40, now, now, now, now, outside_record),
                    *("d" * 40, now, now, now),
                ),
            ),
            (
                "INSERT INTO hub.pull_record (id, org_id, wg_id, pull_id, number, kind, head_sha, session_id, task_id,"
                " at, run, passes, models, blockers, todos, hints) VALUES (%s, %s, %s, %s, 3, 'review', %s, %s, %s, %s,"
                " 1, 1, '{model-x}', 1, 0, 0)",
                (outside_record, org, wg, outside_pull, "d" * 40, self.session, self.task, now),
            ),
            (
                # the hub's build of the facts of auto-merge of that pull request (ADR-1316 P5), with the time it proves
                # (20261231132600_core_pull_facts_proven_at)
                "INSERT INTO hub.core_pull_facts (repo_id, number, org_id, head_sha, base_ref, facts, checks_read,"
                " merge_sha, built_at, source_read_at, proven_at) VALUES (%s, 7, %s, %s, 'develop',"
                " '{\"open\": true}', true, %s, %s, %s, %s)",
                (core_repo, org, "b" * 40, "c" * 40, now, now, now),
            ),
            (
                # the hub's stored decision of that pull request (E-93, ADR-1869 part 1), computed on the first
                # revision of the organization's freeze below and the first revision of its repository (ADR-2363
                # point 5)
                "INSERT INTO hub.core_pull_decision (repo_id, number, org_id, head_sha, assessed_sha, verdict,"
                " blockers, rule_version, assessed_at, freeze_revision, repo_revision, rules)"
                " VALUES (%s, 7, %s, %s, %s, 'blocked', '{review2}', 'mp-x', %s, 1, 1, %s)",
                (
                    core_repo,
                    org,
                    "b" * 40,
                    "b" * 40,
                    now,
                    json.dumps({"head": "b" * 40, "stage": "feature", "rules": [["review2", "fail", "missing"]]}),
                ),
            ),
            (
                # the CI entry the hub posted on the head of that pull request (PR-2915)
                "INSERT INTO hub.core_head_light (repo_id, head_sha, org_id, number, workflows, state, description,"
                " target_url, run_id, posted_at) VALUES (%s, %s, %s, 7, '{ci.yml}', 'pending', 'runs',"
                " 'https://github.com/invented-org/invented-core/actions/runs/1', 1, %s)",
                (core_repo, "b" * 40, org, now),
            ),
            (
                # the check run that shows a dispatched run on that head (ADR-3794)
                "INSERT INTO hub.core_run_check (repo_id, run_id, org_id, head_sha, attempt, name, check_run_id, state,"
                " posted_at) VALUES (%s, 2, %s, %s, 1, 'Tests', 3, 'in_progress', %s)",
                (core_repo, org, "b" * 40, now),
            ),
            (
                # the newest move of a branch of that repository (ADR-3826)
                "INSERT INTO hub.core_base_move (repo_id, name, org_id, moved, moved_at)"
                " VALUES (%s, 'develop', %s, 3, %s)",
                (core_repo, org, now),
            ),
            (
                # the check results the pull readers wait for on a pull request of it (ADR-4716)
                "INSERT INTO hub.core_pull_awaited (repo_id, number, org_id, head_sha, runs, unordered, at)"
                """ VALUES (%s, 7, %s, %s, '[["CI", "Tests", 3, "failure", null, false]]', false, %s)""",
                (core_repo, org, "b" * 40, now),
            ),
            (
                "INSERT INTO hub.core_pull_change (id, org_id, repo_id, number, at, kind, to_value, cause)"
                " VALUES (%s, %s, %s, 7, %s, 'opened', 'open', 'reconcile')",
                (new_id(), org, core_repo, now),
            ),
            (
                "INSERT INTO hub.core_pull_task (id, org_id, repo_id, number, task_id, source, at)"
                " VALUES (%s, %s, %s, 7, %s, 'title', %s)",
                (new_id(), org, core_repo, self.task, now),
            ),
            (
                # an order of the guard of open pull requests, delivered (ADR-1517)
                "INSERT INTO hub.core_pull_order (id, org_id, repo_id, number, head_sha, task_id, kind, session_id,"
                " ordered_at, delivered_at, delivered_by) VALUES (%s, %s, %s, 7, %s, %s, 'notice', %s, %s, %s, %s)",
                (new_id(), org, core_repo, "1" * 40, self.task, self.session, now, now, new_id()),
            ),
            (
                # an intent the shadow of the hub's pull request orchestration recorded for it (ADR-1661)
                "INSERT INTO hub.core_pull_intent (id, org_id, repo_id, number, head_sha, kind, key, mode, detail,"
                " recorded_at) VALUES (%s, %s, %s, 7, %s, 'status', %s, 'shadow', '{\"explanation\": \"waiting\"}',"
                " %s)",
                (new_id(), org, core_repo, "b" * 40, "e" * 64, now),
            ),
            (
                # the run the live job of the orchestration recorded for that intent (ADR-1661 step 5)
                "INSERT INTO hub.core_pull_intent_run (id, org_id, key, outcome, ran_at)"
                " VALUES (%s, %s, %s, 'stale', %s)",
                (new_id(), org, "e" * 64, now),
            ),
            (
                # the stage the merged pull request reached and the pull request that reverted it (TASK-GLANCE)
                "INSERT INTO hub.core_pull_stage (id, org_id, repo_id, number, branch, state, via, reached_at,"
                " carrier_sha, checked_at) VALUES (%s, %s, %s, 7, 'staging', 'reached', 'ancestor', %s, %s, %s)",
                (new_id(), org, core_repo, now, "c" * 40, now),
            ),
            (
                "INSERT INTO hub.core_pull_revert (id, org_id, repo_id, number, by_number, found_at)"
                " VALUES (%s, %s, %s, 7, 8, %s)",
                (new_id(), org, core_repo, now),
            ),
            (
                # the repository's open request of the count of its release pull requests (task_todos)
                "INSERT INTO hub.release_todos_due (repo_id, org_id, requested_at) VALUES (%s, %s, %s)",
                (core_repo, org, now),
            ),
            (
                # the core pull request merged without Review 1: the task's merge obligation and its first step
                # (ADR-1153)
                "INSERT INTO hub.merge_obligation (id, org_id, wg_id, task_id, repo_id, number, opened_at)"
                " VALUES (%s, %s, %s, %s, %s, 7, %s)",
                (merge_obligation, org, wg, self.task, core_repo, now),
            ),
            (
                "INSERT INTO hub.merge_obligation_step (obligation_id, seq, at, kind, source, review1, review2)"
                " VALUES (%s, 1, %s, 'facts', 'hub', 'missing', 'missing')",
                (merge_obligation, now),
            ),
            (
                # the link a device's report attached to it: the obligation is open, so `merge_obligation_open` holds it
                "INSERT INTO hub.merge_obligation_step (obligation_id, seq, at, kind, epoch, tag)"
                " VALUES (%s, 2, %s, 'linked', 1, 'merged-link')",
                (merge_obligation, now),
            ),
            (
                # a merged link whose review facts the device has not read yet (ADR-1153)
                "INSERT INTO hub.merge_review (wg_id, epoch, tag, seq, at) VALUES (%s, 1, 'merged-link', 1, %s)",
                (wg, now),
            ),
            (
                # the hub woke the task's session for its unfinished pull request work (ADR-1490)
                "INSERT INTO hub.task_supervision (id, org_id, task_id, session_id, event, key, person_at, heads, at)"
                " VALUES (%s, %s, %s, %s, 'woken', %s, %s, '[]', %s)",
                (new_id(), org, self.task, self.session, "0" * 64, now, now),
            ),
            (
                # the writer watches the task and was named as mentioned in one of its events (ADR-906 section 9)
                "INSERT INTO hub.task_watcher (id, task_id, org_id, user_id, since, source)"
                " VALUES (%s, %s, %s, %s, %s, 'creator')",
                (new_id(), self.task, org, writer.id, now),
            ),
            (
                "INSERT INTO hub.task_mention (id, org_id, task_id, event_id, user_id, by_id, at)"
                " VALUES (%s, %s, %s, %s, %s, %s, %s)",
                (new_id(), org, self.task, new_id(), writer.id, writer.id, now),
            ),
            (
                # the writer logged an hour of work on the task (ADR-906 section 9)
                "INSERT INTO hub.work_log (id, org_id, task_id, user_id, started_at, seconds, created_at, created_by)"
                " VALUES (%s, %s, %s, %s, %s, 3600, %s, %s)",
                (new_id(), org, self.task, writer.id, now, now, writer.id),
            ),
            (
                # the task's due day was reached (ADR-906 section 9): the record of the job dates.due
                "INSERT INTO hub.task_due_day (task_id, day, org_id, wg_id, at) VALUES (%s, %s, %s, %s, %s)",
                (self.task, now.date(), org, wg, now),
            ),
            (
                # an admin's automation rule, a run of it on the task and the offer it made (ADR-906 section 8)
                "INSERT INTO hub.automation_rule (id, org_id, trigger, condition, actions, state, version, saved_by,"
                " saved_at, created_by, created_at, since_seq) VALUES (%s, %s, 'task_created', '{}',"
                " '[{\"kind\": \"offer\"}]', 'enabled', 1, %s, %s, %s, %s, 0)",
                (automation_rule, org, writer.id, now, writer.id, now),
            ),
            (
                "INSERT INTO hub.automation_run (id, rule_id, rule_version, org_id, wg_id, task_id, trigger, seq,"
                " event_key, chain_id, depth, outcome, acted_as, at) VALUES (%s, %s, 1, %s, %s, %s, 'task_created', 1,"
                " 'seq:1', %s, 0, 'done', %s, %s)",
                (automation_run, automation_rule, org, wg, self.task, automation_run, writer.id, now),
            ),
            (
                "INSERT INTO hub.automation_offer (id, rule_id, run_id, org_id, wg_id, task_id, offered_to, created_at,"
                " state) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, 'open')",
                (new_id(), automation_rule, automation_run, org, wg, self.task, writer.id, now),
            ),
            (
                "INSERT INTO hub.session_transition (session_id, seq, state, at, received_at, reported_by)"
                " VALUES (%s, 1, 'working', %s, %s, %s)",
                (self.session, now, now, device.id),
            ),
            (
                # a release request of the session and the device's answer (ADR-631, KONZEPT E-66)
                "INSERT INTO hub.session_release (session_id, seq, kind, at, requested_at, target, cut, need_mib,"
                " outcome) VALUES (%s, 1, 'requested', %s, %s, %s, false, 4096, NULL),"
                " (%s, 2, 'answered', %s, %s, %s, false, 4096, 'busy')",
                (self.session, now, now, device.id, self.session, now, now, device.id),
            ),
            (
                # the model access the hub decided for the session, and its decision (ADR-818)
                "INSERT INTO hub.session_access (session_id, seq, kind, source, key, wait, cause, applied, decided_at)"
                " VALUES (%s, 1, 'subscription', 'file', 'operator:max-01', NULL, '{\"trigger\": \"start\"}', false,"
                " %s)",
                (self.session, now),
            ),
            (
                "INSERT INTO hub.access_decision (id, session_id, seq, org_id, device_id, trigger, kind, source,"
                " chosen, wait, reason, candidates, applied, decided_at) VALUES (%s, %s, 1, %s, %s, 'start',"
                " 'subscription', 'file', 'operator:max-01', NULL, NULL, '[]', false, %s)",
                (new_id(), self.session, org, device.id, now),
            ),
            (
                # what the session's gateway observed of that access, and the limit the hub made of it (ADR-818)
                "INSERT INTO hub.access_observation (id, session_id, seq, org_id, device_id, access_key, status,"
                " effect, at, received_at) VALUES (%s, %s, 1, %s, %s, 'operator:max-01', '429', 'deferred', %s, %s)",
                (new_id(), self.session, org, device.id, now, now),
            ),
            (
                "INSERT INTO hub.access_limit (id, access_key, kind, at, until, org_id, session_id, device_id,"
                " created_at) VALUES (%s, 'operator:max-01', 'deferred', %s, %s, %s, %s, %s, %s)",
                (new_id(), now, now + timedelta(minutes=5), org, self.session, device.id, now),
            ),
            (
                # the session held by its task's urgency while the organization's free quota was low (ADR-1148)
                "INSERT INTO hub.urgency_hold (id, session_id, task_id, org_id, urgency, threshold, variant,"
                " free_percent, measured_at, held_at) VALUES (%s, %s, %s, %s, 'normal', 6, 'general', 5.5, %s, %s)",
                (new_id(), self.session, self.task, org, now, now),
            ),
            (
                # the organization's figure as the hub last computed it for that hold (ADR-1148 section 7)
                "INSERT INTO hub.urgency_figure (org_id, variant, free_percent, measured_at, computed_at)"
                " VALUES (%s, 'general', 5.5, %s, %s)",
                (org, now, now),
            ),
            (
                "INSERT INTO hub.vm (id, device_id, wg_id, state, golden_version, cpus, memory_mib, disk_gib,"
                " created_at, state_at) VALUES ('vm-0000000a', %s, %s, 'running', 'g1', 2, 4096, 20, %s, %s),"
                " ('vm-0000000b', %s, NULL, 'pool', 'g1', 2, 4096, 20, %s, %s)",
                (device.id, wg, now, now, device.id, now, now),
            ),
            # the order key and the open numbers of the overview (V57, migration 20261222182519_session_active_order):
            # a later transition of the session (its `active_at` is no longer its `created_at`), an ended session and an
            # open one on the running VM, so a restore that derived `active_at` again or counted the VMs wrong differs
            (
                "INSERT INTO hub.session_transition (session_id, seq, state, at, received_at, reported_by)"
                " VALUES (%s, 2, 'idle', %s, %s, %s)",
                (self.session, now + timedelta(minutes=1), now + timedelta(minutes=1), device.id),
            ),
            (
                "INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, device_id, vm_id, depth, state,"
                " created_at, ended_at) VALUES (%s, %s, %s, %s, %s, %s, NULL, 0, 'stopped', %s, %s)",
                (new_id(), self.task, org, wg, writer.id, device.id, now, now),
            ),
            (
                "INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, device_id, vm_id, depth, state,"
                " created_at) VALUES (%s, %s, %s, %s, %s, %s, 'vm-0000000a', 0, 'working', %s)",
                (new_id(), self.task, org, wg, writer.id, device.id, now),
            ),
            (
                "INSERT INTO hub.operation (id, org_id, wg_id, task_id, session_id, device_id, actor_id, type, state,"
                " dedupe_epoch, dedupe_tag, created_at) VALUES (%s, %s, %s, %s, %s, %s, %s, 'github.comment',"
                " 'accepted', 1, 'tag-1', %s)",
                (operation, org, wg, self.task, self.session, device.id, writer.id, now),
            ),
            (
                "INSERT INTO hub.operation_transition (operation_id, seq, state, at, by_id)"
                " VALUES (%s, 1, 'accepted', %s, NULL)",
                (operation, now),
            ),
            # a milestone of the org with a local target time, a linked pull request and task, a ticked item, its
            # first state and the kept answer of a session's link (ADR-1049 sections 1, 4 and 8)
            (
                "INSERT INTO hub.milestone (id, org_id, wg_id, responsible_id, target_day, target_time, target_zone,"
                " due_at, created_at, created_by, updated_at, updated_by)"
                " VALUES (%s, %s, NULL, %s, '2027-01-15', '17:30', 'Europe/Zurich', '2027-01-15T16:30:00Z', %s, %s,"
                " %s, %s)",
                (milestone, org, writer.id, now, writer.id, now, writer.id),
            ),
            (
                "INSERT INTO hub.milestone_pr (id, milestone_id, wg_id, epoch, tag, task_id, added_at, added_by,"
                " session_id) VALUES (%s, %s, %s, 1, %s, %s, %s, %s, %s)",
                (new_id(), milestone, wg, "A" * 43, self.task, now, writer.id, self.session),
            ),
            (
                "INSERT INTO hub.milestone_task (id, milestone_id, task_id, added_at, added_by)"
                " VALUES (%s, %s, %s, %s, %s)",
                (new_id(), milestone, self.task, now, writer.id),
            ),
            (
                "INSERT INTO hub.milestone_item (id, milestone_id, org_id, position, created_at, created_by, done_at,"
                " done_by) VALUES (%s, %s, %s, 1, %s, %s, %s, %s)",
                (new_id(), milestone, org, now, writer.id, now, writer.id),
            ),
            (
                "INSERT INTO hub.milestone_transition (milestone_id, seq, state, reasons, at, cause, notified)"
                " VALUES (%s, 1, 'open', ARRAY['prs_open'], %s, 'write', NULL)",
                (milestone, now),
            ),
            (
                "INSERT INTO hub.milestone_operation (operation_id, milestone_id, link_id, created, state, at)"
                " VALUES (%s, %s, %s, true, 'open', %s)",
                (operation, milestone, new_id(), now),
            ),
            # a dedicated Mac the workgroup booked by a session's request, active for its minimum, held by the task's
            # session through a member's assignment (ADR-1106, migration 20261214091252_mac_booking)
            (
                "INSERT INTO hub.mac_booking (id, org_id, wg_id, device_id, operation_id, state, minimum_hours,"
                " created_at, started_at, minimum_until, ends_at, minimum_charged)"
                " VALUES (%s, %s, %s, %s, %s, 'active', 24, %s, %s, %s, %s, true)",
                (mac_booking, org, wg, device.id, operation, now, now, mac_end, mac_end),
            ),
            (
                "INSERT INTO hub.mac_booking_holder (id, booking_id, seq, session_id, task_id, assigned_by,"
                " assigned_at) VALUES (%s, %s, 1, %s, %s, %s, %s)",
                (new_id(), mac_booking, self.session, self.task, writer.id, now),
            ),
            (
                # the vCPU time of the workgroup's VM while no session held it, per UTC hour (ADR-1085 D15, migration
                # 20261214122510_unheld_cost_hour)
                "INSERT INTO hub.unheld_cost_hour (hour, device_id, bearer_kind, bearer_id, org_id, wg_id, vm_id,"
                " vm_kind, vm_class, resource, price_id, quantity)"
                " VALUES (to_timestamp(floor(extract(epoch FROM %s::timestamptz) / 3600) * 3600), %s, 'workgroup', %s,"
                " %s, %s, 'vm-0000000a', 'session', 'M6', 'vcpu', 1, 60000)",
                (now, device.id, str(wg), org, wg),
            ),
            (
                # a CI check the device handed away that ended, kept with its outcome (ADR-631 section 8, E-66)
                "INSERT INTO hub.ci_handover (id, org_id, wg_id, task_id, session_id, source_id, target_id,"
                " object_id, memory_mib, state, outcome, created_at, updated_at)"
                " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, 8192, 'ended', '{\"state\": \"passed\"}', %s, %s)",
                (new_id(), org, wg, self.task, self.session, device.id, device.id, new_id(), now, now),
            ),
            (
                # a work VM start of the session the device granted and closed, kept as its record (WORK-START,
                # migration 20261217193407_work_start_queue); the hub numbers it (identity column)
                "INSERT INTO hub.work_start (session_id, caller, ticket, cpus, memory_mib, kind, created_at,"
                " expires_at, retry_at, target, closed_at) VALUES (%s, %s, %s, 2, 4096, 'work', %s, %s, %s, NULL, %s)",
                (self.session, device.id, "0123456789abcdef", now, now + timedelta(minutes=2), now, now),
            ),
            (
                # a test run of the session placed by the hub (ADR-1776, migration 20261219103000_run_placement):
                # its closed ticket of kind `run` and the attempt that ended on the device, both kept as their record
                "INSERT INTO hub.work_start (session_id, caller, ticket, cpus, memory_mib, kind, created_at,"
                " expires_at, retry_at, target, closed_at, operation_id)"
                " VALUES (%s, %s, %s, 2, 4096, 'run', %s, %s, %s, NULL, %s, %s)",
                (self.session, device.id, "fedcba9876543210", now, now + timedelta(minutes=2), now, now, operation),
            ),
            (
                "INSERT INTO hub.run_placement (id, work_start, operation_id, session_id, task_id, source, target,"
                " cpus, memory_mib, disk_mib, state, created_at, expires_at, accepted_at, started_at, ended_at,"
                " outcome)"
                " SELECT %s, w.seq, %s, s.id, s.task_id, %s, %s, 2, 4096, 30720, 'ended', %s, %s, %s, %s, %s, 'passed'"
                " FROM hub.work_start w JOIN hub.session s ON s.id = w.session_id WHERE w.ticket = 'fedcba9876543210'",
                (new_id(), operation, device.id, device.id, now, now + timedelta(minutes=2), now, now, now),
            ),
            (
                # a CI check of the session the hub placed on a device with room and that ended, kept with its sealed
                # order and result (ML-20, migration 20261222190103_ci_placement, E-66)
                "INSERT INTO hub.ci_placement (id, source_id, ticket, session_id, wg_id, epoch, cpus, memory_mib,"
                " order_sealed, target_id, state, result_sealed, created_at, placed_at, started_at, ended_at)"
                " VALUES (%s, %s, %s, %s, %s, 1, 2, 4096, 'c2VhbGVkLW9yZGVy', %s, 'ended', 'c2VhbGVkLXJlc3VsdA', %s,"
                " %s, %s, %s)",
                (new_id(), device.id, "0" * 31 + "1", self.session, wg, device.id, now, now, now, now),
            ),
            (
                # a head the hub checked and its one check, every column filled but the reason of an unfit definition
                # (migration 20261230133000_hub_ci_controller)
                "INSERT INTO hub.ci_head (id, org_id, repo_id, number, head_sha, base, digest, wg_id, task_id,"
                " session_id, priority, state, reason, posted, post_after, settled_at, created_at, ended_at, base_sha)"
                " SELECT %s, r.org_id, r.id, 7, %s, 'develop', '0123456789ab', %s, %s, %s, 2, 'ended', 'closed',"
                " 'success [0123456789ab] 1 of 1 passed', %s, %s, %s, %s, %s FROM hub.core_repo r WHERE r.org_id = %s"
                " ORDER BY r.id LIMIT 1",
                (new_id(), "c" * 40, wg, self.task, self.session, now, now, now, now, "b" * 40, org),
            ),
            (
                "INSERT INTO hub.ci_check (id, head_id, org_id, name, place, command, cwd, cpus,"
                " timeout_seconds, n, attempt, held, state, not_before, counts, exit_code, duration_ms, posted,"
                " created_at, started_at, ended_at) SELECT %s, h.id, h.org_id, 'light', 0, 'make light', '.', 2, 600,"
                " 1, 1, false, 'passed', %s, '{}', 0, 1000, 'success [0123456789ab] passed in 0m01s', %s, %s, %s"
                " FROM hub.ci_head h WHERE h.session_id = %s",
                (new_id(), now, now, now, now, self.session),
            ),
            (
                # its place in the hub's own queue, over before the hub kept the task there: a restore keeps the null
                # (migration 20270101205000_ci_placement_task_ended)
                "INSERT INTO hub.ci_placement (id, check_id, session_id, wg_id, cpus, memory_mib, priority, target_id,"
                " state, result, created_at, placed_at, started_at, ended_at) SELECT %s, c.id, h.session_id, h.wg_id,"
                " c.cpus, 4096, h.priority, %s, 'ended', '{}', %s, %s, %s, %s FROM hub.ci_check c"
                " JOIN hub.ci_head h ON h.id = c.head_id WHERE h.session_id = %s",
                (new_id(), device.id, now, now, now, now, self.session),
            ),
            (
                # the check run that reported it and that GitHub ended before the hub did, every column filled
                # (migration 20261230184500_hub_ci_report)
                "INSERT INTO hub.ci_report (id, head_id, org_id, name, n, check_run_id, phase, said, asked_at,"
                " ended_at, failure) SELECT %s, h.id, h.org_id, 'agent/light', 1, 4711, 'completed',"
                " 'success [0123456789ab] passed in 0m01s', %s, %s, 'refused:http_422' FROM hub.ci_head h"
                " WHERE h.session_id = %s",
                (new_id(), now, now, self.session),
            ),
            (
                # the work VM of that start placed on the device and ended when the device deleted it, kept as its
                # record (ML-18, migration 20261222222426_work_placement)
                "INSERT INTO hub.work_placement (id, work_start, session_id, task_id, source, target, cpus, memory_mib,"
                " disk_mib, state, created_at, expires_at, accepted_at, started_at, ended_at)"
                " SELECT %s, w.seq, %s, %s, %s, %s, 2, 4096, 30720, 'ended', %s, %s, %s, %s, %s FROM hub.work_start w"
                " WHERE w.session_id = %s AND w.ticket = '0123456789abcdef'",
                (new_id(), self.session, self.task, device.id, device.id, now, now, now, now, now, self.session),
            ),
            (
                # what the VM of a CI check of the session carries, as the device's runner reported it last
                # (FLEET-ASSIGNMENT, migration 20261221090000_workvm_assignment)
                "INSERT INTO hub.workvm_assignment (vm_id, session_id, device_id, ts, role, image, executing, check_id,"
                " check_name, head_sha) VALUES ('wvm-0000000a', %s, %s, %s, 'ci', 'work-2026.12.20', true,"
                " 'ck-0123456789ab', 'light', %s)",
                (self.session, device.id, now, "a" * 40),
            ),
            (
                "INSERT INTO hub.dedupe_slot (wg_id, epoch, tag, operation_id, expires_at)"
                " VALUES (%s, 1, 'tag-1', %s, %s)",
                (wg, operation, now + timedelta(days=1)),
            ),
            # the review comment the operation posts, claimed for its pull request and head (ADR-1145)
            (
                "INSERT INTO hub.review_claim (operation_id, wg_id, epoch, tag, head, run, defects, created_at)"
                " VALUES (%s, %s, 1, 'tag-1', %s, 'first', 0, %s)",
                (operation, wg, "a" * 40, now),
            ),
            # an instruction routed to a child on another device (ADR-631 section 7; any session stands in for it)
            (
                "INSERT INTO hub.child_prompt (operation_id, session_id, routed_at) VALUES (%s, %s, %s)",
                (operation, self.session, now),
            ),
            (
                "INSERT INTO hub.child_jobs (id, session_id, reported_at) VALUES (%s, %s, %s)",
                (new_id(), self.session, now),
            ),
            (
                "INSERT INTO hub.session_ping (id, session_id, kind, level, ref, created_at)"
                " VALUES (%s, %s, 'whiteboard.entry', 'workgroup', %s, %s)",
                (new_id(), self.session, new_id(), now),
            ),
            (
                "INSERT INTO hub.notification (id, recipient_id, kind, org_id, wg_id, task_id, created_at)"
                " VALUES (%s, %s, 'task.idle', %s, %s, %s, %s)",
                (new_id(), writer.id, org, wg, self.task, now),
            ),
            # a sealed direct message between two members of the org (ADR-1050)
            (
                "INSERT INTO hub.direct_message (id, org_id, sender_id, author_id, recipient_id, reply_to, thread_id,"
                " created_at, ct_bytes, header, ct, sig) VALUES (%s, %s, %s, %s, %s, NULL, %s, %s, 48, %s, %s, %s)",
                (
                    DIRECT_MESSAGE,
                    org,
                    writer.id,
                    writer.id,
                    scene.admin.id,
                    DIRECT_MESSAGE,
                    now,
                    Jsonb({"v": 1, "id": DIRECT_MESSAGE}),
                    secrets.token_bytes(48),
                    secrets.token_bytes(64),
                ),
            ),
            (
                "INSERT INTO hub.credential (id, owner_id, kind, version, epoch, header_text, ct, sig, updated_at,"
                " created_at, is_primary) VALUES (%s, %s, 'github', 1, 1, '{}', %s, %s, %s, %s, true)",
                (
                    new_id(),
                    writer.id,
                    aead.seal_blob(credential_key, CANARIES[2].encode(), b"aad"),
                    secrets.token_bytes(64),
                    now,
                    now,
                ),
            ),
            (
                # a company identity of the org and its org default (ADR-078)
                "INSERT INTO hub.credential (id, owner_id, kind, version, epoch, header_text, ct, sig, updated_at,"
                " created_at, is_primary, owner_kind)"
                " VALUES (%s, %s, 'github', 1, 1, '{}', %s, %s, %s, %s, false, 'org')",
                (company, org, secrets.token_bytes(40), secrets.token_bytes(64), now, now),
            ),
            (
                "INSERT INTO hub.github_default (scope, scope_id, identity_id, set_by, set_at)"
                " VALUES ('org', %s, %s, %s, %s)",
                (org, company, writer.id, now),
            ),
            (
                # the company identity enabled for the workgroup (ADR-113)
                "INSERT INTO hub.github_enablement (identity_id, wg_id, set_by, set_at) VALUES (%s, %s, %s, %s)",
                (company, wg, writer.id, now),
            ),
            (
                # the company identity holds a GitHub App (ADR-681)
                "INSERT INTO hub.github_app (identity_id, app_id, slug, set_by, set_at) VALUES (%s, 4242, 'acme-bot',"
                " %s, %s)",
                (company, writer.id, now),
            ),
            (
                # a GitHub owner the org asked to map, confirmed by an operator (ADR-2032 S3b)
                "INSERT INTO hub.gh_owner_map (id, owner, org_id, requested_by, requested_at, confirmed_by,"
                " confirmed_at) VALUES (%s, 'acme-github', %s, %s, %s, %s, %s)",
                (new_id(), org, writer.id, now, writer.id, now),
            ),
            (
                # the workgroup released for production logs and one log query a session ran (ADR-775)
                "INSERT INTO hub.logs_release (wg_id, org_id, enabled, set_by, set_at) VALUES (%s, %s, true, %s, %s)",
                (wg, org, writer.id, now),
            ),
            (
                # the auto-merge switch of the workgroup with the company identity as its merge account (ADR-695)
                "INSERT INTO hub.auto_merge_release (wg_id, org_id, enabled, identity_id, set_by, set_at)"
                " VALUES (%s, %s, true, %s, %s, %s)",
                (wg, org, company, writer.id, now),
            ),
            (
                # the workgroup whose pull requests the hub leads (ADR-1417, migration 20261228084800_wg_hub_leads)
                "INSERT INTO hub.wg_hub_leads (wg_id, org_id, enabled, set_by, set_at) VALUES (%s, %s, true, %s, %s)",
                (wg, org, writer.id, now),
            ),
            (
                # an answered question for figures (migration 20261231080000_coordinator_figures)
                "INSERT INTO hub.coordinator_figures (id, org_id, wg_id, question, tasks, since, until, asked_by,"
                " asked_at, state, attempts, computed_at, figures) VALUES (%s, %s, %s, repeat('a', 64),"
                " ARRAY[%s::uuid], %s, %s, %s, %s, 'computed', 1, %s, '{\"items_left_out\": 0}')",
                (new_id(), org, wg, new_id(), now - timedelta(days=1), now, writer.id, now, now),
            ),
            (
                # an ended merge order of a person of the workgroup, every column filled (ADR-1433, migration
                # 20261216200512_auto_merge_orders)
                "INSERT INTO hub.auto_merge_order (id, org_id, wg_id, person_id, repo, base, until, set_by, set_at,"
                " ended_by, ended_at) VALUES (%s, %s, %s, %s, 'acme/app', 'develop', %s, %s, %s, %s, %s)",
                (new_id(), org, wg, writer.id, now + timedelta(days=1), writer.id, now, writer.id, now),
            ),
            (
                # a revoked merge grant, every column filled (ADR-1660, migration 20261218170000_merge_requests)
                "INSERT INTO hub.merge_grant (id, org_id, wg_id, person_id, repo, base, release, until, set_by, set_at,"
                " revoked_by, revoked_at) VALUES (%s, %s, %s, %s, 'dfxswiss/agent', 'develop', false, %s, %s, %s, %s,"
                " %s)",
                (new_id(), org, wg, writer.id, now + timedelta(days=1), writer.id, now, writer.id, now),
            ),
            (
                # a merged merge request of a person (ADR-1660), written by the person's own account (ADR-3726)
                "INSERT INTO hub.merge_request (id, org_id, wg_id, repo, number, base, head_sha, actor_kind, actor_id,"
                " origin, grant_id, policy_version, idempotency_key, state, attempts, merge_sha, created_at,"
                " updated_at, ended_at, person_act) VALUES (%s, %s, %s, 'dfxswiss/agent', 7, 'develop', %s, 'user',"
                " %s, 'api', %s, 'policy-v1', 'backup-key-1', 'merged', 0, %s, %s, %s, %s, %s)",
                (new_id(), org, wg, "a" * 40, writer.id, new_id(), "c" * 40, now, now, now, new_id()),
            ),
            (
                # a merge of the base into that pull request GitHub refused, every column filled (ADR-1660 section 4,
                # migration 20261231040500_base_take)
                "INSERT INTO hub.base_take (id, org_id, pull_id, request_id, repo, number, base, head_sha, base_tip,"
                " merge_base, common, own, round, state, reason, taken_at, held_until, sent_at) VALUES (%s, %s, %s, %s,"
                " 'dfxswiss/agent', 7, 'develop', %s, %s, %s, '{README.md}', '{README.md}', 1, 'refused',"
                " 'base_refused', %s, %s, %s)",
                (
                    *(new_id(), org, core_pull, new_id(), "b" * 40, "c" * 40, "d" * 40),
                    *(now, now + timedelta(minutes=30), now),
                ),
            ),
            (
                # a refused start of checks, every column filled (migrations 20261223180000_ci_start and
                # 20261228231658_ci_start_rerun)
                "INSERT INTO hub.ci_start (id, org_id, wg_id, repo, number, head_sha, checks, actor_id, state, reason,"
                " created_at, ended_at, device_id, rerun) VALUES (%s, %s, %s, 'dfxswiss/agent', 7, %s, ARRAY['e2e'],"
                " %s, 'refused', 'unknown_check', %s, %s, %s, true)",
                (new_id(), org, wg, "a" * 40, writer.id, now, now, new_id()),
            ),
            (
                # an admin's start past the review rule that a controller does not serve
                # (20261230054312_ci_start_past_review)
                "INSERT INTO hub.ci_start (id, org_id, wg_id, repo, number, head_sha, checks, actor_id, state,"
                " created_at, past_review, unserved_by, by_admin, waiting)"
                " VALUES (%s, %s, %s, 'example-org/outside', 7, %s, ARRAY['e2e'], %s, 'open', %s,"
                " true, %s, true, 'head_not_synced')",
                (new_id(), org, wg, "b" * 40, writer.id, now, new_id()),
            ),
            (
                # an unsettled re-run of a workflow, every column filled (migration 20261226100904_workflow_run_request)
                "INSERT INTO hub.workflow_run_request (id, org_id, repo, action, workflow, branch, number, head_sha,"
                " heavy, run_id, run_attempt, failed_only, actor_id, agent_id, idempotency_key, state, reason,"
                " created_at, claimed_at, ended_at, lead_agent, lead_name) VALUES (%s, %s, 'dfxswiss/agent', 'rerun',"
                " 'platform-web.yml', 'develop', 7, %s, true, 5, 1, true, %s, %s, 'rerun-0001', 'unsettled',"
                " 'no_outcome', %s, %s, %s, %s, 'orchestrator')",
                (new_id(), org, "a" * 40, writer.id, new_id(), now, now, now, new_id()),
            ),
            (
                # the hub's own re-run for a cause of a red branch (ADR-4983)
                "INSERT INTO hub.workflow_run_request (id, org_id, repo, action, workflow, branch, head_sha, heavy,"
                " run_id, run_attempt, failed_only, red_cause_id, idempotency_key, state, reason, created_at, ended_at)"
                " VALUES (%s, %s, 'dfxswiss/agent', 'rerun', 'light.yaml', 'develop', %s, false, 9, 1, true, %s,"
                " 'red-00000001', 'refused', 'run_changed', %s, %s)",
                (new_id(), org, "b" * 40, red_cause, now, now),
            ),
            (
                # an unsettled re-run outside the list, every column filled (20261228190500_workflow_run_outside)
                "INSERT INTO hub.workflow_run_outside (id, org_id, repo, workflow, branch, head_sha, run_id,"
                " run_attempt, failed_only, actor_id, agent_id, idempotency_key, state, reason, created_at,"
                " claimed_at, ended_at) VALUES (%s, %s, 'dfxswiss/example', 'release.yaml', 'develop', %s, 6, 1, true,"
                " %s, %s, 'outside-0001', 'unsettled', 'no_outcome', %s, %s, %s)",
                (new_id(), org, "a" * 40, writer.id, new_id(), now, now, now),
            ),
            (
                # the pinned answer of a session's github.merge (ADR-1905, 20261221135740_merge_operation)
                "INSERT INTO hub.merge_operation (operation_id, wg_id, task_id, actor_id, repo, number, head_sha,"
                " epoch, tag, answer, at) VALUES (%s, %s, %s, %s, 'dfxswiss/agent', 7, %s, 1, %s, %s::jsonb, %s)",
                (new_id(), wg, new_id(), writer.id, "a" * 40, "A" * 43, '{"error": "not_found"}', now),
            ),
            (
                # a case of the moved-target check, as the guest's report stored it (ADR-1316 P9b), with the `seq` of
                # the turn's end the table's check asks of a `found` row
                "INSERT INTO hub.moved_target_event (id, case_id, org_id, wg_id, task_id, session_id, event, rule,"
                " turn_at, turn_seq, at) SELECT c, c, %s, %s, %s, %s, 'found', 1, %s, 1, %s"
                " FROM (SELECT %s::uuid AS c) k",
                (org, wg, new_id(), new_id(), now, now, new_id()),
            ),
            (
                # a case of the early-stop check, as the guest's report stored it (#2194), with the kind of the early
                # stop, the `seq` of the turn's end and the reporting device the table's check asks of a `found` row,
                # and the runner's number of the reported turn (#2310)
                "INSERT INTO hub.early_stop_event (id, case_id, org_id, wg_id, task_id, session_id, event, rule, cause,"
                " turn_at, turn_seq, device_id, at, turn) SELECT c, c, %s, %s, %s, %s, 'found', 1, 'question', %s, 1,"
                " %s, %s, 4 FROM (SELECT %s::uuid AS c) k",
                (org, wg, new_id(), new_id(), now, new_id(), now, new_id()),
            ),
            (
                # a planned continuation after a refusal of the model provider (ADR-4686), its own wake
                "INSERT INTO hub.model_wake (id, wake_id, org_id, wg_id, task_id, session_id, stop_seq, event, reason,"
                " attempt, first_at, due_at, at) SELECT w, w, %s, %s, %s, %s, 4, 'planned', 'model_rate_limit', 1, %s,"
                " %s, %s FROM (SELECT %s::uuid AS w) k",
                (org, wg, new_id(), new_id(), now, now, now, new_id()),
            ),
            (
                # the merge freeze of the organization (ADR-1660 section 6)
                "INSERT INTO hub.merge_freeze (org_id, frozen, set_by, set_at) VALUES (%s, true, %s, %s)",
                (org, writer.id, now),
            ),
            (
                # an ended merge manager, every column filled (ADR-1660 amendment of 2026-12-18)
                "INSERT INTO hub.merge_manager (id, org_id, person_id, set_by, set_at, ended_by, ended_at)"
                " VALUES (%s, %s, %s, %s, %s, %s, %s)",
                (new_id(), org, writer.id, writer.id, now, writer.id, now),
            ),
            (
                # a void release request of DFXswiss/agent with its approval and the facts of its pull request
                # (ADR-1821, migration 20261219170459_release_approvals)
                "INSERT INTO hub.release_request (id, request_id, org_id, wg_id, number, base, head, tree, target, seq,"
                " text, proposal_sig, issued, not_after, state, reason, created_by, created_at, updated_at) VALUES (%s,"
                " repeat('a', 64), %s, %s, 1830, repeat('b', 40), repeat('c', 40), repeat('d', 40), %s, 1, 'text',"
                " 'sig', %s, %s, 'void', 'stale_head', %s, %s, %s)",
                (release_id, org, wg, new_id(), now, now + timedelta(hours=1), writer.id, now, now),
            ),
            (
                "INSERT INTO hub.release_approval (id, release_id, org_id, wg_id, person_id, credential_id,"
                " fingerprint, signature, at) VALUES (%s, %s, %s, %s, %s, '\\x01'::bytea,"
                " 'SHA256:' || repeat('A', 43), 'sig', %s)",
                (approval_id, release_id, org, wg, writer.id, now),
            ),
            (
                # the exception of that approval for one red check and what the release brings (ADR-1821 section 12,
                # migration 20261224111936_release_page)
                "INSERT INTO hub.release_exception (id, approval_id, release_id, org_id, wg_id, person_id, number,"
                " head, checks, role, rules_read_at, at) VALUES (%s, %s, %s, %s, %s, %s, 1830, repeat('c', 40),"
                ' \'[{"name": "unit", "state": "failed"}]\'::jsonb, \'admin\', %s, %s)',
                (new_id(), approval_id, release_id, org, wg, writer.id, now, now),
            ),
            (
                "INSERT INTO hub.release_overview (org_id, number, head_sha, base_sha, contained, contained_total,"
                " migrations, switches, read_at, read_error, error_at, required, rules_read_at, rules_error,"
                " rules_error_at) VALUES (%s, 1830, repeat('c', 40), repeat('b', 40),"
                ' ARRAY[1829], 1, \'{"hub": ["20261224111936_release_page"], "runner": []}\'::jsonb,'
                " ARRAY['merge_requests'], %s, 'moved', %s, ARRAY['static'], %s, 'forbidden', %s)",
                (org, now, now, now, now),
            ),
            (
                # the GitHub approval a release approval ordered (ADR-1821 section 7)
                "INSERT INTO hub.release_review (release_id, org_id, wg_id, request_id, merge_request_id, person_id,"
                " device_id, outcome, outcome_at, written_at, created_at) VALUES (%s, %s, %s, %s, %s, %s, %s,"
                " 'given', %s, %s, %s)",
                (release_id, org, wg, new_id(), new_id(), writer.id, new_id(), now, now, now),
            ),
            (
                # the merge of that release through the person's own account, a condition passed over (ADR-3726,
                # migration 20261228123000_person_acts)
                "INSERT INTO hub.person_act (id, request_id, org_id, person_id, account_id, act, repo, number, base,"
                " head_sha, method, node_id, passed_over, role, role_read_at, release_id, created_at, written_at,"
                " outcome, outcome_at) VALUES (%s, %s, %s, %s, 101, 'merge', 'dfxswiss/agent', 1830, 'main',"
                " repeat('c', 40), 'merge', 'PR_kwDOAAAAAA', ARRAY['failed: unit'], 'admin', %s, %s, %s, %s, 'done',"
                " %s)",
                (new_id(), new_id(), org, writer.id, now, release_id, now, now, now),
            ),
            (
                # a re-run and a start of a workflow, which name no pull request
                "INSERT INTO hub.person_act (id, request_id, org_id, person_id, account_id, act, repo, run_id,"
                " workflow, branch, passed_over, role, role_read_at, created_at) VALUES"
                " (%s, %s, %s, %s, 101, 'rerun', 'dfxswiss/agent', 9001, NULL, NULL, '{}', 'write', %s, %s),"
                " (%s, %s, %s, %s, 101, 'dispatch', 'dfxswiss/agent', NULL, 'test.yml', 'develop', '{}', 'write', %s,"
                " %s)",
                (*(new_id(), new_id(), org, writer.id, now, now), *(new_id(), new_id(), org, writer.id, now, now)),
            ),
            (
                # a pull request the writer named in a repository the hub does not keep, every column filled, and one
                # that waits for its first read (migration 20261228191500_person_acts_any_repository)
                "INSERT INTO hub.person_pull (person_id, org_id, repo, number, asked_at, read_at, outcome, account_id,"
                " role, state, draft, base, head, head_sha, node_id, conflict, word, author_id, waiting, stale, frozen,"
                " methods, method, acts, ruled, working_base) VALUES"
                " (%s, %s, 'dfxswiss/example', 172, %s, %s, 'read', 101, 'admin', 'open', true, 'develop',"
                " 'feature/example', repeat('c', 40), 'PR_kwDOAAAAAA', false, 'draft', 101, false, false, false,"
                " ARRAY['merge', 'squash'], 'squash', '[]', ARRAY['merge'], 'main')",
                (writer.id, org, now, now),
            ),
            (
                "INSERT INTO hub.person_pull (person_id, org_id, repo, number, asked_at) VALUES"
                " (%s, %s, 'dfxswiss/example', 173, %s)",
                (writer.id, org, now),
            ),
            (
                # a re-run of the failed jobs alone
                "INSERT INTO hub.person_act (id, request_id, org_id, person_id, account_id, act, repo, run_id,"
                " failed_only, passed_over, role, role_read_at, created_at) VALUES"
                " (%s, %s, %s, %s, 101, 'rerun', 'dfxswiss/agent', 9002, true, '{}', 'write', %s, %s)",
                (new_id(), new_id(), org, writer.id, now, now),
            ),
            (
                # `proven_account` is always null (migration 20261228231500_person_proof_record)
                "INSERT INTO hub.github_account (user_id, account_id, named_at, confirmed_at, proof_account,"
                " proof_record, proof_sig) VALUES (%s, 101, %s, %s, 101, %s, %s)",
                (writer.id, now, now, new_id(), bytes(64)),
            ),
            (
                "INSERT INTO hub.github_right (repo_id, account_id, org_id, role, read_at) SELECT id, 101, org_id,"
                " 'admin', %s FROM hub.core_repo WHERE org_id = %s ORDER BY id LIMIT 1",
                (now, org),
            ),
            (
                # an approval given again with the same key
                "INSERT INTO hub.release_approval_again (id, release_id, org_id, wg_id, person_id, credential_id,"
                " fingerprint, signature, at) VALUES (%s, %s, %s, %s, %s, '\\x01'::bytea,"
                " 'SHA256:' || repeat('A', 43), 'again', %s)",
                (new_id(), release_id, org, wg, writer.id, now),
            ),
            (
                # the gesture of one approval: its key and its ECDSA value `r` (20261230080000_release_gesture)
                "INSERT INTO hub.release_gesture (fingerprint, gesture, approval_id, org_id, wg_id, at) VALUES"
                " ('SHA256:' || repeat('A', 43), decode(repeat('01', 32), 'hex'), %s, %s, %s, %s)",
                (new_id(), org, wg, now),
            ),
            (
                "INSERT INTO hub.release_fact (org_id, number, head_sha, main_sha, merge_sha, parent_base, parent_head,"
                " tree, approved_by, approved_no_access, read_at, read_error, error_at) VALUES (%s, 1830,"
                " repeat('c', 40), repeat('b', 40), repeat('e', 40), repeat('b', 40), repeat('c', 40),"
                " repeat('d', 40), '{101}', '{102}', %s, 'http_502', %s)",
                (org, now, now),
            ),
            (
                # a failed canary of that request, every column filled that its state allows (ADR-1821 section 13):
                # `head_sha` belongs to a passed one alone
                "INSERT INTO hub.release_canary (task_id, release_id, org_id, wg_id, person_id, state, reason,"
                " device_id, commit_sha, bound_at, base_sha, seen_sha, seen_parents, seen_signature, read_at,"
                " read_error, error_at, stopped_at, created_at, updated_at) VALUES (%s, %s, %s, %s, %s, 'failed',"
                " 'no_commit', %s, repeat('e', 40), %s, repeat('f', 40), repeat('f', 40), ARRAY[repeat('d', 40)],"
                " 'VALID', %s, 'http_502', %s, %s, %s, %s)",
                (new_id(), release_id, org, wg, writer.id, new_id(), now, now, now, now, now, now),
            ),
            (
                # a security review of a release a person started and another replaced, every column filled that its
                # state allows: the count of findings and the record belong to a finished one alone
                "INSERT INTO hub.release_review_run (task_id, org_id, wg_id, repo_id, number, type, base, base_sha,"
                " head_sha, from_sha, builds_on, person_id, state, reason, created_at, updated_at) VALUES (%s, %s, %s,"
                " %s, 7, 'security_review', 'main', repeat('a', 40), repeat('b', 40), repeat('c', 40), %s, %s, 'ended',"
                " 'session_idle', %s, %s)",
                (new_id(), org, wg, core_repo, new_id(), writer.id, now, now),
            ),
            (
                # a done update of a runner device in the rollout of that request (ADR-1821 section 14): `reason`
                # belongs to a failed one alone
                "INSERT INTO hub.release_update (release_id, device_id, org_id, wg_id, commit_sha, state, exit_status,"
                " runner_sha, ordered_at, updated_at) VALUES (%s, %s, %s, %s, repeat('e', 40), 'done', 0,"
                " repeat('e', 40), %s, %s)",
                (release_id, new_id(), org, wg, now, now),
            ),
            (
                # the merge constraints the hub keeps of the workgroup, every column filled (ADR-1316 D-7)
                "INSERT INTO hub.wg_merge_constraints (wg_id, org_id, scope_seq, event_id, passed_verdicts,"
                " verdict_profile, checks_green, github_approvals, separate_duties, protected_branches,"
                " published_kind, published_by, published_at) VALUES (%s, %s, 3, %s, 1, 'review', true, 1, true,"
                " ARRAY['main'], 'user', %s, %s)",
                (wg, org, new_id(), writer.id, now),
            ),
            (
                # the organization's role models and preselected handling (ADR-1012 section 4)
                "INSERT INTO hub.org_task_handling (org_id, orchestrator_model, executor_model, session_model,"
                " default_handling, default_modes, set_by, set_at) VALUES (%s, 'claude-fable-5-2', 'claude-opus-5-5',"
                " 'claude-opus-5-5', 'orchestrator', ARRAY['coordinator'], %s, %s)",
                (org, writer.id, now),
            ),
            (
                # a core pull request an admin released to merge after Review 1 (ADR-1153, amendment of 2026-12-30)
                "INSERT INTO hub.core_pull_merge_release (repo_id, number, org_id, released, set_by, set_at,"
                " pull_node_id) VALUES (%s, 1, %s, true, %s, %s, 'PR_1')",
                (core_repo, org, writer.id, now),
            ),
            (
                # the same of the task, taken back since
                "INSERT INTO hub.task_merge_release (task_id, org_id, released, set_by, set_at)"
                " VALUES (%s, %s, false, %s, %s)",
                (self.task, org, writer.id, now),
            ),
            (
                # a person whose finished pull requests the hub merged at once until the setting ended (ADR-695,
                # addendum of 2026-12-28)
                "INSERT INTO hub.org_merge_owner (org_id, person_id, set_by, set_at, ended_at)"
                " VALUES (%s, %s, %s, %s, %s)",
                (org, writer.id, writer.id, now, now),
            ),
            (
                # a push that moved a branch of the core repository, with its boundary commits (ADR-695, addendum of
                # 2026-12-29): every column filled that a move allows, `created` belongs to a new branch alone
                "INSERT INTO hub.core_head_write (operation_id, org_id, task_id, repo_id, branch, head_sha, before_sha,"
                " created, boundaries, at) VALUES (%s, %s, %s, %s, 'work', repeat('b', 40), repeat('a', 40), false,"
                " ARRAY[repeat('c', 40)], %s)",
                (new_id(), org, self.task, core_repo, now),
            ),
            (
                # a release of a pull request that changes rules documents, passed on by an agent of a session, every
                # column filled (20261231140500_rules_release, ADR-4767)
                "INSERT INTO hub.rules_release (id, org_id, repo_id, number, head_sha, person_id, account_id,"
                " role_read_at, agent_id, session_id, released_at) VALUES (%s, %s, %s, 7, repeat('b', 40), %s, 101,"
                " %s, %s, %s, %s)",
                (new_id(), org, core_repo, writer.id, now, new_id(), new_id(), now),
            ),
            (
                # the hub's read of the core repository's default branch that began its line (ADR-695, addendum of
                # 2026-12-29), numbered by its sequence, which the restore continues after the highest ID
                "INSERT INTO hub.core_default_head (id, org_id, repo_id, branch, sha, line, read, stamp, checked,"
                " clean, at) SELECT n.id, r.org_id, r.id, 'main', repeat('c', 40), n.id, true, 1798675200, n.id,"
                " true, %s"
                " FROM hub.core_repo r CROSS JOIN (SELECT nextval('hub.core_default_head_id_seq') AS id) n"
                " WHERE r.id = %s",
                (now, core_repo),
            ),
            # the organization's unique name and a former one (ADR-2813)
            (
                "INSERT INTO hub.org_unique_name (name, org_id, set_by, set_at) VALUES (%s, %s, %s, %s),"
                " (%s, %s, %s, %s)",
                ("example-before", org, writer.id, now, "example", org, writer.id, now),
            ),
            (
                "INSERT INTO hub.org_current_name (org_id, unique_name, set_by, set_at) VALUES (%s, %s, %s, %s)",
                (org, "example", writer.id, now),
            ),
            (
                # the organization's list of the open pull request overview (ADR-1516 section 1)
                "INSERT INTO hub.core_pull_overview (org_id, repos, set_by, set_at) VALUES (%s, %s, %s, %s)",
                (org, ["example-org/app", "example-org/docs"], writer.id, now),
            ),
            (
                # when the hub merges the pull requests of a repository into a base (ADR-1153, amendment of 2026-12-26)
                "INSERT INTO hub.core_merge_rule (org_id, repo, base, merge_after, pulls, set_by, set_at)"
                " VALUES (%s, 'example-org/app', 'develop', 'review1', 'admins', %s, %s)",
                (org, writer.id, now),
            ),
            (
                # what the check names of that repository mean (ADR-4679)
                "INSERT INTO hub.core_branch_rule (id, org_id, repo, tests_check, list_branches, carriers,"
                " ignored_checks, set_at) VALUES (%s, %s, 'example-org/app', 'test rows', '{develop}', '{tests}',"
                " '{release}', %s)",
                (new_id(), org, now),
            ),
            (
                # a complete snapshot of that list's open pull requests and its row of one person (ADR-1516 section 8)
                "INSERT INTO hub.core_pull_open_snapshot (id, org_id, slot, at, repos, total, uncounted, complete,"
                " unattributed) VALUES (%s, %s, date_trunc('hour', %s::timestamptz), %s, %s, 3, 0, true, 1)",
                (new_id(), org, now, now, ["example-org/app", "example-org/docs"]),
            ),
            (
                "INSERT INTO hub.core_pull_open_person (snapshot_id, org_id, slot, person_id, wg_id, open)"
                " SELECT s.id, s.org_id, s.slot, %s, %s, 2 FROM hub.core_pull_open_snapshot s WHERE s.org_id = %s",
                (writer.id, wg, org),
            ),
            (
                "INSERT INTO hub.log_query (operation_id, attempt, org_id, wg_id, task_id, session_id, owner_id,"
                " triggered_by, device_id, logql, range_start, range_end, row_limit, direction, outcome, entries,"
                " started_at, finished_at) VALUES (%s, 1, %s, %s, %s, %s, %s, %s, %s, '{app=\"api\"}', %s, %s, 100,"
                " 'backward', 'ok', 3, %s, %s)",
                (
                    operation,
                    org,
                    wg,
                    self.task,
                    self.session,
                    writer.id,
                    writer.id,
                    device.id,
                    now - timedelta(hours=1),
                    now,
                    now,
                    now,
                ),
            ),
            (
                # the laptop bridge (ADR-904 stage S4a): the writer's switch, its release to the workgroup and one
                # answered request of a session (its sealed answer, which only the workgroup's key holders open)
                "INSERT INTO hub.host_bridge (user_id, agent_id, enabled, switched_at, seen_at)"
                " VALUES (%s, %s, true, %s, %s)",
                (writer.id, new_id(), now, now),
            ),
            (
                "INSERT INTO hub.host_release (user_id, wg_id, org_id, enabled, set_at) VALUES (%s, %s, %s, true, %s)",
                (writer.id, wg, org, now),
            ),
            (
                "INSERT INTO hub.host_request (operation_id, attempt, type, org_id, wg_id, task_id, session_id,"
                " device_id, owner_id, state, outcome, sealed, created_at, take_by, finished_at)"
                " VALUES (%s, 1, 'host.exec', %s, %s, %s, %s, %s, %s, 'answered', 'ok', '{\"ct\": \"x\"}', %s, %s, %s)",
                (
                    new_id(),
                    org,
                    wg,
                    self.task,
                    self.session,
                    device.id,
                    writer.id,
                    now,
                    now + timedelta(seconds=30),
                    now,
                ),
            ),
            (
                # an own rights profile of the org (ADR-094)
                "INSERT INTO hub.agent_profile (scope, scope_id, org_id, name, operations, reads, updated_by,"
                " updated_at) VALUES ('org', %s, %s, 'triage', %s, 'task', %s, %s)",
                (org, org, ["github.get_issue"], writer.id, now),
            ),
            (
                "INSERT INTO hub.agent (id, user_id, kem_pub, sig_pub, state, bundle_ct, label_ct, claim_hash,"
                " created_at, expires_at, confirmed_at, claimed_at, last_used_at)"
                " VALUES (%s, %s, %s, %s, 'active', %s, %s, %s, %s, %s, %s, %s, %s)",
                (
                    new_id(),
                    writer.id,
                    secrets.token_bytes(32),
                    secrets.token_bytes(32),
                    secrets.token_bytes(140),
                    secrets.token_bytes(80),
                    secrets.token_bytes(32),
                    now,
                    now + timedelta(minutes=10),
                    now,
                    now,
                    now,
                ),
            ),
            (
                "INSERT INTO hub.credential_notice (device_id, owner_id, kind, changed_at)"
                " VALUES (%s, %s, 'github', %s)",
                (device.id, writer.id, now),
            ),
            (
                # the open mark of a model credential write that left tasks for after its answer (ADR-2431)
                "INSERT INTO hub.model_retry_due (owner_id, written_at, writes, kinds)"
                " VALUES (%s, %s, 1, jsonb_build_object('openai_subscription', %s::timestamptz))",
                (writer.id, now, now),
            ),
            (
                "INSERT INTO hub.device_request (id, user_id, device_id, kind, state, envelope, created_at, expires_at)"
                " VALUES (%s, %s, %s, 'github.connect', 'answered', 'envelope', %s, %s)",
                (request, writer.id, device.id, now, now + timedelta(minutes=15)),
            ),
            (
                "INSERT INTO hub.device_response (request_id, seq, envelope, created_at) VALUES (%s, 1, 'reply', %s)",
                (request, now),
            ),
            # the binding of a login request to its record, outside the request's row (migration
            # 20261224005232_request_binding; no foreign key, so any request of the org's users stands for one here)
            (
                "INSERT INTO hub.request_binding (request_id, credential_id) VALUES (%s, %s)",
                (request, new_id()),
            ),
            # one load measurement of the device (ADR-819 section 3: the append-only history behind its score)
            (
                "INSERT INTO hub.device_load (device_id, measured_at, cpu_use_pct, memory_use_pct, score)"
                " VALUES (%s, %s, 63, 47, 63)",
                (device.id, now),
            ),
            (
                "UPDATE hub.device SET load_score = 63, load_measured_at = %s WHERE id = %s",
                (now, device.id),
            ),
            # a queued start of the minimal VM launcher with its boot data, which no export carries (ML-03, migration
            # 20261222201830_launcher_orders), and the newest report of the device
            (
                "INSERT INTO hub.launcher_order (id, device_id, kind, spec, boot, state, created_at, expires_at)"
                " VALUES (%s, %s, 'start', %s, %s, 'queued', %s, %s)",
                (
                    LAUNCHER_ORDER,
                    device.id,
                    Jsonb({"name": "vm-1", "image": "ubuntu-24.04", "cpus": 1, "memory_mib": 2048}),
                    b"#cloud-config\nenrollment: single-use\n",
                    now,
                    now + timedelta(minutes=10),
                ),
            ),
            (
                "INSERT INTO hub.launcher_report (device_id, received_at, measured_at, version, uptime_s, instances,"
                " images, capacity, health, running) VALUES (%s, %s, %s, '1.0.0', 3600, %s, %s, %s, %s, %s)",
                (
                    device.id,
                    now,
                    now,
                    Jsonb([{"name": "vm-1", "state": "running"}]),
                    Jsonb([{"name": "ubuntu-24.04"}]),
                    Jsonb({"cpus": 8, "memory_mib": 16384}),
                    Jsonb({"ok": True}),
                    Jsonb([]),
                ),
            ),
            # the guest's own link to the hub of a work VM of the device, enrolled and heard once (ML-06, migration
            # 20261223113814_guest_link)
            (
                "INSERT INTO hub.guest_link (id, device_id, vm_kind, vm_id, enroll_hash, enroll_expires_at, public_key,"
                " created_at, enrolled_at, seen_at, seq, heard_at, uptime_s, jobs_running, helper_ok)"
                " VALUES (%s, %s, 'work', 'wvm-0a1b2c3d', %s, %s, %s, %s, %s, %s, 1, %s, 120, 0, true)",
                (
                    GUEST_LINK,
                    device.id,
                    bytes(range(32)),
                    now + timedelta(minutes=5),
                    bytes(range(32, 64)),
                    now,
                    now,
                    now,
                    now,
                ),
            ),
            (
                # a check run creation of the device's CI controller without an answer, sent once more, every column
                # filled (migration 20261231083000_ci_creation)
                "INSERT INTO hub.ci_creation (id, org_id, device_id, repo, head_sha, name, sent_at, attempts,"
                " attempted_at, sent, granted, reason, unproven) VALUES (%s, %s, %s, 'invented-org/core', %s,"
                " 'agent/light', %s, 1, %s, 'queued', 2, 'unproven', ARRAY['queued'])",
                (new_id(), org, device.id, "a" * 40, now, now),
            ),
            (
                "INSERT INTO hub.metric_sample (entity_kind, entity_id, ts, device_id, cpu_ratio, mem_used_bytes,"
                " reachable, state, received_at) VALUES ('device', %s, %s, %s, 0.30000001192092896, 1024, true,"
                " 'active', %s)",
                (device.id, now, device.id, now),
            ),
            (
                # the newest sample of the device, as the outbox handler keeps it (`handlers_metrics.LATEST`)
                "INSERT INTO hub.metric_latest (entity_kind, entity_id, ts, device_id, state)"
                " VALUES ('device', %s, %s, %s, 'active')",
                (device.id, now, device.id),
            ),
            (
                "INSERT INTO hub.metric_rollup (entity_kind, entity_id, ts, device_id, samples, cpu_ratio_avg,"
                " free_vm_slots_avg, reachable, state) VALUES ('device', %s, '2026-11-21T12:00:00Z', %s, 2, 0.25,"
                " 1.5, true, 'active')",
                (device.id, device.id),
            ),
            # its two-hour sums (migration 20261214200254_metric_rollup_2h): `numeric` written as exact digits
            (
                "INSERT INTO hub.metric_rollup_2h (entity_kind, entity_id, ts, device_id, samples, cpu_samples,"
                " cpu_sum, mem_used_samples, mem_used_sum, mem_limit_samples, mem_limit_sum, cpu_seconds,"
                " cpu_core_seconds)"
                " VALUES ('device', %s, '2026-11-21T12:00:00Z', %s, 2, 2, 0.5, 0, NULL, 0, NULL, 30, 7.50)",
                (device.id, device.id),
            ),
            # its averaged CPU and memory per chart step (migration 20261214230136_device_capacity_step)
            (
                "INSERT INTO hub.device_capacity_step (device_id, step, ts, cpu_ratio, mem_used_bytes, mem_limit_bytes)"
                " VALUES (%s, 1800, '2026-11-21T12:00:00Z', 0.25, NULL, 4096.5)",
                (device.id,),
            ),
            # the sums of its load measurements per step of the fleet's charts (migration 20261226213000_fleet_steps)
            (
                "INSERT INTO hub.fleet_device_step (device_id, step, ts, measurements, figures, cpu_use_sum,"
                " memory_use_sum, disk_use_milli_sum, use_milli_sum, cores)"
                " VALUES (%s, 300, '2026-11-21T12:00:00Z', 20, 18, 900, 1200, 7200, 9900, NULL)",
                (device.id,),
            ),
            # a read's first row that waited for its place in the audit chain (ADR-063 section 3 amendment of
            # 2026-12-18): hub-wide; already chained, so no sweeper of the scene appends it while the suite reads
            (
                "INSERT INTO hub.audit_read_wait (at, actor_id, actor_kind, action, result, org_id, target_kind,"
                " target_id, detail, chained_seq) VALUES (%s, %s, 'user', 'read.org', 'ok', %s, 'org', %s, %s, 1)",
                (now, writer.id, org, str(org), Jsonb({})),
            ),
            # the pieces of an upload with their positions (ADR-063 section 1, amendment of 2026-12-25): hub-wide;
            # already written, so no sweeper of the scene writes its row while the suite reads
            (
                "INSERT INTO hub.audit_piece_window (route, object_id, actor_id, actor_kind, org_id, wg_id, opened_at,"
                " last_at, positions, requests, repeated, ended_at, written_at) VALUES ('/v1/workgroups/{wg}"
                "/attachments/{object}/chunks/{index}', %s, %s, 'user', %s, %s, %s, %s, '{[0,3)}', 4, %s, %s, %s)",
                (new_id(), writer.id, org, wg, now, now, Jsonb({"2": 1}), now, now),
            ),
            # the community (ADR-069): hub-wide, one row in every table
            (
                "INSERT INTO hub.community_epoch (epoch, key_check, created_by, created_at) VALUES (1, %s, %s, %s)",
                (secrets.token_bytes(32), writer.id, now),
            ),
            (
                "INSERT INTO hub.community_wrap (epoch, user_id, wrap, sig, created_at) VALUES (1, %s, %s, %s, %s)",
                (writer.id, secrets.token_bytes(80), secrets.token_bytes(64), now),
            ),
            (
                "INSERT INTO hub.community_request (user_id, id, kem_pub, sig, created_at, offered_at, epoch, wrap,"
                " wrapped_by, wrap_sig, wrapped_at) VALUES (%s, %s, %s, %s, %s, %s, 1, %s, %s, %s, %s)",
                (
                    scene.admin.id,
                    new_id(),
                    secrets.token_bytes(32),
                    secrets.token_bytes(64),
                    now,
                    now,
                    secrets.token_bytes(80),
                    writer.id,
                    secrets.token_bytes(64),
                    now,
                ),
            ),
            (
                "INSERT INTO hub.community_reject (wrapper_id, user_id, rejected_at) VALUES (%s, %s, %s)",
                (scene.admin.id, writer.id, now),
            ),
            (
                "INSERT INTO hub.community_member (user_id, joined_at, last_read_seq, muted_at, muted_by)"
                " VALUES (%s, %s, 1, NULL, NULL), (%s, %s, 0, %s, %s)",
                (writer.id, now, scene.admin.id, now, now, writer.id),
            ),
            ("INSERT INTO hub.community_moderator (user_id, granted_at) VALUES (%s, %s)", (writer.id, now)),
            (
                "INSERT INTO hub.community_message (seq, id, author_id, epoch, created_at, ct_bytes, header, ct, sig)"
                " VALUES (1, %s, %s, 1, %s, 48, %s, %s, %s)",
                (
                    new_id(),
                    writer.id,
                    now,
                    Jsonb({"v": 1, "id": "x"}),
                    aead.seal_blob(secrets.token_bytes(32), CANARIES[3].encode(), b"aad"),
                    secrets.token_bytes(64),
                ),
            ),
            (
                "INSERT INTO hub.community_message (seq, id, author_id, epoch, created_at, ct_bytes, deleted_at,"
                " deleted_as, deleted_by) VALUES (2, %s, %s, 1, %s, 48, %s, 'moderator', %s)",
                (new_id(), scene.admin.id, now, now, writer.id),
            ),
            # the platform key (ADR-470): hub-wide, one row in every table
            (
                "INSERT INTO hub.platform_key (epoch, kem, seq, sig, created_at) VALUES (1, %s, 0, %s, %s)",
                (secrets.token_bytes(32), secrets.token_bytes(64), now),
            ),
            (
                "INSERT INTO hub.platform_key_wrap (epoch, device_id, wrap, wrapped_by, sig, created_at)"
                " VALUES (1, %s, %s, NULL, %s, %s)",
                (device.id, secrets.token_bytes(80), secrets.token_bytes(64), now),
            ),
            (
                "INSERT INTO hub.platform_cred_wrap (user_id, cred_epoch, platform_epoch, wrap, wrapped_by, sig,"
                " created_at) VALUES (%s, 1, 1, %s, %s, %s, %s)",
                (writer.id, secrets.token_bytes(80), device.id, secrets.token_bytes(64), now),
            ),
            # a central certificate (ADR-538): hub-wide like the platform key
            (
                "INSERT INTO hub.central_certificate (device_id, seq, sig, created_at) VALUES (%s, 0, %s, %s)",
                (device.id, secrets.token_bytes(64), now),
            ),
            # a secret of the operator sealed to a central executor (ADR-538 section 5): hub-wide ciphertext
            (
                "INSERT INTO hub.central_secret (id, version, device_id, kind, name, created_at, sealed, sig,"
                " stored_at) VALUES (%s, 1, %s, 'operator_subscription', 'pool-a', %s, %s, %s, %s)",
                (new_id(), device.id, now, secrets.token_bytes(96), secrets.token_bytes(64), now),
            ),
            # the address of a central executor's archive channel (ADR-538 section 4b point 3): hub-wide routing
            # metadata like the certificates
            (
                "INSERT INTO hub.central_channel (executor_id, url, reported_at) VALUES (%s, %s, %s)",
                (device.id, "https://archive.example/archive/v1", now),
            ),
            # a root-signed build rule of the image builds (ADR-538 section 4c): hub-wide, in clear
            (
                "INSERT INTO hub.build_rule (id, version, label, removed, rule, created_at, sig, stored_at)"
                " VALUES (%s, 1, 'api-beta', true, NULL, %s, %s, %s)",
                (new_id(), now, secrets.token_bytes(64), now),
            ),
            # a state of a central image build and a read of its rule's branch (ADR-538 section 4c): hub-wide
            (
                "INSERT INTO hub.central_build (id, seq, rule_id, version, label, image, head, state, reason,"
                " executor_id, device_id, placements, retries, size, sha256, at)"
                " VALUES (%s, 1, %s, 1, 'api-beta', 'example-org/api', %s, 'waiting', NULL, NULL, NULL, 0, 0, NULL,"
                " NULL, %s)",
                (new_id(), new_id(), "a" * 40, now),
            ),
            (
                "INSERT INTO hub.central_build_read (rule_id, head, failure, failure_text, at)"
                " VALUES (%s, NULL, 'not_found', 'Branch not found', %s)",
                (new_id(), now),
            ),
            # a published image of the VMs and its build (ADR-2020 D-2020-8, ML-05): hub-wide like the central builds
            (
                "INSERT INTO hub.vm_image_build (id, kind, source_commit, task_id, cpus, timeout_seconds, max_bytes,"
                " state, device_id, executor_id, placements, sha256, size_bytes, created_at, placed_at, ended_at,"
                " ordinal) VALUES (%s, 'golden', %s, %s, 4, 3600, 17179869184, 'published', %s, %s, 1, %s, 4294967296,"
                " %s, %s, %s, 1)",
                (VM_IMAGE_BUILD, "b" * 40, new_id(), device.id, device.id, "c" * 64, now, now, now),
            ),
            (
                "INSERT INTO hub.vm_image (sha256, kind, size_bytes, build_id, source_commit, executor_id, ordinal,"
                " published_at) VALUES (%s, 'golden', 4294967296, %s, %s, %s, 1, %s)",
                ("c" * 64, VM_IMAGE_BUILD, "b" * 40, device.id, now),
            ),
            # the executor the job of the images last verified as a keeper of images (ML-05): hub-wide, derived
            (
                "INSERT INTO hub.vm_image_executor (executor_id, verified_at) VALUES (%s, %s)",
                (device.id, now),
            ),
            # the boot key of the org's session and a grant of the central model relay sealed to it (ADR-538 3a)
            (
                "INSERT INTO hub.relay_key (session_id, device_id, boot_key, reported_at) VALUES (%s, %s, %s, %s)",
                (self.session, device.id, bytes(range(32)), now),
            ),
            (
                "INSERT INTO hub.relay_grant (grant_id, session_id, executor_id, boot_key, sealed, created_at)"
                " VALUES (%s, %s, %s, %s, %s, %s)",
                (new_id(), self.session, device.id, bytes(range(32)), secrets.token_bytes(96), now),
            ),
            # the model access of the placed run above: what it asked for, its VM's key and its grant (ADR-2970)
            (
                "INSERT INTO hub.run_relay_ask (operation_id, session_id, models, max_tokens, created_at)"
                " SELECT p.operation_id, p.session_id, ARRAY['model-a'], 1000, %s FROM hub.run_placement p"
                " WHERE p.session_id = %s",
                (now, self.session),
            ),
            (
                "INSERT INTO hub.run_relay_key (placement_id, session_id, run_key, reported_at)"
                " SELECT p.id, p.session_id, %s, %s FROM hub.run_placement p WHERE p.session_id = %s",
                (bytes(range(32)), now, self.session),
            ),
            (
                "INSERT INTO hub.run_relay_grant (placement_id, grant_id, session_id, executor_id, sealed, created_at)"
                " SELECT p.id, %s, p.session_id, %s, %s, %s FROM hub.run_placement p WHERE p.session_id = %s",
                (new_id(), device.id, secrets.token_bytes(96), now, self.session),
            ),
            # the route of a handed-over operation of the org's session and a request for its re-delivery, metadata
            # of the transfer relay (ADR-538 section 4b)
            (
                "INSERT INTO hub.central_route (operation_id, session_id, device_id, type, executor_id, executor_seq,"
                " routed_at) VALUES (%s, %s, %s, 'github.commit', %s, 2, %s)",
                (new_id(), self.session, device.id, device.id, now),
            ),
            (
                "INSERT INTO hub.central_transfer (operation_id, session_id, step, kind, device_id, executor_id,"
                " boot_key, boot_sig, at) VALUES (%s, %s, 'redeliver', NULL, %s, %s, %s, %s, %s)",
                (new_id(), self.session, device.id, device.id, bytes(range(32)), secrets.token_bytes(64), now),
            ),
            # a pending renewal handed to a central executor (ADR-538 section 6): hub-wide like the certificates
            (
                "INSERT INTO hub.renewal_handover (id, device_id, executor_id, executor_seq, subscription_id, owner_id,"
                " base_version, sealed, sig, created_at, generation, generation_sig)"
                " VALUES (%s, %s, %s, 2, %s, %s, 1, %s, %s, %s, %s, %s)",
                (
                    new_id(),
                    device.id,
                    device.id,
                    new_id(),
                    writer.id,
                    secrets.token_bytes(80),
                    secrets.token_bytes(64),
                    now,
                    secrets.token_hex(32),
                    secrets.token_bytes(64),
                ),
            ),
            # a minted GitHub token handed to a central executor (ADR-538 section 6, step P4): alike
            (
                "INSERT INTO hub.minted_handover (id, device_id, executor_id, executor_seq, owner_id, ref, sealed, sig,"
                " created_at) VALUES (%s, %s, %s, 2, %s, %s, %s, %s, %s)",
                (
                    new_id(),
                    device.id,
                    device.id,
                    writer.id,
                    secrets.token_hex(32),
                    secrets.token_bytes(80),
                    secrets.token_bytes(64),
                    now,
                ),
            ),
            ("UPDATE hub.metric_rollup_cursor SET received_through = %s", (now,)),
            (
                "INSERT INTO hub.usage_counter (session_id, requests, input_tokens, cost_micro_usd, cost_basis,"
                " updated_at) VALUES (%s, 2, 100, 5000, 'provider', %s)",
                (self.session, now),
            ),
            # the memory timeline of a job of the org's session (JOB-TIMELINE)
            (
                "INSERT INTO hub.job_memory (device_id, job_id, run_id, workvm_id, session_id, started_at, ended_at,"
                " interval_ms, step_ms, peak_bytes, oom_kills, samples, received_at) VALUES (%s, 'j-0a1b2c3d4e5f',"
                " 'tr-0a1b2c3d4e5f', 'wvm-0a1b2c3d', %s, %s, %s, 5000, 5000, 4096, 0, %s, %s)",
                (device.id, self.session, now, now, Jsonb([[0, 1024, 8192, 0, 0, 0]]), now),
            ),
            (
                "INSERT INTO hub.usage_model_counter (session_id, model_id, requests, input_tokens, cost_micro_usd)"
                " VALUES (%s, 'claude-opus-5-5', 2, 100, 5000)",
                (self.session,),
            ),
            (
                # the tokens of the session per slot, person and access kind (ADR-896 section 8)
                "INSERT INTO hub.token_usage (slot, session_id, org_id, user_id, access, model_id, requests,"
                " input_tokens, cost_micro_usd) SELECT date_trunc('hour', %s::timestamptz), id, org_id, owner_id,"
                " 'own_key', 'm-1', 2, 100, 5000 FROM hub.session WHERE id = %s",
                (now, self.session),
            ),
            (
                "INSERT INTO hub.metric_total (entity_kind, entity_id, session_id, task_id, samples, measured_seconds,"
                " cpu_seconds, cpu_core_seconds, cpu_peak, mem_seconds, mem_byte_seconds, mem_peak_bytes, first_at,"
                " last_at, net_tx_last) SELECT 'session', id::text, id, task_id, 4, 60, 60, 30.5, 1.5, 60, 61440, 2048,"
                " %s, %s, 4096 FROM hub.session WHERE id = %s",
                (now, now, self.session),
            ),
            # the runner usage of the session (migration 20261215032233_runner_usage): its measured span, and the sums
            # of its two-hour bucket for its person (`numeric` written as exact digits)
            (
                "INSERT INTO hub.runner_usage_entity (entity_kind, entity_id, session_id, owner_id, wg_id, first_at,"
                " last_at) SELECT 'session', id::text, id, owner_id, wg_id, %s, %s FROM hub.session WHERE id = %s",
                (now, now, self.session),
            ),
            (
                "INSERT INTO hub.runner_usage_last (wg_id, day, owner_id, entity_kind, entities)"
                " SELECT wg_id, '2026-11-21', owner_id, 'session', 1 FROM hub.session WHERE id = %s",
                (self.session,),
            ),
            (
                "INSERT INTO hub.runner_usage_day (wg_id, day, owner_id, entity_kind, core_seconds, cpu_seconds)"
                " SELECT wg_id, '2026-11-21', owner_id, 'session', 30.50, 60 FROM hub.session WHERE id = %s",
                (self.session,),
            ),
            (
                "INSERT INTO hub.runner_usage_2h (wg_id, ts, owner_id, entity_kind, core_seconds, cpu_seconds)"
                " SELECT wg_id, '2026-11-21T12:00:00Z', owner_id, 'session', 30.50, 60 FROM hub.session WHERE id = %s",
                (self.session,),
            ),
            (
                # the capacity a VM reserved for the session at the market price of the migration, and the session's
                # egress (ADR-477 section 7)
                "INSERT INTO hub.reservation_counter (session_id, vm_id, vm_kind, resource, price_id, quantity)"
                " VALUES (%s, 'vm-0000abcd', 'session', 'vcpu', 1, 120000), (%s, %s, 'session', 'egress', 4, 4096),"
                " (%s, 'wvm-0000c1c1', 'ci', 'vcpu', 1, 60000)",
                (self.session, self.session, str(self.session), self.session),
            ),
            # the hours of the runner usage and a CI VM the session reserved (migration
            # 20261215132200_runner_usage_hour)
            (
                "INSERT INTO hub.runner_usage_hour (wg_id, ts, owner_id, kind, core_seconds)"
                " SELECT wg_id, '2026-11-21T12:00:00Z', owner_id, 'ci', 12.25 FROM hub.session WHERE id = %s",
                (self.session,),
            ),
            (
                "INSERT INTO hub.runner_usage_hour_kind (wg_id, ts, kind, core_seconds)"
                " SELECT wg_id, '2026-11-21T12:00:00Z', 'ci', 12.25 FROM hub.session WHERE id = %s",
                (self.session,),
            ),
            # the same hour per person (migration 20261222135242_runner_usage_person_hour)
            (
                "INSERT INTO hub.runner_usage_person_hour (wg_id, ts, owner_id, core_seconds)"
                " SELECT wg_id, '2026-11-21T12:00:00Z', owner_id, 12.25 FROM hub.session WHERE id = %s",
                (self.session,),
            ),
            (
                "INSERT INTO hub.runner_usage_person_day (wg_id, day, owner_id, core_seconds)"
                " SELECT wg_id, '2026-11-21', owner_id, 12.25 FROM hub.session WHERE id = %s",
                (self.session,),
            ),
            (
                "INSERT INTO hub.ci_vm (vm_id, session_id, recorded_at) VALUES ('wvm-0000c1c1', %s, %s)",
                (self.session, now),
            ),
            (
                # the test VM of one test.run of the session, by the purpose its runner named (ADR-1836)
                "INSERT INTO hub.test_vm (vm_id, session_id, purpose, device_id, cpus, first_seen_at, recorded_at)"
                " VALUES ('wvm-0000e5e5', %s, 'test_run', %s, 2, %s, %s)",
                (self.session, device.id, now, now),
            ),
            (
                # the computed costs of the session per UTC hour (ADR-1010 section 4)
                "INSERT INTO hub.cost_hour (hour, session_id, task_id, org_id, wg_id, source, model_id, quantity,"
                " value_micro_usd) SELECT to_timestamp(floor(extract(epoch FROM %s::timestamptz) / 3600) * 3600), id,"
                " task_id, org_id, wg_id, 'tokens', 'claude-opus-5-5', 100, 5000 FROM hub.session WHERE id = %s",
                (now, self.session),
            ),
            (
                'INSERT INTO hub.quota_snapshot (owner_id, "window", used_percent, resets_at, fetched_at, device_id,'
                " whole_at, mark, shown_at) VALUES (%s, 'five_hour', 42.5, %s, %s, %s, %s, %s, %s)",
                (writer.id, now + timedelta(hours=5), now, device.id, now, "0" * 64, now),
            ),
            (
                "INSERT INTO hub.quota_unreadable (owner_id, since, device_id, refused_at) VALUES (%s, %s, %s, %s)",
                (writer.id, now, device.id, now),
            ),
            # a further subscription of the writer and its reading (KOR-69, ADR-090)
            (
                "INSERT INTO hub.credential (id, owner_id, kind, version, epoch, header_text, ct, sig, updated_at,"
                " created_at, is_primary) VALUES (%s, %s, 'claude_subscription', 1, 1, '{}', %s, %s, %s, %s, false)",
                (self.subscription, writer.id, secrets.token_bytes(40), secrets.token_bytes(64), now, now),
            ),
            (
                "INSERT INTO hub.subscription_quota (credential_id, owner_id, windows, unreadable, fetched_at,"
                " device_id, whole_at, windows_at, mark, shown_at)"
                " VALUES (%s, %s, %s, false, %s, %s, %s, %s, %s, %s)",
                (
                    self.subscription,
                    writer.id,
                    Jsonb([{"window": "seven_day", "used_percent": 12.0}]),
                    now,
                    device.id,
                    now,
                    Jsonb({"seven_day": now.isoformat()}),
                    "0" * 64,
                    now,
                ),
            ),
            (
                "INSERT INTO hub.subscription_use (credential_id, owner_id, pool, orgs, set_at)"
                " VALUES (%s, %s, false, %s, %s)",
                (self.subscription, writer.id, Jsonb([org]), now),
            ),
            # the account behind it (HOT-39)
            (
                "INSERT INTO hub.subscription_account (credential_id, owner_id, account_ref, seen_at, source)"
                " VALUES (%s, %s, %s, %s, 'measured')",
                (self.subscription, writer.id, "a" * 64, now),
            ),
            # what it needs before it can be measured again (SUB-NEED)
            (
                "INSERT INTO hub.subscription_need (credential_id, owner_id, cause, blocker, since, fetched_at,"
                " device_id) VALUES (%s, %s, 'token_expired', 'human_check', %s, %s, %s)",
                (self.subscription, writer.id, now, now, device.id),
            ),
            # a sample of the course of its readings (SUB-HISTORY, ADR-091 section 3c)
            (
                "INSERT INTO hub.subscription_sample (credential_id, owner_id, bucket, at, reading, state, fable_state)"
                " VALUES (%s, %s, %s, %s, %s, %s, %s)",
                (
                    self.subscription,
                    writer.id,
                    now,
                    now,
                    Jsonb({"unreadable": True, "windows": []}),
                    Jsonb({"usable": True, "binding": None, "release": None}),
                    Jsonb({"usable": True, "binding": None, "release": None}),
                ),
            ),
            # a step of that course (migration 20261224091001_subscription_step)
            (
                "INSERT INTO hub.subscription_step (credential_id, step, ts, owner_id, at, general, fable)"
                " VALUES (%s, 1800, '2026-11-21T12:00:00Z', %s, '2026-11-21T12:10:00Z', 42.5, NULL)",
                (self.subscription, writer.id),
            ),
            # its steps of one length packed, a step without a value between two (20261226203500_subscription_course)
            (
                "INSERT INTO hub.subscription_course (credential_id, step, owner_id, since, at, general, fable)"
                " VALUES (%s, 1800, %s, '2026-11-21T12:00:00Z',"
                " '{2026-11-21T12:10:00Z,NULL,2026-11-21T13:10:00Z}', '{42.5,NULL,40}', '{NULL,NULL,NULL}')",
                (self.subscription, writer.id),
            ),
            # that sample's steps left to the job (migration 20261226092037_subscription_step_gap)
            (
                "INSERT INTO hub.subscription_step_gap (credential_id, bucket) VALUES (%s, %s)",
                (self.subscription, now),
            ),
            # and the figures of its newest sample (migration 20261224221700_subscription_newest)
            (
                "INSERT INTO hub.subscription_newest (credential_id, owner_id, at, starts, general, fable)"
                " VALUES (%s, %s, '2026-11-21T12:10:00Z', '{2026-11-21T12:10:00Z,2026-11-21T14:00:00Z}',"
                " '{42.5,100}', '{NULL,NULL}')",
                (self.subscription, writer.id),
            ),
            # the tokens of a person on it (KOR-75, ADR-103)
            (
                "INSERT INTO hub.subscription_usage (credential_id, owner_id, user_id, org_id, session_id, slot,"
                " requests, input_tokens, output_tokens, cache_read_tokens, cache_write_tokens)"
                " VALUES (%s, %s, %s, %s, %s, %s, 2, 100, 20, 1000, 30)",
                (self.subscription, writer.id, writer.id, org, self.session, now),
            ),
            # a subscription the org owns with its release, and a transfer job of it (ADR-1892)
            (
                "INSERT INTO hub.credential (id, owner_id, kind, version, epoch, header_text, ct, sig, updated_at,"
                " created_at, is_primary, owner_kind)"
                " VALUES (%s, %s, 'claude_subscription', 1, 1, '{}', %s, %s, %s, %s, false, 'org')",
                (self.org_subscription, org, secrets.token_bytes(40), secrets.token_bytes(64), now, now),
            ),
            (
                "INSERT INTO hub.subscription_use (credential_id, owner_id, pool, orgs, set_at)"
                " VALUES (%s, %s, false, %s, %s)"
                " ON CONFLICT (credential_id) DO UPDATE SET pool = EXCLUDED.pool, orgs = EXCLUDED.orgs",
                (self.org_subscription, org, Jsonb([org]), now),
            ),
            (
                "INSERT INTO hub.subscription_transfer (id, org_id, started_by, direction, filter, items, done, failed,"
                " created_at, updated_at) VALUES (%s, %s, %s, 'to_org', 'domain=example.com', 1, 1, 0, %s, %s)",
                (self.transfer, org, writer.id, now, now),
            ),
            (
                "INSERT INTO hub.subscription_transfer_item (transfer_id, credential_id, from_owner, to_owner, state,"
                " updated_at) VALUES (%s, %s, %s, %s, 'done', %s)",
                (self.transfer, self.org_subscription, writer.id, org, now),
            ),
            # its measurement without a reading, with the cause (migration 20261227143500_subscription_failure)
            (
                "INSERT INTO hub.subscription_failure (credential_id, owner_id, cause, failed_at)"
                " VALUES (%s, %s, 'no_device', %s)",
                (self.org_subscription, org, now),
            ),
            # its address sealed for the org's members (ADR-1892 section 6c)
            (
                "INSERT INTO hub.subscription_address (record_id, org_id, epoch, sealed, reason, author_id, written_at)"
                " VALUES (%s, %s, 1, %s, 'written', %s, %s)",
                (self.org_subscription, org, "A" * 496, writer.id, now),
            ),
            # a further mailbox of the writer and its release (KOR-74, ADR-099)
            (
                "INSERT INTO hub.credential (id, owner_id, kind, version, epoch, header_text, ct, sig, updated_at,"
                " created_at, is_primary) VALUES (%s, %s, 'mailbox', 1, 1, '{}', %s, %s, %s, %s, false)",
                (self.mailbox, writer.id, secrets.token_bytes(40), secrets.token_bytes(64), now, now),
            ),
            (
                "INSERT INTO hub.mailbox_use (credential_id, owner_id, wgs, set_at) VALUES (%s, %s, %s, %s)",
                (self.mailbox, writer.id, Jsonb([org]), now),
            ),
            # its writing settings and a send held for the writer's confirmation in the one hold (ADR-904 stage S2a)
            (
                "INSERT INTO hub.mailbox_write (credential_id, owner_id, business, confirm, set_at)"
                " VALUES (%s, %s, false, true, %s)",
                (self.mailbox, writer.id, now),
            ),
            (
                "INSERT INTO hub.vault_send (operation_id, subject, mailbox_id, org_id, wg_id, task_id, session_id,"
                " asked_at, confirm_by, until) VALUES (%s, 'mailbox', %s, %s, %s, %s, %s, %s, %s, %s)",
                (
                    operation,
                    self.mailbox,
                    org,
                    wg,
                    self.task,
                    self.session,
                    now,
                    writer.id,
                    now + timedelta(minutes=15),
                ),
            ),
            # an item of the writer's personal vault collection, released to the default workgroup (ADR-904 S1a)
            (
                "INSERT INTO hub.vault_item (id, scope, scope_id, org_id, kind, version, epoch, header_text, ct, sig,"
                " expires_at, policy_wgs, policy_tasks, policy_tools, policy_set_at, policy_set_by, created_at,"
                " created_by, updated_at, updated_by) VALUES (%s, 'cred', %s, NULL, 'api_key', 1, 1, '{}', %s, %s,"
                " NULL, %s, NULL, %s, %s, %s, %s, %s, %s, %s)",
                (
                    self.vault_item,
                    writer.id,
                    secrets.token_bytes(40),
                    secrets.token_bytes(64),
                    Jsonb([org]),
                    Jsonb(["web_request"]),
                    now,
                    writer.id,
                    now,
                    writer.id,
                    now,
                    writer.id,
                ),
            ),
            # a telegram.send of the org's session the hub held for the writer's confirmation (ADR-904 stage S2b)
            (
                "INSERT INTO hub.vault_send (operation_id, item_id, org_id, wg_id, task_id, session_id, asked_at,"
                " confirm_by, until) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)",
                (
                    operation,
                    self.vault_item,
                    org,
                    wg,
                    self.task,
                    self.session,
                    now,
                    writer.id,
                    now + timedelta(minutes=15),
                ),
            ),
            # the writer's personal rules of a workgroup (ADR-478 section 3)
            (
                "INSERT INTO hub.credential (id, owner_id, kind, version, epoch, header_text, ct, sig, updated_at,"
                " created_at, is_primary) VALUES (%s, %s, 'personal_rules', 1, 1, '{}', %s, %s, %s, %s, false)",
                (self.rules, writer.id, secrets.token_bytes(40), secrets.token_bytes(64), now, now),
            ),
            (
                "INSERT INTO hub.personal_rules_use (credential_id, owner_id, wg_id, set_at) VALUES (%s, %s, %s, %s)",
                (self.rules, writer.id, org, now),
            ),
            # the bot of the writer's hosted orchestrator with its status (the token only in the sealed record)
            (
                "INSERT INTO hub.credential (id, owner_id, kind, version, epoch, header_text, ct, sig, updated_at,"
                " created_at, is_primary) VALUES (%s, %s, 'telegram_bot', 1, 1, '{}', %s, %s, %s, %s, true)",
                (self.bot, writer.id, secrets.token_bytes(40), secrets.token_bytes(64), now, now),
            ),
            (
                # a bot the serving device confirmed: `ok` claims it (`telegram.store.report`)
                "INSERT INTO hub.telegram_bot_use (id, credential_id, owner_id, bot_id, state, refused, blocked,"
                " state_at, device_id, claimed) VALUES (%s, %s, %s, 123456789, 'ok', 2, 1, %s, %s, true)",
                (new_id(), self.bot, writer.id, now, device.id),
            ),
            # the writer's model-access record sealed only to the central executor (ADR-1027): ciphertext only
            (
                "INSERT INTO hub.central_credential (id, owner_id, kind, version, header_text, ct, sig, recipients,"
                " created_at, updated_at) VALUES (%s, %s, 'openai_api_key', 1, '{}', %s, %s, %s, %s, %s)",
                (new_id(), writer.id, secrets.token_bytes(40), secrets.token_bytes(64), [device.id], now, now),
            ),
            # a browser of the writer that gets push notifications (ADR-456)
            (
                "INSERT INTO hub.push_subscription (id, user_id, endpoint, service, p256dh, auth, lang, created_at,"
                " updated_at) VALUES (%s, %s, %s, 'apple', %s, %s, 'de', %s, %s)",
                (
                    new_id(),
                    writer.id,
                    f"https://web.push.apple.com/{new_id()}",
                    b"\x04" + secrets.token_bytes(64),
                    secrets.token_bytes(16),
                    now,
                    now,
                ),
            ),
            # model access with fallback (KOR-50): a limit, a snapshot, an issuer, a key and its waiting cost
            (
                "INSERT INTO hub.quota_limit (owner_id, at, until, readable, device_id, fetched_at)"
                " VALUES (%s, %s, %s, true, %s, %s)",
                (writer.id, now, now + timedelta(hours=2), device.id, now),
            ),
            (
                "INSERT INTO hub.operator_quota (device_id, at, snapshot, received_at) VALUES (%s, %s, %s, %s)",
                (device.id, now, Jsonb([]), now),
            ),
            (
                "INSERT INTO hub.operator_sample (device_id, label, bucket, at, entry)"
                " VALUES (%s, 'seat-a', %s, %s, %s)",
                (device.id, now, now, Jsonb({"label": "seat-a"})),
            ),
            (
                "INSERT INTO hub.operator_step (device_id, label, step, ts, at, read, general, fable)"
                " VALUES (%s, 'seat-a', 300, '2026-11-21T12:00:00Z', '2026-11-21T12:01:00Z', true, 10.0, 0.0)",
                (device.id,),
            ),
            (
                "INSERT INTO hub.operator_course (device_id, label, step, since, at, read, general, fable)"
                " VALUES (%s, 'seat-a', 300, '2026-11-21T12:00:00Z',"
                " '{2026-11-21T12:01:00Z,NULL,2026-11-21T12:11:00Z}', '{true,NULL,false}', '{10,NULL,9.5}',"
                " '{0,NULL,0}')",
                (device.id,),
            ),
            (
                "INSERT INTO hub.operator_step_gap (device_id, label, bucket) VALUES (%s, 'seat-a', %s)",
                (device.id, now),
            ),
            (
                "INSERT INTO hub.operator_newest (device_id, label, read, at, starts, general, fable)"
                " VALUES (%s, 'seat-a', true, '2026-11-21T12:01:00Z', '{2026-11-21T12:01:00Z}', '{10}', '{0}')",
                (device.id,),
            ),
            ("INSERT INTO hub.dfx_issuer (device_id, announced_at) VALUES (%s, %s)", (device.id, now)),
            (
                "INSERT INTO hub.dfx_key (request_id, org_id, device_id, requested_at, issuer_device_id, key_ref,"
                " envelope, issued_at, booked_micro_usd) VALUES (%s, %s, %s, %s, %s, 'dfx-backup1', 'AAAA', %s, 10)",
                (new_id(), org, device.id, now, device.id, now),
            ),
            (
                "INSERT INTO hub.dfx_key_cost (device_id, session_id, org_id, cost_micro_usd) VALUES (%s, %s, %s, 7)",
                (device.id, self.session, org),
            ),
            (
                "INSERT INTO hub.usage_daily (org_id, day, device_id, cost_micro_usd) VALUES (%s, %s, %s, 5000)",
                (org, date(2026, 11, 21), device.id),
            ),
            # billing (KOR-31): a price list, the org's account, its history, a charge, its pending part and its day
            (
                # valid from next year: a restored hub's settle job finds nothing to do, so the copy stays identical
                "INSERT INTO hub.price_list (version, valid_from, document, created_at) VALUES (1, %s, %s, %s)",
                (now + timedelta(days=365), Jsonb(PRICES), now),
            ),
            (
                "INSERT INTO hub.fx_rate (n, day, chf_per_usd_e8, source, set_at, actor, reason)"
                " VALUES (1, %s, 84860000, 'BAZG', %s, 'operator', NULL)",
                (date(2026, 11, 21), now),
            ),
            (
                "INSERT INTO hub.credit_account (org_id, balance_micro_usd, booked_micro_usd, updated_at)"
                " VALUES (%s, 5000000, 5000000, %s)",
                (org, now),
            ),
            (
                "INSERT INTO hub.credit_entry (org_id, n, at, kind, amount_micro_usd, balance_micro_usd, reason, actor)"
                " VALUES (%s, 1, %s, 'start', 5000000, 5000000, NULL, 'hub')",
                (org, now),
            ),
            (
                "INSERT INTO hub.charge (id, org_id, wg_id, task_id, session_id, device_id, origin_seq, kind, at,"
                " amount_micro_usd, price_version, quantity) VALUES (%s, %s, %s, %s, %s, %s, 9, 'runtime', %s, 3000, 1,"
                " %s)",
                (self.charge, org, wg, self.task, self.session, device.id, now, Jsonb({"runtime_ms": 30000})),
            ),
            (
                "INSERT INTO hub.charge_pending (charge_id, org_id, amount_micro_usd) VALUES (%s, %s, 3000)",
                (self.charge, org),
            ),
            (
                "INSERT INTO hub.charge_daily (org_id, day, wg_id, device_id, kind, amount_micro_usd, quantity)"
                " VALUES (%s, %s, %s, %s, 'runtime', 3000, 30000)",
                (org, date(2026, 11, 21), wg, device.id),
            ),
            # referral credit (ADR-1104): the org's relation, its purchased and other credit, a purchase that paid
            # earning deficit, the cover of a charge and a booked day row of what it earned as referrer
            (
                "INSERT INTO hub.referral (org_id, referrer_org_id, invite_id, since, created_at)"
                " VALUES (%s, %s, %s, %s, %s)",
                (org, new_id(), "A" * 21 + "Q", now, now),
            ),
            (
                "INSERT INTO hub.credit_origin (org_id, purchased_micro_usd, other_micro_usd, deficit_micro_usd,"
                " deficit_runtime_micro_usd, entry_n, referral_earned_micro_usd, referral_credited_micro_usd,"
                " referral_day, updated_at) VALUES (%s, 0, 5000000, 0, 0, 1, 1000, 100, %s, %s)",
                (org, date(2026, 11, 21), now),
            ),
            (
                "INSERT INTO hub.referral_paid (org_id, entry_n, earning_micro_usd, at) VALUES (%s, 1, 500, %s)",
                (org, now),
            ),
            (
                "INSERT INTO hub.charge_cover (charge_id, org_id, at, amount_micro_usd, purchased_micro_usd,"
                " other_micro_usd, uncovered_micro_usd) VALUES (%s, %s, %s, 3000, 1000, 2000, 0)",
                (new_id(), org, now),
            ),
            (
                "INSERT INTO hub.referral_earning (org_id, invite_id, day, earning_micro_usd, sources, booked_entry_n,"
                " booked_at, updated_at) VALUES (%s, %s, %s, 1000, 3, 1, %s, %s)",
                (org, "B" * 21 + "Q", date(2026, 11, 20), now, now),
            ),
            # the AI value settings (ADR-1164): a monthly price of a tier and the tier of a subscription
            (
                "INSERT INTO hub.subscription_tier_price (org_id, tier, valid_from, monthly_price_micro_usd, set_by)"
                " VALUES (%s, 'max_20x', %s, 200000000, %s)",
                (org, now, writer.id),
            ),
            (
                "INSERT INTO hub.subscription_tier_assignment (org_id, credential_id, set_at, tier, set_by)"
                " VALUES (%s, %s, %s, 'max_20x', %s)",
                (org, new_id(), now, writer.id),
            ),
            # the consumption per person and a withdrawn prompt (KOR-46)
            (
                "INSERT INTO hub.charge_person_daily (org_id, day, user_id, kind, amount_micro_usd, quantity)"
                " VALUES (%s, %s, %s, 'runtime', 3000, 30000)",
                (org, date(2026, 11, 21), writer.id),
            ),
            (
                "INSERT INTO hub.prompt_withdrawal (event_id, task_id, requested_by, requested_at, withdrawn_at)"
                " VALUES (%s, %s, %s, %s, %s)",
                (new_id(), self.task, writer.id, now, now),
            ),
            (
                "INSERT INTO hub.outbox_receipt (device_id, origin_seq, item_kind, item_sha256, status, received_at)"
                " VALUES (%s, 1, 'event', %s, 'ok', %s)",
                (device.id, hashlib.sha256(b"item").digest(), now),
            ),
            (
                "INSERT INTO hub.context_object (id, org_id, wg_id, task_id, session_id, author_id, state, chunks,"
                " size, epoch, digest, manifest_text, sig, created_at, updated_at, completed_at)"
                " VALUES (%s, %s, %s, %s, %s, %s, 'complete', 1, 40, 1, 'digest', '{}', %s, %s, %s, %s)",
                (context_object, org, wg, self.task, self.session, device.id, bytes(64), now, now, now),
            ),
            (
                "INSERT INTO hub.context_chunk (object_id, chunk_index, ct, sha256) VALUES (%s, 0, %s, %s)",
                (context_object, bytes(40), hashlib.sha256(bytes(40)).digest()),
            ),
            (
                "INSERT INTO hub.context_start_failure (session_id, task_id, object_id, failed_at)"
                " VALUES (%s, %s, %s, %s)",
                (self.session, self.task, context_object, now),
            ),
            (
                "INSERT INTO hub.pr_link (wg_id, epoch, tag, task_id, session_id, created_at)"
                " VALUES (%s, 1, 'tag', %s, %s, %s)",
                (wg, self.task, self.session, now),
            ),
            # the pull request of a tag in the clear and the hub's own read of it (ADR-1316 D-2)
            (
                "INSERT INTO hub.pr_link_pull (wg_id, epoch, tag, org_id, repo, number, source, named_by, named_at,"
                " state, github_at, read_at, tried_at) VALUES (%s, 1, %s, %s, 'example-org/repo', 5, 'device', %s, %s,"
                " 'merged', %s, %s, %s)",
                (wg, "T" * 42 + "Q", org, self.session, now, now, now, now),
            ),
            # its merge state and a conflict notice that waits for a session (ADR-608)
            (
                "INSERT INTO hub.pr_link_watch (wg_id, epoch, tag, state, conflict_key, checked_at, polled_at,"
                " conflict_since, told_key, told_at, told_session_id)"
                " VALUES (%s, 1, 'tag', 'conflict', %s, %s, %s, %s, %s, %s, %s)",
                (wg, "K" * 42 + "Q", now, now, now, "J" * 42 + "Q", now, self.session),
            ),
            (
                "INSERT INTO hub.pr_link_notice (wg_id, epoch, tag, task_id, conflict_key, sealed, created_at)"
                " VALUES (%s, 1, 'tag', %s, %s, %s, %s)",
                (wg, self.task, "K" * 42 + "Q", "sealed", now),
            ),
            # the hub's own outcome of it beside the booked one and the day's count of that kind (ADR-1316 P8)
            (
                "INSERT INTO hub.pr_link_outcome_compare (wg_id, epoch, tag, task_id, kind, covered, left_reason,"
                " hub_outcome, hub_at, booked_outcome, booked_at, booked_seen_at, hub_changed_at, hub_since,"
                " kind_since, changed_at) VALUES (%s, 1, 'tag', %s, 'time', true, NULL, 'merged', %s,"
                " 'merged', %s, %s, %s, %s, %s, %s)",
                (wg, self.task, now, now, now, now, now, now, now),
            ),
            (
                "INSERT INTO hub.pr_link_outcome_compare_day (day, kind, changes) VALUES (%s, 'time', 1)",
                (now.date(),),
            ),
            # the hub's booking of its outcome and the day's count of a device's item for it (ADR-1316 P8)
            (
                "INSERT INTO hub.pr_link_outcome_booking (wg_id, epoch, tag, outcome, outcome_at, booked_at)"
                " VALUES (%s, 1, 'tag', 'merged', %s, %s)",
                (wg, now, now),
            ),
            (
                "INSERT INTO hub.pr_link_outcome_report_day (day, kind, items) VALUES (%s, 'agrees', 1)",
                (now.date(),),
            ),
            # its auto-merge setting and the hub's decision on it (ADR-695)
            (
                "INSERT INTO hub.pr_link_auto_merge (wg_id, epoch, tag, setting, conditions, set_by, set_at)"
                " VALUES (%s, 1, 'tag', 'on', %s, %s, %s)",
                (wg, '{"github_approvals": 1, "checks": ["e2e"], "quiet_minutes": 0}', self.session, now),
            ),
            (
                "INSERT INTO hub.auto_merge_state (wg_id, epoch, tag, state, reason, head_key, facts_key, attempt,"
                " refusals, updated_at) VALUES (%s, 1, 'tag', 'merging', NULL, %s, %s, %s, 1, %s)",
                (wg, "H" * 42 + "A", "F" * 42 + "Q", "01930033-0000-7000-8000-0000000006b0", now),
            ),
            # auto-fix of a pull request of the hub's central state: its setting, an order and its decision row
            # (ADR-1088, migration 20261214082911_pr_auto_fix)
            (
                "INSERT INTO hub.pr_fix_setting (pull_id, org_id, setting, set_by, set_at)"
                " VALUES ('01930033-0000-7000-8000-000000001088', %s, 'off', %s, %s)",
                (org, writer.id, now),
            ),
            (
                "INSERT INTO hub.pr_fix (id, pull_id, org_id, task_id, head_sha, base_sha, base_ref, state, text,"
                " session_id, ordered_at, handed_at) VALUES ('01930033-0000-7000-8000-000000001089',"
                " '01930033-0000-7000-8000-000000001088', %s, %s, %s, %s, 'develop', 'handed', 'fix it', %s, %s, %s)",
                (org, self.task, "1" * 40, "a" * 40, self.session, now, now),
            ),
            (
                "INSERT INTO hub.pr_fix_state (pull_id, org_id, version, decided_at)"
                " VALUES ('01930033-0000-7000-8000-000000001088', %s, 3, %s)",
                (org, now),
            ),
            # who took part in it (ADR-650)
            (
                "INSERT INTO hub.pr_involvement (id, wg_id, epoch, tag, task_id, session_id, role, sealed, at,"
                " created_at) VALUES (%s, %s, 1, %s, %s, %s, 'pushed', %s, %s, %s)",
                (
                    "01930033-0000-7000-8000-0000000006a0",
                    wg,
                    "T" * 42 + "Q",
                    self.task,
                    self.session,
                    "S" * 378 + "Q",
                    now,
                    now,
                ),
            ),
            # the link of that involvement row, set `off`, and the row's task link of the core pull request: the setting
            # row takes that pull request (migration 20261222193551_pr_link_auto_merge_pull), and a restore keeps it
            (
                "INSERT INTO hub.pr_link (wg_id, epoch, tag, task_id, session_id, created_at)"
                " VALUES (%s, 1, %s, %s, %s, %s)",
                (wg, "T" * 42 + "Q", self.task, self.session, now),
            ),
            (
                "INSERT INTO hub.pr_link_auto_merge (wg_id, epoch, tag, setting, conditions, set_by, set_at)"
                " VALUES (%s, 1, %s, 'off', '{}', %s, %s)",
                (wg, "T" * 42 + "Q", self.session, now),
            ),
            (
                "INSERT INTO hub.core_pull_task (id, org_id, repo_id, number, task_id, session_id, operation_id, role,"
                " source, at) VALUES ('01930033-0000-7000-8000-0000000006a0', %s, %s, 7, %s, %s,"
                " '01930033-0000-7000-8000-0000000006a0', 'pushed', 'operation', %s)",
                (org, core_repo, self.task, self.session, now),
            ),
            # an attachment of a prompt (ATT-01, ADR-109)
            (
                "INSERT INTO hub.attachment_object (id, org_id, wg_id, author_id, state, chunks, size, digest,"
                " created_at, updated_at, completed_at)"
                " VALUES (%s, %s, %s, %s, 'complete', 1, 40, 'digest', %s, %s, %s)",
                (attachment_object, org, wg, writer.id, now, now, now),
            ),
            (
                "INSERT INTO hub.attachment_chunk (object_id, chunk_index, ct, sha256) VALUES (%s, 0, %s, %s)",
                (attachment_object, bytes(40), hashlib.sha256(bytes(40)).digest()),
            ),
            (
                "INSERT INTO hub.wg_placement (wg_id, device_id, vm_id, set_by, set_at)"
                " VALUES (%s, %s, 'vm-0000000a', %s, %s)",
                (wg, device.id, writer.id, now),
            ),
            (
                "INSERT INTO hub.wg_vm_policy (wg_id, vm_per_task, set_by, set_at) VALUES (%s, true, %s, %s)",
                (wg, writer.id, now),
            ),
            (
                # the workgroup's default combination and the task's own (ADR-1027); the task may hold its row
                # already when it was created while the feature was on
                "INSERT INTO hub.wg_agent_default (wg_id, org_id, agent_program, provider_family, access_kind,"
                " model_id, set_by, set_at) VALUES (%s, %s, 'codex-app-server', 'openai', 'api_key', NULL, %s, %s)"
                " ON CONFLICT (wg_id) DO NOTHING",
                (wg, org, writer.id, now),
            ),
            (
                "INSERT INTO hub.task_combination (task_id, agent_program, provider_family, access_kind, created_at)"
                " VALUES (%s, 'claude-code', 'claude', 'subscription', %s) ON CONFLICT (task_id) DO NOTHING",
                (self.task, now),
            ),
            (
                # the own combination of a review subagent of the second program (ADR-1882), written once
                "INSERT INTO hub.session_combination (session_id, agent_program, provider_family, access_kind,"
                " model_id, created_at) VALUES (%s, 'codex-app-server', 'openai', 'api_key', 'gpt-5.2-codex', %s)",
                (self.session, now),
            ),
            (
                # a fallback of the task's Review 2 to the base's model (ADR-1882 amendment of 2026-12-23)
                "INSERT INTO hub.review2_fallback (id, task_id, program, preferred, model, reason, created_at)"
                " VALUES (%s, %s, 'codex-app-server', 'gpt-6.3-astra', 'claude-fable-5-2', 'quota', %s)",
                (new_id(), self.task, now),
            ),
            *self._deploy(now),
            (
                "UPDATE hub.task SET placement_device_id = %s, placement_vm_id = 'vm-0000000a' WHERE id = %s",
                (device.id, self.task),
            ),
            (
                "INSERT INTO hub.device_stream (device_id, last_origin_seq) VALUES (%s, 1)"
                " ON CONFLICT (device_id) DO UPDATE SET last_origin_seq = 1",
                (device.id,),
            ),
        ]
        with self.hub.pool.connection() as connection, connection.transaction():
            for statement, params in statements:
                connection.execute(statement, params)

    def _deploy(self, now: datetime) -> list[tuple[str, tuple[object, ...]]]:
        """A deploy target of the workgroup with a proposal of its device and a signature of the writer in its sealed
        mailbox (ADR-849 sections 3 and 4, migration `20261219165955_deploy_mailbox`); the hub opens none of them."""
        scene = self.scene
        writer, wg, org = scene.writer, scene.wg, scene.org
        target = new_id()
        key_blob = b"\x00\x00\x00\x0bssh-ed25519\x00\x00\x00\x20" + secrets.token_bytes(32)
        request = secrets.token_hex(32)
        fingerprint = "SHA256:" + base64.b64encode(hashlib.sha256(key_blob).digest()).decode("ascii").rstrip("=")
        return [
            (
                "INSERT INTO hub.deploy_target (id, org_id, wg_id, device_sig, device_kem, reader_kem, ask, version,"
                " epoch, header_text, ct, sig, created_by, created_at, updated_by, updated_at)"
                " VALUES (%s, %s, %s, %s, %s, %s, %s, 1, 1, 'estate-deploy-header', %s, %s, %s, %s, %s, %s)",
                (
                    target,
                    org,
                    wg,
                    "ssh-ed25519 " + base64.b64encode(key_blob).decode("ascii"),
                    secrets.token_bytes(32),
                    secrets.token_bytes(32),
                    [UUID(str(writer.id))],
                    secrets.token_bytes(64),
                    secrets.token_bytes(64),
                    writer.id,
                    now,
                    writer.id,
                    now,
                ),
            ),
            (
                "INSERT INTO hub.deploy_entry (target_id, seq, id, org_id, wg_id, kind, request, fingerprint,"
                " not_after, deployed, by_user, entry, received_at)"
                " VALUES (%s, 1, %s, %s, %s, 'proposal', %s, NULL, %s, NULL, NULL, '{\"kind\": \"proposal\"}', %s),"
                " (%s, 2, %s, %s, %s, 'signature', %s, %s, NULL, NULL, %s, '{\"kind\": \"signature\"}', %s)",
                (
                    *(target, new_id(), org, wg, request, now + timedelta(hours=1), now),
                    *(target, new_id(), org, wg, request, fingerprint, writer.id, now),
                ),
            ),
            (
                "INSERT INTO hub.deploy_attention (target_id, user_id, org_id, wg_id, request, not_after, since)"
                " VALUES (%s, %s, %s, %s, %s, %s, %s)",
                (target, writer.id, org, wg, request, now + timedelta(hours=1), now),
            ),
        ]

    def _kept(self) -> None:
        """Rule E-66: rows the hub removed or replaced (its archives and its row history), the last contact of the
        devices, the VM start queue of a device the org owns and the UI counters."""
        scene, now = self.scene, self.hub.clock()
        device, org, wg = scene.device, scene.org, scene.wg
        removed_object, removed_attachment = new_id(), new_id()
        other_task = new_id()
        queue = [
            {"kind": "work", "task_id": self.task, "memory_mib": 2048, "cpus": 2, "since": format_time(now)},
            {"kind": "work", "task_id": other_task, "memory_mib": 2048, "cpus": 2, "since": format_time(now)},
            {"kind": "work", "task_id": None, "memory_mib": 2048, "cpus": None, "since": format_time(now)},
        ]
        statements: list[tuple[str, tuple[object, ...]]] = [
            ("UPDATE hub.device SET owner_org = %s WHERE id = %s", (org, device.id)),
            (
                "INSERT INTO hub.device_vm_queue (device_id, ts, counts, entries) VALUES (%s, %s, %s, %s)",
                (device.id, now, Jsonb({"work": 3}), Jsonb(queue)),
            ),
            # the next sample replaces the queue: the old one is kept in row_history
            (
                "UPDATE hub.device_vm_queue SET counts = %s, entries = %s, ts = ts + interval '1 s'",
                (Jsonb({"work": 2}), Jsonb(queue[:2])),
            ),
            (
                "INSERT INTO hub.device_presence (device_id, hub_instance, connected_at, last_heartbeat_at)"
                " VALUES (%s, 'hub-a', %s, %s) ON CONFLICT (device_id) DO NOTHING",
                (device.id, now, now),
            ),
            (
                "INSERT INTO hub.ui_health_daily (day, version, view, reports, blocks, blocked_ms, max_bucket)"
                " VALUES (%s, '0.1.0', 'home', 1, 1, 300, 1)",
                (date(2026, 11, 21),),
            ),
            (
                "INSERT INTO hub.ui_health_slot (day, version, view, slot, reports, blocks, blocked_ms, max_bucket)"
                " VALUES (%s, '0.1.0', 'home', 2, 1, 1, 300, 1)",
                (date(2026, 11, 21),),
            ),
            # a checkpoint, an attachment, a receipt and the monitoring rows the retention took (moved to archives)
            (
                "INSERT INTO hub.context_object (id, org_id, wg_id, task_id, session_id, author_id, state, chunks,"
                " size, created_at, updated_at) VALUES (%s, %s, %s, %s, %s, %s, 'uploading', 1, 40, %s, %s)",
                (removed_object, org, wg, self.task, self.session, device.id, now, now),
            ),
            (
                "INSERT INTO hub.context_chunk (object_id, chunk_index, ct, sha256) VALUES (%s, 0, %s, %s)",
                (removed_object, bytes(40), hashlib.sha256(bytes(40)).digest()),
            ),
            ("DELETE FROM hub.context_object WHERE id = %s", (removed_object,)),
            (
                "INSERT INTO hub.attachment_object (id, org_id, wg_id, author_id, state, chunks, size, created_at,"
                " updated_at) VALUES (%s, %s, %s, %s, 'uploading', 1, 40, %s, %s)",
                (removed_attachment, org, wg, scene.writer.id, now, now),
            ),
            (
                "INSERT INTO hub.attachment_chunk (object_id, chunk_index, ct, sha256) VALUES (%s, 0, %s, %s)",
                (removed_attachment, bytes(40), hashlib.sha256(bytes(40)).digest()),
            ),
            ("DELETE FROM hub.attachment_object WHERE id = %s", (removed_attachment,)),
            (
                "INSERT INTO hub.outbox_receipt (device_id, origin_seq, item_kind, item_sha256, status, received_at)"
                " VALUES (%s, 2, 'event', %s, 'ok', %s)",
                (device.id, hashlib.sha256(b"old").digest(), now),
            ),
            ("DELETE FROM hub.outbox_receipt WHERE origin_seq = 2", ()),
            (
                "INSERT INTO hub.metric_sample (entity_kind, entity_id, ts, device_id, reachable, state, received_at)"
                " VALUES ('device', %s, %s, %s, true, 'active', %s)",
                (device.id, now - timedelta(days=1), device.id, now),
            ),
            ("DELETE FROM hub.metric_sample WHERE ts < %s", (now - timedelta(hours=7),)),
            (
                "INSERT INTO hub.metric_rollup (entity_kind, entity_id, ts, device_id, samples, reachable, state)"
                " VALUES ('device', %s, %s, %s, 1, true, 'active')",
                (device.id, datetime(2026, 8, 13, 12, 0, tzinfo=UTC), device.id),  # a bucket start 100 days back
            ),
            ("DELETE FROM hub.metric_rollup WHERE ts < %s", (now - timedelta(days=90),)),
            # a nonce that left the replay window (deleted without a copy since decision B of 2026-12-14)
            (
                "INSERT INTO hub.request_nonce (key_id, nonce, seen_at) VALUES ('platform-root', 'old-nonce', %s)",
                (now - timedelta(hours=1),),
            ),
            ("DELETE FROM hub.request_nonce WHERE nonce = 'old-nonce'", ()),
            # a ceremony of a user of the org with its secrets (exported without them)
            (
                "INSERT INTO hub.ceremony (id, kind, challenge, user_id, hub_value, created_at, expires_at)"
                " VALUES (%s, 'add_passkey', %s, %s, %s, %s, %s)",
                (new_id(), bytes([7] * 32), scene.writer.id, bytes([9] * 32), now, now + timedelta(seconds=300)),
            ),
            # a notification of the other org for a user of this one, removed: its history belongs to the other org
            (
                "INSERT INTO hub.notification (id, recipient_id, kind, org_id, created_at)"
                " VALUES (%s, %s, 'task.idle', (SELECT id FROM hub.org WHERE id <> %s LIMIT 1), %s)",
                (OTHER_NOTIFICATION, scene.writer.id, org, now),
            ),
            ("DELETE FROM hub.notification WHERE id = %s", (OTHER_NOTIFICATION,)),
            # ceremonies before their user: of an invitation of the org, and a login (no org: the whole hub)
            (
                "INSERT INTO hub.invite (id, scope, kind, org_id, created_at, expires_at)"
                " VALUES ('estate-invite', 'org', 'user', %s, %s, %s)",
                (org, now, now + timedelta(days=1)),
            ),
            (
                "INSERT INTO hub.ceremony (id, kind, challenge, invite_id, created_at, expires_at)"
                " VALUES (%s, 'register', %s, 'estate-invite', %s, %s)",
                (INVITE_CEREMONY, bytes([5] * 32), now, now + timedelta(seconds=300)),
            ),
            (
                "INSERT INTO hub.ceremony (id, kind, challenge, hub_value, created_at, expires_at)"
                " VALUES (%s, 'login', %s, %s, %s, %s)",
                (LOGIN_CEREMONY, bytes([6] * 32), bytes([8] * 32), now, now + timedelta(seconds=300)),
            ),
        ]
        with self.hub.pool.connection() as connection, connection.transaction():
            for statement, params in statements:
                connection.execute(statement, params)
        # since decision B (migration 20261214164822_narrow_archives) a deleted receipt or nonce leaves no copy; the
        # archives keep and export the rows moved there before (production's), written here as they were moved
        self._archived(
            "INSERT INTO hub.outbox_receipt_removed (device_id, origin_seq, item_kind, item_sha256, status,"
            " received_at) VALUES (%s, 2, 'event', %s, 'ok', %s)",
            (device.id, hashlib.sha256(b"old").digest(), now),
        )
        self._archived(
            "INSERT INTO hub.request_nonce_removed (key_id, nonce, seen_at, owner_kind, owner_id)"
            " VALUES ('platform-root', 'old-nonce', %s, 'hub', NULL)",
            (now - timedelta(hours=1),),
        )
        self._nonces()

    def _archived(self, statement: str, params: tuple[Any, ...]) -> None:
        """Write a row into an archive as it was moved there before decision B: the writer may only read an archive,
        so the test's superuser writes it."""
        with self.hub.pool.connection() as connection:
            database = connection.info.dbname
        with psycopg.connect(**{**admin_params(), "dbname": database}, autocommit=True) as admin:
            admin.execute(statement, params)

    def _nonces(self) -> None:
        """Request nonces of the org's device, user and agent and of the other org's (rule E-66: each goes to its
        owner's export; the nonces of the platform root to every export)."""
        scene, now = self.scene, self.hub.clock()
        other = self.other_org
        foreign_device = new_id()
        own_agent = stored_agent(self.hub, UUID(scene.writer.id))
        foreign_agent = stored_agent(self.hub, UUID(scene.stranger.id))
        with self.hub.pool.connection() as connection, connection.transaction():
            connection.execute(
                "INSERT INTO hub.principal (id, kind, created_at) VALUES (%s, 'device', %s)", (foreign_device, now)
            )
            connection.execute(
                "INSERT INTO hub.device (id, kind, kem_pub, sig_pub, owner_org, state, enrolled_at, agent_version, os,"
                " arch, capacity, updated_at, features) SELECT %s, 'org', %s, %s, %s, 'active', %s, '0.1.0', 'macos',"
                " 'arm64', '{}', %s, ARRAY[]::text[]",
                (foreign_device, secrets.token_bytes(32), secrets.token_bytes(32), other, now, now),
            )
            sessions = dict(
                connection.execute(
                    "SELECT user_id::text, min(key_id) FROM hub.browser_session WHERE user_id = ANY(%s::uuid[])"
                    " GROUP BY user_id",
                    ([scene.writer.id, scene.stranger.id],),
                ).fetchall()
            )
        keys = {
            "own": [
                sessions[scene.writer.id],
                own_agent.key_id,
                "device." + UUID(scene.device.id).hex,
                "platform-root",
            ],
            "foreign": [
                sessions[scene.stranger.id],
                foreign_agent.key_id,
                "device." + UUID(foreign_device).hex,
            ],
        }
        for key in [*keys["own"], *keys["foreign"]]:
            assert insert_nonce(self.hub.pool, key, f"estate-{len(key)}-{key[-6:]}", now - timedelta(seconds=1))
        # the other org's session nonce left the window before decision B: it is in the archive, still the other org's
        self._archived(
            "INSERT INTO hub.request_nonce_removed (key_id, nonce, seen_at, owner_kind, owner_id)"
            " SELECT key_id, nonce, seen_at, owner_kind, owner_id FROM hub.request_nonce WHERE key_id = %s",
            (keys["foreign"][0],),
        )
        with self.hub.pool.connection() as connection, connection.transaction():
            connection.execute("DELETE FROM hub.request_nonce WHERE key_id = %s", (keys["foreign"][0],))
        NONCE_KEYS.update(keys)


OTHER_NOTIFICATION = "01930028-0000-7000-8000-0000000000c5"
"""A removed notification of the other org for the writer (rule E-66: its history is the other org's)."""
INVITE_CEREMONY = "01930028-0000-7000-8000-0000000000c6"
"""A ceremony of an invitation of the estate's org, before its user (exported to that org)."""
LOGIN_CEREMONY = "01930028-0000-7000-8000-0000000000c7"
"""A login ceremony (no user, pairing or invitation: it belongs to no org and goes into no export)."""
NONCE_KEYS: dict[str, list[str]] = {}
"""The key IDs of the estate's nonces: `own` (the org's and the hub's) and `foreign` (the other org's)."""


# --- files -----------------------------------------------------------------------------------------------------------


def lines(data: bytes) -> list[Json]:
    """The lines of an export file as JSON objects."""
    return [json.loads(raw) for raw in data.decode("ascii").splitlines()]


def rows_of(data: bytes, table: str) -> list[Json]:
    """The `row` objects of one table."""
    return [item["row"] for item in lines(data)[1:-1] if item["table"] == table]


def resign(data: bytes, hub: HubHarness, change: Callable[[list[Json]], None]) -> bytes:
    """The file after `change` edited its lines (header, rows; not the trailer), with a fresh digest and signature
    of the test hub key: what only the holder of the hub key could produce."""
    items = lines(data)
    body = items[:-1]
    change(body)
    raw = b"".join(line(item) for item in body)
    digest = hashlib.sha256(raw).hexdigest()
    count = len(body) - 1
    signer = hub.config.signer()
    signature = signer.sign(signed_text(str(body[0]["hub_key_id"]), str(body[0]["org_id"]), count, digest))
    return raw + line({"trailer": "agent-hub-export-v1", "rows": count, "sha256": digest, "signature": signature})


def find_row(body: list[Json], table: str, predicate: Callable[[Json], bool] | None = None) -> Json:
    """The `row` of the first line of `table` that matches."""
    for item in body[1:]:
        if item["table"] == table and (predicate is None or predicate(item["row"])):
            return item["row"]  # type: ignore[no-any-return]
    raise LookupError(table)


def b64(raw: bytes) -> str:
    return b64u_encode(raw)


# --- a second database -----------------------------------------------------------------------------------------------


@contextmanager
def fresh_database() -> Iterator[HubDatabase]:
    """Another empty database with its own owner and writer roles (the target of a restore)."""
    params = admin_params()
    suffix = secrets.token_hex(6)
    database = HubDatabase(
        admin_params=params,
        name=f"t_hub_{suffix}",
        owner_role=f"t_hub_owner_{suffix}",
        writer_role=f"t_hub_writer_{suffix}",
        owner_password=secrets.token_hex(32),
        writer_password=secrets.token_hex(32),
        host=str(params["host"]),
        port=int(params.get("port") or 5432),
    )
    try:
        with psycopg.connect(**params, autocommit=True) as admin:
            assert admin.info.server_version >= MIN_SERVER_VERSION
            create_role(admin, database.owner_role, database.owner_password)
            create_role(admin, database.writer_role, database.writer_password)
            admin.execute(
                sql.SQL("CREATE DATABASE {} OWNER {}").format(
                    sql.Identifier(database.name), sql.Identifier(database.owner_role)
                )
            )
        yield database
    finally:
        with psycopg.connect(**params, autocommit=True) as admin:
            drop_database(admin, database.name, (database.writer_role, database.owner_role))


def table_rows(database: HubDatabase, table: str) -> list[tuple[Any, ...]]:
    """Every row of a table, sorted by its text form (superuser connection)."""
    with database.admin() as connection:
        query = sql.SQL("SELECT t::text FROM hub.{} t ORDER BY 1").format(sql.Identifier(table))
        return connection.execute(query).fetchall()


__all__ = ["CANARIES", "Estate", "Jsonb", "b64", "find_row", "fresh_database", "lines", "resign", "rows_of"]
