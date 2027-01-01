"""The hub's starts of checks for the CI controller (docs/platform/pull-request-records.md, "The comments end";
the hub's side: `agent_hub.cistart`, switch `ci_start_action`).

A member with write rights asks the hub to start light checks of a pull request head; the hub stores the start and
answers at once. The runner relays the controller's two calls to the hub: `starts` in the thread of the controller's
socket with a hub client of that thread (`agent_runner.ci.beside.answers`), `start_end` in the main loop
(`agent_runner.ci.area.Area`):

- `HubStarts.open`: `GET /v1/device/ci-starts`, the open starts of the workgroups the device is assigned to whose head
  is still the head of the open pull request, the members' before the hub's own, each oldest first, at most
  `STARTS_MAX` together (one line of the socket); when more of the hub's own wait than fit, they take turns. While the
  hub answers `404 not_found` (the switch is off) the read rests for `OFF_S` and answers none, so a hub without the
  switch is asked once per `OFF_S`, not on every poll; a read with `fresh` asks it also while the read rests, which the
  controller does only for a new comment command (`Controller.comments_fresh`). The starts the hub ordered itself
  (ADR-3419) come in a list of their own (`automatic`) without check names: they order the light checks of the base's
  definition. The hub lists them among the others as well, by the same ID and with names, for a controller that does not
  know the list `automatic`. A member's reruns (`reruns`, ADR-889, amendment of 2026-12-29) come in a third list, with
  their workgroup: each runs its named checks again whatever their end was. Those a session asked for come in a fourth
  one (`session_reruns`) of the same form, which a controller from before the rule that a rerun never starts a heavy
  check for the first time does not read (`Controller._known_run`). An admin's starts past the review rule (ADR-4463)
  come in a fifth one (`past_review`), with their workgroup as the reruns and in no other list, so a controller from
  before it never takes one and then holds its checks; each says how old it was when the hub answered (`age_ms`), by the
  hub's clocks alone.
  The other starts the hub refused before ADR-4463 come in a sixth one (`poll_only`) of the same form and in no other
  list: those of pull requests outside the core repositories, whose workgroup the controller compares with the one that
  bears the head's run (`outside`, whoever gave them), and those an admin gave for a core repository in a workgroup they
  hold no grant in (`by_admin`); a rerun among them says so (`rerun`). A controller that does not know the list never
  takes one: it would read GitHub for it (KONZEPT E-93).
- `HubStarts.end`: `POST /v1/device/ci-starts/{start}` with `taken`, or `refused` with one of `REASONS`; the hub ends an
  open start once (a conditional update), answers the same end again by the same device with the same state, and refuses
  every other (`409 conflict`: the start ended otherwise, expired, its head was pushed over or its pull request closed,
  `LinkRefused("ended")`; `404`: `LinkRefused("not_found")`). The answer says with `automatic` whether the hub ordered
  the start itself; from a hub that does not say so yet it is None.

Any other refusal or a transport failure is `LinkRefused("hub_unavailable")`: the controller asks again on its next
poll. Log lines carry IDs and codes only, never the repository.
"""

from __future__ import annotations

import re
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any, Protocol

from agent_runner.ci.link import LinkRefused
from agent_runner.sync.http import HubRefusal, HubTransportError

TARGET = "/v1/device/ci-starts"
OFF_S = 300.0
"""How long the read rests after the hub answered that the starts do not exist (the switch is off)."""
START_ID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-7[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}")
"""A start's ID, a UUIDv7 (the area refuses another one before it asks the hub)."""
OUTCOMES = frozenset({"taken", "refused"})
WAITING = ("head_not_synced",)
"""What a start of ADR-4463 waits for: the controller's poll does not follow the head, and is not made to for the start
(KONZEPT E-93)."""
REASONS = frozenset(
    {
        "unknown_check",
        "other_workgroup",
        "not_from_session",
        "pull_request_left",
        "repository_not_served",
        *WAITING,
    }
)
"""What the controller refuses a start with; the head and the open pull request the hub judges itself, but a closure the
controller saw ends an admin's start past the review rule for good (`pull_request_left`). `repository_not_served` and
`WAITING` end nothing: the start stays `open`, for a controller that serves the repository or until the poll brought
what is missing."""
STARTS_MAX = 20
"""The most starts one answer of `starts` relays in its six lists (the hub's
`agent_hub.cistart.store.DEVICE_SHOWN`). The answer is one line of the runner's socket, at most
`agent_runner.ci.link.LINE_MAX` (65536) bytes: each start relayed is at most
36 (the ID) + `REPO_MAX` 140 + 10 (the number) + 64 (a SHA-256 head) + `NAMES_MAX` 20 * (`NAME_MAX` 40 + 3 for the
quotes and the comma) = 1110 bytes of values, 36 more for the workgroup of a start that names it, 34 for the time and
the age of one past the review rule, plus about 110 bytes of keys and punctuation, so 20 starts are at most 26000 bytes
and the
envelope
(`{"starts":[...],"id":...,"ok":true}`) adds less than 100 - well within the line. A start that does not fit these
bounds is dropped (`_start`), and starts beyond `STARTS_MAX` wait for a later read."""
REPO_MAX = 140
"""`owner/name`: an owner of at most 39 and a name of at most 100 characters (the hub's `ci_start.repo` `CHECK`)."""
NAMES_MAX = 20
NAME = re.compile(r"[a-z0-9][a-z0-9_-]{0,39}")
"""A check name as the comment command reads it (`agent_runner.ci.github.COMMAND`), at most `NAME_MAX` long."""
NAME_MAX = 40
SHA = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")
CREATED_AT = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}\.[0-9]{3}Z")
"""The time the hub took a start, as its API writes every time."""
AGE_MAX = 10**9
"""An age in milliseconds the relay takes at most, far above the hour the hub keeps a start open: ten characters of the
line (`STARTS_MAX`)."""


