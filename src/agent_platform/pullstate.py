"""The state of a pull request as the hub keeps it (ADR-1137; ADR-1316 work package P2: hub work happens on the hub and
nowhere else, ADR-820; twin of `web/src/core/pulls/status.ts`). The tool asks no device: the hub reads GitHub itself
for the core repositories of its organization and keeps every pull request of them, and the tool reads that row.

- `Hub(account)` reads per organization once the hub's summary (`GET /v1/orgs/{org}/pulls/summary`): the core
  repositories the hub keeps for it, each with the state of the hub's reader (`ok` with its reconciliation interval,
  `throttled` with the time GitHub resets the budget, `not_configured` without the hub's GitHub App) and a
  repository's `read_error` (`not_installed`, `forbidden`, `alias_unmapped`). An organization whose summary the hub
  refuses with `404 not_found` keeps no repository for the caller.
- `Hub.read(org, repo, number)` answers the pull request's state from the hub alone: its row
  (`GET /v1/orgs/{org}/pulls/{owner}/{name}/{number}`) as `pull`, `merge_state` (`merge_state`), whether GitHub's merge
  state is current for the head and base (`state_current`), `state_source` `hub`, the reader's state `hub` and one line
  `state_line` that names it. `Hub.rows(org, repo, numbers)` reads the open pull requests of one repository a page at a
  time (`GET /v1/orgs/{org}/pulls?repo=<repo>`, `PULLS_PAGE` per page, `after` the next page) and the others one by one,
  for `pr list`.
- `ShownStates(account)` is what `pr list` and `pr show` read: a core repository's pull request through `Hub`, as
  above, and one of a covered repository - any other repository of a GitHub owner whose webhook reaches the hub - from
  the hub's stored states (`GET /v1/orgs/{org}/pulls/states`, page by page), whose rows of covered repositories are
  `display_only`: they are shown, and no merge, CI or conflict path takes such a repository for a core one (those ask
  `Hub` alone). `ShownStates.without_task` names the open pull requests no task is recorded for,
  `ShownStates.with_task` those whose row names a task the caller reads (a list of links misses one the hub recorded
  from the title alone), and `ShownStates.unread` the repositories the hub cannot read (GitHub refuses it, or the
  repository is archived), whose newest read failed (the reader `failing`) or that it has not read completely yet
  (`READ_ERROR_WORDS`). That route holds open pull requests alone, so an ended one of a covered repository is
  `no_row` unless its link has an `outcome`.
  An open pull request the platform created is among those rows in every repository, whether or not its owner has a
  webhook and the hub can read it (ADR-4675). The route says `open` of each of them, but where GitHub never answered for
  it or the hub cannot read its repository the hub does not know whether it still is, and the form of the row says so
  (`state_known`): then its state and its `merge_state` are `unknown`, `status_error` and `state_line` name the reason,
  and it is in none of these two lists but in `ShownStates.state_unknown`. The answer of the command names its
  repository in `not_read` as well (`name_unknown`).
  `not_kept` is left for any other pull request of a repository that is neither; the hub names a covered one it cannot
  read, or not yet, to an admin of the organization only, so for anybody else it is `not_kept` too, and
  `ShownStates.totals` says how many there are.
- A read the hub cannot answer fully is loud, never an opaque error: `status_error` names it and `state_line` its reason
  - `not_kept` (the hub keeps no row behind `merge_state`: `Hub` reads only the core repositories, `ShownStates` also
  the ones above; of a closed task's link of any other repository its installation reaches the hub reads only whether
  the pull request ended, the first part of decision D-2 of ADR-1316, shown as the link's `watch`; no device reads it
  instead), `no_row` (the hub keeps the
  repository, but no row of that number: none, or not read yet), the repository's `read_error`, and with a row the
  reader's `throttled` (until `reset_at`) or `not_configured`: the row is shown as the hub last read it.
- `--fresh` asks for nothing more: the hub has no read on request (its reader takes the webhooks of GitHub at once and
  reconciles every repository every 60 seconds, 300 while its budget runs low), so the answer is the hub's current row
  with the time it was read (`pull.read_at`) and `FRESH_NOTE`.

`merge_state` is what a person reads off the row: `merged`, `closed`, `checking` while the hub holds no answer of
GitHub's merge state (`mergeable` null: never "no conflict") or one that is not current for the head and base
(`state_current` false: GitHub computes it again), else the hub's `conflict` or `clean`. `fixable` is a current
conflict on an open pull request. The hub
keeps no head repository, so a conflict of a pull request from a fork is fixable here as well; its session finds out
when it pushes (ADR-084 section 4).
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlencode

from agent_platform import refusals
from agent_platform.account import Account, unverified
from agent_platform.errors import PlatformError
from agent_platform.hub import segment

SUMMARY = "/v1/orgs/{org}/pulls/summary"
PULLS = "/v1/orgs/{org}/pulls"
PULL = "/v1/orgs/{org}/pulls/{owner}/{name}/{number}"
PULL_STATES = "/v1/orgs/{org}/pulls/states"
"""The stored states of the core and covered repositories' pull requests, `after` the next page (`ShownStates`)."""
PULLS_PAGE = 1000
"""The most pull requests a page of `GET /v1/orgs/{org}/pulls` holds (`agent_hub.pulls.read.PULLS_MAX`)."""
READERS = ("ok", "throttled", "not_configured")
FAILING = "failing"
"""The reader's state of a covered repository whose newest read failed for another reason than GitHub's rate limit."""
READ_ERRORS = ("alias_unmapped", "not_installed", "forbidden")
READ_FAILING, NOT_READ_YET = "read_failing", "not_read_yet"
OUTSIDE = {
    "unreadable": ("archived", "not_installed", "forbidden"),
    "pending": (NOT_READ_YET, READ_FAILING, "budget_pause"),
}
"""The lists of the states route with the covered repositories outside its rows, each with its reasons."""
STATES = ("open", "merged", "closed")
MERGEABLE = (None, "clean", "conflict")
UNKNOWN = "unknown"
"""The state of a pull request the hub does not know (`state_known`), and what its row says as its branches until GitHub
answered for it."""
UNKNOWN_WORDS = (
    "the hub has no current answer of GitHub for it (never read yet, or its repository is archived or closed to the"
    " hub): whether the pull request is still open is unknown"
)
"""What `state_line` says of a pull request whose `open` is no fact, after the reader and the repository's reason."""
MERGE_STATES = ("merged", "closed", "checking", "conflict", "clean", UNKNOWN)
NOT_KEPT, NO_ROW = "not_kept", "no_row"
STATUS_ERRORS = (
    NOT_KEPT,
    NO_ROW,
    *READ_ERRORS,
    "archived",
    *OUTSIDE["pending"],
    "throttled",
    "not_configured",
    FAILING,
)
"""The codes of `status_error` (module docstring)."""
FRESH_NOTE = (
    "the hub reads GitHub itself: every webhook at once and every repository every 60 s (300 s while its budget runs"
    " low); it has no read on request, so this is its current row, read at pull.read_at"
)
PULL_KEYS = frozenset({"repo", "number", "state", "draft", "head", "head_sha", "mergeable", "mergeable_current"})
"""The fields of a row the tool reads (the route answers more, `agent_hub.pulls.read._pull`)."""
READ_ERROR_WORDS = {
    "not_installed": "the hub's GitHub App is not installed on it",
    "forbidden": "GitHub refuses the hub's GitHub App",
    "alias_unmapped": "the hub cannot map its alias to a repository",
    "archived": "it is archived on GitHub",
    "not_read_yet": "the hub has not read it completely yet",
    READ_FAILING: "the hub's newest read of it failed",
    "budget_pause": "the hub waits for GitHub's rate limit before it reads it",
}
NOT_COVERED_LINE = (
    "state_source: hub, the hub keeps no state row of {name}: it is neither a core repository of this organization nor"
    " one the hub reads through the webhook of its GitHub owner (one it cannot read, or not yet, is named to an admin"
    " only), and the hub knows no open pull request there that the platform created"
)
"""The `state_line` of `not_kept` where covered repositories are shown too (`ShownStates`)."""
Repo = dict[str, Any]
"""A kept repository of the summary: `reader`, `reset_at`, `reconcile_seconds`, `read_error`, `read_at`."""


