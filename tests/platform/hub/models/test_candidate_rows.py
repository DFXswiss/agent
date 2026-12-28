"""U-HUB-models (ADR-1963): the prepared candidate lists of the access decision (`agent_hub.models.candidate_rows`), the
MAC key of the stored verdicts (`agent_hub.models.verdict_key`) and what the decision takes from them
(`agent_hub.models.access`).

Every test runs on the real schema with records sealed and signed as the credential routes store them: a row that holds
gives its verdict without a signature check; a row whose record, use, basis, key or MAC moved is judged again and
written again; a forged verdict is never taken; the release set follows the rule; nothing received is changed."""

from __future__ import annotations

import dataclasses
import hashlib
import hmac
import logging
from collections.abc import Iterator
from typing import Any
from uuid import UUID

import pytest

from agent_hub.credentials import records as records_module
from agent_hub.crypto.encoding import P, b64u_encode, format_time
from agent_hub.crypto.ids import uuid7
from agent_hub.crypto.kdf import hkdf
from agent_hub.db.pool import transaction
from agent_hub.device.features import PROGRAM_PERSONAL, PROGRAM_RECORDS
from agent_hub.models import access, candidate_rows, jobs, verdict_key
from agent_hub.models.verdict_key import VerdictKey
from agent_hub.orgs.logs import platform_state
from agent_hub.scheduler import settings
from agent_hub.subscriptions import shared, store, summary, verdict
from tests.platform.hub.models.candidate_support import PROGRAM, ended, key_of, owners, programs, seed, seeded
from tests.platform.hub.models.support import Keys
from tests.platform.hub.models.test_subscription_summary_org import _platform as platform_log
from tests.platform.hub.orgs.support import PlatformLog, insert_platform_entries

KINDS = ("claude_subscription", PROGRAM)
"""The kinds of a subscription of an organization: the first and the second agent program's."""
ORG_ROWS = "SELECT credential_id, verdict, mac, key_id FROM hub.access_candidate WHERE org_id = %s AND platform = %s"
RECEIVED = (
    "SELECT (SELECT md5(string_agg(c.id::text || c.version || encode(c.ct, 'hex') || encode(c.sig, 'hex'), ','"
    " ORDER BY c.id)) FROM hub.credential c), (SELECT md5(string_agg(u.credential_id::text || u.orgs::text, ','"
    " ORDER BY u.credential_id)) FROM hub.subscription_use u), (SELECT md5(string_agg(q.credential_id::text ||"
    " q.windows::text, ',' ORDER BY q.credential_id)) FROM hub.subscription_quota q)"
)
"""A fingerprint of the received records, uses and readings: no read changes them."""


@pytest.fixture(autouse=True)
def bound(keys: Keys) -> Iterator[None]:
    settings.bind(keys.hub.config)
    yield
    settings.unbind()


