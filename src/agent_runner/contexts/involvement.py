"""Who took part in a pull request, as this device saw it (ADR-650; 03-api.md section 6.1 `POST
/v1/device/pr-involvement`, 04-crypto.md section 4.11a).

Every succeeded operation of this device that touched a pull request is registered at the hub once - those stored
before ADR-650 too (the back-fill: an operation without a row in `runner.context_pr_involvement` is due), oldest
first: `{session_id, operation_id, epoch, tag, role, sealed}` with the tag and the sealed body of a link
(`crypto.context.pr_link_tag`/`seal_pr_link` under the workgroup's current key, origin `device:<session>`), so the hub
learns the role and the time but never the repository or the number - except for a repository of the hub's list
(below). Each row also names `aliases`, the tags of the pull request under the workgroup's other epochs the device holds
(`prlinks.aliases`, contracts/changes/PR-LINK-SAME.md), so the hub counts a pull request linked before a rotation of the
workgroup key once; an older hub that refuses the field gets the row without it (`prlinks.send`).

| Operation | Pull request | Role |
|---|---|---|
| `github.create_pull_request` | `params.repo`, `result.number` | `created`; `adopted` when `result.existing` (below) |
| `github.push` | `params.repo` and the pull request of `params.branch` | `pushed` |
| `github.rebase` | `result.upstream` and the pull request of `params.branch`; not when up to date | `rebased` |
| `github.merge_base` | `params.repo`, `params.number`; not when `result.up_to_date` | `resolved_conflicts` |
| `github.comment` | `params.repo`, `params.number` | `reviewed` with `a38_review`, else `commented` |
| `review.verdict` | `params.repo`, `params.number` | `reviewed` |
| `github.update_pull_request` | `params.repo`, `params.number` | `updated` |
| `github.merge` | `params.repo`, `params.number` | `merged` |
| `github.get_pull_request`, `github.list_commits`, `github.list_reviews` | `params.repo`, `params.number` | `read` |

**Core repositories** (ADR-1137 section 6) **and the installation's repositories** (ADR-1316 D-2): a round with due
registrations first reads the hub's list - the core repositories and every repository the core organization's
installation reaches - and their organization (`GET /v1/device/core-repos`, `core_repos`); a row of an operation of that
organization and of a repository on that list (compared in lower case) also carries `pull {repo, number}` in the clear,
so the hub keeps the pull request with the row's tag, and for a core repository also joins it to its task (for
another repository of the installation it writes no task link) - a row of another organization never does, even for
a listed repository (its tag stays opaque, ADR-650). The device decides nothing about it (E-76): the hub's answer
names the organization and the repositories, and an empty list sends every row as before. Without
the hub's list - a transport failure or any refusal, also an older hub's `404` - the round sends nothing: one log line
names the failure (no payload, no repository), and every due row is retried with the backoff of a failing hub below
(its attempts count, never given up), so the list is read again only when a row is due again. The hub is released
before the runners (ADR-027, additive), so an older hub only delays the registrations until its release.

**Outside the core repositories** (docs/platform/pull-request-records.md, "Order of the work", last step): while the
hub's answer names `all_repositories: true` (its switch `pull_records_all_repositories`; an older hub never does), a row
of role `created`, `adopted`, `pushed` or `rebased` that names no listed core repository of the core organization -
also a row of another organization - carries `pull {repo, number, head_sha}`, so the hub keeps the pull request's head
and task for its review records; a repository of the list the installation only reaches (the answer's `reached`,
ADR-1316 D-2) counts as outside here.
The head is the push's commit or the rebase's new head, and for a creation the head of the task's newest push, rebase or
creation of its branch before it (`head_of`); without a known head the row goes out as before: without `pull`, or with
`pull` and no head for a repository of the list. A push to a branch without a pull request waits as above and names
none.

A read counts once per session and pull request (the first one); outside the core repositories, while the hub keeps
them, every `github.get_pull_request` that showed a head is registered (`_shows_head`): the hub proves by the row that
the read a review record names was one of this pull request, and whether a read is late enough to count depends on
registrations and reads this device does not know, so it leaves none out (ADR-4405). Such a row says no more than
every read's: never the head, and the repository and the number in the clear only where the installation of the core
organization reaches the repository (`_listed`, ADR-1316 D-2). A `github.create_pull_request` that found the pull
request open already (`result.existing`) only took it over: its role is `adopted`, never `created`, so no reader takes
the session for the pull request's creator (as its link is sealed as adopted, CI-02). When its own session created
that pull request (`store.own_creation`, CI-02 D-12), it is `skipped`: the creation's `created` row says it already.
One that another session may have opened (`operations.creations`) goes out as `adopted` at once, so the hub knows the
session works on it while nobody knows yet who opened it; once it is decided to be the session's creation the same
operation goes out again as `created`, and the hub raises the role of its row.

A push or rebase names a branch, not a pull request: the pull request is the one an operation of the same task on
this device names with that head (`store.pull_of_branch`: opened, read or merged into; the newest at the push or
rebase, else the one opened (or opened again) first after it; never one merged by then, nor one the store knows closed
by then unless the device itself opened it again later, so a branch name used again after its pull request was closed
waits for
the new pull request instead of giving the closed one its head, and never one opened after it while another could have
been open at it). In and outside the core repositories, with the switch of the hub on or off, the same rule names the
pull request of the push's own time (Review 1 of #4461). While none does, the operation
waits (a push usually comes before the pull request is opened) - at most `RESOLVE_WINDOW` after it was made. Only then
an operation of another task counts, by the same rule (a branch name used again for another pull request never takes a
new task's push); without one it is `skipped`. A back-filled push older than the window is
resolved the same way at once; the waits are counted apart from the failed attempts (`waits`, `attempts`), each
paces its own backoff. An operation that names no pull request (a malformed parameter, a merge preparation or
rebase that found the branch up to date, a second read) is `skipped` at once. Only a pull request whose head may lie in
the repository the write moved counts (`store.pull_of_branch` with `head_repo`, the push's `fork` or the rebased fork,
and `head_repo_id`, the write's plain `result.head_repo_id`, kept from the cache where `head_repo_id_kept`), by the
table of `store.pull_of_branch`: each pull request is judged with everything the device knows of it, and its identity
only excludes - an ID of it the write's fresh ID is not, a name of it the moved repository does not bear (unless the
IDs are equal), a kept ID it does not name where it names no repository, and nothing known of it for a write to a
fork; one of which nothing is known counts only while none fits by an ID or a name; a commit decides nothing.

**A release pull request** (`release`, ADR-4675): the device's CI controller opens it itself, so no operation names it.
The CI area (`agent_runner.ci.area`, op `release`) hands it over and it is registered at once, with its head and the
field `release`, for the fixed task of its repository; the hub keeps its state and no row of who took part. The
controller asks again until that is done, also while the hub refuses the field (`400` at `/release`, its switch is off).

**The head of a write** (ADR-695, addendum of 2026-12-29): a push, rebase or creation of a branch is also tied to its
repository, branch, head and the head the branch was at before when it succeeds, without waiting for its pull request
and whether or not a round has work: the `succeeded` transition of the operation names `written` (`written`,
`agent_runner.operations.pipeline`) - `{repo, branch, head_sha, before_sha}` for a listed core repository of the core
organization, `{}` for any other or an up-to-date rebase. Which repositories those are only the hub's list says, so
the pipeline reads it before every such transition unless this process read it less than `CORE_FRESH_S` ago
(`core_known`, also right after a restart, before any round): a repository outside the list is never named in the
clear (ADR-650). Only when the hub does not answer that read - the hub answered the operation's registration moments
before - the field is left out (one log line; an older list is never taken, so a repository the hub unlisted since is
not named), and the hub keeps no proof of the head. The repository is the one the write moved: a branch of a fork is no
write to the repository the fork belongs to. The hub keeps the head as proof of who wrote it
(`agent_hub.automerge.heads`); a head without that proof, and every head on top of it, gets no merge owner's exemption.

Answers: accepted -> `done`; a transport failure, `not_found` (the hub has not seen the operation's end yet, or an
older hub without the endpoint), `unavailable` or `rate_limited`, and `id_conflict` for a creation registered as adopted
before (a hub that does not change the role of a row yet) -> retried with backoff (5 s doubling, at most an
hour), as long as it takes - never given up for a state of the hub, like `prlinks`; a workgroup without a key ->
retried the same way; any other refusal (the item's own) -> `refused` (log line).
"""

