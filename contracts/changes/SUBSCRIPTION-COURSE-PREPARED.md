# SUBSCRIPTION-COURSE-PREPARED: the course of "net free" is prepared, the summary reads it

At 200 subscriptions over 90 days the course of `GET /v1/me/subscriptions/summary` took 2.5 to 3.5 s per request (ADR-1191, call inventory V11).
The hub's job `subscriptions.prepare_courses` now keeps each record's and token file's part of the course per step, and the request computes the lines from these parts.

## Summary answer

- `api/subscriptions-summary.response.json`, `history` of `general` and `fable`: the optional `prepared_at` (a time), the oldest preparation of the parts the course used.
  The course's figures are those of then: a step after it has no value yet.
  A course that used no part (none of the caller's subscriptions has a sample) has the time of the job's last pass that prepared every subscription and token file with samples.
  Absent from older hubs, and absent until the job has prepared every subscription and token file with samples once (right after the release): the course is then still an object with its steps, and every value is null, also where a first pass that ran out of its budget prepared some parts already; it is never null for a request with a span.
- The course equals the one the request computed before from every sample at the time of its preparation, except in the four cases below; `subscriptions.prune_history` may since have removed samples it was computed from.
  The stored value of a step depends only on the samples and the record, never on the run of the job, the window or the start of the period; each case below is a place where the request's value depended on where its span started.
  A record of the caller counts only the samples stored under the caller, as the request read the caller's own samples before.
  Decided change (the orchestrator's decision on Review 2 of #2028 at 9ebf9517): a former owner's samples never count for a record of the caller, neither before the span nor inside it.
  Before, a former owner's sample counted when it was the newest before the request's span and not when it lay inside it, so the same step showed different values in the ranges of 1 hour and 24 hours.
  Such a record's course (one that came back from another owner) now shows no use of the former owner where the request showed it just before the period; its steps before the caller's first own sample have no value.
  Corrected bug: a record the caller transferred away and that is shared back to the caller counts each of its samples once, in time order.
  Before, the request put the caller's own samples of it and all its shared samples into one list, out of time order and with duplicates, which it searched as if sorted, so a figure could come from the wrong sample.
  A subscription of another owner counts every sample of the record, also one stored while the record had a former owner, as the request read it before; so does the organization's login of a further program, for the admin who moved it there and for every other member.
  Decided change (the same decision): such a subscription counts as its newest sample before the span that of any kind of login, as inside the span.
  Before, only a login of the first program had one, so the organization's login of the second program counted a sample inside the span and not one just before it; its course now shows that sample's value from the period's first step.
  Decided change (the orchestrator's decision on Review 1 of #2028 at faa8b03b): a token file has one rule before a time, before the span as inside it - the newest sample a device that lists the file now read, of any age, else, when none of them ever read it, the newest sample.
  Before, the request took before the span per device its newest sample, read or not, and a read one of those across devices,
  while inside the span a step and every later step preferred a read sample; so a device's read sample followed by an unread one (a device after a restart until its next read) counted when the pair lay inside the span and not when it lay just before it, and the same step showed different values for different starts of the span.
  In that case the course now shows the read value (in the review's scene 45.0 where the request computed 30.0); the course no longer depends on where the span starts.
  A token file's part is computed in pieces, each starting with its sample before the piece by that rule, so the pieces give the course of the samples read at once.
  A token file's part follows the devices that list the file now: when a device drops or adds the file, or an organization is granted or no longer granted, the next pass computes the file's part again over its whole window.
  When a record changes its owner, the next pass computes its owner's part again the same way, and when a record becomes shared, the next pass computes its part of every sample first.
  A part a pass did not compute (a record's part of every sample while the record was not shared, a token file's part while its user was no operator) is computed again over its whole window by the next pass that computes it, so it takes the samples stored meanwhile.
  Until then the request takes no part of the earlier scope: the row has no figure in the course.
  A change of the rule the parts are computed by does the same for every series: each part names the version of the rule (`agent_hub.subscriptions.courses.RULE`), a change raises it, and the next passes compute every series again from the samples; until then no row has a part of the old rule.
- The course is the one the request computed before, also for a record named like a token file (`names`): the request folds the file's part into the record's where the record has no sample of its own.
  A step after the last preparation of the record's own part (a part a pass left over its budget) has no value, never the file's: whether the record measured there is not known yet.
  The same holds for the step that held that preparation when the file's part is of a later pass: the record's part there was evaluated at its preparation, so it takes the file's part only in a step that ended by then (or of the same pass), never the record's state of then mixed with the file's later one.
  A sample counts in its step while the transaction that stores it commits less than 600 s after it began (the job reads back that far, and the hub keeps its transactions short).
- A span whose `step` is none of 300, 1800, 7200 and 21600 seconds is `400 request_invalid` with the pointer `/step`, one whose `since` is not on the step's grid (a multiple of the step since the epoch) is `400 request_invalid` with the pointer `/since`: the hub prepares no course for them.
- A span whose `since` lies before the prepared window of its step is `400 request_invalid` with the pointer `/since` as well.
  The window is the longest range of the step (24 hours, 7, 30 and 90 days) and two steps before it, ending with the step that holds the hub's now; so a span longer than that range, or one that ended in the past beyond it, is refused (before, the hub computed it from the samples).
  The web and the agent tool ask only spans inside it: the web from the range and its lead step, the tool from the range, both ending with the step that holds their now (the second step covers a clock up to a step behind the hub's).

## Agent tool

- `agent-platform subscriptions history` names `prepared_at` of the course, and `course: not_prepared` with no line for a course without `prepared_at` whose every value is null (the hub's answer before the first pass) or for a null course; before, a null course was the refusal `response_invalid`.

## Data

- Hub migration `20261222130258_subscription_course`: `hub.subscription_course_series` (one row per record or token file and step, replaced by the next pass; derived from the samples, in no export), `hub.subscription_course_pass` (the job's position), and `stored_at` of `hub.subscription_sample` and `hub.operator_sample` (when a sample was stored; the existing rows read `-infinity`).
  A record has a row per step for its owner (`r:`, the owner's samples) and, while it is shared, one for callers of other owners (`a:`, every sample).
  Shared are exactly the records another caller can be shown (`agent_hub.subscriptions.shared.SHAREABLE`, built of the conditions of the release statement and of the organizations' logins of a further program): a further subscription with a use (`hub.subscription_use`), and an organization's login of a further program's family, which every member sees as a subscription of the organization.
  Each row keeps its scope (`scope`): the version of the rule and the record's owner, `*` for every sample, or a token file's fingerprint of the organizations and devices that list the file.
  Every pass rewrites every row: the table leaves half of each page free (`fillfactor` 50), so a row's next version stays on its page and the former ones are removed without a vacuum; autovacuum vacuums the table and its TOAST table after 10,000 updated rows.
- Hub migration `20261223001407_subscription_course_indexes` builds the indexes of `stored_at` and the index (`credential_id`, `owner_id`, `bucket`) of `hub.subscription_sample` (`subscription_sample_owner_bucket`, the owner's newest sample of a record before a piece of the job) concurrently, outside a transaction, so writers of samples are not blocked while they are built.
  It also builds the index (`label`, `device_id`, `bucket`) of the token-file samples a device read (`operator_sample_read`).
- Hub migration `20261223042341_sample_insert_vacuum` lets autovacuum vacuum `hub.subscription_sample` after 10,000 and `hub.operator_sample` after 1,000 inserted rows instead of a fifth of the table (storage parameters only, no rewrite).
  The job's pieces do not depend on it: a statement probes one row of the samples per record and step, at most 200 records times steps, or two rows per token file, device and step, at most 100 such triples (200 rows; a file that more devices list is read in parts of its devices, merged as one statement chooses), also on tables never vacuumed.
