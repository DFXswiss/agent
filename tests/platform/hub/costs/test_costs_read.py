"""U-HUB-costs-read (ADR-1010 sections 1, 3 and 5; 03-api.md section 4.11b): the cost monitoring of an organization.

- the sums: the organization's computed costs equal the sum of its tasks' USD equivalents (`GET /v1/tasks/{task}/
  consumption`, ADR-477), its real costs the sum of their charges plus the charges without a task; the split per
  person, per type, per model, per bucket and per task adds up to the same totals;
- the responsible person: the assignee, else the opener (a captured task's owner, else the author of the first
  `task.meta` by a user or an agent), else the owner, each as the person an agent acts for; never "unknown"; the opener
  the hub keeps with the task (`costs.openers`) changes no answer;
- who reads: every active member reads the whole organization, a task of a workgroup the caller does not read is
  listed without its state; anyone else is `404 not_found`; off, the routes do not exist;
- the read log, the lists with `people=all` / `tasks=all` and the pages of a person's tasks.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from agent_hub.costs import openers, read, record
from agent_hub.crypto.encoding import format_time
from agent_hub.errors import HubError
from agent_hub.monitoring import rollup
from tests.platform.hub.billing.support import Bill
from tests.platform.hub.conftest import HubDatabase, switched_off
from tests.platform.hub.costs.support import OPUS, SONNET, Costs
from tests.platform.hub.orgs.support import new_id

WEEK_AND_A_MILLISECOND = {
    "period": "range",
    "from": "2026-11-01T00:00:00.000Z",
    "to": "2026-11-08T00:00:00.001Z",
    "bucket": "hour",
}
TOKENS = ("input_tokens", "output_tokens", "cache_read_tokens", "cache_write_tokens")


@pytest.fixture
def costs(bill: Bill) -> Costs:
    return Costs(bill)


def _delta(tokens: int, cost: int, thinking: int = 0) -> dict[str, int]:
    return {
        "input_tokens": tokens,
        "output_tokens": tokens // 2,
        "cache_read_tokens": tokens // 4,
        "cache_write_tokens": 0,
        "thinking_tokens": thinking,
        "cost_micro_usd": cost,
    }


def _hour(costs: Costs) -> Any:
    return costs.now().replace(minute=0, second=0, microsecond=0)


def _resource(equivalent: dict[str, Any], resource: str) -> int:
    return sum(item["amount_micro_usd"] for item in equivalent["resources"] if item["resource"] == resource)


@pytest.fixture
def world_of_costs(costs: Costs) -> dict[str, str]:
    """Two tasks with real and computed costs: task A (assigned to `reader`, two sessions, two models, a VM over two
    hours), task B (opened by `admin`, one session), and a charge without a task."""
    costs.bill.platform()
    costs.bill.add_prices()
    hour = _hour(costs)
    costs.price("vcpu", "0.036", hour - timedelta(hours=6))
    costs.price("memory", "0.0036", hour - timedelta(hours=6))
    task_a, a1 = costs.session(model=OPUS)
    _same, a2 = costs.session(task_a, model=SONNET)
    task_b, b1 = costs.session(model=OPUS)
    scene = costs.scene
    costs.execute("UPDATE hub.task SET assignee_id = %s WHERE id = %s", scene.reader.id, task_a)
    costs.meta(task_b, scene.admin.id)
    costs.usage(a1, OPUS, **_delta(1000, 5000, thinking=9))
    costs.usage(a2, **_delta(400, 700))  # the session's model
    costs.usage(b1, SONNET, **_delta(100, 300))
    costs.runtime(
        a1, hour - timedelta(hours=2, minutes=30), hour - timedelta(hours=1, minutes=30), cpus=4, memory_mib=1024
    )
    costs.runtime(b1, hour - timedelta(minutes=50), hour - timedelta(minutes=20), cpus=2, memory_mib=2048)
    costs.charge_without_task(250, 40, model=OPUS)
    costs.hub.clock.advance(1)  # the span ends at the clock (exclusive): the last charge lies before it
    return {"a": task_a, "b": task_b, "a1": a1, "a2": a2, "b1": b1}


def _figures(
    costs: Costs, world: dict[str, str]
) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any], dict[str, Any]]:
    """The overview, its totals, and per task its own total and equivalent (ADR-477)."""
    body = costs.overview()
    tasks = {name: costs.consumption(world[name])["total"] for name in ("a", "b")}
    return body, body["totals"], tasks, {name: total["equivalent"] for name, total in tasks.items()}


def test_the_sums_of_the_organization_are_the_sums_of_its_tasks(costs: Costs, world_of_costs: dict[str, str]) -> None:
    _body, totals, tasks, equivalents = _figures(costs, world_of_costs)
    # computed: the tokens' value and every priced resource of the tasks' equivalents
    assert totals["computed"]["tokens_micro_usd"] == sum(e["tokens_micro_usd"] for e in equivalents.values()) == 6000
    for resource in ("vcpu", "memory"):
        assert totals["computed"][f"{resource}_micro_usd"] == sum(_resource(e, resource) for e in equivalents.values())
    assert totals["computed"]["vcpu_micro_usd"] == 4 * 36_000 + 2 * 18_000  # 4 vCPU 1 h, 2 vCPU 30 min at 0.036
    assert totals["computed_micro_usd"] == sum(e["total_micro_usd"] for e in equivalents.values())
    assert totals["held_ms"] == sum(e["held_ms"] for e in equivalents.values()) == 3_600_000 + 1_800_000
    assert totals["tokens"] == sum(total["tokens"] for total in tasks.values())
    assert totals["computed"]["spread_micro_usd"] == 0
    # the disk the items leave out follows from their cores (M6) and has no price in this scene
    assert (totals["unpriced"], totals["tasks"], totals["people"]) == (["disk"], 2, 2)
    # real: the tasks' charges and the charge without a task, which is no person's
    charged = sum(total["charged_micro_usd"] for total in tasks.values())
    assert charged > 0
    assert totals["without_task"] == {"real_micro_usd": 250, "charges": 1}
    assert totals["real_micro_usd"] == charged + 250
    assert totals["real"]["tokens_micro_usd"] + totals["real"]["runtime_micro_usd"] == totals["real_micro_usd"]
    real_tokens = costs.rows(
        "SELECT coalesce(sum(amount_micro_usd), 0) FROM hub.charge WHERE org_id = %s AND kind = 'tokens'", costs.org
    )[0][0]
    assert totals["real"]["tokens_micro_usd"] == real_tokens


def test_the_split_per_person_type_and_model_adds_up(costs: Costs, world_of_costs: dict[str, str]) -> None:
    body, totals, tasks, equivalents = _figures(costs, world_of_costs)
    # per person: the assignee of A, the opener of B; their sums and the charge without a task make the totals
    people = {row["user_id"]: row for row in body["by_person"]}
    assert set(people) == {costs.scene.reader.id, costs.scene.admin.id}
    assert people[costs.scene.reader.id]["computed_micro_usd"] == equivalents["a"]["total_micro_usd"]
    assert people[costs.scene.admin.id]["computed_micro_usd"] == equivalents["b"]["total_micro_usd"]
    assert people[costs.scene.reader.id]["real_micro_usd"] == tasks["a"]["charged_micro_usd"]
    assert sum(row["computed_micro_usd"] for row in body["by_person"]) == totals["computed_micro_usd"]
    assert sum(row["real_micro_usd"] for row in body["by_person"]) + 250 == totals["real_micro_usd"]
    assert sum(row["real_share"] for row in body["by_person"]) == pytest.approx(1 - 250 / totals["real_micro_usd"])
    assert sum(row["computed_share"] for row in body["by_person"]) == pytest.approx(1)
    for row in body["by_person"]:
        assert sum(row["computed"].values()) == row["computed_micro_usd"]
        assert sum(row["real"].values()) == row["real_micro_usd"]
    # the order: most computed first
    assert [row["computed_micro_usd"] for row in body["by_person"]] == sorted(
        (row["computed_micro_usd"] for row in body["by_person"]), reverse=True
    )
    # per type: the same totals, the largest first, each with its share and quantity
    computed = {row["type"]: row for row in body["by_type"]["computed"]}
    assert set(computed) == {"tokens", "vcpu", "memory", "disk"}
    assert [row["amount_micro_usd"] for row in body["by_type"]["computed"]] == sorted(
        (row["amount_micro_usd"] for row in body["by_type"]["computed"]), reverse=True
    )
    assert computed["vcpu"]["quantity"] == pytest.approx(5.0)  # vCPU-hours
    assert computed["vcpu"]["unit"] == "vcpu_hour"
    assert computed["tokens"]["quantity"] == totals["tokens"]
    assert sum(row["share"] for row in computed.values()) == pytest.approx(1)
    real = {row["type"]: row for row in body["by_type"]["real"]}
    assert real["runtime"]["quantity"] == pytest.approx(1.5)  # hours of runtime charged
    assert real["runtime"]["amount_micro_usd"] == totals["real"]["runtime_micro_usd"]
    # per model: the tokens' values of the tasks' models; the charge without a task counts for its model
    models = {row["model_id"]: row for row in body["models"]}
    task_models: dict[str, int] = {}
    for name in ("a", "b"):
        for row in costs.consumption(world_of_costs[name])["models"]:
            task_models[row["model_id"]] = task_models.get(row["model_id"], 0) + row["value_micro_usd"]
    assert {model: row["computed_micro_usd"] for model, row in models.items()} == task_models
    assert sum(row["real_micro_usd"] for row in models.values()) == totals["real"]["tokens_micro_usd"]
    assert sum(row["share"] for row in models.values()) == pytest.approx(1)


def test_the_course_the_tasks_the_rates_and_a_person(costs: Costs, world_of_costs: dict[str, str]) -> None:
    body, totals, tasks, equivalents = _figures(costs, world_of_costs)
    # per bucket: every bucket of the day, each series adds up to its total
    series = body["series"]
    assert len(series["buckets"]) == 13  # 00:00 .. 12:00
    for kind in ("tokens", "vcpu", "memory", "disk", "mac", "egress"):
        assert sum(series["computed"][kind]) == totals["computed"][f"{kind}_micro_usd"], kind
    for kind in ("tokens", "runtime"):
        assert sum(series["real"][kind]) == totals["real"][f"{kind}_micro_usd"], kind
    # task A's VM ran 09:30 to 10:30 (half of its vCPU cost in each hour), task B's 11:10 to 11:40
    assert series["computed"]["vcpu"][9:13] == [72_000, 72_000, 36_000, 0]
    # per task: each task's figures as its own page shows them
    top = {row["task_id"]: row for row in body["top_tasks"]}
    for name in ("a", "b"):
        row = top[world_of_costs[name]]
        assert row["computed_micro_usd"] == equivalents[name]["total_micro_usd"]
        assert row["real_micro_usd"] == tasks[name]["charged_micro_usd"]
        assert row["readable"] is True
    assert top[world_of_costs["a"]]["responsible_id"] == costs.scene.reader.id
    assert (body["people_more"], body["tasks_more"]) == (0, 0)
    # the rates of the span
    assert {entry["resource"] for entry in body["rates"]["market_prices"]} == {"vcpu", "memory"}
    assert body["rates"]["token_bases"] == ["provider"]
    assert body["rates"]["price_list_versions"] == [1]
    assert body["recorded_since"] is not None
    assert body["egress_through"] is None
    # one person's answer: their tasks only, the same figures
    mine = costs.person(costs.scene.reader.id)
    assert mine["totals"]["computed_micro_usd"] == equivalents["a"]["total_micro_usd"]
    assert mine["totals"]["real_micro_usd"] == tasks["a"]["charged_micro_usd"]
    assert mine["totals"]["tasks"] == 1
    assert [row["task_id"] for row in mine["tasks"]] == [world_of_costs["a"]]
    row = mine["tasks"][0]
    assert (row["held_ms"], row["tokens"], row["state"]) == (3_600_000, tasks["a"]["tokens"], "working")
    assert sum(row["computed"].values()) == row["computed_micro_usd"]
    assert mine["next"] is None


def test_an_unpriced_resource_and_the_rest_of_the_answer(costs: Costs) -> None:
    """A resource without a price is a quantity, no amount; a later fold names its cursor; an empty organization
    answers zeros."""
    empty = costs.overview()
    assert empty["totals"]["computed_micro_usd"] == empty["totals"]["real_micro_usd"] == 0
    assert (empty["by_person"], empty["top_tasks"], empty["models"]) == ([], [], [])
    assert empty["by_type"] == {"computed": [], "real": []}
    hour = _hour(costs)
    _task, session = costs.session()
    costs.runtime(session, hour - timedelta(hours=1), hour - timedelta(minutes=30), cpus=1, memory_mib=1024)
    body = costs.overview()
    assert body["totals"]["unpriced"] == ["disk", "memory", "vcpu"]
    assert body["totals"]["computed_micro_usd"] == 0
    vcpu = next(row for row in body["by_type"]["computed"] if row["type"] == "vcpu")
    assert (vcpu["amount_micro_usd"], vcpu["quantity"], vcpu["unpriced_quantity"]) == (0, 0.5, 0.5)
    assert (vcpu["share"], body["totals"]["held_ms"]) == (0, 1_800_000)
    assert body["by_type"]["real"] == []  # an org device: nothing charged
    # held time and quantities without a price are no cost: the task and its person are neither counted nor listed
    # (review 2, set-aside finding a); their quantities stay in the totals
    assert (body["totals"]["tasks"], body["totals"]["people"]) == (0, 0)
    assert (body["by_person"], body["top_tasks"], body["people_more"], body["tasks_more"]) == ([], [], 0, 0)
    assert costs.person(costs.scene.writer.id)["tasks"] == []
    with costs.hub.pool.connection() as connection:
        rollup.roll_up(connection, costs.now() + timedelta(hours=8))
    assert costs.overview()["egress_through"] is not None


def test_the_responsible_person(costs: Costs) -> None:
    """Assignee, else opener, else owner (ADR-1010 section 3), each as the person an agent acts for."""
    scene = costs.scene
    writer, reader, admin = scene.writer.id, scene.reader.id, scene.admin.id
    reader_agent, admin_agent = costs.agent(reader), costs.agent(admin)
    lone_agent = new_id()  # the user account of an agent alone (ADR-071): no row of hub.agent, no person behind it
    tasks: dict[str, str] = {}
    sessions: dict[str, str] = {}
    for name in ("assigned_agent", "captured", "meta_agent", "owner", "lone", "assigned_over_meta"):
        tasks[name], sessions[name] = costs.session()
        costs.usage(sessions[name], **_delta(10, 10 + len(tasks)))
    costs.execute("UPDATE hub.task SET assignee_id = %s WHERE id = %s", reader_agent, tasks["assigned_agent"])
    # a captured task belongs to its owner, whoever wrote its task.meta
    costs.meta(tasks["captured"], admin)
    costs.captured(tasks["captured"], sessions["captured"])
    # a task.meta of the task in another scope does not count, even when its scope numbers it first (review 2,
    # defect 9); a device's task.meta is skipped; the first by a user or an agent decides, an agent stands for its
    # person
    costs.meta(tasks["meta_agent"], writer, scope=new_id())
    costs.meta(tasks["meta_agent"], scene.device.id, kind="device")
    costs.meta(tasks["meta_agent"], admin_agent, kind="agent")
    costs.meta(tasks["meta_agent"], reader)
    # nothing but the owner
    costs.execute("UPDATE hub.task SET owner_id = %s WHERE id = %s", admin, tasks["owner"])
    # an account of an agent alone stays that account
    costs.execute("UPDATE hub.task SET assignee_id = %s WHERE id = %s", lone_agent, tasks["lone"])
    # the assignee wins over the opener
    costs.meta(tasks["assigned_over_meta"], reader)
    costs.execute("UPDATE hub.task SET assignee_id = %s WHERE id = %s", admin, tasks["assigned_over_meta"])
    body = costs.overview(tasks="all")
    responsible = {row["task_id"]: row["responsible_id"] for row in body["top_tasks"]}
    assert {name: responsible[task] for name, task in tasks.items()} == {
        "assigned_agent": reader,
        "captured": writer,
        "meta_agent": admin,
        "owner": admin,
        "lone": lone_agent,
        "assigned_over_meta": admin,
    }
    people = {row["user_id"]: row["tasks"] for row in body["by_person"]}
    assert people == {reader: 1, writer: 1, admin: 3, lone_agent: 1}
    assert body["totals"]["people"] == 4
    # a change of the assignee moves the task's costs at the next read
    costs.execute("UPDATE hub.task SET assignee_id = %s WHERE id = %s", writer, tasks["owner"])
    moved = {row["task_id"]: row["responsible_id"] for row in costs.overview(tasks="all")["top_tasks"]}
    assert moved[tasks["owner"]] == writer
    assert [row["task_id"] for row in costs.person(writer)["tasks"]] == [tasks["owner"], tasks["captured"]]
    # a person without costs answers zeros
    nobody = costs.person(new_id())
    assert (nobody["tasks"], nobody["totals"]["computed_micro_usd"], nobody["totals"]["tasks"]) == ([], 0, 0)


def test_the_openers_entered_later_change_no_answer(
    costs: Costs, migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The job `costs.openers` enters the author of the first `task.meta` of tasks stored without it, some per
    transaction: the answers before, with a part of them and after are the same bytes. It passes over a task another
    transaction holds and enters it later; a captured task and one without such an event keep none."""
    scene = costs.scene
    admin_agent = costs.agent(scene.admin.id)
    tasks: dict[str, str] = {}
    for name in ("agent", "captured", "silent", "held", "user"):
        tasks[name], session = costs.session()
        costs.usage(session, **_delta(10, 10 + len(tasks)))
        if name == "captured":
            costs.captured(tasks[name], session)
    costs.meta(tasks["agent"], scene.writer.id, scope=new_id())
    costs.meta(tasks["agent"], scene.device.id, kind="device")
    costs.meta(tasks["agent"], admin_agent, kind="agent")
    for name in ("agent", "captured", "held", "user"):
        costs.meta(tasks[name], scene.reader.id)

    def answers() -> list[bytes]:
        found = (
            costs.get(params={"tasks": "all"}),
            *(costs.get_person(actor.id) for actor in (scene.admin, scene.reader, scene.writer)),
        )
        return [response.content for response in found]

    def entered() -> dict[str, str]:
        stored = dict(costs.rows("SELECT id::text, opener_id::text FROM hub.task WHERE opener_id IS NOT NULL"))
        return {name: stored[task] for name, task in tasks.items() if task in stored}

    def run() -> int:
        return openers.run(costs.hub.app.state.hub, sleep=lambda _seconds: None)

    monkeypatch.setattr(openers, "ROWS", 2)
    before = answers()
    assert entered() == {}
    with migrated_db.admin(autocommit=False) as other:
        other.execute("SELECT 1 FROM hub.task WHERE id = %s FOR UPDATE", (tasks["held"],))
        run()
    assert entered() == {"agent": admin_agent, "user": scene.reader.id}
    assert answers() == before
    assert run() == 1
    assert entered() == {"agent": admin_agent, "user": scene.reader.id, "held": scene.reader.id}
    assert answers() == before
    assert run() == 0
    # the reads take the opener kept with the task
    costs.execute("UPDATE hub.task SET opener_id = %s WHERE id = %s", scene.writer.id, tasks["held"])
    listed = {row["task_id"]: row["responsible_id"] for row in costs.overview(tasks="all")["top_tasks"]}
    assert listed[tasks["held"]] == scene.writer.id


