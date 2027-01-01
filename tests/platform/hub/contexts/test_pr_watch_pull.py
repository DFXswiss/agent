"""U-HUB-contexts (ADR-1316 work package P3): the watch's state comes from the hub's reader - a report names the link's
core pull request in the clear, the hub keeps it with the link's watch only for a listed coordinated core repository of
the core organization, and the assignment then serves the hub's own state of it, derived from its reader's row, and
decides when the title and text are judged again - only for a pull request the hub's records tie to the link's
watching task (`agent_hub.contexts.watch`, "The state from the hub's reader").

Red on the old state: the assignment carried no state of the hub's reader, and a report could not name the pull
request (`pull` was refused as an unknown field), so every watching device read every linked pull request at GitHub.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterator
from dataclasses import replace
from datetime import datetime, timedelta
from types import SimpleNamespace
from typing import Any

import psycopg
import pytest

from agent_hub.automerge import hubfacts
from agent_hub.contexts import jobs
from agent_hub.contexts import watch as hub_watch
from agent_hub.crypto.encoding import format_time
from agent_hub.db.pool import transaction
from agent_hub.pulls.device_pull import FRESH_S
from agent_hub.stream import publish
from tests.platform.hub.autofix.support import without_auto_fix
from tests.platform.hub.conftest import contracts_registry
from tests.platform.hub.contexts.support import NOT_CONTRACT, Checkpoints, error, link_pass
from tests.platform.hub.contexts.test_pr_links import OTHER, TAG, sealed
from tests.platform.hub.contexts.test_pr_links import post as device_link
from tests.platform.hub.contexts.test_pr_watch import NOTICE, item, links, report, scene, state, watched
from tests.platform.hub.contexts.test_pr_watch_bound import later, online
from tests.platform.hub.orgs.support import new_id
from tests.platform.hub.outbox.support import Outbox
from tests.platform.hub.tasks.support import audit_rows

pytestmark = without_auto_fix

CoreOrg = Callable[[str | None], None]
REPO = "example-org/example-repo"
NUMBER = 17
"""The pull request the scene's link opens to (`test_pr_links.sealed`)."""
HEAD, BASE = "a" * 40, "b" * 40


@pytest.fixture
def core_org(outbox: Outbox) -> Iterator[CoreOrg]:
    """Run the hub with another `AGENT_HUB_CORE_REPOS_ORG` (`HubConfig.core_repos_org`)."""
    state_ = outbox.hub.app.state
    original = state_.hub

    def change(org: str | None) -> None:
        state_.hub = replace(original, config=replace(original.config, core_repos_org=org))

    yield change
    state_.hub = original


def core_repo(checkpoints: Checkpoints, full_name: str = REPO, *, org: str | None = None, **columns: Any) -> str:
    """A row of `hub.core_repo` the reader keeps current (`reader` `ok`), with `columns` changed."""
    row = {"reader": "ok", "reconcile_seconds": 60, "unlisted_at": None, "coordinated": True, **columns}
    repo_id, now = new_id(), checkpoints.outbox.hub.clock()
    checkpoints.outbox.desk.execute(
        "INSERT INTO hub.core_repo (id, org_id, full_name, listed_at, unlisted_at, reader, reconcile_seconds,"
        " coordinated) VALUES (%s, %s, %s, %s, %s, %s, %s, %s)",
        repo_id,
        org or checkpoints.scene.org,
        full_name,
        now,
        row["unlisted_at"],
        row["reader"],
        row["reconcile_seconds"],
        row["coordinated"],
    )
    return repo_id


def core_pull(checkpoints: Checkpoints, repo_id: str, *, mergeable: str | None = "conflict") -> datetime:
    """The reader's row of the scene's pull request: open, its merge state computed for its head and base tip; the
    time it was written (GitHub's `updated_at` of the row)."""
    now: datetime = checkpoints.outbox.hub.clock()
    checkpoints.outbox.desk.execute(
        "INSERT INTO hub.core_pull (id, org_id, repo_id, number, title, author, draft, state, base, head, head_sha,"
        " mergeable, mergeable_head_sha, mergeable_base_sha, mergeable_current, created_at, updated_at, class, counted,"
        " merge_ready, release, read_at, written_by) VALUES (%s, %s, %s, %s, 'a title', 'someone', false, 'open',"
        " 'develop', 'feature', %s, %s, %s, %s, true, %s, %s, 'waiting', true, false, false, %s, 'read')",
        new_id(),
        checkpoints.scene.org,
        repo_id,
        NUMBER,
        HEAD,
        mergeable,
        None if mergeable is None else HEAD,
        None if mergeable is None else BASE,
        now,
        now,
        now,
    )
    return now


def tied(checkpoints: Checkpoints, repo_id: str, task: str) -> None:
    """The hub's own record that ties the pull request to `task` (`hub.core_pull_task`, here by the title prefix)."""
    checkpoints.outbox.desk.execute(
        "INSERT INTO hub.core_pull_task (id, org_id, repo_id, number, task_id, source, at)"
        " VALUES (%s, %s, %s, %s, %s, 'title', %s)",
        new_id(),
        checkpoints.scene.org,
        repo_id,
        NUMBER,
        task,
        checkpoints.outbox.hub.clock(),
    )


def kept(checkpoints: Checkpoints) -> list[tuple[Any, ...]]:
    return [tuple(row) for row in checkpoints.outbox.desk.rows("SELECT repo_id::text, number FROM hub.pr_link_watch")]


def named(number: int = NUMBER, repo: str = "Example-Org/Example-Repo", **extra: Any) -> dict[str, Any]:
    return {"repo": repo, "number": number, **extra}


