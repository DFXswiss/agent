"""U-HUB-merging (the owner's clarification of 2026-12-19): access to a repository is a decision of the organization,
never of a list in the code. The same code admits a merge request and the hub's own automatic paths for any
repository the hub keeps for the requesting organization, listed and coordinated, whatever its name (deriving that
set from the organization's installation is later work, ADR-1660 section 1), and refuses one of another
organization, one the hub reads only for the overview and an unknown one - also when two organizations keep a
repository of the same name. Allowed and denied fixtures run end to end through the queue, the executor and a fake
writer; nothing reaches GitHub."""

from __future__ import annotations

from typing import Any
from uuid import UUID

import pytest

from agent_hub.crypto.ids import uuid7
from agent_hub.errors import HubError
from agent_hub.merging import executor, policy, requests
from tests.platform.hub.contexts.support import Checkpoints
from tests.platform.hub.merging.support import (
    HEAD,
    Engine,
    Writer,
    ask,
    grant,
    pull,
    repo_id,
)

OWN = "another-owner/tool"
"""A repository outside every former list: only the organization's scope admits it."""


@pytest.fixture(autouse=True)
def seams() -> Any:
    yield
    policy.configure()


def _other_org(checkpoints: Checkpoints) -> str:
    """Another organization's ID: the hub keeps core repositories per organization (`hub.core_repo.org_id`)."""
    return str(uuid7())


def _requests(checkpoints: Checkpoints) -> list[tuple[Any, ...]]:
    return checkpoints.outbox.desk.rows("SELECT repo, state, merge_sha FROM hub.merge_request ORDER BY created_at")


def _run(checkpoints: Checkpoints, writer: Writer) -> int:
    hub = checkpoints.outbox.hub
    return executor.run_pass(hub.pool, hub.clock, assessor=policy.current(), writer=writer)


def test_a_repository_of_the_organizations_scope_merges_whatever_its_name(checkpoints: Checkpoints) -> None:
    writer, engine = Writer(), Engine()
    policy.configure(assessor=engine)  # the request is pinned to the assessor's policy version
    pull(checkpoints, 31, name=OWN)
    status, made = grant(checkpoints, checkpoints.scene.writer.id, repo=OWN)
    assert status == 200, made
    status, made = ask(checkpoints, checkpoints.scene.writer, 31, repo=OWN)
    assert status == 200, made
    assert _run(checkpoints, writer) == 1
    assert [call[1:] for call in writer.calls] == [(HEAD, "squash")]
    assert _requests(checkpoints) == [(OWN, "merged", "c" * 40)]


def test_another_organizations_repository_is_refused_everywhere(checkpoints: Checkpoints) -> None:
    other = _other_org(checkpoints)
    pull(checkpoints, 32, org=other, name="other-owner/private")
    # a grant is a person's permission, never a repository's admission: the request checks the organization's scope
    status, made = grant(checkpoints, checkpoints.scene.writer.id, repo="other-owner/private")
    assert status == 200, made
    status, made = ask(checkpoints, checkpoints.scene.writer, 32, repo="other-owner/private")
    assert (status, made["error"]) == (404, "not_found"), made  # never a hint that it exists elsewhere
    with checkpoints.outbox.hub.pool.connection() as connection, pytest.raises(HubError) as refused:
        requests.enqueue_automatic(
            connection,
            UUID(str(checkpoints.outbox.desk.wg)),
            origin="auto_merge",
            repo="other-owner/private",
            number=32,
            base="develop",
            head_sha=HEAD,
            key="auto-cross-org-1",
            now=checkpoints.outbox.hub.clock(),
        )
    assert refused.value.code == "not_found"
    assert _requests(checkpoints) == []


def test_the_same_name_in_two_organizations_reaches_only_the_requesting_ones(checkpoints: Checkpoints) -> None:
    """Both organizations keep `dfxswiss/agent`; the scene's request pins the scene's organization and repository, and
    the executor merges only that request."""
    other = _other_org(checkpoints)
    repo_id(checkpoints, other, "dfxswiss/agent")
    pull(checkpoints, 33)
    status, made = grant(checkpoints, checkpoints.scene.writer.id)
    assert status == 200, made
    status, made = ask(checkpoints, checkpoints.scene.writer, 33)
    assert status == 200, made
    [(org,)] = checkpoints.outbox.desk.rows("SELECT org_id::text FROM hub.merge_request")
    assert org == str(checkpoints.outbox.desk.org)
    assert org != other
    # a pull request that only the other organization's `dfxswiss/agent` has is not found for the scene
    pull(checkpoints, 35, org=other)
    status, made = ask(checkpoints, checkpoints.scene.writer, 35)
    assert (status, made["error"]) == (404, "not_found"), made


def test_a_repository_read_only_for_the_overview_or_unknown_is_refused(checkpoints: Checkpoints) -> None:
    pull(checkpoints, 34, name="overview-only/repo")
    checkpoints.outbox.desk.execute(
        "UPDATE hub.core_repo SET coordinated = false WHERE full_name = 'overview-only/repo'"
    )
    for repo in ("overview-only/repo", "unknown-owner/unknown"):
        status, made = grant(checkpoints, checkpoints.scene.writer.id, repo=repo)
        assert status == 200, (repo, made)
        status, made = ask(checkpoints, checkpoints.scene.writer, 34, repo=repo)
        assert (status, made["error"]) == (404, "not_found"), (repo, made)
    assert _requests(checkpoints) == []


def test_the_schema_refuses_only_a_malformed_name(checkpoints: Checkpoints) -> None:
    desk = checkpoints.outbox.desk
    rows = desk.rows(
        "SELECT pg_get_constraintdef(oid) FROM pg_constraint WHERE conname IN"
        " ('merge_request_repo_check', 'merge_grant_repo_check') ORDER BY conname"
    )
    assert len(rows) == 2
    for (definition,) in rows:
        assert "dfxswiss" not in definition  # a form, never a list of repositories or tenants
