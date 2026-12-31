# Design acceptance of LISTS-VIEWS-TIMES: the order controls and the waiting state

The pictures of the order controls that pull request #4780 added to list pages, and of the waiting state of an order by name or title, as pull request #4901 left them.
A record of its time: the pictures are not kept up to date afterwards.

**How they were made.**
With Playwright (Chromium) in a work VM: the production build of the web client, served by the real hub of `scripts/hub_test_server.py` on a database of its own.
A test person made for the pictures was signed in; every name, task, work log and rule is simulated.
For the waiting state the script held back the further pages of the list; every answer is the hub's own.
They were made at 390 x 844, 820 x 1180 and 1440 x 900 CSS px, each light and dark, and no page was wider than its window.

**File names.**
`<number>-<page>-<phone|tablet|desktop>-<light|dark>.png`.

- Pictures: `01-work-logs-oldest`
  - Screen: `/o/:org/t/:task/worklogs?sort=oldest`
  - What it shows: the first of 205 work logs, the oldest first
- Pictures: `02-work-logs-by-name-waiting`
  - Screen: `/o/:org/t/:task/worklogs?sort=name`
  - What it shows: the order by name while the second page is still being read: the list keeps the hub's order and says so
- Pictures: `03-rule-runs-oldest`
  - Screen: `/o/:org/t/:task/rule-runs?sort=oldest`
  - What it shows: the runs of a rule on a task, the oldest first
- Pictures: `04-situation-by-title-waiting`
  - Screen: `/o/:org/situation?show=todo&sort=title`
  - What it shows: 55 tasks of a situation while the second page is still being read; the phone is scrolled to the list
- Pictures: `05-situation-by-title`
  - Screen: `/o/:org/situation?show=todo&sort=title`
  - What it shows: the same tasks by title, once the whole list is there; the phone is scrolled to the list
- Pictures: `06-market-prices-oldest`
  - Screen: `/o/:org/billing/market-prices?sort=oldest`
  - What it shows: the collected market prices, the oldest first

## Work logs, the oldest first

| Width | Light | Dark |
|---|---|---|
| 390 px | ![Work logs, 390 px, light](01-work-logs-oldest-phone-light.png) | ![Work logs, 390 px, dark](01-work-logs-oldest-phone-dark.png) |
| 820 px | ![Work logs, 820 px, light](01-work-logs-oldest-tablet-light.png) | ![Work logs, 820 px, dark](01-work-logs-oldest-tablet-dark.png) |
| 1440 px | ![Work logs, 1440 px, light](01-work-logs-oldest-desktop-light.png) | ![Work logs, 1440 px, dark](01-work-logs-oldest-desktop-dark.png) |

## Work logs by name, waiting

| Width | Light | Dark |
|---|---|---|
| 390 px | ![Work logs waiting, 390 px, light](02-work-logs-by-name-waiting-phone-light.png) | ![Work logs waiting, 390 px, dark](02-work-logs-by-name-waiting-phone-dark.png) |
| 820 px | ![Work logs waiting, 820 px, light](02-work-logs-by-name-waiting-tablet-light.png) | ![Work logs waiting, 820 px, dark](02-work-logs-by-name-waiting-tablet-dark.png) |
| 1440 px | ![Work logs waiting, 1440 px, light](02-work-logs-by-name-waiting-desktop-light.png) | ![Work logs waiting, 1440 px, dark](02-work-logs-by-name-waiting-desktop-dark.png) |

## Runs of rules, the oldest first

| Width | Light | Dark |
|---|---|---|
| 390 px | ![Runs of rules, 390 px, light](03-rule-runs-oldest-phone-light.png) | ![Runs of rules, 390 px, dark](03-rule-runs-oldest-phone-dark.png) |
| 820 px | ![Runs of rules, 820 px, light](03-rule-runs-oldest-tablet-light.png) | ![Runs of rules, 820 px, dark](03-rule-runs-oldest-tablet-dark.png) |
| 1440 px | ![Runs of rules, 1440 px, light](03-rule-runs-oldest-desktop-light.png) | ![Runs of rules, 1440 px, dark](03-rule-runs-oldest-desktop-dark.png) |

## A situation by title, waiting

| Width | Light | Dark |
|---|---|---|
| 390 px | ![Situation waiting, 390 px, light](04-situation-by-title-waiting-phone-light.png) | ![Situation waiting, 390 px, dark](04-situation-by-title-waiting-phone-dark.png) |
| 820 px | ![Situation waiting, 820 px, light](04-situation-by-title-waiting-tablet-light.png) | ![Situation waiting, 820 px, dark](04-situation-by-title-waiting-tablet-dark.png) |
| 1440 px | ![Situation waiting, 1440 px, light](04-situation-by-title-waiting-desktop-light.png) | ![Situation waiting, 1440 px, dark](04-situation-by-title-waiting-desktop-dark.png) |

## A situation by title

| Width | Light | Dark |
|---|---|---|
| 390 px | ![Situation by title, 390 px, light](05-situation-by-title-phone-light.png) | ![Situation by title, 390 px, dark](05-situation-by-title-phone-dark.png) |
| 820 px | ![Situation by title, 820 px, light](05-situation-by-title-tablet-light.png) | ![Situation by title, 820 px, dark](05-situation-by-title-tablet-dark.png) |
| 1440 px | ![Situation by title, 1440 px, light](05-situation-by-title-desktop-light.png) | ![Situation by title, 1440 px, dark](05-situation-by-title-desktop-dark.png) |

## Market prices, the oldest first

| Width | Light | Dark |
|---|---|---|
| 390 px | ![Market prices, 390 px, light](06-market-prices-oldest-phone-light.png) | ![Market prices, 390 px, dark](06-market-prices-oldest-phone-dark.png) |
| 820 px | ![Market prices, 820 px, light](06-market-prices-oldest-tablet-light.png) | ![Market prices, 820 px, dark](06-market-prices-oldest-tablet-dark.png) |
| 1440 px | ![Market prices, 1440 px, light](06-market-prices-oldest-desktop-light.png) | ![Market prices, 1440 px, dark](06-market-prices-oldest-desktop-dark.png) |
