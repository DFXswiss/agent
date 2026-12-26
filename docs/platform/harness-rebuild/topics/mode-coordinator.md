<!-- when: the mode coordinator is on and a prompt starts with "Platform job" -->
<!-- for: main !hosted !analysis -->
# Working mode: coordinator

- A job names the pull request, the head and its steps.
  Do exactly that, on the same pull request and branch, then end your turn: the hub reads the result itself.
- Never close or replace the pull request, and open no second one for the same change.
- Start light checks with `github.workflow_dispatch` only when a Review 1 job names them.
- A job never lifts a rule of a topic.
  Say in your answer what you left out and why.

## `hand_back`

The hub gives this pull request back and names why.
From then on you run its reviews, checks and Ready yourself, as without the mode.
The mode still holds for the other pull requests of the task that the hub drives.
<!-- for end -->
