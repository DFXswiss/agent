"""The structured detail and the target of a notification row (03-api.md section 4.9, rule E-58 of KONZEPT: a business
figure, state or rule is computed once, by the hub).

A row keeps its reference `ref` (for clients of before E-58), which is made of IDs and fixed words; only that of
`branch.red` and `branch.green` also holds the names of a repository and a branch (ADR-4979). The hub splits it once
into `detail`, an object of checked IDs and words per kind, and names `target`, where opening the row leads. Clients
show the hub's values and split nothing themselves.

| kind | `ref` | `detail` |
|---|---|---|
| `whiteboard.entry` | the entry | `{entry}` |
| `task.idle`, `task.failed`, `rotation.required` | none | `{}` |
| `task.attention` | `<category>:<reason>:<seq or wg>` | `{category, reason, occasion}` (`occasion` the seq or `wg`) |
| `task.reply` | the entry, or `completed` | `{completed: false, entry}` / `{completed: true}` |
| `prompt.waiting_for_device` | the prompt event | `{prompt}` |
| `invite.accepted` | the subject (user or device) | `{subject}` |
| `org.admitted` | the admitting admin | `{admin}` |
| `device.needed` | the workgroup | `{wg}` |
| `model.switched` | `<from>:<to>:<until or empty>` | `{from, to, until}` (`until` null without a release) |
| `agent.account_change` | `<action>:<agent or empty>:<target>` | `{action, agent, target}` (`agent` null for none) |
| `operator.request` | `<reason>:<org>` | `{reason, org}` |
| `support.release` | `grant:read`, `grant:write`, `revoke` | `{change}` (`read`, `write`, `revoke`) |
| `support.access` | the support person | `{person}` |
| `support.people` | `joined:<user>`, `left:<user>` | `{change, user}` |
| `subscription.attention` | `<blocker>:<subscription>:<cause>` | `{blocker, subscription, cause}` |
| `subscription.attention` of several | `several:<org>:logins` | `{several}` (the organization they belong to) |
| `skills.failed` | `skills:<setting or empty>:<skill error>` | `{setting, error}` (`setting` null for none, ADR-433) |
| `monitor.alert` | the event: `degraded`, `stale`, `wake_cap`, `cost_cap`, `recovered` | `{event}` (ADR-940) |
| `host.waiting` | the host operation that waits for the owner's laptop | `{operation}` (ADR-904 stage S4b) |
| `model.access_none` | the release of the org's subscriptions, none if unknown | `{until}` (null without one) |
| `message.direct` | `<sender>:<message>` | `{from, message}` (ADR-1050) |
| `milestone.at_risk`, `milestone.overdue`, `milestone.reached` | `<milestone>:<seq>` | `{milestone, seq}` (ADR-1049) |
| `deploy.attention` | `deploy:<target>:<request ID>` | `{target, request}` (ADR-849 section 7) |
| `measuring.standstill`, `measuring.standstill_over` | the measuring run | `{run}` (ADR-2852) |
| `workgroup.merge_constraints` | `<cause>:<settings event>` | `{cause, scope_seq}` (ADR-1316 D-7) |

The kinds of work management (ADR-906 section 9) are not in this table: each is an entry of the registry
`agent_hub.notifications.kinds` (`<area>/notification_kinds.py:KINDS`), which names the split of its `ref`; a row of
such a kind names its task and opens it (`task`), or its entry names the target (`target`: `branch.red` and
`branch.green`, ADR-4979). The first four are those of `agent_hub.watchers.notification_kinds`.

`detail` is null when the row's `ref` does not have the form of its kind (a row written by an older hub); that of
`branch.red` and `branch.green` is then not answered either (`reference`). `target` is
`{kind, ...}` with the IDs the route needs: `subscriptions` (`subscription` when known: its login; `org` for several of
an organization: the list of the organizations' subscriptions that wait for a person), `settings` (every
other account-level row), `board` (`level`, `org`, `wg`, `task` as the level has them), `task` (`org`, `task`), `org`,
`members`, `devices`, `workgroups` (`org`), `workgroup_settings` (`org`, `wg`), `messages` (`org`, `with`: the
conversation with the sender of a direct message, ADR-1050 C5), `milestone` (`org`, `milestone`: its detail page,
ADR-1049), `deploy` (`org`, `deploy_target`, `request`: the approval page `/deploy/<target>/<request ID>` of a
`deploy.attention`, ADR-849 section 7), `measuring` (`org`: the page of its measuring runs, ADR-2852),
`repo_branches` (`org`, `owner`, `name`: the page of everything behind the red branches of a repository, ADR-4979) and
`org_skills` (`org`: the page
"Organization skills" of that organization, whose section shows the active organization, so the client makes `org` the
active one first, ADR-433 section 6). Only the viewer's own check stays in
the client: a support person who is no member of the row's organization opens the support area instead (the client
verifies membership from the signed log, which the hub does not take over).
"""

