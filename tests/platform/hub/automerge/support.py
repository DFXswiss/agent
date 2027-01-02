"""The hub's own facts in the decision tests of auto-merge (ADR-1316 P5).

The hub decides on the facts it built itself (`agent_hub.automerge.hubfacts`, kept in `hub.core_pull_facts`), never on
facts a device reports. The decision tests state the facts of a head in the words of the facts contract, with the
head's and the facts' keys as they used to come from the device (`HEAD`, `FACTS`, ...); `kept_facts` writes them as
the hub's build of the link's core pull request (`core` maps the link to it as `contexts.involvement.register` does),
computes the keys the hub gives them (`hubfacts.facts_of`) and `translate` puts the test's keys in their place in the
hub's answers (the fixture `hub_keys` starts each test with no translation)."""

from __future__ import annotations

import hashlib
from collections.abc import Iterator
from datetime import datetime
from typing import Any
from uuid import UUID

import pytest
from psycopg.types.json import Jsonb

from agent_hub.automerge import basestate, hubfacts, review_columns, store
from agent_hub.automerge.rules import checks as check_rules
from agent_hub.crypto.ids import uuid7
from agent_hub.pulls import store as pulls
from tests.platform.hub.contexts.support import Checkpoints

SEALED = "A" * 379
NUMBER = 7
KEYS: dict[str, str] = {}
"""The test's head key and facts key of each key the hub computes for the kept facts (`kept_facts`, `translate`)."""
LATEST: dict[str, str] = {}
"""The facts key the hub computed for a test's facts key at its newest report (`kept_facts`, `device_attempt`): the
same test key stands for other facts on another head or under other conditions."""
LINK_ONLY = ("head_key", "facts_key", "named_checks", "criteria")
"""The facts of the contract the hub's build keeps none of: its keys, a link's named checks and `criteria`, which the
hub's merge executor checks with the workgroup's kept constraints (decision A, D-7; no device since WP-29a)."""
NAMED = "e2e"
"""The named check of the tests' conditions (`{"checks": ["e2e"]}`)."""
NAMED_RUNS: dict[str, list[dict[str, Any]]] = {
    "success": [{"name": NAMED, "status": "completed", "conclusion": "success", "suite": None}],
    "failure": [{"name": NAMED, "status": "completed", "conclusion": "failure", "suite": None}],
    "pending": [{"name": NAMED, "status": "in_progress", "conclusion": None, "suite": None}],
}
UNMOVED: dict[str, Any] = {
    "tip": "d" * 40,
    "merge_base": "d" * 40,
    "common": [],
    "total": 0,
    "paths": ["own.py"],
    "parents": ["d" * 40],
    "verified": True,
    "by_app": False,
}
"""The state of a head that contains its base as it is (`basestate.state`): nothing is taken in before its merge. The
keys of the facts leave it out (`hubfacts.UNKEYED`)."""
TELLS: dict[str, Any] = {check_rules.UNREAD: []}
"""What every build names of what it withholds: nothing. The keys of the facts leave it out as well."""


def sha_of(head_key: str) -> str:
    """The head SHA the tests give a head key."""
    return hashlib.sha256(head_key.encode()).hexdigest()[:40]


@pytest.fixture(autouse=True)
def hub_keys() -> Iterator[None]:
    """A fresh translation of the hub's keys into the test's keys for each test (`KEYS`)."""
    KEYS.clear()
    LATEST.clear()
    yield
    KEYS.clear()
    LATEST.clear()


def hub_key(test_key: str) -> str:
    """The key the hub keeps for a test's head or facts key (`KEYS`), for the tests that read the stored state."""
    return [found for found, named in KEYS.items() if named == test_key][-1]


def translate(found: dict[str, Any]) -> dict[str, Any]:
    """An order or notice with the test's keys in place of the hub's (`KEYS`); a key the tests never named stays."""
    return {
        name: KEYS.get(value, value) if name in ("head_key", "facts_key") and isinstance(value, str) else value
        for name, value in found.items()
    }


