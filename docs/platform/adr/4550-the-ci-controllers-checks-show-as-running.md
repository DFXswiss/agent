# ADR-4550: The checks of the CI controller show as running on the pull request

Status: Accepted (2026-12-30).
It carries out for the repositories of the CI controller what [ADR-3794](3794-a-run-that-is-running-shows-as-running.md) decided for the runs of GitHub Actions.
It amends [ADR-871](871-agent-dfx-swiss-the-only-approval-authority.md) section 10: a check that starts is a new check run, no update of the queued one.

- [KONZEPT](../KONZEPT.md): [E-93](../KONZEPT.md#e-93)
- Deviates from DESIGN.md: no
- Summary: The CI controller reports its checks as check runs of the App `dfx-agent`: queued, running and ended each show as such on GitHub.
  The check run that says "running" is created `in_progress`, because GitHub tells the hub of a creation and an end only.
  The controller keeps which check runs are its own over a restart and ends every one of them.
  Where a repository's setting `reports` stays `statuses`, the default, nothing changes.

(Numbered after its pull request, `adr/README.md`.)

## Context

- On a pull request of a repository the CI controller serves, the symbol of a check has to say whether work goes on, as it does in this repository since ADR-3794.
- There the checks `agent/<name>` and the aggregate `agent/ci` are commit statuses.
  A queued and a running check are both `pending`, which GitHub draws as the yellow dot of something that waits.
- The controller could report check runs already (`reports`, ADR-871 section 10), but no repository used it, and it had three defects:
  - The aggregate's text is "1 of 2 running, ...", and only a text that begins with "running" was `in_progress`, so `agent/ci` stayed `queued` while checks ran.
  - A check that started moved its run from `queued` to `in_progress`.
    GitHub sends no delivery for that ([webhook-facts.md](../github-request-inventory/webhook-facts.md)), and the hub reads its mirror alone (E-93), so the hub never saw a start.
  - The numbers of the check runs were in memory only.
    After a restart of the controller each check got a second run, and the first stayed unfinished until GitHub ended it after 14 days.
- GitHub never moves a completed check run back, and neither a check run nor a commit status can be deleted.

## Decision

1. **The target is `check_runs` for every repository the controller serves.**
   `both` is no target: its `pending` status would stand as a yellow dot beside the check run.
   The default in code stays `statuses`, so an update of the controller alone changes nothing.
   The setting is changed by hand after the hub's release that reads both ([runbook, section 9](../runbooks/ci-controller.md#check-runs-instead-of-statuses)).
2. **A phase that begins is a new check run.**
   A new text of the same phase and the end update the run that stands.
   Every other change creates a run in the new phase, and then ends the run before it as `cancelled` with "no result of its own: the newer report of this name counts".
   - It is created first, so the newest run of a name is never an ended one that says nothing.
   - `cancelled` is no false green, and no gate takes it for a failure of the check.
   - The newest run of a name, by its ID, is the one that counts.
     The run before it can end some moments after the new one was created, so the time of the end says nothing.
   - The same report again writes nothing.
3. **The aggregate says "running" from the first start on.**
   Between two checks of a head, "0 of 3 running, ...", `agent/ci` stays `in_progress`.
   A head that waits for its review or for a label is `queued`.
4. **The controller keeps its check runs in a file.**
   `check-runs.json` in its spool, beside the ledger, holds for each repository, commit and name the last report, the number of its run and the runs still to be ended.
   That a run is asked for is written before the request is sent.
   After a request without an answer the controller reads its App's runs of that name first and takes up what it finds, so it never creates a second run blindly.
   Without the file, as after its loss, the App's runs on a commit are read once and the unfinished ones of the names reported there are ended.
5. **Every check run is ended by the controller** (the table below).
   The hub's sweep of displays leaves out every name that begins with `agent/`.
6. **A refused check run loses no result.**
   Where GitHub answers `403`, the report goes out as a commit status, the log says `ci.check_run_forbidden`, and `agent_ci_github_errors_total{call="check_run"}` counts it.
   Once GitHub takes check runs again, the run is brought up to the last report, and the status follows it.
7. **A status that already stands is kept true.**
   At the change to `check_runs` the statuses of a head stay on it, and a `pending` one can never be deleted.
   The controller reads the App's statuses of each new head once.
   Where one stands on a name, every later report on that commit goes out as a status too, until the next push.
   So it is never a false green and never `pending` for ever; the yellow dot is gone with the next head, which gets check runs alone.
   Back to `statuses`, the unfinished runs are ended first and the status is posted after.
8. No feature switch: `reports` is the existing setting of a repository and chooses how a result is written.

## Who ends a check run

| What happens | Who ends the run, and when |
|---|---|
| The check ends | The report of its end, in the tick that learns of it; a refused end is sent again every tick |
| An ended check is started anew by a command | The ended run keeps its result; the new start is a run of its own, ended like the first |
| A heavy check failed and GitHub did not take it | The waiting `failure`, once GitHub takes it, or the newer result it gives way to; no poll ends the run meanwhile |
| It starts, is held again or runs again after `runner_restarted` | The report of the new phase creates a run and ends the one before; a refused end is sent again at every poll |
| A new head, a changed definition, a head refused now | The last word of the head ("superseded by a newer head"), sent until GitHub takes it |
| The pull request is closed or merged, its last word is dropped or lost, or the definition names the check no more | The next poll, `cancelled` with "no result: this head is no longer checked" |
| Another followed pull request reports the name on the same commit | The report of that pull request, which is posted again |
| The controller restarts | The file names the runs: the resumed check goes on with its run, and the next complete poll ends what nobody reports |
| GitHub lost the run or refuses its end for good | It is forgotten; there is nothing left to end |

## What the hub reads

The hub reads the controller's checks from check runs, from statuses or from both, so each value of `reports` works and a change of it leaves no gap.

1. **Only a check run of the platform's own App is the controller's word** (`display.is_verdict`).
   It is told by the App's ID and slug, and its name begins with `agent/`; `agent/light-checks` is a display and none of them.
   A run of another App with such a name never passes a head, and a failed one stays a failed check.
2. **The start of the light checks** (`coordinator/light_begun.py`) is the status `agent/ci`, else the App's newest check run of that name in the hub's mirror.
   A `queued` run has not begun.
   One that runs counts like a `pending` status, one that ended like a final one, with the same rules of time after the clean Review 1.
3. **The aggregate of a merge** (`automerge/hubfacts.py`) is the status, the check run, or the deciding one of both.
   The digest of the definition stands in `external_id`, which the mirror does not keep, so GitHub's full list of the runs `agent/ci` of the head is read, one request more, and only where such a run is listed.
   The run with the highest ID counts.
   Of a status and a run the newer one decides where their times lie more than 60 seconds apart; else the one further from passing does.
   A list that does not read, or that contradicts the mirror on an ended run, counts none: the head waits and is judged again.
   A run the mirror shows as `queued` and GitHub as `in_progress` is no contradiction, since GitHub reports that change to nobody.
4. **`agent/migrations`** (`automerge/rules/checks.py`, `automerge/rules/migrations.py`, `web/src/core/pulls/checks.ts`) counts in either form; where both stand, the worse one.
5. **Of two runs of one name the higher ID stays** (`pulls/handoff.py`, `pulls/graphql.py`), so an earlier run that ends late replaces no newer one that runs.
6. **A queued check of the controller is no work that goes on** (`coordinator/store.py`), since it can wait for the very review it would hold back.

## Consequences

- Writes: a head with N checks that start and end each on its own costs 5N + 3 writes instead of 4N + 2 (six checks: 33 instead of 26), because each start creates one run and ends one.
  There is one read more for each new head.
  An installation may send at least 5 000 requests an hour (ADR-871) and create content 500 times an hour (ADR-3794): with six checks the writes of 15 heads an hour stay below the lower limit, where statuses allow 19.
  The writes go through the same budget as before ([ADR-1051](1051-github-budget-shared-across-the-executors.md)), and a write that has to wait is sent by a later tick.
- A repository taken out of the configuration, or a controller that is uninstalled, leaves its unfinished runs until GitHub ends them after 14 days.
  The runbook therefore lets the checks end first.
- The hub's release with these readers has to run before the setting changes: an older hub finds no `agent/ci`, so it orders the light checks again and merges nothing there.
- The merge gate of the runner reads both already (`merge.app_runs_of`), the newest run of a name by its ID.
- The hub leads the checks itself once no device's controller has asked for its starts for 5 minutes ([ADR-1316](1316-hub-work-runs-only-on-the-hub.md) P11a).
  The phases of point 2 hold for its reports as well: a `pending` status for a check that waits or runs would bring the yellow dot back.
- What is proven here is what the controller sends and what a double of GitHub makes of it.
  Two things GitHub alone can show are checked on a pull request after the change of the setting (runbook): the drawn symbol, and that the page keeps the newer, running check run of a name when the one before it is ended after it.

## Alternatives

- `both` as the target: the yellow dot would stay beside the check run.
- Ending the queued run before the new one is created: a creation GitHub refuses would leave an ended run without a result as the newest one.
- No check run before the check starts: a waiting check would not show at all, and its reason ("no room for a 4-core CI VM") would be lost.
- Reading the App's runs of every head after a restart instead of a file: reads for every open head at each start, and none of them names a commit whose pull request was closed meanwhile.
- The numbers in the ledger `open-heads.json`: it holds the heads with an open check only, and a run can outlive its head.
- One last status "see the check run" at the change of the setting: as `success` it is a false green, as `pending` it stays for ever.
