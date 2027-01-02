"""U-HUB-config: the fail-closed configuration of 03-api.md section 2."""

from __future__ import annotations

import copy
import itertools
import json
import re
from collections.abc import Iterator
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from agent_hub.agents import programs
from agent_hub.config import (
    BLOB_STORE_DIR,
    DEFAULT_STATIC_DIR,
    GUEST_CHANGES_MAX,
    KNOWN_VARIABLES,
    CatalogInvalid,
    ConfigError,
    SubagentLimits,
    load_config,
    parse_model_catalog,
    parse_public_url,
)
from tests.platform.contracts.harness import Contracts, load_json
from tests.platform.hub.conftest import TEST_MODEL_CATALOG, contracts_registry, hub_environ

SECRET_SEED = "4a" * 32
MODEL_ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/@+-]{0,127}")
"""A model ID of the contract (`contracts/common.json#/$defs/model_id`)."""


def refused(environ: dict[str, str]) -> str:
    with pytest.raises(ConfigError) as error:
        load_config(environ)
    return str(error.value)


def test_complete_configuration() -> None:
    config = load_config(hub_environ())
    assert config.public.origin == "http://localhost:8788"
    assert config.public.rp_id == "localhost"
    assert config.public.host == "localhost:8788"
    assert config.database.role == "writer"
    assert config.bind_host == "127.0.0.1"
    assert config.bind_port == 8788
    assert config.static_dir == DEFAULT_STATIC_DIR
    assert config.device_online_seconds == 30
    assert config.context_max_object_bytes == 32 * 1024**2  # ADR-111 addendum 2026-12-08
    assert config.context_keep == 1  # only the newest checkpoint (HOT-37, ADR-111 section 1)
    assert config.context_org_bytes == 200 * 1024**3
    # the storage bounds (HOT-37, ADR-111; addendum 2026-12-07)
    assert config.context_closed_days == 30
    assert config.data_volume_dir is None
    assert config.log_keep == 500
    assert config.log_org_bytes == 100 * 1024**3
    assert config.log_max_object_bytes == 8 * 1024**3  # a log keeps the object limit it had before the 32 MiB
    assert config.platform_budget_usd_per_org_day is None
    assert config.model_catalog.platform_default == "deepseek/deepseek-v4.1-flash-1017"
    assert config.signer().key_id == "hub-test"
    assert SECRET_SEED not in repr(config)
    assert "0" * 64 not in repr(config)


def test_optional_values(tmp_path: Path) -> None:
    config = load_config(
        hub_environ(
            AGENT_HUB_PORT="20240",
            AGENT_HUB_STATIC_DIR=str(tmp_path),
            AGENT_HUB_DEVICE_ONLINE_SECONDS="45",
            AGENT_HUB_CONTEXT_MAX_OBJECT_BYTES="1048576",
            AGENT_HUB_CONTEXT_KEEP="5",
            AGENT_HUB_CONTEXT_ORG_BYTES="9007199254740991",
            AGENT_HUB_LOG_KEEP="999999",
            AGENT_HUB_LOG_ORG_BYTES="1",
            AGENT_HUB_LOG_MAX_OBJECT_BYTES="268435456",
            AGENT_HUB_PLATFORM_BUDGET_USD_PER_ORG_DAY="12.5",
            AGENT_HUB_HOST="localhost",
        )
    )
    assert config.bind_port == 20240
    assert config.static_dir == tmp_path.resolve()
    assert config.device_online_seconds == 45
    assert config.context_max_object_bytes == 1048576
    assert config.context_keep == 5
    assert config.context_org_bytes == 2**53 - 1
    assert (config.log_keep, config.log_org_bytes) == (999_999, 1)
    assert config.log_max_object_bytes == 256 * 1024**2
    assert config.platform_budget_usd_per_org_day == Decimal("12.5")
    assert config.bind_host == "localhost"


def test_storage_settings() -> None:
    """HOT-37, ADR-111: the retention of closed tasks is a setting of 1 to 3650 days."""
    assert load_config(hub_environ(AGENT_HUB_CONTEXT_CLOSED_DAYS="3650")).context_closed_days == 3650
    assert load_config(hub_environ(AGENT_HUB_CONTEXT_CLOSED_DAYS="1")).context_closed_days == 1


