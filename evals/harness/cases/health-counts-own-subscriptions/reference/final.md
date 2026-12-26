The health route now counts only the subscriptions the organization owns itself, by the same rule as the list its admins see (`summary.org_requests`).

- The count, the rows per cause and blocker and `oldest_since` all come from that one list, so they can no longer disagree.
- A member's released record, a token file of the operator and an unverified record no longer count.
- The shape of the answer is unchanged; `docs/api.md` and the docstring describe the new scope.
- Test added: `test_records_of_others_never_count`, red before the change and green now.

The pull request is a draft against `develop`.
