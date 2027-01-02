# ADR-4509: A native macOS menu bar app

Status: Proposed (2026-12-30).
It builds on [ADR-4570](https://github.com/DFXswiss/agent/pull/4570), whose figures it shows.

- [KONZEPT](../KONZEPT.md): [E-50](../KONZEPT.md#e-50), [E-58](../KONZEPT.md#e-58), [E-100](../KONZEPT.md#e-100), [E-101](../KONZEPT.md#e-101)
- Deviates from DESIGN.md: no
- Summary: `DFX Agent.app` shows in the menu bar of a Mac how much of the subscriptions is free, what becomes free next, who used how much, which urgencies are paused and which tasks wait for the person.
  It lies in `native/macos-menu-bar`, reads through the paired agent tool and is built on the Mac that uses it.
  The hub delivers every figure, order and total; the app shows them and computes none.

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
   The person who ordered the app chose the plain name for everything a person sees.
   It is also the short name under which a browser can install the website into the same folder: the install then stops, says so and leaves that app as it is.
3. **Installing.**
   `make menu-bar-app` runs `scripts/menu_bar_app.py`, which builds with Apple's Command Line Tools, signs ad hoc and installs; `make menu-bar-app-uninstall` removes the app.
   Both also remove a bundle named `DFX Agent Menu.app`, only when it carries exactly this identifier; the settings belong to the identifier and stay after an install.
   The script lies in `scripts/`, where the existing checks of lint, format and types cover it.
4. **Data.**
   The app runs reading commands of `agent-platform` and nothing else.
   It holds no credential, logs nothing, and keeps answers and decrypted titles in memory only.
   No read is answered from an earlier one: opening the overview or the window and every refresh read again.
   After a failed read the last values stay visible and marked with their time, as the web client does it ([06-web.md](../spec/06-web.md)); before a first answer there are none.
   Every refresh reads the ID of the paired agent and shows nothing before that answer.
   The summary and the counts are read beside it, so nobody waits for one command after the other; they count only when the ID is the one of the last read, which the app also remembers over a restart.
   At another ID, or without a remembered one, they are read after it, because an answer from before could belong to the former pairing.
   When the ID is another one, or a read says that the pairing ended, the app drops all of them and what the last notification was about, because the next pairing may belong to another person.
   The first ID after none was known counts as another one: what a page read until then is dropped as well, and an open page is read again.
   Nothing of a former pairing stays and nothing starts after a stop: both hold also when a refresh is stopped before, during or after the question for the ID, and also for a pairing the app only remembers from before a restart.
   A read that was stopped, or whose page was left, still counts for one thing: that the pairing it began with ended.
   A page that opens while the ID is asked for waits for the answer; without one it is not read, says that it could not be loaded, and "Reload" reads it.
   One place in the app decides what counts of a read that started beside the question for the ID, and no case keeps more than reading after the question would:

   | The ID | The read has values | The read says that the pairing ended | The read failed otherwise |
   | --- | --- | --- | --- |
   | is the known one | they are shown, and an open page is read | everything is dropped | the last values stay, marked with their time |
   | is another one | everything is dropped and read again | everything is dropped and read again | everything is dropped and read again |
   | cannot be read | they are dropped; the last values stay, marked with their time | everything is dropped | the last values stay, marked with their time |
   | is the known one or cannot be read, and the refresh was stopped | they are dropped, and nothing is started | everything is dropped, and nothing is started | the last values stay, and nothing is started |
   | is another one, and the refresh was stopped | everything is dropped, and nothing is started | everything is dropped, and nothing is started | everything is dropped, and nothing is started |

   At another ID the reads that began beside the question are ended, and both begin again at once.
   When the ID cannot be read, they are ended as well, also while they still wait for one of the three commands that run at a time, so that "Try again" starts a new refresh at once; only what one of them already said about an ended pairing still counts.
   An opening while the reads of a failed or stopped refresh still end begins the next refresh: it asks for the ID as soon as they ended, and the page that opened waits for that answer.

   macOS keeps a notification outside the app and shows it on a locked screen, so one about a question carries a fixed sentence and no title, like the push notifications of ADR-456.
   Who used how much, the names of these people, the tokens per hour and the lists of tasks it reads only while their page is shown, and drops them when the page is left; a failure of these reads stays in its place.
   The names come from the member lists of the person's organizations and the person's own agents; anybody else is shown as "Name not known yet", never as an ID.
5. **Figures.**
   The person who ordered the app decided that the hub delivers the values and the app only shows them, as E-101 and the rule "The frontend shows what the database holds" demand.
   No exception is asked for.
   - The next five releases, the paused urgencies with the lowest share and the time "low" runs again, the tokens of today and the average, and the counts of the distribution are the field `overview` of the summary, which the hub stores ([ADR-4570](https://github.com/DFXswiss/agent/pull/4570)).
     A hub that does not send the field yet leaves these parts and the chart of the tokens per hour out, whose days the field names: the app says so in one sentence each and computes nothing in their place.
     The hub renews the field in the background, so these figures can be up to five minutes older than the time the app names.
     A release whose time has come leaves the card by the clock; the others stay as the hub sent them.
   - The days are those of the hub's time zone; when the Mac stands in another one, the card names the zone.
     For a provider the hub names no sum for, the app says so and adds no hours up.
   - The tasks are a list per organization, each filtered, ordered and counted by `GET /v1/orgs/{org}/tasks`, with the hub's next page behind "Show 20 more".
     One order over several organizations, other orders and "n of m loaded" would be figures of the app, so they are left out.
     A refresh reads one page of the hub per organization, at most 200 tasks: a list opened further begins again with these.
   - Titles are sealed for the hub, so only the Mac can open and search them.
     The agent tool does both, as the web client does it in the browser ([ADR-455](455-jira-like-tickets.md)); a search shows at most 200 matches per organization and names no total.
   - A notification compares the urgencies and questions the hub names now with those it named before, and says what is new.
     It names the lowest share of the hub, and for several new questions no number.
     It knows the newest 200 questions per organization: where more wait, an older one that moves up again counts as new.
6. **Texts and kinds.**
   Both languages come from one catalog, `texts.json`; a text the web client has as well names its entry there, and a test compares the two.
   Kinds and their names come from `contracts/subscriptions/kinds.json` and the hub's answers ([ADR-3383](3383-one-registry-names-the-subscription-kinds.md)).
7. **Look.**
   Colours, number and time forms and the logo are those of the web client ([06-web.md](../spec/06-web.md) section 12).
   The glass material of macOS for the overview, the window and the switches is kept on purpose.
   The page My subscriptions follows a design of its own, which the person who ordered the app approved.
   Its head card shows the share that is free now as a ring, the next releases on a rail and a tile per provider; the light arc of the ring reaches to the share after the last release shown, or after the one under the pointer or the keyboard.
   Below stand the tokens per hour until now, who used how much and the distribution of the subscriptions.
8. **Motion.**
   The head card moves once when the page opens and once when a read brings another figure, and the light arc follows the pointer.
   A read that changes nothing starts nothing, and with "Reduce motion" every state is there at once.
   Only the clock of the system redraws the card once a minute while it is on the screen, because the times left count in minutes; nothing moves with it, and it stops with the page.

## Open for the repository owner

### Settings on the Mac

E-50 wants every setting on agent.dfx.swiss.
How often the app reads, which notifications it sends and what the last one was about lie in the preferences of the Mac.

### A download

A signed and notarised download, an updater and a release workflow are not part of this change and need a decision of their own.

## Consequences

- Every employee with a Mac and a checkout installs the app with one command, and updates it with the same one.
- CI neither builds nor tests the Swift code, since there is no macOS runner: a change of it is built and tested on a Mac by hand.
  The part without views also builds and runs its tests on Linux.
- Every running app reads the hub through the agent tool, every ten minutes unless its person chooses 5 or 30, and with every opening of the overview or the window.
  While the page My subscriptions is shown each of these reads adds the use of the people, the member list of each organization and the tokens per hour; while the page Tasks is shown it adds one list per organization.
- Titles are decrypted again with every read, so a list of tasks takes longer to appear than with kept titles.
  Up to nine are opened one by one; for more, one command opens the titles of the whole list.
- The sources use no SwiftUI macro whose plugin comes only with Xcode, such as `@State` in the SDK of macOS 27; `tests/platform/test_menu_bar_app.py` guards this.

### Measured on a Mac

The head `c6c4578d539a7001735ca88fe083bbc8cc0504f0`, which still computed figures itself, was checked on macOS 27.3.1: all 154 tests passed, install and uninstall worked with only the Command Line Tools and Python 3.9.6, the signature is valid, the app read real figures after 3 seconds, and every demo state was rendered in both languages without a failure.

The head `aa393b679a8211a36bc1d6094ace3ffde52052b3`, which shows the figures of the hub, was checked on the same system: all 140 tests passed, install and uninstall worked with only the Command Line Tools, and the signature is valid.
Every read of it waited for the ID of the paired agent.

The head `dc192258c39aa2602cb82b7006ccbd1583f12096`, whose reads start beside that question, was checked on a Mac with Apple silicon: all 146 tests passed, install and uninstall worked, the signature is valid, and every demo state was rendered in both languages.
Both heads ran in turn on this Mac under high load, with the real hub, six times each; the table names the mean seconds until a value was visible.

| Start | Value | `aa393b67` | `dc192258` |
| --- | --- | --- | --- |
| Restart with a remembered pairing | subscriptions | 4.8 | 3.3 |
| Restart with a remembered pairing | counts | 2.9 | 1.5 |
| Restart with a remembered pairing | whole refresh with the questions | 9.9 | 7.6 |
| Very first start | subscriptions | 4.6 | 4.6 |
| Very first start | counts | 2.8 | 2.7 |

One command took about 1 second, half of it the start of the agent tool.

The head `5bd570b439b6d13ac2ca5a05c9c102b572a41497`, whose window keeps its smallest size after it is opened again, was built and tested on macOS 27.3 with Apple silicon and Swift 6.4.4: `swift build` is fine, and `swift test` ran 169 tests with 0 failures.
Before this change, `develop` at `fff408eca10fe80b09c8e770ded0c3c5caf27c36` had 4 failed assertions in 2 of 169 tests on the same Mac.
For this head the app was not installed and no demo state was rendered.

Not checked: clicks and pointer movement in the running app, real notifications, and a start after a reboot; the app does not start by itself.

## Alternatives considered

- **A subcommand of `agent-platform`** like `window install`: the Python package can only carry files below `src/agent_platform`, so the Swift sources would leave `native/`, exist twice or need a build step of their own.
- **Only the installed website:** it has no place in the menu bar and shows nothing while no window is open.
- **A download:** it needs a certificate, notarisation and an update path, for a few employees who have a checkout.
- **The course of the free share and an outlook:** the last days as a chart with an estimated band for the next two would add a figure the hub does not hold.
  The person who ordered the app wants neither, so the app reads no course and estimates nothing.

## Deviation from DESIGN.md

None.
