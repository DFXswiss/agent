"""Validation harness of `contracts/` (docs/platform/spec/07-testing.md section 4, CON-01).

Loads every JSON Schema of the contracts directory into one registry and validates instances with the rules the
platform requires on top of Draft 2020-12:

- only the keywords of `ALLOWED_KEYWORDS` (the subset the stdlib validator of the guest implements),
- integers are JSON integers only: booleans and whole floats such as `4.0` are refused,
- `pattern` anchors behave as in ECMA-262: `$` matches only at the very end (Python's `$` also matches before a
  trailing line feed).

Other platform suites (hub, web tooling) use `Contracts.load()` and `Contracts.validate(schema_path, instance)` to check
the messages they send and receive.
"""

from __future__ import annotations

import copy
import json
import os
import re
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field
from functools import cache
from pathlib import Path
from typing import Any, cast

from jsonschema import Draft202012Validator, ValidationError, _keywords, validators
from jsonschema.protocols import Validator
from referencing import Registry
from referencing.jsonschema import DRAFT202012

REPO_ROOT = Path(__file__).resolve().parents[3]
CONTRACTS = REPO_ROOT / "contracts"
NPM_HINT = "run `npm ci --prefix contracts` first (docs/platform/runbooks/local-development-and-tests.md, section 1)"
"""The failure of a test of the Ajv harness when `contracts/node_modules` is missing."""
DRAFT = "https://json-schema.org/draft/2020-12/schema"
ID_BASE = "https://agent.dfx.swiss/contracts/"
SKIPPED_DIRS = frozenset({"node_modules", "fixtures", "__pycache__", ".pytest_cache"})
PASSED_MAX = 4096
"""The most texts `Contracts.validate_text` keeps as checked; then it starts again with none."""

# The keyword whitelist of contracts/README.md (the subset implemented by the guest's stdlib validator).
ASSERTION_KEYWORDS = frozenset(
    {
        "type",
        "properties",
        "required",
        "additionalProperties",
        "enum",
        "const",
        "pattern",
        "minLength",
        "maxLength",
        "minimum",
        "maximum",
        "items",
        "minItems",
        "maxItems",
        "uniqueItems",
        "minProperties",
        "maxProperties",
        "propertyNames",
        "$ref",
        "$defs",
        "oneOf",
        "anyOf",
        "not",
    }
)
ANNOTATION_KEYWORDS = frozenset({"$schema", "$id", "title", "description", "$comment"})
ALLOWED_KEYWORDS = ASSERTION_KEYWORDS | ANNOTATION_KEYWORDS

Schema = dict[str, Any]


def _is_integer(_checker: object, instance: object) -> bool:
    return type(instance) is int


def _is_number(_checker: object, instance: object) -> bool:
    return type(instance) in (int, float)


@cache
def ecma_pattern(pattern: str) -> re.Pattern[str]:
    """`pattern` compiled so that a final `$` matches only at the end of the string, as in ECMA-262."""
    if pattern.endswith("$") and not pattern.endswith("\\$"):
        pattern = pattern[:-1] + r"\Z"
    return re.compile(pattern)


def _pattern(validator: Validator, pattern: str, instance: object, schema: Schema) -> Iterator[ValidationError]:
    if isinstance(instance, str) and not ecma_pattern(pattern).search(instance):
        yield ValidationError(f"{instance!r} does not match {pattern!r}")


# `validators.extend` carries no annotations in jsonschema; the result implements the `Validator` protocol.
StrictValidator: type[Validator] = validators.extend(  # type: ignore[no-untyped-call]
    Draft202012Validator,
    validators={"pattern": _pattern},
    type_checker=Draft202012Validator.TYPE_CHECKER.redefine_many({"integer": _is_integer, "number": _is_number}),
)


