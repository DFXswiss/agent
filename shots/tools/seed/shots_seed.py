"""The seeded data set of the DFX Work proof screenshots: one organization with invented names only, no production data.

It replaces the volume data set of `scripts/hub_test_volume.py` in the device double of the web suite
(`scripts/hub_test_director.py`, started by `director.py` next to this file), so the double serves it under the same
routes: `POST /volume/seed` (once per hub; a repeat answers the finished seed, so the seed is idempotent),
`POST /volume/invite` (an admin invitation the browser user joins with), `POST /volume/joined` (notifications, direct
messages, the platform role `inviter` and the platform fleet) and `POST /volume/subscriptions` (readings and usage of
the user's own subscriptions). It is built the way the volume data set is built - sealed and signed events through
the hub's `append_events`, log entries through `append_batch`, rows without content inserted directly, the attention
record of every task derived by the hub's own `attention.store.refresh` - and sized for screenshots:

- the org "Northwind Labs" with four workgroups and nine people, three org devices (online, limited, offline);
- tasks in all five task states of the design (Waiting for merge, Waiting, Running, No agent, Finished; several
  finished today), one running task with a subagent tree four levels deep and a chat, questions and approvals;
- pull request links (open, merged, closed), core pull requests with stages, the open pull request overview;
- credit history and daily charges, token hours and subscription usage (Credit and usage, Costs, AI subscriptions),
  audit rows, monitors, whiteboard entries, community messages and direct messages.
"""

from __future__ import annotations

import json
import secrets
import sys
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

from psycopg.types.json import Jsonb

from agent_hub.attention import store as attention_store
from agent_hub.audit.chain import AuditRow, append_audits
from agent_hub.community import crypto as community_format
from agent_hub.community import distribution as community_keys
from agent_hub.community import store as community_store
from agent_hub.crypto import context as context_format
from agent_hub.crypto import directmessage as dm_format
from agent_hub.crypto import invite as invite_format
from agent_hub.crypto.encoding import b64u_decode, format_time
from agent_hub.crypto.ids import uuid7
from agent_hub.crypto.keys import Identity
from agent_hub.directmessages import store as dm_store
from agent_hub.orgs.genesis import create_org
from agent_hub.sessions.effects import Effects

V = sys.modules["hub_test_volume"]
Actor, Org, insert_user, insert_org_device = V.Actor, V.Org, V.insert_user, V.insert_org_device
Json = dict[str, Any]

ORG_NAME = "Northwind Labs"
FOUNDER = "Mara Lindqvist"
WORKGROUPS = ("Platform", "Web app", "Payments", "Data")
PEOPLE = (
    ("Jonas Brandt", "admin"),
    ("Lea Moretti", "member"),
    ("Sami Okafor", "member"),
    ("Nora Albrecht", "member"),
    ("Tim Vogt", "member"),
    ("Yuki Tanaka", "member"),
    ("Ines Duarte", "member"),
    ("Felix Hartmann", "member"),
)
ORG_DEVICES = (
    # label, state, CPU use in percent, free VM slots of 8
    ("Studio desk", "online", 34, 5),
    # limited: the hub warns below a tenth of the room (`agent_hub.scheduler.core.Capacity.low`), so no free slot
    ("Build runner", "limited", 94, 0),
    ("Office Mini", "offline", 0, 8),
)
MODELS = ("claude-opus-5-5", "claude-sonnet-5-5", "claude-haiku-5-5")
REPOS = ("northwind/web", "northwind/api", "northwind/payments", "northwind/data-jobs")
WG_REPO = {"Platform": "northwind/api", "Web app": "northwind/web", "Payments": "northwind/payments",
           "Data": "northwind/data-jobs"}  # fmt: skip
SIZES: dict[str, int] = {
    # the sizes the follow-up routes of the base class read (`sizes`, `joined`, `subscriptions`, `fleet`)
    "notifications": 14,
    "direct_messages": 4,
    "fleet_devices": 3,
    "fleet_vms": 24,
    "fleet_orgs": 2,
    "subscriptions": 5,
    "subscription_sessions": 8,
    "subscription_people": 4,
    "founder_subscriptions": 2,
    "subscription_limits": 6,
    "vault_items": 3,
}

