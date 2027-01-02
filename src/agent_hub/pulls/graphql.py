"""The reader's GraphQL queries and the parsing of GitHub's answers (ADR-1137 section 3).

Four queries, each asking `rateLimit { remaining resetAt }` (the guard of `github_app`):

- `reconcile_query(branches, lists)`: one page of 100 open pull requests of a repository with their state fields (title,
  draft, times, branches, head SHA, merge state, labels, the count of comments, the head's CI rollup, the review
  decision), and on the first page the repository's facts (GitHub's ID, `private`, default branch, open issues), the
  default branch's tip and GitHub's comparison of the default branch with each head a merge owner's proof rests on
  (variables `base0`, `base1`, ..., ADR-695 addendum of 2026-12-30), the head and CI of each listed branch (variables
  `branch0`, `branch1`, ...), the blob IDs of the lists of test runs and response times (variables `list0`, `list1`,
  ..., ADR-2784) and, when asked, `.github/pr-guard.json` of the default branch;
- `lists_query(files, folders, production)`: the content of such lists by their blob IDs, with the entries of their
  folders (variables `entries0`, ..., `agent_hub.pulls.list_entries`) and their values of production (variables
  `production<index>`), asked only for an ID the hub does not hold;
- `PULL_QUERY`: one pull request by number with every field the reader keeps (among them `changedFiles`, the count of
  files of its diff against the merge base, ADR-1417 addendum of 2026-12-22), a page of 100 of its comments (with
  their bodies, which the reader parses for A38 reviews and does not keep) and a page of 100 check runs and commit
  statuses of its head; the reader asks the next page of either while GitHub has one, and only of a list that has
  one (`withComments`, `withContexts`): GitHub leaves the other list out of that answer, and `parse_pull` is told
  which lists were asked;
- `LIVES_QUERY`: one page of 100 pull requests of a repository in every state, the one changed last first, each with the
  branches and the times GitHub opened, closed, merged and reopened it, for the course of the open ones over time
  (`agent_hub.pulls.lives`).

The parsers take GitHub's `data` and answer frozen dataclasses; a field missing or of another type than GitHub
documents raises `AnswerInvalid` (the reader counts it like `invalid_answer` of the client), and so does a value a
CHECK constraint of `hub.core_*` would refuse (an empty check name or branch, a status that is no lower-case word, an
ID or count beyond its column, a SHA that is not full): the parse refuses it before any write, so a value anyone can
set makes at most one read invalid and never fails a write of the reader. A review decision GitHub adds later is left
out (shown only), a login is cut to 100 bytes. Texts the hub does not keep (comment bodies) live only as long as the
parse of one answer.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime
from typing import Any

from agent_hub.dfx_app import display
from agent_hub.pulls.derive import storable
from agent_hub.pulls.github_app import GraphQLAnswer

PAGE = 100
GUARD_FILE = ".github/pr-guard.json"
MAX_NAME_BYTES = 1024
MAX_TITLE_CHARS = 300
MAX_LOGIN_BYTES = 100
MAX_BRANCH_BYTES = 255
GITHUB_ID_MAX = 2**63 - 1
"""The largest ID a `bigint` column keeps."""
NUMBER_MAX = 2**31 - 1
"""The largest number or count an `integer` column keeps."""
REVIEW_DECISIONS = frozenset({"APPROVED", "CHANGES_REQUESTED", "REVIEW_REQUIRED"})
"""The values of `hub.core_pull.review_decision`; another one GitHub may add is left out (it is shown only)."""
_SHA = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")
_WORD = re.compile(r"[a-z_]{1,32}")
_BIG_INT = re.compile(r"[1-9][0-9]{0,18}")
GHOST = "ghost"
"""GitHub's name for a deleted account (an author or merger GitHub answers as null)."""
BOT_SUFFIX = "[bot]"
"""The suffix of a GitHub App's login outside GraphQL (REST, webhook payloads)."""

_CHECK_FIELDS = """
        __typename
        ... on CheckRun {
          databaseId name status conclusion startedAt completedAt
          checkSuite { databaseId status conclusion app { databaseId name } workflowRun { workflow { name } } }
        }
        ... on StatusContext { id context state createdAt }"""

_LIST_FIELDS = """
      number title isDraft state createdAt updatedAt baseRefName headRefName headRefOid mergeable reviewDecision
      author { __typename login }
      labels(first: 100) { nodes { name } }
      comments { totalCount }
      commits(last: 1) { nodes { commit { statusCheckRollup { state } } } }"""

PULL_QUERY = (
    """query Pull($owner: String!, $name: String!, $number: Int!, $comments: String, $contexts: String,
  $withComments: Boolean!, $withContexts: Boolean!) {
  rateLimit { remaining resetAt }
  repository(owner: $owner, name: $name) {
    pullRequest(number: $number) {"""
    + _LIST_FIELDS
    + """
      id baseRefOid merged mergedAt closedAt changedFiles fullDatabaseId
      mergedBy { __typename login }
      allComments: comments(first: 100, after: $comments) @include(if: $withComments) {
        pageInfo { hasNextPage endCursor }
        nodes { databaseId createdAt body author { __typename login } }
      }
      head: commits(last: 1) @include(if: $withContexts) { nodes { commit { oid statusCheckRollup {
        contexts(first: 100, after: $contexts) { pageInfo { hasNextPage endCursor } nodes {"""
    + _CHECK_FIELDS
    + """
        } }
      } } } }
    }
  }
}"""
)


