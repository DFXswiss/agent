"""The launcher reads the orders exactly as the hub signs them (ADR-2020 section 4, contracts/launcher/objects.json).

`launcher/internal/orders/testdata/vectors.json` holds orders signed by the hub's own code
(`agent_hub.launcher.orders.wire` with a test key), and the Go tests of `launcher/internal/orders` check that the
launcher accepts each and refuses each change of it. This test rebuilds the vectors with the hub's code and compares
them with the committed file, and checks that the hub's contract admits each order of a known kind, so a change of the
hub's signing or of the contract that the launcher does not follow fails here. The vector `start_with_address` names the
image's address, which pull request #2231 (ML-05) adds to a start order's image only (`$defs/start_image` of the
contract, the hub's model `StartImage`; a report's image stays `$defs/image`): its admission holds once #2231 is merged,
the merge order of this change. `python3 -I tests/platform/launcher/test_order_vectors.py` writes the file anew.

The launcher's other copies of what the hub defines are tied to the hub's definitions here as well: the signed texts of
a request and an answer with their labels, time window, nonce size and largest body (`agent_core.signing`); the report
period, the grace for a result, the time an order is handed out, the queue bound, the bound of calls at once and the
closed faults in their order; the sizes of a start, its reserve, the boot data, the tail of a result and the bounds of
an evidence snapshot (`agent_hub.launcher`, `contracts/`); and the longest pause a Retry-After of the hub asks for
(`agent_runner.sync.http`). The reserve of a start is the hub's one value (`orders.RESERVE_GIB`) in every start it
serves, never a producer's.
"""

from __future__ import annotations

import inspect
import json
import re
import sys
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest
from pydantic import ValidationError

from agent_core import signing
from agent_core.signing import HubSigner
from agent_hub.crypto.encoding import b64u_encode, format_time
from agent_hub.launcher import models, orders
from agent_hub.launcher.models import PARAMS
from agent_runner.sync.http import RETRY_AFTER_MAX_S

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


def test_the_hub_names_the_reserve_of_every_start_and_no_producer_does() -> None:
    """The reserve of a start is the hub's one value: every start it serves names `orders.RESERVE_GIB` within the
    contract's bounds and no other order names one, a producer that names it is refused, and the hub's model refuses a
    start without it or out of its bounds, as the launcher does (`launcher/internal/orders/orders_test.go`)."""
    served = {item["name"]: item["order"] for item in vectors()["orders"]}
    for name, kind, _spec, _boot in SPECS:
        assert (served[name]["params"].get(orders.RESERVED) == orders.RESERVE_GIB) == (kind == "start"), name
        assert (orders.RESERVED in served[name]["params"]) == (kind == "start"), name
    bounds = json.loads(CONTRACT.read_text(encoding="utf-8"))["$defs"]["start_params"]["properties"][orders.RESERVED]
    assert bounds["minimum"] <= orders.RESERVE_GIB <= bounds["maximum"]
    full = {**START, "boot": b64u_encode(BOOT), orders.RESERVED: orders.RESERVE_GIB}
    with pytest.raises(ValueError, match="hub's value"):
        orders.checked_params("start", full)
    models.StartParams.model_validate(full)
    for reserve in (None, bounds["minimum"] - 1, bounds["maximum"] + 1):
        given = {key: value for key, value in full.items() if key != orders.RESERVED}
        if reserve is not None:
            given[orders.RESERVED] = reserve
        with pytest.raises(ValidationError):
            models.StartParams.model_validate(given)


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


def _snake(name: str) -> str:
    """The Python name of a Go parameter (`keyID` -> `key_id`, `agentTime` -> `agent_time`)."""
    return re.sub(r"(?<!^)([A-Z]+)", r"_\1", name).lower()


