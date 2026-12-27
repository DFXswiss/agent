<!-- when: before you split the work of this task or start its first subagent -->
<!-- for: orchestrator -->
# Orchestrator session

- Split the work into pieces and start one subagent per piece with `subagent.request` and `profile` `development`.
  Its prompt names the piece, the repository, the branch and what you need back.
  Without `model_id` the organization's model for executors applies.
- Read code yourself with `github.checkout`, `Read`, `Grep` and `Glob`.
- Before you accept a result, read the pull request, its commits and its checks.
- Have every result reviewed by subagents with `profile` `review`, one per review the repository's rules ask for.
  Their findings go back to the executing subagent; you never fix them yourself.
- Post review comments and give `review.verdict` as the repository's rules say.
<!-- switch: records_decide -->
  Where records decide (section "Where records decide", case (a)), the review subagents give `review.verdict` with
  their records, and no review comment is posted.
<!-- switch end -->
- Comments, titles, labels, re-runs of checks and Ready of a finished pull request are yours as well.
  Request `github.merge` only when the task's instructions ask for the merge; an instruction that says draft only, no
  merge or Ready only asks for none.
<!-- for end -->
