"""Copied from tests/platform/hub/crypto/test_parse_time.py.

U-HUB-crypto: `agent_hub.crypto.encoding.parse_time` reads the header time with `datetime.fromisoformat` instead
of `strptime` (pull requests #1942 and #3244, ADR-1191: the access decision reads several times per candidate) and
answers exactly as the former implementation for every input - the same moment for every text it accepted,
`header_invalid` for every input it refused - so no caller can tell them apart.

The former implementation is kept here as the reference (`former`). The texts compared: every value of each field
on its own (every year 0000-9999, every two digits of month, day, hour, minute and second, every three digits of the
milliseconds), every month and day 00-39 of years of each leap class, 29 February of every year, a seeded sample of
texts of random digits, and the forms and types the regular expression refuses."""

from __future__ import annotations

import random
from collections.abc import Callable, Sequence
from datetime import UTC, datetime

import pytest

from agent_runner.crypto.encoding import _TIME_RE, parse_time
from agent_runner.crypto.errors import CryptoError, fail

BASE = "2026-12-21T10:20:30.456Z"
"""A valid text whose fields the cases change one at a time."""
FIELDS = {"year": (0, 4), "month": (5, 7), "day": (8, 10), "hour": (11, 13), "minute": (14, 16), "second": (17, 19)}
LEAP_CLASSES = ("0000", "0001", "0004", "0100", "0400", "1900", "2000", "2023", "2024", "2100", "9999")
"""Years of every case of the leap rule (divisible by 4, 100, 400 or none) and the ends of the range."""


def former(text: object) -> datetime:
    """`parse_time` before pull request #1942, unchanged: the reference."""
    if not isinstance(text, str) or not _TIME_RE.fullmatch(text):
        fail("header_invalid")
    moment: datetime | None
    try:
        moment = datetime.strptime(text, "%Y-%m-%dT%H:%M:%S.%fZ").replace(tzinfo=UTC)
    except ValueError:
        moment = None
    if moment is None:
        fail("header_invalid")
    return moment


def _answer(parse: Callable[[object], datetime], text: object) -> tuple[str, object]:
    """What a parser answers for `text`: the moment with its offset, or the refusal's code and whether it carries
    a context (`errors.fail`: never)."""
    refusal: CryptoError | None = None
    try:
        moment = parse(text)
    except CryptoError as error:
        refusal = error
    if refusal is not None:
        return ("refused", (refusal.code, refusal.__context__ is None, refusal.__cause__ is None))
    return ("moment", (moment, type(moment), moment.tzinfo))


def _same(texts: Sequence[object]) -> int:
    """Asserts both parsers answer alike for every text; the number of texts accepted."""
    accepted = 0
    for text in texts:
        new, old = _answer(parse_time, text), _answer(former, text)
        assert new == old, (text, new, old)
        accepted += new[0] == "moment"
    return accepted


def _with(field: str, value: str) -> str:
    start, end = FIELDS[field]
    return BASE[:start] + value + BASE[end:]


def test_every_value_of_each_field_answers_as_before() -> None:
    """Each field over every value its places can hold, the others valid: the ranges of `datetime` are those
    `strptime` applied (month 1-12, day of the month, hour 0-23, minute and second 0-59, year 1-9999)."""
    years = [_with("year", f"{year:04d}") for year in range(10_000)]
    assert _same(years) == 9_999  # every year but 0000
    counts = {"month": 12, "day": 31, "hour": 24, "minute": 60, "second": 60}
    for field, accepted in counts.items():
        assert _same([_with(field, f"{value:02d}") for value in range(100)]) == accepted, field
    assert _same([BASE[:20] + f"{value:03d}" + "Z" for value in range(1000)]) == 1000
    assert parse_time(BASE[:20] + "007Z").microsecond == 7000


def test_the_days_of_every_month_and_leap_year_answer_as_before() -> None:
    texts: list[object] = [
        f"{year}-{month:02d}-{day:02d}" + BASE[10:] for year in LEAP_CLASSES for month in range(40) for day in range(40)
    ]
    assert _same(texts) > 0
    leap_days = [f"{year:04d}-02-29" + BASE[10:] for year in range(10_000)]
    accepted = _same(leap_days)
    assert accepted == sum(1 for year in range(1, 10_000) if year % 4 == 0 and (year % 100 or year % 400 == 0))


def test_random_texts_of_the_form_answer_as_before() -> None:
    chance = random.Random(1942)
    pattern = "dddd-dd-ddTdd:dd:dd.dddZ"
    texts: list[object] = [
        "".join(str(chance.randrange(10)) if part == "d" else part for part in pattern) for _ in range(20_000)
    ]
    texts += [
        f"{chance.randrange(1, 10_000):04d}-{chance.randrange(1, 13):02d}-{chance.randrange(1, 32):02d}T"
        f"{chance.randrange(24):02d}:{chance.randrange(60):02d}:{chance.randrange(62):02d}.{chance.randrange(1000):03d}Z"
        for _ in range(20_000)
    ]
    assert _same(texts) > 10_000


class Text(str):
    """A subclass of `str`: accepted as before."""


@pytest.mark.parametrize(
    "value",
    [
        None,
        20261221,
        1.5,
        b"2026-12-21T10:20:30.456Z",
        ["2026-12-21T10:20:30.456Z"],
        {"at": BASE},
        "",
        "2026-12-21T10:20:30Z",
        "2026-12-21T10:20:30.4567Z",
        "2026-12-21T10:20:30.45Z",
        "2026-12-21T10:20:30.456",
        "2026-12-21T10:20:30.456+00:00",
        "2026-12-21t10:20:30.456Z",
        "2026-12-21T10:20:30.456z",
        "2026-12-21 10:20:30.456Z",
        " 2026-12-21T10:20:30.456Z",
        "2026-12-21T10:20:30.456Z\n",
        "2026-12-21T10:20:30.456Z ",
        "12026-12-21T10:20:30.456Z",
        "\uff12\uff10\uff12\uff16-12-21T10:20:30.456Z",  # full-width digits
        "2026-12-21T10:20:3\u0660.456Z",  # an Arabic-Indic digit
        "2026-12-21T24:00:00.000Z",
        "2026-02-29T00:00:00.000Z",
        "0000-01-01T00:00:00.000Z",
        "2026-12-21T23:59:60.000Z",
        "2026-12-21T23:59:61.000Z",
        "+026-12-21T10:20:30.456Z",
        "2026-1--21T10:20:30.456Z",
        Text(BASE),
        Text("2026-13-01T00:00:00.000Z"),
    ],
)
def test_refused_and_unusual_inputs_answer_as_before(value: object) -> None:
    found = _answer(parse_time, value)
    assert found == _answer(former, value)
    if found[0] == "refused":
        assert found[1] == ("header_invalid", True, True)  # the code, with no context and no cause
    else:
        assert isinstance(value, Text)  # only the valid text of a subclass of `str` is accepted here


def test_the_moments_at_the_ends_of_the_range() -> None:
    assert parse_time("0001-01-01T00:00:00.000Z") == datetime(1, 1, 1, tzinfo=UTC)
    assert parse_time("9999-12-31T23:59:59.999Z") == datetime(9999, 12, 31, 23, 59, 59, 999_000, tzinfo=UTC)
    assert parse_time(Text(BASE)) == datetime(2026, 12, 21, 10, 20, 30, 456_000, tzinfo=UTC)
