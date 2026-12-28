"""What a page of subscriptions shows and in which order (contracts/changes/LISTS-ADMIN.md): `need=1`, `state` and
`sort` of `GET /v1/me/subscriptions` and `GET /v1/orgs/{org}/subscriptions`.

The need and the state of a record are judged by the hub from several reads (`agent_hub.subscriptions.store.rows_for`),
so no index knows them: a request with one of the three judges every record of the owner, at most the two bounds of
`agent_hub.credentials.records`, in the same few statements as the whole answer, and pages the rows it keeps. Without
them only the records of the page are judged.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from agent_hub.credentials.records import Identity
from agent_hub.crypto.encoding import parse_time
from agent_hub.errors import HubError
from agent_hub.events import ordered

ATTENTION = "attention"
WAITING = "waiting"
CREATED = "created"
STATES = ("usable", "exhausted", "unknown")
"""The values of `state`: usable now, not usable now, and without a state (no reading and no limit)."""
Row = Mapping[str, Any]


@dataclass(frozen=True)
class Choice:
    """The rows a request asks for: with a need only, of one state only, and their order (None: that of the list)."""

    need: bool = False
    state: str | None = None
    sort: str | None = None

    @property
    def filters(self) -> bool:
        """Whether rows are left out; an item that is no subscription (the KAS login) is then left out as well."""
        return self.need or self.state is not None

    @property
    def judges(self) -> bool:
        """Whether every record has to be judged for a page (module docstring)."""
        return self.filters or self.sort is not None

    def keeps(self, row: Row) -> bool:
        return (not self.need or row["need"] is not None) and self.state in (None, state_of(row))

    def chosen(
        self, held: Sequence[Identity], rows_of: Callable[[list[Identity]], Sequence[Row]]
    ) -> list[tuple[Identity, Row]]:
        """The records of `held` the request keeps, each with its row (`rows_of`: `store.rows_for`, which leaves out a
        record no list shows, `agent_hub.subscriptions.outcomes`)."""
        rows = {str(row["id"]): row for row in rows_of(list(held))}
        found = [(record, rows[str(record.id)]) for record in held if str(record.id) in rows]
        return [(record, row) for record, row in found if self.keeps(row)]

    def place(self, record: Identity, row: Row) -> tuple[int, int, int]:
        """The place of a row by `sort`, of the types `PLACE`: `attention` - what waits for a person first, then what
        the platform settles by itself, then the rest, each newest change first; `waiting` - the longest waiting first,
        those without a need after them; `created` - the newest first."""
        need = row["need"]
        if self.sort == CREATED:
            return (0, *ordered.newest(record.created_at, record.id))
        if self.sort == WAITING and need is not None:
            since, _ = ordered.newest(parse_time(need["since"]), record.id)
            return (0, -since, record.id.int)
        if self.sort == WAITING:
            return (1, *ordered.newest(record.updated_at, record.id))
        rank = 2 if need is None else int(need["blocker"] is None)
        return (rank, *ordered.newest(record.updated_at, record.id))


PLACE = (int, int, int)
"""The types of `Choice.place`, for the cursor of a page."""
EVERY = Choice()


def state_of(row: Row) -> str:
    state = row["state"]
    if state is None:
        return "unknown"
    return "usable" if state["usable"] else "exhausted"


def checked(sorts: Sequence[str], *, need: str | None, state: str | None, sort: str | None) -> Choice:
    """The three parameters; `400 request_invalid` at the first one with another value than its own."""
    for name, value, known in (("need", need, ("1",)), ("state", state, STATES), ("sort", sort, sorts)):
        if value is not None and value not in known:
            raise HubError("request_invalid", detail={"pointers": [f"/{name}"]})
    return Choice(need is not None, state, sort)
