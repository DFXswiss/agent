"""The states of the checks of a head for auto-merge (ADR-1316 P5): copies of `agent_runner.github.automerge`
(`run_state`, `status_state`, `named_state`, `required_lifecycle`, `check_matches`, `required_state`, `placeholder`,
`documented_skip`, `ran_state`, `workflows_state`, `checks_with`) and `agent_runner.github.merge.checks_state`, the
device's words kept, compared with them by `tests/platform/hub/automerge/rules/test_rules_parity.py`.

A run is `{name, status, conclusion, suite}` (`suite` the check suite's ID or None), a status `{context, state}`, a
workflow run `{path, status, conclusion, order, suite}` (`order` = `(created_at, id)`, the time as `time_of` reads it).
"""

from __future__ import annotations

import re
from collections.abc import Collection, Iterable, Mapping
from datetime import datetime
from typing import Any

from agent_hub.dfx_app import display
from agent_hub.pulls import derive

GOOD_CONCLUSIONS = frozenset({"success", "neutral", "skipped"})
"""`merge.GOOD_CONCLUSIONS`: the conclusions Ready's state takes as passed."""
HUB_STATUS = derive.HUB_STATUS
"""The status the hub's pull request orchestration writes with its explanation of a head (ADR-1661 step 5,
`agent_runner.github.merge.HUB_STATUS`): no check of the head, so neither the gate, Ready's state nor the facts count
it."""
LIGHT_STATUS = derive.LIGHT_STATUS
"""The status in which the hub shows the state of the light checks on the page of the pull request
(`agent_hub.prflow.cistatus`, PR-2915; `agent_runner.github.merge.LIGHT_STATUS`): it says what the light checks
themselves say, so it is no check of the head either and nothing waits for it."""
HUB_STATUSES = derive.HUB_STATUSES
"""The hub's own statuses, left out wherever the checks of a head are judged."""
DISPLAY = "display"
"""The key of a run that is a check run of the hub's App and only shows a run or the state of the light checks on the
page of the pull request (`agent_hub.dfx_app.display`, ADR-3794): no check of the head and never a verdict, so it is
left out wherever the checks of a head are judged (`judged`)."""
OWN = "own"
"""The key of a run that is a verdict of the platform's own App (`display.is_verdict`), such as the check runs of the CI
controller (ADR-871 section 10): a check of the head like any other, but the only one whose name is trusted."""
APART = "apart"
"""The key of a run that does not prove who posted it (`agent_hub.dfx_app.display.apart`): a check like every other, but
where only the newest run of a name counts it neither replaces another one nor is replaced."""
HEAVY_ROWS = "heavy test rows"
"""The check that says whether every heavy test run the change touches has a renewed row that passed or is ignored
(`scripts/list_checks.py --rows`, ADR-3478). It holds Ready and every merge like any other check, but it is no light
check: a heavy run starts only after fully green light checks (`light_alone`). The commit status of this name only shows
the result, and only a final one: while a run is open there is none, which is never green. Where the head owes the
result, the hub reads it from the run itself (`agent_hub.automerge.heavyrows`)."""
ROWS = "heavy_rows_v2"
"""The kept fact with the state of `HEAVY_ROWS`, written by every build: `success`, `failure`, `OPEN`, or `pending`
while nobody judged the rows or their verdict did not read (`rows_state`). The name carries the version of that
judgement: facts of an older build, which could take the job of an earlier attempt for the last one, or of one before
the check lack this name, so no decision takes them (`hubfacts.fresh`) and they are built anew at once
(`hubfacts._UNNAMED`). A change of what the judgement accepts takes a new name. The facts of a build before this name
hold the same states under `heavy_rows`, which nobody reads any more."""
OPEN = "open"
"""The state of `HEAVY_ROWS` while a heavy run the change owes has no row yet: it is due or still runs, so the check has
no result (ADR-3478, amendment of 2026-12-28 on open runs). Neither red nor green: it holds the head like `pending`, and
asks for the runs like `failure`."""
BAD_STATUSES = frozenset({"failure", "error"})
CANCELLER_JOB = "nothing to run"
"""The one job of the canceller's called workflow (ADR-957 point 4): skipped by design."""

Run = Mapping[str, Any]


