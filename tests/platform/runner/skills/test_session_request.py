"""U-RUN-skills: the request amender `skills.org` (ADR-433 sections 4 and 5, `agent_runner.skills.session_request`).

A session of an organization without a source gets nothing and records nothing; with a source it gets the pinned set
as `harness.skills`, and every start records the sealed `session.status` `skills` and the audit row `session.skills`
in one transaction. Every failure - an unreadable setting, an older guest, a source that cannot be read - is recorded
the same way and fails the start with `skills_unavailable`. The amender runs on resume too.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

import pytest

from agent_runner.sessions import service
from agent_runner.sessions.extensions import request_amenders
from agent_runner.sessions.records import LocalSession
from agent_runner.sessions.start import StartFailed
from agent_runner.skills import fetch, session_request, settings
from agent_runner.skills.manifest import Skill, SkillFile, SkillSet, Source
from agent_runner.skills.settings import Setting, Unreadable
from agent_runner.subagents.guest_features import Change, Feature

SHA = "e" * 40
SETTING = "01a23652-0000-7000-8000-000000000009"
SOURCE = Source("example-org/team-skills", "main", "skills.json")
SET = SkillSet(SOURCE, SHA, (Skill("review-rules", (SkillFile("SKILL.md", b"---\n"),)),))
LARGE = SkillSet(SOURCE, SHA, (Skill("review-rules", (SkillFile("SKILL.md", b"x" * 60_000),)),))
"""A set only a guest takes that keeps the texts out of the harness (`ADR-433-on-demand`)."""


@dataclass
class Outbox:
    items: list[tuple[str, dict[str, Any]]] = field(default_factory=list)

    async def enqueue(self, _conn: object, kind: str, body: dict[str, Any]) -> None:
        self.items.append((kind, body))


@dataclass
class Env:
    outbox: Outbox = field(default_factory=Outbox)
    lines: list[str] = field(default_factory=list)
    transactions: int = 0
    storage_key: bytes = b"k"

    @asynccontextmanager
    async def transaction(self) -> AsyncIterator[object]:
        self.transactions += 1
        yield object()

    @asynccontextmanager
    async def read_transaction(self) -> AsyncIterator[object]:
        yield object()

    def at(self) -> str:
        return "2026-12-02T12:00:00.000Z"

    def line(self, text: str) -> None:
        self.lines.append(text)


def local() -> LocalSession:
    return LocalSession(
        id="01a23652-0000-7000-8000-000000000011",
        task_id="01a23652-0000-7000-8000-000000000012",
        org_id="01a23652-0000-7000-8000-000000000013",
        wg_id="01a23652-0000-7000-8000-000000000014",
        vm_id="vm-00000001",
        parent_id=None,
        depth=0,
        state="sandbox_ready",
        claude_session_id=None,
        model_access="platform",
        model_id=None,
        owner_id="01a23652-0000-7000-8000-000000000015",
        created_at=datetime(2026, 12, 2, tzinfo=UTC),
        ready_at=None,
        ended_at=None,
    )


def prepared(
    monkeypatch: pytest.MonkeyPatch,
    found: Setting | Unreadable | None,
    *,
    guest: bool = True,
    reads: bool = True,
    loaded: SkillSet | fetch.Failed = SET,
    caught_up: bool = True,
    after_pull: Setting | Unreadable | None = None,
) -> tuple[Env, list[dict[str, Any]]]:
    env = Env()
    events: list[dict[str, Any]] = []
    pulled: list[bool] = []

    async def load_setting(_conn: object, key: bytes, org: str, wg: str) -> Setting | Unreadable | None:
        assert (key, org, wg) == (b"k", local().org_id, local().wg_id)
        return after_pull if pulled else found

    async def caught(_context: object, org: str) -> bool:
        assert org == local().org_id
        pulled.append(True)
        return caught_up

    async def current(_pool: object, vm: str | None, version: Feature) -> bool:
        assert vm == "vm-00000001"
        assert version in {Change("ADR-433-skills"), Change("ADR-433-on-demand")}
        return guest if version == Change("ADR-433-skills") else reads

    async def load_set(
        _context: object, owner: str, source: Source, *, scope: tuple[str, str], note: object = None
    ) -> SkillSet:
        assert note == env.line
        assert (owner, source) == (local().owner_id, SOURCE)
        assert scope == (local().org_id, local().wg_id)  # the release of the session's workgroup (KONZEPT E-72 1B)
        if isinstance(loaded, fetch.Failed):
            raise loaded
        return loaded

    async def event(_conn: object, _outbox: object, session: LocalSession, **values: Any) -> None:
        assert session == local()
        events.append(values)

    monkeypatch.setattr(session_request, "_env", lambda _context: env)
    monkeypatch.setattr(settings, "load", load_setting)
    monkeypatch.setattr(session_request, "current_guest", current)
    monkeypatch.setattr(fetch, "load", load_set)
    monkeypatch.setattr(session_request, "session_event", event)
    monkeypatch.setattr(session_request, "_caught_up", caught)
    return env, events


def amend(request: dict[str, Any]) -> None:
    asyncio.run(session_request.amend(SimpleNamespace(pool=object()), local(), request))


def test_the_amender_is_registered_for_every_start_and_resume() -> None:
    found = [a for a in request_amenders() if a.name == "skills.org"]
    assert len(found) == 1
    assert found[0].on_resume is True
    assert found[0].amend is session_request.amend


def test_without_a_source_nothing_is_added_or_recorded(monkeypatch: pytest.MonkeyPatch) -> None:
    env, events = prepared(monkeypatch, None)
    request: dict[str, Any] = {"harness": {"context_markdown": "c"}}
    amend(request)
    assert request == {"harness": {"context_markdown": "c"}}
    assert (env.outbox.items, events, env.transactions) == ([], [], 0)


def test_no_source_counts_only_once_the_org_scope_was_pulled(monkeypatch: pytest.MonkeyPatch) -> None:
    """Review 1 round 9 of #433: a device that has not pulled the org scope to the end (newly assigned, or replaying
    it after migration 0076_skill_settings) may not have the setting yet - the start fails `settings_unreadable`
    instead of starting without the skills; a setting the catch-up pull brought is used."""
    env, events = prepared(monkeypatch, None, caught_up=False)
    with pytest.raises(StartFailed):
        amend({"harness": {"context_markdown": "c"}})
    detail = env.outbox.items[0][1]["detail"]
    assert (detail["error"], detail["setting"], detail["origin"]) == ("settings_unreadable", None, "org")
    assert events[0]["body"]["repo"] is None
    _env, _events = prepared(monkeypatch, None, after_pull=Setting("org", SETTING, SOURCE))
    request: dict[str, Any] = {"harness": {"context_markdown": "c"}}
    amend(request)
    assert request["harness"]["skills"] == SET.body()


class _Inbox:
    """`drained`, `pending` and `pull_all` of the inbox, as `_caught_up` sees them."""

    def __init__(self, org: str, *, waiting: list[bool], pulled: bool = True) -> None:
        self.org = org
        self.drained: set[str] = set()
        self.waiting = waiting
        self.pulled = pulled
        self.calls: list[str] = []

    async def pending(self, scope_id: str, kinds: Any) -> bool:
        assert (scope_id, tuple(kinds)) == (self.org, ("settings.skills",))
        self.calls.append("probe")
        if not self.waiting:
            raise RuntimeError("hub down")
        return self.waiting.pop(0)

    async def pull_all(self) -> int:
        self.calls.append("pull")
        if self.pulled:
            self.drained.add(self.org)
        return 0


def test_caught_up_pulls_once_when_a_setting_waits(monkeypatch: pytest.MonkeyPatch) -> None:
    from agent_runner.inbox import pull  # noqa: PLC0415

    org = local().org_id
    inbox = _Inbox(org, waiting=[True])
    monkeypatch.setattr(pull, "inbox_for", lambda _context: inbox)
    assert asyncio.run(session_request._caught_up(object(), org))
    assert asyncio.run(session_request._caught_up(object(), org))  # drained: neither a probe nor a pull
    assert inbox.calls == ["probe", "pull"]
    inbox.drained = set()
    assert not asyncio.run(session_request._caught_up(object(), org))  # the hub does not answer
    monkeypatch.setattr(pull, "inbox_for", lambda _context: None)
    assert not asyncio.run(session_request._caught_up(object(), org))  # not enrolled


def test_a_scope_held_on_another_kind_does_not_stop_an_org_without_a_source(monkeypatch: pytest.MonkeyPatch) -> None:
    """Review 1 round 10 of #433: the org scope stays held on an event of another kind (a profile waiting for its key
    after a rotation): no `settings.skills` is left after the cursor, so the start goes on without skills and records
    nothing; a setting that still waits after the pull fails the start instead."""
    from agent_runner.inbox import pull  # noqa: PLC0415

    org = local().org_id
    held = _Inbox(org, waiting=[False], pulled=False)
    monkeypatch.setattr(pull, "inbox_for", lambda _context: held)
    assert asyncio.run(session_request._caught_up(object(), org))
    assert held.calls == ["probe"]
    waits = _Inbox(org, waiting=[True, True], pulled=False)
    monkeypatch.setattr(pull, "inbox_for", lambda _context: waits)
    assert not asyncio.run(session_request._caught_up(object(), org))
    assert waits.calls == ["probe", "pull", "probe"]


def test_a_source_gives_the_pinned_set_and_records_it(monkeypatch: pytest.MonkeyPatch) -> None:
    env, events = prepared(monkeypatch, Setting("wg", SETTING, SOURCE))
    request: dict[str, Any] = {"harness": {"context_markdown": "c"}}
    amend(request)
    assert request["harness"]["skills"] == SET.body()
    assert events == [
        {
            "kind": "session.status",
            "body": {
                "state": "skills",
                "outcome": "loaded",
                "origin": "wg",
                **SOURCE.body(),
                "sha": SHA,
                "skills": ["review-rules"],
                "error": None,
            },
            "ts": "2026-12-02T12:00:00.000Z",
        }
    ]
    assert env.outbox.items == [
        (
            "audit",
            {
                "action": "session.skills",
                "result": "ok",
                "task_id": local().task_id,
                "session_id": local().id,
                "target_kind": "session",
                "target_id": local().id,
                "detail": {
                    "outcome": "loaded",
                    "origin": "wg",
                    "sha": SHA,
                    "setting": SETTING,
                    "skills": 1,
                    "error": None,
                },
            },
        )
    ]
    assert env.transactions == 1
    assert env.lines == [f"skills loaded session_id={local().id} origin=wg sha={SHA} error=None"]


def test_a_guest_that_pastes_the_skills_takes_a_set_within_its_bounds_and_no_larger_one(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """ADR-433 section 4: a set over the bounds of a guest without the change `ADR-433-on-demand` fails the start
    `guest_outdated` instead of a request the guest refuses; every other set starts there as before."""
    request: dict[str, Any] = {"harness": {"context_markdown": "c"}}
    prepared(monkeypatch, Setting("org", SETTING, SOURCE), reads=False)
    amend(request)
    assert request["harness"]["skills"] == SET.body()
    env, _events = prepared(monkeypatch, Setting("org", SETTING, SOURCE), reads=False, loaded=LARGE)
    request = {"harness": {"context_markdown": "c"}}
    with pytest.raises(StartFailed):
        amend(request)
    assert "skills" not in request["harness"]
    detail = env.outbox.items[0][1]["detail"]
    assert (detail["error"], detail["sha"]) == ("guest_outdated", SHA)
    prepared(monkeypatch, Setting("org", SETTING, SOURCE), loaded=LARGE)
    amend(request)
    assert request["harness"]["skills"] == LARGE.body()


@pytest.mark.parametrize(
    ("found", "guest", "loaded", "error", "sha"),
    [
        (Unreadable("org", SETTING), True, SET, "settings_unreadable", None),
        (Setting("org", SETTING, SOURCE), False, SET, "guest_outdated", None),
        (Setting("org", SETTING, SOURCE), True, fetch.Failed("source_not_found", None), "source_not_found", None),
        (Setting("org", SETTING, SOURCE), True, fetch.Failed("skill_invalid", SHA), "skill_invalid", SHA),
    ],
)
def test_every_failure_is_recorded_and_fails_the_start(  # noqa: PLR0917 - the parameters of one case
    monkeypatch: pytest.MonkeyPatch,
    found: Setting | Unreadable,
    guest: bool,
    loaded: SkillSet | fetch.Failed,
    error: str,
    sha: str | None,
) -> None:
    env, events = prepared(monkeypatch, found, guest=guest, loaded=loaded)
    request: dict[str, Any] = {"harness": {"context_markdown": "c"}}
    with pytest.raises(StartFailed) as failed:
        amend(request)
    assert failed.value.reason == "skills_unavailable"
    assert "skills" not in request["harness"]
    detail = {"outcome": "failed", "origin": found.origin, "sha": sha, "setting": SETTING, "skills": 0, "error": error}
    assert [(kind, body["result"], body["detail"]) for kind, body in env.outbox.items] == [("audit", "failed", detail)]
    # an unreadable setting names no source: the chat still gets the status, with null source fields
    source = {"repo": None, "ref": None, "manifest": None} if isinstance(found, Unreadable) else SOURCE.body()
    assert events[0]["body"] == {
        "state": "skills",
        "outcome": "failed",
        "origin": "org",
        **source,
        "sha": sha,
        "skills": [],
        "error": error,
    }


def test_the_environment_of_the_daemon(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(service, "service_for", lambda _context: None)
    with pytest.raises(StartFailed):
        session_request._env(object())
    monkeypatch.setattr(service, "service_for", lambda _context: SimpleNamespace(env="the env"))
    assert session_request._env(object()) == "the env"
