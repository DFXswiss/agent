"""Jobs of the authentication area (ADR-027 section 4: `auth/jobs.py:JOBS`).

- `auth.orphan_registrations` (03-api.md section 4.1, ADR-026): a registration through an invitation that is not
  followed within 24 h by `accept` (org invitation) or a private genesis (platform invitation) - both mark the
  invitation used - is deleted with everything the user stored (the plaintext mirror row of a `telegram_bot` record
  stays, marked removed, `telegram.store.remove_owner`), and the invitation's `registered_user` is reset, so
  the invitation becomes usable again until it expires. A user who meanwhile became an org member (an existing user
  who accepted another invitation, 04-crypto.md section 5.2a), holds a platform role or owns a task is kept.
  Audit: `invite.release` (actor `hub`). `abandon_registration` releases the same way at once, on request of the
  registered user (`DELETE /v1/me/registration`, KOR-22: the new passkey gave no PRF output, so the account could
  not unlock and the registration is withdrawn); actor `user`.
- `auth.ceremony_purge`: ceremonies are deleted one day after their creation (02-data-model.md section 2.1).
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from agent_hub.agents import proofend
from agent_hub.audit.chain import AuditRow, append_audit, wait_audit_lock
from agent_hub.auth.ceremonies import purge_ceremonies
from agent_hub.db.pool import transaction
from agent_hub.errors import HubError
from agent_hub.jobs import Job
from agent_hub.subscriptions import steps
from agent_hub.telegram import store as telegram_store

ORPHAN_SECONDS = 24 * 3600
ORPHAN_INTERVAL_SECONDS = 300.0
PURGE_INTERVAL_SECONDS = 3600.0

AGENT_ROWS = "DELETE FROM hub.agent WHERE user_id = %(user)s RETURNING id"
"""The user's agents: behind the audit lock, and what they left open ends with them (`_release`)."""
# Rows of an orphaned user, deleted child tables first (`principal` last: identity and settings reference it).
USER_ROWS = (
    "DELETE FROM hub.browser_session WHERE user_id = %(user)s",
    "DELETE FROM hub.identity_bundle WHERE user_id = %(user)s",
    "DELETE FROM hub.passkey WHERE user_id = %(user)s",
    "DELETE FROM hub.approval_passkey WHERE user_id = %(user)s",
    "DELETE FROM hub.ceremony WHERE user_id = %(user)s",
    "DELETE FROM hub.key_wrap WHERE recipient_id = %(user)s OR (scope = 'cred' AND scope_id = %(user)s)",
    "DELETE FROM hub.scope_epoch WHERE scope = 'cred' AND scope_id = %(user)s",
    "DELETE FROM hub.subscription_quota WHERE owner_id = %(user)s",
    "DELETE FROM hub.subscription_use WHERE owner_id = %(user)s",
    "DELETE FROM hub.subscription_account WHERE owner_id = %(user)s",
    "DELETE FROM hub.subscription_need WHERE owner_id = %(user)s",
    "DELETE FROM hub.subscription_failure WHERE owner_id = %(user)s",
    # the backfill's cursor first (20261224093006_subscription_step_fill): a step of it, or of the check of the newest
    # rows after a start (subscriptions.check_newest), holds the row until it commits
    # and may have read the user's samples, so the deletion waits for that step (one step, a few ms) and then sees
    # its rows; later steps skip while the deletion holds the row and find no samples of the user afterwards
    "SELECT 1 FROM hub.subscription_step_fill WHERE id = 1 FOR UPDATE",
    # the gap rows of the user's samples (20261226092037_subscription_step_gap): a step of the job
    # subscriptions.fill_gaps holds its row until it commits and reads only the samples of that row's owner, so the
    # deletion waits for a step on one of the user's samples and then sees its rows; a later step skips the deleted rows
    "DELETE FROM hub.subscription_step_gap g USING hub.subscription_sample s WHERE s.owner_id = %(user)s"
    " AND g.credential_id = s.credential_id AND g.bucket = s.bucket",
    # the steps and the newest rows of the user's samples (the user's own records lose theirs with the record): found
    # through the samples' owner index, as the steps' only index leads with the record
    # (20261224091001_subscription_step; the packed rows since 20261226203500_subscription_course, the old table for the
    # rows of the previous hub code after a rollback)
    "DELETE FROM hub.subscription_course WHERE owner_id = %(user)s AND credential_id IN"
    " (SELECT s.credential_id FROM hub.subscription_sample s WHERE s.owner_id = %(user)s)",
    "DELETE FROM hub.subscription_step WHERE owner_id = %(user)s AND credential_id IN"
    " (SELECT s.credential_id FROM hub.subscription_sample s WHERE s.owner_id = %(user)s)",
    "DELETE FROM hub.subscription_newest WHERE owner_id = %(user)s AND credential_id IN"
    " (SELECT s.credential_id FROM hub.subscription_sample s WHERE s.owner_id = %(user)s)",
    "DELETE FROM hub.subscription_sample WHERE owner_id = %(user)s",
    # the hours of the user's five-minute rows (20261225031248_subscription_usage_hour) lose what these rows added,
    # never more: a subscription that moved within an hour has rows of its other owner in it, which stay (ADR-1892).
    # The back-fill's mark first, as above: its step ends before the rows go, and the next one skips the held mark
    "SELECT 1 FROM hub.subscription_usage_hour_fill WHERE id = 1 FOR UPDATE",
    # `greatest`: an hour before the mark holds only its late rows, so it may be smaller than what goes; nothing reads
    # it before the back-fill sums it anew
    "UPDATE hub.subscription_usage_hour h SET requests = greatest(h.requests - d.requests, 0),"
    " input_tokens = greatest(h.input_tokens - d.input_tokens, 0),"
    " output_tokens = greatest(h.output_tokens - d.output_tokens, 0),"
    " cache_read_tokens = greatest(h.cache_read_tokens - d.cache_read_tokens, 0),"
    " cache_write_tokens = greatest(h.cache_write_tokens - d.cache_write_tokens, 0),"
    " last_slot = CASE WHEN h.last_slot > d.last_slot THEN h.last_slot ELSE coalesce("
    "(SELECT max(r.slot) FROM hub.subscription_usage r WHERE r.credential_id = h.credential_id AND r.slot >= h.hour"
    " AND r.slot < h.hour + interval '1 hour' AND r.user_id = h.user_id AND r.session_id = h.session_id"
    " AND r.owner_id <> %(user)s), h.last_slot) END"
    " FROM (SELECT u.credential_id, date_trunc('hour', u.slot, 'UTC') AS hour, u.user_id, u.session_id,"
    " max(u.slot) AS last_slot, sum(u.requests)::bigint AS requests, sum(u.input_tokens)::bigint AS input_tokens,"
    " sum(u.output_tokens)::bigint AS output_tokens, sum(u.cache_read_tokens)::bigint AS cache_read_tokens,"
    " sum(u.cache_write_tokens)::bigint AS cache_write_tokens FROM hub.subscription_usage u"
    " WHERE u.owner_id = %(user)s GROUP BY 1, 2, 3, 4) d"
    " WHERE h.credential_id = d.credential_id AND h.hour = d.hour AND h.user_id = d.user_id"
    " AND h.session_id = d.session_id",
    # an hour of which no five-minute row remains had only these rows
    "DELETE FROM hub.subscription_usage_hour h USING hub.subscription_usage u WHERE u.owner_id = %(user)s"
    " AND h.credential_id = u.credential_id AND h.user_id = u.user_id AND h.session_id = u.session_id"
    " AND h.hour = date_trunc('hour', u.slot, 'UTC') AND NOT EXISTS (SELECT 1 FROM hub.subscription_usage r"
    " WHERE r.credential_id = h.credential_id AND r.slot >= h.hour AND r.slot < h.hour + interval '1 hour'"
    " AND r.user_id = h.user_id AND r.session_id = h.session_id AND r.owner_id <> %(user)s)",
    # the day rows of the user's five-minute rows (20261226115432_usage_day) lose what these rows added, as late rows of
    # the opposite sign for the hours that are summed already; an hour that is not is summed without them. The mark
    # first, as above. One statement removes the rows and writes what they added, so a row that a push commits beside
    # it is in both or in none. The day rows and late rows of the user's own records go with the record. A user without
    # such rows - nearly every unfinished registration, as others use a subscription only through an organization -
    # leaves the mark alone, so the request waits for no step of the job (ADR-1191). Whether there is one is the first
    # owner from the user on, in the order of the index `subscription_usage_owner`: for an `EXISTS` over the owner
    # alone a kept plan read the whole table while one owner held nearly all of its rows
    "SELECT 1 FROM hub.usage_day_fill WHERE source = 'subscription_usage' AND (SELECT u.owner_id"
    " FROM hub.subscription_usage u WHERE u.owner_id >= %(user)s ORDER BY u.owner_id LIMIT 1) = %(user)s FOR UPDATE",
    "WITH gone AS (DELETE FROM hub.subscription_usage WHERE owner_id = %(user)s RETURNING slot, credential_id, org_id,"
    " user_id, input_tokens + output_tokens + cache_read_tokens + cache_write_tokens AS tokens)"
    " INSERT INTO hub.subscription_usage_late (slot, credential_id, org_id, user_id, tokens)"
    " SELECT g.slot, g.credential_id, g.org_id, g.user_id, -sum(g.tokens)::bigint FROM hub.usage_day_fill f"
    " JOIN gone g ON g.slot >= f.folded_from AND g.slot < f.folded_to WHERE f.source = 'subscription_usage'"
    " GROUP BY 1, 2, 3, 4",
    "DELETE FROM hub.credential WHERE owner_id = %(user)s",
    "DELETE FROM hub.quota_snapshot WHERE owner_id = %(user)s",
    "DELETE FROM hub.quota_unreadable WHERE owner_id = %(user)s",
    "DELETE FROM hub.notification WHERE recipient_id = %(user)s",
    "DELETE FROM hub.push_subscription WHERE user_id = %(user)s",
    "DELETE FROM hub.user_settings WHERE user_id = %(user)s",
    "DELETE FROM hub.user_identity WHERE user_id = %(user)s",
    AGENT_ROWS,  # late, so that the audit lock before it is held only for the last statements
    "DELETE FROM hub.principal WHERE id = %(user)s AND kind = 'user'",
)


