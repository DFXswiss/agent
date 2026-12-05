"""The KAS API client of the agent tool (`agent_platform.kas`) against a mocked provider: the session of `KasAuth`, the
flood delay and the refusal `flood_protection`, a session that expired, every fault and every answer the client does
not read. No test reaches the provider."""

from __future__ import annotations

import json
from collections.abc import Callable

import httpx
import pytest

from agent_platform import kas
from agent_platform.kas import Kas, KasError, MailAccount

from .fakes.kas import LOGIN, PASSWORD, TOKEN, KasFake, account, answer, fault


@pytest.fixture
def fake(monkeypatch: pytest.MonkeyPatch) -> KasFake:
    found = KasFake(accounts=[account("m0000001", "Ada@Example.org, alias@example.org")])
    clock = {"now": 50.0}

    def pause(seconds: float) -> None:
        found.pauses.append(seconds)
        clock["now"] += seconds

    monkeypatch.setattr(kas, "client", lambda: httpx.Client(transport=httpx.MockTransport(found.handle)))
    monkeypatch.setattr(kas, "sleep", pause)
    monkeypatch.setattr(kas, "monotonic", lambda: clock["now"])
    return found


def client_of(handler: Callable[[httpx.Request], httpx.Response]) -> Callable[[], httpx.Client]:
    return lambda: httpx.Client(transport=httpx.MockTransport(handler))


def test_a_session_lists_the_mail_accounts_with_the_flood_delay(fake: KasFake) -> None:
    client = Kas(LOGIN, PASSWORD)
    assert client.mail_accounts() == [MailAccount("m0000001", ("ada@example.org", "alias@example.org"), "N")]
    assert client.token == TOKEN
    assert client.mail_accounts()[0].login == "m0000001"
    assert fake.actions() == ["KasAuth", "get_mailaccounts", "get_mailaccounts"]
    assert fake.pauses == [0.5]
    method, auth = fake.calls[0]
    assert (method, auth["session_update_lifetime"], auth["session_lifetime"]) == ("KasAuth", "Y", 600 * 3)
    assert fake.requests[0].headers["SOAPAction"] == '"urn:xmethodsKasApiAuthentication#KasAuth"'
    # the password goes only to KasAuth; every later call carries the token
    assert [PASSWORD in json.dumps(params) for _method, params in fake.calls] == [True, False, False]


def test_flood_protection_waits_and_asks_again_at_most_twice(fake: KasFake) -> None:
    client = Kas(LOGIN, PASSWORD)
    fake.faults["get_mailaccounts"] = ["flood_protection", "flood_protection"]
    assert len(client.mail_accounts()) == 1
    assert fake.pauses == [kas.FLOOD_WAIT_S, kas.FLOOD_WAIT_S]
    fake.faults["get_mailaccounts"] = ["flood_protection"] * 3
    with pytest.raises(KasError) as refused:
        client.mail_accounts()
    assert refused.value.code == "flood_protection"
    assert fake.actions().count("get_mailaccounts") == 3 + 3


def test_flood_protection_of_the_session_waits_and_asks_again(fake: KasFake) -> None:
    fake.faults["KasAuth"] = ["flood_protection"]
    client = Kas(LOGIN, PASSWORD)
    assert len(client.mail_accounts()) == 1
    assert fake.actions() == ["KasAuth", "KasAuth", "get_mailaccounts"]
    assert fake.pauses == [kas.FLOOD_WAIT_S]
    fake.faults["KasAuth"] = ["flood_protection"] * 3
    with pytest.raises(KasError) as refused:
        Kas(LOGIN, PASSWORD).mail_accounts()
    assert refused.value.code == "flood_protection"
    assert fake.actions()[3:] == ["KasAuth"] * 3


def test_an_expired_session_is_opened_again_once(fake: KasFake) -> None:
    client = Kas(LOGIN, PASSWORD)
    client.mail_accounts()
    fake.faults["get_mailaccounts"] = ["kas_session_invalid"]
    assert len(client.mail_accounts()) == 1
    assert fake.actions() == ["KasAuth", "get_mailaccounts", "get_mailaccounts", "KasAuth", "get_mailaccounts"]
    fake.faults["get_mailaccounts"] = ["kas_session_invalid", "kas_session_invalid"]
    with pytest.raises(KasError) as refused:
        client.mail_accounts()
    assert refused.value.code == "kas_session_invalid"