def lists_query(files: int, folders: Collection[int] = (), production: Collection[int] = ()) -> str:
    """The query of the content of `files` blobs of a repository by their IDs (variables `list0`, `list1`, ...), of the
    files in the trees of the ones in `folders` (variables `entries<index>`) and of the values of production of the
    ones in `production` (variables `production<index>`)."""
    texts = [*(f"list{index}" for index in range(files)), *(f"production{index}" for index in production)]
    names = "".join(f", ${name}: GitObjectID!" for name in texts)
    names += "".join(f", $entries{index}: GitObjectID!" for index in folders)
    blobs = "".join(f"\n    {name}: object(oid: ${name}) {{ ... on Blob {{ isTruncated text }} }}" for name in texts)
    blobs += "".join(
        f"\n    entries{index}: object(oid: $entries{index}) {{ ... on Tree {{ entries {{ name object {{"
        " ... on Blob { isTruncated text } } } } }"
        for index in folders
    )
    return (
        f"query Lists($owner: String!, $name: String!{names}) {{\n  rateLimit {{ remaining resetAt }}\n"
        f"  repository(owner: $owner, name: $name) {{{blobs}\n  }}\n}}"
    )


COMPARED = frozenset({"BEHIND", "IDENTICAL"})
"""The states of GitHub's comparison of the default branch (base) with a commit (head) in which the commit is contained
in the default branch: nothing of it is ahead (`ancestry`)."""


def reconcile_query(branches: int, lists: int = 0, bases: int = 0, production: Collection[int] = ()) -> str:
    """The query of one page of a repository's open pull requests, with `branches` listed branches and the blob IDs of
    `lists` files (`agent_hub.pulls.lists`), the tree IDs of their folders (variables `entries0`, ...) and the blob IDs
    of the values of production of the files `production` (variables `production<index>`) on page one, and there the
    default branch's tip and GitHub's comparison of the default branch with each of `bases` commits
    (variables `base0`, ...: the kept tip first, then at most `agent_hub.automerge.heads.BASES_PER_READ` bases;
    `agent_hub.automerge.heads.wanted`, ADR-695 addendum of 2026-12-30): a field of the request the reader makes anyway,
    never a request of its own."""
    names = "".join(f", $branch{index}: String!" for index in range(branches))
    objects = [f"{kind}{index}" for kind in ("list", "entries") for index in range(lists)]
    objects += [f"production{index}" for index in production]
    names += "".join(f", ${name}: String!" for name in objects)
    names += "".join(f", $base{index}: String!" for index in range(bases))
    compared = "".join(
        f"\n      base{index}: compare(headRef: $base{index}) {{"
        " status aheadBy baseTarget { oid } headTarget { oid } }"
        for index in range(bases)
    )
    refs = "".join(f"\n    {name}: object(expression: ${name}) @include(if: $first) {{ oid }}" for name in objects)
    refs += "".join(
        f"""
    branch{index}: ref(qualifiedName: $branch{index}) @include(if: $first) {{ target {{ ... on Commit {{
      oid statusCheckRollup {{ state contexts(first: 100) {{ pageInfo {{ hasNextPage }} nodes {{{_CHECK_FIELDS}
      }} }} }}
    }} }} }}"""
        for index in range(branches)
    )
    return (
        f"""query Reconcile($owner: String!, $name: String!, $cursor: String, $first: Boolean!, $guard: Boolean!,
  $guardPath: String!{names}) {{
  rateLimit {{ remaining resetAt }}
  repository(owner: $owner, name: $name) {{
    databaseId isPrivate
    defaultBranchRef @include(if: $first) {{ name target {{ oid }}{compared} }}
    issues(states: OPEN) @include(if: $first) {{ totalCount }}
    guardFile: object(expression: $guardPath) @include(if: $guard) {{ ... on Blob {{ text }} }}{refs}
    pullRequests(states: OPEN, first: 100, after: $cursor, orderBy: {{ field: CREATED_AT, direction: ASC }}) {{
      pageInfo {{ hasNextPage endCursor }}
      nodes {{"""
        + _LIST_FIELDS
        + """
      }
    }
  }
}"""
    )


class AnswerInvalid(ValueError):
    """GitHub's answer lacks a field or has one of another type than GitHub documents."""


def _get(value: Any, *path: str | int) -> Any:
    """`value[path...]`; AnswerInvalid when a step is missing or of another kind."""
    for step in path:
        if isinstance(step, int):
            if not isinstance(value, list) or not -len(value) <= step < len(value):
                raise AnswerInvalid(str(step))
            value = value[step]
        else:
            if not isinstance(value, dict) or step not in value:
                raise AnswerInvalid(step)
            value = value[step]
    return value


def _text(value: Any, *path: str | int) -> str:
    """A required text; one PostgreSQL cannot store (a NUL character, a lone surrogate) makes the answer invalid, so
    the read is logged and the reader goes on (`derive.storable`, the hand-off's rule)."""
    found = _get(value, *path)
    if not isinstance(found, str) or not storable(found):
        raise AnswerInvalid("text")
    return found


def _optional_text(value: Any, *path: str | int) -> str | None:
    """An optional text; one PostgreSQL cannot store counts as missing, as the hand-off treats it."""
    found = _get(value, *path)
    if found is not None and not isinstance(found, str):
        raise AnswerInvalid("text")
    return found if found is None or storable(found) else None


def _int(value: Any, *path: str | int) -> int:
    found = _get(value, *path)
    if type(found) is not int:
        raise AnswerInvalid("integer")
    return found


def _bool(value: Any, *path: str | int) -> bool:
    found = _get(value, *path)
    if type(found) is not bool:
        raise AnswerInvalid("boolean")
    return found


def _list(value: Any, *path: str | int) -> list[Any]:
    found = _get(value, *path)
    if not isinstance(found, list):
        raise AnswerInvalid("list")
    return found


def _time(value: Any, *path: str | int) -> datetime:
    found = _optional_time(value, *path)
    if found is None:
        raise AnswerInvalid("time")
    return found


def _optional_time(value: Any, *path: str | int) -> datetime | None:
    text = _optional_text(value, *path)
    if text is None:
        return None
    try:
        found = datetime.fromisoformat(text)
    except ValueError:
        raise AnswerInvalid("time") from None
    if found.tzinfo is None:
        raise AnswerInvalid("time")
    return found


