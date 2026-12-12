"""Probe of a GitHub App as company identity (ADR-681 section 8): what only the real GitHub can show.

The package itself never uses a real App; an admin runs `scripts/probes/probe_github_app.py` once after the merge with
a test App installed on a test repository. With the App's JWT (`agent_runner.github.app.app_jwt`, the runner's own
code) the probe reads the App (`GET /app`) and the installation of the repository (`GET /repos/{r}/installation`) and
mints an installation token narrowed to that repository with `contents`, `pull_requests` write and `metadata` read
(question 6 mints two more of that repository). With that token it answers:

1. `user`: is `GET /user` refused (an installation token has no user; expected `403`)?
2. `other_repository`: is a repository of the installation's account the token is not narrowed to refused (expected
   `403` or `404`)?
3. `signed`: a commit through `POST /repos/{r}/git/commits` **without** author, committer and signature and with a
   `Co-authored-by` trailer of a person - is it `verified` with reason `valid`, attributed to `<slug>[bot]` as author
   and committer, and does the message keep the trailer (`GET /repos/{r}/commits/{sha}`)?
4. `with_author`: the same commit with a custom author - is it `unsigned`?
5. `pull_request`: a branch at the signed commit and a pull request from it - is the pull request's `user` the bot
   (`<slug>[bot]`, type `Bot`)? The pull request is closed again right away; the branch stays (its name is reported
   for removal by hand).
6. `pull_request.issue_writes`: before it is closed, a comment on the pull request (`POST /issues/{n}/comments`) and
   an update of its issue (`PATCH /issues/{n}`, empty labels) with a token of `issues` write alone and with one of
   `pull_requests` write alone - does GitHub refuse the first (expected `403`) and accept the second (`201`, `200`),
   which is why `github.comment` asks both, and why `github.update_issue`, which closes or reopens a pull request's
   number with `state` alone, asks both as well (ADR-681 section 2)?

The commits of 3 and 4 are created without a ref. The key is read from a file and used only to sign the JWT; neither the
key, the JWT nor the token is ever printed. The result is one JSON object.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from agent_runner.github.app import app_jwt

from .github_identity import Account, Send, http_sender

Sender = Callable[[str], Send]
"""`sender(credential)` -> a `Send` with that credential (the JWT or the installation token)."""

PERMISSIONS = {"contents": "write", "pull_requests": "write", "metadata": "read"}


@dataclass
class AppReport:
    app: dict[str, Any] = field(default_factory=dict)
    installation: int | None = None
    results: dict[str, Any] = field(default_factory=dict)

    def json(self) -> dict[str, Any]:
        return {"app": self.app, "installation": self.installation, "results": self.results}


def _ok(status: int, payload: Any, what: str) -> dict[str, Any]:
    if status // 100 != 2 or not isinstance(payload, dict):
        raise RuntimeError(f"{what}: HTTP {status}")
    return payload


def _verification(payload: dict[str, Any]) -> dict[str, Any]:
    found = payload.get("verification")
    found = found if isinstance(found, dict) else {}
    return {"verified": found.get("verified"), "reason": found.get("reason")}


def _login(payload: dict[str, Any], key: str) -> Any:
    account = payload.get(key)
    return account.get("login") if isinstance(account, dict) else None


def senders(api: str) -> Sender:
    """`Send`s for the GitHub REST API at `api` (`probelib.github_identity.http_sender`)."""
    return lambda credential: http_sender(api, credential)


def run(
    sender: Sender,
    repo: str,
    *,
    app_id: int,
    key_pem: bytes,
    other_repo: str,
    co_author: Account,
    client_id: str | None = None,
    now: Callable[[], float] = time.time,
) -> AppReport:
    """The questions of the module docstring for the App `app_id` and its installation on `repo`."""
    report = AppReport()
    stamp = int(now())
    jwt = sender(app_jwt(client_id if client_id is not None else str(app_id), key_pem, now()))
    found = _ok(*jwt("GET", "/app", None)[:2], "GET /app")
    owner = found.get("owner")
    slug = str(found.get("slug"))
    report.app = {
        "id": found.get("id"),
        "slug": slug,
        "owner": _login(found, "owner"),
        "owner_type": owner.get("type") if isinstance(owner, dict) else None,
    }
    installation = _ok(*jwt("GET", f"/repos/{repo}/installation", None)[:2], f"GET /repos/{repo}/installation")
    number = int(installation["id"])
    report.installation = number

    def mint(permissions: dict[str, str]) -> Send:
        narrowed = {"repositories": [repo.split("/", 1)[1]], "permissions": permissions}
        minted = _ok(*jwt("POST", f"/app/installations/{number}/access_tokens", narrowed)[:2], "POST access_tokens")
        return sender(str(minted["token"]))

    send = mint(PERMISSIONS)
    bot = f"{slug}[bot]"

    report.results["user"] = {"status": send("GET", "/user", None)[0]}
    report.results["other_repository"] = {"status": send("GET", f"/repos/{other_repo}", None)[0]}

    meta = _ok(*send("GET", f"/repos/{repo}", None)[:2], f"GET /repos/{repo}")
    branch = str(meta["default_branch"])
    head = str(_ok(*send("GET", f"/repos/{repo}/git/ref/heads/{branch}", None)[:2], "GET ref")["object"]["sha"])
    tree = str(_ok(*send("GET", f"/repos/{repo}/git/commits/{head}", None)[:2], "GET commit")["tree"]["sha"])

    message = f"Probe {stamp}: an App's commit signed by GitHub.\n\n{co_author.trailer()}\n"
    plain = _ok(
        *send("POST", f"/repos/{repo}/git/commits", {"message": message, "tree": tree, "parents": [head]})[:2],
        "POST commit (signed)",
    )
    signed: dict[str, Any] = {"sha": plain["sha"], **_verification(plain)}
    status, rest, _ = send("GET", f"/repos/{repo}/commits/{plain['sha']}", None)
    if status == 200 and isinstance(rest, dict):
        commit = rest.get("commit")
        kept = isinstance(commit, dict) and co_author.trailer() in str(commit.get("message", ""))
        signed.update(author=_login(rest, "author"), committer=_login(rest, "committer"), trailer_kept=kept)
        signed["bot"] = signed["author"] == bot and signed["committer"] == bot
    else:
        signed["status"] = status
    report.results["signed"] = signed

    custom: dict[str, Any] = {"message": f"Probe {stamp}: with an author.", "tree": tree, "parents": [head]}
    custom["author"] = co_author.person(stamp).api()
    authored = _ok(*send("POST", f"/repos/{repo}/git/commits", custom)[:2], "POST commit (with author)")
    report.results["with_author"] = {"sha": authored["sha"], **_verification(authored)}

    pull = _pull(send, repo, branch=branch, sha=str(plain["sha"]), stamp=stamp, bot=bot, mint=mint)
    report.results["pull_request"] = pull
    return report


def _issue_writes(mint: Callable[[dict[str, str]], Send], repo: str, number: object) -> dict[str, Any]:
    """Question 6: a comment and an issue update on the pull request's number, once with a token of `issues` write
    alone and once with `pull_requests` write alone (both with `metadata` read)."""
    found: dict[str, Any] = {}
    for name in ("issues", "pull_requests"):
        send = mint({name: "write", "metadata": "read"})
        comment = send("POST", f"/repos/{repo}/issues/{number}/comments", {"body": "Probe comment of the App."})[0]
        update = send("PATCH", f"/repos/{repo}/issues/{number}", {"labels": []})[0]
        found[f"{name}_only"] = {"comment": comment, "update": update}
    return found


def _pull(
    send: Send,
    repo: str,
    *,
    branch: str,
    sha: str,
    stamp: int,
    bot: str,
    mint: Callable[[dict[str, str]], Send],
) -> dict[str, Any]:
    name = f"probe-app-{stamp}"
    status, _, _ = send("POST", f"/repos/{repo}/git/refs", {"ref": f"refs/heads/{name}", "sha": sha})
    if status != 201:
        return {"skipped": f"POST git/refs: HTTP {status}"}
    body = {"title": f"Probe {stamp}", "head": name, "base": branch, "body": "Opened by the App probe."}
    status, pull, _ = send("POST", f"/repos/{repo}/pulls", body)
    result: dict[str, Any] = {"branch": name, "status": status}
    if status == 201 and isinstance(pull, dict):
        user = pull.get("user")
        result.update(
            number=pull.get("number"),
            user=_login(pull, "user"),
            type=user.get("type") if isinstance(user, dict) else None,
            bot=_login(pull, "user") == bot,
        )
        result["issue_writes"] = _issue_writes(mint, repo, pull.get("number"))
        closed, _, _ = send("PATCH", f"/repos/{repo}/pulls/{pull.get('number')}", {"state": "closed"})
        result["closed"] = closed == 200
    return result
