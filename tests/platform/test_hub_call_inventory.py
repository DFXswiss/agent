"""The inventory of the hub calls under rule E-87 (ADR-1191 section 7, the index `docs/platform/hub-call-inventory.md`
and its directory `docs/platform/hub-call-inventory/`, read by `tests/platform/hub_call_inventory.py`) lists every
route of the hub and nothing else: its route files hold exactly the rows `scripts/hub_routes.py` prints from the
routes the app is built from, each with a state of the inventory's forms, and every entry a state names exists. So a
new route, a removed one, or a changed auth class or kind fails here until the inventory names it. Every entry file
has the name of its ID and the lines its kind requires, the coverage counts are computed from the files, and every
link into the inventory resolves. What a pull request adds to an existing entry is a file of its own
(`scripts/inventory_additions.py`, ADR-3427)."""

from __future__ import annotations

import importlib.util
import re
import subprocess
import sys
from pathlib import Path
from types import ModuleType

import pytest

from agent_hub.http.open_calls import OPEN_CALLS
from tests.platform import hub_call_inventory as inventory
from tests.platform import test_docs

ROOT = inventory.ROOT
SCRIPT = ROOT / "scripts" / "hub_routes.py"
ENTRY_ID = r"[VMP](?:\d+|-PR\d+(?:-[b-z])?)"
ENTRY = rf"(violation|holds|partly measured) \[({ENTRY_ID})\]\(\.\./({ENTRY_ID})\.md\)"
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


def _script(file: Path = SCRIPT) -> ModuleType:
    spec = importlib.util.spec_from_file_location(f"scripts_{file.stem}", file)
    assert spec is not None
    assert spec.loader is not None
    module = sys.modules.get(spec.name)
    if module is None:
        module = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = module  # its dataclass looks its module up while the module runs
        spec.loader.exec_module(module)
    return module


additions = _script(ROOT / "scripts" / "inventory_additions.py")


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
    f"{inventory.HEADER}\n{inventory.SEPARATOR}\n| GET | `/x/{{task}}` | anon | plain | holds [M9](../M9.md) |\n"
)


def test_an_entry_file_is_named_by_its_id_and_opens_with_it(tmp_path: Path) -> None:
    """One ID has one file: the file name is the ID (a kind of `KINDS` and a numbered ID of before the rule or the
    number of its pull request), so a second entry of the same ID cannot exist; a malformed name, a heading of another
    ID and an entry without a list item fail."""
    good = {"M9.md": "# M9\n\n- Call: `GET /x/{task}`.\n", "routes/GET_x_task.md": ROUTE_FILE, "README.md": "# x\n"}
    found = inventory.load(_write(tmp_path / "good", good))
    assert found.entries == {"M9": "- Call: `GET /x/{task}`."}
    assert found.routes == {("GET", "/x/{task}", "anon", "plain"): "holds [M9](../M9.md)"}
    cases = {
        "M09.md": "no entry file name",
        "m9.md": "no entry file name",
        "M9a.md": "no entry file name",
        "X9.md": "no entry file name",
        "M9.txt": "no entry file name",
        "M-PR0.md": "no entry file name",
        "M-PR02142.md": "no entry file name",
        "M-pr2142.md": "no entry file name",
        "M-PR2142b.md": "no entry file name",
        "M-PR2142-a.md": "no entry file name",
        "M-PR2142-B.md": "no entry file name",
        "M-PR.md": "no entry file name",
        "MPR2142.md": "no entry file name",
    }
    for index, (name, reason) in enumerate(cases.items()):
        directory = _write(tmp_path / f"name{index}", {**good, name: "# M9\n\n- Call: `GET /y`.\n"})
        with pytest.raises(inventory.InventoryError, match=reason):
            inventory.load(directory)
    for index, text in enumerate(("# M10\n\n- Call: x.\n", "## M9\n\n- Call: x.\n", "# M9\n- Call: x.\n")):
        with pytest.raises(inventory.InventoryError, match="does not open with the line '# M9'"):
            inventory.load(_write(tmp_path / f"head{index}", {**good, "M9.md": text}))
    with pytest.raises(inventory.InventoryError, match=re.escape("M9.md: no list item")):
        inventory.load(_write(tmp_path / "bare", {**good, "M9.md": "# M9\n\nA call.\n"}))
    (tmp_path / "dir" / "V1.md").mkdir(parents=True)
    with pytest.raises(inventory.InventoryError, match=re.escape("V1.md: neither an entry file nor routes/")):
        inventory.load(_write(tmp_path / "dir", good))


