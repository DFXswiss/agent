# Design acceptance of work package WM-15a: the automation rules in the web client

The pictures of rule 8 of [work-management-work-packages.md](../../work-management-work-packages.md) for work package
WM-15a ([ADR-906](../../adr/906-work-management.md) section 8, "Automation rules"; section 10, "Navigation and visual
design"; the specification is [06-web.md section 12.1g](../../spec/06-web.md)).
A record of its time: the pictures show the web client as pull request #2241 built it and are not kept up to date
afterwards.

**How they were made.**
By `web/e2e/automation.spec.ts` with `DESIGN_ACCEPTANCE=<this directory>`, with Playwright (Chromium) in a work VM
against the hub test server of the end-to-end suite (a real hub with a real PostgreSQL 16 serving the built web client,
work management switched on, its jobs running, one worker) and the data its test creates through the hub's routes: the
topic `Payments`, the ready rule "Sub-tasks done, parent done" saved through the page, and a story `Ship the invoice`
with a sub-task whose completion let the hub's job `automation.rules` run the rule and move the story to done.
The device's colour scheme was set to light or dark.
Desktop: 1280 × 720 CSS px; phone: the suite's profile Pixel 7.
The spec checks the state each picture shows before it is taken (the list read, the dialog open with its fields, the
run listed, the name typed, the full lists read, the archive in the menu's destructive group and the whole menu inside
the viewport).
Every picture's page passed the suite's checks first: no axe violation in both themes, no layout problem, no sideways
scroll; the organization's page, the rule's page, the topic's view and both full lists also passed the calm-page check
(C2, C3, C7, C8, C9, C12).
All 32 were taken again at head 349a4da5 of #2241, after the switch of a rule was dropped (it follows with the version
of a rule, #2277), a long description was bounded to its preview, the hub's total of the runs was named, a full list
that cannot be read consistently was said as such and a new rule's save after a lost answer was held; the 14 pictures
whose screen changed were replaced (03, 04, 08 and 05 on the desktop), the other 18 came out byte for byte as before.
The description of the spec's rule is one short line and its rule has one run, so the pictures show the description as
it is and no link to the full list of the runs; the held "New rule" dialog and the list that could not be read
consistently are states of a pictured dialog and of the shared read state, which the unit tests show, not screens of
their own.
The banner "The status of task #1 Ship the invoice changed" of pictures 03 and 04 is the platform's own notification of
the story the rule moved, not a part of this package.

**File names**: `<number>-<screen>-<light|dark>-<desktop|phone>.png`.

**The pictures and what each shows (ADR-906 section 10 unless named otherwise).**

- `01-automation` - the page "Automation" of the category "Organization", its tab after "Issue types" and
  "Resolutions" ("Sidebar": the organization's configuration in the same tree), right after a rule was saved: the line
  that says so, the rule as a row with its name as the link to its page, what it applies to and its state, and the
  link to the full list with the archived rules ("Calm pages": at most ten rows).
  The figures switched on and off stand above the rules exactly as the hub's answer names them (`figures`, #2323), and
  the page computes none itself (invariant 7); the hub these pictures were taken with named none, so they show no
  figure.
- `02-new-rule` - "New rule" in the one dialog of the client, centred on the desktop and a sheet on the phone ("dialogs
  become sheets"): the three ready rules of section 8 as a choice, each with its name and a sentence of what it does,
  the name taken from the chosen ready rule, the description typed, "Switch the rule on at once" and the sentence that
  the rule acts with the person's rights (section 8, "A rule acts with the rights of the person who last saved it").
- `03-rule` - the page of the rule, scrolled to its runs: the facts in words below the name and description - what it
  applies to, its state, when, only if, then, who saved it last -, and the run on the story with its handle and title as
  the link, its outcome "Done" and its time (section 8, "Every run is recorded"); the sentence that what a rule does and
  whether it is switched on are changed with the agent tool for now; on the desktop an admin's actions at the head, the
  menu "More actions of the rule" alone, with no switch beside it, which the phone's picture has scrolled past (picture
  08 shows the menu opened).
- `04-rule-name` - "Name and description of the rule" in the one dialog, with the new name typed and the description
  kept.
- `05-runs-all` - the full list of the rule's runs on the tasks of the workgroup in the sub-page shell with its search,
  the number of entries, the order and "Back to the rule" ("One place per view"; "Calm pages").
- `06-topic-automation` - the view "Automation" of the topic `Payments` in the topic's page bar and the sidebar's tree
  of the topic ("Topic views"): the rule of the whole organization, which acts on the topic's tasks too.
- `07-automation-all` - the full list of the organization's rules after the rule was archived: the row says "Archived",
  in the sub-page shell with its search and "Back to the automation" ("Tokens, light and dark").
- `08-rule-actions` - the rule's actions with their menu opened (calm pages C13, ADR-796): no action beside the menu,
  "Name and description" in it, and "Archive" alone below the divider, in red, as its destructive group; on the phone
  the menu opens from the end of the head's actions and stays inside the viewport.
