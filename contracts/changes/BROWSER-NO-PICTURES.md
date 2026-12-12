# The hub stores no browser pictures (2026-12-12) – contract changes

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
an older helper still sends without reading it), and every reader checks the body against this contract and counts an
entry with a picture field as invalid (`agent-platform browser show`, the web client).

Fixtures: `valid/typed-password.json` and `valid/failed-click.json` (the former `valid/failed-without-image.json`)
hold no picture field; `invalid/with-picture.json` (the former valid form with a JPEG),
`invalid/old-form-without-picture.json` (`image: null`, `image_omitted`), `invalid/picture-without-omitted.json` and
`invalid/image-omitted-only.json` pin the removal; `invalid/image-png.json`, `invalid/image-too-wide.json` and
`invalid/missing-image-omitted.json` are gone with the fields.

## Not changed

- The live picture (`common.json` `browser_frame`, the stream frame `browser_live`, `POST
  /v1/device/sessions/{session}/browser/live`): a frame is relayed to the people watching, held in the unlogged table
  `hub.browser_live` only while a watch lease of the session is valid (the newest frame, replaced by the next, deleted
  with the last lease), and never stored in the event log, the write-ahead log or a backup.
- The stream frame `browser_action` (`ws/sse/browser_action.json`) carries the event as before; its body is the one
  above.

## Compatibility

Events stored before this change keep their pictures as sealed bytes of `hub.event` (rule E-66: the hub does not
delete; the cleanup phase `agent-hub storage-cleanup --phase browser` stays an operator's step that no default run
takes). A reader of this release counts such an entry as invalid and shows none of it. A runner of this release with
an older web client: the old client requires `image` and `image_omitted` and counts the new entries as invalid, so its
record stays empty until it is reloaded with this release. An older runner keeps writing pictures until it is updated;
the readers of this release do not show its entries.
