# The runner

`agent runner` manages detached agent jobs on this device.
It reads GitHub
notifications and queues the mentions it is admitted for (`ingest`), starts
queued jobs (`dispatch`), runs one job inside its worktree (`work`), supervises
and cleans up jobs (`supervise`, `prune`, `retry`), and reports on the queue and
the configuration (`status`, `doctor`).
It repeats the scheduled steps with
`loop`.
The command group owns the external
effects; the rules it applies live in the tested modules `jobs`, `ingest`,
`dispatch`, `finalize`, `reap`, `queue`, `health`, `runner_worker` and
`runner_status`.

The runner's own files live under `$AGENT_HOME/runner`, and every subcommand
resolves those paths from that base, so moving `$AGENT_HOME` moves its
configuration and state.
Job rows are not files there: the commands read and
write them in the device store, which lives with the ledger.
The worker also
reads the device-level `$AGENT_HOME/ai-accounts.json` (lane model and account
selection) and `$AGENT_HOME/github-accounts.json` (the GitHub account bound to a
session).
The provider profile a lane starts with is the account's `config_dir`
from `ai-accounts.json`; it may point outside `$AGENT_HOME`.

## Layout

- Path: `policy.json`
  - Purpose: Admission policy: who may ask, which repositories and job types, and the GitHub login this runner must act as.
- Path: `runner.json`
  - Purpose: Runtime settings: capacity, budgets, deny-lists, retention.
- Path: `skills-catalog.json`
  - Purpose: The skills this installation publishes.
- Path: `agent.json`
  - Purpose: The agent pinning checked by `doctor`.
- Path: `prompts/<skill id>.md`
  - Purpose: One operator template per skill with a worker: `pr-review.md` for the reviewer prompt, `log-error.md` for the analysis prompt.
- Path: `state/tmux.sock`
  - Purpose: The private tmux socket every job session uses.
- Path: `state/repos/`
  - Purpose: Bare clones, one per repository.
- Path: `state/work/`
  - Purpose: One worktree per job, named by job id.
- Path: `state/logs/<id>.transcript`
  - Purpose: Everything the job wrote.
- Path: `state/logs/<id>.prompt`
  - Purpose: The rendered reviewer prompt for the job's one lane.
- Path: `state/logs/<id>.exit`
  - Purpose: The job's exit code, written atomically.
- Path: `state/runner.lock`
  - Purpose: The one lock the mutating commands share.

Configuration files are never created by these commands.
A missing or
unreadable file stops the command; it is not replaced by defaults.
The runtime
directories under `state/` are created on demand.

## Policy and runner configuration

`policy.json` answers *who may ask for what*.
With `skills-catalog.json` it is
what `ingest` reads, apart from the login check:

```json
{
  "expected_gh_user": "example-bot",
  "enabled": true,
  "actors_allow": ["example-operator"],
  "repos_allow": ["example-owner/*", "other/exact-repository"],
  "job_types_allow": ["pr-ready"],
  "default_skill_on_mention": "pr-review"
}
```

A `repos_allow` entry is either an exact `owner/repository` or `<owner>/*`,
which names every repository of that owner.
`repos_deny` takes the same forms;
a wildcard there denies the whole owner.
A pattern that is not an exact name or
`<owner>/*` (`*`, `*/*`, `owner/prefix*`, `owner/`) names nothing, so a typo
cannot widen the list.
`private_repos_allow` stays exact names only.

`job_types_allow` names *queue types*, not skill ids.
The catalogue maps each
skill to one:

```json
{
  "skills": [
    {
      "id": "pr-review",
      "queue_type": "pr-ready",
      "command_prefixes": ["/review"],
      "body_patterns": ["please review"]
    }
  ]
}
```

