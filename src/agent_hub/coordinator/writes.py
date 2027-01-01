"""The coordinator's GitHub writes the hub makes itself (owner decision of 2026-12-21: D-1 of ADR-1316 extended from
merges to the process writes; ADR-1417 section 6).

David May decided on 2026-12-21 that the hub makes the process writes of the working mode `coordinator` itself: the
review comments, the label `ci`, the closing comment and Ready. Ready comes with the open pull request #1939
(WP-29b; until then the session asks for it); this module makes the others. It is the hub's coordination executor for
them (KONZEPT E-93 point 7: only the responsible central executors write, and the merge executor sends nothing but the
merge and, before it, the merge of the base into the checked head, ADR-1660 section 4): it writes
with DFX Agent's App on the credential path of ADR-1660's merge executor - the hub's shared credential provider of that
App (`agent_hub.dfx_app.shared`, ADR-1759) - but through the provider's role `coordinator` and its existing operation
`pull.comment` (`pull_requests` write, `metadata` read: a comment or an added label on exactly one pull request; no
`contents`, so it never moves a ref), never through the merge writer. It writes only what a job of the state machine
produced (`machine.State.writes`), only on the pull request of a task with the mode, never code, never a push, never a
deletion (E-66); `merge_base` and the resolution of a conflict stay with the session, because they write code.

- `Coordination` (`WRITER`): the executor's writer. `available` and `organizations` read the process's provider from
  memory (ready, its organization); `comment` and `label` send one `POST` through the provider's scoped client of
  `pull.comment` for the write's organization and repository and answer the outcome: `done` for GitHub's `200`/`201`,
  `refused:<code>` when nothing was sent or GitHub refused (`http_<status>` including its rate limit, the provider's
  code), `unclear:<code>` when the sent request got no usable answer (`SENT`, a `5xx`), which is never written again.
- `writes_for(org)`: the executor can write for the organization now (memory only): the provider is ready and acts
  for it, and the merge executor's scope of the organization is known (`Coordination.known`). The machine reads it as
  `Facts.hub_writes`: only then are the label and the closing comment the hub's writes; without it the jobs are those
  of ADR-1417.
- `record_review`: the seam of the hub's review runs (T2, the hub starts the review subagents). The reviewer's text and
  verdict are sealed for the hub (`agent_hub.operations.reviews`: the hub never sees the parameters) and the hub keeps
  no text (E-67), so a review comment the hub posts is the record of a run without any defect built from facts
  (`texts.review_record`): T2 calls `record_review` with the run, the head, the reviewer's session, its passes, the
  auto-merge class it confirmed and the hub's model catalog, once the reviewer reported a complete pass of both lanes
  without a defect and with nothing set aside. The model fields of the record are the hub's own (KONZEPT E-80): the
  session's recorded model, its label in the hub's catalog and the provider of its family (`model_fields`); the
  caller names none. It records the write only while the task's current job is that review run of exactly that head
  and is not a scoped Review 1 (ADR-1476, whose record names its scope), the session is a subagent of the task whose
  recorded model the catalog labels, the pull request's author is DFX Agent's App - the A38 guard counts only the
  author's review comments, so a comment of the hub on another author's pull request would count for nothing -, a
  Review 2 ran with the model the central policy names for the base (ADR-1882, `not_policy_model`), and the executor
  can write for the organization; else it answers why (`REFUSALS`) and the session posts as before.
- `run_pass` (the job `coordinator.writes`, every `INTERVAL_SECONDS`): the tasks with the mode whose state holds a write
  not claimed yet, at most `LIMIT` a pass, each pass going on after the last task of the one before (`_after`, as
  `jobs.sweep` takes its tasks), each write at most once, as `prflow.live` carries out its writes:
  1. in a transaction on the mode's row (`store.ROW`, `FOR UPDATE SKIP LOCKED`), the write is revalidated against the
     reader's row of the task's pull request (`store._PULL`): open at exactly the write's head, the label only on a
     draft without `ci`; a write that no longer applies is ended `stale`; one the executor cannot write for the
     organization now is ended `refused:hub_writer_unavailable`, visibly, and the machine gives a label or closing
     comment back to the session (`machine._given_back`). The repository must lie in the organization's scope of
     ADR-1778 (`Coordination.permission`): the scope the merge executor wires and refreshes, so this executor reads
     nothing at GitHub itself (KONZEPT E-93); outside it the write is ended `refused:not_found`. While that scope is not
     known, `writes_for` is false: the hub records none of these writes and ends an open one `UNAVAILABLE`; so it ends
     one of a repository on which the scope does not decide yet (ADR-2842).
     Its text is built (`texts.hub_closing_comment`, `texts.review_record`; a record the hub's own copy of the
     guard's parser does not read as a clean review of the run and head is ended `refused:record_invalid`), and the
     write is claimed (`claimed_at`);
  2. outside every transaction the executor writes it (ADR-1191 section 3);
  3. a second transaction records the outcome on the write, when the state still holds it (a new head dropped it).
  A claimed write is never written again, whatever its outcome; one whose outcome was never recorded (the hub stopped
  after the call, or the second transaction failed) is ended `unclear:no_outcome` by the machine after
  `machine.CLAIM_WAIT` (`machine._settled`). The history of the mode's row keeps every state.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Any, cast
from uuid import UUID

import psycopg
from psycopg.types.json import Jsonb

from agent_hub import github_access
from agent_hub.automerge.conditions import CLASSES
from agent_hub.crypto.ids import uuid7
from agent_hub.db.pool import transaction
from agent_hub.dfx_app import identity, shared
from agent_hub.dfx_app.provider import DfxAppError, DfxAppProvider
from agent_hub.features import FINDING_CLASSES, OFF, RECORDS_DECIDE
from agent_hub.jobs import Job
from agent_hub.modes import store as modes
from agent_hub.pulls import a38_reviews
from agent_hub.sessions.taskstate import TaskRow

from . import machine, store, texts

LOG = logging.getLogger("agent_hub.coordinator")
INTERVAL_SECONDS = 10.0
LIMIT = 50
CI = "ci"
ROLE, OPERATION = "coordinator", "pull.comment"
"""The provider's role and operation of these writes (`dfx_app.json`, ADR-1759)."""
SENT = frozenset({"timeout", "unreachable", "invalid_answer"})
"""The provider's codes of the write request after which it may have reached GitHub: `unclear`, never written again.
A rate limit is GitHub's answer that it wrote nothing: a `429`, or a `403` of an exhausted limit (a remaining count of
`0`, the secondary limit), which the provider raises as `rate_limited` with GitHub's status (`RATE_LIMITED`) - refused
with that status, `refused:http_429` or `refused:http_403`, as every other answer of GitHub, so a `403` of a limit and
one of a missing permission read alike. Every failure before the request was sent (the token, `throttled`) sent
nothing. All are `refused`, so a closing comment goes back to the session (Review 2 of #1950)."""
RATE_LIMITED = "rate_limited"
"""The provider's code of GitHub's rate limit (`agent_hub.dfx_app.provider`), raised with GitHub's status."""
UNAVAILABLE = "refused:hub_writer_unavailable"
OUT_OF_SCOPE = "refused:not_found"
"""A repository outside the organization's known scope (ADR-1778), refused as the merge writer refuses it."""
_OPEN = (
    "SELECT tm.task_id FROM hub.task_mode tm JOIN hub.task t ON t.id = tm.task_id WHERE tm.mode = %s"
    " AND tm.state = 'on' AND t.state <> 'closed' AND tm.driver_state -> 'writes' @> %s AND tm.task_id > %s"
    " ORDER BY tm.task_id LIMIT %s"
)
"""The tasks with the mode whose state holds a write not claimed yet, after a task (module docstring, `run_pass`)."""
_SESSION = "SELECT model_id FROM hub.session WHERE id = %s AND task_id = %s AND depth > 0"
"""The recorded model of a subagent session of the task (KONZEPT E-80)."""
_FIELD = re.compile(r"[A-Za-z0-9][A-Za-z0-9 ._:/@+()-]{0,63}")
"""The form of a model field the record names (provider, label, model number)."""
REFUSALS = (
    "records_decide",
    "not_coordinated",
    "not_current",
    "scoped",
    "not_clean",
    "not_reviewer",
    "not_app_author",
    "not_policy_model",
    "hub_writer_unavailable",
    "recorded",
)
"""Why `record_review` records nothing (its answer), in the order checked; `records_decide` first of all: while the
record decides the reviewing subagent gives the record itself and the hub writes no review comment
(docs/platform/pull-request-records.md, "When the comments end")."""
Connection = psycopg.Connection[Any]
_after: list[UUID] = [store.FIRST]
"""The last task of the pass before (`run_pass`); a position of this process only, never a fact."""


