"""Scenes of `POST /v1/device/pr-outcomes` for the tests of its page (`test_pr_outcomes_page.py`): a random but
reproducible one with every kind of row a report reads (`Scene`), and pages of one kind with a chosen number of items
(`Plain`). Rows are written directly, in the caller's transaction and without triggers."""

from __future__ import annotations

import random
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any, cast
from uuid import UUID

import psycopg
from psycopg.types.json import Jsonb

from agent_hub.coordinator import store as coordinator
from agent_hub.device.access import DeviceView
from agent_hub.tasks import completion, obligations
from agent_hub.tasks.obligations import Facts

NOW = datetime(2026, 12, 25, 9, 0, tzinfo=UTC)
WORDS1 = ("ok", "missing", "stale")
WORDS2 = ("clean", "defects", "missing", "stale", "model")

Link = tuple[UUID, int, str, UUID, UUID | None, UUID]
"""`(wg_id, epoch, tag, task_id, session_id, org_id)`."""
Pull = tuple[UUID, UUID, str, int, str | None]
"""`(repo_id, org_id, full_name, number, head)`; without a head the hub has no row of it."""


class Rows:
    """Rows written directly, with IDs of a seeded generator."""

    def __init__(self, connection: psycopg.Connection[Any], seed: int) -> None:
        self.connection = connection
        self.pick = random.Random(seed)
        connection.execute("SET LOCAL session_replication_role = replica")

    def id(self) -> UUID:
        return UUID(int=(0x01A1 << 112) | (7 << 76) | (2 << 62) | self.pick.getrandbits(60))

    def time(self) -> datetime:
        return NOW - timedelta(minutes=self.pick.randint(1, 600))

    def add(self, table: str, **values: Any) -> None:
        kept = {name: value for name, value in values.items() if value is not None}
        marks = ", ".join(["%s"] * len(kept))
        self.connection.execute(f"INSERT INTO hub.{table} ({', '.join(kept)}) VALUES ({marks})", list(kept.values()))

    def device(self, ident: UUID, kind: str, org: UUID | None) -> None:
        self.add("device", id=ident, kind=kind, owner_org=org, kem_pub=b"0" * 32, sig_pub=b"0" * 32, state="active",
                 enrolled_at=NOW, agent_version="1", os="linux", arch="x86_64", updated_at=NOW)  # fmt: skip

    def org(self, ident: UUID, wgs: tuple[UUID, ...], user: UUID) -> None:
        self.add("org", id=ident, private=False, default_wg=wgs[0], created_by=user, created_at=NOW, log_head_seq=0,
                 log_head_hash="0" * 64)  # fmt: skip
        for wg in wgs:
            self.add("wg", id=wg, org_id=ident, is_default=False, created_seq=1)

    def repo(self, org: UUID, name: str, *, listed: bool = True, coordinated: bool = True) -> UUID:
        ident = self.id()
        self.add("core_repo", id=ident, org_id=org, full_name=name, listed_at=NOW, read_at=NOW,
                 unlisted_at=None if listed else NOW, coordinated=coordinated, reader="ok", reconcile_seconds=60,
                 open_issues=0)  # fmt: skip
        return ident

    def pull(self, org: UUID, repo: UUID, number: int, *, base: str = "develop", merged: bool = True) -> str:
        head = f"{self.pick.getrandbits(60):040x}"
        self.add("core_pull", id=self.id(), org_id=org, repo_id=repo, number=number, title="t", author="a",
                 draft=False, state="merged" if merged else "open", base=base, head="h", head_sha=head,
                 created_at=NOW, updated_at=NOW, counted=True, merge_ready=False, release=False, read_at=NOW,
                 written_by="reconcile", merged_at=self.time() if merged else None, **{"class": "waiting"})  # fmt: skip
        return head

    def named(self, org: UUID, repo: UUID, number: int, task: UUID) -> None:
        self.add("core_pull_task", id=self.id(), org_id=org, repo_id=repo, number=number, task_id=task, source="title",
                 at=NOW)  # fmt: skip

    def task(self, org: UUID, wg: UUID, user: UUID, number: int, *, state: str = "idle", todos: int = 0) -> UUID:
        ident, closed = self.id(), state == "closed"
        self.add("task", id=ident, org_id=org, wg_id=wg, owner_id=user, state=state, created_at=self.time(),
                 state_at=self.time(), last_activity_at=NOW, number=number, status_at=NOW, rank=f"a{number}z",
                 open_todos=todos, closed_at=NOW if closed else None,
                 status="completed" if closed else "inProgress")  # fmt: skip
        return ident

    def session(self, org: UUID, wg: UUID, user: UUID, task: UUID, device: UUID, **values: Any) -> UUID:
        ident = self.id()
        self.add("session", id=ident, task_id=task, org_id=org, wg_id=wg, owner_id=user, device_id=device,
                 **{"depth": 0, "state": "idle", "created_at": self.time(), "active_at": NOW, **values})  # fmt: skip
        return ident


