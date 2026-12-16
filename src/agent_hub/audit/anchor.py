"""The signed anchor of the audit chain (ADR-063 addendum of 2026-12-15, "Löschen mit neuem Ankerpunkt").

The owner decided on 2026-12-15 that the rows `read.device.pull`, `read.session.get_operation` and
`read.session.get_subagent_result` written before the fixes #1128 and #1019 reached production are removed from the
audit, and that the hub then sets a signed anchor from which `agent-hub audit verify` proves the chain without a gap
again; before the anchor the chain is provable only up to the anchor.

**Which rows** (`REMOVABLE`): an action of the three, written before the release that brought its fix to `main` (the
production hub follows `main`): `read.session.get_operation` and `read.session.get_subagent_result` before
2026-12-14T07:04:42Z (release #1047, the first `main` with #1019), `read.device.pull` before 2026-12-14T23:32:57Z
(release #1152, the first `main` with #1128). On the production hub the fixed code wrote no row before its release
reached `main`, so there no row the fixed code wrote is removed. That holds only for production: on DEV and STG the
fixes arrived earlier with `develop` (#1019 at 2026-12-12T14:31:47Z, #1128 at 2026-12-14T12:54:26Z), so there the same
times would also take rows the fixed code wrote, which the owner's decision does not cover; DEV and STG do not run the
removal, and `agent-hub audit prune-reads --apply` refuses every hub outside production (`agent_hub.audit.cli`). The
same times bound the database function `hub.prune_audit_reads` (migration
`20261215135608_audit_anchor`): the database itself refuses any other row, whoever calls it.

**The anchor** is one row of `hub.audit_anchor`, at most one per hub, written by `agent_hub.audit.prune` in the
transaction that removes the rows. It names the head of the chain when the rows went (`seq`, `hash`; that row stays),
the number of rows kept up to it and the digest of their `(seq, hash)` (`KeptSeal`), the number and the first and
last `seq` of the removed rows, the two cut-off times, and is signed with the hub key over the text

    agent-audit-anchor-v1\\n<hub key id>\\n<seq>\\n<hash>\\n<kept>\\n<kept digest>\\n<removed>\\n<removed first>
    \\n<removed last>\\n<session reads before>\\n<device reads before>\\n<published_at>

(ASCII, one line each, times as `YYYY-MM-DDTHH:MM:SS.mmmZ`).

**Verification** (`verify_anchored`): without an anchor, every row from `seq` 1 (`verify_rows`), as before. With one:

- the anchor's signature verifies under the hub key (`anchor_signature_valid`; a forged or unsigned anchor fails);
- from the anchor on, every row links to the one before and carries its recomputed hash, starting from the anchor's
  hash: the chain is proven without a gap, as before the removal, and any change fails;
- up to the anchor, every kept row carries its recomputed hash and links to its predecessor where that row is kept,
  and the kept rows are exactly those the anchor sealed (their number, the digest, the anchor's row as the last one;
  kept and removed rows make up every `seq` up to the anchor). A missing link is only allowed inside the range of the
  removed rows. This part is provable only up to the anchor: it shows that no kept row changed and none went missing
  since the anchor was signed, not what the removed rows held.
"""

from __future__ import annotations

import hashlib
import itertools
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from types import MappingProxyType
from typing import Any, cast

import psycopg

from agent_core.signing import HubSigner, b64url_decode, b64url_encode
from agent_hub.audit.chain import ChainCheck, StoredAudit, row_verifies, to_millis, verify_rows
from agent_hub.crypto.encoding import format_time
from agent_hub.crypto.errors import CryptoError
from agent_hub.crypto.keys import ed25519_verify

ANCHOR_LABEL = "agent-audit-anchor-v1"
KEPT_LABEL = "agent-audit-kept-v1"
SIGNATURE_BYTES = 64
PUBLIC_KEY_BYTES = 32

SESSION_READS_BEFORE = datetime(2026, 12, 14, 7, 4, 42, tzinfo=UTC)
"""The release #1047 brought #1019 (the 300 s read window for `read.session.<tool>`) to `main`."""
DEVICE_READS_BEFORE = datetime(2026, 12, 14, 23, 32, 57, tzinfo=UTC)
"""The release #1152 brought #1128 (the feed position is no part of the read key of `GET /v1/device/pull`) to `main`."""
REMOVABLE: Mapping[str, datetime] = MappingProxyType(
    {
        "read.device.pull": DEVICE_READS_BEFORE,
        "read.session.get_operation": SESSION_READS_BEFORE,
        "read.session.get_subagent_result": SESSION_READS_BEFORE,
    }
)
"""The actions the owner's decision of 2026-12-15 removes, each with the time before which its rows go."""


