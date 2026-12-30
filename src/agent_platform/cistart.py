"""`pr ci-start`, `pr ci-starts` and `task ci-rerun`: a member with write rights starts the checks of a pull request
head, or runs ended ones again, as a platform action (docs/platform/pull-request-records.md, "The comments end"; the
hub's side: `agent_hub.cistart`).

The same action as the control on the web's pull request page, for a local agent and for the hosted orchestrator,
which runs the agent tool for its user (ADR-1528). It asks the hub, which decides and answers at once; the tool never
calls GitHub and decides nothing (KONZEPT E-58).

- **The switch.** Every command asks the hub first (`features.ci_start_action` of the signed `GET /v1/config`, as
  `agent_platform.todos` asks for its feature): while it is not true the command ends as `hub_refused` with `reason`
  `ci_start_action_off`, before any other request, and the comment `/agent-ci run <head sha> [<check> ...]` is the only
  way.
- **The start.** `pr ci-start <owner>/<name>#<n> --head <sha> [--check <check> ...]` asks the hub to start the named
  checks of exactly that head, light or heavy (without `--check`: every heavy check of the base's `.agent/ci.json`), as
  the comment does (`POST /v1/workgroups/{wg}/ci-starts`). The hub stores it `open`; the CI controller takes it on its
  next poll. `pr ci-starts <owner>/<name>#<n> [--before <start>]` shows one page of the starts, newest first, with their
  state (`open`, `taken`, `refused`, and as the hub reads them `not_the_head`, `not_open`, `expired`) and the reason of
  a refused one; `next` names the `--before` of the next page while older ones follow.
- **The rerun** (ADR-889, amendment of 2026-12-29). `task ci-rerun --task <task_id> --run <run> [--check <check> ...]
  [--all]` runs checks of a platform CI run again on the same head, as "Re-run jobs" does on GitHub: those that ended
  and did not pass, with `--all` every ended one, with `--check` the named ones. It reads the run's sealed events as
  `task ci` does, takes the pull request, the head and the names from them and asks the hub for a start with `rerun`.
  A run without a check to run again is `invalid_argument` `nothing_to_rerun`, an unknown one `run_unknown`; a check
  still open runs on and is left out. `pr ci-start --rerun --check <check>` asks the same for a run whose events
  cannot be read. The hub needs no Review 1 for it.
- **An admin's start past the review rule** (ADR-4463). `pr ci-start --past-review` starts exactly the checks it orders
  although the head's Review 1 is missing; the hub takes it from an admin of the organization only, in every workgroup
  of it, and its audit names the rule passed over. The admin's local agent and hosted orchestrator order it for them; an
  agent acting as a session does not. A Review 1 the hub finds is passed over by nobody: the start is an ordinary one.
- **The workgroup.** `--wg`, else the workgroup of the task the hub links to the pull request (as `pr merge` finds it),
  or, for a pull request in a repository no organization of the user lists, that of the task its row names (`_outside`).
  When the hub answers that the checks belong to another workgroup and names it (`other_workgroup`), a start without
  `--wg` is sent there once. A pull request the hub does not keep is `hub_refused` `ci_start_not_kept`, one without a
  task `ci_start_no_task`, one whose task the user may not read `ci_start_no_access`.
- **Refusals.** The hub's refusal comes with its `reason` (`REASONS`, `FORBIDDEN`, and for a code without one
  `ci_start_session` and `ci_start_unknown`), and `next` says what to do about it: the text of
  `errors.NEXT_FOR_REASON` for `ci_start_<reason>`, because the same reason means something else to another command. A
  start the controller refused, that no controller may serve, or that waits for the controller's regular poll
  (`waiting`, ADR-4463) shows its reason and what to do in `pr ci-starts` (`TOLD`).
"""

from __future__ import annotations

import re
from typing import Any
from urllib.parse import urlencode

