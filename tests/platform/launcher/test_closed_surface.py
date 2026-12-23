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


def test_a_start_orders_image_and_a_reports_image_are_each_their_definition() -> None:
    """#2231 (ML-05) gives a start order's image its own definition with the optional address (`$defs/start_image`); a
    report's image stays `$defs/image`. Before #2231 a start order's image is `$defs/image`, and the launcher already
    reads the address #2231 adds; in both states each image of the launcher matches its own definition."""
    defs = contract()
    reference = defs["start_params"]["properties"]["image"]["$ref"]
    name = reference.removeprefix("#/$defs/")
    assert name in {"image", "start_image"}, reference
    start = defs[name]
    orders = go_files()["internal/orders/orders.go"]
    order_image = tags(orders, "Image")
    accepted = re.search(r"addressKeys\s*=\s*\[\]string\{([^}]*)\}", orders)
    plain = re.search(r"imageKeys\s*=\s*\[\]string\{([^}]*)\}", orders)
    assert accepted
    assert plain
    # the report's image: digest and size only, before and after #2231
    report_image = tags(go_files()["internal/report/report.go"], "Image")
    assert report_image == {"sha256", "size_bytes"}
    assert set(defs["image"]["required"]) == set(defs["image"]["properties"]) == report_image
    assert set(re.findall(r'"(\w+)"', plain.group(1))) == report_image
    if name == "start_image":
        assert set(start["properties"]) == order_image
        assert set(start["required"]) == report_image
        assert start["additionalProperties"] is False
    else:
        # before #2231: the address is the one field #2231 adds
        assert set(start["properties"]) | {"address"} == order_image
    assert set(re.findall(r'"(\w+)"', accepted.group(1))) == order_image == {"sha256", "size_bytes", "address"}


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
