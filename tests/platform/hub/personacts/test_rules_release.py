"""U-HUB-personacts (ADR-4767): the release of a pull request that changes rules documents, on a real PostgreSQL.

- An admin of the repository on GitHub releases exactly one pull request at exactly one head, in the browser, through
  their local agent or through their hosted orchestrator; anybody else, and every session, is refused.
- The merge executor writes no merge of rules documents without that release, whoever or whatever ordered it, and none
  of rules documents mixed with other files at all: before the assessment is trusted, at the send and in the merge
  queue.
- A release counts for no other repository, pull request, head or base, ends with every push, and counts only while the
  right `admin` is kept and young.
- An active admin of the organization the repository belongs to releases without a GitHub account, as long as they have
  that role; an admin of an organization that only lists the repository does not.

Red on the old state: there was no such condition; every order, grant and owner merged a change of the rules."""

from __future__ import annotations

from collections.abc import Callable
from datetime import timedelta
from typing import Any
from uuid import UUID

import psycopg
import pytest
from psycopg.types.json import Jsonb

from agent_hub.automerge import rulesrelease
from agent_hub.crypto.ids import uuid7
from agent_hub.merging import executor, requests
from agent_hub.personacts import rights, rules
from tests.platform.hub.contexts.support import Checkpoints, error
from tests.platform.hub.merging.support import (
    HEAD,
    Engine,
    Writer,
    hosted_client,
    local_client,
    pull,
    repo_id,
    session_client,
    set_pull,
)
from tests.platform.hub.merging.test_assessed_facts import Sending
from tests.platform.hub.merging.test_executor import automatic, queued, row_of, run, state
from tests.platform.hub.merging.test_executor_workflows import kept
from tests.platform.hub.orgs.support import new_id
from tests.platform.hub.personacts.support import ACCOUNT, KEPT, Acts, named, reached, reason, right
from tests.platform.hub.tasks.support import audit_rows

NAME = "dfxswiss/agent"
NUMBER, OTHER = 61, 62
NEW_HEAD = "e" * 40
ONLY, MIXED = {"rules_files": "only"}, {"rules_files": "mixed"}
ROWS = "SELECT number, head_sha, person_id::text, account_id, agent_id, session_id FROM hub.rules_release ORDER BY id"


@pytest.fixture
def acts(checkpoints: Checkpoints) -> Acts:
    """The scene's writer, whose confirmed GitHub account is an admin of the repository `NAME`."""
    found = Acts(checkpoints)
    right(checkpoints, "admin", name=NAME)
    return found


def release(
    acts: Acts, number: int = NUMBER, head: str = HEAD, client: Any = None, repo: str = "DFXswiss/agent"
) -> tuple[int, Any]:
    """`POST …/rules-release` by the writer's browser, or by `client`."""
    path = f"/v1/orgs/{acts.org}/pulls/{repo}/{number}/rules-release"
    return error((client or acts.writer.browser).post(path, json={"head_sha": head}))


def changing(checkpoints: Checkpoints, facts: dict[str, Any], number: int = NUMBER) -> None:
    """The open pull request `number` of `NAME`, whose kept facts say `facts` of its changed files."""
    pull(checkpoints, number)
    kept(checkpoints, number, facts)


def ordered(checkpoints: Checkpoints, facts: dict[str, Any], number: int = NUMBER) -> tuple[Engine, str]:
    """The same with a queued merge request of the writer, whom an admin's grant covers."""
    engine = Engine()
    ident = queued(checkpoints, number, engine)
    kept(checkpoints, number, facts)
    return engine, ident


def refused(checkpoints: Checkpoints, ident: str) -> tuple[str, str, list[str]]:
    [row] = checkpoints.outbox.desk.rows("SELECT state, reason, blockers FROM hub.merge_request WHERE id = %s", ident)
    return row[0], row[1], list(row[2] or ())


# ------------------------------------------------------------------ who may release


