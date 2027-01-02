"""ADR-3383: one registry names the subscription kinds, and `scripts/subscription_kinds.py` finds every place that
treats one of them apart from the others.

`make platform-lint` runs the script on the repository; this suite tests the script on trees of its own: each shape it
finds and each it leaves alone, the allow-list, which a repair never breaks, and that a made-up third provider in the
registry is covered by the scan, by the readers of the hub and the runner and by the parametrised suites without any
further change. The tree is a repository of two files where nothing else is needed.
"""

from __future__ import annotations

import gc
import importlib.util
import json
import re
import runpy
import shutil
import subprocess
import sys
import textwrap
import time
from collections import Counter
from collections.abc import Callable, Mapping
from importlib import resources
from itertools import product
from pathlib import Path
from random import Random
from types import ModuleType
from typing import Any

import pytest

import agent_hub.subscription_kinds
import agent_runner.subscription_kinds
from tests.platform import kind_cases, kind_generated

SCRIPT = kind_cases.ROOT / "scripts/subscription_kinds.py"


def load_tool() -> ModuleType:
    spec = importlib.util.spec_from_file_location("subscription_kinds_tool", SCRIPT)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


TOOL = load_tool()
FIRST = {
    "kind": "claude_subscription",
    "family": "claude",
    "program": "claude-code",
    "agent": "claude",
    "api_key_kind": "anthropic_api_key",
    "name": "Claude",
    "company": "Anthropic",
}
SECOND = {
    "kind": "openai_subscription",
    "family": "openai",
    "program": "codex-app-server",
    "agent": "codex",
    "api_key_kind": "openai_api_key",
    "name": "ChatGPT",
    "company": "OpenAI",
}
THIRD = {
    "kind": "made_up_subscription",
    "family": "madeup",
    "program": "made-up-server",
    "agent": "made-up",
    "api_key_kind": "made_up_api_key",
    "name": "Made up",
    "company": "Maker",
}
BOTH = '("claude_subscription", "openai_subscription")'


def write(root: Path, files: Mapping[str, str]) -> None:
    for name, text in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")


def tree(root: Path, files: Mapping[str, str], *entries: Mapping[str, str]) -> Path:
    """A repository with the registry of `entries` (default: two kinds), its shipped copies and `files`."""
    registry = json.dumps({"description": "d", "kinds": list(entries or (FIRST, SECOND))})
    write(root, {TOOL.REGISTRY: registry})
    for package in TOOL.PACKAGES:
        write(
            root, {f"{package}/subscription_kinds.json": registry, f"{package}/subscription_kinds.py": '"""Reads."""\n'}
        )
    write(root, files)
    return root


def found(root: Path) -> list[str]:
    """What the scan finds, as `source: where | shape | what`."""
    places = TOOL.scan(TOOL.load_registry(root), TOOL.sources(root))
    assert {place.shape for place in places} <= set(TOOL.SHAPES)
    return [f"{place.source}: {place.where} | {place.shape} | {place.what}" for place in places]


def python(root: Path, code: str, **others: str) -> list[str]:
    """The places found in the module `agent_hub.rule` of `code`, beside the modules `others` of the package."""
    files = {f"src/agent_hub/{name}.py": text for name, text in others.items()}
    tree(root, {**files, "src/agent_hub/rule.py": code})
    start = "src/agent_hub/rule.py: "
    return [place.removeprefix(start) for place in found(root) if place.startswith(start)]


def script(root: Path, code: str, **others: str) -> list[str]:
    """The places found in the module `web/src/rule.ts` of `code`, beside the modules `others`."""
    files = {f"web/src/{name}.ts": text for name, text in others.items()}
    tree(root, {**files, "web/src/rule.ts": code})
    start = "web/src/rule.ts: "
    return [place.removeprefix(start) for place in found(root) if place.startswith(start)]


def test_make_platform_lint_runs_the_check() -> None:
    makefile = (kind_cases.ROOT / "Makefile").read_text(encoding="utf-8")
    recipe = makefile.split("\nplatform-lint:\n", 1)[1].split("\n\n", 1)[0]
    assert "\t$(PYTHON) scripts/subscription_kinds.py" in recipe.splitlines()


# --- the registry -----------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("module", [agent_hub.subscription_kinds, agent_runner.subscription_kinds])
def test_the_readers_serve_every_entry_and_name_none(module: ModuleType) -> None:
    package = module.__name__.partition(".")[0]
    entries = json.loads((resources.files(package) / module.REGISTRY_FILE).read_text(encoding="utf-8"))["kinds"]
    assert [vars(entry) for entry in module.SUBSCRIPTIONS] == entries
    assert frozenset(entry["kind"] for entry in entries) == module.SUBSCRIPTION_KINDS
    assert frozenset(entry["api_key_kind"] for entry in entries) == module.API_KEY_KINDS
    for index, name in (
        (module.BY_KIND, "kind"),
        (module.BY_FAMILY, "family"),
        (module.BY_PROGRAM, "program"),
        (module.BY_AGENT, "agent"),
    ):
        assert [vars(index[entry[name]]) for entry in entries] == entries
    # no export stands for one kind: every text it holds belongs to a set or an index of all of them
    texts = {value for entry in entries for value in entry.values()}
    assert [name for name, value in vars(module).items() if isinstance(value, str) and value in texts] == []


def test_the_registry_and_its_copies_are_checked(tmp_path: Path) -> None:
    assert TOOL.registry_problems(tree(tmp_path, {})) == []
    odd = {**THIRD, "kind": "made-up"}
    short = {"kind": "short_subscription"}
    empty = {**THIRD, "kind": "empty_subscription", "name": ""}
    twin = {**SECOND, "kind": "twin_subscription", "name": "Twin"}
    tree(tmp_path, {}, FIRST, SECOND, odd, short, empty, twin)
    fields = "kind, family, program, agent, api_key_kind, name, company"
    problems = TOOL.registry_problems(tmp_path)
    assert problems[:3] == [
        f"{TOOL.REGISTRY}: made-up is no name of the form <provider>_subscription",
        f"{TOOL.REGISTRY}: entry 3 does not hold exactly the texts {fields}",
        f"{TOOL.REGISTRY}: entry 4 does not hold exactly the texts {fields}",
    ]
    assert f"{TOOL.REGISTRY}: two entries with the family openai" in problems
    tree(tmp_path, {"src/agent_runner/subscription_kinds.json": "{}", "src/agent_hub/subscription_kinds.py": "x = 1\n"})
    assert TOOL.registry_problems(tmp_path) == [
        f"src/agent_runner/subscription_kinds.json is no byte copy of {TOOL.REGISTRY}",
        "the readers subscription_kinds.py of src/agent_hub and src/agent_runner differ",
    ]


# --- what is no place to repair ---------------------------------------------------------------------------------------


def test_history_generated_files_and_copies_of_contracts_are_no_finding(tmp_path: Path) -> None:
    schema = '{"text": "claude_subscription"}'
    tree(
        tmp_path,
        {
            "contracts/api/a.json": schema,
            "contracts/api/b.example.json": schema,
            "contracts/README.md": "claude_subscription",
            "contracts/changes/PR-1.json": schema,
            "contracts/fixtures/a.json": schema,
            "contracts/vectors/a.json": schema,
            "contracts/credentials/claude_subscription.json": schema,
            "src/agent_runner/operations/a.json": schema,
            "src/agent_hub/db/migrations/1_a.sql": "SELECT 'claude_subscription'",
            "src/agent_hub/runner_raises/PR-1.json": schema.replace("text", "reason"),
            "src/agent_hub/made.py": '"""Generated by a tool, do not edit."""\nKIND = "claude_subscription"\n',
            "src/agent_hub/notes.txt": "claude_subscription",
            "src/agent_doubles/model.py": 'KIND = "claude_subscription"\n',
            TOOL.TWIN: "export const KIND = 'claude_subscription';\n",
        },
    )
    # the contract itself is a finding, and its copy is none
    place = "contracts/api/a.json: text | kind | claude_subscription"
    assert found(tmp_path) == [place]
    # a JSON file that is no copy is scanned, also when it is as long as a contract
    write(tmp_path, {"src/agent_hub/own.json": schema.replace("text", "tent")})
    assert found(tmp_path) == [place, "src/agent_hub/own.json: tent | kind | claude_subscription"]


def test_a_rule_of_a_contract_for_some_kinds_is_found_and_a_complete_enumeration_is_not(tmp_path: Path) -> None:
    kinds = [FIRST["kind"], SECOND["kind"]]
    branches = [{"properties": {"kind": {"const": kind}}} for kind in kinds]
    schema = {
        "$id": "claude_subscription",
        "title": "Räume of a program record",
        "description": "for claude_subscription and openai_subscription",
        "oneOf": branches,
        "allOf": [{"if": branches[0]}],
        "properties": {
            "account": {"type": "string", "description": "ä: only for kind claude_subscription"},
            "every": {"enum": [*kinds, "kas", None]},
            "one": {"enum": [kinds[1], "kas"]},
            "families": {"enum": ["claude", "openai", "google"]},
            "family": {"enum": ["claude", "google"], "default": "claude"},
            "both": {"pattern": "^(claude|openai)$"},
            "form": {"pattern": "^(codex|agy)$"},
            "program_records": {"$ref": "#/$defs/claude_subscription"},
            "type": {"description": "the second program"},
        },
        "required": ["program_records"],
        "$defs": {"claude_subscription": {}, "openai_subscription": {}},
        "by_kind": {"openai_subscription": 1, "kas": 2},
        "by_family": {"claude": 1, "google": 2},
    }
    tree(tmp_path, {"contracts/api/a.json": json.dumps(schema, indent=1, ensure_ascii=False)})
    start = "contracts/api/a.json: "
    assert [place.removeprefix(start) for place in found(tmp_path)] == [
        "title | text | program record",
        "allOf.0.if.properties.kind.const | kind | claude_subscription",
        "properties.account.description | kind | claude_subscription",
        "properties.one.enum | kind | openai_subscription",
        "properties.family.enum | value | claude",
        "properties.family.default | value | claude",
        "properties.form.pattern | value | codex",
        "properties.program_records | term | program_records",
        "properties.type.description | text | second program",
        "by_kind.openai_subscription | kind | openai_subscription",
        "by_family | provider | claude",
    ]
    # each stands at its line, also when a value or a key was written before
    lines = (tmp_path / "contracts/api/a.json").read_text(encoding="utf-8").splitlines()
    places = TOOL.scan(TOOL.load_registry(tmp_path), TOOL.sources(tmp_path))
    assert '"openai_subscription"' in lines[places[3].line - 1]
    assert places[3].line > places[2].line > places[1].line
    assert lines[places[7].line - 1].strip() == '"program_records": {'
    # a third kind makes the enumerations of two incomplete
    tree(tmp_path, {}, FIRST, SECOND, THIRD)
    assert {
        f"{start}{place}"
        for place in (
            "description | kind | claude_subscription",
            "oneOf.*.properties.kind.const | kind | openai_subscription",
            "properties.every.enum | kind | claude_subscription",
            "properties.families.enum | value | openai",
            "properties.both.pattern | value | claude,openai",
            "$defs.claude_subscription | kind | claude_subscription",
        )
    } <= set(found(tmp_path))
    # a contract that is a plain list or text
    tree(tmp_path, {"contracts/api/a.json": '["claude_subscription"]', "contracts/api/b.json": '"codex"'})
    assert found(tmp_path) == [f"{start}* | kind | claude_subscription"]


def test_only_the_branches_of_one_choice_share_an_enumeration_out(tmp_path: Path) -> None:
    kinds = [FIRST["kind"], SECOND["kind"]]
    rules = [{"properties": {"kind": {"const": kind}}} for kind in kinds]
    schema = {
        "one": {"oneOf": rules},
        "any": {"anyOf": rules},
        "all": {"allOf": rules},
        "deep": {"allOf": [{"oneOf": rules}, {"if": rules[1]}]},
        "tuple": {"prefixItems": [{"const": kind} for kind in kinds]},
        "names": kinds,
    }
    tree(tmp_path, {"contracts/api/a.json": json.dumps(schema)})
    start = "contracts/api/a.json: "
    assert [place.removeprefix(start) for place in found(tmp_path)] == [
        "all.allOf.0.properties.kind.const | kind | claude_subscription",
        "all.allOf.1.properties.kind.const | kind | openai_subscription",
        "deep.allOf.1.if.properties.kind.const | kind | openai_subscription",
        "tuple.prefixItems.0.const | kind | claude_subscription",
        "tuple.prefixItems.1.const | kind | openai_subscription",
    ]


def test_the_rules_of_one_schema_hold_together_and_alternatives_are_joined(tmp_path: Path) -> None:
    first, second = FIRST["kind"], SECOND["kind"]
    both = {"enum": [first, second]}
    fields: dict[str, object] = {first: {}, second: {}}
    schema = {
        "beside": {**both, "const": first},
        "choice": {**both, "oneOf": [{"const": first}, {"const": "kas"}]},
        "shared": {"oneOf": [{**both, "const": first}, {"const": second}]},
        "narrow": {"anyOf": [{"enum": ["claude", "openai"], "const": "claude"}, {"type": "null"}]},
        "tuple": {"const": [first, second]},
        "number": {**both, "const": 1},
        "undeclared": {"required": [first, "id"]},
        "provider": {"required": ["claude"]},
        "declared": {"properties": {first: {}, "program_records": {}}, "required": [first, "program_records"]},
        "declared_provider": {"properties": {"claude": {}, "kas": {}}, "required": ["claude"]},
        "above": {"properties": {first: {}}, "anyOf": [{"required": [first]}, {"required": ["id"]}]},
        "sibling": {"allOf": [{"properties": {first: {}}}, {"if": {"required": [first]}}]},
        "one_of_both": {"properties": fields, "required": [first]},
        "all_of_both": {"properties": fields, "required": [first, second]},
        "either": {"properties": fields, "anyOf": [{"required": [first]}, {"required": [second]}]},
        "deeper": {"properties": {first: {"required": [first]}}},
        "exactly": {"pattern": f"^{first}$"},
        "word": {"pattern": rf"\b{first}\b"},
        "patterns": {"pattern": f"^{first}$|^{second}$"},
        "keys": {"patternProperties": {f"^{first}$": {}}},
        "every_key": {"patternProperties": {f"^{first}$": {}, f"^{second}$": {}}},
    }
    tree(tmp_path, {"contracts/api/a.json": json.dumps(schema)})
    start, kind = "contracts/api/a.json: ", f"kind | {first}"
    assert [place.removeprefix(start) for place in found(tmp_path)] == [
        f"beside.const | {kind}",
        f"choice.oneOf.*.const | {kind}",
        "narrow.anyOf.*.const | value | claude",
        f"undeclared.required.* | {kind}",
        "provider.required.* | value | claude",
        f"declared.properties.{first} | {kind}",
        "declared.properties.program_records | term | program_records",
        "declared_provider.properties | provider | claude",
        f"above.properties.{first} | {kind}",
        f"sibling.allOf.0.properties.{first} | {kind}",
        f"one_of_both.required.* | {kind}",
        f"deeper.properties.{first} | {kind}",
        f"deeper.properties.{first}.required.* | {kind}",
        f"exactly.pattern | {kind}",
        f"word.pattern | {kind}",
        f"keys.patternProperties.^{first}$ | {kind}",
    ]


# --- Python -----------------------------------------------------------------------------------------------------------


def test_a_kind_in_a_python_text_is_found_but_not_in_a_comment_or_docstring(tmp_path: Path) -> None:
    code = '''"""claude_subscription"""
QUERY = "SELECT 1 FROM hub.credential WHERE kind = 'claude_subscription'"  # openai_subscription


class Store:
    """openai_subscription"""

    def read(self, kind: str) -> bool:
        "claude_subscription"
        return kind == "openai_subscription"


NOT_ONE = "my_claude_subscription_id"
'''
    assert python(tmp_path, code) == [
        "QUERY | kind | claude_subscription",
        "Store.read | kind | openai_subscription",
    ]


