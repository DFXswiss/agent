"""U-HUB-prflow parity: the comparison of the recorded intents with what happened (ADR-1661 section 6 step 3;
`agent_hub.prflow.parity`, `agent_hub.prflow.parity_store`), end to end against a real PostgreSQL.

Every scenario seeds the rows the planner, the reader, the mirror, the coordinator and the executor write, runs the job
`prflow.parity` and reads its result from the audit as a session of the default workgroup reads it. Covered: an
agreement of every judged kind, every entry of the catalogue of explained differences, an unexplained difference in both
directions, an intent whose own write ended without being carried out, a fact that comes too early, belongs to another
departure, open cycle or pull request or is only a part of what an intent asks for, every reason a case is not judged,
every state of the mirror that gives no runs, the end of the coordinator's drive by a hand-back, its mode, its task and
another task, its rows read page by page back to the day, a day without data, a pull request that does not read whole
and one that does although the heads it left long ago have more statuses than a statement reads, an error that leaves
the day due - the first one of a repository as well -, more rows than one page, the days a pass goes back, a
result recorded once for each number of the rules, what came after a first comparison, when the hub led, and the
switch.
"""

from __future__ import annotations

import json
from collections import Counter
from collections.abc import Callable, Mapping
from dataclasses import replace
from datetime import date, datetime, timedelta
from types import SimpleNamespace
from typing import Any, get_args
from uuid import UUID

import psycopg
import pytest
from psycopg_pool import ConnectionPool

from agent_hub import features
from agent_hub.analysis import reads
from agent_hub.audit.chain import AuditRow, append_audit
from agent_hub.coordinator import hubleads, machine
from agent_hub.coordinator import store as coordinator
from agent_hub.crypto.ids import uuid7
from agent_hub.ghmirror import ci
from agent_hub.mergepolicy import inputs
from agent_hub.prflow import jobs, parity, parity_led, parity_store, parity_waits, plan, routes, store
from tests.platform.hub.conftest import FixedClock, HubDatabase
from tests.platform.hub.prflow import test_parity_whose as whose

Pool = ConnectionPool[psycopg.Connection[Any]]
OWN = "invented-org/invented-core"
"""A repository whose light workflows its trusted file names, with automatic retries."""
AGENT = "dfxswiss/agent"
"""The repository whose retries are a person's (`light.manual_retry`), which the merge queue knows as well."""
A, B, C = "a" * 40, "b" * 40, "c" * 40
FLOW = ".github/workflows/ci.yml"
AGENT_FLOWS = (".github/workflows/platform-pr-check.yml", ".github/workflows/platform-static.yml")
BACKEND = "dfxswiss/backend"
"""The repository whose light checks the platform runs itself (`light.PLATFORM`)."""
STEPS: dict[str | None, str] = {
    **{kind: kind for kind in ("review_1", "review_2", "conflict")},
    **dict.fromkeys(("fix_review", "fix_checks"), "fixing"),
}
"""The coordinator's step of each job."""
DAY = date(2026, 11, 20)
AT = datetime.fromisoformat("2026-11-20T10:00:00.000+00:00")
"""A time of the compared day; the clock of the tests stands at noon of the next one."""
SWITCHES = frozenset({features.HUB_PR_ORCHESTRATION, features.GITHUB_MIRROR, features.GITHUB_MIRROR_CHECKS_MODEL})


MIRRORED = (
    "INSERT INTO hub.gh_pull (id, owner, repository_id, number, state, merged, draft, head_ref, head_sha,"
    " head_repository_id, base_ref, base_sha, label_ids, labels, created_at, closed_at, auto_merge, declared_switches,"
    " text_digest, fact_digest, seq, as_of, written_at, source) VALUES (%(id)s, %(login)s, 70, %(number)s, CASE WHEN"
    " %(closed)s::timestamptz IS NULL THEN 'open' ELSE 'closed' END, false, true, %(ref)s, %(head)s, 70, 'develop',"
    " %(head)s, '{}', '{}', %(made)s, %(closed)s, false, '{}', %(digest)s, %(digest)s, 1, now(), now(), 'delivery')"
)
OF_MIRROR = {"ref": "feature", "closed": None, "made": AT - timedelta(days=3), "digest": b"\x00" * 32}
"""GitHub's own row of a pull request."""


def _at(minutes: float) -> datetime:
    return AT + timedelta(minutes=minutes)


class Scene:
    """One pull request (number 7, head `A` since long before the day) and what the hub kept of it."""

    def __init__(self, database: HubDatabase, owner: Any, writer: Any, name: str) -> None:
        self.database, self.owner, self.writer, self.name = database, owner, writer, name
        self.org, self.wg, self.task, self.repo = (UUID(str(uuid7())) for _ in range(4))
        self.login = name.split("/", maxsplit=1)[0]
        with database.admin(autocommit=False) as admin, admin.transaction():
            admin.execute("SET LOCAL session_replication_role = replica")
            admin.execute(
                "INSERT INTO hub.org (id, private, default_wg, created_by, created_at, log_head_seq, log_head_hash)"
                " VALUES (%s, false, %s, %s, %s, 0, '')",
                (self.org, self.wg, uuid7(), AT),
            )
            admin.execute(
                "INSERT INTO hub.wg (id, org_id, is_default, created_seq) VALUES (%s, %s, true, 0)", (self.wg, self.org)
            )
            admin.execute(
                "INSERT INTO hub.task (id, org_id, wg_id, owner_id, state, created_at, state_at, last_activity_at,"
                " number, status_at, rank) VALUES (%s, %s, %s, %s, 'idle', %s, %s, %s, 1, %s, 'a')",
                (self.task, self.org, self.wg, uuid7(), AT, AT, AT, AT),
            )
        owner.execute(
            "INSERT INTO hub.core_repo (id, org_id, full_name, github_id, listed_at, reader, reconcile_seconds,"
            " private) VALUES (%s, %s, %s, 70, now(), 'ok', 60, false)",
            (self.repo, self.org, name),
        )
        owner.execute(
            "INSERT INTO hub.gh_repo (id, owner, owner_id, owner_login, full_name, private, fork, archived,"
            " default_ref, fact_digest, seq, as_of, written_at, source) VALUES (70, %s, 70, %s, %s, false, false,"
            " false, 'develop', %s, 1, now(), now(), 'delivery')",
            (self.login, self.login, name, b"\x00" * 32),
        )

    def seen(self, text: str = "review1_missing", at: datetime | None = None, head: str = A) -> None:
        """What the planner saw of the head, as its status names it; before the day, so it is no case of it."""
        self.intent("status", YESTERDAY if at is None else at, head=head, description=text)

    def unseen(self) -> None:
        self.owner.execute("DELETE FROM hub.core_pull_intent WHERE kind = 'status'")

    def pull(self, number: int = 7, *, state: str = "open", closed_at: datetime | None = None, head: str = A) -> None:
        self.owner.execute(
            "INSERT INTO hub.core_pull (id, org_id, repo_id, number, title, author, draft, state, base, head,"
            " head_sha, created_at, updated_at, closed_at, class, counted, merge_ready, release, read_at, written_by)"
            " VALUES (%s, %s, %s, %s, 'Invented change', 'dev-one', true, %s, 'develop', 'feature', %s, %s, %s, %s,"
            " 'draft', true, false, false, %s, 'reconcile')",
            (uuid7(), self.org, self.repo, number, state, head, AT - timedelta(days=3), AT, closed_at, AT),
        )
        trusted = {inputs.KEY: {"config": {"lifecycle": {inputs.LIGHT_WORKFLOWS: [FLOW]}}}, "fork": False}
        self.owner.execute(
            "INSERT INTO hub.core_pull_facts (repo_id, number, org_id, head_sha, base_ref, facts, checks_read,"
            " built_at, source_read_at) VALUES (%s, %s, %s, %s, 'develop', %s, true, %s, %s)",
            (self.repo, number, self.org, head, json.dumps({"heavy_rows_v2": "success", **trusted}), AT, AT),
        )
        if number == 7:
            self.owner.execute(MIRRORED, {**OF_MIRROR, "id": 1, "number": 7, "login": self.login, "head": head})
            for known in (A, B, C):
                self.seen(at=AT - timedelta(days=3), head=known)

    def intent(
        self,
        kind: str,
        at: datetime = AT,
        *outcomes: str,
        head: str = A,
        mode: str = "shadow",
        ran: datetime | None = None,
        **detail: str,
    ) -> None:
        """An intent and what became of its write, which ran at once or at `ran`."""
        key = UUID(str(uuid7())).hex * 2
        self.owner.execute(
            "INSERT INTO hub.core_pull_intent (id, org_id, repo_id, number, head_sha, kind, key, mode, detail,"
            " recorded_at) VALUES (%s, %s, %s, 7, %s, %s, %s, %s, %s, %s)",
            (uuid7(), self.org, self.repo, head, kind, key, mode, json.dumps(detail), at),
        )
        for outcome in outcomes:
            self.owner.execute(
                "INSERT INTO hub.core_pull_intent_run (id, org_id, key, outcome, ran_at) VALUES (%s, %s, %s, %s, %s)",
                (uuid7(), self.org, key, outcome, ran or at),
            )

    def change(self, kind: str, at: datetime, old: str | None = None, new: str | None = None) -> None:
        self.owner.execute(
            "INSERT INTO hub.core_pull_change (id, org_id, repo_id, number, at, kind, from_value, to_value, cause)"
            " VALUES (%s, %s, %s, 7, %s, %s, %s, %s, 'reconcile')",
            (uuid7(), self.org, self.repo, at, kind, old, new),
        )

    def move(self, at: datetime, old: str = A, new: str = B) -> None:
        self.change("head", at, old, new)
        self.owner.execute("UPDATE hub.core_pull SET head_sha = %s WHERE repo_id = %s", (new, self.repo))

    def merge(self, at: datetime, *, green: bool = True, seen: datetime | None = None) -> None:
        """Merged, its light checks `green` since long before the day; the hub saw it at once or as late as `seen`."""
        if green:
            head = self.owner.execute("SELECT head_sha FROM hub.core_pull WHERE number = 7").fetchone()[0]
            self.run(90, AT - timedelta(days=2), AT - timedelta(days=2), head=head, event="pull_request")
        self.change("merged", seen or at, "open", "merged")
        self.owner.execute(
            "UPDATE hub.core_pull SET state = 'merged', closed_at = %s, merged_at = %s WHERE repo_id = %s"
            " AND number = 7",
            (at, at, self.repo),
        )

    def review(self, run: int, at: datetime, head: str = A, result: str = "no_defect") -> None:
        self.owner.execute(
            "INSERT INTO hub.core_review (id, org_id, repo_id, number, comment_id, run, head_sha, result, defects,"
            " model_read, author, at, read_at) VALUES (%s, %s, %s, 7, %s, %s, %s, %s, %s, true, 'dev-one', %s, %s)",
            (
                *(uuid7(), self.org, self.repo, int(at.timestamp()) + run, run, head),
                *(result, None if result == "invalid" else int(result == "defects"), at, at),
            ),
        )

    def carried(self, run: int, at: datetime, head: str = A) -> None:
        """A review of another head whose record the hub carried over to `head` (ADR-2930), as `carry_record` and
        `decide_review` write it."""
        first, copy = uuid7(), uuid7()
        with self.database.admin(autocommit=False) as admin, admin.transaction():
            admin.execute("SET LOCAL session_replication_role = replica")
            admin.execute(
                "INSERT INTO hub.pull_record (id, org_id, wg_id, repo_id, number, kind, head_sha, session_id, task_id,"
                " at, run, passes, models, blockers, todos, hints) VALUES (%s, %s, %s, %s, 7, 'review', %s, %s, %s, %s,"
                " %s, 1, ARRAY['model-a'], 0, 0, 0)",
                (first, self.org, self.wg, self.repo, C, uuid7(), self.task, at - timedelta(hours=1), run),
            )
            admin.execute(
                "INSERT INTO hub.pull_record (id, org_id, wg_id, repo_id, number, kind, head_sha, session_id, task_id,"
                " at, run, passes, models, blockers, todos, hints, carried_from, carried_head, carried_proof)"
                " SELECT %s, org_id, wg_id, repo_id, number, 'carried_review', %s, session_id, task_id, %s, run,"
                " passes, models, 0, 0, 0, id, head_sha, 'patch' FROM hub.pull_record WHERE id = %s",
                (copy, head, at, first),
            )
            admin.execute(
                "INSERT INTO hub.core_review (id, org_id, repo_id, number, record_id, run, head_sha, result, defects,"
                " model_read, author, at, read_at) VALUES (%s, %s, %s, 7, %s, %s, %s, 'no_defect', 0, true, 'dev-one',"
                " %s, %s)",
                (uuid7(), self.org, self.repo, copy, run, head, at, at),
            )

    def measured(self) -> None:
        """A finished measuring run wrote the head (`measured.IS_ONE`)."""
        self.owner.execute(
            "INSERT INTO hub.measuring_run (id, org_id, repo_id, head, night, state, commit_sha, number, created_at,"
            " ended_at) VALUES (%s, %s, %s, %s, '2026-11-20', 'done', %s, 7, %s, %s)",
            (uuid7(), self.org, self.repo, C, A, AT, AT),
        )

    def waited(self, ended: datetime | None) -> None:
        """Its wait for a person, which ended then (None: it goes on)."""
        self.owner.execute(
            "INSERT INTO hub.pull_person_wait (pull_id, org_id, login, set_at, ended_at, ended_by)"
            " SELECT id, org_id, 'dev-one', %s, %s, %s FROM hub.core_pull WHERE number = 7",
            (YESTERDAY, ended, None if ended is None else uuid7()),
        )

    def followed(self, *ended: datetime | None) -> None:
        """The earlier pull requests its text names, each with when it ended (None: it is open)."""
        for number, at in enumerate(ended, 8):
            self.pull(number, state="open" if at is None else "merged", closed_at=at, head=C)
        named = json.dumps({"after_pulls": [number for number, _ in enumerate(ended, 8)]})
        self.owner.execute("UPDATE hub.core_pull_facts SET facts = facts || %s::jsonb WHERE number = 7", (named,))

    def linked(self, number: int = 7, at: datetime = AT - timedelta(days=3)) -> None:
        self.owner.execute(
            "INSERT INTO hub.core_pull_task (id, org_id, repo_id, number, task_id, operation_id, role, source, at)"
            " VALUES (%s, %s, %s, %s, %s, %s, 'created', 'operation', %s)",
            (uuid7(), self.org, self.repo, number, self.task, uuid7(), at),
        )
        self.owner.execute("UPDATE hub.core_pull SET responsible_task = %s", (self.task,))

    def elsewhere(self, number: int, at: datetime = AT - timedelta(days=3)) -> None:
        """A pull request of the task at the head in another repository, linked to the task `at`."""
        own, self.repo = self.repo, UUID(str(uuid7()))
        self.owner.execute(
            "INSERT INTO hub.core_repo (id, org_id, full_name, github_id, listed_at, reader, reconcile_seconds,"
            " private) VALUES (%s, %s, 'invented-org/invented-other', 71, now(), 'ok', 60, false)",
            (self.repo, self.org),
        )
        self.owner.execute(
            "INSERT INTO hub.core_pull (id, org_id, repo_id, number, title, author, draft, state, base, head, head_sha,"
            " created_at, updated_at, class, counted, merge_ready, release, read_at, written_by) VALUES (%s, %s, %s,"
            " %s, 'Invented change', 'dev-one', true, 'open', 'develop', 'feature', %s, %s, %s, 'draft', true, false,"
            " false, %s, 'reconcile')",
            (uuid7(), self.org, self.repo, number, A, AT - timedelta(days=3), AT, AT),
        )
        self.linked(number, at)
        self.repo = own

    def job(self, kind: str | None, at: datetime, head: str = A, step: str | None = None, **more: str | int) -> None:
        """A row of the coordinator of the pull request's task, with a job of a head or of its step alone."""
        if self.owner.execute("SELECT 1 FROM hub.core_pull_task").fetchone() is None:
            self.linked()
        job: dict[str, str | int] = {} if kind is None else {"job": kind, "head": head}
        self.audited("task.mode_driver", at, {"step": step or STEPS.get(kind, "observe"), **job, **more})

    def setting(self, at: datetime, enabled: bool, wg: UUID | None = None) -> None:
        """An admin switched on or off whether the hub leads the pull requests of a workgroup (the default one)."""
        wg = wg or self.wg
        append_audit(
            self.writer,
            AuditRow(
                at=at,
                actor_kind="user",
                actor_id=UUID(str(uuid7())),
                action=hubleads.AUDIT,
                result="ok",
                org_id=self.org,
                wg_id=wg,
                target_kind="workgroup",
                target_id=str(wg),
                detail={"enabled": enabled},
            ),
        )

    def off(self, at: datetime, mode: str = "coordinator") -> None:
        """A working mode of the task was switched off."""
        more = {"reason": "person", "chosen_by": str(uuid7()), "operation_id": None}
        self.audited("task.mode_off", at, more, mode)

    def closed(self, at: datetime) -> None:
        """The task was closed, and its coordinator wrote nothing of it."""
        self.owner.execute(
            "INSERT INTO hub.task_transition (task_id, seq, state, at) VALUES (%s, 1, 'closed', %s)", (self.task, at)
        )

    def other_task(self, mode: str, number: int = 7) -> None:
        """Another task with that working mode is responsible for the pull request."""
        other = UUID(str(uuid7()))
        self.owner.execute(
            "INSERT INTO hub.task (id, org_id, wg_id, owner_id, state, created_at, state_at, last_activity_at)"
            " VALUES (%s, %s, %s, %s, 'idle', %s, %s, %s)",
            (other, self.org, self.wg, uuid7(), AT, AT, AT),
        )
        with self.database.admin(autocommit=False) as admin, admin.transaction():
            admin.execute("SET LOCAL session_replication_role = replica")
            admin.execute("UPDATE hub.core_pull SET responsible_task = %s WHERE number = %s", (other, number))
            admin.execute(
                "INSERT INTO hub.task_mode (task_id, mode, version, state, chosen_by, way, changed_at, wg_id)"
                " VALUES (%s, %s, 1, 'on', %s, 'web', %s, %s)",
                (other, mode, uuid7(), AT, self.wg),
            )
            admin.execute(
                "INSERT INTO hub.core_pull_task (id, org_id, repo_id, number, task_id, operation_id, role, source, at)"
                " VALUES (%s, %s, %s, %s, %s, %s, 'created', 'operation', %s)",
                (uuid7(), self.org, self.repo, number, other, uuid7(), AT + timedelta(minutes=5)),
            )

    def handed(self, *numbers: int) -> None:
        """The task is in the mode and keeps a hand-back of each of these pull requests alone."""
        back = replace(machine.State(), step=machine.HANDED_BACK, repo=self.name)
        kept = {coordinator.hand_key(1, f"{n:032x}"): replace(back, number=n).json(AT) for n in numbers}
        with self.database.admin(autocommit=False) as admin, admin.transaction():
            admin.execute("SET LOCAL session_replication_role = replica")
            admin.execute(
                "INSERT INTO hub.task_mode (task_id, mode, version, state, chosen_by, way, changed_at, wg_id,"
                " driver_state) VALUES (%s, 'coordinator', 1, 'on', %s, 'web', %s, %s, %s)",
                (self.task, uuid7(), AT, self.wg, json.dumps({**machine.State().json(AT), "others": kept})),
            )

    def audited(
        self, action: str, at: datetime, detail: Mapping[str, str | int | None], mode: str = "coordinator"
    ) -> None:
        append_audit(
            self.writer,
            AuditRow(
                at=at,
                actor_kind="hub",
                action=action,
                result="ok",
                org_id=self.org,
                wg_id=self.wg,
                task_id=self.task,
                target_kind="task",
                target_id=str(self.task),
                detail={"mode": mode, **detail},
            ),
        )

    def fix(self, at: datetime, state: str = "ordered", *, other: bool = False) -> None:
        """What auto-fix kept of a conflict of the head (`autofix.store`): an order with its instruction, or one it
        could not give (`blocked`); of an `other` pull request of the task."""
        self.linked()
        blocked = state == "blocked"
        self.owner.execute(
            "INSERT INTO hub.pr_fix (id, pull_id, org_id, task_id, head_sha, base_sha, base_ref, state, reason, text,"
            " ordered_at) SELECT %s, CASE WHEN %s THEN gen_random_uuid() ELSE p.id END, %s, %s, %s, %s, 'develop', %s,"
            " %s, %s, %s FROM hub.core_pull p",
            (
                uuid7(),
                other,
                self.org,
                self.task,
                A,
                C,
                state,
                "identity" if blocked else None,
                None if blocked else "Invented instruction.",
                at,
            ),
        )

    def run(
        self,
        ident: int,
        created: datetime,
        ended: datetime,
        conclusion: str | None = "success",
        *,
        head: str = A,
        attempt: int = 1,
        event: str | None = "workflow_dispatch",
        numbers: str = "{}",
        files: tuple[str, ...] | None = None,
        branch: str | None = "feature",
    ) -> None:
        """A run of each light workflow of the repository, or of `files` alone."""
        for file in files or (AGENT_FLOWS if self.name == AGENT else (FLOW,)):
            self.owner.execute(
                "INSERT INTO hub.gh_workflow_run (id, repository_id, head_sha, attempt, workflow_file, check_suite_id,"
                " status, conclusion, linked_numbers, created_at, event, owner, fact_digest, seq, as_of, written_at,"
                " head_branch, head_repository_id, source) VALUES (%s, 70, %s, %s, %s, 1, %s, %s, %s, %s, %s, %s, %s,"
                " 1, %s, %s, %s, 70, 'delivery')",
                (
                    10 * ident + len(file) % 10,
                    head,
                    attempt,
                    file,
                    "in_progress" if conclusion is None else "completed",
                    conclusion,
                    numbers,
                    created,
                    event,
                    self.login,
                    b"\x00" * 32,
                    ended,
                    ended,
                    branch,
                ),
            )

    def mirrored(
        self, action: str | None = None, at: datetime = AT, login: str = "dev-one", merged_by: str | None = None
    ) -> None:
        """Who merged the pull request as GitHub names them, and one of its events, by whom."""
        self.owner.execute("UPDATE hub.gh_pull SET merged_by = %s WHERE id = 1", (merged_by,))
        if action is not None:
            self.event(action, at, login)

    def beside(
        self,
        head: str = A,
        ref: str = "feature",
        closed: datetime | None = None,
        made: datetime = AT - timedelta(days=3),
    ) -> None:
        """Another pull request at the head, of the same branch or another one, as the mirror keeps it."""
        more = {"id": 2, "number": 8, "login": self.login, "head": head, "ref": ref, "closed": closed, "made": made}
        self.owner.execute(MIRRORED, {**OF_MIRROR, **more})

    def event(self, action: str, at: datetime, login: str) -> None:
        self.owner.execute(
            "INSERT INTO hub.gh_pull_event (id, pull_id, owner, repository_id, number, action, at, actor_id,"
            " actor_login, seq, written_at, source) VALUES (%s, 1, %s, 70, 7, %s, %s, 1, %s, 1, now(), 'delivery')",
            (uuid7(), self.login, action, at, login),
        )

    def unmirrored(self) -> None:
        """The mirror does not know the repository."""
        self.owner.execute("DELETE FROM hub.gh_repo")

    def unapplied(self, head: str = A, *, closed: bool = False, login: str | None = None) -> None:
        """A delivery about a run of the head the mirror could not apply, until a later one of the run did."""
        self.owner.execute(
            "INSERT INTO hub.gh_sync_reason (id, kind, object_id, repository_id, cause, seq, opened_at, closed_at,"
            " closed_seq, head_sha, owner) VALUES (gen_random_uuid(), 'workflow_run', 11, 70, 'failed', 1, %s, %s, %s,"
            " %s, %s)",
            (AT, AT if closed else None, 2 if closed else None, head, login or self.login),
        )

    def request(self, origin: str, at: datetime, head: str = A) -> None:
        user = origin == "api"
        self.owner.execute(
            "INSERT INTO hub.merge_request (id, org_id, wg_id, repo, number, base, head_sha, actor_kind, actor_id,"
            " grant_id, origin, idempotency_key, state, merge_sha, created_at, updated_at, ended_at)"
            " VALUES (%s, %s, %s, %s, 7, 'develop', %s, %s, %s, %s, %s, 'invented-key', 'merged', %s, %s, %s, %s)",
            (
                uuid7(),
                self.org,
                self.wg,
                self.name,
                head,
                "user" if user else "hub",
                uuid7() if user else None,
                uuid7() if user else None,
                origin,
                C,
                at,
                at,
                at,
            ),
        )

    def details(self) -> list[dict[str, Any]]:
        """The result as a session of the default workgroup reads it, but the first day of a repository (`begun`)."""
        return [detail for detail in self.rows() if detail["event"] != "begun"]

    def rows(self) -> list[dict[str, Any]]:
        """Every row of the workgroup with the keys `list_audit` keeps."""
        rows = self.owner.execute(
            "SELECT detail FROM hub.audit WHERE wg_id = %s AND action = 'pr.parity' ORDER BY seq", (self.wg,)
        ).fetchall()
        found = [reads.detail_entries(row[0]) for row in rows]
        assert found == [row[0] for row in rows], "list_audit cuts a detail"
        return found


