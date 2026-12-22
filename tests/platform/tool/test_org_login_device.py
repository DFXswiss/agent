"""ADR-1892, the agent tool's side of the device of a login of an organization's subscription: `subscriptions login`
of an admin the organization admitted without its consent and without own workgroup access (`erin` of the admission
log) takes the device the hub prefers among the organization's key holders (`GET /v1/me/devices?purpose=...&org=`),
after the tool's own check that the verified log names it a reader of the organization's credential key
(`devicereq.org_device_keys`); a device the log does not name, and a hub that names none, are `no_device`."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest

from agent_platform import subscriptions
from agent_platform.errors import PlatformError
from agent_runner.crypto.encoding import b64u_decode
from agent_runner.crypto.log import platform, verify
from agent_runner.crypto.log import vectors as v

Json = dict[str, Any]
DEVICE = v.pid("device")
LOGIN = ["subscription_login", "subscription_parallel"]


class Account:
    """The parts of `agent_platform.account.Account` the device choice reads, as `erin` (admitted admin)."""

    def __init__(self, rows: list[Json], preferred: str | None) -> None:
        plat = platform.verify_platform_log(v.platform_builder().entries, v.sig_pk("root")).state
        self.log = verify.verify_log(v.admit_builder().entries, v.sig_pk("alice"), platform=plat)
        self.user_id = v.uid("erin")
        self.rows, self.preferred = rows, preferred
        self.queries: list[dict[str, list[str]]] = []

    def call(self, method: str, path: str, body: Any = None) -> Json:
        target = urlsplit(path)
        assert (method, target.path) == ("GET", "/v1/me/devices")
        self.queries.append(parse_qs(target.query))
        return {"devices": self.rows, "preferred": self.preferred}

    def org_log(self, org: str) -> verify.VerifiedLog:
        assert org == v.ORG
        return self.log

    def platform(self) -> Any:
        return SimpleNamespace(excluded=lambda _state: frozenset())


def _row(device: str, can: list[str]) -> Json:
    return {"device_id": device, "kind": "device", "org_id": v.ORG, "wg_ids": [v.W1], "online": True, "can": can}


def test_the_admitted_admin_is_admitted_without_consent_and_without_workgroup_access() -> None:
    """The scene: `erin` is an active admin of the organization by `admit` (no own `accept`) and holds no explicit
    access to the workgroup of the device; the device reads the organization's credential key."""
    account = Account([], None)
    state = account.log.state
    erin = state.member(account.user_id)
    assert erin is not None
    assert (state.is_admin(account.user_id), erin.consented) == (True, False)
    assert (state.explicit_access(account.user_id, v.W1), state.inherited(account.user_id, v.W1)) == (None, True)


def test_the_login_of_the_organizations_subscription_goes_to_its_key_holder() -> None:
    account = Account([_row(DEVICE, LOGIN)], DEVICE)
    device, keys, parallel = subscriptions._device(account, None, org=v.ORG)  # type: ignore[arg-type]
    found = account.log.state.member(DEVICE)
    assert found is not None
    assert (device, keys, parallel) == (DEVICE, (b64u_decode(found.kem, 32), b64u_decode(found.sig, 32)), True)
    assert account.queries == [{"purpose": ["subscription_login"], "org": [v.ORG]}]
    # the named device as well
    assert subscriptions._device(account, DEVICE, org=v.ORG)[0] == DEVICE  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("rows", "preferred", "named", "reason"),
    [
        # the hub names no device of the organization (the listing of 2026-12-22 for an admitted admin)
        ([], None, None, "device_not_assigned"),
        # the hub prefers a device the verified log does not name a reader of the organization's key
        ([_row(v.pid("stranger"), LOGIN)], v.pid("stranger"), None, "device_not_assigned"),
        # a named device the hub does not list for the organization (`devicereq.serving_reason`)
        ([_row(DEVICE, LOGIN)], DEVICE, v.pid("stranger"), "device_outdated"),
    ],
)
def test_no_device_without_a_key_holder_the_log_confirms(
    rows: list[Json], preferred: str | None, named: Any, reason: str
) -> None:
    account = Account(rows, preferred)
    with pytest.raises(PlatformError) as refused:
        subscriptions._device(account, named, org=v.ORG)  # type: ignore[arg-type]
    assert (refused.value.code, refused.value.fields["reason"]) == ("no_device", reason)