class Counted:
    """Counts the verdicts judged (`verdict.judged`) and the release statements run (`released_in`)."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.verdicts = 0
        self.releases = 0
        real_judged, real_released = verdict.judged, shared.released_in

        def judged(*args: Any, **kwargs: Any) -> Any:
            self.verdicts += 1
            return real_judged(*args, **kwargs)

        def released(*args: Any, **kwargs: Any) -> Any:
            self.releases += 1
            return real_released(*args, **kwargs)

        monkeypatch.setattr(verdict, "judged", judged)
        monkeypatch.setattr(candidate_rows, "released_in", released)

    def reset(self) -> tuple[int, int]:
        found = (self.verdicts, self.releases)
        self.verdicts = self.releases = 0
        return found


def _read(keys: Keys, key: VerdictKey | None = None, platform: Any = None) -> candidate_rows.Prepared:
    with transaction(keys.hub.pool) as connection:
        return candidate_rows.read(connection, UUID(keys.org), platform, keys.hub.clock(), key or key_of(keys))


def _verdicts(found: candidate_rows.Prepared) -> dict[UUID, str]:
    """The verdict of every subscription of the list, of either agent program."""
    return {
        **dict(zip([release.id for release in found.releases], found.verdicts, strict=True)),
        **{program.id: program.verdict for program in found.programs},
    }


def _current(keys: Keys, platform: Any = None) -> candidate_rows.Prepared:
    with transaction(keys.hub.pool) as connection:
        return candidate_rows.current(connection, UUID(keys.org), platform)


def _rows(keys: Keys, platform: bool = False) -> dict[UUID, tuple[Any, ...]]:
    return {row[0]: row[1:] for row in keys.rows(ORG_ROWS, keys.org, platform)}


# --- the key and the MAC ---


def test_the_key_is_hkdf_of_the_signing_seed_under_its_label_and_derived_once() -> None:
    seed_hex = "11" * 32
    found = verdict_key.derive(seed_hex, "hub-1")
    assert verdict_key.LABEL == b"agent.dfx.swiss/v1/access-verdict-mac" == P + b"access-verdict-mac"
    assert found == VerdictKey(hkdf(bytes.fromhex(seed_hex), verdict_key.LABEL), "hub-1")
    assert verdict_key.derive(seed_hex, "hub-1") is found
    assert verdict_key.derive("22" * 32, "hub-1").secret != found.secret
    assert "secret" not in repr(found)


def test_bind_keeps_the_key_of_the_configuration(keys: Keys) -> None:
    config = keys.hub.config
    bound_settings = settings.access()
    assert bound_settings is not None
    assert bound_settings.verdict_key == verdict_key.derive(config.signing_key, config.hub_key_id)
    assert bound_settings.verdict_key.key_id == config.hub_key_id


def test_the_mac_binds_every_part_with_its_length() -> None:
    key = VerdictKey(b"k" * 32, "hub-1")
    record, owner = UUID(uuid7()), UUID(uuid7())
    parts: list[Any] = [key, False, record, owner, "verified", b"d" * 32, b"a" * 32, b"b" * 32]
    found = candidate_rows.mac_of(*parts)
    message = b"".join(
        len(part).to_bytes(8, "big") + part
        for part in (b"hub-1", b"0", record.bytes, owner.bytes, b"verified", b"d" * 32, b"a" * 32, b"b" * 32)
    )
    assert found == hmac.new(b"k" * 32, message, hashlib.sha256).digest()
    changed = [
        VerdictKey(b"k" * 32, "hub-2"),
        True,
        UUID(uuid7()),
        UUID(uuid7()),
        "unverifiable",
        b"e" * 32,
        b"",
        b"c" * 32,
    ]
    for index, value in enumerate(changed):
        other = list(parts)
        other[index] = value
        assert candidate_rows.mac_of(*other) != found, index
    assert candidate_rows.mac_of(VerdictKey(b"j" * 32, "hub-1"), *parts[1:]) != found
    # the length prefix keeps a moved boundary between two parts apart
    assert candidate_rows.mac_of(key, False, record, owner, "verified", b"d" * 32, b"a" * 31, b"a" + b"b" * 32) != found


# --- reading a list ---


@pytest.mark.parametrize("kind", KINDS)
def test_without_the_key_every_candidate_is_judged_in_the_request_and_nothing_is_written(keys: Keys, kind: str) -> None:
    records = seeded(keys, kind, 4)
    with transaction(keys.hub.pool) as connection:
        found = candidate_rows.read(connection, UUID(keys.org), None, keys.hub.clock(), None)
    assert found == _current(keys)
    assert _verdicts(found) == dict.fromkeys(records, verdict.VERIFIED)
    assert set(found.readings) == set(records)
    assert keys.rows("SELECT count(*) FROM hub.access_candidate")[0][0] == 0
    assert keys.rows("SELECT count(*) FROM hub.access_candidate_list")[0][0] == 0


@pytest.mark.parametrize("kind", KINDS)
def test_the_first_read_builds_the_rows_and_the_next_takes_them_without_a_check(
    keys: Keys, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    records = seeded(keys, kind, 6)
    counted = Counted(monkeypatch)
    received = keys.rows(RECEIVED)
    first = _read(keys)
    assert counted.reset() == (6, 1)
    assert first == _current(keys)
    assert set(_rows(keys)) == set(records)
    assert all(row[0] == verdict.VERIFIED and row[2] == keys.hub.config.hub_key_id for row in _rows(keys).values())
    [(log_seq, uses)] = keys.rows(
        "SELECT log_seq, uses FROM hub.access_candidate_list WHERE org_id = %s AND NOT platform", keys.org
    )
    assert (log_seq, uses) == (keys.rows("SELECT log_head_seq FROM hub.org WHERE id = %s", keys.org)[0][0], 6)
    counted.reset()
    second = _read(keys)
    assert counted.reset() == (0, 0)
    assert second == first
    # the order of the rule: newest change first, then ID descending
    assert [release.id for release in second.releases] == [release.id for release in _current(keys).releases]
    assert keys.rows(RECEIVED) == received


def test_readings_and_need_marks_are_read_live_with_the_rows(keys: Keys, monkeypatch: pytest.MonkeyPatch) -> None:
    records = seed(keys, owners(keys, 1), 3)
    _read(keys)
    counted = Counted(monkeypatch)
    now = keys.hub.clock()
    keys.execute(
        "UPDATE hub.subscription_quota SET windows = '[]'::jsonb, fetched_at = %s WHERE credential_id = %s",
        now,
        records[0],
    )
    keys.execute(
        "INSERT INTO hub.subscription_need (credential_id, owner_id, cause, fetched_at, since, device_id)"
        " SELECT id, owner_id, 'token_expired', %s, %s, %s FROM hub.credential WHERE id = %s",
        now,
        now,
        keys.device.id,
        records[1],
    )
    keys.execute("DELETE FROM hub.subscription_quota WHERE credential_id = %s", records[2])
    found = _read(keys)
    assert counted.reset() == (0, 0)
    assert found.readings[records[0]]["windows"] == []
    assert records[2] not in found.readings
    assert found.stale == {str(records[1])}
    assert found == _current(keys)


@pytest.mark.parametrize(
    "change",
    [
        "UPDATE hub.access_candidate SET mac = sha256(mac) WHERE credential_id = %(record)s",
        "UPDATE hub.access_candidate SET verdict = 'unverifiable' WHERE credential_id = %(record)s",
        "UPDATE hub.access_candidate SET author_key = sha256(author_key) WHERE credential_id = %(record)s",
        "UPDATE hub.access_candidate SET key_id = 'other-key' WHERE credential_id = %(record)s",
        "UPDATE hub.access_candidate SET record_version = 7 WHERE credential_id = %(record)s",
        "UPDATE hub.access_candidate SET owner_id = %(stranger)s WHERE credential_id = %(record)s",
    ],
    ids=["mac", "verdict", "author key", "key id", "version", "owner"],
)
@pytest.mark.parametrize("kind", KINDS)
def test_a_changed_row_is_ignored_judged_again_and_written_again(
    keys: Keys, monkeypatch: pytest.MonkeyPatch, change: str, kind: str
) -> None:
    records = seeded(keys, kind, 4)
    first = _read(keys)
    built = _rows(keys)
    with keys.hub.pool.connection() as connection:
        connection.execute(change, {"record": records[1], "stranger": uuid7()})
    counted = Counted(monkeypatch)
    again = _read(keys)
    assert counted.reset() == (1, 1)
    assert again == first
    assert _rows(keys) == built


@pytest.mark.parametrize("kind", KINDS)
def test_a_forged_verdict_is_never_taken(keys: Keys, monkeypatch: pytest.MonkeyPatch, kind: str) -> None:
    """A record signed by nobody the owner trusts is `unverifiable`; a database writer who marks its row `verified`
    with any MAC it can make (no key) has it judged again, and it stays `unverifiable`."""
    [forged] = seeded(keys, kind, 1, forged=True)
    assert _verdicts(_read(keys)) == {forged: verdict.UNVERIFIABLE}
    [(row_verdict, mac)] = keys.rows("SELECT verdict, mac FROM hub.access_candidate WHERE credential_id = %s", forged)
    assert row_verdict == verdict.UNVERIFIABLE
    with keys.hub.pool.connection() as connection:
        connection.execute(
            "UPDATE hub.access_candidate SET verdict = 'verified', mac = %s WHERE credential_id = %s",
            (hmac.new(b"guessed", bytes(mac), hashlib.sha256).digest(), forged),
        )
    counted = Counted(monkeypatch)
    assert _verdicts(_read(keys)) == {forged: verdict.UNVERIFIABLE}
    assert counted.reset() == (1, 1)
    assert keys.rows("SELECT verdict FROM hub.access_candidate WHERE credential_id = %s", forged) == [
        (verdict.UNVERIFIABLE,)
    ]


@pytest.mark.parametrize(
    ("change", "expected"),
    [
        ("UPDATE hub.credential SET sig = sha256(sig) || sha256(sig) WHERE id = %(record)s", verdict.UNVERIFIABLE),
        ("UPDATE hub.credential SET ct = ct || '\\x00'::bytea WHERE id = %(record)s", verdict.UNVERIFIABLE),
        # the header is read as JSON: a space changes the bytes, not what is signed
        ("UPDATE hub.credential SET header_text = header_text || ' ' WHERE id = %(record)s", verdict.VERIFIED),
    ],
    ids=["signature", "ciphertext", "header"],
)
@pytest.mark.parametrize("kind", KINDS)
def test_changed_record_bytes_under_the_same_version_are_judged_again(
    keys: Keys, monkeypatch: pytest.MonkeyPatch, change: str, expected: str, kind: str
) -> None:
    """The digest of the stored bytes is in the MAC: bytes changed behind the hub's back, version and time unchanged,
    are checked again through the current path."""
    records = seeded(keys, kind, 3)
    _read(keys)
    with keys.hub.pool.connection() as connection:
        connection.execute(change, {"record": records[0]})
    counted = Counted(monkeypatch)
    found = _read(keys)
    assert counted.reset() == (1, 1)
    assert _verdicts(found)[records[0]] == expected
    assert found == _current(keys)


@pytest.mark.parametrize(
    "change",
    [
        "INSERT INTO hub.scope_epoch (scope, scope_id, epoch, created_at) VALUES ('cred', %(owner)s, 2, now())",
        "UPDATE hub.org SET log_head_hash = log_head_hash || 'x' WHERE id = %(org)s",
        "UPDATE hub.user_identity SET sig_pub = sha256(sig_pub) WHERE user_id = %(owner)s",
    ],
    ids=["epoch", "membership log", "identity key"],
)
def test_a_moved_basis_judges_the_owner_s_records_again(
    keys: Keys, monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    holders = owners(keys, 2)
    seed(keys, holders, 4)
    _read(keys)
    built = _rows(keys)
    with keys.hub.pool.connection() as connection:
        connection.execute(change, {"owner": holders[1], "org": keys.org})
    counted = Counted(monkeypatch)
    _read(keys)
    verdicts, releases = counted.reset()
    assert releases == 1
    # the owner's two records, or every record when the organization's log moved (the list's version as well)
    assert verdicts in (2, 4)
    assert set(_rows(keys)) == set(built)


@pytest.mark.parametrize("kind", KINDS)
def test_a_rotated_key_judges_every_row_again_under_the_new_key(
    keys: Keys, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    seeded(keys, kind, 3)
    _read(keys)
    rotated = VerdictKey(b"r" * 32, "rotated-1")
    counted = Counted(monkeypatch)
    found = _read(keys, rotated)
    assert counted.reset() == (3, 1)
    assert {row[2] for row in _rows(keys).values()} == {"rotated-1"}
    assert _read(keys, rotated) == found
    assert counted.reset() == (0, 0)


@pytest.mark.parametrize("kind", KINDS)
def test_a_release_that_ends_removes_its_row_and_a_new_one_is_added(
    keys: Keys, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    records = seeded(keys, kind, 3)
    _read(keys)
    ended(keys, records[0])
    counted = Counted(monkeypatch)
    found = _read(keys)
    assert counted.reset() == (0, 1)
    assert set(_rows(keys)) == set(records[1:]) == set(_verdicts(found))
    [added] = seeded(keys, kind, 1)
    found = _read(keys)
    assert counted.reset() == (1, 1)
    assert added in _verdicts(found)
    assert found == _current(keys)
    # the ended release's record and reading stay: only the derived row went
    assert keys.rows("SELECT count(*) FROM hub.credential WHERE id = %s", records[0]) == [(1,)]
    assert keys.rows("SELECT count(*) FROM hub.subscription_quota WHERE credential_id = %s", records[0]) == [(1,)]


@pytest.mark.parametrize("kind", KINDS)
def test_every_release_of_the_list_names_the_kind_of_its_record(
    keys: Keys, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    """For both programs, when the record is judged and when its stored row holds."""
    records = seeded(keys, kind, 2)
    judge, hold = candidate_rows._judge, candidate_rows._held_rows
    judged: dict[UUID, str] = {}
    held: dict[UUID, str] = {}

    def judging(*args: Any, **kwargs: Any) -> Any:
        found = judge(*args, **kwargs)
        judged.update({record: release.kind for record, (release, *_) in found[0].items()})
        return found

    def holding(*args: Any, **kwargs: Any) -> Any:
        found = hold(*args, **kwargs)
        held.update({record: release.kind for record, (release, *_) in found.items()})
        return found

    monkeypatch.setattr(candidate_rows, "_judge", judging)
    monkeypatch.setattr(candidate_rows, "_held_rows", holding)
    _read(keys)
    assert (judged, held) == (dict.fromkeys(records, kind), {})
    _read(keys)
    assert held == dict.fromkeys(records, kind)


def test_a_record_the_owner_does_not_hold_is_unverifiable_and_gets_no_row(keys: Keys) -> None:
    holders = owners(keys, 2)
    records = seed(keys, holders, 2)
    release = shared.Release(records[0], UUID(holders[1]), shared.FIRST_PROGRAM[0], (keys.org,), ())
    with transaction(keys.hub.pool) as connection:
        found = candidate_rows._judge(
            connection, UUID(keys.org), [release], platform=None, key=key_of(keys), now=keys.hub.clock()
        )
    assert found == ({records[0]: (release, verdict.UNVERIFIABLE, None)}, set())
    assert _rows(keys) == {}


def test_a_row_is_not_written_when_the_owner_s_basis_moved_while_it_was_judged(
    keys: Keys, monkeypatch: pytest.MonkeyPatch
) -> None:
    holders = owners(keys, 1)
    seed(keys, holders, 2)
    real = verdict.judged

    def moving(*args: Any, **kwargs: Any) -> Any:
        keys.execute(
            "INSERT INTO hub.scope_epoch (scope, scope_id, epoch, created_at) VALUES ('cred', %s, 9, now())"
            " ON CONFLICT DO NOTHING",
            holders[0],
        )
        return real(*args, **kwargs)

    monkeypatch.setattr(verdict, "judged", moving)
    found = _read(keys)
    assert found.verdicts == [verdict.VERIFIED] * 2
    assert _rows(keys) == {}
    # no row of the set holds: the list is not written, so the next read judges the set again - never an empty list
    assert keys.rows("SELECT count(*) FROM hub.access_candidate_list") == [(0,)]
    monkeypatch.setattr(verdict, "judged", real)
    again = _read(keys)
    assert again == _current(keys)
    assert [release.id for release in again.releases] == [release.id for release in found.releases]
    assert len(_rows(keys)) == 2
    assert _read(keys) == _current(keys)


def test_the_platform_mode_has_rows_of_its_own_and_writes_only_at_the_platform_head(keys: Keys) -> None:
    """With the verified platform state the operator's pool reaches the organization: a record its operator owner puts
    into the pool is a release of this mode only, with its own rows; a state that is not the one at the platform log's
    head writes nothing."""
    holders = owners(keys, 1)
    records = seed(keys, holders, 2)
    keys.execute("UPDATE hub.subscription_use SET pool = true, orgs = '[]'::jsonb WHERE credential_id = %s", records[0])
    state = platform_log(keys, operators=(holders[0],), granted=True)
    assert state is not None
    found = _read(keys, platform=state)
    assert found == _current(keys, state)
    assert {release.id: release.pooled for release in found.releases} == {records[0]: (keys.org,), records[1]: ()}
    assert set(_rows(keys, platform=True)) == set(records)
    plain = _read(keys)
    assert [release.id for release in plain.releases] == [records[1]] == list(_rows(keys))
    counted_before = _rows(keys, platform=True)
    assert _read(keys, platform=state) == found
    assert _rows(keys, platform=True) == counted_before
    keys.execute("DELETE FROM hub.access_candidate WHERE platform")
    keys.execute("DELETE FROM hub.access_candidate_list WHERE platform")
    older = dataclasses.replace(state, head="not-the-head")
    assert _read(keys, platform=older).verdicts == found.verdicts
    assert _rows(keys, platform=True) == {}
    # the list stays unwritten: the next read with the state at the head judges the set again and gives all of it
    assert keys.rows("SELECT count(*) FROM hub.access_candidate_list WHERE platform") == [(0,)]
    assert _read(keys, platform=state) == _current(keys, state)
    assert set(_rows(keys, platform=True)) == set(records)
    assert _read(keys, platform=state) == _current(keys, state)


# --- the rebuilds ---


@pytest.mark.parametrize("kind", KINDS)
def test_rebuild_record_builds_the_lists_its_record_reaches(
    keys: Keys, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    records = seeded(keys, kind, 3)
    _read(keys)
    keys.execute(
        "UPDATE hub.credential SET version = 2, updated_at = updated_at + interval '1 second' WHERE id = %s", records[0]
    )
    counted = Counted(monkeypatch)
    with transaction(keys.hub.pool) as connection:
        assert candidate_rows.rebuild_record(connection, records[0], keys.hub.clock()) == 1
    assert counted.reset() == (1, 1)
    _read(keys)
    assert counted.reset() == (0, 0)
    platform_log(keys, operators=(), granted=False)
    with transaction(keys.hub.pool) as connection:
        assert candidate_rows.rebuild_record(connection, records[0], keys.hub.clock()) == 1
        # a list of the platform mode the record reaches is built as well, with the verified state
        candidate_rows.read(
            connection,
            UUID(keys.org),
            platform_state(connection, keys.hub.config.platform_root_key),
            keys.hub.clock(),
            key_of(keys),
        )
        assert candidate_rows.rebuild_record(connection, records[0], keys.hub.clock()) == 2
    settings.unbind()
    with transaction(keys.hub.pool) as connection:
        assert candidate_rows.rebuild_record(connection, records[0], keys.hub.clock()) == 0


def test_a_new_subscription_of_the_second_program_reaches_the_list_of_its_organization(keys: Keys) -> None:
    """`OF_RECORD`: a list built before the organization held the record has no row of it; the use the database writes
    with the record names the organization, so the write builds its list, and no other."""
    seed(keys, owners(keys, 1), 1)
    _read(keys)
    [record] = programs(keys, 1)
    with transaction(keys.hub.pool) as connection:
        assert candidate_rows.rebuild_record(connection, record, keys.hub.clock()) == 1
    assert record in _rows(keys)
    found = _read(keys)
    assert (len(found.releases), [(held.id, held.family, held.primary) for held in found.programs]) == (
        1,
        [(record, "openai", True)],
    )


@pytest.mark.parametrize("kind", KINDS)
def test_the_job_builds_both_modes_of_every_named_organization_and_logs_a_failure(
    keys: Keys, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, kind: str
) -> None:
    seeded(keys, kind, 2)
    # without a platform log the mode with the verified platform state has nothing to build
    assert jobs.candidate_rows_pass(keys.hub) == 1
    assert _rows(keys, platform=True) == {}
    platform_log(keys, operators=(), granted=False)
    assert jobs.candidate_rows_pass(keys.hub) == 2
    assert len(_rows(keys)) == 2
    assert len(_rows(keys, platform=True)) == 2
    real = candidate_rows.read

    def failing(connection: Any, org: UUID, platform: Any, now: Any, key: Any) -> Any:
        if platform is not None:
            raise RuntimeError("boom")
        return real(connection, org, platform, now, key)

    monkeypatch.setattr(candidate_rows, "read", failing)
    caplog.set_level(logging.WARNING, logger="agent_hub.models")
    assert jobs.candidate_rows_pass(keys.hub) == 1
    assert f"access.candidate_rows org_failed org={keys.org} error=RuntimeError" in caplog.text
    assert "boom" not in caplog.text
    [job] = [found for found in jobs.JOBS if found.name == "access.candidate_rows"]
    # its first pass runs at start, before the first request (`at_start`); the loop's next one a minute later
    assert (job.interval_seconds, job.initial_delay_seconds, job.at_start) == (60.0, 60.0, True)


@pytest.mark.parametrize("page", [1, 2, candidate_rows.PAGE])
def test_the_job_finds_every_list_and_named_organization_page_by_page(
    keys: Keys, monkeypatch: pytest.MonkeyPatch, page: int
) -> None:
    seed(keys, owners(keys, 2), 3)
    other = uuid7()
    with transaction(keys.hub.pool) as connection:
        # an entry that is no UUID and one of an organization that does not exist name none
        connection.execute(
            "UPDATE hub.subscription_use SET orgs = orgs || %s::jsonb",
            (f'["not-a-uuid", "{other}"]',),
        )
    org = UUID(str(keys.org))
    monkeypatch.setattr(candidate_rows, "PAGE", page)
    with keys.hub.pool.connection() as connection:
        assert candidate_rows.known(connection) == [(org, False), (org, True)]
    # a list of an organization no use names any more is still found
    jobs.candidate_rows_pass(keys.hub)
    with transaction(keys.hub.pool) as connection:
        connection.execute("UPDATE hub.subscription_use SET orgs = '[]'::jsonb, pool = true")
    with keys.hub.pool.connection() as connection:
        assert candidate_rows.known(connection) == [(org, False)]


# --- what the decision takes from them ---


def test_the_job_finds_an_organization_that_holds_only_the_second_program(
    keys: Keys, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The use the database writes with the record names it (`USES_NEXT`), as one of the first program does."""
    [record] = programs(keys, 1)
    monkeypatch.setattr(candidate_rows, "PAGE", 1)
    org = UUID(str(keys.org))
    with keys.hub.pool.connection() as connection:
        assert candidate_rows.known(connection) == [(org, False), (org, True)]
    ended(keys, record)
    with keys.hub.pool.connection() as connection:
        assert candidate_rows.known(connection) == []


