"""The central repository overview in the agent tool (ADR-1035 section 8; twin of the web client's pages
`web/src/core/repos/` and `web/src/ui/screens/repos/`).

- `repo overview --org ORG`: every watched repository the user reads with its pull requests, in one read of the hub
  (`GET /v1/orgs/{org}/repo-overview?pulls=1`), opened with the user's workgroup keys. No GitHub token is needed: the
  central executor keeps the state, the hub counts it (KONZEPT E-58), the tool opens and prints it.
  `--repo <owner/name>` (repeatable) only those repositories; `--summary` one object per repository without its pull
  requests; `--fields a,b,...` only these fields of each pull request (`PULL_FIELDS`); `--class` (repeatable) only pull
  requests of these classes, `--author` only those of an author, `--no-task` only those without a living task (each
  filters what the hub sent, the figures stay the hub's); `--release` the release pull requests instead (head branch
  `develop` or `staging`, never counted); `--since <time>` what changed after that time instead
  (`GET ...?since=`: `opened`, `merged`, `closed`, `class` with `from` and `to`, `branch` for the CI of `develop`,
  `staging` or `main`), oldest first; the tool follows the hub's pages (`after`, at most `CHANGE_PAGES`) and says
  `more` when it stopped before the end.
- `repo watch list --org ORG`: the watched repositories with the time and error of their newest read.
- `repo watch add --org ORG [--wg WG] <owner/name>...` (org admins): each repository the organization does not list
  yet, sealed under the key of the workgroup (default: the organization's default workgroup, whose readers are every
  member; name another for a private repository) with an ID the tool makes (`POST /v1/orgs/{org}/repo-watches`).
- `repo watch remove --org ORG <owner/name>` (org admins): ends the entry; what was read for it stays.
- `repo ignore add|remove --org ORG <owner/name>#<n>...` (`<alias>#<n>` as well): the user's own list of ignored pull
  requests of the core repositories (ADR-1035 amendment 1 as ADR-1137 re-keys it; `POST /v1/orgs/{org}/pulls/ignores`,
  `.../ignores/{id}/remove`). The hub's reads of the core pull requests (`/v1/orgs/{org}/pulls...`) leave them out of
  the user's lists, counts and changes; `repo ignore list --org ORG` names them with their number, title and state
  (`GET /v1/orgs/{org}/pulls/ignores`). These read no switch: the routes of ADR-1137 have none.

The feature is the hub's switch (ADR-906 section 11, ADR-1035 section 9): every `overview` and `watch` command reads
`features.repo_overview` of `GET /v1/config` first, and while it is not true it ends as `hub_refused`, `reason`
`repo_overview_off`, before a route of the overview is asked (as `deviceretire` and `work`).

A row whose key the user does not hold is `locked` (its repository and pull requests are not named); a row whose name
does not open is `unverified` (named by nobody, its pull requests left out); a body that does not open is left out
and counted per repository (`unopened`). A pull request's task carries the link of its page `url`
(`agent_platform.weblinks`); the pull request's own `url` is its address at GitHub.
"""

from __future__ import annotations

import re
from datetime import UTC, datetime
from typing import Any

from agent_platform import weblinks
from agent_platform.account import Account, KeyRing, unverified
from agent_platform.attention import _org as member_org
from agent_platform.commands import Context, Tree
from agent_platform.errors import PlatformError
from agent_platform.hub import segment
from agent_runner.crypto import repos as crypto
from agent_runner.crypto.errors import CryptoError
from agent_runner.crypto.ids import is_uuid7, uuid7
from agent_runner.crypto.log.state import WG

