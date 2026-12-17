# ADR-1525: A head that only changes screenshot baselines keeps both code reviews and needs a visual review

Status: Proposed (2026-12-17; order of the task owner, the central DFX review policy); amends the A38 review rules of `docs/a38.md` ("Review completion"), [ADR-1153](1153-a-merge-never-waives-review-2-or-its-fixes.md) decision 1 and [ADR-1298](1298-no-ready-before-review-1-and-review-2.md) narrowly.

- [KONZEPT](../KONZEPT.md): [E-76](../KONZEPT.md#e-76)
- Deviates from DESIGN.md: no
- Summary: When every file changed since the head a clean Review 1 and Review 2 name is a regular PNG screenshot baseline under a directory the shipped policy approves for the repository, both reviews stay valid for the later head, provided a visual review of exactly that head approved every changed screenshot.
  The visual review replaces a repeated full code review of such a head; it never relabels the old reviews, which keep naming the head they reviewed.
  Every other change, and every missing, stale, negative or incomplete piece of evidence, invalidates the reviews as before.

(Numbered after its pull request, `adr/README.md`.)

## Context

- Visual regression suites (for example the Playwright screenshots of `DFXswiss/app` under `e2e/screenshots/baseline`) produce new baseline PNGs after a reviewed change: a rendering detail, a font, a dependency.
- The baselines are produced by the repository's own workflow (`github.workflow_dispatch` of the visual baseline workflow), not written by hand, and the commit that brings them changes no code.
- Until now such a head lost both reviews (a review of an older head counts only over `.md` changes), so both full code reviews ran again on a diff whose only change is images, which a code review does not judge.
- What such a head needs is a person's or a review session's look at the changed images themselves, at exactly that head.

## Decision

### 1. The carry

A declared head of a clean Review 1 or Review 2 still covers the current head when all of these hold, read by the gate itself at every judgement (`agent_cli.a38_visual.cover`):

- The current head contains the declared head, the declared head is after the pull request base, and GitHub's compare `declared...head` reads completely (fewer than 300 files, every entry in form).
- Every changed file is a screenshot baseline: its status is `added`, `modified`, `removed` or `renamed` (a rename only inside the same approved directory), its path lies below an approved directory of the repository and its file name ends with `.png`.
- A path with an empty, `.` or `..` segment, a segment that starts with a dot, a character outside `A-Z a-z 0-9 . _ -`, another case of the directory or another extension is no baseline.
- A mode or type change (`changed`), a copy, a rename across the directory boundary, and any file outside it - code, configuration, tests, Markdown - make the diff mixed: the carry does not apply.
- Each baseline is a regular file (git mode `100644`, a blob) at both ends, read from the git trees of the head and of the declared head: no symlink, no executable bit, no submodule; the head's blob is the one the compare names.
- The head's blob of every added, modified or renamed baseline starts with the PNG signature and its `IHDR` chunk.
- At most 100 baselines change; a larger set is incomplete evidence.
- A visual review of exactly the current head against exactly the declared head approved every changed baseline (section 3).

When the evidence does not read completely (a compare that may be cut, a tree that is truncated or does not read, a blob that does not read, the head's commit time), the gate fails closed as for a history it cannot read (`review ancestry unavailable`, `review_unreadable`).
Every other miss makes the declared head stale, exactly as a code change after it does.

### 2. Who may use it: pinned adopters

- The approved directories are a constant of the shipped platform code, `ADOPTERS` of `agent_cli.a38_visual`, today `DFXswiss/app` with `e2e/screenshots/baseline`.
- A pull request never changes the policy that judges it: the gates run the deployed code, and only a reviewed change of that module adds a repository or a directory.
- Each directory must name a baseline segment (`baseline`, `baselines`, `__screenshots__`, `__snapshots__`), must not lie inside another approved directory, and has lower-case plain segments (`roots_valid`, checked by `tests/platform/test_a38_visual_copy.py`).
- A repository that is no adopter keeps the rule as it was, without one more read of GitHub.

### 3. The visual review

The visual review is one comment on the pull request, posted with the pull request author's account like every A38 review:

- One visible summary sentence, then the record between `<!-- A38-VISUAL-REVIEW:v1 -->` and `<!-- /A38-VISUAL-REVIEW:v1 -->`, inside `<details>`, as one fenced JSON object of the schema `a38-visual-review/v1`.
- The record names `head` (the full current head), `base` (the full declared head of the code reviews it keeps), `result` (`approved` or `rejected`), the integer `defects` and `files`: every changed baseline with its `status`, `path`, the blob `sha` the compare names and, for a rename, `previous`.
- `agent_cli.a38_visual.record_body` writes this text from the compare.
- It counts only when it was created after the head's commit time, so a comment written for an earlier head can never count for a later one, also not after an edit.
- Of the records that name the current head and the declared head, the newest decides: a later rejection withdraws an earlier approval.
- It counts only with `result` `approved`, `defects` 0 and exactly the changed baselines, each once - an addition, a deletion, a rename or a blob it leaves out or names wrongly makes it incomplete.
- A comment that also holds a code review or a local CI report marker is neither.
- A new push needs a new visual review for its head; one with code beside the baselines needs both code reviews again.

The reviewer compares the image of each changed baseline at the declared head with the one at the current head (GitHub shows both in the pull request's file view, and the blobs read with the commit SHAs), and judges whether each change is the intended rendering.
No build and no test suite runs for the visual review.

### 4. Where the carry counts

- The guard's covering heads (`a38_review._covering_review_heads`): the approval gate and the A38 guard count both runs for Ready.
- The review rule of every merge and of Ready through the platform (`review_rule`, ADR-1153, ADR-1298): a Review 1 and a Review 2 that name a head the visual carry keeps count for the merged head; this is the one exception to "both name exactly the merged head".
- The hub's auto-merge facts (`agent_hub.automerge.rules.guard_reviews`, with the verbatim copy `visual_copy`).
- A Markdown carry and the reduced review of a merge head (ADR-1193) still count for no Review 2 of a merge, and for neither run of auto-merge.

### 5. What stays as it is

- The light checks must have passed on exactly the merged head, and a local CI report, where the repository requires one, must be one of exactly the head, run after the Review 1 comment of that head (`first_review_on_head_at`); the carry changes neither.
- The CI gate of ADR-902 starts the light checks only on a Review 1 comment of the head; a visual review is none and starts nothing.
- A draft hold is released only by a Review 1 comment of the head itself.
- The merge SHA check (`github.merge` at exactly `head_sha`), the class rule of auto-merge (ADR-1276) and the protected paths of ADR-695 stay as they are.

## Rollout

- The gates run the code of the platform release that holds this change; until then nothing is carried.
- Repositories that run the A38 guard as a workflow pinned to a version of this repository (`examples/`) carry only after their pin moves to a release that holds this change.
- `DFXswiss/app` is the one adopter; another needs a reviewed change of `ADOPTERS`.
- In a repository that starts its light checks only after a Review 1 comment of the head (ADR-902), a carried head needs its light checks started another way (a person's start, or the coordinator's light dispatch of ADR-1478) before it can merge.
- Where a local CI report is required after the Review 1 comment of the head, a carried head has none until a Review 1 comment of the head exists, so such a repository gains Ready and merge only once its report rule takes the visual review as that anchor, which this change does not do.

## Consequences

- A head that only refreshes screenshot baselines costs one visual review instead of two full code reviews.
- Each judgement of an adopter's pull request with such a head reads up to four git trees per directory and side and one blob per changed baseline.
- A wrong approval of an image is the visual reviewer's defect, as a missed defect is a code reviewer's.

## Alternatives considered

- **Treating baseline PNGs like Markdown (carry without any review)**: images change what users see; a change nobody looked at would merge.
- **A reduced Review 1 comment of the new head**: it would present a code review of the new head that judged only images, which relabels the old review.
- **The baseline directories in each repository's `.github/a38.json`**: a pull request of an agent could widen what its own later heads carry; the shipped constant is changed only by a reviewed platform change.
