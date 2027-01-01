"""The inventory of the hub calls under rule E-87 (ADR-1191 section 7) as data, read from its files.

The inventory is the index `docs/platform/hub-call-inventory.md` and the directory `docs/platform/hub-call-inventory/`:
one file per entry, named by its ID (`V23.md`, `M3.md`, ...), and one file per route and method under `routes/`,
named by `route_file`. So two pull requests that add or change different entries or routes change different files and
never meet in one line (git merges by line). Every reader of the inventory reads it here, through `load`; nothing else
parses its files.

- An entry file is `# <ID>`, a blank line and its text, which has at least one list item and the lines its kind
  requires (`entry_problems`). Its name is the ID, so one ID has one file and a second file of the same ID cannot
  exist: a kind of `KINDS` and the number of the pull request that adds it (`M-PR2142`; a further entry of the same
  kind of that pull request `M-PR2142-b`, `-c`, ...), so two pull requests never add the same file. The entries
  numbered before that rule (`V23`, `M3`, ...) keep their IDs (`NUMBERED`); a new numbered ID is refused.
- What a later pull request adds to an entry is a file of its own beside it, `<ID>.PR<pull request>.md`
  (`V7.PR3427.md`), with the line `# <ID>.PR<pull request>`, a blank line and the added text (ADR-3427). `load` appends
  it to the text of the entry, in the order of the numbers. So two pull requests that add to one entry never meet
  either. An addition to a former entry that another entry took over (`TAKEN_OVER`) is appended to that entry, and so
  is the file of such a former entry that a merge brought back and that names the entry (`TAKEN_BY`).
- A route file is the table header, the separator and the route's one row (`ROW`), named by `route_file` of its method
  and path; its state names an entry as a link to the entry's file (`../V22.md`, `../M-PR2142.md`).
- The index holds no entry heading and no table row (`index_problems`): those belong in their files.
- The coverage counts are computed from the route files (`counts`), never written by hand:
  `python3 -m tests.platform.hub_call_inventory` prints them.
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
    "C": "Candidates",
}
"""The kinds of entries by the letter of their IDs, with the section of the index that describes each."""
ID = r"[VMPFAC](?:[1-9]\d*|-PR[1-9]\d*(?:-[b-z])?)"
"""An entry's ID: its kind and either a number of the entries before the rule (`V23`) or its pull request's number
(`M-PR2142`), with `-b`, `-c`, ... for a further entry of the same kind of the same pull request."""
ENTRY_FILE = re.compile(rf"^({ID})\.md$")
ADDITION_FILE = re.compile(rf"^({ID})\.PR([1-9]\d*)\.md$")
"""What a pull request adds to an entry that exists: the entry's ID and the pull request's number."""
TAKEN_OVER = re.compile(rf"^- ({ID}): ", re.MULTILINE)
"""A former entry whose calls another entry took over, as a list item of that entry (`- V57: ...` in `M-PR4525.md`,
ADR-4525). An addition to such a former entry, which a pull request opened before the take-over still brings, is read
with the entry that took it over, so it does not break the inventory of the branch it is merged into."""
TAKEN_BY = re.compile(rf"\A- Taken over by: \[({ID})\]\(\1\.md\)$", re.MULTILINE)
"""The first line of the file of a former entry that stays beside the entry that took it over, because a pull request
changed it after the take-over: it is no entry of its own and is read with that entry, which lists it."""
NUMBERED = {
    "V": frozenset({*range(1, 13), 14, *range(16, 68)}),
    "M": frozenset({4, 5, 9, 10, 23, 34, 37, 40, 42, 46, 47, 48, 49, *range(52, 56), *range(57, 74)}),
    "P": frozenset({2, 5, 8, 9}),
    "F": frozenset(range(1, 5)),
    "A": frozenset(range(1, 13)),
    "C": frozenset(range(1, 5)),
}
"""The numbered entries of every kind when new entries began to be named after their pull request (develop 7a42103):
they keep their IDs, and a numbered ID outside this set is refused, so no two pull requests take the same next
number. Frozen: nothing is added here."""
ROW = re.compile(r"^\| (\S+) \| `([^`]+)` \| (\S+) \| (\S+) \| (.+) \|$")
HEADER = "| Method | Path | Auth | Kind | State |"
SEPARATOR = "|---|---|---|---|---|"
PATH = re.compile(r"^/[A-Za-z0-9/{}_.:-]*$")
"""The characters a route's path may hold; `route_file` maps them to a file name."""
CELLS = "- Cells over "
BOUND = re.compile(r"^- Cells over 100 ms", re.MULTILINE)
"""The label of an entry from before 2026-12-30, when the bound was 100 ms for every call (ADR-4525)."""
REQUIRED = {
    "V": ("- Call: ", CELLS, "- Repair: "),
    "M": ("- Call",),
    "P": ("- Call",),
    "C": ("- Call",),
    "F": ("- What: ",),
    "A": (),
}
"""The lines an entry of each kind has: a violation its call, the cells over the maximum
(`- Cells over the maximum: ...`, in an entry from before 2026-12-30 `- Cells over 100 ms: ...`) and its repair (or
none yet); a held, partly measured or candidate entry its call or calls (`- Call: `, `- Calls: `, `- Calls of ...`);
a finding what it is."""
SOURCE = re.compile(r"^- (Measured|Volume and measurement)\b", re.MULTILINE)
"""The line that names where a violation was measured (`- Measured: ...`, `- Measured for ...`, or `- Volume and
measurement: as V1 (...)`)."""
FIGURE = re.compile(r"\b\d[\d,.]* m?s\b|\b\d+ of \d+\b")
"""A measured figure: a duration (`121.77 ms`, `0.47 s`) or a count of requests (`19 of 20`)."""
INDEX_ENTRY = re.compile(r"^### [VMPFAC](?:\d+|-PR\d+(?:-[a-z])?)$")
INDEX_ROW = re.compile(r"^\| ")
"""An entry heading or a table row in the index: what a move-over left behind (entries and routes are files)."""

