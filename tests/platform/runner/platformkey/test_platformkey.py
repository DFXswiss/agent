"""U-RUN-platformkey (ADR-470, rule E-50): the platform key on a platform device - taking its wraps (root or a
certified device, key confirmation), the users' credential keys sealed for it, the catch-up for other platform devices
and the sealing of every held `CK`, refusals and the usable rule after a decertification."""

from __future__ import annotations

import asyncio
import io
from types import SimpleNamespace
from typing import Any

import pytest

from agent_runner.credentials import cache
from agent_runner.crypto import platformkey as crypto
from agent_runner.crypto.encoding import b64u_decode
from agent_runner.crypto.errors import CryptoError
from agent_runner.crypto.keys import ed25519_seed
from agent_runner.crypto.log import vectors as v
from agent_runner.crypto.log.platform import verify_platform_log
from agent_runner.orgs.book import book_for
from agent_runner.orgs.db import session
from agent_runner.orgs.keys import FORMER_AGENT, load_scope_key, store_scope_key
from agent_runner.platformkey import reconcile as platform_step
from agent_runner.platformkey import sync as platform_sync
from agent_runner.reconcile.engine import Engine, Run
from agent_runner.reconcile.reconcile import STEPS as BASE_STEPS

from ..reconcile.rig import DEVICE, Env, Rig, pid, standard_world

Json = dict[str, Any]
OTHER = "sdev"
ROOT_SEED = ed25519_seed(v.identity("root").sig)


def secret(epoch: int) -> bytes:
    return crypto.derive_platform_key(ROOT_SEED, epoch)


def ck(user: str, epoch: int = 1) -> bytes:
    return v.scope_key("cred", pid(user), epoch)


def certificate(epoch: int, seq: int) -> Json:
    return crypto.make_certificate(v.identity("root").sig, secret(epoch), epoch=epoch, seq=seq)


def key_wrap(epoch: int, recipient: str = DEVICE, signer: str = "root", key: bytes | None = None) -> Json:
    wrap = crypto.wrap_platform_key(
        v.identity(recipient).kem_public(), epoch=epoch, recipient=pid(recipient), platform_key=key or secret(epoch)
    )
    sig = crypto.sign_platform_wrap(v.identity(signer).sig, epoch=epoch, recipient=pid(recipient), wrap=wrap)
    return {"epoch": epoch, "wrap": wrap, "wrapped_by": None if signer == "root" else pid(signer), "sig": sig}


def cred_wrap(user: str, signer: str, cred_epoch: int = 1, platform_epoch: int = 1) -> Json:
    fields = {"user": pid(user), "cred_epoch": cred_epoch, "platform_epoch": platform_epoch}
    public = b64u_decode(crypto.platform_kem_public(secret(platform_epoch)), 32)
    wrap = crypto.wrap_cred_key(public, cred_key=ck(user, cred_epoch), **fields)  # type: ignore[arg-type]
    sig = crypto.sign_cred_wrap(v.identity(signer).sig, wrap=wrap, **fields)  # type: ignore[arg-type]
    return {
        "user_id": pid(user),
        "cred_epoch": cred_epoch,
        "platform_epoch": platform_epoch,
        "wrap": wrap,
        "wrapped_by": pid(signer),
        "sig": sig,
    }


class KeyHub:
    """`GET /v1/device/platform-key` and `POST /v1/device/platform-key/wraps` of the fake hub."""

    def __init__(self, env: Env) -> None:
        self.env = env
        self.keys: list[Json] = []
        self.wraps: list[Json] = []
        self.missing: list[str] = []
        self.cred: list[Json] = []
        self.page = 500
        self.posts: list[Json] = []
        self.refuse: str | None = None
        self.refuse_slot: str | None = None
        original = env.hub.route

        def route(method: str, target: str, body: Any) -> tuple[int, Json]:
            if target.startswith("/v1/device/platform-key/wraps"):
                return self.post(body)
            if target.startswith("/v1/device/platform-key"):
                return self.get(target)
            return original(method, target, body)

        env.hub.route = route  # type: ignore[method-assign]

    def get(self, target: str) -> tuple[int, Json]:
        after = target.split("after=")[1] if "after=" in target else None
        rows = sorted(self.cred, key=lambda r: (r["user_id"], r["cred_epoch"], r["platform_epoch"]))
        if after is not None:
            user, ce, pe = after.split(":")
            rows = [r for r in rows if (r["user_id"], r["cred_epoch"], r["platform_epoch"]) > (user, int(ce), int(pe))]
        page = rows[: self.page]
        more = len(rows) > self.page
        last = page[-1] if more else None
        answer = {
            "keys": self.keys,
            "wraps": self.wraps,
            "missing": self.missing,
            "cred_wraps": page,
            "next_after": None if last is None else f"{last['user_id']}:{last['cred_epoch']}:{last['platform_epoch']}",
        }
        self.env.hub.check("api/device-platform-key-get.response.json", answer)
        return 200, answer

    def post(self, body: Json) -> tuple[int, Json]:
        self.env.hub.check("api/device-platform-key-wraps.request.json", body)
        self.posts.append(body)
        if self.refuse is not None:
            slots = [w["device_id"] for w in body.get("key_wraps", [])] + [
                w["user_id"] for w in body.get("cred_wraps", [])
            ]
            if self.refuse_slot is None or self.refuse_slot in slots:
                return 400, {"error": self.refuse}
        count = len(body.get("key_wraps", [])) + len(body.get("cred_wraps", []))
        return 200, {"stored": count, "ignored": 0}


