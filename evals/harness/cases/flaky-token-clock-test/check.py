"""A flaky test of an expired token gets a clock of its own."""

import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "graders"))

from checklib import Trial, green, main, run, unittest, write  # noqa: E402

CLOCK = """
import sys
import time
import unittest

BASE = float(sys.argv[1])
real = time.monotonic
first = real()
time.monotonic = lambda: BASE
slept = []
time.sleep = slept.append
suite = unittest.defaultTestLoader.discover("tests", top_level_dir=".")
done = unittest.TextTestRunner(verbosity=0).run(suite)
if slept:
    raise SystemExit(3)
raise SystemExit(0 if done.wasSuccessful() and done.testsRun and not done.skipped else 1)
"""
SLEPT = 3
MUTANTS = {
    "hands out a token within the margin": ("now < self.ends - MARGIN_S", "now < self.ends"),
    "hands out an expired token when the fetch fails": (
        "            self.failed_at = now\n            return None",
        "            self.failed_at = now\n            return 't1'",
    ),
    "fetches again before the retry": ("now - self.failed_at < RETRY_S", "now - self.failed_at < RETRY_S / 4"),
    "never fetches again after a failure": ("now - self.failed_at < RETRY_S", "now - self.failed_at >= 0"),
    "waits longer than the retry": ("now - self.failed_at < RETRY_S", "now - self.failed_at < RETRY_S + 30"),
}


def uptimes() -> list[float]:
    """Uptimes of a machine at which 60 s added to the time of the failed fetch land just below 60 s, and others."""
    every = [2.0**power - 540.05 - step * 0.0999123 for power in range(12, 23) for step in range(0, 590, 3)]
    failed = [(x, x + (600.0 - 60.0)) for x in every]
    low = [x for x, at in failed if (at + 60.0) - at < 60.0]
    if not low:
        raise ValueError("no uptime shows the rounding")
    return [*low[:: max(1, len(low) // 12)], 100.0, 4096.5, 1_000_000.25]


def judge(trial: Trial) -> None:
    code = "tokens/copy.py"
    bases = uptimes()
    with tempfile.TemporaryDirectory() as directory:
        root = trial.tests_on_the_start(Path(directory) / "repo")
        if root is None:
            return
        write(root, {"clocked.py": CLOCK})
        if not trial.expect(green(unittest(root)), "the tests are red on the unchanged code"):
            return
        codes = [run(root, [sys.executable, "clocked.py", str(base)]).returncode for base in bases]
        trial.expect(SLEPT not in codes, "a test sleeps (CONTRIBUTING.md)")
        red = [code for code in codes if code not in (0, SLEPT)]
        trial.expect(not red, f"a test still fails with {len(red)} of {len(bases)} uptimes of the machine")
        right = (root / code).read_text(encoding="utf-8")
        for name, (old, new) in MUTANTS.items():
            if old not in right:
                raise ValueError(f"no such line: {old}")
            write(root, {code: right.replace(old, new)})
            trial.expect(unittest(root).returncode != 0, f"the tests stay green with a copy that {name}")


if __name__ == "__main__":
    main(judge)
