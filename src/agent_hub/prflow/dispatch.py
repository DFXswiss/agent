"""The hub's own start of the light checks while the review records decide (`prflow.dispatch`, step 1.2 of the
activation of docs/platform/pull-request-records.md).

While the switch `records_decide` is on, no comment starts the light checks any more: the gate workflow reads the
Review 1 comment, auto-merge and the label `ci` order no gate start (pull request #2440). The planner plans the start
itself (`ci_dispatch` on the Review 1 record, `jobs.plan_record`, and its one recovery `ci_recover`), marked with
`plan.RECORDS` and recorded in the mode `live` (`plan.hub_starts`, `store.record_new`). This job carries exactly
those intents out; nothing else of the orchestration follows the switch: the status, Ready, the draft hold, the re-run,
the cancel and the approval stay behind `hub_pr_live` (`prflow.live`), and Ready keeps its own job (`prflow.ready`).
The job never touches `live.WRITER`: it has the operation of the dispatch alone, whether or not a writer is registered
there, and `prflow.live` never takes a marked start (`live._PENDING`).

Every `INTERVAL_SECONDS` while the switches `hub_pr_orchestration` and `records_decide` are on, one pass reads the
marked intents recorded within `store.LIVE_WINDOW`, but for its last minute (below), without any row in
`hub.core_pull_intent_run`, oldest first, in pages of `LIMIT` after the last one it read (`_PENDING`, on the partial
index `core_pull_intent_start`), at most `PAGES` pages, as `prflow.live` reads its own. Off, it does nothing.

Each intent is first held without any record while the hub cannot write it (`Dispatcher.held`): the shared provider of
DFX Agent's App is missing or not ready (`no_provider`), it acts for another organization than the intent's
(`other_org`: the hub writes only for the organization whose installation the provider holds), the merge executor's
scope of the organization is not known yet or does not decide on the intent's repository (`scope_unknown`,
`github_access.Scope.known`, `Scope.decides`), or the provider waits out a rate limit (`throttled`). A held intent is
counted as `held:<code>` and logged, and tried again by every pass until the last minute of `store.LIVE_WINDOW`; then it
is lost.

**A lost start is planned again.** A start that surely never left the hub - held until the window ended, `stale`, or
refused before its first request (`refused:unsent_<code>`: the rate guard held it, its token could not be had, no
connection was made, `ready_writer.refusal`) - is not carried out (`store.read_done`): the planner records the next one
under a key of its own while the head still wants it (`plan.standing_key`); one that ended `stale` uses up no attempt.
Before, it counted as carried out; the start
of #3218 of DFXswiss/agent on 2026-12-27, planned while the quota was used up, was so spent, and since that repository
got no recovery then (`light.manual_retry`) the head stayed without light checks until a person started them.

A start GitHub answered with its own rate limit (`403` or `429` with the headers or the text of one, as the provider
recognizes it) began no run either: `refused:limited_<code>` (`store.LIMITED`). The provider holds every further start
until the reset GitHub names (`throttled`), and the planner records the next one, at most `plan.LIMITED_TRIES` times per
head, open cycle and reason, a budget beside `plan.TRIES`. It counts only when no workflow of the start was accepted,
refused otherwise or left without an answer (`live.GitHubWriter._each`), so no workflow starts twice. Any
other start of which one request was sent, a `403` for a missing permission and a lost answer among them, is never
repeated so: its recovery is `ci_recover`.
Nor is one refused for a lasting reason before any request (`not_found`, `cross_tenant`): the next would be refused as
well.

The planner counts a start without a record as lost once `store.LIVE_WINDOW` passed since it was recorded. So this job
claims nothing in the last minute of that window (`live.MARGIN`), as `prflow.live`, and judges each start by its own
time (`run_pass`, `clock`), once more right before its claim is written (`live._claim`): neither a slow pass nor a slow
check of one start sends a start whose successor is planned already.

Every other intent goes through `live._one`, the claim of `prflow.live`: the advisory lock of its key, the check that no
other process ran it, the revalidation against the reader's newest row and the assessment of exactly its head with the
review columns (`start.StartAssessor`, on kept facts of any age without fresh ones: a clean Review 1 and missing light
checks, `live.RECHECK`; the second start after a time limit and the recovery `plan.NO_RUN` only on fresh facts,
`_deciding`, since the kept ones cannot say what ended a run or which workflow has none), the claim committed before the
call, the call outside every transaction and its outcome in a second transaction - so each intent is carried out at most
once, also when `prflow.live` runs as well. The write (`Dispatcher.write`) refuses a repository outside the
organization's scope (`refused:not_found`, `Scope.permission`, as the coordination executor does) and otherwise
sends the dispatches of `live.GitHubWriter` - each light workflow of the repository on
the head branch with the inputs `head`, `pr` and, where the workflow takes it, `base` - through the
provider's role `coordinator` and its existing operation `actions.dispatch` (`dfx_app.json`: `actions` write, `metadata`
and `contents` read), whose client meters every answer in the hub's meter; no new App, key, secret, permission or
variable. A recovery of a repository whose retries are a person's (`light.manual_retry`) is refused `manual_retry` - but
the second start of a light run that only its time limit or a failure of a runner ended (`plan.TIME_LIMIT`,
`plan.Done.leads`) and the recovery of a start that brought no run (`plan.NO_RUN`) -,
GitHub's refusal `github_<status>` and a provider's failure its code; each is recorded with the intent's run and shown
with it. A start without light workflows never gets that far: the job holds it before the claim (below). No GitHub call
happens in a request path (KONZEPT E-88, E-93): only this job calls, from the hub.

One start never ends the pass: a failed read of the hold or of the trusted workflows (`Dispatcher.held`, `trusted_of`)
is counted as `read_failed` of that start (`READ_FAILED`) and logged with its reason, the start keeps no record and
waits for a later pass, as a held one, and the pass goes on with the next one. Neither a held start nor a
`read_failed` counts towards the `LIMIT` outcomes that end a pass, since neither claimed anything. A failure inside
`live._one` stays its `error` and counts, as in `prflow.live`: after a committed claim the start may have been sent
and is never run again, so such errors keep the pass within `LIMIT` dispatches. A pass that stops before the
last pending intent - after `LIMIT` outcomes or `PAGES` full pages - leaves its position for the next pass (`RESUME`),
which goes on after it; a pass that reads to the end lets the next one start with the oldest again. So starts held or
failing at the front never use up the pages of every pass and hide the newer ones. A broken connection still ends the
pass at its next page read.

A start leaves out each workflow, required or not, that has a run of the head already by the kept facts of exactly it,
as long as they name a required one that has none (`live._ran`): with one of two workflows green or running, only the
other starts. A run that was only skipped is none. The start is judged and its workflows are chosen on the same kept
facts: when a build changed them in between, it waits as `deferred` for the next pass (`live._chosen`), because the
workflow it was judged missing may have its run by then, and facts that name none missing would send every one again.
The second start after a time limit leaves out the workflows that passed on the head or still run (`live._kept_going`)
and waits the same way: another run may have begun by then.

The light workflows of a repository are those `light.LIGHT` names (DFXswiss/agent and DFXswiss/app, as the gate and
`prflow.live` dispatch them), else those of the `lifecycle.light_workflows` of its trusted `.github/pr-guard.json`,
which the hub's reader keeps with the facts of the pull request (`mergepolicy.inputs.config_subset`) and this job reads
from them (`trusted_of`, one statement by the primary keys of `hub.core_repo` and `hub.core_pull_facts`). A start for
which neither names any is held as `held:no_light_workflows` like the starts above, so facts built before the reader
kept the list do not spend it. Those are the workflows the CI controller dispatched after the Review 1 comment and
starts no more while the records decide (`agent_runner.ci.controller`, `_gate`); every one of them declares the inputs
`head` and `pr` today, and none `base`. The hub reads no workflow file (its operation `actions.dispatch` may only
dispatch), so it sends `head` and `pr` (`live._inputs`) instead of the declared inputs the controller read; a workflow
that declares neither is answered `422` by GitHub, recorded as `refused:github_422`, recovered once and asked about with
`ci_lost`. A kept list with a path out of form starts none.
A repository whose light checks the platform runs itself (`light.PLATFORM`, DFXswiss/backend) gets no GitHub workflow,
whatever its trusted file names: the CI controller holds its own light checks of `.agent/ci.json` until the clean
Review 1 record and then starts them (`agent_runner.ci.controller`, `BY_RECORD`), and no runner takes that repository's
GitHub Actions jobs. The planner plans no start for it (`plan._light`); a start recorded before is held as
`held:platform_ci` without a record (`PLATFORM`), and the writer refuses a start or re-run of its workflows as
`platform_ci` before any request (`live.GitHubWriter.write`, also for `prflow.live`).
"""

