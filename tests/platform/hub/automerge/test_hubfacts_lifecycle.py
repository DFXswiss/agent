"""The life of the hub's facts of auto-merge through the real path (ADR-1316 P5; Review 1 of #1325 at 1d76c921): a pass
of the hub's pull reader (`agent_hub.pulls.reader.Reader._pass`) builds the facts of a due pull request
(`hubfacts.build_due`), keeps them (`hubfacts.keep`: the row of `hub.core_pull_facts`, the merge commit's checks as
`hub.core_check` rows), and the decision of `POST /v1/device/pr-watch` takes them only while they are fresh
(`hubfacts.kept_many`, `hubfacts.fresh`): a review or check written after the build, an old build and a reader that
cannot read give no order until the next build.

A real PostgreSQL. GitHub is left out where its own tests cover it: the reader's reads of the pull requests
(`tests/platform/hub/pulls/test_pull_reader.py`) and the build's reads (`test_hubfacts_build.py`,
`test_hubfacts_device_parity.py`) and the read of what the base changed (`test_basestate.py`) are stand-ins here, so
the pass runs exactly the build loop, the keeping and the decision."""

from __future__ import annotations

import re
from dataclasses import replace
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import pytest

from agent_hub import features
from agent_hub.automerge import basestate, hubfacts, review_columns, visual_carry
from agent_hub.automerge import store as automerge_store
from agent_hub.automerge.conditions import Conditions
from agent_hub.automerge.rules import checks
from agent_hub.crypto.ids import uuid7
from agent_hub.features import OFF
from agent_hub.pulls import derive, handoff, leftovers
from agent_hub.pulls import reader as pull_reader
from agent_hub.pulls.github_app import GitHubAppError
from tests.platform.hub.automerge import support
from tests.platform.hub.automerge.test_decision import PASSING, merge_item, ready, setting
from tests.platform.hub.conftest import FIXED_NOW
from tests.platform.hub.contexts.support import Checkpoints
from tests.platform.hub.contexts.test_pr_links import TAG
from tests.platform.hub.contexts.test_pr_watch import report
from tests.platform.hub.tasks.support import audit_rows

HEAD = "a" * 40
"""The head of the link's pull request as the reader stored it (`support.core`)."""
MERGE = "c" * 40
"""GitHub's merge commit of the head."""
BUILT = {name: value for name, value in PASSING.items() if name not in support.LINK_ONLY}
"""The facts of a finished head as a build keeps them."""


class Scene:
    """The reader of the link's core repository: an App whose guard reads, the pass's own reads left out, and the
    build of each pass answering `builds` in turn (a `Built`, or an exception the build raises)."""

    def __init__(self, checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch) -> None:
        self.checkpoints = checkpoints
        self.desk = checkpoints.outbox.desk
        task, session, _identity = ready(checkpoints)
        self.repo = support.core(checkpoints, task, session, tag=TAG)
        self.builds: list[Any] = []
        self.built: list[tuple[str, int]] = []
        self.triaged: list[bool] = []
        self.verified: list[bool] = []
        guard = SimpleNamespace(
            paused_until=lambda _at: None,
            reconcile_seconds=lambda _at: 60,
            left_below=lambda _share, _at: False,
            state=lambda _at: "ok",  # what says whether the builds are held back (`hubfacts.slow`)
        )
        # one installation, so every repository reads with the same guard (`GitHubApp.guard_on`, #2938)
        app = SimpleNamespace(guard=guard, guard_on=lambda _repo: guard)
        self.reader = pull_reader.Reader(app)  # type: ignore[arg-type]
        # the carry-over of ADR-1468 and the base merge of ADR-1469 off: this suite reads no coordinator
        config = SimpleNamespace(features=OFF)
        self.context = SimpleNamespace(pool=self.desk.hub.pool, clock=self.desk.hub.clock, config=config)

        async def nothing(*_args: Any) -> None:
            return None

        # `fell_back` as `build_due` names it (ADR-1882 amendment of 2026-12-23); the build of the fake ignores it
        async def build(
            _read: Any,
            repo: str,
            number: int,
            *,
            protected: Any,
            now: Any,
            triage: bool = False,
            fell_back: bool = False,
            verified_rows: bool = False,
        ) -> hubfacts.Built:
            self.built.append((repo, number))
            self.verified.append(verified_rows)
            self.triaged.append(triage)
            found = self.builds.pop(0)
            if isinstance(found, Exception):
                raise found
            assert isinstance(found, hubfacts.Built), found
            # with the mark the hub's build adds while the switch `records_decide` is on (`review_columns.mark`)
            # and the state of the rows of the heavy runs, which every build names (ADR-3478)
            return replace(found, facts={checks.ROWS: "success", **found.facts, **review_columns.mark()})

        monkeypatch.setattr(pull_reader.Reader, "_reconcile_due", nothing)
        monkeypatch.setattr(pull_reader.Reader, "_read_queue", nothing)

        # what the base changed, which a build reads while the merge executor is on: the head contains its base
        async def state(*_args: Any) -> dict[str, Any]:
            return dict(support.UNMOVED)

        monkeypatch.setattr(hubfacts, "build", build)
        monkeypatch.setattr(basestate, "state", state)

    def run(self, *builds: Any) -> None:
        """One pass of the reader with these builds."""
        self.builds = list(builds)
        self.reader.loop.run_until_complete(self.reader._pass(self.context))

    def decided(self) -> dict[str, Any]:
        """The `auto_merge` of the hub's answer to a report of the link (the device sends only its attempt's
        outcome)."""
        status, body = report(self.checkpoints, merge_item(None))
        assert status == 200, body
        return dict(body["items"][0]["auto_merge"])

    def row(self) -> tuple[Any, ...]:
        [found] = self.desk.rows(
            "SELECT head_sha, checks_read, merge_sha, failure, facts IS NOT NULL FROM hub.core_pull_facts"
            " WHERE repo_id = %s",
            str(self.repo.id),
        )
        return tuple(found)

    def later(self, sql: str) -> None:
        """A write of the reader after the build's read: one second later than the row's newest time."""
        self.desk.execute(sql, str(self.repo.id))


def built(facts: dict[str, Any] | None = None, *, merge: Any = None, read: bool = True) -> hubfacts.Built:
    return hubfacts.Built(HEAD, "develop", dict(BUILT if facts is None else facts), hubfacts.Checked(read, merge))


@pytest.fixture
def scene(checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch) -> Scene:
    return Scene(checkpoints, monkeypatch)


def test_a_reader_pass_builds_keeps_and_the_decision_orders_on_the_kept_facts(scene: Scene) -> None:
    """Without facts the link waits; a pass builds and keeps them (the row, the merge commit's checks once as
    `hub.core_check` rows of its SHA), the next report orders the merge of exactly that head; a pass with nothing due
    builds nothing."""
    assert (scene.decided()["state"], scene.decided()["reason"]) == ("waiting", "not_read_yet")
    runs: list[dict[str, Any]] = [{"name": "e2e", "status": "completed", "conclusion": "success", "id": 5}]
    merge: tuple[str, list[dict[str, Any]], list[dict[str, Any]]] = (MERGE, runs, [])
    scene.run(built(merge=merge))
    assert scene.built == [("invented-org/invented-core", support.NUMBER)]
    assert scene.triaged == [False]  # no task of the pull request is in the working mode `coordinator` (ADR-1467)
    assert scene.row() == (HEAD, True, MERGE, None, True)
    assert scene.desk.rows(
        "SELECT kind, name, status, conclusion, github_id FROM hub.core_check WHERE head_sha = %s", MERGE
    ) == [("check_run", "e2e", "completed", "success", 5)]
    found = scene.decided()
    # every condition holds on exactly that head: for the hub's executor only (WP-29a, RG-04), not run here
    assert (found["state"], found["reason"], found["attempt"]) == ("waiting", "executor_unavailable", None), found
    scene.run()
    assert len(scene.built) == 1  # fresh: nothing due


