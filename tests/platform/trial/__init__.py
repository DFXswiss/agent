"""The repeatable trial of the coordinator (`scripts/coordinator_trial.py`): the hub's own jobs against a real
PostgreSQL, a stateful stand-in of GitHub and simulated devices and sessions, in virtual time.

- `clock`: the one clock of a trial, which only the driver moves;
- `github`: the stand-in of GitHub: repositories, branches, commits, pull requests, checks and runs in one state;
- `driver`: the heap of events and the hub's jobs at their own intervals;
- `process`: the hub's app on one database, and its restart;
- `memory`: what the hub's modules keep in memory, which a restart forgets;
- `actors`: devices, main sessions, reviewers and the other sessions, through the hub's own routes;
- `disturbances`: the profiles and what each one disturbs;
- `figures`, `invariants`: what is measured and the named limits a trial passes or fails.

It reaches no network: every request of the hub that leaves the stand-in fails the trial. No workflow, make target or
list of test runs starts it; `test_trial.py` tests only its own logic.
"""
