"""The hosted orchestrator of a test's user, its session on the scene's device, and the job that starts its passes."""

from __future__ import annotations

import secrets
from datetime import timedelta
from types import SimpleNamespace
from typing import Any, cast
from uuid import UUID

from agent_hub.attention import store as attention
from agent_hub.crypto.ids import uuid7
from agent_hub.db.pool import transaction
from agent_hub.orchestration import jobs, passes
from agent_hub.sessions.effects import Effects
from tests.platform.hub.agents.support import stored_agent
from tests.platform.hub.orchestration.support import PATH, Crew

PASSES = f"{PATH}/passes"


class Hosted:
    """The user's hosted orchestrator with a resting main session; `connected`: the session serves its agent tools;
    `watching`: the user watches one task that rests and never has an event, without which there is no pass."""

    def __init__(self, crew: Crew, *, connected: bool = True, watching: bool = True) -> None:
        self.crew, self.hub, self.user = crew, crew.hub, UUID(crew.user)
        outbox = crew.checkpoints.outbox
        self.desk, self.device, self.fleet = outbox.desk, outbox.device, outbox.fleet
        self.task, self.session = outbox.session()
        self.desk.execute(
            "INSERT INTO hub.hosted_orchestrator_task (task_id, user_id, created_at, number) VALUES (%s, %s, %s, 1)",
            self.task,
            self.user,
            self.hub.clock(),
        )
        if connected:
            self.connect(self.session)
        if watching:
            self.watch_resting(self.user)
        self.rest()

    def watch_resting(self, user: UUID) -> None:
        """The user watches a task that rests."""
        task = self.crew.task()
        self.desk.execute("UPDATE hub.session SET state = 'idle' WHERE task_id = %s", task)
        self.desk.execute("UPDATE hub.task SET state = 'idle' WHERE id = %s", task)
        self.desk.execute(
            "INSERT INTO hub.orchestrator_watch (user_id, task_id, since) VALUES (%s, %s, %s)",
            user,
            task,
            self.hub.clock(),
        )

    def connect(self, session: str) -> str:
        """An active agent of the session, as after the approval in the user's browser."""
        agent = stored_agent(self.hub, self.user, expires_in=timedelta(days=30))
        self.desk.execute(
            "UPDATE hub.agent SET session_id = %s, device_id = %s, device_sig = %s WHERE id = %s",
            session,
            self.device.id,
            secrets.token_bytes(64),
            agent.agent_id,
        )
        return str(agent.agent_id)

    def lose_claim(self, claim: str = "missing") -> None:
        """The device measured the agent's claim `claim` in the session's VM."""
        self.desk.execute(
            "UPDATE hub.agent SET vm_claim = %s, vm_claim_at = now(), vm_claim_missing_since ="
            " CASE WHEN %s::text = 'missing' THEN now() END WHERE session_id = %s",
            claim,
            claim,
            self.session,
        )

    def replace(self) -> None:
        """The main session ended, and a newer one of the orchestrator rests on the device, not connected yet."""
        self.state("stopped")
        session = uuid7()
        self.desk.execute(
            "INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, device_id, depth, state, created_at)"
            " VALUES (%s, %s, %s, %s, %s, %s, 0, 'idle', %s)",
            session,
            self.task,
            self.desk.org,
            self.desk.wg,
            self.user,
            self.device.id,
            self.hub.clock() + timedelta(seconds=1),
        )
        self.session = session

    def state(self, state: str, reason: str | None = None, *, wait_until: Any = None) -> None:
        self.desk.execute(
            "UPDATE hub.session SET state = %s, state_reason = %s, wait_until = %s WHERE id = %s",
            state,
            reason,
            wait_until,
            self.session,
        )

    def rest(self) -> None:
        self.state("idle")

    def sweep(self, minutes: float = 0) -> int:
        """The job `minutes` later; the devices it told."""
        self.hub.clock.advance(minutes * 60)
        jobs._after[0] = jobs.FIRST
        return jobs.sweep(SimpleNamespace(pool=self.hub.pool, clock=self.hub.clock))

    def row(self) -> passes.Row:
        with self.hub.pool.connection() as connection:
            return passes.read_row(connection, self.user)

    def listed(self, device: Any = None) -> list[dict[str, Any]]:
        answer = self.fleet.client(device or self.device).get("/v1/device/notices")
        assert answer.status_code == 200, answer.text
        return [item for item in answer.json()["notices"] if item["kind"] == "monitor"]

    def report(
        self, key: str, outcome: str = "delivered", *, device: Any = None, session: str | None = None
    ) -> tuple[int, Any]:
        body = {"kind": "monitor", "outcome": outcome, "session_id": session or self.session, "covers": [key]}
        answer = self.fleet.client(device or self.device).post(f"/v1/device/notices/{key}", json=body)
        return answer.status_code, answer.json()

    def passed(self) -> dict[str, Any]:
        """The one listed pass handed over; the session rests again."""
        [found] = self.listed()
        assert self.report(found["id"]) == (200, {"state": "delivered"})
        return found

    def seen(self) -> dict[str, Any]:
        """What the user sees of the passes."""
        status, answer = self.crew.person.send("GET", PASSES)
        assert status == 200, answer
        return dict(answer)

    def steer(self, action: str) -> dict[str, Any]:
        status, answer = self.crew.person.send("POST", PASSES, {"action": action})
        assert status == 200, answer
        return dict(answer)

    def steps(self) -> list[str]:
        return [row["step"] for row in self.crew.audited(passes.AUDIT)]

    # --- the watched tasks ---

    def watched(self) -> str:
        """A watched task whose agent works, its attention record derived."""
        task = self.crew.task()
        self.refresh(task)
        assert self.crew.main.watch("add", task)[0] == 200
        return task

    def refresh(self, task: str) -> None:
        with transaction(self.hub.pool) as connection:
            attention.refresh(connection, UUID(task), self.hub.clock(), Effects())

    def turn(self, task: str, state: str) -> None:
        """The task's session and the task go to `state` (`working`, `idle`, `failed`), as a device's report leaves
        them, and the attention record is derived again."""
        self.desk.execute("UPDATE hub.session SET state = %s WHERE task_id = %s", state, task)
        self.desk.execute("UPDATE hub.task SET state = %s WHERE id = %s", state, task)
        self.refresh(task)

    def kept(self, task: str) -> str | None:
        """The event the watch of the task keeps, whoever reads it."""
        with self.hub.pool.connection() as connection:
            row = connection.execute("SELECT event FROM hub.orchestrator_watch WHERE task_id = %s", (task,)).fetchone()
        return cast(tuple[str | None], row)[0]

    def apart(self, task: str) -> str:
        """The task lies in a workgroup of its own, which the user reads."""
        wg = uuid7()
        self.desk.execute(
            "INSERT INTO hub.wg (id, org_id, is_default, created_seq) VALUES (%s, %s, false, 0)", wg, self.desk.org
        )
        self.desk.execute(
            "INSERT INTO hub.wg_access (wg_id, user_id, access, granted_seq) VALUES (%s, %s, 'read', 0)", wg, self.user
        )
        self.desk.execute("UPDATE hub.task SET wg_id = %s WHERE id = %s", wg, task)
        return wg

    def revoke(self, wg: str) -> None:
        """The user reads the workgroup no more."""
        self.desk.execute("UPDATE hub.wg_access SET revoked_seq = 1 WHERE wg_id = %s AND user_id = %s", wg, self.user)

    def lead(self, task: str, **delta: float) -> None:
        """Another orchestrator of the user leads the task."""
        assert self.crew.release.lead("set", {"task_id": task}, until=self.crew.later(**delta))[0] == 200
