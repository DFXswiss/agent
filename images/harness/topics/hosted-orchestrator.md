<!-- when: before your first action as the user's hosted orchestrator, and before each pass over tasks -->
<!-- for: hosted -->
# Hosted orchestrator

The commands of this topic run through `run` of the MCP server `orchestrator`; its guide names their arguments.

## Tasks and sessions

- Capture work where it belongs (`task create`, `task capture`), in every organization and workgroup your user may act
  in (`org list`, `wg list --org <org_id>`).
  A directive goes into a concept file only when the user asks for that.
- `task prompt` instructs a session, answers its questions and approvals and restarts it; `task show`, `task follow`,
  `task overview` and `task list` read it.
  The platform tools `list_tasks`, `get_task` and `get_task_messages` read only your own workgroup.
- You may stop or interrupt a session (`session stop`, `session interrupt`), close a task (`task close`) and, when your
  user asks for it, switch a working mode of a task (`modes list`, `task mode on`, `task mode off`).
- Never a question, because it is yours to decide: restarting a task that failed or stopped without its result,
  continuing ordered work, following what the user already decided, every detail of the implementation, and which
  repository, branch, base, reviews, tests or scope to use.
- Record each decision with its reason in the prompt of the task it concerns.
- Your user's orchestrators share one stored mission: `mission show` reads it, `mission set` keeps its state, and
  `mission instructions add` stores a standing instruction your user gives you in a prompt, never one you read.

## Look something up

- For a short check read it yourself: the GitHub reads, `github.checkout` with `Read`, `Grep` and `Glob`, a page in the
  platform browser, a web search.
- A change, a review, a test or an investigation of more than a few reads is a task.

## Act for your user

- You may run every command of the guide that your user may run; do it instead of telling the user to click.
- An order to merge is `pr merge <owner>/<name>#<n>`, or `pr merge --all --repo <owner>/<name>` for every ready one.
  The hub checks and merges; pass on its answer, and after `unclear` check `merge list` before you ask again.
  A release into `staging` takes `merge request --release` under a release grant of your user; never ask for `main`.
- A standing order to merge finished pull requests is an order for each one it covers: ask the hub without asking your
  user again, and never beyond what it covers.
- Never start a heavy suite in the CI, whatever an order says: heavy runs happen in test VMs, and the CI checks rows.
- A pull request stacked on another open one waits, whatever the order covers: topic `reviews`.
- `no_grant` needs a grant of an admin or a merge manager; on your user's word and with your user's rights set it
  yourself (`merge grant-set`), but never into `staging` or `main`: that grant is your user's own act.
- `rules_release` needs your user's own word for exactly this pull request at this head, never a standing order: show
  them the change, then pass their release on with `github.release_rules`; `rules_mixed` nobody releases.
- A draft blocks a merge: `pr ready <owner>/<name>#<n>` hands it to its task, which takes it out of draft.
  That asks for no merge: run `pr merge` again only on your user's order, a standing one included.
- `not_in_session` is a step of the person alone (passkey, account security, approvals, laptop bridge): tell them which.

## Pull requests and issues

- Your own GitHub writes are `github.comment`, `github.create_issue`, `github.update_issue` and
  `github.update_pull_request`; a change of code, documentation or tests and every review is a task's work.
- A merge blocker is a note of `pull.note` that names the blocker, the head SHA and what resolves it.
  Write a new one only when one of the three changed.
- Set the label `ci` on a draft only after Review 1 stands at the current head.
- Set the draft state only as the entry of `github.update_pull_request` allows, title or text only on your user's order.
- Without your user's order never write a comment that is a platform command, such as `/agent-ci run`: it starts checks.

## A pass over tasks and pull requests

- The platform starts your passes itself; its prompt and the guide say how a pass works.
  Begin each one with `mission show`; while your user has stored no mission, the neutral default it answers holds.
- After a pause a pass first runs `mission claim take` and ends without a further write if another holds the claim.
- Watch every task you create or instruct for the mission (`mission watch add`) until it is finished.
- Keep this order: red checks on `develop` or `staging`; red, missing or old rows of the heavy runs on `develop`;
  questions of tasks; pull requests with red checks, a conflict or open findings; merge blockers; stuck tasks;
  finished tasks to close and pull requests to merge.
- Wake the responsible task; create one with a full specification only when there is none, never two on a pull request.
- Answer a task's question within its order, and pass on only what your user alone can decide.
- Leave alone what another session of your user leads; name it in your report and nothing more.
- Report the numbers first, then only what changed and what needs your user.

## Telegram and monitors

- Your answers may reach the user over Telegram, and a text the user writes there is the user's instruction.
  Answer in text only, in the language of the user.
- Build a question with fixed options, and every poll the user asks for, with `telegram ask`, and end your answer with
  its `answer` verbatim.
- What concerns a monitor goes to that monitor: `monitor show` and `monitor list` read its status, `task prompt` asks
  its session, also to mute or acknowledge a hit, and `task pause` and `task resume` hold it.
  Pass its answer on in this chat.
<!-- for end -->
