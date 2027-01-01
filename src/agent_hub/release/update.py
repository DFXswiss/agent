"""The update of one runner device in a production rollout (ADR-1821 section 14): the hub names the approved release,
the device checks and installs it by itself.

**Ordered by the rollout.** `agent-hub release update <device> <commit> <request>` (`run`) orders the update of one of
the platform's own devices, once the request's merge made exactly this commit and exactly this request closed the
device. A repeated call answers what became of it; an update that ended is never ordered again for the same request. A
device a person closed is left untouched (`skipped`).

**Fetched by the device.** `GET /v1/device/release-update` (`order`) answers the open update of the calling device: the
commit, the release text and the approvals that count, exactly as the persons signed them. The hub proves nothing to the
device: its root-owned update service checks the signatures against its own list of keys, the commit against the signed
text and its own state, and installs only then (`scripts/release/self_update.py`). It is
answered for `SERVE_MAX` until it started; one that did not start within `START_MAX` or did not end within `END_MAX`
after its start counts as failed.

**Reported by the device.** `POST /v1/device/release-update/report` (`report`): `started`, then `done` or `failed` with
the service's reason and the exit code of the update. An order that ended keeps its end. `done` is a claim: the
command answers 0 only while `rollout.runs` proves that the device is connected and its runner names exactly the ordered
commit, as the canary asks for too. The device switches to it also when the release changes nothing the runner loads
(`runner_update.py --exact`), so no word of the device decides which commit counts; `runner_sha` is its report alone.

**Audit.** Every change writes one `pr.release_approval` row (`update_*`) without the text or a signature. No request
and no command here waits for the global audit lock (`agent_hub.audit.readwait.record_targeted`, ADR-1191).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.audit import readwait
from agent_hub.audit.chain import AuditRow
from agent_hub.audit.recorder import deferred, unchanged
from agent_hub.auth.approval_keys import COUNTS
from agent_hub.errors import HubError
from agent_hub.launcher.orders import platform_device
from agent_hub.release import approvals, gate, rollout
from agent_hub.release.rollout import Outcome

Connection = psycopg.Connection[Any]
START_MAX = timedelta(minutes=15)
"""How long a device may take to start an ordered update: it asks the hub and its service looks once a minute."""
SERVE_MAX = timedelta(minutes=13)
"""How long the hub names an update that did not start: the device starts only an order confirmed within the last
minute, so none starts after `START_MAX`."""
END_MAX = timedelta(minutes=70)
"""How long a started update may take: the waits for running operations, the switch, its way back and both images."""
RETURN_MAX = timedelta(minutes=10)
"""How long after its report the runner of the device may take to be connected with the release, and how long one that
was connected with it may be away."""
SIGNATURES = 16

_REQUEST = (
    "SELECT r.id, r.org_id, r.wg_id, r.number, r.state, m.state, m.merge_sha FROM hub.release_request r"
    " LEFT JOIN hub.merge_request m ON m.id = r.merge_request_id WHERE r.request_id = %s"
    " ORDER BY r.created_at DESC LIMIT 1"
)
_ROW = (
    "SELECT commit_sha, state, reason, exit_status, runner_sha, ordered_at, updated_at FROM hub.release_update"
    " WHERE release_id = %s AND device_id = %s FOR UPDATE"
)
_TAKEN = (
    "SELECT 1 FROM hub.device WHERE id = %s AND placement_paused_at IS NOT NULL AND placement_paused_release IS NULL"
)
_CLOSED = "SELECT 1 FROM hub.device WHERE id = %s AND placement_paused_release = %s"
_SEEN = (
    "SELECT p.last_heartbeat_at FROM hub.device_presence p JOIN hub.device d ON d.id = p.device_id"
    " WHERE d.id = %s AND d.runner_commit = %s"
)
_OPEN = (
    "SELECT u.release_id, r.request_id, u.commit_sha, r.text, u.ordered_at FROM hub.release_update u"
    " JOIN hub.release_request r ON r.id = u.release_id JOIN hub.device d ON d.id = u.device_id"
    " WHERE u.device_id = %(device)s AND (u.state = 'started' OR u.state = 'ordered'"
    " AND u.ordered_at > %(after)s AND d.placement_paused_release = r.request_id)"
    " ORDER BY u.ordered_at DESC LIMIT 1"
)
_SIGNATURES = (
    "SELECT a.fingerprint, a.signature, a.agent_id FROM hub.release_approval a WHERE a.release_id = %s AND a.at <= %s"
    f" AND {COUNTS} ORDER BY a.at, a.id LIMIT %s"
)
"""The approvals from before the order alone, so its content stays the same while the device works on it; each only
while its key is an active approval key of its person (a sign-in passkey or a dedicated one) or the own key of the
active agent with full access that gave it (ADR-5312): the approval of a revoked agent is handed to no device."""
_REPORTED = (
    "UPDATE hub.release_update SET state = %(state)s, reason = %(reason)s, exit_status = %(exit)s,"
    " runner_sha = %(runner)s, updated_at = %(now)s WHERE release_id = %(release)s AND device_id = %(device)s"
)
TAKEN = Outcome(False, "A platform operator closed the device before, so it stays as it is.", skipped=True)

SENTENCES = {
    "not_started": "The device did not start the update in time.",
    "not_ended": "The device did not report the end of the update in time; its state is not known.",
    "service_missing": "The device has no update service yet; an operator installs it once.",
    "service_not_ready": "The update service of the device cannot read or trust its own files.",
    "order_unreadable": "The device could not read the order.",
    "order_invalid": "The device refused the order: it does not have the form of a release.",
    "other_device": "The device refused the order: it names another device.",
    "already_run": "The device refused the order: it tried this release before.",
    "approval_future": "The device refused the release: its clock is before the approval.",
    "approval_expired": "The device refused the release: the approval has expired.",
    "signature_missing": "The device refused the release: no approval came with it.",
    "signature_invalid": "The device refused the release: the signature of the approval is not valid.",
    "key_not_allowed": "The device refused the release: it does not know the key of the approval.",
    "fetch_failed": "The device could not load the release from GitHub.",
    "commit_mismatch": "The device refused the release: the commit is not the approved merge.",
    "tree_mismatch": "The device refused the release: its files are not the approved ones.",
    "installed_unknown": "The device could not tell which release it runs.",
    "older_than_installed": "The device refused the release: it is older than the installed one.",
    "check_unanswered": "The device could not finish its checks of the release.",
    "start_failed": "The device could not start the update.",
    "busy": "Another release run held the device for too long.",
    "interrupted": "The update of the device was interrupted; its state is not known.",
}
"""One sentence for each reason of the hub and of the update service; the reasons of `runner_update.py` are named."""
UNKNOWN = ("not_started", "interrupted", "not_ended")
"""The reasons after which the hub cannot say that nothing changed: a report may have been lost."""
AFTER = {
    1: "The previous release still runs.",
    2: "The previous release runs again.",
    3: "The way back failed: look at the device.",
    4: "The new release runs, but a later step failed.",
}
"""What the exit code of `runner_update.py` says of the device."""


@dataclass(frozen=True)
class Update:
    """One row of `hub.release_update` (`_ROW`)."""

    commit: str
    state: str
    reason: str | None
    exit_code: int | None
    runner: str | None
    ordered_at: datetime
    updated_at: datetime


@dataclass(frozen=True)
class Request:
    """The release request of an update (`_REQUEST`)."""

    release: UUID
    org: UUID
    wg: UUID
    number: int
    state: str
    merge_state: str | None
    merge_sha: str | None


def _audit(
    connection: Connection,
    found: Request,
    device: UUID,
    event: str,
    *,
    now: datetime,
    reported: bool = False,
    reason: str | None = None,
) -> None:
    """One row; `reported`: the device said so, else the hub decided it."""
    row = AuditRow(
        at=now,
        actor_kind="device" if reported else "hub",
        actor_id=device if reported else None,
        action=approvals.AUDIT,
        result="ok",
        org_id=found.org,
        wg_id=found.wg,
        device_id=device,
        target_kind="release_request",
        target_id=str(found.release),
        detail={
            "event": event,
            "pull": found.number,
            "state": found.state,
            "reason": reason,
            "count": approvals.counting(connection, [found.release])[found.release],
        },
    )
    if readwait.record_targeted(connection, [row]):
        deferred()


def _request(connection: Connection, request: str) -> Request | None:
    row = connection.execute(_REQUEST, (request,)).fetchone()
    return None if row is None else Request(*row)


def _row(connection: Connection, release: UUID, device: UUID) -> Update | None:
    row = connection.execute(_ROW, (release, device)).fetchone()
    return None if row is None else Update(*row)


def failure(reason: str, exit_code: int | None) -> str:
    """The one line of a failed update: what happened, and what runs on the device now."""
    text = SENTENCES.get(reason, f"The update of the device failed ({reason}).")
    untouched = exit_code is None and reason in SENTENCES and reason not in UNKNOWN
    after = "Nothing was changed." if untouched else AFTER.get(exit_code or 0, "")
    return f"{text} {after}".rstrip()


def _taken(connection: Connection, device: UUID) -> bool:
    """A person closed the device, also one who took it over during the rollout (`agent_hub.release.rollout`)."""
    return connection.execute(_TAKEN, (device,)).fetchone() is not None


def _proven(connection: Connection, found: Update, device: UUID, now: datetime, online: int) -> Outcome:
    """The answer for an update the device reported `done`: proven by its connection, or not yet, or not in time."""
    seen = rollout.runs(connection, device, found.commit, now, online)
    last = connection.execute(_SEEN, (device, found.commit)).fetchone()
    since = found.updated_at if last is None else max(found.updated_at, last[0])
    if seen.done or now < since + RETURN_MAX:
        text = "The device installed the release and is connected." if seen.done else seen.text
        return Outcome(seen.done, text, running=not seen.done)
    return Outcome(False, f"The device reported the update as done. {seen.text}")


def _expire(connection: Connection, asked: Request, device: UUID, now: datetime, reason: str) -> Outcome:
    """End an update by one of the command's time limits."""
    values = {"release": asked.release, "device": device, "now": now, "runner": None, "exit": None}
    connection.execute(_REPORTED, {**values, "state": "failed", "reason": reason})
    _audit(connection, asked, device, "update_failed", now=now, reason=reason)
    return Outcome(False, failure(reason, None))


