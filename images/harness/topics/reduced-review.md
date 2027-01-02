<!-- when: how to review a head that only merged its base since its last clean review -->
A reduced review reads only what a merge of the base resolved; whatever is not proved to be such a merge gets the full
review.
<!-- switch: records_decide -->

- First look whether the head needs a review at all (DFXswiss/agent ADR-2930): the hub carries both records over to a
  head that only takes the working branch (`develop` or the default branch) in without a change made by hand, also when
  the merge touches files the pull request changes.
  Where it carries nothing over to such a clean merge, name that in your answer as a defect of the hub.
  A CSV file is no change: a head whose new commits change nothing but CSV files keeps both records as well, with or
  without such a merge.
  It compares a new head within seconds, and the page of the pull request names the carried review; such a head needs
  only its green checks, so order no review of it.
- A pull request of DFXswiss/agent that changes nothing but result rows of test runs needs no review, full or reduced.
- It does so too when the merge conflicted in nothing but Markdown and CSV files: resolve these and edit nothing else.
  Take the rows of the lists of test runs and response times by the repository's script (`--resolve`).
- The hub carries nothing over when a commit of the branch's own changes any other file, Markdown included, or when any
  other file conflicted or was edited by hand in the merge.
  A Markdown file that was not in conflict in that very merge counts as such a file.
  So does a renamed file that was or becomes something else than CSV, and a CSV file that is or becomes a program or a
  link.
  Neither does it while the newest record of either run names a merge blocker.
- The hub carries nothing over either for a pull request whose base branch was ever changed or rewritten.
  For a review given after that change this is a defect of the hub: give the review all the same, and name the defect
  in your answer.
- A row of the lists of test runs and response times your branch renewed before it took the base in stays renewed, also
  when the newer row of the base replaced it: a take-in alone needs no new run and no new measurement.
- When a later head only merged the pull request's own base branch since the last head with a clean record of a run,
  that run, Review 1 and Review 2 alike, reads the conflict resolution only (topic `reviews`; `docs/a38.md` of
  DFXswiss/agent, "Review records").
- This holds in every repository whose reviews are records, never for a release pull request, while a person requests
  changes, after a change or a rewrite of the base or while the newest earlier record of either run names a merge
  blocker.
- In a new clone of a new `github.bundle` (the head as `ref`, the name of the base branch as `base`), run
  `agent a38 review-scope --records --run <1 or 2> --repo <clone> --reviewed <that last head>
  --reviewed-base <base commit> --base-tip <proved base tip> --head <head>
  --base-sha <commit of refs/remotes/origin/base> --pr <n> --prompt <file>`, with `--classes` where the classes of
  finding hold.
- The base commit and the proved tip are those the platform's job names; without a job both are the commit that review
  names as its base; never compute one from the present base.
- When it prints the class `merge`, start the review subagent of that run with the text of that file as its prompt; for
  every other class, or when the command fails, run the full review.
<!-- switch end -->
