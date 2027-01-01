"""U-HUB-automerge (ADR-1153, amendment of 2026-12-30; `agent_hub.automerge.mergereleases`): an admin releases one pull
request, or one task with every pull request it created, to merge after a clean Review 1 - the pull request's release,
then its task's, then the organization's setting -, every decision reads it live, it lifts nothing but a Review 2 that
is not there yet, and nobody else sets it. What the pages show is stored: after every event the level of a pull
request (`test_mergestore.py`), with each decision the release it was taken with. The windows between the decision
and the send are `test_merge_release_races.py`.

Red on the old state: only the setting of a whole repository and base let Review 2 follow the merge."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any
from uuid import UUID

import psycopg
import pytest
from psycopg.types.json import Jsonb

from agent_hub.audit import readwait
from agent_hub.audit.chain import AUDIT_LOCK
from agent_hub.automerge import (
    asked,
    hubdecide,
    hubfacts,
    mergereleases,
    mergerules,
    mergestore,
    selfmerge,
    unlinked,
)
from agent_hub.automerge.conditions import first_missing
from agent_hub.coordinator import nextstore
from agent_hub.crypto.ids import uuid7
from agent_hub.evaluation import decide, jobs
from agent_hub.features import MERGE_CRITERIA_HUB, MERGE_EXECUTOR, Switches
from agent_hub.mergepolicy import engine
from agent_hub.mergepolicy.inputs import KEY as INPUTS
from agent_hub.mergepolicy.inputs import config_subset
from agent_hub.merging.policy import Pinned
from agent_hub.operations import readying, releases
from agent_hub.prflow import live
from agent_hub.pulls.tasks import CREATION_ROLES
from agent_hub.stream import publish
from tests.platform.hub.automerge.support import NUMBER, adopted, by_admin, creation, merge_rule, sha_of
from tests.platform.hub.automerge.test_decision import HEAD, facts, hosted_agent, setting
from tests.platform.hub.automerge.test_executor_handover import request_of
from tests.platform.hub.automerge.test_hubdecide import finished, hub_pass, requests
from tests.platform.hub.automerge.test_merge_orders import admin_session_agent
from tests.platform.hub.automerge.test_merge_owners import creator, named, owner_role, unlink
from tests.platform.hub.automerge.test_mergerules import frames, waiting_for_review_2
from tests.platform.hub.automerge.test_selfmerge import (
    AGENT,
    OTHER,
    UNCLASSED,
    fresh_memory,
    members,
    other_task,
    pull_of,
    recorded,
    unreviewed,
)
from tests.platform.hub.contexts.support import NOT_CONTRACT, Checkpoints, error
from tests.platform.hub.contexts.test_pr_links import TAG
from tests.platform.hub.contexts.test_pr_watch import scene
from tests.platform.hub.mergepolicy.corpus import REPOS
from tests.platform.hub.pulls.routes.support import Seed

__all__ = ["fresh_memory", "owner_role", "recorded"]  # the fixtures this module takes from its neighbours


@pytest.fixture(autouse=True)
def fresh_unlinked() -> Iterator[None]:
    unlinked.TOLD.clear()
    unlinked.LEFT.clear()
    asked.ASKED.clear()
    yield
    unlinked.TOLD.clear()
    unlinked.LEFT.clear()
    asked.ASKED.clear()


def pull_path(checkpoints: Checkpoints, repo: str = OTHER, number: int = NUMBER) -> str:
    return f"/v1/orgs/{checkpoints.scene.org}/pulls/{repo}/{number}/merge-release"


def task_path(task: str) -> str:
    return f"/v1/tasks/{task}/merge-release"


def save(checkpoints: Checkpoints, path: str, wanted: str = "review1", actor: Any = None) -> tuple[int, Any]:
    """The admin's (or `actor`'s) save of the release at `path`."""
    client = (actor or checkpoints.scene.admin).browser
    return error(client.put(path, json={"merge_after": wanted}))


def read(checkpoints: Checkpoints, path: str) -> Any:
    status, body = error(checkpoints.scene.reader.browser.get(path))
    assert status == 200, body
    return body


def task_of(checkpoints: Checkpoints) -> str:
    """The task that created the scene's pull request."""
    [(task,)] = checkpoints.outbox.desk.rows(
        "SELECT task_id::text FROM hub.core_pull_task WHERE number = %s AND role = 'created'", NUMBER
    )
    return str(task)


def path_of(checkpoints: Checkpoints, level: str) -> str:
    return pull_path(checkpoints) if level == "pull" else task_path(task_of(checkpoints))


def stored(checkpoints: Checkpoints) -> int:
    """A pass of the job `coordinator.next_steps`, the safety net, which stores what the page of a pull request shows;
    how many changed."""
    return nextstore.run_job(checkpoints.outbox.desk.hub.app.state.hub)


def told(checkpoints: Checkpoints) -> int:
    """The pass of the job `automerge.merge_after` an event wakes (`test_mergestore.py`); how many asks it settled."""
    return mergestore.run_job(checkpoints.outbox.desk.hub.app.state.hub)


def audited(checkpoints: Checkpoints, action: str) -> list[tuple[Any, ...]]:
    rows = checkpoints.outbox.desk.rows(
        "SELECT actor_kind, actor_id::text, target_kind, target_id::text, task_id::text, detail FROM hub.audit"
        " WHERE action = %s ORDER BY seq",
        action,
    )
    return [tuple(row) for row in rows]


def again(checkpoints: Checkpoints) -> int:
    """The next pass of a process that kept nothing in memory."""
    hubdecide.WAITING.clear()
    unlinked.TOLD.clear()
    unlinked.LEFT.clear()
    return hub_pass(checkpoints)


# --------------------------------------------------------------------------------------------- the routes


