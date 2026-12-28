"""The two agent programs as the tests of the access decision need them (ADR-818 section 2, "one walk for both agent
programs"): one name for a session of the program, its owner's own subscription and a subscription of the organization,
so a test of the walk runs over both kinds (`both`) with the same statements.

The first program's session is not pinned; the subscriptions of the organization are further ones its reader released.
The second program's session is pinned to its subscription (`hub.task_combination`); the subscriptions of the
organization are the organization's own records - the first one the record every runner opens, the others opened by
their IDs on both scene devices (`model.program_records`) -, released by the organization's credential key both hold.
An own subscription of either program is named by its record: the key of its orders and of its limits."""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

import pytest

from agent_hub.agents import combinations
from agent_hub.crypto.encoding import format_time
from agent_hub.crypto.ids import uuid7
from agent_hub.device.features import OWN_RECORDS, PROGRAM_RECORDS
from agent_hub.models import access
from agent_hub.models.access import Order
from agent_hub.subscriptions import ownuse
from tests.platform.hub.events.support import Json
from tests.platform.hub.models.support import Keys, own_order, own_record
from tests.platform.hub.models.test_access import OPUS, T0, _further, _session, org_credential, org_further
from tests.platform.hub.models.test_choice import _record
from tests.platform.hub.orgs.support import Actor
from tests.platform.hub.usage.support import window


def windows(five: float, week: float, now: datetime) -> list[Json]:
    """A reading's 5-hour window and week, `five` and `week` percent used, both resetting later."""
    later = format_time(now + timedelta(hours=3))
    return [window("five_hour", five, later), window("seven_day", week, later)]


