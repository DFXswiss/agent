"""The launcher reads the orders exactly as the hub signs them (ADR-2020 section 4, contracts/launcher/objects.json).

`launcher/internal/orders/testdata/vectors.json` holds orders signed by the hub's own code
(`agent_hub.launcher.orders.wire` with a test key), and the Go tests of `launcher/internal/orders` check that the
launcher accepts each and refuses each change of it. This test rebuilds the vectors with the hub's code and compares
them with the committed file, and checks that the hub's contract admits each order of a known kind, so a change of the
hub's signing or of the contract that the launcher does not follow fails here. The vector `start_with_address` names the
image's address, which pull request #2231 (ML-05) adds to `$defs/image` of the contract: its admission holds once #2231
is merged, the merge order of this change. `python3 -I tests/platform/launcher/test_order_vectors.py` writes the file
anew.
"""

from __future__ import annotations

import json
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID

from agent_core.signing import HubSigner
from agent_hub.launcher import orders
from agent_hub.launcher.models import PARAMS

ROOT = Path(__file__).resolve().parents[3]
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

START = {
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
        {**START, "vm_id": "vm-0000abce", "image": {**START["image"], "address": ADDRESS}},  # type: ignore[dict-item]
        BINARY_BOOT,
    ),
]


def vectors() -> dict[str, Any]:
    """The orders as the hub hands them out (`GET /v1/device/launcher/orders`)."""
    signer = HubSigner.from_seed_hex(KEY_ID, SEED)
    found = []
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
        "now": orders.format_time(CREATED + timedelta(minutes=1)),
        "after_expiry": orders.format_time(CREATED + orders.ORDER_TTL),
        "signed_prefix": orders.SIGNED_PREFIX.decode("ascii"),
        "orders": found,
    }


def text() -> str:
    return json.dumps(vectors(), indent=1, sort_keys=True) + "\n"


def test_the_committed_vectors_are_the_hubs_signed_orders() -> None:
    assert json.loads(VECTORS.read_text(encoding="utf-8")) == vectors()


def test_the_hubs_contract_admits_every_order_of_a_known_kind() -> None:
    for name, kind, spec, boot in SPECS:
        if kind not in PARAMS:
            continue
        checked = orders.checked_params(kind, {**spec, **({} if boot is None else {"boot": orders.b64u_encode(boot)})})
        checked.pop("boot", None)
        assert checked == spec, name


def test_the_vectors_cover_every_kind_and_one_kind_the_launcher_refuses() -> None:
    kinds = [item["order"]["kind"] for item in vectors()["orders"]]
    assert set(orders.models.KINDS) <= set(kinds)
    assert [kind for kind in kinds if kind not in orders.models.KINDS] == ["reboot"]


if __name__ == "__main__":
    VECTORS.parent.mkdir(parents=True, exist_ok=True)
    VECTORS.write_text(text(), encoding="utf-8")
    sys.exit(0)
