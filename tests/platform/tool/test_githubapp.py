"""`github connect --org --app-id --private-key` (ADR-681 sections 1 and 6, `agent_platform.githubapp`): an admin
connects a GitHub App of a GitHub organization as the company account. GitHub is the GitHub double (DBL-02) as a real
HTTP server, seeded with the App (its public key verifies the App JWT), its bot user and its installations; the hub is
the hub fake. The key, the JWT and any token never appear in the output; nothing is stored before every answer of
GitHub is read and checked."""

from __future__ import annotations

import itertools
import json
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any, cast
from urllib.parse import unquote

import httpx
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec, rsa

from agent_doubles.common.client import DoubleClient
from agent_doubles.github.server import GitHubDouble
from agent_platform import githubapp, identities
from agent_platform.credentials import valid_body, valid_github
from agent_platform.errors import PlatformError
from agent_runner.crypto.ids import uuid7
from tests.platform.runner.credentials.kit import github_port

from .conftest import Tool
from .fakes.identities import state_of
from .fakes.sessions import add_operation, add_session
from .fakes.sessions import state_of as sessions_of
from .hubfake import HubFake, User, now_ms_text
from .seeding import assign_device, new_task
from .test_identities import BODY, company, device_opens, entries, further

APP_ID = 4242
SLUG = "acme-agent"
BOT = f"{SLUG}[bot]"
BOT_ID = 4343
CLIENT_ID = "Iv1.acme"
_PORTS = itertools.count()


def _pem(key: rsa.RSAPrivateKey) -> str:
    found: bytes = key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.TraditionalOpenSSL, serialization.NoEncryption()
    )
    return found.decode("ascii")


@pytest.fixture(scope="module")
def keys() -> dict[str, Any]:
    return generate_keys()


def generate_keys() -> dict[str, Any]:
    """The App's RSA key with its public key, another RSA key and an EC key (generated for the run, never stored)."""
    app, other = (rsa.generate_private_key(public_exponent=65537, key_size=2048) for _ in range(2))
    public = app.public_key().public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo)
    curve = ec.generate_private_key(ec.SECP256R1()).private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
    )  # `BEGIN PRIVATE KEY` like an RSA key in PKCS#8, but no RSA key
    return {"app": _pem(app), "public": public.decode("ascii"), "other": _pem(other), "ec": curve.decode("ascii")}


def world(public: str) -> dict[str, Any]:
    """The App of `octo-org` with its bot and two installations, and an App of a user account (`octo-user`)."""
    return {
        "users": [{"login": "octo-user", "id": 101, "name": "Octo User", "email": None, "tokens": []}],
        "apps": [
            {
                "id": APP_ID,
                "slug": SLUG,
                "name": "Acme Agent",
                "client_id": CLIENT_ID,
                "owner": "octo-org",
                "owner_type": "Organization",
                "bot_id": BOT_ID,
                "public_key": public,
            },
            {
                "id": 77,
                "slug": "private-helper",
                "name": "Private <Helper>",
                "owner": "octo-user",
                "owner_type": "User",
                "bot_id": 78,
                "public_key": public,
            },
        ],
        "installations": [
            {"id": 31, "app_id": APP_ID, "account": "octo-org", "account_type": "Organization", "repositories": []},
            {"id": 32, "app_id": APP_ID, "account": "octo-user", "account_type": "User", "repositories": []},
            {"id": 33, "app_id": 77, "account": "octo-user", "account_type": "User", "repositories": []},
        ],
    }


@pytest.fixture
def github(keys: dict[str, Any]) -> Iterator[GitHubDouble]:
    double = GitHubDouble(port=github_port(next(_PORTS)), clock=time.time, public_url=None).start()
    double.seed(world(keys["public"]))
    yield double
    double.stop()


@pytest.fixture
def key_file(tmp_path: Path, keys: dict[str, Any]) -> Path:
    path = tmp_path / "app.pem"
    path.write_text(keys["app"].replace("\n", "\r\n"), encoding="ascii")  # as a download on Windows: `\r\n`
    return path


def connect(tool: Tool, github: GitHubDouble, org: str, key: Path, *more: str) -> tuple[int, dict[str, Any]]:
    argv = ("github", "connect", "--org", org, "--app-id", str(APP_ID), "--private-key", str(key), *more)
    return tool.run(*argv, env={githubapp.API_ENV: github.url})


