"""`pr merge`: an authorized person or their agent tells the hub to merge a pull request now, and the hub does it
(ADR-1822, on ADR-1660 and ADR-1433; the owner's order of 2026-12-19).

The hub alone decides and carries out every merge. This command only asks it and reports what it answered, in one
step: it reads the pull request as the hub keeps it (ADR-1137), asks the hub to merge exactly that head into exactly
that base (`POST /v1/workgroups/{wg}/merge-requests`, ADR-1660 section 2), follows the request until it ended or
`--wait` seconds passed, and answers either the merge commit or every blocker, one line each.

- **Who may.** The hub decides: an admin of the organization, in every workgroup that is not archived and into a base
  that is no release branch (ADR-1660, amendment of 2026-12-29), or a person with write rights in the workgroup who
  holds a merge grant of that repository and base (`merge grant-set`, set by an admin or a merge manager), through the
  web, the agent tool, a local agent or the person's hosted orchestrator (ADR-1528, ADR-1750). An agent acting as a
  platform session is refused this route (`mode_needs_instruction`): it asks for its own task's pull request with its
  operation `github.merge` (ADR-1905). A refusal of the hub is a blocker line (`no_grant`, `forbidden`,
  `mode_needs_instruction`, `frozen`, ...), and nothing is merged.
- **A draft.** The hub merges no draft. `pr merge` reports a draft as blocked (`draft`) without a request, with the
  step that takes it out of draft (`remediation`): `pr ready`, which hands the step to the pull request's task. `pr
  ready <pull>` sends that task's session one Ready order (`READY_TEXT`) for exactly the head the hub keeps (ADR-1905):
  the session first checks that the pull request is still a draft at that head, then requests
  `github.update_pull_request` with `draft` false, and reports Ready or the refusal; the platform's Ready rule takes it
  out of draft only with Review 1 and a clean Review 2 of exactly that head, or Review 1 alone where Review 2 follows
  the merge (ADR-1153), and no person's draft hold (ADR-1298). The order asks for no merge: a merge needs its own
  authorized order (`pr merge`, or the session's `github.merge` on an instruction that asks for it), and the task's own
  instructions stay binding. `pr ready` decides nothing and never
  calls GitHub; it refuses a pull request that is not open, is a release, is no draft or has no task, and `--all` never
  takes a draft out of draft.
- **The person's own account** (ADR-3819, `personacts`). What the hub refuses, and every pull request of a repository it
  does not keep, a person may merge or take out of draft as they may on github.com: the act goes to the hub with every
  open condition, the person's agent with full access signs it or the person confirms exactly it with their passkey
  (ADR-4749), and the central executor writes it with their GitHub account. For a repository the hub does not keep `pr
  merge` and `pr ready` do so by themselves; for every other one only with `--own-account`, which a refused answer of
  `pr merge` names (`own_way`). `--method` is the merge method of such a merge, without it the one the hub proposes.
  Never with `--all`. Into a release base it goes as far as the hub's page offers it, as in the browser: a release of
  DFXswiss/agent has its own approval (`release_approval_required`).
- **Approve, close, reopen.** `pr approve`, `pr close` and `pr reopen` are acts of the person's own account alone, in
  every repository (`pr_act`).
- **What the hub checks.** At the current head, right before its single write: not a draft, the base is the
  integration branch, Review 1 and Review 2 of exactly the head without defects, the required checks green, no
  conflict, no protected path, the repository's and the workgroup's merge rules (ADR-1660 sections 4 and 5, ADR-1658).
  A refused request names every failing rule (`blockers`, ADR-1822); the tool prints them as the hub sent them.
- **Never a release.** `pr merge` never asks the hub to merge into `staging` or `main`: a pull request into a release
  base is reported as blocked (`release_pull`) without a request; a release stays `merge request --release` under a
  release grant.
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
- **Success.** `ok` is true for a pull request that merged, that waits with the hub (`pending`) or whose Ready was
  handed to its task (`handed`); every other outcome is named in `refused` and fails the command (`agent_platform.
  refusals`): `not_done`, and `partly_refused` with `--all` when another pull request went on. The drafts and the
  release pull requests `--all` never asks for fail nothing.
- **Live requests.** A request of the same pull request that is still queued or running (`duplicate`) is followed
  instead of asked again; when the workgroup's list does not show it live (it ended meanwhile, or another workgroup
  holds it), the outcome is `unclear` - an ended request of the list may be an old one and is never taken as the
  answer.
- **The hub's rows** are read in the form `merge target` reads them (`pullstate.valid_pull`, the base and the full
  head); a row out of form is `response_invalid`.
- **Provisioning after a refused `no_grant`** (amendments of ADR-1822, 2026-12-20 and 2026-12-29). Only when the hub
  itself refused the request with `no_grant`, the blocked result carries `remediation`: the one supported step that
  provides the right with its exact command - the `merge grant-set` of an admin or a merge manager for exactly the
  caller, the repository and the base. The tool judges no right and no blocker itself and reads nothing for the step:
  the hub decided the refusal. The tool never grants or writes anything for it.
- **Completion.** A `merged` answer is confirmed against the hub's own synchronized row of the pull request
  (`verified`, KONZEPT E-93): true only when that row is merged at exactly the head the request pinned. While that row
  does not show it merged yet, cannot be read, or shows it merged at another head (`verification` `head_mismatch`),
  the answer stays `merged` with `verified` false and one line that says what to check.

The tool never calls GitHub, never merges and decides nothing (KONZEPT E-58): every line comes from the hub.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlencode

from agent_platform import mergerequests, missionclaim, personacts, pulls, pullstate, refusals, sessions, tasks
from agent_platform.account import Account, unverified
from agent_platform.commands import Context, Tree
from agent_platform.errors import ACT_UNCLEAR, PlatformError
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
    # codes only the tool reports: a fact of the hub's row, a refusal of the route, or a read that failed
    "not_kept": "The hub keeps no such pull request of the repository for your organizations.",
    "release_pull": "pr merge never merges into staging or main; a release is merge request --release.",
    "no_task": "The hub links the pull request to no task, and it merges only a pull request of a task.",
    "task_unreadable": "The workgroup of the pull request's task could not be read; name it with --wg.",
    "forbidden": "You have no write rights in the workgroup and are no admin, or the workgroup is archived.",
    "mode_needs_instruction": (
        "An agent acting as a session asks for no merge here: it asks for its own task's merge with the operation"
        " github.merge (ADR-1905)."
    ),
    "frozen": "The organization's merges are frozen (merge freeze).",
    "not_found": "The hub links the pull request to no task of this workgroup.",
    "not_draft": "The pull request is no draft: nothing to take out of draft.",
    "led_by_other": "Another orchestrator of your user leads the pull request or its task (mission lead list).",
}
"""One sentence per blocker the tool reports before a request exists: a fact of the hub's row, or the hub's refusal of
the request (ADR-1660 section 2). A refused request brings its own lines (`blockers`)."""
METHODS = ("squash", "merge", "rebase")
NOT_LIFTED = frozenset(
    {"not_open", "release_pull", "stale_head", "base_mismatch", "conflict", "mode_needs_instruction"}
)
"""The blockers for which a refused answer offers no act of the person: it does not pass over them either, and a
release (`release_pull`) goes its own way first. `not_mergeable` is none of them: the hub names it also
while only a rule of GitHub holds the merge, for example a missing approval, which the person may pass over where GitHub
lets them (ADR-3726); the page of the act refuses a real conflict itself."""
NEVER_ASKED = frozenset({"draft", "release_pull"})
"""What `pr merge --all` leaves out by its own meaning ("every ready one"): shown as blocked, no refusal."""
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
    lines = [head, *(f"  - {item['code']}: {item['text']}" for item in result.get("blockers") or [])]
    for remedy in result.get("remediation") or []:
        lines.extend(f"  > {step['who']}: {step['command']}" for step in remedy["steps"])
    return lines


# --- provisioning after the hub's `no_grant` ---


def _grant_remedy(run: Run, wg: str, repo: str, base: str) -> dict[str, Any]:
    """The step after the hub's `no_grant` with its exact supported command (ADR-1660, amendment of 2026-12-29): an
    admin or a merge manager of the organization sets the grant. The tool sets nothing."""
    person = run.account.user_id
    return {
        "missing": "merge_grant",
        "org_id": run.org,
        "wg_id": wg,
        "person_id": person,
        "repo": repo.lower(),
        "base": base,
        "steps": [
            {
                "who": "an admin or a merge manager of the organization grants it (never a session)",
                "command": f"agent-platform merge grant-set --wg {wg} --person {person}"
                f" --repo {repo.lower()} --base {base}",
            }
        ],
    }


@dataclass
class Run:
    """The parts of one command: the account, the hub's reads and the workgroups."""

    account: Account
    hub: Hub
    org: str
    places: _Places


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
    `no_grant` with its remediation, module docstring "Provisioning after a refused `no_grant`")."""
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
        refusals.settled(error)  # the blocker names it, and the command's answer the blocked merge (`_report`)
        refused = reason if isinstance(reason, str) else code
        if refused == "no_grant":
            remedy = _grant_remedy(run, wg, repo, str(row["base"]))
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
    except PlatformError as error:
        refusals.not_read("verification", error, pull=ref)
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
    """Ask for every `(ref, row)` that the row does not block, follow the requests and report each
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
        except PlatformError as error:
            refusals.not_read("merge_requests", error, org_id=run.org)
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
    refusals.settled(error)  # followed below, or named with the outcome `unclear` (`_report`)
    try:
        live = _live(account, wg, str(row["repo"]), int(row["number"]))
    except PlatformError as unread:
        refusals.not_read("merge_requests", unread, wg_id=wg)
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
        except PlatformError as error:
            refusals.not_read("task", error, pull=ref)
            code = "task_unreadable"
    if code == "draft":
        return _blocked(ref, [_blocker(code)], remediation=[ready_remedy(ref)]), None
    if code is not None or wg is None:
        return _blocked(ref, [_blocker(code or "no_task")]), None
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


