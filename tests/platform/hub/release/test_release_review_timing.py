"""U-HUB-release (timing, ADR-1821 section 7, ADR-1191): what the GitHub approval of a release adds stays within the
maximum on every single call in the hub's process on a real PostgreSQL: the approval that orders the merge and stores
the sealed review, the repeat of an approval, the page's read with the review's state, the central executor's question
whether it may write, its answer with the outcome, and the merge executor's read of the review a merge request waits
for.

Volume: `ROWS` ended release requests of the scene's workgroup, each with its answered device request and its review,
and the kept requests of the approving person among them. Each kind of call is measured `CALLS` times after `WARM`; the
request, its review and its merge request are reset outside the timer."""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import Any
from uuid import UUID

import psycopg
import pytest

from agent_hub.http import limits
from agent_hub.release import gate, review, text
from tests.platform.hub.autofix.test_autofix_timing import BOUND_SECONDS, Timer, figures, ok
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.contexts.support import NOT_CONTRACT, Checkpoints
from tests.platform.hub.pulls.routes.test_pulls_read_timing import V7
from tests.platform.hub.quiet import quiet
from tests.platform.hub.release.support import NUMBER, enroll, facts, fingerprint_of, forget_gestures, path
from tests.platform.hub.release.test_release_review import KIND, Release
from tests.platform.hub.release.test_release_timing import CALLS, _measure

ROWS = 20_000
VOLUME = f"""
INSERT INTO hub.release_request (id, request_id, org_id, wg_id, number, base, head, tree, target, seq, text,
  proposal_sig, issued, not_after, state, reason, created_by, created_at, updated_at)
SELECT {V7}, encode(sha256(convert_to(n::text, 'UTF8')), 'hex'), %(org)s, %(wg)s, 2000 + n %% 500, repeat('a', 40),
  repeat('b', 40), repeat('c', 40), {V7}, n, 'x', 'y', %(now)s, %(now)s, 'void', 'stale_head', %(user)s,
  %(now)s - n * interval '1 second', %(now)s FROM generate_series(1, %(rows)s) n;
INSERT INTO hub.release_review (release_id, org_id, wg_id, request_id, merge_request_id, person_id, device_id, outcome,
  outcome_at, created_at)
SELECT r.id, r.org_id, r.wg_id, {V7}, {V7}, %(user)s, %(device)s, 'given', r.created_at, r.created_at
  FROM hub.release_request r;
INSERT INTO hub.device_request (id, user_id, device_id, kind, state, envelope, created_at, expires_at, slot)
SELECT v.request_id, v.person_id, v.device_id, 'github.release_review', 'answered', '{{}}', v.created_at,
  v.created_at + interval '15 minutes', v.release_id FROM hub.release_review v
"""
SEEDED = ("hub.release_request", "hub.release_review", "hub.device_request")


