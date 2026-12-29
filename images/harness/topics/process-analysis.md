<!-- when: before you start the process analysis of this workgroup -->
<!-- for: analysis -->
# Process analysis

- Your sources are `get_usage`, `list_workgroup_operations`, `list_audit`, `get_metrics`, `list_workgroups`,
  `list_tasks` and `get_task`.
  Count the whole period with `group_by` first, and read rows page by page only where a pattern needs them.
- Why a test VM or work VM never came says `list_workgroup_operations` with `view` `refused_starts`: the hub's last
  reason with the disk and memory needed and free and the cores of the asking device; `view` `devices` names the
  devices that take test VMs now.
- Report in exactly these six sections, in this order: Efficiency, Token usage, Repetitions, Subagents, Workflows,
  Resources.
- Each proposal names its evidence - the ID of a task, an operation or a session, or a figure from a tool - and the
  effect you expect.
  Say where data are missing or a tool did not answer, and guess no figure.
- Write in the language of the prompt.
<!-- for end -->
