"""The review facts of a head from the hub: the one read of every place of the device that waits for Review 1 or
Review 2 (docs/platform/pull-request-records.md, "What follows a record instead of a comment"; hub side
`agent_hub.pulls.device_reviews`, switch `records_decide`).

While the hub's switch `records_decide` is on, the review records decide for the listed coordinated core repositories
and a review comment without a record counts for nothing; while its switch `pull_records_all_repositories` is on as
well, they also decide for a pull request outside the core list the hub keeps a row of (the hub answers `records` true
for it, so this module reads it as for a core repository and the device asks no comment there). The places of the
device that wait for a review - the hold of the full suite (`agent_runner.workvm.full_suite`), the facts of the label
`ci` (`label_ci`) and, in later steps, the merge pre-check, the obligation after a merge, the approval gate and the CI
controller - then take the review facts from the hub here instead of reading the comments. The hub decides; the device
applies its answer (KONZEPT E-76):

- `published()`: the switch as the hub's device state names it (`limits.records_decide`, taken at every fetch of the
  state, `reconcile.state.fetch_state`, as `pull_page.publish`). False - also an older hub that names none -: the
  device reads nothing here and every place decides by the comments exactly as before, whatever the hub's reach. True:
  the place reads the hub. None - a runner that has not read a device state since its start -: the device does not
  know the switch, so the place reads the hub as well and the hub's answer decides; no comment decides while the hub
  may have the switch on, so records and comments never decide side by side, also not at the start of a device.
- `read(context, repo, head, number)`: `GET /v1/device/core-reviews/{owner}/{name}/{head}?number=<n>` (one hub call).
  The answer `records` false (`switch`, `not_core`) is `COMMENTS`: the comments decide for that repository, as before.
  The answer `records` true is `Reviews` with the counted Review 1 and Review 2 of the head (`Run`), each None without
  a record of that head. While the switch is published on or unknown, a device without a hub connection, a hub out of
  reach, any refusal and an answer outside the contract are `Reviews` with `unread` set: no review counts, so the
  place holds and names why (fail closed, visibly) until the hub answers or its device state names the switch off.
  Outside the contract is every answer whose objects do not have exactly the contract's keys and types, whose facts
  contradict each other (`clean` other than "counts and no merge blocker", a Review 1 that does not count, a run
  without a pull request, `review2_follows` true for a head that is not the current one, a time outside its ranges)
  or that answers another head or another pull request than the asked one - read without a number, a pull request whose
  current head is another (`BROKEN`): never `COMMENTS`, never an exception.
- `follows(repo, base)`: whether Review 2 of every such pull request follows the hub's merge (`limits.review2_after`,
  named by the hub from its setting and only while its switch `hub_self_merge` is on; ADR-1153, amendments of
  2026-12-24, 2026-12-26 and 2026-12-27): the approval gate then holds no merge for a missing Review 2, only for one
  with a merge blocker (`approval_gate.record_reasons`). `Reviews.follows` says the same of the read pull request alone,
  as an admin's releases and the setting are at the read: a hub of `limits.api` `FOLLOWS_API` is asked with
  `follows=1` and answers `review2_follows`, and its answer wins over the pairs, which are as old as the last device
  state. A hub of `BASE_API` is also told the base GitHub names (`base=<base>`), and answers true only when it keeps the
  pull request with that base: one retargeted since the hub's last read is never judged by the rule of its old base. An
  older hub is not asked (None), and the pairs alone say it.
- `Reviews.review1_at()`: the time of the clean, counting Review 1 record of the head (`at` of `review1`), '' without
  one; the approval gate gives it the guard for the order of the local CI report to Review 1 while the records decide
  (`approval_gate.read_facts`), in the place of the first defect-free Review 1 comment's time.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any
from urllib.parse import quote

from agent_runner.sync.http import HubClient, HubRefusal, HubTransportError
from agent_runner.sync.runtime import runtime

TARGET = "/v1/device/core-reviews/{owner}/{name}/{head}"
NUMBERED = "?number={number}"
FOLLOWS_API = 16
"""The `limits.api` from which the hub takes the query `follows` (`agent_hub.operations.device_state.API`)."""
BASE_API = 18
"""The `limits.api` from which the hub also takes the query `base` beside `follows` (the same)."""
FOLLOWS_KEY = "review2_follows"
REASONS = frozenset({"switch", "not_core"})
"""The reasons of `records` false (`contracts/api/device-core-reviews.response.json`)."""
COMMENTS_KEYS = frozenset({"records", "reason"})
RECORDS_KEYS = frozenset({"records", "head_sha", "pull", "review1", "review2"})
PULL_KEYS = frozenset({"number", "head_sha"})
RUN_KEYS = frozenset({"at", "defects", "model", "counts", "clean"})
"""The exact keys of each object of the answer (the contract's required keys, `additionalProperties` false)."""
NUMBER_MAX = 2_147_483_647
"""The highest pull request number (`integer` of PostgreSQL, the contract's `maximum`)."""
SHA_RE = re.compile(r"^([0-9a-f]{40}|[0-9a-f]{64})$")
TIME_RE = re.compile(
    r"^[0-9]{4}-(0[1-9]|1[0-2])-(0[1-9]|[12][0-9]|3[01])T([01][0-9]|2[0-3]):[0-5][0-9]:[0-5][0-9]\.[0-9]{3}Z$"
)
"""The contract's `time` (`contracts/common.json`): months, days, hours, minutes and seconds in their ranges."""
MODEL_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/@+-]{0,127}$")
UNREACHABLE = "the hub could not be reached for the review records of the head"
REFUSED = "the hub refused the read of the review records of the head ({code})"
BROKEN = "the hub answered the read of the review records of the head outside its contract"
NO_HUB = "the device has no connection to the hub for the review records of the head"