def test_an_admin_of_the_repository_releases_in_the_browser(checkpoints: Checkpoints, acts: Acts) -> None:
    changing(checkpoints, ONLY)
    status, body = release(acts)
    assert status == 200, body
    assert (body["release"]["number"], body["release"]["head_sha"]) == (NUMBER, HEAD)
    assert acts.desk.rows(ROWS) == [(NUMBER, HEAD, acts.writer.id, ACCOUNT, None, None)]
    [row] = audit_rows(acts.desk, "pr.rules_release")
    assert (row[3]["pull"], row[3]["head"], row[3]["role"], row[3]["agent_id"]) == (NUMBER, HEAD, "admin", None)
    assert (row[3]["basis"], row[3]["role_read_at"] is None) == ("repo_admin", False)
    # the same release again answers the kept one and writes nothing
    acts.hub.clock.advance(5)
    assert release(acts) == (200, body)
    assert len(acts.desk.rows(ROWS)) == 1
    assert len(audit_rows(acts.desk, "pr.rules_release")) == 1


@pytest.mark.parametrize("client", [local_client, hosted_client], ids=["local agent", "hosted orchestrator"])
def test_the_persons_agent_passes_the_release_on(
    checkpoints: Checkpoints, acts: Acts, client: Callable[[Checkpoints, str], Any]
) -> None:
    changing(checkpoints, ONLY)
    status, body = release(acts, client=client(checkpoints, acts.writer.id))
    assert status == 200, body
    [(number, head, person, _account, agent, session)] = acts.desk.rows(ROWS)
    assert (number, head, person) == (NUMBER, HEAD, acts.writer.id)
    assert agent is not None  # the row names through whom the release came
    assert (session is not None) is (client is hosted_client)


def test_a_session_releases_nothing(checkpoints: Checkpoints, acts: Acts) -> None:
    """An ordinary task session of the same admin: it would release the change of the rules it wrote itself."""
    changing(checkpoints, ONLY)
    status, body = release(acts, client=session_client(checkpoints, acts.writer.id))
    assert (status, body["error"]) == (403, "mode_needs_instruction")
    assert acts.desk.rows(ROWS) == []


def test_nobody_without_the_right_admin_releases(
    checkpoints: Checkpoints, acts: Acts, owner: psycopg.Connection[Any]
) -> None:
    changing(checkpoints, ONLY)
    for role in ("none", "read", "triage", "write", "maintain"):
        right(checkpoints, role, name=NAME)
        assert reason(release(acts)) == (409, "conflict", rights.MISSING), role
    # an admin of an organization that only lists the repository, without a GitHub account, is no admin of it
    admin = checkpoints.scene.admin
    assert reason(release(acts, client=admin.browser)) == (409, "conflict", rights.UNNAMED)
    # an account the client only named proves nothing
    named(checkpoints, admin.id, ACCOUNT + 7)
    right(checkpoints, "admin", ACCOUNT + 7, name=NAME)
    assert reason(release(acts, client=admin.browser)) == (409, "conflict", rights.UNCONFIRMED)
    # the right in another repository says nothing about this one
    # (the hub's own role may not delete a right, so the database's owner makes it one that was never read)
    owner.execute("DELETE FROM hub.github_right WHERE account_id = %s", (ACCOUNT,))
    right(checkpoints, "admin")
    assert reason(release(acts)) == (409, "conflict", rights.UNREAD)
    # nor a read that became too old
    right(checkpoints, "admin", name=NAME, at=acts.hub.clock() - rights.MAX_AGE - timedelta(seconds=1))
    assert reason(release(acts)) == (409, "conflict", rights.UNREAD)
    assert acts.desk.rows(ROWS) == []


def test_a_release_names_an_open_pull_request_of_rules_documents_at_its_head(
    checkpoints: Checkpoints, acts: Acts
) -> None:
    assert reason(release(acts)) == (409, "conflict", "pull_unknown")
    pull(checkpoints, NUMBER)
    assert reason(release(acts)) == (409, "conflict", "facts_missing")
    kept(checkpoints, NUMBER, {"rules_files": None})
    assert reason(release(acts)) == (409, "conflict", "facts_missing")
    facts = "UPDATE hub.core_pull_facts SET facts = facts || jsonb_build_object('rules_files', %s::text)"
    for kind, expected in (("mixed", "rules_mixed"), ("none", "rules_unchanged")):
        acts.desk.execute(facts, kind)
        assert reason(release(acts)) == (409, "conflict", expected)
    acts.desk.execute(facts, "only")
    assert reason(release(acts, head=NEW_HEAD)) == (409, "conflict", "stale_head")
    set_pull(checkpoints, NUMBER, state="closed")
    assert reason(release(acts)) == (409, "conflict", "not_open")
    assert acts.desk.rows(ROWS) == []