# (title, workgroup, person index (-1: the founder), kind, minutes ago, extra)
# kinds: merge, question, approval, working, tree, result, unstarted, failed, done_today, done
TASKS: tuple[tuple[str, str, int, str, int, Json], ...] = (
    ("Refactor the session list into virtual rows", "Web app", 1, "tree", 35, {"urgency": "high"}),
    ("Import December bank statements", "Payments", 2, "working", 12, {}),
    ("Nightly export of task metrics", "Data", 5, "working", 22, {}),
    ("Translate the settings page into German", "Web app", 6, "working", 48, {}),
    ("Fix flaky login test on mobile Safari", "Web app", 1, "working", 64, {"urgency": "high"}),
    ("Upgrade the queue worker to Python 3.13", "Platform", 0, "working", 95, {}),
    ("Build a dashboard for refund rates", "Data", 3, "working", 130, {}),
    ("Check CSP headers on all static routes", "Platform", -1, "working", 7, {"urgency": "urgent"}),
    ("Add passkey sign-in to the checkout", "Web app", 1, "merge", 140, {"repo": "northwind/web", "number": 412}),
    ("Retry failed webhook deliveries with backoff", "Payments", 2, "merge", 300,
     {"repo": "northwind/payments", "number": 87}),
    ("Cache workgroup lists on the start page", "Platform", 0, "merge", 55, {"repo": "northwind/api", "number": 233}),
    ("Move invoice PDFs to the new storage bucket", "Payments", 4, "question", 75,
     {"text": "Should invoices from before 2026 move as well, or only the new ones from January?"}),
    ("Rotate the staging database password", "Platform", 0, "approval", 160,
     {"text": "May I restart the staging API right after the rotation? It is down for about 30 seconds."}),
    ("Pick the chart library for the usage page", "Web app", 6, "question", 210,
     {"text": "Two libraries fit. Do you prefer the smaller bundle or the one with built-in accessibility tables?"}),
    ("Clean up unused feature flags", "Platform", -1, "question", 25,
     {"text": "Eleven flags have been on everywhere for 90 days. Remove all of them in one pull request?"}),
    ("Write the release notes for 4.2", "Platform", -1, "result", 180, {}),
    ("Summarise customer feedback from November", "Data", 3, "result", 420, {}),
    ("Compare two hosting offers for the EU region", "Platform", 0, "result", 900, {}),
    ("Document the deploy checklist", "Platform", 4, "result", 1500, {}),
    ("Audit unused API keys", "Payments", 2, "result", 2600, {}),
    ("Design an empty state for Devices", "Web app", 7, "unstarted", 240, {}),
    ("Plan the January sprint", "Platform", -1, "unstarted", 1300, {}),
    ("Collect requirements for single sign-on", "Web app", 5, "unstarted", 3000, {}),
    ("Migrate legacy cron jobs", "Data", 5, "failed", 360, {}),
    ("Rebuild the search index", "Platform", 4, "failed", 2000, {}),
    ("Fix rounding in the monthly invoice", "Payments", 2, "done_today", 40, {}),
    ("Add dark mode to the email templates", "Web app", 6, "done_today", 90, {}),
    ("Update the privacy page", "Web app", 1, "done_today", 150, {}),
    ("Remove the old onboarding tour", "Web app", 7, "done_today", 200, {}),
    ("Speed up the audit export", "Platform", 0, "done_today", 260, {}),
    ("Tag release 4.1.3", "Platform", -1, "done_today", 330, {}),
    ("Set up the staging monitor", "Platform", 0, "done", 60 * 24 * 2, {}),
    ("Archive the Q3 reports", "Data", 3, "done", 60 * 24 * 3, {}),
    ("Replace the date picker", "Web app", 1, "done", 60 * 24 * 4, {}),
    ("Fix a typo in the welcome mail", "Web app", 7, "done", 60 * 24 * 5, {}),
    ("Add a CSV export to Costs", "Data", 5, "done", 60 * 24 * 6, {}),
)
OLD_DONE = (
    # the oldest tasks of the first workgroup: the follow-up `subscriptions` hangs its usage sessions on them
    "Upgrade Node to version 26", "Set up the hub backups", "Write the incident template", "Add health checks",
    "Rename the API workgroup", "Remove the legacy login page", "Pin the base image", "Introduce the changelog",
)  # fmt: skip
QUESTIONS = {"question": "human.question", "approval": "human.approval"}
COMMUNITY = (
    ("Has anyone tried the new task board on the phone? The swipe between columns is great.", 19),
    ("Reminder: the staging database password rotates on Friday morning.", 15),
    ("We moved the nightly exports to the Data workgroup. Ping me if a report is missing.", 9),
    ("Release 4.1.3 is tagged. Thanks to everyone who reviewed on short notice!", 2),
    ("Quick poll for the retro: keep the Thursday demo or move it to Friday?", 1),
)
DIRECT = (
    "Hi Robin, welcome to Northwind Labs! The Platform workgroup is a good place to start.",
    "I added you to the Web app workgroup as well, the passkey checkout needs a second reviewer.",
    "Could you look at the pull request for the webhook retries before the merge?",
    "Thanks for the quick review. The release notes for 4.2 are on the whiteboard.",
)
WHITEBOARD = (
    ("org", "# Team agreements\n\nReviews within one working day. Releases on Tuesdays and Thursdays."),
    ("workgroup", "# Platform on-call\n\nThis week: Jonas Brandt. Next week: Tim Vogt."),
    ("workgroup", "# Release 4.2\n\n- Passkey checkout\n- Webhook retries\n- Faster audit export"),
)


def now() -> datetime:
    return datetime.now(UTC)