ORPHANS = (
    "SELECT i.id FROM hub.invite i"
    " WHERE i.registered_user IS NOT NULL AND i.used_at IS NULL AND i.registered_at <= %(cutoff)s"
    " ORDER BY i.registered_at, i.id"
)
# A registration that nothing depends on yet: the invitation is unused, the user is no org member, holds no platform
# role and owns no task.
UNFINISHED = (
    " AND i.used_at IS NULL"
    " AND NOT EXISTS (SELECT 1 FROM hub.org_member m WHERE m.principal_id = i.registered_user)"
    " AND NOT EXISTS (SELECT 1 FROM hub.platform_role r WHERE r.user_id = i.registered_user)"
    " AND NOT EXISTS (SELECT 1 FROM hub.task t WHERE t.owner_id = i.registered_user)"
)
# The same condition for one invitation, under the locks of the invitation and the user's principal row.
ORPHAN = (
    "SELECT i.registered_user, i.kind FROM hub.invite i JOIN hub.principal u ON u.id = i.registered_user"
    " WHERE i.id = %(invite)s AND i.registered_at <= %(cutoff)s" + UNFINISHED + " FOR UPDATE OF i, u SKIP LOCKED"
)
# The unfinished registration of one user (the user's own request), under the same locks.
OWN = (
    "SELECT i.id, i.kind FROM hub.invite i JOIN hub.principal u ON u.id = i.registered_user"
    " WHERE i.registered_user = %(user)s" + UNFINISHED + " FOR UPDATE OF i, u"
)


