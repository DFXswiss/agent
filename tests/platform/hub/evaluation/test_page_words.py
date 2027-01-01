"""The words of the stored decision's blockers on the page of a pull request (`web/src/core/records/model.ts`, English
and German) against the codes the hub can write into `hub.core_pull_decision.blockers`, read from the hub's source of
truth, so a code the hub adds is never shown without words.

- The rules: `engine.failing` names codes of rules only, and every rule is built with its entry of `assess.SOURCES`
  (`assess._rule`), so its keys are all of them.
- The gates and failures of `decide`: every word its module names as a constant and every word its functions that build
  the blockers spell out or name, also one of another module (`engine.CRITERIA`), but the ones listed in `NO_BLOCKERS`.
  A new word there fails until it has words or is listed.
- The page's two lists: `AUTO_MERGE_BLOCKERS`, said in the words of auto-merge, may hold only codes of auto-merge's own
  conditions (`conditions.CHECKS`, the predicates the assessment uses), and never one `decide` also gives another
  meaning; `DECISION_BLOCKERS` holds the others, with words of their own.
- The holds outside the core repositories that are no rule of the assessment (`OUTSIDE_HOLDS`) have words too.
"""

from __future__ import annotations

import ast
import json
import re
from pathlib import Path

from agent_hub import features
from agent_hub.automerge import conditions
from agent_hub.evaluation import decide
from agent_hub.mergepolicy import assess, contract, engine, tree
from agent_hub.records import outside_merge, outside_read

ROOT = Path(__file__).resolve().parents[4]
WEB = ROOT / "web" / "src" / "core"
MODEL = WEB / "records" / "model.ts"
LANGUAGES = ("en", "de")
WORD = re.compile(r"[a-z][a-z0-9_]*")
BUILDERS = ("gates", "decision_of", "decided")
"""The functions of `decide` that put the blockers of a decision together."""
SWITCHES = (features.MERGE_EXECUTOR, features.MERGE_CRITERIA_HUB, features.FINDING_CLASSES, features.RECORDS_DECIDE)
NO_BLOCKERS = frozenset(
    (
        *contract.VERDICTS,
        *SWITCHES,
        decide.ENDED,
        decide.SUPERSEDED,
        decide.AGED,
        decide.ORIGIN,
        tree.HOLD,
        "facts",
        "merge_method",
        "from_owner",
        "open",
        "shown",
        "branches",
        "refreshing",
    )
)
"""Words of `decide` that are no blocker of its own: verdicts, switches, outcomes, the count of aged views, the origin,
the key of the condition that holds the pull request (`tree.HOLD`), the provenance keys `merge_method` and `from_owner`
(the merge owner's exemption, ADR-695, addendum of 2026-12-29), the state of a pull request, the names `shown` and
`branches` of the page's outcomes in the log (`decide._for_page`) and the flag `refreshing` of the view; `facts` is a
rule of `assess.SOURCES`."""


def _value(node: ast.AST) -> object:
    """What a literal, a name of `decide` or a name of a module it imports (`engine.CRITERIA`) stands for."""
    if isinstance(node, ast.Constant):
        return node.value
    if isinstance(node, ast.Name):
        return getattr(decide, node.id, None)
    if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name):
        return getattr(getattr(decide, node.value.id, None), node.attr, None)
    return None


def _decide_words() -> set[str]:
    """The words of `decide` (docstrings are no single word): the values of its module's constants and every word
    `BUILDERS` spell out or name."""
    nodes: list[ast.AST] = []
    for node in ast.parse(Path(decide.__file__).read_text(encoding="utf-8")).body:
        if isinstance(node, ast.Assign):
            nodes.extend(node.targets)
        elif isinstance(node, ast.FunctionDef) and node.name in BUILDERS:
            nodes.extend(ast.walk(node))
    return {value for node in nodes if isinstance(value := _value(node), str) and WORD.fullmatch(value)}


def _hub_codes() -> set[str]:
    return set(assess.SOURCES) | set(decide.GATES) | (_decide_words() - NO_BLOCKERS)


def _listed(name: str) -> list[str]:
    found = re.search(rf"export const {name} = \[([^\]]*)\]", MODEL.read_text(encoding="utf-8"))
    assert found is not None
    return re.findall(r"'([^']*)'", found.group(1))


def _texts(area: str, language: str) -> dict[str, str]:
    texts: dict[str, str] = json.loads((WEB / "i18n" / "lazy" / f"{area}.{language}.json").read_text(encoding="utf-8"))
    return texts


def test_the_hub_codes_are_read_from_its_source() -> None:
    """The reading of the hub's codes finds the ones known by name, so a change of its form cannot empty it."""
    assert all(callable(getattr(decide, name)) for name in BUILDERS)
    # a code of another module is found where a builder names it, not only through `GATES`
    assert engine.CRITERIA in _decide_words()
    assert _hub_codes() >= {
        "facts",
        "review2",
        "merge_blockers",
        decide.FROZEN,
        decide.UNASSESSED,
        decide.FAILED,
        decide.CONTRADICTORY,
    }


def test_every_blocker_of_the_hub_is_known_to_the_page() -> None:
    web = _listed("AUTO_MERGE_BLOCKERS") + _listed("DECISION_BLOCKERS")
    assert len(web) == len(set(web))
    assert sorted(_hub_codes() - set(web)) == [], "the hub writes a blocker the page has no words for"
    assert sorted(set(web) - _hub_codes()) == [], "the page names a blocker the hub does not write"


def test_auto_merge_words_are_used_exactly_for_its_own_conditions() -> None:
    # the assessment stores `rules_mixed` also for files nobody knows, which auto-merge names `files_unread`
    shared = {code for code, _test in conditions.CHECKS} & set(assess.SOURCES) - {"rules_mixed"}
    assert set(_listed("AUTO_MERGE_BLOCKERS")) == shared - (_decide_words() - NO_BLOCKERS)


def test_every_hold_outside_the_core_repositories_with_words_of_its_own_has_them_in_every_language() -> None:
    """`OUTSIDE_HOLDS` (`agent_hub.records.outside_merge`): none of them is a word of the stored decision but by its
    own text here, and a hold of a rule of the assessment is said in the words of the lists above."""
    prefix, holds = "hold.reason.", _listed("OUTSIDE_HOLDS")
    assert set(holds) >= {"not_admin", "person", outside_merge.ASKED_BEFORE, outside_merge.NO_CHECKS}
    assert outside_merge.OPT_OUT in holds
    assert outside_read.OUT_OF_SCOPE in holds
    assert not set(holds) & {*_listed("AUTO_MERGE_BLOCKERS"), *_listed("DECISION_BLOCKERS")}
    for language in LANGUAGES:
        own = _texts("records", language)
        assert {key.removeprefix(prefix) for key, text in own.items() if key.startswith(prefix) and text} == set(holds)


def test_every_blocker_has_words_in_every_language() -> None:
    for language in LANGUAGES:
        merge, own = _texts("pulls", language), _texts("records", language)
        for code in _listed("AUTO_MERGE_BLOCKERS"):
            assert merge.get(f"auto-merge.reason.{code}", "").strip(), (language, code)
        prefix = "decision.blocker."
        worded = {key.removeprefix(prefix) for key, text in own.items() if key.startswith(prefix) and text.strip()}
        assert worded == {*_listed("DECISION_BLOCKERS"), "other"}, language
        assert "{code}" in own[f"{prefix}other"], language
