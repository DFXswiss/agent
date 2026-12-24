# EARLY-STOP-RULE-3 – version 3 of the early-stop rule

ADR-027 section 3 (additive: every message that was valid stays valid).
Pull request #2335, the follow-up to #2310 (the findings of the first review of its merged head); decision: [ADR-2194](../../docs/platform/adr/2194-sessions-work-their-task-through-to-the-end.md), section "Amendment of 2026-12-23 (#2335)"; the switch `work_through` of `src/agent_hub/features.json`.
It extends `EARLY-STOP.md` and `EARLY-STOP-TURN.md`; everything they say holds unless this record changes it.

## The rule, version 3
- `agent_hub.earlystop.rule.VERSION` is 3 and `VERSIONS` holds 1, 2 and 3: a report of a guest that still holds version 1 or 2 is stored as before.
- The pattern `only` reads "erklären" only in its imperative forms, and coordination with "oder", "aber", "or" and "but" as with "und" and "and" (ADR-2194, "Early stop" decision 7).
- After Review 2 of #2310 (findings 4 to 8): a plan request counts only where the plan ends after the word "plan", also with an inflected verb and without a question mark; outside a request form an imperative that is not of class (2) or (4) opens work (`EARLY-STOP.md`, the limits named there).
- After Review 1 of #2335 (findings 1 to 3): "or" and "oder" join a clause as "and" and "und" do, an auxiliary ("do", "have", "hat") asks for no work only before a subject or a negation, and class (4) names exactly answer, explain, plan, review (also "analyze" and "prüfen") and read (`EARLY-STOP.md`).
- After Review 1 of #2335 at 5706a02 (finding 2): "only" opens a clause as "just" and "nur" do, so the verb after it decides ("explain the failure and only fix the test" is work, answer-only before).
- After Review 2 of #2335 (finding 6): before "nur" class (4) reads a German verb only in its imperative forms, and "nur einen Plan" only as a plan that ends there, none of them as the first part of a compound; "Erklärung nur im README ergänzen." and "Nur einen Plan-Validator bauen." are work, "Erkläre nur den Fehler." and "Nur einen Plan." stay answer-only.
  This is still version 3: no released hub has sent version 3, because it comes with this pull request, which is not merged.
- After Review 2 of #2335 at 217e299 (point 3): in a request form a German answer verb of "erklären" counts only in its verb forms, those of class (2) (`rule._ERKLAEREN`: erklär, erkläre, erklärt, erklären) and "erklärst".
  "Kannst du die Erklärung im README ergänzen?" and "Kannst du erklärende Kommentare im Parser ergänzen?" are work; they were answer-only before this point, a difference in the direction of work.
  A noun or adjective of the stem (Erklärung, Erklärungen, erklärbar, erklärend, erklärlich) and a compound of it never ask for an answer there.
  "Kannst du mir erklären, warum der Test fehlschlägt?" and "Erklärst du mir, warum der Build fehlschlägt?" stay answer-only.
  The English nouns and adjectives "explanation" and "explanatory" do not match the verb "explain" and were work already.
  The other German answer verb stems are unchanged: in a request form a word that begins with one of them, a noun, adjective or compound that opens with it, is still read as an answer verb, so "Kannst du den Vorschlag umsetzen?" is answer-only.
  A compound in which such a stem is not first is work: "Kannst du die Fehlerbeschreibung ergänzen?".
  The answer-only case is follow-up work by the owner's decision of 2026-12-24 (ADR-2194, "Early stop" decision 7); version 4 carries it out (`EARLY-STOP-RULE-4.md`).
  This is still version 3, for the reason above, and nothing pins a digest of the patterns.
- A work clause that follows a condition without punctuation - "and if needed fix it", "If so merge it", "und falls nötig behebe ihn" - is not recognised; this leans to answer-only.
- A work clause that opens with a preposition or a time word - "and after that fix it", "and for now revert the commit", "und nach dem Merge behebe es" - is not recognised; this leans to answer-only, as before version 3.
- Differences from the rule before #2310, in the direction of work: "make a plan validator", "why does the test fail? describe it." and "explain the failure and clarify the error message" were answer-only before #2310 and are work now.
  So are "explain the failure or fix it", "make a plan and then do it", "just describe the failure", "just summarize the changes" and "beschreibe nur den Fehler": only/just/nur with a verb outside class (4) is work.
  In the direction of answer-only the forms of decision 7 that #2310 and #2335 name ("would you mind making a plan?", "kannst du einen Plan machen."), and class (4) as documented: "nur lesen", "nur antworten" and "antworte nur" were work before #2310 and are answer-only now.
- The answer of `GET /v1/device/early-stop-rule` and the `early_stop_rule` of `POST /v1/sessions` carry the new patterns (`fixtures/api/device-early-stop-rule.response/valid/rule.json`, `fixtures/guest/sessions-create.request/valid/early-stop-rule.json`).
- The form of the rule (`device-early-stop-rule.response.json`, `guest/objects.json#/$defs/early_stop_rule`) is unchanged.

## Runner version and guest
- No raise file for the rule: the runner fetches the rule of the version the device state names, as for version 2 (the raise file `PR-2335.json` of the same pull request is for `WORK-THROUGH-HANDOVER.md`).
- No guest change for the rule: the form of the rule does not change, and the guest applies whichever rule its start carried.

## Compatibility
- Runner of an earlier release, new hub: every runner that applies the rule (#2194 or later) fetches version 3 once the device state names it and hands it to the main sessions it starts from then on; a session started with version 1 or 2 keeps it until its next start, and its reports are stored.
- New hub, old guest: unchanged, the runner sends the rule only to a guest with `WORK-THROUGH`.
- Switch off: no rule is handed to a session started from then on, and no case is decided or listed.
  A session that keeps a rule from an earlier start still reports its early stops until its next start, and the hub stores such a case while the switch is off (`EARLY-STOP.md`, section "Compatibility").
