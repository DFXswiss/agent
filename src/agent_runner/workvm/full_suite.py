"""The full test suite of a pull request runs only after its defect-free Review 1 (ADR-655, `docs/a38.md`).

The owner decided on 2026-12-04 that the full suite of a pull request runs only once the Review 1 comment of the same
head is posted and reports no defect; a new head needs a new Review 1 comment before its next full run. Targeted tests
of the changed files stay allowed. Three places of the platform start a full suite, and each asks this module first:

- the operation `test.run` (its pre-check, `op_prechecks.py`) and `workvm_exec` (`WorkVms.call`): a command that runs
  a full suite (`is_full_suite`) is refused `params_invalid` with `HELD` (`refusal`) until the Review 1 comment of the
  head exists;
- the CI controller (`agent_runner.ci.controller`) keeps the checks of a pull request head queued, with the status
  "waiting for Review 1", until the runner's `review` answers that the comment exists (`ci.area.Area.review`) - except
  the release pull request of a repository's release rule (spec 16 section 18.2, since 2026-12-06), which is not held.

**Full suite** (`is_full_suite`): a command of the shell line runs `agent a38 run` (the local CI report) or
`agent a38 job` (one job of the A38 manifest), in every form `a38_command.is_a38_run` recognises (`python -m
agent_cli.a38 ...`, wrappers, `bash -c`, `eval`, command substitutions). Those are the commands that produce or
reproduce the A38 evidence, and they are recognised by what they run, not by a file name. A CI script under any name
(`scripts/ci.sh`, `ci/stage2.sh`, a copy of it) cannot be told apart from a targeted run in general (`pytest
tests/x.py` is both, and a script can be renamed), so the platform does not guess there: such a run produces no
evidence, because the A38 guard refuses a local CI report whose run started before the Review 1 comment of that head
(`agent_cli.a38_guard`), and the session rules forbid it. Every other command is a targeted run and stays allowed.

**Head** (`bundle_heads`): the run measures the head the task fetched with `github.bundle` (`docs/a38.md`, "Author
procedure": the A38 run of a platform session runs in a clone of that bundle). The repository is the `--repository`
of the run, else the repositories the command or its working directory names (`a38_command.concerned`) that the task
fetched as a bundle, else the repository of the task's newest bundle. The head of a repository is the `head_sha` of
the task's newest succeeded `github.bundle` of it. A run for which no head is known is refused with `NO_HEAD`: the
platform never lets a full suite through on data it cannot read.

**Review 1** (`reviewed`): a succeeded `github.comment` whose result says the guard's check counted a first run
(`a38.run` `first`) while that head was the pull request's head (`a38.head`), and whose machine block names exactly
that head (`declared_head`: the check also accepts a first run on an ancestor when only markdown changed after it,
which is no Review 1 of the new head), in any task of this runner. `github.comment` runs that check for
`a38_review` true and for every body with the review marker, so both count. A first run counts only with `defects` 0
(`docs/a38.md`, "Review completion"), so the comment is the defect-free Review 1. A Review 1 comment posted outside
the platform is unknown here; the message says to post it through `github.comment`.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from agent_cli.a38_review import ReviewError, parse_review_block
from agent_runner.workvm import a38_command

FULL_SUITE = frozenset({"run", "job"})
"""The A38 subcommands that run manifest jobs: the local CI report and a single job."""
HELD = (
    "The full test suite of {repo} at {head} is held: it runs only after the defect-free Review 1 comment of this head"
    " (docs/a38.md). Post Review 1 for this head with github.comment and a38_review true first, then start the full"
    " suite again. Targeted tests of the changed files, named by file, stay allowed."
)
"""The sentence of a refusal for a known head (printable ASCII, within `MESSAGE_LIMIT` with any repository name)."""
NO_HEAD = (
    "This full test suite names no pull request head the platform knows: fetch the head with github.bundle"
    " (docs/a38.md), post the defect-free Review 1 comment of that head with github.comment and a38_review true, then"
    " start the full suite. Targeted tests of the changed files, named by file, stay allowed."
)
"""The sentence of a refusal when the task fetched no bundle of the run's repository."""
MESSAGE_LIMIT = 1024
"""The longest message of an operation error or a tool error."""
SHORT_HEAD = 12


def is_full_suite(command: str) -> bool:
    """Whether the shell line runs a full suite (module docstring)."""
    return a38_command.is_a38_run(command, subcommands=FULL_SUITE)


async def bundle_heads(conn: Any, task_id: str) -> dict[str, str]:
    """The head of each repository the task fetched with `github.bundle`, newest bundle first (`repo` lower case)."""
    cursor = await conn.execute(
        "SELECT lower(params->>'repo'), result->>'head_sha' FROM runner.operation"
        " WHERE task_id = %s AND type = 'github.bundle' AND state = 'succeeded'"
        " AND jsonb_typeof(params->'repo') = 'string' AND jsonb_typeof(result->'head_sha') = 'string'"
        " ORDER BY updated_at DESC, id DESC",
        (task_id,),
    )
    found: dict[str, str] = {}
    for repo, head in await cursor.fetchall():
        found.setdefault(str(repo).removesuffix(".git"), str(head))  # the newest bundle of a repository wins
    return found


async def reviewed(conn: Any, repo: str, head: str) -> bool:
    """Whether the defect-free Review 1 comment of `head` in `repo` was posted through the platform (module
    docstring): the guard's check counted a first run while `head` was the pull request's head (`a38.head`), and the
    comment's machine block names exactly `head` (not an ancestor the check still accepts after markdown changes)."""
    cursor = await conn.execute(
        "SELECT params->>'body' FROM runner.operation WHERE type = 'github.comment' AND state = 'succeeded'"
        " AND jsonb_typeof(params->'repo') = 'string' AND lower(params->>'repo') = lower(%s)"
        " AND result->'a38'->>'run' = 'first' AND result->'a38'->>'head' = %s",
        (repo, head),
    )
    return any(declared_head(body) == head for (body,) in await cursor.fetchall())


def declared_head(body: object) -> str | None:
    """The head the machine block of a review comment names, or None."""
    if not isinstance(body, str):
        return None
    try:
        payload = parse_review_block(body)
    except ReviewError:
        return None
    head = payload.get("head")
    return head if isinstance(head, str) else None


def targets(command: str, cwd: str, heads: Mapping[str, str]) -> list[str]:
    """The repositories whose head the run measures (module docstring), in a stable order; empty when unknown."""
    named = a38_command.a38_target(command)
    if named is not None:
        return [named]
    concerned = sorted(repo for repo in a38_command.concerned(command, cwd) if repo in heads)
    if concerned:
        return concerned
    return list(heads)[:1]


def held(repo: str, head: str) -> str:
    return HELD.format(repo=repo, head=head[:SHORT_HEAD])[:MESSAGE_LIMIT]


async def refusal(conn: Any, task_id: str, command: str, cwd: str) -> str | None:
    """The refusal message of a full suite before its Review 1, or None when it may run (module docstring)."""
    if not is_full_suite(command):
        return None
    heads = await bundle_heads(conn, task_id)
    repos: Sequence[str] = targets(command, cwd, heads)
    if not repos or any(repo not in heads for repo in repos):
        return NO_HEAD
    for repo in repos:
        if not await reviewed(conn, repo, heads[repo]):
            return held(repo, heads[repo])
    return None