def test_the_bound_of_a_slow_request() -> None:
    """The line `hub.slow` and the stall of the event loop start at 1000 ms unless set (1 to 600000 ms)."""
    assert load_config(hub_environ()).slow_request_ms == 1000
    assert load_config(hub_environ(AGENT_HUB_SLOW_REQUEST_MS="250")).slow_request_ms == 250
    assert load_config(hub_environ(AGENT_HUB_SLOW_REQUEST_MS="600000")).slow_request_ms == 600_000
    assert load_config(hub_environ(AGENT_HUB_SLOW_REQUEST_MS="")).slow_request_ms == 1000


def test_the_origin_of_the_relay() -> None:
    """ADR-4674: without the address of the relay process the data between two devices keeps to the device sockets."""
    assert load_config(hub_environ()).relay_origin is None
    assert load_config(hub_environ(AGENT_HUB_RELAY_ORIGIN="")).relay_origin is None
    origin = "wss://relay.example.test"
    assert load_config(hub_environ(AGENT_HUB_RELAY_ORIGIN=origin)).relay_origin == origin


def test_the_directory_of_the_blob_store(tmp_path: Path) -> None:
    """ADR-5846: an existing absolute directory, else refused; without it the process has no store (`agent-hub serve`
    then refuses to start, `tests/platform/hub/core/test_cli.py`)."""
    assert BLOB_STORE_DIR in KNOWN_VARIABLES
    assert load_config(hub_environ(AGENT_HUB_BLOB_STORE_DIR=str(tmp_path))).blob_store_dir == tmp_path.resolve()
    assert load_config(hub_environ(AGENT_HUB_BLOB_STORE_DIR="")).blob_store_dir is None
    message = "AGENT_HUB_BLOB_STORE_DIR must be the absolute path of an existing directory"
    assert refused(hub_environ(AGENT_HUB_BLOB_STORE_DIR="relative/dir")) == message
    assert refused(hub_environ(AGENT_HUB_BLOB_STORE_DIR=str(tmp_path / "missing"))) == message


def test_the_data_volume_directory(tmp_path: Path) -> None:
    """ADR-111 addendum 2026-12-07: an existing absolute directory on the database's file system, else refused."""
    assert load_config(hub_environ(AGENT_HUB_DATA_VOLUME_DIR=str(tmp_path))).data_volume_dir == tmp_path.resolve()
    assert load_config(hub_environ(AGENT_HUB_DATA_VOLUME_DIR="")).data_volume_dir is None
    message = "AGENT_HUB_DATA_VOLUME_DIR must be the absolute path of an existing directory"
    assert refused(hub_environ(AGENT_HUB_DATA_VOLUME_DIR="relative/dir")) == message
    assert refused(hub_environ(AGENT_HUB_DATA_VOLUME_DIR=str(tmp_path / "missing"))) == message


def test_scheduler_settings(tmp_path: Path) -> None:
    """ADR-075 section 7: the refusal rule is a setting with generous defaults; 0 means no hold."""
    config = load_config(hub_environ())
    assert (config.capacity_refusals, config.refusal_hold_seconds, config.retired) == (3, 60, ())
    config = load_config(hub_environ(AGENT_HUB_CAPACITY_REFUSALS="5", AGENT_HUB_REFUSAL_HOLD_SECONDS="0"))
    assert (config.capacity_refusals, config.refusal_hold_seconds) == (5, 0)
    assert tmp_path.exists()


def test_the_fixed_numbers_of_what_runs_at_once_are_gone() -> None:
    """ADR-075 addendum 2: the former `AGENT_HUB_VMS_PER_WG` and `AGENT_HUB_SUBAGENT_MAX_RUNNING` - also with values
    they never took - are ignored, not refused, and named once at the start; the devices' free resources decide."""
    config = load_config(hub_environ(AGENT_HUB_VMS_PER_WG="-1", AGENT_HUB_SUBAGENT_MAX_RUNNING="3"))
    assert config.retired == ("AGENT_HUB_SUBAGENT_MAX_RUNNING", "AGENT_HUB_VMS_PER_WG")
    assert config.subagent_limits == SubagentLimits(max_depth=5, max_total=0, max_runtime_seconds=0)
    assert config.subagent_limits.published()["subagent_max_running"] == 0