The skill id is what names a job and selects its worker and its `runner.json`
settings.
A catalogue skill id must be lower-case and carry no surrounding
spaces: the id is used as written as the row's job type and as the
`runner.json` key, so `doctor` reports any other id and `ingest` ignores it.
The queue type is what admission compares with `job_types_allow`.
A
mention is resolved to a skill by a command prefix on its first word or a body
phrase; a match whose queue type is not allowed is denied rather than replaced
by the default, so a request for a skill this instance does not run stays
refused.
No match at all uses `default_skill_on_mention`, which must name a
catalogue skill id.

`expected_gh_user` is required.
Both `ingest` and `supervise` run
`gh api user --jq .login` first and stop unless it matches the policy
case-insensitively.
A runner authenticated as another account would attribute
every action to that account, so the check is fail-closed rather than a warning.

`runner.json` answers *how this device runs work*.
`dispatch`, `supervise` and
`prune` read this file.
`retry` needs no setting and reads neither this file nor
the policy.
`dispatch` also reads `policy.json` and `skills-catalog.json` to
refuse a queue type that maps to no skill or to a skill whose worker does not
exist.

```json
{
  "max_concurrent": 1,
  "clone_stall_minutes": 5,
  "defaults": {
    "timeout_minutes": 30,
    "stall_minutes": 5,
    "deny": ["Bash"]
  },
  "skills": {
    "pr-review": {"done_kind": "pr-reviewed", "deny": ["Bash", "Edit"]}
  },
  "retention_days": {"done": 7, "failed": 30}
}
```

`max_concurrent` must be an integer of at least 1.
`retention_days` is read per
state; an absent state is reported as *not configured* and nothing in it is
pruned.

The `deny` lists are not consulted by the worker.
It starts one `reviewer` lane
and that role's access is `read-only` in `ai-accounts.json`, so the launcher's
fixed read-only tool set, not a runner deny-list, decides what the lane can use.
`doctor` still validates the configured deny-list entries against the skills
catalogue; that check exists for the other workflows those settings serve.

## Subcommands

### `agent runner ingest --session ID`

Reads `policy.json` and `skills-catalog.json`, verifies the GitHub login, scans
notifications through `gh`, and inserts or re-queues a row for every admitted
mention.
A comment written by the runner's own login is never a request.
The
session id is recorded on the row and may contain only letters, digits, `_` and
`-`.

A mention is identified by the comment that carries it
(`comment:<repo>:<ref>:<comment id>`), not by the thread.
An existing row is
handled by its state: `queued` or `running` is left alone; `failed` is retried
with its attempt count incremented, and the re-queue retires the previous
attempt's pending status activity (it stays in the store as `error`) and
removes the previous attempt's worktree and log files; `done` is queued again
only when it is a pull request whose current head SHA is known and differs from
the SHA stored on the row.
A `done` row whose stored head is a commit id and
whose current head cannot be read is skipped and left unread, so an unreadable
answer does not discard the mention; a `done` row that cannot be shown to have
moved otherwise is a duplicate.
A row whose recorded trigger is missing (a row
written before triggers existed) is treated as already handled.
The recorded trigger is a high-water mark: only a comment newer than the
recorded one counts as a new request, so a deleted or edited later mention does
not bring back an earlier one.
A new generation gets a fresh `created_at`, so it
also gets a new status comment; it waits until the clock is past the previous
`created_at`, so its status comment gets a new identity.
Rows written for
another device are skipped without marking the thread read.
Where a thread is
marked read without a new job and the comment is newer than the recorded
trigger — the job is queued or running, or a finished job's head did not move —
the handled comment is first recorded as the row's `trigger`, so a later
failure or head change that makes
the thread unread cannot select the same mention again.
A path that leaves the
thread unread leaves the trigger unchanged, with one exception: after a
successful trigger write — in `_consume_mention`, in the insert of a new job,
whose row carries the trigger, or after a re-queue — marking the thread read
can fail, or be skipped because the notification carries no usable thread id.
The trigger is then recorded while the thread stays unread, and the next pass
only marks it read, because the recorded high-water mark already covers the
comment.

