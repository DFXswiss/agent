# Design acceptance of ADR-2895: the overview page of a GitHub owner

The pictures of `/github/:owner`, the overview page of a GitHub owner; the specification is [06-web.md section 5.6c](../../spec/06-web.md).
A record of its time: the pictures show the web client as pull request #2926 built it, together with the API of pull request #2895, and are not kept up to date afterwards.

**How they were made.**
In a work VM against the hub test server of the end-to-end suite (`scripts/hub_test_server.py`: a real hub with a real PostgreSQL serving the production build of the web client), by a plain Playwright script with the suite's helpers.
The user's language was German, and the device's colour scheme was set to light or dark before the page was opened.
Desktop: 1280 CSS px wide; phone: 390 CSS px wide.
The viewport was as high as the page, so each picture shows the whole page and the phone's fixed navigation stands at its end.

**What is real and what is invented.**
The rows of the card `agent` are the two public lists of this repository at the commit the page was built from, `docs/platform/test-results.csv` and `docs/platform/measurements/response-times.csv`, read and stored by the hub's own code (`agent_hub.pulls.lists`).
Everything else is invented to show the page's states: the pull requests, checks, branches and releases of every card, who repairs an entry, and the lists of the cards `app` and `wallet-api`.
The figures of the head sum real and invented rows, so they say nothing about the state of any repository.

**What was checked.**
The overview and its three lists passed the suite's checks in both themes at both widths: no axe violation of impact serious or critical, no touch target below 44 px on the phone, no sideways scroll.
No raw translation key stood on any of them.

**File names**: `<number>-<screen>-<light|dark>-<desktop|phone>.png`.

**The pictures and what each shows.**

- `01-overview` - the seven figures, each tile a link, and below them the line that names what is not up to date; on the phone the third tile takes its row alone, so no spot is empty.
  Then the eight ignored entries that expire first, each with the date it expires and the time left beside it ("9.1.2027 in 2 Wochen"), with the pull request or task that repairs an entry or the mark "Niemand zugeordnet", and "Alle 65 anzeigen".
  Then one card per repository, two side by side on the desktop and one under the other on the phone: `agent` with two open releases, `app` with a red branch, a release in conflict and a list not read yet, `wallet-api` with an endpoint over 100 ms, `front-api` with facts older than ten minutes, and `packages` without lists.
  The branches stand in the order develop, staging, main, and every count of a list, such as "44 ignoriert", is a link to its rows of this repository and this list.

| Picture | Light | Dark |
| --- | --- | --- |
| Overview, desktop | [light](01-overview-light-desktop.png) | [dark](01-overview-dark-desktop.png) |
| Overview, phone | [light](01-overview-light-phone.png) | [dark](01-overview-dark-phone.png) |
