"""The split form of a backup (`agent_hub.backup.export`): the hub-wide tables once in the hub-wide file, the org files
without them and bound to it; the restore of a split backup and of split files next to self-contained ones, the
refusals of files that do not belong together, and the commands `agent-hub export --hub-wide` and
`--hub-wide-file`."""

from __future__ import annotations

import dataclasses
import hashlib
import io
import os
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import cast
from uuid import UUID

import pytest

from agent_hub import cli as main_cli
from agent_hub.audit.chain import AuditRow, append_audit
from agent_hub.audit.query import verify as verify_audit
from agent_hub.backup import cli as backup_cli
from agent_hub.backup import restore as restore_module
from agent_hub.backup.export import (
    HUB_WIDE_FORMAT,
    HubWideMismatch,
    HubWideRef,
    hub_wide_signed_text,
    line,
    write_export,
    write_hub_wide,
)
from agent_hub.backup.restore import SESSION_STATEMENTS, RestoreFailed, Source, hub_wide_reference, restore
from agent_hub.backup.tables import HUB_WIDE, RULES
from agent_hub.config import load_config
from agent_hub.db.migrate import OWNER_VARIABLE
from tests.platform.hub.backup.support import Estate, Json, lines, resign, table_rows
from tests.platform.hub.conftest import HubDatabase, hub_environ

Change = Callable[[list[Json]], None]
CHANGED_ON_EXPORT = {"agent", "ceremony", "device_presence", "device_vm_queue", "row_history"}
"""The tables whose exported rows differ from the stored ones on purpose (`agent_hub.backup.tables`)."""


def hub_wide(estate: Estate) -> bytes:
    """The hub-wide file of the estate at the hub clock."""
    out = io.BytesIO()
    with estate.hub.pool.connection() as connection:
        connection.autocommit = True
        write_hub_wide(connection, estate.hub.config.signer(), out, estate.hub.clock())
    return out.getvalue()


def reference(estate: Estate, source: Source) -> HubWideRef:
    signer = estate.hub.config.signer()
    return hub_wide_reference(source, signer.key_id, signer.public_key)


def split(estate: Estate, org: str, shared: bytes) -> bytes:
    """The org file of the split form that names the hub-wide file `shared`."""
    out = io.BytesIO()
    with estate.hub.pool.connection() as connection:
        connection.autocommit = True
        signer, now = estate.hub.config.signer(), estate.hub.clock()
        write_export(connection, UUID(org), signer, out, now, hub_wide=reference(estate, shared))
    return out.getvalue()


def tables_of(data: bytes) -> set[str]:
    return {item["table"] for item in lines(data)[1:-1]}


def resign_hub_wide(data: bytes, estate: Estate, change: Change) -> bytes:
    """The hub-wide file after `change` edited its header and rows, signed again with the test hub key."""
    body = lines(data)[:-1]
    change(body)
    raw = b"".join(line(item) for item in body)
    digest, header = hashlib.sha256(raw).hexdigest(), hashlib.sha256(line(body[0])).hexdigest()
    count = len(body) - 1
    signer = estate.hub.config.signer()
    signature = signer.sign(hub_wide_signed_text(signer.key_id, count, header, digest))
    trailer = {"trailer": HUB_WIDE_FORMAT, "rows": count, "header": header, "sha256": digest, "signature": signature}
    return raw + line(trailer)


def run(target: HubDatabase, files: Sequence[Source], **environ: str) -> str:
    """Restore and return `restored <n>` or `failed <step>` (as the CLI prints it)."""
    config = load_config(hub_environ(target, **environ))
    with target.connect(target.owner_role, autocommit=True) as connection:
        for statement in SESSION_STATEMENTS:
            connection.execute(statement)
        try:
            return f"restored {restore(connection, target.owner_role, files, config)}"
        except RestoreFailed as failure:
            return f"failed {failure.step}"


def empty(target: HubDatabase) -> bool:
    return all(table_rows(target, name) == [] for name in ("principal", "event", "audit", "org"))


