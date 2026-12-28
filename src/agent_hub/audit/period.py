"""The time bounds of the audit reads, one rule for every route that reads `hub.audit` by time (rule E-58):

- `query_time`: a query parameter that is a header time (03-api.md section 1), None when absent, else
  `400 request_invalid` with the pointer of the parameter;
- `bounds`: the SQL of a half-open period `since <= at < before` (either end optional). The process analysis
  (`agent_hub.analysis.reads.period`, `GET /v1/device/workgroups/{wg}/audit`) passes its `since`/`until`; the audit
  view (`agent_hub.audit.query.parse_window`, `GET /v1/orgs/{org}/audit`, `GET /v1/me/audit`) passes `from` and the
  end of the millisecond `to` names, because the view's `to` includes the rows shown with that millisecond.

The index `audit_org_day` (hub migration `20261228123116_audit_org_reads`) serves the periods of the org audit,
`audit_account_own`, `audit_account_agent` and their two by month (`20261226220601_audit_account_total`) those of the
account audit.

`floor`, `ceil` and `ends` cut a period into the parts the kept counts hold (`agent_hub.audit.counts`,
`agent_hub.analysis.counts`); every part begins at a multiple of its width after 1970-01-01, as the counts' are.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import UTC, datetime, timedelta
from typing import Any

from agent_hub.crypto.encoding import parse_time
from agent_hub.crypto.errors import CryptoError
from agent_hub.errors import HubError

_ORIGIN = datetime(1970, 1, 1, tzinfo=UTC)
_START = datetime.min.replace(tzinfo=UTC)
"""The first time there is: the part of seven days that holds it begins before it."""
_END = datetime.max.replace(tzinfo=UTC)
"""The last time there is: no whole part begins after it."""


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


def floor(at: datetime, width: timedelta) -> datetime:
    """The start of the part of `width` that holds `at`, or the first time there is when the part begins before it."""
    step = (at - _ORIGIN) % width
    return at - step if step <= at - _START else _START


def ceil(at: datetime, width: timedelta) -> datetime:
    """The first start of a part of `width` at or after `at`."""
    step = (_ORIGIN - at) % width
    return at + step if step <= _END - at else _END


def ends(low: datetime, high: datetime, widths: Sequence[timedelta]) -> list[tuple[datetime, datetime]]:
    """`[low, high)` and, for each of the growing `widths`, the whole parts of that width inside the one before. Where
    none fits, both ends are the end of the one before, so nothing lies in it or after it."""
    found = [(low, high)]
    for width in widths:
        first, last = ceil(low, width), floor(high, width)
        low, high = (first, last) if first < last else (high, high)
        found.append((low, high))
    return found


def arms(statement: str, parts: Sequence[int]) -> str:
    """`UNION ALL` of `statement` (its fields `part`, `low` and `high`) over the parts of `ends`, whose ends the caller
    gives as the parameters `low0`, `high0`, `low1` and so on (`named`): each part before and after the next larger one,
    the largest once."""
    last = len(parts) - 1
    each = []
    for level, part in enumerate(parts):
        cuts = [(f"low{level}", f"high{level}")]
        if level < last:
            cuts = [(f"low{level}", f"low{level + 1}"), (f"high{level + 1}", f"high{level}")]
        each += [f"({statement.format(part=part, low=f'%({low})s', high=f'%({high})s')})" for low, high in cuts]
    return " UNION ALL ".join(each)


def named(cuts: Sequence[tuple[datetime, datetime]]) -> dict[str, datetime]:
    """The ends of `ends` under the names `arms` reads them by."""
    return {
        f"{name}{level}": at for level, cut in enumerate(cuts) for name, at in zip(("low", "high"), cut, strict=True)
    }
