"""U-HUB-dfx-app (ADR-2842): further installations of the one GitHub App on other GitHub accounts.

Synthetic data only: the inert double of `support.py` for the provider's own installation, and one double per further
account behind one mock transport that routes every request as GitHub would, by the installation of the path and by the
token. Covered: reads and writes of the further account through its own installation, token and permissions; what the
hub reaches with it, also at the first answer after a start; every definite refusal ends that installation alone; no
answer of GitHub keeps it until its verification is stale; a rate limit of either account holds that account alone, for
the reader as well; two further accounts apart from each other; an ambiguous list; and the organization's own binding,
whose refusal ends them all.
"""

from __future__ import annotations

import asyncio
import contextlib
import itertools
import logging
import threading
from concurrent.futures import Future, ThreadPoolExecutor, wait
from dataclasses import dataclass, field
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa

from agent_hub.dfx_app import identity as identity_file
from agent_hub.dfx_app import jobs as verify_jobs
from agent_hub.dfx_app import shared
from agent_hub.dfx_app.binding import Binding
from agent_hub.dfx_app.identity import LEVELS
from agent_hub.dfx_app.provider import (
    TRANSIENT,
    VERIFY_SECONDS,
    DfxAppCredentials,
    DfxAppError,
    DfxAppProvider,
    Further,
)
from agent_hub.dfx_app.reader_app import ReaderApp
from agent_hub.dfx_app.tokens import HubTokens
from agent_hub.github_access import INSTALLED_RETRY_SECONDS, Scope
from agent_hub.github_budgets import hub_meter
from agent_hub.pulls.github_app import GitHubAppError
from tests.platform.hub.dfx_app.support import (
    ACCOUNT_ID,
    APP_ID,
    FULL,
    INSTALLATION,
    PRD,
    REPOS,
    TENANT,
    Bindings,
    GitHub,
    installation_of,
)
from tests.platform.hub.dfx_app.test_head_read import Second

GIFTS = Binding(7373, 3003)
"""The further installation the organization named, on the account `gift-org`."""
THIRD = Binding(8484, 4004)
GIFT = "gift-org/shop"
QUERY = (
    "query($owner: String!, $name: String!)"
    " { rateLimit { remaining resetAt } repository(owner: $owner, name: $name) { id } }"
)
READ = {"metadata": "read"}


def _account(chosen: Binding, login: str, mark: str, *repos: str) -> Second:
    assert chosen.installation_id is not None
    assert chosen.account_id is not None
    found = Second(
        installation=installation_of(chosen.installation_id, login, chosen.account_id, FULL),
        selected=frozenset(repos),
        mark=mark,
    )
    found.installation_id = chosen.installation_id
    return found


@dataclass
class World:
    """The accounts behind one transport and what the organization named (module docstring)."""

    own: GitHub = field(default_factory=GitHub)
    gifts: Second = field(default_factory=lambda: _account(GIFTS, "gift-org", "ghs_gifts", "shop", "shop-api"))
    third: Second = field(default_factory=lambda: _account(THIRD, "third-org", "ghs_third", "site"))
    named: tuple[Binding, ...] = (GIFTS,)
    failing: list[str] = field(default_factory=list)
    """`database`: the list cannot be read; `gifts`: GitHub does not answer for the further installation; `listing`: the
    listing of its repositories times out, after GitHub answered for the installation itself."""

    def further(self, org_id: str, app_id: int) -> tuple[Binding, ...]:
        if "database" in self.failing:
            raise RuntimeError("database gone")
        return self.named if (org_id, app_id) == (TENANT, APP_ID) else ()

    def handler(self, request: httpx.Request) -> httpx.Response:
        authorization = request.headers.get("authorization", "")
        for double in (self.gifts, self.third):
            of_app = request.url.path.startswith(f"/app/installations/{double.installation_id}")
            if of_app or double.mark in authorization:
                if double is self.gifts and "gifts" in self.failing:
                    raise httpx.ConnectError("down")
                listing = request.url.path == "/installation/repositories"
                if double is self.gifts and listing and "listing" in self.failing:
                    raise httpx.ReadTimeout("slow")
                return double.handler(request)
        return self.own.handler(request)


@pytest.fixture(scope="module")
def key() -> rsa.RSAPrivateKey:
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


@pytest.fixture
def world() -> World:
    return World()


def _provider(world: World, key: rsa.RSAPrivateKey, binding: Bindings | None = None) -> DfxAppProvider:
    return DfxAppProvider(
        DfxAppCredentials(INSTALLATION, key),
        identity_file.load(),
        tenant=TENANT,
        origin=PRD,
        binding=binding or Bindings(),
        further=world.further,
        transport=httpx.MockTransport(world.handler),
        clock=lambda: world.own.clock[0],
    )


def _verified(world: World, key: rsa.RSAPrivateKey, binding: Bindings | None = None) -> DfxAppProvider:
    made = _provider(world, key, binding)
    made.verify()
    assert all(isinstance(found, Further) for found in made.verify_further().values())
    return made


def _cold(world: World, key: rsa.RSAPrivateKey) -> DfxAppProvider:
    """A cold start: the provider's own installation verified and the organization's list of further installations in
    force (`_name_further`, as `verify_further` begins), but no check of a further installation taken yet."""
    made = _provider(world, key)
    made.verify()
    binding = made._further_binding
    assert binding is not None
    made._name_further(binding)
    return made


def _reader(world: World, provider: DfxAppProvider) -> ReaderApp:
    return ReaderApp(provider, clock=lambda: world.own.clock[0])


def _rest(app: ReaderApp, repo: str) -> Any:
    return asyncio.run(app.rest(f"/repos/{repo}/pulls"))


def _refused(app: ReaderApp, repo: str) -> GitHubAppError:
    with pytest.raises(GitHubAppError) as raised:
        _rest(app, repo)
    return raised.value


def _code(provider: DfxAppProvider, repo: str = GIFT) -> str:
    with pytest.raises(DfxAppError) as raised:
        provider.role("reader").client("pulls.read", repo, tenant=TENANT)
    return raised.value.code


def _own_works(world: World, provider: DfxAppProvider) -> None:
    """The organization's own installation reads as before."""
    assert _rest(_reader(world, provider), "DFXswiss/agent").data == {}


# --- through the further installation ---


def test_the_further_account_is_read_and_written_through_its_own_installation(
    world: World, key: rsa.RSAPrivateKey
) -> None:
    made = _verified(world, key)
    assert _rest(_reader(world, made), "Gift-Org/Shop").data == {}
    [read] = world.gifts.requests()[-1:]
    assert (read.path, read.authorization[:16]) == (f"/repos/{'Gift-Org/Shop'}/pulls", "Bearer ghs_gifts")
    operation = made.identity.operations["pulls.read"]
    assert world.gifts.mints()[-1].body == {"repositories": ["shop"], "permissions": dict(operation.permissions)}
    # the merge writer's token as well, for exactly the one repository
    merge = made.identity.operations["merge"].permissions
    assert HubTokens(lambda: made).token(GIFT, merge, org=TENANT).startswith("ghs_gifts")
    assert world.gifts.mints()[-1].body == {"repositories": ["shop"], "permissions": dict(merge)}
    assert all("shop" not in str(call.body) for call in world.own.calls)
    _own_works(world, made)


def test_the_merge_writers_refused_token_is_forgotten_there_too(world: World, key: rsa.RSAPrivateKey) -> None:
    made = _verified(world, key)
    tokens, merge = HubTokens(lambda: made), made.identity.operations["merge"].permissions
    first = tokens.token(GIFT, merge, org=TENANT)
    assert tokens.token(GIFT, merge, org=TENANT) == first
    tokens.drop(GIFT, merge, first, org=TENANT)
    assert tokens.token(GIFT, merge, org=TENANT) != first


def test_the_permissions_are_those_of_the_installation_of_the_repository(world: World, key: rsa.RSAPrivateKey) -> None:
    world.gifts.installation["permissions"]["contents"] = "read"
    made = _verified(world, key)
    with pytest.raises(DfxAppError, match="permission_missing"):
        made.writer_token("merge", GIFT, tenant=TENANT)
    made.writer_token("merge", "DFXswiss/agent", tenant=TENANT)
    answer = made.reach_answer()
    assert answer is not None
    assert {name for name, fact in answer.facts.items() if fact.writes is False} == {GIFT, "gift-org/shop-api"}


def _merge_keys(made: DfxAppProvider) -> set[int]:
    """The installations of which a token of `merge` (`contents: write`) is kept."""
    return {key.installation_id for key in made.kept_keys() if ("contents", "write") in key.permissions}


def test_a_permission_withdrawn_from_one_installation_drops_only_its_tokens(
    world: World, key: rsa.RSAPrivateKey
) -> None:
    """Finding 6 of Review 2 of #4187 (security): `contents: write` taken back from the further installation drops its
    kept token of `merge` at its next verification, and the provider's own installation keeps its token; taken back
    from the own installation, the own token goes and the further one's stays. Red on develop: both tokens stayed kept
    and were handed out until their renewal."""
    made = _verified(world, key)
    made.writer_token("merge", GIFT, tenant=TENANT)
    made.writer_token("merge", "DFXswiss/agent", tenant=TENANT)
    gifts = GIFTS.installation_id
    assert _merge_keys(made) == {gifts, INSTALLATION}
    world.gifts.installation["permissions"]["contents"] = "read"
    made.verify_further()
    assert _merge_keys(made) == {INSTALLATION}
    with pytest.raises(DfxAppError, match="permission_missing"):
        made.writer_token("merge", GIFT, tenant=TENANT)
    world.gifts.installation["permissions"]["contents"] = "write"
    made.verify_further()
    made.writer_token("merge", GIFT, tenant=TENANT)
    world.own.installation["permissions"]["contents"] = "read"
    made.verify()
    assert _merge_keys(made) == {gifts}
    mints = len(world.gifts.mints())
    made.writer_token("merge", GIFT, tenant=TENANT)  # the further installation's kept token, untouched
    assert len(world.gifts.mints()) == mints


