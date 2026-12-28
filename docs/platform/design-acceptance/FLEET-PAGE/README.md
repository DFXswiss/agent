# Design acceptance of FLEET-PAGE: one state, one load figure and charts on Platform, Fleet

The pictures of the platform overview and of the page of one device after pull request #3035 ([contracts/changes/FLEET-STATE.md](../../../../contracts/changes/FLEET-STATE.md); the specification is [06-web.md section 7.6](../../spec/06-web.md)).
A record of its time: the pictures show the web client as pull request #3035 built it and are not kept up to date afterwards.

**How they were made.**
With Playwright (Chromium) in a work VM, against the real screens of the web client rendered over the org world of its unit tests (`web/tests/core/org/world.ts`, `web/tests/ui/org-world.tsx`), without the app shell, in a frame of the app's content width (1184 px).
They were taken again after develop was merged into the branch at `4a9f05bc`, which put the notes on the source of the figures behind the (i) symbols of the headings.
The answers of `GET /v1/platform/fleet`, `GET /v1/platform/fleet/series` and `GET /v1/platform/fleet/{device}/series` are made-up data in the form of the contracts, seven devices with the neutral names `runner-01` to `runner-07`.
The data show every state once or more: four devices online, one restricted (its runner below the minimum version), one paused and one offline.
One online device has a load figure that is not fresh, so its figure is greyed with "(last report)".
The series cover 24 hours in steps of 5 minutes, the newest step not computed yet, with a gap of an hour in which no device reported.
The charts are opened through the address (`?charts=1`).
Since the owner's order of 2026-12-26 ("Here I miss the charts", an exception to calm-page rule C6) the charts of the overview stand open at load without that address, as in `01-overview`; a person can still close them (`?charts=0`).
The charts on the page of one device stay closed by default; `02-device` shows them opened through the address.
The pictures `01-overview` were taken once more after Review 1 of `01999b3e`, which asked the page with its charts open to keep calm-page rule C2.
They show the overview as it is since: two compact charts with plots 120 px high, the range switch on the line of the heading, the device counts in the data table of the load chart, and the first five devices with "Show all 7".
They were taken a third time after Review 1 of `6daf47da`, which asked for the page with drawn charts to keep C2: the plots are 80 px high with their time axis, the cards compact and without a legend (each chart has one line, named by its title); on the desktop the block of the charts went from 288 to 206 px and the page from 1 281 to 1 199 px, on the phone the page from 2 375 to 2 343 px.
The pictures `02-device` are unchanged.
On the desktop the pictures `01-overview` show the two charts side by side; that layout is superseded by [ADR-3757](../../adr/3757-every-chart-fills-the-full-width.md), which sets them one below the other, each in the full width.
The theme was set to light or dark on the document's root.
Desktop: 1440 CSS px wide.
Phone: 390 CSS px wide.
Each picture is the whole page from its top.

**File names.**
`<number>-<screen>-<light|dark>-<desktop|phone>.png`.

- Pictures: `01-overview`
  - Screen: the landing page `/platform/fleet`
  - What it shows: the four state tiles counted by the hub, the work and the VMs; the two open charts of the platform's load and the core hours, with the range switch on the heading's line; the first five devices, one row each with its own name, the model below it, exactly one state, one load figure with its bar, the last contact, the active work and the VMs, and "Show all 7"
- Pictures: `02-device`
  - Screen: the page of `runner-03`
  - What it shows: its one state "Restricted" with its reason in words, the load with the resource that binds and the time of the measurement, CPU, memory and disk in absolute figures, the hardware sizes, and the chart of its load, CPU, memory and disk over time

## The overview

| | Light | Dark |
|---|---|---|
| Desktop | ![Overview, light, desktop](01-overview-light-desktop.png) | ![Overview, dark, desktop](01-overview-dark-desktop.png) |
| Phone | ![Overview, light, phone](01-overview-light-phone.png) | ![Overview, dark, phone](01-overview-dark-phone.png) |

## The page of one device

| | Light | Dark |
|---|---|---|
| Desktop | ![Device, light, desktop](02-device-light-desktop.png) | ![Device, dark, desktop](02-device-dark-desktop.png) |
| Phone | ![Device, light, phone](02-device-light-phone.png) | ![Device, dark, phone](02-device-dark-phone.png) |
