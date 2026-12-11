"""Schema coverage for optional pr-guard configuration blocks."""

from __future__ import annotations

import json
import re

import pytest

from agent_cli.pr_guard_config import (
    PrGuardConfigError,
    PrGuardLookupError,
    company_accounts,
    fetch_trusted_pr_guard,
    load_pr_guard_config,
    one_review_for,
)

pytestmark = pytest.mark.no_pg

PATH = ".github/workflows/pr.yml"
BASE = {
    "schema": "pr-guard/v1",
    "a38": {"enforce": [], "exclude": [], "default": "enforce"},
}


def _config(environment_approval: object) -> dict:
    return {**BASE, "environment_approval": environment_approval}


def _drain_config(held_run_drain: object) -> dict:
    return {**BASE, "held_run_drain": held_run_drain}


def test_company_accounts_are_normalized_and_read_from_the_trusted_config() -> None:
    """ADR-113: the logins of company accounts whose commits must name a human co-author."""
    config = load_pr_guard_config(json.dumps({**BASE, "company_accounts": ["Acme-Bot", "dfx"]}))
    assert config["company_accounts"] == ["acme-bot", "dfx"]
    assert company_accounts(config) == frozenset({"acme-bot", "dfx"})
    assert company_accounts(load_pr_guard_config(json.dumps(BASE))) == frozenset()
    assert company_accounts(None) == frozenset()
    assert company_accounts({"company_accounts": "acme-bot"}) == frozenset()
    assert company_accounts({"company_accounts": ["ACME", 7]}) == frozenset({"acme"})
    for broken in (["acme-bot", "ACME-BOT"], ["-bad"], "acme-bot"):
        with pytest.raises(PrGuardConfigError):
            load_pr_guard_config(json.dumps({**BASE, "company_accounts": broken}))


def test_company_accounts_accept_the_bot_login_of_a_github_app() -> None:
    """ADR-681: the company account of a team organization is a GitHub App, ``<slug>[bot]``."""
    config = load_pr_guard_config(
        json.dumps({**BASE, "company_accounts": ["Acme-Agent[bot]", "acme-bot"]})
    )
    assert config["company_accounts"] == ["acme-agent[bot]", "acme-bot"]
    assert company_accounts(config) == frozenset({"acme-agent[bot]", "acme-bot"})
    with pytest.raises(PrGuardConfigError, match=r"duplicate login 'ACME-AGENT\[bot\]'"):
        load_pr_guard_config(json.dumps({**BASE, "company_accounts": ["acme-agent[bot]", "ACME-AGENT[bot]"]}))
    for broken in (
        ["[bot]"],
        ["-acme[bot]"],
        ["acme--agent[bot]"],
        ["acme[bot][bot]"],
        ["acme[BOT]"],
        ["acme [bot]"],
        [7],
    ):
        with pytest.raises(PrGuardConfigError, match=r"optionally followed by \[bot\]"):
            load_pr_guard_config(json.dumps({**BASE, "company_accounts": broken}))


def test_one_review_authors_never_list_a_bot() -> None:
    """A bot opens pull requests for every person of its organization, so it never earns one review."""
    with pytest.raises(PrGuardConfigError) as caught:
        load_pr_guard_config(json.dumps({**BASE, "one_review_authors": ["acme-agent[bot]"]}))
    assert "[bot]" not in str(caught.value)
    assert one_review_for({"one_review_authors": ["dfx"]}, "acme-agent[bot]") is False


def test_valid_held_run_drain_is_normalized() -> None:
    config = load_pr_guard_config(
        json.dumps(_drain_config({"enabled": True}))
    )
    assert config["held_run_drain"] == {"enabled": True}


def test_omitted_held_run_drain_is_not_normalized() -> None:
    config = load_pr_guard_config(json.dumps(BASE))
    assert "held_run_drain" not in config


@pytest.mark.parametrize(
    "drain",
    [
        {"enabled": True, "extra": True},
        {"enabled": "true"},
    ],
)
def test_invalid_held_run_drain_fails_closed(drain: object) -> None:
    with pytest.raises(PrGuardConfigError):
        load_pr_guard_config(json.dumps(_drain_config(drain)))


def test_omitted_environment_approval_is_not_normalized() -> None:
    config = load_pr_guard_config(json.dumps(BASE))
    assert "environment_approval" not in config


