"""The split form of a backup (`agent_hub.backup.export.write_split`): the hub-wide tables once in the hub-wide file,
the org files without them and bound to it, all from one snapshot while the hub keeps writing; the restore of a split
backup and of split files next to self-contained ones, the refusals of files that do not belong together, and the
command `agent-hub export --split --out-dir`."""

from __future__ import annotations

import hashlib
import io
import os
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from pathlib import Path
from typing import Any, BinaryIO
from uuid import UUID

import psycopg
import pytest

from agent_hub import cli as main_cli
from agent_hub.audit.chain import AuditRow, append_audit
from agent_hub.audit.query import verify as verify_audit
from agent_hub.backup import cli as backup_cli
from agent_hub.backup import export as export_module
from agent_hub.backup import restore as restore_module
from agent_hub.backup.export import (
    HUB_WIDE_FORMAT,
    HUB_WIDE_NAME,
    OrgUnknown,
    hub_wide_signed_text,
    line,
    org_file_name,
    write_split,
)
from agent_hub.backup.restore import SESSION_STATEMENTS, RestoreFailed, Source, restore
from agent_hub.backup.tables import HUB_WIDE, RULES
from agent_hub.config import load_config
from agent_hub.db.migrate import OWNER_VARIABLE
from tests.platform.hub.backup.support import Estate, Json, lines, resign, rows_of, table_rows
from tests.platform.hub.conftest import HubDatabase, hub_environ
from tests.platform.hub.orgs.support import new_id

Change = Callable[[list[Json]], None]
Files = dict[str, bytes]
CHANGED_ON_EXPORT = {"agent", "ceremony", "device_presence", "device_vm_queue", "row_history"}
"""The tables whose exported rows differ from the stored ones on purpose (`agent_hub.backup.tables`)."""


class _Kept(io.BytesIO):
    """A file of a split backup in memory: its bytes are kept when the export closes it."""

    def __init__(self, files: Files, name: str) -> None:
        super().__init__()
        self._files, self._name = files, name

    def close(self) -> None:
        self._files[self._name] = self.getvalue()
        super().close()


def split_backup(
    estate: Estate, orgs: Sequence[str] = (), before: Callable[[str], None] | None = None
) -> tuple[Files, dict[str, int]]:
    """One split backup of the estate at the hub clock, in memory; `before` runs before each file is opened."""
    files: Files = {}

    @contextmanager
    def open_file(name: str) -> Iterator[BinaryIO]:
        if before is not None:
            before(name)
        with _Kept(files, name) as out:
            yield out

    with estate.hub.pool.connection() as connection:
        connection.autocommit = True
        signer, now = estate.hub.config.signer(), estate.hub.clock()
        written = write_split(connection, [UUID(org) for org in orgs], signer, open_file, now)
    return files, written


def tables_of(data: bytes) -> set[str]:
    return {item["table"] for item in lines(data)[1:-1]}


def resign_hub_wide(data: bytes, estate: Estate, change: Change) -> bytes:
    """The hub-wide file after `change` edited its header and rows, signed again with the test hub key."""
    body = lines(data)[:-1]
    change(body)
    raw = b"".join(line(item) for item in body)
    digest, count = hashlib.sha256(raw).hexdigest(), len(body) - 1
    signer = estate.hub.config.signer()
    signature = signer.sign(hub_wide_signed_text(signer.key_id, count, digest))
    return raw + line({"trailer": HUB_WIDE_FORMAT, "rows": count, "sha256": digest, "signature": signature})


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
    files, _written = split_backup(estate)
    return files[org_file_name(UUID(estate.org))], files[org_file_name(UUID(estate.other_org))], files[HUB_WIDE_NAME]


def test_one_backup_holds_the_hub_wide_file_and_every_org(estate: Estate) -> None:
    files, written = split_backup(estate)
    orgs = sorted(UUID(str(row[0])) for row in estate.rows("SELECT id FROM hub.org"))
    assert list(files) == list(written) == [HUB_WIDE_NAME, *(org_file_name(org) for org in orgs)]
    assert written == {name: len(lines(data)) - 2 for name, data in files.items()}
    named, _ = split_backup(estate, [estate.other_org])
    assert list(named) == [HUB_WIDE_NAME, org_file_name(UUID(estate.other_org))]
    with pytest.raises(OrgUnknown):
        split_backup(estate, [str(new_id())])


