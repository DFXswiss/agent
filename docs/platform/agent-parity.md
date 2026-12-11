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
| push-devices | settings/push (every push subscription of the account, stored on the hub: push service, since, last used; this browser's own row marked) | `notifications push-devices` | done |
| push-remove | settings/push (stop push notifications to one app or browser of the account, also another device's) | `notifications push-remove --id` | done |
| push-subscribe | settings/push, shell (switch push on for this browser: the browser's consent, its service worker, the hub's key and the subscription, renewed at every start of the app) | (a browser's own subscription: an agent has no service worker and no push service, it reads `notifications list`) | n/a |
| settings-model | settings/model (also the two fallback settings of ADR-081: own subscription used up → DFX access, default off; operator subscriptions used up → DFX access over OpenRouter, default on) | `settings set --model-access --model --fallback --fallback-platform` | done |
| settings-billing | settings/billing on the page screens/billing (`/o/:org/billing`, ADR-642: credit balance, prices, credit history, consumption per day and workgroup, KOR-31) | `billing --org` | done |
| task-charges | screens/task (tab "Costs": charges per session and the total, KOR-31) | `task charges --task` | done |
| task-consumption | screens/task (tab "Consumption": what the task consumed – the USD equivalent at market prices per resource and session, tokens per model, the comparison value (the charges are on the tab "Costs", ADR-642), runtime of sessions, work VMs and Macs, CPU and memory, the waiting and run time of test runs and work VM jobs with the reserved capacity – with the breakdown per session, work VM, test run and job, each session with the Claude subscriptions that served it (ADR-103 §5); the one-glance line of the tab "Details"; ADR-477) | `task usage --task` | done |
| task-order-consumption | screens/tasks (task overview and task list sorted by tokens, comparison value, CPU core time, memory peak, runtime or USD equivalent – `--order` `tokens`, `value`, `core_time`, `memory_peak`, `runtime` or `equivalent` – with the figures in each row; ADR-477 §4, §7) | `task overview --order`, `task list --order` | done |
| market-prices | settings/billing (the market prices of the USD equivalent with their sources, for admins; ADR-477 §7) | `market-prices --org` | done |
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
| subscriptions-usage | screens/subscriptions, the page `/subscriptions/usage` "Who used how much" with its full list `/subscriptions/usage/all` and the page of one subscription `/subscriptions/usage/:subscription` (calm pages, ADR-796: the landing page opens with the hub's rows as figures and the ten fullest subscriptions in use, one row each; the page of a subscription lists its people – tokens, share of the tokens and the estimated share of the quota per person, the tokens by kind and the sessions with their task on request – for the 5-hour window, the week or a chosen span; the owner sees everybody, a member of a workspace everybody of the member's organizations on the workspace's subscriptions with the total (ADR-896, rule E-75), everybody else their own use; the link to the usage through DFX access per person on the page "Credit and usage", ADR-642; ADR-103) | `subscriptions usage --period --since --until --session --task` (every session per person; DFX access: `billing --org`) | done |
| subscriptions-summary | screens/subscriptions, the one place of the subscriptions (ADR-642): every figure of the page – per category and provider the number of subscriptions, "usable now: x of y", "net x% free", the next release, per subscription its figure and windows, the control "Sort by" of the full list `/subscriptions/all` (alphabetical, least free, usable again; until ADR-796 "Sorted by") – computed by the hub (`GET /v1/me/subscriptions/summary`, SUB-SUMMARY, ADR-091 §3e) | `subscriptions summary --fable --sort` | done |
| subscriptions-history | screens/subscriptions, the chart at the top (the course of "net x% free" per category – "DFX Workspace", "View only" – and provider over 1, 5 or 24 hours, 7, 30 or 90 days, following the switch "Fable"; gaps where nothing was measured; the hub's course, SUB-HISTORY, ADR-091 §3c and §3e) | `subscriptions history --range --fable` | done |
| subscriptions-hours | screens/subscriptions, the bar chart "Token use per hour" below the chart "net free" (per hour of the range of that chart everybody's use of the subscriptions the page lists – every use of the own ones and of the workspace's by the sessions of the user's organizations –, one stacked part per line of the course – \"DFX Workspace\", \"View only\" – and provider and the user's own use of other subscriptions as a last part, the hub's `lines`; hours of the viewer's clock, also an hour without use; summed by the hub; SUB-HOURS, ADR-896) | `subscriptions hours --range --minute` | done |
| subscriptions-preview | screens/subscriptions, the switch "Preview" of the chart at the top (on by default: how each line recovers over the next R of the chosen range R if nothing more is used, the axis `[now − R, now + R]` with "now" in the middle – steps at the resets and releases, the line "now" – and below the chart when each line reaches 50, 75 and 100 % free within 7 days; written exception: the agent tool gives the same rule over those 7 days, whatever the range, and not the chart's preview of the range – reason: it answers with data, has no time axis whose middle "now" would be, and its points and milestones are the 7 days of the milestones the page shows; the hub's `preview` and `ahead` of `GET /v1/me/subscriptions/summary`; ADR-091 §3d and §3e) | `subscriptions history --preview --fable` | done |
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
| rules-show | settings/personal-rules (the personal rules every new session reads; ADR-344) | `rules show` | done |
| rules-save | settings/personal-rules (save the rules: a new version of the record `personal_rules`) | `rules set` | done |
| rules-remove | settings/personal-rules (remove the rules) | `rules clear` | done |
| telegram-status | settings/telegram (the own Telegram bot of the hosted orchestrator, ADR-706: bot ID, username, the linked accounts with their link time, the time the notice on end-to-end encryption was confirmed, never the token; the state the platform reports, `GET /v1/me/telegram`) | `telegram status` | done |
| telegram-connect | settings/telegram (confirm the notice that bot chats are not end-to-end encrypted, then connect a bot with its token and username: the record `telegram_bot` sealed under the user's `CK` with the plaintext `bot_id`; a bot of another account is refused, `bot_in_use`; the user's own command on their own command line; an agent never runs `telegram connect` through the connector (the `USERS_OWN` refusal, reason `users_own_command`); the only exception is an account that is only an agent, whose agent runs `agent-platform telegram connect` on its own command line with the token on stdin, never in a conversation) | `telegram connect --username --confirm-notice` | done |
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
| tasks-overview | screens/tasks (overview of an org; one loaded set in one view switch's List \| Table \| Board modes, whose board columns are the hub attention `overview`) | `task overview --org --state --mine --search` (the three modes are web presentations of the same rows) | done |
| tasks-dashboard | screens/tasks (the task dashboard over every organization and workgroup: one List \| Table \| Board switch, counters of the hub's nine situations (`by_situation`), and board columns for the hub attention `overview` values waiting, working and no agent plus "closed"; per status and urgency; filters by organization, workgroup, state, overview, status, urgency, person, topic, GitHub organisation, repository, "only mine" and title; order; ADR-108) | `task overview [--org\|--wg] --state --mine --search --overview --status --urgency --assignee --topic --github-org --repo --order`, `task list --org\|--wg` with the same filters | done |
| task-create | screens/home, screens/tasks | `task create --device --vm --auto --github-identity` | done |
| task-github-identity | screens/home, screens/tasks, screens/task (the task's GitHub identity at creation and changed later, ADR-078 section 3) | `task create --github-identity`, `task github-identity --task --identity --none` | done |
| task-model | screens/home, screens/tasks, screens/task (the model picker of the form "New task" and of the tab "Details": the task's model at creation and changed later by the task's owner only, "Default (settings)" clears it; choosing one waits for devices that announced `task.model`; ADR-641) | `task create --model`, `task start --model`, `window new --model`, `task model --task --model` | done |
| models-list | screens/home, screens/tasks, screens/task (the list of the model picker: per model and access whether it is offered now and why not, the models the provider does not offer, the default; ADR-641 section 4) | `models --org` | done |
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
| pr-view | screens/pulls, screens/task (tab "Pull requests"), screens/home (the pull-request line of a situation-view entry; KOR-48, ADR-084: the sealed index opened on the client, the state of a link without an outcome read fresh by a device (a link with an outcome shows the hub's `outcome`; a device is asked for it only on "Check again", contracts/changes/PR-LINKS.md)) | `pr list --wg\|--task\|--org --no-status --fresh --wait`, `pr show --wg --no-status --fresh --wait` (exception, ADR-608: the CLI also shows the state the platform keeps (the field watch with told_at and conflict_since), which the web does not show yet - the web reads the state of a link without an outcome fresh through a device, shows a link with an outcome as the hub serves it and asks a device for it only on a person's "Check again"; the agent sees more than the web, never less, so no right, check or view of a person is missing, and the web may show that field later from the same answer of the link list) | done |
| pr-involved | screens/pulls, screens/task ("Who worked on it" of a row and "Who worked on a pull request?" of the workgroup view: every task and session that took part in a pull request with its roles and times, ADR-650) | `pr show --wg --no-status` (its field involved) | done |
| pr-link-address | screens/pulls, screens/task (paste a pull-request address: link it to a task; an existing link is shown with its task, never moved) | `pr link --task` | done |
| pr-unlink | screens/pulls, screens/task (remove a link a person made; a device's link stays) | `pr unlink --wg` | done |
| pr-fix-conflicts | screens/pulls, screens/task, screens/home ("Fix conflicts": the fixed platform instruction as a prompt to the linked task, ADR-084 section 3) | `pr fix-conflicts --task --wg --anyway --wait` | done |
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
| task-modes-choose | screens/home, screens/tasks (task form field "Arbeitsweisen", empty by default: the modes chosen with the task, ADR-098 §§2-3) | `task create --mode` | done |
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
| tasks-table | screens/tasks (the view switch "List \| Table \| Board" of the dashboard: chosen columns – custom fields of the chosen topic too –, sort and filter per column, inline edit, widths and order; ADR-455 §5) | `task view apply --org --view` (the rows of a view's columns in its sort), `task view save --org --name --columns --sort --width --mode`, `task overview` with its filters, `task edit --task` (inline edit) | done |
| task-views | screens/tasks ("Views" beside the view switch: save, save as, rename, share, delete, apply; private or shared; sealed `view.profile`; ADR-455 §6) | `task view save --org --name --view --shared --mode --columns --sort --width --filter-org --wg --state --overview --status --urgency --assignee --topic --github-org --repo --label --field-filter --mine --search --not-unique --number-range --created --activity --column-title --clear-widths --no-group-by --clear-collapsed --clear-titles`, `task view list --org`, `task view apply --org --view`, `task view rename --org --view --name`, `task view share --org --view --private`, `task view delete --org --view` | done |
| tasks-grouping | screens/tasks (group the list and the table by topic in one click, or by label, status, urgency, person or a single choice field; collapsible groups kept in a saved view; ADR-455 §5a) | `task list --wg\|--org --group-by`, `task overview --group-by`, `task view save --org --name --group-by --collapsed`, `task view apply --org --view` | done |
| session-starts | screens/starts, screens/task (tab "Sessions": the tree of one task with start times and how many each session started, and the link to the organization's) ("Who started whom": the start tree of the sessions of an organization or of one task in one read – the creator of each task, its main session, every subagent at any depth with short ID, model, start time and how many it started; the time of the data and the sessions per model; pin a task to the top, stored on the hub; ADR-715) | `session starts --org --task`, `task pin --task`, `task unpin --task` | done |
| task-import | – (agent only: the bulk import of a CSV or JSON file, dry run by default, idempotent on a unique field; the web client has no import, ADR-455 §7) | `task import --wg --topic --file --apply --key --repo-owner --create-labels --ignore-column --map` | done |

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
| `GET /v1/subscriptions/{id}` | subscriptions-list, subscriptions-edit, subscriptions-use, subscriptions-logout |
| `PUT /v1/subscriptions/{id}` | subscriptions-edit, subscriptions-use, subscriptions-logout, subscriptions-add, subscriptions-add-many, subscriptions-mailbox |
| `DELETE /v1/subscriptions/{id}` | subscriptions-remove |
| `GET /v1/me/mailboxes` | mailboxes-list |
| `GET /v1/mailboxes/{id}` | mailboxes-list, mailboxes-edit, mailboxes-release, mailboxes-check |
| `PUT /v1/mailboxes/{id}` | mailboxes-add, mailboxes-edit, mailboxes-release |
| `DELETE /v1/mailboxes/{id}` | mailboxes-delete |
| `POST /v1/me/recovery/begin` | recovery-new |
| `DELETE /v1/me/registration` | register |
| `PUT /v1/me/settings` | settings-language, settings-model, attention-model-always |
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
| `GET /v1/me/attention/summary` | home-overview |
| `GET /v1/me/tasks/counts` | tasks-dashboard |
| `GET /v1/orgs/{org}/people/agents` | agents-by-person |
| `GET /v1/orgs/{org}/main-agents` | agents-by-person |
| `GET /v1/orgs/{org}/session-starts` | session-starts |
| `PUT /v1/tasks/{task}/pin` | session-starts |
| `DELETE /v1/tasks/{task}/pin` | session-starts |
| `GET /v1/orgs/{org}/audit` | audit, task-model-switch, audit-agent-actor, task-history |
| `GET /v1/orgs/{org}/audit/verify` | audit |
| `GET /v1/orgs/{org}/billing` | settings-billing, credit-balance, consumption-per-person |
| `GET /v1/orgs/{org}/market-prices` | market-prices |
| `GET /v1/orgs/{org}/quotas` | model-quotas, subscriptions-list |
| `GET /v1/orgs/{org}/models` | models-list |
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
| `POST /v1/tasks` | task-create, task-github-identity, process-analysis, task-capture, task-modes-choose, task-model |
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
| `GET /v1/workgroups/{wg}/pr-involvement/{epoch}/{tag}` | pr-involved |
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
| every other action (organizations, members, workgroups, devices, whiteboards, credentials, billing, GitHub, tests, community, task-fields after the capture, task-agent-profile, the generic `api`) | refused (`not_in_session`, hub `403 forbidden`) | ADR-320 §3 |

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
| action:telegram-link | `telegram link` gives the code and the link to the bot; the code is sent to the bot from the Telegram account to be linked, an account at Telegram outside the platform (ADR-706); it needs the hosted orchestrator, whose session only a person's browser approves (hosted-orchestrator-start), so an account of an agent alone gets the error no_device with the reason no_orchestrator | outside |
| next:wait_needs_request | `telegram link` answers the code at once, without a wait, and the agent follows the request with `telegram link --request <request_id> --wait 60`; the code is sent to the bot from the Telegram account to be linked, an account at Telegram outside the platform (ADR-706) | outside |
| next:no_telegram_bot | an agent never runs telegram connect through the connector (the USERS_OWN refusal, reason users_own_command); the only exception is an account that is only an agent, whose agent runs `telegram connect` on its own command line with the token on stdin, never in a conversation; the token comes from @BotFather at Telegram, an account outside the platform (ADR-706) | outside |
| next:invalid_token | the agent of an account that is only an agent runs `telegram connect` on its own command line with the token again on stdin, as @BotFather at Telegram gave it, never in a conversation and never through the connector (ADR-706) | outside |
| next:bot_in_use | the agent of an account that is only an agent runs `telegram connect` on its own command line with the token of another bot on stdin, created with @BotFather at Telegram, an account outside the platform, never in a conversation and never through the connector (ADR-706) | outside |
| next:users_own_command | an agent never runs telegram connect through the connector (the USERS_OWN refusal, reason users_own_command); the only exception is an account that is only an agent, whose agent runs `telegram connect` on its own command line with the token on stdin, never in a conversation (ADR-706 §7) | outside |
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
| next:mode_needs_instruction | `task mode on --task --mode` (the agent of an account outside a platform session, also of an account of an agent alone; a session switches a mode on with the operation task.mode and a quote of the instruction it was given, ADR-098 §3) | built |

## Work management (planned)

Specified, not built ([ADR-906](adr/906-work-management.md), rule [E-76](KONZEPT.md#e-76)): the plan of the commands
that give the agent tool every function of the work management. The tables "Actions" and "Routes" above are checked
against the built web client, hub and tool (`tests/platform/test_agent_parity.py`), so a row enters them with the
package that builds its route and command ([work-management-work-packages.md](work-management-work-packages.md), rule
7); the two tables below are not read by that test. They are **the one list of the commands** of ADR-906: the ADR
names the commands of a section and no options of its own.

What holds for every command below:

- It prints one JSON object, as every command of the tool does (`src/agent_platform/guide.md`, "Output"; there is
  no `--json` option and no other form of output), and reaches the MCP `run`. Where a row below says a command
  "prints" something, that is a field of this object.
- **A refusal of the hub** is reported in the tool's existing form (`refused` of `src/agent_platform/hub.py`,
  `PlatformError.to_json` of `src/agent_platform/errors.py`): `{"ok": false, "error": "hub_refused", "hub_error":
  <the hub's code>, "status": …, "next": …}`. The refusal's `detail` is kept on the error and never printed; a
  command that needs a part of it lifts that part into a named field of the object, as
  `src/agent_platform/tickets.py:552` and `src/agent_platform/tasklinks.py:120` do. The list "Refusals a command
  opens" below names every such part of this design; every other refusal is the plain `hub_refused` with
  `hub_error`. Where a row says a command "prints the hub's refusal", it is this object.
- **What is fixed here and what a package settles** (work-management-work-packages.md, rule 16): the commands and
  their options below are fixed, and so are the parts of a refusal's `detail` that are lifted (the list "Refusals
  a command opens" below). Settled by the owning package in its own pull request, which writes the result into
  ADR-906 and this section, are five things: (1) the entry field names of the two history readers (the History
  tab and `task history`); (2) the names of the JSON fields into which a command lifts a part of a refusal's
  `detail`; (3) the field names of a dry run's answer and of a tool error object (for example `topic key set`,
  `topic workflow set`); (4) further audit detail property names beyond those ADR-906 §11 lists; (5) the wording
  of the catalogs.
- **It names its organization and its object.** A command on a route of an organization takes `--org` (required, the
  tool's convention: `src/agent_platform/customfields.py:1039`) and names its object by its own option (`--workflow`,
  `--resolution`, `--type`, `--board`, `--sprint`, `--rule`, `--dashboard`, `--filter`, `--topic`). A command on a
  route of a task takes `--task`, which accepts the task's ID, `#<number>` or a key (`KEY-123`; with `--org`, because
  a key and a number are an organization's).
- **The switch.** The tool learns the switch like the web client (package rule 13): once per command run it reads
  `features.work_management` of the hub's configuration with its signed `GET /v1/config`. When the feature is off, or
  the answer of an older hub has no `features`, the command ends with the refusal `work_management_off`
  (`agent_platform/work.py`) before any request to a route of the feature. When it is on, a `404` of such a route
  means what it says: the object does not exist or the caller may not read it. The tool never guesses the switch from
  a `404`, reads no object first for that purpose and sends no probe request.
- An option exists for every field of the request; where a structure is larger than options carry, `--file` takes
  it as JSON.
- **Paged lists.** A command of a list route that pages (03-api.md §4.18: `cursor`, `limit`, `next_cursor`) reads
  one page per call, as the list commands of the base tool do: `notifications list` and `audit`
  (`src/agent_platform/inbox.py`), `task operations` (`sessions.py`) and `task show` (`cli.py`) take `--before`
  ("next_before of the previous page") and name `next_before` in their object, and `wg logs` (`cli.py`) also takes
  `--limit`. In the same form for the cursor paging of this section, such a command takes `--cursor <next_cursor
  of the previous page>` and `--limit <rows per page>` and names `next_cursor` in its object, null on the last
  page, and the hub's `total` of the whole list (for the groups of the count route `groups_total` and
  `groups_rest`). With `--all` instead of the two it reads every page and answers one list in its object (as `_pages` of
  `src/agent_platform/pulls.py` reads every page of the pr-links route). The rows below name the three options on
  every command of a route that pages in this form. The commands on the task list of a workgroup (`task list`,
  `task overview`, `task search`, `task children`) keep that route's own paging with `before` (03-api.md §4.18,
  "Paging"), and every other command reads a route that answers whole.
- **The reader's day.** A command of a route that answers `reader` or `readers` – `task show`, `task
  list|overview|search|children`, `board view`, `backlog show`, `timeline show` – takes `--tz <IANA name>` and sends it as `tz`: one shared option of the tool, added by WM-09 with the reader
  parameter, which a command carries because it prints readers, whichever package adds the command; without it
  the hub takes the UTC day. The command prints the hub's `overdue` of each reader and compares no date itself. The rows
  below do not repeat the option.

**Routes and commands** (every route of 03-api.md §4.18):

| Route | Command of `agent-platform` with its options | Package |
|---|---|---|
| `GET /v1/orgs/{org}/workflows`; `GET …/workflows/{workflow}` | `workflow list --org [--archived] [--cursor] [--limit] [--all]`; `workflow show --org --workflow` | WM-02 |
| `PUT /v1/orgs/{org}/workflows/{workflow}` | `workflow create --org --name [--file]` (it starts with its three default statuses); `workflow edit --org --workflow [--name] [--status-add NAME:CATEGORY] [--status-rename ID=NAME] [--status-position ID=N] [--status-archive ID --move-to ID] [--status-restore ID] [--transition-add FROM:TO[:NAME]] [--transition-rename ID=NAME] [--transition-position ID=N] [--transition-archive ID] [--transition-restore ID] [--condition TRANSITION=CODE…] [--file]` (a status is archived only with `--move-to`; a default status is neither archived nor replaced; `--transition-restore` while a live transition exists for the same two statuses is the hub's `409 conflict` with the reason `transition_exists`, which the command lifts – the list "Refusals a command opens") | WM-02 |
| `POST …/workflows/{workflow}/archive`, `…/unarchive` | `workflow archive --org --workflow`; `workflow unarchive --org --workflow` | WM-02 |
| `GET /v1/orgs/{org}/resolutions`; `PUT …/resolutions/{resolution}`; `POST …/archive`, `…/unarchive` | `resolution list --org [--archived] [--cursor] [--limit] [--all]`; `resolution create --org --name [--position]`; `resolution edit --org --resolution [--name] [--position]`; `resolution archive --org --resolution`; `resolution unarchive --org --resolution` | WM-02 |
| `PUT /v1/orgs/{org}/topics/{topic}/workflow` | `topic workflow set --org --topic --workflow <workflow>\|default --map OLD=NEW …` (one `--map` for every live non-default status of the old workflow, in use or not; an incomplete mapping is refused by the tool before any request, and its error object names the statuses still missing) | WM-02 |
| `GET /v1/orgs/{org}/topics/work`; `GET …/topics/{topic}/work` | `topic work --org [--topic \| [--workflow <workflow>] [--cursor] [--limit] [--all]]` (without `--topic` the paged list of every topic of the organization, the newest first, each with the hub's `open_tasks`, and the list's `total` – the web's projects pages; with `--workflow` only those that use that workflow) | WM-02 (`keys`: WM-03) |
| `GET /v1/tasks/{task}/transitions` | `task transitions --task` | WM-02 |
| `PUT /v1/tasks/{task}/fields` (the new fields) | `task transition --task --to <status> [--transition <transition>] [--resolution <resolution>]` (the fields `status_id`, `transition_id` – needed where a transition from every status and a specific one lead to the same target –, `resolution_id`; there is no transition route); `task edit --task [--status <category>] [--topic <topic> [--status <status of the target workflow>]] [--type] [--parent <task>\|none] [--color] [--sprint <sprint>\|none] [--points] [--start] [--due] [--estimate] [--remaining]`; `task rank --task <one task> --before\|--after <task>` (the field `rank`); a move to another topic answers the hub's task row after the move, with its status, sprint and key; `--sprint` for a sub-task or an epic is the hub's `400 request_invalid`, reported with the refused field's pointer lifted (the list "Refusals a command opens") – a sub-task follows its parent's sprint, and `task show` answers the sprint the hub gave it; an epic is in no sprint | WM-02 (status, topic), WM-03 (type, parent, colour), WM-05 (rank), WM-07 (sprint, points), WM-09 (dates), WM-16b (estimates) |
| `POST /v1/tasks` (the new fields) | `task capture … [--type] [--parent] [--color] [--sprint] [--points] [--start] [--due] [--estimate]` – exactly the creation fields of ADR-906 §10 item 4 (`issue_type` and `type_id`, `parent_id`, `color`, `sprint_id`, `points`, `start_date`, `due_date`, `estimate_seconds`); no status, transition, resolution, rank or remaining estimate at creation | `--type`, `--parent`, `--color` WM-03; `--sprint`, `--points` WM-07; `--start`, `--due` WM-09; `--estimate` WM-16b |
| `GET /v1/orgs/{org}/issue-types`; `PUT …/issue-types/{type}`; `POST …/archive`, `…/unarchive` | `type list --org [--archived] [--cursor] [--limit] [--all]`; `type create --org --name --level epic\|standard\|subtask --icon --color`; `type edit --org --type [--name] [--icon] [--color]`; `type archive --org --type`; `type unarchive --org --type` | WM-03 |
| `GET`, `PUT /v1/orgs/{org}/topics/{topic}/types` | `topic types --org --topic [--set TYPE,… (the full ordered list)] [--hide TYPE] [--show TYPE]` | WM-03 |
| `GET /v1/orgs/{org}/topics/{topic}/keys/{number}` | no command of its own: every `--task` resolves `KEY-123` with it | WM-03 |
| `POST /v1/orgs/{org}/topics/{topic}/keys/start` | `topic key set --org --topic --key SEC [--adopt-field <name>] [--apply]` (dry run by default: its JSON object answers what it would adopt and always carries the notice that tasks of the topic the caller cannot read get new numbers – the tool cannot count tasks it does not read, so the notice does not depend on them; the field names are WM-03's, rule 16; it writes the prefix to `topic.work`). **Renaming the prefix of a topic whose keys are started** is the same command without the start: `topic key set --org --topic --key NEW` reads `keys.started` of the topic's configuration, calls no route of the hub and writes only `topic.work` – the new `key`, the old one added to `former_keys` (at most ten; an eleventh rename is refused by the tool), after the check that no other topic uses the new key or holds it as a former one; `--adopt-field` is refused then, because the numbers are given | WM-03 |
| `GET /v1/workgroups/{wg}/tasks` (the new filters, orders and `where`) | `task list\|overview --org [--workgroup] [--status <status>] [--type] [--parent <task>\|none] [--sprint <sprint>\|none] [--due-before] [--due-after] [--order <value>] [--direction asc\|desc] [--query "<text>"]`; `task search --org --query "<text>" [--limit]`; `task children --task [--all]` (the filter `parent`; the progress from the parent's `reader.children`) | `where`, `--query`, `task search`: WM-10; `--status` WM-02; `--type`, `--parent`, `task children` WM-03; `--sprint` WM-07; the due options WM-09; the values of `--order` each with the package the table "The values of `order`" of 03-api.md §4.18 names (`key` only together with `--topic`); `--direction` WM-10 (for every value of `--order`, also those the base tool has) |
| `GET /v1/orgs/{org}/tasks/counts` (`where`, `group_by`) | `task search --org --query "<text>" --count [--group-by status\|statusCategory\|type\|priority\|assignee\|sprint\|project\|parent\|epic [--cursor] [--limit] [--all]]` (the groups are a paged list, by `count` descending, then `key`; the object names `next_cursor`, `groups_total` and `groups_rest`) | WM-10 (each group with its column's package) |
| `GET /v1/me/tasks/counts` (`where`, `group_by`) | `task overview … --count [--group-by <group> [--cursor] [--limit] [--all]]` (the base command of this route, over several organizations or workgroups): with `--count` it prints the counters of the counts route it reads, this one or the organization's, and with `--group-by` the hub's paged groups of that route (`groups`, `next_cursor`, `groups_total`, `groups_rest`), as `task search --count --group-by` does for one organization. Without `--count`, `--group-by` keeps its other meaning, the view's grouping of the listed rows (the row of WM-25 below) | WM-10 (each group with its column's package) |
| `POST /v1/tasks/rank` | `task rank --org --task <task> … --before\|--after <task>` (several tasks) | WM-05 |
| `GET /v1/orgs/{org}/topics/{topic}/boards`; `GET …/boards/{board}` | `board list --org --topic [--archived [--cursor] [--limit] [--all]]` (the live boards are at most ten and come whole; with `--archived` the list pages); `board show --org --board` (`--board default-<topic>` names the computed default board) | WM-05 |
| `PUT /v1/orgs/{org}/boards/{board}` | `board create --org --topic [--name] [--mode scrum\|kanban] [--file]` (the topic is sent once, as `topic_id`); `board edit --org --board [--name] [--mode] [--swimlane none\|assignee\|epic\|urgency] [--estimate points\|time\|count] [--completed-days N] [--backlog-split on\|off] [--position N] [--column-add NAME] [--column-rename ID=NAME] [--column-position ID=N] [--column-archive ID] [--map STATUS=COLUMN] [--wip COLUMN=N] [--quick-filter NAME=QUERY [--pin]] [--quick-filter-remove NAME] [--file]` (archiving a column is final: there is no restore; `--mode kanban` on a board with an active or a future sprint is the hub's `409 conflict` with the reason `sprints_exist`, which the command lifts) | WM-05 (the mode refusal: WM-07) |
| `POST …/boards/{board}/archive`, `…/unarchive` | `board archive --org --board`; `board unarchive --org --board` | WM-05 (the refusal while a sprint is active: WM-07) |
| `GET /v1/orgs/{org}/boards/{board}/view`; `GET …/columns/{column}/cards`; `GET …/boards/{board}/lanes` | `board view --org --board [--sprint active\|<sprint>\|none] [--lane <key> \| --lanes [--cursor] [--limit] [--all]] [--query "<text>"] [--column <column> [--cursor] [--limit] [--all]]` (`--column` reads one column, the web sub-page of a column, as a paged list; `--lanes` reads the lanes route, every swimlane with its count in the hub's order as a paged list, the web sub-page of the lanes; without either the view with its first ten lanes and `lanes_total`) | WM-05 (`--sprint`: WM-07) |
| `GET /v1/orgs/{org}/boards/{board}/sprints`; `GET /v1/orgs/{org}/sprints/{sprint}` | `sprint list --org --board [--state future\|active\|closed\|archived] [--cursor] [--limit] [--all]`; `sprint show --org --sprint` | WM-07 |
| `PUT /v1/orgs/{org}/sprints/{sprint}` | `sprint create --org --board [--name] [--goal] [--start] [--end] [--position]` (the board is named once, on creation); `sprint edit --org --sprint [--name] [--goal] [--start] [--end] [--position]` | WM-07 |
| `POST …/sprints/{sprint}/start`, `…/complete`, `…/archive`, `…/unarchive` | `sprint start --org --sprint --start <date> --end <date>`; `sprint complete --org --sprint --move-open-to backlog\|<sprint>`; `sprint archive --org --sprint`; `sprint unarchive --org --sprint` (complete and archive answer the hub's numbers as it names them – `moved`, `to_backlog` and `left` – in their JSON object) | WM-07 |
| `GET /v1/orgs/{org}/sprints/{sprint}/health` | `sprint health --org --sprint` (in the web client the summary of the sprint's board) | WM-07 |
| `GET /v1/orgs/{org}/boards/{board}/backlog`; `GET …/backlog/tasks` | `backlog show --org --board [--sprint <sprint>\|none [--cursor] [--limit] [--all]]` (with `--sprint` one list, the web sub-page, as a paged list); `sprint add\|remove --org --sprint <sprint> --task …` are the fields route, one request per task (`--org` because a task may be named by its key) | WM-07 |
| `GET /v1/orgs/{org}/topics/{topic}/timeline` | `timeline show --org --topic [--from] [--to] [--epic <task>] [--cursor] [--limit] [--all]` (a paged list; `--all` reads every epic, the web sub-page) | WM-09 |
| `GET /v1/orgs/{org}/sprints/{sprint}/report` | `report burndown --org --sprint [--unit points\|time\|count] [--tz]`; `report burnup --org --sprint [--unit] [--tz]` | WM-12 |
| `GET /v1/orgs/{org}/boards/{board}/reports/velocity` | `report velocity --org --board [--sprints N]` | WM-12 |
| `GET /v1/orgs/{org}/topics/{topic}/reports/flow`, `…/created-resolved` | `report flow --org --topic [--from] [--to] [--tz]`; `report created-resolved --org --topic [--from] [--to] [--tz] [--bucket day\|week]` | WM-12 |
| `GET /v1/orgs/{org}/automation/rules`; `PUT …/rules/{rule}` | `automation list --org [--topic <topic>\|none] [--archived] [--cursor] [--limit] [--all]`; `automation show --org --rule` (its object carries the hub's `updated_by`, the admin whose rights the rule acts with, and that person's name as the tool answers a person); `automation create --org [--topic <topic>] --name [--description] --trigger <code> [--trigger-param K=V …] [--condition "<query>"] --action <code>[:K=V…] … [--file]` (`--topic` is sent once, as `topic_id`); `automation edit --org --rule [--name] [--description] [--trigger …] [--condition …] [--action …] [--file]`. A rule names no task: the tool refuses, as the hub does, a condition over `parent`, `epic`, `key`, `childrenOf()` or `linkedTasks()` and the action that sets the parent | WM-14 |
| `POST …/rules/{rule}/enable`, `…/disable`, `…/archive`, `…/unarchive` | `automation enable\|disable\|archive\|unarchive --org --rule` | WM-14 |
| `GET …/automation/rules/{rule}/runs`; `GET /v1/orgs/{org}/automation/runs`; `GET /v1/tasks/{task}/automation-runs` | `automation runs --org --rule <rule> [--cursor] [--limit] [--all]`; `automation runs --org --topic <topic>\|none [--cursor] [--limit] [--all]`; `automation runs --task <task> [--cursor] [--limit] [--all]`; `task history` names the rule of a change a rule made | WM-14 |
| `POST /v1/tasks/{task}/offers/{offer}/answer` | `task offer answer --task --offer --start\|--dismiss` | WM-14 |
| `PUT`, `DELETE /v1/tasks/{task}/watch` | `task watch --task`; `task unwatch --task` | WM-16a |
| `GET`, `POST /v1/tasks/{task}/watchers` | `task watchers --task [--cursor] [--limit] [--all] [--add USER]` | WM-16a |
| `POST /v1/tasks/{task}/mentions` | `task prompt --task … --mention USER`; `whiteboard add\|edit --task … --mention USER` (the tool writes the mention into the sealed text and names the person to the hub; whiteboards of a workgroup or the organization have no mentions) | WM-16a |
| `GET`, `POST /v1/tasks/{task}/worklogs`; `POST …/worklogs/{worklog}/void` | `task worklogs --task [--cursor] [--limit] [--all]`; `task log-work --task --time 2h30m [--started] [--note] [--adjust auto\|set\|leave] [--remaining <time>] [--for USER] [--replaces ID]` (`--replaces` is the edit of a log); `task worklogs --task --void ID [--remaining <time>]` | WM-16b |
| `PUT /v1/me/settings` (the new settings) | `settings set --theme system\|light\|dark`; `settings set --shortcuts on\|off`; `notifications settings [--set KIND=on\|off]` (the eight keys of `work_notifications`, `rule` among them) | WM-04; WM-23; WM-16a |

**Refusals a command opens** – the refusals of this design whose `detail` holds a part a user needs. Every command
that can meet one lifts that part into a field of its JSON object beside `hub_error` (`task bulk` answers the same
parts in its result of each task). The parts are fixed by this list; who builds and tests the lifting, and under
which field name, is rule 16 of the package list.

| Hub refusal | The part of `detail` a user needs |
|---|---|
| `409 condition_failed` | `conditions`: the failed condition codes |
| `409 transition_not_allowed` | `allowed`: the transitions that lead on |
| `409 conflict` with `detail.reason` | the reason: `workflow_change`, `transition_exists`, `board_not_scrum`, `sprints_exist`, `sprint_active` |
| `409 conflict` with `detail.version` | `version`: the stored version |
| `403 forbidden` with `detail.reason` | the reason: `subtasks_not_writable` |
| `413 quota_exceeded` with `detail.quota` | `quota`: the scope, the limit and what is used (the 500 children of a parent, the 1 000 tasks of a sprint, the watchers and work logs of a task, the own issue types of an organization, the bounds of the scopes `workflow`, `board`, `sprint`, `automation`) – as the base tool already opens the link quota of a task (`refused_link` of `src/agent_platform/tasklinks.py`, `detail.quota.scope`) |
| `400 request_invalid` with `detail.pointers` | `pointers`: where the refused field stands (for example `/sprint_id`, `/parent_id`, `/status_id`, `/where`) |
| `400 request_invalid` with `detail.reason` | the reason: `keys_not_started` (`order=key` for a topic whose keys are not started; `task list --order key`); `feature_off` (a field of a switched-off feature; the tool reads the switch first, so this reaches it only when the switch turns during a command) |

An older agent tool lifts nothing and prints `hub_refused` with `hub_error`; for the three codes its closed list
does not hold (`transition_not_allowed`, `condition_failed`, `hierarchy_invalid`) it prints `hub_refused` with
`reason: "response_invalid"` (ADR-906 §1 item 9).

**What has no route of its own** (sealed events of the organization, or ways of operating the web client):

| What a person does in the web client | Command of `agent-platform` | Package |
|---|---|---|
| save, list, show, rename, share, delete a filter (`filter.profile`) | `task filter save --org --name --query "<text>" [--shared]`; `task filter list --org`; `task filter show\|rename\|share\|delete --org --filter <filter> [--name]` | WM-10 |
| dashboards and gadgets (`dashboard.profile`) | `dashboard list --org`; `dashboard create --org --name [--shared] [--file]`; `dashboard show\|edit\|share\|delete --org --dashboard <dashboard> [--name] [--file]` (`edit --file` adds, configures, moves and removes gadgets; a gadget's figures are the commands `task search --count`, `report …`, `sprint health`) | WM-24 |
| the names of workflows, statuses, resolutions, types, boards, columns, sprints and rules (`workflow.profile` and the other sealed profiles) | written by the `create` and `edit` commands above with their `--name` options; no command of their own | the package of each object |
| edit many tasks at once | `task bulk --org --task … [--status] [--assignee] [--sprint] [--urgency] [--parent] [--points] [--label-add] [--label-remove] [--field NAME=VALUE] [--watch]` – the same list as the web bulk bar: status, assignee, sprint, urgency, parent, points, labels, a custom field, watch (no bulk route: the existing request of each change once per task, a result per task) | WM-23 |
| table columns, grouping, history and import with the new fields | `task list\|overview\|show` answer them in their rows; `task list\|overview --group-by type\|sprint\|epic\|workflow_status` (the four new values of `view_group_by`; `epic` groups by the row's `epic_id`, which the hub answers); `task view save --org --name [--view] --columns … --sort <column>[:asc\|desc] --group-by …` take every new value of the contract – the columns `key`, `type`, `parent`, `sprint`, `points`, `start`, `due`, `estimate`, `remaining`, `workflow_status`, each also as the sort column, and the four groups – and `task view apply` answers and sorts them; `task view save` with a table filter over a new field answers that the filter is not part of the view and names `task filter save`; `task history`; `task import` with the columns `type`, `parent`, `sprint`, `points`, `start`, `due`, `estimate` | WM-25 |
| a query in a session | n/a: the session tool `list_tasks` runs on the device and takes only the plain filters in IDs and codes; a query is run with `task search` by the agent of a person, also the hosted orchestrator's `run` (ADR-906 §6 item 6a, ADR-820, ADR-538) | – |
| keyboard shortcuts, the command palette, drag and drop | n/a: ways of operating the web client; every action they reach has its command above | – |