def _prepared(account: Account, hub: Hub, org: str, wg: str | None) -> Run:
    return Run(account, hub, org, _Places(account, wg))


def _offered(result: dict[str, Any], command: str) -> dict[str, Any]:
    """A refused result with the person's own act as the way past it (`own_way`, module docstring, "The person's own
    account"), where that act passes over what refused it."""
    codes = {item["code"] for item in result.get("blockers") or []}
    if result["outcome"] != "blocked" or not codes or codes & NOT_LIFTED:
        return result
    way = {
        "who": "on the order of a person whose GitHub account may do it there (ADR-3819)",
        "command": f"agent-platform {command} {result['pull']} --own-account",
    }
    return {**result, "own_way": way, "lines": [*lines_of(result), f"  > {way['who']}: {way['command']}"]}


def _own(
    account: Account, ref: str, act: str, *, orgs: list[str], method: str | None, wait: int
) -> dict[str, Any] | None:
    """The act of the person (`personacts`), None where no organization of the user names the pull request. Which acts
    the hub's page offers on a release is the hub's word alone, as in the browser."""
    repo, number = pulls.parse_ref(ref)
    found = personacts.page(account, orgs, repo, number)
    if found is None:
        return None
    org, page = found
    return personacts.give(account, org, page, act, method=method, wait=wait)


