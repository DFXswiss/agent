"""The memory of `agent-hub export`, `agent-hub audit verify` and `agent-hub restore` is bounded (HOT-27, HOT-36).

The commands run as their own process, as in operation, on a database with large data: 2000 events of 1 MiB
ciphertext each (2 GiB, more than any fixed block of rows can hold within the limit), an audit chain of 100 000
rows with large details, orgs with 20 000 and 200 000 events (the memory must not grow with the number of events), and
an org with context checkpoints of 2 MiB chunks and signed events that is exported and restored (HOT-36: the export
of a grown org ran out of a 4 GiB limit), and the split form of a backup on the large chain and the large events. The
peak resident memory of the process (what the OOM killer of a container
counts) must stay below `PEAK_LIMIT`, which is far below the data each command reads. The child reports `VmHWM` of
`/proc/self/status`: the peak of its own program only. `ru_maxrss` is no measure here, because on Linux it keeps the
peak of the parent across `exec` (a pytest worker after thousands of tests). The child gets only the hub's
environment, so it runs the command alone (without the test's coverage tracer).
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import uuid
from collections.abc import Mapping
from datetime import timedelta
from pathlib import Path
from typing import Any, cast

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from psycopg.types.json import Jsonb

from agent_core.signing import b64url_decode
from agent_hub.audit.chain import AuditRow, audit_hash
from agent_hub.backup.export import HUB_WIDE_NAME, org_file_name, signed_text
from agent_hub.config import load_config
from agent_hub.crypto import event as event_format
from agent_hub.crypto.encoding import b64u_decode, body_json, canonical, format_time, parse_time
from agent_hub.db.migrate import OWNER_VARIABLE
from tests.platform.hub import statement_budget
from tests.platform.hub.backup.support import Estate
from tests.platform.hub.conftest import FIXED_NOW, HubDatabase, hub_environ
from tests.platform.hub.orgs.support import new_id

MIB = 1024 * 1024
PEAK_LIMIT = 256 * MIB
EVENTS = 2000
EVENT_CT = MIB
AUDIT_ROWS = 100_000
DETAIL_KEYS = 16
CHUNK = 4 * MIB
TRAILER_ROOM = MIB
TIMEOUT_SECONDS = 900
FEW_EVENTS = 20_000
MANY_EVENTS = 200_000
SMALL_CT = 512
GROWTH_LIMIT = 16 * MIB
"""How much more memory ten times the events may take (noise of the allocator, not data)."""
CONTEXT_CHUNKS = 400
CONTEXT_CT = 2 * MIB
"""The chunk size of a context checkpoint (`agent_hub.crypto.context.CHUNK_BYTES`)."""
SIGNED_EVENTS = 20_000
CHILD = """
import resource, sys
from agent_hub.cli import main
code = main(sys.argv[1:])
sys.stdout.flush()
try:
    with open("/proc/self/status") as status:
        peak = next(int(line.split()[1]) * 1024 for line in status if line.startswith("VmHWM:"))
except OSError:  # no procfs (macOS): ru_maxrss counts bytes there
    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
print(f"peak {peak}", file=sys.stderr)
sys.exit(code)
"""


def child(database: HubDatabase, *args: str, extra: Mapping[str, str] | None = None) -> subprocess.Popen[bytes]:
    """`agent-hub <args>` as its own process with the hub's environment only; it reports its peak memory."""
    environ = {"PATH": os.environ.get("PATH", ""), **hub_environ(database), **(extra or {})}
    return subprocess.Popen(
        [sys.executable, "-c", CHILD, *args], stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=environ
    )


def peak_bytes(stderr: bytes) -> int:
    """The peak resident memory the child reported, in bytes; every slow statement of the child fails the test."""
    statement_budget.fail_on_slow_statements(stderr)
    found = [line for line in stderr.decode().splitlines() if line.startswith("peak ")]
    assert len(found) == 1, stderr
    return int(found[0].split()[1])


