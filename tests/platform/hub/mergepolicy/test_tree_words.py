"""The words of the tree of the merge conditions in the web client (the area `merge` in English and German) against what
the hub can answer (`agent_hub.mergepolicy.tree`): every kind of entry has a name and what it asks for, every finding a
sentence, every reason of a failed merge words, and no word names an internal code."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from agent_hub.mergepolicy import tree
from tests.platform.hub.mergepolicy.test_tree import answer, check, rules_of, source, walk

ROOT = Path(__file__).resolve().parents[4]
TEXTS = {
    language: json.loads((ROOT / "web/src/core/i18n/lazy" / f"merge.{language}.json").read_text(encoding="utf-8"))
    for language in ("en", "de")
}
NAMED = frozenset({"check", "blocker", "more"})
"""The kinds that stand for one of many: a check has a name of its own, the others say everything in their finding."""


def kinds() -> set[str]:
    """Every kind of entry a tree can hold."""
    many = tuple(check(f"check {index}", ident=index + 1) for index in range(400))
    kept = (("a", "failure", "completed"), ("b", None, "queued"), ("c", "skipped", "completed"))
    failed = tuple(
        check(f"red {state} {index}", conclusion, status, index + 1)
        for state, conclusion, status in kept
        for index in range(5)
    )
    trees = [answer(source(stage)) for stage in tree.STAGE_RULES]
    trees.append(answer(source(checks=many)))
    trees.append(answer(source(checks=failed)))
    trees.append(answer(source(rules=rules_of(tree.FEATURE, checks=("fail", "failure")), checks=failed)))
    found = {path[-1]["kind"] for one in trees for path in walk(one["points"])}
    return found | set(tree.PLACES.values()) | set(tree.CHECK_GROUPS.values()) | NAMED


def words(texts: dict[str, str], prefix: str) -> set[str]:
    return {key.removeprefix(prefix) for key, text in texts.items() if key.startswith(prefix) and text.strip()}


@pytest.mark.parametrize("language", list(TEXTS))
def test_every_entry_of_the_tree_has_words(language: str) -> None:
    texts = TEXTS[language]
    assert words(texts, "tree.kind.") == kinds()
    assert words(texts, "tree.asked.") == kinds() - tree.GROUPS
    assert words(texts, "tree.found.") == set(tree.FOUND)
    assert words(texts, "tree.state.") == set(tree.STATES)
    assert words(texts, "reason.") >= tree.ATTEMPT_REASONS, "a failed merge without words for its reason"


@pytest.mark.parametrize("language", list(TEXTS))
def test_no_word_of_the_tree_is_an_internal_code(language: str) -> None:
    for key, text in TEXTS[language].items():
        if key.startswith("tree."):
            plain = re.sub(r"\{[a-z_]+\}", "", text)
            assert re.search(r"[a-z]_[a-z]", plain) is None, key
