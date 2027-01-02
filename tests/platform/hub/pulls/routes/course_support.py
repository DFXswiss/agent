"""The scene of the tests of the course of the open pull requests (ADR-1516 section 17): pull requests of a core and of
a covered repository with every end and reopening, as GitHub names them and as far as the hub keeps them itself, and two
counts of them over time: one of what the test invented, which knows neither the stored times nor the stored lines
(`Story.expected`), and one of the times, the tasks and the repositories as they are stored (`Stored`)."""

from __future__ import annotations

import asyncio
from collections.abc import Iterable
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from itertools import zip_longest
from typing import Any

from cryptography.hazmat.primitives.asymmetric import rsa

from agent_hub import github_access
from agent_hub.pulls import course, lives, persons
from agent_hub.pulls.github_app import AppCredentials, GitHubApp
from tests.platform.hub.credentials.support import Desk
from tests.platform.hub.pulls.github_double import FakePull, FakeRepo, GitHub, iso
from tests.platform.hub.pulls.routes.covered_support import CoveredSeed
from tests.platform.hub.pulls.routes.test_pull_overview import count, put

CORE, COVERED, LATER = "example-org/app", "example-org/tool", "example-org/later"
FREE = "third-org/free"
"""A repository of which the hub keeps only what the platform created (ADR-4675)."""
HOURS = {None: 0, "24h": 24, "3d": 72, "7d": 168}
HEAD = "a" * 40


@dataclass(frozen=True)
class Past:
    """A pull request the test invents: when it was opened and closed, whose it is (None without a task), its branches
    where it is a release pull request (`head`, `base`), which counts at no time (ADR-1516 section 18), and whether the
    hub keeps a row of it."""

    repo: str
    number: int
    opened: tuple[datetime, ...]
    closed: tuple[datetime, ...]
    wg: str | None
    person: str | None
    flow: tuple[str, str] | None
    kept: bool

    @property
    def is_open(self) -> bool:
        return len(self.opened) > len(self.closed)

    @property
    def updated(self) -> datetime:
        return max((*self.opened, *self.closed))

    def was_open(self, at: datetime, age: str | None) -> bool:
        """Whether it was open at `at` and older than `age` then."""
        old = age is None or self.opened[0] < at - timedelta(hours=HOURS[age])
        return old and any(
            start <= at and (end is None or at < end) for start, end in zip_longest(self.opened, self.closed)
        )

    def bar(self, wgs: Iterable[str]) -> str:
        """Whose it is for a caller who reads `wgs`."""
        if self.wg is None:
            return persons.NOBODY
        return str(self.person) if self.wg in wgs else persons.HIDDEN

    def at_github(self) -> FakePull:
        ends = [("ClosedEvent", iso(at)) for at in self.closed]
        if not self.is_open and self.number % 2 == 0:  # GitHub answers a merge as both events
            ends.insert(-1, ("MergedEvent", ends[-1][1]))
        head, base = self.flow or (f"feature-{self.number}", "develop")
        return FakePull(
            self.number,
            HEAD,
            head=head,
            base=base,
            title=f"Pull {self.number}",
            state="OPEN" if self.is_open else "CLOSED",
            created=iso(self.opened[0]),
            updated=iso(self.updated),
            closed_at=None if self.is_open else iso(self.closed[-1]),
            events=ends + [("ReopenedEvent", iso(at)) for at in self.opened[1:]],
        )


