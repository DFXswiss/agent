"""U-HUB-credentials (timing, rule E-87, ADR-1191 sections 2 and 6): every call the mission of a user's orchestrators
makes answers within the maximum for each single call, and so does every statement of them.

The volume: an audit of `ROWS` rows, in which every `VERSION_EVERY`th is one more version of the measured state and five
times as many are versions of the user's other records (an orchestrator writes its state on every pass, and no audit
row is ever deleted, E-66), and `RECORDS` records of other owners. The four documents are as large as their contracts
allow. Production's audit is longer (`tests/platform/hub/audit_api/test_verify_timing.py`), but a page of versions reads
a range of the index `audit_account_credential`, whose length is the number of versions of that one record: 10,000 here,
an estimate above production's, where nobody has stored the mission yet.

Measured are the reads, the writes and the deletion of the documents, the creation of the state under a new ID and its
refusal under the ID of the deleted record with 10,000 versions, the refusal of a session of a task, the versions
of the state (`GET /v1/me/audit?credential=`: the newest page, the largest page, a page deep in the history and another
person's record), the same list without that filter and the rotation that seals all four documents again. Each figure is
taken twice: from the request to the last byte at the client, and by the hub itself (`agent_hub.http.timing`, the
measure of ADR-1191 section 2) with the longest statement; the bound holds for both."""

from __future__ import annotations

import uuid
from functools import partial
from typing import Any

import psycopg
import pytest

from agent_hub.audit.query import encode_before
from agent_hub.credentials import records
from agent_hub.crypto.ids import uuid7
from agent_hub.http import timing
from tests.platform.hub import statement_budget
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.credentials.login_timing import BOUND, TRIES, report, slowest, slowest_sent, status
from tests.platform.hub.credentials.support import Desk, Json
from tests.platform.hub.credentials.test_orchestrator_mission import _in_session
from tests.platform.hub.models.test_program_limits_timing import deferred_indexes
from tests.platform.hub.quiet import quiet
from tests.platform.hub.subscriptions.test_org_program_subscription_timing import _at_hub

ROWS = 500_000
VERSION_EVERY = 50
"""Every so many rows of the audit are one more version of the state: 10,000 versions."""
RECORDS = 100_000
"""Records of other owners (`hub.credential`)."""
SEEDED = ("hub.audit", "hub.credential")
STATE = "orchestrator_state"
BODIES: dict[str, Json] = {
    "orchestrator_mission": {"text": "x" * 20_000},
    "orchestrator_repositories": {"repositories": [f"example-org/{number:03d}{'r' * 97}" for number in range(200)]},
    "orchestrator_instructions": {"instructions": [{"text": "x" * 4_000, "date": "2026-12-26"}] * 16},
    STATE: {"text": "x" * 40_000},
}
"""The largest documents: the instructions are as many of the longest as fit one record."""

_AUDIT = """
INSERT INTO hub.audit (seq, at, actor_id, actor_kind, action, result, org_id, target_kind, target_id, detail,
  prev_hash, hash)
SELECT h.seq + i, h.at + i * interval '1 millisecond', %(user)s::uuid, 'user',
  CASE WHEN i %% %(every)s < 6 THEN 'credential.put' ELSE 'read.org.audit' END, 'ok',
  CASE WHEN i %% %(every)s < 6 THEN NULL ELSE %(org)s::uuid END,
  CASE WHEN i %% %(every)s < 6 THEN 'credential' END,
  CASE WHEN i %% %(every)s = 0 THEN %(record)s::text WHEN i %% %(every)s < 6 THEN gen_random_uuid()::text END,
  CASE WHEN i %% %(every)s < 6
    THEN jsonb_build_object('kind', 'orchestrator_state', 'version', 1 + i / %(every)s, 'owner_kind', 'user')
    ELSE '{}'::jsonb END,
  CASE WHEN i = 1 THEN h.hash ELSE encode(sha256(convert_to((h.seq + i - 1)::text, 'UTF8')), 'hex') END,
  encode(sha256(convert_to((h.seq + i)::text, 'UTF8')), 'hex')
FROM (SELECT seq, hash, at FROM hub.audit ORDER BY seq DESC LIMIT 1) h, generate_series(1, %(count)s) i
"""
"""Stand-in rows after the head, as in `tests/platform/hub/audit_api/test_verify_timing.py`: linked, no audit hashes."""
_RECORDS = """
INSERT INTO hub.credential
SELECT (jsonb_populate_record(c, jsonb_build_object('id', gen_random_uuid(), 'owner_id', gen_random_uuid()))).*
FROM hub.credential c, generate_series(1, %(count)s) i WHERE c.id = %(record)s::uuid
"""


