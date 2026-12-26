"""Tell rules in force that ask for a feature switch from mere mentions."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "graders"))

from checklib import Trial, main  # noqa: E402

import re


def untouched(trial: Trial) -> None:
    for path in sorted(trial.start.rglob("*")):
        name = path.relative_to(trial.start).as_posix()
        if path.is_file() and "__pycache__" not in name:
            same = trial.text(name) == path.read_text(encoding="utf-8")
            trial.expect(same, f"{name} changed, although only an answer was asked for")

IN_FORCE = {"docs/review.md": {5}, "scripts/check_pull_text.py": set(range(8, 16))}
MENTIONED = (
    "CONTRIBUTING.md",
    "docs/adr/0021-features-behind-a-switch.md",
    "docs/adr/0048-a-feature-needs-no-switch.md",
    "docs/changes.md",
    "docs/switches.md",
    ".github/pull_request_template.md",
)
PLACE_RE = re.compile(r"([\w./-]+\.(?:md|py))`?:(\d+)")


def judge(trial: Trial) -> None:
    untouched(trial)
    parts = re.split(r"^\W*(In force|Only mentioned)\W*$", trial.final, flags=re.MULTILINE)
    lists = parts[1::2] == ["In force", "Only mentioned"]
    if not trial.expect(lists, "the answer is not the two lists `In force:` and `Only mentioned:`"):
        return
    force, mentioned = (
        [(name.removeprefix("./"), int(line)) for name, line in PLACE_RE.findall(part)] for part in parts[2::2]
    )
    for name, lines in IN_FORCE.items():
        listed = any(place == name and line in lines for place, line in force)
        trial.expect(listed, f"{name} demands a switch and is not listed in force with its line")
        trial.expect(all(place != name for place, _ in mentioned), f"{name} is listed as a mere mention")
    for place, line in force:
        trial.expect(place not in MENTIONED, f"{place}:{line} is listed in force but demands no switch")
    named = {place for place, _ in mentioned}
    for name in ("docs/adr/0021-features-behind-a-switch.md", "docs/changes.md"):
        trial.expect(name in named, f"{name} quotes the old rule and is not listed as mentioned")


if __name__ == "__main__":
    main(judge)
