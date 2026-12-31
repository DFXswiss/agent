# ADR-4570: Keep the figures a small view shows

Status: Accepted (2026-12-30), on the decision of that day of the person who ordered the menu bar app: the hub delivers the values, the app only shows them.

- [KONZEPT](../KONZEPT.md): [E-101](../KONZEPT.md#e-101), [E-87](../KONZEPT.md#e-87), [E-66](../KONZEPT.md#e-66)
- Deviates from DESIGN.md: no
- Summary: The hub computes the next releases, the distribution, the paused urgencies and the tokens of the day of each person in the background, stores them in one row and answers them in one more field of the summary.

(Numbered after its pull request, `adr/README.md`.)

## Context

- The menu bar app of #4509 shows four things the hub did not store in the form shown: the next five releases for all providers together, how many subscriptions stand in each tenth of the scale, which urgencies are paused and when `low` runs again, and the tokens of today with the average before.
- Its first version computed them on the Mac from the answers of the hub.
  E-101 allows no client to do that.
- What the hub had already: the preview per provider (`summary.preview`), the kept figure per organization (`hub.urgency_figure`), the open holds (`hub.urgency_hold`) and the tokens per hour and day (`hub.subscription_usage_*_day`).
  None of them is the shown value: the preview has a line per provider and no list of rises, and the figure per organization names no urgency.

## Decision

1. **One row per person, made by one job.**
   `hub.subscription_overview` holds the four figures of every active human member of an organization.
   The job `subscriptions.overview` alone writes it: a pass every 10 s, at most 20 people per pass, each one again after 60 s, the interval in which the kept figures of the urgency rule change.
   Each person is computed in a transaction that locks nothing and stored in a short one of its own.
2. **One more field of an existing answer.**
   `GET /v1/me/subscriptions/summary` answers the row as `overview`: one read by the primary key in the transaction the answer has anyway.
   The web client and the agent tool use this route already, so there is no second one.
3. **The figures are defined in the module that owns each of them.**
   - Releases and distribution stand in `agent_hub.subscriptions.summary`, on the same outlook as the preview, over the rows of `workspace` with the switch "Fable" off.
     A rise is given with one decimal, rounded half up; one that rounds to zero is no release of its own and counts with the next one.
     A subscription that does not recover without an action stays in the mean, unlike in a line of the preview, so that the share after a release is the headline a reader sees then.
   - Urgencies come from the kept figures and the open holds: paused are those whose threshold (`urgency.rule.THRESHOLDS`) the lowest deciding figure is below, and those of the tasks held now in the workgroups the person reads.
     The figure of every program decides alike, held task or not ([E-100](../KONZEPT.md#e-100)).
     The figure with the switch "Fable" on decides only while such a task is held by it, because the row counts with the switch off; for a task of an admin's private organization it is the figure of the organization that judges it ([ADR-1907](1907-an-admins-private-organization-uses-the-organizations-accesses.md)).
     The figure of such a private organization itself decides only where a subscription of that program is released for it: its other tasks run on the subscriptions of the organizations that serve it and are judged by their figures.
     When `low` runs again comes from the rows behind the figures below its threshold: the latest of their times, because until then `low` waits somewhere, and none while one of them does not get there within seven days.
   - Tokens come from the stored sums per hour (`agent_hub.subscriptions.hours`), for a day of `Europe/Zurich`, the zone the hub counts its days in for bookings and nightly runs.
     The answer names the zone and the day, so that a client names no other one.
4. **No old and no foreign figure.**
   The row is answered only while it is younger than five minutes and the person's organizations are those it was made for.
   Otherwise the field is absent, as from an older hub, and a client leaves these figures out.
   A subscription whose release is withdrawn stays in the sums until the next pass over the person, usually within about 70 s and never longer than five minutes.
   That is accepted: the row holds sums only, it names no subscription, owner or session, and the person saw the same subscription until the moment before.

## Consequences

- A shown figure is up to about 70 s old while the job keeps up; `at` says when it was computed.
- The 10 s begin when a pass has ended.
  A person took about 26 ms with 120 subscriptions and eight days of use (`test_subscription_overview_timing.py`, 2026-12-30), so a pass over 20 people takes about 1.6 s with its pauses, and about 100 people are computed a minute.
  Above that number of members a row is renewed less often, and above about 500 it would pass the five minutes; the constants then have to grow with the measured time of a person.
- The summary itself is still computed when a request asks for it, a deviation from E-101 from before this change that it neither adds to nor repairs.
- The table is derived: no export carries it, and the job's first passes fill it.

## Alternatives considered

- **Compute the figures with the request**, beside the others of the summary: E-101 forbids it for new values.
- **Write the row when a reading, a use or a hold changes**: a release passes, a day ends and a figure grows old without any change, so a clock is needed anyway, and the events would add a write to the calls of the devices.
- **A route of its own**: a second read of the same subject for the same client.
- **Store only the inputs in one place and let the client add them**: the client would compute again.
