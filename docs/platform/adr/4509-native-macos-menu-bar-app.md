# ADR-4509: A native macOS menu bar app

Status: Proposed (2026-12-30).
The open points below are decisions of the repository owner; nothing here allows them.

- [KONZEPT](../KONZEPT.md): [E-50](../KONZEPT.md#e-50), [E-58](../KONZEPT.md#e-58), [E-100](../KONZEPT.md#e-100), [E-101](../KONZEPT.md#e-101)
- Deviates from DESIGN.md: no
- Summary: `DFX Agent Menu.app` shows in the menu bar of a Mac how much of the subscriptions is free, which urgencies are paused and which tasks wait for the person.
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
   The app is `DFX Agent Menu.app` with the identifier `swiss.dfx.agent.menu`, beside `DFX Agent Link.app` with `swiss.dfx.agent.link`.
   The plain name `DFX Agent` is taken: it is the short name under which a browser installs the website into the same folder.
3. **Installing.**
   `make menu-bar-app` runs `scripts/menu_bar_app.py`, which builds with Apple's Command Line Tools, signs ad hoc and installs; `make menu-bar-app-uninstall` removes the app.
   The script lies in `scripts/`, where the existing checks of lint, format and types cover it.
4. **Data.**
   The app runs reading commands of `agent-platform` and nothing else.
   It holds no credential, logs nothing, and keeps answers and decrypted titles in memory only.
5. **Texts and kinds.**
   Both languages come from one catalog, `texts.json`; a text the web client has as well names its entry there, and a test compares the two.
   Kinds and their names come from `contracts/subscriptions/kinds.json` and the hub's answers ([ADR-3383](3383-one-registry-names-the-subscription-kinds.md)).
6. **Look.**
   Colours, number and time forms and the logo are those of the web client ([06-web.md](../spec/06-web.md) section 12).
   The glass material of macOS for the overview, the window and the switches is kept on purpose.

## Open for the repository owner

### Figures the app computes

E-101 and CONTRIBUTING.md ("The frontend shows what the database holds") forbid a client to compute a shown figure, total, count, order or state.
The app does so in these places, and each is a deviation until the owner decides:

1. The outlook: "probably x to y % free this time tomorrow", its band in the chart and the warning derived from it (`Outlook.swift`).
   The person who gave the task decided that it stays in the app; whether the repository accepts that is open.
2. Which urgency is paused: the free share compared with the hub's thresholds, also for notifications (`Summary.swift`).
3. When the urgency "low" runs again, read from the hub's preview of the coming hours (`Summary.swift`).
4. The course of all providers together, weighted from the course of each provider (`Course.swift`).
5. The lowest free share over the organizations, which the thresholds are compared with (`Summary.swift`).
6. Tokens per day and their average over seven days, summed from the hub's hours (`Course.swift`).
7. The lowest and highest free share of a day in the table of the course (`Outlook.swift`).
8. How many subscriptions fall into each tenth of the distribution (`Histogram.swift`).
9. The tasks of several workgroups as one list, its orders, its filters and "20 more" (`Tasks.swift`, `AgentClient.swift`, `WindowState.swift`).
10. The last good values stay visible while the hub does not answer, marked as offline (`MenuBarStore.swift`).

Free shares, usable and total subscriptions, thresholds and the task counts are the hub's values.
A stored value of the hub for 2 to 9 would remove these places; this change touches no route.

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
- A first look after a start is slower, because titles are decrypted again.
- The sources use no SwiftUI macro whose plugin comes only with Xcode, such as `@State` in the SDK of macOS 27; `tests/platform/test_menu_bar_app.py` guards this.

### Measured on a Mac

The head `877b436d682d70e9582126f33f3361f8dad48015` was checked on macOS 27.3.1 with Swift 6.4.4:

- With Xcode selected, `swift build -c release` ended without error and `swift test` ran 111 tests with 0 failures.
- The data layer read the hub through `agent-platform`: summary, counts and course were there after 5 seconds.
- Every page and the overview were rendered from demo data in both languages and looked at.
- With only the Command Line Tools selected the build failed, because `@State` is a macro there.
  The change after that head replaces it; this section says nothing about a later head.

## Alternatives considered

- **A subcommand of `agent-platform`** like `window install`: the Python package can only carry files below `src/agent_platform`, so the Swift sources would leave `native/`, exist twice or need a build step of their own.
- **Only the installed website:** it has no place in the menu bar and shows nothing while no window is open.
- **A download:** it needs a certificate, notarisation and an update path, for a few employees who have a checkout.
- **The outlook in the hub:** it would remove the first deviation; the person who gave the task ruled it out for this change.

## Deviation from DESIGN.md

None.