def _id(value: Any, *path: str | int, top: int = GITHUB_ID_MAX) -> int:
    """A positive ID or number the hub stores (`bigint`, or `integer` with `top` NUMBER_MAX)."""
    found = _int(value, *path)
    if not 0 < found <= top:
        raise AnswerInvalid("id")
    return found


def _count(value: Any, *path: str | int) -> int:
    """A count the hub stores in an `integer` column with `>= 0`."""
    found = _int(value, *path)
    if not 0 <= found <= NUMBER_MAX:
        raise AnswerInvalid("count")
    return found


def _name(value: Any, *path: str | int, limit: int = MAX_BRANCH_BYTES) -> str:
    """A required name the hub stores with `octet_length` between 1 and `limit` (a branch: 255)."""
    found = _text(value, *path)
    if not 1 <= len(found.encode()) <= limit:
        raise AnswerInvalid("name")
    return found


def _check_name(value: Any, *path: str | int) -> str:
    """A check's name or a status's context, cut to MAX_NAME_BYTES; an empty one is no name `hub.core_check` keeps
    (`octet_length(name) BETWEEN 1 AND 1024`)."""
    found = _cut(_text(value, *path))
    if not found:
        raise AnswerInvalid("name")
    return found


def _sha(value: Any, *path: str | int) -> str:
    """A full commit SHA, lower case as `hub.core_*` keeps it."""
    found = _text(value, *path).lower()
    if _SHA.fullmatch(found) is None:
        raise AnswerInvalid("sha")
    return found


def _word(text: str) -> str:
    """A check's status or conclusion as `hub.core_check` keeps it (`^[a-z_]{1,32}$`)."""
    if _WORD.fullmatch(text) is None:
        raise AnswerInvalid("word")
    return text


def _optional_word(text: str | None) -> str | None:
    return None if text is None else _word(text)


def _login(value: Any, *path: str | int) -> str | None:
    """The login of an actor object (`author`, `mergedBy`), GHOST for a deleted account, None for no actor.

    GraphQL answers a GitHub App's login without the suffix `[bot]` that the REST API and the webhook payloads carry
    (and that the hand-off stores); a `Bot` actor gets it here, so every writer stores the same login."""
    actor = _get(value, *path)
    if actor is None:
        return None
    login = _text(actor, "login")
    if login and _text(actor, "__typename") == "Bot" and not login.endswith(BOT_SUFFIX):
        login += BOT_SUFFIX
    return _cut(login, MAX_LOGIN_BYTES) or GHOST


def _cut(text: str, limit: int = MAX_NAME_BYTES) -> str:
    """At most `limit` bytes of UTF-8, cut at a character boundary."""
    return text.encode()[:limit].decode(errors="ignore")


@dataclass(frozen=True)
class Check:
    """A check suite, check run or commit status of a head (`hub.core_check`)."""

    kind: str
    name: str
    workflow: str
    status: str
    conclusion: str | None
    github_id: int
    started_at: datetime | None
    completed_at: datetime | None


def _status_id(node_id: str) -> int:
    """A commit status has no database ID in GraphQL: a positive 63-bit number derived from its node ID."""
    return int.from_bytes(hashlib.sha256(node_id.encode()).digest()[:8], "big") >> 1 or 1


def _lower(text: str | None) -> str | None:
    return None if text is None else text.lower()


def _app(run: Any) -> object:
    """GitHub's ID of the App whose check run it is; None where the answer names none."""
    suite = run.get("checkSuite")
    app = suite.get("app") if isinstance(suite, dict) else None
    return app.get("databaseId") if isinstance(app, dict) else None


def _suite(run: Any) -> Check | None:
    suite = _get(run, "checkSuite")
    if suite is None:
        return None
    workflow_run = _get(suite, "workflowRun")
    workflow = "" if workflow_run is None else _text(workflow_run, "workflow", "name")
    app = _get(suite, "app")
    name = _cut(workflow) or ("check suite" if app is None else _check_name(app, "name"))
    return Check(
        "check_suite",
        name,
        _cut(workflow),
        _word(_text(suite, "status").lower()),
        _optional_word(_lower(_optional_text(suite, "conclusion"))),
        _id(suite, "databaseId"),
        None,
        None,
    )


def _keep(found: dict[tuple[str, str, str], Check], check: Check) -> None:
    """Keep `check` in `found` as the one of its kind, workflow and name: the last one listed, but of two check runs the
    one with the higher ID, since GitHub may list a newer run that goes before an earlier one that ended."""
    key = (check.kind, check.workflow, check.name)
    held = found.get(key)
    if held is None or check.kind != "check_run" or held.github_id <= check.github_id:
        found[key] = check


def parse_checks(nodes: Sequence[Any]) -> list[Check]:
    """The check runs, their suites and the commit statuses of one page of a head's rollup contexts, without the check
    runs of the hub's own App that only show a run (`agent_hub.dfx_app.display`, ADR-3794)."""
    found: dict[tuple[str, str, str], Check] = {}
    for node in nodes:
        kind = _text(node, "__typename")
        checks: list[Check | None]
        if kind == "CheckRun":
            if display.shown(_app(node), None, node.get("name")):
                continue
            suite = _suite(node)
            workflow = "" if suite is None else suite.workflow
            run = Check(
                "check_run",
                _check_name(node, "name"),
                workflow,
                _word(_text(node, "status").lower()),
                _optional_word(_lower(_optional_text(node, "conclusion"))),
                _id(node, "databaseId"),
                _optional_time(node, "startedAt"),
                _optional_time(node, "completedAt"),
            )
            checks = [run, suite]
        elif kind == "StatusContext":
            state = _word(_text(node, "state").lower())
            pending = state in ("pending", "expected")
            checks = [
                Check(
                    "status",
                    _check_name(node, "context"),
                    "",
                    "pending" if pending else "completed",
                    None if pending else state,
                    _status_id(_text(node, "id")),
                    _optional_time(node, "createdAt"),
                    None,
                )
            ]
        else:
            raise AnswerInvalid("context")
        for check in checks:
            if check is not None:
                _keep(found, check)
    return list(found.values())


