# PULL-DISPLAYS – the answer of one pull request names the entries that are no checks

A client that lists the checks of a pull request with GitHub's command line learns no App of a check, so it cannot tell a display of the hub ([ADR-3794](../../docs/platform/adr/3794-a-run-that-is-running-shows-as-running.md) point 4) from a check of another App.
The hub knows the App from GitHub's deliveries and says it.

Additive contract change (ADR-027 section 3).

## API

- `GET /v1/orgs/{org}/pulls/{owner}/{name}/{number}` (`api/pull.response.json`): the new optional field `displays`, `{app_id, read_at, entries:[{kind, name, github_id, status, conclusion, at, stored_at}]}` or null.
- `entries` holds the check runs of the App `app_id` that are displays by the rule of `agent_hub.dfx_app.display`, of each name only the newest one, since GitHub shows no older one.
  A commit status is never among them: a context shows only its newest status, whoever posted it.
- `status` and `conclusion` are GitHub's state of the entry (`conclusion` is null while it has not ended), `at` is GitHub's time of that state: the end of a check run that ended, else its start.
  GitHub's command line prints no ID, so a client matches an entry by name, state and this time.
  A display whose delivery holds no such time is not among the entries, and at most the 50 newest are: a client takes every other one for a check.
- `stored_at` is when the hub got the delivery that says so and `read_at` when it answers, both by the hub's clock.
  A client that read GitHub's list before it asked the hub leaves out a display the hub knows only since then.
- An entry whose name any other check or commit status of the head carries as well, in whatever case, is left out.
- Null says that the hub cannot name the displays of the whole head now: a client takes every entry for a check.
- The route keeps its right (`org:member`) and its read log (`read.org.pull`).
- Fixtures: `pull.response`: `valid/displays.json`, `valid/displays-unknown.json`, `invalid/displays-without-app.json`, `invalid/displays-without-time.json`, `invalid/displays-without-state.json`, `invalid/displays-without-read-at.json`, `invalid/displays-of-a-status.json`.

## Hub

- Two more bounded statements by index in the same transaction (`agent_hub.ghmirror.displays.HEAD` and `SENT`); no migration.

## Clients

- `agent run` and the coordinator of the command line tool read it (`agent_platform.displays`) in place of a guess by name and link; an entry without a match is a check, and so is every one that shares its name with another.
- The web client does not read it.
