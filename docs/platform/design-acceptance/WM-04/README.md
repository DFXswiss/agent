# Design acceptance of work package WM-04: the theme

The pictures of rule 8 of [work-management-work-packages.md](../../work-management-work-packages.md) for work package
WM-04 ([ADR-906](../../adr/906-work-management.md) section 10, "Tokens, light and dark"; the specification is
[06-web.md section 12.3a](../../spec/06-web.md#123a-visual-design-dfx-work)).
A record of its time: the pictures show
the web client as pull request #972 built it and are not kept up to date afterwards.

**How they were made.**
With Playwright (Chromium) in a work VM, against the hub test server of the web client's
end-to-end suite (a real hub with a real PostgreSQL, work management switched on), with a freshly onboarded person and
two captured tasks.
The device's colour scheme was set to light or dark, so the page follows it; for the pictures 05
and 06 the same theme was then chosen in the section "Appearance".
Desktop: 1280 × 720 CSS px.
Phone: the suite's
profile Pixel 7 (412 × 839 CSS px).
Each picture is the viewport, at the top of the page or with the named part in its
middle.

**File names.**
`<number>-<screen>-<light|dark>-<desktop|phone>.png`.

- Pictures: `01-landing-keeps-its-look`
  - Screen: the public landing page `/`
  - What it shows: what has a look of its own keeps it: the light and the dark picture are the same file byte for byte, on the desktop and on the phone, because no look is applied to the document while the page is shown (these four were taken again at the head that settled this; in the first set the two phone pictures differed in one pixel column)
- Pictures: `02-login-follows-the-device`
  - Screen: the sign-in page
  - What it shows: before anybody chose, the page follows the device
- Pictures: `03-home`
  - Screen: the start page with the composer
  - What it shows: the page on the token `surface-page`, header and navigation on `surface`, text fields on `surface`, the logo with light letters in the dark theme
- Pictures: `04-preferences-appearance-like-the-device`
  - Screen: "Preferences", section "Appearance"
  - What it shows: the new part: the three choices, "Like the device" pressed for a person who chose nothing
- Pictures: `05-preferences-appearance-chosen`
  - Screen: the same section after a click
  - What it shows: the chosen button and "Saved", shown after the hub's answer
- Pictures: `06-preferences-appearance-keyboard-focus`
  - Screen: the same section, reached with the keyboard
  - What it shows: the focus ring in both themes
- Pictures: `07-account-and-security`
  - Screen: "Account and security"
  - What it shows: an existing page of sections, buttons and the danger tone
- Pictures: `08-tasks-capture-form`
  - Screen: the task overview with the capture form open
  - What it shows: form fields, selects and the primary button
- Pictures: `09-tasks-overview`, `09b-tasks-rows`
  - Screen: the task overview and its rows
  - What it shows: filters, the view switch, rows with status marks and badges
- Pictures: `10-subscriptions`
  - Screen: "My subscriptions"
  - What it shows: an existing overview page
- Pictures: `11-members`
  - Screen: the members of the organization
  - What it shows: an existing list page
- Pictures: `12-monitoring-charts`
  - Screen: "Monitoring"
  - What it shows: an existing page without warnings (a chart with data needs a device and is not in the pictures)
- Pictures: `13-devices`
  - Screen: the devices of the organization
  - What it shows: an existing page with its empty state
- Pictures: `14-credit-and-usage`
  - Screen: "Credit and usage"
  - What it shows: an existing page with figures
- Pictures: `15-more-sheet` (phone only)
  - Screen: the sheet "More" of the bottom navigation
  - What it shows: a dialog as a sheet on the phone

## The new part: the section "Appearance"

| | Light | Dark |
|---|---|---|
| Desktop | ![Appearance, light, desktop](05-preferences-appearance-chosen-light-desktop.png) | ![Appearance, dark, desktop](05-preferences-appearance-chosen-dark-desktop.png) |
| Phone | ![Appearance, light, phone](05-preferences-appearance-chosen-light-phone.png) | ![Appearance, dark, phone](05-preferences-appearance-chosen-dark-phone.png) |

## An existing page in both themes: the task overview

| | Light | Dark |
|---|---|---|
| Desktop | ![Task rows, light, desktop](09b-tasks-rows-light-desktop.png) | ![Task rows, dark, desktop](09b-tasks-rows-dark-desktop.png) |
| Phone | ![Task rows, light, phone](09b-tasks-rows-light-phone.png) | ![Task rows, dark, phone](09b-tasks-rows-dark-phone.png) |

## What keeps its look: the landing page

| | Light | Dark |
|---|---|---|
| Desktop | ![Landing page, light, desktop](01-landing-keeps-its-look-light-desktop.png) | ![Landing page, dark, desktop](01-landing-keeps-its-look-dark-desktop.png) |