def github_id(value: object) -> int | None:
    """GitHub's ID of a check run, check suite, workflow run or status, as `hub.core_check.github_id` keeps it: a whole
    number above zero; None out of form. It is the one judgement of an ID (the hub's own, no copy), so no two entries
    meet at a value that names none (`hubfacts._left_out`) and none that is too large stands as the newest."""
    return value if type(value) is int and 0 < value < 2**63 else None


def marked(run: Run) -> dict[str, Any]:
    """`DISPLAY` for a check run of GitHub's REST API that is a display, `OWN` for a verdict of the same App, `APART`
    for one that does not prove who posted it, which is never a verdict; nothing for every other check of the head."""
    if display.is_display(run):
        return {DISPLAY: True}
    if display.is_verdict(run):
        return {OWN: True}
    return {APART: True} if display.apart(run) else {}


def undisplaced(runs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Of the runs of one name those no other one replaced: each whose ID is missing or out of form (`github_id`), then
    the newest by GitHub's ID, if one has any. A run without an ID has no place in that order, so like one of `APART` it
    neither replaces another one nor is replaced; every one is judged, and the worst result counts (the hub's own, no
    copy)."""
    placed = [run for run in runs if github_id(run.get("id")) is not None]
    newest_placed = [max(placed, key=lambda run: int(run["id"]))] if placed else []
    return [*(run for run in runs if github_id(run.get("id")) is None), *newest_placed]


def with_own_run(name: str, runs: list[dict[str, Any]], statuses: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """`statuses` with the App's newest own check run `name` (`OWN`, by GitHub's ID) read as a status of that context;
    where a status of it or a run without an ID (`undisplaced`) stands as well, the worst of them, so none hides a red
    or unfinished other one. The lists hold no run a newer green status outlived (`hubfacts._counting`)."""
    own = [run for run in runs if run["name"] == name and run.get(OWN)]
    if not own:
        return statuses
    counted = undisplaced(own)
    states = [run_state(run) for run in counted]
    states += [status_state(status) for status in statuses if status["context"] == name]
    rest = [status for status in statuses if status["context"] != name]
    return [*rest, {"context": name, "state": worst(states), "id": counted[-1].get("id")}]


ODD_SUITE = 0
"""The check suite of a check run whose answer names one out of form (`hubfacts._suite_of`): no suite of GitHub has this
ID, and the hub names none of a workflow run so (`github_id`), so nothing ties the run to a workflow and it stays a
check."""
ACTIONS_SLUG = "github-actions"
"""The slug of the App that posts the check runs of GitHub Actions."""
FOREIGN = "foreign"
"""The key of a listed check run that names another app than GitHub Actions: no workflow run posted it. Absent for one
of GitHub Actions and for one that names no app, which proves nothing (`agent_hub.automerge.heavyrows`, ADR-3478)."""


def foreign(run: Run) -> dict[str, Any]:
    """`FOREIGN` for a check run of GitHub's REST API that another app than GitHub Actions posted; nothing for any other
    one."""
    app = run.get("app")
    slug = app.get("slug") if isinstance(app, Mapping) else None
    return {FOREIGN: True} if isinstance(slug, str) and slug and slug != ACTIONS_SLUG else {}


def judged(runs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The runs that are checks of the head: every one but a display of the hub (`DISPLAY`)."""
    return [run for run in runs if not run.get(DISPLAY)]


def worst(states: Iterable[str]) -> str:
    """`failure` when a state is neither `success` nor `pending`, else `pending` when one is, else `success`."""
    found = set(states)
    if found - {"success", "pending"}:
        return "failure"
    return "pending" if "pending" in found else "success"


def run_state(run: Run) -> str:
    """A check run of a named check: `pending` while it runs, `success` only for the conclusion `success`."""
    if run["status"] != "completed":
        return "pending"
    return "success" if run["conclusion"] == "success" else "failure"


def status_state(status: Run) -> str:
    """A commit status: `success` and `pending` as they are, any other state `failure`."""
    return {"success": "success", "pending": "pending"}.get(str(status["state"]), "failure")


def named_state(names: tuple[str, ...], runs: list[dict[str, Any]], statuses: list[dict[str, Any]]) -> str:
    """The state of the checks a link names over the runs and statuses: `none` without names, else the first of
    `failure`, `missing`, `pending` that one of them is, else `success`."""
    if not names:
        return "none"
    states = []
    for name in names:
        found = [run_state(run) for run in runs if run["name"] == name]
        found += [status_state(status) for status in statuses if status["context"] == name]
        states.append(worst(found) if found else "missing")
    for word in ("failure", "missing", "pending"):
        if word in states:
            return word
    return "success"