def test_inclusive_environment_approval_bounds_are_accepted() -> None:
    long_environment = "e" * 255
    long_path = ".github/workflows/" + ("p" * 233) + ".yml"
    paths = [f".github/workflows/w{i}.yml" for i in range(64)]
    paths[0] = long_path
    config = load_pr_guard_config(
        json.dumps(
            _config(
                {
                    "enabled": True,
                    "environment": long_environment,
                    "workflows": paths,
                }
            )
        )
    )
    assert config["environment_approval"]["environment"] == long_environment
    assert config["environment_approval"]["workflows"] == paths


def test_valid_enabled_environment_approval_is_normalized() -> None:
    config = load_pr_guard_config(
        json.dumps(
            _config(
                {
                    "enabled": True,
                    "environment": "pr-ci",
                    "workflows": [PATH],
                }
            )
        )
    )
    assert config["environment_approval"] == {
        "enabled": True,
        "environment": "pr-ci",
        "workflows": [PATH],
    }


def test_disabled_environment_approval_allows_empty_workflows() -> None:
    config = load_pr_guard_config(
        json.dumps(
            _config(
                {"enabled": False, "environment": "pr-ci", "workflows": []}
            )
        )
    )
    assert config["environment_approval"] == {
        "enabled": False,
        "environment": "pr-ci",
        "workflows": [],
    }


@pytest.mark.parametrize(
    "approval",
    [
        {"environment": "pr-ci", "workflows": [PATH]},
        {"enabled": True, "workflows": [PATH]},
        {"enabled": True, "environment": "pr-ci"},
        {
            "enabled": True,
            "environment": "pr-ci",
            "workflows": [PATH],
            "extra": True,
        },
        {"enabled": "true", "environment": "pr-ci", "workflows": [PATH]},
        {"enabled": 1, "environment": "pr-ci", "workflows": [PATH]},
        {"enabled": True, "environment": "", "workflows": [PATH]},
        {"enabled": True, "environment": "x" * 256, "workflows": [PATH]},
        {"enabled": True, "environment": "pr-ci", "workflows": []},
        {
            "enabled": True,
            "environment": "pr-ci",
            "workflows": [PATH, PATH],
        },
        {
            "enabled": True,
            "environment": "pr-ci",
            "workflows": [".github/workflows/*.yml"],
        },
        {
            "enabled": True,
            "environment": "pr-ci",
            "workflows": [".github/workflows/pr-?.yml"],
        },
        {
            "enabled": True,
            "environment": "pr-ci",
            "workflows": [".github/workflows/pr[12].yml"],
        },
        {
            "enabled": True,
            "environment": "pr-ci",
            "workflows": [".github/workflows/../pr.yml"],
        },
        {
            "enabled": True,
            "environment": "pr-ci",
            "workflows": [".github/workflows/nested/pr.yml"],
        },
        [PATH],
        {
            "enabled": True,
            "environment": ["pr-ci"],
            "workflows": [PATH],
        },
        {"enabled": True, "environment": "pr-ci", "workflows": PATH},
        {"enabled": True, "environment": "pr-ci", "workflows": [1]},
        {
            "enabled": True,
            "environment": "pr-ci",
            "workflows": [f".github/workflows/w{i}.yml" for i in range(65)],
        },
        {
            "enabled": True,
            "environment": "pr-ci",
            "workflows": [PATH + ("x" * 240)],
        },
        {"enabled": False, "environment": "pr-ci", "workflows": [PATH, PATH]},
    ],
)
def test_invalid_environment_approval_fails_closed(approval: object) -> None:
    with pytest.raises(PrGuardConfigError):
        load_pr_guard_config(json.dumps(_config(approval)))


def test_unknown_top_level_key_fails_closed() -> None:
    payload = _config(
        {"enabled": True, "environment": "pr-ci", "workflows": [PATH]}
    )
    payload["extra"] = True
    with pytest.raises(PrGuardConfigError):
        load_pr_guard_config(json.dumps(payload))


def test_omitted_one_review_authors_keeps_the_two_review_standard() -> None:
    config = load_pr_guard_config(json.dumps(BASE))
    assert "one_review_authors" not in config
    assert one_review_for(config, "alice") is False
    assert one_review_for(None, "alice") is False
    assert one_review_for(config, "") is False


