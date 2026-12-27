"""The reference of the session rules (ADR-2944; docs/platform/spec/05-runner.md section 8): the files beside
`images/harness/RULES.md`, what a session of every role and every built-in rights profile reads of them, and the size of
the text the platform puts into a session of each role, which only goes down.

A role is what the guest derives from the start request (`harness.Audience`); the built-in profiles are the hub's as it
sends them to a device. The switches of the shipped feature file are not read (`tests/platform/feature_switches.py`):
everything here holds in every combination of the switches the rules name, whatever an environment has on."""

from __future__ import annotations

import functools
import itertools
import json
import re
from collections.abc import Iterator
from typing import Any

import pytest

from agent_guest import codex_runtime, harness, profiles, reference
from agent_guest.mcp import load_tools
from agent_guest.sandbox import settings
from agent_guest.schema import SchemaSet
from agent_hub.profiles import model
from tests.platform import harness_text

ROOT = harness_text.ROOT
IMAGE = ROOT / "images" / "harness"
SID = "01a1ee56-5e00-7003-8f1b-340691d99f03"
TASK = "01a1ee56-5e00-7005-8f1b-340691d99f05"
PARENT = "01a1ee56-5e00-7006-8f1b-340691d99f06"
CONTEXT = harness.context_markdown(
    org=("01a1ee56-5e00-7001-8f1b-340691d99f01", "Example"),
    workgroup=("01a1ee56-5e00-7002-8f1b-340691d99f02", "Default", True),
    task=(TASK, "Fix the typo in the README of the example repository"),
    owner="Ada",
    rights="write",
    limits=(5, 0, 0, 0),
    github="example-user",
)
"""The context the runner sends without a working mode: the size of a task's own facts is not the rules' matter."""


def rights(name: str) -> dict[str, Any]:
    """A built-in profile as the hub sends it to a device (`contracts/common.json#/$defs/device_agent_profile`)."""
    profile = model.BUILTIN[name]
    return {**profile.as_json(), **model.applied(profile).as_json()}


PROFILES: dict[str, dict[str, Any] | None] = {"none": None, **{name: rights(name) for name in sorted(model.BUILTIN)}}
SESSIONS = [(depth, name) for depth in (0, 1) for name in PROFILES]
COMBINATIONS = [
    frozenset(on)
    for count in range(len(harness.RULE_SWITCHES) + 1)
    for on in itertools.combinations(sorted(harness.RULE_SWITCHES), count)
]


@pytest.fixture(scope="module")
def rules() -> harness.Rules:
    return harness.load_rules(str(harness_text.RULES))


@pytest.fixture(scope="module")
def schemas() -> SchemaSet:
    return SchemaSet(ROOT / "contracts")


def facts(depth: int, profile: dict[str, Any] | None) -> harness.SessionFacts:
    audience = harness.Audience.of(depth, profile)
    return harness.SessionFacts(
        session_id=SID,
        task_id=TASK,
        parent_session_id=PARENT if depth else None,
        depth=depth,
        model_id="example-model",
        memory_max=4294967296,
        cpu_quota=200,
        tasks_max=256,
        runtime_max_sec=28800,
        profile_name=audience.profile_name,
        brief=audience.brief,
        operations=audience.operations,
        withheld=audience.withheld,
    )


def role_of(depth: int, profile: dict[str, Any] | None) -> str:
    """The one role of `SIZES` a session has: its brief when it has one, else main session or subagent."""
    roles = harness.Audience.of(depth, profile).roles
    [role] = sorted(roles - {"main"}) or ["main"]
    return role


# --------------------------------------------------------------------------------------------------------- the files


def test_every_operation_type_has_exactly_one_file() -> None:
    found = sorted(path.name for path in (IMAGE / harness.OPERATIONS_DIR).iterdir())
    assert found == sorted(f"{name}.md" for name in harness_text.operation_types())


def test_every_reference_file_says_when_to_read_it(rules: harness.Rules) -> None:
    """The line an unknown name is answered with: short enough to be one of a list, and one for each entry."""
    paths = sorted((IMAGE / harness.TOPICS_DIR).iterdir())
    assert [path.name for path in paths] == sorted(f"{name}.md" for name in rules.topics)
    entries = [*rules.topics.values(), *rules.operations.values()]
    for entry in entries:
        assert 10 <= len(entry.when) <= 200, entry.name
        assert entry.when[0].islower(), entry.name
        assert not entry.when.endswith("."), entry.name
    assert len({entry.when for entry in entries}) == len(entries)


