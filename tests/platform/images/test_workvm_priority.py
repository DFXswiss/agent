"""HOT-45: the work VM keeps its control channel ahead of the jobs. The job helper starts every job in
`workvm-jobs.slice` with nice, low I/O priority and the slice capped at vCPU - 1; parallel test tools get vCPU - 1
workers by default; `wait` no longer starts `systemctl` while it waits; sshd over vsock and Lima's guest agent run in
the control slice with priority; provisioning installs all of it. The helper is imported from its path (no systemd,
no VM); `subprocess.run` is replaced."""

from __future__ import annotations

import configparser
import importlib.machinery
import importlib.util
import io
import json
import subprocess
from pathlib import Path
from typing import Any

import pytest

FILES = Path(__file__).resolve().parents[3] / "images" / "workvm" / "files"
HELPER = FILES / "usr" / "local" / "sbin" / "workvm-job"
UNITS = FILES / "etc" / "systemd" / "system"
PROVISION = FILES.parent / "provision.sh"


@pytest.fixture
def job(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    loader = importlib.machinery.SourceFileLoader("workvm_job_priority", str(HELPER))
    spec = importlib.util.spec_from_loader("workvm_job_priority", loader)
    assert spec is not None
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    monkeypatch.setattr(module, "ROOT", str(tmp_path / "jobs"))
    monkeypatch.setattr(module.signal, "signal", lambda *args: None)  # `_run` would replace pytest's SIGTERM handler
    monkeypatch.setattr(module, "lower_own_oom", lambda: None)  # `_run` would lower pytest's own OOM score as root
    return module


def recorder(monkeypatch: pytest.MonkeyPatch, job: Any, returncode: int = 0) -> list[list[str]]:
    calls: list[list[str]] = []

    def run(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        calls.append(list(argv))
        return subprocess.CompletedProcess(argv, returncode)

    monkeypatch.setattr(job.subprocess, "run", run)
    return calls


@pytest.mark.parametrize(("cpus", "workers"), [(4, 3), (16, 15), (1, 1), (None, 1)])
def test_jobs_get_vcpu_minus_one(job: Any, monkeypatch: pytest.MonkeyPatch, cpus: int | None, workers: int) -> None:
    monkeypatch.setattr(job.os, "cpu_count", lambda: cpus)
    assert job.job_workers() == workers
    env = job.job_env()
    assert env["PYTEST_XDIST_AUTO_NUM_WORKERS"] == str(workers)
    assert {key: env[key] for key in job.BASE_ENV} == job.BASE_ENV


def test_a_job_starts_in_the_jobs_slice_with_low_priority_and_the_slice_is_capped(
    job: Any, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    calls = recorder(monkeypatch, job)
    monkeypatch.setattr(job.os, "cpu_count", lambda: 4)
    monkeypatch.setattr(job.sys, "stdin", io.StringIO(json.dumps({"command": "pytest -n auto"})))
    job.cmd_start("j-00000000000a", "/workspace", "0")
    started, capped = calls
    assert started[:2] == ["systemd-run", "--quiet"]
    assert "--slice=workvm-jobs.slice" in started
    priority = {
        "--property=Nice=10",
        "--property=IOSchedulingClass=best-effort",
        "--property=IOSchedulingPriority=7",
        "--property=OOMScoreAdjust=500",
    }
    assert priority <= set(started)
    assert capped == ["systemctl", "set-property", "--runtime", "workvm-jobs.slice", "CPUQuota=300%"]
    assert json.loads(capsys.readouterr().out) == {"job_id": "j-00000000000a", "state": "running"}


def test_the_job_environment_has_the_worker_default_and_the_session_wins(
    job: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    seen: dict[str, Any] = {}

    class Child:
        pid = 4242

        def __init__(self, argv: list[str], **kwargs: Any) -> None:
            seen.update(kwargs["env"])

        def wait(self, timeout: float | None = None) -> int:
            return 0

    monkeypatch.setattr(job.subprocess, "Popen", Child)
    monkeypatch.setattr(job.os, "cpu_count", lambda: 8)
    directory = Path(job.ROOT) / "j-00000000000b"
    directory.mkdir(parents=True)
    (directory / "spec.json").write_text(json.dumps({"command": "true", "env": {"PYTEST_XDIST_AUTO_NUM_WORKERS": "2"}}))
    job.cmd_run("j-00000000000b")
    assert seen["PYTEST_XDIST_AUTO_NUM_WORKERS"] == "2"
    (directory / "state.json").unlink()
    (directory / "supervised").unlink()  # a job runs once (HOT-60): this is a second job in the same directory
    (directory / "spec.json").write_text(json.dumps({"command": "true", "env": {}}))
    job.cmd_run("j-00000000000b")
    assert seen["PYTEST_XDIST_AUTO_NUM_WORKERS"] == "7"


def test_wait_reads_the_state_file_and_asks_systemd_once(
    job: Any, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    calls = recorder(monkeypatch, job)  # `systemctl is-active` answers 0: the unit runs
    clock = iter(range(1000))
    monkeypatch.setattr(job.time, "monotonic", lambda: next(clock) * 0.1)
    monkeypatch.setattr(job.time, "sleep", lambda seconds: None)
    directory = Path(job.ROOT) / "j-00000000000c"
    directory.mkdir(parents=True)
    (directory / "output").write_bytes(b"abc")
    (directory / "state.json").write_text(json.dumps({"state": "running", "started_at": 1}))
    job.cmd_wait("j-00000000000c", "3", "10", "2")  # no new output for the whole wait
    header = json.loads(capsys.readouterr().out.splitlines()[0])
    assert (header["state"], header["output_bytes"], header["body_bytes"]) == ("running", 3, 0)
    assert len(calls) == 1  # before: one `systemctl` per 100 ms of waiting


def test_wait_of_a_job_whose_supervisor_vanished_reports_it_killed(
    job: Any, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    recorder(monkeypatch, job, returncode=3)  # the unit is gone
    monkeypatch.setattr(job.time, "sleep", lambda seconds: None)
    directory = Path(job.ROOT) / "j-00000000000d"
    directory.mkdir(parents=True)
    (directory / "output").write_bytes(b"x")
    (directory / "state.json").write_text(json.dumps({"state": "running", "started_at": 1}))
    job.cmd_wait("j-00000000000d", "-1", "10", "0")
    header = json.loads(capsys.readouterr().out.splitlines()[0])
    assert header["state"] == "killed"


def _unit(name: str) -> configparser.ConfigParser:
    """A unit file read as INI (keys lower case)."""
    parser = configparser.ConfigParser(strict=False, interpolation=None)
    parser.read_string((UNITS / name).read_text(encoding="utf-8"))
    return parser


def test_the_control_channel_has_priority_over_the_jobs() -> None:
    sshd = _unit("sshd-vsock@.service")["Service"]
    agent = _unit("lima-guestagent.service.d/workvm-control.conf")["Service"]
    control = _unit("workvm-control.slice")["Slice"]
    jobs = _unit("workvm-jobs.slice")["Slice"]
    for service in (sshd, agent):
        assert service["slice"] == "workvm-control.slice"
        assert int(service["cpuweight"]) == 1000
        assert int(service["nice"]) < 0
        assert int(service["oomscoreadjust"]) < 0
    assert int(control["cpuweight"]) > 10 * int(jobs["cpuweight"])
    assert int(control["ioweight"]) > 10 * int(jobs["ioweight"])


def test_make_platform_test_leaves_one_core_free(monkeypatch: pytest.MonkeyPatch) -> None:
    """`PLATFORM_TEST_WORKERS` defaults to cores - 1 (before: 4, one worker per vCPU of a standard work VM)."""
    monkeypatch.delenv("PLATFORM_TEST_WORKERS", raising=False)
    monkeypatch.delenv("MAKEFLAGS", raising=False)
    root = FILES.parents[2]
    show = "--eval=show-workers: ; @echo $(CORES) $(PLATFORM_TEST_WORKERS)"
    shown = subprocess.run(
        ["make", "-s", "-C", str(root), show, "show-workers"],
        capture_output=True,
        text=True,
        check=True,
    )
    cores, workers = (int(value) for value in shown.stdout.split())
    assert workers == max(1, cores - 1)


def test_the_disks_of_a_work_vm_run_write_through() -> None:
    """HOT-61: every virtio disk (at boot and attached later, whole disks only) is set to write through, so the guest
    sends no flush requests (each one an fsync of the disk image on the host); provisioning installs the rule and
    applies it before the packages."""
    rule = FILES / "etc" / "udev" / "rules.d" / "60-workvm-write-through.rules"
    lines = [line for line in rule.read_text(encoding="utf-8").splitlines() if line and not line.startswith("#")]
    assert lines == [
        'ACTION=="add|change", SUBSYSTEM=="block", KERNEL=="vd[a-z]*", ENV{DEVTYPE}=="disk",'
        ' ATTR{queue/write_cache}="write through"'
    ]
    text = PROVISION.read_text(encoding="utf-8")
    install = '"$FILES/etc/udev/rules.d/60-workvm-write-through.rules" /etc/udev/rules.d/60-workvm-write-through.rules'
    assert install in text
    trigger = "udevadm trigger --action=change --subsystem-match=block"
    assert text.index(install) < text.index("udevadm control --reload") < text.index(trigger)
    assert text.index(trigger) < text.index("udevadm settle") < text.index("apt-get update")


def test_session_vms_keep_their_flushes() -> None:
    """HOT-61: the rule belongs to the work image only; the golden of the session VMs keeps write back (its state
    must survive a power cut, 37 flushes per second measured for all session VMs together)."""
    images = FILES.parents[1]
    assert not list((images / "files").rglob("*write-through*"))
    golden = [images / "golden.yaml", *sorted((images / "provision").rglob("*.sh"))]
    assert all("write_cache" not in path.read_text(encoding="utf-8") for path in golden)


def test_provisioning_installs_the_slices_and_the_guest_agent_drop_in() -> None:
    text = PROVISION.read_text(encoding="utf-8")
    for name in ("workvm-control.slice", "workvm-jobs.slice", "lima-guestagent.service.d/workvm-control.conf"):
        assert f'"$FILES/etc/systemd/system/{name}"' in text
    assert text.index("workvm-jobs.slice") < text.index("systemctl daemon-reload")
