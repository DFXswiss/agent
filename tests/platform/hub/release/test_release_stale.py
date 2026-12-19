"""U-HUB-release (ADR-1821 section 6): the hub voids a collecting release request in the background as soon as it
observes that its facts moved - another head of `staging`, another commit of `main`, another merge tree, a closed pull
request - or that it expired (`release.stale.sweep`, run by the job `release.facts`).

The void is persisted with its reason, recorded once as `pr.release_approval {event: void}` of the hub without
touching earlier audit rows, shown by `GET .../release-approvals` without any further submission, and terminal: the
request never collects again, also when the branch returns to the old value, and a further approval of its text is
refused without a second count. A missing observation (no merge computed) voids nothing.

Red on the old state: the request stayed `open` with one approval until somebody submitted another approval."""

from __future__ import annotations

from typing import Any

import pytest

from agent_hub.release import approvals, jobs, stale
from tests.platform.hub.contexts.support import Checkpoints, error
from tests.platform.hub.merging.support import grant
from tests.platform.hub.release.support import (
    BASE,
    HEAD,
    NUMBER,
    TREE,
    Authenticator,
    Device,
    approve,
    configure_mailbox,
    enroll,
    facts,
    path,
    release_pull,
    release_text,
    scene_release,
)
from tests.platform.hub.tasks.support import audit_rows

OTHER = "1" * 40


def _collecting(checkpoints: Checkpoints, *, hours: int = 12) -> tuple[Any, Device, Authenticator, str]:
    """A request with one counting approval: open, 1 of 2."""
    scene_release(checkpoints)
    writer = checkpoints.scene.writer
    status, made = grant(checkpoints, writer.id, base="main", release=True)
    assert status == 200, made
    _desk, device = configure_mailbox(checkpoints)
    first = enroll(checkpoints, writer.id)
    release = release_text(checkpoints.outbox.hub.clock(), hours=hours)
    status, one = approve(checkpoints, writer, device, first, release)
    assert status == 200, one
    assert (one["count"], one["state"]) == (1, "open")
    return writer, device, first, release


def _listed(checkpoints: Checkpoints) -> list[dict[str, Any]]:
    status, body = error(
        checkpoints.scene.reader.browser.get(path(checkpoints), params={"repo": "DFXswiss/agent", "number": NUMBER})
    )
    assert status == 200, body
    return list(body["requests"])


def _sweep(checkpoints: Checkpoints) -> list[Any]:
    hub = checkpoints.outbox.hub
    return stale.sweep(hub.pool, hub.clock)


def _new_head(checkpoints: Checkpoints) -> None:
    """A new head of `staging`: the reader's row and the kept facts both observe it."""
    release_pull(checkpoints, head=OTHER)
    facts(checkpoints, head=OTHER)


def _events(checkpoints: Checkpoints) -> list[tuple[str, str, Any]]:
    rows = audit_rows(checkpoints.outbox.desk, approvals.AUDIT)
    return [(row[3]["event"], row[3]["state"], row[3]["reason"]) for row in rows]


@pytest.mark.parametrize(
    ("move", "reason"),
    [
        pytest.param(_new_head, "stale_head", id="head"),
        pytest.param(lambda c: facts(c, main=OTHER), "stale_base", id="base"),
        pytest.param(lambda c: facts(c, tree=OTHER), "stale_tree", id="tree"),
        pytest.param(lambda c: facts(c, parents=(OTHER, HEAD)), "stale_tree", id="parents"),
        pytest.param(lambda c: release_pull(c, state="closed"), "not_open", id="closed"),
    ],
)
def test_an_observed_change_voids_the_collecting_request(checkpoints: Checkpoints, move: Any, reason: str) -> None:
    _collecting(checkpoints)
    before = audit_rows(checkpoints.outbox.desk, approvals.AUDIT)
    move(checkpoints)
    assert len(_sweep(checkpoints)) == 1
    [shown] = _listed(checkpoints)
    assert (shown["state"], shown["reason"], shown["count"], len(shown["approvals"])) == ("void", reason, 1, 1)
    after = audit_rows(checkpoints.outbox.desk, approvals.AUDIT)
    assert after[: len(before)] == before  # earlier rows untouched
    [void] = after[len(before) :]
    assert void[3] == {"event": "void", "pull": NUMBER, "state": "void", "reason": reason, "count": 1}
    # recorded once: a second pass finds nothing open
    assert _sweep(checkpoints) == []
    assert len(audit_rows(checkpoints.outbox.desk, approvals.AUDIT)) == len(after)


