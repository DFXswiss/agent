"""The hub's hold of a send for the owner's confirmation, read by the device that executes it (ADR-904 decision 8; rule
E-76): one reading for `telegram.send` (stage S2b, `agent_runner.vaultuse.executors`) and `mail.send` (stage S2a,
`agent_runner.mail.mailboxes`), whose hub decisions share one hold (`agent_hub.vault.hold`).

`held(answer, failure)`: None when the device may act now (`held_until` null); else the seconds after which the hub
wants to be asked again (`retry_after_seconds`). An answer without `held_until`, with a malformed one, or one that holds
without a `retry_after_seconds` of 1 to `MAX_ASK_AGAIN` is no decision: `failure()` is raised (the caller's
`upstream_error` with `decision_missing`) and nothing is done - the device never falls back on a schedule of its own.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from datetime import datetime

MAX_ASK_AGAIN = 60
"""The longest wait before asking the hub again the contract allows (`retry_after_seconds`); a longer one is no
decision."""


def held(answer: object, failure: Callable[[], Exception]) -> int | None:
    """The hub's hold in `answer` (module docstring)."""
    if not isinstance(answer, Mapping) or "held_until" not in answer:
        raise failure()
    until, again = answer["held_until"], answer.get("retry_after_seconds")
    if until is None:
        return None
    try:
        datetime.strptime(str(until), "%Y-%m-%dT%H:%M:%S.%fZ")
    except ValueError:
        raise failure() from None
    if type(again) is not int or not 1 <= again <= MAX_ASK_AGAIN:
        raise failure()
    return again