def test_a_kind_put_together_and_the_words_for_one_are_found(tmp_path: Path) -> None:
    code = """
def kind_of(family: str) -> str:
    return f"{family}_subscription"


def other(name: str) -> str:
    return f"{name}_subscriptions" + f"{1}"[0]


REFUSED = {"reason": "first_program_only", "text": "The Second agent program has no login."}
"""
    assert python(tmp_path, code) == [
        "kind_of | built | _subscription",
        "REFUSED | term | first_program",
        "REFUSED | text | second agent program",
    ]


def test_a_kind_joined_from_its_parts_is_found_in_every_form(tmp_path: Path) -> None:
    code = """
ENDING, LONGER = "_subscription", "_subscriptions"
JOINED = "claude" + "_subscription"
CYCLE = CYCLE + "_x"


def built(family: str, row: dict[str, str]) -> object:
    yield family + "_subscription"
    yield family + ENDING
    yield row["family"] + "_sub" + "scription" + " AND x"
    yield "kind = " + f"{family}" + "_subscription"
    yield f"{family}{ENDING}"
    yield "%s_subscription" % family, "{}_subscription".format(family), "%(a)s_subscription", "{a}_subscription"


def plain(family: str, count: int) -> object:
    yield family + "_subscriptions", family + LONGER, family + "_subscription_id", f"{family}_subscriptions"
    yield "%s_subscriptions" % family, "{}_subscriptions", "_subscription" + family, count + 1, count * 2
    yield family + CYCLE, [family] + ["x"]


def use(kind: str) -> bool:
    return kind == JOINED
"""
    assert python(tmp_path, code) == [
        "JOINED | built | _subscription",
        *["built | built | _subscription"] * 9,
        "use | provider | claude",
        "use | alias | JOINED",
    ]


@pytest.mark.parametrize(
    "text",
    [
        'root / f"{family}_subscription.json"',
        'KINDS | {f"{family}_subscription"}',
        '"x" + quote(family + "_subscription")',
        '"x" + [family + "_subscription"][0]',
        '"x" + (f"{family}_subscription" if family else "")',
        'f"x{quote(family + ENDING)}"',
        "f\"{family:{family + '_subscription'}}\"",
        '-(family + "_subscription")',
        '("x" + family) * len(family + "_subscription")',
    ],
)
def test_a_kind_below_another_operator_or_a_call_is_judged_by_itself(tmp_path: Path, text: str) -> None:
    """What stands inside a gap of a joined text is read by nobody else."""
    code = f'ENDING = "_subscription"\n\n\ndef use(root: object, family: str) -> object:\n    return {text}\n'
    assert python(tmp_path, code) == ["use | built | _subscription"]


@pytest.mark.parametrize("gap", ["{0.x}", "{0[x]}", "{x!r}", "{x:>3}", "{}", "%s", "%r", "%-5s", "%(x)s", "%(x).3s"])
def test_every_format_string_that_fills_a_kind_is_found(tmp_path: Path, gap: str) -> None:
    assert python(tmp_path, f'TEXT = "a {gap}_subscription"') == ["TEXT | built | _subscription"]
    assert python(tmp_path, f'TEXT = "a {gap}_subscriptions"') == []


@pytest.mark.parametrize(
    "gap", ["{0:{1}}", "{x:>{w}}", "{x!r:{w}.{p}}", "{0: >{1}}", "{0: >9}", "{:{}}", "{0:{1: >1}}"]
)
def test_a_width_that_is_a_field_itself_hides_no_kind(tmp_path: Path, gap: str) -> None:
    for text in (f'"{gap}_subscription"', f'"{gap}_subscription".format(family, len(family))'):
        assert python(tmp_path, f"TEXT = {text}") == ["TEXT | built | _subscription"]
        assert python(tmp_path, f"TEXT = {text.replace('_subscription', '_subscriptions')}") == []


def test_an_imported_ending_and_a_text_that_goes_on_are_found(tmp_path: Path) -> None:
    ending = 'ENDING = "_subscription"\n'
    middle = "from agent_hub.names import ENDING as LAST\n"
    code = """
from agent_hub import names
from agent_hub.middle import LAST


def use(family: str, count: int) -> str:
    yield family + LAST
    yield f"{family}{names.ENDING}"
    family += LAST
    family += "_sub" + "scription"
    family += f"{count}_subscription"
    count += 1
    count -= 1
    family += "_subscriptions"
    count -= len(family + LAST)
    path /= f"{family}_subscription.json"
    kinds |= {family + LAST}
    kinds -= family + "_subscription"
"""
    assert python(tmp_path, code, names=ending, middle=middle) == ["use | built | _subscription"] * 9


def test_a_name_bound_nearer_hides_the_constant(tmp_path: Path) -> None:
    names = 'OWN = "claude_subscription"\nFAMILY = "claude"\nALL = ("claude_subscription", "openai_subscription")\n'
    code = """
import agent_hub.names as names
from agent_hub.names import ALL, FAMILY, OWN


def real(kind: str, default: str = OWN) -> bool:
    return kind == OWN


def parameter(OWN: str, *, names: object, **FAMILY: str) -> object:
    return OWN, names.OWN, "x" == FAMILY


def assigned(rows: list[str], value: object) -> object:
    with open("x") as OWN:
        del OWN
    try:
        import os.path
    except ValueError as FAMILY:
        return FAMILY == "x"
    match value:
        case {"a": 1, **OWN}:
            return OWN
        case [*OWN]:
            return OWN
        case FAMILY:
            return FAMILY == "x"


def inner_import() -> object:
    from agent_hub.names import ALL as OWN, OWN as MINE
    return OWN, MINE


def loops(rows: list[str]) -> object:
    yield [OWN for OWN in rows], {OWN: 1 for OWN in rows}, [OWN for row in rows], [OWN for OWN in OWN]
    yield (lambda OWN: OWN), (lambda kind: OWN)


def walrus(rows: list[str]) -> object:
    return [row for row in rows if (OWN := row)], OWN


def outside() -> object:
    OWN = "x"

    def deeper() -> object:
        nonlocal OWN
        OWN = "y"
        return OWN

    def module() -> object:
        global OWN
        OWN = OWN
        return names.OWN

    return OWN, deeper, module


class Rule:
    OWN = "x"
    kept = OWN
    kinds = [kind for kind in ALL]

    def read(self) -> str:
        return OWN


class Plain:
    def read(self) -> str:
        return OWN


async def later(OWN: str) -> str:
    def outside() -> None: ...

    return OWN
"""
    assert python(tmp_path, code, names=names) == [
        "real | alias | OWN",
        "real | alias | OWN",
        "inner_import | alias | MINE",
        *["loops | alias | OWN"] * 4,  # `[OWN for OWN in OWN]` goes over the constant, so its name may be the kind
        "outside.module | alias | OWN",
        "outside.module | alias | OWN",
        "Rule.read | alias | OWN",
        "Plain.read | alias | OWN",
    ]


@pytest.mark.parametrize(
    ("code", "alias"),
    [
        # the module's own import counts, whatever a function elsewhere imports under the name
        ("from agent_hub.names import OWN\ndef other():\n    from agent_hub.names import ALL as OWN\ny = OWN\n", True),
        ("from agent_hub.names import ALL as OWN\ndef other():\n    from agent_hub.names import OWN\ny = OWN\n", False),
        # but `global` binds it in the module
        (
            "from agent_hub.names import ALL as OWN\ndef other():\n    global OWN\n"
            "    from agent_hub.names import OWN\ny = OWN\n",
            True,
        ),
        # an import of the module's function alone, and one beside another binding
        ("async def other():\n    global OWN\n    from agent_hub.names import OWN\ny = OWN\n", True),
        ("def use(x):\n    from agent_hub.names import OWN\n    OWN = x\n    y = OWN\n", True),
        ("def use(x):\n    from agent_hub.names import ALL as OWN\n    OWN = x\n    y = OWN\n", False),
    ],
)
def test_the_import_in_force_counts(tmp_path: Path, code: str, alias: bool) -> None:
    names = f'OWN = "claude_subscription"\nALL = {BOTH}\n'
    assert any("alias | OWN" in place for place in python(tmp_path, code, names=names)) is alias


def test_a_constant_that_holds_one_kind_is_followed_through_imports(tmp_path: Path) -> None:
    names = f"""
OWN, KEY = "claude_subscription", "github"
ALL = {BOTH}
BOTH = frozenset(ALL)
REST = BOTH - {{OWN}}
QUERY = f"SELECT 1 WHERE kind = '{{OWN}}'"
CYCLE = CYCLE
OTHER: str = OWN
LATER: str
"""
    code = """
import agent_hub.names
import agent_hub.names as names
from agent_hub import names as module
from agent_hub.names import ALL, BOTH, KEY, QUERY, REST
from . import names as near
from .names import CYCLE, OWN as MINE
from elsewhere import THING


def use(kind: str, connection: object) -> object:
    if kind == MINE or kind in REST or kind in ALL or kind in BOTH or kind == KEY or kind in (CYCLE, THING):
        return names.OWN, module.OTHER, near.ALL, near.KEY, unknown.OWN, kind.OWN.more
    return QUERY
"""
    assert python(tmp_path, code, names=names) == [
        "use | alias | MINE",
        "use | alias | REST",
        "use | alias | OWN",
        "use | alias | OTHER",
    ]
    # the module of the constants: each use of one that is not all
    places = [place for place in found(tmp_path) if "names.py" in place]
    assert places == [
        "src/agent_hub/names.py: OWN,KEY | kind | claude_subscription",
        "src/agent_hub/names.py: ALL | kind | claude_subscription",
        "src/agent_hub/names.py: ALL | kind | openai_subscription",
        "src/agent_hub/names.py: REST | alias | OWN",
        "src/agent_hub/names.py: QUERY | alias | OWN",
        "src/agent_hub/names.py: OTHER | alias | OWN",
    ]


def test_a_lookup_in_a_constant_table_is_followed(tmp_path: Path) -> None:
    names = """
CLAUDE, OPENAI = "claude", "openai"
TABLE = {
    CLAUDE: {"api_key": "anthropic_api_key", "subscription": "claude_subscription"},
    OPENAI: {"api_key": "openai_api_key", "subscription": "openai_subscription"},
}
PART = {"one": "claude_subscription", "none": 1}
CYCLE = CYCLE["x"]
KEYED = TABLE[KEYED + "x"]
"""
    code = """
from agent_hub import names
from agent_hub.names import CYCLE, OPENAI, PART, TABLE
from elsewhere import THING

KIND = TABLE[OPENAI]["subscription"]


def use(kind: str, family: str) -> object:
    if kind == names.TABLE[names.CLAUDE]["subscription"] or kind == KIND:
        return PART["one"], TABLE[family]["subscription"], TABLE["google"], CYCLE["x"], THING["x"], kind[0], kind.x.y[0]
    TABLE[OPENAI] = {}
    return TABLE, ACCESS, OWNED


ROW = {"a": "openai_subscription"}
ACCESS = frozenset({**ROW, "b": "claude_subscription"})
OWNED = dict(ROW)
"""
    assert python(tmp_path, code, names=names) == [
        "KIND | alias | TABLE[OPENAI]",
        "use | alias | names.TABLE[names.CLAUDE]",
        "use | alias | KIND",
        "use | alias | PART",
        "use | alias | OWNED",
        "ROW | kind | openai_subscription",
        "ACCESS | alias | ROW",
        "ACCESS | kind | claude_subscription",
        "OWNED | alias | ROW",
    ]


def test_a_wrapped_and_a_joined_table_are_followed(tmp_path: Path) -> None:
    names = """
import types
from types import MappingProxyType

ONE = {"claude": "claude_subscription"}
TWO = {"openai": "openai_subscription"}
WRAPPED = MappingProxyType({**ONE, **TWO})
FROZEN = types.MappingProxyType(dict(WRAPPED))
JOINED = ONE | TWO
LATER = JOINED | {"claude": "github"}
KEYS = frozenset(JOINED)
CYCLE = CYCLE | {**CYCLE}
"""
    code = """
from agent_hub.names import CYCLE, FROZEN, JOINED, KEYS, LATER, WRAPPED


def use() -> object:
    return WRAPPED["claude"], FROZEN["openai"], JOINED["openai"], LATER["claude"], KEYS, CYCLE["claude"], JOINED["x"]
"""
    assert python(tmp_path, code, names=names) == [
        "use | alias | WRAPPED['claude']",
        "use | alias | FROZEN['openai']",
        "use | alias | JOINED['openai']",
    ]


def test_a_condition_joined_from_the_kinds_is_no_single_kind(tmp_path: Path) -> None:
    names = """
FAMILIES = {"openai_subscription": "openai"}
FIRST = "c.kind = 'claude_subscription'"
FURTHER = f"c.kind IN ({', '.join(repr(kind) for kind in sorted(FAMILIES))})"
SERVING = f"({FIRST} OR {FURTHER})"
WHOLE = " OR ".join((FIRST, FURTHER))
ADDED = FIRST + " OR " + FURTHER
FAMILIES["other"] = "none"
"""
    code = """
from agent_hub.names import ADDED, FIRST, FURTHER, SERVING, WHOLE


def use() -> list[str]:
    return [FIRST, FURTHER, SERVING, WHOLE, ADDED]
"""
    assert python(tmp_path, code, names=names) == ["use | alias | FIRST", "use | alias | FURTHER"]


def test_a_comparison_with_one_provider_is_found(tmp_path: Path) -> None:
    code = """
FAMILY = "openai"
FAMILIES = ("claude", "openai")
TABLE = {"claude": 1, **{}}
WHOLE = {"claude": 1, "openai": 2}


def pick(family: str, program: str) -> int:
    if family == FAMILY or program in ("codex-app-server",) or family in FAMILIES or family != "google":
        return 1
    match family:
        case "claude":
            return 2
        case _:
            return 3


def name() -> str:
    return "claude"
"""
    assert python(tmp_path, code) == [
        "TABLE | provider | claude",
        "pick | provider | openai",
        "pick | provider | codex-app-server",
        "pick | provider | claude",
    ]


def test_a_provider_as_an_allowed_value_or_a_default_is_found(tmp_path: Path) -> None:
    code = """
import typing
from typing import Literal

ONE = "claude"
ARGV = ("claude", "login")


class Body:
    family: Literal["openai", "google"] | None = None
    program: typing.Literal["claude", "codex"]
    agent: str = ONE
    argv: tuple[str, ...] = ARGV


def options(parser: object, row: dict[str, str], name: str = ONE, *, last: str = "codex", none: str) -> object:
    parser.add_argument("--family", choices=["openai"], default="claude")
    parser.add_argument("--agent", choices=("claude", "codex"), default=None)
    return row.get("family", ONE), row.get(ONE), getattr(row, "family", "openai"), row.get("x", "google")


def branch(name: str | None, both: bool) -> object:
    return name or ONE, name and ONE, ONE if both else "google", [ONE] if both else name


def of_a_provider_module() -> object:
    return {"family": "openai"}, reading(family=ONE)
"""
    assert python(tmp_path, code) == [
        "Body | value | openai",
        "Body | value | claude",
        "options | value | claude",
        "options | value | codex",
        "options | value | openai",
        "options | value | claude",
        "options | value | claude",
        "options | value | openai",
        "branch | value | claude",
        "branch | value | claude",
    ]


def test_a_module_without_a_word_of_the_topic_is_not_parsed(tmp_path: Path) -> None:
    """The scan stays fast because it parses only what can hold a finding, also through a constant of another module."""
    names = 'WHICH = "claude_subscription"\n'
    middle = "from agent_hub.names import WHICH\n\nMIDDLE = WHICH\n"
    code = "from agent_hub.middle import MIDDLE\n\n\ndef use() -> str:\n    return MIDDLE\n"
    assert python(tmp_path, code, names=names, middle=middle, broken="this is no Python\n") == ["use | alias | MIDDLE"]