def _go_lines(client: str, function: str) -> list[str]:
    """The lines a Go function of launcher/internal/hub/client.go joins, by their Python names; the label as itself."""
    match = re.search(rf"func {function}\([^)]*\) \[\]byte \{{\n\treturn .*?\[\]string\{{([^}}]*)\}}", client)
    assert match, function
    labels = {"requestLabel": signing.REQUEST_LABEL, "responseLabel": signing.RESPONSE_LABEL}
    items = [re.sub(r"^fmt\.Sprint\((\w+)\)$", r"\1", item.strip()) for item in match.group(1).split(",")]
    return [labels.get(item, _snake(item)) for item in items]


def _go_value(text: str, name: str) -> str:
    match = re.search(rf"^\t{name}\s+=\s+(.+)$", text, re.M)
    assert match, name
    return match.group(1).strip()


def test_the_launchers_signing_is_the_hubs() -> None:
    """The device's request text, the hub's answer text and their bounds (agent_core.signing): the launcher's copies in
    launcher/internal/hub/client.go hold the same labels and the same lines in the same order, the same time window, the
    same nonce size and the same largest body, so a change of the hub's signing fails here."""
    client = (ROOT / "launcher/internal/hub/client.go").read_text(encoding="utf-8")
    texts: tuple[tuple[str, Callable[..., bytes]], ...] = (
        ("RequestText", signing.request_text),
        ("ResponseText", signing.response_text),
    )
    for function, python in texts:
        # each line carries the name of its parameter, so the order of the lines is compared
        names = list(inspect.signature(python).parameters)
        assert python(*names).decode("utf-8").split("\n") == _go_lines(client, function), function
    assert _go_value(client, "requestLabel") == f'"{signing.REQUEST_LABEL}"'
    assert _go_value(client, "responseLabel") == f'"{signing.RESPONSE_LABEL}"'
    assert _go_value(client, "TimeWindow") == f"{signing.TIME_WINDOW_SECONDS} * time.Second"
    assert _go_value(client, "nonceBytes") == str(signing.NONCE_BYTES)
    assert _go_value(client, "MaxAnswer") == "1 << 20"
    assert signing.MAX_BODY_BYTES == 1 << 20
    # a hub's Retry-After is kept as long as the runner's client keeps it
    kept = re.search(r"^const RetryAfterMax = (.+)$", client, re.M)
    assert kept, "client.go names no RetryAfterMax"
    assert kept.group(1).strip() == f"{RETRY_AFTER_MAX_S} * time.Second"


def _seconds(text: str, name: str) -> int:
    value = _go_value(text, name)
    match = re.fullmatch(r"(\d+) \* time\.(Second|Minute)", value)
    assert match, (name, value)
    return int(match.group(1)) * (60 if match.group(2) == "Minute" else 1)


def test_the_launchers_figures_follow_the_hubs() -> None:
    """The figures of the launcher that the hub or the contract also names: the report period is the hub's `report_s`
    and the contract's (the launcher applies the hub's value and starts with this one); an order's deadline ends before
    the hub's grace for its result; a marker outlives the time the hub hands its order out plus the order's deadline;
    the recorded results cover a full queue of the hub; at most as many calls run at once as the report may show and
    the hub's `RUNNING_MAX` allows; and the launcher's faults are the hub's and the contract's, in the contract's
    order."""
    agent = (ROOT / "launcher/internal/agent/agent.go").read_text(encoding="utf-8")
    budget = (ROOT / "launcher/internal/spawn/budget.go").read_text(encoding="utf-8")
    response = json.loads((ROOT / "contracts/api/device-launcher-orders.response.json").read_text(encoding="utf-8"))
    health = json.loads(CONTRACT.read_text(encoding="utf-8"))["$defs"]["health"]["properties"]
    assert _seconds(agent, "Period") == orders.REPORT_S == response["properties"]["report_s"]["const"]
    deadline = _seconds(agent, "OrderDeadline")
    assert deadline < orders.RESULT_GRACE_S
    assert _seconds(agent, "MarkerAge") > orders.ORDER_TTL.total_seconds() + deadline
    assert int(_go_value(agent, "Remembered")) >= orders.QUEUE_MAX
    running = health["spawns_running"]["maximum"]
    assert int(_go_value(budget, "MaxConcurrent")) == int(_go_value(agent, "MaxRunning")) == running
    assert running == models.RUNNING_MAX
    faults = json.loads(CONTRACT.read_text(encoding="utf-8"))["$defs"]["fault"]["enum"]
    assert list(models.FAULTS) == faults
    source = (ROOT / "launcher/internal/orders/orders.go").read_text(encoding="utf-8")
    values = dict(re.findall(r'^\t(\w+)\s+Fault = "(\w+)"$', source, re.M))
    listed = re.search(r"^var Faults = \[\]Fault\{([^}]*)\}", source, re.M)
    assert listed, "orders.go names no Faults"
    assert [values[name.strip()] for name in listed.group(1).split(",")] == faults