def subschemas(schema: object, pointer: str = "") -> Iterator[tuple[str, Schema]]:
    """Every schema object inside `schema` (the root included), with its JSON pointer.

    Walks only positions that hold schemas under the whitelist; `enum` and `const` values are data. Unknown keywords
    are reported by `keyword_violations`, not walked."""
    if not isinstance(schema, dict):
        return
    yield pointer, schema
    for key in ("properties", "$defs"):
        children = schema.get(key)
        if isinstance(children, dict):
            for name, child in children.items():
                yield from subschemas(child, f"{pointer}/{key}/{name}")
    for key in ("items", "additionalProperties", "propertyNames", "not"):
        yield from subschemas(schema.get(key), f"{pointer}/{key}")
    for key in ("oneOf", "anyOf"):
        for index, child in enumerate(schema.get(key) or []):
            yield from subschemas(child, f"{pointer}/{key}/{index}")


def keyword_violations(schema: Schema) -> list[str]:
    """Pointers of keywords outside the whitelist (`<pointer>/<keyword>`)."""
    return [
        f"{pointer}/{keyword}"
        for pointer, sub in subschemas(schema)
        for keyword in sub
        if keyword not in ALLOWED_KEYWORDS
    ]


OPEN_MARKER = "open: "


def is_open_input(schema: Schema) -> bool:
    """A declared third-party input object (contracts/README.md): `additionalProperties: {}` and a `$comment` starting
    with `open: ` that names the producer. Only hook and MCP client inputs of Claude Code may use it (CTR-02)."""
    return schema.get("additionalProperties") == {} and str(schema.get("$comment", "")).startswith(OPEN_MARKER)


def object_violations(schema: Schema) -> list[str]:
    """Pointers of object schemas that are open: every `type: object` declares `additionalProperties`, and one with
    `properties` sets it to `false` (maps keyed by IDs carry a value schema instead) unless it is a declared
    third-party input (`is_open_input`)."""
    found = []
    for pointer, sub in subschemas(schema):
        is_object = sub.get("type") == "object" or "properties" in sub
        if not is_object:
            continue
        extra = sub.get("additionalProperties")
        if extra is None or ("properties" in sub and extra is not False and not is_open_input(sub)):
            found.append(pointer or "/")
    return found


def open_objects(schema: Schema) -> list[str]:
    """Pointers of the declared third-party input objects of `schema`."""
    return [pointer or "/" for pointer, sub in subschemas(schema) if "properties" in sub and is_open_input(sub)]


def refs(schema: Schema) -> Iterator[tuple[str, str]]:
    """Every `$ref` value with its pointer."""
    for pointer, sub in subschemas(schema):
        if "$ref" in sub:
            yield pointer, sub["$ref"]


def load_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def schema_files(root: Path) -> dict[str, Schema]:
    """Contract-relative POSIX path → schema, for every JSON file whose top level declares `$schema`."""
    paths = []
    for folder, folders, names in os.walk(root):
        folders[:] = [name for name in folders if name not in SKIPPED_DIRS]
        paths += [Path(folder, name) for name in names if name.endswith(".json")]
    found: dict[str, Schema] = {}
    for path in sorted(paths):
        document = load_json(path)
        if isinstance(document, dict) and "$schema" in document:
            found[path.relative_to(root).as_posix()] = document
    return found


def is_library(schema: Schema) -> bool:
    """A definitions-only schema (`common.json`, `api/objects.json`): no assertion at the top level."""
    return not (set(schema) & ASSERTION_KEYWORDS - {"$defs"})


def fixture_dir(root: Path, rel: str) -> Path:
    """`fixtures/<schema path without .json>/` (07-testing.md section 4, CTR-01)."""
    return root / "fixtures" / rel.removesuffix(".json")


ELEMENTS_MAX = 16384
"""The most array elements `ElementMemo` keeps as valid; then it starts again with none."""
JSON_TYPES = frozenset({dict, list, str, int, float, bool, type(None)})
"""The exact Python types `json.loads` builds: an element of other types (a tuple, a subclass) is never reused."""


