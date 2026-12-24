"""The launcher reads the orders exactly as the hub signs them (ADR-2020 section 4, contracts/launcher/objects.json).

`launcher/internal/orders/testdata/vectors.json` holds orders signed by the hub's own code
(`agent_hub.launcher.orders.wire` with a test key), and the Go tests of `launcher/internal/orders` check that the
launcher accepts each and refuses each change of it. This test rebuilds the vectors with the hub's code and compares
them with the committed file, and checks that the hub's contract admits each order of a known kind, so a change of the
hub's signing or of the contract that the launcher does not follow fails here. The vector `start_with_address` names the
image's address, which this revision's contract does not have: the hub's contract refuses it and the launcher refuses it
`schema` (`orders_test.go`); pull request #2231 (ML-05 part 2) adds the address to the contract and the launcher
together. `python3 -I tests/platform/launcher/test_order_vectors.py` writes the file anew.

The launcher's other copies of what the hub defines are tied to the hub's definitions here as well: the signed texts of
a request and an answer with their labels, time window, nonce size and largest body (`agent_core.signing`); the report
period, the grace for a result, the time an order is handed out, the queue bound, the bound of calls at once and the
closed faults in their order; the sizes of a start, its reserve, the boot data, the tail of a result and the bounds of
an evidence snapshot (`agent_hub.launcher`, `contracts/`); and the longest pause a Retry-After of the hub asks for
(`agent_runner.sync.http`). The reserve of a start is the hub's one value (`orders.RESERVE_GIB`) in every start it
serves, never a producer's. The runner's hub origin and busy share (`agent_runner.sync.http.hub_origin`,
`agent_runner.vm.hostload.busy_pct` and `percent`) are written as vector files the Go tests read and compared here
with the runner's functions byte for byte; the script writes them anew as well. The texts of the identity files the Go
tests read (`launcher/internal/config/testdata/identity.json`) carry the verdict of the runner's reader
(`agent_runner.identity`), which is checked here.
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
from pydantic import BaseModel, ValidationError

from agent_core import signing
from agent_core.signing import HubSigner
from agent_hub.crypto.encoding import MAX_SAFE_INTEGER, b64u_encode, format_time
from agent_hub.errors import ERROR_STATUSES
from agent_hub.launcher import models, orders
from agent_hub.launcher.models import PARAMS
from agent_runner import identity as runner_identity
from agent_runner.errors import RunnerError
from agent_runner.sync.http import RETRY_AFTER_MAX_S, hub_origin
from agent_runner.vm.hostload import MACH_WRAP, CpuTicks, busy_pct, percent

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


ORIGINS = ROOT / "launcher" / "internal" / "config" / "testdata" / "origins.json"
LOAD = ROOT / "launcher" / "internal" / "host" / "testdata" / "load.json"
ORIGIN_URLS = (
    "https://hub.example",
    "https://Hub.Example/",
    "HTTPS://hub.example",
    "https://hub.example:443",
    "https://hub.example:443/",
    "https://hub.example:8443",
    "http://127.0.0.1:8080",
    "http://localhost:80",
    "http://[::1]:8000",
    "https://user@hub.example",
    "https://hub.example/v1",
    "https://hub.example?x=1",
    "https://hub.example#top",
    "https://hub.example/?",
    "ftp://hub.example",
)
"""The hub URLs of launcher/internal/config's Origin vectors: the default port left out, the host in lower case, an
IPv6 address in brackets, a loopback test hub over HTTP, and URLs the runner refuses."""
BUSY: tuple[tuple[CpuTicks, CpuTicks], ...] = (
    (CpuTicks(100, 200), CpuTicks(150, 300)),
    (CpuTicks(0, 0), CpuTicks(1, 8)),
    (CpuTicks(0, 0), CpuTicks(2, 3)),
    (CpuTicks(0, 0), CpuTicks(10, 10)),
    (CpuTicks(0, 0), CpuTicks(0, 10)),
    (CpuTicks(5, 10), CpuTicks(5, 10)),
    (CpuTicks(5, 10), CpuTicks(4, 12)),
    (CpuTicks(5, 10), CpuTicks(6, 9)),
    (CpuTicks(0, 0), CpuTicks(10, 5)),
    (CpuTicks(4294967200, 4294967000, MACH_WRAP), CpuTicks(40, 400, MACH_WRAP)),
    (CpuTicks(7, 9, MACH_WRAP), CpuTicks(7, 9, MACH_WRAP)),
    (CpuTicks(0, 4294967290, MACH_WRAP), CpuTicks(10, 2, MACH_WRAP)),
)
"""The readings of launcher/internal/host's BusyPct vectors: counters that grow, stand still, go back or move less in
total than in idle, and Mach counters that wrap at 2^32."""
PERCENTS = ((0, 1), (1, 2), (1, 200), (1, 201), (2, 3), (3, 8), (397, 400), (199, 200), (16384, 16384), (5, 4))
"""The parts and wholes of launcher/internal/host's Percent vectors: the rounding half up and the bound of 100."""


