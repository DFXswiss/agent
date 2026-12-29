"""The log of an ended CI check on the device that ran it (ADR-889, amendment of 2026-12-29; spec 16 section 18.1).

The hub stores no full log (ADR-080, owner decisions of 2026-12-12 and 2026-12-14: it stores what the hub gets, not what
happens locally). So the device that ran the check keeps the output, and a reader gets it page by page through the hub,
which only hands the sealed pages on (`ci.logreads`, `agent_hub.cilogs`):

- `keep`: before the check's VM goes, the last `LOG_MAX` bytes of its output are read out of the VM in pieces of
  `PIECE` bytes, masked as a whole (`ci.tail.masked`) and written sealed with the key of the check's task
  (`sealfile`) to `<home>/ci-logs/<workgroup>/<job>.<task>`. The wipe of the task destroys the key, and with it the
  log (ADR-776). Masking megabytes of text holds the interpreter lock for seconds, so it runs in a worker process
  (`contexts.offload`). A log that cannot be read or written is logged and missing; it never changes the check's end.
- The file is one JSON line `{"missing": <bytes of the output before the kept part>}` and the masked text as UTF-8.
- `page`: at most `PAGE_BYTES` bytes from an offset into the masked text, cut at a character. None: not kept here.
- `sweep`: a log older than `KEEP_S` goes, then the oldest ones until all together hold at most `TOTAL_MAX` bytes.

The key is the job ID (`j-<12 hex>`), which the `ci.check` event names as `job_id`: a check that ran on another device
than its controller has another check ID there (ML-20, `ci.placed`).
"""

from __future__ import annotations

import json
import os
import re
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from agent_runner import bulkio, sealfile, taskkeys
from agent_runner.contexts import offload
from agent_runner.crypto.errors import CryptoError
from agent_runner.identity import ensure_private_dir
from agent_runner.workvm import jobs

DIRECTORY = "ci-logs"
"""`<home>/ci-logs`."""
LOG_MAX = 16 * 1024 * 1024
"""The last bytes of a check's output that are kept."""
PIECE = 1024 * 1024
PAGE_BYTES = 40 * 1024
"""The most bytes of text one page holds: JSON escapes make at most six times as much, which still fits the 256 KiB of a
sealed body (`crypto.event.MAX_CT_BYTES`)."""
KEEP_S = 14 * 86400
TOTAL_MAX = 1024 * 1024 * 1024
_UUID = r"[0-9a-f]{8}-[0-9a-f]{4}-7[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}"
_WG = re.compile(_UUID)
_NAME = re.compile(rf"(j-[0-9a-f]{{12}})\.({_UUID})")
_HEAD_MAX = 64


@dataclass(frozen=True)
class Page:
    """One page of a kept log: `text` from byte `offset`, the next page's offset (None: this is the last one), the size
    of the kept text, and `missing`, the bytes of the output before it that were not kept."""

    task_id: str
    offset: int
    next_offset: int | None
    size: int
    missing: int
    text: str


def root_of(home: Path) -> Path:
    return Path(home) / DIRECTORY


async def read_output(shell: Callable[..., Awaitable[Any]], job_id: str) -> tuple[bytes, int]:
    """The last `LOG_MAX` bytes of the ended job's output and the number of bytes before them (`WorkVmError` when the VM
    does not answer)."""

    async def piece(offset: int, limit: int) -> jobs.Piece:
        argv = jobs.wait_argv(job_id, offset, limit, 0)
        answer = await shell(argv, stdin=None, timeout=30.0, limit=jobs.HEADER_LIMIT + limit + 1)
        return jobs.parse_piece(answer, limit=limit)

    size = (await piece(0, 0)).output_bytes
    start = at = max(0, size - LOG_MAX)
    found: list[bytes] = []
    while at < size:
        got = await piece(at, min(PIECE, size - at))
        if got.start != at or not got.body:
            break  # the output shrank: what was read is what there is
        found.append(got.body)
        at += len(got.body)
    return b"".join(found), start


