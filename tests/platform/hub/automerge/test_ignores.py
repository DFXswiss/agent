"""U-HUB-automerge: a pull request that ignores a row of the list of test runs longer than its base does
(`agent_hub.automerge.ignores`, ADR-3374) - each refusal, what is none, what the facts say then, and the plans of its
statements (ADR-1191: by key)."""

from __future__ import annotations

import asyncio
import base64
import hashlib
from collections.abc import Iterator
from contextlib import nullcontext
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any, ClassVar
from uuid import UUID

import psycopg
import pytest

from agent_hub.automerge import check_details, hubfacts, ignores, mergerules, unchanged
from agent_hub.automerge.hubfacts import Built, Checked
from agent_hub.automerge.rules import checks
from agent_hub.coordinator import machine, store
from agent_hub.db import pool
from agent_hub.pulls import list_entries
from agent_hub.pulls.github_app import GitHubAppError
from tests.platform.hub.automerge import test_hubfacts_requests as requests
from tests.platform.hub.conftest import uuid7
from tests.platform.hub.contexts.support import Checkpoints
from tests.platform.hub.records.test_store import HEAD, NUMBER, Explaining, Scene, make_scene

NOW = datetime(2026, 12, 27, 12, tzinfo=UTC)
REPO = "DFXswiss/agent"
FOLDER = "docs/platform/test-results"
ROW = "hub/tasks"
FAILED = ("2026-12-27T11:00:00Z", "1.000", "4", "fail")
SOON = "2026-12-29T12:00:00Z"
FILE = "20261227T110500Z-0011aabb.csv"
MARK = "0" * 8


@pytest.fixture
def scene(writer: psycopg.Connection[Any]) -> Iterator[Scene]:
    ignores.READ.clear()
    found = make_scene(writer)
    rule(writer, found)
    yield found
    ignores.READ.clear()


def rule(
    writer: psycopg.Connection[Any], scene: Scene, *, repo: str = REPO, base: str = "develop", on: bool = True
) -> None:
    """The merge rule of the repository and the base, as an admin stored it."""
    writer.execute(
        "INSERT INTO hub.core_merge_rule (org_id, repo, base, merge_after, pulls, repair_ignores, set_at)"
        " VALUES (%s, %s, %s, 'both', 'all', %s, %s) ON CONFLICT (org_id, repo, base) DO UPDATE"
        " SET repair_ignores = EXCLUDED.repair_ignores",
        (scene.org, repo.lower(), base, on, NOW),
    )


def entry(until: str = SOON, task: object = "", *, name: str = ROW, run: tuple[str, ...] = FAILED) -> str:
    return list_entries.text_of(list_entries.TESTS, MARK, {name: (*run, until)}, {name: str(task)})


def develop(writer: psycopg.Connection[Any], scene: Scene, until: datetime | None, name: str = ROW) -> None:
    """The row as `develop` has it, failed an hour before the run of the branch."""
    writer.execute(
        "INSERT INTO hub.core_list (org_id, repo_id, branch, list, path, seen_sha, seen_at) VALUES"
        " (%s, %s, 'develop', 'test-results', 'docs/platform/test-results.csv', %s, %s) ON CONFLICT DO NOTHING",
        (scene.org, scene.repo, "a" * 40, NOW),
    )
    writer.execute(
        "INSERT INTO hub.core_list_row (org_id, repo_id, branch, list, entry, state, at, duration, cores, result,"
        " ignored_until) VALUES (%s, %s, 'develop', 'test-results', %s, 'run', %s, 1, 4, 'fail', %s)",
        (scene.org, scene.repo, name, NOW - timedelta(hours=2), until),
    )


def task_of(writer: psycopg.Connection[Any], scene: Scene, state: str = "idle", org: UUID | None = None) -> UUID:
    task = uuid7()
    writer.execute(
        "INSERT INTO hub.task (id, org_id, wg_id, owner_id, state, created_at, state_at, last_activity_at, closed_at)"
        " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)",
        (task, org or scene.org, scene.wg, uuid7(), state, NOW, NOW, NOW, NOW if state == "closed" else None),
    )
    return task


def linked(writer: psycopg.Connection[Any], scene: Scene, *, role: str | None = "created") -> None:
    """The scene's task opened the pull request, or stands in its title (`role` None)."""
    writer.execute(
        "INSERT INTO hub.core_pull_task (id, org_id, repo_id, number, task_id, role, source, operation_id, at)"
        " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)",
        (uuid7(), scene.org, scene.repo, NUMBER, scene.task, role, "title" if role is None else "operation",
         None if role is None else uuid7(), NOW),
    )  # fmt: skip