def dumped(data: dict[str, Any]) -> str:
    """A vector file's text: the form of the committed files, compared byte for byte."""
    return json.dumps(data, indent=1, sort_keys=True) + "\n"


def origin_vectors() -> dict[str, Any]:
    """The origins `agent_runner.sync.http.hub_origin` gives (null: it refuses the URL)."""
    found: list[dict[str, Any]] = []
    for url in ORIGIN_URLS:
        try:
            origin = hub_origin(url)
        except ValueError:
            found.append({"url": url, "origin": None, "host": None})
            continue
        found.append({"url": url, "origin": origin.base_url, "host": origin.host})
    return {
        "comment": "the origins agent_runner.sync.http.hub_origin gives (base_url and host; null: it refuses the URL) "
        "(tests/platform/launcher/test_order_vectors.py)",
        "origins": found,
    }


def _reading(ticks: CpuTicks) -> dict[str, Any]:
    return {"idle": ticks.idle, "total": ticks.total, "wrap": ticks.wrap}


def load_vectors() -> dict[str, Any]:
    """What `busy_pct` and `percent` of `agent_runner.vm.hostload` give (busy_pct null: no measurement)."""
    return {
        "comment": "busy_pct and percent of agent_runner.vm.hostload (busy_pct null: no measurement) "
        "(tests/platform/launcher/test_order_vectors.py)",
        "busy": [
            {"before": _reading(before), "now": _reading(now), "busy_pct": busy_pct(before, now)}
            for before, now in BUSY
        ],
        "percent": [{"part": part, "whole": whole, "percent": percent(part, whole)} for part, whole in PERCENTS],
    }


def test_the_committed_origins_and_loads_are_the_runners() -> None:
    """launcher/internal/config's Origin and launcher/internal/host's BusyPct and Percent are copies of the runner's
    `hub_origin`, `busy_pct` and `percent`: their Go tests read these files, and the files are what the runner's
    functions give, byte for byte."""
    assert ORIGINS.read_text(encoding="utf-8") == dumped(origin_vectors())
    assert LOAD.read_text(encoding="utf-8") == dumped(load_vectors())


def _checked(kind: str, spec: dict[str, Any], boot: bytes | None) -> dict[str, Any]:
    checked = orders.checked_params(kind, {**spec, **({} if boot is None else {"boot": b64u_encode(boot)})})
    checked.pop("boot", None)
    return checked


def hub_knows_the_address() -> bool:
    """Whether the hub's contract has the address of a start order's image (#2231, ML-05, adds `models.StartImage`)."""
    start_image = getattr(models, "StartImage", None)
    return start_image is not None and "address" in start_image.model_fields


def _contract_knows_the_address() -> bool:
    """Whether contracts/launcher/objects.json gives a start order's image an address (#2231 adds it)."""
    definitions = json.loads(CONTRACT.read_text(encoding="utf-8"))["$defs"]
    reference = definitions["start_params"]["properties"]["image"]["$ref"]
    # the report's image keeps no address in either state
    assert "address" not in definitions["image"]["properties"]
    return "address" in definitions[reference.removeprefix("#/$defs/")]["properties"]


