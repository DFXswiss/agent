"""The inventory of the hub calls under rule E-87 (ADR-1191 section 7, `docs/platform/hub-call-inventory.md`) lists
every route of the hub and nothing else: its section "Routes" holds exactly the rows `scripts/hub_routes.py` prints
from the routes the app is built from, each with a state of the inventory's forms, and every entry a state names
exists. So a new route, a removed one, or a changed auth class or kind fails here until the inventory names it."""

from __future__ import annotations

import importlib.util
import re
import sys
from pathlib import Path
from types import ModuleType

import pytest

ROOT = Path(__file__).resolve().parents[2]
INVENTORY = ROOT / "docs" / "platform" / "hub-call-inventory.md"
SCRIPT = ROOT / "scripts" / "hub_routes.py"
ROW = re.compile(r"^\| (\S+) \| `([^`]+)` \| (\S+) \| (\S+) \| (.+) \|$")
ENTRY = r"(violation|holds|partly measured) \[([VMP]\d+)\]\(#([vmp]\d+)\)"
STATE = re.compile(rf"^(not measured|open, section 5|{ENTRY}|open, section 5; {ENTRY})$")
PREFIX = {"violation": "V", "holds": "M", "partly measured": "P"}
OPEN = "open, section 5"
SNAPSHOT_OPEN = frozenset(
    {
        # The open calls of ADR-1191 section 5, as they were at its snapshot `develop`
        # fc514f6a84e08204ab09ad45e6d65669b2ae58dd (section 6), derived from that commit: every route section 5 names
        # by method and path, the five WebSockets it names, and every route of the web build of that commit
        # (`agent_hub.static_routes`: its files, the page for every route of its `SPA_ROUTES` and the catch-all).
        # A route that entered `develop` later is no open call (section 6: only the owner adds one), so this list is
        # frozen; two of its pages no longer exist (`/o/{org}/repos/manage`, `/o/{org}/repos/{watch}`).
        ("GET", "/"),
        ("GET", "/agents.md"),
        ("GET", "/app"),
        ("GET", "/assets/{name:path}"),
        ("GET", "/build-manifest.json"),
        ("GET", "/community"),
        ("GET", "/connect"),
        ("GET", "/downloads/runner/{name}"),
        ("GET", "/icons/{name}"),
        ("GET", "/invite"),
        ("GET", "/login"),
        ("GET", "/manifest.webmanifest"),
        ("GET", "/monitors"),
        ("GET", "/monitors/all"),
        ("GET", "/notifications"),
        ("GET", "/o/{org}"),
        ("GET", "/o/{org}/audit"),
        ("GET", "/o/{org}/billing"),
        ("GET", "/o/{org}/costs"),
        ("GET", "/o/{org}/costs/models"),
        ("GET", "/o/{org}/costs/people"),
        ("GET", "/o/{org}/costs/people/{user}"),
        ("GET", "/o/{org}/costs/people/{user}/models"),
        ("GET", "/o/{org}/costs/tasks"),
        ("GET", "/o/{org}/devices"),
        ("GET", "/o/{org}/github"),
        ("GET", "/o/{org}/members"),
        ("GET", "/o/{org}/messages"),
        ("GET", "/o/{org}/messages/all"),
        ("GET", "/o/{org}/messages/{member}"),
        ("GET", "/o/{org}/messages/{member}/all"),
        ("GET", "/o/{org}/milestones"),
        ("GET", "/o/{org}/milestones/all"),
        ("GET", "/o/{org}/milestones/new"),
        ("GET", "/o/{org}/milestones/{milestone}"),
        ("GET", "/o/{org}/milestones/{milestone}/edit"),
        ("GET", "/o/{org}/milestones/{milestone}/items"),
        ("GET", "/o/{org}/milestones/{milestone}/prs"),
        ("GET", "/o/{org}/milestones/{milestone}/tasks"),
        ("GET", "/o/{org}/monitoring"),
        ("GET", "/o/{org}/monitoring/unassigned"),
        ("GET", "/o/{org}/people"),
        ("GET", "/o/{org}/pulls"),
        ("GET", "/o/{org}/pulls/all"),
        ("GET", "/o/{org}/repos"),
        ("GET", "/o/{org}/repos/all"),
        ("GET", "/o/{org}/repos/manage"),
        ("GET", "/o/{org}/repos/{watch}"),
        ("GET", "/o/{org}/s/{session}"),
        ("GET", "/o/{org}/settings/task-handling"),
        ("GET", "/o/{org}/situation"),
        ("GET", "/o/{org}/skills"),
        ("GET", "/o/{org}/starts"),
        ("GET", "/o/{org}/t/{task}"),
        ("GET", "/o/{org}/tasks"),
        ("GET", "/o/{org}/tasks/all"),
        ("GET", "/o/{org}/w/{wg}"),
        ("GET", "/o/{org}/w/{wg}/all"),
        ("GET", "/o/{org}/w/{wg}/pulls"),
        ("GET", "/o/{org}/w/{wg}/pulls/all"),
        ("GET", "/o/{org}/w/{wg}/settings"),
        ("GET", "/o/{org}/w/{wg}/whiteboard"),
        ("GET", "/o/{org}/whiteboard"),
        ("GET", "/o/{org}/workgroups"),
        ("GET", "/orchestrator"),
        ("GET", "/platform/fleet"),
        ("GET", "/platform/fleet/all"),
        ("GET", "/platform/fleet/{device}"),
        ("GET", "/platform/invites"),
        ("GET", "/recover"),
        ("GET", "/security"),
        ("GET", "/settings"),
        ("GET", "/settings/connections"),
        ("GET", "/settings/connections/vault"),
        ("GET", "/settings/preferences"),
        ("GET", "/subscriptions"),
        ("GET", "/subscriptions/access"),
        ("GET", "/subscriptions/all"),
        ("GET", "/subscriptions/manage"),
        ("GET", "/subscriptions/manage/all"),
        ("GET", "/subscriptions/usage"),
        ("GET", "/subscriptions/usage/all"),
        ("GET", "/subscriptions/usage/people"),
        ("GET", "/subscriptions/usage/{subscription}"),
        ("GET", "/support"),
        ("GET", "/support/{org}/{wg}"),
        ("GET", "/support/{org}/{wg}/{task}"),
        ("GET", "/sw.js"),
        ("POST", "/v1/agent/identity"),
        ("GET", "/v1/device/attachments/{object}/chunks/{index}"),
        ("GET", "/v1/device/contexts/{object}/chunks/{index}"),
        ("PUT", "/v1/device/contexts/{object}/chunks/{index}"),
        ("POST", "/v1/device/host/request"),
        ("POST", "/v1/device/loki/query"),
        ("POST", "/v1/device/outbox"),
        ("POST", "/v1/device/platform-key/wraps"),
        ("POST", "/v1/device/pr-watch"),
        ("GET", "/v1/device/pull"),
        ("POST", "/v1/device/renewal-handovers"),
        ("PUT", "/v1/device/tasks/{task}/monitor/runs/{run}"),
        ("WEBSOCKET", "/v1/device/terminal/{request}"),
        ("WEBSOCKET", "/v1/device/vnc/{request}"),
        ("WEBSOCKET", "/v1/device/ws"),
        ("POST", "/v1/events"),
        ("PUT", "/v1/github-identities/{id}"),
        ("PUT", "/v1/mailboxes/{id}"),
        ("POST", "/v1/me/agents"),
        ("POST", "/v1/me/credentials/rotate"),
        ("POST", "/v1/me/host/poll"),
        ("POST", "/v1/orgs"),
        ("POST", "/v1/orgs/{org}/log"),
        ("PUT", "/v1/personal-rules/{id}"),
        ("POST", "/v1/platform/key"),
        ("GET", "/v1/scopes/{scope_id}/events"),
        ("WEBSOCKET", "/v1/sessions/{session}/terminal/{request}"),
        ("GET", "/v1/stream"),
        ("PUT", "/v1/subscriptions/{id}"),
        ("GET", "/v1/tasks/{task}/logs/{object}/chunks/{index}"),
        ("PUT", "/v1/vault/items/{id}"),
        ("WEBSOCKET", "/v1/vnc/{request}"),
        ("GET", "/v1/workgroups/{wg}/attachments/{object}/chunks/{index}"),
        ("PUT", "/v1/workgroups/{wg}/attachments/{object}/chunks/{index}"),
        ("POST", "/v1/wraps"),
        ("GET", "/{rest:path}"),
    }
)


