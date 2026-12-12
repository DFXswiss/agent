"""`agent-platform mailbox signin` against the provider double (ADR-904 stage S2c): the owner's one-time sign-in with
PKCE through a loopback redirect, the refresh token and the owner's client sealed as `oauth` into a new mailbox or in
place of a stored mailbox's password, `mailbox list` naming the sign-in and never a token or secret, `mailbox check`
refused for such a mailbox, and every way the sign-in does not finish."""

from __future__ import annotations

import http.server
import json
import socket
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest

from agent_doubles.mail.double import MailDouble
from agent_doubles.mail.oauth import ProviderDouble
from agent_doubles.mail.testca import DoubleCA
from agent_platform import credentials, creds, devicereq, mailsignin, pairing
from agent_platform.errors import PlatformError
from agent_platform.state import Home

from .conftest import Tool
from .fakes import mailboxes as fake
from .fakes.mailboxes import add
from .hubfake import HubFake, User
from .test_mailboxes import WG, body, sealed, stored

SECRET = "OAUTHCANARY-client-secret"
Browser = Callable[[str], None]


@pytest.fixture(autouse=True)
def mailbox_routes(monkeypatch: pytest.MonkeyPatch, hub: HubFake) -> None:
    monkeypatch.setattr(devicereq, "POLL_S", 0.01)
    fake.install(hub)


@pytest.fixture(scope="module")
def ca(tmp_path_factory: pytest.TempPathFactory) -> DoubleCA:
    return DoubleCA.create(tmp_path_factory.mktemp("signin-ca"))


@pytest.fixture
def provider(ca: DoubleCA, monkeypatch: pytest.MonkeyPatch) -> Iterator[ProviderDouble]:
    monkeypatch.setenv("SSL_CERT_FILE", str(ca.ca_file))
    double = MailDouble(ca=ca).start()
    started = ProviderDouble(double, "owner@example.org", client_secret=SECRET).start()
    yield started
    started.stop()
    double.stop()