def _pass(pool: Pool, now: datetime, enabled: frozenset[str] = SWITCHES) -> dict[str, int]:
    switches = features.Switches("local", enabled)
    return parity_store.run(SimpleNamespace(pool=pool, clock=lambda: now, config=SimpleNamespace(features=switches)))


@pytest.fixture(autouse=True)
def _chains(monkeypatch: pytest.MonkeyPatch) -> None:
    """The invented repositories have the full release path; the others keep their own."""
    chain = routes.Chain.of(("develop", "staging", "main"))
    known = {**jobs.chains(), OWN: chain, "invented-org/invented-other": chain, BACKEND: chain}
    monkeypatch.setattr(jobs, "chains", lambda: known)


@pytest.fixture(autouse=True)
def _led(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> None:
    """The hub always led, but in the test of that itself."""
    if request.function is not test_the_starts_of_the_hub_its_reasons_and_the_setting_say_when_it_led:
        monkeypatch.setattr(parity_led.Leading, "of", lambda *_: parity_waits.ALWAYS)


@pytest.fixture
def scene(migrated_db: HubDatabase, owner: Any, writer: Any) -> Callable[[str], Scene]:
    return lambda name: Scene(migrated_db, owner, writer, name)


def _cases(details: list[dict[str, Any]]) -> set[tuple[str, str, str]]:
    return {(d["kind"], d["result"], d["cause"]) for d in details if d["event"] == "counted" and d["cases"] == 1}


Build = Callable[[Scene], None]
APP = "invented-app[bot]"
YESTERDAY = AT - timedelta(hours=11)
"""Before the compared day, so what happened then is no case of it."""


def _steps(*steps: Callable[[Scene], object]) -> Build:
    def build(scene: Scene) -> None:
        for step in steps:
            step(scene)

    return build


AGREEMENTS: dict[str, tuple[str, Build, set[tuple[str, str, str]]]] = {
    "a review at the head": (
        OWN,
        _steps(lambda s: s.intent("review_1"), lambda s: s.review(1, _at(30))),
        {("review_1", "agree", "matched")},
    ),
    "the coordinator's jobs": (
        OWN,
        _steps(
            *(lambda s, k=k: s.intent(k) for k in ("review_2", "fix_review", "fix_checks", "conflict")),
            *(lambda s, k=k: s.job(k, _at(5)) for k in ("review_2", "fix_review", "fix_checks", "conflict")),
        ),
        {(kind, "agree", "matched") for kind in ("review_2", "fix_review", "fix_checks", "conflict")},
    ),
    "an auto-fix order of the conflict": (
        OWN,
        _steps(lambda s: s.intent("conflict"), lambda s: s.fix(_at(5))),
        {("conflict", "agree", "matched")},
    ),
    "a start another path sent": (
        OWN,
        _steps(lambda s: s.intent("ci_dispatch"), lambda s: s.run(1, _at(1), _at(9))),
        {("ci_dispatch", "agree", "matched")},
    ),
    "a start and its recovery the hub sent itself": (
        OWN,
        _steps(
            lambda s: s.intent("ci_dispatch", AT, "claimed", "done", mode="live", records="true"),
            lambda s: s.intent("ci_recover", _at(11), "claimed", "done", mode="live", records="true"),
            lambda s: s.run(1, _at(1), _at(9)),
            lambda s: s.run(2, _at(12), _at(19)),
        ),
        {("ci_dispatch", "agree", "own_write"), ("ci_recover", "agree", "own_write")},
    ),
    "a re-run": (
        OWN,
        _steps(
            lambda s: s.intent("ci_rerun"),
            lambda s: s.run(1, _at(-20), _at(-10), "failure", event="pull_request"),
            lambda s: s.run(1, _at(-20), _at(9), attempt=2, event="pull_request"),
        ),
        {("ci_rerun", "agree", "matched")},
    ),
    "a cancelled run of the head it left": (
        OWN,
        _steps(
            lambda s: s.move(AT),
            lambda s: s.intent("ci_cancel", _at(1), reason="head_moved"),
            lambda s: s.run(1, _at(-5), _at(2), "cancelled", event="pull_request"),
        ),
        {("ci_cancel", "agree", "matched")},
    ),
    "the hub's own Ready beside the planner's record": (
        OWN,
        _steps(
            lambda s: s.intent("ready"),
            lambda s: s.intent("ready", _at(0.5), "claimed", "done", mode="hub"),
            lambda s: s.change("draft", _at(1), "true", "false"),
        ),
        {("ready", "agree", "own_write")},
    ),
    "a hold another path wrote": (
        OWN,
        _steps(lambda s: s.intent("draft_hold"), lambda s: s.change("draft", _at(1), "false", "true")),
        {("draft_hold", "agree", "matched")},
    ),
    "the merge of the head": (
        AGENT,
        _steps(
            lambda s: s.intent("merge_request", needs_person="false"),
            lambda s: s.request("auto_merge", _at(1)),
            lambda s: s.merge(_at(2)),
        ),
        {("merge_request", "agree", "matched")},
    ),
    "the merge the hand-over asked for": (
        AGENT,
        _steps(
            lambda s: s.intent("merge_request", needs_person="false"),
            lambda s: s.request("coordinator", _at(1)),
            lambda s: s.merge(_at(2)),
        ),
        {("merge_request", "agree", "own_write")},
    ),
}
EXPLAINED: dict[str, tuple[str, Build, set[tuple[str, str, str]]]] = {
    "head_left": (
        OWN,
        _steps(lambda s: s.job(None, AT), lambda s: s.intent("review_1"), lambda s: s.move(_at(30))),
        {("review_1", "explained", "head_left")},
    ),
    "stale": (
        OWN,
        _steps(lambda s: s.intent("ready", AT, "stale", mode="hub")),
        {("ready", "explained", "stale")},
    ),
    "state_ended": (
        OWN,
        _steps(
            lambda s: s.job(None, AT),
            lambda s: s.intent("review_1"),
            lambda s: s.change("mergeable", _at(10), "clean", "conflict"),
            lambda s: s.seen("conflict", _at(10.5)),
        ),
        {("review_1", "explained", "state_ended"), ("status", "not_judged", "no_counterpart")},
    ),
    "start_repeated": (
        OWN,
        _steps(
            lambda s: s.intent("ci_dispatch", AT, "claimed", "refused:limited_github_403", mode="live", records="true"),
            lambda s: s.intent("ci_recover", _at(90), "claimed", "done", mode="live", records="true"),
            lambda s: s.run(1, _at(91), _at(99)),
        ),
        {("ci_dispatch", "explained", "start_repeated"), ("ci_recover", "agree", "own_write")},
    ),
    "coordinator_waited": (
        OWN,
        _steps(
            lambda s: s.job(None, AT, reason="work_running"),
            lambda s: s.intent("review_1"),
            lambda s: s.job(None, _at(9), reason="no_change_yet"),
            lambda s: s.move(_at(61)),
        ),
        {("review_1", "explained", "coordinator_waited")},
    ),
    "hold_recorded": (
        OWN,
        _steps(lambda s: s.intent("draft_hold")),
        {("draft_hold", "explained", "hold_recorded")},
    ),
    "nothing_to_cancel": (
        OWN,
        _steps(
            lambda s: s.move(AT),
            lambda s: s.intent("ci_cancel", _at(1)),
            lambda s: s.run(1, _at(-20), _at(-10), event="pull_request"),
        ),
        {("ci_cancel", "explained", "nothing_to_cancel")},
    ),
    "run_starter": (
        OWN,
        _steps(
            lambda s: s.intent("ci_dispatch", _at(-6)),
            lambda s: s.move(AT),
            lambda s: s.intent("ci_cancel", _at(1)),
            lambda s: s.run(1, _at(-5), _at(5)),
        ),
        {("ci_dispatch", "agree", "matched"), ("ci_cancel", "explained", "run_starter")},
    ),
    "needs_person": (
        OWN,
        _steps(lambda s: s.intent("merge_request", needs_person="true")),
        {("merge_request", "explained", "needs_person")},
    ),
    "run_shared": (
        OWN,
        _steps(
            lambda s: s.intent("ci_rerun"),
            lambda s: s.run(1, _at(-20), _at(-10), "failure", event="pull_request", numbers="{7,8}"),
        ),
        {("ci_rerun", "explained", "run_shared")},
    ),
    "ordered_before": (
        AGENT,
        _steps(
            lambda s: s.seen("light_pending"),
            lambda s: s.review(1, YESTERDAY),
            lambda s: s.run(1, _at(-40), _at(-5), event="pull_request"),
            lambda s: s.job("review_2", _at(-13)),
            lambda s: s.job(None, _at(-11), step="review_2"),  # a session got it
            lambda s: s.job(None, _at(-10.9), step="review_2", reason="turn_open"),
            lambda s: s.job(None, _at(-5.5), step="review_2", reason="review_running"),
            lambda s: s.intent("review_2"),
            lambda s: s.request("merge_order", _at(0.2)),
            lambda s: s.merge(_at(0.2)),
            lambda s: s.job(None, _at(1), step="review_2", reason="turn_open"),
            lambda s: s.closed(_at(2.7)),
        ),
        {
            ("review_2", "explained", "ordered_before"),
            ("review_2", "explained", "light_not_green"),
            ("merge_request", "explained", "person_merge"),
        },
    ),
    "review_carried": (
        OWN,
        _steps(lambda s: s.job(None, AT), lambda s: s.intent("review_1"), lambda s: s.carried(1, _at(1))),
        {("review_1", "explained", "review_carried")},
    ),
    "release_step": (
        OWN,
        _steps(
            lambda s: s.owner.execute("UPDATE hub.core_pull SET base = 'staging', head = 'develop'"),
            lambda s: s.review(1, _at(-30)),
            lambda s: s.run(1, _at(-20), _at(-10)),
            lambda s: s.run(1, _at(-20), _at(-5), attempt=2),
            lambda s: s.run(2, _at(-4), _at(2), "cancelled", event="pull_request"),
            lambda s: s.move(AT),
        ),
        {(kind, "explained", "release_step") for kind in ("review_1", "ci_dispatch", "ci_rerun", "ci_cancel")},
    ),
    "off_route": (
        OWN,
        _steps(
            lambda s: s.owner.execute("UPDATE hub.core_pull SET base = 'another-feature'"),
            lambda s: s.unseen(),
            lambda s: s.seen("not_a_route_of_the_chain"),
            lambda s: s.review(1, _at(-30)),
            lambda s: s.job("fix_checks", _at(-25)),
            lambda s: s.run(1, _at(-20), _at(-10)),
        ),
        {(kind, "explained", "off_route") for kind in ("review_1", "fix_checks", "ci_dispatch")},
    ),
    "fork_head": (
        OWN,
        _steps(
            lambda s: s.owner.execute("UPDATE hub.core_pull_facts SET facts = jsonb_set(facts, '{fork}', 'true')"),
            # the fork's own branch of that name is no release step
            lambda s: s.owner.execute("UPDATE hub.core_pull SET head = 'develop'"),
            lambda s: s.review(1, _at(-30)),
            lambda s: s.job("fix_checks", _at(-25)),
            lambda s: s.run(1, _at(-20), _at(-10)),
            lambda s: s.run(1, _at(-20), _at(-5), attempt=2),
            lambda s: s.run(2, _at(-4), _at(2), "cancelled", event="pull_request"),
            lambda s: s.move(AT),
        ),
        {
            ("review_1", "unexplained", "no_intent"),
            *((kind, "explained", "fork_head") for kind in ("fix_checks", "ci_dispatch", "ci_rerun", "ci_cancel")),
        },
    ),
    "measured_pull": (
        OWN,
        _steps(lambda s: s.measured(), lambda s: s.review(1, AT)),
        {("review_1", "explained", "measured_pull")},
    ),
    "light_not_green": (
        OWN,
        _steps(
            lambda s: s.seen("light_pending"),
            lambda s: s.review(1, YESTERDAY),
            lambda s: s.run(1, _at(-20), _at(10), event="pull_request"),
            lambda s: s.review(2, AT),
        ),
        {("review_2", "explained", "light_not_green")},
    ),
    "person_retry": (
        AGENT,
        _steps(
            lambda s: s.intent("ci_dispatch"),
            lambda s: s.run(1, _at(1), _at(9), "failure"),
            lambda s: s.run(1, _at(1), _at(30), attempt=2),
            lambda s: s.run(2, _at(40), _at(50)),
        ),
        {
            ("ci_dispatch", "agree", "matched"),
            ("ci_rerun", "explained", "person_retry"),
            ("ci_recover", "explained", "person_retry"),
        },
    ),
    "person_draft": (
        OWN,
        _steps(
            lambda s: s.change("draft", _at(1), "false", "true"),
            lambda s: s.mirrored("converted_to_draft", AT),
        ),
        {("draft_hold", "explained", "person_draft")},
    ),
    "person_ready": (
        OWN,
        _steps(
            lambda s: s.change("draft", _at(1), "true", "false"),
            lambda s: s.mirrored("ready_for_review", AT),
        ),
        {("ready", "explained", "person_ready")},
    ),
    "person_merge": (
        AGENT,
        _steps(lambda s: s.request("merge_order", AT), lambda s: s.merge(_at(1))),
        {("merge_request", "explained", "person_merge")},
    ),
}
UNEXPLAINED: dict[str, tuple[str, Build, set[tuple[str, str, str]]]] = {
    "an order nobody gave": (
        OWN,
        _steps(lambda s: s.job(None, AT), lambda s: s.intent("review_1"), lambda s: s.move(_at(61))),
        {("review_1", "unexplained", "nothing_followed")},
    ),
    "a job without an intent": (
        AGENT,
        _steps(
            lambda s: s.seen("light_failed"),
            lambda s: s.review(1, YESTERDAY),
            lambda s: s.run(1, _at(-40), _at(-30), "failure", event="pull_request"),
            lambda s: s.job("fix_checks", AT),
        ),
        {("fix_checks", "unexplained", "no_intent")},
    ),
    "a review without an intent": (
        OWN,
        _steps(
            lambda s: s.seen("review2_missing"),
            lambda s: s.review(1, YESTERDAY),
            lambda s: s.run(1, _at(-40), _at(-30), event="pull_request"),
            lambda s: s.review(2, AT),
        ),
        {("review_2", "unexplained", "no_intent")},
    ),
    "a start nothing followed": (
        OWN,
        _steps(lambda s: s.intent("ci_dispatch", AT, "claimed", "done", mode="live", records="true")),
        {("ci_dispatch", "unexplained", "nothing_followed")},
    ),
    "a start GitHub refused": (
        OWN,
        _steps(
            lambda s: s.intent("ci_dispatch", AT, "claimed", "refused:github_422", mode="live", records="true"),
            lambda s: s.move(_at(5)),
        ),
        {("ci_dispatch", "unexplained", "write_failed")},
    ),
    "starts without an intent": (
        OWN,
        _steps(
            lambda s: s.seen("light_missing"),
            lambda s: s.review(1, YESTERDAY),
            lambda s: s.run(1, _at(1), _at(9)),
            lambda s: s.run(2, _at(20), _at(29)),
        ),
        {("ci_dispatch", "unexplained", "no_intent"), ("ci_recover", "not_judged", "starter_not_kept")},
    ),
    "a start of one of two workflows": (
        AGENT,
        _steps(lambda s: s.intent("ci_dispatch"), lambda s: s.run(1, _at(1), _at(9), files=AGENT_FLOWS[:1])),
        {("ci_dispatch", "unexplained", "partly_followed")},
    ),
    "a cancel that left a run going": (
        AGENT,
        _steps(
            lambda s: s.move(AT),
            lambda s: s.intent("ci_cancel", _at(1)),
            lambda s: s.run(1, _at(-5), _at(2), "cancelled", event="pull_request", files=AGENT_FLOWS[:1]),
            lambda s: s.run(1, _at(-5), _at(9), event="pull_request", files=AGENT_FLOWS[1:]),
        ),
        {("ci_cancel", "unexplained", "partly_followed")},
    ),
    "a run that went on after its cancel": (
        OWN,
        _steps(
            lambda s: s.move(AT),
            lambda s: s.intent("ci_cancel", _at(1)),
            lambda s: s.run(1, _at(-5), _at(20), event="pull_request"),
        ),
        {("ci_cancel", "unexplained", "nothing_followed")},
    ),
    "a cancelled run of a left head without an intent": (
        OWN,
        _steps(
            lambda s: s.move(AT),
            lambda s: s.run(1, _at(-5), _at(5), "cancelled", event="pull_request"),
        ),
        {("ci_cancel", "unexplained", "no_intent")},
    ),
    "a hold and a Ready of an app without an intent": (
        OWN,
        _steps(
            lambda s: s.change("draft", _at(1), "false", "true"),
            lambda s: s.change("draft", _at(20), "true", "false"),
            lambda s: s.mirrored("converted_to_draft", AT, APP),
            lambda s: s.event("ready_for_review", _at(19), APP),
        ),
        {("draft_hold", "unexplained", "no_intent"), ("ready", "unexplained", "no_intent")},
    ),
    "a merge of the hub without an intent": (
        AGENT,
        _steps(
            lambda s: s.request("auto_merge", AT),
            lambda s: s.merge(_at(1)),
            lambda s: s.mirrored(merged_by="dev-one"),
        ),
        {("merge_request", "unexplained", "no_intent")},
    ),
    "a merge a person ordered of a head whose light checks never ran": (
        AGENT,
        _steps(
            lambda s: s.intent("merge_request", needs_person="false"),
            lambda s: s.request("merge_order", _at(1)),
            lambda s: s.merge(_at(2), green=False),
        ),
        {("merge_request", "unexplained", "merged_not_green"), ("merge_request", "not_judged", "merge_counted")},
    ),
    "a merge that never came": (
        OWN,
        _steps(lambda s: s.intent("merge_request", needs_person="false")),
        {("merge_request", "unexplained", "nothing_followed")},
    ),
}
RED: dict[str, Any] = {"conclusion": "failure", "event": "pull_request"}
"""A red run of a push, and a cancelled one."""
GONE: dict[str, Any] = {"conclusion": "cancelled", "event": "pull_request"}
NOT_JUDGED: dict[str, tuple[str, Build, set[tuple[str, str, str]]]] = {
    "merge_counted": (
        OWN,
        _steps(
            lambda s: s.intent("merge_request", needs_person="false"),
            lambda s: s.run(1, _at(-20), _at(-10), **RED),
            lambda s: s.merge(_at(2), green=False),
        ),
        {("merge_request", "not_judged", "merge_counted"), ("merge_request", "unexplained", "merged_not_green")},
    ),
    "owner_not_kept": (
        OWN,
        _steps(
            lambda s: s.intent("ci_rerun"),
            lambda s: s.run(1, _at(-20), _at(-10), **RED),
            lambda s: s.beside(closed=_at(30)),
        ),
        {("ci_rerun", "not_judged", "owner_not_kept")},
    ),
    "event_not_kept": (
        OWN,
        _steps(
            lambda s: s.intent("ci_dispatch", _at(-90)),
            lambda s: s.run(1, _at(-89), _at(5), "cancelled", event=None),
            lambda s: s.move(AT),
        ),
        {(kind, "not_judged", "event_not_kept") for kind in ("ci_dispatch", "ci_cancel")},
    ),
    "send_back_not_kept": (
        OWN,
        _steps(
            lambda s: s.seen("held:draft_hold:held"),
            lambda s: s.change("draft", AT, "false", "true"),
            lambda s: s.mirrored("converted_to_draft", AT, APP),
        ),
        {("draft_hold", "not_judged", "send_back_not_kept")},
    ),
    "planner_silent": (
        OWN,
        _steps(lambda s: s.unseen(), lambda s: s.review(1, AT)),
        {("review_1", "not_judged", "planner_silent")},
    ),
    "planner_waited": (
        OWN,
        _steps(lambda s: s.unseen(), lambda s: s.seen("held:label"), lambda s: s.review(1, AT)),
        {("review_1", "not_judged", "planner_waited")},
    ),
    "route_not_kept": (
        OWN,
        _steps(
            lambda s: s.owner.execute("UPDATE hub.core_pull SET base = 'another-feature'"), lambda s: s.review(1, AT)
        ),
        {("review_1", "not_judged", "route_not_kept")},
    ),
    "state_not_kept": (
        OWN,
        _steps(*(lambda s, k=k: s.job(k, AT) for k in ("fix_review", "fix_checks", "conflict", "review_2"))),
        {
            *((kind, "not_judged", "state_not_kept") for kind in ("fix_review", "fix_checks", "conflict")),
            ("review_2", "not_judged", "planner_waited"),
        },
    ),
    "recorded_once": (
        OWN,
        _steps(
            lambda s: s.job(None, AT),
            lambda s: s.intent("fix_checks"),
            lambda s: s.change("closed", _at(70), "open", "closed"),
            lambda s: s.change("reopened", _at(80), "closed", "open"),
            lambda s: s.job("fix_checks", _at(90)),
        ),
        {("fix_checks", "unexplained", "nothing_followed"), ("fix_checks", "not_judged", "recorded_once")},
    ),
    "came_late": (
        OWN,
        _steps(
            lambda s: s.intent("ci_rerun"),
            lambda s: s.run(1, _at(-20), _at(-10), "failure", event="pull_request"),
            lambda s: s.move(_at(70)),
            lambda s: s.run(1, _at(-20), _at(300), attempt=2, event="pull_request"),
        ),
        {("ci_rerun", "not_judged", "came_late")},
    ),
    "no_counterpart": (
        OWN,
        _steps(lambda s: s.intent("status", description="assessment_pending")),
        {("status", "not_judged", "no_counterpart")},
    ),
    "reason_not_kept": (
        OWN,
        _steps(lambda s: s.intent("ask", reason="ci_lost")),
        {("ask", "not_judged", "reason_not_kept")},
    ),
    "approver_not_kept": (
        OWN,
        _steps(lambda s: s.intent("ci_approve")),
        {("ci_approve", "not_judged", "approver_not_kept")},
    ),
    "mirror_not_current": (
        OWN,
        _steps(lambda s: s.intent("ci_dispatch"), lambda s: s.unmirrored()),
        {("ci_dispatch", "not_judged", "mirror_not_current")},
    ),
    "no_light_workflows": (
        OWN,
        _steps(
            lambda s: s.intent("ci_dispatch"), lambda s: s.owner.execute("UPDATE hub.core_pull_facts SET facts = '{}'")
        ),
        {("ci_dispatch", "not_judged", "no_light_workflows")},
    ),
    "no_coordinator": (
        OWN,
        _steps(lambda s: s.intent("fix_review")),
        {("fix_review", "not_judged", "no_coordinator")},
    ),
    "between_passes": (
        AGENT,
        _steps(
            lambda s: s.intent("ready", _at(-1)),
            lambda s: s.change("draft", AT, "true", "false"),
            lambda s: s.request("auto_merge", _at(0.2)),
            lambda s: s.merge(_at(0.5)),
        ),
        {("ready", "agree", "matched"), ("merge_request", "not_judged", "between_passes")},
    ),
    "canceller_not_kept": (
        OWN,
        _steps(lambda s: s.run(1, _at(-5), _at(5), "cancelled", event="pull_request")),
        {("ci_cancel", "not_judged", "canceller_not_kept")},
    ),
    "starter_not_kept": (
        OWN,
        _steps(
            lambda s: s.run(1, _at(-20), _at(-9)),
            lambda s: s.run(1, _at(-20), _at(9), attempt=2),
            lambda s: s.run(2, _at(20), _at(29)),
        ),
        {(kind, "not_judged", "starter_not_kept") for kind in ("ci_dispatch", "ci_rerun", "ci_recover")},
    ),
    "actor_not_kept": (
        OWN,
        _steps(
            lambda s: s.change("draft", _at(1), "false", "true"),
            lambda s: s.change("draft", _at(20), "true", "false"),
            lambda s: s.mirrored("ready_for_review", _at(9)),
            lambda s: s.merge(_at(40)),
        ),
        {(kind, "not_judged", "actor_not_kept") for kind in ("draft_hold", "ready", "merge_request")},
    ),
}
LIVE: dict[str, Any] = {"mode": "live", "records": "true"}
OWN_OUTCOME: dict[str, tuple[str, Build, set[tuple[str, str, str]]]] = {
    "a stale Ready before the one that was sent": (
        OWN,
        _steps(
            lambda s: s.intent("ready"),
            lambda s: s.intent("ready", _at(0.5), "stale", mode="hub"),
            lambda s: s.intent("ready", _at(5), "claimed", "done", mode="hub"),
            lambda s: s.change("draft", _at(6), "true", "false"),
        ),
        {("ready", "explained", "stale"), ("ready", "agree", "own_write")},
    ),
    "a throttled Ready before the one that was sent": (
        OWN,
        _steps(
            lambda s: s.intent("ready", AT, "claimed", "refused:unsent_throttled", mode="hub"),
            lambda s: s.intent("ready", _at(5), "claimed", "done", mode="hub"),
            lambda s: s.change("draft", _at(6), "true", "false"),
        ),
        {("ready", "unexplained", "write_failed"), ("ready", "agree", "own_write")},
    ),
    "a person's Ready after a refused one of the hub": (
        OWN,
        _steps(
            lambda s: s.intent("ready", AT, "claimed", "refused:github_422", mode="hub"),
            lambda s: s.change("draft", _at(6), "true", "false"),
            lambda s: s.mirrored("ready_for_review", _at(5)),
        ),
        {("ready", "unexplained", "write_failed"), ("ready", "explained", "person_ready")},
    ),
    "a Ready of another path the planner recorded after a refused one of the hub": (
        OWN,
        _steps(
            lambda s: s.intent("ready"),
            lambda s: s.intent("ready", _at(0.5), "claimed", "refused:github_422", mode="hub"),
            lambda s: s.change("draft", _at(6), "true", "false"),
        ),
        {("ready", "unexplained", "write_failed"), ("ready", "agree", "matched")},
    ),
    "a refused Ready beside the planner's record": (
        OWN,
        _steps(
            lambda s: s.intent("ready"),
            lambda s: s.intent("ready", _at(0.5), "claimed", "refused:github_422", mode="hub"),
        ),
        {("ready", "unexplained", "write_failed")},
    ),
    "a person's Ready long before the hub's own": (
        OWN,
        _steps(
            lambda s: s.change("draft", _at(1), "true", "false"),
            lambda s: s.mirrored("ready_for_review", _at(1)),
            lambda s: s.change("draft", _at(20), "false", "true"),
            lambda s: s.event("converted_to_draft", _at(20), APP),
            lambda s: s.intent("ready", _at(30), "claimed", "done", mode="hub"),
            lambda s: s.change("draft", _at(31), "true", "false"),
        ),
        {
            ("ready", "explained", "person_ready"),
            ("draft_hold", "unexplained", "no_intent"),
            ("ready", "agree", "own_write"),
        },
    ),
    "a stale start before the one that was sent": (
        OWN,
        _steps(
            lambda s: s.intent("ci_dispatch", AT, "stale", **LIVE),
            lambda s: s.intent("ci_dispatch", _at(5), "claimed", "done", **LIVE),
            lambda s: s.run(1, _at(6), _at(9)),
        ),
        {("ci_dispatch", "explained", "stale"), ("ci_dispatch", "agree", "own_write")},
    ),
    "a start of another path after a refused one of the hub": (
        OWN,
        _steps(
            lambda s: s.intent("ci_dispatch", AT, "claimed", "refused:github_422", **LIVE),
            lambda s: s.run(1, _at(20), _at(29)),
        ),
        {("ci_dispatch", "unexplained", "write_failed")},
    ),
    "a stale Ready right before the planner recorded one nobody carried out": (
        OWN,
        _steps(
            lambda s: s.intent("ready", _at(-2), "claimed", "stale", mode="hub"),
            lambda s: s.intent("ready"),
        ),
        {("ready", "explained", "stale"), ("ready", "unexplained", "nothing_followed")},
    ),
    "a stale re-run before the one that was sent": (
        OWN,
        _steps(
            lambda s: s.intent("ci_rerun", AT, "stale", mode="live"),
            lambda s: s.intent("ci_rerun", _at(5), "claimed", "done", mode="live"),
            lambda s: s.run(1, _at(-20), _at(-10), "failure", event="pull_request"),
            lambda s: s.run(1, _at(-20), _at(9), attempt=2, event="pull_request"),
        ),
        {("ci_rerun", "explained", "stale"), ("ci_rerun", "agree", "own_write")},
    ),
    "a re-run of another path after a refused one of the hub": (
        OWN,
        _steps(
            lambda s: s.intent("ci_rerun", AT, "claimed", "refused:github_403", mode="live"),
            lambda s: s.run(1, _at(-20), _at(9), attempt=2, event="pull_request"),
        ),
        {("ci_rerun", "unexplained", "write_failed"), ("ci_rerun", "not_judged", "starter_not_kept")},
    ),
    "a cancel of another path after a refused one of the hub": (
        OWN,
        _steps(
            lambda s: s.move(AT),
            lambda s: s.intent("ci_cancel", _at(1), "claimed", "refused:github_403", mode="live"),
            lambda s: s.run(1, _at(-5), _at(5), "cancelled", event="pull_request"),
        ),
        {("ci_cancel", "unexplained", "write_failed"), ("ci_cancel", "unexplained", "no_intent")},
    ),
}
"""An intent whose write by the hub ended is judged by that end; only one that was carried out stands for a fact."""


def _merged(green: float) -> Build:
    """A merge of the hub without a Review 2, which follows it (ADR-1153); the light checks ended at `green`, and the
    planner saw it in its next pass."""
    return _steps(
        lambda s: s.seen("light_pending"),
        lambda s: s.seen("merge_allowed", _at(green + 0.1)),
        lambda s: s.review(1, YESTERDAY),
        lambda s: s.run(1, _at(-30), _at(green), event="pull_request"),
        lambda s: s.request("auto_merge", AT),
        lambda s: s.merge(AT),
        lambda s: s.review(2, _at(15)),
    )


STATUS = ("status", "not_judged", "no_counterpart")
"""The case of a status the planner recorded on the day."""


def _refused(status: str, *steps: Callable[[Scene], object]) -> Build:
    """A merge of the hub at `AT` that the planner's status had refused since the day before."""
    return _steps(lambda s: s.seen(status), *steps, lambda s: s.request("auto_merge", AT), lambda s: s.merge(AT))


def _undone(*steps: Callable[[Scene], object], kind: str = "review_1") -> Build:
    """An order nothing answered in the hour its head stood on, after `steps`."""
    return _steps(*steps, lambda s: s.intent(kind), lambda s: s.move(_at(61)))


PROVEN: dict[str, tuple[str, Build, set[tuple[str, str, str]]]] = {
    "an order after the pull request was handed back": (
        OWN,
        _undone(lambda s: s.job(None, _at(-20)), lambda s: s.job(None, _at(-10), step="handed_back", number=7)),
        {("review_1", "not_judged", "no_coordinator")},
    ),
    "an order after the mode of the task was switched off": (
        OWN,
        _undone(lambda s: s.job(None, _at(-20)), lambda s: s.off(_at(-10))),
        {("review_1", "not_judged", "no_coordinator")},
    ),
    "an order after another mode of the task was switched off": (
        OWN,
        _undone(lambda s: s.job(None, _at(-20)), lambda s: s.off(_at(-10), "invented")),
        {("review_1", "unexplained", "nothing_followed")},
    ),
    "an order after the task was closed": (
        OWN,
        _undone(lambda s: s.job(None, _at(-20)), lambda s: s.closed(_at(-10))),
        {("review_1", "not_judged", "no_coordinator")},
    ),
    "an order of a pull request another task is responsible for": (
        OWN,
        _undone(lambda s: s.job(None, AT), lambda s: s.other_task("coordinator")),
        # until the other task's link this one drove it, and one of both did from then on
        {("review_1", "unexplained", "nothing_followed")},
    ),
    "an order of a pull request a task without the mode is responsible for": (
        OWN,
        _undone(lambda s: s.job(None, AT), lambda s: s.other_task("invented")),
        {("review_1", "unexplained", "nothing_followed")},
    ),
    "a fix while a question to a person was open": (
        OWN,
        _undone(lambda s: s.job(None, AT, step="asked", reason="person_asked"), kind="fix_checks"),
        {("fix_checks", "not_judged", "reason_not_kept")},
    ),
    "an order after a wait that ended": (
        OWN,
        _undone(lambda s: s.job(None, AT, reason="work_running"), lambda s: s.job(None, _at(9))),
        {("review_1", "unexplained", "nothing_followed")},
    ),
    "an order after the mode of the task was off for two minutes": (
        OWN,
        _undone(
            lambda s: s.job(None, AT, reason="work_running"),
            lambda s: s.off(_at(3)),
            lambda s: s.job(None, _at(5)),
        ),
        {("review_1", "unexplained", "nothing_followed")},
    ),
    "an order of a pull request the coordinator drove from five minutes later on": (
        OWN,
        _undone(lambda s: s.job(None, _at(5))),
        {("review_1", "unexplained", "nothing_followed")},
    ),
    "a job right before a short reopening": (
        OWN,
        _steps(
            lambda s: s.intent("review_1"),
            lambda s: s.job("review_1", _at(70)),
            lambda s: s.change("closed", _at(70 + 1 / 6), "open", "closed"),
            lambda s: s.change("reopened", _at(70 + 2 / 3), "closed", "open"),
        ),
        {("review_1", "agree", "matched")},
    ),
    "a job right after a short reopening": (
        OWN,
        _steps(
            lambda s: s.job(None, AT),
            lambda s: s.intent("review_1"),
            lambda s: s.change("closed", _at(70), "open", "closed"),
            lambda s: s.change("reopened", _at(70.5), "closed", "open"),
            lambda s: s.job("review_1", _at(70.6)),
        ),
        {("review_1", "unexplained", "nothing_followed"), ("review_1", "not_judged", "recorded_once")},
    ),
    "a review carried over after a long reopening": (
        OWN,
        _steps(
            lambda s: s.job(None, AT),
            lambda s: s.intent("review_1"),
            lambda s: s.change("closed", _at(70), "open", "closed"),
            lambda s: s.change("reopened", _at(80), "closed", "open"),
            lambda s: s.carried(1, _at(90)),
        ),
        {("review_1", "unexplained", "nothing_followed")},
    ),
    "a review carried over after the planner recorded it again": (
        OWN,
        _steps(
            lambda s: s.job(None, AT),
            lambda s: s.intent("review_1"),
            lambda s: s.intent("review_1", _at(20)),
            lambda s: s.carried(1, _at(30)),
        ),
        {("review_1", "unexplained", "nothing_followed"), ("review_1", "explained", "review_carried")},
    ),
    "a repeated start whose workflows began more than an hour apart": (
        AGENT,
        _steps(
            lambda s: s.intent("ci_dispatch", AT, "claimed", "refused:again_github_502", mode="live"),
            lambda s: s.intent("ci_dispatch", _at(30), "claimed", "done", mode="live"),
            lambda s: s.run(1, _at(1), _at(9), files=AGENT_FLOWS[:1]),
            lambda s: s.run(2, _at(75), _at(79), files=AGENT_FLOWS[1:]),
        ),
        {
            ("ci_dispatch", "explained", "start_repeated"),
            ("ci_dispatch", "unexplained", "partly_followed"),
            ("ci_recover", "explained", "person_retry"),
        },
    ),
    "somebody's start between the record and the claim of the hub's own": (
        OWN,
        _steps(
            lambda s: s.intent("ci_dispatch", AT, "claimed", "done", ran=_at(10), mode="live"),
            lambda s: s.run(1, _at(2), _at(9)),
            lambda s: s.run(2, _at(10.1), _at(19)),
        ),
        {("ci_dispatch", "agree", "own_write"), ("ci_dispatch", "not_judged", "starter_not_kept")},
    ),
    "a run started and cancelled long after the cancel": (
        OWN,
        _steps(
            lambda s: s.move(AT),
            lambda s: s.intent("ci_cancel", _at(1)),
            lambda s: s.run(1, _at(11), _at(20), **GONE),
        ),
        {("ci_cancel", "explained", "nothing_to_cancel"), ("ci_cancel", "not_judged", "canceller_not_kept")},
    ),
    "two red runs of which one was re-run too late and the other one never": (
        OWN,
        _steps(
            lambda s: s.intent("ci_rerun"),
            lambda s: s.run(1, _at(-20), _at(-10), **RED),
            lambda s: s.run(2, _at(-19), _at(-9), **RED),
            lambda s: s.move(_at(70)),
            lambda s: s.run(1, _at(-20), _at(300), attempt=2, event="pull_request"),
        ),
        {("ci_rerun", "unexplained", "partly_followed")},
    ),
    "a start before the hub's own, which was stale": (
        OWN,
        _steps(
            lambda s: s.seen("light_missing"),
            lambda s: s.review(1, YESTERDAY),
            lambda s: s.run(1, _at(5), _at(9)),
            lambda s: s.intent("ci_dispatch", _at(10), "stale", **LIVE),
        ),
        {("ci_dispatch", "not_judged", "starter_not_kept"), ("ci_dispatch", "explained", "stale")},
    ),
    "the hub's own Ready after a reopening the planner's record is from before": (
        OWN,
        _steps(
            lambda s: s.intent("ready"),
            lambda s: s.change("closed", _at(70), "open", "closed"),
            lambda s: s.change("reopened", _at(80), "closed", "open"),
            lambda s: s.intent("ready", _at(90), "claimed", "done", mode="hub"),
            lambda s: s.change("draft", _at(91), "true", "false"),
        ),
        {("ready", "unexplained", "nothing_followed"), ("ready", "agree", "own_write")},
    ),
    "a re-run beside a red run of two pull requests": (
        OWN,
        _steps(
            lambda s: s.intent("ci_rerun"),
            lambda s: s.run(1, _at(-20), _at(-10), **RED),
            lambda s: s.run(1, _at(-20), _at(9), attempt=2, event="pull_request"),
            lambda s: s.run(2, _at(-19), _at(-9), **RED, numbers="{7,8}"),
        ),
        {("ci_rerun", "agree", "matched")},
    ),
    "a cancel of a run of two pull requests": (
        OWN,
        _steps(
            lambda s: s.move(AT),
            lambda s: s.intent("ci_cancel", _at(1)),
            lambda s: s.run(1, _at(-9), _at(30), event="pull_request", numbers="{7,8}"),
        ),
        {("ci_cancel", "explained", "run_shared")},
    ),
    "a cancelled run of a commit another pull request was at as well": (
        OWN,
        _steps(
            lambda s: s.move(AT),
            lambda s: s.intent("ci_cancel", _at(1)),
            lambda s: s.run(1, _at(-9), _at(2), **GONE),
            lambda s: s.beside(ref="another-feature"),
        ),
        {("ci_cancel", "not_judged", "owner_not_kept")},
    ),
    "a run whose branch the mirror lacks": (
        OWN,
        _steps(lambda s: s.intent("ci_rerun"), lambda s: s.run(1, _at(-20), _at(-10), **RED, branch=None)),
        {("ci_rerun", "not_judged", "owner_not_kept")},
    ),
    "a red run of a branch another pull request had long before": (
        OWN,
        _steps(
            lambda s: s.job(None, AT),
            lambda s: s.intent("ci_rerun"),
            lambda s: s.run(1, _at(-20), _at(-10), **RED),
            lambda s: s.beside(closed=_at(-30)),
        ),
        {("ci_rerun", "unexplained", "nothing_followed")},
    ),
    "a carried review without an intent": (OWN, _steps(lambda s: s.carried(1, AT), lambda s: s.carried(2, AT)), set()),
    "a carried review before the intent": (
        OWN,
        _steps(lambda s: s.job(None, AT), lambda s: s.carried(1, _at(-5)), lambda s: s.intent("review_1")),
        {("review_1", "unexplained", "nothing_followed")},
    ),
    "a Review 2 after a merge within a pass of the green checks": (
        AGENT,
        _merged(-0.5),
        {(kind, "not_judged", "between_passes") for kind in ("review_2", "merge_request")} | {STATUS},
    ),
    "a Review 2 after a merge long after the green checks": (
        AGENT,
        _merged(-10),
        {(kind, "unexplained", "no_intent") for kind in ("review_2", "merge_request")} | {STATUS},
    ),
    "what somebody did while the mirror is not current": (
        OWN,
        _steps(
            lambda s: s.change("draft", _at(1), "false", "true"),
            lambda s: s.change("draft", _at(20), "true", "false"),
            lambda s: s.mirrored("converted_to_draft", _at(1), merged_by="dev-one"),
            lambda s: s.merge(_at(40)),
            lambda s: s.review(2, _at(50)),
            lambda s: s.unmirrored(),
        ),
        {
            *((kind, "not_judged", "mirror_not_current") for kind in ("draft_hold", "ready", "merge_request")),
            ("review_2", "not_judged", "planner_waited"),
        },
    ),
    "an intent recorded after the head was left": (
        OWN,
        _steps(lambda s: s.job(None, AT), lambda s: s.move(AT), lambda s: s.intent("review_1", _at(1))),
        {("review_1", "explained", "head_left")},
    ),
    "a job of a head that stood for less than a pass": (
        OWN,
        _steps(
            lambda s: s.change("head", _at(-0.2), C, A), lambda s: s.job("fix_checks", AT), lambda s: s.move(_at(0.5))
        ),
        {("fix_checks", "not_judged", "between_passes")},
    ),
    "a fix of a review ordered right before the head moved": (
        OWN,
        _steps(
            lambda s: s.intent("review_1", _at(-30)),
            lambda s: s.review(1, _at(-0.3), result="defects"),
            lambda s: s.job("fix_review", AT),
            lambda s: s.move(_at(0.5)),
        ),
        {("review_1", "agree", "matched"), ("fix_review", "not_judged", "between_passes")},
    ),
    "a fix of a red run ordered right before the head moved": (
        AGENT,
        _steps(
            lambda s: s.review(1, YESTERDAY),
            lambda s: s.run(1, _at(-20), _at(-0.2), "failure", event="pull_request"),
            lambda s: s.job("fix_checks", AT),
            lambda s: s.move(_at(0.5)),
        ),
        {("fix_checks", "not_judged", "between_passes")},
    ),
    "two red runs of which one was re-run": (
        OWN,
        _steps(
            lambda s: s.intent("ci_rerun"),
            lambda s: s.run(1, _at(-20), _at(-10), "failure", event="pull_request"),
            lambda s: s.run(2, _at(-19), _at(-9), "timed_out", event="pull_request"),
            lambda s: s.run(1, _at(-20), _at(9), attempt=2, event="pull_request"),
        ),
        {("ci_rerun", "unexplained", "partly_followed")},
    ),
    "a merge after a return to draft": (
        AGENT,
        _steps(
            lambda s: s.seen("merge_allowed"),
            lambda s: s.intent("merge_request", needs_person="false"),
            lambda s: s.change("draft", _at(70), "false", "true"),
            lambda s: s.mirrored("converted_to_draft", _at(70)),
            lambda s: s.change("draft", _at(80), "true", "false"),
            lambda s: s.event("ready_for_review", _at(80), "dev-one"),
            lambda s: s.request("auto_merge", _at(90)),
            lambda s: s.merge(_at(91)),
        ),
        {
            ("merge_request", "unexplained", "nothing_followed"),
            ("merge_request", "not_judged", "recorded_once"),
            ("draft_hold", "explained", "person_draft"),
            ("ready", "explained", "person_ready"),
        },
    ),
    "a fix ordered long after the head was left": (
        OWN,
        _steps(
            lambda s: s.job(None, AT),
            lambda s: s.intent("fix_checks"),
            lambda s: s.move(_at(70)),
            lambda s: s.job("fix_checks", _at(300)),
        ),
        {("fix_checks", "unexplained", "nothing_followed")},
    ),
    "a start before the hub's own": (
        OWN,
        _steps(
            lambda s: s.review(1, YESTERDAY),
            lambda s: s.run(1, _at(-10), _at(-5)),
            lambda s: s.intent("ci_dispatch", AT, "claimed", "done", **LIVE),
            lambda s: s.run(2, _at(1), _at(9)),
        ),
        {("ci_dispatch", "not_judged", "starter_not_kept"), ("ci_dispatch", "agree", "own_write")},
    ),
    "an unrelated workflow before the start of the other one": (
        AGENT,
        _steps(
            lambda s: s.intent("ci_dispatch"),
            lambda s: s.run(1, _at(-10), _at(-5), files=AGENT_FLOWS[:1]),
            lambda s: s.run(2, _at(2), _at(9), files=AGENT_FLOWS[1:]),
        ),
        {("ci_dispatch", "unexplained", "partly_followed"), ("ci_dispatch", "not_judged", "starter_not_kept")},
    ),
    "a run that outlived the first of two departures": (
        AGENT,
        _steps(
            lambda s: s.change("head", AT, A, B),
            lambda s: s.intent("ci_cancel", _at(1), reason="head_moved"),
            lambda s: s.run(1, _at(-9), _at(2), "cancelled", event="pull_request", files=AGENT_FLOWS[:1]),
            lambda s: s.change("head", _at(10), B, A),
            lambda s: s.move(_at(20)),
            lambda s: s.intent("ci_cancel", _at(21), reason="head_moved"),
            lambda s: s.run(1, _at(-9), _at(22), "cancelled", event="pull_request", files=AGENT_FLOWS[1:]),
        ),
        {("ci_cancel", "unexplained", "partly_followed"), ("ci_cancel", "agree", "matched")},
    ),
    "a conflict without an intent": (
        OWN,
        _steps(
            lambda s: s.seen("conflict"),
            lambda s: s.change("mergeable", _at(-30), "clean", "conflict"),
            lambda s: s.job("conflict", AT),
        ),
        {("conflict", "unexplained", "no_intent")},
    ),
    "a review of a head the pull request never showed": (
        OWN,
        _steps(lambda s: s.move(_at(-30), C, B), lambda s: s.review(1, AT)),
        {("review_1", "not_judged", "between_passes")},
    ),
    "a repository whose light checks the platform runs": (
        BACKEND,
        _steps(lambda s: s.intent("ci_cancel"), lambda s: s.review(2, AT)),
        {("ci_cancel", "not_judged", "no_light_workflows"), ("review_2", "not_judged", "planner_waited")},
    ),
    "a fix of a red check of the platform without an intent": (
        BACKEND,
        _steps(lambda s: s.seen("light_failed"), lambda s: s.job("fix_checks", AT)),
        {("fix_checks", "unexplained", "no_intent")},
    ),
    "a fix of a check of the platform the planner saw going": (
        BACKEND,
        _steps(lambda s: s.seen("light_pending"), lambda s: s.job("fix_checks", AT)),
        {("fix_checks", "not_judged", "planner_waited")},
    ),
    "a conflict that went on at a new head": (
        OWN,
        _steps(
            lambda s: s.change("mergeable", _at(-300), "clean", "conflict"),
            lambda s: s.change("head", _at(-60), C, A),
            lambda s: s.seen("conflict"),
            lambda s: s.job("conflict", AT),
        ),
        {("conflict", "unexplained", "no_intent")},
    ),
    "a held head an app took out of draft and back": (
        OWN,
        _steps(
            lambda s: s.seen("held:draft_hold:held"),
            lambda s: s.change("draft", _at(-60), "true", "false"),
            lambda s: s.change("draft", AT, "false", "true"),
            lambda s: s.mirrored("ready_for_review", _at(-60), APP),
            lambda s: s.event("converted_to_draft", AT, APP),
        ),
        {("ready", "unexplained", "no_intent"), ("draft_hold", "not_judged", "send_back_not_kept")},
    ),
    "a workflow somebody started long after the other one": (
        AGENT,
        _steps(
            lambda s: s.intent("ci_dispatch"),
            lambda s: s.run(1, _at(1), _at(9), files=AGENT_FLOWS[:1]),
            lambda s: s.run(2, _at(95), _at(99), files=AGENT_FLOWS[1:]),
        ),
        {("ci_dispatch", "unexplained", "partly_followed"), ("ci_recover", "explained", "person_retry")},
    ),
    "a cancelled run no cancel of the hub names": (
        OWN,
        _steps(
            lambda s: s.move(AT),
            lambda s: s.intent("ci_cancel", _at(1)),
            lambda s: s.run(1, _at(-5), _at(2), "cancelled"),
        ),
        {("ci_dispatch", "not_judged", "starter_not_kept"), ("ci_cancel", "explained", "run_starter")},
    ),
    "a cancelled run of a left head while the new one was not assessed": (
        OWN,
        _steps(
            lambda s: s.unseen(),
            lambda s: s.seen(),
            lambda s: s.seen("assessment_pending", head=B),
            lambda s: s.move(AT),
            lambda s: s.run(1, _at(-5), _at(5), "cancelled", event="pull_request"),
        ),
        {("ci_cancel", "unexplained", "no_intent")},
    ),
    "a conflict auto-fix could not order": (
        OWN,
        _steps(lambda s: s.job(None, AT), lambda s: s.intent("conflict"), lambda s: s.fix(_at(5), "blocked")),
        {("conflict", "unexplained", "nothing_followed")},
    ),
    "a conflict of another pull request of the task": (
        OWN,
        _steps(lambda s: s.job(None, AT), lambda s: s.intent("conflict"), lambda s: s.fix(_at(5), other=True)),
        {("conflict", "unexplained", "nothing_followed")},
    ),
    "a job for another pull request of the task at the same head": (
        OWN,
        _steps(
            lambda s: s.job(None, AT), lambda s: s.intent("fix_checks"), lambda s: s.job("fix_checks", _at(5), number=8)
        ),
        {("fix_checks", "unexplained", "nothing_followed")},
    ),
    "a start the hub repeated for the workflow that lacked it": (
        AGENT,
        _steps(
            lambda s: s.intent("ci_dispatch", AT, "claimed", "refused:again_github_502", mode="live"),
            lambda s: s.intent("ci_dispatch", _at(5), "claimed", "done", mode="live"),
            lambda s: s.run(1, _at(1), _at(9), files=AGENT_FLOWS[:1]),
            lambda s: s.run(2, _at(6), _at(9), files=AGENT_FLOWS[1:]),
        ),
        {("ci_dispatch", "explained", "start_repeated"), ("ci_dispatch", "agree", "own_write")},
    ),
    "a workflow started alone before a whole start": (
        AGENT,
        _steps(
            lambda s: s.intent("ci_dispatch"),
            lambda s: s.intent("ci_recover", _at(20)),
            lambda s: s.run(1, _at(1), _at(9), files=AGENT_FLOWS[1:]),
            lambda s: s.run(2, _at(21), _at(29)),
        ),
        {("ci_dispatch", "unexplained", "partly_followed"), ("ci_recover", "agree", "matched")},
    ),
    "a head left twice whose first cancel failed": (
        OWN,
        _steps(
            lambda s: s.change("head", AT, A, B),
            lambda s: s.intent("ci_cancel", _at(1), "claimed", "failed", mode="live", reason="head_moved"),
            lambda s: s.change("head", _at(10), B, A),
            lambda s: s.run(1, _at(11), _at(22), "cancelled", event="pull_request"),
            lambda s: s.move(_at(20)),
            lambda s: s.intent("ci_cancel", _at(21), "claimed", "done", mode="live", reason="head_moved"),
        ),
        {("ci_cancel", "unexplained", "write_failed"), ("ci_cancel", "agree", "own_write")},
    ),
    "a head left twice with one cancel": (
        OWN,
        _steps(
            lambda s: s.change("head", AT, A, B),
            lambda s: s.run(1, _at(-9), _at(2), "cancelled", event="pull_request"),
            lambda s: s.change("head", _at(10), B, A),
            lambda s: s.run(2, _at(11), _at(22), "cancelled", event="pull_request"),
            lambda s: s.move(_at(20)),
            lambda s: s.intent("ci_cancel", _at(21), reason="head_moved"),
        ),
        {("ci_cancel", "unexplained", "no_intent"), ("ci_cancel", "agree", "matched")},
    ),
    "a pull request closed in two open cycles": (
        OWN,
        _steps(
            lambda s: s.change("closed", AT, "open", "closed"),
            lambda s: s.intent("ci_cancel", _at(1), reason="pull_closed", cycle="0"),
            lambda s: s.run(1, _at(-9), _at(2), "cancelled", event="pull_request"),
            lambda s: s.change("reopened", _at(10), "closed", "open"),
            lambda s: s.run(2, _at(11), _at(40), event="pull_request"),
            lambda s: s.change("closed", _at(20), "open", "closed"),
            lambda s: s.intent("ci_cancel", _at(21), reason="pull_closed", cycle="1"),
        ),
        {("ci_cancel", "agree", "matched"), ("ci_cancel", "unexplained", "nothing_followed")},
    ),
    "a run cancelled before and one after the head was left": (
        OWN,
        _steps(
            lambda s: s.run(1, _at(-20), _at(-10), "cancelled", event="pull_request"),
            lambda s: s.run(2, _at(-9), _at(2), "cancelled", event="pull_request"),
            lambda s: s.move(AT),
        ),
        {("ci_cancel", "not_judged", "canceller_not_kept"), ("ci_cancel", "unexplained", "no_intent")},
    ),
    "a cancelled run of a head left for less than a pass": (
        OWN,
        _steps(
            lambda s: s.change("head", AT, A, B),
            lambda s: s.run(1, _at(-9), _at(0.2), "cancelled", event="pull_request"),
            lambda s: s.move(_at(0.5), B, C),
        ),
        {("ci_cancel", "not_judged", "between_passes")},
    ),
    "a cancelled run of a head whose leaving nobody kept": (
        OWN,
        _steps(
            lambda s: s.owner.execute("UPDATE hub.core_pull SET head_sha = %s", (B,)),
            lambda s: s.intent("ci_cancel", _at(1)),
            lambda s: s.run(1, _at(-9), _at(2), "cancelled", event="pull_request"),
        ),
        {("ci_cancel", "agree", "matched")},
    ),
    "runs that had ended before the hub's own cancel": (
        OWN,
        _steps(
            lambda s: s.move(AT),
            lambda s: s.run(1, _at(-9), _at(0.5), "cancelled", event="pull_request"),
            lambda s: s.intent("ci_cancel", _at(10), "claimed", "done", mode="live"),
        ),
        {("ci_cancel", "explained", "nothing_to_cancel"), ("ci_cancel", "not_judged", "canceller_not_kept")},
    ),
    "a Ready before the draft a later record is for": (
        OWN,
        _steps(
            lambda s: s.change("draft", AT, "true", "false"),
            lambda s: s.mirrored("ready_for_review", AT),
            lambda s: s.change("draft", _at(20), "false", "true"),
            lambda s: s.event("converted_to_draft", _at(20), "dev-one"),
            lambda s: s.intent("ready", _at(30)),
        ),
        {
            ("ready", "explained", "person_ready"),
            ("draft_hold", "explained", "person_draft"),
            ("ready", "unexplained", "nothing_followed"),
        },
    ),
    "a Ready of a later cycle than the record": (
        OWN,
        _steps(
            lambda s: s.intent("ready"),
            lambda s: s.change("closed", _at(70), "open", "closed"),
            lambda s: s.change("reopened", _at(80), "closed", "open"),
            lambda s: s.change("draft", _at(90), "true", "false"),
            lambda s: s.mirrored("ready_for_review", _at(90)),
        ),
        {("ready", "unexplained", "nothing_followed"), ("ready", "explained", "person_ready")},
    ),
    "a Ready long after the hour of the hub's own": (
        OWN,
        _steps(
            lambda s: s.intent("ready", AT, "claimed", "done", mode="hub"),
            lambda s: s.change("draft", _at(90), "true", "false"),
            lambda s: s.mirrored("ready_for_review", _at(90)),
        ),
        {("ready", "unexplained", "nothing_followed"), ("ready", "explained", "person_ready")},
    ),
    "a start of another open cycle than the record": (
        OWN,
        _steps(
            lambda s: s.run(1, AT, _at(5)),
            lambda s: s.change("closed", _at(10), "open", "closed"),
            lambda s: s.change("reopened", _at(10.2), "closed", "open"),
            lambda s: s.intent("ci_dispatch", _at(10.5), cycle="1"),
        ),
        {("ci_dispatch", "not_judged", "starter_not_kept"), ("ci_dispatch", "unexplained", "nothing_followed")},
    ),
    "a start within a pass of the clean review": (
        OWN,
        _steps(
            lambda s: s.intent("review_1", _at(-30)), lambda s: s.review(1, _at(-0.5)), lambda s: s.run(1, AT, _at(5))
        ),
        {("review_1", "agree", "matched"), ("ci_dispatch", "not_judged", "between_passes")},
    ),
    "a re-run that had ended before the record": (
        OWN,
        _steps(
            lambda s: s.run(1, _at(-20), _at(-9), attempt=2, event="pull_request"),
            lambda s: s.intent("ci_rerun"),
        ),
        {("ci_rerun", "not_judged", "starter_not_kept"), ("ci_rerun", "not_judged", "state_not_kept")},
    ),
    "a second Review 1 nobody ordered after an invalid one": (
        OWN,
        _steps(
            lambda s: s.job("review_1", _at(-1)),
            lambda s: s.intent("review_1"),
            lambda s: s.review(1, _at(20)),
            lambda s: s.job(None, _at(21)),
            lambda s: s.intent("review_1", _at(22)),
        ),
        {("review_1", "agree", "matched"), ("review_1", "unexplained", "nothing_followed")},
    ),
    "a Review 1 only after the planner recorded it again": (
        OWN,
        _steps(
            lambda s: s.job(None, AT),
            lambda s: s.intent("review_1"),
            lambda s: s.intent("review_1", _at(20)),
            lambda s: s.review(1, _at(30)),
        ),
        {("review_1", "unexplained", "nothing_followed"), ("review_1", "agree", "matched")},
    ),
    "a fix of a re-run that was red again within the planner's wait": (
        OWN,
        _steps(
            lambda s: s.seen("light_failed"),
            lambda s: s.review(1, YESTERDAY),
            lambda s: s.run(1, _at(-20), _at(-10), "failure", event="pull_request"),
            lambda s: s.intent("ci_rerun", _at(-9)),
            lambda s: s.run(1, _at(-20), _at(-3), "failure", attempt=2, event="pull_request"),
            lambda s: s.job("fix_checks", AT),
            lambda s: s.move(_at(0.5)),
        ),
        {("ci_rerun", "agree", "matched"), ("fix_checks", "not_judged", "between_passes")},
    ),
    "a Review 2 ordered long before the light checks were green": (
        OWN,
        _steps(
            lambda s: s.seen("light_pending"),
            lambda s: s.review(1, YESTERDAY),
            lambda s: s.run(1, _at(-90), _at(-1), event="pull_request"),
            lambda s: s.job("review_2", _at(-80)),
            lambda s: s.job(None, _at(-2)),
            lambda s: s.seen("review2_missing", AT),
            lambda s: s.intent("review_2"),
        ),
        {("review_2", "explained", "light_not_green"), ("review_2", "unexplained", "nothing_followed"), STATUS},
    ),
    "a second Ready of an app while the pull request waits for a person": (
        OWN,
        _steps(
            lambda s: s.intent("ready", _at(-30)),
            lambda s: s.change("draft", _at(-29), "true", "false"),
            lambda s: s.seen("waits_for", _at(-25)),
            lambda s: s.change("draft", _at(-20), "false", "true"),
            lambda s: s.change("draft", AT, "true", "false"),
            lambda s: s.mirrored("converted_to_draft", _at(-20), APP),
            lambda s: s.event("ready_for_review", AT, APP),
        ),
        {
            ("ready", "agree", "matched"),
            ("draft_hold", "unexplained", "no_intent"),
            ("ready", "unexplained", "no_intent"),
            STATUS,
        },
    ),
    "a merge of a held head right after a light run": (
        AGENT,
        _refused("held:draft_hold:held", lambda s: s.run(1, _at(-9), _at(-0.5), event="pull_request")),
        {("merge_request", "unexplained", "no_intent")},
    ),
    "a merge long after a wait for a person ended": (
        AGENT,
        _refused("waits_for", lambda s: s.waited(_at(-30))),
        {("merge_request", "unexplained", "no_intent")},
    ),
    "a merge right after a wait for a person ended": (
        AGENT,
        _refused("waits_for", lambda s: s.waited(_at(-0.5))),
        {("merge_request", "not_judged", "between_passes")},
    ),
    "a merge right after the earlier pull request was merged": (
        AGENT,
        _refused("earlier_open", lambda s: s.followed(_at(-0.5))),
        {("merge_request", "not_judged", "between_passes")},
    ),
    "a merge while the wait for a person went on, right after the earlier pull request was merged": (
        AGENT,
        _refused("waits_for", lambda s: s.waited(None), lambda s: s.followed(_at(-0.5))),
        {("merge_request", "unexplained", "no_intent")},
    ),
    "a merge right after one of two earlier pull requests was merged": (
        AGENT,
        _refused("earlier_open", lambda s: s.followed(_at(-0.5), None)),
        {("merge_request", "unexplained", "no_intent")},
    ),
    "a merge right after the last of two earlier pull requests was merged": (
        AGENT,
        _refused("earlier_open", lambda s: s.followed(_at(-0.5), _at(-30))),
        {("merge_request", "not_judged", "between_passes")},
    ),
    "a merge long after a Review 2 with defects": (
        AGENT,
        _steps(
            lambda s: s.seen("merge_allowed"),
            lambda s: s.review(1, YESTERDAY),
            lambda s: s.intent("review_2"),
            lambda s: s.intent("merge_request", needs_person="false"),
            lambda s: s.review(2, _at(5), result="defects"),
            lambda s: s.seen("review2_defects", _at(5.5)),
            lambda s: s.request("auto_merge", _at(90)),
            lambda s: s.merge(_at(90)),
        ),
        {
            ("review_2", "agree", "matched"),
            ("merge_request", "explained", "state_ended"),
            ("merge_request", "unexplained", "no_intent"),
            STATUS,
        },
    ),
    "a review after an invalid one in the next open cycle": (
        OWN,
        _steps(
            lambda s: s.intent("review_1"),
            lambda s: s.review(1, _at(5), result="invalid"),
            lambda s: s.change("closed", _at(10), "open", "closed"),
            lambda s: s.change("reopened", _at(20), "closed", "open"),
            lambda s: s.review(1, _at(30)),
        ),
        {("review_1", "agree", "matched"), ("review_1", "not_judged", "recorded_once")},
    ),
    "a second Review 1 ordered before the planner recorded it": (
        OWN,
        _steps(
            lambda s: s.review(1, _at(-20)),
            lambda s: s.job("review_1", _at(-1)),
            lambda s: s.intent("review_1"),
        ),
        {("review_1", "unexplained", "no_intent"), ("review_1", "agree", "matched")},
    ),
}
"""What the kept rows prove: a fact stands for one intent of its own departure, open cycle and time, and whole; and
nothing is a difference the hub cannot decide."""
PROVEN["a merge a person ordered after the hub's intent"] = (
    AGENT,
    _steps(
        lambda s: s.intent("merge_request", needs_person="false"),
        lambda s: s.request("merge_order", _at(1)),
        lambda s: s.merge(_at(2)),
    ),
    {("merge_request", "explained", "person_merge")},
)
PROVEN["a merge of a head another pull request's run is at"] = (
    AGENT,
    _steps(
        lambda s: s.run(1, _at(-30), _at(-20), event="pull_request", numbers="{8}"),
        lambda s: s.request("merge_order", _at(1)),
        lambda s: s.merge(_at(2), green=False),
    ),
    {("merge_request", "not_judged", "owner_not_kept")},
)
PROVEN["a re-run after the pull request was handed back"] = (
    OWN,
    _steps(
        lambda s: s.job(None, _at(-20)),
        lambda s: s.job(None, _at(-10), step="handed_back", number=7),
        lambda s: s.intent("ci_rerun"),
        lambda s: s.run(1, _at(-20), _at(-10), **RED),
    ),
    {("ci_rerun", "not_judged", "no_coordinator")},
)
PROVEN["a re-run while another job of the task ran"] = (
    OWN,
    _steps(
        lambda s: s.job(None, _at(-20), reason="other_job"),
        lambda s: s.intent("ci_rerun"),
        lambda s: s.run(1, _at(-20), _at(-10), **RED),
    ),
    {("ci_rerun", "explained", "coordinator_waited")},
)
PROVEN["a fix of a red check while the one of a Review 2 ran"] = (
    AGENT,
    _steps(
        lambda s: s.review(1, YESTERDAY),
        lambda s: s.review(2, _at(-60), result="defects"),
        lambda s: s.run(1, _at(-90), _at(-80), **RED),
        lambda s: s.job("fix_review", _at(-50)),
        lambda s: s.job(None, _at(-49), step="fixing", reason="fix_running"),
        lambda s: s.intent("fix_checks"),
    ),
    {
        *((kind, "not_judged", "planner_waited") for kind in ("review_2", "fix_review")),
        ("fix_checks", "explained", "coordinator_waited"),
    },
)
PROVEN["a second Ready of the hub within seconds"] = (
    OWN,
    _steps(
        lambda s: s.intent("ready", AT, "claimed", "done", mode="hub"),
        lambda s: s.change("draft", _at(0.1), "true", "false"),
        lambda s: s.intent("ready", _at(0.15), "claimed", "done", mode="hub"),
    ),
    {("ready", "agree", "own_write")},
)
PROVEN["a red run of the pull request alone on a branch another one had"] = (
    OWN,
    _steps(
        lambda s: s.job(None, AT),
        lambda s: s.intent("ci_rerun"),
        lambda s: s.run(1, _at(-20), _at(-10), **RED, numbers="{7}"),
        lambda s: s.beside(closed=_at(30)),
    ),
    {("ci_rerun", "unexplained", "nothing_followed")},
)
PROVEN["a re-run three hours after its run, another pull request of the branch made meanwhile"] = (
    OWN,
    _steps(
        lambda s: s.intent("ci_rerun"),
        lambda s: s.run(1, _at(-190), _at(-180), **RED),
        lambda s: s.beside(made=_at(-60)),
    ),
    {("ci_rerun", "not_judged", "owner_not_kept")},
)
PROVEN["a re-run after the other pull request of its branch had ended"] = (
    OWN,
    _steps(
        lambda s: s.job(None, AT),
        lambda s: s.intent("ci_rerun"),
        lambda s: s.run(1, _at(-190), _at(-180), **RED),
        lambda s: s.beside(closed=_at(-5)),
    ),
    {("ci_rerun", "unexplained", "nothing_followed")},
)
PROVEN["a Review 2 ordered before the merge and never given"] = (
    AGENT,
    _steps(
        lambda s: s.job(None, AT),
        lambda s: s.intent("review_2"),
        lambda s: s.request("merge_order", _at(30)),
        lambda s: s.merge(_at(30)),
        lambda s: s.job(None, _at(30), step="closed"),
    ),
    {("review_2", "unexplained", "nothing_followed"), ("merge_request", "explained", "person_merge")},
)
PROVEN["a re-run the coordinator ordered and nobody did, before the fix that came after its wait"] = (
    AGENT,
    _steps(
        lambda s: s.review(1, YESTERDAY),
        lambda s: s.run(1, _at(-40), _at(-20), **RED),
        lambda s: s.job("rerun", _at(-14), step="rerun"),
        lambda s: s.job(None, _at(-13), step="rerun", reason="rerun_pending"),
        lambda s: s.intent("ci_rerun"),
        lambda s: s.job("fix_checks", _at(1.5)),
        lambda s: s.job(None, _at(3), step="fixing", reason="fix_running"),
        lambda s: s.intent("fix_checks", _at(2)),
    ),
    {("ci_rerun", "unexplained", "nothing_followed"), ("fix_checks", "agree", "matched")},
)
PROVEN["a Review 1 while the one of the head before stood"] = (
    OWN,
    _steps(
        lambda s: s.job("review_1", _at(-60)),
        lambda s: s.job(None, _at(-59), step="review_1", reason="review_running"),
        lambda s: s.move(_at(-5)),
        lambda s: s.intent("review_1", head=B),
        lambda s: s.off(_at(70)),
    ),
    {("review_1", "unexplained", "no_intent"), ("review_1", "unexplained", "nothing_followed")},
)
PROVEN["a start whose second workflow ran an hour after the first one"] = (
    AGENT,
    _steps(
        lambda s: s.intent("ci_dispatch"),
        lambda s: s.run(1, _at(2), _at(9), event=None, files=AGENT_FLOWS[:1]),
        lambda s: s.run(2, _at(90), _at(99), files=AGENT_FLOWS[1:]),
    ),
    {("ci_dispatch", "unexplained", "partly_followed")},
)
for _name, _open in (("open", {}), ("closed", {"closed": True}), ("of another owner", {"login": "invented-other"})):
    PROVEN[f"a merge while a reason of a run is {_name}"] = (
        OWN,
        _steps(
            lambda s: s.run(1, _at(-20), _at(-20), None, event="pull_request"),
            lambda s, more=_open: s.unapplied(**more),  # type: ignore[misc]
            lambda s: s.request("merge_order", _at(1)),
            lambda s: s.merge(_at(2), green=False),
        ),
        {("merge_request", *(("unexplained", "merged_not_green") if _open else ("not_judged", "mirror_not_current")))},
    )
PROVEN["a re-run nothing followed, another pull request of the branch made after its hour"] = (
    OWN,
    _steps(
        # sent late in its hour, which ends all the same with it
        lambda s: s.intent("ci_rerun", AT, "claimed", mode="live", ran=_at(50)),
        lambda s: s.run(1, _at(-20), _at(-10), **RED),
        lambda s: s.beside(made=_at(70), closed=_at(80)),
    ),
    {("ci_rerun", "unexplained", "nothing_followed")},
)
PROVEN["a merge the hub saw once its checks were green"] = (
    OWN,
    _steps(
        lambda s: s.run(1, _at(-20), _at(30), event="pull_request"),
        lambda s: s.request("merge_order", _at(1)),
        lambda s: s.merge(_at(2), green=False, seen=_at(60)),
    ),
    {("merge_request", "unexplained", "merged_not_green")},
)
PROVEN["a merge after two runs of one second, the older one red again"] = (
    OWN,
    _steps(
        lambda s: s.run(1, _at(-60), _at(-50), **RED),
        lambda s: s.run(1, _at(-60), _at(-30), attempt=2, **RED),
        lambda s: s.run(2, _at(-60), _at(-40), event="pull_request"),
        lambda s: s.request("merge_order", _at(1)),
        lambda s: s.merge(_at(2), green=False),
    ),
    {("merge_request", "explained", "person_merge"), ("ci_rerun", "not_judged", "starter_not_kept")},
)
PROVEN["a merge that was not green, a day after its intent"] = (
    OWN,
    _steps(
        lambda s: s.intent("merge_request", YESTERDAY, needs_person="false"),
        lambda s: s.merge(_at(2), green=False),
    ),
    {("merge_request", "unexplained", "merged_not_green")},
)
PROVEN["a fix told again after the review it is not of"] = (
    OWN,
    _steps(
        lambda s: s.review(1, _at(-120), result="defects"),
        lambda s: s.intent("fix_review", _at(-119)),
        lambda s: s.job("fix_review", _at(-118)),
        lambda s: s.review(1, _at(-5), result="defects"),
        lambda s: s.intent("fix_review"),
        lambda s: s.job("fix_review", _at(20), reason="undelivered"),
    ),
    {
        ("review_1", "unexplained", "no_intent"),
        ("fix_review", "agree", "matched"),
        ("fix_review", "explained", "coordinator_waited"),
    },
)

EVERY = {
    **{f"agree: {name}": found for name, found in AGREEMENTS.items()},
    **{f"explained: {name}": found for name, found in EXPLAINED.items()},
    **{f"unexplained: {name}": found for name, found in UNEXPLAINED.items()},
    **{f"not judged: {name}": found for name, found in NOT_JUDGED.items()},
    **{f"own outcome: {name}": found for name, found in OWN_OUTCOME.items()},
    **{f"proven: {name}": found for name, found in PROVEN.items()},
}
AT_ANOTHER_HEAD = {
    ("proven: a Review 1 while the one of the head before stood", "review_1", "nothing_followed"): B,
}
"""The differences of a scenario that are not of the head `A`, each with its head."""


@pytest.mark.parametrize("name", EVERY)
def test_a_day_is_compared_and_its_result_reads_in_the_default_workgroup(
    name: str, scene: Callable[[str], Scene], hub_pool: Pool, clock: FixedClock
) -> None:
    repo, build, expected = EVERY[name]
    found = scene(repo)
    found.pull()
    build(found)
    totals = _pass(hub_pool, clock())
    details = found.details()
    assert _cases(details) == expected
    assert sum(d["cases"] for d in details if d["event"] == "counted") == len(expected)
    by_result = Counter(result for _, result, _ in expected)
    last = details[-1]
    assert last["event"] == "compared"
    assert {key: last[key] for key in parity.RESULTS} == {key: by_result[key] for key in parity.RESULTS}
    assert last["compared"] == len(expected) - by_result["not_judged"] == totals["compared"]
    assert last["no_data"] is (last["compared"] == 0)
    pulls = found.owner.execute("SELECT count(*) FROM hub.core_pull").fetchone()[0]
    assert (last["pulls"], last["unread"], last["day"], last["repository"]) == (pulls, 0, "2026-11-20", repo)
    listed = {(d["number"], d["head"], d["kind"], d["cause"]) for d in details if d["event"] == "difference"}
    differences = {(kind, cause) for kind, result, cause in expected if result == "unexplained"}
    assert listed == {(7, AT_ANOTHER_HEAD.get((name, *about), A), *about) for about in differences}
    lost = [(d["cause"] == "write_failed", "outcome" in d) for d in details if d["event"] == "difference"]
    assert all(failed is named for failed, named in lost)


def test_the_mirror_says_itself_which_heads_it_does_not_prove() -> None:
    """The condition of its own answer for a commit, of which the comparison asks many at once."""
    asked = "s.head_sha = %s"
    assert ci.UNHELD.count(asked) == 1
    assert ci.UNHELD.replace(asked, "s.head_sha = h.sha") in parity_store.UNSETTLED


def test_every_entry_of_the_two_lists_has_a_scenario_and_names_its_rule() -> None:
    assert set(EXPLAINED) == set(parity.EXPLAINED)
    # one pass over whole rows gives neither: `test_a_cut_history_of_the_coordinator_excuses_no_missing_order` and
    # `test_a_day_is_compared_again_by_new_rules_after_every_new_day` hold them
    apart = {"jobs_cut", "seen_later"}
    assert not apart & set(NOT_JUDGED)
    assert set(NOT_JUDGED) | apart == set(parity.NOT_JUDGED)
    assert all(record.startswith("ADR-") and text.endswith(".") for record, text in parity.EXPLAINED.values())
    judged = {kind for _, _, cases in AGREEMENTS.values() for kind, _, _ in cases}
    assert judged == set(parity.KINDS) - set(parity.NO_FACT)


def test_the_comparison_knows_every_kind_and_the_times_of_the_planner() -> None:
    assert set(parity.KINDS) == set(get_args(plan.IntentKind))
    assert parity.LEFT_WITHIN == store.LIVE_WINDOW
    assert timedelta(seconds=jobs.SWEEP_INTERVAL_SECONDS) == parity.PASS
    chain = routes.Chain.of(("develop", "main"))
    off = [
        routes.classify(chain, head_ref=head, base=base, fork=False) for head, base in (("x", "y"), ("main", "develop"))
    ]
    assert [step.kind for step in off] == ["off_route"] * 2
    assert {step.explanation for step in off} == set(parity.OFF_ROUTE)
    assert parity_store.JOBS_OF_PARITY[0] in jobs.JOBS


def test_a_day_without_a_case_is_no_data(scene: Callable[[str], Scene], hub_pool: Pool, clock: FixedClock) -> None:
    found = scene(OWN)
    assert _pass(hub_pool, clock())["compared"] == 0
    (only,) = found.details()
    assert (only["event"], only["no_data"], only["pulls"], only["agree"]) == ("compared", True, 0, 0)


def test_a_case_counts_on_the_day_of_its_intent(
    scene: Callable[[str], Scene], hub_pool: Pool, clock: FixedClock
) -> None:
    """The review of the next morning answers the intent of the evening; the next day has no case of its own."""
    found = scene(OWN)
    found.pull()
    found.intent("review_1", AT.replace(hour=23, minute=50))
    found.review(1, AT.replace(hour=1) + timedelta(days=1))
    _pass(hub_pool, clock())
    assert _cases(found.details()) == {("review_1", "agree", "matched")}
    _pass(hub_pool, clock() + timedelta(days=1))
    assert (found.details()[-1]["day"], found.details()[-1]["no_data"]) == ("2026-11-21", True)


LATER: dict[str, Build] = {
    "a review": _steps(lambda s: s.review(2, _at(-540))),
    "an intent": _steps(lambda s: s.intent("review_2", _at(-540))),
    "a job": _steps(lambda s: s.job("review_2", _at(-540))),
    "the end of a run": _steps(lambda s: s.run(1, _at(-2000), _at(-540), **GONE)),
}


@pytest.mark.parametrize("what", LATER)
def test_what_happened_after_the_end_of_a_pull_request_counts_on_its_own_day(
    what: str, scene: Callable[[str], Scene], hub_pool: Pool, clock: FixedClock
) -> None:
    """The pull request was merged the day before; what follows after midnight is a case of the next day alone."""
    found = scene(OWN)
    found.pull()
    found.merge(_at(-700))
    LATER[what](found)
    if what == "a job":
        found.linked()
    for days in (-1, 0, 1):
        _pass(hub_pool, clock() + timedelta(days=days))
    kind = "ci_cancel" if what == "the end of a run" else "review_2"
    counted = [d["day"] for d in found.details() if d["event"] == "counted" and d["kind"] == kind]
    assert counted == ["2026-11-20"]
    assert [d["pulls"] for d in found.details() if d["event"] == "compared"] == [1, 1, 0]


def test_a_pull_request_that_ended_before_the_day_is_not_read(
    scene: Callable[[str], Scene], hub_pool: Pool, clock: FixedClock
) -> None:
    found = scene(OWN)
    found.pull(state="closed", closed_at=AT - timedelta(days=1))
    found.pull(8, state="closed", closed_at=_at(5))
    _pass(hub_pool, clock())
    assert found.details()[-1]["pulls"] == 1


def test_a_pull_request_that_does_not_read_whole_is_unread(
    scene: Callable[[str], Scene], hub_pool: Pool, clock: FixedClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    found = scene(OWN)
    found.pull()
    found.intent("review_1")
    found.intent("review_2")
    monkeypatch.setattr(parity_store, "_all", _limited(1))
    _pass(hub_pool, clock())
    unread, last = found.details()
    assert (unread["event"], unread["number"]) == ("unread", 7)
    assert (last["pulls"], last["unread"], last["no_data"]) == (0, 1, True)


def test_a_long_lived_pull_request_is_read_without_the_statuses_of_the_heads_it_left(
    scene: Callable[[str], Scene], hub_pool: Pool, clock: FixedClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Only the statuses of the heads the day can judge count towards the rows a statement reads, and the one that stood
    before the day is among them."""
    found = scene(OWN)
    found.pull()
    for minutes in range(30):
        found.seen("light_pending", AT - timedelta(days=2, minutes=minutes))
    found.move(AT - timedelta(days=1))
    found.review(1, AT, head=B)
    monkeypatch.setattr(parity_store, "_all", _limited(20))
    _pass(hub_pool, clock())
    assert found.details()[-1]["unread"] == 0
    assert _cases(found.details()) == {("review_1", "unexplained", "no_intent")}
    monkeypatch.setattr(parity_store, "touched", lambda history, since: [A, B, C])
    _pass(hub_pool, clock() + timedelta(days=1))
    assert found.details()[-1]["unread"] == 1


def test_a_late_cancel_is_judged_by_the_head_that_followed(
    scene: Callable[[str], Scene], hub_pool: Pool, clock: FixedClock
) -> None:
    """The head after the one of the run was left more than an hour before the day, in which the run ended."""
    found = scene(OWN)
    found.pull()
    found.move(_at(-700))
    found.move(_at(-670), B, C)
    found.run(1, _at(-900), _at(-580), **GONE)
    _pass(hub_pool, clock())
    assert _cases(found.details()) == {("ci_cancel", "unexplained", "no_intent")}


def test_an_error_of_a_read_leaves_the_day_due(
    scene: Callable[[str], Scene], hub_pool: Pool, clock: FixedClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A brief error of the database is no `unread` pull request: nothing is recorded, and a later pass compares it."""
    found = scene(OWN)
    found.pull()
    found.pull(8)
    found.intent("status", description="assessment_pending")
    whole = parity_store.read

    def broken(connection: Any, repo: parity_store.Repo, number: int, *args: Any, **kwargs: Any) -> parity.History:
        if number == 8:
            raise psycopg.OperationalError("invented")
        return whole(connection, repo, number, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(parity_store, "read", broken)
        for _ in range(2):  # recorded once
            assert _pass(hub_pool, clock()) == {"failed": 1}
    assert found.details() == [_error("2026-11-20")]
    _pass(hub_pool, clock())
    last = found.details()[-1]
    assert (last["day"], last["pulls"], last["unread"]) == ("2026-11-20", 2, 0)


def test_the_first_day_of_a_repository_stays_due_until_it_is_compared(
    scene: Callable[[str], Scene], hub_pool: Pool, clock: FixedClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The first comparison fails for days: the first day is recorded once and compared as soon as one succeeds, within
    the days a pass goes back; a failed later day stays due likewise."""
    found = scene(OWN)

    def broken(*args: Any, **kwargs: Any) -> dict[str, int]:
        raise psycopg.OperationalError("invented")

    with monkeypatch.context() as patch:
        patch.setattr(parity_store, "pulls", broken)
        for days in range(3):
            assert _pass(hub_pool, clock() + timedelta(days=days)) == {"failed": 1}
    assert found.rows() == [{"event": "begun", "repository": OWN, "day": "2026-11-20"}, _error("2026-11-20")]
    result = found.owner.execute("SELECT result FROM hub.audit WHERE action = 'pr.parity' ORDER BY seq").fetchall()
    assert [row[0] for row in result] == ["ok", "failed"]
    for _ in range(4):
        _pass(hub_pool, clock() + timedelta(days=2))
    assert [d["day"] for d in found.details()[1:]] == ["2026-11-20", "2026-11-21", "2026-11-22"]
    repo = parity_store.Repo(found.repo, found.org, OWN, OWN, found.wg)
    parity_store._begin(hub_pool, repo, DAY, clock())  # another process that read the repository before its first row
    assert [d["event"] for d in found.rows()].count("begun") == 1


def test_a_first_day_older_than_a_pass_goes_back_is_left_behind(
    scene: Callable[[str], Scene], hub_pool: Pool, clock: FixedClock
) -> None:
    found = scene(OWN)
    repo = parity_store.Repo(found.repo, found.org, OWN, OWN, found.wg)
    parity_store._begin(hub_pool, repo, DAY, clock())
    _pass(hub_pool, clock() + timedelta(days=20))
    assert [d["day"] for d in found.details()] == [(DAY + timedelta(days=21 - parity_store.BACK)).isoformat()]


def test_a_repository_that_fails_stops_no_other_one_and_its_day_stays_due(
    scene: Callable[[str], Scene], hub_pool: Pool, owner: Any, clock: FixedClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    found = scene(OWN)
    owner.execute(
        "INSERT INTO hub.core_repo (id, org_id, full_name, github_id, listed_at, reader, reconcile_seconds, private)"
        " VALUES (%s, %s, 'invented-org/invented-other', 71, now(), 'ok', 60, false)",
        (uuid7(), found.org),
    )
    whole = parity_store.compare

    def broken(pool: Pool, repo: parity_store.Repo, *args: Any, **kwargs: Any) -> dict[str, int]:
        if repo.full_name == OWN:
            raise psycopg.OperationalError("invented")
        return whole(pool, repo, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(parity_store, "compare", broken)
        counted = _pass(hub_pool, clock())
    assert (counted["failed"], counted["days"]) == (1, 1)
    results = [(d["repository"], d["event"]) for d in found.details()]
    assert sorted(results) == [(OWN, "failed"), ("invented-org/invented-other", "compared")]
    assert "failed" not in _pass(hub_pool, clock())
    assert [(d["repository"], d["day"]) for d in found.details()][2:] == [(OWN, "2026-11-20")]


def test_a_repository_without_a_default_workgroup_is_compared_once_it_has_one(
    scene: Callable[[str], Scene], hub_pool: Pool, migrated_db: HubDatabase, clock: FixedClock
) -> None:
    found = scene(OWN)
    _default(migrated_db, False)
    assert _pass(hub_pool, clock()) == {}
    assert found.details() == []
    _default(migrated_db, True)
    _pass(hub_pool, clock())
    assert [d["day"] for d in found.details()] == ["2026-11-20"]


def _default(database: HubDatabase, default: bool) -> None:
    with database.admin(autocommit=False) as admin, admin.transaction():
        admin.execute("SET LOCAL session_replication_role = replica")
        admin.execute("UPDATE hub.wg SET is_default = %s", (default,))


def test_every_page_of_pull_requests_is_read(
    scene: Callable[[str], Scene], hub_pool: Pool, clock: FixedClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """More open and more ended pull requests than a page, those that ended at the same time included."""
    found = scene(OWN)
    for number in range(1, 6):
        found.pull(number)
    for number in range(6, 11):
        found.pull(number, state="closed", closed_at=_at(5 if number < 9 else 6))
    monkeypatch.setattr(parity_store, "PAGE", 2)
    _pass(hub_pool, clock())
    assert found.details()[-1]["pulls"] == 10


def test_the_runs_of_every_head_are_read(
    scene: Callable[[str], Scene], hub_pool: Pool, clock: FixedClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """More heads than one statement takes; a run that names another pull request alone is not counted."""
    found = scene(OWN)
    found.pull()
    for number, head in enumerate((A, B, C)):
        found.intent("ci_dispatch", _at(20 * number), head=head)
        found.run(number + 1, _at(20 * number + 1), _at(20 * number + 9), head=head)
    found.run(9, _at(45), _at(49), head=C, numbers="{8}")
    found.move(_at(19))
    found.move(_at(39), B, C)
    monkeypatch.setattr(parity_store, "HEADS", 2)
    _pass(hub_pool, clock())
    counted = [d for d in found.details() if d["event"] == "counted"]
    assert [(d["kind"], d["cause"], d["cases"]) for d in counted] == [("ci_dispatch", "matched", 3)]


DELIVERY = (
    "INSERT INTO hub.github_delivery_raw (seq, delivery_id, hook_id, event, owner, headers, body, size, digest,"
    " received_at) VALUES (1, 'invented-delivery', gen_random_uuid(), 'pull_request', 'invented-org', '{}',"
    " '{}'::bytea, 2, sha256('{}'::bytea), '2026-11-21T12:00:00Z'::timestamptz - interval '"
)
POSITIONS = {
    "a rebuild was requested": "UPDATE hub.gh_position SET rebuild_requested_at = now() WHERE name = 'projector'",
    "a rebuild clears the tables": (
        "UPDATE hub.gh_position SET clearing = true, clear_table = 'gh_pull', cleared_through = 0"
        " WHERE name = 'projector'"
    ),
    "a rebuild replays": "UPDATE hub.gh_position SET replay_until = 5 WHERE name = 'projector'",
    "the runs do not follow the position": "UPDATE hub.gh_position SET seq = 5 WHERE name = 'projector'",
    "the runs begin after the first delivery": (
        "UPDATE hub.gh_position SET seq = 5, checks_through = 5, checks_since = 3 WHERE name = 'projector'"
    ),
    "a delivery waits for more than an hour": f"{DELIVERY}61 minutes')",
}
CURRENT = {"a delivery waits for less than an hour": f"{DELIVERY}59 minutes')"}


@pytest.mark.parametrize("state", [*POSITIONS, *CURRENT])
def test_the_runs_are_judged_only_while_the_mirror_is_current(
    state: str, scene: Callable[[str], Scene], hub_pool: Pool, owner: Any, clock: FixedClock
) -> None:
    found = _started(scene)
    owner.execute(POSITIONS.get(state) or CURRENT[state])
    _pass(hub_pool, clock())
    judged = ("agree", "matched") if state in CURRENT else ("not_judged", "mirror_not_current")
    assert _cases(found.details()) == {("ci_dispatch", *judged)}


@pytest.mark.parametrize("switch", [features.GITHUB_MIRROR, features.GITHUB_MIRROR_CHECKS_MODEL])
def test_the_runs_are_not_judged_while_a_switch_of_the_mirror_is_off(
    switch: str, scene: Callable[[str], Scene], hub_pool: Pool, clock: FixedClock
) -> None:
    found = _started(scene)
    _pass(hub_pool, clock(), SWITCHES - {switch})
    assert _cases(found.details()) == {("ci_dispatch", "not_judged", "mirror_not_current")}


def _error(day: str) -> dict[str, Any]:
    """The row of a day whose comparison failed by an error of the database."""
    return {"event": "failed", "repository": OWN, "day": day, "error": "OperationalError"}


def _started(scene: Callable[[str], Scene]) -> Scene:
    found = scene(OWN)
    found.pull()
    found.intent("ci_dispatch")
    found.run(1, _at(1), _at(9))
    return found


def _limited(most: int) -> Callable[..., Any]:
    whole = parity_store._all
    return lambda connection, statement, params: whole(connection, statement, params, most)


@pytest.mark.parametrize(
    ("rows", "reason", "result"),
    [
        (1, "other_job", ("not_judged", "jobs_cut")),
        (parity_store.JOB_ROWS, "other_job", ("explained", "coordinator_waited")),
        (1, "silent", ("unexplained", "nothing_followed")),
        (parity_store.JOB_ROWS, "silent", ("unexplained", "nothing_followed")),
    ],
)
def test_a_cut_history_of_the_coordinator_excuses_no_missing_order(  # noqa: PLR0917 - its cases and fixtures
    rows: int,
    reason: str,
    result: tuple[str, str],
    scene: Callable[[str], Scene],
    hub_pool: Pool,
    clock: FixedClock,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The pages before the head say nothing of the pull request, so nobody knows what stood when it got the head; read
    whole, the rows show that the coordinator drove it only half an hour after the intent. From then on it owed the
    order, whatever stood before."""
    found = scene(OWN)
    found.pull()
    found.change("head", _at(-700), C, A)
    for number in range(parity_store.BEFORE_PAGES + 2):
        found.job(None, _at(-900 + number), number=8)
    found.intent("fix_checks")
    found.job(None, _at(30), reason=reason)
    monkeypatch.setattr(parity_store, "JOB_ROWS", rows)
    _pass(hub_pool, clock())
    assert _cases(found.details()) == {("fix_checks", *result)}


@pytest.mark.parametrize(
    ("other", "moved", "ours"),
    [
        *((6, moved, True) for moved in (None, (A, B), (B, A))),
        *((8, moved, False) for moved in (None, (A, B))),
        (8, (B, A), True),  # Review 2 of #3766: it came to the head only after the job
    ],
)
def test_the_job_of_a_head_two_pull_requests_of_the_task_had_answers_one_of_them(  # noqa: PLR0917 - as above
    other: int,
    ours: bool,
    moved: tuple[str, str] | None,
    scene: Callable[[str], Scene],
    hub_pool: Pool,
    clock: FixedClock,
) -> None:
    """The coordinator names the head alone, so its job is the one of the task's newest pull request that had it then;
    `moved`: the change of the other one's head after the job."""
    found = scene(OWN)
    found.pull()
    found.pull(other, head=moved[1] if moved else A)
    if moved:
        found.owner.execute(
            "INSERT INTO hub.core_pull_change (id, org_id, repo_id, number, at, kind, from_value, to_value, cause)"
            " VALUES (%s, %s, %s, %s, %s, 'head', %s, %s, 'reconcile')",
            (uuid7(), found.org, found.repo, other, _at(90), *moved),
        )
    found.linked()
    found.linked(other)
    found.intent("review_1")
    found.job("review_1", _at(5))
    _pass(hub_pool, clock())
    assert (("review_1", "agree", "matched") in _cases(found.details())) is ours


@pytest.mark.parametrize(
    ("handed", "closed", "rival", "drives"),
    [
        ((), (), (), 9),
        ((9,), (), (), 8),
        ((7, 9), (), (), 8),
        ((8, 9), (), (), 7),
        ((7, 8, 9), (), (), None),
        ((), (9,), (), 9),  # a closed one stays the newest one
        ((9,), (7, 8), (), 8),
        ((), (), (9,), 8),  # another task drives it while it is open
        ((), (9,), (9,), 9),
    ],
)
def test_the_coordinator_itself_drives_the_one_the_reference_names(  # noqa: PLR0917 - its cases and fixtures
    handed: tuple[int, ...],
    closed: tuple[int, ...],
    rival: tuple[int, ...],
    drives: int | None,
    scene: Callable[[str], Scene],
    hub_pool: Pool,
) -> None:
    """Rules 2 to 4 of `test_parity_whose`, asked of the coordinator's own statements: its newest one, and every open
    one it drives."""
    found = scene(OWN)
    for number in (7, 8, 9):
        ended = number in closed
        found.pull(number, state="closed" if ended else "open", closed_at=AT if ended else None)
        found.linked(number)
    found.handed(*handed)
    for number in rival:
        found.other_task("coordinator", number)
    with hub_pool.connection() as connection:
        newest = connection.execute(coordinator._PULL, (found.task,)).fetchone()
        others = [row[2] for row in connection.execute(coordinator._OPEN, (found.task,)).fetchall()]
    assert (None if newest is None else newest[2]) == drives
    assert others == [n for n in (9, 8, 7) if n not in {*handed, *closed} and (n not in rival)]
    pulls = tuple(
        whose.Pull(str(n), n, (), rival=-60.0 if n in rival else None, ended=0.0 if n in closed else None)
        for n in (7, 8, 9)
    )
    left = frozenset(pull for pull in pulls if pull.number in handed)
    ways = [whose._newest(way - left) for way in whose._ways(pulls, 1.0)]
    assert drives in {pull.number for way in ways for pull in way} or (drives is None and not any(ways))
    assert len(ways) == 1 + len(rival)


def test_the_close_of_a_pull_request_that_was_handed_back_is_told_without_its_number(
    scene: Callable[[str], Scene], hub_pool: Pool
) -> None:
    """Review 1 at 1e01107a, rule 5 of `test_parity_whose`: the coordinator lets go of the hand-back with one pass, and
    with the next one the pull request is the task's newest one again."""
    found = scene(OWN)
    for number in (7, 8):
        ended = number == 8
        found.pull(number, state="merged" if ended else "open", closed_at=AT if ended else None)
        found.linked(number)
    found.handed(8)
    said = []
    for minute in (1, 2, 3):
        with hub_pool.connection() as connection, connection.transaction():
            coordinator.step(connection, found.task, _at(minute), None)
        rows = found.owner.execute(
            "SELECT detail ->> 'step', detail ->> 'number' FROM hub.audit WHERE action = 'task.mode_driver' AND at = %s"
            " ORDER BY seq",
            (_at(minute),),
        )
        said.append([tuple(row) for row in rows.fetchall()])
    assert (machine.CLOSED, None) not in said[0]
    assert said[1][0] == (machine.CLOSED, None)
    assert (machine.CLOSED, None) not in said[2]


def test_a_close_without_a_number_is_judged_of_the_one_that_was_closed(
    scene: Callable[[str], Scene], hub_pool: Pool
) -> None:
    """What the job reads of the closes of a task's pull requests (`parity_store.NEWEST_HEADS`): the row of a close is
    of the merged one, though the task had handed it back, and the open one goes on."""
    found = scene(OWN)
    found.pull()
    found.pull(8, state="merged", closed_at=_at(4), head=B)
    found.linked()
    found.linked(8)
    found.job(None, _at(1), step=machine.HANDED_BACK, number=8)
    found.job(None, _at(2))
    found.job(None, _at(5), step=machine.CLOSED)
    found.change("reopened", _at(-60))
    with hub_pool.connection() as connection:
        for number, last in ((7, "observe"), (8, machine.CLOSED)):
            drive = parity_store._driven(
                connection, (found.repo, number), found.task, {A if number == 7 else B}, AT, led=parity_waits.ALWAYS
            )
            assert drive.stood[-1].step == last
        rows = connection.execute(parity_store.NEWEST_HEADS, (found.repo, [7, 8], 9)).fetchall()
    assert {row[0]: row[2:] for row in rows} == {7: (None, _at(-60)), 8: (_at(4), None)}


@pytest.mark.parametrize(
    ("other", "expected"),
    [
        (6, ("agree", "matched")),
        (7, ("not_judged", "jobs_cut")),
        (8, ("not_judged", "no_coordinator")),
    ],
    ids=["lower", "same number", "higher"],
)
def test_a_pull_request_of_the_task_in_another_repository_can_be_the_one_a_job_was_for(
    other: int, expected: tuple[str, str], scene: Callable[[str], Scene], hub_pool: Pool, clock: FixedClock
) -> None:
    """Review 2 of #3766: a row of the coordinator names no repository, and both hold the same commit."""
    found = scene(OWN)
    found.pull()
    found.linked()
    found.intent("review_1")
    found.elsewhere(other)
    found.job("review_1", _at(5))
    _pass(hub_pool, clock())
    rows = [row for row in found.details() if row["repository"] == OWN]
    assert _cases(rows) == {("review_1", *expected)}


@pytest.mark.parametrize("named", [{}, {"number": 7}], ids=["no number", "its number"])
@pytest.mark.parametrize(("job", "expected"), [(0, "no_coordinator"), (10, "jobs_cut")])
def test_a_job_from_before_the_link_to_the_task_is_no_job_of_the_pull_request(  # noqa: PLR0917 - as above
    job: float,
    expected: str,
    named: dict[str, Any],
    scene: Callable[[str], Scene],
    hub_pool: Pool,
    clock: FixedClock,
) -> None:
    """The task had driven the pull request with the same number and commit in another repository before."""
    found = scene(OWN)
    found.pull()
    found.elsewhere(7, _at(-10))
    found.linked(7, _at(5))
    found.job("review_1", _at(job), **named)
    found.intent("review_1", _at(6))
    _pass(hub_pool, clock())
    rows = [row for row in found.details() if row["repository"] == OWN]
    assert _cases(rows) == {("review_1", "not_judged", expected)}


def test_the_rows_of_the_day_are_read_however_many_came_later(
    scene: Callable[[str], Scene], hub_pool: Pool, clock: FixedClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A long-lived task writes many rows after the day; they cut nothing of it."""
    found = scene(OWN)
    found.pull()
    found.job(None, _at(-1), reason="work_running")
    found.intent("review_1")
    found.move(_at(61))
    for number in range(9):
        found.job(None, _at(70 + number))
    monkeypatch.setattr(parity_store, "JOB_ROWS", 2)
    _pass(hub_pool, clock())
    assert _cases(found.details()) == {("review_1", "explained", "coordinator_waited")}


def test_a_day_is_recorded_once_and_missed_days_follow_one_by_one(
    scene: Callable[[str], Scene], hub_pool: Pool, clock: FixedClock
) -> None:
    found = scene(OWN)
    now = clock()
    _pass(hub_pool, now)
    assert _pass(hub_pool, now) == {}
    repo = parity_store.Repo(found.repo, found.org, OWN, OWN, found.wg)
    given: dict[str, Any] = {"mirrored": True, "known": jobs.chains()}
    assert parity_store.compare(hub_pool, repo, parity_store.Due(DAY), now, **given) == {}
    for _ in range(3):
        _pass(hub_pool, now + timedelta(days=2))
    assert [d["day"] for d in found.details()] == ["2026-11-20", "2026-11-21", "2026-11-22"]


def test_the_day_that_is_due() -> None:
    noon = datetime.fromisoformat("2026-11-21T12:00:00+00:00")
    assert parity_store.due(None, noon) == DAY
    assert parity_store.due(None, noon.replace(hour=5)) == DAY - timedelta(days=1)  # not settled yet
    assert parity_store.due(DAY + timedelta(days=1), noon) is None
    assert parity_store.due(DAY - timedelta(days=1), noon) == DAY - timedelta(days=1)
    assert parity_store.due(DAY - timedelta(days=60), noon) == DAY - timedelta(days=parity_store.BACK - 1)


def test_a_private_repository_is_named_by_its_alias(
    scene: Callable[[str], Scene], hub_pool: Pool, owner: psycopg.Connection[Any], clock: FixedClock
) -> None:
    found = scene(OWN)
    owner.execute("UPDATE hub.core_repo SET private = true, alias = 'invented-alias'")
    _pass(hub_pool, clock())
    assert found.details()[-1]["repository"] == "invented-alias"


def test_off_the_job_reads_and_writes_nothing(scene: Callable[[str], Scene], hub_pool: Pool, clock: FixedClock) -> None:
    found = scene(OWN)
    assert _pass(hub_pool, clock(), frozenset()) == {}
    assert found.details() == []


def test_a_head_the_branch_returned_to_and_a_reopened_pull_request() -> None:
    """The head at a time follows the kept moves, and a reopened pull request is no ended one."""
    moves = (
        parity.Change("head", _at(1), A, B),
        parity.Change("closed", _at(2)),
        parity.Change("reopened", _at(3)),
        parity.Change("head", _at(4), B, A),
    )
    history = parity.History(head=A, changes=moves)
    assert [parity.head_at(history, _at(m)) for m in (0, 1.5, 5)] == [A, B, A]
    assert [parity._ended(history, _at(m)) for m in (1, 2.5, 5)] == [False, True, False]
    assert parity._left(history, B, _at(1.5)) == _at(2)
    assert parity._left(history, A, _at(5)) is None
    assert parity._stay(history, A, _at(0)) == (parity.EVER, _at(1))
    assert parity._stay(history, B, _at(2.5)) == (_at(1), _at(2))
    assert parity._stay(history, B, _at(9)) == (_at(3), _at(4))
    assert parity._stay(history, A, _at(9)) == (_at(4), None)
    assert parity._stay(history, C, _at(9)) is None


def _starts(scene: Scene, *rows: tuple[str, float]) -> None:
    """The starts and the stops of the hub, in minutes of the day."""
    for kind, minutes in rows:
        scene.owner.execute(
            "INSERT INTO hub.hub_start (id, kind, at, version, commit_sha) VALUES (%s, %s, %s, '1', 'unknown')",
            (uuid7(), kind, _at(minutes)),
        )


@pytest.mark.parametrize("rows", [1, parity_led.ROWS])
def test_the_starts_of_the_hub_its_reasons_and_the_setting_say_when_it_led(
    scene: Callable[[str], Scene], hub_pool: Pool, clock: FixedClock, monkeypatch: pytest.MonkeyPatch, rows: int
) -> None:
    """The first process led by its switch and stopped, the second did not, the third crashed after its last proof. The
    fourth knows the setting, which an admin switches on, off and on again while it runs."""
    monkeypatch.setattr(parity_led, "ROWS", rows)
    found = scene(OWN)
    found.pull()
    _starts(found, ("start", -700), ("stop", 10), ("start", 11), ("stop", 100), ("start", 101), ("start", 300))
    for minutes, reason in ((-650, "turn_open"), (5, "fix_running"), (50, "work_running"), (110, "merge_pending")):
        found.job(None, _at(minutes), reason=reason)
    found.job(None, _at(200), reason="fix_running")
    found.setting(_at(310), True)
    found.job(None, _at(320), reason="silent")
    found.setting(_at(400), False)
    found.setting(_at(500), True)
    asked: list[parity_waits.Led] = []
    whole = parity_led.Leading.of

    def of(self: parity_led.Leading, *given: Any) -> parity_waits.Led:
        asked.append(whole(self, *given))
        return asked[-1]

    monkeypatch.setattr(parity_led.Leading, "of", of)
    _pass(hub_pool, clock())
    first, crashed = (_at(-698), _at(10)), (_at(112), _at(200))
    assert set(asked) == {(first, crashed, (_at(312), _at(400)), (_at(502), None))}
    # the day began at -600 and ended at 840
    assert found.details()[-1]["led_seconds"] == 60 * (610 + 88 + 88 + 338)
    # the switch was every workgroup's, the setting is each one's own; on for one pass or less it proves nothing yet
    now, second = clock(), timedelta(seconds=1)
    for on, led in ((parity_waits.PASS, ()), (parity_waits.PASS + second, ((now - second, None),))):
        other = UUID(str(uuid7()))
        found.setting(now - on, True, other)
        with hub_pool.connection() as connection:
            leading = parity_led.Leading(found.org, found.wg, _at(-600), now)
            assert leading.of(connection, found.org, other) == (first, crashed, *led)


def test_a_day_is_compared_again_by_new_rules_after_every_new_day(
    scene: Callable[[str], Scene], hub_pool: Pool, clock: FixedClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The review came after the first comparison and takes no difference away; the earlier result stays."""
    found = scene(OWN)
    found.pull()
    found.job(None, _at(-5))
    found.intent("review_1")
    now = clock()
    _pass(hub_pool, now)
    assert ("review_1", "unexplained", "nothing_followed") in _cases(found.details())
    first = found.details()
    found.review(1, now + timedelta(hours=1))
    repo = parity_store.Repo(found.repo, found.org, OWN, OWN, found.wg)
    later = now + timedelta(days=1)
    monkeypatch.setattr(parity_store, "RULES", parity_store.RULES + 1)
    given: dict[str, Any] = {"mirrored": True, "known": jobs.chains()}
    _pass(hub_pool, later)
    assert found.details()[-1]["day"] == "2026-11-21"  # the new day comes first
    _pass(hub_pool, later)
    again = found.details()
    assert again[: len(first)] == first
    assert (again[-1]["day"], again[-1]["rules"]) == (DAY.isoformat(), parity_store.RULES)
    last = [detail for detail in again[len(first) :] if detail["day"] == DAY.isoformat()]
    assert _cases(last) == {("review_1", "not_judged", "seen_later")}
    assert _pass(hub_pool, later) == {}
    # another process that chose the same day before this one recorded it
    assert parity_store.compare(hub_pool, repo, parity_store.Due(DAY, now, 1), later, **given) == {}
    assert found.details() == again
    _pass(hub_pool, later + timedelta(days=1))
    assert found.details()[-1]["day"] == "2026-11-22"  # a repeated day never moves the next one back
