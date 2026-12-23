# PULL-RECORDS-REVIEW-ENDED – the hub names an ended review comment

The concept is [pull request records](../../docs/platform/pull-request-records.md), section "When the comments end".

ADR-027 section 2 (additive, behind a device feature).
While the switch `records_decide` is on, check H3b refuses a review comment of a pull request whose review the record decides with `params_invalid`.
The hub refuses a merge signal of the wrong shape (`agent_hub.operations.reviews.shaped`, ADR-2294) and a registration without facts with the same code and the same facts, in either state of the switch.
The runner therefore names the record only when the hub says so, and never guesses it from the code and the facts (#2376 took the guess out).

## Added

- Contract: `api/device-operations.response.json`, the branch of a refusal
  - Added: `review_ended: true`, only for a `github.comment` or `web.request` that check H3b refused because the review record decides, also on a repetition.
  - Only to a device whose runner announced the feature `review.ended`: the parser of an older runner refuses every field it does not know.
- Contract: `audit/operation.rejected.json`
  - Added: the optional detail `review_ended: true`, from which a repetition of the registration answers the same.
- Device feature: `review.ended` (`agent_runner.sync.ws.FEATURES`, `agent_hub.device.features.REVIEW_ENDED`): the runner reads `review_ended` of a registration answer.

## Hub

- Check H3b (`agent_hub.operations.register._type_refusal`) names its end of the comment as `reviews.ENDED` inside the registration; the answer and the audit row carry the code `params_invalid` as before, and the flag beside it.
- No new statement: the decision is the one lookup of `reviews.ended` it was before, and the repetition reads the flag with the audit row it reads anyway (`REPLAY_AUDIT`).

## Runner

- `register.Decision.review_ended` from the answer; `pipeline._refusal` names `failures.REVIEW_ENDED`, the sentence that names `review.verdict`, only on that flag, for `github.comment` and `web.request` alike.
- Without the flag every such refusal keeps the neutral reason of its code (`failures.hub_reason`).

## Fixtures

- `api/device-operations.response/valid/review-ended.json` and `invalid/review-ended-false.json`.
- `audit/operation.rejected/valid/review-ended.json`.

## Compatibility

- An older runner with this hub: it announces no `review.ended`, so the hub names no flag and the runner keeps the neutral reason.
- This runner with an older hub: the hub names no flag, so the runner keeps the neutral reason.
- With the switch `records_decide` off nothing changes in any order of release; no environment has it on before the one activation.