@pytest.fixture
def browser(ca: DoubleCA, monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The owner's browser: opens the authorization address and follows the provider's redirect to the loopback."""
    opened: list[str] = []

    def browse(_environ: Any, url: str, _fallback: str) -> None:
        opened.append(url)

        def visit() -> None:
            with httpx.Client(verify=ca.client_context(), follow_redirects=True) as client:
                client.get(url)

        threading.Thread(target=visit, daemon=True).start()

    monkeypatch.setattr(mailsignin, "open_browser", browse)
    return opened


def _options(provider: ProviderDouble, *more: str) -> list[str]:
    return [
        "--client-id",
        provider.client_id,
        "--client-secret-stdin",
        "--authorize-url",
        provider.authorize_url,
        "--token-url",
        provider.token_url,
        "--scope",
        "imap offline_access",
        *more,
    ]


def _new(tool: Tool, provider: ProviderDouble, *more: str) -> tuple[int, Any]:
    argv = ["--name", "work", "--email", "owner@example.org", "--imap-host", "imap.example.org", "--wg", WG, *more]
    return tool.run("mailbox", "signin", *_options(provider, *argv), stdin=SECRET + "\n")


def test_a_new_mailbox_signs_in_at_the_provider_and_list_names_the_sign_in(  # noqa: PLR0917 - fixtures
    tool: Tool, hub: HubFake, account: User, provider: ProviderDouble, browser: list[str], capsys: Any
) -> None:
    code, done = _new(tool, provider, "--purpose", "work mails")
    assert code == 0, done
    assert (done["name"], done["wgs"], done["sign_in"]) == ("work", [WG], "provider")
    body_found = stored(hub, account, done["mailbox_id"])
    oauth = body_found.pop("oauth")
    assert provider.valid(oauth["refresh_token"])
    assert oauth == {
        "token_url": provider.token_url,
        "authorize_url": provider.authorize_url,
        "client_id": provider.client_id,
        "client_secret": SECRET,
        "scope": "imap offline_access",
        "refresh_token": oauth["refresh_token"],
    }
    assert body_found == {
        "imap_host": "imap.example.org",
        "imap_port": 993,
        "imap_user": "owner@example.org",
        "email": "owner@example.org",
        "name": "work",
        "purpose": "work mails",
        "use": {"wgs": [WG]},
    }
    assert credentials.valid_mailbox({**body_found, "oauth": oauth})
    (url,) = browser
    assert "code_challenge_method=S256" in url
    assert "client_secret" not in url
    code, listed = tool.run("mailbox", "list")
    (entry,) = listed["mailboxes"]
    assert (entry["sign_in"], entry["imap_host"], entry["wgs"]) == ("provider", "imap.example.org", [WG])
    text = json.dumps([done, listed]) + capsys.readouterr().err
    assert SECRET not in text
    assert oauth["refresh_token"] not in text
    assert provider.requests == [
        "authorization_code client_id client_secret code code_verifier grant_type redirect_uri"
    ]
    code, refused = tool.run("mailbox", "check", "--id", done["mailbox_id"])
    assert (code, refused["error"], refused["reason"]) == (1, "invalid_argument", "provider_sign_in")


def test_signing_in_again_replaces_the_password_and_keeps_the_rest(
    tool: Tool, hub: HubFake, account: User, provider: ProviderDouble, browser: list[str]
) -> None:
    login = add(hub, account.id, sealed(hub, account, body(name="login")))
    record_id = add(hub, account.id, sealed(hub, account, body(name="old", use={"wgs": [WG]})))
    # the mailbox of the automatic login signs in with a password: it is never switched to the provider's sign-in
    code, refused = tool.run("mailbox", "signin", "--id", login, *_options(provider), stdin=SECRET)
    assert (code, refused["error"], refused["reason"]) == (1, "invalid_argument", "primary_mailbox")
    assert "oauth" not in stored(hub, account, login)
    code, done = tool.run("mailbox", "signin", "--id", record_id, *_options(provider), stdin=SECRET)
    assert code == 0, done
    assert fake.state_of(hub).puts[-1]["login"] is False
    first = stored(hub, account, record_id)
    assert "imap_password" not in first
    assert first["name"] == "old"
    assert first["use"] == {"wgs": [WG]}
    assert done["sign_in"] == "provider"
    # a second sign-in takes the stored client and addresses
    code, again = tool.run("mailbox", "signin", "--id", record_id)
    assert code == 0, again
    second = stored(hub, account, record_id)
    assert second["oauth"]["refresh_token"] != first["oauth"]["refresh_token"]
    assert second["oauth"]["client_secret"] == SECRET


@pytest.mark.parametrize(
    "argv",
    [
        ["--name", "work"],
        ["--name", "work", "--email", "owner@example.org"],
        ["--name", "work", "--email", "owner@example.org", "--imap-host", "imap.example.org"],
        ["--name", "work", "--email", "owner@example.org", "--provider", "google"],
    ],
)
def test_missing_options_are_named(tool: Tool, account: User, argv: list[str]) -> None:
    code, refused = tool.run("mailbox", "signin", *argv)
    assert (code, refused["error"], refused["reason"]) == (1, "invalid_argument", "sign_in_options")


def test_a_preset_provider_fills_the_addresses(
    tool: Tool, account: User, monkeypatch: pytest.MonkeyPatch, provider: ProviderDouble, browser: list[str]
) -> None:
    monkeypatch.setitem(
        mailsignin.PROVIDERS,
        "google",
        mailsignin.Provider(provider.authorize_url, provider.token_url, "imap.example.org", "imap", {"prompt": "x"}),
    )
    code, done = tool.run(
        "mailbox", "signin", "--provider", "google", "--client-id", provider.client_id, "--client-secret-stdin",
        "--name", "work", "--email", "owner@example.org", stdin=SECRET,
    )  # fmt: skip
    assert code == 0, done
    assert "prompt=x" in browser[0]
    code, refused = tool.run("mailbox", "signin", "--name", "work", "--email", "a@example.org", "--imap-host", "h")
    assert refused["reason"] == "name_taken"
    code, refused = tool.run("mailbox", "signin", "--name", "two", "--email", "a@example.org", "--imap-host", "h")
    assert refused["reason"] == "sign_in_options"
    code, bad = tool.run(
        "mailbox", "signin", "--provider", "google", "--client-id", provider.client_id, "--name", "Work",
        "--email", "owner@example.org",
    )  # fmt: skip
    assert (bad["error"], bad["reason"]) == ("invalid_argument", "name")
    code, bad = tool.run(
        "mailbox", "signin", "--provider", "google", "--client-id", provider.client_id, "--name", "other",
        "--email", "not-an-address",
    )  # fmt: skip
    assert (bad["error"], bad["reason"]) == ("invalid_argument", "mailbox")


def _failed(tool: Tool, provider: ProviderDouble) -> Any:
    code, failed = _new(tool, provider)
    assert (code, failed["error"]) == (1, "sign_in_failed"), failed
    return failed["reason"]


def test_every_way_the_sign_in_does_not_finish(  # noqa: PLR0917 - fixtures
    tool: Tool,
    hub: HubFake,
    account: User,
    provider: ProviderDouble,
    browser: list[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    provider.deny = True
    assert _failed(tool, provider) == "denied"
    provider.deny = False
    provider.fail_next("invalid_client")
    assert _failed(tool, provider) == "token_refused"
    provider.fail_next("not_json")
    assert _failed(tool, provider) == "token_refused"
    provider.fail_next("malformed")
    assert _failed(tool, provider) == "no_refresh_token"
    provider.client_secret = "another"
    assert _failed(tool, provider) == "token_refused"
    _code, listed = tool.run("mailbox", "list")
    assert listed["mailboxes"] == []
    monkeypatch.setattr(mailsignin, "SIGN_IN_TIMEOUT_S", 0.3)
    monkeypatch.setattr(mailsignin, "open_browser", lambda *_args: None)
    assert _failed(tool, provider) == "timeout"


def test_another_attempts_state_and_an_unreachable_token_address_are_refused(
    tool: Tool, account: User, provider: ProviderDouble, ca: DoubleCA, monkeypatch: pytest.MonkeyPatch
) -> None:
    pages: list[int] = []
    visitors: list[threading.Thread] = []

    def wrong_state(_environ: Any, url: str, _fallback: str) -> None:
        def visit() -> None:
            with httpx.Client(verify=ca.client_context()) as client:
                location = client.get(url).headers["location"]
                pages.append(client.get(f"{location.split('?')[0]}/other").status_code)
                pages.append(client.get(location.split("?")[0]).status_code)
                pages.append(client.get(location.replace("state=", "state=x")).status_code)

        visitors.append(threading.Thread(target=visit, daemon=True))
        visitors[-1].start()

    monkeypatch.setattr(mailsignin, "open_browser", wrong_state)
    assert _failed(tool, provider) == "state"
    visitors[0].join(timeout=10)
    assert pages == [404, 200, 200]

    def follow(_environ: Any, url: str, _fallback: str) -> None:
        def visit() -> None:
            with httpx.Client(verify=ca.client_context(), follow_redirects=True) as client:
                client.get(url)

        threading.Thread(target=visit, daemon=True).start()

    monkeypatch.setattr(mailsignin, "open_browser", follow)
    code, failed = tool.run(
        "mailbox", "signin", *_options(provider)[:5], "--token-url", "https://127.0.0.1:1/token", "--scope", "s",
        "--name", "work", "--email", "owner@example.org", "--imap-host", "imap.example.org", stdin=SECRET,
    )  # fmt: skip
    assert (code, failed["error"], failed["reason"]) == (1, "sign_in_failed", "unreachable")


def test_an_idle_connection_never_holds_the_sign_in_past_its_end(
    tool: Tool, account: User, provider: ProviderDouble, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A connection to the loopback listener that sends nothing ends with the wait (the pairing's listener,
    `pairing.serve_loopback`): before, `handle_request` blocked on it without a bound."""
    idle: list[socket.socket] = []

    def connect_and_stay_silent(_environ: Any, url: str, _fallback: str) -> None:
        port = int(parse_qs(urlsplit(url).query)["redirect_uri"][0].split(":")[2].split("/")[0])
        idle.append(socket.create_connection(("127.0.0.1", port)))

    monkeypatch.setattr(mailsignin, "SIGN_IN_TIMEOUT_S", 1.0)
    monkeypatch.setattr(mailsignin, "open_browser", connect_and_stay_silent)
    started = time.monotonic()
    assert _failed(tool, provider) == "timeout"
    assert time.monotonic() - started < 5
    idle[0].close()


def test_a_client_without_a_secret_signs_in_as_a_public_client(
    tool: Tool, hub: HubFake, account: User, provider: ProviderDouble, browser: list[str]
) -> None:
    provider.client_secret = None
    argv = ["--client-id", provider.client_id, "--authorize-url", provider.authorize_url, "--token-url"]
    code, done = tool.run(
        "mailbox", "signin", *argv, provider.token_url, "--scope", "imap", "--name", "pub", "--email", "a@example.org",
        "--imap-host", "imap.example.org",
    )  # fmt: skip
    assert code == 0, done
    assert "client_secret" not in stored(hub, account, done["mailbox_id"])["oauth"]


def test_the_body_takes_exactly_one_sign_in() -> None:
    oauth = {"token_url": "https://login.example.com/t", "client_id": "c", "refresh_token": "r"}
    assert credentials.valid_mailbox(body(name="a"))
    assert credentials.valid_mailbox({**body(), "oauth": oauth} | {"imap_password": "x"}) is False
    neither = {key: value for key, value in body().items() if key != "imap_password"}
    assert credentials.valid_mailbox(neither) is False
    assert credentials.valid_mailbox({**neither, "oauth": oauth})
    assert credentials.valid_mailbox({**neither, "oauth": {**oauth, "token_url": "http://x/t"}}) is False
    assert credentials.valid_mailbox({**neither, "oauth": {**oauth, "extra": "x"}}) is False
    assert credentials.valid_mailbox({**neither, "oauth": {**oauth, "scope": " s"}}) is False
    assert (
        credentials.valid_mailbox({**neither, "oauth": {**oauth, "client_secret": "s", "authorize_url": "x"}}) is False
    )


@pytest.mark.parametrize("preset", ["microsoft", "google"])
def test_signing_in_again_with_the_id_alone_keeps_the_presets_parameters_and_redirect(  # noqa: PLR0917 - fixtures
    tool: Tool,
    hub: HubFake,
    account: User,
    provider: ProviderDouble,
    browser: list[str],
    monkeypatch: pytest.MonkeyPatch,
    preset: str,
) -> None:
    """Review 2 of #997: the preset's authorization parameters (Google's `access_type=offline`) and its redirect
    (Microsoft's `http://localhost:<port>`) are stored with the mailbox, so `mailbox signin --id` alone works."""
    real = mailsignin.PROVIDERS[preset]
    provider.offline_only = preset == "google"
    double = mailsignin.Provider(
        provider.authorize_url, provider.token_url, "imap.example.org", "imap", real.extra, real.redirect_host
    )
    monkeypatch.setitem(mailsignin.PROVIDERS, preset, double)
    first = ["--provider", preset, "--client-id", provider.client_id, "--client-secret-stdin"]
    code, done = tool.run(
        "mailbox", "signin", *first, "--name", "work", "--email", "owner@example.org", stdin=SECRET
    )  # fmt: skip
    assert code == 0, done
    record_id = done["mailbox_id"]
    assert stored(hub, account, record_id)["oauth"]["provider"] == preset
    code, again = tool.run("mailbox", "signin", "--id", record_id)
    assert code == 0, again
    host = "localhost" if preset == "microsoft" else "127.0.0.1"
    for url in browser:
        query = parse_qs(urlsplit(url).query)
        redirect = urlsplit(query["redirect_uri"][0])
        assert (redirect.hostname, redirect.path) == (host, "")
        assert query.get("access_type") == (["offline"] if preset == "google" else None)
    assert len(browser) == 2
    assert fake.state_of(hub).records[record_id]["primary"] is False


def test_a_state_that_is_no_ascii_is_a_refused_state(
    tool: Tool, account: User, provider: ProviderDouble, ca: DoubleCA, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 2 of #997: a callback with a state of any text is `sign_in_failed` `state`, never an internal error."""

    def strange(_environ: Any, url: str, _fallback: str) -> None:
        def visit() -> None:
            with httpx.Client(verify=ca.client_context()) as client:
                location = client.get(url).headers["location"]
                client.get(f"{location.split('?')[0]}?code=a&state=%C3%A4")

        threading.Thread(target=visit, daemon=True).start()

    monkeypatch.setattr(mailsignin, "open_browser", strange)
    assert _failed(tool, provider) == "state"


def test_the_loopback_listener_without_an_ipv6_loopback_serves_ipv4(monkeypatch: pytest.MonkeyPatch) -> None:
    """`pairing.serve_loopback(ipv6=True)` on a computer without `::1` (or with its port taken) serves `127.0.0.1`."""

    def refuse(*_args: Any) -> None:
        raise OSError("no IPv6 loopback")

    monkeypatch.setattr(pairing, "_Loopback6", refuse)
    ports: list[int] = []
    timeout = PlatformError("pairing_timeout")
    with pytest.raises(PlatformError) as expired:
        pairing.serve_loopback(
            lambda _port, _done: http.server.BaseHTTPRequestHandler, ports.append, 0.2, timeout, ipv6=True
        )
    assert expired.value.code == "pairing_timeout"
    assert ports


def _ipv6_loopback() -> bool:
    try:
        with socket.socket(socket.AF_INET6) as probe:
            probe.bind(("::1", 0))
    except OSError:
        return False
    return True


IPV6 = pytest.mark.skipif(not _ipv6_loopback(), reason="this computer has no IPv6 loopback (::1)")


def test_the_ipv6_probe_says_no_where_there_is_no_ipv6_loopback(monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(*_args: Any) -> socket.socket:
        raise OSError("no IPv6")

    monkeypatch.setattr(socket, "socket", refuse)
    assert _ipv6_loopback() is False


def _preset(provider: ProviderDouble, monkeypatch: pytest.MonkeyPatch, name: str = "microsoft") -> list[str]:
    real = mailsignin.PROVIDERS[name]
    double = mailsignin.Provider(
        provider.authorize_url, provider.token_url, "imap.example.org", "imap", real.extra, real.redirect_host
    )
    monkeypatch.setitem(mailsignin.PROVIDERS, name, double)
    return ["--provider", name, "--client-id", provider.client_id, "--client-secret-stdin"]


@IPV6
def test_the_microsoft_redirect_is_served_over_the_ipv6_loopback(  # noqa: PLR0917 - fixtures
    tool: Tool, hub: HubFake, account: User, provider: ProviderDouble, ca: DoubleCA, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Pass 2 of Review 2 of #997: a browser that resolves `localhost` to `::1` reaches the listener - the callback is
    sent explicitly to `[::1]:<port>` and the sign-in completes."""
    served: list[Any] = []
    visitors: list[threading.Thread] = []

    def over_ipv6(_environ: Any, url: str, _fallback: str) -> None:
        def visit() -> None:
            with httpx.Client(verify=ca.client_context()) as client:
                location = urlsplit(client.get(url).headers["location"])
                served.append(location.hostname)
                served.append(client.get(f"http://[::1]:{location.port}/?{location.query}").status_code)

        visitors.append(threading.Thread(target=visit, daemon=True))
        visitors[0].start()

    argv = _preset(provider, monkeypatch)
    monkeypatch.setattr(mailsignin, "open_browser", over_ipv6)
    code, done = tool.run(
        "mailbox", "signin", *argv, "--name", "work", "--email", "owner@example.org", stdin=SECRET
    )  # fmt: skip
    assert code == 0, done
    visitors[0].join(timeout=10)
    assert served == ["localhost", 200]
    assert provider.valid(stored(hub, account, done["mailbox_id"])["oauth"]["refresh_token"])


@IPV6
def test_the_listener_serves_a_request_over_the_ipv6_loopback() -> None:
    """`pairing.serve_loopback(ipv6=True)` answers a request sent to `[::1]:<port>` (the twin listener is served)."""
    answered: list[int] = []

    def handler_for(_port: int, done: Callable[[], None]) -> type[http.server.BaseHTTPRequestHandler]:
        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: Any) -> None:
                """Quiet."""

            def do_GET(self) -> None:
                self.send_response(204)
                self.end_headers()
                done()

        return Handler

    visitors: list[threading.Thread] = []

    def ready(port: int) -> None:
        def visit() -> None:
            with httpx.Client() as client:
                answered.append(client.get(f"http://[::1]:{port}/").status_code)

        visitors.append(threading.Thread(target=visit, daemon=True))
        visitors[0].start()

    pairing.serve_loopback(handler_for, ready, 10.0, PlatformError("pairing_timeout"), ipv6=True)
    visitors[0].join(timeout=10)
    assert answered == [204]


def _always_ready(monkeypatch: pytest.MonkeyPatch) -> None:
    """`select` reports every listener readable although no connection waits (a connection that went away before
    `accept`, as BSD and macOS drop an aborted one from the accept queue)."""
    monkeypatch.setattr(pairing, "select", SimpleNamespace(select=lambda ready, _w, _x, _t: (list(ready), [], [])))


def _within(seconds: float, call: Callable[[], Any]) -> list[Any]:
    """Run `call` in a thread; it must end within `seconds` (a blocked listener would not)."""
    outcome: list[Any] = []

    def run() -> None:
        try:
            outcome.append(call())
        except PlatformError as error:
            outcome.append(error.fields.get("reason", error.code))

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    thread.join(seconds)
    assert not thread.is_alive(), "the loopback listener did not end by its deadline"
    return outcome


def test_a_reported_connection_that_is_gone_never_holds_the_sign_in(
    tool: Tool, account: User, provider: ProviderDouble, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Pass 2 of Review 2 of #997: with both listeners (`localhost`) reported readable and no connection pending, the
    sign-in still ends by its deadline (before, `handle_request` waited without a bound)."""
    argv = _preset(provider, monkeypatch)
    monkeypatch.setattr(mailsignin, "SIGN_IN_TIMEOUT_S", 1.0)
    monkeypatch.setattr(mailsignin, "open_browser", lambda *_args: None)
    _always_ready(monkeypatch)

    def sign_in() -> Any:
        return tool.run(
            "mailbox", "signin", *argv, "--name", "work", "--email", "owner@example.org", stdin=SECRET
        )  # fmt: skip

    ((code, failed),) = _within(8, sign_in)
    assert (code, failed["error"], failed["reason"]) == (1, "sign_in_failed", "timeout")


def test_a_reported_connection_that_is_gone_never_holds_the_pairing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The same for the pairing's listener (`pairing.listen`, one listener on `127.0.0.1`)."""
    pair = pairing.Pairing(Home(tmp_path / "h", "/nonexistent", False), "http://127.0.0.1:1", "n", "h")
    _always_ready(monkeypatch)
    assert _within(8, lambda: pairing.listen(pair, lambda _port: None, timeout=1.0)) == ["pairing_timeout"]


def test_set_mailbox_never_replaces_a_provider_sign_in() -> None:
    """The automatic login's `credentials set-mailbox` keeps the stored primary record's release; a provider sign-in
    (never primary by the hub's rule) is refused rather than overwritten by a password."""
    with pytest.raises(PlatformError) as refused:
        creds.keep_release({}, None, {"oauth": {}})
    assert (refused.value.code, refused.value.fields) == ("invalid_argument", {"reason": "provider_sign_in"})


def test_the_pkce_pair_is_of_the_specified_form() -> None:
    verifier, challenge = mailsignin.pkce()
    assert 43 <= len(verifier) <= 128
    assert len(challenge) == 43
    assert sorted(mailsignin.PROVIDERS) == ["google", "microsoft"]
    for provider in mailsignin.PROVIDERS.values():
        assert provider.token_url.startswith("https://")
        assert provider.authorize_url.startswith("https://")
