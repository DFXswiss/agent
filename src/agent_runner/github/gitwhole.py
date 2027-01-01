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
workers there, where a checkpoint would wait for it. It ends after `SECONDS`, whatever a pack is made of. At most
`CHECKS` of them run at once: one more raises `ChecksBusy` at once and never waits, because the read from GitHub, which
needs no check, is there at any time.
"""

from __future__ import annotations

import multiprocessing
import re
import threading
import time
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

from agent_runner.github import gitobj, gitwire

LIMIT = 16 * 1024 * 1024 * 1024
"""The most bytes the objects and deltas of a repository's pack may unpack to: nearly twice what the measured history of
150 MB needs."""
KEPT = 256 * 1024 * 1024
"""How much stays unpacked for later deltas: with the 64 MiB of a single commit the measured pack took 58 s."""
SECONDS = 180.0
"""How long a check may take before the pack counts as not given."""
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


def check_file(path: Path, wants: list[str]) -> None:
    """`check` of the pack in the plain file `path` (runs in the process of `check_apart`)."""
    check(gitwire.mapped(path), wants)


def check_apart(path: Path, wants: list[str]) -> None:
    """`check_file` in a process of its own (module docstring), waited for in the calling thread: call it in the
    `bulkio` pool. A process that died raises `BrokenProcessPool`, and `ChecksBusy` says that none was started."""
    if not _slots.acquire(blocking=False):
        raise ChecksBusy
    try:
        with ProcessPoolExecutor(max_workers=1, mp_context=multiprocessing.get_context("spawn")) as apart:
            apart.submit(check_file, path, wants).result()
    finally:
        _slots.release()