from __future__ import annotations

import asyncio
import hashlib
import re
import time
from collections.abc import Callable, Mapping
from dataclasses import replace
from datetime import timedelta
from typing import Any, cast
from uuid import UUID

from agent_runner.contexts import prlinks, store
from agent_runner.contexts.checkpoint import RETRY_CODES, current_key, retry_delay
from agent_runner.contexts.env import ContextEnv
from agent_runner.contexts.store import Touch
from agent_runner.crypto import context as crypto
from agent_runner.crypto.errors import CryptoError
from agent_runner.operations import creations
from agent_runner.sync.http import HubRefusal, HubTransportError

TARGET = "/v1/device/pr-involvement"
CORE_TARGET = "/v1/device/core-repos"
RESOLVE_WINDOW = timedelta(days=2)
SOON_S = 10.0
"""A failed registration due again within this many seconds wakes the round itself (`_retry`), instead of waiting for
the next poll (`contexts.tasks.POLL_S`): the first two steps of the backoff (`checkpoint.retry_delay`)."""
NUMBERED = {
    "github.merge_base": "resolved_conflicts",
    "review.verdict": "reviewed",
    "github.update_pull_request": "updated",
    "github.merge": "merged",
    "github.get_pull_request": "read",
    "github.list_commits": "read",
    "github.list_reviews": "read",
}
"""Types whose parameters name the pull request (`repo`, `number`) and their role; `github.comment` decides its own."""
BRANCHED = {"github.push": "pushed", "github.rebase": "rebased"}
UNMOVED = frozenset({"github.merge_base", "github.rebase"})
"""Types whose `result.up_to_date` means they changed nothing: no involvement."""
SHA_RE = re.compile(r"[0-9a-f]{40}(?:[0-9a-f]{24})?")
"""A head as the hub takes it (`pull.head_sha` of `POST /v1/device/pr-involvement`)."""


