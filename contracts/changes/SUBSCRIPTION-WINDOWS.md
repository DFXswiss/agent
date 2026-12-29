# More windows of one subscription than one report names

- `api/objects.json` `subscription_reading` and `shared_subscription_reading`: `windows` has up to 100 entries instead of 16, as `own_quota` has.

One `quota` item of a device names at most 16 windows (`outbox/objects.json`, unchanged), and a runner cuts the rest.
A report with 16 windows is therefore no complete reading: a window an earlier report named and this one does not stays.
So the windows that stand can be more than the ones of one report.
