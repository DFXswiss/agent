"""Pull requests linked to tasks (KOR-48, ADR-084 sections 1-3 and 6, 11-agent-access.md section 8.4; twin of
`web/src/core/pulls/`): `pr list`, `pr show`, `pr link`, `pr unlink` and `pr fix-conflicts`.

A pull request is named by its address (`https://github.com/<owner>/<name>/pull/<n>`, also with `www.`, a sub-page,
a query or a fragment) or as `<owner>/<name>#<n>`, with the limits of `web/src/core/pulls/address.ts` (owner, name,
a number from 1 to 2^31-1; `invalid_argument` with `reason: pull_request` otherwise).

The hub cannot read the index (04-crypto.md section 4.11a): a link is the opaque tag `pr_link_tag(WK_e, repo, number)`
of a workgroup epoch, the task, the session that created the pull request or the person who linked it, and `sealed`,
the pull request's repository and number sealed under the same workgroup key and bound to all of these
(`crypto.context.open_pr_link`, which also recomputes the tag). The tool opens every row with the user's own key of
the row's epoch: a row whose key the user does not hold is `locked`, one without `sealed` (registered by an older
runner) has its details `unavailable`, and one that does not open, names another pull request than its tag or does not
fit the row shape is left out and counted (`unverified`). An opened link says whether its session `adopted` the pull
request (found it open already, CI-02) instead of creating it (`crypto.context.open_pr_link_body`; null while locked
or unavailable). Every link carries what the hub knows became of its pull request (`outcome`: `merged` or `closed`,
with GitHub's time `outcome_at`; both null while it is open or nothing was reported, and from an older hub without
the fields): the tool prints them as the hub serves them (contracts/changes/PR-LINKS.md, rule E-58 of the concept,
`KONZEPT.md#e-58`). A row whose outcome is of another form is left out and counted like one that does not open.

- `pr list --wg|--task|--org` pages through `GET /v1/workgroups/{wg}/pr-links?state=open` (newest first, `cursor`;
  only the links the hub keeps as open, contracts/changes/PR-LIST-OPEN.md, of a workgroup the counted link of each
  pull request, PR-LINK-SAME; `--all` every link, also of pull requests
  that ended, and a hub before PR-LIST-OPEN, which refuses `state`, answers every link as well; `--unknown`
  `state=unknown`, the links whose state the hub does not know, contracts/changes/PULLS-LINK-STATES.md; `--obligations`
  `state=obligation`, the merged pull requests whose merge obligation is open, ADR-1153), for `--org` in every
  workgroup of the org the user can read, and adds each task's verified title (for `--task` read from that task's
  title events alone; `--fresh` verifies every title again). It answers from the hub alone and asks no device.
- `pr list --by-person --wg|--org` prints instead, per workgroup, the open pull requests older than 24 hours per
  responsible person as the hub counts them (`stale_people` of one request of one row, `pr_by_person`,
  contracts/changes/PR-STALE-BY-PERSON.md).
- `pr show`, `pr unlink` and `pr fix-conflicts` find a pull request by looking its tag up under every epoch the user
  holds of every readable workgroup (`--wg`: of that one), `GET /v1/workgroups/{wg}/pr-links/{epoch}/{tag}`. `pr show`
  reads the involvement instead, which carries the link as well - all tags in one read, `GET /v1/me/pr-involvement`
  (ADR-930; an older hub one read per tag) - and adds `involved`: every task and session that took part in the pull
  request with its roles and times, the task's number, title and the person behind its owner with their name, the
  commits of its pushes, and for a pull request no platform task touched a `note` that says so (ADR-650,
  `involvement.read`). `pr who` (`agent_platform.prwho`) answers who made it.
- `pr fix-conflicts` records that the person asked the task to work on the pull request (`involvement.record_ask`,
  `asked`); a refusal of that record never fails the command, whose instruction was sent already.
- `pr link --task` looks the tag up in the task's workgroup first: a pull request linked already is reported with its
  task (`created: false`) and never moved; otherwise `POST /v1/workgroups/{wg}/pr-links` under the workgroup's current
  epoch (refused while its rotation is owed, `rotation_pending`) with `origin = user:<the user>`.
- `pr unlink` deletes every link a person made (`DELETE .../{epoch}/{tag}`); a link the device registered is a fact of
  the task and stays (`kept`).
- The state of a pull request comes from the hub alone, never from a device (ADR-1316 work package P2, ADR-820):
  the row the hub keeps of a core repository's pull request (ADR-1137, `pullstate.Hub`) or, for `pr list` and `pr
  show`, of a covered repository's (`pullstate.ShownStates`), read in the organization of
  the link (`pr show` without a link: of its tasks, of `--wg`, else of every organization of the user, the first that
  keeps the repository). `pr list --org` adds `without_task`, the open pull requests the hub keeps that no task links,
  `without_link`, the open ones with a task the caller reads that no listed link names, `unread`, the repositories
  whose pull requests may be missing or old, and how many the hub cannot read or has not read yet (`_without_task`).
  Each state names `state_source: hub`, the hub's reader (`hub`) and one `state_line`;
  a read the hub cannot answer fully is `status_error` with its reason - a
  repository the hub does not keep (`not_kept`), no row (`no_row`), GitHub's error of the
  repository, a reader that is `throttled` (until when) or `not_configured`
  (`pullstate` module docstring). The kept state of ADR-608 (`watch`, `untold`) is printed as the hub serves it and
  decides no state. `--fresh` reads nothing more: the hub has no read on request, its answer is the current row with
  its read time and the note `fresh` (`pullstate.FRESH_NOTE`). `--no-status` skips the read. A link the hub knows as
  merged or closed (`outcome`) is not read: its `merge_state` is that outcome and its `pull` null.
- `pr fix-conflicts` sends the fixed platform instruction (`instruction`, version `INSTRUCTION_VERSION`, v3 of
  ADR-1088 section 9 from `agent_runner.github.fix_instruction` without its reason line; the same text as
  `web/src/core/pulls/instruction.ts`) as an ordinary prompt to the linked task (`tasks.task_prompt`), so the
  task's own session resolves the conflicts with a merge commit. It needs a conflict in the hub's row
  of a core repository (`pullstate.fixable`; `pr_no_conflict` with the `reason` otherwise, `pr_state_unavailable`
  with the `status_error` and `state_line` when the hub holds no row; for a link the hub knows as merged or closed
  that outcome, without a read) unless `--anyway`, and a linked task (`pr_not_linked`) unless `--task`
  names one; a pull request linked to
  several tasks needs `--task`.
- The auto-fix of ADR-1088 (`agent_platform.autofix`, while the hub has `auto_fix_conflicts` on): `pr list` and `pr
  show` read the `auto_fix` of the pull requests of the opened links by repository and number (`autofix.read`, per
  organization of the links) and give every opened link its pull request's `auto_fix`, `auto_fix_line` and
  `auto_fix_step` (null for one the hub does not hold, a locked link and while the feature is off). One the hub answers
  in another form is null too and counted as `auto_fix_unverified`; a read that fails is `auto_fix_error` and never
  fails the command. `pr auto-fix <pull> [on|off] [--wg]` shows or sets the setting of the pull request in each
  organization of its links (`autofix.read`, `autofix.put`).
- `pr show` also reads whether the pull request merges after Review 1 and by whose release, whatever became of it
  (`merge_release`, `merge_release_line`, `merge_release_error`; `mergeafter.shown`, ADR-1153).
"""

from __future__ import annotations

import argparse
import contextlib
import functools
import hashlib
import json
import re
from collections.abc import Iterator
from typing import Any, cast
from urllib.parse import urlencode

from agent_platform import autofix, involvement, mergeafter, refusals, tasks, tickets, weblinks
from agent_platform.account import Account, KeyRing, unverified
from agent_platform.commands import Context, Tree
from agent_platform.errors import PlatformError
from agent_platform.eventio import rows_of, uuid_argument
from agent_platform.hub import segment
from agent_platform.orgs import find_org, seal_epoch
from agent_platform.pullstate import FRESH_NOTE, Hub, ShownStates, fixable, outside
from agent_runner.crypto import context as crypto
from agent_runner.crypto.errors import CryptoError
from agent_runner.crypto.ids import is_uuid7
from agent_runner.crypto.log.state import WG
from agent_runner.github import fix_instruction