def _release(connection: Any, invite_id: str, user_id: Any, kind: str, audit: AuditRow) -> None:
    """Delete the user's rows, free the invitation and append the audit row (inside the caller's transaction). The
    plaintext mirror of a `telegram_bot` record is not deleted: its row is marked removed and unclaimed, as when the
    record is deleted (`telegram.store.remove_owner`, E-66). The caller holds the locks of the records whose packed
    course rows the deletion changes (`steps.lock_owner`, Review 2 of #3046 at b1b14b44), so the deletion never holds a
    course row while it waits for one a request holds. The audit lock comes before the rows of the user's agents
    (`agents.fullaccess`, Locks), and their open proofs are void as in a revocation (ADR-4880)."""
    telegram_store.remove_owner(connection, user_id, audit.at)
    for statement in USER_ROWS:
        if statement is AGENT_ROWS:
            wait_audit_lock(connection)
            agents = [agent for (agent,) in connection.execute(statement, {"user": user_id}).fetchall()]
            proofend.void(connection, agents, audit.at)
            continue
        connection.execute(statement, {"user": user_id})
    connection.execute("UPDATE hub.invite SET registered_user = NULL, registered_at = NULL WHERE id = %s", (invite_id,))
    append_audit(connection, audit)


def abandon_registration(context: Any, user_id: Any) -> dict[str, Any]:
    """Withdraw the signed-in user's unfinished registration: everything the user stored is deleted (the plaintext
    mirror row of a `telegram_bot` record stays, marked removed, `telegram.store.remove_owner`) and the invitation is
    usable again. `403 forbidden` when there is none (a finished account, or a user without an invitation)."""
    now = context.clock()
    with transaction(context.pool) as connection:
        found = connection.execute(OWN, {"user": user_id}).fetchone()
        if found is None:
            raise HubError("forbidden")
        invite_id, kind = found
        audit = AuditRow(
            at=now,
            actor_kind="user",
            actor_id=user_id,
            action="invite.release",
            result="ok",
            target_kind="invite",
            target_id=invite_id,
            detail={"invite_id": invite_id, "kind": kind},
        )
        # the user's own request waits for the locks of the records in their order, as a request waits for its record
        steps.lock_owner(connection, user_id, wait=True)
        _release(connection, invite_id, user_id, kind, audit)
    return {}