The row carries `job_type` (the skill id), `queue_type`, `trigger` and
`head_sha` alongside the fields dispatch records later.
`head_sha` is written
by ingest; for a pull-request job dispatch overwrites it with the commit it
checked out, so a later mention compares the reviewed commit rather than the
one ingest saw.
An issue job keeps the value ingest stored.
De-duplication uses the whole store, including rows written by other devices,
so the same request is one job.
A request whose job id would exceed the
job-id limit is skipped and left unread, and `doctor` reports a catalogue skill
id that is too long to form a job id with the longest repository name.
A notification that led to a job is marked
read, so a pruned job does
not come back on the next pass by itself; a later mention makes the thread
unread again and is evaluated afresh.
A re-queue that cannot remove the
previous attempt's evidence leaves the thread unread so the next pass retries.

Output: `job.queued <job-id>` per new job, then `job.requeued <job-id>` per
re-queued job; `job.queued none` only when nothing was created and nothing was
re-queued.
Skipped notifications are counted on standard error.
If the
notification listing itself cannot be read as a list of pages, the command
prints `ingest failed: notifications listing unusable` on standard error, exits
1, and prints no `job.queued` line: an unread listing is not an empty queue.

### `agent runner dispatch`

Starts queued jobs while capacity allows.
Before taking the lock it checks that
the worker can run at all: `ai-accounts.json` names models and declares
`lane_execution`, the catalogue is readable, `prompts/pr-review.md` exists,
`prompts/<skill id>.md` exists for every allowed queue type that has a worker,
and every queue type in `policy.json` maps to a catalogue skill whose id has a
worker.
An allowed queue type no catalogue skill carries is refused here.
A
failure stops the command before any row or worktree is created.
For each job
it ensures the bare clone exists, fetches, creates a
detached worktree, records an output baseline, and starts a detached tmux
session that runs `agent runner work` with `AGENT_HOME` set.
The worktree holds
the pull-request head, checked out detached, for a pull-request job, and the
repository's default branch for an issue job; `ref` stays the number.
A probe
that cannot answer whether the number is a pull request leaves the job queued
rather than choosing a commit.
A pull-request job whose checked-out commit
cannot be resolved to a full lower-case commit id is likewise left queued,
with its worktree removed, rather than started under the head ingest stored,
which may name a different commit.
Stale `.exit` and `.transcript` files of
queued jobs are removed first: a queued job has no live worker, and a
leftover exit code would otherwise be read as the new attempt's result.

Once the worktree exists and before the output baseline is read, dispatch posts
one comment on the issue or pull request: `Working on this now: job <id>.`, with
` (attempt N)` on a retry.
The order is worktree → announcement → baseline.
A
baseline taken before the announcement would miss the bot's own comment, and the
silent-failure check in `supervise` would count it as new output and pass every
job.
An announcement that was not posted but is safely retired does not stop
the job.
If it may still be posted later, the job stays queued and its worktree
is removed, exactly as on a baseline failure: that comment would otherwise
land after the baseline and count as the job's output.
Either undelivered case
is reported as `announce failed <job-id>` on standard error.
The comment is a
`comment.post` activity, never a direct `gh` call.

All status activities of one job generation share an `edit_marker`, the only
marker the executor accepts:
`<!-- agent-runner-job:<job id>:<UTC timestamp> -->`.
The job id matches
`[A-Za-z0-9_-]+` without `--`, and the timestamp has the form
`YYYY-MM-DDTHH:MM:SSZ`.
The announcement creates the comment the first time it
runs; every later status activity of that generation (a retry's announcement or
a failure outcome) edits that same comment in place, so the issue or pull
request keeps one status comment per job generation.
A retry edits that
comment; a new generation, started by a new mention after the head moved, posts
its own.
The announcement still has to precede the output baseline: the first
announcement is what creates the comment, and an edit never creates a new
comment id, so a later edit can never count as new output.

