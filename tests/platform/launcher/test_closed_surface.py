"""L8 of ADR-2020: a closed surface.

No listening socket, the three order kinds of section 3 and the closed faults, a report and a result of exactly the
contract's fields (contracts/launcher/objects.json, package ML-03), and the network of the VMs from the closed list the
installation loads once (open decision O-2020-2), never changed by a process at run time.
"""

from __future__ import annotations

import json
import re
from typing import Any

from tests.platform.launcher.source import CONTRACT, go_files

LISTENERS = (
    "net.Listen",
    "ListenAndServe",
    "ListenPacket",
    "ListenUnix",
    "ListenTCP",
    "ListenUDP",
    "http.Serve",
    ".Serve(",
)


def contract() -> dict[str, Any]:
    loaded: dict[str, Any] = json.loads(CONTRACT.read_text(encoding="utf-8"))["$defs"]
    return loaded


def tags(text: str, struct: str) -> set[str]:
    """The JSON names of the fields of a Go struct."""
    match = re.search(rf"type {struct} struct \{{(.*?)\n\}}", text, re.S)
    assert match, struct
    return set(re.findall(r'json:"([a-z_0-9]+)', match.group(1)))


def test_no_listening_socket() -> None:
    for path, text in go_files().items():
        for listener in LISTENERS:
            assert listener not in text, (path, listener)


def test_the_kinds_and_faults_are_the_contracts() -> None:
    orders = go_files()["internal/orders/orders.go"]
    kinds = {branch["properties"]["kind"]["const"] for branch in contract()["order"]["anyOf"]}
    assert kinds == {"start", "stop", "delete"}
    assert 'kind != "start" && kind != "stop" && kind != "delete"' in orders
    faults = re.findall(r'^\t\w+\s+Fault = "([a-z_]+)"', orders, re.M)
    assert faults == contract()["fault"]["enum"]


def test_the_report_and_the_result_are_the_contracts() -> None:
    report = go_files()["internal/report/report.go"]
    defs = contract()
    assert tags(report, "Report") == set(defs["report"]["required"])
    assert tags(report, "Capacity") == set(defs["capacity"]["required"])
    assert tags(report, "Health") == set(defs["health"]["required"])
    assert tags(report, "Instance") == set(defs["instance"]["required"])
    assert tags(report, "Image") == set(defs["image"]["required"])
    assert tags(report, "VMDisk") == set(defs["vm_disk"]["required"])
    evidence = go_files()["internal/watchdog/evidence.go"]
    assert tags(evidence, "Evidence") == set(defs["evidence"]["required"])
    assert tags(evidence, "Process") == set(defs["evidence_process"]["required"])
    assert tags(evidence, "Group") == set(defs["evidence_group"]["required"])
    agent = go_files()["internal/agent/agent.go"]
    assert tags(agent, "Result") == set(defs["result"]["anyOf"][0]["required"])
    assert '"launcher-report/v1"' in report
    assert '"launcher-result/v1"' in agent


def test_a_start_orders_image_is_exactly_its_definition() -> None:
    """The launcher accepts a start order's image of exactly the fields of the definition the contract names for it
    (`$defs/start_image`, ML-05): its required digest and size, alone or with the one optional field, the address to
    fetch it from; its parsed image has these fields and no other, and an extra one is refused `schema`. The report's
    image (`$defs/image`) is the required fields alone and never names an address."""
    defs = contract()
    reference = defs["start_params"]["properties"]["image"]["$ref"]
    start = defs[reference.removeprefix("#/$defs/")]
    assert start["additionalProperties"] is False
    fields = set(start["properties"])
    required = set(start["required"])
    assert fields - required == {"address"}
    orders = go_files()["internal/orders/orders.go"]
    listed = re.findall(r"^\t(\w+Keys)\s*=\s*\[\]string\{([^}]*)\}", orders, re.M)
    image_lists = {name: set(re.findall(r'"(\w+)"', items)) for name, items in listed if "sha256" in items}
    assert image_lists == {"imageKeys": required, "addressKeys": fields}, listed
    assert "!(exactKeys(image, imageKeys) || exactKeys(image, addressKeys))" in orders
    assert tags(orders, "Image") == fields
    # the report's image is the required fields alone
    report = go_files()["internal/report/report.go"]
    assert tags(report, "Image") == set(defs["image"]["properties"]) == set(defs["image"]["required"]) == required
    assert "address" not in report


def test_a_start_orders_address_is_the_contracts() -> None:
    """The launcher checks an image's address as the contract writes it: `https://` and the contract's characters, at
    most the contract's length in bytes (every character of the class is one byte), checked apart from the pattern
    because RE2 repeats at most 1,000 times."""
    address = contract()["start_image"]["properties"]["address"]
    found = re.fullmatch(r"\^https://\[(.+)\]\{1,(\d+)\}\$", address["pattern"])
    assert found, address["pattern"]
    orders = go_files()["internal/orders/orders.go"]
    pattern = re.search(r"\baddressPattern\s*=\s*regexp\.MustCompile\(`([^`]+)`\)", orders)
    assert pattern, "orders.go names no addressPattern"
    assert pattern.group(1) == f"^https://[{found.group(1)}]+$"
    longest = re.search(r"^\tmaxAddress\s*=\s*(\d+)$", orders, re.M)
    assert longest, "orders.go names no maxAddress"
    assert int(longest.group(1)) == len("https://") + int(found.group(2))
    assert "!okAddress || len(address) > maxAddress" in orders


def test_the_network_is_one_of_the_closed_list_loaded_at_the_installation() -> None:
    config = go_files()["internal/config/config.go"]
    template = go_files()["internal/lima/template.go"]
    listed = re.search(r"var Networks = \[\]string\{([^}]*)\}", config)
    assert listed
    names = set(re.findall(r'"(\w+)"', listed.group(1)))
    assert names == set(re.findall(r'^\t"(\w+)":\s', template, re.M)) == {"user", "vznat"}
    assert "Network: a.Config.Network" in go_files()["internal/agent/agent.go"]


def test_only_the_evidence_snapshot_reads_the_whole_process_table() -> None:
    """ADR-2020 section 3: KERN_PROC_ALL only when the watchdog fires or a limactl call hits its deadline; the report
    counts the account's processes by KERN_PROC_RUID (`host.ProcessesOf`)."""
    readers = {path for path, text in go_files().items() if re.search(r"host\.Processes(?!Of)", text)}
    assert readers == {"internal/watchdog/evidence.go"}, readers
    assert "host.ProcessesOf(m.UID)" in go_files()["internal/agent/meter.go"]


def test_the_vm_gets_nothing_of_the_host() -> None:
    template = go_files()["internal/lima/template.go"]
    for needed in ("plain: true", "mounts: []", "loadDotSSHPubKeys: false", "forwardAgent: false"):
        assert needed in template, needed
