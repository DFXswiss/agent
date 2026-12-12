# BRIEF-DEFAULT – contract changes (a pull request is read brief by default)

ADR-027 section 3 (fix of a defect: the cost of the full answer).
No schema change; only descriptions.

## Ops (`ops/objects.json`)
- `params_github_get_pull_request.brief`: true or absent gives the brief answer of HOT-52 (header, mergeability and
  the state of the head's checks); only `false` adds body, files and comments.
  Before, an absent `brief` gave the full
  answer.
  Measured 2026-12-02..09: 23'403 reads, about 32 per task, most of them for head, state, mergeability or
  checks, while the full answer reaches 200 KiB and stays in the session's context.
- `result_github_get_pull_request.brief`: the description names the brief answer as the answer of `brief` true or
  absent.

Callers of the platform that need files, body or comments (the E2E scenarios E2E-09, E2E-21, E2E-33 and LIVE-02)
pass `brief: false`.
The harness rules (`images/harness/RULES.md`) name the new default.
