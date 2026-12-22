"""CON-01: the element reuse of `Contracts` (`harness.ElementMemo`) gives exactly the errors of `StrictValidator` - the
same messages, paths, schema paths and order - on every fixture of the directory, cold and warm, and on changed,
reordered, retyped, mutated and non-JSON instances, from threads at once and across its bound."""

from __future__ import annotations

import copy
import json
import sys
import threading
from pathlib import Path
from typing import Any

import pytest
from jsonschema import ValidationError

from tests.platform.contracts import harness
from tests.platform.contracts.harness import CONTRACTS, Contracts, StrictValidator, fixture_dir, is_library, load_json

FLEET = "api/platform-fleet.response.json"
ERROR = "api/error.response.json"


def _errors(validator: Any, instance: Any) -> list[tuple[str, list[Any], list[Any], Any]]:
    return [
        (error.message, list(error.path), list(error.schema_path), error.validator)
        for error in validator.iter_errors(instance)
    ]


@pytest.fixture(scope="module")
def loaded() -> Contracts:
    return Contracts.load()


def _plain(contracts: Contracts, rel: str) -> Any:
    return StrictValidator(contracts.schemas[rel], registry=contracts.registry)


def _same(contracts: Contracts, rel: str, instance: Any) -> list[Any]:
    """Plain and reusing validator agree, twice (the second time with the elements kept)."""
    expected = _errors(_plain(contracts, rel), instance)
    for _ in range(2):
        assert _errors(contracts.text_validator(rel), instance) == expected
    return expected


def _cases() -> list[tuple[str, Path]]:
    found: list[tuple[str, Path]] = []
    for rel, schema in sorted(harness.schema_files(CONTRACTS).items()):
        if is_library(schema):
            continue
        for kind in ("valid", "invalid"):
            found.extend((rel, path) for path in sorted((fixture_dir(CONTRACTS, rel) / kind).glob("*.json")))
    return found


CASES = _cases()


def test_the_contracts_directory_reuses_elements(loaded: Contracts) -> None:
    assert loaded.elements is not None


def test_only_the_decoded_text_path_reuses(loaded: Contracts) -> None:
    """`validator`, `errors` and `validate` take Python values of any kind and stay the plain `StrictValidator`;
    only `validate_text`, which meets values `json.loads` just built, reuses elements."""
    assert type(loaded.validator(FLEET)) is type(_plain(loaded, FLEET))
    assert type(loaded.text_validator(FLEET)) is not type(_plain(loaded, FLEET))
    fleet = _fleet()
    text = json.dumps(fleet).encode()
    loaded.validate_text(FLEET, text)
    fleet["devices"][0]["kind"] = "nope"
    with pytest.raises(ValidationError) as text_error:
        loaded.validate_text(FLEET, json.dumps(fleet).encode())
    with pytest.raises(ValidationError) as plain_error:
        _plain(loaded, FLEET).validate(fleet)
    assert (text_error.value.message, list(text_error.value.path)) == (
        plain_error.value.message,
        list(plain_error.value.path),
    )


def test_a_key_that_cannot_be_written_is_no_key() -> None:
    """An integer beyond the digit limit, nesting beyond the recursion limit and a cycle give no key (the element is
    then checked in full, as without the memo) - never an error of their own."""
    huge = 10 ** (sys.get_int_max_str_digits() + 10)
    assert harness.ElementMemo.key({}, "base", {"n": huge}) is None
    deep: list[Any] = []
    for _ in range(sys.getrecursionlimit() * 2):
        deep = [deep]
    assert harness.ElementMemo.key({}, "base", deep) is None
    cyclic: dict[str, Any] = {}
    cyclic["self"] = cyclic
    assert harness.ElementMemo.key({}, "base", cyclic) is None
    assert harness.ElementMemo.key({}, None, {"a": 1}) is None
    assert harness.ElementMemo.key({}, "base", 1) is None
    assert harness.ElementMemo.key({}, "base", {"a": 1}) is not None


def test_a_schema_changed_in_place_meets_no_kept_element() -> None:
    """The text path validates against a private copy of the schemas, so a change made to `schemas` in place never
    meets a key of the memo; the plain path sees the change, as before."""
    contracts = Contracts.load()
    fleet = _fleet()
    contracts.validate_text(FLEET, json.dumps(fleet).encode())
    assert contracts.frozen is not None
    frozen_schemas, _registry = contracts.frozen
    assert frozen_schemas[FLEET] is not contracts.schemas[FLEET]
    items = contracts.schemas[FLEET]["properties"]["devices"]["items"]
    assert items is not frozen_schemas[FLEET]["properties"]["devices"]["items"]
    kept_ids = {key[0] for key in (contracts.elements.kept if contracts.elements else set())}
    assert id(items) not in kept_ids


def test_every_fixture_gives_the_errors_of_the_plain_validator(loaded: Contracts) -> None:
    """All fixtures one after another through one `Contracts` (elements kept across schemas and fixtures), then again
    in reverse order: each time the errors of `StrictValidator`."""
    assert len(CASES) > 100
    for rel, path in [*CASES, *reversed(CASES)]:
        _same(loaded, rel, load_json(path))
    # the valid ones are valid, the invalid ones invalid, as before
    for rel, path in CASES:
        assert (not _errors(loaded.text_validator(rel), load_json(path))) == (path.parent.name == "valid")


def _fleet() -> dict[str, Any]:
    found: dict[str, Any] = load_json(fixture_dir(CONTRACTS, FLEET) / "valid" / "figures.json")
    assert found["devices"]
    assert found["vms"]
    return found


