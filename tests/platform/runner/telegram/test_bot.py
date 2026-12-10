"""ADR-706 section 2 as the bridge reads it: a `telegram_bot` body of another form than the contract's is `invalid`,
and the token goes into the client only."""

from __future__ import annotations

import json
import re
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest

from agent_guest import orchestrator as guest_orchestrator
from agent_hub.agents.store import PAIRING_SECONDS
from agent_hub.http.readlog import READ_WINDOW_SECONDS
from agent_hub.requests import store as hub_requests
from agent_hub.telegram import store as hub_store
from agent_runner.credentials.cache import CredentialUnavailable
from agent_runner.guestlink import client as guestlink
from agent_runner.requests import service
from agent_runner.telegram import bot, forms

from ..credentials.kit import ALICE
from .support import BOT_ID, CHAT, LINKED_AT, TOKEN, USER, Rig, bot_body, run

GOOD = {"user_id": USER, "chat_id": CHAT, "linked_at": LINKED_AT}


@pytest.mark.parametrize(
    "change",
    [
        {"token": "not a token"},
        {"token": 7},
        {"bot_id": 7},
        {"bot_id": True},
        {"bot_id": 0},
        {"token": f"{2**53}:FAKE-test-token-not-real-000000000000", "bot_id": 2**53},  # above the largest bot ID
        {"token": "1" * 16 + ":FAKE-test-token-not-real-000000000000", "bot_id": int("1" * 16)},  # 16 digits
        {"token": "1" * 17 + ":FAKE-test-token-not-real-000000000000", "bot_id": int("1" * 17)},  # 17 digits
        {"accounts": "none"},
        {"accounts": [GOOD] * 11},
        {"accounts": ["x"]},
        {"accounts": [{**GOOD, "user_id": 0}]},
        {"accounts": [{**GOOD, "chat_id": True}]},
        {"accounts": [{**GOOD, "linked_at": 7}]},
        {"accounts": [{**GOOD, "linked_at": "yesterday"}]},
        {"accounts": [GOOD, {**GOOD, "chat_id": 9}]},
    ],
)
def test_a_body_of_another_form_is_invalid(change: dict[str, Any]) -> None:
    with pytest.raises(CredentialUnavailable) as raised:
        bot.checked({**bot_body(), **change})
    assert raised.value.reason == "invalid"
    assert TOKEN not in repr(raised.value)
    assert TOKEN not in str(raised.value.args)


def test_the_metadata_of_a_body() -> None:
    token, bot_id, accounts = bot.checked(bot_body())
    assert (token, bot_id) == (TOKEN, BOT_ID)
    longest = int("9" * 15)  # the longest bot ID of the token pattern: 15 digits, below `MAX_BOT_ID`
    assert longest < forms.MAX_BOT_ID
    largest = f"{longest}:FAKE-test-token-not-real-000000000000"
    assert bot.checked({**bot_body(), "token": largest, "bot_id": longest})[1] == longest
    padded = "0012345:FAKE-test-token-not-real-000000000000"  # the number before the colon, as the contract's fixture
    assert bot.checked({**bot_body(), "token": padded, "bot_id": 12345})[1] == 12345
    found = bot.Bot(version=1, bot_id=bot_id, accounts=accounts)
    assert found.account(USER) == bot.Account(USER, CHAT, LINKED_AT)
    assert found.account(CHAT + 1) is None
    assert TOKEN not in repr(found)
    assert bot.username_of(bot_body()) == "fake_test_bot"
    assert bot.username_of({**bot_body(), "bot_username": None}) is None