@pytest.mark.parametrize("doubted", [40, 41])
def test_a_merge_commit_s_run_whose_app_contradicts_itself_replaces_no_other(scene: Scene, doubted: int) -> None:
    """Review 2 of #4535: of two runs of one name the build kept the newer alone, so the failure of 40 was in no row."""
    runs: list[dict[str, Any]] = [
        {"name": "build", "status": "completed", "conclusion": conclusion, "id": ident}
        | ({checks.APART: True} if ident == doubted else {})
        for ident, conclusion in ((40, "failure"), (41, "success"))
    ]
    scene.run(built(merge=(MERGE, runs, [])))
    assert scene.desk.rows(
        "SELECT github_id, conclusion FROM hub.core_check WHERE head_sha = %s ORDER BY github_id", MERGE
    ) == [(40, "failure"), (41, "success")]


def _run(ident: int, conclusion: str | None, *, apart: bool = False) -> dict[str, Any]:
    status = "in_progress" if conclusion is None else "completed"
    found = {"name": "build", "status": status, "conclusion": conclusion, "id": ident}
    return found | ({checks.APART: True} if apart else {})


@pytest.mark.parametrize(
    ("before", "after", "kept"),
    [
        # the proof comes with the end of the run, and it goes
        ([_run(41, None, apart=True)], [_run(41, "success")], [(41, "", "success")]),
        ([_run(41, None)], [_run(41, "success", apart=True)], [(41, "apart", "success")]),
        # an older run of the name stands or comes back beside it
        (
            [_run(40, "failure"), _run(41, None, apart=True)],
            [_run(40, "failure"), _run(41, "success")],
            [(41, "", "success")],
        ),
        (
            [_run(40, "failure"), _run(41, None)],
            [_run(40, "failure"), _run(41, "success", apart=True)],
            [(40, "", "failure"), (41, "apart", "success")],
        ),
        # a newer run came with the proof, and one that GitHub lists in place of the other
        (
            [_run(41, None, apart=True)],
            [_run(41, "failure"), _run(42, "success")],
            [(42, "", "success")],
        ),
        (
            [_run(41, None, apart=True)],
            [_run(42, "success", apart=True)],
            [(41, "apart", None), (42, "apart", "success")],
        ),
        # GitHub lists the latest run of a name alone, so a pass that displaces an unproven failure hides none
        (
            [_run(41, "failure", apart=True)],
            [_run(42, "success")],
            [(41, "apart", "failure"), (42, "", "success")],
        ),
        # GitHub's list and the hub's own row beside it name one run, only one of them the contradiction
        ([], [_run(41, "success"), _run(41, "success", apart=True)], [(41, "apart", "success")]),
    ],
)
def test_successive_builds_keep_one_row_of_a_merge_commit_s_run(
    scene: Scene, before: list[dict[str, Any]], after: list[dict[str, Any]], kept: list[tuple[int, str, str]]
) -> None:
    """Review 2 of #4560: a run whose App proved something only at its end stood in two rows, one of them unfinished
    for ever, and a link that names the check waited for it."""
    scene.run(built(merge=(MERGE, before, [])))
    scene.later("UPDATE hub.core_pull SET changed_at = changed_at + interval '1 second' WHERE repo_id = %s")
    scene.run(built(merge=(MERGE, after, [])))
    assert _kept_runs(scene) == kept


def _kept_runs(scene: Scene) -> list[tuple[int, str, str | None]]:
    return [
        (ident, "apart" if workflow == derive.apart(ident) else workflow, conclusion)
        for ident, workflow, conclusion in scene.desk.rows(
            "SELECT github_id, workflow, conclusion FROM hub.core_check WHERE head_sha = %s"
            " ORDER BY github_id, workflow",
            MERGE,
        )
    ]


@pytest.mark.parametrize("ident", [40, 41])
def test_a_build_leaves_the_mark_of_a_read_to_the_run_it_counted(scene: Scene, ident: int) -> None:
    """Review 1 of #5233: another run that takes the row takes no mark of it."""
    scene.run(built(merge=(MERGE, [_run(40, "success")], [])))
    scene.desk.execute(
        "UPDATE hub.core_check SET counted_at = %s, known_at = %s, paired_at = %s WHERE head_sha = %s",
        *[FIXED_NOW] * 3,
        MERGE,
    )
    _build(scene, _run(ident, "failure"))
    kept = FIXED_NOW if ident == 40 else None
    assert scene.desk.rows(
        "SELECT github_id, conclusion, counted_at, known_at, paired_at FROM hub.core_check WHERE head_sha = %s", MERGE
    ) == [(ident, "failure", kept, kept, kept)]


@pytest.mark.parametrize("apart", [True, False])
@pytest.mark.parametrize("seconds", [0, 1])
def test_a_build_says_nothing_of_a_run_written_after_it_began(scene: Scene, seconds: int, apart: bool) -> None:
    """Reviews of #4628: what GitHub listed before a delivery came says nothing of the row the delivery wrote, and the
    run gets no second one under the other key."""
    scene.desk.execute(
        "INSERT INTO hub.core_check (id, org_id, repo_id, head_sha, kind, workflow, name, status, github_id, read_at)"
        " SELECT gen_random_uuid(), org_id, id, %s, 'check_run', %s, 'build', 'in_progress', 41, %s"
        " FROM hub.core_repo WHERE id = %s",
        MERGE,
        derive.apart(41) if apart else "",
        FIXED_NOW + timedelta(seconds=seconds),
        str(scene.repo.id),
    )
    scene.run(built(merge=(MERGE, [_run(41, "success", apart=not apart)], [])))
    of_row, of_list = ("apart", "") if apart else ("", "apart")
    assert _kept_runs(scene) == [(41, of_row, None) if seconds else (41, of_list, "success")]


def test_a_build_keeps_a_failure_an_older_run_took_the_row_of(scene: Scene) -> None:
    """Review 2 of #4628: run 41 failed apart and proves its App now; while the build ran, the late pass of 40 took the
    row of the name. The build deleted the row of 41 and wrote it nowhere."""
    scene.run(built(merge=(MERGE, [_run(41, "failure", apart=True)], [])))
    scene.desk.execute(
        "INSERT INTO hub.core_check (id, org_id, repo_id, head_sha, kind, name, status, conclusion, github_id, read_at)"
        " SELECT gen_random_uuid(), org_id, id, %s, 'check_run', 'build', 'completed', 'success', 40, %s"
        " FROM hub.core_repo WHERE id = %s",
        MERGE,
        FIXED_NOW + timedelta(seconds=1),
        str(scene.repo.id),
    )
    scene.later("UPDATE hub.core_pull SET changed_at = changed_at + interval '1 second' WHERE repo_id = %s")
    scene.run(built(merge=(MERGE, [_run(41, "failure")], [])))
    assert _kept_runs(scene) == [(41, "", "failure")]


