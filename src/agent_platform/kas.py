"""The KAS API of the mail provider: the public SOAP API `KasAuth` and `KasApi` of a KAS account (the provider's
"technical administration"), as `subscriptions mailbox --from-kas` uses it (`agent_platform.kas_mailbox`;
11-agent-access.md section 8.4).

- `Kas.open()`: `KasAuth` with `kas_auth_type` `plain` and the stored password; the answer is a session token
  (`session_lifetime` `SESSION_LIFETIME_S`, extended with every call), sent instead of the password with every later
  call (`kas_auth_type` `session`). A refusal `kas_session_invalid` (the token expired) opens a new session once. The
  password and the token stay in memory: never in a result, a log or an error.
- `Kas.call(action, params)`: one `KasApi` call. The provider answers every call with `KasFloodDelay`, the seconds to
  wait before the next call of the same login; the next call waits that long (at most `MAX_DELAY_S`). The refusal
  `flood_protection` carries no delay: the call waits `FLOOD_WAIT_S` and is sent again, at most `FLOOD_RETRIES` times;
  the same holds when `KasAuth` refuses that way while the call opens its session. A call succeeded when its
  `Response` names `ReturnString` `TRUE`; its payload is `ReturnInfo` (nil for a write such as `update_mailaccount`).
- `Kas.mail_accounts()`: `get_mailaccounts`, every mail account with its login, its addresses and its
  `webmail_autologin`; nothing else of the answer is kept (it names further settings, and a password field).
- `Kas.set_password(mail, password)`: `update_mailaccount` with `mail_login` and `mail_new_password`, and the mail
  account's own `webmail_autologin` as it was read (the provider sets that switch to `Y` when it is left out of a call
  that sets a password). No other setting of the mail account (forwarding, quota, responder, ...) is sent, so none
  changes.

A SOAP fault is `KasError` with the provider's fault string when it is one of `FAULTS` (codes of the provider's
reference and of its documented answers), else `fault`: a fault string may be free text and is never passed on. An
answer that does not parse is `response_invalid`, a network failure `unreachable`. The HTTP client is the one of
`client()`: no proxy from the environment, no redirect, the time window `TIMEOUT_S`; tests replace it and never reach
the provider. An answer is at most `MAX_RESPONSE` bytes and must not declare a document type, so no entity of it is
expanded.
"""

from __future__ import annotations

import json
import math
import re
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any
from xml.etree import ElementTree
from xml.sax.saxutils import escape

import httpx

AUTH_URL = "https://kasapi.kasserver.com/soap/KasAuth.php"
API_URL = "https://kasapi.kasserver.com/soap/KasApi.php"
AUTH_NS = "urn:xmethodsKasApiAuthentication"
API_NS = "urn:xmethodsKasApi"
SOAP_ENV = "http://schemas.xmlsoap.org/soap/envelope/"
XSI = "http://www.w3.org/2001/XMLSchema-instance"
TIMEOUT_S = 30.0
SESSION_LIFETIME_S = 1800
MAX_RESPONSE = 4 * 1024 * 1024
MAX_DELAY_S = 60.0
FLOOD_WAIT_S = 2.0
FLOOD_RETRIES = 2
SESSION_INVALID = "kas_session_invalid"
FLOOD = "flood_protection"
TOKEN_RE = re.compile(r"[!-~]{1,512}")
MAIL_LOGIN_RE = re.compile(r"[a-z0-9]{1,32}")
AUTOLOGIN = ("Y", "N")
FAULTS = frozenset(
    {
        FLOOD,
        SESSION_INVALID,
        "got_no_login_data",
        "in_progress",
        "kas_access_forbidden",
        "kas_login_syntax_incorrect",
        "kas_password_incorrect",
        "mail_login_not_found",
        "missing_parameter",
        "no_auth",
        "nothing_to_do",
        "otp_pin_incorrect",
        "password_syntax_incorrect",
        "unkown_action",
        "webmail_autologin_change_requires_new_password",
        "webmail_autologin_syntax_incorrect",
    }
)
"""Fault strings of the provider that are passed on as they are (`unkown_action` is the provider's spelling); every
other one is `fault`."""