def test_the_failover_deadline() -> None:
    """ADR-087 section 1 (KOR-58): 300 s by default, at least twice the online window."""
    assert load_config(hub_environ()).device_failover_seconds == 300
    config = load_config(hub_environ(AGENT_HUB_DEVICE_ONLINE_SECONDS="5", AGENT_HUB_DEVICE_FAILOVER_SECONDS="10"))
    assert (config.device_online_seconds, config.device_failover_seconds) == (5, 10)


def test_subagent_settings() -> None:
    """ADR-088 section 2: every subagent limit is a setting with a generous default; 0 means no limit - except the
    sessions of a task while a first child waits for a device (`AGENT_HUB_SUBAGENT_MAX_TASK_LIVE`, 20 by default, 1 to
    1000: its count stops at it, Review 2 of #2046 at 0420519e, finding 3) and the first children that wait without a
    device for the sessions of one device (`AGENT_HUB_SUBAGENT_MAX_DEVICE_WAITING`, 100 by default, 1 to 1000, Review 2
    of #2046 at eb162196, finding 2)."""
    assert load_config(hub_environ()).subagent_limits == SubagentLimits(
        max_depth=5, max_total=0, max_runtime_seconds=0, max_task_live=20, max_device_waiting=100
    )
    config = load_config(
        hub_environ(
            AGENT_HUB_SUBAGENT_MAX_DEPTH="0",
            AGENT_HUB_SUBAGENT_MAX_TOTAL="1000000",
            AGENT_HUB_SUBAGENT_MAX_RUNTIME_SECONDS="31536000",
            AGENT_HUB_SUBAGENT_MAX_TASK_LIVE="1000",
            AGENT_HUB_SUBAGENT_MAX_DEVICE_WAITING="1000",
        )
    )
    assert config.subagent_limits == SubagentLimits(
        max_depth=0, max_total=1_000_000, max_runtime_seconds=31_536_000, max_task_live=1_000, max_device_waiting=1_000
    )
    assert config.subagent_limits.published() == {
        "subagent_max_depth": 0,
        "subagent_max_running": 0,
        "subagent_max_total": 1_000_000,
        "subagent_max_runtime_seconds": 31_536_000,
        "subagent_max_task_live": 1_000,
        "subagent_max_device_waiting": 1_000,
    }
    assert load_config(hub_environ(AGENT_HUB_SUBAGENT_MAX_TASK_LIVE="1")).subagent_limits.max_task_live == 1
    lowest = load_config(hub_environ(AGENT_HUB_SUBAGENT_MAX_DEVICE_WAITING="1"))
    assert lowest.subagent_limits.max_device_waiting == 1


def test_the_headroom_of_a_dfx_key() -> None:
    """ADR-081 section 7 (KOR-50): at most 5 USD beyond a per-device key's booked spend unless configured."""
    assert load_config(hub_environ()).dfx_key_headroom_usd == Decimal(5)
    assert load_config(hub_environ(AGENT_HUB_DFX_KEY_HEADROOM_USD="")).dfx_key_headroom_usd == Decimal(5)
    assert load_config(hub_environ(AGENT_HUB_DFX_KEY_HEADROOM_USD="0.5")).dfx_key_headroom_usd == Decimal("0.5")


def test_empty_optional_values_take_the_defaults() -> None:
    config = load_config(hub_environ(AGENT_HUB_PORT="", AGENT_HUB_PLATFORM_BUDGET_USD_PER_ORG_DAY=""))
    assert config.bind_port == 8788
    assert config.platform_budget_usd_per_org_day is None


@pytest.mark.parametrize(
    "name",
    [
        "AGENT_HUB_PUBLIC_URL",
        "AGENT_HUB_DATABASE",
        "AGENT_HUB_SIGNING_KEY",
        "AGENT_HUB_HUB_KEY_ID",
        "AGENT_HUB_PLATFORM_ROOT_KEY",
        "AGENT_HUB_HOST",
        "AGENT_HUB_MODEL_CATALOG",
    ],
)
@pytest.mark.parametrize("value", [None, ""])
def test_required_values(name: str, value: str | None) -> None:
    environ = hub_environ()
    if value is None:
        del environ[name]
    else:
        environ[name] = value
    assert refused(environ) == f"{name} is not set"


