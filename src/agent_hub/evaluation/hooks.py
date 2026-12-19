"""E-93 evaluation hooks: trigger immediate evaluation when the central sync writes.

Hooks into `agent_hub.pulls.store.write_pull` via the DB trigger chain.
The DB trigger `e93_evaluation_changed` fires on core_pull changes and clears
the decision's `current` flag and starvation's `last_assessed_at`.

This module provides:
- `notify_evaluation`: called after the sync writes, sends a PostgreSQL NOTIFY
  that the evaluation job listens for, triggering immediate re-evaluation
  of the changed PR (E-93 point 5: prompt event-driven updates).

The evaluation job's listener picks up the notification and calls `evaluate_single`.
"""

from __future__ import annotations

import asyncio
import logging

LOG = logging.getLogger("agent_hub.evaluation.hooks")

EVALUATION_CHANNEL = "e93_evaluation_changed"


async def notify_changed(cur, repo_id: str, number: int) -> None:
    """Send a PostgreSQL NOTIFY when a pull request's relevant data changed.

    The evaluation job listens on EVALUATION_CHANNEL and re-evaluates the PR
    immediately upon receiving the notification.
    """
    await cur.execute(
        f"SELECT pg_catalog.pg_notify('{EVALUATION_CHANNEL}', %s)",
        (f"{repo_id}:{number}",),
    )


def notify_changed_sync(connection, repo_id: str, number: int) -> None:
    """Synchronous version for use in synchronous store write paths.

    Called after write_pull() to trigger immediate evaluation of the changed PR.
    """
    try:
        connection.execute(
            f"SELECT pg_catalog.pg_notify('{EVALUATION_CHANNEL}', %s)",
            (f"{repo_id}:{number}",),
        )
    except Exception:
        # Notification failure must never block the store write
        pass


async def listen_for_changes(pool, evaluate_callback):
    """Listen on the evaluation channel and call evaluate_callback for each event.

    Runs as a background task. Each notification triggers immediate evaluation
    of the changed pull request (E-93 point 5: prompt event-driven updates).

    Args:
        pool: async connection pool
        evaluate_callback: async function(repo_id, number) -> status
    """
    import psycopg

    while True:
        try:
            async with pool.connection() as conn:
                await conn.execute(f"LISTEN {EVALUATION_CHANNEL}")
                async for notification in conn.notifies():
                    payload = notification.payload
                    try:
                        repo_id_str, number_str = payload.split(":", 1)
                        number = int(number_str)
                        LOG.debug("evaluation triggered by change: %s", payload)
                        await evaluate_callback(repo_id_str, number)
                    except (ValueError, AttributeError):
                        LOG.warning("invalid evaluation notification: %s", payload)
        except psycopg.Error as e:
            LOG.error("evaluation listener error: %s", e)
            await asyncio.sleep(5)  # back off and retry
        except Exception:
            LOG.exception("evaluation listener crashed, restarting")
            await asyncio.sleep(5)