def _text(value: object) -> str | None:
    return value if isinstance(value, str) and value else None


def _number(value: object) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 1 else None


async def target(env: ContextEnv, touch: Touch, core: Core) -> tuple[str, int | None, str] | str:
    """`(repo, number, role)` of the operation (`number` None while a branch names no pull request yet), or the reason
    it names none. A push or rebase names the pull request of its branch at its own time (`store.pull_of_branch`), in
    and outside the core repositories (Review 2 of #4454: a delayed registration never names a later one)."""
    params, result = touch.params, touch.result
    if touch.type == "github.create_pull_request":
        repo, number = _text(params.get("repo")), _number(result.get("number"))
        role = "adopted" if result.get("existing") is True else "created"
        if role == "adopted":
            async with env.sessions.transaction() as conn:
                if await store.own_creation(conn, touch.operation_id):
                    return "own_creation"
    elif touch.type in BRANCHED:
        return await _branched(env, touch)
    else:
        repo, number = _text(params.get("repo")), _number(params.get("number"))
        if touch.type == "github.comment":
            role = "reviewed" if params.get("a38_review") is True else "commented"
        else:
            role = NUMBERED[touch.type]
    if repo is None or number is None:
        return "params"
    if role == "read" and not _shows_head(core, touch, repo):
        async with env.sessions.transaction() as conn:
            if await store.read_before(conn, touch, repo, number):
                return "read_before"
    return repo, number, role


async def _branched(env: ContextEnv, touch: Touch) -> tuple[str, int | None, str] | str:
    """`target` of a push or rebase (`BRANCHED`): the pull request of its branch whose head lies in the repository the
    write moved (module docstring), or the reason it names none."""
    params, result = touch.params, touch.result
    repo = _text(result.get("upstream")) if touch.type == "github.rebase" else _text(params.get("repo"))
    branch, role = _text(params.get("branch")), BRANCHED[touch.type]
    # the repository the write moved, as `written` names it, and GitHub's ID of it where the result names one: only a
    # pull request whose head may lie there counts (`store.pull_of_branch`, its table)
    moved = _text(params.get("repo")) if touch.type == "github.rebase" else _text(result.get("fork")) or repo
    if repo is None or branch is None or moved is None:
        return "params"
    head: dict[str, Any] = {
        "head_repo": moved,
        "head_repo_id": _number(result.get("head_repo_id")),
        # from the cache: the name may name a repository made anew since, so such an ID excludes only a pull request
        # that names no repository of its head (`store.pull_of_branch`)
        "head_repo_kept": result.get("head_repo_id_kept") is True,
    }
    # the task's own pull request first; another task's only once the wait is over; both read one snapshot of the store
    others = env.now() - touch.created_at > RESOLVE_WINDOW
    async with env.sessions.transaction() as conn:
        await store.snapshot(conn)
        at = touch.created_at
        number = await store.pull_of_branch(conn, touch.task_id, repo, branch, at=at, others=False, **head)
        if number is None and others:
            number = await store.pull_of_branch(conn, touch.task_id, repo, branch, at=at, others=True, **head)
    return repo, number, role