class Hub(Protocol):
    async def request(self, method: str, target: str, body: object | None = None) -> dict[str, object]: ...


def _start(item: object, *, automatic: bool = False) -> dict[str, Any] | None:
    """One start of the hub's answer as the controller reads it, None when it does not fit (`STARTS_MAX`); an
    `automatic` one of the hub names no checks and is marked so."""
    if not isinstance(item, Mapping):
        return None
    ident, repo, number, sha, checks = (item.get(name) for name in ("id", "repo", "number", "head_sha", "checks"))
    if automatic:
        checks = []
    fits = (
        isinstance(ident, str)
        and START_ID.fullmatch(ident) is not None
        and isinstance(repo, str)
        and 3 <= len(repo) <= REPO_MAX
        and repo.count("/") == 1
        and repo.isascii()
        and isinstance(sha, str)
        and SHA.fullmatch(sha) is not None
        and isinstance(number, int)
        and not isinstance(number, bool)
        and 1 <= number <= 2_147_483_647
        and isinstance(checks, list)
        and len(checks) <= NAMES_MAX
        and all(isinstance(name, str) and NAME.fullmatch(name) is not None for name in checks)
    )
    if not fits:
        return None
    start: dict[str, Any] = {"id": ident, "repo": str(repo).lower(), "number": number, "head_sha": sha}
    return start if automatic else {**start, "checks": list(checks or [])}


def _scoped(item: object) -> dict[str, Any] | None:
    """One start of the hub's answer that names its workgroup, None when it does not fit."""
    start = _start(item)
    wg = item.get("wg_id") if isinstance(item, Mapping) else None
    if start is None or not isinstance(wg, str) or START_ID.fullmatch(wg) is None:
        return None
    return {**start, "wg_id": wg}


def _of_wg(found: object) -> list[dict[str, Any]]:
    """The starts of one list whose entries name their workgroup that fit (`_scoped`); none for an answer without the
    list."""
    items = found if isinstance(found, list) else []
    return [start for start in (_scoped(item) for item in items) if start is not None]


def _past(found: object) -> list[dict[str, Any]]:
    """The starts of the list `past_review` that fit (`_scoped`), each with its age when the hub answered (`age_ms`,
    None from a hub that does not know one): the controller compares it with when the pull request last left its head
    (`Controller._stands`). `created_at`, the time the hub took the start, is for a controller from before the age; none
    for an answer without the list."""
    kept: list[dict[str, Any]] = []
    for item in found if isinstance(found, list) else []:
        start = _scoped(item)
        if start is not None:
            created, age = item.get("created_at"), item.get("age_ms")
            fits = isinstance(created, str) and CREATED_AT.fullmatch(created) is not None
            aged = isinstance(age, int) and not isinstance(age, bool) and 0 <= age <= AGE_MAX
            kept.append({**start, "created_at": created if fits else None, "age_ms": age if aged else None})
    return kept


def _reruns(found: object) -> list[dict[str, Any]]:
    """The reruns of one list of the hub's answer that fit (`_scoped`) and name their checks; none for an answer
    without the list."""
    return [start for start in _of_wg(found) if start["checks"]]


def _polled(found: object) -> list[dict[str, Any]]:
    """The starts of the list `poll_only` that fit (`_scoped`), each with whether it is a rerun, which names its checks,
    whether an admin gave it without a grant, and whether its pull request is outside the core repositories (None from a
    hub that does not say so: then the controller compares the workgroup); none for an answer without the list."""
    kept: list[dict[str, Any]] = []
    for item in found if isinstance(found, list) else []:
        start = _scoped(item)
        if start is not None and (start["checks"] or item.get("rerun") is not True):
            outside = item.get("outside")
            marks = {"rerun": item.get("rerun") is True, "by_admin": item.get("by_admin") is True}
            kept.append({**start, **marks, "outside": outside if isinstance(outside, bool) else None})
    return kept


def _starts(found: object, *, automatic: bool = False) -> list[dict[str, Any]]:
    """The starts of one list of the hub's answer that fit (`_start`); none for an answer without the list."""
    items = found if isinstance(found, list) else []
    return [start for start in (_start(item, automatic=automatic) for item in items) if start is not None]


