"""U-HUB-reports (ADR-906 section 7; work package WM-12): `agent-hub reports-reset` - the projection deleted and the
cursor back at the first row, the answer, a configuration error and a database that cannot be reached."""

from __future__ import annotations

import argparse
import json
from typing import Any

import pytest
from psycopg_pool import PoolTimeout

from agent_hub.config import ConfigError
from agent_hub.reports import cli, projection
from tests.platform.hub.reports.support import project
from tests.platform.hub.sprints.support import in_topic, topic
from tests.platform.hub.tasks.support import Desk


def test_the_reset_starts_the_projection_again(
    desk: Desk, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    in_topic(desk, topic(desk), 2)
    project(desk)
    ((rows,),) = desk.rows("SELECT count(*) FROM hub.report_task")
    assert rows >= 2
    monkeypatch.setattr(cli, "load_config", lambda _environ: desk.hub.config)
    monkeypatch.setattr(cli, "CLOCK", [desk.hub.clock])
    assert cli.reset_command(argparse.Namespace()) == 0
    answer = json.loads(capsys.readouterr().out)
    assert answer["reset"] is True
    assert answer["deleted"] >= rows
    assert desk.rows("SELECT count(*) FROM hub.report_task") == [(0,)]
    assert desk.rows("SELECT seq, reached_at FROM hub.report_cursor") == [(0, None)]
    project(desk)
    assert desk.rows("SELECT count(*) FROM hub.report_task") == [(rows,)]


def test_a_configuration_error(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    def refuse(_environ: Any) -> Any:
        raise ConfigError("AGENT_HUB_DATABASE is missing")

    monkeypatch.setattr(cli, "load_config", refuse)
    assert cli.reset_command(argparse.Namespace()) == cli.EXIT_CONFIG
    assert "AGENT_HUB_DATABASE" in capsys.readouterr().err


def test_a_database_out_of_reach(
    desk: Desk, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def unreachable(*_args: Any, **_options: Any) -> Any:
        raise PoolTimeout("no connection")

    monkeypatch.setattr(cli, "load_config", lambda _environ: desk.hub.config)
    monkeypatch.setattr(cli, "open_pool", unreachable)
    assert cli.reset_command(argparse.Namespace()) == cli.EXIT_UNAVAILABLE
    assert "not reachable" in capsys.readouterr().err


def test_a_reset_while_another_runs(
    desk: Desk, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def running(*_args: Any) -> int:
        raise projection.ResetRunning

    monkeypatch.setattr(cli, "load_config", lambda _environ: desk.hub.config)
    monkeypatch.setattr(projection, "reset", running)
    assert cli.reset_command(argparse.Namespace()) == cli.EXIT_RUNNING
    assert "another reports-reset runs" in capsys.readouterr().err


def test_the_command_is_registered() -> None:
    parser = argparse.ArgumentParser()
    cli.register(parser.add_subparsers())
    assert parser.parse_args(["reports-reset"]).handler is cli.reset_command
