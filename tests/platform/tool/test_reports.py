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

    def day(name: str, created: int | None, resolved: int | None, created_sum: int | None) -> dict[str, Any]:
        resolved_sum = None if created_sum is None else resolved
        return {
            "day": name,
            "created": created,
            "resolved": resolved,
            "created_sum": created_sum,
            "resolved_sum": resolved_sum,
        }

    pages: dict[str, dict[str, Any]] = {
        "2026-10-24": {
            "days": [day("2026-10-24", 2, 1, 2)],
            "next_from": "2026-11-10",
            "figures": {"created": 2, "resolved": 1, "net": 1},
        },
        "2026-11-10": {
            "days": [day("2026-11-10", 3, 1, 3), day("2026-11-11", None, None, None)],
            "next_from": None,
            "figures": {"created": 3, "resolved": 1, "net": 2},
        },
    }

    def answer(path: str) -> Any:
        start = path.split("from=")[1].split("&", maxsplit=1)[0] if "from=" in path else "2026-10-24"
        return {"report": {**pages[start], "from": start}}

    hub = Hub(answer)
    found = reports.topic_report(hub, ORG, TOPIC, "created-resolved")  # type: ignore[arg-type]
    assert [(d["day"], d["created_sum"], d["resolved_sum"]) for d in found["report"]["days"]] == [
        ("2026-10-24", 2, 1),
        ("2026-11-10", 5, 2),
        ("2026-11-11", None, None),
    ]
    assert (found["complete"], found["report"]["from"], found["report"]["figures"]) == (
        True,
        "2026-10-24",
        {"created": 5, "resolved": 2, "net": 3},
    )
    assert hub.calls[1].endswith("&from=2026-11-10&to=2026-11-22")  # the default window: 30 days from its first
    endless = Hub(lambda path: {"report": {"days": [{"day": "x"}], "from": "2026-11-01", "next_from": "2026-11-02"}})
    cut = reports.topic_report(endless, ORG, TOPIC, "cumulative-flow", start="2026-11-01", end="2026-12-31")  # type: ignore[arg-type]
    assert len(endless.calls) == reports.PAGES_MAX  # the first page included
    assert len(cut["report"]["days"]) == reports.PAGES_MAX
    assert (cut["complete"], cut["continue"], cut["report"]["figures"]) == (
        False,
        f"agent-platform report flow --org {ORG} --topic {TOPIC} --to 2026-12-31 --from 2026-11-02",
        {"open": None},
    )


