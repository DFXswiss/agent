"""The Loki login of the agent tool against the hub double (LOKI-01, ADR-440 sections 2 and 3): `credentials set-loki`
(the password only on standard input, the URL, the user and the release as options, the stored release kept without
`--release`), `credentials release-loki` (only the release changes), the list, which shows the URL, the user and the
released workgroups but never the password, and `credentials delete --kind loki`."""

from __future__ import annotations

import json
from typing import Any, cast

import pytest

from agent_platform import credentials, creds

from .conftest import Tool
from .hubfake import HubFake, User

URL = "https://logs.example.com"
USER = "someone-platform"
PASSWORD = "LOKICANARY password with spaces 0123"
WG = "01930001-0000-7000-8000-0000000000aa"
WG2 = "01930001-0000-7000-8000-0000000000bb"
SET = ("credentials", "set-loki", "--user", USER, "--url")


def stored(tool: Tool) -> dict[str, Any]:
    (row,) = [row for row in tool.run("credentials", "list")[1]["credentials"] if row["kind"] == "loki"]
    return cast(dict[str, Any], row)


def test_the_login_is_stored_from_stdin_and_released_to_workgroups(tool: Tool, hub: HubFake, account: User) -> None:
    code, answer = tool.run(*SET, URL + "/", "--release", WG2, "--release", WG, stdin=f"{PASSWORD}\n")
    assert code == 0, answer
    assert answer == {
        "ok": True,
        "stored": True,
        "version": 1,
        "kind": "loki",
        "url": URL,
        "user": USER,
        "wgs": [WG, WG2],
    }
    row = stored(tool)
    assert (row["status"], row["url"], row["user"], row["wgs"]) == ("verified", URL, USER, [WG, WG2])
    # a new password without --release keeps the release; a Windows line end is dropped too
    code, answer = tool.run(*SET, URL, stdin=f"renewed-{PASSWORD}\r\n")
    assert (code, answer["version"], answer["wgs"]) == (0, 2, [WG, WG2])
    # only the release changes
    code, answer = tool.run("credentials", "release-loki", "--wg", WG)
    assert (code, answer["version"], answer["wgs"]) == (0, 3, [WG])
    assert stored(tool)["wgs"] == [WG]
    code, answer = tool.run("credentials", "release-loki", "--none")
    assert (code, answer["kind"], answer["wgs"]) == (0, "loki", [])
    assert stored(tool)["wgs"] == []
    listed = json.dumps(tool.run("credentials", "list")[1])
    assert PASSWORD not in listed
    record = json.dumps(hub.credentials[(account.id, "loki")])
    assert PASSWORD not in record  # sealed: the hub never sees it
    assert USER not in record
    assert tool.run("credentials", "delete", "--kind", "loki")[1] == {"ok": True, "kind": "loki", "deleted": True}
    assert [row for row in tool.run("credentials", "list")[1]["credentials"] if row["kind"] == "loki"] == []


@pytest.mark.parametrize(
    ("argv", "stdin", "reason"),
    [
        ((*SET, URL), "", "loki"),
        ((*SET, URL), "\n", "loki"),
        ((*SET, URL), f"{PASSWORD}\nmore\n", "loki"),
        ((*SET, URL), "tab\tinside", "loki"),
        ((*SET, URL), "x" * 257, "loki"),
        ((*SET, "http://logs.example.com"), PASSWORD, "loki"),
        ((*SET, "https://logs.example.com/?x=1"), PASSWORD, "loki"),
        (("credentials", "set-loki", "--user", "some one", "--url", URL), PASSWORD, "loki"),
        ((*SET, URL, "--release", "no-uuid"), PASSWORD, None),
        (("credentials", "release-loki"), "", "wg"),
        (("credentials", "release-loki", "--none", "--wg", WG), "", "wg"),
        (("credentials", "release-loki", "--wg", WG), "", "loki_missing"),
    ],
)
def test_wrong_input_is_refused_and_never_echoed(
    tool: Tool, account: User, argv: tuple[str, ...], stdin: str, reason: str | None
) -> None:
    code, answer = tool.run(*argv, stdin=stdin)
    assert (code != 0, answer["error"]) == (True, "invalid_argument")
    if reason is not None:
        assert answer["reason"] == reason
    assert PASSWORD not in json.dumps(answer)


def test_a_stored_debug_sign_in_is_no_loki_login(tool: Tool, account: User) -> None:
    """The two released kinds share one implementation but never each other's record."""
    code, _answer = tool.run(
        "credentials",
        "set-dfx-debug",
        "--address",
        "wallet",
        "--api-url",
        "https://api.example.com/v1",
        stdin="signature",
    )
    assert code == 0
    _code, answer = tool.run("credentials", "release-loki", "--wg", WG)
    assert answer["reason"] == "loki_missing"
    code, answer = tool.run("credentials", "release-dfx-debug", "--wg", WG)
    assert (code, answer["kind"], answer["wgs"]) == (0, "dfx_debug", [WG])


@pytest.mark.parametrize(
    ("body", "valid"),
    [
        ({"url": URL, "user": USER, "password": PASSWORD}, True),
        ({"url": URL + ":3100/loki-gw", "user": "a.b_c-d", "password": " ", "use": {"wgs": [WG]}}, True),
        ({"url": URL, "user": USER, "password": "x" * 256}, True),
        ({"url": URL, "user": USER, "password": "x" * 257}, False),
        ({"url": URL, "user": USER, "password": ""}, False),
        ({"url": URL, "user": USER, "password": "é"}, False),
        ({"url": URL, "user": "u" * 65, "password": PASSWORD}, False),
        ({"url": URL, "user": "a/b", "password": PASSWORD}, False),
        ({"url": "http://logs.example.com", "user": USER, "password": PASSWORD}, False),
        ({"url": URL, "user": USER, "password": PASSWORD, "use": {"wgs": [WG, WG]}}, False),
        ({"url": URL, "user": USER}, False),
        ({"url": URL, "user": USER, "password": PASSWORD, "token": "x"}, False),
    ],
)
def test_bodies_follow_the_contract(body: dict[str, Any], valid: bool) -> None:
    assert credentials.valid_body("loki", body) is valid


def test_the_summary_never_shows_the_password() -> None:
    body = {"url": URL, "user": USER, "password": PASSWORD}
    assert creds.summary("loki", body) == {"url": URL, "user": USER, "wgs": []}
    assert creds.summary("loki", {**body, "use": {"wgs": [WG]}})["wgs"] == [WG]
    assert creds.RELEASED_KINDS["dfx_debug"] is credentials.valid_dfx_debug
    assert creds.RELEASED_KINDS["loki"] is credentials.valid_loki
