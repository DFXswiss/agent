"""`pr auto-fix` and the link's `pull_id` and `auto_fix` against the real hub (ADR-1088 sections 1, 7, 10 and 13): the
setting is one per pull request of the hub's central state, which this pull request does not wire yet (ADR-1088 "How
it lands"), so a linked pull request carries no `pull_id` and `pr auto-fix` ends as `auto_fix_not_kept` with the
feature on; with every feature off the command ends with the sentence before any other request and a link carries
neither field."""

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


def test_a_pull_request_the_hub_keeps_no_state_of_has_no_setting(real: RealHub) -> None:
    ada, wg, _task = linked(real)
    tool = ada.tool
    shown = run_ok(tool, "pr", "list", "--wg", wg, "--no-status")["links"][0]
    assert shown["pull_id"] is None
    if shown["auto_fix"] is not None:
        assert autofix.valid_auto_fix(shown["auto_fix"])
    for args in ((), ("off",)):
        code, refused = tool.run("pr", "auto-fix", ADDRESS, *args)
        assert (code, refused["error"], refused["reason"]) == (1, "hub_refused", autofix.NOT_KEPT)


def test_with_the_feature_off_nothing_of_it_exists(real_off: RealHub) -> None:
    ada, wg, _task = linked(real_off)
    tool = ada.tool
    for shown in (
        run_ok(tool, "pr", "show", ADDRESS, "--no-status")["links"][0],
        run_ok(tool, "pr", "list", "--wg", wg, "--no-status")["links"][0],
    ):
        assert (shown["pull_id"], shown["auto_fix"], shown["auto_fix_line"], shown["auto_fix_step"]) == (
            None,
            None,
            None,
            None,
        )
    code, refused = tool.run("pr", "auto-fix", ADDRESS, "off")
    assert (code, refused["error"], refused["reason"]) == (1, "hub_refused", autofix.SWITCHED_OFF)
