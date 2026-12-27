"""The reference of the rules on demand (ADR-2944): the answers of the tool ``get_reference`` and the help a refused
``request_operation`` carries.

The texts are the installed files beside ``RULES.md`` (``harness.load_rules``: ``topics`` and ``operations``), read once
per process and filtered for the session exactly as its rules were (``harness.selected`` with the audience and the
switches of its start). What a caller sends is only a key of the loaded index: it never becomes part of a path and is
never repeated in an answer. The parameters of an operation come from its contract ``ops/<type>.params.json``, so they
never drift from what the platform checks.

* ``installed(path) -> Rules`` - the loaded rules (``HarnessError`` when the image is incomplete; not kept, so the next
  call reads again)
* ``operation(reader, name) -> dict`` and ``topic(reader, name) -> dict`` - the answer (``contracts/mcp``
  ``output_get_reference``): ``{found: true, name, text, ...}`` or ``{found: false, entries: [{name, when}]}``
* ``unknown_type(kind, reader) -> str`` and ``params_invalid(kind, reader, said) -> str`` - the message of a refused
  request, by the guest or with ``elsewhere`` by the platform, with the closest types or the example of the type. It
  names no entry the session cannot read (one behind a switch that is off, or none at all without a reader), and no
  example that would pass the contract's length

No clock and no request to runner or hub: an answer takes a few milliseconds.
"""

from __future__ import annotations

import difflib
import json
import re
import textwrap
import threading
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

from agent_guest import harness
from agent_guest.schema import SchemaSet

CLOSEST = 5
"""The most operation types named for one that is unknown."""
SIMILAR = 0.5
"""How alike two names must be to count as close (``difflib``)."""
MAX_DESCRIPTION = 240
MAX_VALUES = 24
"""The most values of an enumeration a parameter's type names."""
MAX_MESSAGE = 1024
"""``contracts/ops/objects.json#/$defs/error`` ``message``: printable ASCII of at most this length."""
UNKNOWN_TYPE = "The operation type is not known."
PARAMS_INVALID = "The parameters do not match the operation type."

_rules: dict[str, harness.Rules] = {}
_rules_lock = threading.Lock()


def installed(path: str | None = None) -> harness.Rules:
    """The rules and the reference of the image, read once per process."""
    source = harness.RULES_FILE if path is None else path
    with _rules_lock:
        found = _rules.get(source)
        if found is None:
            found = _rules[source] = harness.load_rules(source)
        return found


@dataclass(frozen=True)
class Reader:
    """The session that reads and what it reads from."""

    rules: harness.Rules
    schemas: SchemaSet
    audience: harness.Audience = field(default_factory=harness.Audience)
    switches: frozenset[str] = frozenset()

    def text(self, entry: harness.Entry) -> str:
        """The entry as the session reads it; empty when nothing of it holds for the session."""
        return harness.selected(entry.text, self.audience, self.switches).strip("\n")

    def operations(self) -> list[str]:
        """The operation types whose entry the session can read."""
        return [name for name, entry in self.rules.operations.items() if self.text(entry).strip()]

    def listed(self, entries: Iterable[harness.Entry]) -> dict[str, Any]:
        """The answer for a name that is unknown: the entries the session can read, each with when to read it."""
        rows = [{"name": entry.name, "when": entry.when} for entry in entries if self.text(entry).strip()]
        return {"found": False, "entries": rows}


def topic(reader: Reader, name: str) -> dict[str, Any]:
    """The answer for a topic: its text, or every topic with when to read it."""
    entry = reader.rules.topics.get(name)
    text = "" if entry is None else reader.text(entry)
    if entry is None or not text.strip():
        return reader.listed(reader.rules.topics.values())
    return {"found": True, "name": entry.name, "text": text}


def operation(reader: Reader, name: str) -> dict[str, Any]:
    """The answer for an operation type: its text, whether the session may request it and its parameters, or the types
    closest to an unknown one (every type when none is close)."""
    known = reader.rules.operations
    entry = known.get(name)
    text = "" if entry is None else reader.text(entry)
    if entry is None or not text.strip():
        near = [known[other] for other in closest(name, known) if other != name]
        answer = reader.listed(near)
        return answer if answer["entries"] else reader.listed(known.values())
    return {
        "found": True,
        "name": entry.name,
        "allowed": reader.audience.allows(entry.name),
        "text": text,
        "parameters": parameters(reader.schemas, entry.name),
    }


def closest(name: str, known: Iterable[str]) -> list[str]:
    """The known names most like ``name``, the best first; ``CLOSEST`` at most."""
    return difflib.get_close_matches(name, sorted(known), n=CLOSEST, cutoff=SIMILAR)


def parameters(schemas: SchemaSet, op_type: str) -> list[dict[str, Any]]:
    """The parameters of an operation type from its contract, required ones first: ``{name, type, required,
    description?}``."""
    contract = Node.of(schemas, f"ops/{op_type}.params.json")
    required = set(contract.get("required", ()))
    names = contract.get("properties", {})
    rows = [_parameter(name, contract.at("properties", name), name in required) for name in names]
    return sorted(rows, key=lambda row: not row["required"])


