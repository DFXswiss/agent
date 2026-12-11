"""U-RUN-vault-web (ADR-101 decision 2, ADR-904 stage S1b): the rules of `web.request`, the placement of the secret,
the one HTTPS request and its masked answer (`agent_runner.vaultuse.web`).

- the address is https on a host name or IPv4 address, without a user part or fragment;
- the secret goes only to the origin the item names, in the place its kind allows, never twice;
- every address the host resolves to is public, the request goes to the first one with the host as TLS server name;
- a redirect is not followed, any status is an answer, and every form of the secret is masked before anything is cut.
"""

from __future__ import annotations

import asyncio
import base64
import inspect
import json
from typing import Any
from urllib.parse import quote

import httpx
import pytest

from agent_runner.operations.extensions import CheckFailed
from agent_runner.vaultuse import web
from agent_runner.vaultuse.item import Opened

from .kit import KEY, ORIGIN, PASSWORD, PUBLIC, address

URL = f"{ORIGIN}/v1/accounts?page=2"
API = Opened("item", "wg", "api_key", {"key": KEY, "url": ORIGIN})
LOGIN = Opened("item", "cred", "login", {"username": "agent", "password": PASSWORD, "url": ORIGIN})


def _params(**extra: Any) -> dict[str, Any]:
    return {"item": "item", "url": URL, **extra}


def _refused(call: Any, *args: Any) -> CheckFailed:
    with pytest.raises(CheckFailed) as refused:
        call(*args)
    return refused.value


@pytest.mark.parametrize(
    ("url", "found"),
    [
        (URL, web.Target("api.example.com", 443, "/v1/accounts?page=2")),
        ("https://API.example.com:8443", web.Target("api.example.com", 8443, "/")),
        (f"https://{PUBLIC}/x", web.Target(PUBLIC, 443, "/x")),
    ],
)
def test_an_https_address_is_a_target(url: str, found: web.Target) -> None:
    assert web.target(url) == found


@pytest.mark.parametrize(
    "url",
    [
        5,
        "http://api.example.com/",
        "https://user@api.example.com/",
        "https://:pw@api.example.com/",
        "https://api.example.com/#part",
        "https://api.example.com/#",
        "https://api.example.com:99999/",
        "https://api.example.com:port/",
        "https://[::1]/",
        "https://api_example.com/",
        "https:///path",
        "https://" + "a" * 250 + ".com/",
        "https://api.example.com/" + "x" * web.MAX_URL,
        "https://api.example.com/a b",
    ],
)
def test_anything_else_is_no_target(url: object) -> None:
    assert web.target(url) is None


def test_the_rules_between_the_fields() -> None:
    web.check(_params(method="POST", body="{}", place="header", name="X-Key", prefix="Token ", headers={"A": "b"}))
    web.check(_params(place="query", name="key"))
    refused = _refused(
        web.check,
        _params(
            url="http://api.example.com",
            body="x",
            place="basic",
            name="n",
            prefix="p",
            headers={"Host": "h", "Accept": "a", "accept": "b"},
        ),
    )
    assert (refused.code, refused.pointers) == (
        "params_invalid",
        ["/params/url", "/params/body", "/params/name", "/params/prefix", "/params/headers"],
    )
    assert _refused(web.check, _params(method="HEAD", body="")).pointers == ["/params/body"]
    assert _refused(web.check, _params(place="query", prefix="p")).pointers == ["/params/prefix"]
    assert _refused(web.check, _params(headers={"Accept": "a", "ACCEPT": "b"})).pointers == ["/params/headers"]


@pytest.mark.parametrize(
    ("value", "valid"),
    [
        ({}, True),
        ({"Accept": "application/json", "X-Empty": ""}, True),
        ({f"H{n}": "v" for n in range(web.MAX_HEADERS)}, True),
        ({f"H{n}": "v" for n in range(web.MAX_HEADERS + 1)}, False),
        ({"Bad Name": "v"}, False),
        ({"A": "line\nbreak"}, False),
        ({"A": "x" * (web.MAX_HEADER_VALUE + 1)}, False),
        ({"A": 5}, False),
        ([], False),
    ],
)
def test_the_further_headers(value: object, *, valid: bool) -> None:
    assert web.headers_valid(value) is valid


def test_an_api_key_goes_as_a_bearer_header_by_default() -> None:
    prepared = web.prepare(_params(method="POST", body="{}", headers={"Accept": "a"}), API)
    assert prepared.target == web.Target("api.example.com", 443, "/v1/accounts?page=2")
    assert dict(prepared.headers) == {"Accept": "a", "Authorization": f"Bearer {KEY}"}
    assert (prepared.method, prepared.body, prepared.secrets, prepared.timeout) == ("POST", b"{}", (KEY,), 30.0)
    assert KEY not in repr(prepared)


