"""What the runner sends to GitHub over Git's smart HTTP protocol (`git-receive-pack`; ADR-370 addendum of 2026-12-26,
"Git data travels over the Git protocol"): the objects of a commit and the moves of a branch, which cost no request of
the REST quota that way. The `git` binary is not used, and nothing here is needed: when a push fails, for whatever
reason, the caller does the same over REST, whose answer names the failure as before - except the deletion of a branch,
which only a push makes (`remove`).

**The request** (gitprotocol-http, gitprotocol-pack): `GET .../info/refs?service=git-receive-pack` offers the refs with
their objects and the server's capabilities (`Offer`); `POST .../git-receive-pack` carries one command `<old> <new>
<ref>` per ref (`Update`; `zero` for a ref that is not there), the capabilities `report-status` and - where the server
offers it - `object-format`, and a pack of the objects (`pack`) - none when every command deletes. The
server compares `<old>` with the ref under its lock, so a ref that moved meanwhile is refused, never overwritten. Its
report names every command `ok` or `ng` with a reason; anything but `ok` for each one is `Refused`.

**The move of a branch** (`move`): one command and an empty pack, for a commit GitHub holds already. Whether the move
may be made is the caller's to know: Git itself takes one that is no fast-forward.

**The deletion of a branch** (`remove`): one command from the commit the branch must be at to `zero`, and no pack.
It is the only way a branch is deleted: the comparison of its head is GitHub's own, under the lock of the ref, and a
push that fails ends the deletion: no other request deletes a branch.

**Content for a commit** (`held`): GitHub signs a commit, or takes a signature, only at `POST /repos/{r}/git/commits`
(`commit`), so that request stays; its tree must exist at GitHub before. The new blobs and trees therefore come with one
push of a temporary ref, whose commit holds the tree, and the ref is deleted when the request is done, also when it
failed. The ref is `refs/agent/transfer/<UUIDv7>`: outside `refs/heads/` and `refs/tags/`, the only names a branch or
tag rule, a pull request or a workflow can mean, and new for every use, so two of them never meet. A ref left behind (a
daemon that ended in between) is deleted at the end of a later one, once this daemon has seen it for `STALE_S` by its
own clock: the time in a name is another device's, whose clock may be wrong, and nobody uses a ref longer than
`HELD_S`, so a transfer that still runs elsewhere is never deleted. GitHub documents
neither a ref outside those two names nor that the REST API sees objects that came with a push at once; both hold in
practice, and a refusal of either only costs the REST requests of before.

The token goes as `GitHubClient` sends it to the configured web host; it is in no message and no log line.
"""

from __future__ import annotations

import asyncio
import time
import zlib
from collections.abc import AsyncIterator, Callable, Collection, Iterable, Sequence
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from agent_runner import bulkio
from agent_runner.crypto import ids
from agent_runner.github import gitobj, gitwire, signing

if TYPE_CHECKING:
    from agent_runner.github.client import GitHubClient

HEADS = "refs/heads/"
TRANSFER = "refs/agent/transfer/"
"""Where the temporary refs are (`held`)."""
HELD_S = 1800.0
"""How long the objects a temporary ref holds are used; what is not done by then goes over REST (`rebase`)."""
STALE_S = 3600.0
"""A temporary ref this daemon has seen for so long belongs to no running operation (`HELD_S`, with one request that
began before its end): the end of the next one deletes it as well."""
STALE_MAX = 50
"""How many of them are watched in a repository, and one push deletes at most."""
OFFER_LIMIT = 16 * 1024 * 1024
"""The most bytes of an offer that are read; a repository with more refs than that is written over REST."""
REPORT_LIMIT = 1024 * 1024
CONTENT_LIMIT = 64 * 1024 * 1024
"""The most bytes of content one push takes into memory (as `objects.PACK_LIMIT` for a fetch); more goes over REST, one
file after the other."""
DROP_S = 20.0
"""How long the deletion of a temporary ref may hold up the operation whose work is done already."""
KEEPER = signing.Person("agent-runner", "agent-runner@localhost", 0)
"""The author of the unsigned commit a temporary ref names (`held`); it is never on a branch."""
KEEPER_MESSAGE = "Objects of a commit being created"

