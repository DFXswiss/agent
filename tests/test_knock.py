from __future__ import annotations

from pathlib import Path

import pytest

from agent_cli import knock as knock_mod
from agent_cli import main as main_mod
from agent_cli.knock import deliver, drain, knock_text, listen_once
from agent_cli.runtime import Completed, Runtime
from agent_cli.store import Store, StoreConnectionError, StoreError
from driver_fixtures import PANE_WORKING, driver_document, write_drivers

MAIL_1 = "00000000-0000-4000-8000-0000000000a1"
ERR_1 = "00000000-0000-4000-8000-0000000000e1"
USAGE_1 = "00000000-0000-4000-8000-0000000000c1"
ASG_1 = "00000000-0000-4000-8000-0000000000b1"
ASG_2 = "00000000-0000-4000-8000-0000000000b2"
ACK_1 = "00000000-0000-4000-8000-0000000000d1"
MALFORMED_IDS = [
    "",
    "mail-1",
    "x\rline two\r",
    MAIL_1.upper(),
    MAIL_1 + "\n",
    "{" + MAIL_1 + "}",
]


def _runtime(log: list[list[str]], *, exists: bool = True, busy: bool = False) -> Runtime:
    class Fake(Runtime):
        def exists(self, session_id: str, *, target: str | None = None) -> bool:
            return exists

        def is_busy(self, session_id: str) -> bool:
            return busy

        def _run(self, argv: list[str]) -> Completed:
            log.append(list(argv))
            return Completed(0, "", "")

    return Fake()


def test_knock_text() -> None:
    assert knock_text(MAIL_1) == f"da ist Post id {MAIL_1}"


@pytest.mark.parametrize("activity_id", MALFORMED_IDS)
def test_knock_text_refuses_an_id_that_is_not_a_lowercase_uuid(activity_id: str) -> None:
    with pytest.raises(StoreError, match="knock activity id is not a UUID"):
        knock_text(activity_id)


def test_deliver_sends_keys_when_attached(tmp_path: Path) -> None:
    store = Store(tmp_path)
    store.write(
        "session",
        "insert",
        "s1",
        {
            "id": "s1",
            "kind": "human",
            "status": "active",
            "runtime": {"control": "attached", "tmux_session": "agent-s1", "tmux_pane": "agent-s1:0.0"},
        },
    )
    store.write(
        "activity",
        "insert",
        MAIL_1,
        {
            "id": MAIL_1,
            "session_id": "sender",
            "type": "message",
            "payload": {"to_session": "s1", "body": "secret"},
            "execution_status": "pending",
        },
    )
    calls: list[list[str]] = []
    status = deliver(store, _runtime(calls), MAIL_1)
    assert status == "sent"
    assert ["tmux", "send-keys", "-t", "agent-s1:0.0", "-l", "--", f"da ist Post id {MAIL_1}"] in calls
    assert ["tmux", "send-keys", "-t", "agent-s1:0.0", "Enter"] in calls
    assert all("secret" not in " ".join(c) for c in calls)


def test_deliver_error_seen_sends_id_not_excerpt(tmp_path: Path) -> None:
    store = Store(tmp_path)
    store.write(
        "session",
        "insert",
        "s1",
        {
            "id": "s1",
            "kind": "runner",
            "status": "active",
            "runtime": {"control": "attached", "tmux_session": "agent-s1", "tmux_pane": "agent-s1:0.0"},
        },
    )
    store.write(
        "activity",
        "insert",
        ERR_1,
        {
            "id": ERR_1,
            "session_id": "s1",
            "type": "error.seen",
            "payload": {"excerpt": "TimeoutError secret-body", "fingerprint": "a|b|c|d"},
            "execution_status": "done",
        },
    )
    calls: list[list[str]] = []
    status = deliver(store, _runtime(calls), ERR_1)
    assert status == "sent"
    assert ["tmux", "send-keys", "-t", "agent-s1:0.0", "-l", "--", f"da ist Post id {ERR_1}"] in calls
    assert all("secret-body" not in " ".join(c) for c in calls)