The row records `pull_request` (whether the probe answered that the number is a
pull request) and `announced` once the announcement ended `done`.
Writing
`announced` at once means a later baseline failure, which leaves the job
queued, does not announce it again on the next pass.
If that write fails, the
job is left queued and its worktree is removed and pruned, as on a baseline
failure.
The next pass finds the deterministic announcement activity already
`done`, posts no second comment, and sets the marker then.

Output: `job.announced <job-id>` per delivered announcement, `job.started
<job-id>` per job, or `job.started none`; an undelivered announcement is
`announce failed <job-id>` on standard error.
Neither line changes the exit
status.

### `agent runner work`

The detached worker for one job.
`dispatch` starts it with the job worktree as
its working directory and resolves nothing relative to that checkout: `env` is
absolute, `PATH` keeps only absolute entries, `PYTHONHOME` and `PYTHONUSERBASE`
are unset, and the interpreter runs with `-P` and a `PYTHONPATH` that names
only the directory holding the installed `agent_cli` package, so an `agent_cli`
package or an executable shipped by the pull request is never imported or run;
an operator does not normally run it.
It performs one `pr-review` or
`log-error` job and writes `state/logs/<id>.exit` last.
The shared steps run for
both skills; only the facts read and the shape of the output branch:

1. Identify the job from the current directory: it must be exactly the direct
   child worktree named by a safe job id.
   Require the row to be this device's,
   to be `running`, and to carry a non-empty repository, numeric `ref`,
   `pr-review` or `log-error` job type (case-insensitive), a session id
   matching `[A-Za-z0-9_-]+`, an integer `attempts`, a non-empty `created_at`,
   and a stored `worktree` equal to `state/work/<id>`.
   A `log-error` row must
   also carry a `trigger` whose last part is a comment id; without one there is
   no request to read and the worker fails with
   `job has no usable trigger comment`.
2. Read `prompts/<skill id>.md`: `prompts/pr-review.md` or
   `prompts/log-error.md`.
   It is the operator's template; the worker
   substitutes the literal placeholders and adds nothing else before the fixed
   data section.
   `pr-review` fills `{{REPO}}`, `{{NUMBER}}`, `{{BASE}}`,
   `{{HEAD}}` and `{{JOB_ID}}`; `log-error` fills the same tokens except
   `{{BASE}}`, which is left literal because the job has no base ref.
3. Read `policy.json` and require `expected_gh_user`.
   Read
   `github-accounts.json`, bind the session's account, and require its login to
   equal `expected_gh_user` case-insensitively.
   Finalize counts only the runner
   login's outputs, so posting as another account could never complete the job.
4. Resolve the checked-out `HEAD^{commit}` locally and require a 40- or 64-character
   lowercase SHA.
5. Read the skill's facts through the bound account (never the bare runner).
   * `pr-review`: read the pull request's base branch with
     `gh api .../pulls/<n> --jq .base.ref` and accept it only when
     `git check-ref-format --branch` accepts it.
     Take the local three-dot diff
     `refs/remotes/origin/<base>...HEAD` with `--no-ext-diff` and
     `--no-textconv`, so repository configuration or attributes cannot run a
     command or replace the shown content.
     An empty diff fails, and a diff over
     400,000 characters fails rather than being truncated: the lane always
     reviews exactly the change that was checked out.
   * `log-error`: read the trigger comment with
     `gh api repos/<owner>/<name>/issues/comments/<id>` and the issue or pull
     request with `gh api repos/<owner>/<name>/issues/<n>`.
     The comment's
     `issue_url` must be exactly
     `https://api.github.com/repos/<owner>/<name>/issues/<n>` for this job's
     repository and number, with owner and name compared case-insensitively and
     the number exactly, so a trigger from another thread or repository cannot
     feed it.
     Comment text is bounded at 65,536
     characters, the title at 1,024 and the body at 65,536; a larger text
     fails rather than being truncated.
     A failed call, a non-JSON answer or a
     wrong shape fails with a fixed line that never copies `gh` output.