def _merge_scope() -> github_access.Scope | None:
    """The organization's scope the merge executor wired and refreshes each pass (`merging.jobs._Wired.scope`,
    ADR-1778), None while it wired none."""
    from agent_hub.merging import jobs as merging_jobs  # noqa: PLC0415 - the merge executor's job module, read lazily

    return merging_jobs._Wired.scope


@dataclass(frozen=True)
class Target:
    """The pull request a write goes to: its repository, its number and its organization."""

    repo: str
    number: int
    org: str


class Coordination:
    """The coordination executor's writer (module docstring): the provider's role `coordinator`, operation
    `pull.comment`; `source` answers the process's provider."""

    def __init__(
        self,
        source: Callable[[], DfxAppProvider | None] = shared.current,
        scope: Callable[[], github_access.Scope | None] = _merge_scope,
    ) -> None:
        self._source = source
        self._scope = scope

    def permits(self, org: str, repo: str) -> bool:
        """Organization `org` may have `repo` written through the installation (`Scope.permits`, ADR-1778), by the
        scope the merge executor reads and refreshes (`merging.jobs`): this executor reads nothing at GitHub itself
        (KONZEPT E-93)."""
        found = self._scope()
        return found is not None and found.permits(org, repo)

    def known(self) -> bool:
        """The merge executor's scope exists and GitHub has answered which repositories the installation reaches
        (`Scope.known`); before that the hub makes none of these writes (`writes_for`)."""
        found = self._scope()
        return found is not None and found.known

    def decides(self, repo: str) -> bool:
        """That scope decides on `repo` (`Scope.decides`): not while GitHub's answer may still lack the repositories of
        its account (ADR-2842). Until then no write there is refused as outside the scope."""
        found = self._scope()
        return found is not None and found.decides(repo)

    def permission(self, org: str, repo: str) -> bool | None:
        """`permits`, or None while that scope does not decide on `repo`, both of one answer of GitHub
        (`Scope.permission`): the question of every write that is ended for good on a refusal."""
        found = self._scope()
        return None if found is None else found.permission(org, repo)

    def reachable(self, org: str, repo: str) -> bool | None:
        """Whether the installation of `org` reaches `repo`, listed or not, None while that scope does not decide on it
        (`Scope.reachable`, ADR-3800): the question of the re-run an admin asked for outside the list."""
        found = self._scope()
        return None if found is None else found.reachable(org, repo)

    def available(self) -> bool:
        provider = self._source()
        return provider is not None and provider.ready()

    def organizations(self) -> frozenset[str]:
        provider = self._source()
        return frozenset({provider.tenant.lower()}) if provider is not None and provider.ready() else frozenset()

    def comment(self, target: Target, body: str) -> str:
        return self._post(target, "comments", {"body": body})

    def label(self, target: Target, name: str) -> str:
        """Add the label `name`, keeping the pull request's other labels."""
        return self._post(target, "labels", {"labels": [name]})

    def _post(self, target: Target, kind: str, body: dict[str, Any]) -> str:
        provider = self._source()
        if provider is None:
            return _code("refused", shared.refusal())
        try:
            # the token is minted here, before the write: a failure of it sent nothing (Review 2 of #1950)
            client = provider.role(ROLE).client(OPERATION, target.repo, tenant=target.org)
        except DfxAppError as error:
            return _code("refused", error.code)
        try:
            answer = client.request("POST", f"/repos/{target.repo}/issues/{target.number}/{kind}", json=body)
        except DfxAppError as error:
            if error.code == RATE_LIMITED:
                # GitHub's answer, which the provider raises as its rate limit with GitHub's status (provider.py, the
                # only `rate_limited` of a request): `http_<status>` as every other answer of GitHub
                return _code("refused", f"http_{error.status}")
            return _code("unclear" if error.code in SENT else "refused", error.code)
        if answer.status in (200, 201):
            return machine.DONE_WRITE
        return _code("unclear" if answer.status >= 500 else "refused", f"http_{answer.status}")