def journal(github: GitHubDouble) -> list[tuple[str, str, bool]]:
    """`(method, path, with a JWT)` of every request GitHub received."""
    return [
        (item["method"], unquote(item["path"]), str(item["headers"].get("authorization", "")).startswith("Bearer "))
        for item in github.journal.records()
    ]


def test_an_admin_connects_the_app_of_a_github_organization(
    *, tool: Tool, hub: HubFake, account: User, github: GitHubDouble, key_file: Path, keys: dict[str, Any]
) -> None:
    org, wg, device = assign_device(tool, hub, account)
    code, connected = connect(tool, github, org, key_file)
    assert code == 0, connected
    identity = connected["identity_id"]
    installations = [{"id": 31, "account": "octo-org"}, {"id": 32, "account": "octo-user"}]
    assert connected == {
        "ok": True,
        "status": "connected",
        "identity_id": identity,
        "owner": "org",
        "org_id": org,
        "version": 1,
        "login": BOT,
        "source": "app",
        "app_id": APP_ID,
        "slug": SLUG,
        "installations": installations,
    }
    printed = json.dumps(connected)
    assert "PRIVATE KEY" not in printed  # not the key
    assert "eyJ" not in printed  # not a JWT
    # GitHub was asked with the App JWT for the App and its installations, without it for the public bot page
    assert journal(github) == [
        ("GET", "/app", True),
        ("GET", "/users/acme-agent[bot]", False),
        ("GET", "/app/installations", True),
    ]
    # the body is sealed for the organization's device only, in the App form of the contract
    body = cast(dict[str, Any], device_opens(hub, device, org, identity))
    assert body == {
        "source": "app",
        "login": BOT,
        "user_id": BOT_ID,
        "scopes": [],
        "created_at": body["created_at"],
        "name": "Acme Agent",
        "app": {"app_id": APP_ID, "slug": SLUG, "private_key": keys["app"], "installations": installations},
    }
    assert valid_body("github", body)
    # the hub learns only the public part
    assert state_of(hub).puts[-1]["app"] == {"app_id": APP_ID, "slug": SLUG}
    # `github accounts` names the kind, the slug, the App ID and the workgroups it is enabled for
    entry = entries(tool)[identity]
    assert (entry["status"], entry["kind"], entry["slug"], entry["app_id"], entry["wg_ids"]) == (
        "company",
        "github_app",
        SLUG,
        APP_ID,
        [],
    )
    state_of(hub).enabled[identity] = [wg]
    assert entries(tool)[identity]["wg_ids"] == [wg]
    # an operation that acted as the App is named by its bot
    task = new_task(tool, wg)
    operation = add_operation(hub, task, add_session(hub, task, device=device))
    sessions_of(hub).operations[operation]["operation"] |= {"github_identity": identity, "triggered_by": account.id}
    named = tool.run("task", "operations", "--task", task, "--operation", operation)[1]["operation"]["github_account"]
    assert named == {"kind": "github_app", "login": BOT, "slug": SLUG, "org_id": org}
    # a reconnect into the same record with the client ID as issuer and one named installation
    github.journal.clear()
    more = ("--client-id", CLIENT_ID, "--installation", "31", "--identity", identity)
    code, again = connect(tool, github, org, key_file, *more)
    assert code == 0, again
    assert (again["identity_id"], again["version"], again["installations"]) == (identity, 2, installations[:1])
    assert journal(github)[-1] == ("GET", "/app/installations/31", True)
    renewed = cast(dict[str, Any], device_opens(hub, device, org, identity))
    assert (renewed["app"]["client_id"], renewed["app"]["installations"]) == (CLIENT_ID, installations[:1])