def assigned(
    writer: psycopg.Connection[Any], scene: Scene, *, task: UUID | None = None, number: int | None = None
) -> None:
    writer.execute(
        "INSERT INTO hub.entry_repair (org_id, repo_id, list, entry, task_id, number, asking_task_id, operation_id,"
        " assigned_at) VALUES (%s, %s, 'test-results', %s, %s, %s, %s, %s, %s)",
        (scene.org, scene.repo, ROW, task, number, scene.task, uuid7(), NOW),
    )


def judge(connection: Any, scene: Scene, *texts: str) -> list[list[str]] | None:
    files = {f"20261227T11050{number}Z-0011aabb.csv": text for number, text in enumerate(texts)}
    return ignores.judge(connection, scene.org, scene.repo, NUMBER, base="develop", texts=files, now=NOW)


def test_an_open_task_of_another_session_may_be_named(writer: psycopg.Connection[Any], scene: Scene) -> None:
    linked(writer, scene)
    assert judge(writer, scene, entry(task=task_of(writer, scene))) == []


def test_a_time_without_a_task_is_refused(writer: psycopg.Connection[Any], scene: Scene) -> None:
    assert judge(writer, scene, entry()) == [[ROW, ignores.UNNAMED]]
    assert judge(writer, scene, entry(task="somebody")) == [[ROW, ignores.UNNAMED]]


@pytest.mark.parametrize(
    ("until", "found"), [("2026-12-30T12:00:00Z", []), ("2026-12-30T12:00:01Z", [ignores.TOO_FAR])]
)
def test_a_time_over_3_days_ahead_is_refused(
    writer: psycopg.Connection[Any], scene: Scene, until: str, found: list[str]
) -> None:
    text = entry(until, task_of(writer, scene))
    assert judge(writer, scene, text) == [[ROW, reason] for reason in found]


def test_an_overrun_of_a_red_run_needs_no_task_for_30_days(writer: psycopg.Connection[Any], scene: Scene) -> None:
    over = "506.2 ms: SELECT 1, 'pulls'"
    assert judge(writer, scene, entry("2027-01-26T12:00:00Z", over)) == []
    assert judge(writer, scene, entry("2027-01-26T12:00:01Z", over)) == [[ROW, ignores.TOO_FAR]]
    assert judge(writer, scene, entry(SOON, "500 ms: COMMIT")) == [[ROW, ignores.UNNAMED]]
    assert judge(writer, scene, entry(SOON, over, run=(*FAILED[:3], "pass"))) == [[ROW, ignores.UNNAMED]]
    task = task_of(writer, scene)  # a named task beside it is still judged
    assert judge(writer, scene, entry(SOON, over), entry(SOON, task, name="hub/new")) == []


def test_a_task_that_is_closed_missing_or_of_another_organization_is_refused(
    writer: psycopg.Connection[Any], scene: Scene
) -> None:
    for task in (task_of(writer, scene, "closed"), uuid7(), task_of(writer, scene, org=uuid7())):
        assert judge(writer, scene, entry(task=task)) == [[ROW, ignores.CLOSED]]


@pytest.mark.parametrize("role", ["created", None, "responsible"])
def test_the_own_task_is_refused_unless_it_repairs_the_row(
    writer: psycopg.Connection[Any], scene: Scene, role: str | None
) -> None:
    if role == "responsible":
        writer.execute("UPDATE hub.core_pull SET responsible_task = %s WHERE repo_id = %s", (scene.task, scene.repo))
    else:
        linked(writer, scene, role=role)
    text = entry(task=scene.task)
    assert judge(writer, scene, text) == [[ROW, ignores.OWN]]
    assigned(writer, scene, task=task_of(writer, scene))  # another task repairs it
    assert judge(writer, scene, text) == [[ROW, ignores.OWN]]
    writer.execute("UPDATE hub.entry_repair SET task_id = %s", (scene.task,))
    assert judge(writer, scene, text) == []
    writer.execute("UPDATE hub.entry_repair SET task_id = NULL, number = %s", (NUMBER,))
    assert judge(writer, scene, text) == []
    writer.execute("UPDATE hub.entry_repair SET number = %s", (NUMBER + 1,))
    assert judge(writer, scene, text) == [[ROW, ignores.OWN]]