def test_a_withdrawal_counts_although_the_listing_fails_after_it(world: World, key: rsa.RSAPrivateKey) -> None:
    """Review 2 of #4357, finding 4 (security): GitHub's answer for the further installation shows `contents: write`
    withdrawn, and the listing of its repositories after it times out (`TRANSIENT`, which keeps the last verification).
    The withdrawal counts all the same: its token of `merge` is dropped and no new one is minted, also after a second
    check whose listing fails again; the reads and the provider's own installation go on. Red on develop: the failed
    listing kept the old verification, so the token stayed kept and `merge` was granted until it was older than
    `VERIFY_SECONDS`."""
    made = _verified(world, key)
    made.writer_token("merge", GIFT, tenant=TENANT)
    gifts = GIFTS.installation_id
    assert gifts in _merge_keys(made)
    world.gifts.installation["permissions"]["contents"] = "read"
    world.failing.append("listing")
    for _check in range(2):  # a failed listing never brings the larger grant back
        assert not isinstance(made.verify_further()[7373], Further)
        assert gifts not in _merge_keys(made)
        mints = len(world.gifts.mints())
        with pytest.raises(DfxAppError, match="permission_missing"):
            made.writer_token("merge", GIFT, tenant=TENANT)
        assert len(world.gifts.mints()) == mints
    assert _rest(_reader(world, made), GIFT).data == {}  # `contents: read` still reads
    _own_works(world, made)
    world.failing.clear()
    world.gifts.installation["permissions"]["contents"] = "write"
    made.verify_further()  # a check that passes in full grants it again
    made.writer_token("merge", GIFT, tenant=TENANT)


def test_a_token_minted_while_the_check_reads_the_withdrawal_is_dropped_when_the_check_is_taken(
    world: World, key: rsa.RSAPrivateKey
) -> None:
    """The race of finding 6: the further installation's check reads GitHub outside the provider's lock, and a mint for
    that installation takes the lock while that read is in flight. GitHub gives the token before the withdrawal, the
    check reads the withdrawal, and the mint keeps its token before the check is taken: the take drops it, so no token
    GitHub gave before the withdrawal is kept after the drop, and the next ask is refused from memory. Red on develop:
    the token stayed kept and was handed out.

    The check's answer is handed over only once `writer_token` returned: it mints the token in `_grant` and asks
    `_token` again for it, with the lock free in between, so a withdrawal taken in that gap refuses the second ask
    (`permission_missing`, fail closed). Without the handoff the order of the two threads at the lock decided it."""
    armed, asking, minting, read = threading.Event(), threading.Event(), threading.Event(), threading.Event()
    returned = threading.Event()
    installation_path = f"/app/installations/{GIFTS.installation_id}"

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if armed.is_set() and request.method == "GET" and path == installation_path and not read.is_set():
            asking.set()
            assert minting.wait(10)  # the check's read is in flight while the mint holds the lock
            world.gifts.installation["permissions"]["contents"] = "read"
            found = World.handler(world, request)
            read.set()
            assert returned.wait(10)  # the withdrawal is taken only after `writer_token` returned its token
            return found
        if armed.is_set() and path == f"{installation_path}/access_tokens" and b'"contents"' in request.content:
            given = World.handler(world, request)  # GitHub gives it while the permission still holds
            minting.set()
            assert read.wait(10)  # ... and its answer arrives after the check read the withdrawal
            return given
        return World.handler(world, request)

    world.handler = handler  # type: ignore[method-assign]
    made = _verified(world, key)

    def mint() -> tuple[str, Any]:
        try:
            return made.writer_token("merge", GIFT, tenant=TENANT)
        finally:
            returned.set()

    armed.set()
    with ThreadPoolExecutor(max_workers=2) as pool:
        checked = pool.submit(made.verify_further)
        assert asking.wait(10)  # the check holds no lock while it asks GitHub
        minted = pool.submit(mint)
        both: list[Future[Any]] = [minted, checked]
        wait(both, timeout=20)
    minted.result()  # the mint itself succeeded: GitHub gave the token before the withdrawal
    assert isinstance(checked.result()[GIFTS.installation_id or 0], Further)
    assert GIFTS.installation_id not in _merge_keys(made)
    mints = len(world.gifts.mints())
    with pytest.raises(DfxAppError, match="permission_missing"):
        made.writer_token("merge", GIFT, tenant=TENANT)
    assert len(world.gifts.mints()) == mints


def test_a_repository_of_no_named_account_and_another_organization_stay_refused(
    world: World, key: rsa.RSAPrivateKey
) -> None:
    made = _verified(world, key)
    assert _code(made, "third-org/site") == "repo_outside_account"
    with pytest.raises(DfxAppError, match="cross_tenant"):
        made.role("reader").client("pulls.read", GIFT, tenant="01a20964-2442-7c23-b94c-000000000002")


def test_what_the_hub_reaches_holds_the_further_repositories_from_the_first_answer_on(
    world: World, key: rsa.RSAPrivateKey
) -> None:
    own = frozenset(repo.lower() for repo in REPOS)
    made = _provider(world, key)  # no job ran yet
    assert made.installed_repositories() == own | {"gift-org/shop", "gift-org/shop-api"}
    asked = len(world.gifts.calls)
    assert made.installed_repositories() == own | {"gift-org/shop", "gift-org/shop-api"}
    assert len(world.gifts.calls) == asked  # from memory: the job asks again, not each scope
    world.gifts.selected = frozenset({"shop"})
    made.verify_further()
    assert made.installed_repositories() == own | {"gift-org/shop"}


def test_without_a_further_installation_nothing_is_asked(world: World, key: rsa.RSAPrivateKey) -> None:
    world.named = ()
    made = _verified(world, key)
    assert made.installed_repositories() == frozenset(repo.lower() for repo in REPOS)
    assert world.gifts.calls == []
    assert _code(made) == "repo_outside_account"


# --- its faults are its own ---


@pytest.mark.parametrize(
    ("change", "code"),
    [
        ({"suspended_at": "2026-12-26T00:00:00Z"}, "further_suspended"),
        ({"account": {"id": 9999, "login": "gift-org", "type": "Organization"}}, "further_mismatch"),
        ({"account": {"id": GIFTS.account_id, "login": "gift-org", "type": "User"}}, "further_mismatch"),
        ({"app_id": APP_ID + 1}, "further_mismatch"),
        ({"id": 1}, "further_mismatch"),
        ({"permissions": None}, "further_mismatch"),  # no permission dictionary: no grant (Review 2 of #4357)
    ],
)
def test_a_definite_refusal_ends_that_installation_and_no_other(
    world: World, key: rsa.RSAPrivateKey, change: dict[str, Any], code: str
) -> None:
    world.named = (GIFTS, THIRD)
    made = _verified(world, key)
    client = made.role("reader").client("pulls.read", GIFT, tenant=TENANT)
    world.gifts.installation.update(change)
    outcome = made.verify_further()
    assert outcome[7373] == code
    assert isinstance(outcome[8484], Further)
    assert _code(made) == "repo_outside_account"
    with pytest.raises(DfxAppError) as raised:  # also a client made before
        client.request("GET", f"/repos/{GIFT}/pulls")
    assert raised.value.code == "head_read_unverified"  # `cistatus.NO_CLIENT` holds what a start can get here
    assert not [kept for kept in made.kept_keys() if kept.installation_id == 7373]
    assert _rest(_reader(world, made), "third-org/site").data == {}
    _own_works(world, made)


def test_a_removed_installation_and_a_withdrawn_name_end_it(world: World, key: rsa.RSAPrivateKey) -> None:
    made = _verified(world, key)
    world.gifts.installation_status = 404
    assert made.verify_further() == {7373: "further_installation_missing"}
    assert _code(made) == "repo_outside_account"
    world.gifts.installation_status = 200
    made.verify_further()
    made.role("reader").client("pulls.read", GIFT, tenant=TENANT)
    world.named = ()
    assert made.verify_further() == {}
    assert _code(made) == "repo_outside_account"
    _own_works(world, made)


