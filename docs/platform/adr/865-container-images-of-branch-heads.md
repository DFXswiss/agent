# ADR-865: The CI controller builds and publishes the container image of each new branch head

Status: Accepted (2026-12-09; order of the task owner).
Amends [spec 16](../spec/16-ci-runners.md) §1.2 and §5 (where
the registry credential of an image build lives) and §18.5 (stage R4: the build of DEV and STG images).
One more
credential of the CI controller, the registry token of section 5, rested on the former exception of
[ADR-538](538-a-runner-is-only-hardware.md) §6 "Registry token of the CI controller" (rule E-62) and in
[KONZEPT part D](../KONZEPT.md#d-offen), row "[E-62] Registry-Token des CI-Controllers"; this ADR does not amend
ADR-538.
Related: [ADR-889](889-one-ci-start-rule.md) (one CI start rule; a build rule is a deploy step outside it,
section 2).
**Amended 2026-12-11 by rule E-78 of the owner** (runner devices are plain, interchangeable VM hosts, no exception):
section 5 no longer applies - no registry token and no build rule is set up on a runner device -, and a build must be
able to run on any device.
No new build is set up until the CI controller and the publishing have left the devices
(package P4 of ADR-538); sections 4 and 5 describe what is built until then.
**Amended 2026-12-16 by [ADR-538](538-a-runner-is-only-hardware.md) section 4c** (pull request #1396): the hub runs the loop of the build rules, which the root signs, and orders the build VM on any runner device; the registry token and the registry calls are a central record and calls of the central executor, and the archives travel over the archive channel.
The build command and the checks of the archive of this decision stay, the command with the label `org.opencontainers.image.revision` added; the commit status `agent/image` of section 4 is not written until the hub takes the statuses ([ADR-1316](1316-hub-work-runs-only-on-the-hub.md) P11a).
**Amended 2026-12-18 by section 7** ([amendment of 2026-12-18](#7-amendment-of-2026-12-18-optional-fields-of-a-build-rule)): a build rule may name a build context directory with a Dockerfile path, a version tag taken from a file at the head, and a path filter; a rule without them builds exactly as before.

- [KONZEPT](../KONZEPT.md): [E-34](../KONZEPT.md#e-34), [E-36](../KONZEPT.md#e-36), [E-62](../KONZEPT.md#e-62)
- Deviates from DESIGN.md: no
- Summary: For each build rule `(branch, image, channel tag)` of a configured repository the CI controller follows the head of that branch.
  Every new head is built in a fresh CI VM of scope `ci` with a fixed command the platform defines (Buildx, `linux/arm64`, the repository's `Dockerfile`, build argument `GIT_COMMIT=<sha>`), which writes an OCI archive and nothing else.
  The controller checks the archive, pushes it to the registry under the full commit SHA and then moves the channel tag (`:beta` for `develop`, `:stg` for `staging`).
  The registry credential is a token limited to that one image repository, kept in a file of the controller's own account on its pool device; it never enters a VM, is never readable by the runner's account and is never used for a pull-request check.
  A build rule on `main` is refused: production stays manual.

(Numbered after its pull request, `adr/README.md`.)

## Context

- The owner's branch flow ([ADR-758](758-three-environments-each-follows-its-branch.md) for this repository, the same
  rule for the product repositories): feature → `develop` → `staging` → `main`; `develop` deploys only DEV, `staging`
  only STG, with no manual step between the merge and the rollout; `main` is production.
- The DEV and STG hosts of the product repositories follow a channel tag of their image by themselves (a pull agent on
  the host, outside this repository): DEV follows `:beta`, STG follows `:stg`.
  Someone must build and publish that
  tag for every new head of `develop` and `staging`.
- Decision D-2 (e) of spec 16 §13: CI runs entirely on agent.dfx.swiss, no GitHub Actions.
  A private product repository
  whose image workflows ran on a self-hosted GitHub runner therefore builds no image at all any more: Actions is off
  for it, and its runner is gone.
  Spec 16 §1.2 names "Linux, build" as a class of its own (trust class T, §5), and
  stage R4 (§18.5) lists the build of a release in a run VM as open.
- The task owner ordered on 2026-12-09 (task text, in translation): build on the platform - a design record and a
  CI-controller build feature; a fresh CI VM per new `develop`/`staging` head; an arm64 image; push under the commit
  SHA, then move `:beta`/`:stg`; "registry token scoped to the image repository, kept on the controller device, never
  available to PR checks"; switching GitHub Actions back on for the repository is ruled out; nothing automatic towards
  production.

## Decision

### 1. Build rules are operator configuration

- A repository entry of the controller's configuration (`repos.py`) may name **build rules**: `builds:
  [{"branch": "develop", "image": "<namespace>/<name>", "tag": "beta"}, ...]`.
  `agent-ci install` takes them as
  `--repository ...,build=develop>example-org/example-api:beta,build=staging>example-org/example-api:stg`
  (repeatable, like `release=`).
- Strict values: `branch` as a release rule's branch (`repos.branch_name`); `image` a Docker Hub repository
  `[a-z0-9]+(?:[._-][a-z0-9]+)*/[a-z0-9]+(?:[._-][a-z0-9]+)*` (at most 255 characters); `tag`
  `[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}` and never 40 hexadecimal digits (those are the commit tags of section 3); each
  branch once per repository, and each pair of image and tag once per repository (two rules never move the same
  tag); one image may be named by several rules of the same repository only (two repositories never publish the same
  image).
  Optional keys of the entry: `build_size` (section 2), `build_max_bytes` and `build_timeout_seconds` (section
  3).
- **No rule on production.**
  A rule whose `branch` is `main` or `master` (compared without regard to case) is refused
  (`build_branch_production`): the image of production is built and deployed by stage R5 (signed pull deployment),
  never by this feature.
  A rule names the plain branch name only: Git resolves `refs/heads/main` and `heads/main` (and
  `HEAD`, the default branch) to `main`, and GitHub's branches endpoint (`GET /repos/{repo}/branches/{branch}`) resolves
  `refs/heads/main` to `main` (`heads/main` is `404` there), so a name whose first segment is `refs`, `heads`, `tags` or
  `remotes`, or a symbolic ref such as `HEAD` or `FETCH_HEAD` (any case), is refused with the same code.
  The controller
  also takes a branch head only when GitHub's answer names exactly the configured branch (`name`), else the poll is
  `invalid_response` and nothing is built.
- **The registry.**
  Every rule's image is at Docker Hub (`registry-1.docker.io`).
  The configuration names it in
  `registries: {"registry-1.docker.io": {"credential_file": "<base>/registry/registry-1.docker.io.json", "token_host":
  "auth.docker.io"}}` (`agent-ci install` writes this entry once a repository has build rules): the file of section 5
  and the host of the registry's token service, which is not the registry's own host at Docker Hub (`token_host`,
  default the registry's host).
  A rule whose registry is not configured is refused.
- The repository's own files decide nothing of this: which branch is built, which image and which tag are written are
  read only from the controller's configuration, which only root and the controller's account can read.
  A pull request
  cannot change them.

### 2. Trigger: the head of the branch

- On every poll (§18.1 step 1) the controller reads the head commit of each rule's branch through the app
  (`GET /repos/{repo}/branches/{branch}`, Contents: read).
  A branch that does not exist is logged once until it changes
  (`ci.build_branch_missing`) and builds nothing.
- **Builds of one rule run one at a time, in order.**
  A new head is queued; while a build of the rule runs, a newer head
  replaces the queued one (the older queued head is dropped as `superseded`, it never builds).
  A head the registry
  already judged as to build that still waits for room (no VM asked for yet) is replaced the same way.
  A running build
  is never cancelled for a newer head: on a branch that gets a merge every few minutes the channel tag would otherwise
  never move.
  The registry work of one head (the question below, a moved channel tag, the push of section 4) is part of
  its turn: the next head of the rule waits for it.
  Since the heads of a rule have their turn one after the other and
  the queue holds only the newest head, the channel tag only ever moves forward to a head that came later.
- **No state across a restart is needed.**
  At its start and for every head it has not judged in this start, the
  controller asks the registry (section 4): when the image already holds the commit tag of the head and the channel tag
  names the same manifest digest, there is nothing to do (`unchanged`); when it holds the commit tag only, the
  controller moves the channel tag (no build, `retagged`); otherwise it builds.
  A registry that does not answer this
  question leaves the head waiting until the next poll.
  A head that ended in any way - published, unchanged, retagged,
  failed or error - is not taken again within the same start of the controller; the next head, or a restart, is.
- Attribution, billing and audit (D-12, D-13): a build belongs to the repository's fixed task and its session, like the
  checks of a release rule's pull request (§18.2): its CI VM is billed there, its audit rows `ci.job` (stages
  `accepted` when its VM is asked for, `ended`; event `push`, basis `repository_task`; target an opaque `ci:<24 hex>` of
  repository, branch and head SHA, keyed as `controller.target_of`, `controller.build_target`) and its log are written
  there.
  A head that is only retagged or unchanged runs no VM and gets no audit row.
  A build is not held for a Review 1 comment: every commit on the branch came through a
  reviewed pull request or a release pull request.
- Capacity: the build's VM is admitted as kind `ci` (§6.6) with the size `build_size` of the repository entry (default
  `large`); among the waiting work of the controller it ranks with the checks of release pull requests, first.
- **A build is a deploy step, not a check** ([ADR-889](889-one-ci-start-rule.md)).
  The CI start rule of ADR-889 governs
  the checks of `.agent/ci.json` and the CI workflows of a pull request: a Docker build there is heavy and never starts
  by itself (its rule 4).
  A build rule is neither: it tests nothing, it is the step that brings a merged commit of
  `develop` or `staging` to its environment - what the image workflows of the product repositories were - and falls
  under ADR-889's category "deploy", which that decision leaves unchanged (its section 1, `agent-core-dev.yaml`,
  `agent-core-prd.yaml`).
  It starts on a new branch head because the owner's branch flow
  ([ADR-758](758-three-environments-each-follows-its-branch.md)) and the order of this decision ask for a rollout with
  no manual step after the merge.
  Therefore a build has no kind (light or heavy), is never held for Review 1, never
  paused for a draft or a label, never started or named by the manual command `/agent-ci run`, and has no entry in the
  controller's ledger (`open-heads.json`): after a restart the registry decides (above).
  Its `ended` audit row names the
  job of the build command (`job_id`, JOB-TIMELINE), as a check's does.

### 3. The build in the CI VM

- The runner's CI area gets a new op `build` (repository, branch, head SHA, the head archive the controller fetched
  as for a check, the size, the fixed task).
  It obtains a fresh work VM of scope `ci`, unpacks the archive into
  `/workspace` and runs **one fixed command the platform defines** (`agent_runner/ci/build.py`), never a command of the
  repository:
  `docker buildx build --platform linux/arm64 --file Dockerfile --build-arg GIT_COMMIT=<sha> --provenance=false
  --output type=oci,dest=/var/agent-image/image.tar .` with a `docker-container` builder whose BuildKit image is pinned
  by digest in `images/versions.json` (`buildkit_image`; the runner does not ship that file, so `build.py` carries the
  same value and a test keeps both equal).
  When the work image has no Buildx plugin yet, the command installs the
  distribution package `docker-buildx` first (the work image adds it to its package list with this change).
- The VM gets no credential: base images are pulled anonymously from inside the VM, like every other CI VM; the
  registry token of section 4 does not exist there.
- The area copies `/var/agent-image/image.tar` out of the VM (bounded: at most `build_max_bytes`, default 8 GiB, else
  the build ends `error`, `image_too_large`; a copy that fails `error`, `image_missing`; a partial file is removed)
  into the directory `images/` below the controller's base (owner the runner's account, group the controller's, 0770;
  the file 0640; `area.json` and the controller's configuration name it as `images`), reports the file's name in that
  directory, its size and SHA-256 to the controller, and deletes the VM (`ci_ended`) as for a check.
  The output of the command goes with the VM, as for a check (ADR-080 addendum of 2026-12-12; the event names its size); no line goes to
  GitHub.
- A time limit (`build_timeout_seconds`, default 3600), the credit of the organization, a lost VM and a restart of the
  runner end a build exactly as they end a check (§18.1 step 5).

### 4. The controller checks the archive and publishes it

- **Checks before any push** (`agent_runner/ci/publish.py`): the archive is a tar without links, devices or names
  outside the files `oci-layout`, `index.json` and `blobs/sha256/<64 hex>` and the two directories `blobs` and
  `blobs/sha256` that Buildx writes, each name once; its size and SHA-256 are those the runner reported; `index.json`
  names exactly one image manifest (an index of one manifest is followed once), whose platform - in the configuration
  blob, and in every descriptor that names one - is `linux/arm64`; every blob has the SHA-256 of its name and every blob
  the manifest names exists with the size it names; the manifest, the index and the configuration are at most 4 MiB.
  The archive is read as a stream (one pass for the names and digests, one more per manifest, index or configuration
  it reads) and never unpacked to disk.
  A check that fails ends the build `failed` with the closed reason
  (`archive_*`) and pushes nothing.
- **Push** with the registry API (OCI distribution v2): the controller answers the registry's `WWW-Authenticate:
  Bearer` challenge with the token of section 5 at the realm the challenge names, asking only for
  `repository:<image>:pull,push` of the rule's image; the realm must be on the host the configuration names for the
  registry, else nothing is sent.
  The token goes only to `https` on the registry's configured host without a port:
  every request URL is built from that host, the upload's `Location` (absolute or a path) must resolve to it with
  scheme `https` and no port, else the upload fails and nothing is sent, and no redirect is followed.
  Every blob the
  registry does not have (`HEAD`) is uploaded (`POST` then one `PUT` with its digest), then the manifest is written under the tag `<40-hex head SHA>`, and only after the registry
  confirmed that tag with the manifest's digest is the same manifest written under the channel tag.
  A failed push ends
  the build `error` with a closed reason and leaves the channel tag where it was.
- **Report**: the commit status `agent/image` on the head commit (Commit statuses: write, which the app holds):
  `pending` "building", then `success` "published <image>:<sha12> and :<tag>", `failure` (the build command failed or
  timed out, as for a check, or the archive check failed) or `error` (anything else), with the link of the fixed task.
  A head whose channel tag was only moved (section 2) gets the same `success`; an `unchanged` head gets no status.
  The
  status is informational: it gates nothing.
  The push runs in a task of the controller and a thread, so a long upload
  holds no tick of the checks.
- The archive in `images/` is deleted by the controller when the build ended, whatever the outcome; archives older than
  6 h are deleted at the start, as the head archives of the spool.

### 5. The registry token stays with the controller (exception of rule E-62)

**Withdrawn 2026-12-11 by rule [E-78](../KONZEPT.md#e-78).**
What follows describes what is built; it is no permission.

- **What it is.**
  One registry token per registry host, limited at the registry to the images the build rules name,
  with read and write and nothing else.
  For Docker Hub: an organization access token with only those repositories,
  Read & Write; where the plan offers none, a personal access token of a dedicated Docker Hub account whose only
  permission is Read & Write on those repositories.
  A person creates it at the registry (the runbook names the steps);
  the platform never creates or sees it otherwise.
- **Where it is.**
  A file `<base>/registry/<host>.json` (`{"username": ..., "token": ...}`), owner and group the
  controller's account, 0600, in a directory 0700 of that account, written by `agent-ci registry set --host <host>
  --username <name>` run with `sudo`, which reads the token from standard input (never from an argument) and checks it
  once against the registry's token endpoint for the configured images.
  The configuration names the file
  (`registries: {"<host>": {"credential_file": ..., "token_host": ...}}`, section 1), never the token.
  Only the controller process reads it, only to
  answer a challenge of section 4, and keeps the bearer token it gets (at most a few minutes valid) in memory only.
- **Who never gets it.**
  No VM: the build VM, the check VMs of pull requests and every other VM receive nothing from
  the publisher.
  Not the runner: its account can read neither the file nor the controller's memory, and the area's ops
  carry no credential.
  Not a pull request: pull-request checks run only commands of `.agent/ci.json` in VMs without
  secrets (§18.1), and no check, definition or pull request can name a registry, an image or a tag.
  Not the hub: no
  audit row, metric or log line names the token, the image or the tag.
- **Why this is an exception of E-62.**
  Rule E-62 forbids a runner device to hold a credential, and the CI controller
  runs on a pool device.
  The task owner ordered the token "kept on the controller device".
  It joins the key of the
  GitHub App "agent CI" (`app.pem`) under the same account and the same terms (ADR-538 §2): it rested on the former
  exception of ADR-538 §6 "Registry token of the CI controller", whose bounds are those of this section and of
  section 1 (no rule on `main` or `master`), and **with package P4** the publisher of section 4 moves to the central
  executor with the App's GitHub calls - the pool device then builds the archive and hands it on, and the token becomes a record
  of the central family.
  **With the strip P6** the file is deleted and the token re-issued at the registry, like the
  App key (ADR-538 §5, "Operator's secrets re-issued").
  Amended 2026-12-16 by ADR-538 section 4c (pull request #1396): the central executor holds a new token of its own, so the pool device's token is revoked and its file deleted in the rollout of ADR-538 section 4c point 9, at the latest with P6, and not re-issued.
  `doctor`'s check `hardware_only` cannot see the file (it is
  named only in the controller's configuration), so the strip procedure of the runbook checks it by hand, as for
  `app.pem`.

### 6. Security review

- **Who decides what runs in the build VM.**
  Whoever can push to the built branch - the same persons whose code already
  reaches the environment through the image.
  The VM holds no secret; what it can do is spend CI minutes billed to the
  fixed task (bounded by the admission of kind `ci`, the time limit and the credit) and write an archive.
- **A malicious archive** can publish only an image the branch could publish anyway (it is that branch's build), only
  under the rule's image and tags (the controller chooses them, and the token reaches no other repository), and cannot
  harm the controller: the archive is read as a bounded stream, never unpacked, every blob is checked against its
  digest, and the manifest and index have size limits.
- **A compromised runner process** can hand the controller another archive for the same rule; it cannot reach the
  token or another image.
  A compromised controller account holds the token, as it holds the App key today (ADR-538 §8,
  the residual of the strip); the token's registry scope limits the damage to the named images.
- **Production** is untouched: no rule on `main` (section 1), no tag of production is ever written, and the hosts of
  production do not follow a channel this feature moves.

### 7. Amendment of 2026-12-18: optional fields of a build rule

Context: a rule of section 1, as amended by [ADR-538](538-a-runner-is-only-hardware.md) §4c, builds `Dockerfile` at the repository's root, tags the image only with the commit and the channel, and builds every new head.
So it cannot build an image whose Dockerfile lies in a subdirectory, whose tag should name the version it was built from, and whose repository changes far more often than the image.

Decision: a build rule (`agent_hub.central.buildrule`, 04-crypto.md §4.15i) may name these optional fields; the operator signs them with the rule (`agent-hub platform build-rule --context ... --dockerfile ... --version-file ... --version-key ... --path ...`).

- `context`: the build context directory in the repository; absent, the repository's root.
- `dockerfile`: the Dockerfile's path in the context; absent, `Dockerfile`.
- The command of section 3 then builds `--file <context>/<dockerfile>` from `<context>` (`agent_runner.ci.build.command`); the hub names both in the device's order (`central_builds[].context`, `.dockerfile`) only when the rule names them.
- The hub's order is signed by nobody, so the command writes both into the image labels `swiss.dfx.build.context` and `swiss.dfx.build.dockerfile`, and puts `--` before the context.
- The central executor publishes an image only when these labels are those of the signed rule (`failed` with `archive_inputs` otherwise), and `judge` builds a head again when the image of its commit tag carries other ones, for example after a new rule version with another context.
- `version_file` with `version_key`, both or neither: a file of `KEY=value` lines in the context; the central executor reads it at the head with the rule's App (Contents read) and takes the value of the key, which must stand on exactly one line, as the **version tag** (`buildrule.version_tag`).
- A value of the form of an image reference `<repository>:<tag>` gives its tag, so a file that names its image with the version, for example `IMAGE=example/server:1.2.3-a2732768`, gives `1.2.3-a2732768`.
- The version tag has the form of a tag, is not `latest`, has not the form of a commit SHA, and is no channel tag of another rule in force of the same image; otherwise the build ends `error` with `version_invalid` or `version_taken` before anything is pushed.
- The image is still tagged with the full commit SHA and the channel tag as before; the version tag is written wherever the channel tag names the head (after the channel tag of a publish or a retag, and in `judge` when the channel tag names the head already), so it moves only with the channel tag, forward along the branch.
- `paths`: repository paths; in `judge` the executor compares the commit the channel tag names (its revision label) with the head, and when the head is ahead of it and GitHub's list of the changed files names no file at or below one of the paths, the head is not built: it ends `unchanged` with the reason `paths_unchanged`, and the channel tag stays.
- That holds only while the image the channel tag names carries the rule's build-input labels; otherwise, for example after a new rule version with another context, the head is built although it changed nothing under the paths.
- Without such a commit, with any other comparison, or with a list GitHub may have cut (300 files), the head is built as without the filter, so the filter never hides a change.
- Every path of these fields is relative: segments of letters, digits, `.`, `_` and `-`, none of them `.` or `..` or starting with `-`, no empty segment, at most 16 segments and 255 characters (`buildrule.path_fits`).
- An absolute path or one that leaves the repository is refused `build_rule_invalid` by the operator CLI, the hub and the executor, and the device's command checks the context and the Dockerfile path once more.
- A rule without the optional fields is built and published exactly as before, and its device order and build command are unchanged.
- Its `judge` reads one thing more: the labels of the image of the commit tag, so an image an older rule version built from another context is built again; a registry error in that read is `unreachable`, like every registry read.
- Its `publish` refuses one archive more: an image that carries the labels `swiss.dfx.build.context` or `swiss.dfx.build.dockerfile` (`failed` with `archive_inputs`), since only an order with a context or Dockerfile path the rule does not sign writes them; no Dockerfile of this platform sets them itself.

Consequences:

- The contract of the rule (`contracts/api/platform-build-rules-post.request.json`) and of the device's desired state (`contracts/api/device-state.response.json`) gain the optional fields; every message that was valid stays valid (`contracts/changes/ADR-865-build-rule-options.md`).
- No released runner carries out a central build yet: the device announces `ci.central_build` only once the archive channel's transport is built (ADR-538 §4c point 9).
- So the minimum runner version ([ADR-1299](1299-no-work-for-a-device-below-the-minimum-runner-version.md)) does not rise with this change; an older central executor refuses a rule with the new fields as `build_rule_invalid`, so it never builds one wrongly.
- The digest of a published image is not written as a commit status: that waits for the hub's statuses (ADR-1316 P11a), and a consumer reads the digest from the registry.

## Consequences

- Spec 16 gets §18.8 (this flow) and the row R4 of §18.5 names the build of DEV and STG images as built; the runbook
  [ci-controller.md](../runbooks/ci-controller.md) gets the steps to create the token, run `agent-ci registry set`
  and add the build rules.
  The former exception of section 5 (withdrawn by E-78) is named in ADR-538 §6 "Registry token of the CI
  controller" and in [KONZEPT part D](../KONZEPT.md#d-offen), row "[E-62] Registry-Token des CI-Controllers" (after
  the row "[E-62] Geräte einer Organisation").
- Metrics (closed labels only): `agent_ci_builds_total{outcome}` (`published`, `retagged`, `unchanged`, `failed`,
  `error`, `superseded`), `agent_ci_build_seconds_sum`, `agent_ci_builds_waiting`, `agent_ci_publish_errors_total{call}`.
- A product repository whose image workflows ran on GitHub Actions keeps its `Dockerfile` and parks those workflows;
  every new head is built (no `paths-ignore`), and its image gets the commit tag in addition to the channel tag.
- Not part of this decision: signing the image, a software bill of materials, registries other than Docker Hub
  (the API is generic, only the token handling of section 5 is tested against Docker Hub's token service), amd64
  images (vz cannot run Intel guests, §7.1), and the build of production releases (R5).
