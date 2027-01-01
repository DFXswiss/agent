"""The verdict on the rows of the heavy runs a pull request touches, read from the run that judged them (ADR-3478).

The light workflow `WORKFLOW` judges the rows (`scripts/list_checks.py --rows`), names the result in an annotation of
the title `checks.HEAVY_ROWS` on its own job `JOB` and shows a final one as the commit status of that name. While a run
is open it posts no status, so only the annotation says so. The hub decides by the annotation alone. A commit status
says neither which run posted it nor from which commit: whoever may write statuses could post one, and a run of an older
commit could answer for this one. A check run belongs to exactly one commit and one workflow run, GitHub gives an
annotation only to the run it names, and both are read for the head the facts are built for. So the result counts only
from a job of the light workflow of exactly this head.

Which repository owes the verdict is the organization's setting (`agent_hub.automerge.mergerules`, `verified_rows`),
never a constant here: this module knows only the form in which any repository names it.

A re-run of only the failed jobs lists a job that passed before as a copy: a new check run with a higher ID, in the
check suite of the same workflow run, with the start time of the original and, by public reports, without its
annotations. So where the last job passed and names no verdict, the hub reads it from that very job in the earlier
attempts of the same run (`_original`), never from another run, another head or a job that ran anew.

The last job is the one that started last, not the one with the highest ID: with two workflow runs at one head a copy
of the first has the highest ID, while the second judged the rows later (`_attempts`). Where the order is not certain,
a green verdict counts only while no other run says anything else (`_disputed`): another run whose job started in the
same second, or, should a copy ever get a start of its own, one that judged the rows since the copy's original. Of
several passed jobs of one run with the same start the latest speaks, and an earlier one only where it names no verdict
(`_word`), since GitHub marks no copy as one.

GitHub answers the check runs and the workflow runs of a head one after the other, so each list may lack what the other
already names. Every run of the light workflow at the head has to be over. The latest job of one run in its first
attempt speaks at once; in every other case the hub asks once more for all attempts and believes only a list that holds
every job it saw before and, as the last job of each run, the one of that run's latest attempt (`_ran`). A check run
names no attempt, so GitHub's list of the jobs of exactly that attempt says which job this is (`_job_of`): a green job
of an earlier attempt never speaks for a later one whose job a list lacks. A check run of that name says nothing about
the rows where it names another app than GitHub Actions (`checks.FOREIGN`). Any other one in a check suite no workflow
run read belongs to is looked up by its suite (`_unlisted`): it says nothing either where GitHub names a run of another
workflow or of other pull requests alone. Of the light workflow, or without any run, it says that the list of the runs
is behind, since a check run of GitHub Actions always belongs to a workflow run.

`state` answers in one of these words:

- `success`: every such job ended, and every annotation of the title of the last one, or of its original, is a
  notice;
- `failure`: one of them is an error: every run the change owes has its row, and one failed and is not ignored or an
  entry is not valid; or the script could not judge;
- `open` (`checks.OPEN`): none is an error, and one is a warning: a run has no row yet, so it is due or still runs. That
  is no red (ADR-3478, amendment of 2026-12-28 on open runs), but it holds Ready and the merge, and the job for the runs
  follows. A branch whose script is older than that rule names a failed run by a warning too, so its head is `open`;
- `pending` (`UNJUDGED`): nobody has judged the rows of this head yet, or the hub could not read the result. A missing
  result is no proof that nothing is missing, so it holds Ready and Review 2 like a check that runs. A new run of the
  light workflow ends it, also where the order stays uncertain;
- None: this head owes no such result. That is a repository the setting does not name, a head of a fork without a run
  of the light workflow, where the hub starts no checks, a release branch (its release gate reads the rows), and a
  branch so old that its own workflow does not have the check yet. There a commit status of that name still counts as
  it stands (`rules.checks.rows_of`): `DFXswiss/front-api` posts one without an annotation, so the hub cannot tell which
  run it comes from.

The annotations of an ended check run never change, so the build asks for them once (`hubfacts.SETTLED`), in the
background and never in a request.
"""

from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence
from typing import Any, Final, NamedTuple

from agent_hub.automerge.rules import checks
from agent_hub.automerge.rules.read import is_holding
from agent_hub.coordinator import checks as coordinator_checks
from agent_hub.operations.releases import RELEASE_HEADS
from agent_hub.pulls.github_app import GitHubAppError