from __future__ import annotations

import re
from collections.abc import Callable
from typing import Any, get_args
from uuid import UUID

from agent_hub.attention.derive import ASSIGNED, BLOCKED, NEEDS_DECISION
from agent_hub.crypto.encoding import parse_time
from agent_hub.crypto.errors import CryptoError
from agent_hub.crypto.ids import is_uuid7
from agent_hub.notifications import kinds
from agent_hub.outbox.bodies import ModelAccessKind

Detail = dict[str, Any]
WORD_RE = re.compile(r"[a-z][a-z0-9_]{0,63}")
SEQ_RE = re.compile(r"[1-9][0-9]{0,15}")
ACCOUNT_ACTIONS = frozenset(
    {
        "passkey_removed",
        "recovery_replaced",
        "recovery_finished",
        "agent_revoked",
        "role_changed",
        "credential_changed",
        "bundle_replaced",
        "invite_created",
        "device_request",
        "agent_paired_remote",
        "passkey_added",
        "agent_act",
    }
)
"""The account-changing actions of an agent (`agent_hub.agents.notify`)."""
ACCOUNT_TARGET_RE = re.compile(r"[A-Za-z0-9_:-]{0,128}")
"""The target part of an `agent.account_change` reference: UUIDs, credential kinds, b64u IDs."""
SWITCH_ACCESSES = frozenset(get_args(ModelAccessKind))
OPERATOR_REASONS = frozenset({"credit_exhausted", "platform_access_required"})
RELEASES = {"grant:read": "read", "grant:write": "write", "revoke": "revoke"}
PEOPLE_CHANGES = frozenset({"joined", "left"})
COMPLETED = "completed"
WG_OCCASION = "wg"
SEVERAL, LOGINS = "several", "logins"
"""The first and the last part of a `subscription.attention` reference about several subscriptions of an organization
(`agent_hub.subscriptions.need`)."""
SKILLS_PREFIX = "skills"
"""The first part of a `skills.failed` reference (`agent_hub.notifications.skills.reference`)."""


def _split(ref: str | None, count: int) -> list[str] | None:
    """The `count` parts of `ref` (the last one keeps further colons); None for fewer parts."""
    parts = None if ref is None else ref.split(":", count - 1)
    return parts if parts is not None and len(parts) == count else None


def _id(name: str) -> Callable[[str | None], Detail | None]:
    def detail(ref: str | None) -> Detail | None:
        return {name: ref} if is_uuid7(ref) else None

    return detail


def _time(text: str) -> bool:
    try:
        parse_time(text)
    except CryptoError:
        return False
    return True


def _none(ref: str | None) -> Detail | None:
    return {} if ref is None else None


def _attention(ref: str | None) -> Detail | None:
    parts = _split(ref, 3)
    if parts is None:
        return None
    category, reason, occasion = parts
    if category not in (NEEDS_DECISION, BLOCKED) or not WORD_RE.fullmatch(reason):
        return None
    if occasion == WG_OCCASION:
        return {"category": category, "reason": reason, "occasion": WG_OCCASION}
    return {"category": category, "reason": reason, "occasion": int(occasion)} if SEQ_RE.fullmatch(occasion) else None


def _reply(ref: str | None) -> Detail | None:
    if ref == COMPLETED:
        return {"completed": True}
    return {"completed": False, "entry": ref} if is_uuid7(ref) else None


def _switched(ref: str | None) -> Detail | None:
    parts = _split(ref, 3)
    if parts is None:
        return None
    start, end, until = parts
    if start not in SWITCH_ACCESSES or end not in SWITCH_ACCESSES or not (until == "" or _time(until)):
        return None
    return {"from": start, "to": end, "until": until or None}


def _account(ref: str | None) -> Detail | None:
    parts = _split(ref, 3)
    if parts is None:
        return None
    action, agent, target = parts
    if action not in ACCOUNT_ACTIONS or not (agent == "" or is_uuid7(agent)):
        return None
    return {"action": action, "agent": agent or None, "target": target} if ACCOUNT_TARGET_RE.fullmatch(target) else None


def _operator(ref: str | None) -> Detail | None:
    parts = _split(ref, 2)
    if parts is None or parts[0] not in OPERATOR_REASONS or not is_uuid7(parts[1]):
        return None
    return {"reason": parts[0], "org": parts[1]}


def _release(ref: str | None) -> Detail | None:
    change = RELEASES.get(ref or "")
    return None if change is None else {"change": change}


