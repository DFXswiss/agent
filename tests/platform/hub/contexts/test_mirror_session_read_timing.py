"""E-87 (ADR-2032 S9b and S9c, ADR-1191): the three reads of a pull request from the hub's mirror
(`agent_hub.ghmirror.sessionread`) answer every single call within the maximum in the hub's process, and every database
statement of them stays within the maximum, on a real PostgreSQL with the stored deliveries, pull requests, comments and
reviews of a large organization.

Measured as `test_core_pull_read_timing` does: `Timer` around the hub app's whole ASGI stack, and every statement from
the hub's own figures under the route's owner. The pull request read has 200 comments and 200 reviews,
each with a text of the size of a review record, so a page is as large as a page gets. A module of its own: its seeding
is heavy. Marked `timing`: it runs only in a measuring run (CONTRIBUTING, "Tests marked `timing`")."""

from __future__ import annotations

import gc

import pytest

from agent_hub.ghmirror import sessionread
from agent_hub.http import limits, timing
from tests.platform.hub.autofix.test_autofix_timing import BOUND_SECONDS, Timer, figures
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.contexts.test_core_pull_task import core_org, fresh_budget, ops
from tests.platform.hub.contexts.test_mirror_session_read import KINDS, Scene, scene
from tests.platform.hub.ghmirror.test_reviews import review
from tests.platform.hub.quiet import quiet

__all__ = ["core_org", "fresh_budget", "ops", "scene"]  # the fixtures of the modules they come from
CALLS, WARM = 40, 5
"""Of each read; a call of a list reads the first page and a call after it the next one."""
RAW, PULLS, PER_PULL, OWN = 100_000, 3_000, 20, 200
"""100,000 stored deliveries before the pull request's own; 3,000 pull requests of the repository with 20 comments and
20 reviews each; 200 comments and 200 reviews of the pull request read."""
TEXT = "A sentence of a review record with its evidence. " * 200
TABLES = (
    "gh_delivery_gap",
    "github_delivery_raw",
    "gh_pull",
    "gh_pull_event",
    "gh_comment",
    "gh_review",
    "gh_review_thread",
)
GAPS = 100_000
"""Deliveries the hub never stored, of the events the reads ask for, all older than the pull request: a
third each of the repository, of another one and of none GitHub's list named."""
VOLUME = f"""
INSERT INTO hub.gh_delivery_gap (hook, delivery_id, event, http_status, reason, delivered_at, listed_at, closed_at,
  closed_by, repository_id)
SELECT 'app:1', 'gap-' || n,
  (ARRAY['pull_request', 'issue_comment', 'pull_request_review', 'workflow_run',
    'check_run', 'status'])[mod(n, 6) + 1],
  0, 'failed', '1960-01-01'::timestamptz + n * interval '1 second', now(), now(), 'expired',
  CASE mod(n / 6, 3) WHEN 0 THEN 7 WHEN 1 THEN 8 END
  FROM generate_series(1, {GAPS}) n;
INSERT INTO hub.github_delivery_raw (seq, delivery_id, hook_id, event, action, owner, repository, headers, body, size,
  digest, received_at)
SELECT 1000000 + n, 'volume-' || n, gen_random_uuid(), 'check_run', 'completed', 'invented-org', 'invented-org/mirror',
  '{{}}', convert_to(repeat(md5(n::text), 32), 'UTF8'), 1024, sha256(n::text::bytea), now()
  FROM generate_series(1, {RAW}) n;
INSERT INTO hub.gh_comment (id, owner, repository_id, number, target, created_at, text_seq, text_digest, fact_digest,
  seq, as_of, written_at, source)
SELECT 1000000 + p * 100 + c, 'invented-org', 7, 1000 + p, 'pull', now(), 1000000 + p, sha256('t'), sha256('f'),
  1000000 + p, now(), now(), 'delivery' FROM generate_series(1, {PULLS}) p, generate_series(1, {PER_PULL}) c;
INSERT INTO hub.gh_review (id, owner, repository_id, number, state, fact_digest, seq, as_of, written_at, source)
SELECT 1000000 + p * 100 + c, 'invented-org', 7, 1000 + p, 'APPROVED', sha256('f'), 1000000 + p, now(), now(),
  'delivery' FROM generate_series(1, {PULLS}) p, generate_series(1, {PER_PULL}) c;
INSERT INTO hub.gh_review_thread (id, owner, repository_id, number, seq, written_at, source)
SELECT 1000000 + p * 100 + c, 'invented-org', 7, 1000 + p, 1000000 + p, now(), 'delivery'
  FROM generate_series(1, {PULLS}) p, generate_series(1, {PER_PULL}) c;
INSERT INTO hub.gh_pull_event (id, pull_id, owner, repository_id, number, action, at, seq, written_at, source)
SELECT gen_random_uuid(), 1000000 + p, 'invented-org', 7, 1000 + p, 'action_' || c, now(), 1000000 + p, now(),
  'delivery' FROM generate_series(1, {PULLS}) p, generate_series(1, {PER_PULL}) c
"""


@pytest.mark.timing
def test_the_reads_of_a_pull_request_and_each_statement_stay_below_the_maximum(
    scene: Scene,
    migrated_db: HubDatabase,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for kind in limits.PER_MINUTE:  # the test measures the routes, not the rate limits of one client
        monkeypatch.setitem(limits.PER_MINUTE, kind, 10_000_000)
    for statement in VOLUME.split(";"):
        scene.write(statement)
    # the volume's deliveries count as projected; the pull request's own come after them
    scene.write("UPDATE hub.gh_position SET seq = %s WHERE name = 'projector'", 1_000_000 + RAW)
    for first in range(0, OWN, 50):
        numbers = range(first + 1, first + 51)
        scene.deliver(*(scene.comment(number, TEXT) for number in numbers))
        reviews = [review(scene.double, "submitted", scene.second, review_id=number) for number in numbers]
        for sent in reviews:
            sent.payload["review"]["body"] = TEXT
        scene.deliver(*reviews)
    scene.reader(comments=OWN)
    quiet(migrated_db, *(f"hub.{table}" for table in TABLES))
    figures_now = timing.Timings()
    monkeypatch.setattr(timing, "TIMINGS", figures_now)
    timer = Timer(scene.ops.hub.app.middleware_stack)
    monkeypatch.setattr(scene.ops.hub.app, "middleware_stack", timer)

    def call(kind: str, after: int | None) -> int | None:
        body = scene.read(kind, after=after)
        assert body["kept"] is True, body
        following: int | None = body.get("next")
        return following

    slowest: dict[str, list[float]] = {}
    for kind in KINDS:
        for _ in range(WARM):
            call(kind, None)
        gc.collect()
        del timer.seen[:]
        after = None
        for _ in range(CALLS):
            after = call(kind, after)
        slowest[kind] = list(timer.seen)
        print(kind, "ms max/p99/median", [round(value, 1) for value in figures(slowest[kind])])
    statements = [item for item in figures_now.snapshot().statements if "github-mirror" in item.owner]
    assert len({item.shape.text for item in statements}) >= len(sessionread.STATEMENTS)
    for item in statements:
        print("statement ms largest", round(item.largest * 1000, 1), item.count, item.shape.text[:80])
    late = {kind: [value for value in seen if value >= BOUND_SECONDS] for kind, seen in slowest.items()}
    assert late == {kind: [] for kind in KINDS}
    assert [(item.shape.text[:80], item.largest) for item in statements if item.largest >= BOUND_SECONDS] == []
