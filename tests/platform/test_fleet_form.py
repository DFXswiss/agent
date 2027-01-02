"""The stored fleet answer names the form of its fields (`fleet_store.FORM`, contracts/changes/VM-SLOTS.md): a hub
serves only an answer of its own form. This test holds the number to the contract, so a change of the fields is never
forgotten there. It serves no answer either that misses a change of a device it lists."""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import threading
from collections.abc import Iterator
from contextlib import contextmanager, nullcontext
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import pytest

from agent_hub.platform import fleet_pages, fleet_store, routes
from agent_hub.release import cli, rollout

CONTRACT = Path(__file__).resolve().parents[2] / "contracts" / "api" / "platform-fleet.response.json"
REFERENCE = "$ref"
TEXTS = frozenset({"description", "$comment", "title", "examples"})
FORMS = {
    1: "e57c2a1678aab01824513f225e06b6641b22fb0966a00dff962fb7c5eab2b393",
    2: "2e8ffd9c28d502a56b932b44f2d1b22c549844f189528efd84fa01a8804f5d68",
    3: "4ecebffa833dd091affa23f63c5a4135afab5e47d0cc5b80c748076dfdf5b9d1",
    4: "4ecebffa833dd091affa23f63c5a4135afab5e47d0cc5b80c748076dfdf5b9d1",
    5: "e7e2c3e61b48a2e71121f7f44eb51d564bdfa70b1b185a6317960730fe11a911",
    6: "f984b644136c4f200470166a94f2fa5d9f7aa6c80a9a69806916d27440e385ac",
    7: "f9d65f7951ad7f5512d9d2ef739f8ae2244f8fa7b0fff56aa5a0b5af3718400e",
}
"""The form -> the digest of the contract's fields and of every definition they name, without the texts; two forms may
have the same fields and differ in the index stored beside them (`fleet_store.FORM`). Form 5 stayed when the causes of a
held VM became a definition of their own (`vm_upgrade_hold_reason`): the contract allows the same answers, only the name
of the definition is new. Form 6 stayed when the bound of a device's features rose to 88
(contracts/changes/AGENT-FEATURES-BOUND.md): every answer stored before fits the wider lists. Form 7 stayed for the same
reason when a hold could be `set_aside` (contracts/changes/PR-5895.md)."""


def fields(schema: Any, *, names: bool = False) -> Any:
    """`schema` without its texts; `names`: its keys are the names of fields, which are never a text."""
    if isinstance(schema, dict):
        kept = {key: value for key, value in schema.items() if names or key not in TEXTS}
        return {key: fields(value, names=not names and key in ("properties", "$defs")) for key, value in kept.items()}
    if isinstance(schema, list):
        return [fields(item) for item in schema]
    return schema


def references(schema: Any) -> Iterator[str]:
    """Every `$ref` below `schema`."""
    if isinstance(schema, dict):
        for key, value in schema.items():
            if key == REFERENCE and isinstance(value, str):
                yield value
            else:
                yield from references(value)
    elif isinstance(schema, list):
        for item in schema:
            yield from references(item)


def with_definitions(path: Path) -> dict[str, Any]:
    """The fields of the contract at `path` and, by file and name, of every definition of another contract they name,
    directly or through another definition."""
    found = {path.name: fields(json.loads(path.read_text(encoding="utf-8")))}
    open_ = [(path, reference) for reference in references(found[path.name])]
    while open_:
        source, reference = open_.pop()
        name, _, pointer = reference.partition("#")
        target = (source.parent / name).resolve() if name else source
        key = f"{target.name}#{pointer}"
        if target == path or key in found:
            continue
        definition: Any = json.loads(target.read_text(encoding="utf-8"))
        for part in pointer.strip("/").split("/") if pointer else ():
            definition = definition[part]
        found[key] = fields(definition)
        open_ += [(target, further) for further in references(found[key])]
    return found


def test_a_change_of_the_fleet_contract_decides_about_the_form_of_the_stored_answer() -> None:
    found = json.dumps(with_definitions(CONTRACT), sort_keys=True).encode("utf-8")
    digest = hashlib.sha256(found).hexdigest()
    assert FORMS.get(fleet_store.FORM) == digest, (
        "the fields of the fleet answer changed: raise fleet_store.FORM when an answer stored before no longer fits the"
        f" contract, and enter {fleet_store.FORM} or the new number here with {digest}"
    )


