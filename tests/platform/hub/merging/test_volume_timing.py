"""U-HUB-merging (timing, ADR-1191 section 6; follow-up of #4452, point 5 of the second analysis): the statements whose
work had no bound stay below the default maximum on every call at a volume far above production's, and read by index.

- 1,000 requests of ONE pull request (499 `merged` at other heads and at the head asked for, 500 `refused`, one live):
  the record of the merge at a head (`requests._MERGED_AT`, partial index `merge_request_merged_head`), the lock of the
  live request (`requests._LIVE_LOCK`) and the queued request the facts prove (`requests._PROVEN_WAITING`);
- 50,000 queued requests with an attempt and without a proof: the executor's window (`executor._TRIED_AFTER`, partial
  index `merge_request_tried` in its order, no sort) at the start and in the middle, and the proof of one window
  (`executor._TRIED_PROVEN`, `TRIED_WINDOW` IDs);
- 10,000 stored approvals of ONE key whose signature the database could not read (`parsed` false) beside 50,000 read
  ones of 500 other keys: the approval reads at most `approvals.UNPARSED_BOUND` + 1 of them (`approvals._UNPARSED`) and
  refuses the key beyond the bound (`approvals._used_unparsed`), so its work stays bounded; for a key without such
  rows, the usual case, it reads by an index that begins with the key (partial index `release_gesture_unparsed`).

The cost of the gesture migration (`20261230080000_release_gesture`) is printed, not bounded: its parse of 10,000 stored
signatures (`hub.release_gesture_r`) in one statement, which is how long it holds the approval tables
(`SHARE ROW EXCLUSIVE` of its triggers) at that many rows. Each of `CALLS` calls of every statement stays below
`BOUND_SECONDS` (ADR-4525); the 99th percentile and the median are printed only as an aid."""

from __future__ import annotations

import secrets
import struct
import time
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

import psycopg
import pytest

from agent_hub.deploy import sshsig
from agent_hub.merging import executor, requests
from agent_hub.release import approvals
from tests.platform.hub.autofix.test_autofix_timing import BOUND_SECONDS, figures
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.merging.test_waiting_timing import V7, _plan
from tests.platform.hub.quiet import quiet

ORG = UUID("01a2c47a-0000-7000-8000-00000000b001")
NOW = datetime(2026, 12, 30, 12, tzinfo=UTC)
CALLS = 50
TRIED = 50_000
UNPARSED = 10_000
PARSED = 50_000
SIGNATURES = 10_000
FINGERPRINT = "SHA256:" + "A" * 43
USUAL = "SHA256:" + "B" * 42 + "1"
"""A key with 100 stored approvals, all of them read by the database (`PARSED` of 500 keys): the usual case."""
HEAD = "a" * 40
_COLUMNS = (
    "id, org_id, wg_id, repo, number, base, head_sha, actor_kind, actor_id, origin, grant_id, policy_version,"
    " idempotency_key, state"
)
VOLUME = f"""
INSERT INTO hub.merge_request ({_COLUMNS}, merge_sha, created_at, updated_at, ended_at)
SELECT {V7}, %(org)s, {V7}, 'dfxswiss/onepull', 7, 'develop',
  CASE WHEN n %% 50 = 0 THEN %(head)s ELSE lpad(to_hex(n), 40, 'b') END, 'user', {V7}, 'api', {V7}, 'v1',
  'one-pull-' || n, 'merged', repeat('c', 40), %(now)s - make_interval(secs => n), %(now)s, %(now)s
  FROM generate_series(1, 499) n;
INSERT INTO hub.merge_request ({_COLUMNS}, created_at, updated_at, ended_at)
SELECT {V7}, %(org)s, {V7}, 'dfxswiss/onepull', 7, 'develop', %(head)s, 'user', {V7}, 'api', {V7}, 'v1',
  'one-pull-' || n, 'refused', %(now)s - make_interval(secs => n), %(now)s, %(now)s FROM generate_series(500, 999) n;
INSERT INTO hub.merge_request ({_COLUMNS}, created_at, updated_at)
SELECT {V7}, %(org)s, {V7}, 'dfxswiss/onepull', 7, 'develop', %(head)s, 'user', {V7}, 'api', {V7}, 'v1',
  'one-pull-live', 'queued', %(now)s, %(now)s;
INSERT INTO hub.merge_request ({_COLUMNS}, reason, attempts, created_at, updated_at)
SELECT {V7}, %(org)s, {V7}, 'dfxswiss/tried', n, 't-' || (n %% 100), repeat('a', 40), 'user', {V7}, 'api', {V7}, 'v1',
  'tried-key-' || n, 'queued', 'lease_expired', 1, %(now)s - make_interval(secs => n), %(now)s
  FROM generate_series(1, {TRIED}) n;
INSERT INTO hub.release_gesture (fingerprint, gesture, approval_id, org_id, wg_id, at, parsed)
SELECT %(fingerprint)s, sha256(convert_to('unparsed ' || n, 'UTF8')), gen_random_uuid(), %(org)s, %(org)s, %(now)s,
  false FROM generate_series(1, {UNPARSED}) n;
INSERT INTO hub.release_gesture (fingerprint, gesture, approval_id, org_id, wg_id, at)
SELECT 'SHA256:' || lpad(to_hex(n %% 500), 43, 'B'), sha256(convert_to('parsed ' || n, 'UTF8')), gen_random_uuid(),
  %(org)s, %(org)s, %(now)s FROM generate_series(1, {PARSED}) n
"""


