"""The closed list of error codes of the agent tool and their next steps (11-agent-access.md sections 8.1, 8.4).

Every failure ends as `{"ok": false, "error": <code>, "next": <text>}`. The texts come from this module only, never
from the hub. `PlatformError` may carry extra fields whose values are themselves codes of closed lists (a hub error
code of `agent_runner.sync.codes`, a crypto code of `agent_runner.crypto.errors`), never free text.
"""

from __future__ import annotations

NEXT: dict[str, str] = {
    "not_paired": (
        "Run `agent-platform pair --hub <url>` on the computer where the user's browser runs (add `--remote` when "
        "this agent runs on another computer). Without a user: `agent-platform register --own-account` with an "
        "invitation, or `agent-platform recover --hub <url>` with the recovery code of an account of your own."
    ),
    "agent_revoked": (
        "The user disconnected this agent or approved another agent as main orchestrator. Pair again only if the "
        "user asks for it. An account of your own (no passkey): take it back with `agent-platform recover --hub "
        "<url>` and its recovery code."
    ),
    "hub_unreachable": "Check the network connection and the hub address, then run the command again.",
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
    "pairing_failed": (
        "Pair again; the confirmation did not match this agent (or the code from the page was wrong). Ask the user "
        "for a new connection; on an account of an agent alone its agent confirms again with "
        "`agent-platform agents confirm`."
    ),
    "claude_login_missing": "Claude Code is not logged in on this computer; run `agent-platform claude setup-token`.",
    "claude_login_expired": (
        "Use Claude Code once, then run `agent-platform claude sync`, or run `agent-platform claude setup-token`."
    ),
    "claude_cli_missing": "Install Claude Code (the `claude` program) or set AGENT_PLATFORM_CLAUDE.",
    "claude_account_unreadable": (
        "The provider's profile of this computer's Claude Code token could not be read (network or provider), so "
        "nothing was stored; run `agent-platform claude sync` again in a few minutes."
    ),
    "subscription_duplicate_account": (
        "This computer's Claude Code is signed in with an account that is already a subscription of one of your "
        "organizations, so it is not stored as an own subscription (it would spend the same quota twice and first). "
        "Nothing to do: the organization's subscription serves your sessions. An own subscription needs another "
        "account in Claude Code; an older copy is marked `duplicate` in `agent-platform subscriptions list` and is "
        "removed with `agent-platform subscriptions remove --id <id>`."
    ),
    "github_login_missing": (
        "This computer has no GitHub CLI login: run `gh auth login` (or set AGENT_PLATFORM_GH to the `gh` program), "
        "then `agent-platform github connect --from-gh` again; or pipe a token: "
        "`printf '%s' \"$TOKEN\" | agent-platform github connect --token -`."
    ),
    "setup_token_failed": (
        "Run `agent-platform claude setup-token` again and ask the user to authorize in the browser. Without a person: "
        "`agent-platform claude connect` takes this computer's Claude Code login, or store an API key "
        "(`agent-platform credentials set-api-key`)."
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
        "This account has a passkey: only its person approves a new main orchestrator (with the passkey, "
        "`agent-platform pair --remote` and the link and code given to the person). `recover` and `agents confirm` "
        "work for an account of an agent alone."
    ),
    "not_in_session": (
        "This agent runs as the main orchestrator inside a platform session: it reaches the hub only through the "
        "session's relay and cannot pair, register, recover or log in here. Use the other commands."
    ),
    "invalid_argument": "Check the command line (`agent-platform <command> --help`).",
    "state_damaged": ("The state directory has a wrong mode, owner or a symlink; fix it or remove it and pair again."),
    "internal": "An unexpected error happened; run the command again.",
    "mac_unsupported": (
        "This Mac cannot be an execution device (see `reason`); when `opened` is true the settings that fix it are "
        "open: tell the user in one sentence what to do there, then run the command again."
    ),
    "release_unavailable": (
        "The hub offers no runner package this tool trusts (see `reason`); update this tool (run the lines of "
        "`agent-platform guide --topic install-tool` again) and run the command again, or ask the operator of the "
        "platform to publish a release."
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
        "The pull request has no merge conflict to fix (see `reason`): `checking` means GitHub is still computing it, "
        "run the command again in a few seconds; `fork` means its branch lives in another repository, which is not "
        "supported; `clean`, `closed`, `merged` or a code such as `not_found` need nothing. `--anyway` sends the "
        "instruction without this check."
    ),
    "tmux_missing": (
        "This Mac has no tmux: run `agent-platform local install`, which installs it with Homebrew; without Homebrew "
        "install Homebrew (https://brew.sh) first."
    ),
    "local_unavailable": (
        "The local session could not be started on this Mac (see `reason`): `socket_dir_unsafe` means the directory "
        "/tmp/dfx-agent-<uid> belongs to another account or is open to others - remove it and run the command again; "
        "`tmux_failed` means tmux did not start the session - the task says so; `claude_missing` means there is no "
        "`claude` on the PATH - install Claude Code and run the command again."
    ),
    "kas_refused": (
        "The KAS API of the mail provider refused the stored KAS login or answered in a form this tool does not read "
        "(see `reason`), so nothing was changed. Check the login with `agent-platform credentials list` and store it "
        "again with `agent-platform credentials set-kas --login <login>` (password on stdin); `unreachable` means "
        "the provider could not be reached: run the command again later."
    ),
    "kas_incomplete": (
        "At least one subscription failed (see `subscriptions`: `result` `failed` with its `reason`); the others are "
        "done. `kas_<code>` with `password_replaced` false: the provider refused the new password, the mail account is "
        'unchanged; with `password_replaced` "unknown" (`kas_unreachable`, `kas_response_invalid`, `kas_fault`) the '
        "provider may have replaced it already, run the command again with `--id` to set a known one. `store_failed`: "
        "the password was replaced at the provider but not stored, run the command again with `--id`. `check_failed` "
        "or `check_unfinished`: the mailbox is stored but a device could not sign in to it yet; check it with "
        "`agent-platform subscriptions mailbox --id <subscription_id> --check`."
    ),
}
CODES = frozenset(NEXT)
# A different next step for one reason of a code (the texts are fixed here as well).
NEXT_FOR_REASON: dict[tuple[str, str], str] = {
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
        "connected although it kept nothing. Ask your user to disconnect it in the settings (Connected agents), "
        "then pair again."
    ),
    ("invalid_argument", "org_ambiguous"): (
        "More than one organization fits (`orgs` names them when known): name one with `--org <org_id>` and, for "
        "another workgroup than its default one, `--wg <wg_id>`. `agent-platform org list` shows their names; in a "
        "terminal `agent-platform local install` asks."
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
    ("invalid_argument", "human_only"): (
        'A check for humans is done by a person: the user clicks into the picture in the web ("Meine Abos") or takes '
        "the screen over with `agent-platform vnc`, both with this tool signed in as the user; an agent may only give "
        "the automation up (`subscriptions check --relay`)."
    ),
    ("invalid_argument", "owner_only"): (
        "This command replaces passwords at the mail provider, so only the account's own identity runs it: run it with "
        "this tool holding that identity (`agent-platform status` names the mode), not with an agent identity of its "
        "own."
    ),
    ("invalid_argument", "kas_missing"): (
        "No KAS login is stored: store it once with `printf '%s' \"$KAS_PASSWORD\" | agent-platform credentials "
        "set-kas --login <login>`, then run the command again."
    ),
    ("invalid_argument", "kas_target"): (
        "`--all-missing` and `--dry-run` go only with `--from-kas`. Name exactly one target of `--from-kas`: "
        "`--id <subscription_id>` or `--all-missing`; no other mailbox option, `--clear` or `--check` goes with it."
    ),
    ("invalid_argument", "kas"): (
        "The KAS login is 1 to 32 lower case letters and digits (`--login`), the password 1 to 1024 characters on "
        "stdin."
    ),
    ("invalid_argument", "vnc_target"): (
        "Name exactly one screen: `--login <request_id>` (a Claude login waiting for a check for humans), "
        "`--session <session_id>` or `--task <task_id>` (an open platform browser)."
    ),
    ("tmux_missing", "window_tmux"): (
        "This Mac has no tmux, which the window of a cloud task needs: run `agent-platform window install`, which "
        "installs it with Homebrew; without Homebrew install Homebrew (https://brew.sh) first."
    ),
    ("tmux_missing", "window_no_homebrew"): (
        "This Mac has neither tmux nor Homebrew: install Homebrew (https://brew.sh), then run "
        "`agent-platform window install` again."
    ),
    ("tmux_missing", "window_brew_failed"): (
        "`brew install tmux` did not finish: run it in a terminal to see why, then run `agent-platform window install` "
        "again."
    ),
    ("local_unavailable", "window_socket_dir_unsafe"): (
        "The window could not be opened on this Mac: the directory /tmp/dfx-agent-<uid> belongs to another account or "
        "is open to others - remove it and run the command again. The task on agent.dfx.swiss is not affected."
    ),
    ("no_device", "session_not_running"): (
        "The session runs on no device now; start it again (`agent-platform task prompt`) and run the command again."
    ),
    ("hub_refused", "hub_outdated"): (
        "The hub does not support this yet (custom fields, labels, saved views, links or the import of ADR-455); "
        "nothing was changed. Run the command again once the platform is updated."
    ),
    ("not_found", "topic_unknown"): (
        "The organization has no topic with this ID: find it with `agent-platform topic list --org <org_id>`, or "
        "create one with `agent-platform topic create`."
    ),
    ("not_found", "link_unknown"): "The link is not known: list the task's links with `agent-platform task links`.",
    ("invalid_argument", "scan_incomplete"): (
        "The tool reads at most a bounded number of task events at once and stopped before it had seen all it needs "
        "(see `read`), so it changed and answered nothing: narrow the command (a workgroup, a topic, a status) and run "
        "it again."
    ),
    ("hub_refused", "link_exists"): (
        "The two tasks are linked with this kind already, in this direction or the other way round (every kind refuses "
        "the reverse pair): see `agent-platform task links --task <task_id>`; nothing was changed."
    ),
    ("hub_refused", "link_limit"): (
        "The task has as many links as the platform allows: remove one it no longer needs with "
        "`agent-platform task unlink --task <task_id> --link <link_id>`, then link again."
    ),
    ("invalid_argument", "key_empty"): (
        "A row of the import has no value in the key column, so it could not be matched to a task and would create a "
        "new one on every run: fill in the key (or choose another key with `--key`), then run the import again."
    ),
    ("invalid_argument", "key_column_missing"): (
        "The topic has one unique field, the key of the import, and the file has no column for it: every run would "
        "create every task again. Add the key column (or name it with `--map`), then run the import again."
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
    ("hub_refused", "mode_needs_instruction"): (
        "An agent inside a platform session cannot switch on a mode; ask the person, or use the operation task.mode "
        "with a quote of the instruction."
    ),
    ("hub_refused", "mode_needs"): (
        "The mode needs other modes that are off (`missing`, when the hub names them; `modes list` shows what each "
        "mode needs). Switch them on together, the needed ones first: `task mode on --task <task_id> --mode <needed> "
        "--mode <name>`, or with a new task `task create --mode <needed> --mode <name>`."
    ),
    ("invalid_argument", "rows_invalid"): (
        "Rows of the file have errors (`rows`: the row numbers with their reasons), so nothing was written: run the "
        "same `task import` without `--apply` for the full report, correct the file and run it again with `--apply`."
    ),
    ("not_found", "mode_or_task"): (
        "The task or the mode is not known: check the task ID with `task list --wg <wg_id>` and the mode's name with "
        "`modes list`."
    ),
    ("device_request_failed", "github_not_connected"): (
        "No GitHub connection may read this pull request: connect one with `agent-platform github connect --from-gh` "
        "or `agent-platform github connect --token -`, then run the command again."
    ),
}


class PlatformError(Exception):
    """A failure with a code of `CODES` and extra fields (codes of closed lists only); `detail` keeps the `detail` of a
    hub refusal for the code that handles it (never printed)."""

    def __init__(self, code: str, **fields: object) -> None:
        if code not in CODES:
            raise ValueError(f"unknown error code {code}")
        self.code = code
        self.fields = fields
        self.detail: dict[str, object] = {}
        super().__init__(code)

    def to_json(self) -> dict[str, object]:
        step = NEXT_FOR_REASON.get((self.code, str(self.fields.get("reason"))), NEXT[self.code])
        return {"ok": False, "error": self.code, "next": step, **self.fields}
