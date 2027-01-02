"""The read of whole commits from the Git mirror in the local network (ADR-4717).

`github.checkout`, `github.bundle` and `github.merge_base` read commits by their SHA. Where the hub answered the
operation's registration a ticket (`gitmirror_facts`), such a read asks the mirror first; every failure of it, whatever
it is, leads to the read from GitHub the operation always had. Which commit is read was resolved at GitHub before, and
what the mirror answers is taken only under the IDs its contents have, so a mirror that lags lacks a commit and one that
is wrong is not believed: neither changes a result or an error code.

`fetch(url, ticket, repo, body, write)` is one request: `POST <url>/<owner>/<name>.git/git-upload-pack` with the body
GitHub gets and the ticket as the only credential - never the GitHub token -, without a redirect and without a proxy of
the environment, over the process's one TLS context. Its bounds are `CONNECT_S`, `FIRST_BYTE_S`, `IDLE_S` without a byte
afterwards and `TOTAL_S` in all, so a mirror that drips never uses up the time of the operation. It ends or raises
`MirrorFailed` with an outcome of `FAILURES`:

| Outcome | When |
|---|---|
| `unreachable` | no connection |
| `slow` | a bound of time passed, also the one of the verification (`gitwhole.SECONDS`) |
| `refused` | `401`, `403`: the ticket |
| `miss` | `404`: the mirror does not have the commit or the repository |
| `busy` | `503`, or the device checks as many packs already as it may at once (`gitwhole.CHECKS`) |
| `invalid` | any other answer, a broken connection, a pack that is not whole, wrong or larger than the limit |

`Reads` is the mirror for one operation: its ticket, the log line and the count of every attempt, and what the result
says. `read` streams an answer to a file of the operation's scratch directory and lets the caller verify it in the
`bulkio` pool; None sends the caller to GitHub, with nothing left of the attempt. After one failure the operation asks
the mirror no more, so an unusable mirror costs an operation its bounds once. `result` is `source` (`mirror` when the
mirror gave every whole commit the operation read, else `github`) and, when a read from the mirror failed,
`mirror_fallback` with its outcome.

A commit the mirrored repository lacks (`miss`) may be one the session made and has not pushed: with the hub's ticket
for the session's own git data (`Reads.own`, ADR-5951) the same request goes to
`<url>/<owner>/<name>.git/session/git-upload-pack` before GitHub, and its outcome is the one that counts
(`OWN_LABEL`; its line ends with `from=session`).

Every attempt is counted in the client's meter (`LABEL`, outcome `hit` or the failure's) and written as one line,
`runner.github mirror operation_id= type= repo= outcome= ms= bytes=`, with the class of an error that has no other name.
Nothing of the mirror stays on the device beyond the scratch directory (KONZEPT E-96).
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

import httpx

from agent_runner import bulkio
from agent_runner.github import gitmirror_facts, snapshot
from agent_runner.httpshare import AsyncClient, tls_context

if TYPE_CHECKING:
    from agent_runner.github.client import GitHubClient
    from agent_runner.identity import Identity
    from agent_runner.lifecycle import DaemonContext
    from agent_runner.operations.extensions import OperationContext
    from agent_runner.sessions.env import SessionEnv

LABEL = "POST git-upload-pack mirror"
OWN_LABEL = "POST session git-upload-pack mirror"
"""The label of a read of the session's own git data."""
CONNECT_S = 2.0
FIRST_BYTE_S = 15.0
"""How long the mirror may take to answer at all; it may fetch a commit it lacks from GitHub within that time."""
IDLE_S = 20.0
TOTAL_S = 60.0
"""How long one read may take in all: far more than the largest repository needs in the local network."""
FAILURES = ("unreachable", "slow", "refused", "miss", "busy", "invalid")
STATUS = {401: "refused", 403: "refused", 404: "miss", 503: "busy"}


class MirrorFailed(Exception):
    """The mirror did not give the commits; `outcome` is one of `FAILURES`."""

    def __init__(self, outcome: str, cause: str | None = None) -> None:
        super().__init__(outcome)
        self.outcome = outcome
        self.cause = cause


async def fetch(
    url: str,
    ticket: str,
    repo: str,
    body: bytes,
    write: Callable[[bytes], Awaitable[None]],
    *,
    own: bool = False,
    transport: httpx.AsyncBaseTransport | None = None,
) -> None:
    """One fetch from the mirror, its answer handed to `write` as it comes (module docstring); `own` asks for commits
    among the session's own git data. What `write` raises passes through."""
    path = "session/git-upload-pack" if own else "git-upload-pack"
    headers = {
        "Authorization": f"Bearer {ticket}",
        "Content-Type": "application/x-git-upload-pack-request",
        "Accept": "application/x-git-upload-pack-result",
        "Accept-Encoding": "identity",
        "Git-Protocol": "version=2",
    }
    try:
        async with (
            asyncio.timeout(TOTAL_S),
            AsyncClient(
                timeout=httpx.Timeout(IDLE_S, connect=CONNECT_S),
                transport=transport,
                trust_env=False,
                follow_redirects=False,
                verify=tls_context(trust_env=False),
            ) as client,
        ):
            request = client.build_request("POST", f"{url}/{repo.lower()}.git/{path}", headers=headers, content=body)
            async with asyncio.timeout(FIRST_BYTE_S):
                answer = await client.send(request, stream=True)
            try:
                if answer.status_code != httpx.codes.OK:
                    raise MirrorFailed(STATUS.get(answer.status_code, "invalid"), f"http_{answer.status_code}")
                async for chunk in answer.aiter_raw():
                    await write(chunk)
            finally:
                await answer.aclose()
    except (httpx.ConnectError, httpx.ConnectTimeout) as error:
        raise MirrorFailed("unreachable", type(error).__name__) from None
    except (httpx.TimeoutException, TimeoutError) as error:
        raise MirrorFailed("slow", type(error).__name__) from None
    except httpx.HTTPError as error:
        raise MirrorFailed("invalid", type(error).__name__) from None


