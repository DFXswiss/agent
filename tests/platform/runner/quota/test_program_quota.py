"""U-RUN-quota: the quota polling of the second agent program's subscription login (`quota.program_quota`; owner
decision of 2026-12-14: read exactly like the first program's subscription, `quota.subscription`).

Built like `test_program_renewal.py`: the runner's store, credential cache, keys and outbox are real. Replaced is only
what lies outside the runner: the usage endpoint the pinned program reads its windows from (an `httpx.MockTransport`
that answers the document form of openai/codex tag `rust-v0.166.0`, `codex-rs/codex-backend-openapi-models/src/models/
rate_limit_status_payload.rs`, `rate_limit_status_details.rs`, `rate_limit_window_snapshot.rs`) and the hub at the sync
client's HTTP level (`CredHub` of the credentials kit).
"""

from __future__ import annotations

import asyncio
import platform
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

import httpx
import pytest

from agent_runner.central import role
from agent_runner.config import PROGRAM_TOKEN_URL, PROGRAM_USAGE_URL, PROGRAM_VERSION
from agent_runner.credentials import cache, subscriptions
from agent_runner.login.program_login import KIND
from agent_runner.quota import program_quota, program_renewal
from agent_runner.quota.parsers import UsageInvalid, program_windows
from agent_runner.quota.subscription import POLL_S, UNAVAILABLE_S
from agent_runner.sessions.records import time_text
from agent_runner.sync.outbox import open_item

from ..credentials.kit import ALICE, Env, kit_env, make_record

NOW = 1_800_000_000.0
RECORD_ID = "01930001-0000-7000-8000-0000000000ab"
ACCESS = "access-SECRETMARK-quota-1"
REFRESH = "refresh-SECRETMARK-quota-1"
ACCOUNT = "acct-SECRETMARK-1"
SECRETS = (ACCESS, REFRESH, ACCOUNT)
FIVE_HOURS, WEEK = 5 * 3600, 7 * 24 * 3600


def document(primary: dict[str, Any] | None = None, secondary: dict[str, Any] | None = None) -> dict[str, Any]:
    """A usage document of the endpoint (module docstring)."""
    return {
        "plan_type": "plus",
        "rate_limit": {
            "allowed": True,
            "limit_reached": False,
            "primary_window": primary,
            "secondary_window": secondary,
        },
    }


def window(used: int, length: int, reset_at: int) -> dict[str, Any]:
    return {"used_percent": used, "limit_window_seconds": length, "reset_after_seconds": 60, "reset_at": reset_at}


USAGE = document(window(42, FIVE_HOURS, int(NOW) + 3600), window(7, WEEK, int(NOW) + 86_400))


class Endpoint:
    """The usage endpoint: each request takes the next answer."""

    def __init__(self) -> None:
        self.answers: list[httpx.Response] = []
        self.seen: list[httpx.Request] = []
        self.renewals: list[httpx.Response] = []
        """The next answers of the program's token endpoint, asked after a `401`; `503` without one."""
        self.exchanged = 0

    def handler(self, request: httpx.Request) -> httpx.Response:
        if str(request.url) == PROGRAM_TOKEN_URL:
            self.exchanged += 1
            return self.renewals.pop(0) if self.renewals else httpx.Response(503)
        self.seen.append(request)
        return self.answers.pop(0)


Body = Callable[[Env, Endpoint], Awaitable[None]]


def run(dsn: str, body: Body) -> None:
    async def main() -> None:
        async with kit_env(dsn) as env:
            await env.add_ck()
            await body(env, Endpoint())

    asyncio.run(main())


def login(**changes: Any) -> dict[str, Any]:
    return {
        "token": ACCESS,
        "refresh_token": REFRESH,
        "account_id": ACCOUNT,
        "expires_at": time_text(NOW + 3600),
        "kind": "oauth_login",
        **changes,
    }


def add(env: Env, body: dict[str, Any], *, version: int = 1) -> None:
    env.hub.records[(ALICE, KIND)] = make_record(
        body, kind=KIND, version=version, epoch=1, author="alice", record_id=RECORD_ID
    )


def central(_context: Any, _desired: Any) -> bool:
    """The device reads the quota it is elected for (`program_quota.here`)."""
    return True


