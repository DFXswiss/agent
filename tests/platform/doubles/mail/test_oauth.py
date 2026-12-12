"""U-DBL-mail-oauth (ADR-904 stage S2c): the provider double (authorization with PKCE, the token endpoint with
refresh-token rotation and its failures, over HTTPS with the runtime CA) and `AUTHENTICATE XOAUTH2` of the IMAP
double."""

from __future__ import annotations

import base64
import hashlib
import imaplib
import json
from collections.abc import Callable, Iterator
from typing import Any
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest

from agent_doubles.mail.oauth import FAILURES, ProviderDouble
from agent_doubles.mail.testca import DoubleCA

from .conftest import USER, Mail, Wire

REDIRECT = "http://127.0.0.1:8765/callback"


@pytest.fixture
def provider(mail: Mail) -> Iterator[ProviderDouble]:
    started = ProviderDouble(mail.double, USER, client_secret="double-secret").start()
    yield started
    started.stop()


def _client(ca: DoubleCA) -> httpx.Client:
    return httpx.Client(verify=ca.client_context(), follow_redirects=False)


def _challenge(verifier: str) -> str:
    return base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")


def _authorize(client: httpx.Client, provider: ProviderDouble, **query: str) -> httpx.Response:
    params = {
        "response_type": "code",
        "client_id": provider.client_id,
        "redirect_uri": REDIRECT,
        "state": "s1",
        "code_challenge": _challenge("v" * 50),
        "code_challenge_method": "S256",
        **query,
    }
    return client.get(provider.authorize_url, params=params)


def _token(client: httpx.Client, provider: ProviderDouble, **form: str) -> httpx.Response:
    return client.post(
        provider.token_url, data={"client_id": provider.client_id, "client_secret": "double-secret", **form}
    )


def test_authorization_code_with_pkce_then_rotating_refresh_tokens(provider: ProviderDouble, mail_ca: DoubleCA) -> None:
    assert provider.url.startswith("https://127.0.0.1:")
    with _client(mail_ca) as client:
        found = _authorize(client, provider)
        assert found.status_code == 302
        query = parse_qs(urlsplit(found.headers["location"]).query)
        assert query["state"] == ["s1"]
        code = query["code"][0]
        bad = _token(
            client, provider, grant_type="authorization_code", code=code, redirect_uri=REDIRECT, code_verifier="w" * 50
        )
        assert (bad.status_code, bad.json()) == (400, {"error": "invalid_grant"})
        found = _authorize(client, provider)
        code = parse_qs(urlsplit(found.headers["location"]).query)["code"][0]
        answer = _token(
            client, provider, grant_type="authorization_code", code=code, redirect_uri=REDIRECT, code_verifier="v" * 50
        ).json()
        assert answer["token_type"] == "Bearer"
        assert provider.valid(answer["refresh_token"])
        first = answer["refresh_token"]
        rotated = _token(client, provider, grant_type="refresh_token", refresh_token=first).json()
        assert provider.valid(rotated["refresh_token"])
        assert not provider.valid(first)
        again = _token(client, provider, grant_type="refresh_token", refresh_token=first)
        assert (again.status_code, again.json()["error"]) == (400, "invalid_grant")
        assert _token(client, provider, grant_type="password").json() == {"error": "unsupported_grant_type"}
        wrong = client.post(provider.token_url, data={"grant_type": "refresh_token", "client_id": provider.client_id})
        assert (wrong.status_code, wrong.json()) == (401, {"error": "invalid_client"})
        assert client.get(f"{provider.url}/other").status_code == 404
        assert client.post(f"{provider.url}/other").status_code == 404
        chunked = client.post(provider.token_url, content=iter([b"grant_type=x"]))
        assert chunked.status_code == 411
    assert all("double-secret" not in line and first not in line for line in provider.requests)
    assert (
        provider.requests[0] == "authorization_code client_id client_secret code code_verifier grant_type redirect_uri"
    )


