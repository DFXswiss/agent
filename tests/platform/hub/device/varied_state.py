"""A database whose device state (`GET /v1/device/state`) holds every kind of record its sections once read one by one
(ADR-1191, V1 of `docs/platform/hub-call-inventory.md`): two central executors and a runner device that joined every
organization, a third executor whose certificate no longer holds, and the device of one organization.

`Varied.grow` adds organizations; each brings the same records in the variants that change an answer (`_records`):
profiles of the organization and of the workgroup, notices of an eligible user, of a user without consent whose
credential key is sealed for the platform key, of a stranger and of the organization itself, requests of the same
people and of an admin and a member about the organization's subscription, main sessions asked to be the orchestrator
with and without a pairing, stored VMs chosen by an operator, by a member and by nobody known, a chain of subagents,
subscriptions with the same account and Mac bookings held, free and passed.

`tests/platform/hub/device/test_state_sets.py` compares and counts on it."""

from __future__ import annotations

import json
from typing import Any
from uuid import UUID

import psycopg
from psycopg.types.json import Jsonb

from agent_hub.audit.chain import AuditRow, append_audits
from agent_runner.sync import ws
from tests.platform.hub.central import test_central as central
from tests.platform.hub.credentials.support import Desk as Credentials
from tests.platform.hub.device import test_platform_join as joining
from tests.platform.hub.device.support import Fleet, org_device_scene
from tests.platform.hub.models.test_program_limits_timing import clone
from tests.platform.hub.orgs.support import Actor, OrgDraft, World, new_id
from tests.platform.hub.tasks.support import Desk

Connection = psycopg.Connection[Any]

RUNNER = [*ws.FEATURES]
CENTRAL = [*ws.FEATURES, *ws.CENTRAL_FEATURES, *ws.RELAY_FEATURES]
_CREDENTIAL = (
    "INSERT INTO hub.credential (id, owner_id, kind, version, epoch, header_text, ct, sig, updated_at, created_at,"
    " is_primary, owner_kind) VALUES (%s, %s, 'claude_subscription', 1, 1, '{}', %s, %s, now(), now(), %s, %s)"
    " ON CONFLICT DO NOTHING"
)
_AGENT = (
    "INSERT INTO hub.agent (id, user_id, kem_pub, sig_pub, state, label_ct, claim_hash, bundle_ct, created_at,"
    " expires_at, confirmed_at, claimed_at, revoked_at, session_id, device_id, device_sig, vm_claim, vm_claim_at,"
    " vm_claim_missing_since) VALUES (%(id)s, %(user)s, %(pub)s, %(pub)s, %(state)s, %(ct)s, %(pub)s, %(bundle)s,"
    " %(at)s, %(at)s + interval '1 hour', %(at)s, CASE WHEN %(state)s <> 'confirmed' THEN %(at)s END,"
    " CASE WHEN %(state)s = 'revoked' THEN %(at)s END, %(session)s, %(device)s, %(sig)s, %(claim)s,"
    " CASE WHEN %(claim)s::text IS NOT NULL THEN %(at)s END, CASE WHEN %(claim)s = 'missing' THEN %(at)s END)"
)