def audit_verifies(target: HubDatabase) -> bool:
    """`agent-hub audit verify` on the restored database."""
    signer = load_config(hub_environ(target)).signer()
    with target.connect(target.writer_role, autocommit=True) as connection:
        return verify_audit(connection, signer.key_id, signer.public_key)["ok"] is True


def append_audit_row(estate: Estate) -> None:
    """One more audit row: the hub moves to another state."""
    with estate.hub.pool.connection() as connection, connection.transaction():
        append_audit(connection, AuditRow(at=estate.hub.clock(), actor_kind="user", action="read.me", result="ok"))


@pytest.fixture
def backup(estate: Estate) -> tuple[bytes, bytes, bytes]:
    """The split backup of the estate: the files of both orgs and their hub-wide file."""
    shared = hub_wide(estate)
    return split(estate, estate.org, shared), split(estate, estate.other_org, shared), shared


def test_the_hub_wide_tables_are_written_once(estate: Estate, backup: tuple[bytes, bytes, bytes]) -> None:
    first, second, shared = backup
    full, other_full = estate.export(), estate.export(estate.other_org)
    assert tables_of(shared) == HUB_WIDE
    assert tables_of(first) == {rule.table for rule in RULES} - HUB_WIDE  # the estate's org fills every table
    assert not tables_of(second) & HUB_WIDE
    # the hub-wide file holds every hub-wide line of a self-contained file, the org file every other line
    assert lines(shared)[1:-1] == [item for item in lines(full)[1:-1] if item["table"] in HUB_WIDE]
    assert lines(first)[1:-1] == [item for item in lines(full)[1:-1] if item["table"] not in HUB_WIDE]
    assert lines(second)[1:-1] == [item for item in lines(other_full)[1:-1] if item["table"] not in HUB_WIDE]
    header, trailer = lines(shared)[0], lines(shared)[-1]
    assert trailer["rows"] == len(lines(shared)) - 2
    assert trailer["sha256"] == hashlib.sha256(shared[: shared.rindex(b'{"trailer"')]).hexdigest()
    assert trailer["header"] == hashlib.sha256(shared[: shared.index(b"\n") + 1]).hexdigest()
    named = {"sha256": trailer["sha256"], "rows": trailer["rows"]}
    assert lines(first)[0] == {**lines(full)[0], "hub_wide": named}
    assert lines(second)[0] == {**lines(other_full)[0], "hub_wide": named}
    assert {name: header[name] for name in ("schema", "platform_head", "audit_head")} == {
        name: lines(full)[0][name] for name in ("schema", "platform_head", "audit_head")
    }
    assert len(first) + len(second) + len(shared) < len(full) + len(other_full)


def test_a_split_backup_of_two_orgs_restores_every_table(
    estate: Estate, backup: tuple[bytes, bytes, bytes], migrated_db: HubDatabase, target: HubDatabase
) -> None:
    first, second, shared = backup
    full = [estate.export(), estate.export(estate.other_org)]
    expected = len({(item["table"], str(item["row"])) for data in full for item in lines(data)[1:-1]})
    assert run(target, [shared, first, second]) == f"restored {expected}"
    for rule in RULES:
        if rule.table not in CHANGED_ON_EXPORT:
            assert table_rows(target, rule.table) == table_rows(migrated_db, rule.table), rule.table
    assert table_rows(target, "audit") == table_rows(migrated_db, "audit") != []
    assert audit_verifies(target)


def test_self_contained_and_split_files_restore_together(estate: Estate, target: HubDatabase) -> None:
    shared = hub_wide(estate)
    assert run(target, [estate.export(), split(estate, estate.other_org, shared), shared]).startswith("restored ")
    assert audit_verifies(target)


def test_an_org_file_without_its_hub_wide_file_is_refused(
    estate: Estate, backup: tuple[bytes, bytes, bytes], target: HubDatabase
) -> None:
    first, second, shared = backup
    assert run(target, [first, second]) == "failed file:hub_wide"
    assert run(target, [first]) == "failed file:hub_wide"
    # a hub-wide file no org file names is no backup either
    assert run(target, [shared]) == "failed file:hub_wide"
    assert run(target, [estate.export(), shared]) == "failed file:hub_wide"
    assert empty(target)


