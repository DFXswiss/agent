"""The parameter rules the runner takes from a contract as it is, instead of repeating them in code (ADR-1259, rule
E-76, ADR-820; 05-runner.md section 12 step 3).

`checks.TYPES` repeats the form of each type's parameters (`contracts/ops/<type>.params.json`). Some rules of a contract
are no form but a list that admits or refuses: the allowlist, the hard deny and the ref rules of
`github.workflow_dispatch` (`contracts/workflow-dispatch.json`). Repeated in code they would be a rule of the device;
so the runner ships the contract file itself as package data (`contracts/<file>`, a byte copy of `contracts/<file>`
that a test keeps equal) and validates the parameters with the guest's standard-library validator
(`agent_guest.schema`), exactly as the guest does with its bundled contracts. A change of a rule is a reviewed change
of the contract; nothing here names a repository, a workflow or a branch.

`check(op_type, params)`: for a type of `PARTS`, every violation of its part is `params_invalid` with the JSON pointers
below `/params` (at most `MAX_POINTERS`) and the type's sentence (`SENTENCES`); other types pass.
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from types import MappingProxyType
from typing import Any

from agent_guest.schema import SchemaSet, pointers
from agent_runner.operations.extensions import CheckFailed

ROOT = Path(__file__).resolve().parent / "contracts"
"""The shipped contract files (package data `contracts/*.json`), each a byte copy of `contracts/<name>`."""
PARTS: Mapping[str, str] = MappingProxyType({"github.workflow_dispatch": "workflow-dispatch.json#/$defs/params"})
"""The contract part each type's parameters must also pass (operation type -> `<file>#<pointer>` below `ROOT`)."""
SENTENCES: Mapping[str, str] = MappingProxyType(
    {
        "github.workflow_dispatch": (
            "The parameters do not match the contract of github.workflow_dispatch (contracts/workflow-dispatch.json):"
            " only a workflow of its allowlist, never one whose file name holds deploy, release, prd, prod,"
            " production or publish, and only on the head branch of a pull request - never develop, staging, main or"
            " master, a refs/ name or a commit SHA."
        )
    }
)
"""The message of a refusal per type: it explains the contract, the pointers name the fields; it decides nothing."""
MAX_POINTERS = 32
SCHEMAS = SchemaSet(ROOT)


def check(op_type: str, params: Mapping[str, Any]) -> None:
    """`CheckFailed` (`params_invalid`) when `params` break the contract part of `op_type` (module docstring)."""
    part = PARTS.get(op_type)
    if part is None:
        return
    found = SCHEMAS.errors(part, dict(params))
    if found:
        raise CheckFailed(
            "params_invalid",
            pointers=["/params" + pointer for pointer in pointers(found, MAX_POINTERS)],
            message=SENTENCES[op_type],
        )