def test_an_admin_releases_one_pull_request_everybody_reads_it_and_it_is_audited_and_kept(
    checkpoints: Checkpoints, published: publish.MemoryPublisher
) -> None:
    waiting_for_review_2(checkpoints)
    admin, desk, path = str(checkpoints.scene.admin.id), checkpoints.outbox.desk, pull_path(checkpoints)
    nothing = {
        "repo": OTHER, "number": NUMBER, "base": "develop", "merge_after": "inherit", "set_by": None, "set_at": None,
        "task": None, "level": None, "releasable": True,
    }  # fmt: skip
    assert read(checkpoints, path) == {**nothing, "releasable": False}  # the hub just learned of it: nothing stored yet
    stored(checkpoints)
    assert read(checkpoints, path) == nothing
    before_ = frames(published)  # those of the scene
    assert save(checkpoints, path, "inherit") == (200, nothing)  # the default without a row writes nothing
    assert (audited(checkpoints, mergereleases.PULL_AUDIT), frames(published)) == ([], before_)
    status, answer = save(checkpoints, pull_path(checkpoints, "DFXswiss/API"))  # GitHub's names ignore the case
    assert status == 200, answer
    assert (answer["merge_after"], answer["set_by"], answer["level"]) == ("review1", admin, "pull")
    assert answer["set_at"] is not None
    for actor in (checkpoints.scene.reader, checkpoints.scene.writer, checkpoints.scene.admin):
        assert error(actor.browser.get(path)) == (200, answer)
    assert frames(published) == before_ + 1
    assert save(checkpoints, path) == (200, answer)  # unchanged: nothing written, no audit row, no frame
    assert frames(published) == before_ + 1
    status, back = save(checkpoints, path, "inherit")
    assert (status, back["merge_after"], back["set_by"], back["level"]) == (200, "inherit", admin, None)
    [(ident,)] = desk.rows("SELECT id::text FROM hub.core_pull WHERE number = %s", NUMBER)
    named_ = {"repository": OTHER, "number": NUMBER, "base": "develop"}
    assert audited(checkpoints, mergereleases.PULL_AUDIT) == [
        ("user", admin, "pull", ident, None, {**named_, "before_merge_after": before, "merge_after": after})
        for before, after in (("inherit", "review1"), ("review1", "inherit"))
    ]
    history = "SELECT count(*) FROM hub.row_history WHERE table_name = 'core_pull_merge_release'"
    assert desk.rows(history) == [(1,)]


def test_an_admin_releases_one_task_and_its_audit_is_the_tasks(
    checkpoints: Checkpoints, published: publish.MemoryPublisher
) -> None:
    waiting_for_review_2(checkpoints)
    admin, task = str(checkpoints.scene.admin.id), task_of(checkpoints)
    path = task_path(task)
    nothing = {"task_id": task, "merge_after": "inherit", "set_by": None, "set_at": None}
    assert read(checkpoints, path) == nothing
    told(checkpoints)
    before_ = frames(published)  # those of the scene
    assert save(checkpoints, path, "inherit") == (200, nothing)
    assert (told(checkpoints), frames(published)) == (0, before_)
    status, answer = save(checkpoints, path)
    assert (status, answer["merge_after"], answer["set_by"]) == (200, "review1", admin)
    assert frames(published) == before_  # the pages are told once the answers of the task's pull requests are stored
    assert told(checkpoints) == 1
    [item] = [item for item in published.items() if item.frame == "pulls"][before_:]
    assert item.data == {"org_id": str(checkpoints.scene.org)}  # what the card of the task's page takes
    assert read(checkpoints, path) == answer
    assert save(checkpoints, path) == (200, answer)
    assert (told(checkpoints), frames(published)) == (0, before_ + 1)
    shown = read(checkpoints, pull_path(checkpoints))  # the page of its pull request names it
    assert (shown["merge_after"], shown["level"]) == ("inherit", "task")
    assert shown["task"] == {"task_id": task, "set_by": admin, "set_at": answer["set_at"]}
    assert save(checkpoints, path, "inherit")[1]["merge_after"] == "inherit"
    assert audited(checkpoints, mergereleases.TASK_AUDIT) == [
        ("user", admin, "task", task, task, {"before_merge_after": before, "merge_after": after})
        for before, after in (("inherit", "review1"), ("review1", "inherit"))
    ]
    history = "SELECT count(*) FROM hub.row_history WHERE table_name = 'task_merge_release'"
    assert checkpoints.outbox.desk.rows(history) == [(1,)]


@pytest.mark.parametrize("level", ["pull", "task"])
def test_only_an_admin_releases_and_a_session_of_a_task_never(checkpoints: Checkpoints, level: str) -> None:
    """A session of an admin's task is no admin, also for its own task and pull request; the admin's hosted
    orchestrator acts for its person as everywhere (ADR-1528)."""
    waiting_for_review_2(checkpoints)
    who, path = checkpoints.scene, path_of(checkpoints, level)
    by_admin(checkpoints, task_of(checkpoints), admin=False)  # the scene made the task's owner, the writer, an admin
    for actor in (who.writer, who.reader):
        assert save(checkpoints, path, actor=actor)[0] == 403
    by_admin(checkpoints, task_of(checkpoints))
    assert save(checkpoints, path, actor=who.stranger)[0] in (403, 404)
    assert error(who.stranger.browser.get(path, extensions=NOT_CONTRACT))[0] == 404
    [(session,)] = checkpoints.outbox.desk.rows(
        "SELECT id::text FROM hub.session WHERE task_id = %s ORDER BY id LIMIT 1", task_of(checkpoints)
    )
    agent = admin_session_agent(checkpoints, session)
    assert error(agent.get(path))[0] == 200
    refused = (403, {"error": "mode_needs_instruction"})
    for wanted in ("review1", "inherit"):
        assert error(agent.put(path, json={"merge_after": wanted})) == refused
    table = {"pull": "core_pull_merge_release", "task": "task_merge_release"}[level]
    assert checkpoints.outbox.desk.rows(f"SELECT count(*) FROM hub.{table}") == [(0,)]
    assert hub_pass(checkpoints) == 0
    hosted = hosted_agent(checkpoints, session, agent)
    assert error(hosted.put(path, json={"merge_after": "review1"}))[0] == 200


