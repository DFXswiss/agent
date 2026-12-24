"""U-HUB-reports (ADR-906 section 7; work package WM-12): the agent tool's topic reports joined from the hub's pages
(`agent_platform.reports`) say what one page over the whole window says.

The scene spans three months: on 2026-11-21 four captured tasks enter the topic and one is completed; a month later
two more enter, one is moved to `inProgress` and one completed; another month later one more is completed. A window
of 92 days is read twice through the routes of the hub: by a reader whose page holds the whole window, and with the
page bound of a reader of 129 workgroups of the topic (`PROBES_MAX` 31 here for the one workgroup: pages of 30 days),
whose window the hub splits into four pages that the tool joins. Both answers are equal, figures and running sums
included.
"""

from __future__ import annotations

from typing import Any

import pytest

from agent_hub.reports import view
from agent_platform import querydays, reports
from tests.platform.hub.reports.support import later, project
from tests.platform.hub.sprints.support import fields, in_topic, topic
from tests.platform.hub.tasks.support import Desk

WINDOW = ("2026-11-20", "2027-02-19")


class _Reader:
    """The reader's account as the tool calls it: a signed `GET` of the hub's route, its JSON."""

    def __init__(self, desk: Desk) -> None:
        self.desk = desk
        self.calls = 0

    def call(self, method: str, path: str, body: Any = None) -> Any:
        assert (method, body) == ("GET", None)
        self.calls += 1
        response = self.desk.scene.writer.browser.get(path)
        assert response.status_code == 200, response.text
        return response.json()


def _scene(desk: Desk) -> str:
    main = topic(desk)
    first = in_topic(desk, main, 4)
    assert fields(desk, first[0], {"status": "completed"}).status_code == 200
    later(desk, 31)
    second = in_topic(desk, main, 2)
    assert fields(desk, second[0], {"status": "inProgress"}).status_code == 200
    assert fields(desk, first[1], {"status": "completed"}).status_code == 200
    later(desk, 31)
    assert fields(desk, first[2], {"status": "completed"}).status_code == 200
    project(desk)
    return main


@pytest.mark.parametrize("name", ["created-resolved", "cumulative-flow"])
def test_joined_pages_say_what_one_page_says(desk: Desk, monkeypatch: pytest.MonkeyPatch, name: str) -> None:
    monkeypatch.setattr(querydays, "machine_zone", lambda: "UTC")
    main = _scene(desk)
    reader = _Reader(desk)
    whole = reports.topic_report(reader, desk.org, main, name, start=WINDOW[0], end=WINDOW[1])  # type: ignore[arg-type]
    assert (reader.calls, whole["complete"], len(whole["report"]["days"])) == (1, True, 92)
    monkeypatch.setattr(view, "PROBES_MAX", 31)
    assert view.page_days(1) == 30
    paged = _Reader(desk)
    joined = reports.topic_report(paged, desk.org, main, name, start=WINDOW[0], end=WINDOW[1])  # type: ignore[arg-type]
    assert (paged.calls, joined["complete"]) == (4, True)
    assert joined == whole
    if name == "created-resolved":
        assert whole["report"]["figures"] == {"created": 6, "resolved": 3, "net": 3}
        last_begun = [day for day in whole["report"]["days"] if day["created_sum"] is not None][-1]
        assert (last_begun["created_sum"], last_begun["resolved_sum"]) == (6, 3)
    else:
        assert whole["report"]["figures"] == {"open": 3}
