# ADR-818 sections 3, 4 and 6, amendment 2026-12-31 – contract changes (the sessions share a subscription's figure)

ADR-027 section 3 (no change of form; the meanings that change are named below).
Decision: `docs/platform/adr/818-the-hub-chooses-the-subscription-of-a-session.md`, section 6, the amendment of 2026-12-31.

## Meanings that change (no change of form)
- The access order of a session (`sessions[].access` of `GET /v1/device/state`, `child_access` of a registration answer): among the free subscriptions a session may use the order names the one with the highest rank.
  The rank is the product of the share left of its 5-hour window and of its week, divided by one plus the sessions placed there that its reading does not show yet; before, those sessions only broke a tie.
  One with less than 10 % left of either window comes after every other one.
- `subscriptions.decision` of `GET /v1/sessions/{session}`: `rank` of an eligible candidate is that rank; `free_percent` stays the product.
  `placements` also counts the sessions placed up to 15 minutes before the reading, and none whose order waits.
  `in_flight` is true again when the chosen one ranked first although another eligible one that is not close to its limit had the higher product.
- `access_observation` with `status` `429`: the hub decides again for the refused session right after the push, no longer with its next periodic review only.