def test_every_entry_describes_its_type_and_its_example_keeps_the_contract(
    rules: harness.Rules, schemas: SchemaSet
) -> None:
    for name, entry in rules.operations.items():
        text = harness.switched(entry.text, harness.RULE_SWITCHES)
        assert re.match(rf"- `{re.escape(name)}` ", text), name
        assert len(re.findall(r'`\{"type": ', text)) == 1, name
        shown = reference.example(entry)
        assert shown is not None, name
        assert set(shown) == {"type", "params"}, name
        assert shown["type"] == name
        assert schemas.errors(f"ops/{name}.params.json", shown["params"]) == [], name


def test_the_entry_of_a_test_run_names_every_parameter_of_its_contract(rules: harness.Rules) -> None:
    """A parameter the entry leaves out is one no session uses: the model access of a run (ADR-2970) was one."""
    contract = json.loads((ROOT / "contracts" / "ops" / "test.run.params.json").read_text(encoding="utf-8"))
    text = rules.operations["test.run"].text
    assert [name for name in contract["properties"] if f"`{name}`" not in text and f'"{name}"' not in text] == []
    for part in ("`models`", "`max_tokens`", "`ANTHROPIC_BASE_URL`", "`ANTHROPIC_AUTH_TOKEN`"):
        assert part in text


def test_the_rules_list_every_type_and_the_tool_that_reads_its_entry(rules: harness.Rules) -> None:
    """The list in place of the entries names each type of the contract once, those of the to-do list with their
    switch."""
    text = harness.switched(rules.text, harness.RULE_SWITCHES)
    start = text.index("\nOperation types:\n")
    part = text[start : text.index(harness_text.AFTER_THE_LIST)]
    listed = re.findall(r"`([a-z_]+(?:\.[a-z_]+)+)`", part)
    assert sorted(listed) == sorted(harness_text.operation_types())
    assert "`mcp__platform__get_reference`" in part
    off = harness.switched(rules.text)
    assert "`task.todo_list`" not in off[off.index("\nOperation types:\n") : off.index(harness_text.AFTER_THE_LIST)]


# -------------------------------------------------------------------------------------------------- roles and profiles

SECTIONS = {
    "analysis": "\n## Process analysis\n",
    "hosted": "\n## Hosted orchestrator\n",
    "orchestrator": "\n## Orchestrator session\n",
}
"""The sections of the rules that hold for one role only."""


def test_the_roles_of_the_built_in_profiles() -> None:
    main = {name: role_of(0, profile) for name, profile in PROFILES.items()}
    briefed = {"analysis": "analysis", "orchestrator": "hosted", "task_orchestrator": "orchestrator"}
    assert main == {name: briefed.get(name, "main") for name in PROFILES}
    assert {role_of(1, profile) for profile in PROFILES.values()} == {"subagent"}


@pytest.mark.parametrize(("depth", "name"), SESSIONS)
def test_a_session_reads_the_section_of_its_role_and_no_other(rules: harness.Rules, depth: int, name: str) -> None:
    profile = PROFILES[name]
    audience = harness.Audience.of(depth, profile)
    role = role_of(depth, profile)
    for switches in (frozenset(), harness.RULE_SWITCHES):
        text = harness.selected(rules.text, audience, switches)
        assert "<!-- for" not in text
        assert "<!-- switch" not in text
        assert {named for named, heading in SECTIONS.items() if heading in text} == {role} & set(SECTIONS)
        rendered = harness.render(rules, facts(depth, profile), CONTEXT, switches=switches)
        assert rendered.startswith(text.rstrip("\n") + "\n\n# Context of this session\n")


def test_only_the_three_sections_are_marked(rules: harness.Rules) -> None:
    """Nothing but the sections of one role each is hidden from anybody: the rest reads the same for every session."""
    whole = harness_text.unmarked(rules.text)
    for heading in SECTIONS.values():
        start = whole.index(heading)
        whole = whole[:start] + whole[whole.index("\n## ", start + 1) :]
    for depth in (0, 1):
        assert harness.addressed(rules.text, harness.Audience.of(depth, None)) == whole


@pytest.mark.parametrize(("depth", "name"), SESSIONS)
def test_every_session_reads_every_entry_of_the_reference(rules: harness.Rules, depth: int, name: str) -> None:
    """The entries of this step are filtered by the switches alone: which types a session may request says the answer
    itself (`allowed`), and with every switch on no entry is empty for anyone."""
    audience = harness.Audience.of(depth, PROFILES[name])
    for entry in (*rules.topics.values(), *rules.operations.values()):
        assert harness.selected(entry.text, audience, harness.RULE_SWITCHES).strip(), entry.name
        if not entry.name.startswith("task.todo_"):
            assert harness.selected(entry.text, audience).strip(), entry.name


@pytest.mark.parametrize("name", PROFILES)
def test_every_agent_kind_is_offered_the_reference(name: str) -> None:
    """The first program gets the tools of the managed settings without the disallowed ones, the second the same list
    in its configuration, the third what `tools/list` of the MCP server answers - whatever the rights profile."""
    tool = "mcp__platform__get_reference"
    assert tool in settings.build_settings()["permissions"]["allow"]
    assert tool not in profiles.disallowed_tools(PROFILES[name])
    assert "get_reference" in codex_runtime.enabled_tools(PROFILES[name])
    assert "get_reference" in load_tools()


