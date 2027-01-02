"""CLI of the backup area (ADR-027 section 4): `export`, `restore`, `rebuild-projections` (02-data-model.md 1.3, 3).

- `agent-hub export --org <id> [--out <file>]` writes the org's export (`agent_hub.backup.export`) to the file (written
  with mode 0600 to a partial file next to it, written to the disk and linked to its name when complete; an existing
  file is never overwritten; the linked name is removed again when the `fsync` of the link fails) or to
  stdout, and prints `exported <rows>` (on stderr when the file goes to stdout). It reads as the writer role
  (`AGENT_HUB_DATABASE`, the hub's configuration) and signs with the hub key.
- `agent-hub export --split --out-dir <dir> [--org <id> ...]` writes one backup of the split form
  (`agent_hub.backup.export.write_split`): `hub-wide.jsonl` and `org-<id>.jsonl` of every named org, or of every org
  when none is named, from ONE snapshot of the running hub; a hub without any org is `failed org`. The files (mode
  0600) are written into a private partial directory next to `<dir>` (mode 0700), each written to the disk (`fsync`)
  when complete, then the directory itself, which is renamed to `<dir>` only then (and the rename written to the disk)
  and removed on any failure; when the `fsync` of the rename fails, `<dir>` is renamed back to its partial name in one
  step and removed (after `failed write`: only if the disk refuses the rename back does the complete `<dir>` stay, and
  if it refuses the removal, a partial directory with a free lock stays, which the next run reports as `failed
  leftover` or removes with `--clean-leftovers`): a directory of that name is always a whole backup, never part of
  one, also after a crash of the host; an existing `<dir>` is refused (`failed out_exists`), and a partial directory
  that is gone when it is renamed is `failed partial_gone`. The run creates its directory as
  `.<dir name>.<16 hex>.creating`, takes an exclusive `flock` on it, renames it to `.<dir name>.<16 hex>.partial`
  and holds the lock to its end, so one run per parent directory of `<dir>` works at a time - for runs on one host
  and a local file system (a `flock` is not seen by another host on a network file system; the backup directory of
  the deployment is a local disk of the hub's VM): a `.partial` directory
  of any name `.<name>.<16 hex>.partial` in the same parent whose lock is held belongs to a running backup and is
  refused (`failed running <path>`), never removed; one whose lock is free was left by a killed run (also of an earlier
  night under another `<dir>` name), as is a `.creating` directory whose lock is free and that is older than
  `CREATING_STALE_SECONDS`; both are refused (`failed leftover <path>`) unless `--clean-leftovers` removes exactly
  those directories, each under its lock (`_clear_leftovers`), so the parent holds only backups. The partial file of a
  killed `--out` run (`.<name>.<16 hex>.partial`, a file) holds no lock that tells it from a running one: it is never
  refused or removed. It prints `exported <file> <rows>` per file. `--split`
  and `--out-dir` go together and exclude `--out`, and `--clean-leftovers` needs `--split` (`failed out_dir`, also
  for a `<dir>` named like a leftover); an org named twice is `failed org`, and without `--split` exactly one `--org`
  is named (`failed org`).
- A row whose bytes lie in the hub's store (ADR-5846, `AGENT_HUB_BLOB_STORE_DIR`) is exported with its bytes, read
  from the store and checked; bytes that are missing or differ, or such a row without the setting, are `failed store`.
- A database error during an export of either form (a lost connection, a statement the database refuses) is `failed
  database` (exit code 1), never its message; a table lock the export does not get within its lock timeout, or a
  deadlock over one (`agent_hub.db.migrate.LOCK_TIMEOUT_MS`), is `failed lock`. The partial file or directory is
  removed.
- `agent-hub restore --in <file> [--in <file> ...]` (`agent_hub.backup.restore`) needs the hub configuration and
  `AGENT_HUB_OWNER_DATABASE`; it prints `restored <rows>` or `failed <step>`; `failed database` means that nothing is
  restored. The files are read line by line, never as a whole (HOT-36). After `restored <rows>` it vacuums the tables
  of the kept counts; `failed vacuum` means that everything is restored and only this vacuum is missing.
- `agent-hub rebuild-projections [--check]` (`agent_hub.backup.rebuild`) prints one JSON line
  `{"ok","check","rebuilt","differences"}`.

Exit codes: 0 success, 1 refused (`failed <step>`, or differences found by `--check`), 2 configuration error (the
message names the variable, never its value), 3 the database cannot be reached within `CONNECT_TIMEOUT_SECONDS`.
No output ever holds a value of the configuration or a database message.
"""