def _people(ref: str | None) -> Detail | None:
    parts = _split(ref, 2)
    if parts is None or parts[0] not in PEOPLE_CHANGES or not is_uuid7(parts[1]):
        return None
    return {"change": parts[0], "user": parts[1]}


def _subscription(ref: str | None) -> Detail | None:
    parts = _split(ref, 3)
    if parts is None:
        return None
    blocker, subscription, cause = parts
    if blocker == SEVERAL:
        return {"several": subscription} if is_uuid7(subscription) and cause == LOGINS else None
    if not WORD_RE.fullmatch(blocker) or not is_uuid7(subscription) or not WORD_RE.fullmatch(cause):
        return None
    return {"blocker": blocker, "subscription": subscription, "cause": cause}


def _skills(ref: str | None) -> Detail | None:
    parts = _split(ref, 3)
    if parts is None:
        return None
    prefix, setting, error = parts
    if prefix != SKILLS_PREFIX or not (setting == "" or is_uuid7(setting)) or not WORD_RE.fullmatch(error):
        return None
    return {"setting": setting or None, "error": error}


MONITOR_EVENTS = frozenset({"degraded", "stale", "wake_cap", "cost_cap", "recovered"})
"""The events of a `monitor.alert` (ADR-940 section 7, `agent_hub.monitor.store`)."""


def _monitor(ref: str | None) -> Detail | None:
    return {"event": ref} if ref in MONITOR_EVENTS else None


def _until(ref: str | None) -> Detail | None:
    if ref is None:
        return {"until": None}  # nobody knows the release
    return {"until": ref} if _time(ref) else None


REQUEST_RE = re.compile(r"[0-9a-f]{64}")
DEPLOY_PREFIX = "deploy"
"""The first part of a `deploy.attention` reference (`agent_hub.deploy.attention.reference`)."""


def _deploy(ref: str | None) -> Detail | None:
    parts = _split(ref, 3)
    if parts is None or parts[0] != DEPLOY_PREFIX or not is_uuid7(parts[1]) or not REQUEST_RE.fullmatch(parts[2]):
        return None
    return {"target": parts[1], "request": parts[2]}


def _direct(ref: str | None) -> Detail | None:
    parts = _split(ref, 2)
    if parts is None or not is_uuid7(parts[0]) or not is_uuid7(parts[1]):
        return None
    return {"from": parts[0], "message": parts[1]}


CONSTRAINTS_RE = re.compile(r"(stale|disputed):(0|[1-9][0-9]{0,15})")
"""The reference of a `workgroup.merge_constraints` (`agent_hub.notifications.constraints.reference`)."""


def _constraints(ref: str | None) -> Detail | None:
    found = CONSTRAINTS_RE.fullmatch(ref or "")
    return None if found is None else {"cause": found[1], "scope_seq": int(found[2])}


MILESTONE_KINDS = frozenset({"milestone.at_risk", "milestone.overdue", "milestone.reached"})
"""The transitions of a milestone that notify its responsible person (ADR-1049 section 4)."""
SEQ_MAX = 2**31 - 1


def _milestone(ref: str | None) -> Detail | None:
    parts = _split(ref, 2)
    if parts is None or not is_uuid7(parts[0]) or not re.fullmatch(r"[1-9][0-9]{0,9}", parts[1]):
        return None
    return {"milestone": parts[0], "seq": int(parts[1])} if int(parts[1]) <= SEQ_MAX else None


DETAILS: dict[str, Callable[[str | None], Detail | None]] = {
    "whiteboard.entry": _id("entry"),
    "task.idle": _none,
    "task.failed": _none,
    "rotation.required": _none,
    "task.attention": _attention,
    "task.reply": _reply,
    "prompt.waiting_for_device": _id("prompt"),
    "invite.accepted": _id("subject"),
    "org.admitted": _id("admin"),
    "device.needed": _id("wg"),
    "model.switched": _switched,
    "agent.account_change": _account,
    "operator.request": _operator,
    "support.release": _release,
    "support.access": _id("person"),
    "support.people": _people,
    "subscription.attention": _subscription,
    "skills.failed": _skills,
    "monitor.alert": _monitor,
    "host.waiting": _id("operation"),
    "model.access_none": _until,
    "message.direct": _direct,
    "deploy.attention": _deploy,
    "measuring.standstill": _id("run"),
    "measuring.standstill_over": _id("run"),
    "workgroup.merge_constraints": _constraints,
    **dict.fromkeys(sorted(MILESTONE_KINDS), _milestone),
}


def detail(kind: str, ref: str | None) -> Detail | None:
    """The structured detail of a row (module docstring); null for a `ref` of another form or an unknown kind."""
    split = DETAILS.get(kind)
    if split is None:
        registered = kinds.registered().get(kind)
        return None if registered is None else registered.detail(ref)
    return split(ref)


