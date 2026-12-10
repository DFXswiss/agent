"""`credentials release-github` against the hub double (KONZEPT E-71 point 1B, ADR-636): the owner releases the own
GitHub connection - the primary `github` record the device wrote when it made the connection - to exactly these
workgroups, or to none; only the release changes, the token is never asked for or printed, a version a device wrote
meanwhile is never overwritten, and `github status` shows the released workgroups."""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any, cast

import pytest

from agent_platform import credentials, creds
from agent_platform.errors import PlatformError

from .conftest import Tool
from .hubfake import HubFake, User, now_ms_text
from .seeding import assign_device
from .test_devicereq import device_record

TOKEN = "gho_x"
BODY = {"token": TOKEN, "login": "octo", "user_id": 7, "scopes": ["repo"], "created_at": now_ms_text()}
WG = "01930001-0000-7000-8000-0000000000aa"
WG2 = "01930001-0000-7000-8000-0000000000bb"


def test_the_connection_is_released_to_workgroups_and_back(tool: Tool, hub: HubFake, account: User) -> None:
    _org, _wg, device = assign_device(tool, hub, account)
    device_record(hub, account, device, "github", BODY)
    assert tool.run("github", "status")[1]["wgs"] == []  # a new connection acts for no task
    code, answer = tool.run("credentials", "release-github", "--wg", WG2, "--wg", WG, "--wg", WG)
    assert code == 0, answer
    assert answer == {"ok": True, "stored": True, "version": 2, "kind": "github", "wgs": [WG, WG2]}
    status = tool.run("github", "status")[1]
    assert (status["status"], status["login"], status["wgs"], status["author"]) == (
        "connected",
        "octo",
        [WG, WG2],
        account.id,  # written again as the owner
    )
    code, answer = tool.run("credentials", "release-github", "--none")
    assert (code, answer["version"], answer["wgs"]) == (0, 3, [])
    assert tool.run("github", "status")[1]["wgs"] == []
    assert TOKEN not in json.dumps(tool.run("credentials", "list")[1])
    assert TOKEN not in json.dumps(hub.credentials[(account.id, "github")])  # sealed: the hub never sees it


@pytest.mark.parametrize(
    ("argv", "error", "reason"),
    [
        (("credentials", "release-github"), "invalid_argument", "wg"),
        (("credentials", "release-github", "--none", "--wg", WG), "invalid_argument", "wg"),
        (("credentials", "release-github", "--wg", WG), "not_found", "github_missing"),
    ],
)
def test_wrong_input_and_a_missing_connection_are_refused(
    tool: Tool, account: User, argv: tuple[str, ...], error: str, reason: str
) -> None:
    code, answer = tool.run(*argv)
    assert (code != 0, answer["error"], answer["reason"]) == (True, error, reason)
    if error == "not_found":
        assert "github connect" in answer["next"]  # the next step connects it


def test_a_record_that_does_not_open_is_not_released(tool: Tool, hub: HubFake, account: User) -> None:
    _org, _wg, device = assign_device(tool, hub, account)
    device_record(hub, account, device, "github", BODY, epoch=9)  # no credential key of that epoch
    code, answer = tool.run("credentials", "release-github", "--wg", WG)
    assert (code != 0, answer["error"], answer["reason"]) == (True, "not_found", "github_epoch_stale")


def test_make_primary_moves_nothing_from_a_missing_or_unopenable_primary_record(
    tool: Tool, hub: HubFake, account: User
) -> None:
    """`creds.github_release` (`github primary`, KONZEPT E-71 point 1B): no primary record, or one that does not open,
    has no release to move; the promotion is still asked for (here of an unknown record, which the hub refuses)."""
    _org, _wg, device = assign_device(tool, hub, account)
    unknown = "01930001-0000-7000-8000-0000000000cc"
    assert tool.run("github", "primary", "--identity", unknown)[1]["hub_error"] == "not_found"  # no primary record
    device_record(hub, account, device, "github", BODY, epoch=9)  # no credential key of that epoch
    assert tool.run("github", "primary", "--identity", unknown)[1]["hub_error"] == "not_found"


def test_a_refused_promotion_gives_the_release_back(tool: Tool, hub: HubFake, account: User) -> None:
    """Review 1 at 4856950: the release taken off the primary record for the move is given back when the hub refuses
    the promotion, so the record that stays primary keeps it."""
    _org, _wg, device = assign_device(tool, hub, account)
    device_record(hub, account, device, "github", BODY)
    assert tool.run("credentials", "release-github", "--wg", WG)[1]["wgs"] == [WG]
    unknown = "01930001-0000-7000-8000-0000000000cc"
    assert tool.run("github", "primary", "--identity", unknown)[1]["hub_error"] == "not_found"
    assert tool.run("github", "status")[1]["wgs"] == [WG]