from __future__ import annotations

import logging
import re
from collections.abc import Callable, Mapping, Sequence
from datetime import datetime
from typing import Any, cast
from uuid import UUID

from agent_hub.coordinator import light
from agent_hub.coordinator.writes import Coordination
from agent_hub.db.pool import transaction
from agent_hub.dfx_app import shared
from agent_hub.dfx_app.provider import DfxAppError, DfxAppProvider
from agent_hub.features import HUB_PR_ORCHESTRATION, RECORDS_DECIDE
from agent_hub.jobs import Job
from agent_hub.mergepolicy import inputs

from . import live, store
from .assessors import Assessor
from .facts import FactsAssessor
from .plan import RECORDS_WRITES
from .ready_writer import refusal
from .start import StartAssessor

LOG = logging.getLogger("agent_hub.prflow")
INTERVAL_SECONDS = 30.0
LIMIT = 100
PAGES = 10
"""The most pages of `LIMIT` pending intents one pass reads (`live.PAGES`)."""
ROLE, OPERATION = "coordinator", "actions.dispatch"
"""The provider's role and operation of the dispatch (`dfx_app.json`, ADR-1759)."""
_DISPATCH = re.compile(
    r"/repos/[A-Za-z0-9._-]{1,100}/[A-Za-z0-9._-]{1,100}/actions/workflows/[A-Za-z0-9._-]{1,100}/dispatches"
)
"""The only request the job's call sends (`Dispatcher._call`)."""