def test_empty_one_review_authors_is_valid_and_is_not_an_exception() -> None:
    config = load_pr_guard_config(json.dumps({**BASE, "one_review_authors": []}))
    assert config["one_review_authors"] == []
    assert one_review_for(config, "alice") is False


def test_one_review_authors_match_the_opener_case_insensitively() -> None:
    config = load_pr_guard_config(
        json.dumps({**BASE, "one_review_authors": ["Alice", "bob-1"]})
    )
    assert config["one_review_authors"] == ["alice", "bob-1"]
    assert one_review_for(config, "ALICE") is True
    assert one_review_for(config, "Bob-1") is True
    assert one_review_for(config, "carol") is False


def test_one_review_authors_rejects_bad_logins_and_duplicates() -> None:
    login_39 = "a" * 39
    accepted = load_pr_guard_config(
        json.dumps({**BASE, "one_review_authors": [login_39]})
    )
    assert accepted["one_review_authors"] == [login_39]
    rejected = (
        ["-alice"],
        ["alice-"],
        ["ali--ce"],
        ["alice_bob"],
        ["a" * 40],
        [""],
        [1],
        "alice",
        ["Alice", "alice"],
        ["a"] * 65,
    )
    for authors in rejected:
        with pytest.raises(PrGuardConfigError):
            load_pr_guard_config(json.dumps({**BASE, "one_review_authors": authors}))


def test_duplicate_json_key_fails_closed() -> None:
    raw = (
        '{"schema":"pr-guard/v1",'
        '"a38":{"enforce":[],"exclude":[],"default":"enforce"},'
        '"environment_approval":{"enabled":true,"enabled":false,'
        '"environment":"pr-ci","workflows":[".github/workflows/pr.yml"]}}'
    )
    with pytest.raises(PrGuardConfigError, match="duplicate key"):
        load_pr_guard_config(raw)


class _Completed:
    def __init__(self, code: int, out: str, err: str = "") -> None:
        self.returncode = code
        self.stdout = out
        self.stderr = err


def test_fetch_trusted_pr_guard_reads_the_default_branch_commit() -> None:
    seen: list[list[str]] = []
    body = json.dumps({**BASE, "one_review_authors": ["Alice"]})
    sha = "a" * 40

    def runner(argv: list[str]) -> _Completed:
        seen.append(argv)
        path = argv[-1]
        if path == "repos/acme/widget":
            return _Completed(0, json.dumps({"default_branch": "develop"}))
        if path == "repos/acme/widget/commits/develop":
            return _Completed(0, json.dumps({"sha": sha}))
        if path == f"repos/acme/widget/contents/.github/pr-guard.json?ref={sha}":
            return _Completed(0, body)
        raise AssertionError(argv)

    config = fetch_trusted_pr_guard(runner, "acme/widget")
    assert one_review_for(config, "alice") is True
    assert all("refs/heads/" not in " ".join(argv) for argv in seen)
    assert any(f"ref={sha}" in argv[-1] for argv in seen)


def test_fetch_trusted_pr_guard_duplicate_one_review_authors_is_not_an_exception() -> None:
    raw = (
        '{"schema":"pr-guard/v1",'
        '"a38":{"enforce":[],"exclude":[],"default":"enforce"},'
        '"one_review_authors":[],'
        '"one_review_authors":["alice"]}'
    )
    sha = "c" * 40

    def runner(argv: list[str]) -> _Completed:
        path = argv[-1]
        if path == "repos/acme/widget":
            return _Completed(0, json.dumps({"default_branch": "develop"}))
        if path == "repos/acme/widget/commits/develop":
            return _Completed(0, json.dumps({"sha": sha}))
        if path == f"repos/acme/widget/contents/.github/pr-guard.json?ref={sha}":
            return _Completed(0, raw)
        raise AssertionError(argv)

    config = fetch_trusted_pr_guard(runner, "acme/widget")
    assert config is None
    assert one_review_for(config, "alice") is False


