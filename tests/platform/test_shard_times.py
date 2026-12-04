"""`scripts/shard_times.py` (ADR-552): the times file of the shards from the reports or job logs of GitHub runs, and the
plan of a shard count."""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path
from types import ModuleType

import pytest

ROOT = Path(__file__).resolve().parents[2]


def load() -> ModuleType:
    spec = importlib.util.spec_from_file_location("shard_times_under_test", ROOT / "scripts" / "shard_times.py")
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


times = load()
PREFIX = times.pytest_shard.REPORT_PREFIX


def test_merge_reads_reports_and_job_logs_and_keeps_the_longest_time(tmp_path: Path) -> None:
    report = tmp_path / "report.json"
    report.write_text(json.dumps({"shard": "1/2", "files": {"tests/a.py": 10.0, "tests/b.py": 4.0}}), encoding="utf-8")
    log = tmp_path / "job.log"
    line = PREFIX + json.dumps({"shard": "2/2", "files": {"tests/b.py": 6.5, "tests/c.py": 1.0}})
    stamp = "2026-12-04T18:05:00.0000000Z"
    log.write_text(f"{stamp} collected 3 items\n{stamp} {line}\n", encoding="utf-8")
    assert times.merge([str(report), str(log)]) == {"tests/a.py": 10.0, "tests/b.py": 6.5, "tests/c.py": 1.0}


def test_merge_refuses_an_input_without_a_report(tmp_path: Path) -> None:
    log = tmp_path / "job.log"
    log.write_text("no measurement here\n", encoding="utf-8")
    with pytest.raises(SystemExit, match="no report"):
        times.merge([str(log)])


def test_plan_divides_each_shard_by_the_workers() -> None:
    rows = times.plan({"tests/a.py": 40.0, "tests/b.py": 20.0, "tests/c.py": 20.0}, 2, 4)
    assert rows == [(1, 10.0, ["tests/a.py"]), (2, 10.0, ["tests/b.py", "tests/c.py"])]


def test_main_merges_and_plans(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    report = tmp_path / "report.json"
    measured = {"shard": "1/1", "files": {"tests/a.py": 120.04, "tests/b.py": 60.0}}
    report.write_text(json.dumps(measured), encoding="utf-8")
    out = tmp_path / "times.json"
    assert times.main(["merge", "--out", str(out), str(report)]) == 0
    written = json.loads(out.read_text(encoding="utf-8"))
    assert written["files"] == {"tests/a.py": 120.0, "tests/b.py": 60.0}
    assert written["about"] == times.HEADER
    assert times.main(["plan", "--times", str(out), "--count", "2", "--workers", "1"]) == 0
    printed = capsys.readouterr().out.splitlines()
    assert printed == ["2 files, 3.0 minutes in all", "shard 1/2: 2.0 min, 1 files", "shard 2/2: 1.0 min, 1 files"]