def test_the_hub_and_the_contract_are_in_the_same_state() -> None:
    """The hub's model and contracts/launcher/objects.json both have the address, or neither has it yet."""
    assert hub_knows_the_address() == _contract_knows_the_address()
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
    and the contract's (the launcher starts with this one and takes no other); an order's deadline ends before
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
    """The bounds the launcher checks on an order are the contract's and the hub's: the sizes of a start (`vm_cpus` of
    `contracts/common.json`, the memory, the disk and the reserve of `start_params`), the size of its image and the
    boot data (the hub's `BOOT_MAX` and the contract's length of its text). The launcher has no size of its own: each
    VM gets the size its order names."""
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
    # the images the report names keep the same bound (state.go, the files of the image directory)
    state = (ROOT / "launcher/internal/state/state.go").read_text(encoding="utf-8")
    held = re.search(r"^const MaxImageBytes = (.+)$", state, re.M)
    assert held, "state.go bounds no held image"
    assert _go_int(held.group(1).strip()) == launcher_size[1]
    assert "info.Size() > 0 && info.Size() <= MaxImageBytes" in state
    assert _go_value(source, "BootMax") == str(models.BOOT_MAX)
    boot_short = re.search(r"len\(bootText\) < (\d+)", source)
    boot_text = re.search(r"len\(bootText\) > (\d+)", source)
    assert boot_short, "orders.go bounds no boot text from below"
    assert boot_text, "orders.go bounds no boot text"
    assert int(boot_short.group(1)) == definitions["boot"]["minLength"]
    assert int(boot_text.group(1)) == definitions["boot"]["maxLength"]


def test_the_launchers_lists_and_evidence_keep_the_contracts_bounds() -> None:
    """The other bounds the launcher keeps are the contract's and the hub's as well: the lists of a report (the hub's
    `INSTANCES_MAX` and `IMAGES_MAX`) and the VMs of an installation, the tail of a result, and the bounds of an
    evidence snapshot and of its command names."""
    definitions = json.loads(CONTRACT.read_text(encoding="utf-8"))["$defs"]
    state = (ROOT / "launcher/internal/state/state.go").read_text(encoding="utf-8")
    report = definitions["report"]["properties"]
    assert int(_go_value(state, "MaxInstances")) == models.INSTANCES_MAX == report["instances"]["maxItems"]
    assert int(_go_value(state, "MaxImages")) == models.IMAGES_MAX == report["images"]["maxItems"]
    # the capacity names one disk per instance at most, and an installation allows no more VMs than a report names
    assert definitions["capacity"]["properties"]["vm_disks"]["maxItems"] >= models.INSTANCES_MAX
    config = (ROOT / "launcher/internal/config/config.go").read_text(encoding="utf-8")
    assert int(_go_value(config, "MaxVMs")) == models.INSTANCES_MAX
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


def _field_bounds(model: type[BaseModel], name: str) -> tuple[int, int]:
    """The bounds `ge` and `le` of an integer field of a hub model, as its `Annotated` field names them."""
    low: object = None
    high: object = None
    for item in model.model_fields[name].metadata:
        low = getattr(item, "ge", low)
        high = getattr(item, "le", high)
    assert isinstance(low, int), (model.__name__, name)
    assert isinstance(high, int), (model.__name__, name)
    return low, high