def test_a_time_develop_has_is_judged_only_when_it_is_extended(writer: psycopg.Connection[Any], scene: Scene) -> None:
    """Times from before ADR-3374 stay, also when a new failure repeats them without a task."""
    old = datetime(2027, 1, 10, tzinfo=UTC)
    develop(writer, scene, old)
    assert judge(writer, scene, entry("2027-01-10T00:00:00Z")) is None
    assert judge(writer, scene, entry(SOON)) is None  # shorter
    assert judge(writer, scene, entry(list_entries.TAKEN_BACK)) is None
    assert judge(writer, scene, entry("")) is None
    assert judge(writer, scene, entry("2027-01-11T00:00:00Z")) == [[ROW, ignores.TOO_FAR]]
    writer.execute("UPDATE hub.core_list_row SET ignored_until = %s", (NOW + timedelta(hours=1),))
    assert judge(writer, scene, entry(SOON)) == [[ROW, ignores.UNNAMED]]
    writer.execute("UPDATE hub.core_list_row SET gone_at = %s", (NOW,))
    assert judge(writer, scene, entry(SOON)) == [[ROW, ignores.UNNAMED]]


def test_a_new_time_of_a_newer_run_is_judged_although_the_base_has_a_later_one(
    writer: psycopg.Connection[Any], scene: Scene
) -> None:
    """The time of the base may be for an overrun of the older run. Red on the old state: a closed task passed."""
    develop(writer, scene, datetime(2027, 1, 26, 12, tzinfo=UTC))
    closed = task_of(writer, scene, "closed")
    assert judge(writer, scene, entry(task=closed)) == [[ROW, ignores.CLOSED]]
    assert judge(writer, scene, entry(task=task_of(writer, scene))) == []


@pytest.mark.parametrize("until", [SOON, "2026-12-30T12:00:00Z"])
def test_a_task_in_place_of_an_overrun_of_the_same_run_is_judged(
    writer: psycopg.Connection[Any], scene: Scene, until: str
) -> None:
    """The same time as the base or a shorter one. Red on the old state: a closed task passed."""
    develop(writer, scene, datetime(2026, 12, 30, 12, tzinfo=UTC))
    linked(writer, scene)
    same = ("2026-12-27T10:00:00Z", *FAILED[1:])
    for task, found in (
        (task_of(writer, scene), []),
        (task_of(writer, scene, "closed"), [[ROW, ignores.CLOSED]]),
        (uuid7(), [[ROW, ignores.CLOSED]]),
        (scene.task, [[ROW, ignores.OWN]]),
    ):
        assert judge(writer, scene, entry(until, task, run=same)) == found
    assert judge(writer, scene, entry(until, run=same)) is None  # no reason, so `heavy test rows` alone judges it
    assert judge(writer, scene, entry(until, "506.2 ms: COMMIT", run=same)) is None
    spelled = entry(until, uuid7(), run=("2026-12-27T10:00:00+00:00", *FAILED[1:]))  # the same moment in another form
    assert judge(writer, scene, spelled) == [[ROW, ignores.CLOSED]]
    writer.execute("UPDATE hub.core_list_row SET ignored_until = %s", (datetime(2027, 1, 26, 12, tzinfo=UTC),))
    far = entry("2027-01-26T12:00:00Z", task_of(writer, scene, "closed"), run=same)
    assert judge(writer, scene, far) is None  # it takes the place of no overrun


def test_a_newer_run_with_the_time_of_the_base_is_judged_by_its_own_reason(
    writer: psycopg.Connection[Any], scene: Scene
) -> None:
    """Red on the old state: the same time to the second let a closed task and a far time through."""
    develop(writer, scene, datetime(2026, 12, 29, 12, tzinfo=UTC))
    assert judge(writer, scene, entry(task=task_of(writer, scene, "closed"))) == [[ROW, ignores.CLOSED]]
    assert judge(writer, scene, entry(task=task_of(writer, scene))) == []
    assert judge(writer, scene, entry()) is None  # it names none, and the time is the one the base has
    writer.execute("UPDATE hub.core_list_row SET ignored_until = %s", (datetime(2027, 1, 26, 12, tzinfo=UTC),))
    far = entry("2027-01-26T12:00:00Z", task_of(writer, scene))
    assert judge(writer, scene, far) == [[ROW, ignores.TOO_FAR]]
    assert judge(writer, scene, entry("2027-01-26T12:00:00Z", "506.2 ms: COMMIT")) == []


