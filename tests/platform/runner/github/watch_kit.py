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
from agent_runner.github import moved_target, signing, watch
from agent_runner.prompts.resume import RESUMED

from ..operations.kit import TASK, WG
from .conftest import REPO
from .run10_kit import R10, FilesGuest
from .test_fork import FORK
from .test_fork import SUMMARY as FORK_SUMMARY
from .test_merge_base import APP, world


@dataclass
class PromptGuest(FilesGuest):
    """The run10 guest that also takes prompts."""

    prompts: list[tuple[str, str, str, str | None]] = field(default_factory=list)

    async def register_prompt(self, sid: str, prompt_id: str, text: str, speaker: str | None = None) -> None:
        self._call("register_prompt", (sid, prompt_id))
        self.prompts.append((sid, prompt_id, text, speaker))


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

    async def resume(self, session: Any) -> str:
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


async def fork_pull(r: R10) -> tuple[str, Deliverer, moved_target.Candidate]:
    """An idle main session whose pull request comes from the identity's fork (HOT-33), opened through the real
    operations: branch, commit and push in the fork, the pull request in the repository - as a draft, the only way a
    new pull request is opened (`ready_rule` `new_pull_not_draft`, `agent_runner.github.text_gate`)."""
    sid = await r.session()
    assert (await r.run(sid, "github.create_branch", {"repo": REPO, "branch": "work", "from": "main"})).state == (
        "succeeded"
    )
    assert (await r.run(sid, "github.checkout", {"repo": REPO, "ref": "main"})).state == "succeeded"
    (r.guest.work(sid) / "repos" / "octo-org" / "hello" / APP).write_text("x = 2\n")
    committed = await r.run(sid, "github.commit", {"repo": REPO, "branch": "work", "message": "Change."})
    assert committed.state == "succeeded", committed.answer
    assert committed.result is not None
    sha = str(committed.result["commit_sha"])
    assert (await r.run(sid, "github.push", {"repo": REPO, "branch": "work", "commit_sha": sha})).state == "succeeded"
    params: dict[str, Any] = {
        "repo": REPO,
        "head": "work",
        "base": "main",
        "title": "Change from the fork",
        "body": FORK_SUMMARY,
        "draft": True,
    }
    made = await r.run(sid, "github.create_pull_request", params)
    assert made.state == "succeeded", made.answer
    assert made.result is not None
    assert made.result["fork"] == FORK
    await state(r, sid, "idle")
    return sid, Deliverer(r.ok.kit.session_env), moved_target.Candidate(sid, REPO, int(made.result["number"]))
