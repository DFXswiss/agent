"""Whether a pack is a whole repository of the commits it was asked for (ADR-4717).

`github.bundle` writes GitHub's pack into a bundle unread: `git clone` in the work VM checks it. A pack from the Git
mirror is checked here first, so a wrong one leads to the read from GitHub and never to a bundle that does not clone.
`check(pack, wants, limit=)` reads every object under the ID its content has (`gitwire.entries`) and holds the pack to
one rule: every wanted commit is in it, and so is everything an object of it names - of a commit its tree and its
parents, of a tree its files and subtrees, each as the kind it is named as. Then everything the wanted commits reach is
there. The commit of a submodule belongs to another repository and is not looked for.

Only what names other objects is read of a commit and a tree, not their form (`gitobj.tree_entries` refuses modes git no
longer writes, and an old history holds some that `git clone` takes). `limit` bounds the bytes all objects unpack to
(`gitwire.entries`); the IDs are what is kept in memory, no content but the bases of later deltas (`KEPT`).

The whole history of a large repository is minutes of Python at worst: 39 s for a pack of 150 MB with 427,035 objects
that unpack to 8.6 GB (measured 2026-12-31, one core). `check_apart` runs the check in a process of its own, so it never
holds the interpreter lock the daemon's event loop needs (as `contexts.offload`, HOT-40), but not in one of the two
workers there, where a checkpoint would wait for it. It ends after `SECONDS`, whatever a pack is made of and whatever
the process does: `check` looks at the time between two objects, and the caller of `check_apart` waits for the process
no longer than `SECONDS`, then ends it (`SIGTERM`, after `END_SECONDS` `SIGKILL`) and collects it. So a process that
hangs inside one object, or before the first, never holds the read from GitHub up. At most `CHECKS` of them run at
once: one more raises `ChecksBusy` at once and never waits, because the read from GitHub, which needs no check, is
there at any time.

The limits of that bound: `SECONDS` runs from the call and no verdict is taken after it, but two steps of the caller
are not ended at it. The start of the process (`Process.start`: a fork and an exec of the interpreter, no work on the
pack) runs in the calling thread to its end, and ending a process that did not answer takes up to `END_SECONDS` after
`SIGTERM` and the same again before `SIGKILL`. So `check_apart` returns at most 2 x `END_SECONDS`, and the time the
system needs to kill and collect a process, after `SECONDS` plus what the start took beyond it.
"""

from __future__ import annotations

import multiprocessing
import re
import threading
import time
from multiprocessing.connection import Connection
from multiprocessing.process import BaseProcess
from pathlib import Path

from agent_runner.github import gitobj, gitwire

LIMIT = 16 * 1024 * 1024 * 1024
"""The most bytes the objects and deltas of a repository's pack may unpack to: nearly twice what the measured history of
150 MB needs."""
KEPT = 256 * 1024 * 1024
"""How much stays unpacked for later deltas: with the 64 MiB of a single commit the measured pack took 58 s."""
SECONDS = 180.0
"""How long a check may take before the pack counts as not given, the start of its process included."""
END_SECONDS = 5.0
"""How long the process of a check has to end by itself, and after `SIGTERM`, before it is killed."""
CHECKS = 2
"""How many checks run at once in this process: each takes a core for up to `SECONDS` and about 650 MiB, and the device
needs both for its sessions. Two let a large history and another bundle pass side by side."""
_slots = threading.BoundedSemaphore(CHECKS)