@pytest.mark.parametrize(
    "body", [{}, {"merge_after": "both"}, {"merge_after": None}, {"merge_after": "review1", "x": 1}]
)
def test_a_body_out_of_form_is_refused(checkpoints: Checkpoints, body: dict[str, Any]) -> None:
    """No level asks for both reviews against a rule of `review1`."""
    waiting_for_review_2(checkpoints)
    for level in ("pull", "task"):
        client = checkpoints.scene.admin.browser
        status, answer = error(client.put(path_of(checkpoints, level), json=body, extensions=NOT_CONTRACT))
        assert (status, answer["error"]) == (400, "request_invalid")


def test_what_takes_no_release_is_refused_with_its_reason(checkpoints: Checkpoints) -> None:
    desk = checkpoints.outbox.desk
    seed = Seed(desk.hub.pool, desk.org, desk.hub.clock())
    repo = seed.repo(OTHER)
    seed.pull(repo, 1, base="staging")
    seed.pull(repo, 2, base="main")
    seed.pull(repo, 3, base="Main")
    seed.pull(repo, 4, base="develop", release=True)
    seed.pull(repo, 5, base="next", state="merged")  # the hub read no node ID of it yet
    overview = seed.repo("example-org/overview-only", coordinated=False)
    seed.pull(overview, 1)
    gone = seed.repo("example-org/gone", unlisted_at=seed.now)
    seed.pull(gone, 1)
    elsewhere = seed.repo("example-org/elsewhere", org=seed.id())
    seed.pull(elsewhere, 1)

    def answered(name: str, number: int, wanted: str = "review1") -> tuple[int, Any]:
        status, body = save(checkpoints, pull_path(checkpoints, name, number), wanted)
        return status, body.get("detail", {}).get("reason") or body.get("error") or body["level"]

    assert [answered(OTHER, number) for number in (1, 2, 3)] == [(409, "release_base")] * 3
    assert answered(OTHER, 4) == (409, "release_pull")
    assert answered(OTHER, 5) == (409, "pull_unread")
    for name in ("example-org/overview-only", "example-org/gone", "example-org/elsewhere", "example-org/unknown"):
        assert answered(name, 1) == (409, "not_core")
    assert answered(OTHER, 99) == (404, "not_found")
    assert desk.rows("SELECT count(*) FROM hub.core_pull_merge_release") == [(0,)]
    assert [answered(OTHER, number, "inherit")[0] for number in (1, 5)] == [200] * 2  # refused for none the hub keeps
    assert read(checkpoints, pull_path(checkpoints, number=1))["releasable"] is False
    for path in (f"{OTHER}/0", f"{OTHER}/x", f"{OTHER}/99999999999", "dfxswiss/%20/1"):
        full = f"/v1/orgs/{checkpoints.scene.org}/pulls/{path}/merge-release"
        assert error(checkpoints.scene.reader.browser.get(full, extensions=NOT_CONTRACT))[0] == 404, path
    unknown = task_path(str(uuid7()))
    assert error(checkpoints.scene.admin.browser.get(unknown))[0] == 404
    assert save(checkpoints, unknown)[0] == 404


def test_a_reader_without_the_workgroup_learns_no_task(checkpoints: Checkpoints) -> None:
    """The released task of a workgroup the member does not read: who released it and when, without its ID."""
    waiting_for_review_2(checkpoints)
    desk, task = checkpoints.outbox.desk, task_of(checkpoints)
    assert save(checkpoints, task_path(task))[0] == 200
    told(checkpoints)
    reader = checkpoints.scene.reader.id
    desk.execute(
        "DELETE FROM hub.wg_access WHERE wg_id = (SELECT wg_id FROM hub.task WHERE id = %s) AND user_id = %s",
        task,
        reader,
    )
    shown = read(checkpoints, pull_path(checkpoints))
    assert (shown["level"], shown["task"]["task_id"]) == ("task", None)
    assert shown["task"]["set_by"] == str(checkpoints.scene.admin.id)
    assert error(checkpoints.scene.reader.browser.get(task_path(task), extensions=NOT_CONTRACT))[0] in (403, 404)


def test_the_page_reads_what_is_stored_and_the_safety_net_stores_what_no_event_asked_for(
    checkpoints: Checkpoints, published: publish.MemoryPublisher
) -> None:
    """KONZEPT E-101: the request works nothing out. Every event stores the new answer at once
    (`test_mergestore.py`). A change whose ask was lost - here the setting, then the base, written past the hub's own
    entry points - shows with the next pass of `coordinator.next_steps`, which tells the page by its frame; a pass that
    finds nothing new writes and tells nothing."""
    waiting_for_review_2(checkpoints)
    desk, path = checkpoints.outbox.desk, pull_path(checkpoints)

    def shown() -> tuple[str | None, bool]:
        found = read(checkpoints, path)
        return found["level"], found["releasable"]

    stored(checkpoints)
    assert (stored(checkpoints), shown()) == (0, (None, True))
    merge_rule(desk, OTHER)
    assert shown() == (None, True)
    before = frames(published)
    assert (stored(checkpoints), frames(published)) == (1, before + 1)
    assert shown() == ("org", True)
    desk.execute("UPDATE hub.core_pull SET base = 'staging' WHERE number = %s", NUMBER)
    assert shown() == ("org", True)
    stored(checkpoints)
    assert shown() == (None, False)
    query = mergereleases._PULL
    assert not [name for name in ("core_merge_rule", "core_pull_task", "task_merge_release") if name in query]


def test_a_later_release_never_stands_beside_an_older_decision(checkpoints: Checkpoints) -> None:
    """KONZEPT E-101: the stored decision keeps the level, the person and the time of the release it was taken with;
    another release, or none, shows with the next decision."""
    waiting_for_review_2(checkpoints)
    desk, admin = checkpoints.outbox.desk, str(checkpoints.scene.admin.id)
    repo, _number = pull_of(checkpoints)
    config = Jsonb({INPUTS: {"config": config_subset(REPOS[1].config()), "release_gate": None}})
    switches = Switches("dev", frozenset({MERGE_EXECUTOR, MERGE_CRITERIA_HUB}))

    def kept() -> Any:
        [(found,)] = desk.rows("SELECT rules -> 'release' FROM hub.core_pull_decision WHERE number = %s", NUMBER)
        return found

    def decided() -> Any:
        desk.execute("UPDATE hub.core_pull_facts SET facts = facts || %s WHERE number = %s", config, NUMBER)
        with desk.hub.pool.connection() as connection, connection.transaction():
            decide.decide_switched(connection, repo, NUMBER, desk.hub.clock(), switches)
        return kept()

    assert decided() is None
    at = save(checkpoints, path_of(checkpoints, "task"))[1]["set_at"]
    assert kept() is None
    of_task = {"level": "task", "set_by": admin, "set_at": at}
    assert decided() == of_task
    assert save(checkpoints, path_of(checkpoints, "pull"))[0] == 200
    assert kept() == of_task
    assert decided()["level"] == "pull"
    for level in ("pull", "task"):
        assert save(checkpoints, path_of(checkpoints, level), "inherit")[0] == 200
    assert kept()["level"] == "pull"
    assert decided() is None