def _go_int(value: str) -> int:
    """A Go integer constant as orders.go writes one: `16384`, `int64(1) << 40`."""
    match = re.fullmatch(r"(?:int64\()?(\d+)\)?(?: << (\d+))?", value)
    assert match, value
    return int(match.group(1)) << int(match.group(2) or 0)


def _image_size_bounds(node: object, definitions: dict[str, Any]) -> list[tuple[int, int]]:
    """The bounds of `size_bytes` of a start's image, found by the contract's own references: `$defs/image` before
    #2231, `$defs/start_image` after it, so the guard holds in either shape."""
    if not isinstance(node, dict):
        return []
    found: list[tuple[int, int]] = []
    ref = node.get("$ref")
    if isinstance(ref, str) and ref.startswith("#/$defs/"):
        found += _image_size_bounds(definitions[ref.removeprefix("#/$defs/")], definitions)
    size = node.get("properties", {}).get("size_bytes")
    if isinstance(size, dict):
        found.append((size["minimum"], size["maximum"]))
    for key in ("allOf", "anyOf", "oneOf"):
        for item in node.get(key, []):
            found += _image_size_bounds(item, definitions)
    return found


def test_the_launchers_bounds_are_the_contracts() -> None:
    """The bounds the launcher checks itself are the contract's and the hub's: the sizes of a start (`vm_cpus` of
    `contracts/common.json`, the memory, the disk and the reserve of `start_params`), the size of its image, the boot
    data (the hub's `BOOT_MAX` and the contract's length of its text), the tail of a result, the lists of a report (the
    hub's `INSTANCES_MAX` and `IMAGES_MAX`) and the bounds of an evidence snapshot and of its command names. The
    launcher has no size of its own: each VM gets the size its order names."""
    source = (ROOT / "launcher/internal/orders/orders.go").read_text(encoding="utf-8")
    common = json.loads((ROOT / "contracts/common.json").read_text(encoding="utf-8"))["$defs"]
    definitions = json.loads(CONTRACT.read_text(encoding="utf-8"))["$defs"]
    start = definitions["start_params"]["properties"]
    assert start["cpus"] == {"$ref": "../common.json#/$defs/vm_cpus"}
    cpus = [int(size) for size in re.findall(r"(\d+): true", _go_value(source, "cpusAllowed"))]
    assert cpus == common["vm_cpus"]["enum"]
    checked = re.findall(r'number\(params, "(\w+)", (\d+), (\d+)\)', source)
    bounds = {name: (int(low), int(high)) for name, low, high in checked}
    assert bounds["cpus"] == (min(cpus), max(cpus))
    for name in ("memory_mib", "disk_gib", orders.RESERVED):
        assert bounds[name] == (start[name]["minimum"], start[name]["maximum"]), name
    image = re.search(r'number\(image, "size_bytes", (\d+), maxImageBytes\)', source)
    assert image, "orders.go checks no size of a start's image"
    launcher_size = (int(image.group(1)), _go_int(_go_value(source, "maxImageBytes")))
    # every size_bytes the image's definition reaches is the launcher's, also one it both references and defines
    found_sizes = _image_size_bounds(start["image"], definitions)
    assert found_sizes
    assert set(found_sizes) == {launcher_size}
    assert _go_value(source, "BootMax") == str(models.BOOT_MAX)
    boot_text = re.search(r"len\(bootText\) > (\d+)", source)
    assert boot_text, "orders.go bounds no boot text"
    assert int(boot_text.group(1)) == definitions["boot"]["maxLength"]
    state = (ROOT / "launcher/internal/state/state.go").read_text(encoding="utf-8")
    report = definitions["report"]["properties"]
    assert int(_go_value(state, "MaxInstances")) == models.INSTANCES_MAX == report["instances"]["maxItems"]
    assert int(_go_value(state, "MaxImages")) == models.IMAGES_MAX == report["images"]["maxItems"]
    # the capacity names one disk per instance at most
    assert models.INSTANCES_MAX <= definitions["capacity"]["properties"]["vm_disks"]["maxItems"]
    host = (ROOT / "launcher/internal/host/host.go").read_text(encoding="utf-8")
    command = re.search(r"len\(out\) < (\d+)", host)
    command_pattern = definitions["evidence_process"]["properties"]["command"]["pattern"]
    allowed = re.fullmatch(r"\^\[ -~\]\{1,(\d+)\}\$", command_pattern)
    assert command, "host.go bounds no command name"
    assert allowed, "the contract's command pattern changed"
    assert command.group(1) == allowed.group(1)
    run = (ROOT / "launcher/internal/lima/run.go").read_text(encoding="utf-8")
    assert _go_value(run, "TailMax") == str(models.TAIL_MAX)
    evidence = (ROOT / "launcher/internal/watchdog/evidence.go").read_text(encoding="utf-8")
    assert _go_value(evidence, "MaxProcesses") == str(models.EVIDENCE_PROCESSES_MAX)
    assert _go_value(evidence, "MaxGroups") == str(models.EVIDENCE_GROUPS_MAX)


