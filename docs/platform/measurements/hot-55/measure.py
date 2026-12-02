"""HOT-55 wake-up measurement from /proc only: the whole VM and every thread of one process over a window.

Usage: python3 measure.py <pid> <seconds> [<thread names json>]

* VM: ``ctxt`` and ``intr`` of ``/proc/stat``; the ``IPI*`` and ``arch_timer`` rows of ``/proc/interrupts`` (summed
  over the CPUs); user, system and idle share of ``/proc/stat`` ``cpu``
* process: per thread ``voluntary_ctxt_switches`` and ``nonvoluntary_ctxt_switches`` of
  ``/proc/<pid>/task/<tid>/status`` and ``utime + stime`` of ``/proc/<pid>/task/<tid>/stat``; threads that ended in
  the window count what they did until their last sample
* per thread name: the optional JSON file maps native thread IDs to Python thread names (``control_proc.py``
  writes it on SIGUSR2); threads are grouped by name, unknown ones under their ``comm``

Prints one JSON object: rates per second and cores (CPU seconds per second).
"""

from __future__ import annotations

import json
import os
import re
import signal
import sys
import time
from pathlib import Path

TICKS = os.sysconf("SC_CLK_TCK")


def vm() -> dict[str, float]:
    values: dict[str, float] = {}
    for line in Path("/proc/stat").read_text().splitlines():
        parts = line.split()
        if parts[0] in ("ctxt", "intr"):
            values[parts[0]] = float(parts[1])
        elif parts[0] == "cpu":
            numbers = [float(part) for part in parts[1:]]
            values["user"] = numbers[0] + numbers[1]
            values["system"] = numbers[2] + numbers[5] + numbers[6]
            values["idle"] = numbers[3] + numbers[4]
            values["total"] = sum(numbers[:8])
    cpus = os.cpu_count() or 1
    for line in Path("/proc/interrupts").read_text().splitlines()[1:]:
        name, _, rest = line.partition(":")
        name = name.strip()
        counts = rest.split()[:cpus]
        if not all(count.isdigit() for count in counts):
            continue
        label = " ".join(rest.split()[cpus:])
        if name.startswith("IPI") or "arch_timer" in label:
            key = name if name.startswith("IPI") else "arch_timer"
            values[key] = values.get(key, 0.0) + sum(float(count) for count in counts)
    return values


def threads(pid: int) -> dict[int, tuple[float, float, float, str]]:
    """tid -> (voluntary, nonvoluntary, cpu seconds, comm)."""
    found: dict[int, tuple[float, float, float, str]] = {}
    root = Path(f"/proc/{pid}/task")
    for task in root.iterdir():
        try:
            status = (task / "status").read_text()
            stat = (task / "stat").read_text()
        except OSError:
            continue
        voluntary = nonvoluntary = 0.0
        for line in status.splitlines():
            if line.startswith("voluntary_ctxt_switches:"):
                voluntary = float(line.split()[1])
            elif line.startswith("nonvoluntary_ctxt_switches:"):
                nonvoluntary = float(line.split()[1])
        comm = stat[stat.index("(") + 1 : stat.rindex(")")]
        fields = stat[stat.rindex(")") + 2 :].split()
        cpu = (float(fields[11]) + float(fields[12])) / TICKS
        found[int(task.name)] = (voluntary, nonvoluntary, cpu, comm)
    return found


def thread_names(pid: int, names_file: Path | None) -> dict[str, str]:
    """Ask the process for its thread names (SIGUSR2, ``control_proc.py``) and read them."""
    if names_file is None:
        return {}
    names_file.unlink(missing_ok=True)
    os.kill(pid, signal.SIGUSR2)
    for _ in range(100):
        if names_file.exists():
            return dict(json.loads(names_file.read_text()))
        time.sleep(0.02)
    return {}


def main() -> int:
    pid, seconds = int(sys.argv[1]), float(sys.argv[2])
    names_file = Path(sys.argv[3]) if len(sys.argv) > 3 else None
    names = thread_names(pid, names_file)
    first_vm, first = vm(), threads(pid)
    began = time.monotonic()
    last = dict(first)
    while time.monotonic() - began < seconds:
        time.sleep(min(1.0, seconds - (time.monotonic() - began)))
        last.update(threads(pid))
    elapsed = time.monotonic() - began
    second_vm, current = vm(), threads(pid)
    names = {**names, **thread_names(pid, names_file)}
    groups: dict[str, dict[str, float]] = {}
    for tid, (voluntary, _nonvoluntary, cpu, comm) in last.items():
        before = first.get(tid, (0.0, 0.0, 0.0, comm))
        # "Thread-17 (process_request_thread)": one connection of a threading server; grouped without the number
        name = re.sub(r"^Thread-\d+ ", "", names.get(str(tid), f"{comm} (not named: ended or new)"))
        group = groups.setdefault(name, {"threads": 0, "voluntary": 0.0, "cores": 0.0})
        group["threads"] += 1
        group["voluntary"] += (voluntary - before[0]) / elapsed
        group["cores"] += (cpu - before[2]) / elapsed
    total = second_vm["total"] - first_vm["total"]
    result = {
        "seconds": round(elapsed, 1),
        "vm": {
            key: round((second_vm[key] - first_vm[key]) / elapsed)
            for key in sorted(second_vm)
            if key not in ("user", "system", "idle", "total")
        },
        "vm_share": {key: round((second_vm[key] - first_vm[key]) / total, 3) for key in ("user", "system", "idle")},
        "process": {
            "threads_now": len(current),
            "voluntary": round(sum(group["voluntary"] for group in groups.values())),
            "cores": round(sum(group["cores"] for group in groups.values()), 3),
        },
        # the service alone: without the harness's own threads in the process (repro-*: the simulated agents)
        "service": {
            "threads": sum(int(g["threads"]) for name, g in groups.items() if not name.startswith("repro-")),
            "voluntary": round(sum(g["voluntary"] for name, g in groups.items() if not name.startswith("repro-"))),
            "cores": round(sum(g["cores"] for name, g in groups.items() if not name.startswith("repro-")), 3),
        },
        "groups": {
            name: {"threads": int(g["threads"]), "voluntary": round(g["voluntary"]), "cores": round(g["cores"], 3)}
            for name, g in sorted(groups.items(), key=lambda item: -item[1]["voluntary"])
        },
    }
    print(json.dumps(result, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