WRITER: list[Any] = [Coordination()]
"""The executor's writer of the passes and of `writes_for` (tests set a double)."""


def _code(kind: str, code: str) -> str:
    """`<kind>:<code>` with the code in lower case, at most 40 characters of `[a-z0-9_]`."""
    return f"{kind}:" + (re.sub(r"[^a-z0-9_]", "_", code.lower())[:40] or "unknown")


def writes_for(org: UUID) -> bool:
    """The executor can write for `org` now (module docstring), from memory only."""
    writer = WRITER[0]
    return bool(writer.available()) and str(org).lower() in writer.organizations() and bool(writer.known())


def app_author() -> str:
    """The login of DFX Agent's App as GitHub names the author of its pull requests (`<slug>[bot]`)."""
    return f"{identity.load().slug}[bot]"


def _pull(connection: Connection, task_id: UUID, state: machine.State) -> tuple[Any, ...] | None:
    """The reader's row of the task's pull request as the machine reads it (`store._PULL`), when it is the state's:
    its state, head, draft, labels, base and author; None otherwise."""
    row = connection.execute(store._PULL, (task_id,)).fetchone()
    if row is None or (row[1], row[2]) != (state.repo, state.number):
        return None
    return (row[3], row[4], row[5], row[6], row[23], row[12], row[10])