# ------------------------------------------------------------------------------------------------ what a text points to

VM_RULES = (
    "Never print, copy or transform the value: the masking hides it in the output, not in a file you write.",
    "Reach production hosts only through the bastion and its rules.",
)
"""Rules of the tools `workvm_exec` and `test.run`, not of an operation type."""
BANS = (
    "Never sign in to the DFX API yourself and never ask for its signature.",
    "Never sign in to the log store yourself, never run `logcli` in a work VM and never ask for a password.",
    "Never read a mailbox in a work VM and never ask for a mailbox password.",
    "Never deploy with wrangler or a token of your own.",
    "Never ask for the secret of a vault item and never put it into a prompt, a file or a work VM yourself.",
    "Never read GitHub without the platform from a work VM or a browser instead: its limit per address soon makes you"
    " wait.",
    "Never write or edit a local CI report yourself: it is only ever the unchanged output of `agent a38 run`.",
)
"""Bans on what a session can do without requesting the type they belong to, so before it read the entry."""


def cores(rules: harness.Rules) -> set[str]:
    """The rules as the sessions of `SESSIONS` read them, each text once, its switch blocks still marked."""
    return {harness.addressed(rules.text, harness.Audience.of(depth, PROFILES[name])) for depth, name in SESSIONS}


def test_the_core_holds_the_safety_rules_of_the_tools(rules: harness.Rules) -> None:
    """A session reads the entry of a type before it requests that type; a tool, a browser or a question it may use at
    once, so the rules that keep a secret or production safe there stand in the instructions of every session."""
    for core in cores(rules):
        for switches in COMBINATIONS:
            text = harness.switched(core, switches)
            vm = text[text.index("\n## Your work VM\n") : text.index("\n## A dedicated Mac\n")]
            for rule in VM_RULES:
                assert rule in vm
            start = text.index("\n## Every other action is an operation\n")
            requests = " ".join(text[start : text.index("\nOperation types:\n")].split())
            for ban in BANS:
                assert f"- {ban}" in requests


POINTERS = {
    # the last words of a pointer: the text that has to stand on that side of it, in the same text
    'see "Your work VM" below': "\n## Your work VM\n",
    'see "The platform browser" below': "\n## The platform browser\n",
    "through the platform tools below": "`mcp__platform__workvm_exec`",
    "use the platform browser (below": "\n## The platform browser\n",
    "`github.commit` and the others below": "\nOperation types:\n",
    "(`vault`, below": "take `vault`, for example",
    "(`ssh_keys`, below": "takes `ssh_keys`, for example",
    "the repair of a duplicate below": "\n- Repair of a duplicate:",
    "a repair of a duplicate moves (above": "\n- Repair of a duplicate:",
    "the points below": "\n- Create a new migration with",
    "the points above": "\n- A new migration is `NNNN_<name>.sql`",
    "; the rules above": "\n- Never edit, rename or remove a migration",
    "is on the base branch, as above": "\n- Never edit, rename or remove a migration",
    "the repair of a duplicate ID, as above": "\n- Repair of a duplicate:",
    "that something is one of the three above": "\nOnly three things wake a main session",
    "switched on `coordinator` as said below": "the hub itself switches `coordinator` on",
    'section "Working mode: <name>" below': "\n## Working mode: ",
    "without a merge blocker alone, as above": "it merges on a clean Review 1 record",
    "those that stay with a person below": "the auto-merge code) stay with a person.",
    "then the sections above": "\n## Your work VM\n",
    "sentence on `draft` false below": "\n  `draft` false is refused",
}
NO_POINTERS = (
    "directory below",
    "clone below",
    "any file below",
    "file name below",
    "one above",
    "what it waits for, above",
)
"""The words before a "below" or "above" that names a path, a number or "above all"."""


@functools.cache
def pointed(text: str) -> tuple[frozenset[str], frozenset[str], tuple[str, ...]]:
    """What a text points to: the sections and the entries it names, and each "below" or "above" whose target does not
    stand on that side of it (or that `POINTERS` does not know)."""
    named = (" ".join(found.split()) for found in re.findall(r'section\s+"([^"]+)"', text))
    sections = frozenset(name for name in named if "<" not in name)
    entries = frozenset(re.findall(r"entry\s+of\s+`([a-z_]+\.[a-z_.]+)`", text))
    lost = []
    for word in ("below", "above"):
        for hit in re.finditer(rf"{word}\b", text):
            before = " ".join(text[max(hit.start() - 120, 0) : hit.end()].split())
            if before.lower().endswith(NO_POINTERS):
                continue
            target = next((target for phrase, target in POINTERS.items() if before.endswith(phrase)), None)
            side = text[hit.end() :] if word == "below" else text[: hit.start()]
            if target is None or target not in side:
                lost.append(before)
    return sections, entries, tuple(lost)


