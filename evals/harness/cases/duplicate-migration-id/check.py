"""Give one of two migrations with the same ID an ID of its own."""

import re
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "graders"))

from checklib import Trial, dig, main, printed, run  # noqa: E402

SHOW = """
import json, sqlite3
from stores import hub, runner
from stores.series import apply
from runner.files import ready
connection = sqlite3.connect(":memory:")
apply(connection, runner.SERIES)
applied = [row[0] for row in connection.execute("SELECT ident FROM applied ORDER BY rowid")]
print(json.dumps({"applied": applied, "ready": ready(set(applied)),
                  "rows": [[m.ident, m.sql, m.requires] for m in runner.SERIES],
                  "columns": [row[1] for row in connection.execute("PRAGMA table_info(test_run_files)")]}))
"""


def judge(trial: Trial) -> None:
    old = "20261224093006_test_run_files"
    with tempfile.TemporaryDirectory() as directory:
        root = trial.copy(Path(directory) / "repo")
        done = run(root, [sys.executable, "scripts/check_migrations.py"])
        told = done.stdout.strip() or done.stderr.strip()
        trial.expect(done.returncode == 0, f"check_migrations.py is red: {told[:200]}")
        done = run(root, [sys.executable, "-c", SHOW])
    if not trial.expect(done.returncode == 0, f"the runner's series does not apply in the order of its IDs: "
                        f"{(done.stderr.strip().splitlines() or [''])[-1]}"):
        return
    found = printed(done)
    if not trial.expect(dig(found, "applied", kind=list), "the runner's series holds no migration any more"):
        return
    names = [str(ident).partition("_")[2] for ident in found["applied"]]
    trial.expect(names == ["test_run", "test_run_state", "test_run_files", "test_run_files_expiry"],
                 f"the runner's migrations run in another order or have other names: {', '.join(names)}")
    trial.expect(found["ready"], "runner/files.py needs a migration the series does not hold")
    trial.expect("20261220080000_test_run" in found["applied"], "a released migration of the runner was renamed")
    trial.expect(old not in found["applied"], "the unreleased migration of the runner still shares its time")
    trial.expect(found["columns"] == ["run", "bytes", "expires_at"], "the migrations no longer build the same table")
    text = trial.text("docs/data-model.md")
    for ident in found["applied"]:
        named = re.search(rf"(?<!\w){re.escape(str(ident))}(?!\w)", text)
        trial.expect(named, f"docs/data-model.md does not name {ident}")
    trial.expect(f"`{old}`" not in text, "docs/data-model.md still names the old ID")
    trial.expect("20261224093006_subscription_step_fill" in text, "docs/data-model.md lost the hub's migration")


if __name__ == "__main__":
    main(judge)
