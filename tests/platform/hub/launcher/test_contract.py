"""U-HUB-launcher (ADR-2020 section 4, ML-03): the hub's models of the launcher's contract agree with its schema
(`contracts/launcher/objects.json`), without PostgreSQL.

- Every valid fixture of the result and the report is taken by `ResultRequest` and `ReportRequest`, and every invalid
  one is refused by both the schema and the model.
- The parameters of every valid order fixture pass `orders.checked_params` unchanged, and an order the hub serves
  (`orders.wire`) fits the schema, for every kind.
- The closed lists of the code equal those of the schema: the order kinds, the faults, the bounds of a report.
- One form of an image's address (`models.ADDRESS_PATTERN`) in the models and in every contract that names one.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from pydantic import BaseModel, ValidationError

from agent_core.signing import HubSigner
from agent_hub.crypto.encoding import b64u_decode, b64u_encode
from agent_hub.launcher import models, orders
from tests.platform.contracts.harness import CONTRACTS, Contracts, load_json

FIXTURES = CONTRACTS / "fixtures" / "api"
SCHEMA = load_json(CONTRACTS / "launcher" / "objects.json")["$defs"]
SERVED = load_json(FIXTURES / "device-launcher-orders.response" / "valid" / "basic.json")
MODELS: dict[str, type[BaseModel]] = {
    "device-launcher-result.request": models.ResultRequest,
    "device-launcher-report.request": models.ReportRequest,
}


def _cases(kind: str) -> list[tuple[str, Path]]:
    return [(name, path) for name in MODELS for path in sorted((FIXTURES / name / kind).glob("*.json"))]


@pytest.fixture(scope="module")
def contracts() -> Contracts:
    return Contracts.load()


@pytest.mark.parametrize(("name", "path"), _cases("valid"), ids=lambda v: v if isinstance(v, str) else v.stem)
def test_the_model_takes_every_valid_fixture(name: str, path: Path) -> None:
    MODELS[name].model_validate(load_json(path))


@pytest.mark.parametrize(("name", "path"), _cases("invalid"), ids=lambda v: v if isinstance(v, str) else v.stem)
def test_the_schema_and_the_model_refuse_every_invalid_fixture(contracts: Contracts, name: str, path: Path) -> None:
    value = load_json(path)
    assert contracts.errors(f"api/{name}.json", value)
    with pytest.raises(ValidationError):
        MODELS[name].model_validate(value)


def _produced(params: dict[str, Any]) -> dict[str, Any]:
    """The parameters of a served order as a producer names them: without the hub's `reserve_gib`."""
    return {key: value for key, value in params.items() if key != orders.RESERVED}


def test_the_parameters_of_every_valid_order_pass_unchanged() -> None:
    assert {order["kind"] for order in SERVED["orders"]} == set(models.KINDS)
    for order in SERVED["orders"]:
        assert orders.checked_params(order["kind"], _produced(order["params"])) == _produced(order["params"])
        assert (orders.RESERVED in order["params"]) == (order["kind"] == "start")


def test_a_report_keeps_its_images_as_develop_stored_them_and_only_a_start_order_names_an_address() -> None:
    """ML-05: the address belongs to the start order's image (`models.StartImage`, `$defs/start_image`); a report's
    image (`models.Image`, `$defs/image`) names none, and its stored form (`reports.py`, `model_dump(mode="json")`) is
    the report's images byte for byte, with no `address` key."""
    report = load_json(FIXTURES / "device-launcher-report.request" / "valid" / "basic.json")
    assert models.ReportRequest.model_validate(report).model_dump(mode="json")["images"] == report["images"]
    assert set(models.Image.model_fields) == {"sha256", "size_bytes"}
    assert set(models.StartImage.model_fields) == {"sha256", "size_bytes", "address"}
    assert models.StartParams.model_fields["image"].annotation is models.StartImage
    assert "address" not in SCHEMA["image"]["properties"]
    assert SCHEMA["start_params"]["properties"]["image"] == {"$ref": "#/$defs/start_image"}


def _patterns(value: object) -> list[str]:
    """Every `pattern` of an https address in the schema `value`."""
    if isinstance(value, dict):
        own = [value["pattern"]] if str(value.get("pattern", "")).startswith("^https://") else []
        return own + [found for item in value.values() for found in _patterns(item)]
    if isinstance(value, list):
        return [found for item in value for found in _patterns(item)]
    return []