@dataclass(frozen=True)
class Node:
    """One schema of a contract: itself, then what its ``$ref`` names, and so on; a keyword of an earlier layer wins.
    Each layer keeps its file, from which its own references start. References below it are followed only when they are
    asked for: a contract may refer to itself (the condition tree of ``dfx.debug``), so none is written out whole."""

    schemas: SchemaSet
    layers: tuple[tuple[str, Mapping[str, Any]], ...]

    @classmethod
    def of(cls, schemas: SchemaSet, base: str, schema: Mapping[str, Any] | None = None) -> Node:
        layers: list[tuple[str, Mapping[str, Any]]] = [(base, schemas.load(base) if schema is None else schema)]
        while "$ref" in layers[-1][1]:
            layers.append(schemas.resolve(layers[-1][0], str(layers[-1][1]["$ref"])))
        return cls(schemas, tuple(layers))

    def get(self, keyword: str, default: Any = None) -> Any:
        return next((schema[keyword] for _, schema in self.layers if keyword in schema), default)

    def at(self, keyword: str, *place: str | int) -> Node:
        """The schema below a keyword: ``at("items")``, ``at("properties", name)``, ``at("oneOf", 0)``. A property holds
        for every layer that names it: ``test.run`` narrows one beside its ``$ref`` and leaves the others empty."""
        found = [layer for layer in self.layers if keyword in layer[1]]
        named = [layer for layer in found if keyword == "properties" and place[0] in layer[1][keyword]]
        layers: list[tuple[str, Mapping[str, Any]]] = []
        for base, schema in named or found[:1]:
            below = schema[keyword]
            for step in place:
                below = below[step]
            layers += Node.of(self.schemas, base, below).layers
        return Node(self.schemas, tuple(layers))


def _parameter(name: str, node: Node, required: bool) -> dict[str, Any]:
    row: dict[str, Any] = {"name": name, "type": type_of(node), "required": required}
    description = node.get("description")
    if isinstance(description, str) and description.strip():
        row["description"] = textwrap.shorten(description, MAX_DESCRIPTION, placeholder=" ...")
    return row


def type_of(node: Node) -> str:
    """A parameter's type in words: ``string``, ``integer 1-100``, ``"open" | "closed"``, ``array of string``."""
    values = node.get("enum")
    if values is None and (constant := node.get("const", ...)) is not ...:
        values = [constant]
    if values is not None:
        named = [json.dumps(value) for value in values[:MAX_VALUES]]
        return " | ".join([*named, "..."] if len(values) > MAX_VALUES else named)
    for union in ("oneOf", "anyOf"):
        if node.get(union) is not None:
            return " | ".join(dict.fromkeys(type_of(node.at(union, place)) for place in range(len(node.get(union)))))
    kinds = node.get("type", "any")
    if isinstance(kinds, list):
        return " | ".join(str(kind) for kind in kinds)
    if kinds == "array" and isinstance(node.get("items"), dict):
        return f"array of {type_of(node.at('items'))}"
    low, high = node.get("minimum"), node.get("maximum")
    if kinds in ("integer", "number") and low is not None and high is not None:
        return f"{kinds} {low}-{high}"
    return str(kinds)


def example(entry: harness.Entry) -> dict[str, Any] | None:
    """The example request of an operation's entry: the line of its text that is one such request, None without one."""
    pattern = r'`(\{"type": "' + re.escape(entry.name) + r'", .*\})`$'
    found = re.search(pattern, entry.text, re.MULTILINE)
    return None if found is None else dict(json.loads(found.group(1)))


def _read_entry(op_type: str) -> str:
    return f"get_reference {json.dumps({'operation': op_type})}"


def unknown_type(kind: str, reader: Reader | None) -> str:
    """The message of a request whose type is unknown: the types closest to it whose entry the session can read, and
    what to do next."""
    near = [] if reader is None else closest(kind, reader.operations())
    if not near:
        return f"{UNKNOWN_TYPE} The section on operations of your instructions lists every type; request one of those."
    return (
        f"{UNKNOWN_TYPE} The closest known types: {', '.join(near)}. Read the entry of the one you mean with"
        f" {_read_entry(near[0])} (or its own name) and request that type."
    )


def params_invalid(kind: str, reader: Reader | None, said: str = PARAMS_INVALID, *, elsewhere: bool = False) -> str:
    """The message of a request whose parameters are refused: what was ``said`` about them, the example of its type and
    what to do next, as far as the contract's length allows. The entry is named only when the session can read it. What
    was refused ``elsewhere`` (by the runner or the hub) may need another step than new parameters, for example a review
    record that exists already: its own words come first there."""
    correct = "orrect the parameters and request it again"
    correct = f"Unless this refusal says otherwise, c{correct}" if elsewhere else f"C{correct}"
    if reader is None or kind not in reader.operations():
        return _fitting(said, f" {correct}.")
    shown = example(reader.rules.operations[kind])
    step = f"{correct}; {_read_entry(kind)} explains each of them."
    if shown is not None:
        message = f"{said} Example: {json.dumps(shown)}. {step}"
        if len(message) <= MAX_MESSAGE:
            return message
    return _fitting(said, f" {step}")


def _fitting(said: str, more: str) -> str:
    """What was said is never cut for the help."""
    return said + more if len(said) + len(more) <= MAX_MESSAGE else said
