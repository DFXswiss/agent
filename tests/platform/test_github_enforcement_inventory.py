"""`scripts/github_enforcement_inventory.py`: the read-only inventory, its findings and the dry-run plan of hub-only
merges. GitHub is a fake opener here; no test reaches the network, and the fixtures hold no personal data."""

from __future__ import annotations

import email.message
import importlib.util
import io
import json
import sys
import urllib.error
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


class Answer(io.BytesIO):
    def __init__(self, body: Any, status: int = 200) -> None:
        super().__init__(json.dumps(body).encode())
        self.status = status


def fake(answers: Mapping[str, tuple[int, Any]], seen: list[urllib.request.Request]) -> Callable[..., Any]:
    """Answers by path (without the query); an unknown path is refused with 403 like an admin-only read."""

    def opener(request: urllib.request.Request) -> Answer:
        seen.append(request)
        path = request.full_url.removeprefix(m.API).split("?")[0]
        status, body = answers.get(path, (403, {"message": "Resource not accessible by integration"}))
        if status != 200:
            raise urllib.error.HTTPError(
                request.full_url, status, "refused", email.message.Message(), io.BytesIO(json.dumps(body).encode())
            )
        return Answer(body, status)

    return opener


def test_the_client_only_reads() -> None:
    seen: list[urllib.request.Request] = []
    client = m.Client("t", fake({}, seen))
    m.inventory(client, "example", ["repo"])
    assert seen
    assert {request.get_method() for request in seen} == {"GET"}
    assert all(call.startswith("GET /") for call in client.calls)
    for verb in ("post", "put", "patch", "delete", "request"):
        assert not hasattr(client, verb)
    with pytest.raises(ValueError, match="not an API path"):
        client.get("https://example.invalid/x")


def test_a_refused_read_is_unreadable_never_empty() -> None:
    client = m.Client(None, fake({"/repos/example/repo": (404, {"message": "Not Found"})}, []))
    snapshot = m.inventory(client, "example", ["repo"])
    repo = snapshot["repositories"]["repo"]
    assert repo["repo"] == {"status": 404, "unreadable": True, "message": "Not Found"}
    assert repo["collaborators"]["unreadable"] is True
    assert snapshot["authenticated"] is False
    codes = {f.code for f in m.judge(snapshot, HUB_APP, "outage")}
    assert {"repo_unreadable", "rulesets_unreadable", "collaborators_unreadable", "org_unreadable"} <= codes
    assert "branch_unprotected" not in codes


def snapshot_of(repo: Mapping[str, Any], org: Mapping[str, Any] | None = None) -> dict[str, Any]:
    ok: Callable[[Any], dict[str, Any]] = lambda data: {"status": 200, "data": data}  # noqa: E731
    base_org = {
        "org": ok({"default_repository_permission": "read"}),
        "workflow_permissions": ok({"default_workflow_permissions": "read", "can_approve_pull_request_reviews": False}),
        **{k: ok([]) for k in ("admins", "outside_collaborators", "teams", "installations", "rulesets")},
        "custom_repository_roles": ok({"custom_roles": []}),
        "actions_permissions": ok({}),
    }
    base_repo = {
        "repo": ok({"allow_auto_merge": False}),
        "rulesets": ok(
            [
                {"id": 1, "name": "develop", "enforcement": "active"},
                {"id": 2, "name": m.UPDATE_RULESET, "enforcement": "active"},
            ]
        ),
        "ruleset_details": {"1": ok({"name": "develop", "bypass_actors": []})},
        "branch_rules": {"develop": ok([{"type": "pull_request"}, {"type": "update"}])},
        "classic_protection": {"develop": {"status": 404, "unreadable": True, "message": "Branch not protected"}},
        "collaborators": ok([]),
        "teams": ok([]),
        "keys": ok([]),
    }
    return {
        "organization": {**base_org, **(org or {})},
        "repositories": {"repo": {**base_repo, **repo}},
    }