RouteKey = tuple[str, str, str, str]
"""Method, path, auth class and kind of a route."""


class InventoryError(ValueError):
    """A file of the inventory out of its form; the message names the file."""


@dataclass(frozen=True)
class Inventory:
    entries: dict[str, str]
    """Entry ID -> its text (the file after its heading and the blank line, then its additions)."""
    routes: dict[RouteKey, str]
    """(method, path, auth, kind) -> state."""

    def of_kind(self, kind: str) -> dict[str, str]:
        return {ident: text for ident, text in self.entries.items() if ident[0] == kind}

    def violations(self) -> dict[str, str]:
        return self.of_kind("V")

    def route_states(self) -> dict[str, str]:
        """`METHOD path` -> state."""
        return {f"{method} {path}": state for (method, path, _auth, _kind), state in self.routes.items()}


def route_file(method: str, path: str) -> str:
    """The file name of a route: its method, `_`, and its path without the leading `/`, each further `/` as `_`, the
    braces of a parameter left out and a `:` as `-` (`GET /v1/tasks/{task}` -> `GET_v1_tasks_task.md`)."""
    if not PATH.match(path):
        raise InventoryError(f"{method} {path}: a path of other characters than {PATH.pattern}")
    name = path.strip("/").replace("{", "").replace("}", "").replace(":", "-").replace("/", "_")
    return f"{method}_{name}.md"


def read_entry(path: Path) -> tuple[str, str]:
    """The ID and text of an entry file; a name that is no ID, a new numbered ID (`NUMBERED`), or a file that does not
    open with its ID, fails."""
    if not ENTRY_FILE.match(path.name):
        raise InventoryError(
            f"{path.name}: no entry file name (<kind>-PR<pull request>.md or <kind>-PR<pull request>-b.md, kinds"
            f" {''.join(KINDS)}, no 0 first; or an entry numbered before that rule; an addition to an entry is"
            " <ID>.PR<pull request>.md)"
        )
    ident = path.name.removesuffix(".md")
    if "-" not in ident and int(ident[1:]) not in NUMBERED[ident[0]]:
        raise InventoryError(
            f"{path.name}: a new entry is named after its pull request ({ident[0]}-PR<number>.md), not by the next"
            " number"
        )
    return ident, _text(path)


def _text(path: Path) -> str:
    """The text of an entry or an addition below its heading, which is the file's name."""
    heading = path.name.removesuffix(".md")
    lines = path.read_text(encoding="utf-8").split("\n")
    if lines[:2] != [f"# {heading}", ""]:
        raise InventoryError(f"{path.name}: does not open with the line '# {heading}' and a blank line")
    text = "\n".join(lines[2:]).strip("\n")
    if not any(line.startswith("- ") for line in text.splitlines()):
        raise InventoryError(f"{path.name}: no list item")
    return text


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
    additions: list[tuple[int, str, str]] = []
    for path in sorted(directory.iterdir()):
        if path.name in (README, HISTORY) or (path.name == ROUTES and path.is_dir()):
            continue
        if not path.is_file():
            raise InventoryError(f"{path.name}: neither an entry file nor {ROUTES}/")
        addition = ADDITION_FILE.match(path.name)
        if addition is not None:
            additions.append((int(addition[2]), addition[1], _text(path)))
            continue
        ident, text = read_entry(path)
        entries[ident] = text
    for former in sorted(entries):
        named = TAKEN_BY.match(entries[former])
        if named is None:
            continue
        taker = named[1]
        if former not in TAKEN_OVER.findall(entries.get(taker, "")) or TAKEN_BY.match(entries[taker]):
            raise InventoryError(f"{former}.md: taken over by {taker}, which does not list it")
        entries[taker] += f"\n{entries.pop(former)}"
    taken = {
        former: ident for ident, text in entries.items() for former in TAKEN_OVER.findall(text) if former not in entries
    }
    for number, ident, text in sorted(additions):
        home = ident if ident in entries else taken.get(ident)
        if home is None:
            raise InventoryError(f"{ident}.PR{number}.md: adds to {ident}, which has no file")
        entries[home] += f"\n{text}"
    # `read_route` ties each file's name to its method and path, so no route is there twice
    routes = dict(read_route(path) for path in sorted((directory / ROUTES).iterdir()))
    return Inventory(entries, routes)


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
        if not FIGURE.search(BOUND.sub("", text)):  # the bound in the label is no figure
            problems.append(f"{ident}: no figure")
    return problems


def counts(inventory: Inventory) -> dict[str, int]:
    """The coverage of the routes by state, computed from the route files, and the entries per kind."""
    states = list(inventory.routes.values())
    found = {
        "routes": len(states),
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
    """Print the coverage counts."""
    for name, number in counts(load()).items():
        print(f"{name}: {number}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