_PENDING = (
    "WITH p AS MATERIALIZED (SELECT i.org_id, i.key, i.recorded_at, i.id FROM hub.core_pull_intent i"
    " WHERE i.recorded_at > %s AND (i.recorded_at, i.id) > (%s, %s) AND (i.detail ->> 'records') = 'true'"
    " AND NOT EXISTS (SELECT 1 FROM hub.core_pull_intent_run r WHERE r.org_id = i.org_id AND r.key = i.key)"
    " ORDER BY i.recorded_at, i.id LIMIT %s)"
    " SELECT i.org_id, i.repo_id, i.number, i.head_sha, i.kind, i.key, i.detail, i.recorded_at, i.id, i.mode FROM p"
    " JOIN hub.core_pull_intent i ON i.org_id = p.org_id AND i.key = p.key ORDER BY p.recorded_at, p.id"
)
"""The next page of pending marked intents after a position (`recorded_at`, `id`) of the pass, as `ready._PENDING`
reads its own: the page is found on the partial index `core_pull_intent_start` alone (`org_id` and `key` are included),
so an intent that already ran is never fetched from the table; only the at most `LIMIT` rows of the page are read whole
(`core_pull_intent_key`)."""
_TRUSTED = (
    "SELECT r.full_name, f.facts -> %s -> 'config' -> 'lifecycle' -> %s FROM hub.core_repo r"
    " LEFT JOIN hub.core_pull_facts f ON f.repo_id = r.id AND f.number = %s WHERE r.id = %s"
)
"""The repository's name and the `lifecycle.light_workflows` of its trusted `.github/pr-guard.json` as the hub's reader
kept it with the facts of the pull request (`mergepolicy.inputs.config_subset`), by the primary keys of `hub.core_repo`
and `hub.core_pull_facts`. The trusted file is the default branch's, never the head's, so facts of an earlier head name
it as well."""
NO_LIGHT = live.NO_LIGHT
"""Why a start is held while neither `light.LIGHT` nor the pull request's kept facts name light workflows (`_one`)."""
PLATFORM = live.PLATFORM_CI
"""Why a start is held, and its write refused (`live.GitHubWriter.write`), for a repository whose light checks the
platform runs itself (`light.PLATFORM`): the CI controller starts them on the record, and no GitHub workflow of it is
sent (module docstring)."""
SCOPE_UNKNOWN = live.SCOPE_UNKNOWN
"""Why a start is held while GitHub's answer does not decide on its repository yet (`Dispatcher.held`, `decides`)."""
THROTTLED = "throttled"
"""Why a start is held while the provider waits out a rate limit (`Dispatcher.held`)."""
_WORKFLOW_PATH = re.compile(r"\.github/workflows/([A-Za-z0-9._-]{1,100}\.ya?ml)")
"""A path of `lifecycle.light_workflows` and the file name it is dispatched by."""