def bound(checkpoints: Checkpoints, core_org: CoreOrg, *, mergeable: str | None = "conflict") -> tuple[str, datetime]:
    """The scene with its pull request kept by the reader, tied to the scene's task and named by a first report; the
    repository's ID and the reader row's `updated_at`."""
    core_org(str(checkpoints.scene.org))
    repo_id = core_repo(checkpoints)
    updated = core_pull(checkpoints, repo_id, mergeable=mergeable)
    task, _session = scene(checkpoints)
    tied(checkpoints, repo_id, task)
    assert report(checkpoints, item("checking", key=None, reason="pending", pull=named()))[0] == 200
    return repo_id, updated


def test_a_named_core_pull_request_is_kept_and_the_hubs_state_of_it_assigned(
    checkpoints: Checkpoints, core_org: CoreOrg
) -> None:
    core_org(str(checkpoints.scene.org))
    repo_id = core_repo(checkpoints)
    updated = core_pull(checkpoints, repo_id)
    task, _session = scene(checkpoints)
    tied(checkpoints, repo_id, task)
    found = watched(checkpoints)
    assert found["core_repos"] == [REPO]
    assert [(entry["core"], "pull" in entry, "unbound" in entry) for entry in found["items"]] == [(True, False, False)]
    # the report names the pull request (any case): the hub keeps it with the watch, by the report's own write
    assert report(checkpoints, item("checking", key=None, reason="pending", pull=named()))[0] == 200
    assert kept(checkpoints) == [(repo_id, NUMBER)]
    (entry,) = watched(checkpoints)["items"]
    # the test hub's switch `rounds_from_hub` is on: the item of a current row names `ended_at` (none while open) and
    # `served_until`, the row's time plus `FRESH_S`; `test_rounds_from_hub_off.py` holds the switched-off item
    mark = hub_watch.text_mark(HEAD, "develop", updated, BASE)
    # the hub's own state: GitHub's conflict for exactly the current head and base tip, the tip named for it, and the
    # title and text due (never judged)
    assert entry["pull"] == {
        "repo": REPO,
        "number": NUMBER,
        "state": "conflict",
        "head": "feature",
        "head_sha": HEAD,
        "base": "develop",
        "base_sha": BASE,
        "text_due": True,
        "text_mark": mark,
        "ended_at": None,
        "served_until": format_time(updated + timedelta(seconds=FRESH_S)),  # the row was read when it was written
        # the switch `pr_outcomes_book` is on as well: the hub covers the link's outcome (`test_pr_watch_covered.py`)
        "covered": True,
        "covered_ended_at": None,
    }
    # a later report without the name (a runner before P3 that took over the task) keeps it
    assert report(checkpoints, item("clean", key=None))[0] == 200
    assert kept(checkpoints) == [(repo_id, NUMBER)]
    assert "pull" in watched(checkpoints)["items"][0]


def test_a_name_the_hubs_records_do_not_tie_to_the_task_is_not_served(
    checkpoints: Checkpoints, core_org: CoreOrg
) -> None:
    """The binding is security relevant once the hub decides the state: a device's name alone serves nothing. A
    foreign pull request - kept by the reader, but tied to another task or to none - gets no state, and the hub hands
    it to no device to read (no `unbound`: the device reports it `checking` and reads it nowhere, ADR-1316 section 5);
    it is served only once the hub's own records tie it to the watching task."""
    core_org(str(checkpoints.scene.org))
    repo_id = core_repo(checkpoints)
    core_pull(checkpoints, repo_id)
    task, _session = scene(checkpoints)
    other_task, _other = checkpoints.outbox.session()
    tied(checkpoints, repo_id, other_task)  # the pull request is another task's
    assert report(checkpoints, item("checking", key=None, pull=named()))[0] == 200
    assert kept(checkpoints) == [(repo_id, NUMBER)]
    (entry,) = watched(checkpoints)["items"]
    assert ("pull" in entry, "unbound" in entry) == (False, False)
    tied(checkpoints, repo_id, task)
    (entry,) = watched(checkpoints)["items"]
    assert ("pull" in entry, "unbound" in entry) == (True, False)


@pytest.mark.parametrize(
    ("change", "expected"),
    [
        ("mergeable = NULL, mergeable_head_sha = NULL, mergeable_base_sha = NULL", "checking"),
        ("mergeable_current = false", "checking"),
        (f"mergeable_head_sha = '{'d' * 40}'", "checking"),
        ("mergeable = 'clean'", "clean"),
        ("state = 'merged', merged_at = read_at", "merged"),
        ("state = 'closed', closed_at = read_at", "closed"),
    ],
)
def test_the_hub_derives_the_links_state_from_its_readers_row(
    checkpoints: Checkpoints, core_org: CoreOrg, change: str, expected: str
) -> None:
    repo_id, _updated = bound(checkpoints, core_org)
    checkpoints.outbox.desk.execute(f"UPDATE hub.core_pull SET {change} WHERE repo_id = %s", repo_id)
    (entry,) = watched(checkpoints)["items"]
    assert (entry["pull"]["state"], entry["pull"]["base_sha"]) == (expected, None)
    # an ended pull request asks for no judgement of its text
    assert entry["pull"]["text_due"] is (expected not in ("merged", "closed"))
    # switch `rounds_from_hub` on: GitHub's time of a merge as the reader keeps it; null for every other state, a close
    # included (a pull request may be reopened, so the device reads a close itself)
    (read_at,) = checkpoints.outbox.desk.rows("SELECT read_at FROM hub.core_pull WHERE repo_id = %s", repo_id)[0]
    assert entry["pull"]["ended_at"] == (format_time(read_at) if expected == "merged" else None)
    assert entry["pull"]["served_until"] == format_time(read_at + timedelta(seconds=FRESH_S))