def _text(value: object) -> bool:
    return value is None or isinstance(value, str)


def _repo(item: object, readers: tuple[str, ...] = READERS) -> tuple[str, Repo] | None:
    """`(full name in lower case, Repo)` of a repository of the summary, None for one without a name (an alias the hub
    could not map names no pull request) or of another form."""
    if not isinstance(item, dict) or not isinstance(item.get("reader"), dict):
        return None
    reader, name = item["reader"], item.get("repo")
    seconds = reader.get("reconcile_seconds")
    if (
        not isinstance(name, str)
        or reader.get("state") not in readers
        or not _text(reader.get("reset_at"))
        or not (seconds is None or (isinstance(seconds, int) and not isinstance(seconds, bool)))
        or not (item.get("read_error") is None or item.get("read_error") in READ_ERRORS)
        or not _text(item.get("read_at"))
    ):
        return None
    return name.lower(), {
        "reader": reader["state"],
        "reset_at": reader.get("reset_at"),
        "reconcile_seconds": seconds,
        "read_error": item.get("read_error"),
        "read_at": item.get("read_at"),
    }


def _states_repo(item: object) -> tuple[str, Repo]:
    """`_repo` of a repository of the states route, which names the reader's state alone (`reset_at` and
    `reconcile_seconds` null); one of another form is `response_invalid`."""
    named = {**item, "reader": {"state": item.get("reader")}} if isinstance(item, dict) else None
    pair = _repo(named, (*READERS, FAILING))
    if pair is None:
        raise unverified("response_invalid")
    return pair