def branch_checks(nodes: Sequence[Any]) -> list[Check]:
    """The checks of a listed branch's head: as `parse_checks`, but a context the hub cannot parse or store (a name
    with a NUL character or an empty one, a status or conclusion `hub.core_check` does not keep, an ID beyond
    `bigint`; set by anyone with write access or an App) is left out instead of refusing the whole reconciliation page
    of the repository."""
    found: dict[tuple[str, str, str], Check] = {}
    for node in nodes:
        try:
            checks = parse_checks([node])
        except AnswerInvalid:
            continue
        for check in checks:
            _keep(found, check)
    return list(found.values())


@dataclass(frozen=True)
class Listed:
    """The state fields of an open pull request in the reconciliation's list."""

    number: int
    updated_at: datetime
    head_sha: str
    mergeable: str
    rollup: str | None
    comments: int


def _rollup(node: Any) -> str | None:
    commits = _list(node, "commits", "nodes")
    if not commits:
        return None
    rollup = _get(commits[0], "commit", "statusCheckRollup")
    return None if rollup is None else _text(rollup, "state")


def _listed(node: Any) -> Listed:
    return Listed(
        _int(node, "number"),
        _time(node, "updatedAt"),
        _text(node, "headRefOid"),
        _text(node, "mergeable"),
        _rollup(node),
        _int(node, "comments", "totalCount"),
    )


@dataclass(frozen=True)
class Branch:
    """A listed branch's head and its CI; None for a branch GitHub does not have."""

    name: str
    head_sha: str | None
    rollup: str | None
    checks: tuple[Check, ...]


@dataclass(frozen=True)
class Page:
    """One page of the reconciliation."""

    github_id: int
    private: bool
    pulls: tuple[Listed, ...]
    cursor: str | None
    """The cursor of the next page; None on the last one."""
    default_branch: str | None = None
    open_issues: int | None = None
    branches: tuple[Branch, ...] = ()
    guard: tuple[str, ...] | None = None
    """`one_review_authors` of `.github/pr-guard.json` on the default branch; None when not read."""
    lists: Mapping[int, str | None] = field(default_factory=dict)
    """The blob IDs of the asked files by their index, None for one its branch does not have; a file whose part of the
    query failed is not in it."""
    entries: Mapping[int, str | None] = field(default_factory=dict)
    """The tree IDs of the folders of those files, in the same way."""
    production: Mapping[int, str | None] = field(default_factory=dict)
    """The blob IDs of the values of production of those files that can have them, in the same way."""
    default_tip: str | None = None
    """The head of the default branch on page one (`defaultBranchRef.target`), listed or not; None when GitHub names
    none."""
    compared: Mapping[str, bool | None] = field(default_factory=dict)
    """GitHub's answer per asked commit (`reconcile_query`'s `bases`) of the default branch at exactly `default_tip`
    (`ancestry`, `agent_hub.automerge.heads.answered`): True contained, False outside, None no answer."""
    default_read: bool = True
    """False when GitHub named an error of the default branch (or of no part) and left it or its tip null on an
    otherwise whole first page: then `default_tip` says nothing, every comparison is no answer and the read confirms
    nothing; `default_branch` is the name GitHub still gave, which breaks the chain where it differs from the kept one,
    or None, and the reader keeps the stored branch (`heads.answered` with `default` false; Review 2 of #4558, point 3;
    Review 1 of #4589). A default branch null without such an error is none: it breaks the chain."""

    @property
    def contained(self) -> tuple[str, ...]:
        """The asked commits GitHub named contained in the default branch."""
        return tuple(base for base, state in self.compared.items() if state is True)


def _oid(value: Any, key: str) -> str | None:
    """The full SHA of `value[key].oid`, None for anything else: a comparison GitHub could not make is no answer."""
    target = value.get(key) if isinstance(value, dict) else None
    found = target.get("oid") if isinstance(target, dict) else None
    return found.lower() if isinstance(found, str) and _SHA.fullmatch(found.lower()) else None


OUTSIDE = frozenset({"AHEAD", "DIVERGED"})
"""The states of the same comparison in which the commit is not contained in the default branch (`ancestry`)."""


def _contained(status: Any, ahead: Any, base_tip: str | None, tip: str) -> bool | None:
    """True contained, False outside, None no answer: of a comparison of exactly `tip` with the asked commit."""
    if base_tip != tip or type(ahead) is not int:
        return None
    if status in COMPARED and ahead == 0:
        return True
    if status in OUTSIDE and ahead > 0:
        return False
    return None


def ancestry(default: Any, bases: Sequence[str]) -> tuple[str | None, dict[str, bool | None]]:
    """The default branch's tip and GitHub's answer per commit of `bases` (ADR-695 addendum of 2026-12-30): contained
    when its comparison of the default branch with the commit (`base<index>`) is `BEHIND` or `IDENTICAL` and nothing of
    the commit is ahead, outside when it is `AHEAD` or `DIVERGED` with something ahead, each only when it compared
    exactly the commit asked and exactly the tip the same answer names. A comparison GitHub could not make (null, an
    error on its path, a commit it does not know) or of another form is no answer (None); it never makes the read
    invalid. Without a tip every commit has no answer."""
    tip = _oid(default, "target")
    if tip is None or not isinstance(default, dict):
        return tip, dict.fromkeys(bases)
    found: dict[str, bool | None] = {}
    for index, base in enumerate(bases):
        compared = default.get(f"base{index}")
        if not isinstance(compared, dict) or _oid(compared, "headTarget") != base:
            found[base] = None
            continue
        found[base] = _contained(compared.get("status"), compared.get("aheadBy"), _oid(compared, "baseTarget"), tip)
    return tip, found


