"""The entries of a head that only show something in the answer of one pull request (ADR-3794 point 4,
`agent_hub.ghmirror.displays`): only the App and the naming rule make a display, and whatever the mirror cannot say for
the whole head is null, so a client then takes every entry for a check. Every answer of the reader is checked against
`contracts/api/pull.response.json` by the test client."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import pytest

from agent_hub.crypto.encoding import format_time
from agent_hub.ghmirror import displays
from tests.platform.hub.credentials.support import Desk
from tests.platform.hub.pulls.routes.support import SHA_A, SHA_B, Seed

APP = (6080269, "dfx-agent")
OTHER = (777, "invented-ci")
REPO, OWNER, GITHUB_ID = "dfxswiss/agent", "dfxswiss", 7


@pytest.fixture
def seed(desk: Desk) -> Seed:
    """One pull request of a repository the mirror holds, with a projector that has taken every delivery."""
    seed = Seed(desk.hub.pool, desk.scene.org, desk.hub.clock())
    seed.pull(seed.repo(REPO, read_at=seed.now, reader="ok", reconcile_seconds=60), 1)
    seed.run(
        "INSERT INTO hub.gh_repo (id, owner, owner_id, owner_login, full_name, private, fork, archived, default_ref,"
        " fact_digest, seq, as_of, written_at, source) VALUES (%(id)s, %(owner)s, 70, %(owner)s, %(name)s, false,"
        " false, false, 'main', sha256('r'), 1, %(now)s, %(now)s, 'delivery')",
        {"id": GITHUB_ID, "owner": OWNER, "name": REPO, "now": seed.now},
    )
    position(seed, "seq = 7, checks_since = 0, checks_through = 7, checks_cleared = true")
    return seed


def position(seed: Seed, change: str) -> None:
    seed.run(f"UPDATE hub.gh_position SET {change} WHERE name = 'projector'", {})


def run(seed: Seed, ident: int, name: str, app: tuple[int | None, str | None] = APP, **values: Any) -> None:
    row = {"id": ident, "repository_id": GITHUB_ID, "head_sha": SHA_A, "name": name, "app_id": app[0]}
    row |= {"app_slug": app[1], "status": "completed", "conclusion": "failure", "fact_digest": b"\x01" * 32, "seq": 1}
    row |= {"as_of": seed.now, "written_at": seed.now, "source": "delivery", "owner": OWNER}
    seed.insert("gh_check_run", row | values)


def status(seed: Seed, ident: int, context: str, login: str) -> None:
    row = {"id": ident, "repository_id": GITHUB_ID, "sha": SHA_A, "context": context, "state": "pending", "seq": 1}
    row |= {"creator_login": login, "as_of": seed.now, "written_at": seed.now, "source": "delivery", "owner": OWNER}
    seed.insert("gh_status", row)


def shown(desk: Desk) -> Any:
    """The displays of the answer as `(kind, name, github_id)`, None for null."""
    answer = desk.scene.reader.browser.get(f"/v1/orgs/{desk.scene.org}/pulls/{REPO}/1")
    assert answer.status_code == 200, answer.text
    found = answer.json()["displays"]
    if found is None:
        return None
    assert found["app_id"] == APP[0]
    assert found["read_at"] == format_time(desk.hub.clock())
    return sorted((entry["kind"], entry["name"], entry["github_id"]) for entry in found["entries"])


def test_only_the_app_and_its_naming_rule_make_a_display(desk: Desk, seed: Seed) -> None:
    run(seed, 1, "due tests")
    run(seed, 2, "due tests")
    run(seed, 3, "agent/light-checks")
    run(seed, 4, "agent/ci")  # a verdict of the same App
    run(seed, 5, "scan", OTHER)
    run(seed, 6, "by the slug", (None, APP[1]))
    run(seed, 7, "a foreign ID with the slug", (OTHER[0], APP[1]))
    run(seed, 8, "of no App", (None, None))
    run(seed, 9, "another head", head_sha=SHA_B)
    assert shown(desk) == [
        ("check_run", "agent/light-checks", 3),
        ("check_run", "by the slug", 6),
        ("check_run", "due tests", 2),  # the newest of its name: GitHub shows no older one
    ]


def test_each_display_has_its_state_and_the_times_the_mirror_keeps(desk: Desk, seed: Seed) -> None:
    """GitHub's state and its end or start, by which a client without its ID knows it, and when the hub got it."""
    minutes = [seed.now - timedelta(minutes=n) for n in range(6)]
    run(seed, 1, "due tests", as_of=minutes[5], written_at=minutes[4])
    run(seed, 2, "test", as_of=minutes[3], written_at=minutes[2], status="in_progress", conclusion=None)
    answer = desk.scene.reader.browser.get(f"/v1/orgs/{desk.scene.org}/pulls/{REPO}/1").json()
    kept = ("name", "status", "conclusion", "at", "stored_at")
    found = sorted(tuple(entry[key] for key in kept) for entry in answer["displays"]["entries"])
    assert found == [
        ("due tests", "completed", "failure", format_time(minutes[5]), format_time(minutes[4])),
        ("test", "in_progress", None, format_time(minutes[3]), format_time(minutes[2])),
    ]