class Story:
    """The hub, GitHub as a double, and the pull requests both of them hold."""

    def __init__(self, desk: Desk, seed: CoveredSeed, key: rsa.RSAPrivateKey) -> None:
        self.desk, self.seed = desk, seed
        self.context: Any = desk.hub.app.state.hub
        self.start = desk.hub.clock().replace(microsecond=0)
        self.repos: dict[str, str] = {}
        self.pasts: list[Past] = []
        self.tasks: dict[tuple[str, str], str] = {}
        self.github = GitHub()
        credentials = AppCredentials(app_id=42, installation_id=77, key=key)
        self.app = GitHubApp(
            credentials,
            transport=self.github.transport(),
            clock=lambda: desk.hub.clock().timestamp(),
            api_url="https://api.github.test",
        )
        self.scope = github_access.Scope(str(seed.org))
        self.reader = lives.Reader(self.app, self.scope)

    # --- the repositories and their pull requests

    def add_repo(self, name: str, *, covered: bool) -> None:
        now = self.desk.hub.clock()
        self.seed.now = now
        github_id = 7001 + len(self.repos)
        values: dict[str, Any] = {"read_at": now, "reconciled_at": now, "github_id": github_id}
        self.repos[name] = self.seed.covered(name, **values) if covered else self.seed.repo(name, **values)
        self.github.repos[name] = FakeRepo(github_id=github_id)
        self.scope._publish(self.scope._number(), 0.0, (frozenset(self.repos), False))

    def add(
        self,
        repo: str,
        opened: tuple[float, ...],
        closed: tuple[float, ...] = (),
        *,
        whose: tuple[str, str] | None = None,
        flow: tuple[str, str] | None = None,
        kept: bool = True,
    ) -> Past:
        """A pull request opened and closed these hours before the start of the story."""
        wg, person = whose or (None, None)
        number = len(self.pasts) + 1
        past = Past(repo, number, self._before(opened), self._before(closed), wg, person, flow, kept)
        self.pasts.append(past)
        self.write(past)
        return past

    def _before(self, hours: tuple[float, ...]) -> tuple[datetime, ...]:
        """These times, in whole seconds as GitHub names them."""
        return tuple(self.start - timedelta(seconds=round(count * 3600)) for count in hours)

    def write(self, past: Past) -> None:
        """The pull request at GitHub, in the hub's rows where it keeps it, and the platform's record of its task."""
        self.github.repos[past.repo].pulls[past.number] = past.at_github()
        task = None if past.wg is None or past.person is None else self.task(past.wg, past.person)
        repo, covered = self.repos[past.repo], past.repo != CORE
        values: dict[str, Any] = {"created_at": past.opened[0], "updated_at": past.updated}
        if past.flow is not None:
            values |= {"release": True, "head": past.flow[0], "base": past.flow[1]}
        if not past.is_open:
            values |= {"state": "closed", "closed_at": past.closed[-1]}
        if covered:
            if past.kept:
                platform = past.repo == FREE
                self.seed.covered_pull(repo, past.number, responsible_task=task, platform=platform, **values)
            elif task is not None:
                self._record(past, task)
            return
        if past.kept:
            if past.flow is not None:
                values |= {"counted": False, "class": "release"}
            self.seed.pull(repo, past.number, **values)
        if task is not None:
            link = {"id": self.seed.id(), "org_id": self.seed.org, "repo_id": repo, "number": past.number}
            link |= {"operation_id": self.seed.id(), "task_id": task, "role": "created", "source": "operation"}
            self.seed.insert("core_pull_task", {**link, "at": self.start})

    def _record(self, past: Past, task: str) -> None:
        row: dict[str, Any] = {"id": self.seed.id(), "org_id": self.seed.org, "wg_id": past.wg, "repo": past.repo}
        row |= {"number": past.number, "head_sha": HEAD, "task_id": task}
        self.seed.insert(
            "pull_record_pull", {**row, "head_at": self.start, "created_at": self.start, "updated_at": self.start}
        )

    def task(self, wg: str, person: str) -> str:
        return self.tasks.setdefault((wg, person), "") or self._task(wg, person)

    def _task(self, wg: str, person: str) -> str:
        self.tasks[wg, person] = self.seed.task(wg, person)
        return self.tasks[wg, person]

    def change(self, past: Past, *, opened: bool) -> Past:
        """It is closed or reopened now, at GitHub and in the hub's own row."""
        now = self.desk.hub.clock().replace(microsecond=0)
        after = replace(past, opened=(*past.opened, now)) if opened else replace(past, closed=(*past.closed, now))
        self.pasts[self.pasts.index(past)] = after
        self.github.repos[past.repo].pulls[past.number] = after.at_github()
        self.seed.run(
            f"UPDATE hub.{'core_pull' if past.repo == CORE else 'covered_pull'} SET state = %(state)s,"
            " closed_at = %(closed)s, updated_at = %(now)s WHERE repo_id = %(repo)s AND number = %(number)s",
            {
                "state": "open" if opened else "closed",
                "closed": None if opened else now,
                "now": now,
                "repo": self.repos[past.repo],
                "number": past.number,
            },
        )
        return after

    def due(self, name: str) -> None:
        """GitHub is to be asked for the repository with the next pass of the reader."""
        now = {"now": self.desk.hub.clock(), "repo": self.repos[name]}
        self.seed.run("UPDATE hub.pull_life_repo SET due_at = %(now)s WHERE repo_id = %(repo)s", now)

    def assign(self, task: str, person: str) -> None:
        """Another person is responsible for the task, and nobody tells the course."""
        self.seed.run("UPDATE hub.task SET assignee_id = %(person)s WHERE id = %(id)s", {"person": person, "id": task})

    # --- the jobs

    def later(self, seconds: float) -> None:
        """The hub's clock moves on. Meanwhile its readers read every repository again, and the passes of the course
        noted each one that counts (`lives.NOTE`)."""
        self.desk.hub.clock.advance(seconds)
        now = self._now(self.desk.hub.clock())
        for table in ("core_repo", "covered_repo"):
            self.seed.run(
                f"UPDATE hub.{table} SET read_at = %(now)s, reconciled_at = CASE WHEN reconciled_at IS NOT NULL"
                " THEN %(now)s END WHERE org_id = %(org)s",
                now,
            )
        self.seed.run(
            "UPDATE hub.pull_life_repo SET counted_at = %(now)s WHERE org_id = %(org)s AND repo_id NOT IN"
            " (SELECT r.id FROM hub.covered_repo r WHERE r.org_id = %(org)s AND r.state <> 'covered')",
            now,
        )

    def _now(self, now: datetime) -> dict[str, Any]:
        return {"now": now, "org": self.seed.org}

    def count(self) -> int:
        """One pass of the page's figures and one of the course; how many organizations show another course."""
        count(self.desk)
        return course.run_job(self.context)

    def read(self) -> int:
        """One pass of the reader of GitHub; how many repositories it read."""
        self.github.queries.clear()
        return asyncio.run(self.reader.run(self.context))

    def complete(self) -> None:
        """The first passes: the repositories count, GitHub names their past, and the course is counted."""
        self.count()
        self.read()
        self.count()

    # --- what the answers have to be

    def expected(self, at: datetime, who: str | None, age: str | None, wgs: Iterable[str]) -> int:
        counted = [past for past in self.pasts if past.flow is None]
        return sum(past.was_open(at, age) and who in (None, past.bar(wgs)) for past in counted)


