"""The commits of a session on their way into the Git mirror (ADR-5951, rule E-112).

A commit of `github.commit` lies at GitHub without a branch until it is pushed. So that the session's work is in the
local network as git data by then, the executor hands each commit over at once (`made`), and `github.push` sends what
is still waiting (`flush`). Both act only with the hub's ticket for the session's own git data (`gitmirror_facts`), and
neither ever fails or changes the operation.

**What waits** lies in `<runner home>/git-unsent/<task>.<session>/<owner>/<name>/`, one file `<number>.<sha>` per
commit: a pack of the objects the commit brought, sealed with the task's key. It is removed when the mirror confirmed
the commit, and with the task (`taskwipe`), never because of its age. A commit whose objects cannot be kept here stays
as an empty file `<number>.<sha>.<reason>`, so it counts as missing in the mirror: `large` (its content did not go to
GitHub as one pack either, `commit._content`, or more than `WAITING_BYTES` wait already) or `unreadable` (its bytes do
not give the SHA GitHub named). A file that does not open any more counts as `unreadable` too.

**A flush** sends the waiting commits in their order, all within `TOTAL_S`: it asks which objects the mirror lacks,
sends only those and the commit, and removes the file. It tries each commit once. The device repeats nothing of its own
accord: the next ticket, of the session's next commit or push, is the next attempt. An outcome that concerns the mirror
or the ticket ends the flush; `rejected` concerns one commit, and the next one is sent all the same.

| Outcome | When |
|---|---|
| `kept` | the mirror confirmed the commit |
| `unreachable`, `slow`, `refused`, `busy`, `invalid` | as in `gitmirror` |
| `full` | `507`: the mirror's volume has no room |
| `rejected` | `413`, `422`: the mirror does not take this commit |

The result names how far the mirror is behind: `session_mirror: {behind}`, the number of commits of the session in this
repository the mirror did not confirm, and the `reason` of the first one while there is one. Each attempt is counted in
the client's meter (`LABEL`), and each flush is one line, `runner.github session_mirror operation_id= session= repo=
outcome= kept= behind= ms= bytes=`. IDs, counts and sizes only: no path, no content and no ticket.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

import httpx

from agent_runner import bulkio, sealfile
from agent_runner.github import gitmirror, gitmirror_facts, gitobj, gitsend, gitwire, signing
from agent_runner.github.gitmirror import MirrorFailed
from agent_runner.httpshare import AsyncClient, tls_context

if TYPE_CHECKING:
    from agent_runner.github.client import GitHubClient
    from agent_runner.operations.extensions import OperationContext

LABEL = "POST session git data mirror"
DIRECTORY = "git-unsent"
FIELD = "session_mirror"
TOTAL_S = 30.0
"""How long one flush may hold up its operation in all."""
ANSWER_LIMIT = 8 * 1024 * 1024
"""The most bytes of an answer that are read."""
PACK_LIMIT = gitsend.CONTENT_LIMIT + 4 * 1024 * 1024
"""The most content of one waiting pack: what one push takes, and the commit."""
WAITING_BYTES = 1024 * 1024 * 1024
"""The most bytes that wait for one session in one repository."""
LARGE, UNREADABLE, REJECTED = "large", "unreadable", "rejected"
STATUS = {**gitmirror.STATUS, 404: "invalid", 413: REJECTED, 422: REJECTED, 507: "full"}
WAITING_RE = re.compile(r"([0-9]{8})\.([0-9a-f]{40})(?:\.(large|unreadable))?")
Objects = Sequence[tuple[str, bytes]]


def directory(tmp_dir: Path) -> Path:
    """Where the packs of all sessions wait: beside `tmp`, which is emptied at every start of the daemon."""
    return Path(tmp_dir).parent / DIRECTORY


@dataclass(frozen=True)
class Waiting:
    """One commit the mirror did not confirm yet."""

    path: Path
    number: int
    sha: str
    lost: str | None
    """Why its objects are not here, None when they are."""


class Outbox:
    """The waiting commits of one session in one repository (module docstring). File work: in the pool."""

    def __init__(self, root: Path, task: str, session: str, repo: str) -> None:
        self.path = root / f"{task}.{session}" / repo.lower()
        self.task = task

    def waiting(self) -> list[Waiting]:
        """The commits in their order."""
        names = os.listdir(self.path) if self.path.is_dir() else []
        found = [match for match in map(WAITING_RE.fullmatch, sorted(names)) if match is not None]
        return [Waiting(self.path / item[0], int(item[1]), item[2], item[3]) for item in found]

    def add(self, sha: str, objects: Objects, lost: str | None = None) -> None:
        """Keep the commit `sha` with its `objects`, or the reason they are not kept."""
        before = self.waiting()
        packed = b"" if lost is not None else gitsend.pack(objects)
        if packed and len(packed) + sum(item.path.stat().st_size for item in before) > WAITING_BYTES:
            packed, lost = b"", LARGE
        self.path.mkdir(mode=0o700, parents=True, exist_ok=True)
        name = f"{before[-1].number + 1 if before else 1:08d}.{sha}" + ("" if lost is None else f".{lost}")
        fresh = self.path / f"{name}.new"
        if lost is None:
            sealfile.write_bytes(fresh, packed, sealfile.task_seal(self.task))
        else:
            fresh.touch(mode=0o600)
        fresh.replace(self.path / name)

    def read(self, item: Waiting) -> dict[str, tuple[str, bytes]]:
        """The objects of a waiting commit by their IDs."""
        data = sealfile.read_bytes(item.path, sealfile.task_seal(self.task))
        return {sha: (kind, content) for sha, kind, content in gitwire.entries(memoryview(data), limit=PACK_LIMIT)}


def commit_object(sha: str, body: Mapping[str, Any], answer: Mapping[str, Any]) -> bytes | None:
    """The bytes of the commit `sha` that `POST /git/commits` made of `body`, None when nothing known gives that SHA:
    the text this device signed, or - for a commit GitHub signed - the signed text and the signature GitHub answers."""
    found: list[bytes] = []
    if "author" in body:
        author, committer = (_person(body[name]) for name in ("author", "committer"))
        text = signing.commit_text(body["tree"], list(body["parents"]), author, committer, body["message"])
        found.append(signing.with_signature(text, body["signature"]) if "signature" in body else text)
    checked = answer.get("verification")
    payload, signature = (checked.get(name) if isinstance(checked, dict) else None for name in ("payload", "signature"))
    if isinstance(payload, str) and isinstance(signature, str):
        head, _, message = payload.encode().partition(b"\n\n")
        lines = signature.rstrip("\n").split("\n")
        for ended in (lines, [*lines, ""]):  # GitHub's own signatures end with one more, empty line
            found.append(head + b"\ngpgsig " + "\n ".join(ended).encode() + b"\n\n" + message)
    return next((text for text in found if signing.object_id(text) == sha), None)


def _person(named: Mapping[str, str]) -> signing.Person:
    return signing.Person(named["name"], named["email"], int(datetime.fromisoformat(named["date"]).timestamp()))


@dataclass
class Sender:
    """The way of one operation's ticket to the mirror."""

    url: str
    ticket: str
    repo: str
    transport: httpx.AsyncBaseTransport | None = None
    sent: int = field(default=0, init=False)

    async def _post(self, client: httpx.AsyncClient, action: str, body: bytes) -> dict[str, Any]:
        self.sent += len(body)
        address = f"{self.url}/{self.repo.lower()}.git/session/{action}"
        request = client.build_request(
            "POST", address, headers={"Authorization": f"Bearer {self.ticket}"}, content=body
        )
        answer = await client.send(request, stream=True)
        try:
            if answer.status_code != httpx.codes.OK:
                raise MirrorFailed(STATUS.get(answer.status_code, "invalid"), f"http_{answer.status_code}")
            raw = bytearray()
            async for chunk in answer.aiter_raw():
                raw += chunk
                if len(raw) > ANSWER_LIMIT:
                    raise MirrorFailed("invalid", "answer")
        finally:
            await answer.aclose()
        found = json.loads(raw)
        if not isinstance(found, dict):
            raise MirrorFailed("invalid", "answer")
        return found

    async def keep(self, sha: str, objects: Mapping[str, tuple[str, bytes]]) -> None:
        """Have the mirror keep the commit `sha`; `MirrorFailed` when it did not confirm it."""
        try:
            async with AsyncClient(
                timeout=httpx.Timeout(TOTAL_S, connect=gitmirror.CONNECT_S),
                transport=self.transport,
                trust_env=False,
                follow_redirects=False,
                verify=tls_context(trust_env=False),
            ) as client:
                asked = json.dumps({"objects": list(objects)}).encode()
                missing = (await self._post(client, "missing", asked)).get("missing")
                if not isinstance(missing, list):
                    raise MirrorFailed("invalid", "answer")
                # the commit always goes, so the session keeps it also when the mirror fetched it from GitHub meanwhile
                chosen = [item for name, item in objects.items() if name == sha or name in missing]
                packed = await bulkio.run(gitsend.pack, chosen)
                if (await self._post(client, "keep", packed)).get("commit") != sha:
                    raise MirrorFailed("invalid", "answer")
        except (httpx.ConnectError, httpx.ConnectTimeout) as error:
            raise MirrorFailed("unreachable", type(error).__name__) from None
        except httpx.TimeoutException as error:
            raise MirrorFailed("slow", type(error).__name__) from None
        except (httpx.HTTPError, ValueError) as error:
            raise MirrorFailed("invalid", type(error).__name__) from None


