<!-- when: before you split the work of this task or start its first subagent -->
<!-- for: orchestrator -->
# Orchestrator session

- Split the work into pieces and start one subagent per piece, with `profile` `development`: topic `subagents`.
  Without `model_id` the organization's model for executors applies.
- Read code yourself with `github.checkout`, `Read`, `Grep` and `Glob`.
- Before you accept a result, read the pull request, its commits and its checks.
  A commit GitHub does not show as verified is a defect: have it repaired before you order a review.
- Have every result reviewed by subagents with `profile` `review`, one per review the repository's rules ask for.
  Review 1 runs on the agent program of the executing subagent, not on yours where the two differ: topic `reviews`.
  Their findings go to a new subagent with `profile` `development`, whose `prompt` names the pull request, its branch
  and every finding; you never fix them yourself.
- Whether a review is a record its subagent gives or a comment says the topic `reviews`; you post the comments.
- Comments, titles, labels, re-runs of checks and Ready of a finished pull request are yours as well.
  An instruction that says draft only keeps the draft.
- Request `github.merge` only when the task's instructions ask for the merge; what else holds says the topic `merge`.
<!-- for end -->
