"""A listed core repository whose branches get pushes, checks and lists as GitHub's deliveries bring them, for the tests
of the red branches (ADR-4679). Every commit is named by one letter."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

import psycopg

from agent_doubles.github import webhooks as gh
from agent_doubles.github.repos import CheckRun, CommitStatus
from agent_hub.pulls.lists import mark
from agent_hub.pulls.redbranch import store
from agent_hub.pulls.sync import new_id
from tests.platform.hub.conftest import FIXED_NOW, FixedClock
from tests.platform.hub.ghmirror.support import Sent, stored
from tests.platform.hub.pulls.test_core_handoff import ORG, double, hand, listed

GITHUB_ID = 7
OWNER = "invented-org"
"""The GitHub owner of the repository, as the mirror names it."""
START = FIXED_NOW.replace(microsecond=0)
MAX_AGE = timedelta(hours=72)
TESTS, TIMES = "heavy results", "times"


def sha(letter: str) -> str:
    return letter * 40


class Stopped(BaseException):
    """The process ends here: nothing after it runs, and no handler of an error either."""


class World:
    """One listed repository with a clock of its own; `branch` is the one the methods mean."""

    def __init__(self, writer: psycopg.Connection[Any], branch: str = "develop") -> None:
        self.writer, self.branch = writer, branch
        self.clock = FixedClock(START)
        self.repo = listed(writer)
        self.seq = 0
        writer.execute("UPDATE hub.core_repo SET github_id = %s WHERE id = %s", (GITHUB_ID, self.repo))

    @property
    def org(self) -> UUID:
        return UUID(ORG)

    def rows(self, query: str, *params: Any) -> list[tuple[Any, ...]]:
        return self.writer.execute(query, params).fetchall()

    def id(self) -> UUID:
        return UUID(str(self.rows("SELECT id FROM hub.core_branch WHERE name = %s", self.branch)[0][0]))

    def deliver(self, event: str, payload: Mapping[str, Any]) -> None:
        self.seq += 1
        hand(self.writer, event, payload, self.seq, at=int((self.clock() - FIXED_NOW).total_seconds()))

    @property
    def at(self) -> int:
        return int(self.clock().timestamp())

    # --- what GitHub sends ---

    def push(self, after: str, before: str = "0", *, forced: bool = False, pull: int | None = None) -> None:
        """A push of the commit `after`, the merge of the pull request `pull`; the default `before` creates the
        branch."""
        payload = gh.push(double(), f"refs/heads/{self.branch}", sha(before), sha(after), self.at)
        self.deliver("push", {**payload, "forced": forced})
        if pull is not None:
            self.merged(pull, after)

    def check(self, head: str, **results: str | None) -> None:
        """A run of each named check on `head` with its result; None while it runs, `_` stands for a space."""
        for name, result in results.items():
            state = "completed" if result is not None else "in_progress"
            run = CheckRun(self.seq + 1, name.replace("_", " "), sha(head), state, result)
            self.deliver("check_run", gh.check_run(double(), run, "completed" if result else "created", self.at))

    def status(self, head: str, name: str, state: str) -> None:
        self.deliver("status", gh.status(double(), CommitStatus(self.seq + 1, sha(head), name, state), self.at))

    def light_checks(self, head: str, *, types: str = "success", runs: str = "success") -> None:
        """The checks of `head` as this platform's repository has them: the type check, the two lists, and `check`,
        which turns red with any of them."""
        self.check(head, types=types, check="success" if types == runs == "success" else "failure")
        self.status(head, TESTS, runs)
        self.status(head, TIMES, "success")

    def platform_run(
        self,
        head: str,
        *,
        static: str = "success",
        tests: str = "success",
        runs: str = "success",
        web: str = "success",
        first: str = "success",
        second: str = "success",
        by_hand: bool = False,
    ) -> None:
        """The light checks of `head` as `.github/workflows/platform-pr-check.yml` reports a push to develop: the job
        `platform tests` runs the static checks, then the guards, then judges the lists, whose statuses are posted only
        when the static checks passed. `tests` is the guards; `first` and `second` are the two jobs of the consistency
        tests beside it (ADR-1998). `check` and `light checks of develop` are green only when every part is. A run
        started `by_hand` posts two statuses more."""
        result = "success" if static == tests == runs == "success" else "failure"
        both = "success" if result == web == first == second == "success" else "failure"
        self.check(
            head,
            static="success",
            platform_consistency_tests_1_of_2=first,
            platform_consistency_tests_2_of_2=second,
            web_checks_and_release_build=web,
            platform_tests=result,
            check=both,
        )
        if static == "success":
            self.status(head, "heavy results check", runs)
            self.status(head, "response times check", "success")
        self.status(head, "light checks of develop", both)
        if by_hand:
            self.status(head, "platform-static / static (workflow_dispatch)", static)
            self.status(head, "platform-pr-check / check (workflow_dispatch)", both)

    def merged(self, number: int, head: str, owner: str = OWNER) -> None:
        """The pull request `number` whose merge gave the commit `head`, as the hub mirrors it from a delivery of the
        GitHub owner `owner`."""
        now = self.clock()
        self.writer.execute(
            "INSERT INTO hub.core_pull (id, org_id, repo_id, number, title, author, draft, state, base, head, head_sha,"
            " created_at, updated_at, merged_at, class, counted, merge_ready, release, read_at, written_by)"
            " VALUES (%s, %s, %s, %s, 'A change', 'someone', false, 'merged', %s, 'feature', %s, %s, %s, %s, 'waiting',"
            " true, false, false, %s, 'reconcile')",
            (new_id(now), ORG, self.repo, number, self.branch, "9" * 40, now, now, now, now),
        )
        self.writer.execute(
            "INSERT INTO hub.gh_pull (id, owner, repository_id, number, state, merged, draft, head_ref, head_sha,"
            " base_ref, base_sha, label_ids, labels, created_at, closed_at, merged_at, merge_sha, auto_merge,"
            " declared_switches, text_seq, text_digest, fact_digest, seq, as_of, written_at, source)"
            " VALUES (%s, %s, %s, %s, 'closed', true, false, 'feature', %s, %s, %s, '{}', '{}', %s, %s,"
            " %s, %s, false, '{}', 1, sha256('t'), sha256('f'), 1, %s, %s, 'delivery')",
            (number, owner, GITHUB_ID, number, "9" * 40, self.branch, "8" * 40, now, now, now, sha(head), now, now),
        )

    def running(self, head: str, status: str, *, owner: str = OWNER, attempt: int = 1, name: str = "ci") -> None:
        """The state of the workflow run of `head` as a delivery of `owner` names it; a run begins when it is first
        named."""
        self.writer.execute(
            "INSERT INTO hub.gh_workflow_run (id, repository_id, head_sha, attempt, status, linked_numbers,"
            " fact_digest, seq, as_of, written_at, source, owner, workflow_name) VALUES (5, %s, %s, %s, %s, '{}',"
            " sha256('f'), 1, %s, %s, 'delivery', %s, %s) ON CONFLICT (id, attempt, owner)"
            " DO UPDATE SET status = EXCLUDED.status",
            (GITHUB_ID, sha(head), attempt, status, self.clock(), self.clock(), owner, name),
        )

    def workflow(self, head: str, action: str) -> None:
        """The delivery of the workflow run of `head`, stored as the webhook route stores it; the projector of the
        mirror takes it."""
        payload = gh.workflow_run(
            double(),
            sha(head),
            action,
            self.at,
            conclusion="success" if action == "completed" else None,
            branch=self.branch,
        )
        stored(self.writer, Sent("workflow_run", payload), self.clock())

    # --- the lists and what the check names mean ---

    def rule(self, org: str | None = ORG, stuck: int = 120) -> None:
        """What the check names mean, for the organization or, without one, for every organization."""
        self.writer.execute(
            "INSERT INTO hub.core_branch_rule (id, org_id, repo, tests_check, times_check, list_branches, carriers,"
            " ignored_checks, stuck_minutes, set_at)"
            " VALUES (%s, %s, 'invented-org/core', %s, %s, '{develop}', '{check}', '{release gate}', %s, %s)",
            (new_id(self.clock()), org, TESTS, TIMES, stuck, self.clock()),
        )

    def platform_rule(self) -> None:
        """The rule the migration writes for this platform's own repository, for the listed one."""
        self.writer.execute(
            "INSERT INTO hub.core_branch_rule (id, org_id, repo, tests_check, times_check, list_branches, carriers,"
            " ignored_checks, stuck_minutes, lists_after_checks, set_at)"
            " SELECT %s, %s, 'invented-org/core', tests_check, times_check, list_branches, carriers, ignored_checks,"
            " stuck_minutes, lists_after_checks, set_at FROM hub.core_branch_rule"
            " WHERE org_id IS NULL AND repo = 'dfxswiss/agent'",
            (new_id(self.clock()), ORG),
        )

    def lost(self, name: str = "test-results") -> None:
        """GitHub does not answer for the list `name` of the newest head."""
        self.writer.execute(
            "UPDATE hub.core_list SET failed_at = %s WHERE repo_id = %s AND branch = %s AND list = %s",
            (self.clock(), self.repo, self.branch, name),
        )

    def runs(self, ignored_until: datetime | None = None, /, **ages: timedelta | None) -> None:
        """The list of the test runs as the newest head has it: each run by its age, None for one never made."""
        self._read("test-results", ages, ignored_until)

    def times(self, **ages: timedelta | None) -> None:
        """The list of the response times as the newest head has it, as `runs`."""
        self._read("response-times", ages)

    def _read(self, name: str, ages: Mapping[str, timedelta | None], ignored_until: datetime | None = None) -> None:
        now = self.clock()
        self.writer.execute(
            "INSERT INTO hub.core_list (org_id, repo_id, branch, list, path, seen_sha, seen_at, blob_sha, written_at)"
            " VALUES (%s, %s, %s, %s, 'list.csv', %s, %s, %s, %s)"
            " ON CONFLICT (repo_id, branch, list) DO UPDATE SET failed_at = NULL",
            (ORG, self.repo, self.branch, name, "7" * 40, now, mark("7" * 40), now),
        )
        for entry, age in ages.items():
            self.writer.execute(
                "INSERT INTO hub.core_list_row (org_id, repo_id, branch, list, entry, state, at, result, ignored_until)"
                " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s) ON CONFLICT (repo_id, branch, list, entry)"
                " DO UPDATE SET state = EXCLUDED.state, at = EXCLUDED.at, result = EXCLUDED.result,"
                " ignored_until = EXCLUDED.ignored_until",
                (
                    ORG,
                    self.repo,
                    self.branch,
                    name,
                    entry,
                    "never" if age is None else "run",
                    None if age is None else now - age,
                    None if age is None else "pass",
                    ignored_until,
                ),
            )
        self.writer.execute(
            "UPDATE hub.core_branch SET lists_sha = head_sha WHERE repo_id = %s AND name = %s", (self.repo, self.branch)
        )

    # --- the judge ---

    def step(self, seconds: float = 0) -> bool:
        """Judge the branch `seconds` later; whether something changed."""
        now = self.clock.advance(seconds)
        with self.writer.transaction():
            return store.step(self.writer, self.id(), now) is not None

    def green(self, head: str, before: str = "0") -> None:
        """A push whose checks pass, judged green."""
        self.push(head, before)
        self.check(head, types="success")
        assert self.step(60)

    def light(self) -> store.Light | None:
        found = [light for light in store.lights(self.writer, self.org) if light.branch == self.branch]
        return found[0] if found else None

    def state(self) -> tuple[str, datetime] | None:
        light = self.light()
        return None if light is None else (light.state, light.since)

    def causes(self) -> dict[str, store.Cause]:
        """The open causes of the branch, which is red."""
        light = self.light()
        assert light is not None
        assert light.red is not None
        return {cause.kind: cause for cause in light.red.causes}

    def audit(self) -> list[tuple[Any, ...]]:
        return self.rows(
            "SELECT detail->>'step', detail->>'reason', detail->>'before', detail->>'causes' FROM hub.audit"
            " WHERE action = 'branch.red' ORDER BY seq"
        )

    def written(self) -> list[tuple[Any, ...]]:
        """The state of every row of the judge: a row written again has another `xmin`."""
        return [
            row
            for table in (
                "core_branch",
                "core_branch_head",
                "core_branch_red",
                "core_branch_red_cause",
                "core_branch_notice",
                "audit",
            )
            for row in self.rows(f"SELECT '{table}', ctid::text, xmin::text FROM hub.{table} ORDER BY 2")
        ]