def test_the_reports_figures_and_the_hubs_answers_keep_their_contracts() -> None:
    """Each bound the launcher keeps a figure of its report to is one constant, equal to the contract's and the hub's
    model's: a count of the health (`maxCount` of meter.go, `$defs/count`, every count field of `Health`), the load and
    the cores of the capacity (`maxLoadMilli`, `maxCores`) and a figure in MiB (`MaxMiB` of report.go, `$defs/mib`);
    meter.go writes no such bound as a literal besides its constants. The hub's answers are taken only within their
    contracts: `OpenOrdersMax` of agent.go is the largest `open_orders` of a report's answer, the most orders of an
    orders answer and the hub's `QUEUE_MAX`, and both checks name it; `ResultStates` are the states of a result's
    answer and the hub's; the only `report_s` taken is the contract's, the value of `Period`."""
    meter = (ROOT / "launcher/internal/agent/meter.go").read_text(encoding="utf-8")
    report = (ROOT / "launcher/internal/report/report.go").read_text(encoding="utf-8")
    definitions = json.loads(CONTRACT.read_text(encoding="utf-8"))["$defs"]
    count = definitions["count"]["maximum"]
    # the health's bound is the snapshot's one constant (test_every_count_of_a_snapshot_keeps_the_contracts_bound)
    assert _go_value(meter, "maxCount") == "watchdog.MaxCount"
    health = definitions["health"]["properties"]
    counted = [name for name, field in health.items() if field == {"$ref": "#/$defs/count"}]
    assert counted, "the health names no count"
    for name in counted:
        assert _field_bounds(models.Health, name) == (0, count), name
    capacity = definitions["capacity"]["properties"]
    load = int(_go_value(meter, "maxLoadMilli"))
    assert load == capacity["load_milli"]["maximum"] == _field_bounds(models.Capacity, "load_milli")[1]
    cores = int(_go_value(meter, "maxCores"))
    assert cores == capacity["cpu_cores"]["maximum"] == _field_bounds(models.Capacity, "cpu_cores")[1]
    mib = re.search(r"^const MaxMiB = ([\d_]+)$", report, re.M)
    assert mib, "report.go names no MaxMiB"
    assert int(mib.group(1)) == definitions["mib"]["maximum"] == _field_bounds(models.Capacity, "memory_mib")[1]
    assert "min(bytes/mib, MaxMiB)" in report
    # every bound in the code of meter.go is one of its constants, written once
    code = "\n".join(line for line in meter.splitlines() if not line.lstrip().startswith("//"))
    assert sorted(re.findall(r"\b\d[\d_]{3,}\b", code)) == sorted(["10_000_000", "1024"])
    agent = (ROOT / "launcher/internal/agent/agent.go").read_text(encoding="utf-8")
    api = ROOT / "contracts/api"
    open_orders = json.loads((api / "device-launcher-report.response.json").read_text(encoding="utf-8"))
    listed = json.loads((api / "device-launcher-orders.response.json").read_text(encoding="utf-8"))
    result = json.loads((api / "device-launcher-result.response.json").read_text(encoding="utf-8"))
    bound = int(_go_value(agent, "OpenOrdersMax"))
    assert bound == open_orders["properties"]["open_orders"]["maximum"] == listed["properties"]["orders"]["maxItems"]
    assert bound == orders.QUEUE_MAX
    assert open_orders["properties"]["open_orders"]["minimum"] == 0
    assert "*open < 0 || *open > OpenOrdersMax" in agent
    assert "len(*answer.Orders) > OpenOrdersMax" in agent
    states = result["properties"]["state"]["enum"]
    assert _go_strings(agent, "ResultStates") == states == [orders.DONE, orders.FAILED, orders.EXPIRED]
    assert "seconds != int64(Period/time.Second)" in agent


def test_a_refusal_ends_a_result_only_where_the_hub_never_holds_it() -> None:
    """A signed refusal ends the wait of a result only when the hub will never hold it: `ResultFinal` of agent.go are
    exactly the codes `record_result` raises (`agent_hub.launcher.orders`), `ResultFinalStatus` their one status
    (`agent_hub.errors.ERROR_STATUSES`), and agent.go ends a result on a refusal only through both; every other refusal
    keeps the result waiting."""
    agent = (ROOT / "launcher/internal/agent/agent.go").read_text(encoding="utf-8")
    raised = sorted(set(re.findall(r'HubError\("(\w+)"\)', inspect.getsource(orders.record_result))))
    assert _go_strings(agent, "ResultFinal") == raised == ["not_found"]
    status = re.search(r"^const ResultFinalStatus = (\d+)$", agent, re.M)
    assert status, "agent.go names no ResultFinalStatus"
    assert {ERROR_STATUSES[code] for code in raised} == {(int(status.group(1)),)}
    assert "refusal.Status == ResultFinalStatus && slices.Contains(ResultFinal, refusal.Code)" in agent
    assert agent.count("finalRefusal(") == 2
    assert "case errors.As(err, &refusal) && finalRefusal(refusal):" in agent


