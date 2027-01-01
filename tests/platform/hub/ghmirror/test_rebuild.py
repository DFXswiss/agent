"""The rebuild of the mirror by its own projector (ADR-2032 S3a, `agent_hub.ghmirror.rebuild`, `.cli`) on a real
PostgreSQL: an operator's request, the clearing in batches and the replay end in the very rows the projector wrote
(their digest), repair a damaged row, write no second event, reason or count, pause the comparison, and hold no hub
write and no step of the projector longer than the maximum."""

from __future__ import annotations

import argparse
import json
import threading
from datetime import timedelta
from typing import Any

import psycopg
import pytest
from psycopg_pool import PoolTimeout

from agent_doubles.github import webhooks as gh
from agent_doubles.github.repos import Repo
from agent_hub.backup import rebuild as backup_rebuild
from agent_hub.ghmirror import cli, compare, facts, projector, rebuild, store
from agent_hub.registry import CLI, PROJECTION_REBUILDERS, callables, merge_mappings
from tests.platform.hub.conftest import FIXED_NOW, HubDatabase, hub_environ
from tests.platform.hub.ghmirror.support import (
    APP_HOOK,
    Connection,
    Sent,
    both,
    deliver,
    double,
    one,
    project_all,
    pull,
    review_text,
    stored,
    stored_body,
)

NOW = FIXED_NOW
FIRST = review_text("first-no-defect.txt")
SECOND = review_text("second-no-defect.txt")
KEPT = (
    "SELECT (SELECT count(*) FROM hub.gh_sync_reason), (SELECT count(*) FROM hub.gh_sync_reason"
    " WHERE closed_at IS NULL), (SELECT sum(count) FROM hub.gh_count), (SELECT count(*) FROM hub.gh_pull_event)"
)
"""What a rebuild never writes again: the reasons, the counts and the events."""


def digests(writer: Connection) -> dict[str, str]:
    """The digest of each table the projector rebuilds (the digest of `agent-hub rebuild-projections --check`)."""
    with writer.transaction():
        return {table: backup_rebuild.digest(writer, table) for table in MIRROR_TABLES}


MIRROR_TABLES = ("gh_repo", "gh_pull", "gh_label", "gh_comment", "gh_a38_review")
"""The mirror's tables of the class `projection` (`agent_hub.storage.history`), named here, not taken from the code."""


def history(writer: Connection) -> None:
    """Deliveries of every kind, ties, a deletion through the App's hook alone, a failure and a fact from the future."""
    repo = double()
    other = Repo("Other-Org", "Copy", 8, 80, "Organization", False, "main", None, 0)
    broken = gh.pull_request(repo, pull(13), "opened", 2000)
    broken["pull_request"] = {**broken["pull_request"], "updated_at": None}
    no_id = dict(gh.issue_comment(repo, 12, "created", 2000))
    no_id["comment"] = {**no_id["comment"], "id": None}  # names no object: a reason of kind `delivery`, recorded once
    sent = [
        Sent("issue_comment", no_id),
        *both("pull_request", gh.pull_request(repo, pull(labels=["a"]), "opened", 2000)),
        *both("pull_request", gh.pull_request(repo, pull(labels=["b"]), "labeled", 2000)),
        *both("pull_request", gh.pull_request(repo, pull(draft=True), "converted_to_draft", 3000)),
        *both("issue_comment", gh.issue_comment(repo, 12, "created", 3500, comment=41, body=FIRST)),
        *both("issue_comment", gh.issue_comment(repo, 12, "edited", 3600, comment=41, body=SECOND)),
        *both("issue_comment", gh.issue_comment(repo, 3, "created", 3500, pull=False, comment=42, body="x")),
        Sent("issue_comment", gh.issue_comment(repo, 3, "deleted", 3800, pull=False, comment=42, body="x"), APP_HOOK),
        *both("label", gh.label(repo, "ready", "created")),
        *both("label", gh.label(repo, "ready", "edited", color="00ff00")),
        Sent("pull_request", gh.pull_request(other, pull(15), "opened", 9000)),
        Sent("pull_request", gh.pull_request(repo, pull(16), "opened", int(NOW.timestamp()) + 3600)),
        Sent("pull_request", broken),
        Sent("pull_request", gh.pull_request(repo, pull(id=9999), "opened", 2000)),  # its number held: it fails
        Sent("check_run", gh.event_payload("check_run", repo)),
    ]
    stored_body(writer, "pull_request", b"not json", NOW)
    deliver(writer, sent, NOW)


def rebuilt(writer: Connection, now: Any = NOW) -> list[projector.Step]:
    """Request a rebuild and let the projector take every step until it waits again."""
    with writer.transaction():
        cli.request_rebuild(writer, now)
    return project_all(writer, now)


def test_the_mirror_is_no_projection_of_rebuild_projections_and_has_its_own_command() -> None:
    assert "ghmirror" not in merge_mappings(PROJECTION_REBUILDERS)
    assert ("ghmirror", cli.register) in callables(CLI)
    parser = argparse.ArgumentParser()
    cli.register(parser.add_subparsers())
    assert parser.parse_args(["ghmirror", "rebuild"]).handler is cli.rebuild_command