@dataclass
class Reads:
    """The mirror for the whole-commit reads of one operation (module docstring)."""

    operation_id: str
    op_type: str
    log: Callable[[str], None]
    count: Callable[[str, str], None]
    ticket: Mapping[str, str] | None = None
    """The hub's `{url, ticket}`; None: every read goes to GitHub and nothing is counted."""
    secure: bool = True
    """The device reaches its hub over TLS: then only a mirror with TLS is asked."""
    own: Mapping[str, str] | None = None
    """The hub's `{url, ticket}` for the session's own git data, asked after a `miss` (ADR-5951); None: not asked."""
    failed: str | None = None
    source: str | None = field(default=None, init=False)

    async def read[T](self, repo: str, body: bytes, answer: Path, take: Callable[[], T], *, limit: int) -> T | None:
        """What `take` makes of the mirror's answer to `body` in the file `answer`; None when GitHub is to be read
        (module docstring). `take` verifies the answer: whatever it raises is an `invalid` one - a full disk too, which
        the read from GitHub then meets itself -, but a `TimeoutError` (`gitwhole.SECONDS`), which is `slow`, and a
        `MirrorFailed`, which names its outcome itself."""
        if self.ticket is None or self.failed is not None:
            self.source = "github"
            return None
        self.failed, taken = await self._attempt(self.ticket, repo, body, answer, take, limit=limit)
        if self.failed == "miss" and self.own is not None:
            self.failed, taken = await self._attempt(self.own, repo, body, answer, take, limit=limit, own=True)
        if self.failed is not None:
            self.source = "github"
            return None
        self.source = self.source or "mirror"
        return taken

    async def _attempt[T](
        self,
        ticket: Mapping[str, str],
        repo: str,
        body: bytes,
        answer: Path,
        take: Callable[[], T],
        *,
        limit: int,
        own: bool = False,
    ) -> tuple[str | None, T | None]:
        """One request to the mirror, counted and logged: the outcome of its failure, or what `take` made of it."""
        started, size = time.monotonic(), 0
        failed: str | None = None
        cause: str | None = None
        taken: T | None = None
        try:
            if self.secure and not ticket["url"].startswith("https://"):
                raise MirrorFailed("invalid", "no_tls")
            async with bulkio.FileSink(answer) as sink:
                bounded = snapshot.BoundedSink(sink, limit)
                try:
                    await fetch(ticket["url"], ticket["ticket"], repo, body, bounded.write, own=own)
                finally:
                    size = bounded.total
            taken = await bulkio.run(take)
        except MirrorFailed as error:
            failed, cause = error.outcome, error.cause
        except TimeoutError:
            failed, cause = "slow", "verification"
        except Exception as error:
            failed, cause = "invalid", type(error).__name__
        finally:
            await bulkio.run(answer.unlink, missing_ok=True)
        outcome = failed or "hit"
        self.count(OWN_LABEL if own else LABEL, outcome)
        self.log(
            f"runner.github mirror operation_id={self.operation_id} type={self.op_type} repo={repo} outcome={outcome}"
            f" ms={int((time.monotonic() - started) * 1000)} bytes={size}"
            + (f" cause={cause}" if cause else "")
            + (" from=session" if own else "")
        )
        return failed, taken

    def result(self) -> dict[str, str]:
        """The fields of the operation's result (module docstring); empty when no whole commit was read."""
        if self.source is None:
            return {}
        return {"source": self.source} | ({} if self.failed is None else {"mirror_fallback": self.failed})


def reads(ctx: OperationContext, github: GitHubClient) -> Reads:
    """The mirror for the operation of `ctx` with the ticket kept with its checks; attempts are counted where the
    client `github` counts its own Git traffic. `OperationContext` holds the daemon's context and the session
    environment untyped; both are typed here, so the type check covers what every whole-commit read depends on."""
    context: DaemonContext = ctx.context
    env: SessionEnv = ctx.env
    return Reads(
        ctx.operation.id,
        ctx.operation.type,
        env.log,
        github.meter.count,
        gitmirror_facts.kept(ctx.operation.checked),
        secure=needs_tls(context.identity),
        own=gitmirror_facts.kept(ctx.operation.checked, gitmirror_facts.SESSION_DATA),
    )


def needs_tls(identity: Identity | None) -> bool:
    """Whether the mirror is asked over TLS alone: unless the device reaches its hub without."""
    return identity is None or not identity.device.hub_url.startswith("http://")
