"""E-93 writer wrapper for the merge executor.

Wraps the real AppWriter so that:
- Writes (merge, enqueue, dequeue) pass through to the real writer unchanged.
- Reads (merged_at, queued) go to the Agent DB instead of GitHub.

This is used by the executor when the feature switch `e93_agent_db_authority` is on.
The executor's code does not change; only the writer it uses changes.
"""

from __future__ import annotations

from agent_hub.e93_merge_confirm import DBMergeConfirmation, db_merged_at_sync, db_queued
from agent_hub.merging.policy import Pinned, Writer, Written


class E93WriterWrapper:
    """Wraps a real Writer, replacing GitHub reads with Agent DB reads.

    Writes pass through unchanged. Reads (merged_at, queued) come from the DB.
    dequeue is attempted via the real writer but confirmed via DB.
    """

    def __init__(self, real_writer: Writer, db: DBMergeConfirmation) -> None:
        self._real = real_writer
        self._db = db

    def available(self) -> bool:
        return self._real.available()

    def organizations(self) -> frozenset[str] | None:
        return getattr(self._real, "organizations", lambda: None)()

    # -- writes pass through to the real writer --

    def merge(self, request: Pinned, method: str) -> Written:
        """Merge write passes through to the real writer."""
        return self._real.merge(request, method)

    def dequeue(self, request: Pinned) -> bool:
        """Dequeue write passes through; confirm from DB."""
        # Try the real dequeue (central write only)
        result = self._real.dequeue(request)
        # Also check DB state
        db_result = self._db.dequeue(request)
        return result or db_result

    # -- reads come from the Agent DB (E-93 point 8) --

    def merged_at(self, request: Pinned) -> str | None:
        """Read merge confirmation from the Agent DB, NOT from GitHub.

        E-93 point 8: success is confirmed only by independently synced DB evidence.
        """
        return self._db.merged_at(request)

    def queued(self, request: Pinned) -> bool:
        """Read merge queue state from the Agent DB, NOT from GitHub."""
        return self._db.queued(request)