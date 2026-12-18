"""`scripts/github_enforcement_inventory.py`: the read-only inventory, its findings and the dry-run plan of hub-only
merges. GitHub is a fake opener here; no test reaches the network, and the fixtures hold no personal data."""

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


def test_without_the_hub_app_and_the_outage_team_the_plan_is_blocked() -> None:
    target = m.Target(None, None, TARGET.exports)
    assert {"hub_app_missing", "outage_team_missing"} <= codes(snapshot_of({}), target)
    assert m.plan(["agent"], None, TEAM)[-1].startswith("# BLOCKED")
    assert "# agent: develop takes the merge queue or this ruleset" in "\n".join(m.plan(["agent"], HUB_APP, TEAM))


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


# --- plan, exports, scan and the entry point --------------------------------------------------------------------


def test_the_update_ruleset_holds_one_rule_starts_disabled_and_bypasses_only_through_pull_requests() -> None:
    body = m.update_ruleset(["develop", "main"], HUB_APP, TEAM)
    assert body["enforcement"] == "disabled"
    assert [rule["type"] for rule in body["rules"]] == ["update"]
    assert body["bypass_actors"] == [HUB, OUTAGE]
    assert body["conditions"]["ref_name"]["include"] == ["refs/heads/develop", "refs/heads/main"]


def test_the_plan_respects_repositories_without_staging_and_main_only() -> None:
    layout = m.Layout(main_only=frozenset({"main-only-repo"}))
    text = "\n".join(m.plan(["docs", "main-only-repo", "app"], HUB_APP, TEAM, layout))
    assert text.startswith("# DRY RUN")
    rulesets = [json.loads(block.split("\nJSON")[0]) for block in text.split("<<'JSON'\n")[1:]]
    assert [r["conditions"]["ref_name"]["include"] for r in rulesets] == [
        ["refs/heads/develop", "refs/heads/main"],
        ["refs/heads/main"],
        ["refs/heads/develop", "refs/heads/staging", "refs/heads/main"],
    ]
    assert text.count("enforcement=disabled  # rollback") == 3
    with pytest.raises(ValueError, match="not a repository name"):
        m.plan(["../x"], HUB_APP, TEAM)


def test_the_public_defaults_name_no_private_repository() -> None:
    assert set(m.PUBLIC_REPOS) == {"agent", "app", "front-api", "wallet-api", "packages", "docs"}
    assert m.Layout().branches("docs") == ("develop", "main")
    assert m.Layout().branches("agent") == ("develop", "staging", "main")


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


def staged_snapshot() -> dict[str, Any]:
    """A snapshot of today's state as the stages read it: one owner who is no outage administrator, a write team, a
    write person, a release ruleset with one approval and a bypass, and a readable outage team of two."""
    snapshot = snapshot_of(
        {
            "repo": ok({"allow_auto_merge": True}),
            "rulesets": ok(
                [
                    {"id": 1, "name": "main", "enforcement": "active", "source_type": "Repository"},
                    {"id": 3, "name": "org-wide", "enforcement": "active", "source_type": "Organization"},
                ]
            ),
            "collaborators": ok([OWNER, OUTAGE_MEMBER, {"login": "dev-one", "type": "User", "role_name": "write"}]),
            "teams": ok([OUTAGE_TEAM, {"id": 5, "slug": "devs", "permission": "push"}]),
        },
        {
            "org": ok({"default_repository_permission": "write"}),
            "workflow_permissions": ok(
                {"default_workflow_permissions": "write", "can_approve_pull_request_reviews": True}
            ),
            "admins": ok([{"login": "owner"}, {"login": "outage-member"}]),
        },
    )
    snapshot["outage_team"] = {
        "slug": "outage",
        "team": ok({"id": TEAM}),
        "members": ok([{"login": "outage-member"}, {"login": "second"}]),
    }
    return snapshot


MAIN_EXPORT = {
    "name": "main",
    "target": "branch",
    "enforcement": "active",
    "conditions": {"ref_name": {"include": ["refs/heads/main"], "exclude": []}},
    "rules": [{"type": "deletion"}, {"type": "pull_request", "parameters": {"required_approving_review_count": 1}}],
    "bypass_actors": [{"actor_type": "OrganizationAdmin", "actor_id": 1, "bypass_mode": "pull_request"}],
}