def json_native(value: object) -> bool:
    """`value` is built only of the exact types `json.loads` gives (dict keys are strings): two such values with the
    same compact `json.dumps` text are equal in type and value everywhere (`1`, `1.0` and `true` differ in text)."""
    kind = type(value)
    if kind is dict:
        return all(type(key) is str and json_native(item) for key, item in value.items())  # type: ignore[attr-defined]
    if kind is list:
        return all(json_native(item) for item in value)  # type: ignore[attr-defined]
    return kind in JSON_TYPES


@dataclass
class ElementMemo:
    """The array elements found valid against their `items` schema, so a later check of an equal element skips its
    descent: exact, never a hash alone.

    The key is the `items` schema object, the base URI its references resolve against and the element's compact JSON
    text, compared in full. Under the keyword whitelist (`ALLOWED_KEYWORDS`: no dynamic references, no `unevaluated*`,
    no `prefixItems` or `contains`) an element's errors against its `items` schema depend on exactly these: the
    validator, its type checker and `pattern` are deterministic and keep no state, and the registry and the schemas of a
    `Contracts` are never changed. Only a descent that ended with no error is kept, so a reused element contributes no
    error, as its full descent would; every other element is checked in full with the validator's own `descend`, so
    the errors, their order, paths and messages are those of `StrictValidator`. Only containers built of the exact
    types of `json.loads` are kept (`json_native`); keywords beside `items` (`minItems`, `uniqueItems`, ...) always
    run. At most `ELEMENTS_MAX` elements."""

    kept: set[tuple[int, str, str]] = field(default_factory=set)

    @staticmethod
    def key(items: Schema, base: str | None, element: object) -> tuple[int, str, str] | None:
        """The key of `element`, or None - then it is checked in full, as without the memo. Building the key never
        raises: a value it cannot write (an integer beyond the digit limit, nesting beyond the recursion limit) is
        simply not reused, so the result is the plain validator's whatever the schema would have visited."""
        if base is None or type(element) not in (dict, list):
            return None
        try:
            if not json_native(element):
                return None
            return (id(items), base, json.dumps(element, ensure_ascii=False, separators=(",", ":")))
        except (ValueError, RecursionError):
            return None

    def validator_class(self) -> type[Validator]:
        memo = self

        def items(validator: Any, items: Any, instance: Any, schema: Schema) -> Iterator[ValidationError]:
            if not isinstance(items, dict) or not validator.is_type(instance, "array"):
                yield from cast(Any, _keywords).items(validator, items, instance, schema)
                return
            prefix = len(schema.get("prefixItems", []))
            base = getattr(getattr(validator, "_resolver", None), "_base_uri", None)
            for index in range(prefix, len(instance)):
                element = instance[index]
                key = memo.key(items, base, element)
                if key is not None and key in memo.kept:
                    continue
                failed = False
                for error in validator.descend(instance=element, schema=items, path=index):
                    failed = True
                    yield error
                if key is not None and not failed:
                    if len(memo.kept) >= ELEMENTS_MAX:
                        memo.kept.clear()
                    memo.kept.add(key)

        found: type[Validator] = validators.extend(StrictValidator, validators={"items": items})  # type: ignore[no-untyped-call]
        return found


