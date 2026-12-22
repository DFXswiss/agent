"""The inventory of the hub calls under rule E-87 (ADR-1191 section 7) as data, read from its files.

The inventory is the index `docs/platform/hub-call-inventory.md` and the directory `docs/platform/hub-call-inventory/`:
one file per entry, named by its ID (`V23.md`, `M3.md`, ...), and one file per route and method under `routes/`,
named by `route_file`. So two pull requests that add or change different entries or routes change different files and
never meet in one line (git merges by line). Every reader of the inventory reads it here, through `load`; nothing else
parses its files.

- An entry file is `# <ID>`, a blank line and its text, which has at least one list item and the lines its kind
  requires (`entry_problems`). Its name is the ID: a kind of `KINDS` and a number without a leading zero, so one ID has
  one file and a second file of the same ID cannot exist.
- A route file is the table header, the separator and the route's one row (`ROW`), named by `route_file` of its method
  and path; its state names an entry as a link to the entry's file (`../V22.md`).
- The next free ID of a kind is one above the highest number of that kind among the files and the IDs the entries,
  the index and `HISTORY` name (`Inventory.next_free`), so a removed entry's ID is never given again.
- The index holds no entry heading and no table row (`index_problems`): those belong in their files.
- The coverage counts are computed from the route files (`counts`), never written by hand:
  `python3 -m tests.platform.hub_call_inventory` prints them with the next free ID of every kind.
"""

from __future__ import annotations

import re
import sys
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
INDEX = ROOT / "docs" / "platform" / "hub-call-inventory.md"
DIRECTORY = ROOT / "docs" / "platform" / "hub-call-inventory"
ROUTES = "routes"
README = "README.md"
HISTORY = "coverage-history.md"
"""The counts and notes the index's section Coverage held by hand until #2135, frozen (no entry)."""
KINDS = {
    "V": "Violations",
    "M": "Held",
    "P": "Partly measured",
    "F": "Findings",
    "A": "Statements",
    "C": "Candidates the owner must decide",
}
"""The kinds of entries by the letter of their IDs, with the section of the index that describes each."""
ENTRY_FILE = re.compile(r"^([VMPFAC])([1-9]\d*)\.md$")
ROW = re.compile(r"^\| (\S+) \| `([^`]+)` \| (\S+) \| (\S+) \| (.+) \|$")
HEADER = "| Method | Path | Auth | Kind | State |"
SEPARATOR = "|---|---|---|---|---|"
PATH = re.compile(r"^/[A-Za-z0-9/{}_.:-]*$")
"""The characters a route's path may hold; `route_file` maps them to a file name."""
OPEN = "open, section 5"
CELLS = "- Cells over 100 ms"
REQUIRED = {
    "V": ("- Call: ", CELLS, "- Repair: "),
    "M": ("- Call",),
    "P": ("- Call",),
    "C": ("- Call",),
    "F": ("- What: ",),
    "A": (),
}
"""The lines an entry of each kind has: a violation its call, the cells over the bound (`- Cells over 100 ms: ...`,
also `- Cells over 100 ms, <when>: ...`) and its repair (or none yet); a held, partly measured or candidate entry its
call or calls (`- Call: `, `- Calls: `, `- Calls of ...`); a finding what it is."""
SOURCE = re.compile(r"^- (Measured|Volume and measurement)\b", re.MULTILINE)
"""The line that names where a violation was measured (`- Measured: ...`, `- Measured for ...`, or `- Volume and
measurement: as V1 (...)`)."""
FIGURE = re.compile(r"\b\d[\d,.]* m?s\b|\b\d+ of \d+\b")
"""A measured figure: a duration (`121.77 ms`, `0.47 s`) or a count of requests (`19 of 20`)."""
MENTION = re.compile(r"\b[VMPFAC][1-9]\d*\b")
"""An ID named in a text (`M26`, `V60`): one that is or was an entry's, or that an open pull request named; a word of
that shape that is no ID only raises the next free number."""
INDEX_ENTRY = re.compile(r"^### [VMPFAC]\d+$")
INDEX_ROW = re.compile(r"^\| ")
"""An entry heading or a table row in the index: what a move-over left behind (entries and routes are files)."""

RouteKey = tuple[str, str, str, str]
"""Method, path, auth class and kind of a route."""


class InventoryError(ValueError):
    """A file of the inventory out of its form; the message names the file."""


@dataclass(frozen=True)
class Inventory:
    entries: dict[str, str]
    """Entry ID -> its text (the file after its heading and the blank line)."""
    routes: dict[RouteKey, str]
    """(method, path, auth, kind) -> state."""

    def of_kind(self, kind: str) -> dict[str, str]:
        return {ident: text for ident, text in self.entries.items() if ident[0] == kind}

    def violations(self) -> dict[str, str]:
        return self.of_kind("V")

    def route_states(self) -> dict[str, str]:
        """`METHOD path` -> state."""
        return {f"{method} {path}": state for (method, path, _auth, _kind), state in self.routes.items()}

    mentioned: frozenset[str] = frozenset()
    """Every ID the texts of the inventory name (`MENTION`): the entries, the index and `HISTORY`."""

    def next_free(self, kind: str) -> str:
        """The next free ID of `kind`: one above the highest number of that kind among the files and every ID of that
        kind the texts name, so the ID of a removed entry, or one an earlier name took, is never given again."""
        numbers = [int(ident[1:]) for ident in (*self.entries, *self.mentioned) if ident[0] == kind]
        return f"{kind}{max(numbers, default=0) + 1}"


