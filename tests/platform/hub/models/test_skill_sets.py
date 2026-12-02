"""U-HUB-notifications: organization skill sets (ADR-433 section 5).

The runner's audit row `session.skills` is stored with its metadata only; a failed one notifies every admin of the
session's organization (`skills.failed`, `ref` = `skills:<setting>:<error>`), once while the same one is unread; a
loaded one, other actions and rows without a session notify nobody. The failure reason `skills_unavailable` makes the
task's attention record `blocked/skills_unavailable` and is no cause of the hub's automatic recovery.
"""

from __future__ import annotations

from typing import Any

from agent_hub.attention.derive import FAILED_REASONS
from agent_hub.notifications import skills
from agent_hub.sessions.recovery import CAUSES
from agent_hub.stream.publish import MemoryPublisher
from tests.platform.hub.events.support import Json
from tests.platform.hub.models.support import Keys

SETTING = "01a23652-0000-7000-8000-000000000433"


def _body(session: str, **detail: Any) -> Json:
    values = {"outcome": "failed", "origin": "org", "sha": None, "setting": SETTING, "skills": 0, "error": "symlink"}
    return {
        "action": "session.skills",
        "result": "failed" if {**values, **detail}["outcome"] == "failed" else "ok",
        "session_id": session,
        "target_kind": "session",
        "target_id": session,
        "detail": {**values, **detail},
    }


def _admins(keys: Keys) -> list[str]:
    rows = keys.rows(
        "SELECT principal_id::text FROM hub.org_member WHERE org_id = %s AND kind = 'user' AND role = 'admin'"
        " AND removed_seq IS NULL ORDER BY principal_id",
        keys.org,
    )
    return [row[0] for row in rows]


def _notices(keys: Keys) -> list[tuple[Any, ...]]:
    return keys.rows(
        "SELECT recipient_id::text, org_id::text, task_id::text, ref, read_at IS NULL FROM hub.notification"
        " WHERE kind = 'skills.failed' ORDER BY recipient_id, created_at"
    )


def test_a_failed_skill_set_notifies_the_admins_once_while_unread(keys: Keys, published: MemoryPublisher) -> None:
    task, session = keys.bill.meter.session("subscription")
    admins = _admins(keys)
    assert admins
    published.clear()
    assert keys.status("audit", _body(session), keys.device) == ("ok", None)
    stored = keys.rows("SELECT task_id::text, result, detail FROM hub.audit WHERE action = 'session.skills'")
    assert stored == [(task, "failed", _body(session)["detail"])]
    ref = f"skills:{SETTING}:symlink"
    assert _notices(keys) == [(admin, keys.org, task, ref, True) for admin in admins]
    frames = [entry for entry in published.items() if entry.frame == "notification"]
    assert sorted(str(entry.audience.id) for entry in frames) == admins
    # the same failure again while unread: nothing new; another error is a new notification
    assert keys.status("audit", _body(session), keys.device) == ("ok", None)
    assert len(_notices(keys)) == len(admins)
    assert keys.status("audit", _body(session, error="source_not_found", setting=None), keys.device) == ("ok", None)
    assert ("skills::source_not_found",) in keys.rows("SELECT ref FROM hub.notification WHERE kind = 'skills.failed'")
    # read: the same failure notifies again
    keys.execute("UPDATE hub.notification SET read_at = now() WHERE kind = 'skills.failed'")
    assert keys.status("audit", _body(session), keys.device) == ("ok", None)
    assert len([row for row in _notices(keys) if row[4]]) == len(admins)


def test_a_loaded_set_and_other_rows_notify_nobody(keys: Keys) -> None:
    task, session = keys.bill.meter.session("subscription")
    loaded = _body(session, outcome="loaded", sha="a" * 40, skills=3, error=None)
    assert keys.status("audit", loaded, keys.device) == ("ok", None)
    without = {key: value for key, value in _body(session).items() if key != "session_id"}
    assert keys.status("audit", {**without, "task_id": task}, keys.device) == ("ok", None)
    assert _notices(keys) == []
    # a detail outside the contract (the source itself) is refused
    leaking = _body(session, repo="example-org/team-skills")
    assert keys.raw_status("audit", leaking, keys.device) == ("rejected", "request_invalid")


def test_the_reference_and_the_failure_reason() -> None:
    assert skills.reference({"setting": None, "error": "guest_outdated"}) == "skills::guest_outdated"
    assert FAILED_REASONS["skills_unavailable"] == ("blocked", "skills_unavailable")
    assert "skills_unavailable" not in CAUSES
