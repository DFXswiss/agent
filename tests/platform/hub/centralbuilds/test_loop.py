"""U-HUB-centralbuilds (ADR-538 section 4c points 2 and 3): the states of a central image build
(`agent_hub.centralbuilds.loop`), one rule of the section per test."""

from __future__ import annotations

from dataclasses import replace

import pytest

from agent_hub.centralbuilds import loop

RULE = loop.Rule("01a27e33-0000-7000-8000-0000000000e1", 1, "api-beta", "example-org/api")
HEAD, NEWER = "a" * 40, "b" * 40
EXECUTOR, DEVICE = "01a27e33-0000-7000-8000-0000000000f1", "01a27e33-0000-7000-8000-0000000000f2"


def build(state: str = loop.WAITING, **over: object) -> loop.Build:
    base = loop.Build("01a27e33-0000-7000-8000-0000000000b1", RULE.id, 1, RULE.label, RULE.image, HEAD, state)
    return replace(base, **over)  # type: ignore[arg-type]


def test_a_new_head_becomes_a_waiting_build() -> None:
    [fresh] = loop.on_head(RULE, HEAD, None, None, "new")
    assert (fresh.id, fresh.state, fresh.head, fresh.version, fresh.image) == ("new", loop.WAITING, HEAD, 1, RULE.image)
    assert fresh.step is None
    assert not fresh.running


def test_a_newer_head_replaces_a_waiting_build_but_never_a_running_one() -> None:
    old, fresh = loop.on_head(RULE, NEWER, build(), None, "new")
    assert (old.state, fresh.state, fresh.head) == (loop.SUPERSEDED, loop.WAITING, NEWER)
    assert loop.on_head(RULE, HEAD, build(), None, "new") == []  # the same head waits on
    assert loop.on_head(replace(RULE, version=2), HEAD, build(), None, "new")[0].state == loop.SUPERSEDED
    assert loop.on_head(RULE, NEWER, build(loop.BUILDING), None, "new") == []  # built after it ended


@pytest.mark.parametrize(
    ("last", "again"),
    [
        (build(loop.PUBLISHED), False),
        (build(loop.RETAGGED), False),
        (build(loop.UNCHANGED), False),
        (build(loop.FAILED, reason="exit"), False),
        (build(loop.ERROR, reason="lost"), False),
        (build(loop.SUPERSEDED, reason="head_moved"), True),
        (build(loop.ERROR, reason="executor_lost"), True),
        (build(loop.ERROR, reason="refused"), True),  # every placement refused before a VM existed: nothing ran
        (build(loop.PUBLISHED, head=NEWER), True),  # a new head of the branch
        (build(loop.FAILED, reason="exit", version=0), True),  # the rule was signed again since
    ],
)
def test_an_ended_head_is_judged_again_only_by_the_rules_of_the_section(last: loop.Build, again: bool) -> None:
    assert bool(loop.on_head(RULE, HEAD, None, last, "new")) is again


def test_a_waiting_build_starts_with_an_executor_and_not_beside_a_build_of_the_same_image_and_head() -> None:
    assert loop.start(build(), None, []) is None
    assert loop.start(build(loop.JUDGE), EXECUTOR, []) is None
    other = build(loop.FETCH, id="other", rule_id="other-rule")
    assert loop.start(build(), EXECUTOR, [other]) is None  # one commit of one image is built once
    started = loop.start(build(), EXECUTOR, [replace(other, head=NEWER), replace(other, state=loop.PUBLISHED)])
    assert started is not None
    assert (started.state, started.executor, started.step) == (loop.JUDGE, EXECUTOR, "judge")


@pytest.mark.parametrize(
    ("state", "step", "outcome", "after"),
    [
        (loop.JUDGE, "judge", "build", loop.FETCH),
        (loop.JUDGE, "judge", "unchanged", loop.UNCHANGED),
        (loop.JUDGE, "judge", "retagged", loop.RETAGGED),
        (loop.FETCH, "fetch", "fetched", loop.PLACING),
        (loop.UPLOAD, "publish", "received", loop.PUBLISH),
        (loop.PUBLISH, "publish", "published", loop.PUBLISHED),
        (loop.UPLOAD, "publish", "published", loop.PUBLISHED),
        (loop.PUBLISH, "publish", "failed", loop.FAILED),
        (loop.FETCH, "fetch", "head_moved", loop.SUPERSEDED),
        (loop.PUBLISH, "publish", "error", loop.ERROR),
    ],
)
def test_the_steps_of_the_executor(state: str, step: str, outcome: str, after: str) -> None:
    found = loop.on_step(build(state, executor=EXECUTOR, retries=2), step, outcome, "a_reason")
    assert found is not None
    assert found.state == after
    assert found.retries == 2


