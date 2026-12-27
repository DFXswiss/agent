# Draft text of A9: the release and deploy target views show at most ten entries

EN: The release section of a pull request and the deploy targets of a workgroup show at most ten entries of each list and read no more from the Agent API. One link with the total leads to each full list, which reads on while scrolling. The hub answers the totals for this only when it is asked for them.

DE: Der Release-Abschnitt eines Pull Requests und die Deploy-Ziele einer Arbeitsgruppe zeigen von jeder Liste höchstens zehn Einträge und laden nicht mehr von der Agent API. Ein Link mit der Gesamtzahl führt jeweils zur ganzen Liste, die beim Scrollen weiterlädt. Der Hub liefert die Gesamtzahlen dafür nur auf Anfrage.

## Production impact

(five lines, as the template asks: no migration, no new permission, no switch, less load, rollback by revert)

## Depends on

(#2819 for the shared parts and the scan, #2857 and A8 for `useHubPages` and `ListState`; merge order after all three)

<details>

Decisions:

- `GET /v1/workgroups/{wg}/release-overview` takes `limit` (1 to 200) and then answers `totals`; `GET /v1/workgroups/{wg}/deploy-targets` takes `total=true` and then answers `total` (counted up to 10001). Without them both answers stay as they are, because the agent tool reads them strictly.
- The list page of a release reads the overview once without `limit`; the hub keeps at most 200 pull requests and 300 checks of it.
- The target of a release is searched through the pages of the hub until the first match, at most 25 pages.
- Five new addresses, four of them list pages: `/github/:owner/:repo/pull/:number/release/:org/:wg`, `/github/:owner/:repo/pull/:number/release-steps/:org/:wg`, `/o/:org/w/:wg/settings/deploy-targets` and `/o/:org/w/:wg/settings/deploy-targets/:target/people`; the fifth is the page of the approval (below).
- The list pages stay behind the switch `merge_requests` like their cards.
- Seven entries leave `web/tests/scripts/ten-entries/open-a.json`.

What a person signs or confirms (no exemption in the scan):

- A person signs or confirms only a list they see as a whole, on a page or a step whose single purpose is that list. The release section on the pull request's page is an overview: the first ten entries of each list, a link with the total, and no button that signs or confirms.
- `/github/:owner/:repo/pull/:number/release-sign/:org/:wg` shows all thirteen lines of the release text with the approval's button above them. Its steps on the same page (`?step=`) show every open check with the one button that releases in spite of them (`checks`), every check GitHub requires (`required`) and every approval of the request (`approvals`).
- The confirmation of the open checks is no tick in a mixed page any more but the button on their own step. It lives in the memory of the page and ends with a new head, a further open check or one that got worse; the approval sends exactly the confirmed names and states, as before, and the hub judges them as before.
- With `limit` the hub therefore also cuts `open` and `exception.checks`, and `totals.required` counts the latter. The overview compares the number of open checks with the confirmed ones, so a check it does not name still holds the button.
- `GET /v1/workgroups/{wg}/release-approvals` keeps its answer (at most twenty requests): the page looks up the one request the device proposed and lists none of the others.
- Four more entries leave `open-a.json`.
- The approval works with the keys `develop` allows: a passkey the person signs in with or a dedicated key, ten at most, and before them the key the person chose on `/o/:org/w/:wg/pulls/release-keys`. The keys stand in the section on the pull request's page; the page of the approval names the key its button asks for.
- ADR-1821 section 12 says where the exception is confirmed; what it asks and who may give it do not change.

Not run yet: lint, types, format, tests, and the measurement of the five new addresses and of the two changed calls.

</details>
