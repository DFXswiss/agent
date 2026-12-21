"""U-HUB-release (ADR-1821 section 5 with ADR-1822): the agent route of `pr merge` ("merge now", `POST
/v1/workgroups/{wg}/merge-requests` from a person's browser, local agent or hosted orchestrator) never bypasses the two
release approvals into `main` of `dfxswiss/agent`.

Whatever the approvals of the release request are - none, one, one that went stale, or two whose order is replayed -
and whatever release grant the person holds, the route answers `403 forbidden` with the reason
`release_approval_required` and queues nothing of its own, also to a session, which asks as its person (ADR-1905). The
unrelated cases of the route stay as they were: `develop` and `staging` of `dfxswiss/agent` and `main` of another
repository of the mandate are queued under their grants.

Red on a state where the route took a release grant of `main` as enough: every case below queued a request with the
origin `api`."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import pytest

from agent_hub.crypto.ids import uuid7
from tests.platform.hub.contexts.support import Checkpoints
from tests.platform.hub.merging.support import ask, grant, hosted_client, local_client, pull, repo_id, session_client
from tests.platform.hub.release.support import (
    BASE,
    HEAD,
    NUMBER,
    Device,
    approve,
    configure_mailbox,
    enroll,
    facts,
    release_pull,
    release_text,
    scene_release,
)

REFUSED = (403, {"error": "forbidden", "detail": {"reason": "release_approval_required"}})
"""The one answer of the agent route into `main` of `dfxswiss/agent` (`agent_hub.release.text.refuse_unapproved`)."""


def _requests(checkpoints: Checkpoints) -> list[tuple[Any, ...]]:
    return checkpoints.outbox.desk.rows(
        "SELECT origin, repo, number, base, state FROM hub.merge_request ORDER BY created_at"
    )


def _link(checkpoints: Checkpoints, number: int, name: str = "dfxswiss/agent") -> None:
    """Link pull request `number` of `name` to a task of the scene's workgroup, as `pr merge` finds it: the route's
    only reason to refuse is then the release rule."""
    desk = checkpoints.outbox.desk
    task, _session = checkpoints.outbox.session()
    desk.execute(
        "INSERT INTO hub.core_pull_task (id, org_id, repo_id, number, task_id, source, at)"
        " VALUES (%s, %s, %s, %s, %s, 'title', now())",
        uuid7(),
        desk.org,
        repo_id(checkpoints, name=name),
        number,
        task,
    )


def _ready(checkpoints: Checkpoints) -> tuple[Any, Device, str]:
    """The open release pull request with current facts, linked to a task, the writer with a live release grant of
    `main`, a trusted deploy target and a release text."""
    scene_release(checkpoints)
    _link(checkpoints, NUMBER)
    writer = checkpoints.scene.writer
    status, made = grant(checkpoints, writer.id, base="main", release=True)
    assert status == 200, made
    _mailbox, device = configure_mailbox(checkpoints)
    return writer, device, release_text(checkpoints.outbox.hub.clock())


def _clients(checkpoints: Checkpoints, writer: Any) -> list[Any]:
    """Every caller of the route that is no session: the person's browser, local agent and hosted orchestrator."""
    return [writer, local_client(checkpoints, writer.id), hosted_client(checkpoints, writer.id)]


def _refused_everywhere(
    checkpoints: Checkpoints, clients: list[Any], session: Any, *, head: str = HEAD, key: str | None = None
) -> None:
    for client in clients:
        for base, repo in (("main", "DFXswiss/agent"), ("MAIN", "dfxswiss/AGENT")):
            answer = ask(checkpoints, client, NUMBER, key=key, base=base, head_sha=head, repo=repo)
            assert answer == REFUSED, (client, base, repo)
    # ADR-1905: a session asks as its person, and the release rule refuses it alike
    assert ask(checkpoints, session, NUMBER, base="main", head_sha=head) == REFUSED


def _callers(checkpoints: Checkpoints, writer: Any) -> tuple[list[Any], Any]:
    """The callers that are no session, and one session of the writer."""
    return _clients(checkpoints, writer), session_client(checkpoints, writer.id)


def _none(checkpoints: Checkpoints, writer: Any, device: Device, release: str) -> None:
    """No approval at all."""


def _one(checkpoints: Checkpoints, writer: Any, device: Device, release: str) -> None:
    """One approval: the request is open with the count 1."""
    status, body = approve(checkpoints, writer, device, enroll(checkpoints, writer.id), release)
    assert (status, body["count"], body["state"]) == (200, 1, "open"), body


def _stale(checkpoints: Checkpoints, writer: Any, device: Device, release: str) -> None:
    """One approval, then `main` moved under the release (the facts job read another base)."""
    _one(checkpoints, writer, device, release)
    facts(checkpoints, main="1" * 40)


def _stale_head(checkpoints: Checkpoints, writer: Any, device: Device, release: str) -> None:
    """One approval, then the release pull request's head moved."""
    _one(checkpoints, writer, device, release)
    release_pull(checkpoints, head="2" * 40)
    facts(checkpoints, head="2" * 40, parents=(BASE, "2" * 40))


