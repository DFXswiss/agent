"""U-HUB-automation-store (ADR-906 section 8; work package WM-14): the edges of the routes of rules, runs and offers -
the bound of an organization's rules under two saves at once, the pages and filters of the list, unknown and taken IDs,
the refusals of each route with their pointers, a support person, and the parts of the catalog and of the two
notification kinds a route never reaches."""

from __future__ import annotations

import threading
import time
from types import SimpleNamespace
from typing import Any, cast
from uuid import UUID

import psycopg
import pytest

from agent_hub.automation import catalog, store
from agent_hub.automation.notification_kinds import AUTOMATION_NOTICE, KINDS, TASK_AGENT_OFFER, reference
from agent_hub.crypto.ids import uuid7
from agent_hub.db.pool import transaction
from agent_hub.errors import HubError
from agent_hub.tasks import query
from tests.platform.hub.automation.support import capture, ok, rule, run, save, spec
from tests.platform.hub.orgs.support import new_id
from tests.platform.hub.support.conftest import Roots
from tests.platform.hub.support.test_support import release
from tests.platform.hub.tasks.support import Desk
from tests.platform.hub.workflows.support import topic
from tests.platform.hub.workitems.support import second_wg

OFF: dict[str, Any] = {"extensions": {"contract": False}}
DONE = {"kind": "status", "status": "completed"}


def _refusal(response: Any) -> tuple[int, str, Any]:
    body = response.json()
    return response.status_code, body["error"], body.get("detail")


def _invalid(pointer: str) -> tuple[int, str, Any]:
    return 400, "request_invalid", {"pointers": [pointer]}


