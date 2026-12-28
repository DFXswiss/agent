"""`scripts/github_enforcement_inventory.py`: the read-only inventory and its findings. GitHub is a fake opener here; no
test reaches the network, and the fixtures hold no personal data."""

from __future__ import annotations

import email.message
import importlib.util
import io
import json
import runpy
import sys
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Mapping
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[2]


def load() -> ModuleType:
    spec = importlib.util.spec_from_file_location(
        "github_enforcement_inventory_under_test", ROOT / "scripts" / "github_enforcement_inventory.py"
    )
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


m = load()
HUB_APP = 900001
TEAM = 700001
HUB = {"actor_type": "Integration", "actor_id": HUB_APP, "bypass_mode": "pull_request"}
OUTAGE = {"actor_type": "Team", "actor_id": TEAM, "bypass_mode": "pull_request"}
REFUSED = (403, {"message": "Resource not accessible by integration"})


class Answer(io.BytesIO):
    def __init__(self, body: bytes, status: int = 200) -> None:
        super().__init__(body)
        self.status = status


Route = Callable[[str, Mapping[str, str]], tuple[int, Any]]


def fake(routes: Mapping[str, tuple[int, Any] | Route], seen: list[urllib.request.Request]) -> Callable[..., Any]:
    """Answers by path; a route may be a function of the query. An unknown path is refused like an admin-only read."""

    def opener(request: urllib.request.Request) -> Answer:
        seen.append(request)
        url = urllib.parse.urlsplit(request.full_url)
        query = dict(urllib.parse.parse_qsl(url.query))
        route = routes.get(url.path, REFUSED)
        status, body = route(url.path, query) if callable(route) else route
        raw = body if isinstance(body, bytes) else json.dumps(body).encode()
        if status != 200:
            raise urllib.error.HTTPError(request.full_url, status, "refused", email.message.Message(), io.BytesIO(raw))
        return Answer(raw, status)

    return opener


def ok(data: Any) -> dict[str, Any]:
    return {"status": 200, "data": data}


# --- the client -------------------------------------------------------------------------------------------------


def test_the_client_only_reads() -> None:
    seen: list[urllib.request.Request] = []
    client = m.Client("t", fake({}, seen))
    m.inventory(client, "example", ["repo"])
    assert seen
    assert {request.get_method() for request in seen} == {"GET"}
    assert {request.get_header("Authorization") for request in seen} == {"Bearer t"}
    assert all(call.startswith("GET /") for call in client.calls)
    for verb in ("post", "put", "patch", "delete", "request"):
        assert not hasattr(client, verb)
    with pytest.raises(ValueError, match="not an API path"):
        client.get("https://example.invalid/x")


def test_a_success_read_and_every_page_of_a_list() -> None:
    def pages(_path: str, query: Mapping[str, str]) -> tuple[int, Any]:
        return 200, [{"n": i} for i in range(100 if query["page"] == "1" else 5)]

    routes: dict[str, Any] = {
        "/one": (200, {"a": 1}),
        "/list": pages,
        "/installs": (200, {"installations": [{"id": 1}]}),
        "/object": (200, {"no": "list"}),
        "/endless": (200, [{}] * 100),
    }
    client = m.Client(None, fake(routes, []))
    assert client.get("/one").record() == ok({"a": 1})
    assert len(client.pages("/list").body) == 105
    assert client.pages("/installs").record() == ok([{"id": 1}])
    assert client.pages("/object").record() == {"status": 0, "unreadable": True, "message": "the answer is no list"}
    endless = client.pages("/endless").record()
    assert endless["unreadable"] is True
    assert "list not complete" in endless["message"]
    assert client.pages("/refused").record()["status"] == 403


def test_a_refusal_whose_body_is_no_json_is_unreadable_with_its_status() -> None:
    client = m.Client(None, fake({"/x": (502, b"<html>bad gateway</html>")}, []))
    assert client.get("/x").record() == {"status": 502, "unreadable": True, "message": ""}


