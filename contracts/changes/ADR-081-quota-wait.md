# ADR-081 §5 (a wait for model quota is no running task, 2026-12-01) – contract changes

ADR-027 section 3 (defect fix; the reason moves between categories).
Decision of the owner, 2026-12-01: "es gibt
keine knappheit, wenn es irgendwo zu überlastungen kommt dann ist es ein bug" – no session waits on a used-up
subscription while one it may use is usable; when none is, the task says why and until when, and is not shown as
running.

## `enums/attention.json`
`quota_wait` moves from `working` to `blocked` (appended).
The record carries `ref_kind: session` and the main
session's ID like the other `blocked` records, and still `wait_until`.
The start page counts the task under "No agent"
(stuck), no longer under "Running"; it is an occasion of `blocked`, so the task's owner gets one notification per
wait.
A client of an older release shows the reason in `blocked` with the generic text of that category.

## `api/objects.json`
`attention_row.wait_until`: unchanged form; it is on `blocked/quota_wait` and `needs_decision/quota_choice`.
