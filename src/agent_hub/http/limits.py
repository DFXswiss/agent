"""Rate limits of the hub API (03-api.md section 1).

Anonymous requests: 30 per minute per source (an IPv4 address or an IPv6 /64 network, `pipeline.limit_source`), GitHub's
webhook deliveries 3000 per minute per source in a class of their own (ADR-798 A1), and the guests of the work VMs
3000 per minute per source in the class `guest` (ML-06);
signed requests: 600 per minute per browser session key, 6000 per minute per device key (the platform root and agents
share the browser limit, ADR-056). Each bucket is a token bucket with the capacity of one minute and a steady refill,
so a client may burst up to the per-minute limit. A refused request gets `429 rate_limited` with `Retry-After` in whole
seconds until the next token. The limiter is per hub process and keeps at most `max_buckets` buckets per class (least
recently used are dropped first), so buckets of one class never displace those of another: new sources cannot reset
the bucket of a key.

Open browser live streams (`GET /v1/stream`): at most `MAX_STREAMS_PER_USER` per user in one hub process, counted over
all keys of the user (browser sessions and agents); a further open gets `429 rate_limited` with `Retry-After`
(`agent_hub.stream.service`).
"""

from __future__ import annotations

import math
import threading
from collections import OrderedDict
from dataclasses import dataclass

from agent_hub.clock import Clock

ANONYMOUS_PER_MINUTE = 30
# GitHub's webhook deliveries (`POST /v1/github/webhooks`, ADR-798 A1): a CI run of many jobs sends dozens of deliveries
# within seconds from a few of GitHub's addresses; each one is verified by its signature before anything is stored.
WEBHOOK_PER_MINUTE = 3000
# The guests of the work VMs (`POST /v1/guest/enroll`, `POST /v1/guest/health`, ML-06): every work VM of every device
# reports every 30 seconds, and the VMs of many devices leave through the same egress addresses; each report is checked
# by the guest's own signature before anything is stored (`agent_hub.guestlink.store`).
GUEST_PER_MINUTE = 3000
SESSION_PER_MINUTE = 600
DEVICE_PER_MINUTE = 6000
ROOT_PER_MINUTE = 600
# Failed signature checks per source (an IPv4 address or an IPv6 /64 network) and minute; beyond, signed requests of
# that source are refused before the gate reads their body or looks up their key.
FAILED_PER_MINUTE = 30
# Entry reads of one deploy target per minute (ADR-849 section 3.5), its device and its members together, counted after
# their authentication (`agent_hub.deploy.entries.read_limit`).
DEPLOY_ENTRIES_PER_MINUTE = 60
MAX_BUCKETS = 100_000
SECONDS_PER_MINUTE = 60.0
# Open live streams of one user in one hub process (03-api.md section 5): sized for every client a person runs at once,
# not as a quota of tabs - the tabs of one browser profile share one stream per query (web `core/net/shared.ts`). About
# 8 clients (two browser profiles, a second browser, phone, tablet, native app, CLI, a local orchestrator), each with up
# to 3 queries at once (the org view, one watching platform browsers, one with monitoring), are 24; the rest covers a
# hand-over, where a closed stream keeps its place until its next heartbeat (15 s). It still bounds a runaway client.
MAX_STREAMS_PER_USER = 32

PER_MINUTE = {
    "anonymous": ANONYMOUS_PER_MINUTE,
    "webhook": WEBHOOK_PER_MINUTE,
    "guest": GUEST_PER_MINUTE,
    "session": SESSION_PER_MINUTE,
    "device": DEVICE_PER_MINUTE,
    "agent": SESSION_PER_MINUTE,
    "root": ROOT_PER_MINUTE,
    "failed": FAILED_PER_MINUTE,
    "deploy_entries": DEPLOY_ENTRIES_PER_MINUTE,
}


@dataclass
class _Bucket:
    tokens: float
    at: float


class RateLimiter:
    """Token buckets keyed by identity, one bounded store per class; the time comes from the injected clock."""

    def __init__(self, clock: Clock, *, max_buckets: int = MAX_BUCKETS) -> None:
        self._clock = clock
        self._max_buckets = max_buckets
        self._buckets: dict[str, OrderedDict[str, _Bucket]] = {kind: OrderedDict() for kind in PER_MINUTE}
        self._lock = threading.Lock()

    def _bucket(self, kind: str, identity: str) -> tuple[_Bucket, float]:
        """The refilled bucket (moved to the most recently used end of its class) and its refill rate; holds no
        lock."""
        limit = PER_MINUTE[kind]
        rate = limit / SECONDS_PER_MINUTE
        now = self._clock().timestamp()
        buckets = self._buckets[kind]
        bucket = buckets.pop(identity, None)
        if bucket is None:
            bucket = _Bucket(tokens=float(limit), at=now)
        else:
            bucket.tokens = min(float(limit), bucket.tokens + max(0.0, now - bucket.at) * rate)
            bucket.at = now
        buckets[identity] = bucket
        while len(buckets) > self._max_buckets:
            buckets.popitem(last=False)
        return bucket, rate

    def hit(self, kind: str, identity: str) -> int | None:
        """Take one token of the bucket; None when allowed, else the `Retry-After` seconds."""
        with self._lock:
            bucket, rate = self._bucket(kind, identity)
            if bucket.tokens >= 1.0:
                bucket.tokens -= 1.0
                return None
            return max(1, math.ceil((1.0 - bucket.tokens) / rate))

    def blocked(self, kind: str, identity: str) -> int | None:
        """Like `hit` without taking a token: the `Retry-After` seconds of an exhausted bucket, else None."""
        with self._lock:
            bucket, rate = self._bucket(kind, identity)
            return None if bucket.tokens >= 1.0 else max(1, math.ceil((1.0 - bucket.tokens) / rate))

    def __len__(self) -> int:
        return sum(len(buckets) for buckets in self._buckets.values())
