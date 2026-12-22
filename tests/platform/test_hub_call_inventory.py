"""The inventory of the hub calls under rule E-87 (ADR-1191 section 7, the index `docs/platform/hub-call-inventory.md`
and its directory `docs/platform/hub-call-inventory/`, read by `tests/platform/hub_call_inventory.py`) lists every
route of the hub and nothing else: its route files hold exactly the rows `scripts/hub_routes.py` prints from the
routes the app is built from, each with a state of the inventory's forms, and every entry a state names exists. So a
new route, a removed one, or a changed auth class or kind fails here until the inventory names it. Every entry file
has the name of its ID and the lines its kind requires, the coverage counts are computed from the files, and every
link into the inventory resolves."""

from __future__ import annotations

import importlib.util
import re
import sys
from pathlib import Path
from types import ModuleType

import pytest

from agent_hub.http.open_calls import OPEN_CALLS
from tests.platform import hub_call_inventory as inventory
from tests.platform import test_docs

ROOT = inventory.ROOT
SCRIPT = ROOT / "scripts" / "hub_routes.py"
ENTRY = r"(violation|holds|partly measured) \[([VMP]\d+)\]\(\.\./([VMP]\d+)\.md\)"
STATE = re.compile(rf"^(not measured|open, section 5|{ENTRY}|open, section 5; {ENTRY})$")
PREFIX = {"violation": "V", "holds": "M", "partly measured": "P"}
OPEN = inventory.OPEN
LINKING = (ROOT / "CONTRIBUTING.md", ROOT / "REVIEW.md")
"""The files outside `docs/` whose links into the inventory are checked as well."""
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


def _listed() -> dict[inventory.RouteKey, str]:
    """The route files of the inventory as (method, path, auth, kind) -> state."""
    return inventory.load().routes


def test_the_inventory_lists_exactly_the_routes_of_the_hub() -> None:
    built = {(route.method, route.path, route.auth, route.kind) for route in _script().routes()}
    listed = set(_listed())
    assert sorted(built - listed) == [], "routes of the hub the inventory does not list (scripts/hub_routes.py)"
    assert sorted(listed - built) == [], "rows of the inventory that are no route of the hub (or another auth or kind)"


def test_every_state_has_a_form_of_the_inventory_and_names_an_entry_it_has() -> None:
    found = inventory.load()
    entries = set(found.entries)
    named: set[str] = set()
    for key, state in found.routes.items():
        assert STATE.match(state), f"{key}: state {state!r} is none of the inventory's forms"
        for kind, entry, target in re.findall(ENTRY, state):
            assert entry.startswith(PREFIX[kind]), f"{key}: {kind} names {entry}"
            assert target == entry, f"{key}: {entry} links to ../{target}.md"
            assert entry in entries, f"{key}: no entry {entry} in the inventory"
            named.add(entry)
    # every entry of a call is named by a route's state, so an entry never outlives its call
    unused = sorted(entry for entry in entries if entry[0] in "VMP" and entry not in named)
    assert unused == [], f"entries no route names: {unused}"


def _write(directory: Path, files: dict[str, str]) -> Path:
    (directory / inventory.ROUTES).mkdir(parents=True)
    for name, text in files.items():
        (directory / name).write_text(text, encoding="utf-8")
    return directory


ROUTE_FILE = (
    f"{inventory.HEADER}\n{inventory.SEPARATOR}\n| GET | `/x/{{task}}` | anon | plain | holds [M8](../M8.md) |\n"
)


def test_an_entry_file_is_named_by_its_id_and_opens_with_it(tmp_path: Path) -> None:
    """One ID has one file: the file name is the ID (a kind of `KINDS`, a number without a leading zero), so a second
    entry of the same ID cannot exist; a malformed name, a heading of another ID and an entry without a list item
    fail."""
    good = {"M8.md": "# M8\n\n- Call: `GET /x/{task}`.\n", "routes/GET_x_task.md": ROUTE_FILE, "README.md": "# x\n"}
    found = inventory.load(_write(tmp_path / "good", good))
    assert found.entries == {"M8": "- Call: `GET /x/{task}`."}
    assert found.routes == {("GET", "/x/{task}", "anon", "plain"): "holds [M8](../M8.md)"}
    assert found.next_free("M") == "M9"
    assert found.next_free("V") == "V1"
    cases = {
        "M08.md": "no entry file name",
        "m8.md": "no entry file name",
        "M8a.md": "no entry file name",
        "X8.md": "no entry file name",
        "M8.txt": "no entry file name",
    }
    for index, (name, reason) in enumerate(cases.items()):
        directory = _write(tmp_path / f"name{index}", {**good, name: "# M8\n\n- Call: `GET /y`.\n"})
        with pytest.raises(inventory.InventoryError, match=reason):
            inventory.load(directory)
    for index, text in enumerate(("# M9\n\n- Call: x.\n", "## M8\n\n- Call: x.\n", "# M8\n- Call: x.\n")):
        with pytest.raises(inventory.InventoryError, match="does not open with the line '# M8'"):
            inventory.load(_write(tmp_path / f"head{index}", {**good, "M8.md": text}))
    with pytest.raises(inventory.InventoryError, match=re.escape("M8.md: no list item")):
        inventory.load(_write(tmp_path / "bare", {**good, "M8.md": "# M8\n\nA call.\n"}))
    (tmp_path / "dir" / "V1.md").mkdir(parents=True)
    with pytest.raises(inventory.InventoryError, match=re.escape("V1.md: neither an entry file nor routes/")):
        inventory.load(_write(tmp_path / "dir", good))