@dataclass
class Contracts:
    """All schemas of one contracts directory, resolvable by path or `$id`."""

    root: Path
    schemas: dict[str, Schema]
    registry: Registry[Any] = field(repr=False)
    validators: dict[str, Validator] = field(default_factory=dict, repr=False, compare=False)
    """The validator of each schema, built once (`validator`): a validator keeps no state between two validations, and
    building one took twice as long as the check of a task's answer with it (ADR-1191: the client's contract check of
    the 4000 requests of `test_room`)."""
    passed: set[tuple[str, bytes]] = field(default_factory=set, repr=False, compare=False)
    """The JSON texts `validate_text` found valid, with their schema: the same text is the same instance and the
    validator keeps no state, so its check again would find it valid again (ADR-1191: the 4000 requests of `test_room`
    answer 35 distinct texts). At most `PASSED_MAX` of them; a failure is never kept."""

    elements: ElementMemo | None = field(default=None, repr=False, compare=False)
    """The array elements `validate_text` found valid against their `items` schema (`ElementMemo`); None when a schema
    of the directory uses a keyword outside the whitelist, so that an element's validity could depend on more than
    itself. `validator`, `errors` and `validate` never use it."""
    text_validators: dict[str, Validator] = field(default_factory=dict, repr=False, compare=False)
    """The validators of `validate_text` (`text_validator`), over `frozen`."""
    frozen: tuple[dict[str, Schema], Registry[Any]] | None = field(default=None, repr=False, compare=False)
    """A private copy of the schemas and their registry, taken at the first `validate_text`: the memo's keys name
    schema objects nobody else holds, so a change made to `schemas` in place can never be met by a kept element (the
    texts `passed` keeps already assume the schemas as loaded)."""

    @classmethod
    def load(cls, root: Path = CONTRACTS) -> Contracts:
        schemas = schema_files(root)
        resources = [(ID_BASE + rel, DRAFT202012.create_resource(schema)) for rel, schema in schemas.items()]
        reusable = not any(keyword_violations(schema) for schema in schemas.values())
        return cls(
            root=root,
            schemas=schemas,
            registry=Registry().with_resources(resources),
            elements=ElementMemo() if reusable else None,
        )

    def validator(self, rel: str) -> Validator:
        found = self.validators.get(rel)
        if found is None:
            found = self.validators[rel] = StrictValidator(self.schemas[rel], registry=self.registry)
        return found

    def text_validator(self, rel: str) -> Validator:
        """The validator of `validate_text`: the plain one where no element may be reused, else one with the
        `ElementMemo` over the private copy `frozen` - it only ever meets values `json.loads` just built."""
        if self.elements is None:
            return self.validator(rel)
        found = self.text_validators.get(rel)
        if found is None:
            if self.frozen is None:
                copied = copy.deepcopy(self.schemas)
                resources = [(ID_BASE + name, DRAFT202012.create_resource(schema)) for name, schema in copied.items()]
                self.frozen = (copied, Registry().with_resources(resources))
            schemas, registry = self.frozen
            found = self.text_validators[rel] = self.elements.validator_class()(schemas[rel], registry=registry)
        return found

    def errors(self, rel: str, instance: Any) -> list[ValidationError]:
        return list(self.validator(rel).iter_errors(instance))

    def validate(self, rel: str, instance: Any) -> None:
        """Raise `jsonschema.ValidationError` unless `instance` matches the schema at `rel` (`api/me.response.json`)."""
        self.validator(rel).validate(instance)

    def validate_decoded(self, rel: str, instance: Any) -> None:
        """`validate` of a value `json.loads` just built from a text (`validate_text`): the same errors, with the
        elements reused where an equal one was found valid before (`text_validator`)."""
        self.text_validator(rel).validate(instance)

    def validate_text(self, rel: str, text: bytes) -> None:
        """`validate` of the JSON text `text` (`json.loads`), checked once per distinct text and schema (`passed`), with
        the elements of the text reused where an equal one was found valid before (`text_validator`)."""
        key = (rel, text)
        if key in self.passed:
            return
        self.validate_decoded(rel, json.loads(text))
        if len(self.passed) >= PASSED_MAX:
            self.passed.clear()
        self.passed.add(key)

    def resolve(self, rel: str, reference: str) -> object:
        """Resolve `reference` as written in the schema at `rel`."""
        resolver = self.registry.resolver(base_uri=ID_BASE + rel)
        return resolver.lookup(reference).contents

    def fixtures(self, rel: str) -> Mapping[str, list[Path]]:
        base = fixture_dir(self.root, rel)
        return {kind: sorted((base / kind).glob("*.json")) for kind in ("valid", "invalid")}