WORKFLOW: Final = ".github/workflows/platform-pr-check.yml"
JOB: Final = "platform tests"
"""The light workflow that judges the rows and the name of its job, the same in every repository; a test holds both to
the workflow file of this one."""
UNJUDGED = "pending"
IDLE = frozenset({"cancelled", "skipped", "startup_failure", "action_required", "stale"})
"""How a workflow run ends that may never have had a job: it judged nothing, so none is missing."""
LEVELS = frozenset({"notice", "warning", "failure"})
"""The levels GitHub documents for an annotation. Another or a missing one is no verdict, also not an open one, which
would order a job for runs nobody knows to be due."""


def owes(repo: str, pull: Mapping[str, Any], *, asked: bool) -> bool:
    """Whether a head of this pull request owes the verdict (module docstring): the setting asks the repository for it
    (`asked`), and the branch is no release branch of its own. A fork's head owes it once the light workflow ran there
    (`state`): no commit status would say that its runs are open."""
    head = pull.get("head")
    if not asked or not isinstance(head, Mapping):
        return False
    ref = head.get("ref")
    if not _own(repo, head):
        return True
    return isinstance(ref, str) and ref.casefold() not in {branch.casefold() for branch in RELEASE_HEADS}


def _own(repo: str, head: Mapping[str, Any]) -> bool:
    """The head is a branch of the repository itself, not of a fork."""
    source = head.get("repo")
    name = source.get("full_name") if isinstance(source, Mapping) else None
    return isinstance(name, str) and name.lower() == repo.lower()


async def _older(read: Any, repo: str, head: str) -> bool:
    """The workflow of the head does not have the check yet; False when it does not read."""
    try:
        text = await read.file(repo, WORKFLOW, head)
    except GitHubAppError as error:
        if is_holding(error):
            raise
        return False
    return isinstance(text, str) and checks.HEAVY_ROWS not in text


def _said(found: object) -> str | None:
    """What the annotations of the job say of the rows; None when none has the title of the check, and `UNJUDGED` for
    one of a level GitHub does not document (`LEVELS`)."""
    levels = [
        item.get("annotation_level")
        for item in (found if isinstance(found, list) else ())
        if isinstance(item, Mapping) and item.get("title") == checks.HEAVY_ROWS
    ]
    if not levels:
        return None
    if any(level not in LEVELS for level in levels):
        return UNJUDGED
    if all(level == "notice" for level in levels):
        return "success"
    return "failure" if "failure" in levels else checks.OPEN


class Head(NamedTuple):
    """The head that is judged: the reader, the repository, the number of the pull request and the head's SHA."""

    read: Any
    repo: str
    number: object
    sha: str


class Attempt(NamedTuple):
    """The job in one attempt of a run of the light workflow at the head."""

    started: str
    ident: int
    suite: int
    passed: bool
    foreign: bool


def _attempt(run: object) -> Attempt | None:
    """One entry of GitHub's list as an attempt; None for one out of form."""
    suite = run.get("check_suite") if isinstance(run, Mapping) else None
    if not isinstance(run, Mapping) or not isinstance(suite, Mapping):
        return None
    started, ident, of = run.get("started_at"), checks.github_id(run.get("id")), checks.github_id(suite.get("id"))
    if not isinstance(started, str) or ident is None or of is None:
        return None
    return Attempt(started, ident, of, run.get("conclusion") == "success", bool(checks.foreign(run)))


async def _attempts(read: Any, repo: str, head: str) -> list[Attempt]:
    """The ended check runs of the job's name at the head, of every suite and attempt, the last started first and the ID
    as tie-break; none where GitHub does not tell them all with their start. The query names the status, so GitHub
    answers it and never the mirror of a draft, which holds no start times."""
    query = {"check_name": JOB, "filter": "all", "status": "completed"}
    try:
        listed = await read.items(f"/repos/{repo}/commits/{head}/check-runs", key="check_runs", params=query)
    except GitHubAppError as error:
        if is_holding(error):
            raise
        return []
    found = []
    for run in listed:
        one = _attempt(run)
        if one is None:
            return []
        if run.get("name") == JOB:
            found.append(one)
    return sorted(found, reverse=True)


async def _job_of(read: Any, repo: str, run: Mapping[str, Any]) -> int | None:
    """The ID of the job in the latest attempt of the workflow run `run`, which is the ID of its check run: 0 where that
    attempt has none, None where GitHub's list of the jobs of exactly this attempt does not say it. Only a list that
    names other jobs proves that this one is missing: an attempt that ended normally has some, so an empty list is no
    answer, but where the run ended in a way that may leave it without any (`IDLE`)."""
    try:
        listed = await read.items(
            f"/repos/{repo}/actions/runs/{run['id']}/attempts/{run['attempt']}/jobs", key="jobs", params={}
        )
    except GitHubAppError as error:
        if is_holding(error):
            raise
        return None
    if not all(isinstance(job, Mapping) and job.get("run_attempt") == run["attempt"] for job in listed):
        return None
    named = [job.get("id") for job in listed if job.get("name") == JOB]
    if not named:
        return 0 if listed or run["conclusion"] in IDLE else None
    return checks.github_id(named[0]) if len(named) == 1 else None