PULL_FIELDS = (
    "number",
    "title",
    "author",
    "draft",
    "head",
    "base",
    "class",
    "mergeable",
    "ci",
    "review",
    "updated_at",
    "url",
    "task",
)
CLASSES = ("ready", "draft", "conflict", "red", "superseded", "waiting", "release")
CHANGE_PAGES = 20
"""Pages of changes one `--since` reads at most (1000 changes each)."""
FEATURE = "repo_overview"
CONFIG = "/v1/config"
SWITCHED_OFF = "repo_overview_off"
REPO_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]{0,38}/[A-Za-z0-9._-]{1,100}")
ALIAS_RE = re.compile(r"[a-z][a-z0-9_-]{0,31}")
NUMBER_RE = re.compile(r"[1-9][0-9]{0,9}")
"""A pull request of `repo ignore`: as the hub's routes take it (`agent_hub.pulls.routes`); a number beyond 2^31-1 the
hub refuses."""


def require(account: Account) -> None:
    """Ends with `hub_refused` / `repo_overview_off` unless `features.repo_overview` of the hub's signed
    `GET /v1/config` is true. Anything else - false, no `features` (a hub from before the switch), another value - is
    off; a failure of the request stays what it is (an unreachable hub is not a switched-off one)."""
    features = account.call("GET", CONFIG).get("features")
    if not (isinstance(features, dict) and features.get(FEATURE) is True):
        raise PlatformError("hub_refused", reason=SWITCHED_OFF)


def _since(text: str) -> str:
    """`--since` as the hub's time (`YYYY-MM-DDTHH:MM:SS.mmmZ`); any ISO time with a zone or `Z` is taken."""
    try:
        found = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        raise PlatformError("invalid_argument", argument="since") from None
    if found.tzinfo is None:
        raise PlatformError("invalid_argument", argument="since")
    found = found.astimezone(UTC)
    return found.strftime("%Y-%m-%dT%H:%M:%S.") + f"{found.microsecond // 1000:03d}Z"


def _keys(ring: KeyRing, wg: object, epoch: object) -> dict[str, bytes] | None:
    key = ring.get((WG, str(wg), epoch)) if isinstance(epoch, int) else None
    return None if key is None else crypto.keys(key)


def open_name(org: str, row: dict[str, Any], ring: KeyRing) -> tuple[str | None, bool]:
    """The repository of a watched entry's row and whether its sealed name failed to open (`unverified`); the name is
    None without a key of its epoch (`locked`) or when it does not open."""
    keys = _keys(ring, row.get("wg_id"), row.get("epoch"))
    if keys is None:
        return None, False
    try:
        name = crypto.open_watch(
            keys["watch"],
            org=org,
            wg=str(row.get("wg_id")),
            epoch=int(row["epoch"]),
            watch_id=str(row.get("id")),
            sealed=row.get("sealed"),
        )
    except (CryptoError, KeyError, TypeError, ValueError):
        return None, True
    return name, False


def open_body(watch: str, keys: dict[str, bytes] | None, item: dict[str, Any]) -> dict[str, Any] | None:
    """The body of a pull request's row, None when it does not open."""
    if keys is None:
        return None
    try:
        return crypto.open_pull(
            keys, watch_id=watch, epoch=int(item["epoch"]), pull_tag=str(item["tag"]), sealed=item["sealed"]
        )
    except (CryptoError, KeyError, TypeError, ValueError):
        return None


def pull_of(body: dict[str, Any], item: dict[str, Any]) -> dict[str, Any]:
    """One pull request as the tool prints it."""
    return {
        "number": body["number"],
        "title": body["title"],
        "author": body["author"],
        "draft": item.get("draft"),
        "head": body["head"],
        "base": body["base"],
        "class": item.get("class"),
        "mergeable": item.get("mergeable"),
        "ci": item.get("ci"),
        "review": item.get("review"),
        "updated_at": body["updated_at"],
        "url": f"https://github.com/{body['repo']}/pull/{body['number']}",
        "task": item.get("task"),
    }


def task_of(account: Account, org: str, task: object) -> object:
    """The pull request's task as the hub names it (`{id, number, state, living}`) with the link of its page `url`
    (`agent_platform.weblinks`; the pull request's own `url` is its address at GitHub); anything else as it came."""
    if not isinstance(task, dict) or not isinstance(task.get("id"), str):
        return task
    return {**task, "url": weblinks.task_url(account, org, task["id"])}