_TREES = {
    fmt: re.compile(rb"([0-7]{5,6}) ([^\0]+)\0(.{%d})" % (size // 2), re.DOTALL)
    for fmt, size in gitobj.OID_LENGTHS.items()
}
_COMMITS = {
    fmt: re.compile(rb"tree ([0-9a-f]{%d})\n((?:parent [0-9a-f]{%d}\n)*)author " % (size, size))
    for fmt, size in gitobj.OID_LENGTHS.items()
}
_DIRECTORY = frozenset({b"40000", b"040000"})
_SUBMODULE = gitobj.SUBMODULE_MODE.encode()


class ChecksBusy(Exception):
    """`CHECKS` checks run already, so this pack was not checked."""


class CheckDied(Exception):
    """The process of a check ended without a verdict, so this pack was not checked."""


def _named(kind: str, content: bytes, fmt: str, named: dict[str, set[bytes]]) -> None:
    """Add what the commit or tree `content` names to `named`, by kind."""
    if kind == "commit":
        head = _COMMITS[fmt].match(content)
        if head is None:
            raise gitwire.WireInvalid("a commit of the pack names no tree")
        named["tree"].add(bytes.fromhex(head[1].decode()))
        named["commit"].update(bytes.fromhex(line[7:].decode()) for line in head[2].splitlines())
    elif kind == "tree" and content:
        # the last entry ends with a NUL and its ID; with that NUL there every search below ends at the next one, so a
        # malformed tree cannot make it search the rest again from each position
        read, size = 0, gitobj.OID_LENGTHS[fmt] // 2
        if content[-size - 1 : -size] != b"\0":
            raise gitwire.WireInvalid("a tree of the pack is malformed")
        for mode, name, oid in _TREES[fmt].findall(content):
            read += len(mode) + len(name) + len(oid) + 2
            if mode in _DIRECTORY:
                named["tree"].add(oid)
            elif mode != _SUBMODULE:
                named["blob"].add(oid)
        if read != len(content):
            raise gitwire.WireInvalid("a tree of the pack is malformed")


def check(pack: memoryview, wants: list[str], *, limit: int = LIMIT, seconds: float = SECONDS) -> None:
    """`gitwire.WireInvalid` unless the pack `gitwire.PackCheck` accepted is whole for `wants` (module docstring);
    `TimeoutError` after `seconds`."""
    fmt, until = gitobj.object_format(wants[0]), time.monotonic() + seconds
    held: dict[str, set[bytes]] = {kind: set() for kind in gitwire.KINDS.values()}
    named: dict[str, set[bytes]] = {"commit": {bytes.fromhex(want) for want in wants}, "tree": set(), "blob": set()}
    for sha, kind, content in gitwire.entries(pack, fmt, limit=limit, kept=KEPT):
        held[kind].add(bytes.fromhex(sha))
        _named(kind, content, fmt, named)
        if time.monotonic() > until:
            raise TimeoutError
    if any(not oids <= held[kind] for kind, oids in named.items()):
        raise gitwire.WireInvalid("the pack lacks an object its commits reach")


def check_file(path: Path, wants: list[str], seconds: float = SECONDS) -> None:
    """`check` of the pack in the plain file `path` (runs in the process of `check_apart`)."""
    check(gitwire.mapped(path), wants, seconds=seconds)


def _worked(path: Path, wants: list[str], seconds: float, verdict: Connection) -> None:
    """The process of a check: send None for a whole pack, else what `check_file` raised."""
    try:
        check_file(path, wants, seconds)
    except Exception as error:
        verdict.send(error)
    else:
        verdict.send(None)
    finally:
        verdict.close()


def _ended(worker: BaseProcess, *, at_once: bool) -> None:
    """End the process `worker` and collect it: it gets `END_SECONDS` to end by itself unless `at_once`, then the same
    after `SIGTERM`, then it is killed, which nothing it does can hold up."""
    if not at_once:
        worker.join(END_SECONDS)
    if worker.is_alive():
        worker.terminate()
        worker.join(END_SECONDS)
    if worker.is_alive():
        worker.kill()
        worker.join()
    worker.close()


def _apart(path: Path, wants: list[str], seconds: float) -> None:
    """`check_file` in a process of its own, waited for in the calling thread until `seconds` after this call began,
    the start of the process included: a verdict counts only before that moment. The start itself and the end of a
    process that did not answer are not cut short (module docstring, the limits of the bound)."""
    deadline = time.monotonic() + seconds
    context = multiprocessing.get_context("spawn")
    verdict, sent = context.Pipe(duplex=False)
    worker = context.Process(target=_worked, args=(path, wants, seconds, sent), daemon=True)
    answered = False
    try:
        worker.start()
        sent.close()  # only the process holds the sending end now: its death ends the wait below
        left = deadline - time.monotonic()
        if left <= 0 or not verdict.poll(left):  # after the deadline also a verdict that is there already is none
            raise TimeoutError
        try:
            error = verdict.recv()
        except EOFError:
            raise CheckDied from None
        if time.monotonic() > deadline:  # this thread stood still before or after the wait: the verdict came late
            raise TimeoutError
        answered = True
    finally:
        verdict.close()
        if worker.pid is not None:
            _ended(worker, at_once=not answered)
    if error is not None:
        try:
            raise error
        finally:  # no cycle with its traceback (`GitHubClient._ask`)
            del error


def check_apart(path: Path, wants: list[str], *, seconds: float = SECONDS) -> None:
    """`check_file` in a process of its own (module docstring), waited for in the calling thread: call it in the
    `bulkio` pool. `TimeoutError` after `seconds`, whatever the process does then: it is ended and collected before
    this returns, which can take up to 2 x `END_SECONDS` more (module docstring, the limits of the bound). A process
    that died raises `CheckDied`, and `ChecksBusy` says that none was started."""
    if not _slots.acquire(blocking=False):
        raise ChecksBusy
    try:
        _apart(path, wants, seconds)
    finally:
        _slots.release()