def _member(name: str, value: object) -> Change:
    def change(body: list[Json]) -> None:
        body[0] = {**body[0], name: value}

    return change


def test_a_hub_wide_file_that_is_not_the_named_one_is_refused(
    estate: Estate, backup: tuple[bytes, bytes, bytes], target: HubDatabase
) -> None:
    first, second, shared = backup
    named = lines(first)[0]["hub_wide"]
    for change in (
        _member("hub_wide", {**named, "sha256": "0" * 64}),
        _member("hub_wide", {**named, "rows": named["rows"] + 1}),
        _member("audit_head", {"seq": 1, "hash": "x"}),
    ):
        assert run(target, [resign(first, estate.hub, change), second, shared]) == "failed file:hub_wide"
    estate.hub.clock.advance(60)
    append_audit_row(estate)
    newer = hub_wide(estate)
    assert run(target, [first, second, newer]) == "failed file:hub_wide"
    assert empty(target)
    # the export binds an org file only to a hub-wide file of its own snapshot
    with pytest.raises(HubWideMismatch):
        split(estate, estate.org, shared)
    assert run(target, [split(estate, estate.org, newer), split(estate, estate.other_org, newer), newer]).startswith(
        "restored "
    )


def _export_with(estate: Estate, named: HubWideRef) -> bytes:
    out = io.BytesIO()
    with estate.hub.pool.connection() as connection:
        connection.autocommit = True
        signer, now = estate.hub.config.signer(), estate.hub.clock()
        write_export(connection, UUID(estate.org), signer, out, now, hub_wide=named)
    return out.getvalue()


def test_the_export_binds_only_to_the_schema_and_both_heads_of_its_snapshot(
    estate: Estate, backup: tuple[bytes, bytes, bytes]
) -> None:
    """Each of schema, platform-log head and audit head alone makes a hub-wide file one of another state."""
    named = reference(estate, backup[2])
    assert _export_with(estate, named) == backup[0]
    assert named.platform_head is not None
    assert named.audit_head is not None
    for other in (
        dataclasses.replace(named, schema=[*named.schema, "0" * 64]),
        dataclasses.replace(named, schema=named.schema[:-1]),
        dataclasses.replace(named, platform_head={**named.platform_head, "hash": "x"}),
        dataclasses.replace(named, audit_head={**named.audit_head, "seq": cast(int, named.audit_head["seq"]) - 1}),
    ):
        with pytest.raises(HubWideMismatch):
            _export_with(estate, other)


def test_header_and_trailer_of_different_hub_wide_files_are_refused(
    estate: Estate, backup: tuple[bytes, bytes, bytes], target: HubDatabase
) -> None:
    """The trailer signs the SHA-256 of its header line: the header of a newer hub-wide file with the trailer of the
    older one is refused as two lines (by the export) and as a whole file (by the restore)."""
    first, second, older = backup
    estate.hub.clock.advance(60)
    append_audit_row(estate)
    newer = hub_wide(estate)
    old_lines, new_lines = lines(older), lines(newer)
    assert new_lines[0] != old_lines[0]
    with pytest.raises(RestoreFailed) as failure:
        split(estate, estate.org, line(new_lines[0]) + line(old_lines[-1]))
    assert failure.value.step == "file:digest"
    # the trailer's header digest set to the newer header: the signature, which covers it, no longer verifies
    renamed = {**old_lines[-1], "header": hashlib.sha256(line(new_lines[0])).hexdigest()}
    with pytest.raises(RestoreFailed) as failure:
        split(estate, estate.org, line(new_lines[0]) + line(renamed))
    assert failure.value.step == "signature"
    mixed = b"".join(line(item) for item in [new_lines[0], *old_lines[1:]])
    assert run(target, [first, second, mixed]) == "failed file:digest"
    assert empty(target)


