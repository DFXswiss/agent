# Draft text of A8: the merge views show at most ten entries

EN: The card of a merge, the merge grants and the merge managers show at most ten entries and read no more from the Agent API. One link leads to each full list, which reads on while scrolling. The page of a pull request reads its own newest merge instead of every merge request of the workgroup.

DE: Die Karte eines Merges, die Merge-Berechtigungen und die Merge-Verwalter zeigen höchstens zehn Einträge und laden nicht mehr von der Agent API. Ein Link führt jeweils zur ganzen Liste, die beim Scrollen weiterlädt. Die Seite eines Pull Requests liest ihren eigenen neuesten Merge statt aller Merge-Anfragen der Arbeitsgruppe.

## Production impact

(five lines, as the template asks: no migration, no new permission, no switch, less load, rollback by revert)

## Depends on

(#2819 for the shared parts and the scan, #2857 for the pages and totals of the hub; merge order after both)

<details>

Decisions:

- The card of a pull request reads only its newest merge request. At most one request of a pull request waits or runs, so a live one is always the newest.
- The decision history has a link without a number: the audit names no total, and the web client counts nothing itself.
- The card shows open grants and present managers. Revoked grants and former managers are reached by a second link, so a grant leaves the card when it is revoked.
- The form for a new manager leaves out those the card knows. With more than ten it may offer a person who is one already; the hub then answers the right that person holds and changes nothing.
- The card of the production release asks the hub for the reader's own open grants (`state=open&person=`), so it finds the release grant however many others there are.
- Three new addresses: `/o/:org/w/:wg/settings/merge-grants`, `/o/:org/w/:wg/settings/merge-managers` and `/github/:owner/:repo/pull/:number/merge-history/:org/:wg`.
- The list pages stay behind the switch `merge_requests` like their cards.
- Five entries leave `web/tests/scripts/ten-entries/open-a.json`.

Not run yet: lint, types, format, tests, and the measurement of the three new addresses.

</details>