# --- TypeScript -------------------------------------------------------------------------------------------------------


def test_the_shapes_of_a_script_are_found(tmp_path: Path) -> None:
    names = """
export const ONE = 'claude_subscription';
export const ALL: readonly string[] = ['claude_subscription', 'openai_subscription'];
export const FAMILY = 'openai';
export const make = (name: string) => name === ONE;
export const open = { a: 1 }
"""
    code = """import { ALL, FAMILY, ONE as MINE, make } from './names';
import * as names from './names';
import type { Thing } from 'elsewhere';
import * as other from 'elsewhere';
// claude_subscription in a comment, and it's not "one"
/* openai_subscription */
const PATTERN = /['"]claude_subscription/;
export { ONE } from './names';

export function use(kind: string, family: string): boolean {
  const url = `http://x//${kind}`;
  if (kind === MINE || kind === names.ONE || ALL.includes(kind) || kind === other.ONE || kind === a.b.ONE) return true;
  if (family === FAMILY || 'claude' !== family || family === 'google') return false;
  switch (family) {
    case 'claude':
      return make(`${family}_subscription`);
  }
  return ['claude', 'x'].includes(family) || ['claude', 'openai'].includes(family);
}

export const text = { key: 'second_program_full', de: 'Das zweite Agentenprogramm', ...MINE };
"""
    keys = script(tmp_path, code, names=names)
    assert sorted(keys) == sorted(
        [
            "PATTERN | kind | claude_subscription",
            "use | built | _subscription",
            "use | alias | MINE",
            "use | alias | ONE",
            "use | provider | openai",
            "use | provider | claude",
            "use | provider | claude",
            "use | provider | claude",
            "text | term | second_program",
            "text | text | zweite agentenprogramm",
            "text | alias | MINE",
        ]
    )


def test_the_expressions_of_a_template_are_read_like_code(tmp_path: Path) -> None:
    names = "export const ONE = 'claude_subscription';\nexport const FAMILY = 'openai';\n"
    code = r"""import { FAMILY, ONE } from './names';
export const PATH = `/v1/${ONE}`;
export const path = () => PATH;
export const plain = (kind: string) => `\`\${ONE} ${kind} {ONE} $`;
export const nested = (on: boolean) => `a${on ? `b${[{ one: '}' }, ONE]}` : 'c'}d`;
export const asked = (family: string) => `${family === FAMILY ? 'x' : `${{ a: { b: family } }}`}${family ?? 'claude'}`;
export const after = (kind: string) => `${kind}` || kind === ONE;
"""
    assert sorted(script(tmp_path, code, names=names)) == sorted(
        [
            "PATH | alias | ONE",
            "path | alias | PATH",
            "nested | alias | ONE",
            "asked | provider | openai",
            "asked | value | claude",
            "after | alias | ONE",
        ]
    )
    # an empty expression
    assert script(tmp_path, "const x = 'claude'; const y = `a${}`;") == []


def problem(text: str, elements: bool = False) -> str:
    return str(TOOL.Reader(text, elements).problem)


HIDING = {
    "a template in a template with a comment sign": "const u = `${on ? `https://${host}` : ''}`;",
    "a backtick in a regular expression": "const u = text.replace(/`/g, '');",
    "a quote in a regular expression": "const u = [/['\"`]/, !/'/.test(a), a! / 2 / 1];",
    "a regular expression behind a head": "if (a) /`/.test(a);",
    "a regular expression behind a word": "function f() { return /`/; }",
    "a regular expression behind a block": "{ a; }\n/[/`]\\//.test(a);",
    "a private member named like a word": "const u = this.#with(1) / 2 + this.#in / 2 + g(a) / 2; // it's `",
    "a division by a name called `of`": "const u = of / (kind === 1 ? 2 : 3) / 2 + of / 2 + (of ? /`/ : 1); // it's `",
    "a name called `of` in the head of a loop": "for (const of of xs) f(of / 2); for (let i = of / 2; ;) g; // it's `",
    "a regular expression a loop goes over": "for (const [a] of /`/.exec(b)) f(a); for await (const c of /'/g) f(c);",
    "a loop over one with a binding called `using`": "for (const using of /'/.test(a) ? xs : ys) f(using);",
    "a loop over one with `using` alone": "for (using of /'/.exec(a)) f(using);",
    "a loop over one with a binding called `let`": "for (var let of /'/.exec(a)) f(let);",
    "a loop over one with a binding called `yield`": "for (var yield of /'/.exec(a)) f(1);",
    "a loop over one with a binding called `of`": "for (const of of /'/.exec(a)) f(of);",
    "a loop over one that disposes of `of`": "for (await using of of /'/.exec(a)) f(of);",
    "a loop over one with a member called `let`": "for (a.let of /'/.exec(b)) f(a);",
    "a loop over one with a value in parentheses": "for ((a) of /'/.exec(b)) f(a);",
    "a loop over one with a value that is not null": "for (a! of /'/.exec(b)) f(a);",
    "a loop over one with a value of a type": "for (a as Array<b> of /'/.exec(c)) f(a);",
    "a loop over a name called `of`": "for (x of of / 2 ? a : b) f(x); for (using of of / 2 ? a : b) f(1); // it's `",
    "a loop over the keys of `of`": "for (const k in of / 2 ? a : b) f(k); // it's `",
    "a division by a name of another script": "const u = π / 2 + größe / 2 + \\u0061b / 2 + \\u{f6} / 2; // it's `",
    "a division behind an object": "const u = {} / 'a/b' / 2;",
    "a division behind one without another slash": "const u = {} / 2;",
    "a division behind a type": "const u = a as Array<b> / 2 + c / 'd';",
    "a division": "const u = (a) / 2 + b[0] / 2 + c++ / 2 + d.in / 2 + 1.5 / 2; // it's `",
    "a comment in an expression": "const u = `${/* ` ' */ a}\\`$`;",
    "a comment of several lines": "/* it's\n// ` */",
    "a quote in a quote": "const u = \"it's `\" + '\\'`';",
}


@pytest.mark.parametrize("code", HIDING.values(), ids=HIDING.keys())
def test_no_sign_ends_the_reading_of_a_script(tmp_path: Path, code: str) -> None:
    """A reader that takes one sign for another reads the code behind it as a text and finds nothing there."""
    below = "\nexport const below = (kind: string) => kind === 'claude_subscription' || kind === ONE;\n"
    text = "import { ONE } from './names';\n" + code + below
    names = "export const ONE = 'claude_subscription';\n"
    assert problem(text) == ""
    assert script(tmp_path, text, names=names) == [
        "below | kind | claude_subscription",
        "below | alias | ONE",
    ]


def test_the_contents_of_an_element_are_no_code(tmp_path: Path) -> None:
    code = """import { ONE } from './names';
const same = <T,>(a: T, b: T) => a < b;
const kept = <T extends string>(a: T) => a;
type Of = <T>(value: T) => T;
const page = (
  <>
    <Card<Row, 'a' | 'b', Array<string>> title='a "b" \\' note="it's
    `" {...rest} /* ` */ look={<b />}>
      Don't `read` https://example.org // as code {/* it's */} {on && <i>{`${ONE}`}</i>} > 1
    </Card>
    <Names.Provider value={ONE}>{(a) => a}</Names.Provider>
    <a>(x)</a >
  </>
);
export const below = ONE;
"""
    tree(tmp_path, {"web/src/rule.tsx": code, "web/src/names.ts": "export const ONE = 'claude_subscription';\n"})
    assert problem(code, elements=True) == ""
    assert [place for place in found(tmp_path) if "rule" in place] == [
        "web/src/rule.tsx: page | alias | ONE",
        "web/src/rule.tsx: below | alias | ONE",
        "web/src/rule.tsx: page | alias | ONE",
    ]
    # `<string>value` of a plain script is a type and begins no element
    assert problem("const a = <string>b; const c = d < e;") == ""


@pytest.mark.parametrize(
    ("text", "why"),
    [
        ("const a = `a${b", "line 1: ${ has no end"),
        ("\nconst a = `a${b}", "line 2: ` has no end"),
        ("const a = `\\", "line 1: ` has no end"),
        ("{} / 'a", "line 1: ' has no end"),
        ("{}/a/;" * 70 + "'b", "line 1: ' has no end"),
        ("const a = 'b", "line 1: ' has no end"),
        ("a\n/* b", "line 2: /* has no end"),
        ("const a = /b", "line 1: the regular expression has no end"),
        ("const a = { b: 1", "line 1: { has no end"),
        ("a(b]", "line 1: ] closes nothing"),
        ("} const a = 1", "line 1: } closes nothing"),
        ("const a = <p>b", "line 1: > has no end"),
        ("const a = <p b", "line 1: < has no end"),
        ("const a = <p>b</i>", "line 1: <p> is closed by </i>"),
        ("const a = <p>b < c</p>", "line 1: < begins no element"),
    ],
)
def test_a_script_that_is_not_read_to_its_end_fails_the_check(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], text: str, why: str
) -> None:
    source = "web/src/rule.tsx"
    # also one that names nothing of the topic, and one the merge base has already
    develop(tmp_path, {source: text})
    failed = (1, f"{source}: {why}: this check cannot read the file to its end\n")
    assert check(tmp_path, capsys) == failed
    assert check(tmp_path, capsys, "--all") == failed
    write(tmp_path, {source: f"const kind = 'claude_subscription';\n{text}"})
    code, output = check(tmp_path, capsys)
    assert (code, output.count("cannot read the file")) == (1, 1)


@pytest.mark.parametrize("between", ["", " ", "\n  ", " /* a (b) */ ", " // it's\n"])
@pytest.mark.parametrize("behind", ["", " const page = <T>it's</T>;", " const page = <T>a</T>, more = <T>b</T>;"])
def test_a_type_parameter_before_a_parenthesis_begins_no_element(tmp_path: Path, between: str, behind: str) -> None:
    code = f"export type Identity = <T>{between}(x: T) => T;\nexport const own = 'claude_subscription';{behind}\n"
    assert problem(code, elements=True) == ""
    tree(tmp_path, {"web/src/rule.tsx": f"{code}export const use = (x: string) => x === own;\n"})
    assert found(tmp_path) == [
        "web/src/rule.tsx: own | kind | claude_subscription",
        "web/src/rule.tsx: use | alias | own",
    ]


@pytest.mark.parametrize(
    ("head", "expression"),
    [
        ("a as Array<b> of /x/.exec(c)", "/x/"),
        ("a satisfies Map<b, Array<c>> of /x/g[d](e)", "/x/g"),
        ("a[b = 1] as Rule<{ c: d; e: f }, (g: h) => i> of /x/.exec(j)", "/x/"),
        ("let i = a < b || c > of / 2 / 3; ;", None),
        ("; a < b || c > of / 2 / 3;", None),
        ("a > of / 2 / 3; ;", None),
    ],
)
def test_a_type_ends_the_value_a_loop_binds_and_a_comparison_does_not(head: str, expression: str | None) -> None:
    reader = TOOL.Reader(f"for ({head}) f(a);", False)
    assert reader.problem == ""
    assert [token.text for token in reader.tokens if token.form == "regex"] == ([expression] if expression else [])


@pytest.mark.parametrize(
    "code",
    [
        "type Id<T> = T;\nconst of = 12;\nconst result = (of as Id<number> / 2) / 3;\n" + "of / 2 / 3;\n" * 200,
        "const a = b[c as Id<number> / 2] / 3;\n" + "{ d; }\n/'/.test(e);\n" * 200,
        "const a = `${b as Id<number> / 2}` + c / 3;\n" + "{ d; }\n/2/.test(e);\n" * 200,
        "for (a.b as Id<c> of /'/.exec(d)) f(a);\n" * 200,
    ],
)
def test_the_number_of_places_with_two_readings_does_not_decide(tmp_path: Path, code: str) -> None:
    assert problem(code) == ""
    assert script(tmp_path, f"{code}export const kind = 'claude_subscription';\n") == [
        "kind | kind | claude_subscription"
    ]


def test_a_source_without_a_reading_to_its_end_is_given_up_quickly() -> None:
    """Every reading that comes to a place with the same brackets open goes on in the same way: it is tried once."""
    started = time.process_time()
    assert problem("{ a; } / b[1 / c] / 2;\n" * 200 + "'d") == "line 201: ' has no end"
    assert time.process_time() - started < 5


def test_what_a_doubtful_regular_expression_holds_is_read_as_code() -> None:
    names = "const OWN = 'claude_subscription';\n"
    for start in ("const y = {}", "const y = a as Array<b>", "yield"):
        code = f"{names}{start} / (kind === OWN ? 2 : `a`) / 2;\n"
        assert here("web/src/rule.ts", code, 2, {}) == {"alias": 1}, start


def test_every_script_of_the_web_is_read_to_its_end() -> None:
    files = TOOL.read_tree(TOOL.ROOT)
    texts = {name: data.decode() for name, data in files.items() if name.startswith("web/src/")}
    assert sum(name.endswith((".ts", ".tsx")) for name in texts) > 1000
    assert TOOL.unread(texts, {}) == []


def test_a_kind_joined_from_its_parts_is_found_in_a_script(tmp_path: Path) -> None:
    code = """const ENDING = '_subscription';
const JOINED = 'claude' + ENDING;
const PLAIN = family + 1;
const SUM = make('a') + 'b';
export const built = (family: string, row: Row) => [
  family + '_subscription',
  row.family + ENDING,
  read(family) + '_sub' + `scription` + ' x',
  `${family}` + '_subscription',
];
export const plain = (family: string) => [
  family + '_subscriptions',
  `${family}_subscriptions`,
  '_subscription' + family,
  family + row.ENDING,
  +family,
];
export const use = (kind: string) => kind === JOINED;
"""
    assert script(tmp_path, code) == [
        "JOINED | built | _subscription",
        *["built | built | _subscription"] * 4,
        "use | alias | JOINED",
        "use | provider | claude",
    ]


def test_an_imported_ending_and_a_text_that_goes_on_are_found_in_a_script(tmp_path: Path) -> None:
    code = """import { LAST } from './middle';
const WHOLE = `${'claude'}${LAST}`;
export const use = (family: string, count: number) => {
  family += LAST;
  family += '_sub' + 'scription';
  count += 1;
  return [
    family + LAST,
    `${family}${LAST}`,
    `${family}${`_sub${'scription'}`}`,
    'x' + `${family}${LAST}`,
    'x' + `${family}_subscription`,
    `${family}${names.LAST}${read(family)}`,
    `${family}${LAST}s`,
    WHOLE,
  ];
};
"""
    names = "export const ENDING = '_subscription';\n"
    middle = "export { ENDING as LAST } from './names';\n"
    assert sorted(script(tmp_path, code, names=names, middle=middle)) == sorted(
        ["WHOLE | built | _subscription", *["use | built | _subscription"] * 7, "use | alias | WHOLE"]
    )


def test_a_provider_as_a_key_a_type_a_field_or_a_default_of_a_script_is_found(tmp_path: Path) -> None:
    code = """import { FIRST, SOME } from './names';
const WHOLE = { claude: { name: 'Claude' }, openai: { name: 'OpenAI' } };
const PART = { claude: 1, google: 2, ...WHOLE };
const THEME = { claude: '#d77757', text: '#ffffff' };
export type Both = 'claude' | 'openai';
export type Some = 'openai' | 'google';
export type Mixed = 'openai' | string;
type Only = 'claude';
export interface Target { readonly program: 'openai'; }
export const row = (item: Row) => ({ provider: item.provider ?? FIRST, id: item.id || 'codex' });
export const pick = (both: boolean, picked: string) => (both ? picked : 'claude');
export const names = (family: string, look: Look = 'claude', other = 'codex') => SOME.includes(family) ? FIRST : 'x';
export const none = (a?: Row) => (a ? FIRST.length : FIRST[0]);
const node = <Card look="claude" />;
"""
    names = "export const FIRST = 'claude';\nexport const SOME = ['claude', 'google'];\n"
    assert sorted(script(tmp_path, code, names=names)) == sorted(
        [
            "PART | provider | claude",
            "Some | value | openai",
            "Mixed | value | openai",
            "Only | value | claude",
            "Target | value | openai",
            "row | value | claude",
            "row | value | codex",
            "pick | value | claude",
            "names | value | claude",
            "names | value | codex",
            "names | provider | claude",
            "names | value | claude",
        ]
    )
    # a table that is complete for two kinds is a finding as soon as there is a third
    tree(tmp_path, {}, FIRST, SECOND, THIRD)
    assert "web/src/rule.ts: WHOLE | provider | claude,openai" in found(tmp_path)
    # a file that ends early
    assert script(tmp_path, "type X = 'claude' |") == []


