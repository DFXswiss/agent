"""The launcher reads the orders exactly as the hub signs them (ADR-2020 section 4, contracts/launcher/objects.json).

`launcher/internal/orders/testdata/vectors.json` holds orders signed by the hub's own code
(`agent_hub.launcher.orders.wire` with a test key), and the Go tests of `launcher/internal/orders` check that the
launcher accepts each and refuses each change of it. This test rebuilds the vectors with the hub's code and compares
them with the committed file, and checks that the hub's contract admits each order of a known kind, so a change of the
hub's signing or of the contract that the launcher does not follow fails here. The vector `start_with_address` names the
image's address, which pull request #2231 (ML-05) adds to a start order's image only (`$defs/start_image` of the
contract, the hub's model `StartImage`; a report's image stays `$defs/image`): its admission holds once #2231 is merged,
the merge order of this change. `python3 -I tests/platform/launcher/test_order_vectors.py` writes the file anew.
"""

from __future__ import annotations

import json
import re
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest

from agent_core.signing import HubSigner
from agent_hub.crypto.encoding import b64u_encode, format_time
from agent_hub.launcher import models, orders
from agent_hub.launcher.models import PARAMS

ROOT = Path(__file__).resolve().parents[3]
CONTRACT = ROOT / "contracts" / "launcher" / "objects.json"
VECTORS = ROOT / "launcher" / "internal" / "orders" / "testdata" / "vectors.json"
SEED = bytes(range(32)).hex()
"""A test key of these vectors only; no hub uses it."""
KEY_ID = "hub-test-1"
DEVICE = UUID("0193002d-0000-7000-8000-000000000001")
CREATED = datetime(2026, 12, 23, 12, 0, 0, 123000, tzinfo=UTC)
SHA = "ab" * 32
BOOT = b'#cloud-config\nwrite_files:\n- path: /etc/agent/code\n  content: "x\\\\y"\n'
BINARY_BOOT = bytes([0, 255, 254, 10, 34, 92, 128, 1]) + b"any bytes"
"""Boot data that are no text: the launcher passes them in their b64u unchanged."""
ADDRESS = "https://executor.example/archive/v1/images/" + SHA

START: dict[str, Any] = {
    "vm_id": "vm-0000abcd",
    "image": {"sha256": SHA, "size_bytes": 1048576},
    "cpus": 2,
    "memory_mib": 4096,
    "disk_gib": 40,
    "network": "platform",
}
SPECS: list[tuple[str, str, dict[str, Any], bytes | None]] = [
    ("start", "start", START, BOOT),
    ("stop", "stop", {"vm_id": "vm-0000abcd"}, None),
    ("delete_vm", "delete", {"vm_id": "vm-0000abcd"}, None),
    ("delete_image", "delete", {"image_sha256": SHA}, None),
    ("unknown_kind", "reboot", {"vm_id": "vm-0000abcd"}, None),
    (
        "start_with_address",
        "start",
        {**START, "vm_id": "vm-0000abce", "image": {**START["image"], "address": ADDRESS}},
        BINARY_BOOT,
    ),
]


def vectors() -> dict[str, Any]:
    """The orders as the hub hands them out (`GET /v1/device/launcher/orders`)."""
    signer = HubSigner.from_seed_hex(KEY_ID, SEED)
    found: list[dict[str, Any]] = []
    for index, (name, kind, spec, boot) in enumerate(SPECS):
        order = orders.Order(
            id=UUID(f"0193002d-0000-7000-8000-{index + 100:012d}"),
            device_id=DEVICE,
            kind=kind,
            spec=spec,
            boot=boot,
            state=orders.QUEUED,
            created_at=CREATED,
            expires_at=CREATED + orders.ORDER_TTL,
            ended_at=None,
            fault=None,
            tail=None,
        )
        found.append({"name": name, "order": orders.wire(order, signer)})
    return {
        "comment": "orders signed by agent_hub.launcher.orders.wire with a test key "
        "(tests/platform/launcher/test_order_vectors.py)",
        "hub_key": signer.public_key_text,
        "hub_seed": SEED,
        "device_id": str(DEVICE),
        "now": format_time(CREATED + timedelta(minutes=1)),
        "after_expiry": format_time(CREATED + orders.ORDER_TTL),
        "signed_prefix": orders.SIGNED_PREFIX.decode("ascii"),
        "orders": found,
    }