def test_a_members_subscription_of_the_second_program_is_in_the_list_with_the_feature_it_needs(keys: Keys) -> None:
    """One rule releases both programs, so a member's released subscription of the second one is a row of the list like
    the organization's; which device opens each is said by `Release.needs`, which every reader asks."""
    [lent] = seed(keys, owners(keys, 1), 1)
    keys.execute("UPDATE hub.credential SET kind = %s WHERE id = %s", PROGRAM, lent)
    [held] = programs(keys, 1)
    found = _read(keys)
    assert found.releases == []
    [(primary,)] = keys.rows("SELECT is_primary FROM hub.credential WHERE id = %s", held)
    needs = {program.id: program.release.needs() for program in found.programs}
    assert needs == {lent: PROGRAM_PERSONAL, held: None if primary else PROGRAM_RECORDS}
    assert found == _current(keys)


@pytest.mark.parametrize("kinds", [KINDS, KINDS[:1], KINDS[1:]], ids=["both", "first", "second"])
def test_what_is_asked_ahead_is_asked_for_the_releases_alone(keys: Keys, kinds: tuple[str, ...]) -> None:
    """`read` with `ahead`: the early answers go with `Prepared.releases` one to one, so a further program's
    subscription of the same list is not among their records; with none left nothing is asked."""
    records = {kind: seeded(keys, kind, 3) for kind in kinds}
    _read(keys)
    asked: list[tuple[list[UUID], list[UUID]]] = []
    with transaction(keys.hub.pool) as connection:
        found = candidate_rows.read(
            connection,
            UUID(keys.org),
            None,
            keys.hub.clock(),
            key_of(keys),
            ahead=lambda ids, holders: asked.append((ids, holders)),
        )
    releases = [(release.id, release.owner) for release in found.releases]
    assert found.stands
    assert {record for record, _owner in releases} == set(records.get(KINDS[0], []))
    assert [program.id for program in found.programs] == sorted(records.get(PROGRAM, []))
    assert [list(zip(ids, holders, strict=True)) for ids, holders in asked] == ([releases] if releases else [])
    assert found == _current(keys)