PROVIDERS: tuple[tuple[str, str], ...] = (("claude-", "Anthropic"), ("deepseek/", "DeepSeek"), ("gpt-", "OpenAI"))
"""The provider of a model by the start of its ID, as the device's check of an A38 record names it
(`agent_runner.github.a38_models.PROVIDERS`, which the hub may not import)."""


def model_fields(model_id: str, catalog: Mapping[str, Mapping[str, Any]]) -> tuple[str, str, str] | None:
    """Provider, label and model number of `model_id` as an A38 record names them (KONZEPT E-80): the provider of its
    family (`PROVIDERS`) and its label in the hub's model catalog; None for a model without either, which the hub never
    names in a record."""
    provider = next((name for prefix, name in PROVIDERS if model_id.startswith(prefix)), None)
    entry = catalog.get(model_id)
    label = entry.get("label") if isinstance(entry, Mapping) else None
    if provider is None or not isinstance(label, str) or _FIELD.fullmatch(label) is None:
        return None
    if _FIELD.fullmatch(model_id) is None:
        return None
    return provider, label, model_id


def _fell_back(connection: Connection, state: Any, pull: Any, model_id: str) -> bool:
    """Whether a Review 2 of `model_id` counts for the task's pull request beside the decided model: it is the base's
    `review2_model` and a task of the pull request - any task linked to it, as every gate reads it - fell back to it
    (ADR-1882 amendment of 2026-12-23, `agent_hub.agents.review2_fallback.for_pull`)."""
    from agent_hub.agents import review2_fallback  # noqa: PLC0415 - the agents package imports the models area
    from agent_hub.automerge.rules import policy  # noqa: PLC0415 - the policy module reads the GitHub app's errors

    try:
        fallback = policy.load().review2_fallback(cast(str, state.repo), str(pull[4]))
    except ValueError:
        return False
    return fallback == model_id and review2_fallback.for_pull(connection, UUID(str(pull[6])), int(state.number))


