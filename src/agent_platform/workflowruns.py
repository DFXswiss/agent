"""`workflow-run start|rerun|list|show`: GitHub workflows started and re-run by the hub for the user
(contracts/changes/WORKFLOW-RUNS.md; the group `workflow` holds the workflows of tasks, `agent_platform.workflows`).

The hub alone decides and writes: it holds the reviewed list of the workflows and the branches they may run on, checks
the user's right and sends each request to GitHub at most once. The tool calls no GitHub and judges nothing; it prints
what the hub answered. No heavy suite starts this way, on no branch (ADR-4554).

- `start` and `rerun` answer as soon as the hub stored the request (`queued`); `show` reads its state, its outcome and
  the run it made. Each carries an `idempotency_key` (`--key`, else a new one): the same command with the same key gets
  the first request back, so a lost answer never starts twice.
- `rerun --own-account` and `start --own-account` are the person's own acts (ADR-3819, `personacts.rerun` and `start`),
  past the hub's conditions: the person's agent with full access signs them or the person confirms them (ADR-4749), the
  central executor writes them with their GitHub account, and GitHub judges the right. A re-run goes in every
  repository, a start where the hub knows the person's right.
- `list` shows the permitted workflows of a repository and the newest runs the hub keeps, never GitHub's own list;
  `current` false says that the hub's copy may miss runs now.
- The organization is `--org`, else the first one of the user whose hub keeps the repository (`show`: that holds the
  request). A repository none of them keeps may still be one the hub's GitHub installation reaches (ADR-3800): the
  user's only organization is taken then, and of several the first whose hub answers `list` for it.
- In such a repository (`outside` true) an admin of the organization re-runs any run by its ID, GitHub judges it, and
  `list` shows the runs GitHub's deliveries named; `start` is refused (`start_outside`).
- A refusal of the hub comes with its `reason`; with `run_active` also the run or the request that is in the way, with
  `led_by_other` the orchestrator that leads the pull request (`holder`) and `until` when. A repository no hub reaches
  is `workflow_run_not_kept`, and the agent of a task's session is told its own way (`workflow_run_session`).
"""

from __future__ import annotations

import re
from typing import Any
from urllib.parse import urlencode

from agent_platform import personacts, prmerge, refusals
from agent_platform.account import Account
from agent_platform.commands import Context, Tree
from agent_platform.errors import RUN_REFUSED, PlatformError
from agent_platform.eventio import uuid_argument
from agent_platform.hub import segment
from agent_platform.pullstate import Hub
from agent_runner.crypto.ids import uuid7

REPO_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]{0,38}/[A-Za-z0-9._-]{1,100}")
WORKFLOW_RE = re.compile(r"[A-Za-z0-9._-]{1,95}\.ya?ml")
BRANCH_RE = re.compile(r"[A-Za-z0-9._/-]{1,255}")
KEY_RE = re.compile(r"[A-Za-z0-9_-]{8,64}")
RUN_RE = re.compile(r"[1-9][0-9]{0,15}")
NOT_KEPT = "workflow_run_not_kept"
SESSION = "workflow_run_session"
GITHUB_SAID = {
    "http_403": "GitHub refused it: the run cannot run again now (it still runs, or it is too old)",
    "http_404": "GitHub knows no such run in this repository",
    "http_409": "GitHub refused it: the run is in a state that allows no re-run now",
    "http_422": "GitHub refused it: the run cannot run again",
    "repository_kept": "the hub coordinates the repository by now: ask again, its rules hold there",
}
"""What the end of a request says beyond its reason."""
OWN_WAIT_S = 60
"""How long a command with `--own-account` waits for GitHub's answer to the person's act."""
OWN_HELP = (
    "past the hub's conditions with the person's own GitHub account, only on their order: signed by their agent with"
    " full access, else confirmed with their passkey"
)
WORDS = "workflow run start rerun re-run dispatch light check ci github actions starten wiederholen"


def _named(value: str, pattern: re.Pattern[str], reason: str) -> str:
    """An argument in its form, `invalid_argument` with `reason` before anything is sent otherwise."""
    if pattern.fullmatch(value) is None:
        raise PlatformError("invalid_argument", reason=reason)
    return value