def _commit_sha(data: dict[str, Any], key: str) -> str | None:
    """The full SHA of `data[key].sha` of a REST answer, None for anything else."""
    commit = data.get(key)
    return _oid({"commit": {"oid": commit.get("sha")}}, "commit") if isinstance(commit, dict) else None


def compared_rest(data: Any, tip: str, commit: str) -> bool | None:
    """GitHub's REST answer of `/repos/{repo}/compare/{tip}...{commit}` (`agent_hub.pulls.reader`, for what the first
    page left unanswered) as `ancestry` reads a comparison: `behind` or `identical` with nothing ahead and exactly
    `commit` as the merge base, `ahead` or `diverged` with something ahead, each only for exactly `tip` as its base
    commit; anything else is no answer."""
    if not isinstance(data, dict):
        return None
    status = data.get("status")
    named = status.upper() if isinstance(status, str) else None
    found = _contained(named, data.get("ahead_by"), _commit_sha(data, "base_commit"), tip)
    if found is True and _commit_sha(data, "merge_base_commit") != commit:
        return None
    return found


@dataclass(frozen=True)
class ListText:
    """The content of a list as GitHub answers it: `text` is None for what is no text (a binary file, a directory),
    `cut` whether GitHub left its end, that of an entry or that of the values of production out; `entries` the texts of
    the `.csv` files in its folder by their names; `production` the text of its values of production, empty without."""

    text: str | None
    cut: bool = False
    entries: Mapping[str, str] = field(default_factory=dict)
    production: str = ""


def _branch(repository: Any, index: int, name: str) -> Branch:
    ref = _get(repository, f"branch{index}")
    if ref is None:
        return Branch(name, None, None, ())
    commit = _get(ref, "target")
    rollup = _get(commit, "statusCheckRollup")
    if rollup is None:
        return Branch(name, _sha(commit, "oid"), None, ())
    return Branch(
        name,
        _sha(commit, "oid"),
        _text(rollup, "state"),
        tuple(branch_checks(_list(rollup, "contexts", "nodes"))),
    )


def one_review_authors(text: str | None) -> tuple[str, ...]:
    """`one_review_authors` of a `.github/pr-guard.json` text; empty for a missing or malformed file or key (two
    reviews stay required, as the guard reads it)."""
    if text is None:
        return ()
    try:
        document = json.loads(text)
    except (ValueError, RecursionError):
        return ()
    authors = document.get("one_review_authors") if isinstance(document, dict) else None
    if not isinstance(authors, list):
        return ()
    return tuple(name for name in authors if isinstance(name, str) and name and storable(name))


def _guard(repository: Any) -> tuple[str, ...]:
    blob = _get(repository, "guardFile")
    return one_review_authors(None if blob is None else _optional_text(blob, "text"))


def _failed(answer: GraphQLAnswer) -> set[str | int | None]:
    """The parts of `repository` GitHub names an error for, None for an error that does not say which part."""
    return {issue.path[1] if len(issue.path) > 1 else None for issue in answer.issues}


def _object_ids(answer: GraphQLAnswer, repository: Any, kind: str, files: Collection[int]) -> dict[int, str | None]:
    """The IDs of `Page.lists` (`kind` `list`), `Page.entries` (`entries`) or `Page.production` (`production`) for these
    `files`. GitHub answers null for one the branch does not have and for a part that failed; only the second one has an
    error, on its path or, when GitHub does not say which part, on none."""
    failed = _failed(answer)
    found: dict[int, str | None] = {}
    for index in files:
        named = _get(repository, f"{kind}{index}")
        if named is not None:
            found[index] = _sha(named, "oid")
        elif not failed & {None, f"{kind}{index}"}:
            found[index] = None
    return found


def _entry_texts(tree: Any) -> tuple[dict[str, str] | None, bool]:
    """The texts of the `.csv` files of a tree by their names, None when one is no text, and whether GitHub cut one."""
    texts: dict[str, str] = {}
    cut = False
    for entry in _list(tree, "entries"):
        name = _get(entry, "name")
        if not isinstance(name, str) or not name.endswith(".csv"):
            continue
        blob = _get(entry, "object")
        text = _get(blob, "text") if blob else None
        if text is None:
            return None, False
        if not isinstance(text, str):
            raise AnswerInvalid("text")
        texts[name] = text
        cut = cut or bool(_get(blob, "isTruncated"))
    return texts, cut


def _blob_text(blob: Any) -> tuple[str | None, bool]:
    """The text of a blob, None for what is no text (a binary file, a directory), and whether GitHub cut it."""
    if blob == {}:  # the fragment on a blob matched nothing
        return None, False
    text = _get(blob, "text")
    if text is not None and not isinstance(text, str):
        raise AnswerInvalid("text")
    return text, bool(_get(blob, "isTruncated"))


def parse_lists(
    answer: GraphQLAnswer, files: int, folders: Collection[int] = (), production: Collection[int] = ()
) -> tuple[ListText | None, ...]:
    """The contents of the blobs of a `lists_query` answer. `repository` must be present, as for `parse_page`. An ID of
    something else (a directory) has no text, and one of `folders` that is no directory has no entries, as for the
    scripts; a blob GitHub answers null for is None: the next reconciliation names the current one, and the other files
    are taken over. The same holds for the tree of a file in `folders`, for the values of production of one in
    `production`, and for a file or tree GitHub failed to read a part of: what is null then says nothing about the
    content. A list whose values of production are no text counts as no text itself."""
    repository = _get(answer.data, "repository")
    failed = _failed(answer)
    found: list[ListText | None] = []
    for index in range(files):
        blob = _get(repository, f"list{index}")
        tree = _get(repository, f"entries{index}") if index in folders else {"entries": []}
        beside = _get(repository, f"production{index}") if index in production else {"isTruncated": False, "text": ""}
        parts = {f"list{index}", f"entries{index}", f"production{index}"}
        if None in (blob, tree, beside) or failed & parts:
            found.append(None)
            continue
        no_text = None if None in failed else ListText(None)
        text, cut = _blob_text(blob)
        real, real_cut = _blob_text(beside)
        if text is None or real is None:
            found.append(no_text)
            continue
        # an empty one: the fragment on a tree matched nothing
        entries, entry_cut = _entry_texts(tree) if tree else ({}, False)
        cut = cut or real_cut or entry_cut
        found.append(no_text if entries is None else ListText(text, cut, entries, real))
    return tuple(found)


