"""`agent-platform rules show|set|clear|sync` and the rules round of `claude watch` (ADR-344 section 7, rule E-48).

The rules are the user's `personal_rules` record at the hub fake, sealed under the user's `CK`; the local file is
`rules/agent-dfx-swiss.md` in the tool's Claude Code configuration directory (`CLAUDE_CONFIG_DIR`)."""

from __future__ import annotations

import os
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from agent_platform import claude, credentials, rules
from agent_platform.account import Account
from agent_platform.commands import MAX_STDIN
from agent_platform.errors import PlatformError
from agent_platform.resign import REPAIR, Resigner
from agent_platform.state import Home
from agent_runner.crypto.credential import open_credential
from agent_runner.crypto.encoding import parse_json
from agent_runner.crypto.ids import uuid7

from .conftest import Tool
from .hubfake import HubFake, User
from .test_credkey import seal

TEXT = "# Mine\n\n- Answer in German.\n"


def local_file(tool: Tool) -> Path:
    return Path(tool.env["CLAUDE_CONFIG_DIR"]) / "rules" / rules.FILE_NAME


def stored_text(hub: HubFake, user: User) -> str:
    record = hub.credentials[(user.id, rules.KIND)]["record"]
    body = parse_json(open_credential(user.cred_keys[record["header"]["epoch"]], record, user.identity.sig_public()))
    assert isinstance(body, dict)
    return str(body["text"])


def test_set_show_and_clear(tool: Tool, hub: HubFake, account: User) -> None:
    assert tool.run("rules", "show")[1] == {"ok": True, "status": "none", "text": None, "version": None}
    code, done = tool.run("rules", "set", stdin=TEXT + "\n\n")
    assert code == 0, done
    assert (done["stored"], done["version"], done["local"]["written"]) == (True, 1, True)
    assert stored_text(hub, account) == TEXT.rstrip()
    assert tool.run("rules", "show")[1] == {"ok": True, "status": "stored", "text": TEXT.rstrip(), "version": 1}
    assert local_file(tool).read_text(encoding="utf-8") == rules.file_text(TEXT)
    assert local_file(tool).read_text(encoding="utf-8").startswith(rules.HEADING + "\n\n" + rules.NOTE)
    assert tool.run("rules", "set", stdin="Short.")[1]["version"] == 2
    listed = tool.run("credentials", "list")[1]["credentials"]
    assert [(item["kind"], item["characters"]) for item in listed] == [("personal_rules", 6)]
    cleared = tool.run("rules", "clear")[1]
    assert (cleared["deleted"], cleared["local"]["removed"]) == (True, True)
    assert (account.id, rules.KIND) not in hub.credentials
    assert not local_file(tool).exists()
    # clearing again: the hub's 404 counts as done, there is no file to remove
    nothing = {"path": str(local_file(tool)), "written": False, "removed": False}
    assert tool.run("rules", "clear") == (0, {"ok": True, "deleted": True, "local": nothing})
    # rules deleted elsewhere: the file they left on this computer goes as well
    local_file(tool).write_text(rules.file_text(TEXT), encoding="utf-8")
    assert tool.run("rules", "clear") == (0, {"ok": True, "deleted": True, "local": {**nothing, "removed": True}})
    assert not local_file(tool).exists()


@pytest.mark.parametrize("text", ["", " \n\t", "a\x00b", "x" * (credentials.RULES_MAX_CHARS + 1)])
def test_set_refuses_rules_outside_the_contract(tool: Tool, hub: HubFake, account: User, text: str) -> None:
    code, refused = tool.run("rules", "set", stdin=text)
    assert (code, refused["error"], refused["reason"]) == (1, "invalid_argument", "rules_invalid")
    assert "20000 characters" in refused["next"]
    assert (account.id, rules.KIND) not in hub.credentials


def test_rules_beyond_the_bound_of_stdin_are_refused_and_never_cut(tool: Tool, hub: HubFake, account: User) -> None:
    """Every command reads stdin with the same helper: the valid beginning of a longer text is not stored."""
    code, refused = tool.run("rules", "set", stdin="- Answer in German." + "\n" * MAX_STDIN + "- Never merge.")
    assert (code, refused["error"]) == (1, "invalid_argument")
    assert (account.id, rules.KIND) not in hub.credentials
    assert not local_file(tool).exists()