def test_the_stages_carry_out_the_target_and_each_has_its_rollback() -> None:
    scripts = m.stages(staged_snapshot(), {"repo": {"main": MAIN_EXPORT}}, HUB_APP)
    assert sorted(scripts) == sorted(
        f"stage-{n}.{kind}sh"
        for n in ("3-settings", "4-update-rulesets", "5-rulesets", "6-triage")
        for kind in ("", "rollback.")
    )
    assert all(text.startswith("#!/usr/bin/env bash\n") and "set -euo pipefail" in text for text in scripts.values())
    settings, undo = scripts["stage-3-settings.sh"], scripts["stage-3-settings.rollback.sh"]
    assert "default_workflow_permissions=read -F can_approve_pull_request_reviews=false" in settings
    assert "repos/DFXswiss/repo -F allow_auto_merge=false" in settings
    assert "default_repository_permission=write" in undo
    assert "allow_auto_merge=true" in undo
    update = scripts["stage-4-update-rulesets.sh"]
    created = json.loads(update.split("<<'JSON'\n")[1].split("\nJSON")[0])
    assert created == m.update_ruleset(["develop", "staging", "main"], HUB_APP, TEAM)
    assert "enforcement=active" in update
    assert "enforcement=disabled" in scripts["stage-4-update-rulesets.rollback.sh"]
    rulesets = scripts["stage-5-rulesets.sh"]
    assert "rulesets/3" not in rulesets  # an organization ruleset is not changed per repository
    new = json.loads(rulesets.split("<<'JSON'\n")[1].split("\nJSON")[0])
    assert new["bypass_actors"] == []
    assert new["rules"][1]["parameters"]["required_approving_review_count"] == 0
    old = json.loads(scripts["stage-5-rulesets.rollback.sh"].split("<<'JSON'\n")[1].split("\nJSON")[0])
    assert (old["rules"], old["bypass_actors"]) == (MAIN_EXPORT["rules"], MAIN_EXPORT["bypass_actors"])
    triage, back = scripts["stage-6-triage.sh"], scripts["stage-6-triage.rollback.sh"]
    assert "orgs/DFXswiss/memberships/owner -f role=member" in triage
    assert "memberships/outage-member" not in triage
    assert "orgs/DFXswiss/teams/devs/repos/DFXswiss/repo -f permission=triage" in triage
    assert "teams/outage/" not in triage
    assert "collaborators/dev-one -f permission=triage" in triage
    assert "collaborators/owner" not in triage
    assert "collaborators/outage-member" not in triage
    assert "teams/devs/repos/DFXswiss/repo -f permission=push" in back
    assert "collaborators/dev-one -f permission=write" in back
    assert "memberships/owner -f role=admin" in back


def test_a_develop_ruleset_keeps_its_approvals() -> None:
    develop = {**MAIN_EXPORT, "conditions": {"ref_name": {"include": ["refs/heads/develop"]}}}
    scripts = m.stages(staged_snapshot(), {"repo": {"1": develop}}, HUB_APP)
    new = json.loads(scripts["stage-5-rulesets.sh"].split("<<'JSON'\n")[1].split("\nJSON")[0])
    assert new["rules"][1]["parameters"]["required_approving_review_count"] == 1
    assert new["bypass_actors"] == []


@pytest.mark.parametrize(
    ("change", "message"),
    [
        (lambda s, e: s.pop("outage_team"), "hub App"),
        (lambda s, e: s["outage_team"]["members"]["data"].append({"login": "third"}), "outage_team_too_large"),
        (lambda s, e: e.clear(), "has no export"),
        (lambda s, e: s["organization"].update(admins={"status": 403, "unreadable": True}), "owners is unreadable"),
        (
            lambda s, e: s["repositories"]["repo"]["teams"]["data"].append(
                {"id": 9, "slug": "x;rm", "permission": "push"}
            ),
            "not a GitHub login",
        ),
    ],
)
def test_the_stages_are_blocked_without_what_they_need(
    change: Callable[[dict[str, Any], dict[str, Any]], Any], message: str
) -> None:
    snapshot, exports = staged_snapshot(), {"repo": {"main": MAIN_EXPORT}}
    change(snapshot, exports)
    with pytest.raises(m.Blocked, match=message):
        m.stages(snapshot, exports, HUB_APP)
    with pytest.raises(m.Blocked, match="hub App"):
        m.stages(staged_snapshot(), {"repo": {"main": MAIN_EXPORT}}, None)


def test_main_writes_the_stage_scripts_or_says_blocked(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    snap = tmp_path / "snapshot.json"
    snap.write_text(json.dumps(staged_snapshot()))
    exports = tmp_path / "exports"
    (exports / "repo").mkdir(parents=True)
    (exports / "repo" / "main.json").write_text(json.dumps(MAIN_EXPORT))
    out = tmp_path / "stages"
    args = ["stages", str(snap), "--ruleset-export", str(exports), "--out", str(out)]
    assert m.main([*args, "--hub-app-id", str(HUB_APP)]) == 0
    assert len(list(out.iterdir())) == 8
    assert m.main(args) == 1
    assert "BLOCKED" in capsys.readouterr().out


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
    assert m.main(["plan", "--repo", "x", "--main-only", "x", "--hub-app-id", "1", "--outage-team-id", "2"]) == 0
    assert '"include": ["refs/heads/main"]' in capsys.readouterr().out
    (tmp_path / "src" / "r" / ".github" / "workflows").mkdir(parents=True)
    (tmp_path / "src" / "r" / ".github" / "workflows" / "w.yml").write_text("run: gh pr merge 1\n")
    assert m.main(["scan", str(tmp_path / "src")]) == 0
    assert capsys.readouterr().out == "r/w.yml: merges\n"
