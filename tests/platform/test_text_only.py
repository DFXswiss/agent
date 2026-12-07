"""E-46: the platform stores and transmits text only - no screen, terminal or video recording (KONZEPT E-46).

This suite turns red as soon as a recording comes back anywhere:

- the contracts: no event kind, guest journal kind, stream frame, stream parameter or limit of a recording;
- the guest: no journal kind of a recording, no recorder module, no `pipe-pane`, no asciicast file;
- the runner: no journal handler or outbox event of a recording;
- the hub: the kind matrix refuses every recording kind (`kind_not_allowed`), no watched or batched recording kind;
- the code base: no recording marker (`pipe-pane`, asciicast, `terminal.cast`, screencast or media recorder APIs, a
  video setting of Playwright) outside the files that only remove old recordings, and the terminal emulator only in
  the live screen of "Open in browser" (`XTERM_PLACES`; ADR-647: transmitted live, stored nowhere).

The removal paths themselves (guest start-up, runner outbox purge, hub purge) name the old kind or file on purpose; they
are listed in `ALLOWED` with the reason, and every entry must still be needed (a stale entry fails as well).
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from agent_guest import journal as guest_journal
from agent_guest import limits as guest_limits
from agent_hub.audit import eventbatch
from agent_hub.events import watched
from agent_hub.log import events as hub_events
from agent_runner.crypto.log import events as runner_events
from agent_runner.sessions import journal as runner_journal

ROOT = Path(__file__).resolve().parents[2]
CONTRACTS = ROOT / "contracts"
RECORDING_KIND = re.compile(r"(terminal|screen|video|cast|record(ing)?|capture)$")
"""The last segment of an event or journal kind that would name a recording (`session.terminal`, `x.screen`, ...)."""
MARKERS = (
    "pipe-pane",
    "pipe_pane",
    "asciicast",
    "terminal.cast",
    "session.terminal",
    "getDisplayMedia",
    "MediaRecorder",
    "captureStream",
    "startScreencast",
    "recordVideo",
    "asciinema",
)
XTERM = ("@xterm/", '"xterm"')
"""The terminal emulator of the web client. It was a marker of the recorded terminal view; since the change of E-56 of
2026-12-04 (ADR-647) it draws the live terminal of "Open in browser", which E-46 as clarified 2026-12-04 allows
because nothing of it is stored. It may be named only in `XTERM_PLACES`."""
XTERM_PLACES = frozenset({"web/package.json", "web/src/ui/terminal/xterm.ts"})
SCANNED = ("src", "web/src", "web/package.json", "contracts", "e2e", "scripts", "deploy", "Dockerfile")
SUFFIXES = frozenset({".py", ".ts", ".tsx", ".js", ".mjs", ".json", ".sql", ".sh", ".yml", ".yaml", ".toml", ""})
ALLOWED: dict[str, tuple[str, ...]] = {
    # the guest deletes the journal records and files an older image recorded (E-46)
    "src/agent_guest/journal.py": ("session.terminal",),
    "src/agent_guest/schema.sql": ("session.terminal",),
    "src/agent_guest/control_routes/capture.py": ("terminal.cast",),
    # the runner deletes the outbox items an older runner wrote (E-46)
    "src/agent_runner/sync/outbox.py": ("session.terminal",),
    "src/agent_runner/sessions/journal.py": ("session.terminal",),
    # the hub names the removed kind in the docstring of its watched kinds
    "src/agent_hub/events/watched.py": ("session.terminal",),
    # fixtures that prove a recording kind or frame is refused (they are in `invalid/`)
    "contracts/fixtures/ws/sse/event/invalid/terminal-kind.json": ("session.terminal",),
    "contracts/fixtures/ws/sse/browser_action/invalid/terminal-kind.json": ("session.terminal",),
    "contracts/fixtures/api/device-pull.response/invalid/terminal-event.json": ("session.terminal",),
    "contracts/fixtures/api/events-post.request/invalid/terminal-over-64-kib.json": ("session.terminal",),
    "contracts/fixtures/api/events-post.request/invalid/terminal-kind.json": ("session.terminal",),
    "contracts/fixtures/outbox/event/invalid/terminal-over-64-kib.json": ("session.terminal",),
    "contracts/fixtures/outbox/event/invalid/terminal-kind.json": ("session.terminal",),
    "contracts/fixtures/ws/sse/frame/invalid/terminal.json": ("session.terminal",),
}


DELETION_DIRS = ("src/agent_hub/storage/", "src/agent_hub/db/migrations/", "src/agent_hub/backup/")
"""The hub's deletion of stored recordings and its restore check (#329, HOT-37 part 2: `hub.prune_terminal`,
`hub.event_pruned`, `storage-cleanup --phase terminal`) may name the removed kind - only the kind, nothing else."""


def _allowed(name: str) -> set[str]:
    allowed = set(ALLOWED.get(name, ()))
    if name.startswith(DELETION_DIRS):
        allowed.add("session.terminal")
    return allowed


def _files() -> list[Path]:
    found: list[Path] = []
    for name in SCANNED:
        path = ROOT / name
        if path.is_file():
            found.append(path)
        elif path.is_dir():
            found.extend(
                item
                for item in sorted(path.rglob("*"))
                if item.is_file() and item.suffix in SUFFIXES and "node_modules" not in item.parts
            )
    return found


def _hits() -> dict[str, set[str]]:
    hits: dict[str, set[str]] = {}
    for path in _files():
        text = path.read_text(encoding="utf-8", errors="replace")
        found = {marker for marker in MARKERS if marker in text}
        if found:
            hits[path.relative_to(ROOT).as_posix()] = found
    return hits


def test_no_recording_marker_outside_the_removal_paths() -> None:
    hits = _hits()
    unexpected = {name: sorted(found - _allowed(name)) for name, found in hits.items()}
    assert {name: found for name, found in unexpected.items() if found} == {}
    stale = {name: markers for name, markers in ALLOWED.items() if not set(markers) <= hits.get(name, set())}
    assert stale == {}, "an ALLOWED entry no longer needed: remove it"


def test_the_terminal_emulator_is_only_the_live_screen() -> None:
    """xterm.js is imported by the one module of the live screen and named in the web client's dependencies, nowhere
    else; that screen's parts keep nothing (`web/tests/core/no-recording.test.ts`)."""
    named = {
        path.relative_to(ROOT).as_posix()
        for path in _files()
        if any(marker in path.read_text(encoding="utf-8", errors="replace") for marker in XTERM)
    }
    assert named == XTERM_PLACES