def _code(code: str) -> str:
    """A refusal code in lower case, at most 40 characters of `[a-z0-9_]` (`live.WriteRefused`)."""
    return re.sub(r"[^a-z0-9_]", "_", code.lower())[:40] or "unknown"


class Dispatcher:
    """The job's writer (module docstring): the provider's role `coordinator`, operation `actions.dispatch`, for the
    provider's own organization and the repositories of its scope; `coordination` answers whether and for whom the
    hub writes (`coordinator.writes.Coordination`: the provider, its organization, the merge executor's scope),
    `source` answers the process's provider."""

    def __init__(
        self,
        coordination: Any = None,
        source: Callable[[], DfxAppProvider | None] = shared.current,
        workflows: Mapping[str, Sequence[str]] = light.LIGHT,
    ) -> None:
        self._coordination = Coordination() if coordination is None else coordination
        self._source = source
        self._workflows = workflows

    def available(self) -> bool:
        return bool(self._coordination.available())

    def held(self, org: UUID) -> str | None:
        """Why the hub cannot write an intent of `org` now (module docstring), from memory only; None when it can. While
        the provider waits out a rate limit (`DfxAppProvider.paused`) it is `throttled`."""
        if not self._coordination.available():
            return "no_provider"
        if str(org).lower() not in self._coordination.organizations():
            return "other_org"
        if not self._coordination.known():
            return SCOPE_UNKNOWN
        paused = getattr(self._source(), "paused", None)
        return THROTTLED if paused is not None and paused() else None

    def decides(self, repo: str) -> bool:
        """Whether that scope decides on `repo` (`Coordination.decides`, ADR-2842)."""
        return bool(self._coordination.decides(repo))

    def lists(self, repo: str) -> bool:
        """Whether `light.LIGHT` names light workflows of `repo` (`owner/name`, any case)."""
        return bool(self._workflows.get(repo.lower()))

    def bound(self, trusted: Sequence[str]) -> _Bound:
        """This dispatcher for one intent whose repository's trusted file names the light workflows `trusted`."""
        return _Bound(self, tuple(trusted))

    def write(self, write: live.Write, trusted: Sequence[str] = ()) -> None:
        """The dispatches of `write` (module docstring): the light workflows `light.LIGHT` names for its repository,
        else those of its trusted file (`trusted`); `live.WriteRefused` with a code when nothing or not all of it could
        be sent."""
        if write.kind not in RECORDS_WRITES:
            raise live.WriteRefused("unknown_kind")
        org = str(write.org).lower()
        permitted = False if write.org is None else self._coordination.permission(org, write.repo)
        if permitted is None:  # the scope decided before the claim (`_held`) and no longer does: planned again
            raise live.WriteRefused(SCOPE_UNKNOWN, unsent=True)
        if not permitted:
            raise live.WriteRefused("not_found")
        provider = self._source()
        if provider is None:
            raise live.WriteRefused(_code(shared.refusal()), unsent=True)  # gone since `held`: nothing was sent
        try:
            client = provider.role(ROLE).client(OPERATION, write.repo, tenant=org)
        except DfxAppError as error:
            raise refusal(error, unsent=True) from None  # no client, so nothing was sent
        workflows = {**({write.repo.lower(): tuple(trusted)} if trusted else {}), **self._workflows}
        live.GitHubWriter(self._call(client), workflows).write(write)

    @staticmethod
    def _call(client: Any) -> live.Call:
        """The one call `live.GitHubWriter` makes for a dispatch, through the provider's scoped client: only the
        `POST` of a workflow dispatch (`_DISPATCH`); a failure of the provider is its `ready_writer.refusal`: GitHub's
        rate limit as its status, any other as its code, and `unsent` where the request never left the hub."""

        def call(method: str, path: str, body: Mapping[str, Any] | None) -> tuple[int, Any]:
            if method != "POST" or _DISPATCH.fullmatch(path) is None:
                raise live.WriteRefused("not_dispatch")
            try:
                answer = client.request(method, path, json=body)
            except DfxAppError as error:
                raise refusal(error) from None
            return int(answer.status), answer.data

        return call


