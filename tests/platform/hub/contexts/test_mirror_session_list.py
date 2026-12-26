"""The open pull requests a session's `github.list_pull_requests` takes from the hub (ADR-2032 S9b,
`agent_hub.ghmirror.sessionlist`) on a real PostgreSQL: the reader's rows in GitHub's order and pages, answered only
while the mirror names the same open pull requests in the same state; a pull request one of the two missed, a change the
reader has not seen and every state in which the gate refuses go to GitHub as before."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import pytest

from agent_hub.crypto.encoding import format_time
from agent_hub.ghmirror import sessionlist
from agent_hub.pulls import device_pull
from tests.platform.hub.contexts.support import NOT_CONTRACT, error
from tests.platform.hub.contexts.test_core_pull_read import operation
from tests.platform.hub.contexts.test_core_pull_task import CoreOrg, core_org, fresh_budget, ops, pull_row
from tests.platform.hub.contexts.test_mirror_session_read import NAME, NUMBER, Database, Scene
from tests.platform.hub.ghmirror.support import NEXT_HEAD, pull, stored
from tests.platform.hub.operations.support import Ops

__all__ = ["core_org", "fresh_budget", "ops"]  # the fixtures of the module they come from


class Listing(Scene):
    def __init__(self, ops: Ops, writer: Database, owner: Database) -> None:
        super().__init__(ops, writer, owner)
        self.asks = operation(
            ops, self.task, self.session, "github.list_pull_requests", state="executing", finished=None
        )

    def asks_for(self, change: dict[str, Any]) -> tuple[str, object]:
        return "repository", ""

    def operation_of(self, kind: str) -> str:
        return self.asks

    def path(self, kind: str = "pull", **change: Any) -> str:
        values = {"session": self.session, "operation": self.asks, "right_age": 0, **change}
        query = "&".join(f"{key}={value}" for key, value in values.items() if key != "name" and value is not None)
        return f"/v1/device/github-mirror/{change.get('name', NAME)}/pulls?{query}"

    def older(self, *numbers: int, base: str = "develop") -> None:
        """Open pull requests of before the hook: the reader alone holds them, each a minute older than the last."""
        for index, number in enumerate(numbers, 1):
            pull_row(self.ops, self.repo_id, number, f"number {number}")
            self.write(
                "UPDATE hub.core_pull SET created_at = %s, base = %s WHERE number = %s",
                self.now - timedelta(minutes=index),
                base,
                number,
            )

    def numbers(self, **change: Any) -> tuple[list[int], int | None]:
        body = self.read(**change)
        assert body["kept"] is True, body
        return [item["number"] for item in body["pulls"]], body["next_page"]


@pytest.fixture
def scene(ops: Ops, core_org: CoreOrg, writer: Database, owner: Database) -> Listing:
    core_org(ops.scene.org)
    found = Listing(ops, writer, owner)
    found.reader(created_at=found.now)
    return found


def test_the_open_pull_requests_in_github_s_order_and_pages(scene: Listing) -> None:
    scene.older(9, 8)
    scene.older(7, base="main")
    scene.write("UPDATE hub.core_pull SET created_at = %s WHERE number = 7", scene.now - timedelta(hours=1))
    first = scene.read()["pulls"][0]
    assert first == {
        "number": NUMBER,
        "title": pull().title,
        "draft": False,
        "author": first["author"],
        "head": "feature",
        "base": "develop",
        "created_at": format_time(scene.now),
        "updated_at": format_time(scene.now),
    }
    assert scene.numbers() == ([12, 9, 8, 7], None)
    assert scene.numbers(direction="asc") == ([7, 8, 9, 12], None)
    assert scene.numbers(base="main") == ([7], None)
    assert scene.numbers(per_page=2) == ([12, 9], 2)
    assert scene.numbers(per_page=2, page=2) == ([8, 7], None)
    assert scene.numbers(page=5) == ([], None)
    scene.write("UPDATE hub.core_pull SET state = 'closed' WHERE number = 9")
    assert scene.numbers() == ([12, 8, 7], None)
    # a comment moves GitHub's time of the pull request before the reader reads it again
    scene.reader(updated_at=scene.now - timedelta(seconds=30))
    scene.write("UPDATE hub.gh_pull SET as_of = %s", scene.now - timedelta(seconds=40))
    scene.deliver(scene.comment(901))
    said = scene.owner.execute("SELECT max(as_of) FROM hub.gh_comment").fetchone()
    assert said is not None
    assert scene.read()["pulls"][0]["updated_at"] == format_time(max(said[0], scene.now - timedelta(seconds=30)))


def test_the_last_page_the_operation_names(scene: Listing, monkeypatch: pytest.MonkeyPatch) -> None:
    scene.older(9, 8)
    monkeypatch.setattr(sessionlist, "PAGE_MAX", 2)
    assert scene.reason(per_page=1, page=2) == "incomplete"
    assert scene.numbers(per_page=2, page=2) == ([8], None)


@pytest.mark.parametrize(
    "change",
    [
        "UPDATE hub.gh_pull SET state = 'closed', closed_at = now()",
        "UPDATE hub.gh_pull SET draft = true",
        f"UPDATE hub.gh_pull SET head_sha = '{NEXT_HEAD}'",
        "UPDATE hub.gh_pull SET base_ref = 'main'",
        "UPDATE hub.gh_pull SET as_of = as_of + interval '1 day'",  # a change the reader has not seen
        "UPDATE hub.core_pull SET state = 'closed'",
        "DELETE FROM hub.core_pull",
    ],
)
def test_the_two_witnesses_must_agree_on_every_open_pull_request(scene: Listing, change: str) -> None:
    assert scene.reason() is None
    row = scene.owner.execute("SELECT seq FROM hub.gh_position WHERE name = 'projector'").fetchone()
    assert row is not None
    scene.write(change)
    assert scene.read() == {"kept": False, "reason": "projecting", "through": row[0]}
    assert scene.reason(through=row[0]) == "projecting"  # it stays: the device then reads GitHub


def test_only_with_the_right_and_for_the_registered_repository(scene: Listing) -> None:
    assert scene.reason(right_age=None) == "access"
    scene.bind(scene.asks, "repository", "", "Invented-Org/other")
    assert scene.reason(bound=False) == "access"
    scene.bind(scene.asks, "repository", "")
    assert scene.reason(bound=False) is None


def test_who_is_answered_and_when(scene: Listing) -> None:
    assert scene.reason(operation=scene.reads) == "access"
    assert scene.reason(name="Invented-Org/other") == "scope"
    scene.repository(reconciled_at=scene.now - timedelta(seconds=device_pull.FRESH_S + 1))
    assert scene.reason() == "not_current"
    scene.repository(reconciled_at=scene.now)
    waits = stored(scene.writer, scene.comment(902), scene.now)
    assert scene.read() == {"kept": False, "reason": "projecting", "through": waits}
    scene.deliver()
    operation(scene.ops, scene.task, scene.session, "github.create_pull_request", state="executing", finished=None)
    assert scene.reason() == "written"


@pytest.mark.parametrize(
    ("change", "pointer"),
    [
        ({"page": "0"}, "/page"),
        ({"page": "1001"}, "/page"),
        ({"per_page": "101"}, "/per_page"),
        ({"direction": "up"}, "/direction"),
        ({"base": "b" * 201}, "/base"),
        ({"page": "x"}, "/page"),
    ],
)
def test_a_malformed_question(scene: Listing, change: dict[str, str], pointer: str) -> None:
    status, body = error(scene.client.get(scene.path(**change), extensions=NOT_CONTRACT))
    assert (status, body["detail"]) == (400, {"pointers": [pointer]})