class Varied:
    """The devices of the scene and the organizations added so far."""

    def __init__(self, world: World) -> None:
        self.world = world
        self.fleet = Fleet(world)
        self.desk = desk = Desk(org_device_scene(world))
        for device in (desk.scene.device, desk.scene.other_device):
            desk.online(device)
        self.credentials = Credentials.__new__(Credentials)
        self.credentials.world, self.credentials.scene, self.credentials.fleet = self.world, desk.scene, self.fleet
        self.task, self.session = desk.started()
        self.orgs: list[OrgDraft] = []
        self.stranger = self.world.user()
        self.operator = self.world.user()
        self.executor, self.second, self.former = (self._device(CENTRAL) for _ in range(3))
        self.runner = self._device(RUNNER)
        for device in (self.executor, self.second, self.former):
            answer = central.post(self.credentials, central.certificate(self.credentials, device))
            assert answer.json() == {"stored": True}, answer.text
        with self.connection() as connection:
            connection.execute(
                "INSERT INTO hub.platform_role (user_id, role, granted_seq) VALUES (%s, 'operator', 0)",
                (self.operator.id,),
            )
            connection.execute(
                "INSERT INTO hub.platform_key (epoch, kem, seq, sig, created_at) VALUES (1, %s, 0, %s, now())"
                " ON CONFLICT DO NOTHING",
                (bytes(32), bytes(64)),
            )
            connection.execute(  # the third executor is certified, but its platform certification does not hold
                "UPDATE hub.device SET certified_seq = NULL WHERE id = %s", (self.former.id,)
            )
            # one executor holds both platform keys in their newest version, the other one key only in an old version
            for device, kind, versions in (
                (self.executor, "platform_model_key", (1, 2)),
                (self.executor, "platform_management_key", (1,)),
                (self.second, "platform_model_key", (1,)),
            ):
                for version in versions:
                    connection.execute(
                        "INSERT INTO hub.central_secret (id, version, device_id, kind, name, created_at, sealed, sig,"
                        " stored_at) VALUES (%s, %s, %s, %s, 'key', now(), %s, %s, now())",
                        (UUID(int=len(kind)), version, device.id, kind, bytes(48), bytes(64)),
                    )

    def connection(self) -> Any:
        """A connection of the hub's pool in a transaction."""
        return self.desk.hub.pool.connection()

    @property
    def devices(self) -> dict[str, Actor]:
        """The devices whose state is asked, by name."""
        return {
            "central executor": self.executor,
            "second executor": self.second,
            "executor without a certification": self.former,
            "runner device": self.runner,
            "device of one organization": self.desk.scene.device,
        }

    def state(self, device: Actor) -> dict[str, Any]:
        """The device's `GET /v1/device/state`."""
        answer = self.fleet.client(device).get("/v1/device/state")
        assert answer.status_code == 200, answer.text
        found: dict[str, Any] = answer.json()
        return found

    def grow(self, organizations: int) -> None:
        """`organizations` more, each with every kind of record on the first executor and on the runner device."""
        drafts = [self.world.private_org() for _ in range(organizations)]
        for device in (self.executor, self.second, self.runner):
            while found := joining.offered(self.fleet, device):
                for item in found:
                    entry = joining.join_entry(self.world, device, item)
                    answer = joining.post(self.fleet, device, item["org_id"], entry)
                    assert answer.status_code == 200, answer.text
        with self.connection() as connection:
            for draft in drafts:
                number = len(self.orgs)
                self.orgs.append(draft)
                for device in (self.executor, self.runner):
                    self._records(connection, device, draft, number)
                self._shared(connection, draft, number)

    def _device(self, announced: list[str]) -> Actor:
        made, _seq = self.fleet.platform_device()
        self.desk.execute("UPDATE hub.device SET features = %s WHERE id = %s", announced, made.id)
        self.desk.online(made)
        return made

    def _records(self, connection: Connection, device: Actor, draft: OrgDraft, number: int) -> None:
        """What one organization leaves for one device (module docstring)."""
        now, owner, wg = self.desk.hub.clock(), draft.founder.id, draft.default_wg
        absent = self._member(connection, draft)
        for user in (owner, absent, self.stranger.id, draft.id):
            connection.execute(
                "INSERT INTO hub.credential_notice (device_id, owner_id, kind, changed_at)"
                " VALUES (%s, %s, 'claude_subscription', now()) ON CONFLICT DO NOTHING",
                (device.id, user),
            )
        revoked, active = self._senders(connection, owner, now)
        for user, kind, org, sender in (
            (owner, "credential.check", None, owner),
            (owner, "credential.check", None, active),  # the person's agent sent it
            (owner, "credential.check", None, revoked),  # and one revoked since (ADR-4880)
            (absent, "credential.check", None, absent),
            (self.stranger.id, "credential.check", None, self.stranger.id),
            (owner, "claude.login", None, owner),
            (owner, "claude.login", draft.id, owner),  # the organization's admin
            (absent, "claude.login", draft.id, absent),  # a member without the right
            (owner, "vnc.open", self.desk.org, owner),  # an organization the sender is no member of
        ):
            connection.execute(
                "INSERT INTO hub.device_request (id, user_id, device_id, kind, state, envelope, created_at, expires_at,"
                " org_id) VALUES (%s, %s, %s, %s, 'pending', %s, %s, %s + interval '1 hour', %s)",
                (new_id(), user, device.id, kind, json.dumps({"header": {"user": str(sender)}}), now, now, org),
            )
        self._main(connection, device, draft)
        for pairing, claim in ((None, None), ("active", "missing"), ("active", "claimed"), ("revoked", None)):
            _task, session = self._main(connection, device, draft, orchestrator_at="now()")
            if pairing is not None:
                key = UUID(new_id())
                connection.execute(
                    _AGENT,
                    {
                        "id": key, "user": owner, "pub": key.bytes * 2, "state": pairing, "ct": bytes(48), "at": now,
                        "bundle": bytes(48) if pairing != "revoked" else None, "session": session,
                        "device": device.id, "sig": bytes(64), "claim": claim,
                    },
                )  # fmt: skip
        for chosen_by in (self.operator.id, owner, None):
            vm = f"vm-{new_id().replace('-', '')[-8:]}"
            connection.execute(
                "INSERT INTO hub.vm (id, device_id, wg_id, state, golden_version, cpus, memory_mib, disk_gib,"
                " created_at, state_at) VALUES (%s, %s, %s, 'stopped', 'g1', 1, 2048, 15, now(), now())",
                (vm, device.id, wg),
            )
            chosen = {"placement_device_id": f"'{device.id}'", "placement_vm_id": f"'{vm}'"}
            task, _session = self._main(connection, device, draft, task=chosen)
            if chosen_by is not None:
                append_audits(
                    connection,
                    [
                        AuditRow(at=now, actor_kind="user", actor_id=UUID(user), action="task.placement", result="ok",
                                 org_id=UUID(draft.id), wg_id=UUID(wg), task_id=UUID(task),
                                 detail={"device_id": device.id, "vm_id": vm})
                        for user in (self.stranger.id, chosen_by)
                    ],
                )  # fmt: skip
        self._chain(connection, device, draft)

    def _member(self, connection: Connection, draft: OrgDraft) -> str:
        """A member of the organization who did not consent; every second one's credential key is sealed for the
        platform key, so the platform devices of the organization hold it all the same."""
        user = self.world.user().id
        connection.execute(
            "INSERT INTO hub.org_member (org_id, principal_id, kind, role, joined_seq, consented)"
            " VALUES (%s, %s, 'user', 'member', 0, false)",
            (draft.id, user),
        )
        connection.execute(
            "INSERT INTO hub.wg_access (wg_id, user_id, access, granted_seq) VALUES (%s, %s, 'write', 0)",
            (draft.default_wg, user),
        )
        if len(self.orgs) % 2 == 1:
            connection.execute(
                "INSERT INTO hub.platform_cred_wrap (user_id, cred_epoch, platform_epoch, wrap, wrapped_by, sig,"
                " created_at) VALUES (%s, 1, 1, %s, %s, %s, now())",
                (user, bytes(48), user, bytes(64)),
            )
        return user

    def _senders(self, connection: Connection, owner: str, now: Any) -> tuple[UUID, UUID]:
        """A revoked and an active local agent of `owner`, who sign requests of their own."""
        found = []
        for state in ("revoked", "active"):
            key = UUID(new_id())
            connection.execute(
                _AGENT,
                {
                    "id": key, "user": owner, "pub": key.bytes * 2, "state": state, "ct": bytes(48), "at": now,
                    "bundle": bytes(48) if state == "active" else None, "session": None, "device": None, "sig": None,
                    "claim": None,
                },
            )  # fmt: skip
            found.append(key)
        return found[0], found[1]

    def _main(
        self, connection: Connection, device: Actor, draft: OrgDraft, task: dict[str, str] | None = None, **changes: str
    ) -> tuple[str, str]:
        """A task of the organization with one main session on the device, both copied from the scene's."""
        made_task, made = new_id(), new_id()
        scope = {"org_id": f"'{draft.id}'", "wg_id": f"'{draft.default_wg}'", "owner_id": f"'{draft.founder.id}'"}
        clone(connection, "task", self.task, 1, {
            "id": f"'{made_task}'", "number": "NULL", "rank": "NULL", "created_by": scope["owner_id"], **scope,
            **(task or {}),
        })  # fmt: skip
        clone(connection, "session", self.session, 1, {
            "id": f"'{made}'", "task_id": f"'{made_task}'", "device_id": f"'{device.id}'", "vm_id": "NULL",
            "state": "'idle'", **scope, **changes,
        })  # fmt: skip
        return made_task, made

    def _chain(self, connection: Connection, device: Actor, draft: OrgDraft) -> None:
        """A main session and its subagent on another device, whose own subagent runs on `device`."""
        other = self.second
        _task, parent = self._main(connection, other, draft)
        for depth, on in ((1, other), (2, device)):
            made = new_id()
            profile = {"name": f"p{depth}", "operations": ["github.checkout"], "reads": "all"}
            clone(connection, "session", parent, 1, {
                "id": f"'{made}'", "parent_session_id": f"'{parent}'", "agent_path": "'1'" if depth == 1 else "'1.1'",
                "depth": str(depth), "device_id": f"'{on.id}'",
                "agent_profile": f"'{json.dumps(profile)}'",
            })  # fmt: skip
            parent = made

    def _shared(self, connection: Connection, draft: OrgDraft, number: int) -> None:
        """The records of the organization that name no device: profiles, subscriptions and a booked Mac."""
        now, owner, wg = self.desk.hub.clock(), draft.founder.id, draft.default_wg
        for scope, scope_id, name, reads in (
            ("org", draft.id, "own", "all"),
            ("org", draft.id, "development", "all"),
            ("wg", wg, "own", "workgroup"),
            ("wg", wg, "review" if number % 2 else "other", "all"),
        ):
            connection.execute(
                "INSERT INTO hub.agent_profile (scope, scope_id, org_id, name, operations, reads, updated_by,"
                " updated_at) VALUES (%s, %s, %s, %s, %s, %s, %s, now())",
                (scope, scope_id, draft.id, name, ["github.checkout"], reads, owner),
            )
        account = f"{number:064x}"
        for holder, kind, primary in (
            (owner, "user", True),
            (owner, "user", False),
            (draft.id, "org", False),
            (self.stranger.id, "user", True),
            (self.stranger.id, "user", False),
        ):
            record = new_id()
            stored = connection.execute(_CREDENTIAL, (record, holder, bytes(28), bytes(64), primary, kind)).rowcount
            if not stored:
                continue  # the stranger's primary record is there since the first organization
            connection.execute(
                "INSERT INTO hub.subscription_account (credential_id, owner_id, account_ref, seen_at, source)"
                " VALUES (%s, %s, %s, now(), 'upload')",
                (record, holder, account),
            )
            if not primary:
                connection.execute(
                    "INSERT INTO hub.subscription_use (credential_id, owner_id, pool, orgs, set_at)"
                    " VALUES (%s, %s, %s, %s, now())"
                    " ON CONFLICT (credential_id) DO UPDATE SET pool = EXCLUDED.pool, orgs = EXCLUDED.orgs",
                    (record, holder, number % 3 == 2, Jsonb([draft.id])),
                )
        # a held, a free and a passed booking in turn, each of the workgroup's own
        booking, passed = new_id(), number % 3 == 2
        connection.execute(
            "INSERT INTO hub.mac_booking (id, org_id, wg_id, device_id, booked_by, state, minimum_hours, created_at,"
            " started_at, minimum_until, ends_at) VALUES (%(id)s, %(org)s, %(wg)s, %(device)s, %(by)s, 'active', 24,"
            " %(at)s - interval '3 days', %(at)s - interval '3 days', %(at)s - interval '2 days',"
            " %(at)s + make_interval(hours => %(hours)s))",
            {"id": booking, "org": draft.id, "wg": wg, "device": self.runner.id, "by": owner, "at": now,
             "hours": -1 if passed else 24},
        )  # fmt: skip
        if number % 3 != 1:
            connection.execute(
                "INSERT INTO hub.mac_booking_holder (id, booking_id, seq, session_id, task_id, assigned_by,"
                " assigned_at) VALUES (%s, %s, 1, %s, %s, %s, %s)",
                (new_id(), booking, self.session, self.task, owner, now),
            )