@pytest.mark.parametrize("value", ["", "postgresql://owner:" + "1" * 64 + "@127.0.0.1/hub?sslmode=disable"])
def test_owner_database_is_forbidden_in_the_hub_process(value: str) -> None:
    message = refused(hub_environ(AGENT_HUB_OWNER_DATABASE=value))
    assert message.startswith("AGENT_HUB_OWNER_DATABASE must not be set")
    assert "1" * 64 not in message


@pytest.mark.parametrize(
    ("name", "value", "rule"),
    [
        ("AGENT_HUB_DATABASE", "postgres://writer:secret-password@db/hub", "must have the form"),
        ("AGENT_HUB_SIGNING_KEY", "4A" * 32, "64 lower-case hex"),
        ("AGENT_HUB_SIGNING_KEY", "4a" * 31, "64 lower-case hex"),
        ("AGENT_HUB_HUB_KEY_ID", "Hub", "3 to 63"),
        ("AGENT_HUB_HUB_KEY_ID", "a", "3 to 63"),
        ("AGENT_HUB_HUB_KEY_ID", "-hub", "3 to 63"),
        ("AGENT_HUB_HUB_KEY_ID", "hub.key", "3 to 63"),
        ("AGENT_HUB_HUB_KEY_ID", "h" * 64, "3 to 63"),
        ("AGENT_HUB_PLATFORM_ROOT_KEY", "not-a-key", "valid Ed25519 public key"),
        ("AGENT_HUB_PLATFORM_ROOT_KEY", "A" * 43, "valid Ed25519 public key"),
        ("AGENT_HUB_PLATFORM_ROOT_KEY", "AQ", "valid Ed25519 public key"),
        ("AGENT_HUB_HOST", "Host Name", "IP address or a lower-case host name"),
        ("AGENT_HUB_PORT", "0", "from 1 to 65535"),
        ("AGENT_HUB_PORT", "65536", "from 1 to 65535"),
        ("AGENT_HUB_PORT", "80a", "from 1 to 65535"),
        ("AGENT_HUB_DEVICE_ONLINE_SECONDS", "0", "from 1 to 3600"),
        ("AGENT_HUB_DEVICE_ONLINE_SECONDS", "3601", "from 1 to 3600"),
        ("AGENT_HUB_CONTEXT_MAX_OBJECT_BYTES", "0", "from 1 to 9007199254740991"),
        ("AGENT_HUB_CONTEXT_KEEP", "0", "from 1 to 1000"),
        ("AGENT_HUB_CONTEXT_KEEP", "1001", "from 1 to 1000"),
        ("AGENT_HUB_CONTEXT_ORG_BYTES", "8GiB", "from 1 to 9007199254740991"),
        ("AGENT_HUB_LOG_KEEP", "0", "from 1 to 999999"),
        ("AGENT_HUB_LOG_KEEP", "1000000", "from 1 to 999999"),
        ("AGENT_HUB_LOG_ORG_BYTES", "0", "from 1 to 9007199254740991"),
        ("AGENT_HUB_LOG_MAX_OBJECT_BYTES", "0", "from 1 to 9007199254740991"),
        ("AGENT_HUB_LOG_MAX_OBJECT_BYTES", "256MiB", "from 1 to 9007199254740991"),
        ("AGENT_HUB_LOG_MAX_OBJECT_BYTES", "9007199254740992", "from 1 to 9007199254740991"),
        ("AGENT_HUB_CAPACITY_REFUSALS", "0", "from 1 to 1000"),
        ("AGENT_HUB_REFUSAL_HOLD_SECONDS", "86401", "from 0 to 86400"),
        ("AGENT_HUB_DEVICE_FAILOVER_SECONDS", "86401", "from 1 to 86400"),
        ("AGENT_HUB_DEVICE_FAILOVER_SECONDS", "59", "at least twice AGENT_HUB_DEVICE_ONLINE_SECONDS (60)"),
        ("AGENT_HUB_SUBAGENT_MAX_DEPTH", "1000001", "from 0 to 1000000"),
        ("AGENT_HUB_SUBAGENT_MAX_TOTAL", "ten", "from 0 to 1000000"),
        ("AGENT_HUB_SUBAGENT_MAX_RUNTIME_SECONDS", "31536001", "from 0 to 31536000"),
        ("AGENT_HUB_SUBAGENT_MAX_TASK_LIVE", "0", "from 1 to 1000"),
        ("AGENT_HUB_SUBAGENT_MAX_TASK_LIVE", "1001", "from 1 to 1000"),
        ("AGENT_HUB_SUBAGENT_MAX_DEVICE_WAITING", "0", "from 1 to 1000"),
        ("AGENT_HUB_SUBAGENT_MAX_DEVICE_WAITING", "1001", "from 1 to 1000"),
        ("AGENT_HUB_PLATFORM_BUDGET_USD_PER_ORG_DAY", "-1", "non-negative amount"),
        ("AGENT_HUB_PLATFORM_BUDGET_USD_PER_ORG_DAY", "1.1234567", "non-negative amount"),
        ("AGENT_HUB_PLATFORM_BUDGET_USD_PER_ORG_DAY", "01", "non-negative amount"),
        ("AGENT_HUB_DFX_KEY_HEADROOM_USD", "-5", "non-negative amount"),
        ("AGENT_HUB_CONTEXT_CLOSED_DAYS", "0", "from 1 to 3650"),
        ("AGENT_HUB_CONTEXT_CLOSED_DAYS", "3651", "from 1 to 3650"),
        ("AGENT_HUB_CONTEXT_CLOSED_DAYS", "30d", "from 1 to 3650"),
        ("AGENT_HUB_SLOW_REQUEST_MS", "0", "from 1 to 600000"),
        ("AGENT_HUB_SLOW_REQUEST_MS", "600001", "from 1 to 600000"),
        ("AGENT_HUB_SLOW_REQUEST_MS", "1000ms", "from 1 to 600000"),
        ("AGENT_HUB_RELAY_ORIGIN", "https://relay.example.test", "ws or wss origin"),
        ("AGENT_HUB_RELAY_ORIGIN", "wss://relay.example.test/v1", "ws or wss origin"),
        ("AGENT_HUB_STATIC_DIR", "/nonexistent/static", "is not a directory"),
        ("AGENT_HUB_MODEL_CATALOG", "/nonexistent/catalog.json", "is not a file"),
    ],
)
def test_malformed_values_name_the_rule_never_the_value(name: str, value: str, rule: str) -> None:
    message = refused({**hub_environ(), name: value})
    assert message.startswith(name)
    assert rule in message
    if len(value) > 3:
        assert value not in message


