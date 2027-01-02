"""Helpers of the merge request suites (ADR-1660): a pull request of a repository the scene's organization keeps, as
the hub's reader keeps it, linked to a task of the scene's workgroup; the routes; a fake decision engine and a fake
writer."""

from __future__ import annotations

import base64
import secrets
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any
from uuid import UUID

from psycopg.types.json import Jsonb

from agent_hub.automerge import basestate
from agent_hub.crypto.ids import uuid7
from agent_hub.merging.policy import GONE, REMOVED, Assessment, Pinned, Written
from tests.platform.hub.agents.support import stored_agent
from tests.platform.hub.automerge.support import UNMOVED
from tests.platform.hub.contexts.support import Checkpoints, error
from tests.platform.hub.contexts.test_pr_watch import scene

REPO = "DFXswiss/agent"
"""A repository the scene's organization keeps (`repo_id`), in another case: a request names it in any case."""
HEAD = "b" * 40
VERSION = "policy-v1"


def grants_path(checkpoints: Checkpoints) -> str:
    return f"/v1/workgroups/{checkpoints.scene.wg}/merge-grants"


def requests_path(checkpoints: Checkpoints) -> str:
    return f"/v1/workgroups/{checkpoints.scene.wg}/merge-requests"


def freeze_path(checkpoints: Checkpoints) -> str:
    return f"/v1/orgs/{checkpoints.scene.org}/merge-freeze"


def repo_id(checkpoints: Checkpoints, org: str | None = None, name: str = "dfxswiss/agent") -> str:
    """The listed core repository `name` of `org` (the scene's by default), created on first use."""
    desk = checkpoints.outbox.desk
    owner = org or str(desk.org)
    rows = desk.rows("SELECT id::text FROM hub.core_repo WHERE org_id = %s AND full_name = %s", owner, name)
    if rows:
        return str(rows[0][0])
    ident = uuid7()
    desk.execute(
        "INSERT INTO hub.core_repo (id, org_id, full_name, listed_at, reader, reconcile_seconds)"
        " VALUES (%s, %s, %s, now(), 'ok', 60)",
        ident,
        owner,
        name,
    )
    return str(ident)


def pull(
    checkpoints: Checkpoints,
    number: int,
    *,
    task: str | None = None,
    base: str = "develop",
    head: str = HEAD,
    org: str | None = None,
    name: str = "dfxswiss/agent",
    read: Any = None,
) -> str:
    """Pull request `number` of the core repository `name` (`dfxswiss/agent` by default) as the reader keeps it for
    `org` (the scene's by default), read at `read` (the database's now when None), open into `base` at `head`, linked
    to `task` (a new task of the scene when None); the task."""
    desk = checkpoints.outbox.desk
    if task is None:
        task, _session = checkpoints.outbox.session()
    repo = repo_id(checkpoints, org, name)
    owner = org or str(desk.org)
    desk.execute(
        "INSERT INTO hub.core_pull (id, org_id, repo_id, number, title, author, draft, state, base, head, head_sha,"
        " created_at, updated_at, class, counted, merge_ready, release, read_at, written_by) VALUES (%s, %s, %s, %s,"
        " 'Invented change', 'dev-one', false, 'open', %s, 'feature', %s, now(), now(), 'waiting', true, false, false,"
        " COALESCE(%s, now()), 'reconcile')",
        uuid7(),
        owner,
        repo,
        number,
        base,
        head,
        read,
    )
    desk.execute(
        "INSERT INTO hub.core_pull_task (id, org_id, repo_id, number, task_id, source, at)"
        " VALUES (%s, %s, %s, %s, %s, 'title', now())",
        uuid7(),
        owner,
        repo,
        number,
        task,
    )
    return task


def involve(
    checkpoints: Checkpoints,
    number: int,
    task: str,
    tag: str,
    role: str,
    *,
    repo: str | None = None,
    wg: str | None = None,
) -> None:
    """`task` involved in the pull request `number` by `role` under `tag` in the workgroup `wg` (the scene's by
    default): a row of `hub.pr_involvement` and its task link of `hub.core_pull_task` under the same ID, as
    `contexts.involvement.register` writes them, for the repository row `repo` (the listed one by default)."""
    desk, ident = checkpoints.outbox.desk, uuid7()
    desk.execute(
        "INSERT INTO hub.pr_involvement (id, wg_id, epoch, tag, task_id, session_id, role, sealed, at, created_at)"
        " VALUES (%s, %s, 1, %s, %s, %s, %s, %s, now(), now())",
        ident,
        wg or desk.wg,
        tag,
        task,
        uuid7(),
        role,
        "A" * 379,
    )
    desk.execute(
        "INSERT INTO hub.core_pull_task (id, org_id, repo_id, number, task_id, operation_id, role, source, at)"
        " VALUES (%s, %s, %s, %s, %s, %s, %s, 'operation', now())",
        ident,
        desk.org,
        repo or repo_id(checkpoints),
        number,
        task,
        ident,
        role,
    )


