# ADR-670: The fixed task of a repository is a workgroup setting

Status: Accepted (2026-12-04, CI-04)
Amended by [ADR-3765](3765-the-platform-decides-who-reaches-a-repository.md) (2026-12-28): the fixed task is a rule of the repository, set by an admin of the organization and held by the hub, no longer a field of the workgroup's sealed settings; its task belongs to a workgroup the repository is assigned to.

- [KONZEPT](../KONZEPT.md): [E-50](../KONZEPT.md#e-50)
- Deviates from DESIGN.md: no
- Summary: `settings.workgroup` gains the optional `fixed_tasks` (repository → task ID).
  The CI area of a runner drives the platform browser of `agent-ci setup` only for the open main session of a task the workgroup's latest verified settings name there and that the device runs; every other owner is refused `owner_not_fixed`.

(Numbered after its pull request, `adr/README.md`.)

## Context

- Spec 16 names a fixed task per repository in the repository's workgroup (D-12, §17.3): refused pull requests are
  audited under it, and `agent-ci setup` creates the app "agent CI" in a session of the platform browser of that task
  (§17.9), driven by the CI controller over the runner's local socket (op `browser` of `src/agent_runner/ci/area.py`).
- Until now the fixed task was named only in the controller's own configuration (`src/agent_runner/ci/repos.py`), and
  the CI area took the task and session of a `browser` request as the request named them.
  Which task is the fixed task
  of a repository was therefore no setting of the platform: it lived in one file on one device, which E-50 rules out.
- The workgroup settings are already the place for such a fact: a `settings.workgroup` event of the workgroup scope,
  sealed with the workgroup key and signed by a user with `wg:write` (03-api.md sections 9 and 10, ADR-054, ADR-094
  section 5, FIX-03), kept by every runner that serves the workgroup (`src/agent_runner/operations/settings.py`).

## Decision

1. **The setting.**
   `settings.workgroup` gains the optional `fixed_tasks`: an object from the repository (`owner/name`
   in lower case, the pattern of `repositories`) to the task ID (UUIDv7), at most 500 entries.
   Absent or empty: no
   repository of the workgroup has a fixed task.
   Contract `contracts/events/objects.json#/$defs/body_settings_workgroup`,
   change record `contracts/changes/CI-04.md`.
2. **Where it is set.**
   The agent tool: `agent-platform wg settings --wg <wg_id> --fixed-task owner/name=<task_id>`
   (repeatable; `owner/name=` removes the entry; `src/agent_platform/wgsettings.py`).
   The web settings form has no
   field for it and keeps a stored value on every save (`web/src/core/wg-settings/settings.ts`), as for
   `unsigned_commits`.
3. **What the runner enforces.**
   The CI area's `browser` op acts only when the request's owner is a session of
   `runner.session` on this device with the same task, workgroup and organization, without a parent (the task's main
   session), not ended, and the workgroup's latest verified settings name its task in `fixed_tasks`.
   Anything else is
   refused `owner_not_fixed` before the browser is called.
   The browser runs for that session's own row, not for a
   stand-in built from the request.
4. **Unchanged.**
   The other ops of the CI area, the controller's configuration and its use of the fixed task for
   audits stay as they are; carrying those from the same setting is a later step.

## Consequences

- An operator who runs `agent-ci setup` first names the repository's fixed task in the workgroup settings and starts
  its main session on the device; until then the setup's browser steps are refused.
- **Older runners and web tabs.**
  As with ADR-094 section 3, an older runner refuses a `settings.workgroup` body with
  `fixed_tasks` as invalid and keeps the settings it had before (never wider than those); an older web tab shows such
  settings as invalid until it is reloaded.
  Runners are updated right after the hub.
