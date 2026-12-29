"""Review 2 of #4187 at 0e71c55e, finding 1a: the time of a verification (`Verified.at`, `Further.at`, `HeadRead.at`)
is the moment before the request to GitHub that reads the installation's permissions was sent, for every kind of
installation. A refusal GitHub gave after a revocation during the rest of the check - here each answer of GitHub takes
ten seconds, so the listing of the repositories ends well after the permissions were read - never looks older than
the observation that the permission was granted, so the refusal is not decided again on it (`automerge.granted`).
Red at 0e71c55e: the time was taken after the permissions' read and, for the further and the head read installation,
after the listing."""

from __future__ import annotations

from collections.abc import Callable

import httpx
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa

from agent_hub.dfx_app import identity as identity_file
from agent_hub.dfx_app.provider import DfxAppCredentials, DfxAppProvider, Further
from tests.platform.hub.dfx_app.support import INSTALLATION, PRD, TENANT, Bindings
from tests.platform.hub.dfx_app.test_further import GIFTS, World
from tests.platform.hub.dfx_app.test_head_read import SECOND_INSTALLATION, Accounts, Authorized

ANSWER_SECONDS = 10.0
"""How long each answer of GitHub takes here."""


@pytest.fixture(scope="module")
def key() -> rsa.RSAPrivateKey:
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


class Ticking:
    """A transport handler around `inner` that notes the clock when each path is first asked and lets each answer take
    `ANSWER_SECONDS`, after which GitHub's answer reflects that moment."""

    def __init__(self, inner: Callable[[httpx.Request], httpx.Response], clock: list[float]) -> None:
        self.inner, self.clock = inner, clock
        self.asked: dict[str, float] = {}

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.asked.setdefault(request.url.path, self.clock[0])
        self.clock[0] += ANSWER_SECONDS
        return self.inner(request)


def test_the_own_and_a_further_installation_are_verified_at_the_moment_before_their_permissions_were_asked(
    key: rsa.RSAPrivateKey,
) -> None:
    world = World()
    ticking = Ticking(world.handler, world.own.clock)
    made = DfxAppProvider(
        DfxAppCredentials(INSTALLATION, key),
        identity_file.load(),
        tenant=TENANT,
        origin=PRD,
        binding=Bindings(),
        further=world.further,
        transport=httpx.MockTransport(ticking),
        clock=lambda: world.own.clock[0],
    )
    verified = made.verify()
    assert verified.at == ticking.asked[f"/app/installations/{INSTALLATION}"]
    [further] = made.verify_further().values()
    assert isinstance(further, Further)
    assert further.at == ticking.asked[f"/app/installations/{GIFTS.installation_id}"]
    assert world.own.clock[0] >= further.at + 2 * ANSWER_SECONDS  # the listing ended later: not the verification's time
    assert made.granted_at("workflows", "write")["gift-org"] == further.at


def test_the_head_read_installation_is_verified_at_the_moment_before_its_permissions_were_asked(
    key: rsa.RSAPrivateKey,
) -> None:
    accounts = Accounts()
    ticking = Ticking(accounts.handler, accounts.primary.clock)
    made = DfxAppProvider(
        DfxAppCredentials(INSTALLATION, key),
        identity_file.load(),
        tenant=TENANT,
        origin=PRD,
        binding=Bindings(),
        head_read=Authorized(),
        transport=httpx.MockTransport(ticking),
        clock=lambda: accounts.primary.clock[0],
    )
    made.verify()
    head = made.verify_head_read()
    assert head is not None
    assert head.at == ticking.asked[f"/app/installations/{SECOND_INSTALLATION}"]
    assert accounts.primary.clock[0] >= head.at + 2 * ANSWER_SECONDS