def test_an_overrun_of_an_older_run_hides_no_task_of_the_run_that_counts(
    writer: psycopg.Connection[Any], scene: Scene
) -> None:
    """Both runs have the same time. Red on the old state: the reason of the later file counted for either run."""
    older = entry(task="506.2 ms: COMMIT", run=("2026-12-27T10:30:00Z", *FAILED[1:]))
    for state, found in (("closed", [[ROW, ignores.CLOSED]]), ("idle", [])):
        assert judge(writer, scene, entry(task=task_of(writer, scene, state)), older) == found


def test_a_task_of_an_older_run_hides_no_task_of_the_run_that_counts(
    writer: psycopg.Connection[Any], scene: Scene
) -> None:
    """Red on the old state: the open task the later file names for the older run hid the closed one."""
    older = entry(task=task_of(writer, scene), run=("2026-12-27T10:30:00Z", *FAILED[1:]))
    assert judge(writer, scene, entry(task=task_of(writer, scene, "closed")), older) == [[ROW, ignores.CLOSED]]
    assert judge(writer, scene, entry(), older) == []  # the run that counts names none


def test_a_task_of_an_older_run_judges_no_row_of_the_base(writer: psycopg.Connection[Any], scene: Scene) -> None:
    """The base has a newer run with the same time. Red on the old state: the closed task held the pull request."""
    develop(writer, scene, datetime(2026, 12, 29, 12, tzinfo=UTC))
    closed = task_of(writer, scene, "closed")
    older = entry(task=closed, run=("2026-12-27T09:00:00Z", *FAILED[1:]))
    assert judge(writer, scene, older) is None
    same = entry(task=closed, run=("2026-12-27T10:00:00Z", *FAILED[1:]))
    assert judge(writer, scene, older, same) == [[ROW, ignores.CLOSED]]


@pytest.mark.parametrize("ends", [SOON, "2026-12-29T12:00:00+00:00"])
def test_the_task_of_the_run_that_counts_is_found_however_its_times_are_written(
    writer: psycopg.Connection[Any], scene: Scene, ends: str
) -> None:
    """The base failed at the time the entry writes in another form, and a later entry names a task for an older run.
    Red on the old state with the first form of the end: the task of the older run was judged in its place."""
    develop(writer, scene, datetime(2026, 12, 29, 12, tzinfo=UTC))
    for own, other, found in (("idle", "closed", []), ("closed", "idle", [[ROW, ignores.CLOSED]])):
        spelled = entry(ends, task_of(writer, scene, own), run=("2026-12-27T10:00:00+00:00", *FAILED[1:]))
        older = entry(task=task_of(writer, scene, other), run=("2026-12-27T09:00:00Z", *FAILED[1:]))
        assert judge(writer, scene, spelled, older) == found


def test_a_far_time_of_the_run_of_the_base_is_no_newer_run_in_another_form(
    writer: psycopg.Connection[Any], scene: Scene
) -> None:
    """The base has the run as a pass, so the failure of the entry stands. Red on the old state: the time the base has
    was judged as one of a newer run."""
    develop(writer, scene, datetime(2027, 1, 26, 12, tzinfo=UTC))
    writer.execute("UPDATE hub.core_list_row SET result = 'pass'")
    task = task_of(writer, scene)
    for ran in ("2026-12-27T10:00:00Z", "2026-12-27T10:00:00+00:00", "2026-12-27T11:00:00+01:00"):
        assert judge(writer, scene, entry("2027-01-26T12:00:00Z", task, run=(ran, *FAILED[1:]))) is None


def test_only_what_the_entries_say_together_counts(writer: psycopg.Connection[Any], scene: Scene) -> None:
    passed = ("2026-12-27T11:01:00Z", "1.000", "4", "pass")
    assert judge(writer, scene, entry(), entry("", run=passed)) is None  # a later pass took the time back
    assert judge(writer, scene, entry("2026-12-27T12:00:00Z")) is None  # it has come
    task = task_of(writer, scene)
    assert judge(writer, scene, entry(task=task), entry()) == []  # the first line named the task of the same time
    assert judge(writer, scene, entry(task=task), entry(name="hub/new")) == [["hub/new", ignores.UNNAMED]]


# ------------------------------------------------------------------------------------------------- the build


