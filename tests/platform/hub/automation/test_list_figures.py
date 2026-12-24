"""U-HUB-automation-figures (ADR-906 section 8 and invariant 7): the answer of `GET /v1/orgs/{org}/rules` names the
figures of its scope - the organization's rules, or a topic's with those of the whole organization - switched on,
switched off and archived, and the number of its rules that are not archived (`live`, the total of the list of the
live rules), on every page alike, and whether the organization holds as many rules as it may (`full`,
the bounds a new rule is refused at); the figures and the rows come from one statement, so a write committed while the
list is read is in both or in neither."""

from __future__ import annotations

from typing import Any, cast
from uuid import UUID

import pytest

from agent_hub.automation import store
from tests.platform.hub.automation.support import ok, rule, save, spec
from tests.platform.hub.tasks.support import Desk
from tests.platform.hub.workitems.support import topic

DONE = {"kind": "status", "status": "completed"}
ZERO = {"enabled": 0, "disabled": 0, "archived": 0, "live": 0}


def _list(desk: Desk, **params: str) -> dict[str, Any]:
    return ok(desk.scene.reader.browser.get(f"/v1/orgs/{desk.org}/rules", params=params))


def _off(desk: Desk, rule_id: str, topic: str | None = None) -> None:
    body = {**spec("task_created", DONE, topic=topic), "enabled": False}
    assert desk.scene.admin.browser.put(f"/v1/orgs/{desk.org}/rules/{rule_id}", json=body).status_code == 200


def _archive(desk: Desk, rule_id: str) -> None:
    ok(desk.scene.admin.browser.post(f"/v1/orgs/{desk.org}/rules/{rule_id}/archive", json={}))


def test_the_list_names_the_figures_of_its_scope_on_every_page(desk: Desk) -> None:
    assert (_list(desk)["figures"], _list(desk)["full"]) == (ZERO, False)
    estate, other = topic(desk), topic(desk)
    org_wide = [rule(desk, spec("task_created", DONE)) for _ in range(3)]
    _off(desk, org_wide[0])
    _archive(desk, org_wide[1])
    own = [rule(desk, spec("task_created", DONE, topic=estate)) for _ in range(2)]
    _archive(desk, own[0])
    elsewhere = rule(desk, spec("task_created", DONE, topic=other))
    _off(desk, elsewhere, topic=other)
    # the organization: every rule; a topic: its own and the organization's, never another topic's; `live` counts the
    # rules of the scope that are not archived, in the same statement, never the organization's on a topic
    organization = {"enabled": 2, "disabled": 2, "archived": 2, "live": 4}
    of_estate = {"enabled": 2, "disabled": 1, "archived": 2, "live": 3}
    assert _list(desk)["figures"] == organization
    assert _list(desk, topic=estate)["figures"] == of_estate
    # the same figures on the archived list and on a later page as on the first
    assert _list(desk, archived="true")["figures"] == organization
    first = _list(desk, topic=estate, limit="1")
    assert (len(first["rules"]), first["figures"]) == (1, of_estate)
    later = _list(desk, topic=estate, limit="1", before=first["next_before"])
    assert later["figures"] == of_estate
    assert _list(desk)["full"] is False