def _reaching(account: Account, places: list[str], repo: str) -> str:
    """The organization of a repository no hub keeps (module docstring): the only one, whose hub judges the request
    itself, else the first whose hub answers for the repository. A refusal for a right the user lacks is no answer."""
    if len(places) == 1:
        return places[0]
    for place in places:
        try:
            account.call("GET", f"/v1/orgs/{segment(place)}/workflow-runs?{urlencode({'repo': repo.lower()})}")
        except PlatformError as error:
            if error.fields.get("hub_error") in ("not_found", "forbidden"):
                continue
            raise
        return place
    raise PlatformError("hub_refused", reason=NOT_KEPT)


def _org(account: Account, repo: str, org: str | None) -> str:
    """`--org`, else the first organization of the user whose hub keeps the repository, else the one that reaches it."""
    if org is not None:
        return str(uuid_argument(org))
    places = prmerge._orgs(account, None)
    return prmerge._org_of(Hub(account), places, repo) or _reaching(account, places, repo)


def refusal(error: PlatformError) -> PlatformError:
    """The hub's `409 conflict` and `403 forbidden` with the `reason` it names and what is in the way, its `404` as
    `workflow_run_not_kept` and its refusal of a session's agent with the way that works; any other as it came."""
    code, reason = error.fields.get("hub_error"), error.detail.get("reason")
    known = {"not_found": NOT_KEPT, "mode_needs_instruction": SESSION}.get(str(code))
    if known is not None:
        return PlatformError("hub_refused", hub_error=code, status=error.fields.get("status"), reason=known)
    if code not in ("conflict", "forbidden") or not isinstance(reason, str):
        return error
    named = {name: error.detail[name] for name in ("run_id", "request", "holder", "until") if name in error.detail}
    return PlatformError("hub_refused", hub_error=code, status=error.fields.get("status"), reason=reason, **named)


def line(request: dict[str, Any]) -> str:
    """One request: its state, what it starts or re-runs and where, a reason and the run it made. A re-run outside the
    hub's list names its run and repository, since the hub may hold neither its workflow nor its branch."""
    run = request.get("run")
    what = f"{request.get('workflow')} on {request.get('branch')}"
    if request.get("outside") is True:
        what = f"run {request.get('run_id')} of {request.get('repo')}"
        what += "".join(f" {request[name]}" for name in ("workflow", "branch") if request.get(name))
    shown = f"{request.get('state')}: {request.get('action')} {what}"
    if request.get("reason"):
        shown += f" reason={request['reason']}"
        said = GITHUB_SAID.get(str(request["reason"]))
        shown += "" if said is None else f" ({said})"
    if isinstance(run, dict):
        shown += f" run={run.get('id')}/{run.get('attempt')} {run.get('conclusion') or run.get('status')}"
    return shown


def _ask(account: Account, org: str, body: dict[str, Any], key: str | None) -> dict[str, Any]:
    chosen = _named(key, KEY_RE, "key") if key is not None else uuid7()
    try:
        path = f"/v1/orgs/{segment(org)}/workflow-run-requests"
        found = account.call("POST", path, {**body, "idempotency_key": chosen})
    except PlatformError as error:
        raise refusal(error) from None
    lines = [line(found)]
    if found.get("state") in ("refused", "unsettled"):  # a repetition of a key gets the request as it ended
        why = PlatformError("hub_refused", reason=str(found.get("reason") or found["state"]), next=RUN_REFUSED)
        refusals.not_done(f"workflow_{body['action']}", why, request_id=found.get("id"), state=found["state"])
    else:
        lines.append(f"  > the hub sends it within seconds: workflow-run show {found.get('id')} --org {org}")
    return {"org_id": org, "idempotency_key": chosen, "request": found, "lines": lines}


