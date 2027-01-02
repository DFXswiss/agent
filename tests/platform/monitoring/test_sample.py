"""U-MON sample: the test stack's textfile comes from the runner's own renderer and carries every metric of the
table, the capacity-low variant, repeated writes with growing counters, and the command line."""

from __future__ import annotations

import re
import stat
from pathlib import Path

import pytest
from agent_monitoring import sample, stack

from agent_runner.metrics import textfile


def values(text: str, name: str) -> list[float]:
    return [float(line.rsplit(" ", 1)[1]) for line in text.splitlines() if re.match(rf"{name}(\{{| )", line)]


def test_writes_every_metric_like_the_runner(tmp_path: Path) -> None:
    path = sample.write(tmp_path, 1795600000.0)
    assert path == tmp_path / textfile.FILE_NAME
    assert stat.S_IMODE(path.stat().st_mode) == textfile.FILE_MODE
    text = path.read_text(encoding="utf-8")
    names = stack.textfile_metrics(text)
    assert names == {metric.name for metric in textfile.metrics_of(sample.snapshot(0.0), spend=sample.SPEND)}
    # 43 + the work VM slots and their capacity (ADR-059 addendum 4) + the admission per kind (05 section 3.8)
    # + the six work VM start counters (13-work-vm.md section 7) + the session placements and room checks (HOT-32)
    # + the VMs set aside (HOT-34) + the store connections (HOT-40) + the failed work VM starts and the queue of
    # session starts and the start timeouts (HOT-42) + the late platform calls (HOT-46) + the rejected outbox items
    # (HOT-44) + the subscriptions that cannot be measured (05 section 10.6a) + the silent work VMs (HOT-45)
    # + the five series of GitHub's quota (HOT-52) + the eight series of the memory inside the VMs
    # (08-monitoring.md section 1.1) + the memory and the threads of both guest services (HOT-55)
    # + whether the boundary of the work VMs holds (HOT-57) + the workgroup VMs closed for new sessions (`vm cordon`)
    # + the idle rounds after a moved target branch + the threads of the runner daemon (2026-12-02) + the failed
    # steps of the work VM passes and the refused checks of the runner process and its restarts when it can no longer
    # start threads or open files + the admission's longest wait and idle cores (Release 44) + the free disk inside a
    # VM, its minimum and its alarm (ADR-539) + the memory of the runner daemon, the stalls of its event loop and the
    # store connections retired after a large message (2026-12-04) + the outdated work image (HOT-60) + whether the
    # volume of the work VM slot homes is mounted (HOT-25) + the refused foreign GitHub identities (ADR-628) + the
    # fallback reads and the webhook counts of GitHub's webhooks (ADR-798 addendum 1)
    # + the seven series of the hub client's lanes (c92f3ca0) + the failed wipes of closed tasks (ADR-776)
    # + the requests by whether their owner's webhooks are live (ADR-2032 S0)
    # + the outdated VMs and retired goldens kept longer than the bound (PR-5895)
    # - the moved-target counter, which left the runner (ADR-1316 P9b)
    # - the total and the free VM slots of the device (contracts/changes/VM-SLOTS.md)
    assert len(names) == 114
    assert 'agent_runner_store_connections_retired_total{pool="agent-runner"} 3' in text
    assert 'agent_runner_hub_requests_in_flight{lane="control"} 2' in text
    assert 'agent_runner_hub_connections_max{lane="bulk"} 8' in text
    assert 'agent_runner_hub_client_rebuilds_total{lane="bulk"} 1' in text
    assert values(text, "agent_runner_hub_unreachable_seconds") == [0.0, 0.0]
    assert values(text, "agent_runner_process_threads") == [180]
    assert values(text, "agent_runner_process_memory_bytes") == [400 * 1024**2]
    assert values(text, "agent_runner_device_loop_stalls_total") == [2]
    assert values(text, "agent_runner_workvm_unresponsive") == [0]
    assert values(text, "agent_runner_workvm_image_outdated") == [0]
    assert values(text, "agent_runner_workvm_boundary_ok") == [1]
    assert values(text, "agent_runner_admission_wait_seconds") == [0, 0, 0]
    assert values(text, "agent_runner_admission_cpu_idle_cores") == [6.5]
    assert 'agent_runner_vm_placements_total{reason="new_vm"} 2' in text
    assert 'agent_runner_vm_room_checks_total{result="full"} 1' in text
    assert values(text, "agent_runner_device_vms_broken") == [0]
    assert values(text, "agent_runner_textfile_timestamp_seconds") == [1795600000.0]
    assert values(text, "agent_runner_device_capacity_low") == [0]
    assert values(text, "agent_runner_vm_probe_ok") == [1, 0]
    assert 'agent_runner_session_model_tokens_total{vm="vm-0a1b2c3d",session="' in text
    assert 'agent_runner_device_model_spend_usd{window="day"} 1.25' in text


def test_capacity_low_variant(tmp_path: Path) -> None:
    text = sample.write(tmp_path, 1.0, capacity_low=True).read_text(encoding="utf-8")
    assert values(text, "agent_runner_device_capacity_low") == [1]
    assert "agent_runner_device_vm_slots" not in text  # no number of VM places (contracts/changes/VM-SLOTS.md)
    assert values(text, "agent_runner_vm_memory_alarm") == [1]  # the running VM below its memory reserve
    assert values(text, "agent_runner_vm_disk_low") == [1]  # ... and below its free disk minimum (ADR-539)


def test_the_running_vm_has_memory_inside_without_an_alarm(tmp_path: Path) -> None:
    text = sample.write(tmp_path, 1.0).read_text(encoding="utf-8")
    assert values(text, "agent_runner_vm_memory_alarm") == [0]
    assert values(text, "agent_runner_vm_disk_low") == [0]
    assert values(text, "agent_runner_vm_guest_disk_free_bytes") == [12 * 1024**3]
    assert 'agent_runner_vm_memory_state{vm="vm-0a1b2c3d",kind="agent",state="ok"} 1' in text


def test_repeated_writes_advance_time_and_counters(tmp_path: Path) -> None:
    ticks = iter([100.0, 115.0, 130.0])
    slept: list[float] = []
    path = sample.run(
        tmp_path, capacity_low=False, count=3, interval=15.0, clock=lambda: next(ticks), sleep=slept.append
    )
    text = path.read_text(encoding="utf-8")
    assert slept == [15.0, 15.0]
    assert values(text, "agent_runner_textfile_timestamp_seconds") == [130.0]
    assert values(text, "agent_runner_vm_network_receive_bytes_total")[0] == 1000 + 2 * 4096
    assert sorted(item.name for item in tmp_path.iterdir()) == [textfile.FILE_NAME]


def test_command_line(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert sample.main(["--dir", str(tmp_path), "--capacity-low", "--count", "0"]) == 0
    assert "wrote" in capsys.readouterr().out
    text = (tmp_path / textfile.FILE_NAME).read_text(encoding="utf-8")
    assert values(text, "agent_runner_device_capacity_low") == [1]