def test_every_count_of_a_snapshot_keeps_the_contracts_bound() -> None:
    """Every count of an evidence snapshot (`$defs/count`, also a group's) is given at most at `MaxCount` of
    evidence.go, the contract's bound and the one constant the report's health keeps to: an oversized kernel reading
    never makes a snapshot - and with it every report that carries the outstanding ones - invalid."""
    evidence = (ROOT / "launcher/internal/watchdog/evidence.go").read_text(encoding="utf-8")
    definitions = json.loads(CONTRACT.read_text(encoding="utf-8"))["$defs"]
    assert int(_go_value(evidence, "MaxCount")) == definitions["count"]["maximum"]
    fields = re.search(r"^type Evidence struct \{(.*?)\n\}", evidence, re.M | re.S)
    assert fields, "evidence.go has no Evidence"
    names = {tag: name for name, tag in re.findall(r'^\t(\w+)\s+\S+\s+`json:"(\w+)"`', fields.group(1), re.M)}
    properties = definitions["evidence"]["properties"]
    counted = [name for name, field in properties.items() if field == {"$ref": "#/$defs/count"}]
    assert counted, "the evidence names no count"
    for name in counted:
        assert re.search(rf"^\t\t{names[name]}:\s+min\(.+, MaxCount\),$", evidence, re.M), name
    assert definitions["evidence_group"]["properties"]["count"] == {"$ref": "#/$defs/count"}
    assert "Count: min(count, MaxCount)" in evidence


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
    snapshot, the network of a start, the keys of an order and of its parameters, and the patterns of IDs, times, keys,
    signatures, boot data and error codes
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
    listed = dict(re.findall(r"^\t(\w+Keys)\s*=\s*\[\]string\{([^}]*)\}", orders_go, re.M))
    order_keys = set(re.findall(r'"(\w+)"', listed["orderKeys"]))
    assert all(set(branch["properties"]) == order_keys for branch in definitions["order"]["anyOf"])
    assert set(re.findall(r'"(\w+)"', listed["startKeys"])) == set(definitions["start_params"]["properties"])
    one_key = {*definitions["stop_params"]["properties"]}
    for branch in definitions["delete_params"]["anyOf"]:
        one_key |= set(branch["properties"])
    assert set(re.findall(r'exactKeys\(params, \[\]string\{"(\w+)"\}\)', orders_go)) == one_key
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


def _go_path(expression: str, targets: dict[str, str], variables: dict[str, str]) -> str:
    """The path a Go expression of constants, literals and local variables joins with `+`; a variable the function does
    not assign (a loop variable, a parameter) as `{<variable>}`."""
    path = ""
    for raw in expression.split("+"):
        part = raw.strip()
        if part in targets:
            path += targets[part]
        elif part.startswith('"'):
            path += part.strip('"')
        elif part in variables:
            rest = {name: value for name, value in variables.items() if name != part}
            path += _go_path(variables[part], targets, rest)
        else:
            path += "{" + part + "}"
    return path


def _go_routes(agent: str) -> set[tuple[str, str]]:
    """The method and the path of every call of the hub in agent.go: each function's own `name := expression` are
    followed, so a path built in a local variable is the path it holds."""
    targets = {name: _go_value(agent, name).strip('"') for name in ("ReportTarget", "OrdersTarget")}
    found: set[tuple[str, str]] = set()
    for function in re.split(r"^func ", agent, flags=re.M):
        variables = dict(re.findall(r"^\t+(\w+) := (.+)$", function, re.M))
        for method, expression in re.findall(r'\.Hub\.Call\(ctx, "([A-Z]+)", ([^,]+),', function):
            found.add((method, _go_path(expression, targets, variables)))
    return found


