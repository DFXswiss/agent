"""U-RUN-quota (SUB-NEED, 2026-12-01: a subscription is never "not readable"): the measuring device names what a
subscription needs before it can be measured again - the cause and what stops the platform -, sends it with every
reading to a hub that announces `subscriptions.api >= 4`, logs a subscription with a mailbox in again by itself before
its token ends or once it is refused (in the background, one login per record), hands a check for humans to the owner
and never tries that record again by itself, and keeps since when each record cannot be measured for the monitoring."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from typing import Any, LiteralString

import httpx
import pytest

from agent_runner.credentials import cache
from agent_runner.credentials import subscriptions as records
from agent_runner.credentials.cache import CredentialUnavailable
from agent_runner.credentials.subscriptions import Subscription
from agent_runner.login import unattended
from agent_runner.quota import need, refusals
from agent_runner.quota.further import FurtherPoller
from agent_runner.quota.need import Facts, Need, Watch
from agent_runner.quota.own_logins import CHECKS, MANUAL, RETRY_S, OwnLogins
from agent_runner.quota.renewal import EARLY_RETRY_S
from agent_runner.quota.subscription import POLL_S, SubscriptionPoller
from agent_runner.sessions.records import time_text

from ..credentials.kit import make_record
from ..credentials.subscription_kit import SubscriptionHub
from ..model.kit import ALICE, TOKEN, Env, model_env, store_record
from .double import USAGE_PATH, UsageDouble
from .test_further import NOW, quota_items

DESIRED = {"quota_poll_owners": [ALICE], "subscriptions": {"api": need.API}}
MAILBOX = {
    "imap_host": "imap.example.test",
    "imap_port": 993,
    "imap_user": "team@example.test",
    "imap_password": "mailbox-password",
    "email": "team@example.test",
}
Body = Callable[[Env, SubscriptionHub, UsageDouble], Awaitable[None]]


def run(dsn: str, body: Body) -> None:
    async def main() -> None:
        async with model_env(dsn) as env:
            hub = SubscriptionHub(env.hub).install()
            with UsageDouble(TOKEN) as double:
                await body(env, hub, double)

    asyncio.run(main())


def login_token(expires: float, **extra: Any) -> dict[str, Any]:
    """A `login_token` of the owner's agent tool: no refresh token, the platform cannot renew it with one."""
    return {"token": TOKEN, "expires_at": time_text(expires), "email": None, "kind": "login_token", **extra}


class Logins:
    """The platform's own login (`FurtherPoller.login`): records what it was asked and answers `outcomes` in turn."""

    def __init__(self, *outcomes: str) -> None:
        self.outcomes = list(outcomes)
        self.asked: list[str] = []
        self.gate = asyncio.Event()
        self.gate.set()

    async def __call__(self, context: Any, item: Subscription) -> str:
        self.asked.append(item.id)
        await self.gate.wait()
        outcome = self.outcomes.pop(0)
        if outcome == "boom":
            raise RuntimeError("login broke")
        return outcome

    async def begun(self) -> None:
        """A login that is under way was asked for: it is counted in the store before it starts."""
        async with asyncio.timeout(10):
            while not self.asked:
                await asyncio.sleep(0.01)


def poller(env: Env, double: UsageDouble, logins: Logins) -> FurtherPoller:
    polls = FurtherPoller(context=env.context, url=double.url + USAGE_PATH)
    polls.login = logins
    return polls


async def settled(polls: OwnLogins) -> None:
    for _version, task in list(polls.logins.values()):
        await asyncio.wait([task])


def usage_reads(double: UsageDouble) -> int:
    """The reads of the usage endpoint (the profile read of a new version is not one)."""
    return len([path for path, _headers in double.requests if path == USAGE_PATH])


def needs(items: list[dict[str, Any]]) -> list[tuple[str, Any]]:
    return [("windows" if "windows" in item else "unavailable", item.get("need")) for item in items]


# --- the judgement --------------------------------------------------------------------------------------------------


def test_the_cause_follows_the_token_and_what_the_endpoint_said() -> None:
    end = NOW + 3600
    plain = need.facts({"token": "t", "kind": "setup_token", "email": None})
    assert plain == Facts(token=True, expires=None, renewable=False, relogin=False, mailbox=False)
    assert need.cause(plain, NOW, refused=False) is None
    assert need.cause(plain, NOW, refused=True) == "token_refused"
    short = need.facts(login_token(end, mailbox=MAILBOX))
    assert (short.expires, short.mailbox) == (end, True)
    assert need.cause(short, end - need.EXPIRING_S - 1, refused=False) is None
    assert need.cause(short, end - need.EXPIRING_S, refused=False) == "token_expiring"
    assert need.cause(short, end, refused=False) == "token_expired"
    assert need.cause(short, end, refused=True) == "token_expired"
    assert need.cause(short, NOW, refused=True) == "token_refused"
    full = need.facts({**login_token(end), "kind": "oauth_login", "refresh_token": "r"})
    assert full.renewable
    assert need.cause(full, end + 1, refused=False) is None  # renewed with the refresh token before
    assert need.cause(full, NOW, refused=True) == "renewal_failed"
    refused = need.facts({"email": None, "kind": "oauth_login", "relogin": "renewal_refused", "mailbox": {"x": 1}})
    assert (refused.token, refused.relogin, refused.mailbox) == (False, True, False)
    assert need.cause(refused, NOW, refused=False) == "renewal_failed"
    out = need.facts({"email": None, "kind": "oauth_login"})
    assert need.cause(out, NOW, refused=False) is None  # logged out by its owner: the owner decides
    broken = need.facts({**login_token(end), "expires_at": "soon"})
    assert broken.expires is None
    # both tokens, but no readable end: nothing renews it, so a refusal is one of its token and of no renewal
    never = need.facts({**login_token(end), "kind": "oauth_login", "refresh_token": "r", "expires_at": "soon"})
    assert (never.renewable, need.cause(never, NOW, refused=True)) == (False, "token_refused")


def test_the_blocker_says_what_stops_the_platform() -> None:
    gone = need.facts(login_token(NOW - 1))
    assert need.judge(gone, NOW, refused=False, mailbox=False, failed=None) == Need("token_expired", "mailbox_missing")
    assert need.judge(gone, NOW, refused=False, mailbox=True, failed=None) == Need("token_expired", None)
    assert need.judge(gone, NOW, refused=False, mailbox=True, failed="human_check") == Need(
        "token_expired", "human_check"
    )
    assert need.judge_primary(gone, NOW, refused=False) == Need("token_expired", "manual")
    fine = need.facts(login_token(NOW + 86_400))
    assert need.judge(fine, NOW, refused=False, mailbox=False, failed=None) is None
    assert need.judge_primary(fine, NOW, refused=False) is None
    assert Need("token_refused", None).body() == {"cause": "token_refused", "blocker": None}
    assert need.api(DESIRED)
    for desired in (None, {}, {"subscriptions": {"api": 3}}, {"subscriptions": {"api": True}}, {"subscriptions": 4}):
        assert not need.api(desired)


def test_the_watch_keeps_since_when_a_record_cannot_be_measured() -> None:
    class Context:
        pass

    context = Context()
    assert need.unmeasurable(context) == []
    further, primary = need.watch_for(context, "further"), need.watch_for(context, "primary")
    assert need.watch_for(context, "further") is further
    check, manual = Need("token_expired", "human_check"), Need("token_refused", "manual")
    further.mark("b", check, NOW, measured=False)
    further.mark("b", check, NOW + 60, measured=False)  # since stays
    further.mark("c", None, NOW, measured=False)  # nothing needed: not watched
    primary.mark("a", manual, NOW + 30, measured=False)
    assert need.unmeasurable(context) == [("a", NOW + 30, manual), ("b", NOW, check)]
    further.mark("b", check, NOW + 90, measured=True)  # measured again
    assert need.unmeasurable(context) == [("a", NOW + 30, manual)]
    primary.keep(set())
    assert need.unmeasurable(context) == []
    assert Watch({}).since == {}


# --- the measuring device -------------------------------------------------------------------------------------------


def test_a_token_that_ends_soon_without_mailbox_asks_its_owner_before_it_ends(store_dsn: str) -> None:
    async def body(env: Env, hub: SubscriptionHub, double: UsageDouble) -> None:
        end = NOW + need.EXPIRING_S + 1000
        record = hub.add(login_token(end), owner=ALICE)
        logins = Logins()
        polls = poller(env, double, logins)
        await polls.tick(DESIRED, NOW)  # not due yet: measured, nothing needed
        await polls.tick(DESIRED, end - need.EXPIRING_S)  # within the window: the owner is asked, still measurable
        assert needs(await quota_items(env)) == [
            ("windows", None),
            ("windows", {"cause": "token_expiring", "blocker": "mailbox_missing"}),
        ]
        assert logins.asked == []  # no mailbox: the platform cannot sign in itself
        assert need.unmeasurable(env.context) == []  # still measured
        assert f"need id={record} cause=token_expiring blocker=mailbox_missing" in env.log()
        # an older hub hears nothing of it
        await polls.tick({**DESIRED, "subscriptions": {"api": 3}}, end - need.EXPIRING_S + 900)
        assert "need" not in (await quota_items(env))[-1]

    run(store_dsn, body)


def test_a_refused_token_with_a_mailbox_is_logged_in_again_and_a_check_for_humans_goes_to_the_owner(
    store_dsn: str,
) -> None:
    async def body(env: Env, hub: SubscriptionHub, double: UsageDouble) -> None:
        record = hub.add(login_token(NOW - 60, mailbox=MAILBOX), owner=ALICE)
        logins = Logins(unattended.HUMAN_CHECK)
        polls = poller(env, double, logins)
        polls.clock = lambda: 0.0  # a login takes no time
        double.queue(USAGE_PATH, 401, {"error": {"type": "authentication_error"}})
        await polls.tick(DESIRED, NOW)
        # the token has ended: the platform logs it in itself (nobody asked yet), the login starts at once
        assert needs(await quota_items(env)) == [("unavailable", {"cause": "token_expired", "blocker": None})]
        await settled(polls)
        assert logins.asked == [record]
        # the login stopped at a check for humans: measured again at once, the owner is asked
        double.queue(USAGE_PATH, 401, {})
        await polls.tick(DESIRED, NOW + 30)
        assert needs(await quota_items(env))[-1] == (
            "unavailable",
            {"cause": "token_expired", "blocker": "human_check"},
        )
        assert f"own_login_failed id={record} blocker=human_check" in env.log()
        assert [(entry[0], entry[1]) for entry in need.unmeasurable(env.context)] == [(record, NOW)]
        # the platform never tries it again by itself; the owner stays asked
        later = NOW + 30 * 86_400
        double.queue(USAGE_PATH, 401, {})
        await polls.tick(DESIRED, later)
        assert (logins.asked, polls.logins) == ([record], {})
        assert needs(await quota_items(env))[-1] == (
            "unavailable",
            {"cause": "token_expired", "blocker": "human_check"},
        )
        # the owner passed the check with an own login: a new version, measured, nothing needed any more
        hub.add(login_token(later + 86_400, mailbox=MAILBOX), owner=ALICE, version=2, record_id=record)
        polls.listed.clear()
        await polls.tick(DESIRED, later + 30)
        assert needs(await quota_items(env))[-1] == ("windows", None)
        assert need.unmeasurable(env.context) == []
        assert polls.blocker(hub_item(hub, record)) is None

    run(store_dsn, body)


