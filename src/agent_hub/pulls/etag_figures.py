"""What the ETag cache of each GitHub client keeps, drops and reads again (ADR-2939, "What the ETag cache drops").

A client asks GitHub again with the ETag of the answer it kept (`github_app.KeptAnswers`), and a `304` counts against
no budget. An answer the cache dropped is read again without an ETag, as a counted request. These figures show it:

- `agent_hub_github_etag_answers{client}` and `agent_hub_github_etag_bytes{client}`: what the cache keeps now.
- `agent_hub_github_etag_dropped_total{client,reason}`: the answers it did not keep, by the limit that decided
  (`REASONS`).
- `agent_hub_github_etag_misses_total{client,reason}`: the requests GitHub answered that carried no ETag because the
  answer of their address had been dropped, by the reason of that drop. The first read of an address is no miss, and
  neither is a read that never keeps its answer (`github_app.carries_code`).

`client` is one of `CLIENTS`: the job a client belongs to, `OTHER` for one nobody named (`github_app.named`). The counts
stand in the memory of the hub process since its start and belong to the name, so a client made again goes on
counting. The job `storage.textfile` writes them every minute; no statement and no request of the API runs any of it.
They decide nothing: the limits and the order of the cache are the same with and without them.

To know a miss, each cache remembers the addresses it dropped, `DROPPED_MAX` at most, the oldest forgotten first. A read
of a forgotten address counts as no miss, so the misses are a lower bound.
"""

from __future__ import annotations

import threading
from collections.abc import Hashable, Mapping

READER, OUTSIDE, READY, LINKED, STAGES, OVERVIEW, BUILDS, HEADS, OTHER = (
    "pulls.read",
    "pulls.read.outside",
    "pulls.ready",
    "pulls.linked",
    "glance.stages",
    "release.overview",
    "centralbuilds.loop",
    "centralbuilds.loop.heads",
    "other",
)
CLIENTS = (READER, OUTSIDE, READY, LINKED, STAGES, OVERVIEW, BUILDS, HEADS, OTHER)
"""The clients of the hub by the job that owns them; `.outside` and `.heads` are the second client of their job."""
COUNT, BYTES, ANSWER = "count", "bytes", "answer"
REASONS = (COUNT, BYTES, ANSWER)
"""Why an answer was dropped: the limit of the addresses (`ETAGS_MAX`, named first when both are exceeded), the limit of
the bytes (`ETAGS_MAX_BYTES`), or the answer alone was longer than one may be (`ETAGS_MAX_ANSWER_BYTES`)."""
DROPPED_MAX = 16_384
"""The dropped addresses one cache remembers: four times the addresses it keeps, 1.3 MiB when full."""


class Counts:
    """The drops and misses of one client name; safe for the threads that count and the one that writes."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._dropped = dict.fromkeys(REASONS, 0)
        self._missed = dict.fromkeys(REASONS, 0)

    def drop(self, reason: str) -> None:
        with self._lock:
            self._dropped[reason] += 1

    def miss(self, reason: str) -> None:
        with self._lock:
            self._missed[reason] += 1

    def snapshot(self) -> tuple[dict[str, int], dict[str, int]]:
        """The drops and the misses by reason."""
        with self._lock:
            return dict(self._dropped), dict(self._missed)


class Dropped:
    """The addresses one cache dropped and why, by their hash, the oldest forgotten beyond `DROPPED_MAX`."""

    def __init__(self) -> None:
        self._reasons: dict[int, str] = {}

    def __len__(self) -> int:
        return len(self._reasons)

    def add(self, key: Hashable, reason: str) -> None:
        found = hash(key)
        self._reasons.pop(found, None)
        self._reasons[found] = reason
        if len(self._reasons) > DROPPED_MAX:
            del self._reasons[next(iter(self._reasons))]

    def discard(self, key: Hashable) -> None:
        self._reasons.pop(hash(key), None)

    def reason(self, key: Hashable) -> str | None:
        return self._reasons.get(hash(key))


COUNTS: Mapping[str, Counts] = {client: Counts() for client in CLIENTS}
"""The counts of the hub process by client."""


def lines(kept: Mapping[str, tuple[int, int]]) -> list[str]:
    """The four metrics in the Prometheus text format, with a line for every client and reason from zero on; `kept` is
    the answers and bytes each client keeps now (`github_app.kept_by_client`)."""
    found = {client: COUNTS[client].snapshot() for client in CLIENTS}
    answers, held, dropped, misses = (
        f"agent_hub_github_etag_{name}" for name in ("answers", "bytes", "dropped_total", "misses_total")
    )
    return [
        f"# HELP {answers} Answers the ETag cache of a GitHub client keeps.",
        f"# TYPE {answers} gauge",
        *(f'{answers}{{client="{client}"}} {kept.get(client, (0, 0))[0]}' for client in CLIENTS),
        f"# HELP {held} Bytes of the answers the ETag cache of a GitHub client keeps.",
        f"# TYPE {held} gauge",
        *(f'{held}{{client="{client}"}} {kept.get(client, (0, 0))[1]}' for client in CLIENTS),
        f"# HELP {dropped} Answers the ETag cache of a GitHub client dropped, by the limit that decided.",
        f"# TYPE {dropped} counter",
        *(f'{dropped}{{client="{c}",reason="{reason}"}} {found[c][0][reason]}' for c in CLIENTS for reason in REASONS),
        f"# HELP {misses} Requests without an ETag after the kept answer was dropped, by the reason of the drop.",
        f"# TYPE {misses} counter",
        *(f'{misses}{{client="{c}",reason="{reason}"}} {found[c][1][reason]}' for c in CLIENTS for reason in REASONS),
    ]