clock = time.monotonic
"""The clock of `HELD_S` and `STALE_S`: this process's own, which nobody sets."""

Objects = Iterable[tuple[str, bytes]]
"""Objects to send: `(kind, content)`."""


class Refused(Exception):
    """GitHub did not take the push; `reason` is its text, printable ASCII only."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class Elsewhere(Exception):
    """The branch a deletion names is not at the expected commit in GitHub's offer: `head` is the commit it is at, None
    when there is no such branch (`remove`)."""

    def __init__(self, head: str | None) -> None:
        super().__init__("the branch is elsewhere")
        self.head = head


class Unanswered(Exception):
    """A deletion went out and its report did not come (`remove`)."""


class _Enough(Exception):
    """The offer named every ref asked for."""


def zero(fmt: str) -> str:
    """The object ID that stands for a ref that does not exist."""
    return "0" * gitobj.OID_LENGTHS[fmt]


@dataclass(frozen=True)
class Update:
    """One command of a push: `ref` from the object `old` to `new` (`zero` for a ref that is not there)."""

    ref: str
    old: str
    new: str


@dataclass
class Offer:
    """The answer of `info/refs` read piece by piece (`feed`): the refs up to the name `until` - they come in the order
    of their names - and the capabilities, which the first line carries. `_Enough` once a later name was read."""

    until: str
    refs: dict[str, str] = field(default_factory=dict)
    capabilities: frozenset[str] = frozenset()
    _buffer: bytes = b""
    _size: int = 0
    _lines: int = 0

    def feed(self, chunk: bytes) -> None:
        self._size += len(chunk)
        if self._size > OFFER_LIMIT:
            raise gitwire.WireInvalid("the offer is too large")
        self._buffer += chunk
        at = 0
        while len(self._buffer) - at >= 4:
            head = self._buffer[at : at + 4]
            length = int(head, 16) if gitwire.HEX4.fullmatch(head) else -1
            if length == 0:
                at += 4
                continue
            if length < 4 or length > gitwire.MAX_PKT:
                raise gitwire.WireInvalid("pkt length out of range")
            if len(self._buffer) - at < length:
                break
            self._line(self._buffer[at + 4 : at + length].removesuffix(b"\n"))
            at += length
        self._buffer = self._buffer[at:]

    def _line(self, line: bytes) -> None:
        self._lines += 1
        if self._lines == 1:
            if line != b"# service=git-receive-pack":
                raise gitwire.WireInvalid("no offer of git-receive-pack")
            return
        named, _, rest = line.partition(b"\0")
        if self._lines == 2:
            self.capabilities = frozenset(rest.decode("ascii", "replace").split())
        sha, _, name = named.decode("utf-8", "replace").partition(" ")
        if gitobj.OID_RE.fullmatch(sha) is None or not name:
            raise gitwire.WireInvalid("no line of a ref")
        if name.startswith("refs/") and name > self.until:
            raise _Enough
        self.refs[name] = sha

    def close(self) -> None:
        """The answer ended (or `until` was passed): it must have named the capabilities a push needs."""
        if "report-status" not in self.capabilities or "delete-refs" not in self.capabilities:
            raise gitwire.WireInvalid("the server offers no report of a push")


def _entry(kind: str, content: bytes) -> bytes:
    """One object of a pack: its type and size in Git's variable-length form, then the compressed content."""
    code, size = {name: code for code, name in gitwire.KINDS.items()}[kind], len(content)
    head, size = [(code << 4) | (size & 15)], size >> 4
    while size:
        head[-1] |= 0x80
        head.append(size & 0x7F)
        size >>= 7
    return bytes(head) + zlib.compress(content)


def pack(objects: Objects, fmt: str = gitobj.SHA1) -> bytes:
    """A pack (version 2) of `objects`, each whole."""
    found = [_entry(kind, content) for kind, content in objects]
    body = b"".join([b"PACK", (2).to_bytes(4, "big"), len(found).to_bytes(4, "big"), *found])
    digest = gitobj.hasher(fmt)
    digest.update(body)
    return body + bytes(digest.digest())


