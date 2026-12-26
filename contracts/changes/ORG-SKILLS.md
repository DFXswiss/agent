# ORG-SKILLS – contract changes

ADR-027 section 3 (additive: every message that was valid stays valid).
Decision: ADR-433 (organization skill sets,
rule E-68).
This record replaces the placeholder that #422 left on `develop`.
Since 2026-12-26 a guest keeps the skills for root alone, its harness names them with their descriptions, one notice tells what changed and the limits differ: [ADR-433-on-demand](ADR-433-on-demand.md) replaces what this record says on those points.

## Common (`common.json`)
- `event_kind` and the header kinds add `settings.skills`.
- `session_failure_reason` adds `skills_unavailable` (also `enums/session-failure-reasons.json`).
- New `skill_error`: `settings_unreadable`, `github_not_connected`, `source_unreachable`, `source_not_found`,
  `tree_truncated`, `manifest_invalid`, `path_invalid`, `symlink`, `skill_invalid`, `size_exceeded`, `guest_outdated`.

## Events (`events/`)
- New kind `settings.skills` (`events/settings.skills.json`, `events/kinds.json`: org scope, users, `device_pull`
  true; `enums/event-kinds.json`: right `org_admin`, header `wg` and `task` empty, `ref` set): body
  `{source: {repo, ref, manifest} | null}` (`objects.json#/$defs/body_settings_skills`, `skill_source`).
  `ref` = the
  organization (its source) or a workgroup (its override); the newest event of a `ref` wins.
- `body_session_status` adds the variant `{state: "skills", outcome, origin, repo, ref, manifest, sha, skills, error}`:
  the skill set of one start of a session, sealed like every session event; `repo`, `ref` and `manifest` are null when
  the device could not read the setting (`settings_unreadable`).

## Skills (`skills/manifest.json`, new)
- The manifest of a skill source `{version: 1, skills: [<dir>]}` and the definitions `skill_dir`, `skill_name`,
  `skill_file_path` and `skill` (a delivered skill: `{name, files: [{path, content_b64u}]}`); limits in the
  description (64 skills, 64 files per skill, 256 KiB per file, 1 MiB per set, a harness block of the `SKILL.md`
  files of at most 57 344 characters, 64 KiB per manifest).

## Guest (`guest/sessions-create.request.json`)
- `POST /v1/sessions` adds the optional `harness.skills` (1 to 64 skills): installed root-owned and read-only at
  `$CLAUDE_CONFIG_DIR/skills/`, and the `SKILL.md` of every skill rendered into the harness file under
  `# Organization skills` (before the personal rules; the sandbox keeps the `Skill` tool from the model).
  Sent only to
  guests with the change `ADR-433-skills`; a session whose organization has a source and whose guest lacks it fails
  `skills_unavailable` (`guest_outdated`) instead of starting without the skills.
- `mcp/objects.json#/$defs/session_notice` (hook answers): besides the one notice after a resume, a changed skills
  block of a resumed or restored conversation follows as further session notices, one piece of at most 3000
  characters on each following decorated hook answer (Claude Code adds at most 10 000 characters of a hook's
  context, shared with the sender line, the draft pull request notice, the waiting instruction and a ping notice).
  The shape of a notice is unchanged; only its description names the pieces.
- Guest change `src/agent_guest/contract_changes/ADR-433-skills.json` (`scripts/guest_version.py --record`, ADR-491):
  the contracts the guest bundles change, so the derived guest version moves.

## Outbox and audit
- `enums/outbox-audit-actions.json`, `enums/audit-actions.json` (group `session`): `session.skills`;
  `audit/session.skills.json` `{outcome, origin, sha, setting, skills, error}` (metadata only, never the source);
  `outbox/objects.json` `body_audit` inlines it.
- `api/objects.json` `$defs/notification_kind` adds `skills.failed` (`ref` = `skills:<setting or empty>:<error>`);
  `$defs/notification_detail` adds its variant `{setting, error}` (`setting` the `settings.skills` event or null); the
  target kind `org_skills` `{org}` (`$defs/notification_target`) leads to the page "Organization skills" (`/o/:org/skills`)
  after the client makes that organization active (rule E-58: the hub serves detail and target,
  `agent_hub.notifications.view`); the shared fixture `notifications-list.response/valid/every-kind.json` has a
  `skills.failed` row.
- `enums/attention.json`: reason `skills_unavailable` in the category `blocked`.
- `vectors/log-events.json`: the kind matrix includes `settings.skills`.
- `enums/ui-views.json`: the pattern `/o/:org/skills` (the page "Organization skills", ADR-642) of the view type
  `settings`, so the UI health report names the page instead of counting it as `other`; the list of view types does
  not change, so the hub's copy (`agent_hub.telemetry.views`) stays as it is.

Producers and consumers: the web client and the agent tool write `settings.skills`; the runner keeps it (runner
migration `0076_skill_settings`), writes the `skills` status and the audit row, and fails a start with
`skills_unavailable`; the hub stores the audit row, notifies the admins (hub migration `0098_skill_sets` widens the
notification kinds), serves the notification's detail and target and derives the attention record.
An older hub refuses the new audit action and failure reason,
so the roll-out is hub first, then the runners and the goldens (guest change `ADR-433-skills`).