def _script() -> ModuleType:
    spec = importlib.util.spec_from_file_location("scripts_hub_routes", SCRIPT)
    assert spec is not None
    assert spec.loader is not None
    module = sys.modules.get(spec.name)
    if module is None:
        module = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = module  # its dataclass looks its module up while the module runs
        spec.loader.exec_module(module)
    return module


def _section(text: str, title: str) -> list[str]:
    lines = text.splitlines()
    start = lines.index(f"## {title}") + 1
    end = next((i for i in range(start, len(lines)) if lines[i].startswith("## ")), len(lines))
    return lines[start:end]


def _listed() -> dict[tuple[str, str, str, str], str]:
    rows: dict[tuple[str, str, str, str], str] = {}
    for line in _section(INVENTORY.read_text(encoding="utf-8"), "Routes"):
        found = ROW.match(line)
        if found is None or found.group(1) == "Method":
            continue
        key = (found.group(1), found.group(2), found.group(3), found.group(4))
        assert key not in rows, f"listed twice: {key}"
        rows[key] = found.group(5)
    return rows


def test_the_inventory_lists_exactly_the_routes_of_the_hub() -> None:
    built = {(route.method, route.path, route.auth, route.kind) for route in _script().routes()}
    listed = set(_listed())
    assert sorted(built - listed) == [], "routes of the hub the inventory does not list (scripts/hub_routes.py)"
    assert sorted(listed - built) == [], "rows of the inventory that are no route of the hub (or another auth or kind)"