TIMES = """
SELECT l.repo_id::text, l.opened, l.closed, coalesce(p.platform, false), t.wg_id::text,
  coalesce(t.assignee_id, t.owner_id)::text
FROM hub.pull_life l
LEFT JOIN hub.core_pull c ON c.repo_id = l.repo_id AND c.number = l.number
LEFT JOIN hub.covered_pull p ON p.repo_id = l.repo_id AND p.number = l.number
LEFT JOIN hub.task t ON t.id = CASE WHEN c.id IS NOT NULL THEN c.responsible_task
  WHEN p.id IS NOT NULL THEN p.responsible_task ELSE l.task_id END
WHERE l.org_id = %s AND NOT coalesce(c.release, p.release, l.release, false)
"""
"""The stored times without the release pull requests; in the story every one with the stored fact `release` is one of
the flow."""


class Stored:
    """The pull requests open at a time, counted one by one from the rows of the hub: the stored times, the task each
    belongs to now with its workgroup and person, and the repositories the page counts now. It knows neither the
    invented pull requests nor the stored lines, and shares no code with either."""

    def __init__(self, story: Story) -> None:
        rows = story.desk.fleet.rows("SELECT repos FROM hub.core_pull_counted WHERE org_id = %s", story.seed.org)
        whole = {one["id"] for (repos,) in rows for one in repos if one["current"] and not one.get("only_created")}
        found = story.desk.fleet.rows(TIMES, story.seed.org)
        self.rows = [row[1:3] + row[4:] for row in found if row[0] in whole or row[3]]
        self.counts: dict[tuple[datetime, str | None, str | None, tuple[str, ...]], int] = {}

    def count(self, at: datetime, who: str | None, age: str | None, wgs: Iterable[str]) -> int:
        key = (at, who, age, tuple(sorted(wgs)))
        if key not in self.counts:
            self.counts[key] = sum(self._counts(row, *key) for row in self.rows)
        return self.counts[key]

    @staticmethod
    def _counts(row: tuple[Any, ...], at: datetime, who: str | None, age: str | None, wgs: tuple[str, ...]) -> bool:
        opened, closed, wg, person = row
        begun = sum(time <= at for time in opened) - sum(time <= at for time in closed)
        if begun != 1 or (age is not None and not (at - opened[0]).total_seconds() > HOURS[age] * 3600):
            return False
        bar = "none" if wg is None else person if wg in wgs else "hidden"
        return who is None or who == bar


