# PULL-REPOS – contract changes

ADR-027 section 3 (additive: every message that was valid stays valid).
On 2026-12-23 task 01a2a250 moved to another device seven times.
Each new VM's guest knew no pull request of the task, so the session's first change of the repository was journaled `session.pr_missing` four times, and the session sent `github.create_pull_request` again four times to teach the guest, each answered `duplicate`.
The hub now names the repositories of the task's open pull requests it knows with the session's start, and the guest knows them from the start.

## Device state

Producer: the hub; consumer: the runner.

- `api/device-state.response.json` session entry: the new optional `pull_repos`, only when there is one and only on a main session, in every state, `suspended` included.
- The runner builds every start and resume from the device state it holds, also the platform's own resumes of a resting session without a prompt (a working mode's job, a ping, the auto-fix, the obligations, the conflict watch, a continuation, a Telegram wake).
- The hub reads it in one statement driven from the open core pull requests of the listed sessions' organizations (`agent_hub.sessions.pull_repos.of_tasks`), so its cost follows their number, not the number of sessions.
- It lists the repositories, `owner/name` in lower case, of the open core pull requests whose responsible task is the session's task (`agent_hub.sessions.pull_repos`, ADR-1137 section 6), sorted, at most 100.
- A pull request of another task, a merged or closed one and one of a repository outside the core list name nothing.
- Only the listed, coordinated core repositories count: one removed from the core list, and one the hub reads only for the overview (`coordinated` false, ADR-1516 section 2), are outside it, like for the other reads of a task's open pull requests.
- An older runner reads past the field, so its new VMs' guests still tell such a session to open a pull request its task has: runner raise `PR-2444` (rule E-89).
- Fixture: `fixtures/api/device-state.response/valid/pull-repos.json`, `invalid/pull-repos-empty.json`.

## Guest sessions

Producer: the runner; consumer: the guest (`src/agent_guest/contract_changes/PULL-REPOS.json`).

- `guest/sessions-create.request.json`: the new optional top-level `pull_repos`, the same list, for a new start, a start again, a restored start and every resume, with or without a prompt.
- The runner sends it only for a main session the hub names it for, and only to a guest with the change (`agent_runner.sessions.pull_repos`); an older guest's contract would refuse it, so such a guest keeps the former behaviour.
- The guest adds the repositories to the task's known pull requests (`agent_guest.draftpr.seed`), so the session's first change of such a repository says nothing and journals no `session.pr_missing`.
- Fixtures: `fixtures/guest/sessions-create.request/{valid/pull-repos,invalid/pull-repos-upper-case}`.
