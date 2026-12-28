"""U-RUN-quota (HOT-39, ADR-081 section 8, owner order of 2026-12-27): the account behind a login of the second agent
program. The reference is the hex SHA-256 of `openai-account:`, the account ID, `:` and the lower-case address of the
person who signed in, both read from the opened record alone; a login without one of them names no account."""

from __future__ import annotations

import base64
import hashlib
import json
from typing import Any

import pytest

from agent_runner.quota import account, program_account

ACCOUNT = "test-account-1"
ADDRESS = "seat@example.com"
REF = hashlib.sha256(f"openai-account:{ACCOUNT}:{ADDRESS}".encode()).hexdigest()


def token(claims: object) -> str:
    """An access token with these claims; nothing verifies its signature."""
    payload = base64.urlsafe_b64encode(json.dumps(claims).encode()).decode().rstrip("=")
    return f"header.{payload}.signature"


PROFILE = {program_account.PROFILE_CLAIM: {"email": ADDRESS}}
AUTH = {program_account.AUTH_CLAIM: {"chatgpt_account_id": ACCOUNT}}


@pytest.mark.parametrize(
    "body",
    [
        {"account_id": ACCOUNT, "email": ADDRESS},
        {"account_id": ACCOUNT, "email": "Seat@Example.com", "token": "opaque"},
        {"account_id": ACCOUNT, "token": token(PROFILE)},
        {"account_id": ACCOUNT, "token": token({"email": ADDRESS})},
        # the address the token names wins over the one the record keeps
        {"account_id": ACCOUNT, "email": "former@example.com", "token": token(PROFILE)},
        # a token pasted by its owner names both itself
        {"token": token({**PROFILE, **AUTH})},
    ],
)
def test_the_reference_of_a_login(body: dict[str, Any]) -> None:
    assert program_account.ref_of(body) == REF
    assert account.REF_RE.fullmatch(REF)


@pytest.mark.parametrize(
    "body",
    [
        {},
        {"account_id": ACCOUNT},
        {"account_id": ACCOUNT, "email": "no address"},
        {"account_id": "", "email": ADDRESS},
        {"account_id": 5, "email": ADDRESS},
        {"email": ADDRESS},
        {"email": ADDRESS, "token": token({program_account.AUTH_CLAIM: "x"})},
        {"email": ADDRESS, "token": token({program_account.AUTH_CLAIM: {}})},
        {"account_id": ACCOUNT, "token": token({program_account.PROFILE_CLAIM: "x"})},
    ],
)
def test_a_login_without_an_account_or_an_address_names_none(body: dict[str, Any]) -> None:
    assert program_account.ref_of(body) is None


@pytest.mark.parametrize("plan", ["plus", "team", "self_serve_business_usage_based"])
def test_the_plan_a_login_names(plan: str) -> None:
    named = {**AUTH[program_account.AUTH_CLAIM], "chatgpt_plan_type": plan}
    body = {"account_id": ACCOUNT, "token": token({**PROFILE, program_account.AUTH_CLAIM: named})}
    assert program_account.plan_of(body) == plan
    assert program_account.ref_of(body) == REF  # the plan is no part of the account


@pytest.mark.parametrize(
    "found",
    [
        "opaque",
        None,
        token(AUTH),
        token({program_account.AUTH_CLAIM: "x"}),
        *(token({program_account.AUTH_CLAIM: {"chatgpt_plan_type": bad}}) for bad in (None, 5, "", "a plan", "p" * 65)),
    ],
)
def test_a_login_that_names_no_plan_in_form_has_none(found: object) -> None:
    assert program_account.plan_of({"account_id": ACCOUNT, "token": found}) is None


def test_two_members_of_one_account_and_two_accounts_of_one_person_are_different() -> None:
    bodies = [
        {"account_id": ACCOUNT, "email": ADDRESS},
        {"account_id": ACCOUNT, "email": "other@example.com"},
        {"account_id": "test-account-2", "email": ADDRESS},
    ]
    assert len({program_account.ref_of(body) for body in bodies}) == 3


@pytest.mark.parametrize(
    ("previous", "fields", "other"),
    [
        ({"email": ADDRESS}, {"email": "Seat@Example.com"}, False),
        ({"email": ADDRESS}, {"email": "other@example.com"}, True),
        ({"email": ADDRESS}, {"email": None}, True),  # nobody can say that it is the same one
        ({"token": token(PROFILE)}, {"email": "other@example.com"}, True),
        ({"token": token(PROFILE)}, {"email": ADDRESS}, False),
        ({"email": None}, {"email": ADDRESS}, False),  # no former account is known
        ({"email": ADDRESS, "account_id": ACCOUNT}, {"email": ADDRESS, "account_id": "test-account-2"}, True),
        ({"account_id": ACCOUNT}, {"email": ADDRESS, "account_id": "test-account-2"}, True),
        ({"account_id": ACCOUNT}, {"email": ADDRESS, "account_id": ACCOUNT}, False),
        ({"account_id": ACCOUNT}, {"email": ADDRESS}, False),
        ({}, {"email": ADDRESS, "account_id": ACCOUNT}, False),
    ],
)
def test_a_login_of_another_account(previous: dict[str, Any], fields: dict[str, Any], other: bool) -> None:
    assert program_account.other_account(previous, fields) is other


@pytest.mark.parametrize(
    ("body", "login"),
    [
        ({"token": "opaque"}, True),
        ({"account_id": ACCOUNT}, True),
        ({"relogin": "renewal_refused"}, True),
        ({"email": ADDRESS, "name": "Seat", "token": None}, False),
        ({}, False),
    ],
)
def test_a_record_that_holds_or_held_a_login(body: dict[str, Any], login: bool) -> None:
    assert program_account.was_logged_in(body) is login


@pytest.mark.parametrize(
    "found",
    [
        None,
        5,
        "opaque",
        "one.two",
        "header.%%%.signature",
        "header.e30.signature.more",
        token(["a list"]),
        "header." + base64.urlsafe_b64encode(b"\xff\xfe").decode() + ".signature",
        "header." + "A" * (program_account.TOKEN_PART_MAX + 1) + ".signature",
    ],
)
def test_a_token_that_is_no_readable_jwt_has_no_claims(found: object) -> None:
    assert program_account.claims(found) is None
    assert program_account.token_address(found) is None