@pytest.mark.parametrize("kind", KINDS)
def test_the_decision_reads_the_prepared_list(keys: Keys, monkeypatch: pytest.MonkeyPatch, kind: str) -> None:
    seeded(keys, kind, 3)
    _read(keys)
    counted = Counted(monkeypatch)
    scope = access.Scope(UUID(uuid7()), UUID(keys.org), UUID(keys.device.id), None, None, keys.hub.clock())
    with transaction(keys.hub.pool) as connection:
        reads = access._org_reads(connection, scope)
        outage = access.org_outage(connection, UUID(keys.org), keys.hub.clock(), None)
    assert counted.reset() == (0, 0)
    # the second program's step reads its own records; the first program's walk takes none of them
    pooled = 0 if kind == PROGRAM else 3
    assert reads.verdicts == [verdict.VERIFIED] * pooled
    assert len(reads.releases) == pooled
    assert outage is None


def test_the_row_of_my_subscriptions_is_the_one_shared_rows_gives(keys: Keys) -> None:
    holders = owners(keys, 1)
    seed(keys, holders, 2)
    now = keys.hub.clock()
    with transaction(keys.hub.pool) as connection:
        usable = shared.usable_by(connection, UUID(keys.bill.scene.writer.id), None)
        rows = summary.shared_rows(connection, usable, now, None)
        readings = store.readings_of(connection, [item.id for item in usable])
        verdicts = verdict.of_records(connection, [(item.id, item.owner) for item in usable], None)
    assert rows
    assert rows == [summary.shared_row(item, verdicts[item.id], readings.get(item.id), None, now) for item in usable]


