"""The full current state of a session after the hub refused one of its transitions (HOT-44), or may have refused it.

A `session_transition` the hub refuses (`rejected`, for example `request_invalid` when its state machine does not
allow the step) leaves the hub with a state the session no longer has: the web shows a wrong state and the task looks
stuck. The runner therefore reports the session's **full current state** once more, as a `session_transition` with
`resync: true` behind the items already written. The hub takes it from every state that has not begun to end
(`agent_hub.sessions.derive.resync_step`), so a refused transition never leaves the hub's state wrong for good - with
one exception: a live state without a null whose refusal is lost and that is sent again is answered `replayed` and
followed by nothing, so the hub keeps its state until the session's next change of state.

A hub answers a resent item `replayed`, whatever it answered the first time. For a transition that names null for one
of `RESET_FIELDS` that may hide a refusal: a hub rolled back to one that takes no null refuses such a transition as a
whole, also a queued `stopped` or `failed`, which nothing else would report again. `follows` names the answers the
runner follows up: every refusal, and `replayed` for a transition with a null. At a hub that took the first one the
follow-up reports the state it has already, which changes nothing.

Two refusals look alike by their code (`request_invalid`). One by the state machine names the hub's state of the
session (`state`), so that hub read the body and takes null. One without a state, of a body with a null, may be about
the null: what follows names none, whatever the hub said last (`RESETS`), because the device learns of a rollback only
with its next device state.

`body(...)` builds the item that follows, in the caller's transaction, which also stores the acknowledgement:

- **a final transition** (`stopped`, `failed`) with a null that was refused for it or is `replayed`: the same body
  without the null and with no `resync`, which every hub takes from every state that has not ended. Any other one:
  nothing, the hub ended the session itself. The `stopping` of a session cut for a move (`cut`, ADR-631) goes the same
  way while the session still stops: that form carries no `resync`, and the hub needs its prompt;
- **a full-state report** that was refused or is `replayed` with a null: once more without it. Any other one: nothing
  (no loop: the hub refused the full state itself, for example because it ends the session);
- **any other transition**: the session's current state from its row, with `resync`. While the reported body still names
  that state its time, reason and wait stay as reported (a hub that has the same wait or a later one changes nothing;
  without the wait the hub would clear its own); otherwise it goes with the device time now and no reason. Model,
  access, version, conversation and VM are the present ones (`sessions.records.state_body`), never those of the
  refused body when the session knows them, also when it knows that there is none and null may not be named. Nothing
  for a session unknown or ended here: its final transition is in the outbox already.

Null is named only to a hub that takes it (`RESETS`), and never in answer to a transition whose null may be the reason.
So one transition is followed by at most two reports, the second without a null, and the answers end.

An item of `NEWER` is followed up in one case (`as_before`): it names what only a newer hub takes - `usage` the requests
it adds up (`parts`) and their prompt cache measurement (`cache`), `run_usage` the record that served them
(`subscription_id`), `runtime` the measurements it combines (`ticks`) -, and a hub that was rolled back to one from
before that field refuses the whole body. The refusal counted nothing, so the same item goes once more, as a new one and
without the newest of these fields it names. When that form is refused as well, the hub is older still, and it goes once
more without the next one: a `usage` item first without `cache` and with `parts`, because a hub judges the time of every
request by `parts` and would charge the sums by one time without them, and without `parts` only at a hub that refuses
that form itself. Each step takes one field away, so the answers end. A `runtime` item goes as one item per measurement
(`per_tick`), because such a hub could not charge the sums exactly. An item whose refusal was lost is answered
`replayed` and not repeated: the hub that took it answers the same, and a repeat would count twice.

For a combined `runtime` item and a `usage` item with `cache` that gap is closed before it opens: a push with one names
what it needs (`NEEDS`), so a hub from before `ticks` or `cache` refuses the push as a whole and keeps no receipt of the
item (`agent_runner.sync.push`). What is left here is such an item refused by a hub that knows the field, and a `usage`
item without `cache` refused by a hub from before `parts`.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from datetime import UTC, datetime, timedelta
from typing import Any

from psycopg import AsyncConnection

from agent_runner.sessions import records

SESSION_TRANSITION = "session_transition"
FINAL = frozenset({"stopped", "failed"})
RESETS = "transition_resets"
"""The field of the device state with which a hub says (`true`) that null for one of `RESET_FIELDS` of a
`session_transition` means "none any more"; a field left out always means "unchanged". A hub that does not send it
refuses such a transition (`request_invalid`), so the runner leaves the fields out for it."""
RESET_FIELDS = ("agent_version", "model_id")
REPLAYED = "replayed"
REJECTED = "rejected"
SCHEMA_REFUSAL = "request_invalid"
"""The code of a body the hub cannot read; its state machine refuses with the same code and names its `state`."""


RUNTIME = "runtime"
USAGE = "usage"
NEWER: Mapping[str, tuple[str, ...]] = {
    USAGE: ("cache", "parts"),
    "run_usage": ("subscription_id",),
    RUNTIME: ("ticks",),
}
"""Item kind -> the fields a hub from before them refuses, the newest first. The answer does not say which field it
refused, but a hub that takes one of them takes every older one, so each refusal takes the newest away (`as_before`)."""
NEEDS: Mapping[str, str] = {"cache": USAGE, "ticks": RUNTIME}
"""What a push names in `needs` (`contracts/api/device-outbox.request.json`) -> the kind of the items that carry the
field of that name, the newest first. A hub that knows one of them knows every older one."""


def need(item_kind: str, sent: Mapping[str, Any]) -> str | None:
    """What a hub must take to read this item (`NEEDS`): `ticks` for a combined `runtime` item, `cache` for a `usage`
    item with the prompt cache measurement; None for one that every hub with `needs` reads."""
    return next((name for name, kind in NEEDS.items() if kind == item_kind and name in sent), None)


def needs(entries: Iterable[Mapping[str, Any]]) -> list[str]:
    """What the items of a push need, each once, the newest first."""
    found = {need(entry["item_kind"], entry["body"]) for entry in entries}
    return [name for name in NEEDS if name in found]


def parts(sent: Mapping[str, Any]) -> list[dict[str, Any]]:
    """The bodies a hub from before the need of an item takes in its place, in their order: a combined `runtime` item
    as one per measurement, a `usage` item as itself without `cache`, which changes nothing of what is counted or
    charged. A body that needs nothing stays as it is."""
    if "cache" in sent:
        return [{name: value for name, value in sent.items() if name != "cache"}]
    return per_tick(sent)


def as_before(item_kind: str, sent: Mapping[str, Any], result: Mapping[str, Any]) -> list[dict[str, Any]]:
    """The bodies that follow a refusal of `sent` as one the hub cannot read (module docstring), in their order; none
    for every other item and answer."""
    refused = result.get("status") == REJECTED and result.get("error") == SCHEMA_REFUSAL
    newer = [name for name in NEWER.get(item_kind, ()) if name in sent]
    if not newer or not refused:
        return []
    if item_kind == RUNTIME:
        return per_tick(sent)
    return [{name: value for name, value in sent.items() if name != newer[0]}]


def per_tick(sent: Mapping[str, Any]) -> list[dict[str, Any]]:
    """A `runtime` body as every hub takes it: one per measurement of `ticks` (its length and the bearer's share, in
    milliseconds), one after the other from `from`; a body without `ticks` is one measurement and stays as it is."""
    alone = {name: value for name, value in sent.items() if name != "ticks"}
    if not sent.get("ticks"):
        return [alone]
    found, begin = [], datetime.fromisoformat(sent["from"])
    for length, share in sent["ticks"]:
        end = begin + timedelta(milliseconds=length)
        span = {"from": time_text(begin.timestamp()), "to": time_text(end.timestamp()), "runtime_ms": share}
        found.append(alone | span)
        begin = end
    return found


def time_text(seconds: float) -> str:
    """`2026-11-21T12:00:00.000Z` (contracts `time`) of a Unix time."""
    value = datetime.fromtimestamp(seconds, UTC)
    return value.strftime("%Y-%m-%dT%H:%M:%S.") + f"{value.microsecond // 1000:03d}Z"


def without_nulls(found: Mapping[str, Any]) -> dict[str, Any]:
    """The body of a `session_transition` without the `RESET_FIELDS` that are null, as every hub takes it."""
    return {name: value for name, value in found.items() if value is not None or name not in RESET_FIELDS}


def names_null(sent: Mapping[str, Any]) -> bool:
    """Whether a transition says that the session has no model or no version any more."""
    return any(name in sent and sent[name] is None for name in RESET_FIELDS)


def follows(sent: Mapping[str, Any], result: Mapping[str, Any]) -> bool:
    """Whether the hub's answer to a `session_transition` is followed up (module docstring)."""
    return result.get("status") == REJECTED or (result.get("status") == REPLAYED and names_null(sent))


