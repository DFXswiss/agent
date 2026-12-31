# ADR-796: Calm pages: every page opens with a compact overview, the full list only on request on its own sub-page

Status: Accepted (2026-12-08); amended 2026-12-11 by the owner for `/subscriptions` (section 8: the charts open at
the top, the list closed; C6, C2 and the row of section 5)
Amended 2026-12-14 by [ADR-1189](1189-start-page-net-free.md) (section 9): while the feature `start_net_free` is on, the start page of WP-1 is the start page of net free.
Amended 2026-12-15 by [ADR-1291](1291-device-capacity-on-the-start-page.md) (section 9): while the feature `start_device_capacity` is on, that start page also shows the device capacity, open (C6), and may be higher (C2).
The amendment of 2026-12-17 by [ADR-1516](1516-open-pull-request-overview-from-an-organization-setting.md) (section 4), which let the page `/o/:org/open-pulls` go without a summary (C14) and without "Show all" (C3) and be higher (C2), is withdrawn by the owner's decision of 2026-12-18: that page keeps every criterion like every other page.
Amended 2026-12-26 by [ADR-1189](1189-start-page-net-free.md) section 11 (sections 8 and 9): the two charts of the subscriptions stand one below the other at every width, on `/subscriptions` and on the start page, which may be higher for it (C2).
Amended 2026-12-19 by the owner's order of the open pull requests over time ([ADR-1516](1516-open-pull-request-overview-from-an-organization-setting.md) section 8; section 10): that page shows its chart open at the very top, above its summary (C6, C14); every other criterion stays.
Amended 2026-12-21 by the owner's order of one complete page ([ADR-1516](1516-open-pull-request-overview-from-an-organization-setting.md) section 9): while the feature `pulls_one_page` is on, `/o/:org/pulls` is the owner's exception to C6 and C14 and to the calm overview, the page that shows everything (`data-calm-page="full-list"`), and the workgroup pages lead there.
Amended 2026-12-26 by the owner's order of at most ten entries per list ([ADR-1516](1516-open-pull-request-overview-from-an-organization-setting.md) section 12; section 12 here): C3 holds for every page that shows anything else beside the list, C4 loads while scrolling, and `/o/:org/pulls` has no exception to C3 any more.
Amended 2026-12-26 for `/subscriptions` (section 13): the list of the subscriptions left the page; `/subscriptions/all` is its one place, as one windowed list.
Amended 2026-12-26 by the owner's order on explaining texts (the amendment at the end of the decision): a text that explains how something works stands behind an i symbol beside it, the new criterion C15.
Amended 2026-12-26 by the owner's order of the charts of the platform overview ([ADR-3035](3035-the-fleet-page-shows-one-state-and-one-load-figure.md) point 4; the amendment "the charts of the platform overview" at the end of the decision): the landing page `/platform/fleet` shows its two charts open at load (C6); every other criterion stays.
Amended 2026-12-28 by [ADR-3861](3861-start-page-overview-only.md) (section 9): the start page is an overview only, without an overview list (C14), and one period filter stands above its summary.
Amended 2026-12-31 by [ADR-4707](4707-period-of-the-start-page-in-the-header.md) (section 9): that period filter stands in the header, so the summary follows the head of the start page directly.

