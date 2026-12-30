"""`pr show`, `pr list` and `pr auto-fix` against the real hub (ADR-1088 sections 1, 7, 10 and 13): the auto-fix of a
pull request is read and set by repository and number through `agent_hub`'s own routes, over a pull request of the
hub's central state (ADR-1137: rows of `hub.core_repo`, `hub.core_pull` and `hub.core_pull_task`). A pull request the
central state does not hold reads null and is not set (`auto_fix_not_kept`); with every feature off nothing of it is
read and the command ends with the sentence before any request to the routes."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path

import pytest

from agent_hub import features
from agent_hub.autofix import pulls as port
from agent_hub.crypto.ids import uuid7
from agent_platform import autofix
from tests.platform import feature_switches
from tests.platform.hub.conftest import HubDatabase

from .support import Person, RealHub, pair, person, real_hub, run_ok

ADDRESS = "https://github.com/Octo-Org/Login.Service/pull/42"
OTHER = "Octo-Org/Login.Service#43"
"""A linked pull request the central state does not hold."""


@pytest.fixture(autouse=True)
def central() -> Iterator[None]:
    """ADR-1137's tables bound, as at the hub's start."""
    port.bind_default()
    yield
    port.bind_default()


@pytest.fixture
def real_off(migrated_db: HubDatabase, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[RealHub]:
    """The real hub with every feature off (`feature_switches.all_off`, whatever the shipped file says)."""
    monkeypatch.setattr(features, "switches", feature_switches.all_off)
    with real_hub(migrated_db, tmp_path) as served:
        yield served


def linked(real: RealHub) -> tuple[Person, str, str, str]:
    """`(Ada, org, wg, task)`: a paired person with a task the pull requests `ADDRESS` and `OTHER` are linked to."""
    ada = person(real, "Ada")
    pair(real, ada)
    org = str(
        run_ok(ada.tool, "org", "create", "--session-vm-cpus", "4", "--name", "Acme", "--display-name", "Ada")["org_id"]
    )
    wg = str(run_ok(ada.tool, "wg", "create", "--session-vm-cpus", "4", "--org", org, "--name", "Research")["wg_id"])
    task = str(run_ok(ada.tool, "task", "create", "--wg", wg, "--text", "Fix the login bug")["task_id"])
    run_ok(ada.tool, "pr", "link", ADDRESS, "--task", task)
    run_ok(ada.tool, "pr", "link", OTHER, "--task", task)
    return ada, org, wg, task


def hold(real: RealHub, org: str, task: str) -> None:
    """The central state holds `octo-org/login.service#42` of the organization, linked to `task` (ADR-1137)."""
    now = datetime.now(UTC)
    repo = uuid7()
    with real.harness.pool.connection() as connection, connection.transaction():
        connection.execute(
            "INSERT INTO hub.core_repo (id, org_id, full_name, github_id, listed_at, reader, reconcile_seconds)"
            " VALUES (%s, %s, 'octo-org/login.service', 1001, %s, 'ok', 60)",
            (repo, org, now),
        )
        connection.execute(
            "INSERT INTO hub.core_pull (id, org_id, repo_id, number, title, author, draft, state, base, head, head_sha,"
            " created_at, updated_at, mergeable, mergeable_head_sha, mergeable_base_sha, mergeable_current, class,"
            " counted, merge_ready, release, read_at, written_by) VALUES (%s, %s, %s, 42, 'A change', 'someone',"
            " false, 'open', 'develop', 'feature/x', %s, %s, %s, 'clean', %s, %s, true, 'waiting', true, false, false,"
            " %s, 'reconcile')",
            (uuid7(), org, repo, "1" * 40, now, now, "1" * 40, "a" * 40, now),
        )
        connection.execute(
            "INSERT INTO hub.core_pull_task (id, org_id, repo_id, number, task_id, operation_id, role, source, at)"
            " VALUES (%s, %s, %s, 42, %s, %s, 'created', 'operation', %s)",
            (uuid7(), org, repo, task, uuid7(), now),
        )


def test_a_person_reads_and_switches_the_auto_fix_of_a_pull_request(real: RealHub) -> None:
    ada, org, wg, task = linked(real)
    tool = ada.tool
    hold(real, org, task)
    # every link: plain `pr list` leaves out those whose state the hub does not know (PULLS-LINK-STATES), as #43
    listed = run_ok(tool, "pr", "list", "--wg", wg, "--all", "--no-status")
    by_number = {item["number"]: item for item in listed["links"]}
    assert (listed["auto_fix_error"], listed["auto_fix_unverified"]) == (None, 0)
    held = by_number[42]
    assert autofix.valid_auto_fix(held["auto_fix"])
    assert (held["auto_fix"]["setting"], held["auto_fix"]["effective"]) == ("on", True)
    assert held["auto_fix_line"].startswith("Auto-fix: on")
    # the pull request the central state does not hold reads null
    assert (by_number[43]["auto_fix"], by_number[43]["auto_fix_line"], by_number[43]["auto_fix_step"]) == (
        None,
        None,
        None,
    )
    shown = run_ok(tool, "pr", "show", ADDRESS, "--no-status")
    assert (shown["auto_fix"], shown["links"][0]["auto_fix"]) == (held["auto_fix"], held["auto_fix"])
    current = run_ok(tool, "pr", "auto-fix", ADDRESS)
    assert (
        current["set"],
        current["pulls"][0]["org_id"],
        current["pulls"][0]["pull"],
        current["links"][0]["task_id"],
    ) == (
        False,
        org,
        "octo-org/login.service#42",
        task,
    )
    off = run_ok(tool, "pr", "auto-fix", ADDRESS, "off")["pulls"][0]
    assert (off["auto_fix"]["setting"], off["auto_fix"]["effective"], off["auto_fix_line"]) == (
        "off",
        False,
        "Auto-fix: off",
    )
    with real.harness.pool.connection() as connection:
        stored = connection.execute(
            "SELECT setting, set_by FROM hub.pr_fix_setting WHERE org_id = %s", (org,)
        ).fetchall()
    assert [(row[0], str(row[1])) for row in stored] == [("off", str(ada.actor.id))]
    assert run_ok(tool, "pr", "show", ADDRESS, "--no-status")["auto_fix"]["setting"] == "off"
    on = run_ok(tool, "pr", "auto-fix", "octo-org/login.service#42", "on")["pulls"][0]
    assert on["auto_fix"]["setting"] == "on"
    listed = run_ok(tool, "pr", "list", "--wg", wg, "--all", "--no-status")["links"]
    assert [item["auto_fix"]["setting"] for item in listed if item["number"] == 42] == ["on"]
    # the pull request the central state does not hold: read null, set 404 - both auto_fix_not_kept
    for args in ((), ("off",)):
        code, refused = tool.run("pr", "auto-fix", OTHER, *args)
        assert (code, refused["error"], refused["reason"]) == (1, "hub_refused", autofix.NOT_KEPT), args


def test_with_the_feature_off_nothing_of_it_exists(real_off: RealHub) -> None:
    ada, org, wg, task = linked(real_off)
    tool = ada.tool
    hold(real_off, org, task)
    shown = run_ok(tool, "pr", "show", ADDRESS, "--no-status")
    listed = run_ok(tool, "pr", "list", "--wg", wg, "--all", "--no-status")["links"]
    assert len(listed) == 2
    for item in (shown, shown["links"][0], *listed):
        assert (item["auto_fix"], item["auto_fix_line"], item["auto_fix_step"]) == (None, None, None)
    code, refused = tool.run("pr", "auto-fix", ADDRESS, "off")
    assert (code, refused["error"], refused["reason"]) == (1, "hub_refused", autofix.SWITCHED_OFF)
    with real_off.harness.pool.connection() as connection:
        stored = connection.execute("SELECT count(*) FROM hub.pr_fix_setting WHERE org_id = %s", (org,)).fetchone()
    assert stored == (0,)