def test_a_merge_without_githubs_time_names_none(checkpoints: Checkpoints, core_org: CoreOrg) -> None:
    """A merge the reader holds no time of is served with `ended_at` null: the device's outcome round then reads the
    pull request itself and never takes the end without its time (`agent_runner.github.watch.served_outcome`)."""
    repo_id, _updated = bound(checkpoints, core_org)
    checkpoints.outbox.desk.execute("UPDATE hub.core_pull SET state = 'merged' WHERE repo_id = %s", repo_id)
    (entry,) = watched(checkpoints)["items"]
    assert (entry["pull"]["state"], entry["pull"]["ended_at"]) == ("merged", None)


@pytest.mark.parametrize("state", ["open", "merged"])
def test_an_outdated_row_names_no_end(checkpoints: Checkpoints, core_org: CoreOrg, state: str) -> None:
    """The hub names `ended_at` and `served_until` only from a current row (ADR-1490's `GREATEST(read_at,
    reconciled_at)`, at most `FRESH_S` old by the hub's clock, `agent_hub.pulls.device_pull`'s own bound), for an open
    and a merged pull request alike: a reader that stops reconciling while it still counts as `ok` never renews a
    served state, and the device reads GitHub instead. A repository reconciled lately makes an older read current
    again, and `served_until` then counts from that reconciliation."""
    repo_id, _updated = bound(checkpoints, core_org)
    old = checkpoints.outbox.hub.clock() - timedelta(seconds=FRESH_S + 60)
    # `merged_at` takes `old` as a parameter of its own: the right side of `SET` sees the row before the update
    merged_at = old if state == "merged" else None
    checkpoints.outbox.desk.execute(
        f"UPDATE hub.core_pull SET state = '{state}', read_at = %s, merged_at = %s WHERE repo_id = %s",
        old,
        merged_at,
        repo_id,
    )
    (entry,) = watched(checkpoints)["items"]
    shown = (entry["pull"]["state"] in ("merged", "conflict"), "ended_at" in entry["pull"])
    assert (*shown, "served_until" in entry["pull"]) == (True, False, False)
    reconciled = checkpoints.outbox.hub.clock()
    checkpoints.outbox.desk.execute("UPDATE hub.core_repo SET reconciled_at = %s WHERE id = %s", reconciled, repo_id)
    (entry,) = watched(checkpoints)["items"]
    assert entry["pull"]["ended_at"] == (format_time(old) if state == "merged" else None)
    assert entry["pull"]["served_until"] == format_time(reconciled + timedelta(seconds=FRESH_S))


