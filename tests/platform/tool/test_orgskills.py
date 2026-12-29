"""`org skills show|set|clear` against the hub double (ADR-433 sections 1 and 6): the `settings.skills` event sealed for
the organization with `ref` = the target, the newest verified one per target wins, the source a workgroup uses, the
newest starts of the org audit, the arguments' rules and the admin right."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from agent_platform import orgskills
from agent_runner.crypto.encoding import body_json
from agent_runner.crypto.event import new_header, seal_event
from agent_runner.crypto.ids import uuid7
from agent_runner.crypto.log.state import ORG

from .conftest import Tool
from .hubfake import HubFake, User, now_ms_text
from .seeding import default_wg, private_org, reader

SOURCE = {"repo": "example-org/team-skills", "ref": "main", "manifest": "skills.json"}
ARGS = ("--repo", SOURCE["repo"], "--ref", SOURCE["ref"], "--manifest", SOURCE["manifest"])


def foreign_event(hub: HubFake, user: User, target: str, body: object) -> None:
    """A `settings.skills` event of the user written by another client."""
    org = private_org(hub, user)
    log = hub.orgs[org].log
    header = new_header(
        id=uuid7(),
        org=org,
        scope=ORG,
        scope_id=org,
        epoch=log.state.epoch(ORG, org),
        author=user.id,
        kind=orgskills.KIND,
        ts=now_ms_text(),
        lh=log.head.seq,
        ref=target,
    )
    hub.store_event(org, seal_event(hub.org_key(org, user), header, body_json(body), user.identity.sig))


def test_an_admin_sets_and_clears_the_source_and_the_override(tool: Tool, hub: HubFake, account: User) -> None:
    org, wg = private_org(hub, account), default_wg(hub, account)
    hub.hooks[("GET", f"/v1/orgs/{org}/audit")] = lambda body, request: (200, {"rows": []})
    shown = tool.run("org", "skills", "show", "--org", org)[1]
    assert (shown["org_source"], shown["used"], shown["admin"], shown["recent"]) == (None, None, True, [])
    code, saved = tool.run("org", "skills", "set", "--org", org, *ARGS)
    assert code == 0, saved
    assert (saved["status"], saved["source"], saved["wg_id"]) == ("set", SOURCE, None)
    event = hub.events[org][-1]["event"]
    assert (event["header"]["kind"], event["header"]["ref"]) == ("settings.skills", org)
    assert b"team-skills" not in b"".join(hub.bodies)  # sealed
    shown = tool.run("org", "skills", "show", "--org", org, "--wg", wg)[1]
    assert (shown["org_source"]["source"], shown["wg_override"], shown["used"]["origin"]) == (SOURCE, None, "org")
    override = ("--repo", "example-org/wg-skills", "--ref", "a" * 40, "--manifest", "s/skills.json")
    assert tool.run("org", "skills", "set", "--org", org, "--wg", wg, *override)[1]["status"] == "set"
    shown = tool.run("org", "skills", "show", "--org", org, "--wg", wg)[1]
    assert (shown["used"]["origin"], shown["used"]["source"]["repo"]) == ("wg", "example-org/wg-skills")
    assert hub.events[org][-1]["event"]["header"]["ref"] == wg
    assert tool.run("org", "skills", "clear", "--org", org, "--wg", wg)[1]["status"] == "removed"
    shown = tool.run("org", "skills", "show", "--org", org, "--wg", wg)[1]
    assert (shown["wg_override"]["status"], shown["used"]["origin"]) == ("removed", "org")
    tool.run("org", "skills", "clear", "--org", org)
    assert tool.run("org", "skills", "show", "--org", org, "--wg", wg)[1]["used"] is None


def test_the_newest_starts_and_a_stored_body_outside_the_contract(tool: Tool, hub: HubFake, account: User) -> None:
    org = private_org(hub, account)
    row: dict[str, Any] = {
        "seq": 3,
        "at": "2026-12-02T12:00:00.000Z",
        "actor_id": None,
        "actor_kind": "device",
        "action": "session.skills",
        "result": "ok",
        "org_id": org,
        "wg_id": None,
        "task_id": uuid7(),
        "session_id": uuid7(),
        "device_id": None,
        "target_kind": "session",
        "target_id": "s",
        "detail": {"outcome": "loaded", "origin": "org", "sha": "b" * 40, "setting": None, "skills": 2, "error": None},
        "event_id": None,
    }
    queries: list[str] = []

    def audit(body: Any, request: Any) -> tuple[int, Any]:
        queries.append(str(request.query) if hasattr(request, "query") else "")
        taskless = {**row, "seq": 2, "task_id": None}
        return 200, {"rows": [row, {**row, "action": "session.failed"}, {"seq": "bad"}, taskless]}

    hub.hooks[("GET", f"/v1/orgs/{org}/audit")] = audit
    foreign_event(hub, account, org, {"source": {"repo": "x"}})
    shown = tool.run("org", "skills", "show", "--org", org)[1]
    assert [(r["outcome"], r["sha"], r["skills"]) for r in shown["recent"]] == [("loaded", "b" * 40, 2)] * 2
    # the task of a start with the link of its page, a start of no task without (`agent_platform.weblinks`)
    assert [r["url"] for r in shown["recent"]] == [f"{hub.origin}/o/{org}/t/{row['task_id']}", None]
    assert (shown["org_source"]["status"], shown["used"]["status"]) == ("invalid", "invalid")


def test_the_newest_starts_are_read_over_short_and_empty_pages(tool: Tool, hub: HubFake, account: User) -> None:
    """A page that ends early names the next one: `show` reads on until it has the newest starts or the hub names no
    further page, shows no more than `RECENT`, and refuses a cursor that repeats or is no text."""
    org = private_org(hub, account)
    row: dict[str, Any] = {
        "at": "2026-12-02T12:00:00.000Z",
        "actor_id": None,
        "actor_kind": "device",
        "action": "session.skills",
        "result": "ok",
        "org_id": org,
        "wg_id": None,
        "task_id": None,
        "session_id": uuid7(),
        "device_id": None,
        "target_kind": "session",
        "target_id": "s",
        "event_id": None,
    }

    def starts(*numbers: int) -> list[dict[str, Any]]:
        return [{**row, "seq": 100 - n, "detail": {"outcome": "loaded", "skills": n}} for n in numbers]

    pages: dict[str | None, dict[str, Any]] = {}
    asked: list[str | None] = []

    def audit(body: Any, request: Any) -> tuple[int, Any]:
        asked.append(request.query.get("before"))
        return 200, pages[asked[-1]]

    def shown() -> tuple[int, dict[str, Any]]:
        asked.clear()
        code, answer = tool.run("org", "skills", "show", "--org", org)
        return code, answer

    hub.hooks[("GET", f"/v1/orgs/{org}/audit")] = audit
    pages.update({None: {"rows": [], "next_before": "a"}, "a": {"rows": starts(1), "next_before": "b"}})
    pages["b"] = {"rows": starts(2), "next_before": None}
    assert [r["skills"] for r in shown()[1]["recent"]] == [1, 2]
    assert asked == [None, "a", "b"]
    pages["a"] = {"rows": starts(*range(15)), "next_before": "b"}
    pages["b"] = {"rows": starts(*range(15, 30)), "next_before": "c"}
    assert [r["skills"] for r in shown()[1]["recent"]] == list(range(orgskills.RECENT))
    assert asked == [None, "a", "b"]
    for cursor in ("a", 7):
        pages["a"] = {"rows": [], "next_before": cursor}
        code, answer = shown()
        assert (code != 0, answer["reason"]) == (True, "response_invalid"), cursor


def test_the_arguments_and_the_admin_right(tool: Tool, hub: HubFake, account: User, tmp_path: Path) -> None:
    org = private_org(hub, account)
    for argv, reason in (
        (("--repo", "no slash", "--ref", "main", "--manifest", "s.json"), "repo_invalid"),
        (("--repo", "a/b", "--ref", "../x", "--manifest", "s.json"), "ref_invalid"),
        (("--repo", "a/b", "--ref", "main", "--manifest", ".claude/s.json"), "manifest_invalid"),
    ):
        answer = tool.run("org", "skills", "set", "--org", org, *argv)[1]
        assert (answer["error"], answer["reason"]) == ("invalid_argument", reason), argv
    assert tool.run("org", "skills", "show", "--org", "x")[1]["error"] == "invalid_argument"
    other, _bob, team, team_wg = reader(tool, hub, tmp_path)
    assert tool.run("org", "skills", "set", "--org", org, "--wg", team_wg, *ARGS)[1]["reason"] == "wg_not_in_org"
    hub.hooks[("GET", f"/v1/orgs/{team}/audit")] = lambda body, request: (200, {"rows": []})
    assert other.run("org", "skills", "set", "--org", team, *ARGS)[1]["error"] == "not_admin"
    assert other.run("org", "skills", "show", "--org", team)[1]["admin"] is False


def test_the_setting_a_workgroup_uses() -> None:
    """The workgroup's override, else the organization's setting, an unreadable one too; a removed one is none."""
    org, wg = uuid7(), uuid7()
    found: dict[str, dict[str, Any]] = {}
    assert orgskills._used(found, org, wg) is None
    found[org] = {"status": "unreadable"}
    assert orgskills._used(found, org, wg) == {"origin": "org", "status": "unreadable"}
    found[wg] = {"status": "removed"}
    assert orgskills._used(found, org, wg) == {"origin": "org", "status": "unreadable"}
    found[wg] = {"status": "set"}
    assert orgskills._used(found, org, wg) == {"origin": "wg", "status": "set"}
    assert orgskills._used(found, org, None) == {"origin": "org", "status": "unreadable"}


def test_other_kinds_are_left_out_and_a_locked_newest_event_is_unreadable(monkeypatch: Any) -> None:
    """A newest event whose key the account does not hold may name a source; the runner keeps it as unreadable, so
    `show` reports it as the setting in use instead of an older one (ADR-433 section 1)."""
    org = uuid7()
    events = [
        {"seq": 1, "kind": orgskills.KIND, "ref": org, "body": {"source": SOURCE}, "id": "a", "author": "u"},
        {"seq": 2, "kind": "org.profile", "ref": org, "body": {"source": None}, "id": "b", "author": "u"},
        {"seq": 3, "kind": orgskills.KIND, "ref": org, "body": {"source": SOURCE}, "id": "c", "author": "u"},
    ]
    monkeypatch.setattr(orgskills, "pull", lambda *_args: (events, 3))
    monkeypatch.setattr(orgskills, "open_all", lambda *_args: (events, 1))
    found, skipped = orgskills.settings(object(), org)  # type: ignore[arg-type]
    assert (found, skipped) == ({org: {"status": "set", "seq": 3, "source": SOURCE, "author": "u", "setting": "c"}}, 1)
    events.append({"seq": 4, "kind": orgskills.KIND, "ref": org, "locked": True, "id": "d", "author": "u"})
    found, _skipped = orgskills.settings(object(), org)  # type: ignore[arg-type]
    assert found == {org: {"status": "unreadable", "seq": 4, "source": None, "author": "u", "setting": "d"}}


def test_the_rules_of_a_body() -> None:
    assert orgskills.source_of({"source": SOURCE}) == SOURCE
    assert orgskills.source_of({"source": None}) is None
    for body in (
        None,
        {},
        {"source": "x"},
        {"source": {**SOURCE, "repo": 7}},
        {"source": {**SOURCE, "manifest": None}},
        {"source": {"repo": "a/b"}},
        {"source": {**SOURCE, "repo": "no slash"}},
    ):
        assert orgskills.source_of(body) is False
    assert orgskills.manifest_ok("a/b/skills.json") is True
    assert orgskills.manifest_ok("a/CLAUDE.md") is True  # only read by the runner, never installed into a session
    for path in ("", "a" * 256, "a//b", ".x", "a/.claude/s.json", "a\\b", "ä.json"):
        assert orgskills.manifest_ok(path) is False
