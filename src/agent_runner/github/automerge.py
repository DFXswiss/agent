"""Auto-merge on the watching device: the records of attempts and the orders of the hub's answer (ADR-695 section 10,
`contracts/changes/ADR-695.md`; 05-runner.md section 11.5).

The hub decides auto-merge (ADR-820, E-76) and merges it with its own merge executor (ADR-1660); this module merges
nothing (RG-04, WP-29a: the owner's rule of 2026-12-21, ADR-1932 - a runner runs Lima VMs and decides nothing). A link
of the central watch (`github.watch`, ADR-608) whose assignment item carries `auto_merge` is a candidate the hub chose,
or one whose attempt's outcome the hub has not taken; for it the watch reports the outcome the device stored for an
attempt a device before WP-29a carried out (`item`), and carries out the answer's `ready` and `dispatch` with the merge
account the hub names (`identity_id`, an organization's company record, ADR-681) and with no other identity.

**Order** (`order_of`): the item's `auto_merge` as the contract gives it - `identity_id`, `protected_paths`,
`release_bases`, `checks` and `attempt` (null or `{id, head_key, facts_key, merge_method, head_sha}` and, for a
classed link, `change_class`; an attempt without a method of `ORDERED_METHODS` is out of form, one without the head in
the clear - of a hub before ADR-1316 P5 - is taken as a pending attempt, `unheaded_of`), and the flags `by_class` and
`finished` (true or absent). An order that misses a field or holds one out of form is no order (ADR-820 section 4,
`decision_missing`), never filled with a default of the device's own, and its attempt is not carried out. An
`identity_id` null, which the hub sends only for a link whose attempt's outcome it has not taken while the workgroup
holds the link (switch off, no valid merge account),
names no account: the device carries nothing out (with an `attempt` such an order is out of form).

**Pending attempt** (`pending_attempt`, `unbegun`): for every link whose outcome is pending and whose attempt the hub's
merge executor does not hold - a candidate or not - the hub sends `attempt` null and only the attempt's ID.
The device carries nothing out for it; an ID it has no row for it never began, so it writes the
row as `outdated` - the fact of its records - and a row it has stays as it is.
The oldest outcome the hub has not taken is reported as always (`outcome_of`), also without facts. A link the device
cannot open (`unopened_item`: no record of its session, no key of its epoch) carries nothing out and reads nothing: the
attempt its item names - `attempt` or `pending_attempt` - is taken as a pending one, and its report carries the oldest
outcome the hub has not taken.

**Settled** (`unreported`, `settle`): after each round the watch names the device's unreported attempt rows to the hub
(`POST /v1/device/auto-merge-attempts`, at most `SETTLE_PAGE`) and marks reported, also without an outcome, exactly
those the hub answers it no longer awaits - it took their outcomes (the answer of the report was lost) or no link waits
for them any more (no auto-merge any more, another device, the link removed). The hub decides; the device records it.

**Facts**: none. The hub builds the facts of a candidate itself (ADR-1316 P5, `agent_hub.automerge.hubfacts`, with its
reader's read-only App and its copies of the rules this module once applied, `agent_hub.automerge.rules`); a report
item carries the outcome of an attempt and `facts` null for a hub before it (`item`, `report`). The workgroup's
protected branches, merge criteria and separate duties and decision D4 are the hub's executor's to check
(`agent_hub.mergepolicy`, ADR-1316 D-7).

**Dispatch** (`dispatch`): the hub's answer may order the start of the CI gate of ADR-902 for a head without light
checks (`{head_key, workflow}`); the device starts it with the merge account (`DISPATCH_TYPE`, `actions: write`) by
`workflow_dispatch` on the default branch with the input `pr`, only while the head is still the ordered one, and
never twice for one order. A repository without that workflow (GitHub's `404` of the start) is told to the task
(`NO_WORKFLOW`), since nothing else would show why the light checks never start; any other failed call is told as
well, with its code (`NOT_DISPATCHED`, `failure_code`), because the hub does not order the start again for that head.

**Ready** (`ready`): the hub's answer may order a finished draft marked ready for review (`{head_key}`); the device
marks it with the merge account (`READY_TYPE`, the GraphQL mutation of `pull_update.TO_READY`) only while the head is
still the ordered one and the pull request still a draft, never twice for one order, and only after its own Ready rule
passed for that head (`ready_rule`, ADR-1298; a refusal is told as `READY_REFUSED` with `ready_rule=<code>`). Its
light checks are then started by a later `dispatch`, as for any pull request that is no draft. The hub's `readied`
notice is handed only when the mutation went through; a failed call is told instead, with its code (`NOT_READY`):
the pull request is still a draft and the hub does not order it again for that head.

**Told** (`tell_text`): the answer's `tell` (merged, refused, stopped, readied, or the reason that holds a finished
head) is written as a notice here, with the repository, the number and the head the tell names in the clear
(`head_sha`; `UNKNOWN_HEAD` without one) and a red guard in the words of the source the hub's facts name
(`guard_source`, `GUARD_TEXTS`), and the watch hands it to the link's session; the hub never sees the text.

**Attempt** (RG-04, WP-29a): the device never merges. An `attempt` an older hub still orders - in the assignment or in
the answer of a report (`watch.answered`) - is recorded like a pending one: `outdated` when the device has no row for
it (`unbegun`), with no GitHub read or write, and reported; the hub takes `outdated` without counting it and hands the
link to its own merge executor. A row a device before WP-29a wrote when it began an attempt keeps its outcome until the
hub took the report that carried it (`outcome_of`, `acknowledge`); a row without an outcome (that device stopped
during its merge call, or the call's answer was lost) is settled by the pull request itself, read with the merge
account: `merged` when GitHub reports it merged at exactly the head the row recorded (`merged_now`), else `outdated`
with `upstream_error` - so while the order names no merge account (`identity_id` null), or the device cannot open the
link, it is reported only once the account is valid again and the link opens - unless the hub answers that it no
longer awaits it ("Settled"). The wipe of a closed task keeps the task's rows until each is reported
(`agent_runner.taskwipe.wipe`, gate `auto_merge`), unless the device recorded the task `gone`: the hub never ends an
attempt of a task the device may no longer read, so those rows go with the wipe.

**Consumer** (incident of 2026-12-15): the round's reads of a link (an outcome settled from the pull request; the
facts are the hub's, ADR-1316 P5) are the type of work `KIND` (`quota.CALLER`, set by `watch._auto_merge`), one of
`quota.BACKGROUND_KINDS`: nobody waits for them at the moment, so they wait below the background floor like the
conflict watch's, and the meter counts them as their own consumer
(`agent_runner_github_requests_total{type="auto_merge"}`).
The hub's orders for a finished pull request are not such work (incident of 2026-12-22): `ready` and `dispatch` run as
their own types `READY_TYPE` and `DISPATCH_TYPE`, which are in `quota.WRITE_KINDS`, so their reads of the head, the
draft and the reviews are the pre-checks of their write and are never held - before, they ran as `other` in the read
lane, and a held read lost the hub's order of the head.

Nothing is logged with a repository, branch or path.
"""