def _go_pattern(text: str, name: str) -> str:
    match = re.search(rf"\b{name}\s*=\s*regexp\.MustCompile\(`([^`]+)`\)", text)
    assert match, name
    return match.group(1)


def _go_strings(text: str, name: str) -> list[str]:
    """The items of a Go string list `var <name> = []string{...}`, in their order."""
    match = re.search(rf"^var {name} = \[\]string\{{([^}}]*)\}}", text, re.M)
    assert match, name
    return re.findall(r'"([^"]*)"', match.group(1))


def test_the_launchers_names_and_patterns_are_their_sources() -> None:
    """The names and patterns the launcher copies are their sources': the disk names of a Lima instance (`DISK_NAMES`
    of `agent_runner.workvm.shell`, read from its text because importing it loads the runner's VM code), the schemas
    of an order, a result and a report, a result's outcomes, the states of an instance, the triggers of an evidence
    snapshot, the network of a start, and the patterns of IDs, times, keys, signatures, boot data and error codes
    (`contracts/common.json`, `contracts/launcher/objects.json`)."""
    shell = (ROOT / "src/agent_runner/workvm/shell.py").read_text(encoding="utf-8")
    runner = re.search(r"^DISK_NAMES = \(([^)]*)\)$", shell, re.M)
    assert runner, "shell.py names no DISK_NAMES"
    launcher = ROOT / "launcher"
    source = {
        path.relative_to(launcher).as_posix(): path.read_text(encoding="utf-8")
        for path in sorted(launcher.rglob("*.go"))
        if not path.name.endswith("_test.go") and "build" not in path.relative_to(launcher).parts
    }
    state = source["internal/state/state.go"]
    assert _go_strings(state, "DiskNames") == re.findall(r'"([^"]*)"', runner.group(1))
    definitions = json.loads(CONTRACT.read_text(encoding="utf-8"))["$defs"]
    common = json.loads((ROOT / "contracts/common.json").read_text(encoding="utf-8"))["$defs"]
    orders_go, agent = source["internal/orders/orders.go"], source["internal/agent/agent.go"]
    assert {branch["properties"]["schema"]["const"] for branch in definitions["order"]["anyOf"]} == {
        _go_value(orders_go, "SchemaOrder").strip('"')
    }
    results = definitions["result"]["anyOf"]
    assert {branch["properties"]["schema"]["const"] for branch in results} == {
        _go_value(agent, "ResultSchema").strip('"')
    }
    assert {branch["properties"]["outcome"]["const"] for branch in results} == set(
        re.findall(r'Outcome: "(\w+)"', agent)
    )
    schema = re.search(r'^const Schema = "([^"]+)"$', source["internal/report/report.go"], re.M)
    assert schema, "report.go names no Schema"
    assert schema.group(1) == definitions["report"]["properties"]["schema"]["const"]
    states = re.search(r"^// The states of the contract\.\nconst \(\n(.*?)\n\)", state, re.M | re.S)
    assert states, "state.go names no states"
    assert re.findall(r'= "(\w+)"', states.group(1)) == definitions["instance"]["properties"]["state"]["enum"]
    triggers = {found for text in source.values() for found in re.findall(r'(?:Snapshot|Take)\("(\w+)"\)', text)}
    assert triggers == set(definitions["evidence"]["properties"]["trigger"]["enum"])
    network = definitions["start_params"]["properties"]["network"]["const"]
    assert re.findall(r'params\["network"\] != "(\w+)"|Network: "(\w+)"', orders_go) == [("", network), (network, "")]
    copies = (
        ("internal/orders/orders.go", "uuidPattern", common["uuid"]),
        ("internal/orders/orders.go", "timePattern", common["time"]),
        ("internal/orders/orders.go", "vmPattern", common["vm_id"]),
        ("internal/orders/orders.go", "shaPattern", common["sha256_hex"]),
        ("internal/orders/orders.go", "keyPattern", common["hub_key_id"]),
        ("internal/orders/orders.go", "sigPattern", common["b64u_64"]),
        ("internal/orders/orders.go", "b64uPattern", definitions["boot"]),
        ("internal/state/state.go", "vmPattern", common["vm_id"]),
        ("internal/state/state.go", "shaPattern", common["sha256_hex"]),
        ("internal/hub/client.go", "hubKeyIDPattern", common["hub_key_id"]),
        ("internal/hub/client.go", "codePattern", common["error_code"]),
        ("internal/config/config.go", "deviceIDPattern", common["uuid"]),
    )
    for path, name, definition in copies:
        assert _go_pattern(source[path], name) == definition["pattern"], (path, name)