# ------------------------------------------------------------------ what the merge executor writes


@pytest.mark.parametrize(
    ("facts", "blocker"),
    [(MIXED, "rules_mixed"), ({"rules_files": None}, "files_unread"), (ONLY, "rules_release")],
    ids=["mixed", "unread", "unreleased"],
)
def test_no_order_merges_past_the_rules_documents(
    checkpoints: Checkpoints, facts: dict[str, Any], blocker: str
) -> None:
    """The decision engine passes the head, as one would that lifted the condition: the executor asks by itself, for a
    person's request under a grant and for the hub's own path."""
    writer = Writer()
    engine, ident = ordered(checkpoints, facts)
    run(checkpoints, engine, writer)
    assert refused(checkpoints, ident) == ("refused", "assessment_failed", [blocker])
    ident = automatic(checkpoints, OTHER, engine)
    kept(checkpoints, OTHER, facts)
    run(checkpoints, engine, writer)
    assert refused(checkpoints, ident) == ("refused", "assessment_failed", [blocker])
    assert writer.calls == []


def test_the_executor_asks_it_of_every_origin(checkpoints: Checkpoints) -> None:
    _engine, ident = ordered(checkpoints, ONLY)
    row = list(row_of(checkpoints, ident))
    hub = checkpoints.outbox.hub
    origins = {"api", requests.COORDINATOR, requests.OWNER, *requests.AUTOMATIC} - {requests.OUTSIDE}
    with hub.pool.connection() as connection:
        for origin in sorted(origins):
            row[executor.ORIGIN] = origin
            assert executor._head_held(connection, tuple(row), hub.clock()) == rulesrelease.RELEASE, origin


def test_an_admins_release_leads_to_the_merge(checkpoints: Checkpoints, acts: Acts) -> None:
    engine, ident = ordered(checkpoints, ONLY)
    assert release(acts, client=local_client(checkpoints, acts.writer.id))[0] == 200
    writer = Sending()
    run(checkpoints, engine, writer)
    assert state(checkpoints, ident)[:2] == ("merged", None)
    assert writer.sent == [ident]


def test_the_release_lifts_nothing_else(checkpoints: Checkpoints, acts: Acts) -> None:
    engine, ident = ordered(checkpoints, ONLY)
    assert release(acts)[0] == 200
    engine.refuse = ("review1",)
    writer = Writer()
    run(checkpoints, engine, writer)
    assert refused(checkpoints, ident) == ("refused", "assessment_failed", ["review1"])
    assert writer.calls == []


def test_a_release_of_one_pull_request_never_counts_for_another(checkpoints: Checkpoints, acts: Acts) -> None:
    changing(checkpoints, ONLY)
    assert release(acts)[0] == 200
    engine, ident = ordered(checkpoints, ONLY, OTHER)
    writer = Writer()
    run(checkpoints, engine, writer)
    assert refused(checkpoints, ident)[2] == ["rules_release"]
    assert writer.calls == []
    # nor for whose pull request it is and its class, which the same fact lifts (`conditions.released`)
    assert (core(checkpoints), core(checkpoints, OTHER)) == (True, False)


def held(checkpoints: Checkpoints, head: str = HEAD, base: str = "develop", repo: str = NAME) -> str | None:
    hub, desk = checkpoints.outbox.hub, checkpoints.outbox.desk
    with hub.pool.connection() as connection:
        return rulesrelease.held(
            connection, org=UUID(str(desk.org)), repo=repo, number=NUMBER, head=head, base=base, now=hub.clock()
        )


def core(checkpoints: Checkpoints, number: int = NUMBER, repo: str = NAME) -> bool:
    """What the deciding statement reads of the release of the pull request `number` (`rulesrelease.CORE`)."""
    [(found,)] = checkpoints.outbox.desk.rows(
        f"SELECT {rulesrelease.CORE} FROM hub.core_pull p JOIN hub.core_repo r ON r.id = p.repo_id"
        " WHERE r.full_name = %s AND p.number = %s",
        repo,
        number,
    )
    return bool(found)