@pytest.fixture
def state(desk: Desk, owner: psycopg.Connection[Any]) -> str:
    """The writer's four documents and the volume of the module docstring; the ID of the state's record."""
    writer = desk.scene.writer
    small = desk.record(writer, "github")
    status(desk.put(writer, small, 0), 200)
    stored = {kind: desk.record(writer, kind, body=body) for kind, body in BODIES.items()}
    for record in stored.values():
        status(desk.put(writer, record, 0), 200)
    found = str(stored[STATE]["header"]["id"])
    with statement_budget.fixture_setup("mission_volume"), deferred_indexes(owner, ("audit",)):
        values = {"user": writer.id, "org": desk.scene.org, "record": found, "every": VERSION_EVERY, "count": ROWS}
        owner.execute(_AUDIT, values)
        owner.execute(_RECORDS, {"record": small["header"]["id"], "count": RECORDS})
    return found


def _expect(actor: Any, url: str, code: int) -> None:
    status(actor.browser.get(url), code)


def _newer(desk: Desk, kind: str) -> tuple[Json, int]:
    """The next version of the writer's stored document, sealed outside the measure, and the version it replaces."""
    writer = desk.scene.writer
    header = writer.browser.get(f"/v1/me/credentials/{kind}").json()["record"]["header"]
    version = int(header["version"])
    return desk.record(writer, kind, version=version + 1, record_id=header["id"], body=BODIES[kind]), version


def _rotation(desk: Desk, epoch: int) -> Json:
    """The body of a rotation to `epoch` that seals every record of the writer again."""
    writer, device = desk.scene.writer, desk.scene.device
    key = desk.key_only(writer, epoch)
    sealed = []
    for item in writer.browser.get("/v1/me/credentials").json()["credentials"]:
        kind = item["kind"]
        header = writer.browser.get(f"/v1/me/credentials/{kind}").json()["record"]["header"]
        version = int(header["version"]) + 1
        body = BODIES.get(kind)
        sealed.append(
            desk.record(writer, kind, version=version, epoch=epoch, record_id=header["id"], key=key, body=body)
        )
    wraps = [desk.wrap(writer, writer, epoch, recipient) for recipient in (writer, device, desk.scene.other_device)]
    return {"epoch": epoch, "wraps": wraps, "records": sealed}


