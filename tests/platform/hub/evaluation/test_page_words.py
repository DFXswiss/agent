"""The words of the stored decision's blockers on the page of a pull request (`DECISION_BLOCKERS` of
`web/src/core/records/model.ts`, the texts of the area records in English and German) against the codes the hub can
write into `hub.core_pull_decision.blockers`, read from the hub's source of truth, so a code the hub adds is never shown
without words.

- The rules: `engine.failing` names codes of rules only, and every rule is built with its entry of `assess.SOURCES`
  (`assess._rule`), so its keys are all of them.
- The gates and failures of `decide`: every word its module names as a constant and every word its functions that build
  the blockers spell out, but the ones listed in `NO_BLOCKERS`. A new word there fails until it has words or is listed.
"""

from __future__ import annotations

import ast
import json
import re
from pathlib import Path

from agent_hub.evaluation import decide
from agent_hub.mergepolicy import assess, contract, engine

ROOT = Path(__file__).resolve().parents[4]
WEB = ROOT / "web" / "src" / "core"
MODEL = WEB / "records" / "model.ts"
TEXTS = {language: WEB / "i18n" / "lazy" / f"records.{language}.json" for language in ("en", "de")}
WORD = re.compile(r"[a-z][a-z0-9_]*")
BUILDERS = ("gates", "decision_of", "decided")
"""The functions of `decide` that put the blockers of a decision together."""
NO_BLOCKERS = frozenset(
    (*contract.VERDICTS, decide.ENDED, decide.SUPERSEDED, decide.ORIGIN, "facts", "merge_method", "open")
)
"""Words of `decide` that are no blocker of its own: verdicts, outcomes, the origin, the name of the merge method and
the state of a pull request; `facts` is a rule of `assess.SOURCES`."""


def _decide_words() -> set[str]:
    """The words of `decide` (docstrings are no single word): the values of its module's constants, also those it takes
    from other modules, and the string literals of `BUILDERS`."""
    tree = ast.parse(Path(decide.__file__).read_text(encoding="utf-8"))
    names = {
        target.id
        for node in tree.body
        if isinstance(node, ast.Assign)
        for target in node.targets
        if isinstance(target, ast.Name)
    }
    found = {value for name in names if isinstance(value := getattr(decide, name), str)}
    for node in tree.body:
        if isinstance(node, ast.FunctionDef) and node.name in BUILDERS:
            found |= {
                item.value for item in ast.walk(node) if isinstance(item, ast.Constant) and isinstance(item.value, str)
            }
    return {word for word in found if WORD.fullmatch(word)}


def _hub_codes() -> set[str]:
    return set(assess.SOURCES) | set(decide.GATES) | (_decide_words() - NO_BLOCKERS)


def _web_codes() -> list[str]:
    source = MODEL.read_text(encoding="utf-8")
    found = re.search(r"export const DECISION_BLOCKERS = \[([^\]]*)\]", source)
    assert found is not None
    return re.findall(r"'([^']*)'", found.group(1))


def test_the_hub_codes_are_read_from_its_source() -> None:
    """The reading of the hub's codes finds the ones known by name, so a change of its form cannot empty it."""
    assert all(callable(getattr(decide, name)) for name in BUILDERS)
    assert _hub_codes() >= {
        "facts",
        "review2",
        "merge_blockers",
        decide.FROZEN,
        decide.UNASSESSED,
        engine.CRITERIA,
        decide.FAILED,
        decide.CONTRADICTORY,
    }


def test_every_blocker_of_the_hub_is_known_to_the_page() -> None:
    web = _web_codes()
    assert len(web) == len(set(web))
    assert sorted(_hub_codes() - set(web)) == [], "the hub writes a blocker the page has no words for"
    assert sorted(set(web) - _hub_codes()) == [], "the page names a blocker the hub does not write"


def test_every_blocker_has_words_in_every_language() -> None:
    for language, path in TEXTS.items():
        texts = json.loads(path.read_text(encoding="utf-8"))
        prefix = "decision.blocker."
        worded = {key.removeprefix(prefix) for key, text in texts.items() if key.startswith(prefix) and text.strip()}
        assert worded == {*_hub_codes(), "other"}, language
        assert "{code}" in texts[f"{prefix}other"], language