def test_the_hub_decides_when_the_title_and_text_are_judged_again(
    checkpoints: Checkpoints, core_org: CoreOrg, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo_id, updated = bound(checkpoints, core_org)
    mark = watched(checkpoints)["items"][0]["pull"]["text_mark"]
    assert mark == hub_watch.text_mark(HEAD, "develop", updated, BASE)
    # judged under the check before a summary block needed words: due again, though nothing of the pull request moved
    with monkeypatch.context() as earlier:
        earlier.setattr(hubfacts, "TEXT_VERSION", "summary-both")
        before = hub_watch.text_mark(HEAD, "develop", updated, BASE)
    assert report(checkpoints, item(text=[], pull=named(text_mark=before)))[0] == 200
    assert watched(checkpoints)["items"][0]["pull"]["text_due"] is True
    # the device judged them under the hub's mark: not due again while the reader's state stays
    assert report(checkpoints, item(text=["title_prefix"], pull=named(text_mark=mark)))[0] == 200
    assert watched(checkpoints)["items"][0]["pull"]["text_due"] is False
    rows = checkpoints.outbox.desk.rows("SELECT text_codes, text_mark FROM hub.pr_link_watch")
    assert [tuple(row) for row in rows] == [(["title_prefix"], mark)]
    # a report without a judgement keeps mark and codes
    assert report(checkpoints, item(pull=named()))[0] == 200
    assert watched(checkpoints)["items"][0]["pull"]["text_due"] is False
    # a repository that states no rule: the mark alone, the codes stay
    assert report(checkpoints, item(pull=named(text_mark=mark)))[0] == 200
    assert [tuple(row) for row in checkpoints.outbox.desk.rows("SELECT text_codes FROM hub.pr_link_watch")] == [
        (["title_prefix"],)
    ]
    # an edit on GitHub moves `updated_at`: due again
    checkpoints.outbox.desk.execute(
        "UPDATE hub.core_pull SET updated_at = updated_at + interval '1 minute' WHERE repo_id = %s", repo_id
    )
    (entry,) = watched(checkpoints)["items"]
    assert (entry["pull"]["text_due"], entry["pull"]["text_mark"] != mark) == (True, True)
    # judged under the new mark: not due; a later judgement without the hub's mark (read at GitHub) clears it
    assert report(checkpoints, item(text=[], pull=named(text_mark=entry["pull"]["text_mark"])))[0] == 200
    assert watched(checkpoints)["items"][0]["pull"]["text_due"] is False
    assert report(checkpoints, item(text=[]))[0] == 200
    assert watched(checkpoints)["items"][0]["pull"]["text_due"] is True


def base_at(checkpoints: Checkpoints, repo_id: str, tip: str) -> None:
    """The head the hub keeps of the listed `develop`."""
    checkpoints.outbox.desk.execute(
        "INSERT INTO hub.core_branch (id, org_id, repo_id, name, listed_at, head_sha)"
        " VALUES (%s, %s, %s, 'develop', %s, %s)"
        " ON CONFLICT (repo_id, name) DO UPDATE SET head_sha = EXCLUDED.head_sha",
        new_id(),
        checkpoints.scene.org,
        repo_id,
        checkpoints.outbox.hub.clock(),
        tip,
    )


def test_a_moved_base_is_noticed_while_head_and_githubs_recorded_base_stay(
    checkpoints: Checkpoints, core_org: CoreOrg
) -> None:
    """#4601: the device takes `base_sha` for the base tip of the conflict - its identity, which keeps it from noting
    one conflict twice. It named the base GitHub recorded with the pull request, which stays where it is while the
    branch moves, so a new conflict against a new tip looked like the noted one. Now it names the head the hub keeps of
    the listed base."""
    repo_id, _updated = bound(checkpoints, core_org)
    for tip in ("c" * 40, "d" * 40):
        base_at(checkpoints, repo_id, tip)
        pull = watched(checkpoints)["items"][0]["pull"]
        assert (pull["state"], pull["head_sha"], pull["base_sha"]) == ("conflict", HEAD, tip)
    # a base the hub does not list has no kept head: GitHub's recorded base names the conflict as before
    checkpoints.outbox.desk.execute("UPDATE hub.core_branch SET unlisted_at = now()")
    assert watched(checkpoints)["items"][0]["pull"]["base_sha"] == BASE


def test_a_push_to_the_base_does_not_make_the_title_and_text_due(checkpoints: Checkpoints, core_org: CoreOrg) -> None:
    """#4601: a push to the base changes no title or text, so it asks no device to read each pull request into it again;
    the mark follows the base GitHub records with the pull request."""
    repo_id, updated = bound(checkpoints, core_org)
    base_at(checkpoints, repo_id, "c" * 40)
    mark = watched(checkpoints)["items"][0]["pull"]["text_mark"]
    assert mark == hub_watch.text_mark(HEAD, "develop", updated, BASE)
    assert report(checkpoints, item(text=[], pull=named(text_mark=mark)))[0] == 200
    base_at(checkpoints, repo_id, "d" * 40)
    pull = watched(checkpoints)["items"][0]["pull"]
    assert (pull["base_sha"], pull["text_mark"], pull["text_due"]) == ("d" * 40, mark, False)
    recorded = "UPDATE hub.core_pull SET mergeable_base_sha = %s WHERE repo_id = %s"
    checkpoints.outbox.desk.execute(recorded, "d" * 40, repo_id)
    assert watched(checkpoints)["items"][0]["pull"]["text_due"] is True


@pytest.mark.parametrize(
    "columns",
    [
        {"reader": "throttled", "reconcile_seconds": None, "reader_reset_at": "now"},
        {"read_error": "forbidden"},
        {"read_failure": "timeout", "read_failure_at": "now"},
    ],
)
def test_a_state_the_reader_does_not_keep_current_is_not_assigned(
    checkpoints: Checkpoints, core_org: CoreOrg, columns: dict[str, Any]
) -> None:
    repo_id, _updated = bound(checkpoints, core_org)
    assert "pull" in watched(checkpoints)["items"][0]
    now = checkpoints.outbox.hub.clock()
    names = ", ".join(f"{column} = %s" for column in columns)
    values = [now if value == "now" else value for value in columns.values()]
    checkpoints.outbox.desk.execute(f"UPDATE hub.core_repo SET {names} WHERE id = %s", *values, repo_id)
    # the device reports the link `checking` then and reads it nowhere (ADR-1316 section 5)
    (entry,) = watched(checkpoints)["items"]
    assert ("pull" in entry, "unbound" in entry) == (False, False)


def test_a_covered_link_past_the_bound_names_the_readers_cause(checkpoints: Checkpoints, core_org: CoreOrg) -> None:
    """D2 of Review 2: a covered link whose repository the reader does not keep current is served no state, so the
    device reports it `checking` with `pending`; past the bound the hub names the cause itself - its reason `reader`,
    before the device's `pending`, with the reader's state as `read` (GitHub's error, the hold and the quota, ADR-1316
    section 4) - in the link list, the single read and the audit of the job; once the reader reads again the device's
    reason shows, and a link the hub's records do not tie is never `reader` but `untied`."""
    online(checkpoints)
    repo_id, _updated = bound(checkpoints, core_org)
    desk, hub = checkpoints.outbox.desk, checkpoints.outbox.hub
    first = links(checkpoints)[0]["watch"]["checked_at"]
    now = hub.clock()
    desk.execute(
        "UPDATE hub.core_repo SET reader = 'throttled', reconcile_seconds = NULL, reader_reset_at = %s,"
        " read_failure = 'rate_limited', read_failure_status = 403, read_failure_words = 'API rate limit exceeded',"
        " read_failure_at = %s, read_failure_remaining = 0, read_failure_reset_at = %s WHERE id = %s",
        now + timedelta(minutes=30),
        now,
        now + timedelta(minutes=30),
        repo_id,
    )
    assert "pull" not in watched(checkpoints)["items"][0]
    assert report(checkpoints, item("checking", key=None, reason="pending", pull=named()))[0] == 200
    online(checkpoints)
    assert links(checkpoints)[0]["untold"] is None  # within the bound
    later(checkpoints, hub_watch.BOUND_S)
    reset = format_time(now + timedelta(minutes=30))
    throttled = {
        "since": first,
        "basis": "read",
        "reason": "reader",
        "read": {
            "source": "hub",
            "code": "rate_limited",
            "status": 403,
            "message": "API rate limit exceeded",
            "at": format_time(now),
            "remaining": 0,
            "reset_at": reset,
        },
    }
    assert links(checkpoints)[0]["untold"] == throttled
    path = f"/v1/workgroups/{desk.wg}/pr-links/1/{TAG}"
    assert error(checkpoints.scene.reader.browser.get(path))[1]["untold"] == throttled
    context = SimpleNamespace(pool=hub.pool, clock=hub.clock, config=SimpleNamespace(device_online_seconds=120))
    assert jobs.pr_watch_untold(context) == 1
    untold_rows = [row[3] for row in audit_rows(desk, "pr.conflict") if row[3].get("event") == "untold"]
    assert untold_rows == [{"epoch": 1, "event": "untold", "reason": "reader"}]
    # the hub's App is refused, or it runs without one: the code alone
    desk.execute(
        "UPDATE hub.core_repo SET reader = 'ok', reconcile_seconds = 60, reader_reset_at = NULL, read_failure = NULL,"
        " read_failure_status = NULL, read_failure_words = NULL, read_failure_at = NULL, read_failure_remaining = NULL,"
        " read_failure_reset_at = NULL, read_error = 'not_installed' WHERE id = %s",
        repo_id,
    )
    assert links(checkpoints)[0]["untold"]["read"] == {"source": "hub", "code": "not_installed"}
    desk.execute(
        "UPDATE hub.core_repo SET reader = 'not_configured', reconcile_seconds = NULL, read_error = NULL WHERE id = %s",
        repo_id,
    )
    assert links(checkpoints)[0]["untold"]["read"] == {"source": "hub", "code": "not_configured"}
    # the newest read failed while the reader runs: its failure
    desk.execute(
        "UPDATE hub.core_repo SET reader = 'ok', reconcile_seconds = 60, read_failure = 'timeout', read_failure_at = %s"
        " WHERE id = %s",
        now,
        repo_id,
    )
    assert links(checkpoints)[0]["untold"]["read"] == {"source": "hub", "code": "timeout", "at": format_time(now)}
    # the hub's facts of the session still come first
    online(checkpoints, connected=False)
    assert links(checkpoints)[0]["untold"] == {"since": first, "basis": "read", "reason": "device_away"}
    online(checkpoints)
    # the reader keeps the repository current again: the device's reason
    desk.execute("UPDATE hub.core_repo SET read_failure = NULL, read_failure_at = NULL WHERE id = %s", repo_id)
    assert links(checkpoints)[0]["untold"] == {"since": first, "basis": "read", "reason": "pending"}
    # a kept pull request the hub's records do not tie to the watching task is not covered: never `reader`
    desk.execute("UPDATE hub.core_repo SET read_error = 'forbidden' WHERE id = %s", repo_id)
    assert links(checkpoints)[0]["untold"]["reason"] == "reader"
    desk.execute("UPDATE hub.pr_link_watch SET number = %s", NUMBER + 1)
    # ... but `untied`: the hub serves it no state and hands it to no device, so it names its own reason, not the
    # device's `pending` (D2 of the post-merge Review 1 of #1968)
    untied = {"since": first, "basis": "read", "reason": "untied"}
    assert links(checkpoints)[0]["untold"] == untied
    assert error(checkpoints.scene.reader.browser.get(path))[1]["untold"] == untied
    assert jobs.pr_watch_untold(context) == 1
    untold_rows = [row[3] for row in audit_rows(desk, "pr.conflict") if row[3].get("event") == "untold"]
    assert untold_rows[-1] == {"epoch": 1, "event": "untold", "reason": "untied"}
    # the hub's facts of the session still come first
    online(checkpoints, connected=False)
    assert links(checkpoints)[0]["untold"]["reason"] == "device_away"
    online(checkpoints)
    # a repository the hub no longer lists covers nothing: the device reads the link at GitHub, its reason shows
    desk.execute("UPDATE hub.core_repo SET unlisted_at = %s WHERE id = %s", now, repo_id)
    assert links(checkpoints)[0]["untold"] == {"since": first, "basis": "read", "reason": "pending"}


def test_only_a_listed_core_repository_of_the_core_organization_is_kept(
    checkpoints: Checkpoints, core_org: CoreOrg
) -> None:
    scene(checkpoints)
    # a hub without a core organization: the item is no core link, the list is empty, a name is ignored
    found = watched(checkpoints)
    assert (found["core_repos"], found["items"][0]["core"]) == ([], False)
    repo_id = core_repo(checkpoints)
    assert report(checkpoints, item("checking", key=None, pull=named()))[0] == 200
    assert kept(checkpoints) == [(None, None)]
    # the core organization is another one: still nothing kept
    core_org(new_id())
    assert report(checkpoints, item("checking", key=None, pull=named()))[0] == 200
    assert kept(checkpoints) == [(None, None)]
    # the scene's organization, but a repository it does not list (another name, unlisted, only for the overview)
    core_org(str(checkpoints.scene.org))
    unlisted = core_repo(checkpoints, "example-org/unlisted", unlisted_at=checkpoints.outbox.hub.clock())
    overview = core_repo(checkpoints, "example-org/overview", coordinated=False)
    for name in ("Example-Org/Other", "Example-Org/Unlisted", "Example-Org/Overview"):
        assert report(checkpoints, item("checking", key=None, pull=named(repo=name)))[0] == 200
        assert kept(checkpoints) == [(None, None)]
    assert watched(checkpoints)["core_repos"] == [REPO]
    assert {unlisted, overview}.isdisjoint({row[0] for row in kept(checkpoints)})
    # the listed one is kept, also by a report of a conflict
    assert report(checkpoints, item(pull=named()))[0] == 200
    assert kept(checkpoints) == [(repo_id, NUMBER)]


def test_a_link_named_twice_keeps_its_pull_request_item_by_item(checkpoints: Checkpoints, core_org: CoreOrg) -> None:
    """D1 of Review 1: a link a report names twice goes item by item (`watch._one`); its pull request is kept there by
    the same write as in the batch (`_UPSERT`, `_POLLED`), the `checking` of a stored state as well."""
    core_org(str(checkpoints.scene.org))
    repo_id = core_repo(checkpoints)
    scene(checkpoints)
    twice = item("clean", key=None, pull=named())
    assert report(checkpoints, twice, twice)[0] == 200
    assert kept(checkpoints) == [(repo_id, NUMBER)]
    checkpoints.outbox.desk.execute("UPDATE hub.pr_link_watch SET repo_id = NULL, number = NULL")
    checking = item("checking", key=None, reason="pending", pull=named())
    assert report(checkpoints, checking, checking)[0] == 200
    assert kept(checkpoints) == [(repo_id, NUMBER)]
    # item by item a name of no listed repository keeps what is kept, as in the batch
    other = item("checking", key=None, pull=named(repo="Example-Org/Other"))
    assert report(checkpoints, other, other)[0] == 200
    assert kept(checkpoints) == [(repo_id, NUMBER)]


def test_an_item_of_a_task_the_report_may_start_a_session_for_keeps_its_pull_request(
    checkpoints: Checkpoints, core_org: CoreOrg
) -> None:
    """D1 of Review 1: an item of a task in `locked` (a notice for a task whose newest main session ended) goes item by
    item (`watch._one`) and keeps its pull request; so does a second link of that task in the same report."""
    core_org(str(checkpoints.scene.org))
    repo_id = core_repo(checkpoints)
    task, session = scene(checkpoints)
    assert device_link(checkpoints, session, sealed=sealed(task, f"device:{session}", tag=OTHER), tag=OTHER)[0] == 200
    state(checkpoints, session, "failed")
    status, _body = report(
        checkpoints, item(notice=NOTICE, pull=named()), item("clean", tag=OTHER, key=None, pull=named())
    )
    assert status == 200
    assert sorted(kept(checkpoints)) == [(repo_id, NUMBER), (repo_id, NUMBER)]


def test_a_malformed_name_is_refused(checkpoints: Checkpoints) -> None:
    scene(checkpoints)
    for pull in (
        {"repo": "no-slash", "number": 1},
        {"repo": REPO, "number": 0},
        {"repo": REPO},
        {"repo": REPO, "number": 1, "text_mark": "short"},
    ):
        assert report(checkpoints, item("checking", key=None, pull=pull), extensions=NOT_CONTRACT)[0] == 400


def open_list(checkpoints: Checkpoints) -> dict[str, Any]:
    """The open list after a pass of the job that stores the links' states."""
    link_pass(checkpoints)
    path = f"/v1/workgroups/{checkpoints.outbox.desk.wg}/pr-links"
    status, body = error(checkpoints.scene.reader.browser.get(path, params={"state": "open"}))
    assert status == 200, body
    return dict(body)


def watch_row(checkpoints: Checkpoints) -> dict[str, Any]:
    """The whole stored watch row of the scene's one link, by column name."""
    [row] = checkpoints.outbox.desk.rows("SELECT to_jsonb(w) FROM hub.pr_link_watch w")
    return dict(row[0])


def watch_frames(checkpoints: Checkpoints, published: publish.MemoryPublisher) -> list[dict[str, Any]]:
    """The `pr_watch` frames sent since the last call, each checked against its audience and its contract."""
    found = [entry for entry in published.items() if entry.frame == hub_watch.FRAME]
    published.clear()
    for entry in found:
        audience = (entry.audience.kind, str(entry.audience.id), str(entry.wg_id))
        assert audience == ("org", checkpoints.scene.org, str(checkpoints.outbox.desk.wg))
        contracts_registry().validate("ws/sse/pr_watch.json", entry.data)
    return [dict(entry.data) for entry in found]


def conflict_with_reason(checkpoints: Checkpoints) -> dict[str, Any]:
    """The scene's link named by a report while its task is open, then a conflict with a reason; the stored row."""
    assert report(checkpoints, item("checking", key=None, reason="pending", pull=named()))[0] == 200
    assert report(checkpoints, item(pull=named()))[0] == 200
    checkpoints.outbox.desk.execute("UPDATE hub.pr_link_watch SET reason = 'waiting'")
    seeded = watch_row(checkpoints)
    assert (seeded["state"], seeded["reason"]) == ("conflict", "waiting")
    assert None not in (seeded["conflict_key"], seeded["conflict_since"], seeded["conflict_at"])
    return seeded


def settled_row(checkpoints: Checkpoints, seeded: dict[str, Any], ended: str, at: datetime) -> dict[str, Any]:
    """The stored row after the reader settled it: `seeded` with the reader's state, the conflict columns and the
    reason cleared and `checked_at` and `polled_at` the job's time `at` - nothing else changed."""
    stored = watch_row(checkpoints)
    cleared = {"conflict_key": None, "conflict_since": None, "conflict_at": None, "reason": None}
    times = {"checked_at": stored["checked_at"], "polled_at": stored["polled_at"]}
    assert stored == {**seeded, "state": ended, **cleared, **times}
    assert datetime.fromisoformat(stored["checked_at"]) == datetime.fromisoformat(stored["polled_at"]) == at
    return stored


@pytest.mark.parametrize("ended", ["merged", "closed"])
def test_a_closed_tasks_link_takes_the_end_the_hubs_reader_keeps(
    checkpoints: Checkpoints, core_org: CoreOrg, published: publish.MemoryPublisher, ended: str
) -> None:
    """2026-12-22: a task closed before its pull request ended left the link open for ever - no device watches a closed
    task's link - so merged and closed pull requests counted as open (and older than 24 h) on the "Pull requests" page.
    The job `contexts.pr_watch_outcomes` now stores the end the hub's reader keeps of such a link
    (`watch.reader_ended`), without a device and without a read at GitHub (KONZEPT E-88, E-93): the link leaves the
    open list and every figure. This job leaves the row of a link whose pull request the reader does not keep
    current, or the hub's records do not tie to the task, as it is. The write clears the conflict and the reason and
    sets `checked_at` and `polled_at` to the job's time, nothing else of the row; each settled link sends exactly one
    `pr_watch` frame with its new `watch` and `untold` null, a pass that settles nothing sends none (Review 2 of #2047).
    Red on the old state: nothing ever settled a closed task's link."""
    core_org(str(checkpoints.scene.org))
    repo_id = core_repo(checkpoints)
    core_pull(checkpoints, repo_id)
    task, _session = scene(checkpoints)
    desk, hub = checkpoints.outbox.desk, checkpoints.outbox.hub
    # the hub's records do not tie the pull request to the task yet
    seeded = conflict_with_reason(checkpoints)
    closed = checkpoints.scene.writer.browser.post(f"/v1/tasks/{task}/close", json={})
    assert closed.status_code == 200, closed.text
    assert watched(checkpoints)["items"] == []  # no device watches a closed task's link
    context = SimpleNamespace(pool=hub.pool, clock=hub.clock, config=SimpleNamespace(device_online_seconds=120))
    published.clear()
    jobs.pr_watch_outcomes(context)
    assert watch_row(checkpoints) == seeded  # still open at GitHub: nothing changes
    column = "merged_at" if ended == "merged" else "closed_at"
    desk.execute(f"UPDATE hub.core_pull SET state = %s, {column} = read_at WHERE repo_id = %s", ended, repo_id)
    # a pull request the hub's records do not tie to the task is no source: the row stays
    jobs.pr_watch_outcomes(context)
    assert watch_row(checkpoints) == seeded
    # nor does it say the link's stored state: the hub knows no state of it, and no list shows it as open
    assert open_list(checkpoints)["counts"]["open"] == 0
    assert desk.rows("SELECT state, reason FROM hub.pr_link_state") == [("unknown", "not_tied")]
    assert watch_row(checkpoints) == seeded
    tied(checkpoints, repo_id, task)
    # nor is a reader that does not keep the repository current
    desk.execute("UPDATE hub.core_repo SET read_error = 'not_installed' WHERE id = %s", repo_id)
    jobs.pr_watch_outcomes(context)
    assert watch_row(checkpoints) == seeded  # no pass so far changed the row or sent a frame
    assert watch_frames(checkpoints, published) == []
    desk.execute("UPDATE hub.core_repo SET read_error = NULL WHERE id = %s", repo_id)
    hub.clock.advance(60)
    jobs.pr_watch_outcomes(context)
    found = open_list(checkpoints)
    assert found["items"] == []
    assert [found["counts"][name] for name in ("open", "conflict", "untold", "waiting", "stale", "unknown")] == [0] * 6
    stored = settled_row(checkpoints, seeded, ended, hub.clock())
    [frame] = watch_frames(checkpoints, published)
    assert (frame["wg_id"], frame["epoch"], frame["tag"], frame["untold"]) == (str(desk.wg), 1, TAG, None)
    assert frame["watch"] == links(checkpoints)[0]["watch"]
    assert (frame["watch"]["state"], frame["watch"]["conflict_since"]) == (ended, None)
    assert desk.rows("SELECT state FROM hub.task WHERE id = %s", task) == [("closed",)]
    jobs.pr_watch_outcomes(context)  # the settled link is unchanged: no write, no frame
    assert watch_row(checkpoints) == stored
    assert watch_frames(checkpoints, published) == []
    reopened(checkpoints, published, context, repo_id, ended)


def reopened(
    checkpoints: Checkpoints, published: publish.MemoryPublisher, context: Any, repo_id: str, ended: str
) -> None:
    """Reopened at GitHub after the pass: a stored `closed` becomes open again (one frame), then takes a later merge
    (one frame); a stored `merged` is final (no write, no frame)."""
    desk, stored = checkpoints.outbox.desk, watch_row(checkpoints)
    desk.execute(
        "UPDATE hub.core_pull SET state = 'open', merged_at = NULL, closed_at = NULL WHERE repo_id = %s", repo_id
    )
    jobs.pr_watch_outcomes(context)
    if ended == "merged":
        assert open_list(checkpoints)["counts"]["open"] == 0
        assert watch_row(checkpoints) == stored
        assert watch_frames(checkpoints, published) == []
        return
    assert desk.rows("SELECT state FROM hub.pr_link_watch") == [("checking",)]
    frames = watch_frames(checkpoints, published)
    assert [(frame["watch"]["state"], frame["untold"]) for frame in frames] == [("checking", None)]
    assert open_list(checkpoints)["counts"]["open"] == 1
    desk.execute("UPDATE hub.core_pull SET state = 'merged', merged_at = read_at WHERE repo_id = %s", repo_id)
    jobs.pr_watch_outcomes(context)
    assert desk.rows("SELECT state FROM hub.pr_link_watch") == [("merged",)]
    assert [frame["watch"]["state"] for frame in watch_frames(checkpoints, published)] == ["merged"]
    assert open_list(checkpoints)["counts"]["open"] == 0


SETTLED = 1000
"""The links of the scene below: five passes of `READER_ENDED_MAX`, enough rows that an index beats a scan."""
ENDED_LINKS = """
UPDATE hub.task SET state = 'closed', closed_at = %(now)s WHERE id = %(task)s;
INSERT INTO hub.core_pull (id, org_id, repo_id, number, title, author, draft, state, base, head, head_sha, created_at,
  updated_at, merged_at, class, counted, merge_ready, release, read_at, written_by)
SELECT gen_random_uuid(), %(org)s, %(repo)s, n, 'a title', 'someone', false, 'merged', 'develop', 'feature',
  repeat('a', 40), %(now)s, %(now)s, %(now)s, 'waiting', true, false, false, %(now)s, 'read'
  FROM generate_series(1, %(links)s) n;
INSERT INTO hub.core_pull_task (id, org_id, repo_id, number, task_id, source, at)
SELECT gen_random_uuid(), %(org)s, %(repo)s, n, %(task)s, 'title', %(now)s FROM generate_series(1, %(links)s) n;
INSERT INTO hub.pr_link (wg_id, epoch, tag, task_id, linked_by, created_at)
SELECT %(wg)s, 1, lpad(n::text, 42, '0') || 'A', %(task)s, %(person)s, %(now)s FROM generate_series(1, %(links)s) n;
INSERT INTO hub.pr_link_watch (wg_id, epoch, tag, state, checked_at, polled_at, repo_id, number)
SELECT %(wg)s, 1, lpad(n::text, 42, '0') || 'A', 'clean', %(now)s, %(now)s, %(repo)s, n
  FROM generate_series(1, %(links)s) n;
ANALYZE hub.task, hub.core_repo, hub.core_pull, hub.core_pull_task, hub.pr_link, hub.pr_link_watch
"""
"""`SETTLED` links of a closed task, each naming a merged pull request the hub ties to the task, and the statistics."""
REOPENED = """
UPDATE hub.core_pull SET state = 'open', merged_at = NULL;
UPDATE hub.pr_link_watch SET state = 'clean';
ANALYZE hub.core_pull, hub.pr_link_watch
"""
"""Every watch row back in the index `pr_link_watch_reader`, its pull request open: none is due."""


def reader_plan(owner: psycopg.Connection[Any], now: datetime) -> str:
    """The plan of the statement of `watch.reader_ended`, run and rolled back: the candidates come from the index
    `pr_link_watch_reader`, each link by the primary key of `hub.pr_link`, and neither table is read by a sequential
    scan (ADR-1191, REVIEW.md E-87). Its first line names the rows it settled."""
    with owner.transaction(force_rollback=True):
        rows = owner.execute(
            "EXPLAIN (ANALYZE, BUFFERS) " + hub_watch._READER_ENDED, (hub_watch.READER_ENDED_MAX, now, now)
        ).fetchall()
    text = "\n".join(str(row[0]) for row in rows)
    assert "Index Scan using pr_link_watch_reader on pr_link_watch" in text, text
    assert "Index Scan using pr_link_pkey on pr_link " in text, text
    # by the whole key: a part of it would read every link of the workgroup or of its epoch
    assert "Index Cond: ((wg_id = w_1.wg_id) AND (epoch = w_1.epoch) AND (tag = w_1.tag))" in text, text
    assert re.search(r"Seq Scan on pr_link(_watch)?\b", text) is None, text
    return text


def test_a_pass_settles_a_bounded_number_of_ended_links_read_by_index(
    checkpoints: Checkpoints, owner: psycopg.Connection[Any]
) -> None:
    """`watch.reader_ended` settles at most 200 links a pass (`READER_ENDED_MAX`) until every ended one is settled, then
    none, and reads its candidates by index (`reader_plan`), with links to settle and with every watch row in the
    index and none due."""
    hub, scene_ = checkpoints.outbox.hub, checkpoints.scene
    values = {
        "org": scene_.org,
        "wg": scene_.wg,
        "person": scene_.writer.id,
        "task": checkpoints.outbox.session()[0],
        "repo": core_repo(checkpoints),
        "now": hub.clock(),
        "links": SETTLED,
    }
    for statement in ENDED_LINKS.split(";\n"):
        owner.execute(statement, values if "%(" in statement else None)
    assert " rows=200 loops=1)" in reader_plan(owner, hub.clock()).splitlines()[0]
    passes = []
    for _ in range(6):
        with transaction(hub.pool) as connection:
            passes.append(len(hub_watch.reader_ended(connection, now=hub.clock())))
    assert passes == [200, 200, 200, 200, 200, 0]
    desk = checkpoints.outbox.desk
    assert desk.rows("SELECT state, count(*) FROM hub.pr_link_watch GROUP BY state") == [("merged", SETTLED)]
    for statement in REOPENED.split(";\n"):
        owner.execute(statement)
    # every row is in the index, and the pass reads each of them there though none is due
    indexed = "SELECT count(*) FROM hub.pr_link_watch WHERE repo_id IS NOT NULL AND state <> 'merged' AND wg_id = %s"
    assert desk.rows(indexed, scene_.wg) == [(1000,)]
    none_due = reader_plan(owner, hub.clock()).splitlines()
    assert " rows=0 loops=1)" in none_due[0], none_due
    assert " rows=1000 loops=1)" in next(line for line in none_due if "pr_link_watch_reader" in line), none_due
    with transaction(hub.pool) as connection:
        assert hub_watch.reader_ended(connection, now=hub.clock()) == []