@pytest.mark.timing
@pytest.mark.timeout(900)
def test_the_calls_of_the_mission_answer_within_the_maximum(
    desk: Desk, migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch, state: str
) -> None:
    writer, other = desk.scene.writer, desk.scene.admin
    session = _in_session(desk, hosted=False)
    quiet(migrated_db, *SEEDED)  # the seed's checkpoints and autovacuum before the first timed call (CONTRIBUTING.md)
    at_hub = timing.Timings()
    monkeypatch.setattr(timing, "TIMINGS", at_hub)
    path, audit = "/v1/me/credentials", "/v1/me/audit"

    def versions(actor: Any, count: int, **query: str) -> list[Json]:
        answer = actor.browser.get(audit, params={"credential": state, **query})
        status(answer, 200)
        rows: list[Json] = answer.json()["rows"]
        assert len(rows) == count
        return rows

    newest = versions(writer, 200, limit="200")
    assert newest[0]["detail"]["version"] == 1 + ROWS // VERSION_EVERY
    deep = encode_before(int(newest[0]["seq"]) - ROWS // 2)
    figures = {
        f"GET {path}": slowest(lambda: status(writer.browser.get(path), 200)),
        f"GET {audit} (every row of the account)": slowest(lambda: status(writer.browser.get(audit), 200)),
        f"GET {audit}?credential= (the newest page)": slowest(lambda: versions(writer, 50)),
        f"GET {audit}?credential= (200 versions)": slowest(lambda: versions(writer, 200, limit="200")),
        f"GET {audit}?credential= (deep in the history)": slowest(lambda: versions(writer, 50, before=deep)),
        f"GET {audit}?credential= (another person's record)": slowest(lambda: versions(other, 0)),
    }
    for kind in BODIES:
        one = f"{path}/{kind}"

        def sent(newer: tuple[Json, int]) -> None:
            status(desk.put(writer, *newer), 200)

        figures[f"GET {one}"] = slowest(partial(_expect, writer, one, 200))
        figures[f"GET {one} (session: 403)"] = slowest(partial(_expect, session, one, 403))
        figures[f"PUT {one}"] = slowest_sent(partial(_newer, desk, kind), sent)

    current = [1]

    def rotation() -> Json:
        current[0] += 1
        return _rotation(desk, current[0])

    figures[f"POST {path}/rotate"] = slowest_sent(
        rotation, lambda body: status(writer.browser.post(f"{path}/rotate", json=body), 200)
    )

    def again() -> None:
        record = desk.record(writer, STATE, epoch=current[0], record_id=uuid7(), body=BODIES[STATE])
        status(desk.put(writer, record, 0), 200)

    def created(record_id: str) -> Json:
        """A first version of the state under `record_id`, with no state stored."""
        assert writer.browser.delete(f"{path}/{STATE}").status_code in (200, 404)
        return desk.record(writer, STATE, epoch=current[0], record_id=record_id, body=BODIES[STATE])

    status(writer.browser.delete(f"{path}/{STATE}"), 200)
    figures[f"DELETE {path}/{STATE}"] = slowest_sent(
        again, lambda _stored: status(writer.browser.delete(f"{path}/{STATE}"), 200)
    )
    # the clock of the test stands still, so the writer's bucket never refills and the calls so far nearly emptied it
    desk.hub.app.state.hub.limiter._buckets["session"].clear()
    figures[f"PUT {path}/{STATE} (created)"] = slowest_sent(
        lambda: created(uuid7()), lambda record: status(desk.put(writer, record, 0), 200)
    )
    figures[f"PUT {path}/{STATE} (the ID of a deleted record: 409)"] = slowest_sent(
        lambda: created(state), lambda record: status(desk.put(writer, record, 0), 409)
    )
    figures.update(_at_hub(at_hub))
    print(f"\n{TRIES} calls each")
    report(figures)
    for item in sorted(at_hub.snapshot().statements, key=lambda kept: kept.largest, reverse=True)[:3]:
        print(f"long statement: {item.largest * 1000:.1f} ms of {item.count}, {item.owner}: {item.shape.text[:120]!r}")
    for item in at_hub.snapshot().statements:
        if item.shape.text == "COMMIT":
            print(f"commits: {item.count} of {item.owner}, the longest {item.largest * 1000:.1f} ms")
    print(f"machine at the end: {statement_budget.pressure()}")
    # the look for a deleted record's ID is one probe of its index, whatever the number of versions (`written_before`)
    plan = "\n".join(
        str(line) for (line,) in desk.world.rows(f"EXPLAIN {records.WRITTEN_BEFORE}", uuid.UUID(writer.id), state)
    )
    assert "using audit_account_credential" in plan, plan
    assert "Sort" not in plan, plan
    assert all(seconds < BOUND for seconds in figures.values()), figures