def _outside_repos(page: dict[str, Any], part: str) -> dict[str, Repo]:
    """The repositories of the list `part` of `OUTSIDE` of the first page, each with its reason as `read_error`; none
    where the hub names them to an admin only (null)."""
    named = page.get(part)
    if named is None:
        return {}
    if not isinstance(named, list) or not all(
        isinstance(item, dict) and isinstance(item.get("name"), str) and item.get("reason") in OUTSIDE[part]
        for item in named
    ):
        raise unverified("response_invalid")
    unread: Repo = {"reader": "ok", "reset_at": None, "reconcile_seconds": None, "read_at": None}
    return {str(item["name"]).lower(): {**unread, "read_error": item["reason"]} for item in named}


def _outside_total(page: dict[str, Any], part: str) -> int:
    """How many repositories the list `part` of `OUTSIDE` holds, which the hub says to every member."""
    total = page.get(f"{part}_total")
    if not isinstance(total, int) or isinstance(total, bool) or total < 0:
        raise unverified("response_invalid")
    return total


def valid_pull(value: object) -> bool:
    """A row of the hub's routes as far as the tool reads it (`PULL_KEYS`)."""
    if not isinstance(value, dict) or not set(value) >= PULL_KEYS:
        return False
    number = value["number"]
    return (
        isinstance(value["repo"], str)
        and isinstance(number, int)
        and not isinstance(number, bool)
        and value["state"] in STATES
        and isinstance(value["draft"], bool)
        and isinstance(value["head"], str)
        and isinstance(value["head_sha"], str)
        and value["mergeable"] in MERGEABLE
        and isinstance(value["mergeable_current"], bool)
        and _text(value.get("read_at"))
    )


