"""The test kit of the conflict watch and its neighbours (`agent_runner.github.watch`): a guest that takes prompts, the
deliverer's parts the watch uses, the task's recorded pull requests and the worlds of migration numbers. These were the
branch keeper's test helpers (`test_keeper.py`), which left with the keeper (ADR-1316 work package P9a)."""

from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from agent_runner.crypto.encoding import b64u_encode
from agent_runner.crypto.ids import uuid7
from agent_runner.github import signing, watch
from agent_runner.prompts.resume import PLATFORM_WAKE, RESUMED

from ..operations.kit import TASK, WG
from .conftest import REPO
from .run10_kit import R10, FilesGuest
from .test_merge_base import world


@dataclass
class PromptGuest(FilesGuest):
    """The run10 guest that also takes prompts."""

    prompts: list[tuple[str, str, str, str | None]] = field(default_factory=list)

    shared: list[str] = field(default_factory=list)
    """The prompt IDs of `prompts` marked as notices that may share a turn (ADR-5761)."""

    async def register_prompt(
        self, sid: str, prompt_id: str, text: str, speaker: str | None = None, *, shared: bool = False
    ) -> None:
        self._call("register_prompt", (sid, prompt_id))
        self.prompts.append((sid, prompt_id, text, speaker))
        if shared:
            self.shared.append(prompt_id)


@dataclass
class Deliverer:
    """The deliverer's parts the watch uses: a real lock per session and the sessions whose prompt waits for it."""

    env: Any
    resumed: list[str] = field(default_factory=list)
    locked: list[str] = field(default_factory=list)
    answer: str = RESUMED
    locks: dict[str, asyncio.Lock] = field(default_factory=dict)
    wanted: set[str] = field(default_factory=set)

    def lock(self, session_id: str) -> asyncio.Lock:
        self.locked.append(session_id)
        return self.locks.setdefault(session_id, asyncio.Lock())

    @property
    def resumer(self) -> Deliverer:
        return self

    async def wake(self, session: Any, amend: Any = None, reason: str | None = None) -> str:
        assert reason == PLATFORM_WAKE  # a resume without it never leaves `resuming` (ADR-1495 section 7, addendum)
        self.resumed.append(session.id)
        return self.answer


async def opened(r: R10, sid: str, number: int = 1, **result: Any) -> None:
    """A succeeded `github.create_pull_request` of the task."""
    async with r.ok.env.pool.connection() as conn:
        await conn.execute(
            "INSERT INTO runner.operation (id, session_id, task_id, wg_id, type, state, params, result)"
            " VALUES (%s, %s, %s, %s, 'github.create_pull_request', 'succeeded', %s, %s)",
            (
                uuid7(),
                sid,
                TASK,
                WG,
                json.dumps({"repo": REPO, "head": "feature", "base": "main", "title": "Feature"}),
                json.dumps({"number": number, "url": "https://github.test/pull/1", **result}),
            ),
        )


async def state(r: R10, sid: str, value: str) -> None:
    async with r.ok.env.pool.connection() as conn:
        await conn.execute("UPDATE runner.session SET state = %s WHERE id = %s", (value, sid))


async def ready(r: R10) -> tuple[str, Deliverer]:
    """An idle main session whose workspace holds the pull request's branch, the pull request recorded."""
    sid = await r.session()
    assert (await r.run(sid, "github.checkout", {"repo": REPO, "ref": "feature"})).state == "succeeded"
    await opened(r, sid)
    await state(r, sid, "idle")
    return sid, Deliverer(r.ok.kit.session_env)


SEED = bytes(range(32))
SIGNED = {
    "signing_key": {
        "alg": "ssh-ed25519",
        "seed": b64u_encode(SEED),
        "public": signing.public_line(SEED, "agent"),
    }
}
"""The acting user's signing key: the task's commits are signed with it."""


def keyed_world(**extra_files: Any) -> dict[str, Any]:
    """`world()` with the signing key registered at the account, so GitHub verifies the task's commits."""
    data = world(**extra_files)
    data["users"][0]["ssh_signing_keys"] = [signing.public_line(SEED, "agent")]
    return data


def guest(tmp_path: Path) -> PromptGuest:
    return PromptGuest(root=tmp_path / "guest")


def item(sid: str) -> watch.Candidate:
    return watch.Candidate(sid, REPO, 1)


DECLARATION = json.dumps({"series": [{"name": "db", "dir": "db"}]})
MINE = "db/0002_mine.sql"
THEIRS = {".agent/migrations.json": DECLARATION, "db/0001_a.sql": "a\n", "db/0002_theirs.sql": "theirs\n"}
"""The base takes the number of the branch's own migration `MINE`."""
IDS = {
    ".agent/migrations.json": DECLARATION,
    ".agent/migration-ids.json": json.dumps({"series": ["db"]}),
    "db/0001_a.sql": "a\n",
    "db/20261203101530_theirs.sql": "theirs\n",
}
"""The base switched `db` to IDs (ADR-504 section 6) and took the ID `20261203101530` the branch's `OWN_ID` has too."""
OWN_ID = "db/20261203101530_own.sql"
