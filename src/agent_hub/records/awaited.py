"""When each verdict that waits for an observation of the hub first came (ADR-4405): a review record that names another
head than the hub keeps.

The head the hub keeps may lag behind GitHub's, so another head alone never refuses a record. The registration is
answered `503 unavailable` with `Retry-After` (`Waits`): nothing of it is stored, no request waits for GitHub
(ADR-1191), nothing is read because of it (KONZEPT E-93), and the runner sends the same registration again. A read the
hub's background synchronizer began on its own schedule after the verdict first came decides it, or the bounded wait
ends (`agent_hub.operations.review_records`).

`hub.pull_record_wait` (migration `20261229224200_pull_record_wait`) keeps when each waiting verdict first came, by its
operation and in the hub's own time, so no device's clock decides and neither a restart nor the number of waiting
verdicts moves the end of a wait. The registration's transaction is rolled back with the `503`, so the route writes the
row in a transaction of its own right after it (`keep`, one insert by the primary key; the first one stands), and the
next registration of the operation reads it (`since`, one row by the primary key).
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, LiteralString, NamedTuple
from uuid import UUID

from agent_hub.errors import HubError

SINCE: LiteralString = "SELECT first_at FROM hub.pull_record_wait WHERE operation_id = %s AND org_id = %s"
KEEP: LiteralString = (
    "INSERT INTO hub.pull_record_wait (operation_id, org_id, first_at) VALUES (%s, %s, %s)"
    " ON CONFLICT (operation_id) DO NOTHING"
)


class Waiting(NamedTuple):
    """A verdict that waits: its operation, its organization, the hub's time of this registration and the seconds after
    which the runner sends it again."""

    operation: UUID
    org: UUID
    now: datetime
    after: int


class Waits(HubError):
    """The answer to a verdict that waits: `503 unavailable` with `Retry-After`, as `errors.busy`; the route keeps when
    it first came (`keep`)."""

    def __init__(self, waiting: Waiting) -> None:
        super().__init__("unavailable", headers={"Retry-After": str(waiting.after)})
        self.waiting = waiting


def since(connection: Any, operation: UUID, org: UUID, now: datetime) -> datetime:
    """When the verdict `operation` first came: `now` for one that comes for the first time."""
    row = connection.execute(SINCE, (operation, org)).fetchone()
    found: datetime = now if row is None else row[0]
    return found


def keep(connection: Any, waiting: Waiting) -> None:
    """Keep when the verdict first came; a later registration of the operation changes nothing."""
    connection.execute(KEEP, (waiting.operation, waiting.org, waiting.now))
