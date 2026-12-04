"""U-HUB-events (rules): the event kinds `rules.org` and `rules.workgroup` of ADR-478 section 2 at the hub - the
rights of their rows in `KIND_RULES` (an admin of the org, a writer of the workgroup), their header rules (`task`,
`session` and `ref` empty) and the audit `event.append` with their kind."""

from __future__ import annotations

from typing import Any

import pytest

from agent_hub.crypto.errors import CryptoError
from agent_hub.log.events import kind_rule
from tests.platform.hub.events.support import Scene
from tests.platform.hub.orgs.support import new_id

EMPTY = {"task": "", "session": "", "ref": ""}
EMPTY_RULES = {"task": "empty", "session": "empty", "ref": "empty"}


def _error(response: Any) -> tuple[int, dict[str, Any]]:
    return response.status_code, response.json()


def _audited(scene: Scene, event: dict[str, Any]) -> list[tuple[Any, ...]]:
    with scene.world.hub.pool.connection() as connection:
        rows = connection.execute(
            "SELECT detail->>'kind', detail->>'scope' FROM hub.audit WHERE action = 'event.append' AND target_id = %s",
            (event["header"]["id"],),
        ).fetchall()
    return [tuple(row) for row in rows]


def test_an_admin_writes_the_rules_of_the_organization(scene: Scene) -> None:
    event = scene.org_event(scene.admin, "rules.org", **EMPTY)
    assert scene.post(scene.admin, event).status_code == 200
    assert _audited(scene, event) == [("rules.org", "org")]
    # a member who is no admin changes no org rules (the org write right, 04-crypto.md section 4.7)
    refused = scene.org_event(scene.writer, "rules.org", **EMPTY)
    assert _error(scene.post(scene.writer, refused)) == (400, {"error": "author_not_writer"})


def test_a_writer_of_the_workgroup_writes_its_rules(scene: Scene) -> None:
    event = scene.wg_event(scene.writer, "rules.workgroup", **EMPTY)
    assert scene.post(scene.writer, event).status_code == 200
    assert _audited(scene, event) == [("rules.workgroup", "wg")]
    refused = scene.wg_event(scene.reader, "rules.workgroup", **EMPTY)
    assert _error(scene.post(scene.reader, refused)) == (400, {"error": "author_not_writer"})


def test_the_header_names_no_task_session_or_reference(scene: Scene) -> None:
    for name in ("task", "session", "ref"):
        org = scene.org_event(scene.admin, "rules.org", **{**EMPTY, name: new_id()})
        assert _error(scene.post(scene.admin, org)) == (400, {"error": "header_invalid"}), name
        wg = scene.wg_event(scene.writer, "rules.workgroup", **{**EMPTY, name: new_id()})
        assert _error(scene.post(scene.writer, wg)) == (400, {"error": "header_invalid"}), name


def test_no_device_writes_rules_in_this_change() -> None:
    """The device row of `rules.workgroup` (`rules.set`) follows with pull request 4 of ADR-478."""
    for kind, scope in (("rules.workgroup", "wg"), ("rules.org", "org")):
        with pytest.raises(CryptoError) as refused:
            kind_rule(kind, scope, "device")
        assert refused.value.code == "kind_not_allowed"
    assert kind_rule("rules.org", "org", "user").header == {"wg": "empty", **EMPTY_RULES}
    assert kind_rule("rules.workgroup", "wg", "user").header == {"wg": "scope_id", **EMPTY_RULES}