- [KONZEPT](../KONZEPT.md): [E-70](../KONZEPT.md#e-70)
- Deviates from DESIGN.md: no
- Summary: A page of the web client opens with a compact overview that answers its main question: at most six figures, then lists of at most ten items, within one and a half screens on a desktop and three on a phone.
  A full list exists only on request, on a sub-page with its own address, search, sort and discreet filters.
  Nothing is removed: details, IDs and commands move behind a disclosure, a sub-page or a copy control.
  Fifteen criteria (C1–C15) define it; shared building blocks in `web/src/ui/calm/` implement it; a guard in the volume suite enforces six of the criteria on every route (C2 not on `/subscriptions`, section 8), with an allow-list that only shrinks.
  Four pages are converted here, every other route is planned in eight work packages.

The owner, 2026-12-08 (quoted in [E-70](../KONZEPT.md#e-70)): "Jede Seite soll grundsätzlich, wenn man sie aufruft, nur
Daten zeigen, die leicht verständlich, übersichtlich, professionell dargestellt sind.
Alles, was nicht diesem Grundsatz
entspricht, wie zum Beispiel lange Listen, in denen man scrollen muss, sind als Bug zu bewerten. […] Alle
Informationen sollen enthalten bleiben. […] Nicht die Funktion ändern, nicht den Inhalt ändern, aber die Art, wie es
dargestellt wird, das muss ganz anders sein."
(Numbered after its pull request, `adr/README.md`.)

Amends [06-web.md](../spec/06-web.md) §12.4 (event times lose their milliseconds, lists show relative time) and adds
its §12.3c.
Section 7 lists every other text that still states the old time format.

## Context

Every route of the web client was reviewed on 2026-12-07 and looked at again in a browser on 2026-12-08: signed in as
an administrator of a large real organization, window 1470 × 923 CSS px, German, with the real data of that
organization.
The review asked two questions per page: is the content useful, and can a person take it in?
The content
was mostly right.
The presentation was not, on the central pages most of all.
What was measured:

- **Length.**
  In screen heights of 923 px: the platform's devices and VMs 68 (5 devices, 235 VMs, 15 groups open, no
  control on the page), "Who used how much" 52 (64 subscriptions, 27 tables with 308 rows), "Manage subscriptions" 19
  (17 821 px, 63 subscriptions), the pull requests 15, the monitoring entries without a device 13 (58 entries, most of
  their values a dash), the audit 11, "Account and security" 9 (8 397 px; "Sign out" at 8 284 px), a session 8.5, the
  task table 7, the home of the organization 5.8, the notifications 4.2, the workgroup settings 3.5 (57 input fields).
  Of the long pages only the task table and the audit had a search or a filter.
- **The list is not what the page opens with.**
  On the task table the first row began at 1 036 px, below the first
  screen, under 16 counters, five situation buttons and 11 select fields, three of which filter by nearly the same
  thing.
  On the tasks of a workgroup it began at 822 px, under a composer and eight select fields.
  The subscriptions
  stood below two charts.
  The pull requests began at 754 px, below a form.
- **Controls without order.**
  "Manage subscriptions" showed 380 buttons: six of equal rank per subscription, "Remove"
  directly beside the harmless ones.
  The pull requests showed 123.
- **Overflow.**
  On "Who used how much" each table was 1 073 px wide in a frame of 990 px, so its last columns were
  reachable only by scrolling that table sideways; the column of the session title was 113 px wide and one row 308 px
  high.
  Two elements of the task page reached beyond the right edge of the window.
- **Time with milliseconds.**
  Times of the form hours, minutes, seconds, comma, three digits stood on the
  notifications (there without a date), the orchestrator, the home, the task lists, the account, the invitations, the
  whiteboard, the model access, the credit and the audit; one line of a session's header ended in a full hour written
  with three zeros of milliseconds.
- **Raw states.**
  `running` and `pool` on the platform's devices and VMs, `active` beside "Online" on the monitoring,
  `stopped` on the entries without a device; operation types as check-box labels; audit actions as code.
- **IDs instead of names.**
  Shortened UUIDs with "private" between the names of organizations and the device ID under
  each device name on the platform's page; VM identifiers in the device list; 20 IDs within the first 7 000 characters
  of the audit; the usage per workgroup labelled with the workgroup's ID; a command line with the organization's ID
  written out.
- **Commands as the only way.**
  Registering a company GitHub account was a command line on a page without a single
  button; the remaining sessions of a subscription were reachable only through a named command of the agent tool; the
  build comparison of the security page is a paragraph of commands; a token hint named a command of another tool.
- **Mixed language.**
  Formal and informal address alternated within one page ("Deine Nutzer-ID" above "Ihr einziger
  Passkey") and within one flow (the invitation is formal, the pairing it leads to informal).
  One thing had several
  words (Task and Aufgabe, Session and Sitzung, Workgroup and Arbeitsgruppe, five words for a device), English words
  stood in German text ("Organization"), "ss" and "ß" alternated, and numbers used a decimal point in one place
  ("23.5%") and a comma in the next ("23,2 Mio."); plurals were written as "VM(s)".

The review ran at one window size; a phone width was not examined in a browser.
The three support pages were read
from the source only, because the account of the review is no support person.

The existing rules did not reach this.
[E-61](../KONZEPT.md#e-61) and
[06-web.md §12.3b](../spec/06-web.md#123b-one-presentation-per-piece-of-information) say where a view is (once, in one
place), not how much of it a page shows on arrival. §12.4 bounds what a list renders (`WindowedList`), so a page of
5 000 rows stays fast, but 200 rendered rows are still many screens. §12.4 also prescribed the milliseconds.

## Decision

### 1. The rule

1. A page opens with a compact, easily understood, professional overview.
2. A long list that needs scrolling on the page a person arrives at is a bug.
   The full list is shown only on request,
   on a sub-page of its own with its own address.
3. Nothing is removed.
   Every piece of information and every function stays reachable: behind a disclosure, on the
   sub-page, in a detail, or behind a copy control.
4. Filters are discreet: few visible, the rest behind one quiet control, the active ones visible.
5. Function and content do not change, only the presentation.

A **landing page** is what a route shows when it is opened without a request for more: the page of a navigation entry,
of a link or of a bookmark.
A **sub-page** is a route below a landing page that a person opens on purpose ("Show all
64"); it may be as long as its list.

**Relation to [E-61](../KONZEPT.md#e-61) (one place per view).**
The sub-page is the one place of the full list.
The
landing page shows a level of the same presentation: a total, and the first rows of the full list, at most ten, in the
page's main order.
A row of the overview is the row of the full list, with the same fields (a device with its state,
its VMs, its notice and CPU and memory as bars; a subscription of "Who used how much" with its bar, its reset and its
top three people); where the full list has levels of its own ("My subscriptions", ADR-091 §3) it is the line of one
item of them (name, state, "net free", reset). §12.3b already allows the levels of one presentation ("a total, a click
its items, a click an item's details"; a level summarises the level it opens): the overview is the beginning of the
list, not a second form of it, and the list in full – every row, with the search, the sort and the filters – exists
only on the sub-page.
No field is rendered twice on one page; what a row does not show stands in the item's detail or
on the item's own sub-page.
A sub-page is a route:
`web/tests/ui/one-place.test.tsx` gets it as the place of its list in the same change, as REVIEW.md asks for every new
view.
E-61 forbade its own clean-up to change the design; this rule is younger and asks for a different presentation.
The design language itself stays: colours, fonts, radii and the components of "DFX Work"
([06-web.md §12.3a](../spec/06-web.md#123a-visual-design-dfx-work)), the navigation tree of
[ADR-642](642-every-view-in-one-place.md) and [ADR-765](765-header-without-navigation.md).

**Nothing removed is checked, not assumed.**
The pull request that converts a page lists every piece of information
and every control the page had and the place each has afterwards.

### 2. The criteria

Each criterion is a rule a test or a reviewer can measure.
The guard of section 4 enforces C2 (not on `/subscriptions`, section 8 point 6), C3, C7, C8, C9 and C12;
the review enforces the others (REVIEW.md "Calm pages").
`REVIEW.md` is a file of the legacy side, so the check that the
platform work leaves legacy files alone names it as a file that may change (`ORDERED_RULE_FILES` in
`tests/platform/test_legacy_untouched.py`).

- **C1 – Two sizes.**
  Every criterion holds at a desktop viewport of 1470 × 923 and a phone viewport of 390 × 844 CSS
  px.
  *Reason:* 1470 × 923 is the window the review measured in, so before and after compare; 390 × 844 is a common
  phone.
  Principle 4 of 06-web.md (every screen works at 360 × 640) stays the floor of the layout; the two sizes are
  where the limits are measured.
- **C2 – Height of a landing page.**
  `document.documentElement.scrollHeight`, read right after the page is ready and
  with nothing expanded, is at most 1385 px on the desktop size (1.5 screens) and at most 2532 px on the phone size
  (3 screens).
  *Reason:* a person sees the whole page with at most one scroll gesture, so "what is here?" is answered
  before anything is searched for.
  The phone gets three screens because the same content stacks into one column.
  The
  value includes the shell, because that is what a person scrolls.
  *Exception (owner, 2026-12-11, section 8 point 6):*
  `/subscriptions` may be higher, its two charts stand one below the other in the full width.
- **C3 – At most 10 items per list on a landing page.**
  Counted are the direct items of each `ul`, `ol`, `tbody`,
  `[role=list]` and `[role=rowgroup]` inside `main`.
  A list with more shows its first ten in the page's main order and
  the link "Alle {n} anzeigen" / "Show all {n}" to its sub-page.
  *Reason:* ten rows can be read without losing one's
  place, and with the summary of C14 they fit the height of C2.
  The link names the total, so the overview never
  suggests it is complete.
  *Amended 2026-12-26 (section 12):* the limit holds on every page that shows anything else beside the list, and no more than the ten are loaded.
- **C4 – The sub-page.**
  A full list has its own route below its landing page (`<landing>/<name>`), a heading, a back
  link to the landing page, a search, a sort, the shared `WindowedList` for its rows (a window, more only on request,
  [06-web.md §12.4](../spec/06-web.md#124-lists-and-time)) and filters as in C5.
  Its state stands in the address: the
  sort and the filters in the query (`?sort=`, one parameter per filter), the search text as `q` (see the note below).
  The list rules of the repository stay: newest first where they apply is the default sort.
  *Reason:* an address makes
  the full list shareable, restores it on reload and makes "back" lead to the overview; a route is the one place E-61
  asks for; `WindowedList` exists and is measured by the volume gate (REVIEW.md "Use what already exists").
  *Amended 2026-12-26 (section 12):* the window moves and loads while scrolling; "more only on request" no longer holds.
- **C5 – Discreet filters.**
  At most three filter controls are visible, the search included.
  Every other filter is
  behind one control "Weitere Filter" / "More filters" that shows the number of active hidden filters.
  Every active
  filter is a removable chip, and "Zurücksetzen" / "Reset" is offered while any filter is active.
  The state stands in
  the address as in C4.
  *Reason:* eleven select fields in a row hide the three a person uses; a filter that is active
  but invisible explains an empty list to nobody.
- **C6 – Detail collapsed by default.**
  Charts, explanations, per-item breakdowns and technical IDs stand behind a
  disclosure that is closed when the page opens.
  Deep links keep working: `?tab=`, `?show=`, `?situation=` and
  `?login=` open what they name, and an address that names a disclosure opens it.
  *Reason:* detail is what a person
  asks for after the overview; open by default it was 68 screens.
  A link from a notification must still land on its
  target.
  *Exception (owner, 2026-12-11, section 8):* on `/subscriptions` the two charts are the page's main content
  and stand open; its list is closed instead.
- **C7 – Time for people.**
  Never with milliseconds.
  Overviews and lists show relative time ("vor 5 Min."), with the
  exact local date and time available on demand, by keyboard and by touch, not by hover only.
  Logs (chat, terminal,
  audit, operations) show absolute local time `HH:MM:SS`, with the date in front when it is not today.
  Milliseconds
  appear only inside an opened technical detail.
  The guard fails on visible text that matches
  `\b\d{1,2}:\d{2}:\d{2}[.,]\d{3}\b` or an ISO time with milliseconds.
  *Reason:* nobody acts on a millisecond; in a
  list the question is "how long ago", in a log "when exactly", and the order of events within one second is given by
  the order of the rows.
  This amends §12.4, which prescribed `HH:MM:SS.mmm` (section 7).
- **C8 – States in words.**
  A state is shown in a word of the interface language taken from the catalogs, never as
  the raw code.
  The guard fails on an element whose whole trimmed text is one of: `running`, `pool`, `active`,
  `stopped`, `stopping`, `starting`, `pending`, `failed`, `succeeded`, `queued`, `idle`, `working`, `closed`, `error`,
  `unknown`, `parked`, `ready`.
  *Reason:* the code is the language of the data model; the monitoring already
  translates the states the platform's page showed raw.
  The same holds for types and actions (operation types, audit
  actions): a label first, the code on demand.
- **C9 – Names instead of IDs.**
  No UUID is visible on a landing page, neither in full nor shortened
  (`xxxxxxxx-…`).
  Where a name cannot be shown, the page says in words what the thing is ("a private organization of
  another user").
  An ID is available on demand behind a copy control ("ID kopieren" / "Copy ID").
  *Reason:* a person
  recognises names; an ID is for pasting into a tool, and for that copying beats reading.
  *Exception ([ADR-1892 section 6c](1892-subscriptions-owned-by-an-organization.md#6c-amended-2026-12-23-second-amendment-the-address-travels-sealed-in-the-record)):* the title of a subscription whose address does not open in this browser is the subscription's full ID, once.
- **C10 – One language.**
  German addresses the person as "du" (proposed, open decision D-796-1) and uses one term per
  thing: Task, Session, Subagent, Workgroup, Organisation, Abo, Gerät, KI-Agent (D-796-2).
  It writes "ss", never "ß".
  Numbers, percentages and dates are formatted by locale through `Intl` ("23,5 %"), plurals through the catalogs'
  plural forms, never as "VM(s)".
  The English catalogs stay in step: a key changed in one language is changed in the
  other.
  *Reason:* a change of address or term within one page reads as two products; `Intl` already knows each
  locale's rules.
- **C11 – A command is never the only way.**
  A command or an internal code is never the only way to do something and
  never the only explanation: a control or a sentence comes first; a command may follow in addition, collapsed.
  *Reason:* the web client is for people who do not have the tool at hand.
  Where the function exists only in the tool
  today, the page says so in a sentence and links the guide; building the missing control is a change of function and
  not part of a conversion (rule part 5).
- **C12 – No horizontal overflow.**
  The document never scrolls sideways at either size, and no box inside `main`
  scrolls sideways except code, terminal and Markdown blocks (`pre`, `.xterm`, `[data-testid="markdown"]`) and a box
  marked `data-scroll-ok` on purpose.
  A table gives its columns priorities and becomes stacked rows below `md`.
  *Reason:* a column that is only reachable by scrolling one table among 27 is not found.
  The exceptions are content
  whose line length belongs to it.
- **C13 – Destructive actions apart.**
  An action that removes, signs out or revokes never stands side by side with
  harmless ones: it is in a separated group at the end (a divider, the danger tone), and it asks for confirmation as
  it does today.
  *Reason:* six buttons of equal rank make the wrong one a matter of aim.
- **C14 – The summary first.**
  A landing page opens with its summary: at most six figures that answer the page's main
  question, then the overview list.
  Every summary figure follows rule E-58 in exactly this way: it is a value the hub
  delivers, or the plain number of rows the hub delivered, or the number of those rows that carry one exact value of
  a field of the hub (a status, a category, a flag) or one of the values an existing shared predicate of the client
  names (the figure of `/subscriptions` that counts the subscriptions asking their owner to act, read from a hub
  without `owner_requests`, counts the statuses
  `login_needed` and `check_needed` of `asksOwner` over every row of the page, a status the browser derives from what
  the hub delivers – the `need` of a record, except one that does not verify (until 2026-12-27 also the `readable` of a token file) –
  and, from an older hub, from an unreadable reading of a record holding a token) – never a threshold, a
  level or a sum the client makes up; sorting by a value of the hub is presentation.
  From a hub that sends `owner_requests` with its summary that figure is the number of the page's rows whose key the hub names in `owner_requests`.
  Since section 13 `/subscriptions` lists no rows: the figure is the hub's own `count` of `owner_requests`, and from a hub without it there is none.
  *Reason:* that 21 of 61
  subscriptions were full could only be found by counting; the figure a person came for belongs at the top.
- **C15 – Explanations behind the i symbol.**
  A text that explains how a page, a figure, a filter or a control works is not visible on the page: it stands behind an i symbol beside the thing it explains (`web/src/ui/calm/Info`).
  What stays visible and what the symbol has to do is in [06-web.md §12.3c](../spec/06-web.md#123c-calm-pages).
  *Reason:* a person reads an explanation once and the page many times; visible, it stands between them and the data on every visit.
  Added on 2026-12-26 (the amendment at the end of this decision).

**Note on the search text (C4, C5).**
Names and titles are sealed content the hub never sees (06-web.md, status
paragraph and principle 1).
A search text in the query would reach the hub when the address is reloaded or opened
from a bookmark; the task table keeps its search out of the address for that reason.
The search text therefore stands
in the fragment of the address (`#q=…`), which a browser never sends, and is read from there; sorts and filters with
closed values or IDs stand in the query.
On the way through the sign-in the fragment of the page is carried as the
fragment of the login address (`/login?next=<path and query>#q=…`), never inside `next`, and put back after the
sign-in.
The subscription pages are the exception: they keep the search text in the state of the page only (`localSearch`).
There it stands in no part of the address and does not survive a reload.
See open decision D-796-4.

### 3. The building blocks

The shared pieces live in `web/src/ui/calm/`.
A page is built from them; a page that needs something they lack
extends the building block, it does not copy it (REVIEW.md "Use what already exists").

- Building block: Overview
  - What it does: the summary figures (at most six) and an overview list of at most ten rows with the link "Show all {n}"
  - Criteria: C3, C14
- Building block: Sub-page shell
  - What it does: heading, back link, search, sort and the filter bar around the shared `WindowedList` – or around a body of the page's own where the full list is not one flat list of rows –; reads and writes its state in the address
  - Exception: a page with `localSearch` (the subscription pages) keeps its search text in its own state only
  - Criteria: C4
- Building block: Filter bar
  - What it does: at most three visible controls, "More filters" with its count, chips of the active filters, "Reset"
  - Criteria: C5
- Building block: Disclosure
  - What it does: closed by default, keyboard-operable, opened by the address that names it
  - Criteria: C6
- Building block: Time label
  - What it does: relative time with the exact time on demand (focus and tap), and the log form `HH:MM:SS`
  - Criteria: C7
- Building block: State label
  - What it does: the word of the catalog for a state code, with its tone
  - Criteria: C8
- Building block: Name with ID on demand
  - What it does: the name, or what the thing is in words, and the copy control of the ID – the shared copy control (`CopyButton`: a labelled button for a code, a command, a link or the user ID, a compact icon beside a name).
    Four screens this change does not convert still copy with code of their own; the package of each moves it to `CopyButton`: `web/src/ui/screens/members/InviteSection.tsx` (WP-3), `web/src/ui/settings/sections/passkeys/AccountCode.tsx` and `web/src/ui/settings/sections/github/ConnectFlow.tsx` (WP-5), `web/src/ui/screens/invite/RecoveryCodeStep.tsx` (WP-7)
  - Criteria: C9
- Building block: Responsive table
  - What it does: column priorities, stacked rows below `md`, no sideways scrolling
  - Criteria: C12
- Building block: Action group
  - What it does: harmless actions together, destructive ones in a separated group at the end, in the danger tone
  - Criteria: C13

They use the design of 06-web.md §12.3a as it is and the accessibility rules of §12.1 and §12.3 (touch targets of
44 × 44 px, no hover-only function, visible focus).

### 4. The guard

A Playwright spec of the volume suite (`web/e2e/volume/`, the suite of ADR-086 §4 with its large data set) opens every
route at both sizes of C1 and checks C2, C3, C7, C8, C9 and C12 on what is visible; C2 not for the landing pages of
`C2_ACCEPTED` in `web/e2e/volume/calm.ts` (`/subscriptions`, section 8 point 6).
For C9 it accepts one full UUID in the elements whose test IDs `C9_ACCEPTED` in the same file names, the titles of a subscription whose address does not open in this browser ([ADR-1892 section 6c](1892-subscriptions-owned-by-an-organization.md#6c-amended-2026-12-23-second-amendment-the-address-travels-sealed-in-the-record)).
The UUID has to be the whole text of the element: a shortened one, a second one, one within another text or one in any other element fails on every route.
It runs with the large data set
because the defects of the review appeared only with real amounts: with five rows every page is calm.

`web/e2e/volume/calm-allow.ts` lists the routes that do not pass yet.
The list only shrinks:

- every entry names the work package that converts its route (section 6);
- a route on the list that passes fails the run, so the entry must be removed in the change that made it pass;
- adding an entry is a review defect.
  A new route is calm from its first commit.

C1 defines the sizes.
C4, C5, C6, C10, C11, C13 and C14 are checked by the review and by the tests of the building
blocks and pages.
C15 is checked by the review and by the unit test `web/tests/core/explanations.test.ts` (06-web.md §12.3c).

### 5. The pages converted here

- Route: `/subscriptions/usage`
  - Before (measured): 52 screens; every subscription with its sessions open; tables wider than their frame; unused subscriptions first; the rest of a session list only by a command
  - After: the figures the hub's answer gives (subscriptions, in use, unused; no "full" count, which the hub does not deliver: C14), then the fullest ten with who filled them; the full list and the sessions of a subscription on sub-pages; each breakdown behind a disclosure; a control instead of the command
- Route: `/subscriptions/manage`
  - Before (measured): 19 screens, 380 buttons, no search, "Remove" beside the harmless actions, one heading for all
  - After: a summary by state (the subscriptions per status), the ten that need attention first, the full list on a sub-page with search and filters; one action group per subscription with "Remove" apart
- Route: `/subscriptions`
  - Before (measured): the subscriptions below two charts and a table; decimal point in percentages; six periods without a label
  - After: usable or not and what is left first; charts and formulas behind a disclosure; `?login=` still opens the login.
    Amended 2026-12-11 (section 8): the figures, then the two charts open, then only the subscriptions that need an action, the list closed behind one line.
    Amended 2026-12-26 (section 13): no list on the page, one link to it
- Route: `/platform/fleet`
  - Before (measured): 68 screens, no control, raw states, IDs between names
  - After: one row per device with its state in words, its number of VMs, its notice and CPU and memory as bars; the VMs of a device on a sub-page; IDs behind the copy control

The routes of their sub-pages follow `<landing>/<name>`; the change that builds a sub-page names it and adds it to
06-web.md §2.4, to the hub's list of web routes and to `web/tests/ui/one-place.test.tsx`.
The sub-pages built here:

- Landing page: `/subscriptions`
  - Sub-page: `/subscriptions/all`
  - What it is: the one list of the subscriptions (section 13): one windowed list (`subscriptions.all`) with one row per subscription, the user's own and those of other owners, every one and never cut ([ADR-788](788-one-rule-for-the-subscription-list-and-placement.md) §2 l).
    It has "Fable", "Add subscription", "Sort by", the filters and a search over the names, and nothing beside its list
- Landing page: `/subscriptions`
  - Sub-page: `/subscriptions/orgs`
  - What it is: the subscriptions of the reader's organizations that wait for an admin (section 13, [ADR-1892](1892-subscriptions-owned-by-an-organization.md)): one windowed list (`subscriptions.org-waiting`) with the login and the own mailbox in every row, and the notices of the organizations above it
- Landing page: `/subscriptions`
  - Sub-page: `/subscriptions/limits/:subscription`
  - What it is: the refusals and limits of one own subscription, newest first, with what ended each (SUB-LIMITS); reached from the subscription's third level on the full list, so the landing page stays as it is
- Landing page: `/subscriptions/usage`
  - Sub-page: `/subscriptions/usage/people`
  - What it is: the full list of the people of the period (search, order); since the owner's decision of 2026-12-11 the landing page lists people, the subscriptions are a detail ([ADR-103](103-subscription-usage-per-person.md) §7)
- Landing page: `/subscriptions/usage`
  - Sub-page: `/subscriptions/usage/all`
  - What it is: the full list of the subscriptions of the period (search, order, filters); since 2026-12-11 the view per subscription, reached through a secondary link
- Landing page: `/subscriptions/usage`
  - Sub-page: `/subscriptions/usage/:subscription`
  - What it is: one subscription: its people, the tokens by kind and the sessions on request
- Landing page: `/subscriptions/manage`
  - Sub-page: `/subscriptions/manage/all`
  - What it is: the full list of the user's subscriptions (search, order, filters by use and state)
    Amended 2026-12-27: it holds the subscriptions of both providers, with a third filter by provider
- Landing page: `/platform/fleet`
  - Sub-page: `/platform/fleet/all`
  - What it is: the full list of the devices (search, order, filters by state, kind and "needs attention")
- Landing page: `/platform/fleet`
  - Sub-page: `/platform/fleet/:device`
  - What it is: one device: its values and its VMs in the hub's six groups, closed unless they need attention, with a search and a filter by state; each group a windowed list

The period of "Who used how much" stands in the address of all its pages (`?period=`, a chosen span as
`&from=&to=`), so the sub-pages show the period of the page they were opened from.
A sub-page whose list belongs to
one thing (one subscription, one device) says what it knows about that thing above its filters (the introduction of
the sub-page shell) and shows the caller's loading or failure state instead of a count while its items are not read.

### 6. Every other route

Every route of the web client this change does not convert is listed in
[calm-pages-work-packages.md](../calm-pages-work-packages.md) with its measured defects, its target layout and its
work package:

- Package: WP-1
  - Routes: the task pages `/o/:org`, `/o/:org/tasks`, `/o/:org/w/:wg`, on top of the task dashboard in the "DFX Work" design (pull request #704)
- Package: WP-2
  - Routes: a task with all its tabs `/o/:org/t/:task`, a session `/o/:org/s/:session`, the start tree of the sessions `/o/:org/starts` (ADR-715, which came with `develop` after the review)
- Package: WP-3
  - Routes: the organization: members, workgroups, devices, GitHub accounts, credit and usage, workgroup settings, skills `/o/:org/skills`
- Package: WP-4
  - Routes: monitoring, its entries without a device, audit
- Package: WP-5
  - Routes: account, preferences, connections, model access, platform invitations
- Package: WP-6
  - Routes: notifications, orchestrator, community, pull requests, whiteboards, support
- Package: WP-7
  - Routes: the public pages `/`, `/app`, `/login`, `/invite`, `/recover`, `/connect`, `/security`, not found
- Package: WP-8
  - Routes: the language pass over all catalogs (C10 everywhere)

The packages share no file except the four append-or-remove files of section 10 of the work-package document, and
they can run in parallel once this change is merged.
Until a package is merged its routes
are an open deviation in [KONZEPT part D](../KONZEPT.md#d-offen), and those of them that do not pass the guard yet
are on the allow-list.
A route that already passes the guard is not on it (section 4: listing a passing route fails
the run); eleven routes pass today (`*`, `/app`, `/login`, `/invite`, `/recover`, `/connect`, `/o/:org/workgroups`,
`/o/:org/skills`, `/o/:org/monitoring`, `/settings/preferences`, `/settings/connections`), and the criteria the guard
does not check stay with their package.
Two of them came with `develop` while this change was open: the page
"Organization skills" `/o/:org/skills` ([ADR-433](433-organization-skill-sets.md)), which passed when it was first
measured, and `/o/:org/monitoring`, which passes since
[ADR-760](760-one-presentation-of-a-device.md) moved the devices to the page "Devices" and therefore left the
allow-list.

### 7. Texts that stated the old time format

§12.4 of 06-web.md said: event times are absolute local `HH:MM:SS.mmm`, a relative label only secondary in lists.
C7
replaces that.
Changed with this ADR: 06-web.md §12.4 and requirement R-6.6 of
[01-requirements.md](../spec/01-requirements.md), the row E2E-29 of [07-testing.md](../spec/07-testing.md) and the
acceptance line of R-6.6 in [09-milestones.md](../spec/09-milestones.md): each now states `HH:MM:SS`.

Not changed, on purpose: the decision notes [WEB-05](../decisions/WEB-05.md) point 13,
[WEB-11](../decisions/WEB-11.md) and [WEB-12](../decisions/WEB-12.md) (chart tooltip and data table) and the
acceptance records [M2](../acceptance/M2.md) and [SCN-07](../acceptance/SCN-07.md) (the times of the audit rows as
`HH:MM:SS.mmm`).
They record what was built and accepted then and stay as records; this ADR amends them.

The code still shows the old form wherever it calls `formatEventTime` of `web/src/core/i18n/format.ts`, on the
screens this change does not convert.
That is planned, not forgotten: each work package converts the call sites of
its own screens with the tests that assert the old form, and its routes stay on the allow-list of the guard until it
has. [calm-pages-work-packages.md](../calm-pages-work-packages.md) section 10 names every file and its package:

- Code: `web/src/core/i18n/format.ts`: the function for the log form `HH:MM:SS` beside `formatEventTime`
  - Amended by: added once by WP-2 unless the time label of `web/src/ui/calm/` already brought it; every other package reuses it
- Code: `web/src/ui/task-tabs/chat/EventTime.tsx` and the other times of a task and a session; `e2e/platform/specs/e2e-29-smartphone.spec.ts`
  - Amended by: WP-2
- Code: `web/src/ui/screens/audit/AuditView.tsx`, `web/e2e/audit.spec.ts`, `web/src/ui/charts/DataTable.tsx`
  - Amended by: WP-4
- Code: `web/src/ui/whiteboard/Time.tsx`, `web/src/ui/whiteboard/History.tsx`
  - Amended by: WP-6
- Code: the times of the other screens (task lists, organization, account, invitations, notifications, public pages)
  - Amended by: the package of each screen, WP-1, WP-3, WP-5, WP-6, WP-7
- Code: `formatEventTime` itself and its unit tests
  - Amended by: removed by WP-8 once no call site is left

The time formats of the protocols (header times with milliseconds, `agent-request-v1` in whole seconds,
[04-crypto.md](../spec/04-crypto.md) §1) are not times for people and do not change.

### 8. Amendment 2026-12-11: "My subscriptions" shows its charts first

The owner, 2026-12-11, on a screenshot of `/subscriptions` as section 5 had built it (the figures, then the list of
the ten least free subscriptions – "nicht nutzbar / netto 0 % frei / wieder nutzbar in …" –, the charts closed below
it): „falsch dargestellt.
Die interessanten Diagramme sind unten versteckt.
Das ist total falsch.
Und dann habe ich so
eine komische Liste von Dingen, die mich nicht interessieren.
Das ist alles genau falsch herum gebaut worden.
Die
Diagramme sind ja das Spannende.
Die müssen nach oben.
Die will ich sehen.
Und irgendwelche Listen, die kannst du
verstecken."

For this page only, therefore:

1. The figures (C14) stay first.
   Directly below them stand the two charts of
   [ADR-091](091-subscriptions-at-a-glance.md) §3c and SUB-HOURS ("net free" over time and the token use per hour)
   with their range switch, open, without a click and without a parameter, one below the other (point 6), on a phone
   with a drawing over the full width of the card each ([ADR-1189](1189-start-page-net-free.md) section 11).
   This is an exception to C6 for these two charts: on this
   page they are the main content, not a detail.
2. The list of the ten least free subscriptions is closed behind one line "Show subscriptions (n)" (a disclosure,
   C6; its open state in the address, `?list=1`).
   The way to the full list `/subscriptions/all` ("Show all {n}", or
   the link to the categories and details for ten and fewer) stays in sight.
   The full list does not change.
3. A subscription that asks its owner for a login or a check – one the figure "Action needed" counts (C14) – is not
   hunted for: when there are some, the first three of them in the hub's order stand in the open below the charts,
   a record with its button (until 2026-12-27 also an unreadable token file of the operator without one), and the closed line then reads "Show the other subscriptions (n)" and holds the others (a
   further subscription that holds no token yet among them, with its "Log in now"), so
   no row is shown twice.
   The next ten that ask stand behind a closed line of their own below the first three, "Show the other waiting ones (n)" (`?waiting=1`), at most ten as every list of a landing page (C3).
   When more ask than these thirteen, "Show all {n}" beside that line leads to the full list of exactly them, `/subscriptions/all?waiting=1`: the full list `/subscriptions/all` with its filter "Action needed" set (a chip with "Reset", C5), which shows only the waiting ones in place of its three levels, windowed, with its search and its "Sort by" (C4).
   So the list "Waiting for your login or check" – its open rows, the rows behind its line and, beyond them, that full list – holds exactly the subscriptions the figure "Action needed" counts (owner, 2026-12-14).
   Three, not ten: the two open charts take most of the height of C2 (point 6).
4. `?charts=1`, the address of the opened charts since section 5, is no longer read and nothing replaces it: the
   charts are always open, so an older link shows the page as it is.
5. The owner's decision of 2026-12-11 on the height (asked because three open rows of point 3 made the desktop page
   about 1 545 px, above C2): keep the open rows and shorten the rest of the page – option C of the question, in the
   owner's choice „C".
   The table "When free again – without further use" (the milestones of ADR-091 §3d) below the
   course of "net free" is folded behind its line (a disclosure, C6), and the switch "Fable" moves up into the head
   of the page, on the row of "Who used how much".
   These two alone left the page at 1 421 px with three open rows,
   so "Add subscription" moved onto the row of the closed list as well (nothing is removed).
   C2 held with and
   without rows that need an action until point 6.
   Measured 2026-12-11 with the volume data set: 1 116 px
   at 1470 × 923 and 1 446 px at 390 × 844 without such a row (the guard, no finding); with three of them open
   1 361 px and 1 859 px (the page plus the open section with the three tallest real rows of the data set, 65 px and
   121 px each, its heading and gaps).
6. The owner's decision of 2026-12-11 on the two charts side by side („dieses neue design und anordnung der diagramme
   ist unfassbar hässlich"): they stand one below the other in the full width and share one time axis; the range and
   the switch "Preview" stand in one row above both; the legend is one line of colours and names, without values (the
   tooltip has them); the sentences that explain a chart stand behind the (i) beside its title.
   The owner accepted
   that this page may exceed C2 for it: the guard skips C2 for this route (`C2_ACCEPTED` of `web/e2e/volume/calm.ts`)
   and checks every other criterion.
   Not measured with the volume data set yet.

Nothing is removed (section 1, rule 3): every row is one click away or in the open, the full list is unchanged.
C3
holds and the guard still checks the route, C2 aside (point 6); its measurement waits for the course of "net free".

### 9. Amendment 2026-12-14: the start page of net free

The owner ordered on 2026-12-14 that the figure "Net free (DFX Workspace)" of "My subscriptions" and its course stand on the start page, and that what the start page showed before can go (quoted in [ADR-1189](1189-start-page-net-free.md)).
While the feature `start_net_free` (`src/agent_hub/features.json`) is on, the landing page `/o/:org` of WP-1 (section 6) is therefore the start page of net free of ADR-1189: that one figure beside the controls of the chart "Net free over time" and the chart open below them.
Below the chart stands the summary of the tasks as numbers without a single task (ADR-1189 §9, the owner's order of 2026-12-15).
The exception of section 8 point 1 to C6 holds for this chart on that page as well.
The situation view's parts are not removed: ADR-1189 §5 lists each of them with its place, and the sub-pages `/o/:org/situation` and `/o/:org/people` of WP-1 stay.
While the switch is off, WP-1 holds as built.

The owner ordered on 2026-12-15 that the chart "Net free over time" of the devices stand on that start page as well, directly below the chart of the subscriptions, with the hourly charts of the used device capacity below it (quoted in [ADR-1291](1291-device-capacity-on-the-start-page.md)).
While the feature `start_device_capacity` is on, these charts stand open there between the chart of the subscriptions and the summary of the tasks, each part under its heading: the exception of section 8 point 1 to C6 holds for them as well, and the page may be higher than C2 allows, as "My subscriptions" may (section 8 point 6).
No figure of their own is added: the page keeps its six figures (C14).

The two charts of the subscriptions never stand side by side, and the second one, "Token use per hour", stands on the start page as well ([ADR-1189](1189-start-page-net-free.md) section 11).
Both stand open there in the card "Model availability", whatever `start_net_free`: the exception of section 8 point 1 to C6 holds for both, and the page may be higher than C2 allows in both its forms.
Since 2026-12-28 this holds for every chart of the web client: every chart fills the full width of its content area and no two charts stand side by side ([ADR-3757](3757-every-chart-fills-the-full-width.md)); a page that its charts one below the other make higher than C2 allows follows ADR-3757 point 9.

### 10. Amendment 2026-12-19: the open pull requests over time

The owner ordered on 2026-12-19 a "line chart at the very top of the unified Pull Requests page /o/:org/pulls" of the pull requests open at each time ([ADR-1516](1516-open-pull-request-overview-from-an-organization-setting.md) section 8).
The landing page of the open pull request overview (`/o/:org/open-pulls`, the unified `/o/:org/pulls` once it carries that page) therefore shows the chart "Open pull requests over time" open, directly below its heading and above its summary.
That is an exception to C6 (the chart is not behind a closed disclosure) and to C14 (the summary follows the chart instead of opening the page), for this one chart on this one page.
Every other criterion of the page stays: its summary of two figures stands directly below the chart, at most ten rows with "Show all {n}" (C3), the height of C2 at both sizes, and the explanation of the chart behind an (i).

### 11. Amendment 2026-12-21: one complete page "Pull Requests"

The owner ordered on 2026-12-21 one page that shows everything about the pull requests completely ([ADR-1516](1516-open-pull-request-overview-from-an-organization-setting.md) section 9, quoted there).
While the feature `pulls_one_page` is on, `/o/:org/pulls` is the owner's exception to C6 and C14 and to the compact overview of this ADR: it is the page that shows everything and says so (`data-calm-page="full-list"`), so C2 and C3 are not checked there, as on a full-list sub-page.
Its long lists stay windowed with "Load more" (C4), its filters follow C5, and every other criterion stays.
The workgroup pages `/o/:org/w/:wg/pulls` and their sub-pages lead there, so no reduced view of the pull requests remains.
Amended 2026-12-26: section 12 ends the exception to C3, the marker `data-calm-page="full-list"`, "Load more" and the sub-pages that lead to the page.

### 12. Amendment 2026-12-26: at most ten entries per list, and no control for more

The owner ordered on 2026-12-26 that a list has at most ten entries unless its page has no other purpose than that list ([ADR-1516](1516-open-pull-request-overview-from-an-organization-setting.md) section 12, quoted there).
It widens C3 from the landing pages to every page and changes C4:

- A list on a page that shows anything else as well has at most 10 entries, and no more than these are loaded from the Agent API.
- If there are more, one link with the total leads to a page of its own for this list ("Alle 137 anzeigen" / "Show all 137"), which keeps the chosen filters.
- Only two views have no limit of 10: a page whose single purpose is one list, which has search, filters and order (`FullListPage`), and a conversation.
- A control such as "50 more entries – show", "Load more", "Load all" or "Search further" exists nowhere: a list page brings further entries by itself while scrolling, usable by keyboard and screen reader, with a bounded number of rows in the document.
- Loading while scrolling is the one way for the whole client, not numbered pages.
  The shared `WindowedList` already keeps a bounded window, the reading position, the focus and `aria-setsize`/`aria-posinset`, and the hub's lists page by cursor.
- A failed read shows its error with "Try again"; that is no control for more.
- The rule holds for tables, cards, trees and lists in dialogs alike; a selection field with search is no list.
- The hub does the filter, the order or the grouping wherever it can.
- Only where the content is sealed or the hub has no such order does a list page read the further pages by itself, one request at a time, and say how many it has read.
- A search in sealed texts goes on by itself while scrolling, in bounded steps, and says how far it has searched.
- A list page may also carry the actions on its own list, the one that adds an entry included, because they serve only that list; anything else (another list, figures that do not filter it, other content) makes it a mixed page.
- A conversation (chat, transcript, messages) is the single purpose of its view; its older entries come while scrolling.
- The task tabs Operations, Sessions and History stand on a page that also shows the head of the task and its other tabs, so each of their lists has at most 10 entries and a list page.

`/o/:org/pulls` has no exception to C3 any more while the feature `pulls_one_page` is on: it is an overview of figures that shows no single pull request (ADR-1516 section 15), and the page is no full-list page.
Its exceptions to C6 and C14 stay, and it may be higher than C2 allows on the desktop.
The list pages and the entry in `C2_ACCEPTED` of `web/e2e/volume/calm.ts` come with the pull request of that area.
Where a section above or an older decision gives a list on a page with other content more entries, or names a control for more, this section holds.
The web client is brought to the rule area by area; the guard's list of open places only shrinks, and a new list follows the rule from its first commit.
Until that list is empty, an existing list or control that a change neither adds nor makes worse is no defect of the change, also on a route the guard does not name.

### 13. Amendment 2026-12-26: the list of the subscriptions is a page of its own

The single subscriptions stand on a page of their own, not on `/subscriptions`.

1. `/subscriptions` holds no list any more: neither the table of the least free ones nor the ones waiting for a login or a check (section 8 points 2 and 3 no longer hold).
   It keeps the figures, the totals per category and provider and the two charts (section 8 points 1, 4 and 6 stay).
2. One link "Show all {n} subscriptions" leads to `/subscriptions/all`.
   While subscriptions wait for the reader, "Action needed: {n}" below the heading leads straight to exactly them (`/subscriptions/all?waiting=1`), so no expired login goes unseen.
   When some of what waits is an organization's ([ADR-1892](1892-subscriptions-owned-by-an-organization.md)), a second red link beside it leads its admin to `/subscriptions/orgs`.
   Both numbers are the hub's own counters (rule E-58): `count` of `owner_requests` for the reader's own ones, `org_subscription_requests` for those of the organizations; the page counts and compares nothing.
   A number that is not known gives a plain link without a number and no warning.
   While the figures failed, the ways to the list and to the organizations' subscriptions and "Add subscription" stay.
   That holds for a failed refresh too: the earlier figures stay with their time, but no number of them warns or counts the list until the next good read.
   An active admin always has the way to that page, in the state without a subscription of their own as well, and there also the link to the list, without a number.
3. `/subscriptions/all` is the one list: one windowed list that loads while the reader scrolls, without "show more" and without numbered pages, with everything the table and the former three levels offered: search, "Sort by", the filters "Action needed", category and provider, "Add subscription", the row menu, and in every row its windows and facts on a click.
   "Sort by" has every order the column heads of the former table gave, in both directions.
   It holds this list with its search, filters, order and actions and nothing else (criterion C3, [06-web.md §12.3c](../spec/06-web.md#123c-calm-pages)).
   The totals per category and provider filter nothing, so they stand on the overview alone; the filters of the list narrow it by category and provider.
   The (i) of a total gives the figures, the sum and how many subscriptions are left out for which reason, and names none: the row of each one on the list says its figure or why it has none.
   The subscriptions of an organization that wait for its admin are a second list, so they are a page of the same kind, `/subscriptions/orgs`, with its own search, order, filter by organization and row actions.
   An active admin finds a plain link to it on the list too, because an address from outside (`/subscriptions?waiting=1`) leads there also when an organization's subscription waits.
   What concerns an organization's records as a whole (a rotation that is due, open signature checks, addresses not stored, a failed read) stands above that list as a notice with its step.
   The list of one organization on "Manage subscriptions" (`/subscriptions/manage/all?org=<id>`) does not take their place: it names one organization, neither what waits nor since when, and none of these notices.
4. Former addresses keep working: `/subscriptions` with `?login=`, `?waiting=`, `?sort=` or `?list=` leads to the list with its parameters.
5. `/subscriptions` reads the hub's summary and no list, and opens no record (exception: the holder of the role `operator`, 06-web.md §4.0).

### Amendment 2026-12-26: explanations stand behind the i symbol

The owner's order of 2026-12-26, verbatim:

> „die website beinhaltet sehr viel erklär text, sowas wie Die verantwortliche Person und das Alter filtern alles, was diese Seite zeigt: den Verlauf, die Zahlen, die Repositories, die Listen und die gemergten Pull Requests;
> „Wer hat an einem Pull Request gearbeitet?“, „Pull Request verknüpfen“ und das Produktions-Release werden nicht gefiltert.
> erklärtexte gehören in eine i symbol versteckt.
> das einmal als pr als neue regel hinzufügen und einmal als pr im gesamten repo flächendeckend anwenden“

- C15 is the new criterion, with its full text in [06-web.md §12.3c](../spec/06-web.md#123c-calm-pages).
- It goes further than C6: an explanation does not stand in the open, and its place is the i symbol beside the thing it explains, on landing pages, sub-pages and in dialogs alike.
- C11 stays: a sentence that is the only way to do something is no explanation and stays visible.
- The exceptions of sections 8 to 12 concern charts, lists and the height of a page; none of them is an exception to C15.
- Every earlier text of an ADR that asks for a visible sentence that only explains is replaced by the text behind the symbol; the ADRs concerned carry a dated note.
- What a text says is kept where a person needs it, shortened; a text nobody needs is deleted, which section 1 rule 3 does not forbid, because it carries no information about the data and no function.
- The existing pages are changed in pull requests of their own; until then a visible explanation is open work and no exception.

### Amendment 2026-12-26: the charts of the platform overview

The owner ordered on 2026-12-26 that the platform overview show its charts ("Here I miss the charts", [ADR-3035](3035-the-fleet-page-shows-one-state-and-one-load-figure.md) point 4).
The landing page `/platform/fleet` therefore shows its two charts, the platform's load and the work it carries, open at load below the tiles, with the range switch on the line of their heading.
That is an exception to C6 for these two charts on this one page, as on "My subscriptions" (section 8): a click closes them, and the address keeps that choice (`?charts=0`).
Every other criterion of the page stays, the height of C2 at both sizes included: the volume check measures it with the charts drawn.
Note of 2026-12-28: the first chart shows the platform's free capacity instead of its load ([ADR-3035](3035-the-fleet-page-shows-one-state-and-one-load-figure.md), amendment "the pages show what is free").
Note of 2026-12-28: since [ADR-3757](3757-every-chart-fills-the-full-width.md) the two charts stand one below the other in the full width, and the page is higher than C2 allows on the desktop (about 1 502 px); by ADR-3757 point 9 it is an accepted exception of C2 (`C2_ACCEPTED` of `web/e2e/volume/calm.ts`), and every other criterion stays.
The same note holds for the cost overview `/o/:org/costs`: its course stands in the full width with the models below it, about 1 584 px on the desktop, also an accepted exception of C2 by ADR-3757 point 9.
The chart of one device on its page `/platform/fleet/:device` has no exception: it stays closed until asked for (C6).

## Consequences

- A person who opens a page sees its answer within one and a half screens; the long list is one click away and has a
  search.
- The web client gets more routes: one sub-page per full list.
  Each is a place in the navigation tree (E-61) and a
  route the hub serves directly like every route of the web client.
- A conversion costs an inventory: the pull request shows for every field and control where it went.
  That is the
  proof of "nothing removed" and what the review reads first.
- The guard needs the large data set and both sizes for every route, so the volume suite grows by one pass per route
  and size.
- Until WP-1 … WP-8 are merged the allow-list names the routes that still break the rule; the rule is "partly built"
  ([E-70](../KONZEPT.md#e-70)).
- Times lose precision on the surface.
  Where the order within a second matters (chat, operations), the order of the
  rows carries it, and the opened technical detail still shows milliseconds.
- The pull request #704 (merged on 2026-12-08) rebuilt the task dashboard in the "DFX Work" design; this change leaves
  the task pages untouched, and WP-1 applies the criteria on top of #704.

## Open decisions of the owner

- **D-796-1 – Form of address in German.**
  Proposed and applied on the converted pages: "du" everywhere, the public
  pages included.
  Alternative: "Sie" everywhere, or "Sie" on the public pages and "du" in the app (then the invitation
  and the pairing it leads to need the same form).
  WP-7 and WP-8 wait for this.
- **D-796-2 – German terms.**
  Proposed and applied: Task, Session, Subagent and Workgroup stay as loanwords, with
  Organisation, Abo, Gerät and KI-Agent.
  Alternative: German words (Aufgabe, Sitzung, Helfer, Arbeitsgruppe).
  The
  loanwords are what the navigation, the addresses and the agent tool already say; either choice is applied by WP-8
  in one pass.
- **D-796-3 – The height limits.** 1.5 screens on the desktop size and 3 on the phone size (C2), ten items per
  overview list (C3), six figures in a summary (C14).
  They are proposals derived from the review; the owner may set
  other values, and the guard reads them from one place.
- **D-796-4 – The search text in the address.**
  C4 and C5 keep the state of a sub-page in the address.
  A search text
  in the query would reach the hub on a reload, and it usually is part of a sealed name or title.
  Applied: the search
  text stands in the fragment (`#q=`), everything else in the query.
  Alternatives: the search text only in the page's
  state (lost on reload, as the task table does today), or in the query for lists whose names the hub knows anyway.
  Applied as well, for the subscription pages: the search text only in the page's state (`localSearch` of
  `FullListPage`).
- **D-796-5 – Controls for what is a command today (C11).**
  Registering a company GitHub account, adding an own
  device and comparing the delivered build are commands today.
  A conversion puts a sentence and a link to the guide
  first and keeps the command collapsed.
  Building these functions into the web client is a change of function and
  needs an order of its own.
- **D-796-6 – Reducing the tabs of a task.**
  The review recommends at most five tabs instead of twelve and one
  grouping of the open tasks for the home and the task table instead of three.
  Both regroup content beyond
  presentation and touch [E-43](../KONZEPT.md#e-43) (the two looks of the conversation).
  WP-1 and WP-2 keep every tab
  and grouping and make each calm; a merge of tabs or groupings needs the owner's decision.
- **D-796-7 – Phone and support pages.**
  The review measured one desktop size; the phone size and the three support
  pages were not seen in a browser.
  The guard measures both sizes with the large data set from now on.
  Whether a
  person looks at the phone size and the support pages before WP-6 and WP-7 start is for the owner to decide.