from __future__ import annotations

import base64
import contextlib
import re
from collections.abc import AsyncIterator, Iterable, Mapping
from dataclasses import dataclass
from typing import Any

from agent_cli.pr_guard_config import load_pr_guard_config
from agent_runner.credentials import acting, identities
from agent_runner.crypto import prnotice
from agent_runner.github import (
    app,
    ops,
    pull_update,
    quota,
    ready_rule,
    stand_in,
)
from agent_runner.github.client import GitHubClient, GitHubError
from agent_runner.operations import settings as workgroup_settings
from agent_runner.operations.rules import branch_valid
from agent_runner.operations.settings import WorkgroupSettings
from agent_runner.sessions import records
from agent_runner.sessions.env import SessionEnv

CONFIG_PATH = ".github/pr-guard.json"
CLASS_NAMES = ("markdown", "tests")
"""The classes in the order they are tried: a head of `.md` files the tests class also takes is `markdown`."""
KIND = "auto_merge"
"""The type of work of the round's reads of a link (module docstring, "Consumer"; one of
`quota.BACKGROUND_KINDS`)."""
ORDERED_METHODS = ("merge", "squash")
"""The merge methods an attempt may name (the hub's choice, `auto_merge_order.merge_method`)."""
DISPATCH_TYPE = "github.ci_dispatch"
"""The scope of the client that starts the CI gate (`app.WANTED`: `actions: write`, `dispatch`)."""
NO_WORKFLOW = "no_workflow"
"""The device's own notice of a `dispatch` GitHub answered `404`: the repository has no such workflow (`dispatch`)."""
NOT_DISPATCHED = "dispatch_failed"
"""The device's own notice of a `dispatch` whose call failed otherwise, with the failure's code (`dispatch`)."""
NOT_READY = "not_ready"
"""The device's own notice of a `ready` whose call failed, with the failure's code: the pull request is still a draft
(`ready`)."""
READY_REFUSED = "ready_refused"
"""The device's own notice of a `ready` its Ready rule refused (ADR-1298), with `ready_rule=<code>`: the pull request
is still a draft (`ready`)."""
READY_TYPE = "github.ci_ready"
"""The scope of the client that marks a draft ready for review (`app.WANTED`: `pull_requests` and `contents` write,
`ready`)."""
WORKFLOW_RE = re.compile(r"^[A-Za-z0-9._-]{1,100}\.ya?ml$")
READS = ("pull_requests", "issues", "checks", "statuses", "actions")
"""What the facts' client reads beyond `contents` (`app.reading`): the pull request, its files, reviews, comments,
commits and timeline, the head's check runs, statuses and workflow runs (the repository activity is `contents`)."""
MERGED, REFUSED, OUTDATED = "merged", "refused", "outdated"
WRITE_ROLES = frozenset({"admin", "maintain", "write"})
"""The permissions of a collaborator whose approval counts (`may_write`)."""
UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
KEY_RE = re.compile(r"^[A-Za-z0-9_-]{42}[AEIMQUYcgkosw048]$")
NAME_MAX = 1024


class Unread(Exception):
    """A source every fact needs (the trusted configuration) does not read in its form: no facts."""


@dataclass(frozen=True)
class Attempt:
    id: str
    head_key: str
    facts_key: str
    merge_method: str = "merge"
    """The method of the merge call the hub chose (module docstring, "Attempt"); an order without it is out of
    form."""
    head_sha: str = ""
    """The head the hub ordered the merge of, in the clear (ADR-1316 P5: the hub's own facts); an order without it is
    out of form."""
    change_class: str | None = None
    """The class of the head the hub decided on (`markdown`, `tests`) for a link it merges by its class
    (`Order.by_class`, module docstring "Classes"), read for the order's form only: a device of WP-29a writes no merge
    comment and records the attempt `outdated`; None for any other attempt."""


@dataclass(frozen=True)
class Order:
    """The hub's `auto_merge` of an assignment item (module docstring, "Order")."""

    identity_id: str | None
    protected_paths: tuple[str, ...]
    release_bases: frozenset[str]
    checks: tuple[str, ...]
    attempt: Attempt | None
    pending: str | None = None
    """The ID of `pending_attempt`: reported, never carried out (module docstring, "Pending attempt")."""
    by_class: bool = False
    """Neither the setting nor the mode wants the link: an older hub's order names its head's class (module docstring,
    "Classes"); read for its form only, since a device of WP-29a merges nothing and writes no merge comment."""
    finished: bool = False
    """The hub merges by the owner's rule of 2026-12-14 on its own facts (ADR-1316 P5); read for its form only."""


