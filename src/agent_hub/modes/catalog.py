"""The catalogue of working modes (ADR-098 section 1), a copy of `contracts/modes/`.

The contracts directory is not part of the installed package, so the entries are kept here as code; the test
`test_catalog_equals_the_contract` fails when the two differ. `offered(test)` is what `GET /v1/modes` lists: every
entry in catalogue order, an entry with `test: true` only on a hub configured with `AGENT_HUB_MODES_TEST=1`, each with
`needs_all` (`contracts/modes/mode.json#/$defs/listed`). `needs_all(name)` is the one computation of which modes a
mode needs transitively (E-58): the web and the agent tool show it and compute none of it. `find(name, test)` resolves
a name among the offered entries (None: unknown here). Listing or resolving a mode never switches it on (ADR-098
section 2).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from types import MappingProxyType
from typing import Any

CATALOG: tuple[Mapping[str, Any], ...] = (
    MappingProxyType(
        {
            "name": "test",
            "version": 1,
            "title": {"de": "Testmodus", "en": "Test mode"},
            "summary": {
                "de": (
                    "Prüft die Grundlage der Arbeitsweisen: Wahl, Anzeige, Ausschalten und einen Treiber, der die"
                    " Sitzung einmal weckt. Nur in Testumgebungen."
                ),
                "en": (
                    "Checks the foundation of working modes: choice, display, switching off and a driver that wakes"
                    " the session once. Test environments only."
                ),
            },
            "brief": "Working mode: test",
            "operations": [],
            "drivers": ["test"],
            "settings": {"type": "object", "properties": {}, "additionalProperties": False},
            "needs": {"modes": [], "prerequisites": []},
            "accesses": [],
            "passes_on": True,
            "test": True,
        }
    ),
    MappingProxyType(
        {
            # ADR-695 section 10: the hub decides auto-merge on the watch of linked pull requests (ADR-820), no driver
            "name": "auto_merge",
            "version": 1,
            "title": {"de": "Auto-Merge", "en": "Auto-merge"},
            "summary": {
                "de": (
                    "Seit ADR-1276 merged die Plattform nur Heads ohne Wirkung in Produktion: nur Tests, Bugfixes mit"
                    " Test, Funktionen hinter einem auf Staging und Produktion ausgeschalteten Schalter."
                    " Releases in die Produktion, Schalteränderungen dafür und geschützte Pfade merged ein Mensch."
                ),
                "en": (
                    "Since ADR-1276 the platform merges only heads that change nothing in production: tests only, bug"
                    " fixes with a test, features behind a switch that stays off on staging and production. A person"
                    " merges releases into production, switch changes there and protected paths."
                ),
            },
            "brief": "Working mode: auto_merge",
            "operations": [],
            "drivers": [],
            "settings": {"type": "object", "properties": {}, "additionalProperties": False},
            "needs": {"modes": [], "prerequisites": []},
            "accesses": [],
            "passes_on": False,
            "test": False,
        }
    ),
    MappingProxyType(
        {
            "name": "monitor",
            "version": 1,
            "title": {"de": "Monitor", "en": "Monitor"},
            "summary": {
                "de": (
                    "Ein Prüfskript der Aufgabe läuft nach dem Zeitplan des Hubs ohne Modell; nur ein neuer, geänderter"
                    " oder behobener Treffer weckt die Sitzung."
                ),
                "en": (
                    "A check script of the task runs on the hub's schedule without a model; only a new, changed or"
                    " cleared hit wakes the session."
                ),
            },
            "brief": "Working mode: monitor",
            # ADR-940 P2: the session's operations; the runs are the hub's (ADR-820), so no driver
            "operations": ["monitor.set_check", "monitor.result", "monitor.mute", "monitor.configure"],
            "drivers": [],
            "settings": {"type": "object", "properties": {}, "additionalProperties": False},
            "needs": {"modes": [], "prerequisites": []},
            "accesses": [],
            "passes_on": False,
            "test": False,
        }
    ),
    MappingProxyType(
        {
            # ADR-1417: the hub runs the pull-request process (`agent_hub.coordinator`, rule E-88), so no driver
            "name": "coordinator",
            "version": 1,
            "title": {"de": "Koordinator", "en": "Coordinator"},
            "summary": {
                "de": (
                    "Der Hub führt den Pull-Request-Ablauf der Aufgabe als feste Zustandsmaschine: Reviews, CI,"
                    " Konflikte, Abschlusskommentar und Ready. Die Sitzung bekommt pro Schritt einen begrenzten"
                    " Auftrag."
                ),
                "en": (
                    "The hub runs the pull-request process of the task as a fixed state machine: reviews, CI,"
                    " conflicts, closing comment and Ready. The session gets one bounded job per step."
                ),
            },
            "brief": "Working mode: coordinator",
            "operations": [
                "subagent.request",
                "github.update_pull_request",
                "github.get_pull_request",
                "github.get_job_logs",
                "github.rerun",
                "github.merge_base",
                "github.rebase",
                "github.commit",
                "github.push",
                "github.comment",
                "person.request",
                "github.workflow_dispatch",
                "subagent.stop",
            ],
            "drivers": [],
            "settings": {"type": "object", "properties": {}, "additionalProperties": False},
            "needs": {"modes": [], "prerequisites": []},
            "accesses": [],
            "passes_on": False,
            "test": False,
        }
    ),
)
"""The entries of `contracts/modes/INDEX.json`, in its order (`contracts/modes/<name>.json` each)."""


@dataclass(frozen=True)
class Mode:
    """A catalogue entry as the hub uses it."""

    name: str
    version: int
    needs: tuple[str, ...]
    passes_on: bool
    entry: Mapping[str, Any]


def _mode(entry: Mapping[str, Any]) -> Mode:
    return Mode(
        name=str(entry["name"]),
        version=int(entry["version"]),
        needs=tuple(entry["needs"]["modes"]),
        passes_on=bool(entry["passes_on"]),
        entry=entry,
    )


def offered(test: bool) -> list[dict[str, Any]]:
    """The entries `GET /v1/modes` lists (module docstring), as plain JSON with `needs_all`."""
    return [{**_plain(entry), "needs_all": needs_all(entry["name"])} for entry in CATALOG if test or not entry["test"]]


def needs_all(name: str) -> list[str]:
    """Every mode `name` needs, directly or through another, each once in dependency order: depth first, the direct
    needs in their order, each mode after the modes it needs (switching them on in this order, then `name`, meets
    every need). A name the catalogue does not list needs nothing further; a cycle ends at a mode reached before and
    never names `name` itself."""
    direct = {str(entry["name"]): tuple(entry["needs"]["modes"]) for entry in CATALOG}
    reached: set[str] = {name}
    found: list[str] = []

    def visit(current: str) -> None:
        for need in direct.get(current, ()):
            if need not in reached:
                reached.add(need)
                visit(need)
                found.append(need)

    visit(name)
    return found


def driven(name: str) -> bool:
    """Whether the catalogue lists a device driver for the mode: only then does a device report its driver state and
    get it back (`modes.store.store_driver`, `modes.device_state`); a mode the hub runs itself (`drivers: []`, for
    example `coordinator`, ADR-1417) keeps its state at the hub only."""
    return any(entry["name"] == name and entry["drivers"] for entry in CATALOG)


def find(name: str, test: bool) -> Mode | None:
    """The offered entry of that name, None when this hub offers none."""
    for entry in CATALOG:
        if entry["name"] == name and (test or not entry["test"]):
            return _mode(entry)
    return None


def _plain(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {str(key): _plain(item) for key, item in value.items()}
    if isinstance(value, Sequence) and not isinstance(value, str):
        return [_plain(item) for item in value]
    return value