@dataclass(frozen=True)
class AuditAnchor:
    """One row of `hub.audit_anchor` (module docstring)."""

    seq: int
    hash: str
    kept: int
    kept_digest: str
    removed: int
    removed_first: int
    removed_last: int
    session_reads_before: datetime
    device_reads_before: datetime
    hub_key_id: str
    published_at: datetime
    signature: bytes = field(repr=False)


def anchor_text(anchor: AuditAnchor) -> bytes:
    """The signed text of the anchor (the signature itself is not part of it)."""
    parts = [
        ANCHOR_LABEL,
        anchor.hub_key_id,
        str(anchor.seq),
        anchor.hash,
        str(anchor.kept),
        anchor.kept_digest,
        str(anchor.removed),
        str(anchor.removed_first),
        str(anchor.removed_last),
        format_time(to_millis(anchor.session_reads_before)),
        format_time(to_millis(anchor.device_reads_before)),
        format_time(to_millis(anchor.published_at)),
    ]
    return "\n".join(parts).encode("ascii")


def sign_anchor(signer: HubSigner, unsigned: AuditAnchor) -> AuditAnchor:
    """`unsigned` with the hub key's ID, its time in whole milliseconds and the hub key's signature."""
    named = replace(unsigned, hub_key_id=signer.key_id, published_at=to_millis(unsigned.published_at), signature=b"")
    # HubSigner.sign returns the canonical b64url text of the 64 signature bytes.
    return replace(named, signature=cast(bytes, b64url_decode(signer.sign(anchor_text(named)))))


def anchor_signature_valid(public_key: bytes, anchor: AuditAnchor) -> bool:
    """Whether the signature verifies under the hub's raw Ed25519 public key; False for any malformed part."""
    if len(public_key) != PUBLIC_KEY_BYTES or len(anchor.signature) != SIGNATURE_BYTES:
        return False
    try:
        ed25519_verify(public_key, anchor.signature, anchor_text(anchor))
    except (ValueError, UnicodeEncodeError, CryptoError):
        return False
    return True


def anchor_valid(anchor: AuditAnchor, hub_key_id: str, public_key: bytes) -> bool:
    """The anchor is the hub key's (its ID) and its signature verifies."""
    return anchor.hub_key_id == hub_key_id and anchor_signature_valid(public_key, anchor)


def anchor_json(anchor: AuditAnchor) -> dict[str, Any]:
    """The anchor as `agent-hub audit verify` and `GET /v1/orgs/{org}/audit/verify` show it."""
    return {
        "hub_key_id": anchor.hub_key_id,
        "seq": anchor.seq,
        "hash": anchor.hash,
        "kept": anchor.kept,
        "kept_digest": anchor.kept_digest,
        "removed": anchor.removed,
        "removed_first": anchor.removed_first,
        "removed_last": anchor.removed_last,
        "session_reads_before": format_time(to_millis(anchor.session_reads_before)),
        "device_reads_before": format_time(to_millis(anchor.device_reads_before)),
        "published_at": format_time(to_millis(anchor.published_at)),
        "signature": b64url_encode(anchor.signature),
    }


_COLUMNS = (
    "seq, hash, kept, kept_digest, removed, removed_first, removed_last, session_reads_before, device_reads_before,"
    " hub_key_id, published_at, signature"
)


def read_anchor(connection: psycopg.Connection[Any]) -> AuditAnchor | None:
    """The anchor of the hub, None when the audit has none."""
    record = connection.execute(f"SELECT {_COLUMNS} FROM hub.audit_anchor ORDER BY seq DESC LIMIT 1").fetchone()
    if record is None:
        return None
    return AuditAnchor(
        seq=int(record[0]),
        hash=str(record[1]),
        kept=int(record[2]),
        kept_digest=str(record[3]),
        removed=int(record[4]),
        removed_first=int(record[5]),
        removed_last=int(record[6]),
        session_reads_before=record[7],
        device_reads_before=record[8],
        hub_key_id=str(record[9]),
        published_at=record[10],
        signature=bytes(record[11]),
    )