def _fields(text: str | None) -> tuple[str, ...]:
    if text is None:
        return PULL_FIELDS
    found = tuple(name.strip() for name in text.split(",") if name.strip())
    if not found or any(name not in PULL_FIELDS for name in found):
        raise PlatformError("invalid_argument", argument="fields", allowed=list(PULL_FIELDS))
    return found


def _keep(pull: dict[str, Any], args: Any) -> bool:
    if args.cls and pull["class"] not in args.cls:
        return False
    if args.author is not None and pull["author"].lower() != args.author.lower():
        return False
    task = pull.get("task")
    return not (args.no_task and isinstance(task, dict) and task.get("living") is True)


def _repo_line(org: str, row: dict[str, Any], ring: KeyRing) -> tuple[dict[str, Any], dict[str, bytes] | None]:
    name, bad = open_name(org, row, ring)
    keys = None if name is None else _keys(ring, row.get("wg_id"), row.get("epoch"))
    line = {
        "repo": name,
        "locked": name is None and not bad,
        "unverified": bad,
        "watch_id": row.get("id"),
        "read_at": row.get("read_at"),
        "read_error": row.get("read_error"),
        "private": row.get("private"),
        "blocked": row.get("blocked"),
        "branches": row.get("branches"),
        "counts": row.get("counts"),
    }
    return line, keys


def _wanted(names: list[str] | None) -> set[str] | None:
    return None if not names else {crypto.repo_name(name).lower() for name in _checked(names)}


def _checked(names: list[str]) -> list[str]:
    for name in names:
        try:
            crypto.repo_name(name)
        except CryptoError:
            raise PlatformError("invalid_argument", argument="repo", value=name) from None
    return names


def overview(account: Account, args: Any) -> dict[str, Any]:
    """`repo overview` (module docstring)."""
    require(account)
    org = member_org(account, args.org)
    if args.since is not None:
        return changes(account, org, _since(args.since), _wanted(args.repo))
    fields, wanted = _fields(args.fields), _wanted(args.repo)
    query = "" if args.summary else ("?pulls=1&release=1" if args.release else "?pulls=1")
    answer = account.call("GET", f"/v1/orgs/{segment(org)}/repo-overview{query}")
    repos, ring = answer.get("repos"), account.keys(org)
    if not isinstance(repos, list):
        raise unverified("response_invalid")
    lines = []
    for row in repos:
        if not isinstance(row, dict):
            raise unverified("response_invalid")
        line, keys = _repo_line(org, row, ring)
        if wanted is not None and (line["repo"] is None or line["repo"].lower() not in wanted):
            continue
        if not args.summary:
            pulls, unopened = [], 0
            for item in row.get("pulls") or []:
                body = open_body(str(row.get("id")), keys, item) if isinstance(item, dict) else None
                if body is None:
                    unopened += 1 if keys is not None else 0
                    continue
                pulled = {**pull_of(body, item), "task": task_of(account, org, item.get("task"))}
                if _keep(pulled, args):
                    pulls.append({name: pulled[name] for name in fields})
            line["pulls"], line["unopened"] = pulls, unopened
        lines.append(line)
    found: dict[str, Any] = {"repos": lines, "blocked": answer.get("blocked")}
    if wanted is None:
        found["totals"] = answer.get("totals")  # the hub's totals over every repository the user reads
    return found


