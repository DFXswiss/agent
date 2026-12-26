"""The measuring run of develop (ADR-2852): every heavy test run and every endpoint of a core repository at one fixed
commit, without a session or a model, and one pull request with the new values.

- `repositories`: the measured repositories, the file `repositories.json`.
- `rules`: the states of a run and of its VMs, without a database.
- `store`: the rows of a run (migration `20261226105500_measuring_runs`).
- `plan`: the start of a run and its VMs, from the lists the hub keeps; `jobs`: the job that plans.
- `read`: the runs of an organization for its members; `routes`: start, stop and read.
"""