def test_the_market_prices_are_an_admins(costs: Costs, world_of_costs: dict[str, str]) -> None:
    """`rates.market_prices` (review 2, defect 1): the market price list with its sources is the admins' (ADR-477
    section 7, `GET /v1/orgs/{org}/market-prices` is `org:admin`); the overview of another member leaves it out and
    keeps the rest of the rates, its figures are the same."""
    scene = costs.scene
    assert costs.rows(
        "SELECT role FROM hub.org_member WHERE org_id = %s AND principal_id = %s AND removed_seq IS NULL",
        costs.org,
        scene.reader.id,
    ) == [("member",)]
    as_admin = costs.overview(scene.admin)
    as_member = costs.overview(scene.reader)
    assert {entry["resource"] for entry in as_admin["rates"]["market_prices"]} == {"vcpu", "memory"}
    sources = [set(entry["source"]) for entry in as_admin["rates"]["market_prices"]]
    assert sources == [{"provider", "product", "region", "url"}] * 2
    assert "market_prices" not in as_member["rates"]
    assert as_member["rates"] == {key: value for key, value in as_admin["rates"].items() if key != "market_prices"}
    assert as_member["totals"] == as_admin["totals"]
    # the market price route itself stays the admins' (the one place of the list)
    response = scene.reader.browser.get(f"/v1/orgs/{costs.org}/market-prices")
    assert (response.status_code, response.json()) == (404, {"error": "not_found"})