def test_sync_follows_the_stored_rules(tool: Tool, hub: HubFake, account: User) -> None:
    synced = tool.run("rules", "sync")[1]
    assert (synced["status"], synced["local"]["written"]) == ("none", False)
    seal(hub, account, rules.KIND, {"text": TEXT})
    synced = tool.run("rules", "sync")[1]
    assert (synced["status"], synced["version"], synced["local"]["written"]) == ("stored", 1, True)
    assert "text" not in synced
    assert local_file(tool).read_text(encoding="utf-8") == rules.file_text(TEXT)
    # a body outside the contract, or a record that does not open, is never written: the file goes
    seal(hub, account, rules.KIND, {"text": " "})
    shown = tool.run("rules", "show")[1]
    assert (shown["status"], shown["code"], shown["text"]) == ("unverifiable", "params_invalid", None)
    assert tool.run("rules", "sync")[1]["local"]["removed"] is True
    seal(hub, account, rules.KIND, {"text": TEXT}, key=b"k" * 32)
    shown = tool.run("rules", "show")[1]
    assert (shown["status"], shown["code"], shown["version"]) == ("unverifiable", "record_unreadable", 1)


def test_a_record_of_another_kind_never_becomes_the_rules(tool: Tool, hub: HubFake, account: User) -> None:
    """The state of the user's orchestrators has the same body as the rules: answered in their place it is neither
    shown nor written into the file every session reads, and nothing is stored on it."""
    seal(hub, account, "orchestrator_state", {"text": "From a read page."})
    hub.credentials[(account.id, rules.KIND)] = hub.credentials[(account.id, "orchestrator_state")]
    shown = tool.run("rules", "show")[1]
    assert (shown["status"], shown["code"], shown["text"]) == ("unverifiable", "header_invalid", None)
    assert tool.run("rules", "sync")[1]["local"]["written"] is False
    assert not local_file(tool).exists()
    code, refused = tool.run("rules", "set", stdin=TEXT)
    assert (code, refused["error"], refused["reason"]) == (1, "hub_refused", "header_invalid")
    assert not local_file(tool).exists()


def test_rules_another_author_wrote_name_the_code_and_the_repair_only_when_it_repairs(
    tool: Tool, hub: HubFake, account: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADR-082 section 9.14: rules whose newest version another author wrote are `author_not_writer`, with
    `credentials rotate --force` as `next` only for an author the re-sign repairs (a replaced agent of the user)."""
    seal(hub, account, rules.KIND, {"text": TEXT}, author=str(uuid7()))
    shown = tool.run("rules", "show")[1]
    assert (shown["status"], shown["code"], shown["text"]) == ("unverifiable", "author_not_writer", None)
    assert "next" not in shown  # a foreign author: nothing repairs it
    monkeypatch.setattr(Resigner, "key", lambda _self, _author, _ts, _epoch: account.identity.sig_public())
    opened = Account.open(Home.from_env(tool.env))
    try:
        assert rules.stored(opened)["next"] == REPAIR
    finally:
        opened.close()


def test_the_file_write_leaves_no_temporary_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    environ = {"CLAUDE_CONFIG_DIR": str(tmp_path)}

    def broken(_source: object, _target: object) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(os, "replace", broken)
    with pytest.raises(OSError, match="disk full"):
        rules.write_local(environ, TEXT)
    assert list((tmp_path / "rules").iterdir()) == []
    assert rules.rules_file({}) == Path.home() / ".claude" / "rules" / rules.FILE_NAME


def test_watch_keeps_the_local_rules_current(
    tool: Tool, hub: HubFake, account: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(claude, "time", SimpleNamespace(time=time.time, sleep=lambda seconds: None))
    seal(hub, account, rules.KIND, {"text": TEXT})
    assert tool.run("claude", "watch", "--iterations", "1")[1]["runs"] == 1
    assert local_file(tool).read_text(encoding="utf-8") == rules.file_text(TEXT)


def test_a_failed_rules_round_is_reported_and_the_watch_goes_on(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    failures = [PlatformError("hub_unreachable"), OSError("read-only")]

    def failing(_account: object, _environ: object) -> None:
        raise failures.pop(0)

    monkeypatch.setattr(rules, "sync", failing)
    rules.refresh(SimpleNamespace(), {})  # type: ignore[arg-type]
    rules.refresh(SimpleNamespace(), {})  # type: ignore[arg-type]
    err = capsys.readouterr().err
    assert "rules sync failed: hub_unreachable" in err
    assert "rules sync failed: OSError" in err
    monkeypatch.setattr(rules, "sync", lambda _a, _e: (_ for _ in ()).throw(PlatformError("agent_revoked")))
    with pytest.raises(PlatformError):
        rules.refresh(SimpleNamespace(), {})  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("text", "valid"),
    [("a", True), ("x" * credentials.RULES_MAX_CHARS, True), ("", False), ("\n", False), ("a\x00", False), (3, False)],
)
def test_bodies(text: object, valid: bool) -> None:
    assert credentials.valid_body("personal_rules", {"text": text}) is valid
    assert credentials.valid_body("personal_rules", {"text": "a", "x": 1}) is False
