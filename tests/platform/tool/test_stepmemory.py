"""What the pairing remembers of a confirmation the person was asked for in the tool's own upkeep (`stepmemory`,
ADR-5858): when it holds a step back, when it ends, and that no state of its file or lock stops a command."""

from __future__ import annotations

import fcntl
import json
import os
import stat
import time
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, cast

import pytest

from agent_platform import hub, stepmemory
from agent_platform.errors import PlatformError
from agent_platform.hub import AgentClient
from agent_platform.state import Home
from agent_platform.stepmemory import ROTATE, StepMemory
from agent_runner.crypto.encoding import format_time
from agent_runner.sync.http import encode_body

AGENT = "0193d5c4-8f00-7000-8000-000000000002"
IDENT = "0193d5c4-8f00-7000-8000-000000000001"
KEY = f"POST {ROTATE}"
BODY = {"wraps": ["ü", 1], "epoch": 2, "replaced": []}


def at(seconds: float) -> str:
    return format_time(datetime.now(UTC) + timedelta(seconds=seconds))


def required(ident: str = IDENT, expires: str | None = None) -> PlatformError:
    detail: dict[str, object] = {"confirmation_id": ident, "expires_at": expires or at(300)}
    return hub.refused("confirmation_required", 403, None, detail)


class Client:
    """The client of the block: each write answers the next of `answers`, each look the present `state`."""

    def __init__(self, *answers: dict[str, Any] | PlatformError) -> None:
        self.wait_confirmation = True
        self.answers = list(answers)
        self.state: str | PlatformError = "open"
        self.sent: list[tuple[str, str, object]] = []
        self.looks = 0

    def call(self, method: str, path: str, body: object | None = None) -> dict[str, Any]:
        assert self.wait_confirmation is False
        self.sent.append((method, path, body))
        answer = self.answers.pop(0)
        if isinstance(answer, PlatformError):
            raise answer
        return answer

    def confirmation_state(self, ident: str, expires_at: object) -> str:
        self.looks += 1
        if isinstance(self.state, PlatformError):
            raise self.state
        return self.state


@pytest.fixture
def home(tmp_path: Path) -> Home:
    found = Home(tmp_path / "home", "/usr/bin/security", False)
    found.ensure_dir()
    return found


def memory(home: Home, client: Client, agent: str = AGENT) -> StepMemory:
    return StepMemory(home, agent, cast(AgentClient, client))


def refusal(found: StepMemory, body: object = BODY, path: str = ROTATE) -> PlatformError:
    with pytest.raises(PlatformError) as caught:
        found.send("POST", path, body)
    return caught.value


def remembered(home: Home, **changes: object) -> None:
    """An open confirmation in the file, stored now and open for five minutes but for `changes`."""
    entry = {"confirmation_id": IDENT, "expires_at": at(300), "stored_at": at(-1), **changes}
    home.save_steps({"agent_id": AGENT, "steps": {KEY: entry}})


def test_an_open_confirmation_is_reported_like_a_fresh_one(home: Home) -> None:
    client = Client(required())
    fresh = refusal(memory(home, client))
    again = refusal(memory(home, client), {"another": "body"})
    assert again.to_json() == fresh.to_json()
    assert again.fields["confirmation_id"] == IDENT
    assert len(client.sent) == 1
    assert client.wait_confirmation is True


def test_a_declined_confirmation_is_reported_until_it_expires(home: Home) -> None:
    client = Client({"ok": 1})
    client.state = "declined"
    remembered(home)
    assert refusal(memory(home, client)).fields["reason"] == "confirmation_declined"
    assert client.sent == []
    remembered(home, expires_at=at(-0.001))
    assert memory(home, client).send("POST", ROTATE, BODY) == {"ok": 1}


@pytest.mark.parametrize("state", ["used", "expired", "unknown", "confirmed"])
def test_a_confirmation_that_is_over_holds_nothing_back(home: Home, state: str) -> None:
    client = Client({"ok": 1})
    client.state = state
    remembered(home)
    assert memory(home, client).send("POST", ROTATE, BODY) == {"ok": 1}
    assert home.load_steps()["steps"] == {}