def test_a_route_file_holds_one_row_of_the_row_format_and_is_named_by_it(tmp_path: Path) -> None:
    good = {"M8.md": "# M8\n\n- Call: x.\n"}
    assert inventory.route_file("GET", "/") == "GET_.md"
    assert inventory.route_file("GET", "/{rest:path}") == "GET_rest-path.md"
    assert inventory.route_file("PUT", "/v1/tasks/{task}/modes/{mode}") == "PUT_v1_tasks_task_modes_mode.md"
    with pytest.raises(inventory.InventoryError, match="a path of other characters"):
        inventory.route_file("GET", "/x y")
    row = "| GET | `/x/{task}` | anon | plain | holds [M8](../M8.md) |"
    cases = {
        ROUTE_FILE.replace(row, "| GET | /x/{task} | anon | plain | holds [M8](../M8.md) |"): "without the row format",
        ROUTE_FILE.replace(row, "| GET | `/x/{task}` | anon | plain |"): "without the row format",
        ROUTE_FILE + row + "\n": "not the table header, the separator and one row",
        ROUTE_FILE.removesuffix("\n"): "not the table header, the separator and one row",
        "Prose.\n" + ROUTE_FILE: "not the table header, the separator and one row",
        ROUTE_FILE.replace("/x/{task}", "/x/{other}"): "the file of GET /x/{other} is named GET_x_other.md",
    }
    for index, (text, reason) in enumerate(cases.items()):
        directory = _write(tmp_path / f"case{index}", {**good, "routes/GET_x_task.md": text})
        with pytest.raises(inventory.InventoryError, match=re.escape(reason)):
            inventory.load(directory)


def test_every_entry_has_the_lines_of_its_kind() -> None:
    found = inventory.load()
    assert found.violations()
    assert set(found.entries) == {ident for kind in inventory.KINDS for ident in found.of_kind(kind)}
    assert [problem for ident, text in found.entries.items() for problem in inventory.entry_problems(ident, text)] == []


def test_an_entry_without_the_lines_of_its_kind_fails() -> None:
    assert inventory.entry_problems("M1", "- Since #1: x.\n- Measured: 1 ms.") == ["M1: no line - Call"]
    assert inventory.entry_problems("P1", "- Calls: x.") == []
    assert inventory.entry_problems("C1", "- Why: x.") == ["C1: no line - Call"]
    assert inventory.entry_problems("F1", "- Call: x.") == ["F1: no line - What:"]
    assert inventory.entry_problems("A1", "- `agent_hub.x`: a read.") == []


def test_the_coverage_counts_are_computed_from_the_route_files() -> None:
    """The counts the index's section Coverage held by hand: every row has exactly one state of the forms, so the rows
    by state add up to all rows."""
    found = inventory.counts(inventory.load())
    assert found["routes"] == len(_listed()) > 0
    parts = ("open calls without a figure", "violation", "held", "partly measured", "not measured")
    assert sum(found[part] for part in parts) == found["routes"]
    assert found["measured per request"] == found["violation"] + found["held"]
    sample = inventory.Inventory(
        {"V1": "- x", "M1": "- x", "A1": "- x"},
        {
            ("GET", "/a", "anon", "plain"): "open, section 5",
            ("GET", "/b", "anon", "plain"): "open, section 5; violation [V1](../V1.md)",
            ("GET", "/c", "anon", "plain"): "holds [M1](../M1.md)",
            ("GET", "/d", "anon", "plain"): "not measured",
        },
    )
    counted = inventory.counts(sample)
    assert {key: counted[key] for key in (*parts, "routes", "open calls of section 5", "measured per request")} == {
        "open calls without a figure": 1,
        "violation": 1,
        "held": 1,
        "partly measured": 0,
        "not measured": 1,
        "routes": 4,
        "open calls of section 5": 2,
        "measured per request": 2,
    }
    assert counted["entries A (Statements)"] == 1


def test_the_counts_are_printed(capsys: pytest.CaptureFixture[str]) -> None:
    assert inventory.main() == 0
    printed = capsys.readouterr().out.splitlines()
    assert printed[0] == f"routes: {len(_listed())}"
    assert printed[-len(inventory.KINDS) :] == [
        f"next free {kind}: {inventory.load().next_free(kind)}" for kind in inventory.KINDS
    ]


