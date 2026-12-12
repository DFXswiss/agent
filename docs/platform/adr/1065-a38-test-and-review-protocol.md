# ADR-1065: The A38 test and review protocol of the DFX core repositories

Status: Accepted (2026-12-12, decision of the owner). Amends [ADR-863](863-heavy-suites-only-by-manual-start.md)
(point 1 and the Consequences: a heavy suite that a feature pull request touches is no longer optional, and the heavy
suites are mandatory before a merge into `main`), [ADR-889](889-one-ci-start-rule.md) (a heavy suite that did not run is
no longer "no missing check" where this protocol requires it), [ADR-902](902-no-ci-before-review-1.md) (its rule "heavy
suites only by hand" now names who starts them and when they are due; the release pull request `staging` -> `main` keeps
its light checks without Review 1 but is no longer mergeable on them alone) and
[ADR-758](758-three-environments-each-follows-its-branch.md) (section 3: the release pull request `staging` -> `main`
gets the full suite, a release review and a security review). Everything else of them stays, in particular the order
"no CI before Review 1" and the cancel rules.

- [KONZEPT](../KONZEPT.md): [E-59](../KONZEPT.md#e-59)
- Deviates from DESIGN.md: no
- Summary: Every DFX core repository follows one protocol of three stages, defined in `docs/a38.md` (section "Test and review protocol"). A feature pull request goes into `develop`, gets Review 1 and Review 2 and, after the defect-free Review 1 comment of its head, every test its change touches, selected fail-closed. The release pull request `develop` -> `staging` runs only the light checks. The release pull request `staging` -> `main` needs, on exactly its head, the complete suite of the repository (full CI, end-to-end, visual and every other heavy suite, each started by hand), a release review and the Cloudflare security review of the released range; nothing is merged into `main` without them. A repository without `staging` runs the `main` stage on its release pull request `develop` -> `main`.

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

Reading of the order. "release pr develop to main" names the release pull request that leaves `develop`: in a
repository with `staging` that is `develop` -> `staging` (ADR-758; no pull request `develop` -> `main` exists there,
`platform-release-source.yml` refuses one), in `DFXswiss/docs` and `DFXswiss/packages`, which have no `staging`, it is
`develop` -> `main`. Since the heavy suites "sollten immer stattfinden bevor wir nach main mergen", the release pull
request into `main` of a repository without `staging` takes the `main` stage (section 3); in both repositories that
stage has no heavy suite today, so it stays light in practice.

Before this decision the heavy suites of every core repository ran only when a person started them, and a heavy suite
that did not run was "no failure and no defect of the change" (ADR-863, ADR-889): a feature pull request became ready
and was merged on its light checks alone, and nothing required a heavy suite before a release into `main`.

## Decision

### 1. One protocol, defined in A38

The protocol is part of the A38 standard (`docs/a38.md`, section "Test and
review protocol"): its three stages, who starts what, what blocks the merge, the table of the core repositories and the
wiring of the Cloudflare security review. An adopting repository points to it and does not copy it, as for every A38
rule. Where a text of a repository says otherwise (a heavy suite is optional, a release pull request into `main` is
mergeable on light checks), this protocol wins; each repository changes its text in its own pull request.

### 2. Feature pull request (always into `develop`)

1. Unchanged: draft, quick checks and targeted tests, Review 1 until it finds no defect, no CI before the Review 1
   comment of the head (ADR-902), Review 2.
2. New: after the defect-free Review 1 comment of the head, every test the change touches runs on that head, light and
   heavy. "Touches" is decided per repository by the rules in A38 (path rules, the package graph, `jest
   --findRelatedTests`, `scripts/affected_tests.py`) and fails closed: a changed path that no rule maps, a change of
   the test or build infrastructure, a dependency file, a deleted source file, or a selector that errors selects the
   whole suite of the affected kind.
3. The target is that the repository's gate starts the touched heavy suites by itself, like the light checks after
   Review 1. Until a repository's gate does it (A38 table), they are started by hand on the head after Review 1: by a
   person, or by the session of the pull request where it may start a run (the platform command `/agent-ci run <head>
   <check> ...` for the checks of `.agent/ci.json`). This protocol is the standing order of a person that ADR-863 asks
   for.
4. Merge into `develop` needs every touched suite green on exactly the head, besides the light checks and Review 2. A
   touched heavy suite that did not run is a missing check. Auto-merge (ADR-695) does not check touched heavy suites
   yet (`src/agent_runner/github/merge.py` counts a heavy check that did not run as no missing check): until it does,
   a person does not switch auto-merge on for a pull request whose touched heavy suites have not passed on its head.

### 3. Release pull request `develop` -> `staging`

Only the light checks, from the push run of its head (ADR-957), no review comments, no heavy suite: unchanged.

### 4. Release pull request `staging` -> `main`

On exactly the head of the release pull request (the tip of `staging`), before the merge:

1. the light checks (unchanged);
2. the complete suite: every heavy suite of the repository, its full CI, end-to-end and visual tests (A38 table), each
   started by hand on that head by a person (`gh workflow run <workflow> --ref staging`, `/agent-ci run <head>`);
3. the release review: one A38 review run over the diff `main...staging`, posted as a first-run review comment
   (`First review with ...`) that names the head and reports 0 defects; a defect is fixed by a feature pull request into
   `develop` and reaches the release pull request through `staging`;
4. the Cloudflare security review of the released range (section 5), passed.

A new head (a new commit of `staging`) needs 2 and 3 again on that head; 4 needs only a run over the added commits. A
merge into `main` without all four is a breach of this protocol. The person who merges checks them (the checklist of
the release pull request) until a required check of `main` does (section 6).

### 5. The Cloudflare security review

The tool is [`cloudflare/security-audit-skill`](https://github.com/cloudflare/security-audit-skill), skill
`security-audit`, pinned to the commit the organization's internal security-audit procedure names (today
`c1c8a8c1471069fb0e188eeaff69b8e8db6564a8`), profile `deep`. It has run several times on the core repositories; the
procedure and the reports of every run are documented in the organization's internal repository (the procedure page
of the security audits and one folder per audit).

- Stage: the release pull request into `main`, as a scoped run over the commits `main..<head>` judged at the head (the
  form the organization already used for a commit range), source only.
- Who starts it: a person, at the same time as the heavy suites; on agent.dfx.swiss it is an audit task of its own,
  with the read-only role profile for every sub-agent, as the procedure describes.
- Its output: the procedure's artifacts (`findings.json` and `coverage-ledger.json`, both checked by the tool's
  validators, `REPORT.md`, `FINDINGS-DETAIL.md`, `NEEDS-VALIDATION.md`), recorded in the internal repository, and one
  comment on the release pull request that names the head, the range and the result in one sentence.