def test_the_route_guard_reads_the_path_a_variable_holds() -> None:
    """The guard of the routes follows a local variable: a changed path in it changes the routes it finds."""
    agent = (ROOT / "launcher/internal/agent/agent.go").read_text(encoding="utf-8")
    assert ("POST", "/v1/device/launcher/orders/{id}/result") in _go_routes(agent)
    changed = agent.replace('id + "/result"', 'id + "/results"')
    assert changed != agent
    assert ("POST", "/v1/device/launcher/orders/{id}/results") in _go_routes(changed)
    assert ("POST", "/v1/device/launcher/orders/{id}/result") not in _go_routes(changed)


def test_the_launchers_calls_of_the_hub_are_the_hubs() -> None:
    """What the launcher copies of the hub's API: the method and path of its three routes (`contracts/api/INDEX.json`,
    the path parameter by its name there), the fields of their answers it reads, the signature headers and the time
    forms (`agent_core.signing`, `agent_hub.crypto.encoding`), the largest integer of the canonical form, the code it
    puts in place of an unreadable error code (`error_code` of `contracts/common.json`) and its version before the
    release build sets one (the report's `version`)."""
    launcher = ROOT / "launcher/internal"
    agent = (launcher / "agent/agent.go").read_text(encoding="utf-8")
    client = (launcher / "hub/client.go").read_text(encoding="utf-8")
    index = json.loads((ROOT / "contracts/api/INDEX.json").read_text(encoding="utf-8"))["endpoints"]
    routes = {(row["method"], row["path"]) for row in index if row["path"].startswith("/v1/device/launcher/")}
    assert _go_routes(agent) == routes
    # the answer of a report and of a result is read with hub.Fields (exactly its one member), the orders by their tags
    answers = (
        ("device-launcher-report.response", "open_orders", 'hub.Fields(answer, "open_orders")'),
        ("device-launcher-orders.response", "orders", 'json:"orders"'),
        ("device-launcher-orders.response", "report_s", 'json:"report_s"'),
        ("device-launcher-result.response", "state", 'hub.Fields(answer, "state")'),
    )
    for schema, field, read in answers:
        assert read in agent, field
        api = json.loads((ROOT / "contracts/api" / f"{schema}.json").read_text(encoding="utf-8"))
        assert field in api["properties"], (schema, field)
    sent = re.findall(r'request\.Header\.Set\("(Agent-[\w-]+)"', client)
    read_headers = re.findall(r'header\.Values\("(Agent-[\w-]+)"\)', client)
    assert [name.lower() for name in sent] == [
        signing.HEADER_KEY,
        signing.HEADER_TIME,
        signing.HEADER_NONCE,
        signing.HEADER_SIGNATURE,
    ]
    assert [name.lower() for name in read_headers] == [
        signing.HEADER_HUB_KEY,
        signing.HEADER_HUB_TIME,
        signing.HEADER_HUB_SIGNATURE,
    ]
    # Go's layouts are its reference time written in the form; the hub writes that time in its own form
    reference = datetime(2006, 1, 2, 15, 4, 5, tzinfo=UTC)
    assert set(re.findall(r'"(2006-01-02T[^"]*)"', client)) == {signing.format_time(int(reference.timestamp()))}
    contract_times = {
        layout
        for name in ("orders/orders.go", "report/report.go", "watchdog/evidence.go")
        for layout in re.findall(r'"(2006-01-02T[^"]*)"', (launcher / name).read_text(encoding="utf-8"))
    }
    assert contract_times == {format_time(reference)}
    canonical_go = (launcher / "orders/canonical.go").read_text(encoding="utf-8")
    canonical = re.search(r"^const maxSafe = 1<<(\d+) - 1$", canonical_go, re.M)
    assert canonical, "canonical.go names no maxSafe"
    assert (1 << int(canonical.group(1))) - 1 == MAX_SAFE_INTEGER
    common = json.loads((ROOT / "contracts/common.json").read_text(encoding="utf-8"))["$defs"]
    refusal_code = re.search(r"^func refusalCode\(.*?^\}", client, re.M | re.S)
    assert refusal_code, "client.go reads no code of a refusal"
    unknown = set(re.findall(r'return "(\w+)"', refusal_code.group(0)))
    assert len(unknown) == 1, "client.go names no one code for an unreadable error"
    assert re.fullmatch(common["error_code"]["pattern"], unknown.pop())
    main = (ROOT / "launcher/cmd/agent-launcher/main.go").read_text(encoding="utf-8")
    version = re.search(r'^var version = "([^"]+)"$', main, re.M)
    report = json.loads(CONTRACT.read_text(encoding="utf-8"))["$defs"]["report"]["properties"]
    assert version, "main.go names no version"
    assert re.fullmatch(report["version"]["pattern"], version.group(1))