def pr_act(account: Account, ref: str, act: str) -> dict[str, Any]:
    """`pr approve|close|reopen <pull>`: the act of the person's own account, `blocked` `not_kept` where no
    organization of the user names the pull request."""
    repo, number = pulls.parse_ref(ref)
    given = _own(account, ref, act, orgs=_orgs(account, None), method=None, wait=WAIT_DEFAULT)
    if given is not None:
        return given
    result = _blocked(f"{repo}#{number}", [_blocker("not_kept")])
    return _report({**result, "lines": lines_of(result)}, act)


def _report(result: dict[str, Any], act: str, *, part: bool = False) -> dict[str, Any]:
    """The result as the command answers it: an act that did not come about is named in `refused`
    (`personacts.named`), and so is a merge the hub's row shows at another head than the one asked for."""
    if result.get("verification") == "head_mismatch":
        why = PlatformError("hub_refused", reason="head_mismatch", outcome=result["outcome"], next=ACT_UNCLEAR)
        refusals.refuse(act, why, pull=result["pull"])
    return personacts.named(result, act, part=part)


def pr_merge(
    account: Account, ref: str, *, wg: str | None, wait: int | None, own: bool = False, method: str | None = None
) -> dict[str, Any]:
    """`pr merge <pull>`: ask the hub to merge one pull request now and report the merge commit or every blocker; with
    `own`, and for a repository the hub does not keep, the merge of the person's own account."""
    seconds = _wait(wait)
    repo, number = pulls.parse_ref(ref)
    shown = f"{repo}#{number}"
    hub = Hub(account)
    orgs = _orgs(account, wg)
    org = None if own else _org_of(hub, orgs, repo)
    row = None if org is None else hub.row(org, repo, number)
    if org is None:
        given = _own(account, ref, "merge", orgs=orgs, method=method, wait=seconds)
        if given is not None:
            return given
    if org is None or row is None:
        result = _blocked(shown, [_blocker("not_kept")])
        return _report({**result, "lines": lines_of(result)}, "merge")
    if method is not None:
        raise PlatformError("invalid_argument", reason="method_needs_own_account")
    [result] = _run(_prepared(account, hub, org, wg), [(shown, _checked(row))], seconds)
    return _report(_offered(result, "pr merge"), "merge")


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