def test_a_release_in_one_repository_never_counts_in_another(checkpoints: Checkpoints, acts: Acts) -> None:
    """The same number, head and base there, where the same person is an admin as well."""
    changing(checkpoints, ONLY)
    pull(checkpoints, NUMBER, name=KEPT)
    acts.desk.execute(
        "INSERT INTO hub.core_pull_facts (repo_id, number, org_id, head_sha, base_ref, facts, checks_read, built_at,"
        " source_read_at) SELECT %s, number, org_id, head_sha, base_ref, facts, checks_read, built_at, source_read_at"
        " FROM hub.core_pull_facts WHERE repo_id = %s AND number = %s",
        repo_id(checkpoints, name=KEPT),
        repo_id(checkpoints),
        NUMBER,
    )
    right(checkpoints, "admin", name=KEPT)
    assert release(acts)[0] == 200
    assert (held(checkpoints), core(checkpoints)) == (None, True)
    assert (held(checkpoints, repo=KEPT), core(checkpoints, repo=KEPT)) == ("rules_release", False)


def pushed(checkpoints: Checkpoints, head: str) -> None:
    """The hub saw a push to `head`: the new head with its row in the change feed (`pulls.handoff`, `pulls.store`), and
    the facts built of it."""
    desk = checkpoints.outbox.desk
    desk.execute(
        "INSERT INTO hub.core_pull_change (id, org_id, repo_id, number, at, kind, from_value, to_value, cause)"
        " SELECT %s, org_id, repo_id, number, %s, 'head', head_sha, %s, 'read' FROM hub.core_pull"
        " WHERE repo_id = %s AND number = %s",
        str(uuid7()),
        desk.hub.clock(),
        head,
        repo_id(checkpoints),
        NUMBER,
    )
    set_pull(checkpoints, NUMBER, head_sha=head)
    desk.execute("UPDATE hub.core_pull_facts SET head_sha = %s WHERE number = %s", head, NUMBER)


def test_a_push_ends_a_release_also_when_the_head_comes_back(checkpoints: Checkpoints, acts: Acts) -> None:
    """Red on the old state: after the pushes A -> B -> A the release of A counted again."""
    changing(checkpoints, ONLY)
    assert release(acts)[0] == 200
    for head in (NEW_HEAD, HEAD):
        pushed(checkpoints, head)
        assert (held(checkpoints, head), core(checkpoints)) == ("rules_release", False)
    # the person releases the head that came back once more: counted, audited, and the first row stays as it is
    acts.hub.clock.advance(5)
    status, body = release(acts)
    assert status == 200, body
    assert (held(checkpoints), core(checkpoints)) == (None, True)
    assert release(acts) == (200, body)
    assert (len(acts.desk.rows(ROWS)), len(audit_rows(acts.desk, "pr.rules_release"))) == (1, 2)
    assert acts.desk.rows("SELECT base, head_generation FROM hub.rules_release_scope ORDER BY head_generation") == [
        ("develop", 0),
        ("develop", 2),
    ]


def generation(checkpoints: Checkpoints) -> int:
    return int(
        checkpoints.outbox.desk.rows("SELECT head_generation FROM hub.core_pull WHERE number = %s", NUMBER)[0][0]
    )


def test_a_push_an_earlier_hub_handled_ends_a_release(checkpoints: Checkpoints, acts: Acts) -> None:
    """A hub that knows no generation writes the head alone (plain SQL, no other row): the database raises the number in
    that write, so its push ends the release as well, also when the head comes back. Red on the old state, which counted
    the rows of the change feed."""
    changing(checkpoints, ONLY)
    assert release(acts)[0] == 200
    facts = "UPDATE hub.core_pull_facts SET head_sha = %s WHERE number = %s"
    for moves, head in enumerate((NEW_HEAD, HEAD), start=1):
        set_pull(checkpoints, NUMBER, head_sha=head)
        acts.desk.execute(facts, head, NUMBER)
        assert generation(checkpoints) == moves
        assert (held(checkpoints, head), core(checkpoints)) == ("rules_release", False)
    # the same head written again, and a write of anything else, is no push
    assert release(acts)[0] == 200
    set_pull(checkpoints, NUMBER, head_sha=HEAD, title="Another invented change")
    assert generation(checkpoints) == 2
    assert (held(checkpoints), core(checkpoints)) == (None, True)


