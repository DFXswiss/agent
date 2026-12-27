# ADR-433-files – contract changes

ADR-027 section 3 (additive).
Decision: [ADR-433](../../docs/platform/adr/433-organization-skill-sets.md), amendment "every file of a skill can be read".
It changes what [ADR-433-on-demand](ADR-433-on-demand.md) says about the paths of a skill, about files that are not UTF-8 and about the session notice.

## Tool `read_skill` (`mcp/objects.json`, `input_read_skill` and `output_read_skill`)
- New argument `files_offset`: the next file paths of a skill, `{skill, files, next_files_offset}`, at most 36 000 bytes.
  It goes with `skill` alone; next to `path` or `offset`, or without `skill`, it is `params_invalid`.
- The first page of a `SKILL.md` names as many files as fit 17 000 bytes and has `next_files_offset` next to `files`: the `files_offset` of the rest, null when `files` names the last one.
- A file that is not UTF-8 comes with `encoding` `base64`: `text` holds the base64 of at most 15 000 bytes, and `offset` and `next_offset` count bytes of the file.
  The pages joined are the base64 of the file.
  It was refused `params_invalid` before.
  A UTF-8 file has no `encoding`, as before.

## `harness.skills` of `POST /v1/sessions`
- The shape is unchanged.
  The limit of 17 000 bytes for the paths of one skill is gone: a set with long paths that was valid before `ADR-433-on-demand` is valid again.

## Session notice (`mcp/objects.json#/$defs/session_notice`)
- The shape is unchanged.
  Every notice holds at most 5 000 characters; facts that do not fit follow in the next hook answers, each a notice of its own, also after a suspend and resume in between.

## Order
Any order.
- The guest answers `read_skill` itself, so no runner and no hub reads the new fields.
- A guest that has `ADR-433-on-demand` but not this change refuses a set with paths of one skill over 17 000 bytes; it takes such a set once its VM follows the golden with this change.
  Until then a runner with this change sends it such a set, and the start fails `sandbox_failed` without the admins being told; an older runner failed it `skills_unavailable` and told them.
