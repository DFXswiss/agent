"""The central repository overview in the agent tool (ADR-1035 section 8 as ADR-1137 sections 7 and 9 replace its
read; twin of the web client's pages `web/src/core/repos/` and `web/src/ui/screens/repos/`).

- `repo overview --org ORG`: every core repository of the organization with its open pull requests, as the hub keeps
  them in the clear (ADR-1137): `GET /v1/orgs/{org}/pulls/summary?evidence=all` (per repository the counts, its listed
  branches, `blocked` - a red `develop` or `staging` -, its newest read and the reader's state `ok`, `throttled` with
  `reset_at` or `not_configured`). A branch's state is the hub's verdict `light`: `state`, `since` and in `red` the
  causes with every check, row, the first red commit and the pull requests in question (ADR-4679); while `light` is
  null its `ci`, the last CI of its newest commit, stands for it. Then
  `GET /v1/orgs/{org}/pulls` (every page after `next`, at most `PULL_PAGES`; `more` when it stopped before the
  end). No GitHub token and no key is needed: the hub counts (KONZEPT E-58), the tool prints.
  `merge_ready` and the class `merge_ready` hold only while the hub's own merge decision lets the pull request merge;
  `merge_hold` names the condition that holds one whose reviews, checks and merge state are clean (`kind` and what was
  `found`, the words of the merge conditions), null for every other (ADR-1869 section 7).
  `--repo <owner/name>` or `--repo <alias>` (repeatable) only those repositories; `--summary` one object per repository
  without its pull requests; `--fields a,b,...` only these fields of each pull request (`PULL_FIELDS`); `--class`
  (repeatable) only pull requests of these classes, `--author` only those of an author (without case), `--no-task`
  only those without a task (the hub filters where its route takes the filter: one repository, one class, `task=none`;
  the figures stay the hub's); `--release` the release pull requests instead (head branch `develop` or `staging`, never
  counted); `--since <time>` what changed after that time instead (`GET /v1/orgs/{org}/pulls/changes?since=`, then the
  pages after `next`, at most `CHANGE_PAGES`): `opened`, `merged`, `closed`, `class` with `from` and `to` and the other
  kinds of the hub's feed, oldest first, `more` when it stopped before the end.
- `repo watch list|add|remove --org ORG` (ADR-1035's watched list, retired by ADR-1137 section 9 and kept only while the
  hub still answers its routes): the watched repositories, each sealed under the key of a workgroup; every `watch`
  command reads `features.repo_overview` of `GET /v1/config` first, and while it is not true it ends as `hub_refused`,
  `reason` `repo_overview_off`, before a route of the list is asked.
- `repo ignore add|remove --org ORG <owner/name>#<n>...` (`<alias>#<n>` as well): the user's own list of ignored pull
  requests of the core repositories (ADR-1035 amendment 1 as ADR-1137 re-keys it; `POST /v1/orgs/{org}/pulls/ignores`,
  `.../ignores/{id}/remove`). The hub's reads of the core pull requests (`/v1/orgs/{org}/pulls...`) leave them out of
  the user's lists, counts and changes; `repo ignore list --org ORG` names them with their number, title and state
  (`GET /v1/orgs/{org}/pulls/ignores`). These read no switch: the routes of ADR-1137 have none.
- `repo merge-rule list|set --org ORG` (ADR-1153, amendment of 2026-12-26): when the hub merges a finished pull request,
  the organization's setting per repository and base (`GET` and `PUT /v1/orgs/{org}/merge-rules`). `list` names the
  stored rules and the repositories a rule may name; without a rule the hub merges after both reviews. `set` writes one
  rule (org admins, never a session): `--merge-after review1` (Review 2 follows the merge) or `both`, and with `review1`
  `--pulls` `all` or `admins`; the hub's next decision follows it. For `--base main` the value is `release_gate`: a
  release waits for the status `release gate` of its head, from the next build of its facts on; `both` takes that back.
  `--repair-ignores on` lets the hub merge a pull request that ignores a test run only when its entry names the repair
  or the overrun (ADR-3374), never for `main`. `--verified-rows on` holds every head of the repository, whatever its
  base, until its light checks gave their own verdict on its heavy test rows (ADR-3478), never set on `main`.
  `--database-notice on` has the hub judge the database change notice of a pull request into that base itself
  (ADR-3826, amendment of 2026-12-28), never for `main`. `--merge-result on` has the light checks run on the merge
  result before the hub merges one of its own requests into that base (ADR-1660 section 4), never for `main` and only
  for a repository whose light checks the hub starts. Without its option each value stays.
- `repo release-branches show|set --org ORG` (ADR-3800, amendment of 2026-12-29): the organization's release branches,
  whose workflow runs a session never re-runs outside the pull requests of its own task (`GET` and `PUT
  /v1/orgs/{org}/release-branches`). `show` names them in lower case; `branches` null says that the organization has no
  setting, and every branch counts as one. `set` writes the whole list (org admins, never a session): each `--branch`
  one name, at most 10, or `--none` for an empty list; a branch whose name holds a word of the hard deny (deploy,
  release, prd, prod, publish) stays one with every list.
- `repo merge-owner list|set --org ORG` (ADR-695, addendum of 2026-12-28): whose finished pull requests the hub merges
  at once (`GET` and `PUT /v1/orgs/{org}/merge-owners`): for such a person neither a protected path, nor the class,
  nor the author's role holds the merge; every other condition stays. `list` names the persons and whether each counts
  now (an active admin); `set --person ID --merges on|off` names one or ends it (org admins, never a session).
- `repo repair-owner set --org ORG --repo REPO --wg WG|--none` (ADR-4983): the caller owns the tasks the hub creates to
  repair a red branch of the repository, in this workgroup, or takes that back (`PUT /v1/orgs/{org}/repair-owner`; org
  admins, never a session). `repo overview` shows it as `repair_owner`, and the repair of each cause as `repair`, whose
  task carries the link of its page `url`.

A pull request's task carries the link of its page `url` (`agent_platform.weblinks`); the pull request's own `url` is
its address at GitHub; a hub that joins no task names none.
"""

