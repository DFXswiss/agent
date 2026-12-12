# ADR-491: One file per guest contract change; gates name the change

Status: Accepted (2026-12-02)

- [KONZEPT](../KONZEPT.md): [E-19](../KONZEPT.md#e-19), [E-25](../KONZEPT.md#e-25)
- Deviates from DESIGN.md: no
- Summary: Every change of the guest's contracts is one file `src/agent_guest/contract_changes/<NAME>.json`, the guest version is derived from the number of these files, `scripts/guest_version.py` checks a pull request against its base instead of a stored digest, and a gate after 0.32.0 names its change, which the golden record holds;
  two pull requests that change guest contracts merge in either order without a conflict and without a step in between

Amends [ADR-352](352-base-into-task-branches-in-seconds.md) section 4 ("Guest version"); implements the owner's decision
of 2026-12-02 on HOT-43's follow-up: "If `CONTRACTS_DIGEST` is not strictly needed, we remove it, or we build it so
that it produces no conflicts."

## Context

- A guest validates the runner's answers and requests against the contracts bundled into its golden and refuses what
  they do not allow (HOT-23).
  So a change of those contracts gives the guest a new version, and the runner gives new
  fields only to guests that have them (`agent_runner.subagents.guest_features`).
- Since ADR-352 the version and the digest of the guest's contracts stood in two adjacent lines of
  `src/agent_guest/__init__.py` (`__version__`, `CONTRACTS_DIGEST`), and a test failed when the computed digest was not
  the stored one.
  On 2026-12-02 two pull requests that changed guest contracts (#419, #415) both conflicted with
  `develop` in these lines; after both were resolved with `scripts/guest_version.py --bump`, merging the first made the
  second conflict again.
  At that time ten open pull requests carried such a change.
- `CONTRACTS_DIGEST` had no reader at run time: only the script and that test.
  The golden build, the runner, the guest
  and the hub never read it.
- The conflict was not caused by the digest but by the version: each pull request picked "the next version" before it
  was merged.
  Without the digest two pull requests would both write 0.32.0 - identical lines merge cleanly, but
  `develop` then held two different sets of contracts under 0.32.0, and the gate of the one merged second named a
  version whose goldens lack its fields: the failure of HOT-23.
  Nothing checked the gates either: two open pull requests
  gated on 0.25.0 and 0.27.0 while `develop` was at 0.31.0.
- A number fixed before the merge cannot follow the merge order, and GitHub's server-side merges ignore `merge=union`,
  which would have kept an ordered list without conflicts.
- Every content record checked against the tree alone (a digest, per-part hashes) breaks when two pull requests change
  the same contract file at different places: git merges them cleanly, and the merged content is the one no pull request
  recorded.
  Only a comparison with the base holds for every merge.

## Decision

1. **One file per change.**
   A pull request that changes the guest's contracts - every bundled file below
   `contracts/guest/` and `contracts/mcp/` and every part of another bundled file they reference - adds
   `src/agent_guest/contract_changes/<NAME>.json`, `{"summary": "<one sentence>", "parts": [<changed parts>]}`, with
   `python scripts/guest_version.py --record <NAME> --summary "<one sentence>"`.
   NAME is the ticket or ADR of the change
   (`[A-Z0-9][A-Za-z0-9._-]{0,63}`), with a suffix when one ticket has several pull requests (`HOT-52-waiting`), so two
   pull requests never add the same file; two that still did would conflict in it, loudly, and the second takes another
   name (two byte-identical files of the same name would merge and count once).
   A change of the guest the runner must
   tell apart without a contract change is a change file with no parts.
   A change file on `develop` is never changed or
   removed.
2. **The version is derived.**
   `agent_guest.contract_version` reads `contract_changes/base.json` (`0.32.0`, the last
   version of the former rule) and raises its minor by the number of change files: `__version__` is no tracked line any
   more.
   Each change on `develop` adds a file, so every set of contracts on `develop` has its own version and the
   versions rise in the order of the merges.
   The golden build derives the same version from the tree
   (`golden.load_source`); a tree of the former rule keeps its `__version__` line and has no named changes.
3. **The check compares with the base, and with develop as it will be.**
   `scripts/guest_version.py` (and
   `test_this_tree_keeps_hot_23` in the test suite) compares the tree with its merge base with `origin/develop` and
   fails with one line per finding when the guest's contracts changed and no change file was added, when the added
   files do not list exactly the changed parts, when a change file of the base was changed or removed, when the version
   is not above the base's although something changed, or when contracts or versions cannot be compared.
   A branch that
   does not contain `origin/develop` and passes is also checked merged into it (`git merge-tree`, git 2.38 or later),
   against it: a part of `common.json` that develop has made a guest contract since the branch began is none at the
   branch's merge base, and only the merge shows that the branch changes it; a branch that conflicts with develop is a
   finding.
   The branch enters that merge as its working tree is (a commit built with an index of its own, which no ref
   names; git-ignored files stay out, as they stay out of every commit), so a change file `--record` just wrote counts
   before it is committed.
   Develop's own history is checked as well: its newest 30 first-parent commits since the
   change files began that touch the guest's contracts or the change files, each against its own first parent,
   whether it is a squash merge or a merge commit.
   A change that reached develop without its change file - develop moved between
   a pull request's last check and its merge - then fails every check while it is in that window, as the former
   digest failed every later tree, until a new change file names the commit (`"covers": [<commit>]`, `--record <NAME>
   --covers <commit>`) and moves the version.
   Nothing on GitHub runs the platform suite for `develop`, so the checks of
   the pull requests are the ones that see it.
   Without the base it exits 2 and names what is missing, like
   `test_legacy_untouched.py`: no state passes without the comparison.
4. **Gates name the change.**
   The version gates of the former rule, all up to 0.32.0, stay and are closed
   (`guest_features.VERSION_GATES`).
   A gate of a later change is `guest_features.Change("<NAME>")`: a pull request does
   not pick a version for its gate, so the rule cannot collide between parallel pull requests, and the gate stays right
   whichever pull request is merged first.
   `Change` refuses a name without a change file of the runner's tree when the
   module is imported, and `guest_features.gate` refuses every other version as the first step of `knows`, `supports`
   and `current_guest`: a later number belongs to whichever change was merged first, an earlier one (such as 0.25.0
   for a change of December 2026) also to every golden up to 0.32.0 without the change.
   Every comparison of a guest
   version goes through `knows`, also `profiles.session_request.knows_profiles`.
5. **The golden record holds its changes.**
   `runner.golden.guest_changes` (runner migration
   `0058_golden_guest_changes`) holds the names of the changes of the golden's guest, written by the build and by the
   adoption of a shared cache.
   `current_guest` answers a `Change` from it and a version gate from `guest_version` as
   before.
   A golden of before has the empty default: it was built under the former rule, has none of the named changes
   and answers every version gate with its stored version, so goldens and VMs on a production runner keep working.

## Consequences

- Two pull requests that change guest contracts touch no common line for it and merge in either order; the merged
  state passes the check against the old base and has a version above it
  (`tests/platform/guest/test_contract_version.py::test_two_pull_requests_merge_in_either_order`).
- A contract change cannot reach `develop` without the guest version moving, as long as the full test suite runs on
  the pull request with `origin/develop` as the pull request is merged into; the check is as strong as
  `test_legacy_untouched.py`.
  Develop moving between that run and the merge is the window every pre-merge check has;
  what slips through it fails every later pull request's check while it is among develop's newest 30 commits that touch
  the guest's contracts (about a week), and is repaired with one change file that names it.
  After that window it is
  no longer seen - the price of a bounded check; the history watches the files that develop's tip's guest contracts
  reference, so a change of a file only older contracts referenced is not seen either.
- Two pull requests can also cross so that develop's guest contracts cannot be read (one removes a definition the
  other begins to use).
  That commit is a finding of every check, and so is every branch that cannot be read either.
  The pull request that repairs develop is readable against a base that is not: its parts cannot be compared, so the
  check asks only for a change file, which moves the version and names the commit that broke develop
  (`--record <NAME> --summary "<one sentence>" --covers <commit>`); further contract changes of that pull request ride
  on it without their parts being compared.
  After its merge develop's history passes from the broken commit to the
  repair, also for a branch that began before it: the commits the change files of develop's tip name count as
  repaired, as for a change that slipped through.
  While develop cannot be read, the history watches the files the
  repair's own contracts reference, so a break in a file the repair stops referencing is not asked to be named; the
  repair's change file still moves the version.
- Change files that cannot be read (a `base.json` that is not `{"version": "<major>.<minor>.<patch>"}`, a file whose
  name `contract_version` refuses) arrive only through a merge without the check: every pull request that breaks them
  fails it.
  Their repair changes or removes a file of the base, which the check always refuses, so it too is merged
  without the check, with a change file that names the breaking merge; a later change file names the repair commit.
- A revert on `develop` adds a change file listing exactly the parts it restores (none if it restores none) instead of
  deleting one: a change file of the base that was removed fails the check.
- An open pull request of the former rule takes the base's `src/agent_guest/__init__.py` when it merges `develop`
  (the conflict in those two lines is its last), runs `--record <NAME> --summary "<one sentence>"` and turns its gate
  constant into `Change("<NAME>")`; a version gate it kept fails its tests (`VERSION_GATES`).
- Two branches that are not merged may still carry the same number, as they did under the former rule.
  The runner
  never confuses them: its gates ask the golden for the named change, not for the number.
  `install.root.ensure_golden`
  compares the number, so a device that installs one such branch after the other keeps the first golden until the
  number moves; production devices install `develop` and `main`, where every number belongs to one set of contracts.
- Not covered: two pull requests that change the same lines of a contract still conflict there, in the contract itself.
