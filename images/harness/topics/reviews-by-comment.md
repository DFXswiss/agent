<!-- when: a review that is a comment on the pull request, or a reduced review of a later head -->
# Reviews by comment

This holds for a review that is a comment; topic `reviews` says when it is one, and its other rules hold as well.

- The review subagent writes nothing on GitHub: it answers with the text of the comment.
  You post that text unchanged with `github.comment` and `a38_review: true`, which checks the form before it posts.
- The comment names the model the review ran with, only on its title and lane lines and in the machine block:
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
- A later head that only merged the base or changed only Markdown needs one reduced review.
  In a clone of its bundle run `agent a38 review-scope --repo <clone> --reviewed <last reviewed head> --head <head>
  --base-sha <base> --pr <n> --prompt <file>`.
  For the class `merge` or `markdown`, start one review subagent with the text of that file and post its result as
  Review 1; for the class `full`, run both reviews.
  When the hub is to merge a head of the class `merge` by itself, run Review 2 in full as well.
- The Review 1 comment without a defect that holds the merge starts the light checks of the head.
  On a draft they also need the label `ci`; the platform sets it with the Review 1 comment it posts for you.