from agent_platform import prmerge, pulls, sessions, taskci
from agent_platform.account import Account
from agent_platform.commands import Context, Tree
from agent_platform.errors import NEXT_FOR_REASON, PlatformError
from agent_platform.eventio import uuid_argument
from agent_platform.hub import segment
from agent_platform.pullstate import Hub

FEATURE = "ci_start_action"
CONFIG = "/v1/config"
SWITCHED_OFF = "ci_start_action_off"
SHA_RE = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")
CHECK_RE = re.compile(r"[a-z0-9][a-z0-9_-]{0,39}")
"""A check name as the comment command reads it (`agent_runner.ci.github.COMMAND`)."""
CHECKS_MAX = 20
"""The most names one start carries (`agent_hub.cistart.models.CHECKS_MAX`)."""
REASONS = (
    "not_coordinated",
    "no_task",
    "other_workgroup",
    "not_open",
    "not_the_head",
    "review1_missing",
    "duplicate",
)
"""Why the hub refuses a start with `409 conflict` (`agent_hub.cistart.store.HUB_REASONS`)."""
FORBIDDEN = ("wg_write", "org_admin", "wg_archived")
"""Why the hub refuses the person with `403 forbidden` (`agent_hub.cistart.store._writable`)."""
CODES = {"mode_needs_instruction": "ci_start_session", "not_found": "ci_start_unknown"}
"""The hub's refusals without a reason of their own, by their code."""
ELSEWHERE = "other_workgroup"
"""The reason of a start in another workgroup than the one that bears the head's checks."""
GITHUB = (
    "start the repository's own GitHub workflows on the pull request's page or at GitHub, or run one again with"
    " workflow-run rerun --repo <owner>/<name> --run <run_id> --own-account"
)
FOLLOWED = (
    "the label ci, Ready for review or a clean Review 1 record of the head makes the regular poll of a draft bring it;"
    " until then nothing starts, and within an hour the start expires"
)
TOLD = {
    "unknown_check": "a name is no check of .agent/ci.json on the base branch, or --rerun named a heavy check that"
    " never ran on this head: take the names from `checks` of that file, and start a heavy check for the first time"
    " without --rerun: pr ci-start {pull} --head <sha> --check <check>",
    ELSEWHERE: "the checks are borne by the workgroup whose session created the pull request: pr ci-start {pull}"
    " --head <sha> --wg <wg_id>",
    "not_from_session": f"no session of the platform created the pull request, so nobody bears its checks: {GITHUB}",
    "pull_request_left": "the pull request closed or got another head before the CI controller took the start, which"
    " ends what it passed over also when that head is back: start it again with pr ci-start {pull} --head <sha>"
    " --past-review, or without it once the head has its Review 1",
    "head_not_synced": "the CI controller reads nothing at GitHub for this start and does not follow the head yet:"
    f" {FOLLOWED}",
    "archive_not_synced": "the CI controller reads nothing at GitHub for this start, and its regular poll has not"
    f" brought the head's code yet, usually with the next one: {FOLLOWED}",
    "unserved": f"a CI controller of the workgroup does not serve this repository; unless another one does, nothing"
    f" starts and the start expires within an hour: {GITHUB}",
}
"""What to do about a start of the list that starts nothing, by the controller's reason, what it waits for (`waiting`)
or `unserved`."""
RERUN_WORDS = "ci rerun re-run retry again restart failed aborted jobs check wiederholen erneut neu starten"
WORDS = "ci checks heavy schwer start starten prüfungen run agent-ci suite"


def enabled(account: Account) -> bool:
    """Whether the hub has the start switched on: `features.ci_start_action` of its signed `GET /v1/config`."""
    features = account.call("GET", CONFIG).get("features")
    return isinstance(features, dict) and features.get(FEATURE) is True


