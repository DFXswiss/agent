"""The two agent programs as the tests of the access decision need them (ADR-818 section 2, "one walk for both agent
programs"): one name for a session of the program, its owner's own subscription and a subscription of the organization,
so a test of the walk runs over both kinds (`both`) with the same statements.

The first program's session is not pinned; the subscriptions of the organization are further ones its reader released.
The second program's session is pinned to its subscription (`hub.task_combination`); the subscriptions of the
organization are the organization's own records - the first one the record every runner opens, the others further ones,
which both scene devices open (`model.program_records`) -, released by the organization's credential key both hold."""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

import pytest

from agent_hub.agents import combinations
from agent_hub.crypto.encoding import format_time
from agent_hub.device.features import PROGRAM_RECORDS
from agent_hub.models import access, limits
from agent_hub.models.access import Order
from tests.platform.hub.events.support import Json
from tests.platform.hub.models.support import Keys
from tests.platform.hub.models.test_access import OPUS, T0, _further, _session, org_credential, org_further
from tests.platform.hub.models.test_choice import _quota, _record
from tests.platform.hub.orgs.support import Actor
from tests.platform.hub.usage.support import window
from tests.platform.kind_cases import KINDS


def windows(five: float, week: float, now: datetime) -> list[Json]:
    """A reading's 5-hour window and week, `five` and `week` percent used, both resetting later."""
    later = format_time(now + timedelta(hours=3))
    return [window("five_hour", five, later), window("seven_day", week, later)]


@dataclass(frozen=True)
class Program:
    """One agent program: the credential kind of its subscription and its family's name in the limit keys (None: the
    first program, whose keys name none), and a model both its accesses run."""

    kind: str
    family: str | None
    model: str

    def key(self, owner: str) -> str:
        """The limit key of `owner`'s own subscription."""
        return limits.own_key(owner, self.family)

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
        writer = keys.bill.scene.writer.id
        _record(keys, writer, self.kind)
        if five is None or week is None:
            return
        if self.family is None:
            for name, used in (("five_hour", five), ("seven_day", week)):
                _quota(keys, writer, name, used, keys.hub.clock() + timedelta(hours=3))
            return
        [(record,)] = keys.rows(
            "SELECT id::text FROM hub.credential WHERE owner_id = %s AND kind = %s", writer, self.kind
        )
        self.read(keys, record, windows(five, week, keys.hub.clock()))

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
        """A record of the second program's kind of the organization, the first one its primary one."""
        holds_key(keys)
        held = keys.rows("SELECT 1 FROM hub.credential WHERE owner_id = %s AND kind = %s", keys.org, self.kind)
        return org_credential(
            keys, keys.org, self.kind, primary=not held, author=author, forged=forged, at=keys.hub.clock()
        )

    def read(self, keys: Keys, record: str, found: list[Json]) -> None:
        """The newest reading of `record` (a further one of either program, or the second program's own one), now."""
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
    """Both scene devices hold the organization's credential key and open its further records of the second program."""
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
PROGRAMS = [{program.kind: program for program in (FIRST, SECOND)}[kind] for kind in KINDS]
"""One entry for every registered kind (`tests/platform/kind_cases.py`): a kind without one fails every test here."""
both = pytest.mark.parametrize("program", PROGRAMS, ids=KINDS)
"""The test runs once for each kind of subscription."""
