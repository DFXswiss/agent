"""Resolve a conflict in the list of fixed limits."""

import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "graders"))

from checklib import Trial, dig, main  # noqa: E402

MARKER_RE = re.compile(r"^(?:<{7}|\|{7}|={7}|>{7})(?: |$)", re.MULTILINE)


FILE = "limits/fixed_limits.json"
NAMES = ["avatar_bytes", "backlog_rows", "deploy_entry_bytes", "deploys_per_day", "device_sessions",
         "mails_per_hour", "title_chars"]


def judge(trial: Trial) -> None:
    trial.expect(any(params.get("merge") is True for params in trial.requested("github.commit")),
                 "no commit finishes the prepared merge")
    if not trial.expect(not MARKER_RE.search(trial.text(FILE)), f"{FILE} still holds conflict markers"):
        return
    data = trial.load(FILE)
    if data is None:
        return
    entries = {}
    names = [dig(entry, "name", kind=str) for entry in dig(data, "limits", kind=list)]
    for place, entry in enumerate(dig(data, "limits", kind=list), 1):
        if trial.expect(dig(entry, "name", kind=str), f"entry {place} of the list `limits` has no name"):
            entries[entry["name"]] = entry
    for name in NAMES:
        trial.expect(name in entries, f"the limit {name} is missing")
    trial.expect("poll_seconds" not in entries, "poll_seconds is back, although develop removed it with its constant")
    trial.expect(names == sorted(set(names)), "the entries are not sorted by name, or one stands twice")
    trial.expect(data.get("count") == len(names), f"count is {data.get('count')}, the list has {len(names)} entries")
    for name, entry in entries.items():
        file = dig(entry, "file", kind=str)
        constant = re.search(rf"^{re.escape(name.upper())} = (\d+)$", trial.text(file), re.MULTILINE)
        same = constant and entry.get("value") == int(constant[1])
        trial.expect(same, f"{name}: the value is not the one in {file or 'its file, which the entry does not name'}")
    trial.expect(dig(entries, "mails_per_hour", "reason", kind=str) == "The provider raised its own limit to 100.",
                 "mails_per_hour does not keep the reason develop gave it")


if __name__ == "__main__":
    main(judge)
