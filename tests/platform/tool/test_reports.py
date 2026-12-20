"""The agent tool's report commands (ADR-906 section 7; work package WM-12; `agent_platform.reports`) against a
scripted hub: the paths the real-hub test cannot reach - the pages of a long sprint joined, an answer out of form, the
options passed as the hub takes them."""

from __future__ import annotations

from collections.abc import Callable
from datetime import date, timedelta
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
    assert (found["tz"], found["report"]["next_from"], found["complete"]) == ("Europe/Zurich", None, True)
    assert "continue" not in found
    assert hub.calls[0] == f"GET /v1/orgs/{ORG}/sprints/{SPRINT}/reports/burndown?tz=Europe%2FZurich"
    assert hub.calls[2].endswith("&from=2026-07-04")


def test_the_longest_sprint_at_pages_of_19_days_is_read_whole() -> None:
    """366 days in pages of 19 days (a reader of 209 workgroups of the sprint): 20 pages, every day."""
    first = date(2026, 1, 1)

    def answer(path: str) -> Any:
        start = date.fromisoformat(path.split("from=")[1]) if "from=" in path else first
        last = min(first + timedelta(days=365), start + timedelta(days=18))
        days = [{"day": (start + timedelta(days=n)).isoformat()} for n in range((last - start).days + 1)]
        following = None if last == first + timedelta(days=365) else (last + timedelta(days=1)).isoformat()
        return {"report": {"days": days, "next_from": following, "from": start.isoformat()}}

    hub = Hub(answer)
    found = reports.sprint_report(hub, ORG, SPRINT, "burnup")  # type: ignore[arg-type]
    assert (len(hub.calls), len(found["report"]["days"]), found["complete"]) == (20, 366, True)
    assert found["report"]["from"] == "2026-01-01"


def test_a_report_cut_by_the_bound_says_so_and_how_to_go_on() -> None:
    hub = Hub(lambda path: {"report": {"days": [{"day": "x"}], "next_from": "2026-01-01"}})
    found = reports.sprint_report(hub, ORG, SPRINT, "burnup", start="2026-01-01")  # type: ignore[arg-type]
    assert len(hub.calls) == reports.PAGES_MAX
    assert len(found["report"]["days"]) == reports.PAGES_MAX
    assert found["report"]["next_from"] == "2026-01-01"
    assert (found["complete"], found["continue"]) == (
        False,
        f"agent-platform report burnup --org {ORG} --sprint {SPRINT} --from 2026-01-01",
    )


def test_a_topic_window_longer_than_a_page_is_joined() -> None:
    """The hub cuts a topic's window to its page; the tool reads the rest of the window, also of the default one."""

    def answer(path: str) -> Any:
        start = path.split("from=")[1].split("&", maxsplit=1)[0] if "from=" in path else "2026-10-24"
        following = {"2026-10-24": "2026-11-10", "2026-11-10": None}[start]
        return {"report": {"days": [{"day": start}], "from": start, "next_from": following, "figures": {"n": start}}}

    hub = Hub(answer)
    found = reports.topic_report(hub, ORG, TOPIC, "created-resolved")  # type: ignore[arg-type]
    assert [day["day"] for day in found["report"]["days"]] == ["2026-10-24", "2026-11-10"]
    assert (found["complete"], found["report"]["from"], found["report"]["figures"]) == (
        True,
        "2026-10-24",
        {"n": "2026-11-10"},
    )
    assert hub.calls[1].endswith("&from=2026-11-10&to=2026-11-22")  # the default window: 30 days from its first
    endless = Hub(lambda path: {"report": {"days": [{"day": "x"}], "from": "2026-11-01", "next_from": "2026-11-02"}})
    cut = reports.topic_report(endless, ORG, TOPIC, "cumulative-flow", start="2026-11-01", end="2026-12-31")  # type: ignore[arg-type]
    assert len(endless.calls) == reports.PAGES_MAX + 1
    assert (cut["complete"], cut["continue"]) == (
        False,
        f"agent-platform report flow --org {ORG} --topic {TOPIC} --to 2026-12-31 --from 2026-11-02",
    )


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