def test_who_reads_the_costs(costs: Costs) -> None:
    """Every active member reads the whole organization (ADR-896); a task of a workgroup the caller does not read is
    listed without its state; anyone else, an unknown or a malformed organization is `404 not_found`."""
    scene = costs.scene
    _task, mine = costs.session()
    foreign_task, foreign = costs.session()
    costs.usage(mine, **_delta(10, 100))
    costs.usage(foreign, **_delta(10, 900))
    # the task moves to a workgroup nobody of the scene reads
    costs.execute("UPDATE hub.task SET wg_id = %s WHERE id = %s", new_id(), foreign_task)
    as_reader = costs.overview(scene.reader)
    assert as_reader["totals"]["computed_micro_usd"] == 1000
    readable = {row["task_id"]: row["readable"] for row in as_reader["top_tasks"]}
    assert readable[foreign_task] is False
    assert list(readable.values()).count(True) == 1
    page = costs.person(scene.writer.id, scene.reader)
    hidden = next(row for row in page["tasks"] if row["task_id"] == foreign_task)
    assert not {"state", "status"} & set(hidden)
    assert hidden["computed_micro_usd"] == 900
    shown = next(row for row in page["tasks"] if row["task_id"] != foreign_task)
    assert (shown["state"], shown["status"]) == ("working", "inProgress")
    for response in (
        costs.get(scene.stranger),
        costs.get_person(scene.writer.id, scene.stranger),
    ):
        assert (response.status_code, response.json()) == (404, {"error": "not_found"})
    for org in (new_id(), "not-an-id"):
        response = scene.admin.browser.get(f"/v1/orgs/{org}/costs", extensions={"contract": False})
        assert (response.status_code, response.json()) == (404, {"error": "not_found"})
    response = costs.get_person("not-an-id", contract=False)
    assert (response.status_code, response.json()) == (404, {"error": "not_found"})
    logged = costs.rows(
        "SELECT action, count(*) FROM hub.audit WHERE action IN ('read.org.costs', 'read.org.costs.person')"
        " GROUP BY action ORDER BY action"
    )
    assert [action for action, _count in logged] == ["read.org.costs", "read.org.costs.person"]