APPROVALS: dict[str, Callable[[Checkpoints, Any, Device, str], None]] = {
    "zero": _none,
    "one": _one,
    "stale_base": _stale,
    "stale_head": _stale_head,
}


@pytest.mark.parametrize("approvals", sorted(APPROVALS))
def test_the_agent_route_never_merges_into_main_without_two_approvals(checkpoints: Checkpoints, approvals: str) -> None:
    writer, device, release = _ready(checkpoints)
    APPROVALS[approvals](checkpoints, writer, device, release)
    clients, session = _callers(checkpoints, writer)
    _refused_everywhere(checkpoints, clients, session)
    _refused_everywhere(checkpoints, clients, session, head="2" * 40)  # also at a head named after a move
    assert _requests(checkpoints) == []


def test_a_replayed_order_never_gives_the_agent_route_a_merge_into_main(checkpoints: Checkpoints) -> None:
    """Two approvals ordered the one merge request (origin `release`); a replay of either approval answers that one
    request again, and the agent route - also with the ordered request's own idempotency key - adds none."""
    writer, device, release = _ready(checkpoints)
    first, second = enroll(checkpoints, writer.id), enroll(checkpoints, writer.id)
    seq, signed = device.propose(release)
    one, two = first.approve(release), second.approve(release)
    assert approve(checkpoints, writer, device, first, release, seq=seq, proposal_sig=signed, signature=one)[0] == 200
    status, ordered = approve(checkpoints, writer, device, second, release, seq=seq, proposal_sig=signed, signature=two)
    assert (status, ordered["state"], ordered["count"]) == (200, "ordered", 2)
    expected = [("release", "dfxswiss/agent", NUMBER, "main", "queued")]
    assert _requests(checkpoints) == expected
    [(key,)] = checkpoints.outbox.desk.rows("SELECT idempotency_key FROM hub.merge_request")
    for key_of, signature in ((first, one), (second, two)):
        replayed = approve(
            checkpoints, writer, device, key_of, release, seq=seq, proposal_sig=signed, signature=signature
        )
        assert replayed[0] == 200, replayed
    assert _requests(checkpoints) == expected
    clients, session = _callers(checkpoints, writer)
    _refused_everywhere(checkpoints, clients, session)
    _refused_everywhere(checkpoints, clients, session, key=str(key))
    # the ordered request ended (merged or refused): a new ask of the agent route is still no merge
    checkpoints.outbox.desk.execute("UPDATE hub.merge_request SET state = 'cancelled', ended_at = now()")
    _refused_everywhere(checkpoints, clients, session)
    _refused_everywhere(checkpoints, clients, session, key=str(key))
    assert _requests(checkpoints) == [("release", "dfxswiss/agent", NUMBER, "main", "cancelled")]


def test_the_unrelated_cases_of_the_agent_route_stay_queued(checkpoints: Checkpoints) -> None:
    """`develop` and `staging` of `dfxswiss/agent` and `main` of another repository of the mandate: the route queues
    them under their grants as before, for the person and their agents alike."""
    writer = checkpoints.scene.writer
    _ready(checkpoints)
    assert grant(checkpoints, writer.id)[0] == 200
    assert grant(checkpoints, writer.id, base="staging", release=True)[0] == 200
    assert grant(checkpoints, writer.id, base="main", release=True, repo="DFXswiss/app")[0] == 200
    cases: list[tuple[Any, int, dict[str, str]]] = []
    for offset, client in enumerate(_clients(checkpoints, writer)):
        develop, staging, other = 2100 + offset, 2200 + offset, 2300 + offset
        pull(checkpoints, develop)
        pull(checkpoints, staging, base="staging")
        _app_pull(checkpoints, other)
        cases += [
            (client, develop, {}),
            (client, staging, {"base": "staging"}),
            (client, other, {"base": "main", "repo": "DFXswiss/app"}),
        ]
    for client, number, extra in cases:
        status, body = ask(checkpoints, client, number, **extra)
        assert (status, body.get("state"), body.get("origin")) == (200, "queued", "api"), (number, body)
    assert len(_requests(checkpoints)) == len(cases)
    assert ask(checkpoints, writer, NUMBER, base="main", head_sha=HEAD) == REFUSED


def _app_pull(checkpoints: Checkpoints, number: int) -> None:
    """Pull request `number` of `dfxswiss/app`, open into `main` at the default head, linked to a task."""
    desk = checkpoints.outbox.desk
    desk.execute(
        "INSERT INTO hub.core_pull (id, org_id, repo_id, number, title, author, draft, state, base, head, head_sha,"
        " created_at, updated_at, class, counted, merge_ready, release, read_at, written_by) VALUES (%s, %s, %s, %s,"
        " 'Invented release', 'dev-one', false, 'open', 'main', 'staging', %s, now(), now(), 'waiting', true, false,"
        " false, now(), 'reconcile')",
        uuid7(),
        desk.org,
        repo_id(checkpoints, name="dfxswiss/app"),
        number,
        "b" * 40,
    )
    _link(checkpoints, number, "dfxswiss/app")
