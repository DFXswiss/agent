"""The CLI of the database area: `register(subparsers)` (ADR-027 section 4), `python -m agent_hub.db migrate` and its
`--plan [--list]` (ADR-504 section 9)."""

from __future__ import annotations

import argparse
import importlib
import os
import subprocess
import sys

import pytest

from agent_hub.db import cli
from agent_hub.db.migrate import load_migrations
from tests.platform.hub.conftest import HubDatabase


def test_register_adds_migrate_with_a_handler() -> None:
    parser = argparse.ArgumentParser()
    cli.register(parser.add_subparsers(dest="command", required=True))
    args = parser.parse_args(["migrate"])
    assert args.handler is cli.migrate_command


def test_main_prints_one_line_on_stdout(
    hub_db: HubDatabase, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    for name, value in hub_db.migrate_env().items():
        monkeypatch.setenv(name, value)
    assert cli.main(["migrate"]) == 0
    assert cli.main(["migrate"]) == 0
    captured = capsys.readouterr()
    count = len(load_migrations())
    assert captured.out == f"applied {count}\nunchanged {count}\n"
    assert captured.err == ""


def test_main_prints_a_failure_on_stderr(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.delenv("AGENT_HUB_OWNER_DATABASE", raising=False)
    assert cli.main(["migrate"]) == 1
    captured = capsys.readouterr()
    assert (captured.out, captured.err) == ("", "failed config\n")


def test_main_requires_a_command(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as caught:
        cli.main([])
    assert caught.value.code == 2
    capsys.readouterr()


def test_module_entry_point(hub_db: HubDatabase) -> None:
    environ = {**os.environ, **hub_db.migrate_env()}
    result = subprocess.run(
        [sys.executable, "-m", "agent_hub.db", "migrate"], env=environ, capture_output=True, text=True, check=False
    )
    assert (result.returncode, result.stdout, result.stderr) == (0, f"applied {len(load_migrations())}\n", "")


def test_module_main_is_the_cli_main() -> None:
    module = importlib.import_module("agent_hub.db.__main__")
    assert module.main is cli.main


def test_the_plan_reads_only_and_lists_on_request(
    hub_db: HubDatabase, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """ADR-504 section 9: `agent-hub migrate --plan [--list]` prints the applied and the pending migrations."""
    for name, value in hub_db.migrate_env().items():
        monkeypatch.setenv(name, value)
    count = len(load_migrations())
    assert cli.main(["migrate", "--plan"]) == 0
    assert cli.main(["migrate"]) == 0
    assert cli.main(["migrate", "--plan", "--list"]) == 0
    assert capsys.readouterr().out == f"plan 0 {count}\napplied {count}\nplan {count} 0\n"
    assert cli.main(["migrate", "--list"]) == 2
    assert capsys.readouterr().err == "--list goes with --plan\n"
    monkeypatch.delenv("AGENT_HUB_OWNER_DATABASE")
    assert cli.main(["migrate", "--plan"]) == 1
    assert capsys.readouterr().err == "failed config\n"