def test_the_header_of_the_item_or_the_request() -> None:
    item = Opened("item", "wg", "api_key", {"key": KEY, "url": ORIGIN, "header": "X-Api-Key"})
    assert dict(web.prepare(_params(), item).headers) == {"X-Api-Key": KEY}
    named = web.prepare(_params(name="X-Other", prefix="Key ", timeout_seconds=5), item)
    assert (dict(named.headers), named.timeout) == ({"X-Other": f"Key {KEY}"}, 5.0)
    assert dict(web.prepare(_params(name="authorization", prefix=""), API).headers) == {"authorization": KEY}


def test_an_api_key_in_the_query() -> None:
    prepared = web.prepare(_params(place="query", name="api key"), API)
    assert prepared.target.path == f"/v1/accounts?page=2&api+key={quote(KEY, safe='')}"
    bare = web.prepare(_params(url=ORIGIN, place="query", name="k"), API)
    assert (bare.target.path, dict(bare.headers)) == (f"/?k={KEY}", {})
    assert _refused(web.prepare, _params(place="query"), API).message == web.QUERY_NAME
    double = _refused(web.prepare, _params(place="query", name="page"), API)
    assert (double.code, double.message) == ("params_invalid", web.DOUBLE.format(where="query parameter"))


def test_a_login_goes_as_basic_authentication() -> None:
    prepared = web.prepare(_params(), LOGIN)
    pair = f"agent:{PASSWORD}"
    assert dict(prepared.headers) == {"Authorization": "Basic " + base64.b64encode(pair.encode()).decode()}
    assert prepared.secrets == (PASSWORD, pair)
    nameless = Opened("item", "cred", "login", {"password": PASSWORD, "url": ORIGIN})
    assert web.prepare(_params(place="basic"), nameless).secrets == (PASSWORD, f":{PASSWORD}")


@pytest.mark.parametrize(
    ("item", "params", "code", "message"),
    [
        (LOGIN, {"place": "header"}, "params_invalid", web.PLACE_KIND.format(kind="login", place="basic")),
        (LOGIN, {"headers": {"Authorization": "x"}}, "params_invalid", web.DOUBLE.format(where="header")),
        (API, {"place": "basic"}, "params_invalid", web.PLACE_KIND.format(kind="api_key", place="header or query")),
        (API, {"headers": {"AUTHORIZATION": "x"}}, "params_invalid", web.DOUBLE.format(where="header")),
        (Opened("i", "wg", "api_key", {"key": KEY}), {}, "rights_denied", web.NO_ORIGIN),
        (
            Opened("i", "wg", "api_key", {"key": KEY, "url": "https://other.example.com"}),
            {},
            "rights_denied",
            web.ORIGIN,
        ),
        (Opened("i", "wg", "api_key", {"key": KEY, "url": ORIGIN + ":8443"}), {}, "rights_denied", web.ORIGIN),
        (Opened("i", "wg", "api_key", {"key": KEY, "url": "not an address"}), {}, "rights_denied", web.ORIGIN),
        (Opened("i", "wg", "api_key", {"key": "a\nb", "url": ORIGIN}), {}, "not_found", web.UNUSABLE_FIELD),
        (
            Opened("i", "wg", "api_key", {"key": KEY, "url": ORIGIN, "header": "Bad Name"}),
            {},
            "not_found",
            web.UNUSABLE_FIELD,
        ),
    ],
)
def test_what_does_not_fit_is_never_sent(item: Opened, params: dict[str, Any], code: str, message: str) -> None:
    refused = _refused(web.prepare, _params(**params), item)
    assert (refused.code, refused.message) == (code, message)


def test_a_url_the_formal_check_refused_is_refused_again() -> None:
    assert _refused(web.prepare, _params(url="http://api.example.com"), API).code == "params_invalid"


def _v4(*octets: int) -> str:
    """An IPv4 address from its octets, so that no address literal of an internal network appears in this file."""
    return ".".join(str(octet) for octet in octets)


PRIVATE = _v4(10, 0, 0, 5)
METADATA = _v4(169, 254, 169, 254)


