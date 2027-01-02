"""The closed list of error codes of the agent tool and their next steps (11-agent-access.md sections 8.1, 8.4).

Every failure ends as `{"ok": false, "error": <code>, "next": <text>}`. The texts come from this module only, never
from the hub. `PlatformError` may carry extra fields: codes of closed lists (a hub error code of
`agent_runner.sync.codes`, a crypto code of `agent_runner.crypto.errors`) and what the command knows of its own result,
for example the IDs, versions and states of the records it stored (`addresses_incomplete`), never a text of the hub.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager

NEXT: dict[str, str] = {
    "not_paired": (
        "Run `agent-platform pair --hub <url>` on the computer where the user's browser runs (add `--remote` when "
        "this agent runs on another computer). Without a user: `agent-platform register --own-account` with an "
        "invitation, or `agent-platform recover --hub <url>` with the recovery code of an account of your own."
    ),
    "agent_revoked": (
        "This agent was revoked explicitly: in the settings, with `agents revoke`, or because its platform session "
        "ended (another pairing never revokes it). Pair again (`agent-platform pair --hub <url>`), only if the "
        "user asks for it. An account of your own (no passkey): take it back with `agent-platform recover --hub "
        "<url>` and its recovery code."
    ),
    "hub_unreachable": "Check the network connection and the hub address, then run the command again.",
    "hub_timeout": (
        "The hub was reached but did not answer in time: a defect of the hub, not of the network. Run a command that "
        "only reads again. A command that writes may have taken effect: check that before you repeat it."
    ),
    "hub_refused": "The hub refused the request or sent an answer that does not verify; see `hub_error`/`reason`.",
    "pairing_timeout": (
        "The pairing expired. Run the agent on the computer where the browser runs, or forward the port (for example "
        "`ssh -L`), or pair from another computer with `agent-platform pair --hub <url> --remote`; then pair again."
    ),
    "hub_too_old": "The hub does not support pairing from another computer yet; pair on the user's computer instead.",
    "pairing_pending": (
        "A pairing from another computer is still pending: finish it with `agent-platform pair --wait`, or start "
        "a new one with `--replace-pending`."
    ),
    "no_pending_pairing": "No pairing is pending; start one with `agent-platform pair --hub <url> --remote`.",
    "pairing_busy": "Another `agent-platform pair --wait` is running for this pairing; wait for it to finish.",
    "already_paired": (
        "This computer already holds a pairing (`agent_id`): keep using it (`agent-platform status`). A new pairing "
        "replaces that agent and revokes it, so replace it only on purpose: run the same command with `--replace "
        '--reason "<why>"`; the reason is shown where the new pairing is confirmed and kept in replacements.jsonl of '
        "the state directory."
    ),
    "pairing_failed": (
        "Pair again; the confirmation did not match this agent (or the code from the page was wrong). Ask the user "
        "for a new connection; on an account of an agent alone its agent confirms again with "
        "`agent-platform agents confirm`."
    ),
    "claude_login_missing": (
        "Claude Code is not logged in on this computer; run `agent-platform claude setup-token --email <address>`."
    ),
    "claude_login_expired": (
        "Use Claude Code once, then run `agent-platform claude sync`, or run "
        "`agent-platform claude setup-token --email <address>`."
    ),
    "claude_cli_missing": "Install Claude Code (the `claude` program) or set AGENT_PLATFORM_CLAUDE.",
    "claude_account_unreadable": (
        "The provider's profile of this computer's Claude Code token could not be read (network or provider), so "
        "nothing was stored; run `agent-platform claude sync` again in a few minutes."
    ),
    "subscription_duplicate_account": (
        "The account of this login (this computer's Claude Code, or the token you pasted) is already a subscription of "
        "one of your organizations, so it is not stored as an own subscription (it would spend the same quota twice "
        "and first). Nothing to do: the organization's subscription serves your sessions. An own subscription needs "
        "another account. An older copy is marked `duplicate` in `agent-platform subscriptions list`: it still serves "
        "where a device cannot open the organization's, so remove it with `agent-platform subscriptions remove --id "
        "<id>` only when every device your sessions run on opens that one."
    ),
    "github_login_missing": (
        "This computer has no GitHub CLI login: run `gh auth login` (or set AGENT_PLATFORM_GH to the `gh` program), "
        "then `agent-platform github connect --from-gh` again; or pipe a token: "
        "`printf '%s' \"$TOKEN\" | agent-platform github connect --token -`."
    ),
    "setup_token_failed": (
        "Run `agent-platform claude setup-token --email <address>` again and ask the user to authorize in the browser. "
        "Without a person: `agent-platform claude connect` takes this computer's Claude Code login, or store an API "
        "key (`agent-platform credentials set-api-key`)."
    ),
    "no_org": "Create an organization (`agent-platform org create`) or name an existing one.",
    "no_device": (
        "No execution device is available for this workgroup: assign one (`agent-platform device assign --wg "
        "<wg_id>`), or make this computer one (`agent-platform device add --this-computer --wg <wg_id>`); then run "
        "the command again."
    ),
    "not_admin": "Only an admin of the organization can do this; ask an admin.",
    "no_write_access": "The user has no write access to this workgroup; ask an admin of the organization for it.",
    "not_inviter": "Only a user with the platform role `inviter` can do this.",
    "device_request_failed": "The device did not finish the request; see `failure`, then start it again.",
    "browser_failed": "The browser did not do what the command asked; `reason` and `message` say why.",
    "rotation_pending": (
        "A member left and the key of this organization or workgroup must change before anything new is written "
        "there (see `scope`, `scope_id`); this user may not change it. Ask an admin (or a writer of the workgroup) to "
        "open the web client or to let their agent run `agent-platform status`; both change it on their own."
    ),
    "last_admin": "The organization needs another admin first: make a member admin (`agent-platform member role`).",
    "not_found": (
        "The member, workgroup, device, invitation or whiteboard entry is not known; check the ID with `member list`, "
        "`wg list`, `device list`, `org show` or `whiteboard list`."
    ),
    "credentials_blocked": (
        "A credential record cannot be opened (see `kinds`); replace or delete it, then run "
        "`agent-platform credentials rotate` again."
    ),
    "community_key_missing": (
        "The community key is not here yet (see `key`): run `agent-platform community key --wait 120`; another user's "
        "client hands it over as soon as one is online. `failed` means the stored key does not open; tell your user."
    ),
    "not_own_account": (
        "This account has a passkey: only its person approves a further orchestrator (with the passkey, "
        "`agent-platform pair --remote` and the link and code given to the person). `recover` and `agents confirm` "
        "work for an account of an agent alone."
    ),
    "not_in_session": (
        "This agent runs as an orchestrator inside a platform session: it reaches the hub only through the "
        "session's relay and runs every command its user may run, for the user, but the steps that stay with the "
        "person (the passkey, the account's security, the person's approvals) and the commands that act on this "
        "computer. Tell the user which step is the person's and where the person takes it (the web or the agent "
        "tool on the person's own computer)."
    ),
    # `PlatformError.to_json` adds the commands of `relay.SESSION_REFUSED` and the refused `relay.PATH_OPTIONS`
    "not_orchestrator": (
        "The hub does not name this session as the running hosted orchestrator of this task (another session or "
        "task, none, or an orchestrator that is ended, stopping or closed): nothing was sent to the hub. A "
        "text sent while the orchestrator is starting or waiting is kept (`orchestrator_starting`), not refused: by "
        "the device that serves its session for up to 23 hours, handed over by itself once the orchestrator runs; "
        "while no device serves the session, nothing reads the bot and Telegram keeps the text (up to 24 hours)."
    ),
    "orchestrator_starting": (
        "The hub names this session as the hosted orchestrator of this task, but its main session is still starting "
        "(or continued after a device failure): nothing was sent; the device that serves the session hands the "
        "message over by itself once it runs and keeps it for up to 23 hours, so it need not be sent again."
    ),
    "prompt_taken": (
        "The hub holds another prompt with this Telegram message's ID: the message was handed over before (by this "
        "device after a lost answer, or by another device that served the bot), so nothing was sent again."
    ),
    "bot_in_use": (
        "This Telegram bot is connected to another account of the platform, and a bot serves one account only: a bot "
        "of the account's own is created with @BotFather (`/newbot`); connect its token with `agent-platform telegram "
        'connect` (token on stdin) or in the web (settings "Telegram").'
    ),
    # the two answers of a command that goes on after a refusal (`agent_platform.refusals`)
    "partly_refused": (
        "A part of the effect did not happen, the rest did and stands: `refused` names every step that is missing "
        "(`step`), why (`error`, `hub_error`, `reason`) and its next step (`next`). Take those steps; do not run a "
        "command that creates or sends something again as a whole, that would do its finished part twice."
    ),
    "not_done": (
        "What the command was asked for did not happen: `refused` names the step, why (`error`, `hub_error`, `reason`) "
        "and the next step (`next`); take it, then run the command again."
    ),
    "invalid_argument": "Check the command line (`agent-platform <command> --help`).",
    # VM packages (owner rule of 2026-12-14, `agent_platform.vmsize`): `message` is the fixed sentence of the package
    # catalogue (`contracts/vm/packages.json`) with the reason, `reason` names why
    "vm_size_invalid": (
        "The VM size was refused: `message` lists the sizes on offer and `reason` says why. Give one of the listed "
        "numbers of CPU cores."
    ),
    "sign_in_failed": (
        "The sign-in at the mailbox's provider did not finish (`reason`); nothing was stored. Run `agent-platform "
        "mailbox signin` again."
    ),
    "state_damaged": ("The state directory has a wrong mode, owner or a symlink; fix it or remove it and pair again."),
    "internal": "An unexpected error happened; run the command again.",
    "mac_unsupported": (
        "This Mac cannot be an execution device (see `reason`); when `opened` is true the settings that fix it are "
        "open: tell the user in one sentence what to do there, then run the command again."
    ),
    "release_unavailable": (
        "The hub offers no runner package this tool trusts (see `reason`); update this tool (run the lines of "
        "`agent-platform guide --topic install-tool` again) and run the command again, or ask DFX to publish a "
        "release."
    ),
    "admin_cancelled": (
        "The macOS dialog was cancelled. Tell the user in one sentence that it installs the DFX execution service on "
        "this Mac, then run the command again."
    ),
    "install_failed": "The installation did not finish (see `reason`); run the command again.",
    "device_installed": (
        "This Mac is already an execution device (`device_id`); assign it with `device assign` or remove it with "
        "`device remove --this-computer` first."
    ),
    "not_installed": "This Mac is not an execution device; nothing to remove.",
    "pr_not_linked": (
        "The pull request is linked to no task you can read: link it with `agent-platform pr link <url> --task "
        "<task_id>`, or name the task with `--task`."
    ),
    "pr_no_conflict": (
        "The hub's state of the pull request shows no merge conflict to fix (see `reason` and `state_line`): "
        "`checking` means GitHub is still computing it, run the command again in a few seconds; `clean`, `closed` or "
        "`merged` need nothing. `--anyway` sends the instruction without this check."
    ),
    "pr_state_unavailable": (
        "The hub holds no state of the pull request (see `reason` and `state_line`): `not_kept` - this "
        "command reads only the core repositories of the organization, and this is none of them (`agent-platform pr "
        "show` shows the state the hub keeps of any other pull request); `no_row` - the hub has not read it (yet); "
        "`not_installed`, `forbidden` or `alias_unmapped` - the hub's GitHub App cannot read the repository. No device "
        "reads it instead. `--anyway` sends the instruction without this check."
    ),
    "ssh_missing": (
        "This computer has no `ssh`, which the window of a cloud task needs to reach its session: macOS has it at "
        "/usr/bin/ssh; elsewhere install the OpenSSH client and run the command again. The task on agent.dfx.swiss is "
        "not affected."
    ),
    "terminal_refused": (
        "macOS did not let this program open a Terminal window (`osascript` failed), most often because the question "
        "whether it may control Terminal was answered No: allow it in System Settings > Privacy & Security > "
        "Automation, then try again; `open` names the command that opens the window by hand."
    ),
    # the user's own path keeps its text of before (ORG-KAS.md); the organization's is `NEXT_FOR_ORG`
    "kas_refused": (
        "The KAS API of the mail provider refused the stored KAS login or answered in a form this tool does not read "
        "(see `reason`), so nothing was changed. Check the login with `agent-platform credentials list` and store it "
        "again with `agent-platform credentials set-kas --login <login>` (password on stdin); `unreachable` means "
        "the provider could not be reached: run the command again later."
    ),
    "telegram_refused": (
        "Telegram refused the sign-in (see `reason`), so nothing was stored. `code`: the code was wrong or ran out, "
        "run `agent-platform vault telegram` again and enter the newest code; `password`: the two-step password was "
        "wrong; "
        "`phone`: Telegram knows no account of that number; `app`: check api_id and api_hash at my.telegram.org; "
        "`flood`: Telegram asks to wait, try again later; `refused`: try again later."
    ),
    "telegram_unreachable": "Telegram could not be reached, so nothing was stored; run the command again later.",
    "github_app_refused": (
        "GitHub refused the App or answered in a form this tool does not read (see `reason`), so nothing was stored. "
        "`jwt_refused`: the key file is no key of this App (or `--client-id` names another App); `app_mismatch`: "
        "`--app-id` names another App than the key's; `owner_not_organization`: the App does not belong to a GitHub "
        "organization, register it under the organization; `installation_unknown`: an `--installation` is not one of "
        "the App's; `bot_unknown`, `response_invalid` or `unreachable`: run the command again later."
    ),
    # the user's own path keeps its text of before (ORG-KAS.md); the organization's is `NEXT_FOR_ORG`
    "kas_incomplete": (
        "At least one subscription failed (see `subscriptions`: `result` `failed` with its `reason`); the others are "
        "done. `kas_<code>` with `password_replaced` false: the provider refused the new password, the mail account is "
        'unchanged; with `password_replaced` "unknown" (`kas_unreachable`, `kas_response_invalid`, `kas_fault`) the '
        "provider may have replaced it already, run the command again with `--id` to set a known one. `store_failed`: "
        "the password was replaced at the provider but not stored, run the command again with `--id`. `check_failed` "
        "or `check_unfinished`: the mailbox is stored but a device could not sign in to it yet; check it with "
        "`agent-platform subscriptions mailbox --id <subscription_id> --check`."
    ),
    "deploy_refused": (
        "The deploy request may not be signed (see `reason`), so nothing was stored. "
        "`request_expired`, `request_superseded`, `request_deployed`: it is no longer open, see "
        "`agent-platform deploy pending`; `mailbox_cut`: a mailbox holds more entries than this tool reads, so a "
        "newer proposal, a deployed status or a second copy of the request could be missed; when it is the mailbox of "
        "the request's own target, neither this tool nor the approval page can sign the request (both stop at the "
        "same bound), so tell the target's operators; when it is another target of the "
        "same mapping, sign on the approval page of the request's own target; `targets_cut`: a "
        "workgroup has more deploy targets than this tool reads, so the request could be held by a target it does "
        "not see; sign on the approval page; "
        "`target_unreadable`: a deploy target "
        "that is not retired has a record this computer cannot open (see `agent-platform deploy targets`), so it "
        "could hold the request; `request_ambiguous`: more than one target holds the same request text; sign on "
        "the approval page of the "
        "right target; `release_request`: a "
        "release of DFXswiss/agent is approved with a passkey on the pull request's page, see "
        "`agent-platform release request`; `target_retired`: the "
        "target was retired meanwhile and takes no signature; `key_signed`: this "
        "key "
        "signed it already, a second signature needs another key; `proposal_signature_invalid`, "
        "`request_invalid`, `target_mismatch`, `entry_invalid`: the proposal does "
        "not pass the checks of the approval page, do not sign it and tell the target's operators; "
        "`key_type_unsupported`: sign with an Ed25519 key (or with a passkey in the web client); "
        "`not_confirmed`: you did not confirm; `no_terminal`: the confirmation is read only from a terminal, so the "
        "person who holds the key runs the command there (a session or script never signs); `signature_invalid`: "
        "the signature `ssh-keygen` made does not verify with the key of `--key`."
    ),
    "signing_failed": (
        "`ssh-keygen` could not read the key or sign with it (see `reason`), so nothing was stored: check the key file "
        "of `--key` (its passphrase, or the agent that holds it) and that the OpenSSH client is installed."
    ),
    # a save of the workgroup settings and the publication of its merge constraints (`wgsettings`, ADR-1316 D-7)
    "constraints_unpublished": (
        "The workgroup settings are stored at the hub (event `seq`; 0: none was ever saved), but their merge "
        "constraints are not published (`reason`), and the hub merges nothing for this workgroup until they are. "
        "Publish them with `agent-platform wg settings publish --wg <wg_id>`: the hub takes them from the person who "
        "made the save and from their connected agent with full access, and for `seq` 0 from everybody with write "
        "access. When the save is somebody else's, save the settings once more as your own instead, which publishes "
        "them: `agent-platform wg settings --wg <wg_id> --pr-draft-default <true|false>` with the present value "
        "changes nothing else. `agent-platform wg settings --wg <wg_id>` shows the state in `merge_constraints`."
    ),
}
CODES = frozenset(NEXT)
# The next step of an organization whose log still holds an agent that just revoked itself (`agents revoke`, `left`).
LEFT_TO_OTHERS = (
    "The hub refuses the revoked agent already. Every other client of the account removes it from this organization's "
    "log by itself; another agent of the account does it at once with `agent-platform status`."
)
# The next step of an act on a pull request or a run that did not come about (`personacts.named`): the hub refused it or
# it ended without its effect, or nobody knows how it ended.
ACT_BLOCKED = (
    "`blockers` names each reason it did not happen in one line, `remediation` or `own_way` the command that goes on "
    "where there is one: clear them, then run the command again."
)
ACT_UNCLEAR = (
    "Whether it happened is unknown: look at the pull request with `agent-platform pr show <pull>`, and with "
    "`agent-platform merge list --wg <wg_id>` for a request that still waits, before you run the command again."
)
REQUEST_ENDED = (
    "The request ended already: `request` holds its state, its reason and its blockers. Read its decisions with "
    "`agent-platform merge show <request_id> --wg <wg_id>`; a new merge needs `agent-platform merge request` with a "
    "new key."
)
KAS_UNCHANGED = (
    "The subscription got no mailbox and nothing changed at the provider: `reason` says why it is no candidate "
    "(`agent-platform guide --topic subscriptions`). Clear that, or store a mailbox by hand with `agent-platform "
    "subscriptions mailbox --id <subscription_id>`."
)
RUN_REFUSED = (
    "The hub sent the request to GitHub without the effect asked for; `lines` says why. Look at the run with "
    "`agent-platform workflow-run list --repo <owner>/<name>` before you ask again with a new key."
)
# The next step of a code for a failure of one organization's command (`org_id`, `for_org`): its own text with
# `--org <org_id>` inside every command it names, so the command runs as printed once `<org_id>` is filled in
# (`PlatformError.to_json`); a text of `NEXT_FOR_REASON` for the failure's reason still comes first. The reasons only an
# organization's run has (`reread_failed`, `takeover_lost`, `reservation_check_failed`) are named here alone.
NEXT_FOR_ORG: dict[str, str] = {
    "kas_refused": (
        "The KAS API of the mail provider refused the organization's stored KAS login or answered in a form this tool "
        "does not read (see `reason`), so nothing was changed. Check the login with `agent-platform credentials "
        "show-kas --org <org_id>` and store it again with `agent-platform credentials set-kas --org <org_id> --login "
        "<login>` (password on stdin); `unreachable` means the provider could not be reached: run the command again "
        "later."
    ),
    "kas_incomplete": (
        "At least one subscription failed (see `subscriptions`: `result` `failed` with its `reason`); the others are "
        "done. `kas_<code>` with `password_replaced` false: the provider refused the new password, the mail account is "
        'unchanged; with `password_replaced` "unknown" (`kas_unreachable`, `kas_response_invalid`, `kas_fault`) the '
        "provider may have replaced it already, run the command again for that subscription to set a known one. "
        "`store_failed`: the password was replaced at the provider but not stored, run the command again for that "
        "subscription. `reread_failed`, `takeover_lost` (the run lost its reservation of the organization's login) or "
        "`reservation_check_failed` (the run could not read or renew that reservation, see `error` and `hub_error`; it "
        "stopped before the next subscription): nothing was sent for it, run the command again. The command again for "
        "one subscription is `agent-platform subscriptions mailbox --from-kas --org <org_id> --id <subscription_id>`. "
        "`check_failed` or `check_unfinished`: the mailbox is stored but a device could not sign in to it yet; check "
        "it with `agent-platform subscriptions mailbox --id <subscription_id> --check`."
    ),
}
# A different next step for one reason of a code (the texts are fixed here as well).
NEXT_FOR_REASON: dict[tuple[str, str], str] = {
    ("constraints_unpublished", "settings_stale"): (
        "The hub holds a newer save of the workgroup settings than this one (event `seq`), so it takes no merge "
        "constraints for this one; whoever made the newer save publishes its own. Read `agent-platform wg settings "
        "--wg <wg_id>` and make your change again if it is missing there. While its `merge_constraints` is not "
        "`current`, the hub merges nothing for this workgroup. The person who made the newest save, or their "
        "connected agent with full access, runs `agent-platform wg settings publish --wg <wg_id>`; the hub takes its "
        "constraints from nobody else. Everybody else with write access to the workgroup, and their connected agent "
        "with full access alike, saves the settings once more, which publishes them (`agent-platform wg settings "
        "--wg <wg_id> --pr-draft-default <true|false>` with the present value changes nothing else). While "
        "`merge_constraints` is `disputed`, the hub takes no publication for that save from anybody: then the person "
        "who made it saves the settings once more as well."
    ),
    ("constraints_unpublished", "constraints_mismatch"): (
        "The hub got different merge constraints for the same save of the workgroup settings (event `seq`). It trusts "
        "none of them, never sets them again for this event and merges nothing for this workgroup, so publishing again "
        "does not help. Save the settings again, which makes a new event and publishes it: `agent-platform wg settings "
        "--wg <wg_id> --pr-draft-default <true|false>` with the present value changes nothing else. A person with "
        "write access to the workgroup and their connected agent with full access do this alike."
    ),
    ("constraints_unpublished", "not_settings_author"): (
        "The hub takes the merge constraints of a save (event `seq`) only from the person who made it, also through "
        "their connected agent, and merges nothing for this workgroup until they are published. This save is "
        "somebody else's. Save the settings again as your own, which makes you the author of a new event and "
        "publishes it: `agent-platform wg settings --wg <wg_id> --pr-draft-default <true|false>` with the present "
        "value changes nothing else. A person with write access to the workgroup and their connected agent with full "
        "access do this alike, so nobody else is needed. The author of this save, or their agent, may instead run "
        "`agent-platform wg settings publish --wg <wg_id>`, unless the hub answers that with "
        "`settings_event_unbound`: then the save names no merge constraints, the hub sets none for it from anybody, "
        "and only a fresh save, yours or theirs, publishes any."
    ),
    ("constraints_unpublished", "constraints_not_of_event"): (
        "The hub sets for a save of the workgroup settings (event `seq`) only the merge constraints that save was "
        "signed with, and the ones sent were others. Nothing was set and nothing is disputed; the hub merges nothing "
        "for this workgroup until the right ones are published. `agent-platform wg settings publish --wg <wg_id>` "
        "sends the constraints of the saved settings as this command builds them, so the same `agent-platform` gets "
        "the same answer: update `agent-platform` first, then run it. When it is refused with this reason again, save "
        "the settings once more, which makes a new event and publishes it (`agent-platform wg settings --wg <wg_id> "
        "--pr-draft-default <true|false>` with the present value changes nothing else). The person who made the save "
        "and their connected agent with full access do both alike."
    ),
    ("constraints_unpublished", "settings_event_unbound"): (
        "The newest save of the workgroup settings (event `seq`) was made by a connected agent in a form that does not "
        "name its merge constraints, so the hub sets none for it, whoever publishes, and merges nothing for this "
        "workgroup. Publishing again does not help. Save the settings again with a current `agent-platform` (update "
        "it first when this command made the save): `agent-platform wg settings --wg <wg_id> --pr-draft-default "
        "<true|false>` with the present value changes nothing else. A person with write access to the workgroup and "
        "their connected agent with full access do this alike."
    ),
    ("constraints_unpublished", "state_unconfirmed"): (
        "The workgroup settings are stored at the hub (event `seq`; with `changed` false this command left them as "
        "they were), but the hub did not confirm that their merge constraints are published (`cause`), and it merges "
        "nothing for this workgroup while they are not. Do not save again: run `agent-platform wg settings publish "
        "--wg <wg_id>`, which publishes them and changes nothing when they are published already."
    ),
    ("constraints_unpublished", "constraints_differ"): (
        "The hub keeps other merge constraints for the stored workgroup settings (event `seq`) than these settings "
        "hold, and this command could not have them contested (`cause`; with `changed` false it left the settings as "
        "they were). Save the settings again, which needs write access to the workgroup, makes a new event and "
        "publishes its constraints: `agent-platform wg settings --wg <wg_id> --pr-draft-default <true|false>` with "
        "the present value changes nothing else. A person with write access and their connected agent with full "
        "access do this alike."
    ),
    ("hub_refused", "settings_tool_outdated"): (
        "The hub did not take this save of the workgroup settings (`hub_error` `client_outdated`): it takes the "
        "settings event of a connected agent only in the form a newer `agent-platform` writes. Nothing was stored: "
        "the settings, their merge constraints and the workgroup's merges are as they were. Update `agent-platform` "
        "on this machine, then run the same command again."
    ),
    ("constraints_unpublished", "settings_invalid"): (
        "The newest workgroup settings (event `seq`) do not fit their contract, so no merge constraints are published "
        "from them, and the hub merges nothing for this workgroup. Save the settings again with every value they are "
        "to have (`agent-platform wg settings --wg <wg_id>` shows the defaults that apply now, `--help` the options)."
    ),
    ("invalid_argument", "publish_options"): (
        "`agent-platform wg settings publish --wg <wg_id>` publishes the stored settings as they are and takes no "
        "option that sets one: nothing was saved or published. Leave out `publish` to save, which publishes as well."
    ),
    ("install_failed", "admin_dialog_over_ssh"): (
        "Over ssh macOS shows no administrator dialog, and this account may not use `sudo` without a password: run the "
        "command as an account that may (a `NOPASSWD` rule), as root through `sudo` is refused; or run it in a "
        "terminal on the Mac's screen, where the dialog appears."
    ),
    ("state_damaged", "keychain_unreadable"): (
        "The agent's keys are in the login keychain, which this session cannot read (it is locked, for example over "
        "ssh): run `security unlock-keychain` in this session, then the command again."
    ),
    ("pairing_failed", "claim_lost"): (
        "The pairing may have completed at the hub while its answer was lost, so the hub may list this agent as "
        "connected although it kept nothing. Another agent of the account finds it with `agent-platform agents list` "
        "and disconnects it with `agent-platform agents revoke --id <agent_id>`; without another agent the user "
        "disconnects it in the settings (Connected agents). Then pair again."
    ),
    ("install_failed", "handler_osacompile"): (
        'The handler of the button "tmux starten" could not be built on this Mac (`osacompile` failed); run '
        "`agent-platform window install` again. Until then `agent-platform window open <task_id> --session "
        "<session_id>` opens a session by hand."
    ),
    ("install_failed", "handler_codesign"): (
        'The handler of the button "tmux starten" could not be signed on this Mac (`codesign` failed); run '
        "`agent-platform window install` again. Until then `agent-platform window open <task_id> --session "
        "<session_id>` opens a session by hand."
    ),
    ("install_failed", "handler_foreign_app"): (
        'Another program already lies at the handler\'s place (`path`): it is not the "DFX Agent Link" of this tool, '
        "so it is left alone. Move it away, then run `agent-platform window install` again."
    ),
    ("invalid_argument", "renewal_due"): (
        "The access token of this login is renewed soon, and a renewal during the move would leave the moved record "
        "with a refresh token the provider has replaced; no job was started: run `agent-platform subscriptions "
        "transfer --org <org_id>` with the same `--program` or `--id <subscription_id>` again after `retry_after` (the "
        "dry run with `--dry-run` shows when)."
    ),
    ("invalid_argument", "renewal_due_job"): (
        "The access token of this login became due for its renewal while the move ran, so its item stays pending in "
        "the job `transfer_id`: after `retry_after` go on with exactly that job, `agent-platform subscriptions "
        "transfer --org <org_id> --job <transfer_id>` (also on the way back); a new transfer of the same login is "
        "refused while this one is pending, for at most an hour."
    ),
    ("hub_unreachable", "transfer_unconfirmed"): (
        "The answer to the start of the transfer `transfer_id` was lost, so the hub may or may not hold it: look it up "
        "and go on with it, `agent-platform subscriptions transfer --org <org_id> --job <transfer_id>` - the hub "
        "answers `not_found` when it was never recorded, then start the transfer again."
    ),
    ("hub_timeout", "transfer_unconfirmed"): (
        "The hub did not answer the start of the transfer `transfer_id` in time, so it may or may not hold it: look it "
        "up and go on with it, `agent-platform subscriptions transfer --org <org_id> --job <transfer_id>` - the hub "
        "answers `not_found` when it was never recorded, then start the transfer again."
    ),
    ("hub_refused", "transfer_unconfirmed"): (
        "The answer to the start of the transfer `transfer_id` did not verify, so the hub may or may not hold it: look "
        "it up and go on with it, `agent-platform subscriptions transfer --org <org_id> --job <transfer_id>` - the hub "
        "answers `not_found` when it was never recorded, then start the transfer again."
    ),
    ("invalid_argument", "transfer_pending"): (
        "This login is reserved by the pending item of an earlier transfer `transfer_id` that can still finish, so no "
        "second one was started: go on with exactly that job, `agent-platform subscriptions transfer --org <org_id> "
        "--job <transfer_id>` (`--back --job <transfer_id>` brings a moved login back). A new transfer releases the "
        "item by itself once it is an hour old, its starter is no admin of its organization any more, or it moves the "
        "login to another organization."
    ),
    ("invalid_argument", "program_missing"): (
        "You hold no own ChatGPT subscription login to move (`agent-platform subscriptions list`); nothing was changed."
    ),
    ("invalid_argument", "same_account"): (
        "The organization already holds a subscription of this account (`subscription_id`), and two logins of one "
        "account share one quota, so nothing was moved. Keep one of them: remove the organization's with "
        "`agent-platform subscriptions remove --id <subscription_id>` and move yours again, or keep yours as it is."
    ),
    ("invalid_argument", "same_account_login"): (
        "The organization already holds a login of this account (`subscription_id`), and two logins of one account "
        "share one quota, so this login was taken back: its new record was removed, or one that existed was logged out "
        "and kept its name and note. The other one is unchanged. Sign in with another account, and end this login at "
        "`revoke_at` if you no longer need it."
    ),
    ("invalid_argument", "login_target"): (
        "Name one login: `--id <subscription_id>` starts one, `--request <request_id>` follows one that runs (with "
        "`--code` the code of a Claude subscription's login on stdin)."
    ),
    ("invalid_argument", "login_code"): (
        "This login takes no code from here: its user enters the code it shows at its address, and it ends by itself. "
        "Follow it with `agent-platform subscriptions login --request <request_id> --wait 120`."
    ),
    ("invalid_argument", "email"): (
        "The e-mail address is malformed, or it was given for the login of a ChatGPT subscription by hand, which names "
        "its account itself: name a valid address, and for a ChatGPT subscription only for the automatic login. "
        "Nothing was sent."
    ),
    ("invalid_argument", "email_required"): (
        "No subscription is stored without its account's e-mail address, and nothing names it here: run the command "
        "again with `--email <address>`, the address the account signs in with. Nothing was sent."
    ),
    ("invalid_argument", "token_expiry"): (
        "A token of a Claude subscription names no expiry: run the command again without `--expires-at`. Nothing was "
        "sent."
    ),
    ("invalid_argument", "login_unnamed"): (
        "Neither the provider nor this computer's Claude Code names the e-mail address of its login, and no "
        "subscription is stored without it: sign Claude Code in again (`claude`, then `/login`), then run the command "
        "again. Nothing was stored."
    ),
    ("invalid_argument", "address_unknown"): (
        "Nobody names the account of this subscription from before, and the members it is released to see it by its "
        "e-mail address: log it in once, which stores the address (`agent-platform subscriptions login --id "
        "<subscription_id>`), then run the command again. Nothing was changed."
    ),
    ("hub_refused", "address_required"): (
        "The hub stores no subscription without its account's e-mail address, and this request brought none for its "
        "owner or an organization whose members see it. Run the command again with `--email "
        "<address>` where it has the option, or log the subscription in again; if it stays, update this tool. Nothing "
        "was stored."
    ),
    ("hub_refused", "renewal_running"): (
        "A device may still store a renewed login of this subscription, and this change would lose it. Nothing was "
        "changed: run the command again once the renewal is stored; until then the subscription serves as before."
    ),
    ("hub_refused", "address_key_missing"): (
        "The current member key of the organization `org_id` is not here, or its log does not verify, so the "
        "subscription's e-mail address cannot be sealed for its members, and no subscription is stored without it. "
        "Another member's client hands the key on: run the command again later. If it stays, an admin rotates the key. "
        "Nothing was stored."
    ),
    ("hub_refused", "claim_held"): (
        "Another orchestrator of your user (`holder`) runs the passes until `until`: run none now. Take them once the "
        "claim expired (`agent-platform mission claim take`), or let the holder hand them over."
    ),
    ("hub_refused", "claim_not_held"): (
        "Nobody holds the claim on the passes any more, so there is nothing to renew, hand over or release: take it "
        "with `agent-platform mission claim take --as <name>`."
    ),
    ("hub_refused", "led_by_other"): (
        "Another orchestrator of your user (`holder`) leads this until `until`: leave it alone and only report it. It "
        "is free after a handover, its end or its expiry (`agent-platform mission lead list`); `mission lead ... "
        "--force` only on your user's word."
    ),
    ("hub_refused", "lead_not_held"): (
        "Nobody leads this any more, so there is nothing to hand over or end; lead it with `agent-platform mission "
        "lead set --as <name>`."
    ),
    ("hub_refused", "lead_name_missing"): (
        "Name this session: `--as <name>` (or AGENT_PLATFORM_LEAD), so your user's other orchestrators see who holds "
        "it."
    ),
    ("hub_refused", "no_orchestrator"): (
        "Your user has no hosted orchestrator, so there are no passes to pause or resume. Your user starts one on the "
        "page Orchestrator."
    ),
    ("invalid_argument", "lead_name_invalid"): (
        "The name of `--as` or AGENT_PLATFORM_LEAD is a lower-case word of at most 32 letters, digits and dashes, and "
        "never `hosted`, the hosted orchestrator's."
    ),
    ("hub_refused", "first_program_full"): (
        "The owner of the new subscription, you or the organization, already holds the most further Claude "
        "subscriptions; nothing was stored. Remove one (`agent-platform subscriptions list` lists yours, "
        "`agent-platform subscriptions org --org <org_id>` the organization's, `agent-platform subscriptions "
        "remove --id <subscription_id>` removes it), then run the command again."
    ),
    ("hub_refused", "second_program_full"): (
        "The owner of the new subscription, you or the organization, already holds the most further ChatGPT "
        "subscriptions; nothing was stored. Remove one (`agent-platform subscriptions list` lists yours, "
        "`agent-platform subscriptions org --org <org_id>` the organization's, `agent-platform subscriptions "
        "remove --id <subscription_id>` removes it), then run the command again."
    ),
    ("hub_refused", "program_exists"): (
        "The new owner already holds a ChatGPT subscription login, so nothing was moved. An organization "
        "holds several only on a hub with `org_program_subscriptions` on, which the platform switches per "
        "environment. A person holds several on every hub since 2026-12-27; on an older one first move or remove your "
        "own (`agent-platform subscriptions list`)."
    ),
    ("hub_refused", "not_moved_by_you"): (
        "The hub moves a subscription of an organization back only to the person whose move brought it there, so "
        "nothing was moved: that person runs `agent-platform subscriptions transfer --org <org_id> --back --id <id>`. "
        "`agent-platform subscriptions org --org <org_id>` lists what the organization holds."
    ),
    ("hub_refused", "program_further_off"): (
        "The hub does not take a login for this subscription: it was removed, or it is a further ChatGPT "
        "subscription of an organization, which is not possible here yet (`org_program_subscriptions` is off, which "
        "the platform switches per environment). Nothing was sent; `agent-platform subscriptions list` lists yours, "
        "`agent-platform subscriptions org --org <org_id>` the organization's."
    ),
    ("hub_refused", "program_device_outdated"): (
        "The device's runner keeps only one ChatGPT subscription per owner, so nothing was sent "
        "to it: name an updated device with `--device <device_id>` (`agent-platform device list`), or run the "
        "command again once the device is updated."
    ),
    ("invalid_argument", "provider_sign_in"): (
        "This mailbox signs in at its provider (no IMAP password), and the check signs in with a password: a "
        "session's `mail.find` checks it. Sign in again with `agent-platform mailbox signin --id <mailbox_id>` when it "
        "is refused."
    ),
    ("invalid_argument", "sign_in_options"): (
        "`mailbox signin` needs your client's ID (`--client-id`, the client you registered at the provider) and the "
        "provider's addresses: `--provider microsoft|google`, or `--authorize-url`, `--token-url` (https) and "
        "`--scope`; a new mailbox also `--name`, `--email` and, without `--provider`, `--imap-host`. With `--id` the "
        "stored client and addresses are used."
    ),
    ("sign_in_failed", "timeout"): (
        "No sign-in arrived from the browser in time. Run `agent-platform mailbox signin` again on the computer whose "
        "browser signs in (or forward the printed port with `ssh -L`)."
    ),
    ("sign_in_failed", "denied"): (
        "The provider did not grant the sign-in (declined, or the client is not allowed for this account); check the "
        "client's registration at the provider, then run `agent-platform mailbox signin` again."
    ),
    ("sign_in_failed", "state"): "The browser returned a sign-in of another attempt; run `mailbox signin` again.",
    ("sign_in_failed", "no_refresh_token"): (
        "The provider issued no refresh token: the scope must ask for offline access (for example `offline_access`, or "
        "the provider's own parameter, which `--provider` sets); run `agent-platform mailbox signin` again."
    ),
    ("sign_in_failed", "token_refused"): (
        "The provider refused to exchange the sign-in (client ID, secret or redirect not accepted); check the client's "
        "registration - the redirect is `http://localhost` for `--provider microsoft` (a mobile and desktop platform), "
        "a desktop client for `--provider google`, else `http://127.0.0.1` with any port - then run `agent-platform "
        "mailbox signin` again."
    ),
    ("invalid_argument", "primary_mailbox"): (
        "This is the mailbox of the automatic login, which signs in with an IMAP password; it cannot sign in at its "
        "provider. Add the provider's mailbox as a new mailbox: `agent-platform mailbox signin --name <name> ...`."
    ),
    ("sign_in_failed", "unreachable"): (
        "The provider's token address could not be reached; check the network and `--token-url`, then sign in again."
    ),
    ("device_request_failed", "library_missing"): (
        "The device has no Telegram client library, so it cannot sign the account in; nothing was sent to Telegram "
        "and nothing was stored. Name another device with `--device <device_id>` (`agent-platform device list`), or "
        "run `agent-platform vault telegram` at a terminal of this computer."
    ),
    ("sign_in_failed", "callback"): (
        "The address handed in is not the one the provider redirected to in this attempt: it begins with the "
        "`redirect_uri` of the sign-in's page and carries `code` and `state`. Nothing was stored and the attempt has "
        "ended; run `agent-platform mailbox signin` again and hand in the whole address the provider redirected to."
    ),
    ("invalid_argument", "link_invalid"): (
        'The handler takes only the links of the web\'s buttons: "tmux starten", exactly '
        '`dfx-agent://open?task=<task_id>&session=<session_id>`, and "Bildschirm übernehmen" '
        "(`dfx-agent://screen?...`); nothing else is opened."
    ),
    ("invalid_argument", "screen_not_opened"): (
        "The screen was not opened: the link works once and for one minute, and the hub, the session's device and a "
        'VNC viewer (Screen Sharing on a Mac) must answer. The person presses "Bildschirm übernehmen" on the '
        "session's page again."
    ),
    ("invalid_argument", "session_not_in_task"): (
        "The session is not one of this task's: `agent-platform task show --task <task_id>` lists its sessions."
    ),
    ("invalid_argument", "view_name_taken"): (
        "Another of your own views already has this name (any case): choose another name, or save into that view with "
        "`--view <name>`; the list of views shows their names."
    ),
    ("invalid_argument", "query_invalid"): (
        "The text is no query of the query language, or it names something the organization does not have: `problem` "
        "says what is wrong and `position` (a character of the text, from 0) or `field` where. A query is clauses "
        'such as `status = todo`, `assignee = currentUser()`, `label IN (a, b)`, `title ~ "text"` or `created >= '
        "-7d`, joined with AND, OR, NOT and brackets, optionally followed by `ORDER BY <field> ASC|DESC`; a text "
        "with spaces or a keyword is written in quotes. `not_evaluable` means that the query mixes, under OR or NOT, "
        "a sealed field with a predicate only the hub can evaluate: join the two with AND instead."
    ),
    ("invalid_argument", "filter_name_taken"): (
        "Another of your own saved filters already has this name (any case): choose another name, or save into that "
        "filter with `--filter <name>`; the list of saved filters shows their names."
    ),
    ("invalid_argument", "filter_ambiguous"): (
        "Several shared filters of other members have this name and none of your own: name the filter by its ID "
        "instead - `filters` lists the IDs of those with the name, and the list of saved filters shows whose each is."
    ),
    ("invalid_argument", "tz_invalid"): (
        "`--tz` names no time zone the query language takes: give `UTC` or the name of a region's zone as the zone "
        "database lists it today, such as `--tz Europe/Zurich` or `--tz Asia/Kolkata` - not an old name "
        "(`Asia/Calcutta`), an abbreviation (`CET`) or `localtime`."
    ),
    ("hub_refused", "summary_waiting"): (
        "The hub has not made the figures of the subscriptions within a minute; none are printed. Run the command "
        "again shortly."
    ),
    ("hub_refused", "hours_waiting"): (
        "The hub has not made the token use per hour within a minute; no figure is printed. Run the command again "
        "shortly."
    ),
    ("hub_refused", "usage_waiting"): (
        "The hub has not made the figures of the span within a minute; none are printed. Run the command again "
        "shortly, or name a shorter span."
    ),
    ("hub_refused", "course_changing"): (
        "The subscriptions of the course changed between its pages several times in a row (a subscription was added, "
        "removed or changed its use), so the hub started the course again each time; nothing is printed as complete. "
        "Run `agent-platform subscriptions history` again shortly."
    ),
    ("hub_refused", "tz_invalid"): (
        "The hub does not list the time zone of this search, although this machine does: it is an old name of a zone "
        "(`Asia/Calcutta`, `Europe/Kiev`) or a zone newer than the hub's zone database. Nothing was changed. Run the "
        "search again with `--tz <zone>` and the current name of the zone (`--tz Asia/Kolkata`, `--tz Europe/Kyiv`), "
        "or with `--tz UTC`."
    ),
    ("hub_refused", "query_too_expensive"): (
        "The hub stopped the search: over the tasks of this organization the query takes longer than the hub allows "
        "one request. Nothing was changed. Narrow the query - fewer clauses joined with OR, a workgroup with `--wg`, "
        "a task state with `--state` - and run it again."
    ),
    ("invalid_argument", "map_invalid"): (
        "A `--map COLUMN=TARGET` names no standard column or field, or a `--map` or `--ignore-column` names a column "
        "the file does not have, or one column is mapped twice: correct the column names (as in the file's header row, "
        "any case) and run the import again."
    ),
    ("invalid_argument", "org_ambiguous"): (
        "More than one organization fits (`orgs` names them when known): name one with `--org <org_id>` and, for "
        "another workgroup than its default one, `--wg <wg_id>`. `agent-platform org list` shows their names; in a "
        "terminal `agent-platform window install` asks."
    ),
    ("invalid_argument", "model_invalid"): (
        "A model ID is 1 to 128 letters, digits and `._:/@+-`, starting with a letter or digit; `agent-platform models "
        "--org <org_id>` lists the models you can choose (`task model` also takes `default`)."
    ),
    ("invalid_argument", "model_unknown"): (
        "The platform offers no such model: `agent-platform models --org <org_id>` lists the models you can choose, "
        "which accesses offer each now and why not, and the models the provider does not offer at all."
    ),
    ("hub_refused", "confirmation_required"): (
        "This is a step of the person (ADR-1750): ask your user to confirm it in the web client (Settings, "
        '"Confirmations", with the passkey) before `expires_at`, then run exactly the same command again; the '
        "confirmation holds for this one request only. `agent-platform confirmations list` shows the open ones."
    ),
    ("hub_refused", "confirmation_declined"): (
        "Your user declined this step; nothing was changed. Do not repeat it unless your user asks for it again."
    ),
    ("hub_refused", "task_owner_only"): (
        "Only the task's owner chooses its model (the task runs on the owner's model access): ask the owner, or create "
        "a task of your own with `agent-platform task create --model <model_id>`."
    ),
    ("invalid_argument", "owner_root"): (
        "Run `device add` as the account that is to own the device, not as root; if that account may use sudo "
        "without a password, it needs no dialog."
    ),
    ("invalid_argument", "owner_not_regular"): (
        "Run `device add` as the regular account that is to own the device (a UID of at least 501); the runner runs "
        "as the account that runs the command."
    ),
    ("invalid_argument", "recovery_code_unknown"): (
        "The hub knows no account with this recovery code; check the code and the hub address (a code stops working "
        "once a new one is made)."
    ),
    ("invalid_argument", "already_released"): (
        "The workgroup is already released to DFX support with this access (`access`): see `wg support list`; "
        "`wg support grant` with the other access changes it, `wg support revoke` ends it."
    ),
    ("invalid_argument", "rules_invalid"): (
        "The personal rules come as Markdown on stdin: at least one character that is not white space, at most 20000 "
        "characters, no NUL character (`agent-platform rules set < rules.md`)."
    ),
    ("invalid_argument", "mission_invalid"): (
        "The content does not fit the document. `mission`: 1-20000 characters; `state`: 1-40000 characters; "
        "`repositories`: at most 200 `owner/name`, one per line, each once; `instructions`: at most 100, a JSON list "
        'of {"text": 1-4000 characters, "date": "YYYY-MM-DD"} as `agent-platform mission show --doc instructions` '
        "prints it. No text is only white space or holds a NUL character."
    ),
    ("invalid_argument", "mission_size"): (
        "The document is larger than one record holds (`max_bytes`, UTF-8): shorten it, for example by the points of "
        "the state that are done."
    ),
    ("invalid_argument", "mission_base_missing"): (
        "The document is stored already (`version`, `record`): read it (`agent-platform mission show --doc <doc>`), "
        "carry your change over and name what you read with `--base-version` and `--base-record`."
    ),
    ("invalid_argument", "mission_base_stale"): (
        "Another orchestrator or the user wrote the document meanwhile, or deleted it and created it again (`version` "
        "and `record` are the present ones; 0: nothing is stored), and nothing was changed: read it again "
        "(`agent-platform mission show --doc <doc>`), carry your change over and name what you read with "
        "`--base-version` and `--base-record`."
    ),
    ("invalid_argument", "mission_file"): (
        "`--file` is no readable UTF-8 text file: name another one, or give the content on stdin with `--text -`."
    ),
    ("invalid_argument", "period_invalid"): (
        "The period of an analysis is `--days` (1-92) or `--since`, with an optional `--until`: ISO-8601 times with a "
        "time zone, `since` before `until`, at most 92 days."
    ),
    ("invalid_argument", "not_analysis"): (
        "This task is no analysis task: `optimize adopt` takes the output of a task started with "
        "`agent-platform optimize`. Write any other text with `agent-platform whiteboard add`."
    ),
    ("invalid_argument", "no_output"): (
        "The analysis has no output yet: wait for it with `agent-platform task wait --task <task_id>`, then run the "
        "command again."
    ),
    ("device_request_failed", "provider_asks_human"): (
        "Nothing was clicked: the provider's check asks for a human, so the platform lets no agent's click into it, "
        "and the login waits as the answer says. The closest ways: `agent-platform subscriptions check --request "
        "<request_id> --relay` gives the automation up, `agent-platform subscriptions login --id <subscription_id> "
        "--automatic` signs in through the mailbox, a login that exists already or an API key needs no check; a person "
        "answers this one with the person's own identity (`agent-platform subscriptions check --request <request_id> "
        "--out frame.jpg`, then `--click X,Y`), or on its screen where the login has one (`agent-platform vnc --login "
        '<request_id>`). The web cannot show this login\'s picture (it is sealed to this tool): there, "Log in now" '
        "starts a new login instead."
    ),
    ("invalid_argument", "page"): (
        "Ask for the page of a sign-in in one form: `--show-page` answers its address and code as fields, `--out FILE` "
        "writes them to a file only you read (a path that can be written; in a session a staged output). Nothing was "
        "sent."
    ),
    ("invalid_argument", "page_not_written"): (
        "The sign-in was sent and runs (`request_id`), but the file of `--out` could not be written when its page "
        "came, so nothing of the page was given out. Start no second sign-in: the command that follows this one "
        "answers its page with `--show-page`, or with `--out FILE` and a path that can be written - `agent-platform "
        "subscriptions login --request <request_id> --show-page` for a subscription (also one `subscriptions add` or "
        "`login --id` started), and `agent-platform github connect`, `claude login`, `program login` or `mailbox "
        "signin` with `--request <request_id> --show-page` for the sign-in that command started."
    ),
    ("invalid_argument", "owner_only"): (
        "This command replaces or shows the passwords of the mail provider; it needs the account's own identity, which "
        "an agent of a person never holds. Your user sets a mailbox password in the provider's web panel; then store "
        "it with `agent-platform subscriptions mailbox --id <subscription_id> --mailbox-password-stdin ...`. The "
        'password of an organization\'s KAS login an admin of it reads in the web ("Passwort anzeigen").'
    ),
    ("invalid_argument", "kas_missing"): (
        "No KAS login is stored: store it once with `printf '%s' \"$KAS_PASSWORD\" | agent-platform credentials "
        "set-kas --login <login>`, then run the command again."
    ),
    ("invalid_argument", "org_kas_login_missing"): (
        "The organization holds no KAS login (or you are no active admin of it): an admin stores it once with "
        "`printf '%s' \"$KAS_PASSWORD\" | agent-platform credentials set-kas --login <login> --org <org_id>`, or moves "
        "an own one there with `agent-platform credentials move-kas --org <org_id>`; then run the command again."
    ),
    ("invalid_argument", "kas_target"): (
        "`--all-missing` and `--dry-run` go only with `--from-kas`. Name exactly one target of `--from-kas`: "
        "`--id <subscription_id>` or `--all-missing`; no other mailbox option, `--clear` or `--check` goes with it."
    ),
    ("invalid_argument", "kas_org_option"): (
        "`--org` goes only with `--from-kas` (on a hub with `org_kas` and `org_subscriptions` on): it names the "
        "organization whose KAS login and subscriptions it takes."
    ),
    ("invalid_argument", "kas"): (
        "The KAS login is 1 to 32 lower case letters and digits (`--login`), the password 1 to 1024 characters on "
        "stdin."
    ),
    ("invalid_argument", "kas_org_missing"): (
        "The KAS login belongs to an organization, and you are in no team organization: name one with `--org "
        "<org_id>` (`agent-platform org list`)."
    ),
    ("invalid_argument", "kas_org_unconfirmed"): (
        "Without `--org` the KAS login belongs only to a team organization you joined yourself, and you are in none: "
        "an admin added you, or an agent of yours that was replaced since joined it for you. Nothing was changed. Ask "
        "the person which organization the KAS login belongs to, then name it with `--org <org_id>` (`agent-platform "
        "org list`)."
    ),
    ("invalid_argument", "kas_not_admin"): (
        "Only an active admin of the organization moves a KAS login there, and you are none, so nothing was moved. "
        "Ask an admin to store the organization's KAS login (`agent-platform credentials set-kas --login <login> "
        "--org <org_id>`, password on stdin), then delete your own with `agent-platform credentials delete --kind "
        "kas`. If a replaced agent of yours wrote it (`agent-platform credentials list` says so), run `agent-platform "
        "credentials rotate --force` first."
    ),
    ("invalid_argument", "kas_org_ambiguous"): (
        "You are in several team organizations and an admin of several of them or of none: name the organization of "
        "the KAS login with `--org <org_id>` (`agent-platform org list`)."
    ),
    ("invalid_argument", "kas_not_org"): (
        "The KAS login is the organization's, so `--from-kas` takes the organization's subscriptions only. Move your "
        "own subscription to the organization first (`agent-platform subscriptions transfer --org <org_id> --domain "
        "<domain>`), or give it its own mailbox by hand (`agent-platform subscriptions mailbox --id <id> "
        "--mailbox-password-stdin ...`)."
    ),
    ("not_found", "org_kas_missing"): (
        "The organization holds no KAS login, or you are no active admin of it (the hub answers both alike). An admin "
        "stores it with `printf '%s' \"$KAS_PASSWORD\" | agent-platform credentials set-kas --login <login> --org "
        "<org_id>`, or moves an own one there with `agent-platform credentials move-kas --org <org_id>`."
    ),
    ("hub_refused", "org_kas_off"): (
        "The organization's KAS login is switched off on this hub (`org_kas` or `org_subscriptions` off), or the hub "
        "does not have it yet; "
        "nothing was changed. Until it is switched on the KAS login is your own as before: `agent-platform "
        "credentials set-kas` and `credentials list`."
    ),
    ("hub_refused", "org_kas_exists"): (
        "The organization holds a KAS login already, so your own one was not moved and stays as it is. Compare them "
        "(`agent-platform credentials show-kas --org <org_id>`, `agent-platform credentials list`), then remove your "
        "own with `agent-platform credentials delete --kind kas`, or the organization's with `agent-platform "
        "credentials delete-kas --org <org_id>` and move again (`agent-platform credentials move-kas --org <org_id>`)."
    ),
    ("hub_refused", "org_owned"): (
        "The KAS login belongs to the organization now, so no own KAS login is stored any more. Store the "
        "organization's with this version of the tool (`agent-platform credentials set-kas --login <login> --org "
        "<org_id>`, password on stdin) and move an own one with `agent-platform credentials move-kas --org <org_id>`."
    ),
    ("hub_refused", "orchestrator_only"): (
        "The shared mission belongs to the user's orchestrators: the hub gives it to the user, to the user's own "
        "agents and to the user's hosted orchestrator, never to the session of a task. Work on with the instruction "
        "of your task."
    ),
    ("hub_refused", "human_only"): (
        "This step stays with the person. A session makes nobody an admin of an organization where the person cannot "
        "confirm it with a passkey. The hub never gives the organization's KAS login to a session, nor rotates an "
        "organization that holds it for one, and shows its password to no agent of a person: an admin reads it in the "
        "web (`agent-platform credentials show-kas --org <org_id>` names the login). The screen of a "
        "sandbox opens only from the agent tool on your user's own computer (`agent-platform vnc`)."
    ),
    ("hub_refused", "kas_takeover_running"): (
        "Another run of `subscriptions mailbox --from-kas` holds the organization's KAS login until `until` (an admin "
        "replaces mailbox passwords with it), so nothing was sent to the provider and nothing changed. Run the command "
        "again after it ended (`agent-platform credentials show-kas --org <org_id>` names a running one as "
        "`takeover`); a run that stopped without ending frees the login at `until` by itself."
    ),
    ("hub_refused", "owner_changed"): (
        "The subscription changed owner meanwhile (a transfer to or from the organization), so nothing was written to "
        "it; see its owner with `agent-platform subscriptions list` or `agent-platform subscriptions org --org "
        "<org_id>` and run the command again."
    ),
    ("hub_refused", "subscription_replaced"): (
        "Another login has the ID of this subscription by now: it was removed and created again, or logged in to "
        "another account, while the command ran, so nothing was written to it. See it with `agent-platform "
        "subscriptions list` or `agent-platform subscriptions org --org <org_id>`, and run the command again only when "
        "it is meant for the subscription that is there now."
    ),
    ("hub_refused", "mailbox_present"): (
        "The subscription got its own mailbox meanwhile, so nothing was written; see it with `agent-platform "
        "subscriptions list` and run the command again if needed."
    ),
    ("hub_refused", "address_changed"): (
        "A login replaced the subscription's address meanwhile, so the mailbox was not written to it; see it with "
        "`agent-platform subscriptions org --org <org_id>` and run the command again if needed."
    ),
    ("hub_refused", "org_key_missing"): (
        "You hold no key of the current epoch of the organization's credential key (at most of an older one), so its "
        "records do not open here and nothing was changed. If the epoch is new, another holder passes it on to you by "
        "itself: run the command again in a few minutes. If the admin who made that epoch was removed or demoted, its "
        "keys count for nobody any more and never reach you (ADR-1892, open questions); no command of this tool "
        "repairs that. To avoid it, an admin who stays runs `agent-platform subscriptions org-rotate --org <org_id>` "
        "before the admin who made the current epoch is removed or demoted."
    ),
    ("hub_refused", "org_rotate_first"): (
        "The organization's KAS login was stored by an admin who has left, and this write would create a new epoch of "
        "the organization's credential key without sealing that login again, so nobody could open it any more; nothing "
        "was stored. An admin who stays rotates the key first with `agent-platform subscriptions org-rotate --org "
        "<org_id>`, which seals the KAS login again under that admin's name; then run the command again."
    ),
    ("hub_refused", "rotation_too_large"): (
        "The records of the organization hold more than 4 MiB together, the most one rotation of its credential key "
        "takes; nothing was changed, and the key is still the one of before. Remove subscriptions or company GitHub "
        "accounts the organization no longer needs, or shorten long notes of its subscriptions, then run "
        "`agent-platform subscriptions org-rotate --org <org_id>` again."
    ),
    ("hub_refused", "kas_unverifiable"): (
        "Your own KAS login does not open on this computer (another agent of yours wrote it, or your credential key "
        "changed), so it was not moved. Rotate your credential key (`agent-platform credentials rotate`) and run the "
        "command again, or store the organization's login anew with `agent-platform credentials set-kas --login "
        "<login> --org <org_id>`."
    ),
    ("hub_refused", "kas_resign_first"): (
        "Your own KAS login was written by an agent of yours that was replaced, so it opens only once it is signed "
        "again and was not moved. First run `agent-platform credentials rotate --force`, which signs it again under "
        "your name, then `agent-platform credentials move-kas --org <org_id>`."
    ),
    ("invalid_argument", "cloudflare_pages"): (
        "The Cloudflare Pages token comes on stdin (1 to 4096 printable characters, no space), `--account` is the "
        "32-digit account ID (lower case hex), each `--project` a Pages project name (lower case letters, digits and "
        "dashes, at most 58), at most 50 projects and 50 workgroups."
    ),
    ("invalid_argument", "cloudflare_pages_projects"): (
        "No project list is stored yet: name every project the platform may deploy to with `--project <name>` "
        "(repeatable), for example `--project my-app-prd --project my-app-stg`."
    ),
    ("invalid_argument", "vnc_target"): (
        "Name exactly one screen: `--login <request_id>` (a login waiting for a check for humans), "
        "`--session <session_id>` or `--task <task_id>` (an open platform browser), or `--mac <session_id>` (the "
        "dedicated Mac of a session)."
    ),
    ("no_device", "device_offline"): (
        "A device can serve this, but none of them is online now; wait until one is back (`agent-platform device "
        "list`) and run the command again."
    ),
    ("no_device", "device_outdated"): (
        "The device's version does not support this yet (`agent-platform device list`): run the command again once the "
        "platform updated the device."
    ),
    ("no_device", "own_words_device_outdated"): (
        "Nothing was changed: a device of yours (`devices`) runs an older version that takes your own login for a "
        "shared one as soon as it has a name or a note, so your sessions there would find no access. Run the command "
        "again once the platform updated the device (`agent-platform device list`)."
    ),
    ("no_device", "login_cli_missing"): (
        "No device can take this now: the login program of this subscription (Claude Code or Codex, at the version the "
        "golden pins) is missing on the device that would take it, so that device takes no login and no mailbox check "
        "of this subscription. The next release of the device installs it, or on an own Mac the installation or its "
        "next maintenance run. By hand an operator can install only Claude Code (runner-installation.md §1), never "
        "Codex (§4, `program_login_cli`). Run the command again once the program is there."
    ),
    ("no_device", "session_not_running"): (
        "The session runs on no device now; start it again (`agent-platform task prompt`) and run the command again."
    ),
    ("no_device", "central_unavailable"): (
        "No central executor of the platform takes model access yet (ADR-1027, ADR-538): nothing was sealed or sent; "
        "run the command again once the platform runs one."
    ),
    ("hub_refused", "device_not_assigned"): (
        "A central executor the hub named does not verify against the platform log (its certificate, its "
        "certification or its key): nothing was sealed or sent; run the command again later and tell the operator."
    ),
    ("hub_refused", "hub_outdated"): (
        "The hub does not support this yet (custom fields, labels, saved views, links or the import of ADR-455, or "
        "the unique name of an organization); nothing was changed. Run the command again once the platform is updated."
    ),
    ("hub_refused", "removal_hub_outdated"): (
        "The hub must be updated first: before that it removes your login of this provider without checking which "
        "one it is, so it could remove another one; nothing was removed. Run the command again once the platform is "
        "updated."
    ),
    ("hub_refused", "signature_hub_outdated"): (
        "The hub must be updated first: before that it cannot tell a subscription that was removed and created again "
        "under the same ID from the one this command read, so the write could replace the login of another account; "
        "this write changed nothing. Run the command again once the platform is updated."
    ),
    ("hub_refused", "addresses_incomplete"): (
        "The change is stored, and this answer names its result; only the address of the subscription did not reach "
        "all of your organizations (`addresses_incomplete`: for each `cause` the subscription's `id` and its `orgs`). "
        "Run `agent-platform subscriptions addresses`, which stores the ones still due; for `no_key` once the member "
        "key is here."
    ),
    ("invalid_argument", "unique_name_invalid"): (
        "The hub does not take this as a unique name; nothing was changed. It holds 2 to 40 letters a-z, digits and "
        "hyphens, no hyphen at either end, and is never an ID: choose another one with `agent-platform org unique-name "
        "--org <org_id> --set <name>`."
    ),
    ("hub_refused", "name_taken"): (
        "This unique name belongs to another organization or belonged to one, whose old links keep it for ever; "
        "nothing was changed. Choose another one with `agent-platform org unique-name --org <org_id> --set <name>`."
    ),
    ("hub_refused", "names_limit"): (
        "The organization has had 20 different unique names, the most over time, since links with each of them keep "
        "working; nothing was changed. Set one of its former names again (`former_names` of `agent-platform org "
        "unique-name --org <org_id>`) or keep the present one."
    ),
    ("hub_refused", "work_management_off"): (
        "Work management is switched off on this hub (workflows, issue types, boards, sprints, the timeline, the "
        "query language, reports and automation), or the hub does not have it yet; nothing was changed. It is "
        "switched per environment by the platform, not by a setting of yours: use the task commands that exist "
        "(`agent-platform task list`, `agent-platform task edit`), and run the command again once it is switched on."
    ),
    ("hub_refused", "multi_agent_off"): (
        "The choice of agent program, provider family and access kind is switched off on this hub, or the hub does not "
        "have it yet; nothing was changed. Every task runs on Claude Code as before. It is switched per "
        "environment by the platform, not by a setting of yours: run the command again once it is switched on."
    ),
    ("hub_refused", "combination_fixed"): (
        "A task keeps the agent program, provider family and access kind it was created with for its whole life, also "
        "before its first turn; its model changes only to one of the same family and access kind "
        "(`agent-platform models --org <org_id>`). Nothing was changed. For a model of another program, create a new "
        "task with it (`agent-platform task create --wg <wg_id> --model <model_id> ...`)."
    ),
    ("hub_refused", "task_handling_off"): (
        "Task handling (to-do only, one session or an orchestrator session, and the organization's role models) is "
        "switched off on this hub, or the hub does not have it yet; nothing was changed. It is switched per "
        "environment by the platform, not by a setting of yours: run the command without `--handling` (every task is "
        "then handled by one session), and again once it is switched on."
    ),
    ("hub_refused", "task_todos_off"): (
        "The to-do list of a task is switched off on this hub, or the hub does not have it yet; nothing was sent. "
        "It is switched per environment by the platform, not by a setting of yours: run `task create` or `task "
        "capture` without `--todo` meanwhile, and run the command again once it is switched on."
    ),
    ("invalid_argument", "todos_limit"): (
        "A new task takes at most 20 to-dos (`--todo`, `limit`; `given` names how many were given); nothing was sent. "
        "Give at most 20 with the task and add the others afterwards with `agent-platform todo add --task <task_id>`."
    ),
    ("invalid_argument", "todo_text"): (
        "The text of a to-do holds 1 to 300 characters (`position` names the `--todo` from 1); nothing was sent. "
        "Shorten it, or split it into several to-dos."
    ),
    ("invalid_argument", "handling_invalid"): (
        "A task's handling is todo, session or orchestrator (`allowed` names the ones this command takes): "
        "`task capture` takes only todo, `task create` and `task start` take session or orchestrator, and the hub "
        "takes todo only for an open task whose agent has not started. Nothing was changed."
    ),
    ("hub_refused", "handling_running"): (
        "A main session of the task is still running, and a running session never changes its rights: wait until it "
        "ended (`agent-platform task wait --task <task_id>`) or stop it (`agent-platform session stop`), then change "
        "the handling; the next main session takes it."
    ),
    ("hub_refused", "handling_started"): (
        "The task's agent has already started, so it cannot become a to-do again; nothing was changed. Choose session "
        "or orchestrator (`agent-platform task handling --task <task_id> --handling session`), or close the task "
        "(`agent-platform task edit --task <task_id> --status completed`) when no agent is to work on it."
    ),
    ("hub_refused", "handling_closed"): (
        "The task is closed, so its handling stays as it is; reopen it first (`agent-platform task edit --task "
        "<task_id> --status inProgress`) when it is to go on."
    ),
    ("hub_refused", "handling_fixed"): (
        "The hosted orchestrator's task and an analysis (`fixed_for`) are always handled by one session; their "
        "handling cannot change. Nothing was changed."
    ),
    ("invalid_argument", "setting_invalid"): (
        "`--set` takes NAME=VALUE, each name once: orchestrator_model, executor_model and session_model take a model "
        "ID of `agent-platform models --org <org_id>`, default_handling takes todo, session or orchestrator, "
        "default_modes takes none or coordinator."
    ),
    ("hub_refused", "device_retirement_off"): (
        "Retiring devices is switched off on this hub, or the hub does not have it yet; nothing was sent. It is "
        "switched per environment by the platform, not by a setting of yours: close the device for new sessions "
        "instead (`agent-platform device pause`), and run the command again once it is switched on."
    ),
    ("hub_refused", "milestones_off"): (
        "Milestones are switched off on this hub, or the hub does not have them yet; nothing was sent. They are "
        "switched per environment by the platform, not by a setting of yours: keep the goal on a whiteboard "
        "(`agent-platform whiteboard add`) meanwhile, and run the command again once they are switched on."
    ),
    ("hub_refused", "milestone_ended"): (
        "The milestone is reached or cancelled: its target, responsible member, pull requests, tasks and checklist "
        "stay as they are (its title and goal may still be corrected with `milestone edit --title --goal`); nothing "
        "was changed. Create a new milestone for further work (`agent-platform milestone create`)."
    ),
    ("hub_refused", "milestone_field"): (
        "The hub refused a field of the milestone (`field`), nothing was changed: `target` a day YYYY-MM-DD of the "
        "years 1900-2999, `time` a local time HH:MM that exists on that day in that zone (not the hour a clock skips), "
        "`tz` UTC or a region's zone the hub lists, `responsible` a member of the organization (of a workgroup "
        "milestone one with write access there), `wg` a workgroup of the organization (of a workgroup milestone only "
        "its own), `task` a task of the milestone's workgroup. Correct it and run the command again."
    ),
    ("invalid_argument", "milestone_field"): (
        "A field of the milestone is out of form (`field`): `title` one line of 1-120 characters, `goal` 1-500 "
        "characters, `text` (a checklist item) 1-300 characters, `target` a day YYYY-MM-DD of the years 1900-2999, "
        "`time` HH:MM, `tz` UTC or a region's zone such as Europe/Zurich, `wg` the milestone's own workgroup. Nothing "
        "was sent."
    ),
    ("invalid_argument", "pr_in_milestone"): (
        "The milestone holds this pull request already, under another link (`link_id`: it was linked to another task "
        "or in another workgroup); nothing was changed. `agent-platform milestone show --milestone <milestone_id>` "
        "lists it; take it out with `milestone unlink-pr` first to link the other one."
    ),
    ("invalid_argument", "profile_locked"): (
        "The milestone's title and goal cannot be opened with the keys held here, so one of them cannot be kept; "
        "nothing was changed. Give both, `--title` and `--goal`."
    ),
    ("not_found", "not_in_milestone"): (
        "The pull request or task is not in the milestone (or not one you can read): "
        "`agent-platform milestone show --milestone <milestone_id>` lists what it holds."
    ),
    ("hub_refused", "repo_overview_off"): (
        "The repository overview is switched off on this hub, or the hub does not have it yet; nothing was read or "
        "changed. It is switched per environment by the platform, not by a setting of yours: read pull requests with "
        "`agent-platform pr list --org <org_id>`, and run the command again once it is switched on."
    ),
    ("hub_refused", "device_online"): (
        "The device is online: only an offline device can be retired; nothing was changed. A running device is ended "
        "by its owner (`agent-runner uninstall`), by the platform root's decertification or by its organization's "
        "removal; check `agent-platform platform fleet` and run the command again once it is offline."
    ),
    ("hub_refused", "cost_monitoring_off"): (
        "Cost monitoring is switched off on this hub, or the hub does not have it yet; nothing was read. It is "
        "switched per environment by the platform: use `agent-platform billing --org <org_id>` and `agent-platform "
        "task usage --task <task_id>`, and run the command again once it is switched on."
    ),
    ("hub_refused", "ai_value_off"): (
        "The AI value overview is switched off on this hub, or the hub does not have it yet; nothing was read or "
        "written. It is switched per environment by the platform, independent of cost monitoring: use `agent-platform "
        "costs overview --org <org_id>` meanwhile, and run the command again once it is switched on."
    ),
    ("invalid_argument", "ai_value_setting_invalid"): (
        "`costs value-settings` writes each tier and each subscription once (`option` names the entry out of form): "
        "`--price TIER=USD` with a monthly price in USD of at most six decimals (`200`, `19.99`) or `none`, `--tier "
        "SUBSCRIPTION=TIER` with a subscription ID and a tier or `none`. Nothing was sent; without `--price` and "
        "`--tier` the command shows the stored settings."
    ),
    ("hub_refused", "ai_value_setting_refused"): (
        "The hub refused an entry of the settings (`options` names it, `pointers` the hub's place): a tier of pro, "
        "max_5x, max_20x, team_standard, team_premium, enterprise, openai_plus, openai_pro_100, openai_pro_200, "
        "openai_pro_500, openai_business_standard, openai_business_premium, openai_enterprise or openai_edu, a price "
        "of at most USD 1000000, a subscription the organization counts (`agent-platform costs value --org <org_id>` "
        "lists them for an admin) with a tier of its provider (`offered_tiers` there), at most 500 `--tier` in one "
        "call. Nothing was changed; correct it and run the command again."
    ),
    ("hub_refused", "merge_requests_off"): (
        "Merge requests to the hub are switched off on this hub, or the hub does not have them yet; nothing was sent "
        "and nothing merges. They are switched per environment by the platform, not by a setting of yours: a pull "
        "request still merges as before (`agent-platform pr show <pull>` shows its auto-merge), and run the command "
        "again once they are switched on."
    ),
    ("hub_refused", "merge_release_not_core"): (
        "Only a pull request of a repository the hub coordinates for the organization takes a release to merge after "
        "Review 1; nothing was changed. `agent-platform repo overview --org <org_id> --summary` lists these "
        "repositories."
    ),
    ("hub_refused", "merge_release_release_pull"): (
        "A release pull request always waits for both reviews, so it takes no release to merge after Review 1; "
        "nothing was changed."
    ),
    ("hub_refused", "merge_release_release_base"): (
        "A pull request into staging or main always waits for both reviews, so it takes no release to merge after "
        "Review 1; nothing was changed."
    ),
    ("hub_refused", "merge_release_pull_unread"): (
        "The hub has not read GitHub's ID of this pull request yet, by which a release names it; nothing was changed. "
        "Run the command again in a few minutes."
    ),
    ("hub_refused", "ci_start_action_off"): (
        "Starting light checks as a platform action is switched off on this hub, or the hub does not have it yet; "
        "nothing was sent. It is switched per environment by the platform, not by a setting of yours: a person with "
        "write access starts them with the comment `/agent-ci run <head sha> <check> ...` on the pull request, and "
        "run the command again once it is switched on."
    ),
    ("invalid_argument", "run_unknown"): (
        "The task holds no readable event of this run; nothing was sent. `agent-platform task ci --task <task_id>` "
        "lists its runs; for a run whose events are missing use `agent-platform pr ci-start <pull> --head <sha> "
        "--rerun --check <check>`."
    ),
    ("invalid_argument", "nothing_to_rerun"): (
        "No check of this run ended without passing, so nothing was sent. Add `--all` to run every ended check again, "
        "or name one with `--check`; a check that still runs is left alone."
    ),
    ("hub_refused", "workflow_run_not_kept"): (
        "The hub neither coordinates this repository for an organization of yours, nor does the organization's GitHub "
        "installation reach it where you are an admin; nothing was sent. Check its name and name the organization "
        "with `--org`; a repository the installation does not reach has to be added to it at GitHub first."
    ),
    ("hub_refused", "workflow_run_session"): (
        "An agent acting as a session of a task starts and re-runs no workflow here; nothing was sent. It uses its "
        "operations `github.rerun` and `github.workflow_dispatch`; what they refuse a person or an agent of theirs "
        "outside a session does with this command, or a person at GitHub."
    ),
    ("hub_refused", "org_admin"): (
        "This needs an admin of the organization, because the hub writes with the platform's GitHub App and gives "
        "nobody a right by it; nothing was sent. An admin runs the same command, or a person with write access to the "
        "repository re-runs the run at GitHub."
    ),
    ("hub_refused", "start_outside"): (
        "The hub starts only the workflows of its reviewed list, and this repository is none it coordinates; nothing "
        "was started. A finished run there runs again with `agent-platform workflow-run rerun --repo <owner>/<name> "
        "--run <run_id> --all`; a new run is started at GitHub."
    ),
    ("hub_refused", "workflow_run_request_unknown"): (
        "None of your organizations holds a request with this ID: the answer of `workflow-run start` and `workflow-run "
        "rerun` names it as `request.id`; `--org` names its organization."
    ),
    ("hub_refused", "run_active"): (
        "One run at a time holds this branch, and `run_id` or `request` names the one in the way; nothing was started. "
        "Follow it with `agent-platform workflow-run list --repo <owner>/<name> --branch <branch>` or `agent-platform "
        "workflow-run show <request>`, and ask again once it ended."
    ),
    ("hub_refused", "runs_unknown"): (
        "The hub's copy of this repository's runs is not whole and current now, so it cannot tell whether one is going "
        "on; nothing was started. Ask again later: `current` of `agent-platform workflow-run list --repo "
        "<owner>/<name> --branch <branch>` is true once it can, and no unfinished run there lacks its `workflow`."
    ),
    ("hub_refused", "inputs_unknown"): (
        "A re-run keeps the inputs its run was started with, and the hub cannot tell that they are the permitted ones; "
        "nothing was started. Start the workflow anew with `agent-platform workflow-run start`, which gives it the "
        "inputs of the hub's reviewed list."
    ),
    ("hub_refused", "not_permitted"): (
        "The hub's reviewed list does not permit this workflow on this branch; nothing was started. `agent-platform "
        "workflow-run list --repo <owner>/<name>` shows what it permits where."
    ),
    ("hub_refused", "ci_start_not_kept"): (
        "The hub keeps no such pull request, neither of a repository it coordinates for your organizations nor of one "
        "a task of them worked on; nothing was sent. Check the reference. A pull request in another repository is kept "
        "once a session of a task creates it, pushes to its branch or takes it over; run the command again then. Until "
        "then start the repository's own GitHub workflows at GitHub."
    ),
    ("hub_refused", "ci_start_no_access"): (
        "The pull request belongs to a task of a workgroup you may not read; nothing was sent. An admin of the "
        "organization runs the command again with `--wg <wg_id>` of that workgroup (`agent-platform wg list --org "
        "<org_id>`): the hub names the right one when it is another. Everybody else asks a member who writes there."
    ),
    ("hub_refused", "ci_start_unknown"): (
        "The hub knows no such workgroup, or keeps no such pull request for its organization; nothing was started. "
        "Check `--wg` (`agent-platform wg list --org <org_id>`) and the reference, or leave `--wg` out: the command "
        "then finds the workgroup of the pull request's task. A pull request in a repository the hub does not "
        "coordinate is kept once a session of a task creates it, pushes to its branch or takes it over."
    ),
    ("hub_refused", "ci_start_not_coordinated"): (
        "The hub reads this repository for its overview only, so the platform runs no checks of its pull requests; "
        "nothing was started. Start the repository's own GitHub workflows on the pull request's page or at GitHub, or "
        "run one again with `agent-platform workflow-run rerun --repo <owner>/<name> --run <run_id> --own-account`."
    ),
    ("hub_refused", "ci_start_other_workgroup"): (
        "The checks of this pull request belong to another workgroup, that of its task or of the session that created "
        "it; nothing was started. Run the command again with `--wg` of that workgroup: `wg_id` names it where you may "
        "read it, `agent-platform wg list --org <org_id>` shows yours."
    ),
    ("hub_refused", "ci_start_not_open"): (
        "The pull request is closed or merged, so its checks start no more; nothing was started. Reopen it, or start "
        "the checks on the open pull request that replaced it."
    ),
    ("hub_refused", "ci_start_not_the_head"): (
        "This commit is not the head the hub keeps: the head moved, or the hub has not read the newest one yet; "
        "nothing was started. Run the command again with the pull request's current head (`agent-platform pr show "
        "<pull>`); when that is the one you named, run it again in a few minutes. Outside the core repositories the "
        "hub may read a quiet pull request only every half an hour, and one its GitHub App cannot read never: there a "
        "session of the pull request's task or of an admin's task reads the pull request and records its Review 1 of "
        "that head (`review.verdict`). The record makes it the head the hub keeps when the session read the pull "
        "request for it at least five minutes after the last push through the platform, that read is newer than "
        "everything the hub has seen of the pull request, and the hub still takes a record of that review; the "
        "command then starts the checks. Where the hub saw the earlier head again meanwhile, the session reads the "
        "pull request once more and gives the same record again."
    ),
    ("hub_refused", "ci_start_review1_missing"): (
        "The hub keeps no Review 1 without a defect of exactly this head; nothing was started. Have the head reviewed "
        "and its verdict recorded (`review.verdict` of a session), then run the command again. An admin of the "
        "organization starts the checks without it with `agent-platform pr ci-start <pull> --head <sha> "
        "--past-review`; the audit names that."
    ),
    ("hub_refused", "ci_start_unknown_check"): (
        "A named check is heavy in `.agent/ci.json` on the base branch, and no heavy check runs in the CI; nothing was "
        "started. Run the command again with `--check` for the checks of kind light only; the result of a heavy one "
        "comes from a row of the recorded heavy runs. No repetition starts it while the base names it heavy."
    ),
    ("hub_refused", "ci_start_duplicate"): (
        "A start of this head waits for the CI controller already; nothing was started. It is taken on the "
        "controller's next poll or expires within an hour, and then the command may be run again. "
        "Where this answer has a `wg_id`, `agent-platform pr ci-starts <pull> --wg <wg_id>` shows the start."
    ),
    ("hub_refused", "release_review_session"): (
        "An agent acting as a session of a task starts no review of a release, so that no session orders its own "
        "review; nothing was started. The user, their local agent or their hosted orchestrator starts it with this "
        "command."
    ),
    ("hub_refused", "release_review_no_grant"): (
        "You have no live grant to merge this repository into `main` in a workgroup you write in, or not in the one "
        "named; nothing was started. `agent-platform merge grants --wg <wg_id>` shows the grants; an admin of the "
        "organization gives one with `agent-platform merge grant-set`. Then run the command again."
    ),
    ("hub_refused", "release_review_not_kept"): (
        "The hub keeps no such release pull request `staging` -> `main` of a listed, coordinated repository in an "
        "organization of yours; nothing was started. Check `--pull`, `--repo` and `--org`."
    ),
    ("hub_refused", "release_review_not_open"): (
        "The pull request is not open, or the hub does not know its head as the repository's own yet; nothing was "
        "started. `agent-platform release reviews --pull <n>` shows what the hub keeps."
    ),
    ("hub_refused", "release_review_stale_head"): (
        "The pull request has another head than the one named; nothing was started. Read the state again with "
        "`agent-platform release reviews --pull <n>` and start the review of the present head."
    ),
    ("hub_refused", "release_review_stale_base"): (
        "The tip of `main`, the range or the earlier review changed between the read and the start; nothing was "
        "started. Run the command again: it reads the hub's values anew."
    ),
    ("hub_refused", "release_review_exists"): (
        "A review of this type runs at this head or has passed; no second one was started. "
        "`agent-platform release reviews --pull <n>` shows it. A review that stopped without a result counts as "
        "unfinished after a quarter of an hour and is then replaced by a new start."
    ),
    ("hub_refused", "release_review_records_off"): (
        "The hub takes no release records, so a review could not record its result; nothing was started. An operator "
        "of the platform turns the records on."
    ),
    ("hub_refused", "release_review_not_taken"): (
        "The hub limited the rate or failed (`status`) and did not take the start: this is no refusal of the review, "
        "and whether the task `task_id` exists is open. Try again: `agent-platform release reviews --pull <n>` shows "
        "whether the review runs; while it does not, run the command again."
    ),
    ("hub_refused", "release_review_not_offered"): (
        "The hub offers no start of this review now: it does not know the tip of `main` or the head as the "
        "repository's own yet, takes no release records, or does not name you the earlier review the new one adds "
        "to; nothing was sent. `agent-platform release reviews --pull <n>` shows the state; run the command again "
        "when `can_start` is true."
    ),
    ("hub_refused", "ci_start_session"): (
        "An agent acting as a session of a task starts no checks here; nothing was started. A session runs ended "
        "checks again with its operation `ci.rerun`. A start is ordered by the user, their local agent or their hosted "
        "orchestrator with this command, and by those of an admin past a missing Review 1 with `--past-review`."
    ),
    ("hub_refused", "ci_start_wg_write"): (
        "You have no write access to this workgroup and are no admin of its organization; nothing was started. A "
        "member who writes there or an admin runs the same command, or one of them gives you write access."
    ),
    ("hub_refused", "ci_start_org_admin"): (
        "Only an admin of the organization starts checks past a missing Review 1; nothing was started. Run the command "
        "without `--past-review` once the head has its Review 1, or an admin runs this one."
    ),
    ("hub_refused", "ci_start_wg_archived"): (
        "The workgroup is archived, so nothing starts in it; nothing was started. Start the repository's own GitHub "
        "workflows on the pull request's page or at GitHub, or have a session of a task in a live workgroup open the "
        "branch as a new pull request."
    ),
    ("hub_refused", "ci_start_no_task"): (
        "The hub links the pull request to no task, so no workgroup bears its checks; nothing was started. A session "
        "of a task takes it over (its push or its rebase links it), then run the command again. A release of the "
        "repository's own branches runs its ended checks again with `--rerun --check <check> --wg <wg_id>`. The "
        "repository's own GitHub workflows start on the pull request's page or at GitHub."
    ),
    ("hub_refused", "auto_fix_conflicts_off"): (
        "The auto-fix of merge conflicts is switched off on this hub, or the hub does not have it yet; nothing was "
        "changed. It is switched per environment by the platform, not by a setting of yours: send the fix by hand with "
        "`agent-platform pr fix-conflicts <pull>`, and run the command again once it is switched on."
    ),
    ("hub_refused", "auto_fix_not_kept"): (
        "The platform keeps no state of this pull request in this organization (it is not in a core repository), "
        "so it orders no fix for it; nothing was changed. Send the fix by hand with "
        "`agent-platform pr fix-conflicts <pull>`."
    ),
    ("hub_refused", "direct_messages_off"): (
        "Direct messages are switched off on this hub, or the hub does not have them yet; nothing was sent. They are "
        "switched per environment by the platform, not by a setting of yours: write on a whiteboard instead "
        "(`agent-platform whiteboard add`), and run the command again once they are switched on."
    ),
    ("hub_refused", "readers_changed"): (
        "The members of the organization changed while the message was sealed (a person or an agent joined or left); "
        "nothing was stored. Run the command again: it reads the organization anew."
    ),
    ("hub_refused", "message_unverified"): (
        "The message to answer could not be verified (its signature, its header, its readers or its persons do not "
        "match the organization's verified log), or it is not one of yours; nothing was sent. Write with "
        "`agent-platform message send --org <org_id> --to <user_id>` instead."
    ),
    ("invalid_argument", "to"): (
        "The recipient is no other member of the organization: find the user IDs with `agent-platform member list "
        "--org <org_id>`; you cannot write to yourself."
    ),
    ("invalid_argument", "text"): (
        "The text must hold 1 to 2000 characters after cleaning (no control characters but line breaks and tabs)."
    ),
    ("not_found", "topic_unknown"): (
        "The organization has no topic with this ID: find it with `agent-platform topic list --org <org_id>`, or "
        "create one with `agent-platform topic create`."
    ),
    ("hub_refused", "transition_not_allowed"): (
        "The workflow of the task's topic has no transition from the task's status to that status; nothing was "
        "changed. `agent-platform task transitions --task <task_id>` lists the moves the task may take now."
    ),
    ("hub_refused", "condition_failed"): (
        "A transition leads to that status, but a condition of it fails for the task (`conditions` names the codes: "
        "`assignee_required` needs an assignee, `resolution_required` a resolution given with the move, "
        "`--resolution`); nothing was changed. `agent-platform task transitions --task <task_id>` shows what blocks "
        "each move."
    ),
    ("invalid_argument", "status_map_invalid"): (
        "A `--map OLD=NEW` of `topic workflow` is not two statuses joined by `=`, or names a status by a name that no "
        "status, or more than one, of the topic's current workflow (OLD) or of the new one (NEW) has: name the "
        "statuses by their IDs (`agent-platform workflow show --org <org_id> --workflow <workflow_id>`); nothing was "
        "changed."
    ),
    ("invalid_argument", "names_locked"): (
        "The newest names of this workflow cannot be opened with the keys held here (a key of an older epoch is "
        "missing), so they are not overwritten from here; nothing was changed. A member who holds that key (or that "
        "member's agent) can save the workflow."
    ),
    ("hub_refused", "moves_pending"): (
        "Tasks still wait to be moved by an earlier change of this workflow or of the topic's workflow, and this "
        "change would leave them where they no longer belong; nothing was changed. The hub moves them in steps of 5 "
        "tasks: measured on one core, 5,000 tasks took 26 to 47 seconds and 100,000 took 9 to 18 minutes. "
        "`agent-platform topic move --org <org_id> --topic <topic_id> --wait 600` shows when the move is done; then "
        "run the command again."
    ),
    ("hub_refused", "workflow_in_use"): (
        "A topic still uses the workflow, so it is not archived; nothing was changed. Give each topic another "
        "workflow first: `agent-platform topic work --org <org_id> --workflow <workflow_id>` lists them, "
        "`agent-platform topic workflow --org <org_id> --topic <topic_id> --workflow <id or default>` changes one."
    ),
    ("not_found", "link_unknown"): "The link is not known: list the task's links with `agent-platform task links`.",
    ("hub_refused", "link_exists"): (
        "The two tasks are linked with this kind already, in this direction or the other way round (every kind refuses "
        "the reverse pair): the refusal names that link (`link_id`, `relation`, when it could be read), and "
        "`agent-platform task links --task <task_id>` lists them all; nothing was changed."
    ),
    ("hub_refused", "link_limit"): (
        "The task has as many links as the platform allows: remove one it no longer needs with "
        "`agent-platform task unlink --task <task_id> --link <link_id>`, then link again."
    ),
    ("hub_refused", "watcher_limit"): (
        "The task has as many watchers as the platform allows (200): nobody was added. A watcher who no longer needs "
        "the task stops with `agent-platform task unwatch --task <task_id>`; then watch again."
    ),
    ("invalid_argument", "watcher_not_reader"): (
        "Only a member who reads the task can watch it, and this one has no access to the task's workgroup; nothing "
        "was changed. An admin gives the access with `agent-platform wg grant`."
    ),
    ("invalid_argument", "mention_not_reader"): (
        "This member has no access to the task's workgroup, so nobody told them. An admin gives the access with "
        "`agent-platform wg grant`; then mention them with `agent-platform task mention <task_id> --event <event_id>`."
    ),
    ("invalid_argument", "mention_event"): (
        "`--event` must be a text of this task that you wrote yourself - a prompt or a whiteboard entry of the task "
        "(the `event_id` that `agent-platform whiteboard add` answers); nobody was mentioned. To write the text now, "
        "use `--text` instead."
    ),
    ("invalid_argument", "follow_wait"): (
        "`task subtasks-follow --wait` and `task subtasks-follow-retry --wait` take 0 to 600 seconds; nothing was "
        "asked. Run it again with a wait in that range."
    ),
    ("invalid_argument", "move_wait"): (
        "`topic move --wait` and `topic move-retry --wait` take 0 to 600 seconds; nothing was asked. Run it again with "
        "a wait in that range."
    ),
    ("hub_refused", "move_not_failed"): (
        "The move of the topic's tasks did not end failed: a running one is being worked by the hub, a done one needs "
        "nothing; nothing was changed. See its state with `agent-platform topic move --org <org_id> --topic "
        "<topic_id>`."
    ),
    ("hub_refused", "follow_not_failed"): (
        "The follow of the task's sub-tasks did not end failed: a running one is being worked by the hub, a done one "
        "needs nothing; nothing was changed. See its state with `agent-platform task subtasks-follow --task "
        "<task_id>`."
    ),
    ("invalid_argument", "mention_arguments"): (
        "`task mention` names one to twenty members and takes exactly one of `--event` (a text you wrote already) "
        "and `--text` (a prompt to send now); nothing was sent."
    ),
    ("hub_refused", "worklog_limit"): (
        "The task has as many live work logs as the platform allows (2000): nothing was logged. Void a log you no "
        "longer need with `agent-platform task worklogs --task <task_id> --void <worklog_id>`, then log again."
    ),
    ("hub_refused", "worklog_voided"): (
        "That work log was voided or corrected already; nothing was changed. List the live logs with "
        "`agent-platform task worklogs --task <task_id>` and name one of them."
    ),
    ("hub_refused", "sprint_active"): (
        "The board has an active sprint: a board has one, and it is neither archived nor changed to Kanban while it "
        "has one. Complete it first with `agent-platform sprint complete --org <org_id> --sprint <sprint_id>`."
    ),
    ("hub_refused", "sprint_tasks"): (
        "The board's planned sprints hold more tasks together than one change moves; nothing was "
        "changed. Archive some of them first with `agent-platform sprint archive --org <org_id> --sprint <sprint_id>`, "
        "then change the board again."
    ),
    ("hub_refused", "board_not_scrum"): (
        "Only a live board of mode Scrum has sprints; nothing was changed. Change the board's mode with "
        "`agent-platform board save --org <org_id> --board <board_id> --mode scrum` (admins)."
    ),
    ("hub_refused", "sprint_state"): (
        "The sprint is in another state than this takes: a planned sprint is started or archived, the active one "
        "completed. See its state with `agent-platform sprint show --org <org_id> --sprint <sprint_id>`."
    ),
    ("hub_refused", "sprint_closed"): ("A closed sprint is not changed any more; nothing was changed."),
    ("hub_refused", "sprint_archived"): (
        "The sprint or its board is archived; nothing was changed. Restore the sprint with "
        "`agent-platform sprint unarchive --org <org_id> --sprint <sprint_id>`."
    ),
    ("hub_refused", "sprint_full"): (
        "The sprint holds as many tasks as the platform allows (`limit`, every sub-task counted); nothing was changed. "
        "Plan the task into another sprint, or take tasks out with `agent-platform task plan --task <task_id> "
        "--backlog`."
    ),
    ("invalid_argument", "day_invalid"): (
        "A day is written `YYYY-MM-DD`, in the years 1900 to 2999; nothing was changed."
    ),
    ("invalid_argument", "sprint_needs_board_and_name"): (
        "A new sprint needs `--board` (a Scrum board) and `--name`; to change one, name it with `--sprint`."
    ),
    ("invalid_argument", "sprint_name_required"): (
        "The sprint has no name this tool can open: give `--name` with `--goal`; nothing was changed."
    ),
    ("invalid_argument", "sprint_name"): ("A sprint's name has 1 to 60 characters on one line; nothing was changed."),
    ("invalid_argument", "sprint_goal"): ("A sprint's goal has 1 to 1000 characters; nothing was changed."),
    ("invalid_argument", "points_out_of_range"): (
        "Story points are a whole number from 0 to `maximum`, or `none` to clear them; nothing was changed."
    ),
    ("invalid_argument", "plan_sprint_or_backlog"): (
        "`task plan` takes `--sprint` or `--backlog`, not both; nothing was changed."
    ),
    ("invalid_argument", "plan_nothing"): (
        "`task plan` needs `--sprint`, `--backlog` or `--points`; nothing was changed."
    ),
    ("hub_refused", "worklog_not_yours"): (
        "You may log, correct and void only your own work on a task you may write; another person's work needs an "
        "admin of the organization. Nothing was changed."
    ),
    ("invalid_argument", "duration_invalid"): (
        "A time is written like `2w 3d 4h 30m` (a day is 8 hours, a week 5 days) or as a number of minutes; nothing "
        "was changed."
    ),
    ("invalid_argument", "duration_out_of_range"): (
        "A work log is 1 minute to 168 hours (604800 seconds; `4w 1d` in the units of 8-hour days and 5-day weeks), "
        "an estimate 0 to 999999999 seconds; nothing was changed."
    ),
    ("invalid_argument", "adjust_twice"): (
        "`--remaining` sets the remaining estimate and `--leave` leaves it: name at most one of them; nothing was "
        "logged."
    ),
    ("invalid_argument", "note_length"): ("A note of a work log has 1 to 500 characters; nothing was logged."),
    ("invalid_argument", "started_invalid"): (
        "`--started` is a time like `2026-12-14T08:00:00.000Z` (UTC, with milliseconds); nothing was logged."
    ),
    ("invalid_argument", "remaining_without_void"): (
        "`task worklogs --remaining` goes only with `--void`; to set an estimate use `agent-platform task estimate "
        "--task <task_id> --remaining <time>`."
    ),
    ("invalid_argument", "start_invalid"): (
        "`--start` is no day the hub takes: give a calendar day `YYYY-MM-DD` of the years 1900 to 2999, or `none` to "
        "clear the start date."
    ),
    ("invalid_argument", "due_invalid"): (
        "`--due` is no day the hub takes: give a calendar day `YYYY-MM-DD` of the years 1900 to 2999, or `none` to "
        "clear the due date."
    ),
    ("hub_refused", "dates_order"): (
        "The start date would lie after the due date: nothing was changed. Give both dates in one command (`--start` "
        "and `--due`), or move the other date first; `agent-platform task dates --task <task_id>` shows both."
    ),
    ("invalid_argument", "window_invalid"): (
        "`--from` and `--to` go together: give both days of the window (at most 731 days), or neither for the 91 days "
        "from today."
    ),
    ("invalid_argument", "limit_invalid"): ("`--limit` takes 1 to 100 rows of a page."),
    ("invalid_argument", "from_invalid"): (
        "`--from` is no day the hub takes: give a calendar day `YYYY-MM-DD` of the years 1900 to 2999."
    ),
    ("invalid_argument", "to_invalid"): (
        "`--to` is no day the hub takes: give a calendar day `YYYY-MM-DD` of the years 1900 to 2999, not before "
        "`--from` and at most 731 days after it."
    ),
    ("invalid_argument", "preference_unknown"): (
        "`--set` takes `KEY=on` or `KEY=off` with a key that `agent-platform notifications settings` lists; nothing "
        "was changed."
    ),
    ("invalid_argument", "link_other_org"): (
        "The two tasks belong to different organizations, and a link joins two tasks of one organization only; "
        "nothing was changed."
    ),
    ("invalid_argument", "key_column_missing"): (
        "The file has no column for the key of the import (the topic's unique field, or the one `--key` names): every "
        "run would create every task again. Add the key column (or name it with `--map`), then run the import again."
    ),
    ("invalid_argument", "unique_taken"): (
        "Another task of the topic already holds this value of a unique field; choose another value, or find that task "
        "with `agent-platform task list --org <org_id> --topic <topic_id>`."
    ),
    ("invalid_argument", "unique_unchecked"): (
        "Another task of the topic has custom field values that cannot be opened with the keys held here, so whether "
        "it holds this unique value cannot be checked; nothing was changed. A member who holds that key (or that "
        "member's agent) can make the change."
    ),
    ("invalid_argument", "meta_locked"): (
        "The task's newest title and description cannot be opened with the keys held here (a key of an older epoch is "
        "missing), so they are not overwritten from an older version; nothing was changed. A member who holds that key "
        "(or that member's agent) can change them."
    ),
    ("invalid_argument", "fields_locked"): (
        "The task's custom fields cannot be opened with the keys held here (a key of an older epoch is missing), so "
        "they are not overwritten from here; a member who holds that key (or that member's agent) can change them."
    ),
    ("hub_refused", "author_not_writer"): (
        "The newest version of this record was written by an author this account does not accept now, so it does not "
        "verify and nothing is written over it. Look at the record's entry in `subscriptions list`, `mailbox list`, "
        "`github accounts` or `credentials list` and run the step it names as `next` (`agent-platform credentials "
        "rotate --force` re-signs what a replaced agent of this account wrote; a company account is connected again). "
        "Without a `next` the author may be removed or foreign, or the verdict waits for an organization log the hub "
        "does not serve now: list it again later, and remove and add the record only when it stays so."
    ),
    ("github_app_refused", "token_company"): (
        "A token of a GitHub account is no company account (ADR-681), so nothing was stored: register the "
        "organization's GitHub App instead - the same command with `--org <org_id> --app-id <app_id> --private-key "
        "<file>` (the setup guide is docs/github-app-company-identity.md). Only the operator's account is still stored "
        "through `--org` without `--app-id`."
    ),
    ("invalid_argument", "app_options"): (
        "A GitHub App as company account takes `--org <org_id> --app-id <id> --private-key <file>`, optionally "
        "`--client-id <id>`, `--installation <id>` (repeatable, at most 100) and `--identity <record>`, and none of "
        "`--token`, `--from-gh`, `--app`, `--signing-key`, `--device` or `--request`; `--private-key`, `--client-id` "
        "and `--installation` go only with `--app-id`."
    ),
    ("invalid_argument", "key_unreadable"): (
        "The file of `--private-key` cannot be read on this computer; check its path and its permissions."
    ),
    ("invalid_argument", "key_invalid"): (
        "The file of `--private-key` is no RSA private key in PEM (at most 8192 bytes): take the `.pem` file GitHub "
        "gave for the App (the App's settings, Private keys)."
    ),
    ("invalid_argument", "replace_reason"): (
        '`--replace` and `--reason "<why>"` go together: the reason is one line of 1 to 200 characters. With '
        "`--message` the page shows the reason in front of the message, and both together must fit the 500 characters "
        "of the request's message: shorten one of them."
    ),
    ("hub_refused", "mode_needs_instruction"): (
        "An agent inside a platform session cannot switch on a mode here: use the operation task.mode with a quote of "
        "the instruction, or work on without the mode and say in your last answer that it "
        "stayed off."
    ),
    ("hub_refused", "mode_stays_on"): (
        "An agent inside a platform session cannot switch the coordinator off while the task has an open pull "
        "request; nothing was changed. Work on with the mode: finish, commit and push the change, then end the turn; "
        "the hub gives the next job."
    ),
    ("hub_refused", "mode_needs"): (
        "The mode needs other modes that are off (`missing`, when the hub names them; `modes list` shows what each "
        "mode needs). Switch them on together, the needed ones first: `task mode on --task <task_id> --mode <needed> "
        "--mode <name>`, or with a new task `task create --mode <needed> --mode <name>`."
    ),
    ("not_found", "github_missing"): (
        "This account has no GitHub connection to release: connect it with `agent-platform github connect --from-gh` "
        "(or `--token -`), then run `agent-platform credentials release-github --wg <wg_id>` again."
    ),
    ("hub_refused", "github_changed"): (
        "A device stored a new version of the GitHub connection while the release was written; nothing was changed. "
        "Run the command again."
    ),
    ("hub_refused", "github_release_not_given_back"): (
        "The account did not become primary, and the release taken off for the move could not be given back: the "
        "connection is released to no workgroup. Release it again with `agent-platform credentials release-github "
        "--wg <wg_id>` for each workgroup in `wgs`."
    ),
    ("hub_refused", "github_release_not_moved"): (
        "The account is primary now, but its release could not be written: the connection is released to no "
        "workgroup. Release it again with `agent-platform credentials release-github --wg <wg_id>` for each "
        "workgroup in `wgs`."
    ),
    ("hub_refused", "dfx_debug_changed"): (
        "A new version of the DFX debug sign-in was stored while the release was written; nothing was changed. Run "
        "the command again."
    ),
    ("invalid_argument", "rows_invalid"): (
        "Rows of the file have errors (`rows`: the row numbers with their reasons), so nothing was written: run the "
        "same `task import` without `--apply` for the full report, correct the file and run it again with `--apply`."
    ),
    ("not_found", "mode_or_task"): (
        "The task or the mode is not known: check the task ID with `task list --wg <wg_id>` and the mode's name with "
        "`modes list`."
    ),
    ("not_found", "monitor_or_task"): (
        "This task is no monitor (it never had the mode `monitor`) or is not known: `monitor list` names the monitors "
        "you read; make a task a monitor with `task mode on --task <task_id> --mode monitor`."
    ),
    ("hub_refused", "monitor_off"): (
        "The task's monitor is off, so it takes no change: either the mode `monitor` is off - switch it on again with "
        "`task mode on --task <task_id> --mode monitor` - or the task is closed - reopen the task first."
    ),
    ("invalid_argument", "interval_invalid"): (
        "The interval of a monitor is seconds, or a number with s, m or h (for example 300, 90s, 5m, 1h), from 60 "
        "seconds to 24 hours. Nothing was sent; run the command again with such an interval."
    ),
    ("device_request_failed", "github_not_connected"): (
        "No GitHub connection may read this pull request: connect one with `agent-platform github connect --from-gh` "
        "or `agent-platform github connect --token -`, then run the command again."
    ),
    ("invalid_argument", "too_many_files"): (
        "At most 10 files go with one prompt or one drop into the window of a task; send the others separately."
    ),
    ("invalid_argument", "size_exceeded"): (
        "The file (`file`) is empty or larger than 32 MiB, the limit of an attachment; send a smaller one."
    ),
    ("invalid_argument", "file_unreadable"): (
        "The file (`file`) cannot be read on this computer; check its path and its permissions, then send it again."
    ),
    ("invalid_argument", "attach_invalid"): (
        "`--attach` (`file`) takes the path an attachment has in the workspace, `attachments/<event_id>/<n>-<name>` as "
        "listed below the prompt that carried it, or `<task_id>:attachments/<event_id>/<n>` for another task's prompt."
    ),
    ("invalid_argument", "attach_not_found"): (
        "No readable prompt of that task carries this attachment (`file`): pass the path exactly as listed below the "
        "prompt, and `<task_id>:` before it when the prompt belongs to another task than the hosted orchestrator's."
    ),
    ("invalid_argument", "attach_task_unknown"): (
        "There is no hosted orchestrator whose prompts carry the attachment: name the task, "
        "`--attach <task_id>:attachments/<event_id>/<n>`."
    ),
    ("invalid_argument", "file_refused"): (
        "The hub refused the file for good (the organisation's attachment quota, its size or the right to write the "
        "task); nothing was sent."
    ),
    ("device_request_failed", "not_joined"): (
        "The hub did not take this tool's end of the screen, also not at a second request: `hub_status` is its last "
        "answer (0: none; 403: the request had ended), `failure` the device's own word (`waiting`: none). The sandbox "
        "stays as it is; run the command again in a moment."
    ),
    ("device_request_failed", "timeout"): (
        "The session's device did not answer in time; do it again in a moment (`agent-platform task show --task "
        "<task_id>` shows whether the session still runs)."
    ),
    ("browser_failed", "action_failed"): (
        "The action did not work: `message` says why and `failed` shows the page as it is now; `steps` are those that "
        "ran before it. Correct the step and go on from there; the browser stays open."
    ),
    ("browser_failed", "no_browser"): (
        "The session has no open browser (`message`): it was closed or its idle time ran out. Open one, "
        "`agent-platform browser open`, or `agent-platform browser open --session <session_id>` in the same session."
    ),
    ("browser_failed", "step_invalid"): (
        "The device does not take this step: a value is missing, of the wrong form, or two of them exclude each other. "
        "See the command's `--help`, for several steps `agent-platform browser run --help`; nothing of the step ran."
    ),
    ("browser_failed", "refused"): "The device refused the step; `message` says why. Nothing of the step ran.",
    ("browser_failed", "answer_invalid"): (
        "The device sent an answer this tool does not know: update the tool, then run the command again."
    ),
    ("browser_failed", "not_offered"): (
        "The session's device did not take the request; `failure` says why: `no_session` (the session does not run "
        "there, or its task is not your user's), `timeout` (no answer in time), `upstream_unreachable` (the device "
        "could not reach the hub). Look at the session with `agent-platform session show --session <session_id>`, then "
        "run the command again; nothing ran."
    ),
    ("browser_failed", "conversation_ended"): (
        "The connection to the session's device ended before the answer came; `failure` is the device's word for it. "
        "`hub_status` is there when the hub refused this tool's end (0: no answer). With `may_have_run` true the step "
        "may have run: look at the page with `agent-platform browser snapshot --session <session_id>` before you "
        "repeat it. The browser stays open until its idle time."
    ),
    ("browser_failed", "session_not_started"): (
        "The sandbox did not start: `session_state` is how far it came and `failure` the platform's reason (for "
        "example `model_access_unavailable`: a session starts only for a user with access to a model, although no "
        "model works in it). `task_closed` says whether the task made for it is closed again."
    ),
    ("invalid_argument", "steps"): (
        "`browser run` reads a JSON list of 1 to 100 steps from stdin, for example "
        '`[{"do": "navigate", "url": "https://example.com"}, {"do": "click", "target": "text=Sign in"}]`. Nothing ran.'
    ),
    ("invalid_argument", "step_unknown"): (
        "The step (`step`, from 1) names no command in `do`: navigate, snapshot, click, hover, type, select, press, "
        "scroll, wait, screenshot, tabs, upload, download, evaluate or dialog. Nothing ran."
    ),
    ("invalid_argument", "step_field"): (
        "The step misses the fields `fields`, or has them although its command takes none of that name. Nothing ran."
    ),
    ("invalid_argument", "step_value"): (
        "A value of the step is missing, of the wrong kind, too long or out of range, or two that exclude each other "
        "are given: a click takes a target or a point (x 0-1279, y 0-799), navigate an address or a history step, a "
        "download a target or an address, wait at least one of text, gone, url or ms. Addresses begin with http:// or "
        "https://, and --idle is 60 to 3600. Nothing ran."
    ),
    ("invalid_argument", "step_file"): (
        "A step names a file by its plain name, and the command line names its path: `--file <path>` for each file to "
        "upload, each name once, 100 MiB together. Nothing ran."
    ),
    ("invalid_argument", "step_output"): (
        "A step that saves a file needs `--output <directory>` on the command line. Nothing ran."
    ),
    ("invalid_argument", "type_source"): (
        "`type` takes either a text or a vault item (`--item`, with `--field` for another field than `password`). "
        "Nothing ran."
    ),
    ("invalid_argument", "item_ended"): (
        "The vault item is revoked or expired, so it is not used. `agent-platform vault list` shows the items."
    ),
    ("invalid_argument", "item_url"): (
        "The vault item names no https address in its field `url`, so no site may get its value: set it with "
        "`agent-platform vault rotate --id <item_id> --merge` and the field `url` on stdin."
    ),
    ("invalid_argument", "item_field"): (
        "The vault item has no such text field to type; `fields` names those it has. Nothing ran."
    ),
    ("invalid_argument", "item_length"): (
        "This field of the vault item is empty or too long for the browser. It types at most 4096 characters, an emoji "
        "and every other character beyond U+FFFF counting as two, and sealed together with the item's `url` they are "
        "at most 24,576 bytes: a control character takes up to six, a line break, a quote or a backslash two. Nothing "
        "ran."
    ),
    ("invalid_argument", "generate"): (
        "`--generate` makes the password of a `login` item: a length of 12 to 256 characters that holds one of each "
        "kind that is not left out. `--symbols` takes printable characters that are no letter and no digit, and "
        "`--username`, `--url`, `--length`, `--without` and `--symbols` go only with `--generate`. Nothing was stored."
    ),
    ("device_request_failed", "upstream_error"): (
        "The session's device could not open the file or put it into the session's workspace; do it again, or attach "
        "the file to a prompt instead (`agent-platform task prompt --task <task_id> --file <path>`)."
    ),
    ("device_request_failed", "upstream_unreachable"): (
        "The session's device could not reach the hub, the session's VM or its guest; do it again in a moment."
    ),
    ("device_request_failed", "login_not_stored"): (
        "Nothing was stored: the device got no login of the account this subscription belongs to, most likely because "
        "another account was confirmed at the provider. Start the login again and confirm it with the subscription's "
        "own account. To give the subscription another account, name its address (`--email <address>` with the "
        "automatic login) or log in by hand, without the automatic login."
    ),
    ("device_request_failed", "login_not_usable"): (
        "Nothing was stored: the device got no usable login, or one of another account than expected. Start the login "
        "again and confirm it with the account it is meant for; a subscription that is stored already takes only its "
        "own account."
    ),
    # not `session_not_running`, which names a session `task prompt` starts again: the hosted orchestrator is started
    # only from the person's browser (ADR-082 §6.4, ADR-706 §10)
    ("no_device", "no_orchestrator"): (
        "Linking a Telegram account needs the hosted orchestrator, running, connecting or paused, on an execution "
        "device: start it on the page Orchestrator (`agent-platform orchestrator show` shows its status), "
        "then link again."
    ),
    ("invalid_argument", "invalid_token"): (
        "This is not a Telegram bot token: a token is the bot's number, a colon and 30 to 64 letters, digits, dashes "
        "or underscores, as @BotFather gives it. Take the whole token again and pass it on stdin to `agent-platform "
        "telegram connect` (never as an argument)."
    ),
    ("invalid_argument", "accounts_full"): (
        "The bot has the most linked Telegram accounts a bot may have: remove one with `agent-platform telegram "
        'unlink <telegram_user_id>` (or in the web, settings "Telegram"), then link again.'
    ),
    ("invalid_argument", "wait_needs_request"): (
        "`telegram link` answers the code at once, so the user can send it to the bot; nothing was sent. Run "
        "`agent-platform telegram link` without `--wait`, give the user the code, then follow the request with "
        "`agent-platform telegram link --request <request_id> --wait 60`."
    ),
    ("not_found", "no_telegram_bot"): (
        "No Telegram bot is connected, or the stored one cannot be opened: connect one with `agent-platform telegram "
        "connect --confirm-notice` (the token from @BotFather on stdin, after your user agreed to the notice) or in "
        'the web (settings "Telegram").'
    ),
    ("invalid_argument", "staged_name"): (
        "With files carried by the MCP tool `run` (`files`, `collect`, and always inside a platform session), an "
        "option that reads a file (`--file`, `--private-key`) names a key of `files` and an option that writes one "
        "(`--output`, `--out`) names a plain file name (letters, digits, `.`, `_`, `-`), never a path; write the "
        "option in full after the command and call again."
    ),
    ("invalid_argument", "output_too_large"): (
        "The command wrote more than the MCP tool `run` returns in one result (8 MiB): ask for less (a shorter "
        "`--seconds`, a window of a log with `--offset` and `--limit`) and call again."
    ),
    ("not_found", "credential"): (
        "The account holds no credential of this kind, so nothing was deleted: `agent-platform credentials list` shows "
        "those it holds."
    ),
    ("not_found", "subscription"): (
        "The account sees no subscription with this ID, so nothing was removed: `agent-platform subscriptions list` "
        "lists them with their IDs."
    ),
    ("not_found", "provider_key"): (
        "The hub holds no provider key of this kind, so nothing was removed: `agent-platform credentials provider "
        "list` shows those it holds."
    ),
    ("not_found", "github_identity"): (
        "The hub holds no GitHub account with this ID that you can see, so nothing was removed: `agent-platform github "
        "accounts` lists them with their IDs."
    ),
    ("not_found", "mailbox"): (
        "The account holds no mailbox with this ID, so nothing was deleted: `agent-platform mailbox list` lists them "
        "with their IDs."
    ),
    ("not_found", "account_not_linked"): (
        "This Telegram account is not linked to the bot: list the linked accounts with their Telegram IDs with "
        "`agent-platform telegram status`."
    ),
}


class PlatformError(Exception):
    """A failure with a code of `CODES` and extra fields, all of them printed (module docstring); `detail` keeps the
    `detail` of a hub refusal for the code that handles it (never printed). A field may be called `code` as well (the
    word of a device or of a cryptographic check)."""

    def __init__(self, code: str, /, **fields: object) -> None:
        if code not in CODES:
            raise ValueError(f"unknown error code {code}")
        self.code = code
        self.fields = fields
        self.detail: dict[str, object] = {}
        super().__init__(code)

    def to_json(self) -> dict[str, object]:
        org = self.fields.get("org_id")
        step = NEXT_FOR_REASON.get((self.code, str(self.fields.get("reason"))))
        if step is None:
            step = NEXT_FOR_ORG[self.code] if isinstance(org, str) and self.code in NEXT_FOR_ORG else NEXT[self.code]
        if self.code == "not_in_session":
            # the commands a session allows, read from the relay's tables (no copy here to drift from them); imported
            # here because the relay imports this module
            from agent_platform import relay  # noqa: PLC0415

            step = relay.not_in_session_next()
        if isinstance(org, str):
            # a failure of one organization's command names that organization in every command of its `next`, so a
            # follow-up never resolves to another organization of the caller (ADR-418 as amended, `for_org`)
            step = step.replace("<org_id>", org)
        return {"ok": False, "error": self.code, "next": step, **self.fields}


def unanswered(error: PlatformError) -> bool:
    """Whether the tool got no answer of the hub: no connection (`hub_unreachable`) or none in time (`hub_timeout`,
    `agent_platform.hub.no_answer`). Every place that retries, waits or keeps something after a lost answer asks this,
    so that the two codes differ only in what they tell the user."""
    return error.code in ("hub_unreachable", "hub_timeout")


@contextmanager
def for_org(org: str) -> Iterator[None]:
    """Every failure of a command of `org` names it (`org_id`), so the `next` of the failure names `--org <org>` in its
    commands (`PlatformError.to_json`, `NEXT_FOR_ORG`) and never resolves to another organization of the caller
    (ADR-418 as amended: the KAS login's commands and `subscriptions mailbox --from-kas` of an organization;
    `subscriptions org-rotate` names it only in the failures this change adds, `orgsubs.NAMED_FAILURES`)."""
    try:
        yield
    except PlatformError as error:
        error.fields.setdefault("org_id", org)
        raise
