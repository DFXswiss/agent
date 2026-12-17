"""Copied from tests/platform/hub/crypto/test_time_format.py.

U-HUB-crypto: the header time of 04-crypto.md section 1 (`agent_hub.crypto.encoding.format_time`), written with
`isoformat`: the text of the `strftime` form for every time of the hub, the year always with four digits, and the
inverse of `parse_time`."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta, timezone

import pytest

from agent_runner.crypto.encoding import format_time, parse_time

MOMENTS = (
    datetime(2026, 12, 17, 17, 33, 9, 137_999, tzinfo=UTC),
    datetime(2026, 1, 2, 3, 4, 5, 0, tzinfo=UTC),
    datetime(2026, 12, 31, 23, 59, 59, 999_999, tzinfo=UTC),
    datetime(2026, 6, 1, 1, 0, 0, 500, tzinfo=timezone(timedelta(hours=2))),
)


def _before(moment: datetime) -> str:
    """The form written before (`strftime`), for the times whose year has four digits."""
    utc = moment.astimezone(UTC)
    return utc.strftime("%Y-%m-%dT%H:%M:%S.") + f"{utc.microsecond // 1000:03d}Z"


@pytest.mark.parametrize("moment", MOMENTS, ids=[str(index) for index in range(len(MOMENTS))])
def test_the_header_time_is_the_text_written_before(moment: datetime) -> None:
    """Fails when the faster form writes another text than the one every reader of the hub knows."""
    assert format_time(moment) == _before(moment)
    milliseconds = moment.astimezone(UTC).replace(microsecond=moment.microsecond // 1000 * 1000)
    assert parse_time(format_time(moment)) == milliseconds


def test_the_year_has_four_digits() -> None:
    """Fails when a year below 1000 is written with fewer digits, a text `parse_time` refuses."""
    early = datetime(999, 3, 4, 5, 6, 7, 8000, tzinfo=UTC)
    assert format_time(early) == "0999-03-04T05:06:07.008Z"
    assert parse_time(format_time(early)) == early
