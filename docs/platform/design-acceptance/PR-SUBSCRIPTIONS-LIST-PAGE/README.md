# Design acceptance of PR-SUBSCRIPTIONS-LIST-PAGE: the list of the subscriptions on a page of its own

The pictures of the pages `/subscriptions` and `/subscriptions/all`, before and after pull request #2859 (the specification is [06-web.md](../../spec/06-web.md); the decision is section 12 of [ADR-796](../../adr/796-calm-pages.md)).
A record of its time: the pictures are not kept up to date afterwards.

**How they were made.**
With Playwright (Chromium) in a work VM: the two screens without the shell of the app, with the client's own stylesheet, built once from `develop` at `aab54d91` ("before") and once from the pull request ("after").
Both got the same answers of the test double of the hub: 18 subscriptions (15 of the person, two shared with the organization, one of the pool), two of them waiting for a login or a check, and three of the organization waiting for its admin.
All addresses and figures are made up.
Phone: 390 CSS px wide.
Tablet: 820 CSS px wide.
Desktop: 1440 CSS px wide.

**File names.**
`<01-overview|02-list|03-waiting>-<before|after>-<light|dark>-<phone|tablet|desktop>.png`.

## The overview `/subscriptions`

The organization's section and the list have left the page; "Waiting for you: 5" counts the own two and the organization's three.

| | Before | After |
|---|---|---|
| Phone, light | ![Before, light, phone](01-overview-before-light-phone.png) | ![After, light, phone](01-overview-after-light-phone.png) |
| Phone, dark | ![Before, dark, phone](01-overview-before-dark-phone.png) | ![After, dark, phone](01-overview-after-dark-phone.png) |
| Tablet, light | ![Before, light, tablet](01-overview-before-light-tablet.png) | ![After, light, tablet](01-overview-after-light-tablet.png) |
| Tablet, dark | ![Before, dark, tablet](01-overview-before-dark-tablet.png) | ![After, dark, tablet](01-overview-after-dark-tablet.png) |
| Desktop, light | ![Before, light, desktop](01-overview-before-light-desktop.png) | ![After, light, desktop](01-overview-after-light-desktop.png) |
| Desktop, dark | ![Before, dark, desktop](01-overview-before-dark-desktop.png) | ![After, dark, desktop](01-overview-after-dark-desktop.png) |

## The list `/subscriptions/all`

| | Before | After |
|---|---|---|
| Phone, light | ![Before, light, phone](02-list-before-light-phone.png) | ![After, light, phone](02-list-after-light-phone.png) |
| Phone, dark | ![Before, dark, phone](02-list-before-dark-phone.png) | ![After, dark, phone](02-list-after-dark-phone.png) |
| Tablet, light | ![Before, light, tablet](02-list-before-light-tablet.png) | ![After, light, tablet](02-list-after-light-tablet.png) |
| Tablet, dark | ![Before, dark, tablet](02-list-before-dark-tablet.png) | ![After, dark, tablet](02-list-after-dark-tablet.png) |
| Desktop, light | ![Before, light, desktop](02-list-before-light-desktop.png) | ![After, light, desktop](02-list-after-light-desktop.png) |
| Desktop, dark | ![Before, dark, desktop](02-list-before-dark-desktop.png) | ![After, dark, desktop](02-list-after-dark-desktop.png) |

## The waiting ones `/subscriptions/all?waiting=1`

| | Before | After |
|---|---|---|
| Phone, light | ![Before, light, phone](03-waiting-before-light-phone.png) | ![After, light, phone](03-waiting-after-light-phone.png) |
| Phone, dark | ![Before, dark, phone](03-waiting-before-dark-phone.png) | ![After, dark, phone](03-waiting-after-dark-phone.png) |
| Tablet, light | ![Before, light, tablet](03-waiting-before-light-tablet.png) | ![After, light, tablet](03-waiting-after-light-tablet.png) |
| Tablet, dark | ![Before, dark, tablet](03-waiting-before-dark-tablet.png) | ![After, dark, tablet](03-waiting-after-dark-tablet.png) |
| Desktop, light | ![Before, light, desktop](03-waiting-before-light-desktop.png) | ![After, light, desktop](03-waiting-after-light-desktop.png) |
| Desktop, dark | ![Before, dark, desktop](03-waiting-before-dark-desktop.png) | ![After, dark, desktop](03-waiting-after-dark-desktop.png) |
