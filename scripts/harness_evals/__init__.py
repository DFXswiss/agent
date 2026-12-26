"""The runner of the eval set of the session harness (`evals/harness/README.md`), started by `scripts/harness_eval.py`.

- `cases`: a case, its schema and what its files say about the repository of the trial
- `candidate`: the one place where the harness of the working tree is built, by the guest's own code
- `isolation`: what a session and its commands can reach, as root in a test VM
- `gateway`: the process that holds the token of the model access
- `repository`, `jobs`, `double`, `server`: the platform a session sees
- `agent`, `trial`: one session, its turns and its measures
- `grading`, `judge`: the mechanical checks and the questions to another model
- `stats`, `report`, `cli`: figures, reports and commands
"""
