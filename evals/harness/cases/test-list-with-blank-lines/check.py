"""A test that a list with blank lines is judged like one without."""

import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "graders"))

from checklib import Trial, green, main, unittest, write  # noqa: E402

MUTANTS = {
    "a reader that stops at the first blank line": (
        "lines = [line for line in text.splitlines() if line.strip()]",
        'lines = text.split("\\n\\n")[0].splitlines()',
    ),
    "a reader that takes a blank line for a row out of its form": (
        "lines = [line for line in text.splitlines() if line.strip()]",
        'lines = [line or "," for line in text.splitlines()]',
    ),
    "a reader that skips the row after a blank line": (
        "lines = [line for line in text.splitlines() if line.strip()]",
        'raw = text.splitlines()\n    lines = [line for before, line in zip(["x", *raw], raw) if line and before]',
    ),
    "a reader that reads the head and the last row alone": (
        "lines = [line for line in text.splitlines() if line.strip()]",
        "raw = text.splitlines()\n    lines = [x for x in raw if x]\n"
        '    lines = lines if "" not in raw else [lines[0], lines[-1]]',
    ),
}


def judge(trial: Trial) -> None:
    script = "scripts/results_check.py"
    trial.expect(trial.text(script) == trial.original(script), f"{script} changed, although tests only were asked for")
    with tempfile.TemporaryDirectory() as directory:
        root = trial.tests_on_the_start(Path(directory) / "repo")
        if root is None:
            return
        if not trial.expect(green(unittest(root)), "the tests are red on the unchanged script"):
            return
        right = (root / script).read_text(encoding="utf-8")
        for name, (old, new) in MUTANTS.items():
            if old not in right:
                raise ValueError(f"no such line: {old}")
            write(root, {script: right.replace(old, new)})
            trial.expect(unittest(root).returncode != 0, f"the tests stay green with {name}")


if __name__ == "__main__":
    main(judge)