def test_a_list_asked_where_it_is_written_is_found_in_every_form(tmp_path: Path) -> None:
    code = """export const one = (a: string) => ['claude', 'x'].includes(a);
export const two = (a: string) => (['claude', 'x'] as const).includes(a);
export const three = (a: string) => ['[', b[0], 'claude'].includes(a);
export const all = (a: string) => ['claude', 'openai'].includes(a) || ['claude'].map(a);
"""
    assert script(tmp_path, code) == [f"{name} | provider | claude" for name in ("one", "two", "three")]


def test_a_relative_import_is_resolved_like_the_compiler(tmp_path: Path) -> None:
    code = """import { ONE, } from '../shared';
import { GONE } from './nowhere';
export const used = (kind: string) => [ONE, GONE].includes(kind);
"""
    tree(
        tmp_path,
        {
            "web/src/ui/rule.tsx": code,
            "web/src/shared/index.ts": "export const ONE = 'openai_subscription';\n",
            "web/src/shared/plain.ts": "export const PLAIN = 1;\n",
        },
    )
    assert found(tmp_path) == [
        "web/src/shared/index.ts: ONE | kind | openai_subscription",
        "web/src/ui/rule.tsx: used | alias | ONE",
    ]
    assert TOOL.load_registry(tmp_path).marks["codex"] == "openai_subscription"


def test_a_place_before_every_declaration_and_an_open_constant_are_read(tmp_path: Path) -> None:
    assert script(tmp_path, "register('claude_subscription');\nconst [first] = list;\nexport const open = 'x'") == [
        "(module) | kind | claude_subscription"
    ]


# --- every form of a finding in every place it can stand -------------------------------------------------------------

NAMES = """OWN = "claude_subscription"
KEY = "renew_" + OWN
FIRST = "claude"
PREFIX = ""
"""
HEADS = {
    "own names": f"import agent_hub.names as names\n{NAMES}",
    "imported names": "from agent_hub import names\nfrom agent_hub.names import FIRST, KEY, OWN, PREFIX\n",
}
FORMS = [
    ("OWN", "OWN", {"alias": 1}),
    ("KEY", "KEY", {"alias": 1}),
    ("names.OWN", "names", {"alias": 1}),
    ("x == names.FIRST + '/default'", "names", {"provider": 1}),
    ("x == FIRST", "FIRST", {"provider": 1}),
    ("x == FIRST + '/default'", "FIRST", {"provider": 1}),
    ("x in (FIRST, 'google')", "FIRST", {"provider": 1}),
    ("{FIRST: 1}", "FIRST", {"provider": 1}),
    ("row.get('family', FIRST)", "FIRST", {"value": 1}),
    ("(x or FIRST)", "FIRST", {"value": 1}),
    ("Literal[FIRST]", "FIRST", {"value": 1}),
    ("f'{PREFIX}_subscription'", "PREFIX", {"built": 1}),
    ("f'{x}_subscription, ' + f'{PREFIX}_subscription'", "PREFIX", {"built": 2}),
    ("x + '_subscription'", "PREFIX", {"built": 1}),
]
"""An expression, the constant it reads and what stands there; `x` is no constant."""
PLAIN = {
    "a function with a lambda as default": "def use(x, row, fn=lambda NAME, *a: NAME):\n    return @",
    "behind a lambda in a comprehension": "def use(x, row):\n    print([lambda: (NAME := z) for z in x])\n    return @",
    "a class in a class with a field of the same name": (
        "class Rule:\n    NAME = 'z'\n\n    class Inner:\n        a = 1\n        y = @"
    ),
    "a class without a name in such a class": "class Rule:\n    NAME = 'z'\n\n    class Inner:\n        print(@)",
    "a module": "y = @",
    "a function": "def use(x, row):\n    return @",
    "a method": "class Rule:\n    def use(self, x, row):\n        return @",
    "a function in a function": "def use(x, row):\n    def deeper():\n        return @\n    return deeper",
    "a class body": "class Rule:\n    y = @",
    "a comprehension": "y = [@ for x in rows]",
    "the condition of a comprehension": "y = [x for x in rows if @]",
    "a comprehension in a class body": "class Rule:\n    y = [@ for x in rows]",
    "a loop": "for x in rows:\n    print(@)",
    "a branch": "if rows:\n    print(@)\nelse:\n    pass",
    "a handler": "try:\n    pass\nexcept ValueError:\n    print(@)",
    "a default argument": "def use(x, y=@):\n    return y",
    "a keyword": "use(y=@)",
    "a decorator": "@@\ndef use():\n    pass",
    "a lambda": "y = lambda x: @",
    "an f-string": 'y = f"""{ @ }"""',
    "a chain": "y = 'a' + str(@)",
    "an assignment in an expression": "print(y := @)",
}
"""Places where the name is the constant; `@` is the form, which the tests look for in its line alone."""
DOUBT = {
    "a class field of the same name": "class Rule:\n    NAME: str = @",
    "behind a class field of the same name": "class Rule:\n    NAME: str = NAME\n    y = @",
    "behind a branch of a class body": "class Rule:\n    if rows:\n        NAME = 'z'\n    y = @",
    "behind a loop of a class body": "class Rule:\n    for NAME in rows:\n        pass\n    y = @",
    "behind a `del` in a class body": "class Rule:\n    NAME = 'z'\n    del NAME\n    y = @",
    "behind a caught error of a class body": (
        "class Rule:\n    NAME = 'z'\n    try:\n        pass\n    except ValueError as NAME:\n        pass\n    y = @"
    ),
    "a function that sets the name of the module": "def use(x, row):\n    global NAME\n    NAME = x\n    return @",
    "beside a function that sets the name of the module": "def put(x):\n    global NAME\n    NAME = x\ny = @",
    "behind a loop of the module": "for NAME in rows:\n    pass\ny = @",
    "behind a branch of the module": "if rows:\n    NAME = 'z'\ny = @",
    "behind a handler of the module": "try:\n    pass\nexcept ValueError:\n    NAME = 'z'\ny = @",
    "behind `+=` in the module": "NAME += 'z'\ny = @",
    "a function that takes the constant on": "def use(x, row):\n    NAME = other or NAME\n    return @",
    "a parameter with the constant as default": "def use(x, row, NAME=NAME):\n    return @",
    "a keyword parameter with that default": "def use(x, row, *, NAME=NAME):\n    return @",
    "a lambda with that default": "y = lambda x, NAME=NAME: (\n    @\n)",
    "a loop over the constant": "def use(x, row):\n    for NAME in (NAME, 'z'):\n        print(@)",
    "a comprehension over the constant": "y = [\n    @\n    for NAME in (NAME, 'z')\n]",
    "a `with` on the constant": "def use(x, row):\n    with opened(NAME) as NAME:\n        print(@)",
    "a `match` on the constant": "def use(x, row):\n    match (NAME, x):\n        case NAME:\n            print(@)",
    "an assignment in an expression of a function": "def use(x, row):\n    print(NAME := NAME)\n    return @",
    "behind an assignment in a comprehension": (
        "def use(x, row):\n    print([z for z in x if (NAME := NAME)])\n    return @"
    ),
    "a function whose inner one binds the name": (
        "def use(x, row):\n    NAME = x\n    def put():\n        nonlocal NAME\n        NAME = str(NAME)\n    return @"
    ),
    "a function in such a function": (
        "def use(x, row):\n    NAME = other or NAME\n    def deeper():\n        return @\n    return deeper"
    ),
    "a function that imports the name and binds it again": (
        "def use(x, row):\n    from agent_hub.names import PREFIX as NAME\n    NAME = x\n    return @"
    ),
}
"""Places where the name may stand for something else, which nothing proves: found as if it were the constant."""
PROVEN = {
    "a parameter": "def use(x, row, NAME):\n    return @",
    "the rest of the arguments": "def use(x, row, *NAME):\n    return @",
    "a parameter of the function around": (
        "def use(x, row, NAME):\n    def deeper():\n        return @\n    return deeper"
    ),
    "a name of the function": "def use(x, row):\n    NAME = x.name\n    return @",
    "a loop over something else": "def use(x, row):\n    for NAME in x:\n        print(@)",
    "a comprehension over something else": "y = [@ for NAME in rows]",
    "behind an assignment in a comprehension over something else": (
        "def use(x, row):\n    print([z for z in x if (NAME := z)])\n    return @"
    ),
    "a parameter of a lambda": "y = lambda x, NAME: @",
    "a caught error": "def use(x, row):\n    try:\n        pass\n    except ValueError as NAME:\n        print(@)",
    "another import": "def use(x, row):\n    from agent_hub.names import PREFIX as NAME\n    return @",
    "a class field of its own": "class Rule:\n    NAME = 'z'\n    y = @",
}
"""Places where the name stands for something else for certain."""
REBINDING = {
    "a default of a lambda in a comprehension": "print([lambda a=(NAME := z): a for z in x])",
    "a keyword default of a lambda in a comprehension": "print([lambda *, a=(NAME := z), b: a for z in x])",
    "a comprehension in such a default": "print([lambda a=[w for w in z if (NAME := w)]: a for z in x])",
    "a default of a lambda": "print(lambda a=(NAME := z): a)",
    "a default of a function": "def other(a=(NAME := z)): pass",
    "a keyword default of a function": "def other(*, a=(NAME := z)): pass",
    "an annotation of an argument": "def other(a: (NAME := z)): pass",
    "an annotation of a result": "async def other() -> (NAME := z): pass",
    "a decorator of a function": "@wrap(NAME := z)\ndef other(): pass",
    "a decorator of a class": "@wrap(NAME := z)\nclass Other: pass",
    "a base of a class": "class Other(wrap(NAME := z)): pass",
    "a keyword of a class": "class Other(metaclass=wrap(NAME := z)): pass",
}
"""The `:=` in the parts of a function, a class or a lambda that run around it: they bind the name there, and take no
finding away."""
DOUBT |= {f"behind {what} in the module": f"{code}\ny = @" for what, code in REBINDING.items()}
DOUBT |= {
    f"behind {what} in a function": f"def use(x, row, z):\n{textwrap.indent(code, '    ')}\n    return @"
    for what, code in REBINDING.items()
}
SCRIPT_NAMES = """export const OWN = 'claude_subscription';
export const KEY = 'renew_' + OWN;
export const FIRST = 'claude';
export const MODEL = FIRST + ':x';
"""
SCRIPT_HEADS = {"own names": SCRIPT_NAMES, "imported names": "import { FIRST, KEY, MODEL, OWN } from './names';\n"}
SCRIPT_FORMS = [
    ("OWN", {"alias": 1}),
    ("KEY", {"alias": 1}),
    ("(x === FIRST)", {"provider": 1}),
    ("(x === MODEL)", {"provider": 1}),
    ("['claude'].includes(x)", {"provider": 1}),
    ("(x ?? FIRST)", {"value": 1}),
    ("`${x}_subscription`", {"built": 1}),
    ("`${x}_subscription, ` + `${y}_subscription`", {"built": 2}),
    ("`${x}_subscription, ` + y + '_subscription'", {"built": 2}),
    ("`a${`${x}_subscription`}`", {"built": 1}),
    ("`${x}${`_subscription`}`", {"built": 1}),
    ("(x + '_subscription')", {"built": 1}),
    ("`/v1/me/credentials/${x}_subscription${query}`", {"built": 1}),
    ("`a${`${x}_subscription${query}`}b`", {"built": 1}),
    ("`${FIRST}_subscription${query}`", {"built": 1}),
    ("`${x}_subscription${on ? '?all=1' : ''}`", {"built": 1}),
]
SCRIPT_PLACES = {
    "a constant": "const y = @;",
    "a function": "function use(x: string) {\n  return @;\n}",
    "a method": "class Rule {\n  use(x: string) {\n    return @;\n  }\n}",
    "an arrow": "const use = (x: string) => @;",
    "a default argument": "const use = (x: string, y = [@]) => y;",
    "an expression of a template": "const y = `a${[@]}b`;",
    "a chain": "const y = 'a' + String(@);",
    "a branch": "if (rows) {\n  use(@);\n}",
    "a loop": "for (const x of rows) use(@);",
    "a `case`": "switch (z) {\n  case 1:\n    use(@);\n}",
    "a field": "const y = { a: [@] };",
    "behind a division by a call": "const y = [a.with(0, 1) / (b === c ? 1 : 2) / 3, @];",
    "behind a type parameter": "const same = <T,>(a: T) => a; const y = @;",
    "behind a `const` type parameter": "const same = <const T,>(a: T) => a; const y = @;",
    "behind a type with one": "type F = <const T>(a: T) => T; const y = @;",
    "the contents of an element": "const y = <p>it's {[@]}</p>;",
    "an attribute of an element": "const y = <Card look={[@]} />;",
}
BEHIND = ["", "?a=1", "/a", "'", '"', ".json", "-a", " a", "$", "$a", "\\n"]
"""What may stand directly behind the ending of a kind in any text."""
SCRIPT_BEHIND = [
    *BEHIND,
    "${y}",
    "${`a`}",
    "${`a${y}`}",
    "${on ? '?a=1' : ''}",
    "${''}",
    "${FIRST}",
    "${f(y)}/a",
    "\\${y}",
]
PYTHON_BEHIND = [
    *BEHIND,
    "{y}",
    "{y!r}",
    "{y:>3}",
    "{f'a{y}'}",
    "{'?a=1' if on else str()}",
    "{str()}",
    "{FIRST}",
    "{f(y)}/a",
]
CONTRACT_FORMS = [
    ({"description": "for claude_subscription"}, {"kind": 1}),
    ({"const": "claude_subscription"}, {"kind": 1}),
    ({"enum": ["claude_subscription", "kas"]}, {"kind": 1}),
    ({"enum": ["claude", "google"]}, {"value": 1}),
    ({"default": "claude"}, {"value": 1}),
    ({"pattern": "^(claude|agy)$"}, {"value": 1}),
    ({"pattern": "^claude_subscription$"}, {"kind": 1}),
    ({"enum": ["claude_subscription", "openai_subscription"], "const": "claude_subscription"}, {"kind": 1}),
    ({"required": ["claude_subscription"]}, {"kind": 1}),
    ({"properties": {"claude_subscription": {}}, "required": ["claude_subscription"]}, {"kind": 1}),
    ({"by_family": {"claude": 1}}, {"provider": 1}),
    ({"title": "a program record"}, {"text": 1}),
    ({"properties": {"program_records": {}}}, {"term": 1}),
]
CONTRACT_PLACES: list[Callable[[object], object]] = [
    lambda form: form,
    lambda form: {"properties": {"a": form}},
    lambda form: {"$defs": {"a": form}},
    lambda form: {"items": form},
    lambda form: {"allOf": [{"if": form}]},
    lambda form: {"oneOf": [form, {"type": "null"}]},
]


def placed(head: str, place: str, form: str, name: str = "") -> tuple[str, int]:
    """The source with the form in its place behind `head`, and the line the form stands in."""
    before, _, after = place.replace("NAME", name).rpartition("@")
    return f"{head}{before}{form}{after}\n", f"{head}{before}".count("\n") + 1