def _outside(account: Account, orgs: list[str], repo: str, number: int) -> str | None:
    """The task of a pull request in a repository no organization of the user lists, as its row names it
    (`GET /v1/orgs/{org}/pulls/{owner}/{name}/{number}/records`); None when none keeps one."""
    owner, name = repo.lower().split("/")
    for org in orgs:
        path = f"/v1/orgs/{segment(org)}/pulls/{segment(owner)}/{segment(name)}/{number}/records?limit=1"
        try:
            pull = account.call("GET", path).get("pull")
        except PlatformError as error:
            if error.fields.get("status") == 404:
                continue
            raise
        if isinstance(pull, dict) and isinstance(pull.get("task_id"), str):
            return str(pull["task_id"])
    return None


def _workgroup(account: Account, repo: str, number: int, wg: str | None) -> str:
    """`--wg`, else the workgroup of the pull request's task as the hub keeps it (module docstring)."""
    if wg is not None:
        return str(uuid_argument(wg))
    hub, orgs = Hub(account), prmerge._orgs(account, None)
    org = prmerge._org_of(hub, orgs, repo)
    row = None if org is None else hub.row(org, repo, number)
    if row is None:
        task = _outside(account, orgs, repo, number) if org is None else None
        if task is None:
            raise PlatformError("hub_refused", reason="ci_start_not_kept")
    else:
        task = prmerge._task_of(row)
        if task is None:
            raise PlatformError("hub_refused", reason="ci_start_no_task")
    try:
        return str(sessions.task_row(account, task)["wg_id"])
    except PlatformError as error:
        if error.fields.get("status") in (403, 404):
            raise PlatformError("hub_refused", reason="ci_start_no_access") from None
        raise


def refusal(error: PlatformError) -> PlatformError:
    """The hub's refusal of a start with its `reason` and, as `next`, what to do about it (module docstring); any other
    failure as it came. `wg_id`: the workgroup the hub names, with `other_workgroup` the one that bears the checks and
    with `duplicate` the one whose list shows the start that waits; the hub names neither to whoever may not read it."""
    code, reason = error.fields.get("hub_error"), error.detail.get("reason")
    known = {"conflict": REASONS, "forbidden": FORBIDDEN}.get(str(code), ())
    if reason not in known:
        reason = CODES.get(str(code))
        if reason is None:
            return error
    step = NEXT_FOR_REASON[("hub_refused", f"ci_start_{str(reason).removeprefix('ci_start_')}")]
    named = error.detail.get("wg_id") if reason in (ELSEWHERE, "duplicate") else None
    fields = {"wg_id": named} if isinstance(named, str) else {}
    return PlatformError(
        "hub_refused", hub_error=code, status=error.fields.get("status"), reason=reason, next=step, **fields
    )


def _send(account: Account, place: str, body: dict[str, Any]) -> dict[str, Any]:
    try:
        return account.call("POST", f"/v1/workgroups/{segment(place)}/ci-starts", body)
    except PlatformError as error:
        raise refusal(error) from None


def ci_start(
    account: Account,
    ref: str,
    *,
    head: str,
    checks: list[str],
    wg: str | None,
    rerun: bool = False,
    past_review: bool = False,
) -> dict[str, Any]:
    """`pr ci-start` (module docstring): the stored start as the hub answered it."""
    if not enabled(account):
        raise PlatformError("hub_refused", reason=SWITCHED_OFF)
    repo, number = pulls.parse_ref(ref)
    if SHA_RE.fullmatch(head) is None:
        raise PlatformError("invalid_argument", reason="head")
    names = sorted(set(checks))
    if len(names) > CHECKS_MAX or any(CHECK_RE.fullmatch(name) is None for name in names):
        raise PlatformError("invalid_argument", reason="check")
    if rerun and not names:
        raise PlatformError("invalid_argument", reason="check")
    if rerun and past_review:  # a rerun needs no Review 1
        raise PlatformError("invalid_argument", reason="past_review")
    place = _workgroup(account, repo, number, wg)
    body: dict[str, Any] = {"repo": repo.lower(), "number": number, "head_sha": head, "checks": names}
    if rerun:
        body["rerun"] = True  # an older hub refuses the field instead of starting something else
    if past_review:
        body["past_review"] = True  # an older hub refuses this one as well
    try:
        start = _send(account, place, body)
    except PlatformError as error:
        named = error.fields.get("wg_id") if error.fields.get("reason") == ELSEWHERE else None
        if wg is not None or not isinstance(named, str) or named == place:
            raise
        place = named  # the hub knows whose session created the pull request; the task's workgroup was a guess
        start = _send(account, place, body)
    shown = f"{repo}#{number}"
    lines = [
        f"{start.get('state')}: {shown} {head[:12]} checks={','.join(names) or 'every heavy check'}"
        + (" rerun" if rerun else "")
        + (" past the missing Review 1" if start.get("past_review") is True else ""),
        # the workgroup it was sent to, which need not be the one of the pull request's task
        f"  > the CI controller takes it on its next poll: pr ci-starts {shown} --wg {place}",
    ]
    return {"pull": shown, "wg_id": place, "start": start, "lines": lines}