def test_fetch_trusted_pr_guard_missing_file_is_not_an_exception() -> None:
    def runner(argv: list[str]) -> _Completed:
        path = argv[-1]
        if path == "repos/acme/widget":
            return _Completed(0, json.dumps({"default_branch": "develop"}))
        if path.endswith("/commits/develop"):
            return _Completed(0, json.dumps({"sha": "b" * 40}))
        return _Completed(1, "", "HTTP 404: Not Found")

    assert fetch_trusted_pr_guard(runner, "acme/widget") is None
    assert one_review_for(None, "alice") is False


@pytest.mark.parametrize("stream", ["stdout", "stderr"])
@pytest.mark.parametrize(
    "body",
    [
        '{"message":"Not Found","documentation_url":"https://docs.github.com/rest"}',
        '{"message": "Not Found"}',
    ],
)
def test_fetch_trusted_pr_guard_json_only_404_is_a_missing_file(stream: str, body: str) -> None:
    def runner(argv: list[str]) -> _Completed:
        path = argv[-1]
        if path == "repos/acme/widget":
            return _Completed(0, json.dumps({"default_branch": "develop"}))
        if path.endswith("/commits/develop"):
            return _Completed(0, json.dumps({"sha": "b" * 40}))
        if stream == "stdout":
            return _Completed(1, body, "")
        return _Completed(1, "", body)

    assert fetch_trusted_pr_guard(runner, "acme/widget") is None


def test_fetch_trusted_pr_guard_longer_not_found_message_is_not_a_missing_file() -> None:
    sha = ("b" * 37) + "404"

    def runner(argv: list[str]) -> _Completed:
        path = argv[-1]
        if path == "repos/acme/widget":
            return _Completed(0, json.dumps({"default_branch": "develop"}))
        if path.endswith("/commits/develop"):
            return _Completed(0, json.dumps({"sha": sha}))
        return _Completed(1, "", json.dumps({"message": "Not Foundry"}))

    with pytest.raises(PrGuardLookupError):
        fetch_trusted_pr_guard(runner, "acme/widget")


def test_fetch_trusted_pr_guard_sha_containing_404_is_not_a_missing_file() -> None:
    sha = ("b" * 37) + "404"

    def runner(argv: list[str]) -> _Completed:
        path = argv[-1]
        if path == "repos/acme/widget":
            return _Completed(0, json.dumps({"default_branch": "develop"}))
        if path.endswith("/commits/develop"):
            return _Completed(0, json.dumps({"sha": sha}))
        return _Completed(
            1,
            "",
            f"HTTP 500 for repos/acme/widget/contents/.github/pr-guard.json?ref={sha}",
        )

    with pytest.raises(PrGuardLookupError):
        fetch_trusted_pr_guard(runner, "acme/widget")


def test_fetch_trusted_pr_guard_transport_error_is_not_a_missing_file() -> None:
    def runner(argv: list[str]) -> _Completed:
        return _Completed(1, "", "connection reset")

    with pytest.raises(PrGuardLookupError):
        fetch_trusted_pr_guard(runner, "acme/widget")


# --- every refusal of load_pr_guard_config ---------------------------------------------------------------

CONDITIONAL = ".github/workflows/conditional.yml"
LIFECYCLE = {"enabled": True, "auto_ready": False, "required_workflows": [PATH], "ignored_workflows": []}
DUPLICATED = "conditional workflow path invalid or duplicated"
UNBOUND = "conditional workflow needs exact branches or labels"


def _lifecycle(**changes: object) -> str:
    return json.dumps({**BASE, "lifecycle": {**LIFECYCLE, **changes}})


def _condition(**changes: object) -> dict:
    return {"workflow": CONDITIONAL, "base_branches": ["main"], "labels_any": [], **changes}