async def _unlisted(at: Head, suites: Collection[int | None]) -> bool:
    """Whether a check suite of `suites`, which holds a job of the name but none of the workflow runs read, may be a run
    of the light workflow for the pull request: that one was not judged. Only the run GitHub names for a suite proves
    that it is none: one of another workflow, or one for other pull requests alone (`hubfacts.workflow_runs`). An empty
    answer proves nothing, since the list may be behind (module docstring)."""
    if len(suites) > coordinator_checks.READS:
        return True
    for suite in suites:
        if not suite:  # none, or one out of form (`hubfacts.ODD_SUITE`): GitHub has no run of it to name
            return True
        query = {"head_sha": at.sha, "check_suite_id": suite}
        try:
            listed = await at.read.items(f"/repos/{at.repo}/actions/runs", key="workflow_runs", params=query)
        except GitHubAppError as error:
            if is_holding(error):
                raise
            return True
        if not listed:
            return True
        for run in listed:
            links = run.get("pull_requests") if isinstance(run, Mapping) else None
            others = isinstance(links, list) and links and all(
                isinstance(link, Mapping) and link.get("number") != at.number for link in links
            )  # fmt: skip
            if not isinstance(run, Mapping) or (run.get("path") == WORKFLOW and not others):
                return True
    return False


class Ran(NamedTuple):
    """What ran at the head: the ended `attempts` of the light workflow's runs, the last started first (none: the lists
    do not say what ran last), and the suites whose latest attempt ended without the job (`idle`)."""

    attempts: list[Attempt]
    idle: frozenset[int]


NOTHING: Final = Ran([], frozenset())


async def _ran(
    at: Head,
    jobs: Sequence[Mapping[str, Any]],
    light: Sequence[Mapping[str, Any]],
    foreign: Collection[int | None],
) -> Ran:
    """The attempts of the runs `light`, believed only where they are proven to be all of them (module docstring): the
    list holds every one of `jobs`, which an earlier list named, no unread run of the light workflow (`foreign`: the
    suites known to be none), and as the last job of each run the one of its latest attempt. An attempt lacks no job
    where its run ended in a way that needs none (`IDLE`) or GitHub's list of its jobs names others only,
    whatever its conclusion. A run whose latest attempt had none (`Ran.idle`) still says what it judged before, but
    proves no verdict."""
    listed = await _attempts(at.read, at.repo, at.sha)
    suites = {run["suite"] for run in light}
    found = [one for one in listed if one.suite in suites]
    if not {(run["suite"], run["id"]) for run in jobs} <= {(one.suite, one.ident) for one in found}:
        return NOTHING
    if await _unlisted(at, {one.suite for one in listed if not one.foreign} - suites - set(foreign)):
        return NOTHING
    idle = set()
    for run in light:
        own = [one for one in found if one.suite == run["suite"]]
        if run["attempt"] == 1:
            if len(own) > 1:
                return NOTHING
            if own or run["conclusion"] in IDLE:
                continue
        ident = await _job_of(at.read, at.repo, run)
        if ident == 0:
            idle.add(run["suite"])
        elif not own or own[0].ident != ident:
            return NOTHING
    return Ran(found, frozenset(idle))


async def _word(read: Any, repo: str, jobs: Sequence[Attempt]) -> tuple[str | None, int]:
    """What `jobs`, passed jobs of one workflow run with the same start and the latest first, say of the rows, and how
    many of them were read: the latest speaks, and an earlier one only where every later one names no verdict, as a copy
    does (module docstring). None without a verdict, or where the annotations of one do not read."""
    for count, one in enumerate(jobs[: coordinator_checks.READS], start=1):
        notes = await coordinator_checks.annotations_of(read, repo, one.ident)
        said = _said(notes)
        if said is not None or not isinstance(notes, list):
            return said, count
    return None, min(len(jobs), coordinator_checks.READS)


async def _original(read: Any, repo: str, attempts: Sequence[Attempt], copy: Attempt) -> str | None:
    """What the job that `copy` was made of says of the rows (module docstring): of the same workflow run, with an
    earlier ID, the same start and a success. `copy` is the job of that run's latest attempt (`_ran`). None without one,
    or where its annotations do not read."""
    earlier = [
        one
        for one in attempts
        if one.suite == copy.suite and one.ident < copy.ident and one.started == copy.started and one.passed
    ]
    return (await _word(read, repo, earlier))[0]