def test_a_release_reads_nothing_that_grows_with_the_pushes(checkpoints: Checkpoints, acts: Acts) -> None:
    """The release and both reads of it compare the generation by key and never touch the change feed, which keeps every
    push for ever. Red on the old state: each of them counted the feed's rows of the head."""
    changing(checkpoints, ONLY)
    statements = (rulesrelease.CORE, rulesrelease._HELD, rules._PULL)
    assert [name for name in statements if "core_pull_change" in name or "count(" in name.lower()] == []
    assert all("head_generation" in name for name in statements)
    assert release(acts)[0] == 200
    acts.desk.execute(
        "INSERT INTO hub.core_pull_change (id, org_id, repo_id, number, at, kind, from_value, to_value, cause)"
        " SELECT gen_random_uuid(), org_id, repo_id, number, now(), 'head', head_sha, head_sha, 'read'"
        " FROM hub.core_pull CROSS JOIN generate_series(1, 50) WHERE number = %s",
        NUMBER,
    )
    assert (held(checkpoints), core(checkpoints)) == (None, True)


def moved(checkpoints: Checkpoints, base: str) -> None:
    """The pull request goes to another base, and the facts are built for it."""
    set_pull(checkpoints, NUMBER, base=base)
    checkpoints.outbox.desk.execute("UPDATE hub.core_pull_facts SET base_ref = %s WHERE number = %s", base, NUMBER)


def test_a_release_counts_for_its_base_alone(checkpoints: Checkpoints, acts: Acts) -> None:
    """Red on the old state: a pull request moved to another base kept its release."""
    changing(checkpoints, ONLY)
    assert release(acts)[0] == 200
    moved(checkpoints, "release/next")
    assert (held(checkpoints, base="release/next"), core(checkpoints)) == ("rules_release", False)
    assert release(acts)[0] == 200
    assert (held(checkpoints, base="release/next"), core(checkpoints)) == (None, True)
    moved(checkpoints, "develop")  # the head and the base of the first release again: the same content
    assert (held(checkpoints), core(checkpoints)) == (None, True)


def test_a_release_an_earlier_hub_stored_is_given_again(checkpoints: Checkpoints, acts: Acts) -> None:
    """It says nothing of its base and of the pushes before it, so it counts for nothing until the person gives it once
    more."""
    changing(checkpoints, ONLY)
    now = acts.hub.clock()
    acts.desk.execute(
        "INSERT INTO hub.rules_release (id, org_id, repo_id, number, head_sha, person_id, account_id, role_read_at,"
        " released_at) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)",
        *(str(uuid7()), acts.desk.org, repo_id(checkpoints), NUMBER, HEAD, acts.writer.id, ACCOUNT, now, now),
    )
    assert (held(checkpoints), core(checkpoints)) == ("rules_release", False)
    assert release(acts)[0] == 200
    assert (held(checkpoints), core(checkpoints)) == (None, True)
    assert len(acts.desk.rows(ROWS)) == 1


def test_every_new_head_needs_a_new_release(checkpoints: Checkpoints, acts: Acts) -> None:
    """Also one that only takes the base in: the hub cannot tell the content of a resolved conflict from the rules."""
    changing(checkpoints, ONLY)
    assert (held(checkpoints), core(checkpoints)) == ("rules_release", False)
    assert release(acts)[0] == 200
    assert (held(checkpoints), core(checkpoints)) == (None, True)
    set_pull(checkpoints, NUMBER, head_sha=NEW_HEAD)
    acts.desk.execute("UPDATE hub.core_pull_facts SET head_sha = %s WHERE number = %s", NEW_HEAD, NUMBER)
    assert (held(checkpoints, NEW_HEAD), core(checkpoints)) == ("rules_release", False)
    assert release(acts, head=NEW_HEAD)[0] == 200
    assert (held(checkpoints, NEW_HEAD), core(checkpoints)) == (None, True)
    assert len(acts.desk.rows(ROWS)) == 2  # E-66: the earlier release stays


