# Design acceptance of MERGE-TREE: the conditions of the hub's merge as a tree

The pictures of the card "Merge by the hub" on the page of a pull request with every condition of the merge as a tree ([contracts/changes/HUB-MERGE-REQUESTS.md](../../../../contracts/changes/HUB-MERGE-REQUESTS.md), "The tree of the merge conditions").
A record of its time: the pictures are not kept up to date afterwards.

**How they were made.**
With Playwright (Chromium) in a work VM: the component `MergeRequestSection` with the client's own stylesheet and invented answers of the test double of the hub in the form of the route's contract.
Desktop: 1280 CSS px wide.
Phone: 360 CSS px wide.
The language is German, except in picture 12.

**File names.**
`<number>-<state>-<light|dark>-<desktop|phone>.png`.

## Closed and opened

| | Light | Dark |
|---|---|---|
| Closed, desktop | ![Closed, light, desktop](01-closed-light-desktop.png) | ![Closed, dark, desktop](01-closed-dark-desktop.png) |
| Opened, desktop | ![Opened, light, desktop](02-opened-light-desktop.png) | ![Opened, dark, desktop](02-opened-dark-desktop.png) |
| Closed, phone | ![Closed, light, phone](01-closed-light-phone.png) | ![Closed, dark, phone](01-closed-dark-phone.png) |
| Opened to the lowest level, phone | ![Opened, light, phone](05-merge-blocker-light-phone.png) | ![Opened, dark, phone](05-merge-blocker-dark-phone.png) |

## The other states

| State | Picture |
|---|---|
| Every condition holds | ![Every condition holds](03-all-met-light-desktop.png) |
| A check runs, opened to its single fact | ![A check runs](04-running-light-desktop.png) |
| A merge blocker of Review 2, a conflict and a draft | ![A merge blocker](05-merge-blocker-light-desktop.png) |
| Forty checks, in groups of at most ten | ![Forty checks](06-forty-checks-light-desktop.png) |
| A new commit the hub has not judged yet | ![Unknown](07-unknown-light-desktop.png) |
| The hub merges | ![The hub merges](08-merging-light-desktop.png) |
| Merged | ![Merged](09-merged-light-desktop.png) |
| The merge failed | ![The merge failed](10-failed-light-desktop.png) |
| Only the open conditions | ![Only the open conditions](11-only-open-light-desktop.png) |
| English | ![English](12-english-light-desktop.png) |
