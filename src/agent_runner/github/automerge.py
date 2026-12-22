"""Auto-merge on the watching device: the merge the hub orders (ADR-695 section 10 point 5,
`contracts/changes/ADR-695.md`; 05-runner.md section 11.5).

The hub decides auto-merge (ADR-820, E-76); this module carries out, and decides nothing. A link of the
central watch (`github.watch`, ADR-608) whose assignment item carries `auto_merge` is a candidate the hub chose; for it
the watch carries out an `attempt` the hub ordered (`carry_out`) and reports its outcome (`item`), with the merge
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

**Pending attempt** (`pending_attempt`, `unbegun`): for a link whose outcome is pending and that may not carry it out
(no candidate any more, or restarted by a person's setting) the hub sends `attempt` null and only the attempt's ID.
The device carries nothing out for it; an ID it has no row for it never began, so it writes the
row as `outdated` - the fact of its records, written as `begin` writes a row, so a later order of the same ID is never
carried out either - and a row it has stays as it is.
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
item carries the outcome of an attempt and `facts` null for a hub before it (`item`, `report`). Decision A of the
owner (2026-12-15): `criteria` - the workgroup's protected branches, merge criteria and separate duties, sealed for the
hub - is enforced where it always was enforced as well, by `github.merge`'s own checks under the merge lock
(`merge_checks`), and decision D4 by the attempt's own read under the lock (`duties_hold`). A head whose checks agent
CI's merge gate waits for there (`gate_held`) is `outdated`, not counted: the hub cannot know which repositories the
gate covers; a gate without an app or a valid definition is `refused` `rights_denied`, counted.

**Classes**: the answer that orders the attempt of a link merged by its class (`by_class`) names the class the hub
decided on (`Attempt.change_class`; since ADR-1276 the hub merges only a head in a class); after such an attempt
merged, the device posts one comment on the pull request with the merge account naming the class and the head
(`report_merge`; a comment that fails changes nothing of the outcome).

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

**Attempt** (`carry_out`): an attempt ID is carried out at most once on this device - its row in
`runner.auto_merge_attempt` is written before anything else (`begin`), and an ID with a row is never carried out again,
also after a restart. Like `github.merge` on a base with migration series (ADR-855), the device then reads the pull
request's base and takes `github.merge`'s lock of the repository and base (`merge.serialised`, `merge.lock_key`), so
no `github.merge` of this device and no other attempt passes its checks against the same tip; under the lock it reads
the pull request again, and only when it is open, at exactly the head the hub ordered (`Attempt.head_sha`), on the
locked base and mergeable without a conflict (`still`), and the merge account is neither its author, nor the poster of
the Review 1 or Review 2 comment the guard counts for that head, nor an approver of that head, nor the author or
committer of a commit of it (`duties_hold`, decision D4: the merger is no reviewer; else, and when GitHub refuses one
of these reads, `refused` `rights_denied`; a transient failure of GitHub is `outdated`, not counted), does it run
`github.merge`'s own checks (`merge_checks`): `merge._decide` with the merger as no session - open and not a draft,
exactly the head, the workgroup's protected branches, merge criteria and separate duties, agent CI's merge gate, the
text rule, the A38 review rule of the head (`review_rule.refusal`, ADR-1153) and its light checks
(`checks_rule.refusal`) - and the migration check against the current tip of the base (`merge.migration_refusal`).
A protected base or a rule or gate that does not hold is `refused` `rights_denied`, a migration refusal `refused`
`merge_outdated`, a pull request that changed (not open, another head or base) `outdated`. Only then does the device
call `PUT /repos/{r}/pulls/{n}/merge` with `sha` = that head and the `merge_method` the hub ordered, with the
merge account (`MERGE_TYPE` scope); GitHub's `405` is `refused` `rights_denied`, `409` `refused` `merge_outdated`, any
other failure `refused` `upstream_error` (`github_not_connected` when the account cannot be opened). A failure that may
have lost GitHub's answer (a timeout, a `5xx`, an answer out of form) is never `refused` on the first read: when GitHub
then reports the pull request merged at the ordered head it is `merged`, else the row keeps no outcome (`UNSETTLED`) and
is settled like a row the daemon stopped in, on a later round and never in the round of the call - GitHub may complete
the merge moments later; whether it did is decided by the hub's next order and the pull request, never by a timer of
the device (ADR-820). Settled without a merge of the ordered head it is `outdated` with the code `upstream_error`, which
the hub counts against the head like a refusal (three stop the link). Any failure before
the call - the lock's bounded wait ran out, the base or a check did not read - is `outdated` and nothing is called (no
refusal of the head). The outcome is kept until the hub took the
report that carried it (`outcome_of`, `acknowledge`); a row the daemon stopped in during the merge call is settled by
the pull request itself, read with the merge account: `merged` when GitHub reports it merged - at exactly the ordered
head while the order still names the attempt (`merged_now`) -, else `outdated` - so
while the order names no merge account (`identity_id` null), or the device cannot open the link, it is reported only
once the account is valid again and the link opens, and nothing merges meanwhile - unless the hub answers that it no
longer awaits it ("Settled"). The wipe of a closed task keeps the task's rows until each is reported
(`agent_runner.taskwipe.wipe`, gate `auto_merge`), unless the device recorded the task `gone`: the hub never ends an
attempt of a task the device may no longer read, so those rows go with the wipe.

**Consumer** (incident of 2026-12-15): the round's reads of a link (an outcome settled from the pull request, the
dispatch, the Ready marking; the facts are the hub's, ADR-1316 P5) are the type of work `KIND` (`quota.CALLER`, set by
`watch._auto_merge`), one of `quota.BACKGROUND_KINDS`: nobody waits for them at the moment, so they wait below the
background floor like the conflict watch's, and the meter counts them as their own consumer
(`agent_runner_github_requests_total{type="auto_merge"}`).
An attempt (`carry_out`) is `ATTEMPT_KIND` without a session, in the read lane: it reads under `github.merge`'s lock of
the base, and a read held at the background floor would keep every merge onto that base waiting until the reset. As
one of `quota.UNFRESH_KINDS` each of its reads asks GitHub, never a fresh answer of the response cache, as
`github.merge`'s gates do.

Nothing is logged with a repository, branch or path.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import re
from collections.abc import AsyncIterator, Iterable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from agent_cli.a38_errors import GuardError
from agent_cli.pr_guard_config import load_pr_guard_config
from agent_runner.credentials import acting, identities
from agent_runner.crypto import prnotice
from agent_runner.github import (
    a38,
    app,
    approval_gate,
    checks_rule,
    merge,
    merge_release,
    ops,
    pull_update,
    quota,
    ready_rule,
    review_rule,
    stand_in,
)
from agent_runner.github.client import GitHubClient, GitHubError
from agent_runner.operations import settings as workgroup_settings
from agent_runner.operations.rules import branch_valid
from agent_runner.operations.settings import WorkgroupSettings
from agent_runner.sessions import records
from agent_runner.sessions.env import SessionEnv

CONFIG_PATH = ".github/pr-guard.json"
CLASSES_PATH = ".github/auto-merge.json"
"""The trusted file of a repository's classes (module docstring, "Classes"), read on the default branch's tip."""
CLASS_NAMES = ("markdown", "tests")
"""The classes in the order they are tried: a head of `.md` files the tests class also takes is `markdown`."""
MERGE_TYPE = merge_release.TYPE
"""The scope of the merge call's client (`app.WANTED`: `contents: write`): the type of `github.merge`."""
KIND = "auto_merge"
"""The type of work of the round's reads of a link (module docstring, "Consumer"; one of
`quota.BACKGROUND_KINDS`)."""
ATTEMPT_KIND = "auto_merge_attempt"
"""The type of work of an attempt (`carry_out`): its reads under `github.merge`'s lock and the merge call, in the read
lane (not in `quota.BACKGROUND_KINDS`), so a held read never keeps the base's lock until the reset, and one of
`quota.UNFRESH_KINDS`, so each of its reads asks GitHub like `github.merge`'s gates."""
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
MAX_COMMITS = 250
"""GitHub lists at most this many commits of a pull request: a list that long may be cut (`criteria` false)."""
MERGED, REFUSED, OUTDATED = "merged", "refused", "outdated"
UNSETTLED = "unsettled"
"""What `carry_out` answers for an attempt whose merge call's answer was lost and that GitHub does not report merged
at the ordered head yet: its row keeps no outcome, and `outcome_of` settles it on a later round, never this one."""
REFUSALS: Mapping[int | None, str] = {
    403: "rights_denied",
    405: "rights_denied",
    409: "merge_outdated",
    422: "rights_denied",
}
"""GitHub's clear refusals of the merge call: `405` (not mergeable by its rules) and `409` (the head moved) as
`github.merge` passes them on (`merge._put`), and `403` (the merge account may not merge) and `422` (GitHub refuses the
request, for example a merge method the base does not allow) as `rights_denied` - each `refused`, counted against the
head. Any other failure - a timeout, a `5xx`, an answer out of form - is `upstream_error`, whose outcome stays unsettled
until GitHub tells whether it merged (`carry_out`)."""
CHECK_REFUSALS: Mapping[str, str] = {"branch_protected": "rights_denied", "rights_denied": "rights_denied"}
"""The refusals of `github.merge`'s own checks (`merge._decide`) that refuse the attempt, by the code it reports (the
contract's codes: a protected base is `rights_denied`); its other refusals - not open or a draft, another head - mean
that the pull request changed: `outdated`."""
NO_TIME = datetime(1970, 1, 1, tzinfo=UTC)
"""The creation time of the merger's stand-in session (`merger_session`; `github.merge`'s checks never read it)."""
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
    (`Order.by_class`, module docstring "Classes"): the merge comment names it; None for any other attempt."""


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
    """Neither the setting nor the mode wants the link: the order names its head's class, which the merge comment names
    (module docstring, "Classes")."""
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


def duties_apart(merger: int, commits: Iterable[Mapping[str, Any]]) -> bool:
    """Whether the merge account's GitHub user is neither the author nor the committer of any commit of the pull
    request (GitHub's `author` and `committer` users; a commit whose e-mail GitHub maps to no user names none)."""
    for commit in commits:
        for role in ("author", "committer"):
            user = commit.get(role)
            if isinstance(user, dict) and user.get("id") == merger:
                return False
    return True


class FactsApi(approval_gate.GateApi):
    """The guard's synchronous interface on the merge account's client (`approval_gate.GateApi`): its own user is the
    App's bot for a company App, else the account `GET /user` names."""

    def resolve_own_user(self) -> tuple[int, str]:
        if self.client.company_app:
            return super().resolve_own_user()
        status, data, _headers = self.request("GET", "/user")
        found = data if isinstance(data, dict) else {}
        user, login = found.get("id"), found.get("login")
        if status != 200 or type(user) is not int or not isinstance(login, str):
            raise GuardError("guard identity unavailable")
        return user, login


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


class Refusal(Exception):
    """A refusal of `github.merge`'s own checks (`merge._decide`'s `failure`): its operation error code."""

    def __init__(self, code: str, *, message: str = "", **_: Any) -> None:
        super().__init__(message)
        self.code = code


def merger_session(target: Target) -> records.LocalSession:
    """The merger as `github.merge`'s checks see it: no session (the ID is empty, so no verdict or commit is the
    merger's own, ADR-695 section 10 point 5), in the link's workgroup."""
    return records.LocalSession(
        id="",
        task_id=target.task_id,
        org_id="",
        wg_id=target.wg_id,
        vm_id=None,
        parent_id=None,
        depth=0,
        state="running",
        claude_session_id=None,
        model_access=None,
        model_id=None,
        owner_id=None,
        created_at=NO_TIME,
        ready_at=None,
        ended_at=None,
    )


def _params(target: Target, head: str) -> dict[str, Any]:
    return {"repo": target.repo, "number": target.number, "head_sha": head}


# -- the device's records ----------------------------------------------------------------------------------------------

BEGIN = (
    "INSERT INTO runner.auto_merge_attempt (id, task_id, wg_id, epoch, tag, head_key, head_sha)"
    " VALUES (%s, %s, %s, %s, %s, %s, %s) ON CONFLICT (id) DO NOTHING RETURNING id"
)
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


async def begin(env: SessionEnv, target: Target, attempt: Attempt) -> bool:
    """Write the attempt's row with the head it was ordered for, by its key and in the clear (`outcome_of` settles a row
    without an outcome only by a merge of exactly that head); False when it has one already (carried out before: never
    again)."""
    row = (attempt.id, target.task_id, target.wg_id, target.epoch, target.tag, attempt.head_key, attempt.head_sha)
    async with env.transaction() as conn:
        cur = await conn.execute(BEGIN, row)
        return await cur.fetchone() is not None


async def unbegun(env: SessionEnv, target: Target, attempt_id: str) -> bool:
    """A pending attempt this device has no row for was never begun here: its row is written `outdated` (module
    docstring, "Pending attempt"), so `begin` refuses the ID ever after; True when it was written, False when the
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


async def merge_call(
    env: SessionEnv, target: Target, order: Order, head: str, method: str = "merge"
) -> tuple[str, str | None]:
    """`PUT …/pulls/{n}/merge` at exactly `head` with the method the hub ordered (`method`), with the merge account
    (module docstring). Its client is opened with the reading scope reset (`merge._own_permissions`): the call runs
    inside the facts' client's `app.reading` scope, and its token holds only the merge type's permissions."""
    path = f"/repos/{target.repo}/pulls/{target.number}/merge"
    try:
        with merge._own_permissions():
            async with merger_client(env, target, order, MERGE_TYPE) as (client, _settings):
                answer = await client.request("PUT", path, body={"sha": head, "merge_method": method})
    except ops.NotConnected:
        return REFUSED, "github_not_connected"
    except GitHubError as error:
        return REFUSED, REFUSALS.get(error.status, "upstream_error")
    except Exception:  # any other failure of the call: refused, the hub counts it against the head
        return REFUSED, "upstream_error"
    data = answer.data if isinstance(answer.data, dict) else {}
    return (MERGED, None) if data.get("merged") is True else (REFUSED, "upstream_error")


GATE_STATE = merge.GATE.split("{state}", 1)[0]
"""The start of the gate's refusal that names the state of the checks (`merge.GATE`)."""


def gate_held(message: str) -> bool:
    """The refusal of `merge._decide` is agent CI's merge gate waiting for the head's checks (`merge.GATE`: missing,
    pending or red): the head waits for its CI. A gate that holds for good - no app named (`merge.GATE_NO_APP`), no
    valid `.agent/ci.json` on the base (`merge.GATE_UNDEFINED`) - is no wait, and neither are the workgroup's criteria
    or separate duties, which refuse with their own texts (`criteria.refusal`): those are refused and counted."""
    return message.startswith(GATE_STATE)


async def merge_checks(
    env: SessionEnv, client: GitHubClient, settings: WorkgroupSettings, *, target: Target, head: str, base_ref: str
) -> tuple[str, str | None] | None:
    """`github.merge`'s own checks right before the call, under the lock (module docstring, "Attempt"): its checks of
    the pull request, the workgroup's protected branches, merge criteria and separate duties and agent CI's merge gate
    (`merge._decide`, the merger no session), then the migration check against the current tip of the base
    (`merge.migration_refusal`, ADR-855); the outcome of a refusal, None when the merge may be called."""
    try:
        found = await merge._decide(
            client,
            pool=env.context.pool,
            session=merger_session(target),
            settings=settings,
            params=_params(target, head),
            failure=Refusal,
            gate=merge.gate_of(env.context, target.repo),
        )
    except Refusal as refusal:
        if gate_held(str(refusal)):
            # agent CI's merge gate waits for the head's checks (missing, pending or red): the head waits for its CI -
            # `outdated`, never counted against the head (Review 2 of #1325 at 0a7357a1: the hub cannot know which
            # repositories the CI controller gates); a gate without an app or a definition is refused below
            return OUTDATED, None
        code = CHECK_REFUSALS.get(refusal.code)
        return (OUTDATED, None) if code is None else (REFUSED, code)
    if found != base_ref:
        return OUTDATED, None
    try:
        await merge.text_refusal(client, target.repo, target.number, Refusal)
        # the A38 review rule of every merge on exactly this head (`github.merge`'s check, ADR-1153)
        await review_rule.refusal(client, target.repo, target.number, head=head, base_ref=base_ref, failure=Refusal)
        # the light checks of exactly this head (`github.merge`'s check, ADR-1153 decision 10)
        await checks_rule.refusal(client, target.repo, target.number, head=head, failure=Refusal)
    except Refusal:
        return REFUSED, "rights_denied"  # the text, reviews or light checks broke the rule since the facts were read
    # the facts' client reads the pull request's files (`READS` has `pull_requests`, `merge.MIGRATION_READS`)
    refused = await merge.migration_refusal(client, repo=target.repo, number=target.number, base_ref=base_ref)
    return None if refused is None else (REFUSED, "merge_outdated")


def still(pull: Mapping[str, Any], attempt: Attempt, base_ref: str) -> bool:
    """The pull request read under the lock is still the one the hub decided on: open, at exactly the ordered head, on
    the base the lock serialises (a pull request retargeted meanwhile is not) and mergeable without a conflict (ADR-1316
    P5: the attempt reads only the head and `mergeable` again, every other fact is the hub's)."""
    head = ops.obj(pull.get("head")).get("sha")
    base = ops.obj(pull.get("base")).get("ref")
    if pull.get("state") != "open" or pull.get("merged") is True or head != attempt.head_sha or base != base_ref:
        return False
    return pull.get("mergeable") is True and pull.get("mergeable_state") == "clean"


def poster(comment: Mapping[str, Any]) -> int | None:
    """The GitHub user ID of a comment's poster; None when it names none in its form."""
    user = comment.get("user")
    ident = user.get("id") if isinstance(user, dict) else None
    return ident if type(ident) is int else None


def approved_by(reviews: Iterable[Mapping[str, Any]], merger: int, login: str, head: str) -> bool:
    """The merge account approved `head` itself: a review `APPROVED` of exactly that head by its own user (by ID, or by
    login without case where a review names no ID) - its own approval never counts (ADR-695 section 10 point 3)."""
    for review in reviews:
        user = review.get("user")
        ident = user.get("id") if isinstance(user, dict) else None
        name = user.get("login") if isinstance(user, dict) else None
        mine = ident == merger if type(ident) is int else isinstance(name, str) and name.casefold() == login.casefold()
        if mine and review.get("state") == "APPROVED" and str(review.get("commit_id") or "").lower() == head.lower():
            return True
    return False


def people_of(author_id: object, comments: Iterable[Mapping[str, Any] | None]) -> frozenset[int] | None:
    """The author and the posters of the counted review comments (`comments`, None for a run without one); None when one
    of them names no user."""
    if type(author_id) is not int:
        return None
    found = {author_id}
    for comment in comments:
        if comment is None:
            continue
        ident = poster(comment)
        if ident is None:
            return None
        found.add(ident)
    return frozenset(found)


async def duties_hold(client: GitHubClient, repo: str, number: int, pull: Mapping[str, Any], head: str) -> bool:
    """Decision D4 under the lock (ADR-695 section 10, decision A of ADR-1316 P5): the merge account's own GitHub user
    (`FactsApi.resolve_own_user`, in a worker thread) is none of the people of the head - the pull request's author,
    the posters of the Review 1 and Review 2 comments the guard counts for `head` (`people_of`, the guard's selection
    of `review_rule.facts`: the merger is no reviewer), not an approver of `head` (`approved_by`: the device's facts
    never counted the merge account's own approval) - and neither the author nor the committer of any of its commits
    (`duties_apart`). `merge._decide` does not check it - it judges the workgroup's criteria and separate duties of
    sessions -, so the attempt reads exactly this: the pull request's review comments, reviews and commits and the
    merger's own user, never a fact the device reports. False when one of them does not read - also when GitHub refuses
    the read (a `GitHubError` that is not `retryable`: a 403 that is no rate limit, a 404, an answer out of form), so it
    is refused `rights_denied` like a breach - or the list may be cut (fail closed). A `retryable` `GitHubError` (a rate
    limit, a 5xx, a network error) is raised: the attempt is `outdated` and not counted against the head, so a quota
    stall never stops auto-merge of a head (ADR-695 addendum of 2026-12-15, ADR-1316 P5)."""
    api = FactsApi(client, asyncio.get_running_loop())
    try:
        merger, login = await asyncio.to_thread(api.resolve_own_user)
    except a38.Transient as transient:
        # GitHub's transient failure, which the guard's interface wraps (`a38.GuardApi._call`): `outdated`, never
        # counted against the head (as below)
        raise transient.error from None
    except Exception:  # the guard's own error (`GuardError`) or a refused read: no merger is known, nothing merges
        return False
    user = pull.get("user")
    try:
        reviews = await review_rule.facts(client, repo, number, head, review_rule.Requirement())
        if review_rule.UNREAD in (reviews.review1, reviews.review2):
            return False  # the counted review comments do not read: their posters are unknown
        people = people_of(user.get("id") if isinstance(user, dict) else None, (reviews.first, reviews.second))
        if people is None or merger in people:
            return False
        approvals = [ops.obj(item) for item in await client.items(f"/repos/{repo}/pulls/{number}/reviews")]
        if approved_by(approvals, merger, login, head):
            return False
        listed = [ops.obj(item) for item in await client.items(f"/repos/{repo}/pulls/{number}/commits")]
    except GitHubError as error:
        if error.retryable:
            raise  # GitHub's transient failure (rate limit, 5xx, network): `outdated`, never counted (`carry_out`)
        return False  # a read under the lock that GitHub refuses: nobody is known, nothing merges
    return len(listed) < MAX_COMMITS and duties_apart(merger, listed)


async def _carried(env: SessionEnv, target: Target, order: Order, attempt: Attempt) -> tuple[str, str | None]:
    """The attempt under `github.merge`'s lock of the repository and base (`merge.serialised`, ADR-855 section 1): the
    base read first, then under the lock the pull request read again (`still`: the ordered head, the base, mergeable),
    decision D4 (`duties_hold`), `github.merge`'s own checks (`merge_checks`), and only then the merge call at exactly
    the ordered head. A failure once the call answered (letting go of the client) does not change its outcome."""
    called: list[tuple[str, str | None]] = []
    try:
        async with merger_client(env, target, order, ops.READ_CONTENTS, READS) as (client, settings):
            base_ref = str((await merge._pull(client, target.repo, target.number))["base_ref"])
            async with merge.serialised(env.context.pool, merge.lock_key(target.repo, base_ref), base_ref):
                path = f"/repos/{target.repo}/pulls/{target.number}"
                pull = ops.obj((await client.request("GET", path)).data)
                if not still(pull, attempt, base_ref):
                    return OUTDATED, None
                if not await duties_hold(client, target.repo, target.number, pull, attempt.head_sha):
                    # the merger is the author, a counted reviewer, an approver of the ordered head or a committer of
                    # the change, or GitHub refused one of these reads: refused loudly with its code, which the hub
                    # names to the session (`tell`), never a silent hold; a transient failure of GitHub is raised and
                    # ends `outdated`, not counted (`duties_hold`)
                    return REFUSED, "rights_denied"
                refused = await merge_checks(
                    env, client, settings, target=target, head=attempt.head_sha, base_ref=base_ref
                )
                if refused is not None:
                    return refused
                called.append(await merge_call(env, target, order, attempt.head_sha, attempt.merge_method))
    except Exception:
        if not called:
            raise
    return called[0]


async def carry_out(env: SessionEnv, target: Target, order: Order, attempt: Attempt) -> str | None:
    """Carry out the attempt the hub ordered (module docstring, "Attempt"); its outcome, None when this device carried
    it out before, `UNSETTLED` when the merge call's answer was lost and GitHub does not report the pull request merged
    at the ordered head yet (the row then keeps no outcome until `outcome_of` settles it on a later round)."""
    if not await begin(env, target, attempt):
        return None
    # the attempt holds `github.merge`'s lock of the base while it reads: in the read lane, never the background
    # lane of the round's reads (`KIND`), so it never waits at the background floor while every merge onto the base
    # waits for the lock; no session, so no session's fair share holds it either (also its read of a lost answer)
    caller = quota.CALLER.set((ATTEMPT_KIND, None))
    try:
        try:
            outcome, code = await _carried(env, target, order, attempt)
        except ops.NotConnected:
            outcome, code = REFUSED, "github_not_connected"
        except Exception:
            # before the merge call (`merge_call` answers every failure of its own): the lock's bounded wait for
            # another merge onto the base ran out (`merge.BUSY`, an `OperationFailed`), the base or the checks did not
            # read, or a read of decision D4 failed transiently (`duties_hold`) - nothing was called and nothing about
            # the head is refused, the hub decides again
            outcome, code = OUTDATED, None
        # only `merge_call` answers `upstream_error`: the call was made
        lost = outcome == REFUSED and code == "upstream_error"
        merged = await merged_now(env, target, order, attempt.head_sha) if lost else False
    finally:
        quota.CALLER.reset(caller)
    if lost and not merged:
        # the merge call was made and its answer was lost or out of form, and GitHub does not report the pull request
        # merged at the ordered head - or cannot be read - right now: GitHub may still complete the merge moments
        # later, so this first read decides nothing. The row keeps no outcome, like a row the daemon stopped in, and
        # `outcome_of` settles it from the pull request on a later round, when the hub's next order or the pull request
        # itself decides: `merged` at the ordered head, else `outdated` with `upstream_error` - never `refused`, since a
        # merge needs its `merged` row and GitHub refused nothing the device saw (the hub counts it like a refusal)
        env.log(f"runner.github auto_merge session_id={target.session_id} outcome=unsettled code=-")
        return UNSETTLED
    if merged:
        # the merge call was made, but its answer was lost or out of form while GitHub merged the pull request at
        # exactly the ordered head: the outcome is the merge, so the hub writes its `merged` audit row (a merge without
        # that row is a defect)
        outcome, code = MERGED, None
    await finish(env, attempt.id, outcome, code)
    env.log(f"runner.github auto_merge session_id={target.session_id} outcome={outcome} code={code or '-'}")
    if outcome == MERGED and order.by_class and attempt.change_class is not None:
        await report_merge(env, target, order, attempt.change_class, attempt.head_sha)
    return outcome


CLASS_TITLES: Mapping[str, str] = {"markdown": "Markdown-only", "tests": "tests-only"}


def merge_comment(change: str, head: str) -> str:
    """The comment of a merge of a head in a class (module docstring, "Classes"): the class and the head, one
    sentence."""
    return (
        f"Merged automatically as a {CLASS_TITLES[change]} pull request (class `{change}` of the trusted"
        f" `{CLASSES_PATH}`) at head {head}, after every auto-merge condition of ADR-695 held on that head."
    )


async def report_merge(env: SessionEnv, target: Target, order: Order, change: str, head: str) -> bool:
    """Post `merge_comment` of the class the hub ordered the attempt with (`Attempt.change_class`) on the merged pull
    request with the merge account; False when it could not be posted (the merge stands, nothing is tried again)."""
    if change not in CLASS_TITLES:
        return False
    path = f"/repos/{target.repo}/issues/{target.number}/comments"
    try:
        async with merger_client(env, target, order, "github.comment") as (client, _settings):
            await client.request("POST", path, body={"body": merge_comment(change, head)})
    except Exception as exc:  # the merge happened; the comment is its report only
        env.log(f"runner.github auto_merge comment_failed session_id={target.session_id} error={type(exc).__name__}")
        return False
    return True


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


async def outcome_of(
    env: SessionEnv, target: Target, order: Order | None, *, unsettled: str | None = None
) -> dict[str, Any] | None:
    """The oldest outcome of the link the hub has not taken yet, as the report carries it; a row without an outcome (the
    daemon stopped during its merge call, or the call's answer was lost) is settled first by the pull request
    (`merged_now`) - None while that cannot be read, and None for the attempt `unsettled`, whose answer was lost in this
    very round: GitHub may still complete its merge, so the round after, on the hub's next order, settles it."""
    async with env.transaction() as conn:
        cur = await conn.execute(UNREPORTED, target.key)
        row = await cur.fetchone()
    if row is None:
        return None
    ident, outcome, code, recorded = str(row[0]), row[1], row[2], row[3]
    if outcome is None and ident == unsettled:
        return None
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
    """The `auto_merge` of the link's report item: an ordered attempt carried out first, then the outcome the hub has
    not taken yet (module docstring); for a pending attempt nothing is carried out, an attempt without a row is recorded
    `outdated` (`unbegun`), and the outcome is reported. The device reads no facts (ADR-1316 P5: the hub builds them
    itself), so the item carries the attempt and `facts` null (`report`)."""
    order = order_of(raw)
    unsettled = None
    if order is not None:
        if order.pending is not None:
            await unbegun(env, target, order.pending)
        elif order.attempt is not None and await carry_out(env, target, order, order.attempt) == UNSETTLED:
            unsettled = order.attempt.id  # settled on a later round only (`outcome_of`)
    return report(await outcome_of(env, target, order, unsettled=unsettled))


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
        "GitHub (its rules, or the merge account's rights) or the device's own check right before the merge call (a"
        " protected base, the merge criteria, the text, the reviews or the light checks, or the merge account is the"
        " author, a committer, the poster of a counted Review 1 or Review 2 comment or an approver of the pull"
        " request, or GitHub refused one of these reads - decision D4 of ADR-695)"
    ),
    "merge_outdated": "GitHub (409, the head moved) or the device's own migration check against the base",
}
"""Who refused a merge, by the refusal code of the outcome (`REFUSALS`, `CHECK_REFUSALS`, `merge_checks`): a code
both GitHub's answer and the device's own check give names both."""
UNKNOWN_REFUSER = "GitHub or the device's own check right before the merge call"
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
