"""The order operations table and the command line agree.

Every operation of ``order_ops.OPERATIONS`` is an ``agent order`` subcommand
with exactly the declared flags, and the JSON a read operation prints has
exactly the declared fields and nested keys.
"""

from __future__ import annotations

import json
import uuid

import pytest

from agent_cli import order_ops
from agent_cli.coordinator_checks import CheckValue, record_check
from agent_cli.coordinator_common import coord
from agent_cli.coordinator_orders import reconcile_order_events
from agent_cli.main import main
from agent_cli.order_ops import Operation
from agent_cli.preconditions import CHECKS
from test_coordinator_support import (
    insert_order_intent,
    order_source,
    seed_order_task,
)
from test_order_report import add_lane
from test_orders_cli import device, order  # noqa: F401  (device is a fixture)


OPINION = {
    "result": "change-approach",
    "reasoning": "The same finding returns.",
    "approach": "Use an allowlist.",
    "limit": 2,
    "rounds": 2,
    "agent_id": None,
    "at": "2026-01-01T00:00:00Z",
}
HEAD, BASE = "a" * 40, "b" * 40


def group_names() -> set[str]:
    with pytest.raises(SystemExit) as exc:
        main(["order"])
    text = str(exc.value)
    prefix = "Usage: agent order "
    assert prefix in text
    return set(text.split(prefix, 1)[1].split("|"))


def cli_usage(name: str) -> str:
    with pytest.raises(SystemExit) as exc:
        main(["order", name, "--no-such-flag"])
    return str(exc.value).removeprefix("agent: ")


def problems(operations: tuple[Operation, ...], cli_names: set[str]) -> list[str]:
    names = {operation.name for operation in operations}
    found = [f"{name}: operation of the table is not a subcommand" for name in names - cli_names]
    found += [f"{name}: subcommand is not in the table" for name in cli_names - names]
    return sorted(found)


def nested_problems(operation: Operation, result: dict) -> list[str]:
    found: list[str] = []
    expected_fields = set(operation.fields)
    actual_fields = set(result)
    for field in expected_fields - actual_fields:
        found.append(f"field {field} only in the table")
    for field in actual_fields - expected_fields:
        found.append(f"field {field} only in the result")

    for path, keys in operation.nested:
        value = result
        for segment in path.split("."):
            if value is None:
                break
            if not isinstance(value, dict) or segment not in value:
                found.append(f"nested {path} is missing")
                value = None
                break
            value = value[segment]
        if value is None or value == []:
            continue
        expected = set(keys)
        values = value if isinstance(value, list) else [value]
        if not all(isinstance(item, dict) for item in values):
            found.append(f"nested {path} is not an object or list of objects")
            continue
        for index, item in enumerate(values):
            actual = set(item)
            suffix = f"[{index}]" if isinstance(value, list) else ""
            for key in expected - actual:
                found.append(f"nested {path}{suffix}.{key} only in the table")
            for key in actual - expected:
                found.append(f"nested {path}{suffix}.{key} only in the result")
    return sorted(found)


def seed_order(device) -> str:
    order_id = str(uuid.uuid4())
    task = seed_order_task(
        device.store,
        device.worker,
        order_id,
        phase="ask",
        resume_phase="implement",
        failed_check="round_budget",
        question_text="Round limit reached",
        accepted_at="2026-01-01T00:00:00Z",
        pr_number=42,
        head_sha=HEAD,
        base_sha=BASE,
        source=order_source(
            order_id,
            skipped_checks=[
                {
                    "key": "duplicates_checked",
                    "reason": "none exists",
                    "by": "human-owner",
                    "at": "2026-01-01T00:00:00Z",
                }
            ],
        ),
        round_limit={
            "max_rounds": 2,
            "origin": "submit",
            "model": "driver-a-model",
            "limit": 2,
        },
        round_limit_question={
            "limit": 2,
            "replies": 0,
            "assessment": dict(OPINION),
        },
        change_stats={
            "head": HEAD,
            "base": BASE,
            "total": 1,
            "added": 3,
            "deleted": 1,
            "files": [{"path": "src/a.py", "added": 3, "deleted": 1}],
            "omitted": 0,
        },
    )
    record_check(
        device.store,
        task,
        CHECKS["duplicates_checked"],
        CheckValue(
            "ja",
            "skipped at submit by human-owner: none exists",
            source="human",
        ),
        action="open_draft",
        skip={
            "by": "human-owner",
            "reason": "none exists",
            "at": "2026-01-01T00:00:00Z",
        },
    )
    record_check(
        device.store,
        task,
        CHECKS["round_budget"],
        CheckValue(
            "nein",
            "round 3 exceeds the limit of 2 implementation rounds; "
            "assessment change-approach",
            opinion=dict(OPINION),
        ),
        action="implement",
    )
    check_id = str(uuid.uuid4())
    device.store.write(
        "local_check",
        "insert",
        check_id,
        {
            "id": check_id,
            "task_id": order_id,
            "name": "coordinator-check",
            "command": "/operator/checks --full",
            "result": "pass",
            "output": "ok",
            "ran_at": "2026-01-01T00:00:00Z",
            "head_sha": HEAD,
        },
    )
    add_lane(
        device.store,
        task,
        str(uuid.uuid4()),
        role="reviewer",
        started="2026-01-01T00:00:00Z",
        finished="2026-01-01T00:01:00Z",
        round=1,
    )
    reconcile_order_events(
        device.store,
        device.worker,
        device.store.row("task", order_id),
    )
    event_id = coord(device.store.row("task", order_id))["order"]["checkpoint"]["event_id"]
    insert_order_intent(
        device.store,
        device.worker,
        order_id,
        "reply",
        body="Go on.",
        answers=event_id,
    )
    return order_id


