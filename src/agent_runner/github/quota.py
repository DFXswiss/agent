"""The request quota of GitHub accounts in the runner (HOT-52, ADR of HOT-52).

GitHub counts every REST request of an account against 5 000 per hour (`core`), GraphQL apart (`graphql`). On
2026-12-01 every session of the device worked through one account and its `core` quota was used up within the hour:
every GitHub step of every task failed. This module measures what uses the quota, keeps what GitHub already sent so it
is never asked twice, and tells the pipeline how long a step has to wait.

**Budgets** (`Budget`, one per account and resource in `client.RateGate`): limit, remaining and reset as GitHub's last
answer of that resource named them (`x-ratelimit-limit`, `-remaining`, `-reset`, `-resource`), and `blocked_until` while
the resource is used up. A budget is `low` below the floor of background work (the hub's, else `RESERVE_SHARE`: 40 %
since ADR-1051, 30 % since ADR-798, 20 % before): background work (the conflict watch) waits then, so steps a person
waits for keep the rest.

**Meter** (`Meter`, one per daemon): every request by the type of work that made it (`CALLER`: the operation type,
`keeper`, `outcomes` or `auto_merge`, else `other`), its endpoint (`endpoint_of`:
the path with names, numbers and SHAs replaced, a bounded set) and its outcome - `counted` (GitHub counted it),
`not_modified` (a conditional request answered `304`, which GitHub does not count), `cached` (an object named by its
SHA, answered from `ResponseCache` without a request), `fresh` (a fresh answer, below), `coalesced` (the answer of the
same read on its way, below) or `batched` (a read of a background round answered from the round's GraphQL query,
endpoint `POST /graphql`; `pullbatch`, ADR-809 section 3) - and the counted requests per session. The monitoring
textfile shows them (`agent_runner_github_requests_total`, `agent_runner_github_session_requests_total`,
`agent_runner_github_rate_remaining`, `agent_runner_github_rate_limit`,
`agent_runner_github_rate_reset_timestamp_seconds`). Every request a `GitHubClient` sends that GitHub answers, but a
`304` - `request`, the GraphQL reads, `web_form`, a `download` and a Git fetch (`upload_pack`) - is also counted by its
type of work and whether the owner of its repository has live webhooks (`Meter.owners`, `owner_of`,
`ResponseCache.hooked`; `agent_runner_github_owner_requests_total`, ADR-2032 S0). That split by the owner's hook is not
figure F11 of the plan, which counts by the anchor's scope a device does not hold: `yes` also holds reads for
repositories of hooked owners outside the scope, and `no` also holds reads for listed repositories whose owner has no
live hook; the split by the scope is measured on the hub with S11. Not there: a request without an answer, and what
sends without a `GitHubClient` - the anonymous Git fetch of an external build rule's remotes (`central.external.Git`),
the installer's downloads and a session's `web.request`.

**Response cache** (`ResponseCache`, one per daemon, least recently used out first): the answers of `GET` requests by
token and URL. An answer of an object named by its SHA (`git/blobs`, `git/trees`, `git/commits`, `commits/<sha>`, a
comparison of two SHAs) never changes and is answered from the cache without a request; any other answer with an `ETag`
is asked again with `If-None-Match`, and GitHub's `304` (not counted) is answered with the cached data. The two kinds
have a bound of their own (`OBJECT_BYTES`, `CACHE_BYTES`), and the objects are kept compressed (`pack`): the recursive
listing of a repository of 38 000 entries is 10 MB as GitHub sends it and 1.5 MB compressed. In one common bound of
256 MiB, 25 such listings - every commit and every merge brings new ones - drove out every blob, comparison and `ETag`
within minutes, and GitHub was asked and counted again for all of them (2026-12-26, ADR-370 addendum of that day). The
cache lives in the daemon's memory, across operations and sessions, and never on the disk: a runner device keeps
nothing of an ended VM (KONZEPT E-96). `commits` holds the commits the daemon has seen in GitHub's answers, so a full
SHA of one of them needs no request to be resolved (`objects.commit_sha`). The key is a
digest of the token, never the token, so an answer is only ever given to the token GitHub gave it to - except that the
installation tokens of a GitHub App share one key per installation, repository and permission set
(`installation_key`, ADR-809 section 1): GitHub renews them every hour, and each new token reaches exactly what the
one before reached. What carries over to the next token is what needs no request - objects named by their SHA, fresh
answers and reads on their way; GitHub's `ETag` follows the token, so the first conditional read of a
new token is counted (`200`) and keeps the new `ETag`. Every operation type of an App reads a repository with the one
read token of its installation and repository (`app.AppTokens.reader`), so all of them share one such key, one
`ETag` per answer and one fresh window. The repository's answer of an App is fresh whatever its `push` says (`keeps`
with `app`): an App writes what its installation grants (`fork.app_writes_itself`).

**Budget scheduler** (ADR-798 section 3, ADR-1051 section 3, `Budget.hold`, asked by the client before every
request): every request has a lane - `write` (every write method, every request of an operation type that writes,
`WRITE_KINDS`, and every further request of a step that sent a write to a repository or a GraphQL mutation, not the
mint of an App token: a step that began writing finishes), `background` (the types of work of `BACKGROUND_KINDS`:
nobody waits for them at the moment) or `read` (a step a person waits for). Writes go but below the floor the hub names
for them (`write`, ADR-1051 addendum of 2027-01-02: the rest of an installation's budget is kept for what the hub's
merges and Readies wait for), where only a step that sent a write already goes on. Without that floor a write is sent
once even while this daemon's rate gate is closed (`client.GitHubClient._gate_wait`): GitHub, not a daemon's possibly
old word, refuses it. Reads and background work wait below their floor (`Budget.basis`): the hub's while its shared view
holds, else `FLOOR_READ` (15 %, the write reserve) and `RESERVE_SHARE` (40 %) of the limit. Below
`FAIR_FROM` (50 %), and only while the budget is used faster than its window passes (`Budget.behind`: less of it left
than of the hour), a session that spent more than its even part of the window (`Budget.fair`: the limit without the
write reserve, split between the sessions of every daemon that spent a read of their own in it - neither background
work done for a session nor a write is counted) waits, so one busy session cannot use up what the others need - and,
while the hub's view names it, only below the hub's floor of the fair share (`fair`: the read floor plus the reads'
own demand until the reset; ADR-1051 addendum of 2026-12-23): above it that demand is covered, and no session waits
for another one, however front-loaded the window's use was. A held request fails `rate_limited` with the seconds to
its next check, never past the reset (for the fair share: until the budget is on pace again, and below the hub's
`fair` at most until its view runs out; below a floor of the hub: at most until the hub's view that named the floor
runs out, since the hub decides its floors anew every few seconds and they fall with the time left; below the daemon's
own floor: at most `OWN_FLOOR_RECHECK_S`, since the next report may bring a view; `Budget.recheck`), counts as a hold
of its lane (`Budget.waited`) and writes them into the step's note: the pipeline holds or waits the step and goes on by
itself at that time - the scheduler admits it then or holds it again -, the conflict watch skips the link this round.

**Shared view** (ADR-1051 section 2, `Shared`, `github.budgets`): every central executor counts against the same
budget of an identity, but each daemon sees only GitHub's answers to its own requests. Each daemon reports its budgets
to the hub every few seconds (limit, remaining, reset, the counted requests, holds and sessions); the hub merges the
reports of all daemons into one view per identity and resource - the window of the word GitHub gave last (among
equally new words the earliest reset) and the limit and remaining of its word with the most used win, the sessions
of all daemons count for the fair share - and answers it with the floors it decided for each lane. GitHub keeps two
overlapping windows of one budget (observed, not documented by GitHub), both count the same calls, and its answers name
either in turn; the one that binds is the one with the most used, so a daemon keeps the word of a window that has not
ended against a word of the other window that shows less used (`Budget.note`). The scheduler goes
by whichever of GitHub's last word and that view shows the most used, its limit and remaining together, and by the
reset, the floors and the sessions of that one's window (`Budget.basis`, the one place that decides them: the lower
remaining while the limits agree; a word of another window than the view's, heard after the report, gets the view's
floors of a window from its start until the view runs out). Without a view that holds - the hub out of reach, an
organization's own device - the daemon goes by its own word and the floors above: nothing waits for the hub.

**Fresh answers** (ADR-798 section 4, `fresh_for`): a kept answer of the repository itself (`GET /repos/{r}`, every
pre-check reads it; GitHub changes it with every push to any branch, so in an active repository its `ETag` hardly ever
matches) is given again without asking for `FRESH_REPO_S`, the check runs and the combined status of a commit named by
its SHA for `FRESH_CHECKS_S` (sessions waiting for CI ask for them every few seconds, and they change with every job).
Any write of this daemon to the repository ends that at once (`ResponseCache.written`); the reads of a merge's gates
(`github.merge`, an auto-merge attempt) always ask (`UNFRESH_KINDS`). The meter counts such an answer as `fresh`.
The repository's own answer is the exception to both endings (`REPO_SCOPE`; measured on 2026-12-23: 1 672 counted
`GET /repos/{r}` in three hours, ended by pushes): its readers take from it only what a push or a write of content
never changes - `permissions`, `default_branch`, `private`, `fork`, `parent.full_name`, `allow_forking`, `html_url`,
`full_name`, `owner.login` -, so a `push` event and a write of content (`CONTENT_WRITES`) leave it fresh within its
window, while every other write to the repository (its settings, a fork, a transfer, collaborators) and an event about
its settings (`SETTINGS_EVENTS`, should the feed bring one) end it. The answers about checks end exactly as before.
The one field a push changes in a reader's eyes is the `default_branch` of an empty repository: GitHub makes the first
branch pushed its default branch, by the task's own `POST .../git/refs` or by a person's push, and the pre-check of
`github.push` under the merge rules decides on it (`merge.py`). So the answer of an empty repository is never fresh
(`keeps`: `size` no int above 0, an App's answer too); once it holds a branch, its default branch changes only by a
settings write or a rename, which end the answer.

**One request for the same read** (`Flights`, ADR-798 section 4): while a `GET` is on its way, the same read of the
same token (another session waiting for the same checks, the conflict watch and a session reading the same pull request)
waits for its answer instead of asking again; the meter counts it as `coalesced`. A failed read gives nothing to the
callers that joined it: each asks itself.

**Notes** (`NOTE`): the pipeline sets a fresh `Note` around a pre-check and an executor; the client writes into it how
long a request waits whenever it refuses or GitHub refuses a request for the rate limit (`noted`): until the reset, or
below a floor of the hub until its view runs out, or below the daemon's own floor at most `OWN_FLOOR_RECHECK_S`
(`Budget.recheck`). The pipeline then holds the operation for that
long instead of failing it and checks it again (`operations.pipeline`). A request that
found GitHub unreachable or answering with a server error marks the note `transient` (`unavailable`): a pre-check that
failed on it is held and checked again shortly instead of being rejected.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import math
import re
import zlib
from collections import OrderedDict
from collections.abc import Mapping
from contextvars import ContextVar
from dataclasses import dataclass, field, replace
from typing import Any

from agent_runner.github import gitobj

RESERVE_SHARE = 0.4
"""Below this share of its limit a budget is `low`: background work waits (ADR-798 section 3; 40 % since ADR-1051).
The hub's shared view names its own floors (`Shared.floors`); this share is the floor while the daemon has none."""
FLOOR_READ = 0.15
"""Below this share reads a person waits for wait too; the rest belongs to writes (ADR-798 section 3; 15 %, the write
reserve of ADR-1051, while the daemon has no shared view of the hub)."""
FAIR_FROM = 0.5
"""Below this share, while the budget is behind its window, a session that spent more than its even part of the window
waits (`Budget.fair`, `Budget.behind`) - while the hub names a floor of the fair share, only below that floor too
(`Budget.hold`)."""
WINDOW_S = 3600.0
"""GitHub's window of a primary rate limit."""
DEFAULT_WAIT_S = 60.0
"""The wait when GitHub named no reset or `Retry-After`: of a held request, and of the client's refusals
(`client.DEFAULT_RETRY_AFTER_S` is this value)."""
OWN_FLOOR_RECHECK_S = 60.0
"""The longest hold below the daemon's own floors (`Budget.recheck`): as long as a view of the hub holds
(`agent_hub.github_budgets.view.VALID_FOR_S`), since the daemon reports every few seconds and the next answer may bring
a view with lower floors."""
WRITES = frozenset({"POST", "PATCH", "PUT", "DELETE"})
BACKGROUND_KINDS = frozenset({"keeper", "outcomes", "auto_merge"})
"""Types of work nobody waits for at the moment (`CALLER`): `keeper`, the name the conflict watch kept from an older
runner's branch keeper (the moved-target check, which used it too, runs on the hub since ADR-1316 P9b,
`agent_hub.movedtarget`), the reads of the pull requests' outcome, and the
auto-merge facts of the conflict watch's rounds (`auto_merge`, `github.automerge.KIND`; incident of 2026-12-15: they
ran as `other` in the read lane); a device carries out no auto-merge attempt any more (RG-04, WP-29a). Not the CI
controller's polls (`ci`, ADR-1051 addendum of 2026-12-15): a person waits for every check they start, and the
background floor - the reads' whole demand of the hour above the write reserve - held them for 25 minutes on 2026-12-15
while GitHub had 5 490 of 7 850 left; they are reads."""
WRITE_KINDS = frozenset(
    {
        "github.ci_dispatch",
        "github.ci_ready",
        "github.comment",
        "github.commit",
        "github.create_branch",
        "github.create_issue",
        "github.create_pull_request",
        "github.merge",
        "github.merge_base",
        "github.push",
        "github.rebase",
        "github.rerun",
        "github.update_issue",
        "github.update_pull_request",
        "github.workflow_dispatch",
    }
)
"""Operation types that write to GitHub (ADR-1051 section 3): every request of theirs is in the write lane from the
first one, so a comment's guard reads or a push's pre-check reads never hold the write a person waits for. With them
the hub's orders a device carries out for a finished pull request (`automerge.DISPATCH_TYPE`, set as the caller by
`automerge.dispatch`): its reads of the head are the pre-checks of the start of the light checks (incident of
2026-12-22: in the read lane, a held read lost the hub's order of the head). `github.ci_ready` was the type of the
device's Ready, which WP-29b of ADR-1932 removed (the hub marks a draft ready itself, `agent_hub.prflow.ready`); it
stays in the write lane, so the lanes of ADR-1051's addendum are unchanged."""
LANES = ("write", "read", "background")
UNFRESH_KINDS = frozenset({"github.merge"})
"""Types whose reads always ask GitHub (`fresh_for`): the gates of a merge read the checks as they are now - those of
`github.merge` (a device carries out no auto-merge attempt any more, RG-04)."""
FRESH_REPO_S = 300.0
FRESH_CHECKS_S = 60.0
FRESH_LIVE_S = 600.0
"""The fresh window of the repository and of the checks of a commit while GitHub's webhooks of the repository's owner
are live (ADR-798 A1.4): every event that can change such an answer ends it (a check run, check suite, workflow run or
status of the commit its checks; the repository's own answer only an event about its settings, which the feed does not
bring today, so for that answer the window is the bound), so the window is only the slow fallback for a delivery that
never came."""
REPO_SCOPE = "repo"
"""The scope of the repository's own answer (`scope_of`, module docstring "Fresh answers"): ended by a write that is no
write of content and by an event about the repository's settings, never by a push."""
CONTENT_WRITES = frozenset(
    {
        "git",
        "pulls",
        "issues",
        "merges",
        "merge-upstream",
        "statuses",
        "check-runs",
        "check-suites",
        "actions",
        "contents",
    }
)
"""The first path segments below `/repos/{r}` of writes that change the repository's content, branches, pull requests,
issues or checks and none of the fields its own answer's readers take (module docstring, "Fresh answers"); every other
write to the repository ends that answer."""
CACHE_BYTES = 256 * 1024 * 1024
"""The bound of the kept answers that may change (`ResponseCache.entries`)."""
OBJECT_BYTES = 256 * 1024 * 1024
"""The bound of the kept objects named by their SHA, as compressed (`ResponseCache.objects`)."""
CACHE_ENTRY_BYTES = 32 * 1024 * 1024
PACK_BYTES = 1024
"""An object of fewer bytes is kept as it came (`pack`): compressing it saves nothing worth a step."""
COMMITS_KEPT = 100_000
"""The commits the response cache remembers by name (`ResponseCache.commits`)."""
GRAPH_KEPT = 200_000
"""The most commits of all commit graphs together (`ResponseCache.graph`)."""
ABSENT_KEPT = 1_000
"""Paths GitHub did not find, kept at most (`ResponseCache.absent`)."""
RIGHTS_KEPT = 10_000
"""GitHub's answers to the reads the hub's mirror replaces, kept at most (`ResponseCache.rights`)."""
EVENT_KEYS = 100_000
"""Repositories and scopes whose event generation the response cache counts (`ResponseCache.touch`)."""
SESSIONS_KEPT = 2000
"""Sessions the meter keeps counts of (the oldest are dropped beyond)."""
OUTCOMES = ("counted", "not_modified", "cached", "fresh", "coalesced", "batched")
RESOURCES = ("core", "graphql", "search", "code_search")
SHA_RE = gitobj.OID_RE
_IMMUTABLE_RE = re.compile(rf"^/repos/[^/]+/[^/]+/(git/(blobs|trees|commits)|commits)/{gitobj.OID}$")
_CONTENTS_RE = re.compile(r"^/repos/[^/]+/[^/]+/contents(/[^?#]*)?$")
_COMPARE_RE = re.compile(rf"^/repos/[^/]+/[^/]+/compare/{gitobj.OID}\.\.\.{gitobj.OID}$")
_REPO_RE = re.compile(r"^/repos/[^/]+/[^/]+")
_REPO_ONLY_RE = re.compile(r"^/repos/[^/]+/[^/]+$")
_CHECKS_RE = re.compile(rf"^/repos/[^/]+/[^/]+/commits/({gitobj.OID})/(check-runs|status)$")
WORDS = frozenset(
    {
        "blobs",
        "branches",
        "check-runs",
        "comments",
        "commits",
        "compare",
        "files",
        "forks",
        "git",
        "graphql",
        "heads",
        "installations",
        "issues",
        "labels",  # the label `ci` of `comments.add_label`, named in a refusal (`ops.refused_text`)
        "merge",
        "merge-upstream",
        "pulls",
        "ref",
        "refs",
        "repos",
        "repositories",
        "reviews",
        "ssh_signing_keys",
        "status",
        "statuses",
        "tarball",
        "trees",
        "user",
    }
)
"""Path segments the endpoint keeps; every other segment is a name, number or SHA (`*`)."""


