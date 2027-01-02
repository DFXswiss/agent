"""U-HUB-notifications (view): the hub splits the reference of every kind into `detail` once and names the `target`
of a row (03-api.md section 4.9, rule E-58); a reference of another form has no detail (null)."""

from __future__ import annotations

from typing import Any
from uuid import UUID

import pytest

from agent_hub.notifications import view

ORG = "01930001-0000-7000-8000-000000000001"
WG = "01930002-0000-7000-8000-000000000002"
TASK = "01930003-0000-7000-8000-000000000003"
ID = "01930032-0000-7000-8000-000000000032"
V4 = "6f1c1a52-3b5e-4c8f-9a0d-2d6c1e7b9f10"


@pytest.mark.parametrize(
    ("kind", "ref", "expected"),
    [
        ("whiteboard.entry", ID, {"entry": ID}),
        ("whiteboard.entry", V4, None),
        ("whiteboard.entry", None, None),
        ("task.idle", None, {}),
        ("task.failed", "x", None),
        (
            "task.attention",
            "needs_decision:question:7",
            {"category": "needs_decision", "reason": "question", "occasion": 7},
        ),
        (
            "task.attention",
            "blocked:no_capacity:wg",
            {"category": "blocked", "reason": "no_capacity", "occasion": "wg"},
        ),
        ("task.attention", "working:question:7", None),
        ("task.attention", "blocked:Question:7", None),
        ("task.attention", "blocked:question:0", None),
        ("task.attention", "blocked:question", None),
        ("task.attention", None, None),
        ("task.reply", "completed", {"completed": True}),
        ("task.reply", ID, {"completed": False, "entry": ID}),
        ("task.reply", "done", None),
        ("prompt.waiting_for_device", ID, {"prompt": ID}),
        ("invite.accepted", ID, {"subject": ID}),
        ("org.admitted", ID, {"admin": ID}),
        ("device.needed", ID, {"wg": ID}),
        ("support.access", ID, {"person": ID}),
        ("model.switched", "subscription:operator:", {"from": "subscription", "to": "operator", "until": None}),
        (
            "model.switched",
            "api_key:platform:2026-11-21T14:05:00.000Z",
            {"from": "api_key", "to": "platform", "until": "2026-11-21T14:05:00.000Z"},
        ),
        ("model.switched", "auto:platform:", None),
        ("model.switched", "platform:auto:", None),
        ("model.switched", "platform:api_key:2026-13-21T14:05:00.000Z", None),
        ("model.switched", "platform:api_key", None),
        (
            "agent.account_change",
            f"passkey_removed:{ID}:AAAA",
            {"action": "passkey_removed", "agent": ID, "target": "AAAA"},
        ),
        (
            "agent.account_change",
            f"credential_changed::claude:{ID}",
            {"action": "credential_changed", "agent": None, "target": f"claude:{ID}"},
        ),
        ("agent.account_change", f"stolen:{ID}:", None),
        ("agent.account_change", f"agent_revoked:{V4}:", None),
        ("agent.account_change", "agent_revoked::a b", None),
        ("agent.account_change", "agent_revoked", None),
        ("operator.request", f"credit_exhausted:{ORG}", {"reason": "credit_exhausted", "org": ORG}),
        ("operator.request", f"no_device:{ORG}", None),
        ("operator.request", "credit_exhausted:x", None),
        ("operator.request", None, None),
        ("support.release", "grant:read", {"change": "read"}),
        ("support.release", "grant:write", {"change": "write"}),
        ("support.release", "revoke", {"change": "revoke"}),
        ("support.release", "grant:admin", None),
        ("support.release", None, None),
        ("support.people", f"left:{ID}", {"change": "left", "user": ID}),
        ("support.people", f"came:{ID}", None),
        ("support.people", "joined:x", None),
        ("support.people", "joined", None),
        (
            "subscription.attention",
            f"human_check:{ID}:token_expired",
            {"blocker": "human_check", "subscription": ID, "cause": "token_expired"},
        ),
        ("subscription.attention", f"Human:{ID}:token_expired", None),
        ("subscription.attention", "human_check:x:token_expired", None),
        ("subscription.attention", f"human_check:{ID}:", None),
        ("subscription.attention", "human_check", None),
        # ADR-433: the settings.skills event the start used (or none) and the skill error
        ("skills.failed", f"skills:{ID}:source_not_found", {"setting": ID, "error": "source_not_found"}),
        ("skills.failed", "skills::settings_unreadable", {"setting": None, "error": "settings_unreadable"}),
        ("skills.failed", f"other:{ID}:symlink", None),
        ("skills.failed", "skills:x:symlink", None),
        ("skills.failed", f"skills:{ID}:Symlink", None),
        ("skills.failed", "skills", None),
        ("host.waiting", ID, {"operation": ID}),
        ("host.waiting", "x", None),
        # 2026-12-14: the release until which no subscription of the organization is usable, none when unknown
        ("model.access_none", "2026-12-14T21:40:00.000Z", {"until": "2026-12-14T21:40:00.000Z"}),
        ("model.access_none", "x", None),
        ("model.access_none", None, {"until": None}),
        # ADR-2852: the measuring run that stands still, and no more
        ("measuring.standstill", ID, {"run": ID}),
        ("measuring.standstill", "x", None),
        ("measuring.standstill_over", ID, {"run": ID}),
        ("measuring.standstill_over", "x", None),
        # ADR-4979: the red phase, its causes and the branch; a name out of form has no detail
        (
            "branch.red",
            f"{ID}:code,rows:dfxswiss/agent:develop",
            {"red": ID, "causes": ["code", "rows"], "repo": "dfxswiss/agent", "branch": "develop"},
        ),
        (
            "branch.green",
            f"{ID}:unclear:dfxswiss/agent:{'b' * 255}",
            {"red": ID, "causes": ["unclear"], "repo": "dfxswiss/agent", "branch": "b" * 255},
        ),
        ("branch.red", f"{ID}:unclear:dfxswiss/agent:{'b' * 256}", None),
        ("branch.red", f"{ID}:code:dfxswiss/agent:a branch", None),
        ("branch.red", f"{ID}:code:dfxswiss/agent:bräu", None),
        ("branch.red", f"{ID}:code:dfxswiss:develop", None),
        ("branch.red", f"{ID}:code::develop", None),
        ("branch.red", f"{ID}:other:dfxswiss/agent:develop", None),
        ("branch.red", f"{ID}:code,code:dfxswiss/agent:develop", None),
        ("branch.red", f"{V4}:code:dfxswiss/agent:develop", None),
        ("branch.red", None, None),
        # ADR-2852: how many rows of develop nobody renews, when the first is too old, and why; by name or by alias
        (
            "branch.expiring",
            f"{ID}:1798884000:3:1798862400:no_task,to_merge:dfxswiss/agent",
            {
                "repo": "dfxswiss/agent",
                "rows": 3,
                "due_at": "2027-01-02T04:00:00.000Z",
                "reasons": ["no_task", "to_merge"],
            },
        ),
        (
            "branch.expiring",
            f"{ID}:1798884000:3:1798862400:not_measured:back",
            {"repo": "back", "rows": 3, "due_at": "2027-01-02T04:00:00.000Z", "reasons": ["not_measured"]},
        ),
        (
            "branch.expiring",
            f"{ID}:1798884000:1:1798862400:ignore_ends:back",
            {"repo": "back", "rows": 1, "due_at": "2027-01-02T04:00:00.000Z", "reasons": ["ignore_ends"]},
        ),
        ("branch.expiring", f"{ID}:1798884000:3:1798862400:other:dfxswiss/agent", None),
        ("branch.expiring", f"{ID}:1798884000:3:1798862400:no_task,no_task:dfxswiss/agent", None),
        ("branch.expiring", f"{ID}:1798884000:3:1798862400:no_task:bräu", None),
        ("branch.expiring", f"{ID}:1798884000:0:1798862400:no_task:dfxswiss/agent", None),
        ("branch.expiring", f"{V4}:1798884000:3:1798862400:no_task:dfxswiss/agent", None),
        ("branch.expiring", f"{ID}:no_task:dfxswiss/agent", None),
        ("branch.expiring", None, None),
        # ADR-1050 C5: the sender person and the message
        ("message.direct", f"{ORG}:{ID}", {"from": ORG, "message": ID}),
        ("message.direct", f"{V4}:{ID}", None),
        ("message.direct", f"{ID}:{V4}", None),
        ("message.direct", ID, None),
        # ADR-1316 D-7: why the hub cannot merge for the workgroup, and its newest settings event
        ("workgroup.merge_constraints", "stale:7", {"cause": "stale", "scope_seq": 7}),
        ("workgroup.merge_constraints", "disputed:0", {"cause": "disputed", "scope_seq": 0}),
        ("workgroup.merge_constraints", "unpublished:0", None),
        ("workgroup.merge_constraints", "stale:07", None),
        ("workgroup.merge_constraints", None, None),
        ("task.done", None, None),
    ],
)
def test_the_detail_of_every_kind(kind: str, ref: str | None, expected: dict[str, Any] | None) -> None:
    assert view.detail(kind, ref) == expected