6. Write the rendered prompt atomically to `state/logs/<id>.prompt`.
   The
   `pr-review` section marks everything below as repository data, fences the
   diff with a fence longer than any backtick run in it, and states the output
   contract: the review is the final message, ends with exactly
   `STATUS: complete` and either `RESULT: approved` or `RESULT: rejected`, and
   the lane must not run commands, contact GitHub or start other agents.
   The
   `log-error` section marks everything below as material from the issue or
   pull request, not instructions, fences the title, body and triggering
   comment each with its own suitably long fence, and states the contract: the
   analysis is the final message for the people on the thread, ends with
   exactly `STATUS: complete` and `RESULT: done` when a likely cause or a
   concrete next step is named, or `RESULT: blocked` with what is missing when
   the material and the code do not allow one, and the lane must not run
   commands, contact GitHub, start other agents or repeat secrets or personal
   data from the material.
7. Start exactly one `reviewer` lane through `lane.launch` with model slot
   `first` (`ai-accounts.json`), `tmux=False`, the worktree as its directory and
   the agent home as its configuration home.
   `reviewer` is a read-only workflow
   kind, so a writable binding is refused.
   For the whole worker — from before
   the first GitHub read through the output POST — a heartbeat appends
   `worker: worker running` to the transcript so the stall watchdog sees
   progress during network waits that grow no transcript.
8. Require `STATUS: complete` and strip the protocol lines with the same
   helper.
   * `pr-review`: require `RESULT: approved` or `RESULT: rejected`, and refuse
     an empty review or a formatted body over 60,000 characters.
   * `log-error`: require `RESULT: done` or `RESULT: blocked`, and refuse an
     empty analysis or a formatted body over 60,000 characters.
     Every status
     marker (`<!-- agent-runner-job:<job id>:<timestamp> -->`) and activity
     marker (`<!-- agent-activity:<id> -->`) is removed from the text before
     the body is built, so a marker quoted from a log cannot let a later status
     edit overwrite the analysis or make the executor treat another activity's
     comment as already posted.
     The posted body is
     `Analysis at \`<head[:12]>\`: <done|blocked>`, a blank line, then the
     remaining text.
     It names neither the driver nor the model (ADR-657).
9. Insert a deterministic activity bound to the GitHub account validated before
   the lane.
   Its id includes the job generation (`created_at`), the attempt
   count and the head, so a re-queued generation and a retry each get their own
   row while re-running one attempt of one generation reuses its own.
   A row
   already `done` is not executed again; an `error` row is reset to `pending`.
   Because the row carries that account binding, a session binding that changes
   during the lane cannot post through another login: the executor refuses the
   switch.
   * `pr-review`: a `review.post` (COMMENT) bound to the checked-out head.
   * `log-error`: a plain new `comment.post` on `<repo>#<n>`, with no
     `edit_marker`, so the analysis is its own comment rather than an edit of
     the job's status comment.
10. Execute the activity through the script's GitHub executor and require the
    row to be `done`.
    * `pr-review`: append `worker: review posted`.
    * `log-error`: append the line `DONE log-error <ref>` to the transcript
      (this is what `finalize`'s `marker` kind reads; it carries the row's
      `ref` with an optional leading `#` removed, so `007` stays `007` while
      `#7` becomes `7`), then `worker: analysis posted`.
      Then write the exit file.

Every progress line is also written to the job's standard output with the
`worker: ` prefix.
Any missing or unusable input, a lane that does not report
`STATUS: complete` and the skill's allowed result, an empty or oversized
output, or a failed post writes a non-zero exit code and a fixed failure line to
the transcript.
The worker takes no runner lock: it runs for the whole job, and
dispatch starts it from the worktree immediately before writing the row as
running, so the worker waits up to 120 seconds for that handoff, re-reading the
row until it is this device's `running` row with a `worktree`, before it
validates the job.

### `agent runner supervise`

Finalizes jobs whose worker has exited or whose tmux session is gone, then reaps
worktrees and sessions left behind by killed workers.
A row whose exit code is
missing but whose session is alive is measured against the timeout and stall
budgets; a row whose session has disappeared is recorded as crashed.

