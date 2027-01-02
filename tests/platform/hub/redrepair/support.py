"""The scene of the tests of the repairs of a red branch (ADR-4983): the listed repository of the tests of the red
branches (`tests.platform.hub.pulls.redbranch.support.World`) in the organization of the operations suites, whose
devices, tasks and sessions take the orders. Both share one clock."""

from __future__ import annotations

from datetime import timedelta
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import psycopg

from agent_hub import redrepair
from agent_hub.crypto.encoding import format_time
from agent_hub.crypto.ids import uuid7
from agent_hub.jobs import runner
from agent_hub.pulls.redbranch import store as branches
from agent_hub.redrepair import jobs, settings, store
from agent_hub.redrepair.case import Hub
from agent_hub.sessions.effects import Effects
from tests.platform.hub.operations.support import Ops
from tests.platform.hub.pulls.redbranch.support import GITHUB_ID, OWNER, World, sha
from tests.platform.hub.tasks.support import audit_rows

LETTERS = "bcdef"
REPO = "invented-org/core"
LIGHT = "light.yml"
"""The one light workflow of the reviewed list of these tests (the fixture `listed_light`)."""
RUN, SUITE = 900, 90
"""The workflow run of a failed check and its check suite."""
MINUTE = 60
OVER_TEN = 11 * MINUTE
"""A little more than the time after which the end of a task or session counts."""
OVER_PAUSE = 31 * MINUTE
OVER_HOUR = 61 * MINUTE