@pytest.mark.parametrize(
    ("after", "kept"),
    [
        (_run(42, "success"), [(41, "apart", "failure"), (42, "", "success")]),
        # GitHub opened the ended run again (Review 1 of #4628)
        (_run(41, None, apart=True), [(41, "apart", None)]),
    ],
)
def test_a_build_ends_a_run_that_is_listed_no_more_from_the_mirror(
    scene: Scene, after: dict[str, Any], kept: list[tuple[int, str, str]]
) -> None:
    """Review 2 of #4628: another run of the name displaced the unfinished run 41 from GitHub's list, and it failed."""
    scene.run(built(merge=(MERGE, [_run(41, None, apart=True)], [])))
    scene.desk.execute("UPDATE hub.core_repo SET github_id = COALESCE(github_id, 7) WHERE id = %s", str(scene.repo.id))
    scene.desk.execute(
        "INSERT INTO hub.gh_check_run (id, repository_id, head_sha, name, app_id, app_slug, status, conclusion,"
        " fact_digest, seq, as_of, written_at, source, owner) SELECT 41, github_id, %s, 'build', 777, 'dfx-agent',"
        " 'completed', 'failure', sha256('f'), 1, now(), now(), 'delivery', split_part(full_name, '/', 1)"
        " FROM hub.core_repo WHERE id = %s",
        MERGE,
        str(scene.repo.id),
    )
    scene.later("UPDATE hub.core_pull SET changed_at = changed_at + interval '1 second' WHERE repo_id = %s")
    scene.run(built(merge=(MERGE, [after], [])))
    assert _kept_runs(scene) == kept


def _mirrored(scene: Scene, ident: int, conclusion: str, slug: str) -> None:
    """The mirror holds the run `ident` as ended an hour before the builds."""
    scene.desk.execute("UPDATE hub.core_repo SET github_id = COALESCE(github_id, 7) WHERE id = %s", str(scene.repo.id))
    ended = FIXED_NOW - timedelta(hours=1)
    scene.desk.execute(
        "INSERT INTO hub.gh_check_run (id, repository_id, head_sha, name, app_id, app_slug, status, conclusion,"
        " fact_digest, seq, as_of, written_at, source, owner) SELECT %s, github_id, %s, 'build', 777, %s,"
        " 'completed', %s, sha256('f'), 1, %s, %s, 'delivery', split_part(full_name, '/', 1)"
        " FROM hub.core_repo WHERE id = %s",
        ident,
        MERGE,
        slug,
        conclusion,
        ended,
        ended,
        str(scene.repo.id),
    )


def _build(scene: Scene, *runs: dict[str, Any]) -> None:
    """The next build of the merge commit, whose list names `runs`."""
    scene.later("UPDATE hub.core_pull SET changed_at = changed_at + interval '1 second' WHERE repo_id = %s")
    scene.run(built(merge=(MERGE, list(runs), [])))


@pytest.mark.parametrize("seen", [True, False], ids=["the end in a row", "the end in the mirror alone"])
def test_a_run_a_build_saw_opened_again_ends_by_a_later_end_alone(scene: Scene, seen: bool) -> None:
    """Review 2 of #4628: run 41 had passed, the next build saw it opened again, and the one after it lists 42 in its
    place. The mirror's old end restored the pass."""
    _mirrored(scene, 41, "success", "dfx-agent")
    if seen:
        _build(scene, _run(41, "success", apart=True))
    _build(scene, _run(41, None, apart=True))
    for _ in range(2):
        _build(scene, _run(42, "success"))
        assert _kept_runs(scene) == [(41, "apart", None), (42, "", "success")]
    scene.desk.execute(
        "UPDATE hub.gh_check_run SET conclusion = 'failure', as_of = %s, written_at = %s",
        FIXED_NOW,
        FIXED_NOW + timedelta(seconds=1),
    )
    _build(scene, _run(42, "success"))
    assert _kept_runs(scene) == [(41, "apart", "failure"), (42, "", "success")]


def test_a_second_copy_of_an_end_before_the_start_ends_no_run_a_build_saw_opened_again(scene: Scene) -> None:
    """Review 1 of #4628: the end of run 41 lies an hour before its start, so the row's time has to lie after both."""
    began, ended = FIXED_NOW - timedelta(hours=1), FIXED_NOW - timedelta(hours=2)
    end = handoff.Check("check_run", MERGE, "build", "completed", "success", 41, began, ended, ended)
    [(org_id,)] = scene.desk.rows("SELECT org_id FROM hub.core_repo WHERE id = %s", str(scene.repo.id))
    repo = handoff.Repo(scene.repo.id, org_id, None, frozenset())
    with scene.desk.hub.pool.connection() as connection:
        assert handoff.write_check(connection, repo, end, FIXED_NOW - timedelta(minutes=1))
    _build(scene, _run(41, None))
    with scene.desk.hub.pool.connection() as connection:
        assert not handoff.write_check(connection, repo, end, FIXED_NOW + timedelta(seconds=9))
    assert _kept_runs(scene) == [(41, "", None)]


def test_a_reopened_run_of_a_build_whose_end_the_mirror_alone_holds_lies_after_its_start(scene: Scene) -> None:
    """Review 1 of #4865: the row held the start alone, after the end in the mirror, and got the start's time."""
    began, ended = FIXED_NOW - timedelta(minutes=30), FIXED_NOW - timedelta(hours=1)
    [(org_id,)] = scene.desk.rows("SELECT org_id FROM hub.core_repo WHERE id = %s", str(scene.repo.id))
    repo = handoff.Repo(scene.repo.id, org_id, None, frozenset())
    start = handoff.Check("check_run", MERGE, "build", "in_progress", None, 41, began, None, began)
    end = handoff.Check("check_run", MERGE, "build", "completed", "success", 41, began, ended, ended)
    with scene.desk.hub.pool.connection() as connection:
        assert handoff.write_check(connection, repo, start, FIXED_NOW - timedelta(minutes=1))
    _mirrored(scene, 41, "success", "vendor")
    written = []
    for _ in range(2):
        _build(scene, _run(41, None))
        written += scene.desk.rows("SELECT updated_at, read_at FROM hub.core_check WHERE github_id = 41")
    assert written[0] == written[1]
    with scene.desk.hub.pool.connection() as connection:
        assert not handoff.write_check(connection, repo, end, FIXED_NOW + timedelta(seconds=9))
    assert _kept_runs(scene) == [(41, "", None)]


def test_an_older_run_a_build_lists_takes_no_row_of_a_newer_failure(scene: Scene) -> None:
    """Review 1 of #4865: the mirror's end proved the failed 41, and the list named the older pass 40 alone."""
    _build(scene, _run(41, None, apart=True))
    _mirrored(scene, 41, "failure", "vendor")
    late = FIXED_NOW + timedelta(seconds=1)
    scene.desk.execute("UPDATE hub.gh_check_run SET as_of = %s, written_at = %s", FIXED_NOW, late)
    for _ in range(2):
        _build(scene, _run(40, "success"))
        assert _kept_runs(scene) == [(41, "", "failure")]
    _build(scene, _run(42, "success"))
    assert _kept_runs(scene) == [(42, "", "success")]