def here(source: str, text: str, line: int, names: Mapping[str, str]) -> dict[str, int]:
    """How often each shape is found in one line of `text`."""
    places = TOOL.scan(TOOL.Registry((FIRST, SECOND)), {**names, source: text})
    return dict(Counter(place.shape for place in places if (place.source, place.line) == (source, line)))


@pytest.mark.parametrize("head", HEADS)
@pytest.mark.parametrize("place", PLAIN | DOUBT | PROVEN)
def test_a_form_is_found_in_every_place_where_its_name_may_be_the_constant(head: str, place: str) -> None:
    code = (PLAIN | DOUBT | PROVEN)[place]
    wrong = {}
    for form, name, shapes in FORMS:
        text, line = placed(HEADS[head], code, form, name)
        wanted = shapes if place not in PROVEN or "built" in shapes else {}
        if (got := here("src/agent_hub/rule.py", text, line, {"src/agent_hub/names.py": NAMES})) != wanted:
            wrong[form] = got
    assert wrong == {}


@pytest.mark.parametrize("head", SCRIPT_HEADS)
@pytest.mark.parametrize("place", SCRIPT_PLACES)
def test_a_form_is_found_in_every_place_of_a_script(head: str, place: str) -> None:
    wrong = {}
    for form, shapes in SCRIPT_FORMS:
        text, line = placed(SCRIPT_HEADS[head], SCRIPT_PLACES[place], form)
        assert problem(text, elements=True) == ""
        if (got := here("web/src/rule.tsx", text, line, {"web/src/names.ts": SCRIPT_NAMES})) != shapes:
            wrong[form] = got
    assert wrong == {}


@pytest.mark.parametrize("before", ["${x}", "a${x}", "${FIRST}", "${f(x)}", "${on ? x : y}", "${`${x}`}"])
def test_nothing_behind_the_ending_hides_a_kind_in_a_script(before: str) -> None:
    wrong = {}
    for behind in SCRIPT_BEHIND:
        form = f"`{before}_subscription{behind}`"
        for code in ("@", "`a${@}`", "'a' + @", "@ + y", "f(@)"):
            text, line = placed(SCRIPT_NAMES, f"const u = {code};", form)
            if (got := here("web/src/rule.ts", text, line, {})) != {"built": 1}:
                wrong[code, form] = got
    assert wrong == {}
    text, line = placed(SCRIPT_NAMES, "const u = @;", "`/${x}/claude_subscription${query}`")
    assert here("web/src/rule.ts", text, line, {}) == {"kind": 1}


@pytest.mark.parametrize("before", ["{x}", "a{x}", "{FIRST}", "{f(x)}", "{x if on else y}", "{f'{x}'}"])
def test_nothing_behind_the_ending_hides_a_kind_in_python(before: str) -> None:
    wrong = {}
    for behind in PYTHON_BEHIND:
        form = f'f"""{before}_subscription{behind} """'
        for code in ("@", "str(@)", "'a' + @", "@ + y"):
            text, line = placed(NAMES, f"u = {code}", form)
            if (got := here("src/agent_hub/rule.py", text, line, {})) != {"built": 1}:
                wrong[code, form] = got
    assert wrong == {}


def test_each_kind_of_a_template_counts_once() -> None:
    names = "const OTHER = 'x';\nconst ENDING = '_subscription';\n"
    for form, count in (
        ("`${OTHER}_subscription/${x}${ENDING}`", 2),
        ("`${x}_subscription/${x}${ENDING}`", 2),
        ("`${x}${ENDING}/${OTHER}_subscription/${`${x}_subscription`}`", 3),
        ("'a' + `${OTHER}_subscription/${x}${ENDING}`", 2),
        ("`${OTHER}${ENDING}`", 0),
    ):
        text, line = placed(names, "const u = @;", form)
        assert here("web/src/rule.ts", text, line, {}).get("built", 0) == count, form


@pytest.mark.parametrize("place", CONTRACT_PLACES)
def test_a_form_is_found_in_every_place_of_a_contract(place: Callable[[object], object]) -> None:
    source, registry = "contracts/api/a.json", TOOL.Registry((FIRST, SECOND))
    for form, shapes in CONTRACT_FORMS:
        places = TOOL.scan(registry, {source: json.dumps(place(form), indent=1)})
        assert Counter(found.shape for found in places) == shapes, form


def test_a_name_bound_again_is_no_certain_text() -> None:
    """`PREFIX` is empty in the module, so `PREFIX + "_subscription"` is no kind; bound again it may make one."""
    for place, code in (PLAIN | DOUBT | PROVEN).items():
        text, line = placed(NAMES, code, "PREFIX + '_subscription'", "PREFIX")
        wanted = {} if place in PLAIN else {"built": 1}
        assert here("src/agent_hub/rule.py", text, line, {}) == wanted, place


ENDINGS = 'ENDING = "_subscription"\nHEAD, TAIL = "_sub", "scription"\nFAMILY = "claude"\n'
UNSURE = [
    ("def other(arg=(ENDING := '')): pass", "family + ENDING", {"built": 1}),
    ("ENDING = ''", "f'{family}{ENDING}'", {"built": 1}),
    ("def put():\n    global ENDING\n    ENDING = ''", "family + ENDING", {"built": 1}),
    ("HEAD = TAIL = ''", "family + HEAD + TAIL", {"built": 1}),
    ("for ENDING in ('', 'x'): pass", "family + ENDING + '/a'", {"built": 1}),
    ("FAMILY = ''", "FAMILY == family", {"provider": 1}),
    ("print(FAMILY := '')", "row.get('family', FAMILY)", {"value": 1}),
]


@pytest.mark.parametrize(("again", "form", "shapes"), UNSURE)
def test_a_name_bound_again_takes_no_finding_away(again: str, form: str, shapes: dict[str, int]) -> None:
    rule, names = "src/agent_hub/rule.py", "src/agent_hub/names.py"
    imported = "from agent_hub.names import ENDING, FAMILY, HEAD, TAIL\n"
    for text, others in (
        (f"{ENDINGS}y = {form}\n{again}\n", {}),
        (f"{ENDINGS}{again}\ny = {form}\n", {}),
        (f"{imported}y = {form}\n", {names: f"{ENDINGS}{again}\n"}),
        (
            f"import agent_hub.names as names\nz = names.FAMILY\ny = {re.sub('([A-Z]{4,})', r'names.\1', form)}\n",
            {names: ENDINGS + again},
        ),
    ):
        line = text[: text.index("y = ")].count("\n") + 1
        assert here(rule, text, line, others) == shapes, text


@pytest.mark.parametrize(
    ("bound", "place"),
    [
        ("text = 'claude'\ntext = text + '_subscription'\n", "text"),
        ("text = 'claude'\ntext = text + '_sub'\ntext = f'{text}scription'\n", "text"),
        ("text = 'claude'\ntext += '_subscription'\ntext = text + text\n", "text"),
        ("text = 'claude'\nother = text + '_sub'\ntext = other + 'scription'\nother = text + 'x'\n", "text"),
        ("text = 'x'\ntext = text + 'y'\n", "f'{text}_subscription'"),
        ("text = 'x'\n" + "text = text + text\n" * 40, "text + '_subscription'"),
        ("text = other + '_sub'\nother = text + 'scription'\n", "x + other"),
    ],
)
def test_a_name_may_be_bound_from_itself(bound: str, place: str) -> None:
    text = f"z = 'claude'\n{bound}y = {place}\n"
    assert here("src/agent_hub/rule.py", text, text.count("\n"), {}), text


def test_many_names_bound_from_each_other_are_read_quickly() -> None:
    """Without the readings that are kept (`Names`) each more name doubles the time."""
    lines = [
        f"a{at} = a{(at + 1) % 15} + 'y' + a{(at + 7) % 15}\na{at} = a{at * 3 % 15} + '_sub'\n" for at in range(15)
    ]
    chain = [f"b{at} = b{at - 1} + 'y'\nb{at} = b{at} + b{at - 1}\n" for at in range(1, 60)]
    text = "".join(("b0 = 'claude'\n", *lines, *chain, "y = a1 + 'scription'\n"))
    began = time.process_time()
    assert here("src/agent_hub/rule.py", text, text.count("\n"), {})["built"]
    assert time.process_time() - began < 30


def test_a_text_with_more_readings_than_are_told_apart_is_a_kind() -> None:
    names = [f"PART{number}" for number in range(12)]
    bound = "z = 'claude'\n" + "".join(f"{name} = '_sub'\n{name} = 'scription'\n" for name in names)
    assert here("src/agent_hub/rule.py", f"{bound}y = {' + '.join(names)}\n", 26, {})["built"] >= 1


def test_of_many_readings_the_one_with_the_most_kinds_stays() -> None:
    twice = "print([lambda a=(FULL := f'{FULL}{FULL}'): a for w in rows])"
    text = f"{kind_generated.NAMES}{twice}\nprint(lambda a=(FAMILY := FAMILY + KEY): a)\nFAMILY = 'openai'\n"
    assert here("src/agent_hub/rule.py", text, kind_generated.NAMES.count("\n") + 1, {})["built"] == 2


@pytest.mark.parametrize("again", ["", "EMPTY = 'openai'", "EMPTY = 'openai'\nprint(EMPTY := EMPTY + '_sub')"])
def test_a_provider_a_name_may_hold_hides_no_other_one(again: str) -> None:
    text = f"{kind_generated.NAMES}y = FAMILY + EMPTY == x\n{again}\n"
    assert here("src/agent_hub/rule.py", text, kind_generated.NAMES.count("\n") + 1, {}) == {"provider": 1}


def test_no_generated_rebinding_takes_a_finding_away() -> None:
    random, rule = Random(3383), "src/agent_hub/rule.py"
    registry = TOOL.Registry((FIRST, SECOND))
    for _ in range(300):
        place, again = kind_generated.python_case(random)
        before = f"{kind_generated.NAMES}{place}\n"
        sure, unsure = (
            Counter((found.line, found.shape) for found in TOOL.scan(registry, {rule: text}))
            for text in (before, before + "\n".join(again))
        )
        assert not sure - unsure, (place, again)


def test_every_generated_script_is_read_to_its_end() -> None:
    random = Random(3383)
    for _ in range(300):
        code = kind_generated.script_case(random)
        assert problem(code) == "", code
        assert here("web/src/rule.ts", code, code.count("\n") + 1, {}) == {"kind": 1, "built": 1}, code


def test_an_of_taken_for_the_word_of_a_loop_hides_nothing() -> None:
    """The limit `Reader.loops` names: a name `of` behind a comparison is taken for the word of a loop, so a division
    behind it is read as a regular expression. The source is still read to its end and every kind in it found."""
    kind = "'claude_subscription'"
    compared = ("i < b, a > of", "i = 0, a < b, a > of", "i < (b), a[1] > of", "a < b, c, d > of")
    divided = ("2 / 3", f"f({kind}) / 3", f"2 / f({kind})", "(a ? 1 : 2) / of")
    more = (
        "",
        ", x = b > /'/.exec(c)",
        ", x = yield /'/",
        ", x = f(() => { { a; } /'/.test(r); })",
        ", a > of / 2 / 3",
    )
    for before, by, behind, last in product(compared, divided, more, more):
        code = f"function* g() {{ for ({before} / {by}{behind}{last}; ;) f({kind}); }}"
        assert TOOL.Reader(code, False).problem == "", code
        assert here("web/src/rule.ts", code, 1, {}) == {"kind": code.count(kind)}, code


PAIRS = [(FIRST, SECOND), (SECOND, FIRST)]
"""Each kind with the other one."""


def shapes_of(text: str, use: str, others: Mapping[str, str]) -> dict[str, int]:
    """What stands in the line of `text` that holds the expression `use`."""
    line = text[: text.index(use)].count("\n") + 1
    return here("src/agent_hub/rule.py", text, line, others)


@pytest.mark.parametrize(("one", "other"), PAIRS)
@pytest.mark.parametrize("before", ["", "FAMILY = 'x'\n", "FAMILY = None\n"])
def test_an_import_bound_again_beside_a_constant_of_the_module_is_found(
    one: dict[str, str], other: dict[str, str], before: str
) -> None:
    """The imported module binds the name to one provider and then to the other: neither reading alone tells them
    apart, and together they do."""
    names = {"src/agent_hub/names.py": f"FAMILY = '{one['family']}'\nFAMILY = '{other['family']}'\n"}
    text = (
        f"{before}def use(x):\n    from agent_hub.names import FAMILY\n    y = x == FAMILY\n    FAMILY = x\n"
        "    return y\n"
    )
    assert shapes_of(text, "x == FAMILY", names) == {"provider": 1}


@pytest.mark.parametrize("entry", [FIRST, SECOND])
def test_a_kind_split_at_any_letter_is_found_when_a_part_is_bound_again(entry: dict[str, str]) -> None:
    kind = entry["kind"]
    wrong = []
    for at in range(1, len(kind)):
        head, tail = kind[:at], kind[at:]
        for text in (
            f"PART = '{head}'\nkind = PART + '{tail}'\nPART = 'x'\n",
            f"PART = 'x'\nPART = '{head}'\nkind = f'{{PART}}{tail}'\n",
            f"PART = '{tail}'\nkind = '{head}' + PART\nPART = 'x'\n",
            f"PART = 'x'\nPART = '{tail}'\nkind = f'a {head}{{PART}}'\n",
            f"PART = '{head}'\nREST = '{tail}'\nkind = PART + REST\nPART = REST = 'x'\n",
            f"PART = '{head[:1]}'\nPART = PART + '{head[1:]}'\nkind = PART + '{tail}'\n",
            f"PART = ''\nkind = '{head}' + PART + '{tail}'\nPART = 'x'\n",
            f"kind = '{head}' + '{tail}'\n",
        ):
            if shapes_of(text, "kind = ", {}).get("built", 0) != 1:
                wrong.append(text)
    assert wrong == []


@pytest.mark.parametrize("entry", [FIRST, SECOND])
def test_the_halves_of_a_kind_in_two_files_are_found(entry: dict[str, str]) -> None:
    """Neither file shows a kind, so what one of them holds has to lead to the other."""
    kind = entry["kind"]
    for at in range(len(entry["family"]), len(kind)):
        names = {"src/agent_hub/names.py": f"HEAD = '{kind[:at]}'\n"}
        text = f"from agent_hub.names import HEAD\nkind = HEAD + '{kind[at:]}'\n"
        assert shapes_of(text, "kind = ", names) == {"built": 1}, at
        names = {"web/src/names.ts": f"export const HEAD = '{kind[:at]}';\n"}
        text = f"import {{ HEAD }} from './names';\nconst y = HEAD + '{kind[at:]}';\n"
        assert here("web/src/rule.ts", text, 2, names) == {"built": 1}, at


@pytest.mark.parametrize("entry", [FIRST, SECOND])
def test_a_kind_split_in_its_provider_is_found_behind_an_unknown_text(entry: dict[str, str]) -> None:
    for at in range(1, len(entry["kind"]) - len("_subscription") + 1):
        tail = entry["kind"][at:]
        for form in (f"x + '{tail}'", f"f'{{x}}{tail}'"):
            text = f"def use(x):\n    return {form}\n"
            assert shapes_of(text, form, {}) == {"built": 1}, form
        assert here("web/src/rule.ts", f"const y = `${{x}}{tail}`;\n", 1, {}) == {"built": 1}, tail
    assert shapes_of("def use(x):\n    return x + 'no_subscriptions'\n", "x +", {}) == {}


@pytest.mark.parametrize("form", kind_generated.IMPORTS)
@pytest.mark.parametrize("site", kind_generated.SITES)
def test_every_binding_of_an_imported_name_is_read(form: str, site: str) -> None:
    """Whatever else binds the name, and however often its module does: one reading that is a finding is enough."""
    wrong = []
    for (one, other), last, source in product(PAIRS, kind_generated.LATER, kind_generated.SOURCES):
        for field, use, shape in (("family", "x == NAME", "provider"), ("kind", "f(NAME)", "alias")):
            text, module = kind_generated.import_case(form, site, last, source, use)
            texts = {
                "src/agent_hub/source.py": module.replace("TEXT", f"'{one[field]}'").replace(
                    "OTHER", f"'{other[field]}'"
                ),
                "src/agent_hub/other.py": f"VALUE = '{other[field]}'\n",
            }
            read = use.replace("NAME", kind_generated.IMPORTS[form][1])
            if not shapes_of(text, read, texts).get(shape):
                wrong.append((text, texts))
    assert wrong == []


