# Design acceptance of ADR-3234: the table of ignored measurements and tests per repository

The pictures of `/github/:owner` with the table of [ADR-3234](../../adr/3234-ignored-measurements-and-tests-per-repository.md); the specification is [06-web.md section 5.6c](../../spec/06-web.md).
A record of its time: they show the web client as pull request #3234 built it and are not kept up to date afterwards.

**How they were made.**
In a work VM against the hub test server of the end-to-end suite (`scripts/hub_test_server.py`), by a plain Playwright script with the suite's helpers.
A second script read the lists and the markers of the six public repositories and wrote them into the test hub's database with the hub's own functions (`pulls/lists.py`, `pulls/skips.py`); the page then read them through the Agent API.
Desktop: 1280 CSS px wide; phone: the suite's phone, 412 CSS px wide.
Each picture shows the whole page.

**What is real.**
The numbers of the table, the ignored entries and the lists in the cards are those of the six public repositories on 2026-12-27; the private repositories are left out.
Pull requests, CI and releases were not read, so the cards show none.

**What the table shows.**

- One row per repository, the most ignored on top; the name opens the repository's page.
- Each number opens its entries and has the time it was read.
- "none kept here" where a repository keeps no such list and, for the tests, has no marker.
- "being read" and "last read failed" stand beside the last known number; no picture shows them, because every read had just succeeded.

| Picture | German | English |
| --- | --- | --- |
| Page, desktop | [de](de-desktop.png) | [en](en-desktop.png) |
| Page, phone | [de](de-phone.png) | [en](en-phone.png) |
| Table alone, desktop | [de](de-desktop-table.png) | [en](en-desktop-table.png) |
| Table alone, phone | [de](de-phone-table.png) | [en](en-phone-table.png) |