def route_file(method: str, path: str) -> str:
    """The file name of a route: its method, `_`, and its path without the leading `/`, each further `/` as `_`, the
    braces of a parameter left out and a `:` as `-` (`GET /v1/tasks/{task}` -> `GET_v1_tasks_task.md`)."""
    if not PATH.match(path):
        raise InventoryError(f"{method} {path}: a path of other characters than {PATH.pattern}")
    name = path.strip("/").replace("{", "").replace("}", "").replace(":", "-").replace("/", "_")
    return f"{method}_{name}.md"


def read_entry(path: Path) -> tuple[str, str]:
    """The ID and text of an entry file; a name that is no ID, or a file that does not open with its ID, fails."""
    if not ENTRY_FILE.match(path.name):
        raise InventoryError(f"{path.name}: no entry file name (<kind><number>.md, kinds {''.join(KINDS)}, no 0 first)")
    ident = path.name.removesuffix(".md")
    lines = path.read_text(encoding="utf-8").split("\n")
    if lines[:2] != [f"# {ident}", ""]:
        raise InventoryError(f"{path.name}: does not open with the line '# {ident}' and a blank line")
    text = "\n".join(lines[2:]).strip("\n")
    if not any(line.startswith("- ") for line in text.splitlines()):
        raise InventoryError(f"{path.name}: no list item")
    return ident, text


def read_route(path: Path) -> tuple[RouteKey, str]:
    """The route and state of a route file: exactly the header, the separator and one row, named by `route_file`."""
    lines = path.read_text(encoding="utf-8").split("\n")
    if len(lines) != 4 or lines[:2] != [HEADER, SEPARATOR] or lines[3] != "":
        raise InventoryError(f"{ROUTES}/{path.name}: not the table header, the separator and one row")
    found = ROW.match(lines[2])
    if found is None:
        raise InventoryError(f"{ROUTES}/{path.name}: a line of the table Routes without the row format: {lines[2]!r}")
    method, route, auth, kind, state = found.groups()
    expected = route_file(method, route)
    if path.name != expected:
        raise InventoryError(f"{ROUTES}/{path.name}: the file of {method} {route} is named {expected}")
    return (method, route, auth, kind), state


def load(directory: Path = DIRECTORY) -> Inventory:
    """Every entry and route of the inventory in `directory`; a file out of its form fails (`InventoryError`)."""
    entries: dict[str, str] = {}
    for path in sorted(directory.iterdir()):
        if path.name in (README, HISTORY) or (path.name == ROUTES and path.is_dir()):
            continue
        if not path.is_file():
            raise InventoryError(f"{path.name}: neither an entry file nor {ROUTES}/")
        ident, text = read_entry(path)
        entries[ident] = text
    routes: dict[RouteKey, str] = {}
    listed: set[tuple[str, str]] = set()
    for path in sorted((directory / ROUTES).iterdir()):
        key, state = read_route(path)
        if key[:2] in listed:  # one file per name, so only a case-folding file system could hold a second one
            raise InventoryError(f"{ROUTES}/{path.name}: listed twice: {key[0]} {key[1]}")
        listed.add(key[:2])
        routes[key] = state
    texts = [*entries.values()]
    for path in (directory / HISTORY, directory.with_name(f"{directory.name}.md")):  # the frozen counts, the index
        if path.is_file():
            texts.append(path.read_text(encoding="utf-8"))
    mentioned = frozenset(ident for text in texts for ident in MENTION.findall(text))
    return Inventory(entries, routes, mentioned)


def index_problems(text: str) -> list[str]:
    """The lines of the index `text` that belong in a file: an entry heading (`### V12`) or a table row (`| GET | ...`),
    as a move-over of an open pull request could leave them; `load` never reads the index, so they would go unseen."""
    return [
        f"line {number}: {line!r} belongs in its file"
        for number, line in enumerate(text.splitlines(), start=1)
        if INDEX_ENTRY.match(line) or INDEX_ROW.match(line)
    ]


def entry_problems(ident: str, text: str) -> list[str]:
    """What the entry `ident` lacks of the lines its kind requires (`REQUIRED`), and for a violation of the line of its
    source (`SOURCE`) and of a measured figure (`FIGURE`)."""
    lines = text.splitlines()
    problems = [
        f"{ident}: no line {start.strip()}"
        for start in REQUIRED[ident[0]]
        if not any(line.startswith(start) for line in lines)
    ]
    if ident[0] == "V":
        if not SOURCE.search(text):
            problems.append(f"{ident}: no line of its source")
        if not FIGURE.search(text.replace(CELLS, "")):  # the bound in the label is no figure
            problems.append(f"{ident}: no figure")
    return problems


def counts(inventory: Inventory) -> dict[str, int]:
    """The coverage of the routes by state, computed from the route files, and the entries per kind."""
    states = list(inventory.routes.values())
    found = {
        "routes": len(states),
        "open calls of section 5": sum(state.split("; ")[0] == OPEN for state in states),
        "open calls without a figure": sum(state == OPEN for state in states),
        "violation": sum("violation [" in state for state in states),
        "held": sum("holds [" in state for state in states),
        "partly measured": sum("partly measured [" in state for state in states),
        "not measured": sum(state == "not measured" for state in states),
    }
    found["measured per request"] = found["violation"] + found["held"]
    for kind, title in KINDS.items():
        found[f"entries {kind} ({title})"] = len(inventory.of_kind(kind))
    return found


def main() -> int:
    """Print the coverage counts and the next free ID of every kind."""
    found = load()
    for name, number in counts(found).items():
        print(f"{name}: {number}")
    for kind in KINDS:
        print(f"next free {kind}: {found.next_free(kind)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