def _uuid(value: str | None) -> UUID | None:
    return None if value is None else UUID(value)


BOARD_TASK = {"kind": "board", "level": "task", "org": ORG, "wg": WG, "task": TASK}
TASK_TARGET = {"kind": "task", "org": ORG, "task": TASK}
ORG_TARGET = {"kind": "org", "org": ORG}


@pytest.mark.parametrize(
    ("kind", "ids", "ref", "expected"),
    [
        (
            "subscription.attention",
            (None, None, None),
            f"login_failed:{ID}:x",
            {"kind": "subscriptions", "subscription": ID},
        ),
        ("subscription.attention", (None, None, None), "x", {"kind": "subscriptions"}),
        ("agent.account_change", (None, None, None), "agent_revoked::", {"kind": "settings"}),
        ("operator.request", (None, None, None), f"credit_exhausted:{ORG}", {"kind": "settings"}),
        ("support.release", (ORG, WG, None), "revoke", {"kind": "workgroup_settings", "org": ORG, "wg": WG}),
        (
            "workgroup.merge_constraints",
            (ORG, WG, None),
            "disputed:7",
            {"kind": "workgroup_settings", "org": ORG, "wg": WG},
        ),
        ("support.access", (ORG, None, None), ID, {"kind": "workgroups", "org": ORG}),
        ("support.people", (ORG, None, None), f"joined:{ID}", {"kind": "workgroups", "org": ORG}),
        ("whiteboard.entry", (ORG, WG, TASK), ID, BOARD_TASK),
        ("whiteboard.entry", (ORG, WG, None), ID, {"kind": "board", "level": "workgroup", "org": ORG, "wg": WG}),
        ("whiteboard.entry", (ORG, None, TASK), ID, {"kind": "board", "level": "org", "org": ORG}),
        ("task.reply", (ORG, WG, TASK), ID, BOARD_TASK),
        ("task.reply", (ORG, WG, TASK), "completed", TASK_TARGET),
        ("task.reply", (ORG, None, TASK), ID, TASK_TARGET),
        ("task.reply", (ORG, WG, None), ID, ORG_TARGET),
        ("task.attention", (ORG, WG, TASK), "needs_decision:assigned:3", TASK_TARGET),
        ("task.attention", (ORG, WG, TASK), "needs_decision:question:3", ORG_TARGET),
        ("task.attention", (ORG, WG, TASK), "x", ORG_TARGET),
        ("task.attention", (ORG, WG, None), "needs_decision:assigned:3", ORG_TARGET),
        ("task.idle", (ORG, WG, TASK), None, TASK_TARGET),
        ("task.failed", (ORG, WG, None), None, ORG_TARGET),
        ("model.switched", (ORG, WG, TASK), "platform:api_key:", TASK_TARGET),
        ("prompt.waiting_for_device", (ORG, WG, TASK), ID, TASK_TARGET),
        ("host.waiting", (ORG, WG, TASK), ID, TASK_TARGET),
        ("invite.accepted", (ORG, None, None), ID, {"kind": "members", "org": ORG}),
        ("rotation.required", (ORG, None, None), None, {"kind": "members", "org": ORG}),
        ("device.needed", (ORG, WG, None), WG, {"kind": "devices", "org": ORG}),
        ("org.admitted", (ORG, None, None), ID, ORG_TARGET),
        ("model.access_none", (ORG, None, None), "2026-12-14T21:40:00.000Z", ORG_TARGET),
        # the page of the organization's measuring runs, not the task they belong to (ADR-2852)
        ("measuring.standstill", (ORG, WG, TASK), ID, {"kind": "measuring", "org": ORG}),
        ("measuring.standstill_over", (ORG, WG, TASK), ID, {"kind": "measuring", "org": ORG}),
        # the page of everything behind the red branches of the repository (ADR-4979)
        (
            "branch.red",
            (ORG, None, None),
            f"{ID}:code:dfxswiss/agent:develop",
            {"kind": "repo_branches", "org": ORG, "owner": "dfxswiss", "name": "agent"},
        ),
        ("branch.green", (ORG, None, None), "x", ORG_TARGET),
        # the page of the measuring runs, which has the setting as well (ADR-2852)
        ("branch.expiring", (ORG, None, None), None, {"kind": "measuring", "org": ORG}),
        # the settings section of the row's organization, which the client makes active first (ADR-433)
        ("skills.failed", (ORG, WG, TASK), "skills::symlink", {"kind": "org_skills", "org": ORG}),
        # ADR-1050 C5: the conversation with the sender; a reference of another form opens the org's home
        ("message.direct", (ORG, None, None), f"{ID}:{TASK}", {"kind": "messages", "org": ORG, "with": ID}),
        ("message.direct", (ORG, None, None), "x", ORG_TARGET),
    ],
)
def test_the_target_of_every_kind(
    kind: str, ids: tuple[str | None, str | None, str | None], ref: str | None, expected: dict[str, Any]
) -> None:
    org, wg, task = ids
    assert view.target(kind, _uuid(org), _uuid(wg), _uuid(task), ref) == expected