def test_the_record_for_one_block(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    async def body(rig: Rig) -> None:
        assert await bot.version(rig.context, ALICE) is None
        await rig.record(version=3)
        assert await bot.version(rig.context, ALICE) == 3
        async with bot.opened(rig.context, ALICE) as (found, client):
            assert (found.version, found.bot_id, found.username) == (3, BOT_ID, "fake_test_bot")
            assert client.bot_id == BOT_ID
            assert TOKEN not in repr(client)
        with pytest.raises(RuntimeError):  # closed after the block: the token is gone
            await client.get_me()

    run(store_dsn, monkeypatch, body)


def _check_list(sql: str) -> tuple[str, ...]:
    """The values of the first `CHECK (state IN (...))` of a migration."""
    found = re.search(r"CHECK \(state IN \(([^)]*)\)\)", sql)
    assert found is not None
    return tuple(item.strip().strip("'") for item in found.group(1).split(","))


def test_the_states_and_the_account_limit_are_defined_once() -> None:
    """`forms.STATES` and `forms.MAX_ACCOUNTS` serve the runner and the tool; every copy a module cannot import is
    compared with an independent source: the contracts, the state CHECKs of both migrations, the hub's own list (it
    imports no runner code) and the web client's limit (its state list has a contract test of its own)."""
    root = Path(__file__).resolve().parents[4]
    status = json.loads((root / "contracts" / "api" / "me-telegram-get.response.json").read_text())
    record = json.loads((root / "contracts" / "credentials" / "telegram_bot.json").read_text())
    runner_sql = (root / "src" / "agent_runner" / "store" / "migrations" / "0077_telegram.sql").read_text()
    hub_sql = (root / "src" / "agent_hub" / "db" / "migrations" / "0099_telegram_bot.sql").read_text()
    states = tuple(status["$defs"]["telegram"]["properties"]["state"]["enum"])
    assert forms.STATES == hub_store.STATES == states == _check_list(runner_sql) == _check_list(hub_sql)
    web = (root / "web" / "src" / "core" / "credentials" / "telegram-body.ts").read_text()
    limit = re.search(r"export const MAX_ACCOUNTS = ([0-9]+);", web)
    assert limit is not None
    assert forms.MAX_ACCOUNTS == record["properties"]["accounts"]["maxItems"] == int(limit.group(1))
    assert record["properties"]["token"]["pattern"] == f"^{forms.TOKEN_PATTERN.replace('(', '').replace(')', '')}$"


def test_the_counter_window_is_defined_once() -> None:
    """`forms.COUNTER_WINDOW_S` is the one window of the counters: the bridge holds higher counters alone that long
    (`bridge.outgoing`), and the hub, which audits every counter change and imports no runner code, names it with its
    value in the contracts of the status and of its audit row (the hub's tests use the constant itself)."""
    root = Path(__file__).resolve().parents[4]
    named = f"window of {forms.COUNTER_WINDOW_S} s (agent_runner.telegram.forms.COUNTER_WINDOW_S"
    for contract in ("api/device-telegram-put.request.json", "audit/telegram.status.json"):
        assert named in json.loads((root / "contracts" / contract).read_text())["description"], contract
    hub = (root / "src" / "agent_hub" / "telegram" / "store.py").read_text()
    assert f"`agent_runner.telegram.forms.COUNTER_WINDOW_S` ({forms.COUNTER_WINDOW_S} s" in " ".join(hub.split())


def test_the_counter_window_is_the_hub_audit_window_of_repeats() -> None:
    """ADR-063 section 3: the hub folds the repeats of an audit row into one `audit.repeat` per
    `agent_hub.http.readlog.READ_WINDOW_SECONDS`; the runner, which imports no hub code, holds higher counters alone for
    `forms.COUNTER_WINDOW_S`. Two jobs, one length: a stranger who writes to the bot changes the hub's audit at most
    once per window that long (the `telegram.status` rows themselves are never folded: each carries other counters)."""
    assert forms.COUNTER_WINDOW_S == READ_WINDOW_SECONDS


def test_the_read_limit_of_a_telegram_text_outlasts_the_guests_tool_run() -> None:
    """The runner waits for a Telegram text handed to the guest as long as the guest runs the agent tool
    (`agent_guest.orchestrator.TOOL_TIMEOUT_SECONDS`) plus the margin of its answer - longer than the orchestrator keys
    call (`ORCHESTRATOR_TIMEOUT_S`), whose job is another."""
    assert guestlink.TELEGRAM_TIMEOUT_S == guest_orchestrator.TOOL_TIMEOUT_SECONDS + guestlink.TELEGRAM_MARGIN_S
    assert guestlink.TELEGRAM_TIMEOUT_S > guestlink.ORCHESTRATOR_TIMEOUT_S


def test_the_link_window_is_the_hub_pairing_window() -> None:
    """ADR-706 section 3: a `telegram.link` request lives the hub's existing window of a one-time code a person carries
    elsewhere, `agent_hub.agents.store.PAIRING_SECONDS`, in the hub (`TTL_BY_KIND`) and in the runner, which imports no
    hub code (`agent_runner.requests.service.EXPIRY_BY_KIND`)."""
    assert hub_requests.TTL_BY_KIND[forms.LINK_KIND] == timedelta(seconds=PAIRING_SECONDS)
    assert service.EXPIRY_BY_KIND[forms.LINK_KIND] == PAIRING_SECONDS


DEVIATION = (
    "The deviation from E-62 / ADR-538 named in ADR-706 (open owner decision): the runner device that serves the"
    " hosted orchestrator holds the bot token in plaintext, writes new versions of the `telegram_bot` record and"
    " handles the Telegram chat texts in plaintext; ADR-538 already places the bridge, its token and `telegram.link` at"
    " the central executor (Summary, §1, §4), only their package step (a §2 row and an entry in P4) waits for the"
    " owner's decision, and the deviation ends at the latest with P6, whose strip removes the credential cache the"
    " bridge reads the record through; the chat texts it handles are session content under ADR-538 §4a / P7"
    " (D-538-3)."
)
DEVIATION_PLACES = (
    "docs/platform/spec/05-runner.md",
    "docs/platform/spec/03-api.md",
    "src/agent_runner/telegram/bot.py",
    "src/agent_runner/telegram/bridge.py",
    "src/agent_runner/telegram/client.py",
    "src/agent_runner/telegram/linking.py",
    "src/agent_runner/telegram/inbound.py",
    "src/agent_runner/telegram/mirror.py",
    "src/agent_runner/guestlink/client.py",
    "src/agent_runner/credentials/cache.py",
    "src/agent_hub/requests/store.py",
    "src/agent_hub/credentials/routes.py",
    "src/agent_hub/telegram/routes.py",
    "src/agent_hub/db/migrations/0099_telegram_bot.sql",
    "contracts/changes/ADR-706.md",
)


def test_every_place_of_the_deviation_names_it_with_one_sentence() -> None:
    """ADR-706 "Deviation from E-62 / ADR-538": the spec, the runner's Telegram modules and the hub code that lets a
    runner device write the record name the deviation with one identical sentence (whitespace, `--` comment marks and
    `>` quote marks aside): the token, the record writes and the plaintext chat texts."""
    root = Path(__file__).resolve().parents[4]
    for place in DEVIATION_PLACES:
        text = re.sub(r"\n(?:-- ?|> ?)", "\n", (root / place).read_text())
        assert DEVIATION in " ".join(text.split()), place


VOICE_DEVIATION = (
    "(D-538-3). ADR-835 widens it: the same device downloads a linked account's voice messages with the token"
    " (`getFile` and the download) and carries the audio in memory, for the one hand-over only, to the orchestrator's"
    " guest, which transcribes it offline; the transcript becomes the prompt."
)
"""ADR-835 (Telegram step 2): the sentence that follows the deviation's own wherever it stands."""
UNCHANGEABLE = frozenset({"src/agent_hub/db/migrations/0099_telegram_bot.sql"})
"""A migration on the base branch keeps its bytes: it names the deviation as it stood then."""
DEVIATION_PROSE_PLACES = (
    "docs/platform/adr/320-hosted-orchestrator.md",
    "docs/platform/spec/11-agent-access.md",
    "docs/platform/spec/04-crypto.md",
    "src/agent_runner/telegram/media.py",
    "contracts/changes/ADR-835.md",
)
"""Places that state the deviation in their own words (ADR-320 §3, the agent access spec, the threat table of the
crypto spec, the module of the voice messages and the contract change of ADR-835), ending with the same "(D-538-3)."
as the sentence of `DEVIATION`: their widening is the same sentence."""


def test_every_place_of_the_deviation_names_its_widening_by_the_voice_messages() -> None:
    """ADR-835 widens the deviation by the voice messages the device downloads and carries to the guest: every place
    that names the deviation names that too, right after it - but a migration, whose bytes never change."""
    root = Path(__file__).resolve().parents[4]
    for place in DEVIATION_PLACES + DEVIATION_PROSE_PLACES:
        text = " ".join(re.sub(r"\n(?:-- ?|> ?)", "\n", (root / place).read_text()).split())
        assert (VOICE_DEVIATION in text) == (place not in UNCHANGEABLE), place
    assert set(DEVIATION_PLACES) >= UNCHANGEABLE
