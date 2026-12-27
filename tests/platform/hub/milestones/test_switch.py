"""The feature switch `milestones` (ADR-1049 section 10, the pattern of ADR-906 section 11), in both positions the test
hub sets itself (`tests/platform/feature_switches.py`, `switched_off`): while it is off the routes do not exist, the
sealed kinds are no kinds of the hub and the job does nothing; the stored rows stay."""

from __future__ import annotations

import pytest

from agent_hub import features
from tests.platform.hub.conftest import switched_off
from tests.platform.hub.milestones.support import Board
from tests.platform.hub.orgs.support import new_id

ROUTES = [
    ("GET", "/v1/orgs/{org}/milestones"),
    ("POST", "/v1/orgs/{org}/milestones"),
    ("GET", "/v1/orgs/{org}/milestones/{id}"),
    ("GET", "/v1/orgs/{org}/milestones/{id}/prs"),
    ("GET", "/v1/orgs/{org}/milestones/{id}/tasks"),
    ("GET", "/v1/orgs/{org}/milestones/{id}/items"),
    ("PUT", "/v1/orgs/{org}/milestones/{id}"),
    ("POST", "/v1/orgs/{org}/milestones/{id}/cancel"),
    ("POST", "/v1/orgs/{org}/milestones/{id}/prs"),
    ("POST", "/v1/orgs/{org}/milestones/{id}/prs/{id}/end"),
    ("POST", "/v1/orgs/{org}/milestones/{id}/tasks"),
    ("POST", "/v1/orgs/{org}/milestones/{id}/tasks/{id}/end"),
    ("POST", "/v1/orgs/{org}/milestones/{id}/items"),
    ("PUT", "/v1/orgs/{org}/milestones/{id}/items/{id}/done"),
    ("POST", "/v1/orgs/{org}/milestones/{id}/items/{id}/end"),
]


def test_the_switch_milestones_owns_its_sealed_kinds() -> None:
    assert features.MILESTONES == "milestones"
    assert features.MILESTONES in features.FEATURES
    assert features.KIND_FEATURES["milestone.profile"] == features.MILESTONES
    assert features.KIND_FEATURES["milestone.item"] == features.MILESTONES
    assert {"milestone.profile", "milestone.item"} <= features.Switches("prd").off_kinds()
    assert not {"milestone.profile", "milestone.item"} & features.Switches("dev", frozenset({"milestones"})).off_kinds()


def test_the_routes_exist_while_the_feature_is_on(board: Board) -> None:
    assert board.hub.anon.get("/v1/config").json()["features"]["milestones"] is True
    assert board.listed(board.scene.admin).status_code == 200


@switched_off
@pytest.mark.parametrize(("method", "path"), ROUTES)
def test_every_route_is_absent_while_the_feature_is_off(board: Board, method: str, path: str) -> None:
    target = path.replace("{org}", board.org).replace("{id}", new_id())
    response = board.scene.admin.browser.request(method, target, json={}, extensions={"contract": False})
    assert response.status_code in (404, 405), response.text
    assert board.hub.anon.get("/v1/config").json()["features"]["milestones"] is False


@switched_off
def test_the_kinds_are_no_kinds_of_the_hub_while_the_feature_is_off(board: Board) -> None:
    scene = board.scene
    refused = scene.read(scene.admin, board.org, kinds="milestone.profile")
    assert refused.status_code == 400, refused.text
    # and the event route never takes them
    event = board.event(scene.admin, "milestone.profile", new_id())
    stored = scene.post(scene.admin, event)
    assert stored.status_code == 400
