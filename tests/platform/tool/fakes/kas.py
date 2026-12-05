"""The KAS API of the mail provider as the agent tool reads it (`agent_platform.kas`): `KasAuth` and `KasApi` over
SOAP 1.1 behind an `httpx.MockTransport`, so no test reaches the provider.

- `KasAuth` answers the session token for the right login and password, else the fault `kas_password_incorrect`.
- `KasApi` needs that token: `get_mailaccounts` answers `accounts`, `update_mailaccount` records the new password per
  mail login in `passwords` and answers `ReturnString` `TRUE` with a nil `ReturnInfo` (an unknown login is the fault
  `mail_login_not_found`, a password outside the provider's 10 to 30 characters `password_syntax_incorrect`). Every
  answer carries `KasFloodDelay` `delay` in the provider's encoding (maps of `item`/`key`/`value`, arrays of `item`).
- `faults` lets the next calls of an action fail with a fault string (in order); `raw` answers the next call of an
  action with exactly these bytes and status.
- `calls` keeps every call as `(method, params)`, the JSON argument as the provider receives it.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any
from xml.etree import ElementTree

import httpx

ENV = "http://schemas.xmlsoap.org/soap/envelope/"
ENC = "http://schemas.xmlsoap.org/soap/encoding/"
XSI = "http://www.w3.org/2001/XMLSchema-instance"
LOGIN = "w0000000"
PASSWORD = "KASCANARY-password-0123"
TOKEN = "KASCANARY-session-token-0123"


def _value(parent: ElementTree.Element, tag: str, value: Any) -> None:
    node = ElementTree.SubElement(parent, tag)
    if isinstance(value, dict):
        node.set(f"{{{XSI}}}type", "ns2:Map")
        for key, inner in value.items():
            item = ElementTree.SubElement(node, "item")
            ElementTree.SubElement(item, "key").text = str(key)
            _value(item, "value", inner)
    elif isinstance(value, list):
        node.set(f"{{{XSI}}}type", "SOAP-ENC:Array")
        for inner in value:
            _value(node, "item", inner)
    elif value is None:
        node.set(f"{{{XSI}}}nil", "true")
    else:
        node.text = str(value)


def answer(value: Any, method: str = "KasApi") -> bytes:
    """A SOAP answer whose `return` is `value` in the provider's encoding."""
    envelope = ElementTree.Element(f"{{{ENV}}}Envelope")
    body = ElementTree.SubElement(envelope, f"{{{ENV}}}Body")
    response = ElementTree.SubElement(body, f"{{urn:xmethodsKasApi}}{method}Response")
    _value(response, "return", value)
    return bytes(ElementTree.tostring(envelope, xml_declaration=True, encoding="UTF-8"))


def fault(text: str) -> bytes:
    envelope = ElementTree.Element(f"{{{ENV}}}Envelope")
    body = ElementTree.SubElement(envelope, f"{{{ENV}}}Body")
    found = ElementTree.SubElement(body, f"{{{ENV}}}Fault")
    ElementTree.SubElement(found, "faultcode").text = "SOAP-ENV:Server"
    ElementTree.SubElement(found, "faultstring").text = text
    return bytes(ElementTree.tostring(envelope, xml_declaration=True, encoding="UTF-8"))


def account(login: str, *addresses: str, autologin: str | None = "N") -> dict[str, Any]:
    """A mail account as `get_mailaccounts` lists it, with settings the tool never sends back (a forward, the quota
    rule and the provider's password field)."""
    found: dict[str, Any] = {
        "mail_login": login,
        "mail_password": "KASCANARY-listed-password",
        "mail_adresses": ",".join(addresses),
        "mail_is_active": "Y",
        "mail_copy_adress": "forward@example.org",
        "quota_rule": "1024",
    }
    if autologin is not None:
        found["webmail_autologin"] = autologin
    return found


@dataclass
class KasFake:
    login: str = LOGIN
    password: str = PASSWORD
    token: str = TOKEN
    delay: object = 0.5
    accounts: list[dict[str, Any]] = field(default_factory=list)
    passwords: dict[str, str] = field(default_factory=dict)
    faults: dict[str, list[str]] = field(default_factory=dict)
    raw: dict[str, list[tuple[int, bytes]]] = field(default_factory=dict)
    calls: list[tuple[str, dict[str, Any]]] = field(default_factory=list)
    requests: list[httpx.Request] = field(default_factory=list)
    pauses: list[float] = field(default_factory=list)
    """The waits of the flood delay (the test's clock moves forward by them)."""

    def actions(self) -> list[str]:
        return [str(params.get("kas_action", method)) for method, params in self.calls]

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        root = ElementTree.fromstring(request.content)
        call = root.find(f"{{{ENV}}}Body")
        assert call is not None
        method = call[0].tag.rsplit("}", 1)[-1]
        params = json.loads(call[0].findtext("Params") or "")
        self.calls.append((method, params))
        name = "KasAuth" if method == "KasAuth" else str(params["kas_action"])
        if self.raw.get(name):
            status, content = self.raw[name].pop(0)
            return httpx.Response(status, content=content)
        if self.faults.get(name):
            return httpx.Response(500, content=fault(self.faults[name].pop(0)))
        if method == "KasAuth":
            assert request.url == "https://kasapi.kasserver.com/soap/KasAuth.php"
            assert (params["kas_auth_type"], params["session_lifetime"]) == ("plain", 1800)
            if (params["kas_login"], params["kas_auth_data"]) != (self.login, self.password):
                return httpx.Response(500, content=fault("kas_password_incorrect"))
            return httpx.Response(200, content=answer(self.token, "KasAuth"))
        assert request.url == "https://kasapi.kasserver.com/soap/KasApi.php"
        assert request.headers["SOAPAction"] == '"urn:xmethodsKasApi#KasApi"'
        if (params["kas_login"], params["kas_auth_type"], params["kas_auth_data"]) != (
            self.login,
            "session",
            self.token,
        ):
            return httpx.Response(500, content=fault("kas_auth_data_incorrect"))
        return self._api(name, params["KasRequestParams"])

    def _api(self, action: str, given: dict[str, Any]) -> httpx.Response:
        if action == "get_mailaccounts":
            info: Any = list(self.accounts)
        elif action == "update_mailaccount":
            by_login = {item["mail_login"]: item for item in self.accounts}
            if given.get("mail_login") not in by_login:
                return httpx.Response(500, content=fault("mail_login_not_found"))
            if not 10 <= len(given["mail_new_password"]) <= 30:
                # the provider takes a mailbox password of 10 to 30 characters
                return httpx.Response(500, content=fault("password_syntax_incorrect"))
            current = by_login[given["mail_login"]]
            # nothing but the password changes: the autologin switch goes back as it was read, nothing else is sent
            kept = {"webmail_autologin": current["webmail_autologin"]} if "webmail_autologin" in current else {}
            assert {k: v for k, v in given.items() if k != "mail_new_password"} == {
                "mail_login": current["mail_login"],
                **kept,
            }, given
            self.passwords[given["mail_login"]] = given["mail_new_password"]
            info = None  # a write answers `ReturnString` TRUE and no `ReturnInfo` (nil), as the provider does
        else:
            return httpx.Response(500, content=fault("unknown_action"))
        result = {
            "Request": {"KasRequestTime": "1764666000", "KasRequestType": action},
            "Response": {"KasFloodDelay": self.delay, "ReturnString": "TRUE", "ReturnInfo": info},
        }
        return httpx.Response(200, content=answer(result))
