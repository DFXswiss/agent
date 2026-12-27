"""The orders of the summary: accept and return (ADR-1191 section 4, ADR-2721 point 10, SUB-SUMMARY-ORDER).

`GET /v1/me/subscriptions/summary` reads, computes and encodes nothing itself. A request without a kept order leaves one
here (`place`) and answers at once with its ID and its state; one thread of this process makes the answer after it
(`WORKERS`), and the client fetches it with a request that names the order (`find`).

- **No figure is older than its request.** An order never takes the answer of one that was already being made when the
  request came: the work reads the database after the request placed its order. Requests of one user for the same
  figures share an order that has not begun, so the same work never runs twice for requests that wait together.
- **An order belongs to its user** and to the hub that took it: named by anybody else it is as unknown as one that does
  not exist, and the request then leaves an order of its own.
- **The order of arrival.** Every order is worked off in it; none is refused and none has a time limit. A user with more
  than `WAITING` orders not begun yet - more than any client leaves - loses the oldest of them, and a request that still
  asks for that one leaves a new order.
- **The answers** lie only in the memory of the process (exactly one hub process serves a database): `KEPT_SECONDS`
  after they were made and at most `KEPT` of them. What is no longer kept, also after a restart of the hub, is an
  unknown order: the client's next request leaves a new one.
- A failure of the work is the answer of the request that fetches it.
- A hub that stops waits for the order being made, before its pool closes, and drops the others (`stop`)."""

from __future__ import annotations

import re
import secrets
import threading
import time
from collections import OrderedDict
from collections.abc import Callable, Hashable
from concurrent.futures import Future, ThreadPoolExecutor, wait
from dataclasses import dataclass
from typing import Any
from uuid import UUID

from agent_hub.errors import HubError
from agent_hub.http import timing

OWNER = "me.subscriptions.summary"
"""The owner of the statements of an order (`task me.subscriptions.summary`, `agent_hub.http.timing`)."""
WORKERS = 1
"""One: the interpreter runs one thread at a time, so more of them make the same answers no sooner and take more of it
from the requests beside them."""
KEPT_SECONDS = 60.0
KEPT = 64
WAITING = 8
ORDER_RE = re.compile(r"^[A-Za-z0-9_-]{22}$")
monotonic = time.monotonic
"""The clock of the expiry (a test sets its own)."""


@dataclass(eq=False)
class Order:
    """One answer asked for: whose, by which hub (`context`), for which figures (`asked`)."""

    id: str
    context: Any
    user: UUID
    asked: Hashable
    answer: Future[bytes]
    ended: float | None = None

    @property
    def waiting(self) -> bool:
        """Its work has not begun."""
        return not self.answer.running() and not self.answer.done()

    @property
    def state(self) -> str:
        return "waiting" if self.waiting else "working"


_worker = ThreadPoolExecutor(max_workers=WORKERS, thread_name_prefix="agent-hub-summary")
_LOCK = threading.Lock()
_ORDERS: OrderedDict[str, Order] = OrderedDict()
"""The orders this process keeps, oldest first."""


def _dropped(found: list[Order]) -> None:
    for order in found:
        order.answer.cancel()  # one that runs or ended goes on: only nobody finds it any more
        _ORDERS.pop(order.id, None)


def _tidy() -> None:
    """Drop the answers that are no longer kept (module docstring)."""
    clock = monotonic()
    ended = [order for order in _ORDERS.values() if order.ended is not None]
    late = [order for order in ended if order.ended is not None and clock - order.ended > KEPT_SECONDS]
    _dropped(late)
    kept = [order for order in ended if order.id in _ORDERS]
    _dropped(kept[: max(0, len(kept) - KEPT)])


def place(context: Any, user: UUID, asked: Hashable, work: Callable[[], bytes]) -> Order:
    """The order of `user` for the figures `asked`: one that waits already, else a new one, whose `work` makes the
    answer after this request. It never waits for an order."""
    with _LOCK:
        _tidy()
        waiting = [
            order for order in _ORDERS.values() if order.context is context and order.user == user and order.waiting
        ]
        for order in waiting:
            if order.asked == asked:
                return order
        _dropped(waiting[: max(0, len(waiting) - WAITING + 1)])
        # the thread carries no context: its statements count under `OWNER` and not under this request
        answer = _worker.submit(timing.owned("task", OWNER, work))
        order = Order(secrets.token_urlsafe(16), context, user, asked, answer)
        _ORDERS[order.id] = order
    answer.add_done_callback(lambda _answer: setattr(order, "ended", monotonic()))
    return order


def find(context: Any, user: UUID, name: str | None) -> Order | None:
    """The kept order `name` of `user`, None for an unknown one; `400 request_invalid` for a malformed name."""
    if name is None:
        return None
    if ORDER_RE.fullmatch(name) is None:
        raise HubError("request_invalid", detail={"pointers": ["/order"]})
    with _LOCK:
        _tidy()
        order = _ORDERS.get(name)
    return order if order is not None and order.context is context and order.user == user else None


def stop(context: Any) -> None:
    """Drop the orders of this hub and wait for the one being made. The hub calls it in its stop, before its pool
    closes."""
    with _LOCK:
        found = [order for order in _ORDERS.values() if order.context is context]
        _dropped(found)
    wait([order.answer for order in found if not order.answer.cancelled()])
