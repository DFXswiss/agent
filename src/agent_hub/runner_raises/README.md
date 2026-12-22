# Runner raises

One file per raise of the runner version after the frozen raises 2 to 11 (ADR-1299, amendment of 2026-12-22).
A change that gives the runner something an older runner does not carry out adds one file in `src/agent_runner/runner_raises/` and the same bytes in `src/agent_hub/runner_raises/`.
The name is the decision record or the pull request: `ADR-<n>.json`, or `PR-<n>.json` when that decision record already names a raise, as a file now or before or in `RAISES`.
The content is exactly `{"kind": "vm" | "rule", "reason": "<one sentence>"}`, with no number.
The runner version of a release is 11 plus the number of these files, so two pull requests that each add a file merge without a conflict.
A raise name is never reused: a new file takes neither a name develop ever added nor a decision record or name of `RAISES`.
The one exception is a restore: a file that brings back the bytes develop last added under its name, which no frozen raise holds, repairs a slip.
A file is never removed or renamed; only the pull request that raises the hub's `MINIMUM` freezes files into `RAISES` (`agent_hub.device.runner_version`).
A raise the minimum must follow is merged as a file by an earlier pull request; a later pull request freezes it and raises `MINIMUM`.
