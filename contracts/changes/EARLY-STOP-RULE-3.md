# EARLY-STOP-RULE-3 – version 3 of the early-stop rule

ADR-027 section 3 (additive: every message that was valid stays valid).
Pull request #2335, the follow-up to #2310 (the findings of the first review of its merged head); decision: [ADR-2194](../../docs/platform/adr/2194-sessions-work-their-task-through-to-the-end.md), section "Amendment of 2026-12-23 (#2335)"; the switch `work_through` of `src/agent_hub/features.json`.
It extends `EARLY-STOP.md` and `EARLY-STOP-TURN.md`; everything they say holds unless this record changes it.

## The rule, version 3
- `agent_hub.earlystop.rule.VERSION` is 3 and `VERSIONS` holds 1, 2 and 3: a report of a guest that still holds version 1 or 2 is stored as before.
- The pattern `only` reads "erklären" only in its imperative forms, and coordination with "oder", "aber", "or" and "but" as with "und" and "and" (ADR-2194, "Early stop" decision 7).
- The answer of `GET /v1/device/early-stop-rule` and the `early_stop_rule` of `POST /v1/sessions` carry the new patterns (`fixtures/api/device-early-stop-rule.response/valid/rule.json`, `fixtures/guest/sessions-create.request/valid/early-stop-rule.json`).
- The form of the rule (`device-early-stop-rule.response.json`, `guest/objects.json#/$defs/early_stop_rule`) is unchanged.

## Runner version and guest
- No raise file: the runner's code does not change; it fetches the rule of the version the device state names, as for version 2.
- No guest change: no part of the guest's contracts changes, and the guest applies whichever rule its start carried.

## Compatibility
- Runner of an earlier release, new hub: every runner that applies the rule (#2194 or later) fetches version 3 once the device state names it and hands it to the main sessions it starts from then on; a session started with version 1 or 2 keeps it until its next start, and its reports are stored.
- New hub, old guest: unchanged, the runner sends the rule only to a guest with `WORK-THROUGH`.
- Switch off: no rule is handed, no case is reported, decided or listed - the behaviour before the change.
