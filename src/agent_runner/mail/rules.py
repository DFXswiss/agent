"""The rules between the fields of the writing mail operations that their schemas cannot express (ADR-904 stage S2a;
`agent_runner.operations.checks`, step 1): `params_invalid` with pointers."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from agent_runner.operations.extensions import CheckFailed

TOO_MANY = "to, cc and bcc together name at most {max} addresses."
MAX_RECIPIENTS = 50
"""Addresses of one draft or mail (`contracts/ops/objects.json` `mail_recipients`)."""


def recipients_check(params: Mapping[str, Any]) -> None:
    """The rule between the fields of `mail.draft` and `mail.send` the schema cannot express: at most `MAX_RECIPIENTS`
    addresses together (`params_invalid`, the runner's formal checks)."""
    if sum(len(params.get(name, ())) for name in ("to", "cc", "bcc")) > MAX_RECIPIENTS:
        raise CheckFailed("params_invalid", message=TOO_MANY.format(max=MAX_RECIPIENTS), pointers=["/to"])


def label_check(params: Mapping[str, Any]) -> None:
    """`mail.label` names at least one of `add`, `remove` and `move` (`params_invalid`)."""
    if not params.get("add") and not params.get("remove") and "move" not in params:
        raise CheckFailed(
            "params_invalid", message="mail.label names at least one of add, remove and move.", pointers=["/add"]
        )