sleep: Callable[[float], None] = time.sleep
"""The pause of the flood delay (replaced in tests)."""
monotonic: Callable[[], float] = time.monotonic
"""The clock of the flood delay (replaced in tests)."""


class KasError(Exception):
    """A failure of the KAS API with a code (`FAULTS`, `fault`, `response_invalid`, `unreachable`)."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def client() -> httpx.Client:
    """The HTTP client of every KAS call (module docstring); replaced in tests, they never reach the provider."""
    return httpx.Client(timeout=TIMEOUT_S, follow_redirects=False, trust_env=False)


def envelope(namespace: str, method: str, params: dict[str, Any]) -> bytes:
    """The SOAP 1.1 request of `method`: its one argument `Params` is the JSON text of `params`."""
    text = escape(json.dumps(params, ensure_ascii=True, separators=(",", ":")))
    return (
        '<?xml version="1.0" encoding="UTF-8"?>'
        f'<SOAP-ENV:Envelope xmlns:SOAP-ENV="{SOAP_ENV}" xmlns:ns1="{namespace}" '
        f'xmlns:xsd="http://www.w3.org/2001/XMLSchema" xmlns:xsi="{XSI}">'
        f'<SOAP-ENV:Body><ns1:{method}><Params xsi:type="xsd:string">{text}</Params></ns1:{method}>'
        "</SOAP-ENV:Body></SOAP-ENV:Envelope>"
    ).encode()


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _child(element: ElementTree.Element, name: str) -> ElementTree.Element | None:
    return next((child for child in element if _local(child.tag) == name), None)


def _decode(element: ElementTree.Element) -> Any:
    """A value of the provider's SOAP encoding: a map (`item`s with `key` and `value`) is a dict, an array (`item`s)
    a list, `xsi:nil` None, anything else its text."""
    if element.get(f"{{{XSI}}}nil") == "true":
        return None
    kind = element.get(f"{{{XSI}}}type", "")
    items = [child for child in element if _local(child.tag) == "item"]
    if kind.endswith(":Map") or (items and all(_child(item, "key") is not None for item in items)):
        found: dict[str, Any] = {}
        for item in items:
            key, value = _child(item, "key"), _child(item, "value")
            if key is None or value is None:
                raise KasError("response_invalid")
            found[key.text or ""] = _decode(value)
        return found
    if kind.endswith(":Array") or items:
        return [_decode(item) for item in items]
    return element.text or ""


def parse(content: bytes) -> Any:
    """The decoded `return` of a SOAP answer; `KasError` with the fault's code for a fault (module docstring)."""
    upper = content.upper()
    if len(content) > MAX_RESPONSE or b"<!DOCTYPE" in upper or b"<!ENTITY" in upper:
        raise KasError("response_invalid")
    try:
        root = ElementTree.fromstring(content)
    except ElementTree.ParseError:
        raise KasError("response_invalid") from None
    body = _child(root, "Body") if _local(root.tag) == "Envelope" else None
    if body is None or len(body) != 1:
        raise KasError("response_invalid")
    answer = body[0]
    if _local(answer.tag) == "Fault":
        text = _child(answer, "faultstring")
        code = (text.text or "").strip() if text is not None else ""
        raise KasError(code if code in FAULTS else "fault")
    found = _child(answer, "return")
    if found is None:
        raise KasError("response_invalid")
    return _decode(found)


@dataclass(frozen=True)
class MailAccount:
    """A mail account of the KAS account: its login (the IMAP user), its addresses (lower case) and its
    `webmail_autologin` (`Y`, `N` or None when the answer names none)."""

    login: str
    addresses: tuple[str, ...]
    autologin: str | None


