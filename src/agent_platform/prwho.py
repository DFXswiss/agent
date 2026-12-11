"""`pr who <pull request>`: who made a pull request, in one read (ADR-930; 11-agent-access.md section 8.4).

The question "who made pull request X" is answered without `--wg` or `--org`: the tool computes the pull request's
opaque tag under every epoch of every workgroup the user reads in any of their organizations
(`pulls.readable_places`) and asks the hub for all of them at once (`GET /v1/me/pr-involvement`, `involvement.read`
without the commits of the pushes). The hub answers from its index of links and involvement rows - no scan over
tasks, no GitHub call - and names for each task its number, state, owner and the person behind the owner; the tool
opens and verifies every row, the title and the person's name on this computer (`involvement.read`).

The answer:

- `made_on_platform`: a platform session of a workgroup the user reads created the pull request (an involvement or
  link `created`, or `adopted`: it found the pull request open and took it over, CI-02). The tool sees only those
  workgroups: false never says that no session of a workgroup the user does not read made it, and the sentence says
  so ("in the workgroups you read");
- `creator`: then the task that did it - `{task_id, number, handle, title, state, org_id, wg_id, person, role,
  session_id, at}`, `person` the person behind the task's owner (`{user_id, name, you, verified, owner_id,
  owner_kind}`, null from an older hub), `session_id` the creating session;
- `others`: every other task that took part, newest first, with its roles and the sessions that had one;
- `github_author`: only when no session of a workgroup the user reads created it, the author GitHub names
  (`{login, error}`; the public `GET /repos/{owner}/{repo}/pulls/{number}` of `githubapp.API_URL` or
  `AGENT_PLATFORM_GITHUB_API_URL`, without a credential; `error` `not_found` - also a private repository -,
  `rate_limited` - GitHub's limit for requests without a credential, `429` or `403` with `x-ratelimit-remaining: 0` -,
  `response_invalid` or `unreachable`, with `login` null);
- `answer`: the same in one plain sentence;
- `unread`, `unverified`, `truncated` as `involvement.read` gives them.
"""

from __future__ import annotations

import argparse
from collections.abc import Mapping
from typing import Any

import httpx

from agent_platform import githubapp, involvement, pulls
from agent_platform.account import Account
from agent_platform.commands import Context, Tree

NONE_HERE = "No platform session in the workgroups you read made this pull request"
"""What the tool can say without a creator: it never sees the workgroups the user does not read."""
MADE = ("created", "adopted")
"""The roles of the session that made the pull request on the platform."""
TIMEOUT_S = 5.0
TRANSPORT: httpx.BaseTransport | None = None
"""The transport of the GitHub request (None: the network; tests set a double)."""


def github_author(environ: Mapping[str, str], repo: str, number: int) -> dict[str, Any]:
    """`{login, error}` of the pull request's author as GitHub names it publicly (module docstring)."""
    base = (environ.get(githubapp.API_ENV) or githubapp.API_URL).rstrip("/")
    try:
        with httpx.Client(
            base_url=base,
            timeout=TIMEOUT_S,
            follow_redirects=False,
            trust_env=False,
            headers=githubapp.HEADERS,
            transport=TRANSPORT,
        ) as http:
            response = http.get(f"/repos/{repo}/pulls/{number}")
    except httpx.HTTPError:
        return {"login": None, "error": "unreachable"}
    if response.status_code == 404:
        return {"login": None, "error": "not_found"}
    if response.status_code == 429 or (
        response.status_code == 403 and response.headers.get("x-ratelimit-remaining") == "0"
    ):
        return {"login": None, "error": "rate_limited"}
    try:
        body = response.json() if response.status_code == 200 else None
    except ValueError:
        body = None
    user = body.get("user") if isinstance(body, dict) else None
    login = user.get("login") if isinstance(user, dict) else None
    if not isinstance(login, str) or not login:
        return {"login": None, "error": "response_invalid"}
    return {"login": login, "error": None}


def _handle(number: object) -> str | None:
    return f"#{number}" if isinstance(number, int) else None


