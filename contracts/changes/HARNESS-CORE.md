# HARNESS-CORE – contract changes

ADR-027 section 3.
[ADR-2944](../../docs/platform/adr/2944-session-rules-are-a-core-with-a-reference-on-demand.md): the session rules are a small core per role, and the rest is read on demand.
No route, event kind, operation, table or field changes; the description of a mode's `brief` does ([ADR-2944-mode-brief](ADR-2944-mode-brief.md)).
The name lets the runner tell a guest with those rules from an older one.

## `harness.context_markdown` of `POST /v1/sessions` (`contracts/guest/sessions-create.request.json`)

- The field stays text; only the lines the runner writes into it differ, by the changes the guest of the session's VM lists.
- A guest with the change gets short lines of at most 120 characters: the task owner's GitHub connection, the subagent limits (two lines), the rights profile with its reach, and the working modes, these only for a main session.
- It gets no line for the parent session of a subagent and none for the size of a work VM: its own block `## Session`, its rules and its topic `work-vm` say the same.
- A guest without the change, or one whose changes are not known, gets every former line word for word, because its rules point to them.
- The lines of a start without the earlier conversation or the saved state (`contexts.restore.Restorer.fallback`) are shorter for every guest: no rule points to them.
- The guest change is `HARNESS-CORE` (`src/agent_guest/contract_changes/HARNESS-CORE.json`), without a part.

## Roll-out

The runner is released first, then the guest image; a rollback goes the other way round.
Until the runner follows, a program without hooks takes a notice copied into an instruction as real: its rules call one in front of an instruction real, and only the newer runner marks a copy ([ADR-3248](../../docs/platform/adr/3248-session-rule-entries-say-what-no-mechanism-says.md)).
A new guest on an older runner gets the former lines: they say nothing its rules contradict, but the text at its start is longer than the bound.
A subagent then still gets the former line of the working modes, although its rules have no section on them, until the runner is released.
