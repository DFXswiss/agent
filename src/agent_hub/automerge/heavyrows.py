"""The verdict on the rows of the heavy runs a pull request touches, read from the run that judged them (ADR-3478).

The light workflow of `WORKFLOWS` judges the rows (`scripts/list_checks.py --rows`), shows the result as the commit
status `checks.HEAVY_ROWS` and names the same result in an annotation of that title on its own job. The hub decides by
the annotation alone. A commit status says neither which run posted it nor from which commit: whoever may write
statuses could post one, and a run of an older commit could answer for this one. A check run belongs to exactly one
commit and one workflow run, GitHub gives an annotation only to the run it names, and both are read for the head the
facts are built for. So the result counts only from a job of the light workflow of exactly this head.

A re-run of only the failed jobs lists a job that passed before as a copy: a new check run with a higher ID, in the
check suite of the same workflow run, with the start time of the original and, by public reports, without its
annotations. So where the last job passed and names no verdict, the hub reads it from that very job in the earlier
attempts of the same run (`_original`), never from another run, another head or a job that ran anew.

The last job is the one that started last, not the one with the highest ID: with two workflow runs at one head a copy
of the first has the highest ID, while the second judged the rows later (`_attempts`). Should a copy ever get a start of
its own, its green verdict does not stand against a red one another run gave since its original (`_disputed`).

`state` answers in one of these words:

- `success`: every such job ended, and every annotation of the title of the last one, or of its original, is a
  notice;
- `failure`: one of them is a warning (a row is missing, red or old) or an error (the script could not judge);
- `pending` (`UNJUDGED`): nobody has judged the rows of this head yet, or the hub could not read the result. A missing
  result is no proof that nothing is missing, so it holds Ready and Review 2 like a check that runs;
- None: this head owes no such result. That is another repository, a branch of a fork, where the hub starts no checks, a
  release branch (its release gate reads the rows), and a branch so old that its own workflow does not have the check
  yet. There a commit status of that name still counts as it stands (`rules.checks.rows_of`): `DFXswiss/front-api`
  posts one without an annotation, so the hub cannot tell which run it comes from.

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

WORKFLOWS: Final[Mapping[str, tuple[str, str]]] = {
    "dfxswiss/agent": (".github/workflows/platform-pr-check.yml", "platform tests"),
}
"""The light workflow that judges the rows and the name of its job, by the repository in lower case; a test holds both
to the workflow file."""
UNJUDGED = "pending"


def owes(repo: str, pull: Mapping[str, Any]) -> bool:
    """Whether a head of this pull request owes the verdict (module docstring): the repository has the check, and the
    branch is one of its own but no release branch."""
    head = pull.get("head")
    if repo.lower() not in WORKFLOWS or not isinstance(head, Mapping):
        return False
    source, ref = head.get("repo"), head.get("ref")
    name = source.get("full_name") if isinstance(source, Mapping) else None
    own = isinstance(name, str) and name.lower() == repo.lower()
    return own and isinstance(ref, str) and ref.casefold() not in {branch.casefold() for branch in RELEASE_HEADS}


async def _older(read: Any, repo: str, path: str, head: str) -> bool:
    """The workflow of the head does not have the check yet; False when it does not read."""
    try:
        text = await read.file(repo, path, head)
    except GitHubAppError as error:
        if is_holding(error):
            raise
        return False
    return isinstance(text, str) and checks.HEAVY_ROWS not in text


def _said(found: object) -> str | None:
    """What the annotations of the job say of the rows; None when none has the title of the check."""
    levels = [
        item.get("annotation_level")
        for item in (found if isinstance(found, list) else ())
        if isinstance(item, Mapping) and item.get("title") == checks.HEAVY_ROWS
    ]
    if not levels:
        return None
    return "success" if all(level == "notice" for level in levels) else "failure"


class Attempt(NamedTuple):
    """The job in one attempt of a run of the light workflow at the head."""

    started: str
    ident: int
    suite: int
    passed: bool


async def _attempts(read: Any, repo: str, head: str, job: str, suites: Collection[int]) -> list[Attempt]:
    """The ended attempts of the job in the workflow runs of `suites`, the last started first and the ID as tie-break;
    none where GitHub does not tell them all with their start. The query names the status, so GitHub answers it and
    never the mirror of a draft, which holds no start times."""
    query = {"check_name": job, "filter": "all", "status": "completed"}
    try:
        listed = await read.items(f"/repos/{repo}/commits/{head}/check-runs", key="check_runs", params=query)
    except GitHubAppError as error:
        if is_holding(error):
            raise
        return []
    found = []
    for run in listed:
        suite: Any = (run.get("check_suite") or {}).get("id")
        if run.get("name") != job or suite not in suites:
            continue
        started, ident = run.get("started_at"), run.get("id")
        if not isinstance(started, str) or not isinstance(ident, int):
            return []
        found.append(Attempt(started, ident, suite, run.get("conclusion") == "success"))
    return sorted(found, reverse=True)


async def _original(read: Any, repo: str, attempts: Sequence[Attempt], copy: Attempt) -> str | None:
    """What the job that `copy` was made of says of the rows (module docstring): of the same workflow run, with an
    earlier ID, the same start and a success. None without one, or where its annotations do not read."""
    earlier = [
        one
        for one in attempts
        if one.suite == copy.suite and one.ident < copy.ident and one.started == copy.started and one.passed
    ]
    for one in earlier[: coordinator_checks.READS]:
        notes = await coordinator_checks.annotations_of(read, repo, one.ident)
        said = _said(notes)
        if said is not None or not isinstance(notes, list):
            return said
    return None


async def _disputed(read: Any, repo: str, attempts: Sequence[Attempt], last: Attempt) -> bool:
    """Whether the green `last` may be a copy that got a start of its own, while another workflow run judged the rows
    since its original and did not find them complete. GitHub does not document that a copy keeps the start; where it
    did not, an old verdict would look like the last one. A run started anew has no earlier attempt and is never one."""
    before = [
        one.started
        for one in attempts
        if one.suite == last.suite and one.ident < last.ident and one.started != last.started and one.passed
    ]
    since = [one for one in attempts if before and one.suite != last.suite and one.started >= min(before)]
    if len(since) > coordinator_checks.READS:
        return True
    for one in since:
        notes = await coordinator_checks.annotations_of(read, repo, one.ident)
        if not isinstance(notes, list) or _said(notes) == "failure":
            return True
    return False


async def _judged(
    read: Any, repo: str, head: str, jobs: Sequence[Mapping[str, Any]], suites: Collection[int]
) -> str | None:
    """The verdict of the last of the ended `jobs`, one of each workflow run of the head (module docstring)."""
    path, job = WORKFLOWS[repo.lower()]
    attempts: list[Attempt] = []
    ident, passed = int(jobs[0]["id"]), jobs[0]["conclusion"] == "success"
    if len(jobs) > 1:  # several runs at this head: a copy has the highest ID and did not run last
        attempts = await _attempts(read, repo, head, job, suites)
        if not attempts:
            return UNJUDGED
        ident, passed = attempts[0].ident, attempts[0].passed
    found = await coordinator_checks.annotations_of(read, repo, ident)
    said = _said(found)
    # a job that failed before the check says nothing about the rows; one that passed always names them, but where the
    # branch is older than the check or the job is a copy
    if said is None and isinstance(found, list) and passed:
        if await _older(read, repo, path, head):
            return None
        attempts = attempts or await _attempts(read, repo, head, job, suites)
        copy = next((one for one in attempts if one.ident == ident), None)
        said = None if copy is None else await _original(read, repo, attempts, copy)
    if said == "success" and len(jobs) > 1 and await _disputed(read, repo, attempts, attempts[0]):
        return UNJUDGED
    return said or UNJUDGED


async def state(
    read: Any,
    repo: str,
    pull: Mapping[str, Any],
    head: str,
    *,
    head_runs: Sequence[Mapping[str, Any]] | None,
    runs: Sequence[Mapping[str, Any]] | None,
) -> str | None:
    """The verdict on the rows of `head` (module docstring), from its check runs `head_runs` and its workflow `runs`,
    each None when it did not read."""
    if not owes(repo, pull):
        return None
    if head_runs is None or runs is None:
        return UNJUDGED
    path, job = WORKFLOWS[repo.lower()]
    suites = {run["suite"] for run in runs if run["path"] == path and run["suite"] is not None}
    jobs = [
        run for run in head_runs if run["name"] == job and run.get("suite") in suites and isinstance(run.get("id"), int)
    ]
    if not jobs or any(run["status"] != "completed" for run in jobs):
        return UNJUDGED
    return await _judged(read, repo, head, jobs, suites)