async def _send(
    box: Outbox, waiting: Sequence[Waiting], sender: Sender, count: Callable[[str], None]
) -> tuple[int, str | None]:
    """Send `waiting` in their order: how many the mirror confirmed, and the first failure."""
    kept, first = 0, None
    try:
        async with asyncio.timeout(TOTAL_S):
            for item in waiting:
                if item.lost is not None:
                    first = first or item.lost
                    continue
                try:
                    objects = await bulkio.run(box.read, item)
                except Exception:  # a file that does not open must not hold up the commits after it
                    first = first or UNREADABLE
                    continue
                try:
                    await sender.keep(item.sha, objects)
                except MirrorFailed as failed:
                    count(failed.outcome)
                    first = first or failed.outcome
                    if failed.outcome != REJECTED:
                        break
                    continue
                count("kept")
                kept += 1
                await bulkio.run(item.path.unlink, missing_ok=True)
    except TimeoutError:
        count("slow")
        first = first or "slow"
    return kept, first


async def _handed_over(
    ctx: OperationContext, github: GitHubClient, add: Callable[[Outbox], None] | None
) -> dict[str, Any]:
    """`made` and `flush`: keep a new commit with `add`, then send what waits."""
    ticket = gitmirror_facts.kept(ctx.operation.checked, gitmirror_facts.SESSION_DATA)
    if ticket is None:
        return {}
    started, repo, identity = time.monotonic(), str(ctx.params["repo"]), ctx.context.identity
    root = directory(ctx.context.config.tmp_dir)
    box = Outbox(root, str(ctx.session.task_id), str(ctx.session.id), repo)
    sender = Sender(ticket["url"], ticket["ticket"], repo)
    kept, behind, reason = 0, 1, None
    try:
        if add is not None:
            await bulkio.run(add, box)
        waiting = await bulkio.run(box.waiting)
        behind = len(waiting)
        if waiting and gitmirror.needs_tls(identity) and not sender.url.startswith("https://"):
            reason = "invalid"  # as a read: never in plaintext while the hub is reached over TLS
        elif waiting:
            kept, reason = await _send(box, waiting, sender, lambda outcome: github.meter.count(LABEL, outcome))
            behind = len(await bulkio.run(box.waiting))
    except Exception as error:  # the commit exists and the push is done: nothing here is a failure of theirs
        reason = "invalid"
        ctx.env.log(
            f"runner.github session_mirror_failed operation_id={ctx.operation.id} error={type(error).__name__}"
        )
    if behind or kept:
        ctx.env.log(
            f"runner.github session_mirror operation_id={ctx.operation.id} session={ctx.session.id} repo={repo}"
            f" outcome={reason or 'kept'} kept={kept} behind={behind}"
            f" ms={int((time.monotonic() - started) * 1000)} bytes={sender.sent}"
        )
    return {FIELD: {"behind": behind} | ({"reason": reason or "invalid"} if behind else {})}


async def made(
    ctx: OperationContext,
    github: GitHubClient,
    sha: str,
    *,
    body: Mapping[str, Any],
    answer: object,
    content: Objects | None,
) -> dict[str, Any]:
    """Hand the new commit `sha` over, which `body` and GitHub's `answer` describe, with the objects it brought (None:
    more than one pack takes); the field of the result, empty without a ticket."""
    if len(sha) != gitobj.OID_LENGTHS[gitobj.SHA1]:
        return {}  # the mirror keeps repositories of SHA-1 alone

    def add(box: Outbox) -> None:
        text = commit_object(sha, body, answer if isinstance(answer, dict) else {})
        if content is None or text is None:
            box.add(sha, (), LARGE if content is None else UNREADABLE)
        else:
            box.add(sha, [*content, ("commit", text)])

    return await _handed_over(ctx, github, add)


async def flush(ctx: OperationContext, github: GitHubClient) -> dict[str, Any]:
    """Send what waits; the field of the result, empty without a ticket."""
    return await _handed_over(ctx, github, None)
