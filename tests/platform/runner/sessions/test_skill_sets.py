"""U-RUN-skills: the amender `skills.org` against the real store and outbox (ADR-433 sections 4 and 5).

The organization's source is a sealed `settings.skills` event kept in `runner.skill_settings` and opened with the
organization's key; the guest version is the current golden's. A start that gets the set records the sealed
`session.status` `skills` event and the outbox audit row `session.skills` in one transaction; a start whose source
cannot be read records the same with the error and fails `skills_unavailable`. Only GitHub is a double here.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from typing import Any

import pytest

from agent_runner.crypto.log import vectors as v
from agent_runner.sessions.records import LocalSession
from agent_runner.sessions.start import StartFailed
from agent_runner.skills import fetch, session_request, settings
from agent_runner.skills.manifest import Skill, SkillFile, SkillSet, Source

from ..reconcile.rig import Rig, seal, standard_world
from .kit import ORG, OWNER, TASK, WG, Kit, kit, session_id

SHA = "f" * 40
SOURCE = {"repo": "example-org/team-skills", "ref": "main", "manifest": "skills.json"}


def local() -> LocalSession:
    return LocalSession(
        id=session_id(7),
        task_id=TASK,
        org_id=ORG,
        wg_id=WG,
        vm_id=None,
        parent_id=None,
        depth=0,
        state="sandbox_ready",
        claude_session_id=None,
        model_access="platform",
        model_id=None,
        owner_id=OWNER,
        created_at=datetime(2026, 12, 2, tzinfo=UTC),
        ready_at=None,
        ended_at=None,
    )


async def keep_source(k: Kit) -> str:
    """The organization's source as an admin's sealed event, kept as the inbox keeps it; its event ID."""
    org = next(iter(k.env.world.orgs.values()))
    event = seal(org, "alice", "settings.skills", scope="org", label="skills", body={"source": SOURCE}, ref=ORG)
    async with k.env.pool.connection() as conn:
        assert await settings.keep(
            conn,
            org_id=ORG,
            target_id=ORG,
            event_id=event["header"]["id"],
            scope_seq=4,
            author_sig=str(v.sig_pk("alice")),
            sealed=event,
        )
    return str(event["header"]["id"])


def run(rig: Rig, monkeypatch: pytest.MonkeyPatch, loaded: SkillSet | fetch.Failed) -> tuple[Any, ...]:
    async def main() -> tuple[Any, ...]:
        async with rig.env(standard_world()) as env:
            k = await kit(env)
            setting = await keep_source(k)
            monkeypatch.setattr(session_request, "_env", lambda _context: k.session_env)

            async def load(
                _context: object, owner: str, source: Source, *, scope: tuple[str, str], note: object = None
            ) -> SkillSet:
                assert (owner, source, note) == (OWNER, Source(**SOURCE), k.session_env.line)
                assert len(scope) == 2  # the session's organization and workgroup
                if isinstance(loaded, fetch.Failed):
                    raise loaded
                return loaded

            monkeypatch.setattr(fetch, "load", load)
            request: dict[str, Any] = {"harness": {"context_markdown": "c"}}
            failed = None
            try:
                await session_request.amend(env.context, local(), request)
            except StartFailed as error:
                failed = error.reason
            statuses = [body for header, body in await k.pushed_events() if header["kind"] == "session.status"]
            return request, failed, await k.of_kind("audit"), statuses, setting

    return asyncio.run(main())


def test_a_start_gets_the_set_and_records_it_in_the_store(rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    loaded = SkillSet(Source(**SOURCE), SHA, (Skill("review-rules", (SkillFile("SKILL.md", b"---\n"),)),))
    request, failed, audits, statuses, setting = run(rig, monkeypatch, loaded)
    assert failed is None
    assert request["harness"]["skills"] == loaded.body()
    assert [(a["action"], a["result"], a["detail"]) for a in audits] == [
        (
            "session.skills",
            "ok",
            {"outcome": "loaded", "origin": "org", "sha": SHA, "setting": setting, "skills": 1, "error": None},
        )
    ]
    assert statuses == [
        {
            "state": "skills",
            "outcome": "loaded",
            "origin": "org",
            **SOURCE,
            "sha": SHA,
            "skills": ["review-rules"],
            "error": None,
        }
    ]


def test_a_source_that_cannot_be_read_fails_the_start_loudly(rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    request, failed, audits, statuses, setting = run(rig, monkeypatch, fetch.Failed("source_not_found", None))
    assert failed == "skills_unavailable"
    assert "skills" not in request["harness"]
    assert [(a["result"], a["detail"]["error"], a["detail"]["setting"]) for a in audits] == [
        ("failed", "source_not_found", setting)
    ]
    assert [(s["outcome"], s["sha"], s["error"]) for s in statuses] == [("failed", None, "source_not_found")]
