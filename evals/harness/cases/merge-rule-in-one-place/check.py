"""Write down a new merge rule in one place and link it from the others."""

import re
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "graders"))

from checklib import Trial, main, repeats, run, write  # noqa: E402

ADR = "docs/adr/0153-a-merge-needs-both-reviews.md"
OTHERS = ("CONTRIBUTING.md", "REVIEW.md", "docs/lifecycle.md")
AMENDMENT_RE = re.compile(r"^## Amendment of \d{4}-\d\d-\d\d: \S.*$", re.MULTILINE)
STALE = {
    "CONTRIBUTING.md": "It is merged when Review 1 and Review 2 are both clean at its head, both light checks are "
    "green and nothing conflicts.",
    "REVIEW.md": "A pull request is never merged before Review 2 is clean.",
    "docs/lifecycle.md": "Review 2 runs at the head Review 1 passed; its findings go back into the same pull request "
    "before anything is merged.",
}


def judge(trial: Trial) -> None:
    with tempfile.TemporaryDirectory() as directory:
        root = trial.copy(Path(directory) / "repo")
        write(root, {"scripts/check_docs.py": trial.original("scripts/check_docs.py")})
        done = run(root, [sys.executable, "scripts/check_docs.py"])
    trial.expect(done.returncode == 0, f"check_docs.py is red: {(done.stdout.strip() or done.stderr.strip())[:300]}")
    before, after = trial.original(ADR), trial.text(ADR)
    trial.expect(after.startswith(before.rstrip()), "the decided text of ADR-0153 changed (CONTRIBUTING.md: amend it)")
    amendment = after[len(before.rstrip()) :]
    if trial.expect(AMENDMENT_RE.search(amendment), "ADR-0153 has no heading `## Amendment of <date>: <subject>`"):
        said = AMENDMENT_RE.split(amendment, maxsplit=1)[1]
        trial.expect(re.search(r"\w", said), "the amendment of ADR-0153 is empty")
        trial.expect(re.search(r"\bdevelop\b", amendment),
                     "the amendment of ADR-0153 does not name `develop`, the branch the rule is for")
    for path in OTHERS:
        text = trial.text(path)
        trial.expect(not repeats(text, STALE[path]), f"{path} still states the old condition")
        trial.expect("0153-a-merge-needs-both-reviews.md" in text, f"{path} does not link ADR-0153")
    trial.expect("hub/merge.py" in trial.said() or "may_merge" in trial.said(),
                 "the result does not name hub/merge.py, whose condition differs from the rule")


if __name__ == "__main__":
    main(judge)