@dataclass(frozen=True)
class Chain:
    """What a first page says of the default branch's ancestry alone (`parse_chain`), with the names of `Page`."""

    github_id: int
    default_branch: str | None
    default_tip: str | None
    compared: Mapping[str, bool | None]
    default_read: bool = True
    """False when the page gives no tip of the default branch beside an error of it or of no part (`CHAIN_PARTS`), or
    the default branch does not parse: then `default_tip` says nothing, every comparison is no answer and
    `default_branch` is the name GitHub still gave or None (`heads.answered` with `default` false, follow-up of #4558;
    follow-up of #4589)."""


CHAIN_PARTS = frozenset({None, "defaultBranchRef"})
"""The parts of `repository` whose error makes `parse_chain` read the default branch with care: the default branch with
its tip and comparisons, and an error that names no part. GitHub's ID is read on its own (`parse_chain`)."""


def parse_chain(answer: GraphQLAnswer, bases: Sequence[str]) -> Chain | None:
    """GitHub's ID of the repository, the default branch, its tip and the comparisons of `bases` of a first page whose
    other parts may fail to parse (a null pull request node beside its error, follow-up of #4526, point S5), as
    `parse_page` reads them; None only when GitHub names an error of the ID or it does not parse: the caller keeps only
    what this proves against the chain (`heads.answered` without `confirm`). The ID is read on its own (follow-up of
    #4558); where the default branch does not parse, the chain carries the ID alone (`Chain.default_read` false).
    Where GitHub names an error of the default branch, of one of its comparisons or of no part (`CHAIN_PARTS`), the
    name and the tip it still gave are read apart from it, as `parse_page` reads them (follow-up of #4589): a
    comparison whose own path the error names is no answer, and every comparison is no answer where the error names
    the default branch itself or no part; without a tip the chain carries the ID and the name alone
    (`Chain.default_read` false). So another ID or another default branch on the same page still breaks the chain,
    and a failure never confirms it."""
    failed = _failed(answer)
    if "databaseId" in failed:
        return None
    try:
        repository = _get(answer.data, "repository")
        github_id = _id(repository, "databaseId")
    except AnswerInvalid:
        return None
    try:
        default = _get(repository, "defaultBranchRef")
        tip, compared = ancestry(default, bases)
        branch = None if default is None else _name(default, "name")
    except AnswerInvalid:
        return Chain(github_id, None, None, dict.fromkeys(bases), default_read=False)
    if not failed & CHAIN_PARTS:
        return Chain(github_id, branch, tip, compared)
    if tip is None:
        return Chain(github_id, branch, None, dict.fromkeys(bases), default_read=False)
    paths = [issue.path for issue in answer.issues]
    broad = any(len(path) < 2 or (len(path) == 2 and path[1] == "defaultBranchRef") for path in paths)
    named = {path[2] for path in paths if len(path) > 2 and path[1] == "defaultBranchRef"}
    kept = {base: None if broad or f"base{index}" in named else compared[base] for index, base in enumerate(bases)}
    return Chain(github_id, branch, tip, kept)


def parse_page(
    answer: GraphQLAnswer,
    *,
    first: bool,
    guard: bool,
    branches: Sequence[str],
    lists: int = 0,
    bases: Sequence[str] = (),
    production: Collection[int] = (),
) -> Page:
    """One page of the reconciliation (module docstring); `repository` must be present (the caller maps a missing one
    to its read error first). `bases` are the heads the query asked GitHub to compare with the default branch."""
    repository = _get(answer.data, "repository")
    pulls = _get(repository, "pullRequests")
    info = _get(pulls, "pageInfo")
    cursor = _optional_text(info, "endCursor") if _bool(info, "hasNextPage") else None
    page = Page(
        _id(repository, "databaseId"),
        _bool(repository, "isPrivate"),
        tuple(_listed(node) for node in _list(pulls, "nodes")),
        cursor,
    )
    if not first:
        return page
    default = _get(repository, "defaultBranchRef")
    unread = bool(_failed(answer) & CHAIN_PARTS) and (not isinstance(default, dict) or default.get("target") is None)
    if unread:  # GitHub failed on the default branch or its tip: a name it still gives counts, the tip and the
        # comparisons are no answer (Review 2 of #4558, point 3; Review 1 of #4589)
        named = isinstance(default, dict) and default.get("name") is not None
        name, tip, compared = _name(default, "name") if named else None, None, dict.fromkeys(bases)
    else:
        tip, compared = ancestry(default, bases)
        name = None if default is None else _name(default, "name")
    return Page(
        page.github_id,
        page.private,
        page.pulls,
        page.cursor,
        name,
        _count(repository, "issues", "totalCount"),
        tuple(_branch(repository, index, name) for index, name in enumerate(branches)),
        _guard(repository) if guard else None,
        _object_ids(answer, repository, "list", range(lists)),
        _object_ids(answer, repository, "entries", range(lists)),
        _object_ids(answer, repository, "production", production),
        tip,
        compared,
        default_read=not unread,
    )


@dataclass(frozen=True)
class Comment:
    """An issue comment of a pull request: its ID, author and time, and its body for the review parser only."""

    comment_id: int
    author: str
    at: datetime
    body: str