def test_further_reading_is_the_shape_every_reader_gets(keys: Keys) -> None:
    [record] = seed(keys, owners(keys, 1), 1)
    [(windows, unreadable, fetched_at, device)] = keys.rows(
        "SELECT windows, unreadable, fetched_at, device_id FROM hub.subscription_quota WHERE credential_id = %s", record
    )
    with transaction(keys.hub.pool) as connection:
        assert store.readings_of(connection, [record]) == {
            record: store.further_reading(windows, unreadable, fetched_at, device)
        }
    assert store.further_reading(None, True, fetched_at, device) == {
        "fetched_at": format_time(fetched_at),
        "device_id": str(device),
        "unreadable": True,
        "windows": [],
    }


def test_judged_names_the_author_key_it_checked_under(keys: Keys) -> None:
    holders = owners(keys, 1)
    [record] = seed(keys, holders, 1)
    with transaction(keys.hub.pool) as connection:
        identity = verdict._identities(connection, [record])[record]
        writers = verdict.Writers(connection, identity.owner.id, None)
        found, author_key = verdict.judged(identity, {1}, writers)
        assert (found, author_key) == (verdict.VERIFIED, writers.key(holders[0]))
        assert verdict.judged(identity, {2}, writers) == (verdict.UNVERIFIABLE, author_key)
        stranger = dataclasses.replace(identity, header_text="{}")
        assert verdict.judged(stranger, {1}, writers) == (verdict.UNVERIFIABLE, b"")
        assert verdict.verdict(connection, identity, {1}, platform=None) == verdict.VERIFIED