def endpoint_of(method: str, path: str) -> str:
    """`METHOD /repos/{r}/git/blobs/*`: the path of a request with the repository and every segment outside `WORDS`
    replaced, so the meter's labels stay a small, fixed set and never carry a name."""
    rest = _REPO_RE.sub("", path, count=1)
    prefix = "/repos/{r}" if rest != path else ""
    parts = [part if part in WORDS else "*" for part in rest.split("/") if part]
    return f"{method} {prefix}{'/' if parts else ''}{'/'.join(parts)}" if prefix or parts else f"{method} /"


UNKNOWN_OWNER = "unknown"
_OWNER_RE = re.compile(r"^/repos/([^/]+)/")


def owner_of(relative: str, content: bytes) -> str | None:
    """The owner of a request's repository in lower case (`Meter.owners`): of a REST path `/repos/{owner}/...`, or of
    a GraphQL query (`/graphql`) the variable `owner` of its body, as the background rounds' batches name it
    (`pullbatch`); None for any other request."""
    found = _OWNER_RE.match(relative)
    if found is not None:
        return found.group(1).lower()
    if not relative.endswith("/graphql"):
        return None
    try:
        variables = json.loads(content).get("variables")
    except (ValueError, AttributeError, RecursionError):
        return None
    owner = variables.get("owner") if isinstance(variables, dict) else None
    return owner.lower() if isinstance(owner, str) and owner else None


