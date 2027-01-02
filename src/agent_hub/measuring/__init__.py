"""The measuring run of develop (ADR-2852): every heavy test run and every endpoint of a core repository at one fixed
commit, without a session or a model, and one pull request with the new values.

- `repositories`: the measured repositories, the file `repositories.json`.
- `rules`: the states of a run and of its VMs, without a database.
- `store`: the rows of a run; `settings`: the task and the free share an administrator sets.
- `plan`: the start of a run and its VMs, from the lists the hub keeps.
- `place`: the VMs on the runner devices; `orders`, `device_state`: what a device reads of them.
- `publish`: the pull request of a finished run; `rows` carries its lines into the newest lists, `writer` writes at
  GitHub, `text` is the template.
- `renewal`: the runs of the rows that are about to be too old; `waits` stores the rows that need a person, and
  `told` says when they may have changed.
- `jobs`: the jobs that plan, place and publish; `read`: the runs of an organization for its members.
- `routes`: start, stop, setting and read for people, start and end of a VM for its device.
"""