def test_a_release_lost_after_the_promotion_names_its_remedy(monkeypatch: pytest.MonkeyPatch) -> None:
    """Review 2 at 4856950: the mark moved but the release could not be given to the new primary record - running
    `github primary` again would only promote, so the answer names the release to give again."""
    given: list[list[str]] = []
    promoted: list[bool] = []

    def release(_account: Any, _kind: str, args: Any) -> dict[str, Any]:
        given.append(list(args.wg))
        if args.wg:
            raise PlatformError("hub_refused", reason="github_changed")
        return {}

    monkeypatch.setattr(creds, "github_release", lambda _account: ("old", [WG]))
    monkeypatch.setattr(creds, "release_record", release)
    with pytest.raises(PlatformError) as refused:
        creds.move_github_release(cast(Any, object()), "new", lambda: promoted.append(True))
    assert refused.value.fields == {"reason": "github_release_not_moved", "wgs": [WG]}
    assert "credentials release-github --wg" in str(refused.value.to_json()["next"])
    assert (given, promoted) == ([[], [WG]], [True])


def test_a_release_that_cannot_be_given_back_names_its_remedy(monkeypatch: pytest.MonkeyPatch) -> None:
    """Review 1 at c2f5b90: the hub refuses the promotion and the release taken off for the move cannot be given back -
    running `github primary` again would find no release, so the answer names the workgroups instead."""
    given: list[list[str]] = []

    def release(_account: Any, _kind: str, args: Any) -> dict[str, Any]:
        given.append(list(args.wg))
        if args.wg:
            raise PlatformError("hub_refused", reason="github_changed")
        return {}

    def refused() -> None:
        raise PlatformError("hub_refused", reason="not_found")

    monkeypatch.setattr(creds, "github_release", lambda _account: ("old", [WG]))
    monkeypatch.setattr(creds, "release_record", release)
    with pytest.raises(PlatformError) as failed:
        creds.move_github_release(cast(Any, object()), "new", refused)
    assert failed.value.fields == {"reason": "github_release_not_given_back", "wgs": [WG]}
    assert "credentials release-github --wg" in str(failed.value.to_json()["next"])
    assert given == [[], [WG]]


def test_a_version_written_meanwhile_is_never_overwritten(
    tool: Tool, hub: HubFake, account: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The device stores a new version (a reconnect) between the opening and the write: the release refuses instead
    of writing the older body over it."""
    _org, _wg, device = assign_device(tool, hub, account)
    device_record(hub, account, device, "github", BODY)
    put = credentials.put_record

    def raced(account_: Any, kind: str, body: dict[str, Any], guard: Any = None) -> dict[str, Any]:
        device_record(hub, account, device, "github", {**BODY, "token": "gho_y"})
        return put(account_, kind, body, guard)

    monkeypatch.setattr(creds, "put_record", raced)
    code, answer = tool.run("credentials", "release-github", "--wg", WG)
    assert (code != 0, answer["error"], answer["reason"]) == (True, "hub_refused", "github_changed")
    assert tool.run("github", "status")[1]["wgs"] == []


def test_the_body_check_takes_only_a_well_formed_release() -> None:
    """`contracts/credentials/github.json` `use`: exactly `{wgs}`, distinct workgroup IDs, at most 50."""
    assert credentials.valid_github({**BODY, "use": {"wgs": [WG, WG2]}})
    assert credentials.valid_github({**BODY, "use": {"wgs": []}})
    many = [f"01930001-0000-7000-8000-0000000001{index:02x}" for index in range(51)]
    for use in (
        "all",
        {"wgs": [WG], "all": True},
        {"wgs": "x"},
        {"wgs": ["no-uuid"]},
        {"wgs": [WG, WG]},
        {"wgs": many},
    ):
        assert not credentials.valid_github({**BODY, "use": use}), use


def test_the_guard_refuses_a_stored_record_without_a_header(monkeypatch: pytest.MonkeyPatch) -> None:
    """The guard reads the version from the stored record's header; a stored record without one is a change too."""
    found: list[Any] = []

    def capture(_account: Any, _kind: str, _body: dict[str, Any], guard: Any = None) -> dict[str, Any]:
        found.append(guard)
        return {"stored": True, "version": 2}

    record = {"header": {"version": 1}}
    monkeypatch.setattr(creds, "fetch_record", lambda _account, _kind: record)
    monkeypatch.setattr(creds, "opened_body", lambda _account, _kind, _record: (1, record["header"], dict(BODY)))
    monkeypatch.setattr(creds, "put_record", capture)
    args = SimpleNamespace(wg=[WG], none=False)
    assert creds.release_github(cast(Any, object()), args)["wgs"] == [WG]
    (guard,) = found
    assert guard(BODY, {"header": {"version": 1}}, None) is None
    for stored in (None, {"header": {"version": 2}}, {"header": "x"}):
        with pytest.raises(PlatformError) as refused:
            guard(BODY, stored, None)
        assert refused.value.fields["reason"] == "github_changed"
