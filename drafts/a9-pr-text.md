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
- Four new addresses: `/github/:owner/:repo/pull/:number/release/:org/:wg`, `/github/:owner/:repo/pull/:number/release-steps/:org/:wg`, `/o/:org/w/:wg/settings/deploy-targets` and `/o/:org/w/:wg/settings/deploy-targets/:target/people`.
- The list pages stay behind the switch `merge_requests` like their cards.
- Seven entries leave `web/tests/scripts/ten-entries/open-a.json`.

Proposed exemptions, because a person signs or confirms exactly these entries:

- the open checks a person may except (each one is confirmed), and the checks the approval requires;
- the lines of a request and the approvals given for it.

The approval card and the approval keys are not touched here.

Not run yet: lint, types, format, tests, and the measurement of the four new addresses and of the two changed calls.

</details>
