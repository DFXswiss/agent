"""The time bounds of the audit reads, one rule for every route that reads `hub.audit` by time (rule E-58):

- `query_time`: a query parameter that is a header time (03-api.md section 1), None when absent, else
  `400 request_invalid` with the pointer of the parameter;
- `bounds`: the SQL of a half-open period `since <= at < before` (either end optional). The process analysis
  (`agent_hub.analysis.reads.period`, `GET /v1/device/workgroups/{wg}/audit`) passes its `since`/`until`; the audit
  view (`agent_hub.audit.query.parse_window`, `GET /v1/orgs/{org}/audit`, `GET /v1/me/audit`) passes `from` and the
  end of the millisecond `to` names, because the view's `to` includes the rows shown with that millisecond.

The index `audit_org_at` (hub migration `0084_audit_time_window`) serves the periods of the org audit,
`audit_account_own`, `audit_account_agent` and their two by month (`20261226104000_audit_account_total`) those of the
account audit.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from typing import Any

from agent_hub.crypto.encoding import parse_time
from agent_hub.crypto.errors import CryptoError
from agent_hub.errors import HubError


def query_time(params: Mapping[str, str | None], name: str) -> datetime | None:
    """The header time of the parameter `name`, None when it is absent (module docstring)."""
    text = params.get(name)
    if text is None:
        return None
    try:
        return parse_time(text)
    except CryptoError:
        raise HubError("request_invalid", detail={"pointers": [f"/{name}"]}) from None


def bounds(since: datetime | None, before: datetime | None, clauses: list[str], params: list[Any]) -> None:
    """The SQL of `since <= at < before` appended to `clauses` and `params` (an absent end is not bounded)."""
    if since is not None:
        clauses.append("at >= %s")
        params.append(since)
    if before is not None:
        clauses.append("at < %s")
        params.append(before)
