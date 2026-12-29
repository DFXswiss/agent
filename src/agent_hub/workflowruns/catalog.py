"""The workflows the hub starts and re-runs for a user (`agent_hub.workflowruns`): a reviewed list per core repository,
changed only by a pull request, and the hard deny, an assertion of its own that no entry lifts.

- `HEAVY`: the suites that start only by hand. DFXswiss/agent: those of `tests/platform/heavy-suites.json`, on develop,
  staging and main, and `heavy-results.yml`, which runs every suite one after the other on one runner and proposes the
  result rows a release reads; it always tests a commit of develop, so it starts there alone. No heavy suite starts on
  the branch of a pull request: what a pull request touches runs in a test VM (CONTRIBUTING.md, "Tests and measurements
  of a pull request").
- `ARTEFACT`: the workflows a session may start for its own pull request (`contracts/workflow-dispatch.json`,
  `$defs/allowed` without `$defs/light`), on the branch of an open pull request whose head has a clean Review 1.
- `LIGHT`: the light checks (`agent_hub.coordinator.light.LIGHT`), on the same branches under the same condition. A run
  of them that a push to develop, staging or main started may be re-run, not started.

A re-run follows the same list, because the deny reads a file name only: `agent-core-dev.yaml` deploys and carries none
of its words, so a run of a workflow that is no entry is never re-run. A re-run keeps the inputs of its run, which the
hub's copy of the runs does not hold: a run a person or a session dispatched is run again only where the workflow takes
none (`plain`), a run the hub started or a push made everywhere. The inputs of a start are the hub's (`inputs`),
never the caller's: `platform-runner.yml` takes an input that changes what it does, and `platform-hub-volume.yml` takes
the name of its own branch, which is all it measures (ADR-3794).
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from types import MappingProxyType

START, RERUN = "start", "rerun"
HEAVY, ARTEFACT, LIGHT = "heavy", "artefact", "light"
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


def _suite(file: str, inputs: Mapping[str, str] | None = None, *, plain: bool = False) -> Workflow:
    return Workflow(file, HEAVY, LEADS, LEADS, inputs or {}, plain)


def _light(file: str, inputs: Mapping[str, str] | None = None) -> Workflow:
    return Workflow(file, LIGHT, (PULL,), (*LEADS, PULL), {"head": "{head}", "pr": "{number}", **(inputs or {})})


WORKFLOWS: Mapping[str, tuple[Workflow, ...]] = MappingProxyType(
    {
        "dfxswiss/agent": (
            _suite("test.yml", plain=True),
            _suite("platform-runner.yml"),
            _suite("platform-guest-linux.yml", plain=True),
            _suite("platform-hub-volume.yml", {"ref": "{branch}"}),
            _suite("platform-web.yml", plain=True),
            _suite("platform-web-e2e.yml", plain=True),
            Workflow("heavy-results.yml", HEAVY, ("develop",), ("develop",)),
            _light("platform-pr-check.yml"),
            _light("platform-static.yml"),
        ),
        "dfxswiss/app": (
            Workflow("visual-update.yml", ARTEFACT, (PULL,), (PULL,)),
            _light("pr.yml", {"base": "{base}"}),
        ),
        "realunitch/app": (Workflow("golden-regenerate.yaml", ARTEFACT, (PULL,), (PULL,)),),
    }
)
"""The reviewed list per repository (lower case)."""
BY_HAND: Mapping[str, tuple[str, ...]] = MappingProxyType({"dfxswiss/agent": ("due-tests.yml",)})
"""The heavy workflows only a person starts, on GitHub: no entry, but an unfinished run of one holds the slot of its
branch as well (`slots.take`)."""


def denied(name: str) -> bool:
    """Whether the hard deny (`DENY`) holds the workflow file `name`, whatever the list says; a session's re-run asks it
    of the branch too (`agent_hub.operations.rerun`)."""
    return DENY.search(name) is not None


def of_repo(repo: str, listed: Mapping[str, tuple[Workflow, ...]] = WORKFLOWS) -> tuple[Workflow, ...]:
    """The permitted workflows of `repo` (its name in any case): the entries the hard deny does not hold."""
    return tuple(entry for entry in listed.get(repo.lower(), ()) if not denied(entry.file))


def find(repo: str, file: str | None, listed: Mapping[str, tuple[Workflow, ...]] = WORKFLOWS) -> Workflow | None:
    """The permitted workflow `file` of `repo`, None for any other."""
    return next((entry for entry in of_repo(repo, listed) if entry.file == file), None)


def place_of(branch: str) -> str:
    """The target of an entry a branch is: its own name for `LEADS`, else `PULL`."""
    return branch if branch in LEADS else PULL