@pytest.mark.parametrize(
    ("case", "expected"),
    [
        ("user_app", ("github_app_refused", "owner_not_organization")),
        ("other_key", ("github_app_refused", "jwt_refused")),
        ("mismatch", ("github_app_refused", "app_mismatch")),
        ("installation", ("github_app_refused", "installation_unknown")),
        ("error", ("github_app_refused", "response_invalid")),
        ("disconnect", ("github_app_refused", "unreachable")),
        ("outdated", ("hub_refused", "peer_outdated")),
    ],
)
def test_refusals_store_nothing(
    *,
    tool: Tool,
    hub: HubFake,
    account: User,
    github: GitHubDouble,
    key_file: Path,
    keys: dict[str, Any],
    tmp_path: Path,
    case: str,
    expected: tuple[str, str],
) -> None:
    org, _wg, _device = assign_device(tool, hub, account)
    control = DoubleClient(github.url)
    argv: tuple[str, ...] = ()
    key = key_file
    if case == "user_app":
        argv = ("--app-id", "77")
    elif case == "other_key":
        key = tmp_path / "other.pem"
        key.write_text(keys["other"], encoding="ascii")
    elif case == "mismatch":
        argv = ("--app-id", "999", "--client-id", CLIENT_ID)  # the JWT names the App by its client ID
    elif case == "installation":
        argv = ("--installation", "33")  # an installation of another App
    elif case in ("error", "disconnect"):
        fault = {"route": "GET /app", "kind": case, "status": 500}
        assert control.request("POST", "/_double/faults", {"faults": [fault]}).status == 200
    else:
        state_of(hub).app_outdated.append(uuid7())
    full = ("github", "connect", "--org", org, "--app-id", str(APP_ID), "--private-key", str(key), *argv)
    code, refused = tool.run(*full, env={githubapp.API_ENV: github.url})
    assert code != 0
    assert (refused["error"], refused.get("reason", refused.get("hub_error"))) == expected, refused
    assert "PRIVATE KEY" not in json.dumps(refused)
    if case != "outdated":
        assert state_of(hub).records == {}
        assert state_of(hub).puts == []


@pytest.mark.parametrize(
    ("argv", "reason"),
    [
        (("--token", "-"), "app_options"),
        (("--from-gh",), "app_options"),
        (("--app", "github_app"), "app_options"),
        (("--signing-key",), "app_options"),
        (("--device", "x"), "app_options"),
        (("--request", "x"), "app_options"),
        (("--release-wg", "00000000-0000-7000-8000-000000000001"), "app_options"),
        (("--no-org",), "org_missing"),
        (("--no-key",), "app_options"),
        (("--app-id", "0"), "app_options"),
        (("--client-id", "a b"), "app_options"),
        (("--installation", "0"), "app_options"),
    ],
)
def test_options_of_the_app_way(
    *, tool: Tool, hub: HubFake, account: User, key_file: Path, argv: tuple[str, ...], reason: str
) -> None:
    org, _wg, _device = assign_device(tool, hub, account)
    full = ["github", "connect", "--app-id", str(APP_ID)]
    if "--no-org" not in argv:
        full += ["--org", org]
    if "--no-key" not in argv:
        full += ["--private-key", str(key_file)]
    full += [item for item in argv if item not in ("--no-org", "--no-key")]
    code, refused = tool.run(*full, stdin="ghp_x\n")
    assert (code != 0, refused["error"], refused["reason"]) == (True, "invalid_argument", reason), refused


def test_the_app_options_go_only_with_an_app_id(tool: Tool, hub: HubFake, account: User, key_file: Path) -> None:
    org, _wg, _device = assign_device(tool, hub, account)
    for argv in (("--private-key", str(key_file)), ("--client-id", CLIENT_ID), ("--installation", "31")):
        refused = tool.run("github", "connect", "--org", org, *argv)[1]
        assert (refused["error"], refused["reason"]) == ("invalid_argument", "app_options"), argv


def _armored(inner: str) -> str:
    """`inner` between the PEM lines of an RSA key (built from parts: no key material in this file)."""
    label = " ".join(("RSA", "PRIVATE", "KEY"))
    return f"-----BEGIN {label}-----\n{inner}\n-----END {label}-----\n"


def test_key_files_that_are_refused(tmp_path: Path, keys: dict[str, Any]) -> None:
    cases = {
        "missing.pem": None,
        "latin.pem": _armored("ä").encode("latin-1"),
        "text.pem": b"not a key at all, but long enough to pass the length check of the contract ......\n",
        "short.pem": _armored("AA").encode("ascii"),
        "large.pem": b"x" * (githubapp.MAX_KEY_BYTES + 1),
        "ec.pem": keys["ec"].encode("ascii"),
        "garbage.pem": _armored("A" * 80).encode("ascii"),
    }
    expected = {"missing.pem": "key_unreadable", "latin.pem": "key_unreadable"}
    for name, content in cases.items():
        path = tmp_path / name
        if content is not None:
            path.write_bytes(content)
        with pytest.raises(PlatformError) as caught:
            githubapp.signed_jwt("1", githubapp.read_key(str(path)), time.time())
        reason = expected.get(name, "key_invalid")
        assert (caught.value.code, caught.value.fields["reason"]) == ("invalid_argument", reason), name
    assert githubapp.read_key(str(_written(tmp_path, keys["app"]))) == keys["app"]


def _written(tmp_path: Path, text: str) -> Path:
    path = tmp_path / "good.pem"
    path.write_text(text, encoding="ascii")
    return path