@pytest.mark.parametrize(
    "changes",
    [
        {"expires_at": at(-1)},
        {"stored_at": at(-301), "expires_at": at(9_000)},
        {"stored_at": at(86_400), "expires_at": at(86_700)},
        {"stored_at": "yesterday"},
        {"expires_at": None},
        {"confirmation_id": 7},
    ],
    ids=["expired", "older than it may live", "stored in the future", "no time", "no expiry", "no ID"],
)
def test_no_clock_and_no_entry_holds_a_step_back_longer(home: Home, changes: dict[str, object]) -> None:
    """Also while the hub would still call it open: the state is not even read."""
    client = Client({"ok": 1})
    remembered(home, **changes)
    assert memory(home, client).send("POST", ROTATE, BODY) == {"ok": 1}
    assert client.looks == 0


def test_a_state_nobody_answered_fails_the_step_and_keeps_the_memory(home: Home) -> None:
    client = Client()
    client.state = PlatformError("hub_unreachable")
    remembered(home)
    assert refusal(memory(home, client)).code == "hub_unreachable"
    assert client.sent == []
    assert KEY in home.load_steps()["steps"]


def test_a_lost_answer_keeps_the_memory_and_every_other_one_ends_it(home: Home) -> None:
    for error, kept in (
        (PlatformError("hub_timeout"), True),
        (hub.declined(), True),
        (hub.refused("version_conflict", 409), False),
    ):
        client = Client(error)
        client.state = "confirmed"
        remembered(home)
        refusal(memory(home, client))
        assert (KEY in home.load_steps()["steps"]) is kept


LOG = "/v1/orgs/0193d5c4-8f00-7000-8000-000000000009/log"
"""A path that takes bodies of both kinds: an entry that is a step of the person, and one that is none."""


def test_another_body_to_the_same_path_is_still_sent(home: Home, capsys: pytest.CaptureFixture[str]) -> None:
    """An open confirmation of one entry holds back no other entry, and the same entry meets it at the hub."""
    client = Client(required(), {"ok": 1}, required())
    found = memory(home, client)
    asked = refusal(found, {"entry": "gated"}, LOG)
    assert asked.fields["next"] == stepmemory.NEXT + stepmemory.NEXT_AGAIN
    assert f"POST {LOG} waits for your user until" in capsys.readouterr().err
    assert found.send("POST", LOG, {"entry": "free"}) == {"ok": 1}
    assert refusal(found, {"entry": "gated"}, LOG).fields["confirmation_id"] == IDENT
    assert [body for _method, _path, body in client.sent] == [{"entry": "gated"}, {"entry": "free"}, {"entry": "gated"}]
    assert (client.looks, home.load_steps()) == (0, {})


def test_a_write_outside_the_memory_fails_as_the_hub_answers(home: Home) -> None:
    found = memory(home, Client(hub.declined(), hub.refused("version_conflict", 409)))
    assert refusal(found, None, LOG).fields["next"] == stepmemory.NEXT_DECLINED
    conflict = refusal(found, None, LOG)
    assert conflict.to_json() == hub.refused("version_conflict", 409).to_json()


def test_another_write_leaves_the_memory_of_the_rotation(home: Home) -> None:
    client = Client(required(), {"ok": 1})
    found = memory(home, client)
    refusal(found)
    assert found.send("DELETE", ROTATE, None) == {"ok": 1}
    assert set(home.load_steps()["steps"]) == {KEY}


def test_the_rotation_keeps_its_exact_body(home: Home) -> None:
    client = Client(required())
    found = memory(home, client)
    assert refusal(found).fields["next"] == stepmemory.NEXT + stepmemory.NEXT_KEPT
    assert found.confirmed("POST", ROTATE) is None  # still open
    client.state = "confirmed"
    kept = memory(home, client).confirmed("POST", ROTATE)
    assert encode_body(kept) == encode_body(BODY)
    assert stat.S_IMODE(home.steps_file.stat().st_mode) == 0o600