def _overdue(found: Update, now: datetime) -> str | None:
    """Which of the command's time limits the update is over, the same for the command and for a report."""
    if found.state == "ordered" and now >= found.ordered_at + START_MAX:
        return "not_started"
    if found.state == "started" and now >= found.updated_at + END_MAX:
        return "not_ended"
    return None


def _state(
    connection: Connection, asked: Request, found: Update, device: UUID, *, now: datetime, online: int
) -> Outcome:
    """What became of an update that was ordered before."""
    if found.state == "ordered" and _taken(connection, device):
        return TAKEN
    if (late := _overdue(found, now)) is not None:
        return _expire(connection, asked, device, now, late)
    if found.state == "failed":
        return Outcome(False, failure(str(found.reason), found.exit_code))
    if found.state == "done":
        return _proven(connection, found, device, now, online)
    started = found.state == "started"
    return Outcome(
        False, "The device installs the release." if started else "The device did not start yet.", running=True
    )


def run(connection: Connection, device: UUID, commit: str, request: str, *, now: datetime, online: int) -> Outcome:
    """`agent-hub release update` (module docstring): order the update of the device, or answer what became of it."""
    refused = rollout.refusal(connection, device)
    if refused is not None:
        return refused
    asked = _request(connection, request)
    if asked is None or asked.state != "ordered" or asked.merge_state != "merged" or asked.merge_sha != commit:
        return Outcome(False, "The merge of this release request did not make this commit.")
    found = _row(connection, asked.release, device)
    if found is not None:  # the request's merge has one commit, so the row names the same
        return _state(connection, asked, found, device, now=now, online=online)
    if _taken(connection, device):
        return TAKEN
    if connection.execute(_CLOSED, (device, request)).fetchone() is None:
        return Outcome(False, "This release request did not close the device.")
    connection.execute(
        "INSERT INTO hub.release_update (release_id, device_id, org_id, wg_id, commit_sha, state, ordered_at,"
        " updated_at) VALUES (%s, %s, %s, %s, %s, 'ordered', %s, %s)",
        (asked.release, device, asked.org, asked.wg, commit, now, now),
    )
    _audit(connection, asked, device, "update_ordered", now=now)
    return Outcome(False, "The update is ordered; the device fetches it by itself.", running=True)