@pytest.mark.parametrize("level", ["pull", "task"])
def test_a_changed_release_orders_the_next_stored_decision_at_once(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch, level: str
) -> None:
    """The job of the stored decisions waits for no timer after a release or a take back: the pass the save wakes names
    the pull request to it, also where the safety net stored the answer before; a save that changes nothing orders
    nothing. Red before: the save only woke the job, which decides between two batches what was named alone."""
    waiting_for_review_2(checkpoints)
    told(checkpoints)
    stored(checkpoints)
    named: list[tuple[UUID, int]] = []
    monkeypatch.setattr(decide, "again", lambda repo_id, number: named.append((repo_id, number)))
    once = [(UUID(str(pull_of(checkpoints)[0])), NUMBER)]
    for wanted, changes in (("inherit", False), ("review1", True), ("review1", False), ("inherit", True)):
        assert save(checkpoints, path_of(checkpoints, level), wanted)[0] == 200
        # the save of a pull request's own release stores the level itself, so only the pass it wakes names it;
        # after that of a task's release both jobs do, each of them once
        for job, names in ((stored, changes and level == "task"), (told, changes)):
            job(checkpoints)
            assert named == (once if names else []), job.__name__
            named.clear()
    assert [job.wakeable for job in jobs.JOBS if job.name == decide.JOB] == [True]


def test_a_save_under_a_held_audit_lock_is_stored_and_its_audit_row_waits_for_its_place(
    checkpoints: Checkpoints,
) -> None:
    waiting_for_review_2(checkpoints)
    desk = checkpoints.outbox.desk
    waiting = "SELECT action FROM hub.audit_read_wait WHERE action LIKE '%%merge_release' AND chained_seq IS NULL"
    actions = [mergereleases.PULL_AUDIT, mergereleases.TASK_AUDIT]
    with desk.hub.pool.connection() as holder, holder.transaction():
        holder.execute("SELECT pg_catalog.pg_advisory_xact_lock(%s)", (AUDIT_LOCK,))
        for level in ("pull", "task"):
            assert save(checkpoints, path_of(checkpoints, level))[0] == 200
        assert sorted(row[0] for row in desk.rows(waiting) if not row[0].startswith("read.")) == actions
    readwait.chain_all(desk.hub.pool)
    assert [len(audited(checkpoints, action)) for action in actions] == [1, 1]


# --------------------------------------------------------------------------------------------- the decision


@pytest.mark.parametrize("level", ["pull", "task"])
def test_a_release_merges_after_review_1_and_taken_back_before_the_merge_waits_again(
    checkpoints: Checkpoints, level: str
) -> None:
    waiting_for_review_2(checkpoints)
    path = path_of(checkpoints, level)
    assert again(checkpoints) == 0
    assert save(checkpoints, path)[0] == 200
    assert save(checkpoints, path, "inherit")[0] == 200
    assert hub_pass(checkpoints) == 0
    assert save(checkpoints, path)[0] == 200
    assert hub_pass(checkpoints) == 1  # the very next pass, without a new build of the facts
    assert requests(checkpoints) == 1


@pytest.mark.parametrize("level", ["pull", "task"])
def test_a_release_holds_for_that_pull_request_alone(checkpoints: Checkpoints, level: str) -> None:
    """The release of another pull request, or of a task that did not write to this one, is none for it."""
    waiting_for_review_2(checkpoints)
    desk = checkpoints.outbox.desk
    repo, _number = pull_of(checkpoints)
    if level == "pull":
        Seed(desk.hub.pool, desk.org, desk.hub.clock()).pull(str(repo), NUMBER + 1, node_id="PR_other")
        assert save(checkpoints, pull_path(checkpoints, number=NUMBER + 1))[0] == 200
    else:
        assert save(checkpoints, task_path(other_task(checkpoints, admin=True)))[0] == 200
    assert again(checkpoints) == 0
    stored(checkpoints)
    assert read(checkpoints, pull_path(checkpoints))["level"] is None


def test_the_order_of_the_levels_names_the_reason(checkpoints: Checkpoints) -> None:
    """The pull request's release, then its task's, then the setting; each taken back leaves the word to the next."""
    waiting_for_review_2(checkpoints)
    merge_rule(checkpoints.outbox.desk, OTHER)
    stored(checkpoints)
    of_pull, of_task = path_of(checkpoints, "pull"), path_of(checkpoints, "task")

    def level() -> str | None:
        told(checkpoints)
        return str(read(checkpoints, of_pull)["level"])

    assert level() == "org"
    assert save(checkpoints, of_task)[0] == 200
    assert level() == "task"
    assert save(checkpoints, of_pull)[1]["level"] == "pull"
    assert save(checkpoints, of_pull, "inherit")[1]["level"] == "task"
    assert save(checkpoints, of_task, "inherit")[0] == 200
    assert level() == "org"  # `inherit` asks for no Review 2 against a rule of `review1`
    assert again(checkpoints) == 1


def test_a_pull_request_linked_later_is_covered_while_the_release_of_the_task_stands(checkpoints: Checkpoints) -> None:
    waiting_for_review_2(checkpoints)
    repo, _number = pull_of(checkpoints)
    later = other_task(checkpoints, admin=True)
    assert save(checkpoints, task_path(later))[0] == 200
    assert again(checkpoints) == 0
    creation(checkpoints, str(repo), later, role="pushed")  # a push names no pull request by GitHub's ID
    assert again(checkpoints) == 0
    adopted(checkpoints.outbox.desk, str(repo), later)
    assert again(checkpoints) == 1