@dataclass
class HubStarts:
    """The hub's starts of the device's workgroups (module docstring)."""

    hub: Hub
    log: Callable[[str], None]
    clock: Callable[[], float] = time.monotonic
    off_until: float = field(default=0.0)
    on: bool = field(default=False)
    """Whether the hub's last answer offered the starts (its switch `ci_start_action` on); False after `404 not_found`
    and while the read rests. The area relays it as `action`, from which the controller ends the comment command."""
    automatic: list[dict[str, Any]] | None = field(default_factory=list)
    """The hub's own open starts of the last `open` (module docstring), which the area relays as `automatic`; None from
    a hub from before that list, whose own starts stand among the members' (`Controller._intend`)."""
    reruns: list[dict[str, Any]] = field(default_factory=list)
    """The members' open reruns of the last `open` (module docstring), which the area relays as `reruns`."""
    session_reruns: list[dict[str, Any]] = field(default_factory=list)
    """The sessions' open reruns of the last `open` (module docstring), which the area relays as `session_reruns`."""
    past_review: list[dict[str, Any]] = field(default_factory=list)
    """The admins' open starts past the review rule of the last `open` (module docstring), relayed as `past_review`."""
    poll_only: list[dict[str, Any]] = field(default_factory=list)
    """The other open starts of ADR-4463 of the last `open` (module docstring), relayed as `poll_only`."""

    async def open(self, *, fresh: bool = False) -> list[dict[str, Any]]:
        """The open starts, the members' and the hub's own, in `automatic` the hub's own alone and in `reruns` the
        members' reruns (module docstring);
        none while the hub has the switch off. `fresh` asks the hub also while the read rests: the controller asks so
        once before it accepts a comment command (`Controller._orders`), so a command right after the activation never
        starts checks beside the action."""
        self.automatic, self.reruns, self.session_reruns, self.past_review, self.poll_only = [], [], [], [], []
        if not fresh and self.clock() < self.off_until:
            return []
        try:
            answer = await self.hub.request("GET", TARGET)
        except HubRefusal as refused:
            if refused.code == "not_found":
                self.off_until = self.clock() + OFF_S
                self.on = False
                return []
            self.log(f"runner.ci starts_failed code={refused.code}")
            raise LinkRefused("hub_unavailable") from None
        except HubTransportError as failed:
            self.log(f"runner.ci starts_failed {failed.describe()}")
            raise LinkRefused("hub_unavailable") from None
        self.off_until = 0.0
        self.on = True
        starts = _starts(answer.get("starts"))[:STARTS_MAX]
        own = answer.get("automatic")
        self.automatic = _starts(own, automatic=True)[: STARTS_MAX - len(starts)] if isinstance(own, list) else None
        left = STARTS_MAX - len(starts) - len(self.automatic or [])
        self.reruns = _reruns(answer.get("reruns"))[:left]
        self.session_reruns = _reruns(answer.get("session_reruns"))[: left - len(self.reruns)]
        left -= len(self.reruns) + len(self.session_reruns)
        self.past_review = _past(answer.get("past_review"))[:left]
        self.poll_only = _polled(answer.get("poll_only"))[: left - len(self.past_review)]
        return starts

    async def relayed(self, body: Mapping[str, Any]) -> dict[str, Any]:
        """The answer of the op `starts` (`Area.hub_starts`): every list of `open`, and as `action` whether the hub
        offers the starts. `fresh` true asks the hub also while the read rests."""
        found = await self.open(fresh=body.get("fresh") is True)
        lists = {"starts": found, "automatic": self.automatic, "reruns": self.reruns}
        apart = {"session_reruns": self.session_reruns, "past_review": self.past_review}
        return {**lists, **apart, "poll_only": self.poll_only, "action": self.on}

    async def end(self, start_id: str, outcome: str, reason: str | None) -> tuple[str, bool | None]:
        """End one start at the hub (module docstring): its state after the end, and whether the hub ordered it
        itself."""
        try:
            body = {"outcome": outcome, "reason": reason}
            answer = await self.hub.request("POST", f"/v1/device/ci-starts/{start_id}", body)
        except HubRefusal as refused:
            if refused.code in ("conflict", "not_found"):
                self.log(f"runner.ci start_end_refused start_id={start_id} code={refused.code}")
                raise LinkRefused("ended" if refused.code == "conflict" else "not_found") from None
            self.log(f"runner.ci start_end_failed start_id={start_id} code={refused.code}")
            # a hub from before a reason refuses the body: the controller then gives the reason it knows
            known = "request_invalid" if refused.code == "request_invalid" else "hub_unavailable"
            raise LinkRefused(known) from None
        except HubTransportError as failed:
            self.log(f"runner.ci start_end_failed start_id={start_id} {failed.describe()}")
            raise LinkRefused("hub_unavailable") from None
        state, automatic = answer.get("state"), answer.get("automatic")
        return state if isinstance(state, str) else outcome, automatic if isinstance(automatic, bool) else None
