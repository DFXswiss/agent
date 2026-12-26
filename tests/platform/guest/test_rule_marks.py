"""U-GST-rules (ADR-2944): the marks of the session rules for some sessions only - `<!-- for: <terms> -->` to
`<!-- for end -->` (`harness.addressed`) - who reads them (`harness.Audience`) and the reference files beside the rules
(`harness.load_rules`)."""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any

import pytest

from agent_guest import harness, profiles

COMMIT = {"name": "own", "operations": ["github.commit"], "reads": "all"}
MERGE = {"name": "own", "operations": ["github.merge"], "reads": "all"}
WITHOUT_FILES = {**COMMIT, "withheld_tools": ["Edit", "NotebookEdit", "Write"]}
HOSTED = {"name": "orchestrator", "operations": ["github.checkout"], "reads": "all"}
ANALYSIS = {"name": "analysis", "operations": [], "reads": "all"}
BRIEFED = {**WITHOUT_FILES, "name": "any", "brief": "orchestrator_session"}


def block(terms: str, *lines: str) -> str:
    return "\n".join([f"<!-- for: {terms} -->", *(lines or ("X",)), harness.FOR_END])


def reads(terms: str, depth: int = 0, profile: dict[str, Any] | None = None) -> bool:
    """Whether a session of `depth` with `profile` reads a block of `terms`; the marks themselves never stay."""
    text = harness.addressed(f"A\n{block(terms)}\nB", harness.Audience.of(depth, profile))
    assert text in ("A\nX\nB", "A\nB")
    return text == "A\nX\nB"


@pytest.mark.parametrize(
    ("term", "holds", "holds_not"),
    [
        ("main", (0, None), (1, None)),
        ("subagent", (1, None), (0, None)),
        ("subagent", (3, COMMIT), (0, COMMIT)),
        ("hosted", (0, HOSTED), (0, None)),
        ("hosted", (0, HOSTED), (1, HOSTED)),  # a brief holds for the main session only
        ("orchestrator", (0, BRIEFED), (0, WITHOUT_FILES)),
        ("orchestrator", (0, BRIEFED), (1, BRIEFED)),
        ("orchestrator", (0, BRIEFED), (0, {**COMMIT, "name": "task_orchestrator"})),  # the brief, never the name
        ("analysis", (0, ANALYSIS), (0, COMMIT)),
        ("analysis", (0, ANALYSIS), (1, ANALYSIS)),
        ("op:github.commit", (0, COMMIT), (0, MERGE)),
        ("op:github.commit", (1, None), (1, MERGE)),  # no profile: every type
        ("tool:Write", (0, COMMIT), (0, WITHOUT_FILES)),
        ("tool:Edit", (0, None), (0, HOSTED)),
        ("tool:NotebookEdit", (0, None), (0, HOSTED)),
        ("tool:AskUserQuestion", (0, WITHOUT_FILES), (0, HOSTED)),
    ],
)
def test_every_term_and_its_negation(
    term: str, holds: tuple[int, dict[str, Any] | None], holds_not: tuple[int, dict[str, Any] | None]
) -> None:
    assert (reads(term, *holds), reads(f"!{term}", *holds)) == (True, False)
    assert (reads(term, *holds_not), reads(f"!{term}", *holds_not)) == (False, True)


def test_the_cases_above_name_every_term() -> None:
    """The known terms: five roles, two modes, the tools a profile can withhold, and `op:` with any operation type."""
    assert {"main", "subagent", "hosted", "orchestrator", "analysis"} == harness.ROLE_TERMS
    assert {"monitor", "coordinator"} == harness.MODE_TERMS
    assert {"tool:Write", "tool:Edit", "tool:NotebookEdit", "tool:AskUserQuestion"} == harness.TOOL_TERMS
    assert {term.removeprefix("tool:") for term in harness.TOOL_TERMS} == set(profiles.ORCHESTRATOR_WITHHELD)