def stays(sent: Mapping[str, Any]) -> bool:
    """Whether a transition's follow-up is kept when a later item of the same session needs one as well: a final one
    with a null is the only word of the session's end, and whatever comes behind it reports nothing."""
    return sent.get("state") in FINAL and names_null(sent)


def null_in_doubt(sent: Mapping[str, Any], result: Mapping[str, Any]) -> bool:
    """Whether the hub may have refused the transition for its null (module docstring)."""
    if not names_null(sent):
        return False
    return result.get("status") == REPLAYED or (result.get("error") == SCHEMA_REFUSAL and result.get("state") is None)


async def body(
    conn: AsyncConnection[Any],
    sent: Mapping[str, Any],
    result: Mapping[str, Any],
    wall: float,
    resets: bool = False,
) -> dict[str, Any] | None:
    """The `session_transition` body that follows the hub's answer `result` to `sent`, None when there is nothing to
    report (module docstring). `resets`: the hub said last that it takes null for `RESET_FIELDS` (`RESETS`)."""
    session_id = sent.get("session_id")
    doubt = null_in_doubt(sent, result)
    if not isinstance(session_id, str):
        return None
    if sent.get("state") in FINAL:
        return without_nulls(sent) if doubt else None
    if sent.get("resync") is True and not doubt:
        return None
    session = await records.get(conn, session_id)
    if session is None or session.state in FINAL:
        return None
    if sent.get("cut") is True:
        return without_nulls(sent) if doubt else None
    now = time_text(wall)
    present = await records.state_body(conn, session, session.state, None, at=now, resets=True)
    found = dict(present) if resets and not doubt else without_nulls(present)
    if sent.get("state") == session.state:
        reported = {name: value for name, value in without_nulls(sent).items() if name not in present}
        found |= {**reported, "at": sent.get("at", now), "reason": sent.get("reason")}
    found["resync"] = True
    return found