class _Bound:
    """A dispatcher bound to the trusted light workflows of one intent (`Dispatcher.bound`), the writer `live._one`
    calls."""

    def __init__(self, dispatcher: Dispatcher, trusted: tuple[str, ...]) -> None:
        self._dispatcher = dispatcher
        self.trusted = trusted

    def available(self) -> bool:
        return self._dispatcher.available()

    def write(self, write: live.Write) -> None:
        self._dispatcher.write(write, self.trusted)


DISPATCHER: list[Any] = [Dispatcher()]
"""The writer of the passes (tests set a double)."""
RESUME: list[tuple[Any, Any] | None] = [None]
"""The position (`recorded_at`, `id`) after which the next pass of this process reads, when the last one stopped before
the last pending intent; None: the next pass starts with the oldest (module docstring)."""
READ_FAILED = "read_failed"
"""The outcome of a start whose read before the claim failed (`_one`): no record, tried again by a later pass."""


def names_of(found: object) -> tuple[str, ...]:
    """The file names of the kept `lifecycle.light_workflows` (`_TRUSTED`), in their order; none for a value out of
    form, whose start is then held as `held:no_light_workflows` unless `light.LIGHT` names its repository (`_one`)."""
    if not isinstance(found, list):
        return ()
    names = [match.group(1) for path in found if isinstance(path, str) and (match := _WORKFLOW_PATH.fullmatch(path))]
    return tuple(names) if len(names) == len(found) else ()


def trusted_in(connection: Any, repo_id: UUID, number: int) -> tuple[str, tuple[str, ...]]:
    """`trusted_of` on the caller's connection, for the pull request `number` of the repository row `repo_id`."""
    found = connection.execute(_TRUSTED, (inputs.KEY, inputs.LIGHT_WORKFLOWS, number, repo_id)).fetchone()
    return ("", ()) if found is None else (str(found[0]), names_of(found[1]))


def trusted_of(pool: Any, row: Sequence[Any]) -> tuple[str, tuple[str, ...]]:
    """The name of the intent's repository and the light workflows its trusted file names, as kept with the facts of
    the pull request (`_TRUSTED`); none without facts."""
    with transaction(pool) as connection:
        return trusted_in(connection, cast(UUID, row[1]), int(row[2]))


def _one(
    pool: Any,
    row: Sequence[Any],
    now: datetime,
    dispatcher: Any,
    assessor: Assessor,
    *,
    pace: live.Pace | None = None,
    clock: Callable[[], datetime] | None = None,
) -> str:
    """One pending intent: `held:<code>` without a record while the hub cannot write it, else the claim, the write and
    its outcome of `prflow.live` (`live._one`, whose `clock` gives the times of the claim's last check and of
    the outcome) with the light workflows of the repository's trusted file (`trusted_of`), booked in `pace` with one
    request per workflow; `ignored` for a marked row that is no start of the light checks in the mode `live`, which the
    planner never records."""
    if row[4] not in RECORDS_WRITES or row[9] != store.LIVE:
        return "ignored"
    try:
        held = dispatcher.held(cast(UUID, row[0]))
        if held is not None:
            return f"held:{held}"
        name, trusted = trusted_of(pool, row)
    except Exception:  # one start's failed read is its error and never ends the pass; it keeps no record
        LOG.exception("prflow.dispatch key=%s org=%s: the read before the claim failed", row[5], row[0])
        return READ_FAILED
    held = _held(name, trusted, dispatcher)
    if held is not None:
        return f"held:{held}"
    sent = max(1, len(light.workflows_of(name) or trusted))
    return live._one(pool, row, now, dispatcher.bound(trusted), assessor, pace=pace, requests=sent, clock=clock)