class Red(World):
    """The red branches of the repository and what the hub orders for them."""

    def __init__(self, ops: Ops, writer: psycopg.Connection[Any]) -> None:
        super().__init__(writer)
        self.ops, self.clock = ops, ops.hub.clock
        self.passes = jobs.Passes()

    # --- the branches ---

    def broken(self, *pulls: int | None, **results: str) -> None:
        """The branch is green at `a`; then each pull request is merged (None: a commit without one), and only the last
        head is judged, red by `results`."""
        self.green("a")
        before = "a"
        for letter, number in zip(LETTERS, pulls or (None,), strict=False):
            self.push(letter, before, pull=number)
            before = letter
        self.check(before, **(results or {"types": "failure"}))
        assert self.step(MINUTE)

    def repaired(self, head: str, before: str, **results: str) -> None:
        """The head whose checks pass."""
        self.push(head, before)
        self.check(head, **(results or {"types": "success"}))
        assert self.step(MINUTE)

    # --- the tasks ---

    def linked(self, number: int, task: str, role: str = "created") -> None:
        self.ops.desk.execute(
            "INSERT INTO hub.core_pull_task (id, org_id, repo_id, number, task_id, role, source, operation_id, at)"
            " VALUES (%s, %s, %s, %s, %s, %s, 'operation', %s, %s)",
            *(uuid7(), self.org, self.repo, number, task, role, uuid7(), self.clock()),
        )

    def task(self, *pulls: int, state: str = "working") -> tuple[str, str]:
        """A task of the scene's writer that opened `pulls`, with its main session, both in a state of their own."""
        task, session = self.ops.session()
        for number in pulls:
            self.linked(number, task)
        if state == "closed":
            self.move(session, "stopped")
            self.close(task)
        elif state != "working":
            self.move(session, state)
        return task, session

    def close(self, task: str) -> None:
        now = self.clock()
        self.ops.desk.execute(
            "UPDATE hub.task SET state = 'closed', state_at = %s, closed_at = %s WHERE id = %s", now, now, task
        )

    def move(self, session: str, state: str) -> None:
        """The session takes `state` now."""
        now = self.clock()
        self.ops.desk.execute("UPDATE hub.session SET state = %s WHERE id = %s", state, session)
        self.ops.desk.execute(
            "INSERT INTO hub.session_transition (session_id, seq, state, at, received_at) SELECT %s,"
            " COALESCE(max(seq), 0) + 1, %s, %s, %s FROM hub.session_transition WHERE session_id = %s",
            *(session, state, now, now, session),
        )

    def main(self, task: str) -> str:
        """The newest main session of the task."""
        query = "SELECT id::text FROM hub.session WHERE task_id = %s AND depth = 0 ORDER BY created_at DESC LIMIT 1"
        return str(self.ops.desk.rows(query, task)[0][0])

    def tasks(self) -> list[str]:
        return [str(row[0]) for row in self.ops.desk.rows("SELECT id FROM hub.task ORDER BY created_at, id")]

    def brought(self, number: int) -> str:
        """A closed task of the scene's writer whose pull request `number` was merged into the branch; the task."""
        task, _session = self.task(number, state="closed")
        self.merged(number, "9")
        self.clock.advance(MINUTE)
        return task

    def coordinated(self, *, on: bool) -> None:
        """Whether the hub coordinates the repository or reads it only for the overview (ADR-1516)."""
        self.writer.execute("UPDATE hub.core_repo SET coordinated = %s WHERE id = %s", (on, self.repo))

    def unlisted(self, *, judged: bool) -> None:
        """The branch leaves the list; `judged`: the next sweep of the judge came after that."""
        self.writer.execute("UPDATE hub.core_branch SET unlisted_at = %s WHERE id = %s", (self.clock(), self.id()))
        if judged:
            with self.writer.transaction():
                branches.close_unlisted(self.writer, self.clock())

    def owned(self, task: str, user: Any) -> None:
        """The task belongs to `user` now."""
        self.ops.desk.execute("UPDATE hub.task SET owner_id = %s WHERE id = %s", user.id, task)

    def task_of(self, task: str) -> tuple[str, str]:
        """State and urgency of the task."""
        found = self.ops.desk.rows("SELECT state, urgency FROM hub.task WHERE id = %s", task)
        return found[0][0], found[0][1]

    def since(self) -> Any:
        """Since when the one repair is in its state."""
        return self.rows("SELECT since FROM hub.core_branch_repair")[0][0]

    def worked(self, number: int, task: str, state: str = "open") -> None:
        """A pull request the task opened for the repair."""
        now = self.clock()
        self.ops.desk.execute(
            "INSERT INTO hub.core_pull (id, org_id, repo_id, number, title, author, draft, state, base, head, head_sha,"
            " created_at, updated_at, class, counted, merge_ready, release, read_at, written_by)"
            " VALUES (%s, %s, %s, %s, 'A repair', 'someone', false, %s, 'develop', 'repair', %s, %s, %s, 'waiting',"
            " true, false, false, %s, 'reconcile')",
            *(uuid7(), self.org, self.repo, number, state, "7" * 40, now, now, now),
        )
        self.linked(number, task)

    def own(self, user: Any = None) -> None:
        """The setting of the repository: `user` (the scene's writer) owns the tasks of its repairs."""
        owner = UUID(str((user or self.ops.scene.writer).id))
        with self.writer.transaction():
            settings.put(self.writer, self.org, owner, REPO, UUID(str(self.ops.desk.wg)), now=self.clock())

    # --- the job ---

    def hub(self) -> Hub:
        config = self.ops.hub.app.state.hub.config
        return Hub(
            config.features, config.model_catalog, config.platform_root_key, config.device_online_seconds, Effects()
        )

    def pass_(self, seconds: float = 0, passes: jobs.Passes | None = None) -> dict[str, int]:
        """One pass of the job `seconds` later; the steps it made."""
        self.clock.advance(seconds)
        return (passes or self.passes).run(self.context())

    @staticmethod
    def wakes() -> int:
        """How often an event woke the job so far; without one only its timer begins a pass."""
        return runner.wakes(redrepair.JOB)

    def context(self) -> Any:
        config = self.ops.hub.app.state.hub.config
        return SimpleNamespace(pool=self.ops.hub.pool, clock=self.clock, config=config)

    def tell(self) -> int:
        """One pass of the job `redrepair.tell`; the number of devices it told."""
        return jobs.tell(self.context())

    def reports(self, session: str, state: str) -> None:
        """The device of the scene reports the transition of its session, as the outbox applies it."""
        self.ops.desk.transition(session, state, device=self.ops.device)

    def decide(self, connection: psycopg.Connection[Any]) -> store.Step:
        """The step of the one cause that is due, in the transaction of `connection`."""
        [(cause, repo, _new)] = store.due(connection)
        return store.step(connection, cause, repo, self.clock(), self.hub())

    # --- what it left ---

    def repair(self, kind: str | None = None, branch: str = "develop") -> tuple[str, str, int]:
        """State, reason and attempt of the repair of the newest cause (`kind`) of the branch."""
        found = self.rows(
            "SELECT p.state, p.reason, p.attempt FROM hub.core_branch_repair p"
            " JOIN hub.core_branch_red_cause c ON c.id = p.cause_id JOIN hub.core_branch_red e ON e.id = c.red_id"
            " JOIN hub.core_branch b ON b.id = e.branch_id WHERE b.name = %s AND (%s::text IS NULL OR c.kind = %s)"
            " ORDER BY c.since DESC, c.id DESC LIMIT 1",
            *(branch, kind, kind),
        )
        return found[0][0], found[0][1], found[0][2]

    def orders(self) -> list[tuple[Any, ...]]:
        """Each message: kind, attempt, task, whether it was delivered, and why the attempt failed."""
        return self.rows(
            "SELECT kind, attempt, task_id::text, delivered_at IS NOT NULL, failed FROM hub.core_branch_repair_order"
            " ORDER BY ordered_at, id"
        )

    def steps(self) -> list[tuple[str, str]]:
        """Step and reason of every audit row `branch.repair`, each checked against its contract."""
        return [(row[3]["step"], row[3]["reason"]) for row in audit_rows(self.ops.desk, store.AUDIT)]

    # --- the device ---

    def notices(self) -> list[dict[str, Any]]:
        answer = self.ops.fleet.client(self.ops.device).get("/v1/device/notices")
        assert answer.status_code == 200, answer.text
        return [item for item in answer.json()["notices"] if item["kind"] == "note"]

    def report(self, notice: dict[str, Any], session: str, outcome: str = "delivered") -> tuple[int, Any]:
        body = {"kind": "note", "outcome": outcome, "session_id": session, "covers": notice["covers"]}
        answer = self.ops.fleet.client(self.ops.device).post(f"/v1/device/notices/{notice['id']}", json=body)
        return answer.status_code, answer.json()

    def started(self, task: str, state: str = "prompt_delivering") -> str:
        """The task's newest main session runs on the scene's device and waits in `state`."""
        session = self.main(task)
        self.ops.desk.execute("UPDATE hub.session SET device_id = %s WHERE id = %s", self.ops.device.id, session)
        self.move(session, state)
        return session

    def elsewhere(self, task: str, state: str = "prompt_delivering") -> str:
        """The task's main session ended, and its next one waits in `state` on the scene's other device."""
        self.move(self.main(task), "stopped")
        self.clock.advance(1)
        session, desk = uuid7(), self.ops.desk
        desk.execute(
            "INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, device_id, depth, state, created_at)"
            " VALUES (%s, %s, %s, %s, %s, %s, 0, %s, %s)",
            *(session, task, desk.org, desk.wg, self.ops.scene.writer.id, self.ops.scene.other_device.id),
            *(state, self.clock()),
        )
        self.move(session, state)
        return session

    def handed(self, task: str, state: str = "prompt_delivering") -> str:
        """The device hands the one open message to the task's session, which works on it; its text."""
        session = self.started(task, state)
        [notice] = self.notices()
        assert notice["session_id"] == session
        self.move(session, "working")
        assert self.report(notice, session) == (200, {"state": "delivered"})
        return str(notice["text"])

    # --- the mirror and the measuring runs ---

    def failed_run(self, head: str, name: str, file: str = LIGHT, conclusion: str = "timed_out") -> None:
        """The mirror holds the workflow run of the failed check `name` of `head`."""
        now = self.clock()
        asked = "SELECT github_id FROM hub.core_check WHERE head_sha = %s AND name = %s"
        [(check,)] = self.rows(asked, sha(head), name)
        self.ops.desk.execute(
            "INSERT INTO hub.gh_check_run (id, owner, repository_id, head_sha, name, suite_id, status, conclusion,"
            " fact_digest, as_of, written_at, source)"
            " VALUES (%s, %s, %s, %s, %s, %s, 'completed', %s, sha256('a'), %s, %s, 'read')",
            *(check, OWNER, GITHUB_ID, sha(head), name, SUITE, conclusion, now, now),
        )
        self.attempt(head, 1, conclusion, file)

    def attempt(self, head: str, number: int, conclusion: str, file: str = LIGHT) -> None:
        """An ended attempt of that run."""
        now = self.clock()
        self.ops.desk.execute(
            "INSERT INTO hub.gh_workflow_run (id, owner, repository_id, head_sha, attempt, workflow_file, status,"
            " conclusion, linked_numbers, created_at, head_branch, head_repository_id, check_suite_id, fact_digest,"
            " as_of, written_at, source, event) VALUES (%s, %s, %s, %s, %s, %s, 'completed', %s, '{}', %s, %s, %s, %s,"
            " sha256('a'), %s, %s, 'read', 'push')",
            *(RUN, OWNER, GITHUB_ID, sha(head), number, f".github/workflows/{file}", conclusion, now, self.branch),
            *(GITHUB_ID, SUITE, now, now),
        )

    def measuring(self, *entries: str, verdict: str | None = None) -> str:
        """A measuring run that goes on and covers the runs `entries`, each with `verdict`."""
        run, job, now = uuid7(), uuid7(), self.clock()
        self.ops.desk.execute(
            "INSERT INTO hub.measuring_run (id, org_id, repo_id, head, started_by, state, created_at)"
            " VALUES (%s, %s, %s, %s, %s, 'measuring', %s)",
            *(run, self.org, self.repo, "a" * 40, self.ops.scene.writer.id, now),
        )
        self.ops.desk.execute(
            "INSERT INTO hub.measuring_job (id, org_id, run_id, kind, state, cores, seconds)"
            " VALUES (%s, %s, %s, 'test', 'waiting', 4, 1)",
            *(job, self.org, run),
        )
        done = (None, None, None) if verdict is None else ("a line", verdict, now)
        for entry in entries:
            self.ops.desk.execute(
                "INSERT INTO hub.measuring_row (org_id, run_id, list, entry, job_id, report, verdict, at)"
                " VALUES (%s, %s, 'test-results', %s, %s, %s, %s, %s)",
                *(self.org, run, entry, job, *done),
            )
        return str(run)

    def published(
        self, run: str, result: str | None = "pass", *, number: int = 77, age: timedelta = timedelta()
    ) -> None:
        """The run ended `age` ago, and the open pull request `number` holds `result` for each of its rows; None: its VM
        gave them none."""
        at = self.clock() - age
        if result is not None:
            old, new = (format_time(moment) for moment in (at - timedelta(days=3), at))
            self.ops.desk.execute(
                "UPDATE hub.measuring_row SET report = 'a line', verdict = %s, at = %s, enter_job_id = job_id,"
                " was = entry || %s, becomes = entry || %s WHERE run_id = %s",
                *(result, at, f",{old},1.5,2,pass,", f",{new},1.5,2,{result},", run),
            )
        self.ops.desk.execute(
            "UPDATE hub.measuring_run SET state = 'done', commit_sha = %s, number = %s, ended_at = %s WHERE id = %s",
            *(sha("7"), number, at, run),
        )
        self.worked(number, self.task()[0])