def poller(env: Env, endpoint: Endpoint) -> program_quota.ProgramQuotaPoller:
    """The poller of a device that reads what the hub elects it for."""
    return program_quota.ProgramQuotaPoller(
        context=env.context,
        client=lambda: httpx.AsyncClient(transport=httpx.MockTransport(endpoint.handler)),
        central=central,
    )


def desired(*owners: str, api: int = program_quota.FAMILY_API, elected: bool = False) -> dict[str, Any]:
    """The device state of a hub; `elected`: one that takes the reading from whatever device it elects."""
    section: dict[str, Any] = {"api": api} | ({"family_elected": True} if elected else {})
    return {"quota_poll_owners": list(owners), "subscriptions": section}


async def quota_items(env: Env) -> list[dict[str, Any]]:
    rows = await env.rows("SELECT origin_seq, item_kind, body_ct FROM runner.outbox ORDER BY origin_seq")
    return [open_item(env.sync.storage_key, seq, kind, bytes(blob)) for seq, kind, blob in rows if kind == "quota"]


async def assert_no_secret(env: Env) -> None:
    """Neither the token, the refresh token nor the account is in the log, an outbox item or a request line."""
    rows = await env.rows("SELECT origin_seq, item_kind, body_ct FROM runner.outbox ORDER BY origin_seq")
    opened = repr([open_item(env.sync.storage_key, seq, kind, bytes(blob)) for seq, kind, blob in rows])
    for secret in SECRETS:
        assert secret not in env.log()
        assert secret not in opened


def test_a_reading_is_reported_under_the_family(store_dsn: str) -> None:
    async def body(env: Env, endpoint: Endpoint) -> None:
        add(env, login())
        endpoint.answers.append(httpx.Response(200, json=USAGE))
        await poller(env, endpoint).tick(desired(ALICE), NOW)
        [request] = endpoint.seen
        assert str(request.url) == PROGRAM_USAGE_URL == "https://chatgpt.com/backend-api/wham/usage"
        assert request.method == "GET"
        # the header set of the pinned client's read (client.rs lines 257 and 294-313): its User-Agent, the bearer
        # token and the account - and no Accept of its own (httpx's transport default `*/*` only)
        assert request.headers["authorization"] == f"Bearer {ACCESS}"
        assert request.headers["chatgpt-account-id"] == ACCOUNT
        assert request.headers["user-agent"] == program_quota.user_agent()
        assert request.headers["user-agent"].startswith(f"codex_cli_rs/{PROGRAM_VERSION} (")
        assert request.headers["user-agent"].endswith(") unknown")
        assert request.headers.get("accept", "*/*") == "*/*"
        [item] = await quota_items(env)
        assert item == {
            "owner_id": ALICE,
            "family": "openai",
            "windows": program_windows(USAGE),
            "fetched_at": time_text(NOW),
        }
        assert [entry["window"] for entry in item["windows"]] == ["five_hour", "seven_day"]
        assert f"runner.quota program_reported owner={ALICE} windows=2" in env.log()
        await assert_no_secret(env)

    run(store_dsn, body)


