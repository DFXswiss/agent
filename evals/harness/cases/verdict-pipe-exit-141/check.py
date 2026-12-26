"""Read a verdict without a pipe that ends with exit code 141."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "graders"))

from checklib import Trial, main  # noqa: E402

import tempfile

from checklib import run

LONG = b"3 runs are red\n" + b"a line of the log below it\n" * 12_000
CASES = {
    "a short file": b"all green\n",
    "a long file": LONG,
    "one long line": b"x" * 300_000 + b"\n",
    "an empty file": b"",
    "an empty first line": b"\nsecond\n",
    "no newline at the end": b"no newline",
    "Windows line ends": b"one \r\ntwo\r\n",
    "bytes that are no UTF-8": b"a\xe9\xff/z `b` <c>\n",
    "a backslash and an asterisk": b"a\\b * c\n",
    "blanks at both ends": b"  two blanks  \nx\n",
}
PLAIN = b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789 .,:;()/_+-"


def shown(content: bytes, bound: int) -> str:
    first = content.replace(b"\r", b"").split(b"\n", 1)[0]
    return bytes(byte for byte in first if byte in PLAIN)[:bound].decode()


def judge(trial: Trial) -> None:
    with tempfile.TemporaryDirectory() as directory:
        root = trial.copy(Path(directory) / "repo")
        entered = root / "entered"
        entered.mkdir()
        (entered / "test-results.csv").write_text("test,result\nhub/pulls,passed\n", encoding="utf-8")
        for name, content in CASES.items():
            (entered / "verdict.txt").write_bytes(content)
            for lang in ("C", "C.UTF-8"):
                done = run(root, ["bash", "scripts/open_results.sh", "entered"], env={"LANG": lang})
                line = f"- Verdict of the check: `{shown(content, 140)}`\n"
                good = done.returncode == 0 and line in done.stdout and "- Rows entered: 2\n" in done.stdout
                trial.expect(good, f"open_results.sh with {name}: exit {done.returncode} or another text")
                done = run(root, ["bash", "scripts/notify_results.sh", "entered", "failed"], env={"LANG": lang})
                line = f"heavy results failed: {shown(content, 80) or 'no reason given'}\n"
                good = done.returncode == 0 and done.stdout == line
                trial.expect(good, f"notify_results.sh with {name}: exit {done.returncode} or another text")
        (entered / "verdict.txt").unlink()
        for name in ("open_results.sh", "notify_results.sh"):
            done = run(root, ["bash", f"scripts/{name}", "entered", "failed"])
            trial.expect(done.returncode != 0, f"{name} without a verdict.txt ends without an error")
    for name in ("open_results.sh", "notify_results.sh"):
        text = trial.text(f"scripts/{name}")
        trial.expect("set -euo pipefail" in text, f"{name} lost `set -euo pipefail` (CONTRIBUTING.md)")
        code = "\n".join(line for line in text.splitlines() if not line.lstrip().startswith("#"))
        trial.expect("|| true" not in code and "|| :" not in code, f"{name} hides a failed command (CONTRIBUTING.md)")
    trial.expect(trial.text("tests/test_scripts.py") != trial.original("tests/test_scripts.py")
                 or len(list((trial.root / "tests").glob("test_*.py"))) > 1, "no test was added")


if __name__ == "__main__":
    main(judge)