@switched_off
def test_switched_off_the_routes_do_not_exist(costs: Costs) -> None:
    """Off (ADR-1010 section 6) both paths answer like unknown paths; the recording goes on."""
    _task, session = costs.session()
    costs.usage(session, **_delta(10, 100))
    assert len(costs.cost_rows(session)) == 1
    for response in (costs.get(contract=False), costs.get_person(costs.scene.writer.id, contract=False)):
        assert (response.status_code, response.json()) == (404, {"error": "not_found"})


def test_every_person_every_task_and_the_pages(costs: Costs, monkeypatch: pytest.MonkeyPatch) -> None:
    scene = costs.scene
    owned = []
    for index, owner in enumerate((scene.writer, scene.writer, scene.writer, scene.admin)):
        task, session = costs.session()
        costs.execute("UPDATE hub.task SET owner_id = %s WHERE id = %s", owner.id, task)
        costs.usage(session, **_delta(10, 100 * (index + 1) if index != 1 else 300))
        owned.append(task)
    monkeypatch.setattr(read, "PEOPLE_OVERVIEW", 1)
    monkeypatch.setattr(read, "TASKS_OVERVIEW", 2)
    body = costs.overview()
    assert ([row["user_id"] for row in body["by_person"]], body["people_more"]) == ([scene.writer.id], 1)
    assert (len(body["top_tasks"]), body["tasks_more"]) == (2, 2)
    assert not {"people_truncated", "tasks_truncated"} & set(body)
    every = costs.overview(people="all", tasks="all")
    assert (len(every["by_person"]), every["people_more"], len(every["top_tasks"]), every["tasks_more"]) == (2, 0, 4, 0)
    monkeypatch.setattr(read, "PEOPLE_MAX", 1)
    monkeypatch.setattr(read, "TASKS_MAX", 3)
    cut = costs.overview(people="all", tasks="all")
    assert (cut["people_truncated"], cut["tasks_truncated"], cut["people_more"], cut["tasks_more"]) == (
        True,
        True,
        1,
        1,
    )
    # the same caps, the default lists (review 1 at 8b32562): more people and tasks than `PEOPLE_MAX` / `TASKS_MAX`,
    # but only `people=all` / `tasks=all` are cut at those caps; the default lists stop at their own length, uncut
    short = costs.overview()
    assert not {"people_truncated", "tasks_truncated"} & set(short)
    assert ([row["user_id"] for row in short["by_person"]], short["people_more"]) == ([scene.writer.id], 1)
    top = [owned[3], min(owned[1], owned[2])]
    assert ([row["task_id"] for row in short["top_tasks"]], short["tasks_more"]) == (top, 2)
    assert short["limits"] == {"people": 1, "tasks": 2, "models": read.MODELS_MAX}
    # the pages of a person's tasks: most computed first, equal figures by the task's ID
    monkeypatch.setattr(read, "PAGE_MAX", 2)
    first = costs.person(scene.writer.id)
    expected = sorted(owned[:3], key=lambda task: (-{owned[0]: 100, owned[1]: 300, owned[2]: 300}[task], task))
    assert [row["task_id"] for row in first["tasks"]] == expected[:2]
    assert first["next"] is not None
    second = costs.person(scene.writer.id, before=first["next"])
    assert ([row["task_id"] for row in second["tasks"]], second["next"]) == (expected[2:], None)
    assert first["totals"] == second["totals"]