def test_the_writer_password_never_appears() -> None:
    message = refused(
        hub_environ(AGENT_HUB_DATABASE="postgresql://writer:" + "f" * 64 + "@db.example/hub?sslmode=disable")
    )
    assert "f" * 64 not in message


@pytest.mark.parametrize(
    ("url", "origin", "host"),
    [
        ("https://agent.example.org", "https://agent.example.org", "agent.example.org"),
        ("https://agent.example.org/", "https://agent.example.org", "agent.example.org"),
        ("https://agent.example.org:443", "https://agent.example.org", "agent.example.org"),
        ("http://localhost:80", "http://localhost", "localhost"),
        ("https://hub.example:8443", "https://hub.example:8443", "hub.example:8443"),
        ("HTTPS://Agent.Example.ORG", "https://agent.example.org", "agent.example.org"),
    ],
)
def test_public_url_forms(url: str, origin: str, host: str) -> None:
    public = parse_public_url(url)
    assert public.origin == origin
    assert public.host == host
    assert public.rp_id == host.split(":", maxsplit=1)[0]


@pytest.mark.parametrize(
    ("url", "rule"),
    [
        ("https://agent.example.org/path", "must not have a path"),
        ("https://agent.example.org?x=1", "query or a fragment"),
        ("https://agent.example.org#x", "query or a fragment"),
        ("https://user@agent.example.org", "user information"),
        ("ftp://agent.example.org", "http or https"),
        ("https://agent.example.org:99999", "not a valid URL"),
        ("https://127.0.0.1", "DNS host name"),
        ("https://[::1]", "DNS host name"),
        ("https://example.123", "DNS host name"),
        ("https://example.0x10", "DNS host name"),
        ("https://agent.example.org.", "DNS host name"),
        ("https://agent_hub.example", "DNS host name"),
        ("https://xn--bcher-kva.example", None),
        ("https://", "DNS host name"),
    ],
)
def test_public_url_refusals(url: str, rule: str | None) -> None:
    if rule is None:
        assert parse_public_url(url).rp_id == "xn--bcher-kva.example"
        return
    with pytest.raises(ConfigError) as error:
        parse_public_url(url)
    assert rule in str(error.value)
    assert str(error.value).startswith("AGENT_HUB_PUBLIC_URL")