from __future__ import annotations

import re
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urlencode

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
    "merge_ready",
    "merge_hold",
    "ignored",
    "updated_at",
    "url",
    "task",
)
CLASSES = ("release", "superseded", "draft", "conflict", "red", "merge_ready", "waiting")
"""The classes of a core pull request in the hub's order (ADR-1137 section 5)."""
PULL_PAGES = 20
"""Pages of pull requests one `repo overview` reads at most (1000 pull requests each)."""
CHANGE_PAGES = 20
"""Pages of changes one `--since` reads at most (1000 changes each)."""
REVIEWS = {"APPROVED": "approved", "CHANGES_REQUESTED": "changes_requested", "REVIEW_REQUIRED": "review_required"}
"""GitHub's review decision as the tool names it; none is `none`."""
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
    `GET /v1/config` is true (only `repo watch`: the routes of ADR-1137 have no switch). Anything else - false, no
    `features` (a hub from before the switch), another value - is off; a failure of the request stays what it is (an
    unreachable hub is not a switched-off one)."""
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
    """The repository of a watched entry's row (`repo watch`) and whether its sealed name failed to open
    (`unverified`); the name is None without a key of its epoch (`locked`) or when it does not open."""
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


def _text(item: dict[str, Any], *names: str) -> bool:
    return all(isinstance(item.get(name), str) for name in names)


def pull_of(item: object) -> dict[str, Any]:
    """One pull request of `GET /v1/orgs/{org}/pulls` as the tool prints it; anything outside the form is refused."""
    if (
        not isinstance(item, dict)
        or not _text(item, "repo", "title", "author", "head", "base", "updated_at")
        or not isinstance(item.get("number"), int)
    ):
        raise unverified("response_invalid")
    return {
        "number": item["number"],
        "title": item["title"],
        "author": item["author"],
        "draft": item.get("draft"),
        "head": item["head"],
        "base": item["base"],
        "class": item.get("class"),
        "mergeable": item.get("mergeable"),
        "ci": item.get("ci"),
        "review": REVIEWS.get(str(item.get("review_decision")), "none"),
        "merge_ready": item.get("merge_ready"),
        "merge_hold": item.get("merge_hold"),
        "ignored": item.get("ignored"),
        "updated_at": item["updated_at"],
        "url": f"https://github.com/{item['repo']}/pull/{item['number']}",
        "task": item.get("task"),
        "repo": item["repo"],
        "alias": item.get("alias"),
    }


def task_of(account: Account, org: str, task: object) -> object:
    """The pull request's task as the hub names it (`{id, number, state, living, ...}`) with the link of its page `url`
    (`agent_platform.weblinks`; the pull request's own `url` is its address at GitHub); anything else as it came (a hub
    that joins no task answers none)."""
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


def _names(item: dict[str, Any]) -> set[str]:
    """The full name and the alias of a row of the hub, lower case; a missing or null value names nothing (a repository
    without an alias must never match the text `none`, nor another repository without one)."""
    return {value.lower() for value in (item.get("repo"), item.get("alias")) if isinstance(value, str)}


def _listed(item: dict[str, Any], wanted: set[str] | None) -> bool:
    """Whether a row of the hub (a repository, a pull request or a change) is one of `--repo` (full name or alias)."""
    if wanted is None:
        return True
    return bool(_names(item) & wanted)


def _wanted(names: list[str] | None) -> set[str] | None:
    if not names:
        return None
    for name in names:
        if not (REPO_RE.fullmatch(name) or ALIAS_RE.fullmatch(name)):
            raise PlatformError("invalid_argument", argument="repo", value=name)
    return {name.lower() for name in names}


def _checked(names: list[str]) -> list[str]:
    for name in names:
        try:
            crypto.repo_name(name)
        except CryptoError:
            raise PlatformError("invalid_argument", argument="repo", value=name) from None
    return names


def _repo_line(account: Account, org: str, row: dict[str, Any]) -> dict[str, Any]:
    line = {
        name: row.get(name)
        for name in (
            "repo",
            "alias",
            "read_at",
            "read_error",
            "reader",
            "private",
            "blocked",
            "branches",
            "counts",
            "ignored",
            "repair_owner",
        )
    }
    for branch in line["branches"] or []:
        red = ((branch if isinstance(branch, dict) else {}).get("light") or {}).get("red") or {}
        for cause in red.get("causes") or []:
            repair = cause.get("repair")
            if isinstance(repair, dict):  # the task of the repair with the link of its page (ADR-4983)
                repair["task"] = task_of(account, org, repair.get("task"))
    return line


def _pulls(account: Account, org: str, args: Any, names: list[str] | None) -> tuple[list[dict[str, Any]], bool]:
    """The pull requests `repo overview` lists, every page of the hub up to `PULL_PAGES`, filtered by the hub where its
    route takes the filter (one `--repo`, one `--class`, `--no-task`, `--release`); whether it stopped before the end.
    `--author` is filtered here, without case as GitHub's logins are, because the hub compares it exactly. Several
    classes with `release` among them read the release pull requests in a second pass (`release=1`): without one
    `class` the hub leaves them out."""
    query: dict[str, str] = {}
    if names is not None and len(names) == 1:
        query["repo"] = names[0]
    if args.cls and len(args.cls) == 1:
        query["class"] = args.cls[0]
    if args.no_task:
        query["task"] = "none"
    if args.release:
        query["release"] = "1"
    found, more = _pages(account, org, query)
    if args.cls and len(args.cls) > 1 and "release" in args.cls and not args.release:
        releases, further = _pages(account, org, {**query, "release": "1"})
        found, more = found + releases, more or further
    if args.author is not None:
        author = args.author.lower()
        found = [item for item in found if isinstance(item.get("author"), str) and item["author"].lower() == author]
    return found, more


def _pages(account: Account, org: str, query: dict[str, str]) -> tuple[list[dict[str, Any]], bool]:
    """Every page of `GET /v1/orgs/{org}/pulls` with `query` up to `PULL_PAGES`; whether it stopped before the end."""
    found: list[dict[str, Any]] = []
    after: str | None = None
    for _ in range(PULL_PAGES):
        page = {**query, **({} if after is None else {"after": after})}
        answer = account.call("GET", f"/v1/orgs/{segment(org)}/pulls?{urlencode(page)}")
        items = answer.get("pulls")
        if not isinstance(items, list):
            raise unverified("response_invalid")
        found.extend(pull_of(item) for item in items)
        following = answer.get("next")
        if answer.get("more") is not True or not isinstance(following, str):
            return found, False
        after = following
    return found, True


def overview(account: Account, args: Any) -> dict[str, Any]:
    """`repo overview` (module docstring)."""
    org = member_org(account, args.org)
    wanted = _wanted(args.repo)
    if args.since is not None:
        return changes(account, org, _since(args.since), wanted)
    fields = _fields(args.fields)
    answer = account.call("GET", f"/v1/orgs/{segment(org)}/pulls/summary?evidence=all")
    rows = answer.get("repos")
    if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
        raise unverified("response_invalid")
    lines = [_repo_line(account, org, row) for row in rows if _listed(row, wanted)]
    found: dict[str, Any] = {"repos": lines, "blocked": answer.get("blocked"), "ignored": answer.get("ignored")}
    if wanted is None:
        found["totals"] = answer.get("totals")  # the hub's totals over every core repository
    if args.summary:
        return found
    pulls, more = _pulls(account, org, args, args.repo)
    for line in lines:
        mine = [item for item in pulls if _listed(item, _names(line))]
        kept = [{**item, "task": task_of(account, org, item["task"])} for item in mine]
        line["pulls"] = [
            {name: item[name] for name in fields} for item in kept if not args.cls or item["class"] in args.cls
        ]
    found["more"] = more
    return found


def changes(account: Account, org: str, since: str, wanted: set[str] | None) -> dict[str, Any]:
    """`repo overview --since` (module docstring): `GET /v1/orgs/{org}/pulls/changes`, then the pages after `next`."""
    items: list[dict[str, Any]] = []
    target, more = f"/v1/orgs/{segment(org)}/pulls/changes?{urlencode({'since': since})}", False
    for _ in range(CHANGE_PAGES):
        answer = account.call("GET", target)
        page = answer.get("changes")
        if not isinstance(page, list) or not all(isinstance(item, dict) for item in page):
            raise unverified("response_invalid")
        items.extend(page)
        following = answer.get("next")
        more = answer.get("more") is True and isinstance(following, str)
        if not more:
            break
        target = f"/v1/orgs/{segment(org)}/pulls/changes?{urlencode({'after': following})}"
    found = [
        {
            "at": item.get("at"),
            "repo": item.get("repo"),
            "alias": item.get("alias"),
            "number": item.get("number"),
            "kind": item.get("kind"),
            "from": item.get("from"),
            "to": item.get("to"),
            "cause": item.get("cause"),
            "url": None
            if item.get("repo") is None
            else f"https://github.com/{item.get('repo')}/pull/{item.get('number')}",
        }
        for item in items
        if _listed(item, wanted)
    ]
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
    return row.get("number") == number and repo.lower() in _names(row)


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


def _rules_of(answer: dict[str, Any]) -> dict[str, Any]:
    rules, repos = answer.get("rules"), answer.get("repos")
    if not isinstance(rules, list) or not all(isinstance(rule, dict) for rule in rules) or not isinstance(repos, list):
        raise unverified("response_invalid")
    return {"rules": rules, "repos": repos}


def merge_rules(account: Account, org: str) -> dict[str, Any]:
    """`repo merge-rule list` (module docstring)."""
    org = member_org(account, org)
    return _rules_of(account.call("GET", f"/v1/orgs/{segment(org)}/merge-rules"))


def merge_rule_set(account: Account, args: Any) -> dict[str, Any]:
    """`repo merge-rule set` (module docstring); the hub checks the repository, the base and the right."""
    org = member_org(account, args.org)
    rule = {"repo": args.repo, "base": args.base, "merge_after": args.merge_after, "pulls": args.pulls}
    if args.repair_ignores is not None:
        rule["repair_ignores"] = args.repair_ignores == "on"
    if args.verified_rows is not None:
        rule["verified_rows"] = args.verified_rows == "on"
    if args.database_notice is not None:
        rule["database_notice"] = args.database_notice == "on"
    if args.merge_result is not None:
        rule["merge_result"] = args.merge_result == "on"
    return _rules_of(account.call("PUT", f"/v1/orgs/{segment(org)}/merge-rules", rule))


def _releases_of(answer: dict[str, Any]) -> dict[str, Any]:
    names, by, at = (answer.get(field, 0) for field in ("branches", "set_by", "set_at"))
    listed = isinstance(names, list) and all(isinstance(name, str) for name in names) and isinstance(at, str)
    if not (listed or (names is None and at is None)) or not (by is None or isinstance(by, str)):
        raise unverified("response_invalid")
    return {"branches": names, "set_by": by, "set_at": at}


def release_branches(account: Account, org: str) -> dict[str, Any]:
    """`repo release-branches show` (module docstring)."""
    org = member_org(account, org)
    return _releases_of(account.call("GET", f"/v1/orgs/{segment(org)}/release-branches"))


def release_branches_set(account: Account, args: Any) -> dict[str, Any]:
    """`repo release-branches set` (module docstring); the hub checks the names and the right."""
    if bool(args.branch) == args.none:  # neither, or both: an empty list is only ever said
        raise PlatformError("invalid_argument", argument="branch")
    org = member_org(account, args.org)
    body = {"branches": args.branch or []}
    return _releases_of(account.call("PUT", f"/v1/orgs/{segment(org)}/release-branches", body))


def _owners_of(answer: dict[str, Any]) -> dict[str, Any]:
    owners, total = answer.get("owners"), answer.get("total")
    if not isinstance(owners, list) or not all(isinstance(row, dict) for row in owners) or type(total) is not int:
        raise unverified("response_invalid")
    return {"owners": owners, "total": total}


def merge_owners(account: Account, org: str) -> dict[str, Any]:
    """`repo merge-owner list` (module docstring)."""
    org = member_org(account, org)
    return _owners_of(account.call("GET", f"/v1/orgs/{segment(org)}/merge-owners"))


def merge_owner_set(account: Account, args: Any) -> dict[str, Any]:
    """`repo merge-owner set` (module docstring); the hub checks the person and the right."""
    org = member_org(account, args.org)
    if not is_uuid7(args.person):
        raise PlatformError("invalid_argument", argument="person")
    body = {"person_id": args.person, "merges": args.merges == "on"}
    return _owners_of(account.call("PUT", f"/v1/orgs/{segment(org)}/merge-owners", body))


def repair_owner_set(account: Account, args: Any) -> dict[str, Any]:
    """`repo repair-owner set` (module docstring); the hub checks the repository, the workgroup and the right."""
    if (args.wg is None) != args.none or not (args.none or is_uuid7(args.wg)):  # exactly one of the two
        raise PlatformError("invalid_argument", argument="wg")
    org = member_org(account, args.org)
    answer = account.call("PUT", f"/v1/orgs/{segment(org)}/repair-owner", {"repo": args.repo, "wg_id": args.wg})
    if not isinstance(answer.get("repo"), str) or answer.get("wg_id") != args.wg:
        raise unverified("response_invalid")
    return {name: answer.get(name) for name in ("repo", "owner_id", "wg_id")}


def _overview(account: Account, args: Any, context: Context) -> dict[str, Any]:
    return overview(account, args)


def register(tree: Tree) -> None:
    group = tree.group("repo", "the core repositories of an organization (the central repository overview)")
    sub = tree.command(
        group,
        "overview",
        _overview,
        "every core repository with its open pull requests, counts and why develop, staging or main is red",
        example="agent-platform repo overview --org <org_id> [--summary] [--repo <owner/name>] [--since <time>]",
        words="overview repositories repos pull requests prs übersicht offene konflikte ci rot ursache cause branch",
        then="agent-platform repo ignore list --org <org_id>",
    )
    sub.add_argument("--org", required=True)
    sub.add_argument("--repo", action="append", help="only this repository, owner/name or alias (repeatable)")
    sub.add_argument("--summary", action="store_true", help="one object per repository, no pull requests")
    sub.add_argument("--fields", help=f"fields of each pull request, comma separated: {','.join(PULL_FIELDS)}")
    sub.add_argument("--class", dest="cls", action="append", choices=CLASSES, help="only this class (repeatable)")
    sub.add_argument("--author", help="only pull requests of this author")
    sub.add_argument("--no-task", action="store_true", help="only pull requests without a task")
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
        then="agent-platform repo ignore remove --org <org_id> <owner/name>#<n>",
    )
    sub.add_argument("--org", required=True)
    sub = tree.command(
        ignored,
        "add",
        lambda account, args, context: ignore_add(account, args.org, args.pulls),
        "leave core pull requests out of your own lists, counts and changes (only yours)",
        writes=True,
        example="agent-platform repo ignore add --org <org_id> <owner/name>#<n>...",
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
        example="agent-platform repo ignore remove --org <org_id> <owner/name>#<n>...",
        words="nicht mehr ignorieren einblenden unignore show again",
        then="agent-platform repo ignore list --org <org_id>",
    )
    sub.add_argument("--org", required=True)
    sub.add_argument("pulls", nargs="+", metavar="owner/name#number")
    rules = tree.group("merge-rule", "when the hub merges, per repository and base", parent=group)
    sub = tree.command(
        rules,
        "list",
        lambda account, args, context: merge_rules(account, args.org),
        "when the hub merges a finished pull request: the organization's rules per repository and base",
        example="agent-platform repo merge-rule list --org <org_id>",
        words="merge regel wann merged der hub review 1 review 2 rule setting timing",
        then="agent-platform repo merge-rule set --org <org_id> --repo <owner/name> --merge-after review1|both",
    )
    sub.add_argument("--org", required=True)
    sub = tree.command(
        rules,
        "set",
        lambda account, args, context: merge_rule_set(account, args),
        "set when the hub merges into a base of a repository (org admins); the hub follows it within minutes",
        writes=True,
        example="agent-platform repo merge-rule set --org <org_id> --repo <owner/name> --merge-after review1|both",
        words="merge regel setzen nach review 1 beide reviews rule set change timing",
        then="agent-platform repo merge-rule list --org <org_id>",
    )
    sub.add_argument("--org", required=True)
    sub.add_argument("--repo", required=True, help="a listed core repository, owner/name")
    sub.add_argument("--base", default="develop", help="the target branch (default develop; never staging)")
    sub.add_argument(
        "--merge-after",
        required=True,
        choices=("review1", "both", "release_gate"),
        help="after a clean Review 1 with Review 2 following, or after both reviews (as without a rule);"
        " for main release_gate (once the status `release gate` passed) or both (without it)",
    )
    sub.add_argument(
        "--pulls",
        default="all",
        choices=("all", "admins"),
        help="with review1: everyone's pull requests (default) or only those of the organization's admins",
    )
    sub.add_argument(
        "--repair-ignores",
        choices=("on", "off"),
        help="whether an ignored test run must name its repair task or overrun (without: as stored)",
    )
    sub.add_argument(
        "--verified-rows",
        choices=("on", "off"),
        help="whether every head of the repository needs its light checks' own verdict on its test rows (as stored)",
    )
    sub.add_argument(
        "--database-notice",
        choices=("on", "off"),
        help="whether the hub judges the database change notice into this base (without: as stored)",
    )
    sub.add_argument(
        "--merge-result",
        choices=("on", "off"),
        help="whether the light checks run on the merge result before the hub merges into this base (as stored)",
    )
    _register_release_branches(tree, group)
    _register_repair_owner(tree, group)
    _register_merge_owners(tree, group)


def _register_merge_owners(tree: Tree, group: Any) -> None:
    """`repo merge-owner list|set` (module docstring)."""
    owners = tree.group("merge-owner", "whose finished pull requests the hub merges at once", parent=group)
    sub = tree.command(
        owners,
        "list",
        lambda account, args, context: merge_owners(account, args.org),
        "the persons whose finished pull requests the hub merges at once, and whether each counts now",
        example="agent-platform repo merge-owner list --org <org_id>",
        words="merge owner sofort mergen eigentümer schutzpfade protected path admin owner at once",
        then="agent-platform repo merge-owner set --org <org_id> --person <person_id> --merges on|off",
    )
    sub.add_argument("--org", required=True)
    sub = tree.command(
        owners,
        "set",
        lambda account, args, context: merge_owner_set(account, args),
        "name a person whose finished pull requests the hub merges at once, or end it (org admins, never a session)",
        writes=True,
        example="agent-platform repo merge-owner set --org <org_id> --person <person_id> --merges on|off",
        words="merge owner setzen sofort mergen eigentümer owner set at once",
        then="agent-platform repo merge-owner list --org <org_id>",
    )
    sub.add_argument("--org", required=True)
    sub.add_argument("--person", required=True, help="the person's ID; only an active admin of the organization")
    sub.add_argument(
        "--merges",
        required=True,
        choices=("on", "off"),
        help="on: no hold for a protected path, the class or the author's role; every other condition stays",
    )


def _register_repair_owner(tree: Tree, group: Any) -> None:
    """`repo repair-owner set` (module docstring)."""
    owner = tree.group("repair-owner", "who owns the tasks that repair a red branch", parent=group)
    sub = tree.command(
        owner,
        "set",
        lambda account, args, context: repair_owner_set(account, args),
        "own the tasks the hub creates to repair a red branch of a repository, or take it back (org admins)",
        writes=True,
        example="agent-platform repo repair-owner set --org <org_id> --repo <owner/name> --wg <wg_id>",
        words="reparatur rot branch develop besitzer eigentümer aufgabe repair red owner task setting",
        then="agent-platform repo overview --org <org_id> --summary",
    )
    sub.add_argument("--org", required=True)
    sub.add_argument("--repo", required=True, help="a listed core repository, owner/name")
    sub.add_argument("--wg", help="the workgroup of the tasks; you need the right to write in it")
    sub.add_argument("--none", action="store_true", help="take the setting back")


def _register_release_branches(tree: Tree, group: Any) -> None:
    """`repo release-branches show|set` (module docstring)."""
    releases = tree.group("release-branches", "the branches whose runs a session never re-runs", parent=group)
    sub = tree.command(
        releases,
        "show",
        lambda account, args, context: release_branches(account, args.org),
        "the organization's release branches, whose runs a session never re-runs outside its own pull requests",
        example="agent-platform repo release-branches show --org <org_id>",
        words="release branch branches main master staging re-run rerun setting regel sitzung wiederholen",
        then="agent-platform repo release-branches set --org <org_id> --branch <name>...",
    )
    sub.add_argument("--org", required=True)
    sub = tree.command(
        releases,
        "set",
        lambda account, args, context: release_branches_set(account, args),
        "set the whole list of the organization's release branches (org admins); it counts with the next re-run",
        writes=True,
        example="agent-platform repo release-branches set --org <org_id> --branch main --branch staging",
        words="release branch branches setzen ändern hinzufügen entfernen rerun set change add remove",
        then="agent-platform repo release-branches show --org <org_id>",
    )
    sub.add_argument("--org", required=True)
    sub.add_argument("--branch", action="append", metavar="NAME", help="a branch, in any case (repeatable, at most 10)")
    sub.add_argument("--none", action="store_true", help="an empty list: only names with a word of the hard deny stay")
