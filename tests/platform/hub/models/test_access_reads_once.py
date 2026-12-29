"""U-HUB-models (ADR-1191, pull request #1942): the access decision does the work behind its candidates once - the
limits and the newest readings of the organization's subscriptions are read once for the decision and its rows of "My
subscriptions" (`summary.shared_rows` with `held` and `readings`), `quotas.binding_window` judges each window once
with the same answer as before, the reset time of a window is parsed once and remembered (`quotas._reset`), and the
start job judges the second program's subscription logins as well (`verdict.warm`, `of_records` with `kinds`)."""

from __future__ import annotations

import secrets
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

import pytest

from agent_hub.crypto import credential as credential_format
from agent_hub.crypto.encoding import b64u_decode, canonical, format_time
from agent_hub.crypto.errors import CryptoError
from agent_hub.crypto.ids import uuid7
from agent_hub.db.pool import transaction
from agent_hub.http import timing
from agent_hub.models import access, candidate_rows, limits, quotas, verdict_key
from agent_hub.scheduler import settings
from agent_hub.scheduler.settings import AccessSettings
from agent_hub.subscriptions import summary, verdict
from agent_hub.subscriptions.shared import FIRST_PROGRAM, Shared, released_in
from agent_hub.subscriptions.store import FURTHER_READINGS, readings_of
from tests.platform.hub.models.support import Keys
from tests.platform.hub.models.test_access import T0, _decide, _further, _limit, _session, _settings
from tests.platform.hub.orgs.support import REGISTERED
from tests.platform.hub.usage.support import window


def _former_binding(windows: list[dict[str, Any]], now: datetime, *, fable: bool = False) -> dict[str, Any] | None:
    """`quotas.binding_window` before pull request #1942, unchanged: the reference."""
    counted = [item for item in windows if quotas._counted(item["window"], quotas.FABLE if fable else None)]
    found = max(counted, key=lambda item: (quotas._used_now(item, now), quotas._rank(item["window"])), default=None)
    return None if found is None else {**found, "used_percent": quotas._used_now(found, now)}


NOW = datetime(2026, 12, 21, 12, 0, tzinfo=T0.tzinfo)
LATER, EARLIER = format_time(NOW + timedelta(hours=2)), format_time(NOW - timedelta(minutes=1))
WINDOW_SETS = [
    [],
    [window("five_hour", 40, LATER)],
    [window("five_hour", 40, LATER), window("seven_day", 40, LATER)],  # a tie: the week binds
    [window("seven_day", 40, LATER), window("five_hour", 40, LATER)],
    [window("five_hour", 90, EARLIER), window("seven_day", 30, LATER)],  # a passed reset counts 0
    [window("five_hour", 90, None), window("seven_day", 95, None)],
    [window("five_hour", 10, LATER), window("weekly:Fable", 80, LATER), window("seven_day", 20, LATER)],
    [window("weekly:Fable", 50, LATER), window("seven_day", 50, LATER), window("five_hour", 50, LATER)],
    [window("weekly:claude-opus-4-8", 99, LATER), window("five_hour", 1, LATER)],
    [window("weekly:Fable", 70, EARLIER)],
]


@pytest.mark.parametrize("windows", WINDOW_SETS, ids=[str(index) for index in range(len(WINDOW_SETS))])
def test_the_binding_window_is_the_one_found_before(windows: list[dict[str, Any]]) -> None:
    for fable in (False, True):
        found = quotas.binding_window(windows, NOW, fable=fable)
        assert found == _former_binding(windows, NOW, fable=fable)
        assert found is None or found in [{**item, "used_percent": found["used_percent"]} for item in windows]


def test_a_reset_time_is_parsed_once_and_refused_as_before() -> None:
    quotas._reset.cache_clear()
    text = format_time(NOW + timedelta(hours=1))
    used = window("five_hour", 30, text)
    assert quotas._used_now(used, NOW) == 30
    assert quotas._used_now(used, NOW + timedelta(hours=2)) == 0
    assert quotas._reset.cache_info().hits == 1  # the second look took the moment found by the first
    assert quotas._used_now(window("five_hour", 30, None), NOW) == 30
    for wrong in ("2026-12-21 12:00", "2026-13-01T00:00:00.000Z"):
        with pytest.raises(CryptoError):
            quotas._used_now(window("five_hour", 30, wrong), NOW)
    with pytest.raises(CryptoError):  # not text: refused by `parse_time` directly, never remembered
        quotas._used_now({"window": "five_hour", "used_percent": 30, "resets_at": ["2026"]}, NOW)
    assert quotas._reset.cache_info().currsize == 1


def test_the_rows_with_the_reads_of_the_decision_are_the_rows_read_by_themselves(keys: Keys) -> None:
    reader = keys.bill.scene.reader.id
    found = [_further(keys, reader, used) for used in (10.0, 55.0, 100.0)]
    found.append(_further(keys, reader))  # never read
    now = keys.hub.clock()
    _limit(keys, found[1], limits.BLOCKED, _session(keys), at=now)  # a block of the record's current version
    with keys.hub.pool.connection() as connection:
        releases = released_in(connection, [keys.org], None, kinds=FIRST_PROGRAM)
        usable = [Shared.of(release) for release in releases]
        ids = [release.id for release in releases]
        held = limits.states(connection, [str(record) for record in ids], now)
        readings = readings_of(connection, ids)
        assert held  # the blocked one
        assert len(readings) == 3
        passed = summary.shared_rows(connection, usable, now, None, held=held, readings=readings)
        assert passed == summary.shared_rows(connection, usable, now, None)
        assert {row.key for row in passed} == set(found)