def test_the_id_of_a_removed_top_entry_is_never_given_again(tmp_path: Path) -> None:
    """An entry never outlives its call, so the highest entry of a kind can be removed; its ID stays named in other
    entries, the index or the frozen counts, and the next free ID counts those names too."""
    route = ROUTE_FILE.replace("[M8](../M8.md)", "[M7](../M7.md)")
    files = {"M7.md": "# M7\n\n- Call: `GET /x/{task}`.\n", "routes/GET_x_task.md": route}
    assert inventory.load(_write(tmp_path / "plain", files)).next_free("M") == "M8"
    named = {**files, "M7.md": "# M7\n\n- Call: `GET /x/{task}`, until #2 in M9.\n"}
    assert inventory.load(_write(tmp_path / "entry", named)).next_free("M") == "M10"
    history = {**files, inventory.HISTORY: "# History\n\n- Since #3: M12 holds.\n"}
    assert inventory.load(_write(tmp_path / "history", history)).next_free("M") == "M13"
    index = _write(tmp_path / "index" / "hub-call-inventory", files)
    index.with_name("hub-call-inventory.md").write_text("# Index\n\nUntil #4 the held entry M15.\n", encoding="utf-8")
    assert inventory.load(index).next_free("M") == "M16"
    assert inventory.load(index).next_free("V") == "V1"
    found = inventory.load()
    removed = {ident for ident in found.mentioned if ident not in found.entries}
    assert all(int(found.next_free(ident[0])[1:]) > int(ident[1:]) for ident in removed)
    assert {"M26", "M71"} <= removed  # held until #1851 (now V60); named by the open #2098, which M72 skipped


def test_the_index_holds_no_entry_and_no_route_row() -> None:
    """Entries and route rows are files; an entry heading or a table row left in the index by a move-over is refused,
    since `load` never reads the index."""
    assert inventory.index_problems(inventory.INDEX.read_text(encoding="utf-8")) == []
    text = (
        "# Index\n\n## Held\n\nProse with `| GET |` in code.\n\n### M9\n\n- Call: x.\n\n"
        "| GET | `/x` | anon | plain | y |\n"
    )
    assert inventory.index_problems(text) == [
        "line 7: '### M9' belongs in its file",
        "line 11: '| GET | `/x` | anon | plain | y |' belongs in its file",
    ]


def _inventory_links(path: Path) -> list[str]:
    """The link targets of `path` that point into the inventory: every link of a file of the inventory, and the links
    of another file whose target names the inventory."""
    own = path == inventory.INDEX or path.is_relative_to(inventory.DIRECTORY)
    return [target for target in test_docs.links(path.read_text("utf-8")) if own or "hub-call-inventory" in target]


def test_every_link_into_the_inventory_resolves() -> None:
    """The links of the index and its files, and every link of the documentation, CONTRIBUTING.md and REVIEW.md into
    them, reach a file and a heading that exist (an anchor of an entry moved with it into the entry's file)."""
    sources = [*sorted((ROOT / "docs").rglob("*.md")), *LINKING]
    problems = [
        f"{path.relative_to(ROOT)}: {problem}"
        for path in sources
        for target in _inventory_links(path)
        for problem in test_docs.link_problems(path, target, ROOT)
    ]
    assert problems == []
    assert _inventory_links(inventory.INDEX)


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


def test_the_snapshot_list_equals_the_hubs_list_of_open_calls() -> None:
    """`SNAPSHOT_OPEN` stays this test's own copy of the open calls of the snapshot; the hub keeps another one,
    `agent_hub.http.open_calls.OPEN_CALLS` (#1379), which labels a WebSocket `GET` as the request timing does. Both
    name the same calls, so neither can drift from the other."""
    assert {("GET" if method == "WEBSOCKET" else method, path) for method, path in SNAPSHOT_OPEN} == OPEN_CALLS


def test_the_script_prints_the_rows_of_the_inventory(capsys: pytest.CaptureFixture[str]) -> None:
    script = _script()
    assert script.main() == 0
    printed = capsys.readouterr().out.splitlines()
    assert printed == [route.row() for route in script.routes()]
    assert all(inventory.ROW.match(f"{line} state |") for line in printed)
    assert all(inventory.PATH.match(route.path) for route in script.routes())


def test_every_violation_names_its_call_figures_source_and_repair() -> None:
    violations = inventory.load().violations()
    assert "V1" in violations
    assert [problem for ident, text in violations.items() for problem in inventory.entry_problems(ident, text)] == []


def test_a_violation_without_figures_or_source_fails() -> None:
    whole = (
        "- Call: `GET /x`.\n- Cells over 100 ms: fully cold 120 ms, 3 of 20.\n"
        "- Measured: 2026-12-16 by #1.\n- Repair: none yet."
    )
    assert inventory.entry_problems("V1", whole) == []
    bare = "- Call: `GET /z`.\n- Cells over 100 ms: warm, in a test.\n- Repair: none yet."
    assert inventory.entry_problems("V2", bare) == ["V2: no line of its source", "V2: no figure"]
    assert inventory.entry_problems("V3", "- Measured: 5 ms.") == [
        "V3: no line - Call:",
        "V3: no line - Cells over 100 ms",
        "V3: no line - Repair:",
    ]
