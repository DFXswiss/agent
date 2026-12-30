# ADR-4509: A native macOS menu bar app

Status: Proposed (2026-12-30).
The open points below are decisions of the repository owner; nothing here allows them.

- [KONZEPT](../KONZEPT.md): [E-50](../KONZEPT.md#e-50), [E-58](../KONZEPT.md#e-58), [E-100](../KONZEPT.md#e-100), [E-101](../KONZEPT.md#e-101)
- Deviates from DESIGN.md: no
- Summary: `DFX Agent.app` shows in the menu bar of a Mac how much of the subscriptions is free, what becomes free next, who used how much, which urgencies are paused and which tasks wait for the person.
  It lies in `native/macos-menu-bar`, reads through the paired agent tool and is built on the Mac that uses it.
  It computes an outlook and other figures itself, which contradicts E-101 and is open for the owner.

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
   Who used how much, and the names of these people, it reads only while their page is shown; a failure of this read stays in its card.
   The names come from the member lists of the person's organizations and the person's own agents; anybody else is shown as "Name not known yet", never as an ID.
5. **Texts and kinds.**
   Both languages come from one catalog, `texts.json`; a text the web client has as well names its entry there, and a test compares the two.
   Kinds and their names come from `contracts/subscriptions/kinds.json` and the hub's answers ([ADR-3383](3383-one-registry-names-the-subscription-kinds.md)).
6. **Look.**
   Colours, number and time forms and the logo are those of the web client ([06-web.md](../spec/06-web.md) section 12).
   The glass material of macOS for the overview, the window and the switches is kept on purpose.
   The page My subscriptions follows `/subscriptions` of the website: the card "Model availability" with the share that is free now, the next releases and the totals per provider, then the course and the token use per hour on one time axis.
   Below stand who used how much and the distribution of the subscriptions, which that page does not have.

## Open for the repository owner

### Figures the app computes

E-101 and CONTRIBUTING.md ("The frontend shows what the database holds") forbid a client to compute a shown figure, total, count, order or state.
The app does so in these places, and each is a deviation until the owner decides:

1. The outlook: "probably x to y % free this time tomorrow", its band in the chart and the warning derived from it (`Outlook.swift`).
   The person who gave the task decided that it stays in the app; whether the repository accepts that is open.
2. The next five releases: their times, what each adds and what is free afterwards, read as the steps upwards of the hub's preview, whose lines the app weights to one of all providers (`Release.swift`, `Summary.swift`).
   The hub names only the next release and no list.
   A step that rounds to zero counts with the next one, and the preview leaves out held subscriptions after now, so the first step can contain that change too.
3. Which urgency is paused, for the overview and the notifications: the free share compared with the hub's thresholds (`Summary.swift`).
4. When the urgency "low" runs again, read from the same preview (`Summary.swift`).
5. The course of all providers together, weighted from the course of each provider (`Course.swift`).
6. The lowest free share over the organizations, which the thresholds are compared with (`Summary.swift`).
7. The tokens of today and the average per day over seven days, summed from the hub's hours (`Course.swift`).
8. The lowest and highest free share of a day in the table of the course (`Outlook.swift`).
9. How many subscriptions fall into each tenth of the distribution (`Histogram.swift`).
10. The tasks of several workgroups as one list, its orders, its filters and "20 more" (`Tasks.swift`, `AgentClient.swift`, `WindowState.swift`).
11. The last good values stay visible while the hub does not answer, marked as offline (`MenuBarStore.swift`), as do the rows of the people above the reason of a failed read.

Free shares, usable and total subscriptions, the tokens of an hour, the share and the order of the people, thresholds and the task counts are the hub's values.
The hub orders the people by their estimated part of the quota, so their tokens need not fall from row to row.
A stored value of the hub for 2 to 10 would remove these places; this change touches no route.

### Settings on the Mac

E-50 wants every setting on agent.dfx.swiss.
How often the app reads, which notifications it sends and what the last one was about lie in the preferences of the Mac.

### A download

A signed and notarised download, an updater and a release workflow are not part of this change and need a decision of their own.

## Consequences

- Every employee with a Mac and a checkout installs the app with one command, and updates it with the same one.
- CI neither builds nor tests the Swift code, since there is no macOS runner: a change of it is built and tested on a Mac by hand.
  The part without views also builds and runs its tests on Linux.
- Every running app reads the hub through the agent tool, every ten minutes unless its person chooses 5 or 30, and after a click when the values are older than a minute.
  The page My subscriptions adds the use of the people and, once, the member list of each organization.
- A first look after a start is slower, because titles are decrypted again.
- The sources use no SwiftUI macro whose plugin comes only with Xcode, such as `@State` in the SDK of macOS 27; `tests/platform/test_menu_bar_app.py` guards this.

### Measured on a Mac

The head `13c8185e1cdceb4a109db4d99a56110036d27777` was checked on macOS 27.3.1 with Swift 6.4.4:

- `swift test` ran 112 tests with 0 failures.
- With only the Command Line Tools selected, `make menu-bar-app` and `make menu-bar-app-uninstall` worked.
- Every page and the overview were rendered from demo data and looked at.

At the earlier head `877b436d682d70e9582126f33f3361f8dad48015` the data layer read the hub through `agent-platform`: summary, counts and course were there after 5 seconds.

Everything after `13c8185e…` is not built or seen on a Mac yet: the name `DFX Agent`, the rebuilt page My subscriptions, the releases and the card of the people.

## Alternatives considered

- **A subcommand of `agent-platform`** like `window install`: the Python package can only carry files below `src/agent_platform`, so the Swift sources would leave `native/`, exist twice or need a build step of their own.
- **Only the installed website:** it has no place in the menu bar and shows nothing while no window is open.
- **A download:** it needs a certificate, notarisation and an update path, for a few employees who have a checkout.
- **The outlook in the hub:** it would remove the first deviation; the person who gave the task ruled it out for this change.

## Deviation from DESIGN.md

None.
