"""U-HUB-merging (ADR-1660 sections 1, 2 and 4, ADR-1822 amendment of 2026-12-20): an explicitly authorized merge of a
pull request of `dfxswiss/app` into `develop`, end to end through the hub's route and its executor.

The incident of 2026-12-20: a person with write rights told the hub to merge a ready pull request of `dfxswiss/app`;
the hub answered `no_grant`, the workgroup listed no grant and the person could manage none (`can_manage` false). This
suite replays it and shows the one supported provisioning path that lets the hub merge it - an admin appoints a merge
manager, the manager grants exactly that person, repository and base - while nothing else grants it: not the order
itself, not readiness, not a grant of another person, repository or base, not a revoked grant, never a release base."""

from __future__ import annotations

from typing import Any

from agent_hub.crypto.ids import uuid7
from agent_hub.merging import policy
from tests.platform.hub.contexts.support import Checkpoints, error
from tests.platform.hub.merging.support import (
    HEAD,
    Engine,
    Writer,
    ask,
    grant,
    grants_path,
    manage,
    managers_path,
    repo_id,
    session_client,
)
from tests.platform.hub.merging.test_executor import run, state

APP = "DFXswiss/app"


def app_pull(checkpoints: Checkpoints, number: int, *, base: str = "develop", draft: bool = False) -> None:
    """Pull request `number` of `dfxswiss/app` as the hub's reader keeps it, linked to a task of the scene."""
    desk = checkpoints.outbox.desk
    task, _session = checkpoints.outbox.session()
    repo = repo_id(checkpoints, name="dfxswiss/app")
    desk.execute(
        "INSERT INTO hub.core_pull (id, org_id, repo_id, number, title, author, draft, state, base, head, head_sha,"
        " created_at, updated_at, class, counted, merge_ready, release, read_at, written_by) VALUES (%s, %s, %s, %s,"
        " 'Invented change', 'dev-one', %s, 'open', %s, 'feature', %s, now(), now(), 'waiting', true, true, false,"
        " now(), 'reconcile')",
        uuid7(),
        desk.org,
        repo,
        number,
        draft,
        base,
        HEAD,
    )
    desk.execute(
        "INSERT INTO hub.core_pull_task (id, org_id, repo_id, number, task_id, source, at)"
        " VALUES (%s, %s, %s, %s, %s, 'title', now())",
        uuid7(),
        desk.org,
        repo,
        number,
        task,
    )


def ask_app(checkpoints: Checkpoints, actor: Any, number: int, **extra: Any) -> tuple[int, Any]:
    return ask(checkpoints, actor, number, repo=APP, **extra)


def grants_of(checkpoints: Checkpoints, actor: Any) -> dict[str, Any]:
    status, body = error(actor.browser.get(grants_path(checkpoints)))
    assert status == 200, body
    return dict(body)


def test_the_incident_ready_and_ordered_is_no_right(checkpoints: Checkpoints) -> None:
    """A person with write rights, a ready pull request and an explicit order: still `no_grant`, nothing queued, and
    the workgroup shows what the person saw - no grant, and no right to set one."""
    writer = checkpoints.scene.writer
    app_pull(checkpoints, 2315)
    assert ask_app(checkpoints, writer, 2315) == (403, {"error": "forbidden", "detail": {"reason": "no_grant"}})
    listed = grants_of(checkpoints, writer)
    assert (listed["grants"], listed["can_manage"]) == ([], False)
    managers = error(writer.browser.get(managers_path(checkpoints)))
    assert managers[0] == 200
    assert managers[1]["managers"] == []  # nobody in the organization may grant yet
    assert checkpoints.outbox.desk.rows("SELECT count(*) FROM hub.merge_request") == [(0,)]


def test_the_supported_provisioning_lets_the_hub_merge_exactly_that_head(checkpoints: Checkpoints) -> None:
    """Admin appoints a manager, the manager grants person, repository and base; the person's request is pinned to
    the head and the grant, and the executor writes once at exactly that head."""
    writer = checkpoints.scene.writer
    app_pull(checkpoints, 2316)
    manage(checkpoints)
    status, made = grant(checkpoints, writer.id, repo=APP)
    assert (status, made["repo"], made["base"], made["release"]) == (200, "dfxswiss/app", "develop", False)
    engine, written = Engine(), Writer()
    policy.configure(assessor=engine)
    status, body = ask_app(checkpoints, writer, 2316)
    assert status == 200, body
    assert (body["repo"], body["head_sha"], body["grant_id"], body["actor_id"]) == (
        "dfxswiss/app",
        HEAD,
        made["id"],
        writer.id,
    )
    assert run(checkpoints, engine, written) == 1
    assert state(checkpoints, body["id"]) == ("merged", None, 0, "c" * 40)
    assert written.calls == [(body["id"], HEAD, "squash")]
    assert run(checkpoints, engine, written) == 0  # a repeated pass writes nothing twice