def test_the_hub_wide_tables_are_written_once(estate: Estate, backup: tuple[bytes, bytes, bytes]) -> None:
    first, second, shared = backup
    full, other_full = estate.export(), estate.export(estate.other_org)
    assert tables_of(shared) == HUB_WIDE
    assert tables_of(first) == tables_of(full) - HUB_WIDE
    assert tables_of(full) & HUB_WIDE == HUB_WIDE
    assert not tables_of(second) & HUB_WIDE
    # the hub-wide file holds every hub-wide line of a self-contained file, the org file every other line
    assert lines(shared)[1:-1] == [item for item in lines(full)[1:-1] if item["table"] in HUB_WIDE]
    assert lines(first)[1:-1] == [item for item in lines(full)[1:-1] if item["table"] not in HUB_WIDE]
    assert lines(second)[1:-1] == [item for item in lines(other_full)[1:-1] if item["table"] not in HUB_WIDE]
    header, trailer = lines(shared)[0], lines(shared)[-1]
    assert trailer["rows"] == len(lines(shared)) - 2
    assert trailer["sha256"] == hashlib.sha256(shared[: shared.rindex(b'{"trailer"')]).hexdigest()
    named = {"sha256": trailer["sha256"], "rows": trailer["rows"]}
    assert lines(first)[0] == {**lines(full)[0], "hub_wide": named}
    assert lines(second)[0] == {**lines(other_full)[0], "hub_wide": named}
    assert {name: header[name] for name in ("schema", "platform_head", "audit_head")} == {
        name: lines(full)[0][name] for name in ("schema", "platform_head", "audit_head")
    }
    assert len(first) + len(second) + len(shared) < len(full) + len(other_full)


def test_rows_written_during_the_backup_belong_to_no_file(
    estate: Estate, migrated_db: HubDatabase, target: HubDatabase
) -> None:
    """A second connection appends an audit row and an org row after the hub-wide file and before every org file: the
    one snapshot sees neither, so the files agree on their heads, restore together and verify."""
    logs: list[str] = []
    head = estate.rows("SELECT max(seq) FROM hub.audit")[0][0]

    def write_meanwhile(name: str) -> None:
        if name == HUB_WIDE_NAME:
            return
        append_audit_row(estate)
        logs.append(str(new_id()))
        now = estate.hub.clock()
        with estate.hub.pool.connection() as connection, connection.transaction():
            connection.execute(
                "INSERT INTO hub.work_log (id, org_id, task_id, user_id, started_at, seconds, created_at, created_by)"
                " VALUES (%s, %s, %s, %s, %s, 60, %s, %s)",
                (logs[-1], estate.org, estate.task, estate.scene.writer.id, now, now, estate.scene.writer.id),
            )

    files, _written = split_backup(estate, before=write_meanwhile)
    assert len(logs) == 2
    assert estate.rows("SELECT max(seq) FROM hub.audit")[0][0] == head + 2
    for data in files.values():
        assert lines(data)[0]["audit_head"]["seq"] == head
        assert not {row["id"] for row in rows_of(data, "work_log")} & set(logs)
    assert [row["seq"] for row in rows_of(files[HUB_WIDE_NAME], "audit")][-1] == head
    assert run(target, list(files.values())).startswith("restored ")
    assert audit_verifies(target)
    with target.admin() as connection:
        assert connection.execute("SELECT max(seq) FROM hub.audit").fetchone() == (head,)
        restored_logs = {str(row[0]) for row in connection.execute("SELECT id FROM hub.work_log")}
    assert not restored_logs & set(logs)
    assert restored_logs  # the estate's own work log is there


REWRITE = "ALTER TABLE hub.work_log ADD COLUMN x timestamptz DEFAULT clock_timestamp()"
"""A table rewrite (a column with a volatile default): not MVCC-safe, it would empty the table for an older snapshot."""


