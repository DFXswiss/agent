"""The gateway: every request of a session or a person takes from the quota of its account."""

from __future__ import annotations

from collections.abc import Callable

from .quota import Quota

LIMIT, RESERVE = 5000, 500


def gateway_quota(now: Callable[[], float]) -> Quota:
    return Quota(LIMIT, now, reserve=RESERVE)


def allowed(quota: Quota, account: str, *, person: bool) -> bool:
    return quota.take(account, person=person)