def own(checkpoints: Checkpoints, number: int, task: str, *, repo: str | None = None) -> str:
    """The link of the pull request in the scene's workgroup, owned by `task`, which created it; the link's tag."""
    desk = checkpoints.outbox.desk
    tag = base64.urlsafe_b64encode(secrets.token_bytes(32)).rstrip(b"=").decode()
    desk.execute(
        "INSERT INTO hub.pr_link (wg_id, epoch, tag, task_id, session_id, created_at) VALUES (%s, 1, %s, %s, %s,"
        " now())",
        desk.wg,
        tag,
        task,
        uuid7(),
    )
    involve(checkpoints, number, task, tag, "created", repo=repo)
    return tag


def set_pull(checkpoints: Checkpoints, number: int, **values: Any) -> None:
    """Change the reader's facts of the pull request (`state`, `base`, `head_sha`). Another head is a push from now on
    (GitHub's time `updated_at` of a moment later), unless the caller says when."""
    desk = checkpoints.outbox.desk
    if "head_sha" in values:
        values.setdefault("updated_at", checkpoints.outbox.hub.clock() + timedelta(seconds=10))
    for column, value in values.items():
        desk.execute(
            f"UPDATE hub.core_pull SET {column} = %s WHERE repo_id = %s AND number = %s",
            value,
            repo_id(checkpoints),
            number,
        )


def base_unmoved(checkpoints: Checkpoints, number: int) -> None:
    """The hub's facts of the pull request at its head, read now: the head contains its base as it is, so the executor
    takes no base in before the merge (`agent_hub.merging.basetake`)."""
    now = checkpoints.outbox.hub.clock()
    checkpoints.outbox.desk.execute(
        "INSERT INTO hub.core_pull_facts (repo_id, number, org_id, head_sha, base_ref, facts, checks_read, built_at,"
        " source_read_at) SELECT p.repo_id, p.number, p.org_id, p.head_sha, p.base, %s, true, %s, %s"
        " FROM hub.core_pull p WHERE p.org_id = %s AND p.number = %s ON CONFLICT (repo_id, number) DO UPDATE"
        " SET head_sha = EXCLUDED.head_sha, facts = EXCLUDED.facts, built_at = EXCLUDED.built_at,"
        " source_read_at = EXCLUDED.source_read_at",
        Jsonb({"heavy_rows_v2": "success", "fork": False, "rules_files": "none", basestate.KEY: UNMOVED}),
        now,
        now,
        checkpoints.outbox.desk.org,
        number,
    )


GITHUB_REPO_ID = 9001
"""GitHub's ID of the scene's core repository, as the mirror of GitHub's deliveries keys it (`merged_in_facts`)."""


def merged_in_facts(checkpoints: Checkpoints, number: int, commit: str | None = "c" * 40, head: str = HEAD) -> None:
    """The hub's own facts show pull request `number` merged at `head` (KONZEPT E-93): the reader's row `merged` and,
    with `commit`, the mirror's row of GitHub's delivery (`hub.gh_pull`) with that merge commit, created at the reader's
    time (`hub.core_pull.created_at`), since both hold GitHub's creation time of the pull request."""
    desk = checkpoints.outbox.desk
    desk.execute("UPDATE hub.core_repo SET github_id = %s WHERE id = %s", GITHUB_REPO_ID, repo_id(checkpoints))
    set_pull(checkpoints, number, state="merged")
    if commit is None:
        return
    desk.execute(
        "INSERT INTO hub.gh_pull (id, owner, repository_id, number, state, merged, draft, author_id, author_login,"
        " head_ref, head_sha, base_ref, base_sha, label_ids, labels, created_at, closed_at, merged_at, merge_sha,"
        " auto_merge, declared_switches, text_seq, text_digest, fact_digest, seq, as_of, written_at, source) VALUES"
        " (%s, 'dfxswiss', %s, %s, 'closed', true, false, 1, 'dev-one', 'feature', %s, 'develop', %s, '{}', '{}',"
        " (SELECT created_at FROM hub.core_pull WHERE repo_id = %s AND number = %s), now(), now(), %s, false, '{}', 1,"
        " decode(repeat('00', 32), 'hex'), decode(repeat('00', 32), 'hex'), 1, now(), now(), 'delivery')",
        424_000 + number,
        GITHUB_REPO_ID,
        number,
        head,
        "a" * 40,
        repo_id(checkpoints),
        number,
        commit,
    )


