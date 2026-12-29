# PULL-DISPLAYS – the answer of one pull request names the entries that are no checks

A client that lists the checks of a pull request with GitHub's command line learns no App of a check, so it cannot tell a display of the hub ([ADR-3794](../../docs/platform/adr/3794-a-run-that-is-running-shows-as-running.md) point 4) from a check of another App.
The hub knows the App from GitHub's deliveries and says it.

Additive contract change (ADR-027 section 3).

## API

- `GET /v1/orgs/{org}/pulls/{owner}/{name}/{number}` (`api/pull.response.json`): the new optional field `displays`, `{app_id, entries:[{kind, name, github_id, at}]}` or null.
- `entries` holds the check runs of the App `app_id` that are displays by the rule of `agent_hub.dfx_app.display`, and the commit status `agent/light-checks` the App's own account posted on a head from before ADR-3794.
- `at` is GitHub's time of the entry: the end of a check run that ended, else its start; the time of a status.
  GitHub's command line prints no ID, so a client matches an entry by kind, name and this time.
- An entry whose name any other check of the head carries as well is left out.
- Null says that the hub cannot name the displays of the whole head now: a client takes every entry for a check.
- The route keeps its right (`org:member`) and its read log (`read.org.pull`).
- Fixtures: `pull.response`: `valid/displays.json`, `valid/displays-unknown.json`, `invalid/displays-without-app.json`, `invalid/displays-without-time.json`.

## Hub

- One more bounded statement by index in the same transaction (`agent_hub.ghmirror.displays.HEAD`); no migration.

## Clients

- `agent run` and the coordinator of the command line tool read it (`agent_platform.displays`) in place of a guess by name and link; an entry without a match is a check.
- The web client does not read it.