def test_the_cumulative_flow_of_joined_pages_holds_every_band() -> None:
    """A status that only a later page holds gets a band of 0 on the earlier days, in the hub's order, the band `other`
    last; on the days of a page that folded statuses into `other` a status it left out has count null (its tasks are in
    that `other`), and `other` is 0 on the days of a page that folded none; `open` is that of the last begun day, also
    when the last page has none begun."""

    def band(category: str, status: str | None, count: int) -> dict[str, Any]:
        return {"category": category, "status_id": status, "count": count}

    pages: dict[str, dict[str, Any]] = {
        "2026-11-01": {
            "days": [{"day": "2026-11-01", "bands": [band("completed", None, 1), band("todo", None, 2)]}],
            "next_from": "2026-11-02",
            "figures": {"open": 2},
        },
        "2026-11-02": {
            "days": [{"day": "2026-11-02", "bands": [band("todo", "s1", 1), band("other", None, "x")]}],  # type: ignore[arg-type]
            "next_from": "2026-11-03",
            "figures": {"open": 1},
        },
        "2026-11-03": {"days": [{"day": "2026-11-03", "bands": None}], "next_from": None, "figures": {"open": None}},
    }

    def answer(path: str) -> Any:
        start = path.split("from=")[1].split("&", maxsplit=1)[0]
        return {"report": {**pages[start], "from": start}}

    found = reports.topic_report(Hub(answer), ORG, TOPIC, "cumulative-flow", start="2026-11-01", end="2026-11-03")  # type: ignore[arg-type]
    keys = [("todo", None), ("todo", "s1"), ("completed", None), ("other", None)]
    assert [
        (d["day"], None if d["bands"] is None else [(b["category"], b["status_id"], b["count"]) for b in d["bands"]])
        for d in found["report"]["days"]
    ] == [
        ("2026-11-01", [(*keys[0], 2), (*keys[1], 0), (*keys[2], 1), (*keys[3], 0)]),
        ("2026-11-02", [(*keys[0], None), (*keys[1], 1), (*keys[2], None), (*keys[3], 0)]),
        ("2026-11-03", None),
    ]
    assert (found["complete"], found["report"]["figures"], found["report"]["from"]) == (
        True,
        {"open": 1},
        "2026-11-01",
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


REBUILT: dict[str, Any] = {"days": [], "figures": None, "from": None, "to": None, "next_from": None, "rebuilding": True}


def test_a_report_while_the_hub_rebuilds_answers_that_page_alone() -> None:
    """A page that answers `rebuilding` - the first or a later one - is the whole answer: no figures of earlier pages
    are joined to it, `complete` false and `continue` the same command to run again."""
    hub = Hub(lambda path: {"report": REBUILT})
    found = reports.sprint_report(hub, ORG, SPRINT, "burndown", start="2026-01-02")  # type: ignore[arg-type]
    assert (found["rebuilding"], found["complete"], found["report"]) == (True, False, REBUILT)
    assert found["continue"] == f"agent-platform report burndown --org {ORG} --sprint {SPRINT} --from 2026-01-02"
    assert len(hub.calls) == 1
    first = reports.topic_report(hub, ORG, TOPIC, "cumulative-flow")  # type: ignore[arg-type]
    assert (first["rebuilding"], first["report"], first["continue"]) == (
        True,
        REBUILT,
        f"agent-platform report flow --org {ORG} --topic {TOPIC}",
    )
    # the hub began to rebuild after the first page: the second page's answer alone
    answers = iter([{"report": {"days": [{"day": "2026-11-01"}], "from": "2026-11-01", "next_from": "2026-11-02"}}])

    def later(path: str) -> Any:
        return next(answers, {"report": REBUILT})

    found = reports.topic_report(Hub(later), ORG, TOPIC, "created-resolved", start="2026-11-01", end="2026-11-30")  # type: ignore[arg-type]
    assert (found["rebuilding"], found["report"]) == (True, REBUILT)
    assert (
        found["continue"]
        == f"agent-platform report created --org {ORG} --topic {TOPIC} --from 2026-11-01 --to 2026-11-30"
    )
    speed = reports.velocity(Hub(lambda path: {"report": {"sprints": [], "rebuilding": True}}), ORG, BOARD)  # type: ignore[arg-type]
    assert speed["rebuilding"] is True


def test_a_report_of_a_projection_at_the_head_says_it_is_not_rebuilding() -> None:
    hub = Hub(lambda path: {"report": {"days": [], "from": "2026-11-01", "next_from": None, "rebuilding": False}})
    assert reports.sprint_report(hub, ORG, SPRINT, "burnup")["rebuilding"] is False  # type: ignore[arg-type]
    assert reports.topic_report(hub, ORG, TOPIC, "created-resolved")["rebuilding"] is False  # type: ignore[arg-type]
    assert reports.velocity(hub, ORG, BOARD)["rebuilding"] is False  # type: ignore[arg-type]


@pytest.mark.parametrize("answer", [[], {"report": []}, "text", {"report": None}])
def test_an_answer_out_of_form_is_refused(answer: Any) -> None:
    hub = Hub(lambda path: answer)
    with pytest.raises(PlatformError):
        reports.topic_report(hub, ORG, TOPIC, "created-resolved")  # type: ignore[arg-type]