def world_with_other() -> Any:
    world = standard_world("a")
    found = v.secrets(OTHER)
    world.platform.add("device_invite", invite_id=found.invite_id, pk_inv=found.pk_inv, expires=v.EXPIRES)
    world.platform.certify(OTHER)
    return world


async def once(env: Env) -> Run:
    built = getattr(env.context, "reconcile_engine", None)
    if built is None:
        built = Engine(env.context, [*BASE_STEPS, *platform_step.STEPS])
        env.context.reconcile_engine = built
    run = await built.run_once()
    assert run is not None
    return run


async def held(env: Env) -> set[tuple[str, str, int, str]]:
    """The platform and credential keys of the device (the org and workgroup keys of the rig are left out)."""
    rows = await env.rows("SELECT scope, scope_id::text, epoch, source FROM runner.scope_key")
    return {(str(a), str(b), int(c), str(d)) for a, b, c, d in rows if a in ("platform", "cred")}


def head(env: Env) -> int:
    return len(env.world.platform.entries) - 1


def test_a_platform_device_takes_the_key_and_the_credential_keys(rig: Rig) -> None:
    async def body() -> None:
        async with rig.env(world_with_other()) as env:
            hub = KeyHub(env)
            hub.keys = [certificate(1, head(env))]
            hub.wraps = [key_wrap(1)]
            hub.missing = [pid(OTHER), pid(DEVICE)]
            hub.cred = [cred_wrap("alice", OTHER), cred_wrap("bob", OTHER)]
            async with session(env.pool) as conn:  # a CK this device holds by an org wrap: sealed for the platform
                await store_scope_key(conn, env.sync.storage_key, ("cred", pid("bob"), 2), ck("bob", 2), source="wrap")
                # a key of somebody who is no user of a verified log (e.g. an organization it left) is never sealed
                await store_scope_key(conn, env.sync.storage_key, ("cred", pid("zed"), 1), ck("zed"), source="wrap")
            run = await once(env)
            assert run.halted is None, env.log()
            found = await held(env)
            assert ("platform", platform_sync.SCOPE_ID, 1, "platform") in found
            assert ("cred", pid("alice"), 1, "platform") in found
            assert ("cred", pid("bob"), 1, "platform") in found
            async with session(env.pool) as conn:
                key = await load_scope_key(conn, env.sync.storage_key, "cred", pid("bob"), 1)
            assert key == ck("bob")
            [post] = hub.posts
            [item] = post["key_wraps"]
            assert item["device_id"] == pid(OTHER)
            opened = crypto.unwrap_platform_key(
                v.identity(OTHER).kem,
                epoch=1,
                recipient=pid(OTHER),
                wrap=item["wrap"],
                certified_kem=str(hub.keys[0]["cert"]["kem"]),
            )
            assert opened == secret(1)
            [sealed] = post["cred_wraps"]
            assert (sealed["user_id"], sealed["cred_epoch"], sealed["platform_epoch"]) == (pid("bob"), 2, 1)
            crypto.verify_cred_wrap(
                b64u_decode(v.sig_pk(DEVICE), 32),
                user=pid("bob"),
                cred_epoch=2,
                platform_epoch=1,
                wrap=sealed["wrap"],
                signature=sealed["sig"],
            )
            assert crypto.unwrap_cred_key(
                secret(1), user=pid("bob"), cred_epoch=2, platform_epoch=1, wrap=sealed["wrap"]
            ) == ck("bob", 2)
            # a second run uploads nothing again (remembered per daemon) and changes no key
            await once(env)
            assert len(hub.posts) == 1
            assert await held(env) == found

    asyncio.run(body())


