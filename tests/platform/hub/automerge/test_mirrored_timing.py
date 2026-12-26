"""ADR-2939, ADR-1191: every database statement with which a build takes its pull request from the mirror
(`agent_hub.automerge.mirrored`) stays within 100 ms on each single execution, on a real PostgreSQL with the stored
deliveries, pull requests, comments and reviews of a large organization.

The largest pull request read has 200 comments and 200 reviews, each with a text of the size of a review record; the
statements are timed by the hub's own figures (`agent_hub.http.timing`), which name the slowest single execution. A
module of its own: its seeding is heavy. Marked `timing`: CI runs it without coverage tracing."""

from __future__ import annotations

import gc

import pytest

from agent_hub.automerge import mirrored
from agent_hub.http import timing
from tests.platform.hub.autofix.test_autofix_timing import BOUND_SECONDS
from tests.platform.hub.automerge.test_hubfacts_requests import HEAD, NUMBER, STORED, stored
from tests.platform.hub.automerge.test_mirrored import HUMAN, MERGE, PERSON, Scene, State, listed
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.contexts.test_mirror_session_read_timing import OWN, RAW, TABLES, TEXT, VOLUME
from tests.platform.hub.quiet import quiet

__all__ = ["stored"]
OWNER = STORED.partition("/")[0]
CALLS, WARM = 40, 5
LAST = 1_000_000 + RAW


@pytest.mark.timing
def test_each_statement_of_a_build_from_the_mirror_stays_below_100_ms(
    stored: object, migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    comments = [{**HUMAN, "id": number + 1, "body": TEXT} for number in range(OWN)]
    reviews = [{**item, "body": TEXT} for item in listed([(1, PERSON, "COMMENTED", HEAD)]) for _ in range(OWN)]
    for number, review in enumerate(reviews):
        review["id"] = number + 1
    drafts = [("ready_for_review" if n % 2 else "converted_to_draft", PERSON, n) for n in range(mirrored.DRAFTS_MAX)]
    scene = Scene(stored, monkeypatch, State(comments=comments, reviews=reviews, drafts=drafts))  # type: ignore[arg-type]
    volume = VOLUME.replace("invented-org/mirror", STORED).replace("invented-org", OWNER)
    with migrated_db.admin() as admin:
        # before the pull request's own deliveries in number, so the projector's position stays beyond them
        for statement in volume.split(";"):
            admin.execute(statement.encode())
        admin.execute(
            b"UPDATE hub.gh_position SET seq = %s, checks_through = %s WHERE name = 'projector'", (LAST, LAST)
        )
    quiet(migrated_db, *(f"hub.{table}" for table in TABLES))
    figures_now = timing.Timings()
    monkeypatch.setattr(timing, "TIMINGS", figures_now)
    base = f"/repos/{STORED}"

    def read() -> None:
        held = scene.held()
        assert len(held.answer(f"{base}/issues/{NUMBER}/comments", ())) == OWN
        assert len(held.answer(f"{base}/pulls/{NUMBER}/reviews", ())) == OWN
        assert len(held.answer(f"{base}/issues/{NUMBER}/timeline", ())) == mirrored.DRAFTS_MAX
        assert held.answer(f"{base}/commits/{MERGE}/check-runs", (), MERGE) == []
        assert held.still()

    for _ in range(WARM):
        read()
    figures_now = timing.Timings()
    monkeypatch.setattr(timing, "TIMINGS", figures_now)
    gc.collect()
    for _ in range(CALLS):
        read()
    statements = figures_now.snapshot().statements
    for item in statements:
        print("statement ms largest", round(item.largest * 1000, 1), item.count, item.shape.text[:80])
    # every statement but the one of open gaps, which runs only while a gap is open
    assert len({item.shape.text for item in statements}) >= len(mirrored.STATEMENTS) + 1
    assert [(item.shape.text[:80], item.largest) for item in statements if item.largest >= BOUND_SECONDS] == []
