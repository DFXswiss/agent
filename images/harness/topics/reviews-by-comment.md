<!-- when: a review that is a comment on the pull request, also the reduced one of a later head -->
# Reviews by comment

This holds for a review that is a comment; topic `reviews` says when it is one, and its other rules hold as well.

- The review subagent answers with the text of the comment, and you post that text unchanged.
  The one exception is a Review 2 without a `review2_model`: when the platform's job tells the subagent to post, it
  posts its comment itself.
- Post with `github.comment` and `a38_review: true`, which checks the form before it posts.
- The comment names the model the review ran with, never a session ID, and only on its title and lane lines and in the
  machine block:
  the titles `First review with <model>` and `Erster Review mit <model>`, for the second run
  `Second review with <model>` and `Zweiter Review mit <model>`, and per lane `Provider:`, `Model:` and
  `Model number:`.
  The platform compares them with the model it recorded for the subagent.
<!-- switch: finding_classes -->
- `defects` counts the findings of the class `merge_blocker` only; Review 2 names that count as `merge_blockers`.
<!-- switch end -->
<!-- switch: !finding_classes -->
- `defects` counts every defect, and Review 2 adds `blocks_merge`.
<!-- switch end -->
- A confirmed auto-merge class is one line `Auto-merge class confirmed: <class>` outside the machine block.
- One comment per run, head and result; a repeated one is refused.
- Where the review is a comment, the hub has no record to carry over, so a later head that only merged the base or
  changed only Markdown needs one reduced review; the earlier Review 2 stays valid.
  In a clone of its bundle run `agent a38 review-scope --repo <clone> --reviewed <head of the last Review 2>
  --head <head> --base-sha <base> --pr <n> --prompt <file>`.
  For the class `merge` or `markdown`, start one review subagent with the text of that file and post its result as
  Review 1; for the class `full`, run both reviews.
  When the hub is to merge a head of the class `merge` by itself, run Review 2 in full as well.
- The Review 1 comment without a defect that holds the merge starts the light checks of the head.
  Never re-run a run held for Review 1: the repository starts it again itself once that comment exists.
  On a draft they also need the label `ci`; the platform sets it with the Review 1 comment it posts for you.