def test_a_refused_read_is_unreadable_never_empty() -> None:
    client = m.Client(None, fake({"/repos/example/repo": (404, {"message": "Not Found"})}, []))
    snapshot = m.inventory(client, "example", ["repo"])
    repo = snapshot["repositories"]["repo"]
    assert repo["repo"] == {"status": 404, "unreadable": True, "message": "Not Found"}
    assert repo["collaborators"]["unreadable"] is True
    assert snapshot["authenticated"] is False
    codes = {f.code for f in m.judge(snapshot, m.Target(HUB_APP, TEAM))}
    assert {"repo_unreadable", "rulesets_unreadable", "collaborators_unreadable", "org_unreadable"} <= codes
    assert {"branch_rules_unreadable", "classic_protection_unreadable", "deploy_keys_unreadable"} <= codes
    assert "branch_unprotected" not in codes


def test_the_inventory_reads_each_ruleset_and_refuses_a_bad_name() -> None:
    routes = {
        "/repos/example/repo/rulesets": (200, [{"id": 5, "name": "develop", "enforcement": "active"}]),
        "/repos/example/repo/rulesets/5": (200, {"name": "develop", "rules": [{"type": "pull_request"}]}),
    }
    snapshot = m.inventory(m.Client(None, fake(routes, [])), "example", ["repo"])
    assert snapshot["repositories"]["repo"]["ruleset_details"] == {
        "5": ok({"name": "develop", "rules": [{"type": "pull_request"}]})
    }
    with pytest.raises(ValueError, match="not a repository name"):
        m.read_repo(m.Client(None, fake({}, [])), "example", "../x", m.Layout())


# --- findings ---------------------------------------------------------------------------------------------------

UPDATE = {
    "name": m.UPDATE_RULESET,
    "enforcement": "active",
    "rules": [{"type": "update"}],
    "bypass_actors": [HUB, OUTAGE],
}
TARGET = m.Target(HUB_APP, TEAM, {"repo": {"1": {"bypass_actors": []}}}, frozenset({"owner", "outage-member"}))
OWNER = {"login": "owner", "type": "User", "role_name": "admin", "permissions": {"admin": True}}
OUTAGE_MEMBER = {"login": "outage-member", "type": "User", "role_name": "maintain", "permissions": {"maintain": True}}
OUTAGE_TEAM = {"id": TEAM, "slug": "outage", "permission": "maintain"}