def fill_events(database: HubDatabase, events: int = EVENTS, event_ct: int = EVENT_CT) -> str:
    """An org with `events` events of `event_ct` bytes of ciphertext each (distinct per row, built by the server)."""
    org, author = uuid.uuid4(), uuid.uuid4()
    with database.admin() as admin:
        admin.execute(
            "INSERT INTO hub.org (id, private, default_wg, created_by, created_at, log_head_seq, log_head_hash)"
            " VALUES (%s, false, %s, %s, %s, 0, %s)",
            (org, uuid.uuid4(), author, FIXED_NOW, "0" * 64),
        )
        admin.execute(
            "INSERT INTO hub.event (scope_id, scope_seq, id, scope, org_id, author_id, author_kind, kind, ref, epoch,"
            " ts, lh, header_text, ct, sig, size, received_at)"
            " SELECT %(org)s, g, gen_random_uuid(), 'org', %(org)s, %(author)s, 'user', 'test', 'r', 1, %(now)s, 0,"
            " '{}', decode(repeat(md5(g::text), %(repeat)s), 'hex'), decode(repeat('00', 64), 'hex'), %(size)s,"
            " %(now)s FROM generate_series(1, %(events)s) AS g",
            {
                "org": org,
                "author": author,
                "now": FIXED_NOW,
                "repeat": event_ct // 16,
                "size": event_ct,
                "events": events,
            },
        )
        stored = admin.execute("SELECT count(*), sum(octet_length(ct)) FROM hub.event WHERE org_id = %s", (org,))
        assert stored.fetchone() == (events, events * event_ct)
    return str(org)


def read_export(stream: Any) -> tuple[int, bytes, str]:
    """Read the export from a pipe while it is written: its length, its trailer line and the SHA-256 of the bytes
    before the trailer (only the last chunks are held)."""
    digest, held, total = hashlib.sha256(), b"", 0
    while chunk := stream.read(CHUNK):
        total += len(chunk)
        held += chunk
        if len(held) > 2 * TRAILER_ROOM:
            digest.update(held[:-TRAILER_ROOM])
            held = held[-TRAILER_ROOM:]
    cut = held.rindex(b"\n", 0, len(held) - 1) + 1
    digest.update(held[:cut])
    return total, held[cut:], digest.hexdigest()


def test_export_of_large_rows_stays_within_a_fixed_memory_limit(migrated_db: HubDatabase) -> None:
    org = fill_events(migrated_db)
    process = child(migrated_db, "export", "--org", org)
    assert process.stdout is not None
    assert process.stderr is not None
    total, trailer_line, digest = read_export(process.stdout)
    stderr = process.stderr.read()
    assert process.wait(timeout=TIMEOUT_SECONDS) == 0, stderr
    trailer = json.loads(trailer_line)
    assert trailer["sha256"] == digest
    assert trailer["rows"] >= EVENTS
    signer = load_config(hub_environ(migrated_db)).signer()
    signature = b64url_decode(trailer["signature"])
    assert signature is not None
    text = signed_text(signer.key_id, org, trailer["rows"], digest)
    Ed25519PublicKey.from_public_bytes(signer.public_key).verify(signature, text)
    assert total > EVENTS * EVENT_CT * 4 // 3  # every ciphertext went through, as b64u
    peak = peak_bytes(stderr)
    assert peak < PEAK_LIMIT, f"peak {peak // MIB} MiB"


def export_peak(database: HubDatabase, org: str) -> tuple[int, int]:
    """Export `org` to a pipe; the rows of the file and the peak memory of the exporting process."""
    process = child(database, "export", "--org", org)
    assert process.stdout is not None
    assert process.stderr is not None
    _total, trailer_line, digest = read_export(process.stdout)
    stderr = process.stderr.read()
    assert process.wait(timeout=TIMEOUT_SECONDS) == 0, stderr
    trailer = json.loads(trailer_line)
    assert trailer["sha256"] == digest
    return int(trailer["rows"]), peak_bytes(stderr)


def test_export_memory_does_not_grow_with_the_number_of_events(migrated_db: HubDatabase) -> None:
    """HOT-36: ten times the events, the same memory - the export holds one block, never the org."""
    few_rows, few = export_peak(migrated_db, fill_events(migrated_db, FEW_EVENTS, SMALL_CT))
    many_rows, many = export_peak(migrated_db, fill_events(migrated_db, MANY_EVENTS, SMALL_CT))
    assert few_rows >= FEW_EVENTS
    assert many_rows >= MANY_EVENTS
    assert many < PEAK_LIMIT, f"peak {many // MIB} MiB"
    assert many - few < GROWTH_LIMIT, f"peak {few // MIB} MiB with {FEW_EVENTS}, {many // MIB} MiB with {MANY_EVENTS}"