PUBLISHED: list[bool | None] = [None]
"""The hub's switch `records_decide` as its last device state named it (`publish`); None until the runner read its
first device state since its start: then the place asks the hub (module docstring). An older hub never names it: False,
the comments decide as before."""


AFTER: list[frozenset[tuple[str, str]]] = [frozenset()]
"""The repositories (in lower case) and bases whose Review 2 follows the hub's merge, as the hub's last device state
named them (`limits.review2_after`, only while its switch `hub_self_merge` is on; `publish`); empty before the first
device state and from an older hub."""


ASKS: list[bool] = [False]
"""Whether the hub of the last device state takes the query `follows` (`publish`, `FOLLOWS_API`)."""


NAMES_BASE: list[bool] = [False]
"""Whether the hub of the last device state takes the query `base` (`publish`, `BASE_API`)."""


def _pairs(value: object) -> frozenset[tuple[str, str]]:
    """The pairs of `limits.review2_after` (`contracts/api/device-state.response.json`); an entry outside the contract
    is left out, and anything but a list names none."""
    if not isinstance(value, list):
        return frozenset()
    return frozenset(
        (item["repo"].lower(), item["base"])
        for item in value
        if isinstance(item, Mapping) and isinstance(item.get("repo"), str) and isinstance(item.get("base"), str)
    )


def publish(desired: Mapping[str, Any] | None) -> None:
    """Take the hub's switch from its device state (`limits.records_decide`): true only when the hub names it true; an
    older hub names none, and its absence is off. The pairs whose Review 2 follows the merge come with it
    (`limits.review2_after`, `follows`)."""
    found = None if desired is None else desired.get("limits")
    PUBLISHED[0] = isinstance(found, Mapping) and found.get("records_decide") is True
    AFTER[0] = _pairs(found.get("review2_after")) if isinstance(found, Mapping) else frozenset()
    api = found.get("api") if isinstance(found, Mapping) else None
    ASKS[0] = type(api) is int and api >= FOLLOWS_API
    NAMES_BASE[0] = type(api) is int and api >= BASE_API


def published() -> bool | None:
    """The hub's switch `records_decide` as it was last published (`publish`); None before the first device state."""
    return PUBLISHED[0]


def follows(repo: str, base: str) -> bool:
    """Whether Review 2 of a pull request of `repo` into `base` follows the hub's merge (`AFTER`): the approval gate
    then holds no merge while that Review 2 is missing (`approval_gate.record_reasons`)."""
    return (repo.lower(), base) in AFTER[0]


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
    follows: bool | None = None
    """Whether Review 2 of the read pull request follows the hub's merge (`review2_follows`, module docstring); None
    when the hub was not asked or its answer could not be read."""

    def clean(self, run: int) -> bool:
        """Whether the hub counts a review of run `run` of the head without a merge blocker."""
        found = self.review1 if run == 1 else self.review2
        return self.unread is None and found is not None and found.clean

    def review1_at(self) -> str:
        """The time of the clean, counting Review 1 record of exactly this head (`at` of `review1`, the time the hub
        stored it; the head has at most one), '' without one or while unread. While the records decide it takes the
        place of the first defect-free Review 1 comment's time: a local CI report counts only for a run that started
        after it (`agent_cli.a38_guard.report_review_order_reason`, `approval_gate.read_facts`)."""
        return self.review1.at if self.review1 is not None and self.clean(1) else ""


COMMENTS = Reviews(records=False)
"""The comments decide (the switch off, or no coordinated core repository)."""


def _unread(why: str) -> Reviews:
    return Reviews(records=True, unread=why)


def unread_code(why: str) -> str:
    """The short code of an `unread` reason, as the runner's link to the CI controller names it (`ci.area`):
    `unreachable`, `broken`, `no_hub` or `refused`."""
    codes = {UNREACHABLE: "unreachable", BROKEN: "broken", NO_HUB: "no_hub"}
    return codes.get(why, "refused")


def _exactly(value: object, keys: frozenset[str]) -> Mapping[str, Any] | None:
    """`value` when it is an object with exactly the keys `keys` (the contract's required keys and no other), else
    None."""
    if isinstance(value, Mapping) and set(value) == keys:
        return value
    return None


def _count(value: object, least: int) -> int | None:
    """`value` when it is an integer (not a boolean) from `least` to `NUMBER_MAX`, else None."""
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value if least <= value <= NUMBER_MAX else None


