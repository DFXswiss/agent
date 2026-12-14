# Runner logic inventory: additions for the names the guard flags (guest)

## Modules

- `src/agent_guest/mcp.py` | AG-01, AG-02
- `src/agent_guest/mcp_tools/_forward/__init__.py` | AG-01
- `src/agent_guest/mcp_tools/request_operation.py` | AG-01
- `src/agent_guest/control_routes/pending.py` | AG-01
- `src/agent_guest/control_routes/journal_checkpoint.py` | AG-03
- `src/agent_guest/transcript.py` | AG-04

## Items

### AG-01  How long a platform tool call waits for its answer before it gives up
- where: `src/agent_guest/mcp.py` `forward_query` (200); `src/agent_guest/mcp_tools/_forward/__init__.py` `read` (71), `waiting_read` (129), `workvm` (162); `src/agent_guest/mcp_tools/request_operation.py` `wait_for` (80), `ask` (87); `src/agent_guest/control_routes/pending.py` `wait` (72)
- names: `agent_guest.mcp:QUERY_WAIT_SECONDS`, `agent_guest.mcp_tools._forward.__init__:READ_WAIT_SECONDS`, `agent_guest.mcp_tools._forward.__init__:MAX_WAIT_SECONDS`, `agent_guest.mcp_tools._forward.__init__:WORKVM_WAIT_SECONDS`, `agent_guest.mcp_tools.request_operation:WAIT_SECONDS`, `agent_guest.mcp_tools.request_operation:MAIL_WAIT_SECONDS`,
  `agent_guest.control_routes.pending:MAX_WAIT_SECONDS`
- kind: threshold, fallback
- decides: after how many seconds without the runner's answer a read tool ends with the tool error `timeout` (10 s, 20 s without a named wait, at most 33 s), a work VM or browser tool ends with `timeout` (the call's `wait_seconds`, 30 s when it names none, at most 33 s), and `request_operation` answers `pending` instead of the result (20 s, for `mail.find` up to 320 s).
- inputs: constants of the guest version in the VM's golden; `wait_seconds` of the tool call.
- hub knows today: the waits are written down in the API documents (03-api.md section 12, 05-runner.md section 5.1) and the runner holds its answers by the same numbers; nothing sends them to the guest, and the hub does not learn that a call ended with `timeout`.
- two devices differ: the same slow read or operation ends with `timeout` or `pending` on one golden and with its result on another; a runner that holds an answer longer than the guest of an older golden waits always answers too late.
- verdict: moves
- why: the waits are values of the platform's contract and not of a VM: the hub should send them with the session start (the "session parameters" block named for GU-25), or the party that answers the calls should end the wait itself; the guest keeps only the route limit above them that frees its own handler.
- adr538: P7 (the central executor answers the read tools and can then own their waits)
- risk: low

### AG-02  How often the report "the agent listed the platform tools" is repeated
- where: `src/agent_guest/mcp.py` `McpServer.tools_listed` (339), `McpServer._report_again` (354)
- names: `agent_guest.mcp:REPORT_ATTEMPTS`
- kind: retry-policy
- decides: that a report the control process could not take (`unavailable`) is repeated every second, at most 30 times, and then dropped; without the report the watcher of GU-16 counts the tools as missing and starts the agent again.
- inputs: the answer of the control process on the local socket; constants of the guest version.
- hub knows today: nothing of the repetition; only the outcome of GU-16 (`guest.error tools_unavailable`, the final state).
- two devices differ: a guest with another count gives up earlier or later while its control process starts again, so the same start ends in a restart of the agent on one golden and not on another.
- verdict: moves
- why: number and pause of the repetition are part of the start policy of GU-16: the guest repeats the report for as long as the tools wait runs that the hub sends with the session start, and `REPORT_ATTEMPTS` goes; the guest keeps the mechanic (calling the control process on the local socket).
  Changed from `stays` by Review 2.
- adr538: none
- risk: low

### AG-03  The interval of the guest journal's checkpoints
- where: `src/agent_guest/control_routes/journal_checkpoint.py` `tick` (26), `startup` (36)
- names: `agent_guest.control_routes.journal_checkpoint:CHECKPOINT_SECONDS`
- kind: schedule
- decides: that the journal's write-ahead log is copied into the database every 5 s, which bounds the journal records (events and operation requests of the sessions) a crash of the VM's kernel can take with it.
- inputs: the guest's own clock; the constant.
- hub knows today: nothing; the runner only sees a gap of the journal's sequence after a boot.
- two devices differ: a golden with a longer interval can lose more unsent records in a crash of the VM; in normal operation nothing differs.
- verdict: stays
- why: it flushes the VM's own disk on a connection of its own so that no hook decision waits for the disk; only the guest can do that.
  The loss window is a durability figure of the platform: it should be one golden value, the same on every device, and named in the contract of the journal.
- adr538: none (P7 seals the journal's records; the flush stays with the guest)
- risk: low

### AG-04  Which transcript file of the agent program a session follows
- where: `src/agent_guest/transcript.py` `TranscriptFollower._candidates` (495), `TranscriptFollower._choose` (508), `TranscriptFollower.step` (539)
- names: `agent_guest.transcript:TranscriptFollower._candidates`, `agent_guest.transcript:TranscriptFollower._choose`
- kind: choose
- decides: which conversation file of the session's project directory is read and reported as the session's conversation ID: at first the one of the stored ID, otherwise the regular file of the session user with the newest change time; a newer file replaces the current one after that was read to its end.
- inputs: the directory listing, owner, type and change time of the files inside the VM; the conversation ID stored in the session row.
- hub knows today: the outcome (the conversation ID in `session.state`, which a later resume uses).
- two devices differ: none by rule while the agent program is the same; a guest with another rule would report another conversation as the one to resume.
- verdict: stays
- why: only the guest, as root inside the VM, sees the files the agent program writes, and the rule follows how that program names and replaces its conversation files.
- adr538: none
- risk: low