from __future__ import annotations

import argparse
import errno
import fcntl
import json
import os
import re
import secrets
import shutil
import sys
import time
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager, suppress
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, BinaryIO, TypeVar
from uuid import UUID

import psycopg
from psycopg_pool import PoolTimeout

from agent_hub.backup import rebuild
from agent_hub.backup.export import OrgUnknown, write_export, write_split
from agent_hub.backup.restore import SESSION_STATEMENTS, RestoreFailed, owner_string, restore, settle
from agent_hub.backup.tables import ValueUnwritable
from agent_hub.config import ConfigError, HubConfig, load_config
from agent_hub.db.migrate import OWNER_VARIABLE
from agent_hub.db.pool import open_pool
from agent_hub.storage import blobs

EXIT_REFUSED = 1
EXIT_CONFIG = 2
EXIT_UNAVAILABLE = 3
CONNECT_TIMEOUT_SECONDS = 30.0
FILE_MODE = 0o600
DIR_MODE = 0o700
Clock = Callable[[], datetime]
Writer = Callable[[psycopg.Connection[Any], BinaryIO], int]
"""One export form: writes its file to the stream with the connection; the number of rows."""
T = TypeVar("T")  # not the 3.12 form `def f[T]`: the package supports Python 3.11 (CONTRIBUTING.md)
CREATING_STALE_SECONDS = 3600
"""After how long a `.creating` directory whose lock is free counts as left by a killed run (`_clear_leftovers`):
far longer than the moment between its creation and its lock, so only a run stopped that long loses it (and then
refuses with `failed partial_gone` before it wrote anything)."""


def _now() -> datetime:
    return datetime.now(UTC)


CLOCK: list[Clock] = [_now]
"""The clock of `exported_at` (replaced by tests)."""


def _config(environ: Mapping[str, str]) -> HubConfig | None:
    try:
        return load_config({name: value for name, value in environ.items() if name != OWNER_VARIABLE})
    except ConfigError as error:
        print(f"agent-hub: {error}", file=sys.stderr)
        return None


def _refused(line: str) -> int:
    print(line, file=sys.stderr)
    return EXIT_REFUSED


def _connected(config: HubConfig, action: Callable[[psycopg.Connection[Any]], T]) -> T:  # noqa: UP047 - Python 3.11
    """`action` with one connection of the writer role (autocommit: the export opens its own snapshot)."""
    pool = open_pool(config.database, min_size=1, max_size=1, timeout=CONNECT_TIMEOUT_SECONDS, name="agent-hub-export")
    try:
        with pool.connection() as connection:
            connection.autocommit = True
            return action(connection)
    finally:
        pool.close()


class _Refused(Exception):
    """An export step refused; `line` is printed."""

    def __init__(self, line: str) -> None:
        super().__init__(line)
        self.line = line


def _private_file(path: Path) -> BinaryIO:
    """A new file of mode 0600 (refused when the name exists)."""
    return os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, FILE_MODE), "wb")


def _write_file(config: HubConfig, writer: Writer, target: Path) -> int:
    """Write the export to a private partial file next to `target` and link it to `target` when complete: an existing
    target is refused, also one created meanwhile (the link fails); the partial file is always removed. The complete
    file is written to the disk (`fsync`) before the link and the link before the call ends (`fsync` of the directory),
    so a crash of the host never leaves `target` with data that is not on the disk. When that last `fsync` fails,
    `target` is removed again (the link is this run's: an existing target was refused) and the error stays; only if
    the disk refuses that removal too does the complete file stay."""
    if target.exists():
        raise _Refused("failed out_exists")
    partial = target.with_name(f".{target.name}.{secrets.token_hex(8)}.partial")
    out = _private_file(partial)
    try:
        with out:
            count = _connected(config, lambda connection: writer(connection, out))
            out.flush()
            os.fsync(out.fileno())
        try:
            os.link(partial, target)
        except FileExistsError:
            raise _Refused("failed out_exists") from None
        try:
            _sync_dir(target.parent)  # the new name of the file
        except OSError:
            target.unlink(missing_ok=True)
            raise
    finally:
        partial.unlink()
    return count


