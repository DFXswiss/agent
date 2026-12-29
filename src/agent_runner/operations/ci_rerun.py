"""The clear facts of a `ci.rerun` and the hub's answer (ADR-889, addendum of 2026-12-29; 03-api.md section 9; the hub's
side is `agent_hub.cistart.operations`).

A session runs ended CI checks of the platform again on the same head. It reads which ended how with `get_task` (`ci`)
and names them. This device decides nothing (rule E-76): the registration carries the checked parameters in clear
(`FIELD`), the hub stores the start or refuses it, and its answer (`ANSWER`) is the operation's result or its error.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

TYPE = "ci.rerun"
FIELD = "ci_rerun"
"""The key of the facts in the registration."""
ANSWER = "ci_start"
"""The key of the hub's answer in the registration's answer and in the operation's `checked`."""
NAMES = ("repo", "number", "head_sha", "checks")
MESSAGES = {
    "not_open": "The pull request is not open: its checks run again only while it is.",
    "not_the_head": "The commit is not the pull request's head the hub knows: name its current head.",
    "other_workgroup": "The checks belong to the workgroup whose session created the pull request: only it starts"
    " them.",
    "duplicate": "A rerun of one of these checks is waiting for the CI controller already.",
    "not_ended": "One of these checks has no result on this head: a session runs ended checks again and starts none.",
    "first_refused": "The hub refused this rerun when it was first registered; request it again with a new operation.",
}
"""The sentence of a refused rerun by its reason."""


def fields(op_type: str, params: Mapping[str, Any]) -> dict[str, Any]:
    """`ci_rerun` of a checked `ci.rerun`; empty for every other type."""
    return {FIELD: {name: params[name] for name in NAMES}} if op_type == TYPE else {}