def insert_anchor(connection: psycopg.Connection[Any], anchor: AuditAnchor) -> None:
    """Store the signed anchor (the owner role: the writer may only read `hub.audit_anchor`)."""
    connection.execute(
        f"INSERT INTO hub.audit_anchor ({_COLUMNS}) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
        (
            anchor.seq,
            anchor.hash,
            anchor.kept,
            anchor.kept_digest,
            anchor.removed,
            anchor.removed_first,
            anchor.removed_last,
            anchor.session_reads_before,
            anchor.device_reads_before,
            anchor.hub_key_id,
            anchor.published_at,
            anchor.signature,
        ),
    )


def removed_by(anchor: AuditAnchor | None, seq: int) -> bool:
    """Whether `seq` lies in the range of the rows the anchor's removal took (a row there may be missing)."""
    return anchor is not None and anchor.removed_first <= seq <= anchor.removed_last


def removable(stored: StoredAudit) -> bool:
    """Whether the owner's decision of 2026-12-15 removes this row (`REMOVABLE`)."""
    before = REMOVABLE.get(stored.row.action)
    return before is not None and stored.row.at < before


class KeptSeal:
    """The digest of the kept rows up to the anchor: SHA-256 over `agent-audit-kept-v1\\n` and one line
    `<seq> <hash>\\n` per kept row in `seq` order, with their number."""

    def __init__(self) -> None:
        self._digest = hashlib.sha256(f"{KEPT_LABEL}\n".encode("ascii"))
        self.count = 0

    def add(self, stored: StoredAudit) -> None:
        self._digest.update(f"{stored.seq} {stored.hash}\n".encode("ascii"))
        self.count += 1

    def hexdigest(self) -> str:
        return self._digest.hexdigest()


@dataclass
class _Sealed:
    """The check of the rows up to the anchor (module docstring), one row at a time."""

    anchor: AuditAnchor
    seal: KeptSeal = field(default_factory=KeptSeal)
    last_seq: int = 0
    last_hash: str | None = None

    def take(self, stored: StoredAudit) -> bool:
        """Whether the kept row holds (`agent_hub.audit.chain.row_verifies`, the per-row check of every verification):
        its own hash and its link where its predecessor is kept; after a gap, which may lie only inside the removed
        range, its own hash against the link it names."""
        if stored.seq <= self.last_seq:
            return False
        if stored.seq == self.last_seq + 1:
            if not row_verifies(stored, stored.seq, self.last_hash):
                return False
        elif not (
            self.anchor.removed_first <= self.last_seq + 1
            and stored.seq - 1 <= self.anchor.removed_last
            and row_verifies(stored, stored.seq, stored.prev_hash)
        ):
            return False
        self.seal.add(stored)
        self.last_seq, self.last_hash = stored.seq, stored.hash
        return True

    def complete(self) -> bool:
        """The kept rows are exactly the sealed ones, ending with the anchor's row."""
        anchor = self.anchor
        return (
            self.last_seq == anchor.seq
            and self.last_hash == anchor.hash
            and self.seal.count == anchor.kept
            and anchor.kept + anchor.removed == anchor.seq
            and self.seal.hexdigest() == anchor.kept_digest
        )


def verify_anchored(rows: Iterable[StoredAudit], anchor: AuditAnchor | None) -> ChainCheck:
    """Verify every stored row from `seq` 1 in `seq` order against the anchor (module docstring; the signature of the
    anchor is checked apart, `anchor_valid`). `broken_seq` is the anchor's `seq` when the kept rows up to it are not
    the sealed ones."""
    if anchor is None:
        return verify_rows(iter(rows), 1, None)
    sealed = _Sealed(anchor)
    remaining = iter(rows)
    for stored in remaining:
        if stored.seq > anchor.seq:
            if not sealed.complete():
                return ChainCheck(ok=False, head_seq=sealed.last_seq, head_hash=sealed.last_hash, broken_seq=anchor.seq)
            return verify_rows(itertools.chain([stored], remaining), anchor.seq + 1, anchor.hash)
        if not sealed.take(stored):
            return ChainCheck(ok=False, head_seq=sealed.last_seq, head_hash=sealed.last_hash, broken_seq=stored.seq)
    if not sealed.complete():
        return ChainCheck(ok=False, head_seq=sealed.last_seq, head_hash=sealed.last_hash, broken_seq=anchor.seq)
    return ChainCheck(ok=True, head_seq=anchor.seq, head_hash=anchor.hash, broken_seq=None)
