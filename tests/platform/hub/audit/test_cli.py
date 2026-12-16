"""`agent-hub audit verify`: the operator's check of the global audit chain and the newest checkpoint (03-api.md
section 4.11 verification, 07-testing.md section 2.1 "hub audit chain verifies" at the end of every E2E run)."""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from datetime import UTC, datetime
from typing import Any

import psycopg
import pytest

from agent_hub import cli as hub_cli
from agent_hub.audit import cli
from agent_hub.audit.chain import AuditRow, append_audit
from agent_hub.audit.checkpoint import write_checkpoint
from agent_hub.config import load_config
from tests.platform.hub.conftest import HubDatabase, hub_environ

ROW = AuditRow(at=datetime(2026, 11, 22, 7, 0, tzinfo=UTC), actor_kind="hub", action="read.me", result="ok")


def _set_env(monkeypatch: pytest.MonkeyPatch, environ: dict[str, str]) -> None:
    for name in [name for name in os.environ if name.startswith("AGENT_HUB_") and "TEST" not in name]:
        monkeypatch.delenv(name)
    for name, value in environ.items():
        monkeypatch.setenv(name, value)


def _verify(capsys: pytest.CaptureFixture[str]) -> tuple[int, dict[str, Any], str]:
    code = hub_cli.main(["audit", "verify"])
    captured = capsys.readouterr()
    return code, json.loads(captured.out) if captured.out else {}, captured.err


def test_register_adds_audit_verify_with_a_handler() -> None:
    parser = argparse.ArgumentParser()
    cli.register(parser.add_subparsers(dest="command", required=True))
    args = parser.parse_args(["audit", "verify"])
    assert args.handler is cli.verify_command


