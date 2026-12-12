# The hub stores no browser pictures (2026-12-12) – contract changes

Covers the platform browser's action record (`browser.action`) and the check for humans of a login (`claude.login`).

ADR-027 section 3 (breaking for the removed fields). Decision of the owner, 2026-12-12, recorded as the amendment of
ADR-085 of that day: "In die Datenbank des Hubs gehoeren keine Bilder. Das hat da nichts verloren. [Der Hub] ist ein
Orchestrator, der das Ganze managt [...]. Der speichert keine Bilder." No feature switch: the rule applies everywhere at
once.

## Events (`events/objects.json` `body_browser_action`, `events/browser.action.json`)

The body of `browser.action` loses the fields `image` (the JPEG of the viewport after the action, at most 960 px wide
and 100 KiB decoded) and `image_omitted` (`too_large`, `unavailable`). The entry is text only: tool, action, target,
text (password text `••••`), URL, title, tab, result, notice, time and duration. `additionalProperties: false` stays,
so a body that carries either field no longer follows the contract.

The body is sealed under the workgroup key (04-crypto.md section 4.3): the hub cannot read it and cannot refuse a
picture inside it. The rule is enforced where the body is written and read: the runner writes no picture
(`agent_runner.workvm.browser`; the browser helper of the work image takes none, and the runner drops the `image` key
an older helper still sends without reading it).

**Readers** (`agent-platform browser show`, the web client): the contract is what is written today. An entry stored
before this change still carries `image` and `image_omitted`; a reader drops these two legacy fields unread, whatever
they hold, checks the rest against this contract and shows the entry like any other - an old entry is not invalid
and the record does not go blank. Any other unknown field still makes the body invalid.

Fixtures: `valid/typed-password.json` and `valid/failed-click.json` (the former `valid/failed-without-image.json`)
hold no picture field; `invalid/with-picture.json` (the former valid form with a JPEG),
`invalid/old-form-without-picture.json` (`image: null`, `image_omitted`), `invalid/picture-without-omitted.json` and
`invalid/image-omitted-only.json` pin the removal; `invalid/image-png.json`, `invalid/image-too-wide.json` and
`invalid/missing-image-omitted.json` are gone with the fields.

## The check for humans of a login (`claude.login`, ADR-100 amendment of 2026-12-12)

The `verify` responses carried the login sandbox's picture, and the hub keeps every response in `hub.device_response`
for ever (rule E-66). Breaking for the removed field:

- `requests/claude.login.response.json`: `verify` is `{step, frame}`; `image` is gone. Fixtures: `valid/verify.json`
  without the picture; `invalid/verify-with-picture.json` (the former valid form) pins the removal;
  `invalid/verify-without-image.json` is gone (that form is the valid one now).
- New `requests/claude.login.picture.json` `{frame, image}`: the plaintext of the relayed picture (fixtures
  `valid/basic.json`, `invalid/missing-image.json`, `invalid/with-step.json`, `invalid/frame-zero.json`).
- New route `POST /v1/device/requests/{id}/picture` (`api/device-request-picture.{request,response}.json`,
  `api/INDEX.json`, device addressed): a response envelope sealed to the requester with header `seq` = frame (1-100)
  and `final` false, only for a `claude.login` root; the hub relays it in the unlogged `hub.request_picture` (the newest
  per request) and never stores it.
- `api/requests-get.response.json`: optional `picture {frame, envelope}` or null - the relayed picture while the
  request is active (fixtures `valid/with-picture.json`, `invalid/picture-without-envelope.json`).

The response body is sealed: the hub cannot refuse a picture inside a stored response. The contract is the rule: the
runner's request service checks every `claude.login` response body against `requests/claude.login.response.json`
before it seals it and refuses one that breaks it (`agent_runner.requests.service.check_body`, `ResponseFormat`, reason
`format`), and the clients refuse such a `verify` as not following the contract.

## The context checkpoint (ADR-072 addendum 2026-12-12)

