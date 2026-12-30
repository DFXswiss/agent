# ADR-4509: A native macOS menu bar app

Status: Proposed (2026-12-30).
The deviations below are named for the repository owner; this record changes no rule.

- [KONZEPT](../KONZEPT.md): [E-50](../KONZEPT.md#e-50), [E-58](../KONZEPT.md#e-58), [E-100](../KONZEPT.md#e-100), [E-101](../KONZEPT.md#e-101)
- Deviates from DESIGN.md: no
- Summary: `DFX Agent.app` shows in the menu bar of a Mac how much of the subscriptions is free, what becomes free next, who used how much, which urgencies are paused and which tasks wait for the person.
  It lies in `native/macos-menu-bar`, reads through the paired agent tool and is built on the Mac that uses it.
  It derives the next releases and other figures itself, as the owner decided for this app, which deviates from E-101.

## Context

Whoever works with agents wants to see at a glance whether subscriptions are free and whether a task waits for an answer.
Until now this needs an open browser page.
A private prototype of a menu bar app exists; this change brings it into the repository, so that every employee with a Mac can use it.

Three things already stand between the platform and a person's computer:

- [ADR-456](456-installable-web-app-with-push-notifications.md): the website can be installed as an app and sends push notifications.
  It stays the way for every device and for every function.
  The menu bar app replaces none of it: it has no page the website lacks and opens each task there.
- [ADR-484](484-cloud-task-window.md) and [ADR-544](544-window-ssh-tmux-attach.md): `agent-platform window install` puts a program on the desktop and `DFX Agent Link.app` into `~/Applications`, which opens links of the website in Terminal.
  The menu bar app follows their way of installing: built on the Mac, signed ad hoc, `~/Applications`, and never over an app of another maker.
  It takes no link and starts no session.

## Decision

1. **Place.**
   The app is a Swift package in `native/macos-menu-bar`, because `native/` holds what is native to a system and the rule "The frontend shows what the database holds" names it beside `web/`.
   `web/` is another stack, and `src/agent_platform` is a Python package.
2. **Names.**
   The app is `DFX Agent.app` with the identifier `swiss.dfx.agent.menu`, beside `DFX Agent Link.app` with `swiss.dfx.agent.link`.
   The person who gave the task chose the plain name for everything a person sees.
   It is also the short name under which a browser can install the website into the same folder: the install then stops, says so and leaves that app as it is.
   The first builds were called `DFX Agent Menu.app`; the identifier stayed, so settings and permissions stay as well.
3. **Installing.**
   `make menu-bar-app` runs `scripts/menu_bar_app.py`, which builds with Apple's Command Line Tools, signs ad hoc and installs; `make menu-bar-app-uninstall` removes the app.
   Both also remove a bundle under the first name, only when it carries exactly this identifier.
   The script lies in `scripts/`, where the existing checks of lint, format and types cover it.
4. **Data.**
   The app runs reading commands of `agent-platform` and nothing else.
   It holds no credential, logs nothing, and keeps answers and decrypted titles in memory only.
   When the pairing ends it drops all of them and what the last notification was about, because the next pairing may belong to another person.
   macOS keeps a notification outside the app and shows it on a locked screen, so one about a question carries a fixed sentence and no title, like the push notifications of ADR-456.
   Who used how much, the names of these people and the tokens per hour it reads only while their page is shown; a failure of these reads stays in its card.
   The names come from the member lists of the person's organizations and the person's own agents; anybody else is shown as "Name not known yet", never as an ID.
5. **Texts and kinds.**
   Both languages come from one catalog, `texts.json`; a text the web client has as well names its entry there, and a test compares the two.
   Kinds and their names come from `contracts/subscriptions/kinds.json` and the hub's answers ([ADR-3383](3383-one-registry-names-the-subscription-kinds.md)).
6. **Look.**
   Colours, number and time forms and the logo are those of the web client ([06-web.md](../spec/06-web.md) section 12).
   The glass material of macOS for the overview, the window and the switches is kept on purpose.
   The page My subscriptions follows a design of its own, which the person who gave the task approved.
   Its head card shows the share that is free now as a ring, the next releases on a rail and a tile per provider; the light arc of the ring reaches to the share after the last release shown, or after the one under the pointer or the keyboard.
   Below stand the tokens per hour until now, who used how much and the distribution of the subscriptions.
7. **Motion.**
   The head card moves once when the page opens and once when a read brings another figure, and the light arc follows the pointer.
   A read that changes nothing starts nothing, and with "Reduce motion" every state is there at once.
   Only the clock of the system redraws the card once a minute while it is on the screen, because the times left count in minutes; nothing moves with it, and it stops with the page.

## Deviations from binding rules

### Figures the app computes

E-101 and CONTRIBUTING.md ("The frontend shows what the database holds") forbid a client to compute a shown figure, total, count, order or state.
On 2026-12-30, with the acceptance of the app, the order of this task passed on this decision of the owner: "the app computes its figures itself and nothing of it moves to the hub".
It changed neither E-101 nor CONTRIBUTING.md, so both stand as written and the places stay named here as deviations from them:

1. The next five releases: their times, what each adds and what is free afterwards, which only the light arc of the ring shows.
   The app reads them as the steps upwards of the hub's preview, whose lines it weights to one of all providers (`Release.swift`, `Summary.swift`).
   The hub names only the next release and no list.
   A step that rounds to zero counts with the next one, and the preview leaves out held subscriptions after now, so the first step can contain that change too.
2. Which urgency is paused, for the overview and the notifications: the free share compared with the hub's thresholds (`Summary.swift`).
3. When the urgency "low" runs again, read from the same preview (`Summary.swift`).
4. The lowest free share over the organizations, which the thresholds are compared with (`Summary.swift`).
5. The tokens of today and the average per day over seven days, summed from the hub's hours (`TokenUse.swift`).
   The days are those of this Mac's time zone, and the average covers the seven days before today.
6. How many subscriptions fall into each tenth of the distribution (`Histogram.swift`).
   A subscription without a figure is not in it.
7. The tasks of several workgroups as one list, its orders, its filters and "20 more" (`Tasks.swift`, `AgentClient.swift`, `WindowState.swift`).
8. Kept answers, which that decision does not name, so this place is open for the repository owner.
   While the hub does not answer, the last good values stay visible: marked as offline (`MenuBarStore.swift`), the tokens with their time (`TokenModel.swift`), and the rows of the people above the reason of the failed read.
   While it answers, the app keeps the workgroups it read and each opened title until the title's event changes (`TitleDirectory.swift`), the tokens per hour for 30 minutes, the use of the people for one minute, and a list of tasks for two minutes unless its count changes; every refresh reads the questions again.

Free shares, usable and total subscriptions, the tokens of an hour, the share and the order of the people, thresholds and the task counts are the hub's values.
The hub orders the people by their estimated part of the quota, so their tokens need not fall from row to row.
Stored values of the hub for 1 to 7 would remove these places; this change touches no route.

### Settings on the Mac

E-50 wants every setting on agent.dfx.swiss.
How often the app reads, which notifications it sends and what the last one was about lie in the preferences of the Mac.
This is open for the repository owner.

### A download

A signed and notarised download, an updater and a release workflow are not part of this change and need a decision of their own.

## Consequences

- Every employee with a Mac and a checkout installs the app with one command, and updates it with the same one.
- CI neither builds nor tests the Swift code, since there is no macOS runner: a change of it is built and tested on a Mac by hand.
  The part without views also builds and runs its tests on Linux.
- Every running app reads the hub through the agent tool, every ten minutes unless its person chooses 5 or 30, and after a click when the values are older than a minute.
  While the page My subscriptions is shown it adds the use of the people, the member list of each organization and the tokens per hour, these at most every half hour.
- A first look after a start is slower, because titles are decrypted again.
- The sources use no SwiftUI macro whose plugin comes only with Xcode, such as `@State` in the SDK of macOS 27; `tests/platform/test_menu_bar_app.py` guards this.

### Measured on a Mac

The head `4226a89f44c48e31124bb831fc92675b1d024967` was checked on macOS 27.3.1 for the person who gave the task, who accepted the app there:

- `swift test` ran 148 tests; one failed, because it expected the light blue of the ring more exactly than the renderer draws it.
  With that test corrected and a first form of the centred dates below the chart, all 148 passed.
- Install and uninstall worked with only the Command Line Tools and their Python 3.9.6, and the signature is valid.
- The app showed real figures of the hub, five releases and the names of the people.
- The dates below the chart stood too far right.
  Their correction was rendered in both languages at both window sizes: every date is centred under its day.

Not checked: clicks and pointer movement in the running app, real notifications, and a start after a reboot; the app does not start by itself.

## Alternatives considered

- **A subcommand of `agent-platform`** like `window install`: the Python package can only carry files below `src/agent_platform`, so the Swift sources would leave `native/`, exist twice or need a build step of their own.
- **Only the installed website:** it has no place in the menu bar and shows nothing while no window is open.
- **A download:** it needs a certificate, notarisation and an update path, for a few employees who have a checkout.
- **The course of the free share and an outlook:** earlier heads showed the last days as a chart with an estimated band for the next two.
  The person who gave the task removed both, so the app no longer reads that course and estimates nothing.

## Deviation from DESIGN.md

None.