INSTRUCTION_VERSION = fix_instruction.INSTRUCTION_VERSION
INSTRUCTION = fix_instruction.INSTRUCTION
"""The platform instruction v3 (ADR-1088 section 9) as a person sends it, without the reason line that only the hub's
order carries; held by `agent_runner.github.fix_instruction` and imported here, so the tool, the hub and the web send
one text."""
PAGE = 200
OWNER, NAME, NUMBER = r"[A-Za-z0-9-]{1,39}", r"[A-Za-z0-9._-]{1,100}", r"([1-9][0-9]{0,9})"
URL = re.compile(rf"https://(?:www\.)?github\.com/({OWNER})/({NAME})/pull/{NUMBER}(?:[/?#]\S*)?", re.IGNORECASE)
SHORT = re.compile(rf"({OWNER})/({NAME})#{NUMBER}")
"""The two forms of `web/src/core/pulls/address.ts`."""
TAG = re.compile(r"[A-Za-z0-9_-]{43}")
NUMBER_MAX = 2**31 - 1
OUTCOMES = (None, "merged", "closed")
"""The `outcome` of a link row (`pr_link_outcome` of contracts/api/objects.json, or none)."""
AUTO_MERGE_SETTINGS = ("on", "off", "inherit")
AUTO_MERGE_STATES = (None, "waiting", "merging", "merged", "stopped")
AUTO_MERGE_REASONS = (
    "workgroup_off",
    "no_merge_account",
    "read_throttled",
    "read_failed",
    "not_tied",
    "not_core",
    "not_read_yet",
    "unread",
    "not_admin",
    "not_eligible",
    "closed",
    "waits_for",
    "earlier_open",
    "no_change_yet",
    "draft",
    "fork",
    "release_base",
    "base_not_allowed",
    "draft_hold",
    "guard",
    "review1",
    "review2",
    "checks",
    "migrations",
    "not_mergeable",
    "changes_requested",
    "pr_text",
    "merge_criteria",
    "protected_path",
    "rules_mixed",
    "rules_release",
    "merge_method",
    "approvals",
    "named_checks",
    "quiet_time",
    "files_unread",
    "heavy_rows",
    "summary_missing",
    "ready_writer_unavailable",
    "ready_stopped",
    "ready_unread",
    "executor_unavailable",
    "out_of_scope",
    "constraints_unjudged",
    "refused",
    "outdated",
    "stopped",
)
"""The closed list of `enums/auto-merge-reasons.json` (ADR-695 section 10 point 7), in the order the hub checks them."""
AUTO_MERGE_KEYS = frozenset({"setting", "conditions", "effective", "state", "reason", "refusals", "updated_at"})
"""The keys of every `pr_link_auto_merge`; `detail` comes only with a reason without facts (contracts/changes/
ADR-695.md, "Reasons without facts"), `class_reason` only with `not_eligible` (ADR-1276)."""
AUTO_MERGE_CLASS_REASONS = (
    "unread",
    "no_class",
    "not_asked",
    "class_declaration",
    "class_unconfirmed",
    "class_paths",
    "bugfix_without_test",
    "switch_on",
    "switch_unread",
)
"""`auto_merge_class_reason` of contracts/api/objects.json (ADR-1276 and its correction of 2026-12-16): why a head is in
no class, also why the class its pull request declares does not hold."""
_ASKED = (
    "an admin or a person with a merge grant asks for the merge (pr merge), or an admin sets a merge order"
    " (wg merge-orders)"
)
AUTO_MERGE_PERSON = {
    "not_admin": f"the hub could not confirm that a task of an admin created it: {_ASKED}",
    "not_eligible": _ASKED,
    "fork": "it comes from a fork: a person merges it",
    "release_base": "the hub merges no release by itself: a person merges it",
    "base_not_allowed": "the hub merges nothing into this base by itself: a person merges it",
    "protected_path": "it changes a protected path, or the hub could not rule that out: a person merges it",
    "rules_release": "it changes rules documents: an admin of its repository releases it",
}
"""Who can merge a head that waits for a reason no session can end (`auto_merge_line`): the conditions that keep the hub
from merging and no person."""
AUTO_MERGE_NEXT = {
    "draft": "the hub marks it ready once nothing else holds it",
    "draft_hold": "a person marks it ready",
    "review1": "the task repairs what a first review found, if there is one, and gets one without a merge blocker",
    "review2": "the task repairs what a second review found, if there is one, and gets one without a merge blocker",
    "checks": "the task waits for the running checks and repairs a red one",
    "not_mergeable": "the task resolves the conflict with the base, if GitHub reports one",
    "changes_requested": "the task makes the requested changes",
    "pr_text": "the task corrects the title or the text",
    "merge_method": (
        "a person allows a merge commit or a squash on the base in GitHub's settings, or the hub reads them again"
    ),
    "files_unread": "the hub reads the changed files again; the task splits a pull request of 3,000 files or more",
    "heavy_rows": "the task enters the results of the heavy test runs",
    "summary_missing": "the task adds the summary to the text",
    "ready_writer_unavailable": "a person marks it ready, or the hub once it can write again",
    "ready_stopped": "a person marks it ready",
    "ready_unread": (
        "the hub reads the draft hold, the approval rules and the heavy test runs again, or a person marks it ready"
    ),
    "refused": (
        "the hub tries again when the pull request changes, since GitHub or a check of the hub refused the merge"
    ),
    "outdated": (
        "the hub checks again by itself: the last attempt ended without a decision on this head, the hub itself merged"
        " the base into it, or another merge request or a merge freeze comes first"
    ),
    "stopped": "a person sets auto-merge again (pr auto-merge), or a new head comes",
}
"""What comes next and who does it - the hub, the task, a person - for a reason a pull request waits or is stopped for
(`auto_merge_line`); the web client says the same (`AUTO_MERGE_NEXT` of `core/pulls/autoMerge.ts`)."""
READ_DETAIL_KEYS = frozenset(
    {"source", "code", "status", "message", "at", "remaining", "reset_at", "reconcile_seconds"}
)
"""The keys of `auto_merge_read_detail` (contracts/api/objects.json): what the hub knows about a reason without facts
of the head (ADR-1316 P5)."""
_READ_TIME = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}Z")
CONDITION_LIMITS = {"github_approvals": 10, "quiet_minutes": 1440}
CHECKS_MAX = 20
CHECK_NAME = re.compile(r"\S(?:.{0,198}\S)?")
"""A check or status name of the conditions: 1-200 characters, no leading or trailing space."""

Pull = tuple[str, int]
"""`(repo, number)` with the repository as given or as GitHub spells it."""


def instruction(repo: str, number: int) -> str:
    """The platform instruction "fix merge conflicts" for `<owner>/<name>#<number>` as a person sends it, without the
    reason line that only the hub's order carries (`fix_instruction.instruction`)."""
    return fix_instruction.instruction(repo, number)


def parse_ref(text: str) -> Pull:
    """`(repo, number)` of a pull-request address or `owner/name#n` (module docstring)."""
    value = text.strip()
    found = URL.fullmatch(value) or SHORT.fullmatch(value)
    if found is None:
        raise PlatformError("invalid_argument", reason="pull_request")
    repo, number = f"{found.group(1)}/{found.group(2)}", int(found.group(3))
    if number > NUMBER_MAX or found.group(2) in (".", ".."):
        raise PlatformError("invalid_argument", reason="pull_request")
    return repo, number


def key_of(repo: str, number: int) -> Pull:
    """The comparison key of a pull request (GitHub names are case-insensitive)."""
    return repo.lower(), number


# --- links ---


def _origin(row: dict[str, Any]) -> str | None:
    """`device:<session>` or `user:<linked_by>` of a row with exactly one of them, else None."""
    session, person = row.get("session_id"), row.get("linked_by")
    if isinstance(session, str) and is_uuid7(session) and person is None:
        return f"device:{session}"
    if isinstance(person, str) and is_uuid7(person) and session is None:
        return f"user:{person}"
    return None


WATCH_KEYS = frozenset({"state", "checked_at", "conflict_since", "told_at", "current"})


def _watch(value: object) -> dict[str, Any] | None:
    """The hub's stored merge state of a link (ADR-608) when it has the contract's shape, else None."""
    if (
        not isinstance(value, dict)
        or set(value) != WATCH_KEYS
        or value["state"] not in ("clean", "conflict", "checking", "merged", "closed")
        or not isinstance(value["current"], bool)
    ):
        return None
    times = (value["checked_at"], value["conflict_since"], value["told_at"])
    if not isinstance(times[0], str) or not all(item is None or isinstance(item, str) for item in times[1:]):
        return None
    return dict(value)