def record_review(  # noqa: PLR0911 - one answer per check, in the order of `REFUSALS`
    connection: Connection,
    task_id: UUID,
    *,
    run: int,
    head: str,
    session_id: UUID,
    passes: int,
    confirmed: str | None,
    catalog: Mapping[str, Mapping[str, Any]],
    now: datetime,
    records: bool = False,
) -> str | None:
    """Record the hub's review comment of run `run` for `head` (module docstring, `record_review`) in the caller's
    transaction; None when recorded, else the reason (`REFUSALS`). `confirmed` is the auto-merge class the reviewer
    confirmed (`CLASSES`), or None; `catalog` the models of the hub's catalog (`config.model_catalog.models()`), from
    which the hub takes the label of the session's recorded model. `records` is the switch `records_decide`: while it
    is on the hub records no review comment and reads nothing (`records_decide`)."""
    if records:
        return "records_decide"
    row = connection.execute(store.ROW.replace(" SKIP LOCKED", ""), (task_id, store.MODE)).fetchone()
    if row is None:
        return "not_coordinated"
    state, task = machine.State.of(row[0]), TaskRow(*row[1:])
    order, kind = state.order, machine.REVIEW_1 if run == 1 else machine.REVIEW_2
    if run not in (1, 2) or state.head != head or order is None or order.kind != kind or order.head != head:
        return "not_current"
    if order.scope is not None:
        # a scoped Review 1 (ADR-1476) names its scope and its own prompt in its record, which the hub's record of
        # the fixed prompt does not: the session posts it as before (Review 1 of #1950)
        return "scoped"
    if passes < 1 or (confirmed is not None and confirmed not in CLASSES):
        return "not_clean"
    session = connection.execute(_SESSION, (session_id, task_id)).fetchone()
    model = None if session is None or session[0] is None else model_fields(str(session[0]), catalog)
    if model is None:
        return "not_reviewer"
    pull = _pull(connection, task_id, state)
    if pull is None or str(pull[5] or "").lower() != app_author():
        return "not_app_author"
    wanted = texts.review2_model(cast(str, state.repo), str(pull[4])) if run == 2 else None
    if wanted is not None and wanted != model[2] and not _fell_back(connection, state, pull, model[2]):
        return "not_policy_model"  # ADR-1882: a Review 2 of another model counts for nothing; the session posts it
    if not writes_for(task.org_id):
        return "hub_writer_unavailable"
    if state.write_of(machine.REVIEW_COMMENT, run) is not None:
        return "recorded"
    at = store.in_ms(now)
    found = machine.Write(
        id=UUID(uuid7()),
        kind=machine.REVIEW_COMMENT,
        head=head,
        at=at,
        run=run,
        session_id=session_id,
        passes=passes,
        model=model,
        confirmed=confirmed,
    )
    after = replace(state, writes=(*state.writes, found))
    modes.keep_hub_driver(connection, task, store.MODE, store.with_others(row[0], after.json(at)), now=now)
    return None


def _checked(state: machine.State, write: machine.Write, pull: tuple[Any, ...] | None) -> bool:
    """The write still applies (module docstring, `run_pass` step 1): the pull request is open at exactly its head,
    which is the head of the state; the label only on a draft without `ci`."""
    if pull is None or pull[0] != "open" or pull[1] != write.head or state.head != write.head:
        return False
    if write.kind == machine.LABEL_CI:
        labels = tuple(pull[3] or ())
        return bool(pull[2]) and not any(str(label).strip().lower() == CI for label in labels)
    return True


