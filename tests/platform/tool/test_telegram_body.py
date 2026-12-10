"""The agent tool's check of a `telegram_bot` body (`agent_platform.credentials.valid_telegram_bot`, ADR-706) against
`contracts/credentials/telegram_bot.json`: it accepts every valid fixture of the contract and refuses every invalid
one, and it adds the two rules the schema cannot state - the `bot_id` is the number before the colon of the token, and
no Telegram account is linked twice. The kind is one of the agent tool's credential kinds."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from agent_platform import credentials

REPO_ROOT = Path(__file__).resolve().parents[3]
FIXTURES = REPO_ROOT / "contracts" / "fixtures" / "credentials" / "telegram_bot"
TOKEN = "123456789:FAKE-test-token-not-real-000000000000"
ACCOUNT = {"user_id": 100000001, "chat_id": 100000001, "linked_at": "2026-12-07T10:00:00.000Z"}
BODY: dict[str, Any] = {
    "token": TOKEN,
    "bot_id": 123456789,
    "bot_username": "example_orchestrator_bot",
    "accounts": [ACCOUNT],
    "notice_confirmed_at": "2026-12-07T09:58:00.000Z",
}


def _fixtures(kind: str) -> list[Path]:
    return sorted((FIXTURES / kind).glob("*.json"))


def test_the_kind_is_known() -> None:
    assert "telegram_bot" in credentials.KINDS
    assert credentials.BODY_CHECKS["telegram_bot"] is credentials.valid_telegram_bot


@pytest.mark.parametrize("path", _fixtures("valid"), ids=lambda path: path.stem)
def test_every_valid_fixture_of_the_contract_is_accepted(path: Path) -> None:
    assert credentials.valid_body("telegram_bot", json.loads(path.read_text(encoding="utf-8"))) is True


@pytest.mark.parametrize("path", _fixtures("invalid"), ids=lambda path: path.stem)
def test_every_invalid_fixture_of_the_contract_is_refused(path: Path) -> None:
    assert credentials.valid_body("telegram_bot", json.loads(path.read_text(encoding="utf-8"))) is False


def test_the_fixtures_exist() -> None:
    assert len(_fixtures("valid")) >= 2
    assert len(_fixtures("invalid")) >= 6


@pytest.mark.parametrize(
    ("change", "valid"),
    [
        ({}, True),
        ({"bot_username": None, "accounts": []}, True),
        ({"accounts": [{**ACCOUNT, "user_id": n, "chat_id": n} for n in range(1, 11)]}, True),
        # the rules the schema cannot state
        ({"bot_id": 123456780}, False),
        # the number before the colon, leading zeros too (as the runner and the web read it)
        ({"token": "0123456789:FAKE-test-token-not-real-000000000000"}, True),
        ({"token": "0123456789:FAKE-test-token-not-real-000000000000", "bot_id": 1234567890}, False),
        ({"accounts": [ACCOUNT, {**ACCOUNT, "chat_id": 100000002}]}, False),
        # the token
        ({"token": 123456789}, False),
        ({"token": "1234:FAKE-test-token-not-real-000000000000"}, False),
        ({"token": "123456789:short"}, False),
        ({"token": TOKEN + "\n"}, False),
        ({"token": "123456789:FAKE test token not real 0000000000"}, False),
        # the bot
        ({"bot_id": True}, False),
        ({"bot_id": 0}, False),
        ({"bot_id": 123456789.0}, False),
        ({"bot_username": "abc"}, False),
        ({"bot_username": "@example_bot"}, False),
        ({"bot_username": 7}, False),
        # the accounts
        ({"accounts": {"user_id": 1}}, False),
        ({"accounts": [{**ACCOUNT, "user_id": n, "chat_id": n} for n in range(1, 12)]}, False),
        ({"accounts": ["100000001"]}, False),
        ({"accounts": [{**ACCOUNT, "first_name": "Example"}]}, False),
        ({"accounts": [{"user_id": 100000001, "chat_id": 100000001}]}, False),
        ({"accounts": [{**ACCOUNT, "user_id": 0}]}, False),
        ({"accounts": [{**ACCOUNT, "chat_id": -100000001}]}, False),
        ({"accounts": [{**ACCOUNT, "linked_at": "yesterday"}]}, False),
        # the notice
        ({"notice_confirmed_at": "2026-12-07"}, False),
        ({"notice_confirmed_at": None}, False),
        # the key set
        ({"webhook": "https://example.com/hook"}, False),
    ],
)
def test_a_body_follows_the_contract_and_its_two_rules(change: dict[str, Any], valid: bool) -> None:
    assert credentials.valid_body("telegram_bot", {**BODY, **change}) is valid


@pytest.mark.parametrize("field", sorted(credentials.TELEGRAM_FIELDS))
def test_every_field_is_required(field: str) -> None:
    assert credentials.valid_body("telegram_bot", {k: v for k, v in BODY.items() if k != field}) is False


def test_a_body_that_is_no_object_is_refused() -> None:
    assert credentials.valid_body("telegram_bot", [BODY]) is False
