"""E-78: runner devices are plain, interchangeable VM hosts (KONZEPT E-78, with E-62, E-76, E-79 and E-84).

The rule is the owner's and has no exceptions. This test keeps three things from changing unnoticed:

- **the rule itself**: `KONZEPT.md`, `AGENTS.md`, `CONTRIBUTING.md` and `REVIEW.md` state it, and the runbooks an
  operator follows on a device name it (`RULE_TEXTS`);
- **what is installed on a device**: every LaunchDaemon the runner code or the update of a device names is
  in `SERVICES`;
- **what contradicts the rule**: every row on E-62, E-76, E-78 and E-79 among the open deviations of KONZEPT part D is
  in `DEVIATIONS`, so nobody records a new exception.

`SERVICES` and `DEVIATIONS` only shrink: an entry that is no longer found fails as well. Only the owner's order may
add one; a contradiction that already exists on the base branch may go into `DEVIATIONS` (REVIEW.md, "Runner devices
are plain, interchangeable VM hosts"). The scan is a net, not a proof: the review finds the rest.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from tests.platform import doc_rows

REPO_ROOT = Path(__file__).resolve().parents[2]
KONZEPT = REPO_ROOT / "docs" / "platform" / "KONZEPT.md"
RUNNER = REPO_ROOT / "src" / "agent_runner"
UPDATES = [REPO_ROOT / "scripts" / "release" / name for name in ("runner_update.py", "self_update.py")]

# What each file must say, with every run of blanks and line breaks read as one space.
RULE_TEXTS = {
    "docs/platform/KONZEPT.md": (
        "### E-78 \N{EN DASH} Runner-Geräte sind reine, austauschbare VM-Hoster: nichts Eigenes, keine Ausnahme",
        "**Identisch und austauschbar.**",
        "**Eine Software, sonst nichts.**",
        "schreibt immer alles in ihre eigene lokale Datenbank",
        "**Der Hub entscheidet alles.**",
        "**Keine eigene Identität.**",
        "**Schlüssel nur zentral.**",
        "**Keine Arbeit hängt an einem Gerät.**",
        "**Keine Ausnahme.** Nur der Auftraggeber kann diese Regel ändern.",
        "**Geschärft am 2026-12-22 (Auftraggeber, Punkt 6):**",
        "es muss vollständig egal sein auf welchem gerät die vm läuft",
        "### E-79 \N{EN DASH} Der Kunde bestellt CPU-Kerne und RAM",
        "Keine angebotene VM darf grösser sein, als auf einen M6 Mac Mini mit 32 GB RAM passt.",
        "**Geändert durch [E-84](#e-84)** (2026-12-14): Kerne und RAM sind nicht mehr unabhängig frei wählbar.",
        "### E-84 \N{EN DASH} VM-Kapazität gibt es nur in Paketen zu 1 CPU-Kern und 2 GiB RAM",
        "**Ein Paket ist 1 CPU-Kern und 2 GiB RAM.**",
        "**Die einzige Grössenangabe sind die Kerne; ohne sie 1 Kern.**",
        "**Alle Arten gleich.**",
        "### E-96 \N{EN DASH} Auf dem macOS eines Runner-Geräts läuft nur ein minimaler Starter von Lima-VMs",
        "**Ein Programm auf macOS.**",
        "**Schlimmstenfalls eine VM.**",
        "A runner device has exactly one job: to host Lima VMs.",
        "After a VM ended the device is as it was before the VM started",
        "it never grows with the number of VMs that ran",
        "Only the software that hosting a Lima VM needs is installed; everything else is uninstalled.",
        "**Das Update der eigenen Runner-Software (Auftraggeber, 2026-12-25).**",
        "Builds, Tests, Sessions und jede andere Arbeit bleiben ausgeschlossen",
    ),
    "AGENTS.md": (
        "**Runner devices are plain, interchangeable VM hosts**",
        "no work tied to one device",
        "The hub makes every decision.",
        "All private keys lie centrally, never on a device",
        "no VM is larger than fits on an M6 Mac mini with 32 GB",
    ),
    "CONTRIBUTING.md": (
        "**Runner devices are plain, interchangeable VM hosts - no exception**",
        "Never tie work to a device",
        "it must not matter at all on which device a VM runs",
        "writes everything to its own local database",
        "only the owner changes the rule",
        "**A customer orders a VM in packages of 1, 2, 4, 8 or 12 CPU cores, nothing else**",
        "a size of the class table of its device",
        "**On macOS a runner device runs only a minimal VM launcher - the worst case is one blocked VM**",
        "A runner device has one job, to host Lima VMs, and looks the same after every VM",
        "Only the packages this job needs are installed on a runner device",
    ),
    "REVIEW.md": (
        "## Runner devices are plain, interchangeable VM hosts (E-78)",
        "Each of these is a blocking defect",
        "Only the owner changes these rules.",
        "on one or on all of them",
        "possible only on the device its session already runs on",
        "offers a VM size other than the sizes of the class table",
        "## Only a minimal VM launcher on macOS (E-96)",
        "A change leaves something of an ended VM on the device",
        "A change installs a software package on a runner device that hosting a Lima VM does not need",
    ),
    "docs/platform/runbooks/ci-controller.md": ("**Stop: install nothing from this runbook on a device.**",),
    "docs/platform/runbooks/runner-installation.md": (
        "**Runner devices are plain, interchangeable VM hosts, without exception**",
        "No further device gets them",
    ),
    "docs/platform/runbooks/operator-subscriptions.md": ("**Set this up on no further device**",),
    "docs/platform/runbooks/dedicated-mac.md": ("**Set this up on no further device**",),
    "docs/platform/runbooks/model-access.md": ("**Set this up on no further device**",),
    "docs/platform/runbooks/operator-github.md": ("**Set this up on no further device**",),
}

# The LaunchDaemons of a runner device. `swiss.dfx.agent-ci` is an open deviation (KONZEPT part D, row E-78) and goes
# with package P4 of ADR-538 as E-78 changes it.
SERVICES = frozenset(
    {
        "swiss.dfx.agent-runner",
        "swiss.dfx.agent-runner.maintenance",
        "swiss.dfx.agent-runner.pf",
        "swiss.dfx.agent-ci",
        # The owner's order of 2026-12-25 (E-96 point 5): the device installs its approved release by itself.
        "swiss.dfx.agent-runner.update",
    }
)
SERVICE_RE = re.compile(r"\bswiss\.dfx\.[a-z0-9-]+(?:\.[a-z0-9-]+)*")

# The open deviations from E-62, E-76, E-78 and E-79: the first cell of each row without its links.
DEVIATIONS = frozenset(
    {
        "E-62 Ein Runner ist nur Hardware",
        "E-62 Geräte einer Organisation",
        "E-62 Kompromittierter Hub-Host",
        "E-62 Registry-Token des CI-Controllers",
        "E-62 Telegram-Brücke des gehosteten Orchestrators",
        "E-76 Ein Gerät entscheidet nichts",
        "E-78 Runner-Geräte sind austauschbare VM-Hoster",
        "E-78, E-88 Koordination auf den Runner-Geräten",
        # The owner's rule E-96 of 2026-12-22 (ADR-2020): what runs on the macOS of a runner device today, on the base
        # commit 5c5a013 already; removed by the work packages ML-01 to ML-22 of runner-host-inventory.md.
        "E-78, E-96 Software auf dem macOS der Runner-Geräte",
        # The owner's rule E-110 of 2027-01-02 (ADR-5880): the runner chooses the VM of a session, judges its room and
        # refuses placed starts for reasons of its own, on the base commit 170e69b4 already
        # (`src/agent_runner/vm/lifecycle.py`, `src/agent_runner/vm/room.py`); removed by the steps 3 to 6 of ADR-5880.
        "E-78, E-110 A runner device manages its Lima VMs and nothing inside them",
        "E-79, E-84 Mindesthardware und Preis",
    }
)
LINK_RE = re.compile(r"\[([^\]]+)\]\([^)]*\)")
RULE_RE = re.compile(r"\bE-(?:62|76|78|79)\b")


def missing(text: str, wanted: tuple[str, ...]) -> list[str]:
    """The texts of `wanted` that `text` does not hold (blanks and line breaks read as one space)."""
    flat = " ".join(text.split())
    return [item for item in wanted if item not in flat]


def services(sources: dict[str, str]) -> set[str]:
    """The LaunchDaemon labels the sources name."""
    found = {label for text in sources.values() for label in SERVICE_RE.findall(text)}
    return {label.removesuffix(".plist") for label in found}


def deviations(text: str) -> set[str]:
    """The rows of the open deviations that belong to E-62, E-76, E-78 or E-79."""
    table = text.split('<a id="d-offen"></a>', 1)[1]
    entries = doc_rows.entries(table, "Regel / Stelle")  # one entry per deviation (ADR-1040)
    cells = {LINK_RE.sub(r"\1", entry["Regel / Stelle"]).strip() for entry in entries}
    return {cell for cell in cells if RULE_RE.search(cell)}


@pytest.mark.parametrize("relative", sorted(RULE_TEXTS))
def test_the_rule_is_stated(relative: str) -> None:
    text = (REPO_ROOT / relative).read_text("utf-8")
    assert missing(text, RULE_TEXTS[relative]) == []


def test_a_device_has_no_further_service() -> None:
    sources = {str(path): path.read_text("utf-8") for path in [*RUNNER.rglob("*.py"), *UPDATES]}
    assert services(sources) == SERVICES


def test_no_new_deviation_is_recorded() -> None:
    assert deviations(KONZEPT.read_text("utf-8")) == DEVIATIONS


def test_the_checks_find_what_they_look_for() -> None:
    assert missing("one\n  two", ("one two", "three")) == ["three"]
    planted = {"a.py": 'LABEL = "swiss.dfx.agent-extra"', "b.py": '"swiss.dfx.agent-runner.plist"'}
    assert services(planted) == {"swiss.dfx.agent-extra", "swiss.dfx.agent-runner"}
    table = (
        "- Regel / Stelle: [E-62](#e-62) Vorher\n"
        '<a id="d-offen"></a>\n\n'
        "- Regel / Stelle: [E-11](#e-11) Anderes\n  - Stand: a\n"
        "- Regel / Stelle: [E-34](#e-34), [E-78](#e-78) Neues\n  - Stand: a\n\n"
        "| Regel / Stelle | Stand |\n|---|---|\n| [E-79](#e-79) Tabelle | a |\n"
    )
    assert deviations(table) == {"E-34, E-78 Neues", "E-79 Tabelle"}