def test_the_contract_names_where_the_boot_data_land() -> None:
    """The contract says what happens to the boot data (the amendment of ADR-2020 of 2026-12-23): they reach the VM
    unchanged as the file `lima.BootPath`, not as cloud-init user data, and the guest decodes them."""
    template = (ROOT / "launcher/internal/lima/template.go").read_text(encoding="utf-8")
    match = re.search(r'^const BootPath = "([^"]+)"$', template, re.M)
    assert match, "template.go names no BootPath"
    definitions = json.loads(CONTRACT.read_text(encoding="utf-8"))["$defs"]
    for description in (definitions["start_params"]["description"], definitions["boot"]["description"]):
        assert match.group(1) in description
        assert "the guest decodes them" in description
        assert "the launcher neither decodes, reads nor keeps" in description
    assert "not as cloud-init user data" in definitions["start_params"]["description"]


def test_the_vectors_cover_every_kind_and_one_kind_the_launcher_refuses() -> None:
    kinds = [item["order"]["kind"] for item in vectors()["orders"]]
    assert set(models.KINDS) <= set(kinds)
    assert [kind for kind in kinds if kind not in models.KINDS] == ["reboot"]


if __name__ == "__main__":
    VECTORS.parent.mkdir(parents=True, exist_ok=True)
    VECTORS.write_text(text(), encoding="utf-8")
    sys.exit(0)