def merge_state(pull: dict[str, Any]) -> str:
    """One of `MERGE_STATES` for a row of the hub (module docstring): an open pull request whose merge state is not
    current for its head and base (`mergeable_current` false, GitHub computes it again) is `checking`, never the last
    `conflict` or `clean` (the hub's rule I-2, `agent_hub.autofix.core_state`; the web's `checks.fromHub`)."""
    if pull["state"] != "open":
        return str(pull["state"])
    if pull["mergeable"] is None or not pull["mergeable_current"]:
        return "checking"
    return str(pull["mergeable"])


def state_known(pull: dict[str, Any]) -> bool:
    """Whether the `open` of a row of the states route is a fact. The hub decides it by the rule of its own counts and
    says so in the row: one it does not know names no time of a read and no branches (`agent_hub.pulls.states`). The web
    client reads the same form (`web/src/core/pulls/hubState.ts` `fromStates`)."""
    unanswered = pull.get("read_at") is None and pull["head"] == pull.get("base") == UNKNOWN
    return not (pull.get("display_only") is True and pull["state"] == "open" and unanswered)


def fixable(pull: dict[str, Any] | None) -> bool:
    """A conflict "Fix conflicts" may address: an open pull request whose current merge state the hub holds as
    `conflict`, in a core repository (a covered one's row is `display_only`: `pr fix-conflicts` does not read it)."""
    return pull is not None and pull.get("display_only") is not True and merge_state(pull) == "conflict"


def _reader_words(repo: Repo) -> str:
    if repo["reader"] == "throttled":
        return "reader: throttled" + ("" if repo["reset_at"] is None else f" until {repo['reset_at']}")
    if repo["reader"] == "not_configured":
        return "reader: not_configured (the hub has no GitHub App to read with)"
    if repo["reader"] == FAILING:
        return "reader: failing (the hub's newest read of the repository failed)"
    seconds = repo["reconcile_seconds"]
    return "reader: ok" if seconds is None else f"reader: ok (every {seconds} s)"


def state_line(name: str, number: int, repo: Repo | None, pull: dict[str, Any] | None, code: str | None) -> str:
    """The one line that names where the state comes from and what the hub could not read (module docstring)."""
    if repo is None:
        return (
            f"state_source: hub, the hub keeps no state row of {name} this command reads: it reads the core"
            " repositories of this organization alone; `agent-platform pr show` shows what the hub keeps of any other"
            " pull request"
        )
    words = f"state_source: hub, {_reader_words(repo)}"
    if repo["read_error"] is not None:
        kind = "GitHub error" if repo["read_error"] in READ_ERRORS else "not read"
        words += f", {kind}: {repo['read_error']} ({READ_ERROR_WORDS[repo['read_error']]})"
    if pull is None:
        return f"{words}, the hub holds no row of {name}#{number} (no such pull request, or not read yet)"
    if pull["state"] == UNKNOWN:
        return f"{words}, {UNKNOWN_WORDS}"
    return f"{words}, read at {pull.get('read_at')}" + ("" if code is None else " (the hub's last read)")


def _status_error(repo: Repo | None, pull: dict[str, Any] | None) -> str | None:
    if repo is None:
        return NOT_KEPT
    if repo["read_error"] is not None:
        return str(repo["read_error"])
    if pull is None:
        return NO_ROW
    if repo["reader"] != "ok":
        return str(repo["reader"])
    return NOT_READ_YET if pull["state"] == UNKNOWN else None


def answer(name: str, number: int, repo: Repo | None, pull: dict[str, Any] | None) -> dict[str, Any]:
    """The state fields of a pull request (module docstring) from the hub's repository and row."""
    code = _status_error(repo, pull)
    return {
        "pull": pull,
        "merge_state": None if pull is None else merge_state(pull),
        "state_source": "hub",
        "state_current": pull is not None
        and pull["state"] != UNKNOWN
        and (pull["state"] != "open" or pull["mergeable_current"]),
        "status_error": code,
        "hub": repo,
        "state_line": state_line(name, number, repo, pull, code),
    }


def _owner_name(repo: str) -> tuple[str, str]:
    owner, _, name = repo.partition("/")
    return owner, name