@pytest.mark.parametrize(
    ("source", "role"),
    [("title", None), *(("operation", role) for role in ("read", "reviewed", "commented", "pushed", "created"))],
)
def test_an_unverified_link_or_one_without_githubs_id_is_no_release(
    checkpoints: Checkpoints, source: str, role: str | None
) -> None:
    waiting_for_review_2(checkpoints)
    desk, task, ident = checkpoints.outbox.desk, other_task(checkpoints, admin=True), str(uuid7())
    repo, _number = pull_of(checkpoints)
    desk.execute(
        "INSERT INTO hub.core_pull_task (id, org_id, repo_id, number, task_id, operation_id, role, source, at)"
        " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, now())",
        ident,
        desk.org,
        str(repo),
        NUMBER,
        task,
        ident if source == "operation" else None,
        role,
        source,
    )
    assert save(checkpoints, task_path(task))[0] == 200
    assert again(checkpoints) == 0
    stored(checkpoints)
    assert read(checkpoints, pull_path(checkpoints))["level"] is None


@pytest.mark.parametrize("change", ["staging", "main", "release", "uncoordinated", "unlisted"])
@pytest.mark.parametrize("level", ["pull", "task"])
def test_the_limits_are_judged_at_the_decision_too(checkpoints: Checkpoints, level: str, change: str) -> None:
    """A released pull request that is retargeted at a release base, becomes a release or leaves the core repositories
    waits for both reviews again."""
    waiting_for_review_2(checkpoints)
    desk = checkpoints.outbox.desk
    assert save(checkpoints, path_of(checkpoints, level))[0] == 200
    changes = {
        "staging": "UPDATE hub.core_pull SET base = 'staging' WHERE number = %s",
        "main": "UPDATE hub.core_pull SET base = 'main' WHERE number = %s",
        "release": "UPDATE hub.core_pull SET release = true WHERE number = %s",
        "uncoordinated": "UPDATE hub.core_repo SET coordinated = false WHERE id = (SELECT repo_id FROM hub.core_pull"
        " WHERE number = %s)",
        "unlisted": "UPDATE hub.core_repo SET unlisted_at = now() WHERE id = (SELECT repo_id FROM hub.core_pull"
        " WHERE number = %s)",
    }
    desk.execute(changes[change], NUMBER)
    fact = f"SELECT {mergerules.FACT}, {mergereleases.STANDING} IS NULL FROM hub.core_pull p WHERE p.number = %s"
    assert desk.rows(fact, NUMBER)[0][0] is None
    if change in ("staging", "main", "release"):
        assert desk.rows(fact, NUMBER) == [(None, True)]
    assert again(checkpoints) == 0
    assert requests(checkpoints) == 0


@pytest.mark.parametrize(
    "held",
    [
        "off",
        "frozen",
        "draft_hold",
        "conflict",
        "checks",
        "changes_requested",
        "review1",
        "review1_missing",
        "review2",
        "protected",
    ],
)
@pytest.mark.parametrize("level", ["pull", "task"])
def test_a_release_lifts_nothing_but_a_review_2_that_is_not_there_yet(
    checkpoints: Checkpoints, recorded: list[str], level: str, held: str
) -> None:
    changes: dict[str, dict[str, Any]] = {
        "draft_hold": {"draft": True, "draft_hold": "held"},  # a person set it back to draft
        "conflict": {"mergeable": False},
        "checks": {"checks": "failure"},
        "changes_requested": {"changes_requested": True},
        "review1": {"review1": "defects"},
        "review1_missing": {"review1": "missing"},
        "review2": {"review2": "defects"},  # a merge blocker a Review 2 recorded at the head
        "protected": {"protected": True},
    }
    waiting_for_review_2(checkpoints, **changes.get(held, {}))
    if held == "review2":
        unreviewed(checkpoints, "defects")
    assert save(checkpoints, path_of(checkpoints, level))[0] == 200
    if held == "off":
        assert setting(checkpoints, "off")[0] == 200
    elif held == "frozen":
        desk = checkpoints.outbox.desk
        desk.execute(
            "INSERT INTO hub.merge_freeze (org_id, frozen, set_by, set_at) VALUES (%s, true, %s, now())",
            desk.org,
            checkpoints.scene.admin.id,
        )
    assert again(checkpoints) == 0
    assert (recorded, requests(checkpoints)) == ([], 0)  # neither taken out of draft nor merged


def test_a_members_released_pull_request_still_waits_for_an_admins_word_on_it(checkpoints: Checkpoints) -> None:
    """Whose pull requests the hub merges stays its own condition (`not_admin`), as under the setting."""
    waiting_for_review_2(checkpoints)
    members(checkpoints)
    repo, _number = pull_of(checkpoints)
    desk, admin = checkpoints.outbox.desk, str(checkpoints.scene.admin.id)
    with desk.hub.pool.connection() as connection, connection.transaction():
        found = mergereleases.put_pull(
            connection, UUID(str(desk.org)), UUID(admin), (OTHER, NUMBER), "review1", desk.hub.clock()
        )
    assert found is True
    assert (again(checkpoints), requests(checkpoints)) == (0, 0)
    assert desk.rows("SELECT released FROM hub.core_pull_merge_release WHERE repo_id = %s", str(repo)) == [(True,)]


@pytest.mark.parametrize("level", ["pull", "task"])
def test_a_released_draft_is_taken_out_of_draft_after_review_1(
    checkpoints: Checkpoints, recorded: list[str], level: str
) -> None:
    """The Ready flow of the hub follows the release (ADR-1905)."""
    waiting_for_review_2(checkpoints, draft=True)
    again(checkpoints)
    assert recorded == []
    assert save(checkpoints, path_of(checkpoints, level))[0] == 200
    again(checkpoints)
    assert (len(recorded), requests(checkpoints)) == (1, 0)