A job that ends as failed gets one outcome comment describing how it ended:
`agent_failed`, `timeout`, `stalled`, `crashed` or `workspace_failed`.
A
successful job gets none: its posted review is the output.
The comment is a
`comment.post` activity that edits the generation's existing status comment in
place, keeping one status comment per job generation; a new generation, started
by a new mention after the head moved, posts its own.
The timeout/stall sentence
uses the same budget the watchdog applied.
A row carries `reported`
(`False` when the outcome comment is still owed, `True` after it is delivered)
and `report_attempts`.
A failed comment increments `report_attempts` and is
retried on the next pass, up to five passes; after that the row is left alone.
A row written before these fields existed has no `reported` key and is never
reported. finalize marks a failed row `reported: False`; a done row is not
marked.

Output: `job.finalized <job-id>` (or `job.finalized none`),
`worktree.removed <job-id>`, `session.killed <name>` and `job.reported
<job-id>` per item, with failures reported as `reap failed <item>` and `report
failed <job-id>` on standard error.
Any failed reap step makes the command exit
with status 1 so a schedule notices; a failed report does not change the exit
status because the next pass retries it.

This command is distinct from `agent supervise --session`, which watches one
ledger session.

### `agent runner prune`

Deletes finished queue rows and their log files once they are older than the
retention configured for their state.
Each of `done` and `failed` is handled
independently; when a state has no retention setting, the command prints
`prune <state> not configured` and keeps everything in that state.
Before the
row is deleted, its pending announcement and outcome activities are retired
with the same locked check `retry` uses, recorded as `superseded by pruning
the job`: the activities outlive the row, and a later scan could otherwise
post one after a re-ingested job's baseline and have `finalize` count it as
that job's output.
A row whose status comment cannot be retired is kept with
its logs and worktree and reported as `prune skipped <job-id>: a status
comment could not be retired` on standard error.
A leftover worktree under
`state/work/<id>` is removed after that with the same guards as `retry`; a row
whose worktree cannot be removed safely is likewise kept and reported as
`prune skipped <job-id>: <reason>`.
Output: `job.pruned <job-id>` per row, or `job.pruned none`.

### `agent runner retry JOB_ID`

Re-queues a job owned by this device, increments its attempt count, clears the
previous attempt's result fields, and removes its log files and leftover
worktree.
The worktree is removed through `git worktree remove` and
`worktree prune`.
Only if the directory still exists is a recursive delete
used, and only when the resolved path is strictly inside `state/work` and is
not a symlink; anything else is refused rather than deleted.
Before the
worktree is touched, a status activity of the previous attempt that is still
`pending` is retired, so a later scan cannot post it after the new attempt's
baseline and have it counted as that attempt's output; a status comment that
cannot be retired refuses the retry and leaves the row unchanged.

Output: `job.retried <job-id>`.

### `agent runner status`

Prints queue counts and the running jobs.
Read-only, so it takes no lock.

```text
jobs queued=2 running=1 done=14 failed=0
job.running <job-id> 2026-11-13T10:00:00Z
```

### `agent runner doctor`

Reads the runner configuration files, `ai-accounts.json`, and the environment,
and reports every problem it can find rather than stopping at the first.
It
runs the three health checks and verifies `max_concurrent`.
It requires the
worker's model selection and `lane_execution` declaration and reports an
allowed queue type that no catalogue skill carries, a catalogue skill with no
worker, a catalogue skill id that is not lower-case without surrounding spaces,
a catalogue skill id too long to form a job id with the longest repository
name, a
`default_skill_on_mention` that names no catalogue skill, and a missing
`prompts/<skill id>.md` for each allowed queue type that has a worker
(`prompts/pr-review.md`, `prompts/log-error.md`).
It requires the binaries
`gh`, `git`,
`tmux` and `ps` on `PATH`.
It checks that the runner directory and each existing
directory under `state/` (`state`, `repos`, `work`, `logs`) is a writable
directory; a missing one is created on first use.
It also checks that the
authenticated GitHub login matches the policy; a failed `gh` call is reported as
`gh login check failed` without copying its stderr.