def test_a_release_ends_with_the_right_it_rests_on(checkpoints: Checkpoints, acts: Acts) -> None:
    changing(checkpoints, ONLY)
    assert release(acts)[0] == 200
    right(checkpoints, "write", name=NAME)
    assert (held(checkpoints), core(checkpoints)) == ("rules_release", False)
    right(checkpoints, "admin", name=NAME)
    assert (held(checkpoints), core(checkpoints)) == (None, True)
    # a right nobody read any more: the executor judges its age itself, the deciding statement by the job's mark
    acts.hub.clock.advance(rights.MAX_AGE.total_seconds() + 1)
    assert held(checkpoints) == "rules_release"
    acts.desk.execute("UPDATE hub.github_right SET expired_at = now()")
    assert core(checkpoints) is False


# ------------------------------------------------------------------ an admin of the organization on the platform


LOST = {
    "no admin any more": "UPDATE hub.org_member SET role = 'member' WHERE org_id = %s AND principal_id = %s",
    "no member any more": "UPDATE hub.org_member SET removed_seq = 1000000 WHERE org_id = %s AND principal_id = %s",
}
"""How the person loses the role in the organization."""


def lose(checkpoints: Checkpoints, how: str) -> None:
    checkpoints.outbox.desk.execute(LOST[how], checkpoints.outbox.desk.org, checkpoints.scene.admin.id)


def test_an_admin_of_the_organization_releases_without_a_github_account(checkpoints: Checkpoints) -> None:
    """ADR-4767, addendum: in the browser, and once more through their agent, which answers the kept release."""
    acts, admin = Acts(checkpoints), checkpoints.scene.admin
    changing(checkpoints, ONLY)
    reached(checkpoints, NAME)
    status, body = release(acts, client=admin.browser)
    assert status == 200, body
    assert acts.desk.rows(ROWS) == [(NUMBER, HEAD, admin.id, None, None, None)]
    [row] = audit_rows(acts.desk, "pr.rules_release")
    assert (row[3]["basis"], row[3]["role"], row[3]["role_read_at"]) == ("org_admin", "admin", None)
    assert (held(checkpoints), core(checkpoints)) == (None, True)
    acts.hub.clock.advance(5)
    for client in (admin.browser, local_client(checkpoints, admin.id), hosted_client(checkpoints, admin.id)):
        assert release(acts, client=client) == (200, body)
    assert len(acts.desk.rows(ROWS)) == len(audit_rows(acts.desk, "pr.rules_release")) == 1


def test_a_session_of_an_admin_of_the_organization_releases_nothing(checkpoints: Checkpoints) -> None:
    acts = Acts(checkpoints)
    changing(checkpoints, ONLY)
    reached(checkpoints, NAME)
    status, body = release(acts, client=session_client(checkpoints, checkpoints.scene.admin.id))
    assert (status, body["error"]) == (403, "mode_needs_instruction")
    assert acts.desk.rows(ROWS) == []


def test_a_member_of_the_organization_releases_only_with_the_right_at_github(checkpoints: Checkpoints) -> None:
    acts = Acts(checkpoints, role=None)
    changing(checkpoints, ONLY)
    reached(checkpoints, NAME)
    assert reason(release(acts)) == (409, "conflict", rights.UNNAMED)
    named(checkpoints, acts.writer.id, confirmed=True)
    right(checkpoints, "write", name=NAME)
    assert reason(release(acts)) == (409, "conflict", rights.MISSING)
    assert acts.desk.rows(ROWS) == []
    right(checkpoints, "admin", name=NAME)
    assert release(acts)[0] == 200
    assert [row[3] for row in acts.desk.rows(ROWS)] == [ACCOUNT]


