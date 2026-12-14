"""CLI of the backup area (ADR-027 section 4): `export`, `restore`, `rebuild-projections` (02-data-model.md 1.3, 3).

- `agent-hub export --org <id> [--out <file>]` writes the org's export (`agent_hub.backup.export`) to the file (written
  with mode 0600 to a partial file next to it and linked to its name when complete; an existing file is never
  overwritten) or to
  stdout, and prints `exported <rows>` (on stderr when the file goes to stdout). It reads as the writer role
  (`AGENT_HUB_DATABASE`, the hub's configuration) and signs with the hub key.
- `agent-hub export --split --out-dir <dir> [--org <id> ...]` writes one backup of the split form
  (`agent_hub.backup.export.write_split`): `hub-wide.jsonl` and `org-<id>.jsonl` of every named org, or of every org
  when none is named, from ONE snapshot of the running hub; a hub without any org is `failed org`. The files (mode
  0600) are written into a private partial directory next to `<dir>` (mode 0700), each written to the disk (`fsync`)
  when complete, then the directory itself, which is renamed to `<dir>` only then (and the rename written to the disk)
  and removed on any failure: a directory of that name is always a whole backup, also after a crash of the host; an
  existing `<dir>` is refused (`failed out_exists`), and a partial directory that is gone when it is renamed is `failed
  partial_gone`. The run holds an exclusive `flock` on its partial directory from its creation to its end, so one run
  per `<dir>` works at a time: a partial directory of the same `<dir>` (`.<dir name>.<16 hex>.partial`) whose lock is
  held belongs to a running backup and is refused (`failed running <path>`), never removed; one whose lock is free was
  left by a killed run and is refused (`failed leftover <path>`) unless `--clean-leftovers` removes exactly those
  directories, each under its lock. It prints `exported <file> <rows>` per file. `--split` and `--out-dir` go together
  and exclude `--out`, and `--clean-leftovers` needs `--split` (`failed out_dir`); an org named twice is `failed org`,
  and without `--split` exactly one `--org` is named (`failed org`).
- A database error during an export of either form (a lost connection, a statement the database refuses) is `failed
  database` (exit code 1), never its message; a table lock the export does not get within its lock timeout, or a
  deadlock over one (`agent_hub.backup.export.LOCK_TIMEOUT_MS`), is `failed lock`. The partial file or directory is
  removed.
- `agent-hub restore --in <file> [--in <file> ...]` (`agent_hub.backup.restore`) needs the hub configuration and
  `AGENT_HUB_OWNER_DATABASE`; it prints `restored <rows>` or `failed <step>`. The files are read line by line, never
  as a whole (HOT-36).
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
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, BinaryIO
from uuid import UUID

import psycopg
from psycopg_pool import PoolTimeout

from agent_hub.backup import rebuild
from agent_hub.backup.export import OrgUnknown, write_export, write_split
from agent_hub.backup.restore import SESSION_STATEMENTS, RestoreFailed, owner_string, restore
from agent_hub.backup.tables import ValueUnwritable
from agent_hub.config import ConfigError, HubConfig, load_config
from agent_hub.db.migrate import OWNER_VARIABLE
from agent_hub.db.pool import open_pool

EXIT_REFUSED = 1
EXIT_CONFIG = 2
EXIT_UNAVAILABLE = 3
CONNECT_TIMEOUT_SECONDS = 30.0
FILE_MODE = 0o600
DIR_MODE = 0o700
Clock = Callable[[], datetime]
Writer = Callable[[psycopg.Connection[Any], BinaryIO], int]
"""One export form: writes its file to the stream with the connection; the number of rows."""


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


def _connected[T](config: HubConfig, action: Callable[[psycopg.Connection[Any]], T]) -> T:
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
    target is refused, also one created meanwhile (the link fails); the partial file is always removed."""
    if target.exists():
        raise _Refused("failed out_exists")
    partial = target.with_name(f".{target.name}.{secrets.token_hex(8)}.partial")
    out = _private_file(partial)
    try:
        with out:
            count = _connected(config, lambda connection: writer(connection, out))
        try:
            os.link(partial, target)
        except FileExistsError:
            raise _Refused("failed out_exists") from None
    finally:
        partial.unlink()
    return count