Core = tuple[str | None, frozenset[str], bool, frozenset[str]]
"""The hub's answer of `GET /v1/device/core-repos`: the core organization (None: no core organization for this
device), its listed repositories - its core repositories and those its installation reaches (ADR-1316 D-2) -,
`owner/name` in lower case, whether the hub keeps pull requests outside them
(`all_repositories`, absent from an older hub: False), and those of the list that are no core repository (`reached`,
absent: none). Only the hub's answer gives it; the device has no default of its own."""
NOTED = frozenset({"created", "adopted", "pushed", "rebased"})
"""The roles whose row names the head of a pull request outside the core repositories (module docstring)."""
LAST_CORE: list[tuple[Core, float]] = []
"""The hub's newest answer of `core_repos` in this process (at most one) with the monotonic time it came, for
`core_known`: empty until a round or a write read it."""
CORE_FRESH_S = 300.0
"""How long the pipeline takes the list of this process without reading it again for a write (`core_known`)."""
CORE_WAIT_S = 2.0
"""How long a write waits for the hub's list (`core_known`): a hung hub delays the answer of a write by no more."""
CORE_PAUSE_S = 60.0
"""How long after a failed read of the list no write asks again (`core_known`): one delayed write a minute."""
CORE_FAILED: list[float] = []
"""The monotonic time of the last failed read of `core_known` in this process (at most one)."""
WRITTEN = frozenset({"github.push", "github.rebase", "github.create_branch"})
"""The types that move a branch and name its head (`written`, `agent_hub.automerge.heads.WRITES`)."""
HEADS = "refs/heads/"
BRANCH_MAX = 255
"""The characters of a branch `written` names at most, as the hub keeps it (`hub.core_head_write.branch`)."""


def _kept(core: Core, clock: Callable[[], float]) -> Core:
    LAST_CORE[:] = [(core, clock())]
    return core


def _answered(answer: Mapping[str, Any]) -> Core:
    """The hub's answer of `GET /v1/device/core-repos` as `Core`."""
    return (
        cast(str | None, answer["org_id"]),
        frozenset(cast(list[str], answer["repositories"])),
        answer.get("all_repositories") is True,
        frozenset(cast(list[str], answer.get("reached", []))),
    )


async def core_known(
    hub: Any, log: Callable[[str], None], *, clock: Callable[[], float] = time.monotonic
) -> Core | None:
    """The hub's list for the head of a write (module docstring, "The head of a write"): the list of this process while
    it is younger than `CORE_FRESH_S`, else read again (`GET /v1/device/core-repos`); None when the hub does not answer
    (one log line): an older list is never taken, so a repository the hub unlisted meanwhile is not named in the clear
    for as long as the hub stays out of reach, and the head of the write gets no proof (fail closed)."""
    if LAST_CORE and clock() - LAST_CORE[0][1] < CORE_FRESH_S:
        return LAST_CORE[0][0]
    if CORE_FAILED and clock() - CORE_FAILED[0] < CORE_PAUSE_S:
        return None
    try:
        return _kept(_answered(await asyncio.wait_for(hub.request("GET", CORE_TARGET), CORE_WAIT_S)), clock)
    except (HubTransportError, HubRefusal, KeyError, TypeError, TimeoutError) as failed:
        CORE_FAILED[:] = [clock()]
        log(f"pr_involvement_written_list {type(failed).__name__}")
    return None