def test_a_lifecycle_with_conditional_workflows_and_their_checks_is_kept() -> None:
    labelled = _condition(workflow=".github/workflows/labelled.yml", base_branches=[], labels_any=["x"])
    conditions = [_condition(), labelled]
    checks = {PATH: ["ci"], CONDITIONAL: ["conditional"]}
    config = load_pr_guard_config(_lifecycle(conditional_workflows=conditions, required_checks=checks))
    assert config["lifecycle"] == {**LIFECYCLE, "conditional_workflows": conditions, "required_checks": checks}


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("[]", "pr-guard config must be a JSON object"),
        (json.dumps({**BASE, "schema": "pr-guard/v2"}), "schema must be pr-guard/v1"),
        (json.dumps({**BASE, "a38": []}), "a38 must be an object"),
        (json.dumps({**BASE, "a38": {**BASE["a38"], "default": "maybe"}}), "a38.default must be enforce|exclude"),
        (json.dumps({**BASE, "held_run_drain": []}), "held_run_drain must be an object"),
        (json.dumps({**BASE, "lifecycle": []}), "lifecycle must be an object"),
        (_lifecycle(conditional_workflows="all"), "conditional_workflows must be a bounded list"),
        (_lifecycle(conditional_workflows=["x"]), "conditional workflow must be an object"),
        (_lifecycle(conditional_workflows=[_condition(workflow=PATH)]), DUPLICATED),
        (_lifecycle(conditional_workflows=[_condition(workflow="ci.yml")]), DUPLICATED),
        (_lifecycle(conditional_workflows=[_condition(base_branches=[])]), UNBOUND),
        (_lifecycle(conditional_workflows=[_condition(labels_any=["x", "x"])]), UNBOUND),
        (_lifecycle(required_checks=[]), "required_checks must map required workflow paths to check names"),
        (_lifecycle(required_checks={CONDITIONAL: ["c"]}), "required_checks must map required workflow paths"),
        (_lifecycle(required_checks={PATH: []}), "required_checks needs bounded unique exact check names"),
        (_lifecycle(required_checks={PATH: ["ci", "ci"]}), "required_checks needs bounded unique exact check names"),
    ],
)
def test_each_refusal_of_the_config_names_its_reason(text: str, message: str) -> None:
    with pytest.raises(PrGuardConfigError, match=re.escape(message)):
        load_pr_guard_config(text)


def test_omitted_auto_merge_is_not_normalized() -> None:
    assert "auto_merge" not in load_pr_guard_config(json.dumps(BASE))


@pytest.mark.parametrize(
    "auto_merge",
    [
        {},
        {"bases": ["develop"]},
        {"protected_paths": ["deploy/**", "*.pem"]},
        {"bases": ["develop", "release/next"], "protected_paths": []},
        {"bases": [], "protected_paths": ["x" * 255]},
        {"protected_paths": [f"p{n}/**" for n in range(64)]},
    ],
)
def test_auto_merge_is_accepted_and_normalized(auto_merge: dict) -> None:
    """ADR-695 of the platform: a repository may add `auto_merge` without breaking the guard."""
    config = load_pr_guard_config(json.dumps({**BASE, "auto_merge": auto_merge}))
    assert config["auto_merge"] == auto_merge
    assert config["a38"] == BASE["a38"]


@pytest.mark.parametrize(
    ("auto_merge", "message"),
    [
        ([], "auto_merge must be an object"),
        ("develop", "auto_merge must be an object"),
        ({"bases": ["develop"], "merge": True}, "auto_merge has unknown keys: merge"),
        ({"bases": "develop"}, "auto_merge.bases must be an array"),
        ({"bases": ["dev*"]}, "auto_merge.bases[0] must be a bounded branch name"),
        ({"bases": ["develop", "develop"]}, "auto_merge.bases contains duplicate branch 'develop'"),
        ({"bases": [""]}, "auto_merge.bases[0] must be a non-empty string"),
        ({"protected_paths": "deploy/**"}, "auto_merge.protected_paths must be an array of at most 64 patterns"),
        ({"protected_paths": ["x"] * 65}, "auto_merge.protected_paths must be an array of at most 64 patterns"),
        ({"protected_paths": [""]}, "must contain glob patterns of 1-255 printable characters"),
        ({"protected_paths": ["x" * 256]}, "must contain glob patterns of 1-255 printable characters"),
        ({"protected_paths": ["a\nb"]}, "must contain glob patterns of 1-255 printable characters"),
        ({"protected_paths": [7]}, "must contain glob patterns of 1-255 printable characters"),
        ({"protected_paths": ["a/**", "a/**"]}, "auto_merge.protected_paths contains a duplicate pattern"),
    ],
)
def test_auto_merge_out_of_form_fails_closed(auto_merge: object, message: str) -> None:
    with pytest.raises(PrGuardConfigError, match=re.escape(message)):
        load_pr_guard_config(json.dumps({**BASE, "auto_merge": auto_merge}))