def _rewrite_refused(database: HubDatabase) -> bool:
    """The rewrite of `work_log` from the owner, giving up after a second: True when it could not get its lock."""
    with database.connect(database.owner_role, autocommit=True) as owner:
        owner.execute("SET lock_timeout = '1s'")
        try:
            owner.execute(REWRITE)
        except psycopg.errors.LockNotAvailable:
            return True
    return False


def test_a_table_rewrite_during_the_backup_waits_and_the_backup_holds_every_row(
    estate: Estate, migrated_db: HubDatabase
) -> None:
    """After the hub-wide file and before the org files (whose `work_log` is not read yet), a migration's rewrite of
    `work_log` cannot get its lock: every table is locked before the first read, so the org file holds every row."""
    stored = estate.rows("SELECT count(*) FROM hub.work_log WHERE org_id = %s", estate.org)[0][0]
    assert stored > 0
    refused: list[bool] = []

    def rewrite_meanwhile(name: str) -> None:
        if name == org_file_name(UUID(estate.org)):
            refused.append(_rewrite_refused(migrated_db))

    files, _written = split_backup(estate, before=rewrite_meanwhile)
    assert refused == [True]
    assert len(rows_of(files[org_file_name(UUID(estate.org))], "work_log")) == stored
    assert not _rewrite_refused(migrated_db)  # after the backup the migration runs


