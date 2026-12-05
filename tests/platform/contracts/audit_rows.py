"""Would the hub store a runner's outbox audit body as it is? (HOT-41)

`audit_refusal(body)` runs the hub's own path of an `audit` outbox item without a database: the outbox model
(`agent_hub.outbox.bodies.parse`, with the detail model of its action) and the audit row check `validate_row` of
`agent_hub.audit.chain`, including the plaintext guard of detail keys. Used by the contract test
`test_outbox_audit_rows.py` and by the runner suites (`tests/platform/runner/conftest.py`), which check every audit
body the runner enqueues.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, datetime
from typing import cast
from uuid import UUID

from agent_hub.audit.chain import AuditRow, AuditRowInvalid, validate_row
from agent_hub.errors import HubError
from agent_hub.outbox.bodies import AuditBody, parse

DEVICE = UUID("01930001-0000-7000-8000-000000000001")
AT = datetime(2026, 11, 30, 12, 0, tzinfo=UTC)


def row_refusal(action: str, detail: Mapping[str, object]) -> str | None:
    """None when `validate_row` accepts a row of `action` with `detail`, else its reason (a field name)."""
    try:
        validate_row(
            AuditRow(
                at=AT,
                actor_kind="device",
                actor_id=DEVICE,
                action=action,
                result="ok",
                device_id=DEVICE,
                detail=cast(Mapping[str, str | int | bool | None], detail),
            )
        )
    except AuditRowInvalid as error:
        return str(error)
    return None


def audit_refusal(body: Mapping[str, object]) -> str | None:
    """None when the hub stores the outbox audit body as it is, else why not."""
    try:
        parsed = cast(AuditBody, parse("audit", dict(body)))
    except HubError as error:
        return f"outbox model: {error.code}"
    reason = row_refusal(parsed.action, parsed.detail)
    return None if reason is None else f"audit row: {reason}"