class Read:
    """The build's read: the pull request, its files and their blobs, or a failure of the blobs."""

    def __init__(self, *files: dict[str, Any], failure: str | None = None, **texts: str) -> None:
        self.files, self.failure, self.asked = list(files), failure, 0
        self.blobs = {hashlib.sha1(text.encode()).hexdigest(): text.encode() for text in texts.values()}

    async def get(self, path: str) -> Any:
        if "/git/blobs/" not in path:
            return {"changed_files": len(self.files)}
        self.asked += 1
        if self.failure is not None:
            raise GitHubAppError(self.failure)
        sha = path.rpartition("/")[2]
        raw = self.blobs[sha]
        return {"sha": sha, "size": len(raw), "encoding": "base64", "content": base64.b64encode(raw).decode()}

    async def items(self, _path: str, *, max_pages: int) -> list[Any]:
        assert max_pages
        return self.files


def added(text: str, name: str = FILE, **changes: Any) -> dict[str, Any]:
    sha = hashlib.sha1(text.encode()).hexdigest()
    return {"filename": f"{FOLDER}/{name}", "status": "added", "sha": sha, **changes}


def built(base: str = "develop", **facts: Any) -> Built:
    details: dict[str, Any] = {"not_started": [], "helpers": [], "time_limit": []}
    given = {check_details.KEY: details, "checks": "success", "red_checks": False, **facts}
    return Built(HEAD, base, given, Checked(True))


def run(
    monkeypatch: pytest.MonkeyPatch, writer: Any, scene: Scene, read: Read, before: Built, *, repo: str = REPO
) -> Built:
    monkeypatch.setattr(pool, "transaction", lambda _pool: nullcontext(writer))
    context, repairing = SimpleNamespace(pool=None), mergerules.repairing(writer, scene.org, repo)
    named: dict[str, Any] = {"org_id": scene.org, "repo_id": scene.repo, "now": NOW, "repairing": repairing}
    return asyncio.run(ignores.with_ignores(context, read, repo, NUMBER, before, **named))


def test_a_refused_row_is_a_failed_check_of_the_head(
    monkeypatch: pytest.MonkeyPatch, writer: psycopg.Connection[Any], scene: Scene
) -> None:
    text = entry()
    triage = {"stale": 1, "red": False, "checks": "success", "rerun": [[1, 2]], "going": True}
    read, before = Read(added(text), text=text), built(triage=triage)
    after = run(monkeypatch, writer, scene, read, before)
    assert after.facts[check_details.KEY][ignores.KEY] == [[ROW, ignores.UNNAMED]]
    assert (after.facts["checks"], after.facts["red_checks"]) == ("failure", True)
    assert after.facts["triage"] == {"stale": 1, "red": True, "checks": "failure", "rerun": [], "going": False}
    assert ignores.judged(after)
    assert before.facts["triage"] == triage  # the build itself is unchanged
    assert run(monkeypatch, writer, scene, read, before).facts == after.facts
    assert read.asked == 1  # the blob is read once


@pytest.mark.parametrize("rows_open", [False, True])
def test_a_refused_row_orders_its_repair_and_no_heavy_run(
    monkeypatch: pytest.MonkeyPatch, writer: psycopg.Connection[Any], scene: Scene, *, rows_open: bool
) -> None:
    """While `heavy test rows` is not green the light checks are read in `light_alone`. Red on the old state: they
    looked passed there, so the heavy runs were ordered for a head that needs another commit."""
    alone: dict[str, Any] = {checks.LIGHT_ALONE: {"red": False, "checks": "success"}} if rows_open else {}
    alone[checks.ROWS] = "open" if rows_open else "success"
    before = built(light_missing=False, **alone)
    text = entry()
    after = run(monkeypatch, writer, scene, Read(added(text), text=text), before)
    assert store.checks_of(after.facts) == "failure"
    assert store.checks_of(before.facts) == (machine.ROWS_OPEN if rows_open else "success")
    assert (checks.LIGHT_ALONE in after.facts) is rows_open
    assert after.facts[check_details.KEY][ignores.LIGHT_KEY] == {"red": False, "checks": "success"}
    ignores.READ.clear()
    unread = run(monkeypatch, writer, scene, Read(added(text), failure="invalid_answer", text=text), before)
    assert store.checks_of(unread.facts) == "pending"  # it holds the head and is no red check