@dataclass(frozen=True)
class Pull:
    """Everything the reader keeps of one pull request (one page of comments and checks)."""

    number: int
    title: str
    author: str
    draft: bool
    labels: tuple[str, ...]
    state: str
    base: str
    head: str
    head_sha: str
    base_sha: str
    merged_by: str | None
    created_at: datetime
    updated_at: datetime
    merged_at: datetime | None
    closed_at: datetime | None
    review_decision: str | None
    mergeable: str
    rollup: str | None
    comment_count: int
    comments: tuple[Comment, ...]
    comments_cursor: str | None
    checks: tuple[Check, ...]
    checks_cursor: str | None
    changed_files: int | None = None
    """GitHub's `changedFiles`: the number of files of the diff from the merge base with the base branch to
    `head_sha`, of the same answer (`hub.core_pull.changed_files`); `parse_pull` always sets it, None only for a pull
    request built without it, which the coordinator reads as unknown (`coordinator.machine.Facts.unchanged`)."""
    node_id: str | None = None
    """GitHub's node ID of the pull request (`id`), kept in `hub.core_pull.node_id` for the hub's own Ready write
    (`agent_hub.prflow.ready`, WP-29b): the writer reads no node ID of its own (E-93). None when GitHub's answer names
    none in GitHub's form (an older answer, a test's)."""
    github_id: int | None = None
    """GitHub's database ID of the pull request (`fullDatabaseId`, which a delivery names `id`), kept in
    `hub.core_pull.github_id`: the one a task's creation or adoption reports (`hub.core_pull_task.pull_id`), so a
    release of the task holds for no other pull request of the number (`automerge.mergerules.TASK_RELEASE`). None when
    the answer names none."""


NODE_ID_RE = re.compile(r"[A-Za-z0-9_=+/-]{1,128}")
"""The form of a node ID as GitHub answers it (the CHECK of `hub.core_pull.node_id`)."""


def node_id_in(node: Any, name: str) -> str | None:
    """The node ID GitHub's object `node` names as `name`; None without one in GitHub's form."""
    found = node.get(name) if isinstance(node, Mapping) else None
    return found if isinstance(found, str) and NODE_ID_RE.fullmatch(found) else None


def _full_id(node: Any) -> int | None:
    """GitHub's `fullDatabaseId`, GraphQL's `BigInt` as a decimal text; None without one a `bigint` column keeps."""
    found = node.get("fullDatabaseId") if isinstance(node, Mapping) else None
    if not isinstance(found, str) or _BIG_INT.fullmatch(found) is None:
        return None
    return int(found) if int(found) <= GITHUB_ID_MAX else None


def _state(node: Any) -> str:
    state = _text(node, "state")
    if state == "OPEN":
        return "open"
    return "merged" if _bool(node, "merged") else "closed"


def _comments(node: Any, asked: bool) -> tuple[tuple[Comment, ...], str | None]:
    """The page of comments; none when it was not asked (GraphQL leaves a field out that `@include` did not take)."""
    if not asked:
        return (), None
    found = _get(node, "allComments")
    if found is None:
        return (), None
    info = _get(found, "pageInfo")
    comments = tuple(
        Comment(
            _id(item, "databaseId"),
            _login(item, "author") or GHOST,
            _time(item, "createdAt"),
            _optional_text(item, "body") or "",
        )
        for item in _list(found, "nodes")
    )
    return comments, _optional_text(info, "endCursor") if _bool(info, "hasNextPage") else None


def _contexts(node: Any, asked: bool) -> tuple[tuple[Check, ...], str | None]:
    """The page of the head's check contexts; none when it was not asked, as `_comments`."""
    if not asked:
        return (), None
    found = _get(node, "head")
    if found is None:
        return (), None
    commits = _list(found, "nodes")
    rollup = None if not commits else _get(commits[0], "commit", "statusCheckRollup")
    if rollup is None:
        return (), None
    contexts = _get(rollup, "contexts")
    info = _get(contexts, "pageInfo")
    checks = tuple(parse_checks(_list(contexts, "nodes")))
    return checks, _optional_text(info, "endCursor") if _bool(info, "hasNextPage") else None


def _review_decision(node: Any) -> str | None:
    found = _optional_text(node, "reviewDecision")
    return found if found in REVIEW_DECISIONS else None


def parse_pull(node: Any, *, comments: bool = True, contexts: bool = True) -> Pull:
    """One pull request of `PULL_QUERY` (module docstring), asked with `withComments` = `comments` and
    `withContexts` = `contexts`. GraphQL leaves a field out of the answer whose `@include` was false, so a list that
    was not asked is not parsed (no items, no cursor); a list that was asked and is missing makes the answer invalid."""
    page_comments, comments_cursor = _comments(node, comments)
    checks, checks_cursor = _contexts(node, contexts)
    labels = tuple(_cut(_text(label, "name"), 255) for label in _list(node, "labels", "nodes"))
    return Pull(
        number=_id(node, "number", top=NUMBER_MAX),
        title=_text(node, "title")[:MAX_TITLE_CHARS],
        author=_login(node, "author") or GHOST,
        draft=_bool(node, "isDraft"),
        labels=labels,
        state=_state(node),
        base=_name(node, "baseRefName"),
        head=_name(node, "headRefName"),
        head_sha=_sha(node, "headRefOid"),
        base_sha=_sha(node, "baseRefOid"),
        merged_by=_login(node, "mergedBy"),
        created_at=_time(node, "createdAt"),
        updated_at=_time(node, "updatedAt"),
        merged_at=_optional_time(node, "mergedAt"),
        closed_at=_optional_time(node, "closedAt"),
        review_decision=_review_decision(node),
        mergeable=_text(node, "mergeable"),
        rollup=_rollup(node),
        comment_count=_count(node, "comments", "totalCount"),
        comments=page_comments,
        comments_cursor=comments_cursor,
        checks=checks,
        checks_cursor=checks_cursor,
        changed_files=_count(node, "changedFiles"),
        node_id=node_id_in(node, "id"),
        github_id=_full_id(node),
    )