def _string(data: bytes) -> bytes:
    return struct.pack(">I", len(data)) + data


def _signed() -> str:
    """An armored SSHSIG of a WebAuthn assertion as the hub stores it, with a new `r`: what the migration parses."""
    r, s = b"\x00" + secrets.token_bytes(32), secrets.token_bytes(32)
    inner = _string(sshsig.WEBAUTHN_SK) + _string(_string(r) + _string(s)) + b"\x05" + b"\x00\x00\x00\x01"
    inner += _string(b"https://agent.example") + _string(b'{"type":"webauthn.get"}' * 8) + _string(b"")
    head = sshsig.MAGIC + struct.pack(">I", sshsig.VERSION) + _string(secrets.token_bytes(120))
    blob = head + _string(sshsig.NS_PROPOSAL.encode()) + _string(b"") + _string(b"sha512") + _string(inner)
    return sshsig.armor(blob)


def _measured(writer: psycopg.Connection[Any], statements: dict[str, tuple[str, Any]]) -> dict[str, list[float]]:
    measured: dict[str, list[float]] = {}
    for name, (sql, params) in statements.items():
        durations = []
        for _ in range(CALLS):
            with writer.transaction(force_rollback=True):
                started = time.perf_counter()
                writer.execute(sql, params).fetchall()
                durations.append(time.perf_counter() - started)
        measured[name] = durations
        print("ms max/p99/median", name, [round(value, 1) for value in figures(durations)])
    return measured