CREATING = ".creating"
"""The suffix of a run's directory from its creation until the run holds its lock (`_write_dir`)."""
PARTIAL = ".partial"
"""The suffix of a run's directory while the run holds its lock and writes the files (`_write_dir`)."""


LEFTOVER = re.compile(r"\.[^/]+\.[0-9a-f]{16}(\.creating|\.partial)")
"""The names `_write_dir` gives the directory of a run: `.<dir name>.<16 hex digits>.creating` and `.partial`, of any
`<dir>` name (a nightly backup takes a new name each night, so a killed run of an earlier night has another one)."""


def leftovers(target: Path) -> list[Path]:
    """The directories of split backups in the parent directory of `target`, of a running run or left by a killed one
    of any `<dir>` name (`_clear_leftovers` tells them apart): exactly the names of `LEFTOVER`, directories only (a
    symbolic link of such a name is neither followed nor listed, a partial file of the `--out` form is no directory),
    sorted; none when the parent directory does not exist."""
    pattern = LEFTOVER
    try:
        found = list(target.parent.iterdir())
    except FileNotFoundError:
        return []
    return sorted(path for path in found if pattern.fullmatch(path.name) and path.is_dir() and not path.is_symlink())


def _lock_dir(path: Path) -> int | None:
    """An exclusive `flock` on the directory `path` (not followed when it is a symbolic link): its descriptor, which
    holds the lock until it is closed, or None when another process holds the lock (a running backup)."""
    descriptor = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        os.close(descriptor)
        return None
    return descriptor


def _stale(info: os.stat_result) -> bool:
    """The `.creating` directory of `info` (its `fstat`) is older than `CREATING_STALE_SECONDS`."""
    return time.time() - info.st_mtime > CREATING_STALE_SECONDS


def _clear_leftovers(target: Path, own: Path, *, clean: bool) -> None:
    """Refuse the directories of other runs in the parent directory of `target` (of any `<dir>` name), or with `clean`
    remove those of killed runs.

    Invariant: a directory is removed only while this run holds its exclusive lock, and only when its owner can no
    longer write into it. A `.partial` directory gets that name only from its owner, after the owner holds the lock
    (`_write_dir`), so a free lock on it means its owner is gone: it is a leftover (`failed leftover <path>`: it can be
    a whole uncompressed backup on a disk that is short already), and a held lock means a running backup (`failed
    running <path>`, never removed, also with `clean`). A `.creating` directory is empty and its owner may be between
    its creation and its lock: it is a leftover only when its lock is free and it is older than
    `CREATING_STALE_SECONDS`, and it is removed with `rmdir`, which never removes a directory that holds anything; an
    owner that resumes after that finds its directory gone when it renames it and refuses (`failed partial_gone`)
    before it wrote anything. A younger `.creating` directory, or one whose lock is held, is passed over: its run
    looks for this run's `.partial` directory once it holds its own lock and refuses, so at most one run goes on.
    `own` is this run's directory (`.partial`, locked)."""
    held: list[tuple[Path, int]] = []
    try:
        for path in leftovers(target):
            if path.name == own.name:
                continue
            try:
                descriptor = _lock_dir(path)
            except FileNotFoundError:  # its run ended meanwhile and removed it
                continue
            creating = path.suffix == CREATING
            if descriptor is None and not creating:
                raise _Refused(f"failed running {path}")
            if descriptor is None:  # a starting run holds it: it renames it to `.partial` next
                continue
            info = os.fstat(descriptor)
            # removed by another run between the open and the lock, or its run may be between its creation and its lock
            if info.st_nlink == 0 or (creating and not _stale(info)):
                os.close(descriptor)
                continue
            held.append((path, descriptor))
        for path, _descriptor in held:
            if not clean:
                raise _Refused(f"failed leftover {path}")
            if path.suffix == CREATING:
                os.rmdir(path)
            else:
                shutil.rmtree(path)
    finally:
        for _path, descriptor in held:
            os.close(descriptor)


