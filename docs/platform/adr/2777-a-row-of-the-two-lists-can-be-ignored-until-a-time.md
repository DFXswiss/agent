# ADR-2777: A row of the two lists can be ignored until a time

Status: Accepted (2026-12-25), on the owner's order of that day.
It amends [ADR-2559](2559-releases-need-fresh-results-of-the-heavy-tests.md) points 9, 10 and 14 and [ADR-2663](2663-one-row-per-heavy-test-run.md) points 3 and 5.
Amended by [ADR-3037](3037-the-platform-merges-the-generated-lists-by-their-rows.md) (2026-12-26): `github.merge_base` and `github.rebase` apply the rule of point 7 themselves.
Amended on 2026-12-27 (#3182): point 5 says which value of a fed log of the hub counts.
Amended by [ADR-3245](3245-two-branches-never-conflict-in-a-result-list.md) (2026-12-27): a renewed or ignored row is an entry of its own, so two branches have nothing to resolve.
Amended by [ADR-3374](3374-a-new-ignore-of-a-test-row-names-its-repair-task.md) (2026-12-27): in the list of the test runs a new or extended time lies at most 3 days ahead and names the task that repairs the row, or, for a run that is red only for an overrun of 100 ms, names that overrun and keeps the 30 days (points 2 and 5).

- [KONZEPT](../KONZEPT.md): [E-54](../KONZEPT.md#e-54), [E-59](../KONZEPT.md#e-59), [E-87](../KONZEPT.md#e-87)
- Deviates from DESIGN.md: no
- Summary: The lists of the test runs and of the response times get the last column `ignored_until`.
  Until that time, at most 30 days ahead, the row holds no pull request and no release back, and every check names it.

(Numbered after its pull request, `adr/README.md`.)

## Context

- A pull request into `develop` renews every run and endpoint it touches, and a red one held it back also when its change was not the cause.
- Several sessions then repaired the same failure side by side, or waited for each other.
- The owner's words: «ich will zu jedem endpunkt test und testdingsbums eine zusätzliche spalte mit der man den test ignorieren kann bis zu einem bestimmten timestamp.
der gewählte timestamp darf maximal 30 tage in der Zukunft liegen.
Agents sollen wenn es probleme mit tests oder Zeitüberschreitungen on Endpoints gibt die nicht mit ihrer eigentlichen Arbeit zu tun haben den Eintrag quitieren bzw ein Timestamp ins ignorefeld eintragen, den pr fertigstellen und mergen und für den offenen ignordingsbums einen task anlegen der das fixt, falls es nicht schon eine andere session oder bestehenden task gibt der das abdeckt.
insbesondere wenn agents sehen dass andere session bereits daran arbeiten besonders dann sollen sie den test für sich ignorieren, ihren pr fertigstellen und möglichst schnell mergen, so dass die andere session dann rebasen und sauber fixen kann.»
- And: «stell bitte sicher dass die repos gleich behandelt werden».

## Decision

1. `docs/platform/test-results.csv` and `docs/platform/measurements/response-times.csv` have the last column `ignored_until`: a time in UTC such as `2027-01-10T00:00:00Z`, or nothing.
   A file or a row without the column is read as well, so an open pull request and an older release branch stay readable.
   While the header of a list lacks the column, the scripts write it only into a row that is ignored and leave every other line as it is.
   `--column` of each script gives the header and every row the column; a pull request of its own does that for both lists right after this one, so this one conflicts with no other renewed row.
2. A time is valid while it lies ahead of the moment a check reads it, by at most 30 days.
   One further ahead or in another form fails every check, also for a row that passes otherwise.
   A time that has come changes nothing any more: the row counts as every other one.
3. While its time is valid, a row holds nothing back, whether it is red, too old, never ran or over 100 ms.
   That holds for the checks of a pull request into `develop` (`heavy test rows` of `scripts/list_checks.py`, `scripts/response_times_touched.py`) and for the checks of the release (`scripts/heavy_results_check.py`, `scripts/response_times_check.py`).
4. Nothing is ignored silently: each of these checks names the count in its first line and every ignored row with its result and its time.
   A check judges that at the moment of its run; a green verdict names no time until which it holds.
5. Only the script of a list writes the column: `--ignore "<name>" <time>` and `--unignore "<name>"`.
   A passed run or a value of at most 100 ms that the script enters empties it, a red run or a slower value leaves it, and ignoring never changes a result or a value.
   The value of an endpoint in a fed log of the hub is its slowest request there, never the newest one alone, because the bound holds for every single request ([ADR-1191](1191-every-hub-api-call-answers-within-100-ms.md)).
   So a log with one request over 100 ms never empties the column of its endpoint.
6. When a row may be ignored, what the pull request says about it and who repairs it stands in ["What a pull request tests and measures"](https://github.com/DFXswiss/agent/blob/develop/images/harness/topics/tests.md) alone, for every core repository.
   The reviews and the jobs of the coordinator follow it.
7. `--resolve` of each script resolves the conflicts of a merge in its list.
   In the list of the test runs the side that changed a row stays, and the newer run when both did ([ADR-3037](https://github.com/DFXswiss/agent/blob/develop/docs/platform/adr/3037-the-platform-merges-the-generated-lists-by-their-rows.md) point 2); a response time keeps its newer measurement.
   A good result that replaces another one brings its own `ignored_until`; otherwise the side that changed the time decides, and the later time when both did.
   So a pull request from before the column needs no change of its rows by hand.

## Consequences

- A release can pass with a red or missing result, for at most 30 days and named in its check.
- A time can be set again after it has come; each time is a visible change of the list in a pull request.
- The bound of 100 ms of every hub call stays ([ADR-1191](1191-every-hub-api-call-answers-within-100-ms.md)): an ignored row is still a defect that somebody repairs.
- The other core repositories get the same column, limit and options in their own scripts.

## Alternatives considered

- **A second file with the ignored names**: two files for one fact, and a row would not show that it is ignored.
- **Ignoring without an end**: a forgotten entry would hide a failure for good.
- **No verdict for a pull request whose failure is red on `develop` too**: the check would have to know the results of another commit, and nobody would see what is open.