@pytest.mark.parametrize("worked", [False, True], ids=["none_worked", "one_worked"])
def test_a_device_whose_logins_all_end_at_a_check_for_humans_stops_trying(store_dsn: str, worked: bool) -> None:
    """After `CHECKS` records that wait behind a check, every further one is held back and its owner asked at once.
    Nothing is stored of it, as it was not tried: once persons logged enough of the others in, it gets its own try. An
    own login that worked lifts the bound."""

    async def body(env: Env, hub: SubscriptionHub, double: UsageDouble) -> None:
        records = [hub.add(login_token(NOW - 60, mailbox=MAILBOX), owner=ALICE) for _one in range(CHECKS + 2)]
        first = unattended.RENEWED if worked else unattended.HUMAN_CHECK
        logins = Logins(first, *len(records) * [unattended.HUMAN_CHECK])
        polls = poller(env, double, logins)
        polls.clock = lambda: 0.0  # a login takes no time
        await polls.tick(DESIRED, NOW)
        await settled(polls)
        assert len(logins.asked) == (len(records) if worked else CHECKS)
        assert env.log().count("own_login_not_tried id=") == (0 if worked else 2)
        if worked:
            return
        await polls.tick(DESIRED, NOW + 30)
        said = {item["subscription_id"]: item["need"]["blocker"] for item in await quota_items(env)}
        held = sorted(set(records) - set(logins.asked))
        assert said == dict.fromkeys(logins.asked, unattended.HUMAN_CHECK) | dict.fromkeys(held, MANUAL)
        stored = await env.rows("SELECT id::text FROM runner.login_refusal WHERE failed_version IS NOT NULL")
        assert sorted(found for (found,) in stored) == sorted(logins.asked)
        records = [*logins.asked, *held]
        # a restart does not try them either and says the same from its first report on
        env.context.own_logins = None
        again = poller(env, double, Logins())
        await again.tick(DESIRED, NOW + 40)
        await settled(again)
        said = {item["subscription_id"]: item["need"]["blocker"] for item in (await quota_items(env))[-len(records) :]}
        assert said == dict.fromkeys(logins.asked, unattended.HUMAN_CHECK) | dict.fromkeys(held, MANUAL)
        # persons log in two of them and remove a third: two are left
        for record in records[:2]:
            hub.add(login_token(NOW + 7 * 86_400, mailbox=MAILBOX), owner=ALICE, version=2, record_id=record)
        del hub.served[records[2]]
        polls.listed.clear()
        await polls.tick(DESIRED, NOW + 60)
        assert sorted(polls.failed) == sorted(records[3:])
        another = hub.add(login_token(NOW - 60, mailbox=MAILBOX), owner=ALICE)
        polls.listed.clear()
        await polls.tick(DESIRED, NOW + 90)
        await settled(polls)
        assert logins.asked[CHECKS:] == [another]
        await polls.tick(DESIRED, NOW + POLL_S)  # looked at again: the bound holds them back no more
        await settled(polls)
        assert sorted(logins.asked[CHECKS + 1 :]) == held

    run(store_dsn, body)


def test_since_when_the_platform_gave_a_record_up_is_told_to_a_hub_that_takes_it(store_dsn: str) -> None:
    """A login that is still tried again and one that is given up have the same blocker; the time tells them apart."""
    takes = {**DESIRED, "subscriptions": {"api": need.API, "given_up": True}}

    async def body(env: Env, hub: SubscriptionHub, double: UsageDouble) -> None:
        refused = {"email": None, "kind": "oauth_login", "relogin": "renewal_refused", "mailbox": MAILBOX}
        hub.add(refused, owner=ALICE)
        polls = poller(env, double, Logins(*3 * [unattended.LOGIN_FAILED]))
        at, told = NOW, []
        for pause in (*RETRY_S, 0.0):
            polls.clock = lambda: 0.0  # a login takes no time
            await polls.tick(takes, at)
            await settled(polls)
            await polls.tick(takes, at + 30)
            told.append((await quota_items(env))[-1]["need"])
            last, at = at, at + pause
        plain = {"cause": "renewal_failed", "blocker": unattended.LOGIN_FAILED}
        since = {**plain, "given_up_at": time_text(last)}
        assert told == [plain, plain, since]
        # a restart tells the same, and an older hub is told nothing of it
        again = poller(env, double, Logins())
        await again.tick(takes, last + 60)
        assert (await quota_items(env))[-1]["need"] == since
        await again.tick(DESIRED, last + 90)
        assert (await quota_items(env))[-1]["need"] == plain

    run(store_dsn, body)


@pytest.mark.parametrize("ended", [None, 3600], ids=["older-release", "clock-set-back"])
def test_since_when_the_platform_gave_a_record_up_is_never_after_now(store_dsn: str, ended: int | None) -> None:
    """A row of an older release knows only when the next login was to follow, and a clock may have been set back."""
    takes = {**DESIRED, "subscriptions": {"api": need.API, "given_up": True}}

    async def body(env: Env, hub: SubscriptionHub, double: UsageDouble) -> None:
        refused = {"email": None, "kind": "oauth_login", "relogin": "renewal_refused", "mailbox": MAILBOX}
        record = hub.add(refused, owner=ALICE)
        async with env.pool.connection() as conn:
            await conn.execute(
                "INSERT INTO runner.login_refusal (id, failed_version, failed_blocker, retry_at, failed_at)"
                " VALUES (%s, 1, 'human_check', to_timestamp(%s), to_timestamp(%s))",
                (record, NOW + 86_400, None if ended is None else NOW + ended),
            )
        polls = poller(env, double, Logins())
        for at in (NOW, NOW + 30, NOW + POLL_S):
            await polls.tick(takes, at)
            assert (await quota_items(env))[-1]["need"] == {
                "cause": "renewal_failed",
                "blocker": unattended.HUMAN_CHECK,
                "given_up_at": time_text(NOW),
            }

    run(store_dsn, body)


def hub_item(hub: SubscriptionHub, record: str) -> Subscription:
    served = hub.served[record]
    return Subscription(record, served.owner_id, False, int(served.record["header"]["version"]), served.record)


def test_a_record_that_must_log_in_again_is_reported_and_renewed_by_the_platform(store_dsn: str) -> None:
    async def body(env: Env, hub: SubscriptionHub, double: UsageDouble) -> None:
        refused = {"email": None, "kind": "oauth_login", "relogin": "renewal_refused", "mailbox": MAILBOX}
        record = hub.add(refused, owner=ALICE)
        logins = Logins(unattended.LOGIN_FAILED)
        logins.gate.clear()
        polls = poller(env, double, logins)
        await polls.tick(DESIRED, NOW)
        assert needs(await quota_items(env)) == [("unavailable", {"cause": "renewal_failed", "blocker": None})]
        assert f"need_reported id={record} cause=renewal_failed blocker=None" in env.log()
        await polls.tick(DESIRED, NOW + 30)  # the login still runs: no second one, nothing new to report
        await logins.begun()
        assert (logins.asked, len(await quota_items(env))) == ([record], 1)
        logins.gate.set()
        await settled(polls)
        await polls.tick(DESIRED, NOW + 60)
        assert needs(await quota_items(env))[-1] == (
            "unavailable",
            {"cause": "renewal_failed", "blocker": "login_failed"},
        )
        assert double.requests == []  # a record without token is never sent to the usage endpoint
        # a record logged out by its owner needs nothing and is never logged in by the platform
        out = hub.add({"email": None, "kind": "oauth_login", "mailbox": MAILBOX}, owner=ALICE)
        polls.listed.clear()
        await polls.tick(DESIRED, NOW + 90)
        assert out not in logins.asked
        assert [item for item in await quota_items(env) if item["subscription_id"] == out] == []

    run(store_dsn, body)


def test_a_login_stored_after_a_reported_need_withdraws_it_at_the_next_tick(store_dsn: str) -> None:
    """Production 2026-12-07: the platform's own login failed (`login_failed`), the owner logged the record in by hand
    minutes later, and the need stayed until the next measuring round 900 s later."""

    async def body(env: Env, hub: SubscriptionHub, double: UsageDouble) -> None:
        refused = {"email": None, "kind": "oauth_login", "relogin": "renewal_refused", "mailbox": MAILBOX}
        record = hub.add(refused, owner=ALICE)
        polls = poller(env, double, Logins(unattended.LOGIN_FAILED))
        await polls.tick(DESIRED, NOW)
        await settled(polls)
        await polls.tick(DESIRED, NOW + 30)
        assert needs(await quota_items(env))[-1] == (
            "unavailable",
            {"cause": "renewal_failed", "blocker": "login_failed"},
        )
        assert polls.records[record].next_at == NOW + 30 + 900
        # the owner logs it in by hand: a new version with a token, long before the next round
        hub.add(login_token(NOW + 86_400, mailbox=MAILBOX), owner=ALICE, version=2, record_id=record)
        polls.listed.clear()
        await polls.tick(DESIRED, NOW + 60)
        assert needs(await quota_items(env))[-1] == ("windows", None)  # the hub drops the need
        assert usage_reads(double) == 1
        assert need.unmeasurable(env.context) == []
        # the same version waits for its round again
        await polls.tick(DESIRED, NOW + 90)
        assert usage_reads(double) == 1

    run(store_dsn, body)


