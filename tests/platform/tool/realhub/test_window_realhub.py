"""The cloud task window against the real hub (ADR-484 decision 5): the prompt the person's paired agent writes is
named by the person's name, as the web app names it, never by the agent's ID (the first real use showed
`member 01a23687 wrote:` - the short ID of the paired agent)."""

from __future__ import annotations

import argparse
import io
from pathlib import Path

from agent_platform import window
from agent_platform.account import Account
from agent_platform.commands import Context

from .support import RealHub, pair, person, run_ok


def test_the_window_names_the_prompt_of_the_paired_agent_by_its_person(real: RealHub, tmp_path: Path) -> None:
    ada = person(real, "Ada")
    pair(real, ada)
    org = str(
        run_ok(ada.tool, "org", "create", "--session-vm-cpus", "4", "--name", "Acme", "--display-name", "Ada Lovelace")[
            "org_id"
        ]
    )
    wg = str(run_ok(ada.tool, "wg", "create", "--session-vm-cpus", "4", "--org", org, "--name", "Research")["wg_id"])
    task = str(run_ok(ada.tool, "task", "create", "--wg", wg, "--text", "Fix the login bug")["task_id"])
    account: Account = Context(ada.tool.env, io.StringIO()).account(argparse.Namespace())
    said: list[str] = []
    local = window.Local({"HOME": str(tmp_path)}, say=said.append, sleep=lambda _seconds: None)
    try:
        window.window_log(account, local, task, rounds=1)
        # the agent wrote its person's profile (`ref` = the user): it is the person's name for every reader of names
        names = account.names(org)
        assert (names.own[account.user_id], names.own_history[account.user_id]) == ("Ada Lovelace", ["Ada Lovelace"])
        assert account.actor not in names.own
        assert account.display_name() == "Ada Lovelace"
    finally:
        account.close()  # its hub client's loop and threads end with the test
    text = "".join(said)
    assert "] Ada Lovelace wrote:\nFix the login bug\n" in text
    # the author is the actor of the paired agent tool (its own ID), named by its person; no ID as an author
    assert account.actor not in text
    assert f"{account.actor[:8]} wrote" not in text
    assert "member " not in text
