"""The Cloudflare Pages token of the agent tool against the hub double (CFP-01, ADR-524 sections 2 and 3):
`credentials set-cloudflare-pages` (the token only on standard input; the account, the projects and the release as
options; the stored list and release kept without `--project` / `--release`) and the list, which shows the projects
and the released workgroups but never the token or the account."""

from __future__ import annotations

import json
from typing import Any, cast

import pytest

from agent_platform import credentials, creds
from agent_platform.errors import PlatformError

from .conftest import Tool
from .hubfake import HubFake, User

TOKEN = "CFPAGESCANARY-token-0123456789"
ACCOUNT = "0123456789abcdef0123456789abcdef"
WG = "01930001-0000-7000-8000-0000000000aa"
WG2 = "01930001-0000-7000-8000-0000000000bb"
SET = ("credentials", "set-cloudflare-pages", "--account", ACCOUNT)


def stored(tool: Tool) -> dict[str, Any]:
    (row,) = [row for row in tool.run("credentials", "list")[1]["credentials"] if row["kind"] == "cloudflare_pages"]
    return cast(dict[str, Any], row)


def test_the_token_is_stored_from_stdin_with_its_projects_and_release(tool: Tool, hub: HubFake, account: User) -> None:
    code, answer = tool.run(
        *SET, "--project", "app-stg", "--project", "app-prd", "--project", "app-prd", "--release", WG, stdin=TOKEN + "\n"
    )
    assert code == 0, answer
    assert answer == {
        "ok": True,
        "stored": True,
        "version": 1,
        "kind": "cloudflare_pages",
        "projects": ["app-prd", "app-stg"],
        "wgs": [WG],
    }
    row = stored(tool)
    assert (row["status"], row["projects"], row["wgs"]) == ("verified", ["app-prd", "app-stg"], [WG])
    # a new token without --project and --release keeps both
    code, answer = tool.run(*SET, stdin=f"renewed-{TOKEN}")
    assert (code, answer["version"], answer["projects"], answer["wgs"]) == (0, 2, ["app-prd", "app-stg"], [WG])
    # --project replaces the list, --release the release
    code, answer = tool.run(*SET, "--project", "app-dev", "--release", WG2, stdin=TOKEN)
    assert (code, answer["projects"], answer["wgs"]) == (0, ["app-dev"], [WG2])
    listed = json.dumps(tool.run("credentials", "list")[1])
    assert TOKEN not in listed
    assert ACCOUNT not in listed  # the account is never shown either
    record = json.dumps(hub.credentials[(account.id, "cloudflare_pages")])
    assert TOKEN not in record  # sealed: the hub never sees it
    assert ACCOUNT not in record
    assert tool.run("credentials", "delete", "--kind", "cloudflare_pages")[1] == {
        "ok": True,
        "kind": "cloudflare_pages",
        "deleted": True,
    }


def test_a_first_token_needs_its_projects(tool: Tool, account: User) -> None:
    code, answer = tool.run(*SET, "--release", WG, stdin=TOKEN)
    assert (code, answer["error"], answer["reason"]) == (1, "invalid_argument", "cloudflare_pages_projects")
    assert TOKEN not in json.dumps(answer)
    assert all(row["kind"] != "cloudflare_pages" for row in tool.run("credentials", "list")[1]["credentials"])


@pytest.mark.parametrize(
    ("argv", "stdin", "reason"),
    [
        ((*SET, "--project", "app"), "", "cloudflare_pages"),
        ((*SET, "--project", "app"), "with space", "cloudflare_pages"),
        ((*SET, "--project", "App"), TOKEN, "cloudflare_pages"),
        ((*SET, "--project", "-app"), TOKEN, "cloudflare_pages"),
        (("credentials", "set-cloudflare-pages", "--account", "ACCOUNT", "--project", "app"), TOKEN, "cloudflare_pages"),
        (("credentials", "set-cloudflare-pages", "--account", "0123", "--project", "app"), TOKEN, "cloudflare_pages"),
        ((*SET, "--project", "app", "--release", "no-uuid"), TOKEN, None),
    ],
)
def test_wrong_input_is_refused_and_never_echoed(
    tool: Tool, account: User, argv: tuple[str, ...], stdin: str, reason: str | None
) -> None:
    code, answer = tool.run(*argv, stdin=stdin)
    assert (code != 0, answer["error"]) == (True, "invalid_argument")
    if reason is not None:
        assert answer["reason"] == reason
    if stdin:
        assert stdin not in json.dumps(answer)


