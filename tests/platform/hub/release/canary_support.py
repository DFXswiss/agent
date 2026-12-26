"""Helpers of the canary suites (ADR-1821 section 13): a release request with the writer's approvals, the canary task
the release page creates for it, its merge, the closed device that runs the release, and GitHub's answer for the
canary branch."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, cast
from uuid import UUID

from agent_hub.crypto.ids import uuid7
from agent_hub.merging import executor
from agent_hub.release import canary, gate, rollout, text
from agent_hub.scheduler import reschedule
from tests.platform.hub.contexts.support import Checkpoints, error
from tests.platform.hub.merging.support import VERSION, Engine, Writer, grant
from tests.platform.hub.orgs.support import Actor, new_id
from tests.platform.hub.release.support import (
    Authenticator,
    approve,
    configure_mailbox,
    enroll,
    github_facts,
    release_text,
    scene_release,
)
from tests.platform.hub.release.test_release_facts import Tokens, reader

COMMIT = "c" * 40
"""The merge commit the fake writer reports: the release commit of the rollout."""
BEFORE, MADE = "7" * 40, "8" * 40
"""The head of the canary branch before the canary, and the commit the canary made."""


def head(sha: str | None = MADE, *parents: str, valid: bool = True) -> dict[str, Any]:
    """GitHub's answer for the head of the canary branch (`facts.HEAD_QUERY`); None: no such branch."""
    if sha is None:
        return {"data": {"repository": {"ref": None}}}
    signature = {"isValid": valid, "state": "VALID" if valid else "INVALID"}
    nodes = [{"oid": item} for item in parents or (BEFORE,)]
    target = {"oid": sha, "signature": signature, "parents": {"nodes": nodes}}
    return {"data": {"repository": {"ref": {"target": target}}}}


@dataclass
class Release:
    """One release request of the scene and its canary (module docstring)."""

    checkpoints: Checkpoints
    request: str
    task: str = field(default_factory=new_id)
    session: str = ""

    @classmethod
    def approved(cls, checkpoints: Checkpoints, key_of: Callable[..., Authenticator] = enroll) -> Release:
        """A release request with one approval of the scene's writer, which orders the merge (`gate.REQUIRED`), given
        with a dedicated approval passkey or with the key `key_of` makes (`sign_in_key`)."""
        scene_release(checkpoints)
        scene = checkpoints.scene
        for item in (scene.device.id, scene.other_device.id):  # a rollout touches the platform's own devices only
            checkpoints.outbox.desk.execute(
                "UPDATE hub.device SET kind = 'platform', owner_org = NULL WHERE id = %s", item
            )
        writer = scene.writer
        assert grant(checkpoints, writer.id, base="main", release=True)[0] == 200
        _mailbox, device = configure_mailbox(checkpoints)
        release = release_text(checkpoints.outbox.hub.clock())
        seq, signed = device.propose(release)
        key = key_of(checkpoints, writer.id)
        status, body = approve(checkpoints, writer, device, key, release, seq=seq, proposal_sig=signed)
        assert status == 200, body
        checkpoints.outbox.desk.execute("UPDATE hub.merge_request SET policy_version = %s", VERSION)
        return cls(checkpoints, text.request_id(release))

    @property
    def desk(self) -> Any:
        return self.checkpoints.outbox.desk

    @property
    def hub(self) -> Any:
        return self.checkpoints.outbox.hub

    @property
    def device(self) -> Actor:
        return cast(Actor, self.desk.scene.device)

    def body(self, actor: Actor | None = None, **extra: Any) -> dict[str, Any]:
        """The body of `POST /v1/tasks` the release page sends."""
        events = self.desk.task_events(actor or self.desk.scene.writer, self.task)
        return {"task_id": self.task, "wg_id": self.desk.wg, "events": events, "release_request": self.request, **extra}

    def create(self) -> Release:
        """The canary task, created by the writer."""
        status, found = error(self.desk.scene.writer.browser.post("/v1/tasks", json=self.body()))
        assert status == 200, found
        self.session = found["session"]["session_id"]
        return self

    def merge(self, *, relying: bool = True) -> None:
        """One pass of the merge executor over the head somebody approved at GitHub (section 7); without the relying
        party it refuses the release."""
        github_facts(self.checkpoints)
        if relying:
            gate.relying(self.hub.config)
        executor.run_pass(self.hub.pool, self.hub.clock, assessor=Engine(), writer=Writer())

    def close(self, *, commit: str = COMMIT) -> None:
        """Close the device for the request, its runner on `commit`."""
        with self.hub.pool.connection() as connection, connection.transaction():
            assert rollout.pause(connection, UUID(self.device.id), COMMIT, self.request, self.hub.clock()).done
        self.desk.execute("UPDATE hub.device SET runner_commit = %s WHERE id = %s", commit, self.device.id)

    def settle(self, answer: Any = None, *, status: int = 200) -> int:
        """One pass of the job over the canaries: GitHub's `answer` (the branch before the canary by default) is kept,
        then each canary is judged from the database."""
        tokens = Tokens(str(self.desk.org))
        body = head(BEFORE, "6" * 40) if answer is None else answer
        canary.read_heads(self.hub.pool, self.hub.clock, tokens, reader=reader(tokens, body, status))
        return canary.settle(self.hub.pool, self.hub.clock)

    def bind(self) -> rollout.Outcome:
        """`agent-hub release canary` on the device and the release commit."""
        now, online = self.hub.clock(), self.hub.config.device_online_seconds
        with self.hub.pool.connection() as connection, connection.transaction():
            return canary.run(connection, UUID(self.device.id), COMMIT, self.request, now=now, online=online)

    def place(self) -> str | None:
        """One pass of the scheduler over the workgroup; the device of the canary's first session."""
        reschedule.reschedule(self.hub.app.state.hub, [UUID(str(self.desk.wg))])
        [(found,)] = self.desk.rows("SELECT device_id::text FROM hub.session WHERE id = %s", self.session)
        return None if found is None else str(found)

    def running(self) -> Release:
        """The canary at work on the closed device: created, merged, the branch read, closed, bound and placed."""
        self.create()
        self.merge()
        self.settle()
        self.close()
        assert self.bind().running
        assert self.place() == self.device.id
        self.desk.walk(self.session, "prompt_delivering", "working")
        return self

    def did(self, *types: str, state: str = "succeeded") -> None:
        """Operations of the canary's session on its device, finished a second later than all before."""
        self.hub.clock.advance(1)
        now = self.hub.clock()
        for name in types:
            self.desk.execute(
                "INSERT INTO hub.operation (id, org_id, wg_id, task_id, session_id, device_id, actor_id, type, state,"
                " created_at, finished_at) SELECT %s, org_id, wg_id, task_id, id, device_id, owner_id, %s, %s, %s, %s"
                " FROM hub.session WHERE id = %s",
                uuid7(),
                name,
                state,
                now,
                now if state == "succeeded" else None,
                self.session,
            )

    def stored(self) -> tuple[Any, ...]:
        """State and reason of the canary."""
        [found] = self.desk.rows("SELECT state, reason FROM hub.release_canary WHERE task_id = %s", self.task)
        return tuple(found)