def tell(desk: Desk, seed: CoveredSeed, key: rsa.RSAPrivateKey) -> Story:
    """Pull requests of the writer in three workgroups and of the admin in two, one of them read by the admin alone, and
    some without a task: open and ended before, within and after the windows and ages, closed and reopened, features and
    releases, kept by the hub and known to GitHub alone."""
    story = Story(desk, seed, key)
    story.add_repo(CORE, covered=False)
    story.add_repo(COVERED, covered=True)
    writer, admin, wg = str(desk.scene.writer.id), str(desk.scene.admin.id), str(desk.scene.wg)
    default, secret = workgroups(desk, seed)
    story.add(CORE, (900,), whose=(wg, writer))
    story.add(COVERED, (500,), (100,), whose=(wg, writer), kept=False)
    story.add(CORE, (400, 200), (300, 50), whose=(wg, writer), kept=False)
    story.add(COVERED, (90,), whose=(wg, writer))
    story.add(CORE, (10,), whose=(wg, writer), flow=("develop", "staging"))
    story.add(CORE, (650,), (20,), whose=(default, writer))
    story.add(COVERED, (600, 30), (500,), whose=(default, writer))
    story.add(COVERED, (300,), (5,), whose=(secret, writer))
    story.add(CORE, (48,), whose=(secret, writer))
    story.add(COVERED, (700,), (60,), whose=(wg, admin), kept=False)
    story.add(CORE, (169,), whose=(wg, admin))
    story.add(COVERED, (25,), whose=(wg, admin), flow=("develop", "main"))
    story.add(COVERED, (100,), whose=(secret, admin))
    story.add(CORE, (400,), (390,), kept=False)
    story.add(COVERED, (3,))
    story.add(CORE, (800,), (700,), kept=False)
    story.add(COVERED, (900,), (730,), kept=False)
    # release pull requests that ended or are open for long, kept by the hub and known to GitHub alone
    story.add(CORE, (500,), (200,), flow=("staging", "main"), kept=False)
    story.add(COVERED, (450,), (250,), whose=(wg, writer), flow=("develop", "master"), kept=False)
    story.add(COVERED, (350,), (40,), flow=("develop", "main"))
    story.add(CORE, (200,), flow=("staging", "main"))
    put(desk, [CORE])
    return story


def workgroups(desk: Desk, seed: CoveredSeed) -> tuple[str, str]:
    """The default workgroup, which every member of the scene reads, and a new one only the admin reads."""
    [(default,)] = desk.fleet.rows("SELECT id::text FROM hub.wg WHERE org_id = %s AND is_default", seed.org)
    secret = seed.id()
    seed.run(
        "INSERT INTO hub.wg (id, org_id, is_default, created_seq) VALUES (%(id)s, %(org)s, false, 0)",
        {"id": secret, "org": seed.org},
    )
    seed.run(
        "INSERT INTO hub.wg_access (wg_id, user_id, access, granted_seq, inherited)"
        " VALUES (%(wg)s, %(user)s, 'read', 0, true)",
        {"wg": secret, "user": str(desk.scene.admin.id)},
    )
    return str(default), secret