def written(
    kind: str, org_id: str, params: Mapping[str, Any], result: Mapping[str, Any], core: Core | None
) -> dict[str, Any] | None:
    """What the `succeeded` transition of a write of a branch names of the head it published (`written`, ADR-695
    addendum of 2026-12-29, `agent_hub.automerge.heads`), by the hub's list `core` (`core_known`):
    `{repo, branch, head_sha, before_sha}` for a listed core repository of the core organization (`_core_repo`, as the
    involvement rows name such a repository in the clear), `{}` for any other repository or a rebase that found the
    branch up to date, None - the field is left out - for another type, without a list, or for a result that names no
    head. `before_sha` is the head the branch was at before: null for a branch the write created, the head itself when
    the branch was at it already (`github.push`'s `before`, `github.rebase`'s `old_sha`); it is left out when the
    result does not name it. A push also names `boundaries` (`boundaries`), the only thing the hub's proof of the
    head's content rests on, with `base_sha`, the head of the default branch the walk passed over (the result's
    `base`), which the hub checks against the default branch's heads since its last rewrite; without both the head has
    no proof. The branch without `refs/heads/`, as GitHub names a pull request's head, cut to its first `BRANCH_MAX`
    characters.

    The repository is the one the write moved: the fork a push or a branch was routed to (the result's `fork`, HOT-33)
    and the fork a rebase rewrote (its `repo`; its `upstream` only gave the commits), never the repository the fork
    belongs to, so a branch of a fork that bears the name of a branch of that repository is no write to it."""
    if kind not in WRITTEN or core is None:
        return None
    before: str | None = None
    if kind == "github.rebase":
        if result.get("up_to_date") is True:
            return {}
        repo, head, before = _text(params.get("repo")), _sha(result.get("new_sha")), _sha(result.get("old_sha"))
        named = before is not None
    elif kind == "github.create_branch":
        repo, head, named = _text(result.get("fork") or params.get("repo")), _sha(result.get("sha")), True
    else:
        repo = _text(result.get("fork") or params.get("repo"))
        head = _sha(result.get("sha")) or _sha(params.get("commit_sha"))
        raw = result.get("before")
        before = _sha(raw)
        named = "before" in result and (raw is None or before is not None)
    branch = _text(params.get("branch"))
    if repo is None or branch is None or head is None:
        return None  # nothing the hub could tie: the head gets no proof
    if org_id != core[0] or repo.lower() not in core[1] or repo.lower() in core[3]:
        return {}
    # cut, never left out: a cut name can only add a write of somebody else to the branch it names (no exemption),
    # never hide one, and the head's own row still carries the proof (`agent_hub.automerge.heads`)
    name = branch.removeprefix(HEADS)[:BRANCH_MAX]
    found: dict[str, Any] = {"repo": repo, "branch": name, "head_sha": head}
    if named:
        found["before_sha"] = before
    bounds = boundaries(result.get("boundaries")) if kind == "github.push" else None
    base = _sha(result.get("base")) if kind == "github.push" else None
    if bounds is None or base is None:
        return found  # boundaries without the default branch's head they were measured against prove nothing
    return {**found, "boundaries": bounds, "base_sha": base}


BOUNDARIES_MAX = 4
"""The boundary commits a push names at most (`agent_runner.github.push.boundaries`); more name none (no proof)."""


def boundaries(value: object) -> list[str] | None:
    """The boundary commits of a push's result (`agent_runner.github.push.boundaries`): the commits reachable from the
    head, not in the repository's default branch and not made by the task, that no other such commit leads to through
    the task's own commits; None - the field is left out, so the head has no proof - when the result names none or not
    a list of at most `BOUNDARIES_MAX` full SHAs."""
    if not isinstance(value, list) or len(value) > BOUNDARIES_MAX:
        return None
    found = [_sha(item) for item in value]
    return sorted({item for item in found if item is not None}) if None not in found else None


async def core_repos(env: ContextEnv) -> Core | str:
    """The core organization and repositories the hub names (`GET /v1/device/core-repos`, ADR-1137 section 6 and
    ADR-1316 D-2; module docstring); without the hub's answer - a transport failure or any refusal, also an older
    hub's `404` - the failure (logged once), and the round sends nothing."""
    try:
        answer = await env.hub.request("GET", CORE_TARGET)
    except HubTransportError as failed:
        why = failed.describe()
    except HubRefusal as refused:
        why = f"code={refused.code}"
    else:
        return _kept(_answered(answer), time.monotonic)  # also for the head of a write (`core_known`)
    env.line(f"pr_involvement_core_repos_retry {why}")
    return why


