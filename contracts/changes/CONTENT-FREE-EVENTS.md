# CONTENT-FREE-EVENTS – contract changes

ADR-027 section 3 (a defect against the owner's rule). Owner decision of 2026-12-12, binding, verbatim: "agent hub
soll keine code kopieren speichern, das macht git". The hub stores no copy of code or of file contents in any form,
also not encrypted. ADR-025 addendum of 2026-12-12, ADR-111 section 3; the one definition of what a record may carry is
`src/agent_guest/contentfree.py`.

## `guest/journal/record.json#/$defs/body_session_file`: no `patch`

The variant `{path, op: write|edit, sha256, size}` loses its optional `patch` (a unified diff of up to 64 KiB, the
changed lines of the file). A record with a `patch` no longer validates (`additionalProperties: false`). The event kind
`session.file` references this body (`events/session.file.json`), so the same holds for the event. Fixtures:
`valid/basic.json` without `patch`, `invalid/with-patch.json` (guest journal and event).

## `guest/journal/record.json#/$defs/body_session_tool`: facts instead of contents

The keys stay; their content changes:

- `input`: the JSON text of the *facts* of the input by the allow-list of the tool (`contentfree.FACTS`,
  `PLATFORM_FACTS`, `COUNTS`): paths, patterns, flags, numbers, the first line of a shell command (at most 200
  characters) and line counts in place of contents (`content_lines`, `old_lines`, `new_lines`, `command_lines`, ...);
  `{}` for a tool not on the list.
- `input_summary`: the first path, pattern, URL, query, type, description or command of the facts; empty without one.
- `result_summary`: empty for a successful call; the first line of the error (at most 200 characters) for a failed call
  of a listed tool, only `Exit code <n>` for a shell command, `interrupted` for a call without result. `maxLength` 256
  (65536 before).
- new optional `result_lines` (a count): the number of lines of the result, whose text is not kept.

Fixtures: `valid/basic.json` (empty `result_summary`, `result_lines`), `valid/failed.json` (a failed shell command),
`invalid/result-text.json` (257 characters), `invalid/negative-result-lines.json` (guest journal and event).

## `events/kinds.json`: `receipt_ref`

The rows of `session.tool` and `session.file` carry `receipt_ref: "content-free:1"`: the header `ref` the hub requires
when it receives an event of the kind (`agent_hub.events.store.content_free`, `409 client_outdated` otherwise). The
hub cannot read a sealed body (ADR-003); the runner reduces every such body before it seals it
(`agent_runner.sessions.journal`) and states so with this `ref`. Readers do not check it (the kind matrix of
`enums/event-kinds.json` is unchanged), so the events stored before stay readable; nothing stored is deleted (E-66).

## `common.json#/$defs/event_ref`: the header `ref` may be the mark

The `ref` of `event_header`, `event_header_other` and of `events/objects.json` `header_device` and
`header_operation_params` is `event_ref`: a UUID, empty (as before), or `content-free:1`. The binding of the mark to
`session.tool` and `session.file` is the hub's check at receipt (above), not part of the schema.

## Compatibility

- An older guest image in a running VM keeps writing contents into its journal; the runner reduces each record before
  it seals it, so nothing of it leaves the device and the session goes on.
- An older runner sends these events without the `ref`: the hub rejects that outbox item (`client_outdated`, the
  runner logs `item_rejected` and goes on); the session goes on without that tool or file line in the chat.
- An older web client shows a new `session.tool` with its head line and no result text, and a new `session.file`
  without the "Show changes" button.
