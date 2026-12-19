"""The states of a central image build and their transitions (ADR-538 section 4c points 2 and 3, step P4, question Q3).

A **build** is one head of one build rule. The hub keeps it in `hub.central_build` (`agent_hub.centralbuilds.store`),
one row per state, appended and never changed or deleted (E-66); this module decides the next row from the newest one
and what happened, without a database, so every rule of the section is one function here:

- `on_head` - the poll read the head of the rule's branch: a new head becomes a build `waiting`; a newer head replaces
  a waiting one that did not start (`superseded`); a running build is never cancelled for a newer head, the newer one
  is built after it ended. A head whose build ended `published`, `retagged`, `unchanged`, `failed` or `error` is not
  built again until the branch has a new head - unless the rule was signed again since (a higher version: the operator
  has the hub judge the current head again), the build ended `superseded` (the executor saw another head, so the
  current head is judged at the next poll) or ended `error` with `executor_lost` (judged again with another executor)
  or with `refused` (the fourth placement was refused before a VM existed, each earlier one refused or lost, so the
  last placement ran nothing: the head waits for a device again, ADR-1774 section 1.4).
- `start` - a waiting build goes to the executor's step `judge` once an executor serves it and no build of another
  rule of the same image runs on the same head (two rules whose branches stand on one commit build it once: the second
  waits and is judged once the first ended).
- `on_step` - the executor reported a step: `judge` ends `unchanged` or `retagged`, or goes on to `fetch`; `fetch`
  goes on to `placing`; `publish` takes the image archive (`received`, then `publish`) and ends `published` or
  `failed`; `published` of an external rule keeps the signed digest and the revision tag the executor names.
  `head_moved` ends any step `superseded`; `unreachable` (a GitHub or registry call that did not answer) keeps the
  step with that reason and orders nothing new; `error` ends it with the executor's reason.
- `retry` - the job's next pass orders a step reported `unreachable` again (its next attempt), at most `MAX_RETRIES`
  times per head; the report after the last one ends the build `error` with `unreachable`.
- `place` - a build `placing` is placed on a runner device (`building`), at most `MAX_PLACEMENTS` times per build.
- `on_device` - the device reported `built` (with the archive's size and SHA-256: `upload`, the executor takes the
  archive) or `failed` with its reason (`exit`, `timeout`, `oversized`, `error`), which ends the build. `refused` with
  the placement it was ordered (ADR-1774 section 1.4: the device provably refused the build's VM before it existed, so
  nothing ran) gives just that VM to another device: the build is `placing` again with the reason `refused` and keeps
  the refusing device in the row, which every placement of the head leaves out for the hub's refusal hold
  (`agent_hub.centralbuilds.store.refusing`); the fourth placement's refusal ends it `error` with `refused`,
  and the next poll judges the same head again (`on_head`), so the head waits for a device instead of ending. A refusal
  of another placement (late, repeated, of an earlier device) changes nothing.
- `on_device_lost` - the device went offline before it reported `failed` or before the executor confirmed the complete
  upload (`building`, `upload`): the build is `lost` and placed again (`placing`), after the fourth placement it ends
  `error` with the reason `lost`.
- `on_executor_lost` - the build's executor went offline or is no valid central executor any more: every running build
  ends `error` with the reason `executor_lost`.

A report that does not fit the build's state (another step, another device, an ended build) changes nothing (None): the
reporter learns the build's state from its next desired state.
"""

from __future__ import annotations

from dataclasses import dataclass, replace