async def _disputed(read: Any, repo: str, attempts: Sequence[Attempt], last: Attempt) -> bool:
    """Whether another workflow run may have judged the rows after the green `last` and does not say that they are
    complete: one whose job started no earlier than `last`, or than a passed attempt before it in the same run, since
    `last` may be a copy of that one. GitHub does not document that a copy keeps the start; where it did not, an old
    verdict would look like the last one. Passed jobs of one run with the same start speak together (`_word`): a later
    one may be a copy without annotations, but where it names a verdict that one is newer than the original's. At most
    `coordinator.checks.READS` jobs are read; more are no proof."""
    since = min(
        [last.started]
        + [one.started for one in attempts if one.suite == last.suite and one.ident < last.ident and one.passed]
    )
    others: dict[tuple[int, str, int], list[Attempt]] = {}
    for one in attempts:  # the latest first, so each group begins with its latest job
        if one.suite != last.suite and one.started >= since:
            others.setdefault((one.suite, one.started, 0 if one.passed else one.ident), []).append(one)
    left = coordinator_checks.READS
    if len(others) > left:
        return True
    for jobs in others.values():
        said, count = await _word(read, repo, jobs[:left])
        left -= count
        if said != "success":
            return True
    return False


async def _judged(
    at: Head,
    jobs: Sequence[Mapping[str, Any]],
    light: Sequence[Mapping[str, Any]],
    foreign: Collection[int | None],
) -> str | None:
    """The verdict of the last job of the ended runs `light` of the head (module docstring); `jobs` the latest one of
    each run as the list of the head's check runs named them, `foreign` as `_ran` takes it."""
    ran, read, repo = NOTHING, at.read, at.repo
    if len(jobs) == 1 and len(light) == 1 and light[0]["attempt"] == 1:
        ident, passed = int(jobs[0]["id"]), jobs[0]["conclusion"] == "success"
    else:  # a copy has the highest ID and did not run last, and a run without its job came after the list
        ran = await _ran(at, jobs, light, foreign)
        if not ran.attempts or ran.attempts[0].suite in ran.idle:
            return UNJUDGED
        ident, passed = ran.attempts[0].ident, ran.attempts[0].passed
    found = await coordinator_checks.annotations_of(read, repo, ident)
    said = _said(found)
    # a job that failed before the check says nothing about the rows; one that passed always names them, but where the
    # branch is older than the check or the job is a copy, which a first attempt never is
    if said is None and isinstance(found, list) and passed:
        if await _older(read, repo, at.sha):
            return None
        said = await _original(read, repo, ran.attempts, ran.attempts[0]) if ran.attempts else None
    if said == "success" and ran.attempts and await _disputed(read, repo, ran.attempts, ran.attempts[0]):
        return UNJUDGED
    return said or UNJUDGED


async def state(
    read: Any,
    repo: str,
    pull: Mapping[str, Any],
    head: str,
    *,
    asked: bool,
    head_runs: Sequence[Mapping[str, Any]] | None,
    runs: Sequence[Mapping[str, Any]] | None,
) -> str | None:
    """The verdict on the rows of `head` (module docstring), from its check runs `head_runs` and then its own workflow
    `runs`, never those of a merge commit, each None when it did not read; `asked` whether the organization's setting
    asks the repository for it (`mergerules.verified_rows`)."""
    if not owes(repo, pull, asked=asked):
        return None
    if head_runs is None or runs is None:
        return UNJUDGED
    light = [run for run in runs if run["path"] == WORKFLOW]
    if not light and not _own(repo, pull["head"]):
        return None
    if not light or any(
        run["status"] != "completed" or any(type(run[key]) is not int for key in ("suite", "id", "attempt"))
        for run in light
    ):
        return UNJUDGED
    at, suites = Head(read, repo, pull.get("number"), head), {run["suite"] for run in light}
    named = [run for run in head_runs if run["name"] == JOB and not run.get(checks.FOREIGN)]
    other = {run["suite"] for run in runs if run["suite"] is not None} - suites
    unknown = {run.get("suite") for run in named} - suites - other
    jobs = [run for run in named if run.get("suite") in suites and isinstance(run.get("id"), int)]
    if any(run["status"] != "completed" for run in jobs) or await _unlisted(at, unknown):
        return UNJUDGED
    return await _judged(at, jobs, light, other | unknown)
