"""Tests and A38 of a public repository run on GitHub Actions, never in a work VM (ADR-552).

The tests and checks of a pull request in a public repository run on GitHub-hosted runners; a work VM of the platform
would only repeat them at the platform's cost. Two places start a work VM for them, and both ask `refusal` first:

- the operation `test.run` (its pre-check, `op_prechecks.py`): refused `repo_not_allowed` with `MESSAGE`;
- `workvm_exec` of the A38 local CI report (`agent a38 run`, also `python -m agent_cli.a38 run`): refused
  `params_invalid` with the same message (`WorkVms.call`). Every other command of the work VM stays allowed.

Which repositories a command concerns (`concerned`): every `repos/<owner>/<name>` and `bundles/<owner>/<name>` of the
workspace that the command or its working directory names (not inside a URL), and the `--repository <owner>/<name>`
of an A38 run, which alone decides for that run. Whether a repository is public the platform knows from GitHub's
answer to the pre-check of its `github.checkout`, `github.bundle` or `github.merge_base` in this task (`visibility`:
the data `public` of the newest such operation that succeeded; a repository the task never fetched through the
platform, or fetched before this rule, counts as not public).

A run is refused (`refusal`) when it concerns a public repository and no private one, or when it concerns none while
every repository the task fetched is public (the run then can only be for them, for example in a clone of a bundle
outside `/workspace`). A38 with `--public` is refused as well: that flag reports a public repository. Private
repositories are never refused - also a private repository's run that installs a public one: their tests stay in the
work VMs, because GitHub-hosted runners cost minutes there.

`workvm_exec` of anything else stays allowed, also for a public repository: building, trying things out and
debugging a single test. A command cannot be told apart reliably from a full test suite (`pytest tests/x.py` is both),
so a full suite of a public repository in `workvm_exec` is left to the session rules, which forbid it (ADR-552).
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

MESSAGE = (
    "{repo} is public: its tests and checks run on GitHub Actions, never in a work VM of the platform. Push the head,"
    " wait for the checks of the pull request with github.get_checks and name that result as evidence (a review"
    " verdict takes the check run's URL); A38 needs no local CI report for a public repository."
)
"""The sentence of every refusal (printable ASCII, at most 1024 characters with any repository name)."""
MESSAGE_LIMIT = 1024
"""The longest message of an operation error or a tool error."""
EVERY_FETCHED = "Every repository of this task"
"""The `{repo}` of `MESSAGE` when the run names no repository and every one the task fetched is public."""
A38_PUBLIC = "The repository of this A38 run (--public)"
"""The `{repo}` of `MESSAGE` for an A38 run with `--public` that names no repository the task fetched."""

FETCH_TYPES = ("github.checkout", "github.bundle", "github.merge_base")
"""The operations that fill `repos/` or `bundles/` of the workspace; their pre-checks note `public`."""
_NAME = r"[A-Za-z0-9_.-]{1,100}"
_PATH_RE = re.compile(rf"(?<![A-Za-z0-9_.-])(?:repos|bundles)/({_NAME})/({_NAME})")
_REPOSITORY_RE = re.compile(rf"--repository(?:=|\s+)['\"]?({_NAME})/({_NAME})")
_A38_RE = re.compile(
    r"(?:^|[;&|(\n`'\"])\s*(?:sudo\s+(?:-\S+\s+)*)?(?:env\s+(?:\S+=\S*\s+)*)?(?:\S*/)?"
    r"(?:agent\s+a38|python3?(?:\.\d+)?\s+(?:-\S+\s+)*?(?:-m\s+agent_cli\.a38|\S*a38\.py))\s+run(?![\w-])"
)
"""`agent a38 run` (any path of `agent`) or `python -m agent_cli.a38 run` / `python .../a38.py run` at the position of
a command: at the start, after `;`, `&`, `|`, `(`, a newline, a backquote or the quote of `bash -c "..."`, behind an
optional `sudo` or `env`. The words inside an argument (`grep 'a38 run' docs`) are no command."""
_PUBLIC_FLAG_RE = re.compile(r"(?<![A-Za-z0-9_-])--public(?![A-Za-z0-9_-])")


def concerned(command: str, cwd: str) -> frozenset[str]:
    """The repositories (`owner/name`, lower case) that the command and its working directory name; a URL
    (`https://api.github.com/repos/o/n`) names none."""
    words = [word for word in f"{cwd}\n{command}".split() if "://" not in word]
    found = {f"{owner}/{name}".lower() for owner, name in _PATH_RE.findall(" ".join(words))}
    found.update(f"{owner}/{name}".lower() for owner, name in _REPOSITORY_RE.findall(command))
    return frozenset(name.removesuffix(".git") for name in found)


def a38_target(command: str) -> str | None:
    """The `--repository` of an A38 run (`owner/name`, lower case), or None."""
    found = _REPOSITORY_RE.search(command)
    return None if found is None else f"{found.group(1)}/{found.group(2)}".lower().removesuffix(".git")


def is_a38_run(command: str) -> bool:
    """Whether the command runs the A38 local CI report (`_A38_RE`)."""
    return _A38_RE.search(command) is not None


async def visibility(conn: Any, task_id: str) -> dict[str, bool]:
    """Whether each repository the task fetched through the platform is public (module docstring)."""
    cursor = await conn.execute(
        "SELECT lower(params->>'repo'), checked->'data'->'public' FROM runner.operation"
        " WHERE task_id = %s AND type = ANY(%s) AND state = 'succeeded' ORDER BY created_at, id",
        (task_id, list(FETCH_TYPES)),
    )
    found: dict[str, bool] = {}
    for repo, public in await cursor.fetchall():
        if isinstance(repo, str):
            found[repo] = public is True  # the newest fetch wins
    return found


def decide(command: str, cwd: str, known: Mapping[str, bool], *, a38: bool = False) -> str | None:
    """The refusal message of the run, or None when it may run (module docstring)."""
    target = a38_target(command) if a38 else None
    named = concerned(command, cwd) if target is None else frozenset({target})
    if any(known.get(repo) is False for repo in named):
        return None  # a private repository's run (that may install a public one): its tests stay in the work VM
    public = sorted(repo for repo in named if known.get(repo) is True)
    if public:
        return MESSAGE.format(repo=", ".join(public))[:MESSAGE_LIMIT]
    if a38 and _PUBLIC_FLAG_RE.search(command) is not None:
        return MESSAGE.format(repo=A38_PUBLIC)
    if not named and known and all(known.values()):
        return MESSAGE.format(repo=EVERY_FETCHED)
    return None


async def refusal(conn: Any, task_id: str, command: str, cwd: str, *, a38: bool = False) -> str | None:
    """`decide` with the visibility of the task's repositories."""
    return decide(command, cwd, await visibility(conn, task_id), a38=a38)
