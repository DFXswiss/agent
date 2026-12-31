# Parity inventory: the agent tool and the parity matrix

This list covers the command line tool `src/agent_platform` with its guide, the local tool `src/agent_cli`, and [agent-parity.md](../agent-parity.md) with its two tests.
It judges each place against one rule: an agent with full access may do what its person may do with the same rights, and gets the same result.
Paths without a directory lie in `src/agent_platform/`; line numbers are those of commit `1d6cc9537c88efc8e22259d0ece5739630b45909`.

Verdicts, exactly one per place:

- `unintended`: a restriction or a wrong answer that no written decision names; the smallest correct repair stands with it.
- `deliberate exception`: a written decision names the case; the section [Deliberate exceptions](#deliberate-exceptions) gives the four facts.
- `impossible for a program`: the step exists only in a browser or on an authenticator; what the agent uses instead stands with it.
- `not full access`: the limit binds a session or a subagent without full access.
- `equal`: agent and person get the same result.

The numbers `U…` and `D…` refer to the entries of the last two sections.

## Matrix rows `n/a` and `pending`

Line numbers are those of `docs/platform/agent-parity.md`.

- `landing` (73): `impossible for a program`; a page for people without an account, the agent pairs with `pair` and reads `status`.
- `offers-read` (77): `equal`; the page's route takes no sign-in, so an agent reads the same figures from it.
- `login-unlock` (89): `impossible for a program`; there is no browser session to unlock, the agent's key signs every request.
- `sign-out` (97): `impossible for a program`; it ends a browser session, an agent ends its own access with `agents revoke`.
- `stay-signed-in` (101): `impossible for a program`; it renews a browser session, an agent's key needs no renewal.
- `push-subscribe` (125): `impossible for a program`; it needs a service worker and the browser's push service, the agent reads `notifications list`.
- `vault-reveal` (393): `deliberate exception` (D1).
- `release-keys-add` (526): `deliberate exception` (D2); the key is also made in an authenticator ceremony no program can run.
- `release-approve` (542): `deliberate exception` (D3).
- `release-canary` (546): `deliberate exception` (D3); the canary task follows the approval of the person who approved.
- `deploy-pending` (574): `unintended` (U4); the tool has the action, the row says it has none.
- `passkey-forget-browser` (578): `impossible for a program`; it deletes a key only a browser keeps.
- `step-confirmations-confirm` (602): `deliberate exception` (D4).
- `support-area` (823) and `support-read-write` (827): `unintended` (U1).
- `session-terminal` (998): `deliberate exception` (D5).
- `situation-view` (1232, the only `pending` row): `unintended` (U5).
- `session-orchestrator` (1244) and `hosted-orchestrator-start` (1268): `deliberate exception` (D6).
- `release-reviews` (1272): `deliberate exception` (D7).
- `error-pages` (1280): `equal`; every failure of the tool is one JSON object with its next step.
- `ui-health-report` (1284): `impossible for a program`; a browser measures its own main thread, nobody acts or reads.

### Rows `done` that open a browser or stop at the person

- `passkey-add` (514, `security.py:234`): `impossible for a program`; the command opens the settings page and answers `opened`.
  Creating a passkey is a ceremony of the person's authenticator (11-agent-access.md section 6); an account of an agent alone needs none.
- `recovery-new` (582, `security.py:240`): `impossible for a program` for an agent with its own identity.
  The code seals the user's private identity key, which such an agent does not hold (ADR-082); it gets the settings page and `opened`.
  An agent that holds the user's identity makes the code itself; starting it with an assertion is an entry of `agents.scope.EXCEPTIONS`.
- `connect-agent` (61) and `agents-pair` (590, `pairing.py:140`, `:580`, `:643`): `deliberate exception` (D8).
- `agents-confirm` (594, `alone.py:448`): `deliberate exception` (D8) on an account with a passkey, `equal` on an account without one.
- `agents-revoke` (610): `deliberate exception` (D4) where the hub asks for the confirmation, else `equal`; its answer has a gap (U7).
- `deploy-approve` (554, `deploy.py:1117`): `deliberate exception` (D9).
- `person-acts` (1276): `deliberate exception` (D10) for the confirmation, `unintended` (U3) for the acts without a command.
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
- Kind `built`, `deliberate exception`: `action:connect-agent` and `action:agents-pair` (D8), `next:confirmation_required` and `next:confirmation_declined` (D4).
- Kind `built`, `impossible for a program` on an account with a passkey: `action:recovery-new`, `action:passkey-add`.
- Kind `built`: `next:not_in_session` is `not full access` for a task's session; the hosted orchestrator's part is U9 and D11.
- Kind `person`: `next:not_own_account` (2628) is a `deliberate exception` (D8).
- Kind `outside`, `impossible for a program` at a model provider: `action:credential-claude-login`, `action:credential-claude-relay`, `next:setup_token_failed`, `next:login_code`.
  The agent uses the login the computer has, an API key, or `subscriptions login --id --automatic`.
- Kind `outside`, `equal`: `next:claude_login_missing`, `next:claude_login_expired`, `next:claude_missing`, `next:claude_expired`, `next:claude_unreadable`.
- Kind `outside`, `equal`: `next:openai_missing`, `next:openai_expired`, `next:openai_unreadable`.
  A person has the same steps at the provider, and the agent stores an existing login or key by command.
- Kind `outside`, `impossible for a program` at GitHub's device page: `action:task-waiting`, `action:github-connect`, `action:github-accounts`.
  The same holds for `next:waiting.CONNECT` and `next:github_login_missing`; the agent uses `github connect --from-gh` or `github connect --token`.
- Kind `outside`, `impossible for a program` at Telegram: `action:telegram-link`, `next:wait_needs_request`, `next:no_telegram_bot`.
  Telegram names only the account that sent the code; an account of an agent alone also lacks the hosted orchestrator (D6).
- Kind `outside`, `deliberate exception`: `next:human_only` (D12), `action:screen-take-over`, `next:screen_not_opened` and `next:vnc_target` (D13).
- Kind `outside`, `deliberate exception`: `next:owner_only` (D11), `next:deploy_refused` (D9), `action:person-acts` (D10).
- Kind `outside`, `equal`: `next:ci_start_action_off`; the hub has the start off for everybody.
- Kind `outside`, `equal`: `next:mac_unsupported`, `next:admin_cancelled`; the Mac and its administrator dialog ask everybody.
- Kind `outside`, `impossible for a program`: `next:state`; a mailbox provider's sign-in page, the agent uses `mailbox add` with a password.

### What the two tests leave open

- `tests/platform/test_agent_parity.py` accepts a row whose only command is `api <METHOD> <path>`, although the matrix rules that out (lines 7 and 8).
- It accepts any reason of 20 characters in parentheses for `n/a`, also one that names no decision.
- It checks that a command exists, not that its effect is that of the web client, and not that a refusal reaches the answer.
- `tests/platform/test_without_person.py` reads the fixed `next` texts and misses the texts in `personacts.py`, `prmerge.py`, `security.py` and `hub.py`.

## Commands that tell agent and person apart

- `account.py:71` `user_identity_only`: refuses an agent with its own identity (`owner_only`); `deliberate exception` (D11).
  Callers are `kas_mailbox.py:503` (`subscriptions mailbox --from-kas`) and `orgkas.py:490` (`credentials reveal-kas`).
- `alone.py:363` (`recover`), `alone.py:448` (`agents confirm`), `delegate.py:39`: refused as `not_own_account`; `deliberate exception` (D8).
- `pairing.py:140`, `:580`, `:643`: `pair` and the pairing of a registration open the approval page; `deliberate exception` (D8).
- `selfadd.py:81`, `convert.py:84`: an agent with its own identity adds itself to an organization, one without converts first; `equal` in effect.
- `trust.py:109` `org catch-up --trust`: takes the exact name only the person confirms; `deliberate exception` (D14).
- `hub.py:251` step confirmation: tells the agent to ask its person, waits up to 300 seconds and repeats the request; `deliberate exception` (D4).
- `security.py:549` `confirmations list|decline`: `equal`; confirming is D4.
- `security.py:234`, `security.py:240`: open the settings page and answer `opened`; `impossible for a program`.
- `revoke.py:137`: revoking itself after a confirmation leaves the clean-up of the logs to other clients; `unintended` (U7).
- `deploy.py:1117` `deploy sign`: reads the confirmation from a terminal only (`no_terminal`); `deliberate exception` (D9).
- `deploy.py:1012`: a release request is refused and sent to the page of the pull request; `deliberate exception` (D3).
- `personacts.py:192`, `:356`, `:436`: every act of the person on GitHub waits for their passkey; `deliberate exception` (D10).
- `personacts.py:76` `release_base`: no act into `main`, `master` or `staging` of a repository the hub does not keep; `deliberate exception` (D10).
- `prmerge.py:592` `pr ready`: hands the step to the session of the pull request's task and answers `handed`.
  The person's own Ready is `pr ready --own-account`, so the result is the same with that option: `equal`.
- `prmerge.py:475`: a blocker names the own-account way as its next step; `equal`.
- `subscriptions.py:1819` `subscriptions check --click`: refused for an agent with its own identity (`human_only`); `deliberate exception` (D12).
- `devicereq.py:733`, `creds.py:630`, `:678`, `:817`, `subscriptions.py:1557`: open a provider's sign-in page; `impossible for a program`.
  The agent uses an existing token, an API key or the automatic login.
- `mailboxes.py:476` `mailbox signin`: opens the provider's sign-in page; `impossible for a program`, the agent uses `mailbox add`.
- `vnc.py` and the option `--vnc`: open the viewer on the person's computer; `deliberate exception` (D13).
- `telegrambot.py:416` `telegram connect --confirm-notice`: the agent passes the option after its person agreed; `equal`, the web client asks for the same agreement.
- `modelaccess.py:313` `task_owner_only`: `equal`; the hub refuses everybody but the owner of the task.
- `window.py:106`, `:191`, `:612`, `ptyrelay.py:93`: need a terminal and else open one or name the command; `equal`.
- `ownmac.py` administrator dialog: `equal`; macOS asks everybody.
- `relay.py:65` and `:114`: commands refused in a session (`not_in_session`); see the next list.
- `hub.py:161`, `hub.py:245`: no anonymous request and no WebSocket in a session; `not full access` for a task's session.
- `cistart.py`, `workflowruns.py:95`, `missionclaim.py:47`, `mergerequests.py` (`mode_needs_instruction`): `not full access`.
- `src/agent_cli/main.py:2149`, `src/agent_cli/account_login.py:310`, `:446`, `:608`, `:619`: open a sign-in page; `impossible for a program`.
- `src/agent_cli/coordinator_common.py:2025`: its workers get no GitHub access; `not full access`.

### Commands refused in the hosted orchestrator's session

The hosted orchestrator has full access, and ADR-1750 section 4 calls each remaining difference to a local agent a gap, not an exception.

- `pair`, `register`, `recover`: `deliberate exception` (D6); the guest pairs the session's agent, never its model.
- `passkey add`: `impossible for a program`, as for a local agent.
- `recovery new`, `vnc`, and the options `--vnc`, `--click`, `--from-kas`: `unintended` (U9), open as the rest of gap G1.
- `credentials show-kas|reveal-kas|move-kas|delete-kas`, `credentials set-kas`, `subscriptions org-rotate`: `deliberate exception` (D11).
- `host on|off|release|confirm|allow|revoke`: `deliberate exception` (D15).
- `window`, `mcp`, `install-connector`, `community serve`, `rules sync`, `mailbox signin`, `device add|remove|profile`: `impossible for a program` there.
  They act on the computer the tool runs on, which in a session is the guest; the same holds for the login commands of a program and `vault telegram`.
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
  Repair: commands with `--own-account` that call `personacts.give` with that act; the person's confirmation stays as it is.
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
  ADR-1750 section 4 lists them as open gaps; each protects a step of the person, so a gap closes only together with a person's part in it.
  Repair: for `recovery new` a code that reaches only the person; for `--vnc` a request the person's own computer opens.
  `--click` and `--from-kas` are also refused to a local agent with its own identity (D11, D12), so nothing changes for them.
- U10, the section [Refusals reported as success](#refusals-reported-as-success): a refused part leaves the answer at `ok: true`.
  Repair: one shared helper puts each refused part into a list `refused` with its step, the hub's code, the reason and the next step.
  The answer is `ok: false` with a non-zero exit code when the requested act itself did not happen.
  A read of an outcome, such as `merge show`, stays `ok: true`, since the read succeeded.
  The lines without any trace come first; `worklogs.py:217` also names the log that is stored.

## Deliberate exceptions

- D1, `vault-reveal`.
  Blocks: the tool never prints a plain value of a vault item.
  Decision: ADR-101 decision 5.
  Protects: the secret from the model, its provider and the transcripts; the agent uses an item through the platform's tools.
  Without it: every value the agent opens lies in a conversation.
- D2, `release-keys-add` and the routes that register or delete an approval passkey.
  Blocks: an agent registers no key that approves releases or deploys.
  Decision: ADR-849 section 5, ADR-1821 section 2, ADR-1528 section 3.
  Protects: the meaning of an approval as a gesture of a person.
  Without it: an agent makes its own approval key and approves its own release.
- D3, `release-approve`, `release-canary` and `deploy.py:1012`.
  Blocks: an agent approves no release and creates no canary task of one.
  Decision: ADR-849 section 5, ADR-1821 (the act `rollout` and sections 4, 7 and 13), ADR-1528 section 3; `agents.scope.EXCEPTIONS`.
  Protects: production from a release no person looked at.
  Without it: the writer of a change also releases it.
- D4, the step confirmation (`hub.py:251`, row 602).
  Blocks: the steps of `agents.scope.ORCHESTRATOR_EXCEPTIONS` wait for the person's single-use confirmation, and no agent gives it.
  Decision: ADR-1750 gap G1, 11-agent-access.md section 6.
  Protects: the account's keys, passkeys, agents and vault approvals against a taken-over agent.
  Without it: one agent key is enough to take over the account.
- D5, `session-terminal`.
  Blocks: the matrix offers no terminal action to an agent; it reads a session as text with `task follow`.
  Decision: KONZEPT E-46.
  Protects: the content of a terminal, which nothing records.
  Without it: terminal content reaches transcripts and logs.
- D6, `session-orchestrator`, `hosted-orchestrator-start` and the pairing commands in the hosted orchestrator's session.
  Blocks: no agent makes a session a main orchestrator or approves its own successor.
  Decision: ADR-082 section 6.4, ADR-320 section 2, ADR-763.
  Protects: the handover of full rights, which the user's identity signs.
  Without it: an agent multiplies its own full access without its person.
- D7, `release-reviews`.
  Blocks: no agent starts the release review or the security review of a release.
  Decision: pull-request-records.md, "How a release is recorded"; no ADR and no entry of the KONZEPT names it.
  Protects: the review from being ordered by the session whose release it judges.
  Without it: an author orders the review of the own release.
- D8, a further agent of an account with a passkey (`pair`, `agents confirm`, `recover`).
  Blocks: only the person approves it, on the approval page.
  Decision: ADR-056 section 4a, ADR-082, KONZEPT E-49, 11-agent-access.md section 6.
  Protects: the account from agents its person never saw.
  Without it: a taken-over agent adds lasting further ones.
- D9, `deploy sign`.
  Blocks: the confirmation is typed at a terminal, so a session or a script never signs a deploy request.
  Decision: ADR-849 sections 1 and 6.
  Protects: production from an unattended signature.
  Without it: any process with the signing key deploys.
- D10, the person's own acts on GitHub.
  Blocks: the act needs the person's passkey for exactly this act; a base for releases in a repository the hub does not keep is refused.
  Decision: ADR-3726, ADR-3819; `agents.scope.ORCHESTRATOR_EXCEPTIONS`.
  Protects: the person's name on GitHub, since such an act passes over open conditions.
  Without it: an agent passes over a failed check in the person's name.
- D11, the login at the mail provider (`account.py:71`, `relay.py:95`).
  Blocks: an agent with its own identity neither reveals it nor replaces mailbox passwords with it; a session never gets it.
  Decision: ADR-418 as amended on 2026-12-23, ADR-1528 section 3.
  Protects: every mailbox of the provider's account, through which logins are recovered.
  Without it: one agent resets every mailbox and through them other accounts.
- D12, `subscriptions check --click`.
  Blocks: a check for humans on a provider's page is answered by the person alone.
  Decision: KONZEPT E-39, ADR-100 section 4; the agent's way is `subscriptions check --relay`.
  Protects: the provider accounts from a suspension for automated answers.
  Without it: a program answers a check made to keep programs out.
- D13, the pass to a screen (`POST /v1/vnc/{request}/passes`, `vnc`).
  Blocks: an agent gets no pass for the page's button; it opens a screen with its own request.
  Decision: ADR-106 sections 3a and 3b.
  Protects: each screen pass, which is bound to the person's click.
  Without it: an agent opens a screen in the person's name.
- D14, `org catch-up --trust`.
  Blocks: the first trust in an organization needs the exact name the person confirmed.
  Decision: ADR-082 section 9.1.
  Protects: the user's keys from an organization a hub invented.
  Without it: a forged organization receives keys and content.
- D15, `host …` in a session.
  Blocks: only the tool on the person's own computer switches or confirms its bridge.
  Decision: ADR-904 section 4.
  Protects: the person's computer from a remote session.
  Without it: a session opens that computer to itself.
