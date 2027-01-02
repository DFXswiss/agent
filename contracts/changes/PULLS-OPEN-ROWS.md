# PULLS-OPEN-ROWS – the rows behind every count of open pull requests in one read

The list behind a number of the page "Pull Requests" comes from one read of the Agent API.
Nobody puts it together from several reads or from GitHub.
The decision is recorded in [ADR-1516](../../docs/platform/adr/1516-open-pull-request-overview-from-an-organization-setting.md) section 10.
It extends [PULLS-EVERY-OPEN](PULLS-EVERY-OPEN.md); there is no feature switch and no second route.

## `GET /v1/orgs/{org}/pulls/open-all`

Query:

- `repo` names one repository or up to 20, separated by commas: only their pull requests.
- `not_repo` is new and has the same form: every pull request but theirs.
- A name that `open-counts` does not list is `404 not_found` in both, so a misspelled name never answers a wider list.
- `total` is null with more than one `repo` and with `not_repo`, because the hub stores no figure for them and a request counts nothing.
  The rows are complete all the same: a client pages until `more` is false.
- Without `form` these two are `409 client_outdated`, like every filter without a stored total.

Each row also has:

- `url`: the address of the pull request at GitHub.
- `task.state`: the state of the responsible task (`common.json#/$defs/task_state`), left out where the hub holds no row of the task.
- `unknown_reason`: null while the hub knows how the pull request stands at GitHub, else `not_read_yet`, `read_failed` or `read_throttled`.
  `state`, `blockers` and `next` are then the last stored ones.
  Every member gets the reason, also of a pull request whose task lies in another workgroup, because it says something of the repository's read alone.

The hub holds no name of a person, because names are sealed: a client adds the name to `person_id` from its member directory.

## Clients

- The fields are optional in the schema: a hub from before does not send them, and a client from before ignores them.
- A hub from before refuses `not_repo` and several `repo` with `400 request_invalid`; it never answers a wider list.
- `agent-platform pr list --open --org|--wg` reads every page, 50 pull requests each, and prints the rows with the person's name and the link of the task.
- The page "Pull Requests" already reads its lists from this route and its figures from `open-counts`; both read what one job stored in one transaction.
