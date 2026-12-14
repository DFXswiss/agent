"""`pr auto-fix` and the link's `auto_fix` against the real hub (ADR-1088 sections 1, 7 and 10,
contracts/changes/PR-AUTO-FIX.md): with the feature on, a person switches the auto-fix of a linked pull request off and
on through `agent_hub`'s own route and the link reads carry the hub's answer; with every feature off, the
command ends with the sentence before any request to the route and a link carries no `auto_fix`."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest

from agent_hub import features
from agent_platform import autofix
from tests.platform import feature_switches
from tests.platform.hub.conftest import HubDatabase

from .support import Person, RealHub, pair, person, real_hub, run_ok

ADDRESS = "https://github.com/Octo-Org/Login.Service/pull/42"


@pytest.fixture
def real_off(migrated_db: HubDatabase, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[RealHub]:
    """The real hub with every feature off (`feature_switches.all_off`, whatever the shipped file says)."""
    monkeypatch.setattr(features, "switches", feature_switches.all_off)
    with real_hub(migrated_db, tmp_path) as served:
        yield served


def linked(real: RealHub) -> tuple[Person, str, str]:
    """`(Ada, wg, task)`: a paired person with a task the pull request `ADDRESS` is linked to."""
    ada = person(real, "Ada")
    pair(real, ada)
    org = str(run_ok(ada.tool, "org", "create", "--name", "Acme", "--display-name", "Ada")["org_id"])
    wg = str(run_ok(ada.tool, "wg", "create", "--org", org, "--name", "Research")["wg_id"])
    task = str(run_ok(ada.tool, "task", "create", "--wg", wg, "--text", "Fix the login bug")["task_id"])
    run_ok(ada.tool, "pr", "link", ADDRESS, "--task", task)
    return ada, wg, task


def test_a_person_switches_the_auto_fix_of_a_pull_request(real: RealHub) -> None:
    ada, wg, task = linked(real)
    tool = ada.tool
    shown = run_ok(tool, "pr", "list", "--wg", wg, "--no-status")["links"][0]
    assert autofix.valid_auto_fix(shown["auto_fix"])
    assert (shown["auto_fix"]["setting"], shown["auto_fix"]["state"], shown["auto_fix_step"]) == ("on", "idle", None)
    assert shown["auto_fix_line"].startswith("Auto-fix: on")
    current = run_ok(tool, "pr", "auto-fix", ADDRESS)
    assert (current["set"], current["links"][0]["task_id"], current["links"][0]["auto_fix"]) == (
        False,
        task,
        shown["auto_fix"],
    )
    off = run_ok(tool, "pr", "auto-fix", ADDRESS, "off")["links"][0]
    assert (off["auto_fix"]["setting"], off["auto_fix"]["effective"], off["auto_fix_line"]) == (
        "off",
        False,
        "Auto-fix: off",
    )
    with real.harness.pool.connection() as connection:
        stored = connection.execute("SELECT setting FROM hub.pr_link_auto_fix WHERE wg_id = %s", (wg,)).fetchall()
    assert [row[0] for row in stored] == ["off"]
    listed = run_ok(tool, "pr", "list", "--wg", wg, "--no-status")["links"]
    assert [item["auto_fix"]["setting"] for item in listed] == ["off"]
    on = run_ok(tool, "pr", "auto-fix", "octo-org/login.service#42", "on")["links"][0]
    assert on["auto_fix"]["setting"] == "on"
    assert run_ok(tool, "pr", "auto-fix", ADDRESS)["links"][0]["auto_fix"]["setting"] == "on"


def test_with_the_feature_off_nothing_of_it_exists(real_off: RealHub) -> None:
    ada, wg, _task = linked(real_off)
    tool = ada.tool
    for shown in (
        run_ok(tool, "pr", "show", ADDRESS, "--no-status")["links"][0],
        run_ok(tool, "pr", "list", "--wg", wg, "--no-status")["links"][0],
    ):
        assert (shown["auto_fix"], shown["auto_fix_line"], shown["auto_fix_step"]) == (None, None, None)
    code, refused = tool.run("pr", "auto-fix", ADDRESS, "off")
    assert (code, refused["error"], refused["reason"]) == (1, "hub_refused", autofix.SWITCHED_OFF)
    with real_off.harness.pool.connection() as connection:
        stored = connection.execute("SELECT count(*) FROM hub.pr_link_auto_fix WHERE wg_id = %s", (wg,)).fetchone()
    assert stored == (0,)