def changes(account: Account, org: str, since: str, wanted: set[str] | None) -> dict[str, Any]:
    """`repo overview --since` (module docstring)."""
    listed = account.call("GET", f"/v1/orgs/{segment(org)}/repo-watches")
    ring = account.keys(org)
    rows = {str(row.get("id")): row for row in listed.get("watches") or [] if isinstance(row, dict)}
    names = {watch: open_name(org, row, ring)[0] for watch, row in rows.items()}
    items: list[Any] = []
    target, more = f"/v1/orgs/{segment(org)}/repo-overview?since={since}", False
    for _ in range(CHANGE_PAGES):
        answer = account.call("GET", target)
        page = answer.get("changes")
        if not isinstance(page, list) or not all(isinstance(item, dict) for item in page):
            raise unverified("response_invalid")
        items.extend(page)
        more = answer.get("more") is True and bool(page)
        if not more:
            break
        last = page[-1]
        target = f"/v1/orgs/{segment(org)}/repo-overview?since={last.get('at')}&after={last.get('id')}"
    found = []
    for item in items:
        watch = str(item.get("watch_id"))
        name = names.get(watch)
        if wanted is not None and (name is None or name.lower() not in wanted):
            continue
        line: dict[str, Any] = {
            "at": item.get("at"),
            "repo": name,
            "kind": item.get("kind"),
            "from": item.get("from"),
            "to": item.get("to"),
        }
        if "branch" in item:
            line["branch"] = item["branch"]
        else:
            row = rows.get(watch, {})
            body = open_body(watch, _keys(ring, row.get("wg_id"), item.get("epoch")), item)
            line.update(
                {"number": None, "title": None, "url": None}
                if body is None
                else {
                    "number": body["number"],
                    "title": body["title"],
                    "url": f"https://github.com/{body['repo']}/pull/{body['number']}",
                }
            )
        found.append(line)
    return {"since": since, "changes": found, "more": more}


def watch_list(account: Account, org: str) -> dict[str, Any]:
    """`repo watch list` (module docstring)."""
    require(account)
    org = member_org(account, org)
    answer = account.call("GET", f"/v1/orgs/{segment(org)}/repo-watches")
    ring = account.keys(org)
    found = []
    for row in answer.get("watches") or []:
        if not isinstance(row, dict):
            raise unverified("response_invalid")
        name, bad = open_name(org, row, ring)
        found.append(
            {
                "repo": name,
                "locked": name is None and not bad,
                "unverified": bad,
                "watch_id": row.get("id"),
                "wg_id": row.get("wg_id"),
                "added_at": row.get("added_at"),
                "read_at": row.get("read_at"),
                "read_error": row.get("read_error"),
            }
        )
    return {"watches": found, "max": answer.get("max")}


def watch_add(account: Account, org: str, wg: str | None, repos: list[str]) -> dict[str, Any]:
    """`repo watch add` (module docstring): every repository not listed yet, in the order given."""
    require(account)
    org = member_org(account, org)
    state = account.org_log(org).state
    target = wg or state.default_wg
    if not is_uuid7(target) or target not in state.workgroups:
        raise PlatformError("invalid_argument", argument="wg")
    epoch = state.epoch(WG, target)
    key = account.keys(org).get((WG, target, epoch))
    if key is None:
        raise PlatformError("hub_refused", reason="epoch_stale")
    listed = {str(item["repo"]).lower() for item in watch_list(account, org)["watches"] if item["repo"] is not None}
    added, kept = [], []
    for repo in _checked(repos):
        if repo.lower() in listed:
            kept.append(repo)
            continue
        watch = uuid7()
        sealed = crypto.seal_watch(
            crypto.keys(key)["watch"], org=org, wg=target, epoch=epoch, watch_id=watch, repo=repo
        )
        account.call(
            "POST",
            f"/v1/orgs/{segment(org)}/repo-watches",
            {"id": watch, "wg_id": target, "epoch": epoch, "sealed": sealed},
        )
        listed.add(repo.lower())
        added.append({"repo": repo, "watch_id": watch})
    return {"added": added, "listed_already": kept}