def test_set_password_sends_the_login_the_password_and_the_kept_autologin(fake: KasFake) -> None:
    client = Kas(LOGIN, PASSWORD)
    (mail,) = client.mail_accounts()
    client.set_password(mail, "New-Password-1")
    assert fake.passwords == {"m0000001": "New-Password-1"}
    assert fake.calls[-1][1]["KasRequestParams"] == {
        "mail_login": "m0000001",
        "mail_new_password": "New-Password-1",
        "webmail_autologin": "N",
    }
    fake.accounts = [account("m0000002", "ben@example.org", autologin=None)]
    client.set_password(MailAccount("m0000002", ("ben@example.org",), None), "New-Password-2")
    assert set(fake.calls[-1][1]["KasRequestParams"]) == {"mail_login", "mail_new_password"}
    with pytest.raises(KasError) as unknown:
        client.set_password(MailAccount("m0000003", (), None), "New-Password-3")
    assert unknown.value.code == "mail_login_not_found"
    with pytest.raises(KasError) as too_long:
        client.set_password(MailAccount("m0000002", ("ben@example.org",), None), "x" * 31)
    assert too_long.value.code == "password_syntax_incorrect"
    # the provider's answer to a write: `ReturnString` TRUE, `ReturnInfo` nil (or absent); anything else is unread
    written = {"KasFloodDelay": 0, "ReturnString": "TRUE"}
    fake.raw["update_mailaccount"] = [(200, answer({"Response": written}))]
    client.set_password(mail, "New-Password-4")
    for refused_answer in ({"KasFloodDelay": 0, "ReturnString": "FALSE", "ReturnInfo": None}, {"KasFloodDelay": 0}):
        fake.raw["update_mailaccount"] = [(200, answer({"Response": refused_answer}))]
        with pytest.raises(KasError) as unread:
            client.set_password(mail, "New-Password-5")
        assert unread.value.code == "response_invalid"


@pytest.mark.parametrize(
    ("raw", "code"),
    [
        ((500, fault("kas_password_incorrect")), "kas_password_incorrect"),
        ((500, fault("otp_pin_incorrect")), "otp_pin_incorrect"),
        ((500, fault("sizeof(): Argument #1 must be of type Countable")), "fault"),
        ((500, fault("")), "fault"),
        ((200, answer(["not", "a", "token"], "KasAuth")), "response_invalid"),
        ((200, answer("has space", "KasAuth")), "response_invalid"),
        ((302, b""), "response_invalid"),
    ],
)
def test_a_refused_session_names_its_code(fake: KasFake, raw: tuple[int, bytes], code: str) -> None:
    fake.raw["KasAuth"] = [raw]
    with pytest.raises(KasError) as refused:
        Kas(LOGIN, PASSWORD).mail_accounts()
    assert refused.value.code == code
    assert PASSWORD not in str(refused.value)


@pytest.mark.parametrize("code", sorted(kas.FAULTS - {kas.FLOOD, kas.SESSION_INVALID}))
def test_every_fault_the_client_knows_is_passed_on(fake: KasFake, code: str) -> None:
    """Each fault string of `FAULTS` (the two the client handles itself are tested above), answered to `KasAuth` and to
    a `KasApi` call, reaches the caller as its code."""
    fake.faults["KasAuth"] = [code]
    with pytest.raises(KasError) as refused:
        Kas(LOGIN, PASSWORD).mail_accounts()
    assert refused.value.code == code
    fake.faults["get_mailaccounts"] = [code]
    with pytest.raises(KasError) as answered:
        Kas(LOGIN, PASSWORD).mail_accounts()
    assert answered.value.code == code
    assert fake.actions() == ["KasAuth", "KasAuth", "get_mailaccounts"]


ENVELOPE = b'<E:Envelope xmlns:E="http://schemas.xmlsoap.org/soap/envelope/"><E:Body>%s</E:Body></E:Envelope>'


@pytest.mark.parametrize(
    "content",
    [
        b"not xml",
        b"<other/>",
        b'<!DOCTYPE x [<!ENTITY a "b">]><x>&a;</x>',
        ENVELOPE % b"",
        ENVELOPE % b"<a/><b/>",
        ENVELOPE % b"<KasApiResponse/>",
        ENVELOPE % b"<E:Fault/>",
        ENVELOPE % b"<R><return><item><key>a</key></item></return></R>",
        b" " * (kas.MAX_RESPONSE + 1),
    ],
)
def test_answers_that_do_not_parse_are_response_invalid_or_fault(content: bytes) -> None:
    with pytest.raises(KasError) as refused:
        kas.parse(content)
    assert refused.value.code in ("response_invalid", "fault")
    assert (refused.value.code == "fault") == (content == ENVELOPE % b"<E:Fault/>")