def leftovers(target: Path) -> list[Path]:
    """The partial directories of split backups of `target` next to it, of a running run (its lock held) or left by a
    killed one (`_clear_leftovers` tells them apart): exactly the names `.<target name>.<16 hex digits>.partial` that
    `_write_dir` uses, directories only (a symbolic link of such a name is neither followed nor listed), sorted; none
    when the directory of `target` does not exist."""
    pattern = re.compile(rf"\.{re.escape(target.name)}\.[0-9a-f]{{16}}\.partial")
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


def _clear_leftovers(target: Path, own: Path, *, clean: bool) -> None:
    """Refuse a partial directory of another run for `target`: one whose lock is held belongs to a running backup
    (`failed running <path>`, never removed, also with `clean`); one whose lock is free was left by a killed run
    (`failed leftover <path>`: it can be a whole uncompressed backup on a disk that is short already), or with `clean`
    it is removed while this run holds its lock. `own` is this run's partial directory."""
    held: list[tuple[Path, int]] = []
    try:
        for path in leftovers(target):
            if path.name == own.name:
                continue
            try:
                descriptor = _lock_dir(path)
            except FileNotFoundError:  # its run ended meanwhile and removed it
                continue
            if descriptor is None:
                raise _Refused(f"failed running {path}")
            held.append((path, descriptor))
        for path, _descriptor in held:
            if not clean:
                raise _Refused(f"failed leftover {path}")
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
    file is complete, so a directory of that name is always a whole backup. The run holds an exclusive lock on its
    partial directory from its creation to its end and only then looks for other partial directories of `target`
    (`_clear_leftovers`), so of two runs that start together at most one goes on. Every file and then the partial
    directory are written to the disk before the rename, and the rename before the run ends, so a crash of the host
    leaves no complete-looking name with incomplete data. An existing target is refused, and the partial directory of
    this run is always removed."""
    if target.exists():
        raise _Refused("failed out_exists")
    signer = config.signer()
    partial = target.with_name(f".{target.name}.{secrets.token_hex(8)}.partial")
    os.mkdir(partial, DIR_MODE)
    lock = os.open(partial, os.O_RDONLY | os.O_DIRECTORY)
    try:
        fcntl.flock(lock, fcntl.LOCK_EX)  # a new directory of a random name: nobody else holds its lock
        _clear_leftovers(target, partial, clean=clean)
        written = _connected(
            config,
            lambda connection: write_split(
                connection, orgs, signer, lambda name: _synced_file(partial / name), CLOCK[0]()
            ),
        )
        os.fsync(lock)  # the names of the files
        _publish(partial, target)
        _sync_dir(target.parent)  # the new name
    finally:
        shutil.rmtree(partial, ignore_errors=True)
        os.close(lock)
    return written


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
        return write_export(connection, orgs[0], signer, out, CLOCK[0]())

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
    except OSError:
        raise _Refused("failed write") from None
    except PoolTimeout:
        raise  # not reachable at all: exit code 3 (`export_command`)
    except (psycopg.errors.LockNotAvailable, psycopg.errors.DeadlockDetected):  # `export.LOCK_TIMEOUT_MS`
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
    try:
        with connection:
            for statement in SESSION_STATEMENTS:
                connection.execute(statement)
            count = restore(connection, owner.role, contents, config)
    except RestoreFailed as failure:
        return _refused(f"failed {failure.step}")
    print(f"restored {count}")
    return 0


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
        help="with --split: remove the partial directories an earlier, killed run left for the same --out-dir",
    )
    export_parser.add_argument("--out", help="the file to write (new; default: stdout)")
    export_parser.set_defaults(handler=export_command)
    restore_parser = subparsers.add_parser(
        "restore", help="restore org exports into an empty migrated database (owner role, AGENT_HUB_OWNER_DATABASE)"
    )
    restore_parser.add_argument("--in", dest="inputs", action="append", required=True, help="an export file")
    restore_parser.set_defaults(handler=restore_command)
    rebuild_parser = subparsers.add_parser("rebuild-projections", help="rebuild every projection from its sources")
    rebuild_parser.add_argument(
        "--check", action="store_true", help="compare the rebuilt state with the stored one and roll back"
    )
    rebuild_parser.set_defaults(handler=rebuild_command)