# --- the digest column and the writes that rebuild ---


def test_the_digest_column_is_the_database_s_hash_of_the_stored_bytes_whatever_a_writer_sends(keys: Keys) -> None:
    [record] = seed(keys, owners(keys, 1), 1)
    expected = (
        "sha256(int8send(octet_length(header_text)::bigint) || convert_to(header_text, 'UTF8')"
        " || int8send(octet_length(ct)::bigint) || ct || int8send(octet_length(sig)::bigint) || sig)"
    )
    query = f"SELECT record_digest = {expected} FROM hub.credential WHERE id = %s"
    assert keys.rows(query, record) == [(True,)]
    history = "SELECT count(*) FROM hub.row_history"
    before = keys.rows(history)[0][0]
    with keys.hub.pool.connection() as connection:
        connection.execute("UPDATE hub.credential SET record_digest = '\\x00'::bytea WHERE id = %s", (record,))
    # the trigger computed it again from the bytes, and a change of the digest alone keeps no history row (a bump)
    assert keys.rows(query, record) == [(True,)]
    assert keys.rows(history)[0][0] == before
    with keys.hub.pool.connection() as connection:
        connection.execute(
            "UPDATE hub.credential SET version = version + 1, ct = ct || '\\x01'::bytea WHERE id = %s", (record,)
        )
    assert keys.rows(query, record) == [(True,)]
    assert keys.rows(history)[0][0] == before + 1