@dataclass(frozen=True)
class Program:
    """One agent program: the credential kind of its subscription and its family where a session is
    pinned to it (None: the first program, whose sessions need no pin), and a model both its accesses run."""

    kind: str
    family: str | None
    model: str

    @property
    def name(self) -> str:
        """The provider family of the program's subscriptions."""
        return self.kind.removesuffix("_subscription")

    def key(self, keys: Keys) -> str:
        """The writer's own subscription a form without an ID means: the key of its limits and orders."""
        return own_record(keys, keys.bill.scene.writer.id, self.name)

    def order(self, keys: Keys, until: datetime | None = None, choice: bool = False) -> Order:
        """The order on the writer's own subscription; with `until` the session waits on it."""
        return own_order(keys, until, choice, program=self.name)

    def nothing(self) -> Order:
        """The order of a session nothing serves and nothing is to wait for: a pinned one names its missing record."""
        if self.family is None:
            return Order(reason=access.UNAVAILABLE)
        return Order(reason=combinations.UNAVAILABLE, detail=combinations.CREDENTIAL)

    def session(self, keys: Keys, device: Actor | None = None, **columns: Any) -> str:
        """A session of the writer on `device` that runs on the program's subscription."""
        return self.pinned(keys, _session(keys, device, **columns))

    def pinned(self, keys: Keys, session: str) -> str:
        """`session` with its task pinned to the program's subscription - a session of the first program needs none."""
        if self.family is not None:
            keys.execute(
                "INSERT INTO hub.task_combination (task_id, agent_program, provider_family, access_kind, created_at)"
                " SELECT task_id, 'codex-app-server', %s, 'subscription', %s FROM hub.session WHERE id = %s",
                self.family,
                T0,
                session,
            )
        return session

    def own(self, keys: Keys, five: float | None = None, week: float | None = None) -> None:
        """The writer's own subscription, read now with these shares used - or never read."""
        _record(keys, keys.bill.scene.writer.id, self.kind)
        if five is not None and week is not None:
            self.read(keys, self.key(keys), windows(five, week, keys.hub.clock()))

    def another(self, keys: Keys, five: float, week: float) -> str:
        """A further own subscription of the writer beside the one of `own`, read now with these shares used; both
        scene devices open it by its ID (`model.own_records`). Its record ID."""
        writer, now, record = keys.bill.scene.writer.id, keys.hub.clock(), uuid7()
        keys.execute(
            "INSERT INTO hub.credential (id, owner_id, kind, version, epoch, header_text, ct, sig, updated_at,"
            " owner_kind, created_at, is_primary) VALUES (%s, %s, %s, 1, 1, '{}', %s, %s, %s, 'user', %s, false)",
            record, writer, self.kind, b"\x00" * 28, b"\x00" * 64, now, now,
        )  # fmt: skip
        with keys.hub.pool.connection() as connection:
            ownuse.give(connection, record, now + timedelta(days=1))
        self.read(keys, record, windows(five, week, now))
        for device in (keys.device, keys.issuer):
            keys.execute(
                "UPDATE hub.device SET features = array_append(features, %s) WHERE id = %s AND NOT %s = ANY(features)",
                OWN_RECORDS,
                device.id,
                OWN_RECORDS,
            )
        return record

    def shared(
        self, keys: Keys, five: float | None = None, week: float | None = None, *, found: list[Json] | None = None
    ) -> str:
        """A subscription of the organization, read now with these shares used (or with the windows `found`) - or never
        read; its record ID."""
        now = keys.hub.clock()
        shown = found if five is None or week is None else windows(five, week, now)
        if self.family is None:
            reader = keys.bill.scene.reader.id
            return _further(keys, reader) if shown is None else _further(keys, reader, windows=shown, fetched=now)
        record = self._stored(keys, keys.bill.scene.admin, forged=False)
        if shown is not None:
            self.read(keys, record, shown)
        return record

    def owned(self, keys: Keys, author: Actor, used: float, *, forged: bool = False) -> str:
        """A subscription the organization owns itself, whose record `author` wrote (`forged`: a stranger's key signed
        it in that name), with a reading of its 5-hour window, `used` percent, and its week whole; its record ID."""
        if self.family is None:
            record = org_further(keys, author, used, forged=forged)
        else:
            record = self._stored(keys, author, forged=forged)
        self.read(keys, record, windows(used, 0, keys.hub.clock()))
        return record

    def _stored(self, keys: Keys, author: Actor, *, forged: bool) -> str:
        """A record of the second program's kind of the organization."""
        holds_key(keys)
        return org_credential(keys, keys.org, self.kind, author=author, forged=forged, at=keys.hub.clock())

    def read(self, keys: Keys, record: str, found: list[Json]) -> None:
        """The newest reading of `record`, now."""
        keys.execute(
            "INSERT INTO hub.subscription_quota (credential_id, owner_id, windows, unreadable, fetched_at, device_id)"
            " SELECT id, owner_id, %s::jsonb, false, %s, %s FROM hub.credential WHERE id = %s"
            " ON CONFLICT (credential_id) DO UPDATE SET windows = EXCLUDED.windows, fetched_at = EXCLUDED.fetched_at",
            json.dumps(found),
            keys.hub.clock(),
            keys.device.id,
            record,
        )

    def withdrawn(self, keys: Keys, record: str) -> None:
        """The organization's subscription `record` serves no session any more: its release or the record is gone."""
        if self.family is None:
            keys.execute("DELETE FROM hub.subscription_use WHERE credential_id = %s", record)
        else:
            keys.execute("DELETE FROM hub.credential WHERE id = %s", record)


def holds_key(keys: Keys) -> None:
    """Both scene devices hold the organization's credential key and open its records of the second program by ID."""
    keys.execute(
        "INSERT INTO hub.scope_epoch (scope, scope_id, epoch, created_at) VALUES ('cred', %s, 1, %s)"
        " ON CONFLICT DO NOTHING",
        keys.org,
        T0,
    )
    for device in (keys.device, keys.issuer):
        keys.execute(
            "INSERT INTO hub.key_wrap (scope, scope_id, epoch, recipient_id, wrap, wrapped_by, sig, created_at)"
            " VALUES ('cred', %s, 1, %s, %s, %s, %s, %s) ON CONFLICT DO NOTHING",
            keys.org, device.id, b"\x00" * 80, keys.bill.scene.admin.id, b"\x00" * 64, T0,
        )  # fmt: skip
        keys.execute(
            "UPDATE hub.device SET features = array_append(features, %s) WHERE id = %s AND NOT %s = ANY(features)",
            PROGRAM_RECORDS,
            device.id,
            PROGRAM_RECORDS,
        )


FIRST = Program("claude_subscription", None, OPUS)
SECOND = Program("openai_subscription", "openai", "gpt-6.3-astra")
both = pytest.mark.parametrize("program", [FIRST, SECOND], ids=["first-program", "second-program"])
"""The test runs once for each kind of subscription."""
