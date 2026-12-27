<!-- when: how to review a head that only merged its base since its last clean review -->
A reduced review reads only what a merge of the base resolved; whatever is not proved to be such a merge gets the full
review.
<!-- switch: records_decide -->

- First look whether the head needs a review at all (DFXswiss/agent ADR-2930): the hub carries both records over to a
  head that only takes the working branch (`develop` or the default branch) in and leaves the pull request's own change
  as it was reviewed.
  It compares a new head within seconds, and the page of the pull request names the carried review; such a head needs
  only its green checks, so order no review of it.
- It does so too when the merge conflicted in nothing but CSV files, the lists of test runs and response times or any
  other: take the rows by the repository's script (`--resolve`), else each row of one side, and edit nothing else.
- The hub carries nothing over after a commit of the branch's own or when any other file conflicted or was edited by
  hand.
  Neither does it for a pull request whose base branch was ever changed or rewritten, nor while the newest record of
  either run names a merge blocker.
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
  Without a job, first look at the timeline of the pull request on GitHub: when it names a change, a forced push or a
  deletion of the base branch, run the full review.
- When it prints the class `merge`, start the review subagent of that run with the text of that file as its prompt; for
  every other class, or when the command fails, run the full review.
<!-- switch end -->