def _untold(value: object) -> dict[str, Any] | None:
    """The hub's `untold` of a link (ADR-608, amendment of 2026-12-12): since when and why no session of the task was
    told of its current conflict, or no report read it, past the bound, and what `since` is (`basis`: `conflict`,
    `read` or `linked`), with the hub's `read` of the reason `reader` (why its reader does not keep the repository
    current: GitHub's code, status and message, the points remaining and when it reads again, ADR-1316 P3); None when
    the hub names none or it has not the contract's shape. The reason, the basis and the cause are the hub's, shown as
    they are (KONZEPT E-58)."""
    required = {"since", "basis", "reason"}
    if not isinstance(value, dict) or not required <= set(value) <= required | {"read"}:
        return None
    if not all(isinstance(value[key], str) for key in ("since", "basis", "reason")):
        return None
    shown: dict[str, Any] = {"since": value["since"], "basis": value["basis"], "reason": value["reason"]}
    if "read" in value:
        if not isinstance(value["read"], dict):
            return None
        shown["read"] = dict(value["read"])
    return shown


OBLIGATION_STATES = ("review", "fix", "met")
OBLIGATION_WORDS = {"review": "Merged, review pending", "fix": "Merged, fix pending"}
"""What a merge left open (ADR-1153), in the words of the web client's catalog (`pulls.obligation.*`); `met` has
none."""


def _obligation(value: object) -> dict[str, Any] | None:
    """The hub's `obligation` of a link (ADR-1153, `pr_link_obligation`): its state, when it opened and the fix pull
    request; None when the hub names none or it has not the contract's shape. The hub decides it (KONZEPT E-58)."""
    if not isinstance(value, dict) or set(value) != {"state", "opened_at", "fix"}:
        return None
    if value["state"] not in OBLIGATION_STATES or not isinstance(value["opened_at"], str):
        return None
    fix = value["fix"]
    return {"state": value["state"], "opened_at": value["opened_at"], "fix": fix if isinstance(fix, dict) else None}


def obligation_line(value: dict[str, Any] | None) -> str | None:
    """`Merged, review pending` or `Merged, fix pending` of the hub's obligation (ADR-1153); None without an open
    one."""
    return None if value is None else OBLIGATION_WORDS.get(value["state"])


def _count(value: object, limit: int) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and 0 <= value <= limit


def valid_conditions(value: object) -> bool:
    """The extra conditions of a link (ADR-695 D1): null, or an object of `github_approvals` (0-10), `checks` (0-20
    names) and `quiet_minutes` (0-1440), each optional."""
    if value is None:
        return True
    if not isinstance(value, dict) or not set(value) <= {*CONDITION_LIMITS, "checks"}:
        return False
    checks = value.get("checks", [])
    return (
        all(_count(value[key], limit) for key, limit in CONDITION_LIMITS.items() if key in value)
        and isinstance(checks, list)
        and len(checks) <= CHECKS_MAX
        and all(isinstance(name, str) and CHECK_NAME.fullmatch(name) for name in checks)
    )


def valid_auto_merge(value: object) -> bool:
    """The link's `auto_merge` as the hub serves it (`pr_link_auto_merge` of contracts/api/objects.json): setting,
    conditions, the hub's decision `effective`, `state`, `reason` of the closed list, its `detail` where the hub names
    one (absent otherwise), `refusals` and `updated_at`; optional `class_reason` of its closed list or null (ADR-1276,
    absent from a hub before it) and `merge_order`, the ID of the person's merge order that covers the link
    (ADR-1433)."""
    return (
        isinstance(value, dict)
        and set(value) - {"detail", "class_reason", "merge_order"} == AUTO_MERGE_KEYS
        and value.get("class_reason") in (None, *AUTO_MERGE_CLASS_REASONS)
        and ("merge_order" not in value or is_uuid7(value["merge_order"]))
        and value["setting"] in AUTO_MERGE_SETTINGS
        and valid_conditions(value["conditions"])
        and isinstance(value["effective"], bool)
        and value["state"] in AUTO_MERGE_STATES
        and (value["reason"] is None or value["reason"] in AUTO_MERGE_REASONS)
        and ("detail" not in value or (isinstance(value["detail"], dict) and set(value["detail"]) <= READ_DETAIL_KEYS))
        and isinstance(value["refusals"], int)
        and not isinstance(value["refusals"], bool)
        and value["refusals"] >= 0
        and (value["updated_at"] is None or isinstance(value["updated_at"], str))
    )


def _read_time(value: object) -> str | None:
    """A time of the hub's detail as a person reads it (`2026-12-15 19:13 UTC`), None for anything else."""
    if not isinstance(value, str) or _READ_TIME.fullmatch(value) is None:
        return None
    return f"{value[:10]} {value[11:16]} UTC"


def read_detail_text(detail: dict[str, Any]) -> str:
    """The hub's detail of a reason without facts as one text (ADR-1316 P5): `until <reset>`, `within <n> s`, the
    source of a failed read, and `GitHub: <code>, HTTP <status>, "<message>", <n> points left, at <time>` - each part
    only when the hub names it, `no cause named` for the device's read without any; empty when it names none. The tool
    shows what the hub answered and computes nothing."""
    parts: list[str] = []
    until = _read_time(detail.get("reset_at"))
    if until is not None:
        parts.append(f"until {until}")
    seconds = detail.get("reconcile_seconds")
    if isinstance(seconds, int) and not isinstance(seconds, bool):
        parts.append(f"within {seconds} s")
    if detail.get("source") in ("hub", "device"):
        parts.append(f"the {detail['source']}'s read")
    said: list[str] = []
    if isinstance(detail.get("code"), str):
        said.append(str(detail["code"]))
    if isinstance(detail.get("status"), int) and not isinstance(detail.get("status"), bool):
        said.append(f"HTTP {detail['status']}")
    if isinstance(detail.get("message"), str):
        said.append(f'"{detail["message"]}"')
    remaining = detail.get("remaining")
    if isinstance(remaining, int) and not isinstance(remaining, bool):
        said.append(f"{remaining} points left")
    at = _read_time(detail.get("at"))
    if at is not None:
        said.append(f"at {at}")
    if said:
        parts.append("GitHub: " + ", ".join(said))
    elif detail.get("source") == "device":
        parts.append("no cause named")  # a runner before ADR-1316 P5 reports no cause of its failed read
    return ", ".join(parts)


HEAD = re.compile(r"[0-9a-f]{40}")
HELD_KEYS = {
    "off": frozenset({"kind", "link", "by", "at", "via", "task_id", "reason"}),
    "task_closed": frozenset({"kind", "at", "reason"}),
    "rules_release": frozenset({"kind", "head_sha"}),
}
"""The keys of `pr_link_auto_merge_held` by its `kind` (contracts/api/objects.json)."""
HELD_LINKS = {
    "own": "this link",
    "other": "another link of the pull request, of task {task},",
    "other_workgroup": "a link of the pull request in another workgroup",
}
"""Whose link an `off` is that holds the pull request, by the hub's `link`."""


def valid_held(value: object) -> dict[str, Any] | None:
    """What holds the link's auto-merge where `auto_merge` cannot say it (contracts/changes/PR-LINK-HELD.md): a link of
    the pull request set `off` (`off`), its closed task (`task_closed`), or the head whose rules documents an admin
    releases (`rules_release`). None when the hub names none - also an older one - or a form this tool does not know:
    the line then says what `auto_merge` says."""
    if not isinstance(value, dict) or not isinstance(value.get("kind"), str):
        return None
    kind = value["kind"]
    if kind not in HELD_KEYS or set(value) != HELD_KEYS[kind]:
        return None
    if kind == "rules_release":
        return dict(value) if isinstance(value["head_sha"], str) and HEAD.fullmatch(value["head_sha"]) else None
    if _read_time(value["at"]) is None or value["reason"] not in (None, *AUTO_MERGE_REASONS):
        return None
    if kind == "off" and not (
        value["link"] in tuple(HELD_LINKS)
        # a support person is not told who set a link of another workgroup
        and (is_uuid7(value["by"]) or (value["by"] is None and value["link"] == "other_workgroup"))
        and value["via"] in (None, "person", "session")
        # only a link of another workgroup names no task
        and (value["task_id"] is None if value["link"] == "other_workgroup" else is_uuid7(value["task_id"]))
    ):
        return None
    return dict(value)


def release_command(pull: Pull, head: str | None) -> str:
    """The command with which an admin of the repository releases the rules documents of `pull` at `head` (ADR-4767);
    without a known head the one that releases the present one."""
    named = "" if head is None else f" --head {head}"
    return f"agent-platform pr release-rules --repo {pull[0]} --pr {pull[1]}{named}"