class Hub:
    """The reads of one command over the core repositories alone (module docstring); the summary of each organization
    is read once. Its `repos` is the tool's test for a core repository: the merge, CI and conflict paths ask it, so it
    never names a covered repository (`ShownStates`)."""

    def __init__(self, account: Account) -> None:
        self.account = account
        self.kept: dict[str, dict[str, Repo]] = {}

    def repos(self, org: str) -> dict[str, Repo]:
        """The core repositories the hub keeps for `org` by their full name in lower case."""
        if org not in self.kept:
            try:
                found = self.account.call("GET", SUMMARY.format(org=segment(org)))
            except PlatformError as error:
                if error.fields.get("hub_error") != "not_found":
                    raise
                found = {"repos": []}
            items = found.get("repos")
            if not isinstance(items, list):
                raise unverified("response_invalid")
            pairs = [_repo(item) for item in items]
            self.kept[org] = {pair[0]: pair[1] for pair in pairs if pair is not None}
        return self.kept[org]

    def row(self, org: str, repo: str, number: int) -> dict[str, Any] | None:
        """The hub's row of the pull request, None for `404 not_found`; `response_invalid` for one of another form."""
        owner, name = _owner_name(repo)
        path = PULL.format(org=segment(org), owner=segment(owner), name=segment(name), number=number)
        try:
            found = self.account.call("GET", path)
        except PlatformError as error:
            if error.fields.get("hub_error") == "not_found":
                return None
            raise
        if not valid_pull(found) or found["number"] != number or str(found["repo"]).lower() != repo.lower():
            raise unverified("response_invalid")
        return found

    def read(self, org: str, repo: str, number: int) -> dict[str, Any]:
        """The state of one pull request (module docstring)."""
        kept = self.repos(org).get(repo.lower())
        pull = None if kept is None else self.row(org, repo, number)
        return answer(repo, number, kept, pull)

    def rows(self, org: str, repo: str, numbers: list[int]) -> dict[int, dict[str, Any]]:
        """The state of the pull requests `numbers` of one repository: the open ones from the list of the repository
        (page by page), every other one by itself (an ended one, one the caller ignores)."""
        kept = self.repos(org).get(repo.lower())
        if kept is None:
            return {number: answer(repo, number, None, None) for number in numbers}
        found: dict[int, dict[str, Any]] = {}
        after: str | None = None
        while True:
            query = {"repo": repo.lower(), "state": "open", **({"after": after} if after else {})}
            page = self.account.call("GET", f"{PULLS.format(org=segment(org))}?{urlencode(query)}")
            items = page.get("pulls")
            if not isinstance(items, list) or not all(valid_pull(item) for item in items):
                raise unverified("response_invalid")
            found.update({int(item["number"]): item for item in items if str(item["repo"]).lower() == repo.lower()})
            following = page.get("next")
            if page.get("more") is not True or not isinstance(following, str) or following == after:
                break
            after = following
        return {
            number: answer(repo, number, kept, found[number] if number in found else self.row(org, repo, number))
            for number in numbers
        }


@dataclass(frozen=True)
class _States:
    """What the states route answered for an organization: the repositories by their full name in lower case and the
    rows by `(full name in lower case, number)`, in the order of the hub."""

    repos: dict[str, Repo]
    pulls: dict[tuple[str, int], dict[str, Any]]
    totals: dict[str, int]
    """The numbers of `OUTSIDE` by the name of their field; empty from a hub without the route."""