def test_the_providers_encoding_is_decoded() -> None:
    nil = b'<return xmlns:i="http://www.w3.org/2001/XMLSchema-instance" i:nil="true"/>'
    assert kas.parse(ENVELOPE % (b"<R>" + nil + b"</R>")) is None
    typed = b'<return xmlns:i="http://www.w3.org/2001/XMLSchema-instance" i:type="ns2:Map"/>'
    assert kas.parse(ENVELOPE % (b"<R>" + typed + b"</R>")) == {}
    untyped = b"<return><item>a</item><item>b</item></return>"
    assert kas.parse(ENVELOPE % (b"<R>" + untyped + b"</R>")) == ["a", "b"]
    assert kas.parse(answer({"x": [{"y": "1"}], "z": ""})) == {"x": [{"y": "1"}], "z": ""}


@pytest.mark.parametrize(
    ("info", "code"),
    [
        ({"Response": {"KasFloodDelay": 0}}, "response_invalid"),
        ({"Response": {"KasFloodDelay": 0, "ReturnString": "FALSE", "ReturnInfo": []}}, "response_invalid"),
        ({"Other": {}}, "response_invalid"),
        ("TRUE", "response_invalid"),
        ({"Response": {"KasFloodDelay": 0, "ReturnString": "TRUE", "ReturnInfo": "TRUE"}}, "response_invalid"),
        ({"Response": {"KasFloodDelay": 0, "ReturnString": "TRUE", "ReturnInfo": ["x"]}}, "response_invalid"),
        (
            {
                "Response": {
                    "KasFloodDelay": 0,
                    "ReturnString": "TRUE",
                    "ReturnInfo": [{"mail_login": "M1", "mail_adresses": "a"}],
                }
            },
            None,
        ),
        ({"Response": {"KasFloodDelay": 0, "ReturnString": "TRUE", "ReturnInfo": [{"mail_login": "m1"}]}}, None),
    ],
)
def test_mail_account_lists_the_client_does_not_read(fake: KasFake, info: object, code: str | None) -> None:
    fake.raw["get_mailaccounts"] = [(200, answer(info))]
    with pytest.raises(KasError) as refused:
        Kas(LOGIN, PASSWORD).mail_accounts()
    assert refused.value.code == (code or "response_invalid")


def test_an_empty_list_and_the_second_spelling_of_the_addresses(fake: KasFake) -> None:
    empty = {"KasFloodDelay": "x", "ReturnString": "TRUE", "ReturnInfo": ""}
    fake.raw["get_mailaccounts"] = [
        (200, answer({"Response": empty})),
        (200, answer({"Response": {**empty, "ReturnInfo": None}})),
    ]
    client = Kas(LOGIN, PASSWORD)
    assert client.mail_accounts() == []
    assert client.mail_accounts() == []  # no mail account at all: nil
    item = {"mail_login": "m1", "mail_addresses": "B@example.org,", "webmail_autologin": "maybe"}
    listed = {"KasFloodDelay": 0, "ReturnString": "TRUE", "ReturnInfo": [item]}
    fake.raw["get_mailaccounts"] = [(200, answer({"Response": listed}))]
    assert client.mail_accounts() == [MailAccount("m1", ("b@example.org",), None)]
    assert fake.pauses == [kas.MAX_DELAY_S, kas.MAX_DELAY_S]  # an unreadable delay is the longest wait


@pytest.mark.parametrize(
    ("value", "seconds"),
    [(0.5, 0.5), ("2", 2.0), (-1, 0.0), (1e9, kas.MAX_DELAY_S), ("nan", kas.MAX_DELAY_S), (None, kas.MAX_DELAY_S)],
)
def test_the_flood_delay_is_bounded(value: object, seconds: float) -> None:
    assert kas._delay(value) == seconds


def test_a_network_failure_is_unreachable(monkeypatch: pytest.MonkeyPatch) -> None:
    def down(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("slow", request=request)

    monkeypatch.setattr(kas, "client", client_of(down))
    with pytest.raises(KasError) as refused:
        Kas(LOGIN, PASSWORD).open()
    assert refused.value.code == "unreachable"


def test_the_default_client_takes_no_proxy_and_follows_no_redirect() -> None:
    with kas.client() as http:
        assert (http.follow_redirects, http.timeout.read) == (False, kas.TIMEOUT_S)
        assert http._trust_env is False


def test_the_envelope_escapes_the_json_argument() -> None:
    text = kas.envelope(kas.API_NS, "KasApi", {"a": "<&>"}).decode()
    assert '<Params xsi:type="xsd:string">{"a":"&lt;&amp;&gt;"}</Params>' in text
    assert "<ns1:KasApi>" in text