def test_a_record_of_the_largest_allowed_size_is_read_from_its_digest(
    keys: Keys, monkeypatch: pytest.MonkeyPatch
) -> None:
    """At the largest ciphertext a record may have (`MAX_CT_CHARS` of base64url) the statement reads the stored digest,
    so its cost does not grow with the records' size."""
    largest = records_module.MAX_CT_CHARS * 3 // 4
    holders = owners(keys, 1)
    records = seed(keys, holders, 3, ct_bytes=largest)
    assert keys.rows("SELECT min(octet_length(ct)) FROM hub.credential WHERE id = ANY(%s)", records)[0][0] >= largest
    first = _read(keys)
    assert first.verdicts == [verdict.VERIFIED] * 3
    counted = Counted(monkeypatch)
    assert _read(keys) == first
    assert counted.reset() == (0, 0)


def test_rebuild_owners_builds_the_lists_with_a_record_of_the_owners(
    keys: Keys, monkeypatch: pytest.MonkeyPatch
) -> None:
    holders = owners(keys, 2)
    seed(keys, holders, 4)
    _read(keys)
    counted = Counted(monkeypatch)
    with transaction(keys.hub.pool) as connection:
        connection.execute(
            "INSERT INTO hub.scope_epoch (scope, scope_id, epoch, created_at) VALUES ('cred', %s, 2, now())",
            (holders[1],),
        )
        assert candidate_rows.rebuild_owners(connection, [UUID(holders[1])], keys.hub.clock()) == 1
        assert candidate_rows.rebuild_owners(connection, [UUID(uuid7())], keys.hub.clock()) == 0
    assert counted.reset() == (2, 1)
    _read(keys)
    assert counted.reset() == (0, 0)


