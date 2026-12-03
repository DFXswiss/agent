"""U-RUN-skills: the skill source settings of a device (ADR-433 section 1; `agent_runner.skills.settings`,
`agent_runner.skills.consumers`).

The newest verified `settings.skills` event per organization and target is kept as received; a session uses the
workgroup's override when it names a source, else the organization's source, else none; a stored event that no longer
opens or parses is `Unreadable`, never "no source". The inbox consumer refuses an event whose target is outside the
contract and keeps every other one, also one whose body is outside the contract (audited: it is unreadable at the
start, the older setting does not stay in force) and one this device cannot open (an epoch before its assignment).
"""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from types import SimpleNamespace
from typing import Any

import psycopg
import pytest

from agent_runner.skills import consumers, settings
from agent_runner.skills.manifest import Source
from agent_runner.skills.settings import Setting, Unreadable

ORG = "01a23652-0000-7000-8000-000000000001"
WG = "01a23652-0000-7000-8000-000000000002"
OTHER_WG = "01a23652-0000-7000-8000-000000000003"
SOURCE = {"repo": "example-org/team-skills", "ref": "main", "manifest": "skills.json"}
OVERRIDE = {"repo": "example-org/wg-skills", "ref": "a" * 40, "manifest": "s/skills.json"}


def event_id(n: int) -> str:
    return f"01a23652-0000-7000-8000-{n:012d}"


async def opened(
    _conn: object, _key: bytes, org: str, sealed: Mapping[str, Any], sig: str, *, scope: str = "wg"
) -> dict[str, Any] | None:
    """`open_stored` of the test: the body travels in the sealed form; `sig` "bad" does not open."""
    assert (org, scope) == (ORG, "org")
    return None if sig == "bad" else dict(sealed["body"])


def run(dsn: str, work: Any, monkeypatch: pytest.MonkeyPatch) -> Any:
    monkeypatch.setattr(settings, "open_stored", opened)

    async def main() -> Any:
        async with await psycopg.AsyncConnection.connect(dsn, autocommit=True) as conn:
            return await work(conn)

    return asyncio.run(main())


async def keep(conn: Any, target: str, n: int, body: object, sig: str = "sig") -> bool:
    return await settings.keep(
        conn, org_id=ORG, target_id=target, event_id=event_id(n), scope_seq=n, author_sig=sig, sealed={"body": body}
    )


def test_the_override_wins_and_none_means_no_source(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    async def work(conn: Any) -> None:
        assert await settings.load(conn, b"k", ORG, WG) is None
        assert await keep(conn, ORG, 5, {"source": SOURCE})
        expected = Setting("org", event_id(5), Source(**SOURCE))
        assert await settings.load(conn, b"k", ORG, WG) == expected
        assert await keep(conn, WG, 6, {"source": OVERRIDE})
        assert await settings.load(conn, b"k", ORG, WG) == Setting("wg", event_id(6), Source(**OVERRIDE))
        assert await settings.load(conn, b"k", ORG, OTHER_WG) == expected
        assert not await keep(conn, WG, 4, {"source": None})  # older than the stored one: kept as it is
        assert await keep(conn, WG, 7, {"source": None})  # removes only the override
        assert await settings.load(conn, b"k", ORG, WG) == expected
        assert await keep(conn, ORG, 8, {"source": None})
        assert await settings.load(conn, b"k", ORG, WG) is None

    run(store_dsn, work, monkeypatch)


@pytest.mark.parametrize(("body", "sig"), [({"source": {"repo": "x"}}, "sig"), ({"source": SOURCE}, "bad")])
def test_a_stored_event_that_does_not_open_or_parse_is_unreadable(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch, body: object, sig: str
) -> None:
    async def work(conn: Any) -> None:
        await keep(conn, ORG, 3, body, sig)
        assert await settings.load(conn, b"k", ORG, WG) == Unreadable("org", event_id(3))

    run(store_dsn, work, monkeypatch)


def verified(body: object, ref: object = ORG, opened: bool = True, lh: object = 0) -> Any:
    return SimpleNamespace(
        org_id=ORG,
        header={"ref": ref, "lh": lh},
        body=body,
        event_id=event_id(9),
        scope_seq=9,
        sealed={"body": body},
        opened=opened,
    )


REJECTED = ("reject", ("setting", "settings_invalid"))


@pytest.mark.parametrize(
    ("body", "ref", "opened", "expected"),
    [
        ({"source": SOURCE}, ORG, True, [("keep", ORG)]),
        ({"source": None}, WG, True, [("keep", WG)]),
        # the newest setting of its target, outside the contract: audited and kept, so it is unreadable at the start
        ({"source": "x"}, ORG, True, [REJECTED, ("keep", ORG)]),
        ({"source": SOURCE}, "", True, [REJECTED]),
        ({"source": SOURCE}, None, True, [REJECTED]),
        ({"source": "x"}, "not-a-uuid", True, [REJECTED]),
        # a UUID that is no workgroup of the organization in the verified log at `lh` (a foreign or later one)
        ({"source": SOURCE}, OTHER_WG, True, [REJECTED]),
        # an event of an epoch this device holds no key of (assigned after a key rotation): kept as it came, unopened
        ({}, ORG, False, [("keep", ORG)]),
        ({}, "not-a-uuid", False, [REJECTED]),
    ],
)
def test_the_consumer_keeps_every_event_of_a_valid_target_and_audits_a_body_outside_the_contract(
    monkeypatch: pytest.MonkeyPatch, body: object, ref: object, opened: bool, expected: list[tuple[str, object]]
) -> None:
    calls: list[tuple[str, object]] = []

    async def keep_event(_conn: object, **values: object) -> bool:
        calls.append(("keep", values["target_id"]))
        return True

    async def reject(_context: object, _conn: object, _event: object, source: str, code: str) -> None:
        calls.append(("reject", (source, code)))

    monkeypatch.setattr(settings, "keep", keep_event)
    monkeypatch.setattr(consumers, "_reject", reject)
    monkeypatch.setattr(consumers, "_author_sig", lambda _context, _event: "sig")
    monkeypatch.setattr(consumers, "book_for", lambda _context: BOOK)
    asyncio.run(consumers.keep_skills(object(), object(), verified(body, ref, opened)))  # type: ignore[arg-type]
    assert calls == expected
    consumer = consumers.CONSUMERS[0]
    assert (consumer.kinds, consumer.unopened) == (frozenset({"settings.skills"}), consumers.keep_skills)


BOOK = SimpleNamespace(
    log=lambda org: SimpleNamespace(states=[SimpleNamespace(workgroups={WG: None})]) if org == ORG else None
)


@pytest.mark.parametrize("lh", [None, "0", -1, 1, True])
def test_a_target_is_known_only_by_the_verified_log_at_lh(monkeypatch: pytest.MonkeyPatch, lh: object) -> None:
    monkeypatch.setattr(consumers, "book_for", lambda _context: BOOK)
    assert consumers._known(object(), verified({}, WG, lh=0), WG)
    assert not consumers._known(object(), verified({}, WG, lh=lh), WG)
    other_org = SimpleNamespace(org_id=OTHER_WG, header={"lh": 0})
    assert not consumers._known(object(), other_org, OTHER_WG)  # type: ignore[arg-type]