def view_of(*orgs: tuple[UUID, tuple[UUID, ...]]) -> DeviceView:
    """The view of a device in these organizations and workgroups, as far as a report reads it."""
    found = [
        SimpleNamespace(org=SimpleNamespace(id=org), org_id=str(org), wgs=tuple(str(wg) for wg in wgs))
        for org, wgs in orgs
    ]
    return DeviceView(device_id="device", orgs=cast(Any, tuple(found)))


class Scene(Rows):
    """Two organizations with listed, unlisted and not coordinated core repositories, one to nine tasks in every state
    with sessions on four devices, links with and without outcomes, facts and obligations in every state, coordinator
    states with carried runs, model fallbacks, holds and credit."""

    def __init__(self, connection: psycopg.Connection[Any], seed: int) -> None:
        super().__init__(connection, seed)
        pick = self.pick
        self.orgs = (self.id(), self.id())
        self.wgs = (self.id(), self.id(), self.id())
        self.user = self.id()
        self.own, self.platform, self.foreign, self.executor = (self.id() for _ in range(4))
        self.device(self.own, "org", self.orgs[0])
        self.device(self.foreign, "org", self.orgs[0])
        self.device(self.platform, "platform", None)
        self.device(self.executor, "platform", None)
        self.org(self.orgs[0], (self.wgs[0], self.wgs[2]), self.user)
        self.org(self.orgs[1], (self.wgs[1],), self.user)
        for org in self.orgs:
            if pick.random() < 0.6:
                self.add("credit_account", org_id=org, balance_micro_usd=pick.choice([-5, 0, 7]))
        self.pulls: list[Pull] = []
        for org in self.orgs:
            for index in range(3):
                listed, coordinated = index != 2 or pick.random() < 0.5, index != 1 or pick.random() < 0.6
                self._pulls(org, f"example-org/r{index}", listed=listed, coordinated=coordinated)
        self.links: list[Link] = []
        self.sessions: list[UUID] = []
        for number in range(1, pick.randint(1, 9) + 1):
            self._task(number)
        self.owed: list[tuple[UUID, str]] = []
        self._obligations()

    def _pulls(self, org: UUID, name: str, *, listed: bool, coordinated: bool) -> None:
        repo = self.repo(org, name, listed=listed, coordinated=coordinated)
        for number in range(1, 7):
            head = None
            if self.pick.random() >= 0.2:
                base = self.pick.choice(["develop", "develop", "main"])
                head = self.pull(org, repo, number, base=base, merged=self.pick.random() < 0.75)
            self.pulls.append((repo, org, name, number, head))

    def _task(self, number: int) -> None:
        pick = self.pick
        wg = pick.choice([self.wgs[0], *self.wgs])
        org = self.orgs[1] if wg == self.wgs[1] else self.orgs[0]
        state = pick.choice(["idle", "idle", "idle", "working", "closed", "failed"])
        task = self.task(org, wg, self.user, number, state=state, todos=pick.choice([0, 0, 0, 1]))
        for seq, moved in enumerate(["working", "idle", "closed", "idle"][: pick.randint(0, 4)], 1):
            self.add("task_transition", task_id=task, seq=seq, state=moved, at=self.time())
        if pick.random() < 0.6:
            self.add("task_attention", task_id=task, org_id=org, wg_id=wg, owner_id=self.user, category="done",
                     reason="idle", since=NOW, seq=1, subagents_total=0, subagents_active=0,
                     updated_at=NOW)  # fmt: skip
        sessions = self._sessions(org, wg, task)
        for _ in range(pick.choice([1, 1, 2, 3, 8])):
            session = None if pick.random() < 0.05 else pick.choice(sessions)
            self._link(org, wg, task, session)
        if pick.random() < 0.25:
            self.add("review2_fallback", id=self.id(), task_id=task, program="codex-app-server", preferred="p",
                     model=f"m{number}", reason="quota", created_at=self.time())  # fmt: skip
        for _ in range(pick.randint(0, 3)):
            repo, owner, _name, pull, _head = pick.choice(self.pulls)
            self.named(owner, repo, pull, task)
        if pick.random() < 0.5:
            state_of = self._driven(task)[1]
            state_of[coordinator.OTHERS] = dict(self._driven(task) for _ in range(pick.randint(0, 3)))
            self.add("task_mode", task_id=task, mode=coordinator.MODE, version=1, state="on", chosen_by=self.user,
                     way="web", changed_at=NOW, driver_state=Jsonb(state_of), wg_id=wg)  # fmt: skip

    def _sessions(self, org: UUID, wg: UUID, task: UUID) -> list[UUID]:
        pick = self.pick
        found: list[UUID] = []
        for index in range(pick.randint(1, 3)):
            device = pick.choice([self.own] * 5 + [self.platform] * 2 + [self.foreign])
            plain = ["idle"] * 5 + ["stopped"] * 3 + ["working"]
            states: list[tuple[str, str | None]] = [(name, None) for name in plain]
            states += [("suspended", "model_quota_exhausted"), ("suspended", "credit_exhausted")]
            state, why = pick.choice(states)
            values: dict[str, Any] = {"state": state, "state_reason": why}
            if found and pick.random() < 0.3:
                values.update(depth=1, parent_session_id=found[0], agent_path=str(index + 1))
            session = self.session(org, wg, self.user, task, device, **values)
            for seq, moved in enumerate(["working", "idle", "working", "idle"][: pick.randint(0, 4)], 1):
                self.add("session_transition", session_id=session, seq=seq, state=moved, at=self.time(),
                         received_at=self.time())  # fmt: skip
            if pick.random() < 0.2:
                self.add("urgency_hold", id=self.id(), session_id=session, task_id=task, org_id=org, urgency="low",
                         threshold=1, variant="general", free_percent=1, measured_at=NOW, held_at=NOW)  # fmt: skip
            found.append(session)
        self.sessions += found
        return found

    def _link(self, org: UUID, wg: UUID, task: UUID, session: UUID | None) -> None:
        pick, tag = self.pick, f"{len(self.links) + 1:042d}A"
        outcome = pick.choice([None, None, "merged", "merged", "closed"])
        at = None if outcome is None else self.time()
        self.add("pr_link", wg_id=wg, epoch=1, tag=tag, task_id=task, session_id=session,
                 linked_by=self.user if session is None else None, created_at=self.time(), outcome=outcome,
                 outcome_at=at, outcome_seen_at=at)  # fmt: skip
        self.links.append((wg, 1, tag, task, session, org))
        if session is not None and pick.random() < 0.1:
            self.add("pr_involvement", id=self.id(), wg_id=wg, epoch=1, tag=tag, task_id=task, session_id=session,
                     role="resolved_conflicts", sealed="A" * 379, at=NOW, created_at=NOW)  # fmt: skip
        if pick.random() < 0.15:
            self.add("pr_link_outcome_booking", wg_id=wg, epoch=1, tag=tag, booked_at=NOW)
        if outcome == "merged" and pick.random() < 0.6:
            first = (None, None) if pick.random() < 0.4 else (pick.choice(WORDS1), pick.choice(WORDS2))
            kept = [first, *([(pick.choice(WORDS1), pick.choice(WORDS2))] if pick.random() < 0.4 else [])]
            for seq, (review1, review2) in enumerate(kept, 1):
                self.add("merge_review", wg_id=wg, epoch=1, tag=tag, seq=seq, at=self.time(), review1=review1,
                         review2=review2)  # fmt: skip

    def _driven(self, task: UUID) -> tuple[str, dict[str, Any]]:
        """A pull request the coordinator drives for the task, at its head or at another one, with two judgements."""
        pick = self.pick
        repo, org, name, number, head = pick.choice([pull for pull in self.pulls if pull[4] is not None])
        self.named(org, repo, number, task)
        carry = [{"run": run, "outcome": pick.choice(["carried", "carried", "changed"])} for run in (1, 2)]
        at = head if pick.random() < 0.85 else "f" * 40
        return f"{name}#{number}", {"head": at, "number": number, "repo": name, "step": "closed", "carry": carry}

    def _obligations(self) -> None:
        pick = self.pick
        used: set[tuple[UUID, int]] = set()
        for wg, epoch, tag, task, _session, org in self.links:
            if pick.random() < 0.45:
                continue
            own = pick.random() < 0.6
            pull = pick.choice(self.pulls) if not own or pick.random() < 0.6 else None
            if pull is not None and (pull[0], pull[3]) in used:
                pull = None
            if pull is None and not own:
                continue
            if pull is not None:
                used.add((pull[0], pull[3]))
            owner = task if pick.random() < 0.9 else pick.choice(self.links)[3]
            ident = self.id()
            self.add("merge_obligation", id=ident, org_id=org, wg_id=wg, task_id=owner, epoch=epoch if own else None,
                     tag=tag if own else None, repo_id=None if pull is None else pull[0],
                     number=None if pull is None else pull[3], opened_at=self.time())  # fmt: skip
            self.owed.append((ident, tag))
            for seq, step in enumerate(self._steps(epoch, tag, own=own), 1):
                self.add("merge_obligation_step", obligation_id=ident, seq=seq, at=self.time(), **step)

    def _steps(self, epoch: int, tag: str, *, own: bool) -> Iterator[dict[str, Any]]:
        pick = self.pick
        if pick.random() < 0.95:
            yield {"kind": "facts", "source": pick.choice(["device", "hub"]), "review1": pick.choice(WORDS1),
                   "review2": pick.choice(WORDS2)}  # fmt: skip
        if not own and pick.random() < 0.5:
            yield {"kind": "linked", "epoch": epoch, "tag": tag}
        if pick.random() < 0.4:
            yield {"kind": "instructed"}
        if pick.random() < 0.6:
            yield {"kind": "facts", "source": "device", "review1": pick.choice(["ok", "ok", "stale"]),
                   "review2": pick.choice(["defects", "defects", "clean", "missing"])}  # fmt: skip
        if pick.random() < 0.2:
            yield {"kind": "met"}

    def view(self) -> DeviceView:
        first = (self.orgs[0], (self.wgs[0], self.wgs[2]) if self.pick.random() < 0.8 else (self.wgs[0],))
        return view_of(first, *([(self.orgs[1], (self.wgs[1],))] if self.pick.random() < 0.7 else []))

    def page(self) -> list[completion.Item]:
        """A page of 1 to `MAX_ITEMS` items: reported links, some twice, some of no link or of another session."""
        return [self._item() for _ in range(self.pick.choice([1, 2, 5, 12, 30, completion.MAX_ITEMS]))]

    def _item(self) -> completion.Item:
        pick, kind = self.pick, self.pick.random()
        _wg, epoch, tag, _task, owner, _org = pick.choice(self.links)
        session = owner or self.sessions[0]
        if kind < 0.05:
            session, tag = self.id(), f"{9999:042d}A"
        elif kind < 0.1:
            session = pick.choice(self.sessions)
        outcome = pick.choice(["merged"] * 8 + ["closed", "open"])
        facts = self._facts() if outcome == "merged" and pick.random() < 0.9 else None
        pull = None
        if outcome == "merged" and pick.random() < 0.7:
            _repo, _owner, name, number, _head = pick.choice(self.pulls)
            pull = (name.replace("example", "Example") if pick.random() < 0.3 else name, number)
            if pick.random() < 0.07:
                pull = ("example-org/none", 3)
        instructed = None
        if self.owed and pick.random() < 0.3:
            same = [ident for ident, owed in self.owed if owed == tag]
            instructed = pick.choice(same) if same and pick.random() < 0.8 else self.id()
        return completion.Item(str(session), epoch, tag, outcome, self.time(), facts, instructed, pull)

    def _facts(self) -> Facts:
        kind = self.pick.random()
        if kind < 0.2:
            return obligations.UNKNOWN
        if kind < 0.25:
            return Facts("none", "none")
        if kind < 0.45:
            return Facts("ok", "clean")
        return Facts(self.pick.choice([*WORDS1, "unread"]), self.pick.choice([*WORDS2, "unread", "none"]))


