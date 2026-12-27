# Design acceptance of PR-SUBSCRIPTIONS-LIST-PAGE: the list of the subscriptions on a page of its own

The pictures of the pages `/subscriptions`, `/subscriptions/all` and `/subscriptions/orgs`, before and after pull request #2859 (the specification is [06-web.md](../../spec/06-web.md); the decision is section 13 of [ADR-796](../../adr/796-calm-pages.md)).
A record of its time: the pictures are not kept up to date afterwards.

**How they were made.**
With Playwright (Chromium) in a work VM: the screens without the shell of the app, with the client's own stylesheet, built once from `develop` at `aab54d91` ("before") and once from the pull request ("after").
Both got made-up answers of the test double of the hub, whose figures differ in detail between the two: 18 subscriptions (15 of the person, two shared with the organization, one of the pool), two of them waiting for a login or a check, and three of the organization waiting for its admin.
Phone: 390 CSS px wide.
Tablet: 820 CSS px wide.
Desktop: 1440 CSS px wide.

**File names.**
`<01-overview|02-list|03-waiting>-<before|after>-<light|dark>-<phone|tablet|desktop>.png`, and `04-organizations-after-<light|dark>-<phone|tablet|desktop>.png` for the page that is new.

## The overview `/subscriptions`

The organization's section and the list have left the page.
Two links in red name what waits: the own two on the list, and the way to those of the organization.
The pictures are older than [#2851](https://github.com/DFXswiss/agent/pull/2851), which sets the token use per hour below the course on the desktop as well; there they still show the two charts side by side.
They are also older than [#2822](https://github.com/DFXswiss/agent/pull/2822), which puts what a category holds behind the i symbol beside its name; there the sentence still stands below the name.
And they are older than the wording of the first red link, which now says "Action needed" ("Handlung nötig"); there it still says "Waiting for you" ("Wartet auf dich").

| | Before | After |
|---|---|---|
| Phone, light | ![Before, light, phone](01-overview-before-light-phone.png) | ![After, light, phone](01-overview-after-light-phone.png) |
| Phone, dark | ![Before, dark, phone](01-overview-before-dark-phone.png) | ![After, dark, phone](01-overview-after-dark-phone.png) |
| Tablet, light | ![Before, light, tablet](01-overview-before-light-tablet.png) | ![After, light, tablet](01-overview-after-light-tablet.png) |
| Tablet, dark | ![Before, dark, tablet](01-overview-before-dark-tablet.png) | ![After, dark, tablet](01-overview-after-dark-tablet.png) |
| Desktop, light | ![Before, light, desktop](01-overview-before-light-desktop.png) | ![After, light, desktop](01-overview-after-light-desktop.png) |
| Desktop, dark | ![Before, dark, desktop](01-overview-before-dark-desktop.png) | ![After, dark, desktop](01-overview-after-dark-desktop.png) |

## The list `/subscriptions/all`

One list with every subscription, and no second list or total beside it.
The pictures of the list, also of the waiting ones, are older than the provider behind the name of every row ([#3222](https://github.com/DFXswiss/agent/pull/3222)); there it is missing.

| | Before | After |
|---|---|---|
| Phone, light | ![Before, light, phone](02-list-before-light-phone.png) | ![After, light, phone](02-list-after-light-phone.png) |
| Phone, dark | ![Before, dark, phone](02-list-before-dark-phone.png) | ![After, dark, phone](02-list-after-dark-phone.png) |
| Tablet, light | ![Before, light, tablet](02-list-before-light-tablet.png) | ![After, light, tablet](02-list-after-light-tablet.png) |
| Tablet, dark | ![Before, dark, tablet](02-list-before-dark-tablet.png) | ![After, dark, tablet](02-list-after-dark-tablet.png) |
| Desktop, light | ![Before, light, desktop](02-list-before-light-desktop.png) | ![After, light, desktop](02-list-after-light-desktop.png) |
| Desktop, dark | ![Before, dark, desktop](02-list-before-dark-desktop.png) | ![After, dark, desktop](02-list-after-dark-desktop.png) |

## The waiting ones `/subscriptions/all?waiting=1`

The same list with the own two that wait, as many as the overview says.

| | Before | After |
|---|---|---|
| Phone, light | ![Before, light, phone](03-waiting-before-light-phone.png) | ![After, light, phone](03-waiting-after-light-phone.png) |
| Phone, dark | ![Before, dark, phone](03-waiting-before-dark-phone.png) | ![After, dark, phone](03-waiting-after-dark-phone.png) |
| Tablet, light | ![Before, light, tablet](03-waiting-before-light-tablet.png) | ![After, light, tablet](03-waiting-after-light-tablet.png) |
| Tablet, dark | ![Before, dark, tablet](03-waiting-before-dark-tablet.png) | ![After, dark, tablet](03-waiting-after-dark-tablet.png) |
| Desktop, light | ![Before, light, desktop](03-waiting-before-light-desktop.png) | ![After, light, desktop](03-waiting-after-light-desktop.png) |
| Desktop, dark | ![Before, dark, desktop](03-waiting-before-dark-desktop.png) | ![After, dark, desktop](03-waiting-after-dark-desktop.png) |

## The organizations' subscriptions `/subscriptions/orgs`

The three of the organization that wait for its admin, with their actions; before, they stood as a section on the overview.

| | Light | Dark |
|---|---|---|
| Phone | ![Light, phone](04-organizations-after-light-phone.png) | ![Dark, phone](04-organizations-after-dark-phone.png) |
| Tablet | ![Light, tablet](04-organizations-after-light-tablet.png) | ![Dark, tablet](04-organizations-after-dark-tablet.png) |
| Desktop | ![Light, desktop](04-organizations-after-light-desktop.png) | ![Dark, desktop](04-organizations-after-dark-desktop.png) |