@dataclass(frozen=True)
class Keys:
    """`k_head` and `k_facts` of the link's workgroup epoch (`crypto.prnotice`)."""

    head: bytes
    facts: bytes


@dataclass(frozen=True)
class Target:
    """One link the watch reads for auto-merge (`watch.Link`'s part of it)."""

    wg_id: str
    epoch: int
    tag: str
    task_id: str
    session_id: str
    repo: str
    number: int
    keys: Keys

    @property
    def key(self) -> tuple[str, int, str]:
        return (self.wg_id, self.epoch, self.tag)


def keys_of(workgroup_key: bytes) -> Keys:
    return Keys(prnotice.head_mac_key(workgroup_key), prnotice.facts_mac_key(workgroup_key))


def _names(value: object, low: int, high: int) -> tuple[str, ...] | None:
    if not isinstance(value, list) or not low <= len(value) <= high:
        return None
    if not all(isinstance(item, str) and 0 < len(item) <= NAME_MAX for item in value):
        return None
    return tuple(value)


def attempt_of(value: object) -> Attempt | None:
    """An attempt `{id, head_key, facts_key, merge_method, head_sha}` in its form, else None (also without a method of
    `ORDERED_METHODS` or without the head in the clear: the device chooses none of its own and reads no head key)."""
    if not isinstance(value, Mapping):
        return None
    ident, head, facts = value.get("id"), value.get("head_key"), value.get("facts_key")
    method, sha = value.get("merge_method"), value.get("head_sha")
    if not isinstance(ident, str) or not UUID_RE.fullmatch(ident) or method not in ORDERED_METHODS:
        return None
    if not isinstance(head, str) or not KEY_RE.fullmatch(head) or not isinstance(facts, str):
        return None
    if not isinstance(sha, str) or not ops.SHA_RE.fullmatch(sha):
        return None
    change = value.get("change_class")
    if change is not None and change not in CLASS_NAMES:
        return None
    return Attempt(ident, head, facts, str(method), sha, change) if KEY_RE.fullmatch(facts) else None


def unheaded_of(value: object) -> str | None:
    """The ID of an attempt in its form but without the head in the clear - an order of a hub before ADR-1316 P5, which
    keyed the head with the device's own key -, else None. It is never carried out: the device records it `outdated`
    and reports it (`order_of`, `unbegun`), so a link the previous hub left `merging` is released under the new hub."""
    if not isinstance(value, Mapping) or value.get("head_sha") is not None:
        return None
    found = attempt_of({**value, "head_sha": "0" * 40})
    return None if found is None else found.id


def pending_of(value: object) -> str | None:
    """The ID of a `pending_attempt` `{id}` in its form, else None."""
    if not isinstance(value, Mapping) or set(value) != {"id"}:
        return None
    ident = value["id"]
    return ident if isinstance(ident, str) and UUID_RE.fullmatch(ident) else None


def order_of(value: object) -> Order | None:
    """The order of an item's `auto_merge` (module docstring), None when a field is missing or out of form: also an
    `attempt` without a merge account, or with a `pending_attempt`."""
    if not isinstance(value, Mapping):
        return None
    identity, attempt = value.get("identity_id", ...), value.get("attempt", ...)
    paths = _names(value.get("protected_paths"), 1, 64)
    bases = _names(value.get("release_bases"), 1, 16)
    checks = _names(value.get("checks"), 0, 20)
    if identity is not None and (not isinstance(identity, str) or not UUID_RE.fullmatch(identity)):
        return None
    # the contract knows only `by_class: true`, `finished: true` and `read_errors: true` (absent otherwise); this
    # device reads no facts, so a hub's `read_errors` (before ADR-1316 P5 built the facts) asks it for nothing
    flags = ("by_class", "finished", "read_errors")
    flags_out_of_form = any(name in value and value[name] is not True for name in flags)
    if attempt is ... or paths is None or bases is None or checks is None or flags_out_of_form:
        return None
    ordered = attempt_of(attempt)
    # an attempt of a hub before ADR-1316 P5 (no head in the clear) is taken as a pending one: recorded `outdated` and
    # reported, never carried out (`unheaded_of`)
    unheaded = None if attempt is None or ordered is not None else unheaded_of(attempt)
    if attempt is not None and ((ordered is None and unheaded is None) or identity is None):
        return None
    pending = unheaded
    if "pending_attempt" in value:
        pending = pending_of(value["pending_attempt"])
        if pending is None or ordered is not None or unheaded is not None:
            return None
    return Order(identity, paths, frozenset(bases), checks, ordered, pending, "by_class" in value, "finished" in value)


# -- the facts -------------------------------------------------------------------------------------------------------


async def trusted_config(client: GitHubClient, repo: str, default_branch: str) -> dict[str, Any]:
    """The `.github/pr-guard.json` of the default branch's tip, `{}` when there is none; `Unread` for one that is no
    file of a JSON object."""
    try:
        answer = await client.request("GET", f"/repos/{repo}/contents/{CONFIG_PATH}", params={"ref": default_branch})
    except GitHubError as error:
        if error.kind == "not_found":
            return {}
        raise
    content = answer.data.get("content") if isinstance(answer.data, dict) else None
    if not isinstance(content, str):
        raise Unread("no file")
    try:
        # the guard's own schema (`pr_guard_config.load_pr_guard_config`): a file the guard refuses is no facts
        return load_pr_guard_config(base64.b64decode(content).decode("utf-8"))
    except (ValueError, UnicodeDecodeError):  # `PrGuardConfigError` is a `ValueError`
        raise Unread("out of form") from None


