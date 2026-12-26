"""`core_repos.json` equals the section "Core repositories" of `docs/a38.md` (ADR-1137 section 1).

The document is the one place that declares the core repositories; this test fails when the file and the document
differ in a repository, a branch or a heavy suite name, so a repository added to or removed from the document is added
to or removed from the file in the same pull request.

How the section is read (`parse_section`): one entry per line `- Repository: ...`, in order. A repository named in a
code span is `owner/name`; one the document names without its name is one of `ALIASES`. Its line `Branches:` lists the
branches, comma-separated (`main only` is one branch). Its heavy suites are the code spans of its line `Heavy suites
...:` that are no file path (no `/`); `none` is no suite. The line `Listed: once the App reaches it` is the
file's `when: reached`. A name the document writes without a code span is no suite
name of the file.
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
_HEAVY = re.compile(r"^  - Heavy suites[^:]*: (.+)$")
_SPAN = re.compile(r"`([^`]+)`")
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


def _heavy(value: str) -> tuple[str, ...]:
    if value.strip() == "none":
        return ()
    names: list[str] = []
    for name in _SPAN.findall(value):
        if "/" not in name and name not in names:
            names.append(name)
    return tuple(names)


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
        branches, heavy = _BRANCHES.match(line), _HEAVY.match(line)
        if branches is not None and entries:
            entries[-1]["branches"] = _branches(branches.group(1))
        elif heavy is not None and entries:
            entries[-1]["heavy_suites"] = _heavy(heavy.group(1))
    found: list[CoreRepo] = []
    for fields in entries:
        if "branches" not in fields or "heavy_suites" not in fields:
            raise ValueError("an entry of the section lacks its branches or heavy suites")
        found.append(CoreRepo(**fields))  # type: ignore[arg-type]
    return tuple(found)


def test_the_file_equals_the_section_of_the_document() -> None:
    assert core_repos.load() == parse_section(DOC.read_text(encoding="utf-8"))


SAMPLE = """# A38

### Core repositories

- Repository: `DFXswiss/one`
  - Branches: develop, staging, main
  - Light checks: `ignored`
  - Heavy suites (by hand; mandatory in stage 3): `suite`, `other` (with `suite`); `.agent/ci.json`: `web`
- Repository: the private API repository
  - Branches: main only
  - Heavy suites (by hand; mandatory in stage 3): none
- Repository: `other/two`
  - Branches: develop, main
  - Listed: once the App reaches it
  - Heavy suites (by hand; mandatory in stage 3): none

## Next
- Repository: `DFXswiss/after`
"""


def test_the_section_is_read_by_its_rules() -> None:
    assert parse_section(SAMPLE) == (
        CoreRepo("DFXswiss/one", None, ("develop", "staging", "main"), ("suite", "other", "web")),
        CoreRepo(None, "api", ("main",), ()),
        CoreRepo("other/two", None, ("develop", "main"), (), when_reached=True),
    )


@pytest.mark.parametrize(
    "change",
    [
        ("- Repository: `DFXswiss/one`", "- Repository: `DFXswiss/two`"),
        ("develop, staging, main", "develop, main"),
        ("`other`", "`renamed`"),
        ("  - Listed: once the App reaches it\n", ""),
        ("\n\n## Next", "\n- Repository: `DFXswiss/new`\n  - Branches: main\n  - Heavy suites: none\n\n## Next"),
    ],
)
def test_a_difference_in_a_repository_a_branch_or_a_suite_is_found(change: tuple[str, str]) -> None:
    assert parse_section(SAMPLE.replace(*change)) != parse_section(SAMPLE)


def test_an_unknown_unnamed_repository_and_an_incomplete_entry_are_refused() -> None:
    with pytest.raises(ValueError, match="unknown repository"):
        parse_section(SAMPLE.replace("the private API repository", "a secret repository"))
    with pytest.raises(ValueError, match="lacks"):
        parse_section(SAMPLE.replace("  - Branches: main only\n", ""))
