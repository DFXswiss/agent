# EARLY-STOP-RULE-4 – version 4 of the early-stop rule

ADR-027 section 3 (additive: every message that was valid stays valid).
Pull request #2454, the owner's order of 2026-12-24 on the German answer verbs in a request; decision: [ADR-2194](../../docs/platform/adr/2194-sessions-work-their-task-through-to-the-end.md), section "Amendment of 2026-12-24 (#2454)"; the switch `work_through` of `src/agent_hub/features.json`.
It extends `EARLY-STOP.md`, `EARLY-STOP-TURN.md` and `EARLY-STOP-RULE-3.md`; everything they say holds unless this record changes it.

## The rule, version 4
- `agent_hub.earlystop.rule.VERSION` is 4 and `VERSIONS` holds 1, 2, 3 and 4: a report of a guest that still holds version 1, 2 or 3 is stored as before.
- Version 3 came with #2335, which is merged, so a hub built from it may have sent version 3; changed patterns under that number would never reach a runner that holds it (`agent_runner.rules.early_stop.take`).
- The pattern `only` reads a German answer verb only in its verb forms wherever it reads `rule._DE_ANSWER`: in a request form "kannst/könntest/würdest/magst du" or "könnt ihr", in a German verb in the second person with "du" or "ihr", and at the opening of a part joined in an English request form.
  One construct builds the forms of every stem (`rule._de_verb`), and the imperatives of class (2) of "erklären" are built with it too (`rule._ERKLAEREN`); the forms and the limits are those of ADR-2194, "Early stop" decision 7.
- Differences in the direction of work: a noun, adjective, participle-adjective or compound that begins with one of the stems beschreib, sag, zeig, nenn, fass, empfehl, empfiehl, vorschlag, denk and bevorzug, or with prüf or schau before a word that begins with "ob", was read as an answer verb in those places and is work now.
  So "Kannst du den Vorschlag umsetzen?", "Kannst du den Denkfehler beheben?", "Kannst du die bevorzugte Variante umsetzen?", "Kannst du im Schaubild vermerken, ob der Build grün ist?" and "Übernimmst du den Vorschlag?" are work.
  A form of "fass" without the particle "zusammen" is no answer verb any more: "Fasst du die alte Datei an?" is work, and so is a past form such as "sagte" in a request.
  At the opening of a part joined in an English request form the same holds, except that a word that begins with "prüf" asks for no work there in any case (`rule._NOT_WORK_WORD`, unchanged).
  The 40 characters between a verb and the word it needs later (`rule._DE_GAP`) are made of `rule._DE_UNJOINED`, so no "und", "sowie", "oder" or "aber" starts in them (Review 1 of #2454 at 4d73237, finding 1).
  In version 3 the gap of "prüf" or "schau" before "ob" could hold one, so "Kannst du den Build prüfen und schauen, ob er grün ist?" and "Prüfst du den Build und schaust, ob er grün ist?" were answer-only; they are work now.
  With the particle before the verb, "zusammenfassen" and "vorschlagen" count only in the infinitive (`rule._DE_JOINED`, Review 2 of #2454 at 614709c), because their other joined forms stand only at the end of a subordinate clause.
  "vorschlage" and "vorschlagt" were answer verbs in version 3 and are none now, so "Setzt ihr um, was ihr vorschlagt?" and "Kannst du den Fix so bauen, wie ich ihn vorschlage?" are work.
- Differences in the direction of answer-only: the infinitive "zusammenfassen" and the split forms of "vorschlagen" are answer verbs now.
  So "Kannst du mir die Änderungen zusammenfassen?" and "Schlägst du mir eine Lösung vor?" are answer-only; they were work before.
- Unchanged against version 3: "zusammenfasse", "zusammenfasst", "vorschlägst" and "vorschlägt" are no answer verbs, so "Kannst du umsetzen, was du vorschlägst?" and "Kannst du den Fix so bauen, wie es der Reviewer vorschlägt?" are work.
- Unchanged: "erklären" has the same forms in a request form as in version 3, and nothing outside the places above changes, so class (2) still opens only with "explain", "erklär", "erkläre", "erklärt", "erklären" and "tell me/us" or "sag mir/uns" before a question word.
- Limits, leaning to answer-only: a word with the letters of a verb form (a nominalised infinitive, the noun "Sage", the undeclined participles "bevorzugt" and "erklärt") reads as an answer verb.
  A verb form counts wherever it starts within 200 characters after the request words in their sentence, also in a clause of its own: "Kannst du den Test so reparieren, wie ich es beschreibe?" is answer-only.
  This holds for a finite form of a simple verb and for the plural "vorschlagen" or "zusammenfassen" at the end of a subordinate clause, which have the letters of a request's verb: "Kannst du umsetzen, was du beschreibst?" and "Kannst du den Fix so bauen, wie wir es vorschlagen?" are answer-only; telling them apart would need a new rule.
  A verb form before the request words does not count: "Wie ich es beschreibe, kannst du den Test reparieren?" is work.
- Limits, leaning to work: a particle further than 40 characters away or not directly before a punctuation mark of ".;:!?," or the end, a zu-infinitive ("vorzuschlagen") and a verb with another prefix ("nachschauen") are not recognised.
- The answer of `GET /v1/device/early-stop-rule` and the `early_stop_rule` of `POST /v1/sessions` carry the new patterns (`fixtures/api/device-early-stop-rule.response/valid/rule.json`, `fixtures/guest/sessions-create.request/valid/early-stop-rule.json`).
- The form of the rule (`device-early-stop-rule.response.json`, `guest/objects.json#/$defs/early_stop_rule`) is unchanged.

## Runner version and guest
- No raise file: the runner fetches the rule of the version the device state names, as for versions 2 and 3.
- No guest change: the form of the rule does not change, and the guest applies whichever rule its start carried.

## Compatibility
- Runner of an earlier release, new hub: every runner that applies the rule (#2194 or later) fetches version 4 once the device state names it and hands it to the main sessions it starts from then on; a session started with version 1, 2 or 3 keeps it until its next start, and its reports are stored.
- New hub, old guest: unchanged, the runner sends the rule only to a guest with `WORK-THROUGH`.
- Switch off: as `EARLY-STOP-RULE-3.md` says.
