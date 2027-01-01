# Platform documentation (agent.dfx.swiss)

Entry page for the platform packages of the repository `DFXswiss/agent`: the hub, the web client, the contracts, the
E2E suite, the runner, the guest agent, the golden image, the test doubles, the monitoring assets and the agent tool.
They were built in two repositories (hub, web, contracts and E2E in the former **agent-core**, the rest in **agent**);
agent-core was merged into agent with its complete history and without path changes
([ADR-061](adr/061-one-repository.md)).
Documents written before the union still say "agent-core" or "agent" for
the former repository; the path is the same in the united one.
The legacy code and its documentation (`DESIGN.md`,
`*-PROTOCOL.md`, the legacy parts of the top-level README) stay unchanged; this directory is the platform's own
documentation.

**Read first: [KONZEPT.md](KONZEPT.md)** – the concept (47 ideas) and the binding rules of the client, in German.
It is the first source for everyone, human or AI agent, working on agent.dfx.swiss; specification, ADRs and code
must not contradict it, and every new rule of the client is entered there first.

- Document: [KONZEPT.md](KONZEPT.md)
  - Content: Concept and binding rules: the full concept with anchors per idea and bullet (part A), the client's rules E-01 … with their date, older entries also with the wording (B), interpretations until the client decides (C), maintenance and open deviations (D)
- Document: [PLATFORM-DESIGN.md](PLATFORM-DESIGN.md)
  - Content: Design overview: principles, components, trust boundaries, data flows, the DESIGN.md sections it replaces, coexistence, known limits
- Document: [spec/](spec/00-overview.md)
  - Content: Implementation specification 00–10 (overview, requirements, data model, API, crypto, runner, web, testing, monitoring, milestones, work packages)
- Document: [key-model.md](key-model.md)
  - Content: Key model: principals, keys, scopes, who receives what when, revocation and rotation, where plaintext lies, rules with their test vectors, concordance with the concept and the gaps of the cryptography packages
- Document: [spec-deviations.md](spec-deviations.md)
  - Content: As-built register: where the implementation refines or deviates from the specification, with the deciding package
- Document: [pull-request-records.md](pull-request-records.md)
  - Content: Concept, not built: review records and every generated pull request comment live in the Agent database and on the pull request page, a task has a to-do list, and a review tells merge blockers from task to-dos
- Document: [orchestrator-mission.md](orchestrator-mission.md)
  - Content: The mission of a user's local and hosted orchestrator: per duty the rights and tools it needs and what gave them
- Document: [coordinator-investigation.md](coordinator-investigation.md)
  - Content: How the hub leads a pull request from publishing to the merge: every step, job and wait with its end, the disturbances, and the gaps before the mode may be switched on
- Document: [coordinator-figures.md](coordinator-figures.md)
  - Content: The figures of the pull request process of named tasks, with and without the working mode `coordinator`: the command, what each figure means, and what is not measured
- Document: [github-events.md](github-events.md)
  - Content: The GitHub events the hub receives through its webhook: every event and action, what it says, who uses it today, and the periodic reads that still ask GitHub
- Document: [adr/](adr/README.md)
  - Content: Architecture decision records
- Document: [decisions/](decisions/README.md)
  - Content: Small decisions per work package (one file per package; packages that changed both former repositories have both notes in it)
- Document: [acceptance/](acceptance/)
  - Content: Acceptance evidence per package and milestone
- Document: [runbooks/](runbooks/README.md)
  - Content: Operator runbooks: root key, device certification, golden image, Claude Code upgrade gate, runner, hub, monitoring patch, export/restore, local development and tests
- Document: [manual-checks/](manual-checks/README.md)
  - Content: PRF device matrix and manual browser checks per release
- Document: [status/konzept-stand.md](status/konzept-stand.md)
  - Content: Abgleich von agent.dfx.swiss mit KONZEPT.md (German): per element of parts A and B what is done, partly done, in progress, open, concept only or blocked by a decision, with evidence, the owner's open decisions and the critical chain of the remaining work
- Document: [CUTOVER.md](CUTOVER.md)
  - Content: Cutover plan to production (plan only, not executed): roles, owner prerequisites, RP ID, steps with checks and rollback, retirement of the legacy hub

## Quick start for developers

See [runbooks/local-development-and-tests.md](runbooks/local-development-and-tests.md): set up a `.venv` with
`pip install -e ".[platform,hub,platform-test]"`, build and install the OPAQUE binding with `make native-opaque`
(needs a Rust toolchain 1.85 or later), point `AGENT_HUB_TEST_POSTGRES` (hub tests) and
`AGENT_RUNNER_TEST_PG` (runner tests) to a disposable PostgreSQL, and run `make platform-ci`.
The specification is binding; where code and specification
differ, the register [spec-deviations.md](spec-deviations.md) says which one holds.

## Rules for these documents

- The repository is public: no host names, internal addresses, accounts or secrets; devices are named by role
  (hub device, runner device, second device).
  `tests/platform/test_hygiene.py` scans this directory.
- Every relative link resolves, every runbook and manual check is listed in its index, and every ADR carries its index
  lines below its status paragraph (`tests/platform/test_docs.py`, `adr/README.md`).