@contextmanager
def _synced_file(path: Path) -> Iterator[BinaryIO]:
    """A new private file (`_private_file`) whose bytes are written to the disk (`fsync`) before it is closed, once
    the export wrote it completely."""
    with _private_file(path) as out:
        yield out
        out.flush()
        os.fsync(out.fileno())


def _sync_dir(path: Path) -> None:
    """Write the entries of the directory `path` to the disk (`fsync`)."""
    descriptor = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


RENAME_TARGET_ERRORS = (errno.EEXIST, errno.ENOTEMPTY, errno.ENOTDIR, errno.EISDIR)
"""The errors of the rename of a complete partial directory that mean `target` was created meanwhile (`failed
out_exists`): a file, or a directory that is not empty."""


def _publish(partial: Path, target: Path) -> None:
    """Rename the complete partial directory to `target`: a target created meanwhile is `failed out_exists`, a partial
    directory that is gone (removed by another process) `failed partial_gone`; every other error is OSError."""
    try:
        os.rename(partial, target)
    except OSError as error:
        if error.errno == errno.ENOENT:
            raise _Refused("failed partial_gone") from None
        if error.errno in RENAME_TARGET_ERRORS:
            raise _Refused("failed out_exists") from None
        raise


def _write_dir(config: HubConfig, orgs: list[UUID], target: Path, *, clean: bool) -> dict[str, int]:
    """Write one split backup into a private partial directory next to `target` and rename it to `target` when every
    file is complete, so a directory of that name is always a whole backup. The run creates its directory empty as
    `.<name>.<hex>.creating`, takes an exclusive lock on it and only then renames it to `.<name>.<hex>.partial` (the
    lock stays with the directory), holds the lock to its end and only then looks for the directories of other runs
    in the parent directory of `target`, of any name (`_clear_leftovers`), so a `.partial` directory with a free lock
    is always a leftover and of two runs into one parent directory at most one goes on. The lock is a `flock`: it
    holds between processes of one host on a local file system, not between hosts on a network file system. Every
    file and then the partial directory are written to the disk before the rename to `target`, and that rename before
    the run ends, so a crash of the host leaves no complete-looking name with incomplete data. An existing target is
    refused, a directory another process removed before its rename is `failed partial_gone`, and the directory of this
    run is always removed. When the `fsync` of the rename fails, `target` is renamed back to the partial name in one
    step (the lock stays with the directory) and removed under that name: only if the disk refuses the rename back does
    the complete `target` stay, and if it refuses the removal, a `.partial` directory with a free lock stays, which the
    next run reports as `failed leftover` or removes with `--clean-leftovers`; `target` never holds part of a backup.
    A target named like a leftover (`LEFTOVER`) is refused (`failed out_dir`): a later run with `--clean-leftovers`
    would remove it."""
    if LEFTOVER.fullmatch(target.name):
        raise _Refused("failed out_dir")
    if target.exists():
        raise _Refused("failed out_exists")
    signer = config.signer()
    stem = f".{target.name}.{secrets.token_hex(8)}"
    creating, partial = target.with_name(stem + CREATING), target.with_name(stem + PARTIAL)
    os.mkdir(creating, DIR_MODE)
    try:
        lock = os.open(creating, os.O_RDONLY | os.O_DIRECTORY)
    except FileNotFoundError:  # removed by another run as a stale leftover
        raise _Refused("failed partial_gone") from None
    try:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX)  # waits while another run only tries it (`_clear_leftovers`)
            os.rename(creating, partial)
        except FileNotFoundError:  # removed by another run as a stale leftover
            raise _Refused("failed partial_gone") from None
        _clear_leftovers(target, partial, clean=clean)
        written = _connected(
            config,
            lambda connection: write_split(
                connection,
                orgs,
                signer,
                lambda name: _synced_file(partial / name),
                CLOCK[0](),
                store=_store(config),
            ),
        )
        os.fsync(lock)  # the names of the files
        _publish(partial, target)
        try:
            _sync_dir(target.parent)  # the new name
        except OSError:  # `target` is this run's directory now: an existing one was refused
            with suppress(OSError):  # refused: the complete `target` stays
                os.rename(target, partial)  # back to this run's private name in one step; `finally` removes it
            raise
    finally:
        shutil.rmtree(partial, ignore_errors=True)
        shutil.rmtree(creating, ignore_errors=True)
        os.close(lock)
    return written


