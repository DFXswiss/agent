"""The signal that a covered repository changed at GitHub (ADR-4717): `POST <origin>/v1/sync` of the Git mirror.

The job `webhooks.relay` calls `note` once per relayed delivery it trusts (`relay.trusted`: none of an `app` hook,
whose installation an unverified choice bound). A delivery that changes refs of a covered repository (`changes`) puts
the repository into a small set in memory; one daemon thread, started at the first such delivery in whichever process
runs the job, takes the set and sends one signal per repository with a ticket of its own
(`agent_hub.gitmirror.ticket.sync`). Repeated deliveries of a repository that waits already are one signal, and a
repository is signalled again `EVERY_S` after its last signal ended at the earliest: the first change goes out at once,
all that follow within that time are one more signal at its end. One signal ends within `TOTAL_S`, whatever the mirror
does, also one that drips its answer; the answer's body is not read.

The job never waits for the mirror and no failure reaches it. A signal is never repeated: the mirror compares every
repository with GitHub on its own schedule, and a commit it lacks it fetches when it is asked for, so a lost signal
costs one slower read. No table, no statement, no code of a repository: the signal names the repository alone.

`agent_hub_git_mirror_signals_total` (`Sender.lines`, `agent_hub.storage.textfile`) counts the signals of this process
since its start by `outcome`: `sent` (the mirror took it, `202`) or `failed`. A failure is logged with its reason, at
most one line per `LOG_EVERY_S`.
"""

from __future__ import annotations

import asyncio
import logging
import threading
import time
from typing import Any

import httpx

from agent_hub.config import HubConfig
from agent_hub.gitmirror import ticket

LOG = logging.getLogger("agent_hub.gitmirror")
CONNECT_S = 2.0
TOTAL_S = 5.0
"""The time of one signal in all, the connection included."""
EVERY_S = 2.0
"""The rest of a repository after a signal, before the next one for it."""
LOG_EVERY_S = 60.0
NAME = "agent_hub_git_mirror_signals_total"
REF_EVENTS = frozenset({"push", "create", "delete"})
PULL_ACTIONS = frozenset({"opened", "reopened", "synchronize"})
"""The actions of a `pull_request` delivery with which its head ref appears or moves, also from a fork, whose `push`
the repository's own hook never sees."""


def changes(event: str, action: str | None) -> bool:
    """Whether a delivery of `event` changes refs the mirror keeps."""
    return event in REF_EVENTS or (event == "pull_request" and action in PULL_ACTIONS)


class Sender:
    """The waiting repositories, the one thread that signals them and its counts (module docstring)."""

    def __init__(self, transport: httpx.AsyncBaseTransport | None = None) -> None:
        self._transport = transport
        self._waiting: dict[str, HubConfig] = {}
        self._rested: dict[str, float] = {}
        """When each signalled repository may be signalled again; covered repositories only, so it stays small."""
        self._changed = threading.Condition()
        self._thread: threading.Thread | None = None
        self._counts = {"sent": 0, "failed": 0}
        self._logged: float | None = None
        self._closed = False

    def add(self, config: HubConfig, repo: str) -> None:
        """Let the thread signal `repo` of the mirror `config` names; starts it at the first call."""
        with self._changed:
            self._waiting[repo] = config
            if self._thread is None:
                thread = threading.Thread(target=self._run, name="agent-hub-git-mirror-signal", daemon=True)
                thread.start()  # it waits for the lock; one that does not start is tried again with the next delivery
                self._thread = thread
            self._changed.notify()

    def _run(self) -> None:
        # one event loop for the life of the thread: only a task can be ended at a deadline whatever the mirror does,
        # a blocking client bounds each single read alone. A connection per signal: the mirror may have closed one that
        # was kept, and nothing here repeats a request
        client = httpx.AsyncClient(
            timeout=httpx.Timeout(TOTAL_S, connect=CONNECT_S),
            limits=httpx.Limits(max_keepalive_connections=0),
            follow_redirects=False,
            trust_env=False,
            transport=self._transport,
        )
        with asyncio.Runner() as runner:
            while (found := self._next()) is not None:
                runner.run(self._send(client, *found))
            runner.run(client.aclose())

    def _next(self) -> tuple[HubConfig, str] | None:
        """The repository that waits longest of those that rested, taken out of the set; waits until there is one. None
        once the sender is closed and nothing waits."""
        with self._changed:
            while True:
                now = time.monotonic()
                left = {repo: self._rested.get(repo, now) - now for repo in self._waiting}
                ready = next((repo for repo, seconds in left.items() if seconds <= 0), None)
                if ready is not None:
                    return self._waiting.pop(ready), ready
                if self._closed and not left:
                    return None
                self._changed.wait(min(left.values(), default=None))

    def close(self) -> None:
        """End the thread after what waits now; the process's own sender lives as long as the process."""
        with self._changed:
            self._closed = True
            self._changed.notify()
        if self._thread is not None:
            self._thread.join()

    async def _send(self, client: httpx.AsyncClient, config: HubConfig, repo: str) -> None:
        """One signal; whatever goes wrong is counted, never raised: the thread stays for the next one."""
        try:
            assert config.git_mirror is not None  # `note` adds no repository without one
            signed = ticket.sync(config.signer(), repo, now=time.time())
            async with (
                asyncio.timeout(TOTAL_S),
                client.stream(
                    "POST",
                    f"{config.git_mirror.origin}/v1/sync",
                    json={"repo": repo},
                    headers={"Authorization": f"Bearer {signed}"},
                ) as answer,
            ):
                reason = None if answer.status_code == httpx.codes.ACCEPTED else f"http_{answer.status_code}"
        except Exception as error:
            reason = type(error).__name__
        with self._changed:
            self._rested[repo] = time.monotonic() + EVERY_S
        self._count(reason)

    def _count(self, reason: str | None) -> None:
        with self._changed:
            self._counts["sent" if reason is None else "failed"] += 1
            failed, now = self._counts["failed"], time.monotonic()
            if reason is None or (self._logged is not None and now - self._logged < LOG_EVERY_S):
                return
            self._logged = now
        LOG.warning("gitmirror.signal failed (%s), %d failed since the start", reason, failed)

    def lines(self) -> list[str]:
        """The counter in the Prometheus text format, both outcomes from zero on."""
        with self._changed:
            counts = dict(self._counts)
        return [
            f"# HELP {NAME} Signals to the Git mirror that a covered repository changed, by outcome.",
            f"# TYPE {NAME} counter",
            *(f'{NAME}{{outcome="{outcome}"}} {count}' for outcome, count in counts.items()),
        ]


SENDER = Sender()
"""The sender of the process that runs the job `webhooks.relay`."""


def note(context: Any, event: str, action: str | None, repo: str | None) -> None:
    """Signal `repo` (lower case) when the delivery changes its refs and the mirror covers it; nothing without a mirror.
    Never raises into the job."""
    try:
        config = context.config
        if repo is None or config.git_mirror is None or repo not in config.git_mirror.repos:
            return
        if changes(event, action):
            SENDER.add(config, repo)
    except Exception as error:
        LOG.warning("gitmirror.signal note failed (%s)", type(error).__name__)