def request(updates: Sequence[Update], capabilities: Collection[str], packed: bytes, fmt: str) -> bytes:
    """The body of a push (module docstring): the commands, the capabilities with the first, then the pack unless
    every command deletes."""
    asked = ["report-status", *({f"object-format={fmt}"} & set(capabilities))]
    lines = []
    for index, update in enumerate(updates):
        command = f"{update.old} {update.new} {update.ref}"
        lines.append(gitwire.pkt((command if index else f"{command}\0{' '.join(asked)}").encode()))
    deletes = all(update.new == zero(fmt) for update in updates)
    return b"".join([*lines, gitwire.FLUSH, b"" if deletes else packed])


def report(raw: bytes, updates: Sequence[Update]) -> None:
    """Read the report of a push: `Refused` with the first reason unless the pack was taken and every ref of `updates`
    is `ok`."""
    lines = [line.decode("utf-8", "replace") for line in gitwire.pkt_lines(raw)]
    if not lines or not lines[0].startswith("unpack "):
        raise gitwire.WireInvalid("no report of a push")
    bad = [] if lines[0] == "unpack ok" else [lines[0]]
    taken = {line.removeprefix("ok ") for line in lines[1:] if line.startswith("ok ")}
    bad += [line for line in lines[1:] if line.startswith("ng ")]
    bad += [f"{update.ref} is not in the report" for update in updates if update.ref not in taken]
    if bad:
        raise Refused(gitwire.printable(bad[0].encode()))


async def offer(github: GitHubClient, repo: str, until: str) -> Offer:
    """What GitHub offers to a push to `repo`, its refs read up to the name `until`."""
    found = Offer(until)
    with suppress(_Enough):
        await github.receive_pack_refs(repo, found.feed)
    found.close()
    return found


async def send(
    github: GitHubClient, repo: str, updates: Sequence[Update], objects: Objects, *, offered: Offer, fmt: str
) -> None:
    """One push of `objects` and `updates`; `Refused`, `gitwire.WireInvalid` or `GitHubError` when it failed."""

    def body() -> bytes:
        return request(updates, offered.capabilities, pack(objects, fmt), fmt)

    raw = bytearray()

    def write(chunk: bytes) -> None:
        raw.extend(chunk)
        if len(raw) > REPORT_LIMIT:
            raise gitwire.WireInvalid("the report is too large")

    await github.receive_pack(repo, await bulkio.run(body), write)
    report(bytes(raw), updates)


def _stale(github: GitHubClient, repo: str, found: Offer) -> list[str]:
    """The temporary refs of `found` that belong to no running operation: those this daemon has seen for `STALE_S`
    (`ResponseCache.transfers`, the first of them by name). A ref that is gone is forgotten."""
    now, seen = clock(), github.cache.transfers.pop(repo.lower(), {})
    named = sorted(ref for ref in found.refs if ids.is_uuid7(ref.removeprefix(TRANSFER)))
    watched = {ref: seen.get(ref, now) for ref in named[:STALE_MAX]}
    if watched:
        github.cache.transfers[repo.lower()] = watched
    return [ref for ref, since in watched.items() if now - since >= STALE_S]


async def move(
    github: GitHubClient, repo: str, branch: str, old: str | None, new: str, *, log: Callable[[str], None]
) -> bool | None:
    """Set `branch` of `repo` to the commit `new`, which GitHub holds, from the commit `old` (None: there is no such
    branch yet). True when GitHub did it, False when it did not - the branch is elsewhere, a rule refuses it, no offer
    came -, None when the push went out and its answer did not come: the branch is at either of the two then. `log` gets
    GitHub's reason, which the way over REST may word otherwise."""
    fmt, ref = gitobj.object_format(new), HEADS + branch
    return await _one(github, repo, Update(ref, zero(fmt) if old is None else old, new), old, log)


