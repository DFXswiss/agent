"""Fetch, hand-over and outcome of the hub's notices (package docstring)."""

from __future__ import annotations

import asyncio
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from agent_runner.github import events, keeper
from agent_runner.modes import drivers
from agent_runner.prompts import speaker
from agent_runner.sync.http import HubRefusal, HubTransportError
from agent_runner.sync.runtime import runtime

TARGET = "/v1/device/notices"
ATTRIBUTE = "hub_notices"
WAKE_ATTRIBUTE = "hub_notices_wake"
CAUSES = {"monitor": "monitor"}
"""The kinds this device hands, each with the cause of its stored platform prompt."""
DELIVERED, HELD = "delivered", "held"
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


@dataclass
class Memory:
    """What the fetches of this daemon keep between rounds, only for the notices the hub lists."""

    reported: dict[str, str] = field(default_factory=dict)
    """Notice -> the outcome the hub took: the same outcome is not reported twice."""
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
    if kind not in CAUSES or covers is None:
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


async def hand(context: Any, notice: Notice) -> str:
    """Hand the notice to its session (package docstring, "Hand-over"): `delivered`, or `held` while the session cannot
    take it now (the hub lists only sessions this device runs)."""
    line = speaker.check(speaker.PLATFORM + notice.line)
    handed = await drivers.deliver(
        context, notice.session_id, notice.prompt_id, notice.text, line=line, cause=CAUSES[notice.kind]
    )
    return DELIVERED if handed else HELD


async def report(context: Any, notice: Notice, outcome: str) -> None:
    """`POST /v1/device/notices/{id}` once per outcome (package docstring, "Outcome"); a refusal of the hub (the notice
    is no longer open) counts as told, a hub that cannot be reached is told with the next fetch."""
    sync = runtime(context)
    kept = memory(context)
    if sync is None or kept.reported.get(notice.id) == outcome:
        return
    body = {"kind": notice.kind, "outcome": outcome, "session_id": notice.session_id, "covers": list(notice.covers)}
    try:
        await sync.client.request("POST", f"{TARGET}/{notice.id}", body)
    except HubRefusal as refused:
        _line(context, f"report_refused id={notice.id} code={refused.code}")
    except HubTransportError as failed:
        _line(context, f"report_failed id={notice.id} error={type(failed).__name__}")
        return
    kept.reported[notice.id] = outcome


async def run_once(context: Any) -> int:
    """One fetch: every notice handed and its outcome reported; the number of notices the hub listed. A failure of one
    notice is logged and ends only that notice's round."""
    notices = await fetch(context)
    if notices is None:
        return 0
    kept = memory(context)
    listed = {notice.id for notice in notices}
    for gone in [ident for ident in kept.reported if ident not in listed]:
        del kept.reported[gone]
    for notice in notices:
        try:
            await report(context, notice, await hand(context, notice))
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