def test_a_table_rewrite_during_a_self_contained_export_waits(
    estate: Estate, migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The self-contained export has the same window (between its first read and the read of `work_log`)."""
    stored = estate.rows("SELECT count(*) FROM hub.work_log WHERE org_id = %s", estate.org)[0][0]
    real = export_module.select
    refused: list[bool] = []

    def rewrite_meanwhile(*args: Any, **named: Any) -> Any:
        refused.append(_rewrite_refused(migrated_db))
        return real(*args, **named)

    monkeypatch.setattr(export_module, "select", rewrite_meanwhile)
    data = estate.export()
    assert refused == [True]
    assert len(rows_of(data, "work_log")) == stored


def test_a_split_org_file_with_another_org_or_log_head_is_refused(
    estate: Estate, backup: tuple[bytes, bytes, bytes], target: HubDatabase
) -> None:
    """A split org file holds no platform log and no audit, but its org and the org's log head are still checked."""
    first, second, shared = backup
    log_head = lines(first)[0]["log_head"]
    other_head = resign(first, estate.hub, _member("log_head", {**log_head, "seq": log_head["seq"] + 1}))
    assert run(target, [other_head, second, shared]) == "failed file:heads"
    other_org = resign(first, estate.hub, _member("org_id", estate.other_org))
    assert run(target, [other_org, second, shared]) == "failed file:org"
    assert empty(target)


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


def test_self_contained_and_split_files_restore_together(
    estate: Estate, backup: tuple[bytes, bytes, bytes], target: HubDatabase
) -> None:
    assert run(target, [estate.export(), backup[1], backup[2]]).startswith("restored ")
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
    # the hub-wide file of a later backup
    estate.hub.clock.advance(60)
    append_audit_row(estate)
    later, _written = split_backup(estate)
    assert run(target, [first, second, later[HUB_WIDE_NAME]]) == "failed file:hub_wide"
    assert empty(target)
    assert run(target, list(later.values())).startswith("restored ")


def test_a_changed_hub_wide_file_is_refused(
    estate: Estate, backup: tuple[bytes, bytes, bytes], target: HubDatabase
) -> None:
    """The digest of the hub-wide file covers its header and every row: the header of a later backup, or one changed
    byte in a row, is refused."""
    first, second, shared = backup
    estate.hub.clock.advance(60)
    append_audit_row(estate)
    later, _written = split_backup(estate)
    mixed = b"".join(line(item) for item in [lines(later[HUB_WIDE_NAME])[0], *lines(shared)[1:]])
    assert run(target, [first, second, mixed]) == "failed file:digest"
    position = shared.index(b'"action":"') + len(b'"action":"')
    changed = shared[:position] + bytes([shared[position] ^ 1]) + shared[position + 1 :]
    assert run(target, [first, second, changed]) == "failed file:digest"
    assert empty(target)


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


def test_a_hub_wide_header_or_trailer_of_another_form_is_refused(
    backup: tuple[bytes, bytes, bytes], target: HubDatabase
) -> None:
    header = lines(backup[2])[0]
    assert restore_module._header(header) == (header, restore_module.HUB_PART)
    for changed in ({**header, "exported_at": 1}, {**header, "format": "agent-hub-export-v1"}, {**header, "x": 1}):
        with pytest.raises(RestoreFailed, match="file:header"):
            restore_module._header(changed)
    shared = lines(backup[2])
    other_format = b"".join(line(item) for item in shared[:-1]) + line({**shared[-1], "trailer": "agent-hub-export-v1"})
    assert run(target, [backup[0], backup[1], other_format]) == "failed file:trailer"


# --- the command -----------------------------------------------------------------------------------------------------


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


def test_the_export_command_parses_the_split_form() -> None:
    parser = main_cli.build_parser()
    chosen = parser.parse_args(["export", "--split", "--out-dir", "d", "--org", "a", "--org", "b"])
    assert (chosen.split, chosen.out_dir, chosen.org, chosen.out) == (True, "d", ["a", "b"], None)
    assert parser.parse_args(["export", "--org", "x"]).org == ["x"]


@pytest.mark.usefixtures("source_env")
def test_the_command_writes_one_split_backup_and_restore_reads_it(
    estate: Estate,
    target: HubDatabase,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    out = tmp_path / "exports"
    assert main_cli.main(["export", "--split", "--out-dir", str(out)]) == 0
    files, written = split_backup(estate)
    assert capsys.readouterr().out.splitlines() == [f"exported {name} {count}" for name, count in written.items()]
    assert sorted(path.name for path in out.iterdir()) == sorted(files)
    assert {path.name: path.read_bytes() for path in out.iterdir()} == files
    assert stat_mode(out) == 0o700
    assert {stat_mode(path) for path in out.iterdir()} == {0o600}
    assert [path.name for path in tmp_path.iterdir()] == ["exports"]
    one = tmp_path / "one"
    assert main_cli.main(["export", "--split", "--out-dir", str(one), "--org", estate.org]) == 0
    assert sorted(path.name for path in one.iterdir()) == sorted([HUB_WIDE_NAME, org_file_name(UUID(estate.org))])
    capsys.readouterr()
    use(monkeypatch, {**hub_environ(target), OWNER_VARIABLE: target.owner_url})
    assert main_cli.main(["restore", *(item for path in out.iterdir() for item in ("--in", str(path)))]) == 0
    assert capsys.readouterr().out.startswith("restored ")
    assert audit_verifies(target)


def stat_mode(path: Path) -> int:
    return path.stat().st_mode & 0o777


@pytest.mark.usefixtures("source_env")
def test_the_command_refuses_wrong_arguments_and_an_existing_directory(
    estate: Estate, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    existing = tmp_path / "existing"
    existing.mkdir()  # empty: a rename would replace it
    calls = (
        ["export", "--split"],
        ["export", "--out-dir", str(tmp_path / "a"), "--org", estate.org],
        ["export", "--split", "--out-dir", str(tmp_path / "b"), "--out", str(tmp_path / "c")],
        ["export", "--split", "--out-dir", str(tmp_path / "d"), "--org", "not-an-id"],
        ["export", "--split", "--out-dir", str(tmp_path / "e"), "--org", str(new_id())],
        ["export", "--split", "--out-dir", str(existing)],
        ["export"],
        ["export", "--org", estate.org, "--org", estate.other_org],
        ["export", "--split", "--out-dir", str(tmp_path / "f"), "--org", estate.org, "--org", estate.org],
        ["export", "--org", estate.org, "--clean-leftovers"],
    )
    for argv in calls:
        assert main_cli.main(argv) == 1, argv
    assert capsys.readouterr().err.splitlines() == [
        "failed out_dir",
        "failed out_dir",
        "failed out_dir",
        "failed org",
        "failed org",
        "failed out_exists",
        "failed org",
        "failed org",
        "failed org",
        "failed out_dir",
    ]
    assert [path.name for path in tmp_path.iterdir()] == ["existing"]
    assert list(existing.iterdir()) == []


@pytest.mark.usefixtures("source_env")
def test_an_interrupted_backup_leaves_no_directory_that_looks_complete(
    estate: Estate, tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A failure after the hub-wide file (here: the disk while the second org file is written) removes the partial
    directory; nothing of the name of the backup exists."""
    real = export_module._org_file
    seen: list[UUID] = []

    def failing(connection: Any, org: UUID, *rest: Any, **named: Any) -> int:
        seen.append(org)
        if len(seen) == 2:
            raise OSError("no space left on device")
        return real(connection, org, *rest, **named)

    monkeypatch.setattr(export_module, "_org_file", failing)
    out = tmp_path / "exports"
    assert main_cli.main(["export", "--split", "--out-dir", str(out)]) == 1
    assert capsys.readouterr().err == "failed write\n"
    assert list(tmp_path.iterdir()) == []


@pytest.mark.usefixtures("source_env")
def test_a_directory_created_during_the_backup_is_kept(
    estate: Estate, tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    out = tmp_path / "exports"
    real_rename = os.rename

    def racing_rename(source: Path, destination: Path) -> None:
        Path(destination).mkdir()
        (Path(destination) / "other").write_bytes(b"other")
        real_rename(source, destination)

    monkeypatch.setattr(os, "rename", racing_rename)
    assert main_cli.main(["export", "--split", "--out-dir", str(out)]) == 1
    assert capsys.readouterr().err == "failed out_exists\n"
    assert [path.name for path in tmp_path.iterdir()] == ["exports"]
    assert [path.name for path in out.iterdir()] == ["other"]


@pytest.mark.usefixtures("source_env")
def test_a_leftover_of_a_killed_backup_is_refused_or_cleaned_on_request(
    estate: Estate, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A killed run leaves its hidden partial directory; the next run refuses it (it can be a whole uncompressed backup)
    unless `--clean-leftovers` removes exactly the partial directories of the same `--out-dir`."""
    out = tmp_path / "exports"
    leftover = tmp_path / ".exports.0123456789abcdef.partial"
    leftover.mkdir()
    (leftover / HUB_WIDE_NAME).write_bytes(b"half")
    kept = [
        tmp_path / ".exports.0123456789abcdeX.partial",  # not the pattern
        tmp_path / ".other.0123456789abcdef.partial",  # another backup's name
        tmp_path / "exports.0123456789abcdef.partial",  # not hidden
    ]
    for path in kept:
        path.mkdir()
    (tmp_path / ".exports.fedcba9876543210.partial").write_bytes(b"a file, not a directory")
    assert main_cli.main(["export", "--split", "--out-dir", str(out)]) == 1
    assert capsys.readouterr().err == f"failed leftover {leftover}\n"
    assert leftover.is_dir()
    assert not out.exists()
    assert main_cli.main(["export", "--split", "--out-dir", str(out), "--clean-leftovers"]) == 0
    capsys.readouterr()
    assert not leftover.exists()
    assert all(path.is_dir() for path in kept)
    assert (tmp_path / ".exports.fedcba9876543210.partial").is_file()
    assert sorted(path.name for path in out.iterdir()) == sorted(split_backup(estate)[0])


def _terminate_on_select(monkeypatch: pytest.MonkeyPatch, database: HubDatabase) -> None:
    """The export's own database connection is ended (`pg_terminate_backend`) while it selects an org's rows."""
    real = export_module.select

    def terminated(connection: Any, *args: Any, **named: Any) -> Any:
        with database.admin() as admin:
            admin.execute("SELECT pg_terminate_backend(%s)", (connection.info.backend_pid,))
        return real(connection, *args, **named)

    monkeypatch.setattr(export_module, "select", terminated)


@pytest.mark.usefixtures("source_env")
def test_a_lost_database_connection_is_refused_without_a_traceback(
    estate: Estate,
    migrated_db: HubDatabase,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _terminate_on_select(monkeypatch, migrated_db)
    assert main_cli.main(["export", "--split", "--out-dir", str(tmp_path / "exports")]) == 1
    assert main_cli.main(["export", "--org", estate.org, "--out", str(tmp_path / "org.jsonl")]) == 1
    captured = capsys.readouterr()
    assert captured.err.splitlines() == ["failed database", "failed database"]
    assert "Traceback" not in captured.out + captured.err
    assert list(tmp_path.iterdir()) == []