def test_only_the_exact_person_repository_and_base_are_covered(checkpoints: Checkpoints) -> None:
    """Refusal without the correct identity, repository or base: each a grant that exists but covers another scope."""
    scene_ = checkpoints.scene
    app_pull(checkpoints, 2317)
    app_pull(checkpoints, 2318, base="main")
    assert grant(checkpoints, scene_.admin.id, repo=APP)[0] == 200  # another person
    assert grant(checkpoints, scene_.writer.id)[0] == 200  # another repository (dfxswiss/agent)
    assert ask_app(checkpoints, scene_.writer, 2317)[1]["detail"] == {"reason": "no_grant"}
    assert grant(checkpoints, scene_.writer.id, repo=APP)[0] == 200  # develop only
    # release denial: a develop grant never covers main, and a release needs a release grant of its own
    assert ask_app(checkpoints, scene_.writer, 2318, base="main")[1]["detail"] == {"reason": "no_grant"}
    assert ask_app(checkpoints, scene_.writer, 2317)[0] == 200


def test_a_revoked_grant_never_merges_and_a_session_asks_only_as_its_person(checkpoints: Checkpoints) -> None:
    writer = checkpoints.scene.writer
    app_pull(checkpoints, 2319)
    status, made = grant(checkpoints, writer.id, repo=APP)
    assert status == 200
    engine, written = Engine(), Writer()
    policy.configure(assessor=engine)
    status, body = ask_app(checkpoints, writer, 2319)
    assert status == 200
    revoke = f"{grants_path(checkpoints)}/{made['id']}/revoke"
    assert error(checkpoints.scene.admin.browser.post(revoke, json={}))[0] == 200
    run(checkpoints, engine, written)
    assert state(checkpoints, body["id"])[:2] == ("refused", "grant_revoked")
    assert written.calls == []
    assert ask_app(checkpoints, writer, 2319)[1]["detail"] == {"reason": "no_grant"}
    # ADR-1905: a session asks as its person - refused while the grant is revoked, queued under a live grant, and the
    # executor writes once at exactly the pinned head
    app_pull(checkpoints, 2323)
    agent = session_client(checkpoints, writer.id)
    assert ask_app(checkpoints, agent, 2323)[1]["detail"] == {"reason": "no_grant"}
    assert checkpoints.outbox.desk.rows("SELECT 1 FROM hub.merge_request WHERE number = 2323") == []
    assert grant(checkpoints, writer.id, repo=APP)[0] == 200
    status, asked = ask_app(checkpoints, agent, 2323)
    assert (status, asked["actor_id"]) == (200, writer.id)
    engine, written = Engine(), Writer()
    run(checkpoints, engine, written)
    assert state(checkpoints, asked["id"]) == ("merged", None, 0, "c" * 40)
    assert written.calls == [(asked["id"], HEAD, "squash")]


def test_the_assessment_refuses_a_draft_failed_checks_and_a_protected_path_at_the_head(
    checkpoints: Checkpoints,
) -> None:
    """A grant authorizes the request, never the head: the executor's assessment still refuses what is not finished,
    and nothing is written."""
    writer = checkpoints.scene.writer
    assert grant(checkpoints, writer.id, repo=APP)[0] == 200
    for number, refused in ((2320, ("draft",)), (2321, ("checks",)), (2322, ("protected_path",))):
        app_pull(checkpoints, number, draft=refused == ("draft",))
        engine, written = Engine(refuse=refused), Writer()
        policy.configure(assessor=engine)
        status, body = ask_app(checkpoints, writer, number)
        assert status == 200, body
        run(checkpoints, engine, written)
        assert state(checkpoints, body["id"])[:2] == ("refused", "assessment_failed"), refused
        assert written.calls == []
