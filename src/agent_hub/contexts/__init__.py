"""Context checkpoints of main sessions and pull-request links (ADR-072, 03-api.md sections 4.6 and 6.1).

The hub stores the encrypted checkpoints of a task (`hub.context_object`, `hub.context_chunk`) and the opaque
pull-request tags (`hub.pr_link`) without any key: `store` holds the rules, `routes` the device and browser API,
`outbox` records the restore outcome a runner reports on the session row, `jobs` removes stale uploads and
`vectors` writes the shared test vectors of `agent_hub.crypto.context`. `watch` (ADR-608) assigns every link of an open
task to the device of its newest main session and keeps the merge state that device reports (`hub.pr_link_watch`) -
or, for a link of a closed task, the end the hub's own reader keeps of its pull request (`watch.reader_ended`) - and
the sealed conflict notice no live session could take yet (`hub.pr_link_notice`).
"""
