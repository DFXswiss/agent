"""Fetch, hand-over and outcome of the hub's notices (package docstring)."""

from __future__ import annotations

import asyncio
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from agent_runner.github import events, keeper
from agent_runner.modes import drivers
from agent_runner.notices import telegram
from agent_runner.prompts import speaker
from agent_runner.sync.http import HubRefusal, HubTransportError
from agent_runner.sync.runtime import runtime

TARGET = "/v1/device/notices"
ATTRIBUTE = "hub_notices"
WAKE_ATTRIBUTE = "hub_notices_wake"
CAUSES = {"monitor": "monitor", "coordinator": "mode"}
"""The kinds this device hands to a session, each with the cause of its stored platform prompt (a job of the working
mode `coordinator` is a mode's prompt, as a driver's wake)."""
KINDS = frozenset({*CAUSES, telegram.KIND})
"""Every kind this device takes: those of `CAUSES` and `telegram` (ADR-1495), whose text it sends to the owner's
Telegram chats instead of a session (`agent_runner.notices.telegram`). A runner before ADR-1495 leaves a notice of the
kind `telegram` out (`notice_of` answers None), and the hub keeps it listed until an updated runner sends it."""
DELIVERED, HELD, REFUSED = "delivered", "held", "refused"
TEXT_MAX = 16_384
_UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$")


@dataclass(frozen=True)
class Notice:
    """One notice of `GET /v1/device/notices` (`notice_of`)."""

    id: str
    kind: str
    session_id: str
    prompt_id: str
    text: str
    line: str
    covers: tuple[str, ...]

    @property
    def key(self) -> tuple[str, str]:
        """The notice with the session it is listed for: what the daemon keeps of it is kept per session."""
        return self.id, self.session_id


Key = tuple[str, str]
"""A notice and the session the hub listed it for (`Notice.key`)."""


@dataclass
class Memory:
    """What the fetches of this daemon keep between rounds, only for the notices the hub lists."""

    reported: dict[Key, str] = field(default_factory=dict)
    """Notice and session -> the outcome the hub took: the same outcome is not reported twice for the same session; a
    notice the hub lists for another session is handed and reported anew."""
    delivered: set[Key] = field(default_factory=set)
    """Notices and sessions handed whose `delivered` the hub has not taken yet: reported again, not handed again."""
    not_before: dict[Key, float] = field(default_factory=dict)
    """Notice and session -> the time of the daemon's loop before which its outcome is not reported again: the hub's
    own `Retry-After` of a refusal that holds (`429`, `5xx`)."""
    unavailable: bool = False
    """The hub answered without the route once (logged once per daemon)."""


def memory(context: Any) -> Memory:
    found = getattr(context, ATTRIBUTE, None)
    if not isinstance(found, Memory):
        found = Memory()
        setattr(context, ATTRIBUTE, found)
    return found


def _line(context: Any, text: str) -> None:
    context.log.write(f"runner.notices {text}\n")
    context.log.flush()


def _ids(value: object) -> tuple[str, ...] | None:
    if not isinstance(value, list) or not value:
        return None
    if not all(isinstance(item, str) and _UUID_RE.fullmatch(item) for item in value):
        return None
    return tuple(value)


def notice_of(value: object) -> Notice | None:
    """A notice as the hub sends it (package docstring, "Fetch"), None when any field is missing or malformed."""
    if not isinstance(value, Mapping):
        return None
    ident, kind, session, prompt = (value.get(key) for key in ("id", "kind", "session_id", "prompt_id"))
    if not all(isinstance(item, str) and _UUID_RE.fullmatch(item) for item in (ident, session, prompt)):
        return None
    text, line, covers = value.get("text"), value.get("line"), _ids(value.get("covers"))
    if kind not in KINDS or covers is None:
        return None
    if not isinstance(text, str) or not text.strip() or len(text) > TEXT_MAX:
        return None
    if not isinstance(line, str) or not line.strip() or "\n" in line:
        return None
    return Notice(str(ident), str(kind), str(session), str(prompt), text, line, covers)


async def fetch(context: Any) -> list[Notice] | None:
    """The hub's open notices for the sessions of this device; None while the hub cannot be asked or has no such route
    (logged once per daemon); malformed notices are logged and left out."""
    sync = runtime(context)
    if sync is None:
        return None
    try:
        answer = await sync.client.request("GET", TARGET)
    except HubRefusal as refused:
        kept = memory(context)
        if not kept.unavailable:
            kept.unavailable = True
            _line(context, f"fetch_refused code={refused.code}")
        return None
    except HubTransportError as failed:
        _line(context, f"fetch_failed error={type(failed).__name__}")
        return None
    listed = answer.get("notices") if isinstance(answer, dict) else None
    found: list[Notice] = []
    for value in listed if isinstance(listed, list) else []:
        notice = notice_of(value)
        if notice is None:
            ident = value.get("id") if isinstance(value, Mapping) else None
            _line(context, f"notice_invalid id={ident if isinstance(ident, str) and _UUID_RE.fullmatch(ident) else ''}")
            continue
        found.append(notice)
    return found