def test_authorize_refuses_unknown_clients_and_redirects_off_the_loopback(
    provider: ProviderDouble, mail_ca: DoubleCA
) -> None:
    with _client(mail_ca) as client:
        assert _authorize(client, provider, client_id="other").status_code == 400
        assert _authorize(client, provider, redirect_uri="https://example.com/cb").status_code == 400
        assert _authorize(client, provider, redirect_uri="http://[::1/cb").status_code == 400
        assert _authorize(client, provider, code_challenge_method="plain").status_code == 400
        provider.deny = True
        denied = _authorize(client, provider)
        assert parse_qs(urlsplit(denied.headers["location"]).query) == {"error": ["access_denied"], "state": ["s1"]}


@pytest.mark.parametrize("kind", FAILURES)
def test_every_failure_of_the_token_endpoint(provider: ProviderDouble, mail_ca: DoubleCA, kind: str) -> None:
    provider.slow_seconds = 0.01
    refresh = provider.issue_refresh()
    provider.fail_next(kind)
    with _client(mail_ca) as client:
        found = _token(client, provider, grant_type="refresh_token", refresh_token=refresh)
        expected: dict[str, tuple[int, Any]] = {
            "invalid_grant": (400, {"error": "invalid_grant"}),
            "invalid_client": (401, {"error": "invalid_client"}),
            "server_error": (500, {"error": "server_error"}),
            "malformed": (200, {"token_type": "Bearer"}),
            "slow": (503, {"error": "temporarily_unavailable"}),
        }
        if kind == "not_json":
            assert (found.status_code, found.text) == (200, "<html>sign in</html>")
        elif kind == "huge":
            assert found.status_code == 200
            assert len(found.content) > 64 * 1024
        else:
            assert (found.status_code, json.loads(found.content)) == expected[kind]
        assert _token(client, provider, grant_type="refresh_token", refresh_token=refresh).status_code == 200
    provider.revoke()
    assert not provider.valid(refresh)
    provider.stop()
    provider.stop()  # stopping twice is harmless


def test_xoauth2_signs_in_with_an_issued_token_only(
    provider: ProviderDouble, mail: Mail, mail_ca: DoubleCA, wire: Callable[..., Wire]
) -> None:
    imaps = mail.double.imaps
    assert imaps is not None
    mail.double.store.grant_bearer(USER, "at-1")
    conn = imaplib.IMAP4_SSL("127.0.0.1", imaps.port, ssl_context=mail_ca.client_context(), timeout=10)
    assert conn.authenticate("XOAUTH2", lambda _c: f"user={USER}\x01auth=Bearer at-1\x01\x01".encode())[0] == "OK"
    assert conn.select("INBOX", readonly=True)[0] == "OK"
    conn.logout()
    mail.double.store.revoke_bearer("at-1")
    conn = imaplib.IMAP4_SSL("127.0.0.1", imaps.port, ssl_context=mail_ca.client_context(), timeout=10)
    with pytest.raises(imaplib.IMAP4.error, match="AUTHENTICATIONFAILED"):
        conn.authenticate("XOAUTH2", lambda _c: f"user={USER}\x01auth=Bearer at-1\x01\x01".encode())
    conn.logout()
    mail.double.store.grant_bearer("other@example.test", "at-2")
    assert mail.double.store.authenticate_bearer(USER, "at-2") is None
    assert mail.double.store.authenticate_bearer("other@example.test", "at-2") is None  # no such account
    client = wire(mail.double.imap.host, mail.double.imap.port)
    client.line()
    assert client.imap("a AUTHENTICATE PLAIN")[-1] == "a NO [CANNOT] unsupported mechanism\r\n"
    client.send("b AUTHENTICATE XOAUTH2\r\n")
    assert client.line() == "+ \r\n"
    client.send("not base64!\r\n")
    assert client.until("b")[-1] == "b BAD invalid XOAUTH2 response\r\n"
    client.send("c AUTHENTICATE XOAUTH2\r\n")
    client.line()
    client.send(base64.b64encode(b"user=x\x01auth=Basic y\x01\x01") + b"\r\n")
    assert client.until("c")[-1] == "c NO [AUTHENTICATIONFAILED] Invalid credentials\r\n"
    records = [r for r in mail.double.recorder.journal.records() if r["path"] == "AUTHENTICATE"]
    assert "at-1" not in json.dumps(records)
    assert [r["result"] for r in records] == ["OK", "NO", "NO", "BAD", "NO"]