def test_unknown_hub_variables_are_refused() -> None:
    message = refused(hub_environ(AGENT_HUB_PLATFORM_BUDGET_USD_PER_ORG_DAYS="5"))
    assert message == "AGENT_HUB_PLATFORM_BUDGET_USD_PER_ORG_DAYS is not a hub setting"
    assert load_config(hub_environ(AGENT_HUB_TEST_POSTGRES="x")).bind_port == 8788


def test_ipv6_bind_host() -> None:
    assert load_config(hub_environ(AGENT_HUB_HOST="::1")).bind_host == "::1"


# The model catalog (03-api.md section 2 MODEL_CATALOG, contracts/model-catalog.json).


def example_catalog() -> dict[str, Any]:
    document: dict[str, Any] = load_json(TEST_MODEL_CATALOG)
    return document


def write(tmp_path: Path, content: bytes | str) -> str:
    path = tmp_path / "catalog.json"
    path.write_bytes(content if isinstance(content, bytes) else content.encode("utf-8"))
    return str(path)


def test_the_example_catalog_is_valid() -> None:
    catalog = parse_model_catalog(example_catalog())
    assert catalog.allowed["api_key"][0] == "claude-opus-5-5"
    assert catalog.document["version"] == 1


@pytest.mark.parametrize(
    ("content", "rule"),
    [
        (b"\xff\xfe", "UTF-8 JSON"),
        ("{", "UTF-8 JSON"),
        ('{"version": 1, "version": 1}', "repeats a key"),
        ('{"version": NaN}', "NaN or Infinity"),
        ("[]", "exactly the keys"),
        (" " * (1024 * 1024 + 1), "larger than 1 MiB"),
    ],
)
def test_catalog_file_refusals(tmp_path: Path, content: bytes | str, rule: str) -> None:
    message = refused(hub_environ(AGENT_HUB_MODEL_CATALOG=write(tmp_path, content)))
    assert message.startswith("AGENT_HUB_MODEL_CATALOG")
    assert rule in message


def test_catalog_rules(tmp_path: Path) -> None:
    document = example_catalog()
    document["access"]["platform"]["allowed"] = ["deepseek/deepseek-v4-pro"]
    message = refused(hub_environ(AGENT_HUB_MODEL_CATALOG=write(tmp_path, json.dumps(document))))
    assert "the platform default must be an allowed platform model" in message
    document = example_catalog()
    document["access"]["api_key"]["allowed"].append("claude-unlisted")
    with pytest.raises(CatalogInvalid, match="listed under models"):
        parse_model_catalog(document)
    document = example_catalog()
    document["access"]["subscription"]["default"] = "claude-unlisted"
    with pytest.raises(CatalogInvalid, match="listed under models"):
        parse_model_catalog(document)


def test_catalog_refuses_non_finite_prices() -> None:
    # JSON has no Infinity (the file loader refuses it); a decoded document from elsewhere could carry one.
    document = example_catalog()
    document["models"]["claude-opus-5-5"]["price_per_mtok"]["input"] = float("inf")
    assert not implementation_accepts(document)


def test_the_catalog_offers_no_model_of_the_second_program() -> None:
    """The catalog names the second program's models only with their prices (decisions/CTR-02.md decision 31a): no
    access allows one, so nothing is offered that the family's table does not offer already."""
    catalog = parse_model_catalog(example_catalog())
    priced = [item.model_id for item in programs.FAMILY_MODELS[programs.OPENAI]]
    assert set(priced) <= set(catalog.models())
    assert not any(catalog.offered(model) for model in priced)
    assert not set(priced) & {model for allowed in catalog.allowed.values() for model in allowed}


def test_catalog_with_a_subscription_default() -> None:
    document = example_catalog()
    document["access"]["subscription"]["default"] = "claude-opus-5-5"
    assert parse_model_catalog(document).platform_default == "deepseek/deepseek-v4.1-flash-1017"


