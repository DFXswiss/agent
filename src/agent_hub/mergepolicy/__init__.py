"""The hub's one merge assessment of a pull request head, and its shadow comparison (ADR-1658).

The owner's mandate of 2026-12-18: the hub alone coordinates and carries out every normal merge of the core
repositories, releases included; a person orders through the Agent, or an explicit policy lets the hub merge
unattended. Before the hub may enforce that, one canonical assessment states, for every head and stage, what the rules
of today ask, in one contract (`contract`, `merge-assessment/v1`), and its shadow comparison proves that it says
nothing the existing decisions do not (`shadow`).

- `contract`: the words of the assessment - profiles, stages, verdicts, authorizations, rule outcomes - and the
  `Assessment` the siblings of the mandate (the executor, the orchestration, the Agent's views) consume.
- `profile`: the release profile of a repository, derived only from its trusted state - the normalized
  `.github/pr-guard.json` of its default branch, the default branch itself and the approval policy - never from its
  name.
- `assess`: the pure assessment of one head (`assess`): the rules of its stage in a fixed order, each with its
  outcome, source, record and explanation, the verdict, the authorization and the readiness.
- `shadow`: the legacy decision of the same facts (`agent_hub.automerge.conditions`) and the comparison of both
  (`compare`): each difference is either one the catalogue `EXPLAINED` names with its record, or unexplained;
  enforcement needs zero unexplained differences (`enforceable`).

Nothing here reads GitHub, writes a row or orders a merge: the module is pure, and no hub path calls it yet.
"""