def pr_merge_all(account: Account, repo: str, *, wg: str | None, wait: int | None) -> dict[str, Any]:
    """`pr merge --all --repo`: ask for every open pull request of the repository that is no draft and no release,
    and report merged, blocked, pending and unclear ones (module docstring)."""
    seconds = _wait(wait)
    if mergerequests.REPO.fullmatch(repo) is None:
        raise PlatformError("invalid_argument", reason="repo")
    hub = Hub(account)
    org = _org_of(hub, _orgs(account, wg), repo)
    if org is None:
        raise PlatformError("hub_refused", hub_error="not_found", reason="not_kept")
    rows = sorted(_open_rows(account, org, repo), key=lambda item: int(item.get("number", 0)))
    items = [(f"{repo.lower()}#{int(item['number'])}", item) for item in rows]
    results = _run(_prepared(account, hub, org, wg), items, seconds)
    names = ("merged", "blocked", "pending", "unclear")
    groups = {name: [r for r in results if r["outcome"] == name] for name in names}
    others = [r for r in results if r["outcome"] not in groups]
    asked = [r for r in results if not {item["code"] for item in r.get("blockers") or []} & NEVER_ASKED]
    went = any(r["outcome"] in personacts.UNDER_WAY for r in asked)
    for result in asked:
        _report(result, "merge", part=went)
    return {
        "repo": repo.lower(),
        "org_id": org,
        **groups,
        "ended": others,
        "counts": {name: len(found) for name, found in {**groups, "ended": others}.items()},
        "lines": [line for result in results for line in result["lines"]],
    }


# --- a draft: the hand-off to its task's session ---


def ready_remedy(ref: str) -> dict[str, Any]:
    """The step that takes a draft out of draft (module docstring, "A draft"): `pr ready`, which hands it to the pull
    request's task."""
    return {
        "missing": "ready",
        "steps": [
            {
                "who": "the pull request's task takes it out of draft once both reviews name its head, or Review 1"
                " alone where Review 2 follows the merge (ADR-1905, ADR-1153)",
                "command": f"agent-platform pr ready {ref}",
            }
        ],
    }


READY_TEXT = (
    "Platform hand-off (agent-platform pr ready, ADR-1905), a Ready order only: pull request {ref} is a draft at head"
    " {head}. First read the pull request (github.get_pull_request): when its head is no longer {head} or it is no"
    " longer a draft, change nothing and answer that. Otherwise request github.update_pull_request with repo {repo},"
    " number {number} and draft false. The platform grants it only with Review 1 and a clean Review 2 of exactly the"
    " current head, or a clean Review 1 alone where Review 2 follows the merge (ADR-1153), and no person's draft hold"
    " (ADR-1298); if it refuses, change nothing else and answer the refusal and"
    " its reason. Then answer whether the pull request is ready, and stop. This order asks for no merge: do not request"
    " github.merge for it; a merge needs its own authorized instruction, and your task's own instructions stay binding."
)
"""The one instruction `pr ready` sends to the pull request's task (module docstring, "A draft"): a Ready order only,
checked against the head it names before anything is sent; it never orders a merge (ADR-1905)."""