async def handed(context: Any, notice: Notice) -> tuple[str, str | None]:
    """`(outcome, code)` of one hand-over: a notice of the kind `telegram` is sent to the owner's Telegram chats
    (`agent_runner.notices.telegram.send`, which also answers `refused` with its code), every other kind goes to its
    session (`hand`)."""
    if notice.kind == telegram.KIND:
        outcome, code = await telegram.send(context, notice.session_id, notice.text)
        _line(context, f"telegram id={notice.id} outcome={outcome}{'' if code is None else f' code={code}'}")
        return outcome, code
    return await hand(context, notice), None


async def hand(context: Any, notice: Notice) -> str:
    """Hand the notice to its session (package docstring, "Hand-over"): `delivered`, or `held` while the session cannot
    take it now (the hub lists only sessions this device runs)."""
    line = speaker.check(speaker.PLATFORM + notice.line)
    handed = await drivers.deliver(
        context, notice.session_id, notice.prompt_id, notice.text, line=line, cause=CAUSES[notice.kind]
    )
    return DELIVERED if handed else HELD


def _now() -> float:
    return asyncio.get_running_loop().time()


async def report(context: Any, notice: Notice, outcome: str, code: str | None = None) -> None:
    """`POST /v1/device/notices/{id}` once per outcome (package docstring, "Outcome"), a refusal with its `code`. The
    outcome counts as told only when the hub took it (`2xx`) or answered that the notice is no longer open (`404
    not_found`); any other refusal, and a hub that cannot be reached, is told again with a later fetch - after a refusal
    that names `Retry-After` (`429`, `5xx`) not before the hub's time has passed."""
    sync = runtime(context)
    kept = memory(context)
    key = notice.key
    if sync is None or kept.reported.get(key) == outcome or _now() < kept.not_before.get(key, 0.0):
        return
    body: dict[str, Any] = {
        "kind": notice.kind,
        "outcome": outcome,
        "session_id": notice.session_id,
        "covers": list(notice.covers),
    }
    if outcome == REFUSED and code is not None:
        body["code"] = code
    try:
        await sync.client.request("POST", f"{TARGET}/{notice.id}", body)
    except HubRefusal as refused:
        _line(context, f"report_refused id={notice.id} code={refused.code}")
        if refused.status != 404:
            if refused.retry_after is not None:
                kept.not_before[key] = _now() + refused.retry_after
            return
    except HubTransportError as failed:
        _line(context, f"report_failed id={notice.id} error={type(failed).__name__}")
        return
    kept.reported[key] = outcome
    kept.delivered.discard(key)
    kept.not_before.pop(key, None)


async def run_once(context: Any) -> int:
    """One fetch: every notice handed and its outcome reported; the number of notices the hub listed. A notice handed
    whose `delivered` the hub has not taken yet is only reported again, never handed again. A failure of one notice is
    logged and ends only that notice's round."""
    notices = await fetch(context)
    if notices is None:
        return 0
    kept = memory(context)
    listed = {notice.key for notice in notices}
    for gone in [key for key in kept.reported if key not in listed]:
        del kept.reported[gone]
    kept.delivered &= listed
    for gone in [key for key in kept.not_before if key not in listed]:
        del kept.not_before[gone]
    for notice in notices:
        try:
            code = None
            if notice.key in kept.delivered:
                outcome = DELIVERED
            else:
                outcome, code = await handed(context, notice)
                if outcome == DELIVERED:
                    kept.delivered.add(notice.key)
            await report(context, notice, outcome, code)
        except Exception as exc:  # this notice only: the next fetch carries it again
            _line(context, f"notice_failed id={notice.id} error={type(exc).__name__}")
    return len(notices)


def _wake(context: Any) -> asyncio.Event:
    found = getattr(context, WAKE_ATTRIBUTE, None)
    if not isinstance(found, asyncio.Event):
        found = asyncio.Event()
        setattr(context, WAKE_ATTRIBUTE, found)
    return found


async def hint(context: Any, _hint: Mapping[str, object]) -> None:
    """The hint `notice_now {}`: the notices are fetched at once (`run`). It carries nothing and is never trusted."""
    _wake(context).set()


async def run(context: Any) -> None:
    """The daemon task `notices`: a fetch with every hint `notice_now`, and for a lost hint with the branch keeper's
    tick (`keeper.TICK_S`). A failing fetch is logged and the loop goes on."""
    wake = _wake(context)
    while not context.stopping.is_set():
        await events.until(context, wake, keeper.TICK_S)
        wake.clear()
        try:
            await run_once(context)
        except Exception as exc:
            _line(context, f"tick_failed error={type(exc).__name__}")
