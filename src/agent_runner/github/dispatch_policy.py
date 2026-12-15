"""Which workflows a session may start with `github.workflow_dispatch` (ADR-1259; 03-api.md section 9).

The rules here need no GitHub and run with the formal checks of the operation (`checks.BETWEEN`, step 1), before the
pre-check reads anything:

1. `workflow` is a file name below `.github/workflows/` (`WORKFLOW_RE`: no path, `.yml` or `.yaml`) and `inputs` at
   most `MAX_INPUTS` names of `INPUT_NAME_RE` with texts of at most `MAX_INPUT_LENGTH` characters (the parameter rules
   of `checks.TYPES`, `params_invalid`);
2. `ref` names a branch, never a release branch (`RELEASE_BRANCHES`, in any case), a full ref name (`refs/...` after
   `refs/heads/` was removed: a tag) or a commit SHA (`SHA_LIKE_RE`): `rights_denied` (`RELEASE_REF`, `NOT_BRANCH`).
   Whether the branch is the head branch of an open pull request of the task is the pre-check's (`dispatch.check`);
3. the hard deny (`DENIED_WORDS`): a workflow whose file name holds one of these words, in any case, is never started,
   whatever the allowlist says (`rights_denied`, `DENIED`);
4. the allowlist (`ALLOWED`): the repository (in any case) and the workflow's file name (exactly) must be listed
   (`rights_denied`, `NOT_LISTED`).

`ALLOWED` is reviewed configuration of the platform: an entry is added with a pull request that changes this mapping
(and its test), never at run time; the operator runbook `docs/platform/runbooks/operator-github.md` says how. There is
no other source of entries.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from types import MappingProxyType
from typing import Any

from agent_runner.operations import rules
from agent_runner.operations.extensions import CheckFailed

ALLOWED: Mapping[str, frozenset[str]] = MappingProxyType(
    {
        # the visual baselines of the web app's tests (task 01a276e6, DFXswiss/app#2023)
        "dfxswiss/app": frozenset({"visual-update.yml"}),
        # the Flutter goldens of the app
        "realunitch/app": frozenset({"golden-regenerate.yaml"}),
    }
)
"""The workflows a session may start, per repository (owner/name in lower case -> file names below
`.github/workflows/`)."""
DENIED_WORDS = ("deploy", "release", "prd", "prod", "production", "publish")
"""Words no dispatchable workflow's file name holds, in any case; no allowlist entry lifts this."""
RELEASE_BRANCHES = frozenset({"develop", "staging", "main", "master"})
"""Branches no dispatch names, in any case: a dispatch runs only on the head branch of a pull request."""
WORKFLOW_RE = re.compile(r"[A-Za-z0-9_][A-Za-z0-9._-]{0,94}\.ya?ml")
"""A workflow's file name below `.github/workflows/` (`contracts/ops/objects.json#/$defs/workflow_file`)."""
INPUT_NAME_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_-]{0,63}")
MAX_INPUTS = 10
MAX_INPUT_LENGTH = 1000
SHA_LIKE_RE = re.compile(r"[0-9A-Fa-f]{7,64}")
"""A ref that reads as a commit SHA (abbreviated or full) is refused, even where a branch of that name exists."""
FULL_REF = "refs/"

RELEASE_REF = (
    "github.workflow_dispatch never runs a workflow on develop, staging, main or master: name the head branch of a pull"
    " request of this task."
)
NOT_BRANCH = (
    "github.workflow_dispatch runs a workflow only on a branch: a tag, a full ref name or a commit SHA is refused; name"
    " the head branch of a pull request of this task."
)
DENIED = (
    "github.workflow_dispatch never starts a workflow whose file name holds deploy, release, prd, prod, production or"
    " publish."
)
NOT_LISTED = (
    "The workflow is not on the platform's list of workflows a session may start for this repository; a person adds an"
    " entry with a reviewed change of the platform (ADR-1259)."
)


def inputs_valid(value: object) -> bool:
    """`inputs`: at most `MAX_INPUTS` names of `INPUT_NAME_RE`, each with a text of at most `MAX_INPUT_LENGTH`."""
    return (
        isinstance(value, dict)
        and len(value) <= MAX_INPUTS
        and all(
            isinstance(name, str)
            and INPUT_NAME_RE.fullmatch(name) is not None
            and isinstance(text, str)
            and len(text) <= MAX_INPUT_LENGTH
            for name, text in value.items()
        )
    )


def workflow_valid(value: object) -> bool:
    return isinstance(value, str) and WORKFLOW_RE.fullmatch(value) is not None


def denied(workflow: str) -> bool:
    """Whether the hard deny holds for the workflow's file name (`DENIED_WORDS`)."""
    folded = workflow.casefold()
    return any(word in folded for word in DENIED_WORDS)


def listed(repo: str, workflow: str) -> bool:
    return workflow in ALLOWED.get(repo.lower(), frozenset())


def check(params: Mapping[str, Any]) -> None:
    """Steps 2 to 4 of the module docstring on parameters that passed the parameter rules (`CheckFailed`)."""
    ref = rules.branch_name(str(params["ref"]))
    if ref.casefold() in RELEASE_BRANCHES:
        raise CheckFailed("rights_denied", message=RELEASE_REF)
    if ref.startswith(FULL_REF) or SHA_LIKE_RE.fullmatch(ref) is not None:
        raise CheckFailed("rights_denied", message=NOT_BRANCH)
    workflow = str(params["workflow"])
    if denied(workflow):
        raise CheckFailed("rights_denied", message=DENIED)
    if not listed(str(params["repo"]), workflow):
        raise CheckFailed("rights_denied", message=NOT_LISTED)