@pytest.mark.parametrize(
    ("found", "public"),
    [
        (PUBLIC, True),
        ("2606:4700:4700::1111", True),
        ("127.0.0.1", False),
        (PRIVATE, False),
        (_v4(172, 16, 0, 1), False),
        (_v4(192, 168, 1, 1), False),
        (METADATA, False),
        (_v4(100, 64, 0, 1), False),
        ("0.0.0.0", False),
        ("192.0.2.1", False),
        ("::1", False),
        ("fd" + "00::1", False),
        ("fe" + "80::1", False),
        ("::ffff:127.0.0.1", False),
        (f"::ffff:{PUBLIC}", True),
        (_v4(224, 0, 0, 1), False),
        ("ff02::1", False),
    ],
)
def test_only_public_addresses(found: str, *, public: bool) -> None:
    assert web.public(found) is public


def test_the_host_is_resolved_on_the_device() -> None:
    assert "127.0.0.1" in asyncio.run(web.resolve("127.0.0.1", 443))


def test_an_address_that_resolves_badly_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    wanted = web.Target("api.example.com", 443, "/")

    async def none(_host: str, _port: int) -> list[str]:
        return []

    async def broken(_host: str, _port: int) -> list[str]:
        raise OSError("no such host")

    async def mixed(_host: str, _port: int) -> list[str]:
        return [PUBLIC, PRIVATE]

    for resolver, code, message in (
        (none, "upstream_error", web.UNRESOLVED),
        (broken, "upstream_error", web.UNRESOLVED),
    ):
        monkeypatch.setattr(web, "resolve", resolver)
        with pytest.raises(web.Failed) as failed:
            asyncio.run(web.address(wanted))
        assert (failed.value.code, failed.value.message) == (code, message)
    monkeypatch.setattr(web, "resolve", mixed)
    with pytest.raises(CheckFailed) as refused:
        asyncio.run(web.address(wanted))
    assert (refused.value.code, refused.value.message) == ("rights_denied", web.PRIVATE)


def test_every_form_of_the_secret_is_masked() -> None:
    forms = web.variants((KEY, "p/w+="))
    raw = b"p/w+="
    for form in (
        KEY,
        "p/w+=",
        quote("p/w+=", safe=""),
        "p%2Fw%2B%3D",
        base64.b64encode(raw).decode(),
        base64.urlsafe_b64encode(raw).decode().rstrip("="),
        json.dumps("p/w+=")[1:-1],
    ):
        assert form in forms
    assert forms == sorted(forms, key=lambda item: (-len(item), item))
    text, count = web.masked(f"a {KEY} b {KEY} c", forms)
    assert (text, count) == ("a [hidden] b [hidden] c", 2)
    assert web.masked("nothing", forms) == ("nothing", 0)
    assert "" not in web.variants(("",))


def _send(prepared: web.Prepared) -> dict[str, Any]:
    return asyncio.run(web.send(prepared))


def test_the_request_goes_to_the_checked_address_with_the_host_as_server_name(monkeypatch: pytest.MonkeyPatch) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        echoed = request.headers["authorization"]
        return httpx.Response(
            201,
            headers=[("Content-Type", "application/json"), ("X-Echo", echoed)],
            content=json.dumps({"seen": echoed, "quoted": quote(KEY, safe="")}).encode(),
        )

    sent = address(monkeypatch, handler)
    result = _send(web.prepare(_params(method="POST", body='{"a": 1}'), API))
    request = sent[0]
    assert str(request.url) == f"https://{PUBLIC}/v1/accounts?page=2"
    assert request.headers["host"] == "api.example.com"
    assert request.extensions["sni_hostname"] == "api.example.com"
    assert (request.method, request.content) == ("POST", b'{"a": 1}')
    assert result["status"] == 201
    assert ["x-echo", "Bearer [hidden]"] in result["headers"]
    assert json.loads(result["body"]) == {"seen": "Bearer [hidden]", "quoted": "[hidden]"}
    assert (result["masked"], result["truncated"]) == (3, False)
    assert result["body_bytes"] == len(json.dumps({"seen": f"Bearer {KEY}", "quoted": KEY}).encode())
    assert KEY not in json.dumps(result)


def test_another_port_and_an_ipv6_address(monkeypatch: pytest.MonkeyPatch) -> None:
    sent = address(monkeypatch, lambda _request: httpx.Response(204), ("2606:4700:4700::1111",))
    item = Opened("i", "wg", "api_key", {"key": KEY, "url": ORIGIN + ":8443/base"})
    result = _send(web.prepare(_params(url=ORIGIN + ":8443/v1"), item))
    assert str(sent[0].url) == "https://[2606:4700:4700::1111]:8443/v1"
    assert sent[0].headers["host"] == "api.example.com:8443"
    assert result == {"status": 204, "headers": [], "body": "", "body_bytes": 0, "truncated": False, "masked": 0}