def test_a_build_names_a_run_as_its_end_in_the_mirror_does(scene: Scene) -> None:
    """Review 2 of #4628: run 41 began as `lint` and failed as the hub's verdict `agent/ci`; its old name made it a
    display, so the build took the failure away."""
    _build(scene, _run(41, None, apart=True) | {"name": "lint"})
    _mirrored(scene, 41, "failure", "dfx-agent")
    scene.desk.execute(
        "UPDATE hub.gh_check_run SET name = 'agent/ci', app_id = 6080269, as_of = %s, written_at = %s",
        FIXED_NOW,
        FIXED_NOW + timedelta(seconds=1),
    )
    _build(scene, _run(42, "success", apart=True))
    assert _kept_runs(scene) == [(41, "", "failure"), (42, "apart", "success")]
    assert scene.desk.rows("SELECT name FROM hub.core_check WHERE github_id = 41") == [("agent/ci",)]


@pytest.mark.parametrize("apart", [True, False])
def test_a_build_keeps_one_row_of_a_renamed_run(scene: Scene, apart: bool) -> None:
    """Review 2 of #4628: the row of the old name stood unfinished beside the new one."""
    _build(scene, _run(41, None, apart=apart) | {"name": "lint"})
    _build(scene, _run(41, "success", apart=apart))
    assert _kept_runs(scene) == [(41, "apart" if apart else "", "success")]


@pytest.mark.parametrize("change", ["apart", "renamed"])
def test_a_build_brings_back_the_run_that_one_had_replaced(scene: Scene, change: str) -> None:
    """Review 1 of #4628: run 41 leaves the row it had taken from the failure of 40, which stood nowhere then. GitHub
    lists 41 alone; the start of 40 that comes late takes nothing back."""
    _mirrored(scene, 40, "failure", "vendor")
    _build(scene, _run(41, "success"))
    assert _kept_runs(scene) == [(41, "", "success")]
    _build(scene, _run(41, "success", apart=True) if change == "apart" else _run(41, "success") | {"name": "lint"})
    kept = [(40, "", "failure"), (41, "apart" if change == "apart" else "", "success")]
    assert _kept_runs(scene) == kept
    began = FIXED_NOW - timedelta(hours=2)
    late = handoff.Check("check_run", MERGE, "build", "in_progress", None, 40, began, None, began)
    with scene.desk.hub.pool.connection() as connection:
        [(org_id,)] = connection.execute("SELECT org_id FROM hub.core_repo WHERE id = %s", (scene.repo.id,)).fetchall()
        repo = handoff.Repo(scene.repo.id, org_id, None, frozenset())
        assert not handoff.write_check(connection, repo, late, FIXED_NOW + timedelta(seconds=9))
    assert _kept_runs(scene) == kept


def test_a_build_brings_no_run_back_where_github_lists_a_proven_one_of_the_name(scene: Scene) -> None:
    _mirrored(scene, 40, "failure", "vendor")
    _build(scene, _run(41, "success"))
    _build(scene, _run(41, "success", apart=True), _run(42, "success"))
    assert _kept_runs(scene) == [(41, "apart", "success"), (42, "", "success")]


def test_a_build_writes_no_older_run_over_a_row_written_after_it_began(scene: Scene) -> None:
    """Review 2 of #4628: GitHub's list named the pass of 40, and the failure of 41 came while the build ran."""
    scene.desk.execute(
        "INSERT INTO hub.core_check (id, org_id, repo_id, head_sha, kind, name, status, conclusion, github_id, read_at)"
        " SELECT gen_random_uuid(), org_id, id, %s, 'check_run', 'build', 'completed', 'failure', 41, %s"
        " FROM hub.core_repo WHERE id = %s",
        MERGE,
        FIXED_NOW + timedelta(seconds=1),
        str(scene.repo.id),
    )
    scene.run(built(merge=(MERGE, [_run(40, "success")], [])))
    assert _kept_runs(scene) == [(41, "", "failure")]


@pytest.mark.parametrize("doubted", [False, True])
def test_a_build_ends_the_two_rows_an_earlier_version_left_of_one_run(scene: Scene, doubted: bool) -> None:
    """The rows as #4560 left them: the unfinished one is taken back, with a copy in the history, and no other run's."""
    scene.run(built(merge=(MERGE, [_run(41, "success", apart=True)], [])))
    scene.desk.execute(
        "INSERT INTO hub.core_check (id, org_id, repo_id, head_sha, kind, name, status, github_id, read_at)"
        " SELECT gen_random_uuid(), org_id, id, %s, 'check_run', name, 'in_progress', ident, %s"
        " FROM hub.core_repo, (VALUES ('build', 41), ('lint', 7)) AS v(name, ident) WHERE id = %s",
        MERGE,
        FIXED_NOW,
        str(scene.repo.id),
    )
    scene.later("UPDATE hub.core_pull SET changed_at = changed_at + interval '1 second' WHERE repo_id = %s")
    scene.run(built(merge=(MERGE, [_run(41, "success", apart=doubted)], [])))
    assert _kept_runs(scene) == [(7, "", None), (41, "apart" if doubted else "", "success")]
    removed = scene.desk.rows(
        "SELECT old_values->>'github_id' FROM hub.row_history WHERE table_name = 'core_check' AND op = 'delete'"
    )
    assert removed == [("41",)]


REVIEWED = (
    "UPDATE hub.core_pull SET review1_result = 'no_defect', review1_on_head = true, review2_result = 'no_defect',"
    " review2_on_head = true WHERE repo_id = %s"
)
"""The review columns of a clean Review 1 and Review 2 of the head, as review records set them (no change of the
facts' freshness: the row's `read_at` stays)."""
RECORDS = (
    "WITH p AS (SELECT org_id, repo_id, number, head_sha FROM hub.core_pull WHERE repo_id = %s),"
    " r AS (INSERT INTO hub.pull_record (id, org_id, wg_id, repo_id, number, kind, head_sha, session_id, task_id, at,"
    " run, passes, models, blockers, todos, hints) SELECT gen_random_uuid(), p.org_id, gen_random_uuid(), p.repo_id,"
    " p.number, 'review', p.head_sha, gen_random_uuid(), gen_random_uuid(), now(), k.run, 1, ARRAY['model-one'], 0,"
    " 0, 0 FROM p CROSS JOIN (VALUES (1::smallint), (2::smallint)) k(run)"
    " RETURNING id, org_id, repo_id, number, head_sha, run)"
    " INSERT INTO hub.core_review (id, org_id, repo_id, number, record_id, run, head_sha, result, defects, model,"
    " model_read, author, at, read_at, blocks_merge) SELECT gen_random_uuid(), r.org_id, r.repo_id, r.number, r.id,"
    " r.run, r.head_sha, 'no_defect', 0, CASE WHEN r.run = 2 THEN 'model-one' END, true, 'dev-one', now(), now(),"
    " CASE WHEN r.run = 2 THEN false END FROM r"
)
"""The review records of a clean Review 1 and Review 2 of the head with their review rows, as
`records.store.decide_review` writes them: only with them does a run of the review columns count while the switch is
on (`review_columns.COLUMNS`). Written before the build, whose kept facts are then fresh."""


