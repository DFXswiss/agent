"""The KAS API of the mail provider from inside a session: every call is made by a device (ADR-5505).

`subscriptions mailbox --from-kas` calls the provider from the computer the tool runs on (`agent_platform.kas`). In a
session that computer is the guest, which reaches the hub alone (`agent_platform.relay`), so there the command works
with `DeviceKas` instead of `kas.Kas`: the same two calls, each sealed as a device request `kas.call` to the device that
checks the mailboxes of the same command (`subscriptions._device`) - for the organization's login a device that holds
its credential key - and answered through `GET /v1/device-requests/{id}` like every device request. Nothing of it runs
in a request of the hub: the hub stores and relays the sealed request, the device calls the provider.

Who may send the request the hub decides in the transaction that stores it (`agent_hub.requests.store`): the agent of an
ordinary session never (`hub_refused` with `hub_error` `forbidden`, reason `human_only`), the person's hosted
orchestrator only while it is active and has full access. The request is audited with the agent and the person is told
(`device_request`), and the agent's revocation ends it.

What a call answers (`contracts/requests/kas.call.response.json`):

- `done`: the result, as `kas.Kas` gives it;
- `fault`: `kas.KasError` with the provider's code, exactly what the client on the person's computer raises - a
  provider that cannot be reached is `unreachable` there and here, never a refusal;
- anything else is no answer of the provider: a refusal or a failure of the hub is the `PlatformError` it is
  (`hub_unreachable`, `hub_timeout`, `hub_refused`), a device that did not finish the request
  `device_request_failed` with its `failure` and `request_id`, and no answer within `WAIT_S` the same with `failure`
  `timeout`. `maybe_sent` tells for such an error whether the call may have reached the provider all the same.

The provider asks to wait between two calls of one login (`delay` of the answer): the next call waits that long, as
`kas.Kas.call` does. The KAS password and a new mailbox password leave the guest only inside the sealed request and
are never part of an error, an answer or a log line.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from agent_platform import kas, relay
from agent_platform.account import Account
from agent_platform.devicereq import submit, wait
from agent_platform.errors import PlatformError
from agent_platform.hub import may_have_taken_effect

KIND = "kas.call"
WAIT_S = 300
"""How long a call waits for the device's answer: longer than one call can take at the provider with its retries
(`kas.TIMEOUT_S`, `kas.FLOOD_RETRIES`: about four minutes at most)."""
STEPS = frozenset({"done", "fault", "failed"})
NOT_SENT = frozenset({"busy", "forbidden", "upstream_unreachable"})
"""Failures of a device request after which the device did not call the provider: it had no room for the request,
refused it before it read it, or got no answer of the hub to its question directly before the call."""


def in_session() -> bool:
    """Whether the command runs in session mode: the guest reaches the hub alone, so a device calls the provider."""
    return relay.relay_path() is not None


def maybe_sent(error: PlatformError) -> bool:
    """Whether a call that ended with `error` may have reached the provider all the same: the request may be stored
    (`hub.may_have_taken_effect`, or the error names it), unless the device says it never made the call (`NOT_SENT`).
    A verified refusal of the hub means nothing was sent."""
    if error.code == "device_request_failed":
        return error.fields.get("failure") not in NOT_SENT
    return may_have_taken_effect(error) or "request_id" in error.fields


def _accounts(found: object) -> list[kas.MailAccount]:
    listed = []
    for item in found if isinstance(found, list) else []:
        addresses = tuple(str(address).lower() for address in item["addresses"])
        listed.append(kas.MailAccount(item["login"], addresses, item["autologin"]))
    return listed


@dataclass
class DeviceKas:
    """One KAS account whose calls a device makes (module docstring): the fields and the two calls of `kas.Kas` that
    `agent_platform.kas_mailbox` uses."""

    account: Account
    target: tuple[str, Any]
    """The device and its keys from the verified logs (`subscriptions._device`)."""
    login: str
    password: str
    org: str | None = None
    """The organization whose login it is: the request names it (`org_id`, and `owner` in its sealed body)."""
    token: str | None = None
    next_at: float = 0.0

    def _call(self, request: dict[str, Any]) -> dict[str, Any]:
        """One call: its `done` answer, `kas.KasError` for the provider's `fault`, `PlatformError` otherwise."""
        pause = self.next_at - kas.monotonic()
        if pause > 0:
            kas.sleep(pause)
        body: dict[str, Any] = {**request, "login": self.login, "password": self.password}
        if self.org is not None:
            body["owner"] = self.org
        try:
            prepared = submit(self.account, self.target, KIND, body, org=self.org)
        finally:
            body.clear()
            request.clear()
        found = wait(self.account, prepared, WAIT_S, STEPS)
        if found["step"] not in ("done", "fault"):
            failure = found["code"] if found["step"] == "failed" else "timeout"
            raise PlatformError("device_request_failed", failure=failure, request_id=prepared["id"])
        self.next_at = kas.monotonic() + float(found["delay"])
        if found["step"] == "fault":
            raise kas.KasError(found["code"])
        return found

    def mail_accounts(self) -> list[kas.MailAccount]:
        """`kas.Kas.mail_accounts` through the device."""
        return _accounts(self._call({"action": "mail_accounts"}).get("accounts"))

    def set_password(self, mail: kas.MailAccount, password: str) -> None:
        """`kas.Kas.set_password` through the device: the mail account's login, the new password and its own
        `webmail_autologin` as it was read."""
        self._call(
            {"action": "set_password", "mail_login": mail.login, "mail_password": password, "autologin": mail.autologin}
        )