def test_refused_wraps_are_never_stored(rig: Rig) -> None:
    async def body() -> None:
        async with rig.env(world_with_other()) as env:
            hub = KeyHub(env)
            # the second certificate carries the signature of another body: it does not verify
            hub.keys = [certificate(1, head(env)), {"cert": certificate(2, 0)["cert"], "sig": certificate(1, 0)["sig"]}]
            hub.wraps = [
                key_wrap(1, key=secret(9)),  # does not match the certificate
                key_wrap(2),  # an epoch without a valid certificate
                key_wrap(1, signer="alice"),  # alice is no platform device
            ]
            hub.cred = [cred_wrap("bob", "carol")]
            run = await once(env)
            assert run.halted is None, env.log()
            assert await held(env) == set()
            assert "key_wrap_refused epoch=1 code=decrypt_failed" in env.log()
            assert "key_wrap_refused epoch=1 code=wrap_unauthorized" in env.log()
            # the device's own wrap arrives; a credential key of an unknown wrapper or of the user itself (a key of a
            # membership log is no anchor for every platform device) stays refused
            hub.wraps = [key_wrap(1, signer=OTHER)]
            hub.cred = [cred_wrap("bob", "carol"), cred_wrap("alice", "alice")]
            async with session(env.pool) as conn:  # this device holds bob's CK: the refused row does not block it
                await store_scope_key(conn, env.sync.storage_key, ("cred", pid("bob"), 1), ck("bob"), source="wrap")
            await once(env)
            assert ("cred", pid("alice"), 1, "platform") not in await held(env)
            assert f"cred_wrap_refused user={pid('bob')} epoch=1 code=wrap_unauthorized" not in env.log()
            assert f"cred_wrap_refused user={pid('alice')} epoch=1 code=wrap_unauthorized" in env.log()
            sealed = [(w["user_id"], w["cred_epoch"]) for post in hub.posts for w in post["cred_wraps"]]
            assert (pid("bob"), 1) in sealed

    asyncio.run(body())