def write(path: Path, output: bytes, missing: int, seal: sealfile.Seal) -> int:
    """Mask `output` and write the log sealed (runs in a worker process); the size of the kept text."""
    from agent_runner.ci.tail import masked  # noqa: PLC0415 - the worker process imports it

    text = masked(jobs.text(output)).encode("utf-8")
    part = path.with_name(path.name + ".part")
    try:
        with sealfile.open_write(part, seal) as out:
            out.write(json.dumps({"missing": missing}).encode("ascii") + b"\n")
            out.write(text)
        os.replace(part, path)
    finally:
        part.unlink(missing_ok=True)
    return len(text)


def _place(root: Path, wg_id: str, task_id: str, job_id: str) -> tuple[Path, sealfile.Seal]:
    name = f"{job_id}.{task_id}"
    if _WG.fullmatch(wg_id) is None or _NAME.fullmatch(name) is None:
        raise ValueError(name)
    ensure_private_dir(root)
    ensure_private_dir(root / wg_id)
    return root / wg_id / name, sealfile.task_seal(task_id)


async def keep(root: Path, shell: Callable[..., Awaitable[Any]], *, wg_id: str, task_id: str, job_id: str) -> int:
    """Keep the log of an ended job (module docstring); the size of the kept text."""
    output, missing = await read_output(shell, job_id)
    path, seal = await bulkio.run(_place, root, wg_id, task_id, job_id)
    size = await offload.call(write, path, output, missing, seal)
    await bulkio.run(sweep, root)
    return size


def _kept(root: Path) -> list[tuple[float, int, Path]]:
    """`(changed, bytes, path)` of every file below `root`, oldest first."""
    found = []
    for directory in root.iterdir() if root.is_dir() else ():
        for path in directory.iterdir() if directory.is_dir() else ():
            try:
                facts = path.lstat()
            except FileNotFoundError:
                continue
            found.append((facts.st_mtime, facts.st_size, path))
    return sorted(found)


def sweep(root: Path, now: float | None = None) -> int:
    """Remove the logs beyond the age or the size of all (module docstring); how many."""
    files = _kept(root)
    total, limit = sum(size for _at, size, _path in files), (time.time() if now is None else now) - KEEP_S
    removed = 0
    for changed, size, path in files:
        if changed >= limit and total <= TOTAL_MAX:
            break
        path.unlink(missing_ok=True)
        total -= size
        removed += 1
    return removed


def _cut(data: bytes, last: bool) -> bytes:
    """`data` without the first bytes of a character that goes on after it (the text is valid UTF-8)."""
    if last:
        return data
    for back in range(1, min(4, len(data)) + 1):
        lead = data[-back]
        if lead & 0xC0 == 0x80:
            continue
        width = 1 if lead < 0x80 else 2 if lead < 0xE0 else 3 if lead < 0xF0 else 4
        return data if width <= back else data[:-back]
    return data


def page(root: Path, wg_id: str, job_id: str, offset: int) -> Page | None:
    """One page of the job's log (file work: in the bulk-file pool); None when this device keeps none, its task was
    wiped or the file does not open. An offset beyond the end answers an empty last page."""
    directory = root / wg_id
    if _WG.fullmatch(wg_id) is None or not directory.is_dir():
        return None
    for path in directory.glob(f"{job_id}.*"):
        named = _NAME.fullmatch(path.name)
        if named is None:
            continue
        key = taskkeys.current().key(named[2], create=False)
        if key is None:
            continue
        try:
            seal = sealfile.Seal(named[2], key)
            whole = sealfile.plain_size(path, seal)
            with sealfile.open_read(path, seal) as source:
                head = source.readline(_HEAD_MAX)
                size = whole - len(head)
                at = min(offset, size)
                source.seek(len(head) + at)
                data = source.read(PAGE_BYTES)
                missing = json.loads(head)["missing"]
        except (CryptoError, OSError, ValueError, KeyError, TypeError):
            continue
        # an offset inside a character starts at the next one, as a reader with a made-up offset expects
        skip = next((n for n, byte in enumerate(data[:4]) if byte & 0xC0 != 0x80), 0)
        body = _cut(data[skip:], at + len(data) >= size)
        start, end = at + skip, at + skip + len(body)
        return Page(named[2], start, end if end < size else None, size, int(missing), body.decode("utf-8", "replace"))
    return None