def device_attempt(
    checkpoints: Checkpoints, tag: str, *, facts_key: str, method: str = "merge", change_class: str | None = None
) -> dict[str, Any]:
    """The attempt a hub before WP-29a ordered a device to carry out on the link `tag` (RG-04): the hub of WP-29a orders
    none, so the tests that prove how the outcome of such an attempt is taken - a device still holds it across the
    deploy - write its state as that hub left it, `merging` on the head the link waits on now, with the facts key the
    hub computed for the test's `facts_key` at its newest report (`LATEST`). The attempt as that hub's order named it,
    with the test's keys."""
    desk = checkpoints.outbox.desk
    attempt = str(uuid7())
    desk.execute(
        "UPDATE hub.auto_merge_state SET state = 'merging', reason = NULL, attempt = %s, ordered = %s, method = %s,"
        " facts_key = %s, class_reason = NULL, reason_detail = NULL, restarted = false, handed = NULL"
        " WHERE wg_id = %s AND epoch = 1 AND tag = %s",
        attempt,
        attempt,
        method,
        LATEST[facts_key],
        desk.wg,
        tag,
    )
    [(head_key,)] = desk.rows(
        "SELECT head_key FROM hub.auto_merge_state WHERE wg_id = %s AND epoch = 1 AND tag = %s", desk.wg, tag
    )
    found = {"id": attempt, "head_key": KEYS.get(head_key, head_key), "facts_key": facts_key, "merge_method": method}
    return found if change_class is None else {**found, "change_class": change_class}


def core(
    checkpoints: Checkpoints,
    task: str,
    session: str | None,
    *,
    tag: str,
    linked_by: str | None = None,
    read: bool = True,
    reader: tuple[str, int | None, datetime | None] = ("ok", 60, None),
    admin: bool = True,
) -> pulls.Repo:
    """The link's pull request in a listed core repository: an involvement row of the link with its task link of
    `hub.core_pull_task` under the same ID (as `contexts.involvement.register` writes them), the repository with the
    reader's state, and - `read` - the pull request as the reader stored it. The task created it, and its owner is an
    admin of the organization (`by_admin`), so the hub merges it by itself, unless `admin` is false."""
    desk = checkpoints.outbox.desk
    repo = uuid7()
    desk.execute(
        "INSERT INTO hub.core_repo (id, org_id, full_name, listed_at, reader, reconcile_seconds, reader_reset_at)"
        " VALUES (%s, %s, 'invented-org/invented-core', now(), %s, %s, %s)",
        repo,
        desk.org,
        *reader,
    )
    involvement = uuid7()
    # a session's row `created`; a person's link (no session) is the row `asked` of its person
    role, user = ("created", None) if session is not None else ("asked", linked_by)
    desk.execute(
        "INSERT INTO hub.pr_involvement (id, wg_id, epoch, tag, task_id, session_id, user_id, role, sealed, at,"
        " created_at) VALUES (%s, %s, 1, %s, %s, %s, %s, %s, %s, now(), now())",
        involvement,
        desk.wg,
        tag,
        task,
        session,
        user,
        role,
        SEALED,
    )
    desk.execute(
        "INSERT INTO hub.core_pull_task (id, org_id, repo_id, number, task_id, session_id, operation_id, role, source,"
        " at) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, 'operation', now())",
        involvement,
        desk.org,
        repo,
        NUMBER,
        task,
        session,
        involvement,
        role,
    )
    if admin:
        by_admin(checkpoints, task)
        if session is None:
            creation(checkpoints, repo, task)
    if read:
        desk.execute(
            "INSERT INTO hub.core_pull (id, org_id, repo_id, number, title, author, draft, state, base, head, head_sha,"
            " created_at, updated_at, class, counted, merge_ready, release, read_at, written_by) VALUES (%s, %s, %s,"
            " %s, 'Invented change', 'dev-one', false, 'open', 'develop', 'feature', %s, now(), now(), 'waiting', true,"
            " false, false, now(), 'reconcile')",
            uuid7(),
            desk.org,
            repo,
            NUMBER,
            "a" * 40,
        )
    with desk.hub.pool.connection() as connection:
        [row] = [found for found in pulls.listed(connection) if str(found.id) == repo]
    return row


def merge_rule(
    desk: Any, repo: str, merge_after: str = "review1", pulls_of: str = "all", *, base: str = "develop"
) -> None:
    """The rule of when the hub merges into `base` of `repo` (ADR-1153, amendment of 2026-12-26), as an admin's save of
    the desk's organization stores it."""
    desk.execute(
        "INSERT INTO hub.core_merge_rule (org_id, repo, base, merge_after, pulls, set_at)"
        " VALUES (%s, %s, %s, %s, %s, now()) ON CONFLICT (org_id, repo, base) DO UPDATE"
        " SET merge_after = EXCLUDED.merge_after, pulls = EXCLUDED.pulls, set_at = EXCLUDED.set_at",
        desk.org,
        repo.lower(),
        base,
        merge_after,
        pulls_of,
    )


def github_id(number: int = NUMBER) -> int:
    """GitHub's ID of the pull request `number` in these tests (`identified`); of `NUMBER` the one of the mirror's row
    (`test_merge_owners.mirrored`)."""
    return 424242 + number - NUMBER