def codes(snapshot: Mapping[str, Any], app: int | None = HUB_APP, team: str | None = "outage") -> set[str]:
    return {f.code for f in m.judge(snapshot, app, team)}


def test_the_target_state_has_no_finding() -> None:
    assert codes(snapshot_of({})) == set()


def test_without_the_hub_app_and_the_outage_team_the_plan_is_blocked() -> None:
    assert codes(snapshot_of({}), None, None) == {"hub_app_missing", "outage_team_missing"}
    assert m.plan(["agent"], None, TEAM)[-1].startswith("# BLOCKED")


def test_native_auto_merge_and_write_people_are_findings() -> None:
    found = codes(
        snapshot_of(
            {
                "repo": {"status": 200, "data": {"allow_auto_merge": True}},
                "collaborators": {
                    "status": 200,
                    "data": [
                        {"login": "p", "type": "User", "role_name": "write"},
                        {"login": "q", "type": "User", "role_name": "triage"},
                        {"login": "b", "type": "Bot", "role_name": "admin"},
                    ],
                },
                "teams": {"status": 200, "data": [{"slug": "dev", "permission": "push", "parent": {"slug": "all"}}]},
            }
        )
    )
    assert {"native_auto_merge", "human_write", "team_write"} <= found
    detail = [
        f.detail
        for f in m.judge(
            snapshot_of(
                {
                    "teams": {
                        "status": 200,
                        "data": [{"slug": "dev", "permission": "maintain", "parent": {"slug": "all"}}],
                    }
                }
            ),
            HUB_APP,
            "outage",
        )
    ]
    assert "dev (maintain, nested in all)" in detail


@pytest.mark.parametrize(
    ("ruleset", "actor", "allowed"),
    [
        (m.UPDATE_RULESET, {"actor_type": "Integration", "actor_id": HUB_APP, "bypass_mode": "pull_request"}, True),
        (m.UPDATE_RULESET, {"actor_type": "Integration", "actor_id": HUB_APP, "bypass_mode": "always"}, False),
        (m.UPDATE_RULESET, {"actor_type": "Integration", "actor_id": 15368, "bypass_mode": "pull_request"}, False),
        (m.UPDATE_RULESET, {"actor_type": "Team", "actor_id": TEAM, "bypass_mode": "pull_request"}, True),
        (m.UPDATE_RULESET, {"actor_type": "OrganizationAdmin", "actor_id": 1, "bypass_mode": "pull_request"}, False),
        ("develop", {"actor_type": "Integration", "actor_id": HUB_APP, "bypass_mode": "pull_request"}, False),
        ("develop", {"actor_type": "OrganizationAdmin", "actor_id": 1, "bypass_mode": "pull_request"}, False),
    ],
)
def test_only_the_update_ruleset_carries_bypass_actors(ruleset: str, actor: dict[str, Any], allowed: bool) -> None:
    detail = {"status": 200, "data": {"name": ruleset, "bypass_actors": [actor]}}
    found = codes(snapshot_of({"ruleset_details": {"1": detail}}))
    assert ("bypass_actor" not in found) is allowed


def test_unprotected_disabled_and_missing_update_rules_are_findings() -> None:
    found = codes(
        snapshot_of(
            {
                "rulesets": {"status": 200, "data": [{"id": 1, "name": "develop", "enforcement": "disabled"}]},
                "branch_rules": {"develop": {"status": 200, "data": []}},
            }
        )
    )
    assert {"no_active_ruleset", "update_restriction_missing", "branch_unprotected"} <= found


def test_org_settings_that_let_actions_write_or_approve_are_findings() -> None:
    org = {
        "org": {"status": 200, "data": {"default_repository_permission": "write"}},
        "workflow_permissions": {
            "status": 200,
            "data": {"default_workflow_permissions": "write", "can_approve_pull_request_reviews": True},
        },
    }
    assert {"base_permission", "actions_can_approve", "actions_token_write"} <= codes(snapshot_of({}, org))