@pytest.mark.parametrize("mode", ["monitor", "coordinator"])
def test_a_mode_never_hides_a_rule(mode: str) -> None:
    """The guest cannot know a working mode reliably (it changes while the session runs), so a block that names one
    is read whichever way it names it; the other terms of the block still decide."""
    for depth, profile in ((0, None), (1, None), (0, HOSTED)):
        assert reads(mode, depth, profile)
        assert reads(f"!{mode}", depth, profile)
    assert not reads(f"subagent {mode}")
    assert not reads(f"!{mode} !main")
    assert reads(f"main !{mode}")


def test_the_terms_of_a_block_all_have_to_hold() -> None:
    """A conjunction like the switch blocks; an alternative is a second block."""
    assert reads("main op:github.commit !tool:Write", 0, WITHOUT_FILES)
    assert not reads("main op:github.commit !tool:Write", 0, COMMIT)
    assert not reads("main op:github.commit !tool:Write", 1, WITHOUT_FILES)
    assert reads("main !hosted !analysis !orchestrator", 0, COMMIT)
    assert not reads("main !hosted !analysis !orchestrator", 0, BRIEFED)


def test_a_block_may_hold_switch_blocks() -> None:
    text = "\n".join(
        [
            "A",
            block("main", "M", "<!-- switch: task_todos -->", "T", "<!-- switch end -->", "N"),
            "<!-- switch: !task_todos -->",
            "U",
            "<!-- switch end -->",
            block("subagent", "<!-- switch: task_todos -->", "S", "<!-- switch end -->"),
            "B",
        ]
    )
    main, child = harness.Audience.of(0, None), harness.Audience.of(1, None)
    on = frozenset({"task_todos"})
    assert harness.selected(text, main) == "A\nM\nN\nU\nB"
    assert harness.selected(text, main, on) == "A\nM\nT\nN\nB"
    assert harness.selected(text, child) == "A\nU\nB"
    assert harness.selected(text, child, on) == "A\nS\nB"


def test_a_text_without_marks_stays_as_it_is() -> None:
    text = "# Rules\n\n<!-- a comment -->\n  <!-- for: indented is text -->\nNo programs.\n"
    assert harness.addressed(text, harness.Audience()) == text


SWITCH = "<!-- switch: task_todos -->"
MALFORMED = {
    "not closed": "<!-- for: main -->\nA",
    "not opened": "A\n<!-- for end -->",
    "closed twice": block("main") + "\n<!-- for end -->",
    "nested": block("main", block("subagent")),
    "inside a switch block": f"{SWITCH}\n{block('main')}\n<!-- switch end -->",
    "crosses a switch block": f"{SWITCH}\n<!-- for: main -->\nA\n<!-- switch end -->\n<!-- for end -->",
    "ends inside a switch block": f"<!-- for: main -->\n{SWITCH}\n<!-- for end -->\n<!-- switch end -->",
    "no term": "<!-- for: -->\nA\n<!-- for end -->",
    "two spaces": "<!-- for: main  subagent -->\nA\n<!-- for end -->",
    "no colon": "<!-- for main -->\nA\n<!-- for end -->",
    "one term twice": block("main main"),
    "a term and its negation": block("main !main"),
    "negated twice": block("!!main"),
    "unknown term": block("everyone"),
    "a profile name": block("development"),
    "a switch name": block("task_todos"),
    "an unknown tool": block("tool:Read"),
    "web search depends on the model access": block("tool:WebSearch"),
    "an operation without a dot": block("op:commit"),
    "an operation in capitals": block("op:GitHub.commit"),
}


@pytest.mark.parametrize("text", MALFORMED.values(), ids=MALFORMED.keys())
def test_malformed_marks_make_no_rules(text: str) -> None:
    with pytest.raises(harness.HarnessError):
        harness.addressed(text, harness.Audience())
    with pytest.raises(harness.HarnessError):
        harness.addressed(text, harness.Audience.of(1, COMMIT))


def test_a_hidden_block_is_checked_as_well() -> None:
    """A malformed mark inside a block nobody of this kind reads still refuses the rules: no session finds it later."""
    with pytest.raises(harness.HarnessError):
        harness.addressed(block("subagent", block("main")), harness.Audience.of(0, None))


# ------------------------------------------------------------------------------------------- the files beside the rules