def required_lifecycle(
    config: Mapping[str, Any], base_ref: str, labels: frozenset[str]
) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """The workflows and the checks the trusted file's `lifecycle` requires of the pull request (module docstring,
    `checks`), as `agent_cli.pr_lifecycle` selects them: `required_workflows`, each of `conditional_workflows` whose
    `base_branches` name the base or whose `labels_any` name a label of the pull request, and the `required_checks` of
    those workflows; nothing without a `lifecycle`. Whether it is `enabled` does not matter: what the repository
    requires holds for an automatic merge (`load_pr_guard_config` checked the form)."""
    lifecycle = config.get("lifecycle")
    if not isinstance(lifecycle, Mapping):
        return (), ()
    paths = set(lifecycle["required_workflows"])
    for condition in lifecycle.get("conditional_workflows", []):
        if base_ref in condition["base_branches"] or labels & set(condition["labels_any"]):
            paths.add(condition["workflow"])
    checks = lifecycle.get("required_checks", {})
    ordered = tuple(sorted(paths))
    return ordered, tuple(name for path in ordered for name in checks.get(path, []))


def check_matches(name: object, required: str) -> bool:
    """`agent_cli.pr_lifecycle.required_check_matches` (that module is not the runner's to import): the exact name, or
    the job of a reusable workflow, `<required> / <called>`; another prefix (`Testing` for `Test`) does not match."""
    return isinstance(name, str) and (name == required or name.startswith(required + " / "))


def _worst(states: Iterable[str]) -> str:
    """`failure` when a state is neither `success` nor `pending`, else `pending` when one is, else `success`."""
    found = set(states)
    if found - {"success", "pending"}:
        return "failure"
    return "pending" if "pending" in found else "success"


def workflows_state(paths: tuple[str, ...], runs: list[dict[str, Any]]) -> str:
    """The required workflows over the workflow runs of the head and the merge commit (`_workflow_runs`): the newest run
    of each (`created_at`, then ID) decides, except a skipped one while an older run of it did work; only `success`
    passes, another conclusion is `failure`, a workflow without a run or whose run still goes `pending`. So the newest
    run that did work decides, and only without one the newest skipped run (`_newest`; of two runs at the same time the
    one GitHub listed first)."""
    states: list[str] = []
    for path in paths:
        own = [run for run in runs if run["path"] == path]
        worked = [run for run in own if not _skipped(run)]
        deciding = _newest(worked or own)
        if deciding is None or deciding["status"] != "completed":
            states.append("pending")
        else:
            states.append(str(deciding["conclusion"]))
    return _worst(states)


def _newest(runs: list[dict[str, Any]]) -> dict[str, Any] | None:
    """The run with the latest `created_at`, then the highest ID (`_workflow_runs`), read in GitHub's listing; None
    without a run."""
    found: dict[str, Any] | None = None
    for run in runs:
        if found is None or run["order"] > found["order"]:
            found = run
    return found


def _skipped(run: Mapping[str, Any]) -> bool:
    """A completed run GitHub concluded `skipped`: no job of it ran."""
    return bool(run["status"] == "completed" and run["conclusion"] == "skipped")


async def _branches(client: GitHubClient, repo: str, pull: Mapping[str, Any]) -> tuple[str, str]:
    """The base branch and the repository's default branch (the pull request names it, else `GET /repos/{r}`)."""
    base = ops.obj(pull.get("base"))
    base_ref, default = base.get("ref"), ops.obj(base.get("repo")).get("default_branch")
    if not branch_valid(default):
        default = ops.obj((await client.request("GET", f"/repos/{repo}")).data).get("default_branch")
    if not branch_valid(base_ref) or not branch_valid(default):
        raise ops.invalid()
    return str(base_ref), str(default)


def _labels(pull: Mapping[str, Any]) -> frozenset[str]:
    """The names of the pull request's labels (none when GitHub lists none in its form)."""
    found = pull.get("labels")
    if not isinstance(found, list):
        return frozenset()
    return frozenset(name for name in (ops.obj(label).get("name") for label in found) if isinstance(name, str))


async def may_write(client: GitHubClient, repo: str, login: str) -> bool:
    """Whether GitHub names `login` a collaborator with write, maintain or admin permission on the repository
    (`GET /repos/{r}/collaborators/{login}/permission`, its `role_name` or `permission`); one that does not read is
    not."""
    try:
        data = ops.obj((await client.request("GET", f"/repos/{repo}/collaborators/{login}/permission")).data)
    except GitHubError:
        return False
    return data.get("role_name") in WRITE_ROLES or data.get("permission") in WRITE_ROLES


# -- the device's records ----------------------------------------------------------------------------------------------

UNBEGUN = (
    "INSERT INTO runner.auto_merge_attempt (id, task_id, wg_id, epoch, tag, outcome, done_at)"
    " VALUES (%s, %s, %s, %s, %s, 'outdated', now()) ON CONFLICT (id) DO NOTHING RETURNING id"
)
FINISH = "UPDATE runner.auto_merge_attempt SET outcome = %s, code = %s, done_at = now() WHERE id = %s"
UNREPORTED = (
    "SELECT id::text, outcome, code, head_sha FROM runner.auto_merge_attempt WHERE wg_id = %s AND epoch = %s"
    " AND tag = %s AND reported_at IS NULL ORDER BY created_at, id LIMIT 1"
)
ACKNOWLEDGE = (
    "UPDATE runner.auto_merge_attempt SET reported_at = now() WHERE id = ANY(%s::uuid[]) AND outcome IS NOT NULL"
    " AND reported_at IS NULL"
)
SETTLED_TARGET = "/v1/device/auto-merge-attempts"
"""The hub's route that names the attempts it no longer awaits (module docstring, "Settled")."""
SETTLE_PAGE = 100
"""The IDs of one question (the route's `ids`, at most 100)."""
OPEN = "SELECT id::text FROM runner.auto_merge_attempt WHERE reported_at IS NULL ORDER BY created_at, id LIMIT %s"
SETTLE = "UPDATE runner.auto_merge_attempt SET reported_at = now() WHERE id = ANY(%s::uuid[]) AND reported_at IS NULL"