def test_the_refused_rows_are_read_from_the_kept_facts_and_nothing_else_is_one() -> None:
    kept = [[ROW, ignores.OWN], [FILE, ignores.UNREAD], ["web", "another word"], ["alone"], "ab", None]
    assert ignores.refused(kept) == ((ROW, ignores.OWN),)
    others: tuple[Any, ...] = (None, [], "ab", {"a": 1}, 7)
    assert [ignores.refused(other) for other in others] == [()] * len(others)


def test_a_named_open_task_leaves_the_checks_as_they_are(
    monkeypatch: pytest.MonkeyPatch, writer: psycopg.Connection[Any], scene: Scene
) -> None:
    """The build is still never taken as unchanged, because the task may close."""
    task = task_of(writer, scene)
    text = entry(task=task)
    read = Read(added(text), text=text)
    after = run(monkeypatch, writer, scene, read, built())
    assert (after.facts["checks"], after.facts["red_checks"], ignores.judged(after)) == ("success", False, True)
    writer.execute("UPDATE hub.task SET state = 'closed', closed_at = %s WHERE id = %s", (NOW, task))
    later = run(monkeypatch, writer, scene, read, built())
    assert later.facts[check_details.KEY][ignores.KEY] == [[ROW, ignores.CLOSED]]


def test_what_changes_no_entry_is_left_as_it_is(
    monkeypatch: pytest.MonkeyPatch, writer: psycopg.Connection[Any], scene: Scene
) -> None:
    text, plain = entry(), entry("")
    for files, before, repo in (
        ([added(text)], built(), "DFXswiss/other"),
        ([added(text)], built("staging"), REPO),
        ([added(text, status="removed")], built(), REPO),
        ([added(text, "README.md")], built(), REPO),
        ([added(text, "below/" + FILE)], built(), REPO),
        ([added(plain)], built(), REPO),
        ([], built(), REPO),
    ):
        after = run(monkeypatch, writer, scene, Read(*files, text=text, plain=plain), before, repo=repo)
        assert after is before
        assert not ignores.judged(after)


def test_the_setting_of_the_repository_and_the_base_decides(
    monkeypatch: pytest.MonkeyPatch, writer: psycopg.Connection[Any], scene: Scene
) -> None:
    """Red on the old state: the repository and the base were constants of the code."""
    text = entry()
    before = built()
    rule(writer, scene, on=False)
    read = Read(added(text), text=text)
    assert run(monkeypatch, writer, scene, read, before) is before
    assert read.asked == 0
    rule(writer, scene, repo="example-org/other", base="next")
    other = {**added(text), "filename": f"docs/test-results/{FILE}"}  # where every other repository has its list
    after = run(monkeypatch, writer, scene, Read(other, text=text), built("next"), repo="Example-Org/other")
    assert after.facts[check_details.KEY][ignores.KEY] == [[ROW, ignores.UNNAMED]]
    assert run(monkeypatch, writer, scene, read, before, repo="example-org/other") is before
    writer.execute("UPDATE hub.core_merge_rule SET org_id = %s", (uuid7(),))  # another organization's
    assert run(monkeypatch, writer, scene, Read(added(text), text=text), before) is before


def test_a_build_judges_by_the_setting_it_began_with(writer: psycopg.Connection[Any], scene: Scene) -> None:
    """Review 2 of #3649. Red before: the setting was read again here, so a Ready compared another value than the one
    the build had judged by."""
    assert mergerules.repairing(writer, scene.org, REPO) == ("develop",)
    text, before = entry(), built()
    named: dict[str, Any] = {"org_id": scene.org, "repo_id": scene.repo, "now": NOW, "repairing": ()}
    read = Read(added(text), text=text)
    assert asyncio.run(ignores.with_ignores(None, read, REPO, NUMBER, before, **named)) is before


def test_a_newer_failure_of_the_change_does_not_hide_behind_its_overrun(
    monkeypatch: pytest.MonkeyPatch, writer: psycopg.Connection[Any], scene: Scene
) -> None:
    over = entry(task="506.2 ms: COMMIT")
    later = entry("", run=("2026-12-27T11:30:00Z", "1.000", "4", "fail"))
    second = FILE.replace("110500", "113500")
    for files, judged in (((added(over),), True), ((added(over), added(later, second)), False)):
        after = run(monkeypatch, writer, scene, Read(*files, over=over, later=later), built())
        assert (after.facts["checks"], ignores.judged(after)) == ("success", judged)


