"""`core_repos.json` equals the section "Core repositories" of `docs/a38.md` (ADR-1137 section 1).

The document is the one place that declares the core repositories; this test fails when the file and the document
differ in a repository or a branch, so a repository added to or removed from the document is added to or removed from
the file in the same pull request.

How the section is read (`parse_section`): one entry per line `- Repository: ...`, in order. A repository named in a
code span is `owner/name`; one the document names without its name is one of `ALIASES`. Its line `Branches:` lists the
branches, comma-separated (`main only` is one branch). The line `Listed: once the App reaches it` is the file's
`when: reached`. The heavy suites the document names run in no CI (ADR-4554) and are no part of the file.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from agent_hub.pulls import core_repos
from agent_hub.pulls.core_repos import CoreRepo

DOC = Path(__file__).resolve().parents[4] / "docs" / "a38.md"
HEADING = "### Core repositories"
ALIASES = {"the private API repository": "api", "the organization's internal repository": "internal"}
"""The repositories the document names without their names, and the aliases of the file (ADR-1137 section 1)."""
_ENTRY = re.compile(r"^- Repository: (?:`([^`]+)`|(.+))$")
_BRANCHES = re.compile(r"^  - Branches: (.+)$")
_HEAVY = "  - Heavy suites"
_NEVER = "  - Heavy suites (never in the CI): "
_REACHED = "  - Listed: once the App reaches it"


def section(text: str) -> list[str]:
    """The lines of the section, up to the next heading of level 2 or 3."""
    lines = text.splitlines()
    start = lines.index(HEADING) + 1
    found: list[str] = []
    for line in lines[start:]:
        if line.startswith(("## ", "### ")):
            break
        found.append(line)
    return found


def _branches(value: str) -> tuple[str, ...]:
    value = value.removesuffix(" only")
    return tuple(part.strip() for part in value.split(","))


def parse_section(text: str) -> tuple[CoreRepo, ...]:
    """The entries of the section (module docstring); refuses an entry without its lines or with an unknown name."""
    entries: list[dict[str, object]] = []
    for line in section(text):
        entry = _ENTRY.match(line)
        if entry is not None:
            if entry.group(1) is not None:
                entries.append({"repo": entry.group(1), "alias": None})
            elif entry.group(2) in ALIASES:
                entries.append({"repo": None, "alias": ALIASES[entry.group(2)]})
            else:
                raise ValueError(f"unknown repository: {entry.group(2)}")
            continue
        if line == _REACHED and entries:
            entries[-1]["when_reached"] = True
            continue
        branches = _BRANCHES.match(line)
        if branches is not None and entries:
            entries[-1]["branches"] = _branches(branches.group(1))
    found: list[CoreRepo] = []
    for fields in entries:
        if "branches" not in fields:
            raise ValueError("an entry of the section lacks its branches")
        found.append(CoreRepo(**fields))  # type: ignore[arg-type]
    return tuple(found)


def test_the_file_equals_the_section_of_the_document() -> None:
    assert core_repos.load() == parse_section(DOC.read_text(encoding="utf-8"))


def test_the_document_names_heavy_suites_only_as_runs_outside_the_ci() -> None:
    """ADR-4554: one such line per repository, and none that says a heavy suite starts in the CI, by hand or not."""
    lines = section(DOC.read_text(encoding="utf-8"))
    heavy = [line for line in lines if line.startswith(_HEAVY)]
    assert len(heavy) == len(core_repos.load())
    assert [line for line in heavy if not line.startswith(_NEVER)] == []


SAMPLE = """# A38

### Core repositories

- Repository: `DFXswiss/one`
  - Branches: develop, staging, main
  - Light checks: `ignored`
  - Heavy suites (never in the CI): `suite`
- Repository: the private API repository
  - Branches: main only
- Repository: `other/two`
  - Branches: develop, main
  - Listed: once the App reaches it

## Next
- Repository: `DFXswiss/after`
"""


def test_the_section_is_read_by_its_rules() -> None:
    assert parse_section(SAMPLE) == (
        CoreRepo("DFXswiss/one", None, ("develop", "staging", "main")),
        CoreRepo(None, "api", ("main",)),
        CoreRepo("other/two", None, ("develop", "main"), when_reached=True),
    )


@pytest.mark.parametrize(
    "change",
    [
        ("- Repository: `DFXswiss/one`", "- Repository: `DFXswiss/two`"),
        ("develop, staging, main", "develop, main"),
        ("  - Listed: once the App reaches it\n", ""),
        ("\n\n## Next", "\n- Repository: `DFXswiss/new`\n  - Branches: main\n\n## Next"),
    ],
)
def test_a_difference_in_a_repository_or_a_branch_is_found(change: tuple[str, str]) -> None:
    assert parse_section(SAMPLE.replace(*change)) != parse_section(SAMPLE)


def test_an_unknown_unnamed_repository_and_an_incomplete_entry_are_refused() -> None:
    with pytest.raises(ValueError, match="unknown repository"):
        parse_section(SAMPLE.replace("the private API repository", "a secret repository"))
    with pytest.raises(ValueError, match="lacks"):
        parse_section(SAMPLE.replace("  - Branches: main only\n", ""))
