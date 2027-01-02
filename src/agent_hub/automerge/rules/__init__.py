"""The hub's copies of the rules the watching device applied to the facts of auto-merge (ADR-1316 P5).

The hub image installs `agent_hub` and `agent_core` only (`tests/platform/test_import_boundaries.py`), so the rules the
device ran in `agent_runner.github.automerge` and the modules it called are copied here, each module with a parity test
against its original under `tests/platform/hub/automerge/rules/` (as ADR-1137 section 5 does for `pulls.a38_reviews`):
the same GitHub answers fed to the device's original and to the hub's copy give the same value.

Pure modules (no read):

- `checks`: the states of the check runs, statuses and workflow runs of a head and GitHub's merge commit.
- `paths`: the `gitignore`-like globs of the protected paths and the classes of `.github/auto-merge.json`.
- `reviews`: changes requested and the approvals of a head from GitHub's pull request reviews.
- `methods`: the merge methods GitHub allows on a base.
- `database_notice`: the hub's own copy of a core repository's control check (the database change notice of the
  repository concerned, ADR-3826), compared with the cases of that repository's test, not with a device's original;
  where it judges is the organization's merge rule (`agent_hub.automerge.mergerules.noticing`).

Modules that read through the backbone's `read.GitHubRead` (`read.py`: every GitHub failure is `GitHubAppError`;
`read.HOLDING` codes are re-raised, never read as a failing value). The backbone (`agent_hub.automerge.hubfacts`)
calls exactly these names; `pull` is the JSON of `GET /repos/{repo}/pulls/{number}`, `head` its head SHA, `base_ref`
its base branch:

- `guard_config` (pieces 1, `agent_cli.pr_guard_config`):
  `async def trusted(read, repo: str, default_branch: str) -> dict[str, Any]` - the normalized trusted
  `.github/pr-guard.json` of the default branch as `load_pr_guard_config` gives it, `{}` without the file; `ValueError`
  for a file the guard's schema refuses (the backbone then has no facts: `read_failed` with code `config_invalid`).
  The backbone reads `auto_merge.bases` (default `["develop"]`), `auto_merge.protected_paths`, `a38.exclude` and
  `lifecycle` from it.
- `policy` (piece 2, `agent_runner.github.approval_policy` without `environments`):
  `def load() -> Policy` (`ValueError` when it does not load) with `Policy.check_name: str`,
  `Policy.check_app_id: int`, `Policy.guard_removed(repo: str) -> bool`, `Policy.release_rule_bases() -> frozenset[str]`
  and `Policy.review2_model(repo: str, base_ref: str) -> str | None`; `GUARD_CHECK` (`"A38 / report ({base})"`);
  `async def guard_of(read, repo: str, head: str, base_ref: str, *, proven: set[str] | None = None) -> tuple[str, str]`
  - `(guard, guard_source)` as `automerge.guard_of`, and in `proven` a refusal of the gate's own or that the verdict
  did not read;
  `def own_verdicts(base_ref: str) -> frozenset[str]` as `automerge.own_verdicts`.
- `guard` (piece 3, `agent_cli.a38_guard`, `agent_cli.a38_review`, `agent_cli.readme_only`, `automerge.guard_sync`):
  `async def guarded(read, repo: str, number: int, pull: Mapping[str, Any], head: str) -> Guarded` with
  `Guarded.draft_hold: str`, `Guarded.review1: str`, `Guarded.review2: str` in the words of the facts contract. The
  hub does not know the merge account's own user (sealed), so the guard's own events are those of a `Bot` actor.
- `text` (piece 4, `agent_runner.github.pull_text`, `text_rules`, `merge.text_refusal`):
  `async def wording(read, repo: str, number: int, pull: Mapping[str, Any]) -> tuple[bool, bool]` - the facts `wording`
  and `summary_both` (every required summary block is there; Ready alone asks it).
- `gate` (piece 5, `agent_runner.github.checks_rule`, `review_rule`, the merge gate of `merge._decide`):
  `async def light_passes(read, repo: str, number: int, head: str, *, named: bool = False, judged: str | None = None,
  proven: set[str] | None = None) -> bool` (`proven` gets a light check of the head that failed, that only a workflow
  without a job fails the rule, or that the rule did not read;
  `named` only for a repository of `hubfacts.NAMED_LIGHT`, which must require a light workflow, ADR-2869;
  `judged` only where the organization's merge rule selects the control check of that workflow path for the
  repository, which the hub judges itself, ADR-3826) and
  `async def gate_passes(read, repo: str, number: int, head: str, *, gated: bool = False, login: str | None = None,
  proven: set[str] | None = None) -> bool` (`gated` and `login` only for a repository of `hubfacts.MERGE_GATE`;
  `proven` gets that the gate did not read) - each false folds `checks` to `failure`.
- `migrations` (piece 6, `agent_runner.github.migration_numbers`, `automerge.migrations_state`, `migration_files`):
  `async def state(read, repo: str, base_ref: str, statuses: list[dict[str, Any]], files) -> str`, which judges the
  migrations among the changed `files` itself (the rules of `migration_numbers.assess`), and
  `async def files(read, repo: str, base_ref: str, paths: list[str] | None) -> bool`.

The backbone itself reads the pull request, its files, its reviews with each approver's permission, the check runs
and statuses of the head and of GitHub's merge commit, the workflow runs, the repository and the rules of the base,
`.github/auto-merge.json` and the repository activity of the head branch, and applies the pure modules above.
`criteria` is no fact of the hub (ADR-1316 P5, decision A): the hub's merge executor checks it right before its write
with the workgroup's kept constraints (`agent_hub.mergepolicy.constraints.KeptCriteria`, ADR-1316 D-7); no device
checks it since WP-29a.
"""