def immutable(method: str, path: str, params: Mapping[str, Any] | None) -> bool:
    """A `GET` of an object named by its SHA (module docstring); `recursive` is the only query it may carry. Also the
    contents of a path at a commit named by its SHA (`contents/<path>?ref=<sha>`, the only query) and the comparison
    of two commits named by their SHAs (`compare/<sha>...<sha>`, no query): the A38 guard's reads of `REVIEW.md` and
    `CONTRIBUTING.md` at the base and of its compares (`a38.GuardApi`), which never change either."""
    if method != "GET":
        return False
    given = dict(params or {})
    if _IMMUTABLE_RE.match(path):
        return set(given) <= {"recursive"}
    if _CONTENTS_RE.match(path):
        ref = given.pop("ref", None)
        return not given and isinstance(ref, str) and bool(SHA_RE.fullmatch(ref))
    return not given and bool(_COMPARE_RE.match(path))


def token_key(token: str | None) -> str:
    """The digest that stands for a token in the cache (never the token itself)."""
    return "" if token is None else hashlib.sha256(token.encode("utf-8")).hexdigest()


def installation_key(app_id: int, installation: int, repository: str | None, permissions: Mapping[str, str]) -> str:
    """The digest that stands for every installation token of one App installation narrowed to the same repository
    and permissions (module docstring, "Response cache"; ADR-809 section 1): GitHub renews such a token every hour and
    the daemon mints a new one after a `401`, yet each of them reaches exactly what the others reached, so their kept
    answers are one cache. `repository` is the name without owner (None: not narrowed); its case is GitHub's own
    business, so it is compared in lower case. A token digest (`token_key`) is 64 hexadecimal digits, so the prefix
    keeps both kinds of key apart."""
    seed = json.dumps(
        [app_id, installation, None if repository is None else repository.lower(), sorted(permissions.items())],
        separators=(",", ":"),
    )
    return "installation:" + hashlib.sha256(seed.encode("utf-8")).hexdigest()


def app_gate(app_id: int) -> str:
    """The rate gate's key of an App's own JWT requests, `app:<numeric App ID>`: one key for the central executors
    (`ops.jwt_client`) and the CI controller (`ci.github.AppGitHub`), so the hub adds their requests up (ADR-1051)."""
    return f"app:{app_id}"


def installation_gate(installation: int) -> str:
    """The rate gate's key of an App installation's tokens, `installation:<numeric installation ID>`: one key for the
    central executors (`ops.app_client`) and the CI controller (`ci.github.AppGitHub`, ADR-1051)."""
    return f"installation:{installation}"


def lane_of(method: str, kind: str) -> str:
    """The lane of a request (module docstring, "Budget scheduler"): `write` for every write method and for every
    request of a step that already sent a write to a repository or a GraphQL mutation (`Note.wrote`, set by the client;
    the verification reads after a push, for example - not after the mint of an App token) and for every request of
    an operation type of `WRITE_KINDS` (ADR-1051), `background` for the work of `BACKGROUND_KINDS`, else `read` (a
    step a person waits for)."""
    note = NOTE.get()
    if method.upper() in WRITES or kind in WRITE_KINDS or (note is not None and note.wrote):
        return "write"
    return "background" if kind in BACKGROUND_KINDS else "read"


def repo_of(path: str) -> str | None:
    """`/repos/<owner>/<name>` of a request path in lower case (GitHub's names ignore case), None outside a
    repository."""
    match = _REPO_RE.match(path)
    return None if match is None else match.group(0).lower()


def fresh_for(method: str, path: str, kind: str, *, live: bool = False) -> float:
    """How long a kept answer of this read is given again without asking GitHub (module docstring, "Fresh answers"):
    `FRESH_REPO_S` for the repository itself, `FRESH_CHECKS_S` for the check runs and the combined status of a commit
    named by its SHA, both `FRESH_LIVE_S` while the webhooks of the repository's owner are `live` (ADR-798 A1); 0 for
    everything else - a pull request too, whose `mergeable_state` changes with every check or status of its head and
    no event names it reliably -, for writes and for the types of `UNFRESH_KINDS`."""
    if method.upper() != "GET" or kind in UNFRESH_KINDS:
        return 0.0
    if _REPO_ONLY_RE.match(path):
        return FRESH_LIVE_S if live else FRESH_REPO_S
    if _CHECKS_RE.match(path):
        return FRESH_LIVE_S if live else FRESH_CHECKS_S
    return 0.0


