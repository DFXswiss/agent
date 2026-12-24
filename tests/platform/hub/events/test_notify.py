"""U-HUB-events (signals): the notification payload carries identifiers only, `parse` refuses anything else, the
signal leaves out text that is no identifier, and replays announce nothing (03-api.md 4.4, ADR-027 section 4)."""

from __future__ import annotations

import json
import uuid

import pytest

from agent_hub.device import pull
from agent_hub.events import notify, watched
from agent_hub.events.store import StoredEvent
from agent_hub.stream.publish import Audience, MemoryPublisher
from agent_runner.inbox.dispatch import consumers
from tests.platform.hub.orgs.support import new_id


def _stored(**changes: object) -> StoredEvent:
    values: dict[str, object] = {
        "id": new_id(),
        "org_id": new_id(),
        "scope": "wg",
        "scope_id": new_id(),
        "scope_seq": 3,
        "kind": "platform.read",
        "author_id": new_id(),
        "event": {"header": {}, "ct": "", "sig": ""},
        "replayed": False,
        "wg_id": None,
        "ref": "repo:org/name",
    }
    values.update(changes)
    return StoredEvent(**values)  # type: ignore[arg-type]


def test_payload_holds_only_identifiers_order_kind_and_session() -> None:
    stored = _stored()
    assert json.loads(notify.payload(stored)) == {
        "org_id": stored.org_id,
        "scope": "wg",
        "scope_id": stored.scope_id,
        "scope_seq": 3,
        "kind": "platform.read",
        "session": None,
    }
    session = new_id()
    parsed = notify.parse(notify.payload(_stored(kind="browser.action", session_id=session)))
    assert (parsed.kind, parsed.session_id) == ("browser.action", uuid.UUID(session))
    assert notify.parse(notify.payload(stored)).session_id is None


def _payload(**changes: object) -> str:
    body: dict[str, object] = {
        "org_id": new_id(),
        "scope": "org",
        "scope_id": new_id(),
        "scope_seq": 1,
        "kind": "org.profile",
        "session": None,
    }
    body.update(changes)
    return json.dumps(body)


@pytest.mark.parametrize(
    "text",
    [
        "[]",
        '{"org_id": "x"}',
        json.dumps({"org_id": new_id(), "scope": "org", "scope_id": new_id(), "scope_seq": 1}),
        _payload(scope="cred"),
        _payload(scope_seq=0),
        _payload(scope_seq=True),
        _payload(scope_seq="1"),
        _payload(org_id=new_id().upper()),
        _payload(session=new_id().upper()),
        json.dumps({"org_id": new_id(), "scope": "org", "scope_id": new_id(), "scope_seq": 1, "kind": "prompt"}),
        _payload(kind="Prompt"),
        _payload(kind=1),
        _payload(session="x"),
        _payload(extra=1),
    ],
)
def test_parse_refuses_other_payloads(text: str) -> None:
    with pytest.raises(ValueError, match=r"notification|UUID|badly formed"):
        notify.parse(text)


def test_signal_ids_leave_out_text_that_is_no_identifier() -> None:
    stored = _stored(session_id=new_id(), task_id=new_id(), wg_id=new_id())
    ids = notify.signal_ids(stored)
    assert "ref" not in ids
    assert ids["session_id"] == uuid.UUID(stored.session_id or "")
    assert notify.signal_ids(_stored(ref=""))["notify"] == 0
    assert "ref" not in notify.signal_ids(_stored(ref=""))


def test_replays_announce_nothing(emitted: list[object], published: MemoryPublisher) -> None:
    notify.announce([_stored(replayed=True)])
    assert (emitted, published.items()) == ([], [])


def test_every_kind_a_runner_consumes_is_hinted() -> None:
    """ADR-1191: the hub hints only the kinds a device consumes, so a consumer of the runner (discovered from
    `agent_runner/<area>/consumers.py` as the inbox discovers them) whose kind is not in `HINTED_KINDS` would wait for
    the runner's period instead of its hint. A new consumer kind fails here until the hub's list names it."""
    consumed = frozenset().union(*(consumer.kinds for consumer in consumers()))
    assert consumed, "no consumer discovered"
    assert sorted(consumed - notify.HINTED_KINDS) == []


def test_every_hinted_kind_is_one_a_device_pull_returns() -> None:
    """A hint for a kind the pull never returns would wake a pull for nothing: every hinted kind is served to devices
    by its scope's pull, and none is watched (browsers only, ADR-085)."""
    assert notify.HINTED_KINDS <= pull.WG_KINDS | pull.ORG_KINDS
    assert not notify.HINTED_KINDS & watched.KINDS


@pytest.mark.parametrize(
    ("kind", "hinted"),
    [
        ("session.output", True),
        ("prompt", True),
        ("settings.skills", True),
        ("session.tool", False),
        ("session.hook", False),
        ("workvm.run", False),
        ("session.file", False),
        ("browser.action", False),
    ],
)
def test_the_events_hint_goes_only_with_a_consumed_kind(
    kind: str, hinted: bool, emitted: list[tuple[str, object]], published: MemoryPublisher
) -> None:
    """The device hint follows `HINTED_KINDS`; the browser frame and the signal `event.appended` go with every kind."""
    devices = sorted([new_id(), new_id()])
    stored = _stored(kind=kind, devices=frozenset(devices))
    notify.announce([stored])
    hints = [(item.audience, dict(item.data)) for item in published.items() if item.frame == "events"]
    expected = [(Audience("device", uuid.UUID(d)), {"scope_id": stored.scope_id, "scope_seq": 3}) for d in devices]
    assert hints == (expected if hinted else [])
    frames = [item.frame for item in published.items() if item.audience.kind == "org"]
    assert frames == [watched.frame_of(kind)]
    assert [name for name, _ids in emitted] == [notify.SIGNAL]
