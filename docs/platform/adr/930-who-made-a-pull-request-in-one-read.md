# ADR-930: Who made a pull request, in one read

Status: Accepted (2026-12-11); amends [ADR-650](650-from-a-pull-request-to-every-involved-task-and-session.md)
section 3 (the reading)

- [KONZEPT](../KONZEPT.md): [E-50](../KONZEPT.md#e-50), [E-58](../KONZEPT.md#e-58)
- Deviates from DESIGN.md: no
- Summary: `GET /v1/me/pr-involvement?at=<wg>.<epoch>.<tag>` takes the opaque tags of one pull request under every workgroup epoch the client holds and answers, in one read and only for the workgroups the caller reads, what the workgroup route of ADR-650 answers plus each task's number, state, owner, the person behind the owner and its sealed newest title.
  `agent-platform pr who <pull request>` answers "who made it" from that one read, without `--wg`; `pr show` names the person, number and title on each involved task.

(Numbered after its pull request, `adr/README.md`.)

## Context

Measured on 2026-12-11: finding out who made DFXswiss/agent#919 took the orchestrator many calls and more than a
minute.
`pr show <url>` names the task and session IDs of the involvement but no person and no task title, needs
`--wg` to find the pull request reliably and took 2.6 s for its own call; the person was only reachable by listing
about 1200 tasks of the organization and matching the task ID, and then a second lookup for the person's name.
`pr list --org <org> --limit 2` did not finish within 120 s.

The cause: the client asked the hub once per workgroup and epoch (`GET /v1/workgroups/{wg}/pr-involvement/{epoch}/{tag}`)
and read every title of each workgroup's tasks to name the tasks.
The hub can still not read which pull request a tag
names (04-crypto.md section 4.11): only a member holding the workgroup key computes the tag.

## Decision

### 1. One read for every workgroup and epoch (`GET /v1/me/pr-involvement`)

The client computes the pull request's tag under every epoch of every workgroup it reads and names them all as
repeated `at=<wg>.<epoch>.<tag>` (1 to 200; more are split into several reads).
Right `user`; the hub checks `wg:read`
for each named workgroup as the workgroup route does and lists the others in `unread` without looking at their tags,
so nobody learns whether a workgroup they do not read knows the pull request.
For every named tag a link or an
involvement row names, the answer carries the workgroup route's answer unchanged (`places`); a tag nothing names is
left out.
One query finds those tags through the primary key of `hub.pr_link` and the index `pr_involvement_pull`; no
task is scanned and no GitHub call is made.

### 2. The person and the title with each task

For each named task the answer adds its `number`, `state`, `owner_id`, the person behind the owner (`person_id`: the
owner itself, `owner_kind` `user`, or the user of an owning agent of `hub.agent`, `agent`) and `title`, the task's
newest `task.meta` event exactly as stored.
The client opens and verifies the title with the workgroup key and names
the person from the organization's verified profile events.
`verified` says that the verified log knows the owner the
hub names as that person, or as an agent whose user is that person; who owns a task stays the hub's record.

### 3. `pr who`

`agent-platform pr who <address or owner/name#n>` answers in one call: the creating task (a session `created` or
`adopted` the pull request) with its number, title, state, creating session and person, every other task that took
part with its roles, and one plain sentence.
The tool sees only the workgroups the user reads: without a creating
session there, the answer says "No platform session in the workgroups you read made this pull request" - never that
nobody on the platform made it, since a workgroup the user does not read may have - and names the author as GitHub
shows it publicly (`GET /repos/{owner}/{repo}/pulls/{number}` without a credential; a private repository answers
`not_found`, GitHub's limit for requests without a sign-in `rate_limited`).
`pr show` reads the same way and names the person, number and title on each involved task.

### 4. Speed

The hub answers the lookup within 100 ms (tests: `tests/platform/hub/contexts/test_pr_who.py`, the whole route with
signature, rights and read audit for 99 tags, 30 of them in workgroups of the organization the caller does not read
and 30 in unknown workgroups, next to 300 other pull requests).
The client's own work before the read - the verified organization logs, the wraps and the workgroup keys it needs to
compute the tags - is not part of that bound: a process of the agent tool that starts cold reads them first.

## Consequences

- An older hub answers the new route `404`; the client then reads one workgroup and epoch at a time as before, without
  person and number.
- A newest `task.meta` event that does not verify, or whose epoch's key the user does not hold (locked), gives no title
  in the one read (the workgroup read used the newest one that verifies).
- The newest `task.meta` event of a task is found through the partial index `event_task_meta (task_id, scope_seq DESC)
  WHERE kind = 'task.meta'` (migration `20261211110549_task_meta_newest`), one probe per task however long the task
  ran, like `event_task_agent_name` for the agent's name.
- The person's name stays a sealed profile event of the organization: the tool reads the organization's profile events
  once per command; the hub never learns names.
- The web client keeps its reads; it may use the route later.