def start(
    account: Account, repo: str, *, workflow: str, branch: str, org: str | None, key: str | None
) -> dict[str, Any]:
    """`workflow-run start` (module docstring): the stored request as the hub answered it."""
    body = {
        "action": "start",
        "repo": _named(repo, REPO_RE, "repo").lower(),
        "workflow": _named(workflow, WORKFLOW_RE, "workflow"),
        "branch": _named(branch, BRANCH_RE, "branch"),
    }
    return _ask(account, _org(account, repo, org), body, key)


def rerun(account: Account, repo: str, *, run: str, every: bool, org: str | None, key: str | None) -> dict[str, Any]:
    """`workflow-run rerun`: the failed jobs of a finished run again, with `--all` every job."""
    body = {
        "action": "rerun",
        "repo": _named(repo, REPO_RE, "repo").lower(),
        "run_id": int(_named(run, RUN_RE, "run")),
        "all": every,
    }
    return _ask(account, _org(account, repo, org), body, key)


def runs(account: Account, repo: str, *, branch: str | None, org: str | None) -> dict[str, Any]:
    """`workflow-run list`: the permitted workflows and the newest kept runs."""
    query = {"repo": _named(repo, REPO_RE, "repo").lower()}
    if branch is not None:
        query["branch"] = _named(branch, BRANCH_RE, "branch")
    place = _org(account, repo, org)
    try:
        found = account.call("GET", f"/v1/orgs/{segment(place)}/workflow-runs?{urlencode(query)}")
    except PlatformError as error:
        raise refusal(error) from None
    lines = [
        f"{item['workflow']} ({item['kind']}): start on {', '.join(item['start']) or 'none'};"
        f" re-run on {', '.join(item['rerun']) or 'none'}"
        for item in found.get("workflows", [])
    ]
    lines += [
        f"{item['id']}/{item['attempt']} {item['workflow']} on {item['branch']} {str(item['head_sha'])[:12]}"
        f" {item['conclusion'] or item['status']}"
        for item in found.get("runs", [])
    ]
    if found.get("outside") is True:
        lines.append(
            "  > the hub does not coordinate this repository: it shows the runs GitHub's deliveries named, and older"
            " ones may be missing; workflow-run rerun takes the ID of any run"
        )
    if found.get("current") is not True:
        lines.append("  > the hub's copy of the runs is not current: a missing run says nothing now")
    return {"org_id": place, **found, "lines": lines}


def show(account: Account, request: str, *, org: str | None) -> dict[str, Any]:
    """`workflow-run show`: a request with its outcome and the run it made."""
    ident = str(uuid_argument(request))
    places = [str(uuid_argument(org))] if org is not None else prmerge._orgs(account, None)
    for place in places:
        try:
            found = account.call("GET", f"/v1/orgs/{segment(place)}/workflow-run-requests/{segment(ident)}")
        except PlatformError as error:
            if error.fields.get("hub_error") == "not_found":
                continue
            raise
        return {"org_id": place, "request": found, "lines": [line(found)]}
    raise PlatformError("hub_refused", reason="workflow_run_request_unknown")


def _place(account: Account, repo: str, org: str | None) -> tuple[str, bool]:
    """The organization of an act of the person on `repo`, and whether its hub keeps the repository."""
    orgs = [str(uuid_argument(org))] if org is not None else prmerge._orgs(account, None)
    if not orgs:
        raise PlatformError("hub_refused", reason=NOT_KEPT)
    kept = prmerge._org_of(Hub(account), orgs, repo)
    return kept or orgs[0], kept is not None


def start_own(account: Account, repo: str, *, workflow: str, branch: str, org: str | None) -> dict[str, Any]:
    """`workflow-run start --own-account`: the start of the person's own GitHub account (`personacts.start`)."""
    name = _named(repo, REPO_RE, "repo").lower()
    what, where = _named(workflow, WORKFLOW_RE, "workflow"), _named(branch, BRANCH_RE, "branch")
    place, _kept = _place(account, name, org)
    return personacts.start(account, place, name, what, where, wait=OWN_WAIT_S)