def test_the_update_ruleset_holds_one_rule_starts_disabled_and_bypasses_only_through_pull_requests() -> None:
    body = m.update_ruleset(["develop", "main"], HUB_APP, TEAM)
    assert body["enforcement"] == "disabled"
    assert [rule["type"] for rule in body["rules"]] == ["update"]
    assert {a["bypass_mode"] for a in body["bypass_actors"]} == {"pull_request"}
    assert body["conditions"]["ref_name"]["include"] == ["refs/heads/develop", "refs/heads/main"]


def test_the_plan_respects_repositories_without_staging_and_main_only() -> None:
    layout = m.Layout(main_only=frozenset({"main-only-repo"}))
    text = "\n".join(m.plan(["docs", "main-only-repo", "app"], HUB_APP, TEAM, layout))
    with pytest.raises(ValueError, match="not a repository name"):
        m.plan(["../x"], HUB_APP, TEAM)
    assert text.startswith("# DRY RUN")
    rulesets = [json.loads(block.split("\nJSON")[0]) for block in text.split("<<'JSON'\n")[1:]]
    includes = [r["conditions"]["ref_name"]["include"] for r in rulesets]
    assert includes == [
        ["refs/heads/develop", "refs/heads/main"],
        ["refs/heads/main"],
        ["refs/heads/develop", "refs/heads/staging", "refs/heads/main"],
    ]
    assert text.count("enforcement=disabled  # rollback") == 3


def test_a_ruleset_answer_without_bypass_actors_is_unreadable_not_clean() -> None:
    detail = {"status": 200, "data": {"name": "develop"}}
    assert "bypass_unreadable" in codes(snapshot_of({"ruleset_details": {"1": detail}}))


def test_a_custom_role_with_write_flags_counts_as_write() -> None:
    person = {"login": "p", "type": "User", "role_name": "release-helper", "permissions": {"push": True}}
    found = codes(snapshot_of({"collaborators": {"status": 200, "data": [person]}}))
    assert "human_write" in found
    triage = {"login": "t", "type": "User", "role_name": "triage", "permissions": {"triage": True, "pull": True}}
    assert "human_write" not in codes(snapshot_of({"collaborators": {"status": 200, "data": [triage]}}))


def test_scan_names_workflows_that_can_change_a_ref(tmp_path: Path) -> None:
    flows = tmp_path / "repo" / ".github" / "workflows"
    flows.mkdir(parents=True)
    (flows / "publish.yaml").write_text("permissions:\n  contents: write\nrun: git push origin main\n")
    (flows / "guard.yml").write_text("on:\n  pull_request_target:\n")
    (flows / "lint.yml").write_text("on: push\npermissions:\n  contents: read\n")
    assert m.scan(tmp_path) == ["repo/guard.yml: pull_request_target", "repo/publish.yaml: pushes_ref,contents_write"]


def test_main_writes_a_snapshot_and_findings_fail_on_gaps(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    out = tmp_path / "snapshot.json"
    assert m.main(["inventory", "--out", str(out), "--repo", "docs"], fake({}, [])) == 0
    assert json.loads(out.read_text())["schema"] == "github-enforcement-inventory/v1"
    assert m.main(["findings", str(out)]) == 1
    assert "hub_app_missing" in capsys.readouterr().out
    assert m.main(["plan", "--repo", "docs"]) == 0
    capsys.readouterr()
    assert m.main(["plan", "--repo", "x", "--main-only", "x", "--hub-app-id", "1", "--outage-team-id", "2"]) == 0
    assert '"include": ["refs/heads/main"]' in capsys.readouterr().out


def test_the_public_defaults_name_no_private_repository() -> None:
    assert set(m.PUBLIC_REPOS) == {"agent", "app", "front-api", "wallet-api", "packages", "docs"}
    assert m.Layout().branches("docs") == ("develop", "main")
    assert m.Layout().branches("agent") == ("develop", "staging", "main")