def _held(name: str, trusted: tuple[str, ...], dispatcher: Any) -> str | None:
    """Why a start in the repository `name` is held before its claim, or None (`_one`)."""
    if light.platform_runs(name):
        return PLATFORM  # the platform's own light checks start on the record: no workflow is sent
    if not trusted and not dispatcher.lists(name):
        return NO_LIGHT  # facts without the trusted list yet: held, never spent on a refusal
    if not dispatcher.decides(name):
        return SCOPE_UNKNOWN  # GitHub did not answer for its account yet: held as well
    return None


def _deciding(row: Sequence[Any]) -> Assessor:
    """The assessor of one pending start: the kept facts of any age for a head whose light checks never ran
    (`start.StartAssessor`). The second start after a time limit (`live.restarts`) is decided on fresh facts alone:
    kept ones name a run that was seen `pending`, which would spend the start as `stale` without sending it, and those
    of an earlier head name it `missing`. So is the recovery of a start that brought no run (`live.without_run`): one of
    two workflows may have a run. Without fresh facts it waits for a later pass, and so does that recovery while they
    prove less than those it was planned on (`live._proves`)."""
    fresh = live.restarts(str(row[4]), row[6]) or live.without_run(str(row[4]), row[6])
    return FactsAssessor(records=True) if fresh else StartAssessor()


def run_pass(
    pool: Any,
    now: datetime,
    dispatcher: Any,
    assessor: Assessor | None = None,
    *,
    pace: live.Pace | None = None,
    clock: Callable[[], datetime] | None = None,
) -> dict[str, int]:
    """One pass (module docstring); the count of each outcome (`held:<code>`, `locked`, `deferred`, `stale`, `done`,
    `refused:<code>`, `failed`, `error`, `read_failed`). `clock` gives each start its own time; None: `now` for all.
    `pace` books the starts and never holds one: they go before every other write (`live`, "Pace")."""
    counted: dict[str, int] = {}
    start = now - store.LIVE_WINDOW + live.MARGIN
    # after the position the last pass stopped at, else the oldest; `_PENDING` reads nothing at or before `start`
    after: tuple[Any, Any] = RESUME[0] or (start, UUID(int=0))
    handled = 0
    for _ in range(PAGES):
        with transaction(pool) as connection:
            rows = connection.execute(_PENDING, (start, after[0], after[1], LIMIT)).fetchall()
        for row in rows:
            at = now if clock is None else clock()
            if at - row[7] >= store.LIVE_WINDOW - live.MARGIN:
                continue  # its window ended while the pass ran: the planner records the next one
            deciding = _deciding(row) if assessor is None else assessor
            name = _one(pool, row, at, dispatcher, deciding, pace=pace, clock=clock)
            counted[name] = counted.get(name, 0) + 1
            handled += name not in (live.DEFERRED, "locked", READ_FAILED) and not name.startswith("held:")
        if len(rows) < LIMIT:
            RESUME[0] = None  # read to the end: the next pass starts with the oldest again
            break
        after = (rows[-1][7], rows[-1][8])
        RESUME[0] = after
        if handled >= LIMIT:
            break
    if counted:
        LOG.info("prflow.dispatch %s", " ".join(f"{name}={count}" for name, count in sorted(counted.items())))
    return counted


def sweep(context: Any) -> dict[str, int]:
    """The job: one pass while `hub_pr_orchestration` and `records_decide` are on (module docstring); off, nothing is
    read or written."""
    switches = context.config.features
    if not (switches.enabled(HUB_PR_ORCHESTRATION) and switches.enabled(RECORDS_DECIDE)):
        return {}
    return run_pass(context.pool, context.clock(), DISPATCHER[0], pace=live.PACE[0], clock=context.clock)


JOBS = (Job("prflow.dispatch", INTERVAL_SECONDS, sweep),)