async def head_of(env: ContextEnv, touch: Touch, repo: str) -> str | None:
    """The head of the pull request a row of a role in `NOTED` names (module docstring, "Outside the core
    repositories"): the push's commit (`result.sha`, else `params.commit_sha`), the rebase's new head
    (`result.new_sha`); for a creation - the one other type of those roles - the head of the task's newest push,
    rebase or creation of its branch (`params.head`) before it (`store.head_of_branch`). None without one."""
    if touch.type == "github.push":
        return _sha(touch.result.get("sha")) or _sha(touch.params.get("commit_sha"))
    if touch.type == "github.rebase":
        return _sha(touch.result.get("new_sha"))
    branch = str(touch.params.get("head"))
    async with env.sessions.transaction() as conn:
        found = await store.head_of_branch(conn, touch.task_id, repo, branch, at=touch.created_at)
    return _sha(found)


def _listed(core: Core, touch: Touch, repo: str) -> bool:
    """Whether the row names a repository of the hub's list for a session of the core organization: only such a row
    carries `pull` without a head (another organization's row stays opaque, ADR-650)."""
    return touch.org_id == core[0] and repo.lower() in core[1]


def _core_repo(core: Core, touch: Touch, repo: str) -> bool:
    """Whether the row names a listed core repository: a repository of the list the installation only reaches
    (`reached`, ADR-1316 D-2) counts as outside the core repositories for `all_repositories` (module docstring)."""
    return _listed(core, touch, repo) and repo.lower() not in core[3]


def _shows_head(core: Core, touch: Touch, repo: str) -> bool:
    """Whether the row is a `github.get_pull_request` outside the core repositories that showed a head, while the hub
    keeps those (`all_repositories`): each is registered. Every other read counts once per session and pull
    request."""
    if touch.type != "github.get_pull_request" or not core[2] or _core_repo(core, touch, repo):
        return False
    head = touch.result.get("head")
    return isinstance(head, Mapping) and _sha(head.get("sha")) is not None


def _sha(value: object) -> str | None:
    text = _text(value)
    return text if text is not None and SHA_RE.fullmatch(text) is not None else None


async def register(env: ContextEnv, touch: Touch, core: Core) -> str:
    """`done`, `retry`, `skipped` or `refused`; `core` the hub's answer of `core_repos` (required: no default)."""
    if touch.type in UNMOVED and touch.result.get("up_to_date") is True:
        return await _state(env, touch, "skipped", "pr_involvement_skipped reason=up_to_date")
    touch = await _current(env, touch)
    found = await target(env, touch, core)
    if isinstance(found, str):
        return await _state(env, touch, "skipped", f"pr_involvement_skipped reason={found}")
    repo, number, role = found
    if number is None:
        if env.now() - touch.created_at > RESOLVE_WINDOW:
            return await _state(env, touch, "skipped", "pr_involvement_skipped reason=no_pull_request")
        return await _retry(env, touch, "no_pull_request", waiting=True)
    return await _post(env, touch, (repo, number), role, core)


async def _current(env: ContextEnv, touch: Touch) -> Touch:
    """The operation with the role the store names now: one the round read as an adoption and that was decided to be its
    session's creation since is the creation from here on (`_decided`). A later decision makes it due again."""
    async with env.sessions.transaction() as conn:
        if not await _decided(conn, touch):
            return touch
    return replace(touch, result={key: value for key, value in touch.result.items() if key != "existing"})


def _sealed(touch: Touch, key: tuple[int, bytes], pull: tuple[str, int], role: str) -> dict[str, Any]:
    """The row of a pull request under the workgroup's current key, without anything in the clear."""
    (epoch, workgroup_key), (repo, number) = key, pull
    tag = crypto.pr_link_tag(crypto.pr_link_key(workgroup_key), repo, number)
    sealed = crypto.seal_pr_link(
        crypto.pr_link_body_key(workgroup_key),
        wg_id=touch.wg_id,
        epoch=epoch,
        tag=tag,
        task_id=touch.task_id,
        origin=f"device:{touch.session_id}",
        repo=repo,
        number=number,
        adopted=role == "adopted",  # no reader of the body takes the session for the creator
    )
    return {
        "session_id": touch.session_id,
        "operation_id": touch.operation_id,
        "epoch": epoch,
        "tag": tag,
        "role": role,
        "sealed": sealed,
    }