def ci_rerun(account: Account, task: str, *, run: str, checks: list[str], every: bool) -> dict[str, Any]:
    """`task ci-rerun` (module docstring): the checks of the run that run again and the stored start."""
    if not enabled(account):
        raise PlatformError("hub_refused", reason=SWITCHED_OFF)
    if every and checks:
        raise PlatformError("invalid_argument", reason="check")
    runs = taskci.task_ci(account, task, run=run, limit=taskci.LIMIT_MAX)["runs"]
    if not runs:
        raise PlatformError("invalid_argument", reason="run_unknown")
    found = runs[0]
    ended = {str(check["check"]): check["state"] for check in found["checks"] if check["state"] not in taskci.OPEN}
    if checks:
        if any(name not in ended for name in checks):
            raise PlatformError("invalid_argument", reason="check")
        names = sorted(set(checks))
    else:
        names = sorted(name for name, state in ended.items() if every or state != "passed")
    if not names:
        raise PlatformError("invalid_argument", reason="nothing_to_rerun")
    wg = str(sessions.task_row(account, task)["wg_id"])
    pull = f"{found['repo']}#{found['number']}"
    return {"run": run, **ci_start(account, pull, head=found["sha"], checks=names, wg=wg, rerun=True)}


def _line(item: dict[str, Any]) -> str:
    """One start of `pr ci-starts`: its state, head, check names (none: every heavy one) and a refusal's reason."""
    checks = item.get("checks")
    names = ",".join(str(name) for name in checks) if isinstance(checks, list) else ""
    reason = item.get("reason")
    shown = f"{item.get('state')}: {str(item.get('head_sha'))[:12]} checks={names or 'heavy'}"
    shown += "".join(f" {flag}" for flag in ("rerun", "past_review", "unserved") if item.get(flag) is True)
    waiting = f" waiting={item['waiting']}" if _waits(item) else ""
    return shown + waiting + (f" reason={reason}" if reason else "")


def _waits(item: dict[str, Any]) -> bool:
    """Whether the start still waits, or expired while it did, for what its `waiting` names (ADR-4463)."""
    return isinstance(item.get("waiting"), str) and item.get("state") in ("open", "expired")


def ci_starts(account: Account, ref: str, *, wg: str | None, before: str | None = None) -> dict[str, Any]:
    """`pr ci-starts` (module docstring): one page of the starts of the pull request, newest first."""
    if not enabled(account):
        raise PlatformError("hub_refused", reason=SWITCHED_OFF)
    repo, number = pulls.parse_ref(ref)
    older = None if before is None else str(uuid_argument(before))
    place = _workgroup(account, repo, number, wg)
    query = urlencode({"repo": repo.lower(), "number": number, **({} if older is None else {"before": older})})
    found = account.call("GET", f"/v1/workgroups/{segment(place)}/ci-starts?{query}")
    listed = found.get("starts")
    starts: list[dict[str, Any]] = []
    if isinstance(listed, list):
        starts = [item for item in listed if isinstance(item, dict)]
    lines = [_line(item) for item in starts]
    held = {str(item.get("reason")) for item in starts}
    held |= {"unserved" for item in starts if item.get("unserved") is True and item.get("state") in ("open", "expired")}
    held |= {str(item["waiting"]) for item in starts if _waits(item)}
    lines += [f"  > {name}: {told.format(pull=f'{repo}#{number}')}" for name, told in TOLD.items() if name in held]
    cut = found.get("cut") is True
    following = str(starts[-1].get("id")) if cut and starts else None
    if following is not None:  # the workgroup it read, given or resolved, so the next page reads the same list
        lines.append(f"  > older starts: pr ci-starts {repo}#{number} --wg {place} --before {following}")
    return {"pull": f"{repo}#{number}", "wg_id": place, "starts": starts, "cut": cut, "next": following, "lines": lines}