async def unbegun(env: SessionEnv, target: Target, attempt_id: str) -> bool:
    """An attempt this device has no row for - pending, or ordered by an older hub - was never begun here: its row is
    written `outdated` (module docstring, "Pending attempt" and "Attempt"); True when it was written, False when the
    device has a row for it (kept as it is)."""
    async with env.transaction() as conn:
        cur = await conn.execute(UNBEGUN, (attempt_id, target.task_id, target.wg_id, target.epoch, target.tag))
        return await cur.fetchone() is not None


async def finish(env: SessionEnv, attempt_id: str, outcome: str, code: str | None) -> None:
    async with env.transaction() as conn:
        await conn.execute(FINISH, (outcome, code, attempt_id))


async def acknowledge(env: SessionEnv, ids: list[str]) -> None:
    """The hub took the reports that carried these outcomes: they are reported no more (the rows stay, so an ID is
    never carried out twice)."""
    if ids:
        async with env.transaction() as conn:
            await conn.execute(ACKNOWLEDGE, (ids,))


async def unreported(env: SessionEnv) -> list[str]:
    """The IDs of the attempt rows the hub has not taken yet, the oldest first (at most `SETTLE_PAGE`)."""
    async with env.transaction() as conn:
        cur = await conn.execute(OPEN, (SETTLE_PAGE,))
        return [str(row[0]) for row in await cur.fetchall()]


async def settle(env: SessionEnv, ids: list[str]) -> None:
    """The hub no longer awaits these attempts (module docstring, "Settled"): their rows are reported no more - also a
    row without an outcome - and stay, so an ID is never carried out twice."""
    if ids:
        async with env.transaction() as conn:
            await conn.execute(SETTLE, (ids,))


# -- the merge account -------------------------------------------------------------------------------------------------


async def identity_data(context: Any, identity_id: str) -> dict[str, Any] | None:
    """The data of the merge account's record for `ops.identity_client`; None when it is no company record of an
    organization this device can fetch."""
    found = await identities.meta(context, identity_id)
    if found is None or found.owner_kind != identities.ORG:
        return None
    return {"github_identity": found.id, "identity_owner": found.owner, "identity_kind": identities.ORG}


async def scope_of(env: SessionEnv, target: Target) -> tuple[Any, WorkgroupSettings] | None:
    """The stand-in operation of the link's task (acting for the task owner while the owner writes in the workgroup,
    ADR-636, as the watch reads) and the workgroup's settings; None for a session this device does not hold, an owner
    who left and a repository outside the workgroup's list."""
    async with env.transaction() as conn:
        session = await records.get(conn, target.session_id)
        owner = None if session is None else await acting.writing_owner(env.context, conn, session)
        settings = None if session is None else await workgroup_settings.load(conn, env.storage_key, session.wg_id)
    if session is None or owner is None or settings is None or not settings.allows(target.repo):
        return None
    return stand_in.Stand(owner, session.wg_id, task_id=session.task_id, session_id=session.id), settings


@contextlib.asynccontextmanager
async def merger_client(
    env: SessionEnv, target: Target, order: Order, op_type: str, reads: tuple[str, ...] = ()
) -> AsyncIterator[tuple[GitHubClient, WorkgroupSettings]]:
    """A client of the merge account scoped to the link's repository (`op_type`, with `reads` to read), and the
    workgroup's settings; `ops.NotConnected` when there is none (also when the order names no merge account)."""
    if order.identity_id is None:
        raise ops.NotConnected
    scope = await scope_of(env, target)
    data = None if scope is None else await identity_data(env.context, order.identity_id)
    if scope is None or data is None:
        raise ops.NotConnected
    operation, settings = scope
    with app.reading(*reads):
        async with ops.identity_client(env.context, ops.on_repo(operation, target.repo, op_type), data) as client:
            yield client, settings


async def merged_now(env: SessionEnv, target: Target, order: Order, head_sha: str | None) -> bool | None:
    """Whether GitHub reports the pull request merged at exactly `head_sha`, the head the hub ordered the attempt for
    (a merge of another head, a person's merge of a newer one, is no outcome of the attempt: False); None when it
    cannot be read. Without a head - a row written before the device recorded it in the clear (ADR-1316 P5) - no merge
    can be the attempt's: False (Review 2 of #1228 at 92738b7, fail closed)."""
    try:
        async with merger_client(env, target, order, ops.READ_CONTENTS, READS) as (client, _settings):
            pull = ops.obj((await client.request("GET", f"/repos/{target.repo}/pulls/{target.number}")).data)
    except Exception:
        return None
    if pull.get("merged") is not True or head_sha is None:
        return False
    return ops.obj(pull.get("head")).get("sha") == head_sha


