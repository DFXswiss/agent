# Design acceptance of RELEASE-REVIEWS: the two reviews of a release

The pictures of the section "Reviews of this release" on the page of an open release pull request, with its rows "Release-Review" and "Security-Review" (the specification is [06-web.md](../../spec/06-web.md), section 5.6b).
A record of its time: the pictures show the web client as pull request #2855 built it and are not kept up to date afterwards.

**How they were made.**
With Playwright (Chromium) in a work VM: the page `PullDeepLinkScreen` with the client's own stylesheet, without the app shell, and invented answers of the test double of the hub in the form of the route's contract.
A task links the pull request, and the row of the hub names it as `staging` -> `main`: only then does the page ask for the reviews.
The test double gives no details of that task, so the card of the responsible task says "Die Angaben des Tasks waren nicht Teil der Antwort"; that line does not belong to the section.
The language is German.
Phone: 390 CSS px wide.
Tablet: 768 CSS px wide.
Desktop: 1440 CSS px wide.

**File names.**
`<number>-<state>-<light|dark>-<phone|tablet|desktop>.png`.

## Not started with its button, and running

| | Light | Dark |
|---|---|---|
| Phone | ![Phone, light](01-not-started-and-running-light-phone.png) | ![Phone, dark](01-not-started-and-running-dark-phone.png) |
| Tablet | ![Tablet, light](01-not-started-and-running-light-tablet.png) | ![Tablet, dark](01-not-started-and-running-dark-tablet.png) |
| Desktop | ![Desktop, light](01-not-started-and-running-light-desktop.png) | ![Desktop, dark](01-not-started-and-running-dark-desktop.png) |

## Passed, and not passed with 3 blocking findings and the link to the report

| | Light | Dark |
|---|---|---|
| Phone | ![Phone, light](02-passed-and-not-passed-light-phone.png) | ![Phone, dark](02-passed-and-not-passed-dark-phone.png) |
| Tablet | ![Tablet, light](02-passed-and-not-passed-light-tablet.png) | ![Tablet, dark](02-passed-and-not-passed-dark-tablet.png) |
| Desktop | ![Desktop, light](02-passed-and-not-passed-light-desktop.png) | ![Desktop, dark](02-passed-and-not-passed-dark-desktop.png) |

## Outdated with the commit of the old result, and not finished

| | Light | Dark |
|---|---|---|
| Phone | ![Phone, light](03-outdated-and-not-finished-light-phone.png) | ![Phone, dark](03-outdated-and-not-finished-dark-phone.png) |
| Tablet | ![Tablet, light](03-outdated-and-not-finished-light-tablet.png) | ![Tablet, dark](03-outdated-and-not-finished-dark-tablet.png) |
| Desktop | ![Desktop, light](03-outdated-and-not-finished-light-desktop.png) | ![Desktop, dark](03-outdated-and-not-finished-dark-desktop.png) |

## For a person without a release grant: the states, no button

| | Light | Dark |
|---|---|---|
| Phone | ![Phone, light](04-without-release-grant-light-phone.png) | ![Phone, dark](04-without-release-grant-dark-phone.png) |
| Tablet | ![Tablet, light](04-without-release-grant-light-tablet.png) | ![Tablet, dark](04-without-release-grant-dark-tablet.png) |
| Desktop | ![Desktop, light](04-without-release-grant-light-desktop.png) | ![Desktop, dark](04-without-release-grant-dark-desktop.png) |

## A start refused because the release has a new head

| | Light | Dark |
|---|---|---|
| Phone | ![Phone, light](05-start-refused-light-phone.png) | ![Phone, dark](05-start-refused-dark-phone.png) |
| Tablet | ![Tablet, light](05-start-refused-light-tablet.png) | ![Tablet, dark](05-start-refused-dark-tablet.png) |
| Desktop | ![Desktop, light](05-start-refused-light-desktop.png) | ![Desktop, dark](05-start-refused-dark-desktop.png) |

## The hub does not know the state of `main` yet

| | Light | Dark |
|---|---|---|
| Phone | ![Phone, light](06-main-unknown-light-phone.png) | ![Phone, dark](06-main-unknown-dark-phone.png) |
| Tablet | ![Tablet, light](06-main-unknown-light-tablet.png) | ![Tablet, dark](06-main-unknown-dark-tablet.png) |
| Desktop | ![Desktop, light](06-main-unknown-light-desktop.png) | ![Desktop, dark](06-main-unknown-dark-desktop.png) |

## The states could not be read

| | Light | Dark |
|---|---|---|
| Phone | ![Phone, light](07-read-failed-light-phone.png) | ![Phone, dark](07-read-failed-dark-phone.png) |
| Tablet | ![Tablet, light](07-read-failed-light-tablet.png) | ![Tablet, dark](07-read-failed-dark-tablet.png) |
| Desktop | ![Desktop, light](07-read-failed-light-desktop.png) | ![Desktop, dark](07-read-failed-dark-desktop.png) |