def test_every_state_has_a_form_of_the_inventory_and_names_an_entry_it_has() -> None:
    text = INVENTORY.read_text(encoding="utf-8")
    entries = set(re.findall(r"^### ([VMPFAC]\d+)$", text, flags=re.MULTILINE))
    named: set[str] = set()
    for key, state in _listed().items():
        assert STATE.match(state), f"{key}: state {state!r} is none of the inventory's forms"
        for kind, entry, anchor in re.findall(ENTRY, state):
            assert entry.startswith(PREFIX[kind]), f"{key}: {kind} names {entry}"
            assert anchor == entry.lower(), f"{key}: {entry} links to #{anchor}"
            assert entry in entries, f"{key}: no entry {entry} in the inventory"
            named.add(entry)
    # every entry of a call is named by a route's state, so an entry never outlives its call
    unused = sorted(entry for entry in entries if entry[0] in "VMP" and entry not in named)
    assert unused == [], f"entries no route names: {unused}"


def test_only_the_open_calls_of_the_snapshot_are_open() -> None:
    """A row is `open, section 5` exactly when its route is an open call of ADR-1191 section 5 at the snapshot
    (`SNAPSHOT_OPEN`): a route that entered `develop` later has the full duty (section 6) and is never marked open
    here, and no open call of the snapshot that still exists is left unmarked."""
    listed = _listed()
    marked = sorted((key[0], key[1]) for key, state in listed.items() if state.split("; ")[0] == OPEN)
    newer = sorted(key for key in marked if key not in SNAPSHOT_OPEN)
    assert newer == [], "routes marked open that ADR-1191 section 5 did not name at its snapshot fc514f6"
    current = {(key[0], key[1]) for key in listed}
    unmarked = sorted(key for key in SNAPSHOT_OPEN & current if key not in marked)
    assert unmarked == [], "open calls of the snapshot the inventory does not mark open"


def test_the_script_prints_the_rows_of_the_inventory(capsys: pytest.CaptureFixture[str]) -> None:
    script = _script()
    assert script.main() == 0
    printed = capsys.readouterr().out.splitlines()
    assert printed == [route.row() for route in script.routes()]
    assert all(ROW.match(f"{line} state |") for line in printed)
