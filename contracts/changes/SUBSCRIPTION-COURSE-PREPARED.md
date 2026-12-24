# SUBSCRIPTION-COURSE-PREPARED: the course of "net free" is prepared, the summary reads it

At 200 subscriptions over 90 days the course of `GET /v1/me/subscriptions/summary` took 2.5 to 3.5 s per request (ADR-1191, call inventory V11).
The hub's job `subscriptions.prepare_courses` now keeps each record's and token file's part of the course per step, and the request computes the lines from these parts.

## Summary answer

- `api/subscriptions-summary.response.json`, `history` of `general` and `fable`: the optional `prepared_at` (a time), the oldest preparation of the parts the course used.
  The course's figures are those of then: a step after it has no value yet.
  A course that used no part (none of the caller's subscriptions has a sample) has the time of the job's last pass that prepared every subscription and token file with samples.
  Absent from older hubs, and absent while the course used no part and the job has not yet prepared every record and token file with samples once (right after the release);
  until then a token file has no value (its line counts it as without a sample), and an own record without its part is computed by the request; the course is never null for a request with a span.
- Prepared are the parts of token files and of the caller's own records that never had a sample of another owner (option 3 of #2028); the course of every other row is computed by the request from its samples exactly as before, by the same rules:
  a subscription of another owner (also the organization's login of a further program), a record of the caller with a sample of a former owner, and a record named like a token file (`names`, which takes the file's samples where it has none of its own).
  So a request whose rows are of those kinds still reads their samples, as before #2028 (call inventory V11 and F-PR2028 name the cost, an open violation of 100 ms).
- A prepared part equals the one the request computed before from every sample at the time of its preparation, except in the one case below; `subscriptions.prune_history` may since have removed samples it was computed from.
  The stored value of a step depends only on the samples and the record, never on the run of the job, the window or the start of the period.
  An own record's part counts the samples stored under the caller, as the request read the caller's own samples before; a record that gets a sample of another owner loses its part at the next pass and is computed by the request from then on, until a pass finds no such sample left.
  A last step that the span's end cuts (an end that is no whole number of steps after `since`, as the default end now gives) is computed from the samples before the end for every row, never taken from a part that holds the whole step.
  The number of steps counts the span in milliseconds, as the chart counts its times.
  Decided change (the orchestrator's decision on Review 1 of #2028 at faa8b03b): a token file has one rule before a time, before the span as inside it - the newest sample a device that lists the file now read, of any age, else, when none of them ever read it, the newest sample.
  Before, the request took before the span per device its newest sample, read or not, and a read one of those across devices,
  while inside the span a step and every later step preferred a read sample; so a device's read sample followed by an unread one (a device after a restart until its next read) counted when the pair lay inside the span and not when it lay just before it, and the same step showed different values for different starts of the span.
  In that case the course now shows the read value (in the review's scene 45.0 where the request computed 30.0); the token file's course no longer depends on where the span starts.
  The request applies this rule to the token files it shows; a record named like a token file takes the file's samples by the rule of before, as all of its course.
  A token file's part is computed in pieces, each starting with its sample before the piece by that rule, so the pieces give the course of the samples read at once.
  A token file's part follows the devices that list the file now: when a device drops or adds the file, or an organization is granted or no longer granted, the next pass computes the file's part again over its whole window.
  When a record changes its owner, the next pass computes its owner's part again the same way; until then the request computes the record from its samples.
  A part a pass did not compute (a token file's part while its user was no operator) is computed again over its whole window by the next pass that computes it, so it takes the samples stored meanwhile; until then the token file has no figure in the course.
  A change of the rule the parts are computed by does the same for every series: each part names the version of the rule (`agent_hub.subscriptions.courses.RULE`), a change raises it, and the next passes compute every series again from the samples; until then an own record is computed by the request and a token file has no part of the old rule.
  A sample counts in its step while the transaction that stores it commits less than 600 s after it began (the job reads back that far, and the hub keeps its transactions short).
- A span whose `step` is none of 300, 1800, 7200 and 21600 seconds is `400 request_invalid` with the pointer `/step`, one whose `since` is not on the step's grid (a multiple of the step since the epoch) is `400 request_invalid` with the pointer `/since`: the hub prepares no course for them.
- A span whose `since` lies before the prepared window of its step is `400 request_invalid` with the pointer `/since` as well.
  The window is the longest range of the step (24 hours, 7, 30 and 90 days) and two steps before it, ending with the step that holds the hub's now; so a span longer than that range, or one that ended in the past beyond it, is refused (before, the hub computed it from the samples).
  The web and the agent tool ask only spans inside it: the web from the range and its lead step, the tool from the range, both ending with the step that holds their now (the second step covers a clock up to a step behind the hub's).

## Agent tool

- `agent-platform subscriptions history` names `prepared_at` of the course, and `course: not_prepared` with no line for a course without `prepared_at` whose every value is null (the hub's answer before the first pass) or for a null course; before, a null course was the refusal `response_invalid`.

## Data

- Hub migration `20261222130258_subscription_course`: `hub.subscription_course_series` (one row per record or token file and step, replaced by the next pass; derived from the samples, in no export), `hub.subscription_course_pass` (the job's position), and `stored_at` of `hub.subscription_sample` and `hub.operator_sample` (when a sample was stored; the existing rows read `-infinity`).
  A record has a row per step for its owner (`r:`, the owner's samples) while it has no sample of another owner; a token file has a row per step for each operator shown it (`f:`).
  Each row keeps its scope (`scope`): the version of the rule and the record's owner, or a token file's fingerprint of the organizations and devices that list the file.
  Every pass rewrites every row: the table leaves half of each page free (`fillfactor` 50), so a row's next version stays on its page and the former ones are removed without a vacuum; autovacuum vacuums the table and its TOAST table after 10,000 updated rows.
- Hub migration `20261223001407_subscription_course_indexes` builds the indexes of `stored_at` and the index (`credential_id`, `owner_id`, `bucket`) of `hub.subscription_sample` (`subscription_sample_owner_bucket`, the owner's newest sample of a record before a piece of the job) concurrently, outside a transaction, so writers of samples are not blocked while they are built.
  It also builds the index (`label`, `device_id`, `bucket`) of the token-file samples a device read (`operator_sample_read`).
  A record that got a sample of another owner keeps a row per step without a step and with the scope `foreign`, which no request reads; the request computes the record from its samples, and the next pass after it has no such sample left (a transfer back, a pruned sample) computes its part again, also without a new sample.
- Hub migration `20261223042341_sample_insert_vacuum` lets autovacuum vacuum `hub.subscription_sample` after 10,000 and `hub.operator_sample` after 1,000 inserted rows instead of a fifth of the table (storage parameters only, no rewrite).
  The job's pieces do not depend on it: a statement probes one row of the samples per record and step, at most 200 records times steps, or two rows per token file, device and step, at most 100 such triples (200 rows; a file that more devices list is read in parts of its devices, merged as one statement chooses), also on tables never vacuumed.