def _store(config: HubConfig) -> blobs.Store | None:
    """The hub's store of large bytes (ADR-5846), None in a configuration without one: the export then fails on the
    first row whose bytes lie there (`failed store`)."""
    return None if config.blob_store_dir is None else blobs.of(config.blob_store_dir)


def _orgs(values: list[str] | None) -> list[UUID]:
    """The named orgs; `failed org` for a name that is no UUID or an org named twice."""
    try:
        orgs = [UUID(value) for value in values or []]
    except ValueError:
        raise _Refused("failed org") from None
    if len(set(orgs)) != len(orgs):
        raise _Refused("failed org")
    return orgs


def _export_one(config: HubConfig, args: argparse.Namespace) -> None:
    """The self-contained export of one org (module docstring)."""
    orgs = _orgs(args.org)
    if len(orgs) != 1:
        raise _Refused("failed org")
    signer = config.signer()

    def writer(connection: psycopg.Connection[Any], out: BinaryIO) -> int:
        return write_export(connection, orgs[0], signer, out, CLOCK[0](), store=_store(config))

    if args.out is None:
        count = _connected(config, lambda connection: writer(connection, sys.stdout.buffer))
        sys.stdout.buffer.flush()
        print(f"exported {count}", file=sys.stderr)
    else:
        count = _write_file(config, writer, Path(args.out))
        print(f"exported {count}")


def _export(config: HubConfig, args: argparse.Namespace) -> int:
    if args.split != (args.out_dir is not None) or (args.split and args.out is not None):
        raise _Refused("failed out_dir")  # `--split` writes a directory, and only it does
    if args.clean_leftovers and not args.split:
        raise _Refused("failed out_dir")
    try:
        if args.split:
            written = _write_dir(config, _orgs(args.org), Path(args.out_dir), clean=args.clean_leftovers)
            for name, count in written.items():
                print(f"exported {name} {count}")
        else:
            _export_one(config, args)
    except OrgUnknown:
        raise _Refused("failed org") from None
    except ValueUnwritable:
        raise _Refused("failed value_unwritable") from None
    except blobs.StoreError:  # bytes of a row are missing, damaged or without a store: never half an export
        raise _Refused("failed store") from None
    except OSError:
        raise _Refused("failed write") from None
    except PoolTimeout:
        raise  # not reachable at all: exit code 3 (`export_command`)
    except (psycopg.errors.LockNotAvailable, psycopg.errors.DeadlockDetected):  # `migrate.LOCK_TIMEOUT_MS`
        raise _Refused("failed lock") from None
    except psycopg.Error:  # a lost connection or another database error during the export: never its message
        raise _Refused("failed database") from None
    return 0


def export_command(args: argparse.Namespace) -> int:
    """`agent-hub export` (module docstring)."""
    config = _config(os.environ)
    if config is None:
        return EXIT_CONFIG
    try:
        return _export(config, args)
    except PoolTimeout:
        print("agent-hub: the hub database is not reachable", file=sys.stderr)
        return EXIT_UNAVAILABLE
    except _Refused as refused:
        return _refused(refused.line)