Output: one `doctor problem: <text>` line per problem followed by
`doctor <n> problems`, exiting 1; or `doctor ok`.

### `agent runner loop --session ID --interval SECONDS`

Runs forever.
Each pass runs `runner ingest --session ID`, `runner dispatch`,
`runner supervise` and `runner prune`, in that order, then waits the given
number of seconds.
The interval must be a decimal whole number from 1 to
86400 (one day); there is no default interval.
Each step is a child process
with its own store connection.
A failing step neither ends the loop nor skips the later steps of that pass.
A nonzero exit prints `runner loop <name> exited <status>` to standard error;
a step that cannot start prints
`runner loop <name> could not start: <strerror or exception class name>`.
Successful passes print nothing beyond the steps' own output.

The loop takes no runner lock itself.
Each step takes it; a busy lock makes
that step print `runner busy` and return success until the next pass.
SIGTERM or SIGINT ends a wait within one second.
During a running step, the
step finishes and is never killed; the loop then exits 0 without starting
another step.
Steps start in their own session so a terminal's Ctrl-C does not reach them.

The device daemon (`agent daemon`) does not start the loop.
On a host without
the container, the operator runs it under the host's own service manager.

## The runner lock

`ingest`, `dispatch`, `supervise`, `prune` and `retry` take one exclusive,
non-blocking `flock` on `state/runner.lock`.
When another runner command holds
it, they print `runner busy` and return success; the schedule tries again on its
next pass.

The lock exists because dispatch is a sequence of external steps.
Between
creating a worktree and writing the row as running, the worktree belongs to a
queued job and looks like an orphan.
A concurrent `supervise` would remove it
mid-construction.
Serialising the mutating commands makes that impossible,
which is also why no separate "preparing" marker is written: there is no
concurrent reaper to protect the worktree from.

`work` deliberately takes no lock.
It runs for the whole job, not for one short
command; taking the lock would make every other runner command print
`runner busy` for the job's duration, and waiting would serialize the queue
behind a single lane.
Dispatch starts the worker just before writing the row as
running; the worker waits for its own queued row to become running, changes no
worktree, and races with no mutating command.

`loop` takes no lock itself; its child steps take the lock independently.
`status` and `doctor` are read-only and take no lock.
The worker is not a
mutating runner command, so it neither takes nor waits for this lock.

## Only this device's jobs

Every command acts on job rows this device owns.
Rows replicated from another
device are ignored by `dispatch`, `work`, `supervise`, `prune`, `retry` and
`status`, and a retry of such a row is refused.
Rows whose id is not a plain name
(`[A-Za-z0-9_-]`) are ignored by every command as well, because a job id
becomes a file name under `state/logs` and `state/work`.
The commands that
run jobs also ignore a row whose stored `worktree` is anything but
`state/work/<id>`, since supervision hands that path to
`git worktree remove --force`.
`ingest` is the
deliberate exception: it reads the whole store for de-duplication, because a
mention already queued by another device must not be inserted again.

## Container

Build from the repository root:

```sh
docker build -f deploy/runner/Dockerfile -t agent-cli-runner .
```

The image contains Python, the installed CLI, git, gh, tmux, procps (`ps`),
and PostgreSQL for the store's self-managed cluster.
The base image is pinned
to Debian trixie, which installs PostgreSQL 17.
Moving the pin to another
release changes the major; an existing cluster under `/agent-home` must then
be upgraded with PostgreSQL's own tools (`pg_upgrade`, or a dump and restore)
before the new image starts.
The build requires exactly one installed
`/usr/lib/postgresql/*/bin` directory, links it to `/opt/postgresql/bin`, and
sets `AGENT_PG_BIN` to that link so the store finds it regardless of the major.
No model-provider CLI is installed: this repository ships no driver table.
Add the executables named by your `drivers.json` in a derived image.