def test_an_answer_that_misses_a_change_is_never_served() -> None:
    """Review 2 of #4444: a device changed since the build and nothing laid that over the answer (the hub failed after
    the change was stored). The statement of the read names it in its last column, and the read serves no figure; the
    copy of the answer stays for the next one, so a read after `lay` needs no bytes."""
    built_at = datetime(2026, 12, 29, tzinfo=UTC)
    rows: list[tuple[Any, ...]] = [
        (True, [], 7, built_at, b"{}", b"index", None, None, {"a": "active"}),
        (True, [], 7, built_at, None, None, None, '{"marks": {}}', None),
    ]
    asked: list[Any] = []

    def execute(_statement: str, given: Any, **_named: Any) -> Any:
        asked.append(given[-2:])
        return SimpleNamespace(fetchone=lambda: rows[len(asked) - 1])

    connection = SimpleNamespace(execute=execute, closed=False, autocommit=False)
    pool = SimpleNamespace(connection=lambda: nullcontext(connection))
    copies = fleet_store.Copies()
    user = UUID("0190f000-0000-7000-8000-000000000001")
    assert fleet_store.read(pool, user, copies) is None
    found = fleet_store.read(pool, user, copies)
    assert found is not None
    assert (found.copy.answer, found.moved) == (b"{}", '{"marks": {}}')
    assert asked == [(None, None), (7, built_at)]


def test_a_change_holds_back_only_what_shows_its_device() -> None:
    """Review 2 of #4444: a change nothing laid over the answer makes only those parts unavailable that show the device
    or a number it moves; the lists of another device answer on, and those of the device itself while it stays."""
    mine, other = "0190f000-0000-7000-8000-000000000001", "0190f000-0000-7000-8000-000000000002"

    def held(changed: dict[str, str], part: str, device: str | None = None) -> bool:
        wanted = fleet_pages.asked(part=part, before=None, limit=None, device=device)
        assert wanted is not None
        return fleet_pages.misses(wanted, changed)

    figures = [("summary", None), ("overview", None), ("devices", None), ("device", mine), ("device", other)]
    lists = [(part, device) for part in ("orgs", "vms") for device in (mine, other)]
    for state in ("active", "decertified", "removed"):
        changed = {mine: state}
        assert fleet_pages.misses(None, changed)
        assert fleet_pages.misses(fleet_pages.asked(part=None, before=None, limit="1"), changed)
        assert all(held(changed, part, device) for part, device in figures)
        assert [held(changed, "devices", device) for device in (mine, other)] == [True, False]
        gone = state == "removed"
        assert [held(changed, *found) for found in lists] == [gone, False, gone, False]
        assert held(changed, "vms") is gone
    assert not fleet_pages.misses(None, {})
    assert not any(held({}, part, device) for part, device in [*figures, *lists])


@pytest.mark.parametrize("broken", [False, True])
@pytest.mark.parametrize(("name", "done", "laid"), [("_pause", True, 1), ("_reopen", False, 0), ("_runs", True, 0)])
def test_the_command_of_a_release_lays_its_pause_over_the_answer(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    *,
    name: str,
    done: bool,
    laid: int,
    broken: bool,
) -> None:
    """Review 2 of #4444: a pause or a reopening of a release is laid over the stored answer after its commit, as an
    operator's; a failure there changes neither the outcome nor the exit code."""
    steps: list[str] = []

    @contextmanager
    def committed(_pool: Any) -> Iterator[None]:
        yield
        steps.append("commit")

    def lay(_pool: Any, copies: fleet_store.Copies) -> None:
        assert copies.copy is None
        steps.append("lay")
        if broken:
            raise RuntimeError("no database")

    def work(*_given: Any) -> rollout.Outcome:
        return rollout.Outcome(done, "said")

    pool = SimpleNamespace(close=lambda: steps.append("close"))
    monkeypatch.setattr(cli, "load_config", lambda _environ: SimpleNamespace(database=None))
    monkeypatch.setattr(cli, "open_pool", lambda *_given, **_named: pool)
    monkeypatch.setattr(cli, "transaction", committed)
    monkeypatch.setattr(cli, name, work)
    monkeypatch.setattr(fleet_store, "lay", lay)
    code = cli.command(argparse.Namespace(work=work))
    assert (code, steps) == (0 if done else cli.EXIT_NOT_DONE, ["commit", *["lay"] * laid, "close"])
    out, err = capsys.readouterr()
    assert (out, "(RuntimeError)" in err) == ("said\n", broken and laid == 1)


