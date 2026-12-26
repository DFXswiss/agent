<!-- when: before you give a part of the task to a subagent -->
# Subagents

- Start one with `subagent.request`; there is no other way.
  Its `prompt` is all it knows of your task: name the goal, the repository and branch, and what you need back.
- `profile` limits what it may do, for example `development`, `review` or `read_only`.
  Keep writing and reviewing apart: whoever wrote a change does not review it.
- Read its answer with `get_subagent_result`: `working` while its turn runs, then `final_text`.
- It keeps its conversation: give the next step with `subagent.instruct`, and end it with `subagent.stop`.
- It reports to you and asks nobody; you decide what it leaves open.
- Check a result before you build on it.
