"""U-HUB-subscriptions (PR-3381, ADR-1191; ADR-1882, "Built: a limit per program" point 7 as amended): the tile "Needs a
decision" (`GET /v1/me/attention/summary`) and the use per hour (`GET /v1/me/subscriptions/usage/hours`) check no
signature in their request. A record without a kept check is counted in `unchecked` and taken neither for verified nor
for refused; the hub's thread makes the check once the answer is sent, and the next read knows the outcome. The
organization's list, which names such records, is tested in `test_org_program_manage.py`, the time of all of them with
401 records in `test_onelist_timing.py`."""

from __future__ import annotations

from datetime import timedelta
from typing import Any
from uuid import UUID

import pytest

from agent_hub.crypto.encoding import format_time
from agent_hub.features import MULTI_AGENT
from agent_hub.subscriptions import checks, verdict
from tests.platform.hub.github.support import Studio
from tests.platform.hub.subscriptions import test_org_owned as first_program
from tests.platform.hub.subscriptions import test_records as own_records
from tests.platform.hub.subscriptions.test_org_program_manage import _checking_threads, _created, _studio, _without
from tests.platform.hub.subscriptions.test_org_program_subscription import KIND, _own

FIRST = first_program.KIND
BOTH = pytest.mark.parametrize("kind", [FIRST, KIND])


def _held(studio: Studio, kind: str) -> str:
    """A person's own subscription of the provider, stored through the hub; it waits for a login by its owner."""
    writer = studio.scene.writer
    if kind == KIND:
        record_id = _own(studio, writer)
    else:
        record_id = str(own_records._created(studio.desk, writer)["header"]["id"])
    _need(studio, record_id, writer.id)
    return record_id


def _need(studio: Studio, record_id: str, owner: str) -> None:
    now = studio.hub.clock()
    studio.execute(
        "INSERT INTO hub.subscription_need (credential_id, owner_id, cause, blocker, since, fetched_at, device_id)"
        " VALUES (%s, %s, 'token_refused', 'manual', %s, %s, %s)",
        record_id,
        owner,
        now,
        now,
        studio.scene.device.id,
    )


def _tile(person: Any) -> tuple[int, int, int | None]:
    """The subscriptions that ask the person to act, the organizations' among them, and those not checked yet."""
    answer = person.browser.get("/v1/me/attention/summary")
    assert answer.status_code == 200, answer.text
    found = answer.json()
    return found["subscription_requests"], found["org_subscription_requests"], found.get("unchecked")


@BOTH
def test_the_tile_checks_no_signature_in_its_request(desk: Any, monkeypatch: pytest.MonkeyPatch, kind: str) -> None:
    """Without a kept check the record is counted as not checked yet and not as waiting; the background thread alone
    makes the check, once, and the next read counts the record."""
    studio = _studio(desk)
    _held(studio, kind)
    assert _tile(studio.scene.writer) == (1, 0, None)
    threads = _checking_threads(monkeypatch)
    assert _tile(studio.scene.writer) == (0, 0, 1)
    checks.wait()
    assert _tile(studio.scene.writer) == (1, 0, None)
    assert len(threads) == 1
    assert threads[0].startswith("subscriptions-check")


@BOTH
def test_the_tile_never_counts_a_record_under_a_changed_key(
    desk: Any, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    """No check is kept under the author's new key: the record waits for its check, and as it does not verify under
    that key it asks nobody afterwards."""
    studio = _studio(desk)
    _held(studio, kind)
    threads = _checking_threads(monkeypatch)
    other = studio.scene.reader.identity.sig_public()
    monkeypatch.setattr(verdict, "_author_key", lambda *_args: other)
    assert _tile(studio.scene.writer) == (0, 0, 1)
    checks.wait()
    assert _tile(studio.scene.writer) == (0, 0, None)
    assert all(name.startswith("subscriptions-check") for name in threads), threads


def test_the_tile_leaves_the_second_providers_record_out_while_its_switch_is_off(
    desk: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    studio = _studio(desk)
    _held(studio, KIND)
    _checking_threads(monkeypatch)
    with _without(desk, MULTI_AGENT):
        assert _tile(studio.scene.writer) == (0, 0, None)


def test_the_tile_hands_the_records_over_by_their_owner(desk: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """An admin's own records and those of each organization are handed over apart, as their keys belong to different
    owners, and no hand-over is made when nothing is missing."""
    studio = _studio(desk)
    admin = studio.promote(studio.scene.writer)
    own = {_held(studio, FIRST), _held(studio, KIND)}
    theirs = {_created(studio), first_program._created(studio)}
    for record_id in theirs:
        _need(studio, record_id, studio.org)
    handed: list[tuple[UUID, set[str]]] = []
    monkeypatch.setattr(
        checks, "later", lambda _context, owner, found: handed.append((owner, {str(record) for record in found}))
    )
    assert _tile(admin) == (4, 2, None)
    assert handed == []
    _checking_threads(monkeypatch)
    assert _tile(admin) == (0, 0, 4)
    assert handed == [(UUID(admin.id), own), (UUID(studio.org), theirs)]


def _hours(studio: Studio, **query: str) -> Any:
    """The last hour of the person's use."""
    since = format_time(studio.hub.clock() - timedelta(hours=1))
    params = {"since": since, **query}
    answer = studio.scene.writer.browser.get("/v1/me/subscriptions/usage/hours", params=params)
    assert answer.status_code == 200, answer.text
    return answer.json()


def test_the_hours_check_no_signature_in_their_request(desk: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """A further record without a release counts in the line `view` once it verifies. Until its check is made it counts
    in `workspace`, like one that does not verify; the answer says so, and with `partial` it is not `prepared`."""
    studio = _studio(desk)
    own_records._created(studio.desk, studio.scene.writer)
    known, whole = _hours(studio, partial="true"), _hours(studio)
    assert ([line["category"] for line in known["lines"]], known["prepared"]) == (["view"], True)
    assert "unchecked" not in known
    assert "prepared" not in whole
    threads = _checking_threads(monkeypatch)
    for query, prepared in (({"partial": "true"}, False), ({}, None)):
        with verdict._SIGNED_LOCK:
            verdict._SIGNED.clear()
        found = _hours(studio, **query)
        assert [line["category"] for line in found["lines"]] == ["workspace"]
        assert (found["unchecked"], found.get("prepared")) == (1, prepared)
        checks.wait()
        assert _hours(studio, **query) == (known if query else whole)
    assert len(threads) == 2
    assert all(name.startswith("subscriptions-check") for name in threads), threads