class ShownStates:
    """The states one command shows (module docstring): a core repository's through `Hub`, a covered one's from the
    states route, whose pages are read once per organization and only when a repository outside the core ones is asked
    for. It only shows: whether a repository is a core one says `Hub.repos` alone."""

    def __init__(self, account: Account) -> None:
        self.account = account
        self.hub = Hub(account)
        self.read_states: dict[str, _States] = {}

    def states(self, org: str) -> _States:
        """Every page of `GET /v1/orgs/{org}/pulls/states`; empty from a hub without the route, or for an organization
        it does not show the caller (`404 not_found` of the first page). A cut or malformed answer is
        `response_invalid`, never a shorter list."""
        if org not in self.read_states:
            found = _States({}, {}, {})
            after: str | None = None
            while True:
                query = "" if after is None else f"?{urlencode({'after': after})}"
                try:
                    page = self.account.call("GET", PULL_STATES.format(org=segment(org)) + query)
                except PlatformError as error:
                    if after is not None or error.fields.get("hub_error") != "not_found":
                        raise
                    break
                repos, pulls = page.get("repos"), page.get("pulls")
                if not isinstance(repos, list) or not isinstance(pulls, list) or not all(map(valid_pull, pulls)):
                    raise unverified("response_invalid")
                if after is None:  # the first page alone names the repositories
                    found.repos.update(map(_states_repo, repos))
                    for part in OUTSIDE:
                        found.totals[f"{part}_total"] = _outside_total(page, part)
                        for name, repo in _outside_repos(page, part).items():
                            said = found.repos.get(name, {})  # `repos` says more of one it names, but not `archived`
                            if not said or part == "unreadable":
                                found.repos[name] = {**repo, **{k: v for k, v in said.items() if v is not None}}
                found.pulls.update({(str(pull["repo"]).lower(), int(pull["number"])): pull for pull in pulls})
                if page.get("more") is not True:
                    break
                following = page.get("next")
                if not isinstance(following, str) or following == after:
                    raise unverified("response_invalid")
                after = following
            self.read_states[org] = found
        return self.read_states[org]

    def keeps(self, org: str, repo: str) -> bool:
        """Whether the hub keeps states of the repository for `org`, as a core or as a covered one."""
        name = repo.lower()
        if name in self.hub.repos(org):
            return True
        found = self.states(org)
        return name in found.repos or any(
            kept == name and pull.get("display_only") is True for (kept, _number), pull in found.pulls.items()
        )

    def rows(self, org: str, repo: str, numbers: list[int]) -> dict[int, dict[str, Any]]:
        """The states of the pull requests `numbers` of one repository (module docstring)."""
        if repo.lower() in self.hub.repos(org):
            return self.hub.rows(org, repo, numbers)
        return {number: self._covered(org, repo, number) for number in numbers}

    def read(self, org: str, repo: str, number: int) -> dict[str, Any]:
        """The state of one pull request (module docstring)."""
        if repo.lower() in self.hub.repos(org):
            return self.hub.read(org, repo, number)
        return self._covered(org, repo, number)

    def without_task(self, org: str) -> list[dict[str, Any]]:
        """The open pull requests of the core and covered repositories that no task is recorded for, each with its
        state. One whose task the caller may not read (`task_hidden`) has a task and is left out."""
        return [
            {"repo": pull["repo"], "number": number, **self._shown(org, pull["repo"], number)}
            for number, pull in self._listed(org, known=True)
            if pull.get("task") is None and pull.get("task_hidden") is not True
        ]

    def with_task(self, org: str) -> list[dict[str, Any]]:
        """The open pull requests of the core and covered repositories whose row names a task the caller reads, each
        with that `task` (`{id, number}`) and its state. The hub records such a task also from the pull request's title
        alone, without a link: the caller compares them with the links it lists (`pulls._without_task`)."""
        return [
            {"repo": pull["repo"], "number": number, "task": pull["task"], **self._shown(org, pull["repo"], number)}
            for number, pull in self._listed(org, known=True)
            if isinstance(pull.get("task"), dict)
        ]

    def state_unknown(self, org: str) -> list[dict[str, Any]]:
        """The pull requests the platform created of which the hub does not know whether they are still open
        (`state_known`), each with its `task` (null without one the caller reads) and its state fields, which name the
        reason. None of them is in `without_task` or `with_task`."""
        return [
            {"repo": pull["repo"], "number": number, "task": pull.get("task"), **self._shown(org, pull["repo"], number)}
            for number, pull in self._listed(org, known=False)
        ]

    def _listed(self, org: str, *, known: bool) -> list[tuple[int, dict[str, Any]]]:
        """The rows of the states route with their number: those the hub knows to be open, or those it does not."""
        return [
            (number, pull)
            for (_name, number), pull in self.states(org).pulls.items()
            if pull["state"] == "open" and state_known(pull) is known
        ]

    def unread(self, org: str) -> list[dict[str, Any]]:
        """The repositories whose pull requests may be missing or old, each with the reason (`read_error`, one of
        `READ_ERROR_WORDS`): the hub cannot read it, its newest read failed, or the hub has not read it completely
        yet. The hub names a covered one it cannot read, or not yet, to an admin of the organization only; `totals`
        counts them for everybody."""
        reasons = {
            repo: kept["read_error"] or (READ_FAILING if kept["reader"] == FAILING else None)
            for repo, kept in self.states(org).repos.items()
        }
        return [
            {"repo": repo, "read_error": reason, "read_at": self.states(org).repos[repo]["read_at"]}
            for repo, reason in reasons.items()
            if reason is not None
        ]

    def totals(self, org: str) -> dict[str, int | None]:
        """`unreadable_total`, the repositories the hub cannot read, and `pending_total`, the covered ones it has not
        read completely yet, as the hub counts them for every member; null from a hub without the route."""
        found = self.states(org).totals
        return {f"{part}_total": found.get(f"{part}_total") for part in OUTSIDE}

    def _covered(self, org: str, repo: str, number: int) -> dict[str, Any]:
        """The state of a pull request outside the core repositories of the summary. A core row (`display_only` not
        true) whose repository the summary does not name in a form the tool reads stays `not_kept`, as `Hub` says."""
        pull = self.states(org).pulls.get((repo.lower(), number))
        if pull is not None and pull.get("display_only") is not True:
            return outside(repo, number)
        return self._shown(org, repo, number)

    def _shown(self, org: str, repo: str, number: int) -> dict[str, Any]:
        """The state of a pull request from the states route. A row of a repository `repos` does not name (the hub
        hides an unreadable one from whoever is no admin) is shown without the reader."""
        found = self.states(org)
        kept, pull = found.repos.get(repo.lower()), found.pulls.get((repo.lower(), number))
        if pull is not None and not state_known(pull):
            pull = {**pull, "state": UNKNOWN}
        if kept is not None:
            return answer(repo, number, kept, pull)
        if pull is None:
            return outside(repo, number)
        unknown = pull["state"] == UNKNOWN
        line = f"state_source: hub, {UNKNOWN_WORDS if unknown else f'read at {pull.get("read_at")}'}"
        code = NOT_READ_YET if unknown else None
        return {**answer(repo, number, None, pull), "status_error": code, "state_line": line}


def name_unknown(shown: Iterable[dict[str, Any]]) -> None:
    """Name in the command's answer (`refusals.not_read`, step `pull_state`) each repository of the items `shown`
    (`repo`, `org_id` where known, and the state fields) with a pull request whose state is `unknown`, once and with
    its `status_error` as the reason."""
    named: set[tuple[object, str]] = set()
    for item in shown:
        org, repo = item.get("org_id"), str(item["repo"]).lower()
        if item["pull"] is None or item["pull"]["state"] != UNKNOWN or (org, repo) in named:
            continue
        named.add((org, repo))
        where = {"repo": repo} if org is None else {"repo": repo, "org_id": org}
        refusals.not_read("pull_state", PlatformError("pr_state_unavailable", reason=item["status_error"]), **where)


def outside(name: str, number: int) -> dict[str, Any]:
    """The state of a pull request whose repository no organization of the caller keeps (`not_kept`)."""
    return {**answer(name, number, None, None), "state_line": NOT_COVERED_LINE.format(name=name)}