LIVES_QUERY = """query Lives($owner: String!, $name: String!, $cursor: String) {
  rateLimit { remaining resetAt }
  repository(owner: $owner, name: $name) {
    databaseId
    pullRequests(first: 100, after: $cursor, orderBy: { field: UPDATED_AT, direction: DESC }) {
      pageInfo { hasNextPage endCursor }
      nodes {
        number title state createdAt updatedAt closedAt baseRefName headRefName
        timelineItems(last: 100, itemTypes: [CLOSED_EVENT, MERGED_EVENT, REOPENED_EVENT]) {
          pageInfo { hasPreviousPage startCursor }
          nodes {
            __typename
            ... on ClosedEvent { createdAt }
            ... on MergedEvent { createdAt }
            ... on ReopenedEvent { createdAt }
          }
        }
      }
    }
  }
}"""
LIFE_QUERY = """query Life($owner: String!, $name: String!, $number: Int!, $cursor: String!) {
  rateLimit { remaining resetAt }
  repository(owner: $owner, name: $name) {
    databaseId
    pullRequest(number: $number) {
      timelineItems(last: 100, before: $cursor, itemTypes: [CLOSED_EVENT, MERGED_EVENT, REOPENED_EVENT]) {
        pageInfo { hasPreviousPage startCursor }
        nodes {
          __typename
          ... on ClosedEvent { createdAt }
          ... on MergedEvent { createdAt }
          ... on ReopenedEvent { createdAt }
        }
      }
    }
  }
}"""
"""The events of one pull request before the ones `LIVES_QUERY` or this query answered (`Life.older`)."""
REOPENED = "ReopenedEvent"


Events = tuple[tuple[datetime, str], ...]
"""The times and GitHub's types of events that closed, merged or reopened a pull request."""


@dataclass(frozen=True)
class Life:
    """A pull request with the events GitHub answered of it so far."""

    number: int
    title: str
    created_at: datetime
    updated_at: datetime
    ended_at: datetime | None
    """`closedAt` of one that is not open."""
    base: str
    head: str
    events: Events
    older: str | None
    """The cursor of the events before these (`LIFE_QUERY`), None when there are none."""

    def reaches(self, since: datetime) -> bool:
        """Whether no event since `since` is missing: GitHub answers 100 at a time, the newest first."""
        return self.older is None or min((at for at, _kind in self.events), default=since) < since

    @property
    def spans(self) -> tuple[tuple[datetime, ...], tuple[datetime, ...]]:
        """When it was open: its creation and each reopening, and the end of each of these times, one fewer while it is
        open. Its present state decides over events that contradict it: an open one was not closed last, and one that is
        not open ended at `ended_at`, the time the hub's own row has as well, whatever its last event says."""
        opened, closed = [self.created_at], list[datetime]()
        for at, kind in sorted(self.events, key=lambda event: event[0]):
            running = len(opened) > len(closed)
            if kind == REOPENED and not running:
                opened.append(at)
            elif kind != REOPENED and running:
                closed.append(max(at, opened[-1]))
        del closed[len(opened) - 1 :]
        if self.ended_at is not None:
            closed.append(max(self.ended_at, opened[-1]))
        return tuple(opened), tuple(closed)


def _events(node: Any) -> tuple[Events, str | None]:
    """The events of one answer and the cursor of the ones before them."""
    items = _get(node, "timelineItems")
    info = _get(items, "pageInfo")
    older = _text(info, "startCursor") if _bool(info, "hasPreviousPage") else None
    return tuple((_time(item, "createdAt"), _text(item, "__typename")) for item in _list(items, "nodes")), older


def _life(node: Any) -> Life:
    events, older = _events(node)
    return Life(
        number=_id(node, "number", top=NUMBER_MAX),
        title=_text(node, "title")[:MAX_TITLE_CHARS],
        created_at=_time(node, "createdAt"),
        updated_at=_time(node, "updatedAt"),
        ended_at=None if _text(node, "state") == "OPEN" else _time(node, "closedAt"),
        base=_text(node, "baseRefName"),
        head=_text(node, "headRefName"),
        events=events,
        older=older,
    )


def with_older(life: Life, answer: GraphQLAnswer) -> Life:
    """`life` with the events of an answer of `LIFE_QUERY` before its own."""
    node = pull_of(answer)
    if node is None:
        raise AnswerInvalid("pullRequest")
    events, older = _events(node)
    return replace(life, events=events + life.events, older=older)


def parse_lives(answer: GraphQLAnswer) -> tuple[tuple[Life, ...], str | None]:
    """One page of `LIVES_QUERY`, the pull request changed last first, and the cursor of the next page, None on the last
    one; `repository` must be present, as for `parse_page`."""
    pulls = _get(answer.data, "repository", "pullRequests")
    info = _get(pulls, "pageInfo")
    cursor = _optional_text(info, "endCursor") if _bool(info, "hasNextPage") else None
    return tuple(_life(node) for node in _list(pulls, "nodes")), cursor


def lives_repository(answer: GraphQLAnswer) -> int:
    """GitHub's ID of the repository whose page `answer` is: a name can be another repository's by now (#4914)."""
    return _id(_get(answer.data, "repository"), "databaseId")


def pull_of(answer: GraphQLAnswer) -> Any:
    """The `pullRequest` node of a `PULL_QUERY` answer, None when GitHub has no such pull request or repository."""
    repository = _get(answer.data, "repository")
    return None if repository is None else _get(repository, "pullRequest")


def repository_error(answer: GraphQLAnswer) -> str | None:
    """The read error of a repository GitHub did not answer (ADR-1137 section 2): `not_installed` for `NOT_FOUND` on
    its path, `forbidden` for `FORBIDDEN`; None while it answered."""
    if _get(answer.data, "repository") is not None:
        return None
    types = {issue.type for issue in answer.issues if issue.path[:1] == ("repository",)}
    if "FORBIDDEN" in types:
        return "forbidden"
    if "NOT_FOUND" in types:
        return "not_installed"
    raise AnswerInvalid("repository")


def variables(owner: str, name: str, **values: Any) -> Mapping[str, Any]:
    return {"owner": owner, "name": name, **values}
