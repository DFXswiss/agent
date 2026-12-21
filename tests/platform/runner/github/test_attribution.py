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
COMBINING_AFTER = "claude\u0345x"
"""A trusted token followed by the combining character U+0345: no word character, so a boundary for `\\b`, yet the
guard's case-insensitive `re` also matches it as U+0399, U+03B9 or U+1FBE, which are letters."""
COMBINING_BEFORE = "x\u0345claude"
"""The same character before a trusted token."""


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


def test_an_entry_the_guard_matches_otherwise_than_casefold_is_never_dropped() -> None:
    """`str.casefold` maps the ligature U+FB06 to `st`; the guard's `re` does not, so `miﬆral` is a rule of its
    own, and the merged patterns still flag what the variable alone flags."""
    ligature = "miﬆral"
    assert ligature.casefold() == "mistral"
    assert "mistral" in attribution.TRUSTED["tool_tokens"]
    variable = json.dumps(
        {
            "tool_tokens": [ligature],
            "session_headers": [f"{ligature.capitalize()}-Session"],
            "noreply_emails": [f"noreply@{ligature}.ai"],
        }
    )
    data = json.loads(attribution.merged(variable).value)
    assert data["tool_tokens"][-1] == ligature
    assert data["session_headers"][-1] == f"{ligature.capitalize()}-Session"
    assert data["noreply_emails"][-1] == f"noreply@{ligature}.ai"
    alone = a38_guard.parse_attribution_patterns(variable)
    merged = a38_guard.parse_attribution_patterns(attribution.merged(variable).value)
    trusted = a38_guard.parse_attribution_patterns(attribution.TRUSTED_PATTERNS.value)
    text = f"Co-Authored-By: {ligature} <bot@example.com>"
    assert not a38_guard.find_tool_attribution(text, source="PR body", patterns=trusted)  # only the variable's rule
    assert a38_guard.find_tool_attribution(text, source="PR body", patterns=alone)
    assert a38_guard.find_tool_attribution(text, source="PR body", patterns=merged)
    assert a38_guard.find_tool_attribution(ligature, source="commit author", patterns=merged)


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
        "re",
        "collections.abc",
        "dataclasses",
        "typing",
        "agent_runner.github",
        "agent_cli.a38_guard",
    }


# -- every rule the guard enforces on the patterns, and every rule of the vendor list ----------------------------------


def test_the_trusted_set_meets_every_rule_the_guard_enforces_on_attribution_patterns() -> None:
    """The guard's rules one by one (`agent_cli.a38_guard._attribution_entries`, `docs/a38-guard.md`), not only its
    parser's verdict."""
    data = json.loads(attribution.TRUSTED_PATTERNS.value)
    assert set(data) == set(a38_guard._ATTRIBUTION_PATTERN_KEYS)  # every key, no other
    for key in a38_guard._ATTRIBUTION_PATTERN_KEYS:
        entries = data[key]
        assert isinstance(entries, list), key
        assert entries, key  # a non-empty list
        assert len(entries) <= a38_guard._MAX_ATTRIBUTION_ENTRIES, key
        for entry in entries:
            assert isinstance(entry, str), (key, entry)
            assert entry, key
            assert len(entry) <= a38_guard._MAX_ATTRIBUTION_ENTRY_CHARS, (key, entry)
            assert not any(char.isspace() for char in entry), (key, entry)
    assert all(a38_guard._ATTRIBUTION_TOKEN_SHAPE_RE.fullmatch(token) for token in data["tool_tokens"])
    assert all(":" not in header for header in data["session_headers"])
    assert all("@" in address for address in data["noreply_emails"])


def test_every_rule_of_the_vendor_list_is_represented() -> None:
    """Each name of `vendor_names.TERMS` (prefix names, word names and the chat model family) is a token and a session
    header, and each of `vendor_names.AI_DOMAINS` has its no-reply addresses - matched as the guard matches them."""
    patterns = a38_guard.parse_attribution_patterns(attribution.TRUSTED_PATTERNS.value)
    assert set(vendor_names.TERMS) == {*vendor_names.PREFIX_TERMS, *vendor_names.WORD_TERMS, "gpt"}
    for term in vendor_names.TERMS:
        assert patterns.tool_word.search(f"Co-Authored-By {term.upper()}"), term
        assert patterns.session_header.search(f"{term.capitalize()}-Session: x"), term
    for domain in vendor_names.AI_DOMAINS:
        for box in attribution.MAILBOXES:
            assert patterns.noreply_email.fullmatch(f"{box}@{domain}".upper()), domain


def test_an_unverifiable_or_acknowledged_source_has_a_version_of_its_own() -> None:
    trusted = attribution.TRUSTED_PATTERNS
    hidden = attribution.unverified("why")
    covered = attribution.acknowledged(trusted.version)
    assert (hidden.value, hidden.unverifiable, covered.value, covered.unverifiable) == (
        trusted.value,
        "why",
        trusted.value,
        "",
    )
    assert len({trusted.version, hidden.version, covered.version, attribution.acknowledged("0" * 64).version}) == 4


def test_uncovered_counts_entries_as_the_guard_matches_them() -> None:
    variable = {
        "tool_tokens": [
            "claude",
            "OPENAI",
            "my-codex-helper",
            "claudex",
            "zorbtool",
            COMBINING_AFTER,
            COMBINING_BEFORE,
        ],
        "session_headers": ["CLAUDE-SESSION", "Zorb-Session", "Claude-Session-Id"],
        "noreply_emails": [
            "noreply@anthropic.com",
            "bot@anthropic.com",
            "@anthropic.com",
            "xnoreply@anthropic.com",
            "noreply@anthropic.com.example",
            "noreply@anthropic.community",
        ],
    }
    # covered: a trusted token inside the entry bounded by its start or end or an ASCII non-word character (a
    # non-ASCII neighbour such as U+0345 is no boundary); an equal header; an equal address (as a whole: an address
    # that only contains a trusted one is uncovered)
    assert attribution.uncovered(variable) == {
        "tool_tokens": (7, 4),
        "session_headers": (3, 2),
        "noreply_emails": (6, 5),
    }


@pytest.mark.parametrize(
    ("entry", "text"),
    [
        (COMBINING_AFTER, "Co-Authored-By: claude\u03b9x <a@b.c>"),
        (COMBINING_AFTER, "Co-Authored-By: claude\u0399x <a@b.c>"),
        (COMBINING_BEFORE, "Co-Authored-By: x\u03b9claude <a@b.c>"),
    ],
)
def test_a_token_next_to_a_non_ascii_non_word_character_is_never_covered(entry: str, text: str) -> None:
    """The guard with the variable flags a trailer the trusted set alone does not, so the entry is uncovered."""
    variable = {"tool_tokens": [entry], "session_headers": ["Zorb-Session"], "noreply_emails": ["noreply@zorb.example"]}
    alone = a38_guard.parse_attribution_patterns(json.dumps(variable))
    trusted = a38_guard.parse_attribution_patterns(attribution.TRUSTED_PATTERNS.value)
    assert a38_guard.find_tool_attribution(text, source="PR body", patterns=alone)
    assert not a38_guard.find_tool_attribution(text, source="PR body", patterns=trusted)
    assert attribution.uncovered(variable)["tool_tokens"] == (1, 1)