def _start(account: Account, args: Any, context: Context) -> dict[str, Any]:
    asked = {"rerun": args.rerun, "past_review": args.past_review}
    return ci_start(account, args.pull, head=args.head, checks=args.check or [], wg=args.wg, **asked)


def _rerun(account: Account, args: Any, context: Context) -> dict[str, Any]:
    return ci_rerun(account, args.task, run=args.run, checks=args.check or [], every=args.all)


def _starts(account: Account, args: Any, context: Context) -> dict[str, Any]:
    return ci_starts(account, args.pull, wg=args.wg, before=args.before)


def register(tree: Tree) -> None:
    group = tree.group("pr", "pull requests linked to tasks (the index is sealed; the state is the hub's own)")
    start = tree.command(
        group,
        "ci-start",
        _start,
        "start the checks of exactly this head (every heavy one, or each --check) as the comment /agent-ci run does;"
        " the hub checks write rights in the workgroup or the admin role of the organization, the open pull request,"
        " its head and the head's Review 1, which an admin passes over with --past-review (only while ci_start_action"
        " is on)",
        writes=True,
        example="agent-platform pr ci-start <owner>/<name>#<n> --head <sha> --check <check>",
        words=WORDS,
        then="agent-platform pr ci-starts <owner>/<name>#<n> --wg <wg_id>",
    )
    start.add_argument("pull", help=pulls.PULL_HELP)
    start.add_argument("--head", required=True, help="the head SHA the checks run on (the current head)")
    start.add_argument(
        "--check", action="append", help="a check of .agent/ci.json, light or heavy (repeatable; none: every heavy one)"
    )
    start.add_argument("--wg", help="the workgroup (default: the workgroup of the pull request's task)")
    start.add_argument(
        "--rerun",
        action="store_true",
        help="run each --check again on this head whatever its end was (no Review 1 needed)",
    )
    start.add_argument(
        "--past-review",
        action="store_true",
        help="start them although the head's Review 1 is missing (an admin of the organization only; audited)",
    )
    listed = tree.command(
        group,
        "ci-starts",
        _starts,
        "one page of the starts of checks of a pull request, newest first, with their state and the reason of a"
        " refused one",
        example="agent-platform pr ci-starts <owner>/<name>#<n>",
        words=WORDS,
    )
    listed.add_argument("pull", help=pulls.PULL_HELP)
    listed.add_argument("--wg", help="the workgroup (default: the workgroup of the pull request's task)")
    listed.add_argument("--before", help="the start the page ends before (the next of the page before)")
    again = tree.command(
        tree.group("task", "tasks (sealed and opened on this computer)"),
        "ci-rerun",
        _rerun,
        "run the failed or aborted checks of a platform CI run again on the same head, as Re-run jobs does on GitHub"
        " (--all: every ended check; only while ci_start_action is on)",
        writes=True,
        example="agent-platform task ci-rerun --task <task_id> --run <run>",
        words=RERUN_WORDS,
        then="agent-platform task ci --task <task_id>",
    )
    again.add_argument("--task", required=True, help="the task that bears the run")
    again.add_argument("--run", required=True, help="the run (run of `task ci`, run= of its page)")
    again.add_argument("--check", action="append", help="only this ended check of the run (repeatable)")
    again.add_argument("--all", action="store_true", help="every ended check of the run, also the passed ones")