@pytest.mark.no_pg
def test_every_operation_is_a_subcommand() -> None:
    assert problems(order_ops.OPERATIONS, group_names()) == []


@pytest.mark.no_pg
def test_every_parameter_is_a_command_line_flag() -> None:
    for operation in order_ops.OPERATIONS:
        usage = cli_usage(operation.name)
        assert usage.startswith(f"Usage: agent order {operation.name}")
        tokens = {word.strip("[].") for word in usage.split()}
        for param in operation.params:
            assert param.flag in tokens
        assert ("--json" in tokens) == operation.json_flag
        allowed = {param.flag for param in operation.params}
        allowed.update(
            word
            for param in operation.params
            for word in param.meta.split()
            if word.startswith("--")
        )
        if operation.json_flag:
            allowed.add("--json")
        assert {token for token in tokens if token.startswith("--")} <= allowed


def test_read_operations_print_the_declared_fields(device, capsys) -> None:
    order_id = seed_order(device)
    cases = (
        ("list", []),
        ("list", ["--open"]),
        ("show", ["--id", order_id]),
        ("events", []),
        ("events", ["--wake-only", "--unacked"]),
        ("events", ["--after", "2"]),
        ("report", ["--id", order_id]),
    )
    results: dict[str, list[dict]] = {}
    for name, argv in cases:
        order(name, *argv, "--json")
        printed = json.loads(capsys.readouterr().out.strip())
        operation = next(item for item in order_ops.OPERATIONS if item.name == name)
        result = {operation.json_root: printed} if operation.json_root else printed
        assert nested_problems(operation, result) == []
        results.setdefault(name, []).append(result)

    shown = results["show"][0]
    for field in ("last_event", "checkpoint", "last_intent", "round_limit", "assessment"):
        assert isinstance(shown[field], dict)
    for field in ("checks", "overridable_checks", "skipped_checks"):
        assert shown[field]
    assert len(results["events"][0]["events"]) == 3
    assert isinstance(results["events"][0]["events"][-1]["opinion"], dict)
    assert len(results["events"][1]["events"]) == 1
    assert len(results["events"][2]["events"]) == 1
    report = results["report"][0]
    for field in ("rounds", "files", "ci"):
        assert isinstance(report[field], dict)
    assert report["waivers"]
    assert report["files"]["listed"]
    assert report["reviews"]
    assert report["local_checks"]


@pytest.mark.no_pg
def test_the_checks_detect_differences() -> None:
    operations = order_ops.OPERATIONS
    names = {operation.name for operation in operations}
    assert problems(operations, names) == []

    extra = operations + (Operation("extra", "read", (), fields=()),)
    assert problems(extra, names) == ["extra: operation of the table is not a subcommand"]
    without_report = tuple(operation for operation in operations if operation.name != "report")
    assert problems(without_report, names) == ["report: subcommand is not in the table"]

    show = next(operation for operation in operations if operation.name == "show")
    assert "field extra only in the result" in nested_problems(show, {**dict.fromkeys(show.fields), "extra": 1})
    report = next(operation for operation in operations if operation.name == "report")
    result = dict.fromkeys(report.fields)
    del result["ci"]
    assert "field ci only in the table" in nested_problems(report, result)
    events = next(operation for operation in operations if operation.name == "events")
    assert "nested events[0].extra only in the result" in nested_problems(
        events, {"cursor": 0, "events": [{**dict.fromkeys(dict(events.nested)["events"]), "extra": 1}]}
    )