WAITING, JUDGE, FETCH, PLACING, BUILDING, UPLOAD, PUBLISH = (
    "waiting",
    "judge",
    "fetch",
    "placing",
    "building",
    "upload",
    "publish",
)
SUPERSEDED, PUBLISHED, RETAGGED, UNCHANGED, FAILED, ERROR = (
    "superseded",
    "published",
    "retagged",
    "unchanged",
    "failed",
    "error",
)
STATES = (
    WAITING,
    JUDGE,
    FETCH,
    PLACING,
    BUILDING,
    UPLOAD,
    PUBLISH,
    SUPERSEDED,
    PUBLISHED,
    RETAGGED,
    UNCHANGED,
    FAILED,
    ERROR,
)
ENDED = frozenset({SUPERSEDED, PUBLISHED, RETAGGED, UNCHANGED, FAILED, ERROR})
RUNNING = frozenset({JUDGE, FETCH, PLACING, BUILDING, UPLOAD, PUBLISH})
"""A build in one of these states runs: it is never cancelled for a newer head."""
STEPS = {JUDGE: "judge", FETCH: "fetch", UPLOAD: "publish", PUBLISH: "publish"}
"""The executor's step each state orders (`central.builds[].step`)."""
ON_DEVICE = frozenset({BUILDING, UPLOAD})
"""The states in which the build's device works (`central_builds[]`): it builds, then uploads the image archive."""
MAX_RETRIES = 5
MAX_PLACEMENTS = 4
HEAD_MOVED, UNREACHABLE, LOST, EXECUTOR_LOST = "head_moved", "unreachable", "lost", "executor_lost"
REFUSED = "refused"
"""The device refused the build's VM before it existed (`on_device`): placed again elsewhere, never ended `failed`."""
DEVICE_REASONS = frozenset({"exit", "timeout", "oversized", "error"})
"""Why a device ends a build `failed` (the build's own exit, its time limit, the rule's `max_bytes`, or `error`: the
head's download or the VM failed outside the build's command). `REFUSED` is none of them: it ends nothing."""
NEXT = {
    ("judge", "build"): FETCH,
    ("judge", "unchanged"): UNCHANGED,
    ("judge", "retagged"): RETAGGED,
    ("fetch", "fetched"): PLACING,
    ("publish", "published"): PUBLISHED,
}
"""The executor's outcome of a step and the state it leads to (`on_step`); `received` and `failed` of `publish`,
`head_moved`, `unreachable` and `error` of every step are decided there."""


@dataclass(frozen=True)
class Build:
    """The newest row of a build (`hub.central_build`)."""

    id: str
    rule_id: str
    version: int
    label: str
    image: str
    head: str
    state: str
    reason: str | None = None
    executor: str | None = None
    device: str | None = None
    placements: int = 0
    retries: int = 0
    size: int | None = None
    sha256: str | None = None
    digest: str | None = None
    """The signed manifest digest an external rule's build published (`on_step`), None for every other row."""
    tag: str | None = None
    """The immutable revision tag an external rule's build wrote with `digest`."""

    @property
    def step(self) -> str | None:
        """The executor's step the build orders now, None in every other state."""
        return STEPS.get(self.state)

    @property
    def running(self) -> bool:
        return self.state in RUNNING


@dataclass(frozen=True)
class Rule:
    """What the loop needs of a rule in force: its ID, the version in force, its label and its image."""

    id: str
    version: int
    label: str
    image: str


def ended(build: Build, state: str, reason: str | None = None) -> Build:
    return replace(build, state=state, reason=reason)


def judged_again(last: Build, head: str, rule: Rule) -> bool:
    """The head of an ended build is judged again (module docstring, `on_head`)."""
    return (
        last.head != head
        or last.version < rule.version
        or last.state == SUPERSEDED
        or (last.state == ERROR and last.reason in (EXECUTOR_LOST, REFUSED))
    )


def on_head(rule: Rule, head: str, active: Build | None, last: Build | None, new_id: str) -> list[Build]:
    """The rows the head the poll read makes (module docstring): `active` is the rule's build that did not end, `last`
    the newest ended one; `new_id` the ID of a new build."""
    fresh = Build(new_id, rule.id, rule.version, rule.label, rule.image, head, WAITING)
    if active is not None:
        if active.state == WAITING and (active.head != head or active.version < rule.version):
            return [ended(active, SUPERSEDED), fresh]
        return []
    if last is None or judged_again(last, head, rule):
        return [fresh]
    return []


def start(build: Build, executor: str | None, others: list[Build]) -> Build | None:
    """A waiting build goes to `judge` with `executor` (module docstring); None while it waits."""
    if build.state != WAITING or executor is None:
        return None
    if any(other.running and other.image == build.image and other.head == build.head for other in others):
        return None
    return replace(build, state=JUDGE, executor=executor, reason=None)