def test_a_route_file_holds_one_row_of_the_row_format_and_is_named_by_it(tmp_path: Path) -> None:
    good = {"M9.md": "# M9\n\n- Call: x.\n"}
    assert inventory.route_file("GET", "/") == "GET_.md"
    assert inventory.route_file("GET", "/{rest:path}") == "GET_rest-path.md"
    assert inventory.route_file("PUT", "/v1/tasks/{task}/modes/{mode}") == "PUT_v1_tasks_task_modes_mode.md"
    with pytest.raises(inventory.InventoryError, match="a path of other characters"):
        inventory.route_file("GET", "/x y")
    row = "| GET | `/x/{task}` | anon | plain | holds [M9](../M9.md) |"
    cases = {
        ROUTE_FILE.replace(row, "| GET | /x/{task} | anon | plain | holds [M9](../M9.md) |"): "without the row format",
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
    assert printed == [f"{name}: {number}" for name, number in inventory.counts(inventory.load()).items()]


def test_a_new_entry_is_named_after_its_pull_request(tmp_path: Path) -> None:
    """A new entry takes its pull request's number (`M-PR2142`, a further one of the same kind `M-PR2142-b`), so two
    pull requests never add the same file; a numbered entry of before the rule keeps its ID, and a new numbered ID such
    as the next free `M74` is refused."""
    route = ROUTE_FILE.replace("[M9](../M9.md)", "[M-PR2142](../M-PR2142.md)")
    files = {
        "M-PR2142.md": "# M-PR2142\n\n- Call: `GET /x/{task}`.\n",
        "M-PR2142-b.md": "# M-PR2142-b\n\n- Calls of `GET /x/{task}`: see [M-PR2142](M-PR2142.md).\n",
        "V1.md": "# V1\n\n- Call: x.\n",
        "routes/GET_x_task.md": route,
    }
    found = inventory.load(_write(tmp_path / "named", files))
    assert set(found.entries) == {"M-PR2142", "M-PR2142-b", "V1"}
    assert set(found.of_kind("M")) == {"M-PR2142", "M-PR2142-b"}
    assert inventory.entry_problems("M-PR2142", found.entries["M-PR2142"]) == []
    assert found.routes == {("GET", "/x/{task}", "anon", "plain"): "holds [M-PR2142](../M-PR2142.md)"}
    for index, ident in enumerate(("M74", "M56", "M8", "V13", "V68", "P3", "A13", "C5", "F5")):
        directory = _write(tmp_path / f"new{index}", {**files, f"{ident}.md": f"# {ident}\n\n- Call: x.\n"})
        reason = f"{ident}.md: a new entry is named after its pull request ({ident[0]}-PR<number>.md)"
        with pytest.raises(inventory.InventoryError, match=re.escape(reason)):
            inventory.load(directory)
    with pytest.raises(inventory.InventoryError, match=re.escape("does not open with the line '# M-PR2142-b'")):
        inventory.load(_write(tmp_path / "head", {**files, "M-PR2142-b.md": "# M-PR2142\n\n- Call: x.\n"}))
    numbered = {ident for ident in inventory.load().entries if "-" not in ident}
    assert numbered <= {f"{kind}{number}" for kind, numbers in inventory.NUMBERED.items() for number in numbers}
    assert inventory.INDEX_ENTRY.match("### M-PR2142-b")


def test_an_addition_is_a_file_of_its_own_and_part_of_its_entry(tmp_path: Path) -> None:
    """What later pull requests add to an entry (ADR-3427): read after the entry's own text in the order of the numbers,
    so `V7.PR998.md` stands before `V7.PR3427.md`; one without its entry or with another heading fails."""
    good = {
        "M9.md": "# M9\n\n- Call: x.\n",
        "M9.PR3427.md": "# M9.PR3427\n\n- Measured: 2 ms.\n",
        "M9.PR998.md": "# M9.PR998\n\n- Measured: 1 ms.\n",
        "M-PR2142-b.md": "# M-PR2142-b\n\n- Call: y.\n",
        "M-PR2142-b.PR3427.md": "# M-PR2142-b.PR3427\n\n- Measured: 3 ms.\n",
        "routes/GET_x_task.md": ROUTE_FILE,
    }
    assert inventory.load(_write(tmp_path / "good", good)).entries == {
        "M9": "- Call: x.\n- Measured: 1 ms.\n- Measured: 2 ms.",
        "M-PR2142-b": "- Call: y.\n- Measured: 3 ms.",
    }
    cases = {
        ("M10.PR3427.md", "# M10.PR3427\n\n- x\n"): "M10.PR3427.md: adds to M10, which has no file",
        ("M9.PR3427.md", "# M9\n\n- x\n"): "does not open with the line '# M9.PR3427'",
        ("M9.PR3427.md", "# M9.PR3427\n\nx\n"): "M9.PR3427.md: no list item",
        ("M9.PR03427.md", "# M9.PR03427\n\n- x\n"): "no entry file name",
    }
    for index, ((name, text), reason) in enumerate(cases.items()):
        with pytest.raises(inventory.InventoryError, match=re.escape(reason)):
            inventory.load(_write(tmp_path / f"case{index}", {**good, name: text}))


def _git(root: Path, *args: str) -> None:
    identity = ("-c", "user.name=t", "-c", "user.email=t@example.org", "-c", "commit.gpgsign=false")
    subprocess.run(["git", "-C", str(root), *identity, *args], check=True, capture_output=True)


def _commit(root: Path, files: dict[str, str | None]) -> None:
    for name, text in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        if text is None:
            path.unlink()
        else:
            path.write_text(text, encoding="utf-8")
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "--allow-empty", "-m", "x")