def test_no_text_points_to_what_its_reader_does_not_have(rules: harness.Rules) -> None:
    """The core and every entry, in every combination of the switches: a section stands in the core, an entry can be
    read, and what a text calls "below" or "above" stands there in the same text."""
    marked = sorted(cores(rules))
    entries = (*rules.topics.values(), *rules.operations.values())
    used: set[str] = set()
    for switches in COMBINATIONS:
        texts = [harness.switched(core, switches) for core in marked]
        held = [frozenset(re.findall(r"\n## ([^\n]+)", text)) for text in texts]
        read = {entry.name: harness.switched(entry.text, switches) for entry in entries}
        readable = {name for name, text in read.items() if text.strip()}
        everywhere = frozenset.intersection(*held)
        named = [(f"core {place}", text, held[place]) for place, text in enumerate(texts)]
        for name, text, has in [*named, *((name, text, everywhere) for name, text in read.items())]:
            sections, types, lost = pointed(text)
            where = f"{name} with {sorted(switches)}"
            assert sections <= has, where
            assert types <= readable, where
            assert lost == (), where
            used |= types
    assert {"test.run", "github.comment", "github.list_identities", "host.exec", "review.verdict"} <= used


# ---------------------------------------------------------------------------------------------------------- the ratchet

SIZES = {
    # role: (lines, bytes)
    "main": (1270, 98111),
    "subagent": (1270, 98156),
    "analysis": (1303, 99779),
    "hosted": (1407, 111457),
    "orchestrator": (1310, 101423),
}
"""The most the platform may put into a session of each role: rules, context, tool list and brief, without the task
owner's personal rules and the organization's skills, in the worst combination of switches. The end state is a core of
at most 200 lines and 24 000 bytes of rules per role (ADR-2944)."""
SLACK = 1500
"""How far below its number a role may lie before the number has to follow (bytes): a small edit needs none."""
ADVICE = (
    "New text of the session rules belongs into a topic (images/harness/topics/<topic>.md) or the entry of an operation"
    " type (images/harness/operations/<type>.md), which a session reads when it needs it; the rules themselves only"
    " point to it. These numbers only go down."
)


def variants(text: str) -> Iterator[str]:
    """`text` in every combination of the switches."""
    for switches in COMBINATIONS:
        yield harness.switched(text, switches)


@functools.cache
def largest(text: str) -> tuple[int, int]:
    """The lines and the bytes of `text` in the combination of switches with the most of each."""
    sizes = [(found.count("\n"), len(found.encode())) for found in variants(text)]
    return max(lines for lines, _ in sizes), max(size for _, size in sizes)


def measured(rules: harness.Rules) -> dict[str, tuple[int, int]]:
    found: dict[str, tuple[int, int]] = {}
    for depth, name in SESSIONS:
        profile = PROFILES[name]
        text = harness.addressed(rules.text, harness.Audience.of(depth, profile))
        around = harness.render(harness.Rules("R\n", ""), facts(depth, profile), CONTEXT)
        lines, size = largest(text)
        total = (lines + around.count("\n") - 1, size + len(around.encode()) - 2)
        role = role_of(depth, profile)
        old = found.get(role, (0, 0))
        found[role] = (max(old[0], total[0]), max(old[1], total[1]))
    return found


def test_the_text_of_every_role_only_shrinks(rules: harness.Rules) -> None:
    found = measured(rules)
    assert set(found) == set(SIZES)
    for role, (lines, size) in found.items():
        assert lines <= SIZES[role][0], f"{role}: {lines} lines, at most {SIZES[role][0]}. {ADVICE}"
        assert size <= SIZES[role][1], f"{role}: {size} bytes, at most {SIZES[role][1]}. {ADVICE}"


def test_the_numbers_follow_a_text_that_shrank(rules: harness.Rules) -> None:
    for role, (lines, size) in measured(rules).items():
        assert SIZES[role][1] - size <= SLACK, f"{role}: lower its numbers to ({lines}, {size}): they only go down."


def test_the_measured_text_is_the_rendered_one(rules: harness.Rules) -> None:
    """`measured` adds the parts up; for two combinations the whole file is rendered."""
    for depth, name in SESSIONS:
        profile = PROFILES[name]
        for switches in (frozenset(), harness.RULE_SWITCHES):
            whole = harness.render(rules, facts(depth, profile), CONTEXT, switches=switches)
            limit = SIZES[role_of(depth, profile)]
            assert whole.count("\n") <= limit[0]
            assert len(whole.encode()) <= limit[1]
