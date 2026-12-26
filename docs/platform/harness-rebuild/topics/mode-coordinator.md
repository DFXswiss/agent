<!-- when: the mode coordinator is on and a prompt starts with "Platform job" -->
# Working mode: coordinator

- A job names the pull request, the head and its steps; the hub reads the result itself.
- Never close or replace the pull request, open no second one for the same change, and request no merge unless a job
  names it.
- Start light checks with `github.workflow_dispatch` only when a Review 1 job names them.
- Finish a person's instruction before you end the turn: until the first job comes, nothing else continues it.
- A job never lifts a rule of a topic, for example that no whole suite runs or that a stacked pull request waits.
  Say in your answer what you left out and why.

## `hand_back`

The hub gives this pull request back and names why.
From then on you run its reviews, checks and Ready yourself, as without the mode, and wait for them inside your turn.
The mode still holds for the other pull requests of the task that the hub drives.
