"""U-HUB-release (ADR-1821 section 5): no path but the second release approval inserts a merge request into `main` of
`dfxswiss/agent`: the ordinary route, the automatic enqueue and the one insert every path calls
(`merging.requests._insert`, also for the origins of a merge order, the coordinator or any later path) refuse it, and
the origin `release` names no other target."""

from __future__ import annotations

from uuid import UUID

import pytest

from agent_hub.errors import HubError
from agent_hub.merging import requests
from tests.platform.hub.contexts.support import Checkpoints
from tests.platform.hub.merging.support import ask, grant
from tests.platform.hub.release.support import HEAD, NUMBER, release_pull

REFUSED = {"reason": "release_approval_required"}


def _count(checkpoints: Checkpoints) -> int:
    return int(checkpoints.outbox.desk.rows("SELECT count(*) FROM hub.merge_request")[0][0])


def test_the_ordinary_route_refuses_main_whatever_grant(checkpoints: Checkpoints) -> None:
    writer = checkpoints.scene.writer
    release_pull(checkpoints)
    assert ask(checkpoints, writer, NUMBER, base="main", head_sha=HEAD) == (
        403,
        {"error": "forbidden", "detail": REFUSED},
    )
    assert grant(checkpoints, writer.id, base="main", release=True)[0] == 200
    assert ask(checkpoints, writer, NUMBER, base="Main", head_sha=HEAD)[1]["detail"] == REFUSED
    assert _count(checkpoints) == 0


@pytest.mark.parametrize("origin", sorted(requests.AUTOMATIC))
def test_the_automatic_enqueue_refuses_main(checkpoints: Checkpoints, origin: str) -> None:
    release_pull(checkpoints)
    hub = checkpoints.outbox.hub
    with hub.pool.connection() as connection, pytest.raises(HubError) as refused:
        requests.enqueue_automatic(
            connection,
            UUID(str(checkpoints.scene.wg)),
            origin=origin,
            repo="DFXswiss/agent",
            number=NUMBER,
            base="main",
            head_sha=HEAD,
            key=f"auto-{origin}-key",
            now=hub.clock(),
        )
    assert refused.value.status in (400, 403)
    assert _count(checkpoints) == 0


@pytest.mark.parametrize(
    ("origin", "base", "expected"),
    [
        ("api", "main", ("forbidden", REFUSED)),
        ("auto_merge", "main", ("forbidden", REFUSED)),
        ("merge_order", "MAIN", ("forbidden", REFUSED)),
        ("coordinator", "main", ("forbidden", REFUSED)),
        ("on_demand", "main", ("forbidden", REFUSED)),  # any later path, whatever its origin
        ("release", "develop", ("request_invalid", {"pointers": ["/base"]})),
    ],
)
def test_the_one_insert_refuses_every_origin_but_release(
    checkpoints: Checkpoints, origin: str, base: str, expected: tuple[str, object]
) -> None:
    desk, hub = checkpoints.outbox.desk, checkpoints.outbox.hub
    with hub.pool.connection() as connection, pytest.raises(HubError) as refused:
        requests._insert(
            connection,
            org=UUID(str(desk.org)),
            wg=UUID(str(desk.wg)),
            repo="dfxswiss/agent",
            number=NUMBER,
            base=base,
            head=HEAD,
            actor=None,
            origin=origin,
            grant=None,
            order=None,
            key=f"direct-{origin}-key",
            now=hub.clock(),
        )
    assert (refused.value.code, refused.value.detail) == expected
    assert _count(checkpoints) == 0