def watch_remove(account: Account, org: str, repo: str) -> dict[str, Any]:
    """`repo watch remove` (module docstring)."""
    require(account)
    org = member_org(account, org)
    name = _checked([repo])[0].lower()
    found = [item for item in watch_list(account, org)["watches"] if (item["repo"] or "").lower() == name]
    if not found:
        raise PlatformError("not_found", repo=repo)
    for item in found:
        account.call("POST", f"/v1/orgs/{segment(org)}/repo-watches/{segment(str(item['watch_id']))}/remove", {})
    return {"repo": repo, "removed": [item["watch_id"] for item in found]}


def _pull_ref(text: str) -> tuple[str, int]:
    """`<owner/name>#<n>` or `<alias>#<n>` as the repository and the number, else `invalid_argument` naming it."""
    repo, _sep, number = text.partition("#")
    if not (REPO_RE.fullmatch(repo) or ALIAS_RE.fullmatch(repo)) or not NUMBER_RE.fullmatch(number):
        raise PlatformError("invalid_argument", argument="pull", value=text)
    return repo, int(number)


def _ignore_rows(account: Account, org: str) -> list[dict[str, Any]]:
    answer = account.call("GET", f"/v1/orgs/{segment(org)}/pulls/ignores")
    rows = answer.get("ignores")
    if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
        raise unverified("response_invalid")
    return rows


def _named(row: dict[str, Any], repo: str, number: int) -> bool:
    return row.get("number") == number and repo.lower() in (str(row.get("repo")), str(row.get("alias")))


def ignore_list(account: Account, org: str) -> dict[str, Any]:
    """`repo ignore list` (module docstring)."""
    org = member_org(account, org)
    found = [
        {
            **{name: row.get(name) for name in ("id", "repo", "alias", "number", "title", "state", "created_at")},
            "url": f"https://github.com/{row.get('repo')}/pull/{row.get('number')}",
        }
        for row in _ignore_rows(account, org)
    ]
    return {"ignores": found}


def ignore_add(account: Account, org: str, refs: list[str]) -> dict[str, Any]:
    """`repo ignore add` (module docstring): every pull request in the order given; one the user ignores already is
    named under `ignored_already`."""
    org = member_org(account, org)
    wanted = [(ref, *_pull_ref(ref)) for ref in refs]
    added: list[dict[str, Any]] = []
    kept: list[dict[str, Any]] = []
    for ref, repo, number in wanted:
        answer = account.call("POST", f"/v1/orgs/{segment(org)}/pulls/ignores", {"repo": repo, "number": number})
        (added if answer.get("added") is True else kept).append({"pull": ref, "id": answer.get("id")})
    return {"added": added, "ignored_already": kept}


def ignore_remove(account: Account, org: str, refs: list[str]) -> dict[str, Any]:
    """`repo ignore remove` (module docstring): ends the user's row of every pull request given; `not_found` for one
    the user does not ignore (nothing is ended then)."""
    org = member_org(account, org)
    wanted = [(ref, *_pull_ref(ref)) for ref in refs]
    rows = _ignore_rows(account, org)
    targets = []
    for ref, repo, number in wanted:
        found = next((row for row in rows if _named(row, repo, number)), None)
        if found is None:
            raise PlatformError("not_found", pull=ref)
        targets.append((ref, str(found.get("id"))))
    for _ref, row in targets:
        account.call("POST", f"/v1/orgs/{segment(org)}/pulls/ignores/{segment(row)}/remove", {})
    return {"removed": [{"pull": ref, "id": row} for ref, row in targets]}


def _overview(account: Account, args: Any, context: Context) -> dict[str, Any]:
    return overview(account, args)


