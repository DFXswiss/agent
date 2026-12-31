"""The two duties of the CI controller beside the checks: the status `agent/migrations` and the release pull requests
(ADR-1316 P11a); real PostgreSQL, GitHub is a double."""

from __future__ import annotations

from typing import Any

import pytest

from agent_hub.automerge.rules.pull_text import RELEASE_PAIRS
from agent_hub.cicontrol import jobs, migrations, releases
from agent_hub.dfx_app import release_pull
from agent_hub.measuring.writer import NotWritten
from agent_hub.prflow import live
from agent_runner.ci import controller
from tests.platform.hub.cicontrol.support import BACKEND, BASE, NUMBER, Scene, github, scene
from tests.platform.hub.merging.support import HEAD

__all__ = ["github", "scene"]


class Said:
    def __init__(self) -> None:
        self.posted: list[str] = []
        self.commits, self.asked, self.opened = 3, 0, []  # type: int, int, list[tuple[str, str, int]]
        self.fault: Exception | None = None

    def post(self, _org: str, repo: str, sha: str, text: str, url: str) -> None:
        assert (repo, sha) == (BACKEND, HEAD)
        assert url.endswith(f"/github/{BACKEND}/pull/{NUMBER}")
        if self.fault is not None:
            raise self.fault
        self.posted.append(text)

    def ahead(self, _org: str, _repo: str, _head: str, _base: str) -> int:
        self.asked += 1
        return self.commits

    def open(self, _org: str, _repo: str, head: str, base: str, commits: int) -> None:
        if self.fault is not None:
            raise self.fault
        self.opened.append((head, base, commits))


@pytest.fixture
def said(monkeypatch: pytest.MonkeyPatch) -> Said:
    found = Said()
    monkeypatch.setattr(migrations, "WRITER", [found])
    monkeypatch.setattr(releases, "OPENER", [found])
    monkeypatch.setattr(migrations, "_posted", type(migrations._posted)())
    monkeypatch.setattr(releases, "_answered", {})
    return found


def facts(scene: Scene, judgement: str, files: bool = True) -> None:
    scene.desk.execute(
        "INSERT INTO hub.core_pull_facts (repo_id, number, org_id, head_sha, base_ref, facts, checks_read, built_at,"
        " source_read_at) SELECT repo_id, number, org_id, head_sha, base, jsonb_build_object('migrations', %s::text,"
        " 'migration_files', %s::boolean), true, now(), now() FROM hub.core_pull WHERE repo_id = %s AND number = %s"
        " ON CONFLICT (repo_id, number) DO UPDATE SET facts = EXCLUDED.facts",
        judgement,
        files,
        scene.repo,
        NUMBER,
    )


def test_a_head_whose_migrations_fit_gets_the_green_status_and_no_other_gets_one(scene: Scene, said: Said) -> None:
    assert jobs.write_migrations(scene.context) == 0  # no facts yet
    facts(scene, "failure")
    assert jobs.write_migrations(scene.context) == 0
    facts(scene, "success")  # the base moved
    said.fault = NotWritten("status_http_502")
    assert jobs.write_migrations(scene.context) == 0
    said.fault = None
    assert jobs.write_migrations(scene.context) == 1
    assert jobs.write_migrations(scene.context) == 0
    assert said.posted == [migrations.FITS]


def test_the_green_status_waits_for_room_in_the_shared_budget(
    scene: Scene, said: Said, monkeypatch: pytest.MonkeyPatch
) -> None:
    facts(scene, "success")
    pace = live.Pace()
    monkeypatch.setattr(live, "PACE", [pace])
    pace.spend(live.PACE_BURST - live.STATUS_KEEP)
    assert jobs.write_migrations(scene.context) == 0
    scene.hub.clock.advance(int(live.PACE_SECONDS))
    assert jobs.write_migrations(scene.context) == 1
    assert said.posted == [migrations.FITS]


@pytest.mark.parametrize(
    ("judgement", "files", "unread", "expected"),
    [
        ("missing", "false", False, migrations.NONE),
        ("missing", "true", False, None),
        ("undeclared", "false", False, None),
        ("pending", "true", False, None),
        ("failure", "true", False, None),
        ("success", "true", True, None),
        (None, None, False, None),
    ],
)
def test_only_a_judgement_is_shown(judgement: Any, files: Any, unread: bool, expected: Any) -> None:
    assert migrations.wanted(judgement, files, unread) == expected


def test_a_release_is_opened_once_when_its_branch_is_ahead(scene: Scene, said: Said) -> None:
    scene.branch("staging", "a" * 40)
    scene.branch("main", "a" * 40)
    assert jobs.open_releases(scene.context) == 1
    assert jobs.open_releases(scene.context) == 0
    assert (said.opened, said.asked) == ([("develop", "staging", 3)], 1)  # `main` stands where `staging` does


def test_a_branch_that_is_not_ahead_opens_nothing_and_is_asked_again_when_it_moved(scene: Scene, said: Said) -> None:
    scene.branch("staging", "a" * 40)
    said.commits = 0
    assert jobs.open_releases(scene.context) == 0
    assert jobs.open_releases(scene.context) == 0
    assert said.asked == 1
    said.commits = 1
    scene.desk.execute("UPDATE hub.core_branch SET head_sha = %s WHERE head_sha = %s", "c" * 40, BASE)
    assert jobs.open_releases(scene.context) == 1


def test_an_open_release_is_left_alone(scene: Scene, said: Said) -> None:
    scene.branch("staging", "a" * 40)
    scene.desk.execute("UPDATE hub.core_branch SET head_sha = %s WHERE name = 'develop'", HEAD)
    scene.set(head="develop", base="staging", release=True)
    assert jobs.open_releases(scene.context) == 0
    assert said.asked == 0


def test_the_operation_opens_nothing_but_the_release_a_device_opened() -> None:
    for head, base in RELEASE_PAIRS:
        assert release_pull.title(head, base) == controller.release_title(head, base)
        assert release_pull.body(head, base, 4) == controller.release_body(head, base, 4)
        sent = {"title": release_pull.title(head, base), "head": head, "base": base, "body": "text"}
        assert release_pull.allowed(sent)
        assert not release_pull.allowed({**sent, "head": "feature"})
        assert not release_pull.allowed({**sent, "title": "other"})
        assert not release_pull.allowed({**sent, "maintainer_can_modify": True})
    assert not release_pull.allowed(None)