def test_a_report_that_does_not_fit_changes_nothing() -> None:
    assert loop.on_step(build(loop.JUDGE), "fetch", "fetched") is None  # another step
    assert loop.on_step(build(loop.JUDGE), "judge", "fetched") is None  # an outcome of another step
    assert loop.on_step(build(loop.PUBLISH), "publish", "received") is None  # received once
    assert loop.on_step(build(loop.PUBLISHED), "publish", "published") is None  # ended


def test_an_unanswered_call_is_ordered_again_at_most_five_times() -> None:
    current = build(loop.JUDGE)
    assert loop.retry(current) is None  # nothing was reported unreachable
    for attempt in range(1, loop.MAX_RETRIES + 1):  # five times ordered again
        found = loop.on_step(current, "judge", "unreachable")
        assert found is not None
        assert (found.state, found.retries, found.reason) == (loop.JUDGE, attempt - 1, loop.UNREACHABLE)
        assert loop.on_step(found, "judge", "unreachable") is None  # the report alone orders nothing new
        again = loop.retry(found)  # the job's next pass
        assert again is not None
        assert (again.state, again.retries, again.reason, again.step) == (loop.JUDGE, attempt, None, "judge")
        current = again
    last = loop.on_step(current, "judge", "unreachable")  # the sixth ends it, the count stays within its CHECK
    assert last is not None
    assert (last.state, last.reason, last.retries) == (loop.ERROR, loop.UNREACHABLE, loop.MAX_RETRIES)


def test_the_placement_and_the_device_reports() -> None:
    assert loop.place(build(), DEVICE) is None
    placed = loop.place(build(loop.PLACING, executor=EXECUTOR), DEVICE)
    assert placed is not None
    assert (placed.state, placed.device, placed.placements, placed.step) == (loop.BUILDING, DEVICE, 1, None)
    assert loop.on_device(placed, "another", "built", size=1, sha256="c" * 64) is None
    assert loop.on_device(placed, DEVICE, "built") is None  # without its size and SHA-256
    assert loop.on_device(placed, DEVICE, "failed", reason="stopped") is None  # no reason of a device
    assert loop.on_device(placed, DEVICE, "started") is None
    built = loop.on_device(placed, DEVICE, "built", size=7, sha256="c" * 64)
    assert built is not None
    assert (built.state, built.size, built.sha256, built.step) == (loop.UPLOAD, 7, "c" * 64, "publish")
    assert loop.on_device(built, DEVICE, "failed", reason="exit") is None  # it built already
    failed = loop.on_device(placed, DEVICE, "failed", reason="timeout")
    assert failed is not None
    assert (failed.state, failed.reason) == (loop.FAILED, "timeout")


def test_a_lost_build_is_placed_again_at_most_four_times() -> None:
    assert loop.on_device_lost(build(loop.JUDGE)) is None
    current = build(loop.UPLOAD, executor=EXECUTOR, device=DEVICE, placements=1, size=7, sha256="c" * 64)
    for placement in range(1, loop.MAX_PLACEMENTS):
        lost = loop.on_device_lost(current)
        assert lost is not None
        assert (lost.state, lost.device, lost.size, lost.reason) == (loop.PLACING, None, None, loop.LOST)
        placed = loop.place(lost, DEVICE)
        assert placed is not None
        assert placed.placements == placement + 1
        current = placed
    ended = loop.on_device_lost(current)
    assert ended is not None
    assert (ended.state, ended.reason) == (loop.ERROR, loop.LOST)


OTHER_DEVICE = "01a27e33-0000-7000-8000-0000000000f3"


def test_a_refused_vm_is_placed_again_on_another_device_at_most_four_times() -> None:
    """ADR-1774 section 1.4: the device refused the VM before it existed, so nothing ran - the build is `placing` again
    with the refusing device kept in its row; after the fourth placement it ends `error`, and the next poll judges the
    same head again, so the head waits for a device instead of ending."""
    current = loop.place(build(loop.PLACING, executor=EXECUTOR), DEVICE)
    assert current is not None
    devices = [DEVICE, OTHER_DEVICE]
    for placement in range(1, loop.MAX_PLACEMENTS):
        refused = loop.on_device(current, devices[0], "failed", reason=loop.REFUSED, placement=placement)
        assert refused is not None
        assert (refused.state, refused.reason, refused.device, refused.placements) == (
            loop.PLACING,
            loop.REFUSED,
            devices[0],  # kept in the row: `store.refusing` leaves it out of the head's placements
            placement,
        )
        assert refused.step is None  # the executor orders nothing new while it is placed again
        devices.reverse()
        placed = loop.place(refused, devices[0])  # A -> B -> A ... (`store.refusing` decides who is eligible)
        assert placed is not None
        assert (placed.state, placed.device, placed.reason) == (loop.BUILDING, devices[0], None)
        current = placed
    last = loop.on_device(current, devices[0], "failed", reason=loop.REFUSED, placement=loop.MAX_PLACEMENTS)
    assert last is not None
    assert (last.state, last.reason) == (loop.ERROR, loop.REFUSED)
    [again] = loop.on_head(RULE, HEAD, None, last, "new")  # nothing ran: the same head waits for a device again
    assert (again.state, again.head, again.placements) == (loop.WAITING, HEAD, 0)