def test_the_launchers_identity_files_are_the_runners() -> None:
    """The identity files the launcher shares with the runner are in the runner's format (`agent_runner.identity`: the
    file names, the platform kind, the key ID of a device, the fields of both files and the key file's version)."""
    config = (ROOT / "launcher/internal/config/config.go").read_text(encoding="utf-8")
    assert f'filepath.Join(dir, "{runner_identity.DEVICE_FILE}")' in config
    assert f'filepath.Join(dir, "{runner_identity.KEYS_DIR}", "{runner_identity.KEY_FILE}")' in config
    kind = re.search(r'device\.Kind != "(\w+)"', config)
    assert kind, "config.go checks no device kind"
    assert kind.group(1) in runner_identity.DEVICE_KINDS
    go_key = re.search(r'KeyID:\s+"([^"]+)" \+ strings\.ReplaceAll\(device\.DeviceID, "-", ""\)', config)
    runner_source = inspect.getsource(runner_identity)
    runner_key = re.search(r'return "([^"]+)" \+ uuid\.UUID\(self\.device_id\)\.hex', runner_source)
    assert go_key, "config.go builds no key ID"
    assert runner_key, "agent_runner.identity builds no key ID"
    assert go_key.group(1) == runner_key.group(1)
    device_fields = re.search(r"^type deviceFile struct \{(.*?)\n\}", config, re.M | re.S)
    key_fields = re.search(r"^type keyFile struct \{(.*?)\n\}", config, re.M | re.S)
    runner_device = re.search(r"fields = \(([^)]*)\)", inspect.getsource(runner_identity.parse_device))
    runner_keys = re.search(r"set\(parsed\) != \{([^}]*)\}", inspect.getsource(runner_identity.parse_keys))
    key_version = re.search(r"keys\.V != (\d+)", config)
    assert device_fields, "config.go has no deviceFile"
    assert key_fields, "config.go has no keyFile"
    assert runner_device, "agent_runner.identity.parse_device names no fields"
    assert runner_keys, "agent_runner.identity.parse_keys names no fields"
    assert key_version, "config.go checks no version of the key file"
    device_names = set(re.findall(r'"(\w+)"', runner_device.group(1)))
    key_names = set(re.findall(r'"(\w+)"', runner_keys.group(1)))
    assert set(re.findall(r'json:"(\w+)"', device_fields.group(1))) == device_names
    assert set(re.findall(r'json:"(\w+)"', key_fields.group(1))) == key_names
    assert int(key_version.group(1)) == runner_identity.KEY_VERSION


IDENTITY = ROOT / "launcher" / "internal" / "config" / "testdata" / "identity.json"


def _runner_takes(parse: Callable[[bytes], object], text: str) -> bool:
    """Whether the runner's reader takes the text of an identity file."""
    try:
        parse(text.encode("utf-8"))
    except RunnerError:
        return False
    return True