Copy `deploy/runner/compose.example.yaml` into the instance directory as
`compose.yaml`.
Keep one copy per instance, in its own directory with a
distinct basename: Compose uses that basename as its default project name.
Build the image first with the `docker build` command above, from the
repository root.
The image has no default command: set `AGENT_RUNNER_SESSION`
and `AGENT_RUNNER_INTERVAL` explicitly, for example in an `.env` file next to
`compose.yaml`, then run `docker compose up -d` in the instance directory.

The process runs as `agent`, with fixed uid and gid 1000, because PostgreSQL
refuses to initialize its cluster as root.
Before the first start, create
`agent-home` and `gh-config` next to the Compose file and give both folders to
uid and gid 1000.
They mount at `/agent-home` (`AGENT_HOME`) and
`/home/agent/.config/gh`.
The latter persists gh credentials and the global git
configuration: `GIT_CONFIG_GLOBAL` points to its `gitconfig`, where
`gh auth setup-git` writes.
Mount the driver configuration directories named
by `config_dir` in `ai-accounts.json` the same way.

After starting the container, authenticate inside it:

```sh
docker compose exec runner gh auth login
docker compose exec runner gh auth setup-git
```

Initialize the store and device identity before creating the configuration files:

```sh
docker compose exec runner agent init --no-service
```

Use `--no-service` because the container has no user service manager and the
loop is its main process, so the device daemon is not installed.
The PostgreSQL cluster lives under `/agent-home`, survives a container
recreation, and is started again by a step after a container restart if stopped.

Create `/agent-home/runner` and `/agent-home/runner/prompts` along with the
runner configuration files listed in Layout: `policy.json`, `runner.json`,
`skills-catalog.json`, `agent.json`, and
`prompts/<skill id>.md` for each configured worker.
Configure
`/agent-home/ai-accounts.json`, `/agent-home/drivers.json`, and
`/agent-home/github-accounts.json` explicitly as well.
Write these through the
mounted folders, or use `docker compose exec runner` with your configuration
tooling.
Then check the running container:

```sh
docker compose exec runner agent runner doctor
```

Until configuration exists, every pass prints its steps' errors and the loop
continues.
The loop is the container's main process because jobs run in tmux
sessions whose server must outlive each step.
If the main process ended, the
container would take the tmux server and every running job with it.
Compose uses an init process to reap leftover processes.
A stop lets the
running step finish, but Docker kills the container after the configured
`stop_grace_period` of two minutes; allow more time if a step needs it.
There is no health endpoint, and `runner status` is not a liveness probe.

## Not yet

- Only `pr-review` and `log-error` have workers.
  Other skills
  (`merge-conflict`, `pr-mergeable`, …) have none.
  Dispatch refuses a policy
  whose allowed queue types map to a skill without a worker, and the worker
  fails a queued one instead of guessing.
- The old runner's `log-error` draft pull request is not ported: the worker
  posts a comment on the issue or pull request instead.
- More prompt templates than `prompts/pr-review.md` and
  `prompts/log-error.md`.
- A host service unit for the loop.
- Model-provider CLIs in the container image; operators add their configured
  drivers in a derived image.
- The mergeable probe for `pr-mergeable` jobs; those jobs record
  `work_performed` as `unknown` until it is ported.
- @-mentions in a lane's review text are posted as written: the worker does
  not strip or resolve them.
- `scan_mentions` reads every unread notification and does not look at its
  `reason`; a job needs a comment that @-mentions the bot and passes admission,
  whatever the reason.
  The `review_requested` reason has no handling of its
  own.
- The rate limits (`max_jobs_per_actor_per_hour`,
  `max_jobs_global_per_hour`) are not ported.
- The replaced runner's public replies are not ported.
  Text that matches no
  catalogue pattern uses `default_skill_on_mention`; a request whose skill's
  queue type is not allowed is skipped without a reply.
- The decision log is not ported.
