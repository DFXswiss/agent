"""The contracts version is computed from `contracts/` (CON-04 basis, docs/platform/spec/07-testing.md section 4)."""

from __future__ import annotations

import hashlib
import importlib.util
from pathlib import Path
from types import ModuleType

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]


def _load_script() -> ModuleType:
    spec = importlib.util.spec_from_file_location("contracts_version", REPO_ROOT / "scripts" / "contracts_version.py")
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


script = _load_script()


def test_default_root_is_the_contracts_directory() -> None:
    assert script.DEFAULT_ROOT == REPO_ROOT / "contracts"


def _tree(root: Path) -> None:
    (root / "api").mkdir(parents=True)
    (root / "api" / "a.json").write_text("{}\n")
    (root / "README.md").write_text("x\n")
    (root / "VERSION").write_text("old\n")
    (root / "api" / "VERSION").write_text("nested files named VERSION are hashed\n")
    (root / ".DS_Store").write_bytes(b"\0")
    for skipped in ("node_modules", "__pycache__", ".pytest_cache"):
        (root / "tools" / skipped).mkdir(parents=True, exist_ok=True)
        (root / "tools" / skipped / "x").write_text("ignored")


def test_manifest_definition(tmp_path: Path) -> None:
    _tree(tmp_path)
    assert script.contract_files(tmp_path) == ["README.md", "api/VERSION", "api/a.json"]
    lines = "".join(
        f"{hashlib.sha256((tmp_path / rel).read_bytes()).hexdigest()}  {rel}\n"
        for rel in ("README.md", "api/VERSION", "api/a.json")
    )
    assert script.compute(tmp_path) == hashlib.sha256(lines.encode()).hexdigest()


def test_main_prints_the_version_of_the_root(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    _tree(tmp_path)
    assert script.main(["--root", str(tmp_path)]) == 0
    assert capsys.readouterr().out == script.compute(tmp_path) + "\n"
    assert (tmp_path / "VERSION").read_text() == "old\n"


def test_main_reads_the_contracts_of_the_repository_by_default(capsys: pytest.CaptureFixture[str]) -> None:
    assert script.main([]) == 0
    assert capsys.readouterr().out == script.compute(REPO_ROOT / "contracts") + "\n"


def test_main_refuses_a_root_that_is_no_directory(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert script.main(["--root", str(tmp_path / "missing")]) == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == f"{tmp_path / 'missing'}: no contracts directory\n"


def test_print_only(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert script.main(["--root", str(tmp_path)]) == 0
    assert capsys.readouterr().out.strip() == hashlib.sha256(b"").hexdigest()
    assert not (tmp_path / "VERSION").exists()
