# Design acceptance of PR-DECISION-REASONS: the reasons of the stored decision

The pictures of the card "Records of the platform" on the page of a pull request, before and after pull request #2499 (the specification is [06-web.md](../../spec/06-web.md), "The records of the platform").
A record of its time: the pictures are not kept up to date afterwards.

**How they were made.**
With Playwright (Chromium) in a work VM: the component `PullRecords` with the client's own stylesheet, built once from `develop` at `6d0803f3` ("before") and once from the pull request ("after").
Both got the same answer of the test double of the hub: a decision that waits, with the blockers `draft`, `review1`, `review2` and `checks`.
Desktop: 1280 CSS px wide.
Phone: 390 CSS px wide.

**File names.**
`01-stored-decision-<before|after>-<light|dark>-<desktop|phone>.png`.

| | Before | After |
|---|---|---|
| Phone, light | ![Before, light, phone](01-stored-decision-before-light-phone.png) | ![After, light, phone](01-stored-decision-after-light-phone.png) |
| Phone, dark | ![Before, dark, phone](01-stored-decision-before-dark-phone.png) | ![After, dark, phone](01-stored-decision-after-dark-phone.png) |
| Desktop, light | ![Before, light, desktop](01-stored-decision-before-light-desktop.png) | ![After, light, desktop](01-stored-decision-after-light-desktop.png) |
| Desktop, dark | ![Before, dark, desktop](01-stored-decision-before-dark-desktop.png) | ![After, dark, desktop](01-stored-decision-after-dark-desktop.png) |
