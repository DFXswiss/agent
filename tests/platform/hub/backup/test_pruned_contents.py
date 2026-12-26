"""U-HUB-backup (pruned event contents): after the cleanup class `event-contents-2026-12` (the owner's decision of
2026-12-15, ADR-111 addendum 2026-12-15 on event contents) the export of the org restores - every kept event passes its
signature check (E4) and the gaps are exactly those `event_pruned` accounts for -, and the placeholders travel with the
export."""

from __future__ import annotations

from agent_hub.storage import contents, expired
from agent_hub.storage.counts import Pruned
from tests.platform.hub.backup.support import Estate
from tests.platform.hub.backup.test_restore import run
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.orgs.support import new_id

SIZE = contents.CAP_BYTES + 1


def stored_before_the_cutoff(estate: Estate, kind: str) -> None:
    """An event of `kind` an older runner stored before 2026-12-14 with a sealed content above the cap: the next seq
    of the session's scope, its header facts those of the session's newest event, `SIZE` bytes of content it never
    had a valid signature for (so a restore that still found it would fail)."""
    with estate.hub.pool.connection() as connection, connection.transaction():
        connection.execute(
            "WITH newest AS (SELECT * FROM hub.event WHERE session_id = %(session)s ORDER BY scope_seq DESC LIMIT 1),"
            " head AS (UPDATE hub.scope_head h SET seq = h.seq + 1 FROM newest n WHERE h.scope_id = n.scope_id"
            " RETURNING h.seq)"
            " INSERT INTO hub.event (scope_id, scope_seq, id, scope, org_id, wg_id, task_id, session_id, author_id,"
            " author_kind, kind, ref, epoch, ts, lh, header_text, ct, sig, size, received_at)"
            " SELECT n.scope_id, head.seq, %(id)s, n.scope, n.org_id, n.wg_id, n.task_id, n.session_id, n.author_id,"
            " n.author_kind, %(kind)s, n.ref, n.epoch, n.ts, n.lh, n.header_text, %(ct)s, n.sig, %(size)s,"
            " n.received_at FROM newest n, head",
            {"session": estate.session, "id": new_id(), "kind": kind, "ct": bytes(SIZE), "size": SIZE},
        )


def test_the_export_restores_after_the_cleanup(estate: Estate, target: HubDatabase) -> None:
    for kind in ("operation.result", "workvm.run"):
        stored_before_the_cutoff(estate, kind)
    assert not run(target, [estate.export()]).startswith("restored ")  # the forged contents fail the signature check
    assert contents.prune_all(estate.hub.pool, estate.hub.clock()) == Pruned(2, 2 * SIZE)
    assert run(target, [estate.export()]).startswith("restored ")
    with target.admin() as admin:
        rows = admin.execute("SELECT kind, reason FROM hub.event_removed ORDER BY scope_seq").fetchall()
    # the estate's own placeholder (`Estate._stored_content`) first, then the two of this test
    assert rows == [
        ("operation.result", "cleanup-2026-12"),
        ("operation.result", "cleanup-2026-12"),
        ("workvm.run", "cleanup-2026-12"),
    ]


def test_the_export_restores_after_the_retention(estate: Estate, target: HubDatabase) -> None:
    """The hook and read records of ADR-3022: the retention leaves no placeholder, and the gap is accounted for."""
    stored_before_the_cutoff(estate, "session.hook")
    with estate.hub.pool.connection() as connection, connection.transaction():
        connection.execute(
            "INSERT INTO hub.event_audit_cover (scope_id, covered_seq) SELECT scope_id, seq FROM hub.scope_head"
            " ON CONFLICT (scope_id) DO UPDATE SET covered_seq = EXCLUDED.covered_seq"
        )
    assert not run(target, [estate.export()]).startswith("restored ")
    assert expired.prune(estate.hub.pool, estate.hub.clock()).events >= 1
    assert run(target, [estate.export()]).startswith("restored ")