def test_the_scan_finds_a_marker() -> None:
    """The scan itself works: a recording marker in a scanned place is found (guards against an empty scan)."""
    assert "session.terminal" in _hits()["src/agent_guest/journal.py"]
    assert len(_files()) > 1000


def _kind_names(document: object) -> set[str]:
    rows = document["kinds"] if isinstance(document, dict) else []
    return {row["kind"] for row in rows if isinstance(row, dict) and isinstance(row.get("kind"), str)}


def test_the_contracts_have_no_recording_kind_frame_or_limit() -> None:
    def load(name: str) -> object:
        return json.loads((CONTRACTS / name).read_text(encoding="utf-8"))

    kinds = (
        _kind_names(load("enums/event-kinds.json"))
        | _kind_names(load("events/kinds.json"))
        | _kind_names(load("guest/journal/INDEX.json"))
    )
    common = load("common.json")
    assert isinstance(common, dict)
    kinds |= set(common["$defs"]["event_kind"]["enum"])
    assert kinds
    assert {kind for kind in kinds if RECORDING_KIND.search(kind.rsplit(".", 1)[-1])} == set()
    limits = load("enums/event-kinds.json")
    assert isinstance(limits, dict)
    assert limits["size_limits"] == {"default_ct_bytes": 262144}
    channels = load("ws/INDEX.json")
    assert isinstance(channels, dict)
    frames = {frame["type"] for channel in channels["channels"] for frame in channel["from_hub"]}
    assert "terminal" not in frames
    query = load("ws/sse/query.json")
    assert isinstance(query, dict)
    assert "terminal" not in query["properties"]
    assert not (CONTRACTS / "events" / "session.terminal.json").exists()
    assert not (CONTRACTS / "guest" / "journal" / "session.terminal.json").exists()
    assert not (CONTRACTS / "ws" / "sse" / "terminal.json").exists()


def test_the_guest_records_text_only() -> None:
    assert not [kind for kind in guest_journal.KINDS if RECORDING_KIND.search(kind.rsplit(".", 1)[-1])]
    assert set(guest_limits.KIND_BOUNDS) == set(guest_journal.KINDS)
    assert not (ROOT / "src" / "agent_guest" / "recorder.py").exists()
    assert guest_journal.REMOVED_KINDS == ("session.terminal",)


def test_the_runner_sends_text_only() -> None:
    assert "session.terminal" not in runner_journal.HANDLERS
    assert not [kind for kind in runner_journal.EVENT_KINDS if RECORDING_KIND.search(kind.rsplit(".", 1)[-1])]
    assert not [rule.kind for rule in runner_events.KIND_RULES if RECORDING_KIND.search(rule.kind.rsplit(".", 1)[-1])]


@pytest.mark.parametrize("kind", ["session.terminal", "session.screen", "session.video", "browser.recording"])
def test_the_hub_refuses_a_recording_kind(kind: str) -> None:
    for author in ("device", "user"):
        for scope in ("wg", "org"):
            with pytest.raises(Exception, match="kind_not_allowed"):
                hub_events.kind_rule(kind, scope, author)
    assert kind not in watched.KINDS
    assert kind not in eventbatch.BATCHED_KINDS


PLAYWRIGHT_CONFIGS = ("web/playwright.config.ts", "e2e/platform/playwright.config.ts")


def test_no_playwright_run_records_video_or_a_screencast() -> None:
    found = {
        path.relative_to(ROOT).as_posix()
        for name in ("", "web", "e2e/platform")
        for path in (ROOT / name).glob("playwright*.config.ts")
    }
    assert found == set(PLAYWRIGHT_CONFIGS)
    for name in PLAYWRIGHT_CONFIGS:
        config = ROOT / name
        text = config.read_text(encoding="utf-8")
        assert not re.search(r"video:\s*'(on|retain-on-failure|on-first-retry)'", text), config
        assert "trace: 'on" not in text, config
        assert "trace: 'retain-on-failure'" not in text, config