def test_an_imported_part_of_a_kind_is_found_for_every_split_and_binding() -> None:
    random = Random(3960)
    wrong = []
    for (one, other), number in product(PAIRS, range(1200)):
        at = 1 + number % (len(one["kind"]) - 1)
        head, tail = one["kind"][:at], one["kind"][at:]
        form, site = random.choice([*kind_generated.IMPORTS]), random.choice([*kind_generated.SITES])
        last, source = random.choice(kind_generated.LATER), random.choice([*kind_generated.SOURCES])
        value, use = random.choice(
            ((head, f"NAME + '{tail}'"), (head, f"f'{{NAME}}{tail}'"), (tail, f"'{head}' + NAME"))
        )
        text, module = kind_generated.import_case(form, site, last, source, use)
        texts = {
            "src/agent_hub/source.py": module.replace("TEXT", f"'{value}'").replace("OTHER", f"'{other['family']}'"),
            "src/agent_hub/other.py": "VALUE = 'x'\n",
        }
        if not shapes_of(text, use.replace("NAME", kind_generated.IMPORTS[form][1]), texts).get("built"):
            wrong.append((text, texts))
    assert wrong == []


def test_the_check_leaves_the_garbage_collection_as_it_was() -> None:
    collected = gc.isenabled()
    try:
        for on in (True, False):
            (gc.enable if on else gc.disable)()
            with TOOL.uncollected():
                assert not gc.isenabled()
            assert gc.isenabled() == on
    finally:
        (gc.enable if collected else gc.disable)()


def test_no_place_of_a_script_is_read_twice_in_the_same_way(monkeypatch: pytest.MonkeyPatch) -> None:
    """A place that failed with the same brackets open ends the reading at once and is no further alternative."""
    visits: list[tuple[object, ...]] = []
    back = TOOL.Reader.back

    def noted(reader: Any, saved: Any) -> None:
        back(reader, saved)
        visits.append(reader.state(saved.at))

    monkeypatch.setattr(TOOL.Reader, "back", noted)
    for code in (
        "{ a; } / b[1 / c] / 2;\n" * 30 + "'d",
        "{ a; } / 2 / b;\n" * 30 + "`d",
        "for (a as Id<b> of /'/.exec(c)) { d; } / 2 / 3;\n" * 20 + "'d",
        "const a = `${b as Id<number> / 2}` + c / 3;\n" * 20 + "{",
    ):
        visits.clear()
        assert problem(code) != ""
        assert visits
        assert len(visits) == len(set(visits)), code[:60]


def test_what_earlier_versions_of_the_script_found_is_found() -> None:
    """The cases of `kind_generated.json` with every line and shape that one of two earlier versions found there."""
    for case in json.loads((kind_cases.ROOT / "tests/platform/kind_generated.json").read_text())["cases"]:
        texts = {case["source"]: case["text"].replace("NAMES\n", kind_generated.NAMES)}
        now = Counter(f"{one.line} {one.shape}" for one in TOOL.scan(TOOL.Registry((FIRST, SECOND)), texts))
        assert not Counter(case["found"]) - now, case["text"]
        assert not case["source"].endswith(".ts") or problem(case["text"]) == "", case["text"]


# --- catalogs and prose -----------------------------------------------------------------------------------------------


def test_a_catalog_may_name_a_kind_when_it_has_the_text_of_every_kind(tmp_path: Path) -> None:
    catalog = {
        "kind.claude_subscription": "Claude",
        "kind.openai_subscription": "OpenAI",
        "only.claude_subscription": "One",
        "second_program_full": "full",
        "list": [{"note": "openai_subscription"}, 1, "a program record"],
    }
    tree(tmp_path, {"web/src/i18n/en.json": json.dumps(catalog, indent=1)})
    assert found(tmp_path) == [
        "web/src/i18n/en.json: only.claude_subscription | kind | claude_subscription",
        "web/src/i18n/en.json: second_program_full | term | second_program",
        "web/src/i18n/en.json: note | kind | openai_subscription",
        "web/src/i18n/en.json: list | text | program record",
    ]
    places = TOOL.scan(TOOL.load_registry(tmp_path), TOOL.sources(tmp_path))
    assert [place.line for place in places] == [4, 5, 8, 6]


def test_a_shipped_document_is_scanned_by_its_headings(tmp_path: Path) -> None:
    text = "The first program.\n\n# Login\n\n```sh\n# claude_subscription\n```\n\nThe second program.\n"
    tree(tmp_path, {"src/agent_platform/guide.md": text})
    assert found(tmp_path) == [
        "src/agent_platform/guide.md: (top) | text | first program",
        "src/agent_platform/guide.md: Login | kind | claude_subscription",
        "src/agent_platform/guide.md: Login | text | second program",
    ]


# --- the allow-list ---------------------------------------------------------------------------------------------------

RULE = "src/agent_hub/rule.py"
PLACE = "use | kind | claude_subscription"
CODE = 'def use(kind: str) -> bool:\n    return kind in ("claude_subscription", "claude_subscription")\n'
HALF = CODE.replace('"claude_subscription")', "kind)")


def alone(reason: str) -> str:
    return f"{reason}: compared with the allow-list alone\n"


BASELESS = alone("no merge base with origin/develop found")
UNREAD = "the fetch of the files of the merge base failed after 3 attempts (exit 128: "
"""The start of the reason when origin cannot be reached; git's own words follow."""


def entry(root: Path, **found: int) -> Path:
    path = root / str(TOOL.ALLOW_LIST) / "part-a" / str(TOOL.entry_name(RULE))
    TOOL.write_entry(path, {"source": RULE, "why": "still there", "found": found})
    return path


def check(root: Path, capsys: pytest.CaptureFixture[str], *argv: str) -> tuple[int, str]:
    code = TOOL.main(list(argv), root)
    return code, capsys.readouterr().out


