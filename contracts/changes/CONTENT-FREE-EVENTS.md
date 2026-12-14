# CONTENT-FREE-EVENTS – contract changes

ADR-027 section 3 (a defect against the owner's rule).
Owner decision of 2026-12-12, binding, verbatim: "agent hub
soll keine code kopieren speichern, das macht git".
The hub stores no copy of code or of file contents in any form,
also not encrypted.
ADR-025 addendum of 2026-12-12, ADR-111 section 3; the one definition of what a record may carry is
`src/agent_guest/contentfree.py`.

## `guest/journal/record.json#/$defs/body_session_file`: no `patch`

The variant `{path, op: write|edit, sha256, size}` loses its optional `patch` (a unified diff of up to 64 KiB, the
changed lines of the file).
A record with a `patch` no longer validates (`additionalProperties: false`).
The event kind
`session.file` references this body (`events/session.file.json`), so the same holds for the event.
Fixtures:
`valid/basic.json` without `patch`, `invalid/with-patch.json` (guest journal and event).

## `guest/journal/record.json#/$defs/body_session_tool`: facts instead of contents

The keys stay; their content changes:

- `input`: the JSON text of the *facts* of the input by the allow-list of the tool (`contentfree.FACTS`,
  `PLATFORM_FACTS`, `COUNTS`): paths, patterns, flags, numbers, of a shell command (`Bash`,
  `mcp__platform__workvm_exec`) only its program name - the first whitespace-separated word, at most 64 characters,
  and only when it is a plain word of `[A-Za-z0-9._/+-]`, else nothing - and line counts in place of contents
  (`content_lines`, `old_lines`, `new_lines`, `command_lines`, ...); `{}` for a tool not on the list.
- `input_summary`: the first path, pattern, URL, query, type, description or command of the facts; empty without one.
- `result_summary`: empty for a successful call.
  For a failed call: the first line of the error (at most 200
  characters) of a built-in file tool (Claude Code's own message), only `Exit code <n>` of a shell command or the
  fixed code `refused` for a refusal of Claude Code itself (no command ran; its text may quote a hook's message and
  that the command), only the error code of a platform tool (its message may quote a job's output or a page), nothing
  for every other tool; `interrupted` for a call without result.
  `maxLength` 256 (65536 before).
- new optional `result_lines` (a count): the number of lines of the whole result, whose text is not kept; a successful
  `Write`/`Edit` counts the lines of the patch of its structured response, so the hook and the transcript give the same
  count.
  A record of an older guest has none and keeps none after its reduction: its result text (cut at 64 KiB, or the
  one-line JSON of a hook's response) is not counted.
- new optional `refused_by_kernel` (`const: true`): a failed call of a tool other than `mcp__*` whose whole result names
  a refusal of the kernel (`EACCES`, `EPERM` or their texts), taken by the guest before the text is dropped; the guest
  metric `sandbox_denials` (KOR-60) counts it.
  Absent otherwise.
- every kept text is valid UTF-8 (a lone surrogate becomes `?`).

Fixtures: `valid/basic.json` (empty `result_summary`, `result_lines`), `valid/failed.json` (a failed shell command),
`invalid/result-text.json` (257 characters), `invalid/negative-result-lines.json` (guest journal and event).

## `events/kinds.json`: `receipt_ref`

The rows of `session.tool` and `session.file` carry `receipt_ref: "content-free:1"`: the header `ref` the hub requires
when it receives an event of the kind (`agent_hub.events.store.content_free`, `409 client_outdated` otherwise).
The
hub cannot read a sealed body (ADR-003); the runner reduces every such body before it seals it
(`agent_runner.sessions.journal`) and states so with this `ref`.
Readers do not check it (the kind matrix of
`enums/event-kinds.json` is unchanged), so the events stored before stay readable; nothing stored is deleted (E-66).

## `common.json#/$defs/event_ref`: the header `ref` is widened

The `ref` of `event_header`, `event_header_other` and of `events/objects.json` `header_device` and
`header_operation_params` was `uuid_or_empty`; it is now `event_ref`: a UUID, empty (as before), or `content-free:1`.
The binding of the mark to `session.tool` and `session.file` is the hub's check at receipt (above), not part of the
schema.
The code never needed the change: the E1 check of hub, runner and web takes any `ref` of
`[A-Za-z0-9._:/-]{1,200}`.

## Compatibility and deploy order

Deploy the **runners before the hub**.

- **A newer runner, an older hub:** works.
  The older hub's E1 check takes the mark (its `ref` pattern
  `[A-Za-z0-9._:/-]{1,200}` accepts `content-free:1`), its kind matrix sets no `ref` rule for these kinds, and it
  stores the reduced events as any other.
- **An older runner, a newer hub:** the older runner sends these events without the mark and with contents; the hub
  rejects each such outbox item (`409 client_outdated`; the runner logs `item_rejected`, raises
  `outbox_item_rejected` and goes on) until the runner is updated.
  The session goes on without those tool and file
  lines in the chat; every other item is stored.
- **An older guest image in a running VM** keeps writing contents into its journal; the newer runner reduces each record
  before it seals it, so nothing of it leaves the device and the session goes on.
  A record whose `input` that guest cut
  at 64 KiB is no JSON any more and keeps no fact (`input` `{}`, empty `input_summary`, no path): the safe choice.
  Its
  `refused_by_kernel` comes from its result text before the reduction; it has no `result_lines`.
- **Readers** (web, runners, an older web client) do not check the `ref` of these kinds: events stored before stay
  readable, and new ones read on an older web client show their head line without result text or patch.