def test_an_installation_that_ends_while_a_client_is_made_grants_nothing(
    world: World, key: rsa.RSAPrivateKey, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The verify job ends it in its own thread between the look-up of the account and the grant."""
    made = _verified(world, key)
    looked_up = made.further_on("gift-org")
    world.named = ()
    made.verify_further()
    minted = len(world.gifts.mints())
    monkeypatch.setattr(made, "further_on", lambda _owner: looked_up)
    assert _code(made) == "repo_outside_account"
    assert len(world.gifts.mints()) == minted


@pytest.mark.parametrize("ends_by", ["withdrawn", "removed"])
def test_an_installation_another_check_ends_meanwhile_has_its_definite_result(
    world: World, key: rsa.RSAPrivateKey, ends_by: str
) -> None:
    """The job and a scope check at once: the first installation passes here and ends there, by the organization's list
    or by GitHub's answer to the same list, while GitHub is asked for the second one."""
    world.named = (GIFTS, THIRD)
    made = _provider(world, key)
    made.verify()
    answer = world.third.handler

    def ended_meanwhile(request: httpx.Request) -> httpx.Response:
        world.third.handler = answer  # type: ignore[method-assign]
        if ends_by == "withdrawn":
            world.named = (THIRD,)
        else:
            world.gifts.installation_status = 404
        made.verify_further()
        return answer(request)

    world.third.handler = ended_meanwhile  # type: ignore[method-assign]
    outcome = made.verify_further()
    assert all(isinstance(outcome[named], Further) for named in (7373, 8484))
    assert not made.further_pending()
    assert _code(made) == "repo_outside_account"
    assert _rest(_reader(world, made), "third-org/site").data == {}


@pytest.mark.parametrize("ends_by", ["withdrawn", "ambiguous", "removed"])
def test_an_older_check_never_brings_back_what_a_newer_one_ended(
    world: World, key: rsa.RSAPrivateKey, ends_by: str
) -> None:
    """GitHub is still asked for an installation here while another check ends it there: the good answer comes too
    late."""
    made = _provider(world, key)
    made.verify()
    answer = world.gifts.handler

    def ended_meanwhile(request: httpx.Request) -> httpx.Response:
        world.gifts.handler = answer  # type: ignore[method-assign]
        if ends_by == "withdrawn":
            world.named = ()
            assert made.verify_further() == {}
        elif ends_by == "ambiguous":
            world.named = (Binding(ambiguous=True),)
            with pytest.raises(DfxAppError, match="further_ambiguous"):
                made.verify_further()
        else:
            world.gifts.installation_status = 404
            assert made.verify_further() == {7373: "further_installation_missing"}
            world.gifts.installation_status = 200
        return answer(request)

    world.gifts.handler = ended_meanwhile  # type: ignore[method-assign]
    own = frozenset(repo.lower() for repo in REPOS)
    if ends_by == "removed":  # two answers of GitHub contradict each other: it is asked again soon
        assert made.verify_further() == {7373: "further_overtaken"}
        assert _code(made) == "repo_outside_account"
        assert made.further_pending()
        assert made.installed_repositories() == own | {"gift-org/shop", "gift-org/shop-api"}
    else:
        assert made.verify_further() == {7373: "further_ended"}
        assert _code(made) == "repo_outside_account"
        assert not made.further_pending()
        assert made.installed_repositories() == own
    assert not made.further_pending()
    _own_works(world, made)


@pytest.mark.parametrize("refused_by", ["github", "older_list"])
def test_a_late_refusal_never_ends_what_a_newer_check_confirmed(
    world: World, key: rsa.RSAPrivateKey, refused_by: str
) -> None:
    """GitHub is still asked for an installation here while another check confirms it there: the refusal comes too
    late."""
    made = _provider(world, key)
    made.verify()
    answer = world.gifts.handler
    if refused_by == "older_list":
        world.named = (Binding(GIFTS.installation_id, 9999),)  # a wrong account the organization corrects meanwhile

    def confirmed_meanwhile(request: httpx.Request) -> httpx.Response:
        world.gifts.handler = answer  # type: ignore[method-assign]
        world.named = (GIFTS,)
        assert isinstance(made.verify_further()[7373], Further)
        if refused_by == "github":
            return httpx.Response(404, json={"message": "Not Found"})
        return answer(request)

    world.gifts.handler = confirmed_meanwhile  # type: ignore[method-assign]
    late = "further_overtaken" if refused_by == "github" else "further_mismatch"
    assert made.verify_further() == {7373: late}
    made.role("reader").client("pulls.read", GIFT, tenant=TENANT)
    # two answers of GitHub contradict each other: it is asked again soon; an older list says nothing about this one
    assert made.further_pending() == (refused_by == "github")
    installed = made.installed_repositories()
    assert installed is not None
    assert GIFT in installed
    assert not made.further_pending()


def test_an_answer_from_before_a_withdrawal_never_counts_after_the_name_is_back(
    world: World, key: rsa.RSAPrivateKey
) -> None:
    """The organization takes a name off that no check verified yet and names it again, and GitHub does not answer the
    check of the new name: the good answer of the check before the withdrawal comes too late."""
    made = _provider(world, key)
    made.verify()
    answer = world.gifts.handler

    def named_again_meanwhile(request: httpx.Request) -> httpx.Response:
        world.gifts.handler = answer  # type: ignore[method-assign]
        world.named = ()
        assert made.verify_further() == {}
        world.named = (GIFTS,)
        world.failing.append("gifts")
        assert made.verify_further() == {7373: "unreachable"}
        world.failing.clear()
        return answer(request)

    world.gifts.handler = named_again_meanwhile  # type: ignore[method-assign]
    assert made.verify_further() == {7373: "further_overtaken"}
    assert _code(made) == "repo_outside_account"
    assert made.further_pending()
    installed = made.installed_repositories()
    assert installed is not None
    assert GIFT in installed
    assert not made.further_pending()


def test_an_installation_off_the_list_is_not_asked_for_by_a_check_that_named_it(
    world: World, key: rsa.RSAPrivateKey
) -> None:
    """While GitHub is asked for the first installation, the organization takes the second one off. Asked for then, its
    good answer would count as soon as the name is back, though the check of the new name got no answer."""
    world.named = (GIFTS, THIRD)
    made = _provider(world, key)
    made.verify()
    gifts, third = world.gifts.handler, world.third.handler
    asked: list[httpx.Request] = []

    def withdrawn_meanwhile(request: httpx.Request) -> httpx.Response:
        world.gifts.handler = gifts  # type: ignore[method-assign]
        world.named = (GIFTS,)
        made.verify_further()
        return gifts(request)

    def named_again_meanwhile(request: httpx.Request) -> httpx.Response:
        asked.append(request)
        if len(asked) == 1:
            world.named = (GIFTS, THIRD)
            assert made.verify_further()[8484] == "unreachable"
        elif len(asked) == 2:
            raise httpx.ConnectError("down")
        return third(request)

    world.gifts.handler = withdrawn_meanwhile  # type: ignore[method-assign]
    world.third.handler = named_again_meanwhile  # type: ignore[method-assign]
    outcome = made.verify_further()
    assert isinstance(outcome[7373], Further)
    assert outcome[8484] == "further_ended"
    assert asked == []
    assert _code(made, "third-org/site") == "repo_outside_account"


def test_an_earlier_refusal_leaves_a_check_still_running_to_the_next_check(
    world: World, key: rsa.RSAPrivateKey
) -> None:
    """The earlier check is refused while the later one still asks: until that one ends, the reach says that the
    installation may be missing. Review 1 of #4443: the later check was sent before the refusal arrived, so GitHub may
    have read it before the refusal; its good answer is not taken (`further_overtaken`), and the next check decides."""
    made = _verified(world, key)
    answer = world.gifts.handler
    asked, released = threading.Event(), threading.Event()
    calls: list[httpx.Request] = []
    pending: list[bool] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        if len(calls) == 1:
            asked.set()
            assert released.wait(30)
            return httpx.Response(404, json={"message": "Not Found"})
        if len(calls) == 2:
            released.set()
            assert earlier.result(timeout=30) == {7373: "further_installation_missing"}
            pending.append(made.further_pending())
        return answer(request)

    world.gifts.handler = handler  # type: ignore[method-assign]
    with ThreadPoolExecutor(max_workers=1) as threads:
        earlier = threads.submit(made.verify_further)
        try:
            assert asked.wait(30)
            later = made.verify_further()
        finally:
            released.set()
    assert later == {7373: "further_overtaken"}
    assert pending == [True]
    assert made.further_pending()
    assert isinstance(made.verify_further()[7373], Further)
    assert not made.further_pending()
    assert _rest(_reader(world, made), GIFT).data == {}


def test_the_list_read_last_is_the_list_in_force(world: World, key: rsa.RSAPrivateKey) -> None:
    """A list read before the organization withdrew the name never replaces the one read after it."""
    reads: list[tuple[Binding, ...]] = []
    made = _provider(world, key)
    made.verify()
    with ThreadPoolExecutor(max_workers=1) as threads:

        def further(_org: str, _app: int) -> tuple[Binding, ...]:
            read = world.named
            reads.append(read)
            if len(reads) == 1:
                world.named = ()
                newer.append(threads.submit(made.verify_further))
                wait(newer, timeout=0.5)  # it waits until this list is taken
                assert len(reads) == 1
            return read

        newer: list[Future[dict[int, Further | str]]] = []
        made._further_binding = further
        made.verify_further()
        assert newer[0].result(timeout=30) == {}
    assert reads == [(GIFTS,), ()]
    assert _code(made) == "repo_outside_account"
    assert not made.further_pending()


def test_the_providers_own_installation_or_account_is_never_a_further_one(world: World, key: rsa.RSAPrivateKey) -> None:
    world.named = (Binding(INSTALLATION, 3003), Binding(7373, ACCOUNT_ID))
    made = _provider(world, key)
    made.verify()
    assert set(made.verify_further().values()) == {"further_same_as_primary"}
    assert made.guard_of(INSTALLATION) is made.guard  # its one guard is never split


def test_two_different_lists_end_every_further_installation(world: World, key: rsa.RSAPrivateKey) -> None:
    made = _verified(world, key)
    world.named = (Binding(ambiguous=True),)
    with pytest.raises(DfxAppError, match="further_ambiguous"):
        made.verify_further()
    assert _code(made) == "repo_outside_account"
    _own_works(world, made)


@pytest.mark.parametrize("failing", ["gifts", "database"])
def test_no_answer_keeps_it_until_its_verification_is_stale(world: World, key: rsa.RSAPrivateKey, failing: str) -> None:
    made = _verified(world, key)
    reader = _reader(world, made)
    _rest(reader, GIFT)
    world.failing.append(failing)
    if failing == "gifts":
        assert made.verify_further() == {7373: "unreachable"}
    else:
        with pytest.raises(DfxAppError, match="binding_unavailable"):
            made.verify_further()
    made.role("reader").client("pulls.read", GIFT, tenant=TENANT)  # the kept token
    world.own.clock[0] += VERIFY_SECONDS + 1
    refused = _refused(reader, GIFT)
    assert (refused.code, refused.message) == ("unavailable", "further_stale")
    installed = made.installed_repositories()
    assert installed is not None
    assert GIFT in installed  # it stays in the scope, so nothing takes it off the page
    _own_works(world, made)
    world.failing.clear()
    made.verify_further()
    assert _rest(reader, GIFT).data == {}


def _workflows_handed(made: DfxAppProvider) -> bool:
    """Whether the merge writer gets a token of `merge.workflows` for the further repository now (minted at the ask)."""
    try:
        made.writer_token("merge.workflows", GIFT, tenant=TENANT)
    except DfxAppError:
        return False
    return True


def test_a_write_after_a_suspension_github_has_not_reported_yet_carries_no_larger_token(
    world: World, key: rsa.RSAPrivateKey
) -> None:
    """Finding 2 of Review 2 of #4187 at 1b96196d, by its cause: the further installation is suspended and its
    permissions taken back while the provider still holds its verification that grants `workflows: write`. The next
    write's token is minted at that moment and GitHub refuses it (`forbidden`); nothing of the larger scope is kept.
    Red at 1b96196d: the token kept from the write before went on being handed out."""
    made = _verified(world, key)
    assert _workflows_handed(made)
    world.gifts.installation["suspended_at"] = "2027-01-01T00:00:00Z"
    world.gifts.installation["permissions"]["workflows"] = "read"
    with pytest.raises(DfxAppError) as raised:
        made.writer_token("merge.workflows", GIFT, tenant=TENANT)
    assert raised.value.code == "forbidden"
    assert not [item for item in made.kept_keys() if ("workflows", "write") in item.permissions]


def test_a_grant_whose_listing_times_out_is_decided_at_the_next_good_check(
    world: World, key: rsa.RSAPrivateKey, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Finding 3 of Review 2 of #4187 at 1b96196d: GitHub grants the further installation `workflows: write`, and the
    listing of its repositories times out. The check has no definite result, so the installation's last verification
    stays (`TRANSIENT`): the job decides nothing for it yet, as the writer gets no token (`permission_missing`). The
    next good check brings the grant, and the job decides the account's refusals again then, before that check. Red at
    1b96196d: the job took the grant up from the combined level at the timeout while the writer still refused, and the
    next good check showed no change, so a head refused meanwhile stayed refused."""
    from agent_hub.automerge import granted  # noqa: PLC0415 - auto-merge's own module, as the job imports it

    world.gifts.installation["permissions"]["workflows"] = "read"
    decided: list[list[str]] = []

    def decide_again(_pool: object, grants: dict[str, datetime]) -> granted.Run:
        decided.append(sorted(grants))
        return granted.Run(0, False)

    monkeypatch.setattr(granted, "decide_again", decide_again)
    shared.configure(_provider(world, key))
    context: Any = SimpleNamespace(config=SimpleNamespace(), pool=None, clock=lambda: datetime.now(UTC))
    try:
        assert verify_jobs.verify(context) == 1
        made = shared.current()
        assert made is not None
        assert decided == [["dfxswiss"]]  # only the own installation's verification shows the grant
        decided.clear()
        world.gifts.installation["permissions"]["workflows"] = "write"
        world.failing.append("listing")
        assert verify_jobs.verify(context) == 1
        assert "gift-org" not in made.granted_at("workflows", "write")
        assert not _workflows_handed(made)  # what the job decides on and what the writer gets agree
        assert decided == [["dfxswiss"]]
        decided.clear()
        world.failing.clear()
        assert verify_jobs.verify(context) == 1
        assert "gift-org" in made.granted_at("workflows", "write")
        assert decided == [["dfxswiss", "gift-org"]]
        assert _workflows_handed(made)
    finally:
        shared.configure(None)


def overlapping_orders() -> list[tuple[str, ...]]:
    """Every order of two checks of the further installation, `A` and `B`, each sent (`S`), evaluated by GitHub (`E`),
    its withdrawal taken and listed (`W`, `_withdraw_further`) and taken (`R`) in that order, with one change at GitHub
    (`C`) anywhere: the 70 interleavings of the two checks with the change at each of their 9 gaps, generated, so
    overlapping and consecutive checks alike."""
    orders: list[tuple[str, ...]] = []
    for mine in itertools.combinations(range(8), 4):
        steps: list[str] = []
        taken = {"A": 0, "B": 0}
        for index in range(8):
            check = "A" if index in mine else "B"
            steps.append(check + "SEWR"[taken[check]])
            taken[check] += 1
        orders.extend((*steps[:gap], "C", *steps[gap:]) for gap in range(9))
    return orders


ORDERS = overlapping_orders()


def _changed(world: World, change: str) -> None:
    """GitHub's change of the further installation: `workflows: write` taken back, the installation suspended with it
    taken back, `workflows: write` granted, the repository `shop` no longer selected (`unlist`, so the two checks list
    different repositories), or nothing (`none`)."""
    permissions = world.gifts.installation["permissions"]
    if change == "unlist":
        world.gifts.selected = frozenset({"shop-api"})
    if change in ("none", "unlist"):
        return
    if change == "grant":
        permissions["workflows"] = "write"
        return
    permissions["workflows"] = "read"
    if change == "suspend":
        world.gifts.installation["suspended_at"] = "2027-01-01T00:00:00Z"


Read = tuple[Any, dict[str, str], float] | str
"""GitHub's answer for the further installation (`_named`), or the code of its refusal."""


def _read(made: DfxAppProvider) -> Read:
    """GitHub's answer for the further installation now (`_named`), or the code it raised."""
    try:
        return made._named("further", GIFTS.installation_id or 0, GIFTS.account_id or 0)
    except DfxAppError as error:
        return error.code


def _withdrawn(made: DfxAppProvider, ask: int, read: Read) -> None:
    """The withdrawal step of `verify_further` for an answer (`_withdraw_further`); a refusal has none."""
    if not isinstance(read, str):
        made._withdraw_further(GIFTS.installation_id or 0, GIFTS.account_id or 0, ask, read[1])


def _listed(made: DfxAppProvider, read: Read) -> Further | str:
    """The result of a check after its answer: its repositories listed now (`_installed`), or the code of a failure."""
    if isinstance(read, str):
        return read
    installation_id = GIFTS.installation_id or 0
    account, granted, asked = read
    try:
        repos = made._installed(installation_id, account.login)
    except DfxAppError as error:
        return error.code
    return "invalid_answer" if repos is None else Further(installation_id, account, granted, repos, asked)


def _violations(world: World, made: DfxAppProvider, order: tuple[str, ...], change: str) -> list[str]:
    """One order of `ORDERS` through the steps of `verify_further` - the number of the check taken under the lock when
    it is sent, GitHub's answer (`_named`) at `E` with the state of that moment, its withdrawal and right after it its
    listing (`_installed`) at `W`, as `verify_further` runs them, and its result taken under the lock (`_take_further`)
    at `R` (Review 1 of #4443: so a result listed before a change is taken after it) - with a write after every step,
    of `merge.workflows`, whose token is never kept, and of `merge`, whose token is kept (Review 2 of #4443).
    Every step after which a write carried `workflows: write` while GitHub no longer granted it for the repository, or
    a token of that scope was kept, or the kept verification grants `workflows` above the bound of the rule where a
    check is taken (`_wider`), which a refusal of the GitHub double would hide (Review 2 of #4431), or a good result
    taken whose check was sent before a definite refusal arrived, or a token kept after one (Review 1 of #4443); a
    good result that no change could contradict and that is not taken (`_after`)."""
    installation_id, account_id = GIFTS.installation_id or 0, GIFTS.account_id or 0
    asks: dict[str, int] = {}
    reads: dict[str, Read] = {}
    listed: dict[str, Further | str] = {}
    shown: list[tuple[int, int, str]] = []
    sent: dict[str, int] = {}
    refused: list[int] = []
    taken = (made._further_decided.get(installation_id, 0), -1)
    granted_now = change != "grant"
    good = False
    found: list[str] = []
    for index, event in enumerate(order):
        if event == "C":
            _changed(world, change)
            granted_now = change in ("grant", "none")
        elif event[1] == "S":
            with made._lock:
                asks[event[0]] = made._ask_further(installation_id)
            sent[event[0]] = index
        elif event[1] == "E":
            reads[event[0]] = _read(made)
        elif event[1] == "W":
            _withdrawn(made, asks[event[0]], reads[event[0]])
            read = reads[event[0]]
            if not isinstance(read, str):
                shown.append((asks[event[0]], index, read[1].get("workflows", "")))
            listed[event[0]] = _listed(made, read)  # right after its withdrawal step, as `verify_further` lists
        else:
            result = listed[event[0]]
            good = good or isinstance(result, Further)
            with made._lock:
                made._take_further(installation_id, account_id, asks[event[0]], result)
            if made._further_decided.get(installation_id, 0) == asks[event[0]]:  # this check's result was taken
                taken = (asks[event[0]], sent[event[0]])
            faults = _refusal_faults(made, asks[event[0]], result, taken, refused)
            found += [f"{' '.join(order)}: after {event} {fault}" for fault in faults]
            if not isinstance(result, Further) and result not in TRANSIENT:
                refused.append(index)
        handed = _workflows_handed(made)
        _merge_handed(made)  # a token that is kept, so a refusal that keeps it shows (Review 2 of #4443)
        kept = [item for item in made.kept_keys() if ("workflows", "write") in item.permissions]
        if (handed and not granted_now) or kept or _wider(made, shown, taken):
            level = _kept_level(made, "workflows")
            found.append(f"{' '.join(order)}: after {event} handed={handed} kept={len(kept)} level={level}")
    if good and change in ("none", "unlist") and installation_id not in made._further:
        found.append(f"{' '.join(order)}: a good result no answer contradicts was not taken")
    return found + _after(made, order, change)


def _refusal_faults(
    made: DfxAppProvider, ask: int, result: Further | str, taken: tuple[int, int], refused: list[int]
) -> list[str]:
    """After the take of the check number `ask` (Review 1 of #4443): a good result taken although a definite refusal
    arrived after its check was sent (`refused`: the steps of the refusals before), or a kept token of the installation
    after a definite refusal arrived."""
    installation_id = GIFTS.installation_id or 0
    faults: list[str] = []
    if isinstance(result, Further) and taken[0] == ask and any(taken[1] < step for step in refused):
        faults.append("a result sent before a refusal arrived was taken")
    refusal = not isinstance(result, Further) and result not in TRANSIENT
    if refusal and any(item.installation_id == installation_id for item in made.kept_keys()):
        faults.append("a token was kept after a refusal arrived")
    return faults


def _wider(made: DfxAppProvider, shown: list[tuple[int, int, str]], taken: tuple[int, int]) -> bool:
    """Whether the kept verification grants `workflows` above what the rule where a check is taken allows (Review 2 of
    #4420, Review 1 of #4443): the result in force, of the check number `taken[0]` sent at step `taken[1]`, is at most
    what every answer that went through the withdrawal step showed (`shown`: the check's number, the step, the level)
    - of a check not older than it (`_ceiling`), or of any check at a step after it was sent, also before its own
    withdrawal step (`_late_ceiling`; every one after its take narrows at once, `_withdraw_further`, fail closed)."""
    level = _kept_level(made, "workflows")
    bound = [LEVELS.get(seen, 0) for ask, step, seen in shown if ask >= taken[0] or step > taken[1]]
    return level is not None and bool(bound) and LEVELS.get(level, 0) > min(bound)


def _after(made: DfxAppProvider, order: tuple[str, ...], change: str) -> list[str]:
    """After the next check that nothing overlaps: a scope of the writer or a grant the job decides on that is not
    GitHub's."""
    made.verify_further()
    shown = "gift-org" in made.granted_at("workflows", "write")
    found: list[str] = []
    if _workflows_handed(made) != (change in ("grant", "none")):
        found.append(f"{' '.join(order)}: after the next check the scope is not GitHub's")
    if shown != (change in ("grant", "none", "unlist")):
        found.append(f"{' '.join(order)}: after the next check the job's grant is not GitHub's ({shown})")
    return found


@pytest.mark.parametrize(
    ("start", "change"),
    [
        ("warm", "revoke"),
        ("warm", "suspend"),
        ("warm", "grant"),
        ("warm", "unlist"),
        ("cold", "none"),
        ("cold", "unlist"),
    ],
)
def test_no_order_of_two_overlapping_checks_lets_a_write_carry_a_scope_github_took_back(
    key: rsa.RSAPrivateKey, start: str, change: str
) -> None:
    """Review 2 of #4187 at 1b96196d: two checks of the further installation at once (the job's `verify_further` and
    the merge scope's `reach`) are evaluated by GitHub in any order around one revocation, one suspension or one grant
    of `workflows`, a repository no longer selected (the checks list different repositories) or nothing, after a
    verification (`warm`) or before the first (`cold`, Review 2 of #4420). Over every order of sending, GitHub's
    evaluation, the withdrawal step, taking and the change (`ORDERS`), with a write after every step: no write after
    the change carries `workflows: write` where GitHub no longer grants it, no token of that scope is kept, a good
    result that nothing contradicts is taken, and after the next check that nothing overlaps the scope is GitHub's and
    so is the grant the job decides on (`granted_at`). Red at 1b96196d: the kept token was handed out after the change.
    Red at a7c4a846 (cold): a newer check's answer that withdrew nothing dropped the older check's whole result. Red at
    fd4f66b5 (Review 1 of #4443): an older check's answer that arrived while the newer check ran did not cut its
    result, so the kept verification granted `workflows: write` after the revocation until the next check."""
    found: list[str] = []
    for order in ORDERS:
        world = World()
        if change == "grant":
            world.gifts.installation["permissions"]["workflows"] = "read"
        made = _verified(world, key) if start == "warm" else _cold(world, key)
        found += _violations(world, made, order, change)
    assert not found, f"{len(found)} violations in {len(ORDERS)} orders:\n" + "\n".join(found[:20])


def _merge_handed(made: DfxAppProvider) -> bool:
    """Whether the merge writer gets a token of `merge` (`contents: write`) for the further repository now."""
    try:
        made.writer_token("merge", GIFT, tenant=TENANT)
    except DfxAppError:
        return False
    return True


WORLD_STEPS = frozenset({"narrow", "wide", "suspend", "unlist", "relist", "wait"})
"""The steps of `_fenced` that change GitHub or the time (`_world_changed`)."""


def _world_changed(world: World, step: str) -> None:
    """`narrow` and `wide` GitHub's change of `contents`, `suspend` the installation suspended, `unlist` and `relist`
    the repository `shop` taken out of and back into its selection, `wait` half of `VERIFY_SECONDS` and a second."""
    installation = world.gifts.installation
    if step in ("narrow", "wide"):
        installation["permissions"]["contents"] = "read" if step == "narrow" else "write"
    elif step == "suspend":
        installation["suspended_at"] = "2027-01-01T00:00:00Z"
    elif step == "wait":
        world.own.clock[0] += VERIFY_SECONDS / 2 + 1
    else:
        world.gifts.selected = frozenset({"shop-api"}) if step == "unlist" else frozenset({"shop", "shop-api"})


def _reached(made: DfxAppProvider) -> bool:
    """Whether the kept verification of the further installation lists `shop`: what a listing decides, the further
    part of the reach (`DfxAppProvider.reach`, read without its own check here); the writer's token is judged by GitHub
    at its mint, never by this list (module docstring of the provider, "Scope")."""
    kept = made._further.get(GIFTS.installation_id or 0)
    return kept is not None and GIFT in kept.repos


def _kept_level(made: DfxAppProvider, permission: str) -> str | None:
    """The level of `permission` in the kept verification of the further installation (`""` without it), None without
    a kept verification: what the provider itself grants before the writer's exchange (`_grant`, `_token`), whatever
    GitHub would answer to the exchange."""
    kept = made._further.get(GIFTS.installation_id or 0)
    return None if kept is None else kept.permissions.get(permission, "")


def _fenced_result(
    made: DfxAppProvider, step: str, reads: dict[str, Read], listed: dict[str, Further | str]
) -> Further | str:
    """The result a step of `_fenced` takes: `k` listed now, `t` listed before (`l`), `f` a listing that failed."""
    if step[1] == "k":
        return _listed(made, reads[step[0]])
    return listed[step[0]] if step[1] == "t" else "unreachable"


def _fenced(world: World, made: DfxAppProvider, steps: tuple[str, ...]) -> tuple[list[bool], list[str | None]]:
    """The steps of two checks `A` and `B` of the further installation as `verify_further` takes them: `+` the check's
    number taken under the lock, `r` GitHub's answer for the installation (`_named`, or the code of its refusal), `w`
    the withdrawal it shows (`_withdraw_further`), `k` the listing and the result taken (`_take_further`), `l` the
    listing alone and `t` its result taken later (Review 1 of #4443), `f` a listing that fails (`unreachable`) taken; a
    change at GitHub or of the time (`_world_changed`), `X` the merge writer's exchange, `S` the kept verification's
    list (`_reached`). The answer: for each `X` whether it got a token, for each `S` whether the kept list reaches
    `shop`; and for each `X` the kept level of `contents` just before it (`_kept_level`), as a refusal of the GitHub
    double (`422`) would hide a write grant the provider wrongly restored (Review 2 of #4431)."""
    installation_id, account_id = GIFTS.installation_id or 0, GIFTS.account_id or 0
    asks: dict[str, int] = {}
    reads: dict[str, Read] = {}
    listed: dict[str, Further | str] = {}
    handed: list[bool] = []
    kept: list[str | None] = []
    for step in steps:
        if step in WORLD_STEPS:
            _world_changed(world, step)
        elif step == "X":
            kept.append(_kept_level(made, "contents"))
            handed.append(_merge_handed(made))
        elif step == "S":
            handed.append(_reached(made))
        elif step[1] == "+":
            with made._lock:
                asks[step[0]] = made._ask_further(installation_id)
        elif step[1] == "r":
            reads[step[0]] = _read(made)
        elif step[1] == "w":
            _withdrawn(made, asks[step[0]], reads[step[0]])
        elif step[1] == "l":
            listed[step[0]] = _listed(made, reads[step[0]])
        else:
            result = _fenced_result(made, step, reads, listed)
            with made._lock:
                made._take_further(installation_id, account_id, asks[step[0]], result)
    return handed, kept


@pytest.mark.parametrize(
    ("start", "steps", "handed", "kept"),
    [
        # a newer check's withdrawal, its listing fails, then the older check's wide result: it stays withdrawn
        ("warm", ("A+", "Ar", "Aw", "B+", "narrow", "Br", "Bw", "Bf", "Ak", "X"), [False], ["read"]),
        # the exchange before the newer withdrawal gets its token; the withdrawal drops it for good
        (
            "warm",
            ("A+", "Ar", "Aw", "X", "B+", "narrow", "Br", "Bw", "X", "Bf", "Ak", "X"),
            [True, False, False],
            ["write", "read", "read"],
        ),
        # the older check's withdrawal step and its take come after the newer withdrawal and the exchange
        (
            "warm",
            ("A+", "Ar", "B+", "narrow", "Br", "Bw", "Bf", "X", "Aw", "Ak", "X"),
            [False, False],
            ["read", "read"],
        ),
        # the newer check's own take after the older one's: still withdrawn
        (
            "warm",
            ("A+", "Ar", "B+", "narrow", "Br", "Bw", "Aw", "Ak", "X", "Bk", "X"),
            [False, False],
            ["read", "read"],
        ),
        # fail closed: a late older answer from before a new grant narrows it until the next check
        (
            "warm",
            ("narrow", "A+", "Ar", "wide", "B+", "Br", "Bw", "Bk", "X", "Aw", "Ak", "X"),
            [True, False],
            ["write", "read"],
        ),
        # two checks one after the other: the second's withdrawal counts
        ("warm", ("A+", "Ar", "Aw", "Ak", "narrow", "B+", "Br", "Bw", "Bk", "X"), [False], ["read"]),
        # order (a): the older check reads a withdrawal after the newer one was taken; it narrows and drops at once
        (
            "warm",
            ("A+", "B+", "Br", "Bw", "Bk", "X", "narrow", "Ar", "Aw", "Ak", "X"),
            [True, False],
            ["write", "read"],
        ),
        # order (b): the older check's refusal after the newer one's withdrawal step and failed listing ends it
        ("warm", ("A+", "B+", "Br", "Bw", "Bf", "X", "suspend", "Ar", "Aw", "Ak", "X"), [True, False], ["write", None]),
        # cold start: both read the same, the newer listing fails, the older result is taken (Review 2 of #4420)
        ("cold", ("A+", "B+", "Ar", "Br", "Aw", "Bw", "Bf", "Ak", "X"), [True], ["write"]),
        # ... also when the two listings name different repositories
        ("cold", ("A+", "B+", "Ar", "Br", "Aw", "Bw", "unlist", "Bf", "relist", "Ak", "X"), [True], ["write"]),
        # the older result taken renews the kept verification's time
        ("warm", ("wait", "A+", "B+", "Ar", "Br", "Aw", "Bw", "Bf", "Ak", "wait", "X"), [True], ["write"]),
        # the newer check lists without `shop` and is taken: the older listing with it never widens the kept list; the
        # writer's token is GitHub's word at its mint, which selects `shop` again by then
        (
            "warm",
            ("A+", "B+", "Ar", "Br", "Aw", "Bw", "S", "unlist", "Bk", "S", "relist", "Ak", "S", "X"),
            [True, False, False, True],
            ["write"],
        ),
        # the newer listing fails: the older one, without `shop`, is taken, and GitHub refuses the token for the
        # selection, not for a permission: the kept grant is GitHub's
        ("warm", ("A+", "B+", "Ar", "Br", "Aw", "Bw", "Bf", "unlist", "Ak", "S", "X"), [False, False], ["write"]),
        # Review 1 of #4443: the newer check reads before the withdrawal, the older one's answer with it arrives first
        # and narrows; the newer result is taken cut down to it, as that answer arrived while the newer check ran
        ("warm", ("A+", "B+", "Br", "narrow", "Ar", "Aw", "Bw", "Bk", "X"), [False], ["read"]),
        # ... also when the older check's take comes before the newer one's
        (
            "warm",
            ("A+", "B+", "Br", "narrow", "Ar", "Aw", "Ak", "X", "Bw", "Bk", "X"),
            [False, False],
            ["read", "read"],
        ),
        # fail closed: the older answer from before a new grant arrives while the newer check runs and cuts its result;
        # the next check, which nothing overlaps, brings the grant back
        ("warm", ("narrow", "A+", "Ar", "wide", "B+", "Br", "Aw", "Bw", "Bk", "X"), [False], ["read"]),
        # the newer check reads and lists before a suspension, the older one's refusal arrives and ends the
        # installation: the newer good result, sent before that refusal arrived, is not taken; the next check decides
        (
            "warm",
            ("A+", "B+", "Br", "Bw", "Bl", "suspend", "Ar", "Aw", "Ak", "X", "Bt", "X"),
            [False, False],
            [None, None],
        ),
    ],
)
def test_one_fence_by_ask_orders_every_take_and_withdrawal_of_two_checks(
    world: World,
    key: rsa.RSAPrivateKey,
    *,
    start: str,
    steps: tuple[str, ...],
    handed: list[bool],
    kept: list[str | None],
) -> None:
    """Review 2 of #4390, finding 3, Review 1 and Review 2 of #4420 (two checks and one exchange, `_fenced`): it fails
    closed. A newer check's withdrawal whose listing fails is never undone by an older check's good result that
    completes later, which is taken cut down to what the newer answer showed; an older check's answer always narrows
    and drops at once, also a newer grant until the next check, and its refusal still ends the installation. After the
    next check that nothing overlaps the writer's scope is GitHub's. Red on develop before #4420: the older check's wide
    result restored `contents: write`. Red at 49e567ae: orders (a) and (b). Red at a7c4a846: the cold start and the
    renewal, where a newer answer that withdrew nothing dropped the older check's whole result. Review 2 of #4431: the
    kept level of `contents` before each exchange and after the next check, so the double's `422` hides no grant the
    provider restored wrongly. Review 1 of #4443: an answer of any check that arrived while a check ran cuts its good
    result; red at fd4f66b5, where the newer check's result restored `contents: write` after the older answer."""
    made = _verified(world, key) if start == "warm" else _cold(world, key)
    assert _fenced(world, made, steps) == (handed, kept)
    made.verify_further()
    suspended = world.gifts.installation.get("suspended_at") is not None
    contents = world.gifts.installation["permissions"]["contents"]
    assert _kept_level(made, "contents") == (None if suspended else contents)
    assert _merge_handed(made) == (contents == "write" and not suspended and "shop" in world.gifts.selected)


def test_a_result_cut_by_an_older_answer_is_asked_again_at_the_next_reach(world: World, key: rsa.RSAPrivateKey) -> None:
    """Review 1 of #4443: the older check read before GitHub granted `contents: write`, and its answer arrived while the
    newer check ran, so the newer result is taken cut down to it, wrongly. The cut leaves the installation open: the
    merge writer is refused for the permission meanwhile and waits, and the next `reach` asks again and brings the
    grant back, before the job's next pass."""
    made = _verified(world, key)
    steps = ("narrow", "A+", "Ar", "wide", "B+", "Br", "Aw", "Bw", "Bk", "X")
    assert _fenced(world, made, steps) == ([False], ["read"])
    assert made.further_pending()
    found = made.reach()
    assert found is not None
    assert GIFT in found[0]
    assert found[1] is False
    assert _kept_level(made, "contents") == "write"
    assert _merge_handed(made)


@pytest.mark.parametrize(
    "steps",
    [
        # to-do 1: the newer check reads before the grant, publishes it and its listing fails; the older check's result
        # is cut by the first ceiling already, so the second changes nothing more, and it is cut all the same
        ("narrow", "A+", "B+", "Br", "wide", "Ar", "Aw", "Bw", "Bf", "Ak", "X"),
        # the same decision in the next cell: the newer check reads before the grant and is taken, the older one reads
        # it after and is kept out by that take; it read more than is kept, so it is asked again
        ("narrow", "A+", "B+", "Br", "Bw", "Bk", "wide", "Ar", "Aw", "Ak", "X"),
    ],
)
def test_a_result_cut_or_kept_out_is_asked_again_whatever_ceiling_cut_it(
    world: World, key: rsa.RSAPrivateKey, steps: tuple[str, ...]
) -> None:
    """Review 2 of #4443: whether a later answer cut the good result is judged against the result as it was read,
    across all ceilings together, and an older good result that the newer take keeps out leaves the installation open
    where it read a wider grant (`_agrees`). The next `reach` asks again and brings the grant back. Red at 9ca0e4cd: the
    first order cleared the open mark, as the late ceiling changed nothing after the first one had cut; the second kept
    out the wider grant as agreeing, as both results were good."""
    made = _verified(world, key)
    assert _fenced(world, made, steps) == ([False], ["read"])
    assert made.further_pending()
    found = made.reach()
    assert found is not None
    assert GIFT in found[0]
    assert _kept_level(made, "contents") == "write"
    assert _merge_handed(made)


@pytest.mark.parametrize("relisted", [True, False])
def test_an_older_listing_kept_out_reopens_only_where_it_lists_other_repositories(
    world: World, key: rsa.RSAPrivateKey, *, relisted: bool
) -> None:
    """Review 2 of #4456 (`_agrees`): with the same permissions, the newer check B lists without `shop` and is taken;
    the older check A lists after `shop` is selected again and is kept out by that take. Its other list leaves the
    installation open, and the next `reach` brings `shop` back and closes it. Two equal listings open nothing. Red
    without the comparison of the repositories in `_agrees`: the kept-out listing counted as agreeing."""
    made = _verified(world, key)
    before, after = ("unlist",), ("relist",) if relisted else ()
    steps = (*before, "A+", "B+", "Br", "Bw", "Bk", *after, "Ar", "Aw", "Ak", "S")
    assert _fenced(world, made, steps) == ([False], [])
    assert made.further_pending() is relisted
    found = made.reach()
    assert found is not None
    assert (GIFT in found[0]) is relisted
    assert not made.further_pending()
    assert _reached(made) is relisted
    assert _kept_level(made, "contents") == "write"


@pytest.mark.parametrize("failing", ["gifts", "database", "repositories"])
def test_without_an_answer_since_the_start_the_reach_says_so_and_is_asked_again_soon(
    world: World, key: rsa.RSAPrivateKey, failing: str
) -> None:
    """A first check without an answer never looks like GitHub's word that the further repositories are out of reach."""
    world.failing.append(failing)
    listed = ("GET", "/installation/repositories")
    if failing == "repositories":
        world.gifts.answers[listed] = (200, {"repositories": "no list"}, {})
    made = _provider(world, key)
    made.verify()
    now = [0.0]
    scope = Scope(TENANT, reach=made.reach, clock=lambda: now[0])
    scope.refresh_installed()
    assert (scope.known, scope.reaches("dfxswiss/agent"), scope.reaches(GIFT)) == (True, True, False)
    # the own account is decided, the further one is not
    assert (scope.decides("DFXswiss/other"), scope.decides(GIFT)) == (True, False)
    if failing == "repositories":
        assert made.verify_further() == {7373: "invalid_answer"}
    world.failing.clear()
    world.gifts.answers.clear()
    if failing == "gifts":
        made.verify_further()  # the job was first; the scope still asks again for itself
    now[0] += INSTALLED_RETRY_SECONDS
    scope.refresh_installed()
    assert (scope.reaches(GIFT), scope.decides(GIFT), scope.decides("nobody/site")) == (True, True, True)


@pytest.mark.parametrize("failing", ["gifts", "database", "listing"])
def test_a_kept_list_github_did_not_confirm_is_no_complete_answer(
    world: World, key: rsa.RSAPrivateKey, failing: str
) -> None:
    """Review 2 of #5708: the further installation was verified, a repository is added to it, and the check that would
    read it fails. What is kept stays reachable, yet the answer says that it may lack some, until the next ask after
    GitHub answers again. Red before: the old list counted as complete."""
    made = _verified(world, key)
    world.gifts.selected = frozenset({"shop", "shop-api", "new"})
    world.failing.append(failing)
    with contextlib.suppress(DfxAppError):
        made.verify_further()
    found = made.reach()
    assert found is not None
    assert (GIFT in found[0], "gift-org/new" in found[0], found[1]) == (True, False, True)
    world.failing.clear()
    found = made.reach()
    assert found is not None
    assert (GIFT in found[0], "gift-org/new" in found[0], found[1]) == (True, True, False)


def test_a_renewal_without_an_answer_leaves_every_installation_in_doubt(world: World, key: rsa.RSAPrivateKey) -> None:
    """Review 1 of #5708: GitHub told of a change of an installation and then fails for the App itself, while the
    verifications in force are young and the lists are read. The answer names the accounts it may be wrong about, and
    the next renewal settles them. Red before: it counted as complete."""
    made = _verified(world, key)
    found = made.reach_answer()
    assert found is not None
    assert (found.partial, found.lacking, found.sure) == (False, frozenset(), world.own.clock[0])
    checked = world.own.clock[0]
    world.own.clock[0] += 30
    found = made.reach_answer()
    assert found is not None
    assert found.sure == checked  # the checks it rests on, not the ask
    world.failing.append("gifts")
    world.own.installation_status = 500
    assert not made.renew()
    found = made.reach_answer()
    assert found is not None
    assert (found.partial, found.lacking) == (True, frozenset({"dfxswiss", "gift-org"}))
    world.own.installation_status = 200
    assert made.renew()
    found = made.reach_answer()
    assert found is not None
    # the other accounts are decided, and what is in doubt makes them no older
    assert (found.partial, found.lacking, found.sure) == (True, frozenset({"gift-org"}), checked + 30)
    world.failing.clear()
    found = made.reach_answer()
    assert found is not None
    assert (found.partial, found.lacking) == (False, frozenset())


def test_an_installation_only_an_unread_list_names_is_in_doubt(world: World, key: rsa.RSAPrivateKey) -> None:
    """Review 2 of #5708: the organization named none, then names one, and the list cannot be read when GitHub's
    delivery about it has the hub ask. Red before: none was open, so the answer counted as complete and was not asked
    again."""
    world.named = ()
    made = _verified(world, key)
    assert not made.further_pending()
    world.named = (GIFTS,)
    world.failing.append("database")
    assert made.renew()
    found = made.reach_answer()
    assert found is not None
    assert (GIFT in found.repos, found.partial, found.lacking) == (False, True, frozenset({""}))
    world.failing.clear()
    found = made.reach_answer()
    assert found is not None
    assert (GIFT in found.repos, found.partial, found.lacking) == (True, False, frozenset())


def test_a_suspension_outlives_a_failure_right_behind_it(world: World, key: rsa.RSAPrivateKey) -> None:
    """Review 2 of #5708: GitHub says that the installation is suspended, and fails at the very next request. Red
    before: the ask verified it a second time and lost the word, so the rights stayed."""
    made = _verified(world, key)

    def renew() -> bool:
        found = made.renew()
        world.own.installation_status = 500
        return found

    scope = Scope(TENANT, reach=made.reach_answer, renew=renew, ended=made.ended, clock=lambda: 0.0)
    world.own.installation["suspended_at"] = "2027-01-02T00:00:00Z"
    assert scope.refresh_installed(anew=True)
    assert scope.answered().ended == "dfxswiss"
    assert scope.refresh_installed(anew=True) is False  # a failure alone still says nothing
    assert scope.answered().ended is None


def test_an_open_installation_never_verified_has_no_account_to_name(world: World, key: rsa.RSAPrivateKey) -> None:
    world.failing.append("gifts")
    made = _provider(world, key)
    made.verify()
    found = made.reach_answer()
    assert found is not None
    assert (found.partial, found.lacking) == (True, frozenset({""}))
    world.own.installation_status = 500
    assert not made.renew()
    found = made.reach_answer()
    assert found is not None
    assert found.lacking == frozenset({"", "dfxswiss"})  # the one it knows is not lost beside it


def test_a_check_that_ends_after_the_answer_never_makes_it_look_complete(
    world: World, key: rsa.RSAPrivateKey, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The scope's answer lacks the further repositories, and the job's check verifies them right after it, before the
    scope kept the answer: the answer still says that it may lack them."""
    world.failing.append("gifts")
    made = _provider(world, key)
    made.verify()
    answered = made.reach

    def verified_after() -> tuple[frozenset[str], bool] | None:
        found = answered()
        world.failing.clear()
        assert isinstance(made.verify_further()[7373], Further)
        assert not made.further_pending()
        return found

    monkeypatch.setattr(made, "reach", verified_after)
    now = [0.0]
    scope = Scope(TENANT, reach=HubTokens(lambda: made).reach, clock=lambda: now[0])
    scope.refresh_installed()
    assert (scope.reaches(GIFT), scope.decides(GIFT), scope.decides("DFXswiss/other")) == (False, False, True)
    now[0] += INSTALLED_RETRY_SECONDS  # asked again as soon as after a failed read
    scope.refresh_installed()
    assert (scope.reaches(GIFT), scope.decides(GIFT)) == (True, True)


def test_the_check_ends_with_a_refusal_of_the_own_binding_also_when_nothing_is_left_to_ask(
    world: World, key: rsa.RSAPrivateKey, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Another check takes the installation off the list and the own binding is refused right after this one read it."""
    bindings = Bindings()
    made = _provider(world, key, bindings)
    made.verify()
    named = made._name_further

    def refused_after(listed: Any) -> Any:
        found = named(listed)
        world.named = ()
        named(listed)
        bindings.bound.pop((TENANT, APP_ID))
        with pytest.raises(DfxAppError, match="org_not_bound"):
            made.verify()
        return found

    monkeypatch.setattr(made, "_name_further", refused_after)
    with pytest.raises(DfxAppError, match="org_not_bound"):
        made.verify_further()
    assert world.gifts.calls == []


def test_a_refusal_of_the_own_binding_during_the_check_gives_no_answer(world: World, key: rsa.RSAPrivateKey) -> None:
    bindings = Bindings()
    made = _provider(world, key, bindings)
    made.verify()
    kept = bindings.bound.pop((TENANT, APP_ID))
    answer = world.gifts.handler

    def refused_meanwhile(request: httpx.Request) -> httpx.Response:
        with pytest.raises(DfxAppError, match="org_not_bound"):
            made.verify()
        return answer(request)

    world.gifts.handler = refused_meanwhile  # type: ignore[method-assign]
    with pytest.raises(DfxAppError, match="org_not_bound"):
        made.verify_further()
    bindings.bound[(TENANT, APP_ID)] = kept
    made.verify()
    bindings.bound.pop((TENANT, APP_ID))
    assert made.installed_repositories() is None
    assert made.further_pending()
    del world.gifts.handler
    bindings.bound[(TENANT, APP_ID)] = kept
    made.verify()
    installed = made.installed_repositories()
    assert installed is not None
    assert GIFT in installed
    assert not made.further_pending()


def test_a_refusal_of_the_organizations_binding_ends_them_all_and_they_come_back_with_it(
    world: World, key: rsa.RSAPrivateKey
) -> None:
    bindings = Bindings()
    made = _verified(world, key, bindings)
    kept = bindings.bound.pop((TENANT, APP_ID))
    with pytest.raises(DfxAppError, match="org_not_bound"):
        made.verify()
    assert _code(made) == "org_not_bound"
    assert made.kept_keys() == frozenset()
    bindings.bound[(TENANT, APP_ID)] = kept
    made.verify()
    installed = made.installed_repositories()
    assert installed is not None
    assert GIFT in installed


# --- its rate limit is its own ----------------------------------------------------------------------------------------


def test_a_rate_limit_of_the_further_account_holds_it_alone(
    world: World, key: rsa.RSAPrivateKey, monkeypatch: pytest.MonkeyPatch
) -> None:
    meter = hub_meter.Meter()
    monkeypatch.setattr(hub_meter, "METER", meter)
    made = _verified(world, key)
    reader = _reader(world, made)
    world.gifts.answers[("GET", f"/repos/{GIFT}/pulls")] = (403, {"message": "limit"}, {"retry-after": "120"})
    first = _refused(reader, GIFT)
    # never `rate_limited` or `throttled`, which end the reader's pass over every repository
    assert (first.code, first.message) == ("unavailable", "dfx_app rate_limited")
    sent = len(world.gifts.calls)
    assert _refused(reader, GIFT).message == "dfx_app throttled"
    assert len(world.gifts.calls) == sent  # held before any request
    assert made.guard.paused_until(world.own.clock[0]) is None
    _own_works(world, made)
    held = {item.identity: dict(item.held) for item in meter.drain() if item.held}
    assert set(held) == {hub_meter.identity_of(7373)}
    world.own.clock[0] += 121
    world.gifts.answers.clear()
    assert _rest(reader, GIFT).data == {}


def test_the_guard_of_a_repository_and_the_meter_of_a_token_are_those_of_its_installation(
    world: World, key: rsa.RSAPrivateKey
) -> None:
    made = _verified(world, key)
    reader, tokens = _reader(world, made), HubTokens(lambda: made)
    assert reader.guard_on("Gift-Org/shop") is made.guard_of(7373) is not made.guard
    # the provider's own account, and one no installation is on
    for repo in ("DFXswiss/agent", "nobody/site"):
        assert reader.guard_on(repo) is made.guard
    named, merge = {}, made.identity.operations["merge"].permissions
    for repo in ("Gift-Org/shop", "DFXswiss/agent"):
        token, named[repo] = tokens.metered_token(repo, merge, org=TENANT)
        assert token == tokens.token(repo, merge, org=TENANT)  # the kept one
    assert named == {"Gift-Org/shop": hub_meter.identity_of(7373), "DFXswiss/agent": made.meter_identity}


def test_the_guard_is_answered_while_github_is_asked(world: World, key: rsa.RSAPrivateKey) -> None:
    """The pull reader asks for the guard inside its transaction: it never waits for the provider's lock, which another
    thread holds during its requests to GitHub (`verify`)."""
    made = _verified(world, key)
    reader = _reader(world, made)
    asked, answered = threading.Event(), threading.Event()
    handler = world.own.handler

    def slow(request: httpx.Request) -> httpx.Response:
        asked.set()
        assert answered.wait(30)
        return handler(request)

    world.own.handler = slow  # type: ignore[method-assign]
    with ThreadPoolExecutor(max_workers=2) as threads:
        verifying = threads.submit(made.verify)
        try:
            assert asked.wait(30)
            repos = (GIFT, "DFXswiss/agent")
            guards = threads.submit(lambda: [reader.guard_on(repo) for repo in repos]).result(timeout=10)
            assert not verifying.done()
        finally:
            answered.set()
        verifying.result(timeout=30)
    assert guards[0] is made.guard_of(7373) is not made.guard
    assert guards[1] is made.guard


def test_a_graphql_limit_and_reading_of_the_further_account_go_to_its_own_guard(
    world: World, key: rsa.RSAPrivateKey
) -> None:
    made = _verified(world, key)
    reader = _reader(world, made)
    rate = {"remaining": 321, "resetAt": "2027-01-15T09:00:00Z"}
    world.gifts.answers[("POST", "/graphql")] = (200, {"data": {"rateLimit": rate, "repository": {"id": "R"}}}, {})
    asyncio.run(reader.graphql(QUERY, {"owner": "gift-org", "name": "shop"}))
    now = world.own.clock[0]
    assert made.guard_of(7373).reading("graphql", now).remaining == 321
    assert made.guard.reading("graphql", now).remaining is None
    world.gifts.answers[("POST", "/graphql")] = (200, {"errors": [{"type": "RATE_LIMITED", "message": "limit"}]}, {})
    with pytest.raises(GitHubAppError) as raised:
        asyncio.run(reader.graphql(QUERY, {"owner": "gift-org", "name": "shop"}))
    assert (raised.value.code, raised.value.message) == ("unavailable", "dfx_app rate_limited")
    assert made.guard.paused_until(world.own.clock[0]) is None
    _own_works(world, made)


def test_a_rate_limit_of_the_own_account_does_not_hold_the_further_one(world: World, key: rsa.RSAPrivateKey) -> None:
    made = _verified(world, key)
    reader = _reader(world, made)
    world.own.answers[("GET", "/repos/DFXswiss/agent/pulls")] = (403, {"message": "limit"}, {"retry-after": "120"})
    assert _refused(reader, "DFXswiss/agent").code == "rate_limited"
    assert _refused(reader, "DFXswiss/agent").code == "throttled"
    assert _rest(reader, GIFT).data == {}


# --- the job ----------------------------------------------------------------------------------------------------------


def test_the_job_verifies_them_after_the_own_installation_and_names_each_result(
    world: World, key: rsa.RSAPrivateKey, caplog: pytest.LogCaptureFixture
) -> None:
    world.named = (GIFTS, THIRD)
    world.third.installation_status = 404
    shared.configure(_provider(world, key))
    context: Any = SimpleNamespace(config=SimpleNamespace(), pool=None, clock=lambda: datetime.now(UTC))
    try:
        with caplog.at_level(logging.INFO, logger="agent_hub.dfx_app"):
            assert verify_jobs.verify(context) == 1
            world.named = (Binding(ambiguous=True),)
            assert verify_jobs.verify(context) == 1  # the own installation's result does not change
    finally:
        shared.configure(None)
    lines = [record.getMessage() for record in caplog.records if ".further" in record.getMessage()]
    assert lines == [
        "dfx_app.further ok installation_id=7373 account_id=3003 repositories=2",
        "dfx_app.further refused installation_id=8484 code=further_installation_missing",
        "dfx_app.further refused code=further_ambiguous",
    ]


def test_a_renewal_takes_a_new_grant_at_once_and_says_whether_github_answered(
    world: World, key: rsa.RSAPrivateKey
) -> None:
    """Review 2 of #5300: GitHub told of a change of an installation. The verification in force is still young, and the
    rights of both installations are read again all the same; a failure of GitHub is no answer, a refusal is one, and a
    further installation that fails is left to its own next check."""
    world.own.installation["permissions"]["contents"] = "read"
    world.gifts.installation["permissions"]["contents"] = "read"
    made = _verified(world, key)
    scope = Scope(TENANT, reach=made.reach_answer, renew=made.renew, clock=lambda: 0.0)

    def writes() -> list[bool | None]:
        return [scope.facts()[name].writes for name in ("dfxswiss/agent", GIFT.lower())]

    assert scope.refresh_installed()
    assert writes() == [False, False]
    world.own.installation["permissions"]["contents"] = "write"
    world.gifts.installation["permissions"]["contents"] = "write"
    world.own.installation_status = 500
    assert not scope.refresh_installed(anew=True)
    assert scope.facts()["dfxswiss/agent"].writes is False
    world.own.installation_status = 200
    assert scope.refresh_installed(anew=True)
    assert writes() == [True, True]
    assert scope.answered().facts_on == scope.answered_on
    world.failing.append("gifts")
    assert made.renew()
    assert made.ended() is None
    world.own.installation_status = 404
    assert made.renew()
    assert made.ended() == "dfxswiss"
    world.own.installation_status = 200
    assert made.renew()
    assert made.ended() is None
    world.own.installation["suspended_at"] = "2027-01-02T00:00:00Z"
    assert made.renew()
    assert made.ended() == "dfxswiss"
    world.own.installation_status = 500
    assert not made.renew()  # the refusal from before is no answer of now
    assert made.ended() is None
    world.own.installation_status = 200
    fresh = _provider(world, key)
    assert fresh.renew()
    assert fresh.ended() == ""  # no verification named the account
