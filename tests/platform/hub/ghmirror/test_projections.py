"""The rebuild of the mirror's tables of the class `projection` (ADR-2032 S3a, `agent_hub.ghmirror.projections`) on a
real PostgreSQL: `agent-hub rebuild-projections --check` finds no difference after the projector, finds a damaged row
and repairs it, and replays no delivery after the projector's position."""

from __future__ import annotations

from typing import Any

import pytest

from agent_doubles.github import webhooks as gh
from agent_doubles.github.repos import Repo
from agent_hub.backup import rebuild
from agent_hub.config import HubConfig
from agent_hub.ghmirror import facts, projections, store
from agent_hub.registry import PROJECTION_REBUILDERS, merge_mappings
from tests.platform.hub.conftest import FIXED_NOW
from tests.platform.hub.ghmirror.support import (
    APP_HOOK,
    Connection,
    Sent,
    both,
    deliver,
    double,
    one,
    pull,
    review_text,
    stored,
    stored_body,
)

NOW = FIXED_NOW
FIRST = review_text("first-no-defect.txt")
SECOND = review_text("second-no-defect.txt")


def _rows(writer: Connection) -> dict[str, list[str]]:
    """Every column of every row of the rebuilt tables, as text."""
    return {
        table: [str(row[0]) for row in writer.execute(f"SELECT t::text FROM hub.{table} t ORDER BY t.id").fetchall()]
        for table in projections.TABLES
    }


def _history(writer: Connection) -> None:
    repo = double()
    other = Repo("Other-Org", "Copy", 8, 80, "Organization", False, "main", None, 0)
    broken = gh.pull_request(repo, pull(13), "opened", 2000)
    broken["pull_request"] = {**broken["pull_request"], "updated_at": None}
    sent = [
        *both("pull_request", gh.pull_request(repo, pull(labels=["a"]), "opened", 2000)),
        *both("pull_request", gh.pull_request(repo, pull(labels=["b"]), "labeled", 2000)),
        *both("pull_request", gh.pull_request(repo, pull(draft=True), "converted_to_draft", 3000)),
        *both("issue_comment", gh.issue_comment(repo, 12, "created", 3500, comment=41, body=FIRST)),
        *both("issue_comment", gh.issue_comment(repo, 12, "edited", 3600, comment=41, body=SECOND)),
        Sent("issue_comment", gh.issue_comment(repo, 12, "deleted", 3700, comment=41, body=SECOND), APP_HOOK),
        *both("issue_comment", gh.issue_comment(repo, 3, "created", 3500, pull=False, comment=42, body="x")),
        *both("issue_comment", gh.issue_comment(repo, 3, "deleted", 3800, pull=False, comment=42, body="x")),
        *both("label", gh.label(repo, "ready", "created")),
        *both("label", gh.label(repo, "ready", "edited", color="00ff00")),
        Sent("pull_request", gh.pull_request(other, pull(), "edited", 9000)),
        Sent("pull_request", gh.pull_request(repo, pull(), "edited", int(NOW.timestamp()) + 3600)),
        Sent("pull_request", broken),
        Sent("check_run", gh.event_payload("check_run", repo)),
    ]
    stored_body(writer, "pull_request", b"not json", NOW)
    deliver(writer, sent, NOW)


def test_the_rebuilder_is_registered() -> None:
    assert merge_mappings(PROJECTION_REBUILDERS)["ghmirror"] is projections.rebuild


def test_the_rebuild_writes_the_rows_the_projector_wrote_and_repairs_a_damaged_one(
    writer: Connection, owner: Connection, hub_config: HubConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(projections, "BATCH", 2)
    monkeypatch.setattr(projections, "PAGE_ROWS", 3)
    _history(writer)
    projected = one(writer, "SELECT seq FROM hub.gh_position WHERE name = 'projector'")[0]
    before = _rows(writer)
    assert all(before[table] for table in projections.TABLES)
    checked = rebuild.rebuild(writer, hub_config, check=True)
    assert checked.differences == ()
    assert checked.rebuilt["ghmirror"] == projected
    stored(writer, Sent("pull_request", gh.pull_request(double(), pull(14), "opened", 2000)), NOW)
    owner.execute("UPDATE hub.gh_pull SET draft = NOT draft")
    owner.execute("DELETE FROM hub.gh_label")
    owner.execute(
        "INSERT INTO hub.gh_comment (id, repository_id, number, target, created_at, text_digest, fact_digest, seq,"
        " as_of, written_at, source) VALUES (99, 7, 1, 'issue', now(), %s, %s, 1, now(), now(), 'delivery')",
        (b"\x00" * 32, b"\x00" * 32),
    )
    assert rebuild.rebuild(writer, hub_config, check=True).differences == ("gh_comment", "gh_label", "gh_pull")
    repaired = rebuild.rebuild(writer, hub_config, check=False)
    assert repaired.differences == ("gh_comment", "gh_label", "gh_pull")
    assert repaired.rebuilt["ghmirror"] == projected  # the delivery after the position waits for the projector
    assert _rows(writer) == before
    assert rebuild.rebuild(writer, hub_config, check=True).differences == ()


def test_a_fact_applied_for_the_rebuild_writes_its_rows_only(writer: Connection) -> None:
    one_way = gh.pull_request(double(), pull(labels=["a"]), "labeled", 3000)
    other = gh.pull_request(double(), pull(labels=["b"]), "labeled", 3000)
    delivery = store.Delivery(1, NOW, None)
    with writer.transaction():
        for payload in (one_way, other, gh.pull_request(double(), pull(), "edited", 4000)):
            applied = store.apply(writer, facts.read("pull_request", payload), delivery, NOW, record=False)
            assert applied.ties == []
    assert one(writer, "SELECT count(*), max(as_of) FROM hub.gh_pull")[0] == 1
    assert one(writer, "SELECT count(*) FROM hub.gh_label") == (3,)  # a, b and ci
    for table in ("gh_pull_event", "gh_sync_reason", "gh_count"):
        assert one(writer, f"SELECT count(*) FROM hub.{table}") == (0,), table


def test_the_rebuild_touches_no_reason_count_position_comparison_or_event(
    writer: Connection, hub_config: HubConfig
) -> None:
    _history(writer)
    kept = (
        "SELECT (SELECT count(*) FROM hub.gh_sync_reason), (SELECT count(*) FROM hub.gh_sync_reason"
        " WHERE closed_at IS NULL), (SELECT sum(count) FROM hub.gh_count), (SELECT count(*) FROM hub.gh_pull_event),"
        " (SELECT seq FROM hub.gh_position WHERE name = 'projector')"
    )
    before = one(writer, kept)
    with writer.transaction():
        found: Any = projections.rebuild(writer)
    assert found == before[-1]
    assert one(writer, kept) == before