def pr_ready(account: Account, ref: str, *, own: bool = False) -> dict[str, Any]:
    """`pr ready <pull>`: with `own`, and for a repository the hub does not keep, the Ready of the person's own account
    (module docstring). Otherwise hand the step out of draft to the session of the pull request's task (module
    docstring, "A draft"): `handed` with the task and the prompt the hub took, or `blocked` with the one
    reason no instruction was sent (`not_kept`, `not_open`, `release_pull`, `not_draft`, `no_task`, `led_by_other`)."""
    repo, number = pulls.parse_ref(ref)
    shown = f"{repo}#{number}"
    hub = Hub(account)
    orgs = _orgs(account, None)
    org = None if own else _org_of(hub, orgs, repo)
    if org is None:
        given = _own(account, ref, "ready", orgs=orgs, method=None, wait=WAIT_DEFAULT)
        if given is not None:
            return given
    row = None if org is None else hub.row(org, repo, number)
    code: str | None = "not_kept" if org is None or row is None else None
    if row is not None:
        checked = _checked(row)
        code = _precheck(checked)
        if code == "draft":
            code = None
        elif code is None:
            code = "not_draft"
        task = _task_of(checked)
        if code is None and task is None:
            code = "no_task"
    if code is None and missionclaim.lead_of_pull(account, repo, number) is not None:
        code = "led_by_other"  # the order is sealed, so the hub sees its task but not its pull request
    if code is not None or row is None:
        result = _blocked(shown, [_blocker(code or "not_kept")])
        shown_as = {**result, "lines": lines_of(result)}
        return _report(_offered(shown_as, "pr ready") if code == "no_task" else shown_as, "ready")
    text = READY_TEXT.format(ref=shown, head=row["head_sha"], repo=repo, number=number)
    sent = tasks.task_prompt(account, str(task), text)
    result = {
        "pull": shown,
        "outcome": "handed",
        "task_id": sent["task_id"],
        "session_id": sent.get("session_id"),
        "head_sha": row["head_sha"],
        "url": sent.get("url"),
    }
    lines = [
        f"handed: {shown} -> task {sent['task_id']}",
        "  > a Ready order only: its session checks the head, requests github.update_pull_request draft false and"
        " reports; the Ready rule decides (ADR-1298); a merge needs its own order (pr merge)",
    ]
    return {**result, "lines": lines}


def _ready(account: Account, args: Any, context: Context) -> dict[str, Any]:
    return pr_ready(account, args.pull, own=args.own_account)


# --- the command ---


def _merge(account: Account, args: Any, context: Context) -> dict[str, Any]:
    if args.all:
        if args.pull is not None or args.repo is None:
            raise PlatformError("invalid_argument", reason="all_needs_repo")
        if args.own_account or args.method is not None:
            raise PlatformError("invalid_argument", reason="own_account_one_pull")
        return pr_merge_all(account, args.repo, wg=args.wg, wait=args.wait)
    if args.pull is None or args.repo is not None:
        raise PlatformError("invalid_argument", reason="pull_request")
    return pr_merge(account, args.pull, wg=args.wg, wait=args.wait, own=args.own_account, method=args.method)


OWN_HELP = (
    "past the hub's conditions with the person's own GitHub account, only on their order: signed by their agent with"
    " full access, else confirmed with their passkey; a repository the hub does not keep always goes this way"
)


def _act_of(act: str) -> Callable[[Account, Any, Context], dict[str, Any]]:
    return lambda account, args, context: pr_act(account, args.pull, act)


ACTS = (
    ("approve", "approve a pull request at its current head", "genehmigen zustimmen freigeben approve review"),
    ("close", "close a pull request without a merge", "schliessen ablehnen close abandon"),
    ("reopen", "open a closed pull request again", "wieder öffnen reopen"),
)
"""`pr_act` as commands: the act, what it does and its words of the search."""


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
    sub.add_argument("--own-account", action="store_true", help=OWN_HELP)
    sub.add_argument("--method", choices=METHODS, help="the method of the person's own merge (default: the hub's)")
    ready = tree.command(
        group,
        "ready",
        _ready,
        "hand a finished draft to its task's session to take it out of draft (ADR-1905); the platform's Ready rule"
        " grants it only with both reviews of exactly the head, or Review 1 alone where Review 2 follows the merge, and"
        " no person's draft hold",
        writes=True,
        example="agent-platform pr ready <owner>/<name>#<n>",
        words="bereit ready entwurf draft aus dem entwurf nehmen leave draft handoff",
        then="agent-platform pr merge <owner>/<name>#<n>",
    )
    ready.add_argument("pull", help=pulls.PULL_HELP)
    ready.add_argument("--own-account", action="store_true", help=OWN_HELP)
    for act, what, words in ACTS:
        given = tree.command(
            group,
            act,
            _act_of(act),
            f"{what} with your user's own GitHub account (ADR-3819), in every repository; only on your user's explicit"
            " order for exactly this pull request",
            writes=True,
            example=f"agent-platform pr {act} <owner>/<name>#<n>",
            words=words,
            then="agent-platform pr show <owner>/<name>#<n>",
        )
        given.add_argument("pull", help=pulls.PULL_HELP)