def test_an_admin_of_an_organization_that_only_lists_the_repository_releases_nothing(checkpoints: Checkpoints) -> None:
    """The scene's installation reaches the repository. Another organization lists it too, and its admin, who is no
    member of the scene's, names their own organization."""
    acts, other, admin = Acts(checkpoints), new_id(), checkpoints.scene.stranger
    changing(checkpoints, ONLY)
    reached(checkpoints, NAME)
    acts.desk.execute(
        "INSERT INTO hub.org_member (org_id, principal_id, kind, role, joined_seq) VALUES (%s, %s, 'user', 'admin', 1)",
        other,
        admin.id,
    )
    pull(checkpoints, NUMBER, org=other)
    acts.desk.execute(
        "INSERT INTO hub.core_pull_facts (repo_id, number, org_id, head_sha, base_ref, facts, checks_read, built_at,"
        " source_read_at) SELECT %s, number, %s, head_sha, base_ref, facts, true, built_at, source_read_at"
        " FROM hub.core_pull_facts WHERE number = %s",
        repo_id(checkpoints, other),
        other,
        NUMBER,
    )
    foreign = f"/v1/orgs/{other}/pulls/DFXswiss/agent/{NUMBER}/rules-release"
    assert reason(error(admin.browser.post(foreign, json={"head_sha": HEAD}))) == (409, "conflict", rights.UNNAMED)
    # a reach of other repositories proves nothing about this one
    reached(checkpoints, "dfxswiss/services", org=other)
    assert reason(error(admin.browser.post(foreign, json={"head_sha": HEAD}))) == (409, "conflict", rights.UNNAMED)
    # and the scene's organization is not theirs
    assert release(acts, client=admin.browser)[0] in (403, 404)
    assert acts.desk.rows(ROWS) == []


def test_the_reach_of_the_installation_decides_whose_repository_it_is(checkpoints: Checkpoints) -> None:
    acts, admin = Acts(checkpoints), checkpoints.scene.admin
    changing(checkpoints, ONLY)
    assert reason(release(acts, client=admin.browser)) == (409, "conflict", rights.UNNAMED)
    reached(checkpoints, "dfxswiss/services")
    assert reason(release(acts, client=admin.browser)) == (409, "conflict", rights.UNNAMED)
    reached(checkpoints, NAME)
    assert release(acts, client=admin.browser)[0] == 200
    reached(checkpoints)
    assert (held(checkpoints), core(checkpoints)) == ("rules_release", False)


@pytest.mark.parametrize("how", LOST)
def test_a_release_ends_with_the_role_in_the_organization(checkpoints: Checkpoints, how: str) -> None:
    acts, admin = Acts(checkpoints), checkpoints.scene.admin
    changing(checkpoints, ONLY)
    reached(checkpoints, NAME)
    assert release(acts, client=admin.browser)[0] == 200
    lose(checkpoints, how)
    assert (held(checkpoints), core(checkpoints)) == ("rules_release", False)


def test_a_release_of_the_organization_counts_for_its_head_alone(checkpoints: Checkpoints) -> None:
    acts, admin = Acts(checkpoints), checkpoints.scene.admin
    changing(checkpoints, ONLY)
    reached(checkpoints, NAME)
    assert release(acts, client=admin.browser)[0] == 200
    set_pull(checkpoints, NUMBER, head_sha=NEW_HEAD)
    acts.desk.execute("UPDATE hub.core_pull_facts SET head_sha = %s WHERE number = %s", NEW_HEAD, NUMBER)
    assert (held(checkpoints, NEW_HEAD), core(checkpoints)) == ("rules_release", False)
    acts.desk.execute("UPDATE hub.core_pull_facts SET facts = facts || jsonb_build_object('rules_files', 'mixed')")
    assert reason(release(acts, head=NEW_HEAD, client=admin.browser)) == (409, "conflict", "rules_mixed")