def identified(desk: Any, repo: str, number: int = NUMBER) -> None:
    """The reader holds GitHub's two immutable IDs of the pull request, unless the test named others."""
    desk.execute(
        "UPDATE hub.core_pull SET node_id = COALESCE(node_id, %s), github_id = COALESCE(github_id, %s)"
        " WHERE repo_id = %s AND number = %s AND (node_id IS NULL OR github_id IS NULL)",
        f"PR_{number}",
        github_id(number),
        repo,
        number,
    )


def adopted(desk: Any, repo: str, task: str, number: int = NUMBER) -> None:
    """An operation of `task` took the present pull request over and named it by GitHub's ID: the link by which a
    release of the task holds for it (`mergerules.TASK_RELEASE`)."""
    identified(desk, repo, number)
    operation = uuid7()
    desk.execute(
        "INSERT INTO hub.core_pull_task (id, org_id, repo_id, number, task_id, operation_id, role, source, at, pull_id)"
        " SELECT %s, p.org_id, p.repo_id, p.number, %s, %s, 'adopted', 'operation', now(), p.github_id"
        " FROM hub.core_pull p WHERE p.repo_id = %s AND p.number = %s",
        operation,
        task,
        operation,
        repo,
        number,
    )


def pull_release(desk: Any, repo: str, number: int, by: str, *, released: bool = True) -> None:
    """The release of one pull request (ADR-1153, amendment of 2026-12-30), or with `released` false the one taken
    back, as an admin's save stores it for the present pull request of the number, whose IDs the hub holds
    (`identified`); `repo` is its repository's ID."""
    identified(desk, repo, number)
    desk.execute(
        "INSERT INTO hub.core_pull_merge_release (repo_id, number, org_id, released, set_by, set_at, pull_node_id)"
        " SELECT p.repo_id, p.number, %s, %s, %s, now(), p.node_id FROM hub.core_pull p WHERE p.repo_id = %s"
        " AND p.number = %s ON CONFLICT (repo_id, number) DO UPDATE SET released = EXCLUDED.released,"
        " set_by = EXCLUDED.set_by, set_at = EXCLUDED.set_at, pull_node_id = EXCLUDED.pull_node_id",
        desk.org,
        released,
        by,
        repo,
        number,
    )


def task_release(desk: Any, task: str, by: str, *, released: bool = True) -> None:
    """The release of one task, as `pull_release`; it holds for what the task created or took over (`adopted`)."""
    desk.execute(
        "INSERT INTO hub.task_merge_release (task_id, org_id, released, set_by, set_at)"
        " VALUES (%s, %s, %s, %s, now()) ON CONFLICT (task_id) DO UPDATE"
        " SET released = EXCLUDED.released, set_by = EXCLUDED.set_by, set_at = EXCLUDED.set_at",
        task,
        desk.org,
        released,
        by,
    )


def by_admin(checkpoints: Checkpoints, task: str, *, admin: bool = True) -> None:
    """The owner of `task` is an admin of the organization, or - `admin` false - a member: the hub's verified membership
    (`hub.org_member`), which `agent_hub.automerge.admins` reads."""
    checkpoints.outbox.desk.execute(
        "UPDATE hub.org_member SET role = %s WHERE org_id = %s AND kind = 'user'"
        " AND principal_id = (SELECT owner_id FROM hub.task WHERE id = %s)",
        "admin" if admin else "member",
        checkpoints.outbox.desk.org,
        task,
    )


def creation(checkpoints: Checkpoints, repo: str, task: str, *, number: int = NUMBER, role: str = "created") -> None:
    """A session of `task` created the pull request `number` of `repo` (or touched it in another `role`): the row a
    device's involvement writes (`contexts.involvement.register`)."""
    operation = uuid7()
    checkpoints.outbox.desk.execute(
        "INSERT INTO hub.core_pull_task (id, org_id, repo_id, number, task_id, operation_id, role, source, at)"
        " VALUES (%s, %s, %s, %s, %s, %s, %s, 'operation', now())",
        operation,
        checkpoints.outbox.desk.org,
        repo,
        number,
        task,
        operation,
        role,
    )


def _mapped(checkpoints: Checkpoints, tag: str) -> str:
    """The core repository the link `tag` names, mapped (`core`) on its first use."""
    desk = checkpoints.outbox.desk
    rows = desk.rows(
        "SELECT ct.repo_id::text FROM hub.pr_involvement i JOIN hub.core_pull_task ct ON ct.id = i.id"
        " WHERE i.wg_id = %s AND i.tag = %s",
        desk.wg,
        tag,
    )
    if rows:
        return str(rows[0][0])
    [(task, session, linked_by)] = desk.rows(
        "SELECT task_id::text, session_id::text, linked_by::text FROM hub.pr_link WHERE wg_id = %s AND tag = %s",
        desk.wg,
        tag,
    )
    return str(core(checkpoints, task, session, tag=tag, linked_by=linked_by).id)