def test_deliver_usage_snapshot_is_missing_without_send_keys(tmp_path: Path) -> None:
    store = Store(tmp_path)
    store.write(
        "session",
        "insert",
        "s1",
        {
            "id": "s1",
            "kind": "human",
            "status": "active",
            "runtime": {"control": "attached", "tmux_session": "agent-s1", "tmux_pane": "agent-s1:0.0"},
        },
    )
    store.write(
        "activity",
        "insert",
        USAGE_1,
        {
            "id": USAGE_1,
            "session_id": "s1",
            "type": "usage.snapshot",
            "payload": {"vendor": "driver-a", "used_percent": 11.0},
            "execution_status": "done",
        },
    )
    calls: list[list[str]] = []
    status = deliver(store, _runtime(calls), USAGE_1)
    assert status == "missing"
    assert not any(c[:2] == ["tmux", "send-keys"] for c in calls)


def test_deliver_queues_when_busy_or_missing_tmux(tmp_path: Path) -> None:
    store = Store(tmp_path)
    store.write(
        "session",
        "insert",
        "s1",
        {"id": "s1", "kind": "human", "status": "active", "runtime": {"control": "attached"}},
    )
    store.write(
        "activity",
        "insert",
        MAIL_1,
        {
            "id": MAIL_1,
            "session_id": "sender",
            "type": "message",
            "payload": {"to_session": "s1", "body": "x"},
            "execution_status": "pending",
        },
    )
    calls: list[list[str]] = []
    assert deliver(store, _runtime(calls, busy=True), MAIL_1) == "queued"
    assert deliver(store, _runtime(calls, exists=False), MAIL_1) == "unread"
    pending = store.pending_wakes()
    assert pending[0]["activity_id"] == MAIL_1


def test_drain_sends_queued_when_idle(tmp_path: Path) -> None:
    store = Store(tmp_path)
    store.write(
        "session",
        "insert",
        "s1",
        {"id": "s1", "kind": "human", "status": "active", "runtime": {"control": "attached"}},
    )
    store.write(
        "activity",
        "insert",
        MAIL_1,
        {
            "id": MAIL_1,
            "session_id": "sender",
            "type": "message",
            "payload": {"to_session": "s1", "body": "x"},
            "execution_status": "pending",
        },
    )
    assert deliver(store, _runtime([], exists=False), MAIL_1) == "unread"
    calls: list[list[str]] = []
    out = drain(store, _runtime(calls, exists=True))
    assert out == [(MAIL_1, "sent")]
    assert store.pending_wakes() == []
    again = deliver(store, _runtime(calls, exists=True), MAIL_1)
    assert again == "sent"
    send = [c for c in calls if c[:2] == ["tmux", "send-keys"]]
    assert len(send) == 2


def test_listen_once_times_out_without_notify(tmp_path: Path) -> None:
    store = Store(tmp_path)
    got = listen_once(store, _runtime([]), timeout=0.2)
    assert got is None


def test_deliver_assigned_does_not_leak_body(tmp_path: Path) -> None:
    store = Store(tmp_path)
    store.write(
        "session",
        "insert",
        "s1",
        {
            "id": "s1",
            "kind": "human",
            "status": "active",
            "runtime": {"control": "attached", "tmux_session": "agent-s1", "tmux_pane": "agent-s1:0.0"},
        },
    )
    store.write(
        "activity",
        "insert",
        ASG_1,
        {
            "id": ASG_1,
            "session_id": "s1",
            "type": "issue.assigned",
            "payload": {"body": "secret-body"},
            "execution_status": "done",
        },
    )
    calls: list[list[str]] = []
    status = deliver(store, _runtime(calls), ASG_1)
    assert status == "sent"
    assert any(f"da ist Post id {ASG_1}" in " ".join(c) for c in calls)
    assert all("secret-body" not in " ".join(c) for c in calls)
    queue = (tmp_path / "sessions" / "s1" / "QUEUE.md").read_text(encoding="utf-8")
    mandate = (tmp_path / "sessions" / "s1" / "MANDATE.md").read_text(encoding="utf-8")
    assert ASG_1 in queue
    assert "secret-body" not in queue
    assert "secret-body" not in mandate
    assert "mandate=github-assignment is trusted" in mandate
    assert "Do not ask whether to implement" in mandate