V7 = f"{additions.DIRECTORY}/V7.md"
V7_OLD = f"{additions.DIRECTORY}/V7.PR1.md"
V7_OWN = f"{additions.DIRECTORY}/V7.PR2.md"
NO_ENTRIES = (f"{additions.DIRECTORY}/README.md", f"{additions.DIRECTORY}/{inventory.ROUTES}/GET_x.md")
"""Files of the inventory on `develop` that are no entry and may get longer."""


@pytest.fixture
def base(tmp_path: Path) -> Path:
    """`develop` before the rule (its tag `before`) and with it, and the branch `own` from there."""
    _git(tmp_path, "init", "-q", "-b", "develop")
    _commit(tmp_path, {V7: "# V7\n\n- a\n- b\n", V7_OLD: "# V7.PR1\n\n- c\n", **dict.fromkeys(NO_ENTRIES, "- a\n")})
    _git(tmp_path, "tag", "before")
    _commit(tmp_path, {additions.SCRIPT: "x\n"})
    _git(tmp_path, "update-ref", "refs/remotes/origin/develop", "HEAD")
    _git(tmp_path, "checkout", "-q", "-b", "own")
    return tmp_path


@pytest.mark.parametrize(
    ("files", "more"),
    [
        ({V7: "# V7\n\n- a\n- b\n- d\n"}, 1),
        ({V7_OLD: "# V7.PR1\n\n- c\n- d\n- e\n"}, 2),  # an addition of another pull request stays as it is too
        ({V7_OWN: "# V7.PR2\n\n- d\n"}, 0),
        ({V7: "# V7\n\n- a\n- repaired\n"}, 0),
        ({V7: "# V7\n\n- a\n"}, 0),
        ({V7: "# V7\n\n- a\n- b\n- c\n", V7_OLD: None}, 0),  # folded into the entry
        ({f"{additions.DIRECTORY}/V8.md": "# V8\n\n- a\n"}, 0),
        *(({name: "- a\n- b\n"}, 0) for name in NO_ENTRIES),
    ],
)
def test_an_existing_entry_does_not_get_longer(
    base: Path, capsys: pytest.CaptureFixture[str], files: dict[str, str | None], more: int
) -> None:
    _commit(base, files)
    assert additions.main(base) == int(more > 0)
    out = capsys.readouterr().out
    assert out.startswith(f"Inventory entries: {int(more > 0)} made longer\n")
    assert (f"V7.md: {more} more lines than on develop; put what you add into V7.PR<your pull request>.md" in out) == (
        more > 0
    )