def on_step(  # noqa: PLR0911 - one return per outcome
    build: Build,
    step: str,
    outcome: str,
    reason: str | None = None,
    *,
    digest: str | None = None,
    tag: str | None = None,
    external: bool = False,
) -> Build | None:
    """The executor's report of `step` (module docstring); None when it does not fit the build's state. `published` of
    the step `publish` of an external rule (`external`) names the signed digest and the revision tag the executor wrote,
    both, and only it does: a digest of another step or outcome, of a branch rule, or a `published` of an external rule
    without one fits nothing, so the hub lists no digest that was not built, checked and signed."""
    signed = step == "publish" and outcome == PUBLISHED and external
    if build.step != step or (digest is None) != (tag is None) or (digest is not None) != signed:
        return None
    if digest is not None:  # `published` of the step `publish` of an external rule, in `upload` or `publish`
        return replace(build, state=PUBLISHED, reason=None, digest=digest, tag=tag)
    if outcome == HEAD_MOVED:
        return ended(build, SUPERSEDED, HEAD_MOVED)
    if outcome == UNREACHABLE:
        if build.retries >= MAX_RETRIES:  # the sixth: the step was ordered again five times
            return replace(build, state=ERROR, reason=UNREACHABLE)
        return None if build.reason == UNREACHABLE else replace(build, reason=UNREACHABLE)  # `retry` orders it again
    if outcome == "error":
        return ended(build, ERROR, reason)
    if step == "publish" and outcome == "received" and build.state == UPLOAD:
        return replace(build, state=PUBLISH, reason=None)
    if step == "publish" and outcome == "failed":
        return ended(build, FAILED, reason)
    found = NEXT.get((step, outcome))
    return None if found is None else replace(build, state=found, reason=None)


def retry(build: Build) -> Build | None:
    """The job's pass orders a step the executor reported `unreachable` again: its next attempt (module docstring);
    None for every other build. The report alone orders nothing new, so the step repeats only with the hub's poll."""
    if build.step is None or build.reason != UNREACHABLE:
        return None
    return replace(build, retries=build.retries + 1, reason=None)


def place(build: Build, device: str) -> Build | None:
    """A build `placing` is placed on `device` (`building`); None in every other state."""
    if build.state != PLACING:
        return None
    return replace(build, state=BUILDING, device=device, placements=build.placements + 1, reason=None)


def on_device(
    build: Build,
    device: str,
    outcome: str,
    *,
    reason: str | None = None,
    size: int | None = None,
    sha256: str | None = None,
    placement: int | None = None,
) -> Build | None:
    """The device's report (module docstring); None when it does not fit (another device, another state, a refusal of
    another placement)."""
    if build.device != device or build.state != BUILDING:
        return None
    if outcome == "built" and size is not None and sha256 is not None:
        return replace(build, state=UPLOAD, size=size, sha256=sha256, reason=None)
    if outcome == "failed" and reason == REFUSED:
        return on_refused(build, placement)
    if outcome == "failed" and reason in DEVICE_REASONS:
        return ended(build, FAILED, reason)
    return None


def on_refused(build: Build, placement: int | None) -> Build | None:
    """The build's device refused its VM before it existed, for the placement `placement` (module docstring): `placing`
    again with the refusing device kept in the row, or after the fourth placement `error` with `refused`, which the
    next poll judges again (`judged_again`); None for a refusal of another placement or without one."""
    if build.state != BUILDING or placement is None or placement != build.placements:
        return None
    if build.placements >= MAX_PLACEMENTS:
        return ended(build, ERROR, REFUSED)
    return replace(build, state=PLACING, size=None, sha256=None, reason=REFUSED)


def on_device_lost(build: Build) -> Build | None:
    """The build's device went offline while it works on the build (module docstring)."""
    if build.state not in ON_DEVICE:
        return None
    if build.placements >= MAX_PLACEMENTS:
        return ended(build, ERROR, LOST)
    return replace(build, state=PLACING, device=None, size=None, sha256=None, reason=LOST)


def on_executor_lost(build: Build) -> Build | None:
    """The build's executor serves no more (module docstring)."""
    if not build.running:
        return None
    return ended(build, ERROR, EXECUTOR_LOST)
