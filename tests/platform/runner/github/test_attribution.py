"""ADR-871, addendum of 2026-12-19: the approval gate's trusted attribution patterns, derived from the reviewed vendor
list (`vendor_names`), valid for the A38 guard, versioned, and merged with a readable variable without dropping it."""

from __future__ import annotations

import ast
import hashlib
import inspect
import json

import pytest

from agent_cli import a38_guard
from agent_runner.github import attribution, vendor_names

LIMIT = 50
"""The guard's limit of entries per key (`docs/a38-guard.md`, "Attribution patterns")."""


def test_the_derived_patterns_are_valid_for_the_guard_and_never_empty() -> None:
    value = attribution.TRUSTED_PATTERNS.value
    a38_guard.parse_attribution_patterns(value)  # raises on anything the guard refuses
    data = json.loads(value)
    assert tuple(data) == attribution.KEYS
    for key in attribution.KEYS:
        assert data[key], key
        # room for a readable variable of the adopters' size next to the trusted entries
        assert len(data[key]) <= LIMIT // 2, key


def test_the_derived_patterns_follow_the_vendor_list() -> None:
    data = attribution.TRUSTED
    assert data["tool_tokens"] == list(dict.fromkeys(vendor_names.TERMS))
    assert {f"{term}-session" for term in vendor_names.TERMS} == {header.lower() for header in data["session_headers"]}
    for domain in vendor_names.AI_DOMAINS:
        assert f"noreply@{domain}" in data["noreply_emails"]
        assert f"no-reply@{domain}" in data["noreply_emails"]


def test_the_derived_patterns_flag_a_vendors_attribution() -> None:
    patterns = a38_guard.parse_attribution_patterns(attribution.TRUSTED_PATTERNS.value)

    def found(text: str) -> list[str]:
        return a38_guard.find_tool_attribution(text, source="body", patterns=patterns)

    assert found("Co-Authored-By: Claude <someone@example.com>") == ["body: AI co-author trailer"]
    assert found("Co-Authored-By: Helper <noreply@anthropic.com>") == ["body: AI co-author trailer"]
    assert found("Co-Authored-By: Helper <NoReply@OpenAI.com>") == ["body: AI co-author trailer"]
    assert found("Claude-Session: abc") == ["body: AI session header"]
    assert found("Generated with Codex") == ["body: generated-with banner"]
    assert found("Co-Authored-By: Alice <alice@example.com>\nA plain change.") == []


def test_the_version_is_the_digest_of_the_exact_value() -> None:
    trusted = attribution.TRUSTED_PATTERNS
    assert trusted.version == hashlib.sha256(trusted.value.encode()).hexdigest()
    assert attribution.merged(None) is trusted
    assert attribution.canonical(json.loads(trusted.value)) == trusted.value  # stable: a fixed order, no spaces


def test_a_readable_variable_is_added_key_by_key_without_duplicates() -> None:
    variable = json.dumps(
        {"tool_tokens": ["zorbtool", "CLAUDE"], "session_headers": ["Zorb-Session"], "noreply_emails": ["n@z.example"]}
    )
    merged = attribution.merged(variable)
    data = json.loads(merged.value)
    assert data["tool_tokens"] == [*attribution.TRUSTED["tool_tokens"], "zorbtool"]  # case-insensitive duplicate
    assert data["session_headers"] == [*attribution.TRUSTED["session_headers"], "Zorb-Session"]
    assert data["noreply_emails"] == [*attribution.TRUSTED["noreply_emails"], "n@z.example"]
    assert merged.version != attribution.TRUSTED_PATTERNS.version
    a38_guard.parse_attribution_patterns(merged.value)


@pytest.mark.parametrize(
    ("variable", "detail"),
    [
        ("", "AI attribution patterns are not configured"),
        ("not json", "AI attribution patterns are invalid: not valid JSON"),
        ('{"tool_tokens": ["a"]}', "AI attribution patterns are invalid: missing key"),
        (
            json.dumps(
                {"tool_tokens": [f"t{n}" for n in range(LIMIT)], "session_headers": ["h"], "noreply_emails": ["@"]}
            ),
            "AI attribution patterns are invalid: tool_tokens has more than 50 entries",
        ),
    ],
)
def test_an_invalid_variable_or_a_union_over_the_limits_fails_closed(variable: str, detail: str) -> None:
    """Never dropped and never passed: the guard refuses the value it is handed with its own reason."""
    merged = attribution.merged(variable)
    assert merged.version != attribution.TRUSTED_PATTERNS.version
    with pytest.raises(a38_guard.AttributionPatternsError) as refused:
        a38_guard.parse_attribution_patterns(merged.value)
    assert str(refused.value).startswith(detail)


def test_the_derivation_is_pure() -> None:
    """No request, no database and no clock: the module imports only the vendor list and the standard library, and
    the guard's validator lazily (100 ms rule, ADR-1191: nothing in a request path)."""
    tree = ast.parse(inspect.getsource(attribution))
    imported = {
        node.module if isinstance(node, ast.ImportFrom) else alias.name
        for node in ast.walk(tree)
        if isinstance(node, ast.Import | ast.ImportFrom)
        for alias in node.names
    }
    assert imported == {
        "__future__",
        "hashlib",
        "json",
        "collections.abc",
        "dataclasses",
        "agent_runner.github",
        "agent_cli.a38_guard",
    }
