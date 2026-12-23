"""The words of the automation pages (WM-15a, `web/src/ui/screens/automation/words.ts`, the texts of the area
automation in English and German) against the hub's own enumerations, read from the hub's source of truth: every trigger
kind, every field a trigger `field_changed` names and an action `field` sets, the values of the condition's actor, every
action kind with its recipients and its categories and urgencies, every outcome of a run, every state of a rule and
every ready rule has its words - a code the hub sends is never shown raw. A run carries no reason beyond its outcome
(`automation_run`), so the outcome is the run's whole enumeration."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from agent_hub.automation import catalog, engine
from agent_hub.automation import store as rules_store
from agent_hub.tasks import fields

ROOT = Path(__file__).resolve().parents[4]
WEB = ROOT / "web" / "src"
WORDS = WEB / "ui" / "screens" / "automation" / "words.ts"
CORE = WEB / "core" / "work" / "automation.ts"
TEXTS = {language: WEB / "core" / "i18n" / "lazy" / f"automation.{language}.json" for language in ("en", "de")}


def _texts(language: str) -> dict[str, str]:
    return dict(json.loads(TEXTS[language].read_text(encoding="utf-8")))


def _list(source: str, start: str) -> list[str]:
    """The string items of the list literal that follows `start` in a TypeScript source."""
    found = re.search(re.escape(start) + r"\s*\[([^\]]*)\]", source)
    assert found is not None, start
    return re.findall(r"'([^']*)'", found.group(1))


def _field_words() -> set[str]:
    return set(_list(WORDS.read_text(encoding="utf-8"), "const FIELD_WORDS = new Set("))


def _action_cases() -> set[str]:
    source = WORDS.read_text(encoding="utf-8")
    body = source.split("action: (action) => {", 1)[1].split("person,\n", 1)[0]
    return set(re.findall(r"case '([a-z_]+)':", body))


def _missing(keys: list[str]) -> dict[str, list[str]]:
    return {language: [key for key in keys if key not in _texts(language)] for language in TEXTS}


NONE: dict[str, list[str]] = {"en": [], "de": []}


def test_every_field_a_trigger_names_or_an_action_sets_has_a_word() -> None:
    """`trigger_fields()` (the task fields' registry but the rank) and `SET_FIELDS`: each is in `FIELD_WORDS` and has
    `field.<name>` in both languages; `FIELD_WORDS` names no field the hub does not send."""
    hub = set(catalog.trigger_fields()) | set(catalog.SET_FIELDS)
    assert sorted(hub - _field_words()) == []
    assert sorted(_field_words() - hub) == []
    assert _missing([f"field.{name}" for name in sorted(hub)]) == NONE


def test_every_trigger_kind_has_a_word() -> None:
    assert _list(CORE.read_text(encoding="utf-8"), "export const TRIGGERS =") == list(catalog.TRIGGERS)
    assert _missing([f"trigger.{kind}" for kind in catalog.TRIGGERS]) == NONE


def test_every_part_of_a_condition_has_a_word() -> None:
    """The actor: `person`, `nobody` (the catalog's words) or one person (`actor.one`); no condition at all."""
    actors = catalog.described()["actor"]
    assert actors == [catalog.PERSON, catalog.NOBODY]
    assert _missing([*(f"actor.{actor}" for actor in actors), "actor.one", "where", "condition.none"]) == NONE


def test_every_action_with_its_parameters_has_a_word() -> None:
    """Each action kind of the catalog is put into words (a `case` of the sentence), with the words of its parameters:
    the categories of `status`, the recipients of `notify`, the urgencies an action `field` sets."""
    assert _action_cases() == set(catalog.ACTIONS)
    core = CORE.read_text(encoding="utf-8")
    assert _list(core, "export const CATEGORIES =") == list(fields.STATUSES)
    assert _list(core, "export const SET_FIELDS =") == list(catalog.SET_FIELDS)
    assert _list(core, "export const NOTIFY_WORDS =") == list(catalog.NOTIFY_TO)
    keys = [
        "action.status",
        "action.status-unknown",
        "action.assign",
        "action.assign-actor",
        "action.unassign",
        "action.field",
        "action.clear",
        "action.watch",
        "action.watch-actor",
        "action.notify-person",
        "action.offer",
        *(f"action.notify.{to}" for to in catalog.NOTIFY_TO),
        *(f"category.{status}" for status in fields.STATUSES),
        *(f"urgency.{urgency}" for urgency in fields.URGENCIES),
    ]
    assert _missing(keys) == NONE


def test_every_outcome_and_state_and_ready_rule_has_a_word() -> None:
    core = CORE.read_text(encoding="utf-8")
    assert _list(core, "export const OUTCOMES =") == list(engine.OUTCOMES)
    assert _list(core, "export const RULE_STATES =") == list(rules_store.STATES)
    names = [str(item["template"]) for item in catalog.TEMPLATES]
    keys = [
        *(f"outcome.{outcome}" for outcome in engine.OUTCOMES),
        *(f"state.{state}" for state in rules_store.STATES),
        *(f"template.{name}.{part}" for name in names for part in ("name", "what")),
    ]
    assert _missing(keys) == NONE


@pytest.mark.parametrize("language", sorted(TEXTS))
def test_the_two_languages_have_the_same_keys(language: str) -> None:
    other = "de" if language == "en" else "en"
    assert sorted(set(_texts(language)) - set(_texts(other))) == []
