"""ADR-3383: one registry names the subscription kinds, and `scripts/subscription_kinds.py` finds every place that
treats one of them apart from the others.

`make platform-lint` runs the script on the repository; this suite tests the script on trees of its own: each shape it
finds and each it leaves alone, the allow-list, which a repair never breaks, and that a made-up third provider in the
registry is covered by the scan, by the readers of the hub and the runner and by the parametrised suites without any
further change. The tree is a repository of two files where nothing else is needed.
"""

from __future__ import annotations

import importlib.util
import json
import runpy
import shutil
import subprocess
import sys
import time
from collections.abc import Mapping
from importlib import resources
from pathlib import Path
from types import ModuleType

import pytest

import agent_hub.subscription_kinds
import agent_runner.subscription_kinds
from tests.platform import kind_cases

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
}
SECOND = {
    "kind": "openai_subscription",
    "family": "openai",
    "program": "codex-app-server",
    "agent": "codex",
    "api_key_kind": "openai_api_key",
    "name": "OpenAI",
}
THIRD = {
    "kind": "made_up_subscription",
    "family": "madeup",
    "program": "made-up-server",
    "agent": "made-up",
    "api_key_kind": "made_up_api_key",
    "name": "Made up",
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
    fields = "kind, family, program, agent, api_key_kind, name"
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
    schema = '{"enum": ["claude_subscription"]}'
    tree(
        tmp_path,
        {
            "contracts/api/a.json": schema,
            "contracts/api/b.json": schema.replace("claude", "openai"),
            "src/agent_runner/operations/a.json": schema,
            "src/agent_hub/db/migrations/1_a.sql": "SELECT 'claude_subscription'",
            "src/agent_hub/runner_raises/PR-1.json": schema.replace("enum", "reason"),
            "src/agent_hub/made.py": '"""Generated by a tool, do not edit."""\nKIND = "claude_subscription"\n',
            "src/agent_hub/notes.txt": "claude_subscription",
            "src/agent_doubles/model.py": 'KIND = "claude_subscription"\n',
            TOOL.TWIN: "export const KIND = 'claude_subscription';\n",
        },
    )
    assert found(tmp_path) == []
    # a JSON file that is no copy is scanned, also when it is as long as a contract
    write(tmp_path, {"src/agent_hub/own.json": schema.replace("enum", "enun")})
    assert found(tmp_path) == ["src/agent_hub/own.json: enun | kind | claude_subscription"]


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
        "other | built | _subscription",
        "REFUSED | term | first_program",
        "REFUSED | text | second agent program",
    ]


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
        "Body | value | claude",
        "Body | value | openai",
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
export const open = { a: 1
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
    # an open brace and a file that ends early are read as well
    assert script(tmp_path, "} const x = { claude: 1") == []
    assert script(tmp_path, "type X = 'claude' |") == []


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


INHERITED = ": not added by this branch, still to be repaired\n"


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
    return f"{TOOL.ALLOW_LIST}: {what} at the base: a new place is repaired and never listed\n"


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
    # a renamed file keeps the places the entry of the old one gives up
    (tmp_path / RULE).unlink()
    path.unlink()
    assert check(tmp_path, capsys) == (0, "")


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
    hint = f"hint: {figures(RULE, 2, 0, 2)}{INHERITED}"
    assert check(tmp_path, capsys) == (0, hint)
    entry(tmp_path, kind=1)
    commit(tmp_path)
    assert check(tmp_path, capsys) == (0, f"hint: {figures(RULE, 2, 1, 2)}{INHERITED}")
    # one more of the branch beside those develop brought
    write(tmp_path, {RULE: CODE + "\n\n" + HALF.replace("use", "other")})
    code, output = check(tmp_path, capsys)
    assert (code, output.splitlines()[0]) == (1, f"{figures(RULE, 3, 1, 2)}:")


def test_a_renamed_file_keeps_the_places_of_the_base(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    develop(tmp_path, {RULE: CODE, "src/agent_hub/plain.py": "PLAIN = [\n    1,\n    2,\n    3,\n]\n"})
    moved = "src/agent_hub/moved.py"
    git(tmp_path, "mv", RULE, moved)
    git(tmp_path, "mv", "src/agent_hub/plain.py", "src/agent_hub/other.py")
    assert check(tmp_path, capsys) == (0, f"hint: {figures(moved, 2, 0, 2)}{INHERITED}")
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
    assert check(clone, capsys) == (0, f"hint: {figures(RULE, 2, 0, 2)}{INHERITED}")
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
    assert check(clone, capsys) == (0, f"hint: {figures(RULE, 2, 0, 2)}{INHERITED}")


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
    assert check(clone, capsys) == (0, f"hint: {figures(RULE, 2, 0, 2)}{INHERITED}")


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


COMPARED = f"hint: {figures(RULE, 2, 0, 2)}{INHERITED}"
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
    assert reason.startswith("the fetch of origin/develop failed (exit 128: ")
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