def test_the_expiry_voids_the_collecting_request(checkpoints: Checkpoints) -> None:
    _collecting(checkpoints, hours=1)
    assert _sweep(checkpoints) == []  # still valid
    checkpoints.outbox.hub.clock.advance(3600)
    assert len(_sweep(checkpoints)) == 1
    [shown] = _listed(checkpoints)
    assert (shown["state"], shown["reason"]) == ("void", "expired")


def test_a_void_request_never_collects_again_also_when_the_value_returns(checkpoints: Checkpoints) -> None:
    writer, device, _first, release = _collecting(checkpoints)
    release_pull(checkpoints, head=OTHER)
    facts(checkpoints, head=OTHER)
    assert len(_sweep(checkpoints)) == 1
    # the branch returns to the old head, base and tree
    release_pull(checkpoints, head=HEAD)
    facts(checkpoints, head=HEAD, main=BASE, tree=TREE)
    assert _sweep(checkpoints) == []
    [shown] = _listed(checkpoints)
    assert (shown["state"], shown["reason"]) == ("void", "stale_head")
    # a second key on the old text is refused and counts nothing
    second = enroll(checkpoints, writer.id)
    status, refused = approve(checkpoints, writer, device, second, release)
    assert (status, refused["error"], refused["detail"]["reason"]) == (409, "conflict", "request_void")
    stored = checkpoints.outbox.desk.rows("SELECT count(*) FROM hub.release_approval")
    assert stored == [(1,)]
    assert checkpoints.outbox.desk.rows("SELECT count(*) FROM hub.merge_request") == [(0,)]
    # the device's next proposal is a new text with a new nonce: a new request, the old one stays void
    fresh = release_text(checkpoints.outbox.hub.clock())
    status, made = approve(checkpoints, writer, device, second, fresh)
    assert status == 200, made
    assert (made["state"], made["count"]) == ("open", 1)
    states = [(item["state"], item["reason"]) for item in _listed(checkpoints)]
    assert states == [("open", None), ("void", "stale_head")]


def test_a_missing_observation_voids_nothing(checkpoints: Checkpoints) -> None:
    _collecting(checkpoints)
    facts(checkpoints, parents=None)  # GitHub computes no merge right now
    assert _sweep(checkpoints) == []
    [shown] = _listed(checkpoints)
    assert shown["state"] == "open"


def test_the_job_runs_the_sweep_also_without_a_token_provider(checkpoints: Checkpoints) -> None:
    _collecting(checkpoints, hours=1)
    checkpoints.outbox.hub.clock.advance(3600)
    context = checkpoints.outbox.hub.app.state.hub
    assert jobs.collect(context) == 0  # no provider in the test hub: nothing read
    [shown] = _listed(checkpoints)
    assert (shown["state"], shown["reason"]) == ("void", "expired")
    assert _events(checkpoints)[-1] == ("void", "void", "expired")


def test_the_executor_still_refuses_a_request_the_sweep_has_not_seen(checkpoints: Checkpoints) -> None:
    """Defence in depth: the approval route voids and refuses a moved request itself, before any sweep."""
    writer, device, _first, release = _collecting(checkpoints)
    facts(checkpoints, main=OTHER)
    second = enroll(checkpoints, writer.id)
    status, refused = approve(checkpoints, writer, device, second, release)
    assert (status, refused["detail"]["reason"]) == (409, "stale_base")
    [shown] = _listed(checkpoints)
    assert (shown["state"], shown["reason"]) == ("void", "stale_base")
    assert checkpoints.outbox.desk.rows("SELECT count(*) FROM hub.release_approval") == [(1,)]
    assert _sweep(checkpoints) == []
    assert [event for event, _state, _reason in _events(checkpoints)] == ["approved", "void"]


def test_the_sweep_skips_requests_of_another_state(checkpoints: Checkpoints) -> None:
    """Only `open` rows change: an ordered or void request keeps its state whatever the facts say."""
    writer, device, _first, release = _collecting(checkpoints)
    second = enroll(checkpoints, writer.id)
    status, two = approve(checkpoints, writer, device, second, release)
    assert (status, two["state"]) == (200, "ordered")
    facts(checkpoints, head=OTHER)
    assert _sweep(checkpoints) == []
    [shown] = _listed(checkpoints)
    assert shown["state"] == "ordered"