def test_a_whole_hub_wide_file_with_a_changed_row_is_refused(
    estate: Estate, backup: tuple[bytes, bytes, bytes]
) -> None:
    """Given the whole hub-wide file, the export recomputes its digest: one changed byte in a row is refused, while the
    first and last line alone still verify."""
    shared = backup[2]
    position = shared.index(b'"action":"') + len(b'"action":"')
    changed = shared[:position] + bytes([shared[position] ^ 1]) + shared[position + 1 :]
    assert lines(changed)[0] == lines(shared)[0]
    assert lines(changed)[-1] == lines(shared)[-1]
    with pytest.raises(RestoreFailed) as failure:
        reference(estate, changed)
    assert failure.value.step == "file:digest"
    raw = lines(shared)
    shorter = b"".join(line(item) for item in [*raw[:-2], raw[-1]])  # a row left out
    with pytest.raises(RestoreFailed) as failure:
        reference(estate, shorter)
    assert failure.value.step == "file:digest"


def test_the_hub_wide_file_is_staged_once(
    estate: Estate, backup: tuple[bytes, bytes, bytes], target: HubDatabase
) -> None:
    first, second, shared = backup
    assert run(target, [first, second, shared, shared]) == "failed file:duplicate_hub_wide"
    assert empty(target)


def test_a_file_of_the_split_form_holds_only_its_part(
    estate: Estate, backup: tuple[bytes, bytes, bytes], target: HubDatabase
) -> None:
    first, second, shared = backup
    full = lines(estate.export())
    audit = next(item for item in full[1:-1] if item["table"] == "audit")
    org = next(item for item in full[1:-1] if item["table"] == "org")
    with_audit = resign(first, estate.hub, lambda body: body.append(audit))
    assert run(target, [with_audit, second, shared]) == "failed file:part"
    with_org = resign_hub_wide(shared, estate, lambda body: body.insert(1, org))
    assert run(target, [first, second, with_org]) == "failed file:part"
    other_head = resign_hub_wide(shared, estate, _member("audit_head", {"seq": 1, "hash": "x"}))
    assert run(target, [first, second, other_head]) == "failed file:heads"
    assert empty(target)


def test_a_hub_wide_file_of_another_key_is_refused(backup: tuple[bytes, bytes, bytes], target: HubDatabase) -> None:
    assert run(target, list(backup), AGENT_HUB_HUB_KEY_ID="hub-other") == "failed signature"
    shared = lines(backup[2])
    forged = b"".join(line(item) for item in shared[:-1]) + line({**shared[-1], "signature": "A" * 86})
    assert run(target, [backup[0], backup[1], forged]) == "failed signature"


@pytest.mark.parametrize(
    "named",
    [
        None,
        {"rows": 1, "sha256": "a" * 64},
        {"sha256": 1, "rows": 1},
        {"sha256": "A" * 64, "rows": 1},
        {"sha256": "a" * 64, "rows": "1"},
        {"sha256": "a" * 64, "rows": True},
    ],
)
def test_a_reference_of_another_form_is_refused(backup: tuple[bytes, bytes, bytes], named: object) -> None:
    with pytest.raises(RestoreFailed, match="file:header"):
        restore_module._header({**lines(backup[0])[0], "hub_wide": named})


def test_a_hub_wide_header_of_another_form_is_refused(backup: tuple[bytes, bytes, bytes]) -> None:
    header = lines(backup[2])[0]
    assert restore_module._header(header) == (header, restore_module.HUB_PART)
    for changed in ({**header, "exported_at": 1}, {**header, "format": "agent-hub-export-v1"}, {**header, "x": 1}):
        with pytest.raises(RestoreFailed, match="file:header"):
            restore_module._header(changed)


def test_the_reference_is_read_from_the_first_and_last_line(
    estate: Estate, backup: tuple[bytes, bytes, bytes], tmp_path: Path
) -> None:
    shared = backup[2]
    found = reference(estate, shared)
    header, trailer = lines(shared)[0], lines(shared)[-1]
    assert found == HubWideRef(
        sha256=trailer["sha256"],
        rows=trailer["rows"],
        schema=header["schema"],
        platform_head=header["platform_head"],
        audit_head=header["audit_head"],
    )
    assert reference(estate, line(header) + line(trailer)) == found
    path = tmp_path / "hub-wide.jsonl"
    path.write_bytes(shared)
    assert reference(estate, path) == found
    refused = (
        (backup[0], "file:header"),
        (line(header) + line({**trailer, "trailer": "agent-hub-export-v1"}), "file:trailer"),
        (line(header) + line({"rows": trailer["rows"], **trailer}), "file:trailer"),
        (line(header) + line({**trailer, "rows": str(trailer["rows"])}), "file:trailer"),
        (line(header) + line({**trailer, "signature": 1}), "file:trailer"),
        (line(header) + line({**trailer, "rows": trailer["rows"] + 1}), "signature"),
        (line(header), "file:end"),
        (tmp_path / "missing", "file:read"),
    )
    for source, step in refused:
        with pytest.raises(RestoreFailed) as failure:
            reference(estate, source)
        assert failure.value.step == step