def asked_ready(checkpoints: Checkpoints) -> readying.Decision:
    """Check H3e's decision on the Ready a session of the pull request's task asks for (`readying.decide`), from the
    kept facts of the head as the assessor reads them."""
    desk = checkpoints.outbox.desk
    # the assessor takes facts that are fresh by the database's own time and read after the reader's newest change
    desk.execute(
        "UPDATE hub.core_pull_facts f SET built_at = now(), source_read_at = GREATEST(now(), (SELECT p.changed_at"
        " FROM hub.core_pull p WHERE p.repo_id = f.repo_id AND p.number = f.number))"
    )
    target = readying.ReadyFacts.model_validate(
        {
            "wanted": True,
            "repo": OTHER,
            "number": NUMBER,
            "head_sha": sha_of(HEAD),
            "pull": {"epoch": 1, "tag": TAG},
        }
    )
    with desk.hub.pool.connection() as connection:
        found = readying.decide(
            connection,
            readying.TYPE,
            target,
            org=UUID(str(desk.org)),
            wg_id=UUID(str(desk.wg)),
            task_id=UUID(task_of(checkpoints)),
        )
    assert found is not None
    return found


@pytest.mark.parametrize("level", ["pull", "task"])
def test_the_ready_a_session_asks_for_follows_the_release(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch, level: str
) -> None:
    """Check H3e accepts a session's Ready after a clean Review 1 only while the release stands, and a person's draft
    hold refuses it all the same (ADR-1905)."""
    org = UUID(str(checkpoints.outbox.desk.org))
    writer = live.GitHubWriter(lambda *_: (200, {}), {})
    monkeypatch.setattr(live, "WRITER", [live.OrgWriters({org: writer})])
    free = {"state": "none", "holder": None, "else": "none"}
    read_ = {hubfacts.READY_HOLD: free, hubfacts.REVIEW2_MODEL_READ: True}
    waiting_for_review_2(checkpoints, draft=True, **read_)
    path = path_of(checkpoints, level)
    refused = asked_ready(checkpoints)
    assert (refused.code, refused.reason, refused.pull) == (readying.CODE, "review2_missing", None)
    assert save(checkpoints, path)[0] == 200
    accepted = asked_ready(checkpoints)
    assert (accepted.code, accepted.reason, accepted.head_sha) == (None, None, sha_of(HEAD))
    assert accepted.pull is not None
    held = {**read_, hubfacts.READY_HOLD: {**free, "state": "held", "else": "held"}}
    finished(checkpoints, facts(**UNCLASSED, review2="missing", draft=True, **held))
    unreviewed(checkpoints, "missing")
    assert asked_ready(checkpoints).reason == "draft_hold"
    finished(checkpoints, facts(**UNCLASSED, review2="missing", draft=True, **read_))
    unreviewed(checkpoints, "missing")
    assert asked_ready(checkpoints).code is None
    assert save(checkpoints, path, "inherit")[0] == 200
    assert asked_ready(checkpoints).reason == "review2_missing"


@pytest.mark.parametrize("level", ["pull", "task"])
def test_a_released_pull_request_without_a_link_is_merged_too(checkpoints: Checkpoints, level: str) -> None:
    """The path of a person whose pull requests the hub merges at once (`agent_hub.automerge.unlinked`)."""
    waiting_for_review_2(checkpoints)
    named(checkpoints, creator(checkpoints))
    unlink(checkpoints)
    assert again(checkpoints) == 0
    assert save(checkpoints, path_of(checkpoints, level))[0] == 200  # a closed task takes one too
    assert again(checkpoints) == 1
    assert request_of(checkpoints)[1] == "owner"


def test_a_window_of_the_reviewed_ones_holds_those_without_a_release_too(checkpoints: Checkpoints) -> None:
    """The release is a part of the answer for each key of the window, never a condition of the window: so a window ends
    after its keys however few are released (`hubdecide._UNLINKED_REVIEWED`)."""
    waiting_for_review_2(checkpoints)
    named(checkpoints, creator(checkpoints))
    unlink(checkpoints)
    hub, pull = checkpoints.outbox.desk.hub, pull_of(checkpoints)

    def window() -> tuple[list[Any], set[Any]]:
        with hub.pool.connection() as connection:
            [(_name, keys, ours)] = [
                item for item in hubdecide._unlinked(connection, hub.clock(), None)[1] if item[0] == "reviewed"
            ]
        return [(str(repo), number) for repo, number in keys], {(str(repo), number) for repo, number in ours}

    key = (str(pull[0]), pull[1])
    assert window() == ([key], set())
    assert save(checkpoints, pull_path(checkpoints))[0] == 200
    assert window() == ([key], {key})


def assessed(checkpoints: Checkpoints) -> str | None:
    """The first condition the executor's own last check of the one request misses (`engine._ROW`, live)."""
    desk = checkpoints.outbox.desk
    ident = request_of(checkpoints)[0]
    with desk.hub.pool.connection() as connection:
        row = connection.execute(engine._ROW, (ident,)).fetchone()
    assert row is not None
    pinned = Pinned(str(ident), OTHER, NUMBER, "develop", sha_of(HEAD), engine.VERSION, 0)
    inputs, _origin = engine.inputs_of(tuple(row), pinned, desk.hub.clock())
    assert inputs.facts is not None
    return first_missing(inputs.facts, inputs.conditions, desk.hub.clock(), enabled=True, account=True)


@pytest.mark.parametrize("level", ["pull", "task"])
def test_a_release_taken_back_after_the_hand_over_holds_the_write(checkpoints: Checkpoints, level: str) -> None:
    waiting_for_review_2(checkpoints)
    path = path_of(checkpoints, level)
    assert save(checkpoints, path)[0] == 200
    assert hub_pass(checkpoints) == 1
    assert assessed(checkpoints) is None
    assert save(checkpoints, path, "inherit")[0] == 200
    assert assessed(checkpoints) == "review2"


# --------------------------------------------------------------------------------- another pull request of the number

OLD_IDS = "node_id = 'PR_old', github_id = 111"
NEW_IDS = "node_id = 'PR_new', github_id = 222"
NO_IDS = "node_id = NULL, github_id = NULL"
REPLACED = {
    "the same author in the same second": NEW_IDS,
    "another author at another time": f"{NEW_IDS}, author = 'somebody-else', created_at = now() - interval '1 hour'",
}
"""The repository was replaced under the same name: GitHub's IDs alone tell the new pull request of the number from the
old one."""
INHERITED = [(level, how) for level in ("pull", "task") for how in REPLACED.values()]