@pytest.mark.parametrize(
    ("name", "text", "failure"),
    [
        (FILE, "of another form\n", None),
        ("results.csv", entry(), None),
        ("20269999T999999Z-0011aabb.csv", entry(), None),
        (FILE, entry(name="a\x00b"), None),
        (FILE, entry(), "invalid_answer"),
    ],
)
def test_an_entry_that_does_not_read_holds_the_head_and_is_no_red_check(
    monkeypatch: pytest.MonkeyPatch,
    writer: psycopg.Connection[Any],
    scene: Scene,
    *,
    name: str,
    text: str,
    failure: str | None,
) -> None:
    read = Read(added(text, name), failure=failure, text=text)
    after = run(monkeypatch, writer, scene, read, built(triage={"red": False, "checks": "success"}))
    assert after.facts[check_details.KEY][ignores.KEY] == [[f"{FOLDER}/{name}", ignores.UNREAD]]
    assert (after.facts["checks"], after.facts["red_checks"]) == ("failure", False)
    assert after.facts["triage"] == {"red": False, "checks": "failure"}


def test_an_entry_that_never_reads_is_told_as_a_failure_in_the_end(
    monkeypatch: pytest.MonkeyPatch, writer: psycopg.Connection[Any], scene: Scene
) -> None:
    """The time is the one of `hubfacts.Doubt`, apart from that of the build; an entry that reads ends it."""
    text, over, ended = entry(), [False], list[str]()

    class Timed(Read):
        def doubted(self, head: str) -> bool:
            assert head == f"{REPO.lower()}@{HEAD.lower()}:ignored rows"
            return over[0]

        def decided(self, head: str) -> None:
            ended.append(head)

    lost = Timed(added(text), failure="unavailable", text=text)
    for passed in (False, True):
        over[0] = passed
        facts = run(monkeypatch, writer, scene, lost, built()).facts
        assert (facts["checks"], checks.UNREAD in facts, ended) == ("failure", not passed, [])
    run(monkeypatch, writer, scene, Timed(added(text), text=text), built())
    assert len(ended) == 1


def test_an_answer_that_is_not_the_named_blob_is_not_read(
    monkeypatch: pytest.MonkeyPatch, writer: psycopg.Connection[Any], scene: Scene
) -> None:
    """A changed file without a blob, and an answer with another SHA or size; the next build asks again."""
    text = entry()

    class Wrong(Read):
        changes: ClassVar[dict[str, Any]] = {}

        async def get(self, path: str) -> Any:
            answer = await super().get(path)
            return {**answer, **self.changes} if "/git/blobs/" in path else answer

    unread = [[f"{FOLDER}/{FILE}", ignores.UNREAD]]
    after = run(monkeypatch, writer, scene, Read(added(text, sha=None), text=text), built())
    assert after.facts[check_details.KEY][ignores.KEY] == unread
    for changes in ({"sha": "a" * 40}, {"size": 1}):
        read = Wrong(added(text), text=text)
        monkeypatch.setattr(Wrong, "changes", changes)
        assert run(monkeypatch, writer, scene, read, built()).facts[check_details.KEY][ignores.KEY] == unread
        assert not ignores.READ
    after = run(monkeypatch, writer, scene, Read(added(text), text=text), built())
    assert after.facts[check_details.KEY][ignores.KEY] == [[ROW, ignores.UNNAMED]]


def test_the_entries_read_longest_ago_are_forgotten_first(
    monkeypatch: pytest.MonkeyPatch, writer: psycopg.Connection[Any], scene: Scene
) -> None:
    monkeypatch.setattr(ignores, "READ_MAX", 2)
    one, two, three = (entry(name=name) for name in ("hub/one", "hub/two", "hub/three"))
    shas = [added(text)["sha"] for text in (one, two, three)]
    for text in (one, two, one, three):
        run(monkeypatch, writer, scene, Read(added(text), text=text), built())
    assert list(ignores.READ) == [shas[0], shas[2]]


def test_a_hold_of_the_budget_ends_the_build(
    monkeypatch: pytest.MonkeyPatch, writer: psycopg.Connection[Any], scene: Scene
) -> None:
    text = entry()
    with pytest.raises(GitHubAppError):
        run(monkeypatch, writer, scene, Read(added(text), failure="rate_limited", text=text), built())


