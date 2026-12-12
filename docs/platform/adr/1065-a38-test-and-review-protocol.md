# ADR-1065: The A38 test and review protocol of the DFX core repositories

Status: Accepted (2026-12-12, decision of the owner, with the owner's correction of the same day). Extends
[ADR-758](758-three-environments-each-follows-its-branch.md) (section 3: what the release pull request `staging` ->
`main` needs before its merge) and [ADR-902](902-no-ci-before-review-1.md) (what the light checks after Review 1
cover); it replaces and weakens no rule of them or of [ADR-863](863-heavy-suites-only-by-manual-start.md) and
[ADR-889](889-one-ci-start-rule.md).

- [KONZEPT](../KONZEPT.md): [E-59](../KONZEPT.md#e-59)
- Deviates from DESIGN.md: no
- Summary: Every DFX core repository follows one protocol of three stages, defined in `docs/a38.md` (section "Test and review protocol"), on top of the existing rules. A feature pull request goes into `develop`; after the defect-free Review 1 comment of its head the light checks run as before and cover every light test the change touches, selected fail-closed. The release pull request `develop` -> `staging` runs only the light checks. Before every merge of the release pull request `staging` -> `main`, every heavy suite of the repository (full CI, end-to-end, visual and the others), each still started by hand, has passed on exactly its head, together with a release review and the Cloudflare security review of the released range.

(Numbered after its pull request, `adr/README.md`.)

## Context

The owner, 2026-12-12, verbatim:

> feature pr erfolgen immer nach develop, grundsätzlich soll bei einem feature pr immer alle tests laufen gelassen
> werden, welche durch den pr berührt werden. wie man das am besten macht weiss ich nicht.
> release pr develop to main soll nur die schnellen leichten co tests besitzen
> release pr staging to main soll per default die vollständige testsuite haben inkl vollem ci test, e2e test und co.
> diese schweren tests sollen jeweils manuell aktiviert werden müssen, sie müssen manuell aktiviert werden, gehören
> aber grundsätzlich zum standardprotokoll und sollten immer stattfinden bevor wir nach main mergen.
> auch ein pr review sollte stattfinden und ein cloudeflar security review (gibts n repo für, haben wir schon mehrfach
> genutzt und in intern dokumentiert)
> das ist das setup wie ich es für alle dfx core repos haben möchte.
> gib das einem task damit der das unter A38 als Protokoll definiert und wir uns zukünftig daran halten

The owner's correction of the same day: the protocol complements the existing rules and replaces none. "No CI before
Review 1" (ADR-902) and "heavy suites only by manual start" (ADR-863, ADR-889) stay exactly as they are. The touched
tests of a feature pull request run after the Review 1 comment of its head within that start rule; the heavy suites
stay manual and become a mandatory step before every merge `staging` -> `main`. "release pr develop to main" means the
release pull request `develop` -> `staging`.

## Decision

### 1. One protocol, defined in A38

The protocol is part of the A38 standard (`docs/a38.md`, section "Test and review protocol"): its three stages, who
starts what, what blocks the merge, the table of the core repositories and the wiring of the Cloudflare security
review. An adopting repository points to it and does not copy it, as for every A38 rule.

### 2. Feature pull request (always into `develop`)

Everything of ADR-902 and ADR-863 holds unchanged. In addition, the light checks that start after the defect-free
Review 1 comment of the head cover every light test the change touches. Which tests a change touches is decided per
repository by the selector A38 names (`jest --findRelatedTests`, the Lerna package graph, or the whole light suite)
and fails closed: a changed path no rule maps, a change of the build or test infrastructure, a deleted source file or
a selector error selects the whole light suite. A touched test that is heavy by the repository's definition (it needs a
service, a database, a browser or a Docker build) stays a heavy suite: it starts only by hand, as before, and runs at
the latest in stage 4.

### 3. Release pull request `develop` -> `staging`

Only the light checks, from the push run of its head (ADR-957), without review comments and without a heavy suite:
unchanged.

### 4. Release pull request `staging` -> `main`

Before every merge, on exactly the head of the release pull request:

1. the light checks (unchanged);
2. every heavy suite of the repository, each started by hand by a person on that head, green;
3. the release review: one review run of the diff between `main` and the head, posted on the release pull request
   without the A38 review marker, naming the head and reporting no defect;
4. the Cloudflare security review of the released range (section 5), passed.

A new head needs 2 and 3 again; 4 then needs a run over the added commits only. The merge needs all four. A required
check of `main` that is green only when every heavy suite succeeded on that head, set by the repository's
administrators, enforces 2; until a repository has one, the person who merges checks 1 to 4 on the head.

### 5. The Cloudflare security review

The tool is [`cloudflare/security-audit-skill`](https://github.com/cloudflare/security-audit-skill), skill
`security-audit`, at the commit the organization's internal security-audit procedure pins (today
`c1c8a8c1471069fb0e188eeaff69b8e8db6564a8`), profile `deep`. It has run several times on the core repositories; the
procedure and the record of every run are in the organization's internal repository.

- Stage: the release pull request `staging` -> `main`, as a scoped run over the commits from the tip of `main` to the
  head, judged at the head, source only.
- Who starts it: a person, together with the heavy suites of stage 4; on agent.dfx.swiss it is an audit task of its
  own whose sub-agents run read-only.
- Its output: the procedure's artifacts (`findings.json` and `coverage-ledger.json`, each checked by the tool's
  validator, and `REPORT.md`, `FINDINGS-DETAIL.md`, `NEEDS-VALIDATION.md`), recorded in the internal repository, and
  one comment on the release pull request that names the head, the range and the result.
- Passed: the run status is `complete`, both validators passed, and no `confirmed` finding of severity `critical`,
  `high` or `medium` whose root cause the range introduced or changed is open on the head. Findings `needs_validation`,
  `low` and `informational` do not block; each is entered in the organization's list of security findings with an
  owner.

### 6. Where two rules meet

- The release pull requests get no review comments by the repositories' rule (ADR-902, Context; CONTRIBUTING.md, CI
  start rule). The release review of stage 4 keeps that rule: it carries no A38 review marker, so it is no Review 1 or
  Review 2 comment, starts no gate and counts for no guard.
- A heavy suite that did not run is no missing check of a feature pull request (ADR-889, CONTRIBUTING.md **Merge**).
  That stays; stage 4 is a condition of the merge of `staging` -> `main` only.
- In this repository and in the private API repository the unit tests need a database, so they are heavy and do not
  run after Review 1 by themselves; their touched tests run when a person starts them, at the latest in stage 4.

## Consequences

- A merge into `main` costs one full run of every heavy suite and one scoped security review per release head.
- Feature pull requests keep their flow; only the selection their light checks run is defined.
- Where a repository has no required check of `main` for its heavy suites yet, the person who merges checks stage 4;
  the A38 table says which repository has what.