def release_id(session_id: str, repo: str, number: int) -> str:
    """The ID of the registration of a release pull request (`release`), always the same for it, formed as a UUIDv7."""
    digest = hashlib.sha256(f"release:{session_id}:{repo.lower()}#{number}".encode()).digest()[:16]
    value = int.from_bytes(digest, "big") & ~(0xF << 76) & ~(0x3 << 62)
    return str(UUID(int=value | (0x7 << 76) | (0x2 << 62)))


async def release(env: ContextEnv, owner: Mapping[str, str], pull: tuple[str, int], head: str) -> str | None:
    """Register the pull request `pull` at `head` the device's CI controller opened by a release rule, for the
    repository's fixed task `owner` (`org_id`, `wg_id`, `task_id`, `session_id`; ADR-4675): the hub keeps its state as
    that of every other pull request the platform created. None when there is nothing more to do - registered, now or
    before, one of a listed core repository, whose reader keeps it, or refused for good (one log line) -, else why it
    has to be asked again. The controller keeps what is not registered yet (`agent_runner.ci.controller`), so nothing is
    stored here."""
    repo, number = pull
    ident = release_id(owner["session_id"], repo, number)
    touch = Touch(
        operation_id=ident,
        session_id=owner["session_id"],
        task_id=owner["task_id"],
        wg_id=owner["wg_id"],
        org_id=owner["org_id"],
        type="release",
        params={},
        result={},
        created_at=env.now(),
        attempts=0,
        waits=0,
    )
    core = await core_repos(env)
    if isinstance(core, str):
        return "core_repos"
    if _core_repo(core, touch, repo):
        return None
    if not core[2]:
        return "all_repositories"  # the hub keeps no pull request outside the core repositories now
    async with env.sessions.transaction() as conn:
        key = await current_key(conn, env.sessions.storage_key, touch.wg_id)
    if key is None:
        return "key_missing"
    named = {"repo": repo, "number": number, "head_sha": head}
    return await _send_release(env, ident, {**_sealed(touch, key, pull, "created"), "pull": named, "release": True})


async def _send_release(env: ContextEnv, ident: str, body: dict[str, Any]) -> str | None:
    """`release` once the row is sealed."""
    try:
        await env.hub.request("POST", TARGET, body)
    except HubTransportError as failed:
        return failed.describe()
    except HubRefusal as refused:
        # an older hub does not know the field yet, and one whose switch went off after `release` read the list keeps no
        # pull request outside the core repositories now (`/release`)
        if refused.code in RETRY_CODES or prlinks.names(refused, "") or prlinks.names(refused, "/release"):
            return f"code={refused.code}"
        env.line(f"release_refused code={refused.code} id={ident}")
        return None
    env.line(f"release_registered id={ident}")
    return None


async def _post(env: ContextEnv, touch: Touch, pull: tuple[str, int], role: str, core: Core) -> str:
    """Seal and send the row of a known pull request (module docstring); `pull` in the clear only for a row of the
    core organization and a repository of its list (`core`)."""
    repo, number = pull
    async with env.sessions.transaction() as conn:
        key = await current_key(conn, env.sessions.storage_key, touch.wg_id)
    if key is None:
        return await _retry(env, touch, "key_missing")
    try:
        others = await prlinks.aliases(env, touch.wg_id, key[0], repo, number)
        body = _sealed(touch, key, pull, role)
    except CryptoError:
        return await _state(env, touch, "skipped", "pr_involvement_skipped reason=params")
    outside = core[2] and role in NOTED and not _core_repo(core, touch, repo)
    if outside and (head := await head_of(env, touch, repo)) is not None:
        body["pull"] = {"repo": repo, "number": number, "head_sha": head}  # outside the core repositories
    elif _listed(core, touch, repo):  # another organization's row stays opaque (ADR-650)
        body["pull"] = {"repo": repo, "number": number}
    ident = _number(touch.result.get("id")) if touch.type == "github.create_pull_request" else None
    if ident is not None and "pull" in body:  # GitHub's ID of the pull request created or taken over (ADR-695)
        body["pull"]["id"] = ident  # an older hub that refuses it gets the row without it (`prlinks.send`)
    if others:  # the tags under the other epochs (contracts/changes/PR-LINK-SAME.md, `prlinks.aliases`)
        body["aliases"] = others
    try:
        await prlinks.send(env, TARGET, body)
    except HubTransportError as failed:
        return await _retry(env, touch, failed.describe())
    except HubRefusal as refused:
        # a hub from before the change of role (`_raise` of `agent_hub.contexts.involvement`) refuses the creation an
        # adoption turned out to be as another role of its row: asked again until the hub is updated
        older = role == "created" and refused.code == "id_conflict"
        if older or refused.code in RETRY_CODES:
            return await _retry(env, touch, f"code={refused.code}")
        return await _state(env, touch, "refused", f"pr_involvement_refused code={refused.code}")
    return await _registered(env, touch, role)