# --- the commands ----------------------------------------------------------------------------------------------------


def use(monkeypatch: pytest.MonkeyPatch, environ: dict[str, str]) -> None:
    for name in list(os.environ):
        if name.startswith("AGENT_HUB_") and not name.startswith("AGENT_HUB_TEST_"):
            monkeypatch.delenv(name)
    for name, value in environ.items():
        monkeypatch.setenv(name, value)


@pytest.fixture
def source_env(estate: Estate, migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(backup_cli, "CLOCK", [estate.hub.clock])
    use(monkeypatch, hub_environ(migrated_db))


def test_the_export_command_chooses_one_form() -> None:
    parser = main_cli.build_parser()
    assert parser.parse_args(["export", "--hub-wide"]).hub_wide is True
    chosen = parser.parse_args(["export", "--org", "x", "--hub-wide-file", "f"])
    assert (chosen.org, chosen.hub_wide, chosen.hub_wide_file) == ("x", False, "f")
    for argv in (["export"], ["export", "--org", "x", "--hub-wide"]):
        with pytest.raises(SystemExit):
            parser.parse_args(argv)


@pytest.mark.usefixtures("source_env")
def test_the_commands_write_and_restore_a_split_backup(
    estate: Estate,
    target: HubDatabase,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    shared = tmp_path / "hub-wide.jsonl"
    assert main_cli.main(["export", "--hub-wide", "--out", str(shared)]) == 0
    assert capsys.readouterr().out == f"exported {len(lines(shared.read_bytes())) - 2}\n"
    assert shared.read_bytes() == hub_wide(estate)
    ends = tmp_path / "hub-wide.ends"
    raw = lines(shared.read_bytes())
    ends.write_bytes(line(raw[0]) + line(raw[-1]))
    first, second = tmp_path / "org-1.jsonl", tmp_path / "org-2.jsonl"
    assert main_cli.main(["export", "--org", estate.org, "--hub-wide-file", str(shared), "--out", str(first)]) == 0
    assert main_cli.main(["export", "--org", estate.other_org, "--hub-wide-file", str(ends), "--out", str(second)]) == 0
    capsys.readouterr()
    assert first.read_bytes() == split(estate, estate.org, shared.read_bytes())
    use(monkeypatch, {**hub_environ(target), OWNER_VARIABLE: target.owner_url})
    assert main_cli.main(["restore", "--in", str(first), "--in", str(second), "--in", str(shared)]) == 0
    assert capsys.readouterr().out.startswith("restored ")
    assert audit_verifies(target)


@pytest.mark.usefixtures("source_env")
def test_the_export_command_refuses_a_hub_wide_file_that_does_not_fit(
    estate: Estate, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    shared = tmp_path / "hub-wide.jsonl"
    shared.write_bytes(hub_wide(estate))
    assert main_cli.main(["export", "--hub-wide", "--hub-wide-file", str(shared)]) == 1
    assert main_cli.main(["export", "--org", estate.org, "--hub-wide-file", str(tmp_path / "missing")]) == 1
    estate.hub.clock.advance(60)
    append_audit_row(estate)
    out = tmp_path / "org.jsonl"
    assert main_cli.main(["export", "--org", estate.org, "--hub-wide-file", str(shared), "--out", str(out)]) == 1
    assert capsys.readouterr().err.splitlines() == ["failed hub_wide"] * 3
    assert sorted(path.name for path in tmp_path.iterdir()) == ["hub-wide.jsonl"]
