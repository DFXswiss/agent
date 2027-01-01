"""The workflows the hub starts and re-runs for a user (`agent_hub.workflowruns`): a reviewed list per core repository,
changed only by a pull request, and the hard deny, an assertion of its own that no entry lifts.

- `ARTEFACT`: the workflows a session may start for its own pull request (`contracts/workflow-dispatch.json`,
  `$defs/allowed` without `$defs/light`), on the branch of an open pull request whose head has a clean Review 1. They
  make files on that branch and are no check. `dfxswiss/app` has none: its own script makes its visual baselines
  outside the CI (ADR-1259, amendment of 2026-12-31).
- `LIGHT`: the light checks (`agent_hub.coordinator.light.LIGHT`), on the same branches under the same condition. A run
  of them that a push to develop, staging or main started may be re-run, not started.

No heavy suite is an entry, on any branch, and none may become one: heavy suites never run as a check of the CI, neither
by themselves nor on an order (ADR-4554; `tests/platform/test_workflow_run_catalog.py` fails on one). Their runs happen
in test VMs: the hub's measuring run of `develop` and `scripts/due_tests.py run`. `HEAVY` names the files that ran them
before, per repository: a session re-runs none of their old runs either.

A re-run follows the same list, because the deny reads a file name only: `agent-core-dev.yaml` deploys and carries none
of its words, so a run of a workflow that is no entry is never re-run. A re-run keeps the inputs of its run, which the
hub's copy of the runs does not hold: a run a person or a session dispatched is run again only where the workflow takes
none (`plain`), a run the hub started or a push made everywhere. The inputs of a start are the hub's (`inputs`),
never the caller's.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from types import MappingProxyType

from agent_hub import repo_names

START, RERUN = "start", "rerun"
ARTEFACT, LIGHT = "artefact", "light"
PULL = "pull"
"""The target "head branch of an open pull request", beside the names of `LEADS`."""
LEADS = ("develop", "staging", "main")
"""The branches without a pull request."""
DENY = re.compile(r"deploy|release|prd|prod|production|publish", re.IGNORECASE)
"""The hard deny: a workflow whose file name holds one of these words is never started or re-run, as `$defs/workflow` of
`contracts/workflow-dispatch.json` says for a session (a test keeps both equal)."""


@dataclass(frozen=True)
class Workflow:
    """One entry: the file below `.github/workflows/`, its kind, where it may be started and re-run (`LEADS`, `PULL`)
    and the inputs of a start, each a text with `{branch}`, `{head}`, `{number}` and `{base}` of the target; `plain`: a
    dispatch of it takes no input."""

    file: str
    kind: str
    start: tuple[str, ...]
    rerun: tuple[str, ...]
    inputs: Mapping[str, str] = field(default_factory=dict)
    plain: bool = False

    @property
    def heavy(self) -> bool:
        """Whether a run takes the one slot of its branch: every workflow but a light check."""
        return self.kind != LIGHT

    def allows(self, action: str, place: str) -> bool:
        return place in (self.start if action == START else self.rerun)


def _light(file: str, inputs: Mapping[str, str] | None = None) -> Workflow:
    return Workflow(file, LIGHT, (PULL,), (*LEADS, PULL), {"head": "{head}", "pr": "{number}", **(inputs or {})})


WORKFLOWS: Mapping[str, tuple[Workflow, ...]] = MappingProxyType(
    {
        "dfxswiss/agent": (
            _light("platform-pr-check.yml"),
            _light("platform-static.yml"),
        ),
        "dfxswiss/app": (_light("pr.yml", {"base": "{base}"}),),
        "realunitch/app": (Workflow("golden-regenerate.yaml", ARTEFACT, (PULL,), (PULL,)),),
    }
)
"""The reviewed list per repository (lower case)."""
HEAVY: Mapping[str, frozenset[str]] = MappingProxyType(
    {
        "dfxswiss/agent": frozenset(
            {
                "due-tests.yml",
                "heavy-results.yml",
                "platform-guest-linux.yml",
                "platform-hub-volume.yml",
                "platform-runner.yml",
                "platform-web-e2e.yml",
                "platform-web.yml",
                "test.yml",
            }
        ),
        "dfxswiss/app": frozenset(
            {
                "codeql.yml",
                "full-stack-e2e.yml",
                "handbook-check.yaml",
                "pr-review-bot.yml",
                "visual-update.yml",
                "visual.yml",
            }
        ),
        "dfxswiss/backend": frozenset(
            {
                "api-main.yaml",
                "api-suite.yaml",
                "codeql.yml",
                "handbook-check.yaml",
                "handbook-spar-deploy.yaml",
                "live-e2e.yml",
                "pr-review-bot.yml",
            }
        ),
        "dfxswiss/api": frozenset({"db-routes-pg.yml"}),
        "dfxswiss/wallet-api": frozenset({"wallet-api-heavy.yml"}),
    }
)
"""The workflow files of each repository (lower case) that ran heavy work in the CI. Every repository removed them, and
their old runs stay at GitHub, where a re-run would start the heavy work again: a session's `github.rerun` of one is
refused, on every branch (`agent_hub.operations.rerun`, ADR-3800, amendment of 2026-12-31). The files are named per
repository, because the same name is a light check elsewhere (`test.yml` of `DFXswiss/api`)."""


def denied(name: str) -> bool:
    """Whether the hard deny (`DENY`) holds the workflow file `name`, whatever the list says; a session's re-run asks it
    of the branch too (`agent_hub.operations.rerun`)."""
    return DENY.search(name) is not None


def heavy(repo: str, name: str | None) -> bool:
    """Whether the workflow file `name` of `repo` (its name in any case) ran heavy work in the CI (`HEAVY`)."""
    return name in (repo_names.entry(HEAVY, repo) or frozenset())


def of_repo(repo: str, listed: Mapping[str, tuple[Workflow, ...]] | None = None) -> tuple[Workflow, ...]:
    """The permitted workflows of `repo` (its name in any case) in `listed`, `WORKFLOWS` without one: the entries
    the hard deny does not hold."""
    entries = WORKFLOWS if listed is None else listed
    return tuple(entry for entry in repo_names.entry(entries, repo) or () if not denied(entry.file))


def find(repo: str, file: str | None, listed: Mapping[str, tuple[Workflow, ...]] | None = None) -> Workflow | None:
    """The permitted workflow `file` of `repo`, None for any other."""
    return next((entry for entry in of_repo(repo, listed) if entry.file == file), None)


def place_of(branch: str) -> str:
    """The target of an entry a branch is: its own name for `LEADS`, else `PULL`."""
    return branch if branch in LEADS else PULL