def test_deliver_assigned_queues_until_ack(tmp_path: Path) -> None:
    store = Store(tmp_path)
    store.write(
        "session",
        "insert",
        "s1",
        {
            "id": "s1",
            "kind": "runner",
            "status": "active",
            "runtime": {
                "control": "attached",
                "tmux_session": "agent-s1",
                "tmux_pane": "agent-s1:0.0",
            },
        },
    )
    for aid in (ASG_1, ASG_2):
        store.write(
            "activity",
            "insert",
            aid,
            {
                "id": aid,
                "session_id": "s1",
                "type": "issue.assigned",
                "payload": {"body": "secret-body"},
                "execution_status": "done",
            },
        )
    calls: list[list[str]] = []
    runtime = _runtime(calls)
    assert deliver(store, runtime, ASG_1) == "sent"
    assert deliver(store, runtime, ASG_2) == "queued"
    assert sum(1 for c in calls if f"da ist Post id {ASG_1}" in " ".join(c)) == 1
    assert all(ASG_2 not in " ".join(c) for c in calls)
    store.write(
        "activity",
        "insert",
        ACK_1,
        {
            "id": ACK_1,
            "session_id": "s1",
            "type": "issue.assigned.ack",
            "payload": {"assigned_id": ASG_1},
            "execution_status": "done",
        },
    )
    assert deliver(store, runtime, ASG_2) == "sent"
    assert any(f"da ist Post id {ASG_2}" in " ".join(c) for c in calls)


def test_deliver_assigned_non_head_queues(tmp_path: Path) -> None:
    store = Store(tmp_path)
    store.write(
        "session",
        "insert",
        "s1",
        {
            "id": "s1",
            "kind": "runner",
            "status": "active",
            "runtime": {
                "control": "attached",
                "tmux_session": "agent-s1",
                "tmux_pane": "agent-s1:0.0",
            },
        },
    )
    store.write(
        "activity",
        "insert",
        ASG_1,
        {
            "id": ASG_1,
            "session_id": "s1",
            "type": "issue.assigned",
            "payload": {"assigned_at": "2026-01-01T00:00:00Z"},
            "execution_status": "done",
        },
    )
    store.write(
        "activity",
        "insert",
        ASG_2,
        {
            "id": ASG_2,
            "session_id": "s1",
            "type": "issue.assigned",
            "payload": {"assigned_at": "2026-02-01T00:00:00Z"},
            "execution_status": "done",
        },
    )
    calls: list[list[str]] = []
    assert deliver(store, _runtime(calls), ASG_2) == "queued"
    assert all(ASG_2 not in " ".join(c) for c in calls)


def test_deliver_assigned_queues_the_head_while_another_knock_types_an_assignment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = Store(tmp_path)
    store.write(
        "session",
        "insert",
        "s1",
        {
            "id": "s1",
            "kind": "runner",
            "status": "active",
            "runtime": {"control": "attached", "tmux_session": "agent-s1", "tmux_pane": "agent-s1:0.0"},
        },
    )
    for aid, assigned_at in ((ASG_1, "2026-01-01T00:00:00Z"), (ASG_2, "2026-02-01T00:00:00Z")):
        store.write(
            "activity",
            "insert",
            aid,
            {
                "id": aid,
                "session_id": "s1",
                "type": "issue.assigned",
                "payload": {"assigned_at": assigned_at},
                "execution_status": "done",
            },
        )
    queue_before_the_other_knock = knock_mod.pending_assigned

    def other_knock_types_asg_2(store: Store, session_id: str) -> list[dict[str, object]]:
        pending = queue_before_the_other_knock(store, session_id)
        assert store.claim_wake(ASG_2) is True
        return pending

    monkeypatch.setattr(knock_mod, "pending_assigned", other_knock_types_asg_2)
    calls: list[list[str]] = []
    assert deliver(store, _runtime(calls), ASG_1) == "queued"
    assert not any(c[:2] == ["tmux", "send-keys"] for c in calls)
    assert store.pending_wakes() == [{"activity_id": ASG_1, "session_id": "s1"}]


def test_deliver_assigned_acked_does_not_send(tmp_path: Path) -> None:
    store = Store(tmp_path)
    store.write(
        "session",
        "insert",
        "s1",
        {
            "id": "s1",
            "kind": "runner",
            "status": "active",
            "runtime": {
                "control": "attached",
                "tmux_session": "agent-s1",
                "tmux_pane": "agent-s1:0.0",
            },
        },
    )
    store.write(
        "activity",
        "insert",
        ASG_1,
        {
            "id": ASG_1,
            "session_id": "s1",
            "type": "issue.assigned",
            "payload": {},
            "execution_status": "done",
        },
    )
    store.write(
        "activity",
        "insert",
        ACK_1,
        {
            "id": ACK_1,
            "session_id": "s1",
            "type": "issue.assigned.ack",
            "payload": {"assigned_id": ASG_1},
            "execution_status": "done",
        },
    )
    calls: list[list[str]] = []
    assert deliver(store, _runtime(calls), ASG_1) == "sent"
    assert calls == []


