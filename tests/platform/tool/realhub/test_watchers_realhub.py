"""Watchers, mentions and notification preferences with the agent tool on the real hub (ADR-906 section 9, work
package WM-16a): `task watch` / `task unwatch`, `task watchers` with `--add`, `task mention` with `--text` and
`--event`, `notifications settings` - and the notifications the hub writes for them, read with `notifications list`.
Off, each command ends with the sentence of work management before any request to a route of the feature."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from agent_hub import features
from agent_platform.errors import NEXT_FOR_REASON
from tests.platform import feature_switches
from tests.platform.hub.conftest import HubDatabase

from .support import Person, RealHub, pair, person, real_hub, run_ok

KINDS = ("task.assigned", "task.status", "task.changed", "task.mentioned")
ALL_ON = {
    "assigned": True,
    "branches": True,
    "changed": True,
    "conflict_fixes": True,
    "due": True,
    "mentioned": True,
    "offer": True,
    "rule": True,
    "sprint": True,
    "status": True,
}
"""Every preference key of the local hub: work management (`due` of WM-09 included) and auto-fix (ADR-1088,
`pr.conflict_unfixable`) are on; `sprint` is the key of `sprint.state` (ADR-906 section 4, WM-07),
`offer` and `rule` are those of the automation rules (sections 8 and 9, WM-14)."""


def _setup(real: RealHub) -> tuple[Person, Person, str, str]:
    """Ada's organization with a workgroup that Bob writes too, and a task Ada captured."""
    ada = person(real, "Ada")
    pair(real, ada)
    org = str(
        run_ok(ada.tool, "org", "create", "--session-vm-cpus", "4", "--name", "Acme", "--display-name", "Ada")["org_id"]
    )
    wg = str(run_ok(ada.tool, "wg", "create", "--session-vm-cpus", "4", "--org", org, "--name", "Research")["wg_id"])
    bob = person(real, "Bob")
    pair(real, bob)
    invited = run_ok(ada.tool, "org", "invite", "--org", org, "--wg", f"{wg}:write")
    run_ok(bob.tool, "org", "join", "--display-name", "Bob", stdin=invited["invite_link"])
    task = str(run_ok(ada.tool, "task", "capture", "--wg", wg, "--title", "Plan the sprint")["task_id"])
    return ada, bob, org, task


def _told(who: Person) -> list[tuple[str, Any]]:
    """`(kind, detail)` of the person's notifications of work management, oldest first."""
    notes = run_ok(who.tool, "notifications", "list")["notifications"]
    return [(row["kind"], row["detail"]) for row in reversed(notes) if row["kind"] in KINDS]


def _refused(who: Person, *argv: str) -> tuple[str, str | None]:
    code, answer = who.tool.run(*argv)
    assert code != 0, answer
    return str(answer["error"]), answer.get("reason")


def test_watching_a_task_and_being_told_of_its_changes(real: RealHub) -> None:
    ada, bob, _org, task = _setup(real)
    # the creator watches from the creation; a further person watches by choice
    listed = run_ok(ada.tool, "task", "watchers", "--task", task)
    assert [(row["user_id"], row["source"]) for row in listed["watchers"]] == [(ada.id, "creator")]
    assert (listed["total"], listed["next_before"]) == (1, None)
    watching = run_ok(bob.tool, "task", "watch", "--task", task)
    assert (watching["task_id"], watching["watching"]) == (task, True)
    page = run_ok(ada.tool, "task", "watchers", "--task", task, "--limit", "1")
    assert (len(page["watchers"]), page["total"]) == (1, 2)
    rest = run_ok(ada.tool, "task", "watchers", "--task", task, "--limit", "1", "--before", page["next_before"])
    assert {page["watchers"][0]["user_id"], rest["watchers"][0]["user_id"]} == {ada.id, bob.id}
    assert rest["next_before"] is None
    # a change by Ada's agent is Ada's change: Bob is told, Ada is not
    run_ok(ada.tool, "task", "edit", "--task", task, "--urgency", "high")
    assert _told(bob) == [("task.changed", {"by": ada.id, "fields": ["urgency"]})]
    assert _told(ada) == []
    stopped = run_ok(bob.tool, "task", "unwatch", "--task", task)
    assert (stopped["task_id"], stopped["watching"]) == (task, False)
    assert run_ok(ada.tool, "task", "watchers", "--task", task)["total"] == 1
    run_ok(bob.tool, "notifications", "read", "--all")
    run_ok(ada.tool, "task", "edit", "--task", task, "--urgency", "low")
    assert len(_told(bob)) == 1
    # another person is added by whoever writes the task; only a person who reads it can be
    added = run_ok(ada.tool, "task", "watchers", "--task", task, "--add", bob.id)
    assert (added["user_id"], added["watching"]) == (bob.id, True)
    carol = person(real, "Carol")
    assert _refused(ada, "task", "watchers", "--task", task, "--add", carol.id) == (
        "invalid_argument",
        "watcher_not_reader",
    )
    run_ok(ada.tool, "task", "edit", "--task", task, "--urgency", "urgent")
    assert _told(bob)[1:] == [("task.changed", {"by": ada.id, "fields": ["urgency"]})]