def reviewed(
    checkpoints: Checkpoints, number: int, run: int, blockers: int = 0, *, head: str = HEAD, outside: str | None = None
) -> None:
    """The record of review `run` of the pull request at `head` with `blockers` merge blockers; `outside` is the row of
    `hub.pull_record_pull` it hangs on in place of the core repository."""
    desk = checkpoints.outbox.desk
    desk.execute(
        "INSERT INTO hub.pull_record (id, org_id, wg_id, repo_id, pull_id, number, kind, head_sha, session_id, task_id,"
        " at, run, passes, models, blockers, todos, hints) VALUES (%s, %s, %s, %s, %s, %s, 'review', %s, %s, %s, now(),"
        " %s, 1, ARRAY['model-one'], %s, 0, 0)",
        uuid7(),
        desk.org,
        desk.wg,
        repo_id(checkpoints) if outside is None else None,
        outside,
        number,
        head,
        uuid7(),
        uuid7(),
        run,
        blockers,
    )


def managers_path(checkpoints: Checkpoints) -> str:
    return f"/v1/orgs/{checkpoints.scene.org}/merge-managers"


def manage(checkpoints: Checkpoints, person: str | None = None) -> dict[str, Any]:
    """`POST .../merge-managers` by the admin: `person` (the admin by default) becomes a live merge manager, whom an
    admin needs for no grant and no freeze since 2026-12-29; the manager."""
    body = {"person_id": person or checkpoints.scene.admin.id}
    status, made = error(checkpoints.scene.admin.browser.post(managers_path(checkpoints), json=body))
    assert status == 200, made
    return dict(made)


def grant(checkpoints: Checkpoints, person: str, base: str = "develop", **extra: Any) -> tuple[int, Any]:
    """`POST .../merge-grants` by the admin for `person`."""
    body = {"person_id": person, "repo": REPO, "base": base, **extra}
    return error(checkpoints.scene.admin.browser.post(grants_path(checkpoints), json=body))


def ask(checkpoints: Checkpoints, actor: Any, number: int, key: str | None = None, **extra: Any) -> tuple[int, Any]:
    """`POST .../merge-requests` by `actor` (an actor of the scene or an agent client)."""
    body = {
        "repo": REPO,
        "number": number,
        "base": "develop",
        "head_sha": HEAD,
        "idempotency_key": key or f"key-{number}-{secrets.token_hex(4)}",
        **extra,
    }
    client = getattr(actor, "browser", actor)
    return error(client.post(requests_path(checkpoints), json=body))


def session_client(checkpoints: Checkpoints, user: str) -> Any:
    """A client of an agent of `user` whose pairing belongs to a session (a session, ADR-082 section 6)."""
    _task, session = scene(checkpoints)
    hub = checkpoints.outbox.hub
    agent = stored_agent(hub, UUID(user))
    checkpoints.outbox.desk.execute(
        "UPDATE hub.agent SET session_id = %s, device_id = %s, device_sig = %s WHERE id = %s",
        session,
        checkpoints.outbox.device.id,
        secrets.token_bytes(64),
        agent.agent_id,
    )
    return agent.client(hub)


def local_client(checkpoints: Checkpoints, user: str) -> Any:
    """A client of a local agent of `user`: paired from a computer of the user, no session (ADR-1750 section 2)."""
    hub = checkpoints.outbox.hub
    return stored_agent(hub, UUID(user)).client(hub)