def rebuilt(checkpoints: Checkpoints) -> None:
    """The facts of the head built anew, still without a Review 2."""
    finished(checkpoints, facts(**UNCLASSED, review2="missing"))
    unreviewed(checkpoints, "missing")


def worked(
    checkpoints: Checkpoints, task: str, role: str = "pushed", *, ago: str = "0", pull_id: int | None = None
) -> None:
    """An operation of `task` wrote to the pull request, whose end the hub received `ago`; only now registered."""
    ident = str(uuid7())
    checkpoints.outbox.desk.execute(
        "INSERT INTO hub.core_pull_task (id, org_id, repo_id, number, task_id, operation_id, role, source, at, pull_id)"
        " VALUES (%s, %s, %s, %s, %s, %s, %s, 'operation', now() - %s::interval, %s)",
        ident,
        checkpoints.outbox.desk.org,
        str(pull_of(checkpoints)[0]),
        NUMBER,
        task,
        ident,
        role,
        ago,
        pull_id,
    )


def replace(checkpoints: Checkpoints, how: str) -> None:
    checkpoints.outbox.desk.execute(f"UPDATE hub.core_pull SET {how} WHERE number = %s", NUMBER)


def given(checkpoints: Checkpoints, level: str) -> tuple[str, str]:
    """A pull request three hours old, released by itself or by a task that took it over: the path of the release and
    that task. The task that created it is an admin's and was heard of just now, so the hub merges the new pull request
    as well, and the release alone decides."""
    waiting_for_review_2(checkpoints)
    replace(checkpoints, f"{OLD_IDS}, created_at = now() - interval '3 hours', author = 'the-owner'")
    rebuilt(checkpoints)
    task = other_task(checkpoints, admin=True)
    worked(checkpoints, task, "adopted", ago="2 hours", pull_id=111)
    path = pull_path(checkpoints) if level == "pull" else task_path(task)
    assert save(checkpoints, path)[0] == 200
    told(checkpoints)
    assert read(checkpoints, pull_path(checkpoints))["level"] == level
    return path, task


def holds(checkpoints: Checkpoints) -> tuple[bool, bool]:
    """Whether the decision lets Review 2 follow, and whether a release is named."""
    fact = f"SELECT {mergerules.FACT} IS NOT NULL, {mergereleases.STANDING} IS NOT NULL FROM hub.core_pull p"
    [(follows, named_)] = checkpoints.outbox.desk.rows(fact + " WHERE p.number = %s", NUMBER)
    return follows, named_


@pytest.mark.parametrize(("level", "how"), INHERITED)
def test_another_pull_request_of_the_number_never_inherits_a_release(
    checkpoints: Checkpoints, level: str, how: str
) -> None:
    """Review 2 of #4556 and of #5053. Red before: the release was found by the repository's row and the number alone,
    so the hub merged the new pull request without a Review 2."""
    path, task = given(checkpoints, level)
    assert holds(checkpoints) == (True, True)
    replace(checkpoints, how)
    rebuilt(checkpoints)
    assert holds(checkpoints) == (False, False)
    assert again(checkpoints) == 0
    asked.pulls([pull_of(checkpoints)])
    told(checkpoints)
    shown = read(checkpoints, pull_path(checkpoints))
    assert (shown["merge_after"], shown["set_by"], shown["set_at"]) == ("inherit", None, None)
    assert (shown["level"], shown["task"], shown["releasable"]) == (None, None, True)
    if level == "pull":  # the old release is none of this one: nothing to take back, and a new one is a change
        assert save(checkpoints, path, "inherit")[1]["merge_after"] == "inherit"
        assert len(audited(checkpoints, mergereleases.PULL_AUDIT)) == 1
        assert save(checkpoints, path)[1]["level"] == "pull"
        detail = audited(checkpoints, mergereleases.PULL_AUDIT)[1][5]
        assert (detail["before_merge_after"], detail["merge_after"]) == ("inherit", "review1")
        assert save(checkpoints, path)[1]["level"] == "pull"
        assert len(audited(checkpoints, mergereleases.PULL_AUDIT)) == 2
    else:
        worked(checkpoints, task)  # a push names no pull request by GitHub's ID
        assert holds(checkpoints) == (False, False)
        worked(checkpoints, task, "adopted", pull_id=222)  # the released task takes the new one over
    assert holds(checkpoints) == (True, True)
    assert again(checkpoints) == 1


@pytest.mark.parametrize(("level", "how"), [*INHERITED, ("pull", NO_IDS), ("task", NO_IDS)])
def test_a_pull_request_replaced_after_the_hand_over_holds_the_write(
    checkpoints: Checkpoints, level: str, how: str
) -> None:
    given(checkpoints, level)
    assert again(checkpoints) == 1
    assert assessed(checkpoints) is None
    replace(checkpoints, how)
    assert assessed(checkpoints) == "review2"


@pytest.mark.parametrize("level", ["pull", "task"])
def test_a_pull_request_whose_ids_the_hub_does_not_hold_is_released_by_nothing(
    checkpoints: Checkpoints, level: str
) -> None:
    """Review 2 of #5053: null never proves that a release belongs to the pull request. A save is refused with its
    reason until the IDs are read, and taking back ends the release that stands for good."""
    path, _task = given(checkpoints, level)
    replace(checkpoints, NO_IDS)
    rebuilt(checkpoints)
    assert (holds(checkpoints), again(checkpoints)) == ((False, False), 0)
    status, refused = save(checkpoints, pull_path(checkpoints))
    assert (status, refused["error"], refused["detail"]) == (409, "conflict", {"reason": "pull_unread"})
    replace(checkpoints, OLD_IDS)  # read, and it is the one that was released
    assert holds(checkpoints) == (True, True)
    replace(checkpoints, NO_IDS)
    assert save(checkpoints, path, "inherit")[0] == 200
    action = mergereleases.PULL_AUDIT if level == "pull" else mergereleases.TASK_AUDIT
    assert [row[5]["merge_after"] for row in audited(checkpoints, action)] == ["review1", "inherit"]
    replace(checkpoints, OLD_IDS)
    assert holds(checkpoints) == (False, False)