def test_audit_without_a_subcommand_is_refused(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as caught:
        hub_cli.main(["audit"])
    assert caught.value.code == 2
    capsys.readouterr()


def test_an_empty_audit_verifies(
    migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _set_env(monkeypatch, hub_environ(migrated_db))
    assert _verify(capsys) == (
        0,
        {"ok": True, "head": {"seq": 0, "hash": "0" * 64}, "checkpoint": None, "proof": "full", "anchor": None},
        "",
    )


def test_rows_and_a_checkpoint_verify(
    migrated_db: HubDatabase,
    writer: psycopg.Connection[Any],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    environ = hub_environ(migrated_db)
    stored = [append_audit(writer, ROW) for _ in range(3)]
    checkpoint = write_checkpoint(writer, load_config(environ).signer(), datetime(2026, 11, 22, 8, 0, tzinfo=UTC))
    assert checkpoint is not None
    _set_env(monkeypatch, environ)
    code, result, err = _verify(capsys)
    assert (code, err, result["ok"]) == (0, "", True)
    assert result["head"] == {"seq": 3, "hash": stored[-1].hash}
    assert result["checkpoint"]["seq"] == 3


def test_a_tampered_row_fails(
    migrated_db: HubDatabase,
    writer: psycopg.Connection[Any],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    for _ in range(2):
        append_audit(writer, ROW)
    with migrated_db.admin() as admin:
        admin.execute("ALTER TABLE hub.audit DISABLE TRIGGER audit_no_change")
        admin.execute("UPDATE hub.audit SET result = 'denied' WHERE seq = 1")
    _set_env(monkeypatch, hub_environ(migrated_db))
    code, result, err = _verify(capsys)
    assert (code, result["ok"], result["head"]["seq"]) == (cli.EXIT_BROKEN, False, 2)
    assert err == "agent-hub: the audit chain does not verify\n"


def test_a_configuration_error_names_the_variable(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _set_env(monkeypatch, hub_environ(AGENT_HUB_SIGNING_KEY="secret-value"))
    code, result, err = _verify(capsys)
    assert (code, result) == (hub_cli.EXIT_CONFIG, {})
    assert "AGENT_HUB_SIGNING_KEY" in err
    assert "secret-value" not in err


def test_the_main_cli_discovers_the_command(migrated_db: HubDatabase) -> None:
    environ = {
        **{name: value for name, value in os.environ.items() if not name.startswith("AGENT_HUB_")},
        **hub_environ(migrated_db),
    }
    done = subprocess.run(
        [sys.executable, "-m", "agent_hub", "audit", "verify"], env=environ, capture_output=True, text=True, check=False
    )
    assert (done.returncode, done.stderr) == (0, "")
    assert json.loads(done.stdout)["ok"] is True


def test_an_unreachable_database_is_not_reported_as_a_broken_chain(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    unreachable = "postgresql://writer:" + "0" * 64 + "@127.0.0.1:9/hub?sslmode=disable"
    _set_env(monkeypatch, hub_environ(AGENT_HUB_DATABASE=unreachable))
    monkeypatch.setattr(cli, "CONNECT_TIMEOUT_SECONDS", 0.5)
    code, result, err = _verify(capsys)
    assert (code, result) == (cli.EXIT_UNAVAILABLE, {})
    assert err == "agent-hub: the hub database is not reachable\n"
    assert "0" * 64 not in err


# --- prune-reads (ADR-063 addendum of 2026-12-15) ---------------------------------------------------------------------

OLD = datetime(2026, 12, 13, 9, 0, tzinfo=UTC)
NOW = datetime(2026, 12, 15, 14, 0, tzinfo=UTC)
PRD_URL = "https://hub.example.com"
"""A public URL of the production environment (`agent_hub.features.environment_of`): `--apply` runs only there."""


def _prune(capsys: pytest.CaptureFixture[str], *args: str) -> tuple[int, list[dict[str, Any]], str]:
    code = hub_cli.main(["audit", "prune-reads", *args])
    captured = capsys.readouterr()
    return code, [json.loads(text) for text in captured.out.splitlines()], captured.err


def _legacy(writer: psycopg.Connection[Any]) -> None:
    for action in ("read.me", "read.device.pull", "read.device.pull", "read.me"):
        append_audit(writer, AuditRow(at=OLD, actor_kind="hub", action=action, result="ok"))


def test_register_adds_prune_reads_with_a_handler() -> None:
    parser = argparse.ArgumentParser()
    cli.register(parser.add_subparsers(dest="command", required=True))
    args = parser.parse_args(["audit", "prune-reads", "--apply", "--batch", "7"])
    assert (args.handler, args.apply, args.batch) == (cli.prune_command, True, 7)
    assert parser.parse_args(["audit", "prune-reads"]).apply is False


@pytest.mark.parametrize("batch", ["0", "100001", "x", "²"])
def test_prune_reads_checks_the_batch(batch: str, capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as caught:
        hub_cli.main(["audit", "prune-reads", "--batch", batch])
    assert caught.value.code == 2
    assert "from 1 to 100000" in capsys.readouterr().err


def test_prune_reads_dry_run_then_apply_then_verify(
    migrated_db: HubDatabase,
    writer: psycopg.Connection[Any],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _legacy(writer)
    environ = hub_environ(migrated_db, AGENT_HUB_PUBLIC_URL=PRD_URL)
    _set_env(monkeypatch, environ)
    code, lines, err = _prune(capsys)
    assert (code, err) == (0, "")
    assert lines[0] == {
        "action": "read.device.pull",
        "before": "2026-12-14T23:32:57.000Z",
        "rows": 2,
        "first_seq": 2,
        "last_seq": 3,
        "bytes": lines[0]["bytes"],
    }
    assert [line["rows"] for line in lines[1:3]] == [0, 0]
    assert lines[3] == {"anchor": None, "apply": False}
    # the dry run removed nothing
    assert _verify(capsys)[1]["proof"] == "full"
    monkeypatch.setattr(cli, "CLOCK", [lambda: NOW])
    monkeypatch.setenv("AGENT_HUB_OWNER_DATABASE", migrated_db.owner_url)
    code, lines, err = _prune(capsys, "--apply", "--batch", "1")
    assert (code, err) == (0, "")
    assert lines[0]["created"] is True
    anchor = lines[0]["anchor"]
    assert (anchor["seq"], anchor["kept"], anchor["removed"], anchor["published_at"]) == (
        4,
        2,
        2,
        "2026-12-15T14:00:00.000Z",
    )
    code, again, err = _prune(capsys, "--apply")
    assert (code, again, err) == (0, [{"anchor": anchor, "created": False}], "")
    monkeypatch.delenv("AGENT_HUB_OWNER_DATABASE")
    code, lines, err = _prune(capsys)
    assert lines[-1] == {"anchor": anchor, "apply": False}
    code, result, err = _verify(capsys)
    assert (code, result["ok"], result["proof"], result["anchor"]) == (0, True, "from_anchor", anchor)
    assert err == (
        "agent-hub: the audit chain is proven without a gap from its anchor at seq 4 on; before the anchor it is"
        " provable only up to the anchor (2 rows removed by the owner's decision of 2026-12-15, ADR-063)\n"
    )


def test_prune_reads_with_nothing_to_remove_writes_no_anchor(
    migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    environ = hub_environ(migrated_db, AGENT_HUB_PUBLIC_URL=PRD_URL)
    _set_env(monkeypatch, {**environ, "AGENT_HUB_OWNER_DATABASE": migrated_db.owner_url})
    assert _prune(capsys, "--apply") == (0, [{"anchor": None, "created": False}], "")


@pytest.mark.parametrize(
    ("url", "environment"),
    [("https://dev-hub.example.com", "dev"), ("https://stg-hub.example.com", "stg"), (None, "local")],
)
def test_prune_reads_applies_only_on_the_production_hub(
    url: str | None,
    environment: str,
    *,
    migrated_db: HubDatabase,
    writer: psycopg.Connection[Any],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _legacy(writer)
    environ = hub_environ(migrated_db) if url is None else hub_environ(migrated_db, AGENT_HUB_PUBLIC_URL=url)
    _set_env(monkeypatch, {**environ, "AGENT_HUB_OWNER_DATABASE": migrated_db.owner_url})
    code, lines, err = _prune(capsys, "--apply")
    assert (code, lines) == (cli.EXIT_CONFIG, [])
    assert err == (
        f"agent-hub: prune-reads --apply runs only on the production hub (this hub is {environment});"
        " nothing was removed\n"
    )
    assert writer.execute("SELECT count(*) FROM hub.audit").fetchone() == (4,)
    # the dry run reads there as everywhere
    code, lines, err = _prune(capsys)
    assert (code, err, lines[0]["rows"]) == (0, "", 2)


def test_prune_reads_refuses_a_broken_chain(
    migrated_db: HubDatabase,
    writer: psycopg.Connection[Any],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _legacy(writer)
    with migrated_db.admin() as admin:
        admin.execute("ALTER TABLE hub.audit DISABLE TRIGGER audit_no_change")
        admin.execute("UPDATE hub.audit SET result = 'denied' WHERE seq = 3")
    environ = hub_environ(migrated_db, AGENT_HUB_PUBLIC_URL=PRD_URL)
    _set_env(monkeypatch, {**environ, "AGENT_HUB_OWNER_DATABASE": migrated_db.owner_url})
    code, lines, err = _prune(capsys, "--apply")
    assert (code, lines) == (cli.EXIT_BROKEN, [])
    assert err == "agent-hub: the audit chain does not verify at seq 3; nothing was removed\n"
    assert writer.execute("SELECT count(*) FROM hub.audit").fetchone() == (4,)


def test_prune_reads_configuration_errors(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    _set_env(monkeypatch, hub_environ(AGENT_HUB_SIGNING_KEY="secret-value"))
    code, lines, err = _prune(capsys)
    assert (code, lines) == (cli.EXIT_CONFIG, [])
    assert "AGENT_HUB_SIGNING_KEY" in err
    assert "secret-value" not in err
    _set_env(monkeypatch, hub_environ(AGENT_HUB_PUBLIC_URL=PRD_URL))
    code, lines, err = _prune(capsys, "--apply")  # the owner's connection string is missing
    assert (code, lines, err) == (
        cli.EXIT_CONFIG,
        [],
        "agent-hub: AGENT_HUB_OWNER_DATABASE must be the owner's connection string\n",
    )


def test_prune_reads_on_an_unreachable_database(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    unreachable = "postgresql://writer:" + "0" * 64 + "@127.0.0.1:9/hub?sslmode=disable"
    _set_env(monkeypatch, hub_environ(AGENT_HUB_DATABASE=unreachable))
    monkeypatch.setattr(cli, "CONNECT_TIMEOUT_SECONDS", 0.5)
    assert _prune(capsys) == (cli.EXIT_UNAVAILABLE, [], "agent-hub: the hub database is not reachable\n")
