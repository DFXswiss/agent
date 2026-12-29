"""The most windows one `quota` item names is one number at every place that depends on it: the runner cuts the rest of
a usage document there, the contract and the hub's body allow no more, and the hub takes a report of that size for no
complete one (`agent_hub.subscriptions.order.complete`). The windows that stand may be more, and no number bounds them:
every answer that names them takes as many. Their use is one number wherever it is kept (`order.used_of`)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import pytest
from annotated_types import MaxLen

from agent_hub.crypto.encoding import format_time
from agent_hub.outbox.bodies import QuotaBody
from agent_hub.subscriptions import order, summary
from agent_runner.quota import parsers
from tests.platform.contracts.harness import CONTRACTS, Contracts, load_json

DEVICE = UUID("01930014-0000-7000-8000-000000000014")
AT = datetime(2026, 12, 29, 12, tzinfo=UTC)


def test_a_report_of_the_most_windows_is_known_as_cut() -> None:
    forms = load_json(CONTRACTS / "outbox" / "objects.json")["$defs"]["body_quota"]["anyOf"]
    contract = {form["properties"]["windows"]["maxItems"] for form in forms if "windows" in form["properties"]}
    body = {bound.max_length for bound in QuotaBody.model_fields["windows"].metadata if isinstance(bound, MaxLen)}
    assert contract == body == {order.NAMED_AT_MOST} == {parsers.MAX_WINDOWS}


def test_the_second_program_names_fewer_windows_than_a_report_may() -> None:
    assert len(set(parsers.PROGRAM_WINDOWS.values())) < order.NAMED_AT_MOST


def _standing() -> list[str]:
    """The windows that stand after eight cut reports, each with the 5 hours, the week and 14 other model weeks."""
    kept: order.Kept | None = None
    for report in range(8):
        models = [f"weekly:Model{report}-{number}" for number in range(order.NAMED_AT_MOST - 2)]
        named = [(name, float(report), None, None) for name in ("five_hour", "seven_day", *models)]
        whole = order.complete([name for name, *_ in named], family=None, account_ref="a" * 64, platform=lambda: True)
        kept = order.after(kept, order.Report(AT + timedelta(minutes=report), DEVICE, tuple(named), whole))
    assert kept is not None
    return [window.name for window in kept.windows]


def _with_windows(value: Any, names: list[str]) -> Any:
    """The answer with a window of each name in every list of the windows of a subscription it holds."""
    if isinstance(value, list):
        return [_with_windows(item, names) for item in value]
    if not isinstance(value, dict):
        return value
    found = {key: _with_windows(item, names) for key, item in value.items()}
    for key in ("windows", "quotas", "factors"):
        if value.get(key):
            found[key] = [{**value[key][0], "window": name} for name in names]
    if value.get("factors"):
        shown = {key: value["factors"][0][key] for key in ("used_percent", "resets_at")}
        found["uncounted"] = [{**shown, "window": name} for name in names]
    return found


@pytest.mark.parametrize(
    ("answer", "fixture", "lists"),
    [
        ("me-quotas", "providers", 3),
        ("org-quotas", "own-providers", 3),
        ("subscriptions-list", "basic", 1),
        ("subscriptions-list", "shared", 1),
        ("org-subscriptions", "one-list", 1),
        ("subscriptions-summary", "shared", 28),
    ],
)
def test_an_answer_names_every_window_that_stands(answer: str, fixture: str, lists: int) -> None:
    contracts, names = Contracts.load(), _standing()
    assert len(names) == 114
    base = load_json(CONTRACTS / "fixtures" / "api" / f"{answer}.response" / "valid" / f"{fixture}.json")
    found = _with_windows(base, names)
    assert str(found).count(f"'{names[-1]}'") >= lists
    contracts.validate(f"api/{answer}.response.json", found)


def test_a_preview_names_every_moment_a_window_resets_at() -> None:
    """The hub's own figures of 400 subscriptions with 12 weeks of Fable each. Every week resets at another time, the
    fullest of a subscription first, so every reset changes the line."""
    now, subscriptions, weeks = summary.ms_of(AT), 400, 12
    usable = summary.Usage("usable", None, None)
    rows = [
        summary.Row(
            key=str(UUID(int=place + 1)),
            source="record",
            category=summary.WORKSPACE,
            verdict=summary.VERIFIED,
            reading=summary.Reading(
                now,
                False,
                tuple(
                    summary.Window(f"weekly:Fable{week:02}", 95.0 - 5 * week, now + week * 3_600_000 + place + 1)
                    for week in range(weeks)
                ),
            ),
            usage=usable,
            fable_usage=usable,
        )
        for place in range(subscriptions)
    ]
    found = summary.variant(rows, True, now, None, 2 * summary.PREVIEW_MS)
    for part in (found["preview"], found["ahead"]):
        [line] = part["lines"]
        assert len(part["x"]) == len(line["values"]) == subscriptions * weeks + 2
    Contracts.load().validate(
        "api/subscriptions-summary.response.json", {"at": format_time(AT), "general": None, "fable": found}
    )


@pytest.mark.parametrize(
    ("told", "kept"),
    [
        (0, 0.0),
        (-0.0, 0.0),
        (50, 50.0),
        (33.3, 33.3),
        (42.5, 42.5),
        (33.333333333, 33.333332),
        (99.9999, 99.9999),
        (99.999996, 99.99999),
        (99.999999, 100.0),
        (100.0000001, 100.0),
        (1000, 1000.0),
        (1e-50, 0.0),
    ],
)
def test_a_use_is_one_number_wherever_it_is_kept(told: float, kept: float) -> None:
    """The one the database writes for the `real` it keeps with an owner; a number that is kept stays the same."""
    assert repr(order.used_of(told)) == repr(kept)
    assert repr(order.used_of(kept)) == repr(kept)
    [listed] = order.windows_of([{"window": "five_hour", "used_percent": told}])
    assert listed == {"window": "five_hour", "used_percent": kept}