@pytest.mark.parametrize(
    ("params", "pointer"),
    [
        ({"period": "90d"}, "/period"),
        ({"from": "2026-11-20T00:00:00.000Z"}, "/from"),
        ({"period": "7d", "to": "2026-11-20T00:00:00.000Z"}, "/to"),
        ({"period": "range"}, "/from"),
        ({"period": "range", "from": "yesterday"}, "/from"),
        ({"period": "range", "from": "2026-11-20T00:00:00.000Z", "to": "soon"}, "/to"),
        ({"period": "range", "from": "2026-11-20T00:00:00.000Z", "to": "2026-11-19T00:00:00.000Z"}, "/to"),
        ({"period": "range", "from": "2026-08-01T00:00:00.000Z", "to": "2026-11-02T00:00:00.000Z"}, "/to"),
        (WEEK_AND_A_MILLISECOND, "/bucket"),
        ({"period": "30d", "bucket": "hour"}, "/bucket"),
        ({"bucket": "week"}, "/bucket"),
        ({"tz": "Mars/Olympus"}, "/tz"),
        ({"people": "some"}, "/people"),
        ({"tasks": "10"}, "/tasks"),
    ],
)
def test_a_period_out_of_form_is_refused(costs: Costs, params: dict[str, str], pointer: str) -> None:
    response = costs.get(contract=False, params=params)
    assert (response.status_code, response.json()) == (
        400,
        {"error": "request_invalid", "detail": {"pointers": [pointer]}},
    )


