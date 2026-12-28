"""The verdict on the rows of the heavy runs a pull request touches, read from the run that judged them (ADR-3478).

The light workflow of `WORKFLOWS` judges the rows (`scripts/list_checks.py --rows`), shows the result as the commit
status `checks.HEAVY_ROWS` and names the same result in an annotation of that title on its own job. The hub decides by
the annotation alone. A commit status says neither which run posted it nor from which commit: whoever may write
statuses could post one, and a run of an older commit could answer for this one. A check run belongs to exactly one
commit and one workflow run, GitHub gives an annotation only to the run it names, and both are read for the head the
facts are built for. So the result counts only from a job of the light workflow of exactly this head.

A re-run of only the failed jobs lists a job that passed before as a copy: a new check run with a higher ID, in the
check suite of the same workflow run, with the start time of the original and, by public reports, without its
annotations. So where the newest job passed and names no verdict, the hub reads it from that very job in the earlier
attempts of the same run (`_original`), never from another run, another head or a job that ran anew.

`state` answers in one of these words:

- `success`: the newest such job ended, and every annotation of the title - its own or its original's - is a notice;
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

from collections.abc import Mapping, Sequence
from typing import Any, Final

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


async def _original(read: Any, repo: str, head: str, job: str, newest: Mapping[str, Any]) -> str | None:
    """What the job that `newest` copies says of the rows (module docstring): of the same name and check suite, so of
    the same workflow run, with an earlier ID, the same start and a success. None without one, or where GitHub does not
    tell. The query names the status, so GitHub answers it and never the mirror of a draft, which holds no start
    times."""
    query = {"check_name": job, "filter": "all", "status": "completed"}
    try:
        listed = await read.items(f"/repos/{repo}/commits/{head}/check-runs", key="check_runs", params=query)
    except GitHubAppError as error:
        if is_holding(error):
            raise
        return None
    found = {
        run["id"]: run
        for run in listed
        if isinstance(run, dict) and isinstance(run.get("id"), int) and run.get("name") == job
    }
    started = found.get(newest["id"], {}).get("started_at")
    if not isinstance(started, str):
        return None
    earlier = [
        ident
        for ident, run in found.items()
        if ident < newest["id"]
        and run.get("started_at") == started
        and run.get("conclusion") == "success"
        and (run.get("check_suite") or {}).get("id") == newest["suite"]
    ]
    for ident in sorted(earlier, reverse=True)[: coordinator_checks.READS]:
        notes = await coordinator_checks.annotations_of(read, repo, ident)
        said = _said(notes)
        if said is not None or not isinstance(notes, list):
            return said
    return None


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
    newest = max(jobs, key=lambda run: int(run["id"]), default=None)
    if newest is None or newest["status"] != "completed":
        return UNJUDGED
    found = await coordinator_checks.annotations_of(read, repo, newest["id"])
    said = _said(found)
    # a job that failed before the check says nothing about the rows; one that passed always names them, but where the
    # branch is older than the check or the job is a copy
    if said is None and isinstance(found, list) and newest["conclusion"] == "success":
        if await _older(read, repo, path, head):
            return None
        said = await _original(read, repo, head, job, newest)
    return said or UNJUDGED
