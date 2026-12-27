"""U-DOC-links (07-testing.md section 7, DOC-01): the platform documentation is complete and its links resolve.

Every relative Markdown link under `docs/platform/` must name an existing file inside the repository and, with a
fragment, an existing heading of the target document (GitHub anchor rules). External links (`https:`, `mailto:`) are
not fetched: the suite is hermetic. The indexes must list every runbook and manual check, every ADR carries its index
lines below its status paragraph (adr/README.md), and the specification must be complete. Until the repositories were
unified (INF-06) the same file ran in `agent` and `agent-core` and compared their copies of `docs/platform/`; now there
is one documentation tree and no copy to compare.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from pathlib import Path
from urllib.parse import unquote

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
DOCS = REPO_ROOT / "docs" / "platform"

SPEC_FILES = (
    "00-overview.md",
    "01-requirements.md",
    "02-data-model.md",
    "03-api.md",
    "04-crypto.md",
    "05-runner.md",
    "06-web.md",
    "07-testing.md",
    "08-monitoring.md",
    "09-milestones.md",
    "10-work-packages.md",
    "11-agent-access.md",
    "12-billing.md",
    "13-work-vm.md",
    "14-community.md",
    "15-prerequisites.md",
    "16-ci-runners.md",
    "17-dedicated-mac.md",
    "18-working-modes.md",
)
# Runbooks the work packages require (09-milestones.md WP-M3-07, DOC-01 scope).
RUNBOOKS = (
    "platform-root-key.md",
    "device-certification.md",
    "golden-image-release.md",
    "claude-code-upgrade-gate.md",
    "runner-installation.md",
    "hub-operation.md",
    "monitoring-patch-handover.md",
    "export-restore.md",
    "local-development-and-tests.md",
)

# Parts of docs/platform that were the same in both former repositories (DOC-01 decision 1, DOC-02); their links stay
# inside docs/platform, so the documentation can be read on its own.
SHARED = (
    "README.md",
    "PLATFORM-DESIGN.md",
    "CUTOVER.md",
    "spec-deviations.md",
    "spec",
    "adr",
    "runbooks",
    "manual-checks",
)

FENCE_RE = re.compile(r"^(```|~~~).*?^\1[^\n]*$", re.MULTILINE | re.DOTALL)
INLINE_CODE_RE = re.compile(r"(`+)(?:(?!\1).)+?\1", re.DOTALL)
LINK_RE = re.compile(r"!?\[(?:[^\[\]]|\[[^\[\]]*\])*\]\(\s*<?([^)\s>]+)>?(?:\s+\"[^\"]*\")?\s*\)")
HEADING_RE = re.compile(r"^(#{1,6})[ \t]+(.+?)[ \t#]*$", re.MULTILINE)
HTML_ANCHOR_RE = re.compile(r"<a\s+(?:name|id)=\"([^\"]+)\"", re.IGNORECASE)
EXTERNAL_RE = re.compile(r"^[a-z][a-z0-9+.-]*:", re.IGNORECASE)
ADR_RE = re.compile(r"^(\d{3,})-[a-z0-9-]+\.md$")
# The index lines of every ADR, in this order after its status paragraph and a blank line (adr/README.md); one
# `ADR_SUMMARY` line may follow them, nothing else. The KONZEPT label is a link: newer ADRs cite the concept by link
# only.
ADR_HEADER = ("- [KONZEPT](../KONZEPT.md): ", "- Deviates from DESIGN.md: ")
ADR_SUMMARY = "- Summary: "
ADR_STATUS_RE = re.compile(r"Status: \S")
# A register row that waits for a correction package: "open defect until KOR-04".
OPEN_UNTIL_RE = re.compile(r"open defect until ([A-Z]+-\d+)")
# The closed list of the register's "Handling" column (its status paragraph).
HANDLING = ("spec updated", "as built", "deviation", "open defect")
# A concrete path into the documentation named in a code span (`docs/platform/x.md`, `…/x.md#part`, `…/x.md:12`);
# patterns with placeholders or globs (`<id>`, `**`) are not paths.
DOC_PATH_RE = re.compile(r"`docs/platform/([^`\s<>*#:]*)[^`\s<>*]*`")


def strip_code(text: str) -> str:
    """Text without fenced blocks and inline code spans (links inside code are not links)."""
    return INLINE_CODE_RE.sub("", FENCE_RE.sub("", text))


def slug(heading: str) -> str:
    """GitHub anchor of a heading: link text kept, code marks dropped, lower case, punctuation removed."""
    text = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", heading)
    text = re.sub(r"[`*]", "", text).strip().lower()
    text = re.sub(r"[^\w\- ]", "", text)
    return text.replace(" ", "-")


def anchors(text: str) -> set[str]:
    """Every anchor a document offers: heading slugs (duplicates numbered like GitHub) and explicit HTML anchors."""
    found: set[str] = set(HTML_ANCHOR_RE.findall(text))
    seen: dict[str, int] = {}
    for match in HEADING_RE.finditer(FENCE_RE.sub("", text)):
        base = slug(match.group(2))
        count = seen.get(base, 0)
        seen[base] = count + 1
        found.add(base if count == 0 else f"{base}-{count}")
    return found


def links(text: str) -> list[str]:
    return LINK_RE.findall(strip_code(text))


def link_problems(source: Path, target: str, root: Path, by_path: dict[Path, set[str]] | None = None) -> list[str]:
    """Problems of one link target written in `source` (empty list: the link resolves)."""
    if EXTERNAL_RE.match(target):
        return []
    path_part, _, fragment = target.partition("#")
    resolved = (source.parent / unquote(path_part)).resolve() if path_part else source.resolve()
    if not resolved.is_relative_to(root.resolve()):
        return [f"{target}: leaves the repository"]
    if not resolved.exists():
        return [f"{target}: no such file"]
    if fragment and resolved.suffix == ".md":
        if by_path is None:
            by_path = {}
        if resolved not in by_path:
            by_path[resolved] = anchors(resolved.read_text("utf-8"))
        if unquote(fragment) not in by_path[resolved]:
            return [f"{target}: no heading #{fragment}"]
    return []


def markdown_files(docs: Path) -> Iterator[Path]:
    yield from sorted(docs.rglob("*.md"))


def check_links(root: Path) -> list[str]:
    # Parse a frequently linked document once per scan. Nothing survives a new scan or a change of tree.
    by_path: dict[Path, set[str]] = {}
    problems = []
    for path in markdown_files(root / "docs" / "platform"):
        rel = path.relative_to(root)
        for target in links(path.read_text("utf-8")):
            problems += [f"{rel}: {item}" for item in link_problems(path, target, root, by_path)]
    return problems


def shared_files(docs: Path) -> list[Path]:
    """The shared documentation files, relative to `docs`."""
    found: list[Path] = []
    for name in SHARED:
        top = docs / name
        found += [top] if top.is_file() else sorted(path for path in top.rglob("*") if path.is_file())
    return sorted(path.relative_to(docs) for path in found)


def leaving_links(docs: Path) -> list[str]:
    """Links of the shared files whose target lies outside `docs`."""
    problems = []
    for rel in shared_files(docs):
        if rel.suffix != ".md":
            continue
        source = docs / rel
        for target in links(source.read_text("utf-8")):
            path_part = target.partition("#")[0]
            if EXTERNAL_RE.match(target) or not path_part:
                continue
            if not (source.parent / unquote(path_part)).resolve().is_relative_to(docs.resolve()):
                problems.append(f"{rel}: {target}")
    return problems


def unknown_doc_paths(docs: Path) -> list[str]:
    """Paths `docs/platform/...` named in code spans of the shared files that do not exist."""
    problems = []
    for rel in shared_files(docs):
        if rel.suffix != ".md":
            continue
        for named in DOC_PATH_RE.findall((docs / rel).read_text("utf-8")):
            if not (docs / named).exists():
                problems.append(f"{rel}: docs/platform/{named}")
    return problems


def stale_open_defects(docs: Path) -> list[str]:
    """Packages named by "open defect until <id>" in the register that are done: their decisions file exists (a package
    writes `decisions/<id>.md` with its merge)."""
    named = OPEN_UNTIL_RE.findall((docs / "spec-deviations.md").read_text("utf-8"))
    return [ident for ident in named if (docs / "decisions" / f"{ident}.md").exists()]


def unknown_handling(register: str) -> list[str]:
    """Register rows whose last cell is not one of `HANDLING` (an open defect may name its package: "… until <id>")."""
    problems = []
    for line in register.splitlines():
        cells = [cell.strip() for cell in line.strip().strip("|").split("|")] if line.startswith("|") else []
        if len(cells) < 2 or cells[-1] in ("Handling", "") or set(cells[-1]) <= set("-:"):
            continue
        if cells[-1] not in HANDLING and not OPEN_UNTIL_RE.fullmatch(cells[-1]):
            problems.append(cells[0])
    return problems


def list_entries(lines: list[str]) -> list[str]:
    """The entries of a list: a line indented by whitespace continues the entry above it (one sentence per line,
    ADR-1040) and is joined to it with one space."""
    entries: list[str] = []
    for line in lines:
        if entries and line[:1].isspace():
            entries[-1] += " " + line.strip()
        else:
            entries.append(line)
    return entries


def adr_headers_missing(directory: Path, names: list[str]) -> list[str]:
    """`<name>: <what>` for every ADR of `names` whose head is not the title, a blank line, the status paragraph
    (`Status: ` up to the next blank line), a blank line and the index lines `ADR_HEADER`, each with a value, followed
    by at most one `ADR_SUMMARY` line with a value before the next blank line. The ADR files are the index, so each one
    carries what the table of adr/README.md held."""
    problems = []
    for name in names:
        lines = (directory / name).read_text("utf-8").splitlines()
        if len(lines) < 3 or not lines[0].startswith("# ADR-") or lines[1] != "" or not ADR_STATUS_RE.match(lines[2]):
            problems.append(f"{name}: title, blank line, Status:")
            continue
        end = lines.index("", 2) if "" in lines[2:] else len(lines)
        block = lines[end + 1 :]
        block = list_entries(block[: block.index("")] if "" in block else block)
        for position, start in enumerate(ADR_HEADER):
            line = block[position] if position < len(block) else ""
            if not line.startswith(start) or not line[len(start) :].strip():
                problems.append(f"{name}: {start.strip()}")
        rest = block[len(ADR_HEADER) :]
        if len(rest) > 1 or (rest and (not rest[0].startswith(ADR_SUMMARY) or not rest[0][len(ADR_SUMMARY) :].strip())):
            problems.append(f"{name}: only one {ADR_SUMMARY.strip()} line may follow")
    return problems


def unindexed(directory: Path, names: list[str]) -> list[str]:
    """Names of `directory` that its README.md does not link to."""
    readme = directory / "README.md"
    listed = {target.partition("#")[0] for target in links(readme.read_text("utf-8"))} if readme.exists() else set()
    return [name for name in names if name not in listed]


def test_links_resolve() -> None:
    assert check_links(REPO_ROOT) == []


def test_specification_is_complete() -> None:
    assert sorted(path.name for path in (DOCS / "spec").glob("*.md")) == list(SPEC_FILES)


def test_adrs_are_numbered_uniquely_and_carry_their_index_lines() -> None:
    # A new ADR takes the number of its pull request (adr/README.md), so numbers have gaps; they stay unique and start
    # at 1. There is no table in adr/README.md: each ADR carries its index lines itself.
    names = sorted(path.name for path in (DOCS / "adr").glob("*.md") if path.name != "README.md")
    numbers = [int(match.group(1)) for name in names if (match := ADR_RE.match(name))]
    assert len(numbers) == len(names)
    assert min(numbers) == 1
    assert len(set(numbers)) == len(numbers)
    assert adr_headers_missing(DOCS / "adr", names) == []


def test_runbooks_exist_and_are_indexed() -> None:
    names = sorted(path.name for path in (DOCS / "runbooks").glob("*.md") if path.name != "README.md")
    assert set(RUNBOOKS) <= set(names)
    assert unindexed(DOCS / "runbooks", names) == []


def test_manual_checks_are_indexed() -> None:
    names = sorted(path.name for path in (DOCS / "manual-checks").glob("*.md") if path.name != "README.md")
    assert names
    assert unindexed(DOCS / "manual-checks", names) == []


def test_entry_page_links_every_area() -> None:
    targets = {target.partition("#")[0] for target in links((DOCS / "README.md").read_text("utf-8"))}
    expected = {"PLATFORM-DESIGN.md", "spec/00-overview.md", "adr/README.md", "decisions/README.md"}
    expected |= {"runbooks/README.md", "manual-checks/README.md", "spec-deviations.md", "CUTOVER.md"}
    assert expected <= targets


def test_shared_links_stay_inside_the_documentation() -> None:
    assert leaving_links(DOCS) == []


def test_named_documentation_paths_exist() -> None:
    assert unknown_doc_paths(DOCS) == []


def test_register_names_no_finished_correction_as_pending() -> None:
    assert stale_open_defects(DOCS) == []


def test_register_handling_comes_from_the_closed_list() -> None:
    assert unknown_handling((DOCS / "spec-deviations.md").read_text("utf-8")) == []


# The checker itself, on samples built in a temporary tree.


@pytest.mark.parametrize(
    ("heading", "expected"),
    [
        ("5. Repository layout", "5-repository-layout"),
        (
            "ADR-027: Work-package conventions (parallel implementation)",
            "adr-027-work-package-conventions-parallel-implementation",
        ),
        (
            "4.2 Managed settings (`/etc/claude-code/managed-settings.json`, root 0644)",
            "42-managed-settings-etcclaude-codemanaged-settingsjson-root-0644",
        ),
        ("Platform root \N{EN DASH} loss", "platform-root--loss"),
        ("See [the API](03-api.md) *now*", "see-the-api-now"),
        ("Prüfung", "prüfung"),
    ],
)
def test_slug_follows_github(heading: str, expected: str) -> None:
    assert slug(heading) == expected


def test_anchors_number_duplicates_and_skip_code() -> None:
    text = '# A\n## A\n```\n# Not a heading\n```\n<a name="x-y"></a>\n'
    assert anchors(text) == {"a", "a-1", "x-y"}


def test_links_ignore_code_and_read_titles() -> None:
    text = 'See [a](a.md "Title") and ![i](img/x.png), [b [c]](<b.md>) `[no](x.md)`\n```\n[no](y.md)\n```\n'
    assert links(text) == ["a.md", "img/x.png", "b.md"]


def test_anchor_reuse_is_scoped_to_one_scan(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    docs = tmp_path / "docs" / "platform"
    docs.mkdir(parents=True)
    page = docs / "a.md"
    page.write_text("# A\n# B\n", "utf-8")
    (docs / "b.md").write_text("[a](a.md#a) [b](a.md#b)\n", "utf-8")
    calls: list[str] = []
    original = anchors

    def count(text: str) -> set[str]:
        calls.append(text)
        return original(text)

    monkeypatch.setitem(globals(), "anchors", count)
    assert check_links(tmp_path) == []
    assert len(calls) == 1
    page.write_text("# A\n", "utf-8")
    assert check_links(tmp_path) == ["docs/platform/b.md: a.md#b: no heading #b"]
    assert len(calls) == 2


def test_check_links_reports_every_kind(tmp_path: Path) -> None:
    docs = tmp_path / "docs" / "platform"
    (docs / "spec").mkdir(parents=True)
    (docs / "spec" / "a.md").write_text("# Title\n## Part two\n", "utf-8")
    (tmp_path / "Makefile").write_text("all:\n", "utf-8")
    (docs / "README.md").write_text(
        "[ok](spec/a.md#part-two) [self](#top) [top](#index) [web](https://example.org/x)\n"
        "[mail](mailto:a@example.org) [repo](../../Makefile) [missing](spec/b.md)\n"
        "[anchor](spec/a.md#nope) [out](../../../x.md) [title](spec/a.md#title)\n"
        "# Index\n",
        "utf-8",
    )
    assert link_problems(docs / "README.md", "spec/a.md#part-two", tmp_path) == []
    assert link_problems(docs / "README.md", "spec/a.md#nope", tmp_path) == ["spec/a.md#nope: no heading #nope"]
    assert check_links(tmp_path) == [
        "docs/platform/README.md: #top: no heading #top",
        "docs/platform/README.md: spec/b.md: no such file",
        "docs/platform/README.md: spec/a.md#nope: no heading #nope",
        "docs/platform/README.md: ../../../x.md: leaves the repository",
    ]


def test_adr_headers_missing_names_each_missing_line(tmp_path: Path) -> None:
    index = "- [KONZEPT](../KONZEPT.md): E-1\n- Deviates from DESIGN.md: no\n"
    samples = {
        "001-a.md": f"# ADR-001: A\n\nStatus: Accepted\n\n{index}- Summary: a\n\nText\n",
        "002-b.md": f"# ADR-002: B\n\nStatus: Accepted; amended by ADR-009\nfor the second case.\n\n{index}",
        "003-c.md": f"# ADR-003: C\n\nStatus: Accepted, cut\n{index}in the middle.\n\nText\n",
        "004-d.md": "# ADR-004: D\n\nStatus: Accepted\n\n- [KONZEPT](../KONZEPT.md): \n- Deviates: no\n",
        "005-e.md": "# ADR-005: E\n\nProposed\n",
        "006-f.md": "# ADR-006: F\n\nStatus: Accepted",
        "007-g.md": f"# ADR-007: G\n\nStatus: Accepted\n\n{index}- KONZEPT: copied from the context\n\nText\n",
        "008-h.md": f"# ADR-008: H\n\nStatus: Accepted\n\n{index}- Summary: h\n- Summary: again\n",
        "009-i.md": f"# ADR-009: I\n\nStatus: Accepted\n\n{index}- Summary: \n\nText\n",
        "010-j.md": "# ADR-010: J\n",
        "011-k.md": f"ADR-011: K\n\nStatus: Accepted\n\n{index}",
        "012-l.md": f"# ADR-012: L\nStatus: Accepted\n\n{index}",
        "013-m.md": f"# ADR-013: M\n\nStatus: \n\n{index}",
        "014-n.md": f"# ADR-014: N\n\nStatus: Accepted.\nMore.\n\n{index}- Summary: n.\n  More of n.\n\nText\n",
        "015-o.md": f"# ADR-015: O\n\nStatus: Accepted\n\n{index}- Summary: o.\n  More of o.\n- Summary: again\n",
    }
    for name, text in samples.items():
        (tmp_path / name).write_text(text, "utf-8")
    assert adr_headers_missing(tmp_path, list(samples)) == [
        "003-c.md: - [KONZEPT](../KONZEPT.md):",
        "003-c.md: - Deviates from DESIGN.md:",
        "004-d.md: - [KONZEPT](../KONZEPT.md):",
        "004-d.md: - Deviates from DESIGN.md:",
        "005-e.md: title, blank line, Status:",
        "006-f.md: - [KONZEPT](../KONZEPT.md):",
        "006-f.md: - Deviates from DESIGN.md:",
        "007-g.md: only one - Summary: line may follow",
        "008-h.md: only one - Summary: line may follow",
        "009-i.md: only one - Summary: line may follow",
        "010-j.md: title, blank line, Status:",
        "011-k.md: title, blank line, Status:",
        "012-l.md: title, blank line, Status:",
        "013-m.md: title, blank line, Status:",
        "015-o.md: only one - Summary: line may follow",
    ]


def test_unindexed_names_missing_entries(tmp_path: Path) -> None:
    assert unindexed(tmp_path, ["a.md"]) == ["a.md"]
    (tmp_path / "README.md").write_text("[a](a.md#x) and `[b](b.md)`\n", "utf-8")
    assert unindexed(tmp_path, ["a.md", "b.md"]) == ["b.md"]


def test_non_markdown_targets_are_not_searched_for_anchors(tmp_path: Path) -> None:
    (tmp_path / "x.json").write_text("{}", "utf-8")
    assert link_problems(tmp_path / "a.md", "x.json#/defs", tmp_path) == []


def test_leaving_links(tmp_path: Path) -> None:
    docs = tmp_path / "a" / "docs" / "platform"
    (docs / "spec").mkdir(parents=True)
    (docs / "README.md").write_text("[in](spec/x.md) [out](../../Makefile) [web](https://example.org) [top](#a)\n")
    (docs / "spec" / "x.md").write_text("# A\n", "utf-8")
    (docs / "decisions").mkdir()
    (docs / "decisions" / "y.md").write_text("[out](../../../Makefile)\n", "utf-8")
    assert leaving_links(docs) == ["README.md: ../../Makefile"]


def test_unknown_doc_paths(tmp_path: Path) -> None:
    docs = tmp_path / "a" / "docs" / "platform"
    (docs / "runbooks").mkdir(parents=True)
    (docs / "decisions").mkdir()
    (docs / "decisions" / "A-1.md").write_text("", "utf-8")
    (docs / "README.md").write_text("", "utf-8")
    (docs / "runbooks" / "x.json").write_text("`docs/platform/runbooks/gone.md`", "utf-8")
    (docs / "runbooks" / "r.md").write_text(
        "`docs/platform/README.md#part` `docs/platform/runbooks/r.md:3` `docs/platform/decisions/<id>.md`\n"
        "`docs/platform/**` `docs/platform/decisions/A-1.md` `docs/platform/decisions/B-1.md`\n"
        "`docs/platform/acceptance/C-1.md` `docs/platform/runbooks/gone.md` `docs/platform/`\n",
        "utf-8",
    )
    assert unknown_doc_paths(docs) == [
        "runbooks/r.md: docs/platform/decisions/B-1.md",
        "runbooks/r.md: docs/platform/acceptance/C-1.md",
        "runbooks/r.md: docs/platform/runbooks/gone.md",
    ]


def test_stale_open_defects_by_decisions_file(tmp_path: Path) -> None:
    (tmp_path / "decisions").mkdir(parents=True)
    (tmp_path / "decisions" / "K-1.md").write_text("", "utf-8")
    (tmp_path / "spec-deviations.md").write_text(
        "| x | open defect until K-1 |\n| y | open defect until K-2 |\n", "utf-8"
    )
    assert stale_open_defects(tmp_path) == ["K-1"]


def test_unknown_handling_reads_the_last_cell() -> None:
    register = (
        "| § | As built | Source | Handling |\n|---|---|---|---|\n| a | x | s | as built |\n"
        "| b | x | s | open defect until K-1 |\n| c | x | s | as built (closed) |\n| d | x | s | |\ntext | e |\n"
    )
    assert unknown_handling(register) == ["c"]


# --- the order of the runs (ADR-3478) ---------------------------------------------------------------------------

ORDER_TOPIC = "images/harness/topics/run-order.md"
ORDER_STEPS = (
    "1. Review 1 of the current head comes first.",
    "2. Then the light checks of exactly that head start, by themselves",
    "3. A heavy run starts only when every light check of that head is green.",
    "4. A new head starts again at 1.",
)
REVERSED_ORDER = (
    "Push the rows before Review 1",
    "Test the finished state of your change before Review 1",
    "The touched runs come before Review 1",
    "started by hand on the branch, without a review",
    "of this repository by hand, without a review",
    "tell you to start named light checks earlier",
    "One red light check does not hold back",
    "When that is the only failure",
    "red check that asks for its own heavy run",
)
"""The sentences that let a heavy run or a light check start ahead of its place: those before ADR-3478, and an exception
to fully green light checks."""


def flat(path: Path) -> str:
    return " ".join(path.read_text("utf-8").split())


def test_the_order_of_the_runs_stands_in_its_topic() -> None:
    text = flat(REPO_ROOT / ORDER_TOPIC)
    places = [text.index(step) for step in ORDER_STEPS]
    assert places == sorted(places)
    chain = "Review 1, light checks fully green, heavy runs, their rows, the check of the rows."
    assert chain in text
    assert "Forbidden are a heavy run before green light checks, a light check before a Review 1 without" in text


@pytest.mark.parametrize("name", ["CONTRIBUTING.md", "docs/a38.md", "docs/pull-request-lifecycle.md"])
def test_the_rule_texts_link_to_the_order_of_the_runs(name: str) -> None:
    assert ORDER_TOPIC in flat(REPO_ROOT / name)


def test_no_text_lets_a_run_start_ahead_of_the_order() -> None:
    texts = [path for pattern in ("*.md", "docs/**/*.md", "images/**/*.md") for path in REPO_ROOT.glob(pattern)]
    assert [(path.name, old) for path in texts for old in REVERSED_ORDER if old in flat(path)] == []
