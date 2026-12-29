# More windows of one subscription than one report names

An answer names every window of a subscription that stands, so these lists have no `maxItems` any more:

- `api/objects.json` `subscription_reading`, `shared_subscription_reading` and `own_quota`: `windows` (100 before, the first two 16 before that)
- `api/me-quotas.response.json`: `quotas` (100 before)
- `api/org-quotas.response.json`: `own.windows` (100 before)
- `api/subscriptions-summary.response.json` `subscription`: `factors` (66 before) and `uncounted` (64 before)
- `api/subscriptions-summary.response.json` `preview`, for `preview` and `ahead` alike: `x` and the `values` of each line (4200 before)

The points of a preview are now, its end and every moment between them at which a line changes.
Every reset of a counted window can be such a moment, so no number bounds them either: 400 subscriptions with 12 weeks of Fable each, which all reset at another time, give 4802.

One `quota` item of a device names at most 16 windows (`outbox/objects.json`, unchanged), and a runner cuts the rest.
A report with 16 windows is therefore no complete reading: a window an earlier report named and this one does not stays.
So the windows that stand can be more than the ones of one report, and no number bounds them: eight cut reports, each with 14 other model weeks beside the 5 hours and the week, leave 114.

`used_percent` of a window is the shortest number of the same single-precision value, wherever the reading is kept: 33.3 stays 33.3, and 99.999999 is 100.