async def _decided(conn: Any, touch: Touch) -> bool:
    """Whether the operation this round read as an adoption was decided to be its session's creation since
    (`operations.creations`): whatever became of the registration, it is due again at once as the creation it is."""
    found = touch.type == "github.create_pull_request" and touch.result.get("existing") is True
    return found and not await store.still_adopted(conn, touch.operation_id)


async def _registered(env: ContextEnv, touch: Touch, role: str) -> str:
    """The hub has the row: done, unless the adoption it was sent as was decided to be the creation meanwhile
    (`_decided`). A creation's link the hub refused or put off while an adoption held it is due again at once: the hub
    gave the session that link with this row, and the outcomes name it by the epoch and tag of its own registration."""
    linked = False
    async with env.sessions.transaction() as conn:
        again = await _decided(conn, touch)
        await store.involvement_state(conn, touch.operation_id, "pending" if again else "done", waited=again)
        if role == "created":
            linked = await store.link_again(conn, touch.operation_id)
    env.line(f"pr_involvement_registered role={role} operation_id={touch.operation_id}")
    if again:
        env.involved.set()
    if linked:
        env.wake.set()
    return "done"


async def _state(env: ContextEnv, touch: Touch, state: str, line: str) -> str:
    async with env.sessions.transaction() as conn:
        again = await _decided(conn, touch)
        await store.involvement_state(conn, touch.operation_id, "pending" if again else state, waited=again)
    if again:
        env.involved.set()
    env.line(f"{line} operation_id={touch.operation_id}")
    return state


async def _retry(env: ContextEnv, touch: Touch, why: str, *, waiting: bool = False) -> str:
    """Due again after the backoff: a failure of the hub as long as it lasts, the wait for a pull request (`waiting`)
    until `RESOLVE_WINDOW` ends (`register`). Each keeps its own count, which paces its own backoff. Due at once where
    the adoption was decided to be the creation meanwhile (`_decided`)."""
    delay = retry_delay(touch.waits if waiting else touch.attempts)
    next_at = env.now() + timedelta(seconds=delay)
    async with env.sessions.transaction() as conn:
        again = await _decided(conn, touch)
        await store.involvement_state(
            conn, touch.operation_id, "pending", next_at=None if again else next_at, waited=waiting
        )
    if again:
        env.involved.set()
    elif not waiting and delay <= SOON_S:  # the hub may only miss the operation's end, which is on its way (`outbox`)
        asyncio.get_running_loop().call_later(delay, env.involved.set)
    env.line(f"pr_involvement_retry operation_id={touch.operation_id} {why}")
    return "retry"


async def round(env: ContextEnv) -> int:
    """The due registrations, after one read of the hub's core repositories; without the hub's list nothing is sent
    and every due row takes the backoff of a failing hub (`_retry`: its attempts count, it is never given up), so the
    list is read again only when a row is due again - no schedule of its own."""
    async with env.sessions.transaction() as conn:
        # first, whichever round runs first after a restart: what is decided goes out as the creation it is
        decided = await creations.settle(conn)
        work = await store.involvement_work(conn, env.now())
    if decided:
        env.wake.set()  # this round tells who took part, the other one the links
    if not work:
        return 0
    core = await core_repos(env)
    for touch in work:
        if isinstance(core, str):
            await _retry(env, touch, f"core_repos {core}")
        else:
            await register(env, touch, core)
    env.involved.set()  # more may be due than one round takes; what failed waits for its own time, so this ends
    return len(work)