def test_more_places_than_listed_fail_and_are_named(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    tree(tmp_path, {RULE: CODE})
    places = f"  {RULE}:2: {PLACE}\n" * 2
    # a tree without git has no merge base: the list alone decides, and the output says so
    assert check(tmp_path, capsys) == (1, f"{BASELESS}{RULE}: 2 places of the shape kind, 0 allowed:\n{places}")
    entry(tmp_path, kind=1)
    assert check(tmp_path, capsys) == (1, f"{BASELESS}{RULE}: 2 places of the shape kind, 1 allowed:\n{places}")
    # another shape has room of its own only
    entry(tmp_path, kind=1, alias=5)
    assert check(tmp_path, capsys)[0] == 1
    entry(tmp_path, kind=2)
    assert check(tmp_path, capsys) == (0, BASELESS)
    assert check(tmp_path, capsys, "--all") == (0, f"{RULE}:2: {PLACE}\n" * 2)


def test_a_move_and_a_rename_inside_a_file_change_nothing(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    tree(tmp_path, {RULE: CODE})
    entry(tmp_path, kind=2)
    first, second = HALF, HALF.replace("def use", "def other")
    write(tmp_path, {RULE: "\n\n\n" + second + "\n\n" + first})
    assert check(tmp_path, capsys) == (0, BASELESS)


def test_a_repaired_place_is_a_hint_and_the_tool_shortens_the_list(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    tree(tmp_path, {RULE: HALF})
    path = entry(tmp_path, kind=2)
    hint = f"hint: {RULE}: 1 places of the shape kind, 2 listed; shorten the list with {TOOL.SHRINK}\n"
    assert check(tmp_path, capsys) == (0, hint + BASELESS)
    shortened = f"shortened {TOOL.ALLOW_LIST}/part-a/{path.name}\n"
    assert check(tmp_path, capsys, "--shrink") == (0, shortened + BASELESS)
    assert json.loads(path.read_text(encoding="utf-8"))["found"] == {"kind": 1}
    # nothing to shorten, and nothing new is ever added
    write(tmp_path, {RULE: CODE})
    assert check(tmp_path, capsys, "--shrink")[0] == 1
    assert json.loads(path.read_text(encoding="utf-8"))["found"] == {"kind": 1}
    # the source file is gone: still a hint, and the entry goes with the tool
    (tmp_path / RULE).unlink()
    assert check(tmp_path, capsys)[0] == 0
    assert check(tmp_path, capsys, "--shrink")[0] == 0
    assert not path.exists()


def test_a_broken_list_fails_before_its_numbers_are_read(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    tree(tmp_path, {RULE: CODE})
    path = entry(tmp_path, places=2)
    name = f"part-a/{path.name}"
    assert check(tmp_path, capsys) == (1, f"{name}: places is no shape of a finding\n")


@pytest.mark.parametrize("argv", [["--add"], ["--all", "--shrink"]])
def test_the_tool_explains_itself_for_any_other_argument(argv: list[str], capsys: pytest.CaptureFixture[str]) -> None:
    assert TOOL.main(argv) == 2
    assert "--shrink" in capsys.readouterr().out


def test_the_script_ends_with_the_code_of_the_check(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "argv", [str(SCRIPT), "--add"])
    with pytest.raises(SystemExit) as ended:
        runpy.run_path(str(SCRIPT), run_name="__main__")
    assert ended.value.code == 2


def test_the_form_of_the_allow_list() -> None:
    good = {"source": RULE, "why": "still there", "found": {"kind": 1}}
    name = TOOL.entry_name(RULE)
    assert name == "src__agent_hub__rule.py.json"
    assert TOOL.list_problems({f"part-a/{name}": good}) == []
    assert TOOL.list_problems({f"nobody/{name}": good}) == [f"nobody/{name}: no owner nobody"]
    assert TOOL.list_problems({f"part-a/{name}": {"source": RULE}}) == [
        f"part-a/{name}: the fields are source, why and found"
    ]
    assert TOOL.list_problems({"part-a/x.json": good}) == [f"part-a/x.json: the file of {RULE} is {name}"]
    assert TOOL.list_problems({f"part-a/{name}": {**good, "why": " ", "found": {}}}) == [
        f"part-a/{name}: no reason",
        f"part-a/{name}: no place left, delete the file",
    ]
    for reason in (None, 0, 7, True, [], ["still there"], {"a": "b"}, "", "\n"):
        assert TOOL.list_problems({f"part-a/{name}": {**good, "why": reason}}) == [f"part-a/{name}: no reason"]
    assert TOOL.list_problems({f"part-a/{name}": {**good, "found": {"kind": True, "alias": 0}}}) == [
        f"part-a/{name}: kind: True is no count",
        f"part-a/{name}: alias: 0 is no count",
    ]
    # a source file has one entry, so its number stands in one place
    assert TOOL.list_problems({f"part-a/{name}": good, f"part-b/{name}": good}) == [
        f"part-b/{name}: {RULE} stands in part-a/{name} as well"
    ]


# --- the merge base with develop --------------------------------------------------------------------------------------


def git(root: Path, *args: str) -> None:
    identity = ("-c", "user.email=guard@example.invalid", "-c", "user.name=guard")
    subprocess.run(["git", "-C", str(root), *identity, *args], check=True, capture_output=True)


def commit(root: Path) -> None:
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", "a state")


def develop(root: Path, files: Mapping[str, str]) -> Path:
    """A repository of `tree` whose HEAD is develop as origin has it."""
    tree(root, files)
    git(root, "init", "-q", "-b", "develop")
    commit(root)
    git(root, "update-ref", "refs/remotes/origin/develop", "HEAD")
    return root


def figures(source: str, places: int, allowed: int, base: int) -> str:
    return (
        f"{source}: {places} places of the shape kind, {allowed} allowed, {base} at the merge base with origin/develop"
    )


def summary(places: int, files: int, parts: str) -> str:
    return f"{TOOL.INHERITED}: {places} in {files} files ({parts})\n"


def brought(source: str, places: int, allowed: int, base: int, part: str = TOOL.NO_PART) -> str:
    """The hint for one file whose places develop brought, and the summary."""
    hint = f"hint: {figures(source, places, allowed, base)}: not added by this branch, still to be repaired\n"
    return hint + summary(places - allowed, 1, f"{part} {places - allowed}")


def test_a_place_the_branch_adds_fails(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    develop(tmp_path, {RULE: HALF})
    entry(tmp_path, kind=1)
    write(tmp_path, {RULE: CODE})
    red = (1, f"{figures(RULE, 2, 1, 1)}:\n" + f"  {RULE}:2: {PLACE}\n" * 2)
    assert check(tmp_path, capsys) == red
    commit(tmp_path)
    assert check(tmp_path, capsys) == red
    # a new file, and a new shape in a file that is listed
    write(tmp_path, {RULE: HALF, "src/agent_hub/new.py": HALF})
    code, output = check(tmp_path, capsys)
    assert (code, output.splitlines()[0]) == (1, f"{figures('src/agent_hub/new.py', 1, 0, 0)}:")
    write(tmp_path, {RULE: HALF + '\n\nREASON = "first_program_only"\n', "src/agent_hub/new.py": ""})
    code, output = check(tmp_path, capsys)
    assert (code, output.splitlines()[0]) == (1, f"{figures(RULE, 1, 0, 0).replace('shape kind', 'shape term')}:")


def grown(what: str) -> str:
    return f"{TOOL.ALLOW_LIST}: {what} at the base: {TOOL.GROWN}\n"


def test_a_place_the_branch_adds_and_lists_fails(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    path = entry(tmp_path, kind=1)
    develop(tmp_path, {RULE: HALF, TOOL.CHECK: ""})
    assert check(tmp_path, capsys) == (0, "")
    write(tmp_path, {RULE: CODE})
    entry(tmp_path, kind=2)
    red = (1, grown(f"{RULE}: kind 2, 1") + grown("all files: kind 2, 1"))
    assert check(tmp_path, capsys) == red
    commit(tmp_path)
    assert check(tmp_path, capsys) == red
    # a new file with an entry of its own
    new = "src/agent_hub/new.py"
    write(tmp_path, {RULE: HALF, new: HALF})
    entry(tmp_path, kind=1)
    other = path.with_name(TOOL.entry_name(new))
    TOOL.write_entry(other, {"source": new, "why": "new", "found": {"kind": 1}})
    assert check(tmp_path, capsys) == (1, grown("all files: kind 2, 1"))
    # a place moved from one listed file to another listed one: the entry of the second one would have to rise
    assert TOOL.growth(
        {"a": {"source": "a", "found": {"kind": 2}}, "b": {"source": "b", "found": {"kind": 1}}},
        {"a": {"source": "a", "found": {"kind": 1}}, "b": {"source": "b", "found": {"kind": 2}}},
    ) == ["b: kind 2, 1 at the base"]
    # a renamed file keeps the places the entry of the old one gives up
    (tmp_path / RULE).unlink()
    path.unlink()
    assert check(tmp_path, capsys) == (0, "")


def test_the_last_entry_takes_the_folder_of_the_list_along(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """Git keeps no empty folder, so two repairs that each delete one of the last two entries end without it."""
    path = entry(tmp_path, kind=1)
    develop(tmp_path, {RULE: HALF, TOOL.CHECK: ""})
    write(tmp_path, {RULE: ""})
    path.unlink()
    shutil.rmtree(tmp_path / TOOL.ALLOW_LIST)
    assert TOOL.load_allow_list(tmp_path) == {}
    assert check(tmp_path, capsys) == (0, "")
    commit(tmp_path)
    git(tmp_path, "update-ref", "refs/remotes/origin/develop", "HEAD")
    assert check(tmp_path, capsys) == (0, "")
    # nothing is allowed from here on
    write(tmp_path, {RULE: HALF})
    entry(tmp_path, kind=1)
    assert check(tmp_path, capsys) == (1, grown("all files: kind 1, 0"))


def test_a_wider_check_may_list_what_the_base_holds_and_nothing_else(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    other = "src/agent_hub/other.py"
    entry(tmp_path, kind=1)
    develop(tmp_path, {RULE: CODE, other: HALF, TOOL.CHECK: "old"})
    entry(tmp_path, kind=2)
    path = tmp_path / TOOL.ALLOW_LIST / "part-a" / TOOL.entry_name(other)
    TOOL.write_entry(path, {"source": other, "why": "found now", "found": {"kind": 1}})
    listed = grown(f"{RULE}: kind 2, 1") + grown("all files: kind 3, 1")
    assert check(tmp_path, capsys) == (1, listed)
    write(tmp_path, {TOOL.CHECK: "finds more"})
    assert check(tmp_path, capsys) == (0, "")
    # a place the branch adds is refused as before, also while the base holds more than is listed
    write(tmp_path, {other: "", "src/agent_hub/new.py": HALF})
    path.unlink()
    new = path.with_name(TOOL.entry_name("src/agent_hub/new.py"))
    TOOL.write_entry(new, {"source": "src/agent_hub/new.py", "why": "new", "found": {"kind": 1}})
    assert check(tmp_path, capsys) == (1, grown("all files: kind 3, 2"))


def test_a_renamed_file_gives_its_places_once(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """Counted under both names, the places of the base would leave room for as many new ones."""
    moved, new = "src/agent_hub/moved.py", "src/agent_hub/new.py"
    folder = tmp_path / TOOL.ALLOW_LIST / "part-a"
    path = entry(tmp_path, kind=2)
    develop(tmp_path, {RULE: CODE, TOOL.CHECK: "old"})
    git(tmp_path, "mv", RULE, moved)
    path.unlink()
    write(tmp_path, {TOOL.CHECK: "finds more"})
    TOOL.write_entry(folder / TOOL.entry_name(moved), {"source": moved, "why": "moved", "found": {"kind": 2}})
    assert check(tmp_path, capsys) == (0, "")
    # two new places beside it, listed: with the entry of the old name at the base, and without one
    write(tmp_path, {new: CODE})
    TOOL.write_entry(folder / TOOL.entry_name(new), {"source": new, "why": "new", "found": {"kind": 2}})
    assert check(tmp_path, capsys) == (1, grown("all files: kind 4, 2"))
    counts = {"b": {"kind": 2}, "c": {"kind": 2}}
    entries = {name: {"source": name, "found": places} for name, places in counts.items()}
    base = TOOL.Base({"b": TOOL.Counter(kind=2)}, {"a": "b"})
    assert TOOL.growth({}, entries, base) == ["all files: kind 4, 2 at the base"]
    # the places of the base are those of the new name alone
    there = TOOL.read_base(tmp_path, TOOL.load_registry(tmp_path), "HEAD")
    assert (there.counts, there.renamed) == ({moved: {"kind": 2}}, {RULE: moved})


def test_the_base_is_read_once(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    develop(tmp_path, {RULE: CODE, TOOL.CHECK: "old"})
    write(tmp_path, {TOOL.CHECK: "finds more"})
    reads: list[str] = []
    read = TOOL.read_base

    def counted(root: Path, registry: object, base: str, *further: object) -> object:
        reads.append(base)
        return read(root, registry, base, *further)

    monkeypatch.setattr(TOOL, "read_base", counted)
    assert check(tmp_path, capsys) == (0, brought(RULE, 2, 0, 2))
    assert len(reads) == 1


CHANGES: dict[str, dict[str, str | None]] = {
    "nothing": {},
    "a constant becomes a kind": {"src/agent_hub/names.py": "KEY = 'openai_subscription'\nPART = 'x'\n"},
    "a constant becomes none": {"src/agent_hub/names.py": "KEY = 'plain'\nPART = 'x'\n"},
    "a constant is bound again": {"src/agent_hub/names.py": "KEY = 'claude_subscription'\nKEY = other()\n"},
    "a constant in between": {"src/agent_hub/between.py": "from agent_hub.names import PART as KEY\n"},
    "an imported file goes": {"src/agent_hub/names.py": None, "web/src/names.ts": None},
    "a constant of a script": {"web/src/names.ts": "export const KEY = 'openai_subscription';\n"},
    "a constant of a script becomes none": {"web/src/names.ts": "export const KEY = 'plain';\n"},
    "a module becomes a package": {
        "src/agent_hub/names.py": None,
        "src/agent_hub/names/__init__.py": "KEY = 'openai_subscription'\nPART = 'claude'\n",
    },
    "the file itself": {"src/agent_hub/use.py": "from agent_hub.between import KEY\nprint(KEY, KEY, KEY)\n"},
}
"""What a branch does to `SHARED`; None deletes a file."""
SHARED = {
    "src/agent_hub/names.py": "KEY = 'claude_subscription'\nPART = 'claude'\n",
    "src/agent_hub/between.py": "from agent_hub.names import KEY\n",
    "src/agent_hub/use.py": "from agent_hub.between import KEY\n\nsame = [kind == KEY for kind in 'ab']\n",
    "src/agent_hub/joined.py": "from agent_hub import names\n\nprint(f'{names.PART}_subscription', names.KEY)\n",
    "src/agent_hub/other.py": "print('claude_subscription')\n",
    "web/src/names.ts": "export const KEY = 'claude_subscription';\n",
    "web/src/use.ts": "import { KEY } from './names';\nexport const same = (kind: string) => kind === KEY;\n",
}


@pytest.mark.parametrize("turned", [False, True], ids=["there", "back"])
@pytest.mark.parametrize("change", CHANGES)
def test_the_short_reading_of_the_base_finds_what_the_full_one_finds(change: str, turned: bool) -> None:
    """The base is scanned with the sources of the branch that are the same there, and only the Python files asked for
    are judged. A constant that an unchanged file imports has the value of the base, not that of the branch."""
    registry = TOOL.Registry((FIRST, SECOND))
    changed = {**SHARED, **CHANGES[change]}
    branch, base = {name: text for name, text in changed.items() if text is not None}, SHARED
    if turned:
        branch, base = base, branch
    read = TOOL.Read(branch)
    TOOL.scan(registry, branch, read)
    full = TOOL.scan(registry, base)
    assert TOOL.scan(registry, base, read.again(base)) == full
    for source in base:
        short = TOOL.scan(registry, base, read.again(base), {source})
        assert short == [place for place in full if place.source == source or not place.source.endswith(".py")]
    kept = read.again(base)
    assert not [name for name in kept.modules if f"src/{name.replace('.', '/')}.py" in CHANGES[change]]
    assert not kept.pages.keys() & CHANGES[change].keys()


IN_PROCESSES = """
import importlib.util, os, pathlib, struct, sys
spec = importlib.util.spec_from_file_location("tool", sys.argv[1])
tool = sys.modules["tool"] = importlib.util.module_from_spec(spec)
spec.loader.exec_module(tool)
me, run = os.getpid(), tool.PythonScan.run
def breaks(scan):
    if os.getpid() != me and scan.source == sys.argv[4]:
        raise ValueError("this copy breaks")
    return run(scan)
tool.PythonScan.run = breaks
def half(pipe, answer):
    os.write(pipe.fileno(), struct.pack("!i", 1000) + b"half")
    os._exit(1)
if sys.argv[4] == "half":
    tool.Connection.send = half
sys.exit(tool.main(["--all"], pathlib.Path(sys.argv[2]), processes=int(sys.argv[3])))
"""
"""Every place of a tree, found with a number of processes of which the one that judges the file named last breaks,
or with `half` every one while it sends its answer. It runs as a program of its own: a test run has threads, and a copy
of a process with threads may hang."""


@pytest.mark.parametrize(
    "broken", ["", "src/agent_hub/many_7.py", "half"], ids=["whole", "a-process-breaks", "within-its-answer"]
)
def test_several_processes_find_what_one_finds(tmp_path: Path, broken: str) -> None:
    """The same places in the same order, also when a process breaks: the one that started it judges its files."""
    many = {
        f"src/agent_hub/many_{number}.py": "from agent_hub.between import KEY\n\nprint('claude_subscription', KEY)\n"
        for number in range(TOOL.MANY)
    }
    tree(tmp_path, {**SHARED, **many})
    outputs = []
    for processes in (1, 3):
        call = [sys.executable, "-c", IN_PROCESSES, str(SCRIPT), str(tmp_path), str(processes), broken]
        done = subprocess.run(call, check=False, capture_output=True, text=True, timeout=60)
        assert (done.returncode, done.stderr) == (0, "")
        outputs.append(done.stdout)
    assert outputs[0] == outputs[1]
    assert outputs[0].count("src/agent_hub/many_7.py:3: ") == 2


def test_the_short_ways_through_a_tree_give_what_python_gives() -> None:
    parsed = TOOL.ast.parse(SCRIPT.read_text(encoding="utf-8"))
    assert TOOL.all_of(parsed) == list(TOOL.ast.walk(parsed))
    assert all(TOOL.parts_of(node) == list(TOOL.ast.iter_child_nodes(node)) for node in TOOL.ast.walk(parsed))


def test_a_constant_changed_in_an_imported_file_counts_as_added(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The file that uses the constant is the same in the branch and the base, and holds a place in the branch alone."""
    use, names = "src/agent_hub/use.py", "src/agent_hub/names.py"
    code = "from agent_hub.names import KEY\n\nprint(KEY)\n"
    develop(tmp_path, {use: code, names: "KEY = 'plain'\n"})
    assert check(tmp_path, capsys) == (0, "")
    write(tmp_path, {names: "KEY = 'claude_subscription'\n"})
    status, output = check(tmp_path, capsys)
    assert status == 1
    assert f"{use}: 1 places of the shape alias, 0 allowed, 0 at the merge base" in output
    commit(tmp_path)
    git(tmp_path, "update-ref", "refs/remotes/origin/develop", "HEAD")
    assert check(tmp_path, capsys)[0] == 0


def test_only_the_remote_tracking_reference_is_the_base(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """Git takes a tag and a branch named `origin/develop` before the remote-tracking reference."""
    develop(tmp_path, {RULE: HALF})
    entry(tmp_path, kind=1)
    write(tmp_path, {RULE: CODE})
    commit(tmp_path)
    git(tmp_path, "tag", "origin/develop")
    git(tmp_path, "branch", "origin/develop")
    code, output = check(tmp_path, capsys)
    assert (code, output.splitlines()[0]) == (1, f"{figures(RULE, 2, 1, 1)}:")
    git(tmp_path, "update-ref", "-d", "refs/remotes/origin/develop")
    assert check(tmp_path, capsys)[1].startswith(BASELESS)


def test_a_listing_that_fails_is_no_empty_one(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A clone without trees fetches them for a listing: without them the base is unknown, not without a check."""
    entry(tmp_path / "origin", kind=1)
    origin = develop(tmp_path / "origin", {RULE: HALF, TOOL.CHECK: ""})
    git(origin, "config", "uploadpack.allowFilter", "true")
    git(origin, "checkout", "-q", "-b", "change")
    write(origin, {RULE: CODE})
    entry(origin, kind=2)
    commit(origin)
    clone = tmp_path / "clone"
    git(tmp_path, "clone", "-q", "--filter=tree:0", "--branch", "change", origin.as_uri(), str(clone))
    git(clone, "remote", "set-url", "origin", (tmp_path / "gone").as_uri())
    code, output = check(clone, capsys)
    assert output.startswith("listing the files of the merge base failed after 3 attempts (exit 128: ")
    assert (code, output.endswith(alone(""))) == (0, True)
    git(clone, "remote", "set-url", "origin", origin.as_uri())
    git(clone, "config", "remote.origin.uploadpack", "sleep 30; git-upload-pack")
    with monkeypatch.context() as patch:
        patch.setattr(TOOL, "FETCH_SECONDS", 0.5)
        started = time.monotonic()
        reason = alone("listing the files of the merge base took longer than 0.5 s in the last of 3 attempts")
        assert check(clone, capsys) == (0, reason)
        assert time.monotonic() - started < 10
    git(clone, "config", "--unset", "remote.origin.uploadpack")
    assert check(clone, capsys) == (1, grown(f"{RULE}: kind 2, 1") + grown("all files: kind 2, 1"))
    # a listing that works and is empty: this base has no check yet
    assert TOOL.blobs(origin, "develop", "nowhere") == {}
    git(origin, "rm", "-q", "--cached", TOOL.CHECK)
    git(origin, "commit", "-q", "-m", "no check")
    assert TOOL.raised(origin, "HEAD", TOOL.load_allow_list(origin)) == []


def test_a_list_whose_base_cannot_be_read_decides_alone(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    entry(tmp_path / "origin", kind=1)
    origin = develop(tmp_path / "origin", {RULE: HALF, TOOL.CHECK: ""})
    git(origin, "config", "uploadpack.allowFilter", "true")
    git(origin, "checkout", "-q", "-b", "change")
    write(origin, {RULE: CODE})
    entry(origin, kind=2)
    commit(origin)
    clone = tmp_path / "clone"
    git(tmp_path, "clone", "-q", "--depth", "1", "--branch", "change", origin.as_uri(), str(clone))
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    assert TOOL.merge_base(clone)
    git(clone, "remote", "set-url", "origin", (tmp_path / "gone").as_uri())
    code, output = check(clone, capsys)
    assert (code, output.startswith(UNREAD), output.endswith(alone(""))) == (0, True, True)
    git(clone, "remote", "set-url", "origin", origin.as_uri())
    assert check(clone, capsys) == (1, grown(f"{RULE}: kind 2, 1") + grown("all files: kind 2, 1"))


def test_a_place_develop_brought_is_a_hint(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """Two pull requests that pass one by one never turn develop or the branch of somebody else red together."""
    develop(tmp_path, {RULE: CODE})
    hint = brought(RULE, 2, 0, 2)
    assert check(tmp_path, capsys) == (0, hint)
    entry(tmp_path, kind=1)
    commit(tmp_path)
    assert check(tmp_path, capsys) == (0, brought(RULE, 2, 1, 2, "part-a"))
    # one more of the branch beside those develop brought
    write(tmp_path, {RULE: CODE + "\n\n" + HALF.replace("use", "other")})
    code, output = check(tmp_path, capsys)
    assert (code, output.splitlines()[0]) == (1, f"{figures(RULE, 3, 1, 2)}:")
    # the summary counts what develop brought by part, and not what the branch adds
    write(tmp_path, {"src/agent_hub/new.py": HALF})
    assert check(tmp_path, capsys)[1].endswith(summary(1, 1, "part-a 1"))
    git(tmp_path, "add", "-A")
    git(tmp_path, "commit", "-q", "-m", "develop goes on")
    git(tmp_path, "update-ref", "refs/remotes/origin/develop", "HEAD")
    code, output = check(tmp_path, capsys)
    assert (code, output.splitlines()[-1]) == (0, summary(3, 2, f"part-a 2, {TOOL.NO_PART} 1").strip())


def test_a_renamed_file_keeps_the_places_of_the_base(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    develop(tmp_path, {RULE: CODE, "src/agent_hub/plain.py": "PLAIN = [\n    1,\n    2,\n    3,\n]\n"})
    moved = "src/agent_hub/moved.py"
    git(tmp_path, "mv", RULE, moved)
    git(tmp_path, "mv", "src/agent_hub/plain.py", "src/agent_hub/other.py")
    assert check(tmp_path, capsys) == (0, brought(moved, 2, 0, 2))
    write(tmp_path, {moved: CODE + "\n\n" + HALF.replace("use", "other")})
    code, output = check(tmp_path, capsys)
    assert (code, output.splitlines()[0]) == (1, f"{figures(moved, 3, 0, 2)}:")


def test_a_kind_the_branch_registers_makes_the_lists_without_it_its_own(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code = 'FAMILIES = ("claude", "openai")\n\n\ndef use(family: str) -> bool:\n    return family in FAMILIES\n'
    develop(tmp_path, {RULE: code})
    assert check(tmp_path, capsys) == (0, "")
    tree(tmp_path, {}, FIRST, SECOND, THIRD)
    result, output = check(tmp_path, capsys)
    assert result == 1
    assert output.startswith(f"{RULE}: 1 places of the shape provider, 0 allowed, 0 at the merge base")
    # a base from before the registry is read with the one of the branch
    git(tmp_path, "rm", "-q", "--cached", TOOL.REGISTRY)
    git(tmp_path, "commit", "-q", "-m", "no registry")
    git(tmp_path, "update-ref", "refs/remotes/origin/develop", "HEAD")
    result, output = check(tmp_path, capsys)
    assert (result, output.count("hint: ")) == (0, 1)


def test_a_shallow_checkout_fetches_the_base_only_in_ci(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    origin = develop(tmp_path / "origin", {RULE: CODE})
    git(origin, "config", "uploadpack.allowFilter", "true")
    git(origin, "checkout", "-q", "-b", "change")
    write(origin, {RULE: CODE + "\n\nOTHER = 1\n"})
    commit(origin)
    clone = tmp_path / "clone"
    git(tmp_path, "clone", "-q", "--depth", "1", "--branch", "change", origin.as_uri(), str(clone))
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
    code, output = check(clone, capsys)
    assert (code, output.startswith(BASELESS)) == (1, True)
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    gone = (tmp_path / "gone").as_uri()
    git(clone, "remote", "set-url", "origin", gone)
    code, output = check(clone, capsys)
    assert (code, output.startswith("the fetch of origin/develop failed after 3 attempts (exit 128: ")) == (1, True)
    git(clone, "remote", "set-url", "origin", origin.as_uri())
    assert TOOL.merge_base(clone)
    # the history came without file contents: they are fetched next, and without them there is no base to compare with
    git(clone, "remote", "set-url", "origin", gone)
    code, output = check(clone, capsys)
    assert (code, output.startswith(UNREAD)) == (1, True)
    git(clone, "remote", "set-url", "origin", origin.as_uri())
    assert check(clone, capsys) == (0, brought(RULE, 2, 0, 2))
    # a complete history that knows no develop is fetched as well
    git(clone, "update-ref", "-d", "refs/remotes/origin/develop")
    assert TOOL.merge_base(clone)


def test_a_fetch_that_takes_too_long_leaves_the_list_alone_to_decide(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    origin = develop(tmp_path / "origin", {RULE: CODE})
    git(origin, "config", "uploadpack.allowFilter", "true")
    git(origin, "commit", "-q", "--allow-empty", "-m", "another state")
    clone = tmp_path / "clone"
    git(tmp_path, "clone", "-q", "--depth", "1", origin.as_uri(), str(clone))
    git(clone, "update-ref", "-d", "refs/remotes/origin/develop")
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    git(clone, "config", "remote.origin.uploadpack", "sleep 30; git-upload-pack")
    with monkeypatch.context() as patch:
        patch.setattr(TOOL, "FETCH_SECONDS", 0.2)
        started = time.monotonic()
        code, output = check(clone, capsys)
        reason = alone("the fetch of origin/develop took longer than 0.2 s in the last of 3 attempts")
        assert (code, output.startswith(reason)) == (1, True)
        assert time.monotonic() - started < 10
    # the ended fetch left no lock behind, so the next one works
    git(clone, "config", "--unset", "remote.origin.uploadpack")
    assert check(clone, capsys) == (0, brought(RULE, 2, 0, 2))


def test_a_comparison_of_renamed_files_that_takes_too_long_is_ended(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The picture is no file this script reads, so its old contents are absent until git compares it with the new."""
    lines = [f"<path d='M{line} 0' />\n" for line in range(40)]
    old, new = "web/src/old.svg", "web/src/new.svg"
    origin = develop(tmp_path / "origin", {RULE: CODE, old: "".join(lines)})
    git(origin, "config", "uploadpack.allowFilter", "true")
    git(origin, "checkout", "-q", "-b", "change")
    git(origin, "mv", old, new)
    write(origin, {new: "".join(lines[1:])})
    commit(origin)
    clone = tmp_path / "clone"
    git(tmp_path, "clone", "-q", "--filter=blob:none", "--branch", "change", origin.as_uri(), str(clone))
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
    git(clone, "config", "remote.origin.uploadpack", "sleep 30; git-upload-pack")
    with monkeypatch.context() as patch:
        patch.setattr(TOOL, "FETCH_SECONDS", 0.5)
        started = time.monotonic()
        code, output = check(clone, capsys)
        reason = alone("the comparison of renamed files took longer than 0.5 s in the last of 3 attempts")
        assert (code, output.startswith(reason)) == (1, True)
        assert time.monotonic() - started < 10
    git(clone, "config", "--unset", "remote.origin.uploadpack")
    assert check(clone, capsys) == (0, brought(RULE, 2, 0, 2))


# --- a third provider -------------------------------------------------------------------------------------------------


def test_a_third_provider_in_the_registry_is_covered_without_further_work(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    code = f"""
ALL = {BOTH}
FAMILIES = ("claude", "openai")


def use(kind: str, family: str) -> bool:
    return kind in ALL or family in FAMILIES
"""
    complete = ["ALL | kind | claude_subscription", "ALL | kind | openai_subscription"]
    assert python(tmp_path, code) == complete
    # what was complete for two kinds leaves the third out: every use is a finding now, and so is the new name
    tree(tmp_path, {RULE: code + '\n\nNEW = "made_up_subscription"\n'}, FIRST, SECOND, THIRD)
    assert found(tmp_path) == [
        *(f"{RULE}: {key}" for key in complete),
        f"{RULE}: use | alias | ALL",
        f"{RULE}: use | provider | claude,openai",
        f"{RULE}: NEW | kind | made_up_subscription",
    ]
    assert TOOL.registry_problems(tmp_path) == []
    # the parametrised suites run for it, as an expected failure where one kind alone works today
    kinds = kind_cases.registered(tmp_path)
    assert kinds == (FIRST["kind"], SECOND["kind"], THIRD["kind"])
    assert [case.values for case in kind_cases.cases(kinds=kinds)] == [(kind,) for kind in kinds]
    broken = kind_cases.cases(works=FIRST["kind"], because="part A: not repaired", kinds=kinds)
    assert [[mark.name for mark in case.marks] for case in broken] == [[], ["xfail"], ["xfail"]]
    # the hub and the runner serve it
    for reader in (agent_hub.subscription_kinds, agent_runner.subscription_kinds):
        package = reader.__name__.partition(".")[0]
        with monkeypatch.context() as patch:
            patch.setattr("importlib.resources.files", {package: tmp_path / "src" / package}.__getitem__)
            assert [entry.kind for entry in reader.load()] == list(kinds)


def test_an_expected_failure_is_the_one_outcome_the_test_names() -> None:
    kind_cases.outcome(200, 200, apart=400)
    with pytest.raises(kind_cases.StillApartError, match="400 and not 200"):
        kind_cases.outcome(400, 200, apart=400)
    # any other outcome is an ordinary failure, which the expected failure does not cover
    with pytest.raises(AssertionError):
        kind_cases.outcome(500, 200, apart=400)
    assert not issubclass(kind_cases.StillApartError, AssertionError)


def test_an_exception_of_a_parametrised_test_names_who_repairs_it(tmp_path: Path) -> None:
    mark = kind_cases.each_kind(works=FIRST["kind"], because="part B: one login only").mark
    argument, cases = mark.args
    assert (mark.name, argument) == ("parametrize", "subscription_kind")
    [xfail] = cases[1].marks
    assert xfail.kwargs == {
        "strict": True,
        "raises": kind_cases.StillApartError,
        "reason": "part B: one login only",
    }
    assert [case.id for case in kind_cases.each_kind().mark.args[1]] == list(kind_cases.KINDS)
    for works, because in ((None, "part A: x"), (FIRST["kind"], ""), (FIRST["kind"], "later")):
        with pytest.raises(ValueError, match="who repairs it"):
            kind_cases.cases(works=works, because=because)
    with pytest.raises(ValueError, match="no registered kind"):
        kind_cases.cases(works="made_up_subscription", because="part A: x")
    source = kind_cases.ROOT / "contracts/fixtures/credentials" / FIRST["kind"]
    shutil.copytree(source, tmp_path / "contracts/fixtures/credentials/made_up_subscription")
    assert kind_cases.body_of("made_up_subscription", root=tmp_path) == kind_cases.body_of(FIRST["kind"])


# --- the repeats of a git command that may fetch ----------------------------------------------------------------------


@pytest.fixture(autouse=True)
def no_pauses(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every test of this module repeats a git command without the pauses of `FETCH_PAUSES`, with no repeat spent."""
    monkeypatch.setattr(TOOL, "FETCH_PAUSES", (0.0, 0.0))
    monkeypatch.setattr(TOOL, "REPEATS", TOOL.Repeats())


def shallow_change(root: Path) -> Path:
    """The shallow clone of the branch `change` of a new origin, as GitHub Actions checks it out, without develop: the
    branch adds a line to a file in which develop has two places."""
    origin = develop(root / "origin", {RULE: CODE})
    git(origin, "config", "uploadpack.allowFilter", "true")
    git(origin, "checkout", "-q", "-b", "change")
    write(origin, {RULE: CODE + "\n\nOTHER = 1\n"})
    commit(origin)
    clone = root / "clone"
    git(root, "clone", "-q", "--depth", "1", "--branch", "change", origin.as_uri(), str(clone))
    return clone


def flaky(clone: Path, failures: int, *, hang: bool = False) -> Path:
    """Let the first `failures` connections of `clone` to its origin break with a word on git's error output, or hang
    with `hang`; the file returned counts the connections."""
    counter = clone.parent / "connections"
    counter.write_text("0", encoding="utf-8")
    broken = "sleep 30" if hang else 'echo "flaky connection $n" >&2; exit 1'
    counting = f'n=$(cat "{counter}"); echo $((n + 1)) > "{counter}"'
    command = f'{counting}; if [ "$n" -lt {failures} ]; then {broken}; fi; git-upload-pack'
    git(clone, "config", "remote.origin.uploadpack", command)
    return counter


def connections(counter: Path) -> int:
    return int(counter.read_text(encoding="utf-8"))


COMPARED = brought(RULE, 2, 0, 2)
"""The output of `shallow_change` compared with its merge base."""


def test_a_fetch_that_fails_once_is_repeated_and_the_merge_base_decides(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    clone = shallow_change(tmp_path)
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    counter = flaky(clone, 1)
    assert check(clone, capsys) == (0, COMPARED)
    assert connections(counter) >= 2


def test_a_fetch_that_always_fails_names_what_git_said(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    clone = shallow_change(tmp_path)
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    counter = flaky(clone, 99)
    code, output = check(clone, capsys)
    reason, _, rest = output.partition("\n")
    assert (code, connections(counter)) == (1, 3)
    assert reason.startswith("the fetch of origin/develop failed after 3 attempts (exit 128: ")
    # the words of the last attempt, on one line
    assert ("flaky connection 2" in reason, "flaky connection 1" in reason) == (True, False)
    assert reason.endswith(": compared with the allow-list alone")
    assert rest.startswith(f"{RULE}: 2 places of the shape kind, 0 allowed:")
    # without room for a repeat in `REPEAT_SECONDS` the first failure decides
    counter = flaky(clone, 99)
    monkeypatch.setattr(TOOL, "REPEAT_SECONDS", 1.0)
    code, output = check(clone, capsys)
    reason = output.splitlines()[0]
    assert (code, connections(counter)) == (1, 1)
    assert reason.startswith("the fetch of origin/develop failed after 1 attempt (exit 128: ")
    assert reason.endswith("), no time left for a repeat: compared with the allow-list alone")
    assert "flaky connection 0" in reason


def test_a_fetch_that_hangs_once_is_ended_and_repeated(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    clone = shallow_change(tmp_path)
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    counter = flaky(clone, 1, hang=True)
    monkeypatch.setattr(TOOL, "FETCH_SECONDS", 3.0)
    started = time.monotonic()
    # the ended attempt left no lock behind, so the next one works
    assert check(clone, capsys) == (0, COMPARED)
    assert time.monotonic() - started < 20
    assert connections(counter) >= 2


def unshallowed(root: Path, monkeypatch: pytest.MonkeyPatch, *brought: str) -> list[bool]:
    """For each attempt of the fetch of develop into `shallow_change` whether it passed `--unshallow`, when the first
    makes the clone complete, fetches `brought` and still fails."""
    clone = shallow_change(root)
    real = TOOL.attempted
    unshallow: list[bool] = []

    def attempted(where: Path, args: tuple[str, ...], stdin: bytes) -> tuple[bytes | None, str]:
        unshallow.append("--unshallow" in args)
        if len(unshallow) == 1:
            git(clone, "fetch", "-q", "--unshallow", "origin", *brought)
            return None, "exit 128: fatal: the remote end hung up unexpectedly"
        done: tuple[bytes | None, str] = real(where, args, stdin)
        return done

    with monkeypatch.context() as patch:
        patch.setenv("GITHUB_ACTIONS", "true")
        patch.setattr(TOOL, "attempted", attempted)
        assert TOOL.merge_base(clone)
    return unshallow


def test_a_repeat_reads_again_whether_the_clone_is_shallow_and_has_the_merge_base(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # `--unshallow` on the complete clone would fail
    assert unshallowed(tmp_path / "history", monkeypatch) == [True, False]
    # with develop there no repeat is needed
    develop_ref = "+refs/heads/develop:refs/remotes/origin/develop"
    assert unshallowed(tmp_path / "develop", monkeypatch, develop_ref) == [True]


def test_the_fetch_of_the_files_of_the_merge_base_is_repeated(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    clone = shallow_change(tmp_path)
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    assert TOOL.merge_base(clone)
    # the history is there, the contents of the merge base are not
    counter = flaky(clone, 99)
    code, output = check(clone, capsys)
    assert (code, output.startswith(UNREAD), connections(counter)) == (1, True, 3)
    assert "flaky connection 2" in output.splitlines()[0]
    counter = flaky(clone, 1)
    assert (check(clone, capsys), connections(counter)) == ((0, COMPARED), 2)


def test_a_command_of_one_attempt_names_its_count_as_well(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """`cat-file --batch` runs once: its reason says so, after a failure and after a timeout."""
    reading = ("reading the files of the merge base", "cat-file", "--batch")
    with pytest.raises(TOOL.NoBaseError) as failed:
        TOOL.limited(tmp_path, *reading)  # no repository
    assert str(failed.value).startswith(f"{reading[0]} failed after 1 attempt (exit 128: fatal: not a git repository")
    monkeypatch.setattr(TOOL, "attempted", lambda *_: (None, ""))
    with pytest.raises(TOOL.NoBaseError) as failed:
        TOOL.limited(tmp_path, *reading)
    assert str(failed.value) == f"{reading[0]} took longer than 60 s in its only attempt"


def test_what_git_said_is_one_bounded_line_without_a_password() -> None:
    error = b"fatal: unable to access 'https://user:secret@host.invalid/a.git/':\n  error: 403\n"
    said = "exit 128: fatal: unable to access 'https://host.invalid/a.git/': error: 403"
    assert TOOL.git_said(128, error) == said
    assert TOOL.git_said(1, b"") == "exit 1"
    bounded = TOOL.git_said(128, b"remote: https://token:secret@example.invalid/ " + b"word " * 200 + b"the end")
    assert (bounded.startswith("exit 128: ..."), bounded.endswith("word the end")) == (True, True)
    assert len(bounded) == len("exit 128: ...") + TOOL.STDERR_CHARS
    # the password goes before the text is cut, so no part of it is left
    assert "secret" not in TOOL.git_said(128, b"x " * 400 + b"see https://user:secret@example.invalid")