def test_a_push_or_another_base_ends_a_release_of_the_organization(checkpoints: Checkpoints) -> None:
    """A release without an account has its scope as well: it ends with every push, also when the head comes back, and
    with another base; given again it counts, and its repetition answers the kept one."""
    acts, admin = Acts(checkpoints), checkpoints.scene.admin
    changing(checkpoints, ONLY)
    reached(checkpoints, NAME)
    assert release(acts, client=admin.browser)[0] == 200
    for head in (NEW_HEAD, HEAD):
        pushed(checkpoints, head)
        assert (held(checkpoints, head), core(checkpoints)) == ("rules_release", False)
    acts.hub.clock.advance(5)
    status, body = release(acts, client=admin.browser)
    assert status == 200, body
    assert (held(checkpoints), core(checkpoints)) == (None, True)
    acts.hub.clock.advance(5)
    assert release(acts, client=admin.browser) == (200, body)
    moved(checkpoints, "release/next")
    assert (held(checkpoints, base="release/next"), core(checkpoints)) == ("rules_release", False)
    assert release(acts, client=admin.browser)[0] == 200
    assert (held(checkpoints, base="release/next"), core(checkpoints)) == (None, True)
    assert acts.desk.rows(ROWS) == [(NUMBER, HEAD, admin.id, None, None, None)]
    assert len(audit_rows(acts.desk, "pr.rules_release")) == 3
    scopes = "SELECT base, head_generation FROM hub.rules_release_scope ORDER BY released_at, base DESC"
    assert acts.desk.rows(scopes) == [("develop", 0), ("develop", 2), ("release/next", 2)]


def test_the_release_of_an_admin_of_the_organization_leads_to_the_merge(checkpoints: Checkpoints) -> None:
    acts, admin = Acts(checkpoints), checkpoints.scene.admin
    reached(checkpoints, NAME)
    engine, ident = ordered(checkpoints, ONLY)
    assert release(acts, client=admin.browser)[0] == 200
    writer = Sending()
    run(checkpoints, engine, writer)
    assert (state(checkpoints, ident)[:2], writer.sent) == (("merged", None), [ident])


@pytest.mark.parametrize("how", LOST)
def test_the_role_lost_while_the_writer_fetches_its_token_sends_nothing(checkpoints: Checkpoints, how: str) -> None:
    acts, admin = Acts(checkpoints), checkpoints.scene.admin
    reached(checkpoints, NAME)
    engine, ident = ordered(checkpoints, ONLY)
    assert release(acts, client=admin.browser)[0] == 200
    writer = Sending(during=lambda: lose(checkpoints, how))
    run(checkpoints, engine, writer)
    assert (len(writer.calls), writer.sent) == (1, [])
    assert refused(checkpoints, ident) == ("refused", "assessment_failed", ["rules_release"])


def test_a_release_gone_while_the_writer_fetches_its_token_sends_nothing(checkpoints: Checkpoints, acts: Acts) -> None:
    """The writer asks once more right before every send (`executor._proof`)."""
    engine, ident = ordered(checkpoints, ONLY)
    assert release(acts)[0] == 200
    writer = Sending(during=lambda: right(checkpoints, "write", name=NAME))
    run(checkpoints, engine, writer)
    assert (len(writer.calls), writer.sent) == (1, [])
    assert refused(checkpoints, ident) == ("refused", "assessment_failed", ["rules_release"])


def test_a_release_gone_takes_the_request_out_of_the_merge_queue(checkpoints: Checkpoints, acts: Acts) -> None:
    engine, ident = ordered(checkpoints, ONLY)
    assert release(acts)[0] == 200
    writer = Writer(answer="enqueued")
    run(checkpoints, engine, writer)
    assert state(checkpoints, ident)[:2] == ("queued", executor.ENQUEUED)
    right(checkpoints, "write", name=NAME)
    checkpoints.outbox.hub.clock.advance(executor.RECHECK_SECONDS + 1)
    run(checkpoints, engine, writer)
    assert writer.dequeued == [ident]
    assert refused(checkpoints, ident) == ("refused", "assessment_failed", ["rules_release"])


@pytest.mark.parametrize("files", ["mixed", "only", None])
def test_a_release_of_the_automation_is_not_held(checkpoints: Checkpoints, files: str | None) -> None:
    """It carries what was merged under these rules. One a person opened on the same pair, or whose facts do not say who
    opened it, is held like every other (red on the old state)."""
    release_head = {"rules_files": files, "head_release": True, "fork": False}
    changing(checkpoints, release_head | {"release_automation": True})
    assert held(checkpoints) is None
    expected = {"only": "rules_release", "mixed": "rules_mixed", None: "files_unread"}
    for facts in (release_head | {"release_automation": False}, release_head):
        checkpoints.outbox.desk.execute("UPDATE hub.core_pull_facts SET facts = %s", Jsonb(facts))
        assert held(checkpoints) == expected[files]