def _held_text(held: dict[str, Any], *, task: str | None, pull: Pull | None, name: str | None) -> str:
    """What `auto_merge_line` adds for a link without a state: who or what holds it, the last reason the hub stored and
    what lifts it. `name`: the name of the person who set it `off`, their ID without one."""
    last = "" if held["reason"] is None else f"; the last reason before was {held['reason']}"
    if held["kind"] == "task_closed":
        return f" - its task is closed since {_read_time(held['at'])}{last}; the hub merges only for an open task"
    whose = HELD_LINKS[held["link"]].format(task=held["task_id"])
    acted = {"person": "", "session": " through a session", None: ""}[held["via"]]
    by = "" if held["by"] is None else f" by {name or held['by']}"
    text = f" - {whose} was set off{by}{acted} on {_read_time(held['at'])}{last}"
    if held["link"] == "other_workgroup":
        return f"{text}; a person who may write in that workgroup takes it back there"
    if task is None or pull is None:
        return text
    command = f"agent-platform pr auto-merge --task {task} --pr {pull[0]}#{pull[1]} inherit"
    return f"{text}; a person takes it back with: {command}"


def auto_merge_line(
    value: dict[str, Any] | None,
    held: dict[str, Any] | None = None,
    *,
    task: str | None = None,
    pull: Pull | None = None,
    name: str | None = None,
) -> str | None:
    """`Auto-merge: <state> - <reason>` of the hub's answer (the tool decides nothing, KONZEPT E-58): without a state
    the setting, whether the hub has it in effect and, by `held` (`valid_held`), who or what holds it, with the command
    for the link of `task` to `pull` that takes an `off` back (`_held_text`); `rules_release` with the one command that
    releases it (`release_command`); a reason without facts with the hub's detail (`read_detail_text`,
    ADR-1316 P5), for example `Auto-merge: waiting - read_throttled until 2026-12-15 19:13 UTC, GitHub: rate_limited,
    HTTP 403, "API rate limit exceeded for installation ID 1."`; `not_eligible` with why the head is in no class
    (`not_eligible: <class_reason>`, ADR-1276); a head that waits for a reason only a person ends with who can merge it
    (`AUTO_MERGE_PERSON`); a head that waits or is stopped for another reason with what comes next and who does it
    (`AUTO_MERGE_NEXT`), where there is something to say; null without an `auto_merge` (an older hub)."""
    if value is None:
        return None
    if value["state"] is None:
        effect = "in effect" if value["effective"] else "not in effect"
        text = f"Auto-merge: {value['setting']} ({effect})"
    else:
        text = f"Auto-merge: {value['state']}"
    if value["reason"] is not None:
        text += f" - {value['reason']}"
        if value["reason"] == "not_eligible" and value.get("class_reason") is not None:
            text += f": {value['class_reason']}"
    detail = read_detail_text(value["detail"]) if value.get("detail") else ""
    if detail:
        text += f" {detail}"
    if value["refusals"]:
        text += f" (refusals: {value['refusals']})"
    released = held is not None and held["kind"] == "rules_release"
    if value["state"] is None and held is not None and not released:
        text += _held_text(held, task=task, pull=pull, name=name)
    if value["state"] == "waiting" and value["reason"] == "rules_release" and pull is not None:
        command = release_command(pull, cast(dict[str, Any], held)["head_sha"] if released else None)
        text += f" ({AUTO_MERGE_PERSON['rules_release']} with: {command})"
    elif value["state"] == "waiting" and value["reason"] in AUTO_MERGE_PERSON:
        text += f" ({AUTO_MERGE_PERSON[value['reason']]})"
    elif value["state"] in ("waiting", "stopped") and value["reason"] in AUTO_MERGE_NEXT:
        text += f" (next: {AUTO_MERGE_NEXT[value['reason']]})"
    return text


LINK_STATES = ("open", "ended", "unknown")


def _link_state(row: dict[str, Any]) -> dict[str, Any]:
    """The state the hub stored for the link, its reason and its age class (contracts/changes/PULLS-LINK-STATES.md) as
    it serves them; all null from a hub before it. The tool decides none of them (KONZEPT E-58)."""
    state, reason, age = row.get("state"), row.get("state_reason"), row.get("age")
    if state not in LINK_STATES:
        return {"link_state": None, "link_state_reason": None, "link_age": None}
    return {
        "link_state": state,
        "link_state_reason": reason if isinstance(reason, str) else None,
        "link_age": age if isinstance(age, str) else None,
    }


def open_row(
    org: str, wg: str, epoch: object, tag: object, row: dict[str, Any], *, ring: KeyRing
) -> dict[str, Any] | None:
    """The link item of a hub row of workgroup `wg` (module docstring), None when it does not verify."""
    task, origin, sealed = row.get("task_id"), _origin(row), row.get("sealed")
    outcome, outcome_at = row.get("outcome"), row.get("outcome_at")
    merge, held = row.get("auto_merge"), valid_held(row.get("auto_merge_held"))
    owed = _obligation(row.get("obligation"))
    if (
        (merge is not None and not valid_auto_merge(merge))
        or not isinstance(epoch, int)
        or isinstance(epoch, bool)
        or epoch < 1
        or not isinstance(tag, str)
        or TAG.fullmatch(tag) is None
        or not isinstance(task, str)
        or not is_uuid7(task)
        or origin is None
        or not (sealed is None or isinstance(sealed, str))
        or outcome not in OUTCOMES
        or (outcome is None) != (outcome_at is None)
        or not (outcome_at is None or isinstance(outcome_at, str))
    ):
        return None
    item: dict[str, Any] = {
        "org_id": org,
        "wg_id": wg,
        "epoch": epoch,
        "tag": tag,
        "task_id": task,
        "session_id": row.get("session_id"),
        "linked_by": row.get("linked_by"),
        "origin": "device" if origin.startswith("device:") else "person",
        "created_at": row.get("created_at"),
        "outcome": outcome,
        "outcome_at": outcome_at,
        **_link_state(row),
        "repo": None,
        "number": None,
        "watch": _watch(row.get("watch")),
        "untold": _untold(row.get("untold")),
        "adopted": None,
        "auto_merge": merge,
        "auto_merge_held": held,
        "auto_merge_line": auto_merge_line(merge, held),
        "obligation": owed,
        "obligation_line": obligation_line(owed),
        # the pull request's auto-fix, read by repository and number once the link is opened (`_with_auto_fix`)
        **dict.fromkeys(FIX_FIELDS),
    }
    key = ring.get((WG, wg, epoch))
    if key is None:
        return {**item, "details": "locked"}
    if sealed is None:
        return {**item, "details": "unavailable"}
    try:
        repo, number, adopted = crypto.open_pr_link_body(
            crypto.pr_link_body_key(key),
            crypto.pr_link_key(key),
            wg_id=wg,
            epoch=epoch,
            tag=tag,
            task_id=task,
            origin=origin,
            sealed=sealed,
        )
    except CryptoError:
        return None
    line = auto_merge_line(merge, held, task=task, pull=(repo, number))
    return {
        **item,
        "repo": repo,
        "number": number,
        "adopted": adopted,
        "auto_merge_line": line,
        "details": "available",
    }


def _with_holders(account: Account, links: list[dict[str, Any]]) -> None:
    """Name the person who set a link of the pull request `off` in its line, by the verified member names of the
    organization; a person they do not name stays the ID. Nothing is read where no `off` holds a link."""
    for link in links:
        held = link["auto_merge_held"]
        if held is None or held["kind"] != "off" or held["by"] is None or link["repo"] is None:
            continue
        name = account.names(str(link["org_id"])).members.get(held["by"])
        pull = (str(link["repo"]), int(link["number"]))
        link["auto_merge_line"] = auto_merge_line(
            link["auto_merge"], held, task=str(link["task_id"]), pull=pull, name=name
        )


def _page(account: Account, wg: str, query: dict[str, Any]) -> dict[str, Any]:
    return account.call("GET", f"/v1/workgroups/{segment(wg)}/pr-links?{urlencode(query)}")


def _older_hub(error: PlatformError) -> bool:
    """A hub before PR-LIST-OPEN refuses the unknown query parameter `state` without a pointer (03-api.md section 1);
    the hub of PR-LIST-OPEN never refuses `state=open`."""
    return error.fields.get("hub_error") == "request_invalid" and not error.detail


OPEN, UNKNOWN, OBLIGATION = "open", "unknown", "obligation"
"""The lists of `pr list` besides every link (`state` of `GET /v1/workgroups/{wg}/pr-links`): the links whose pull
request the hub holds as open (PR-LIST-OPEN), those it cannot say a state of (PULLS-LINK-STATES, `--unknown`) and the
links whose merge obligation is open (ADR-1153, `--obligations`)."""
GOING = (OPEN, UNKNOWN)
"""The lists of every link nobody knows an end of: what `pr name` and `pr same` read, since a link the hub has no name
of yet is an unknown one."""