@pytest.mark.parametrize("prepared", [False, True], ids=["judged in the request", "prepared list"])
def test_a_decision_reads_the_limits_and_readings_of_the_subscriptions_once(
    keys: Keys, monkeypatch: pytest.MonkeyPatch, prepared: bool
) -> None:
    """The readings come from their own statement (`readings_of`) or, with the key of the stored verdicts, from the
    statement of the prepared list (`candidate_rows.READ`), never from both. Which one is the settings of the process
    (`scheduler.settings`), which an earlier test may have left bound: the test names them itself."""
    config = keys.hub.config
    key = verdict_key.derive(config.signing_key, config.hub_key_id) if prepared else None
    bound = AccessSettings(config.platform_root_key, config.model_catalog, config.features, key)
    monkeypatch.setattr(settings, "access", lambda: bound)
    _settings(keys, "subscription")
    reader = keys.bill.scene.reader.id
    for used in (10.0, 20.0, 30.0):
        _further(keys, reader, used)
    if prepared:
        _decide(keys, _session(keys), keys.hub.clock())  # builds the list, which the decision below only reads
    texts: list[str] = []
    original = timing.statement_done

    def recorded(query: Any, seconds: float, **kwargs: Any) -> None:
        if not kwargs.get("command"):
            texts.append(timing.shape_of(query).text)
        original(query, seconds, **kwargs)

    monkeypatch.setattr(timing, "statement_done", recorded)
    order = _decide(keys, _session(keys), keys.hub.clock())
    assert order is not None
    assert order.source == access.SHARED
    # the statement of `store.readings_of`, as its shape shows it: only its start, which is shorter than its columns
    shown = timing.shape_of(FURTHER_READINGS.format(where="credential_id = ANY(%s::uuid[])")).text
    readings = [text for text in texts if text == shown]
    lists = [text for text in texts if text == timing.shape_of(candidate_rows.READ).text]
    assert (len(readings), len(lists)) == ((0, 1) if prepared else (1, 0)), texts
    # the limits that hold for the same subscriptions (`limits.active`) serve their states and the session's marks
    held = [text for text in texts if text.startswith("SELECT l.access_key, l.kind, l.at")]
    assert len(held) == 1, texts


def _program_login(keys: Keys, owner: str) -> UUID:
    """A login of the second agent program (`openai_subscription`), sealed under the owner's `CK` epoch 1 and signed by
    the owner."""
    record = uuid7()
    fields = credential_format.new_header(
        id=record, owner=owner, kind="openai_subscription", version=1, epoch=1, author=owner, ts=format_time(T0)
    )
    sealed = credential_format.seal_credential(secrets.token_bytes(32), fields, b"{}", REGISTERED[owner].sig)
    keys.execute(
        "INSERT INTO hub.credential (id, owner_id, kind, version, epoch, header_text, ct, sig, updated_at, owner_kind,"
        " created_at, is_primary) VALUES (%s, %s, 'openai_subscription', 1, 1, %s, %s, %s, %s, 'user', %s, true)",
        record,
        owner,
        canonical(sealed["header"]).decode("ascii"),
        b64u_decode(str(sealed["ct"])),
        b64u_decode(str(sealed["sig"])),
        keys.hub.clock(),
        keys.hub.clock(),
    )
    return UUID(str(record))


def test_the_start_job_judges_the_logins_of_the_second_program_too(keys: Keys, monkeypatch: pytest.MonkeyPatch) -> None:
    reader = keys.bill.scene.reader.id
    first = UUID(_further(keys, reader))  # also writes the owner's epoch 1
    login = _program_login(keys, reader)
    with verdict._SIGNED_LOCK:
        verdict._SIGNED.clear()
    assert verdict.warm(lambda: transaction(keys.hub.pool), keys.hub.config.platform_root_key) == 2
    made: list[int] = []
    original = verdict.verify_stored

    def counted(header: Any, ct: bytes, sig: bytes, key: bytes) -> dict[str, object]:
        made.append(1)
        return original(header, ct, sig, key)

    monkeypatch.setattr(verdict, "verify_stored", counted)
    pairs = [(first, UUID(reader)), (login, UUID(reader))]
    with keys.hub.pool.connection() as connection:
        # every other reader asks for the first program's subscriptions only, as before
        assert verdict.of_records(connection, pairs, None) == {first: verdict.VERIFIED, login: verdict.UNVERIFIABLE}
        both = verdict.of_records(connection, pairs, None, kinds=verdict.KINDS)
        assert both == {first: verdict.VERIFIED, login: verdict.VERIFIED}
        # the verdict of the program's row of "My subscriptions" (`summary.program_rows`) checks no signature again
        assert verdict._identities(connection, [], verdict.KINDS) == {}  # nothing asked: no statement
        identity = verdict._identities(connection, [login], verdict.KINDS)[login]
        assert verdict.verdicts(connection, UUID(reader), [identity], None) == {login: verdict.VERIFIED}
    assert made == []