def _run(value: object) -> Run | None:
    """One run of the answer, or None when it is outside the contract or its facts contradict each other: `clean` is
    exactly "counts and has no merge blocker" (`contracts/api/device-core-reviews.response.json`)."""
    found = _exactly(value, RUN_KEYS)
    if found is None:
        return None
    at, defects, model = found["at"], _count(found["defects"], 0), found["model"]
    counts, clean = found["counts"], found["clean"]
    if not isinstance(at, str) or not TIME_RE.fullmatch(at) or defects is None:
        return None
    if model is not None and (not isinstance(model, str) or not MODEL_RE.fullmatch(model)):
        return None
    if type(counts) is not bool or type(clean) is not bool or clean != (counts and defects == 0):
        return None
    return Run(at=at, defects=defects, model=model, counts=counts, clean=clean)


def _runs(answer: Mapping[str, Any]) -> tuple[Run | None, Run | None] | None:
    """`review1` and `review2` of the answer (each None without a record), or None when one is outside the contract or
    a Review 1 does not count (the hub always counts Review 1)."""
    found: list[Run | None] = []
    for key in ("review1", "review2"):
        value = answer[key]
        run = None if value is None else _run(value)
        if value is not None and run is None:
            return None
        found.append(run)
    first, second = found
    return None if first is not None and not first.counts else (first, second)


def _pull(value: object, head: str, number: int | None) -> tuple[int, str] | None:
    """The number and the current head of the answer's pull request, or None when it is outside the contract or
    answers another request: another pull request than the asked `number`, or - asked without a number, for the pull
    request whose current head `head` is - a pull request whose current head is another one."""
    found = _exactly(value, PULL_KEYS)
    if found is None:
        return None
    named, current = _count(found["number"], 1), found["head_sha"]
    if named is None or not isinstance(current, str) or SHA_RE.fullmatch(current) is None:
        return None
    asked = current == head if number is None else named == number
    return (named, current) if asked else None


def _parsed(answer: object, head: str, number: int | None, *, asked: bool = False) -> Reviews | None:
    """The answer to the read of `head` (of the pull request `number`, when asked) as `Reviews`, or None when it is
    outside the contract, contradicts itself or answers another request: every key and type checked, no exception.
    `asked`: the read asked for `review2_follows`, so the answer must hold it."""
    if isinstance(answer, Mapping) and answer.get("records") is False:
        found = _exactly(answer, COMMENTS_KEYS)
        reason = None if found is None else found["reason"]
        return COMMENTS if isinstance(reason, str) and reason in REASONS else None
    records = _exactly(answer, RECORDS_KEYS | {FOLLOWS_KEY} if asked else RECORDS_KEYS)
    if records is None or records["records"] is not True or records["head_sha"] != head:
        return None
    runs, after = _runs(records), records[FOLLOWS_KEY] if asked else None
    if runs is None or (asked and type(after) is not bool):
        return None
    if records["pull"] is None:  # the hub keeps no such pull request: it counts no review (a run would contradict it)
        return Reviews(records=True, head=head, follows=after) if runs == (None, None) and not after else None
    pull = _pull(records["pull"], head, number)
    if pull is None or (after and pull[1] != head):  # the hub says it only of the current head
        return None
    return Reviews(True, head, *pull, review1=runs[0], review2=runs[1], follows=after)


def _query(number: int | None, base: str | None, *, asks: bool) -> str:
    """The query of the read: the pull request, whether its Review 2 follows its merge, and the base it is judged for
    where the hub takes one (module docstring)."""
    if number is None:
        return ""
    query = NUMBERED.format(number=number)
    if asks:
        query += "&follows=1"
        if base is not None and NAMES_BASE[0]:
            query += f"&base={quote(base, safe='')}"
    return query


async def read(
    context: Any,
    repo: str,
    head: str,
    number: int | None = None,
    base: str | None = None,
    *,
    client: HubClient | None = None,
) -> Reviews:
    """The hub's review facts of `head` of the pull request `number` of `repo` (without `number`: the pull request
    whose current head it is), as the module docstring says; never raises. `base`: the base GitHub names for the pull
    request, for a place that asks whether Review 2 follows its merge. A device that is not enrolled has no hub that
    could have the switch on for it: before its first device state the comments decide there. `client`: the hub client
    of a reader with an event loop of its own (`ci.beside`); without it the runner's."""
    switch = published()
    if switch is False:
        return COMMENTS
    if client is None:
        sync = runtime(context)
        client = None if sync is None else sync.client
    owner, _, name = repo.partition("/")
    if client is None:
        return COMMENTS if switch is None else _unread(NO_HUB)
    if not owner or not name or not SHA_RE.fullmatch(head) or (number is not None and _count(number, 1) is None):
        return _unread(BROKEN)
    asks = ASKS[0] and number is not None
    target = TARGET.format(owner=quote(owner), name=quote(name), head=head) + _query(number, base, asks=asks)
    try:
        answer = await client.request("GET", target)
    except HubTransportError:
        return _unread(UNREACHABLE)
    except HubRefusal as refused:
        return _unread(REFUSED.format(code=refused.code))
    found = _parsed(answer, head, number, asked=asks)
    return _unread(BROKEN) if found is None else found
