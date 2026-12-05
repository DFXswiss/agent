"""U-HUB-outbox (KONZEPT E-58, ADR-680): the audit row `session.typed_turn` of a device - whom a turn of text typed into
a session's pane acts for, and how many persons held a `write` terminal - is stored as it came; a detail with the typed
text, without `writers` or with a number out of bounds is refused for that one item."""

from __future__ import annotations

from typing import Any

from tests.platform.hub.outbox.support import NOT_CONTRACT, Outbox

PERSON = "0193000a-0000-7000-8000-00000000000a"


def test_the_typed_turn_is_stored_with_its_person_and_writers(outbox: Outbox) -> None:
    task, session = outbox.session()
    one = {"triggered_by": PERSON, "writers": 1}
    nobody = {"triggered_by": None, "writers": 2}
    statuses = outbox.statuses(
        outbox.audit(1, "session.typed_turn", one, session_id=session, task_id=task, target_id=session),
        outbox.audit(2, "session.typed_turn", nobody, session_id=session, task_id=task, target_id=session),
    )
    assert statuses == [(1, "ok", None), (2, "ok", None)]
    rows = outbox.desk.rows("SELECT detail FROM hub.audit WHERE action = 'session.typed_turn'")
    assert sorted(rows, key=lambda row: row[0]["writers"]) == [(one,), (nobody,)]


def test_a_typed_turn_with_its_text_or_without_writers_is_refused(outbox: Outbox) -> None:
    task, session = outbox.session()
    details: tuple[dict[str, Any], ...] = (
        {"triggered_by": PERSON, "writers": 1, "text": "the typed text"},
        {"triggered_by": PERSON},
        {"triggered_by": PERSON, "writers": 1001},
        {"triggered_by": "not-a-person", "writers": 1},
    )
    items = [
        outbox.audit(seq, "session.typed_turn", detail, session_id=session, task_id=task, target_id=session)
        for seq, detail in enumerate(details, 1)
    ]
    response = outbox.push(*items, extensions=NOT_CONTRACT)  # the items break the contract on purpose
    assert response.status_code == 200, response.text
    found = [(r["origin_seq"], r["status"], r.get("error")) for r in response.json()["results"]]
    assert found == [(seq, "rejected", "request_invalid") for seq in range(1, len(details) + 1)]
    assert outbox.desk.rows("SELECT count(*) FROM hub.audit WHERE action = 'session.typed_turn'") == [(0,)]