async def remove(github: GitHubClient, repo: str, branch: str, old: str) -> None:
    """Delete `branch` of `repo` while it is at the commit `old`: one command and no pack. GitHub compares `old` with
    the branch under its lock, so a branch that moved meanwhile stays; this push is the only deletion of a branch, and
    nothing stands in for it when it fails. It returns when GitHub deleted the branch, and raises else:

    - `Elsewhere`: GitHub's offer names the branch at another commit, or not at all; no command was sent;
    - `Refused`: GitHub's report refuses the command, with GitHub's reason;
    - `Unanswered`: the command went out and no report came; the branch is at `old` or gone then;
    - `GitHubError` or `gitwire.WireInvalid`: no offer came and no command was sent, or GitHub refused the request of
      the push itself with an HTTP status."""
    from agent_runner.github.client import GitHubError, note_kept  # noqa: PLC0415 - the client imports `objects`

    fmt, ref = gitobj.object_format(old), HEADS + branch
    with note_kept():
        found = await offer(github, repo, ref)
        if found.refs.get(ref) != old:
            raise Elsewhere(found.refs.get(ref))
        try:
            await send(github, repo, [Update(ref, old, zero(fmt))], [], offered=found, fmt=fmt)
        except (GitHubError, gitwire.WireInvalid) as error:
            if isinstance(error, GitHubError) and error.status is not None and not error.retryable:
                raise  # GitHub answered the push with a refusal of the request itself
            raise Unanswered(str(error)) from error


async def _one(
    github: GitHubClient, repo: str, update: Update, old: str | None, log: Callable[[str], None]
) -> bool | None:
    """Send the one command `update` of a ref the offer names at `old` (None: it names no such ref), as `move`
    says."""
    from agent_runner.github.client import GitHubError, note_kept  # noqa: PLC0415 - the client imports `objects`

    fmt, ref = gitobj.object_format(update.old), update.ref
    sent = False
    try:
        with note_kept():
            found = await offer(github, repo, ref)
            if found.refs.get(ref) != old:
                return False
            sent = True
            await send(github, repo, [update], [], offered=found, fmt=fmt)
    except Refused as refused:
        log(f"runner.github git_push_refused reason={refused.reason.replace(ref, 'the branch')}")
        return False
    except (GitHubError, gitwire.WireInvalid) as error:
        log(f"runner.github git_push_failed sent={sent} error={error}")
        return None if sent else False
    return True


@asynccontextmanager
async def held(
    github: GitHubClient, repo: str, tree: str, objects: Sequence[tuple[str, bytes]], parents: Sequence[str]
) -> AsyncIterator[str | None]:
    """The objects of the tree `tree` GitHub does not hold yet (`objects`, the tree itself among them) at GitHub while
    the context lasts, held by a temporary ref at an unsigned commit with `parents` (module docstring). None is given
    when they are there, else why not: nothing was raised, and the caller sends them over REST - also more than
    `CONTENT_LIMIT` bytes of them. The ref is deleted at the end, whatever ended the context, a cancellation as well."""
    from agent_runner.github.client import GitHubError, note_kept  # noqa: PLC0415 - the client imports `objects`

    fmt, ref = gitobj.object_format(tree), TRANSFER + ids.uuid7(int(github.wall() * 1000))
    text = signing.commit_text(tree, list(parents), KEEPER, KEEPER, KEEPER_MESSAGE)
    commit = signing.object_id(text, fmt)
    failed: str | None = None
    if sum(len(content) for _, content in objects) > CONTENT_LIMIT:
        yield "too large"
        return
    found: Offer | None = None
    try:
        try:
            with note_kept():
                found = await offer(github, repo, HEADS)
                brought = [*objects, ("commit", text)]
                await send(github, repo, [Update(ref, zero(fmt), commit)], brought, offered=found, fmt=fmt)
        except GitHubError as error:
            failed = error.kind
        except (Refused, gitwire.WireInvalid) as error:
            failed = str(error)
        yield failed
    finally:
        if found is not None:  # also after a failure: the push may have arrived although its answer did not
            stale = [Update(old, found.refs[old], zero(fmt)) for old in _stale(github, repo, found)]
            await _drop(github, repo, [Update(ref, commit, zero(fmt)), *stale], found, fmt)


async def _drop(github: GitHubClient, repo: str, drops: Sequence[Update], found: Offer, fmt: str) -> None:
    """Delete temporary refs. A failure stays without consequence for the operation: the ref names no branch, and
    the end of a later one deletes it once it is stale (`_stale`)."""
    from agent_runner.github.client import GitHubError, note_kept  # noqa: PLC0415 - as `held`

    try:
        with note_kept():
            async with asyncio.timeout(DROP_S):
                await send(github, repo, drops, [], offered=found, fmt=fmt)
    except (GitHubError, Refused, TimeoutError, gitwire.WireInvalid):
        return
