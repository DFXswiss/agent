# native/macos-menu-bar – the macOS menu bar app of agent.dfx.swiss

`DFX Agent.app` shows in the menu bar how much of the subscriptions of DFX Workspace is free and how many tasks wait for you.
A click opens a small overview; from there a window with the pages My subscriptions, Tasks and Settings opens.
[ADR-4509](../../docs/platform/adr/4509-native-macos-menu-bar-app.md) holds the decisions and the open points.

## Install

The app needs macOS 15 or later, Apple's Command Line Tools 16 or later (`xcode-select --install`) and a checkout of this repository.
In the root of the checkout:

```sh
make menu-bar-app              # build, sign ad hoc, put into ~/Applications, open
make menu-bar-app-uninstall    # end the app and remove it with its settings
```

- Run the first command again to install a newer version.
  It also removes the app under an earlier name, `DFX Agent Menu.app`, when that bundle has the identifier `swiss.dfx.agent.menu`; the settings stay.
- The app reads through the agent tool: pair this Mac once with `agent-platform pair --hub https://agent.dfx.swiss --name "<name>"`, as for every other use of the tool.
  It looks for the tool at `~/.local/bin/agent-platform` and `~/.agent-platform-venv/bin/agent-platform`.
- The app does not start by itself after a login; add it under System Settings > General > Login Items when you want that.
- Without the Command Line Tools macOS itself offers to install them as soon as `make` runs; the script names the command as well.

A Mac trusts an app it built itself, so this needs no notarisation.
There is no download, no updater and no release workflow; a signed and notarised download needs a decision of its own.

## What it reads and keeps

- It runs `agent-platform` with reading commands only and shows the hub's figures, orders and totals as they are; it computes none of them.
  Signing in, keys and requests stay in that tool; the app holds no credential.
- The next releases, the paused urgencies, the tokens of today and the average, and the distribution come from the field `overview` of the hub's summary ([ADR-4570](https://github.com/DFXswiss/agent/pull/4570)).
  A hub that does not send the field yet leaves these parts and the chart of the tokens per hour out, and the app says so in their place.
- Days and hours of the token use are those of the hub's time zone; the card names the zone when the Mac stands in another one.
- Answers and decrypted task titles stay in memory and are gone when the app or the pairing ends; every refresh asks whether the pairing is still the same and shows nothing before that answer.
  No read is answered from an earlier one.
  After a failed read the last values stay visible, marked with their time, as in the web client.
  A notification about a question names no title, because macOS keeps it outside the app.
- The tokens per hour, who used how many of them, the names of these people and the lists of tasks it reads only while their page is shown, and drops them when the page is left.
  The names stand in no error text.
- The hub cannot search a title, because titles are sealed for it; the agent tool opens and compares them on the Mac, at most 200 matches per organization.
- Its settings (how often it reads, which notifications it sends, what the last notification was about and with which pairing) lie in the preferences of `swiss.dfx.agent.menu` on this Mac.
- It logs nothing.

## Files

- Directory: `Sources/MenuBar/Model`
  - Content: the answers of the hub, among them the figures it keeps for a small view (`Overview.swift`), and what a new notification is (`Notice.swift`)
- Directory: `Sources/MenuBar/Texts`, file `texts.json`
  - Content: the one catalog of both languages, and the forms of numbers and times; `web` names the entry of the web client a text equals
- Directory: `Sources/MenuBar/Data`
  - Content: the calls of `agent-platform`, the state of the app, what each card shows, the values of the motion (`HeadModel.swift`), the notifications and the demo data
- Directory: `Sources/MenuBar/Views`, `Sources/MenuBar/App`
  - Content: SwiftUI views; status item, overview and window (AppKit)
- Directory: `Sources/DFXAgentMenu`
  - Content: the program, which only starts the app
- File: `scripts/menu_bar_app.py`
  - Content: install and uninstall

Subscription kinds and their names come from `contracts/subscriptions/kinds.json` and the hub's answers; no Swift file names one.

## Develop and test

```sh
cd native/macos-menu-bar
swift build
swift test                                                            # needs XCTest, which comes with Xcode
DFX_AGENT_MENU_DEMO=1 DFX_AGENT_MENU_OPEN=overview swift run DFXAgentMenu
```

- `DFX_AGENT_MENU_DEMO=1` shows invented data and calls nothing.
- `DFX_AGENT_MENU_STATE` chooses them: `live` (default), `big` (more than ten people, action needed), `low` (one person), `quiet` (no release, nobody used anything), `offline` (also the use of the people failed) or `unpaired`.
- `DFX_AGENT_MENU_OPEN` opens `overview`, `subscriptions`, `tasks` or `settings` at the start.
- On Linux the package leaves out `Views`, `App` and the tests in `Tests/MenuBarTests/Mac`; everything else builds and is tested there with a Swift toolchain.
- CI builds and tests no Swift: the platform has no macOS runner.
  `tests/platform/test_menu_bar_app.py` tests the install script and compares the texts with the catalogs of the web client.