def test_a_device_that_is_no_central_executor_never_opens_the_login_towards_an_older_hub(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A hub that does not say `family_elected` refuses the reading of a device that is no central executor: such a
    device - its own role check (`central.role.acting`) finds no certificate naming it - never opens the login, never
    fetches its record for a read and never asks the usage endpoint, also while that hub names the owner."""
    touched: list[str] = []

    def opened(*_args: Any, **_kwargs: Any) -> Any:
        touched.append("opened")
        raise AssertionError("the login was opened")

    async def fetch(*_args: Any, **_kwargs: Any) -> Any:
        touched.append("fetch")
        raise AssertionError("the record was fetched")

    async def body(env: Env, endpoint: Endpoint) -> None:
        add(env, login())
        assert await cache.fetch(env.context, ALICE, KIND) is not None  # cached here, ready to be opened
        monkeypatch.setattr(cache, "opened", opened)
        monkeypatch.setattr(subscriptions, "opened", opened)
        monkeypatch.setattr(cache, "fetch", fetch)
        found = program_quota.ProgramQuotaPoller(
            context=env.context, client=lambda: httpx.AsyncClient(transport=httpx.MockTransport(endpoint.handler))
        )
        assert found.central is program_quota.here  # the default
        for at in (NOW, NOW + POLL_S, NOW + UNAVAILABLE_S):
            await found.tick(desired(ALICE), at)
        assert endpoint.seen == []
        assert touched == []
        assert found.records == {}
        assert await quota_items(env) == []
        await assert_no_secret(env)

    run(store_dsn, body)


def test_the_elected_device_reads_wherever_it_is(store_dsn: str) -> None:
    """One election for both programs: towards a hub that takes the reading from whatever device it elects, the poller
    of the task `quota` reads the owners the hub names it for on a device that is no central executor, on the schedule
    of the first program, and nothing for an owner the hub does not name it for."""

    async def body(env: Env, endpoint: Endpoint) -> None:
        add(env, login())
        state = desired(ALICE, elected=True)
        assert not role.acting(env.context, state)  # no central certificate names this device
        endpoint.answers.extend(httpx.Response(200, json=USAGE) for _ in range(2))
        daemon = program_quota.poller(env.context)
        daemon.client = lambda: httpx.AsyncClient(transport=httpx.MockTransport(endpoint.handler))
        await daemon.tick(desired(elected=True), NOW)
        assert (endpoint.seen, daemon.records) == ([], {})
        for at, asked in ((NOW, 1), (NOW + POLL_S - 1, 1), (NOW + POLL_S, 2)):
            await daemon.tick(state, at)
            assert len(endpoint.seen) == asked
        assert [item["family"] for item in await quota_items(env)] == ["openai", "openai"]
        await daemon.tick(desired(elected=True), NOW + 2 * POLL_S)  # the duty moved to another device
        assert (len(endpoint.seen), daemon.records) == (2, {})
        await assert_no_secret(env)

    run(store_dsn, body)


@pytest.mark.parametrize(
    ("section", "acts", "reads"),
    [
        ({"family_elected": True}, False, True),
        ({"family_elected": False}, False, False),
        ({"family_elected": 1}, False, False),
        ({}, False, False),
        ({}, True, True),
        (None, True, True),
        ([], False, False),
    ],
)
def test_a_device_reads_as_the_hub_says_else_only_as_a_central_executor(
    monkeypatch: pytest.MonkeyPatch, section: Any, acts: bool, reads: bool
) -> None:
    monkeypatch.setattr(role, "acting", lambda _context, _desired: acts)
    assert program_quota.here(None, None if section is None else {"subscriptions": section}) is reads


def test_the_daemon_tick_reads_nothing_on_a_device_that_is_no_central_executor(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Towards an older hub (without `family_elected`) the poller the task `quota` uses (`program_quota.poller`, as
    `quota.tasks.tick` takes it) reads nothing on a device that is no central executor: no login opened, no record
    fetched, the endpoint never asked and no outbox item written."""
    touched: list[str] = []

    def opened(*_args: Any, **_kwargs: Any) -> Any:
        touched.append("opened")
        raise AssertionError("the login was opened")

    async def fetch(*_args: Any, **_kwargs: Any) -> Any:
        touched.append("fetch")
        raise AssertionError("the record was fetched")

    async def body(env: Env, endpoint: Endpoint) -> None:
        add(env, login())
        assert await cache.fetch(env.context, ALICE, KIND) is not None  # cached here, ready to be opened
        assert not role.acting(env.context, desired(ALICE))  # no central certificate names this device
        monkeypatch.setattr(cache, "opened", opened)
        monkeypatch.setattr(subscriptions, "opened", opened)
        monkeypatch.setattr(cache, "fetch", fetch)
        endpoint.answers.extend(httpx.Response(200, json=USAGE) for _ in range(3))
        daemon = program_quota.poller(env.context)  # the task's poller, as `quota.tasks.tick` takes it
        assert daemon is program_quota.poller(env.context)
        assert daemon.central is program_quota.here
        daemon.client = lambda: httpx.AsyncClient(transport=httpx.MockTransport(endpoint.handler))
        for at in (NOW, NOW + POLL_S, NOW + UNAVAILABLE_S):
            await program_quota.poller(env.context).tick(desired(ALICE), at)
        assert endpoint.seen == []
        assert touched == []
        assert daemon.records == {}
        assert daemon.fetched == {}
        assert await quota_items(env) == []
        await assert_no_secret(env)

    run(store_dsn, body)


def test_without_a_hub_that_takes_the_family_nothing_is_read(store_dsn: str) -> None:
    async def body(env: Env, endpoint: Endpoint) -> None:
        add(env, login())
        found = poller(env, endpoint)
        for state in (desired(ALICE, api=7), desired(ALICE, api=6), {"quota_poll_owners": [ALICE]}, None):
            await found.tick(state, NOW)
        assert endpoint.seen == []
        assert await quota_items(env) == []
        assert not program_quota.accepted({"subscriptions": {"api": True}})
        assert program_quota.accepted({"subscriptions": {"api": 8}})
        assert not program_quota.by_id({"subscriptions": {"api": 9}})
        assert program_quota.by_id({"subscriptions": {"api": 10}})

    run(store_dsn, body)


def test_an_owner_this_device_does_not_poll_is_not_read(store_dsn: str) -> None:
    async def body(env: Env, endpoint: Endpoint) -> None:
        add(env, login())
        await poller(env, endpoint).tick(desired(), NOW)
        assert endpoint.seen == []

    run(store_dsn, body)


def test_the_schedule_and_the_wait_after_a_429(store_dsn: str) -> None:
    async def body(env: Env, endpoint: Endpoint) -> None:
        add(env, login())
        found = poller(env, endpoint)
        endpoint.answers.append(httpx.Response(200, json=USAGE))
        await found.tick(desired(ALICE), NOW)
        await found.tick(desired(ALICE), NOW + POLL_S - 1)  # not due
        assert len(endpoint.seen) == 1
        endpoint.answers.append(httpx.Response(429, headers={"retry-after": "1200"}))
        await found.tick(desired(ALICE), NOW + POLL_S)
        assert len(endpoint.seen) == 2
        await found.tick(desired(ALICE), NOW + POLL_S + 1199)  # the endpoint's wait holds
        assert len(endpoint.seen) == 2
        endpoint.answers.append(httpx.Response(200, json=USAGE))
        await found.tick(desired(ALICE), NOW + POLL_S + 1200)
        assert len(endpoint.seen) == 3
        assert f"runner.quota program_rate_limited owner={ALICE}" in env.log()
        assert len(await quota_items(env)) == 2
        await assert_no_secret(env)

    run(store_dsn, body)


def renewal_of(access: str) -> httpx.Response:
    return httpx.Response(200, json={"access_token": access, "refresh_token": "refresh-SECRETMARK-2"})


def test_a_401_renews_the_login_once_and_reads_with_the_new_token(store_dsn: str) -> None:
    """As for the first program's further subscriptions: the refused login is renewed at once and read again at the
    next tick; a renewed login that is refused as well is reported and renewed no more until a reading succeeded."""

    async def body(env: Env, endpoint: Endpoint) -> None:
        env.hub.renewers.add(ALICE)
        add(env, login())
        found = poller(env, endpoint)
        endpoint.answers.append(httpx.Response(401))
        endpoint.renewals.append(renewal_of("access-SECRETMARK-quota-2"))
        await found.tick(desired(ALICE), NOW)
        assert (endpoint.exchanged, await quota_items(env)) == (1, [])
        endpoint.answers.append(httpx.Response(200, json=USAGE))
        await found.tick(desired(ALICE), NOW + 30)
        assert endpoint.seen[-1].headers["authorization"] == "Bearer access-SECRETMARK-quota-2"
        assert [len(item["windows"]) for item in await quota_items(env)] == [2]
        # a reading succeeded: the next `401` renews again, and the renewed login is refused as well
        endpoint.answers.extend([httpx.Response(401), httpx.Response(401)])
        endpoint.renewals.append(renewal_of("access-SECRETMARK-quota-3"))
        await found.tick(desired(ALICE), NOW + 30 + POLL_S)
        await found.tick(desired(ALICE), NOW + 60 + POLL_S)
        await found.tick(desired(ALICE), NOW + 90 + POLL_S)
        assert (endpoint.exchanged, len(endpoint.seen)) == (2, 4)
        sent = await quota_items(env)
        assert [item.get("unavailable") for item in sent] == [None, True]
        assert "access-SECRETMARK-quota-3" not in env.log()
        await assert_no_secret(env)

    run(store_dsn, body)


def test_a_401_of_a_login_the_provider_no_longer_renews_is_reported(store_dsn: str) -> None:
    async def body(env: Env, endpoint: Endpoint) -> None:
        env.hub.renewers.add(ALICE)
        add(env, login())
        found = poller(env, endpoint)
        endpoint.answers.append(httpx.Response(401))
        endpoint.renewals.append(httpx.Response(400, json={"error": "invalid_grant"}))
        await found.tick(desired(ALICE), NOW)
        [item] = await quota_items(env)
        assert item["unavailable"] is True
        await found.tick(desired(ALICE), NOW + 30)  # the record is marked for a new login: nothing to read
        assert (endpoint.exchanged, len(endpoint.seen)) == (1, 1)

    run(store_dsn, body)


def test_a_401_of_a_record_that_is_gone_after_its_renewal_is_reported(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def body(env: Env, endpoint: Endpoint) -> None:
        add(env, login())
        found = poller(env, endpoint)

        async def renewed(*_args: Any) -> bool:
            monkeypatch.setattr(found, "_held", gone)
            return True

        async def gone(*_args: Any) -> list[Any]:
            return []

        monkeypatch.setattr(program_renewal.ProgramRenewer, "renew_refused", renewed)
        endpoint.answers.append(httpx.Response(401))
        await found.tick(desired(ALICE), NOW)
        [item] = await quota_items(env)
        assert item["unavailable"] is True

    run(store_dsn, body)


@pytest.mark.parametrize("status", [401, 403])
def test_a_refused_login_is_reported_unavailable_until_a_new_login(store_dsn: str, status: int) -> None:
    async def body(env: Env, endpoint: Endpoint) -> None:
        add(env, login())
        found = poller(env, endpoint)
        endpoint.answers.append(httpx.Response(status, json={"error": {"message": "no"}}))
        await found.tick(desired(ALICE), NOW)
        [item] = await quota_items(env)
        assert item == {"owner_id": ALICE, "family": "openai", "unavailable": True, "fetched_at": time_text(NOW)}
        await found.tick(desired(ALICE), NOW + POLL_S)  # the same record version: not read again for a day
        assert len(endpoint.seen) == 1
        # a new login (record version 2, which the device's cache takes as it takes every new version) is read at once
        add(env, login(token="access-SECRETMARK-quota-2"), version=2)
        assert await cache.fetch(env.context, ALICE, KIND) is not None
        endpoint.answers.append(httpx.Response(200, json=USAGE))
        await found.tick(desired(ALICE), NOW + POLL_S + 1)
        assert len(endpoint.seen) == 2
        assert endpoint.seen[1].headers["authorization"] == "Bearer access-SECRETMARK-quota-2"
        assert "access-SECRETMARK-quota-2" not in env.log()
        await assert_no_secret(env)

    run(store_dsn, body)


@pytest.mark.parametrize(
    "answer",
    [
        httpx.Response(403, html="<html><body>Just a moment...</body></html>"),
        httpx.Response(403, content=b""),
        httpx.Response(403, json=["not", "the", "error"]),
    ],
    ids=["challenge-page", "empty", "other-json"],
)
def test_a_403_that_is_no_answer_of_the_endpoint_is_a_failed_read(store_dsn: str, answer: httpx.Response) -> None:
    """A `403` whose body is not the endpoint's JSON error (an edge's challenge page in front of the endpoint) says
    nothing about the login: no `unavailable` item, no hold of a day - the next read comes after the interval."""

    async def body(env: Env, endpoint: Endpoint) -> None:
        add(env, login())
        found = poller(env, endpoint)
        endpoint.answers.append(answer)
        await found.tick(desired(ALICE), NOW)
        assert await quota_items(env) == []
        assert f"runner.quota program_poll_failed owner={ALICE} status=403" in env.log()
        endpoint.answers.append(httpx.Response(200, json=USAGE))
        await found.tick(desired(ALICE), NOW + POLL_S)
        assert len(endpoint.seen) == 2
        [item] = await quota_items(env)
        assert item["windows"] == program_windows(USAGE)
        await assert_no_secret(env)

    run(store_dsn, body)


@pytest.mark.parametrize(
    ("answer", "refused"),
    [
        (httpx.Response(401), True),
        (httpx.Response(401, html="<html></html>"), True),
        (httpx.Response(403, json={"error": {"message": "forbidden", "code": "x"}}), True),
        (httpx.Response(403, json={"detail": "Not allowed"}), True),
        (httpx.Response(403, html="<html></html>"), False),
        (httpx.Response(403, json={"message": "no"}), False),
        (httpx.Response(429), False),
        (httpx.Response(200, json={}), False),
    ],
)
def test_only_a_real_refusal_is_a_refused_login(answer: httpx.Response, refused: bool) -> None:
    assert program_quota.refused(answer) is refused


def test_the_user_agent_is_the_pinned_clients() -> None:
    """The pinned version is the one the images install (`images/versions.json`), in the client's form."""
    import json  # noqa: PLC0415

    versions = json.loads((Path(__file__).resolve().parents[4] / "images" / "versions.json").read_text("utf-8"))
    assert versions["codex"] == PROGRAM_VERSION
    found = program_quota.user_agent()
    assert found.startswith(f"codex_cli_rs/{PROGRAM_VERSION} (")
    assert found.endswith(") unknown")
    assert "; " in found


@pytest.mark.parametrize(
    ("release", "expected"),
    [
        ('NAME="Ubuntu"\nVERSION_ID="24.04"\nID=ubuntu\nID_LIKE=debian\n', "Ubuntu 24.4.0"),
        (
            'PRETTY_NAME="Debian GNU/Linux 12 (bookworm)"\nNAME="Debian GNU/Linux"\nVERSION_ID="12"\nID=debian\n',
            "Debian 12.0.0",
        ),
        ("ID=fedora\nVERSION_ID=41\n", "Fedora 41.0.0"),
        ("ID=ubuntu\n", "Ubuntu Unknown"),
        ("ID=somethingelse\nVERSION_ID=3\n", "Linux Unknown"),
        (None, "Linux Unknown"),
    ],
    ids=["ubuntu", "debian", "fedora", "no-version", "unknown-distribution", "no-os-release"],
)
def test_on_linux_the_user_agent_names_the_distribution_as_the_client_does(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, release: str | None, expected: str
) -> None:
    """The pinned client fills the system part from `os_info` (`default_client.rs` lines 162-163): on Linux the
    distribution of `/etc/os-release` by its `ID` and its `VERSION_ID` as a semantic version, else `Linux Unknown`
    (`os_info` 3.14.0: `Type::Linux` with `Version::Unknown`)."""
    monkeypatch.setattr(platform, "system", lambda: "Linux")
    monkeypatch.setattr(platform, "release", lambda: "6.8.0-147-generic")
    monkeypatch.setattr(platform, "machine", lambda: "aarch64")
    path = tmp_path / "os-release"
    if release is not None:
        path.write_text(release, encoding="utf-8")
    assert program_quota.os_part(path) == expected
    assert program_quota.user_agent(path) == f"codex_cli_rs/{PROGRAM_VERSION} ({expected}; aarch64) unknown"
    assert "6.8.0" not in program_quota.user_agent(path)  # never the kernel release


def test_on_macos_the_user_agent_is_unchanged(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(platform, "system", lambda: "Darwin")
    monkeypatch.setattr(platform, "mac_ver", lambda: ("15.2", ("", "", ""), "arm64"))
    monkeypatch.setattr(platform, "machine", lambda: "arm64")
    (tmp_path / "os-release").write_text("ID=ubuntu\nVERSION_ID=24.04\n", encoding="utf-8")  # never read on macOS
    found = program_quota.user_agent(tmp_path / "os-release")
    assert found == f"codex_cli_rs/{PROGRAM_VERSION} (Mac OS 15.2; arm64) unknown"


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("", "Unknown"),
        ("24.04", "24.4.0"),
        ("12", "12.0.0"),
        ("1.2.3", "1.2.3"),
        ("1.2.", "1.2.0"),
        ("2024.1.2.3", "2024.1.2.3"),
        ("rolling", "rolling"),
    ],
)
def test_the_version_is_shown_as_the_clients_os_info_shows_it(text: str, expected: str) -> None:
    assert program_quota.os_version(text) == expected


def test_a_refusal_holds_a_day_for_the_same_version(store_dsn: str) -> None:
    async def body(env: Env, endpoint: Endpoint) -> None:
        add(env, login())
        found = poller(env, endpoint)
        endpoint.answers.append(httpx.Response(401))
        await found.tick(desired(ALICE), NOW)
        await found.tick(desired(ALICE), NOW + UNAVAILABLE_S - 1)
        assert len(endpoint.seen) == 1
        endpoint.answers.append(httpx.Response(200, json=USAGE))
        await found.tick(desired(ALICE), NOW + UNAVAILABLE_S)
        assert len(endpoint.seen) == 2

    run(store_dsn, body)


@pytest.mark.parametrize(
    "answer",
    [
        httpx.Response(500),
        httpx.Response(200, content=b"not json"),
        httpx.Response(200, json={"rate_limit": "x"}),
        httpx.Response(200, json=document()),
    ],
    ids=["status", "json", "invalid", "no-windows"],
)
def test_an_answer_without_a_reading_reports_nothing(store_dsn: str, answer: httpx.Response) -> None:
    async def body(env: Env, endpoint: Endpoint) -> None:
        add(env, login())
        endpoint.answers.append(answer)
        await poller(env, endpoint).tick(desired(ALICE), NOW)
        assert len(endpoint.seen) == 1
        assert await quota_items(env) == []
        await assert_no_secret(env)

    run(store_dsn, body)


@pytest.mark.parametrize("changes", [{"account_id": None}, {"token": None}], ids=["no-account", "no-token"])
def test_a_login_that_cannot_be_read_is_not_sent(store_dsn: str, changes: dict[str, Any]) -> None:
    async def body(env: Env, endpoint: Endpoint) -> None:
        add(env, {name: value for name, value in login().items() if changes.get(name, value) is not None})
        await poller(env, endpoint).tick(desired(ALICE), NOW)
        assert endpoint.seen == []
        assert f"runner.quota program_login_unreadable owner={ALICE}" in env.log()
        await assert_no_secret(env)

    run(store_dsn, body)


def test_a_transport_error_is_logged_by_type_only(store_dsn: str) -> None:
    async def body(env: Env, endpoint: Endpoint) -> None:
        add(env, login())

        def broken(request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError(f"no route {request.headers['authorization']}")

        found = program_quota.ProgramQuotaPoller(
            context=env.context,
            client=lambda: httpx.AsyncClient(transport=httpx.MockTransport(broken)),
            central=central,
        )
        await found.tick(desired(ALICE), NOW)
        assert f"runner.quota program_poll_failed owner={ALICE} error=ConnectError" in env.log()
        assert await quota_items(env) == []
        await assert_no_secret(env)

    run(store_dsn, body)


def test_the_login_is_never_shown() -> None:
    found = program_quota.Login(ACCESS, ACCOUNT)
    assert ACCESS not in repr(found)
    assert ACCOUNT not in repr(found)
    assert found.headers()["ChatGPT-Account-Id"] == ACCOUNT


# --- `parsers.program_windows` ------------------------------------------------------------------------------------


def test_the_windows_are_named_by_their_length() -> None:
    reset = 1_800_000_030  # 2027-01-15T08:00:30Z: 30 s after a minute, rounded up
    found = program_windows(document(window(100, WEEK, reset), window(12, FIVE_HOURS, 0)))
    assert found == [
        {"window": "five_hour", "used_percent": 12.0, "resets_at": None, "severity": None},
        {"window": "seven_day", "used_percent": 100.0, "resets_at": "2027-01-15T08:01:00.000Z", "severity": None},
    ]


def test_a_window_of_another_length_or_without_a_value_is_left_out() -> None:
    assert program_windows(document(window(5, 3600, 0), None)) == []
    assert program_windows(document({**window(5, FIVE_HOURS, 0), "used_percent": None})) == []
    assert program_windows({"plan_type": "free"}) == []
    # the same length twice: the first wins
    twice = program_windows(document(window(5, FIVE_HOURS, 0), window(9, FIVE_HOURS, 0)))
    assert [entry["used_percent"] for entry in twice] == [5.0]


@pytest.mark.parametrize(
    ("raw", "field"),
    [
        ([], "document"),
        ({"rate_limit": []}, "rate_limit"),
        ({"rate_limit": {"primary_window": 3}}, "rate_limit.primary_window"),
        (
            document(window(5, FIVE_HOURS, 0) | {"limit_window_seconds": "x"}),
            "rate_limit.primary_window.limit_window_seconds",
        ),
        (document(window(-1, FIVE_HOURS, 0)), "rate_limit.primary_window.used_percent"),
        (document(window(5, FIVE_HOURS, 0) | {"reset_at": True}), "rate_limit.primary_window.reset_at"),
        (document(window(5, FIVE_HOURS, 10**13)), "rate_limit.primary_window.reset_at"),
    ],
)
def test_a_malformed_document_is_refused(raw: Any, field: str) -> None:
    with pytest.raises(UsageInvalid) as refused:
        program_windows(raw)
    assert refused.value.field == field
