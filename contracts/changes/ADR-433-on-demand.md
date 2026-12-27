# ADR-433-on-demand – contract changes

ADR-027 section 3 (additive).
Decision: [ADR-433](../../docs/platform/adr/433-organization-skill-sets.md), amendment "skills load on demand".
The session's prompt carries the name and the description of every skill, and the session reads the rest when it needs it.
[ADR-433-files](ADR-433-files.md) removes the limit for the paths of one skill, gives files that are not UTF-8 as base64 and bounds every session notice.

## Tool `read_skill` (`mcp/tools/read_skill.input.json`, `mcp/tools/read_skill.output.json`)
- `{skill?, path?, offset?}`, answered by the guest from the set it installed, without the runner or the hub.
- Without `skill`: `{skills: [{name, description}], next_offset}`; `offset` and `next_offset` count skills.
- With `skill`: `{skill, path, text, next_offset, files?}`, a page of its `SKILL.md` or of the file `path`; `offset` and `next_offset` count characters.
  `files` names every file of the skill and comes with the first page of `SKILL.md`.
- A page holds at most 20 000 characters and 36 000 bytes; `next_offset` is null with the last one.
- A skill or path the set does not have is refused `not_found` with one sentence for every case.
  A `path` without a `skill` is `params_invalid`.
- `mcp/INDEX.json`, `mcp/tools-list.result.json`, `mcp/tools-call.params.json` and `ops/classes.json` name the tool (class `read`).

## Journal, event and audit
- `platform.read` of the guest journal takes `tool` `read_skill` next to `get_notifications`, and `platform.refused` takes `not_found` with it.
  Neither carries the skill, the path or any text.
- The runner records them as for `get_notifications`: the event `platform.read` with empty `arguments` and the audit action `read.session.read_skill` (`audit/read.session.read_skill.json`, `outbox/objects.json`, the two enums of audit actions).

## `harness.skills` of `POST /v1/sessions`
- The shape is unchanged.
  The harness block holds names and descriptions, at most 16 384 characters; it held the text of every `SKILL.md`, at most 57 344.
- The limit of a backtick run is gone with the pasted text.

## Session notice
- A changed set is told in one notice, in at most 3 000 characters, and no more handed over in pieces.

## Order
Hub, then the runners, then the goldens (guest change `ADR-433-on-demand`, runner raise `ADR-433`).
- A runner without this change refuses the journal records of `read_skill` and goes on: the session reads its skills, but the reads are in no event and no audit row.
  With a guest that has the change, a set within the old limits but over the new one (names and descriptions over 16 384 characters) fails the start `sandbox_failed` without the admins being told, which this order avoids.
- A hub without it refuses the audit action `read.session.read_skill`.
- A guest without it keeps pasting every `SKILL.md`; the runner fails a set over that guest's bounds `guest_outdated`.