def _text(write: machine.Write, repo: str, number: int, base: str | None, classes: bool = False) -> str | None:
    """The text of a comment write, None for one the hub's copy of the guard's parser does not read as a clean
    review of the run and head (module docstring, `run_pass` step 1); the label has none. `classes` is the switch
    `finding_classes`: the record names the prompt the job gave (`texts.review_record`, ADR-2294)."""
    if write.kind == machine.CLOSING_COMMENT:
        return texts.hub_closing_comment(write, repo, number)
    if write.kind != machine.REVIEW_COMMENT:
        return ""
    named = {"classes": True} if classes else {}  # off, the calls are exactly those before ADR-2294
    body = texts.review_record(write, repo, number, base, **named)
    read = a38_reviews.read_comment(body, **named)
    if read is None or (read.run, read.head, read.result) != (write.run, write.head, machine.NO_DEFECT):
        return None
    return body


def _ended(state: machine.State, write_id: UUID, now: datetime, outcome: str | None) -> machine.State:
    """The state with the write `write_id` claimed at `now` and, when given, its outcome."""
    writes = tuple(
        replace(found, claimed_at=found.claimed_at or now, outcome=outcome or found.outcome)
        if found.id == write_id
        else found
        for found in state.writes
    )
    return replace(state, writes=writes)


Claimed = tuple[machine.Write, Target, str]


ENDED_BY_RECORDS = (machine.LABEL_CI, machine.REVIEW_COMMENT)
"""The hub's writes that end while the record decides (`records_decide`, docs/platform/pull-request-records.md, "When
the comments end"): an open one recorded before the switch is ended `stale` and never written, since the label starts
nothing then and the review is the subagent's record; the closing comment ends with the kind `closing`."""


def _claim(
    connection: Connection, task_id: UUID, now: datetime, classes: bool = False, *, records: bool = False
) -> Claimed | str | None:
    """Step 1 for the task's first open write: the claimed write with its target and text, the outcome of a write
    ended at once (`stale`, `UNAVAILABLE`, `refused:record_invalid`), or None when nothing is to do (another
    transaction holds the row, the mode is off, no open write). With `records` (the switch `records_decide`) a write
    of `ENDED_BY_RECORDS` is ended `stale`."""
    row = connection.execute(store.ROW, (task_id, store.MODE)).fetchone()
    if row is None:
        return None
    state, task = machine.State.of(row[0]), TaskRow(*row[1:])
    write = next((found for found in state.writes if found.open), None)
    if write is None:
        return None
    pull = _pull(connection, task_id, state)
    text = _text(write, cast(str, state.repo), cast(int, state.number), None if pull is None else pull[4], classes)
    writer, repo = WRITER[0], cast(str, state.repo)
    outcome: str | None = None
    if not _checked(state, write, pull) or (records and write.kind in ENDED_BY_RECORDS):
        outcome = machine.STALE_WRITE
    elif not writes_for(task.org_id) or (permitted := writer.permission(str(task.org_id), repo)) is None:
        outcome = UNAVAILABLE
    elif not permitted:
        outcome = OUT_OF_SCOPE  # the scope decides on it: outside it the write is refused (ADR-1778)
    elif text is None:
        outcome = "refused:record_invalid"
    after = _ended(state, write.id, now, outcome)
    modes.keep_hub_driver(connection, task, store.MODE, store.with_others(row[0], after.json(now)), now=now)
    if outcome is not None:
        return outcome
    target = Target(repo=cast(str, state.repo), number=cast(int, state.number), org=str(task.org_id))
    return write, target, cast(str, text)


