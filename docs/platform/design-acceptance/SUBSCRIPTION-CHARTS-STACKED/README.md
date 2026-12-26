# Design acceptance of SUBSCRIPTION-CHARTS-STACKED: the two charts of the subscriptions one below the other

The pictures of the charts "Net free over time" and "Token use per hour" on the start page `/o/:org` and on "My subscriptions" `/subscriptions` ([ADR-1189](../../adr/1189-start-page-net-free.md) section 11; the specification is [06-web.md](../../spec/06-web.md)).
A record of its time: the pictures are not kept up to date afterwards.

**How they were made.**
With Chromium in a work VM: the built web client served by the hub test server (`scripts/hub_test_server.py`) with a fresh account, one connected subscription and 12 open tasks.
Sample values, not real ones: the course before "now" and the token use per hour with its three people, two of whom the account does not know, so the page calls them "Name not known yet".
The 12 tasks were set to wait for the person in the database of the test server, and the card of the devices was switched off.
For each picture the window is as high as the page, so that the frame's bar at the lower edge covers nothing.
Phone: 390 CSS px wide.
Tablet: 820 CSS px wide.
Desktop: 1440 CSS px wide.

**Measured in the same browser** (left and right edge in px of the window, the same for both charts of a page).

| | 390 px | 820 px | 1440 px |
|---|---|---|---|
| Start page | 50 to 340 | 50 to 770 | 372 to 1366 |
| My subscriptions | 74 to 340 | 74 to 770 | 396 to 1366 |

At 390 px and 820 px these edges are the edges of the card's content, each drawing is 128 px high, and "now" of both stands at the same x.
At 1440 px the value axis stands to the left of the plot, and each plot is 168 px high.
No page scrolls sideways at any of the three widths.

**Height of the start page at 1470 × 923**, both task cards filled, without the card of the devices:

| | `start_net_free` on | `start_net_free` off |
|---|---|---|
| Before (`develop` at `e52778e2`) | 1 774 px | 1 774 px |
| After | 2 493 px | 2 493 px |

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