def required_lifecycle(
    config: Mapping[str, Any], base_ref: str, labels: frozenset[str]
) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """The workflows and checks the trusted `lifecycle` requires of the pull request: `required_workflows`, each of
    `conditional_workflows` whose `base_branches` name the base or whose `labels_any` name a label, and the
    `required_checks` of those workflows; nothing without a `lifecycle`."""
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
    """The exact name, or the job of a reusable workflow `<required> / <called>`."""
    return isinstance(name, str) and (name == required or name.startswith(required + " / "))


def placeholder(run: Run) -> bool:
    """A skipped or neutral run of a matrix job that never expanded (`${{` in its name): no result."""
    return run["conclusion"] in {"skipped", "neutral"} and "${{" in str(run["name"])


def required_state(names: tuple[str, ...], runs: list[dict[str, Any]], statuses: list[dict[str, Any]]) -> str:
    """The required checks over the runs and statuses of the head and the merge commit: each needs one, and every one
    `success`; a name without any, or one still running, `pending`; placeholders are no result."""
    states: list[str] = []
    for required in names:
        found = [
            str(run["conclusion"]) if run["status"] == "completed" else "pending"
            for run in runs
            if check_matches(run["name"], required) and not placeholder(run)
        ]
        found += [str(status["state"]) for status in statuses if check_matches(status["context"], required)]
        states += found or ["pending"]
    return worst(states)


def documented_skip(run: Run, ignored: frozenset[int]) -> bool:
    """A check run that is no result of the head: a placeholder, a run of a workflow the lifecycle ignores (its check
    suite in `ignored`), or - for a run without a check suite only - the cancellers' skipped `nothing to run` job."""
    suite = run.get("suite")
    if placeholder(run) or (suite is not None and suite in ignored):
        return True
    name = str(run["name"])
    canceller = name == CANCELLER_JOB or name.endswith(" / " + CANCELLER_JOB)
    return suite is None and canceller and run["status"] == "completed" and run["conclusion"] == "skipped"


def ran_state(
    runs: list[dict[str, Any]],
    statuses: list[dict[str, Any]],
    verdicts: frozenset[str],
    ignored: frozenset[int] = frozenset(),
) -> str:
    """Every check of the head and the merge commit for an automatic merge: the documented skips left out; `none`
    when no check ran but the verdicts on the head, else each run and status `success` only."""
    kept = [run for run in runs if not documented_skip(run, ignored)]
    ran = [run for run in kept if run["name"] not in verdicts]
    if not ran and all(status["context"] in verdicts for status in statuses):
        return "none"
    return worst([run_state(run) for run in kept] + [status_state(status) for status in statuses])


def skipped(run: Run) -> bool:
    """A completed workflow run GitHub concluded `skipped`: no job of it ran."""
    return bool(run["status"] == "completed" and run["conclusion"] == "skipped")


def without_job(run: Run) -> bool:
    """A completed workflow run no job of which ran: skipped, or GitHub could not start it (`startup_failure`)."""
    return skipped(run) or bool(run["status"] == "completed" and run["conclusion"] == "startup_failure")


def not_run(paths: tuple[str, ...], runs: list[dict[str, Any]]) -> list[str]:
    """The required workflows without a run that had a job (the hub's own, no copy, `without_job`): such a run checked
    nothing and never passes (`workflows_state`), so only a start brings a result."""
    worked = {run["path"] for run in runs if not without_job(run)}
    return [path for path in paths if path not in worked]


def newest(runs: list[dict[str, Any]]) -> dict[str, Any] | None:
    """The workflow run with the latest `order` (first listed on a tie); None without a run."""
    found: dict[str, Any] | None = None
    for run in runs:
        if found is None or run["order"] > found["order"]:
            found = run
    return found


_TIME_RE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z")


def time_of(value: object) -> str:
    """The `created_at` of a workflow run for its `order`: GitHub's one form of a time, whose texts sort by time; empty
    for none, one out of form or one no calendar and clock has (month 13, hour 25), which has no place in that order
    (`latest`; the hub's own, no copy)."""
    if not isinstance(value, str) or _TIME_RE.fullmatch(value) is None:
        return ""
    try:
        datetime.strptime(value, "%Y-%m-%dT%H:%M:%S%z")
    except ValueError:
        return ""
    return value