def test_a_refusal_of_another_placement_or_without_one_changes_nothing() -> None:
    """A stale, duplicate or late refusal (a lost answer sent again) never moves the current placement."""
    placed = build(loop.BUILDING, executor=EXECUTOR, device=DEVICE, placements=2)
    for placement in (None, 1, 3):
        assert loop.on_device(placed, DEVICE, "failed", reason=loop.REFUSED, placement=placement) is None
    assert loop.on_device(placed, OTHER_DEVICE, "failed", reason=loop.REFUSED, placement=2) is None  # another device
    refused = loop.on_device(placed, DEVICE, "failed", reason=loop.REFUSED, placement=2)
    assert refused is not None
    assert loop.on_device(refused, DEVICE, "failed", reason=loop.REFUSED, placement=2) is None  # the duplicate
    uploading = build(loop.UPLOAD, executor=EXECUTOR, device=DEVICE, placements=2, size=7, sha256="c" * 64)
    assert loop.on_device(uploading, DEVICE, "failed", reason=loop.REFUSED, placement=2) is None  # it built already


@pytest.mark.parametrize("reason", ["exit", "timeout", "oversized", "error"])
def test_every_other_failure_still_ends_the_build(reason: str) -> None:
    """A real command failure, the limits and every `error` (credit, rights, a lost VM, an ambiguous end) stay final:
    no retry, whatever placement they name."""
    placed = build(loop.BUILDING, executor=EXECUTOR, device=DEVICE, placements=1)
    for placement in (None, 1):
        ended = loop.on_device(placed, DEVICE, "failed", reason=reason, placement=placement)
        assert ended is not None
        assert (ended.state, ended.reason) == (loop.FAILED, reason)
        assert not loop.on_head(RULE, HEAD, None, ended, "new")  # a real failure is never judged again


def test_a_lost_executor_ends_every_running_build() -> None:
    for state in loop.RUNNING:
        ended = loop.on_executor_lost(build(state, executor=EXECUTOR))
        assert ended is not None
        assert (ended.state, ended.reason) == (loop.ERROR, loop.EXECUTOR_LOST)
    assert loop.on_executor_lost(build()) is None
    assert loop.on_executor_lost(build(loop.PUBLISHED)) is None


def test_published_of_an_external_rule_keeps_its_digest_and_tag() -> None:
    """ADR-538 section 4c, amendment of #1632: the digest and the revision tag come only with `published` of the step
    `publish` of an external rule, both, and that `published` always names them; everything else fails closed."""
    digest, tag = "sha256:" + "d" * 64, "0.28.3-a2732768-r1"
    for state in (loop.UPLOAD, loop.PUBLISH):
        build = loop.Build("b", "r", 1, "lnurl", "example-org/lnurl", "a" * 40, state, executor="e")
        done = loop.on_step(build, "publish", "published", digest=digest, tag=tag, external=True)
        assert done is not None
        assert (done.state, done.digest, done.tag) == (loop.PUBLISHED, digest, tag)
        assert loop.on_step(build, "publish", "published", digest=digest, external=True) is None  # no tag
        assert loop.on_step(build, "publish", "published", external=True) is None  # an external image names its digest
        assert loop.on_step(build, "publish", "failed", "x", digest=digest, tag=tag, external=True) is None
        assert loop.on_step(build, "publish", "published", digest=digest, tag=tag) is None  # a branch rule's: none
        plain = loop.on_step(build, "publish", "published")  # a branch rule's image
        assert plain is not None
        assert (plain.digest, plain.tag) == (None, None)
    for state, step in ((loop.JUDGE, "judge"), (loop.FETCH, "fetch")):  # a step that built nothing
        early = loop.Build("b", "r", 1, "lnurl", "example-org/lnurl", "a" * 40, state, executor="e")
        for external in (True, False):
            assert loop.on_step(early, step, "published", digest=digest, tag=tag, external=external) is None
        assert loop.on_step(early, "publish", "published", digest=digest, tag=tag, external=True) is None