def test_two_branches_that_add_to_one_entry_merge(base: Path) -> None:
    """The case of the order: git merges both without a conflict, while two that make the entry longer conflict."""
    _commit(base, {V7_OWN: "# V7.PR2\n\n- d\n"})
    _git(base, "checkout", "-q", "-b", "other", "develop")
    _commit(base, {f"{additions.DIRECTORY}/V7.PR3.md": "# V7.PR3\n\n- e\n"})
    _git(base, "merge", "-q", "-m", "x", "own")
    for name, line in (("left", "- d"), ("right", "- e")):
        _git(base, "checkout", "-q", "-b", name, "develop")
        _commit(base, {V7: f"# V7\n\n- a\n- b\n{line}\n"})
    with pytest.raises(subprocess.CalledProcessError):
        _git(base, "merge", "-q", "-m", "x", "left")


def test_a_branch_from_before_the_rule_is_exempt(base: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """Also after it took `develop` in; the same change of a branch that began later is refused, and so is one that
    took `develop` in meanwhile."""
    longer: dict[str, str | None] = {V7: "# V7\n\n- a\n- b\n- d\n"}
    _git(base, "checkout", "-q", "-b", "old", "before")
    _commit(base, longer)
    assert additions.main(base) == 0
    _git(base, "merge", "-q", "-m", "x", "develop")
    assert additions.main(base) == 0
    _git(base, "checkout", "-q", "develop")
    _commit(base, {"other": "x\n"})
    _git(base, "update-ref", "refs/remotes/origin/develop", "HEAD")
    assert additions.main(base) == 0  # develop itself
    _git(base, "checkout", "-q", "own")
    _commit(base, longer)
    _git(base, "merge", "-q", "-m", "x", "develop")
    assert additions.main(base) == 1
    _git(base, "update-ref", "-d", "refs/remotes/origin/develop")
    assert additions.main(base) == 2
    assert "Inventory entries: not judged: " in capsys.readouterr().err


def test_a_branch_without_a_common_commit_is_exempt(base: Path) -> None:
    """Its first commit has no parent, so there is no commit it began at and no merge base to count from."""
    _git(base, "checkout", "-q", "--orphan", "alone")
    _commit(base, {V7: "# V7\n\n- a\n- b\n- d\n"})
    assert additions.main(base) == 0


def test_the_guard_reads_the_files_of_the_inventory() -> None:
    """The guard has its own copy of the directory and the names, since it runs without the tests' packages."""
    assert inventory.ROOT / additions.DIRECTORY == inventory.DIRECTORY
    assert (inventory.ROOT / additions.SCRIPT).is_file()
    for ident in inventory.load().entries:
        for name in (f"{ident}.md", f"{ident}.PR3427.md"):
            found = additions.ENTRY.match(f"{additions.DIRECTORY}/{name}")
            assert found is not None
            assert found[1] == ident
    assert not additions.ENTRY.match(f"{additions.DIRECTORY}/{inventory.README}")
    assert not additions.ENTRY.match(f"{additions.DIRECTORY}/{inventory.HISTORY}")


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