def text() -> str:
    return json.dumps(vectors(), indent=1, sort_keys=True) + "\n"


def test_the_committed_vectors_are_the_hubs_signed_orders() -> None:
    assert json.loads(VECTORS.read_text(encoding="utf-8")) == vectors()


def _checked(kind: str, spec: dict[str, Any], boot: bytes | None) -> dict[str, Any]:
    checked = orders.checked_params(kind, {**spec, **({} if boot is None else {"boot": b64u_encode(boot)})})
    checked.pop("boot", None)
    return checked


def hub_knows_the_address() -> bool:
    """Whether the hub's contract has the address of a start order's image (#2231, ML-05, adds `models.StartImage`)."""
    start_image = getattr(models, "StartImage", None)
    return start_image is not None and "address" in start_image.model_fields


def test_the_hub_and_the_contract_are_in_the_same_state() -> None:
    """The hub's model and contracts/launcher/objects.json both have the address, or neither has it yet."""
    assert hub_knows_the_address() == (_contract_address_pattern() is not None)
    # the report's image has no address in either state
    assert "address" not in models.Image.model_fields


def test_the_hubs_contract_admits_every_order_of_a_known_kind() -> None:
    """Every order of a known kind is one the hub would queue, the start with the image's address included once the
    hub's contract has the address (#2231); until then the hub refuses that one order, which is asserted, so the state
    of the contract is visible and nothing is skipped."""
    for name, kind, spec, boot in SPECS:
        if kind not in PARAMS:
            continue
        if "address" in spec.get("image", {}) and not hub_knows_the_address():
            with pytest.raises(ValueError, match="out of the contract"):
                _checked(kind, spec, boot)
            continue
        assert _checked(kind, spec, boot) == spec, name


ADDRESS_PATTERN = "^https://[!-~]{1,2040}$"
"""The image address of the contract (`$defs/start_image` `address`, #2231): https and at most 2,048 characters."""
_GO_PATTERN = re.compile(r'^const AddressPattern = "([^"]+)"$', re.M)


def _contract_address_pattern() -> str | None:
    """The pattern of `$defs/start_image.address` of contracts/launcher/objects.json, None while #2231 has not added the
    definition."""
    definitions = json.loads(CONTRACT.read_text(encoding="utf-8"))["$defs"]
    # the report's image keeps no address in either state
    assert "address" not in definitions["image"]["properties"]
    start_image = definitions.get("start_image")
    if start_image is None:
        return None
    address = start_image["properties"]["address"]
    found: list[str] = []

    def walk(node: object) -> None:
        if isinstance(node, dict):
            if isinstance(node.get("pattern"), str):
                found.append(node["pattern"])
            for value in node.values():
                walk(value)
        elif isinstance(node, list):
            for value in node:
                walk(value)

    walk(address)
    assert len(found) == 1, address
    return found[0]


def test_the_launchers_address_pattern_is_the_contracts() -> None:
    match = _GO_PATTERN.search((ROOT / "launcher/internal/orders/orders.go").read_text(encoding="utf-8"))
    assert match, "orders.go names no AddressPattern"
    launcher = match.group(1)
    contract = _contract_address_pattern()
    if contract is None:
        # before #2231 is merged: the pattern #2231 adds
        assert launcher == ADDRESS_PATTERN
    else:
        assert launcher == contract


def test_the_vectors_cover_every_kind_and_one_kind_the_launcher_refuses() -> None:
    kinds = [item["order"]["kind"] for item in vectors()["orders"]]
    assert set(models.KINDS) <= set(kinds)
    assert [kind for kind in kinds if kind not in models.KINDS] == ["reboot"]


if __name__ == "__main__":
    VECTORS.parent.mkdir(parents=True, exist_ok=True)
    VECTORS.write_text(text(), encoding="utf-8")
    sys.exit(0)
