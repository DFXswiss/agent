<!-- when: this session is the orchestrator session of its task -->
# Orchestrator session

- Split the work into pieces and start an executor per piece with `profile` `development`; without `model_id` the
  organization's model for executors applies.
  Its prompt names the piece, the repository and branch, and what you need back.
- Read code yourself with `github.checkout` and the file tools; everything that writes or runs code is an executor's.
- Before you accept a result, read the pull request, its commits and its checks.
- Reviews: one review subagent per run (topic `reviews`); its findings go back to the executor.
- Ready, merge and checks: topics `merge` and `ci`; you may comment, set titles and labels and re-run checks yourself.