class ShotsSeeder(V.Seeder):  # type: ignore[misc,name-defined]
    """The screenshot data set (module docstring) in place of the volume data set."""

    def __init__(self, director: Any, snapshot: Any = None) -> None:
        super().__init__(director, snapshot)
        self.wgs: dict[str, str] = {}
        self.people: list[Actor] = []
        self.ages: dict[str, datetime] = {}

    # --- helpers ---

    def seal_in(self, org: Org, wg: str, author: Actor, kind: str, body: object, **header: Any) -> Json:
        """`Org.seal` in the scope of workgroup `wg` (the base class seals in the default workgroup)."""
        default, org.wg = org.wg, wg
        try:
            return org.seal(author, kind, body, **header)
        finally:
            org.wg = default

    def person(self, index: int) -> Actor:
        return self.org.founder if index < 0 else self.people[index]

    # --- the data set ---

    def seed(self, counts: dict[str, int]) -> Json:
        founder = Actor(str(uuid7()), "user", Identity.generate())
        org = Org(str(uuid7()), str(uuid7()), founder)
        self.org = org
        org.keys = {("org", org.id, 1): secrets.token_bytes(32), ("wg", org.wg, 1): secrets.token_bytes(32)}
        self.create_org(founder, org)
        self.workgroups(founder, org)
        self.people = self.members_named(founder, org)
        devices = self.org_devices(founder, org)
        tasks = self.curated_tasks(founder, org)
        self.whiteboard(founder, org, tasks)
        self.credit(org)
        # token hours on the closed tasks only: their extra stopped session changes no open task's state
        closed = [task for task, info in tasks if info["kind"] in ("done", "done_today")]
        self.value(org, closed, [member.id for member in self.people], [], self.value_counts())
        self.core_pulls_named(org, tasks[0][0])
        self.pull_overview_named(org, founder)
        self.platform_invites(4)
        self.community_named(founder)
        self.audit_rows(org, founder, tasks, devices)
        self.refresh_all_tasks([task for task, _info in tasks])
        showcase = tasks[0]
        return {
            "org": org.id,
            "wg": org.wg,
            "wgs": self.wgs,
            "founder": founder.id,
            "device": self.device.id if self.device else None,
            "big_task": showcase[0],
            "big_session": showcase[1]["session"],
            "deep_session": showcase[1]["deep"],
            "tasks": {info["title"]: task for task, info in tasks},
            "members": len(self.people),
            "unseedable": {},
            "counts": {**counts, **SIZES},
            "timings": {},
        }

    def value_counts(self) -> dict[str, int]:
        return {"value_tasks": 30, "value_hours": 4, "value_people": 8, "value_subscriptions": 0}

    # --- org, workgroups, people, devices ---

    def genesis(self, founder: Actor, org: Org, name: str, *, private_invite: str | None = None) -> None:
        """The base class's genesis with the names of this data set (a foreign org of the fleet keeps its own)."""
        if name != "Volume":
            return super().genesis(founder, org, name, private_invite=private_invite)
        at = now()
        with self.pool.connection() as connection, connection.transaction():
            insert_user(connection, founder, at)
        genesis = org.add("genesis", founder, subject=founder.id, pub=founder.identity.public(), default_wg=org.wg,
                          private=False)  # fmt: skip
        kem = founder.identity.kem_public()
        wraps = [org.wrap(founder, "org", org.id, founder.id, kem), org.wrap(founder, "wg", org.wg, founder.id, kem)]
        events = [
            org.seal(founder, "org.profile", {"name": ORG_NAME}, scope="org"),
            org.seal(founder, "wg.profile", {"name": WORKGROUPS[0]}, scope="org", wg=org.wg),
            org.seal(founder, "member.profile", {"display_name": FOUNDER}, scope="org", ref=founder.id),
        ]
        with self.pool.connection() as connection, connection.transaction():
            create_org(connection, appender=founder.appender, genesis=genesis, wraps=wraps, events=events,
                       platform_invite_id=None, now=now(), root_key=self.root_key)  # fmt: skip
        self.wgs[WORKGROUPS[0]] = org.wg

    def create_org(self, founder: Actor, org: Org) -> None:
        super().create_org(founder, org)
        assert self.device is not None
        # the platform device of the sessions is online and lightly loaded (the base class keeps it offline)
        self.director.loads[self.device.id] = (28, 40)
        self.director.set_capacity(self.device.id, self.director.capacity(5, 2, 28))
        self.director.set_online(self.device.id, True)
        with self.pool.connection() as connection, connection.transaction():
            connection.execute("UPDATE hub.device SET name_hint = %s WHERE id = %s", ("DFX runner eu-central",
                                                                                     self.device.id))

    def workgroups(self, founder: Actor, org: Org) -> None:
        """The further workgroups (`wg_create`), each with the founder's wrap and its profile."""
        first = len(org.entries)
        wraps, events = [], []
        for name in WORKGROUPS[1:]:
            wg = str(uuid7())
            org.keys[("wg", wg, 1)] = secrets.token_bytes(32)
            org.add("wg_create", founder, wg=wg, epoch=1)
            wraps.append(org.wrap(founder, "wg", wg, founder.id, founder.identity.kem_public()))
            # the platform device of the sessions runs the tasks of every workgroup
            assert self.device is not None
            org.add("device_assign", founder, device=self.device.id, wg=wg,
                    platform_seq=self.director.certified_seq(self.device.id))  # fmt: skip
            wraps.append(org.wrap(founder, "wg", wg, self.device.id, self.device.identity.kem_public()))
            events.append(org.seal(founder, "wg.profile", {"name": name}, scope="org", wg=wg))
            self.wgs[name] = wg
        self.batch(founder, first, wraps=wraps, events=events)

    def members_named(self, founder: Actor, org: Org) -> list[Actor]:
        """The people of `PEOPLE` (invited and accepted, each with its display name) and two open invitations."""
        at = now()
        users = [Actor(str(uuid7()), "user", Identity.generate()) for _ in PEOPLE]
        with self.pool.connection() as connection, connection.transaction():
            for user in users:
                insert_user(connection, user, at)
        expires = format_time(at + timedelta(days=20))
        first = len(org.entries)
        rows: list[tuple[str, str, int, bytes | None]] = []
        found = {}
        for user, (_name, role) in zip(users, PEOPLE, strict=True):
            code = invite_format.invite_secrets(invite_format.generate_code())
            found[user.id] = code
            org.add("invite", founder, invite_id=code.invite_id, pk_inv=code.pk_inv, kind="user", role=role,
                    wgs={}, expires=expires)  # fmt: skip
            rows.append((code.invite_id, "user", len(org.entries) - 1, None))
        for _ in range(2):
            code = invite_format.invite_secrets(invite_format.generate_code())
            org.add("invite", founder, invite_id=code.invite_id, pk_inv=code.pk_inv, kind="user", role="member",
                    wgs={}, expires=expires)  # fmt: skip
            rows.append((code.invite_id, "user", len(org.entries) - 1, None))
        self.batch(founder, first, extra=self.invite_rows(rows, founder))
        for user, (name, _role) in zip(users, PEOPLE, strict=True):
            code = found[user.id]
            first = len(org.entries)
            org.add("accept", user, code.signing, invite_id=code.invite_id, subject=user.id, kind="user",
                    pub=user.identity.public())  # fmt: skip
            event = org.seal(user, "member.profile", {"display_name": name}, scope="org", ref=user.id)
            self.batch(user, first, events=[event])
        return users

    def org_devices(self, founder: Actor, org: Org) -> list[str]:
        """The org devices of `ORG_DEVICES`: accepted into the first workgroup, labelled by the founder, online ones
        beating like a runner (the device double's heartbeat)."""
        at = now()
        devices = [Actor(str(uuid7()), "device", Identity.generate()) for _ in ORG_DEVICES]
        with self.pool.connection() as connection, connection.transaction():
            for device in devices:
                insert_org_device(connection, device, org.id, at)
        expires = format_time(at + timedelta(days=20))
        first = len(org.entries)
        rows = []
        found = {}
        for device in devices:
            code = invite_format.invite_secrets(invite_format.generate_code())
            found[device.id] = code
            org.add("invite", founder, invite_id=code.invite_id, pk_inv=code.pk_inv, kind="device",
                    wgs={org.wg: "device"}, expires=expires)  # fmt: skip
            rows.append((code.invite_id, "device", len(org.entries) - 1, None))
        self.batch(founder, first, extra=self.invite_rows(rows, founder))
        for device in devices:
            code = found[device.id]
            first = len(org.entries)
            org.add("accept", device, code.signing, invite_id=code.invite_id, subject=device.id, kind="device",
                    pub=device.identity.public())  # fmt: skip
            self.batch(device, first)
        labels = [
            org.seal(founder, "device.profile", {"label": label}, scope="org", ref=device.id)
            for device, (label, *_rest) in zip(devices, ORG_DEVICES, strict=True)
        ]
        self.store(founder, labels)
        for device, (_label, state, cpu, free) in zip(devices, ORG_DEVICES, strict=True):
            self.director.identities[device.id] = device.identity
            self.director.set_capacity(device.id, self.director.capacity(free, 1, cpu))
            if state == "offline":
                with self.pool.connection() as connection, connection.transaction():
                    connection.execute(
                        "INSERT INTO hub.device_presence (device_id, hub_instance, connected_at, last_heartbeat_at,"
                        " disconnected_at) VALUES (%s, 'web-test-director', %s, %s, %s)",
                        (device.id, at - timedelta(days=2), at - timedelta(hours=26), at - timedelta(hours=26)),
                    )
                continue
            self.director.loads[device.id] = (cpu, round(100 * (8 - free) / 8))
            self.director.set_online(device.id, True)
        return [device.id for device in devices]

    # --- tasks ---

    def task_row(self, org: Org, wg: str, owner: str, state: str, created: datetime, state_at: datetime,
                 **fields: Any) -> str:  # fmt: skip
        task = str(uuid7(int(created.timestamp() * 1000)))
        closed = state_at if state == "closed" else None
        status = "completed" if state == "closed" else fields.get("status", "inProgress")
        with self.pool.connection() as connection, connection.transaction():
            connection.execute(
                "INSERT INTO hub.task (id, org_id, wg_id, owner_id, state, created_at, state_at, last_activity_at,"
                " closed_at, status, urgency, assignee_id, completed_by, status_at)"
                " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
                (task, org.id, wg, owner, state, created, state_at, state_at, closed, status,
                 fields.get("urgency", "normal"), owner, "user" if closed else None, state_at),
            )  # fmt: skip
            connection.execute(
                "INSERT INTO hub.task_transition (task_id, seq, state, reason, at, by_id) VALUES (%s, 1, %s, NULL, %s,"
                " %s)",
                (task, state, created, owner),
            )
        self.ages[task] = state_at
        assert self.org is not None
        meta = {"title": fields["title"]}
        if fields.get("description"):
            meta["description"] = fields["description"]
        meta_event = self.seal_in(org, wg, self.org.founder, "task.meta", meta, task=task, at=created)
        self.store(self.org.founder, [meta_event])
        return task

    def session_row(self, org: Org, wg: str, task: str, owner: str, state: str, created: datetime, *,
                    parent: str | None = None, depth: int = 0, ended: datetime | None = None,
                    reason: str | None = None, model: str = MODELS[0]) -> str:  # fmt: skip
        assert self.device is not None
        session = str(uuid7(int(created.timestamp() * 1000)))
        with self.pool.connection() as connection, connection.transaction():
            connection.execute(
                "INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, device_id, parent_session_id, depth,"
                " state, state_reason, model_access, model_id, created_at, ready_at, first_working_at, ended_at)"
                " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, 'subscription', %s, %s, %s, %s, %s)",
                (session, task, org.id, wg, owner, self.device.id, parent, depth, state, reason, model, created,
                 created, created, ended),
            )  # fmt: skip
            steps = [("working", created)]
            if state != "working":
                steps.append((state, ended or created + timedelta(minutes=20)))
            connection.execute(
                "INSERT INTO hub.session_transition (session_id, seq, state, reason, at, received_at, reported_by)"
                " SELECT %s, n, s, r, a, a, %s FROM unnest(%s::text[], %s::text[], %s::timestamptz[])"
                " WITH ORDINALITY AS k(s, r, a, n)",
                (session, self.device.id, [step[0] for step in steps],
                 [None] * (len(steps) - 1) + [reason], [step[1] for step in steps]),
            )  # fmt: skip
        return session

    def operation(self, org: Org, wg: str, task: str, session: str, kind: str, params: Json, result: Json,
                  at: datetime) -> str:  # fmt: skip
        """An operation of the session, registered and finished (`succeeded`), with its sealed params and result."""
        assert self.device is not None
        operation = str(uuid7(int(at.timestamp() * 1000)))
        events = [
            self.seal_in(org, wg, self.device, "operation.params",
                         {"operation_id": operation, "type": kind, "params": params}, task=task, session=session,
                         ref=operation),
            self.seal_in(org, wg, self.device, "operation.result",
                         {"operation_id": operation, "status": "succeeded", "result": result}, task=task,
                         session=session, ref=operation),
        ]  # fmt: skip
        stored = self.store(self.device, events)
        with self.pool.connection() as connection, connection.transaction():
            connection.execute(
                "INSERT INTO hub.operation (id, org_id, wg_id, task_id, session_id, device_id, actor_id, type, state,"
                " params_event_id, result_event_id, created_at, decided_at, started_at, finished_at)"
                " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, 'succeeded', %s, %s, %s, %s, %s, %s)",
                (operation, org.id, wg, task, session, self.device.id, self.device.id, kind, stored[0].id,
                 stored[1].id, at, at, at, at),
            )  # fmt: skip
            connection.execute(
                "INSERT INTO hub.operation_transition (operation_id, seq, state, error_code, at, by_id)"
                " SELECT %s, n, s, NULL, %s, %s FROM unnest(%s::text[]) WITH ORDINALITY AS k(s, n)",
                (operation, at, self.device.id, ["received", "accepted", "executing", "succeeded"]),
            )
        return operation

    def chat(self, org: Org, wg: str, task: str, session: str, owner: Actor, title: str, started: datetime,
             rounds: int) -> None:  # fmt: skip
        """A short conversation: the person's prompt, the agent's answers, tool calls and file changes."""
        assert self.device is not None
        prompts = [
            self.seal_in(org, wg, self.org.founder, "prompt", {"text": text, "attachments": []}, task=task,
                         at=started + timedelta(minutes=index * 6))
            for index, text in enumerate((
                f"{title}. Keep the public API as it is and add tests.",
                "Looks good. Please also check the phone layout.",
                "Go ahead and open the pull request as a draft.",
            )[:rounds])
        ]  # fmt: skip
        answers = (
            "I read the current list component and its tests. The list renders every row at once; I will switch it "
            "to a windowed list and keep the keyboard navigation.",
            "The phone layout keeps one column. I adjusted the row height to 56 px so the touch targets stay at 44 px.",
            "The draft pull request is open. Two subagents run the unit tests and the visual checks.",
        )
        events: list[Json] = []
        for index in range(rounds):
            at = started + timedelta(minutes=index * 6 + 1)
            events.append(self.seal_in(org, wg, self.device, "session.tool", {
                "tool_use_id": f"t{index}", "name": "Bash", "input_summary": "npm test -- session-list",
                "input": json.dumps({"command": "npm test -- session-list", "command_lines": 1,
                                     "description": "Run the list tests"}),
                "result_summary": "", "result_lines": 12, "is_error": False, "duration_ms": 8200,
            }, task=task, session=session, at=at))  # fmt: skip
            events.append(self.seal_in(org, wg, self.device, "session.file", {
                "path": f"web/src/ui/sessions/SessionList{'' if index == 0 else 'Row'}.tsx", "op": "edit",
                "sha256": f"{index}" * 64, "size": 4200 + index * 300,
            }, task=task, session=session, at=at + timedelta(seconds=20)))  # fmt: skip
            events.append(self.seal_in(org, wg, self.device, "session.output", {
                "message_id": f"m{index}", "role": "assistant", "turn": index + 1, "text": answers[index],
            }, task=task, session=session, at=at + timedelta(minutes=2)))  # fmt: skip
        self.store(self.device, events)
        # the prompts are the founder's: the people of the data set read the workgroups (inherited) but write none
        self.store(self.org.founder, prompts)

    def curated_tasks(self, founder: Actor, org: Org) -> list[tuple[str, Json]]:
        """Every task of `TASKS` and `OLD_DONE` with its sessions, questions and pull requests (oldest first)."""
        at = now()
        made: list[tuple[str, Json]] = []
        for index, title in enumerate(OLD_DONE):
            created = at - timedelta(days=28 - index)
            owner = self.person(index % len(PEOPLE) - 1)
            task = self.task_row(org, org.wg, owner.id, "closed", created, created + timedelta(hours=5), title=title)
            self.session_row(org, org.wg, task, owner.id, "stopped", created, ended=created + timedelta(hours=4),
                             model=MODELS[index % 3])  # fmt: skip
            made.append((task, {"title": title, "wg": org.wg, "kind": "done"}))
        for title, wg_name, who, kind, ago, extra in sorted(TASKS, key=lambda item: -item[4]):
            wg = self.wgs[wg_name]
            owner = self.person(who)
            moment = at - timedelta(minutes=ago)
            created = moment - timedelta(hours=3 if kind.startswith("done") else 1)
            if kind == "unstarted":
                created = moment
            info: Json = {"title": title, "wg": wg, "kind": kind}
            state = {"working": "working", "tree": "working", "failed": "failed", "done_today": "closed",
                     "done": "closed"}.get(kind, "idle")  # fmt: skip
            description = (
                "The session list renders every row at once and becomes slow above 500 sessions. Render only the "
                "visible rows, keep keyboard navigation and the row height of 56 px on the phone."
                if kind == "tree" else ""
            )  # fmt: skip
            task = self.task_row(org, wg, owner.id, state, created, moment, urgency=extra.get("urgency", "normal"),
                                 status="todo" if kind == "unstarted" else "inProgress", title=title,
                                 description=description)  # fmt: skip
            model = MODELS[len(made) % 3]
            if kind == "unstarted":
                pass
            elif kind in ("working", "tree"):
                main = self.session_row(org, wg, task, owner.id, "working", created, model=model)
                info["session"] = main
                if kind == "tree":
                    self.chat(org, wg, task, main, owner, title, created, 3)
                    info["deep"] = self.tree(org, wg, task, owner.id, main, created)
                    # its own pull request and the operations of its sessions (tabs "Pull requests", "Operations")
                    self.link_pr(org, wg, task, main, "northwind/web", 418, None, moment)
                    for offset, (kind_, params, result) in enumerate((
                        ("github.checkout", {"repo": "northwind/web", "ref": "develop"}, {"commit_sha": "a" * 40}),
                        ("subagent.request", {"purpose": "Run the unit tests"}, {"session_id": main}),
                        ("github.commit", {"repo": "northwind/web", "branch": "virtual-rows"}, {"commit_sha": "b" * 40}),
                        ("github.create_pull_request", {"repo": "northwind/web", "head": "virtual-rows",
                                                        "base": "develop"}, {"number": 418}),
                    )):  # fmt: skip
                        self.operation(org, wg, task, main, kind_, params, result,
                                       created + timedelta(minutes=3 + offset * 5))  # fmt: skip
                else:
                    self.chat(org, wg, task, main, owner, title, created, 1)
            elif kind == "failed":
                main = self.session_row(org, wg, task, owner.id, "failed", created, ended=moment,
                                        reason="sandbox_failed", model=model)  # fmt: skip
                info["session"] = main
            else:
                stopped = "idle" if kind in QUESTIONS else "stopped"
                main = self.session_row(org, wg, task, owner.id, stopped, created, ended=None if stopped == "idle"
                                        else moment, model=model)  # fmt: skip
                info["session"] = main
                self.chat(org, wg, task, main, owner, title, created, 1)
                if kind in QUESTIONS:
                    # asked after the person's newest input, which the hub times by the prompt's arrival (now)
                    self.operation(org, wg, task, main, QUESTIONS[kind], {"question": extra["text"]}, {"asked": True},
                                   now() + timedelta(seconds=1))  # fmt: skip
            made.append((task, info))
            self.kinds = {**getattr(self, "kinds", {}), task: "working" if kind == "tree" else kind}
            if kind == "merge":
                self.link_pr(org, wg, task, info["session"], extra["repo"], extra["number"], None, moment)
            elif kind in ("done_today", "done") and len(made) % 2 == 0:
                self.link_pr(org, wg, task, info["session"], WG_REPO[wg_name], 300 + len(made), "merged", moment)
            elif kind == "result" and len(made) % 3 == 0:
                self.link_pr(org, wg, task, info["session"], WG_REPO[wg_name], 300 + len(made), "closed", moment)
        # a link of a person (not of a session) that is still open, and a few in the other workgroups
        working = [item for item in made if item[1]["kind"] == "working"]
        for offset, (task, info) in enumerate(working[:3]):
            name = next(name for name, wg in self.wgs.items() if wg == info["wg"])
            self.link_pr(org, info["wg"], task, info["session"], WG_REPO[name], 500 + offset, None,
                         at - timedelta(minutes=10 + offset * 30))  # fmt: skip
        made.sort(key=lambda item: item[0])
        made.reverse()
        # the showcase task first
        made.sort(key=lambda item: 0 if item[1]["kind"] == "tree" else 1)
        return made

    def tree(self, org: Org, wg: str, task: str, owner: str, main: str, started: datetime) -> str:
        """Subagents of the main session four levels deep: three helpers, two of the first with helpers of their own
        and one of those with one more; the deepest session."""
        level1 = [
            self.session_row(org, wg, task, owner, state, started + timedelta(minutes=4 + n), parent=main, depth=1,
                             ended=None if state == "working" else started + timedelta(minutes=20 + n),
                             model=MODELS[1])  # fmt: skip
            for n, state in enumerate(("working", "working", "stopped"))
        ]
        level2 = [
            self.session_row(org, wg, task, owner, state, started + timedelta(minutes=9 + n), parent=level1[0],
                             depth=2, ended=None if state == "working" else started + timedelta(minutes=25),
                             model=MODELS[2])  # fmt: skip
            for n, state in enumerate(("working", "stopped"))
        ]
        level3 = self.session_row(org, wg, task, owner, "working", started + timedelta(minutes=14), parent=level2[0],
                                  depth=3, model=MODELS[2])  # fmt: skip
        self.session_row(org, wg, task, owner, "working", started + timedelta(minutes=11), parent=level1[1], depth=2,
                         model=MODELS[2])  # fmt: skip
        return level3

    def link_pr(self, org: Org, wg: str, task: str, session: str | None, repo: str, number: int,
                outcome: str | None, at: datetime) -> None:  # fmt: skip
        """A pull request of the session (`hub.pr_link` with its sealed body, as the device's `link_pr` stores it)."""
        key = org.keys[("wg", wg, 1)]
        link_key, body_key = context_format.pr_link_key(key), context_format.pr_link_body_key(key)
        tag = context_format.pr_link_tag(link_key, repo, number)
        sealed = context_format.seal_pr_link(body_key, wg_id=wg, epoch=1, tag=tag, task_id=task,
                                             origin=f"device:{session}", repo=repo, number=number)  # fmt: skip
        done = at if outcome else None
        with self.pool.connection() as connection, connection.transaction():
            connection.execute(
                "INSERT INTO hub.pr_link (wg_id, epoch, tag, task_id, session_id, sealed, created_at, outcome,"
                " outcome_at, outcome_seen_at) VALUES (%s, 1, %s, %s, %s, %s, %s, %s, %s, %s)",
                (wg, tag, task, session, sealed, at - timedelta(minutes=30), outcome, done, done),
            )

    def refresh_all_tasks(self, tasks: Sequence[str]) -> None:
        """The attention record of every task, derived by the hub at the time of its last change (so "since" and
        "Finished today" read as they would have)."""
        for task in tasks:
            with self.pool.connection() as connection, connection.transaction():
                attention_store.refresh(connection, task, self.ages.get(task, now()), Effects())

    # --- whiteboard, credit, pulls, community, audit ---

    def whiteboard(self, founder: Actor, org: Org, tasks: Sequence[tuple[str, Json]]) -> None:
        org_events, events = [], []
        for level, text in WHITEBOARD:
            body = {"level": level, "text": text}
            if level == "org":
                org_events.append(org.seal(founder, "whiteboard.entry", body, scope="org", ref=str(uuid7())))
            else:
                events.append(org.seal(founder, "whiteboard.entry", body, ref=str(uuid7())))
        task, info = tasks[0]
        events.append(self.seal_in(org, info["wg"], founder, "whiteboard.entry",
                                   {"level": "task", "text": "Virtual rows: keep the row height at 56 px."},
                                   ref=str(uuid7()), task=task))  # fmt: skip
        self.store(founder, org_events)
        self.store(founder, events)

    def credit(self, org: Org) -> None:
        """The credit history (start, a grant, two purchases) and 30 days of daily charges per workgroup."""
        assert self.device is not None
        at = now()
        entries = [
            (at - timedelta(days=60), "start", 50_000_000, "Start credit"),
            (at - timedelta(days=45), "purchase", 500_000_000, None),
            (at - timedelta(days=20), "grant", 100_000_000, "Thank you for the feedback"),
            (at - timedelta(days=6), "purchase", 1_000_000_000, None),
        ]
        days = 30
        charges = []
        spent = 0
        for day in range(days, 0, -1):
            date = (at - timedelta(days=day)).date()
            for number, wg in enumerate(self.wgs.values()):
                tokens = (3_000_000 + (day * 7_919 + number * 104_729) % 6_000_000) // (number + 1)
                runtime = (800_000 + (day * 3_571 + number * 7_877) % 1_600_000) // (number + 1)
                charges.append((org.id, date, wg, self.device.id, "tokens", tokens, tokens // 3))
                charges.append((org.id, date, wg, self.device.id, "runtime", runtime, runtime // 1000))
                spent += tokens + runtime
        balance = 0
        rows = []
        for n, (moment, kind, amount, reason) in enumerate(entries, start=1):
            balance += amount
            rows.append((org.id, n, moment, kind, amount, balance, reason, "operator"))
        with self.pool.connection() as connection, connection.transaction(), connection.cursor() as cursor:
            cursor.executemany(
                "INSERT INTO hub.credit_entry (org_id, n, at, kind, amount_micro_usd, balance_micro_usd, reason, actor)"
                " VALUES (%s, %s, %s, %s, %s, %s, %s, %s)",
                rows,
            )
            cursor.execute(
                "INSERT INTO hub.credit_account (org_id, balance_micro_usd, booked_micro_usd, updated_at)"
                " VALUES (%s, %s, %s, %s) ON CONFLICT (org_id) DO UPDATE SET balance_micro_usd ="
                " EXCLUDED.balance_micro_usd, booked_micro_usd = EXCLUDED.booked_micro_usd",
                (org.id, balance - spent, spent, at),
            )
            cursor.executemany(
                "INSERT INTO hub.charge_daily (org_id, day, wg_id, device_id, kind, amount_micro_usd, quantity)"
                " VALUES (%s, %s, %s, %s, %s, %s, %s) ON CONFLICT DO NOTHING",
                charges,
            )

    def core_pulls_named(self, org: Org, task: str) -> None:
        """Core pull requests of the showcase task with invented titles: open ones, drafts and merged ones with their
        stages (`core_pulls` of the base class with titles)."""
        start = now() - timedelta(hours=30)
        repo = str(uuid7())
        titles = (
            "Virtual rows for the session list", "Keyboard navigation in virtual rows", "Row height on the phone",
            "Visual baselines of the session list", "Remove the old list component", "Faster first paint of sessions",
        )  # fmt: skip
        with self.pool.connection() as connection, connection.transaction(), connection.cursor() as cursor:
            cursor.execute(
                "INSERT INTO hub.core_repo (id, org_id, full_name, listed_at, reader, reconcile_seconds)"
                " VALUES (%s, %s, 'northwind/web', %s, 'ok', 60)",
                (repo, org.id, start),
            )
            for number, title in enumerate(titles, start=410):
                at = start + timedelta(hours=number - 410)
                merged = number % 3 == 0
                cursor.execute(
                    "INSERT INTO hub.core_pull (id, org_id, repo_id, number, title, author, draft, state, base, head,"
                    " head_sha, created_at, updated_at, merged_at, closed_at, class, counted, merge_ready, release,"
                    " read_at, written_by) VALUES (%s, %s, %s, %s, %s, 'lea-moretti', %s, %s, 'develop', %s, %s, %s,"
                    " %s, %s, %s, 'waiting', true, %s, false, %s, 'reconcile')",
                    (str(uuid7()), org.id, repo, number, title, number % 4 == 1, "merged" if merged else "open",
                     f"feature/{number}", secrets.token_hex(20), at, at, at if merged else None,
                     at if merged else None, number % 5 == 2, start),
                )  # fmt: skip
                cursor.execute(
                    "INSERT INTO hub.core_pull_task (id, org_id, repo_id, number, task_id, operation_id, role, source,"
                    " at) VALUES (%s, %s, %s, %s, %s, %s, 'created', 'operation', %s)",
                    (str(uuid7()), org.id, repo, number, task, str(uuid7()), at),
                )
                if merged:
                    cursor.execute(
                        "INSERT INTO hub.core_pull_stage (id, org_id, repo_id, number, branch, state, via, reached_at,"
                        " carrier_sha, checked_at) VALUES (%s, %s, %s, %s, 'staging', 'reached', 'ancestor', %s, %s,"
                        " %s)",
                        (str(uuid7()), org.id, repo, number, at, secrets.token_hex(20), at),
                    )

    def pull_overview_named(self, org: Org, founder: Actor) -> None:
        with self.pool.connection() as connection, connection.transaction():
            connection.execute(
                "INSERT INTO hub.core_pull_overview (org_id, repos, set_by, set_at) VALUES (%s, %s, %s, %s)",
                (org.id, ["northwind/web", *REPOS[1:]], founder.id, now()),
            )

    def community_named(self, founder: Actor) -> None:
        """Community messages of the founder (the base class's `community` with invented texts)."""
        user = UUID(founder.id)
        epoch, key = 1, secrets.token_bytes(32)
        own = community_format.wrap_community_key(founder.identity.kem_public(), epoch=epoch, recipient=founder.id,
                                                  key=key)  # fmt: skip
        own_sig = community_format.sign_community_wrap(founder.identity.sig, epoch=epoch, recipient=founder.id,
                                                       wrap_text=own)  # fmt: skip
        from agent_hub.crypto.encoding import b64u_encode  # noqa: PLC0415

        check = b64u_encode(community_format.key_check(key, epoch))
        with self.pool.connection() as connection, connection.transaction():
            community_store.join(connection, user, now())
            community_keys.create_epoch(connection, user, epoch=epoch, check_text=check, wrap_text=own,
                                        signature=own_sig, now=now())  # fmt: skip
        self.community_key = (epoch, key)
        with self.pool.connection() as connection, connection.transaction():
            for text, days in COMMUNITY:
                at = now() - timedelta(days=days, hours=2)
                header = community_format.new_header(id=str(uuid7(int(at.timestamp() * 1000))), author=founder.id,
                                                     epoch=epoch, ts=format_time(at))  # fmt: skip
                body = community_format.body_bytes(FOUNDER, text)
                community_store.post(connection, user, community_format.seal_message(key, header, body,
                                                                                     founder.identity.sig), at)

    def audit_rows(self, org: Org, founder: Actor, tasks: Sequence[tuple[str, Json]], devices: Sequence[str]) -> None:
        """Audit rows of people and agents over the last two days, through the hub's chain (hash-linked)."""
        at = now()
        actions = (
            ("user", founder.id, "task.watch", "ok", 0),
            ("session", None, "operation.received", "ok", 1),
            ("session", None, "operation.succeeded", "ok", 1),
            ("session", None, "operation.denied", "denied", 2),
            ("device", devices[0], "session.working", "ok", 0),
            ("user", self.people[1].id, "task.pin", "ok", 0),
            ("session", None, "operation.failed", "failed", 3),
            ("user", self.people[3].id, "task.unwatch", "ok", 4),
        )
        rows = []
        for index, (kind, actor, action, result, task_index) in enumerate(actions):
            task, info = tasks[task_index] if task_index is not None else (None, {})
            moment = at - timedelta(minutes=(len(actions) - index) * 37)
            session = info.get("session") if kind == "session" else None
            rows.append(AuditRow(
                at=moment, actor_kind=kind, action=action, result=result,
                actor_id=UUID(actor) if actor else (UUID(session) if session else None),
                org_id=UUID(org.id), wg_id=UUID(info["wg"]) if info else None, task_id=UUID(task) if task else None,
                session_id=UUID(session) if session else None,
                device_id=UUID(devices[0]) if kind == "device" else None,
            ))  # fmt: skip
        from agent_hub.audit.chain import AuditRowInvalid, validate_row  # noqa: PLC0415

        kept = []
        for row in rows:
            try:
                validate_row(row)
            except AuditRowInvalid as error:  # an action whose detail this release requires: left out
                print(f"shots: audit row left out ({error})", flush=True)
                continue
            kept.append(row)
        with self.pool.connection() as connection, connection.transaction():
            append_audits(connection, kept)

    # --- follow-up routes with invented texts ---

    MINE = {"merge": 2, "question": 2, "approval": 1, "working": 3, "result": 2, "unstarted": 1}
    """How many open tasks of each kind become the joined user's own (Home: "Waiting for you", "My tasks")."""

    def joined(self, user_id: str) -> Json:
        """The base class's follow-up, then some open tasks of every kind handed to the joined user (owner and person),
        their records derived again at the time of their last change."""
        answer = super().joined(user_id)
        assert self.org is not None
        # write access to every workgroup (an admin only reads the others): the user may prompt, change labels and
        # the task's agent everywhere, as the owner of a design review would
        with self.lock:
            self.reload_entries(self.org)
            first = len(self.org.entries)
            for wg in self.wgs.values():
                if wg != self.org.wg:
                    self.org.add("grant", self.org.founder, subject=user_id, wg=wg, access="write")
            self.batch(self.org.founder, first)
        with self.pool.connection() as connection, connection.transaction():
            rows = connection.execute(
                "SELECT t.id FROM hub.task t WHERE t.org_id = %s AND t.state <> 'closed' ORDER BY t.id", (self.org.id,)
            ).fetchall()
        kinds = getattr(self, "kinds", {})
        taken: dict[str, int] = {}
        mine = []
        for (task,) in rows:
            kind = kinds.get(str(task))
            if kind in self.MINE and taken.get(kind, 0) < self.MINE[kind]:
                taken[kind] = taken.get(kind, 0) + 1
                mine.append(str(task))
        with self.pool.connection() as connection, connection.transaction():
            connection.execute(
                "UPDATE hub.task SET owner_id = %s, assignee_id = %s WHERE id = ANY(%s::uuid[])", (user_id, user_id, mine)
            )
            connection.execute(
                "UPDATE hub.session SET owner_id = %s WHERE task_id = ANY(%s::uuid[])", (user_id, mine)
            )
        self.refresh_all_tasks(mine)
        return answer

    def direct_messages(self, user_id: str, count: int) -> None:
        org = self.org
        assert org is not None
        founder = org.founder
        start = now() - timedelta(days=3)
        with self.pool.connection() as connection, connection.transaction():
            state = dm_store.org_state(connection, UUID(org.id), self.root_key)
            keys = {reader: b64u_decode(state.principals[reader].kem, 32)
                    for reader in dm_store.readers(state, founder.id, user_id)}  # fmt: skip
            for index, text in enumerate(DIRECT[:count]):
                at = start + timedelta(hours=17 * index)
                message = dm_format.seal_message(
                    id=str(uuid7(int(at.timestamp() * 1000))), org=org.id, author=founder.identity.sig,
                    author_id=founder.id, to=user_id, reply_to="", ts=format_time(at), readers=keys, text=text,
                )  # fmt: skip
                checked = dm_store.check(connection, founder.appender, message, self.root_key)
                dm_store.store(connection, checked, at)

    def admin_invite(self) -> Json:
        """The base class's admin invitation; the package names this data set's org and workgroups."""
        org = self.org
        if org is None:
            raise RuntimeError("the data set is not seeded")
        founder = org.founder
        with self.lock:
            self.reload_entries(org)
            code = invite_format.generate_code()
            found = invite_format.invite_secrets(code)
            first = len(org.entries)
            org.add("invite", founder, invite_id=found.invite_id, pk_inv=found.pk_inv, kind="user", role="admin",
                    wgs={}, expires=format_time(now() + timedelta(days=20)))  # fmt: skip
            from agent_hub.crypto.encoding import b64u_encode  # noqa: PLC0415
            from agent_hub.log.entries import entry_hash  # noqa: PLC0415

            package = {
                "v": invite_format.PACKAGE_VERSION,
                "org": org.id,
                "org_name": ORG_NAME,
                "wg_names": {wg: name for name, wg in self.wgs.items()},
                "founder": b64u_encode(founder.identity.sig_public()),
                "head": {"seq": first, "hash": entry_hash(org.entries[-1])},
                "keys": [
                    {"scope": scope, "scope_id": scope_id, "epoch": epoch, "key": b64u_encode(key)}
                    for (scope, scope_id, epoch), key in sorted(org.keys.items())
                ],
                "hub_key": self.director.hub_key(),
            }
            sealed = b64u_decode(invite_format.seal_package(found, package))
            self.batch(founder, first, extra=self.invite_rows([(found.invite_id, "user", first, sealed)], founder))
        return {"code": invite_format.format_code(code)}

    def sizes(self) -> dict[str, int]:
        return {**V.COUNTS, **SIZES}


def install(director_module: Any) -> None:
    """Puts `ShotsSeeder` in place of the volume seeder of the device double (before it creates its `Director`)."""
    director_module.hub_test_volume.Seeder = ShotsSeeder


__all__ = ["ShotsSeeder", "install"]
