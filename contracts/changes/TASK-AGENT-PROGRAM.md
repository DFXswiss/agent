# The task row names the agent program of every task

Additive.

- `api/objects.json`: `task_row` gets the optional `agent_program` (`agent_program` of the same file).
  The hub sends it with every task row: in an answer of the browser API, in a `task` frame and in the device's task reads (`device-task-get`, `device-workgroup-tasks`).
  It is the program of the task's `combination`, else the program the hub runs a task without a combination with.
- The hub keeps it in the row of the task (`hub.task.agent_program`, migration `20261231053644_task_agent_program`) and reads it from there.
  It is written when the task is created and when its combination is written, so no read derives it (KONZEPT E-101).
- A client shows the task's program from this field and assumes none: a missing `combination` no longer means a program on the client's side ([ADR-3383](../../docs/platform/adr/3383-one-registry-names-the-subscription-kinds.md), "What a static check cannot find").
- An older hub leaves the field out.
  A client then takes the program of the task's `combination`, and without one it names no program: the agent's tab is shown under a neutral name, as for every registered program.
- `fixtures/api/task-get.response/valid/agent-program.json` is a task without a combination that names its program.
  `fixtures/api/device-task-get.response/valid/agent-program.json` is the same for the device's read.
