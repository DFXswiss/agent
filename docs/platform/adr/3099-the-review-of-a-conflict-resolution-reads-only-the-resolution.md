# ADR-3099: The review of a conflict resolution reads only the resolution

Status: Accepted (2026-12-26).
Amends [ADR-1193](1193-reduced-review-of-merge-only-and-markdown-only-heads.md), [ADR-1417](1417-coordinator-mode-the-pull-request-process-on-the-hub.md), [ADR-1468](1468-carry-over-of-reviews-in-the-coordinator-mode.md),
[ADR-1476](1476-scoped-review-1-of-a-later-round-in-the-coordinator-mode.md) and [ADR-1153](1153-a-merge-never-waives-review-2-or-its-fixes.md) for pull requests whose reviews are records.
Amended on 2027-01-02 by [ADR-2930](2930-a-review-stays-valid-when-the-head-only-takes-develop-in.md#amendment-of-2027-01-02-every-clean-merge-keeps-the-reviews): of a conflict resolved by hand only the resolved hunks need a review.
Where a missing proof leads to the full review of a branch that holds nothing but merges of its unchanged base, this decision describes a defect of the hub and no rule.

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
   How a session gives such a review stands in the topic `reduced-review` of the session reference (`images/harness/topics/reduced-review.md`, [ADR-2944](2944-session-rules-are-a-core-with-a-reference-on-demand.md)); the index of the topics says when to read it.
   There is no file, setting, list entry or switch for it, neither per repository nor for the platform.
2. **One classifier.**
   `agent a38 review-scope --records --run <1 or 2>` decides with `classify` of ADR-1193 and is stricter: the class `merge` stays only without any commit of the branch's own on the line, also none of Markdown, and only when the line was read down to the reviewed head and git shows the resolution of every merge on it.
   Every diff it reads names a moved submodule, also one that `.gitmodules` tells git to ignore.
   It reads the line before the list of changed files, so a merge whose only change is Markdown, or that changed nothing, stays a merge.
3. **The same base.**
   A pull request reviewed against another feature branch, moved to `develop` and then merged with `develop` holds that branch's code in its diff, and no review of it read that code.
   The same holds for a base rewritten under its own name: commits the reviewed head took from it are the pull request's own afterwards.
   So the class stays `merge` only when the base is proved unchanged and not rewritten.
   A review record keeps no base, so the hub reads it from the stored deliveries of GitHub (`agent_hub.coordinator.basehold`): the delivery that brought the reviewed head names the present base, and no `edited` event since names a previous one.
   Every push to the base since then must have followed the one before it without force (`hub.core_branch.linear_since`, ADR-1661); a base whose pushes the hub does not follow is not proved.
   The newest of these pushes must have left the head the hub keeps for the base: `pushed_sha` moves only with a delivered push, `head_sha` also with a read of GitHub, and only when both are known and equal is that commit the proved tip.
   The job names a base commit and the proved tip, and the command takes them as `--reviewed-base` and `--base-tip`.
   It proves from the clone that the tip holds the base commit and that the present base holds the tip.
   The base commit is the tip of the base that the comparison below read before GitHub's history (`kept_base`).
   It holds everything the base had until then, so a base reset after the read lacks it, also when the hub got neither the push that brought a commit nor the reset.
   A merge base would not do: two heads can have several, and GitHub names one.
   So a single force-push whose delivery is late or lost shows in the clone, whatever the hub knew when it wrote the job.
   Two missing deliveries that undo each other show in none of this.
   Therefore the hub names a reviewed head only when its comparison of that very record with the present head ended with `own_change` and kept that tip (`hub.pull_record_comparison`, ADR-2930).
   That comparison reads GitHub's own history of the base last, and any change, forced push or deletion of the base the history names up to then makes it `retargeted` instead.
   It is made once per head and run and not repeated: a change of the base after it is left to the deliveries above and to the clone, which must still hold the kept tip and the proved tip.
   Every other answer, and a missing one, gives the full review.
   The present base (`--base-sha`) must itself be the tip of a branch of the clone's remote and not hold the head, so neither the proved tip repeated nor the pull request's own branch passes for it.
   The clone's base need not be the proved tip itself: `develop` moves every few minutes, and a base that only moved on still holds everything the earlier review left out of its diff.
   Equality would make the reduced review practically unreachable and prove nothing more.
   A parameter that is missing or no full commit ID, a commit that is not held, a failed read and several merge bases of the reviewed head and the base make the class `full`.
   A session without the hub's job names for both the base commit the earlier review states: a commit the review itself read its diff against covers all that review left out; one computed from the present base would prove itself.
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
   A review job ordered before they did is handed to no session and not offered again (`machine.outdated`): a review comment may have allowed it, so the next pass orders anew from the records, Review 1 first.
   A job no session has yet, or one offered again after its session ended, names in each pass the earlier head the hub proves then (`machine._renewed`).
   A pass that proves none makes it the full review, and a later one that proves a head again names it again; what is not proved at the delivery is the full review, and a delivered job never changes.
   Where the hub names such a head, the job's own prompt, the one for every other class and for a command that fails, is the full review.
   Where it names none although an earlier Review 1 is clean, one of the conditions above failed or was not proved in time, and the full review is mandatory: an interdiff would leave out the code no review read.
   No later head is left between the two, so the scoped Review 1 applies only where the reviews are review comments, and the hub reads no scope of GitHub while the records decide.
   GitHub's review decision is empty also where a repository asks for no review, so the hub reads a change request from the facts it built for the head as well: only their `changes_requested` false counts as none.
   A head whose facts are not there yet waits for them at most as long as for a carry-over judgement (10 minutes), Review 2 from its Review 1 on; after that the review is the full one.
   The same wait holds while only the tip of the base is not proved, because the hub's two heads of the base differ, as they do for a moment after each push.
   The coordinator reads all of this from its own database and asks GitHub nothing; the comparison of point 3 is the reader's, made once per head and run.
6. **What does not change.**
   Release reviews, the security review before `main`, the merge of `main` by a person, the light checks at the new head, and the reviews of repositories that keep review comments.

## Relation to ADR-2930

The decision of pull request 2930 carries both records over to a head whose own change is proved unchanged, or whose only conflict lies in the two result lists; such a head needs no review.
Since 2026-12-27 that holds for a conflict in any CSV file, not only in the two lists (ADR-2930, points 18 to 24), and for one in a Markdown file ([ADR-3588](3588-csv-files-are-no-change-and-a-markdown-conflict-keeps-the-reviews.md)).
A commit that changes only CSV files keeps both records too, but it is a commit of the branch's own here: a code conflict resolved after it gets the full review.
This decision is for the head where that proof fails because a conflict was resolved.
Both walk the line of the head and accept only merges of the base; that decision compares the own change of both heads with the present base, which is the same at both heads after a change of the base, so that comparison alone does not prove the base.
It also reads GitHub's own history of the pull request's base: changed, force-pushed, deleted (`RETARGETS` and `retargeted` in `agent_hub.pulls.review_carry`).
Since 2026-12-27 it reads that history for a head with another own change too, and the reduced review needs the answer (point 3), so there is one such proof and not two.

## Consequences

- A conflict with the base costs two short reviews in place of two full ones.
- An error the base brings into code the resolution does not touch is found by the light checks and by later reviews, not by this one.
- A pull request that keeps review comments follows ADR-1193 as before.
- A later round of a pull request whose reviews are records costs a full Review 1 where ADR-1476 gave it an interdiff.
- A base the hub does not list, such as another feature branch, has no kept history of its pushes, so its pull requests get the full review.
- A lost delivery mostly ends in the full review: without the one that brought the head there is no proof, and a single lost change of the base disagrees with the mirror, the reader or the change back.
- A lost or late push breaks the history at the next push; until then the hub's two heads of the base disagree, or the base of the clone no longer holds the proved tip.
- Two missing deliveries that undo each other were an open gap until 2026-12-27.
  For example the base advances for a while to a commit the reviewed head contains, and the earlier review leaves that commit out of its diff.
  The base is then reset, and a clean merge of it brings the commit back into the pull request's diff, where nobody has read it.
  GitHub's own history names both changes when they came before the comparison of point 3 read it.
  When the base is reset after that read, the clone's base no longer holds the kept tip, and the review is the full one.
  A comparison stored before migration `20261227142100_comparison_kept_base` says nothing about the history, so its head gets the full review.
- A pull request whose history names a change of the base when the comparison reads it gets the full review for that conflict resolution and every later one, also when its newest reviews came after the change.
  For reviews that came after the change that is the built state and a defect of the hub, no rule ([ADR-2930](2930-a-review-stays-valid-when-the-head-only-takes-develop-in.md#amendment-of-2027-01-02-every-clean-merge-keeps-the-reviews) point 29).
  So does a pull request of a core repository into another branch than its working branch, because the hub compares no heads there (ADR-2930).
  So does every head whose comparison proves nothing: 300 or more changed files, more than 20 merges since the reviewed head, or a file whose content GitHub does not give.

## Alternatives considered

- **A column for the base in the review record**: a record is written after the review, so a change of the base in between would be recorded as the reviewed one, and every earlier record would name none; the stored deliveries already hold the base of each head.
- **`github.list_reviews` names the run and the stored record of each verdict**: the run stands only in the sealed parameters of the device that gave the verdict, so a verdict of another device would still name none, and the result would need a new contract for every guest; the hub's job and `get_operation` show the same facts today.
- **The base commit of the delivery alone**: GitHub does not document when it renews `base.sha`, and it is reported to stay at an older commit after a push to the head, which a rewritten base may still hold; so the history of the pushes and the proved tip stand beside it.
- **The stored history of the pushes without the clone**: it is only as new as the newest delivery, so a force-push on its way would let code of the former base in without a review.
- **The hub classifies the head itself**: it would need a second classifier or more reads of GitHub for a fact the clone of the review shows anyway; the hub's scope of ADR-1476 is an interdiff and does not hold a resolution.
- **Allowing Markdown commits on the line**, as ADR-1193 does: they are the branch's own commits, and this review reads merges of the base only.
