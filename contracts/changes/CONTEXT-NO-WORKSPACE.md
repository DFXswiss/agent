# A checkpoint holds no workspace

Owner decision of 2026-12-12, verbatim: "agent hub soll keine code kopieren speichern, das macht git".
A context
checkpoint carries the conversation and the reference of the session's repositories, never the workspace; git holds
the code, and a restored session checks its branches out again (ADR-072 addendum 2026-12-12, rule E-67).
Checkpoints
sealed before stay as they are and restore as before (E-66), so every changed schema still accepts the old form.

- `guest/session-context-export.request.json`: optional `trees` (`[{dir, files, format?}]`, at most 1000 directories,
  at most 100000 paths each): the blobs of the newest commit of each repository directory, against which the guest
  counts what git does not hold.
  Without it the guest answers `workspace: "omitted_too_large"` (not counted).
- `guest/session-context-export.response.json` (`context.json`): `workspace` takes `none`; optional `unsaved`
  (`{changed, deleted, outside, unread, paths}`, at most 50 paths, never content); `workspace_omitted` stays optional.
- `common.json`: `context_reason` takes `workspace_from_git` and `workspace_unsaved`; the workspace state of
  `session.context_restored` takes `git` and `git_unsaved`; the description of `vm_upgrade_hold` names
  `workspace_incomplete` for a newest checkpoint that is `git_unsaved`.
- `audit/session.context_restored.json` and the same detail in `outbox/objects.json`: optional `unsaved` (the number of
  files git did not hold, null when not counted).
- `api/device-state.response.json`: `contexts.api` 2 - the hub knows `git`, `git_unsaved` and `unsaved` of
  `session.context_restored` and stores `workspace_from_git` / `workspace_unsaved`.

The guest announces the change as `CONTEXT-NO-WORKSPACE` (`src/agent_guest/contract_changes/CONTEXT-NO-WORKSPACE.json`,
the runner's `guest_features.NO_WORKSPACE`).

Compatibility:

- An older guest (without `CONTEXT-NO-WORKSPACE`) gets no `trees` and still exports its workspace; the runner counts
  `unsaved` from it and removes every `work/` member before it seals anything (`gitpart.strip`).
- An updated guest serving an older runner (no `trees`) answers `workspace: "omitted_too_large"` with zero counts and no
  `unsaved`: that runner names the workspace as not restored and holds a golden switch - never the complete `empty`.
- A hub with `contexts.api` below 2 gets `workspace` `full` or `partial` and no `unsaved` in `session.context_restored`
  (`restore.knows_git_states`).
- An older runner cannot restore a checkpoint of this release (`workspace: "none"`, `git.json` v2): its archive check
  refuses it and that start takes the reported emergency path (`context_invalid`).

Roll-out: update the hub first (migration `20261212145950_context_reason_from_git`, `contexts.api` 2), then every runner
together with its guests (runner migrations `20261212145030_checkpoint_git_states` and
`20261212201800_checkpoint_references`; ADR-111: runners are updated together with the hub, so a task does not move
between runner versions in practice), then the web client (the task lines of `workspace_from_git` and
`workspace_unsaved`).