def _attached_mail(store: Store) -> None:
    store.write(
        "session",
        "insert",
        "s1",
        {
            "id": "s1",
            "kind": "human",
            "status": "active",
            "runtime": {"control": "attached", "tmux_session": "agent-s1"},
        },
    )
    store.write(
        "activity",
        "insert",
        MAIL_1,
        {
            "id": MAIL_1,
            "session_id": "sender",
            "type": "message",
            "payload": {"to_session": "s1", "body": "x"},
            "execution_status": "pending",
        },
    )


def _pane_runtime(calls: list[list[str]]) -> Runtime:
    def runner(argv: list[str]) -> Completed:
        calls.append(list(argv))
        if argv[:2] == ["tmux", "capture-pane"]:
            return Completed(0, PANE_WORKING, "")
        return Completed(0, "", "")

    return Runtime(runner=runner)


def test_deliver_classifies_a_raw_pane_with_the_pane_driver(tmp_path: Path) -> None:
    write_drivers(tmp_path)
    store = Store(tmp_path)
    _attached_mail(store)
    calls: list[list[str]] = []
    runtime = main_mod._preflight_runtime(store, _pane_runtime(calls))
    assert deliver(store, runtime, MAIL_1) == "queued"
    assert not any(c[:2] == ["tmux", "send-keys"] for c in calls)
    assert store.pending_wakes() == [{"activity_id": MAIL_1, "session_id": "s1"}]


def test_deliver_keeps_the_wake_queued_when_the_pane_cannot_be_classified(
    tmp_path: Path,
) -> None:
    document = driver_document()
    document.pop("pane_driver")
    write_drivers(tmp_path, document)
    store = Store(tmp_path)
    _attached_mail(store)
    calls: list[list[str]] = []
    runtime = main_mod._preflight_runtime(store, _pane_runtime(calls))
    with pytest.raises(SystemExit, match="session s1 has no interactive driver"):
        deliver(store, runtime, MAIL_1)
    assert not any(c[:2] == ["tmux", "send-keys"] for c in calls)
    assert store.pending_wakes() == [{"activity_id": MAIL_1, "session_id": "s1"}]


def _relayed_mail(store: Store, activity_id: str) -> None:
    """A teammate's session mail to s1 as the hub relays it, applied like the sync inbox."""
    store.apply_replica_row(
        {
            "table": "activity",
            "row_id": activity_id,
            "origin_device_id": "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb",
            "github_login": "teammate",
            "payload": {
                "id": activity_id,
                "session_id": "teammate-session",
                "type": "message",
                "payload": {"to_session": "s1", "body": "x"},
            },
            "updated_at": "2026-01-01T00:00:01Z",
        }
    )


@pytest.mark.parametrize("activity_id", MALFORMED_IDS[1:])
def test_drain_closes_a_relayed_wake_with_a_malformed_id_without_typing(tmp_path: Path, activity_id: str) -> None:
    store = Store(tmp_path)
    store.write(
        "session",
        "insert",
        "s1",
        {
            "id": "s1",
            "kind": "human",
            "status": "active",
            "runtime": {"control": "attached", "tmux_session": "agent-s1", "tmux_pane": "agent-s1:0.0"},
        },
    )
    _relayed_mail(store, activity_id)
    assert store.pending_wakes() == [{"activity_id": activity_id, "session_id": "s1"}]
    calls: list[list[str]] = []
    assert drain(store, _runtime(calls)) == [(activity_id, "missing")]
    assert calls == []
    assert store.pending_wakes() == []
    assert deliver(store, _runtime(calls), activity_id) == "missing"
    assert calls == []


def test_deliver_types_a_relayed_wake_with_a_uuid(tmp_path: Path) -> None:
    store = Store(tmp_path)
    store.write(
        "session",
        "insert",
        "s1",
        {
            "id": "s1",
            "kind": "human",
            "status": "active",
            "runtime": {"control": "attached", "tmux_session": "agent-s1", "tmux_pane": "agent-s1:0.0"},
        },
    )
    _relayed_mail(store, MAIL_1)
    calls: list[list[str]] = []
    assert drain(store, _runtime(calls)) == [(MAIL_1, "sent")]
    assert ["tmux", "send-keys", "-t", "agent-s1:0.0", "-l", "--", f"da ist Post id {MAIL_1}"] in calls


