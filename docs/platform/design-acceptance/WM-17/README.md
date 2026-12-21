# Design acceptance of work package WM-17: watchers, notifications, mentions and time on the task page

The pictures of rule 8 of [work-management-work-packages.md](../../work-management-work-packages.md) for work package
WM-17 ([ADR-906](../../adr/906-work-management.md) section 9, "Watchers", "Notifications stay content-free",
"Mentions", "Time logging", "Estimates", and section 10, "The task page", "Tokens, light and dark", "Phone",
"Accessibility", "Calm pages without an allow-list entry", "One place per view"; the specification is
[06-web.md section 5.2e](../../spec/06-web.md#52e-the-tab-details-in-two-columns-work-management-wm-08-adr-906-1-2-10)).
A record of its time: the pictures show the web client as pull request #1838 built it and are not kept up to date
afterwards.

**How they were made.**
By `web/e2e/task-watchers-time.spec.ts` with `DESIGN_ACCEPTANCE=<this directory>`, with Playwright (Chromium) in a work
VM against the hub test server of the end-to-end suite (a real hub with a real PostgreSQL 16, work management switched
on), run as a user without root, with the data its tests create through the hub's routes (`web/e2e/helpers/work.ts`,
`seedTaskPage`: the bug "PAY-5 Login fails on Safari"), and for the mention a second person, Bob Member, who joined the
organization by invitation.
The device's colour scheme was set to light or dark.
Desktop: 1280 × 720 CSS px; phone: the suite's profile Pixel 7.
Each picture is the viewport with the named part in it.

**File names**: `<number>-<screen>-<light|dark>-<desktop|phone>.png`.

**The pictures and what each shows (ADR-906 section 10 unless named otherwise).**

- `01-watchers` - the section "Watchers" of the detail column: the creator watches from the start, the hub's count and
  the first watchers with their avatars, the button "Stop watching" (section 9, "Watchers"; "the detail column on the
  right"); on the phone below the content ("On a phone the columns stack").
- `02-watch-pending` - a change of watching on its way: the button keeps the state the hub holds, with the pending mark
  ("shows nothing the hub has not answered").
- `03-watch-refused` - the hub's refusal said in words beside the button, the focus on the button ("moves and refusals
  are announced").
- `04-watchers-full-list` - the full list of the watchers on its sub-page, each person with since when and why ("Calm
  pages without an allow-list entry", D-906-5; "One place per view").
- `05-estimates-form` - the estimates changed in place, typed in the reader's units (section 9, "Estimates": "Units are
  presentation").
- `06-log-form` - "Log time": how long, when, and a note that is sealed (section 9, "Time logging").
- `07-time-with-logs` - the estimates, the time logged and the newest work logs: a log corrected by a newer one and a
  voided one stay, struck through, their state in the calm state label and their start in the calm time label (relative, the exact time on demand), the
  correction with the note it started from, the focus on the voided row (section 9: "A log is never changed: a
  correction voids it and adds a new one"; "focus is visible").
- `08-worklogs-full-list` - the full list of the work logs on its sub-page, the same rows ("Calm pages without an
  allow-list entry").
- `09-failed-reads` - reads the hub did not answer said as failures with "Read again", never as "nothing there".
- `10-mention-picker` - "Mention a person" in the chat's prompt: the people who read the task's workgroup, the writer
  left out, searched by keyboard, the chosen one marked in both themes, the picker whole in the viewport of the phone
  (section 9, "Mentions"; "Phone": no page scrolls sideways).
- `11-mention-sent` - the prompt sent: the mention shown as `@Bob Member`, and the hub's answer "Mentioned: Bob
  Member." - what the hub took, not a claim that the person was notified.
- `12-notification` - the mentioned person's bell: the sentence the client composes from the content-free notification
  (section 9, "Notifications stay content-free").
- `13-preferences` - the section "Notifications of tasks" of the page "Preferences": one switch per preference key of
  the hub's registry, stored centrally (section 9: "A person's preferences per kind are stored centrally").
- `14-void-confirm` - "Void", chosen by keyboard as the last, red entry of the row's menu, asked in the shared
  confirmation dialog of destructive changes: what is voided, by whom and when, and that it cannot be undone (calm pages
  C13; "moves and refusals are announced").
- `15-add-watcher-closed` - the section "Watchers" of a writer in an organization of 13 people: the button "Add a
  watcher" only, nobody listed to choose on the landing view (calm pages C3/C6).
- `16-add-watcher-open` - the picker of a person opened on request by keyboard: the twelve people who read the task's
  workgroup (the writer left out), the first one focused, "Add" and "Cancel"; Escape and "Cancel" give the focus back
  to the button (section 9, "Watchers"; "focus is visible").

The pictures 01 to 14 show no picker of a person: the section "Watchers" there is the one of an organization whose
only person is the writer, so the change to "Add a watcher" (opened on request) leaves them as they were; 15 and 16
show it in an organization of 13 people.
