"""The draft hold of a pull request for auto-merge (ADR-1316 P5): copies of the A38 guard's reading of the timeline
(`agent_cli.a38_guard.load_draft_hold` with its `DraftHold`) and of the device's classification of it
(`agent_runner.github.automerge.hold_state`, which is `agent_cli.pr_lifecycle._draft_hold_state` as lifecycle
reconciliation lets it hold), the guard's words kept, compared with them by
`tests/platform/hub/automerge/rules/test_draft_hold_parity.py`.

A person who sets a pull request to draft holds it there (`held`) until a person marks it ready again or a first-run
review comment names the current head and is newer than the hold. Draft events of a bot or app and the guard's own do
not hold. A timeline that does not read is `unavailable`; with no person's hold and a Ready as the newest draft or
ready event, the hold is `pending` while the pull request is still a draft (the timeline has not caught up) and `none`
once it is ready.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from agent_hub.automerge.rules.guard_copy import _utc
from agent_hub.automerge.rules.guard_reviews import RateLimited
from agent_hub.automerge.rules.visual_copy import APP_LOGINS


class TimelineUnavailable(Exception):
    """The timeline cannot be read (the guard's `_TimelineUnavailable`: 401, 403 or 404 while paginating); raised by the
    iteration of the events."""


@dataclass(frozen=True)
class DraftHold:
    """Newest person who set the pull request to draft without a later release (`a38_guard.DraftHold`)."""

    actor_id: int
    login: str
    created_at: str


def load_draft_hold(events: Iterable[Any], *, guard_user_id: int) -> tuple[str, DraftHold | None]:  # noqa: PLR0911, PLR0912 - the guard's code
    """The newest human draft hold, or a reason no hold can be read (`a38_guard.load_draft_hold`): `events` the issue
    timeline newest first, whose iteration raises `TimelineUnavailable` for a timeline that does not read."""
    newest_is_ready = False
    seen_event = False
    ready_released = False
    try:
        for event in events:
            if not isinstance(event, Mapping):
                return "unavailable", None
            kind = event.get("event")
            if not isinstance(kind, str) or not kind:
                return "unavailable", None
            if kind not in {"ready_for_review", "convert_to_draft"}:
                continue
            if not seen_event:
                seen_event = True
                newest_is_ready = kind == "ready_for_review"
            created_at = event.get("created_at")
            event_id = event.get("id")
            actor = event.get("actor")
            if kind == "ready_for_review":
                if ready_released:
                    continue
                if not isinstance(created_at, str) or type(event_id) is not int:
                    continue
                if not isinstance(actor, Mapping):
                    continue
                if actor.get("type") != "User":
                    continue
                login = actor.get("login")
                actor_id = actor.get("id")
                if not isinstance(login, str) or type(actor_id) is not int:
                    continue
                # A person's Ready event ends every older hold. Keep walking so an older draft event still cannot hold.
                ready_released = True
                continue
            if ready_released:
                # Older than the newest person's Ready event, so it cannot hold, and its shape no longer matters.
                continue
            if not isinstance(actor, Mapping):
                return "unavailable", None
            actor_type = actor.get("type")
            if not isinstance(actor_type, str) or not actor_type:
                return "unavailable", None
            if actor_type != "User":
                continue
            if not isinstance(created_at, str) or type(event_id) is not int:
                return "unavailable", None
            login = actor.get("login")
            actor_id = actor.get("id")
            if not isinstance(login, str) or not login or type(actor_id) is not int:
                return "unavailable", None
            if actor_id == guard_user_id:
                continue
            return "ok", DraftHold(actor_id=actor_id, login=login, created_at=created_at)
    except TimelineUnavailable:
        return "unavailable", None
    if newest_is_ready:
        return "pending", None
    return "ok", None


def hold_state(
    status: str, hold: DraftHold | None, *, draft: bool, head: str, first_head: str, first_created_at: str
) -> str:
    """The draft hold as lifecycle reconciliation lets it hold (`automerge.hold_state`): `none`, `held`, `pending` or
    `unavailable`; a hold is released by a first-run review comment that names the current head and is newer than it."""
    if status == "pending":
        return "pending" if draft else "none"
    if status != "ok":
        return "unavailable"
    if hold is None:
        return "none"
    named, held = _utc(first_created_at) if first_created_at else None, _utc(hold.created_at)
    released = bool(first_head) and first_head == head and named is not None and held is not None and named > held
    return "none" if released else "held"


def released(held_at: str, named: datetime | None) -> bool:
    """Whether a Review 1 of the current head given at `named` releases a person's hold set at `held_at`, by the rule of
    `hold_state` (strictly newer than the hold): the Review 1 record of exactly the head while the switch
    `records_decide` is on (`agent_hub.automerge.review_columns.released`); never without both times."""
    held = _utc(held_at)
    return named is not None and held is not None and named > held


def held_since(events: Iterable[Any] | None, *, guard_user_id: int, draft: bool) -> tuple[str, str | None]:
    """The fact `draft_hold` while the switch `records_decide` is on (`guard.guarded` with `records`): the hold of the
    timeline classified as `draft_hold` does, but no review comment releases it - there is none; the Review 1 record of
    exactly the head does at the decision (`released`) - with the time the person set it for a hold that holds, else
    None. A timeline that does not read, or that the guard's code fails on, is `unavailable`."""
    if events is None:
        return "unavailable", None
    try:
        status, hold = load_draft_hold(events, guard_user_id=guard_user_id)
    except RateLimited:
        raise
    except Exception:  # fail closed, as `draft_hold` does
        return "unavailable", None
    state = hold_state(status, hold, draft=draft, head="", first_head="", first_created_at="")
    return state, hold.created_at if state == "held" and hold is not None else None


READY_KINDS = frozenset({"ready_for_review", "convert_to_draft"})


HOLD_STATES = frozenset({"none", "held", "unavailable"})
UNREAD: dict[str, Any] = {
    "state": "unavailable",
    "holder": None,
    "else": "unavailable",
    "ready": None,
    "newest": None,
}
HUB_WRITERS = APP_LOGINS
"""The logins of the coordinator role's writer of every organization: the one App of DFX Agent (ADR-1759), whose
`ready_for_review` is the hub's own Ready (`prflow.live.GitHubWriter`, ADR-1939)."""


def _newest_ready(events: list[Any]) -> dict[str, Any] | None:
    """Who took the pull request out of draft last (Review 1 of f98a351): the newest `ready_for_review` of the timeline
    (newest first) with its time and its actor - `hub` for the coordinator role's App (`HUB_WRITERS`), `person` for a
    user, `other` for any other bot or app - or None when the timeline names none or the entry does not read."""
    for event in events:
        if not isinstance(event, Mapping) or event.get("event") != "ready_for_review":
            continue
        actor, at = event.get("actor"), event.get("created_at")
        if not isinstance(actor, Mapping) or not isinstance(at, str):
            return None
        login, kind = actor.get("login"), actor.get("type")
        by = (
            "hub"
            if isinstance(login, str) and login.lower() in HUB_WRITERS
            else "person"
            if kind == "User"
            else "other"
        )
        return {"by": by, "at": at}
    return None


def _newest_kind(events: list[Any]) -> str | None:
    """The kind of the newest draft or ready event of the timeline (newest first), whoever made it: `ready` or `draft`;
    None without one or for an entry that does not read. A pull request out of draft whose newest event is a `draft` has
    an event the timeline does not show yet (`agent_hub.prflow.facts.send_back`)."""
    for event in events:
        if not isinstance(event, Mapping):
            return None
        if event.get("event") in READY_KINDS:
            return "ready" if event["event"] == "ready_for_review" else "draft"
    return None


def _walk(events: list[Any], skip: int | None) -> tuple[str, int | None]:
    """The hold of `events` (newest first) as ADR-1905 reads it, the events of the account `skip` left out (they hold
    nothing and end nothing), with the account of the event that decided it (None when none did)."""
    for event in events:
        if not isinstance(event, Mapping) or not isinstance(event.get("event"), str):
            return "unavailable", None
        if event["event"] not in READY_KINDS:
            continue
        actor = event.get("actor")
        if not isinstance(actor, Mapping) or not isinstance(actor.get("type"), str):
            return "unavailable", None
        if actor["type"] != "User":
            continue  # a bot's or an app's event - the platform's App among them - holds nothing
        found = actor.get("id")
        account = found if isinstance(found, int) and not isinstance(found, bool) else None
        if skip is not None and account == skip:
            continue
        if event["event"] == "ready_for_review":
            return "none", account
        if account is None or not isinstance(actor.get("login"), str) or not isinstance(event.get("created_at"), str):
            return "unavailable", None
        return "held", account
    return "none", None


def ready_hold(events: Iterable[Any] | None) -> dict[str, Any]:
    """A person's draft hold as the Ready rule of ADR-1905 reads it (the device's `ready_rule.hold_of` before WP-29b,
    which the hub's Ready rule keeps, ADR-1939), the kept fact `hubfacts.READY_HOLD`: `events` the issue timeline newest
    first (None: it does not read). A person's `ready_for_review` ends every older hold (`none`), a person's
    `convert_to_draft` newer than it holds (`held`); a bot's or an app's draft or ready event holds nothing; unlike
    `draft_hold`, a review comment never ends a person's hold - only a person's Ready does. An entry that does not read
    where it could hide a hold, or a timeline that does not read, is `unavailable`.

    ADR-1905 section 1: the account a session acts as is the platform's own, so its draft events hold nothing either -
    a session that set its own pull request back to draft takes it out again. The hub learns that account only with
    the session's request (`readying.ReadyFacts.actor`), so the fact keeps both readings: `state` with every person's
    event, `holder` the account of the event that decided it, and `else` the reading without that account's events
    (`hold_for`). `ready` names who took the pull request out of draft last (`_newest_ready`), the evidence the hub's
    compensation of an unclear Ready needs (`prflow.ready._reviewed`, Review 1 of f98a351), and `newest` the kind of the
    newest draft or ready event (`_newest_kind`); the walks read the same timeline, no read of their own."""
    if events is None:
        return dict(UNREAD)
    try:
        found = list(events)
    except TimelineUnavailable:
        return dict(UNREAD)
    state, holder = _walk(found, None)
    other = _walk(found, holder)[0] if holder is not None else state
    return {
        "state": state,
        "holder": holder,
        "else": other,
        "ready": _newest_ready(found),
        "newest": _newest_kind(found),
    }


def hold_for(fact: object, own: int | None = None) -> str | None:
    """A person's hold of the kept fact `ready_hold` for a request that acts as the GitHub account `own` (its events
    hold nothing; None: no session's account, auto-merge's own Ready): `none`, `held` or `unavailable`; None for a fact
    that does not read (built before it). A bare state is taken as it is (no account decided it)."""
    if isinstance(fact, str):
        return fact if fact in HOLD_STATES else None
    if not isinstance(fact, Mapping):
        return None
    state = fact.get("else") if own is not None and fact.get("holder") == own else fact.get("state")
    return state if isinstance(state, str) and state in HOLD_STATES else None


def draft_hold(
    events: Iterable[Any] | None, *, guard_user_id: int, draft: bool, head: str, first_head: str, first_created_at: str
) -> str:
    """The fact `draft_hold` (`automerge.guard_sync`'s last step): the hold of the timeline classified; a timeline the
    guard's code fails on is `unavailable`, and so is a timeline that does not read at all (`events` None)."""
    if events is None:
        return "unavailable"
    try:
        status, hold = load_draft_hold(events, guard_user_id=guard_user_id)
    except RateLimited:
        raise
    except Exception:  # fail closed, as the device does on a timeline the guard's code does not expect
        return "unavailable"
    return hold_state(status, hold, draft=draft, head=head, first_head=first_head, first_created_at=first_created_at)