def test_full_is_the_organization_s_bound_also_on_a_topic(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    """`full` is true exactly when a new rule would be refused `quota_exceeded`: the organization's rules that are not
    archived reach `LIVE_MAX`, or all its rules `STORED_MAX` - counted over the whole organization, also on a topic
    whose own list is shorter."""
    estate, other = topic(desk), topic(desk)
    monkeypatch.setattr(store, "LIVE_MAX", 2)
    rule(desk, spec("task_created", DONE, topic=other))
    assert _list(desk, topic=estate)["full"] is False
    rule(desk, spec("task_created", DONE, topic=other))
    assert (_list(desk, topic=estate)["figures"], _list(desk, topic=estate)["full"]) == (ZERO, True)
    assert _list(desk)["full"] is True
    response = save(desk, spec("task_created", DONE, topic=estate))
    assert response.status_code == 413, response.text
    # an archived rule frees a place among the live ones, and counts among all
    monkeypatch.setattr(store, "STORED_MAX", 3)
    _archive(desk, str(_list(desk)["rules"][0]["rule_id"]))
    assert _list(desk)["full"] is False
    rule(desk, spec("task_created", DONE))
    two_live = {"enabled": 2, "disabled": 0, "archived": 1, "live": 2}
    assert (_list(desk)["figures"], _list(desk)["full"]) == (two_live, True)
    # one more archived: one live rule of two, but all three stored - the bound of all rules alone decides now
    _archive(desk, str(_list(desk)["rules"][0]["rule_id"]))
    assert _list(desk)["figures"] == {"enabled": 1, "disabled": 0, "archived": 2, "live": 1}
    assert (_list(desk)["full"], _list(desk, topic=estate)["full"]) == (True, True)
    refused = save(desk, spec("task_created", DONE, topic=estate))
    assert (refused.status_code, refused.json()["error"]) == (413, "quota_exceeded"), refused.text
    assert _list(desk)["figures"] == {"enabled": 1, "disabled": 0, "archived": 2, "live": 1}


def _bound(desk: Desk, **params: str) -> tuple[bool, str | None]:
    found = _list(desk, **params)
    return found["full"], found["full_reason"]


def test_full_reason_names_the_bound_that_is_reached(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    """`full_reason` names which bound refuses a new rule, organization-wide also on a topic's answer: null while
    neither is reached, `live` at `LIVE_MAX` rules not archived (archiving one frees a place), `stored` at `STORED_MAX`
    rules in all (archiving frees none) - `stored` also when both are reached, since archiving cannot help then; the
    refusal of a new rule names the same bound with its limit and usage (`detail.quota`)."""
    estate, other = topic(desk), topic(desk)
    monkeypatch.setattr(store, "LIVE_MAX", 2)
    monkeypatch.setattr(store, "STORED_MAX", 4)
    assert _bound(desk) == _bound(desk, topic=estate) == (False, None)
    first = rule(desk, spec("task_created", DONE, topic=other))
    rule(desk, spec("task_created", DONE, topic=other))
    # the live bound: two live rules of two, both of another topic - the empty topic's answer names it too
    assert _bound(desk) == _bound(desk, topic=estate) == _bound(desk, archived="true") == (True, "live")
    assert _list(desk, topic=estate)["figures"] == ZERO
    _archive(desk, first)
    assert _bound(desk) == (False, None)
    rule(desk, spec("task_created", DONE))
    # two live, three stored: the live bound alone, and the refusal names it
    assert _bound(desk) == (True, "live")
    assert _refused(desk, estate) == {"scope": "object", "limit": 2, "used": 2}
    _archive(desk, str(_list(desk)["rules"][0]["rule_id"]))
    rule(desk, spec("task_created", DONE))
    # two live and four stored: both reached - the stored bound, which archiving cannot free, in the list and in the
    # refusal of a new rule alike
    assert _bound(desk) == _bound(desk, topic=estate) == (True, "stored")
    assert _refused(desk, estate) == {"scope": "object", "limit": 4, "used": 4}
    _archive(desk, str(_list(desk)["rules"][0]["rule_id"]))
    # one live rule of two, four stored: the stored bound alone
    assert _bound(desk) == _bound(desk, topic=estate) == (True, "stored")
    assert _refused(desk, estate) == {"scope": "object", "limit": 4, "used": 4}


def _refused(desk: Desk, topic_id: str) -> Any:
    """The quota a new rule is refused with: `413 quota_exceeded` and its `detail.quota`."""
    refused = save(desk, spec("task_created", DONE, topic=topic_id))
    body = refused.json()
    assert (refused.status_code, body["error"]) == (413, "quota_exceeded"), refused.text
    return body["detail"]["quota"]


class _Interleaved:
    """A reading connection that lets `write` commit on another connection right after its first statement that reads
    `hub.automation_rule`: a list that took its figures in a statement of their own would count another state of the
    rules than the rows it answers."""

    def __init__(self, connection: Any, write: Any) -> None:
        self._connection, self._write, self.done = connection, write, False

    def execute(self, query: Any, *args: Any, **kwargs: Any) -> Any:
        cursor = self._connection.execute(query, *args, **kwargs)
        if not self.done and "hub.automation_rule" in str(query):
            self.done = True
            self._write()
        return cursor

    def __getattr__(self, name: str) -> Any:
        return getattr(self._connection, name)


def test_the_figures_count_the_rows_the_answer_names(desk: Desk) -> None:
    kept = rule(desk, spec("task_created", DONE))

    def switch_off() -> None:
        with desk.hub.pool.connection() as other, other.transaction():
            other.execute(
                "UPDATE hub.automation_rule SET state = 'disabled', version = version + 1 WHERE id = %s", (kept,)
            )

    with desk.hub.pool.connection() as connection:
        reading = _Interleaved(connection, switch_off)
        answer = store.list_rules(
            cast(Any, reading),
            UUID(desk.scene.reader.id),
            UUID(desk.org),
            topic=None,
            archived=False,
            before=None,
            limit=store.LIST_MAX,
        )
    assert reading.done
    states = [item["state"] for item in answer["rules"]]
    assert (states, answer["figures"]) == (["enabled"], {"enabled": 1, "disabled": 0, "archived": 0, "live": 1})
    assert _list(desk)["figures"] == {"enabled": 0, "disabled": 1, "archived": 0, "live": 1}