def test_two_saves_at_once_keep_the_bound(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    """Two new rules saved at once with room for one: the first save has checked its names and holds on until the
    second waits for the organization's lock of its configuration or has checked its names too. With the lock the
    second counts after the first committed and is refused; without it both would count none and both would save."""
    monkeypatch.setattr(store, "LIVE_MAX", 1)
    parsed = catalog.parse(spec("task_created", DONE))
    admin, org = UUID(desk.scene.admin.id), UUID(desk.org)
    first, second = UUID(new_id()), UUID(new_id())
    entered, checked = threading.Event(), threading.Event()
    original = store._check_names

    def waiting() -> bool:
        found = desk.rows(
            "SELECT count(*) FROM pg_stat_activity WHERE wait_event_type = 'Lock' AND wait_event = 'advisory'"
        )
        return bool(found[0][0])

    def check(connection: Any, held_org: Any, held_topic: Any, held_spec: Any) -> None:
        original(connection, held_org, held_topic, held_spec)
        if threading.current_thread().name == "first":
            entered.set()
            deadline = time.monotonic() + 20
            while not checked.is_set() and not waiting() and time.monotonic() < deadline:
                time.sleep(0.002)
        else:
            checked.set()

    monkeypatch.setattr(store, "_check_names", check)
    results: dict[str, str] = {}

    def put(rule_id: UUID) -> None:
        name = threading.current_thread().name
        try:
            with transaction(desk.hub.pool) as connection:
                store.put_rule(
                    connection, admin, org, rule_id, topic=None, spec=parsed, enabled=True, now=desk.hub.clock()
                )
            results[name] = "saved"
        except HubError as error:
            results[name] = error.code

    threads = [
        threading.Thread(target=put, args=(first,), name="first"),
        threading.Thread(target=put, args=(second,), name="second"),
    ]
    threads[0].start()
    assert entered.wait(20)
    threads[1].start()
    for thread in threads:
        thread.join(60)
    assert results == {"first": "saved", "second": "quota_exceeded"}
    assert desk.rows("SELECT id FROM hub.automation_rule") == [(first,)]


def test_the_list_of_a_topic_and_its_pages(desk: Desk) -> None:
    reader = desk.scene.reader.browser
    own = topic(desk)
    whole = rule(desk, spec("task_created", DONE))
    of_topic = rule(desk, spec("task_created", DONE, topic=own))
    other = rule(desk, spec("task_created", DONE, topic=topic(desk)))
    path = f"/v1/orgs/{desk.org}/rules"
    listed = ok(reader.get(path, params={"topic": own}))
    assert [item["rule_id"] for item in listed["rules"]] == [of_topic, whole]
    page = ok(reader.get(path, params={"limit": "2"}))
    assert ([item["rule_id"] for item in page["rules"]], page["next_before"]) == ([other, of_topic], of_topic)
    rest = ok(reader.get(path, params={"limit": "2", "before": page["next_before"]}))
    assert ([item["rule_id"] for item in rest["rules"]], rest["next_before"]) == ([whole], None)


def test_unknown_rules_and_a_second_archive(desk: Desk) -> None:
    admin = desk.scene.admin.browser
    unknown = new_id()
    assert _refusal(admin.get(f"/v1/orgs/{desk.org}/rules/{unknown}"))[:2] == (404, "not_found")
    assert _refusal(admin.post(f"/v1/orgs/{desk.org}/rules/{unknown}/archive", json={}))[:2] == (404, "not_found")
    runs = f"/v1/orgs/{desk.org}/rules/{unknown}/runs"
    assert _refusal(admin.get(runs, params={"workgroup": desk.wg}))[:2] == (404, "not_found")
    saved = rule(desk, spec("task_created", DONE))
    archived = ok(admin.post(f"/v1/orgs/{desk.org}/rules/{saved}/archive", json={}))["rule"]
    assert ok(admin.post(f"/v1/orgs/{desk.org}/rules/{saved}/archive", json={}))["rule"] == archived
    audited = desk.rows("SELECT count(*) FROM hub.audit WHERE target_id = %s AND action = 'rule.archive'", saved)
    assert audited == [(1,)]


def test_the_actor_of_a_condition_is_a_member(desk: Desk) -> None:
    scene = desk.scene
    assert _refusal(save(desk, spec("task_created", DONE, actor=scene.stranger.id))) == _invalid("/condition/actor")
    taken = ok(save(desk, spec("task_created", DONE, actor=scene.reader.id)))["rule"]
    assert taken["condition"] == {"actor": scene.reader.id}


def test_an_id_held_by_a_rule_of_another_organization_is_taken(desk: Desk) -> None:
    taken = rule(desk, spec("task_created", DONE))
    other = desk.scene.world.public_org()
    desk.execute("UPDATE hub.automation_rule SET org_id = %s WHERE id = %s", other.id, taken)
    assert _refusal(save(desk, spec("task_created", DONE), rule=taken))[:2] == (409, "id_conflict")
    assert desk.rows("SELECT org_id::text FROM hub.automation_rule WHERE id = %s", taken) == [(other.id,)]


def test_the_refusals_of_a_save_before_the_store(desk: Desk) -> None:
    version_four = "0193a000-0000-4000-8000-000000000001"
    assert _refusal(save(desk, spec("task_created", DONE), rule=version_four, **OFF))[:2] == (404, "not_found")
    body = {**spec("task_created", DONE), "topic_id": "nope"}
    assert _refusal(save(desk, body, **OFF)) == _invalid("/topic_id")


def test_the_runs_of_a_rule_name_one_workgroup_of_the_organization(desk: Desk) -> None:
    scene = desk.scene
    saved = rule(desk, spec("task_created", DONE))
    path = f"/v1/orgs/{desk.org}/rules/{saved}/runs"
    assert _refusal(scene.reader.browser.get(path, **OFF)) == _invalid("/workgroup")
    assert _refusal(scene.reader.browser.get(path, params={"workgroup": "nope"}, **OFF)) == _invalid("/workgroup")
    other = scene.world.public_org(scene.admin)
    ((foreign,),) = desk.rows("SELECT id::text FROM hub.wg WHERE org_id = %s LIMIT 1", other.id)
    assert _refusal(scene.admin.browser.get(path, params={"workgroup": foreign}))[:2] == (404, "not_found")
    own = second_wg(desk, scene.writer)
    empty: dict[str, Any] = {"runs": [], "next_before": None, "total": 0}
    assert ok(scene.writer.browser.get(path, params={"workgroup": own})) == empty


class _Sent:
    """A connection that keeps the statement of the runs `store.rule_runs` sends with the settings it set before it
    (`SET LOCAL`), and passes everything on."""

    def __init__(self, connection: Any) -> None:
        self.connection = connection
        self.runs: list[tuple[str, dict[str, Any], tuple[str, ...]]] = []
        self.settings: list[str] = []

    def execute(self, query: Any, params: Any = None, **options: Any) -> Any:
        if isinstance(query, str) and query.startswith("SET LOCAL"):
            self.settings.append(query)
        if isinstance(query, str) and "FROM hub.automation_run " in query:
            self.runs.append((query, params, tuple(self.settings)))
        return self.connection.execute(query, params, **options)

    def __getattr__(self, name: str) -> Any:
        return getattr(self.connection, name)


def test_the_runs_of_a_workgroup_whose_runs_are_older_read_their_own_range(
    desk: Desk, owner: psycopg.Connection[Any]
) -> None:
    """V-PR2285: the runs of a rule for a workgroup whose runs are older than most of the table are one range of the
    index `automation_run_rule`, read in its order without a sort. Ordered by `id DESC` with `rule_id =` the planner
    walked the primary key backwards with a filter, which at 500,000 runs read every newer run (204.5 ms through the
    served hub). This scene is smaller, so random reads are priced higher for the one transaction of the check
    (`SET LOCAL`) to make the primary key look as cheap as it did there; the statement checked is the one the route
    sends, with its values and under the settings it sends it with (`store.RUNS_PINNED`: the count of the total, up to
    10,001 runs, priced so, took a scan of the whole table and a sort), and it answers the newest runs of the workgroup
    in their order and their total."""
    admin, saved = desk.scene.admin, rule(desk, spec("task_created", DONE))
    newer = str(uuid7())
    # the rule's 3,000 runs in the scene's workgroup are the oldest, its 60,000 runs in another one follow (IDs ordered
    # as uuid7): the planner takes the workgroups as spread evenly over the table
    owner.execute(
        "INSERT INTO hub.automation_run (id, rule_id, rule_version, org_id, wg_id, task_id, trigger, seq, event_key,"
        " chain_id, depth, outcome, acted_as, at)"
        " SELECT format('00000000-0000-7000-8000-%%s', lpad(to_hex(n), 12, '0'))::uuid,"
        " %(rule)s, 1, %(org)s, CASE WHEN n <= 3000 THEN %(old)s::uuid ELSE %(new)s::uuid END, gen_random_uuid(),"
        " 'task_created', 1, 'task:' || n, gen_random_uuid(), 0, 'done', %(person)s, now()"
        " FROM generate_series(1, 63000) AS n",
        {"rule": saved, "org": desk.org, "old": desk.wg, "new": newer, "person": admin.id},
    )
    owner.execute("ANALYZE hub.automation_run")
    with transaction(desk.hub.pool) as connection:
        connection.execute("SET LOCAL random_page_cost = 50")
        sent = _Sent(connection)
        found = store.rule_runs(
            cast(Any, sent),
            UUID(admin.id),
            UUID(desk.org),
            UUID(saved),
            workgroup=UUID(desk.wg),
            before=None,
            limit=10,
        )
        ((statement, values, settings),) = sent.runs
        for setting in settings:
            connection.execute(setting)
        plan = "\n".join(row[0] for row in connection.execute("EXPLAIN " + statement, values, prepare=False))
    assert settings == (store.RUNS_PINNED,)
    assert "automation_run_rule" in plan, plan
    assert "automation_run_pkey" not in plan, plan
    assert "Sort" not in plan, plan
    newest = [f"00000000-0000-7000-8000-{n:012x}" for n in range(3000, 2990, -1)]
    assert ([item["run_id"] for item in found["runs"]], found["next_before"]) == (newest, newest[-1])
    assert found["total"] == 3000


def test_the_refusals_of_an_answer(desk: Desk) -> None:
    scene = desk.scene
    rule(desk, spec("task_created", {"kind": "offer"}))
    task = capture(desk)
    run(desk)
    (offer,) = ok(scene.writer.browser.get(f"/v1/tasks/{task}/offers"))["offers"]
    path = f"/v1/tasks/{task}/offers/{offer['offer_id']}/answer"
    assert _refusal(scene.writer.browser.post(path, json={"answer": "maybe"}, **OFF)) == _invalid("/answer")
    unknown = f"/v1/tasks/{task}/offers/{new_id()}/answer"
    assert _refusal(scene.writer.browser.post(unknown, json={"answer": "taken"}))[:2] == (404, "not_found")
    with desk.hub.pool.connection() as connection, connection.transaction(), pytest.raises(HubError) as refused:
        store.answer_offer(
            connection, UUID(scene.writer.id), UUID(new_id()), UUID(offer["offer_id"]), "taken", now=desk.hub.clock()
        )
    assert refused.value.code == "not_found"
    assert ok(scene.writer.browser.get(f"/v1/tasks/{task}/offers"))["offers"] == [offer]


def test_a_support_person_with_a_write_release_reads_no_run_and_answers_no_offer(desk: Desk) -> None:
    """Nothing of work management is released to support (invariant 16): a support person reads the task, but no run
    and no offer of it, and answers none."""
    scene = desk.scene
    rule(desk, spec("task_created", {"kind": "offer"}))
    task = capture(desk)
    run(desk)
    (offer,) = ok(scene.writer.browser.get(f"/v1/tasks/{task}/offers"))["offers"]
    person = scene.world.user()
    Roots(scene.world.hub).support(person)
    release(desk, scene.admin, "write", [person])
    assert person.browser.get(f"/v1/tasks/{task}").status_code == 200
    for path in (f"/v1/tasks/{task}/rule-runs", f"/v1/tasks/{task}/offers"):
        assert _refusal(person.browser.get(path))[:2] == (404, "not_found")
    answer = f"/v1/tasks/{task}/offers/{offer['offer_id']}/answer"
    assert _refusal(person.browser.post(answer, json={"answer": "taken"}))[:2] == (403, "forbidden")
    assert ok(scene.writer.browser.get(f"/v1/tasks/{task}/offers"))["offers"] == [offer]


# --- the catalog and the notification kinds ---


@pytest.mark.parametrize(
    ("body", "pointer"),
    [
        ({"trigger": "task_created", "condition": {}, "actions": [DONE]}, "/trigger"),
        (
            {"trigger": {"kind": "task_created"}, "condition": {"where": float("nan")}, "actions": [DONE]},
            "/condition/where",
        ),
    ],
)
def test_the_catalog_refuses_what_no_json_body_carries(body: dict[str, Any], pointer: str) -> None:
    with pytest.raises(HubError) as refused:
        catalog.parse(body)
    assert (refused.value.code, refused.value.detail) == ("request_invalid", {"pointers": [pointer]})


def test_a_function_of_tasks_is_refused_and_one_of_sprints_is_taken(desk: Desk) -> None:
    functions = query.functions()
    assert catalog._calls_task(SimpleNamespace(function=functions["watchedBy"])) is True  # type: ignore[arg-type]
    assert catalog._calls_task(SimpleNamespace(function=functions["openSprints"])) is False  # type: ignore[arg-type]
    where = {"field": "sprint", "op": "in", "list": {"fn": "openSprints"}}
    assert ok(save(desk, spec("task_created", DONE, where=where)))["rule"]["condition"] == {"where": where}


def test_the_reference_of_a_notification_splits_into_its_detail() -> None:
    rule_id, other = new_id(), new_id()
    assert KINDS[TASK_AGENT_OFFER].detail(reference(rule_id, other)) == {"rule_id": rule_id, "offer_id": other}
    assert KINDS[AUTOMATION_NOTICE].detail(reference(rule_id, other)) == {"rule_id": rule_id, "run_id": other}
    version_four = "0193a000-0000-4000-8000-000000000001"
    for ref in (None, "", rule_id, reference(rule_id, version_four), reference(rule_id, other) + "x"):
        assert KINDS[AUTOMATION_NOTICE].detail(ref) is None