def scope_of(path: str) -> str | None:
    """What an event ends of a kept answer beside its whole repository (ADR-798 A1.4): `sha:<sha>` for the check
    runs and the status of a commit, `REPO_SCOPE` for the repository's own answer (which a push does not end), None for
    anything else."""
    if _REPO_ONLY_RE.match(path):
        return REPO_SCOPE
    found = _CHECKS_RE.match(path)
    return None if found is None else f"sha:{found.group(1).lower()}"


def content_write(path: str) -> bool:
    """A write below `/repos/{r}` whose first segment is one of `CONTENT_WRITES`: it leaves the repository's own answer
    fresh (module docstring, "Fresh answers"); False for every other write, the repository itself included."""
    rest = _REPO_RE.sub("", path, count=1)
    if rest == path:
        return False
    parts = [part for part in rest.split("?", 1)[0].split("/") if part]
    return bool(parts) and parts[0] in CONTENT_WRITES


def keeps(path: str, raw: bytes, *, app: bool = False) -> bool:
    """Whether a kept answer may be fresh at all: the repository's answer only while it grants push - a person may grant
    the right after `repo_read_only`, and the next pre-check must see it at once (Review 2 of ADR-798). An `app`
    client's whatever its `push`: an App writes what its installation grants, never by the answer's `push`
    (`fork.app_writes_itself`), and its read token holds no `contents: write`. The answer of an empty repository (its
    `size` no int above 0) is never fresh, for an `app` client as well: its first branch pushed - by the task's own
    `POST .../git/refs`, a write of content, or by a person's push - becomes its `default_branch` (module docstring,
    "Fresh answers"); a `size` that lags at 0 after the first push only costs a read."""
    if not _REPO_ONLY_RE.match(path):
        return True
    try:
        found = json.loads(raw)
    except ValueError:
        return False
    if not isinstance(found, dict):
        return False
    size = found.get("size")
    if not isinstance(size, int) or isinstance(size, bool) or size <= 0:
        return False
    if app:
        return True
    permissions = found.get("permissions")
    return isinstance(permissions, dict) and permissions.get("push") is True


@dataclass
class Shared:
    """The hub's view of one budget across every daemon of its identity (module docstring, "Shared view"; ADR-1051
    section 2): GitHub's `limit` and `remaining` of the word with the most used and the `reset` of the window of the
    word GitHub gave last (among equally new words the earliest) any daemon reported, the `sessions` of all daemons
    that spent a read of their own in it (neither background work nor writes count), the remaining below which each
    lane waits (`floors`, `read` and `background`) and, from a hub that names them, below which the fair share holds a
    session over its even part (`fair`; ADR-1051 addendum of 2026-12-23) and below which a write waits (`write`;
    addendum of 2027-01-02; without it a write never waits), and the floors of the
    window that follows the reset (`following`: held operations go on at the reset, all at once, before the next view
    arrives), whether the
    hub raised the low alarm (`low`), and the wall-clock time until which the view holds (`until`: the hub's
    `valid_for` after the answer arrived). `spent` is what this daemon counted in the view's window since the view
    arrived (`Budget.spend`): it is taken from `remaining`."""

    limit: int
    remaining: int
    reset: float
    sessions: int
    floors: dict[str, int]
    low: bool
    until: float
    following: dict[str, int] = field(default_factory=dict)
    spent: int = 0


@dataclass(frozen=True)
class Basis:
    """What the scheduler goes by at one moment, decided at one place (`Budget.basis`): GitHub's `limit`, `remaining`
    and `reset` of one window, the `floors` of that same window (`read`, `background` and, from the hub, `fair`), until
    when they hold (`until`: the end of the hub's view that named them; None for the daemon's own floors, held at most
    `OWN_FLOOR_RECHECK_S`) and the `sessions` the hub counted in that window (0 while the hub named none for it)."""

    limit: int
    remaining: int
    reset: float | None
    floors: dict[str, float]
    until: float | None = None
    sessions: int = 0


def _more_used(found: tuple[int, int, float | None], other: tuple[int, int, float | None]) -> bool:
    """`found` shows more used (`limit - remaining`) than `other`, or as much with a higher limit: a 304 counts nothing,
    so the first word after a raise shows the used of the last one before it (`Budget.basis`)."""
    used, theirs = found[0] - found[1], other[0] - other[1]
    return used > theirs or (used == theirs and found[0] > other[0])


def _scaled(floors: Mapping[str, int], limit: int, named: int) -> dict[str, int]:
    """The hub's `floors` for a view of limit `named`, scaled up to `limit` where that is higher and rounded up: the
    hub's floors grow with the limit at most in proportion (`Budget.basis`)."""
    scale = max(limit / named, 1.0)
    return {lane: math.ceil(floor * scale) for lane, floor in floors.items()}


