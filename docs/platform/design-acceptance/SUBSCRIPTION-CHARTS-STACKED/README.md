# Design acceptance of SUBSCRIPTION-CHARTS-STACKED: the two charts of the subscriptions one below the other

The pictures of the charts "Net free over time" and "Token use per hour" on the start page `/o/:org` and on "My subscriptions" `/subscriptions` ([ADR-1189](../../adr/1189-start-page-net-free.md) section 11; the specification is [06-web.md](../../spec/06-web.md)).
A record of its time: the pictures are not kept up to date afterwards.

**How they were made.**
With Playwright (Chromium) in a work VM: the two screens with the client's own stylesheet and the fixture answers of `web/tests/ui/start-net-free.test.tsx`, without the app's frame, with a fixed clock.
The fixture answers no task list, so the two task cards of the start page show their error line; that is no state of this change.
Phone: 390 CSS px wide.
Tablet: 820 CSS px wide.
Desktop: 1440 CSS px wide.

**Measured in the same browser.**
At 1440 px the plots of both charts begin at the same x and have the same width: 138 px and 1228 px on the start page, 162 px and 1204 px on "My subscriptions", also after the range was switched to 7 days.
At 820 px and 390 px the two small drawings begin at the same x and are both 120 px wide.
No page scrolls sideways at any of the three widths.

**File names.**
`<number>-<page>-<light|dark>-<phone|tablet|desktop>.png`.

| | Light | Dark |
|---|---|---|
| Start page, phone | ![Start page, light, phone](01-start-page-light-phone.png) | ![Start page, dark, phone](01-start-page-dark-phone.png) |
| Start page, tablet | ![Start page, light, tablet](01-start-page-light-tablet.png) | ![Start page, dark, tablet](01-start-page-dark-tablet.png) |
| Start page, desktop | ![Start page, light, desktop](01-start-page-light-desktop.png) | ![Start page, dark, desktop](01-start-page-dark-desktop.png) |
| My subscriptions, phone | ![My subscriptions, light, phone](02-ai-subscriptions-light-phone.png) | ![My subscriptions, dark, phone](02-ai-subscriptions-dark-phone.png) |
| My subscriptions, tablet | ![My subscriptions, light, tablet](02-ai-subscriptions-light-tablet.png) | ![My subscriptions, dark, tablet](02-ai-subscriptions-dark-tablet.png) |
| My subscriptions, desktop | ![My subscriptions, light, desktop](02-ai-subscriptions-light-desktop.png) | ![My subscriptions, dark, desktop](02-ai-subscriptions-dark-desktop.png) |