def test_a_rebuild_ends_in_the_rows_the_projector_wrote_and_writes_no_second_event_reason_or_count(
    writer: Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(rebuild, "BATCH", 2)
    history(writer)
    position = one(writer, "SELECT seq FROM hub.gh_position WHERE name = 'projector'")[0]
    before, kept = digests(writer), one(writer, KEPT)
    steps = rebuilt(writer)
    assert steps[0] == projector.Step(0, "rebuild", "start")
    cleared = [step.name for step in steps if step.outcome == "rebuild"]
    assert cleared[-1] == "cleared"
    # S4's tables hold no row here: their switch is off in this projection (test_checks.py rebuilds them)
    assert set(cleared[1:-1]) == {"gh_a38_review", "gh_comment", "gh_label", "gh_pull", "gh_repo"}
    replayed = [step for step in steps if step.outcome == "replayed"]
    assert [step.seq for step in replayed] == list(range(1, position + 1))
    assert digests(writer) == before
    assert one(writer, KEPT) == kept
    assert one(
        writer, "SELECT seq, replay_until, clearing, rebuild_requested_at FROM hub.gh_position WHERE name = 'projector'"
    ) == (position, None, False, None)
    again = rebuilt(writer, NOW + timedelta(minutes=1))  # idempotent
    assert len(again) == len(steps)
    assert (digests(writer), one(writer, KEPT)) == (before, kept)


def test_a_replayed_fact_writes_its_rows_and_its_event_once_and_opens_no_reason(writer: Connection) -> None:
    one_way = gh.pull_request(double(), pull(labels=["a"]), "labeled", 3000)
    other = gh.pull_request(double(), pull(labels=["b"]), "labeled", 3000)
    future = gh.pull_request(double(), pull(), "edited", int(NOW.timestamp()) + 3600)
    with writer.transaction():
        for payload in (one_way, gh.through_app(one_way, 1), other, future):
            found = facts.read("pull_request", payload)
            delivery = store.Delivery(1, NOW, "invented-org")
            assert store.apply(writer, found, delivery, NOW, record=False).ties == []
    assert one(writer, "SELECT count(*) FROM hub.gh_pull") == (1,)
    events = "SELECT action, at FROM hub.gh_pull_event ORDER BY at, action"
    assert [row[0] for row in writer.execute(events).fetchall()] == ["labeled", "edited"]  # one copy over two hooks
    for table in ("gh_sync_reason", "gh_count"):
        assert one(writer, f"SELECT count(*) FROM hub.{table}") == (0,), table


def _failing_for(monkeypatch: pytest.MonkeyPatch, seqs: set[int]) -> None:
    """Let `store.apply` fail with an ordinary exception - a programming error of the projector - for the deliveries
    `seqs`, as the first projection met it."""
    applied = store.apply

    def apply(connection: Connection, found: Any, delivery: store.Delivery, now: Any, **kwargs: Any) -> Any:
        if delivery.seq in seqs:
            raise RuntimeError("a programming error, fixed later")
        return applied(connection, found, delivery, now, **kwargs)

    monkeypatch.setattr(store, "apply", apply)


def test_a_rebuild_repairs_a_delivery_that_failed_at_its_first_projection(
    writer: Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    first = stored(writer, Sent("pull_request", gh.pull_request(double(), pull(), "opened", 2000)), NOW)
    _failing_for(monkeypatch, {first})
    assert [step.outcome for step in project_all(writer, NOW)] == ["failed"]
    deliver(writer, both("pull_request", gh.pull_request(double(), pull(14), "opened", 2000)), NOW)
    monkeypatch.undo()  # the error is fixed
    reasons = "SELECT kind, object_id, cause, closed_seq FROM hub.gh_sync_reason ORDER BY seq"
    assert writer.execute(reasons).fetchall() == [("pull", 1212, "failed", None)]
    assert one(writer, "SELECT count(*) FROM hub.gh_pull_event WHERE pull_id = 1212") == (0,)
    counted = one(writer, "SELECT sum(count) FILTER (WHERE outcome = 'failed'), sum(count) FROM hub.gh_count")
    for when in (NOW, NOW + timedelta(minutes=1)):  # a second rebuild changes nothing more
        rebuilt(writer, when)
        assert one(writer, "SELECT count(*) FROM hub.gh_pull WHERE id = 1212") == (1,)
        assert one(writer, "SELECT count(*) FROM hub.gh_pull_event") == (2,)  # 1212's once, 1214's once over 2 hooks
        assert writer.execute(reasons).fetchall() == [("pull", 1212, "failed", first)]
        assert one(writer, "SELECT sum(count) FILTER (WHERE outcome = 'failed'), sum(count) FROM hub.gh_count") == (
            counted
        )  # the counts stay as first counted


def test_a_replay_closes_no_reason_of_a_later_delivery_that_fails_again(writer: Connection) -> None:
    broken = gh.pull_request(double(), pull(), "edited", 3000)
    broken["pull_request"] = {**broken["pull_request"], "updated_at": None}
    deliver(writer, [Sent("pull_request", gh.pull_request(double(), pull(), "opened", 2000))], NOW)
    late = deliver(writer, [Sent("pull_request", broken)], NOW)[0].seq
    open_reasons = "SELECT cause, seq FROM hub.gh_sync_reason WHERE closed_at IS NULL"
    assert writer.execute(open_reasons).fetchall() == [("field_missing", late)]
    rebuilt(writer)
    assert writer.execute(open_reasons).fetchall() == [("field_missing", late)]


def test_a_replay_closes_no_reason_of_a_delivery_whose_fact_loses_a_tie(
    writer: Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    payloads = [gh.pull_request(double(), pull(labels=[name]), "labeled", 2000) for name in ("a", "b")]
    larger, smaller = sorted(
        payloads, key=lambda payload: facts.fact_digest(facts.read("pull_request", payload).pull), reverse=True
    )
    deliver(writer, [Sent("pull_request", larger)], NOW)
    losing = stored(writer, Sent("pull_request", smaller), NOW)
    _failing_for(monkeypatch, {losing})
    assert [step.outcome for step in project_all(writer, NOW)] == ["failed"]
    monkeypatch.undo()
    open_reasons = "SELECT cause, seq FROM hub.gh_sync_reason WHERE closed_at IS NULL"
    assert writer.execute(open_reasons).fetchall() == [("failed", losing)]
    rebuilt(writer)  # the replay reads the losing fact now and keeps the larger digest: nothing written, none closed
    assert writer.execute(open_reasons).fetchall() == [("failed", losing)]


@pytest.mark.parametrize("cause", ["failed", "field_missing"])
def test_a_reason_a_replay_opens_again_is_closed_by_the_newer_fact_s_replay(
    writer: Connection, monkeypatch: pytest.MonkeyPatch, cause: str
) -> None:
    """A delivery that fails again in a replay opens its object's reason again (finding 2 of the second review's fourth
    pass), and the replay of the newer fact that closed it at first closes it again: no reason stays open."""
    payload = gh.pull_request(double(), pull(), "opened", 2000)
    if cause == "field_missing":
        payload["pull_request"] = {**payload["pull_request"], "updated_at": None}
    first = stored(writer, Sent("pull_request", payload), NOW)
    _failing_for(monkeypatch, {first} if cause == "failed" else set())
    project_all(writer, NOW)
    newer = deliver(writer, [Sent("pull_request", gh.pull_request(double(), pull(), "edited", 3000))], NOW)[0].seq
    reasons = "SELECT cause, seq, closed_seq FROM hub.gh_sync_reason ORDER BY opened_at, id"
    assert writer.execute(reasons).fetchall() == [(cause, first, newer)]
    rebuilt(writer)  # the first delivery fails again in the replay
    assert writer.execute(reasons).fetchall() == [(cause, first, newer)] * 2
    assert one(writer, "SELECT count(*) FROM hub.gh_sync_reason WHERE closed_at IS NULL") == (0,)


def _failing_with(monkeypatch: pytest.MonkeyPatch, seqs: set[int], error: Any) -> None:
    """Let `store.apply` raise `error()` for the deliveries `seqs`."""
    applied = store.apply

    def apply(connection: Connection, found: Any, delivery: store.Delivery, now: Any, **kwargs: Any) -> Any:
        if delivery.seq in seqs:
            raise error()
        return applied(connection, found, delivery, now, **kwargs)

    monkeypatch.setattr(store, "apply", apply)


OPEN_REASONS = "SELECT kind, object_id, cause, seq FROM hub.gh_sync_reason WHERE closed_at IS NULL ORDER BY seq"


def test_a_rebuild_keeps_the_reason_of_a_later_delivery_that_still_fails(
    writer: Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Finding 2: `opened` and `converted_to_draft` of one pull request both fail; the open reason names the later one
    (superseded), so after only the first one's error is fixed, a rebuild writes the first fact and keeps the reason of
    the second, which still fails in the replay."""
    opened = stored(writer, Sent("pull_request", gh.pull_request(double(), pull(), "opened", 2000)), NOW)
    draft = gh.pull_request(double(), pull(draft=True), "converted_to_draft", 3000)
    converted = stored(writer, Sent("pull_request", draft), NOW)
    _failing_for(monkeypatch, {opened, converted})
    assert [step.outcome for step in project_all(writer, NOW)] == ["failed", "failed"]
    reasons = "SELECT cause, seq, closed_seq FROM hub.gh_sync_reason ORDER BY seq"
    assert writer.execute(reasons).fetchall() == [("failed", opened, converted), ("failed", converted, None)]
    monkeypatch.undo()
    _failing_for(monkeypatch, {converted})  # only the first one's error is fixed
    for when in (NOW, NOW + timedelta(minutes=1)):
        rebuilt(writer, when)
        assert writer.execute(OPEN_REASONS).fetchall() == [("pull", 1212, "failed", converted)]
        assert one(writer, "SELECT seq, draft FROM hub.gh_pull WHERE id = 1212") == (opened, False)
        # the replay of the still failing delivery meets its own reason: nothing superseded, no row added
        assert one(writer, "SELECT count(*) FROM hub.gh_sync_reason") == (2,)


def test_a_replayed_newer_fact_repairs_its_object(writer: Connection, monkeypatch: pytest.MonkeyPatch) -> None:
    """The repair on a newer fact (REPLACE): an `edited` newer than the stored fact failed at its first projection;
    after the fix its replay replaces the replayed older fact and closes its reason."""
    deliver(writer, [Sent("pull_request", gh.pull_request(double(), pull(), "opened", 2000))], NOW)
    newer = stored(writer, Sent("pull_request", gh.pull_request(double(), pull(draft=True), "edited", 3000)), NOW)
    _failing_for(monkeypatch, {newer})
    project_all(writer, NOW)
    assert writer.execute(OPEN_REASONS).fetchall() == [("pull", 1212, "failed", newer)]
    monkeypatch.undo()
    rebuilt(writer)
    assert writer.execute(OPEN_REASONS).fetchall() == []
    assert one(writer, "SELECT seq, draft FROM hub.gh_pull WHERE id = 1212") == (newer, True)


def test_a_label_a_pull_request_names_repairs_no_reason_of_the_label(
    writer: Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Only a `label` `created` repairs its label: a pull request that names a label whose own `edited` still fails
    leaves that label's reason open through a rebuild."""
    edited = stored(writer, Sent("label", gh.label(double(), "ready", "edited", color="00ff00")), NOW)
    _failing_for(monkeypatch, {edited})
    project_all(writer, NOW)
    deliver(writer, [Sent("pull_request", gh.pull_request(double(), pull(labels=["ready"]), "labeled", 2000))], NOW)
    held = writer.execute(OPEN_REASONS).fetchall()
    assert [row[0] for row in held] == ["label"]
    rebuilt(writer)  # the `edited` still fails; the pull request's replay names the label
    assert writer.execute(OPEN_REASONS).fetchall() == held


def test_a_replay_repairs_nothing_on_a_tie(writer: Connection, monkeypatch: pytest.MonkeyPatch) -> None:
    """Finding 3: a fact at T, a newer delivery that always fails and a tie at T with the larger digest: after a
    rebuild the `failed` reason and the `tie` are both still open - the replayed tie writes the larger digest but
    repairs no reason, as the live projector closes reasons only on a new or newer fact."""
    payloads = [gh.pull_request(double(), pull(labels=[name]), "labeled", 2000) for name in ("a", "b")]
    smaller, larger = sorted(payloads, key=lambda payload: facts.fact_digest(facts.read("pull_request", payload).pull))
    deliver(writer, [Sent("pull_request", smaller)], NOW)
    failing = stored(writer, Sent("pull_request", gh.pull_request(double(), pull(), "edited", 3000)), NOW)
    _failing_for(monkeypatch, {failing})
    project_all(writer, NOW)
    deliver(writer, [Sent("pull_request", larger)], NOW)
    expected = [("pull", 1212, "failed", failing), ("pull", 1212, "tie", failing + 1)]
    assert writer.execute(OPEN_REASONS).fetchall() == expected
    rebuilt(writer)
    assert writer.execute(OPEN_REASONS).fetchall() == expected


@pytest.mark.parametrize("cause", ["failed", "field_missing"])
def test_a_replayed_label_created_repairs_its_label(
    writer: Connection, monkeypatch: pytest.MonkeyPatch, cause: str
) -> None:
    """Finding 4 (a): a `label` `created` that failed at its first projection and applies after the fix closes its
    label's reason, of either cause, though a created label is no decided fact."""
    payload = gh.label(double(), "ready", "created")
    label_id = int(payload["label"]["id"])
    created = stored(writer, Sent("label", payload), NOW)
    error = RuntimeError if cause == "failed" else (lambda: facts.Missing("label.name", "label", label_id))
    _failing_with(monkeypatch, {created}, error)
    project_all(writer, NOW)
    assert [row[:2] for row in writer.execute(OPEN_REASONS).fetchall()] == [("label", label_id)]
    monkeypatch.undo()
    rebuilt(writer)
    assert one(writer, "SELECT count(*) FROM hub.gh_label WHERE id = %s", label_id) == (1,)
    assert writer.execute(OPEN_REASONS).fetchall() == []


@pytest.mark.parametrize("cause", ["failed", "field_missing"])
def test_a_replayed_older_fact_repairs_its_object_though_it_writes_nothing(
    writer: Connection, monkeypatch: pytest.MonkeyPatch, cause: str
) -> None:
    """Finding 4 (b) and the surviving mutant of finding 6: an `opened` older than the stored fact failed at its first
    projection; after the fix its replay decides SKIP for the pull request, writes its event and closes its reason -
    `failed` and `field_missing` alike."""
    deliver(writer, [Sent("pull_request", gh.pull_request(double(), pull(), "edited", 3000))], NOW)
    older = stored(writer, Sent("pull_request", gh.pull_request(double(), pull(), "opened", 2000)), NOW)
    error = RuntimeError if cause == "failed" else (lambda: facts.Missing("pull_request.labels", "pull", 1212))
    _failing_with(monkeypatch, {older}, error)
    project_all(writer, NOW)
    assert writer.execute(OPEN_REASONS).fetchall() == [("pull", 1212, cause, older)]
    events = "SELECT count(*) FROM hub.gh_pull_event WHERE action = 'opened'"
    assert one(writer, events) == (0,)
    monkeypatch.undo()
    rebuilt(writer)
    assert writer.execute(OPEN_REASONS).fetchall() == []
    assert one(writer, events) == (1,)
    assert one(writer, "SELECT as_of FROM hub.gh_pull WHERE id = 1212")[0].timestamp() == 3000


def test_a_later_failure_supersedes_the_open_reason_and_an_earlier_one_gets_its_own(writer: Connection) -> None:
    """A later failure supersedes the open reason (closed by that delivery, one at it opened, the total unchanged).
    An earlier one - a replay's, which fails again before the replay reaches the later delivery - leaves it and gets
    a reason of its own beside it, once; the next later failure supersedes both."""
    subject = store.Subject("pull", 77, 7, "invented-org")
    total = "SELECT count FROM hub.gh_total WHERE figure = 'reason' AND name = 'failed'"
    store.note_reason(writer, subject, "failed", 3, NOW, detail="RuntimeError")
    store.note_reason(writer, subject, "failed", 5, NOW, detail="KeyError")
    rows = "SELECT seq, detail, closed_seq FROM hub.gh_sync_reason ORDER BY seq"
    assert writer.execute(rows).fetchall() == [(3, "RuntimeError", 5), (5, "KeyError", None)]
    store.note_reason(writer, subject, "failed", 5, NOW, detail="KeyError")  # its own reason: no row added
    assert writer.execute(rows).fetchall() == [(3, "RuntimeError", 5), (5, "KeyError", None)]
    assert one(writer, total) == (1,)
    beside = [(3, "RuntimeError", 5), (4, "ValueError", None), (5, "KeyError", None)]
    for _ in range(2):  # the second time it meets its own reason: no row added
        store.note_reason(writer, subject, "failed", 4, NOW, detail="ValueError")
        assert writer.execute(rows).fetchall() == beside
        assert one(writer, total) == (2,)
    store.note_reason(writer, subject, "field_missing", 6, NOW, detail="pull_request.labels")  # another cause: its own
    assert writer.execute(OPEN_REASONS).fetchall() == [
        ("pull", 77, "failed", 4),
        ("pull", 77, "failed", 5),
        ("pull", 77, "field_missing", 6),
    ]
    store.note_reason(writer, subject, "failed", 7, NOW, detail="TypeError")
    assert writer.execute(OPEN_REASONS).fetchall() == [("pull", 77, "field_missing", 6), ("pull", 77, "failed", 7)]
    assert one(writer, total) == (1,)


def test_a_replayed_label_created_that_inserts_nothing_repairs_only_its_own_delivery(
    writer: Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 2 of #2432: a label is created, an `edited` of it fails and keeps failing, and a delayed copy of the
    creation arrives last. In a rebuild the copy's insert changes nothing, so it repairs only its own delivery's
    reasons and the reason of the failing `edited` stays open, over two rebuilds."""
    payload = gh.label(double(), "ready", "created")
    label_id = int(payload["label"]["id"])
    deliver(writer, [Sent("label", payload)], NOW)
    edited = stored(writer, Sent("label", gh.label(double(), "ready", "edited", color="00ff00")), NOW)
    _failing_for(monkeypatch, {edited})
    project_all(writer, NOW)
    deliver(writer, [Sent("label", payload)], NOW)
    expected = [("label", label_id, "failed", edited)]
    assert writer.execute(OPEN_REASONS).fetchall() == expected
    for when in (NOW, NOW + timedelta(minutes=1)):
        rebuilt(writer, when)
        assert one(writer, "SELECT count(*) FROM hub.gh_label WHERE id = %s", label_id) == (1,)
        assert writer.execute(OPEN_REASONS).fetchall() == expected


def test_a_replayed_failure_gets_its_reason_beside_a_later_delivery_s(
    writer: Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 2 of #2432: an `edited` and a delayed older `opened` of one pull request both fail, so the open reason
    names the later `opened`. After only that one's error is fixed, a rebuild replays the `edited`, which fails again
    and gets a reason of its own, and then the `opened`, which changes nothing and repairs only its own delivery: the
    reason of the `edited` stays open, over two rebuilds."""
    deliver(writer, [Sent("pull_request", gh.pull_request(double(), pull(), "labeled", 2500))], NOW)
    edited = stored(writer, Sent("pull_request", gh.pull_request(double(), pull(draft=True), "edited", 3000)), NOW)
    opened = stored(writer, Sent("pull_request", gh.pull_request(double(), pull(), "opened", 2000)), NOW)
    _failing_for(monkeypatch, {edited, opened})
    assert [step.outcome for step in project_all(writer, NOW)] == ["failed", "failed"]
    assert writer.execute(OPEN_REASONS).fetchall() == [("pull", 1212, "failed", opened)]
    monkeypatch.undo()
    _failing_for(monkeypatch, {edited})  # only the later delivery's error is fixed
    for when in (NOW, NOW + timedelta(minutes=1)):
        rebuilt(writer, when)
        assert writer.execute(OPEN_REASONS).fetchall() == [("pull", 1212, "failed", edited)]
        assert one(writer, "SELECT draft FROM hub.gh_pull WHERE id = 1212") == (False,)


def test_a_replayed_earlier_failure_leaves_the_reason_of_a_later_delivery_that_ends_in_a_tie(
    writer: Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 2 of #2432 at its second head: an `opened` fails, a newer fact at T is written and closes its reason,
    and a different fact at T with the smaller digest fails too, so the open reason names that last delivery. After
    only the last one's error is fixed, a rebuild replays the `opened`, which fails again and gets a reason of its
    own, the newer fact, which closes it, and the last delivery, which loses the tie: a replayed tie of S3a opens no
    reason, so the reason of that delivery stays open as before, with its total, over two rebuilds."""
    payloads = [gh.pull_request(double(), pull(labels=[name]), "labeled", 2000) for name in ("a", "b")]
    larger, smaller = sorted(
        payloads, key=lambda payload: facts.fact_digest(facts.read("pull_request", payload).pull), reverse=True
    )
    opened = stored(writer, Sent("pull_request", gh.pull_request(double(), pull(), "opened", 1500)), NOW)
    _failing_for(monkeypatch, {opened})
    assert [step.outcome for step in project_all(writer, NOW)] == ["failed"]
    monkeypatch.undo()
    deliver(writer, [Sent("pull_request", larger)], NOW)
    assert writer.execute(OPEN_REASONS).fetchall() == []
    losing = stored(writer, Sent("pull_request", smaller), NOW)
    _failing_for(monkeypatch, {losing})
    assert [step.outcome for step in project_all(writer, NOW)] == ["failed"]
    monkeypatch.undo()
    expected = [("pull", 1212, "failed", losing)]
    assert writer.execute(OPEN_REASONS).fetchall() == expected
    _failing_for(monkeypatch, {opened})  # only the last delivery's error is fixed
    for when in (NOW, NOW + timedelta(minutes=1)):
        rebuilt(writer, when)
        assert writer.execute(OPEN_REASONS).fetchall() == expected
        assert one(writer, "SELECT count FROM hub.gh_total WHERE figure = 'reason' AND name = 'failed'") == (1,)


def test_an_open_tie_stays_open_through_a_rebuild_and_the_comparison_reads_it(
    writer: Connection, owner: Connection
) -> None:
    deliver(
        writer,
        [
            Sent("pull_request", gh.pull_request(double(), pull(labels=["a"]), "labeled", 2000)),
            Sent("pull_request", gh.pull_request(double(), pull(labels=["b"]), "labeled", 2000)),
            Sent("pull_request", gh.pull_request(double(), pull(labels=["a"]), "labeled", 2000), APP_HOOK),
        ],
        NOW,
    )  # whichever digest is the larger, one of the three keeps the held row: the replay meets a kept tie too
    rebuilt(writer)
    assert one(writer, "SELECT cause, closed_at FROM hub.gh_sync_reason") == ("tie", None)
    org = "01a2a000-0000-7000-8000-0000000000c0"
    repo = one(
        owner,
        "INSERT INTO hub.core_repo (id, org_id, full_name, listed_at) VALUES (gen_random_uuid(), %s,"
        " 'invented-org/mirror', now()) RETURNING id",
        org,
    )[0]
    pull_id = one(
        owner,
        "INSERT INTO hub.core_pull (id, org_id, repo_id, number, title, author, draft, labels, state, base, head,"
        " head_sha, created_at, updated_at, class, counted, merge_ready, release, read_at, written_by)"
        " VALUES (gen_random_uuid(), %s, %s, 12, 'Invented', 'dev-one', false, '{c}', 'open', 'develop', 'feature',"
        " %s, now(), now(), 'waiting', true, false, false, now(), 'reconcile') RETURNING id",
        org,
        repo,
        "a" * 40,
    )[0]
    with writer.transaction():
        compare.compare_page(writer, "pull", NOW)
    assert one(writer, "SELECT cause FROM hub.gh_compare WHERE id = %s", pull_id) == ("tie",)


def test_the_future_margin_is_measured_from_the_arrival_also_in_a_replay(writer: Connection) -> None:
    """Projected an hour after the arrival, a fact ten minutes after the arrival is refused and one four minutes after
    it is taken; the replay of a rebuild two hours later takes and refuses the same."""
    arrival = NOW
    near = int((arrival + timedelta(minutes=4)).timestamp())
    far = int((arrival + timedelta(minutes=10)).timestamp())
    stored(writer, Sent("pull_request", gh.pull_request(double(), pull(12), "opened", near)), arrival)
    stored(writer, Sent("pull_request", gh.pull_request(double(), pull(13), "opened", far)), arrival)
    project_all(writer, arrival + timedelta(hours=1))
    taken = "SELECT number FROM hub.gh_pull ORDER BY number"
    assert writer.execute(taken).fetchall() == [(12,)]
    assert one(writer, "SELECT object_id, cause FROM hub.gh_sync_reason WHERE closed_at IS NULL") == (1213, "future")
    rebuilt(writer, arrival + timedelta(hours=2))
    assert writer.execute(taken).fetchall() == [(12,)]


PROGRESS = (
    "SELECT clear_table, cleared_through, cleared_attempt, cleared_owner FROM hub.gh_position WHERE name = 'projector'"
)


def test_a_step_of_the_clearing_deletes_forward_from_its_table_s_last_id_and_the_next_table_from_its_start(
    writer: Connection, owner: Connection
) -> None:
    digest = b"\x00" * 32
    for number in range(1, 6):
        owner.execute(
            "INSERT INTO hub.gh_label (id, owner, repository_id, name, fact_digest, seq, written_at, source)"
            " VALUES (%s, 'invented-org', 7, %s, %s, 1, now(), 'delivery')",
            (number, f"l{number}", digest),
        )
    deliver(writer, [Sent("pull_request", gh.pull_request(double(), pull(labels=[]), "opened", 2000))], NOW)
    writer.execute(rebuild.START, (NOW,))
    with writer.transaction():
        assert rebuild.clear_step(writer, NOW, "gh_label", (3, 0, "invented-org")) == "gh_label"
    assert writer.execute("SELECT id FROM hub.gh_label ORDER BY id").fetchall() == [(1,), (2,), (3,)]
    assert one(writer, PROGRESS) == ("gh_label", 5, 0, "invented-org")
    with writer.transaction():  # the next table from its start
        assert rebuild.clear_step(writer, NOW, "gh_label", (5, 0, "invented-org")) == "gh_pull"
    assert one(writer, "SELECT count(*) FROM hub.gh_pull") == (0,)


def test_a_batch_of_the_clearing_deletes_at_most_its_bound_however_many_owners_hold_one_id(
    writer: Connection, owner: Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Five owners' rows of one repository ID (ADR-2032 S3b) and a bound of two rows: each step deletes at most two, by
    the whole primary key, and goes on behind the last key it deleted, so no step takes an ID's rows whole."""
    monkeypatch.setattr(rebuild, "BATCH", 2)
    logins = [f"owner-{number}" for number in range(1, 6)]
    for login in logins:
        owner.execute(
            "INSERT INTO hub.gh_repo (id, owner, owner_id, owner_login, full_name, private, fork, archived,"
            " default_ref, fact_digest, seq, as_of, written_at, source) VALUES (7, %s, 70, %s, %s, false, false,"
            " false, 'main', %s, 1, now(), now(), 'delivery')",
            (login, login, f"{login}/mirror", b"\x00" * 32),
        )
    writer.execute(rebuild.START, (NOW,))
    left: list[tuple[int, tuple[int, int, str]]] = []
    cursor = rebuild.START_KEY
    for _ in logins:  # more steps than the rows need
        with writer.transaction():
            name = rebuild.clear_step(writer, NOW, "gh_repo", cursor)
        if name != "gh_repo":
            break
        found = one(writer, PROGRESS)
        cursor = (int(found[1]), int(found[2]), str(found[3]))
        left.append((int(one(writer, "SELECT count(*) FROM hub.gh_repo")[0]), cursor))
    assert name == "cleared"
    assert left == [(3, (7, 0, "owner-2")), (1, (7, 0, "owner-4")), (0, (7, 0, "owner-5"))]


def test_the_clearing_goes_forward_by_key_while_another_snapshot_is_held(
    writer: Connection, migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(rebuild, "BATCH", 2)
    history(writer)
    before = digests(writer)
    with migrated_db.connect(migrated_db.writer_role) as reader:
        reader.execute("BEGIN ISOLATION LEVEL REPEATABLE READ")
        reader.execute("SELECT count(*) FROM hub.gh_comment").fetchone()  # the snapshot keeps every deleted row
        with writer.transaction():
            cli.request_rebuild(writer, NOW)
            projector.project_one(writer, NOW)
        progress = []
        while True:
            with writer.transaction():
                step = projector.project_one(writer, NOW)
            assert step is not None
            if step.name == "cleared":
                break
            progress.append(one(writer, PROGRESS))
        reader.rollback()
    assert progress[0][1] > 0  # the last cleared key is kept from the first batch on
    for table in rebuild.TABLES:
        through = [tuple(row[1:]) for row in progress if row[0] == table]
        assert through == sorted(through), table  # each batch starts behind the one before
    project_all(writer, NOW)
    assert digests(writer) == before


def test_a_page_of_the_comparison_holds_back_a_rebuild_s_start_until_it_ends(
    writer: Connection, migrated_db: HubDatabase
) -> None:
    deliver(writer, [Sent("pull_request", gh.pull_request(double(), pull(), "opened", 2000))], NOW)
    with writer.transaction():
        cli.request_rebuild(writer, NOW)
    with migrated_db.connect(migrated_db.writer_role) as page:
        assert compare.compare_page(page, "pull", NOW) == 0  # a page in flight, its transaction open
        with migrated_db.connect(migrated_db.writer_role) as other:
            other.execute("SET lock_timeout = '100ms'")
            with pytest.raises(psycopg.errors.LockNotAvailable), other.transaction():
                projector.project_one(other, NOW)
        page.commit()
    with writer.transaction():
        assert projector.project_one(writer, NOW) == projector.Step(0, "rebuild", "start")


def test_a_rebuild_repairs_a_damaged_mirror(writer: Connection, owner: Connection) -> None:
    history(writer)
    before = digests(writer)
    owner.execute("UPDATE hub.gh_pull SET draft = NOT draft")
    owner.execute("DELETE FROM hub.gh_label")
    owner.execute(
        "INSERT INTO hub.gh_label (id, owner, repository_id, name, fact_digest, seq, written_at, source)"
        " VALUES (77, 'invented-org', 7, 'stale', %s, 1, now(), 'delivery')",
        (b"\x00" * 32,),
    )
    owner.execute(
        "INSERT INTO hub.gh_comment (id, owner, repository_id, number, target, created_at, text_digest, fact_digest,"
        " seq, as_of, written_at, source) VALUES (99, 'invented-org', 7, 1, 'issue', now(), %s, %s, 1, now(), now(),"
        " 'delivery')",
        (b"\x00" * 32, b"\x00" * 32),
    )
    owner.execute("UPDATE hub.gh_repo SET written_at = now()")
    assert digests(writer) != before
    rebuilt(writer)
    assert digests(writer) == before


def test_a_delivery_after_the_request_is_projected_as_new_and_a_second_request_starts_again(
    writer: Connection,
) -> None:
    deliver(writer, [Sent("pull_request", gh.pull_request(double(), pull(), "opened", 2000))], NOW)
    with writer.transaction():
        assert cli.request_rebuild(writer, NOW) == {"position": 1, "rebuilding": False}
    late = stored(writer, Sent("pull_request", gh.pull_request(double(), pull(14), "opened", 2000)), NOW)
    with writer.transaction():
        assert projector.project_one(writer, NOW) == projector.Step(0, "rebuild", "start")
        assert cli.request_rebuild(writer, NOW) == {"position": 1, "rebuilding": True}
    steps = project_all(writer, NOW)
    assert [(step.seq, step.outcome) for step in steps if step.seq] == [(1, "replayed"), (late, "projected")]
    assert one(writer, "SELECT count(*) FROM hub.gh_pull") == (2,)
    assert one(writer, "SELECT sum(count) FROM hub.gh_count WHERE outcome = 'projected'") == (2,)
    assert one(writer, "SELECT replay_until, rebuild_requested_at FROM hub.gh_position WHERE name = 'projector'") == (
        None,
        None,
    )


def test_a_rebuild_of_an_empty_mirror_ends_at_once(writer: Connection) -> None:
    assert [step.name for step in rebuilt(writer)] == ["start", "cleared"]
    assert one(writer, "SELECT seq, replay_until, clearing FROM hub.gh_position WHERE name = 'projector'") == (
        0,
        None,
        False,
    )


def test_the_comparison_pauses_while_the_mirror_is_rebuilt(writer: Connection, owner: Connection) -> None:
    deliver(writer, [Sent("pull_request", gh.pull_request(double(), pull(), "opened", 2000))], NOW)
    owner.execute(
        "INSERT INTO hub.core_repo (id, org_id, full_name, listed_at) VALUES (gen_random_uuid(),"
        " '01a2a000-0000-7000-8000-0000000000c0', 'invented-org/mirror', now())"
    )
    states = [
        "rebuild_requested_at = now()",
        "clearing = true, clear_table = 'gh_pull', cleared_through = 0",
        "replay_until = 1",
    ]
    for state in states:
        owner.execute(f"UPDATE hub.gh_position SET {state} WHERE name = 'projector'")
        with writer.transaction():
            assert compare.compare_page(writer, "pull", NOW) == 0
        owner.execute(
            "UPDATE hub.gh_position SET rebuild_requested_at = NULL, clearing = false, clear_table = NULL,"
            " cleared_through = NULL, replay_until = NULL"
            " WHERE name = 'projector'"
        )
    assert one(writer, "SELECT after_id, moved_at FROM hub.gh_position WHERE name = 'compare_pull'") == (None, None)


def test_no_hub_write_and_no_step_of_the_projector_waits_longer_than_the_maximum_while_a_rebuild_runs(
    writer: Connection, migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(rebuild, "BATCH", 1)
    history(writer)
    with writer.transaction():
        cli.request_rebuild(writer, NOW)
    done = threading.Event()
    errors: list[BaseException] = []

    def run() -> None:
        try:
            with migrated_db.connect(migrated_db.writer_role, autocommit=True) as connection:
                while True:
                    with connection.transaction():
                        if projector.project_one(connection, NOW) is None:
                            break
        except BaseException as error:  # reported to the test's thread
            errors.append(error)
        finally:
            done.set()

    thread = threading.Thread(target=run)
    thread.start()
    writes = 0
    with migrated_db.connect(migrated_db.writer_role, autocommit=True) as other:
        other.execute("SET lock_timeout = '100ms'")
        while not done.is_set() or writes == 0:
            stored(other, Sent("pull_request", gh.pull_request(double(), pull(30 + writes), "opened", 2000)), NOW)
            with other.transaction():
                projector.project_one(other, NOW)  # a second hub process: its try lock never waits
                other.execute(
                    "UPDATE hub.gh_compare SET since = since WHERE id = '01a2a000-0000-7000-8000-000000000000'"
                )
            writes += 1
    thread.join()
    assert errors == []
    assert writes > 0
    project_all(writer, NOW)  # the steps the second process left (it may have held the try lock at the thread's end)
    assert one(writer, "SELECT replay_until, clearing FROM hub.gh_position WHERE name = 'projector'") == (None, False)


def test_the_command_requests_a_rebuild_and_audits_it(
    migrated_db: HubDatabase, writer: Connection, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    for name, value in hub_environ(migrated_db).items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(cli, "CLOCK", [lambda: NOW])
    assert cli.rebuild_command(None) == 0  # type: ignore[arg-type]
    assert json.loads(capsys.readouterr().out) == {"position": 0, "rebuilding": False}
    assert one(writer, "SELECT rebuild_requested_at FROM hub.gh_position WHERE name = 'projector'") == (NOW,)
    audited = one(writer, "SELECT actor_kind, action, target_kind, target_id FROM hub.audit ORDER BY seq DESC LIMIT 1")
    assert audited == ("operator", "ghmirror.rebuild", "gh_position", "projector")


def test_the_command_names_a_configuration_error_and_an_unreachable_database(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], migrated_db: HubDatabase
) -> None:
    for name in hub_environ(migrated_db):
        monkeypatch.delenv(name, raising=False)
    assert cli.rebuild_command(None) == cli.EXIT_USAGE  # type: ignore[arg-type]
    for name, value in hub_environ(migrated_db).items():
        monkeypatch.setenv(name, value)

    def unreachable(*_: Any, **__: Any) -> Any:
        raise PoolTimeout("no connection")

    monkeypatch.setattr(cli, "open_pool", unreachable)
    assert cli.rebuild_command(None) == cli.EXIT_UNAVAILABLE  # type: ignore[arg-type]
    assert "not reachable" in capsys.readouterr().err


def test_a_database_error_of_a_rebuild_step_rolls_it_back(writer: Connection, monkeypatch: pytest.MonkeyPatch) -> None:
    history(writer)
    with writer.transaction():
        cli.request_rebuild(writer, NOW)
        projector.project_one(writer, NOW)

    def cancelled(connection: Connection, *_: Any, **__: Any) -> str:  # also the keyword `checks_on` (ADR-2032 S4)
        connection.execute("SET LOCAL statement_timeout = '10ms'")
        connection.execute("SELECT pg_sleep(1)")
        return "never"

    monkeypatch.setattr(rebuild, "clear_step", cancelled)
    with pytest.raises(psycopg.errors.QueryCanceled), writer.transaction():
        projector.project_one(writer, NOW)
    assert one(writer, "SELECT clearing FROM hub.gh_position WHERE name = 'projector'") == (True,)