def reference(kind: str, ref: str | None) -> str | None:
    """The `ref` of a row as the API answers it: none for a kind with names from outside (`named`) whose `ref` has
    another form, because no form of the contract admits it."""
    registered = kinds.registered().get(kind)
    return None if registered is not None and registered.named and registered.detail(ref) is None else ref


def _text(value: UUID | None) -> str | None:
    return None if value is None else str(value)


def target(kind: str, org_id: UUID | None, wg_id: UUID | None, task_id: UUID | None, ref: str | None) -> Detail:
    """Where opening the row leads (module docstring)."""
    if kind == "subscription.attention":
        return _subscription_target(ref)
    if org_id is None:
        return {"kind": "settings"}
    direct = _direct(ref) if kind == "message.direct" else None
    if direct is not None:  # the conversation with the sender (ADR-1050 C5); another form opens the org's home
        return {"kind": "messages", "org": str(org_id), "with": direct["from"]}
    if kind in MILESTONE_KINDS:
        return _milestone_target(str(org_id), ref)
    deploy = _deploy(ref) if kind == "deploy.attention" else None
    if deploy is not None:  # the approval page of the request (ADR-849 section 7); another form opens the org's home
        return {"kind": "deploy", "org": str(org_id), "deploy_target": deploy["target"], "request": deploy["request"]}
    return _org_target(kind, str(org_id), _text(wg_id), _text(task_id), ref)


def _subscription_target(ref: str | None) -> Detail:
    """The list of an organization's subscriptions that wait for a person, or one click to the login of a single one
    (and with it a new check for humans) on `/subscriptions/all`."""
    found = _subscription(ref)
    if found is None:
        return {"kind": "subscriptions"}
    if SEVERAL in found:
        return {"kind": "subscriptions", "org": found[SEVERAL]}
    return {"kind": "subscriptions", "subscription": found["subscription"]}


def _board(org: str, wg: str | None, task: str | None) -> Detail:
    if task is not None and wg is not None:
        return {"kind": "board", "level": "task", "org": org, "wg": wg, "task": task}
    if wg is not None:
        return {"kind": "board", "level": "workgroup", "org": org, "wg": wg}
    return {"kind": "board", "level": "org", "org": org}


def _task_or_org(org: str, task: str | None) -> Detail:
    return {"kind": "org", "org": org} if task is None else {"kind": "task", "org": org, "task": task}


TASK_KINDS = frozenset(
    {
        "task.idle",
        "task.failed",
        "task.reply",
        "model.switched",
        "prompt.waiting_for_device",
        "monitor.alert",
        "host.waiting",
    }
)
"""Kinds that open their task (the org's home without one)."""
ORG_PAGES = {
    "support.people": "workgroups",
    "invite.accepted": "members",
    "rotation.required": "members",
    "device.needed": "devices",
    # the source is set on the page "Organization skills" of this organization (ADR-433, ADR-642)
    "skills.failed": "org_skills",
    "measuring.standstill": "measuring",
    "measuring.standstill_over": "measuring",
}
"""Kinds that open a page of the organization; every other kind opens the org's home (`org`)."""


def _org_target(kind: str, org: str, wg: str | None, task: str | None, ref: str | None) -> Detail:
    if kind in ("support.release", "support.access", "workgroup.merge_constraints"):
        # the last one is repaired on the settings page: publish the constraints or save the settings again
        return (
            {"kind": "workgroups", "org": org} if wg is None else {"kind": "workgroup_settings", "org": org, "wg": wg}
        )
    # the conversation of a task captured for another person is its whiteboard; its close is the task (ADR-351)
    conversation = kind == "task.reply" and ref != COMPLETED and task is not None and wg is not None
    if kind == "whiteboard.entry" or conversation:
        return _board(org, wg, task)
    if kind == "task.attention":
        # a task assigned to the user opens at the task, where it is answered; every other occasion at the situation
        # view (the org's home)
        found = _attention(ref)
        return _task_or_org(org, task if found is not None and found["reason"] == ASSIGNED[1] else None)
    registered = kinds.registered().get(kind)
    if registered is not None and registered.target is not None:
        return registered.target(org, ref)
    if kind in TASK_KINDS or registered is not None:
        # a kind of work management tells of one task and opens it (ADR-906 section 9)
        return _task_or_org(org, task)
    return {"kind": ORG_PAGES.get(kind, "org"), "org": org}


def _milestone_target(org: str, ref: str | None) -> Detail:
    """A milestone's notification opens its detail page; a reference of another form the org's home."""
    found = _milestone(ref)
    return (
        {"kind": "org", "org": org}
        if found is None
        else {"kind": "milestone", "org": org, "milestone": found["milestone"]}
    )