def files(root: Path, rules: str = "# Rules\n", **entries: str) -> Path:
    """A rules file with its reference: `operation__<type>` (its dots as `_`) and `topic__<name>` name the entries."""
    for directory in (harness.TOPICS_DIR, harness.OPERATIONS_DIR):
        (root / directory).mkdir(parents=True, exist_ok=True)
    for key, text in entries.items():
        kind, name = key.split("__", 1)
        directory = harness.OPERATIONS_DIR if kind == "operation" else harness.TOPICS_DIR
        (root / directory / f"{name.replace('_', '.')}.md").write_text(text, encoding="utf-8")
    path = root / "RULES.md"
    path.write_text(rules, encoding="utf-8")
    return path


ENTRY = "<!-- when: to commit -->\n- `github.commit` - commit.\n"


def test_the_reference_is_read_with_the_rules(tmp_path: Path) -> None:
    path = files(tmp_path, operation__github_commit=ENTRY, topic__reviews="<!-- when: to review -->\nReview.\n")
    (tmp_path / harness.OPERATIONS_DIR / "notes.txt").write_text("no entry", encoding="utf-8")
    rules = harness.load_rules(str(path))
    assert rules.text == "# Rules\n"
    assert rules.operations == {
        "github.commit": harness.Entry("github.commit", "to commit", "- `github.commit` - commit.\n")
    }
    assert rules.topics == {"reviews": harness.Entry("reviews", "to review", "Review.\n")}


def test_the_version_changes_with_every_file(tmp_path: Path) -> None:
    """`harness_version` names what a session can read: the rules, every entry, its place and its name."""
    bare = harness.load_rules(str(files(tmp_path / "a")))
    assert bare.version == hashlib.sha256(b"# Rules\n").hexdigest()
    found = {
        bare.version,
        harness.load_rules(str(files(tmp_path / "b", "# Rule\n"))).version,
        harness.load_rules(str(files(tmp_path / "c", operation__github_commit=ENTRY))).version,
        harness.load_rules(str(files(tmp_path / "d", operation__github_commit=ENTRY + "\n"))).version,
        harness.load_rules(str(files(tmp_path / "e", operation__github_push=ENTRY))).version,
        harness.load_rules(str(files(tmp_path / "f", topic__github_commit=ENTRY))).version,
    }
    assert len(found) == 6
    again = harness.load_rules(str(files(tmp_path / "g", operation__github_commit=ENTRY)))
    assert again.version in found


@pytest.mark.parametrize(
    "entries",
    [
        {"operation__github_commit": "- `github.commit` - no line that says when.\n"},
        {"operation__github_commit": "<!-- when: -->\nText.\n"},
        {"operation__github_commit": "<!-- when: to commit -->\n"},
        {"operation__github_commit": "<!-- when: to commit -->\n\n  \n"},
        {"operation__github_commit": ""},
        {"topic__Reviews": "<!-- when: to review -->\nText.\n"},
        {"topic__reviews": "<!-- when: to review -->\n<!-- for: everyone -->\nText.\n<!-- for end -->\n"},
        {"topic__reviews": "<!-- when: to review -->\n<!-- switch: task_todos -->\nText.\n"},
    ],
)
def test_a_malformed_reference_file_makes_no_rules(tmp_path: Path, entries: dict[str, str]) -> None:
    with pytest.raises(harness.HarnessError):
        harness.load_rules(str(files(tmp_path, **entries)))


@pytest.mark.parametrize("missing", [harness.TOPICS_DIR, harness.OPERATIONS_DIR])
def test_an_image_without_a_reference_directory_starts_no_session(tmp_path: Path, missing: str) -> None:
    path = files(tmp_path)
    (tmp_path / missing).rmdir()
    with pytest.raises(harness.HarnessError):
        harness.load_rules(str(path))


def test_a_term_of_an_operation_without_an_entry_makes_no_rules(tmp_path: Path) -> None:
    """`op:` names a type of the platform: a misspelt one would hide its block from every session with a profile."""
    rules = "# Rules\n" + block("!op:github.comit") + "\n"
    with pytest.raises(harness.HarnessError):
        harness.load_rules(str(files(tmp_path / "a", rules, operation__github_commit=ENTRY)))
    right = rules.replace("comit", "commit")
    assert harness.load_rules(str(files(tmp_path / "b", right, operation__github_commit=ENTRY))).text == right