# ----------------------------------------------------------------------------- the device's side


def order(connection: Connection, device: UUID, now: datetime) -> dict[str, Any] | None:
    """The open update of the calling device (module docstring), None when it has none."""
    if not platform_device(connection, device):
        raise HubError("forbidden")
    row = connection.execute(_OPEN, {"device": device, "after": now - SERVE_MAX}).fetchone()
    if row is None:
        return None
    release, request, commit, text, ordered_at = row
    given = connection.execute(_SIGNATURES, (release, ordered_at, SIGNATURES)).fetchall()
    return {
        "device_id": str(device),
        "request": request,
        "commit": commit,
        "text": text,
        "signatures": [signature for fingerprint, signature, agent in given if gate.listed(fingerprint, agent)],
    }


NEXT = {"ordered": ("started", "done", "failed"), "started": ("done", "failed")}
"""The states a report may move an update to; an ended one keeps its end."""


def report(
    connection: Connection,
    device: UUID,
    *,
    request: str,
    state: str,
    reason: str | None,
    exit_code: int | None,
    runner: str | None,
    now: datetime,
) -> None:
    """Store the device's word on its update; `404 not_found` for a request it has no update of. A repeated report and
    one after the end change nothing; one after a time limit ends the update by that limit, also when the command did
    not ask since."""
    if not platform_device(connection, device):
        raise HubError("forbidden")
    asked = _request(connection, request)
    found = None if asked is None else _row(connection, asked.release, device)
    if asked is None or found is None:
        raise HubError("not_found")
    if (late := _overdue(found, now)) is not None:  # first, so a repeated `started` keeps no overdue update open
        _expire(connection, asked, device, now, late)
        return
    if state not in NEXT.get(found.state, ()):
        unchanged()
        return
    values = {"release": asked.release, "device": device, "now": now, "runner": runner, "exit": exit_code}
    connection.execute(_REPORTED, {**values, "state": state, "reason": reason})
    _audit(connection, asked, device, f"update_{state}", now=now, reported=True, reason=reason)