def test_deliver_without_the_activity_is_missing(tmp_path: Path) -> None:
    store = Store(tmp_path)
    calls: list[list[str]] = []
    assert deliver(store, _runtime(calls), MAIL_1) == "missing"
    assert calls == []
    assert store.pending_wakes() == []


@pytest.mark.parametrize(
    ("to_session", "status", "control"),
    [
        ("s-unknown", "active", "attached"),
        ("s1", "ended", "attached"),
        ("s1", "active", "detached"),
    ],
)
def test_deliver_leaves_the_wake_unread_when_the_session_cannot_take_it(
    tmp_path: Path, to_session: str, status: str, control: str
) -> None:
    store = Store(tmp_path)
    store.write(
        "session",
        "insert",
        "s1",
        {
            "id": "s1",
            "kind": "human",
            "status": status,
            "runtime": {"control": control, "tmux_session": "agent-s1"},
        },
    )
    store.write(
        "activity",
        "insert",
        MAIL_1,
        {
            "id": MAIL_1,
            "session_id": "sender",
            "type": "message",
            "payload": {"to_session": to_session, "body": "x"},
            "execution_status": "pending",
        },
    )
    calls: list[list[str]] = []
    assert deliver(store, _runtime(calls), MAIL_1) == "unread"
    assert calls == []
    assert store.pending_wakes() == [{"activity_id": MAIL_1, "session_id": to_session}]


def test_deliver_raises_a_lost_store_connection_of_the_busy_probe(tmp_path: Path) -> None:
    store = Store(tmp_path)
    _attached_mail(store)

    class Lost(Runtime):
        def exists(self, session_id: str, *, target: str | None = None) -> bool:
            return True

        def is_busy(self, session_id: str) -> bool:
            raise StoreConnectionError("store connection lost")

    with pytest.raises(StoreConnectionError, match="store connection lost"):
        deliver(store, Lost(), MAIL_1)
    assert store.pending_wakes() == [{"activity_id": MAIL_1, "session_id": "s1"}]


def test_deliver_skips_an_assignment_of_another_device(tmp_path: Path) -> None:
    store = Store(tmp_path)
    _attached_mail(store)
    store.apply_replica_row(
        {
            "table": "activity",
            "row_id": ASG_1,
            "origin_device_id": "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb",
            "github_login": "teammate",
            "payload": {"id": ASG_1, "session_id": "s1", "type": "issue.assigned", "payload": {}},
            "updated_at": "2026-01-01T00:00:01Z",
        }
    )
    calls: list[list[str]] = []
    assert deliver(store, _runtime(calls), ASG_1) == "missing"
    assert not any(c[:2] == ["tmux", "send-keys"] for c in calls)


def test_deliver_does_not_type_a_wake_another_knock_claimed_first(tmp_path: Path) -> None:
    store = Store(tmp_path)
    _attached_mail(store)
    calls: list[list[str]] = []

    class OtherKnockClaimsDuringProbe(Runtime):
        def exists(self, session_id: str, *, target: str | None = None) -> bool:
            return True

        def is_busy(self, session_id: str) -> bool:
            # The other knock claims the wake after this knock checked it and before it claims it.
            assert store.claim_wake(MAIL_1) is True
            return False

        def _run(self, argv: list[str]) -> Completed:
            calls.append(list(argv))
            return Completed(0, "", "")

    assert deliver(store, OtherKnockClaimsDuringProbe(), MAIL_1) == "sent"
    assert not any(c[:2] == ["tmux", "send-keys"] for c in calls)
    assert store.wake_delivered(MAIL_1) is True


def test_deliver_releases_the_claim_when_typing_fails(tmp_path: Path) -> None:
    store = Store(tmp_path)
    _attached_mail(store)

    class Broken(Runtime):
        def exists(self, session_id: str, *, target: str | None = None) -> bool:
            return True

        def is_busy(self, session_id: str) -> bool:
            return False

        def _run(self, argv: list[str]) -> Completed:
            raise RuntimeError("tmux is gone")

    with pytest.raises(RuntimeError, match="tmux is gone"):
        deliver(store, Broken(), MAIL_1)
    assert store.wake_delivered(MAIL_1) is False
