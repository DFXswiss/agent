# Design acceptance of work package WM-18: the navigation, the header search and "Create"

The pictures of rule 8 of [work-management-work-packages.md](../../work-management-work-packages.md) for work package
WM-18 ([ADR-906](../../adr/906-work-management.md) section 10, "Sidebar", "Top bar", "Create from everywhere",
"Phone", "Accessibility", "Calm pages without an allow-list entry", "One place per view"; section 2; the specification is
[06-web.md section 12.1a](../../spec/06-web.md#121a-the-navigation-of-work-management-wm-18-adr-906-2-10)).
A record of its time: the pictures show the web client as pull request #1835 built it and are not kept up to date
afterwards.

**How they were made.**
By `web/e2e/work-navigation.spec.ts` with `DESIGN_ACCEPTANCE=<this directory>`, with Playwright (Chromium) in a work VM
against the hub test server of the end-to-end suite (a real hub with a real PostgreSQL, work management switched on) and
the data its tests create through the hub's routes (`web/e2e/helpers/work.ts`, `seedWork`): the topic "Payments" with
the key prefix PAY, an epic PAY-1 "Payments revamp" with the story PAY-2 "Checkout page" and its sub-tasks, a bug, a
task of an own type and a task without a topic.
The device's colour scheme was set to light or dark.
Desktop: 1280 × 720 CSS px; phone: the suite's profile Pixel 7.
Each picture is the viewport with the named part in it.

**File names**: `<number>-<screen>-<light|dark>-<desktop|phone>.png`.

**The pictures and what each shows (ADR-906 section 10 unless named otherwise).**

- `01-topics` - the list of topics `/o/:org/topics`, a page of the category "Tasks": each topic by its name with its key
  prefix, the sub-navigation of the category with "Topics" current; on the desktop the sidebar's section "Topics"
  below the workgroups ("Sidebar": "the topic ... in the category of the tasks"; "One place per view").
- `02-topics-all` - the full list of topics in the sub-page shell with its search ("Calm pages without an allow-list
  entry": a bounded beginning, the full list on its own sub-page).
  Retaken when the full list came to order by name or by key prefix ("Sort by").
- `03-topic-summary` - the shell of the topic "Payments" with its summary: the name, the key prefix PAY and the way to
  the topic's tasks; on the desktop the open topic in the sidebar with its views as a further level, on the phone the
  views as the page bar above the view ("Sidebar": "below an open topic its views ... as a further level ... on a phone
  the views are the page bar of the category").
- `04-search-key` - the header search with the key `pay-2` typed in lower case: the one option, the task PAY-2 by its
  key and title, found through the hub; on the phone the search is the dialog the icon button opens ("Top bar": "a
  search, which takes a key, a title or a query"; section 2, "Keys everywhere"; "Phone": "dialogs become sheets").
- `05-search-title` - the search with a title: the way to the title search of the task overview, the one place that
  searches titles ("The header search jumps to a task from anywhere; the title search of the task overview ... stays").
  Retaken when the search's status line came to name one result in the singular ("1 result").
- `06-create-form` - "Create" from the topic's page: the one capture form in the dialog, the topic preset, the new
  fields type and parent ("Create from everywhere opens the one existing capture form, extended by the new fields and
  preset from where the person is").
- `07-create-parent` - the parent picker of the form, found by the key PAY-1: only tasks one level above the chosen
  type in the chosen workgroup (section 2, "Hierarchy in three levels").
- `08-create-done` - the captured task said in the dialog with its link, the focus on it, and "Create another"
  ("Accessibility": "focus is visible").
- `09-create-subtask` - a sub-task: the parent is required, the topic is the parent's and cannot change (section 2: "a
  sub-task always has a parent ... a sub-task always has its parent's topic").

The dialog of "Create" opened again after it went (the person went to another organization and came back) while its
capture was still on its way, by the test `"Create" keeps a capture whose dialog went` (requests held in the browser
until the test answers them; section 10, item 9, the state machine of the draft):

- `10-create-sending` - the capture is still being sent: no form, no retry, no "Start a new task", only "Close".
- `11-create-writing` - the task is captured and its type is still being written.
- `12-create-captured` - every write is in: a blank form below how the last capture ended, with the link to its task.
- `13-create-resume` - the answer was lost: the request is offered to finish as the same task, or "Start a new task".
- `14-create-refused` - the hub refused the capture: said with its reason above a blank form, nothing kept.