def add_context(estate: Estate, chunks: int, chunk_ct: int) -> None:
    """Context checkpoint chunks of `chunk_ct` bytes (the size of a real chunk) on the estate's context object, as
    they make up most of a grown hub (HOT-36)."""
    with estate.hub.pool.connection() as connection:
        connection.execute(
            "INSERT INTO hub.context_chunk (object_id, chunk_index, ct, sha256)"
            " SELECT o.id, g, decode(repeat(md5(g::text), %(repeat)s), 'hex'), sha256(g::text::bytea)"
            " FROM hub.context_object o CROSS JOIN generate_series(1, %(chunks)s) AS g WHERE o.org_id = %(org)s",
            {"repeat": chunk_ct // 16, "chunks": chunks, "org": estate.org},
        )


def add_events(estate: Estate, count: int) -> None:
    """`count` sealed and signed prompt events of the writer in the scene's workgroup, stored as the event store stores
    them (`agent_hub.events.store`), so a restore verifies every one."""
    scene, draft, wg = estate.scene, estate.scene.draft, estate.scene.wg
    key, now = draft.key("wg", wg, 1), estate.hub.clock()
    columns = (
        "scope_id, scope_seq, id, scope, org_id, wg_id, task_id, session_id, author_id, author_kind, kind, ref, epoch,"
        " ts, lh, header_text, ct, sig, size, received_at"
    )
    with estate.hub.pool.connection() as connection, connection.transaction():
        found = connection.execute("SELECT seq FROM hub.scope_head WHERE scope_id = %s FOR UPDATE", (wg,)).fetchone()
        head = int(found[0]) if found else 0
        with connection.cursor() as cursor, cursor.copy(f"COPY hub.event ({columns}) FROM STDIN") as copy:
            for number in range(1, count + 1):
                fields = event_format.new_header(
                    id=new_id(),
                    org=draft.id,
                    scope="wg",
                    scope_id=wg,
                    epoch=1,
                    author=scene.writer.id,
                    kind="prompt",
                    ts=format_time(now),
                    lh=len(draft.entries) - 1,
                    wg=wg,
                    task=estate.task,
                )
                sealed = event_format.seal_event(key, fields, body_json({"text": "x" * 200}), scene.writer.identity.sig)
                header = cast(dict[str, Any], sealed["header"])
                ct = b64u_decode(cast(str, sealed["ct"]))
                copy.write_row(
                    (
                        wg,
                        head + number,
                        header["id"],
                        "wg",
                        header["org"],
                        wg,
                        estate.task,
                        None,
                        scene.writer.id,
                        "user",
                        "prompt",
                        header["ref"],
                        1,
                        parse_time(header["ts"]),
                        header["lh"],
                        canonical(header).decode("ascii"),
                        ct,
                        b64u_decode(cast(str, sealed["sig"])),
                        len(ct),
                        now,
                    )
                )
        connection.execute(
            "INSERT INTO hub.scope_head (scope_id, scope, seq) VALUES (%s, 'wg', %s)"
            " ON CONFLICT (scope_id) DO UPDATE SET seq = EXCLUDED.seq",
            (wg, head + count),
        )


def run_peak(process: subprocess.Popen[bytes]) -> tuple[str, int]:
    """The output of a finished child and its peak memory."""
    stdout, stderr = process.communicate(timeout=TIMEOUT_SECONDS)
    assert process.returncode == 0, stderr
    return stdout.decode(), peak_bytes(stderr)


@pytest.fixture
def grown(estate: Estate) -> Estate:
    """The estate grown by context checkpoints and signed events: test data written straight into the tables, outside
    any request and job of the hub and before the measured export and restore, so its bulk statements are fixture
    setup - reported with the test, never hidden (`tests/platform/hub/statement_budget.py`)."""
    with statement_budget.fixture_setup("grown"):
        add_context(estate, CONTEXT_CHUNKS, CONTEXT_CT)
        add_events(estate, SIGNED_EVENTS)
    return estate


def test_export_and_restore_of_a_grown_org_stay_within_a_fixed_memory_limit(
    grown: Estate, migrated_db: HubDatabase, target: HubDatabase, tmp_path: Path
) -> None:
    """HOT-36: the org of the estate grown by context checkpoints (2 MiB chunks, several times the limit) and signed
    events is exported to files and restored from them into an empty hub, each as its own process; neither holds an
    org, a file or a table."""
    estate = grown
    files = [tmp_path / "org.jsonl", tmp_path / "other.jsonl"]
    peaks = []
    for org, path in zip((estate.org, estate.other_org), files, strict=True):
        output, peak = run_peak(child(migrated_db, "export", "--org", org, "--out", str(path)))
        assert output.startswith("exported ")
        peaks.append(peak)
    assert files[0].stat().st_size > CONTEXT_CHUNKS * CONTEXT_CT * 4 // 3  # every chunk went through, as b64u
    restore_args = [arg for path in files for arg in ("--in", str(path))]
    output, peak = run_peak(child(target, "restore", *restore_args, extra={OWNER_VARIABLE: target.owner_url}))
    assert output.startswith("restored ")
    peaks.append(peak)
    with target.admin() as admin:
        restored = admin.execute("SELECT count(*), sum(octet_length(ct)) FROM hub.context_chunk").fetchone()
        events = admin.execute("SELECT count(*) FROM hub.event WHERE kind = 'prompt'").fetchone()
    assert restored is not None
    assert restored[0] > CONTEXT_CHUNKS
    assert restored[1] >= CONTEXT_CHUNKS * CONTEXT_CT
    assert events is not None
    assert events[0] > SIGNED_EVENTS
    assert max(peaks) < PEAK_LIMIT, f"peaks {[peak // MIB for peak in peaks]} MiB (export, export, restore)"


def fill_audit(database: HubDatabase) -> str:
    """A valid audit chain of `AUDIT_ROWS` rows with `DETAIL_KEYS` details of 250 characters each; its head hash."""
    prev: str | None = None
    columns = "seq, at, actor_kind, action, result, detail, prev_hash, hash"
    with (
        database.admin() as admin,
        admin.cursor() as cursor,
        cursor.copy(f"COPY hub.audit ({columns}) FROM STDIN") as copy,
    ):
        for seq in range(1, AUDIT_ROWS + 1):
            detail = {f"k{key:02d}": f"{seq:010d}{key:02d}".ljust(250, "x") for key in range(DETAIL_KEYS)}
            at = FIXED_NOW + timedelta(milliseconds=seq)
            row = AuditRow(at=at, actor_kind="hub", action="read.me", result="ok", detail=detail)
            digest = audit_hash(seq, row, prev)
            copy.write_row((seq, row.at, row.actor_kind, row.action, row.result, Jsonb(detail), prev, digest))
            prev = digest
    assert prev is not None
    return prev


def test_split_backup_of_a_large_chain_and_large_rows_stays_within_a_fixed_memory_limit(
    migrated_db: HubDatabase, tmp_path: Path
) -> None:
    """The split form (`agent-hub export --split`) writes the large audit chain into the hub-wide file and the 2 GiB of
    large events into the org's file, in one snapshot and one process; it holds one block, never a file or a table."""
    head = fill_audit(migrated_db)
    org = fill_events(migrated_db)
    out = tmp_path / "exports"
    output, peak = run_peak(child(migrated_db, "export", "--split", "--out-dir", str(out)))
    counts = {line.split()[1]: int(line.split()[2]) for line in output.splitlines()}
    assert counts[HUB_WIDE_NAME] >= AUDIT_ROWS
    assert counts[org_file_name(uuid.UUID(org))] >= EVENTS
    with (out / HUB_WIDE_NAME).open("rb") as shared:
        assert json.loads(shared.readline())["audit_head"] == {"seq": AUDIT_ROWS, "hash": head}
    assert (out / org_file_name(uuid.UUID(org))).stat().st_size > EVENTS * EVENT_CT * 4 // 3  # every ciphertext, b64u
    assert peak < PEAK_LIMIT, f"peak {peak // MIB} MiB"


def test_audit_verify_of_a_large_chain_stays_within_a_fixed_memory_limit(migrated_db: HubDatabase) -> None:
    head = fill_audit(migrated_db)
    process = child(migrated_db, "audit", "verify")
    stdout, stderr = process.communicate(timeout=TIMEOUT_SECONDS)
    assert process.returncode == 0, stderr
    assert json.loads(stdout) == {
        "ok": True,
        "head": {"seq": AUDIT_ROWS, "hash": head},
        "checkpoint": None,
        "proof": "full",
        "anchor": None,
    }
    peak = peak_bytes(stderr)
    assert peak < PEAK_LIMIT, f"peak {peak // MIB} MiB"