def _answering(*answers: httpx.Response) -> httpx.Client:
    """A client whose GitHub answers `answers` in order: the forms the double does not produce (`httpx` mock)."""
    queue = list(answers)
    return httpx.Client(base_url="https://github.invalid", transport=httpx.MockTransport(lambda request: queue.pop(0)))


def test_answers_in_a_form_the_tool_does_not_read() -> None:
    """Every answer form of GitHub (or of something in between) that the tool cannot use is `response_invalid`."""
    forms = [
        httpx.Response(200, text="<html>"),
        httpx.Response(302, headers={"location": "https://github.com/login"}),
        httpx.Response(403, json={"message": "rate limited"}),  # without a JWT a 403 is no refusal of the key
    ]
    for answer in forms:
        with _answering(answer) as http, pytest.raises(PlatformError) as caught:
            githubapp._get(http, "/users/x", None, "bot_unknown")
        assert caught.value.fields == {"reason": "response_invalid"}
    # every App has its bot user at GitHub (and in the double); a `404` of its page names the bot
    missing = httpx.Response(404, json={"message": "Not Found"})
    with _answering(missing) as http, pytest.raises(PlatformError) as caught:
        githubapp._get(http, "/users/x", None, "bot_unknown")
    assert caught.value.fields == {"reason": "bot_unknown"}
    with _answering(httpx.Response(200, json=[])) as http, pytest.raises(PlatformError) as caught:
        githubapp._object(githubapp._get(http, "/app", "jwt", "response_invalid"))
    assert caught.value.fields == {"reason": "response_invalid"}
    with _answering(httpx.Response(200, json={"installations": []})) as http, pytest.raises(PlatformError) as caught:
        githubapp._installations(http, "jwt", [])
    assert caught.value.fields == {"reason": "response_invalid"}
    # at most 100 installations are kept
    many = [{"id": number, "account": {"login": f"org-{number}"}} for number in range(1, 106)]
    with _answering(httpx.Response(200, json=many)) as http:
        assert len(githubapp._installations(http, "jwt", [])) == githubapp.MAX_INSTALLATIONS


def test_shapes_of_the_app_and_its_installations() -> None:
    app = {"id": APP_ID, "slug": SLUG, "name": "Acme Agent", "owner": {"type": "Organization"}}
    assert githubapp._the_app(app, APP_ID) == (SLUG, "Acme Agent")
    assert githubapp._the_app({**app, "name": "a<b"}, APP_ID) == (SLUG, None)
    assert githubapp._the_app({**app, "name": None}, APP_ID) == (SLUG, None)
    for wrong, reason in (
        ({"id": True}, "response_invalid"),
        ({"slug": "Acme"}, "response_invalid"),
        ({"slug": None}, "response_invalid"),
        ({"owner": None}, "owner_not_organization"),
        ({"owner": {"type": "User"}}, "owner_not_organization"),
        ({"id": 1}, "app_mismatch"),
    ):
        with pytest.raises(PlatformError) as caught:
            githubapp._the_app({**app, **wrong}, APP_ID)
        assert caught.value.fields == {"reason": reason}, wrong
    assert githubapp._installation({"id": 31, "account": {"login": "octo-org"}}) == {"id": 31, "account": "octo-org"}
    malformed: list[object] = [
        "x",
        {"id": 0, "account": {"login": "a"}},
        {"id": 1, "account": "a"},
        {"id": 1, "account": {"login": "a b"}},
    ]
    for item in malformed:
        with pytest.raises(PlatformError):
            githubapp._installation(item)