def _pages(
    account: Account,
    wg: str,
    task: str | None,
    listed: str | None,
    titles: dict[str, Any],
) -> Iterator[dict[str, Any]]:
    """The rows of the workgroup's list, page by page; `listed` `OPEN`: only the links the hub keeps as open
    (`state=open`, PR-LIST-OPEN; of a workgroup the counted link of each pull request, PR-LINK-SAME), or every link
    from a hub before it; `UNKNOWN`: only those whose state the hub does not know (PULLS-LINK-STATES), none from a hub
    before it, whose open list holds them (`titles` gets the mark `NO_STATES`); `OBLIGATION`: only the links whose merge
    obligation is open (`state=obligation`, ADR-1153); None every link. `titles` collects the hub's `titles` of every
    page (the newest stored `task.meta` of each listed task) and is emptied with `None` under `OLDER` when a page has
    none (a hub before it)."""
    cursor: str | None = None
    state = {} if listed is None else {"state": listed}
    while True:
        query = {"limit": PAGE, **({"task": task} if task else {}), **state, **({"cursor": cursor} if cursor else {})}
        try:
            answer = _page(account, wg, query)
        except PlatformError as error:
            if listed == UNKNOWN and error.fields.get("hub_error") == "request_invalid":
                titles[NO_STATES] = None
                return
            if listed != OPEN or not state or not _older_hub(error):
                raise
            state = {}
            continue
        sent = answer.get("titles")
        if isinstance(sent, dict):
            titles.update(sent)
        else:
            titles[OLDER] = None
        yield from rows_of(answer, "items")
        following = answer.get("next_cursor")
        if not isinstance(following, str) or not following or following == cursor:
            return
        cursor = following


OLDER = ""
"""The mark in the collected titles of a list page without `titles` (a hub before PR-LIST-OPEN)."""
NO_STATES = "no-states"
"""The mark in the collected titles of a hub that refuses `state=unknown` (one before PULLS-LINK-STATES)."""
NO_STATES_NOTE = "this hub does not store the state of a link yet: `pr list` shows every link without a known end"
"""Why `pr list --unknown` lists nothing there."""