def test_only_the_newest_display_of_a_name_is_named(desk: Desk, seed: Seed) -> None:
    """Also when the older one ended later or its delivery came last, and whatever the case of the name."""
    run(seed, 8, "due tests", status="queued", conclusion=None, as_of=seed.now - timedelta(minutes=9))
    run(seed, 7, "due tests")
    run(seed, 6, "Due Tests ")
    assert shown(desk) == [("check_run", "due tests", 8)]


def test_a_name_another_check_carries_is_no_display(desk: Desk, seed: Seed) -> None:
    run(seed, 1, "due tests")
    run(seed, 2, "due tests", OTHER)
    run(seed, 3, "scan")
    status(seed, 4, "scan", "someone")
    run(seed, 5, "kept")
    run(seed, 6, "build")
    run(seed, 7, "Build", OTHER)
    run(seed, 8, "lint")
    status(seed, 9, "LINT", "someone")
    assert shown(desk) == [("check_run", "kept", 5)]


@pytest.mark.parametrize("kind", ["check_run", "status"])
def test_a_name_only_a_stored_check_carries_is_no_display(desk: Desk, seed: Seed, kind: str) -> None:
    """The mirror holds only the App's own entries here: the stored checks of the head alone name the other check."""
    run(seed, 1, "due tests")
    run(seed, 2, "kept")
    assert shown(desk) == [("check_run", "due tests", 1), ("check_run", "kept", 2)]
    seed.run(
        "INSERT INTO hub.core_check (id, org_id, repo_id, head_sha, kind, workflow, name, status, conclusion,"
        " github_id, read_at) SELECT %(id)s, org_id, id, %(sha)s, %(kind)s, '', 'due tests', 'completed', 'failure', 3,"
        " %(now)s FROM hub.core_repo WHERE full_name = %(name)s",
        {"id": seed.id(), "sha": SHA_A, "kind": kind, "now": seed.now, "name": REPO},
    )
    assert shown(desk) == [("check_run", "kept", 2)]


def test_a_commit_status_is_no_display_whoever_posted_it(desk: Desk, seed: Seed) -> None:
    status(seed, 1, "agent/light-checks", "dfx-agent[bot]")
    assert shown(desk) == []
    run(seed, 2, "agent/light-checks")  # beside such a status of a head from before ADR-3794
    assert shown(desk) == []


@pytest.mark.parametrize(
    "change",
    [
        "checks_through = seq + 1",
        "checks_since = 5",
        "rebuild_requested_at = now()",
        "clearing = true, clear_table = 'gh_pull', cleared_through = 0",
    ],
)
def test_a_mirror_that_is_not_whole_names_no_display(desk: Desk, seed: Seed, change: str) -> None:
    run(seed, 1, "due tests")
    position(seed, change)
    assert shown(desk) is None


@pytest.mark.parametrize(("seconds", "known"), [(5, True), (60, False)])
def test_a_projector_that_is_behind_names_no_display(desk: Desk, seed: Seed, seconds: int, known: bool) -> None:
    run(seed, 1, "due tests")
    seed.run(
        "INSERT INTO hub.github_delivery_raw (seq, delivery_id, hook_id, event, owner, headers, body, size, digest,"
        " received_at) SELECT p.seq + 1, 'late', gen_random_uuid(), 'check_run', %(owner)s, '{}', '{}'::bytea, 2,"
        " sha256('x'), %(at)s FROM hub.gh_position p WHERE p.name = 'projector'",
        {"owner": OWNER, "at": seed.now - timedelta(seconds=seconds)},
    )
    assert (shown(desk) is not None) is known


def test_an_unsettled_delivery_or_an_unknown_repository_names_no_display(desk: Desk, seed: Seed) -> None:
    run(seed, 1, "due tests")
    seed.run(
        "INSERT INTO hub.gh_sync_reason (id, kind, object_id, repository_id, cause, seq, opened_at, head_sha, owner)"
        " VALUES (%(id)s, 'check_run', 1, %(repo)s, 'tie', 1, %(now)s, %(sha)s, %(owner)s)",
        {"id": seed.id(), "repo": GITHUB_ID, "now": seed.now, "sha": SHA_A, "owner": OWNER},
    )
    assert shown(desk) is None
    seed.run("UPDATE hub.gh_sync_reason SET closed_at = opened_at, closed_seq = 2", {})
    assert shown(desk) == [("check_run", "due tests", 1)]
    seed.run("UPDATE hub.gh_repo SET full_name = 'dfxswiss/renamed'", {})
    assert shown(desk) is None


def test_more_entries_than_read_name_no_display(desk: Desk, seed: Seed, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(displays, "MAX_ROWS", 2)
    run(seed, 1, "due tests")
    run(seed, 2, "due tests")
    assert shown(desk) is not None
    run(seed, 3, "due tests")
    assert shown(desk) is None