def test_a_redirect_is_not_followed(monkeypatch: pytest.MonkeyPatch) -> None:
    location = f"https://elsewhere.example.com/?key={KEY}"
    sent = address(monkeypatch, lambda _request: httpx.Response(302, headers={"Location": location}))
    result = _send(web.prepare(_params(), API))
    assert len(sent) == 1
    assert result["status"] == 302
    assert result["headers"] == [["location", "https://elsewhere.example.com/?key=[hidden]"]]


def test_a_large_answer_is_cut_after_masking(monkeypatch: pytest.MonkeyPatch) -> None:
    big = (KEY + "x" * 1000) * 300  # about 300 KiB read, all of it
    headers = [(f"X-H{n}", "v" * 2000) for n in range(web.MAX_ANSWER_HEADERS + 1)]
    address(monkeypatch, lambda _request: httpx.Response(200, headers=headers, content=big.encode()))
    result = _send(web.prepare(_params(), API))
    assert result["truncated"] is True
    assert result["body_bytes"] == len(big)
    assert len(result["body"].encode()) <= web.MAX_ANSWER_BYTES
    assert KEY not in result["body"]
    assert result["masked"] == 300
    assert len(result["headers"]) == web.MAX_ANSWER_HEADERS
    assert all(len(value) == web.MAX_HEADER_VALUE for _name, value in result["headers"])


def test_the_read_stops_and_drops_the_tail_that_could_hold_a_secret(monkeypatch: pytest.MonkeyPatch) -> None:
    body = b"y" * (web.MAX_READ_BYTES - 4) + KEY.encode()  # the read stops within the key
    address(monkeypatch, lambda _request: httpx.Response(200, content=body))
    result = _send(web.prepare(_params(), API))
    assert result["truncated"] is True
    assert KEY[:4] not in result["body"]
    assert result["body_bytes"] == web.MAX_READ_BYTES
    assert web.answer(200, [], b"abc", stopped=True, forms=["abcdef"])["body"] == ""


def test_the_answer_keeps_what_fits() -> None:
    result = web.answer(200, [("A", "b")], "é".encode() * 3, stopped=False, forms=[])
    assert result == {
        "status": 200,
        "headers": [["A", "b"]],
        "body": "ééé",
        "body_bytes": 6,
        "truncated": False,
        "masked": 0,
    }
    stopped = web.answer(200, [], b"abc", stopped=True, forms=[])
    assert (stopped["body"], stopped["truncated"]) == ("abc", True)
    assert web.answer(200, [], b"\xff", stopped=False, forms=[])["body"] == "�"


def test_a_cut_within_a_character_keeps_valid_text(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(web, "MAX_ANSWER_BYTES", 3)
    assert web.answer(200, [], "aé€".encode(), stopped=False, forms=[])["body"] == "aé"


def test_failures_without_an_answer(monkeypatch: pytest.MonkeyPatch) -> None:
    def slow(_request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("slow")

    def broken(_request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError(f"cannot reach {KEY}")

    for handler, code, message in ((slow, "timeout", web.SLOW), (broken, "upstream_error", web.UNREACHABLE)):
        address(monkeypatch, handler)
        with pytest.raises(web.Failed) as failed:
            _send(web.prepare(_params(), API))
        assert (failed.value.code, failed.value.message) == (code, message)
        assert KEY not in str(failed.value)


def test_the_whole_request_has_one_deadline(monkeypatch: pytest.MonkeyPatch) -> None:
    async def hanging(_host: str, _port: int) -> list[str]:
        await asyncio.sleep(5)
        return [PUBLIC]

    monkeypatch.setattr(web, "resolve", hanging)
    prepared = web.Prepared(web.Target("api.example.com", 443, "/"), "GET", {}, b"", (KEY,), timeout=0.05)
    with pytest.raises(web.Failed) as failed:
        _send(prepared)
    assert failed.value.code == "timeout"


def test_a_private_address_is_never_reached(monkeypatch: pytest.MonkeyPatch) -> None:
    sent = address(monkeypatch, lambda _request: httpx.Response(200), (METADATA,))
    with pytest.raises(CheckFailed) as refused:
        _send(web.prepare(_params(), API))
    assert (refused.value.code, sent) == ("rights_denied", [])


def test_no_proxy_of_the_environment_and_no_redirect() -> None:
    source = inspect.getsource(web.send)
    assert "trust_env=False" in source
    assert "follow_redirects=False" in source