def mutations(document: Any, path: tuple[Any, ...] = ()) -> Iterator[tuple[tuple[Any, ...], Any]]:
    """Single changes of a catalog: every value replaced by values of other types and edge values, every object key
    removed, an extra key added to every object and every list."""
    replacements: list[Any] = [None, True, 0, -1, 1.5, 100_000_001, "", "x", "ab cd", [], {}, ["x y"]]
    replacements.append("m" * 129)
    for replacement in replacements:
        if replacement != document or type(replacement) is not type(document):
            yield path, replacement
    if isinstance(document, dict):
        for key, value in document.items():
            yield from mutations(value, (*path, key))
            reduced = {k: v for k, v in document.items() if k != key}
            yield path, reduced
        yield path, {**document, "extra": 1}
        yield path, {**document, "bad key!": document[next(iter(document))]} if document else {}
    if isinstance(document, list):
        for index, value in enumerate(document):
            yield from mutations(value, (*path, index))
        yield path, [*document, "not a model id!"]
        yield path, document * 40


def replaced(document: Any, path: tuple[Any, ...], value: Any) -> Any:
    if not path:
        return value
    copied = copy.deepcopy(document)
    target = copied
    for part in path[:-1]:
        target = target[part]
    target[path[-1]] = value
    return copied


def schema_and_rules_accept(contracts: Contracts, document: Any) -> bool:
    """The reference: the JSON Schema plus the five catalog rules a schema cannot state (the third, ADR-641 section 5:
    a withheld model is never a default or an allowed one; the fourth, decisions/CLI-355.md decision 9: the first
    program's default models are allowed for `api_key` and `subscription`; the fifth, its amendment: at most
    `GUEST_CHANGES_MAX` models, by model ID, name `requires_guest_change`)."""
    if contracts.errors("model-catalog.json", document):
        return False
    access = document["access"]
    listed = {access["platform"]["default"]} | {
        access[kind]["default"] for kind in ("api_key", "subscription") if access[kind]["default"] is not None
    }
    listed |= set(itertools.chain.from_iterable(access[kind]["allowed"] for kind in access))
    withheld = set(document.get("withheld", {})) & listed
    defaults = document.get("first_program_defaults", {})
    changes = [
        model
        for model, entry in document["models"].items()
        if "requires_guest_change" in entry and MODEL_ID_RE.fullmatch(model)
    ]
    return (
        listed <= set(document["models"])
        and access["platform"]["default"] in access["platform"]["allowed"]
        and not withheld
        and all(model in access[kind]["allowed"] for model in defaults.values() for kind in ("api_key", "subscription"))
        and len(changes) <= GUEST_CHANGES_MAX
    )


def implementation_accepts(document: Any) -> bool:
    try:
        parse_model_catalog(document)
    except CatalogInvalid:
        return False
    return True


def test_catalog_validation_equals_the_schema() -> None:
    """The hand-written validator (the contracts directory is not installed) decides exactly like the schema."""
    contracts = contracts_registry()
    base = example_catalog()
    checked = 0
    for path, value in mutations(base):
        document = replaced(base, path, value)
        assert implementation_accepts(document) == schema_and_rules_accept(contracts, document), (path, value)
        checked += 1
    assert checked > 500


def test_a_withheld_model_is_never_an_allowed_one() -> None:
    """ADR-641 section 5: the catalog names labels, retirement days and the models the provider withholds; a withheld
    model may be no default and no allowed model, and a catalog without labels or withheld models stays valid."""
    base = example_catalog()
    catalog = parse_model_catalog(base)
    assert catalog.models()["claude-opus-4-5"]["retires"] == "2027-01-22"
    assert catalog.withheld()["claude-mythos-5-2"] == {
        "label": "Claude Mythos 5.2",
        "reason": "verified_organizations_only",
    }
    assert (catalog.offered("claude-opus-4-8"), catalog.offered("claude-mythos-5-2")) == (True, False)
    allowed = base["access"]["subscription"]["allowed"][0]
    clash = {**base, "withheld": {allowed: {"label": "Clash", "reason": "retired"}}}
    with pytest.raises(CatalogInvalid, match="withheld model must not be a default or an allowed model"):
        parse_model_catalog(clash)
    plain = {key: value for key, value in base.items() if key != "withheld"}
    plain["models"] = {
        model: {key: value for key, value in entry.items() if key not in ("label", "retires")}
        for model, entry in base["models"].items()
    }
    assert parse_model_catalog(plain).withheld() == {}