def test_too_many_projects_or_workgroups_are_refused(tool: Tool, account: User) -> None:
    projects = [arg for index in range(51) for arg in ("--project", f"app-{index}")]
    _code, answer = tool.run(*SET, *projects, stdin=TOKEN)
    assert (answer["error"], answer["reason"]) == ("invalid_argument", "cloudflare_pages")
    wgs = [arg for index in range(51) for arg in ("--release", f"01930001-0000-7000-8000-0000000001{index:02x}")]
    _code, answer = tool.run(*SET, "--project", "app", *wgs, stdin=TOKEN)
    assert (answer["error"], answer["reason"]) == ("invalid_argument", "wg")


@pytest.mark.parametrize(
    ("body", "valid"),
    [
        ({"api_token": TOKEN, "account_id": ACCOUNT, "projects": ["app"]}, True),
        ({"api_token": TOKEN, "account_id": ACCOUNT, "projects": ["app", "b"], "use": {"wgs": [WG]}}, True),
        ({"api_token": TOKEN, "account_id": ACCOUNT, "projects": []}, False),
        ({"api_token": TOKEN, "account_id": ACCOUNT, "projects": ["app", "app"]}, False),
        ({"api_token": TOKEN, "account_id": ACCOUNT, "projects": "app"}, False),
        ({"api_token": TOKEN, "account_id": ACCOUNT.upper(), "projects": ["app"]}, False),
        ({"api_token": TOKEN, "account_id": ACCOUNT}, False),
        ({"api_token": TOKEN, "account_id": ACCOUNT, "projects": ["app"], "use": {"wgs": [WG, WG]}}, False),
        ({"api_token": TOKEN, "account_id": ACCOUNT, "projects": ["app"], "zone": "x"}, False),
    ],
)
def test_bodies_follow_the_contract(body: dict[str, Any], valid: bool) -> None:
    assert credentials.valid_body("cloudflare_pages", body) is valid
    if valid:
        assert creds.summary("cloudflare_pages", body) == {
            "projects": body["projects"],
            "wgs": body.get("use", {"wgs": []})["wgs"],
        }


def test_the_guard_keeps_the_stored_list_and_release_and_refuses_a_body_it_cannot_complete() -> None:
    keep = creds._keep_pages([])
    body: dict[str, Any] = {"api_token": TOKEN, "account_id": ACCOUNT}
    with pytest.raises(PlatformError) as nothing_stored:
        keep(body, None, None)
    assert nothing_stored.value.fields["reason"] == "cloudflare_pages_projects"
    with pytest.raises(PlatformError) as without_list:
        keep(body, None, {"api_token": "old"})
    assert without_list.value.fields["reason"] == "cloudflare_pages_projects"
    keep(body, None, {"projects": ["app"], "use": {"wgs": [WG]}})
    assert body == {"api_token": TOKEN, "account_id": ACCOUNT, "projects": ["app"], "use": {"wgs": [WG]}}
    released = {"api_token": TOKEN, "account_id": ACCOUNT, "use": {"wgs": [WG2]}}
    creds._keep_pages([WG2])(released, None, {"projects": ["app"], "use": {"wgs": [WG]}})
    assert released["use"] == {"wgs": [WG2]}  # a new release replaces the stored one
    broken: dict[str, Any] = {"api_token": TOKEN, "account_id": ACCOUNT}
    with pytest.raises(PlatformError) as invalid:
        keep(broken, None, {"projects": ["Not-Valid"]})
    assert invalid.value.fields["reason"] == "cloudflare_pages"
