# Parity inventory: the agent tool and the parity matrix

This list covers the command line tool `src/agent_platform` with its guide, the local tool `src/agent_cli`, and [agent-parity.md](../agent-parity.md) with its two tests.
It judges each place against one rule: an agent with full access may do what its person may do with the same rights, and gets the same result.
The rule has no exception: a step that only the person can do is a defect, also where a written decision keeps it today.
Paths without a directory lie in `src/agent_platform/`; line numbers are those of commit `1d6cc9537c88efc8e22259d0ece5739630b45909`.

Verdicts, exactly one per place:

- `unintended`: a restriction or a wrong answer that no written decision names; the smallest correct repair stands with it.
- `kept for the person today, to be opened`, short `kept`: only the person can do the step.
  Its group and what opens it stand in [Steps kept for the person today](#steps-kept-for-the-person-today).
- `impossible for a program`: the place belongs to a browser or a public page and restricts no agent against its person.
- `not full access`: the limit binds a session or a subagent without full access.
- `equal`: agent and person get the same result.

The numbers `U…` and `D…` refer to the entries of the last two sections.
A letter before a `D…` is the group whose pull request opens the step:

- A: agents, sign-in and keys.
- B: production release and deploy approval.
- C: acts on GitHub with the person's own account.
- D: screens, bridges, secrets and the remaining `n/a` rows of the tool.

## Matrix rows `n/a` and `pending`

Line numbers are those of `docs/platform/agent-parity.md`.

- `landing` (73): `impossible for a program`; a page for people without an account, the agent pairs with `pair` and reads `status`.
- `offers-read` (77): `equal`; the page's route takes no sign-in, so an agent reads the same figures from it.
- `login-unlock` (89): `impossible for a program`; there is no browser session to unlock, the agent's key signs every request.
- `sign-out` (97): `impossible for a program`; it ends a browser session, an agent ends its own access with `agents revoke`.
- `stay-signed-in` (101): `impossible for a program`; it renews a browser session, an agent's key needs no renewal.
- `push-subscribe` (125): `impossible for a program`; it needs a service worker and the browser's push service, the agent reads `notifications list`.
- `vault-reveal` (393): `kept` (group D, D1).
- `release-keys-add` (526): `kept` (group B, D2).
- `release-approve` (542): `kept` (group B, D3).
- `release-canary` (546): `kept` (group B, D3); the canary task follows the approval of the one who approved.
- `deploy-pending` (574): `unintended` (U4); the tool has the action, the row says it has none.
- `passkey-forget-browser` (578): `impossible for a program`; it deletes a key only a browser keeps.
- `step-confirmations-confirm` (602): `kept` (group A, D4).
- `support-area` (823) and `support-read-write` (827): `unintended` (U1); as remaining `n/a` rows they belong to group D.
- `session-terminal` (998): `kept` (group D, D5).
- `situation-view` (1232, the only `pending` row): `unintended` (U5).
- `session-orchestrator` (1244) and `hosted-orchestrator-start` (1268): `kept` (group A, D6).
- `release-reviews` (1272): `kept` (group B, D7).
- `error-pages` (1280): `equal`; every failure of the tool is one JSON object with its next step.
- `ui-health-report` (1284): `impossible for a program`; a browser measures its own main thread, nobody acts or reads.

### Rows `done` that open a browser or stop at the person

- `passkey-add` (514, `security.py:234`): `kept` (group A, D16); the command opens the settings page and answers `opened`.
- `recovery-new` (582, `security.py:240`): `kept` (group A, D17) for an agent with its own identity, which gets the page and `opened`.
  An agent that holds the user's identity makes the code itself: `equal`.
- `connect-agent` (61) and `agents-pair` (590, `pairing.py:140`, `:580`, `:643`): `kept` (group A, D8).
- `agents-confirm` (594, `alone.py:448`): `kept` (group A, D8) on an account with a passkey, `equal` on an account without one.
- `agents-revoke` (610): `kept` (group A, D4) where the hub asks for the confirmation, else `equal`; its answer has a gap (U7).
- `deploy-approve` (554, `deploy.py:1117`): `kept` (group B, D9).
- `person-acts` (1276): `kept` (group C, D10) for the confirmation, `unintended` (U3) for the acts without a command.
- `hosted-orchestrator-open` (1264), `task-sessions-all` (1508), `task-ci-runs` (1512), `open-pulls` (1520): `unintended` (U2).
- `github-owner` (1524), `pull-overview-setting` (1528), `pr-records` (1582): `unintended` (U2).
- `task-todos` (1576): `unintended` (U6); the commands exist and the row denies them.

### Without a person

Line numbers 2509 to 2744 hold one entry per step that names a person, a browser or a passkey.

- Kind `built`, `equal`: `action:register`, `action:platform-browser`, `action:github-token`, `action:github-company-accounts`.
- Kind `built`, `equal`: `next:not_paired`, `next:agent_revoked`, `next:pairing_timeout`, `next:pairing_failed`, `next:hub_too_old`.
- Kind `built`, `equal`: `next:remote.NEXT_WAITING`, `next:remote.NEXT_CONFIRMED`, `next:no_write_access`, `next:worklog_not_yours`.
- Kind `built`, `equal`: `next:not_inviter`, `next:rotation_pending`, `next:community_key_missing`, `next:readers_changed`, `next:message_unverified`, `next:to`.
- Kind `built`, `equal`: `next:github_not_connected`, `next:github_missing`, `next:github_changed`, `next:github_release_not_given_back`, `next:github_release_not_moved`.
- Kind `built`, `equal`: `next:claude_unused`, `next:openai_unused`, `next:not_moved_by_you`, `next:program_exists`, `next:kas_org_unconfirmed`.
- Kind `built`, `equal`: `next:claim_held`, `next:led_by_other`, `next:lead_name_missing`, `next:mission_base_stale`, `next:org_admin`.
- Kind `built`, `equal` for the row, while the text of the code itself sends the person to the settings: `next:claim_lost` (U8).
- Kind `built`, `not full access`: `next:ci_start_session`, `next:mode_needs_instruction`, `next:orchestrator_only`, `next:workflow_run_session`.
  They stop the agent of a task's session; a local agent and the hosted orchestrator run the commands.
- Kind `built`, `kept` (group A): `action:connect-agent` and `action:agents-pair` (D8), `next:confirmation_required` and `next:confirmation_declined` (D4).
- Kind `built`, `kept` (group A) on an account with a passkey: `action:recovery-new` (D17), `action:passkey-add` (D16).
- Kind `built`: `next:not_in_session` is `not full access` for a task's session; the hosted orchestrator's part is U9 and D11.
- Kind `person`: `next:not_own_account` (2628) is `kept` (group A, D8).
- Kind `outside`, `kept` (group D, D18): `action:credential-claude-login`, `action:credential-claude-relay`, `next:setup_token_failed`, `next:login_code`.
- Kind `outside`, `equal`: `next:claude_login_missing`, `next:claude_login_expired`, `next:claude_missing`, `next:claude_expired`, `next:claude_unreadable`.
- Kind `outside`, `equal`: `next:openai_missing`, `next:openai_expired`, `next:openai_unreadable`.
  A person has the same steps at the provider, and the agent stores an existing login or key by command.
- Kind `outside`, `kept` (group D, D19): `action:task-waiting`, `action:github-connect`, `action:github-accounts`.
  The same holds for `next:waiting.CONNECT` and `next:github_login_missing`.
- Kind `outside`, `kept` (group D, D20): `action:telegram-link`, `next:wait_needs_request`, `next:no_telegram_bot`.
  An account of an agent alone also lacks the hosted orchestrator (D6).
- Kind `outside`, `kept` (group D): `next:human_only` (D12), `action:screen-take-over`, `next:screen_not_opened` and `next:vnc_target` (D13).
- Kind `outside`, `kept`: `next:owner_only` (group D, D11), `next:deploy_refused` (group B, D9), `action:person-acts` (group C, D10).
- Kind `outside`, `equal`: `next:ci_start_action_off`; the hub has the start off for everybody.
- Kind `outside`, `equal`: `next:mac_unsupported`, `next:admin_cancelled`; the Mac and its administrator dialog ask everybody.
- Kind `outside`, `kept` (group D, D21): `next:state`, a mailbox provider's sign-in page.

### What the two tests leave open

- `tests/platform/test_agent_parity.py` accepts a row whose only command is `api <METHOD> <path>`, although the matrix rules that out (lines 7 and 8).
- It accepts any reason of 20 characters in parentheses for `n/a`, also one that names no decision.
- It checks that a command exists, not that its effect is that of the web client, and not that a refusal reaches the answer.
- `tests/platform/test_without_person.py` reads the fixed `next` texts and misses the texts in `personacts.py`, `prmerge.py`, `security.py` and `hub.py`.

## Commands that tell agent and person apart

- `account.py:71` `user_identity_only`: refuses an agent with its own identity (`owner_only`); `kept` (group D, D11).
  Callers are `kas_mailbox.py:503` (`subscriptions mailbox --from-kas`) and `orgkas.py:490` (`credentials reveal-kas`).
- `alone.py:363` (`recover`), `alone.py:448` (`agents confirm`), `delegate.py:39`: refused as `not_own_account`; `kept` (group A, D8).
- `pairing.py:140`, `:580`, `:643`: `pair` and the pairing of a registration open the approval page; `kept` (group A, D8).
- `selfadd.py:81`, `convert.py:84`: an agent with its own identity adds itself to an organization, one without converts first; `equal` in effect.
- `trust.py:109` `org catch-up --trust`: takes the exact name only the person confirms; `kept` (group A, D14).
- `hub.py:251` step confirmation: tells the agent to ask its person, waits up to 300 seconds and repeats the request; `kept` (group A, D4).
- `security.py:549` `confirmations list|decline`: `equal`; confirming is D4.
- `security.py:234`, `security.py:240`: open the settings page and answer `opened`; `kept` (group A, D16 and D17).
- `revoke.py:137`: revoking itself after a confirmation leaves the clean-up of the logs to other clients; `unintended` (U7).
- `deploy.py:1117` `deploy sign`: reads the confirmation from a terminal only (`no_terminal`); `kept` (group B, D9).
- `deploy.py:1012`: a release request is refused and sent to the page of the pull request; `kept` (group B, D3).
- `personacts.py:192`, `:356`, `:436`: every act of the person on GitHub waits for their passkey; `kept` (group C, D10).
- `personacts.py:76` `release_base`: no act into `main`, `master` or `staging` of a repository the hub does not keep; `kept` (group C, D10).
- `prmerge.py:592` `pr ready`: hands the step to the session of the pull request's task and answers `handed`.
  The person's own Ready is `pr ready --own-account`, so the result is the same with that option: `equal`.
- `prmerge.py:475`: a blocker names the own-account way as its next step; `equal`.
- `subscriptions.py:1819` `subscriptions check --click`: refused for an agent with its own identity (`human_only`); `kept` (group D, D12).
- `devicereq.py:733`, `creds.py:630`, `:678`, `:817`, `subscriptions.py:1557`: open a provider's sign-in page; `kept` (group D, D18 and D19).
- `mailboxes.py:476` `mailbox signin`: opens the provider's sign-in page; `kept` (group D, D21).
- `vnc.py` and the option `--vnc`: open the viewer on the person's computer; `kept` (group D, D13).
- `telegrambot.py:416` `telegram connect --confirm-notice`: the agent passes the option after its person agreed; `equal`, the web client asks for the same agreement.
- `modelaccess.py:313` `task_owner_only`: `equal`; the hub refuses everybody but the owner of the task.
- `window.py:106`, `:191`, `:612`, `ptyrelay.py:93`: need a terminal and else open one or name the command; `equal`.
- `ownmac.py` administrator dialog: `equal`; macOS asks everybody.
- `relay.py:65` and `:114`: commands refused in a session (`not_in_session`); see the next list.
- `hub.py:161`, `hub.py:245`: no anonymous request and no WebSocket in a session; `not full access` for a task's session.
- `cistart.py`, `workflowruns.py:95`, `missionclaim.py:47`, `mergerequests.py` (`mode_needs_instruction`): `not full access`.
- `src/agent_cli/main.py:2149`, `src/agent_cli/account_login.py:310`, `:446`, `:608`, `:619`: open a sign-in page; `kept` (group D, D18).
- `src/agent_cli/coordinator_common.py:2025`: its workers get no GitHub access; `not full access`.

### Commands refused in the hosted orchestrator's session

The hosted orchestrator has full access, and ADR-1750 section 4 calls each remaining difference to a local agent a gap, not an exception.

- `pair`, `register`, `recover`: `kept` (group A, D6); the guest pairs the session's agent, never its model.
- `passkey add`: `kept` (group A, D16), as for a local agent.
- `recovery new`, `vnc`, and the options `--vnc`, `--click`, `--from-kas`: `unintended` (U9), open as the rest of gap G1.
- `credentials show-kas|reveal-kas|move-kas|delete-kas`, `credentials set-kas`, `subscriptions org-rotate`: `kept` (group D, D11).
- `host on|off|release|confirm|allow|revoke`: `kept` (group D, D15).
- `mailbox signin`: `kept` (group D, D21); `claude login`, `program login` and `vault telegram`: `kept` (group D, D18 and D20).
- `window`, `mcp`, `install-connector`, `community serve`, `rules sync`, `device add|remove|profile`: `equal`.
  They act on the computer the tool runs on, and the person too runs them only at that computer; no page of the web client offers them.
- `--file`, `--output`, `--private-key` with a path: `equal`; the tool `run` carries the files instead (gap G2).

## Refusals reported as success

`cli.execute` answers `ok: true` and exit code 0 unless the command raises.
No entry here tells an agent from a person, but each hides or understates a refusal, which the rule forbids; the shared verdict is `unintended` (U10).

### Without any trace in the answer

- `wgsettings.py:195` with `:238` and `:253`: `PUT …/merge-constraints` refused in `wg repos`; `_repos_result` drops the text.
  Another change repairs this place, so it is listed here only.
- `tasks.py:586`: `task create` drops a default working mode after `mode_needs_instruction`; only the shorter `modes` shows it.
- `tasks.py:271` `ensure_device`: the refused assignment of a device in `task create`; the answer says `assigned_device: null` without a reason.
- `names.py:145`: `org admit` closes settled invitations; refused, `closed_invites` is empty.
- `revoke.py:65`, `revoke.py:73`: `agents revoke` passes over an unreadable `me` or organization log; `removed` and `left` are incomplete.
- `selfadd.py:85`: an unreadable `me` ends the self-adding of the agent in the upkeep.
- `keywraps.py:55`, `keywraps.py:69`: `org catch-up` drops wraps of the credential key; only fewer `wrapped` than `offered` shows it.
- `trust.py:48`, `trust.py:58`: organizations whose log or name does not open are missing from the waiting ones.
- `support.py:146`: `wg support list` leaves out an organization whose log cannot be read.
- `devices.py:252`: `device list` writes missing labels; a refused write is skipped.
- `ownmac.py:346`: `device add` could not store the name; the field `name` is absent.
- `ownmac.py:301`: a failed `device add` cannot withdraw its invitation; the first failure is raised and the open invitation is not named.
- `identities.py:333`, `identities.py:405`: the hint and the names of accounts are empty when their read is refused.
- `identities.py:654`: a record another writer changed meanwhile is not sealed again and not named.
- `mailboxes.py:566`, `creds.py:283`, `identities.py:461`: deleting what the hub does not find answers `deleted`.
- `creds.py:751`: after a login the hint that it serves no own session is absent when the stored record cannot be read.
- `kas_mailbox.py:222`: a refused end of the reservation; it ends by itself later.
- `claude.py:637`: the first synchronization of `service install` fails and the service is installed all the same.
- `stalled.py:185`: a person's task that cannot be read counts as not open.
- `terminal.py:254`: the last word of the device about a closed terminal is dropped.

### Named in a field beside `ok: true`

- `wgsettings.py:209`: `wg settings` answers `status: set` and names the refused `merge_constraints`; repaired by another change.
- `membership.py:130` `follow_up`: `pending_rotation` and `credentials` hold `{"error": …}` beside `changed: true`.
  Commands: `member role`, `member remove`, `wg ungrant`, `wg archive`, `device unassign`, `device remove`, `support revoke`.
  Commands: `org leave`, `org rotate`, `device unassign --org` (`devices.py:303`), `agents revoke` (`revoke.py:172`).
- `names.py:138`: `org admit --name` answers `name_saved: false` and `name_error`.
- `names.py:155`: `org invite --name` answers `name_saved: false`.
- `upkeep.py:51`: every writing command answers `upkeep.errors` with the refused step.
  Steps are `agents`, `agent_add`, `orgs`, `rotation`, `trust`, `credentials` and `catch_up`.
- `alone.py:298`: `register --own-account` answers `org_id: null` and `org_failure`.
- `cli.py:454`: `org show` answers `own_name: "failed"` or `org_names: "failed"`, without the code of the refusal.
- `cli.py:162`, `orgs.py:145`: a display name that cannot be read is null.
- `orgs.py:997`: `device assign` answers `cred_wrap: false` and writes one line to standard error.
- `orgs.py:863`: `device assign --org` answers `keys_pending`.
- `coordinatordefault.py:55`: `task create` answers the warning `default_modes_unread`; the task starts without the default modes.
- `credkey.py:346`: the rotation of the credential key answers `not_owed` with `org_log_unavailable` or `cred_epoch_unjudged`.
- `credkey.py:525`, `credkey.py:569`: `<name>_rewrap_error` and `vault_rewrap_error`; the old records stay under the old key.
- `involvement.py:531`: `pr fix-conflicts` answers `asked.recorded: false`; the instruction is sent.
- `subscriptions.py:1416`: `subscriptions add` answers `use_failed`; the login is stored and serves nobody else.
- `subscriptions.py:1743`: `subscriptions add-many` answers one `error` or one failed step per row.
- `orgsubs.py:832`, `orgsubs.py:1118`: `subscriptions transfer` answers entries with `state: failed` in `moved` and `items`.
- `orgsubs.py:365`, `orgsubs.py:793`: `not_compared` and `left_out` of a transfer.
- `ownlogins.py:305`: a login stored in one own record names the others that did not get it in `waiting`.
- `subaddresses.py:802`: `subscriptions addresses` answers `skipped` with its reason.
- `watchers.py:134`: `task mention` answers the persons that were not told in `skipped`.
- `community.py:502`: `community serve` counts `skipped`.
- `identities.py:461`, `creds.py:634`: `github remove` and `github disconnect` answer `revoked_at_github: false` with the address where the token is revoked.
- `mailboxes.py:556`: `mailbox remove` answers the records it left in `left`.
- `ownmac.py:357`: `device add` answers `ready: false` and `next`.
- `revoke.py:141`: a confirmed revocation of itself answers `cleanup: other_clients`.
- `mergerequests.py:429`: `merge show` answers `history_refused`.
- Reads only: `pulls.py:793` `auto_fix_error`, `pullstate.py:258` `status_error`, `prwho.py:74` `person_error`, `prname.py:73` `unavailable`.
- Reads only: `involvement.py:374` `unread`, `lookup.py:219` `errors`, `todos.py:182` `unreadable`, `stalled.py:235` `stalled_complete`.
- Reads only: `customfields.py:806` `complete`, `tickets.py:450` `not_unique: null`, `workvm.py:282` `partial`.
- Reads only: `subscriptions.py:1055` and `inbox.py:544`, a name that is null; `subaddresses.py:385`, an address that is null.

### The requested act itself did not happen, still `ok: true`

- `prmerge.py:319`, `:362`, `:386`, `:494`: `pr merge` with the outcome `blocked`, `pending`, `unclear`, `cancelled` or `failed`, and `verified: false`.
- `prmerge.py:592`: `pr ready` with the outcome `blocked`; `handed` says that a session was asked, not that the draft ended.
- `personacts.py:288`, `:356`, `:436`: `pr merge|ready --own-account` and `workflow-run rerun --own-account` with `blocked`, `failed`, `unclear` or `pending`.
- `mergerequests.py:401`: `merge request` in a repository the hub does not keep answers the same outcomes.
- `mergerequests.py:389`, `:478`: `merge request` and `merge show --follow` with the state `refused` or `failed`.
- `workflowruns.py:122`, `:187`: a workflow request with the state `refused` or `unsettled`.
- `cistart.py:179`: `pr ci-start` answers the stored start; a refusal by the controller shows only in `pr ci-starts`.
- `devicereq.py:723`: `credentials check` and `mailbox check` with `valid: false`; only a failed request is raised.
- `security.py:234`, `security.py:240`: `passkey add` and `recovery new` answer `opened`; nothing was created.
- `hostchrome.py:1808`, `:2068`: a failed browser action; the command answers its own `ok: false`, so this one is right.

### Checked and right

These raise with what was already done: `credkey.py:595`, `vault.py:514`, `identities.py:683`, `kas_mailbox.py:637`, `taskimport.py:715`, `modes.py:127`, `monitors.py:218`.
`task import` without `--apply` is a dry run and names its row errors; with `--apply` one row error refuses the whole run.
`worklogs.py:210`: the log of the work is stored first; a refused note raises, and the answer does not say that the log exists (U10).
`todos.py:209`: the sealed text is stored first; a refused to-do raises and leaves only an unused text.

## Same effect

- Members, roles, removal, devices: `equal`; tool and web client send the same log batch, and the rotation follows in the tool at once and in the web client as a job.
- `device assign`: `equal`; both wrap the credential key of the acting user afterwards as a best effort.
- `wg settings`: `equal` in requests; the web client's `publishConstraints` (`web/src/core/wg-settings/settings.ts:462`) also returns false that `saveSettings` drops.
  The gap of U10 therefore exists in the web client too.
- `pr fix-conflicts`: `equal`; both send the instruction and record who asked, and a refused record never fails the send.
- `task create`: `equal` in the default modes; the web client shows them ticked before the send, the tool names them in the request.
  A dropped mode is visible to the person before sending and invisible to the agent afterwards (U10).
- `org admit`: `equal`; both prove the identity against the platform log and send one batch.
- `agents revoke`: `equal` for another agent; for itself the web client's job `agents` finishes the clean-up (U7).
- `deploy pending`: `unintended` (U4); it reads the targets' mailboxes, while the web client reads `GET /v1/orgs/{org}/deploy-attention`.
- Acts on GitHub: `unintended` (U3); the web client offers `merge`, `ready`, `approve`, `close`, `reopen`, `rerun`, `dispatch` and `rollout`.
  The tool has commands for `merge`, `ready` and `rerun` (`web/src/core/personacts/acts.ts:49`).
  `rollout` is no gap: it is the approval of a release already merged on GitHub (D3).
- Rows whose only command is `api`: `unintended` (U2); the call has the same route and none of the client's checks, names or paging.
- `api` with `POST`, `PUT` or `DELETE`: the agent builds the body itself, while the web client builds and checks it.

## Unintended restrictions

- U1, `agent-parity.md:823` and `:827`: the agent of a support person is refused the support area and its tasks, which the person has.
  ADR-096 section 6 leaves the question open, so no decision names an exception; the default of E-49 is equality.
  Repair: admit the agent under the same roster check, attribute it to the person with the agent named, add commands and set both rows to `done`.
- U2, `agent-parity.md:1264`, `:1508`, `:1512`, `:1520`, `:1524`, `:1528`, `:1582`: the only command is the raw signed call.
  11-agent-access.md section 8.4 and lines 7 and 8 of the matrix demand an own command for every action.
  Repair: one read command per row and a checked command for saving the pull overview; the test refuses a `done` row that names only `api`.
- U3, `agent-parity.md:1276`: approving, closing, reopening and starting a workflow as the person have no command.
  Repair: commands with `--own-account` that call `personacts.give` with that act; the confirmation they share opens with D10 (group C).
- U4, `agent-parity.md:574`: the row says that the tool has no action, while `deploy pending` lists the open requests.
  No command of the tool reads the hub's list `GET /v1/orgs/{org}/deploy-attention`.
  Repair: `deploy pending` also reads that list and names a request it shows alone; the row becomes `done`.
- U5, `agent-parity.md:1232`: the row waits for a package, while `status --overview`, `status --attention` and `status --steps` exist.
  The rows `attention-view`, `home-overview` and `open-steps` name them already.
  Repair: compare them with the view of ADR-076 and set the row to `done` with these commands.
- U6, `agent-parity.md:1576`: the row denies that the tool writes a new to-do and names `api` calls.
  Repair: name `todo list|add|done|drop|reopen|pull` (`todos.py:287`) and remove the sentence.
- U7, `revoke.py:65`, `:73`, `:141`: `agents revoke` does not say which organizations it could not read or leaves to another client.
  Repair: name each organization with its refusal in `left`, and give a next step to another client of the user.
- U8, `errors.py:306`: after a lost claim the text sends the person to the settings to disconnect the agent.
  Repair: name `agents revoke --id <agent_id>` by another agent of the account first, as the row `next:claim_lost` does.
- U9, `relay.py:77`, `:90`, `:114`: the hosted orchestrator is refused `recovery new`, `vnc`, `--vnc`, `--click` and `--from-kas`.
  ADR-1750 section 4 lists them as open gaps.
  Repair: remove the five entries from `relay.SESSION_REFUSED` and `relay.LOCAL_OPTIONS` together with the opened step.
  These are D17 (group A) for `recovery new`, and D13, D12 and D11 (group D) for the screen, the click and the mail provider's login.
- U10, the section [Refusals reported as success](#refusals-reported-as-success): a refused part leaves the answer at `ok: true`.
  Repair: one shared helper puts each refused part into a list `refused` with its step, the hub's code, the reason and the next step.
  The answer is `ok: false` with a non-zero exit code when the requested act itself did not happen.
  A read of an outcome, such as `merge show`, stays `ok: true`, since the read succeeded.
  The lines without any trace come first; `worklogs.py:217` also names the log that is stored.

## Steps kept for the person today

Each entry names today's block, the decision behind it with what it protects, and what the tool does once the step is open.
"Web client" names the requests of the person's action for comparison.
"Outside" says whether a third party or hardware outside the platform demands the person, and then the closest possible way.
Where the web client sends a passkey assertion, the agent's signed request with its own key takes that place.
A passkey is never copied and a gesture never imitated; the audit names the agent beside its person.

### Group A: agents, sign-in and keys

- D4, the step confirmation (`hub.py:251`, row 602).
  Blocks: the steps of `agents.scope.ORCHESTRATOR_EXCEPTIONS` wait up to 300 seconds for the person's single-use confirmation.
  Decision: ADR-1750 gap G1, 11-agent-access.md section 6; it protects the account's keys, agents and vault approvals from a taken-over agent.
  Opened: each command sends its request once and the hub carries it out on the agent's signature, without `403 confirmation_required`.
  Opened: `confirmations confirm --id` sends `POST /v1/me/step-confirmations/{id}/confirm` for a step another agent of the person left open.
  Web client: the same route with `{assertion}` of a passkey.
  Outside: no.
- D6, `session-orchestrator`, `hosted-orchestrator-start` and the pairing commands in the hosted orchestrator's session.
  Blocks: no agent makes a session a main orchestrator or starts the hosted one.
  Decision: ADR-082 section 6.4, ADR-320 section 2, ADR-763; it protects the handover of full rights.
  Opened: a command such as `orchestrator start [--session]` checks the device's signature and sends the two requests of the web client.
  Web client: `POST /v1/sessions/{session}/orchestrator` with `{}`, then `POST /v1/agent-pairings/{id}/orchestrator-handover` with `{ct, sig}`.
  For the hosted orchestrator it first looks for the task or creates it in the private organization.
  The handover is signed with the user's identity, so for an agent with its own identity the hub and the guest accept that agent's signature.
  Outside: no.
- D8, a further agent of an account with a passkey (`pair`, `agents confirm`, `recover`).
  Blocks: only the person approves it, on the approval page; the tool answers `not_own_account`.
  Decision: ADR-056 section 4a, ADR-082, KONZEPT E-49; it protects the account from agents its person never saw.
  Opened: `agents confirm --link --code` works on every account; it already reads the pairing and sends `POST /v1/me/agents`.
  The approving agent's signature takes the place of the user's identity, and `pair` names this command beside the page.
  Web client: `POST /v1/me/agents` with the certificate, the sealed keys and the wraps of the credential key.
  `recover` on an account with a passkey sends `POST /v1/recovery/begin` and `finish` as the web client does, with an agent's key as the new sign-in.
  Outside: no; the first agent of an account has no other agent that could approve it, so there the person gives the full access itself.
- D14, `org catch-up --trust`.
  Blocks: the first trust in an organization needs the exact name the person confirmed.
  Decision: ADR-082 section 9.1; it protects the user's keys from an organization a hub invented.
  Opened: the agent reads the waiting organizations and trusts one by its ID; the answer names the checked name and founder.
  Web client: the same `trust` entry through `POST /v1/orgs/{org}/log`, after a click of the person.
  Outside: no.
- D16, `passkey add` (`security.py:234`).
  Blocks: the command only opens the settings page; both routes are entries of `agents.scope.EXCEPTIONS`.
  Decision: 11-agent-access.md section 6; it protects the account from a lasting further sign-in.
  Opened: the closest equivalent is a further sign-in of the agent's own, which is a further agent (D8).
  For a passkey the command sends `POST /v1/passkeys/register/begin` with the agent's signature and hands the ceremony to an authenticator at its computer.
  Then it sends `POST /v1/passkeys/register/finish` and answers the stored passkey instead of `opened`.
  Web client: `register/begin` with `{add: true, assertion}`, the browser's ceremony, then `register/finish`.
  Outside: yes, hardware; the key of a passkey is made in an authenticator, and a person's device asks for their gesture.
- D17, `recovery new` (`security.py:240`).
  Blocks: an agent with its own identity gets the settings page and `opened`; the hosted orchestrator is refused (`relay.py:77`).
  Decision: ADR-082, ADR-1528 section 3; the code seals the user's private identity key, which such an agent does not hold.
  Opened: `recovery new` sends `PUT /v1/me/bundles/recovery` with `{bundle_ct, new_recovery_id}`, as it does today for an agent that holds the identity.
  An agent with its own identity seals its own identity into a recovery slot of its own, or gets the user's identity wrapped to its key.
  Web client: `POST /v1/me/recovery/begin`, a passkey assertion, then the same `PUT` with `{bundle_ct, new_recovery_id, assertion}`.
  Outside: no; the assertion is the platform's own demand.

### Group B: production release and deploy approval

- D2, `release-keys-add` and the routes that register or delete an approval passkey.
  Blocks: an agent registers no key that approves releases or deploys.
  Decision: ADR-849 section 5, ADR-1821 section 2, ADR-1528 section 3; it protects the meaning of an approval as a gesture of a person.
  Opened: `release keys add` registers the agent's own signing key as an approval key and answers its allowed-signers line.
  `release keys remove --id` sends `DELETE /v1/me/approval-passkeys/{id}`.
  Web client: `POST /v1/me/approval-passkeys/register/begin` with `{assertion}`, then `finish` with `{ceremony_id, credential}`.
  The route takes only a WebAuthn credential, so the hub needs a second form for an agent's key.
  Outside: no hardware for an agent's key; the target counts a key only after an operator added its line there by hand, as for a person's key.
- D3, `release-approve`, `release-canary` and `deploy.py:1012`.
  Blocks: an agent approves no release, no `rollout` and creates no canary task.
  Decision: ADR-849 section 5, ADR-1821, ADR-1528 section 3, `agents.scope.EXCEPTIONS`; it protects production from a release no person looked at.
  Opened: `release approve` checks the request like the page, signs its text with the agent's approval key and sends the three requests of the web client.
  Web client: `POST /v1/deploy-targets/{id}/signatures` with the sealed signature.
  Then `POST /v1/workgroups/{wg}/release-approvals` with the target, the text, the key and the signature.
  That body also carries the sealed GitHub approval or the person's own act.
  Then `POST /v1/tasks` with `release_request` for the canary task.
  Outside: no; hub and target device check signatures against listed keys and have to accept the agent's kind of key.
- D7, `release-reviews`.
  Blocks: no agent starts the release review or the security review of a release.
  Decision: pull-request-records.md, "How a release is recorded"; it protects the review from being ordered by the author of the release.
  Opened: `release review start` reads `GET /v1/orgs/{org}/release-reviews` and sends `POST /v1/tasks` with `release_review` as answered there.
  Web client: the same two requests.
  Outside: no; a session without full access stays refused.
- D9, `deploy sign` (`deploy.py:1117`).
  Blocks: the confirmation is read from a terminal only (`no_terminal`), so a session or a script never signs.
  Decision: ADR-849 sections 1 and 6; it protects production from an unattended signature.
  Opened: an option naming the exact request, such as `--confirm <request_id>`, replaces the typed `yes`; all checks before and after signing stay.
  The command then sends `POST /v1/deploy-targets/{id}/signatures` as today, and the hub takes it without a step confirmation (D4).
  Web client: the same request, with a passkey's signature in the sealed entry.
  Outside: no; `ssh-keygen` signs without a person, unless the key has a passphrase or lies on a hardware key that asks for a touch.
  The closest way is then a listed key of the agent's own.

### Group C: acts on GitHub with the person's own account

- D10, the person's own acts on GitHub (`personacts.py`).
  Blocks: the act needs the person's passkey for exactly this act; a base for releases in a repository the hub does not keep is refused.
  Decision: ADR-3726, ADR-3819, `agents.scope.ORCHESTRATOR_EXCEPTIONS`; it protects the person's name on GitHub.
  Opened: `pr merge|ready --own-account` and `workflow-run rerun --own-account` send the act once with a request the agent signs itself.
  The same holds for the acts without a command (U3), and `release_base` (`personacts.py:76`) falls away.
  Web client: `POST /v1/orgs/{org}/person-acts` with the act, `passed_over`, `account_id` and `request`.
  Its `request` is the sealed device request `github.person_act`, signed in the browser; the tool sends `request: null` and waits.
  The hub and the executing device therefore accept the signature of an agent with full access.
  Outside: no; GitHub takes the stored token of the connected account and asks for no gesture.

### Group D: screens, bridges, secrets and the remaining `n/a` rows

- D1, `vault-reveal`.
  Blocks: the tool never prints a plain value of a vault item.
  Decision: ADR-101 decision 5; it protects the secret from the model, its provider and the transcripts.
  Opened: `vault reveal --id --field` reads the item, opens it locally and gives one field, by default into a file of mode 0600.
  An option prints it; the answer then lists the field in `secret_fields`, as `recovery new` does.
  Web client: it reads the item, opens it in the browser and shows one field of an item of the own personal collection; it sends nothing further.
  Outside: no.
- D5, `session-terminal`.
  Blocks: the matrix row offers no terminal action.
  Decision: KONZEPT E-46; it protects the content of a terminal, which nothing records.
  Opened: the row names the group `window`, which exists: through `terminal.py` it sends the device request `terminal.attach`.
  It then opens `/v1/sessions/{session}/terminal/{request}`; a form without a local terminal is missing, which sends lines and returns the text.
  Web client: it sends no request for a terminal and only shows `terminal.attach` requests of the tool.
  Outside: no.
- D11, the login at the mail provider (`account.py:71`, `relay.py:95`, `--from-kas`).
  Blocks: an agent with its own identity neither reveals it nor replaces mailbox passwords with it; a session never gets it.
  Decision: ADR-418 as amended on 2026-12-23, ADR-1528 section 3; it protects every mailbox, through which logins are recovered.
  Opened: `user_identity_only`, the entries of `relay.py` and the hub's `human_only` on these routes fall away for full access.
  `credentials reveal-kas` sends `POST /v1/orgs/{org}/kas/reveal` with `{record_id, version}`; the other commands use `PUT`, `DELETE` and `POST …/kas/move`.
  Web client: the same four requests; the record opens locally with the organization's credential key.
  Outside: no; the provider takes login and password from a program.
- D12, `subscriptions check --click`.
  Blocks: an agent with its own identity is refused (`human_only`), and the device ignores its click.
  Decision: KONZEPT E-39, ADR-100 section 4; it protects the provider accounts from a suspension for automated answers.
  Opened: the platform refuses nothing; the command sends the same follow-up of the login request with the click, and the device accepts the agent's signature.
  Web client: the same click in the login request, or the screen (D13).
  Outside: yes; the provider's check exists to tell a person from a program, so the platform gives an agent no answer to it.
  The closest ways are `subscriptions check --relay`, `subscriptions login --automatic`, an existing login or an API key.
- D13, the pass to a screen (`vnc`, `--vnc`, `POST /v1/vnc/{request}/passes`).
  Blocks: an agent gets no pass, and a session cannot run `vnc`.
  Decision: ADR-106 sections 3a and 3b; each pass is bound to the person's click.
  Opened: `vnc` sends the device request `vnc.open` and then `POST /v1/vnc/{request}/passes`, so it can hand over the same link as the button.
  In a session it answers link and password for the person's computer, or serves the screen to the agent as pictures and clicks.
  Web client: `vnc.open`, then the pass, then the link `dfx-agent://screen`.
  The local tool already reaches the same screen with its own request and `/v1/vnc/{request}`.
  Outside: no.
- D15, `host …` in a session.
  Blocks: only the tool on the person's own computer switches or confirms its bridge (`personal_agent_only`).
  Decision: ADR-904 section 4; it protects the person's computer from a remote session.
  Opened: from a session too, `host on|off` sends `PUT /v1/me/host` and `host release` sends `PUT /v1/workgroups/{wg}/host`, each with `{enabled}`.
  `host confirm|allow|revoke` reach the bridge on that computer as a signed message of the agent.
  Web client: no action of its own for these commands was found, so the comparison is the tool on the person's computer.
  Outside: no; the bridge must run on that computer, and dialogs of its operating system still ask whoever sits there.
- D18, sign-in at a model provider (`creds.py:630`, `:678`, `:817`, `subscriptions.py:1557`, `src/agent_cli`).
  Blocks: the command opens the provider's page and waits for the code.
  Decision: KONZEPT E-39, ADR-100 section 4; it protects the provider accounts.
  Opened: the command answers address and code as fields, so the agent can finish the page in the platform browser with a login released to it.
  Web client: the same login request to a device, whose page the person opens.
  Outside: yes, where the provider asks for a person or a second factor.
  The closest ways are an existing login of the computer, an API key, or `subscriptions login --id --automatic`.
- D19, GitHub's device page (`devicereq.py:733`, `github connect`).
  Blocks: the command opens the page and waits until the code is entered.
  Decision: none names the agent; the entries are of the kind `outside`.
  Opened: as D18, with address and code as fields; the device request `github.connect` stays the same.
  Web client: the same device request `github.connect`.
  Outside: yes; GitHub asks the signed-in owner of the account.
  The closest ways are `github connect --from-gh` and `github connect --token`.
- D20, Telegram (`telegram link`, `vault telegram`).
  Blocks: the link waits for a message from the person's Telegram account; `vault telegram` reads the sign-in code from the terminal.
  Decision: none names the agent for the link; `relay.py:102` refuses `vault telegram` in a session.
  Opened: an agent that holds the released Telegram login sends the code of the link itself.
  `vault telegram` takes phone, code and password as staged input instead of a terminal.
  Web client: the same device request `telegram.link` for the link; it shows the code and waits for the outcome.
  Outside: yes; Telegram names only the account that sent the message and sends the sign-in code to that account.
  The closest way is a Telegram login stored once in the vault.
- D21, `mailbox signin` (`mailboxes.py:476`).
  Blocks: the command opens the mailbox provider's page and needs a listener on this computer (`relay.py:108`).
  Decision: ADR-1528 section 3 for sessions, since the guest has no browser of the person.
  Opened: the command answers the address and takes the returned address as input, then stores with `PUT /v1/mailboxes/{id}`.
  Web client: it has no such sign-in and only lists, releases and removes a mailbox made with this command.
  Outside: yes; the provider asks the owner of the mailbox to sign in and agree.
  The closest ways are an agent that drives the browser named by `AGENT_PLATFORM_BROWSER`, and `mailbox add` with a password.