@pytest.mark.parametrize("mark", ['"', "\\", "<", "{", "^"])
def test_one_address_form_in_the_models_and_every_contract_that_names_one(contracts: Contracts, mark: str) -> None:
    """Review 2 of #2231 at e1f064b: the address of a start order and the addresses and channels of both image routes
    have one form, `models.ADDRESS_PATTERN` (`models.ADDRESS_CHARS`, no character a URI carries only escaped); an
    address with such a character - also the quotation mark and the backslash, which JSON escapes in two bytes - is
    refused by the launcher's schema and by the queue's model."""
    for name in ("device-images.response", "platform-images.response"):
        found = _patterns(load_json(CONTRACTS / "api" / f"{name}.json"))
        assert found
        assert set(found) == {models.ADDRESS_PATTERN}
    assert SCHEMA["start_image"]["properties"]["address"]["pattern"] == models.ADDRESS_PATTERN
    order = load_json(FIXTURES / "device-launcher-orders.response" / "valid" / "start-with-address.json")
    assert not contracts.errors("api/device-launcher-orders.response.json", order)
    params = order["orders"][0]["params"]
    params["image"]["address"] = params["image"]["address"].replace("/archive/", f"/arch{mark}ive/")
    assert contracts.errors("api/device-launcher-orders.response.json", order)
    with pytest.raises(ValueError, match="order"):
        orders.checked_params("start", _produced(params))  # as a producer names it, without the hub's reserve


PARAMETER_CASES = (
    "unknown-kind",
    "start-without-boot",
    "delete-both",
    "unlisted-size",
    "other-network",
    "image-by-name",
    "stop-with-image",
    "vm-by-name",
    "plain-address",
    "null-address",
)
"""The invalid order fixtures whose kind or parameters are out of the contract; the others are about the envelope the
hub writes itself (`unsigned`, `other-version`) or the length of the list (`too-many`)."""


def test_every_invalid_order_fixture_is_named() -> None:
    found = {path.stem for path in (FIXTURES / "device-launcher-orders.response" / "invalid").glob("*.json")}
    assert found == {*PARAMETER_CASES, "unsigned", "other-version", "too-many"}


@pytest.mark.parametrize("case", PARAMETER_CASES)
def test_the_queue_refuses_the_parameters_the_schema_refuses(case: str) -> None:
    order = load_json(FIXTURES / "device-launcher-orders.response" / "invalid" / f"{case}.json")["orders"][0]
    with pytest.raises(ValueError, match="order"):
        orders.checked_params(order["kind"], _produced(order["params"]))


@pytest.mark.parametrize(
    ("kind", "params"),
    [
        ("start", _produced(SERVED["orders"][0]["params"])),
        ("stop", {"vm_id": "vm-0a1b2c3d"}),
        ("delete", {"vm_id": "vm-0a1b2c3d"}),
        ("delete", {"image_sha256": "cd" * 32}),
    ],
)
def test_a_served_order_fits_the_schema(contracts: Contracts, kind: str, params: dict[str, Any]) -> None:
    checked = orders.checked_params(kind, params)
    boot = checked.pop("boot", None)
    now = datetime(2026, 12, 22, 20, 0, tzinfo=UTC)
    order = orders.Order(
        id=uuid.UUID("01a29f60-2222-7aaa-8bbb-000000000002"),
        device_id=uuid.UUID("01a29f60-1111-7aaa-8bbb-000000000001"),
        kind=kind,
        spec=checked,
        boot=None if boot is None else b64u_decode(boot),
        state="queued",
        created_at=now,
        expires_at=now + timedelta(minutes=5),
        ended_at=None,
        fault=None,
        tail=None,
    )
    signer = HubSigner.from_seed_hex("hub-1", "11" * 32)
    served = orders.wire(order, signer)
    contracts.validate("api/device-launcher-orders.response.json", {"orders": [served], "report_s": orders.REPORT_S})
    # a start names the hub's reserve, which the stored spec never holds
    assert served["params"] == ({**params, orders.RESERVED: orders.RESERVE_GIB} if kind == "start" else params)


def test_the_closed_lists_equal_the_schema() -> None:
    assert list(models.FAULTS) == SCHEMA["fault"]["enum"]
    assert {alternative["properties"]["kind"]["const"] for alternative in SCHEMA["order"]["anyOf"]} == set(models.KINDS)
    assert set(models.PARAMS) == set(models.KINDS)
    report = SCHEMA["report"]["properties"]
    assert report["instances"]["maxItems"] == models.INSTANCES_MAX
    assert report["images"]["maxItems"] == models.IMAGES_MAX
    assert report["running"]["maxItems"] == models.RUNNING_MAX
    assert SCHEMA["evidence"]["properties"]["processes"]["maxItems"] == models.EVIDENCE_PROCESSES_MAX
    assert SCHEMA["evidence"]["properties"]["per_user"]["maxItems"] == models.EVIDENCE_GROUPS_MAX
    tail = SCHEMA["result"]["anyOf"][1]["properties"]["tail"]["anyOf"][0]
    assert tail["maxLength"] == models.TAIL_MAX
    assert SCHEMA["boot"]["maxLength"] == 21846  # b64u of models.BOOT_MAX bytes
    assert len(b64u_encode(b"\0" * models.BOOT_MAX)) == 21846
    response = load_json(CONTRACTS / "api" / "device-launcher-orders.response.json")
    assert response["properties"]["orders"]["maxItems"] == orders.QUEUE_MAX
    assert response["properties"]["report_s"]["const"] == orders.REPORT_S