def hosted_client(checkpoints: Checkpoints, user: str) -> Any:
    """A client of the hosted orchestrator of `user`: an agent paired to a session whose task has the built-in profile
    `orchestrator` (`agent_hub.agents.keys.resolve_agent`, ADR-763); each call a task and session of its own."""
    task, session = checkpoints.outbox.session()
    desk, hub = checkpoints.outbox.desk, checkpoints.outbox.hub
    desk.execute(
        "UPDATE hub.task SET agent_profile = %s::jsonb WHERE id = %s",
        '{"name": "orchestrator", "operations": [], "reads": "all"}',
        task,
    )
    agent = stored_agent(hub, UUID(user))
    desk.execute(
        "UPDATE hub.agent SET session_id = %s, device_id = %s, device_sig = %s WHERE id = %s",
        session,
        checkpoints.outbox.device.id,
        secrets.token_bytes(64),
        agent.agent_id,
    )
    return agent.client(hub)


def switch_on(checkpoints: Checkpoints, enabled: bool = True) -> None:
    """The workgroup's auto-merge switch of ADR-695 (`hub.auto_merge_release`), on or off."""
    desk = checkpoints.outbox.desk
    desk.execute(
        "INSERT INTO hub.auto_merge_release (wg_id, org_id, enabled, set_by, set_at) VALUES (%s, %s, %s, %s, now())"
        " ON CONFLICT (wg_id) DO UPDATE SET enabled = EXCLUDED.enabled",
        desk.wg,
        desk.org,
        enabled,
        checkpoints.scene.admin.id,
    )


def open_order(checkpoints: Checkpoints) -> str:
    """An open merge order of ADR-1433 of the workgroup; its ID."""
    desk, ident = checkpoints.outbox.desk, uuid7()
    desk.execute(
        "INSERT INTO hub.auto_merge_order (id, org_id, wg_id, person_id, repo, base, set_by, set_at)"
        " VALUES (%s, %s, %s, %s, 'dfxswiss/agent', 'develop', %s, now())",
        ident,
        desk.org,
        desk.wg,
        checkpoints.scene.writer.id,
        checkpoints.scene.admin.id,
    )
    return str(ident)


@dataclass
class Engine:
    """A fake decision engine: `VERSION`, and a verdict that passes unless `refuse` names reasons; `during` runs inside
    the assessment (another worker acting meanwhile)."""

    version_now: str | None = VERSION
    refuse: tuple[str, ...] = ()
    method: str | None = "squash"
    assessed: list[str] = field(default_factory=list)
    during: Callable[[], None] | None = None
    seen: list[Pinned] = field(default_factory=list)

    def version(self, connection: Any, repo: str, base: str) -> str | None:
        return self.version_now

    def assess(self, request: Pinned) -> Assessment:
        self.assessed.append(request.id)
        self.seen.append(request)
        if self.during is not None:
            self.during()
        return Assessment(not self.refuse, request.head_sha, self.version_now, self.method, self.refuse)


@dataclass
class Writer:
    """A fake writer that records its calls: `answer` is the next outcome, `done` what `merged_at` finds; `during` runs
    inside the write (another worker acting meanwhile), after the executor's check right before the send, as the hub's
    own writer asks it (`Pinned.check`)."""

    answer: str = "merged"
    done: str | None = None
    calls: list[tuple[str, str, str]] = field(default_factory=list)
    on: bool = True
    during: Callable[[], None] | None = None
    in_queue: bool = True
    """What `queued` answers for an enqueued request (GitHub still holds it in the merge queue)."""
    leaves: bool = True
    """Whether `dequeue` answers that the request is known to be out of the merge queue."""
    gone: bool = False
    """`dequeue` finds it gone from the queue already (`policy.GONE`), instead of taking it out itself."""
    dequeued: list[str] = field(default_factory=list)

    def available(self) -> bool:
        return self.on

    def queued(self, request: Pinned) -> bool:
        return self.in_queue

    def dequeue(self, request: Pinned) -> str | None:
        self.dequeued.append(request.id)
        if not self.leaves:
            return None
        return GONE if self.gone else REMOVED

    def merged_at(self, request: Pinned) -> str | None:
        return self.done

    def merge(self, request: Pinned, method: str) -> Written:
        if request.check is not None:
            request.check()
        self.calls.append((request.id, request.head_sha, method))
        if self.during is not None:
            self.during()
        if self.answer == "merged":
            return Written("merged", merge_sha="c" * 40)
        if self.answer == "enqueued":
            return Written("enqueued")
        return Written(self.answer, code="upstream_error" if self.answer == "unclear" else "merge_refused")
