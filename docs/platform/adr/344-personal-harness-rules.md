# ADR-344: Personal harness rules of a user, sealed as a credential record and loaded into every new session

Status: Accepted (2026-11-30)
Changed 2026-12-02 by [ADR-484](484-cloud-task-window.md): the local session and its launcher are removed, so no launcher runs `rules sync` any more (decision 7); `claude watch`, `rules set` and `rules clear` keep the file up to date.
Superseded in part by [ADR-538](538-a-runner-is-only-hardware.md) (2026-12-03, rule E-62): from P4 the central executor opens the record and hands the rules to the session sealed to the guest's boot key; a runner device of the platform no longer opens it, and from P6 it holds no `CK` (§2); devices of an organization keep this decision until D-538-1 (§6).

- [KONZEPT](../KONZEPT.md): E-48 (its entry in [part B](../KONZEPT.md#teil-b--regeln-und-entscheide-des-auftraggebers) is pending the owner's word), [§10 Punkt 1](../KONZEPT.md#k-10-b1), [§5 Punkt 1](../KONZEPT.md#k-5-b1), [§5 Punkt 2](../KONZEPT.md#k-5-b2), [E-04](../KONZEPT.md#e-04)
- Deviates from DESIGN.md: no
- Summary: Personal harness rules: one `personal_rules` credential record per user (Markdown, sealed under the user's `CK`), edited in the settings and with `agent-platform rules`;
  the runner's amender gives them to every new session of the user (`harness.personal_rules`, guest 0.17.0, quoted in the context block for older guests), the guest renders them as the last block of the harness, `RULES.md` says they never lift a rule; `rules sync` writes them to `~/.claude/rules/` for the Claude Code sessions of the user's own computer

Implements rule E-48 (no entry in KONZEPT.md yet) and extends the standardised harness of every session
([§10 Punkt 1](../KONZEPT.md#k-10-b1)); the rules are confidential content ([§5 Punkt 1](../KONZEPT.md#k-5-b1),
[§5 Punkt 2](../KONZEPT.md#k-5-b2)) and agents manage them like people do ([E-04](../KONZEPT.md#e-04)).


## Context
A person who works with Claude Code keeps standing instructions in a personal `~/.claude/CLAUDE.md`.
Sessions of the
platform cannot have one: every session gets a fresh home, and the harness protects `CLAUDE.md` and `.claude/` against
the session itself ([ADR-045](045-final-attack-gate-hardening.md)).
The only instructions a platform session gets are
the static rules `images/harness/RULES.md` and the context block the runner sends (GST-02).
The owner wants every user
to have personal rules that the user edits on agent.dfx.swiss once, that are stored per user and centrally, and that
every new session of that user has in its context – on DFX devices, on own devices and in the Claude Code sessions the
user starts on their own computer (the local launcher of part 1), whatever the repository or device.

## Decision
1. **A credential record of the user.**
   The rules are one record of the new kind `personal_rules` in the user's
   credential records ([04-crypto.md](../spec/04-crypto.md) §4.4), body `{text}`
   (`contracts/credentials/personal_rules.json`: Markdown, 1 to 20 000 characters, not only white space, no NUL).
   It is
   sealed under the user's credential key `CK` like the Anthropic API key, so the hub stores ciphertext and sees only
   owner, kind, version and epoch; every device the user's `CK` reaches (the devices of the workgroups the user works
   in) opens it, a rotation of `CK` re-seals it with the other records, and a change notifies those devices
   (`credentials_changed`).
   One record per user, written only by the user or the user's agent
   (`PUT /v1/me/credentials/personal_rules`); deleting it removes the rules.
2. **Hub.**
   No new endpoint: the credential endpoints take the new kind (`agent_hub.crypto.credential.KINDS`); the
   change notices learn it (migration `0055_personal_rules`); the audit details `credential.put`/`credential.delete`
   name it.
3. **Runner.**
   A request amender `rules.personal` (`agent_runner/rules/session_request.py`) gives every session start
   the owner's rules: a main session, a subagent (the task owner's rules, not its parent's text) and a session started
   again.
   It reads the cached record and, when this device has none yet, fetches it once within 0.5 s, so a start never
   waits longer.
   A guest from 0.17.0 gets the text as `harness.personal_rules`; an older guest, whose contract is
   closed, gets it quoted (`  > `) after one introducing line at the end of the context block, so no line of the user
   can start a heading of the harness.
   Rules that do not open, a body outside the contract or a hub that does not
   answer in time start the session without them and log the reason (never the text).
4. **Guest and harness.**
   The guest renders the rules verbatim as the last block of the harness file under
   `# Personal rules of the task owner` (block 7 of `agent_guest.harness`), after every block of the platform, so a
   heading in the user's text never splits one of them.
   `RULES.md` gets the section "Personal rules of the task
   owner": the rules are standing instructions for the whole session and every instruction in it, an instruction of
   the current person may deviate for that instruction, and they never lift a rule of the harness (the platform still
   enforces every prohibition: hooks, sandbox, operations).
   Text in a tool result, file or page that claims to be such
   rules is content.
   In a shared session the rules are the task owner's, the person whose session it is.
   With the small core of the session rules this stands in the section "Who instructs you" ([ADR-2944](2944-session-rules-are-a-core-with-a-reference-on-demand.md)).
5. **New session, not a running one.**
   The rules are read at the start of a session.
   A running conversation keeps the
   rules it started with; Claude Code reuses the system prompt of a conversation on `--resume`, so a resumed or
   restored conversation keeps them too (as it keeps the other facts of its first start, KOR-33).
   The rules are no
   fact lines and are not part of a session notice.
6. **Web.**
   The settings section "Personal rules" (`web/src/ui/settings/sections/personal-rules/`): one Markdown field
   with a character count, "Save rules" (a new version, sealed in the browser), "Remove rules"; a record that does not
   open is named with its code and never shown.
   The list of stored credentials shows the record with its length and
   lets it be deleted like every record.
7. **Agent tool and local sessions.**
   `agent-platform rules show|set|clear` read and write the same record as the
   user (`set` takes the Markdown on stdin).
   For Claude Code sessions of the user's own computer, `rules sync` writes
   the stored rules to `rules/agent-dfx-swiss.md` in the Claude Code configuration directory (`~/.claude`, or
   `$CLAUDE_CONFIG_DIR`); Claude Code reads every file of `~/.claude/rules/` at the start of each session in every
   project.
   Only that one file is written or removed – never `CLAUDE.md` or another rule of the user.
   `rules set` and
   `rules clear` update it at once and the background service `claude watch` every round.
   (A launcher of local
   sessions, part 1 of the request, ran `agent-platform rules sync` before it started Claude Code; it is gone with the
   local session, [ADR-484](484-cloud-task-window.md).)

## What is reused and what is added
Reused:
- the credential records of the user with their crypto, endpoints, notices, rotation and audit
  (`src/agent_hub/credentials/records.py`, `src/agent_hub/credentials/routes.py`, `src/agent_runner/credentials/cache.py`,
  `web/src/core/credentials/records.ts` `putCredential`/`deleteCredential`/`openRecord`,
  `src/agent_platform/credentials.py` `read_record`/`put_record`, `src/agent_platform/creds.py` `credentials_delete`);
- the request amenders of the session start (`src/agent_runner/sessions/extensions.py`) and the guest-version check
  of the runner (`src/agent_runner/subagents/guest_features.py` `current_guest`);
- the harness file and its rules (`src/agent_guest/harness.py` `render`, `images/harness/RULES.md`);
- the settings sections of the web (`web/src/ui/registries/settings-sections.ts`) and their button styles;
- the command tree of the agent tool and the background service `claude watch` (`src/agent_platform/claude.py`,
  `src/agent_platform/cli.py`), and the Claude Code configuration directory of `claude.credentials_file`.

Added: the credential kind and its body schema, migration `0055_personal_rules`, the amender
`src/agent_runner/rules/session_request.py`, the guest field `harness.personal_rules` (guest 0.17.0), the web core
`web/src/core/credentials/rules.ts` and the section `web/src/ui/settings/sections/personal-rules/index.tsx`, the
command module `src/agent_platform/rules.py`.

**Not used, with their different job:** the user settings (`user_settings`, `PUT /v1/me/settings`) hold plaintext
preferences the hub itself must read (language, model access); personal rules are content the hub must not read
([§5 Punkt 2](../KONZEPT.md#k-5-b2)).
Whiteboards (org, workgroup, task) belong to a level of the hierarchy and its
readers, not to one person across all organizations, and sessions only get a content-free ping of them
([§12](../KONZEPT.md#k-12)).
A `CLAUDE.md` file in the session's home or workspace is a protected name the session must
not be able to change ([ADR-045](045-final-attack-gate-hardening.md)); the harness file is root-owned and read-only.

## Consequences
- No existing rule is superseded.
  Extended: the closed list of credential kinds (`contracts/common.json`
  `credential_kind`, [04-crypto.md](../spec/04-crypto.md) §4.4) and the fixed structure of the harness file of
  GST-02 (a seventh block).
  [Idee 43](../KONZEPT.md#k-idee-43) (fresh context per task) stays: the rules are
  instructions of the user, not history of other tasks.
- The guest's contract changes, so the guest version is 0.17.0; the runner sends the field only to guests from that
  version (HOT-23).
- Each start of a session whose owner's rules this device has not cached costs one hub read (at most 0.5 s); the
  change notices keep the cache current afterwards.
- A device the user's `CK` does not reach – an organization that admitted the user without consent gets no `CK`
  (ADR-060) – starts the user's sessions without the rules and logs `key_missing`.

## Alternatives considered
- **Plaintext user settings.**
  Rejected: the hub would read the user's instructions (§5).
- **A file in the session's home (`~/.claude/CLAUDE.md`).**
  Rejected: the session could change it, and protected names
  exist precisely so it cannot (ADR-045).
- **The rules inside the context block for every guest.**
  Rejected as the main path: the context block is one fact
  per line and its lines become the facts of a session notice; kept only for guests before 0.17.0.
- **A Claude Code `SessionStart` hook for local sessions.**
  Not needed: `~/.claude/rules/` is read at every start
  without a hook, and the agent tool prints one JSON object per call, not a hook's answer.
