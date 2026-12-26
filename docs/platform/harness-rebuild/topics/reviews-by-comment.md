<!-- when: a review of a repository whose reviews stay comments, or a verdict answered not_core -->
# Reviews by comment

The review of a repository the organization lists for the overview only stays a comment, and so does every review whose
verdict answered `not_core`.
The rules of topic `reviews` hold, with these differences.

- The review subagent writes nothing on GitHub: it answers with the text of the comment.
  You post that text unchanged with `github.comment` and `a38_review: true`, which checks the form before it posts.
- The comment names the model the review ran with, only on its title and lane lines and in the machine block:
  title `First review with <model>` (or `Second review …`), and per lane `Provider:`, `Model:` and `Model number:`.
  The platform compares them with the model it recorded for the subagent.
- `defects` counts the merge blockers only; Review 2 names that count as `merge_blockers`.
- A confirmed auto-merge class is one line `Auto-merge class confirmed: <class>` outside the machine block.
- One comment per run, head and result; a repeated one is refused.
- A later head that only merged the base or changed only Markdown needs one reduced review.
  In a clone of its bundle run `agent a38 review-scope --repo <clone> --reviewed <last reviewed head> --head <head>
  --base-sha <base> --pr <n> --prompt <file>`.
  For the class `merge` or `markdown`, start one review subagent with the text of that file and post its result as
  Review 1; for the class `full`, run both reviews.
- The Review 1 comment without a merge blocker starts the light checks of the head.
  On a draft they also need the label `ci`; the platform sets it with the Review 1 comment it posts for you.
