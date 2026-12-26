# Design acceptance of work package WM-15b: the rules on the task page

The pictures of rule 8 of [work-management-work-packages.md](../../work-management-work-packages.md) for work package WM-15b ([ADR-906](../../adr/906-work-management.md) section 8, "Automation rules"; section 10, "Navigation and visual design"; the specification is [06-web.md section 12.1i](../../spec/06-web.md)).
A record of its time: the pictures 04 and 05 show the web client as pull request #2577 built it, the pictures 01 to 03 as its follow-up #2628 left it, and none is kept up to date afterwards.

**How they were made.**
By a plain Playwright (Chromium) script in a work VM that drives the flow of `web/e2e/automation-task.spec.ts` step by step, because the test runner itself runs only in a test VM.
It ran against the hub test server of the end-to-end suite (a real hub with a real PostgreSQL 16 serving the built web client, work management switched on, its jobs running) with the data the spec creates through the hub's routes.
That data is the rules "Close finished stories" and "Offer an agent when work moves", an open task `Write the release notes` and a story `Ship the invoice` with a sub-task.
The task's page was open before any offer; moving the task to "in progress" let the hub's job `automation.rules` run the second rule, which offered an agent, and the section showed the offer without a reload (pictures 01 to 03).
The completion of the sub-task let the job run the first rule, move the story to done and so run the second rule on the story as well (pictures 04 and 05).
The device's colour scheme was set to light or dark.
Desktop: the profile Desktop Chrome (1280 × 720 CSS px); phone: the suite's profile Pixel 7.
The script waits for the state each picture shows before it is taken (the offer open, the runs listed, the offer dismissed, the full list read, the rule named in the history).
The checks of the pages - no axe violation in both themes, no layout problem, no sideways scroll, the full list calm (C2, C3, C7, C8, C9, C12) - are steps of `web/e2e/automation-task.spec.ts` and run with the end-to-end suite, not with this script.

**Why picture 02 came only with the follow-up.**
Pull request #2577 took its pictures on the story, which the first rule had moved to done; a task whose status becomes `completed` is closed (`agent_hub.tasks.fields`), and the hub offers no action on a closed task, so no `start_agent` (`agent_hub.sessions.rows.task_actions`).
Its reason "no device can take an agent" was wrong: the hub offers `start_agent` on every open task without a main session.
The follow-up takes the pictures 01 to 03 on the open task, where the hub offers the start, and keeps the story for the closed case, where only "Dismiss" is offered.
The submission of the start form, the check before it, a start in doubt and the refusals of the answer are covered by the unit tests of `web/tests/ui/task-page/automation.test.tsx`; the suite starts no agent.

**File names**: `<number>-<screen>-<light|dark>-<desktop|phone>.png`.

**The pictures and what each shows (ADR-906 section 10 unless named otherwise).**

- `01-task-automation` - the section "Automation" of the task's details, the last of the details' sections, after "Dates" ("One place per view": the rules of a task stand on the task, where its other facts are).
  It shows the open offer in one sentence with the rule's name and its time, to whom it is offered, and "Start an agent" and "Dismiss" as its two actions, in the same quiet button style as the other actions of the details, the start first since it is what the rule suggests.
  Below stand the newest runs of rules on the task, each with the rule's name as the link to the rule's page, its outcome in words, its step in a chain of rules and its time ("Calm pages": at most five runs, a link to the full list only when there are more; no figure the page computes itself).
- `02-offer-start` - the start form opened by "Start an agent", inside the section where the offer stands ("One place per view": the start happens where it was offered, no dialog over the page).
  It shows a sentence that the offer is answered as taken once the agent is started, the labelled prompt preset with the task's title, editable and with the focus in it, and "Start agent" and "Cancel" below it, as the task page's own start form, whose prompt and start it reuses.
  The prompt is sent only after the offer and the task were read again, so an offer answered meanwhile sends nothing.
- `03-offer-dismissed` - the same section after "Dismiss": the offer said in one sentence as dismissed, by whom and when, and no action left, since the hub takes one answer per offer (WM-14); the runs unchanged.
  The story's offer of the pictures 04 and 05, on a closed task, shows only "Dismiss" with the sentence that no agent can be started on the task now; it has no picture of its own.
- `04-rule-runs-all` - the full list of the runs of rules on the task in the sub-page shell with its search, the number of entries and "Back to the task" ("One place per view"; "Calm pages"; "Tokens, light and dark").
- `05-history-rule` - the task's history, where the change a rule made names the rule ("Rule “Close finished stories”") instead of an empty actor (section 8, "Every run is recorded"); the name comes from the organization's sealed rule names, and without work management the line stays as before.