@pytest.mark.parametrize("role", ["pushed", "rebased", "resolved_conflicts", "created", "adopted"])
def test_a_task_releases_a_pull_request_only_by_an_operation_that_named_it_by_its_id(
    checkpoints: Checkpoints, role: str
) -> None:
    """Review 2 of #5053. Red before: an operation that ended up to a minute before the present pull request was created
    counted by its time, so a push to the older one of the number released its replacement, also one of another
    author. Only a creation and an adoption report the ID, and the table keeps none of another role."""
    waiting_for_review_2(checkpoints)
    task = other_task(checkpoints, admin=True)
    replace(checkpoints, f"{NEW_IDS}, created_at = now() - interval '1 hour', author = 'somebody-else'")
    rebuilt(checkpoints)
    assert save(checkpoints, task_path(task))[0] == 200
    for ago in ("1 hour 30 seconds", "0"):  # right before the creation, and received long after it
        worked(checkpoints, task, role, ago=ago)
    named_ = role if role in CREATION_ROLES else "adopted"
    for ago in ("1 hour 30 seconds", "0"):  # the older one
        worked(checkpoints, task, named_, ago=ago, pull_id=111)
    assert (holds(checkpoints), again(checkpoints)) == ((False, False), 0)
    worked(checkpoints, task, named_, pull_id=222)
    assert (holds(checkpoints), again(checkpoints)) == ((True, True), 1)


def test_a_release_that_names_no_pull_request_releases_nothing(checkpoints: Checkpoints) -> None:
    """A row from before migration `20270101181500_merge_release_identity`, or of the previous hub code: none of the
    present pull request, whether the hub holds its node ID or not. An admin's new release overwrites it."""
    waiting_for_review_2(checkpoints)
    desk = checkpoints.outbox.desk
    desk.execute(
        "INSERT INTO hub.core_pull_merge_release (repo_id, number, org_id, released, set_by, set_at)"
        " VALUES (%s, %s, %s, true, %s, now())",
        str(pull_of(checkpoints)[0]),
        NUMBER,
        desk.org,
        checkpoints.scene.admin.id,
    )
    assert (holds(checkpoints), again(checkpoints)) == ((False, False), 0)
    assert read(checkpoints, pull_path(checkpoints))["merge_after"] == "inherit"
    replace(checkpoints, NO_IDS)
    assert holds(checkpoints) == (False, False)
    replace(checkpoints, NEW_IDS)
    assert save(checkpoints, pull_path(checkpoints))[1]["level"] == "pull"
    assert desk.rows("SELECT pull_node_id FROM hub.core_pull_merge_release") == [("PR_new",)]
    assert again(checkpoints) == 1


def test_a_release_taken_back_after_the_merge_leaves_the_merge_and_the_tasks_release(checkpoints: Checkpoints) -> None:
    waiting_for_review_2(checkpoints)
    desk, path = checkpoints.outbox.desk, path_of(checkpoints, "pull")
    assert save(checkpoints, path)[0] == 200
    assert hub_pass(checkpoints) == 1
    desk.execute("UPDATE hub.core_pull SET state = 'merged' WHERE number = %s", NUMBER)
    status, answer = save(checkpoints, path, "inherit")
    assert (status, answer["merge_after"], answer["level"]) == (200, "inherit", None)
    assert desk.rows("SELECT state FROM hub.core_pull WHERE number = %s", NUMBER) == [("merged",)]
    assert requests(checkpoints) == 1  # nothing ordered twice, nothing undone
    assert len(audited(checkpoints, mergereleases.PULL_AUDIT)) == 2


def test_the_switch_that_lets_the_hub_merge_by_itself_is_asked_as_for_the_setting(checkpoints: Checkpoints) -> None:
    waiting_for_review_2(checkpoints)
    assert save(checkpoints, path_of(checkpoints, "pull"))[0] == 200
    selfmerge._BOUND[0] = False
    assert again(checkpoints) == 0
    stored(checkpoints)
    assert read(checkpoints, pull_path(checkpoints))["level"] is None


def test_the_reader_and_the_decision_agree(checkpoints: Checkpoints) -> None:
    """`STANDING` names a release exactly when `RELEASED` holds, and the refused bases are the release bases."""
    waiting_for_review_2(checkpoints)
    both = f"SELECT {mergerules.RELEASED}, {mergereleases.STANDING} FROM hub.core_pull p WHERE p.number = %s"
    desk = checkpoints.outbox.desk
    for level in (None, "task", "pull"):
        if level is not None:
            assert save(checkpoints, path_of(checkpoints, level))[0] == 200
        [(released, standing)] = desk.rows(both, NUMBER)
        assert (released, None if standing is None else standing["level"]) == (level is not None, level)
    assert all(f"'{base}'" in mergerules.RELEASABLE for base in releases.RELEASE_BASES)


@pytest.mark.parametrize("table", ["core_pull_merge_release", "task_merge_release"])
def test_the_hub_deletes_no_release(checkpoints: Checkpoints, table: str) -> None:
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        checkpoints.outbox.desk.execute(f"DELETE FROM hub.{table}")


def test_a_release_in_the_repository_of_the_setting_changes_nothing(checkpoints: Checkpoints) -> None:
    """Beside a rule of `review1` the facts still name the base once, and a new build finishes the merge."""
    waiting_for_review_2(checkpoints)
    desk = checkpoints.outbox.desk
    merge_rule(desk, AGENT)
    merge_rule(desk, OTHER)
    assert save(checkpoints, path_of(checkpoints, "pull"))[0] == 200
    finished(checkpoints, facts(**UNCLASSED, review2="missing"))
    unreviewed(checkpoints, "missing")
    assert again(checkpoints) == 1


def test_a_session_reads_the_release_of_its_own_task(checkpoints: Checkpoints) -> None:
    task, session = scene(checkpoints)
    agent = admin_session_agent(checkpoints, session)
    assert error(agent.get(task_path(task)))[1]["merge_after"] == "inherit"
