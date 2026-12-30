"""`agent_platform.displays` (ADR-3794 point 4): which entries among a pull request's checks only show something, from
the hub's answer alone; whatever the hub cannot say names none, with the reason."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import pytest

from agent_cli.git_act import clocks
from agent_cli.pr_lifecycle import DISPLAY_APP
from agent_platform import displays

from .conftest import Tool
from .fakes.pulls import core_pull, index, keep_core
from .hubfake import HubFake, User
from .seeding import assign_device

HEAD = "a" * 40
AT = "2026-12-29T15:00:00.000Z"
TIME = datetime(2026, 12, 29, 15, tzinfo=UTC)
ENTRY = {"kind": "check_run", "name": "due tests", "github_id": 1, "status": "completed", "conclusion": "failure"}
ENTRY |= {"at": AT, "stored_at": AT}
INCOMPLETE = "the hub's answer does not describe a display"


def pull(*names: str, **changes: Any) -> dict[str, Any]:
    entries = [{**ENTRY, "name": name, "github_id": n} for n, name in enumerate(names, 1)]
    found = {"app_id": displays.APP_ID, "read_at": "2026-12-29T15:10:00.000Z", "entries": entries}
    return {"head_sha": HEAD, "displays": found, **changes}


def one(**changes: Any) -> dict[str, Any]:
    """An answer whose one entry has these changes; the value `...` takes a field away."""
    entry = {key: value for key, value in (ENTRY | changes).items() if value is not ...}
    return pull(displays={**pull()["displays"], "entries": [entry]})


def test_the_app_is_the_one_of_the_lifecycle() -> None:
    assert displays.APP_ID == DISPLAY_APP


def test_the_entries_are_known_by_name_state_and_time() -> None:
    answer = pull("due tests", "agent/light-checks", "agent/ci")
    answer["displays"]["entries"] += [
        {**ENTRY, "kind": "status", "name": "a status"},
        {**ENTRY, "name": "test", "status": "in_progress", "conclusion": None},
        {**ENTRY, "name": "twice"},
        {**ENTRY, "name": "Twice", "github_id": 7},
    ]
    answer["checks"] = [
        {"kind": "check_run", "name": "scan", "status": "Completed", "conclusion": "success"},
        {"kind": "status", "name": "build", "status": "pending", "conclusion": None},
        {"kind": "check_run", "name": "lint", "conclusion": "success"},
    ]
    found = displays.of_answer(answer, HEAD.upper(), 0.0)
    # a verdict's name and a commit status are never displays, whatever the answer says, and of two with one name none
    # is known
    assert found.unknown is None
    assert found.entries == {
        ("check_run", "due tests", "completed", "failure", TIME),
        ("check_run", "agent/light-checks", "completed", "failure", TIME),
        ("check_run", "test", "in_progress", "", TIME),
    }
    assert found.checks == {
        ("check_run", "scan", "completed", "success"),
        ("status", "build", "pending", ""),
        ("check_run", "lint", "", "success"),
    }


@pytest.mark.parametrize(
    ("stored", "elapsed", "known"),
    [
        ("2026-12-29T15:09:50.000Z", 0.0, True),
        ("2026-12-29T15:09:50.001Z", 0.0, False),
        ("2026-12-29T15:09:50.000Z", 0.5, False),
        ("2026-12-29T15:09:00.000Z", 50.0, True),
        ("2026-12-29T15:09:00.000Z", 50.5, False),
        ("2026-12-29T15:11:00.000Z", 0.0, False),
    ],
)
def test_a_display_the_caller_s_list_may_not_have_is_unknown(stored: str, elapsed: float, known: bool) -> None:
    """The hub answers at 15:10; the caller began to read GitHub's list `elapsed` seconds before."""
    found = displays.of_answer(one(stored_at=stored), HEAD, elapsed)
    assert bool(found.entries) is known
    assert found.unknown == (None if known else "a display changed only seconds ago")


@pytest.mark.parametrize(
    ("answer", "reason"),
    [
        (pull("due tests", head_sha="b" * 40), "the hub holds another head"),
        (pull(displays=None), "the hub does not know the Apps of this head's checks"),
        ({"head_sha": HEAD}, "the hub does not know the Apps of this head's checks"),
        (pull(displays={"app_id": 777, "entries": []}), "the hub's answer names no known App"),
        (pull(displays={"app_id": displays.APP_ID, "entries": []}), "the hub's answer names no time of its own"),
        (pull(displays={**pull()["displays"], "entries": ["x"]}), INCOMPLETE),
        (pull(displays=[]), "the hub's answer names no known App"),
        *((one(**{key: ...}), INCOMPLETE) for key in ("name", "status", "conclusion", "at", "stored_at")),
        (one(status="in_progress"), INCOMPLETE),  # with a conclusion
        (one(conclusion=None), INCOMPLETE),
    ],
)
def test_an_incomplete_answer_names_none(answer: dict[str, Any], reason: str) -> None:
    assert displays.of_answer(answer, HEAD, 0.0) == displays.Displays(unknown=reason)


def test_the_hub_is_asked_for_the_pull_request(tool: Tool, hub: HubFake, account: User) -> None:
    org, _wg, _device = assign_device(tool, hub, account)
    assert displays.read("Octo/Repo", 5, HEAD, clocks(), tool.env).unknown == "the hub does not keep this repository"
    keep_core(hub, org, "Octo/Repo")
    assert displays.read("Octo/Repo", 5, HEAD, clocks(), tool.env).unknown == "the hub holds no such pull request"
    core_pull(hub, org, "Octo/Repo", 5, displays=pull("due tests")["displays"])
    known = displays.Displays(frozenset({("check_run", "due tests", "completed", "failure", TIME)}))
    assert displays.read("Octo/Repo", 5, HEAD, clocks(), tool.env) == known
    # the caller read GitHub's list ten minutes before the hub answered, by either clock: the first one may have stood
    # still while the computer slept, and the second one may have been set back
    monotonic, wall = clocks()
    for started in ((monotonic - 600, wall), (monotonic, wall - 600), (monotonic - 600, wall + 600)):
        assert not displays.read("Octo/Repo", 5, HEAD, started, tool.env).entries
    assert index(hub).core_reads[-8:] == ["summary", "pull"] * 4


def test_without_an_account_none_is_known(tool: Tool) -> None:
    found = displays.read("Octo/Repo", 5, HEAD, clocks(), tool.env)
    assert (found.entries, found.checks) == (frozenset(), frozenset())
    assert str(found.unknown).startswith("the hub was not asked: ")
