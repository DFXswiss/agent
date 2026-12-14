# Parity matrix: web client ↔ agent tool (KOR-24, KOR-42, ADR-056 §4, `11-agent-access.md` §8.4)

Decision of the owner (2026-11-23): an AI agent may do everything a person with a passkey may do. Every user action
and every view of the web client (`web/src/ui/`) has its own command of `agent-platform` that has the same effect and
runs the same client-side checks, including the client's crypto. `agent-platform api <METHOD> <path>` (the generic
signed call) stays as a fallback, but it is the only way for no action.

Rule [E-49](KONZEPT.md#e-49) (2026-12-01) widens this from functions to standing: an agent acting for a user has the
same rights, checks and attribution (audit, consumption, GitHub) as that user, also under an own identity of the agent
(ADR-082). A difference is allowed only where a written exception names the case and the reason – the `n/a` rows
below and the `person` row of [Without a person](#without-a-person) are such exceptions; any other difference is a
defect. The known open ones are listed in [KONZEPT part D](KONZEPT.md#d-offen).

The two tables are data for one test, `tests/platform/test_agent_parity.py`, which reads the three sources of this
checkout: the web client (`web/src`), the hub's registered routes (`agent_hub`, with their authentication class) and
the argparse tree of the tool. It requires: every directory under `web/src/ui/screens/` is named as
`screens/<directory>` and every directory under `web/src/ui/settings/sections/` as `settings/<directory>` in the
Screen column (the screen `settings` only hosts the sections); the Routes table lists every hub route the web client
calls – every route of a `request(METHOD, path)` or `anon(METHOD, path)` call and every `/v1/` path the client builds
(also the stream and the paths built by helpers), with `{param}` for template parts and without query strings – each
with the action rows that cover it; every route the client calls is registered at the hub; the table names no route
that neither the client nor the hub has; every route of the table that a person's browser calls at the hub has a
`done` row (its own command) or only `n/a`/`pending` rows with their reason; every command of a `done` row exists in
the tool with the options it names; and the agent guide (`src/agent_platform/guide.md`, served as `/agents.md`) has an example of every command of the tool. A
new screen, section or route of the web client therefore fails the test until it has a row and a command; a new
button inside an existing screen that calls no new route needs a new row by review.

States: `done` – the command exists, does what the web client does, and is tested; `pending` – another package
delivers the action in the web client and the tool (the row names it: "package KOR-xx delivers"); `n/a` – no action
for an agent (the row gives the reason, for example a passkey ceremony or the sign-out of a browser session).
Alternatives in a command are written `a\|b` (an escaped bar, as a table cell needs).

**One account model ([E-55](KONZEPT.md#e-55), [ADR-563](adr/563-one-account-model.md); built by AUTH-04 … AUTH-08).**
The rows below describe the built state. ADR-563 supersedes every row that tells an account of an agent alone from an
account of a person (the rows register-own, recover, agents-confirm, login-unlock and the rows of
[Without a person](#without-a-person) that name an account without a passkey or the person's passkey approval): every
sign-in method – passkey, email and password, access key – gets its rows for registration, sign-in, method management
and recovery in the web client and in the tool, a passkey ceremony stays `n/a` for the tool with its reason, and a new
main orchestrator needs the fresh proof of a sign-in method of the account for every account alike (ADR-563 §10, §14).

## Actions

| Action | Screen | Command | State |
|---|---|---|---|
| connect-agent | screens/connect | `pair` | done |
| request-message-agent | screens/connect, screens/invite (the agent's personal message on the page of the approval, rule E-28) | `pair --message`, `register --message` (an agent never approves a pairing, 11-agent-access.md §6) | done |
| landing | screens/landing (the public page at `/` before sign-in, 06-web.md §2.4a: it presents the platform and reads nothing of a user) | (a page for people who have not signed in yet; an agent is paired with `pair` and reads its own state with `status`) | n/a |
| register | screens/invite | `register` | done |
| register-own | screens/invite (an account of an agent alone, no passkey, rule E-27, KOR-62) | `register --own-account --display-name` | done |
| login-unlock | screens/login | (the agent's own key signs every request and its state holds the unlocked identity, also for an account of an agent alone: there is no sign-in step) | n/a |
| recover | screens/recover (an account without a passkey takes its account to this computer with the recovery code, KOR-62; a person's recovery registers a new passkey) | `recover --hub` | done |
| sign-out | shell | (ends a browser session; an agent is disconnected with `agents revoke`) | n/a |
| stay-signed-in | shell, screens/login, settings/passkeys (rule E-40: a browser that stays signed in renews its session by itself) | (renews a browser session; an agent's own key does not expire and needs no renewal) | n/a |
| me-view | shell | `status` | done |
| settings-language | settings/language | `settings set --locale` | done |
| settings-appearance | settings/appearance (WM-04, ADR-906 §10: the theme of the web client – like the device, light or dark –, only on a hub with work management switched on) | `settings set --theme` | done |
| push-devices | settings/push (every push subscription of the account, stored on the hub: push service, since, last used; this browser's own row marked) | `notifications push-devices` | done |
| push-remove | settings/push (stop push notifications to one app or browser of the account, also another device's) | `notifications push-remove --id` | done |
| push-subscribe | settings/push, shell (switch push on for this browser: the browser's consent, its service worker, the hub's key and the subscription, renewed at every start of the app) | (a browser's own subscription: an agent has no service worker and no push service, it reads `notifications list`) | n/a |
| settings-model | settings/model (also the two fallback settings of ADR-081: own subscription used up → DFX access, default off; operator subscriptions used up → DFX access over OpenRouter, default on) | `settings set --model-access --model --fallback --fallback-platform` | done |
| settings-billing | settings/billing on the page screens/billing (`/o/:org/billing`, ADR-642: credit balance, prices, credit history, consumption per day and workgroup, KOR-31) | `billing --org` | done |
| task-charges | screens/task (tab "Costs": charges per session and the total, KOR-31) | `task charges --task` | done |
| task-consumption | screens/task (tab "Consumption": what the task consumed – the USD equivalent at market prices per resource and session, tokens per model, the comparison value (the charges are on the tab "Costs", ADR-642), runtime of sessions, work VMs and Macs, CPU and memory, the waiting and run time of test runs and work VM jobs with the reserved capacity – with the breakdown per session, work VM, test run and job, each session with the Claude subscriptions that served it (ADR-103 §5); the one-glance line of the tab "Details"; ADR-477) | `task usage --task` | done |
| task-order-consumption | screens/tasks (task overview and task list sorted by tokens, comparison value, CPU core time, memory peak, runtime or USD equivalent – `--order` `tokens`, `value`, `core_time`, `memory_peak`, `runtime` or `equivalent` – with the figures in each row; ADR-477 §4, §7) | `task overview --order`, `task list --order` | done |
| market-prices | settings/billing (the market prices of the USD equivalent with their sources, for admins; ADR-477 §7) | `market-prices --org` | done |
| costs-overview | screens/costs (cost monitoring `/o/:org/costs`, every person `/o/:org/costs/people`, every task `/o/:org/costs/tasks`, every model `/o/:org/costs/models`: real and computed costs by type, model and person, the course and the top tasks, each full list in the hub's order; ADR-1010) | `costs overview --org --period --from --to --bucket --tz --all-people --all-tasks --people-sort --tasks-sort --models-sort` | done |
| costs-person | screens/costs (one person's tasks `/o/:org/costs/people/:user` with their real and computed costs, 50 per page in the hub's order, every model of that person `/o/:org/costs/people/:user/models` in the hub's order; ADR-1010) | `costs person --org --user --period --from --to --bucket --tz --sort --models-sort --before` | done |
| credential-list | settings/credentials | `credentials list` | done |
| credential-claude-login | settings/credentials | `claude connect`, `claude setup-token` | done |
| credential-claude-relay | settings/credentials | `claude login --device --mode --request --code --wait` | done |
| credential-api-key | settings/credentials | `credentials set-api-key` | done |
| credential-mailbox | settings/credentials | `credentials set-mailbox --imap-host --imap-port --imap-user --email` | done |
| credential-check | settings/credentials | `credentials check --kind --device --request --wait` | done |
| credential-delete | settings/credentials | `credentials delete --kind` | done |
| credential-rotate | jobs (CK re-wrap) | `credentials rotate` | done |
| quotas | screens/subscriptions (the own subscription is a row of the overview with its windows on the third level; the section of its own is gone, ADR-642) | `quotas` | done |
| subscriptions-list | screens/subscriptions, the one place of the subscriptions (ADR-642: every own subscription with status - also `relogin` when the device could not renew it -, use, expiry, plan and the remaining quota per window, for the operator also the token-file subscriptions; apart, every subscription of another owner the user's sessions may use, grouped by the organization it is usable through and the pool last, one shared with an organization named by its owner's member name (ADR-754), its third level linking to "Who used how much" for the user's own use and tasks (rule E-61); the tool gives them with each one; ADR-091, ADR-092, ADR-703, rules E-30, E-31) | `subscriptions list` (its list "shared"; token files: `quotas --org`) | done |
| subscriptions-usage | screens/subscriptions, the page `/subscriptions/usage` "Who used how much" with its full list of the people `/subscriptions/usage/people`, the view per subscription `/subscriptions/usage/all` and the page of one subscription `/subscriptions/usage/:subscription` (calm pages, ADR-796; the owner's decision of 2026-12-11, ADR-103 §7: the landing page opens with the figures of the people and the ten people who consumed most, one row each, in percent of one subscription's quota, the subscriptions a person used on request; the page of a subscription lists its people – tokens, share of the tokens and the estimated share of the quota per person, the tokens by kind and the sessions with their task on request – for the 5-hour window, the week or a chosen span; the owner sees everybody, a member of a workspace everybody of the member's organizations on the workspace's subscriptions with the total (ADR-896, rule E-75), everybody else their own use; the link to the usage through DFX access per person on the page "Credit and usage", ADR-642; ADR-103) | `subscriptions usage --period --since --until --session --task` (every session per person; the people across subscriptions with their total and the unit; DFX access: `billing --org`) | done |
| subscriptions-summary | screens/subscriptions, the one place of the subscriptions (ADR-642): every figure of the page – per category and provider the number of subscriptions, "usable now: x of y", "net x% free", the next release, when free again and the subscriptions that do not recover without an action (`free_again`, `not_recovering`), per subscription its figure and windows, the control "Sort by" of the full list `/subscriptions/all` (alphabetical, least free, usable again; until ADR-796 "Sorted by") – computed by the hub (`GET /v1/me/subscriptions/summary`, SUB-SUMMARY, ADR-091 §3e) | `subscriptions summary --fable --sort` | done |
| subscriptions-history | screens/subscriptions, the chart at the top (the course of "net x% free" per category – "DFX Workspace", "View only" – and provider over 1, 5 or 24 hours, 7, 30 or 90 days, following the switch "Fable"; gaps where nothing was measured; the hub's course, SUB-HISTORY, ADR-091 §3c and §3e) | `subscriptions history --range --fable` | done |
| subscriptions-hours | screens/subscriptions, the bar chart "Token use per hour" below the chart "net free" (per hour of the range of that chart everybody's use of the subscriptions the page lists – every use of the own ones and of the workspace's by the sessions of the user's organizations –, one stacked part per line of the course – \"DFX Workspace\", \"View only\" – and provider and the user's own use of other subscriptions as a last part, the hub's `lines`; hours of the viewer's clock, also an hour without use; summed by the hub; SUB-HOURS, ADR-896; while the feature `workspace_usage` is on and an organization is active the page draws the whole workspace instead, the next row, ADR-896 §8) | `subscriptions hours --range --minute` | done |
| subscriptions-workspace-hours | screens/subscriptions, the bar chart "Token use per hour" of the whole active workspace (feature `workspace_usage`; per hour the tokens of every session of the organization on any access – pool, a member's shared or own subscription, a member's API key, the DFX model access –, split per person or per access kind, at most four parts a bar with the hub's sum of the further lines, the total of the range and the first people above the bars; every member reads it; summed by the hub; WS-HOURS, ADR-896 §8) | `subscriptions workspace-hours --org --range --minute` | done |
| subscriptions-preview | screens/subscriptions, the switch "Preview" of the chart at the top (on by default: how each line recovers over the next R of the chosen range R if nothing more is used, the axis `[now − R, now + R]` with "now" in the middle – steps at the resets and releases, the line "now" – and below the chart when each line reaches 50, 75 and 100 % free within 7 days and which subscriptions do not recover without an action - the tool's `held` per line; written exception: the agent tool gives the same rule over those 7 days, whatever the range, and not the chart's preview of the range – reason: it answers with data, has no time axis whose middle "now" would be, and its points and milestones are the 7 days of the milestones the page shows; the hub's `preview` and `ahead` of `GET /v1/me/subscriptions/summary`; ADR-091 §3d and §3e) | `subscriptions history --preview --fable` | done |
| subscriptions-add | settings/subscription-logins on the page "Manage subscriptions" (`/subscriptions/manage`; "Add subscription" of screens/subscriptions leads there, ADR-642) (a new subscription logged in on a platform device, ADR-090; with its own mailbox, use and registration, ADR-100) | `subscriptions add --name --note --automatic --email --mailbox-host --mailbox-user --mailbox-email --mailbox-password-stdin --org --register-name --birth-date --consent` | done |
| subscriptions-add-many | settings/subscription-logins on the page "Manage subscriptions" ("Mehrere Abos hinzufügen": several subscriptions at once, each with its own mailbox, use and registration, progress per subscription; ADR-100, rule E-33) | `subscriptions add-many --file --wait` | done |
| subscriptions-mailbox | settings/subscription-logins on the page "Manage subscriptions" (the own mailbox of a subscription: set, remove, check; ADR-100 §1) | `subscriptions mailbox --id --mailbox-host --mailbox-user --mailbox-email --mailbox-password-stdin --clear --check` | done |
| subscriptions-check | screens/subscriptions (the check for humans of a running login: the live picture, a person's click, "sign in in my own browser"; ADR-100 §4) | `subscriptions check --request --out --click --relay` | done |
| subscriptions-login | screens/subscriptions ("Log in now") and settings/subscription-logins (log a subscription in again) | `subscriptions login --id` | done |
| subscriptions-edit | settings/subscription-logins (label and note) | `subscriptions rename --id --name`, `subscriptions note --id --note\|--clear` | done |
| subscriptions-logout | settings/subscription-logins (drop the access and refresh token, keep name, note and use) | `subscriptions logout --id` | done |
| subscriptions-use | settings/subscription-logins (use per subscription: only measured, organizations, the operator's pool; ADR-090 §3) | `subscriptions use --id --measure --pool --org` | done |
| subscriptions-remove | settings/subscription-logins (remove a subscription and its readings) | `subscriptions remove --id` | done |
| mailboxes-list | settings/mailboxes (every own mailbox: name, address, purpose, released workgroups, "login" for the primary one; ADR-099) | `mailbox list` | done |
| mailboxes-add | settings/mailboxes (add a mailbox; the password is write-only) | `mailbox add --name --email --imap-host --imap-port --imap-user --purpose --wg` | done |
| mailboxes-edit | settings/mailboxes (change a mailbox; what is not given stays, the password is write-only) | `mailbox change --id --name --email --imap-host --imap-port --imap-user --purpose --password-stdin` | done |
| mailboxes-release | settings/mailboxes (release a mailbox to workgroups whose sessions read it with `mail.find`, ADR-099 §3) | `mailbox release --id --wg --none` | done |
| mailboxes-check | settings/mailboxes (check a mailbox on a device, `mailbox.check` with the mailbox) | `mailbox check --id --device --wait` | done |
| mailboxes-delete | settings/mailboxes (delete a mailbox) | `mailbox delete --id` | done |
| vault-list | settings/vault (the agent vault, ADR-101 decision 5, ADR-904 S1e: the collections the user reads - personal, the workgroups', the organizations' - and per item name, kind, purpose, tags, version, expiry, revocation, policy and VM release, never a value; an item that does not open with its code) | `vault list --wg\|--org` | done |
| vault-add | settings/vault (add an item to a collection the user writes: kind, name, purpose, tags, expiry and the kind's fields, sealed in the browser) | `vault add --kind --name --purpose --tag --wg\|--org --expires` | done |
| vault-edit | settings/vault ("Change": new values of an item's fields - a field left empty keeps its stored value - and its expiry, sealed again as a new version; name, purpose and tags stay as written) | `vault rotate --id --merge --expires` | done |
| vault-reveal | settings/vault ("Show a value": one value of an item of the own personal collection, on request, until hidden, never stored) | (ADR-101 decision 5: the tool's output never holds a plain value of an item; an agent uses an item through the platform tools without seeing it) | n/a |
| vault-revoke | settings/vault (revoke an item, apart and asked once: no session or device uses it again) | `vault revoke --id` | done |
| vault-policy | settings/vault (the workgroups, tasks and tools that may use an item; a personal item only in the user's private organization where only the user writes, ADR-904 decision 13, checked by the hub) | `vault policy --id --wg --no-wg --task --any-task --tool --any-tool` | done |
| vault-vm | settings/vault (release an item into the work and test VMs of one task for at most 8 hours, optionally with the confirmation per session of SSH forwarding, or end the release; ADR-904 decisions 3 and 9) | `vault vm --id --task --minutes --confirm --off` | done |
| vault-confirm | settings/vault (confirm one session of the released task for SSH forwarding; ADR-904 decision 9) | `vault confirm --id --session` | done |
| vault-reseal | jobs (vault re-seal: the personal items sealed again under the newest CK after a rotation, ADR-904 S1e) | `credentials rotate` | done |
| rules-show | settings/personal-rules (the personal rules every new session reads; ADR-344) | `rules show` | done |
| rules-save | settings/personal-rules (save the rules: a new version of the record `personal_rules`) | `rules set` | done |
| rules-remove | settings/personal-rules (remove the rules) | `rules clear` | done |
| telegram-status | settings/telegram (the own Telegram bot of the hosted orchestrator, ADR-706: bot ID, username, the linked accounts with their link time, the time the notice on end-to-end encryption was confirmed, never the token; the state the platform reports, `GET /v1/me/telegram`) | `telegram status` | done |
| telegram-connect | settings/telegram (confirm the notice that bot chats are not end-to-end encrypted, then connect a bot with its token and username: the record `telegram_bot` sealed under the user's `CK` with the plaintext `bot_id`; a bot of another account is refused, `bot_in_use`; the user or the user's own agent, on a command line or through the connector's `run`, the token on stdin however the user gave it, `--confirm-notice` once the user agreed, owner rule of 2026-12-10) | `telegram connect --username --confirm-notice` | done |
| telegram-link | settings/telegram (link a Telegram account: a one-time code, the device request `telegram.link` with its hash to the device of the hosted orchestrator's main session, the link to the bot, the outcome linked or expired; wrong codes bar their Telegram account, never the request) | `telegram link --request --wait` | done |
| telegram-unlink | settings/telegram (remove a linked Telegram account: the record's next version without it; the user or the user's own agent, never the hosted orchestrator) | `telegram unlink` | done |
| telegram-disconnect | settings/telegram (disconnect the bot: the record deleted with its token and every linked account; the user or the user's own agent, never the hosted orchestrator) | `telegram disconnect` | done |
| org-skills-show | settings/org-skills on the page screens/org-skills (`/o/:org/skills`, ADR-642: the organization's skill source and the workgroup overrides; the starts in the org audit, linked; ADR-433) | `org skills show` | done |
| org-skills-set | settings/org-skills (an admin names the source of the organization or a workgroup) | `org skills set` | done |
| org-skills-clear | settings/org-skills (an admin removes the source or a workgroup's override) | `org skills clear` | done |
| model-quotas | settings/model-quotas on the page "Model access" (`/subscriptions/access`, ADR-642: model access of the active organization – operator subscriptions with state and release or "not readable" with the last observed limit, DFX access, and the own subscription's last observed limit; the own subscription's windows are on screens/subscriptions; ADR-081) | `quotas --org` | done |
| github-status | settings/github | `github status` | done |
| github-connect | settings/github | `github connect --device --request --wait` | done |
| github-token | settings/github (an existing token, a GitHub CLI login or a personal access token, checked by the device, ADR-065; the pre-filled link to create one, KOR-65) | `github connect --token --device --wait`, `github connect --from-gh` (this computer's GitHub CLI login, KOR-65) | done |
| github-disconnect | settings/github | `github disconnect` | done |
| github-accounts | settings/github (further own accounts, ADR-078: list, make primary, reconnect, remove, an own signing key) | `github accounts`, `github primary --identity`, `github remove --identity`, `github connect --identity --signing-key` | done |
| github-company-accounts | screens/github-accounts (company accounts of an organization, sealed for its devices only: list and remove as admin, the organization's default, the workgroups each is enabled for, ADR-113; a company account is the organization's GitHub App, shown with its kind and slug - the browser registers none and connects no token, it names the agent-tool command and the setup guide, ADR-681) | `github accounts`, `github connect --org --app-id --private-key --client-id --installation --identity`, `github remove --identity`, `github default set --org --identity --none`, `github enable --identity --wg --none` | done |
| github-wg-default | screens/wg-settings (the workgroup's default GitHub identity, ADR-078 section 3) | `github default set --wg --identity --none` | done |
| github-rewrap | jobs (github-rewrap: further own accounts re-sealed under the newest credential key) | `github rewrap`, `credentials rotate` | done |
| passkey-list | settings/passkeys | `passkey list` | done |
| passkey-add | settings/passkeys | `passkey add` (opens the settings page in the user's browser: a passkey needs the user's authenticator) | done |
| passkey-remove | settings/passkeys | `passkey remove --id` | done |
| passkey-forget-browser | settings/passkeys | (forgets the unlock key this browser keeps without passkey PRF; an agent keeps no such key) | n/a |
| recovery-new | settings/passkeys | `recovery new` (an agent with its own identity, ADR-082, holds no identity to seal: it opens the settings page in the user's browser, as passkey add does) | done |
| agents-list | settings/agents | `agents list` | done |
| agents-pair | settings/agents | `pair` (the user's passkey approval adds a further orchestrator next to the others, ADR-432; `pair` opens the page) | done |
| agents-confirm | screens/connect (an orchestrator of an account without a passkey confirms a remote pairing of a further one itself, KOR-62, ADR-432) | `agents confirm --link --code` | done |
| agents-revoke | settings/agents | `agents revoke --id --all` (ADR-082 section 4: the hub refuses the key, the agent is removed from every log with its R and the user's credential key rotated; revoking itself leaves every log first) | done |
| agents-activity | settings/agents | `audit` | done |
| org-list | shell (org switcher) | `org list` | done |
| org-create | screens/home | `org create` | done |
| attention-view | screens/home | `status --attention --org` | done |
| attention-list | screens/home | `task list --org --state --mine --limit` | done |
| home-overview | screens/home (the three numbers of the open tasks at the top of the start page over every organization: in progress, waiting for a question, no agent; contracts/changes/HOME-COUNTS.md; the tiles and their sum `open_total` over every organization as the hub sums them, contracts/changes/HOME-TOTALS.md) | `status --overview --org` | done |
| home-overview-list | screens/home (a number of the overview: exactly its tasks, `?show=working\|waiting\|no_agent`; the states `working`, `waiting`, `no-agent` of the tool) | `task list --org --state` | done |
| agents-by-person | screens/home (switch "By situation \| By person", ADR-095 section 5: one row per person, a person's paged main agents with name, handle, state, GitHub identity and subagents) | `agents people --org --after --limit`, `agents list --org --owner --before --limit`, `task list --wg --by-person` | done |
| agent-tree | screens/home (a main agent's tree on demand: handles, purposes, states, GitHub identities, ADR-095 sections 5 and 6) | `agents show --task` | done |
| agent-rename | screens/home, screens/task ("Rename" of a main agent for writers of its workgroup: a sealed `task.agent_name`, or back to the automatic name, ADR-095 section 2) | `agents rename --task --name --automatic` | done |
| audit-agent-actor | screens/audit (the actor "Main agent <name> #42 on behalf of <person>" / "Subagent #42.1 of …" and the filter "on behalf of", ADR-095 section 4) | `audit --org --on-behalf-of --actor` | done |
| attention-answer | screens/home | `task prompt --task --text` | done |
| attention-approve | screens/home | `task prompt --task --approve --text` | done |
| attention-decline | screens/home | `task prompt --task --decline --text` | done |
| attention-retry | screens/home | `task prompt --task --text` (a follow-up prompt starts a new main session) | done |
| attention-continue | screens/home | `task prompt --task --text` (once the operator set the balance) | done |
| attention-tree | screens/home | `task show --task` (the task with its session tree) | done |
| attention-connect-github | screens/home | `github connect --token --device --wait` (an existing token; the device flow needs the user, see the row github-connect) | done |
| attention-assign-device | screens/home | `device assign` | done |
| attention-model-settings | screens/home | `settings set --model-access --model` | done |
| attention-open-task | screens/home | `task show --task` | done |
| attention-model-consent | screens/home (card `quota_choice`: continue with DFX access, ADR-081) | `task model-consent --task` | done |
| attention-model-always | screens/home (card `quota_choice`, for the task's owner: "Always") | `settings set --fallback` | done |
| org-join | screens/invite (existing user) | `org join` | done |
| members-list | screens/members (explicit and inherited access, ADR-058) | `member list` | done |
| members-invite | screens/members | `org invite --role admin\|member --name` | done |
| members-invite-message | screens/members, screens/invite (the inviter's personal message, rule E-28) | `org invite --message`, `org join` (prints the message) | done |
| members-admit | screens/members | `org admit --user <id\|account code> --role admin\|member --wg --name` | done |
| members-name | screens/members | `org member-name --user <id\|account code\|invite id> --name` | done |
| members-invitees | screens/members (accounts of the admin's own platform invitations) | `org invitees --org` | done |
| account-code | settings/passkeys | `status` (prints the account code) | done |
| members-invite-revoke | screens/members | `org invite-revoke` | done |
| members-invite-states | screens/members (the inviter's view: open, opened, registered, accepted, KOR-36) | `org show --org` | done |
| members-role | screens/members | `member role` | done |
| members-remove | screens/members | `member remove` | done |
| members-leave | screens/members | `org leave` | done |
| key-rotation | jobs (owed rotations) | `org rotate` | done |
| key-catch-up | jobs (catch-up wrapping) | `org catch-up --org` | done |
| org-trust | settings/agents ("Organizations to confirm": the person's explicit confirmation of an org an agent the user replaced or disconnected had joined, ADR-082 §9.1 as amended) | `org catch-up --org --trust`, `status` (lists them) | done |
| workgroups-list | screens/workgroups (my access, also an admin's inherited read, ADR-058) | `wg list` | done |
| workgroups-create | screens/workgroups | `wg create` | done |
| workgroups-rename | screens/workgroups | `wg rename --wg --name` | done |
| org-rename | screens/workgroups ("Rename organization" for admins: a new `org.profile`; the default workgroup follows while it still has the old org name or "Default"; an admin's opening renames a default workgroup still called "Default" once, and a private org still called "Private" – or after a new own name – "Privat <own name>") | `org rename --org --name`, `org show --org` | done |
| workgroups-grant | screens/workgroups | `wg grant` | done |
| workgroups-ungrant | screens/workgroups | `wg ungrant` | done |
| workgroups-archive | screens/workgroups | `wg archive` | done |
| support-release-grant | screens/wg-settings (the release dialog: release the workgroup to DFX support for reading or writing, every held epoch wrapped to each person of the root-signed support roster and the `support.info` event with the names support needs; a second release with the other access changes it; ADR-096) | `wg support grant --wg --access` | done |
| support-release-revoke | screens/wg-settings (end the release; the workgroup's key changes in the same batch, ADR-096 §3) | `wg support revoke --wg` | done |
| support-release-list | screens/wg-settings (the active releases with access and since, and the current support persons by name and mark, ADR-096) | `wg support list --wg` | done |
| support-area | screens/support (the support area of a support person: the releases given to support, ADR-096 §4) | (open: ADR-096 §6: decision of the owner – the agent of a support person is a sub-principal in that person's own organizations, not in the support roster; proposed: it may act as support under the same roster check, audited as "Support <Name> (Agent)", in a later package; until the owner decides, support acts only in person) | n/a |
| support-read-write | screens/support (the support view of a released workgroup: its tasks and conversations, prompts with a write release; the workgroup whiteboard through `GET /v1/whiteboards` and `POST /v1/events`, ADR-096 §4) | (open: ADR-096 §6: decision of the owner – the agent of a support person is a sub-principal in that person's own organizations, not in the support roster; proposed: it may act as support under the same roster check, audited as "Support <Name> (Agent)", in a later package; until the owner decides, support acts only in person) | n/a |
| wg-settings | screens/wg-settings | `repos list --wg`, `repos allow\|disallow --wg --repo`, `wg settings --wg --protected-branch --pr-draft-default` | done |
| devices-list | screens/devices | `device list` (devices, VMs, sessions, limits) | done |
| devices-assign | screens/devices | `device assign --wg\|--org` | done |
| devices-unassign-org | screens/devices | `device unassign --org` (with rotation) | done |
| wg-placement | screens/workgroups | `wg placement` | done |
| wg-logs | screens/wg-settings (Production logs: whether the workgroup's sessions may query the production logs through the hub, released and withdrawn by an admin of the organization, and the record of its sessions' log queries newest first - the query text and metadata, never a log line; ADR-775) | `wg logs --wg [--on\|--off\|--before <next_before>] [--limit]` | done |
| wg-vm-switch | screens/workgroups | `wg vm-switch --wg --vm [--preview]` | done |
| devices-unassign | screens/devices | `device unassign` | done |
| devices-invite | screens/devices | `device invite` | done |
| devices-profile | screens/devices | `device rename` | done |
| devices-own-mac | screens/devices (this computer becomes an execution device: the signed runner package with one macOS dialog; the screen offers the same package as a download, ADR-074) | `device add --this-computer --org --wg` | done |
| devices-own-mac-remove | screens/devices (unpair; the Mac then removes its installation by itself, ADR-074) | `device remove --this-computer` | done |
| tasks-list | screens/tasks | `task list` | done |
| tasks-overview | screens/tasks (overview of an org; one loaded set in one view switch's List \| Table \| Board modes, whose board columns are the hub attention `overview`) | `task overview --org --state --mine --search` (the three modes are web presentations of the same rows; the option "mine" is the web's "My tasks", in both the hub's filter of the task list and its counters) | done |
| tasks-dashboard | screens/tasks (the task dashboard over every organization and workgroup: one List \| Table \| Board switch, counters of the hub's nine situations (`by_situation`), and board columns for the hub attention `overview` values waiting, working and no agent plus "closed"; per status and urgency; filters by organization, workgroup, state, overview, status, urgency, person, topic, GitHub organisation, repository, "My tasks" (the filter "Whose tasks: My tasks" of the filter bar of the full list, `?mine=1`: the tasks the reader created or is assigned to, listed and counted by the hub with `mine=1`; its counters per status are the status counters inside "More filters") and title; order; ADR-108, ADR-796) | `task overview [--org\|--wg] --state --mine --search --overview --status --urgency --assignee --topic --github-org --repo --order`, `task list --org\|--wg` with the same filters | done |
| task-create | screens/home, screens/tasks | `task create --auto --github-identity`; `--device --vm` only for platform operators (rule E-78; the web offers no device) | done |
| task-github-identity | screens/home, screens/tasks, screens/task (the task's GitHub identity at creation and changed later, ADR-078 section 3) | `task create --github-identity`, `task github-identity --task --identity --none` | done |
| task-model | screens/home, screens/tasks, screens/task (the model picker of the form "New task" and of the tab "Details": the task's model at creation and changed later by the task's owner only, "Default (settings)" clears it; the task then runs only on a device that announced `task.model`, else it waits `device_outdated`; ADR-641) | `task create --model`, `task start --model`, `window new --model`, `task model --task --model` | done |
| models-list | screens/home, screens/tasks, screens/task (the list of the model picker: per model and access whether it is offered now and why not, the models the provider does not offer, the default; ADR-641 section 4) | `models --org` | done |
| task-handling | screens/home, screens/tasks, screens/task (how a task is handled - to-do only, one session or an orchestrator session: chosen in the dialog "New task" / "Task erfassen", shown and changed on the tab "Details" while no main session runs, without a choice the organization's preselection applied by the hub, a column and a filter of the task overview; behind the switch `task_handling`; ADR-1012 section 5) | `task create --handling`, `task capture --handling`, `task start --handling`, `task handling --task --handling`, `task show --task`, `task list --wg\|--org` | done |
| org-task-handling | screens/task-handling (the page "Task handling": the organization's orchestrator, executor and single-session models and the preselected handling, with DFX's defaults and where each applies; an admin edits, a member reads; behind the switch `task_handling`; ADR-1012 section 4) | `org task-handling --org`, `org task-handling --org --set` | done |
| task-view | screens/task (chat) | `task show` | done |
| task-prompt | screens/task (composer) | `task prompt` | done |
| prompt-attachments | screens/task (files and images of a prompt: attach in the composer, open or save in the chat; ADR-109) | `task prompt --task --text --file`, `task attachment --task --object --output` | done |
| task-queue | screens/task (chat: the instructions waiting with sender and state, ADR-083) | `task queue --task` | done |
| task-prompt-withdraw | screens/task (queue: "Withdraw" of one's own waiting instruction and the marks of withdrawn prompts, ADR-083) | `task prompt --cancel --task`, `task queue --task` | done |
| triggered-by | screens/task (operation cards, operation drawer and tab "Sessions": "Triggered by" and the name, ADR-083) | `task operations --task --operation`, `session show --session` | done |
| consumption-per-person | settings/billing, screens/task (tab "Costs": consumption per person, ADR-083) | `billing --org`, `task charges --task` | done |
| task-close | screens/task | `task close --task` | done |
| task-model-switch | screens/task (line "Model switched" from the audit row `session.model_switched`, ADR-081) | `audit --org --task --action` | done |
| session-view | screens/session (also the Claude subscriptions that served the session with their figures and the one in use now, ADR-103 §5) | `session show --session` | done |
| session-workvm | screens/session (work VM panel and runtime, KOR-29) | `session workvm --session` | done |
| task-workvm-items | screens/task (work VM runs and states in the chat) | `task show`, `task follow` | done |
| test-runs | screens/session, screens/task (test runs: list, show, log; ADR-080, KOR-43) | `test list --session\|--task`, `test show --session\|--task`, `test log --session\|--task --offset --limit --output` | done |
| platform-browser | screens/session (tab Browser: action record with pictures, live picture, bandwidth), screens/task (chat card of the browser session; ADR-085, KOR-44) | `browser list --session\|--task`, `browser show --session --browser`, `browser frames --session --browser --output`, `browser frames --session --output --follow --kbps --seconds` | done |
| task-waiting | screens/task (held operations: the waiting card that asks the task owner to connect GitHub, ADR-066 as amended by ADR-636, or to take the one step that gives the connection access to the repository, ADR-077) | `task show`, `task follow`, `github connect` | done |
| task-guest-errors | screens/task (errors the guest reported, `session.error`, ADR-064) | `task show`, `task follow` | done |
| task-runtime | screens/task (runtime of the task and its sessions, reachability of the session's device, KOR-40) | `task show`, `session show --session` | done |
| session-terminal | screens/session (terminal) | (E-46: text only, the terminal is never recorded; a session's work is read as text with `task follow`) | n/a |
| session-control | screens/session | `session stop\|interrupt --session` | done |
| task-window | screens/home, screens/task (a task's Claude Code in a terminal of the person's computer - tmux over SSH to the session's pane, the task running on the platform - and its text log; the button "tmux starten" of every session on the tab "Sessions", a subagent's too, through the handler `window install` registers; E-51, E-56, ADR-484, ADR-544) | `window new --wg`, `window open --session`, `window url`, `window log`, `window install --org --wg` | done |
| session-follow | screens/task, screens/session (live stream) | `task follow` | done |
| operations | screens/task (tabs) | `task operations --task --operation --before` | done |
| operations-identity | screens/task (Operations tab: the GitHub identity an operation acted with and the human who triggered it, ADR-078 section 6) | `task operations --task --operation` | done |
| pr-view | screens/pulls, screens/task (tab "Pull requests"), screens/home (the pull-request line of a situation-view entry; KOR-48, ADR-084: the sealed index opened on the client; the workgroup view lists the open links (`state=open`, PR-LIST-OPEN); every row shows the state the platform keeps (`watch`, ADR-608) at once and reads through a device, in the background, only a link whose kept state the hub does not call current, one without a kept state and a kept conflict; the live frame `pr_watch` brings a new kept state to the open page, and a newer kept state wins over an older device answer; a link with an outcome shows the hub's `outcome`, a device is asked for it only on "Check again", contracts/changes/PR-LINKS.md) | `pr list --wg\|--task\|--org --all --no-status --fresh --wait` (the open links by default, with --all every link; the kept state with state_current, a device read only with --fresh), `pr show --wg --no-status --fresh --wait` | done |
| pr-involved | screens/pulls, screens/task ("Who worked on it" of a row and "Who worked on a pull request?" of the workgroup view: every task and session that took part in a pull request with its roles and times, ADR-650; the responsible task and person first, PR-LIST-OPEN) | `pr show --wg --no-status` (its field involved), `pr who` (who made it, in every readable workgroup at once, ADR-930), `pr responsible` (the responsible task and person, then the other tasks, PR-LIST-OPEN) | done |
| pr-link-address | screens/pulls, screens/task (paste a pull-request address: link it to a task; an existing link is shown with its task, never moved) | `pr link --task` | done |
| pr-unlink | screens/pulls, screens/task (remove a link a person made; a device's link stays) | `pr unlink --wg` | done |
| pr-fix-conflicts | screens/pulls, screens/task, screens/home ("Fix conflicts": the fixed platform instruction as a prompt to the linked task, ADR-084 section 3) | `pr fix-conflicts --task --wg --anyway --wait` | done |
| pr-auto-merge | screens/pulls, screens/task (the auto-merge of a linked pull request: on, off or as the task, with optional extra conditions, and the line "Auto-merge: <state> - <reason>" as the hub decided it, ADR-695 §10) | `pr auto-merge --task --pr --approvals --check --quiet-minutes`, `pr show` (its links' field auto_merge) | done |
| wg-auto-merge | screens/wg-settings (the workgroup's auto-merge switch and merge account, set by the admins of the organization, ADR-695 §10) | `wg auto-merge --wg --on\|--off --identity\|--no-identity` | done |
| whiteboard-list | screens/whiteboard | `whiteboard list`, `whiteboard history` | done |
| whiteboard-write | screens/whiteboard | `whiteboard add\|edit\|delete --notify` | done |
| notifications-list | screens/notifications | `notifications list --unread --before` | done |
| notifications-read | screens/notifications | `notifications read --id --all` | done |
| monitoring | screens/devices (the one card of a device with its VMs, sessions and work VMs below it, ADR-760), screens/monitoring (warnings, the unassigned VMs and sessions) | `monitoring --org --entity-kind --entity-id --metric --range` | done |
| job-timeline | task-tabs/ci (the job of an ended check), chat cards `test.run` and `workvm.run` (the memory and CPU timeline of an ended job; JOB-TIMELINE) | `test show --session\|--task` | done |
| audit | screens/audit (filters, the time window applied by the hub, rule E-58) | `audit --org --verify --action --actor --wg --task --session --from --to --before` | done |
| platform-invites | screens/platform-invites (every user while the switch `open_platform_invites` is on, ADR-079) | `platform invite\|list\|revoke` | done |
| platform-settings | screens/platform-invites (whether the user may invite: role or switch of the verified platform log, ADR-079) | `platform settings` | done |
| platform-fleet | screens/platform-fleet (every device and VM of the platform for platform admins, role operator or inviter; names only where the admin decrypts them; calm pages, ADR-796: the hub's summary and ten devices on `/platform/fleet`, every device on `/platform/fleet/all`, the VMs of one device on `/platform/fleet/:device`) | `platform fleet` | done |
| platform-device-retire | screens/platform-fleet (retire an offline device that will not return, for platform operators, at the end of `/platform/fleet/:device`, confirmed with a reason; ADR-1006, feature `device_retirement`) | `device retire --device --reason` | done |
| task-model-access | screens/task (the card that connects the Claude subscription after `model_access_unavailable`; the hub continues the task, ADR-079) | `task show`, `claude connect` | done |
| task-auto-assign | screens/home (an admin's first task in a workgroup without a device assigns a platform device, ADR-079) | `task create` | done |
| security | screens/security | `security` | done |
| community-read | screens/community (messages, key, unread count) | `community status`, `community messages --before --after --limit --mark-read` | done |
| community-post | screens/community | `community post --text --name` | done |
| community-delete | screens/community (own message; moderators any message) | `community delete --id` | done |
| community-moderate | screens/community (mute, unmute, muted users) | `community mutes`, `community mute\|unmute --user` | done |
| community-key | screens/community (key request, serving requests of others; background job) | `community key --wait`, `community serve` | done |
| account-user-id | settings/account | `status` | done |
| situation-view | – (not in the web client yet) | package KOR-39 delivers (situation view) | pending |
| credit-balance | shell (header item "Credit": the balance, "Credit used up") | `billing --org` | done |
| diagnose | – (agent only) | `diagnose` | done |
| session-orchestrator | screens/session (the task owner makes a running main session on DFX hardware the main orchestrator: request, check of the device signature, passkey confirmation, signed handover; ADR-082 §6) | (none: only the person makes a session the main orchestrator, the hub refuses an agent, ADR-082 §6.4) | n/a |
| hosted-orchestrator-open | screens/orchestrator (the menu entry "Orchestrator": the user's one hosted orchestrator with its task, session, agent and its `status` computed by the hub - phase, step, since, reason, until, resumable (ADR-320 §1a); closing it is task-close of its task; ADR-320, ADR-763) | `api GET /v1/me/orchestrator` (the same `status`) | done |
| hosted-orchestrator-start | screens/orchestrator (opening it finds the user's one hosted orchestrator or creates its task in the private organization on first use - the hub refuses a second one - and approves its session in the background with the unlocked identity of the browser; ADR-320 §2, ADR-763) | (none: the approval of a main orchestrator is the person's browser session, the hub refuses an agent, ADR-082 §6.4) | n/a |
| error-pages | screens/errors, screens/notfound | (no action: every failure of the tool is one JSON object with error and next) | n/a |
| ui-health-report | shell (the browser's automatic, anonymous UI health report, ADR-086 section 5) | (no action: a browser measures its own main-thread blocks; nothing a person does or reads) | n/a |
| agent-profiles | screens/wg-settings (rights profiles of the workgroup and the organization, ADR-094) | `profile list --wg`, `profile set --wg\|--org --name --operation --reads`, `profile delete --wg\|--org --name` | done |
| task-agent-profile | screens/task (the rights profile of the task's main sessions, ADR-094) | `task profile --task --profile\|--clear` | done |
| wg-merge-criteria | screens/wg-settings (merge criteria and separate duties, ADR-094 sections 5 and 6) | `wg settings --wg --merge-verdicts --merge-verdict-profile --merge-checks-green --merge-approvals --separate-duties` | done |
| review-verdicts | task-tabs/operations (review verdicts and security reports of a task) | `review verdicts --task` | done |
| session-role | screens/home, task-tabs/sessions (the role of every session in the session tree) | `task show --task` (the session rows carry their rights profile) | done |
| process-analysis | screens/home, screens/tasks (button "Prozesse optimieren" and its dialog: workgroup, period, the sentence on who reads the report; an analysis task, ADR-097) | `optimize --org\|--wg --in --days --since --until --language` | done |
| analysis-adopt | screens/task, chat-items/session.output (chat output of an analysis task: "Übernehmen" onto the whiteboard of the workgroup or the organization, ADR-097 §5) | `optimize adopt --task --level --notify` | done |
| modes-catalogue | screens/home, screens/tasks, screens/task (the working modes offered in the task form field "Arbeitsweisen" and on the task page, with title and what each needs; listing chooses nothing, ADR-098 §1) | `modes list` | done |
| task-modes-choose | screens/home, screens/tasks (task form field "Arbeitsweisen", empty by default: the modes chosen with the task, ADR-098 §§2-3) | `task create --mode --auto-merge` | done |
| task-mode-on | screens/task (switch a working mode on for the task; a mode that needs another offers to choose both, ADR-098 §§2-3) | `task mode on --task --mode` | done |
| task-mode-off | screens/task (the chip of an active mode with "Ausschalten", ADR-098 §3) | `task mode off --task --mode` | done |
| task-modes-view | screens/task (the chips of the active modes with who chose them and how, ADR-098 §3) | `task show --task` | done |
| task-capture | screens/tasks (capture a task like a ticket without an agent: title, description, person, topic, GitHub organisation, repository, urgency; ADR-107) | `task capture --wg --title --description --assignee --topic\|--new-topic --github-org --repo --urgency` | done |
| task-fields | screens/task (status, urgency, person, topic, title, description, GitHub organisation and repository of a task; completed closes, todo/inProgress reopen; ADR-107 §5) | `task edit --task --status --urgency --assignee --topic\|--new-topic --title --description --github-org --repo` | done |
| task-start | screens/task ("Start agent" of a captured task: its first prompt, ADR-107 §5) | `task start --task --text` | done |
| task-details | screens/task (tab "Details": the task as a ticket – number, title, workgroup, creator, created, last change, the state of its agent from the attention record, the costs total as a link to the tab "Costs", the ticket fields and the link to the tab "Pull requests"; 06-web.md §5.2b, ADR-642) | `task show --task`, `task edit --task`, `task charges --task`, `pr list --task` | done |
| task-topics | screens/tasks (the topics of the organization, chosen or created while capturing; ADR-107 §3) | `topic list --org`, `topic create --org --name --topic` | done |
| tasks-filters | screens/tasks (filters of the task lists by person, topic, GitHub organisation, repository, urgency and status; ADR-107 §5) | `task list --wg --status --urgency --assignee --topic --github-org --repo` | done |
| task-history | screens/task (tab "History": who changed which field when, old → new, from the task's audit rows and its signed `task.meta`/`task.fields` events, joined on the client; "locked" for a value the reader cannot open; ADR-455 §1) | `task history --task` | done |
| topic-fields | screens/task, screens/tasks (dialog "Fields of this topic": the custom fields of a topic – integer, single and multi choice, text optionally unique, date, yes/no – added, renamed, bounds and options changed, archived; sealed `topic.fields`; ADR-455 §2) | `topic field list --org --topic`, `topic field add --org --topic --name --type --min --max --option --unique`, `topic field edit --org --topic --field --name --min --max --add-option --rename-option --archive-option --unarchive-option --archive\|--unarchive --unique\|--not-unique` | done |
| task-custom-fields | screens/task, screens/tasks (the values of the topic's custom fields on the task page and in "Capture task", typed and checked, unique text checked against the topic's tasks, the hint "not unique" on a value another task holds; sealed `task.fields`; ADR-455 §2) | `task edit --task --field`, `task capture --wg --topic --field`, `task show --task` (its fields marked not_unique) | done |
| labels | screens/tasks, screens/task (the labels of the organization – created, renamed, colored, archived – and the labels of a task; sealed `label.profile` and `task.fields`; ADR-455 §3) | `label list --org`, `label create --org --name --color`, `label edit --org --label --name --color --archive\|--unarchive`, `task edit --task --label --unlabel`, `task capture --label` | done |
| tasks-label-filter | screens/tasks (filters of the lists and the dashboard by label, by custom field value – equal, a range of an integer or date field, no value – and "not unique", applied on the client to the opened `task.fields`; ADR-455 §§2-3, §5) | `task list --wg\|--org --label --field --not-unique`, `task overview --label --field --not-unique` | done |
| task-links | screens/task, screens/tasks (links between tasks: relates to, blocks, is blocked by, duplicates, is duplicated by; shown on both tasks; ADR-455 §4) | `task link --task --to --kind`, `task unlink --task --link`, `task links --task` | done |
| workflows | – (agent only until the configuration pages of work package WM-19: the workflows of an organization with their statuses, transitions and conditions, its resolutions and the workflow a topic uses; behind the feature `work_management`; ADR-906 §1) | `workflow list --org --archived`, `workflow show --org --workflow`, `workflow save --org --file --workflow`, `workflow archive --org --workflow`, `workflow unarchive --org --workflow`, `resolution list --org --archived`, `resolution save --org --name --resolution --position`, `resolution archive --org --resolution`, `resolution unarchive --org --resolution`, `topic work --org --topic --workflow`, `topic workflow --org --topic --workflow --map` | done |
| task-status | – (agent only until the status control of work package WM-08: the moves a task may take now and a move to a status of the workflow of its topic, judged by the hub; behind the feature `work_management`; ADR-906 §1) | `task transitions --task`, `task move --task --to --resolution` | done |
| issue-types | – (agent only until the configuration pages of work package WM-19: the built-in and own issue types of an organization, the types a topic offers, the key prefix of a topic and the start of its keys with the adoption of an existing number list; behind the feature `work_management`; ADR-906 §2) | `type list --org --archived`, `type save --org --type --level --icon --color --name`, `type archive --org --type`, `type unarchive --org --type`, `topic types --org --topic --offer`, `topic key --org --topic --set`, `topic keys-start --org --topic --adopt --apply` | done |
| task-hierarchy | – (agent only until the task page of work package WM-08: a task's type, parent and an epic's colour, its children with their progress, and the resolution of a key; a key is taken wherever a command names a task; behind the feature `work_management`; ADR-906 §2) | `task hierarchy --task --type --parent --color`, `task children --task`, `task key --key --org` | done |
| tasks-table | screens/tasks (the view switch "List \| Table \| Board" of the dashboard: chosen columns – custom fields of the chosen topic too –, sort and filter per column, inline edit, widths and order; ADR-455 §5) | `task view apply --org --view` (the rows of a view's columns in its sort), `task view save --org --name --columns --sort --width --mode`, `task overview` with its filters, `task edit --task` (inline edit) | done |
| task-views | screens/tasks ("Views" beside the view switch: save, save as, rename, share, delete, apply; private or shared; sealed `view.profile`; ADR-455 §6) | `task view save --org --name --view --shared --mode --columns --sort --width --filter-org --wg --state --overview --status --urgency --assignee --topic --github-org --repo --label --field-filter --mine --search --not-unique --number-range --created --activity --column-title --clear-widths --no-group-by --clear-collapsed --clear-titles`, `task view list --org`, `task view apply --org --view`, `task view rename --org --view --name`, `task view share --org --view --private`, `task view delete --org --view` | done |
| tasks-grouping | screens/tasks (group the list and the table by topic in one click, or by label, status, urgency, person or a single choice field; collapsible groups kept in a saved view; ADR-455 §5a) | `task list --wg\|--org --group-by`, `task overview --group-by`, `task view save --org --name --group-by --collapsed`, `task view apply --org --view` | done |
| session-starts | screens/starts, screens/task (tab "Sessions": the tree of one task with start times and how many each session started, and the link to the organization's) ("Who started whom": the start tree of the sessions of an organization or of one task in one read – the creator of each task, its main session, every subagent at any depth with short ID, model, start time and how many it started; the time of the data and the sessions per model; pin a task to the top, stored on the hub; ADR-715) | `session starts --org --task`, `task pin --task`, `task unpin --task` | done |
| repo-overview | screens/repos (the central repository overview: per watched repository open pull requests, drafts, conflicts, red CI, ready, open issues, CI of develop / staging / main, the total row; one repository's pull requests with filters; the watched list of an org admin; live; ADR-1035) | `repo overview --org --repo --summary --fields --class --author --no-task --release --since`, `repo watch list --org`, `repo watch add --org --wg`, `repo watch remove --org` | done |
| task-watchers | – (agent only until the web package WM-17 builds them on the task page: watch a task and stop watching it, the list of its watchers with the hub's total, add another person as a watcher; the creator, each assignee and each mentioned person watch by themselves; work management, behind its switch; ADR-906 §9, work package WM-16a) | `task watch --task`, `task unwatch --task`, `task watchers --task --limit --before --add` | done |
| task-mentions | – (agent only until the web package WM-17 builds the mention picker: name to the hub whom a text of a task mentions – a prompt sent with the command, or a prompt or whiteboard entry written before –, so that the person watches the task and is notified; work management, behind its switch; ADR-906 §9, work package WM-16a) | `task mention --task --user --text\|--event` | done |
| notification-preferences | – (agent only until the web package WM-17 builds the preferences page: the user's switch per notification kind of work management, stored with the settings on the hub; work management, behind its switch; ADR-906 §9, work package WM-16a) | `notifications settings --set` | done |
| task-import | – (agent only: the bulk import of a CSV or JSON file, dry run by default, idempotent on a unique field; the web client has no import, ADR-455 §7) | `task import --wg --topic --file --apply --key --repo-owner --create-labels --ignore-column --map` | done |
| task-query | – (agent only until the web client's query field of work package WM-11: find tasks with a query of the query language - the hub part as the filter `query` of the task list and the counters with `tz`, the rest evaluated over the rows; saved filters, sealed `filter.profile`; behind the feature `work_management`; ADR-906 §6) | `task search --org --wg --query --filter --tz --state --group-by`, `task filter save --org --name --query --filter --shared`, `task filter list --org`, `task filter rename --org --filter --name`, `task filter share --org --filter --private`, `task filter delete --org --filter` | done |
| milestones-overview | screens/milestones (`/o/:org/milestones`, the one place of the milestone list: the hub's counts of the open ones - open, at risk, overdue -, then at most ten open milestones by target, each with its sealed title, state, target, the figures of merged pull requests and done checklist items and the responsible member; behind the feature `milestones`, ADR-1049 §9) | `milestone list --org` (the hub's counts and the open milestones by target with title, state, reasons and figures) | done |
| milestones-all | screens/milestones (`/o/:org/milestones/all`: every milestone, filtered by `open\|ended` and workgroup, searched over the opened titles) | `milestone list --org --wg --state` | done |
| milestones-home | screens/home (the line "Milestones: overdue, at risk, open" from the hub's counts, ADR-1049 §9) | `milestone list --org` (its counts) | done |
| task-milestones | screens/task (tab "Details": the milestones the task or one of its pull requests belongs to, ADR-1049 §9) | `milestone list --org --task` | done |
| milestone-detail | screens/milestones (`/o/:org/milestones/:milestone` and its full lists `/prs`, `/tasks`, `/items`: state with reasons, target, responsible member, figures, what is missing, the pull requests opened from their link rows, the tasks and the checklist with its opened texts; `hidden` counts what the reader cannot read) | `milestone show --org --milestone` | done |
| milestone-create | screens/milestones (`/o/:org/milestones/new`: title and goal sealed as `milestone.profile`, workgroup or none, target day, optional time, zone, responsible member) | `milestone create --org --wg --title --goal --target --time --tz --responsible` | done |
| milestone-edit | screens/milestones (`/o/:org/milestones/:milestone/edit`: a new sealed title or goal, target or responsible member) | `milestone edit --org --milestone --title --goal --target --time\|--no-time --tz --responsible` | done |
| milestone-cancel | screens/milestones ("Cancel milestone" of the detail page, confirmed) | `milestone close --org --milestone` | done |
| milestone-prs | screens/milestones (add a pull request linked to a task by its address, found in the milestone's workgroup or a chosen one; take one out) | `milestone link-pr --org --milestone --wg`, `milestone unlink-pr --org --milestone` | done |
| milestone-tasks | screens/milestones (add a task, take one out) | `milestone link-task --org --milestone --task`, `milestone unlink-task --org --milestone --task` | done |
| milestone-items | screens/milestones (the checklist: add an item with its sealed text, tick it or take the tick back, remove it) | `milestone item add --org --milestone --text`, `milestone item done --org --milestone --item --undo`, `milestone item remove --org --milestone --item` | done |

## Routes

| Route | Actions |
|---|---|
| `GET /v1/agent-pairings/{pairing}` | agents-pair |
| `POST /v1/agent-pairings/{pairing}/orchestrator-handover` | session-orchestrator |
| `GET /v1/config` | connect-agent, settings-model |
| `POST /v1/device-requests` | github-connect, github-token, github-accounts, credential-claude-relay, credential-check, pr-view, pr-fix-conflicts, subscriptions-add-many, subscriptions-check, subscriptions-mailbox, telegram-link |
| `GET /v1/device-requests/{request}` | github-connect, github-token, github-accounts, credential-claude-relay, credential-check, pr-view, pr-fix-conflicts, subscriptions-add-many, subscriptions-check, subscriptions-mailbox, telegram-link |
| `PUT /v1/github-defaults/{scope}/{scope_id}` | github-company-accounts, github-wg-default |
| `GET /v1/github-identities/{identity}` | github-accounts, github-rewrap, operations-identity |
| `PUT /v1/github-identities/{identity}` | github-company-accounts, github-rewrap |
| `DELETE /v1/github-identities/{identity}` | github-accounts, github-company-accounts |
| `PUT /v1/github-identities/{identity}/primary` | github-accounts |
| `PUT /v1/github-identities/{identity}/workgroups` | github-company-accounts |
| `POST /v1/events` | wg-settings, workgroups-rename, org-rename, whiteboard-write, devices-profile, org-join, agent-rename, analysis-adopt, task-fields, task-topics, topic-fields, task-custom-fields, labels, tasks-table, task-views |
| `POST /v1/invites/lookup` | register, org-join |
| `GET /v1/me` | me-view, passkey-list, notifications-list, credential-rotate |
| `GET /v1/me/agents` | agents-list |
| `GET /v1/me/orchestrator` | hosted-orchestrator-open, hosted-orchestrator-start, telegram-link |
| `GET /v1/me/telegram` | telegram-status |
| `POST /v1/me/agents` | agents-pair, agents-confirm |
| `DELETE /v1/me/agents` | agents-revoke |
| `DELETE /v1/me/agents/{agent}` | agents-revoke |
| `GET /v1/me/audit` | agents-activity, audit |
| `GET /v1/me/bundles/recovery` | passkey-list, recovery-new, login-unlock |
| `PUT /v1/me/bundles/recovery` | recovery-new, recover |
| `PUT /v1/me/bundles/{slot}` | login-unlock, passkey-add |
| `GET /v1/me/credentials` | credential-list, github-status |
| `POST /v1/me/credentials/rotate` | credential-rotate |
| `GET /v1/me/credentials/{kind}` | credential-list, github-status, task-waiting, telegram-status, telegram-connect, telegram-unlink |
| `PUT /v1/me/credentials/{kind}` | credential-api-key, credential-mailbox, credential-claude-login, telegram-connect, telegram-unlink |
| `DELETE /v1/me/credentials/{kind}` | credential-delete, github-disconnect, telegram-disconnect |
| `GET /v1/me/github-identities` | github-accounts, github-company-accounts, github-wg-default, task-github-identity, operations-identity, github-rewrap |
| `GET /v1/me/invitees` | members-invitees |
| `GET /v1/me/devices` | github-connect, github-token, credential-claude-relay, credential-check, pr-view, pr-fix-conflicts |
| `GET /v1/me/quotas` | quotas |
| `GET /v1/me/subscriptions` | subscriptions-list |
| `GET /v1/me/subscriptions/usage` | subscriptions-usage |
| `GET /v1/me/subscriptions/summary` | subscriptions-summary, subscriptions-history, subscriptions-preview, subscriptions-list |
| `GET /v1/me/subscriptions/usage/hours` | subscriptions-hours |
| `GET /v1/orgs/{org}/usage/hours` | subscriptions-workspace-hours |
| `GET /v1/subscriptions/{id}` | subscriptions-list, subscriptions-edit, subscriptions-use, subscriptions-logout |
| `PUT /v1/subscriptions/{id}` | subscriptions-edit, subscriptions-use, subscriptions-logout, subscriptions-add, subscriptions-add-many, subscriptions-mailbox |
| `DELETE /v1/subscriptions/{id}` | subscriptions-remove |
| `GET /v1/me/mailboxes` | mailboxes-list |
| `GET /v1/mailboxes/{id}` | mailboxes-list, mailboxes-edit, mailboxes-release, mailboxes-check |
| `PUT /v1/mailboxes/{id}` | mailboxes-add, mailboxes-edit, mailboxes-release |
| `DELETE /v1/mailboxes/{id}` | mailboxes-delete |
| `GET /v1/vault/items` | vault-list, vault-reseal |
| `GET /v1/vault/items/{id}` | vault-edit, vault-reveal |
| `PUT /v1/vault/items/{id}` | vault-add, vault-edit, vault-reseal |
| `PUT /v1/vault/items/{id}/policy` | vault-policy |
| `POST /v1/vault/items/{id}/revoke` | vault-revoke |
| `PUT /v1/vault/items/{id}/vm` | vault-vm |
| `PUT /v1/vault/items/{id}/vm/sessions/{session}` | vault-confirm |
| `POST /v1/me/recovery/begin` | recovery-new |
| `DELETE /v1/me/registration` | register |
| `PUT /v1/me/settings` | settings-language, settings-appearance, settings-model, attention-model-always, notification-preferences |
| `GET /v1/monitoring/overview` | monitoring |
| `GET /v1/monitoring/series` | monitoring |
| `GET /v1/monitoring/job` | test-runs, job-timeline |
| `GET /v1/community` | community-read |
| `POST /v1/community/join` | community-read |
| `GET /v1/community/messages` | community-read |
| `PUT /v1/community/read` | community-read |
| `POST /v1/community/messages` | community-post |
| `DELETE /v1/community/messages/{}` | community-delete |
| `GET /v1/community/mutes` | community-moderate |
| `PUT /v1/community/mutes/{}` | community-moderate |
| `DELETE /v1/community/mutes/{}` | community-moderate |
| `POST /v1/community/epochs` | community-key |
| `PUT /v1/community/request` | community-key |
| `GET /v1/community/requests` | community-key |
| `POST /v1/community/requests/wraps` | community-key |
| `POST /v1/community/request/reject` | community-key |
| `POST /v1/community/wraps` | community-key |
| `GET /v1/notifications` | notifications-list |
| `POST /v1/notifications/read` | notifications-read |
| `GET /v1/push/key` | push-subscribe |
| `GET /v1/me/push-subscriptions` | push-devices, push-remove, push-subscribe |
| `POST /v1/me/push-subscriptions` | push-subscribe |
| `DELETE /v1/me/push-subscriptions/{id}` | push-remove |
| `GET /v1/operations/{operation}` | operations, triggered-by |
| `POST /v1/orgs` | org-create |
| `GET /v1/orgs/{org}/attention` | attention-view, attention-list, home-overview-list |
| `GET /v1/orgs/{org}/attention/summary` | attention-view, home-overview |
| `GET /v1/orgs/{org}/tasks/counts` | tasks-dashboard |
| `POST /v1/orgs/{org}/milestones` | milestone-create |
| `GET /v1/orgs/{org}/milestones` | milestones-overview, milestones-all, milestones-home, task-milestones |
| `GET /v1/orgs/{org}/milestones/{milestone}` | milestone-detail, milestone-edit |
| `PUT /v1/orgs/{org}/milestones/{milestone}` | milestone-edit |
| `POST /v1/orgs/{org}/milestones/{milestone}/cancel` | milestone-cancel |
| `POST /v1/orgs/{org}/milestones/{milestone}/prs` | milestone-prs |
| `POST /v1/orgs/{org}/milestones/{milestone}/prs/{link}/end` | milestone-prs |
| `POST /v1/orgs/{org}/milestones/{milestone}/tasks` | milestone-tasks |
| `POST /v1/orgs/{org}/milestones/{milestone}/tasks/{link}/end` | milestone-tasks |
| `POST /v1/orgs/{org}/milestones/{milestone}/items` | milestone-items |
| `PUT /v1/orgs/{org}/milestones/{milestone}/items/{item}/done` | milestone-items |
| `POST /v1/orgs/{org}/milestones/{milestone}/items/{item}/end` | milestone-items |
| `GET /v1/me/attention/summary` | home-overview |
| `GET /v1/me/tasks/counts` | tasks-dashboard |
| `GET /v1/orgs/{org}/people/agents` | agents-by-person |
| `GET /v1/orgs/{org}/main-agents` | agents-by-person |
| `GET /v1/orgs/{org}/session-starts` | session-starts |
| `PUT /v1/tasks/{task}/watch` | task-watchers |
| `DELETE /v1/tasks/{task}/watch` | task-watchers |
| `GET /v1/tasks/{task}/watchers` | task-watchers |
| `POST /v1/tasks/{task}/watchers` | task-watchers |
| `POST /v1/tasks/{task}/mentions` | task-mentions |
| `PUT /v1/tasks/{task}/pin` | session-starts |
| `DELETE /v1/tasks/{task}/pin` | session-starts |
| `GET /v1/orgs/{org}/repo-overview` | repo-overview |
| `GET /v1/orgs/{org}/repo-watches` | repo-overview |
| `POST /v1/orgs/{org}/repo-watches` | repo-overview |
| `POST /v1/orgs/{org}/repo-watches/{id}/remove` | repo-overview |
| `GET /v1/orgs/{org}/audit` | audit, task-model-switch, audit-agent-actor, task-history |
| `GET /v1/orgs/{org}/audit/verify` | audit |
| `GET /v1/orgs/{org}/billing` | settings-billing, credit-balance, consumption-per-person |
| `GET /v1/orgs/{org}/market-prices` | market-prices |
| `GET /v1/orgs/{org}/costs` | costs-overview |
| `GET /v1/orgs/{org}/costs/people/{user}` | costs-person |
| `GET /v1/orgs/{org}/quotas` | model-quotas, subscriptions-list |
| `GET /v1/orgs/{org}/models` | models-list |
| `GET /v1/orgs/{org}/task-handling` | org-task-handling |
| `PUT /v1/orgs/{org}/task-handling` | org-task-handling |
| `GET /v1/orgs/{org}` | key-rotation |
| `GET /v1/orgs/{org}/catch-up` | key-catch-up |
| `GET /v1/orgs/{org}/devices` | devices-list, task-runtime |
| `GET /v1/orgs/{org}/invites` | members-list, members-invite-revoke, members-invite-states |
| `POST /v1/orgs/{org}/invites` | members-invite, devices-invite, devices-own-mac |
| `POST /v1/orgs/{org}/invites/{invite}/revoke` | members-invite-revoke |
| `GET /v1/orgs/{org}/log` | org-list, members-list |
| `GET /v1/orgs/{org}/support` | support-release-list |
| `POST /v1/orgs/{org}/log` | org-join, members-role, members-remove, members-leave, key-rotation, workgroups-create, workgroups-grant, workgroups-ungrant, workgroups-archive, support-release-grant, support-release-revoke, devices-assign, devices-unassign, devices-own-mac-remove |
| `POST /v1/passkeys/login/begin` | login-unlock |
| `POST /v1/passkeys/login/finish` | login-unlock |
| `POST /v1/passkeys/register/begin` | register, passkey-add |
| `POST /v1/passkeys/register/finish` | register, passkey-add, recover |
| `DELETE /v1/passkeys/{credential}` | passkey-remove |
| `POST /v1/platform/devices/{device}/retire` | platform-device-retire |
| `GET /v1/platform/fleet` | platform-fleet |
| `GET /v1/platform/invites` | platform-invites |
| `POST /v1/platform/invites` | platform-invites |
| `POST /v1/platform/invites/{invite}/revoke` | platform-invites |
| `GET /v1/platform/log` | devices-assign, platform-invites, platform-fleet |
| `POST /v1/recovery/begin` | recover |
| `POST /v1/recovery/finish` | recover |
| `GET /v1/scopes/{scope}/events` | task-view, session-follow, session-terminal, operations, wg-settings, tasks-overview, session-workvm, task-workvm-items, task-waiting, task-guest-errors, platform-browser, task-topics, tasks-filters, task-history, topic-fields, task-custom-fields, labels, tasks-label-filter, tasks-table, task-views |
| `POST /v1/session/end` | sign-out |
| `POST /v1/session/renew` | stay-signed-in |
| `GET /v1/sessions/{session}` | session-view, monitoring, session-workvm, task-runtime, triggered-by |
| `POST /v1/sessions/{session}/control` | session-control |
| `GET /v1/sessions/{session}/orchestrator` | session-orchestrator |
| `POST /v1/sessions/{session}/orchestrator` | session-orchestrator |
| `GET /v1/stream` | session-follow, platform-browser |
| `POST /v1/tasks` | task-create, task-github-identity, process-analysis, task-capture, task-modes-choose, task-model, task-handling |
| `PUT /v1/tasks/{task}/fields` | task-fields, tasks-table |
| `POST /v1/tasks/{task}/links` | task-links |
| `GET /v1/tasks/{task}/links` | task-links |
| `DELETE /v1/tasks/{task}/links/{link}` | task-links |
| `GET /v1/tasks/{task}` | task-view, task-runtime, task-modes-view, task-details |
| `GET /v1/tasks/{task}/charges` | task-charges, consumption-per-person, task-details |
| `GET /v1/tasks/{task}/consumption` | task-consumption, task-details |
| `POST /v1/tasks/{task}/close` | task-close |
| `GET /v1/tasks/{task}/logs/{object}` | test-runs |
| `GET /v1/tasks/{task}/logs/{object}/chunks/{index}` | test-runs |
| `POST /v1/tasks/{task}/model-consent` | attention-model-consent |
| `GET /v1/tasks/{task}/operations` | operations, session-workvm, task-waiting, triggered-by |
| `PUT /v1/tasks/{task}/placement` | task-view |
| `POST /v1/tasks/{task}/prompts` | task-prompt, pr-fix-conflicts, task-start |
| `PUT /v1/tasks/{task}/github-identity` | task-github-identity |
| `PUT /v1/tasks/{task}/model` | task-model |
| `PUT /v1/tasks/{task}/handling` | task-handling |
| `POST /v1/tasks/{task}/prompts/{event}/withdraw` | task-prompt-withdraw |
| `GET /v1/tasks/{task}/queue` | task-queue, task-prompt-withdraw |
| `POST /v1/telemetry/ui` | ui-health-report |
| `GET /v1/users/lookup` | members-admit |
| `GET /v1/users/{user}/identity` | members-admit |
| `GET /v1/whiteboards` | whiteboard-list |
| `GET /v1/whiteboards/{entry}/history` | whiteboard-list |
| `GET /v1/workgroups/{wg}` | task-create |
| `GET /v1/workgroups/{wg}/device-candidates` | devices-assign, task-create |
| `PUT /v1/workgroups/{wg}/placement` | wg-placement |
| `GET /v1/workgroups/{wg}/logs` | wg-logs |
| `PUT /v1/workgroups/{wg}/logs` | wg-logs |
| `PUT /v1/workgroups/{wg}/attachments/{object}/chunks/{index}` | prompt-attachments |
| `GET /v1/workgroups/{wg}/attachments/{object}/chunks/{index}` | prompt-attachments |
| `POST /v1/workgroups/{wg}/attachments/{object}/commit` | prompt-attachments |
| `POST /v1/workgroups/{wg}/vms/{vm}/switch` | wg-vm-switch |
| `GET /v1/workgroups/{wg}/tasks` | tasks-list, tasks-overview, tasks-filters, tasks-dashboard, task-order-consumption |
| `GET /v1/workgroups/{wg}/pr-links` | pr-view, task-details |
| `POST /v1/workgroups/{wg}/pr-links` | pr-link-address |
| `GET /v1/workgroups/{wg}/pr-links/{epoch}/{tag}` | pr-view, pr-link-address, pr-unlink, pr-fix-conflicts |
| `DELETE /v1/workgroups/{wg}/pr-links/{epoch}/{tag}` | pr-unlink |
| `PUT /v1/workgroups/{wg}/pr-links/{epoch}/{tag}/auto-merge` | pr-auto-merge |
| `GET /v1/workgroups/{wg}/auto-merge` | wg-auto-merge |
| `PUT /v1/workgroups/{wg}/auto-merge` | wg-auto-merge |
| `GET /v1/workgroups/{wg}/pr-involvement/{epoch}/{tag}` | pr-involved |
| `GET /v1/me/pr-involvement` | pr-involved |
| `POST /v1/workgroups/{wg}/pr-involvement` | pr-fix-conflicts |
| `GET /v1/support/releases` | support-area, support-read-write |
| `GET /v1/wraps` | task-view, credential-list, key-catch-up |
| `POST /v1/wraps` | devices-assign, key-catch-up, org-join |
| `GET /v1/workgroups/{wg}/agent-profiles` | agent-profiles, task-agent-profile |
| `PUT /v1/workgroups/{wg}/agent-profiles/{name}` | agent-profiles |
| `DELETE /v1/workgroups/{wg}/agent-profiles/{name}` | agent-profiles |
| `PUT /v1/orgs/{org}/agent-profiles/{name}` | agent-profiles |
| `DELETE /v1/orgs/{org}/agent-profiles/{name}` | agent-profiles |
| `PUT /v1/tasks/{task}/agent-profile` | task-agent-profile |
| `GET /v1/modes` | modes-catalogue, task-modes-choose, task-mode-on |
| `PUT /v1/tasks/{task}/modes/{mode}` | task-mode-on |
| `DELETE /v1/tasks/{task}/modes/{mode}` | task-mode-off |

## The hosted orchestrator

The hosted orchestrator's agent (ADR-320 §3, the owner's decision of 2026-12-01: it captures tasks and manages other
sessions, nothing else) is the one agent narrower than its person by a written exception. The hub recognizes it by
its task's built-in profile `orchestrator`, which only the creation of a hosted orchestrator gives a task. It runs only the commands of
`agent_platform.relay.SESSION_ALLOWED`; the hub (`agent_hub.agents.scope.ORCHESTRATION_WRITES`) and the runner
(`agent_runner.orchestrator.scope`) admit only their writes. Rule E-49 holds inside that frame: what belongs to
capturing a task and managing other sessions it does as its person does in the web.

| Actions | Hosted orchestrator | Reason |
|---|---|---|
| task-create, task-capture, task-start, task-prompt, task-queue, task-prompt-withdraw, task-view, task-modes-view, session-view, session-follow, session-control, task-close | allowed | ADR-320 §3 table |
| task-modes-choose | allowed (`task create --mode`) for the modes its own task passes on; any other `403 mode_needs_instruction` | as task-mode-on below |
| modes-catalogue | allowed (`modes list`) | a read; ADR-320 §3 leaves every read open (since KOR-75 refused by an omission of the command list, a defect by E-49) |
| task-mode-off | allowed (`task mode off`, `set_task_mode`) | a field of a task it manages; the hub lets every session agent switch off (ADR-098 §3) |
| task-mode-on | allowed for the modes its own task passes on (`way: inherited`); any other `403 mode_needs_instruction` | ADR-098 §3: a session and its agent switch a mode on only with the quote of the person's instruction (operation `task.mode`), which the profile `orchestrator` does not have; written exception in ADR-320 §3 (provisional, the orchestrator points the person to the web), decision open in KONZEPT part D (E-49) |
| org-list, workgroups-list | allowed (`org list`, `wg list --org`) | reads (`GET`): where a task belongs; the ADR-320 §3 amendment of 2026-12-12 (the owner's requirement: it acts across the organizations its user may act in) |
| every other action (organization and workgroup changes, members, devices, whiteboards, credentials, billing, GitHub, tests, community, task-fields after the capture, task-agent-profile, the generic `api`) | refused (`not_in_session`, hub `403 forbidden` for a write) | ADR-320 §3 |

## Without a person

Superseded by [ADR-563](adr/563-one-account-model.md) §10 (rule [E-55](KONZEPT.md#e-55); built by AUTH-07): there is no
account "without a person" any more and no step that concerns "only accounts of persons"; the kind `person` below
becomes the fresh proof of a sign-in method of the account, which an access-key holder gives with its key. The table
stays the built state until AUTH-07.

Rule E-27 (KOR-62): an AI agent can use the platform completely without a person. Every step of the agent tool that
needs a person – a fixed `next` text of the tool (`agent_platform.errors`, `diagnose.REASONS`, the `NEXT_*` texts of
`remote` and `alone`) that names the user, a person, a browser, a passkey or a login that a person approves, and every
action row above whose command opens the user's browser or needs the user's passkey – has a row here. Kind `built`:
the way without a person, naming its commands. Kind `outside`: the step lies outside the platform (a login at a third
party: model subscription, GitHub); the way names what works without a person (taking over the computer's existing
login, handing over a token). Kind `person`: the one step that stays with a person – it concerns only accounts of
persons. `tests/platform/test_without_person.py` keeps the table complete and every command of it existing.

| Step | Way without a person | Kind |
|---|---|---|
| action:connect-agent | `register --own-account` (an account of its own through an invitation), `recover --hub` (an account of its own on another computer) | built |
| action:register | `register --own-account` | built |
| action:platform-browser | `browser list`, `browser show`, `browser frames` (the platform browser of a session, KOR-44: the agent reads the record and the live picture with its own key; no person and no web browser of its own are needed) | built |
| action:agents-pair | `agents confirm` (an account without a passkey: an orchestrator confirms a further agent) | built |
| action:recovery-new | `recovery new` (an account of an agent alone: its agent holds the account's identity and makes the code itself; only the agent of an account with a passkey opens the browser) | built |
| action:passkey-add | `status` (an account of an agent alone needs no passkey: the agent signs with its key) | built |
| action:credential-claude-login | `claude connect` (the Claude Code login of this computer, read only), `credentials set-api-key`, `settings set --model-access` (the DFX model access); `claude setup-token` needs a person's click at claude.ai | outside |
| action:credential-claude-relay | `claude connect`, `credentials set-api-key` (the relayed login needs a person at claude.ai) | outside |
| action:task-waiting | `github connect --from-gh`, `github connect --token` (the waiting card's next step `github connect` needs a person at GitHub's device page; an access step at GitHub - install, approval, SSO - needs the account at GitHub) | outside |
| action:github-token | `github connect --from-gh` (the GitHub CLI login of this computer), `github connect --token` (any existing token) | built |
| action:telegram-link | `telegram link` gives the code and the link to the bot; the code is sent to the bot from the Telegram account to be linked, an account at Telegram outside the platform (ADR-706): Telegram names the bot only the account that sent it; it needs the hosted orchestrator, whose session the passkey of the person's browser approves (hosted-orchestrator-start: the handover is signed with the user's identity key, which no agent holds), so an account of an agent alone gets the error no_device with the reason no_orchestrator | outside |
| next:wait_needs_request | `telegram link` answers the code at once, without a wait, and the agent follows the request with `telegram link --request <request_id> --wait 60`; the code is sent to the bot from the Telegram account to be linked, an account at Telegram outside the platform (ADR-706) | outside |
| next:no_telegram_bot | the agent runs `telegram connect` itself, on a command line or through the connector's tool run, with the token on stdin however its user gave it (owner rule of 2026-12-10); only the token comes from @BotFather at Telegram, an account outside the platform, and the user's agreement to the notice (the option confirm-notice) is the user's word (ADR-706) | outside |
| action:github-connect | `github connect --from-gh` (the GitHub CLI login of this computer), `github connect --token` (any existing token; the device page needs a person at GitHub) | outside |
| next:human_only | `subscriptions check --relay` (gives the automation up: link and code); the check for humans of the provider's sign-in page is answered by a person by design and never by a model (ADR-100 §4) | outside |
| next:vnc_target | `vnc --login --session --task` names exactly one screen; taking a screen over by VNC is for the user's own identity by design, never a model (ADR-106 §1); without a person a login's check for humans is given up with `subscriptions check --relay` | outside |
| action:github-accounts | `github connect --from-gh`, `github connect --token` (a further own account through an existing token; the device page needs a person at GitHub) | outside |
| action:github-company-accounts | `github connect --org --app-id --private-key --client-id --installation` (the company account of a team organization is its GitHub App: the admin's App ID and key file, no device page and no person at GitHub, ADR-681); a person's token is never a company account (`github connect --org` without the App options stores only the operator's account and refuses every other token with the error github_app_refused) | built |
| next:not_paired | `register --own-account`, `recover --hub` | built |
| next:agent_revoked | `recover --hub` | built |
| next:pairing_timeout | `register --own-account` (no pairing at all) | built |
| next:pairing_failed | `agents confirm` | built |
| next:claim_lost | `agents revoke --id` (by the account's current agent), `recover --hub` | built |
| next:setup_token_failed | `claude connect`, `credentials set-api-key` | outside |
| next:no_write_access | `wg grant` (an admin of the organization, person or agent) | built |
| next:not_inviter | `platform invite` (an agent whose account holds the role, or any agent while the switch of open invitations is on, creates invitations itself; `platform settings` shows which; the operator grants the role as for a person) | built |
| next:rotation_pending | `org rotate` (an admin or writer of the workgroup, person or agent) | built |
| next:community_key_missing | `community key --wait` (the client of any online member, person or agent, hands the key over) | built |
| next:not_own_account | the person's passkey approval of a further orchestrator of an account with a passkey (concept idea 34, E-49, ADR-432): `pair --remote` | person |
| next:remote.NEXT_WAITING | `agents confirm` (an account of an agent alone) | built |
| next:remote.NEXT_CONFIRMED | `agents confirm` | built |
| next:hub_too_old | `register --own-account` (no pairing at all) | built |
| next:claude_login_missing | `claude connect` on a computer where Claude Code is logged in, `credentials set-api-key` | outside |
| next:claude_login_expired | `claude sync`, `credentials set-api-key` | outside |
| next:waiting.CONNECT | `github connect --from-gh`, `github connect --token` (an existing token; the device page needs a person at GitHub) | outside |
| next:github_not_connected | `github connect --from-gh` (the GitHub CLI login of this computer), `github connect --token` (any existing token) | built |
| next:github_missing | `github connect --from-gh` (the GitHub CLI login of this computer), `github connect --token` (any existing token), then `credentials release-github --wg` (ADR-636) | built |
| next:github_changed | `credentials release-github --wg` again (it reads the new version; ADR-636) | built |
| next:github_release_not_given_back | `credentials release-github --wg` with the workgroups the answer names (`github primary` was refused and the release could not be given back; ADR-636) | built |
| next:github_release_not_moved | `credentials release-github --wg` with the workgroups the answer names (`github primary` moved the mark but not the release; ADR-636) | built |
| next:github_login_missing | `github connect --token` (any existing token; the GitHub CLI's own login at GitHub happens on this computer) | outside |
| next:claude_missing | `claude connect`, `credentials set-api-key` | outside |
| next:claude_expired | `claude sync`, `credentials set-api-key` | outside |
| next:claude_unreadable | `claude connect` | outside |
| next:mac_unsupported | `device assign` (a DFX execution device needs no Mac; fixing the Mac itself – macOS update, free space – is the Mac's, not the platform's) | outside |
| next:admin_cancelled | `device assign` (a DFX execution device; the administrator dialog of an own Mac belongs to macOS, ADR-074) | outside |
| next:state | `mailbox signin` (the sign-in at a mailbox's provider is the provider's login of the mailbox's owner, ADR-904 stage S2c: an agent that drives a browser on the owner's computer - named by the variable AGENT_PLATFORM_BROWSER - completes it like the owner; a mailbox with an IMAP password needs none, `mailbox add`) | outside |
| next:mode_needs_instruction | `task mode on --task --mode` (the agent of an account outside a platform session, also of an account of an agent alone; a session switches a mode on with the operation task.mode and a quote of the instruction it was given, ADR-098 §3) | built |