def test_rebuild_org_log_builds_the_lists_an_appended_membership_entry_moves(
    keys: Keys, monkeypatch: pytest.MonkeyPatch
) -> None:
    seed(keys, owners(keys, 2), 4)
    _read(keys)
    scene = keys.bill.scene
    scene.world.join(scene.draft, scene.world.user())  # two entries appended to the organization's log
    counted = Counted(monkeypatch)
    with transaction(keys.hub.pool) as connection:
        assert candidate_rows.rebuild_org_log(connection, UUID(keys.org), keys.hub.clock()) == 1
    # the list's log head moved: the rule read again, and the verdicts of the owners who are members judged again
    assert counted.reset() == (4, 1)
    _read(keys)
    assert counted.reset() == (0, 0)


def test_a_platform_entry_rebuilds_only_the_lists_of_the_platform_mode(
    keys: Keys, monkeypatch: pytest.MonkeyPatch
) -> None:
    holders = owners(keys, 1)
    seed(keys, holders, 2)
    state = platform_log(keys, operators=(), granted=False)
    assert state is not None
    _read(keys)
    _read(keys, platform=state)
    plain = _rows(keys)
    log = PlatformLog()
    log.add("root", pub=b64u_encode(log.root.public_key().public_bytes_raw()))
    log.add("org_operator_subscriptions", org=keys.org, granted=False)
    log.add("org_operator_subscriptions", org=keys.org, granted=True)
    insert_platform_entries(keys.hub.pool, log.entries[2:], keys.hub.clock(), first=2)
    counted = Counted(monkeypatch)
    # the mode without the platform state does not depend on the platform log: its rows still hold
    _read(keys)
    assert counted.reset() == (0, 0)
    assert _rows(keys) == plain
    with transaction(keys.hub.pool) as connection:
        current = platform_state(connection, keys.hub.config.platform_root_key)
        assert current is not None
        assert current.seq == 2
        assert candidate_rows.rebuild_platform(connection, current, keys.hub.clock()) == 1
    assert counted.reset() == (2, 1)
    _read(keys, platform=current)
    assert counted.reset() == (0, 0)


@pytest.mark.parametrize(
    "case",
    [
        "basis moved",
        "stale platform state",
        "record of another owner",
        "forged row",
        "use removed",
        "row deleted",
        "list count changed",
    ],
)
def test_the_prepared_path_gives_what_the_current_path_gives_in_every_case(
    keys: Keys, monkeypatch: pytest.MonkeyPatch, case: str
) -> None:
    """The prepared path (`read`) and the current path (`current`) give the same releases, verdicts, readings and need
    marks, in both modes, on the read where something went wrong and on every read after it - a release never drops
    out of the list (review of #1963, defect 1)."""
    holders = owners(keys, 2)
    records = seed(keys, holders, 4)
    keys.execute("UPDATE hub.subscription_use SET pool = true WHERE credential_id = %s", records[1])
    state = platform_log(keys, operators=(holders[0],), granted=True)
    assert state is not None
    _read(keys)
    _read(keys, platform=state)
    real = verdict.judged
    platform: Any = state
    if case == "basis moved":

        def moving(*args: Any, **kwargs: Any) -> Any:
            keys.execute(
                "INSERT INTO hub.scope_epoch (scope, scope_id, epoch, created_at) VALUES ('cred', %s, 9, now())"
                " ON CONFLICT DO NOTHING",
                holders[0],
            )
            return real(*args, **kwargs)

        keys.execute("UPDATE hub.access_candidate SET mac = sha256(mac) WHERE credential_id = %s", records[0])
        monkeypatch.setattr(verdict, "judged", moving)
    elif case == "stale platform state":
        keys.execute("UPDATE hub.access_candidate SET mac = sha256(mac) WHERE credential_id = %s", records[0])
        platform = dataclasses.replace(state, head="not-the-head")
    elif case == "record of another owner":
        keys.execute("UPDATE hub.credential SET owner_id = %s WHERE id = %s", holders[1], records[0])
    elif case == "forged row":
        keys.execute("UPDATE hub.access_candidate SET verdict = 'unverifiable' WHERE credential_id = %s", records[2])
    elif case == "use removed":
        keys.execute("DELETE FROM hub.subscription_use WHERE credential_id = %s", records[3])
    elif case == "row deleted":
        keys.execute("DELETE FROM hub.access_candidate WHERE credential_id = %s", records[2])
    else:
        # a database writer removes a row and lowers the list's count to match: the list's MAC does not verify
        keys.execute("DELETE FROM hub.access_candidate WHERE credential_id = %s", records[2])
        keys.execute("UPDATE hub.access_candidate_list SET releases = releases - 1")
    first_plain, first_platform = _read(keys), _read(keys, platform=platform)
    monkeypatch.setattr(verdict, "judged", real)
    assert first_plain == _current(keys)
    assert first_platform.releases == _current(keys, state).releases
    for _ in range(2):
        assert _read(keys) == _current(keys)
        assert _read(keys, platform=state) == _current(keys, state)