def test_mentions_are_named_to_the_hub(real: RealHub) -> None:
    ada, bob, org, task = _setup(real)
    text = f"@[Bob](user:{bob.id}) which window suits you?"
    # `--text`: the prompt is sent and its mentions are named in one command
    sent = run_ok(ada.tool, "task", "mention", "--task", task, "--user", bob.id, "--user", ada.id, "--text", text)
    assert (sent["mentioned"], sent["skipped"]) == ([bob.id, ada.id], [])
    shown = run_ok(ada.tool, "task", "show", "--task", task)
    assert [event["body"]["text"] for event in shown["events"] if event["kind"] == "prompt"] == [text]
    assert ("task.mentioned", {"by": ada.id, "event": sent["event_id"]}) in _told(bob)
    assert all(kind != "task.mentioned" for kind, _detail in _told(ada))
    # the mentioned person watches the task from that moment
    listed = run_ok(ada.tool, "task", "watchers", "--task", task)
    assert {row["user_id"]: row["source"] for row in listed["watchers"]} == {ada.id: "creator", bob.id: "mention"}
    # `--event`: a text written before - here a whiteboard entry of the task; a person who does not read the task is
    # skipped, and the command names that instead of a success
    entry = run_ok(ada.tool, "whiteboard", "add", "--org", org, "--task", task, "--text", f"@[Bob](user:{bob.id})")
    carol = person(real, "Carol")
    code, named = ada.tool.run(
        "task", "mention", "--task", task, "--user", bob.id, "--user", carol.id, "--event", entry["event_id"]
    )
    assert (code, named["error"]) == (1, "partly_refused"), named
    assert [(item["step"], item["user_id"]) for item in named["refused"]] == [("mention", carol.id)]
    assert (named["event_id"], named["mentioned"], named["skipped"]) == (entry["event_id"], [bob.id], [carol.id])
    mentions = [detail["event"] for kind, detail in _told(bob) if kind == "task.mentioned"]
    assert mentions == [sent["event_id"], entry["event_id"]]
    # only the writer of a text names its mentions
    assert _refused(bob, "task", "mention", "--task", task, "--user", ada.id, "--event", entry["event_id"]) == (
        "invalid_argument",
        "mention_event",
    )
    for argv in (
        ("--user", bob.id),
        ("--user", bob.id, "--event", entry["event_id"], "--text", "x"),
    ):
        assert _refused(ada, "task", "mention", "--task", task, *argv) == ("invalid_argument", "mention_arguments")


def test_a_person_sets_the_preference_per_kind(real: RealHub) -> None:
    ada, bob, _org, task = _setup(real)
    run_ok(bob.tool, "task", "watch", "--task", task)
    assert run_ok(bob.tool, "notifications", "settings")["work_notifications"] == ALL_ON
    changed = run_ok(bob.tool, "notifications", "settings", "--set", "changed=off", "--set", "status=on")
    assert changed["work_notifications"] == {**ALL_ON, "changed": False}
    assert run_ok(bob.tool, "notifications", "settings")["work_notifications"] == {**ALL_ON, "changed": False}
    # the other settings stay as they were
    assert run_ok(ada.tool, "notifications", "settings")["work_notifications"] == ALL_ON
    for value in ("nope=off", "changed=never", "changed"):
        assert _refused(bob, "notifications", "settings", "--set", value) == ("invalid_argument", "preference_unknown")
    run_ok(ada.tool, "task", "edit", "--task", task, "--urgency", "high")
    run_ok(ada.tool, "task", "edit", "--task", task, "--status", "inProgress")
    assert _told(bob) == [("task.status", {"by": ada.id, "fields": ["status"]})]


