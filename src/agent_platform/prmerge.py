"""`pr merge`: an authorized person or their agent tells the hub to merge a pull request now, and the hub does it
(ADR-1822, on ADR-1660 and ADR-1433; the owner's order of 2026-12-19).

The hub alone decides and carries out every merge. This command only asks it and reports what it answered, in one
step: it reads the pull request as the hub keeps it (ADR-1137), asks the hub to merge exactly that head into exactly
that base (`POST /v1/workgroups/{wg}/merge-requests`, ADR-1660 section 2), follows the request until it ended or
`--wait` seconds passed, and answers either the merge commit or every blocker, one line each.

- **Who may.** The hub decides: a person with write rights in the workgroup and a merge grant of that repository and
  base (`merge grant-set`, set by a merge manager), never a session (`mode_needs_instruction`); the person's hosted
  orchestrator asks for its person (ADR-1528, ADR-1750). A refusal of the hub is a blocker line (`no_grant`,
  `forbidden`, `mode_needs_instruction`, `frozen`, ...), and nothing is merged.
- **What the hub checks.** At the current head, right before its single write: not a draft, the base is the
  integration branch, Review 1 and Review 2 of exactly the head without defects, the required checks green, no
  conflict, no protected path, the repository's and the workgroup's merge rules (ADR-1660 sections 4 and 5, ADR-1658).
  A refused request names every failing rule (`blockers`, ADR-1822); the tool prints them as the hub sent them.
- **Never a release.** `pr merge` never asks for `staging` or `main`: a pull request into a release base is reported
  as blocked (`release_pull`) without a request; a release stays `merge request --release` under a release grant.
- **One failure, one line.** A pull request whose task cannot be read (`task_unreadable`) is blocked on its own line
  (nothing was asked). When the hub did not answer a request as expected, the call may have reached it: the tool looks
  for the pull request's live request in the workgroup's list and follows it; without one the outcome is `unclear`
  with the error's code and how to check, never `blocked`. The other pull requests go on, and a request the follow
  could not read again stays `pending` with its ID, one it read out of form is `unclear` with its ID.
- **Reuse.** The route, the switch check (`mergerequests.command`), the request's form (`mergerequests.request_of`)
  and list (`merge_list`) are those of `merge request` and `merge show`; `pr merge` adds the one step from an order to
  the answer: it takes base, head and workgroup from the hub instead of the person, and follows several requests.
- **The workgroup.** `--wg`, else the workgroup of the task the hub links to the pull request (`task.id` of the hub's
  row, `GET /v1/tasks/{task}`); a pull request without a task is blocked (`no_task`).
- **Every ready one.** `pr merge --all --repo <owner>/<name>` asks for every open pull request of the repository the
  hub keeps, but drafts and release pull requests (reported as blocked from the hub's row, never asked), and reports
  `merged`, `blocked`, `pending` (still queued when `--wait` ended) and `unclear` (a request may exist and still
  merge: check with `merge list`) per pull request, and in `ended` the requests that ended `cancelled` (by their
  requester or an admin) or `failed` (the hub could not complete the write after its attempts), each with its reason.
- **Outcomes.** `merged` (with `merge_sha`), `blocked` (refused, or never asked: every blocker), `pending`, `unclear`,
  `cancelled` and `failed` (with the hub's reason as their line).
- **Live requests.** A request of the same pull request that is still queued or running (`duplicate`) is followed
  instead of asked again; when the workgroup's list does not show it live (it ended meanwhile, or another workgroup
  holds it), the outcome is `unclear` - an ended request of the list may be an old one and is never taken as the
  answer.
- **The hub's rows** are read in the form `merge target` reads them (`pullstate.valid_pull`, the base and the full
  head); a row out of form is `response_invalid`.
- **Preflight** (amendment of ADR-1822, 2026-12-20). Before it asks, the tool reads two facts the hub keeps and decides
  by itself, once per workgroup: the workgroup's merge grants (`GET /v1/workgroups/{wg}/merge-grants`) and its kept
  merge constraints (`GET /v1/workgroups/{wg}/merge-constraints`). No open grant of the caller, the repository and the
  base is `no_grant`, the hub's own check of the same rows (`agent_hub.merging.grants.COVERING`); no current,
  undisputed kept constraints is `merge_criteria`, which the hub's assessment refuses for every head
  (`agent_hub.mergepolicy.constraints.KeptCriteria`). Either is reported at once, without a request, with
  `remediation`: what is missing, who may provide it (the organization's live merge managers, `can_manage` of the
  caller) and the exact supported command. A preflight that cannot read (an older hub, a refusal) decides nothing:
  the hub is asked as before and stays the only authority; a refused `no_grant` gets the same `remediation`. The
  preflight never grants, never infers a right from a pull request's readiness and never reads GitHub.
- **Check only.** `--check` runs the row's checks and the preflight and asks nothing: `ready_to_ask` (the hub checks
  every condition again when asked) or `blocked` with every blocker and its remediation.
- **Completion.** A `merged` answer is confirmed against the hub's own synchronized row of the pull request
  (`verified`, KONZEPT E-93): true only when that row is merged at exactly the head the request pinned. While that row
  does not show it merged yet, cannot be read, or shows it merged at another head (`verification` `head_mismatch`),
  the answer stays `merged` with `verified` false and one line that says what to check.

The tool never calls GitHub, never merges and decides nothing beyond the preflight's hub facts (KONZEPT E-58): every
line comes from the hub.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urlencode

from agent_platform import mergerequests, pulls, pullstate, sessions
from agent_platform.account import Account, unverified
from agent_platform.commands import Context, Tree
from agent_platform.errors import PlatformError
from agent_platform.eventio import uuid_argument
from agent_platform.hub import segment
from agent_platform.orgs import find_org
from agent_platform.pullstate import PULLS, Hub
from agent_runner.crypto.ids import uuid7

WAIT_DEFAULT = 600
WAIT_MAX = 3600
POLL_SECONDS = 5.0
SLEEP: Callable[[float], None] = time.sleep
CLOCK: Callable[[], float] = time.monotonic
"""The wait and the clock of the follow (tests replace them)."""

LOCAL_TEXTS = {
    # the hub's own sentences of these codes (`agent_hub.merging.requests.REASON_TEXTS`, `mergepolicy.assess.SOURCES`),
    # word for word: the tool cannot import the hub, so `tests/platform/test_merge_blocker_texts.py` keeps them equal
    "not_open": "The pull request is not open.",
    "draft": "The pull request is a draft.",
    "no_grant": "No merge grant covers you, this repository and this base.",
    "stale_head": "The head of the pull request moved; ask again for the new head.",
    "base_mismatch": "The base of the pull request changed.",
    "merge_criteria": "The hub keeps no current, undisputed merge criteria of the workgroup.",
    # codes only the tool reports: a fact of the hub's row, a refusal of the route, or a read that failed
    "not_kept": "The hub keeps no such pull request of the repository for your organizations.",
    "release_pull": "pr merge never merges into staging or main; a release is merge request --release.",
    "no_task": "The hub links the pull request to no task, and it merges only a pull request of a task.",
    "task_unreadable": "The workgroup of the pull request's task could not be read; name it with --wg.",
    "forbidden": "You have no write rights in the workgroup.",
    "mode_needs_instruction": "A session never asks for a merge; a person or their hosted orchestrator does.",
    "frozen": "The organization's merges are frozen (merge freeze).",
    "not_found": "The hub links the pull request to no task of this workgroup.",
}
"""One sentence per blocker the tool reports before a request exists: a fact of the hub's row, or the hub's refusal of
the request (ADR-1660 section 2). A refused request brings its own lines (`blockers`)."""
UNANSWERED = (
    "The hub did not answer as expected, so whether it holds a merge request is unknown and it may still merge:"
    " check with merge list --wg <wg_id> or merge show <request_id> --follow before asking again."
)
"""The text of an `unclear` outcome (with the error's code): a request may exist (the call may have reached the hub),
so it is never reported `blocked`; the other pull requests go on."""
UNVERIFIED = (
    "The hub merged it, but its synchronized row of the pull request does not show it merged yet: confirm with"
    " pr show <owner>/<name>#<n> once the hub read it."
)
"""The line of a `merged` answer whose hub row does not show the merge yet (module docstring, "Completion")."""
HEAD_MISMATCH = (
    "The hub's row of the pull request shows it merged at another head than the one asked for: this merge is not"
    " confirmed; check merge show <request_id> --wg <wg_id> and pr show <owner>/<name>#<n>."
)
"""The line of a `merged` answer whose hub row is merged at another head (module docstring, "Completion")."""


def NOW() -> str:
    """The time a grant's `until` is compared with, in the hub's form."""
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%S.%f")[:23] + "Z"


def _blocker(code: str, text: str | None = None) -> dict[str, str]:
    return {"code": code, "text": text or LOCAL_TEXTS.get(code, "The hub refused the request.")}


def _blocked(ref: str, codes: list[dict[str, str]], **fields: Any) -> dict[str, Any]:
    return {"pull": ref, "outcome": "blocked", "merge_sha": None, "blockers": codes, **fields}


def lines_of(result: dict[str, Any]) -> list[str]:
    """The answer in lines (module docstring): the merge commit, or one line per blocker and one per remediation step,
    or that it still waits."""
    head = f"{result['outcome']}: {result['pull']}"
    if result["outcome"] == "merged":
        if result.get("verified") is not False:
            return [f"{head} -> {result['merge_sha']}"]
        note = HEAD_MISMATCH if result.get("verification") == "head_mismatch" else UNVERIFIED
        return [f"{head} -> {result['merge_sha']}", f"  ! {note}"]
    if result["outcome"] == "pending":
        return [f"{head} (request {result.get('request_id')} still {result.get('state')}; merge show --follow)"]
    if result["outcome"] == "ready_to_ask":
        return [f"{head} (head {result['head_sha']} into {result['base']}; the hub checks every condition when asked)"]
    lines = [head, *(f"  - {item['code']}: {item['text']}" for item in result.get("blockers") or [])]
    for remedy in result.get("remediation") or []:
        lines.extend(f"  > {step['who']}: {step['command']}" for step in remedy["steps"])
    return lines


# --- preflight: the hub's facts of the merge right and the workgroup's constraints ---


def _covers(grant: dict[str, Any], person: str, repo: str, base: str, now: str) -> bool:
    """`grant` lets `person` ask for merges of `repo` into `base` at `now`, as the hub's `grants.COVERING` reads it."""
    until = grant.get("until")
    return (
        grant["person_id"] == person
        and str(grant["repo"]).lower() == repo.lower()
        and grant["base"] == base
        and grant.get("revoked_at") is None
        and (until is None or str(until) > now)
    )


@dataclass
class Preflight:
    """The reads of the preflight (module docstring), each once per command: grants and constraints per workgroup, the
    managers per organization. A read that fails is None: unknown, so it decides nothing."""

    account: Account
    org: str
    grants: dict[str, dict[str, Any] | None] = field(default_factory=dict)
    constraints: dict[str, dict[str, Any] | None] = field(default_factory=dict)
    managers: dict[str, Any] | None = None
    managers_read: bool = False

    def _grants(self, wg: str) -> dict[str, Any] | None:
        if wg not in self.grants:
            try:
                self.grants[wg] = mergerequests.merge_grants(self.account, wg)
            except PlatformError:
                self.grants[wg] = None
        return self.grants[wg]

    def _constraints(self, wg: str) -> dict[str, Any] | None:
        if wg not in self.constraints:
            try:
                found: object = self.account.call("GET", f"/v1/workgroups/{segment(wg)}/merge-constraints")
            except PlatformError:
                found = None
            kept = found.get("constraints", False) if isinstance(found, dict) else False
            # kept constraints are an object or null (none kept); anything else is out of form: unknown
            self.constraints[wg] = {"constraints": kept} if kept is None or isinstance(kept, dict) else None
        return self.constraints[wg]

    def _managers(self) -> dict[str, Any] | None:
        if not self.managers_read:
            self.managers_read = True
            try:
                self.managers = mergerequests.merge_managers(self.account, self.org)
            except PlatformError:
                self.managers = None
        return self.managers

    def grant_remedy(self, wg: str, repo: str, base: str) -> dict[str, Any]:
        """What a missing merge grant needs and who provides it, with the exact supported commands (ADR-1660 section 1
        and its amendment of 2026-12-18): a live merge manager of the organization sets the grant; an organization
        without one first needs an admin to appoint one. The tool sets nothing."""
        person = self.account.user_id
        grants = self._grants(wg)
        listed = self._managers()
        live = None if listed is None else [m["person_id"] for m in listed["managers"] if m.get("ended_at") is None]
        steps: list[dict[str, str]] = []
        if live == []:
            steps.append(
                {
                    "who": "an admin of the organization appoints a merge manager (never a session)",
                    "command": f"agent-platform merge manager-set --org {self.org} --person <user_id>",
                }
            )
        steps.append(
            {
                "who": "a merge manager of the organization grants it (never a session)",
                "command": f"agent-platform merge grant-set --wg {wg} --person {person}"
                f" --repo {repo.lower()} --base {base}",
            }
        )
        return {
            "missing": "merge_grant",
            "org_id": self.org,
            "wg_id": wg,
            "person_id": person,
            "repo": repo.lower(),
            "base": base,
            "can_manage": None if grants is None else grants.get("can_manage"),
            "managers": live,
            "steps": steps,
        }

    def criteria_remedy(self, wg: str, kept: dict[str, Any] | None) -> dict[str, Any]:
        """What the hub's merge assessment needs of the workgroup: its merge constraints kept, current and undisputed
        (ADR-1660 section 5 as amended on 2026-12-19); a save of the workgroup settings publishes them."""
        state = "none" if kept is None else "disputed" if kept.get("disputed") else "stale"
        return {
            "missing": "merge_constraints",
            "wg_id": wg,
            "state": state,
            "steps": [
                {
                    "who": "the person with write rights who saves the workgroup settings (never a session)",
                    "command": f"agent-platform wg settings --wg {wg} <one setting at its current value>",
                }
            ],
        }

    def blockers(self, wg: str, row: dict[str, Any]) -> tuple[list[dict[str, str]], list[dict[str, Any]]]:
        """The blockers the hub's facts show before any request, with their remediation (module docstring)."""
        repo, base = str(row["repo"]), str(row["base"])
        found: list[dict[str, str]] = []
        remedies: list[dict[str, Any]] = []
        grants = self._grants(wg)
        if grants is not None:
            now, person = NOW(), self.account.user_id
            if not any(_covers(grant, person, repo, base, now) for grant in grants["grants"]):
                found.append(_blocker("no_grant"))
                remedies.append(self.grant_remedy(wg, repo, base))
        kept = self._constraints(wg)
        if kept is not None:
            item = kept["constraints"]
            if item is None or item.get("current") is not True or item.get("disputed") is not False:
                found.append(_blocker("merge_criteria"))
                remedies.append(self.criteria_remedy(wg, item))
        return found, remedies


@dataclass
class Run:
    """The parts of one command: the account, the hub's reads, the workgroups, the preflight and `--check`."""

    account: Account
    hub: Hub
    org: str
    places: _Places
    preflight: Preflight
    check: bool = False


# --- the hub's row ---


def _orgs(account: Account, wg: str | None) -> list[str]:
    if wg is not None:
        return [find_org(account, uuid_argument(wg))]
    return [str(item.get("org_id")) for item in account.me().get("orgs", []) if isinstance(item, dict)]


def _org_of(hub: Hub, orgs: list[str], repo: str) -> str | None:
    """The first organization whose hub keeps the repository."""
    return next((org for org in orgs if repo.lower() in hub.repos(org)), None)


def _task_of(row: dict[str, Any]) -> str | None:
    task = row.get("task")
    found = task.get("id") if isinstance(task, dict) else None
    return found if isinstance(found, str) else None


class _Places:
    """The workgroup of each task, read once per command."""

    def __init__(self, account: Account, wg: str | None) -> None:
        self.account, self.wg = account, wg
        self.known: dict[str, str] = {}

    def of(self, row: dict[str, Any]) -> str | None:
        if self.wg is not None:
            return self.wg
        task = _task_of(row)
        if task is None:
            return None
        if task not in self.known:
            self.known[task] = str(sessions.task_row(self.account, task)["wg_id"])
        return self.known[task]


def _checked(row: object) -> dict[str, Any]:
    """A row of the hub in the form the tool reads (`pullstate.valid_pull`, a base of `mergerequests.BRANCH` and a full
    head, as `merge target` reads it), else `response_invalid`."""
    if (
        not pullstate.valid_pull(row)
        or not isinstance(row, dict)
        or not isinstance(row.get("base"), str)
        or mergerequests.BRANCH.fullmatch(row["base"]) is None
        or mergerequests.SHA.fullmatch(row["head_sha"]) is None
    ):
        raise unverified("response_invalid")
    return row


def _precheck(row: dict[str, Any]) -> str | None:
    """A blocker the hub's row states already, so no request is sent (module docstring)."""
    if row.get("state") != "open":
        return "not_open"
    if mergerequests.is_release(row.get("base")):
        return "release_pull"
    if row.get("draft") is True:
        return "draft"
    return None


# --- one request ---


def _live(account: Account, wg: str, repo: str, number: int) -> dict[str, Any] | None:
    """The live request of the pull request in the workgroup's list, None without one."""
    for item in mergerequests.merge_list(account, wg)["requests"]:
        if item["repo"].lower() == repo.lower() and item["number"] == number and item["state"] in mergerequests.LIVE:
            return dict(item)
    return None


def _ask(run: Run, wg: str, ref: str, row: dict[str, Any]) -> dict[str, Any]:
    """Ask the hub for one merge of exactly the row's head into its base; the request, or the blocked result (a refused
    `no_grant` with its remediation, module docstring "Preflight")."""
    account = run.account
    repo, number = str(row["repo"]), int(row["number"])
    body = {
        "repo": repo.lower(),
        "number": number,
        "base": row["base"],
        "head_sha": row["head_sha"],
        "idempotency_key": uuid7(),
    }
    try:
        answer = account.call("POST", f"/v1/workgroups/{segment(wg)}/merge-requests", body)
    except PlatformError as error:
        code, reason = error.fields.get("hub_error"), error.detail.get("reason")
        if error.code != "hub_refused" or not isinstance(code, str):
            raise
        if reason == "duplicate":
            # a live request of the organization holds the pull request: follow it when this workgroup's list shows it
            # live; else it ended meanwhile or another workgroup holds it, and an ended request of the list may be an
            # old one, so the outcome is `unclear` (`_recovered`), never `blocked`
            live = _live(account, wg, repo, number)
            if live is not None:
                return {"request": live}
            raise
        refused = reason if isinstance(reason, str) else code
        if refused == "no_grant":
            remedy = run.preflight.grant_remedy(wg, repo, str(row["base"]))
            return _blocked(ref, [_blocker(refused)], wg_id=wg, remediation=[remedy])
        return _blocked(ref, [_blocker(refused)], wg_id=wg)
    found = mergerequests.request_of(answer.get("request", answer))
    if (found["repo"].lower(), found["number"], found["head_sha"]) != (repo.lower(), number, row["head_sha"]):
        raise unverified("response_invalid")
    return {"request": found}


def _settled(ref: str, wg: str, request: dict[str, Any]) -> dict[str, Any]:
    """The result of a request as the hub keeps it (module docstring)."""
    state = request["state"]
    fields = {"wg_id": wg, "request_id": request["id"], "state": state, "head_sha": request["head_sha"]}
    if state == "merged":
        return {"pull": ref, "outcome": "merged", "merge_sha": request["merge_sha"], "blockers": None, **fields}
    if state in mergerequests.LIVE:
        return {"pull": ref, "outcome": "pending", "merge_sha": None, "blockers": None, **fields}
    blockers = request.get("blockers")
    if blockers is not None and not (
        isinstance(blockers, list)
        and all(isinstance(item, dict) and mergerequests.CODE.fullmatch(str(item.get("code"))) for item in blockers)
        and all(isinstance(item.get("text"), str) for item in blockers)
    ):
        raise unverified("response_invalid")
    if not blockers:
        reason = request.get("reason") or state
        blockers = [{"code": reason, "text": f"The hub ended the request {state}."}]
    return {**_blocked(ref, blockers), "outcome": "blocked" if state == "refused" else state, **fields}


def _follow(account: Account, waiting: dict[str, tuple[str, str]], wait: int) -> dict[str, dict[str, Any]]:
    """Read the requests `{request_id: (wg, ref)}` from their workgroups' lists until each ended or `wait` passed."""
    ends = CLOCK() + wait
    found: dict[str, dict[str, Any]] = {}
    while True:
        for wg in dict.fromkeys(place for place, _ in waiting.values()):
            for item in mergerequests.merge_list(account, wg)["requests"]:
                if item["id"] in waiting:
                    found[item["id"]] = item
        live = [ident for ident in waiting if found.get(ident, {}).get("state", "queued") in mergerequests.LIVE]
        if not live or CLOCK() >= ends:
            return found
        SLEEP(POLL_SECONDS)


def _wait(wait: int | None) -> int:
    chosen = WAIT_DEFAULT if wait is None else wait
    if not 0 <= chosen <= WAIT_MAX:
        raise PlatformError("invalid_argument", reason="wait")
    return chosen


def _verified(run: Run, ref: str, result: dict[str, Any]) -> dict[str, Any]:
    """A `merged` result confirmed against the hub's own synchronized row of the pull request (module docstring,
    "Completion"), read by the same name the command read it: `verified` true only when that row is merged at exactly
    the head the request pinned (`verification` `merged`); false while it is not merged yet (`not_merged`), when it
    cannot be read (`unreadable`), and when it is merged at another head (`head_mismatch`) - a merge of another head is
    never confirmed."""
    if result["outcome"] != "merged":
        return result
    repo, number = pulls.parse_ref(ref)
    try:
        found = run.hub.row(run.org, repo, number)
    except PlatformError:
        found = None
    if found is None:
        verification = "unreadable"
    elif found.get("state") != "merged":
        verification = "not_merged"
    elif found.get("head_sha") != result.get("head_sha"):
        verification = "head_mismatch"
    else:
        verification = "merged"
    return {**result, "verified": verification == "merged", "verification": verification}


def _run(run: Run, items: list[tuple[str, dict[str, Any]]], wait: int) -> list[dict[str, Any]]:
    """Ask for every `(ref, row)` that neither the row nor the preflight blocks, follow the requests and report each
    pull request; a merged one is confirmed against the hub's row."""
    results: dict[str, dict[str, Any]] = {}
    waiting: dict[str, tuple[str, str]] = {}
    for ref, row in items:
        results[ref], live = _one(run, ref, row)
        if live is not None:
            waiting[live] = (str(results[ref]["wg_id"]), ref)
    if waiting and wait > 0:
        try:
            followed = _follow(run.account, waiting, wait)
        except PlatformError:
            followed = {}  # the requests stay `pending` with their IDs: `merge show --follow` reads them again
        for ident, request in followed.items():
            wg, ref = waiting[ident]
            try:
                results[ref] = _settled(ref, wg, request)
            except PlatformError as error:
                results[ref] = _unclear(ref, wg, error, request_id=ident)
    done = [_verified(run, ref, result) for ref, result in results.items()]
    return [{**result, "lines": lines_of(result)} for result in done]


def _unclear(ref: str, wg: str, error: PlatformError, **fields: Any) -> dict[str, Any]:
    """A pull request whose request may exist but whose state is unknown (module docstring): never `blocked`."""
    return {**_blocked(ref, [_blocker(_failure(error), UNANSWERED)], wg_id=wg, **fields), "outcome": "unclear"}


def _recovered(
    account: Account, wg: str, ref: str, row: dict[str, Any], error: PlatformError
) -> tuple[dict[str, Any], str | None]:
    """After a call whose answer did not come as expected: the pull request's live request in the workgroup's list,
    followed like any other, else `unclear` (the request may exist or may have ended meanwhile)."""
    try:
        live = _live(account, wg, str(row["repo"]), int(row["number"]))
    except PlatformError:
        live = None
    if live is None:
        return _unclear(ref, wg, error), None
    return _settled(ref, wg, live), str(live["id"])


def _one(run: Run, ref: str, row: dict[str, Any]) -> tuple[dict[str, Any], str | None]:
    """The result of one pull request and the ID of its live request to follow (None: nothing to follow). A failure of
    one pull request is its own blocker line; the others go on (no refusal wider than its cause)."""
    code = _precheck(row)
    wg: str | None = None
    if code is None:
        try:
            wg = run.places.of(row)
        except PlatformError:
            code = "task_unreadable"
    if code is not None or wg is None:
        return _blocked(ref, [_blocker(code or "no_task")]), None
    found, remedies = run.preflight.blockers(wg, row)
    if found:
        return _blocked(ref, found, wg_id=wg, remediation=remedies), None
    if run.check:
        fields = {"wg_id": wg, "head_sha": row["head_sha"], "base": row["base"]}
        return {"pull": ref, "outcome": "ready_to_ask", "merge_sha": None, "blockers": None, **fields}, None
    try:
        asked = _ask(run, wg, ref, row)
        if "request" not in asked:
            return asked, None
        settled = _settled(ref, wg, asked["request"])
    except PlatformError as error:
        return _recovered(run.account, wg, ref, row, error)
    live = asked["request"]["state"] in mergerequests.LIVE
    return settled, str(asked["request"]["id"]) if live else None


def _failure(error: PlatformError) -> str:
    """The code of a failed call as a blocker code: the reason, else the hub's error, else the tool's own code."""
    found = error.fields.get("reason") or error.detail.get("reason") or error.fields.get("hub_error") or error.code
    code = str(found)
    return code if mergerequests.CODE.fullmatch(code) else "unanswered"


def _prepared(account: Account, hub: Hub, org: str, wg: str | None, check: bool) -> Run:
    return Run(account, hub, org, _Places(account, wg), Preflight(account, org), check)


def pr_merge(account: Account, ref: str, *, wg: str | None, wait: int | None, check: bool = False) -> dict[str, Any]:
    """`pr merge <pull>`: ask the hub to merge one pull request now and report the merge commit or every blocker;
    with `check` only the preflight (module docstring)."""
    seconds = _wait(wait)
    repo, number = pulls.parse_ref(ref)
    shown = f"{repo}#{number}"
    hub = Hub(account)
    org = _org_of(hub, _orgs(account, wg), repo)
    row = None if org is None else hub.row(org, repo, number)
    if org is None or row is None:
        result = _blocked(shown, [_blocker("not_kept")])
        return {**result, "lines": lines_of(result)}
    [result] = _run(_prepared(account, hub, org, wg, check), [(shown, _checked(row))], seconds)
    return result


def _open_rows(account: Account, org: str, repo: str) -> list[dict[str, Any]]:
    """The open pull requests of the repository as the hub keeps them, page by page (`pullstate.Hub.rows`)."""
    found: list[dict[str, Any]] = []
    after: str | None = None
    while True:
        query = {"repo": repo.lower(), "state": "open", **({"after": after} if after else {})}
        page = account.call("GET", f"{PULLS.format(org=segment(org))}?{urlencode(query)}")
        items = page.get("pulls")
        if not isinstance(items, list):
            raise unverified("response_invalid")
        found.extend(item for item in map(_checked, items) if str(item["repo"]).lower() == repo.lower())
        following = page.get("next")
        if page.get("more") is not True or not isinstance(following, str) or following == after:
            return found
        after = following


def pr_merge_all(
    account: Account, repo: str, *, wg: str | None, wait: int | None, check: bool = False
) -> dict[str, Any]:
    """`pr merge --all --repo`: ask for every open pull request of the repository that is no draft and no release,
    and report merged, blocked, pending and unclear ones (module docstring); with `check` only the preflight, and the
    ones it would ask under `ready_to_ask`."""
    seconds = _wait(wait)
    if mergerequests.REPO.fullmatch(repo) is None:
        raise PlatformError("invalid_argument", reason="repo")
    hub = Hub(account)
    org = _org_of(hub, _orgs(account, wg), repo)
    if org is None:
        raise PlatformError("hub_refused", hub_error="not_found", reason="not_kept")
    rows = sorted(_open_rows(account, org, repo), key=lambda item: int(item.get("number", 0)))
    items = [(f"{repo.lower()}#{int(item['number'])}", item) for item in rows]
    results = _run(_prepared(account, hub, org, wg, check), items, seconds)
    names: tuple[str, ...] = ("merged", "blocked", "pending", "unclear", *(("ready_to_ask",) if check else ()))
    groups = {name: [r for r in results if r["outcome"] == name] for name in names}
    others = [r for r in results if r["outcome"] not in groups]
    return {
        "repo": repo.lower(),
        "org_id": org,
        **groups,
        "ended": others,
        "counts": {name: len(found) for name, found in {**groups, "ended": others}.items()},
        "lines": [line for result in results for line in result["lines"]],
    }


# --- the command ---


def _merge(account: Account, args: Any, context: Context) -> dict[str, Any]:
    if args.all:
        if args.pull is not None or args.repo is None:
            raise PlatformError("invalid_argument", reason="all_needs_repo")
        return pr_merge_all(account, args.repo, wg=args.wg, wait=args.wait, check=args.check)
    if args.pull is None or args.repo is not None:
        raise PlatformError("invalid_argument", reason="pull_request")
    return pr_merge(account, args.pull, wg=args.wg, wait=args.wait, check=args.check)


def register(tree: Tree) -> None:
    group = tree.group("pr", "pull requests linked to tasks (the index is sealed; the state is the hub's own)")
    sub = tree.command(
        group,
        "merge",
        mergerequests.command(_merge),
        "tell the hub to merge a pull request now (or --all --repo: every ready one); the hub checks every condition at"
        " the current head and answers the merge commit or one line per blocker - never into staging or main",
        writes=True,
        example="agent-platform pr merge <owner>/<name>#<n>",
        words="mergen zusammenführen jetzt sofort alle bereit merge now ready all hub blocker blockiert",
        then="agent-platform merge list --wg <wg_id>",
    )
    sub.add_argument("pull", nargs="?", help=pulls.PULL_HELP)
    sub.add_argument("--all", action="store_true", help="every open pull request of --repo that is no draft")
    sub.add_argument("--repo", help="with --all: <owner>/<name>")
    sub.add_argument("--wg", help="the workgroup (default: the workgroup of the pull request's task)")
    sub.add_argument(
        "--wait", type=int, help=f"seconds to wait for the hub's merge, 0-{WAIT_MAX} (default {WAIT_DEFAULT})"
    )
    sub.add_argument(
        "--check",
        action="store_true",
        help="only the preflight: the merge grant and the workgroup's kept merge constraints, with the exact step that"
        " provides a missing one; asks nothing",
    )