class Plain(Rows):
    """Pages of one kind: each task has two reported links of merged core pull requests and one open link, so it stays
    open and the page closes nothing."""

    def __init__(self, connection: psycopg.Connection[Any]) -> None:
        super().__init__(connection, 1191)
        self.home, self.wg, self.user, self.own, self.platform, self.executor = (self.id() for _ in range(6))
        self.org(self.home, (self.wg,), self.user)
        self.add("credit_account", org_id=self.home, balance_micro_usd=7)
        self.device(self.own, "org", self.home)
        self.device(self.platform, "platform", None)
        self.device(self.executor, "platform", None)
        self.repos = [(self.repo(self.home, f"example-org/r{index}"), f"example-org/r{index}") for index in range(3)]
        self.number = 0

    def view(self) -> DeviceView:
        return view_of((self.home, (self.wg,)))

    def page(self, count: int, facts: Facts, *, device: UUID, waiting: bool = False) -> list[completion.Item]:
        """`count` items with these facts; `waiting`: the main sessions are suspended for model quota."""
        items: list[completion.Item] = []
        state = {"state": "suspended", "state_reason": "model_quota_exhausted"} if waiting else {}
        task = session = self.home
        for index in range(count):
            self.number += 1
            if index % 2 == 0:
                task = self.task(self.home, self.wg, self.user, self.number)
                session = self.session(self.home, self.wg, self.user, task, device, **state)
                self._linked(task, session, f"o{self.number:041d}A")
            tag, (repo, name) = f"w{self.number:041d}A", self.repos[index % 3]
            self._linked(task, session, tag)
            self.pull(self.home, repo, self.number)
            self.named(self.home, repo, self.number, task)
            items.append(completion.Item(str(session), 1, tag, "merged", self.time(), facts, None, (name, self.number)))
        return items

    def _linked(self, task: UUID, session: UUID, tag: str) -> None:
        self.add("pr_link", wg_id=self.wg, epoch=1, tag=tag, task_id=task, session_id=session, created_at=self.time())