def test_the_first_program_defaults_are_allowed_for_both_credential_kinds() -> None:
    """decisions/CLI-355.md decision 9: the catalog names the first program's default Opus and Sonnet model, each
    allowed for `api_key` and `subscription`; a catalog without them stays valid and names none."""
    base = example_catalog()
    # the 5.6 Opus model since the rollout (the amendments to decision 9); the Sonnet slot stays
    assert parse_model_catalog(base).first_program_defaults() == {
        "opus": "claude-opus-5-6",
        "sonnet": "claude-sonnet-5-5",
    }
    plain = {key: value for key, value in base.items() if key != "first_program_defaults"}
    assert parse_model_catalog(plain).first_program_defaults() is None
    for kind in ("api_key", "subscription"):
        narrowed = copy.deepcopy(base)
        narrowed["access"][kind]["allowed"].remove("claude-sonnet-5-5")
        with pytest.raises(CatalogInvalid, match=r"first_program_defaults\.sonnet must be allowed"):
            parse_model_catalog(narrowed)
    platform = copy.deepcopy(base)
    platform["first_program_defaults"]["opus"] = "deepseek/deepseek-v4-pro"
    with pytest.raises(CatalogInvalid, match=r"first_program_defaults\.opus must be allowed"):
        parse_model_catalog(platform)
    for broken in (None, {"opus": "claude-opus-5-5"}, {**base["first_program_defaults"], "haiku": "claude-haiku-5-5"}):
        with pytest.raises(CatalogInvalid, match="first_program_defaults must be an object"):
            parse_model_catalog({**base, "first_program_defaults": broken})


def test_a_model_names_the_guest_change_its_program_needs() -> None:
    """decisions/CLI-355.md decision 9, amendment of 2026-12-23: a model entry may name `requires_guest_change`, the
    guest contract change a VM's golden must hold for the first program to know the model; the two 5.6 models name
    `CLI-355-default-models`, no other model names one, the catalog keeps the map from its reading on, and a value
    that is no change name is refused like the schema refuses it."""
    base = example_catalog()
    catalog = parse_model_catalog(base)
    assert catalog.guest_changes() == {
        "claude-opus-5-6": "CLI-355-default-models",
        "claude-sonnet-5-6": "CLI-355-default-models",
    }
    assert catalog.guest_changes() is catalog.guest_changes()  # computed once, not per request
    for wrong in ("cli-355", "A/B", "", "A" * 65, 5, None):
        broken = copy.deepcopy(base)
        broken["models"]["claude-opus-5-6"]["requires_guest_change"] = wrong
        with pytest.raises(CatalogInvalid, match="requires_guest_change must be the name of a guest contract change"):
            parse_model_catalog(broken)
    # at most `GUEST_CHANGES_MAX` models name a change: the map the hub sends stays within its contract and the runner
    entry = base["models"]["claude-opus-5-6"]
    extra = GUEST_CHANGES_MAX - len(catalog.guest_changes())
    full = copy.deepcopy(base)
    full["models"].update({f"extra-model-{index}": copy.deepcopy(entry) for index in range(extra)})
    assert len(parse_model_catalog(full).guest_changes()) == GUEST_CHANGES_MAX
    full["models"]["one-more-model"] = copy.deepcopy(entry)
    with pytest.raises(CatalogInvalid, match=f"at most {GUEST_CHANGES_MAX} models may name requires_guest_change"):
        parse_model_catalog(full)
    # the first program's default models: the Opus slot names the 5.6 model, which needs the guest change; the Sonnet
    # slot needs none
    defaults = catalog.first_program_defaults()
    assert defaults is not None
    assert catalog.guest_changes()[defaults["opus"]] == "CLI-355-default-models"
    assert defaults["sonnet"] not in catalog.guest_changes()


def test_the_change_of_a_model_is_a_change_file_of_the_guest() -> None:
    """Every `requires_guest_change` of the example catalog names a change file of the guest tree, so a golden built
    from a commit of this catalog can hold it (`agent_runner.subagents.guest_features.holds_change`)."""
    changes = TEST_MODEL_CATALOG.parents[1] / "src/agent_guest/contract_changes"
    for change in parse_model_catalog(example_catalog()).guest_changes().values():
        assert (changes / f"{change}.json").is_file(), change


def test_catalog_fixtures() -> None:
    fixtures = contracts_registry().fixtures("model-catalog.json")
    for path in fixtures["valid"]:
        assert implementation_accepts(load_json(path)), path.name
    for path in fixtures["invalid"]:
        assert not implementation_accepts(load_json(path)), path.name