@pytest.mark.parametrize("before", ["x", "1_2", "a_2_0193000d-0000-7000-8000-00000000000d", "1_2_nouuid"])
def test_a_page_cursor_out_of_form_is_refused(costs: Costs, before: str) -> None:
    response = costs.get_person(costs.scene.writer.id, contract=False, params={"before": before})
    assert (response.status_code, response.json()) == (
        400,
        {"error": "request_invalid", "detail": {"pointers": ["/before"]}},
    )
    with pytest.raises(HubError) as refused:
        read.parse_cursor(before)
    assert refused.value.code == "request_invalid"


def test_recorded_since_without_the_migration_row(costs: Costs, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(read, "MIGRATION", 99_999_999_999_999)
    assert costs.overview()["recorded_since"] is None


def test_the_end_of_the_span_is_excluded(costs: Costs) -> None:
    """`[from, to)` (review 1, defect 2): an hour row starting exactly at `to` and a charge booked exactly at `to` are
    in neither the totals nor any bucket; those just before it are."""
    _task, session = costs.session(model=OPUS)
    ten, eleven, twelve = (datetime(2026, 11, 21, hour, tzinfo=UTC) for hour in (10, 11, 12))
    with costs.hub.pool.connection() as connection, connection.transaction():
        record.add(connection, session, eleven, "tokens", 1, model=OPUS, value=3)
        record.add(connection, session, twelve, "tokens", 1, model=OPUS, value=100)  # starts at `to`
    costs.charge_without_task(5, 10, at=twelve - timedelta(milliseconds=1))
    costs.charge_without_task(700, 10, at=twelve)  # booked at `to`
    body = costs.overview(period="range", bucket="hour", **{"from": format_time(ten), "to": format_time(twelve)})
    assert (body["from"], body["to"]) == (format_time(ten), format_time(twelve))
    assert body["series"]["buckets"] == [format_time(ten), format_time(eleven)]
    assert (body["totals"]["computed_micro_usd"], body["totals"]["real_micro_usd"]) == (3, 5)
    assert body["series"]["computed"]["tokens"] == [0, 3]
    assert body["series"]["real"]["tokens"] == [0, 5]
    assert body["totals"]["without_task"] == {"real_micro_usd": 5, "charges": 1}


def test_the_hub_orders_every_list(costs: Costs, monkeypatch: pytest.MonkeyPatch) -> None:
    """`people_sort`, `tasks_sort` and a person's `sort` (review 2, S): the client orders nothing; every order goes on
    by the computed and real amounts and the ID. Equal computed amounts are ordered by the real amount (defect 10)."""
    scene = costs.scene
    writer, admin = scene.writer.id, scene.admin.id
    owned: list[str] = []
    for owner, value in ((writer, 100), (writer, 300), (writer, 200), (admin, 600)):
        task, session = costs.session()
        costs.execute("UPDATE hub.task SET owner_id = %s WHERE id = %s", owner, task)
        costs.usage(session, **_delta(10, value))
        owned.append(task)
    numbers = {task: int(costs.rows("SELECT number FROM hub.task WHERE id = %s", task)[0][0]) for task in owned}
    # equal computed amounts (600 each), the one with the larger ID has the real amount: it comes first
    later, earlier = sorted((writer, admin), reverse=True)
    task_of = {writer: owned[0], admin: owned[3]}
    costs.charge(costs.rows("SELECT id::text FROM hub.session WHERE task_id = %s", task_of[later])[0][0], 50)
    costs.hub.clock.advance(1)

    def people(**params: str) -> list[str]:
        return [row["user_id"] for row in costs.overview(people="all", **params)["by_person"]]

    def tasks(**params: str) -> list[str]:
        return [row["task_id"] for row in costs.overview(tasks="all", **params)["top_tasks"]]

    assert people() == [later, earlier]
    assert people(people_sort="computed_asc") == [later, earlier]  # equal: the real amount decides, then the ID
    assert people(people_sort="real_asc") == [earlier, later]
    assert people(people_sort="tasks_desc") == [writer, admin]
    assert people(people_sort="tasks_asc") == [admin, writer]
    by_number = sorted(owned, key=numbers.__getitem__)
    assert tasks(tasks_sort="number_asc") == by_number
    assert tasks(tasks_sort="number_desc") == by_number[::-1]
    assert tasks()[:2] == [owned[3], owned[1]]
    assert tasks(tasks_sort="computed_asc")[:3] == [owned[0], owned[2], owned[1]]
    assert tasks(tasks_sort="real_desc")[0] == task_of[later]
    # a person's tasks in pages of the chosen order: the cursor carries the sort value
    monkeypatch.setattr(read, "PAGE_MAX", 2)
    mine = sorted(owned[:3], key=numbers.__getitem__, reverse=True)
    first = costs.person(writer, sort="number_desc")
    assert [row["task_id"] for row in first["tasks"]] == mine[:2]
    second = costs.person(writer, sort="number_desc", before=first["next"])
    assert ([row["task_id"] for row in second["tasks"]], second["next"]) == (mine[2:], None)
    # ascending: the page after the cursor holds the larger values
    rising = costs.person(writer, sort="number_asc")
    assert [row["task_id"] for row in rising["tasks"]] == mine[::-1][:2]
    rest = costs.person(writer, sort="number_asc", before=rising["next"])
    assert ([row["task_id"] for row in rest["tasks"]], rest["next"]) == (mine[::-1][2:], None)
    ascending = costs.person(writer, sort="computed_asc")
    assert [row["computed_micro_usd"] for row in ascending["tasks"]] == sorted(
        row["computed_micro_usd"] for row in ascending["tasks"]
    )
    for route, params, pointer in (
        (costs.get, {"people_sort": "number_asc"}, "/people_sort"),
        (costs.get, {"tasks_sort": "tasks_desc"}, "/tasks_sort"),
        (costs.get, {"tasks_sort": "computed"}, "/tasks_sort"),
    ):
        response = route(contract=False, params=params)
        assert (response.status_code, response.json()["detail"]) == (400, {"pointers": [pointer]})
    response = costs.get_person(writer, contract=False, params={"sort": "computed_sideways"})
    assert (response.status_code, response.json()["detail"]) == (400, {"pointers": ["/sort"]})


def test_the_hub_orders_the_models(costs: Costs) -> None:
    """`models_sort` (the full list of models, C4): computed, real or tokens, either way; the tokens of no known model
    always last; ties by the computed and real amounts (descending), then the model ID."""
    _task, session = costs.session()
    hour = datetime(2026, 11, 21, 11, tzinfo=UTC)
    with costs.hub.pool.connection() as connection, connection.transaction():
        for model, tokens, value in (
            ("alpha/a", 10, 300),
            ("beta/b", 5, 300),
            ("able/c", 50, 100),  # the first ID: only the computed tie-break puts it after alpha and delta
            ("delta/d", 10, 300),
            ("", 900, 1000),  # no model known: the largest, and still last
        ):
            record.add(connection, session, hour, "tokens", tokens, model=model, value=value)
    costs.charge_without_task(50, 7, model="beta/b", at=hour)
    a, b, c, d = "alpha/a", "beta/b", "able/c", "delta/d"

    def models(sort: str | None = None) -> list[str | None]:
        params = {} if sort is None else {"models_sort": sort}
        return [row["model_id"] for row in costs.overview(period="7d", **params)["models"]]

    assert models() == [b, a, d, c, None]
    assert models("computed_desc") == models()
    assert models("computed_asc") == [c, b, a, d, None]
    assert models("real_desc") == [b, a, d, c, None]
    assert models("real_asc") == [a, d, c, b, None]
    assert models("tokens_desc") == [c, a, d, b, None]
    assert models("tokens_asc") == [b, a, d, c, None]
    for wrong in ("number_desc", "tokens", "tokens_sideways"):
        response = costs.get(contract=False, params={"models_sort": wrong})
        assert (response.status_code, response.json()["detail"]) == (400, {"pointers": ["/models_sort"]})
    # a person's models in the same orders (review 2, X c); the charge without a task is no one's real amount there
    writer = costs.scene.writer.id

    def mine(sort: str) -> list[str | None]:
        return [row["model_id"] for row in costs.person(writer, period="7d", models_sort=sort)["models"]]

    assert mine("tokens_desc") == [c, a, d, b, None]
    assert mine("computed_asc") == [c, a, b, d, None]  # no real amount here: equal computed amounts by the ID
    response = costs.get_person(writer, contract=False, params={"models_sort": "number_asc"})
    assert (response.status_code, response.json()["detail"]) == (400, {"pointers": ["/models_sort"]})


def test_ties_across_a_page_border_and_lists_exactly_at_their_cap(
    costs: Costs, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 1, defect 4: one task per page, so every cursor lies on a tie of the sort value. computed_desc with equal
    computed amounts goes on by the real amount; real_desc with equal real amounts by the computed amount; top_tasks
    with equal computed amounts by the real amount; a list exactly as long as its cap is not cut. The amounts are given
    so that each tie-break runs AGAINST the order of the task IDs (review 2, defect 2): the ID, the last tie-break,
    would put every list the other way round."""
    scene = costs.scene
    writer, admin = scene.writer.id, scene.admin.id
    # writer: computed 100 each; the larger the task ID, the larger the real amount (10, 20, 30)
    created = sorted(costs.session() for _ in range(3))
    for (_task, session), real in zip(created, (10, 20, 30), strict=True):
        costs.usage(session, **_delta(10, 100))
        costs.charge(session, real)
    tied_computed = [task for task, _session in reversed(created)]  # real descending = ID descending
    # admin: real 0 each; the larger the task ID, the larger the computed amount (30, 60, 90; below the writer's)
    created = sorted(costs.session() for _ in range(3))
    for (task, session), value in zip(created, (30, 60, 90), strict=True):
        costs.execute("UPDATE hub.task SET owner_id = %s WHERE id = %s", admin, task)
        costs.usage(session, **_delta(10, value))
    tied_real = [task for task, _session in reversed(created)]  # computed descending = ID descending
    assert tied_computed == sorted(tied_computed, reverse=True)
    assert tied_real == sorted(tied_real, reverse=True)
    costs.hub.clock.advance(1)
    monkeypatch.setattr(read, "PAGE_MAX", 1)

    def pages(user: str, sort: str) -> list[str]:
        seen: list[str] = []
        before: str | None = None
        while True:
            params = {"sort": sort} | ({} if before is None else {"before": before})
            body = costs.person(user, **params)
            seen += [row["task_id"] for row in body["tasks"]]
            before = body["next"]
            if before is None:
                return seen

    assert pages(writer, "computed_desc") == tied_computed
    assert pages(writer, "computed_asc") == tied_computed
    assert pages(admin, "real_desc") == tied_real
    assert pages(admin, "real_asc") == tied_real
    # top_tasks: the writer's tasks tie on the computed amount, the real amount orders them
    every = costs.overview(tasks="all", people="all")
    assert [row["task_id"] for row in every["top_tasks"]][:3] == tied_computed
    # exactly at the cap: the whole list, nothing more and nothing cut
    monkeypatch.setattr(read, "TASKS_MAX", 6)
    monkeypatch.setattr(read, "PEOPLE_MAX", 2)
    full = costs.overview(tasks="all", people="all")
    assert (len(full["top_tasks"]), full["tasks_more"], len(full["by_person"]), full["people_more"]) == (6, 0, 2, 0)
    assert not {"tasks_truncated", "people_truncated"} & set(full)


def test_the_form_of_a_cursor_is_checked_before_the_membership(costs: Costs) -> None:
    """03-api.md section 4.11b: a malformed parameter is `400` for anyone (its form tells nothing of the
    organization); a well-formed request of a caller who is no member is `404`."""
    stranger, writer = costs.scene.stranger, costs.scene.writer.id
    malformed = costs.get_person(writer, stranger, contract=False, params={"before": "x"})
    assert (malformed.status_code, malformed.json()["detail"]) == (400, {"pointers": ["/before"]})
    formed = costs.get_person(writer, stranger, params={"before": "1_1_1_0193000d-0000-7000-8000-00000000000d"})
    assert (formed.status_code, formed.json()) == (404, {"error": "not_found"})


def test_the_models_at_and_above_their_cap(costs: Costs, monkeypatch: pytest.MonkeyPatch) -> None:
    """`models_truncated` (review 1, defect 5): exactly `MODELS_MAX` models are the whole list; one more is cut and
    named, in the overview and in a person's answer."""
    monkeypatch.setattr(read, "MODELS_MAX", 2)
    _task, session = costs.session()
    hour = datetime(2026, 11, 21, 11, tzinfo=UTC)

    def add(model: str, value: int) -> None:
        with costs.hub.pool.connection() as connection, connection.transaction():
            record.add(connection, session, hour, "tokens", 1, model=model, value=value)

    add("alpha/a", 30)
    add("beta/b", 20)
    for body in (costs.overview(period="7d"), costs.person(costs.scene.writer.id, period="7d")):
        assert [row["model_id"] for row in body["models"]] == ["alpha/a", "beta/b"]
        assert "models_truncated" not in body
        assert (body["models_count"], body["limits"]["models"]) == (2, 2)
    add("gamma/c", 10)
    for body in (costs.overview(period="7d"), costs.person(costs.scene.writer.id, period="7d")):
        assert [row["model_id"] for row in body["models"]] == ["alpha/a", "beta/b"]
        assert body["models_truncated"] is True
        assert body["models_count"] == 3  # the number of "Show all", from the hub (review 2, X b)


def test_the_answers_name_their_caps(costs: Costs, monkeypatch: pytest.MonkeyPatch) -> None:
    """`limits` (review 2, X a): the caps each answer cut its lists at, so a client copies no constant."""
    for name, value in (("PEOPLE_OVERVIEW", 3), ("PEOPLE_MAX", 30), ("TASKS_OVERVIEW", 4), ("TASKS_MAX", 40)):
        monkeypatch.setattr(read, name, value)
    monkeypatch.setattr(read, "MODELS_MAX", 50)
    monkeypatch.setattr(read, "PAGE_MAX", 5)
    assert costs.overview()["limits"] == {"people": 3, "tasks": 4, "models": 50}
    assert costs.overview(people="all")["limits"] == {"people": 30, "tasks": 4, "models": 50}
    assert costs.overview(tasks="all")["limits"] == {"people": 3, "tasks": 40, "models": 50}
    assert costs.person(costs.scene.writer.id)["limits"] == {"tasks": 5, "models": 50}
    assert costs.overview()["models_count"] == 0


def test_a_price_replaced_at_the_start_of_the_span_is_not_listed(costs: Costs) -> None:
    """`rates.market_prices` (review 1, defect 3): a price whose successor is valid from exactly the span's start was
    never in force in the span."""
    start = datetime(2026, 11, 21, 9, tzinfo=UTC)
    replaced = costs.price("vcpu", "0.036", start - timedelta(hours=1))
    current = costs.price("vcpu", "0.072", start)
    memory = costs.price("memory", "0.0036", start - timedelta(hours=2))  # in force at the start: listed
    body = costs.overview(period="range", **{"from": format_time(start)})
    listed = {entry["price_id"] for entry in body["rates"]["market_prices"]}
    assert listed == {current, memory}
    assert replaced not in listed


def test_a_price_replaced_inside_the_span_is_listed_with_its_successor(costs: Costs) -> None:
    """`rates.market_prices` (Review 1 at 194ec56, defect 2): the price in force at the span's start stays listed when
    its successor starts inside the span; a price that starts after the span's end is not; newest start first."""
    start = datetime(2026, 11, 21, 9, tzinfo=UTC)
    end = start + timedelta(hours=2)
    at_start = costs.price("vcpu", "0.036", start - timedelta(hours=1))
    inside = costs.price("vcpu", "0.072", start + timedelta(hours=1))
    costs.price("vcpu", "0.144", end + timedelta(hours=1))  # after the end: never in force in the span
    body = costs.overview(period="range", **{"from": format_time(start), "to": format_time(end)})  # an admin
    assert [entry["price_id"] for entry in body["rates"]["market_prices"]] == [inside, at_start]