async def outcome_of(env: SessionEnv, target: Target, order: Order | None) -> dict[str, Any] | None:
    """The oldest outcome of the link the hub has not taken yet, as the report carries it; a row without an outcome (a
    device before WP-29a stopped during its merge call, or the call's answer was lost) is settled first by the pull
    request (`merged_now`) - None while that cannot be read."""
    async with env.transaction() as conn:
        cur = await conn.execute(UNREPORTED, target.key)
        row = await cur.fetchone()
    if row is None:
        return None
    ident, outcome, code, recorded = str(row[0]), row[1], row[2], row[3]
    if outcome is None:
        # the head of the attempt - the order's when it still names it, else the one its row recorded (an attempt the
        # order names only by its ID) - so only a merge of exactly that head is its outcome
        ordered = order.attempt if order is not None and order.attempt is not None else None
        head = ordered.head_sha if ordered is not None and ordered.id == ident else recorded
        merged = None if order is None else await merged_now(env, target, order, head)
        if merged is None:
            return None
        # not merged after a merge call without a clear answer: `outdated` with `upstream_error`, which the hub counts
        # against the head like a refusal, so a GitHub that keeps failing stops the link (`agent_hub.automerge.store`)
        outcome, code = (MERGED, None) if merged else (OUTDATED, "upstream_error")
        await finish(env, ident, outcome, code)
    return {"id": ident, "outcome": str(outcome), "code": code}


async def item(env: SessionEnv, target: Target, raw: object) -> dict[str, Any]:
    """The `auto_merge` of the link's report item: the outcome the hub has not taken yet (module docstring); nothing is
    carried out - the attempt the order names, ordered (an older hub) or pending, is recorded `outdated` when the device
    has no row for it (`unbegun`) - and the outcome is reported. The device reads no facts (ADR-1316 P5: the hub builds
    them itself), so the item carries the attempt and `facts` null (`report`)."""
    order = order_of(raw)
    if order is not None:
        named = order.pending if order.attempt is None else order.attempt.id
        if named is not None:
            # an ordered attempt (only an older hub sends one) is never carried out: recorded `outdated` like a pending
            # one without a row, with no GitHub write (module docstring, "Attempt")
            await unbegun(env, target, named)
    return report(await outcome_of(env, target, order))


def report(attempt: dict[str, Any] | None) -> dict[str, Any]:
    """The `auto_merge` of a report item: the attempt's outcome and `facts` null. A hub before ADR-1316 P5 requires the
    field `facts` (null: none read), so the device sends it until the contract drops it; the hub of this change takes
    it in its form and ignores it."""
    return {"facts": None, "attempt": attempt}


# -- the orders of the answer: the light checks and the notice to the task ---------------------------------------------


async def dispatch(
    env: SessionEnv, target: Target, order: Order, wanted: object, told: list[dict[str, Any]] | None = None
) -> bool:
    """Start the CI gate the hub ordered in its answer (`dispatch {head_key, workflow}`, module docstring "Dispatch"):
    with the merge account, only while the pull request's head is the one of `head_key` - `POST
    /actions/workflows/{workflow}/dispatches` on the default branch with the input `pr`. The gate checks the Review 1
    comment of the head itself and dispatches the light workflows for exactly that head. False when the order is out
    of form, names no merge account, the head moved or any call failed (nothing is tried again: the hub orders once per
    head). GitHub's `404` of the start itself means the repository has no such workflow: then a notice to the task
    (`no_workflow`, `TELL_TEXTS`) is added to `told`, because nothing else would show why its checks never start; any
    other failure of a call adds the notice `dispatch_failed` with its code (`failure_code`, for example GitHub's `403`
    of a merge account without `actions: write`)."""
    head_key, workflow = _field(wanted, "head_key"), _field(wanted, "workflow")
    wanted_sha = _field(wanted, "head_sha")
    if order.identity_id is None or not isinstance(head_key, str) or not KEY_RE.fullmatch(head_key):
        return False
    if not isinstance(workflow, str) or not WORKFLOW_RE.fullmatch(workflow):
        return False
    if not isinstance(wanted_sha, str) or not ops.SHA_RE.fullmatch(wanted_sha):
        return False  # the head in the clear the hub names (ADR-1316 P5): the device reads no head key of its own
    started = False
    caller = quota.CALLER.set((DISPATCH_TYPE, target.session_id))  # the write lane (`quota.WRITE_KINDS`)
    try:
        async with merger_client(env, target, order, DISPATCH_TYPE) as (client, _settings):
            pull = ops.obj((await client.request("GET", f"/repos/{target.repo}/pulls/{target.number}")).data)
            head = ops.text(ops.obj(pull.get("head")).get("sha"), ops.SHA_RE)
            if head != wanted_sha:
                env.log(f"runner.github auto_merge dispatch_moved session_id={target.session_id}")
                return False
            _base, default = await _branches(client, target.repo, pull)
            body = {"ref": default, "inputs": {"pr": str(target.number)}}
            started = True
            await client.request("POST", f"/repos/{target.repo}/actions/workflows/{workflow}/dispatches", body=body)
    except Exception as exc:  # the order of one head only: the hub does not order it again for the same head
        env.log(f"runner.github auto_merge dispatch_failed session_id={target.session_id} error={type(exc).__name__}")
        if told is not None:
            missing = started and isinstance(exc, GitHubError) and exc.status == 404
            event = NO_WORKFLOW if missing else NOT_DISPATCHED
            code = None if missing else failure_code(exc)
            told.append(
                {
                    "event": event,
                    "reason": None,
                    "code": code,
                    "head_key": head_key,
                    "head_sha": wanted_sha,
                    "workflow": workflow,
                }
            )
        return False
    finally:
        quota.CALLER.reset(caller)
    env.log(f"runner.github auto_merge dispatched session_id={target.session_id}")
    return True