def kept_facts(checkpoints: Checkpoints, tag: str, found: dict[str, Any] | None) -> None:
    """The hub's build of the link's core pull request (module docstring): with `found`, the facts of its head as the
    hub keeps them; None, a head the hub has not built facts of yet."""
    desk = checkpoints.outbox.desk
    repo = _mapped(checkpoints, tag)
    if found is None:
        desk.execute(
            "UPDATE hub.core_pull SET head_sha = %s WHERE repo_id = %s AND number = %s", "0" * 40, repo, NUMBER
        )
        return
    head = sha_of(str(found["head_key"]))
    # the tests' facts key stands for facts that differ: kept with them, it changes the hub's facts key too
    # (`hubfacts.facts_of` keys everything kept and decides on the fields of `Facts` only)
    facts = {name: value for name, value in found.items() if name not in LINK_ONLY} | {"probe": found["facts_key"]}
    # built as a hub of the switch `records_decide` builds them: only the switch's decision reads the mark
    facts[review_columns.BUILT] = True
    if found.get("criteria") is False:
        facts["criteria"] = False  # a test of the decision's mechanics on a merge criterion (`facts_of`)
    runs = NAMED_RUNS.get(str(found.get("named_checks")), [])
    checks = tuple(("check_run", run["name"], run["status"], run["conclusion"]) for run in runs)
    # the keys the hub computes for these facts under the link's conditions, as the test's keys (`translate`)
    stored = desk.rows(
        "SELECT s.conditions FROM hub.pr_link_auto_merge s WHERE s.wg_id = %s AND s.epoch = 1 AND s.tag = %s",
        desk.wg,
        tag,
    )
    conditions = store.conditions_of(stored[0][0] if stored else None)
    decided = hubfacts.facts_of(hubfacts.Kept(UUID(repo), NUMBER, head, facts, True, checks), conditions)
    KEYS[decided.head_key] = str(found["head_key"])
    KEYS[decided.facts_key] = str(found["facts_key"])
    LATEST[str(found["facts_key"])] = decided.facts_key
    now = desk.hub.clock()
    desk.execute("UPDATE hub.core_pull SET head_sha = %s WHERE repo_id = %s AND number = %s", head, repo, NUMBER)
    # the head's named check as the reader keeps it (`hub.core_check`, E-67); a run of an earlier report of the same
    # head that this one does not name is renamed away (the hub keeps its rows, the writer deletes none)
    desk.execute(
        "UPDATE hub.core_check SET name = 'gone-' || id WHERE repo_id = %s AND head_sha = %s AND name = %s",
        repo,
        head,
        NAMED,
    )
    for run in runs:
        desk.execute(
            "INSERT INTO hub.core_check (id, org_id, repo_id, head_sha, kind, name, status, conclusion, github_id,"
            " read_at) VALUES (%s, %s, %s, %s, 'check_run', %s, %s, %s, 1, %s) ON CONFLICT (repo_id, head_sha, kind,"
            " workflow, name) DO UPDATE SET status = EXCLUDED.status, conclusion = EXCLUDED.conclusion",
            uuid7(),
            desk.org,
            repo,
            head,
            run["name"],
            run["status"],
            run["conclusion"],
            now,
        )
    # built now (the hub's clock) after the reader's newest change of the pull request (`hubfacts.fresh`)
    desk.execute(
        "INSERT INTO hub.core_pull_facts (repo_id, number, org_id, head_sha, base_ref, facts, checks_read, built_at,"
        " source_read_at) SELECT %s, %s, %s, %s, 'develop', %s, true, %s, GREATEST(p.read_at, p.changed_at)"
        " FROM hub.core_pull p WHERE p.repo_id = %s AND p.number = %s ON CONFLICT (repo_id, number) DO"
        " UPDATE SET head_sha = EXCLUDED.head_sha, facts = EXCLUDED.facts, checks_read = true, failure = NULL,"
        " built_at = EXCLUDED.built_at, source_read_at = EXCLUDED.source_read_at",
        repo,
        NUMBER,
        desk.org,
        head,
        # every build names the state of the rows (ADR-3478), of the base (ADR-1660 section 4) and what it withholds
        Jsonb({"heavy_rows_v2": "success", basestate.KEY: UNMOVED, **TELLS, **facts}),
        now,
        repo,
        NUMBER,
    )
