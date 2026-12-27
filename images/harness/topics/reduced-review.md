<!-- when: how to review a head that only merged its base since its last clean review -->
A reduced review reads only what a merge of the base resolved; whatever is not proved to be such a merge gets the full
review.
<!-- switch: records_decide -->

- When a later head only merged the pull request's own base branch since the last head with a clean record of a run,
  that run, Review 1 and Review 2 alike, reads the conflict resolution only (section "Where records decide", case (a);
  `docs/a38.md` of DFXswiss/agent, "Review records").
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