def _account(item: object) -> MailAccount:
    if not isinstance(item, dict):
        raise KasError("response_invalid")
    login = item.get("mail_login")
    addresses = item.get("mail_adresses", item.get("mail_addresses"))
    autologin = item.get("webmail_autologin")
    if not isinstance(login, str) or not MAIL_LOGIN_RE.fullmatch(login) or not isinstance(addresses, str):
        raise KasError("response_invalid")
    found = tuple(sorted({part.strip().lower() for part in addresses.split(",") if part.strip()}))
    return MailAccount(login, found, autologin if autologin in AUTOLOGIN else None)


def _delay(value: object) -> float:
    """`KasFloodDelay` in seconds, between 0 and `MAX_DELAY_S`; an unreadable value is the longest wait."""
    try:
        seconds = float(str(value))
    except ValueError:
        return MAX_DELAY_S
    if math.isnan(seconds):
        return MAX_DELAY_S
    return min(max(seconds, 0.0), MAX_DELAY_S)


@dataclass
class Kas:
    """One KAS account (module docstring): its login and password, the session token and when the next call may go."""

    login: str
    password: str
    token: str | None = None
    next_at: float = 0.0

    def _post(self, url: str, namespace: str, method: str, params: dict[str, Any]) -> Any:
        request = envelope(namespace, method, params)
        params.clear()
        headers = {"Content-Type": "text/xml; charset=utf-8", "SOAPAction": f'"{namespace}#{method}"'}
        try:
            with client() as http:
                response = http.post(url, content=request, headers=headers)
        except httpx.HTTPError:
            raise KasError("unreachable") from None
        if response.status_code not in (200, 500):
            raise KasError("response_invalid")
        return parse(response.content)

    def open(self) -> None:
        """`KasAuth`: the session token of the stored password (module docstring)."""
        params = {
            "kas_login": self.login,
            "kas_auth_type": "plain",
            "kas_auth_data": self.password,
            "session_lifetime": SESSION_LIFETIME_S,
            "session_update_lifetime": "Y",
        }
        token = self._post(AUTH_URL, AUTH_NS, "KasAuth", params)
        if not isinstance(token, str) or not TOKEN_RE.fullmatch(token):
            raise KasError("response_invalid")
        self.token = token

    def call(self, action: str, request: dict[str, Any]) -> Any:
        """One `KasApi` call after the flood delay of the one before (module docstring); its `ReturnInfo` (None when
        the provider names none, as for a write)."""
        floods, renewed = 0, False
        while True:
            pause = self.next_at - monotonic()
            if pause > 0:
                sleep(pause)
            try:
                if self.token is None:
                    self.open()
                params = {
                    "kas_login": self.login,
                    "kas_auth_type": "session",
                    "kas_auth_data": self.token,
                    "kas_action": action,
                    "KasRequestParams": dict(request),
                }
                answer = self._post(API_URL, API_NS, "KasApi", params)
            except KasError as error:
                self.next_at = monotonic() + FLOOD_WAIT_S
                if error.code == SESSION_INVALID and not renewed:
                    self.token, renewed = None, True
                    continue
                floods += error.code == FLOOD
                if error.code != FLOOD or floods > FLOOD_RETRIES:
                    raise
                continue
            response = answer.get("Response") if isinstance(answer, dict) else None
            if not isinstance(response, dict):
                raise KasError("response_invalid")
            self.next_at = monotonic() + _delay(response.get("KasFloodDelay"))
            if response.get("ReturnString") != "TRUE":
                raise KasError("response_invalid")
            return response.get("ReturnInfo")

    def mail_accounts(self) -> list[MailAccount]:
        """`get_mailaccounts`: every mail account of the KAS account (module docstring)."""
        found = self.call("get_mailaccounts", {})
        if found is None or found == "":
            return []
        if not isinstance(found, list):
            raise KasError("response_invalid")
        return [_account(item) for item in found]

    def set_password(self, mail: MailAccount, password: str) -> None:
        """`update_mailaccount` with the login, the new password and the unchanged `webmail_autologin` (module
        docstring)."""
        request = {"mail_login": mail.login, "mail_new_password": password}
        if mail.autologin is not None:
            request["webmail_autologin"] = mail.autologin
        try:
            self.call("update_mailaccount", request)
        finally:
            request.clear()
