"""Driver ids in the texts agent_cli posts to GitHub (ADR-657)."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from agent_cli import conflict_mandate_github, github_act
from agent_cli.driver_ids import PLACEHOLDER, driver_ids, without_driver_ids
from agent_cli.runtime import Completed
from driver_fixtures import write_drivers

pytestmark = pytest.mark.no_pg


def test_the_ids_come_from_the_driver_configuration(tmp_path: Path) -> None:
    write_drivers(tmp_path)
    assert {"driver-a", "driver-b", "driver-c", "driver-d"} <= set(driver_ids(tmp_path))


def test_a_configuration_the_strict_parse_refuses_still_names_its_ids(tmp_path: Path) -> None:
    (tmp_path / "drivers.json").write_text(
        json.dumps({"drivers": {"driver-x": {"unknown": True}, "driver-y": 1}}),
        encoding="utf-8",
    )
    assert driver_ids(tmp_path) == ("driver-x", "driver-y")


@pytest.mark.parametrize(
    "content",
    [None, "not json", "[]", json.dumps({"drivers": []}), json.dumps({"other": 1})],
    ids=("absent", "unreadable", "no-object", "drivers-no-object", "no-drivers"),
)
def test_a_configuration_without_a_drivers_object_names_none(
    tmp_path: Path, content: str | None
) -> None:
    if content is not None:
        (tmp_path / "drivers.json").write_text(content, encoding="utf-8")
    assert driver_ids(tmp_path) == ()


def test_an_id_is_replaced_only_where_it_stands_apart() -> None:
    text = "driver-a, pr_gates_driver-a, driver-ab and xdriver-a stay"
    assert without_driver_ids(("driver-a",), text) == (
        f"{PLACEHOLDER}, pr_gates_{PLACEHOLDER}, driver-ab and xdriver-a stay"
    )


def test_the_longer_id_wins_and_a_replacement_is_not_matched_again() -> None:
    assert without_driver_ids(("tool", "tool-pro", "driver", ""), "tool-pro and tool") == (
        f"{PLACEHOLDER} and {PLACEHOLDER}"
    )


def test_an_id_is_replaced_in_any_case() -> None:
    assert without_driver_ids(("Driver-A",), "DRIVER-A and driver-a failed") == (
        f"{PLACEHOLDER} and {PLACEHOLDER} failed"
    )


def test_the_placeholder_is_plain_text_github_renders() -> None:
    """An unknown HTML tag would be dropped by GitHub's renderer and leave a gap."""
    assert PLACEHOLDER == "[driver]"
    assert "<" not in PLACEHOLDER and ">" not in PLACEHOLDER


def test_without_ids_the_text_stays() -> None:
    assert without_driver_ids((), "driver-a") == "driver-a"


def test_an_activity_sends_its_texts_without_driver_ids(tmp_path: Path) -> None:
    write_drivers(tmp_path)
    store = SimpleNamespace(home=tmp_path, rows=lambda _table: [])
    row = {
        "id": "a1",
        "payload": {"title": "driver-a: fix", "body": "driver-b said no", "number": 7},
    }
    sent = github_act._named_by_placeholder(store, row)  # type: ignore[arg-type]
    assert sent["payload"] == {
        "title": f"{PLACEHOLDER}: fix",
        "body": f"{PLACEHOLDER} said no",
        "number": 7,
    }
    assert row["payload"]["body"] == "driver-b said no"
    no_payload = {"id": "a2", "payload": None}
    assert github_act._named_by_placeholder(store, no_payload) is no_payload  # type: ignore[arg-type]


def test_an_a38_report_is_sent_byte_for_byte(tmp_path: Path) -> None:
    write_drivers(tmp_path)
    store = SimpleNamespace(home=tmp_path, rows=lambda _table: [])
    report = {
        "id": "r1",
        "payload": {
            "body": "job `lint`: `driver-a check --strict`",
            "exact_body": True,
            github_act.A38_REPORT_BINDING_KEY: {"task_id": "t1"},
        },
    }
    assert github_act._named_by_placeholder(store, report) is report  # type: ignore[arg-type]


def test_the_conflicts_worker_posts_its_comment_without_driver_ids(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(conflict_mandate_github, "find_result_comment", lambda *_a, **_k: None)
    sent: list[list[str]] = []

    def runner(argv: list[str]) -> Completed:
        sent.append(argv)
        return Completed(0, "", "")

    assert conflict_mandate_github.post_comment_once(
        runner,
        "example/project",
        7,
        login="worker-bot",
        comment_id=5,
        body="driver-a is refused as implementer provider",
        driver_ids=("driver-a",),
    )
    assert sent[0][-1] == (
        f"body={conflict_mandate_github.result_marker(5)}\n"
        f"{PLACEHOLDER} is refused as implementer provider"
    )