def test_a_judged_build_is_never_taken_as_unchanged(monkeypatch: pytest.MonkeyPatch) -> None:
    kept: list[Any] = []
    monkeypatch.setattr(hubfacts, "_seen", lambda *_args, **_named: "seen")
    monkeypatch.setattr(hubfacts, "_drafted", lambda *_args: None)  # what a Ready carries keeps its build's time
    monkeypatch.setattr(unchanged.UNCHANGED, "keep", lambda _key, seen: kept.append(seen))
    job: Any = SimpleNamespace(pull=SimpleNamespace(repo_id=uuid7(), number=NUMBER))
    named: dict[str, Any] = {"finished": False, "used": hubfacts.Used()}
    for facts in (built(), ignores.with_reasons(built(), [])):
        hubfacts._remember(None, None, job, facts, [], **named)  # type: ignore[arg-type]
    assert kept == ["seen", None]


def test_the_build_of_the_facts_judges_the_entries(checkpoints: Checkpoints) -> None:
    """`hubfacts.build_due` over a real PostgreSQL: without its call of this module the check would stay unnoticed."""
    stored = requests.Desk(checkpoints)
    now = stored.context.clock().replace(microsecond=0)
    ran, until = (f"{now + timedelta(hours=hours):%Y-%m-%dT%H:%M:%SZ}" for hours in (-1, 24))
    text = entry(until, run=(ran, *FAILED[1:]))
    raw, sha = text.encode(), hashlib.sha1(text.encode()).hexdigest()
    file = f"{ignores.folder(requests.STORED)}/{now:{list_entries.STAMP}}-0011aabb.csv"
    changed = {**requests.FILE, "filename": file, "status": "added", "sha": sha}
    world = requests.world()
    world.lists[requests.FILES] = [changed]
    world.answers[requests.COMPARE] = {"status": "ahead", "files": [changed]}
    world.answers[f"/repos/{requests.REPO}/git/blobs/{sha}"] = {
        "sha": sha, "size": len(raw), "encoding": "base64", "content": base64.b64encode(raw).decode(),
    }  # fmt: skip
    stored.desk.execute(
        "INSERT INTO hub.core_merge_rule (org_id, repo, base, merge_after, pulls, repair_ignores, set_at)"
        " VALUES (%s, %s, %s, 'both', 'all', true, %s)",
        str(stored.desk.org),
        requests.STORED,
        requests.draft()["base"]["ref"],
        now,
    )
    _asked, facts = stored.build(requests.GitHub(world))
    assert facts[check_details.KEY][ignores.KEY] == [[ROW, ignores.UNNAMED]]
    assert (facts["checks"], facts["red_checks"]) == ("failure", True)


def test_the_number_of_days_is_the_one_of_the_script() -> None:
    scripts = Path(__file__).resolve().parents[4] / "scripts"
    for file, ahead in (("last_test_results.py", ignores.AHEAD), ("response_times.py", ignores.OVERRUN_AHEAD)):
        assert f"\nIGNORE_DAYS = {ahead.days}\n" in (scripts / file).read_text(encoding="utf-8")
    assert ignores.folder(REPO) == FOLDER
    assert ignores.folder("example-org/other") == "docs/test-results"


def test_every_statement_reads_by_key(
    writer: psycopg.Connection[Any], owner: psycopg.Connection[Any], scene: Scene
) -> None:
    linked(writer, scene)
    assigned(writer, scene, task=scene.task)
    develop(writer, scene, None)
    writer.execute(
        "INSERT INTO hub.core_list_row (org_id, repo_id, branch, list, entry, state) SELECT %s, %s, 'develop',"
        " 'test-results', 'run ' || n, 'never' FROM generate_series(1, 2000) AS n",
        (scene.org, scene.repo),
    )
    owner.execute("ANALYZE hub.core_list_row, hub.core_pull_task, hub.entry_repair, hub.task, hub.core_pull")
    with writer.transaction():
        writer.execute("SET LOCAL enable_seqscan = off")
        explaining: Any = Explaining(writer)
        assert judge(explaining, scene, entry(task=scene.task)) == []
    assert [query for query, _plan in explaining.plans] == [
        ignores.ROWS, ignores.OPEN, ignores.OWNED, ignores.ASSIGNED,
    ]  # fmt: skip
    with writer.transaction():
        writer.execute("SET LOCAL enable_seqscan = off")
        assert mergerules.repairing(explaining, scene.org, REPO) == ("develop",)
    assert explaining.plans[-1][0] == mergerules.REPAIRING
    for query, plan in explaining.plans:
        assert "Seq Scan" not in plan, (query, plan)