def _count_paths(element: Any, prefix: tuple[Any, ...] = ()) -> list[tuple[Any, ...]]:
    """Paths of the integers inside an element (the fields whose type the variants change)."""
    if isinstance(element, dict):
        return [p for key, value in element.items() for p in _count_paths(value, (*prefix, key))]
    if isinstance(element, list):
        return [p for index, value in enumerate(element) for p in _count_paths(value, (*prefix, index))]
    return [prefix] if type(element) is int else []


def _set(instance: Any, path: tuple[Any, ...], value: Any) -> None:
    for key in path[:-1]:
        instance = instance[key]
    instance[path[-1]] = value


@pytest.mark.parametrize("value", [1.0, True, False, -0.0, float("nan"), float("inf"), "1", None, 2**70])
def test_a_retyped_figure_of_a_kept_element_is_checked_again(loaded: Contracts, value: Any) -> None:
    """An element kept valid with an integer, then the same element with the integer retyped: the errors of the plain
    validator (an int and a float of equal value, or `true`, never share a key)."""
    fleet = _fleet()
    _same(loaded, FLEET, fleet)
    paths = _count_paths(fleet["devices"][0])
    assert paths
    for path in paths:
        changed = copy.deepcopy(fleet)
        _set(changed["devices"][0], path, value)
        _same(loaded, FLEET, changed)


def test_changed_and_reordered_samples(loaded: Contracts) -> None:
    fleet = _fleet()
    _same(loaded, FLEET, fleet)
    for vm in fleet["vms"]:
        if vm.get("latest"):
            vm["latest"] = dict(reversed(list(vm["latest"].items())))
    assert _same(loaded, FLEET, fleet) == []
    for vm in fleet["vms"]:
        if vm.get("latest"):
            vm["latest"]["state"] = 7
            break
    assert _same(loaded, FLEET, fleet)
    fleet["vms"].reverse()
    fleet["devices"].reverse()
    _same(loaded, FLEET, fleet)


def test_an_element_mutated_after_it_was_kept(loaded: Contracts) -> None:
    fleet = _fleet()
    assert _same(loaded, FLEET, fleet) == []
    device = fleet["devices"][0]
    device["kind"] = "not a kind"
    assert _same(loaded, FLEET, fleet)
    device["kind"] = fleet["devices"][-1]["kind"]
    device["unexpected"] = 1
    assert _same(loaded, FLEET, fleet)


class Sub(dict):  # type: ignore[type-arg]
    pass


def test_values_json_loads_never_builds_are_never_reused(loaded: Contracts) -> None:
    """A tuple writes the text of a list, a dict subclass the text of a dict: such elements are checked in full."""
    fleet = _fleet()
    _same(loaded, FLEET, fleet)
    as_tuple = copy.deepcopy(fleet)
    as_tuple["devices"][0]["org_ids"] = tuple(as_tuple["devices"][0]["org_ids"])
    assert _same(loaded, FLEET, as_tuple)  # a tuple is no JSON array
    as_subclass = copy.deepcopy(fleet)
    as_subclass["devices"][0] = Sub(as_subclass["devices"][0])
    _same(loaded, FLEET, as_subclass)
    assert harness.json_native({"a": [1, 2.0, True, None, "x"]})
    assert not harness.json_native({"a": (1,)})
    assert not harness.json_native({1: "a"})
    assert not harness.json_native(Sub())


def test_error_answers_and_other_schemas(loaded: Contracts) -> None:
    """Answers of a refused request (`api/error.response.json`) and every other message share the kept elements of the
    run: still the plain validator's errors."""
    for rel, path in CASES:
        if rel == ERROR:
            _same(loaded, rel, load_json(path))
    _same(loaded, ERROR, {"error": "forbidden"})
    _same(loaded, ERROR, {"error": 403})


def test_readers_at_once(loaded: Contracts) -> None:
    fleet = _fleet()
    variants = []
    for index in range(16):
        changed = copy.deepcopy(fleet)
        if index % 2:
            changed["devices"][0]["kind"] = "nope" if index % 4 == 1 else changed["devices"][0]["kind"]
        variants.append(changed)
    expected = [_errors(_plain(loaded, FLEET), variant) for variant in variants]
    found: dict[int, Any] = {}

    def check(index: int) -> None:
        for _ in range(5):
            found[index] = _errors(loaded.text_validator(FLEET), variants[index])

    threads = [threading.Thread(target=check, args=(index,)) for index in range(len(variants))]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(60)
    assert [found[index] for index in range(len(variants))] == expected


def test_the_bound_clears_and_stays_exact(monkeypatch: pytest.MonkeyPatch) -> None:
    contracts = Contracts.load()
    monkeypatch.setattr(harness, "ELEMENTS_MAX", 3)
    assert contracts.elements is not None
    fleet = _fleet()
    for _ in range(3):
        _same(contracts, FLEET, fleet)
        assert len(contracts.elements.kept) <= 3
    fleet["devices"][0]["kind"] = "nope"
    assert _same(contracts, FLEET, fleet)


def test_a_directory_with_a_keyword_outside_the_whitelist_reuses_nothing(tmp_path: Path) -> None:
    (tmp_path / "api").mkdir()
    schema = {
        "$schema": harness.DRAFT,
        "type": "array",
        "items": {"type": "object"},
        "unevaluatedItems": False,
    }
    (tmp_path / "api" / "x.json").write_text(json.dumps(schema))
    contracts = Contracts.load(tmp_path)
    assert contracts.elements is None
    assert _errors(contracts.text_validator("api/x.json"), [{}, 1]) == _errors(
        StrictValidator(schema, registry=contracts.registry), [{}, 1]
    )