The hub decides what a checkpoint leaves out and the devices apply it:

- `api/device-state.response.json`: `contexts.exclude` (optional, absent from older hubs), the new
  `guest/objects.json#/$defs/context_exclude` `{screenshot_dirs, download_dir, picture_suffixes, screenshot_tools,
  image_placeholder}` (fixtures `valid/contexts.json`, `invalid/contexts-exclude-absolute-dir.json`).
- `guest/session-context-export.request.json`: `exclude` (the same object), passed on by the runner with every export
  order to a guest with the change `CHECKPOINT-EXCLUDE` (`src/agent_guest/contract_changes/CHECKPOINT-EXCLUDE.json`,
  gate `guest_features.EXCLUDE`); the runner orders no such export without the hub's rule (`decision_missing`), and
  the guest refuses an order without it (`400 request_invalid`, `detail.cause` `decision_missing`). Fixtures
  `valid/with-exclude.json`, `invalid/exclude-suffix-without-dot.json`, `invalid/exclude-unknown-tool.json`,
  `invalid/exclude-without-placeholder.json`.
- `guest/session-files-export.request.json`: optional `exclude` (the same object) for an export that goes into the
  hub's storage - the workspace copy of a handed-over `test.run` (ADR-631 §8); the entries it names are neither sent
  nor listed. Without the hub's rule no copy is made and the run stays on its device. Fixtures
  `valid/with-exclude.json`, `invalid/exclude-without-tools.json`.

Open point for the owner (ADR-072 addendum, point 6): a picture a script saves at any path and `workvm_sync from_vm`
brings back is not left out - the sync answer names only counts, not the files it wrote, and a suffix rule over the
whole workspace would drop repository images.

Compatibility of the checkpoint rule: hub first. A runner of this release takes no checkpoint of a guest with
`CHECKPOINT-EXCLUDE` while its hub sends no `contexts.exclude`; a guest of an older golden gets no rule and exports as
before until its VM is replaced.

Compatibility: hub first (a runner of this release posts the picture to the new route, which an older hub answers
`404`, and the login's check then fails). An older web or agent tool requires `image` in `verify` and counts the new
responses as unverifiable until it is updated; the web of this release treats a missing `picture` (an older hub) as
none. A runner (central executor) of the previous release still sends `verify {step, frame, image}`: the hub cannot
read the sealed body and stores it in `hub.device_response`, and the clients of this release refuse it as unverifiable,
so the check for humans shows nothing until that runner is updated. Deploy the runners no later than the web: hub,
runners, web. The `verify` responses stored before this change keep their pictures as sealed rows of
`hub.device_response` (E-66: not deleted); the clients of this release no longer show them.

## Not changed

- The live picture (`common.json` `browser_frame`, the stream frame `browser_live`, `POST
  /v1/device/sessions/{session}/browser/live`): a frame is relayed to the people watching, held in the unlogged table
  `hub.browser_live` only while a watch lease of the session is valid (the newest frame, replaced by the next, deleted
  with the last lease), and never stored in the event log, the write-ahead log or a backup.
- The stream frame `browser_action` (`ws/sse/browser_action.json`) carries the event as before; its body is the one
  above.

## Compatibility

On 2026-12-12 the cleanup phase `agent-hub storage-cleanup --phase browser` (an operator's step that no default run
takes) removed all 19,155 stored `browser.action` events (1.13 GB) from the production hub; for DEV and STG no run is
recorded, and there events stored before this change may still keep their pictures as sealed bytes of `hub.event`. A
reader of this release shows such an entry without its picture. Still stored: the pictures of the checks for humans
in the `verify` responses written before this change (sealed rows of `hub.device_response`, not cleaned, rule E-66)
and the pictures inside the session context checkpoints stored before this change (ADR-072 addendum). A runner of this release with an older web
client: the old client requires `image` and `image_omitted` and counts the new entries as invalid, so its record
stays empty until it is reloaded with this release. An older runner keeps writing pictures until it is updated; the
readers of this release show its entries without them.