def snapshot_of(repo: Mapping[str, Any], org: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """The target state as GitHub shows it: the owner and the outage team with its member keep their roles."""
    base_org = {
        "org": ok({"default_repository_permission": "read"}),
        "workflow_permissions": ok({"default_workflow_permissions": "read", "can_approve_pull_request_reviews": False}),
        "admins": ok([{"login": "owner"}]),
        **{k: ok([]) for k in ("outside_collaborators", "teams", "installations", "rulesets")},
        "custom_repository_roles": ok({"custom_roles": []}),
        "actions_permissions": ok({}),
    }
    base_repo = {
        "repo": ok({"allow_auto_merge": False}),
        "rulesets": ok([{"id": 1, "name": "develop", "enforcement": "active"}, {"id": 2, "name": m.UPDATE_RULESET}]),
        "ruleset_details": {"1": ok({"name": "develop", "rules": [{"type": "pull_request"}]}), "2": ok(UPDATE)},
        "branch_rules": {
            "develop": ok([{"type": "pull_request", "ruleset_id": 1}, {"type": "update", "ruleset_id": 2}])
        },
        "classic_protection": {"develop": {"status": 404, "unreadable": True, "message": m.NOT_PROTECTED}},
        "collaborators": ok([OWNER, OUTAGE_MEMBER]),
        "teams": ok([OUTAGE_TEAM]),
        "keys": ok([]),
    }
    return {"organization": {**base_org, **(org or {})}, "repositories": {"repo": {**base_repo, **repo}}}


def codes(snapshot: Mapping[str, Any], target: Any = TARGET) -> set[str]:
    return {f.code for f in m.judge(snapshot, target)}


def test_the_target_state_has_no_finding() -> None:
    assert codes(snapshot_of({})) == set()


def test_only_the_outage_administrators_may_be_owners_and_keep_their_roles() -> None:
    without = m.Target(HUB_APP, TEAM, TARGET.exports)
    found = m.judge(snapshot_of({}), without)
    assert [(f.repo, f.code, f.detail) for f in found] == [
        ("org", "owner_not_outage_admin", "owner"),
        ("repo", "human_write", "outage-member (maintain)"),
    ]
    other_team = m.Target(HUB_APP, TEAM + 1, {"repo": {"1": {"bypass_actors": []}}}, TARGET.outage_admins)
    assert "team_write" in codes(snapshot_of({}), other_team)


def test_the_outage_team_and_its_members_come_from_github_never_from_a_typed_list() -> None:
    routes = {
        "/orgs/example/teams/outage": (200, {"id": TEAM, "slug": "outage"}),
        "/orgs/example/teams/outage/members": (200, [{"login": "owner"}, {"login": "outage-member"}]),
    }
    snapshot = m.inventory(m.Client(None, fake(routes, [])), "example", [], None, "outage")
    target = m.target_of(snapshot, HUB_APP, {})
    assert (target.outage_team_id, target.outage_admins) == (TEAM, frozenset({"owner", "outage-member"}))
    assert m._judge_outage(snapshot) == []
    with pytest.raises(ValueError, match="not a team slug"):
        m.read_outage_team(m.Client(None, fake({}, [])), "example", "../x")


def test_an_unreadable_missing_or_large_outage_team_is_a_finding() -> None:
    unreadable = m.inventory(m.Client(None, fake({}, [])), "example", [], None, "outage")
    assert m.target_of(unreadable, HUB_APP, {}) == m.Target(HUB_APP, None, {})
    found = {f.code for f in m.judge(unreadable, m.target_of(unreadable, HUB_APP, {}))}
    assert {"outage_team_unreadable", "outage_team_missing"} <= found
    missing = snapshot_of({})
    assert m.target_of({**missing, "outage_team": None}, HUB_APP, {}).outage_team_id is None
    large = {
        **missing,
        "outage_team": {
            "slug": "outage",
            "team": ok({"id": TEAM}),
            "members": ok([{"login": "a"}, {"login": "b"}, {"login": "c"}]),
        },
    }
    assert [(f.code, f.detail) for f in m._judge_outage(large)] == [("outage_team_too_large", "3 members")]


def test_an_update_ruleset_that_misses_a_branch_is_a_finding() -> None:
    rules = {
        "develop": ok([{"type": "pull_request", "ruleset_id": 1}]),
        "main": ok([{"type": "pull_request", "ruleset_id": 1}, {"type": "update", "ruleset_id": 2}]),
        "staging": ok([{"type": "pull_request", "ruleset_id": 1}, {"type": "update", "ruleset_id": 9}]),
    }
    found = m.judge(snapshot_of({"branch_rules": rules}), TARGET)
    assert [(f.code, f.detail) for f in found] == [
        ("update_rule_missing", "develop"),
        ("update_rule_missing", "staging"),
    ]


def test_a_missing_hub_app_and_outage_team_are_findings() -> None:
    target = m.Target(None, None, TARGET.exports)
    assert {"hub_app_missing", "outage_team_missing"} <= codes(snapshot_of({}), target)


def test_no_command_and_no_finding_proposes_a_ruleset_or_the_removal_of_a_bypass(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """GitHub never holds the owner's merge by hand, so nothing creates or activates a ruleset without the owner's
    bypass (ADR-1921, amendment of 2026-12-27), whichever IDs are given."""
    with pytest.raises(SystemExit) as end:
        m.main(["plan", "--hub-app-id", str(HUB_APP), "--outage-team-id", str(TEAM)])
    assert end.value.code == 2
    assert capsys.readouterr().out == ""
    source = (ROOT / "scripts" / "github_enforcement_inventory.py").read_text(encoding="utf-8")
    for words in ("--method", "enforcement=", "bypass_mode="):
        assert words not in source
    admin = {"actor_type": "OrganizationAdmin", "actor_id": 1, "bypass_mode": "always"}
    develop = ok({"name": "develop", "rules": [{"type": "pull_request"}], "bypass_actors": [admin]})
    branches = {"develop": ok([{"type": "pull_request"}]), "staging": ok([{"type": "deletion"}]), "main": ok([])}
    off = ok([{"id": 1, "name": "develop", "enforcement": "disabled"}])
    repo = {"rulesets": off, "ruleset_details": {"1": develop}, "branch_rules": branches}
    found = m.judge(snapshot_of(repo), m.Target(HUB_APP, TEAM, {}, TARGET.outage_admins))
    gaps = ("no_active_ruleset", "bypass_actor", "update_restriction_missing", "update_rule_missing")
    assert {f.code: f.action for f in found} == dict.fromkeys(
        (*gaps, "branch_unprotected", "no_pull_request_rule"), m.UNDECIDED
    )


def test_no_finding_asks_for_a_change_of_a_role_a_key_or_a_setting() -> None:
    """The owner decided that no role, key or setting on GitHub changes for hub-only merges (the runbook)."""
    org = {
        "org": ok({"default_repository_permission": "write"}),
        "workflow_permissions": ok({"default_workflow_permissions": "write", "can_approve_pull_request_reviews": True}),
    }
    repo = {
        "repo": ok({"allow_auto_merge": True}),
        "collaborators": ok([{"login": "p", "type": "User", "role_name": "write"}]),
        "teams": ok([{"slug": "dev", "permission": "push"}]),
        "keys": ok([{"id": 2, "read_only": False}]),
        "ruleset_details": {"2": ok({**UPDATE, "bypass_actors": [HUB]})},
    }
    members = ok([{"login": "a"}, {"login": "b"}, {"login": "c"}])
    snapshot = {**snapshot_of(repo, org), "outage_team": {"slug": "o", "team": ok({"id": TEAM}), "members": members}}
    found = m.judge(snapshot, m.Target(HUB_APP, None, TARGET.exports))
    of_org = ("base_permission", "actions_can_approve", "actions_token_write", "owner_not_outage_admin")
    outage = ("outage_team_too_large", "outage_team_missing")
    assert {f.code: f.action for f in found} == dict.fromkeys(
        (*of_org, *outage, "native_auto_merge", "human_write", "team_write", "deploy_key_write"), m.KEPT
    )


def test_repository_settings_findings() -> None:
    assert "native_auto_merge" in codes(snapshot_of({"repo": ok({"allow_auto_merge": True})}))
    assert "merge_settings_unreadable" in codes(snapshot_of({"repo": ok({})}))


def test_write_people_and_teams_are_findings() -> None:
    people = [
        {"login": "p", "type": "User", "role_name": "write"},
        {"login": "q", "type": "User", "role_name": "triage", "permissions": {"triage": True, "pull": True}},
        {"login": "b", "type": "Bot", "role_name": "admin"},
    ]
    teams = [
        {"slug": "dev", "permission": "maintain", "parent": {"slug": "all"}},
        {"slug": "ops", "permission": "push"},
        {"slug": "readers", "permission": "pull"},
    ]
    found = m.judge(snapshot_of({"collaborators": ok(people), "teams": ok(teams)}), TARGET)
    assert [(f.code, f.detail) for f in found] == [
        ("human_write", "p (write)"),
        ("team_write", "dev (maintain, nested in all)"),
        ("team_write", "ops (push)"),
    ]


def test_a_custom_role_with_write_flags_counts_as_write() -> None:
    person = {"login": "p", "type": "User", "role_name": "release-helper", "permissions": {"push": True}}
    assert "human_write" in codes(snapshot_of({"collaborators": ok([person])}))


def test_unreadable_people_lists_are_findings() -> None:
    refused = {"status": 403, "unreadable": True, "message": ""}
    assert {"collaborators_unreadable", "teams_unreadable"} <= codes(
        snapshot_of({"collaborators": refused, "teams": refused})
    )


@pytest.mark.parametrize(
    ("ruleset", "actor", "allowed"),
    [
        (UPDATE, HUB, True),
        (UPDATE, OUTAGE, True),
        (UPDATE, {**HUB, "bypass_mode": "always"}, False),
        (UPDATE, {**HUB, "actor_id": 15368}, False),
        (UPDATE, {**OUTAGE, "actor_id": TEAM + 1}, False),
        (UPDATE, {"actor_type": "OrganizationAdmin", "actor_id": 1, "bypass_mode": "pull_request"}, False),
        ({**UPDATE, "rules": [{"type": "update"}, {"type": "pull_request"}]}, HUB, False),
        ({"name": "develop", "rules": [{"type": "pull_request"}]}, HUB, False),
    ],
)
def test_only_the_update_only_ruleset_carries_the_two_bypass_actors(
    ruleset: dict[str, Any], actor: dict[str, Any], allowed: bool
) -> None:
    details = {"1": ok({**ruleset, "bypass_actors": [actor]}), "2": ok(UPDATE)}
    found = codes(snapshot_of({"ruleset_details": details}), m.Target(HUB_APP, TEAM))
    assert ("bypass_actor" not in found) is allowed


def test_the_update_ruleset_counts_only_active_and_with_the_update_rule_alone() -> None:
    disabled = {**UPDATE, "enforcement": "disabled"}
    mixed = {**UPDATE, "rules": [{"type": "update"}, {"type": "required_status_checks"}]}
    assert "update_restriction_missing" in codes(snapshot_of({"ruleset_details": {"2": ok(disabled)}}))
    assert "update_restriction_missing" in codes(snapshot_of({"ruleset_details": {"2": ok(mixed)}}))
    assert "update_restriction_missing" not in codes(snapshot_of({}))


def test_an_empty_or_missing_bypass_list_of_the_api_is_unreadable_and_an_export_decides() -> None:
    develop = ok({"name": "develop", "rules": [{"type": "pull_request"}], "bypass_actors": []})
    snapshot = snapshot_of({"ruleset_details": {"1": develop, "2": ok(UPDATE)}})
    assert "bypass_unreadable" in codes(snapshot, m.Target(HUB_APP, TEAM))
    assert "bypass_unreadable" not in codes(snapshot, m.Target(HUB_APP, TEAM, {"repo": {"develop": {}}}))
    admin = {"actor_type": "OrganizationAdmin", "actor_id": 1, "bypass_mode": "pull_request"}
    exported = m.Target(HUB_APP, TEAM, {"repo": {"1": {"bypass_actors": [admin]}}})
    assert "bypass_actor" in codes(snapshot, exported)
    refused = {"status": 403, "unreadable": True, "message": ""}
    assert "ruleset_unreadable" in codes(snapshot_of({"ruleset_details": {"1": refused, "2": ok(UPDATE)}}))


def test_branch_and_ruleset_list_findings() -> None:
    found = codes(
        snapshot_of(
            {
                "rulesets": ok([{"id": 1, "name": "develop", "enforcement": "disabled"}]),
                "ruleset_details": {"1": ok({"name": "develop", "rules": []})},
                "branch_rules": {"develop": ok([]), "main": ok([{"type": "deletion"}])},
            }
        )
    )
    assert {"no_active_ruleset", "update_restriction_missing", "branch_unprotected", "no_pull_request_rule"} <= found
    refused = {"status": 403, "unreadable": True, "message": ""}
    assert "rulesets_unreadable" in codes(snapshot_of({"rulesets": refused}))


@pytest.mark.parametrize(
    ("record", "code"),
    [
        ({"status": 200, "data": {}}, "classic_protection"),
        ({"status": 404, "unreadable": True, "message": "Not Found"}, "classic_protection_unreadable"),
        ({"status": 403, "unreadable": True, "message": ""}, "classic_protection_unreadable"),
        ({"status": 401, "unreadable": True, "message": ""}, "classic_protection_unreadable"),
    ],
)
def test_classic_protection_is_known_only_from_a_200_or_githubs_not_protected(
    record: dict[str, Any], code: str
) -> None:
    assert code in codes(snapshot_of({"classic_protection": {"develop": record}}))


def test_a_deploy_key_that_writes_is_a_finding() -> None:
    keys = [{"id": 1, "read_only": True}, {"id": 2, "read_only": False}]
    assert [f.detail for f in m.judge(snapshot_of({"keys": ok(keys)}), TARGET)] == ["key 2"]


def test_org_settings_findings() -> None:
    org = {
        "org": ok({"default_repository_permission": "write"}),
        "workflow_permissions": ok({"default_workflow_permissions": "write", "can_approve_pull_request_reviews": True}),
    }
    assert {"base_permission", "actions_can_approve", "actions_token_write"} <= codes(snapshot_of({}, org))
    assert "base_permission_unreadable" in codes(snapshot_of({}, {"org": ok({})}))
    refused = {"status": 401, "unreadable": True, "message": ""}
    assert {"workflow_permissions_unreadable", "teams_unreadable"} <= codes(
        snapshot_of({}, {"workflow_permissions": refused, "teams": refused})
    )


# --- layout, exports, scan and the entry point ------------------------------------------------------------------


def test_the_public_defaults_name_no_private_repository() -> None:
    assert m.Layout(main_only=frozenset({"main-only-repo"})).branches("main-only-repo") == ("main",)
    assert set(m.PUBLIC_REPOS) == {"agent", "app", "front-api", "wallet-api", "packages", "docs"}
    assert m.Layout().branches("docs") == ("develop", "main")
    assert m.Layout().branches("agent") == ("develop", "staging", "main")
    assert m.Layout().branches("packages") == ("develop", "staging", "main")


def test_exports_are_keyed_by_id_and_name(tmp_path: Path) -> None:
    (tmp_path / "repo").mkdir()
    (tmp_path / "repo" / "a.json").write_text(json.dumps({"id": 7, "name": "develop", "bypass_actors": []}))
    (tmp_path / "repo" / "b.json").write_text(json.dumps({"name": "main", "bypass_actors": []}))
    assert sorted(m.load_exports(tmp_path)["repo"]) == ["7", "develop", "main"]


def test_scan_names_workflows_that_look_like_they_change_a_ref(tmp_path: Path) -> None:
    flows = tmp_path / "repo" / ".github" / "workflows"
    flows.mkdir(parents=True)
    (flows / "publish.yaml").write_text("permissions:\n  contents: write\nrun: git push origin main\n")
    (flows / "guard.yml").write_text("on:\n  pull_request_target:\n")
    (flows / "script.yml").write_text("permissions: write-all\nscript: await github.rest.pulls.merge({})\n")
    (flows / "ref.yml").write_text("script: github.rest.git.updateRef({})\n")
    (flows / "review.yml").write_text("script: createReview({event: 'APPROVE'})\n")
    (flows / "lint.yml").write_text("on: push\npermissions:\n  contents: read\n")
    assert m.scan(tmp_path) == [
        "repo/guard.yml: pull_request_target",
        "repo/publish.yaml: pushes_ref,contents_write",
        "repo/ref.yml: pushes_ref",
        "repo/review.yml: approves",
        "repo/script.yml: merges,contents_write",
    ]


def test_the_script_runs_as_a_program(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(sys, "argv", ["github_enforcement_inventory.py", "scan", str(tmp_path)])
    with pytest.raises(SystemExit) as end:
        runpy.run_path(str(ROOT / "scripts" / "github_enforcement_inventory.py"), run_name="__main__")
    assert end.value.code == 0


def test_main_runs_every_command(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    out = tmp_path / "snapshot.json"
    assert m.main(["inventory", "--out", str(out), "--repo", "docs", "--outage-team", "outage"], fake({}, [])) == 0
    assert json.loads(out.read_text())["outage_team"]["slug"] == "outage"
    assert json.loads(out.read_text())["schema"] == "github-enforcement-inventory/v1"
    assert m.main(["findings", str(out)]) == 1
    assert "hub_app_missing" in capsys.readouterr().out
    exports = tmp_path / "exports"
    exports.mkdir()
    assert m.main(["findings", str(out), "--ruleset-export", str(exports), "--hub-app-id", "1"]) == 1
    capsys.readouterr()
    (tmp_path / "src" / "r" / ".github" / "workflows").mkdir(parents=True)
    (tmp_path / "src" / "r" / ".github" / "workflows" / "w.yml").write_text("run: gh pr merge 1\n")
    assert m.main(["scan", str(tmp_path / "src")]) == 0
    assert capsys.readouterr().out == "r/w.yml: merges\n"