def test_a_search_asks_the_hub_whom_a_person_watches(real: RealHub) -> None:
    """`watchedBy` in `task search` (ADR-906 section 6): a person by name or as `currentUser()`, after `IN` and
    `NOT IN`; the hub answers it, and a client part that holds it is refused before any request."""
    ada, bob, org, task = _setup(real)
    other = str(run_ok(ada.tool, "task", "capture", "--wg", _wg_of(ada, task), "--title", "Write the notes")["task_id"])
    run_ok(bob.tool, "task", "watch", "--task", task)

    def found(who: Any, query: str) -> list[str]:
        answer = run_ok(who.tool, "task", "search", "--org", org, "--query", query)
        return sorted(row["task_id"] for row in answer["tasks"])

    assert found(bob, "task IN watchedBy(currentUser())") == [task]
    assert found(ada, "task IN watchedBy(Bob)") == [task]
    assert found(ada, "task NOT IN watchedBy(bob)") == [other]
    assert found(ada, "task IN watchedBy(currentUser())") == sorted([task, other])
    hub = run_ok(ada.tool, "task", "search", "--org", org, "--query", "task IN watchedBy(Bob)")["plan"]["hub"]
    assert hub == {"where": {"field": "task", "op": "in", "list": {"fn": "watchedBy", "args": [bob.id]}}}
    for query, problem, name in (
        ("title ~ x OR task IN watchedBy(Bob)", "not_evaluable", {"field": "task"}),
        ("task IN watchedBy(Nobody)", "function_args", {"field": "watchedBy"}),
    ):
        code, answer = ada.tool.run("task", "search", "--org", org, "--query", query)
        assert (code, answer["error"], answer["reason"], answer["problem"]) == (
            1,
            "invalid_argument",
            "query_invalid",
            problem,
        ), answer
        assert {key: answer.get(key) for key in name} == name, answer


def _wg_of(who: Person, task: str) -> str:
    return str(run_ok(who.tool, "task", "show", "--task", task)["task"]["wg_id"])


@pytest.fixture
def real_off(migrated_db: HubDatabase, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[RealHub]:
    """The real hub with every feature off, work management included (`feature_switches.all_off`, whatever the shipped
    file says)."""
    monkeypatch.setattr(features, "switches", feature_switches.all_off)
    with real_hub(migrated_db, tmp_path) as served:
        yield served


def test_off_every_command_ends_with_the_sentence(real_off: RealHub) -> None:
    ada, bob, _org, task = _setup(real_off)
    sentence = {
        "ok": False,
        "error": "hub_refused",
        "reason": "work_management_off",
        "next": NEXT_FOR_REASON[("hub_refused", "work_management_off")],
    }
    for argv in (
        ("task", "watch", "--task", task),
        ("task", "unwatch", "--task", task),
        ("task", "watchers", "--task", task),
        ("task", "watchers", "--task", task, "--add", bob.id),
        ("task", "mention", "--task", task, "--user", bob.id, "--text", "hello"),
        ("notifications", "settings"),
        ("notifications", "settings", "--set", "status=off"),
    ):
        code, answer = ada.tool.run(*argv)
        assert (code != 0, answer) == (True, sentence), argv
    # nothing was sent: the task has no prompt, and what exists without the feature works as before
    shown = run_ok(ada.tool, "task", "show", "--task", task)
    assert [event for event in shown["events"] if event["kind"] == "prompt"] == []
    run_ok(ada.tool, "task", "edit", "--task", task, "--urgency", "high")
    assert run_ok(bob.tool, "notifications", "list")["notifications"] == []
