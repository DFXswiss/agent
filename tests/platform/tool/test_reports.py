"""The agent tool's report commands (ADR-906 section 7; work package WM-12; `agent_platform.reports`) against a
scripted hub: the paths the real-hub test cannot reach - the pages of a long sprint joined, an answer out of form, the
options passed as the hub takes them."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import pytest

from agent_platform import querydays, reports
from agent_platform.errors import PlatformError

ORG = "0193a000-0000-7000-8000-000000000001"
BOARD = "0193a000-0000-7000-8000-000000000051"
SPRINT = "0193a000-0000-7000-8000-000000000071"
TOPIC = "0193a000-0000-7000-8000-000000000061"


class Hub:
    """A scripted hub: `method path` -> answer (a callable gets the path)."""

    def __init__(self, answer: Callable[[str], Any]) -> None:
        self.answer = answer
        self.calls: list[str] = []

    def call(self, method: str, path: str, body: Any = None) -> Any:
        self.calls.append(f"{method} {path}")
        return self.answer(path)


@pytest.fixture(autouse=True)
def _zone(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(querydays, "machine_zone", lambda: "Europe/Zurich")


def test_a_long_sprint_is_read_page_by_page() -> None:
    pages = {
        None: {"days": [{"day": "2026-01-01"}], "next_from": "2026-04-03"},
        "2026-04-03": {"days": [{"day": "2026-04-03"}], "next_from": "2026-07-04"},
        "2026-07-04": {"days": [{"day": "2026-07-04"}], "next_from": None, "figures": {"remaining": 1}},
    }

    def answer(path: str) -> Any:
        start = path.split("from=")[1] if "from=" in path else None
        return {"report": pages[start]}

    hub = Hub(answer)
    found = reports.sprint_report(hub, ORG, SPRINT, "burndown")  # type: ignore[arg-type]
    assert [day["day"] for day in found["report"]["days"]] == ["2026-01-01", "2026-04-03", "2026-07-04"]
    assert found["report"]["figures"] == {"remaining": 1}
    assert (found["tz"], found["report"]["next_from"]) == ("Europe/Zurich", None)
    assert hub.calls[0] == f"GET /v1/orgs/{ORG}/sprints/{SPRINT}/reports/burndown?tz=Europe%2FZurich"
    assert hub.calls[2].endswith("&from=2026-07-04")


def test_the_pages_of_a_sprint_are_bounded() -> None:
    hub = Hub(lambda path: {"report": {"days": [{"day": "x"}], "next_from": "2026-01-01"}})
    found = reports.sprint_report(hub, ORG, SPRINT, "burnup", start="2026-01-01")  # type: ignore[arg-type]
    assert len(hub.calls) == reports.PAGES_MAX
    assert len(found["report"]["days"]) == reports.PAGES_MAX
    assert found["report"]["next_from"] == "2026-01-01"


def test_velocity_and_the_topic_reports_pass_their_options() -> None:
    hub = Hub(lambda path: {"report": {"sprints": []}})
    assert reports.velocity(hub, ORG, BOARD, limit="3", before="9")["report"] == {"sprints": []}  # type: ignore[arg-type]
    assert reports.velocity(hub, ORG, BOARD)["report"] == {"sprints": []}  # type: ignore[arg-type]
    reports.topic_report(hub, ORG, TOPIC, "cumulative-flow", start="2026-11-01", end="2026-11-30")  # type: ignore[arg-type]
    assert hub.calls == [
        f"GET /v1/orgs/{ORG}/boards/{BOARD}/reports/velocity?limit=3&before=9",
        f"GET /v1/orgs/{ORG}/boards/{BOARD}/reports/velocity",
        f"GET /v1/orgs/{ORG}/topics/{TOPIC}/reports/cumulative-flow?tz=Europe%2FZurich&from=2026-11-01&to=2026-11-30",
    ]


@pytest.mark.parametrize("answer", [[], {"report": []}, "text", {"report": None}])
def test_an_answer_out_of_form_is_refused(answer: Any) -> None:
    hub = Hub(lambda path: answer)
    with pytest.raises(PlatformError):
        reports.topic_report(hub, ORG, TOPIC, "created-resolved")  # type: ignore[arg-type]