def test_a_new_version_that_still_needs_a_login_keeps_its_need(store_dsn: str) -> None:
    async def body(env: Env, hub: SubscriptionHub, double: UsageDouble) -> None:
        refused = {"email": None, "kind": "oauth_login", "relogin": "renewal_refused"}
        record = hub.add(refused, owner=ALICE)
        polls = poller(env, double, Logins())
        await polls.tick(DESIRED, NOW)
        wanted = {"cause": "renewal_failed", "blocker": "mailbox_missing"}
        assert needs(await quota_items(env)) == [("unavailable", wanted)]
        # a new version still without a token (a re-seal, a note changed): measured at once, the need stays
        hub.add(refused, owner=ALICE, version=2, record_id=record)
        polls.listed.clear()
        await polls.tick(DESIRED, NOW + 30)
        assert needs(await quota_items(env)) == [("unavailable", wanted), ("unavailable", wanted)]
        assert polls.polled[record] == 2
        assert double.requests == []
        # a new version whose token the endpoint refuses: measured at once, still needs a login
        hub.add(login_token(NOW + 86_400), owner=ALICE, version=3, record_id=record)
        polls.listed.clear()
        double.queue(USAGE_PATH, 401, {})
        await polls.tick(DESIRED, NOW + 60)
        assert needs(await quota_items(env))[-1] == (
            "unavailable",
            {"cause": "token_refused", "blocker": "mailbox_missing"},
        )
        assert [(entry[0], entry[2].cause) for entry in need.unmeasurable(env.context)] == [(record, "token_refused")]
        # forgotten with the record
        await polls.tick({**DESIRED, "quota_poll_owners": []}, NOW + 90)
        assert polls.polled == {}

    run(store_dsn, body)


def test_a_new_version_waits_for_the_end_of_a_rate_limit(store_dsn: str) -> None:
    async def body(env: Env, hub: SubscriptionHub, double: UsageDouble) -> None:
        fine = login_token(NOW + 86_400)
        record = hub.add(fine, owner=ALICE)
        polls = poller(env, double, Logins())
        await polls.tick(DESIRED, NOW)
        assert usage_reads(double) == 1
        double.queue(USAGE_PATH, 429, {}, {"retry-after": "600"})
        await polls.tick(DESIRED, NOW + 900)  # rate limited: not again before NOW + 1500
        assert (usage_reads(double), polls.limited[record]) == (2, NOW + 1500)
        # a new version within the wait (a re-seal: the same token) is not measured before it ends
        hub.add(fine, owner=ALICE, version=2, record_id=record)
        polls.listed.clear()
        await polls.tick(DESIRED, NOW + 930)
        assert usage_reads(double) == 2
        await polls.tick(DESIRED, NOW + 1500)
        assert usage_reads(double) == 3
        assert polls.polled[record] == 2
        # forgotten with the record
        await polls.tick({**DESIRED, "quota_poll_owners": []}, NOW + 1530)
        assert polls.limited == {}

    run(store_dsn, body)