- Passed: the run status is `complete`, both validators of the tool passed, and no `confirmed` finding of severity
  `critical`, `high` or `medium` whose root cause the range introduced or changed is open on the head. Open
  `needs_validation` and `low` or `informational` findings do not block; each goes on the organization's list of
  security findings with an owner.
- Not in scope of this stage: feature pull requests (a deep run takes dozens of sessions), `develop` -> `staging`.

### 6. Enforcement

The protocol binds from the merge of this decision. A38 states per repository which stage a gate or a required check
enforces and which one a person checks. Three mechanisms take a person's check over where they exist, each a change of
its own repository: a gate after Review 1 that also dispatches the touched heavy suites with the repository's selector
(and the platform CI controller that starts the touched heavy checks of `.agent/ci.json` after Review 1); a required
check of `main` that is green only when every heavy suite succeeded on the head of the release pull request (a branch
protection setting of the repository's administrators); and a merge gate of auto-merge that requires the touched heavy
checks of the head. In this repository none of the three exists on 2026-12-12: the heavy suites are started by a
person, the person who merges into `main` checks stage 3, and auto-merge counts a heavy check that did not run as no
missing check (`src/agent_runner/github/merge.py`).

## Consequences

- A feature pull request is no longer mergeable on its light checks alone when its change touches a heavy suite.
  Ready for review stays as it is (light checks and the review comments); merge needs the touched suites.
- A release into `main` costs one full run of every heavy suite and one scoped security review per release head.
- Where a repository has no gate, required check or merge gate for a stage, a person starts and checks what it would;
  the A38 table says which.
- Rules in other repositories and in the organization's workflow skills that call a heavy suite optional are replaced
  by this protocol and change in pull requests of their own.