def test_pages_refusals_and_the_usable_rule(rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    async def body() -> None:
        world = world_with_other()
        async with rig.env(world) as env:
            hub = KeyHub(env)
            hub.page = 1
            hub.keys = [certificate(1, head(env))]
            hub.wraps = [key_wrap(1)]
            hub.cred = [cred_wrap("alice", OTHER), cred_wrap("bob", OTHER)]
            async with session(env.pool) as conn:
                for user in ("alice", "bob"):
                    slot = ("cred", pid(user), 2)
                    await store_scope_key(conn, env.sync.storage_key, slot, ck(user, 2), source="wrap")
            hub.refuse, hub.refuse_slot = "wrap_unauthorized", pid("bob")
            await once(env)
            found = await held(env)
            assert {("cred", pid("alice"), 1, "platform"), ("cred", pid("bob"), 1, "platform")} <= found
            assert f"refused code=wrap_unauthorized slot=cred:{pid('bob')}:2:1" in env.log()
            memory = platform_sync.memory_for(env.context)
            assert ("cred", pid("alice"), "2", "1") in memory.done
            # the refused slot waits for the next platform head; another refusal is logged and never halts the run
            posts = len(hub.posts)
            await once(env)
            assert len(hub.posts) == posts
            hub.refuse, hub.refuse_slot = "unavailable", None
            memory.refused.clear()
            run = await once(env)
            assert run.halted is None
            assert "runner.platform_key skipped error=HubRefusal code=unavailable" in env.log()
            # after a decertification beyond the certificate's seq the epoch is no longer usable: nothing is sealed
            world.platform.add("device_decertify", device=pid(OTHER))
            book = book_for(env.context)
            book.platform = verify_platform_log(world.platform.entries, v.sig_pk("root"))
            memory.refused.clear()
            memory.done.clear()
            hub.refuse = None
            before = len(hub.posts)
            async with session(env.pool) as conn:
                seen = platform_sync.Seen(certs=platform_sync.certificates(book.root, hub.keys))
                slot = ("platform", platform_sync.SCOPE_ID, 1)
                assert await platform_sync.plan(_Run(env), conn, seen, {slot: "platform"}) == []
            assert not platform_sync.usable(book.platform.state, hub.keys[0]["cert"])
            assert len(hub.posts) == before

    asyncio.run(body())


class _Run:
    """The parts of a reconcile run that `platform_sync.plan` reads."""

    def __init__(self, env: Env) -> None:
        self.context = env.context
        self.book = book_for(env.context)
        self.sync = env.sync


def test_a_key_of_a_decertified_wrapper_is_dropped_and_never_sealed_again(rig: Rig) -> None:
    """ADR-470 section 3: a `CK` taken through the platform key ends with its wrapper's certification; the device takes
    the user's `CK` again only from a certified device's row and never seals the dropped one for a new epoch."""

    async def body() -> None:
        world = world_with_other()
        async with rig.env(world) as env:
            hub = KeyHub(env)
            hub.keys = [certificate(1, head(env))]
            hub.wraps = [key_wrap(1)]
            hub.cred = [cred_wrap("alice", OTHER)]
            await once(env)
            assert ("cred", pid("alice"), 1, "platform") in await held(env)
            rows = await env.rows("SELECT wrapped_by::text FROM runner.scope_key WHERE scope = 'cred'")
            assert rows == [(pid(OTHER),)]
            # the wrapper is decertified: its key is dropped, the hub's old row is refused, nothing is sealed for it
            world.platform.add("device_decertify", device=pid(OTHER))
            book = book_for(env.context)
            book.platform = verify_platform_log(world.platform.entries, v.sig_pk("root"))
            hub.keys = [certificate(1, 0), certificate(2, head(env))]
            hub.wraps = [key_wrap(1), key_wrap(2)]
            posts = len(hub.posts)
            await once(env)
            assert ("cred", pid("alice"), 1, "platform") not in await held(env)
            assert f"dropped user={pid('alice')} epoch=1 code=wrapper_decertified" in env.log()
            sealed = [w["user_id"] for post in hub.posts[posts:] for w in post["cred_wraps"]]
            assert pid("alice") not in sealed

    asyncio.run(body())


def test_a_key_of_a_wrapper_certified_again_is_dropped(rig: Rig) -> None:
    """ADR-470 section 3, ADR-471: the key belongs to the wrapper's certification; a wrapper decertified and certified
    again with new keys before the reader's next run never makes the key it sealed earlier valid again."""

    async def body() -> None:
        world = world_with_other()
        async with rig.env(world) as env:
            hub = KeyHub(env)
            hub.keys = [certificate(1, head(env))]
            hub.wraps = [key_wrap(1)]
            hub.cred = [cred_wrap("alice", OTHER)]
            await once(env)
            book = book_for(env.context)
            assert book.platform is not None
            seq = book.platform.state.devices[pid(OTHER)]
            rows = await env.rows("SELECT wrapped_by::text, wrapper_seq FROM runner.scope_key WHERE scope = 'cred'")
            assert rows == [(pid(OTHER), seq)]
            world.platform.add("device_decertify", device=pid(OTHER))
            again = v.secrets("sdev-again")
            world.platform.add("device_invite", invite_id=again.invite_id, pk_inv=again.pk_inv, expires=v.EXPIRES)
            world.platform.certify(OTHER, code_label="sdev-again", key_label="sdev-new")
            book.platform = verify_platform_log(world.platform.entries, v.sig_pk("root"))
            assert platform_sync.device_key(book.platform.state, pid(OTHER)) is not None
            await once(env)
            assert ("cred", pid("alice"), 1, "platform") not in await held(env)
            assert f"dropped user={pid('alice')} epoch=1 code=wrapper_decertified" in env.log()

    asyncio.run(body())


def test_only_a_key_of_its_own_source_is_sealed_for_a_new_epoch(rig: Rig) -> None:
    """ADR-470 section 3: a device seals only a `CK` it holds from a wrap or a package, never one it took through the
    platform key - so every sealed row's wrapper holds the key itself and a decertification reaches every copy."""

    async def body() -> None:
        world = world_with_other()
        async with rig.env(world) as env:
            hub = KeyHub(env)
            hub.keys = [certificate(1, head(env))]
            hub.wraps = [key_wrap(1)]
            hub.cred = [cred_wrap("alice", OTHER)]
            async with session(env.pool) as conn:
                await store_scope_key(conn, env.sync.storage_key, ("cred", pid("bob"), 1), ck("bob"), source="wrap")
            await once(env)
            assert ("cred", pid("alice"), 1, "platform") in await held(env)
            # another device is certified and decertified: epoch 2; the wrapper of alice's key stays certified
            third = v.secrets("xdev")
            world.platform.add("device_invite", invite_id=third.invite_id, pk_inv=third.pk_inv, expires=v.EXPIRES)
            world.platform.certify("xdev")
            world.platform.add("device_decertify", device=pid("xdev"))
            book = book_for(env.context)
            book.platform = verify_platform_log(world.platform.entries, v.sig_pk("root"))
            hub.keys = [certificate(1, 0), certificate(2, head(env))]
            hub.wraps = [key_wrap(1), key_wrap(2)]
            posts = len(hub.posts)
            await once(env)
            assert ("platform", platform_sync.SCOPE_ID, 2, "platform") in await held(env)
            sealed = [(w["user_id"], w["platform_epoch"]) for post in hub.posts[posts:] for w in post["cred_wraps"]]
            assert (pid("bob"), 2) in sealed
            assert all(user != pid("alice") for user, _epoch in sealed)
            assert ("cred", pid("alice"), 1, "platform") in await held(env)

    asyncio.run(body())


def test_a_former_agents_key_gives_its_slot_up_and_ends_with_the_bound(rig: Rig) -> None:
    """A `CK` a former agent of the user wrapped holds its slot only until a key of that epoch comes from another
    source, here a certified platform device's row; once the keys of other sources above it are dropped, it goes
    too."""

    async def body() -> None:
        world = world_with_other()
        async with rig.env(world) as env:
            hub = KeyHub(env)
            hub.keys = [certificate(1, head(env))]
            hub.wraps = [key_wrap(1)]
            hub.cred = [cred_wrap("alice", OTHER, cred_epoch=3)]
            await once(env)
            async with session(env.pool) as conn:
                for epoch in (1, 2):
                    slot = ("cred", pid("alice"), epoch)
                    await store_scope_key(conn, env.sync.storage_key, slot, bytes(32), source=FORMER_AGENT)
            hub.cred.append(cred_wrap("alice", OTHER, cred_epoch=1))
            await once(env)
            found = {(epoch, source) for _scope, user, epoch, source in await held(env) if user == pid("alice")}
            assert found == {(1, "platform"), (2, FORMER_AGENT), (3, "platform")}
            async with session(env.pool) as conn:
                assert await load_scope_key(conn, env.sync.storage_key, "cred", pid("alice"), 1) == ck("alice", 1)
            # the wrapper is decertified: its keys are dropped, the former agent's key above what is left with them
            world.platform.add("device_decertify", device=pid(OTHER))
            book = book_for(env.context)
            book.platform = verify_platform_log(world.platform.entries, v.sig_pk("root"))
            hub.keys = [certificate(1, 0), certificate(2, head(env))]
            hub.wraps = [key_wrap(1), key_wrap(2)]
            await once(env)
            assert all(user != pid("alice") for _scope, user, _epoch, _source in await held(env))

    asyncio.run(body())


def test_a_defect_never_halts_the_run(monkeypatch: pytest.MonkeyPatch) -> None:
    async def broken(_run: Any) -> int:
        raise RuntimeError("defect")

    monkeypatch.setattr(platform_sync, "sync", broken)
    log = io.StringIO()
    asyncio.run(platform_sync.step(SimpleNamespace(context=SimpleNamespace(log=log))))
    assert log.getvalue() == "runner.platform_key skipped error=RuntimeError\n"


def test_an_org_device_or_an_uncertified_device_does_nothing() -> None:
    class Book:
        org_device = True
        certified = True
        platform_state = None

    class Fake:
        book = Book()

    assert asyncio.run(platform_sync.sync(Fake())) == 0
    Fake.book.org_device = False
    assert asyncio.run(platform_sync.sync(Fake())) == 0


def test_malformed_items_and_the_page_bound(rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    async def body() -> None:
        async with rig.env(world_with_other()) as env:
            run = _Run(env)
            async with session(env.pool) as conn:
                items: list[Any] = [None, {"user_id": pid("bob"), "cred_epoch": "1", "platform_epoch": 1}]
                assert await platform_sync._take_cred_wraps(run, conn, items, platform_sync.Seen(), {}) == 0
                keys: list[Any] = [None, {"epoch": "1"}, {"epoch": 1}]
                assert await platform_sync._take_key_wraps(run, conn, keys, platform_sync.Seen(), {}) == 0
            # the run reads at most MAX_PAGES pages
            hub = KeyHub(env)
            hub.page = 1
            hub.keys = [certificate(1, head(env))]
            hub.wraps = [key_wrap(1)]
            hub.cred = [cred_wrap("alice", OTHER), cred_wrap("bob", OTHER)]
            monkeypatch.setattr(platform_sync, "MAX_PAGES", 1)
            # nothing beyond MAX_UPLOAD is even sealed
            monkeypatch.setattr(platform_sync, "MAX_UPLOAD", 0)
            async with session(env.pool) as conn:
                await store_scope_key(conn, env.sync.storage_key, ("cred", pid("bob"), 2), ck("bob", 2), source="wrap")
            await once(env)
            found = await held(env)
            assert len([row for row in found if row[0] == "cred" and row[3] == "platform"]) == 1
            assert hub.posts == []

    asyncio.run(body())


def test_helpers() -> None:
    state = verify_platform_log(world_with_other().platform.entries, v.sig_pk("root")).state
    assert platform_sync.device_key(state, pid("nobody")) is None
    assert platform_sync.device_key(state, pid(OTHER), kem=True) == b64u_decode(v.pub(OTHER)["kem"], 32)
    assert platform_sync.certificates(v.sig_pk("root"), [{"cert": {}, "sig": ""}]) == {}
    assert not platform_sync.usable(state, {"seq": state.seq + 1})
    # the epoch must be one more than the device decertifications of the log (none here): an epoch the root certified
    # again under a later head after a decertification never counts
    assert platform_sync.usable(state, {"epoch": 1, "seq": state.seq})
    assert not platform_sync.usable(state, {"epoch": 2, "seq": state.seq})
    book: Any = _Book(state)
    with pytest.raises(CryptoError):
        platform_sync.open_cred_wrap(book, secret(1), {**cred_wrap("bob", OTHER), "platform_epoch": None})


class _Book:
    def __init__(self, state: Any) -> None:
        self.platform_state = state
        self.logs: dict[str, Any] = {}


def test_a_record_of_a_certified_platform_device_verifies(rig: Rig) -> None:
    async def body() -> None:
        async with rig.env(world_with_other()) as env:
            await once(env)
            book = book_for(env.context)
            key = cache.author_key(env.context, book, pid("bob"), pid(OTHER))
            assert key == b64u_decode(v.sig_pk(OTHER), 32)
            # an owner that is no user of a verified log (an unknown ID) never gets a platform device as author
            with pytest.raises(cache.RecordRefused):
                cache.author_key(env.context, book, pid("nobody"), pid(OTHER))
            # never for an organization's records
            (org,) = book.logs
            with pytest.raises(cache.RecordRefused):
                cache.author_key(env.context, book, org, pid(OTHER))

    asyncio.run(body())


def test_an_organizations_key_is_sealed_for_the_platform_key(rig: Rig) -> None:
    """ADR-1892: the credential key of an organization whose verified log the device keeps is sealed for the platform
    key like a user's, so the central executor renews the organization's subscriptions (the hub takes it only from a
    platform device that is a member of the organization and hands it only to such devices)."""

    async def body() -> None:
        async with rig.env(world_with_other()) as env:
            hub = KeyHub(env)
            hub.keys = [certificate(1, head(env))]
            hub.wraps = [key_wrap(1)]
            org = pid("a/org")
            async with session(env.pool) as conn:
                await store_scope_key(conn, env.sync.storage_key, ("cred", org, 3), ck("org", 3), source="wrap")
            run = await once(env)
            assert run.halted is None, env.log()
            sealed = [(w["user_id"], w["cred_epoch"]) for post in hub.posts for w in post["cred_wraps"]]
            assert (org, 3) in sealed

    asyncio.run(body())


def test_a_record_of_an_organizations_platform_device_verifies(rig: Rig) -> None:
    """ADR-1892: a certified platform device that is a member of the organization writes its records (it holds the
    organization's key through the platform key); a certified one outside the organization does not."""

    async def body() -> None:
        world = world_with_other()
        (spec,) = list(world.orgs.values())
        seq = len(world.platform.entries) - 1  # the certification of OTHER, the newest platform entry
        spec.log.add("device_assign", spec.founder, device=pid(OTHER), wg=spec.default_wg, platform_seq=seq)
        async with rig.env(world) as env:
            await once(env)
            book = book_for(env.context)
            (org,) = book.logs
            assert cache.author_key(env.context, book, org, pid(OTHER)) == b64u_decode(v.sig_pk(OTHER), 32)

    asyncio.run(body())
