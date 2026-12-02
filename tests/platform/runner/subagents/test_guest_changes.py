"""U-RUN-guest-changes: a gate names a guest contract change, the golden record holds the changes of its guest
(ADR-491): `subagents.guest_features.Change`, `supports` and `current_guest` against a real store."""

from __future__ import annotations

import asyncio
import re
from datetime import UTC, datetime
from pathlib import Path

import pytest

from agent_guest import contract_version
from agent_runner.profiles import session_request as profiles_request
from agent_runner.rules import session_request as rules_request
from agent_runner.store.pool import open_pool
from agent_runner.subagents import guest_features
from agent_runner.subagents.guest_features import Change
from agent_runner.vm import records as vm_records


@pytest.fixture
def ledger(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """A tree whose change files are `HOT-1` and `HOT-2`."""
    for name in ("base", "HOT-1", "HOT-2"):
        (tmp_path / f"{name}.json").write_text("{}", encoding="utf-8")
    monkeypatch.setattr(contract_version, "DIRECTORY", tmp_path)
    return tmp_path


def test_a_gate_names_a_change_file_of_this_tree(ledger: Path) -> None:
    assert Change("HOT-1").name == "HOT-1"
    message = (
        f"guest change 'HOT-9': no HOT-9.json in {ledger}; a gate names the change file of its pull request "
        "(scripts/guest_version.py --record)"
    )
    with pytest.raises(ValueError, match=f"^{re.escape(message)}$"):
        Change("HOT-9")


def test_what_a_guest_of_a_golden_record_supports(ledger: Path) -> None:
    del ledger
    assert guest_features.supports(None, (0, 3, 0)) is False
    assert guest_features.supports(None, Change("HOT-1")) is False
    # a golden of the former rule: every version gate up to 0.32.0, no named change
    old: tuple[str, list[str]] = ("0.32.0", [])
    assert guest_features.supports(old, guest_features.INSTRUCTION_WAITING) is True
    assert guest_features.supports(old, Change("HOT-1")) is False
    new = ("0.33.0", ["HOT-2"])  # merged first, HOT-2 is the 33rd version: HOT-1 is still missing
    assert guest_features.supports(new, Change("HOT-2")) is True
    assert guest_features.supports(new, Change("HOT-1")) is False
    assert guest_features.supports(("0.24.0", []), guest_features.RESOURCES) is False


def test_the_version_gates_are_closed(ledger: Path) -> None:
    """A gate after 0.32.0 would name whichever change was merged first; a new gate before it, such as 0.25.0 for a
    change of December 2026, would also hold for every golden from 0.25.0 to 0.32.0 without that change."""
    del ledger
    named = {
        guest_features.CURRENT,
        guest_features.NAMES,
        guest_features.FORKS,
        guest_features.START_ANSWER,
        guest_features.KNOWN_EXPORT,
        guest_features.FILE_MODES,
        guest_features.RESOURCES,
        guest_features.INSTRUCTION_WAITING,
        profiles_request.PROFILE_GUEST,
        rules_request.RULES_GUEST,
    }
    assert named == guest_features.VERSION_GATES
    assert max(guest_features.VERSION_GATES) <= contract_version.base() == (0, 32, 0)
    assert guest_features.gate(guest_features.RESOURCES) == guest_features.RESOURCES
    assert guest_features.gate(Change("HOT-1")) == Change("HOT-1")
    message = (
        "guest version gate 0.33.0: the version gates are closed (VERSION_GATES); a new gate names its change, "
        'Change("<NAME>") (ADR-491)'
    )
    with pytest.raises(ValueError, match=f"^{re.escape(message)}$"):
        guest_features.knows("0.40.0", (0, 33, 0))
    for gate in ((0, 25, 1), (0, 27, 0), (0, 31, 0), (0, 33, 0), (1, 0, 0)):
        for guest in (("0.40.0", ["HOT-1"]), None):  # also before the answer for a VM without a golden record
            with pytest.raises(ValueError, match=r"^guest version gate \d"):
                guest_features.supports(guest, gate)
    assert profiles_request.knows_profiles("0.4.0") is True  # through `knows`, where the gates are closed


def test_the_changes_come_from_the_golden_of_the_vm(ledger: Path, store_dsn: str) -> None:
    del ledger

    async def main() -> None:
        pool = await open_pool(store_dsn, max_size=2)
        try:
            async with pool.connection() as conn:
                await conn.execute(
                    "INSERT INTO runner.golden (version, lima_name, claude_version, guest_version, image_digest,"
                    " state) VALUES ('old', 'golden-old', '2.1.330', '0.32.0', 'sha256:x', 'retired')"
                )
                await conn.execute(
                    "INSERT INTO runner.golden (version, lima_name, claude_version, guest_version, guest_changes,"
                    " image_digest, state) VALUES ('new', 'golden-new', '2.1.330', '0.33.0', %s, 'sha256:x',"
                    " 'ready')",
                    (["HOT-2"],),
                )
            for n, golden in ((10, "old"), (11, "new")):
                await vm_records.insert(
                    pool,
                    vm_id=f"vm-{n:08x}",
                    lima_name=f"lima-{n}",
                    golden_version=golden,
                    state="running",
                    token_sha256="0" * 64,
                    cpus=2,
                    memory_mib=4096,
                    created_at=datetime(2026, 12, 2, tzinfo=UTC),
                )
            hot1, hot2 = Change("HOT-1"), Change("HOT-2")
            assert await guest_features.current_guest(pool, "vm-0000000a", hot2) is False  # default: no changes
            assert await guest_features.current_guest(pool, "vm-0000000a", guest_features.RESOURCES) is True
            assert await guest_features.current_guest(pool, "vm-0000000b", hot2) is True
            assert await guest_features.current_guest(pool, "vm-0000000b", hot1) is False
            assert await guest_features.current_guest(pool, "vm-0000000c", hot2) is False  # unknown VM
            assert await guest_features.current_guest(pool, None, hot1) is True  # a new VM of the current golden
            for vm_id in (None, "vm-0000000b"):  # a version gate after 0.32.0 fails before any answer
                with pytest.raises(ValueError, match=r"^guest version gate 0\.33\.0: "):
                    await guest_features.current_guest(pool, vm_id, (0, 33, 0))
            async with pool.connection() as conn:
                assert await guest_features.current_guest(conn, "vm-0000000b", hot2) is True
                assert await guest_features.current_guest(conn, "vm-0000000b", hot1) is False
        finally:
            await pool.close()

    asyncio.run(main())