def test_a_new_version_that_does_not_open_yet_is_tried_again_at_the_next_tick(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def body(env: Env, hub: SubscriptionHub, double: UsageDouble) -> None:
        refused = {"email": None, "kind": "oauth_login", "relogin": "renewal_refused"}
        record = hub.add(refused, owner=ALICE)
        polls = poller(env, double, Logins())
        await polls.tick(DESIRED, NOW)
        assert needs(await quota_items(env)) == [
            ("unavailable", {"cause": "renewal_failed", "blocker": "mailbox_missing"})
        ]
        # a login stored by another client whose key this device does not hold yet: the new version does not open
        hub.add(login_token(NOW + 86_400), owner=ALICE, version=2, record_id=record)
        polls.listed.clear()
        real, broken = records.opened, [True]

        def opened(context: Any, item: Subscription) -> Any:
            if broken[0]:
                raise CredentialUnavailable("key_missing")
            return real(context, item)

        monkeypatch.setattr(records, "opened", opened)
        await polls.tick(DESIRED, NOW + 30)
        await polls.tick(DESIRED, NOW + 60)  # tried again, logged once
        assert (polls.polled[record], polls.unopened[record], usage_reads(double)) == (1, (2, False), 0)
        assert env.log().count(f"subscription_unusable id={record} reason=key_missing") == 1
        # the key arrived: measured at the next tick, the need is withdrawn
        broken[0] = False
        await polls.tick(DESIRED, NOW + 90)
        assert needs(await quota_items(env))[-1] == ("windows", None)
        assert (polls.polled[record], usage_reads(double)) == (2, 1)
        await polls.tick({**DESIRED, "quota_poll_owners": []}, NOW + 120)
        assert polls.unopened == {}

    run(store_dsn, body)


def test_an_own_login_that_ends_within_a_rate_limit_waits_for_its_end(store_dsn: str) -> None:
    async def body(env: Env, hub: SubscriptionHub, double: UsageDouble) -> None:
        record = hub.add(login_token(NOW + need.EXPIRING_S - 60, mailbox=MAILBOX), owner=ALICE)
        logins = Logins(unattended.RENEWED, unattended.RENEWED)
        logins.gate.clear()
        polls = poller(env, double, logins)
        double.queue(USAGE_PATH, 429, {}, {"retry-after": "600"})
        await polls.tick(DESIRED, NOW)  # ends soon: the own login starts; the reading is rate limited
        await logins.begun()
        assert (logins.asked, usage_reads(double), polls.limited[record]) == ([record], 1, NOW + 600)
        logins.gate.set()
        await settled(polls)
        await polls.tick(DESIRED, NOW + 30)  # the login ended within the wait: not measured before it ends
        assert polls.records[record].next_at == NOW + 600
        assert usage_reads(double) == 1
        await settled(polls)
        await polls.tick(DESIRED, NOW + 600)
        assert usage_reads(double) == 2

    run(store_dsn, body)


PASSING = {"status": (503, {}), "invalid": (200, b"not json"), "no_windows": (200, {})}
"""A passing failure of a reading -> the scripted answer of the usage endpoint (a transport error has none)."""


@pytest.mark.parametrize("failure", ["transport", *PASSING])
def test_a_login_whose_early_reading_fails_for_a_passing_reason_withdraws_its_need_soon(
    store_dsn: str, failure: str
) -> None:
    """Review 2 of #757: the one early reading after a login failed (a transport error, a 5xx, an invalid document or
    one without windows) and the need stayed for the full round of 900 s again."""

    async def body(env: Env, hub: SubscriptionHub, double: UsageDouble) -> None:
        refused = {"email": None, "kind": "oauth_login", "relogin": "renewal_refused", "mailbox": MAILBOX}
        record = hub.add(refused, owner=ALICE)
        polls = poller(env, double, Logins(unattended.LOGIN_FAILED))
        await polls.tick(DESIRED, NOW)
        await settled(polls)
        await polls.tick(DESIRED, NOW + 30)
        login_failed = ("unavailable", {"cause": "renewal_failed", "blocker": "login_failed"})
        assert needs(await quota_items(env))[-1] == login_failed
        # the owner logs it in by hand; the early reading of the new version fails for a passing reason
        hub.add(login_token(NOW + 86_400, mailbox=MAILBOX), owner=ALICE, version=2, record_id=record)
        polls.listed.clear()
        url = polls.url
        if failure == "transport":
            polls.url = "http://127.0.0.1:9" + USAGE_PATH
        else:
            double.queue(USAGE_PATH, *PASSING[failure])
        await polls.tick(DESIRED, NOW + 60)
        assert len(await quota_items(env)) == 2  # nothing reported, above all no need again
        # tried again at the next tick, long before the round: the reading withdraws the need
        polls.url = url
        await polls.tick(DESIRED, NOW + 90)
        assert needs(await quota_items(env))[-1] == ("windows", None)
        assert f"early_read_again id={record} after=30" in env.log()
        assert record not in polls.early
        assert need.unmeasurable(env.context) == []
        reads = usage_reads(double)
        assert reads == (1 if failure == "transport" else 2)
        await polls.tick(DESIRED, NOW + 120)  # settled: the version waits for its round again
        assert usage_reads(double) == reads

    run(store_dsn, body)


def test_the_early_reading_of_a_new_version_is_tried_again_with_backoff_and_then_waits_for_its_round(
    store_dsn: str,
) -> None:
    async def body(env: Env, hub: SubscriptionHub, double: UsageDouble) -> None:
        record = hub.add(login_token(NOW + 86_400), owner=ALICE)
        polls = poller(env, double, Logins())
        await polls.tick(DESIRED, NOW)
        assert usage_reads(double) == 1
        hub.add(login_token(NOW + 2 * 86_400), owner=ALICE, version=2, record_id=record)
        polls.listed.clear()
        for _try in range(len(EARLY_RETRY_S) + 1):
            double.queue(USAGE_PATH, 502, {})
        at = NOW + 30
        for delay in EARLY_RETRY_S:
            await polls.tick(DESIRED, at)  # fails: tried again after `delay`
            assert polls.records[record].next_at == at + delay
            await polls.tick(DESIRED, at + delay - 1)  # not before
            at += delay
        assert (usage_reads(double), at) == (1 + len(EARLY_RETRY_S), NOW + 30 + sum(EARLY_RETRY_S))
        await polls.tick(DESIRED, at)  # the last try fails as well: the round
        assert polls.records[record].next_at == at + POLL_S
        assert record not in polls.early
        assert f"early_read_failed id={record} tries={len(EARLY_RETRY_S) + 1}" in env.log()
        await polls.tick(DESIRED, at + POLL_S - 1)
        assert usage_reads(double) == 2 + len(EARLY_RETRY_S)
        await polls.tick(DESIRED, at + POLL_S)
        assert needs(await quota_items(env)) == [("windows", None), ("windows", None)]

    run(store_dsn, body)


def test_a_settled_answer_ends_the_early_tries_and_a_real_need_stays(store_dsn: str) -> None:
    async def body(env: Env, hub: SubscriptionHub, double: UsageDouble) -> None:
        record = hub.add(login_token(NOW + 86_400), owner=ALICE)
        polls = poller(env, double, Logins())
        await polls.tick(DESIRED, NOW)
        # a new version: the early reading fails, the next try is rate limited - its wait decides
        hub.add(login_token(NOW + 86_400), owner=ALICE, version=2, record_id=record)
        polls.listed.clear()
        double.queue(USAGE_PATH, 500, {})
        double.queue(USAGE_PATH, 429, {}, {"retry-after": "600"})
        await polls.tick(DESIRED, NOW + 30)
        await polls.tick(DESIRED, NOW + 60)
        assert (record not in polls.early, polls.records[record].next_at) == (True, NOW + 660)
        await polls.tick(DESIRED, NOW + 659)
        assert usage_reads(double) == 3
        # another new version: the early reading fails, the next try is refused - the record still needs a login
        hub.add(login_token(NOW + 86_400), owner=ALICE, version=3, record_id=record)
        polls.listed.clear()
        double.queue(USAGE_PATH, 500, {})
        double.queue(USAGE_PATH, 401, {})
        await polls.tick(DESIRED, NOW + 660)
        await polls.tick(DESIRED, NOW + 690)
        assert record not in polls.early
        assert needs(await quota_items(env))[-1] == (
            "unavailable",
            {"cause": "token_refused", "blocker": "mailbox_missing"},
        )
        assert usage_reads(double) == 5

    run(store_dsn, body)


def test_a_broken_or_cancelled_login_counts_as_failed_and_stops_with_the_daemon(store_dsn: str) -> None:
    async def body(env: Env, hub: SubscriptionHub, double: UsageDouble) -> None:
        record = hub.add(login_token(NOW - 1, mailbox=MAILBOX), owner=ALICE)
        logins = Logins("boom", unattended.RENEWED)
        polls = poller(env, double, logins)
        double.queue(USAGE_PATH, 401, {})
        await polls.tick(DESIRED, NOW)
        await settled(polls)
        double.queue(USAGE_PATH, 401, {})
        await polls.tick(DESIRED, NOW + 30)
        assert polls.failed[record][1] == unattended.LOGIN_FAILED
        # the next try is cancelled: the owner leaves the list, then the daemon stops
        logins.gate.clear()
        await polls.tick(DESIRED, NOW + 30 + RETRY_S[0])
        [(_version, task)] = polls.logins.values()
        async with asyncio.timeout(10):
            while len(logins.asked) < 2:
                await asyncio.sleep(0.01)
        await polls.tick({**DESIRED, "quota_poll_owners": []}, NOW + 40 + RETRY_S[0])
        await asyncio.wait([task])
        assert task.cancelled()
        assert polls.logins == {}
        # back on the list with a second record: nobody knows how the cancelled one went, so the second alone logs in
        second = hub.add(login_token(NOW - 1, mailbox=MAILBOX), owner=ALICE)
        polls.listed.clear()
        await polls.tick(DESIRED, NOW + 100_000)
        assert list(polls.logins) == [second]
        await polls.stop()
        assert all(task.cancelled() for _version, task in polls.logins.values())

    run(store_dsn, body)


def test_a_cancelled_login_that_was_harvested_is_a_failure(store_dsn: str) -> None:
    async def body(env: Env, hub: SubscriptionHub, double: UsageDouble) -> None:
        record = hub.add(login_token(NOW - 1, mailbox=MAILBOX), owner=ALICE)
        logins = Logins(unattended.RENEWED)
        logins.gate.clear()
        polls = poller(env, double, logins)
        double.queue(USAGE_PATH, 401, {})
        await polls.tick(DESIRED, NOW)
        [(_version, task)] = polls.logins.values()
        task.cancel()
        await asyncio.wait([task])
        double.queue(USAGE_PATH, 401, {})
        await polls.tick(DESIRED, NOW + 30)
        assert polls.failed[record][1] == unattended.LOGIN_FAILED

    run(store_dsn, body)


def test_the_primary_record_needs_its_owner_and_is_watched(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """Towards a hub that takes no login of the platform for it (`subscription.accepts_renewal`)."""

    async def body(env: Env, hub: SubscriptionHub, double: UsageDouble) -> None:
        end = NOW + need.EXPIRING_S - 60
        store_record(env, "claude_subscription", login_token(end))
        await cache.fetch(env.context, ALICE, "claude_subscription")
        primary = SubscriptionPoller(context=env.context, url=double.url + USAGE_PATH)
        await primary.tick(DESIRED, NOW - 1000)  # far from its end: nothing needed
        await primary.tick(DESIRED, NOW)  # ends within the window: its owner is asked, still measured
        double.queue(USAGE_PATH, 401, {})
        await primary.tick(DESIRED, NOW + 900)
        items = [item for item in await quota_items(env) if "subscription_id" not in item]
        assert needs(items) == [
            ("windows", None),
            ("windows", {"cause": "token_expiring", "blocker": "manual"}),
            ("unavailable", {"cause": "token_refused", "blocker": "manual"}),
        ]
        [(record, since, wanted)] = need.unmeasurable(env.context)
        assert (since, wanted) == (NOW + 900, Need("token_refused", "manual"))
        assert record == primary.facts[ALICE][1]
        assert f"need owner={ALICE} cause=token_refused blocker=manual" in env.log()
        # the owner leaves the list: forgotten, also by the watch
        await primary.tick({**DESIRED, "quota_poll_owners": []}, NOW + 1000)
        assert (primary.facts, need.unmeasurable(env.context)) == ({}, [])
        # an older hub hears nothing of it; a record that does not open names nothing
        await primary.tick({"quota_poll_owners": [ALICE]}, NOW + 2000)
        assert "need" not in (await quota_items(env))[-1]
        assert await primary.facts_of(ALICE, 99) is not None

        async def unopenable(*_args: Any) -> dict[str, Any]:
            raise CredentialUnavailable("invalid")

        monkeypatch.setattr(cache, "open_record", unopenable)
        primary.facts.clear()
        primary.desired = DESIRED
        assert await primary.with_need(ALICE, 2, {"x": 1}, NOW, refused=True, read=False) == {"x": 1}
        async with env.pool.connection() as conn:
            await conn.execute("DELETE FROM runner.credential_cache WHERE owner_id = %s", (ALICE,))
        assert await primary.facts_of(ALICE, 1) is None

    run(store_dsn, body)


FULL = {**login_token(NOW + 86_400), "kind": "oauth_login"}
SHAPES: dict[str, tuple[dict[str, Any], str]] = {
    "setup_token": ({"token": TOKEN, "email": None, "kind": "setup_token"}, "token_refused"),
    "login_token": (login_token(NOW + 86_400), "token_refused"),
    "ended": (login_token(NOW - 60), "token_expired"),
    "full_login_without_refresh_token": (FULL, "token_refused"),
}
"""A record -> its fields and the cause of a refusal; one with a refresh token is in `test_renewal.py`."""


@pytest.mark.parametrize("status", [401, 403])
@pytest.mark.parametrize("mailbox", [False, True], ids=["no_mailbox", "mailbox"])
@pytest.mark.parametrize("shape", list(SHAPES))
def test_every_refused_reading_of_a_further_record_is_told_in_every_round(
    store_dsn: str, shape: str, mailbox: bool, status: int
) -> None:
    """A `401` carries its need; a `403` names one, and starts a login of the platform, only when the token has ended
    by its own time."""

    async def body(env: Env, hub: SubscriptionHub, double: UsageDouble) -> None:
        fields, cause = SHAPES[shape]
        record = hub.add({**fields, **({"mailbox": MAILBOX} if mailbox else {})}, owner=ALICE)
        logins = Logins()
        logins.gate.clear()  # the platform's own login runs on
        polls = poller(env, double, logins)
        for turn in range(3):
            double.queue(USAGE_PATH, status, {})
            await polls.tick(DESIRED, NOW + turn * POLL_S)
        proved = status == 401 or shape == "ended"
        wanted = {"cause": cause, "blocker": None if mailbox else "mailbox_missing"} if proved else None
        assert needs(await quota_items(env)) == 3 * [("unavailable", wanted)]
        if mailbox and proved:
            await logins.begun()
        assert (usage_reads(double), logins.asked) == (3, [record] if mailbox and proved else [])
        assert [entry[:2] for entry in need.unmeasurable(env.context)] == [(record, NOW)]
        await polls.stop()

    run(store_dsn, body)


@pytest.mark.parametrize("status", [401, 403])
@pytest.mark.parametrize("shape", [*SHAPES, "full_login"])
def test_every_refused_reading_of_a_primary_record_is_told_in_every_round(
    store_dsn: str, shape: str, status: int
) -> None:
    async def body(env: Env, _hub: SubscriptionHub, double: UsageDouble) -> None:
        renewable = ({**FULL, "refresh_token": "refresh-token"}, "renewal_failed")
        fields, cause = renewable if shape == "full_login" else SHAPES[shape]
        store_record(env, "claude_subscription", fields)
        await cache.fetch(env.context, ALICE, "claude_subscription")
        primary = SubscriptionPoller(context=env.context, url=double.url + USAGE_PATH)
        for turn in range(3):
            double.queue(USAGE_PATH, status, {})
            await primary.tick(DESIRED, NOW + turn * POLL_S)
        wanted = {"cause": cause, "blocker": "manual"} if status == 401 or shape == "ended" else None
        assert needs(await quota_items(env)) == 3 * [("unavailable", wanted)]
        assert usage_reads(double) == 3
        assert [entry[1] for entry in need.unmeasurable(env.context)] == [NOW]

    run(store_dsn, body)


TAKES = {**DESIRED, "subscriptions": {"api": need.API, "primary_renewal": True}}
"""The state of a hub that takes the platform's own login for the first program's primary record as well."""


async def own_primary(env: Env, double: UsageDouble, logins: Logins, fields: dict[str, Any]) -> SubscriptionPoller:
    """The poller of the owner's primary record with `fields`; the platform's own login of it is `logins`."""
    store_record(env, "claude_subscription", fields)
    await cache.fetch(env.context, ALICE, "claude_subscription")
    polls = SubscriptionPoller(context=env.context, url=double.url + USAGE_PATH)
    polls.login = logins
    return polls


@pytest.mark.parametrize("status", [401, 403])
@pytest.mark.parametrize("mailbox", [False, True], ids=["no_mailbox", "mailbox"])
@pytest.mark.parametrize("shape", list(SHAPES))
def test_the_platform_logs_the_primary_record_in_as_a_further_one(
    store_dsn: str, shape: str, mailbox: bool, status: int
) -> None:
    """The needs, the own login and the monitoring of
    `test_every_refused_reading_of_a_further_record_is_told_in_every_round`."""

    async def body(env: Env, _hub: SubscriptionHub, double: UsageDouble) -> None:
        fields, cause = SHAPES[shape]
        logins = Logins()
        logins.gate.clear()  # the platform's own login runs on
        polls = await own_primary(env, double, logins, {**fields, **({"mailbox": MAILBOX} if mailbox else {})})
        record = env.hub.records[(ALICE, "claude_subscription")]["header"]["id"]
        for turn in range(3):
            double.queue(USAGE_PATH, status, {})
            await polls.tick(TAKES, NOW + turn * POLL_S)
        proved = status == 401 or shape == "ended"
        wanted = {"cause": cause, "blocker": None if mailbox else "mailbox_missing"} if proved else None
        assert needs(await quota_items(env)) == 3 * [("unavailable", wanted)]
        if mailbox and proved:
            await logins.begun()
        assert (usage_reads(double), logins.asked) == (3, [record] if mailbox and proved else [])
        assert [entry[:2] for entry in need.unmeasurable(env.context)] == [(record, NOW)]
        await polls.stop()

    run(store_dsn, body)


def test_an_own_login_of_the_primary_record_that_works_is_read_at_once_and_a_refused_one_waits(store_dsn: str) -> None:
    async def body(env: Env, _hub: SubscriptionHub, double: UsageDouble) -> None:
        fields = login_token(NOW - 60, mailbox=MAILBOX)
        logins = Logins(unattended.RENEWED, unattended.RENEWED)
        polls = await own_primary(env, double, logins, fields)
        record = env.hub.records[(ALICE, "claude_subscription")]["header"]["id"]
        double.queue(USAGE_PATH, 401, {})
        await polls.tick(TAKES, NOW)
        await settled(polls)
        double.queue(USAGE_PATH, 401, {})
        await polls.tick(TAKES, NOW + 30)  # the endpoint refuses the login it stored: that is its failure
        assert needs(await quota_items(env))[-1] == (
            "unavailable",
            {"cause": "token_expired", "blocker": "login_failed"},
        )
        assert f"own_login_refused id={record}" in env.log()
        await polls.tick(TAKES, NOW + 60)
        assert (logins.asked, polls.logins, usage_reads(double)) == ([record], {}, 2)
        await polls.tick(TAKES, NOW + 30 + RETRY_S[0])  # its time came; the token works by now
        await settled(polls)
        assert logins.asked == [record, record]
        await polls.tick(TAKES, NOW + 60 + RETRY_S[0])
        assert (polls.failed, polls.relogged) == ({}, {})
        assert need.unmeasurable(env.context) == []

    run(store_dsn, body)


def test_an_own_login_ends_with_the_primary_record_it_is_for(store_dsn: str) -> None:
    async def body(env: Env, _hub: SubscriptionHub, double: UsageDouble) -> None:
        logins = Logins()
        logins.gate.clear()
        polls = await own_primary(env, double, logins, login_token(NOW - 60, mailbox=MAILBOX))
        await polls.tick(TAKES, NOW)
        [(_version, task)] = polls.logins.values()
        await polls.tick({**TAKES, "quota_poll_owners": []}, NOW + 30)  # another device measures the owner now
        await asyncio.wait([task])
        assert task.cancelled()
        assert (polls.logins, polls.mailboxes, polls.restored, polls.failed) == ({}, {}, {}, {})

    run(store_dsn, body)


def test_a_primary_record_replaced_within_a_round_is_neither_judged_nor_logged_in(store_dsn: str) -> None:
    """What is known is of version 99, the cache holds another one."""

    async def body(env: Env, _hub: SubscriptionHub, double: UsageDouble) -> None:
        logins = Logins()
        polls = await own_primary(env, double, logins, login_token(NOW + 86_400, mailbox=MAILBOX))
        await polls.tick(TAKES, NOW)
        former = (99, "former", need.facts(login_token(NOW - 60, mailbox=MAILBOX)))
        assert await polls.need_of(ALICE, former, NOW, refused=False) is None
        await polls.attend(ALICE, polls.owners[ALICE], 99, NOW)
        assert (logins.asked, polls.logins) == ([], {})
        polls.facts[ALICE] = (99, "former", need.facts(login_token(NOW + 86_400)))
        assert await polls.with_need(ALICE, 99, {"x": 1}, NOW, refused=False, read=False) == {"x": 1}
        assert need.unmeasurable(env.context) == [("former", NOW, need.UNREADABLE)]

    run(store_dsn, body)


async def stored_again(env: Env) -> None:
    """Another login takes the place of the cached one under the same record ID and version."""
    async with env.pool.connection() as conn:
        await conn.execute("""UPDATE runner.credential_cache SET record = jsonb_set(record, '{sig}', '"another"')""")


@pytest.mark.parametrize("again", [False, True], ids=["the_same", "stored_again"])
def test_a_primary_login_stored_again_starts_no_own_login_for_the_former_one(store_dsn: str, again: bool) -> None:
    """What is known is of the login this round read; one stored under its ID and version is judged by its own."""

    async def body(env: Env, _hub: SubscriptionHub, double: UsageDouble) -> None:
        logins = Logins(unattended.RENEWED)
        polls = await own_primary(env, double, logins, login_token(NOW + 86_400, mailbox=MAILBOX))
        record = env.hub.records[(ALICE, "claude_subscription")]["header"]["id"]
        await polls.tick(TAKES, NOW)
        known = (1, record, need.facts(login_token(NOW - 60, mailbox=MAILBOX)))
        polls.facts[ALICE] = known
        if again:
            await stored_again(env)
        wanted = await polls.need_of(ALICE, known, NOW, refused=False)
        assert wanted == (None if again else Need("token_expired", None))
        await polls.attend(ALICE, polls.owners[ALICE], 1, NOW)
        await settled(polls)
        assert logins.asked == ([] if again else [record])

    run(store_dsn, body)


def test_a_primary_login_stored_again_while_a_refusal_is_kept_did_not_fail(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The refusal right after an own login is the failure of that login, never of the one stored in its place."""

    async def body(env: Env, _hub: SubscriptionHub, double: UsageDouble) -> None:
        logins = Logins(unattended.RENEWED)
        polls = await own_primary(env, double, logins, login_token(NOW - 60, mailbox=MAILBOX))
        double.queue(USAGE_PATH, 401, {})
        await polls.tick(TAKES, NOW)
        await settled(polls)
        keeps = refusals.settled

        async def replacing(*args: Any, **kwargs: Any) -> None:
            await keeps(*args, **kwargs)
            await stored_again(env)

        monkeypatch.setattr(refusals, "settled", replacing)
        double.queue(USAGE_PATH, 401, {})
        await polls.tick(TAKES, NOW + 30)
        assert (usage_reads(double), polls.failed) == (2, {})
        assert "own_login_refused" not in env.log()
        assert f"item_dropped owner={ALICE}" in env.log()

    run(store_dsn, body)


@pytest.mark.parametrize(
    ("lost", "told", "dropped"),
    [
        # the record opens no second time: the need is judged from the body whose token was sent
        ("DELETE FROM runner.scope_key", [("unavailable", {"cause": "token_refused", "blocker": "manual"})], False),
        # the hub knows the record no more (`cache.purge`): the refusal says nothing about what may take its place
        ("DELETE FROM runner.credential_cache", [], True),
    ],
    ids=["key", "record"],
)
def test_a_refused_primary_record_whose_key_or_which_itself_goes_while_it_is_read(
    store_dsn: str, lost: LiteralString, told: list[Any], dropped: bool
) -> None:
    async def body(env: Env, _hub: SubscriptionHub, double: UsageDouble) -> None:
        store_record(env, "claude_subscription", login_token(NOW + 86_400))
        await cache.fetch(env.context, ALICE, "claude_subscription")

        async def answer(_request: httpx.Request) -> httpx.Response:
            async with env.pool.connection() as conn:
                await conn.execute(lost)
            return httpx.Response(401)

        primary = SubscriptionPoller(
            context=env.context,
            url=double.url + USAGE_PATH,
            client=lambda: httpx.AsyncClient(transport=httpx.MockTransport(answer)),
        )
        await primary.tick(DESIRED, NOW)
        assert needs(await quota_items(env)) == told
        assert (f"answer_dropped owner={ALICE} status=401" in env.log()) is dropped
        assert await primary.facts_of(ALICE, 99) is None  # what is read anew opens in neither case

    run(store_dsn, body)


def test_a_refusal_after_an_own_login_never_starts_one_login_after_the_other(store_dsn: str) -> None:
    async def body(env: Env, hub: SubscriptionHub, double: UsageDouble) -> None:
        fields = login_token(NOW + 7 * 86_400, mailbox=MAILBOX)
        record = hub.add(fields, owner=ALICE)
        logins = Logins(unattended.RENEWED, unattended.LOGIN_FAILED)
        polls = poller(env, double, logins)

        def named(blocker: str | None) -> Any:
            """What the hub is told."""
            return ("unavailable", {"cause": "token_refused", "blocker": blocker})

        async def refused(at: float) -> Any:
            double.queue(USAGE_PATH, 401, {})
            await polls.tick(DESIRED, at)
            await settled(polls)
            return needs(await quota_items(env))[-1]

        assert await refused(NOW) == named(None)
        await polls.tick(DESIRED, NOW + 30)  # the platform logs it in
        await settled(polls)
        assert logins.asked == [record]
        hub.add(fields, owner=ALICE, version=2, record_id=record)
        polls.listed.clear()
        # the endpoint refuses the new login as well: read in every round, the next login waits for its time
        start = NOW + 60
        failed = named("login_failed")
        for turn in range(4):
            assert await refused(start + turn * POLL_S) == failed
            assert logins.asked == [record]
        assert f"own_login_refused id={record}" in env.log()
        assert await refused(start + RETRY_S[0]) == failed
        assert logins.asked == [record, record]
        assert usage_reads(double) == 6
        assert [entry[:2] for entry in need.unmeasurable(env.context)] == [(record, NOW)]
        # its failure is told at once; a reading ends the need
        await polls.tick(DESIRED, start + RETRY_S[0] + 30)
        assert needs(await quota_items(env))[-1] == ("windows", None)
        assert need.unmeasurable(env.context) == []
        assert polls.relogged == {}

    run(store_dsn, body)


@pytest.mark.parametrize("primary", [True, False], ids=["primary", "further"])
@pytest.mark.parametrize(("version", "own"), [(2, True), (3, False)], ids=["the_own_login", "a_later_login"])
def test_only_the_login_the_platform_stored_fails_with_a_refusal(
    store_dsn: str, version: int, own: bool, primary: bool
) -> None:
    """An own login is stored as the next version of its record. One stored after it, here before the outcome of the own
    one is taken, is another login: its refusal starts the platform's next login at once."""

    async def body(env: Env, hub: SubscriptionHub, double: UsageDouble) -> None:
        kind, logins = "claude_subscription", Logins(unattended.RENEWED, unattended.RENEWED)
        ended, fresh = (login_token(NOW + left, mailbox=MAILBOX) for left in (-60, 7 * 86_400))
        polls: SubscriptionPoller | FurtherPoller
        if primary:
            polls = await own_primary(env, double, logins, ended)
            record = env.hub.records[(ALICE, kind)]["header"]["id"]
        else:
            polls, record = poller(env, double, logins), hub.add(ended, owner=ALICE)
        double.queue(USAGE_PATH, 401, {})
        await polls.tick(TAKES, NOW)
        await settled(polls)
        assert logins.asked == [record]
        if isinstance(polls, SubscriptionPoller):
            stored = make_record(fresh, kind=kind, version=version, owner=ALICE, record_id=record)
            env.hub.records[(ALICE, kind)] = stored
            await cache.fetch(env.context, ALICE, kind)
        else:
            hub.add(fresh, owner=ALICE, version=version, record_id=record)
            polls.listed.clear()
        double.queue(USAGE_PATH, 401, {})
        await polls.tick(TAKES, NOW + 30)
        failed = {record: (version, unattended.LOGIN_FAILED, NOW + 30 + RETRY_S[0])}
        assert (polls.failed, polls.relogged) == (failed if own else {}, {})
        assert (f"own_login_refused id={record}" in env.log()) is own
        await polls.tick(TAKES, NOW + 60)
        await settled(polls)
        assert logins.asked == ([record] if own else [record, record])

    run(store_dsn, body)


ADDRESSES = {**DESIRED, "subscriptions": {"api": need.API, "addresses": True}}
UNKNOWN = {"cause": "address_unknown", "blocker": "manual"}
INCOMPLETE = {"cause": "login_incomplete", "blocker": "manual", "version": 1}
EMPTY = {"email": None, "kind": "oauth_login", "mailbox": MAILBOX}
"""A record a client wrote before its login (ADR-1892 section 6e): no login, and nothing a login left."""
REFUSED = {"email": None, "kind": "oauth_login", "relogin": "renewal_refused"}


def test_only_a_record_without_any_trace_of_a_login_never_completed_one() -> None:
    record = {"header": {"version": 1}}
    assert need.facts(EMPTY, record).empty
    assert need.facts({"account_id_of_none": 1}, record).empty  # the second program names no kind
    left: list[dict[str, Any]] = [
        {"token": "t"},
        {"relogin": "logged_out"},
        {"relogin": "renewal_refused"},
        {"expires_at": time_text(NOW)},  # logged out by its owner: the tokens go, the rest of the login stays
        {"scopes": []},
        {"subscription_type": "max"},
        {"account_id": "a"},
        {"kind": "setup_token"},
        {"kind": "login_token"},
    ]
    for fields in left:
        assert need.facts({**EMPTY, **fields}, record).empty is False, fields
    # a record whose version is not known proves nothing, and none that was written again: its writer may have taken a
    # completed login away
    unknown: list[dict[str, Any] | None] = [
        None,
        {},
        {"header": 1},
        {"header": {"ts": time_text(NOW)}},
        {"header": {"version": 2}},
    ]
    for found in unknown:
        assert need.facts(EMPTY, found).empty is False


def test_only_a_login_that_never_completed_is_incomplete() -> None:
    """The hub removes such a record, so no login that completed once is ever reported as one."""

    class Context:
        pass

    context = Context()
    login = ("r", 1, "own")
    empty = need.facts(EMPTY, {"header": {"version": 1}})

    def wanted(token: Need | None, found: Facts, *, state: Any = ADDRESSES) -> Need | None:
        return need.with_address(context, state, ALICE, login, token, found=found)

    incomplete = Need("login_incomplete", "manual", 1)
    assert incomplete.body() == INCOMPLETE  # the hub removes this version alone
    assert wanted(None, empty) == incomplete  # whatever its address
    assert wanted(None, empty, state=DESIRED) is None  # a hub that does not take it
    completed = [
        (Need("token_expired", "manual"), need.facts(login_token(NOW - 86_400))),
        (Need("token_expired", "human_check"), need.facts(login_token(NOW - 86_400))),
        (Need("token_expired", None), need.facts(login_token(NOW - 86_400))),  # the platform is at work
        (Need("token_refused", "manual"), need.facts({"token": "t", "kind": "setup_token"})),
        (Need("renewal_failed", "manual"), need.facts(REFUSED)),
    ]
    unnamed: tuple[records.State | None, ...] = (None, (1, "own"), (1, None), (2, "own"), (1, "former"))
    for state in unnamed:
        need.unnamed(context)[ALICE] = {} if state is None else {"r": state}
        unknown = Need("address_unknown", "manual") if state in ((1, "own"), (1, None)) else None
        for token, found in completed:
            assert wanted(token, found) == token
            assert wanted(None, found) == unknown


def test_a_need_is_told_once_per_version_and_an_unfinished_login_again() -> None:
    """The hub needs a report clearly later than the last write of the record (ADR-1892 section 6e)."""
    incomplete, expired = Need("login_incomplete", "manual", 1), Need("token_expired", "manual")
    late = NOW + 100 * need.REPEAT_S
    assert not need.told(None, 1, None, NOW)
    for wanted in (None, expired):
        assert need.told((1, wanted, NOW), 1, wanted, late)
    assert need.told((1, None, NOW), 2, None, NOW)
    assert not need.told((1, expired, NOW), 2, expired, NOW)
    assert not need.told((1, expired, NOW), 1, None, NOW)
    assert need.told((1, incomplete, NOW), 1, incomplete, NOW + need.REPEAT_S - 1)
    assert not need.told((1, incomplete, NOW), 1, incomplete, NOW + need.REPEAT_S)


def test_a_record_without_a_login_is_reported_in_its_first_round(store_dsn: str) -> None:
    async def body(env: Env, hub: SubscriptionHub, double: UsageDouble) -> None:
        record = hub.add(EMPTY, owner=ALICE)
        logins = Logins()
        polls = poller(env, double, logins)
        await polls.tick(DESIRED, NOW)  # a hub that does not take it
        assert await quota_items(env) == []
        await polls.tick(ADDRESSES, NOW + 30)  # whatever its age: the hub decides when it goes
        await polls.tick(ADDRESSES, NOW + 60)
        assert needs(await quota_items(env)) == [("unavailable", INCOMPLETE)]
        assert f"need_reported id={record} cause=login_incomplete blocker=manual" in env.log()
        assert (logins.asked, double.requests, need.unmeasurable(env.context)) == ([], [], [])
        # again with every `REPEAT_S`: the hub removes the record on a report clearly later than its last write
        await polls.tick(ADDRESSES, NOW + 30 + need.REPEAT_S - 1)
        assert len(await quota_items(env)) == 1
        await polls.tick(ADDRESSES, NOW + 30 + need.REPEAT_S)
        first, again = await quota_items(env)
        assert needs([first, again]) == [("unavailable", INCOMPLETE)] * 2
        assert first["fetched_at"] < again["fetched_at"]

    run(store_dsn, body)


@pytest.mark.parametrize(
    ("status", "mailbox", "told"),
    [
        (401, False, [("unavailable", {"cause": "token_expired", "blocker": "mailbox_missing"})]),
        (401, True, [("unavailable", {"cause": "token_expired", "blocker": None})]),  # the platform logs it in itself
        (200, False, [("windows", {"cause": "token_expired", "blocker": "mailbox_missing"})]),  # it still works
        (429, False, []),
        (503, False, []),
    ],
)
def test_an_ended_login_nobody_names_keeps_the_need_of_its_token(
    store_dsn: str, status: int, mailbox: bool, told: list[tuple[str, Any]]
) -> None:
    async def body(env: Env, hub: SubscriptionHub, double: UsageDouble) -> None:
        extra = {"mailbox": MAILBOX} if mailbox else {}
        record = hub.add(login_token(NOW - 60, **extra), owner=ALICE)
        need.unnamed(env.context)[ALICE] = {record: (1, None)}
        polls = poller(env, double, Logins(unattended.RENEWED))
        if status != 200:
            double.queue(USAGE_PATH, status, {})
        await polls.tick(ADDRESSES, NOW)
        await settled(polls)
        assert needs(await quota_items(env)) == told

    run(store_dsn, body)


def test_a_refused_renewal_nobody_names_keeps_its_need(store_dsn: str) -> None:
    async def body(env: Env, hub: SubscriptionHub, double: UsageDouble) -> None:
        record = hub.add({"email": None, "kind": "oauth_login", "relogin": "renewal_refused"}, owner=ALICE)
        need.unnamed(env.context)[ALICE] = {record: (1, None)}
        assert await records.sync_owner(env.context, ALICE)
        polls = poller(env, double, Logins())
        polls.desired = ADDRESSES
        await polls.attend(hub_item(hub, record), NOW)
        await polls.attend(hub_item(hub, record), NOW + 86_400)
        refused = ("unavailable", {"cause": "renewal_failed", "blocker": "mailbox_missing"})
        assert needs(await quota_items(env)) == [refused]

    run(store_dsn, body)


def test_only_an_incomplete_login_names_a_version() -> None:
    """The hub removes a record by it, so no other cause carries one."""
    context, desired = type("Context", (), {})(), ADDRESSES
    need.unnamed(context)[ALICE] = {"r": (7, "sig")}
    empty = need.facts(EMPTY, {"header": {"version": 1}})
    fine = need.facts(login_token(NOW + 86_400))
    cases: list[tuple[Need | None, Facts]] = [(None, fine), (None, empty)]
    cases += [(Need(cause, None), fine) for cause in need.CAUSES[:4]]
    bodies: list[dict[str, Any]] = []
    for token, found in cases:
        wanted = need.with_address(context, desired, ALICE, ("r", 7, "sig"), token, found=found)
        assert wanted is not None
        bodies.append(wanted.body())
    assert bodies[:2] == [UNKNOWN, {**INCOMPLETE, "version": 7}]
    assert [body["cause"] for body in bodies[2:]] == list(need.CAUSES[:4])
    assert all("version" not in body for body in bodies[2:])


def test_a_primary_record_names_the_version_whose_body_was_judged(store_dsn: str) -> None:
    async def body(env: Env, _hub: SubscriptionHub, double: UsageDouble) -> None:
        kind = "claude_subscription"
        first, at = make_record(EMPTY, kind=kind), NOW + 30
        record = first["header"]["id"]
        env.hub.records[(ALICE, kind)] = first
        await cache.fetch(env.context, ALICE, kind)
        primary = SubscriptionPoller(context=env.context, url=double.url + USAGE_PATH)
        primary.desired = ADDRESSES

        async def told() -> Any:
            """The need of a read that began with version 1."""
            return (await primary.with_need(ALICE, 1, {}, at, refused=True, read=False)).get("need")

        assert await told() == INCOMPLETE
        # a new version stored between the judgement and the report: the need still names the judged one
        env.hub.records[(ALICE, kind)] = make_record(EMPTY, kind=kind, version=2, record_id=record)
        await cache.fetch(env.context, ALICE, kind)
        assert await told() == INCOMPLETE
        # stored before the body was opened: judged by what was opened, and a record written again proves nothing
        primary.facts.clear()
        assert await told() is None

    run(store_dsn, body)


@pytest.mark.parametrize(("version", "cached"), [(1, False), (2, False), (2, True)])
def test_nothing_is_told_of_a_further_record_whose_login_was_replaced(
    store_dsn: str, version: int, cached: bool
) -> None:
    """The hub holds a login in place of the judged record, also one of the same ID and version (deleted and stored
    again), whether this device cached it before the report or not."""

    async def body(env: Env, hub: SubscriptionHub, double: UsageDouble) -> None:
        record = hub.add(EMPTY, owner=ALICE)
        judged = hub_item(hub, record)
        assert await records.sync_owner(env.context, ALICE)
        polls = poller(env, double, Logins())
        polls.desired = ADDRESSES
        await polls.attend(judged, NOW)
        assert needs(await quota_items(env)) == [("unavailable", INCOMPLETE)]
        hub.add(login_token(NOW + 86_400), owner=ALICE, version=version, record_id=record)
        if cached:
            assert await records.sync_owner(env.context, ALICE)
        await polls.attend(judged, NOW + need.REPEAT_S)
        assert len(await quota_items(env)) == 1
        assert polls.facts[record][1].empty is (version == 2)  # the same version is judged anew

    run(store_dsn, body)


def test_a_record_the_hub_does_not_answer_for_is_told_with_the_next_tick(store_dsn: str) -> None:
    async def body(env: Env, hub: SubscriptionHub, double: UsageDouble) -> None:
        record = hub.add(EMPTY, owner=ALICE)
        assert await records.sync_owner(env.context, ALICE)
        polls = poller(env, double, Logins())
        polls.desired = ADDRESSES
        hub.refusals[record] = (403, {"error": "forbidden"})
        await polls.attend(hub_item(hub, record), NOW)
        assert await quota_items(env) == []
        del hub.refusals[record]
        await polls.attend(hub_item(hub, record), NOW + 30)
        assert needs(await quota_items(env)) == [("unavailable", INCOMPLETE)]

    run(store_dsn, body)


OUTCOMES = {**DESIRED, "subscriptions": {"api": need.API, "addresses": True, "outcomes": True}}


@pytest.mark.parametrize("primary", [False, True])
def test_a_login_stored_again_under_the_same_version_is_read_in_the_round_that_finds_it(
    store_dsn: str, primary: bool
) -> None:
    """And never reported as a record without a login, which only the one before was."""

    async def body(env: Env, hub: SubscriptionHub, double: UsageDouble) -> None:
        record = hub.add(EMPTY, owner=ALICE, primary=primary)
        polls: FurtherPoller | SubscriptionPoller = poller(env, double, Logins())
        if primary:
            await cache.fetch(env.context, ALICE, records.KIND)
            polls = SubscriptionPoller(context=env.context, url=double.url + USAGE_PATH)
        await polls.tick(OUTCOMES, NOW)
        before = await quota_items(env)
        assert [item.get("failure") for item in before] == [None, "no_login"]
        assert needs(before[:1]) == [("unavailable", INCOMPLETE)]
        hub.add(login_token(NOW + 86_400 * 9), owner=ALICE, primary=primary, record_id=record)
        await polls.tick(OUTCOMES, NOW + POLL_S)
        [read] = (await quota_items(env))[2:]
        assert (needs([read]), read["fetched_at"]) == ([("windows", None)], time_text(NOW + POLL_S))
        await polls.tick(OUTCOMES, NOW + POLL_S + 30)  # and then with its round
        assert (len(await quota_items(env)), usage_reads(double)) == (3, 1)

    run(store_dsn, body)


def test_a_wait_the_endpoint_demanded_holds_for_the_login_stored_again(store_dsn: str) -> None:
    async def body(env: Env, hub: SubscriptionHub, double: UsageDouble) -> None:
        record = hub.add(EMPTY, owner=ALICE)
        polls = poller(env, double, Logins())
        polls.limited[record] = NOW + 60
        hub.served[record].record = make_record(login_token(NOW + 86_400), owner=ALICE, record_id=record)
        item = await polls.stored_again(hub_item(hub, record), need.facts(login_token(NOW + 86_400)))
        polls.desired = OUTCOMES
        assert await records.sync_owner(env.context, ALICE)
        await polls.due(item, NOW + 59)
        assert usage_reads(double) == 0
        await polls.due(item, NOW + 60)
        assert usage_reads(double) == 1

    run(store_dsn, body)


def test_a_record_the_hub_refuses_is_read_again_with_a_growing_wait(store_dsn: str) -> None:
    """Not with every tick: each try asks the hub, and a record this device refuses leaves an audit row."""

    async def body(env: Env, hub: SubscriptionHub, double: UsageDouble) -> None:
        record = hub.add(EMPTY, owner=ALICE)
        assert await records.sync_owner(env.context, ALICE)
        polls = poller(env, double, Logins())
        polls.desired = ADDRESSES
        hub.refusals[record] = (403, {"error": "forbidden"})
        tried = []
        for at in range(0, 3000, 30):
            before = len(hub.asked)
            await polls.attend(hub_item(hub, record), NOW + at)
            tried += [at] * (len(hub.asked) - before)
        assert tried == [0, 30, 90, 210, 450, 1350, 2250]
        # another version is another record: nothing holds its first read back
        hub.add(EMPTY, owner=ALICE, version=2, record_id=record)
        before = len(hub.asked)
        assert await need.reread(env.context, hub_item(hub, record), NOW + 3000) is None
        assert len(hub.asked) == before + 1

    run(store_dsn, body)


def test_the_owners_own_record_the_hub_refuses_is_read_again_with_the_same_growing_wait(store_dsn: str) -> None:
    """The round of the own record is 900 s: it comes earlier for the next try, and only for that."""

    async def body(env: Env, _hub: SubscriptionHub, double: UsageDouble) -> None:
        kind = "claude_subscription"
        env.hub.records[(ALICE, kind)] = make_record(EMPTY, kind=kind)
        await cache.fetch(env.context, ALICE, kind)
        primary = SubscriptionPoller(context=env.context, url=double.url + USAGE_PATH)
        tried = []
        for at in range(0, 3000, 30):
            env.hub.get_refusals[:] = [(403, {"error": "forbidden"})]
            await primary.tick(ADDRESSES, NOW + at)
            tried += [at] * (1 - len(env.hub.get_refusals))
        assert tried == [0, 30, 90, 210, 450, 1350, 2250]
        env.hub.get_refusals.clear()
        await primary.tick(ADDRESSES, NOW + 3150)
        assert needs(await quota_items(env)) == [("unavailable", INCOMPLETE)]

    run(store_dsn, body)


def test_a_primary_login_stored_again_under_the_same_version_is_never_reported_unfinished(store_dsn: str) -> None:
    async def body(env: Env, _hub: SubscriptionHub, double: UsageDouble) -> None:
        kind = "claude_subscription"
        first = make_record(EMPTY, kind=kind)
        env.hub.records[(ALICE, kind)] = first
        await cache.fetch(env.context, ALICE, kind)
        primary = SubscriptionPoller(context=env.context, url=double.url + USAGE_PATH)
        await primary.tick(ADDRESSES, NOW)
        assert needs(await quota_items(env)) == [("unavailable", INCOMPLETE)]
        login = make_record(login_token(NOW + 86_400 * 9), kind=kind, record_id=first["header"]["id"])
        env.hub.records[(ALICE, kind)] = login
        await primary.tick(ADDRESSES, NOW + POLL_S)
        [_unfinished, read] = await quota_items(env)  # the new login is read in the same round
        assert needs([read]) == [("windows", None)]
        assert not primary.facts[ALICE][2].empty

    run(store_dsn, body)


def test_a_version_the_address_round_has_not_judged_is_read_after_it(store_dsn: str) -> None:
    """A new version of a record nobody names never sends one reading without its need."""

    async def body(env: Env, hub: SubscriptionHub, double: UsageDouble) -> None:
        record = hub.add(login_token(NOW + 86_400), owner=ALICE)
        need.judged(env.context)[ALICE] = {record: (1, None)}
        need.unnamed(env.context)[ALICE] = {record: (1, None)}
        polls = poller(env, double, Logins())
        await polls.tick(ADDRESSES, NOW)
        hub.add(login_token(NOW + 86_400), owner=ALICE, version=2, record_id=record)
        polls.listed.clear()
        await polls.tick(ADDRESSES, NOW + 30)
        assert (needs(await quota_items(env)), usage_reads(double)) == ([("windows", UNKNOWN)], 1)
        need.judged(env.context)[ALICE] = {record: (2, None)}
        need.unnamed(env.context)[ALICE] = {record: (2, None)}
        await polls.tick(ADDRESSES, NOW + 60)
        assert needs(await quota_items(env)) == [("windows", UNKNOWN), ("windows", UNKNOWN)]
        unjudged = (record, 3, None)
        assert not need.waits(env.context, DESIRED, ALICE, unjudged)  # an older hub: read at once, as before
        assert not need.waits(env.context, ADDRESSES, "another-owner", unjudged)

    run(store_dsn, body)


@pytest.mark.parametrize(
    ("fields", "told"), [(EMPTY, INCOMPLETE), ({"kind": "oauth_login", "relogin": "logged_out"}, UNKNOWN)]
)
def test_a_primary_record_without_a_completed_or_living_login_is_reported(
    store_dsn: str, fields: dict[str, Any], told: dict[str, Any]
) -> None:
    async def body(env: Env, _hub: SubscriptionHub, double: UsageDouble) -> None:
        store_record(env, "claude_subscription", {"email": None, **fields})
        await cache.fetch(env.context, ALICE, "claude_subscription")
        record = env.hub.records[(ALICE, "claude_subscription")]["header"]["id"]
        primary = SubscriptionPoller(context=env.context, url=double.url + USAGE_PATH)
        need.judged(env.context)[ALICE] = {}
        at = NOW + 30
        await primary.tick(ADDRESSES, at)  # waits for the address round
        assert (await quota_items(env), primary.owners[ALICE].polled_version) == ([], None)
        need.judged(env.context)[ALICE] = {record: (1, None)}
        need.unnamed(env.context)[ALICE] = {record: (1, None)}
        await primary.tick(DESIRED, at)
        assert await quota_items(env) == []
        await primary.tick(ADDRESSES, at + POLL_S)
        items = await quota_items(env)
        assert needs(items) == [("unavailable", told)]
        # the hub removes a record by its ID alone, so the report names it; no other one of a primary record does
        assert [item.get("subscription_id") for item in items] == [record if told == INCOMPLETE else None]
        await primary.tick(ADDRESSES, at + 2 * POLL_S)
        assert needs(await quota_items(env)) == [("unavailable", told)] * 2  # with every reading of the record

    run(store_dsn, body)


def test_a_primary_record_the_provider_refused_to_renew_is_told_with_its_need_in_every_round(store_dsn: str) -> None:
    """The need of its login goes before the address nobody names; the failure `no_login` follows it."""

    async def body(env: Env, _hub: SubscriptionHub, double: UsageDouble) -> None:
        store_record(env, "claude_subscription", REFUSED)
        await cache.fetch(env.context, ALICE, "claude_subscription")
        record = env.hub.records[(ALICE, "claude_subscription")]["header"]["id"]
        need.unnamed(env.context)[ALICE] = {record: (1, None)}
        primary = SubscriptionPoller(context=env.context, url=double.url + USAGE_PATH)
        state = {**DESIRED, "subscriptions": {"api": need.API, "addresses": True, "outcomes": True}}
        for at in (NOW, NOW + 30, NOW + POLL_S):
            await primary.tick(state, at)
        items = await quota_items(env)
        wanted = {"cause": "renewal_failed", "blocker": "manual"}
        assert [(item.get("need"), item.get("failure")) for item in items] == 2 * [(wanted, None), (None, "no_login")]
        assert double.requests == []
        assert [entry[:2] for entry in need.unmeasurable(env.context)] == [(record, NOW)]

    run(store_dsn, body)


def test_the_record_of_a_withdrawn_pool_secret_is_never_incomplete(store_dsn: str) -> None:
    """Its login completed, though the import of the withdrawal leaves no trace of it."""

    async def body(env: Env, hub: SubscriptionHub, double: UsageDouble) -> None:
        login = {"token": "t", "kind": "setup_token", "email": "team@example.com", "name": "pool-a"}
        record = hub.add({**login, "use": {"pool": True, "orgs": []}}, owner=ALICE)
        fields = {"name": "pool-a", "use": {"pool": False, "orgs": []}}
        assert await records.store_login(env.context, ALICE, record, fields, None) == 2
        assert not need.LEFT & set(hub.opened(record))
        polls = poller(env, double, Logins())
        await polls.tick(ADDRESSES, NOW)
        await polls.tick(ADDRESSES, NOW + 86_400)
        assert all(wanted != INCOMPLETE for _kind, wanted in needs(await quota_items(env)))
        found = hub.served[record].record
        assert need.facts(hub.opened(record), found).empty is False

    run(store_dsn, body)


def test_an_unknown_address_is_a_need_of_every_reading_and_yields_to_the_token(store_dsn: str) -> None:
    """ADR-1892 section 6e: only towards a hub that takes it; no login of the platform and no alert."""

    async def body(env: Env, hub: SubscriptionHub, double: UsageDouble) -> None:
        record = hub.add(login_token(NOW + 86_400, mailbox=MAILBOX), owner=ALICE)
        need.unnamed(env.context)[ALICE] = {record: (1, None)}
        logins = Logins()
        polls = poller(env, double, logins)
        await polls.tick(DESIRED, NOW)
        await polls.tick(ADDRESSES, NOW + POLL_S)
        await polls.tick(ADDRESSES, NOW + 2 * POLL_S)
        double.queue(USAGE_PATH, 401, {})
        await polls.tick(ADDRESSES, NOW + 3 * POLL_S)
        assert needs(await quota_items(env)) == [
            ("windows", None),
            ("windows", UNKNOWN),
            ("windows", UNKNOWN),
            ("unavailable", {"cause": "token_refused", "blocker": None}),
        ]
        assert logins.asked == []
        need.unnamed(env.context)[ALICE] = {}
        hub.add(login_token(NOW + 86_400, mailbox=MAILBOX), owner=ALICE, version=2, record_id=record)
        polls.listed.clear()
        await polls.tick(ADDRESSES, NOW + 3 * POLL_S + 30)  # logged in: the reading withdraws it
        assert needs(await quota_items(env))[-1] == ("windows", None)
        assert need.unmeasurable(env.context) == []

    run(store_dsn, body)


def test_a_logged_out_record_with_an_unknown_address_is_reported_and_never_watched(store_dsn: str) -> None:
    async def body(env: Env, hub: SubscriptionHub, double: UsageDouble) -> None:
        record = hub.add(EMPTY | {"relogin": "logged_out"}, owner=ALICE)
        need.unnamed(env.context)[ALICE] = {record: (1, None)}
        logins = Logins()
        polls = poller(env, double, logins)
        await polls.tick(ADDRESSES, NOW)
        await polls.tick(ADDRESSES, NOW + 30)  # nothing new to report
        assert needs(await quota_items(env)) == [("unavailable", UNKNOWN)]
        assert (logins.asked, double.requests, need.unmeasurable(env.context)) == ([], [], [])

    run(store_dsn, body)


@pytest.mark.parametrize("token", [True, False])
def test_the_primary_record_with_an_unknown_address_needs_a_login(store_dsn: str, token: bool) -> None:
    async def body(env: Env, _hub: SubscriptionHub, double: UsageDouble) -> None:
        ended = {"email": None, "kind": "oauth_login", "relogin": "logged_out"}
        fields = login_token(NOW + 86_400) if token else ended
        store_record(env, "claude_subscription", fields)
        await cache.fetch(env.context, ALICE, "claude_subscription")
        record = env.hub.records[(ALICE, "claude_subscription")]["header"]["id"]
        need.unnamed(env.context)[ALICE] = {record: (1, None)}
        primary = SubscriptionPoller(context=env.context, url=double.url + USAGE_PATH)
        for at in (NOW, NOW + POLL_S):
            await primary.tick(ADDRESSES, at)
        assert needs(await quota_items(env)) == [("windows" if token else "unavailable", UNKNOWN)] * 2
        assert need.unmeasurable(env.context) == []
        await primary.tick(DESIRED, NOW + 2 * POLL_S)  # a hub that does not take it
        assert needs(await quota_items(env))[2:] == ([("windows", None)] if token else [])

    run(store_dsn, body)


@pytest.mark.parametrize("which", ["primary", "further"])
def test_a_403_names_no_need_and_withdraws_none_a_401_showed(store_dsn: str, which: str) -> None:
    """A setup token never may read its quota (`403`) and works: it is not readable, but its owner is not asked and it
    stays in service. A `401` for the same version proves the token refused, until windows of it."""

    async def body(env: Env, hub: SubscriptionHub, double: UsageDouble) -> None:
        setup = {"token": TOKEN, "email": None, "kind": "setup_token"}
        polls: SubscriptionPoller | FurtherPoller
        if which == "primary":
            store_record(env, "claude_subscription", setup)
            await cache.fetch(env.context, ALICE, "claude_subscription")
            polls = SubscriptionPoller(context=env.context, url=double.url + USAGE_PATH)
        else:
            hub.add(setup, owner=ALICE)
            polls = poller(env, double, Logins())
        blocker = "manual" if which == "primary" else "mailbox_missing"
        refused = {"cause": "token_refused", "blocker": blocker}
        day = 86_400
        double.queue(USAGE_PATH, 403, {"error": {"type": "permission_error"}})
        await polls.tick(DESIRED, NOW)
        assert needs(await quota_items(env)) == [("unavailable", None)]
        [(_record, since, watched)] = need.unmeasurable(env.context)
        assert (since, watched) == (NOW, Need("token_refused", blocker))
        for days, status in ((1, 401), (2, 403)):
            double.queue(USAGE_PATH, status, {})
            await polls.tick(DESIRED, NOW + days * day)
            assert needs(await quota_items(env))[-1] == ("unavailable", refused)
        await polls.tick(DESIRED, NOW + 3 * day)
        assert needs(await quota_items(env))[-1] == ("windows", None)
        assert need.unmeasurable(env.context) == []

    run(store_dsn, body)


def test_a_renewed_own_login_clears_the_blocker_and_measures_at_once(store_dsn: str) -> None:
    async def body(env: Env, hub: SubscriptionHub, double: UsageDouble) -> None:
        record = hub.add(login_token(NOW - 1, mailbox=MAILBOX), owner=ALICE)
        polls = poller(env, double, Logins(unattended.RENEWED))
        polls.failed[record] = (0, unattended.MAILBOX_MISSING, NOW + 60)  # of an older version
        double.queue(USAGE_PATH, 401, {})
        await polls.tick(DESIRED, NOW)
        await settled(polls)
        await polls.tick(DESIRED, NOW + 30)
        assert record not in polls.failed
        assert polls.records[record].next_at == NOW + 30 + 900  # measured again at once (the next poll is due later)

    run(store_dsn, body)


def test_a_record_that_does_not_open_needs_nothing_and_a_single_mailbox_counts(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def body(env: Env, hub: SubscriptionHub, double: UsageDouble) -> None:
        record = hub.add(login_token(NOW - 1), owner=ALICE)
        polls = poller(env, double, Logins(unattended.HUMAN_CHECK))
        found = hub_item(hub, record)
        assert await polls.need_of(found, NOW, refused=False) == Need("token_expired", "mailbox_missing")
        # the owner's single mailbox: the platform can sign in, read once per version and poll interval
        calls: list[str] = []

        async def single(context: Any, item: Subscription) -> object:
            calls.append(item.id)
            return object()

        monkeypatch.setattr(unattended, "mailbox_of", single)
        polls.mailboxes.clear()
        assert await polls.need_of(found, NOW, refused=False) == Need("token_expired", None)
        assert await polls.need_of(found, NOW + 1, refused=False) == Need("token_expired", None)
        assert calls == [record]

        async def unopenable(context: Any, item: Subscription) -> object:
            raise CredentialUnavailable("invalid")

        monkeypatch.setattr(unattended, "mailbox_of", unopenable)
        assert not await polls.can_sign_in(found, NOW + 10_000)
        # a record that does not open is judged by nobody
        polls.facts.clear()
        stale = Subscription(record, ALICE, False, found.version, {**found.record, "ct": "AAAA"})
        assert await polls.facts_of(stale) is None
        assert await polls.need_of(stale, NOW, refused=False) is None
        await polls.attend(stale, NOW)
        assert polls.logins == {}

    run(store_dsn, body)
