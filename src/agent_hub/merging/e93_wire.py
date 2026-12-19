"""E-93 wiring for the merge executor.

When the feature switch `e93_agent_db_authority` is on, the executor's writer
is wrapped with E93WriterWrapper, which replaces GitHub reads with Agent DB reads.

Import and call `wire_e93` from `merging/jobs.py` after the writer is wired.
"""

from __future__ import annotations

import logging

from agent_hub.features import E93_AGENT_DB_AUTHORITY
from agent_hub.merging.e93_writer import E93WriterWrapper
from agent_hub.merging.policy import configure, writer as current_writer

LOG = logging.getLogger("agent_hub.merging.e93")


def wire_e93(context: object) -> bool:
    """Wrap the executor's writer with E-93 DB confirmation.

    Must be called after the writer is wired (tokens are available).
    Returns True when the E-93 wrapper is active.
    """
    if not getattr(context, "config", None):
        return False
    if not context.config.features.enabled(E93_AGENT_DB_AUTHORITY):
        return False

    real_writer = current_writer()
    if real_writer is None:
        return False
    if not real_writer.available():
        LOG.info("E-93: writer not yet available; will wrap when ready")
        return False

    from agent_hub.e93_merge_confirm import DBMergeConfirmation
    from agent_hub.merging.policy import configure as set_writer

    # Get the pool from the context
    pool = getattr(context, "pool", None)
    if pool is None:
        LOG.warning("E-93: no pool on context; cannot wrap writer")
        return False

    db = DBMergeConfirmation(pool)
    wrapped = E93WriterWrapper(real_writer, db)
    set_writer(writer_=wrapped)
    LOG.info("E-93: executor writer wrapped with DB confirmation")
    return True