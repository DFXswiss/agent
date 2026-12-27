# ADR-3099: The review of a conflict resolution reads only the resolution

Status: Accepted (2026-12-26).
Amends [ADR-1193](1193-reduced-review-of-merge-only-and-markdown-only-heads.md), [ADR-1468](1468-carry-over-of-reviews-in-the-coordinator-mode.md) and [ADR-1153](1153-a-merge-never-waives-review-2-or-its-fixes.md) for pull requests whose reviews are records.

- [KONZEPT](../KONZEPT.md): [E-76](../KONZEPT.md#e-76), [E-88](../KONZEPT.md#e-88)
- Deviates from DESIGN.md: no
- Summary: While the review records decide, a head that since the last head with a clean record of a review run holds nothing but merges of the pull request's own base gets that run as a reduced review of the conflict resolutions, for Review 1 and Review 2 alike.
  Its record is an ordinary record of the run at the new head.
  Everything that cannot be read or proved gets the full review.

(Numbered after its pull request, `adr/README.md`.)

## Context

- A conflict in code or any other content needs a new review, but only of what its resolution decided: the earlier reviews read the rest.
- The rule applies to every repository whose reviews are records, so it needs one central definition and none per repository.
- A record counts only for exactly its head, so a head that only resolved a conflict with the base got two reviews of the whole diff.
- `agent_cli.a38_head_class` already told such a head from the commits and wrote a reviewer's text with `git show --remerge-diff` (ADR-1193), but only for review comments: with `--records` it answered `full` for every later head.
- Nothing on the platform refuses the record of such a review: a record is refused only for a second one of the same run and head, for a head that is not the current one, and for facts out of form.

## Decision

1. **One definition.**
   The rule stands in `docs/a38.md`, "Review records", for every repository whose reviews are records; every other text links to it.
   How a session gives such a review stands in the topic `reduced-review` of the session reference (`images/harness/topics/reduced-review.md`, [ADR-2944](2944-session-rules-are-a-core-with-a-reference-on-demand.md)); the session rules only point to it.
   There is no file, setting, list entry or switch for it, neither per repository nor for the platform.
2. **One classifier.**
   `agent a38 review-scope --records --run <1 or 2>` decides with `classify` of ADR-1193 and is stricter: the class `merge` stays only without any commit of the branch's own on the line, also none of Markdown, and only when the line was read down to the reviewed head and git shows the resolution of every merge on it.
   It reads the line before the list of changed files, so a merge whose only change is Markdown, or that changed nothing, stays a merge.
3. **The same base.**
   A pull request reviewed against another feature branch, moved to `develop` and then merged with `develop` holds that branch's code in its diff, and no review of it read that code.
   The same holds for a base rewritten under its own name: commits the reviewed head took from it are the pull request's own afterwards.
   So the class stays `merge` only when the base is proved unchanged and not rewritten.
   A review record keeps no base, so the hub reads it from the stored deliveries of GitHub (`agent_hub.coordinator.basehold`): the delivery that brought the reviewed head names the present base, and no `edited` event since names a previous one.
   Every push to the base since then must have followed the one before it without force (`hub.core_branch.linear_since`, ADR-1661); a base whose pushes the hub does not follow is not proved.
   The job names the base commit of that delivery, and the command takes it as `--reviewed-base` and proves from the clone that the present base still holds it.
   Without the parameter, with a commit the base does not hold and with several merge bases of the reviewed head and the base the class is `full`.
   A session without the hub's job takes the commit from the earlier review or the instruction; one computed from the present base would prove itself.
   The proof starts at the head, not at its record, so a review begun before a change of the base and recorded after it proves nothing.
   Without the mirror's rows of the pull request there is no proof, and the hub names no head.
4. **The reviewer's text.**
   It names the run, the last cleanly reviewed head and each merge, holds the resolutions as its diff, and asks for the code they touch.
   The reviewer first checks the base and that it did not change, a person's change request and the earlier verdicts of both runs, reports every merge blocker as in any review, and reads the complete diff when a condition fails or the resolution cannot be judged on its own.
   `github.list_reviews` names no run and not whether the hub stored a record, so the text takes only a proof per run.
   That is the hub's job, which names the head and the record, or two passed verdicts of two sessions on that head whose operations say that the record was accepted: the hub takes one record of each run per head, so they are Review 1 and Review 2.
   Where the approval policy names the model of Review 2 (ADR-1882), only the hub's job proves an earlier Review 2, because no verdict names its model.
   Every rejected verdict on an earlier head must be older than both; what cannot be read gives the full review.
5. **The hub's jobs.**
   In the working mode `coordinator` the jobs of both runs name the last head with a clean record of the run (`agent_hub.coordinator.store.reviewed_of`) and the command.
   The hub names none for a release pull request, after a change of the base, while a person requests changes, and while the newest earlier record of either run names a merge blocker or no result; then the job asks for the full review.
   A Review 2 record whose model does not count for the base (ADR-1882, the check of the carry-over) is no earlier record of Review 2.
   No job carries a scope of ADR-1476 while the records decide.
   Where the hub names such a head, the job's own prompt, the one for every other class and for a command that fails, is the full review.
   Where it names none although an earlier Review 1 is clean, one of the conditions above failed or was not proved in time, and the full review is mandatory: an interdiff would leave out the code no review read.
   No later head is left between the two, so the scoped Review 1 applies only where the reviews are review comments, and the hub reads no scope of GitHub while the records decide.
   GitHub's review decision is empty also where a repository asks for no review, so the hub reads a change request from the facts it built for the head as well: only their `changes_requested` false counts as none.
   A head whose facts are not there yet waits for them at most as long as for a carry-over judgement (10 minutes), Review 2 from its Review 1 on; after that the review is the full one.
   The hub reads all of this from its own database and asks GitHub nothing.
6. **What does not change.**
   Release reviews, the security review before `main`, the merge of `main` by a person, the light checks at the new head, and the reviews of repositories that keep review comments.

## Relation to ADR-2930

The decision of pull request 2930 carries both records over to a head whose own change is proved unchanged, or whose only conflict lies in the two result lists; such a head needs no review.
This decision is for the head where that proof fails because a conflict was resolved.
Neither needs the other's code: without the carry-over such a head gets the reduced review, and without this decision the full one.
Both walk the line of the head and accept only merges of the base; that decision compares the own change of both heads with the present base, which is the same at both heads after a change of the base, so the proof of point 3 stands here on its own.

## Consequences

- A conflict with the base costs two short reviews in place of two full ones.
- An error the base brings into code the resolution does not touch is found by the light checks and by later reviews, not by this one.
- A pull request that keeps review comments follows ADR-1193 as before.
- A later round of a pull request whose reviews are records costs a full Review 1 where ADR-1476 gave it an interdiff.
- A base the hub does not list, such as another feature branch, has no kept history of its pushes, so its pull requests get the full review.
- A lost delivery mostly ends in the full review: without the one that brought the head there is no proof, a lost push breaks the history at the next push, and a single lost change of the base disagrees with the mirror, the reader or the change back.
- One limit stays: two lost deliveries that moved the base away and back are not seen.
  The open rows of `hub.gh_delivery_gap` name no repository and no pull request, so reading them would hold every pull request of every repository back while any delivery is missing.

## Alternatives considered

- **A column for the base in the review record**: a record is written after the review, so a change of the base in between would be recorded as the reviewed one, and every earlier record would name none; the stored deliveries already hold the base of each head.
- **`github.list_reviews` names the run and the stored record of each verdict**: the run stands only in the sealed parameters of the device that gave the verdict, so a verdict of another device would still name none, and the result would need a new contract for every guest; the hub's job and `get_operation` show the same facts today.
- **The base commit of the delivery alone**: GitHub does not document when it renews `base.sha`, and it is reported to stay at an older commit after a push to the head, which a rewritten base may still hold; so the history of the pushes stands beside it.
- **The hub classifies the head itself**: it would need a second classifier or more reads of GitHub for a fact the clone of the review shows anyway; the hub's scope of ADR-1476 is an interdiff and does not hold a resolution.
- **Allowing Markdown commits on the line**, as ADR-1193 does: they are the branch's own commits, and this review reads merges of the base only.
