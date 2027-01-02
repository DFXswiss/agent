"""ADR-2546: ESLint and Prettier read the files of the web client the branch changed (`scripts/web_lint.py`), and every
file whenever something else could change what they say of it.

The two programs are stand-ins here that print their call; `tests/platform/test_ci_start_rule.py` pins where the light
check gives the merge base, and `tests/platform/test_light_consistency.py` that no rule of ESLint reads another file."""

from __future__ import annotations

import importlib.util
import os
import subprocess
from pathlib import Path
from types import ModuleType

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts" / "web_lint.py"


def load_tool() -> ModuleType:
    spec = importlib.util.spec_from_file_location("web_lint_tool", SCRIPT)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


TOOL = load_tool()
CALL = '#!/bin/sh\necho "$(basename "$0") $*"\nexit "${CODE:-0}"\n'
EVERY = {"eslint": "eslint --max-warnings 0 .\n", "prettier": "prettier --check .\n"}
NONE = "{}: the branch changes no file it reads\n"


def git(root: Path, *args: str) -> str:
    names = {
        f"GIT_{role}_{part}": "t@example.invalid" for role in ("AUTHOR", "COMMITTER") for part in ("NAME", "EMAIL")
    }
    done = subprocess.run(["git", *args], cwd=root, env={**os.environ, **names}, check=True, capture_output=True)
    return done.stdout.decode().strip()


@pytest.fixture
def web(tmp_path: Path) -> Path:
    """A repository with a web client and the stand-ins, which git does not hold."""
    git(tmp_path, "init", "-q", "-b", "feature")
    programs = tmp_path / "web" / "node_modules" / ".bin"
    programs.mkdir(parents=True)
    for name in TOOL.COMMANDS:
        (programs / name).write_text(CALL, encoding="utf-8")
        (programs / name).chmod(0o755)
    write(tmp_path, ".gitignore", "node_modules/\n")
    for name in ("web/src/a.ts", "web/src/b.tsx", "web/README.md", "web/package.json", "src/a.ts"):
        write(tmp_path, name, "one\n")
    return tmp_path


def write(root: Path, name: str, text: str) -> None:
    """Writes a file and commits every change."""
    (root / name).parent.mkdir(parents=True, exist_ok=True)
    (root / name).write_text(text, encoding="utf-8")
    commit(root)


def commit(root: Path) -> None:
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", "change")


def lint(
    web: Path, monkeypatch: pytest.MonkeyPatch, capfd: pytest.CaptureFixture[str], program: str, base: str
) -> tuple[int, str]:
    """The exit code and the output of the program behind the first line of the script."""
    monkeypatch.setenv("WEB_BASE", base)
    code = TOOL.main([program], web)
    out = capfd.readouterr().out
    return code, out if out == NONE.format(program) else out.partition("\n")[2]


@pytest.mark.parametrize("program", TOOL.COMMANDS)
def test_only_the_changed_files_are_read(
    web: Path, monkeypatch: pytest.MonkeyPatch, capfd: pytest.CaptureFixture[str], program: str
) -> None:
    """Also those of an earlier commit and a renamed one under its new name; a deleted file and a file outside of the web
    client are not read, and a link only by ESLint, as in a whole folder."""
    base = git(web, "rev-parse", "HEAD")
    write(web, "web/src/a.ts", "two\n")
    write(web, "src/a.ts", "two\n")
    write(web, "web/README.md", "two\n")
    (web / "web/src/b.tsx").rename(web / "web/src/[c] d.tsx")
    (web / "web/src/link.ts").symlink_to("a.ts")
    commit(web)
    expected = {
        "eslint": "eslint --max-warnings 0 --no-warn-ignored -- src/[c] d.tsx src/a.ts src/link.ts\n",
        "prettier": "prettier --check --ignore-unknown -- README.md src/[c] d.tsx src/a.ts\n",
    }
    assert lint(web, monkeypatch, capfd, program, base) == (0, expected[program])
    monkeypatch.setenv("CODE", "1")
    assert lint(web, monkeypatch, capfd, program, base)[0] == 1


@pytest.mark.parametrize("program", TOOL.COMMANDS)
@pytest.mark.parametrize(
    "changed",
    [
        "web/eslint.config.js",
        "web/eslint/i18n.js",
        "web/package.json",
        "web/package.yaml",
        "web/package-lock.json",
        "web/.nvmrc",
        "web/.prettierrc",
        "web/.prettierignore",
        "web/src/.prettierrc.json",
        "web/prettier.config.mjs",
        "web/eslint.config.ts",
        "web/.gitignore",
        "web/src/.editorconfig",
        ".editorconfig",
        "Makefile",
        "scripts/web_lint.py",
        ".github/workflows/platform-pr-check.yml",
    ],
)
def test_a_change_of_a_setting_reads_every_file(
    web: Path, monkeypatch: pytest.MonkeyPatch, capfd: pytest.CaptureFixture[str], program: str, changed: str
) -> None:
    base = git(web, "rev-parse", "HEAD")
    write(web, changed, "two\n")
    assert lint(web, monkeypatch, capfd, program, base) == (0, EVERY[program])
    # a deleted one counts as well
    base = git(web, "rev-parse", "HEAD")
    (web / changed).unlink()
    commit(web)
    assert lint(web, monkeypatch, capfd, program, base) == (0, EVERY[program])


@pytest.mark.parametrize("program", TOOL.COMMANDS)
@pytest.mark.parametrize("base", ["", "0" * 40, "no-such-commit"])
def test_without_a_comparison_every_file_is_read(
    web: Path, monkeypatch: pytest.MonkeyPatch, capfd: pytest.CaptureFixture[str], program: str, base: str
) -> None:
    write(web, "web/src/a.ts", "two\n")
    assert lint(web, monkeypatch, capfd, program, base) == (0, EVERY[program])


def test_a_branch_that_changes_no_file_of_a_program_starts_none(
    web: Path, monkeypatch: pytest.MonkeyPatch, capfd: pytest.CaptureFixture[str]
) -> None:
    base = git(web, "rev-parse", "HEAD")
    write(web, "src/a.ts", "two\n")
    for program in TOOL.COMMANDS:
        assert lint(web, monkeypatch, capfd, program, base) == (0, NONE.format(program))
    write(web, "web/README.md", "two\n")
    assert lint(web, monkeypatch, capfd, "eslint", base) == (0, NONE.format("eslint"))
    assert lint(web, monkeypatch, capfd, "prettier", base)[1].endswith(" README.md\n")


def test_the_tool_refuses_any_other_argument(capsys: pytest.CaptureFixture[str]) -> None:
    for argv in ([], ["tsc"], ["eslint", "web"]):
        assert TOOL.main(argv) == 2
    assert "usage" in capsys.readouterr().err