def _written(writer: Any, write: machine.Write, target: Target, text: str) -> str:
    """Step 2, outside every transaction: the outcome of the write."""
    try:
        if write.kind == machine.LABEL_CI:
            return str(writer.label(target, CI))
        return str(writer.comment(target, text))
    except Exception:  # an error the writer did not name is recorded as `failed` and never stops the pass
        LOG.exception("coordinator.writes write=%s failed", write.id)
        return "failed"


def _record(connection: Connection, task_id: UUID, write_id: UUID, outcome: str, now: datetime) -> None:
    """Step 3: the outcome on the write, when the state still holds it (a new head dropped it)."""
    row = connection.execute(store.ROW.replace(" SKIP LOCKED", ""), (task_id, store.MODE)).fetchone()
    if row is None:
        return
    state, task = machine.State.of(row[0]), TaskRow(*row[1:])
    if not any(found.id == write_id for found in state.writes):
        return
    after = _ended(state, write_id, now, outcome)
    modes.keep_hub_driver(connection, task, store.MODE, store.with_others(row[0], after.json(now)), now=now)


def _one(
    pool: Any, task_id: UUID, now: datetime, writer: Any, classes: bool = False, *, records: bool = False
) -> str | None:
    """Steps 1 to 3 for the task's first open write; the name it is counted by, None when nothing was done."""
    try:
        with transaction(pool) as connection:
            claimed = _claim(connection, task_id, now, classes, records=records)
        if not isinstance(claimed, tuple):
            return claimed
        write, target, text = claimed
        outcome = _written(writer, write, target, text)
        with transaction(pool) as connection:
            _record(connection, task_id, write.id, outcome, now)
    except Exception:  # one task's failure is logged and never stops the others; a claim is never written again
        LOG.exception("coordinator.writes task=%s failed", task_id)
        return "error"
    LOG.info("coordinator.writes task=%s kind=%s head=%s outcome=%s", task_id, write.kind, write.head[:12], outcome)
    return outcome


def run_pass(pool: Any, now: datetime, writer: Any, *, classes: bool = False, records: bool = False) -> dict[str, int]:
    """One pass (module docstring); the count of each outcome. A write the executor cannot make is ended visibly
    (`UNAVAILABLE`) and given back to the session (`machine._given_back`), so no task waits for a write nobody
    makes. `classes` is the switch `finding_classes` (`_text`), `records` the switch `records_decide`
    (`ENDED_BY_RECORDS`)."""
    now = store.in_ms(now)
    with transaction(pool) as connection:
        rows = connection.execute(_OPEN, (store.MODE, Jsonb([{"claimed_at": None}]), _after[0], LIMIT)).fetchall()
        if len(rows) < LIMIT and _after[0] != store.FIRST:  # going round to the first ones, as `store.candidates`
            more = connection.execute(
                _OPEN, (store.MODE, Jsonb([{"claimed_at": None}]), store.FIRST, LIMIT - len(rows))
            ).fetchall()
            rows += [row for row in more if row not in rows]
    tasks = [cast(UUID, row[0]) for row in rows]
    _after[0] = tasks[-1] if tasks else store.FIRST
    counted: dict[str, int] = {}
    for task_id in tasks:
        name = _one(pool, task_id, now, writer, classes, records=records)
        if name is not None:
            counted[name] = counted.get(name, 0) + 1
    return counted


def sweep(context: Any) -> dict[str, int]:
    """The job: one pass with the executor's writer (module docstring), under the switches `finding_classes` and
    `records_decide` (both off for a context without the hub's configuration or switches)."""
    switches = getattr(getattr(context, "config", None), "features", None) or OFF
    classes, records = switches.enabled(FINDING_CLASSES), switches.enabled(RECORDS_DECIDE)
    return run_pass(context.pool, context.clock(), WRITER[0], classes=classes, records=records)


JOBS = (Job("coordinator.writes", INTERVAL_SECONDS, sweep),)