def test_the_identity_vectors_are_the_runners_verdicts() -> None:
    """launcher/internal/config reads the identity files as the runner does: its Go test takes exactly the texts of
    testdata/identity.json marked valid, and each mark is the runner's reader's verdict (`parse_device`, `parse_keys`).
    Every device text is a platform device of the file's hub, so the launcher's own rules on top (the kind, the hub,
    a UUIDv7) decide none of them. The launcher's time of an enrollment and its size of the X25519 key are the
    runner's."""
    vectors = json.loads(IDENTITY.read_text(encoding="utf-8"))
    assert _runner_takes(runner_identity.parse_device, vectors["device"])
    assert _runner_takes(runner_identity.parse_keys, vectors["key"])
    for item in vectors["devices"]:
        assert _runner_takes(runner_identity.parse_device, item["text"]) == item["valid"], item["name"]
        if item["valid"]:
            parsed = json.loads(item["text"])
            assert (parsed["kind"], parsed["hub_url"]) == ("platform", vectors["hub_url"]), item["name"]
    for item in vectors["keys"]:
        assert _runner_takes(runner_identity.parse_keys, item["text"]) == item["valid"], item["name"]
    assert {item["valid"] for item in vectors["devices"]} == {True, False}
    assert {item["valid"] for item in vectors["keys"]} == {True, False}
    config = (ROOT / "launcher/internal/config/config.go").read_text(encoding="utf-8")
    runner_source = inspect.getsource(runner_identity)
    time_re = re.search(r'^_TIME_RE = re\.compile\(r"([^"]+)"\)$', runner_source, re.M)
    raw_length = re.search(r"^_RAW_KEY_LENGTH = (\d+)$", runner_source, re.M)
    assert time_re, "agent_runner.identity names no _TIME_RE"
    assert raw_length, "agent_runner.identity names no _RAW_KEY_LENGTH"
    assert _go_pattern(config, "enrolledPattern") == time_re.group(1).replace(r"\d", "[0-9]")
    assert re.search(rf"^const kemSize = {raw_length.group(1)}$", config, re.M)


def test_the_launchers_files_are_the_installations() -> None:
    """The files the launcher shares with its installation: what `images/launcher/install.sh` writes and creates (the
    configuration's path, schema and fields, the directories of the home) and `stall-rehearsal.sh` reads (the log)."""
    config = (ROOT / "launcher/internal/config/config.go").read_text(encoding="utf-8")
    install = (ROOT / "images/launcher/install.sh").read_text(encoding="utf-8")
    settings = re.search(r'^settings="([^"]+)"$', install, re.M)
    written = re.search(r'^(\{"schema":"([^"]+)",.*\})$', install, re.M)
    fields = re.search(r"^type Config struct \{(.*?)\n\}", config, re.M | re.S)
    assert settings, "install.sh names no settings directory"
    assert written, "install.sh writes no configuration"
    assert fields, "config.go has no Config"
    assert _go_value(config, "Path") == f'"{settings.group(1)}/config.json"'
    assert _go_value(config, "Schema") == f'"{written.group(2)}"'
    assert re.findall(r'"(\w+)":', written.group(1)) == re.findall(r'json:"(\w+)"', fields.group(1))
    # the installation refuses a count of VMs the configuration would refuse: its bound is the launcher's
    vms_max = re.search(r"^vms_max=(\d+)$", install, re.M)
    assert vms_max, "install.sh names no vms_max"
    assert vms_max.group(1) == _go_value(config, "MaxVMs")
    made = set(re.findall(r'"\$root\$home/([\w/]+)"', install))
    joined = set(re.findall(r'filepath\.Join\(c\.Home, "([\w.]+)"\)', config))
    assert made == (joined - {"launcher.log"}) | {f"identity/{runner_identity.KEYS_DIR}"}
    rehearsal = (ROOT / "images/launcher/stall-rehearsal.sh").read_text(encoding="utf-8")
    log = re.search(r"^log=\$home/(\S+)$", rehearsal, re.M)
    assert log, "stall-rehearsal.sh reads no log"
    assert log.group(1) in joined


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
    ORIGINS.write_text(dumped(origin_vectors()), encoding="utf-8")
    LOAD.write_text(dumped(load_vectors()), encoding="utf-8")
    sys.exit(0)