def _restored(connection: psycopg.Connection[Any], role: str, contents: list[Path], config: HubConfig) -> int:
    """Restore the files, tell their rows and vacuum the tables the restore counted; the exit code."""
    try:
        for statement in SESSION_STATEMENTS:
            connection.execute(statement)
    except psycopg.Error:  # nothing is restored yet
        return _refused("failed database")
    try:
        count = restore(connection, role, contents, config)
    except RestoreFailed as failure:
        return _refused(f"failed {failure.step}")
    print(f"restored {count}", flush=True)
    try:
        settle(connection)
    except psycopg.Error:  # everything is restored: the vacuum alone is missing
        return _refused("failed vacuum")
    return 0


def restore_command(args: argparse.Namespace) -> int:
    """`agent-hub restore` (module docstring)."""
    config = _config(os.environ)
    if config is None:
        return EXIT_CONFIG
    try:
        owner = owner_string(os.environ)
    except RestoreFailed as failure:
        print(f"failed {failure.step}", file=sys.stderr)
        return EXIT_CONFIG
    contents = [Path(name) for name in args.inputs]
    try:
        for path in contents:  # readable before the database is touched; read line by line by the restore
            with path.open("rb"):
                pass
    except OSError:
        return _refused("failed file:read")
    try:
        connection = owner.connect(autocommit=True)
    except psycopg.OperationalError:
        print("agent-hub: the hub database is not reachable", file=sys.stderr)
        return EXIT_UNAVAILABLE
    with connection:
        return _restored(connection, owner.role, contents, config)


def rebuild_command(args: argparse.Namespace) -> int:
    """`agent-hub rebuild-projections` (module docstring)."""
    config = _config(os.environ)
    if config is None:
        return EXIT_CONFIG
    try:
        pool = open_pool(
            config.database, min_size=1, max_size=1, timeout=CONNECT_TIMEOUT_SECONDS, name="agent-hub-rebuild"
        )
    except PoolTimeout:
        print("agent-hub: the hub database is not reachable", file=sys.stderr)
        return EXIT_UNAVAILABLE
    try:
        with pool.connection() as connection:
            connection.autocommit = True
            result = rebuild.rebuild(connection, config, check=args.check)
    except Exception:  # a database or a log error: never its message (module docstring)
        return _refused("failed rebuild")
    finally:
        pool.close()
    report = result.report(check=args.check)
    print(json.dumps(report, separators=(",", ":")))
    return 0 if report["ok"] else EXIT_REFUSED


def register(subparsers: argparse._SubParsersAction[Any]) -> None:
    """Add `export`, `restore` and `rebuild-projections`."""
    export_parser = subparsers.add_parser(
        "export", help="write the export file agent-hub-export-v1 of one org, or with --split every file of one backup"
    )
    export_parser.add_argument(
        "--org", action="append", help="the org ID (with --split: repeatable, default every org)"
    )
    export_parser.add_argument(
        "--split", action="store_true", help="write the hub-wide file and the org files of one backup from one snapshot"
    )
    export_parser.add_argument("--out-dir", help="with --split: the directory to write (new)")
    export_parser.add_argument(
        "--clean-leftovers",
        action="store_true",
        help=(
            "with --split: remove the directories that killed runs left in the parent directory of --out-dir, of any"
            " name (.<name>.<16 hex>.partial, and .creating older than an hour)"
        ),
    )
    export_parser.add_argument("--out", help="the file to write (new; default: stdout)")
    export_parser.set_defaults(handler=export_command)
    restore_parser = subparsers.add_parser(
        "restore",
        help="restore self-contained org exports or every file of a split backup into an empty migrated database"
        " (owner role, AGENT_HUB_OWNER_DATABASE)",
    )
    restore_parser.add_argument(
        "--in", dest="inputs", action="append", required=True, help="an export file (an org file or a hub-wide file)"
    )
    restore_parser.set_defaults(handler=restore_command)
    rebuild_parser = subparsers.add_parser("rebuild-projections", help="rebuild every projection from its sources")
    rebuild_parser.add_argument(
        "--check", action="store_true", help="compare the rebuilt state with the stored one and roll back"
    )
    rebuild_parser.set_defaults(handler=rebuild_command)