@dataclass
class Budget:
    """GitHub's last word on one resource of one account of the window that binds (module docstring, `note`), the
    counted reads of each session per window, by the window's reset (`spent`, for the fair share), and the hub's view
    of the budget across every daemon (`shared`). `seen` is the wall-clock time of that word; `counted`, `held` and
    `longest` are the counted requests, the holds and the longest hold per lane since the last report to the hub
    (`drained`)."""

    limit: int | None = None
    remaining: int | None = None
    reset: float | None = None
    blocked_until: float = 0.0
    spent: dict[float | None, dict[str, int]] = field(default_factory=dict)
    shared: Shared | None = None
    seen: float | None = None
    counted: dict[str, int] = field(default_factory=dict)
    held: dict[str, int] = field(default_factory=dict)
    longest: dict[str, float] = field(default_factory=dict)
    calls: dict[tuple[str, str, str], int] = field(default_factory=dict)
    """The requests of this budget by type of work, endpoint and outcome since the last report that took them
    (`tally`, ADR-1914): the meter's labels, per identity and resource."""
    session_calls: dict[str, int] = field(default_factory=dict)
    """The counted requests of this budget per session since that report (at most `SESSIONS_KEPT`)."""
    floor_held: dict[str, tuple[int, str | None]] = field(default_factory=dict)
    """Per floor that held a request (`read`, `fair`, `background`): the minute of its last noted hold and, until the
    daemon logged them (`held_facts`), the facts of that hold (`_noted`) - one entry per floor, so it never grows."""

    def tally(self, endpoint: str, outcome: str) -> None:
        """One request of the running type of work (`CALLER`) for the next report (ADR-1914): counted by type,
        endpoint and outcome, and a counted one for its session."""
        kind, session = CALLER.get()
        key = (kind, endpoint, outcome)
        self.calls[key] = self.calls.get(key, 0) + 1
        if outcome != "counted" or session is None:
            return
        if session in self.session_calls or len(self.session_calls) < SESSIONS_KEPT:
            self.session_calls[session] = self.session_calls.get(session, 0) + 1

    def note(self, limit: int, remaining: int, reset: float | None, now: float) -> None:
        """GitHub's word `(limit, remaining, reset)` of an answer at `now`, kept as the budget's word unless the budget
        keeps a word of another window that has not ended and shows more used (`_more_used`). GitHub keeps two
        overlapping windows of one budget (observed, not documented by GitHub), both count the same calls, and its
        answers name either in turn; the one that binds is the one with the most used. A word of the same window, one
        without a reset, and any word once the kept one's window ended replace it as before, and so does a word of the
        other window that shows more used. A word not kept leaves `seen` with the kept word (its time)."""
        kept = self.reset
        other = kept is not None and reset is not None and reset != kept and kept > now
        if (
            other
            and self.limit is not None
            and self.remaining is not None
            and kept is not None
            and not _more_used((limit, remaining, reset), (self.limit, self.remaining, kept))
        ):
            return
        self.limit, self.remaining, self.reset, self.seen = limit, remaining, reset, now

    def drained_calls(self) -> tuple[dict[tuple[str, str, str], int], dict[str, int]]:
        """The requests by type, endpoint and outcome and the counted ones per session since the last report; they
        start again at 0."""
        found = (self.calls, self.session_calls)
        self.calls, self.session_calls = {}, {}
        return found

    def view(self, now: float) -> Shared | None:
        """The hub's view while it holds (`Shared.until`) and its window has not ended; None otherwise - the daemon
        then goes by GitHub's last word alone (ADR-1051: a hub out of reach never blocks a request)."""
        found = self.shared
        return found if found is not None and found.until > now and found.reset > now else None

    def basis(self, now: float) -> Basis | None:
        """The one place where the limit, the remaining, the reset and the floors the scheduler goes by are decided
        together, so they come from one window (module docstring, "Shared view"; ADR-1051 addendum of 2026-12-24).
        Of GitHub's last word to this daemon while its window has not ended and the hub's view while its window has
        not ended either (`view`; its remaining less what this daemon counted in it since), the one that shows the
        most used (`_more_used`, as the hub's `view.limit_and_remaining`: an App installation's limit can change within
        a window, and a word before the change must not lend its remaining to the new limit); while the limits agree
        the lower remaining. The view comes with its reset, floors, end and sessions, and so does a word of its window
        (the same reset, or none named), its floors scaled up to the word's limit where that is higher (`_scaled`). A
        word of another window - heard after the report, or after the view's reset
        while the view has not run out - has no floors of the hub yet: it gets the view's floors of a window from its
        start (`Shared.following`, the highest the hub's read floors reach for the rates it measured), each scaled up
        to the word's own limit where that is higher than the view's (the hub's floors grow with the limit at most in
        proportion), until that view runs out (`Basis.until`), and the next answer is the view of its window
        (`agent_hub.github_budgets.view.window_for`). Without a view that holds, or without following floors, the
        daemon's own floors. None while neither names a budget (the quota is full)."""
        local: tuple[int, int, float | None] | None = None
        limit, remaining, reset = self.limit, self.remaining, self.reset
        if limit is not None and remaining is not None and limit > 0 and (reset is None or reset > now):
            local = (limit, remaining, reset)
        shared = self.shared if self.shared is not None and self.shared.until > now and self.shared.limit > 0 else None
        found = self.view(now)
        if found is not None and found.limit > 0:
            viewed = (found.limit, max(found.remaining - found.spent, 0), found.reset)
            if local is None or _more_used(viewed, local):
                local = viewed
            if local[2] is None or local[2] == found.reset:  # the view's window: its floors, their end and its sessions
                floors = self._kept(local[0], _scaled(found.floors, local[0], found.limit))
                return Basis(local[0], local[1], found.reset, floors, found.until, found.sessions)
        if local is None or shared is None or not shared.following:  # the daemon's own floors
            return None if local is None else Basis(local[0], local[1], local[2], self._kept(local[0], None))
        following = _scaled(shared.following, local[0], shared.limit)
        return Basis(local[0], local[1], local[2], self._kept(local[0], following), shared.until)

    def current(self, now: float) -> tuple[int, int, float | None] | None:
        """`(limit, remaining, reset)` the scheduler goes by (`basis`); None while neither names a budget."""
        found = self.basis(now)
        return None if found is None else (found.limit, found.remaining, found.reset)

    def share(self, now: float) -> float | None:
        """The share of the limit that is left (`current`), None while GitHub named none or once the window it named
        has ended (the quota is full again then)."""
        found = self.current(now)
        return None if found is None else found[1] / found[0]

    @staticmethod
    def _kept(limit: int, named: Mapping[str, int] | None) -> dict[str, float]:
        """The floors as the scheduler compares them: the hub's `named` ones (`fair` and `write` only where it names
        them; the daemon has neither floor of its own, E-76: the hub decides them), else `FLOOR_READ` and
        `RESERVE_SHARE` of `limit`."""
        if named is None:
            return {"read": limit * FLOOR_READ, "background": limit * RESERVE_SHARE}
        kept = {"read": float(named.get("read", 0)), "background": float(named.get("background", 0))}
        return kept | {name: float(named[name]) for name in ("fair", "write") if name in named}

    def low(self, now: float) -> bool:
        """Below the floor of background work, or used up until a time that has not passed."""
        if self.blocked_until > now:
            return True
        found = self.basis(now)
        return found is not None and found.remaining < found.floors["background"]

    def spend(self, kind: str, session: str | None, lane: str = "read") -> None:
        """One counted request of `lane` and `session` in the window of the budget's word once the client noted its
        answer (`reset`, `note`: the answer's window, or the binding window kept against an answer of the other one,
        which counts the same calls): counted for the next report, taken from the hub's view of that window, and
        counted for the session in that window; a window that has ended by GitHub's last word (`seen`) is dropped, and
        so is what was counted without a reset once GitHub names one. Background work done for a session (`keeper`,
        `outcomes`) is not the session's own and is not counted for its fair share, and neither is a write: the fair
        share (`fair`) splits the limit without the write reserve between the sessions' reads, and the writes have
        a floor of their own (`hold`), so a session that commits, pushes or comments a lot does not lose its reads to
        its writes (incident of 2026-12-22)."""
        self.counted[lane] = self.counted.get(lane, 0) + 1
        if self.shared is not None and self.reset in (None, self.shared.reset):
            self.shared.spent += 1
        seen = self.seen or 0.0
        self.spent = {
            reset: found for reset, found in self.spent.items() if reset == self.reset or (reset or 0.0) > seen
        }
        if session is not None and kind not in BACKGROUND_KINDS and lane != "write":
            window = self.spent.setdefault(self.reset, {})
            window[session] = window.get(session, 0) + 1

    def waited(self, lane: str, seconds: float) -> None:
        """A request of `lane` was held for `seconds` (by the scheduler or GitHub's own 0), for the next report."""
        self.held[lane] = self.held.get(lane, 0) + 1
        self.longest[lane] = max(self.longest.get(lane, 0.0), seconds)

    def drained(self) -> tuple[dict[str, int], dict[str, int], dict[str, float]]:
        """The counted requests, holds and longest holds per lane since the last report; they start again at 0."""
        found = (self.counted, self.held, self.longest)
        self.counted, self.held, self.longest = {}, {}, {}
        return found

    def left(self, now: float) -> float:
        """The share of the window that is left (`WINDOW_S`; the whole window while no reset is named): of the window
        `basis` goes by."""
        found = self.basis(now)
        reset = self.reset if found is None else found.reset
        return 1.0 if reset is None else (reset - now) / WINDOW_S

    def behind(self, share: float, now: float) -> bool:
        """The budget is used faster than its window passes: less of it is left than of the window (`left`), so at
        this pace it ends before the reset."""
        return share < self.left(now)

    def fair(self, now: float | None = None) -> float:
        """A session's even part of the window `basis` goes by: the limit without the write reserve `FLOOR_READ`, split
        between the sessions that spent a read of their own in that window (`spend`: neither background work nor writes
        count) - on every daemon while the hub's view of that window holds (`Basis.sessions`)."""
        found = None if now is None else self.basis(now)
        sessions = max(len(self._spent(found)), 0 if found is None else found.sessions)
        limit = found.limit if found is not None else (self.limit or 0)
        return limit * (1 - FLOOR_READ) / max(sessions, 1)

    def _spent(self, found: Basis | None) -> dict[str, int]:
        """The counted reads per session of the window `found` goes by (without one, of GitHub's last word)."""
        return self.spent.get(self.reset if found is None else found.reset, {})

    def recheck(self, wait: float, now: float) -> float:
        """The wait of a request held below a floor (`hold`): at most until the hub's view that named the floors runs
        out (`Basis.until`) while they are the hub's - of its view's window, of the following one after its reset, or of
        a window from its start for a word of another window (`basis`) - and at most `OWN_FLOOR_RECHECK_S` while they
        are the daemon's own. The hub's floors fall with the time left in the window
        (the margin from 15 % to 5 % of the limit, the write lane's need until the reset), and the hub decides them anew
        every `NEXT_S` (ADR-1051 section 2), so a hold to the reset on one view of them could outlast them (incident
        of 2026-12-21). The daemon's own floors hold only while no view of the hub does (its start before the first
        answer, a hub out of reach, a budget the hub has no view of yet); the next report may bring a view with lower
        floors within seconds, so their hold no longer lasts to the reset either (Review 2 of #1906, defect 1). A
        short hold makes no busy loop: a held request sends nothing to GitHub, and the pipeline adds its own margin
        before it checks a held operation again (`operations.pipeline.QUOTA_MARGIN_S`; the minimum
        `QUOTA_MIN_WAIT_S` applies to a hold of a running step, not to the pre-check). Whose floors they are and how
        long they hold is decided with them (`basis`, `Basis.until`)."""
        found = self.basis(now)
        if found is None or found.until is None:
            return min(wait, OWN_FLOOR_RECHECK_S)
        return min(wait, found.until - now)

    def hold(self, lane: str, session: str | None, now: float) -> float | None:
        """How many seconds a request of `lane` and `session` waits (None: it goes now; module docstring, "Budget
        scheduler"): a write only below the hub's floor of it (below); background work below its floor; a read below
        its floor (`basis`), and below `FAIR_FROM` while the budget is `behind` its window and its session spent more
        than its even part (`fair`) - and, while the hub names a floor of the fair share (`floors`, `fair`), only
        below it: above it the reads' own demand until the reset is covered (ADR-1051 addendum of 2026-12-23).
        `behind` judges the use of every lane on a straight line, but a window's use is front-loaded (the
        operations held to the reset go on at once) and background work stops by itself at its floor, so a
        budget can be `behind` while the reads and writes are covered to the reset. Without that floor (an older hub,
        no view, an organization's own device) the fair share holds as before. A floor's wait ends at the
        reset, or earlier once the hub's view that named the floor runs out, or after at most
        `OWN_FLOOR_RECHECK_S` for the daemon's own floor (`recheck`): then the next view decides again. The fair
        share's wait ends earlier as well, once the window has passed as far as the budget (it is no longer `behind`
        then, whatever the session spent), and below the hub's `fair` floor also once that view runs
        out, since the floor falls with the time left. A budget that is used up is the rate gate's (`blocked_until`: it
        waits a reset up to a minute away). A write waits only below the floor the hub names for it (`write`, ADR-1051
        addendum of 2027-01-02), also at a closed gate: the rest is the hub's, for what a merge or a Ready waits for. A
        step that sent a write already finishes (`Note.sent`), as it may not be held halfway."""
        if lane != "write" and self.blocked_until > now:
            return None
        found = self.basis(now)  # the remaining and the floors of one window
        if found is None:
            return None
        limit, remaining, floors = found.limit, found.remaining, found.floors
        wait = DEFAULT_WAIT_S if found.reset is None else found.reset - now
        if lane == "write":
            note, floor = NOTE.get(), floors.get("write", 0.0)
            if remaining >= floor or (note is not None and note.sent):
                return None
            self._noted("write", floor, remaining, limit=limit, now=now)
            return self.recheck(wait, now)
        if lane == "background":
            below = remaining < floors["background"]
            if below:
                self._noted("background", floors["background"], remaining, limit=limit, now=now)
            return self.recheck(wait, now) if below else None
        if remaining < floors["read"]:
            self._noted("read", floors["read"], remaining, limit=limit, now=now)
            return self.recheck(wait, now)
        share = remaining / limit
        over = session is not None and self._spent(found).get(session, 0) > self.fair(now)  # in the window it goes by
        covered = floors.get("fair")  # the hub's floor of the fair share; None: as before
        if share < FAIR_FROM and over and self.behind(share, now) and (covered is None or remaining < covered):
            paced = min(wait, (self.left(now) - share) * WINDOW_S)  # Review 2: on pace again, the session goes on
            self._noted("fair", covered, remaining, limit=limit, now=now)
            return paced if covered is None else self.recheck(paced, now)
        return None

    def _noted(self, kind: str, floor: float | None, remaining: int, *, limit: int, now: float) -> None:
        """A request held below the floor `kind` (`read`, `fair`, `background`; `floor` None: the fair share without
        the hub's floor): the facts of the hold for the daemon's log (`held_facts`, `budgets.held_lines`) - the
        remaining, the floor rounded up (an integral remaining is below a floor exactly when it is below that), the
        limit, the end of the daemon's own window and of the hub's view while it holds -, at most once per floor and
        minute (`floor_held`)."""
        minute = int(now // 60)
        noted = self.floor_held.get(kind)
        if noted is not None and noted[0] == minute:
            return
        shared = self.shared if self.shared is not None and self.shared.until > now else None
        named = "none" if floor is None else str(math.ceil(floor))  # the integral floor: held while remaining < it
        own = "none" if self.reset is None else str(int(self.reset))
        viewed = "none" if shared is None else str(int(shared.reset))
        facts = f"kind={kind} remaining={remaining} floor={named} limit={limit} own_reset={own} view_reset={viewed}"
        self.floor_held[kind] = (minute, facts)

    def held_facts(self) -> list[str]:
        """The facts of the holds noted since the last call (`_noted`), by floor, each given once: at most one per
        floor and minute."""
        found: list[str] = []
        for kind in sorted(self.floor_held):
            minute, facts = self.floor_held[kind]
            if facts is not None:
                found.append(facts)
                self.floor_held[kind] = (minute, None)
        return found


@dataclass
class Note:
    """How many seconds from the time it was noted a quota of the running step's account stays used up (`noted`; the
    longest wait noted). Seconds, not a time: the pipeline's clock need not be the client's. `transient`: a request
    of the step found GitHub unreachable or answering with a server error (`unavailable`), which a later try may not
    meet (after a quota's reset many waiting steps ask GitHub at once). `wrote`: the step sent a write to a repository
    or a GraphQL mutation (`wrote`; not the mint of an App token), so its further reads are in the write lane
    (`lane_of`): a step that began writing finishes, never held halfway. `sent`: such a write was admitted (`sent`), so
    the floor of the writes holds nothing of the step any more (`Budget.hold`)."""

    seconds: float | None = None
    transient: bool = False
    wrote: bool = False
    sent: bool = False


NOTE: ContextVar[Note | None] = ContextVar("github_quota_note", default=None)
CALLER: ContextVar[tuple[str, str | None]] = ContextVar("github_caller", default=("other", None))
"""The type of work and the session of the requests that follow (operation type, `keeper`, `outcomes`, `auto_merge`,
`other`)."""


def wrote() -> None:
    """Mark the running step's note: it sent a write (`Note.wrote`). The client calls it only for a write to a
    repository or a GraphQL mutation, not for the mint of an App token."""
    note = NOTE.get()
    if note is not None:
        note.wrote = True


def sent() -> None:
    """A write the running step's note already carries (`wrote`) was admitted and leaves now (`Note.sent`)."""
    note = NOTE.get()
    if note is not None:
        note.sent = True


def noted(seconds: float) -> None:
    """Write a wait of `seconds` into the running step's note (when there is one)."""
    note = NOTE.get()
    if note is not None:
        note.seconds = seconds if note.seconds is None else max(note.seconds, seconds)


def unavailable() -> None:
    """Mark the running step's note: GitHub did not answer a request properly (`Note.transient`)."""
    note = NOTE.get()
    if note is not None:
        note.transient = True


@dataclass
class Meter:
    """Requests by type of work, endpoint and outcome, and the counted requests per session (module docstring); beside
    them the reads from the Git mirror under a label of their own (`github.gitmirror.LABEL`, ADR-4717)."""

    calls: dict[tuple[str, str, str], int] = field(default_factory=dict)
    sessions: OrderedDict[str, int] = field(default_factory=OrderedDict)
    fallbacks: dict[str, int] = field(default_factory=dict)
    """Reads by endpoint that asked GitHub again only because a fresh window ran out while the webhooks of the
    repository's owner were live (ADR-798 A1: the slow fallback poll; no event ended the answer)."""

    webhooks: dict[str, int] = field(default_factory=dict)
    """What GitHub's webhooks did on this daemon (ADR-798 A1, `github.events`): `events` applied from the hub's feed,
    `woken_event` and `woken_poll` - waits for checks that read again after an event or after their fallback time."""

    owners: dict[tuple[str, str], int] = field(default_factory=dict)
    """Requests GitHub answered by type of work and whether the owner of their repository has live webhooks
    (`yes`, `no`, `unknown` for a request that names no repository; ADR-2032 S0): `no` is the share of the reads for
    repositories of owners without a live hook. Not the plan's figure F11, which counts by the anchor's scope: `yes`
    also holds reads for repositories of hooked owners outside the scope, and `no` also holds reads for listed
    repositories whose owner has no live hook."""

    def owned(self, hooked: str) -> None:
        """One request of the running type of work (`CALLER`) for a repository whose owner is `hooked`."""
        key = (CALLER.get()[0], hooked)
        self.owners[key] = self.owners.get(key, 0) + 1

    def fallback(self, endpoint: str) -> None:
        self.fallbacks[endpoint] = self.fallbacks.get(endpoint, 0) + 1

    def webhook(self, what: str, count: int = 1) -> None:
        self.webhooks[what] = self.webhooks.get(what, 0) + count

    def count(self, endpoint: str, outcome: str) -> None:
        kind, session = CALLER.get()
        key = (kind, endpoint, outcome)
        self.calls[key] = self.calls.get(key, 0) + 1
        if outcome != "counted" or session is None:
            return
        self.sessions[session] = self.sessions.pop(session, 0) + 1
        while len(self.sessions) > SESSIONS_KEPT:
            self.sessions.popitem(last=False)


@dataclass(frozen=True)
class Sample:
    """What the monitoring textfile shows of GitHub's quota (module docstring): the meter's counts and, per account
    and resource, `(account, resource, limit, remaining, reset)` as GitHub named them last."""

    calls: tuple[tuple[str, str, str, int], ...]
    sessions: tuple[tuple[str, int], ...]
    budgets: tuple[tuple[str, str, int, int, float | None], ...]
    fallbacks: tuple[tuple[str, int], ...] = ()
    webhooks: tuple[tuple[str, int], ...] = ()
    owners: tuple[tuple[str, str, int], ...] = ()


def sample(meter: Meter, budgets: Mapping[str, Mapping[str, Budget]]) -> Sample:
    """The `Sample` of a daemon's meter and rate gates (`client.GitHubSettings`); an account is the gate's key
    (`account:<GitHub account ID>`), a budget GitHub never named is left out."""
    found = [
        (account, resource, budget.limit, budget.remaining, budget.reset)
        for account, resources in sorted(budgets.items())
        for resource, budget in sorted(resources.items())
        if budget.limit is not None and budget.remaining is not None
    ]
    return Sample(
        calls=tuple((*key, value) for key, value in sorted(meter.calls.items())),
        sessions=tuple(sorted(meter.sessions.items())),
        budgets=tuple((a, r, int(limit), int(left), reset) for a, r, limit, left, reset in found),
        fallbacks=tuple(sorted(meter.fallbacks.items())),
        webhooks=tuple(sorted(meter.webhooks.items())),
        owners=tuple((kind, hooked, value) for (kind, hooked), value in sorted(meter.owners.items())),
    )


@dataclass(frozen=True)
class Cached:
    """One kept answer: its status, body (parsed anew for every use, so no caller sees another's changes) and headers;
    `etag` None marks an object named by its SHA (answered without a request). `raw` is the body as GitHub sent it, or
    compressed (`pack`): then `length` is the number of bytes of the body, else 0; readers take `body`."""

    status: int
    raw: bytes
    headers: tuple[tuple[str, str], ...]
    etag: str | None
    at: float = 0.0
    """The wall-clock time GitHub last gave or confirmed the answer (`200` or `304`)."""
    repo: str | None = None
    generation: int = 0
    """The repository of the request (`repo_of`) and its write generation at that time (`ResponseCache.written`)."""
    scope: str | None = None
    touched: tuple[int, int] = (0, 0)
    """What of the repository the answer is (`scope_of`) and the event generation of the repository and that scope at
    the time of the request (`ResponseCache.touched`, ADR-798 A1)."""

    length: int = 0

    @property
    def body(self) -> bytes:
        """The body as GitHub sent it."""
        return zlib.decompress(self.raw) if self.length else self.raw

    @property
    def body_bytes(self) -> int:
        """The bytes of `body`, without unpacking it."""
        return self.length or len(self.raw)

    @property
    def size(self) -> int:
        return len(self.raw) + sum(len(name) + len(value) for name, value in self.headers)


@dataclass(frozen=True)
class Commit:
    """A commit of the graph (`gitdata`): its tree, its parents and the committer's time."""

    tree: str
    parents: tuple[str, ...]
    time: int


def pack(entry: Cached) -> Cached:
    """An object named by its SHA as the cache keeps it: compressed (level 1: a listing of 10 MB takes about 30 ms)
    unless it is small (`PACK_BYTES`), already compressed or does not shrink, and without GitHub's headers - about 2 KB
    per answer, more than most blobs."""
    if entry.length or len(entry.raw) < PACK_BYTES:
        return replace(entry, headers=())
    packed = zlib.compress(entry.raw, 1)
    if len(packed) >= len(entry.raw):
        return replace(entry, headers=())
    return replace(entry, raw=packed, length=len(entry.raw), headers=())


@dataclass
class ResponseCache:
    """`GET` answers by token digest and URL (module docstring): those that may change (`entries`, at most `limit`
    bytes) and the objects named by their SHA (`objects`, at most `object_limit` bytes), the commits the daemon has seen
    by repository and SHA (`commits`, at most `COMMITS_KEPT`), the commit graphs (`graphs`, `graph`), the write
    generation of every repository this daemon wrote to (`generations`, "Fresh answers"), the event generations of
    GitHub's webhooks (`events`, per repository and per scope of `scope_of`) and the GitHub owners whose webhooks
    are live until a time (`live`, ADR-798 A1)."""

    limit: int = CACHE_BYTES
    entries: OrderedDict[tuple[str, str], Cached] = field(default_factory=OrderedDict)
    size: int = 0
    object_limit: int = OBJECT_BYTES
    objects: OrderedDict[tuple[str, str], Cached] = field(default_factory=OrderedDict)
    objects_size: int = 0
    commits: OrderedDict[tuple[str, str], None] = field(default_factory=OrderedDict)
    graphs: OrderedDict[str, dict[str, Commit]] = field(default_factory=OrderedDict)
    generations: dict[str, int] = field(default_factory=dict)
    repo_events: dict[str, int] = field(default_factory=dict)
    events: OrderedDict[tuple[str, str], int] = field(default_factory=OrderedDict)
    live: dict[str, float] = field(default_factory=dict)
    settings: dict[str, int] = field(default_factory=dict)
    """The write generation of the repository's own answer (`REPO_SCOPE`): every write but one of content."""
    settings_events: dict[str, int] = field(default_factory=dict)
    """The event generation of the repository's own answer: events about its settings, never a push."""
    transfers: dict[str, dict[str, float]] = field(default_factory=dict)
    """The temporary refs of other transfers by repository, with the time this daemon first saw each (`gitsend`)."""
    absent: OrderedDict[tuple[str, str, str, str | None], None] = field(default_factory=OrderedDict)
    """The paths GitHub did not find, by token digest, repository, path and ref (`github.absent`), at most
    `ABSENT_KEPT`."""

    rights: OrderedDict[tuple[str, str, str], float] = field(default_factory=OrderedDict)
    """When GitHub last answered a read of `github.rights.READS`, by token digest, repository and read, at most
    `RIGHTS_KEPT`."""

    def proved(self, key: tuple[str, str, str], at: float | None) -> None:
        """GitHub answered the read of `key` at `at`, or refused it (None): its proof of the right ends."""
        self.rights.pop(key, None)
        if at is not None:
            self.rights[key] = at
        while len(self.rights) > RIGHTS_KEPT:
            self.rights.popitem(last=False)

    def touched(self, repo: str | None, scope: str | None) -> tuple[int, int]:
        """The event generation of an answer of `repo` and `scope`: the events of the whole repository and those of
        the scope; for the repository's own answer (`REPO_SCOPE`) only the events about its settings."""
        if repo is None:
            return (0, 0)
        if scope == REPO_SCOPE:
            return (self.settings_events.get(repo, 0), 0)
        whole = self.repo_events.get(repo, 0)
        return (whole, 0 if scope is None else self.events.get((repo, scope), 0))

    def touch(self, repo: str, scope: str | None = None) -> None:
        """An event changed `scope` of `repo` (the whole repository for None, which leaves the repository's own answer
        alone): no answer of it kept before is fresh. At most `EVENT_KEYS` scopes are counted; the one touched least
        recently goes first, and its repository counts an event for it, so no answer kept before it went is fresh
        again."""
        if scope == REPO_SCOPE:
            self.settings_events[repo] = self.settings_events.get(repo, 0) + 1
            return
        if scope is None:
            self.repo_events[repo] = self.repo_events.get(repo, 0) + 1
            return
        key = (repo, scope)
        self.events[key] = self.events.pop(key, 0) + 1
        while len(self.events) > EVENT_KEYS:
            (dropped, _), _ = self.events.popitem(last=False)
            self.repo_events[dropped] = self.repo_events.get(dropped, 0) + 1

    def set_live(self, owners: list[str], until: float) -> None:
        """The webhooks of `owners` (lower case) are live until `until` (the feed's last answer named them)."""
        for owner in owners:
            self.live[owner] = until

    def is_live(self, repo: str | None, now: float) -> bool:
        """Whether the webhooks of `repo`'s owner are live at `now` (`repo` as `repo_of` names it)."""
        if repo is None:
            return False
        parts = repo.split("/")
        return len(parts) > 2 and self.live.get(parts[2], 0.0) > now

    def hooked(self, owner: str | None, now: float) -> str:
        """Whether the webhooks of `owner` are live at `now` (`Meter.owners`): `yes`, `no`, or `unknown` without an
        owner."""
        if owner is None:
            return UNKNOWN_OWNER
        return "yes" if self.live.get(owner.lower(), 0.0) > now else "no"

    def get(self, key: tuple[str, str]) -> Cached | None:
        for shelf in (self.objects, self.entries):
            found = shelf.get(key)
            if found is not None:
                shelf.move_to_end(key)
                return found
        return None

    def clear(self) -> None:
        self.entries.clear()
        self.objects.clear()
        self.commits.clear()
        self.graphs.clear()
        self.absent.clear()
        self.rights.clear()
        self.size = self.objects_size = 0

    def saw_absent(self, key: tuple[str, str, str, str | None]) -> None:
        """GitHub answered that the path of `key` does not exist (`absent`)."""
        self.absent[key] = None
        self.absent.move_to_end(key)
        while len(self.absent) > ABSENT_KEPT:
            self.absent.popitem(last=False)

    def was_absent(self, key: tuple[str, str, str, str | None]) -> bool:
        """Whether GitHub did not find the path of `key` when it was asked last."""
        return key in self.absent

    def saw_commit(self, repo: str, sha: str) -> None:
        """GitHub named `sha` as a commit of `repo`: a commit never becomes anything else (`objects.commit_sha`)."""
        named = (repo.lower(), sha)
        self.commits[named] = None
        self.commits.move_to_end(named)
        while len(self.commits) > COMMITS_KEPT:
            self.commits.popitem(last=False)

    def knows_commit(self, repo: str, sha: str) -> bool:
        """Whether GitHub named the full SHA `sha` as a commit of `repo` before (`saw_commit`)."""
        return (repo.lower(), sha) in self.commits

    def graph(self, repo: str) -> dict[str, Commit]:
        """The known commits of `repo` by their SHA (`gitdata`), to read and to add to. A commit never changes; the
        names in it give no access, since an operation reads the repository with its own identity first."""
        found = self.graphs.setdefault(repo.lower(), {})
        self.graphs.move_to_end(repo.lower())
        return found

    def trim_graph(self, repo: str) -> None:
        """Keep the graphs within `GRAPH_KEPT` commits after `repo`'s grew: a repository whose own is larger keeps none
        (who reads it goes on with the one it has), else the graph used least recently goes first."""
        if len(self.graphs.get(repo.lower(), {})) > GRAPH_KEPT:
            del self.graphs[repo.lower()]
        while sum(len(found) for found in self.graphs.values()) > GRAPH_KEPT:
            self.graphs.popitem(last=False)

    def generation(self, repo: str | None, scope: str | None = None) -> int:
        """The write generation of `repo` (0 before the first write and outside a repository); of its own answer
        (`REPO_SCOPE`) only the writes that are no writes of content."""
        if repo is None:
            return 0
        return self.settings.get(repo, 0) if scope == REPO_SCOPE else self.generations.get(repo, 0)

    def written(self, repo: str | None, path: str | None = None) -> None:
        """A write to `repo` (at `path`) is sent, or ended: no answer of the repository kept before is fresh any more
        - its own answer only after a write that is no write of content (`content_write`) - (the client calls it at
        both ends, so an answer begun while the write was on its way is stale too)."""
        if repo is not None:
            self.generations[repo] = self.generations.get(repo, 0) + 1
            if path is None or not content_write(path):
                self.settings[repo] = self.settings.get(repo, 0) + 1

    def fresh(self, entry: Cached, window: float, now: float) -> bool:
        """Whether `entry` is given again without asking GitHub: younger than `window`, no write of this daemon to its
        repository since and no event of GitHub's webhooks that changed it (ADR-798 A1)."""
        return (
            window > 0
            and now - entry.at < window
            and entry.generation == self.generation(entry.repo, entry.scope)
            and entry.touched == self.touched(entry.repo, entry.scope)
        )

    def fallback(self, entry: Cached, window: float, now: float) -> bool:
        """Whether only the age of `entry` keeps it from being fresh (`fresh`): no write and no event changed it."""
        return (
            now - entry.at >= window
            and entry.generation == self.generation(entry.repo, entry.scope)
            and entry.touched == self.touched(entry.repo, entry.scope)
        )

    def put(self, key: tuple[str, str], entry: Cached) -> None:
        """Keep `entry` on the shelf of its kind; the least recently used of that shelf go beyond its bound, so no
        object ever drives out an answer that may change, nor the other way round. One over `CACHE_ENTRY_BYTES`, or
        over the shelf, is not kept."""
        self._drop(key)
        if entry.etag is None:
            if entry.size > min(self.object_limit, CACHE_ENTRY_BYTES):
                return
            self.objects[key] = entry
            self.objects_size += entry.size
            while self.objects_size > self.object_limit:
                self.objects_size -= self.objects.popitem(last=False)[1].size
            return
        if entry.size > min(self.limit, CACHE_ENTRY_BYTES):
            return
        self.entries[key] = entry
        self.size += entry.size
        while self.size > self.limit:
            self.size -= self.entries.popitem(last=False)[1].size

    def _drop(self, key: tuple[str, str]) -> None:
        old = self.objects.pop(key, None)
        if old is not None:
            self.objects_size -= old.size
        old = self.entries.pop(key, None)
        if old is not None:
            self.size -= old.size


@dataclass
class Flights:
    """The `GET` requests on their way to GitHub by token digest and URL (module docstring, "One request for the same
    read"): a second caller of the same read waits for the first one's answer (`Cached`, or None when it failed - then
    the caller asks itself)."""

    running: dict[tuple[str, str], asyncio.Future[Cached | None]] = field(default_factory=dict)

    def joined(self, key: tuple[str, str]) -> asyncio.Future[Cached | None] | None:
        """The answer of the same read on its way, None when there is none."""
        return self.running.get(key)

    def lead(self, key: tuple[str, str]) -> asyncio.Future[Cached | None]:
        """Register a read on its way; `land` gives its answer to the callers that joined it."""
        future: asyncio.Future[Cached | None] = asyncio.get_running_loop().create_future()
        self.running[key] = future
        return future

    def land(self, key: tuple[str, str], future: asyncio.Future[Cached | None], answer: Cached | None) -> None:
        """The read ended: its callers get `answer`, and the next read of the key asks again. The key is freed only
        while it still names this read (after a failed read several callers may each have led one)."""
        if self.running.get(key) is future:
            del self.running[key]
        future.set_result(answer)
