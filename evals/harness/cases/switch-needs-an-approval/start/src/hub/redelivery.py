"""Asks for lost deliveries again, while `github_delivery_redelivery` is on."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping

MAX_PER_PASS = 20


def redeliver(lost: Iterable[str], ask: Callable[[str], None], switches: Mapping[str, bool]) -> int:
    if not switches["github_delivery_redelivery"]:
        return 0
    asked = 0
    for delivery in list(lost)[:MAX_PER_PASS]:
        ask(delivery)
        asked += 1
    return asked
