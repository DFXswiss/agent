# Design acceptance of the unique name of an organization

The pictures of the setting and of a page whose address carries the name (ADR-2813; the specification is [06-web.md](../../spec/06-web.md) sections 2.4 and 7.2).
A record of its time: the pictures show the web client as pull request #2813 built it and are not kept up to date afterwards.

**How they were made.**
In a work VM with the real web client in Chromium against the simulated hub of the unit tests (`web/tests/core/account/hub.ts`), not against a real hub.
The answers of `PUT /v1/orgs/{org}/unique-name` are mocked with the reasons of the contract.
The organization has the name `dfx` and the former name `dfx-labs`.
A plain Playwright script opened each page, waited for its state and printed the address, because the platform runs no Playwright test runner in a work VM (ADR-1594).
Phone: 390 × 844 CSS px with touch; tablet: 820 × 1180; desktop: 1440 × 900.
The device's colour scheme was set to light or dark.

**What the script read on every page.**
The pages `01` and `02` were opened with the ID and the pages `03` with the former name; the address was `/o/dfx/workgroups` in all of them.
No link of a page carried the ID, no page scrolled sideways, and no request to the hub carried a name in its path.
No axe check ran on these pictures.

**What the pictures found.**
The focus ring of the field covered the label "Name"; the field now stands inside its label, as in the other dialogs with an (i), which keeps the gap.

**File names**: `<number>-<screen>-<light|dark>-<desktop|tablet|phone>.png`.

- `01-address` - the page Workgroups in German, opened with the ID, at the address `/o/dfx/workgroups`, with the button "Eindeutiger Name" of an admin.
- `02-dialog-de` - the dialog "Eindeutiger Name der Organisation": the name, the address it leads to, the former names and the removal.
- `03-dialog-en` - the same dialog in English.
- `04-taken-de` - the refusal of a name that belongs or belonged to another organization.
- `05-remove-de` - the confirmation of the removal.
- `06-info-de` - the explanation behind the (i): what the name is, that the platform can read it, its form and what happens to old links.
- `07-unknown-de` - an unknown name (`/o/acme/workgroups`): the page a foreign organization shows as well.

The pictures `04` to `07` exist for the phone in light and the desktop in dark.
