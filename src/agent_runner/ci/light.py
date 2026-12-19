"""The light checks the CI controller dispatches itself, without the gate workflow (hub-only merge, ADR-902 addendum of
2026-12-18).

A repository whose GitHub Actions gate `ci-after-review-1.yml` is gone names its light workflows in its trusted
default branch's `.github/pr-guard.json`, `lifecycle.light_workflows` (`agent_cli.pr_guard_config`; a list of
`.github/workflows/<file>`). For such a repository the controller does what the gate did (`Controller._light`): after
the defect-free Review 1 comment of the current head that the A38 guard counts (`AppGitHub.first_review`), for an open
pull request of the repository itself into `develop` whose head branch is no long-lived branch and that is no draft or
carries the label `ci`, it reads each listed workflow at the head commit and dispatches it on the head branch only when
its `workflow_dispatch` declares the input `head`, with exactly the inputs it declares among `pr`, `head` and `base`.
Once per pull request and head (`Controller.gated`, kept in the ledger); a workflow that already has a run on the head
created since the head's oldest counted Review 1 comment (`AppGitHub.first_review_at`, `light_started` with
`created=>=`) is not dispatched again; a run created before it, an earlier head's dispatch that landed on this commit
and failed its head check, does not count. Right before each dispatch the controller reads the pull request's head
again (`AppGitHub.head_of`); when it moved, nothing more is started and nothing is marked (`ci.light_moved`). A head
moved after the dispatch is refused by the workflow's own first step. A repository without the key keeps the gate
(`Controller._gate_outcome`).

This module holds the pure parts: which pull request may get them (`refusal`), the inputs a workflow file declares
(`dispatch_inputs`, the same reading as the gate's inline parser of `.github/workflows/ci-after-review-1.yml`), the
inputs a dispatch passes (`inputs_for`) and the file names of the configuration (`workflows_of`).
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

BASE = "develop"
"""The only base whose pull requests get the light checks dispatched (the gate's rule: the cancellers are keyed for it,
so a dispatched run of a pull request into another base would outlive its close)."""
LONG_LIVED = frozenset({"develop", "staging", "main"})
"""Head branches never dispatched, compared without case as GitHub compares concurrency group names."""
INPUTS = ("pr", "head", "base")
"""The inputs a dispatch may pass, each only when the workflow at the head declares it."""
REQUIRED_INPUT = "head"
"""A workflow whose `workflow_dispatch` does not declare it is skipped: its first step could not check the head."""
WORKFLOW_PREFIX = ".github/workflows/"
CONFIG_KEY = "light_workflows"
"""The key of `lifecycle` in the trusted `.github/pr-guard.json`."""


def workflows_of(config: Mapping[str, Any] | None) -> tuple[str, ...] | None:
    """The file names of `lifecycle.light_workflows` of a normalized trusted `.github/pr-guard.json`, in its order;
    None when the repository names none (no file, no `lifecycle`, no key): it keeps the gate."""
    lifecycle = config.get("lifecycle") if isinstance(config, Mapping) else None
    paths = lifecycle.get(CONFIG_KEY) if isinstance(lifecycle, Mapping) else None
    if not isinstance(paths, list) or not paths:
        return None
    names = tuple(path[len(WORKFLOW_PREFIX) :] for path in paths if isinstance(path, str))
    return names if len(names) == len(paths) and all(names) else None


def refusal(*, same_repository: bool, base_ref: str, head_ref: str | None) -> str | None:
    """Why the light checks of a pull request are never dispatched (the gate's rules), None when they may be: a fork's
    head (a dispatch runs only branches of the repository), a base other than `BASE`, a head branch that is unknown or
    long-lived (a back-merge would join that branch's push group and outlive the pull request)."""
    if not same_repository:
        return "fork"
    if base_ref != BASE:
        return "base"
    if head_ref is None or head_ref.lower() in LONG_LIVED:
        return "long_lived"
    return None


def inputs_for(declared: frozenset[str], *, number: int, head: str, base: str) -> dict[str, str]:
    """The inputs of one dispatch: exactly those of `INPUTS` the workflow at the head declares."""
    values = {"pr": str(number), "head": head, "base": base}
    return {name: values[name] for name in INPUTS if name in declared}


def _on_block(text: str) -> list[tuple[int, str]]:
    """The lines of a workflow's top-level `on:` key as (indent, text) without comments; an inline value
    (`on: workflow_dispatch`, `on: [push, workflow_dispatch]`) is one line of indent -1."""
    found: list[tuple[int, str]] = []
    inside = False
    for line in text.splitlines():
        bare = "" if line.lstrip().startswith("#") else line.split(" #", 1)[0].rstrip()
        if not bare.strip():
            continue
        if not line[0].isspace():
            if inside:
                break
            key, _, rest = bare.partition(":")
            if key.strip().strip("'\"") in ("on", "true"):
                inside = True
                if rest.strip():
                    found.append((-1, rest.strip()))
            continue
        if inside:
            found.append((len(line) - len(line.lstrip()), bare.strip()))
    return found


def _children(block: list[tuple[int, str]], index: int) -> list[tuple[int, str]]:
    """The lines nested under the line at `index` of `block`."""
    level = block[index][0]
    nested: list[tuple[int, str]] = []
    for indent, line in block[index + 1 :]:
        if indent <= level:
            break
        nested.append((indent, line))
    return nested


_DISPATCH_KEY = re.compile(r"(-\s*)?workflow_dispatch\s*(:\s*(\{\s*\}|null|~)?)?")


def dispatch_inputs(text: str) -> frozenset[str] | None:
    """The input names a workflow's `workflow_dispatch` declares, or None when it has no `workflow_dispatch` (the gate's
    reading, `.github/workflows/ci-after-review-1.yml`)."""
    block = _on_block(text)
    if not block:
        return None
    if block[0][0] == -1:  # inline: a name or a flow list of names
        return frozenset() if "workflow_dispatch" in re.findall(r"[A-Za-z_]+", block[0][1]) else None
    top = min(indent for indent, _line in block)
    for index, (indent, line) in enumerate(block):
        if indent == top and _DISPATCH_KEY.fullmatch(line):
            nested = _children(block, index)
            for inner, (_indent, key) in enumerate(nested):
                if key == "inputs:":
                    names = _children(nested, inner)
                    if not names:
                        return frozenset()
                    level = min(depth for depth, _name in names)
                    return frozenset(
                        name.partition(":")[0].strip().strip("'\"") for depth, name in names if depth == level
                    )
            return frozenset()
    return None