@pytest.mark.parametrize("cancelled", [False, True])
def test_a_decertification_ends_the_revoked_keys_before_it_is_laid_over_the_answer(
    monkeypatch: pytest.MonkeyPatch, cancelled: bool
) -> None:
    """Review 2 of #4444 (security): the streams of the revoked agent keys end and the hints leave right after the
    commit, whether the lay over the stored answer then raises or blocks until the request is cancelled."""
    steps: list[str] = []
    begun, let_go = threading.Event(), threading.Event()
    device, user = (UUID(f"0190f000-0000-7000-8000-00000000000{number}") for number in (1, 2))
    result = SimpleNamespace(
        state=None,
        decertified=[str(device)],
        appended=[(4, {"type": "device_decertify"})],
        revoked=[(user, device)],
        hints=["hint"],
        support_due="support",
        head=SimpleNamespace(to_json=lambda: {"seq": 4}),
    )

    async def committed(*_given: Any) -> Any:
        steps.append("commit")
        return result

    def lay(*_given: Any) -> None:
        steps.append("lay")
        begun.set()
        if cancelled:
            let_go.wait(30)
        raise RuntimeError("no database")

    monkeypatch.setattr(routes, "in_transaction", committed)
    monkeypatch.setattr(routes, "support_people", SimpleNamespace(wake_for=steps.append))
    monkeypatch.setattr(routes, "org_logs", SimpleNamespace(PLATFORM_LOGS=SimpleNamespace(put=lambda _state: None)))
    monkeypatch.setattr(routes, "candidate_rows", SimpleNamespace(moved=lambda **_given: None))
    monkeypatch.setattr(routes, "publish", lambda *_given: steps.append("decertified"))
    monkeypatch.setattr(routes, "signals", SimpleNamespace(emit=lambda *_given, **_named: steps.append("signal")))
    monkeypatch.setattr(routes, "close_keys", lambda *_given: steps.append("close_keys"))
    monkeypatch.setattr(routes, "orchestrator", SimpleNamespace(publish_hints=lambda _hints: steps.append("hints")))
    monkeypatch.setattr(fleet_store, "lay", lay)
    body: Any = SimpleNamespace(expected_seq=4, entries=[])
    context: Any = SimpleNamespace(clock=lambda: None, config=SimpleNamespace(platform_root_key=b""), pool=None)
    request: Any = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace()))

    async def answered() -> Any:
        asking = asyncio.create_task(routes.append_log(body, context, request))
        try:
            assert await asyncio.to_thread(begun.wait, 30)
            if cancelled:
                asking.cancel()
            return await asking
        finally:
            let_go.set()

    if cancelled:
        with pytest.raises(asyncio.CancelledError):
            asyncio.run(answered())
    else:
        assert asyncio.run(answered()) == {"head": {"seq": 4}}
    assert steps == ["commit", "support", "decertified", "signal", "close_keys", "hints", "lay"]


def test_a_laid_change_keeps_what_the_reads_compare_with(monkeypatch: pytest.MonkeyPatch) -> None:
    """`fleet_store.lay` stores with a change what each changed device held (`fleet.MARK_SQL`), null for one without a
    row: a read compares the devices with exactly that. Without a change it stores nothing."""
    changed = [
        ("a", "active", None, None, None, None, "M5", '["active", null, null, null, null, "M5"]'),
        ("b", None, None, None, None, None, None, None),
    ]
    given: list[Any] = []
    stored: list[Any] = []

    def moved(_index: Any, marks: Any, held: Any) -> str:
        given.append((marks, held))
        return "laid"

    monkeypatch.setattr(fleet_pages, "moved", moved)

    def execute(statement: str, params: Any = None) -> Any:
        if statement == fleet_store.LAY_SQL:
            stored.append(params)
        return SimpleNamespace(fetchall=lambda: changed)

    copy: Any = SimpleNamespace(index=None)
    fleet_store._lay(SimpleNamespace(execute=execute), copy)
    held = {"a": ["active", None, None, None, None, "M5"], "b": None}
    assert given == [({"a": ("active", None, "M5"), "b": (None, None, None)}, held)]
    changed.clear()
    fleet_store._lay(SimpleNamespace(execute=execute), copy)
    assert stored == [("laid", "laid"), (None, None)]


def test_the_digest_covers_the_definitions_of_the_other_contracts() -> None:
    found = with_definitions(CONTRACT)
    assert {"common.json#/$defs/capacity_served", "common.json#/$defs/device_feature_difference"} <= found.keys()
    assert "objects.json#/$defs/memory_use" in found
