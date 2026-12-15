"""The hub's copies of the rules the watching device applied to the facts of auto-merge (ADR-1316 P5).

The hub image installs `agent_hub` and `agent_core` only (`tests/platform/test_import_boundaries.py`), so the rules the
device ran in `agent_runner.github.automerge` and the modules it called are copied here, each module with a parity test
against its original (`tests/platform/hub/automerge/rules/`), as ADR-1137 section 5 does for `pulls.a38_reviews`:

- `checks`: the states of the check runs, statuses and workflow runs of a head and GitHub's merge commit.
- `paths`: the `gitignore`-like globs of the protected paths and the classes of `.github/auto-merge.json`.
- `reviews`: changes requested and the approvals of a head from GitHub's pull request reviews.
- `methods`: the merge methods GitHub allows on a base.
"""