def release_orphan_registrations(context: Any) -> int:
    """Delete registrations older than 24 h whose invitation is still unused; the number released.

    Every orphan is released in its own transaction (re-checked under the locks of the invitation and the
    principal), with the audit lock only for the last statements, so it is never held while rows of other users are
    deleted. A registration whose record a request or a step of a job holds (`steps.lock_owner`, tried without waiting)
    is left to the next pass."""
    now = context.clock()
    cutoff = now - timedelta(seconds=ORPHAN_SECONDS)
    with context.pool.connection() as connection:
        candidates = [invite for (invite,) in connection.execute(ORPHANS, {"cutoff": cutoff}).fetchall()]
    released = 0
    for invite_id in candidates:
        with transaction(context.pool) as connection:
            found = connection.execute(ORPHAN, {"invite": invite_id, "cutoff": cutoff}).fetchone()
            if found is None:
                continue
            user_id, kind = found
            if not steps.lock_owner(connection, user_id, wait=False):
                continue
            audit = AuditRow(
                at=now,
                actor_kind="hub",
                action="invite.release",
                result="ok",
                target_kind="invite",
                target_id=invite_id,
                detail={"invite_id": invite_id, "kind": kind},
            )
            _release(connection, invite_id, user_id, kind, audit)
        released += 1
    return released


def purge_old_ceremonies(context: Any) -> int:
    """Delete ceremonies older than one day."""
    return purge_ceremonies(context.pool, context.clock())


JOBS = (
    Job("auth.orphan_registrations", ORPHAN_INTERVAL_SECONDS, release_orphan_registrations),
    Job("auth.ceremony_purge", PURGE_INTERVAL_SECONDS, purge_old_ceremonies),
)
