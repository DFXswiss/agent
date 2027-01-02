<!-- when: before you give a part of the task to a subagent -->
<!-- for: op:subagent.request -->
# Subagents

- Start one with `subagent.request`; there is no other way.
  Its `prompt` is all it knows of your task: name the goal, the repository and branch, and what you need back.
- `profile` limits what it may do, for example `development`, `review` or `read_only`.
  Keep writing and reviewing apart: whoever wrote a change does not review it.
  Which agent program and model a review runs on says the topic `reviews`.
- Read its answer with `get_subagent_result`: `working` while its turn runs, then `final_text`.
- A subagent has one job and is ended once that job is done.
  The hub may end it from 15 minutes after the end of its turn on, once nothing of it is open; `subagent.stop` ends
  it at once, and it also ends when you end.
  Give a further job to a new subagent and put everything it needs into its `prompt`: it knows nothing of the one
  before.
  `subagent.instruct` reaches only a subagent that still lives: use it to answer a question right after the turn that
  asked it, never to keep a subagent for later work; the refusal `not_found` says that it ended.
  This holds for every `profile`.
  Say in its `prompt` that it commits and pushes before its turn ends: work it did not push is gone with it, because
  nobody keeps a copy of its files.
- Decide what it leaves open, and check its result before you build on it.
<!-- for end -->