def latest(runs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The workflow runs no other one replaced (`undisplaced`; the hub's own, no copy): the `newest` of those with a
    time, each other one of the same second whose `id` did not read (None), and each one without a time (`time_of`).
    Nothing says which of them is the newest, so every one is judged. Empty without a run."""
    last = newest([run for run in runs if run["order"][0]])
    undated = [run for run in runs if not run["order"][0]]
    if last is None:
        return undated
    unread = [run for run in runs if run is not last and "id" in run and run["id"] is None]
    return [last, *(run for run in unread if run["order"][0] == last["order"][0]), *undated]


def workflows_state(paths: tuple[str, ...], runs: list[dict[str, Any]]) -> str:
    """The required workflows over the workflow runs: the newest run that did work decides (else the newest skipped
    one), only `success` passes, none or a running one is `pending`; the worst of several no order tells apart
    (`latest`)."""
    states: list[str] = []
    for path in paths:
        own = [run for run in runs if run["path"] == path]
        worked = [run for run in own if not skipped(run)]
        deciding = latest(worked or own)
        states += [str(run["conclusion"]) if run["status"] == "completed" else "pending" for run in deciding]
        if not deciding:
            states.append("pending")
    return worst(states)


LIGHT_ALONE = "light_alone"
"""The kept fact with the checks of the head without `HEAVY_ROWS` while that check is not green (`light_alone`); absent
otherwise."""


def rows_of(statuses: list[dict[str, Any]]) -> str:
    """The state of `HEAVY_ROWS` by the commit statuses alone, for a head that owes no verdict of a run
    (`agent_hub.automerge.heavyrows`): `success` without one."""
    return worst(status_state(status) for status in statuses if status["context"] == HEAVY_ROWS)


def without_rows(statuses: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The statuses but `HEAVY_ROWS`."""
    return [status for status in statuses if status["context"] != HEAVY_ROWS]


def light_alone(
    runs: list[dict[str, Any]],
    statuses: list[dict[str, Any]],
    verdicts: frozenset[str],
    ignored: frozenset[int] | None,
    required: str,
    *,
    leave_out: frozenset[str],
    rows: str,
) -> dict[str, Any]:
    """The fact `LIGHT_ALONE` (the hub's own, no copy): `red` (`red_checks`) and `checks` (`ran_state` with `verdicts`
    and `leave_out` left out, and `required`; `failure` for `ignored` None, unread) of the lists without `HEAVY_ROWS`.
    Empty while `rows`, the state of that check, is `success`."""
    if rows == "success":
        return {}
    rest = without_rows(statuses)
    state = "failure" if ignored is None else checks_with(ran_state(runs, rest, leave_out, ignored), required)
    return {LIGHT_ALONE: {"red": red_checks(runs, rest, verdicts), "checks": state}}


def light_unseen() -> dict[str, Any]:
    """The fact `LIGHT_ALONE` of a head whose checks did not read: nobody knows the verdict on its rows either. A new
    one for each head, so no later write to the facts of one head changes those of another."""
    return {LIGHT_ALONE: {"red": True, "checks": "failure"}}


def rows_state(facts: Mapping[str, Any]) -> str:
    """The state of `HEAVY_ROWS` in the kept facts (`ROWS`). Facts of a build before that fact say nothing of the rows,
    also not that they were found complete, so they are `pending`; no decision takes them (`hubfacts.fresh`). The same
    holds for facts whose verdict an older version of the judgement gave (`ROWS`)."""
    found = facts.get(ROWS)
    return found if found in ("success", "failure", OPEN) else "pending"


RUNNING = "checks_running"
"""The kept fact that a check of the head has no result yet (`running`); absent otherwise. A gate that holds the head
until its checks are green turns `checks` into `failure` already while they run (`hubfacts._gate_holds`), so only this
fact tells such a head from one that nothing will turn green (`agent_hub.coordinator.store.wait_of`,
`agent_hub.automerge.store._told`)."""


def checks_with_rows(state: str, rows: str) -> str:
    """The `checks` fact with the check of the rows of the heavy runs: a red one is red, and one whose runs are open or
    that nobody judged keeps a head from `success`."""
    if rows == "failure":
        return "failure"
    return "pending" if rows != "success" and state == "success" else state


def running(
    workflows: tuple[str, ...],
    workflow_runs: list[dict[str, Any]] | None,
    runs: list[dict[str, Any]],
    statuses: list[dict[str, Any]],
    *,
    verdicts: frozenset[str],
    ignored: frozenset[int] | None,
) -> dict[str, Any]:
    """The fact `RUNNING` (the hub's own, no copy): a required workflow, a check run or a status of the head is queued
    or runs. The `verdicts` and the rows of the heavy runs are none: the first may wait for the very review this fact
    holds back, and `LIGHT_ALONE` names the second."""
    open_workflows = workflow_runs is not None and any(
        workflows_state((path,), workflow_runs) == "pending" for path in workflows
    )
    open_runs = any(
        run_state(run) == "pending"
        for run in runs
        if run["name"] not in verdicts and not documented_skip(run, ignored or frozenset())
    )
    open_statuses = any(
        status_state(status) == "pending" for status in without_rows(statuses) if status["context"] not in verdicts
    )
    return {RUNNING: True} if open_workflows or open_runs or open_statuses else {}


WORKFLOW_RED = "workflow_red"
"""The kept fact whether a required workflow or a check run really ended without `success` (`workflow_red`), so `checks`
stays `failure` whatever the running checks bring. `red_checks` counts neither a workflow without a failed check run nor
a check run that ended `skipped` or `neutral`, so only this fact tells such a head from one whose checks only run
(`agent_hub.automerge.store._told`). What did not read is no failure (`UNREAD`). Absent in the facts of a build before
it: nobody knows."""
UNREAD = "checks_unread"
"""The kept fact of what a build could not read, for the notice to the task alone (`agent_hub.automerge.store._told`):
no part of the facts key and of no decision (`hubfacts.facts_of`). Every build writes it (`hubfacts._told_ends`), so
facts without it are of a build that says nothing of this (`conditions.Facts.tell_judged`).
`True`, an outage: lists of checks or workflow runs did not read while no check, workflow or judgement of the hub that
did read is a failure. `checks` stays `failure`, which holds the merge, and the task is told that nobody knows whether a
check is red (`agent_hub.automerge.store.UNREAD`). It says nothing of other reads: a gate, a verdict of it, migrations
or an ignored row that did not read never make it `True`. Each failure found later ends it (`add_failure`).
Else a list of what is withheld from the task (`WITHHELD`, `GUARD_UNREAD`), mostly empty. All of it stands under this
one name because the release before knows the name, keeps it out of its facts key and reads `True` alone: a further fact
would give each head another key there, so after a rollback a refused merge would be ordered again and a running attempt
taken back."""
WITHHELD = "checks"
"""The entry of `UNREAD` of a build in which `checks` is `failure` for something that may be none of the head: a failed
check whose workflow may be an ignored one, a skipped check whose workflow the base may have deleted
(`hubfacts._place`), a gate rule or an ignored row that did not read (`withhold`). Nothing else it read is a failure.
The task is told `UNREAD` in place of `checks`, and `checks` itself once the time of the head has passed
(`agent_hub.automerge.store.WITHHELD_S`): unlike an outage, this may be a failure for good. Each failure found later
takes it away (`add_failure`). Migrations that did not read are withheld the same way and have a fact of their own
(`hubfacts.MIGRATIONS_UNREAD`)."""
GUARD_UNREAD = "guard_unread"
"""The entry of `UNREAD` of a build that could not read the gate's verdict (`rules.policy.guard_of`): `guard` is
`failure` all the same, which holds the merge, and the task is told of it as of `WITHHELD`. Beside an outage nothing
names it, as the task hears of that alone. Also the word of it in `proven`."""
GATE_UNREAD, LIGHT_UNREAD = "gate_unread", "light_rule_unread"
"""What `rules.gate.gate_passes` and `light_passes` add to `proven` where GitHub did not answer: they hold the head, but
not for anything they found."""
LIGHT_IDLE = "light_rule_idle"
"""What `light_passes` adds to `proven` beside `rules.gate.LIGHT_FAILED` where only runs without a job failed
(`without_job`): they checked nothing."""


def withheld(facts: Mapping[str, Any]) -> list[str]:
    """What `UNREAD` of the `facts` names as withheld, nothing for an outage and for facts without it."""
    found = facts.get(UNREAD)
    return list(found) if isinstance(found, list) else []


def add_failure(facts: dict[str, Any]) -> None:
    """Write a real failure found after the lists of checks were judged into `facts`: `checks` and `red_checks`, and no
    outage or `WITHHELD` in `UNREAD` any more. Every later source of a failure goes through here (the hub's own, no
    copy)."""
    facts["checks"], facts["red_checks"] = "failure", True
    facts[UNREAD] = [name for name in withheld(facts) if name != WITHHELD]
    facts.pop(REFUSED, None)


REFUSED = "guard_refused"
"""The kept fact, only ever `True` and only beside an outage or `WITHHELD`, that the gate's verdict is red for a reason
what did not read cannot change: one of its own (`rules.policy.refuses_itself`), or any one where every list of checks
read (`withhold`). The task is told `guard`, not `UNREAD`."""


def withhold(facts: dict[str, Any]) -> None:
    """Write that a gate rule or an ignored row did not read into `facts` (the hub's own, no copy), before the caller
    makes `checks` `failure` for it: `WITHHELD`, unless something else makes it one already. A red verdict of the gate
    that did read stays what the task is told (`REFUSED`)."""
    if facts["checks"] == "failure":
        return
    facts[UNREAD] = [WITHHELD, *withheld(facts)]
    if facts.get("guard") == "failure" and GUARD_UNREAD not in facts[UNREAD]:
        facts[REFUSED] = True


def add_guard(facts: dict[str, Any], proven: Collection[str]) -> None:
    """Name `GUARD_UNREAD` in `facts` where the verdict of the gate did not read (`proven`) and there is no outage."""
    if GUARD_UNREAD in proven and facts[UNREAD] is not True:
        facts[UNREAD] = [*withheld(facts), GUARD_UNREAD]


def add_proven(facts: dict[str, Any], proven: Collection[str]) -> None:
    """Write what the rules of the gate proved (`proven`: `rules.policy.REFUSED`, `rules.gate.LIGHT_FAILED`) into the
    `facts` of a head with an outage or `WITHHELD`, for what its task is told alone: a light check that failed makes
    the head `WORKFLOW_RED` and ends both, a refusal of the gate's own is `REFUSED`. A light workflow that failed
    without a job (`rules.gate.LIGHT_IDLE`) turns an outage into `WITHHELD`. Without the two every list read and says
    the same itself (the hub's own, no copy)."""
    outage, named = facts.get(UNREAD) is True, withheld(facts)
    if not outage and WITHHELD not in named:
        return
    if "guard" in proven:
        facts[REFUSED] = True
    if "checks" in proven:
        idle = LIGHT_IDLE in proven
        if outage:
            facts[WORKFLOW_RED], facts[UNREAD] = True, [WITHHELD] if idle else []
            add_guard(facts, proven)
        elif not idle:
            facts[UNREAD] = [name for name in named if name != WITHHELD]


def workflow_red(
    workflows: tuple[str, ...],
    names: tuple[str, ...],
    workflow_runs: list[dict[str, Any]] | None,
    runs: list[dict[str, Any]],
    *,
    verdicts: frozenset[str],
    ignored: frozenset[int] | None,
    unsure: frozenset[int] = frozenset(),
    settled: Collection[int] | None = None,
) -> dict[str, bool]:
    """The fact `WORKFLOW_RED` (the hub's own, no copy). True when a required workflow (`workflows`) ended red, and when
    a check run of `runs` ended without `success`: one `ran_state` counts, or one of a required check (`names`) as
    `required_state` counts it, but none of `verdicts`, which the gate posts itself. Workflow runs that did not read
    (`workflow_runs` None) are no failure. Without them nobody knows which check runs the lifecycle ignores (`ignored`
    None), so only those of a required check count then. What is a failure for certain (`WITHHELD`) is asked with
    `settled` and `unsure`: then those count too that can be of no ignored workflow (`counting`, with `settled`), and no
    skipped run does that may be one of a workflow the base deleted (`unsure`, `doubted`)."""
    rest = [run for run in runs if run["name"] not in verdicts]
    known = rest
    if ignored is None:
        known = [] if settled is None else counting(rest, names, ignored=None, settled=settled)
    counted = [run for run in known if not documented_skip(run, ignored or frozenset()) and not _doubted(run, unsure)]
    states = (
        workflows_state(workflows, workflow_runs or []),
        required_state(names, rest, []),
        worst(run_state(run) for run in counted),
    )
    return {WORKFLOW_RED: "failure" in states}


def _doubted(run: Run, unsure: frozenset[int]) -> bool:
    return skipped(run) and run["suite"] in unsure


def doubted(
    runs: list[dict[str, Any]], *, verdicts: frozenset[str], ignored: frozenset[int], unsure: frozenset[int]
) -> bool:
    """Whether a skipped check run holds the head of which nobody knows whether the base deleted its workflow (the hub's
    own, no copy): its suite is in `unsure` (`hubfacts.LeftOut`), and nothing else makes it no result of the head
    (`documented_skip`). `checks` counts it as a failure all the same."""
    return any(
        _doubted(run, unsure) and run["name"] not in verdicts and not documented_skip(run, ignored) for run in runs
    )


def counting(
    runs: list[dict[str, Any]],
    names: tuple[str, ...],
    *,
    ignored: frozenset[int] | None,
    settled: Collection[int] = (),
) -> list[dict[str, Any]]:
    """The check runs whose failure is one of the head, for the notice to the task alone (the hub's own, no copy): none
    of a workflow the lifecycle ignores (`ignored`, by check suite). Where the workflow runs did not read (None) nobody
    knows which those are, so only a run counts then that can be none of them: one without a check suite or with one out
    of form (`ODD_SUITE`), which no workflow run can name, one of another app than GitHub Actions (`FOREIGN`), one of a
    required check (`names`) and one whose suite is among `settled`, those of the workflow runs that did read and are of
    no ignored workflow."""
    if ignored is not None:
        return [run for run in runs if run["suite"] not in ignored]
    return [
        run
        for run in runs
        if run["suite"] in (None, ODD_SUITE)
        or run["suite"] in settled
        or run.get(FOREIGN)
        or any(check_matches(run["name"], name) for name in names)
    ]


LIFECYCLE_OPEN = "lifecycle_open"
"""The kept fact with what the trusted lifecycle requires and did not get (`lifecycle_open`); absent when nothing."""

IGNORED = "ignored_checks"
"""The kept fact with the checks of the workflows the trusted lifecycle ignores and of the skipped runs of workflows the
base deleted (`ignored_checks`, `hubfacts._left_out`), for the release page and its exception alone; absent when nothing
is left out."""


def ignored_checks(
    ignored: frozenset[int] | None,
    deleted: frozenset[int] = frozenset(),
    *,
    runs: list[dict[str, Any]],
    statuses: list[dict[str, Any]],
    verdicts: frozenset[str],
) -> dict[str, Any]:
    """The fact `IGNORED`: what `ran_state` leaves out of the runs because of their check suite, by GitHub's IDs
    (ADR-1821 section 12; the hub's own, no copy). Of the workflows the lifecycle ignores (`ignored`): `runs` - the
    check runs - and `suites` - the check suites, also one without a run. Of the skipped runs of workflows the base
    deleted (`deleted`), only where there are some: `skipped` - the check runs, which the release leaves out only while
    its own row says skipped too; it names no suite, so a failed one stays. `red_checks` is without all of them, since
    the fact of that name counts them. Empty when nothing is left out or the workflow runs did not read."""

    def idents(suites: frozenset[int]) -> list[int]:
        return sorted({run["id"] for run in runs if run["suite"] in suites and run["id"] is not None})

    if ignored is None or not ignored | deleted:
        return {}
    left = [run for run in runs if run["suite"] not in ignored | deleted]
    kept = {"runs": idents(ignored), "suites": sorted(ignored), "red_checks": red_checks(left, statuses, verdicts)}
    return {IGNORED: {**kept, "skipped": idents(deleted)} if deleted else kept}


def lifecycle_open(
    paths: tuple[str, ...],
    names: tuple[str, ...],
    workflows: list[dict[str, Any]] | None,
    *,
    runs: list[dict[str, Any]],
    statuses: list[dict[str, Any]],
) -> dict[str, Any] | None:
    """What stands behind the words of `workflows_state` and `required_state`, for a person who has to name it (ADR-1821
    section 12; the hub's own, no copy): `missing` - each required workflow that did not run (`not_run`) and each
    required check without a run or a status -, `running` - each whose deciding run has not completed -, `read`:
    whether the workflow runs read at all (`workflows` None: they did not), and `ran`: every workflow with a run of the
    head that had a job (`without_job`), required or not, so a start leaves it out (`prflow.live`), named only when
    there is one. None when nothing is open."""
    if not paths:
        return None
    if workflows is None:
        return {"missing": [], "running": [], "read": False}
    missing = not_run(paths, workflows)
    running: list[str] = []
    for path in paths:
        deciding = latest([run for run in workflows if run["path"] == path and not skipped(run)])
        if any(run["status"] != "completed" for run in deciding):
            running.append(path)
    found = [str(run["name"]) for run in runs if not placeholder(run)]
    found += [str(status["context"]) for status in statuses]
    missing += [name for name in dict.fromkeys(names) if not any(check_matches(ran, name) for ran in found)]
    if not missing and not running:
        return None
    ran = sorted({str(run["path"]) for run in workflows if not without_job(run)})
    return {"missing": missing, "running": running, "read": True, **({"ran": ran} if ran else {})}


def checks_with(state: str, required: str) -> str:
    """The `checks` fact of the state of every check and of what the lifecycle requires."""
    if state == "none" and required == "success":
        return "none"
    return worst(("success" if state == "none" else state, required))


def checks_state(runs: list[dict[str, Any]], statuses: list[dict[str, Any]]) -> str:
    """Ready's state of a head's checks (`merge.checks_state`): `none`, `failure`, `pending` or `success`; the hub's own
    statuses `HUB_STATUSES` and its displays (`DISPLAY`) are left out."""
    runs = judged(runs)
    statuses = [status for status in statuses if status["context"] not in HUB_STATUSES]
    if not runs and not statuses:
        return "none"
    failed = any(run["status"] == "completed" and run["conclusion"] not in GOOD_CONCLUSIONS for run in runs) or any(
        status["state"] in BAD_STATUSES for status in statuses
    )
    if failed:
        return "failure"
    waiting = any(run["status"] != "completed" for run in runs) or any(s["state"] == "pending" for s in statuses)
    return "pending" if waiting else "success"


def without_heavy(statuses: list[dict[str, Any]], heavy: frozenset[str]) -> list[dict[str, Any]]:
    """The statuses but those of the contexts `heavy`, the heavy checks of the base's definition: none runs in the CI,
    so what an earlier controller left there neither passes nor fails a head (ADR-4552)."""
    return [status for status in statuses if status["context"] not in heavy]


def without_heavy_runs(runs: list[dict[str, Any]], heavy: frozenset[str]) -> list[dict[str, Any]]:
    """The check runs but the platform App's own ones (`OWN`) of the contexts `heavy`, for the reason `without_heavy`
    names: the controller may report the last word of such a check as a check run (ADR-4550). One of another App stays
    a check of the head."""
    return [run for run in runs if not (run.get(OWN) and run["name"] in heavy)]


def only_hub_statuses_open(
    runs: list[dict[str, Any]], statuses: list[dict[str, Any]], heavy: frozenset[str] = frozenset()
) -> bool:
    """GitHub's word `unstable` of the head comes from the hub's own statuses and displays, or a report of a check that
    never runs (`heavy`, `without_heavy`, `without_heavy_runs`), alone (ADR-2915, ADR-3794; no copy): the head carries
    one, and every other check run and status passed or there is none. GitHub counts each status and check run that is
    not green, so a waiting or red entry of the light checks and a shown run that goes or failed make the word
    `unstable`, whatever the checks say. One that is green by now counts too: GitHub gave its word before the lists were
    read."""
    counted = without_heavy_runs(judged(runs), heavy)
    own = any(status["context"] in HUB_STATUSES | heavy for status in statuses) or len(counted) < len(runs)
    return own and checks_state(counted, without_heavy(statuses, heavy)) in ("none", "success")


def red_checks(runs: list[dict[str, Any]], statuses: list[dict[str, Any]], verdicts: frozenset[str]) -> bool:
    """A check of the lists failed other than the verdicts on A38 (`verdicts`), which stay red while the light checks
    are missing (`automerge.red_checks`)."""
    kept_runs = [run for run in runs if run["name"] not in verdicts]
    kept_statuses = [status for status in statuses if status["context"] not in verdicts]
    return checks_state(kept_runs, kept_statuses) == "failure"