def _task(task: dict[str, Any]) -> dict[str, Any]:
    return {
        "task_id": task["task_id"],
        "number": task["number"],
        "handle": _handle(task["number"]),
        "title": task["title"],
        "state": task["state"],
        "org_id": task["org_id"],
        "wg_id": task["wg_id"],
        "person": task["person"],
    }


def _creation(entries: list[dict[str, Any]]) -> dict[str, Any] | None:
    """The first entry of a session that made the pull request (oldest first)."""
    return next((entry for entry in entries if entry["role"] in MADE and entry["session_id"] is not None), None)


def _who(person: dict[str, Any] | None) -> str:
    if person is None:
        return "an unknown person (the hub names none)"
    name = person["name"] or f"user {person['user_id']}"
    you = " (you)" if person["you"] else ""
    return f"{name}{you}" if person["verified"] else f"{name}{you}, as the hub names the owner"


def _named(task: dict[str, Any]) -> str:
    handle = task["handle"] or task["task_id"]
    title = f' "{task["title"]}"' if task["title"] else ""
    return f"task {handle}{title} ({task['state'] or 'state unknown'})"


def _made(creator: dict[str, Any]) -> str:
    verb = "made it" if creator["role"] == "created" else "took it over (adopted)"
    return f"{_who(creator['person'])} {verb} with {_named(creator)}, session {creator['session_id']}."


def _outside(github: dict[str, Any]) -> str:
    if github["login"] is not None:
        return f"{NONE_HERE}; GitHub names its author: {github['login']}."
    return f"{NONE_HERE}; its author on GitHub could not be read ({github['error']})."


def _also(others: list[dict[str, Any]]) -> str:
    if not others:
        return ""
    parts = [f"{_named(task)} of {_who(task['person'])}: {', '.join(task['roles'])}" for task in others]
    return " Also took part: " + "; ".join(parts) + "."


def pr_who(account: Account, ref: str, environ: Mapping[str, str]) -> dict[str, Any]:
    """Who made the pull request (module docstring)."""
    repo, number = pulls.parse_ref(ref)
    places = pulls.readable_places(account)
    found = involvement.read(account, places, (repo, number), ref, pulls.open_row, commits=False)
    tasks = {task["task_id"]: task for task in found["tasks"]}
    made = _creation(found["entries"])
    creator = None
    if made is not None:
        creator = {
            **_task(tasks[made["task_id"]]),
            "role": made["role"],
            "session_id": made["session_id"],
            "at": made["at"],
        }
    others = [
        {
            **_task(task),
            "roles": task["roles"],
            "sessions": [session["session_id"] for session in task["sessions"] if session["roles"]],
        }
        for task in found["tasks"]
        if creator is None or task["task_id"] != creator["task_id"]
    ]
    github: dict[str, Any] | None = None
    if creator is not None:
        text = _made(creator)
    else:
        github = github_author(environ, repo, number)
        text = _outside(github)
    return {
        "repo": repo,
        "number": number,
        "made_on_platform": creator is not None,
        "answer": text + _also(others),
        "creator": creator,
        "others": others,
        "github_author": github,
        "unread": found["unread"],
        "unverified": found["unverified"],
        "truncated": found["truncated"],
    }


def _run(account: Account, args: argparse.Namespace, context: Context) -> dict[str, Any]:
    return pr_who(account, args.pull, context.environ)


def register(tree: Tree) -> None:
    group = tree.group(
        "pr", "pull requests linked to tasks (the index is sealed; the state is the platform's or read by a device)"
    )
    sub = tree.command(
        group,
        "who",
        _run,
        "who made a pull request: the person, the task and the session that created it and who else took part, in"
        " every workgroup you read (one read; for a pull request made outside the platform its GitHub author)",
        example="agent-platform pr who https://github.com/<owner>/<name>/pull/<n>",
        words="wer hat gemacht erstellt autor urheber besitzer person aufgabe pullrequest who made author creator"
        " owner person task session opened",
        then="agent-platform pr show <owner>/<name>#<n>",
    )
    sub.add_argument("pull", help=pulls.PULL_HELP)
