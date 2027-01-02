"""A login stored again under the ID of a record that was removed (05-runner.md section 10.6, ADR-1892 section 6d).

The new record starts at version 1 again, so its ID and its version may be those of the record before it: what a poller
keeps by them would be said of a login it never read. Only the signature of the sealed record tells the two apart; every
stored version has its own (`subscriptions.Subscription.login`).

- `seen(signed, login)`: notes the login a poller reads now and says whether it took the place of the one noted before
  it: the same record ID with another signature and no later version. A renewal or a login of the same record always
  stores a later one. Each poller keeps `signed` for as long as the daemon runs, also while the record is gone, and
  drops what it kept of the record when the answer is True.
- `forget(context, record_id)`: drops what is kept for all pollers of the daemon: the marks of a reading
  (`refusals.forget`), the time since which the record cannot be measured and its failed rereads (`need`), and the
  failures to open it (`unopened`).

A record that was removed and stored again while the daemon was not running is not noticed here. Only what `refusals`
keeps outlives the daemon: its marks of a refusal hold for at most `renewal.REFUSED_AGAIN_S`, and what it keeps of the
platform's own logins names the login it is of, which the cache's generation of the record tells from a later one
(`refusals.Known.former`, `own_logins.OwnLogins.restore`).
"""

from __future__ import annotations

from typing import Any

from agent_runner.credentials.subscriptions import Login
from agent_runner.quota import need, refusals, unopened

Signed = dict[str, tuple[int, str | None]]
"""Record ID -> (version, signature) of the login a poller read last."""


def seen(signed: Signed, login: Login) -> bool:
    record_id, version, sig = login
    before = signed.get(record_id)
    signed[record_id] = (version, sig)
    return before is not None and before[1] != sig and version <= before[0]


async def forget(context: Any, record_id: str) -> None:
    need.forget(context, record_id)
    unopened.forget(context, record_id)
    await refusals.forget(context, record_id)
