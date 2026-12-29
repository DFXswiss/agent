"""The most windows one `quota` item names is one number at every place that depends on it: the runner cuts the rest of
a usage document there, the contract and the hub's body allow no more, and the hub takes a report of that size for no
complete one (`agent_hub.subscriptions.order.complete`). The windows a reading shows may be more."""

from __future__ import annotations

from annotated_types import MaxLen

from agent_hub.outbox.bodies import QuotaBody
from agent_hub.subscriptions import order
from agent_runner.quota import parsers
from tests.platform.contracts.harness import CONTRACTS, load_json


def test_a_report_of_the_most_windows_is_known_as_cut() -> None:
    forms = load_json(CONTRACTS / "outbox" / "objects.json")["$defs"]["body_quota"]["anyOf"]
    contract = {form["properties"]["windows"]["maxItems"] for form in forms if "windows" in form["properties"]}
    body = {bound.max_length for bound in QuotaBody.model_fields["windows"].metadata if isinstance(bound, MaxLen)}
    assert contract == body == {order.NAMED_AT_MOST} == {parsers.MAX_WINDOWS}


def test_the_second_program_names_fewer_windows_than_a_report_may() -> None:
    assert len(set(parsers.PROGRAM_WINDOWS.values())) < order.NAMED_AT_MOST


def test_a_reading_may_show_more_windows_than_one_report_names() -> None:
    shown = load_json(CONTRACTS / "api" / "objects.json")["$defs"]
    for name in ("subscription_reading", "shared_subscription_reading", "own_quota"):
        assert shown[name]["properties"]["windows"]["maxItems"] > order.NAMED_AT_MOST, name