def test_a_bot_that_does_not_fit_is_refused(
    monkeypatch: pytest.MonkeyPatch, github: GitHubDouble, key_file: Path, keys: dict[str, Any]
) -> None:
    """The bot page must name the bot (login and a positive ID), and the body must fit the contract."""
    args = type("Args", (), {"app_id": APP_ID, "client_id": None, "installation": None})()
    environ = {githubapp.API_ENV: github.url}
    body = githubapp.describe(environ, args, keys["app"], time.time())
    assert valid_github(body)
    monkeypatch.setattr(githubapp, "valid_github", lambda found: False)
    with pytest.raises(PlatformError) as caught:
        githubapp.describe(environ, args, keys["app"], time.time())
    assert caught.value.fields == {"reason": "response_invalid"}
    monkeypatch.undo()
    for answer in ({"id": BOT_ID, "login": "someone"}, {"id": 0, "login": BOT}):
        bot = httpx.Response(200, json=answer)
        app = httpx.Response(200, json={"id": APP_ID, "slug": SLUG, "owner": {"type": "Organization"}})
        answers = (app, bot, httpx.Response(200, json=[]))
        monkeypatch.setattr(githubapp, "client", lambda env, found=answers: _answering(*found))
        with pytest.raises(PlatformError) as caught:
            githubapp.describe({}, args, keys["app"], time.time())
        assert caught.value.fields == {"reason": "response_invalid"}, answer
    # an App without a display name: the body has none either
    unnamed = (
        httpx.Response(200, json={"id": APP_ID, "slug": SLUG, "owner": {"type": "Organization"}}),
        httpx.Response(200, json={"id": BOT_ID, "login": BOT}),
        httpx.Response(200, json=[]),
    )
    monkeypatch.setattr(githubapp, "client", lambda env: _answering(*unnamed))
    body = githubapp.describe({}, args, keys["app"], time.time())
    assert "name" not in body
    assert valid_github(body)


def test_the_app_form_of_a_github_body(keys: dict[str, Any]) -> None:
    """`credentials.valid_github` takes both forms of `contracts/credentials/github.json`; an own record never opens
    in the App form; nothing that shows a body breaks on it."""
    app_body: dict[str, Any] = {
        "source": "app",
        "login": BOT,
        "user_id": BOT_ID,
        "scopes": [],
        "created_at": now_ms_text(),
        "app": {"app_id": APP_ID, "slug": SLUG, "private_key": keys["app"], "installations": []},
    }
    assert valid_github(app_body)
    assert valid_github({**app_body, "name": "Acme Agent"})
    for wrong in (
        {"name": "a<b"},
        {"scopes": ["repo"]},
        {"created_at": "yesterday"},
        {"token": "ghp_x"},
        {"login": "someone[bot]"},
        {"app": {**app_body["app"], "private_key": "x"}},
        {"extra": 1},
    ):
        assert not valid_github({**app_body, **wrong}), wrong
    assert not valid_github({key: value for key, value in app_body.items() if key != "app"})
    shown = identities.account_of(app_body)
    assert (shown["source"], shown["signing"], shown["revocable"], shown["scopes"]) == ("app", False, False, [])
    assert valid_github(BODY)


def test_an_own_record_in_the_app_form_does_not_open(
    tool: Tool, hub: HubFake, account: User, keys: dict[str, Any]
) -> None:
    assign_device(tool, hub, account)
    app_body = {
        "source": "app",
        "login": BOT,
        "user_id": BOT_ID,
        "scopes": [],
        "created_at": now_ms_text(),
        "app": {"app_id": APP_ID, "slug": SLUG, "private_key": keys["app"], "installations": []},
    }
    identity = further(hub, account, app_body)
    assert (entries(tool)[identity]["status"], entries(tool)[identity]["code"]) == ("unverifiable", "params_invalid")


def test_the_hub_metadata_of_an_app(tool: Tool, hub: HubFake, account: User) -> None:
    """`app` of `github_identity_meta`: null, `{app_id, slug}`, or missing from a hub before ADR-681; anything else
    fails the list."""
    org, _wg, _device = assign_device(tool, hub, account)
    shared = company(hub, account, org)
    assert "kind" not in entries(tool)[shared]  # a company record without an App
    row = state_of(hub).records[shared]
    wrongs: list[object] = [
        "acme",
        {"app_id": 0, "slug": SLUG},
        {"app_id": 1, "slug": "Acme"},
        {"app_id": 1},
        {"app_id": 1, "slug": 5},
    ]
    for wrong in wrongs:
        row["app"] = wrong
        assert tool.run("github", "accounts")[1]["reason"] == "response_invalid", wrong
    row["app"] = {"app_id": APP_ID, "slug": SLUG}
    hub.hooks[("GET", "/v1/me/github-identities")] = lambda body, request: (
        200,
        # a hub before ADR-113: no enablement (`choices`, the device choice of the hub, is always there)
        {"identities": [{**_meta(row), "app": row["app"]}], "defaults": [], "choices": []},
    )
    entry = entries(tool)[shared]
    assert (entry["kind"], entry["slug"], "wg_ids" in entry) == ("github_app", SLUG, False)


def _meta(row: dict[str, Any]) -> dict[str, Any]:
    keys = ("id", "owner_id", "owner_kind", "primary", "version", "epoch", "created_at", "updated_at")
    return {key: row[key] for key in keys}
