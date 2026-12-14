"""The sealed kinds of milestones are taken by their own routes only (ADR-1049 sections 2 and 5; Review 1 run 2).

The kind matrix lets any member of the organization sign a `milestone.profile` in the org scope (`org_member`), and the
newest verified event of a `ref` wins: a generic way into `hub.event` would let a plain member overwrite the title and
goal of a milestone of the organization. `append_events` refuses the kinds of `ROUTED_KINDS` as `kind_not_allowed` for
every caller but the milestone service (`routed=True`): `POST /v1/events`, the events beside an org log batch
(`POST /v1/orgs/{org}/log`, here with a harmless `trust` entry of the member for itself), a device outbox push and
every area."""

from __future__ import annotations

from typing import Any

import pytest

from agent_hub.errors import HubError
from agent_hub.events.store import ROUTED_KINDS, append_events
from tests.platform.hub.conftest import CURRENT_RUNNER_FEATURES
from tests.platform.hub.events.support import Json
from tests.platform.hub.milestones.support import Board
from tests.platform.hub.orgs.support import new_id

KINDS = ("milestone.item", "milestone.profile")
"""Named here, not taken from `ROUTED_KINDS`: a kind dropped from the constant must fail its case."""


def test_the_routed_kinds_are_the_two_sealed_kinds_of_milestones() -> None:
    assert frozenset(KINDS) == ROUTED_KINDS


def _stored(board: Board, ref: str) -> int:
    (count,) = board.rows("SELECT count(*) FROM hub.event WHERE ref = %s", ref)
    return int(count[0])


@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize("scope", ["org", "wg"])
def test_a_member_stores_no_milestone_text_beside_an_org_log_batch(board: Board, kind: str, scope: str) -> None:
    scene = board.scene
    if scope == "org":
        milestone = board.created(day="2027-06-01")
    else:
        milestone = board.created(scene.writer, wg=board.wg, day="2027-06-01", responsible=scene.writer)
    ref = milestone if kind == "milestone.profile" else new_id()
    event = board.event(scene.writer, kind, ref, wg=None if scope == "org" else board.wg)
    # the devices of the organization verify `trust` (as a runner of this release announces), so the entry is taken
    board.execute("UPDATE hub.device SET features = %s", CURRENT_RUNNER_FEATURES)
    scene.draft.add("trust", scene.writer, subject=scene.writer.id)
    stored_before = _stored(board, ref)
    response = scene.draft.post(scene.writer, events=[event])
    assert (response.status_code, response.json().get("error")) == (400, "kind_not_allowed"), response.text
    assert _stored(board, ref) == stored_before
    # the same batch without the event is taken: the refusal is the kind's, not the entry's
    assert scene.draft.post(scene.writer).status_code == 200


@pytest.mark.parametrize("kind", KINDS)
def test_append_events_takes_the_kinds_only_from_their_route(board: Board, kind: str) -> None:
    scene = board.scene
    ref = new_id()
    event: Json = board.event(scene.admin, kind, ref)
    hub: Any = board.hub
    with hub.pool.connection() as connection, connection.transaction(), pytest.raises(HubError) as refused:
        append_events(connection, [event], scene.admin.id, now=hub.clock(), root_key=hub.config.platform_root_key)
    assert refused.value.code == "kind_not_allowed"
    assert _stored(board, ref) == 0


def test_the_milestone_routes_still_store_their_texts(board: Board) -> None:
    scene = board.scene
    milestone = board.created()
    item = board.item(scene.writer, milestone)
    assert _stored(board, milestone) == 1
    assert _stored(board, item) == 1