def register(tree: Tree) -> None:
    group = tree.group("repo", "the watched repositories of an organization (the central repository overview)")
    sub = tree.command(
        group,
        "overview",
        _overview,
        "every watched repository with its open pull requests, counts and CI of develop, staging and main, in one call",
        example="agent-platform repo overview --org <org_id> [--summary] [--repo <owner/name>] [--since <time>]",
        words="repositories repos pull requests prs übersicht offene konflikte ci rot overview watched orchestrator",
        then="agent-platform repo watch list --org <org_id>",
    )
    sub.add_argument("--org", required=True)
    sub.add_argument("--repo", action="append", help="only this repository (repeatable)")
    sub.add_argument("--summary", action="store_true", help="one object per repository, no pull requests")
    sub.add_argument("--fields", help=f"fields of each pull request, comma separated: {','.join(PULL_FIELDS)}")
    sub.add_argument("--class", dest="cls", action="append", choices=CLASSES, help="only this class (repeatable)")
    sub.add_argument("--author", help="only pull requests of this author")
    sub.add_argument("--no-task", action="store_true", help="only pull requests without a living task")
    sub.add_argument("--release", action="store_true", help="the release pull requests (head develop or staging)")
    sub.add_argument("--since", help="what changed after this time (ISO 8601 with a zone)")
    watch = tree.group("watch", "the watched list of the repository overview", parent=group)
    sub = tree.command(
        watch,
        "list",
        lambda account, args, context: watch_list(account, args.org),
        "the watched repositories with the time and error of their newest read",
        example="agent-platform repo watch list --org <org_id>",
        words="watched list liste beobachtet repositories",
        then="agent-platform repo overview --org <org_id>",
    )
    sub.add_argument("--org", required=True)
    sub = tree.command(
        watch,
        "add",
        lambda account, args, context: watch_add(account, args.org, args.wg, args.repos),
        "add repositories to the watched list (org admins); the name is sealed under the workgroup's key",
        writes=True,
        example="agent-platform repo watch add --org <org_id> [--wg <wg_id>] <owner/name>...",
        words="hinzufügen beobachten add watch repository",
        then="agent-platform repo overview --org <org_id> --summary",
    )
    sub.add_argument("--org", required=True)
    sub.add_argument("--wg", help="the workgroup whose readers see it (default: the default workgroup)")
    sub.add_argument("repos", nargs="+")
    sub = tree.command(
        watch,
        "remove",
        lambda account, args, context: watch_remove(account, args.org, args.repo),
        "remove a repository from the watched list (org admins); what was read for it stays",
        writes=True,
        example="agent-platform repo watch remove --org <org_id> <owner/name>",
        words="entfernen nicht mehr beobachten remove unwatch",
        then="agent-platform repo watch list --org <org_id>",
    )
    sub.add_argument("--org", required=True)
    sub.add_argument("repo")
    ignored = tree.group("ignore", "the core pull requests you leave out of your own reads", parent=group)
    sub = tree.command(
        ignored,
        "list",
        lambda account, args, context: ignore_list(account, args.org),
        "the core pull requests you ignore, with repository, number, title and state",
        example="agent-platform repo ignore list --org <org_id>",
        words="ignorieren ignoriert ausgeblendet ignore ignored hidden pull requests",
        then="agent-platform repo ignore remove --org <org_id> <owner/name>#<number>",
    )
    sub.add_argument("--org", required=True)
    sub = tree.command(
        ignored,
        "add",
        lambda account, args, context: ignore_add(account, args.org, args.pulls),
        "leave core pull requests out of your own lists, counts and changes (only yours)",
        writes=True,
        example="agent-platform repo ignore add --org <org_id> <owner/name>#<number>...",
        words="ignorieren ausblenden ignore hide pull request",
        then="agent-platform repo ignore list --org <org_id>",
    )
    sub.add_argument("--org", required=True)
    sub.add_argument("pulls", nargs="+", metavar="owner/name#number")
    sub = tree.command(
        ignored,
        "remove",
        lambda account, args, context: ignore_remove(account, args.org, args.pulls),
        "show ignored core pull requests in your own reads again",
        writes=True,
        example="agent-platform repo ignore remove --org <org_id> <owner/name>#<number>...",
        words="nicht mehr ignorieren einblenden unignore show again",
        then="agent-platform repo ignore list --org <org_id>",
    )
    sub.add_argument("--org", required=True)
    sub.add_argument("pulls", nargs="+", metavar="owner/name#number")