async def ready(
    env: SessionEnv, target: Target, order: Order, wanted: object, told: list[dict[str, Any]] | None = None
) -> bool:
    """Mark the draft ready for review as the hub ordered in its answer (`ready {head_key}`, module docstring "Ready"):
    with the merge account, only while the pull request's head is the one of `head_key` and it is still a draft - the
    GraphQL mutation `markPullRequestReadyForReview` with its node id (`pull_update.TO_READY`; the REST API cannot
    change it), and only under the permit of the device's own Ready rule (`ready_rule.check`, ADR-1298: Review 1 and a
    clean Review 2 comment of exactly the head read here, never while a person's draft hold stands, ADR-1905), since the
    GitHub client refuses the mutation without one. True only when the mutation went
    through. False when the order is out of form, names no merge account, the head moved, the pull request is no draft
    any more, the Ready rule refuses or any call failed (nothing is tried again: the hub orders once per head); a
    refusal of the rule adds the notice `ready_refused` with `ready_rule=<code>`, a failed call the notice `not_ready`
    with its code (`failure_code`) to `told`, because the task would otherwise wait for a draft nobody marks ready."""
    head_key, wanted_sha = _field(wanted, "head_key"), _field(wanted, "head_sha")
    keyed = isinstance(head_key, str) and KEY_RE.fullmatch(head_key) is not None
    # the head in the clear the hub names (ADR-1316 P5): the device reads no head key of its own
    named = isinstance(wanted_sha, str) and ops.SHA_RE.fullmatch(wanted_sha) is not None
    if order.identity_id is None or not keyed or not named:
        return False
    caller = quota.CALLER.set((READY_TYPE, target.session_id))  # the write lane (`quota.WRITE_KINDS`)
    try:
        async with merger_client(env, target, order, READY_TYPE) as (client, _settings):
            pull = ops.obj((await client.request("GET", f"/repos/{target.repo}/pulls/{target.number}")).data)
            head = ops.text(ops.obj(pull.get("head")).get("sha"), ops.SHA_RE)
            if head != wanted_sha:
                env.log(f"runner.github auto_merge ready_moved session_id={target.session_id}")
                return False
            if pull.get("draft") is not True:
                return False  # a person marked it ready meanwhile: nothing to do
            try:
                found = await ready_rule.check(client, target.repo, target.number, pull)
            except ready_rule.Denied as denied:  # the device's own Ready rule (ADR-1298), whatever the hub decided
                env.log(f"runner.github auto_merge ready_refused session_id={target.session_id} code={denied.code}")
                if told is not None:
                    code = f"{ready_rule.PREFIX}{denied.code}"
                    told.append(
                        {
                            "event": READY_REFUSED,
                            "reason": None,
                            "code": code,
                            "head_key": head_key,
                            "head_sha": wanted_sha,
                        }
                    )
                return False
            with ready_rule.permit(found):
                await client.graphql(pull_update.TO_READY, {"id": found.node_id})
    except Exception as exc:  # the order of one head only: the hub does not order it again for the same head
        env.log(f"runner.github auto_merge ready_failed session_id={target.session_id} error={type(exc).__name__}")
        if told is not None:
            told.append(
                {
                    "event": NOT_READY,
                    "reason": None,
                    "code": failure_code(exc),
                    "head_key": head_key,
                    "head_sha": wanted_sha,
                }
            )
        return False
    finally:
        quota.CALLER.reset(caller)
    env.log(f"runner.github auto_merge readied session_id={target.session_id}")
    return True


def failure_code(exc: BaseException) -> str:
    """The code of a failed `ready` or `dispatch` in its notice: GitHub's HTTP status (`GitHub 403`), else GitHub's
    closed kind of the failure (`GitHub unreachable`), else the class name of the error (no message: it could carry a
    repository or path)."""
    if isinstance(exc, GitHubError):
        return f"GitHub {exc.status}" if exc.status is not None else f"GitHub {exc.kind}"
    return type(exc).__name__


def _field(value: object, key: str) -> object:
    return value.get(key) if isinstance(value, Mapping) else None


