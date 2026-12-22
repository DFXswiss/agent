# SUBSCRIPTION-COURSE-PREPARED: the course of "net free" is prepared, the summary reads it

At 200 subscriptions over 90 days the course of `GET /v1/me/subscriptions/summary` took 2.5 to 3.5 s per request (ADR-1191, call inventory V11).
The hub's job `subscriptions.prepare_courses` now computes each user's course for the four steps of the web and stores it; the request reads it.

## Summary answer

- `api/subscriptions-summary.response.json`, `history` of `general` and `fable`: the optional `prepared_at` (a time), when the hub computed the course.
  Its figures are those of then: the step that held that time ends there, and a later step of the request is not in the answer (`until` says where the course ends).
  Absent from older hubs.
- The course holds the steps of the request's span on the grid of the prepared course (the grid that ends with the step holding the preparation's time).
- A span whose `step` is none of 300, 1800, 7200 and 21600 seconds is `400 request_invalid` with the pointer `/step`: the hub prepares no course for it.
  The web and the agent tool ask only these steps.
- While no course of the caller is prepared yet (a new user, right after the release) `history` is null.

## Data

- Hub migration `20261222130258_subscription_course`: `hub.subscription_course`, one row per user and step, replaced by the next pass of the job; derived from the samples, in no export.