@pytest.mark.parametrize(
    ("records", "commented", "recorded", "reason"),
    [
        (False, True, None, "executor_unavailable"),  # off: the comments the build parsed decide, as before
        (False, False, RECORDS, "review1"),  # off: the review columns decide nothing
        (True, True, None, "review1"),  # on: a comment without a record counts for nothing
        (True, False, RECORDS, "executor_unavailable"),  # on: the record decides without a comment
        # on: columns the reader counted from comments before the switch, without a record of the head, count for
        # nothing (Review 2 of #2296, defect 1)
        (True, True, "", "review1"),
    ],
    ids=["off-comment", "off-record", "on-comment", "on-record", "on-columns-without-record"],
)
def test_with_records_the_links_decision_takes_the_reviews_of_the_review_columns(
    scene: Scene, monkeypatch: pytest.MonkeyPatch, *, records: bool, commented: bool, recorded: str | None, reason: str
) -> None:
    """Switch `records_decide` (docs/platform/pull-request-records.md, "The record decides"): auto-merge's decision of a
    task link (`automerge.store._decided`) takes Review 1 and Review 2 of a pull request of a listed coordinated
    repository from its review columns (`hubfacts.facts_of` with `records`, `review_columns`) while a record of the
    head carries them, never from the comments the kept facts were built from; off, everything is as before.
    `recorded`: None writes no review columns, else the columns and this statement (empty: no record). The pass keeps
    the facts as a build of the switch's state keeps them (`Scene`, `review_columns.mark`)."""
    monkeypatch.setattr(review_columns, "_BOUND", [records])
    facts = BUILT if commented else {**BUILT, "review1": "missing", "review2": "missing"}
    if recorded is not None:
        scene.desk.execute(REVIEWED, str(scene.repo.id))
        if recorded:
            scene.desk.execute(recorded, str(scene.repo.id))
    scene.run(built(facts))
    found = scene.decided()
    assert (found["state"], found["reason"], found["attempt"]) == ("waiting", reason, None), found