TELL_TEXTS: Mapping[str, str] = {
    "merged": (
        "The hub merged pull request {repo}#{number} at head {head}: Review 1 and Review 2 were clean on exactly that"
        " head and every auto-merge condition held (ADR-695, owner decision of 2026-12-14). Nothing is left to do for"
        " its merge."
    ),
    "refused": (
        "{refuser} refused the hub's merge of pull request {repo}#{number} at head {head} ({code}). The hub orders it"
        " again on new facts of the head and stops after three refusals."
    ),
    "stopped": (
        "The hub stopped merging pull request {repo}#{number} at head {head} after three refused merges ({code}); the"
        " last refusal came from {refuser_lower}. A person decides now: once the cause is fixed, a person sets the pull"
        " request's auto-merge again or merges it."
    ),
    "readied": (
        "Pull request {repo}#{number} is finished at head {head} (Review 1 and Review 2 clean), so the hub had the"
        " draft marked ready for review; the hub merges it once every condition holds on that head, its light checks"
        " among them."
    ),
    "waiting": (
        "Pull request {repo}#{number} is finished at head {head} (Review 1 and Review 2 clean), but the hub cannot"
        " merge it: {reason}. Fix it with a new head, or ask a person; the hub merges by itself once it holds."
    ),
    NO_WORKFLOW: (
        "The hub had the light checks of pull request {repo}#{number} at head {head} started, but the repository has"
        " no workflow {workflow} on its default branch (GitHub answered 404), so they never start and the hub cannot"
        " merge it. Ask a person to add the CI gate of ADR-902 or to start the checks by hand."
    ),
    NOT_DISPATCHED: (
        "The hub had the light checks of pull request {repo}#{number} at head {head} started, but the start with the"
        " workgroup's merge account failed ({code}), so they did not start and the hub does not start them again for"
        " this head. Ask an admin of the organization to grant the merge account `Actions: write`, or push a new head"
        " or start the checks by hand."
    ),
    NOT_READY: (
        "Pull request {repo}#{number} is finished at head {head} (Review 1 and Review 2 clean), but marking the draft"
        " ready for review with the workgroup's merge account failed ({code}), so it is still a draft and the hub does"
        " not try again for this head. Ask an admin of the organization to grant the merge account `Pull requests:"
        " write` and `Contents: write`, or ask a person to mark it ready."
    ),
    READY_REFUSED: (
        "The hub ordered pull request {repo}#{number} marked ready for review at head {head}, but the device's Ready"
        " rule refused it ({code}, ADR-1298, ADR-1905): the platform takes a pull request out of draft only with a"
        " valid Review 1 and a clean Review 2 comment of exactly its current head, and never while a person's draft"
        " hold stands. It is still a draft and the hub does not try again for this head; post the missing review"
        " comment for this head or push a new head - for ready_rule=draft_hold only a person's Ready ends the hold, and"
        " for ready_rule=draft_hold_unavailable ask again once the pull request's timeline reads."
    ),
}
"""The notices of the hub's `tell` (module docstring, "Told"), written by the device: the hub never sees them."""
REASON_TEXTS: Mapping[str, str] = {
    "guard": "the guard's verdict on the head is red",
    "checks": "a check of the head is red",
    "migrations": "the migration check agent/migrations is not green",
    "not_mergeable": "GitHub cannot merge it cleanly (a conflict, or a merge state that is not clean)",
    "changes_requested": "a review requests changes",
    "pr_text": "the title or text breaks the rule of CONTRIBUTING.md, section Pull request text",
    "merge_criteria": "the workgroup's merge criteria or separate duties do not hold for the merge account",
    "protected_path": "it changes a protected path of ADR-695 section 4, so a person merges it",
    "merge_method": "GitHub allows neither a merge commit nor a squash on its base",
}
"""The reasons of a `waiting` notice; `guard` names its source where the facts of the head named one
(`GUARD_TEXTS`)."""
GUARD_TEXTS: Mapping[str, str] = {
    "status": "the guard's commit status A38 / report on the head is red",
    "approval": "the approval gate's check run agent/approval is red",
}
"""The reason `guard` by the fact `guard_source` of the head the hub's answer names (module docstring, "Told")."""
REFUSERS: Mapping[str, str] = {
    "upstream_error": "GitHub",
    "github_not_connected": "The device (the workgroup's merge account could not be opened)",
    "rights_denied": (
        "GitHub (its rules, or the merge account's rights) or the hub's merge executor (a protected base, the"
        " workgroup's merge criteria, a stale head, or a person's cancel)"
    ),
    "merge_outdated": "GitHub (409, the head moved) or the migration check against the base",
}
"""Who refused a merge, by the refusal code of the outcome: since WP-29a (RG-04) the hub's merge executor merges, and
its refusals of exactly the head come as `rights_denied` (`agent_hub.automerge.store._executed`); `merge_outdated` and
`github_not_connected` come only from an attempt a device carried out before WP-29a."""
UNKNOWN_REFUSER = "GitHub or the hub's merge executor"
"""Who refused a merge whose code `REFUSERS` does not know."""
UNKNOWN_HEAD = "the head the hub decided on (its answer did not name it)"
"""The head of a notice whose `tell` names no head in the clear (`tell_text`): the notice is handed all the same."""


def tell_text(tell: object, repo: str, number: int) -> str | None:
    """The notice of the hub's `tell` (`TELL_TEXTS`) for the head it names in the clear (`head_sha`; `UNKNOWN_HEAD`
    without one), the reason `guard` in the words of its source (`GUARD_TEXTS`, the tell's `guard_source` from the
    hub's facts); None for a `tell` out of form or a waiting reason without a text - also a reason without facts
    (ADR-1316 P5), of which no device writes a notice."""
    event, reason, code = _field(tell, "event"), _field(tell, "reason"), _field(tell, "code")
    sha, guard_source = _field(tell, "head_sha"), _field(tell, "guard_source")
    head = sha if isinstance(sha, str) and ops.SHA_RE.fullmatch(sha) else None
    template = TELL_TEXTS.get(str(event))
    if template is None or (event == "waiting" and str(reason) not in REASON_TEXTS):
        return None
    words = REASON_TEXTS.get(str(reason), "")
    if reason == "guard":
        words = GUARD_TEXTS.get(str(guard_source), words)
    shown = UNKNOWN_HEAD if head is None else head
    workflow = _field(tell, "workflow")
    named = workflow if isinstance(workflow, str) and WORKFLOW_RE.fullmatch(workflow) else "of the CI gate"
    refuser = REFUSERS.get(str(code), UNKNOWN_REFUSER)
    return template.format(
        repo=repo,
        number=number,
        head=shown,
        code=code or "no code",
        reason=words,
        workflow=named,
        refuser=refuser,
        refuser_lower="the" + refuser[3:] if refuser.startswith("The ") else refuser,
    )


async def unopened_item(env: SessionEnv, target: Target, raw: object) -> dict[str, Any] | None:
    """The `auto_merge` of the report of a link this device cannot open (module docstring, "Pending attempt"); None for
    an item without an order in its form, which then carries no `auto_merge`. The attempt it names - ordered or
    pending - is never carried out: like a pending attempt, one without a row is recorded `outdated` (`unbegun`) and the
    oldest outcome the hub has not taken is reported; a row without an outcome stays unreported (no pull request is
    read)."""
    order = order_of(raw)
    if order is None:
        return None
    named = order.pending if order.attempt is None else order.attempt.id
    if named is not None:
        await unbegun(env, target, named)
    return report(await outcome_of(env, target, None))