def rerun_own(account: Account, repo: str, *, run: str, every: bool, org: str | None) -> dict[str, Any]:
    """`workflow-run rerun --own-account`: the re-run of the person's own GitHub account (`personacts.rerun`)."""
    name, number = _named(repo, REPO_RE, "repo").lower(), int(_named(run, RUN_RE, "run"))
    place, kept = _place(account, name, org)
    return personacts.rerun(account, place, name, number, every=every, kept=kept, wait=OWN_WAIT_S)


def _own(args: Any) -> bool:
    """Whether the command is the person's own act, which has no idempotency key."""
    if args.own_account and args.key is not None:
        raise PlatformError("invalid_argument", reason="own_account_no_key")
    return bool(args.own_account)


def _start(account: Account, args: Any, context: Context) -> dict[str, Any]:
    if _own(args):
        return start_own(account, args.repo, workflow=args.workflow, branch=args.branch, org=args.org)
    return start(account, args.repo, workflow=args.workflow, branch=args.branch, org=args.org, key=args.key)


def _rerun(account: Account, args: Any, context: Context) -> dict[str, Any]:
    if _own(args):
        return rerun_own(account, args.repo, run=args.run, every=args.all, org=args.org)
    return rerun(account, args.repo, run=args.run, every=args.all, org=args.org, key=args.key)


def _runs(account: Account, args: Any, context: Context) -> dict[str, Any]:
    return runs(account, args.repo, branch=args.branch, org=args.org)


def _show(account: Account, args: Any, context: Context) -> dict[str, Any]:
    return show(account, args.request, org=args.org)


ORG_HELP = "the organization (default: the first of yours whose hub keeps or reaches the repository)"
KEY_HELP = "the idempotency key of a repetition (8-64 of A-Z a-z 0-9 _ -); default: new"


def register(tree: Tree) -> None:
    group = tree.group("workflow-run", "GitHub workflows the hub starts and re-runs for you, and their runs")
    asked = tree.command(
        group,
        "start",
        _start,
        "start a permitted workflow, a light check or one that makes files, on the branch of an open pull request; no"
        " heavy suite starts this way",
        writes=True,
        example="agent-platform workflow-run start --repo <owner>/<name> --workflow platform-static.yml"
        " --branch <branch>",
        words=WORDS,
        then="agent-platform workflow-run show <request_id>",
    )
    asked.add_argument("--repo", required=True, help="the repository, <owner>/<name>")
    asked.add_argument("--workflow", required=True, help="the workflow's file name below .github/workflows")
    asked.add_argument("--branch", required=True, help="develop, staging, main or the branch of an open pull request")
    again = tree.command(
        group,
        "rerun",
        _rerun,
        "run the failed jobs of a finished run of a permitted workflow again (--all: every job); in a repository the"
        " hub does not coordinate any run, for an admin of the organization",
        writes=True,
        example="agent-platform workflow-run rerun --repo <owner>/<name> --run <run_id>",
        words=WORDS,
        then="agent-platform workflow-run show <request_id>",
    )
    again.add_argument("--repo", required=True, help="the repository, <owner>/<name>")
    again.add_argument("--run", required=True, help="the ID of the run (`workflow-run list` shows it)")
    again.add_argument("--all", action="store_true", help="every job, not only the failed ones")
    for command in (asked, again):
        command.add_argument("--own-account", action="store_true", help=OWN_HELP)
        command.add_argument("--org", help=ORG_HELP)
        command.add_argument("--key", help=KEY_HELP)
    listed = tree.command(
        group,
        "list",
        _runs,
        "the permitted workflows of a repository with their branches, and the newest runs the hub keeps",
        example="agent-platform workflow-run list --repo <owner>/<name> --branch develop",
        words=WORDS,
    )
    listed.add_argument("--repo", required=True, help="the repository, <owner>/<name>")
    listed.add_argument("--branch", help="only the runs of this branch")
    listed.add_argument("--org", help=ORG_HELP)
    shown = tree.command(
        group,
        "show",
        _show,
        "one request: queued, claimed, sent, refused or unsettled, its reason and the run it made",
        example="agent-platform workflow-run show <request_id>",
        words=WORDS,
    )
    shown.add_argument("request", help="the ID of the request")
    shown.add_argument("--org", help="the organization of the request (default: the one of yours that holds it)")