def test_a_body_over_the_limit_is_not_kept(home: Home, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(stepmemory, "BODY_MAX", len(encode_body(BODY)) - 1)
    client = Client(required())
    for _ in range(2):  # fresh, then held back: no later command completes it, so the one that waits is named
        told = str(refusal(memory(home, client)).fields["next"])
        assert told == stepmemory.NEXT + stepmemory.NEXT_NOT_KEPT
        assert "agent-platform credentials rotate" in told
    assert len(client.sent) == 1
    client.state = "confirmed"
    assert memory(home, client).confirmed("POST", ROTATE) is None
    assert home.load_steps()["steps"][KEY]["confirmation_id"] == IDENT


@pytest.mark.parametrize("body", ["{", "[]", 7])
def test_a_kept_body_that_is_none_is_no_body(home: Home, body: object) -> None:
    client = Client()
    client.state = "confirmed"
    remembered(home, body=body)
    assert memory(home, client).confirmed("POST", ROTATE) is None


def test_a_refusal_without_an_id_or_an_expiry_is_not_remembered(home: Home) -> None:
    client = Client(hub.refused("confirmation_required", 403, None, {"confirmation_id": "x"}))
    assert refusal(memory(home, client)).fields["reason"] == "confirmation_required"
    assert home.load_steps() == {}


def unsound(home: Home, kind: str) -> None:
    remembered(home)
    path = home.steps_file
    if kind == "mode":
        path.chmod(0o644)
    elif kind == "symlink":
        path.rename(home.path / "elsewhere")
        path.symlink_to(home.path / "elsewhere")
    else:
        path.write_text({"no JSON": "{", "no object": "[]", "no steps": json.dumps({"agent_id": AGENT})}[kind])


@pytest.mark.parametrize("kind", ["mode", "symlink", "no JSON", "no object", "no steps"])
def test_an_unsound_file_counts_as_empty_and_is_replaced(home: Home, kind: str) -> None:
    unsound(home, kind)
    refusal(memory(home, Client(required())))
    assert home.load_steps()["steps"][KEY]["confirmation_id"] == IDENT
    assert not home.steps_file.is_symlink()


def test_the_memory_of_another_agent_holds_nothing_back(home: Home) -> None:
    remembered(home)
    assert memory(home, Client({"ok": 1}), IDENT).send("POST", ROTATE, BODY) == {"ok": 1}


def test_a_file_that_cannot_be_written_loses_the_memory_only(home: Home, monkeypatch: pytest.MonkeyPatch) -> None:
    def full(self: Home, data: object) -> None:
        raise OSError("no space left")

    monkeypatch.setattr(Home, "save_steps", full)
    assert refusal(memory(home, Client(required()))).fields["confirmation_id"] == IDENT


def test_a_deleted_pairing_takes_its_memory_along(home: Home) -> None:
    remembered(home)
    home.delete(None, None)
    assert not home.steps_file.exists()


@pytest.fixture
def held_elsewhere(home: Home, monkeypatch: pytest.MonkeyPatch) -> Iterator[int]:
    """Another holder of the lock (a lock belongs to the open file, so this process can play it)."""
    monkeypatch.setattr(stepmemory, "LOCK_WAIT_S", 0.2)
    descriptor = os.open(home.path / stepmemory.LOCK_FILE, os.O_RDWR | os.O_CREAT, 0o600)
    fcntl.flock(descriptor, fcntl.LOCK_EX)
    yield descriptor
    os.close(descriptor)


@pytest.mark.usefixtures("held_elsewhere")
def test_a_lock_that_stays_held_stops_nothing(home: Home) -> None:
    """One bounded wait for the whole block, then the request goes out without the lock."""
    found = memory(home, Client({"n": 1}, {"n": 2}))
    started = time.monotonic()
    assert found.send("POST", ROTATE, BODY) == {"n": 1}
    first = time.monotonic() - started
    assert found.send("POST", ROTATE, BODY) == {"n": 2}
    assert 0.2 <= first < 5
    assert time.monotonic() - started - first < 0.2


def test_the_lock_is_held_around_the_block_and_free_after_it(home: Home) -> None:
    def free() -> bool:
        descriptor = os.open(home.path / stepmemory.LOCK_FILE, os.O_RDWR | os.O_CREAT, 0o600)
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return False
        finally:
            os.close(descriptor)
        return True

    found = memory(home, Client(hub.refused("forbidden", 403)))
    with found.held():
        assert free() is False
        refusal(found)
        assert free() is False  # the request within the block took and freed none of its own
    assert free() is True


@pytest.mark.parametrize("fails", ["open", "flock"])
def test_a_home_without_locks_stops_nothing(home: Home, monkeypatch: pytest.MonkeyPatch, fails: str) -> None:
    if fails == "open":
        (home.path / stepmemory.LOCK_FILE).symlink_to(home.path / "elsewhere")
    else:

        def unsupported(descriptor: int, operation: int) -> None:
            raise OSError("no locks available")

        monkeypatch.setattr("agent_platform.stepmemory.fcntl.flock", unsupported)
    assert memory(home, Client({"ok": 1})).send("POST", ROTATE, BODY) == {"ok": 1}