@pytest.mark.timing
def test_the_statements_without_a_bound_stay_below_the_default_maximum_at_volume(
    owner: psycopg.Connection[Any], writer: psycopg.Connection[Any], migrated_db: HubDatabase
) -> None:
    for statement in VOLUME.split(";"):
        owner.execute(statement, {"org": ORG, "now": NOW, "head": HEAD, "fingerprint": FINGERPRINT})
    quiet(migrated_db, "hub.merge_request", "hub.release_gesture")
    tried = owner.execute(
        "SELECT id, created_at FROM hub.merge_request WHERE repo = 'dfxswiss/tried' ORDER BY created_at, id"
    ).fetchall()
    middle = tried[TRIED // 2]
    window = [row[0] for row in tried[: executor.TRIED_WINDOW]]
    pull = (ORG, "dfxswiss/onepull", 7)
    statements: dict[str, tuple[str, Any]] = {
        "requests._MERGED_AT (1,000 requests of one pull)": (requests._MERGED_AT, (*pull, HEAD)),
        "requests._LIVE_LOCK (1,000 requests of one pull)": (requests._LIVE_LOCK, pull),
        "requests._PROVEN_WAITING (1,000 requests of one pull)": (requests._PROVEN_WAITING, pull),
        "executor._TRIED_AFTER (start of 50,000 tried)": (
            executor._TRIED_AFTER,
            {"at": executor._TRIED_START[0], "id": executor._TRIED_START[1], "window": executor.TRIED_WINDOW},
        ),
        "executor._TRIED_AFTER (middle of 50,000 tried)": (
            executor._TRIED_AFTER,
            {"at": middle[1], "id": middle[0], "window": executor.TRIED_WINDOW},
        ),
        "executor._TRIED_PROVEN (a window of 50,000 tried)": (
            executor._TRIED_PROVEN,
            {"ids": window, "limit": executor.BASES_PER_PASS},
        ),
        "approvals._UNPARSED (10,000 unread of one key)": (
            approvals._UNPARSED,
            (FINGERPRINT, approvals.UNPARSED_BOUND + 1),
        ),
        "approvals._UNPARSED (a key without unread, 60,000 stored)": (
            approvals._UNPARSED,
            (USUAL, approvals.UNPARSED_BOUND + 1),
        ),
    }
    with writer.transaction(force_rollback=True):  # what each finds
        found = writer.execute(*statements["requests._MERGED_AT (1,000 requests of one pull)"]).fetchall()
        assert [(row[6], row[14]) for row in found] == [(HEAD, "merged")]
        assert len(writer.execute(*statements["executor._TRIED_AFTER (middle of 50,000 tried)"]).fetchall()) == 200
        assert writer.execute(*statements["executor._TRIED_PROVEN (a window of 50,000 tried)"]).fetchall() == []
        unread = writer.execute(*statements["approvals._UNPARSED (10,000 unread of one key)"]).fetchall()
        assert len(unread) == approvals.UNPARSED_BOUND + 1
        usual = statements["approvals._UNPARSED (a key without unread, 60,000 stored)"]
        assert writer.execute(*usual).fetchall() == []
    for name, (sql, params) in statements.items():
        nodes = _plan(writer, sql, params)
        print("plan", name, sorted({str(node.get("Index Name")) for node in nodes if node.get("Index Name")}))
        if name == "approvals._UNPARSED (10,000 unread of one key)":
            continue  # every row qualifies, so any read stops after the bound (`LIMIT`): the time below bounds it
        scans = [node for node in nodes if node["Node Type"] == "Seq Scan"]
        whole = [node for node in scans if node.get("Relation Name") in ("merge_request", "release_gesture")]
        assert whole == [], (name, nodes)
        if name.startswith("executor._TRIED_AFTER"):  # the index gives the order: the read stops after the window
            assert "merge_request_tried" in {node.get("Index Name") for node in nodes}, (name, nodes)
            assert [node for node in nodes if node["Node Type"] == "Sort"] == [], (name, nodes)
        if name.startswith("approvals._UNPARSED"):  # the key's rows alone, by an index that begins with the key
            gesture = {str(node.get("Index Name")) for node in nodes if node.get("Index Name")}
            gesture = {index for index in gesture if index.startswith("release_gesture")}
            assert gesture, (name, nodes)
            assert gesture <= {"release_gesture_unparsed", "release_gesture_pkey"}, (name, nodes)
    measured = _measured(writer, statements)
    durations = []
    for _ in range(CALLS):  # the whole check of an approval, its parse of the stored texts included
        with writer.transaction(force_rollback=True):
            started = time.perf_counter()
            assert approvals._used_unparsed(writer, FINGERPRINT, bytes(32))  # beyond the bound: used
            durations.append(time.perf_counter() - started)
    measured["approvals._used_unparsed (10,000 unread of one key)"] = durations
    print("ms max/p99/median approvals._used_unparsed", [round(value, 1) for value in figures(durations)])
    texts = [_signed() for _ in range(SIGNATURES)]
    with owner.transaction(force_rollback=True):  # the migration's parse of every stored approval, in one statement
        owner.execute("CREATE TEMPORARY TABLE stored_signature (signature text) ON COMMIT DROP")
        owner.execute("INSERT INTO stored_signature SELECT unnest(%s::text[])", (texts,))
        started = time.perf_counter()
        [(parsed,)] = owner.execute(
            "SELECT count(*) FILTER (WHERE hub.release_gesture_r(signature) IS NOT NULL) FROM stored_signature"
        ).fetchall()
        took = time.perf_counter() - started
    print(f"migration 20261230080000_release_gesture: {SIGNATURES} signatures parsed in {took * 1000:.0f} ms")
    assert parsed == SIGNATURES
    over = {
        name: [round(value * 1000, 1) for value in durations if value >= BOUND_SECONDS]
        for name, durations in measured.items()
    }
    assert not any(over.values()), {name: found for name, found in over.items() if found}
