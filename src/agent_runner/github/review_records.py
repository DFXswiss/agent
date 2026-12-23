"""The review facts of a head from the hub: the one read of every place of the device that waits for Review 1 or
Review 2 (docs/platform/pull-request-records.md, "What follows a record instead of a comment"; hub side
`agent_hub.pulls.device_reviews`, switch `records_decide`).

While the hub's switch `records_decide` is on, the review records decide for the listed coordinated core repositories
and a review comment without a record counts for nothing. The places of the device that wait for a review - the hold of
the full suite (`agent_runner.workvm.full_suite`), the facts of the label `ci` (`label_ci`) and, in later steps, the
merge pre-check, the obligation after a merge, the approval gate and the CI controller - then take the review facts
from the hub here instead of reading the comments. The hub decides; the device applies its answer (KONZEPT E-76):

- `published()`: the switch as the hub's device state names it (`limits.records_decide`, taken at every fetch of the
  state, `reconcile.state.fetch_state`, as `pull_page.publish`). False - also an older hub that names none, and a
  runner that has not read its first device state since its start -: the device reads nothing here and every place
  decides by the comments exactly as before, whatever the hub's reach. True: the place reads the hub.
- `read(context, repo, head, number)`: `GET /v1/device/core-reviews/{owner}/{name}/{head}?number=<n>` (one hub call).
  The answer `records` false (`switch`, `not_core`) is `COMMENTS`: the comments decide for that repository, as before.
  The answer `records` true is `Reviews` with the counted Review 1 and Review 2 of the head (`Run`), each None without
  a record of that head. While the switch is published on, a device without a hub connection, a hub out of reach, any
  refusal (a hub that publishes the switch has the route) and an answer outside the contract are `Reviews` with
  `unread` set: the records decide and no review counts, so the place holds and names why (fail closed, visibly).
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any
from urllib.parse import quote

from agent_runner.sync.http import HubRefusal, HubTransportError
from agent_runner.sync.runtime import runtime

TARGET = "/v1/device/core-reviews/{owner}/{name}/{head}"
NUMBERED = "?number={number}"
REASONS = frozenset({"switch", "not_core"})
"""The reasons of `records` false (`contracts/api/device-core-reviews.response.json`)."""
SHA_RE = re.compile(r"^([0-9a-f]{40}|[0-9a-f]{64})$")
TIME_RE = re.compile(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}\.[0-9]{3}Z$")
MODEL_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/@+-]{0,127}$")
UNREACHABLE = "the hub could not be reached for the review records of the head"
REFUSED = "the hub refused the read of the review records of the head ({code})"
BROKEN = "the hub answered the read of the review records of the head outside its contract"
NO_HUB = "the device has no connection to the hub for the review records of the head"

PUBLISHED = [False]
"""The hub's switch `records_decide` as its last device state named it (`publish`); False until a device state named it
true - a device that does not know the state, as an older hub that never names it, decides by the comments as before."""


def publish(desired: Mapping[str, Any] | None) -> None:
    """Take the hub's switch from its device state (`limits.records_decide`): true only when the hub names it true; an
    older hub names none, and its absence is off."""
    found = None if desired is None else desired.get("limits")
    PUBLISHED[0] = isinstance(found, Mapping) and found.get("records_decide") is True


def published() -> bool:
    """The hub's switch `records_decide` as it was last published (`publish`)."""
    return PUBLISHED[0]


@dataclass(frozen=True)
class Run:
    """One review of the head as the hub counts it from its record."""

    at: str
    defects: int
    model: str | None
    counts: bool
    clean: bool


@dataclass(frozen=True)
class Reviews:
    """The hub's answer for one head (module docstring)."""

    records: bool
    """True: the review records decide for the repository; False: the comments decide, as before."""
    head: str | None = None
    pull: int | None = None
    """The pull request the hub answered for; None when it keeps none (the head names no single pull request)."""
    current: str | None = None
    """The current head of that pull request."""
    review1: Run | None = None
    review2: Run | None = None
    unread: str | None = None
    """Why the hub's answer could not be read while the records may decide: nothing counts, the place holds."""

    def clean(self, run: int) -> bool:
        """Whether the hub counts a review of run `run` of the head without a merge blocker."""
        found = self.review1 if run == 1 else self.review2
        return self.unread is None and found is not None and found.clean


COMMENTS = Reviews(records=False)
"""The comments decide (the switch off, or no coordinated core repository)."""


def _unread(why: str) -> Reviews:
    return Reviews(records=True, unread=why)


def _run(value: object) -> Run | None:
    """One run of the answer, or None when it is outside the contract."""
    if not isinstance(value, Mapping):
        return None
    at, defects, model = value.get("at"), value.get("defects"), value.get("model")
    counts, clean = value.get("counts"), value.get("clean")
    if not isinstance(at, str) or not TIME_RE.fullmatch(at) or type(defects) is not int or defects < 0:
        return None
    if model is not None and (not isinstance(model, str) or not MODEL_RE.fullmatch(model)):
        return None
    if type(counts) is not bool or type(clean) is not bool:
        return None
    return Run(at=at, defects=defects, model=model, counts=counts, clean=clean)


def _parsed(answer: object, head: str) -> Reviews | None:
    """The answer as `Reviews`, or None when it is outside the contract."""
    if not isinstance(answer, Mapping) or answer.get("records") is False:
        return COMMENTS if isinstance(answer, Mapping) and answer.get("reason") in REASONS else None
    pull = answer.get("pull")
    if answer.get("records") is not True or answer.get("head_sha") != head or not isinstance(pull, Mapping | None):
        return None
    if pull is None:
        return Reviews(records=True, head=head)
    number, current = pull.get("number"), pull.get("head_sha")
    runs = [answer.get("review1"), answer.get("review2")]
    found = [None if value is None else _run(value) for value in runs]
    valid = all(value is None or run is not None for value, run in zip(runs, found, strict=True))
    valid = valid and type(number) is int and number >= 1
    if not valid or not isinstance(current, str) or not SHA_RE.fullmatch(current):
        return None
    return Reviews(records=True, head=head, pull=number, current=current, review1=found[0], review2=found[1])


async def read(context: Any, repo: str, head: str, number: int | None = None) -> Reviews:
    """The hub's review facts of `head` of the pull request `number` of `repo` (without `number`: the pull request
    whose current head it is), as the module docstring says; never raises."""
    if not published():
        return COMMENTS
    sync = runtime(context)
    owner, _, name = repo.partition("/")
    if sync is None:
        return _unread(NO_HUB)
    if not owner or not name or not SHA_RE.fullmatch(head):
        return _unread(BROKEN)
    target = TARGET.format(owner=quote(owner), name=quote(name), head=head)
    if number is not None:
        target += NUMBERED.format(number=number)
    try:
        answer = await sync.client.request("GET", target)
    except HubTransportError:
        return _unread(UNREACHABLE)
    except HubRefusal as refused:
        return _unread(REFUSED.format(code=refused.code))
    found = _parsed(answer, head)
    return _unread(BROKEN) if found is None else found