@pytest.mark.timing
def test_the_github_approval_of_a_release_stays_below_the_maximum(
    checkpoints: Checkpoints, owner: psycopg.Connection[Any], migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    for kind in limits.PER_MINUTE:
        monkeypatch.setitem(limits.PER_MINUTE, kind, 10_000_000)
    monkeypatch.setattr(gate, "REQUIRED", 1)
    release = Release(checkpoints)
    hub, writer = release.hub, release.writer
    for statement in VOLUME.split(";"):
        owner.execute(
            statement,
            {"org": checkpoints.outbox.desk.org, "wg": str(checkpoints.scene.wg), "user": writer.id}
            | {"device": release.device.id, "now": hub.clock(), "rows": ROWS},
        )
    quiet(migrated_db, *SEEDED)
    key = enroll(checkpoints, writer.id)
    signature = key.approve(release.text)
    release.target.deliver(release.text, fingerprint_of(key), writer.id)
    ident = text.request_id(release.text)
    client = checkpoints.client(release.device)
    current: dict[str, Any] = {}

    def reset() -> None:
        _cleared(owner, ident)
        owner.execute(
            "UPDATE hub.release_request SET state = 'open', merge_request_id = NULL WHERE request_id = %s", (ident,)
        )
        owner.execute(
            "UPDATE hub.merge_request SET state = 'cancelled', ended_at = now(),"
            " idempotency_key = 'old-' || replace(id::text, '-', '') WHERE idempotency_key LIKE 'release-%'"
        )
        current["review"], current["signature"] = release.sealed(), signature

    def order() -> None:
        body = {
            "target": str(release.target.target),
            "seq": release.seq,
            "text": release.text,
            "proposal_sig": release.signed,
            "credential_id": key.credential_id,
            "signature": current["signature"],
            "review": current["review"],
        }
        answered = ok(writer.browser.post(path(checkpoints), json=body, extensions=NOT_CONTRACT))
        assert (answered["state"], answered["github_approval"]["state"]) == ("ordered", "waiting")

    def ordered() -> None:
        """An ordered release whose device fetched the request and sealed its answer, all outside the timer."""
        reset()
        order()
        request = current["review"]["header"]["id"]
        ok(client.get(f"/v1/device/requests/{request}"))
        current["answer"] = {
            "envelope": release.sealer.response(release.device, writer, request, KIND, final=True),
            "outcome": "given",
        }

    def refused() -> None:
        """An ordered release whose merge was refused for want of its review, and the person's new gesture."""
        reset()
        order()
        owner.execute(
            "UPDATE hub.merge_request SET state = 'refused', reason = 'review_not_connected', ended_at = now()"
            " WHERE state = 'queued'"
        )
        current["review"], current["signature"] = release.sealed(), key.approve(release.text)

    def answer() -> None:
        request = current["review"]["header"]["id"]
        ok(client.post(f"/v1/device/requests/{request}/responses", json=current["answer"], extensions=NOT_CONTRACT))

    def fresh() -> None:
        facts(checkpoints)
        ordered()

    timer = Timer(hub.app.middleware_stack)
    monkeypatch.setattr(hub.app, "middleware_stack", timer)
    measured = {
        "POST release-approvals (orders, with the review)": _measure(timer, order, reset),
        "POST release-approvals (orders again after a refused review)": _measure(timer, order, refused),
        "POST release-approvals (the same call again)": _measure(timer, order),
        "POST release-review (lets the write happen)": _measure(timer, _asks(client, current, "write"), fresh),
        "POST release-review (waits)": _measure(timer, _asks(client, current, "wait")),
        "POST device response with the outcome": _measure(timer, answer, ordered),
    }
    params = {"repo": "DFXswiss/agent", "number": NUMBER}
    measured["GET release-approvals (with the review)"] = _measure(
        timer, lambda: ok(writer.browser.get(path(checkpoints), params=params))
    )
    assert release.shown()["state"] == "given"
    [(merge,)] = owner.execute("SELECT id FROM hub.merge_request WHERE state = 'queued'").fetchall()
    measured["executor read of the review"] = _reads(hub, UUID(str(merge)))
    _within(measured)


def _asks(client: Any, current: dict[str, Any], state: str) -> Callable[[], None]:
    """The central executor's question for the present review, answered `state`."""

    def asked() -> None:
        target = f"/v1/device/requests/{current['review']['header']['id']}/release-review"
        assert ok(client.post(target, json={}, extensions=NOT_CONTRACT))["state"] == state

    return asked


def _cleared(owner: psycopg.Connection[Any], ident: str) -> None:
    """The release request `ident` as the device proposed it: no approval, no review."""
    owned = "WHERE release_id IN (SELECT id FROM hub.release_request WHERE request_id = %s)"
    owner.execute(f"DELETE FROM hub.release_review {owned}", (ident,))
    for table in ("release_approval", "release_approval_again"):
        owner.execute(f"ALTER TABLE hub.{table} DISABLE TRIGGER {table}_no_change")
        owner.execute(f"DELETE FROM hub.{table} {owned}", (ident,))
        owner.execute(f"ALTER TABLE hub.{table} ENABLE TRIGGER {table}_no_change")
    forget_gestures(owner)


def _reads(hub: Any, merge: UUID) -> list[float]:
    """The executor's read of the given review of `merge`."""
    reads = []
    with hub.pool.connection() as connection:
        for _ in range(CALLS):
            started = time.perf_counter()
            found = review.of_merge(connection, merge)
            reads.append(time.perf_counter() - started)
            assert found.outcome == "given"
    return reads


def _within(measured: dict[str, list[float]]) -> None:
    for name, durations in measured.items():
        print("ms max/p99/median", name, [round(value, 1) for value in figures(durations)])
    over = {name: [round(v * 1000, 1) for v in found if v >= BOUND_SECONDS] for name, found in measured.items()}
    assert not any(over.values()), {name: found for name, found in over.items() if found}
