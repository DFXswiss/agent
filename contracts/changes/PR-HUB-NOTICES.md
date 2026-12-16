# PR-HUB-NOTICES – the hub writes every notice to a session, the device only hands it over

[ADR-1316](../../docs/platform/adr/README.md) work package P4 (rule E-88: hub work runs only on the hub).
The hub writes the text of every notice it sends to a session and decides who gets it; the device writes no text and hands the hub's text unchanged to its own session.

## Device: `GET /v1/device/notices`
- `device:any`; answers `{notices}` (`device-notices.response.json`), the open notices the calling device is to hand to sessions it runs, at most 100.
- A notice is `{id, kind, session_id, prompt_id, text, line, covers}`: `text` is the hub's text of the prompt, `line` the hub's sender line, `prompt_id` the same for every hand-over of the notice to its session, `covers` the stored notices the one prompt carries.
- `kind` `monitor`: the notices of monitors to their owner's hosted orchestrator (ADR-940 section 7), one prompt per orchestrator session keyed by its newest notice; before this change the device wrote their text from the section `monitor` of the device state.
- A device whose runner is below the minimum runner version (KONZEPT E-89) is listed no notice, as the section `monitor` listed none to it before.
- Read-logged `read.device.notices`.

## Device: `POST /v1/device/notices/{id}`
- `device:any`; takes `{kind, outcome, session_id, covers, code?}` with `outcome` `delivered`, `held` or `refused` and answers `{state}` (`delivered` or `open`).
- `delivered` delivers the notices of `covers` with the older undelivered notices of their tasks they superseded (audit `monitor.notice` per notice, as before).
- `held` and `refused` change nothing: the notice stays listed and is never dropped.
- A notice no live session of the calling device takes now, another `session_id`, an unknown notice, notices of several owners or a path outside `covers` is `404 not_found`; a repeat changes nothing.

## Device hint
- `notice_now` `{type}`: fetch the notices now; sent when the hub orders a notice for a session of the device (the end of a watched turn of a monitor, the monitor's sweep).

## Removed
- `PUT /v1/device/monitor/notices/{notice}` and the field `notices` of the section `monitor` of `GET /v1/device/state`: the notices of monitors go only through the routes above.
- A runner older than this change no longer hands the notices of monitors; they wait, never dropped (rule E-66), until its device runs the new runner.