def test_with_records_facts_a_build_without_the_switch_kept_wait_for_the_next_build(
    scene: Scene, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`hubfacts.kept_many` with the switch on (`review_columns.comment_decided`): facts a build of the switch off kept
    (without its mark), with no draft hold beside a Review 1 a comment gave, are not fresh even beside the records of
    the head - the link waits for the facts of the next build (`not_read_yet`)."""
    scene.desk.execute(REVIEWED, str(scene.repo.id))
    scene.desk.execute(RECORDS, str(scene.repo.id))
    monkeypatch.setattr(review_columns, "_BOUND", [False])
    scene.run(built(BUILT))
    [(kept,)] = scene.desk.rows("SELECT facts FROM hub.core_pull_facts WHERE repo_id = %s", str(scene.repo.id))
    assert review_columns.BUILT not in kept
    monkeypatch.setattr(review_columns, "_BOUND", [True])
    found = scene.decided()
    assert (found["state"], found["reason"], found["attempt"]) == ("waiting", "not_read_yet", None), found


@pytest.mark.parametrize(
    "scope",
    [
        "UPDATE hub.core_repo SET coordinated = false WHERE id = %s",
        "UPDATE hub.core_repo SET unlisted_at = now() WHERE id = %s",
    ],
    ids=["overview-only", "unlisted"],
)
def test_with_records_no_build_runs_for_a_repository_out_of_scope(
    scene: Scene, monkeypatch: pytest.MonkeyPatch, scope: str
) -> None:
    """D4 of Review 1 at 3ff319f8: the facts build applies the switch (the class owed to the records, the hold kept with
    its time, the mark) only where the decision takes the records, because a pass builds only the pull requests of a
    listed, coordinated repository (`hubfacts.due`, the expression of `Kept.in_scope`): out of scope nothing is built
    with the switch on, so no build of the switch replaces what the comments decided there."""
    monkeypatch.setattr(review_columns, "_BOUND", [True])
    scene.desk.execute(scope, str(scene.repo.id))
    scene.run(built())
    assert scene.built == []
    assert scene.desk.rows("SELECT 1 FROM hub.core_pull_facts WHERE repo_id = %s", str(scene.repo.id)) == []


@pytest.mark.parametrize("records", [False, True], ids=["off", "on"])
def test_with_records_no_start_of_the_ci_gate_is_ordered(
    scene: Scene, monkeypatch: pytest.MonkeyPatch, *, records: bool
) -> None:
    """Switch `records_decide` (docs/platform/pull-request-records.md, the inventory entry of auto-merge's start of the
    gate): a head with a clean Review 1 and no run of a required light workflow. Off, the hub orders the device to start
    the CI gate once per head, as before (`test_decision`); on, it orders none and spends nothing of the head
    (`dispatched` stays empty, no audit `dispatched`): the gate reads the Review 1 comment and would start nothing, and
    the hub's flow starts the light checks on the Review 1 record (`agent_hub.prflow.plan.record_dispatch`)."""
    monkeypatch.setattr(review_columns, "_BOUND", [records])
    scene.desk.execute(REVIEWED, str(scene.repo.id))
    scene.desk.execute(RECORDS, str(scene.repo.id))
    scene.run(built({**BUILT, "checks": "pending", "light_missing": True}))
    found = scene.decided()
    assert (found["state"], found["reason"], found["attempt"]) == ("waiting", "checks", None), found
    if records:
        assert found["dispatch"] is None
    else:
        assert found["dispatch"]["workflow"] == "ci-after-review-1.yml"
    [(dispatched,)] = scene.desk.rows("SELECT dispatched FROM hub.auto_merge_state")
    assert (dispatched is None) is records
    events = [row[3]["event"] for row in audit_rows(scene.desk, automerge_store.AUDIT)]
    assert ("dispatched" in events) is not records


VISUAL = (
    "INSERT INTO hub.pull_record (id, org_id, wg_id, repo_id, number, kind, head_sha, session_id, task_id, at,"
    " visual_base_sha, visual_result, visual_defects, visual_files, visual_digest) SELECT gen_random_uuid(), org_id,"
    " gen_random_uuid(), repo_id, number, 'visual_review', head_sha, gen_random_uuid(), gen_random_uuid(), now(),"
    " repeat('b', 40), 'approved', 0, 2, repeat('e', 64) FROM hub.core_pull WHERE repo_id = %s"
)
"""A visual review record of the head against the reviewed head `b...b`, as `records.store.insert_visual` writes it."""


@pytest.mark.parametrize(
    ("decide", "kind", "carried"),
    [(True, True, True), (True, False, False), (False, True, False)],
    ids=["both-on", "kind-off", "decide-off"],
)
def test_the_pass_gives_the_build_the_visual_records_of_its_head_only_while_both_switches_are_on(
    scene: Scene, monkeypatch: pytest.MonkeyPatch, *, decide: bool, kind: bool, carried: bool
) -> None:
    """`hubfacts.build_due` (docs/platform/pull-request-records.md, "The visual review as a record"): while
    `records_decide` and `pull_records_visual_review` are on it reads the visual records of the due heads in one
    statement (`records.store.visual_of_heads`) and gives each build those of its head (`visual_carry.with_carry`),
    whose fact the kept row holds; with either off the build gets none."""
    monkeypatch.setattr(review_columns, "_BOUND", [decide])
    switches = frozenset({features.PULL_RECORDS_VISUAL_REVIEW}) if kind else frozenset()
    scene.context.config = SimpleNamespace(features=features.Switches("dev", switches))
    scene.desk.execute(VISUAL, str(scene.repo.id))
    given: list[list[tuple[str, str]]] = []

    async def build(*_args: Any, **_kwargs: Any) -> hubfacts.Built:
        return replace(built(), facts={checks.ROWS: "success", **built().facts})  # as every build names it (ADR-3478)

    async def with_carry(_read: Any, _repo: str, _number: int, found: hubfacts.Built, records: Any) -> hubfacts.Built:
        given.append([(record.head, record.visual.base) for record in records])
        if not records:
            return found
        return replace(found, facts={**found.facts, visual_carry.KEY: [{"base": "b" * 40, "record": "r"}]})

    monkeypatch.setattr(hubfacts, "build", build)
    monkeypatch.setattr(visual_carry, "with_carry", with_carry)
    scene.run()
    assert given == ([[(HEAD, "b" * 40)]] if carried else [[]])
    [(facts,)] = scene.desk.rows("SELECT facts FROM hub.core_pull_facts WHERE repo_id = %s", str(scene.repo.id))
    assert (visual_carry.KEY in facts) is carried


@pytest.mark.parametrize(
    "change",
    [
        # GitHub's review decision: a review that requests changes
        "UPDATE hub.core_pull SET review_decision = 'CHANGES_REQUESTED', read_at = changed_at + interval '1 second'"
        " WHERE repo_id = %s",
        # a red check of the head (a named check, the guard's status)
        "INSERT INTO hub.core_check (id, org_id, repo_id, head_sha, kind, name, status, conclusion, github_id, read_at)"
        " SELECT gen_random_uuid(), org_id, repo_id, head_sha, 'status', 'agent/approval', 'completed', 'failure', 9,"
        " changed_at + interval '1 second' FROM hub.core_pull WHERE repo_id = %s",
        # an A38 review comment
        "INSERT INTO hub.core_review (id, org_id, repo_id, number, comment_id, run, head_sha, result, defects, author,"
        " at, read_at) SELECT gen_random_uuid(), org_id, repo_id, number, 501, 2, head_sha, 'defects', 1, 'dev-two',"
        " now(), changed_at + interval '1 second' FROM hub.core_pull WHERE repo_id = %s",
    ],
    ids=["review-decision", "check", "review-comment"],
)
def test_a_change_written_after_the_build_gives_no_order_until_the_facts_are_built_again(
    scene: Scene, change: str
) -> None:
    """Review 1 of #1325, defect 1: the reader recorded a change of the pull request, its checks or its review
    comments after the build's read (`hub.core_pull.changed_at`): the kept facts are stale, so the link waits without
    an order; the next pass builds them again (due), and the decision follows the new facts."""
    scene.run(built())
    scene.later(change)
    found = scene.decided()
    assert (found["state"], found["reason"], found["attempt"]) == ("waiting", "not_read_yet", None)
    scene.run(built({**BUILT, "changes_requested": True}))
    assert len(scene.built) == 2
    found = scene.decided()
    assert (found["state"], found["reason"], found["attempt"]) == ("waiting", "changes_requested", None)


def test_a_link_held_by_its_checks_waits_only_for_the_executor_once_a_change_of_a_check_gives_green_facts(
    scene: Scene,
) -> None:
    """ADR-3826: a head decided `waiting`/`checks` (a migration without the line of the database change notice) is no
    longer held by its checks once a change of a check made the facts due and the next pass kept green ones: without
    the merge executor of these scenes it waits `executor_unavailable`, which every passing head does here. The order
    itself with an executor and a real build: `test_hubfacts_notice_order`."""
    red = {**BUILT, "checks": "failure", "red_checks": True}
    scene.run(built(red))
    assert (scene.decided()["state"], scene.decided()["reason"]) == ("waiting", "checks")
    # the checks turned green: a change of a check makes the facts due, the next pass keeps green ones
    scene.later("UPDATE hub.core_pull SET changed_at = changed_at + interval '1 second' WHERE repo_id = %s")
    scene.run(built())
    found = scene.decided()
    assert (found["state"], found["reason"], found["attempt"]) == ("waiting", "executor_unavailable", None), found


def test_an_edit_of_the_text_makes_the_kept_facts_stale_and_the_next_green_build_waits_only_for_the_executor(
    scene: Scene,
) -> None:
    """ADR-3826: the hub keeps no text of a pull request; an edit of it is GitHub's newer `updated_at` of the pull
    request, which the reader writes (`handoff.write_pull`), and that moves `hub.core_pull.changed_at`. So the facts
    judged on the old text are stale (`not_read_yet`), and after the next build the link is no longer held by its
    checks: it waits `executor_unavailable`, as without the merge executor of these scenes every passing head does."""
    scene.run(built({**BUILT, "checks": "failure", "red_checks": True}))
    assert scene.decided()["reason"] == "checks"
    [(before,)] = scene.desk.rows("SELECT changed_at FROM hub.core_pull WHERE repo_id = %s", str(scene.repo.id))
    scene.later(
        "UPDATE hub.core_pull SET updated_at = COALESCE(updated_at, changed_at) + interval '1 minute',"
        " read_at = changed_at + interval '1 second' WHERE repo_id = %s"
    )
    [(after,)] = scene.desk.rows("SELECT changed_at FROM hub.core_pull WHERE repo_id = %s", str(scene.repo.id))
    assert after > before
    found = scene.decided()
    assert (found["state"], found["reason"], found["attempt"]) == ("waiting", "not_read_yet", None)
    scene.run(built())
    assert len(scene.built) == 2
    found = scene.decided()
    assert (found["state"], found["reason"], found["attempt"]) == ("waiting", "executor_unavailable", None), found


def test_a_build_moves_the_time_of_a_merge_commit_check_only_when_the_check_changed(scene: Scene) -> None:
    """A second build with the same checks of GitHub's merge commit leaves their rows as they are; one whose check
    changed moves that row alone (red on the old state: every build wrote every row's `read_at` anew, so the merge
    conditions took an unchanged red check for one that changed after the decision)."""

    def build(*conclusions: str) -> dict[str, Any]:
        runs: list[dict[str, Any]] = [
            {"name": name, "status": "completed", "conclusion": conclusion, "id": ident}
            for ident, (name, conclusion) in enumerate(zip(("e2e", "unit"), conclusions, strict=True), start=5)
        ]
        scene.run(built(merge=(MERGE, runs, [])))
        return dict(scene.desk.rows("SELECT name, read_at FROM hub.core_check WHERE head_sha = %s", MERGE))

    assert build("failure", "success") == {"e2e": FIXED_NOW, "unit": FIXED_NOW}
    earlier = FIXED_NOW - timedelta(hours=1)
    scene.desk.execute("UPDATE hub.core_check SET read_at = %s WHERE head_sha = %s", earlier, MERGE)
    again = "UPDATE hub.core_pull SET changed_at = changed_at + interval '1 second' WHERE repo_id = %s"
    scene.later(again)
    assert build("failure", "success") == {"e2e": earlier, "unit": earlier}
    scene.later(again)
    assert build("success", "success") == {"e2e": FIXED_NOW, "unit": earlier}
    assert len(scene.built) == 3


def test_a_reconciliation_that_changes_nothing_keeps_the_facts_fresh(scene: Scene) -> None:
    """The reader's time of the row moves with every reconciliation (`read_at`); only a change makes the facts
    stale - a rewrite of the same values orders the merge as before and builds nothing."""
    scene.later(
        "INSERT INTO hub.core_check (id, org_id, repo_id, head_sha, kind, name, status, conclusion, github_id, read_at)"
        " SELECT gen_random_uuid(), org_id, repo_id, head_sha, 'check_run', 'lint', 'completed', 'success', 3, read_at"
        " FROM hub.core_pull WHERE repo_id = %s"
    )
    scene.run(built())
    scene.later("UPDATE hub.core_pull SET read_at = read_at + interval '5 seconds' WHERE repo_id = %s")
    scene.later(
        "UPDATE hub.core_check SET read_at = read_at + interval '9 seconds', conclusion = 'success' WHERE repo_id = %s"
        " AND name = 'lint'"
    )
    found = scene.decided()
    assert (found["state"], found["reason"]) == ("waiting", "executor_unavailable"), found
    scene.run()
    assert len(scene.built) == 1


def test_an_old_build_gives_no_order_and_a_held_reader_is_named(scene: Scene) -> None:
    """A build older than `MAX_AGE_S` (GitHub's merge commit and workflow runs may have changed) is not decided on; the
    reader's guard holds every read meanwhile: the link waits `read_throttled`, never on the old facts."""
    scene.run(built())
    scene.desk.hub.clock.advance(hubfacts.MAX_AGE_S + 1)
    found = scene.decided()
    assert (found["state"], found["reason"], found["attempt"]) == ("waiting", "not_read_yet", None)
    scene.desk.execute(THROTTLED, str(scene.repo.id))
    found = scene.decided()
    assert (found["state"], found["reason"], found["attempt"]) == ("waiting", "read_throttled", None)


THROTTLED = (
    "UPDATE hub.core_repo SET reader = 'throttled', reconcile_seconds = NULL,"
    " reader_reset_at = now() + interval '1 hour' WHERE id = %s"
)
"""The reader's guard holds every read (`agent_hub.pulls.store.set_reader`)."""


def test_fresh_facts_are_not_decided_on_while_the_reader_cannot_read(scene: Scene) -> None:
    """A throttled reader cannot see a change of the pull request: even a fresh build is not decided on, and the
    reader's state is the reason."""
    scene.run(built())
    scene.desk.execute(THROTTLED, str(scene.repo.id))
    found = scene.decided()
    assert (found["state"], found["reason"], found["attempt"]) == ("waiting", "read_throttled", None)


def test_a_build_the_budget_holds_ends_the_pass_and_keeps_nothing(scene: Scene) -> None:
    """`hubfacts.build_due` raises a failure of the budget to the reader (`agent_hub.pulls.reader`, a held pass): no
    row is kept, the pass ends held, and the next pass builds the pull request."""
    scene.run(GitHubAppError("rate_limited", 403))
    assert scene.reader.was_held is True
    assert scene.desk.rows("SELECT 1 FROM hub.core_pull_facts") == []
    assert scene.decided()["reason"] == "not_read_yet"
    scene.run(built())
    assert (scene.decided()["state"], scene.decided()["reason"]) == ("waiting", "executor_unavailable")


def test_a_failed_build_is_kept_and_named_and_any_other_failure_of_the_pass_is_raised(
    scene: Scene, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A build that fails for another cause keeps its code (`hubfacts.keep`), and the decision names it; facts of an
    earlier build of the same head are not decided on beside it. A failure of the reader's App that is no hold ends the
    pass with the error."""
    scene.run(built())
    scene.desk.hub.clock.advance(hubfacts.REBUILD_S + 1)
    scene.run(GitHubAppError("unavailable", 502))
    assert scene.row() == (HEAD, True, None, "unavailable", True)
    found = scene.decided()
    assert (found["state"], found["reason"], found["attempt"]) == ("waiting", "read_failed", None)

    async def broken(*_args: Any, **_kwargs: Any) -> int:
        raise GitHubAppError("unavailable", 502)

    monkeypatch.setattr(hubfacts, "build_due", broken)
    with pytest.raises(GitHubAppError, match="unavailable"):
        scene.run()


def test_the_urgent_builds_come_before_the_reconciliation_and_the_queued_reads(
    scene: Scene, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Incident of 2026-12-22: the builds came after the reconciliation and up to 100 queued reads of each pass, so a
    finished pull request waited behind them. Red on the old state: no urgent build, the first step is the
    reconciliation."""
    calls: list[str] = []

    async def build_due(_context: Any, _app: Any, _org_of: Any, *, urgent: bool = False) -> int:
        calls.append("urgent" if urgent else "build")
        return 0

    async def step(name: str) -> None:
        calls.append(name)

    async def reconcile(*_args: Any) -> None:
        await step("reconcile")

    async def queued(*_args: Any) -> None:
        await step("queue")

    monkeypatch.setattr(hubfacts, "build_due", build_due)
    monkeypatch.setattr(pull_reader.Reader, "_reconcile_due", reconcile)
    monkeypatch.setattr(pull_reader.Reader, "_read_queue", queued)
    scene.run()
    assert calls == ["urgent", "reconcile", "queue", "build"]


def test_a_build_that_cannot_be_built_or_whose_head_moved_keeps_its_code(scene: Scene) -> None:
    """`hubfacts.build_due`: `Unbuilt` keeps its code, `Moved` the code `moved`; neither is decided on."""
    scene.run(hubfacts.Unbuilt("config_invalid"))
    assert scene.row() == (None, None, None, "config_invalid", False)
    scene.desk.hub.clock.advance(hubfacts.REBUILD_S + 1)
    scene.run(hubfacts.Moved())
    assert scene.row() == (None, None, None, "moved", False)
    assert scene.decided()["reason"] == "read_failed"


def test_the_named_checks_come_from_the_reader_and_the_merge_commit(scene: Scene) -> None:
    """E-67: a link's named checks are computed from `hub.core_check` - the reader's rows of the head and the build's
    rows of the merge commit -, never from a copy in the facts row."""
    assert setting(scene.checkpoints, "on", {"checks": ["e2e"]})[0] == 200
    scene.run(built(merge=(MERGE, [], [])))
    found = scene.decided()
    assert (found["state"], found["reason"]) == ("waiting", "named_checks")
    scene.desk.execute(
        "INSERT INTO hub.core_check (id, org_id, repo_id, head_sha, kind, name, status, conclusion, github_id, read_at)"
        " SELECT %s, org_id, id, %s, 'check_run', 'e2e', 'completed', 'success', 8, now() FROM hub.core_repo"
        " WHERE id = %s",
        uuid7(),
        MERGE,
        str(scene.repo.id),
    )
    assert (scene.decided()["state"], scene.decided()["reason"]) == ("waiting", "executor_unavailable")


@pytest.mark.parametrize(
    ("checks", "read", "expected"),
    [
        ((), True, "missing"),
        ((("check_run", "e2e", "completed", "success"),), True, "success"),
        ((("check_run", "e2e", "in_progress", None),), True, "pending"),
        ((("status", "e2e", "pending", None),), True, "pending"),
        ((("status", "e2e", "completed", "error"),), True, "failure"),
        ((("check_run", "e2e", "completed", "success"),), False, "failure"),  # the checks did not read in the build
    ],
)
def test_the_named_checks_over_the_kept_rows(checks: tuple[Any, ...], read: bool, expected: str) -> None:
    kept = hubfacts.Kept(UUID(int=1), 7, HEAD, {**BUILT}, read, checks)
    assert hubfacts.named_checks(("e2e",), kept) == expected
    assert hubfacts.named_checks((), kept) == "none"
    assert hubfacts.facts_of(kept, Conditions(0, ("e2e",), 0)).named_checks == expected


@pytest.mark.parametrize(
    ("names", "read", "expected"),
    [
        (("agent/coverage",), True, "success"),
        (("e2e", "agent/coverage"), True, "success"),
        (("agent/format", "agent/coverage"), True, "missing"),
        (("agent/coverage",), False, "failure"),  # the checks did not read in the build
    ],
)
def test_a_link_that_names_a_heavy_check_does_not_wait_for_it(
    names: tuple[str, ...], read: bool, expected: str
) -> None:
    """ADR-4552: a heavy check of the base's definition never runs, so a link that names it waited for ever; its other
    named checks hold as before, and the heavy names change no facts key."""
    rows = (("check_run", "e2e", "completed", "success"),)
    plain = hubfacts.Kept(UUID(int=1), 7, HEAD, {**BUILT}, read, rows)
    kept = hubfacts.Kept(UUID(int=1), 7, HEAD, {**BUILT, leftovers.KEY: ["agent/coverage"]}, read, rows)
    assert hubfacts.named_checks(names, kept) == expected
    assert hubfacts.named_checks(("agent/coverage",), plain) == ("missing" if read else "failure")
    found = hubfacts.facts_of(kept, Conditions(0, names, 0))
    assert found.named_checks == expected
    unnamed = Conditions(0, (), 0)
    assert hubfacts.facts_of(kept, unnamed).facts_key == hubfacts.facts_of(plain, unnamed).facts_key


@pytest.mark.parametrize(
    ("status", "conclusion", "expected"),
    [("completed", "failure", "failure"), ("in_progress", None, "pending"), ("completed", "success", "success")],
)
def test_a_check_run_of_a_named_heavy_check_still_counts(status: str, conclusion: str | None, expected: str) -> None:
    """Review 2 of #4599: another App may report under the name of a heavy check, and the stored checks do not say
    which App did, so its run counts for the link; the status beside it is a leftover and does not. Red before: the
    name was dropped with all that stood under it."""
    rows = (
        ("check_run", "agent/coverage", status, conclusion),
        ("status", "agent/coverage", "completed", "error"),
    )
    kept = hubfacts.Kept(UUID(int=1), 7, HEAD, {**BUILT, leftovers.KEY: ["agent/coverage"]}, True, rows)
    assert hubfacts.named_checks(("agent/coverage",), kept) == expected
    alone = hubfacts.Kept(UUID(int=1), 7, HEAD, {**BUILT, leftovers.KEY: ["agent/coverage"]}, True, rows[1:])
    assert hubfacts.named_checks(("agent/coverage",), alone) == "success"


@pytest.mark.parametrize(
    ("reviews", "expected"),
    [
        (None, ("missing", "missing")),  # no review columns read: both missing, never the comments
        (("no_defect", True, None, False), ("clean", "missing")),  # no one-review waiver for a merge (ADR-1153)
        (("no_defect", True, "no_defect", True), ("clean", "clean")),
        (("no_defect", False, "no_defect", True), ("missing", "clean")),  # a review of an older head
        (("defects", True, "no_defect", True), ("defects", "clean")),
    ],
)
def test_with_records_the_facts_take_the_review_columns(
    reviews: tuple[Any, ...] | None, expected: tuple[str, str]
) -> None:
    """`hubfacts.facts_of` with `records` (the switch `records_decide`): Review 1 and Review 2 come from the kept
    review columns and the facts key follows them; without, the facts the build parsed decide, as before."""
    kept = hubfacts.Kept(UUID(int=1), 7, HEAD, {**BUILT}, True, (), reviews=reviews)
    conditions = Conditions(0, (), 0)
    found = hubfacts.facts_of(kept, conditions, records=True)
    assert (found.review1, found.review2) == expected
    before = hubfacts.facts_of(kept, conditions)
    assert (before.review1, before.review2) == (BUILT["review1"], BUILT["review2"])
    assert (found.facts_key == before.facts_key) is (expected == (BUILT["review1"], BUILT["review2"]))


def test_what_the_lifecycle_waits_for_is_no_part_of_auto_merge() -> None:
    """What is kept for the release page (ADR-1821 section 12) changes neither auto-merge's facts nor their key."""
    named = {"missing": ["unit"], "running": [], "read": True}
    plain = hubfacts.Kept(UUID(int=1), 7, HEAD, {**BUILT}, True, ())
    ignored, answer = {"runs": [21], "red_checks": False}, {"mergeable": True, "state": "x"}
    more = {**BUILT, checks.LIFECYCLE_OPEN: named, checks.IGNORED: ignored, hubfacts.GITHUB_MERGE: answer}
    with_names = hubfacts.Kept(UUID(int=1), 7, HEAD, more, True, ())
    conditions = Conditions(0, (), 0)
    assert hubfacts.facts_of(with_names, conditions) == hubfacts.facts_of(plain, conditions)


def test_the_release_fixture_of_the_browser_tests_names_facts_the_hub_decides_on() -> None:
    """Review 1 of #4539: the fixture of the release specs kept the name of the fact before its new version, so its
    facts were not fresh and decided nothing, which only the heavy browser run would have shown."""
    path = Path(__file__).resolve().parents[4] / "web" / "e2e" / "helpers" / "release-gate.ts"
    [green] = re.findall(r"^const GREEN = \{$(.*?)^\}", path.read_text(encoding="utf-8"), re.MULTILINE | re.DOTALL)
    facts = dict(re.findall(r"^  (\w+): '([^'\n]*)',", green, re.MULTILINE))
    row: tuple[Any, ...] = (HEAD, HEAD, facts, None, FIXED_NOW, FIXED_NOW, FIXED_NOW, "ok", None, None)
    assert facts[checks.ROWS] == "success"
    assert hubfacts.fresh(row, FIXED_NOW)


def test_freshness_reads_every_condition() -> None:
    """`hubfacts.fresh` row by row (module docstring, "Decided on")."""
    now = FIXED_NOW
    row: tuple[Any, ...] = (HEAD, HEAD, {checks.ROWS: "pending"}, None, now, now, now, "ok", None, None)
    assert hubfacts.fresh(row, now)
    stale = [
        (HEAD, "b" * 40, *row[2:]),  # another head
        (*row[:3], "moved", *row[4:]),  # a failure since
        (*row[:4], now - timedelta(seconds=hubfacts.MAX_AGE_S + 1), *row[5:]),  # old
        (*row[:6], now + timedelta(seconds=1), *row[7:]),  # changed after the build's read
        (*row[:7], "throttled", *row[8:]),
        (*row[:7], "not_configured", *row[8:]),
        (*row[:8], "forbidden", None),
        (*row[:9], "unavailable"),
        (*row[:2], None, *row[3:]),  # no facts
        (*row[:2], {"checks": "success"}, *row[3:]),  # an earlier build: it says nothing of the rows (ADR-3478)
        (*row[:2], {"heavy_rows": "success"}, *row[3:]),  # it judged them without the proof of the latest attempt
    ]
    for found in stale:
        assert not hubfacts.fresh(found, now), found
    assert hubfacts.fresh((*row[:9], "rate_limited"), now)  # its hold is the throttle's