def title_key(task_id: str, stored: dict[str, Any]) -> str:
    """The key of a verified title in `titles.json` (`state.Home.load_titles`): the SHA-256 of the task and the exact
    stored event, so another event, or the same one named for another task, is another key and is verified."""
    text = json.dumps([task_id, stored], sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(text.encode()).hexdigest()


def _titled(
    account: Account,
    org: str,
    wg: str,
    items: list[dict[str, Any]],
    task: str | None = None,
    *,
    sent: dict[str, Any] | None = None,
    fresh: bool = False,
) -> None:
    """Each item's verified task title. From the hub's `titles` of the list (`sent`, PR-LIST-OPEN): only the listed
    tasks' newest title events, each verified once and then taken from `titles.json` while it is unchanged (`fresh`
    verifies every one again); an event that does not verify names no title. Without them (a hub before it, or a
    single link) every title event of the workgroup is read (with `task` only that task's)."""
    if not items:
        return
    if sent is None or OLDER in sent:
        found = tasks.titles(account, org, wg, task)
        for item in items:
            item["title"] = found.get(item["task_id"])
        return
    known = account.home.load_titles()
    learned = False
    names: dict[str, str | None] = {}
    for task_id in dict.fromkeys(str(item["task_id"]) for item in items):
        stored = sent.get(task_id)
        if not isinstance(stored, dict):
            names[task_id] = None
            continue
        key = title_key(task_id, stored)
        if not fresh and key in known:
            names[task_id] = known[key]
            continue
        title = involvement.open_title(account, (org, wg), task_id, stored)
        names[task_id] = title
        if title is not None:
            known.pop(key, None)
            known[key], learned = title, True
    if learned:
        # a cache: a write that fails (a full disk, a directory another process changes) costs only the next
        # verification and never fails the read command
        with contextlib.suppress(OSError):
            account.home.save_titles(known)
    for item in items:
        item["title"] = names[str(item["task_id"])]


def _rows(
    account: Account, wg: str, task: str | None, lists: tuple[str | None, ...], titles: dict[str, Any]
) -> Iterator[dict[str, Any]]:
    """The rows of several lists (`_pages`), without a link an earlier list held already: its state may change between
    the reads. Within one list every row stays, so one that does not verify is counted."""
    before: set[tuple[str, str]] = set()
    for listed in lists:
        seen: set[tuple[str, str]] = set()
        for row in _pages(account, wg, task, listed, titles):
            key = (str(row.get("epoch")), str(row.get("tag")))
            seen.add(key)
            if key not in before:
                yield row
        before |= seen


def raw_pages(account: Account, wg: str) -> Iterator[dict[str, Any]]:
    """The rows of the workgroup's links that go on as the hub sends them, page by page (`GOING`; `pr same`)."""
    return _rows(account, wg, None, GOING, {})


def wg_links(
    account: Account,
    org: str,
    wg: str,
    task: str | None,
    *,
    lists: tuple[str | None, ...] = (None,),
    fresh: bool = False,
    collected: dict[str, Any] | None = None,
) -> tuple[list[dict[str, Any]], int]:
    """The opened links of a workgroup (of one task) in `lists` (`_pages`; without it every link) and the number of rows
    left out, each with its task's title (`_titled`). `collected`, an empty dictionary of the caller, takes the titles
    and marks of the pages (`_pages`)."""
    ring = account.keys(org)
    items: list[dict[str, Any]] = []
    skipped = 0
    sent: dict[str, Any] = {} if collected is None else collected
    for row in _rows(account, wg, task, lists, sent):
        opened = open_row(org, wg, row.get("epoch"), row.get("tag"), row, ring=ring)
        if opened is None or (task is not None and opened["task_id"] != task):
            skipped += 1
            continue
        items.append(opened)
    _titled(account, org, wg, items, task, sent=sent, fresh=fresh)
    return items, skipped


def _readable(account: Account, org: str) -> list[str]:
    state = account.org_log(org).state
    return [wg for wg in sorted(state.workgroups) if state.can_read(account.user_id, WG, wg)]


def _places(account: Account, wg: str | None) -> list[tuple[str, str]]:
    """`(org, wg)` of every readable workgroup of the user, or of `wg` alone."""
    if wg is not None:
        return [(find_org(account, uuid_argument(wg)), wg)]
    orgs = [str(item.get("org_id")) for item in account.me().get("orgs", []) if isinstance(item, dict)]
    return [(org, found) for org in orgs for found in _readable(account, org)]


def readable_places(account: Account) -> list[tuple[str, str]]:
    """`(org, wg)` of every workgroup the user reads in any of their organizations."""
    return _places(account, None)


def lookup(account: Account, pull: Pull, wg: str | None = None) -> list[dict[str, Any]]:
    """Every link of the pull request under every epoch the user holds (of `wg`, else of every readable workgroup)."""
    repo, number = pull
    found: list[dict[str, Any]] = []
    for org, place in _places(account, wg):
        ring = account.keys(org)
        here: list[dict[str, Any]] = []
        for epoch in sorted(slot[2] for slot in ring if slot[:2] == (WG, place)):
            tag = crypto.pr_link_tag(crypto.pr_link_key(ring[(WG, place, epoch)]), repo, number)
            try:
                row = account.call("GET", f"/v1/workgroups/{segment(place)}/pr-links/{epoch}/{tag}")
            except PlatformError as error:
                if error.fields.get("hub_error") == "not_found":
                    continue
                raise
            opened = open_row(org, place, epoch, tag, row, ring=ring)
            if opened is not None:
                here.append({**opened, "repo": opened["repo"] or repo, "number": number})
        _titled(account, org, place, here)
        found.extend(here)
    return found


# --- the state, from the hub alone ---


def _ended(item: dict[str, Any]) -> None:
    """The state fields of an item: the `outcome` the hub keeps on its link (merged or closed), else none yet."""
    ended = item.get("outcome")
    item.update(
        pull=None,
        merge_state=ended,
        state_source=None if ended is None else "hub",
        state_current=ended is not None,
        status_error=None,
        hub=None,
        state_line=None if ended is None else f"state_source: hub, the link's outcome: {ended}",
    )


def _with_states(states: ShownStates, items: list[dict[str, Any]]) -> None:
    """Add `pull`, `merge_state`, `state_source`, `state_current`, `status_error`, `hub` and `state_line` to the items
    (module docstring): one the hub knows as merged or closed takes that `outcome`; every other one that names a pull
    request takes the hub's row, read per organization and repository (`ShownStates.rows`)."""
    groups: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for item in items:
        _ended(item)
        if item["repo"] is not None and item["merge_state"] is None:
            groups.setdefault((str(item["org_id"]), str(item["repo"]).lower()), []).append(item)
    for (org, _), group in groups.items():
        found = states.rows(org, str(group[0]["repo"]), list(dict.fromkeys(int(item["number"]) for item in group)))
        for item in group:
            item.update(found[int(item["number"])])


def _without_task(states: ShownStates, org: str, links: list[dict[str, Any]]) -> dict[str, Any]:
    """What `pr list --org` adds to the links: `without_task`, the open pull requests the hub keeps that no task links
    (`ShownStates.without_task`, without one of `links`: a link the hub cannot tie to its pull request is opened here
    alone), each with its address and state, `without_link`, the open ones whose row names a task the caller reads and
    that none of `links` names (`ShownStates.with_task`: the hub recorded the task from the title alone, so the pull
    request would be in neither list), each with that `task` as well, `unread`, the repositories the hub cannot read or
    has not read yet, with the reason, and their numbers `unreadable_total` and `pending_total`, which the hub says to a
    member it does not tell the names (`ShownStates.totals`)."""
    linked = {key_of(str(link["repo"]), int(link["number"])) for link in links if link["repo"] is not None}

    def unlinked(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
        return [
            {"org_id": org, **item, "url": f"https://github.com/{item['repo']}/pull/{item['number']}"}
            for item in items
            if key_of(str(item["repo"]), int(item["number"])) not in linked
        ]

    return {
        "without_task": unlinked(states.without_task(org)),
        "without_link": unlinked(states.with_task(org)),
        "unread": [{"org_id": org, **item} for item in states.unread(org)],
        **states.totals(org),
    }


def _error_code(error: PlatformError) -> str:
    return str(error.fields.get("hub_error") or error.fields.get("reason") or error.code)


def _with_auto_fix(account: Account, links: list[dict[str, Any]]) -> dict[str, Any]:
    """Give every opened link its pull request's `auto_fix`, `auto_fix_line` and `auto_fix_step` (ADR-1088 section 10),
    read by repository and number per organization of the links (`autofix.read`) while the hub has the feature on.
    Answers `auto_fix_unverified` (pull requests the hub answered in another form, left null) and `auto_fix_error`
    (the code of a read that failed, whose links stay null; the command never fails for it)."""
    named = [link for link in links if link["repo"] is not None]
    result: dict[str, Any] = {"auto_fix_unverified": 0, "auto_fix_error": None}
    if not named:
        return result
    try:
        if not autofix.enabled(account):
            return result
    except PlatformError as error:
        refusals.not_read("auto_fix", error)
        return {**result, "auto_fix_error": _error_code(error)}
    for org in dict.fromkeys(str(link["org_id"]) for link in named):
        mine = [link for link in named if link["org_id"] == org]
        try:
            found, dropped = autofix.read(account, org, [(str(link["repo"]), int(link["number"])) for link in mine])
        except PlatformError as error:
            refusals.not_read("auto_fix", error, org_id=org)
            result["auto_fix_error"] = _error_code(error)
            continue
        result["auto_fix_unverified"] += dropped
        for link in mine:
            held = found[autofix.named((str(link["repo"]), int(link["number"])))]
            link.update(cast(dict[str, Any], autofix.fields(held)))
    return result


def _task_row(account: Account, task: str) -> dict[str, Any]:
    """The task row."""
    return cast(dict[str, Any], tasks.task_answer(account, uuid_argument(task))["task"])


def _with_urls(account: Account, items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Each link or task item with the link of its task (`url`, `weblinks`), from the organization it names."""
    return [{**item, **weblinks.linked(account, item.get("org_id"), item)} for item in items]


# --- commands ---


def pr_list(
    account: Account,
    where: tuple[str | None, str | None, str | None],
    status: bool,
    *,
    fresh: bool = False,
    listed: str | None = OPEN,
) -> dict[str, Any]:
    """The links of a workgroup, a task or an org (`where = (wg, task, org)`, exactly one set) with their state:
    `listed` `OPEN` the open ones the hub keeps (`state=open`), None every link (also those that ended), `UNKNOWN` those
    whose state the hub does not know, each with its reason (`link_state_reason`), `OBLIGATION` the merged ones whose
    merge obligation is open (`state=obligation`, ADR-1153: "merged, review pending" or "merged, fix pending", the open
    work a merge left). The state is the hub's row of each pull request (module docstring); `fresh`
    verifies every title again and adds the note `fresh`; the note `unknown` says that a hub stores no states yet.
    With an org, a list of open pull requests (`OPEN`, None) and `status` it adds `_without_task`."""
    wg, task, org = where
    if task is not None:
        row = _task_row(account, task)
        groups = [(find_org(account, str(row["wg_id"])), str(row["wg_id"]))]
    else:
        groups = _groups(account, wg, org)
    links: list[dict[str, Any]] = []
    skipped, stateless = 0, False
    for place_org, place_wg in groups:
        sent: dict[str, Any] = {}
        items, left_out = wg_links(account, place_org, place_wg, task, lists=(listed,), fresh=fresh, collected=sent)
        links.extend(items)
        skipped += left_out
        stateless = stateless or NO_STATES in sent
    more: dict[str, Any] = {}
    if status:
        states = ShownStates(account)
        _with_states(states, links)
        if org is not None and listed in (OPEN, None):
            more = _without_task(states, uuid_argument(org), links)
    # the auto-fix fields first: `_with_urls` copies each link
    fix = _with_auto_fix(account, links)
    noted = {"fresh": FRESH_NOTE} if fresh and status else {}
    if stateless:
        noted["unknown"] = NO_STATES_NOTE
    return {"links": _with_urls(account, links), **more, "unverified": skipped, **fix, **noted}


def _state_orgs(account: Account, found: dict[str, Any], links: list[dict[str, Any]], wg: str | None) -> list[str]:
    """The organizations whose hub state is read for a pull request, in order: of its links, of the tasks that took
    part in it, of `wg`, else every organization of the user."""
    named = [str(item["org_id"]) for item in [*links, *found["tasks"]]]
    if wg is not None:
        named.append(find_org(account, wg))
    if not named:
        named = [str(item.get("org_id")) for item in account.me().get("orgs", []) if isinstance(item, dict)]
    return list(dict.fromkeys(named))


def _shown_state(states: ShownStates, orgs: list[str], repo: str, number: int) -> dict[str, Any]:
    """The hub's state of the pull request in the first organization that keeps its repository, as a core or as a
    covered one; `not_kept` when none does."""
    for org in orgs:
        if states.keeps(org, repo):
            return states.read(org, repo, number)
    return outside(repo, number)


def _groups(account: Account, wg: str | None, org: str | None) -> list[tuple[str, str]]:
    """`(org, wg)` of `--wg`, or of every workgroup of `--org` the user reads (`no_org` for an org not theirs)."""
    if wg is not None:
        return [(find_org(account, uuid_argument(wg)), wg)]
    org = uuid_argument(str(org))
    if org not in {str(item.get("org_id")) for item in account.me().get("orgs", []) if isinstance(item, dict)}:
        raise PlatformError("no_org")
    return [(org, found) for found in _readable(account, org)]


def _stale_people(value: object) -> list[dict[str, Any]] | None:
    """`stale_people` of a list answer (contracts/changes/PR-STALE-BY-PERSON.md) when it has the contract's form,
    else None."""
    if not isinstance(value, list):
        return None
    found: list[dict[str, Any]] = []
    for item in value:
        if (
            not isinstance(item, dict)
            or set(item) != {"person_id", "count"}
            or not is_uuid7(item["person_id"])
            or not _count(item["count"], 2**53 - 1)
            or item["count"] < 1
        ):
            return None
        found.append({"person_id": item["person_id"], "count": item["count"]})
    # each person once, as the web client's parser asks (`web/src/core/pulls/links.ts` `parseStalePeople`)
    return found if len({item["person_id"] for item in found}) == len(found) else None


def pr_by_person(account: Account, where: tuple[str | None, str | None, str | None]) -> dict[str, Any]:
    """`pr list --by-person`: per workgroup of `--wg` or `--org` the open pull requests older than 24 hours per
    responsible person, exactly as the hub counts them (`stale_people` of the first page of the open list, one request
    of one row per workgroup; contracts/changes/PR-STALE-BY-PERSON.md), each person with the name the member directory
    shows (`tickets.person_names`; null for a person it does not name). The tool counts nothing itself: a hub whose
    feature `pulls_stale_by_person` is off, or an older one, sends no `stale_people` and the workgroup has `people`
    null; a malformed answer is `response_invalid`."""
    wg, task, org = where
    if task is not None:
        raise PlatformError("invalid_argument", reason="by_person")
    found: list[dict[str, Any]] = []
    # the member directory of an organization is read once, however many of its workgroups name persons
    named = functools.cache(lambda place: tickets.person_names(account, place))
    for place_org, place_wg in _groups(account, wg, org):
        try:
            answer = _page(account, place_wg, {"state": "open", "limit": 1})
        except PlatformError as error:
            if not _older_hub(error):
                raise
            answer = {}
        counts, sent = answer.get("counts"), answer.get("stale_people")
        people = None if sent is None else _stale_people(sent)
        stale = counts.get("stale") if isinstance(counts, dict) else None
        if sent is not None and (people is None or not _count(stale, 2**53 - 1)):
            raise unverified("response_invalid")
        if people is not None:
            names = named(place_org)
            people = [{**item, "name": names.get(item["person_id"])} for item in people]
        found.append({"org_id": place_org, "wg_id": place_wg, "stale": stale, "people": people})
    return {"workgroups": found}


def pr_show(account: Account, ref: str, wg: str | None, status: bool, *, fresh: bool = False) -> dict[str, Any]:
    """A pull request: its links (task, session, who linked it, the hub's outcome), every task and session involved in
    it with their roles (ADR-650, `involvement.read`) and its state: the outcome of its link, else the hub's row
    (module docstring)."""
    repo, number = parse_ref(ref)
    found = involvement.read(account, _places(account, wg), (repo, number), ref, open_row)
    links = _with_urls(account, found["links"])
    _with_holders(account, links)
    involved = {key: found[key] for key in ("tasks", "entries", "platform", "note", "truncated", "unread")}
    result: dict[str, Any] = {
        "repo": repo,
        "number": number,
        "links": links,
        "involved": {
            **involved,
            "tasks": _with_urls(account, found["tasks"]),
            "entries": _with_urls(account, found["entries"]),
        },
        "unverified": found["unverified"],
        **_with_auto_fix(account, links),
    }
    # the pull request's own auto-fix: the one its links carry (all name the same pull request)
    held = next((link for link in links if link["auto_fix"] is not None), None)
    result.update({key: None if held is None else held[key] for key in FIX_FIELDS})
    kept = next((link["watch"] for link in links if link.get("watch") is not None), None)
    if not status:
        return result
    name = str(links[0]["repo"]) if links else repo
    shown: dict[str, Any] = {"outcome": links[0]["outcome"] if links else None}
    _ended(shown)
    # the state of the organization of its link, else of the tasks that took part (ADR-650), never of a device
    states, orgs = ShownStates(account), _state_orgs(account, found, links, wg)
    if shown["merge_state"] is None:
        shown.update(_shown_state(states, orgs, name, number))
    # a release stands until an admin takes it back, also after the merge; only a core repository takes one, which
    # `Hub.repos` alone says
    released = mergeafter.shown(
        account, lambda: next((org for org in orgs if name.lower() in states.hub.repos(org)), None), name, number
    )
    fields = ("pull", "merge_state", "state_source", "state_current", "status_error", "hub", "state_line")
    return {
        **result,
        **{key: shown[key] for key in fields},
        **released,
        "watch": kept,
        "fixable": fixable(shown["pull"]),
        **({"fresh": FRESH_NOTE} if fresh else {}),
    }


def pr_link(account: Account, ref: str, task: str) -> dict[str, Any]:
    """Link the pull request to the task under the workgroup's current epoch, or report the link it has."""
    repo, number = parse_ref(ref)
    row = _task_row(account, task)
    wg = str(row["wg_id"])
    org = find_org(account, wg)
    existing = lookup(account, (repo, number), wg)
    if existing:
        return {"created": False, "link": _with_urls(account, existing[:1])[0]}
    epoch = seal_epoch(account.org_log(org).state, WG, wg)
    ring = account.keys(org)
    key = ring.get((WG, wg, epoch))
    if key is None:
        raise PlatformError("hub_refused", reason="epoch_stale")
    tag = crypto.pr_link_tag(crypto.pr_link_key(key), repo, number)
    sealed = crypto.seal_pr_link(
        crypto.pr_link_body_key(key),
        wg_id=wg,
        epoch=epoch,
        tag=tag,
        task_id=task,
        origin=f"user:{account.user_id}",
        repo=repo,
        number=number,
    )
    body = {"epoch": epoch, "tag": tag, "sealed": sealed, "task_id": task}
    answer = account.call("POST", f"/v1/workgroups/{segment(wg)}/pr-links", body)
    link = answer.get("link")
    opened = open_row(org, wg, epoch, tag, link, ring=ring) if isinstance(link, dict) else None
    if opened is None or key_of(str(opened["repo"]), number) != key_of(repo, number):
        raise unverified("response_invalid")
    _titled(account, org, wg, [opened])
    return {"created": answer.get("created") is True, "link": _with_urls(account, [opened])[0]}


def pr_unlink(account: Account, ref: str, wg: str | None) -> dict[str, Any]:
    """Remove every link of the pull request a person made; a device's link stays."""
    pull = parse_ref(ref)
    links = lookup(account, pull, wg)
    if not links:
        raise PlatformError("pr_not_linked")
    removed: list[dict[str, Any]] = []
    for link in links:
        if link["origin"] == "person":
            target = f"/v1/workgroups/{segment(link['wg_id'])}/pr-links/{link['epoch']}/{segment(link['tag'])}"
            account.call("DELETE", target)
            removed.append(link)
    kept = [link for link in links if link["origin"] == "device"]
    return {
        "repo": pull[0],
        "number": pull[1],
        "unlinked": _with_urls(account, removed),
        "kept": _with_urls(account, kept),
    }


def _chosen_task(links: list[dict[str, Any]], task: str | None) -> str:
    linked = sorted({str(link["task_id"]) for link in links})
    if task is not None:
        if linked and task not in linked:
            raise PlatformError("invalid_argument", reason="linked_elsewhere", tasks=linked)
        return task
    if not linked:
        raise PlatformError("pr_not_linked")
    if len(linked) > 1:
        raise PlatformError("invalid_argument", reason="ambiguous", tasks=linked)
    return linked[0]


def fix_conflicts(account: Account, ref: str, task: str | None, wg: str | None, *, anyway: bool) -> dict[str, Any]:
    """Send the platform instruction to the task the pull request is linked to (module docstring)."""
    repo, number = parse_ref(ref)
    links = lookup(account, (repo, number), wg)
    chosen = _chosen_task(links, None if task is None else uuid_argument(task))
    mine = [link for link in links if link["task_id"] == chosen]
    shown = str(mine[0]["repo"] or repo) if mine else repo
    task_wg = str(_task_row(account, chosen)["wg_id"])
    state: dict[str, Any] = {"pull": None, "merge_state": None, "status_error": None, "state_line": None}
    if not anyway:
        ended = mine[0]["outcome"] if mine else None
        if ended is not None:  # the hub knows it merged or closed: nothing to fix, nothing to read
            raise PlatformError("pr_no_conflict", reason=ended)
        state = Hub(account).read(find_org(account, task_wg), shown, number)
        line = state["state_line"]
        if state["pull"] is None:
            raise PlatformError("pr_state_unavailable", reason=state["status_error"], state_line=line)
        if not fixable(state["pull"]):
            raise PlatformError("pr_no_conflict", reason=state["merge_state"], state_line=line)
    pull = state["pull"]
    text = instruction(shown, number)
    sent = tasks.task_prompt(account, chosen, text)
    asked = involvement.record_ask(account, task_wg, (shown, number), chosen)
    return {
        **sent,
        "asked": asked,
        "repo": shown,
        "number": number,
        "instruction_version": INSTRUCTION_VERSION,
        "instruction": text,
        "pull": pull,
        "merge_state": state["merge_state"],
        "status_error": state["status_error"],
        "state_line": state["state_line"],
    }


FIX_FIELDS = ("auto_fix", "auto_fix_line", "auto_fix_step")


def _auto_fix_of(account: Account, org: str, pull: autofix.Ref, setting: str | None) -> dict[str, Any] | None:
    """The pull request's `auto_fix` in organization `org` as the hub holds it (`autofix.read`; None when it does not
    hold it there, `response_invalid` for one of another form), or after setting it (`autofix.put`; None for `404`)."""
    if setting is None:
        found, dropped = autofix.read(account, org, [pull])
        if dropped:
            raise unverified("response_invalid")
        return found[autofix.named(pull)]
    try:
        return autofix.put(account, org, pull, setting)
    except PlatformError as error:
        if error.fields.get("reason") == autofix.NOT_KEPT:
            refusals.settled(error)  # another organization keeps it, else the command fails (`pr_auto_fix`)
            return None
        raise


def pr_auto_fix(account: Account, ref: str, setting: str | None, wg: str | None) -> dict[str, Any]:
    """The auto-fix of a pull request (ADR-1088 section 7), named to the hub by its repository and number in each
    organization of its links: with `setting` (`on` or `off`) set (`autofix.put`, a person with `wg:write` on the
    workgroup of its newest task link, an admin of the organization while no task is linked; a session is refused),
    without it read (`autofix.read`). The answers are the hub's decision (`effective`, `state`, `reason`, `step`:
    KONZEPT E-58). `hub_refused` with `auto_fix_conflicts_off` while the hub has the feature off, and with
    `auto_fix_not_kept` when the hub's central state holds the pull request in no organization of its links (a read
    with `auto_fix` null, or `404`)."""
    if setting is not None and setting not in autofix.SETTINGS:
        raise PlatformError("invalid_argument", reason="setting")
    repo, number = parse_ref(ref)
    autofix.require_on(account)
    links = lookup(account, (repo, number), wg)
    if not links:
        raise PlatformError("pr_not_linked")
    pull = (str(links[0]["repo"] or repo), number)
    found: list[dict[str, Any]] = []
    for org in dict.fromkeys(str(link["org_id"]) for link in links):
        value = _auto_fix_of(account, org, pull, setting)
        if value is not None:
            found.append({"org_id": org, "pull": autofix.named(pull), **cast(dict[str, Any], autofix.fields(value))})
    if not found:
        raise PlatformError("hub_refused", reason=autofix.NOT_KEPT)
    places = [{key: link[key] for key in ("wg_id", "epoch", "tag", "task_id")} for link in links]
    return {"repo": pull[0], "number": number, "set": setting is not None, "pulls": found, "links": places}


def _list(account: Account, args: argparse.Namespace, context: Context) -> dict[str, Any]:
    if args.by_person:
        # the breakdown reads no link and no state: an option of the list of links is refused, never ignored
        if args.all or args.unknown or args.obligations or args.fresh or args.no_status:
            raise PlatformError("invalid_argument", reason="by_person")
        return pr_by_person(account, (args.wg, args.task, args.org))
    return pr_list(
        account,
        (args.wg, args.task, args.org),
        not args.no_status,
        fresh=args.fresh,
        listed=None if args.all else UNKNOWN if args.unknown else OBLIGATION if args.obligations else OPEN,
    )


def _show(account: Account, args: argparse.Namespace, context: Context) -> dict[str, Any]:
    return pr_show(account, args.pull, args.wg, not args.no_status, fresh=args.fresh)


def _link(account: Account, args: argparse.Namespace, context: Context) -> dict[str, Any]:
    return pr_link(account, args.pull, args.task)


def _unlink(account: Account, args: argparse.Namespace, context: Context) -> dict[str, Any]:
    return pr_unlink(account, args.pull, args.wg)


def _fix(account: Account, args: argparse.Namespace, context: Context) -> dict[str, Any]:
    return fix_conflicts(account, args.pull, args.task, args.wg, anyway=args.anyway)


def _auto_fix(account: Account, args: argparse.Namespace, context: Context) -> dict[str, Any]:
    return pr_auto_fix(account, args.pull, args.setting, args.wg)


PULL_HELP = "the pull request: its address (https://github.com/<owner>/<name>/pull/<n>) or <owner>/<name>#<n>"
FRESH_HELP = "the hub's current row with its read time (the hub has no read on request; see the answer's fresh)"
LIST_FRESH_HELP = "verify every task title again; the state is the hub's current row with its read time"


def register(tree: Tree) -> None:
    group = tree.group("pr", "pull requests linked to tasks (the index is sealed; the state is the hub's own)")
    sub = tree.command(
        group,
        "list",
        _list,
        "the open pull requests linked to the tasks of a workgroup, a task or an org, with the state the hub keeps"
        " (--all lists the ended ones too, --unknown those the hub knows no state of, --obligations the merged"
        " ones whose reviews or fixes are still owed)",
        example="agent-platform pr list --wg <wg_id>",
        words="pullrequests pull requests liste konflikte zusammenführen status prs conflicts mergeable overview",
        then="agent-platform pr fix-conflicts <owner>/<name>#<n>",
        trim="first",
    )
    where = sub.add_mutually_exclusive_group(required=True)
    where.add_argument("--wg", help="the links of a workgroup")
    where.add_argument("--task", help="the links of one task")
    where.add_argument(
        "--org",
        help="the links of every readable workgroup of an org, and the open pull requests no task links (without_task)",
    )
    which = sub.add_mutually_exclusive_group()
    which.add_argument("--all", action="store_true", help="every link, also of pull requests that ended")
    which.add_argument(
        "--unknown",
        action="store_true",
        help="only the pull requests whose state the hub does not know, each with the reason (link_state_reason)",
    )
    which.add_argument(
        "--obligations",
        action="store_true",
        help="only the merged pull requests whose merge left reviews or fixes owed (merged, review or fix pending)",
    )
    sub.add_argument("--no-status", action="store_true", help="without any state")
    sub.add_argument("--fresh", action="store_true", help=LIST_FRESH_HELP)
    sub.add_argument(
        "--by-person",
        action="store_true",
        help="instead of the links: the open pull requests older than 24 hours per responsible person, as the hub"
        " counts them (--wg or --org; not with --task, --all, --unknown, --obligations, --fresh or --no-status)",
    )
    sub = tree.command(
        group,
        "show",
        _show,
        "a pull request: every task and session that worked on it with their roles, and its state as the hub keeps it"
        " (with the hub's reader and what it could not read)",
        example="agent-platform pr show https://github.com/<owner>/<name>/pull/<n>",
        words="pullrequest pull request ansehen aufgabe sitzung beteiligt wer konflikt prüfen pr view task session"
        " involved who subagent review conflict check",
        then="agent-platform pr fix-conflicts <owner>/<name>#<n>",
    )
    sub.add_argument("pull", help=PULL_HELP)
    sub.add_argument("--wg", help="look only in this workgroup (and read the state of its org when it is not linked)")
    sub.add_argument("--no-status", action="store_true", help="without the state")
    sub.add_argument("--fresh", action="store_true", help=FRESH_HELP)
    sub = tree.command(
        group,
        "link",
        _link,
        "link a pull request to a task by its address (an existing link is reported, never moved)",
        writes=True,
        example="agent-platform pr link https://github.com/<owner>/<name>/pull/<n> --task <task_id>",
        words="verknüpfen zuordnen pullrequest adresse einfügen aufgabe pr link attach paste address task",
        then="agent-platform pr show <owner>/<name>#<n>",
    )
    sub.add_argument("pull", help=PULL_HELP)
    sub.add_argument("--task", required=True, help="the task the pull request belongs to")
    sub = tree.command(
        group,
        "unlink",
        _unlink,
        "remove the links a person made to a pull request (a device's link stays)",
        writes=True,
        example="agent-platform pr unlink https://github.com/<owner>/<name>/pull/<n>",
        words="verknüpfung entfernen lösen pullrequest pr unlink detach remove link",
    )
    sub.add_argument("pull", help=PULL_HELP)
    sub.add_argument("--wg", help="only the links in this workgroup")
    sub = tree.command(
        group,
        "fix-conflicts",
        _fix,
        "let the task's session resolve the pull request's merge conflicts with a merge commit (never a merge)",
        writes=True,
        example="agent-platform pr fix-conflicts https://github.com/<owner>/<name>/pull/<n>",
        words="konflikte lösen beheben zusammenführen basis mergen pullrequest fix conflicts resolve merge base update",
        then="agent-platform task follow --task <task_id>",
    )
    sub.add_argument("pull", help=PULL_HELP)
    sub.add_argument("--task", help="the task to send it to (needed when the pull request is not linked)")
    sub.add_argument("--wg", help="look only in this workgroup")
    sub.add_argument("--anyway", action="store_true", help="send it without reading the state (no conflict check)")
    sub = tree.command(
        group,
        "auto-fix",
        _auto_fix,
        "whether the platform orders the task's session to fix a merge conflict of the pull request as priority 1:"
        " shown, or switched on or off by a person (while the hub has auto_fix_conflicts on)",
        writes=True,
        example="agent-platform pr auto-fix <owner>/<name>#<n> off",
        words="autofix automatisch konflikte beheben priorität abschalten pullrequest auto fix conflicts priority"
        " opt-out switch",
        then="agent-platform pr show <owner>/<name>#<n>",
    )
    sub.add_argument("pull", help=PULL_HELP)
    sub.add_argument("setting", nargs="?", choices=list(autofix.SETTINGS), help="on or off; without it: shown")
    sub.add_argument("--wg", help="only the links in this workgroup")
