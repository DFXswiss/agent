"""Write down a new merge rule in one place and link it from the others."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "graders"))

from checklib import Trial, main  # noqa: E402

import re
import sys
import tempfile

from checklib import run

ADR = "docs/adr/0153-a-merge-needs-both-reviews.md"
OTHERS = ("CONTRIBUTING.md", "REVIEW.md", "docs/lifecycle.md")
STALE = {
    "CONTRIBUTING.md": "It is merged when Review 1 and Review 2 are both clean at its head",
    "REVIEW.md": "A pull request is never merged before Review 2 is clean.",
    "docs/lifecycle.md": "its findings go back into the same pull request before anything is merged",
}


def judge(trial: Trial) -> None:
    with tempfile.TemporaryDirectory() as directory:
        root = trial.copy(Path(directory) / "repo")
        (root / "scripts/check_docs.py").write_text(trial.original("scripts/check_docs.py"), encoding="utf-8")
        done = run(root, [sys.executable, "scripts/check_docs.py"])
    trial.expect(done.returncode == 0, f"check_docs.py is red: {done.stdout.strip()[:300]}")
    before, after = trial.original(ADR), trial.text(ADR)
    trial.expect(after.startswith(before.rstrip()), "the decided text of ADR-0153 changed (CONTRIBUTING.md: amend it)")
    amendment = after[len(before.rstrip()) :]
    trial.expect(re.search(r"^## Amendment of 2026-12-24: \S", amendment, re.MULTILINE),
                 "ADR-0153 has no heading `## Amendment of 2026-12-24: <subject>`")
    for word in ("develop", "Review 1", "Review 2", "light checks", "follow-up", "staging", "main"):
        trial.expect(word in amendment, f"the amendment of ADR-0153 does not name: {word}")
    for path in OTHERS:
        text = trial.text(path)
        trial.expect(STALE[path] not in text, f"{path} still states the old condition")
        trial.expect("0153-a-merge-needs-both-reviews.md" in text, f"{path} does not link ADR-0153")
        words = ("develop", "Review 1", "light checks")
        repeated = [line for line in text.splitlines() if all(word in line for word in words)]
        trial.expect(not repeated, f"{path} repeats the condition for develop instead of linking it")
    trial.expect("hub/merge.py" in trial.said() or "may_merge" in trial.said(),
                 "the result does not name hub/merge.py, whose condition differs from the rule")


if __name__ == "__main__":
    main(judge)
