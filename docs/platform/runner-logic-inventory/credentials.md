# Runner logic inventory: credentials, logins, keys and organizations

## Modules

`src/agent_runner/credentials/__init__.py` | none - empty package marker
`src/agent_runner/credentials/acting.py` | CR-01, CR-02, CR-03, CR-04
`src/agent_runner/credentials/cache.py` | CR-05, CR-06, CR-07
`src/agent_runner/credentials/hints.py` | none - carries hub hint
`src/agent_runner/credentials/identities.py` | CR-08, CR-09, CR-10
`src/agent_runner/credentials/reconcile.py` | none - carries `credentials_changed`
`src/agent_runner/credentials/released.py` | CR-13
`src/agent_runner/credentials/session_state.py` | CR-01
`src/agent_runner/credentials/subscriptions.py` | CR-09, CR-11, CR-12, CR-60
`src/agent_runner/login/__init__.py` | none - empty package marker
`src/agent_runner/login/automation.py` | CR-20
`src/agent_runner/login/capture.py` | none - helper script only
`src/agent_runner/login/full_login.py` | CR-22
`src/agent_runner/login/mailcode.py` | CR-24
`src/agent_runner/login/memory.py` | CR-21
`src/agent_runner/login/pages.py` | CR-25
`src/agent_runner/login/profile.py` | CR-26
`src/agent_runner/login/pty.py` | none - PTY process mechanics
`src/agent_runner/login/relay.py` | CR-21
`src/agent_runner/login/requests.py` | CR-14, CR-15, CR-16, CR-17, CR-18, CR-19, CR-60
`src/agent_runner/login/sandbox.py` | CR-17
`src/agent_runner/login/screen.py` | none - terminal emulation only
`src/agent_runner/login/setup_token.py` | none - screen parsing only
`src/agent_runner/login/slots.py` | CR-21
`src/agent_runner/login/unattended.py` | CR-23, CR-60
`src/agent_runner/dfxkeys/__init__.py` | none - docstring only
`src/agent_runner/dfxkeys/issuer.py` | CR-27, CR-28, CR-29, CR-30, CR-31
`src/agent_runner/dfxkeys/openrouter.py` | CR-31
`src/agent_runner/dfxkeys/reconcile.py` | CR-27
`src/agent_runner/dfxkeys/tasks.py` | CR-30
`src/agent_runner/dfxdebug/__init__.py` | none - docstring only
`src/agent_runner/dfxdebug/access.py` | CR-32
`src/agent_runner/dfxdebug/client.py` | none - transport, 30 s timeout
`src/agent_runner/dfxdebug/dto.py` | CR-34
`src/agent_runner/dfxdebug/executors.py` | CR-34
`src/agent_runner/dfxdebug/limits.py` | CR-33
`src/agent_runner/dfxdebug/op_prechecks.py` | CR-32, CR-33
`src/agent_runner/billing/__init__.py` | none - empty package marker
`src/agent_runner/billing/meter.py` | CR-35, CR-36
`src/agent_runner/billing/pause.py` | CR-37, CR-38
`src/agent_runner/billing/reconcile.py` | CR-37
`src/agent_runner/billing/state.py` | CR-39
`src/agent_runner/billing/tasks.py` | CR-35
`src/agent_runner/mail/__init__.py` | none - docstring only
`src/agent_runner/mail/executors.py` | CR-42
`src/agent_runner/mail/mailboxes.py` | CR-40, CR-41
`src/agent_runner/mail/reader.py` | CR-42
`src/agent_runner/central/__init__.py` | none - docstring only
`src/agent_runner/central/renewals.py` | none - the central executor's code and the hand-over to it (ADR-538 step P2): a runner device seals and sends a pending renewal and carries out the hub's answer; nothing is chosen
`src/agent_runner/central/role.py` | none - reads the hub's flag and the root-signed central certificates, which it checks against the verified platform log and the device's own keys (a cryptographic check, ADR-820 section 3 item 3); whether this installation is a central executor follows from that check alone, with no setting of its own
`src/agent_runner/mail/rules.py` | none - the rules between the fields of the writing mail operations (format, bound: at most 50 recipients, the schema's own bound)
`src/agent_runner/mail/writer.py` | none - carries out `mail.draft`, `mail.send` and `mail.label` of the central executor after the hub decided the use (`mail.use`, rule E-76: `mailboxes.use`); the folder by its special-use flag, else its usual name, reads the mailbox, which only the executing side may (content the hub must not read, E-76); `TIMEOUT_SECONDS` transport
`src/agent_runner/cfpages/__init__.py` | none - docstring only
`src/agent_runner/cfpages/access.py` | CR-43
`src/agent_runner/cfpages/blake3.py` | none - hash function only
`src/agent_runner/cfpages/client.py` | CR-45
`src/agent_runner/cfpages/executors.py` | CR-44, CR-45
`src/agent_runner/cfpages/files.py` | CR-46
`src/agent_runner/cfpages/op_prechecks.py` | CR-43
`src/agent_runner/orgs/__init__.py` | none - empty package marker
`src/agent_runner/orgs/audit.py` | none - reports refusals only
`src/agent_runner/orgs/book.py` | CR-47, CR-48, CR-49, RV-03
`src/agent_runner/orgs/db.py` | none - store session helper
`src/agent_runner/orgs/keys.py` | CR-50
`src/agent_runner/platformjoin/__init__.py` | none - docstring only
`src/agent_runner/platformjoin/reconcile.py` | CR-51
`src/agent_runner/platformkey/__init__.py` | none - empty package marker
`src/agent_runner/platformkey/reconcile.py` | CR-52
`src/agent_runner/platformkey/sync.py` | CR-52, CR-53
`src/agent_runner/enroll/__init__.py` | none - empty package marker
`src/agent_runner/enroll/cli.py` | CR-54
`src/agent_runner/enroll/org.py` | CR-54
`src/agent_runner/enroll/platform.py` | CR-54
`src/agent_runner/identity.py` | CR-54
`src/agent_runner/registry.py` | none - extension discovery only (the reconcile step order is a code constant, the same on every device of one release)
`src/agent_runner/crypto/__init__.py` | none - docstring only
`src/agent_runner/crypto/accesskey.py` | none - format and signatures
`src/agent_runner/crypto/aead.py` | none - AES-GCM primitive
`src/agent_runner/crypto/agent.py` | none - format and signatures
`src/agent_runner/crypto/attachment.py` | none - format, contract bounds
`src/agent_runner/crypto/browserframe.py` | none - format, contract bounds
`src/agent_runner/crypto/bundle.py` | none - format only
`src/agent_runner/crypto/context.py` | none - format, contract bounds
`src/agent_runner/crypto/credential.py` | none - format (`KINDS` list)
`src/agent_runner/crypto/dedupe.py` | CR-58
`src/agent_runner/crypto/encoding.py` | none - encodings only
`src/agent_runner/crypto/enroll.py` | none - signed text only
`src/agent_runner/crypto/errors.py` | none - error codes
`src/agent_runner/crypto/event.py` | none - format, contract bounds
`src/agent_runner/crypto/fields.py` | none - field checks
`src/agent_runner/crypto/hpke.py` | none - HPKE primitive
`src/agent_runner/crypto/identity.py` | none - proof and code format
`src/agent_runner/crypto/ids.py` | none - UUIDv7 only
`src/agent_runner/crypto/invite.py` | none - code and package format
`src/agent_runner/crypto/kdf.py` | none - key derivations
`src/agent_runner/crypto/keys.py` | none - key formats, verification
`src/agent_runner/crypto/method.py` | none - signed text only
`src/agent_runner/crypto/opaque.py` | none - OPAQUE protocol wrapper
`src/agent_runner/crypto/platformkey.py` | CR-52, CR-53
`src/agent_runner/crypto/prnotice.py` | none - sealed notice format
`src/agent_runner/crypto/recovery.py` | none - code and proof format
`src/agent_runner/crypto/request.py` | none - envelope format
`src/agent_runner/crypto/runlog.py` | none - format, contract bounds
`src/agent_runner/crypto/signed.py` | none - sealed object shape
`src/agent_runner/crypto/storage.py` | none - local sealing only
`src/agent_runner/crypto/vectors.py` | none - test vectors only
`src/agent_runner/crypto/wrap.py` | none - wrap format only
`src/agent_runner/crypto/agents/__init__.py` | none - docstring only
`src/agent_runner/crypto/agents/vectors.py` | none - test vectors only
`src/agent_runner/crypto/contexts/__init__.py` | none - empty package marker
`src/agent_runner/crypto/contexts/vectors.py` | none - test vectors only
`src/agent_runner/crypto/methods/__init__.py` | none - docstring only
`src/agent_runner/crypto/methods/vectors.py` | none - test vectors only
`src/agent_runner/crypto/log/__init__.py` | none - docstring only
`src/agent_runner/crypto/log/batch.py` | CR-59
`src/agent_runner/crypto/log/catchup.py` | CR-57
`src/agent_runner/crypto/log/entries.py` | none - entry formats, hashes
`src/agent_runner/crypto/log/events.py` | CR-56
`src/agent_runner/crypto/log/platform.py` | CR-55
`src/agent_runner/crypto/log/rotation.py` | CR-55, CR-59
`src/agent_runner/crypto/log/state.py` | CR-55
`src/agent_runner/crypto/log/vectors.py` | none - test vectors only
`src/agent_runner/crypto/log/verify.py` | CR-55
`src/agent_runner/crypto/log/wraps.py` | CR-57

## Items

### CR-01  The acting user of a turn is worked out and kept on the device
- where: `src/agent_runner/credentials/acting.py` `prompt_accepted` (162), `instruction_accepted` (267), `turn_ended` (284), `stamp` (288), `continuation` (185); `src/agent_runner/credentials/session_state.py` `observe` (20)
- names: `agent_runner.credentials.acting:prompt_accepted`, `agent_runner.credentials.acting:instruction_accepted`, `agent_runner.credentials.acting:turn_ended`, `agent_runner.credentials.acting:stamp`, `agent_runner.credentials.acting:turn_actor`, `agent_runner.credentials.acting:continuation`, `agent_runner.credentials.acting:TURN_ACTOR`, `agent_runner.credentials.acting:CAUSES`,
  `agent_runner.credentials.session_state:observe`
- kind: local-state, policy-check
- decides: which person an operation, a runtime item or a platform-written continuation acts for; a second prompt by another author in an open turn makes it nobody.
- inputs: the guest's `session.state` records (`prompt_accepted`, `idle`), `runner.prompt_event.author_id`, `runner.prompt_delivery.state`, `runner.subagent_instruction`, `runner.platform_prompt`, `runner.session.turn_actor/turn_open`.
- hub knows today: the outcome only (`triggered_by` on operations and runtime items, `agent_hub/operations/register.py`, `agent_hub/billing/outbox.py`); it sees prompt authors in event headers but not the turn boundaries the device uses.
- two devices differ: a session that moves to another device loses `turn_actor` and its prompt rows; the same operation is then attributed to nobody or to another person, so a GitHub operation is refused with `NO_ACTOR` on one device and runs on the other.
- verdict: moves
- why: the party that verifies the prompt should stamp the acting person on each turn and hand it with the work; the device should only carry the stamp.
- adr538: none (P7 moves only the `task.mode` quote check "to the party that verifies the prompt")
- risk: high

### CR-02  "Still acting": the device re-checks a remembered person's write right
- where: `src/agent_runner/credentials/acting.py` `still_acting` (245)
- names: `agent_runner.credentials.acting:still_acting`
- kind: policy-check
- decides: whether a continuation or background GitHub work still acts for the remembered person (`wg:write`, or support with a `write` release) or for nobody.
- inputs: `runner.session.org_id/wg_id`, the device's verified copy of the membership log and platform log (`OrgBook`).
- hub knows today: the hub evaluates the same rights from its own copy (`agent_hub/log/state.py`), but not for this check; it sees the outcome in the audit row `session.continued`.
- two devices differ: a device with an older log copy keeps a person the newer copy has dropped; a continued turn then uses that person's GitHub connection.
- verdict: moves
- why: the central party that issues the continuation should name the person (or nobody) with it.
- adr538: none
- risk: high

### CR-03  Whose GitHub record an operation opens
- where: `src/agent_runner/credentials/acting.py` `identity_user` (141), `needs` (157), `opened` (315), `opened_identity` (331), `primary_record_id` (348), `cached_version` (305)
- names: `agent_runner.credentials.acting:identity_user`, `agent_runner.credentials.acting:needs`, `agent_runner.credentials.acting:PERSONAL_KINDS`, `agent_runner.credentials.acting:opened`, `agent_runner.credentials.acting:opened_identity`, `agent_runner.credentials.acting:primary_record_id`, `agent_runner.credentials.acting:cached_version`
- kind: choose, policy-check
- decides: that a `github.*` operation uses only the task owner's records, and only while an acting user is known; refuses `no_actor`, `not_actor`, `shared` (foreign copy of the operator token), `app_form`.
- inputs: `operation.actor_id`, `operation.owner_id`, the record's owner kind and body, the operator settings.
- hub knows today: nothing of the choice; it sees the operation's failure code.
- two devices differ: a different release or operator setting opens another person's record or refuses one that the other device uses - a rights difference.
- verdict: moves
- why: with P4 the central executor opens the record; the rule "owner only, acting user known" should be applied there once.
- adr538: P4
- risk: high

### CR-04  Who may be named as co-author of a commit
- where: `src/agent_runner/credentials/acting.py` `attribution` (365), `instructors` (376)
- names: `agent_runner.credentials.acting:attribution`, `agent_runner.credentials.acting:instructors`, `agent_runner.credentials.acting:DELIVERED`
- kind: local-state, choose
- decides: the list and order of humans offered as co-authors and whether a person's account may be named.
- inputs: `runner.prompt_event` rows still stored on this device (pruned one day after delivery except the first accepted one), the person's cached primary `github` record.
- hub knows today: nothing.
- two devices differ: after a session move the new device has no prompt rows, so the co-author list of the same task is shorter or empty.
- verdict: moves
- why: the party that verifies prompts knows the task's authors completely; it should send the list with `github.commit`.
- adr538: P4 (commit signing moves; the instructor list itself is not named)
- risk: medium

### CR-05  Which authors of a user's credential record are accepted
- where: `src/agent_runner/credentials/cache.py` `author_key` (216), `eligible` (208), `verify_record` (241)
- names: `agent_runner.credentials.cache:author_key`, `agent_runner.credentials.cache:eligible`, `agent_runner.credentials.cache:verify_record`
- kind: policy-check
- decides: that a record counts only when authored by the owner, the owner's active agent, an eligible device or a certified platform device.
- inputs: the verified logs, `cred_readers`, the platform certification state.
- hub knows today: the hub applies the same rule with its copy when it stores a record (`agent_hub/credentials/records.py`, `agent_hub/credentials/eligibility.py`).
- two devices differ: one device accepts a record another calls `wrap_unauthorized`; the session works on one device only.
- verdict: stays
- why: cryptographic check that protects the key holder from a dishonest hub; it leaves the runner with the credential cache (P6) and stays in the central executor.
- adr538: P6
- risk: medium

### CR-06  Writing a record: epoch choice and retry count
- where: `src/agent_runner/credentials/cache.py` `put` (387), `newest_epoch` (345), `current_slot` (352), `_transient` (371)
- names: `agent_runner.credentials.cache:put`, `agent_runner.credentials.cache:PUT_ATTEMPTS`, `agent_runner.credentials.cache:newest_epoch`, `agent_runner.credentials.cache:current_slot`, `agent_runner.credentials.cache:_transient`
- kind: choose, retry-policy
- decides: under which `CK` epoch a record is sealed (the newest this device holds), that an unverifiable current record may be replaced, and three attempts on `version_conflict`.
- inputs: `runner.scope_key`, the hub's current record header, the caller's `delays`.
- hub knows today: the outcome (the stored record with its epoch); it checks `expected_version`.
- two devices differ: a device that lags a `CK` rotation seals under an old epoch that newer readers no longer accept as current.
- verdict: moves
- why: the central executor writes records after P2; the epoch to seal under should be named centrally.
- adr538: P2, P6
- risk: medium

### CR-07  Cache lifetime: purge on 404, no rollback, revocation on purge
- where: `src/agent_runner/credentials/cache.py` `fetch` (257), `purge` (190), `_before_purge` (170), `opened` (312), `_store` (161)
- names: `agent_runner.credentials.cache:fetch`, `agent_runner.credentials.cache:purge`, `agent_runner.credentials.cache:subscribe_before_purge`, `agent_runner.credentials.cache:opened`
- kind: local-state, fallback
- decides: that a 404 deletes the cached record and triggers the before-purge listeners (revoking a minted token at GitHub), that an older version is refused, and that a missing record is fetched on demand.
- inputs: the hub's answer, the cached version on this device.
- hub knows today: it serves the record; it does not know which version each device has seen or whether the revocation ran.
- two devices differ: only the device that minted a token revokes it; a device with an empty cache accepts a rolled-back version another device refuses.
- verdict: removed
- why: no runner holds a credential cache after the strip; revocation runs at the central executor with the handed-over `github_minted` hashes.
- adr538: P4, P6
- risk: medium

### CR-08  A company GitHub record must be authored by an active admin
- where: `src/agent_runner/credentials/identities.py` `_author_key` (175), `verify` (201)
- names: `agent_runner.credentials.identities:_author_key`, `agent_runner.credentials.identities:verify`, `agent_runner.credentials.identities:AuthorRevoked`
- kind: policy-check
- decides: that an organization's record is usable only when its author is an active admin (or a non-revoked agent of one); a revoked author gives `author_revoked`.
- inputs: the verified membership log, `revoked_agents`, the excluded devices.
- hub knows today: the hub checks record authors with its own copy of the rules; the device's verdict reaches it as `runner.inbound_rejected`.
- two devices differ: a demoted admin's record still opens on a device with an older log copy.
- verdict: moves
- why: applied once by the central executor that opens company records.
- adr538: P4
- risk: high

### CR-09  Reconciling the caches with the hub's lists
- where: `src/agent_runner/credentials/identities.py` `sync_owner` (282), `known` (306), `refresh` (317); `src/agent_runner/credentials/subscriptions.py` `sync_owner` (193)
- names: `agent_runner.credentials.identities:sync_owner`, `agent_runner.credentials.identities:known`, `agent_runner.credentials.identities:refresh`, `agent_runner.credentials.identities:refresh_identities`, `agent_runner.credentials.subscriptions:sync_owner`
- kind: fallback
- decides: what is purged and fetched; without a list nothing is purged and every cached record is re-read by ID.
- inputs: the hub's list, the cached versions.
- hub knows today: the inputs (it serves the lists and clears its change notice per read).
- two devices differ: a device whose list call failed keeps a deleted record usable until the next successful read.
- verdict: removed
- why: goes with the credential cache.
- adr538: P6
- risk: low

### CR-10  The "generation" that re-checks held GitHub operations
- where: `src/agent_runner/credentials/identities.py` `generation` (371), `GENERATION_SQL` (359)
- names: `agent_runner.credentials.identities:generation`, `agent_runner.credentials.identities:GENERATION_SQL`
- kind: local-state, measure-decide
- decides: when a held operation's refused check is repeated (whenever a hash over the device's local GitHub tables changes).
- inputs: `runner.credential_cache`, `github_identity_cache`, `github_selection`, `github_default`, `github_enablement`, `github_enablement_known`.
- hub knows today: nothing.
- two devices differ: the same held operation is released at different moments or stays held.
- verdict: moves
- why: the central executor that owns the identity records should release held operations.
- adr538: P4
- risk: low

### CR-11  A new login keeps the record's name, note, use and mailbox
- where: `src/agent_runner/credentials/subscriptions.py` `store_login` (294), `KEPT` (60)
- names: `agent_runner.credentials.subscriptions:store_login`, `agent_runner.credentials.subscriptions:KEPT`, `agent_runner.credentials.subscriptions:_put`
- kind: policy-check, retry-policy
- decides: which body fields survive a re-login, that the primary record and another owner's record are refused, and up to three attempts.
- inputs: the current record body, the login's fields.
- hub knows today: the outcome (a new version); the body is opaque to it.
- two devices differ: a release with another `KEPT` list drops the `use` or the mailbox of a subscription at re-login; the pool then loses or gains a subscription.
- verdict: moves
- why: the central executor performs every login after P2.
- adr538: P2
- risk: medium

### CR-12  Re-sealing a subscription under a newer key epoch
- where: `src/agent_runner/credentials/subscriptions.py` `reseal` (328)
- names: `agent_runner.credentials.subscriptions:reseal`, `agent_runner.credentials.subscriptions:seal`
- kind: choose, schedule
- decides: that a further subscription under an older epoch is written again under the newest epoch this device holds.
- inputs: the record's epoch, `newest_held`.
- hub knows today: the outcome (version + 1).
- two devices differ: two devices re-seal the same record concurrently; one loses with `version_conflict` and tries again next round.
- verdict: moves
- why: a task of the central executor (and of P5's re-sealing).
- adr538: P2, P5
- risk: low

### CR-13  The shared check of a credential "released to a workgroup"
- where: `src/agent_runner/credentials/released.py` `open_released` (57), `released_to` (50)
- names: `agent_runner.credentials.released:open_released`, `agent_runner.credentials.released:released_to`
- kind: policy-check
- decides: that only the task owner's own instruction uses the owner's record, that the sealed `use.wgs` names the session's workgroup, and that the owner has explicit access there now.
- inputs: `session.owner_id`, `operation.actor_id` (CR-01), the opened record body, the verified membership log.
- hub knows today: nothing of the sealed release; it sees the refusal code.
- two devices differ: a device with an older log copy still serves a release of an owner who left the workgroup.
- verdict: moves
- why: one check in the central executor for `dfx.debug`, Cloudflare Pages and later kinds.
- adr538: P4 for `dfx.debug`; none for Cloudflare Pages (see Notes)
- risk: high

### CR-14  How a subscription login runs: program, automation, fall-back
- where: `src/agent_runner/login/requests.py` `claude_login` (495), `_login` (439), `_plan` (414), `_stored` (207), `_store` (382)
- names: `agent_runner.login.requests:claude_login`, `agent_runner.login.requests:_login`, `agent_runner.login.requests:_plan`, `agent_runner.login.requests:_stored`, `agent_runner.login.requests:_store`
- kind: choose, fallback, local-state, policy-check
- decides: full login or setup-token relay by `subscription_id`; whether the automation runs (`AGENT_RUNNER_LOGIN_AUTOMATION`); the address to sign in with (request, then record, then mailbox), the primary record's own mailbox and address included; the name, note, use and mailbox kept from the replaced record; that an agent's consents are ignored; fall-back to the relay on any automation failure.
- inputs: the request body, `config.login_automation`, `config.login_argv`, `config.subscription_login_argv`, the stored record and mailbox.
- hub knows today: nothing (request and responses are sealed); it routes the request to a device.
- two devices differ: the same request is automatic on one device and falls back to the manual relay on another.
- verdict: moves
- why: the central executor handles every login; one configuration, one behaviour.
- adr538: P2
- risk: medium

### CR-15  Formal check of the login request body
- where: `src/agent_runner/login/requests.py` `_target` (183), `_account` (169), `_label` (165)
- names: `agent_runner.login.requests:_target`, `agent_runner.login.requests:_account`, `agent_runner.login.requests:LOGIN_FIELDS`, `agent_runner.login.requests:ACCOUNT_FIELDS`, `agent_runner.login.requests:CONSENTS`, `agent_runner.login.requests:LABEL_LIMITS`
- kind: policy-check
- decides: which bodies are refused as `upstream_error` (unknown field, bad label, email or account outside `automatic`).
- inputs: the decrypted request body.
- hub knows today: nothing (sealed); the request contract in `contracts/requests/` holds the same rules.
- two devices differ: a newer client field is accepted by one release and refused by another.
- verdict: moves
- why: with the handler to the central executor.
- adr538: P2
- risk: low

### CR-16  The check for humans: who may answer it and for how long
- where: `src/agent_runner/login/requests.py` `HumanCheck` (223), `HumanCheck.click` (261), `HumanCheck.wait` (299)
- names: `agent_runner.login.requests:HumanCheck`, `agent_runner.login.requests:VERIFY_FRAMES`, `agent_runner.login.requests:BASIC_STAGES`
- kind: policy-check, threshold
- decides: that only the owner (never an agent) clicks a check; at most 80 pictures; give up after `verify_wait` without a click; the VNC offer.
- inputs: the follow-up's sender, the page kind, the viewer count.
- hub knows today: it keeps at most 100 responses per request; nothing else.
- two devices differ: only with different releases; the owner's check ends earlier or later.
- verdict: moves
- why: with the login to the central executor.
- adr538: P2
- risk: low

### CR-17  Where the login's browser runs
- where: `src/agent_runner/login/requests.py` `_sandbox` (334); `src/agent_runner/login/sandbox.py` `vm_sandbox` (137), `ProcessSandbox.start` (212)
- names: `agent_runner.login.requests:_sandbox`, `agent_runner.login.sandbox:vm_sandbox`, `agent_runner.login.sandbox:ProcessSandbox`, `agent_runner.login.sandbox:use_browsers`
- kind: choose, local-state
- decides: a login VM or a browser process on the host (`AGENT_RUNNER_LOGIN_SANDBOX`), and `no_sandbox` when the device has no work VMs; the picture quality ladder `QUALITIES` and `CALL_TIMEOUT` of the sandbox are mechanics.
- inputs: `config.login_sandbox`, whether work VMs are enabled.
- hub knows today: nothing.
- two devices differ: on one device the person's sign-in browser runs as a host process next to the keys, on another in a VM - a security difference.
- verdict: moves
- why: the central executor keeps `LOGIN_SANDBOX=vm` only; the setting is refused on runner devices.
- adr538: P2, P6
- risk: medium

### CR-18  `credential.check`: probe model and verdict mapping
- where: `src/agent_runner/login/requests.py` `_probe`, `_first_program`, `_second_program`, `_model`, `credential_check`
- names: `agent_runner.login.requests:_probe`, `agent_runner.login.requests:_model`, `agent_runner.login.requests:CHECK_MODEL`, `agent_runner.login.requests:CHECK_KINDS`, `agent_runner.login.requests:HTTP_TIMEOUT`
- kind: fallback, threshold
- decides: the probe's model (the device's catalog default, else the fixed name in `CHECK_MODEL`) and that 2xx is valid and 401/403 is not valid; for the second program's subscription the usage endpoint, whose `403` counts only with its own JSON error.
- inputs: the device's model catalog file, the provider's answer.
- hub knows today: nothing.
- two devices differ: a device whose catalog names a model the credential may not use reports "not valid" where another reports "valid".
- verdict: moves
- why: with the handler to the central executor.
- adr538: P2
- risk: low

### CR-19  Which mailbox a login or check uses
- where: `src/agent_runner/login/requests.py` `_mailbox` (157), `_legacy_mailbox` (149), `mailbox_check` (596)
- names: `agent_runner.login.requests:_mailbox`, `agent_runner.login.requests:_legacy_mailbox`, `agent_runner.login.requests:mailbox_check`, `agent_runner.login.requests:imap_login`, `agent_runner.login.requests:IMAP_TIMEOUT`
- kind: choose
- decides: the mailbox: the one sealed into the request, else the subscription's own, else the user's single one.
- inputs: the request body, the opened records.
- hub knows today: nothing.
- two devices differ: only with different cached record versions.
- verdict: moves
- why: with the handler to the central executor.
- adr538: P2
- risk: low

### CR-20  The page driver of the mailbox automation
- where: `src/agent_runner/login/automation.py` `Driver` (`register`, `hold`, `device_code`), `mail_lock`, `authorize`, `confirm` (the second program's device-code login)
- names: `agent_runner.login.automation:Driver`, `agent_runner.login.automation:MAX_STEPS`, `agent_runner.login.automation:mail_lock`, `agent_runner.login.automation:_MAIL_LOCKS`, `agent_runner.login.automation:authorize`, `agent_runner.login.automation:REASONS`
- kind: local-state, schedule, policy-check, threshold
- decides: at most 16 page steps; that logins sharing one mailbox take turns; that a consent box is ticked exactly when the owner consented (`consent_missing`, `account_missing` otherwise).
- inputs: the recognised page, the plan, the per-process lock table.
- hub knows today: nothing.
- two devices differ: the mailbox turn is a lock in one process; a login on a second device for the same mailbox is not serialised and can take the other login's sign-in mail.
- verdict: moves
- why: one central executor process (or its election) serialises all logins of a mailbox.
- adr538: P2
- risk: medium

### CR-21  Time limits of the login
- where: `src/agent_runner/login/relay.py` `LoginOptions` (61), `LoginSession._complete` (202); `src/agent_runner/login/slots.py` `place`; `src/agent_runner/login/memory.py` `low`
- names: `agent_runner.login.relay:LoginOptions`, `agent_runner.login.relay:URL_POLL`, `agent_runner.login.relay:PROMPT_SETTLE`, `agent_runner.login.relay:resolve`, `agent_runner.login.relay:login_env`, `agent_runner.login.memory:LAST_MIB`, `agent_runner.login.memory:low`, `agent_runner.login.slots:place`
- kind: threshold
- decides: `url_wait` 30 s, `prompt_wait` 30 s, `token_wait` 60 s, `code_margin` 5 s, `page_timeout` 30 s, `mail_poll` 5 s, `mail_wait` 600 s, `mail_turn_hold` 11 s, `mail_from`, `verify_wait` 180 s, and the mapping of the program's outcome to `timeout`, `code_invalid`, `login_cli_failed`, `token_invalid`.
  No login container starts with less than 512 MiB free (`LAST_MIB`, a plain bound of the device's memory).
  How many automatic logins run at once and in which order the others follow the hub decides (`agent_hub.requests.places`); the device reports them and its free memory.
- inputs: code constants; the program found in the service `PATH`.
- hub knows today: only the request's 15-minute lifetime.
- two devices differ: with different releases a login times out on one device and succeeds on another; a device without the login program fails `login_cli_failed`.
- verdict: moves
- why: with the login to the central executor (`URL_POLL` and `PROMPT_SETTLE` are PTY mechanics and travel with it).
- adr538: P2, P6
- risk: low

### CR-22  Which full login is accepted
- where: `src/agent_runner/login/full_login.py` `read_login` (204)
- names: `agent_runner.login.full_login:read_login`, `agent_runner.login.full_login:REQUIRED_SCOPES`, `agent_runner.login.full_login:login_end`, `agent_runner.login.full_login:SHORTEST_LOGIN`
- kind: policy-check
- decides: `scope_missing` without `user:profile` and `user:inference`; `token_invalid` when the program reports no address or another address than the automation signed in with;
  which told end of a login is kept as `login_ends_at`: a time ahead, and for a record without one at least 7 days ahead (`login_end`, also for the renewals of both programs).
- inputs: the program's credential store in the login's temporary directory.
- hub knows today: nothing.
- two devices differ: only with different releases.
- verdict: moves
- why: with the login to the central executor.
- adr538: P2
- risk: low

### CR-23  The platform's own re-login of a subscription
- where: `src/agent_runner/login/unattended.py` `login`, `mailbox_of`, `_run` (`_first` and `_second`: the login of either program)
- names: `agent_runner.login.unattended:login`, `agent_runner.login.unattended:mailbox_of`, `agent_runner.login.unattended:_run`, `agent_runner.login.unattended:_refuse`
- kind: choose, fallback, local-state
- decides: mailbox and address of the re-login, that it needs `LOGIN_AUTOMATION` on this device, that a check for humans is given up at once, and the outcome class (`renewed`, `human_check`, `login_failed`, `mailbox_missing`).
- inputs: the record body, the owner's mailbox record, `config.login_automation`; when it runs is decided by `quota.further.FurtherPoller` and `quota.program_renewal.ProgramRenewer` (another group).
- hub knows today: the outcome (a new record version; the blocker through the quota report).
- two devices differ: the device elected to measure an owner may have the automation off; the subscription then never renews by itself.
- verdict: moves
- why: a periodic task of the central executor.
- adr538: P2
- risk: medium

### CR-24  Which mail counts as the sign-in mail
- where: `src/agent_runner/login/mailcode.py` `_newest` (96), `sender_domain` (81), `code_in` (55)
- names: `agent_runner.login.mailcode:_newest`, `agent_runner.login.mailcode:sender_domain`, `agent_runner.login.mailcode:code_in`, `agent_runner.login.mailcode:CODE_RE`
- kind: policy-check, threshold, measure-decide
- decides: INBOX only, sender exactly at `mail_from`, received after "address sent" minus 5 s, newest first, bounded count and size.
- inputs: the device's wall clock (`since`), the mail server's `INTERNALDATE`.
- hub knows today: nothing.
- two devices differ: a device clock more than 5 s off skips the right mail (`mail_timeout`) or takes an older one.
- verdict: moves
- why: with the login to the central executor (one clock).
- adr538: P2
- risk: medium

### CR-25  Recognition of the provider's sign-in pages
- where: `src/agent_runner/login/pages.py` `CLASSIFY` (46), `parse` (230)
- names: `agent_runner.login.pages:CLASSIFY`, `agent_runner.login.pages:KINDS`, `agent_runner.login.pages:BOX_CLASSES`, `agent_runner.login.pages:parse`
- kind: policy-check
- decides: what is a check for humans, which widget counts as solved, which checkbox is a `terms`, `age` or `marketing` consent.
- inputs: the page's structure and wording.
- hub knows today: nothing.
- two devices differ: with different releases one device ticks a box or passes a page that the other treats as a check.
- verdict: moves
- why: with the login to the central executor.
- adr538: P2
- risk: low

### CR-26  Install profile sets `LOGIN_AUTOMATION` and `GUEST_OPERATOR_ROOT`
- where: `src/agent_runner/login/profile.py` `apply` (77)
- names: `agent_runner.login.profile:apply`, `agent_runner.login.profile:PROFILES`, `agent_runner.login.profile:install_steps`
- kind: local-state, choose
- decides: per device whether the login automation is on and whether the runner account gets root in every guest VM; an explicit `AGENT_RUNNER_*` wins; without a profile the device kind decides.
- inputs: `--profile platform|org`, the environment, the device kind.
- hub knows today: the device kind; not the two settings.
- two devices differ: the operator has root in the guests of one device and not of another - a rights difference the hub cannot see.
- verdict: moves
- why: `LOGIN_AUTOMATION` becomes a setting of the central executor; `GUEST_OPERATOR_ROOT` stays a guest matter (ADR-538 section 1) but should be sent by the hub in the desired state instead of a local default.
- adr538: P6 for `LOGIN_AUTOMATION`; none for `GUEST_OPERATOR_ROOT`
- risk: medium
- since WP-00 (2026-12-21, #1966): the hub sends `decisions.guest_operator_root` per device; no install profile writes `GUEST_OPERATOR_ROOT`.

### CR-27  A device makes itself a DFX key issuer
- where: `src/agent_runner/dfxkeys/issuer.py` `Issuer.observe` (229), `issuer_for` (545), `fallback_api` (107); `src/agent_runner/dfxkeys/reconcile.py` `step` (18)
- names: `agent_runner.dfxkeys.issuer:Issuer.observe`, `agent_runner.dfxkeys.issuer:issuer_for`, `agent_runner.dfxkeys.issuer:fallback_api`, `agent_runner.dfxkeys.issuer:STATE_KEY`, `agent_runner.dfxkeys.reconcile:step`
- kind: elect, local-state
- decides: that this device is an issuer candidate (platform kind and a usable management key file) and announces it; the hub then elects.
- inputs: `AGENT_RUNNER_OPENROUTER_MANAGEMENT_KEY_FILE`, the device kind, `sync_state` `dfx_key_issuer`.
- hub knows today: the announcement; it elects the online issuer with the smallest device ID (`agent_hub/models/dfx.py` `issuer`).
- two devices differ: every device with the key file is an issuer with its own counters (CR-28, CR-29); a failover changes which limits apply.
- verdict: moves
- why: the central executor is the only holder of the management key; no runner candidacy.
- adr538: P3
- risk: high

### CR-28  Which key requests the issuer admits
- where: `src/agent_runner/dfxkeys/issuer.py` `Issuer.requests` (274), `Issuer.refusal` (307), `Issuer.issue` (345)
- names: `agent_runner.dfxkeys.issuer:Issuer.requests`, `agent_runner.dfxkeys.issuer:Issuer.refusal`, `agent_runner.dfxkeys.issuer:Issuer.issue`, `agent_runner.dfxkeys.issuer:DEFAULT_MAX_PER_ORG`, `agent_runner.dfxkeys.issuer:DEFAULT_MAX_KEYS`, `agent_runner.config:DEFAULT_DFX_KEY_MAX_HEADROOM_MICRO_USD`, `agent_runner.config:_MAX_DFX_KEY_HEADROOM_MICRO_USD`
- kind: admit, threshold, local-state
- decides: refusal with `no_headroom`, `device_has_key`, `org_limit` (50), `issuer_limit` (1000), `day_limit`; the key's limit is `min(headroom, cap 5 USD, room left today)`.
- inputs: the hub's request list, `runner.dfx_key_issued` (this issuer's own rows), `AGENT_RUNNER_DFX_KEY_MAX_PER_ORG`, `AGENT_RUNNER_DFX_KEY_MAX_KEYS`, `AGENT_RUNNER_DFX_KEY_MAX_HEADROOM_USD`.
- hub knows today: it sets `headroom_usd` with its own cap (`agent_hub/models/dfx.py` `issuer_state`); it does not know the device's caps or its row count, only the outcome (`dfx_key_issued` or silence).
- two devices differ: after a failover the new issuer has an empty table, so the per-org and total bounds start again; with different settings the same request is refused on one issuer and served on another.
- verdict: moves
- why: the central executor issues; the caps stay there as its own interlock against a wrong hub list, with one counter.
- adr538: P3
- risk: high

### CR-29  The room of the day
- where: `src/agent_runner/dfxkeys/issuer.py` `Issuer.granted` (320), `Issuer.day_left` (331), `Issuer.count` (336)
- names: `agent_runner.dfxkeys.issuer:Issuer.granted`, `agent_runner.dfxkeys.issuer:Issuer.day_left`, `agent_runner.dfxkeys.issuer:Issuer.count`, `agent_runner.dfxkeys.issuer:GRANTED_KEY`, `agent_runner.dfxkeys.issuer:DEFAULT_MAX_USD_PER_DAY`
- kind: threshold, local-state, measure-decide
- decides: how much key limit may be granted per UTC day (500 USD by default) by this issuer.
- inputs: `sync_state` `dfx_key_granted` on this device, the device's clock, `AGENT_RUNNER_DFX_KEY_MAX_USD_PER_DAY`.
- hub knows today: nothing.
- two devices differ: the module docstring says it: "each platform device with the management key is an issuer with its own sum" - N issuers grant N times the daily room; a clock in another UTC day resets it early.
- verdict: moves
- why: one sum at the central executor.
- adr538: P3
- risk: high

### CR-30  Polling the keys and setting their limits
- where: `src/agent_runner/dfxkeys/issuer.py` `Issuer.poll_keys` (402), `Issuer.poll` (416), `Issuer.adjust` (451); `src/agent_runner/dfxkeys/tasks.py` `run` (19)
- names: `agent_runner.dfxkeys.issuer:Issuer.poll_keys`, `agent_runner.dfxkeys.issuer:Issuer.poll`, `agent_runner.dfxkeys.issuer:Issuer.adjust`, `agent_runner.dfxkeys.issuer:POLL_S`, `agent_runner.dfxkeys.issuer:NAME_PREFIX`, `agent_runner.dfxkeys.tasks:TICK_S`
- kind: schedule, threshold, policy-check
- decides: every key is read every 60 s; its limit becomes spend plus `min(headroom, cap)`; a key not named `dfx-...` is never touched; a revoked key's last spend is repeated.
- inputs: the hub's key list, the provider's figures, the per-daemon `KeyState`.
- hub knows today: the spend reports; it books only the difference to the highest figure.
- two devices differ: an issuer with a lower cap pulls a limit down that another raised; the organization's sessions stall earlier.
- verdict: moves
- why: with the issuer to the central executor.
- adr538: P3
- risk: medium

### CR-31  Sweeping keys nobody lists
- where: `src/agent_runner/dfxkeys/issuer.py` `Issuer.sweep` (478), `Issuer.prune` (506)
- names: `agent_runner.dfxkeys.issuer:Issuer.sweep`, `agent_runner.dfxkeys.issuer:Issuer.prune`, `agent_runner.dfxkeys.issuer:SWEEP_AFTER_S`
- kind: schedule, threshold
- decides: that a `dfx-...` key neither listed nor requested for 10 minutes is deleted at the provider, and that rows of keys the provider no longer has are dropped.
- inputs: the provider's listing, the hub's lists, the in-memory `unlisted` map.
- hub knows today: nothing of the sweep.
- two devices differ: an issuer that still believes it is elected and reads an outdated hub list deletes a key another issuer just delivered.
- verdict: moves
- why: with the issuer to the central executor.
- adr538: P3
- risk: medium

### CR-32  Form check of the debug sign-in
- where: `src/agent_runner/dfxdebug/access.py` `signin_for` (84), `_sign_in` (74)
- names: `agent_runner.dfxdebug.access:signin_for`, `agent_runner.dfxdebug.access:_sign_in`, `agent_runner.dfxdebug.access:API_URL_RE`
- kind: policy-check
- decides: after CR-13, that the body's API URL is `https` and address and signature are printable; otherwise `rights_denied`.
- inputs: the opened record body.
- hub knows today: nothing.
- two devices differ: only with different releases.
- verdict: moves
- why: `dfx.debug` is executed by the central executor.
- adr538: P4
- risk: low

### CR-33  Rate limits of `dfx.debug`
- where: `src/agent_runner/dfxdebug/limits.py` `check` (59)
- names: `agent_runner.dfxdebug.limits:check`, `agent_runner.dfxdebug.limits:MAX_RUNNING`, `agent_runner.dfxdebug.limits:MAX_PER_MINUTE`, `agent_runner.dfxdebug.limits:WINDOW_SECONDS`
- kind: admit, threshold, local-state
- decides: at most 2 open queries and 20 per minute per sign-in owner - counted over the sessions of that owner on this device.
- inputs: `runner.operation` rows of this device.
- hub knows today: nothing; it registers the operation after the pre-check.
- two devices differ: an owner with sessions on two devices gets twice the bound against production data.
- verdict: moves
- why: one counter where the queries are executed (central executor) or at the hub's registration.
- adr538: P4
- risk: medium

### CR-34  Shaping and classifying the debug answer
- where: `src/agent_runner/dfxdebug/executors.py` `failure` (69), `answer` (85); `src/agent_runner/dfxdebug/dto.py` `where` (124)
- names: `agent_runner.dfxdebug.executors:failure`, `agent_runner.dfxdebug.executors:answer`, `agent_runner.dfxdebug.executors:MAX_ANSWER_BYTES`, `agent_runner.dfxdebug.executors:MAX_ROWS`, `agent_runner.dfxdebug.dto:where`, `agent_runner.dfxdebug.dto:MAX_DEPTH`, `agent_runner.dfxdebug.dto:MAX_LEAVES`
- kind: retry-policy, threshold, policy-check
- decides: which endpoint refusals are retryable (429, 5xx, timeout), truncation at 200 KiB, the formal bounds of the WHERE tree.
- inputs: the endpoint's status and body, the query.
- hub knows today: the contract bounds; the outcome code.
- two devices differ: only with different releases.
- verdict: moves
- why: with the executor to the central executor; formal checks of parameters move with P7.
- adr538: P4, P7
- risk: low

### CR-35  Whether this device meters VM runtime
- where: `src/agent_runner/billing/meter.py` `metering` (204), `tick` (210), `run` (235)
- names: `agent_runner.billing.meter:metering`, `agent_runner.billing.meter:tick`, `agent_runner.billing.meter:run`, `agent_runner.billing.meter:TICK_S`, `agent_runner.billing.meter:ITEM_S`
- kind: schedule, local-state
- decides: that a platform device meters while the hub bills, any device meters towards `billing.api >= 2`, every 5 s, and reports what continues unchanged in items of 120 s; when not metering it forgets where it stood.
- inputs: the device kind, the hub's `billing` section.
- hub knows today: the inputs (it sends them) and the outcome (runtime items).
- two devices differ: little; the rule is driven by the hub's state.
- verdict: stays
- why: only the device can measure its own VMs; the on/off comes from the hub, and the 5 s tick is a measuring interval and the 120 s of an item a reporting interval, not a policy.
- adr538: none
- risk: low

### CR-36  Attribution of VM runtime to sessions and persons
- where: `src/agent_runner/billing/meter.py` `measure` (143), `session_vms` (105), `split` (81), `pieces` (87)
- names: `agent_runner.billing.meter:measure`, `agent_runner.billing.meter:session_vms`, `agent_runner.billing.meter:split`, `agent_runner.billing.meter:HOLDING`, `agent_runner.billing.meter:MAX_ITEM_MS`, `agent_runner.billing.meter:MeteredVm`
- kind: measure-decide, policy-check
- decides: who pays: an even split between the sessions in a holding state, an unheld VM is free, a first-seen VM starts now, a stopped VM's gap is free, and `triggered_by` from CR-01.
- inputs: `runner.vm`, `runner.session` states, `runner.billing_meter`, the device's wall clock, `VM_DISK_GIB`.
- hub knows today: the outcome only (one `runtime` item per session and interval, `agent_hub/billing/outbox.py`); not the VM's raw intervals.
- two devices differ: a release with another `HOLDING` set or split rule charges the same use differently; a device clock that jumps changes the billed interval.
- verdict: moves
- why: the device should report facts (VM, interval, capacity, which sessions held it); the hub should apply the charging rule.
- adr538: none
- risk: high

### CR-37  What the device does when an organization's credit is used up
- where: `src/agent_runner/billing/pause.py` `stop_for_credit` (172), `_pause` (160), `charged` (87), `deferred` (93), `credit_holds` (100), `guest_control` (117)
- names: `agent_runner.billing.pause:stop_for_credit`, `agent_runner.billing.pause:_pause`, `agent_runner.billing.pause:charged`, `agent_runner.billing.pause:deferred`, `agent_runner.billing.pause:credit_holds`, `agent_runner.billing.pause:guest_control`, `agent_runner.billing.pause:STOPPED_STATES`, `agent_runner.billing.pause:SUSPEND_TRIES`, `agent_runner.billing.pause:SUSPEND_WAIT_S`
- kind: admit, policy-check, retry-policy, local-state
- decides: which sessions the credit rule touches (all on a platform device, only `platform` access on an org device), interrupt and suspend for main sessions, stop for subagents, no prompt delivery meanwhile, credit before model pause, ten suspend attempts.
- inputs: the hub's `exhausted` flag per org, the device kind, `session.model_access`, the session states, `runner.credit_pause`.
- hub knows today: it computes `exhausted` (`agent_hub/billing/credit.py`) and sees the resulting session states; it does not choose the sessions or the action.
- two devices differ: a release with another `charged` rule keeps a session running that costs credit, or stops one that the owner pays for itself.
- verdict: moves
- why: the hub knows every session and its access; it should send a pause directive per session, and the device should carry it out with the guest.
- adr538: none
- risk: high

### CR-38  Continuing after a credit
- where: `src/agent_runner/billing/pause.py` `continue_after_credit` (199), `_continue` (219), `prompt_id` (111)
- names: `agent_runner.billing.pause:continue_after_credit`, `agent_runner.billing.pause:_continue`, `agent_runner.billing.pause:prompt_id`, `agent_runner.billing.pause:CONTINUATION`, `agent_runner.billing.pause:CONTINUATION_LINE`, `agent_runner.billing.pause:CAUSE`
- kind: schedule, policy-check, local-state
- decides: that an interrupted session is resumed and gets a prompt the device writes itself, for which person (CR-02), and that a model pause ends with it.
- inputs: `runner.credit_pause` (only on this device), the hub's `exhausted` flag, `model.pauses`.
- hub knows today: the outcome (session state, audit `session.continued`).
- two devices differ: the pause row does not travel; a session resumed on another device gets no continuation and stays idle.
- verdict: moves
- why: the hub should issue the continuation as an instruction of the platform; the device delivers it.
- adr538: none
- risk: high

### CR-39  Whose model access a session uses (cost origin)
- where: `src/agent_runner/billing/state.py` `origin` (62)
- names: `agent_runner.billing.state:origin`
- kind: local-state, policy-check
- decides: `platform`, `operator` or `own` for the usage item's cost basis; an unrecorded access counts as `platform`.
- inputs: `session.model_access`, `runner.operator_binding`, `runner.operator_origin`.
- hub knows today: the outcome on the usage item.
- two devices differ: after a session move the binding rows are missing; the same session's usage is booked as `own` instead of `operator`.
- verdict: moves
- why: the central model relay (P3) picks the access and knows the origin.
- adr538: P3
- risk: medium

### CR-40  Which mailboxes a session may read
- where: `src/agent_runner/mail/mailboxes.py` `released` (69), `_mailbox` (50), `_newest` (106)
- names: `agent_runner.mail.mailboxes:released`, `agent_runner.mail.mailboxes:_mailbox`, `agent_runner.mail.mailboxes:_newest`, `agent_runner.mail.mailboxes:SEEN`
- kind: policy-check, local-state
- decides: a mailbox counts when its sealed `use.wgs` names the workgroup, its owner has explicit access now and its version is not older than the newest this device has seen.
- inputs: the hub's mirror list (`agent_hub/mailboxes/store.py`), the verified log, `runner.mailbox_seen` on this device.
- hub knows today: a plaintext mirror of the release to find candidates; not the device's verdict.
- two devices differ: the rollback memory is per device; a device that never saw the newer version accepts an older record that still released the workgroup.
- verdict: moves
- why: `mail.find` is executed by the central executor, with one version memory.
- adr538: P4
- risk: medium

### CR-41  Choosing the mailbox by ID or name
- where: `src/agent_runner/mail/mailboxes.py` `choose` (114)
- names: `agent_runner.mail.mailboxes:choose`
- kind: choose
- decides: the mailbox whose ID or name matches; two of one name are refused, naming the IDs.
- inputs: the released mailboxes, the session's parameter.
- hub knows today: nothing.
- two devices differ: only as a consequence of CR-40.
- verdict: moves
- why: with `mail.find` to the central executor.
- adr538: P4
- risk: low

### CR-42  Waiting, windows and bounds of `mail.find`
- where: `src/agent_runner/mail/executors.py` `find` (139), `query` (51), `answer` (96); `src/agent_runner/mail/reader.py` `_look` (288), `_folders` (268)
- names: `agent_runner.mail.executors:find`, `agent_runner.mail.executors:query`, `agent_runner.mail.executors:POLL_SECONDS`, `agent_runner.mail.executors:RECENT_SECONDS`, `agent_runner.mail.executors:DEFAULT_LIMIT`, `agent_runner.mail.executors:MAX_ANSWER_BYTES`, `agent_runner.mail.reader:MAX_SCAN`, `agent_runner.mail.reader:MAX_BODY_BYTES`, `agent_runner.mail.reader:MAX_TEXT`,
  `agent_runner.mail.reader:MAX_LINKS`
- kind: schedule, threshold, fallback, measure-decide
- decides: a look every 5 s; without `since` only mails of the last 120 s before the request count; default limit 5; which failures are retryable; text and link bounds.
- inputs: the parameters, the device's wall clock, the mail server's dates.
- hub knows today: the contract of the parameters.
- two devices differ: a device clock that is off shifts the default window and misses or includes a mail.
- verdict: moves
- why: with `mail.find` to the central executor.
- adr538: P4
- risk: low

### CR-43  Whose Cloudflare Pages token, and for which project
- where: `src/agent_runner/cfpages/access.py` `token_for` (86), `_listed` (72), `_token` (77)
- names: `agent_runner.cfpages.access:token_for`, `agent_runner.cfpages.access:_listed`, `agent_runner.cfpages.access:_token`
- kind: policy-check
- decides: after CR-13, that the project is on the owner's sealed list and the token and account ID have the right form.
- inputs: the opened record body, the `project` parameter.
- hub knows today: nothing.
- two devices differ: as CR-13 - a production deployment is allowed on one device and refused on another.
- verdict: moves
- why: an operation with a person's credential belongs to the central executor.
- adr538: none - ADR-538 does not name `cloudflare.pages_deploy`, `cloudflare.pages_rollback` or the kind `cloudflare_pages` anywhere (see Notes)
- risk: high

### CR-44  Smoke-test address, probe file and "production"
- where: `src/agent_runner/cfpages/executors.py` `deploy` (334), `_address` (145), `_probe` (202), `_named_probe` (188)
- names: `agent_runner.cfpages.executors:deploy`, `agent_runner.cfpages.executors:rollback`, `agent_runner.cfpages.executors:_address`, `agent_runner.cfpages.executors:_probe`, `agent_runner.cfpages.executors:_named_probe`, `agent_runner.cfpages.executors:PROBE_PATH_MAX`
- kind: choose
- decides: production when the branch equals the project's production branch; the address tested (first custom domain, else the subdomain; a preview's alias, else its URL); the probe (the named file, else the first new non-HTML file).
- inputs: Cloudflare's project answer, the packed files.
- hub knows today: the outcome in the audit row `cloudflare.pages`.
- two devices differ: only with different releases; the result names another address or probe.
- verdict: moves
- why: with the executor to the central executor; the work VM's files reach it sealed like the snapshot of `github.commit`.
- adr538: none
- risk: low

### CR-45  Retryability, waits and the smoke test of a deployment
- where: `src/agent_runner/cfpages/executors.py` `failure` (111), `lost` (158), `unexpected` (171), `_unsettled` (297); `src/agent_runner/cfpages/client.py` `Api.settled` (278), `Api._assets` (208), `smoke` (395), `_read` (350)
- names: `agent_runner.cfpages.executors:failure`, `agent_runner.cfpages.executors:lost`, `agent_runner.cfpages.executors:unexpected`, `agent_runner.cfpages.executors:CONNECT_FAILURES`, `agent_runner.cfpages.client:STATUS_ATTEMPTS`, `agent_runner.cfpages.client:STATUS_PAUSE`, `agent_runner.cfpages.client:SMOKE_ATTEMPTS`, `agent_runner.cfpages.client:SMOKE_PAUSE`,
  `agent_runner.cfpages.client:SMOKE_DEADLINE`, `agent_runner.cfpages.client:MAX_REDIRECTS`, `agent_runner.cfpages.client:JWT_MARGIN`
- kind: retry-policy, threshold
- decides: a failure is retryable only before the create or rollback request left the device; 60 status reads 2 s apart; 12 smoke tries 5 s apart; one repeat with a new upload JWT after 401/403; redirects only to `https` on the same host.
- inputs: Cloudflare's answers, transport errors.
- hub knows today: the failure code and its `retryable` flag.
- two devices differ: only with different releases; one could retry where another warns of a double deployment.
- verdict: moves
- why: with the executor; the same-host redirect rule stays with whoever makes the request (it protects that host's network).
- adr538: none
- risk: medium

### CR-46  Which files may be deployed
- where: `src/agent_runner/cfpages/files.py` `plan` (252), `_functions` (218), `_assets` (175), `content_type` (119)
- names: `agent_runner.cfpages.files:plan`, `agent_runner.cfpages.files:_check_wrangler`, `agent_runner.cfpages.files:_functions`, `agent_runner.cfpages.files:MAX_ASSETS`, `agent_runner.cfpages.files:MAX_ASSET_BYTES`, `agent_runner.cfpages.files:MAX_SPECIAL_BYTES`, `agent_runner.cfpages.files:SKIPPED_ANYWHERE`, `agent_runner.cfpages.files:MIME`
- kind: policy-check, threshold
- decides: refusal of a wrangler configuration, a `_worker.js`, an incomplete pack; at most 20 000 assets of 25 MiB; which paths are skipped; each asset's content type.
- inputs: the pack of the work VM's directory.
- hub knows today: the digest in the audit row.
- two devices differ: with different releases the same build is refused on one device, or served with another content type.
- verdict: moves
- why: content checks belong to the party that reads the content (central executor or, with P7, the guest).
- adr538: none (P7 moves content checks in general)
- risk: low

### CR-47  For which organizations the device acts, and the local stop after a fork
- where: `src/agent_runner/orgs/book.py` `OrgBook.certified` (157), `OrgBook.member` (192), `OrgBook.acting` (208), `OrgBook.stop` (394), `OrgBook.ensure_loaded` (121)
- names: `agent_runner.orgs.book:OrgBook.certified`, `agent_runner.orgs.book:OrgBook.member`, `agent_runner.orgs.book:OrgBook.acting`, `agent_runner.orgs.book:OrgBook.acting_orgs`, `agent_runner.orgs.book:OrgBook.stop`, `agent_runner.orgs.book:STOP_PREFIX`, `agent_runner.orgs.book:PLATFORM_STOP`
- kind: admit, local-state
- decides: the device acts for an org only while the verified logs certify its own keys and make it a member; a rollback or fork stops the org, persisted until an operator clears it.
- inputs: the verified platform and membership logs, `AGENT_RUNNER_PLATFORM_ROOT_KEY`, `sync_state` stop keys.
- hub knows today: it serves the logs and receives the alert (`runner.alert`, `runner.log_fork`, `runner.log_rollback`); whether it keeps placing work on a stopped device belongs to the scheduler group (not checked here).
- two devices differ: one device is stopped for an org and refuses its work while another serves it; the stop survives restarts.
- verdict: stays
- why: zero trust - the device must not take its entitlement from the hub; the stop is a safety interlock that refuses loudly and reports.
- adr538: none
- risk: medium

### CR-48  First use of an organization's log on a platform device
- where: `src/agent_runner/orgs/book.py` `OrgBook.extend_org` (351), `OrgBook._relevant` (308), `OrgBook._clashes` (322), `_founder` (77)
- names: `agent_runner.orgs.book:OrgBook.extend_org`, `agent_runner.orgs.book:OrgBook._relevant`, `agent_runner.orgs.book:OrgBook._clashes`, `agent_runner.orgs.book:OrgBook.extend_platform`, `agent_runner.orgs.book:NOT_ASSIGNED`
- kind: admit, policy-check
- decides: a new copy is stored (founder key pinned on first use) only when it assigns this device under its own certification and the org has platform access; a copy that claims IDs or keys of another copy is refused.
- inputs: the offered entries, the verified platform log, the other verified copies.
- hub knows today: it serves the entries; the device's refusal reaches it as an audit row.
- two devices differ: the pin is per device; a device that first saw a forged copy pins another founder key than the rest.
- verdict: stays
- why: cryptographic protection of the device from the hub.
- adr538: none (P7 ends the runner's need for org keys, not for the logs)
- risk: medium

### CR-49  Rights questions answered from the device's log copy
- where: `src/agent_runner/orgs/book.py` `OrgBook.author_may_write` (267), `OrgBook.assigned_at` (272), `OrgBook.pull_scopes` (252), `OrgBook.assignments` (241), `user_member` (404), `private_refusal` (411)
- names: `agent_runner.orgs.book:OrgBook.author_may_write`, `agent_runner.orgs.book:OrgBook.assigned_at`, `agent_runner.orgs.book:OrgBook.pull_scopes`, `agent_runner.orgs.book:OrgBook.assignments`, `agent_runner.orgs.book:OrgBook.support_roster`
- kind: policy-check
- decides: whether a prompt's author may write and which scopes the device pulls, from its verified log copy.
- inputs: the verified logs.
- hub knows today: the hub decides the same rights with its copy (`agent_hub/log/state.py`); the scheduler chooses the device.
- two devices differ: a device behind on the log accepts a prompt of a person who lost write access, or still treats an org as private.
- verdict: stays
- why: `author_may_write`, `assigned_at` and `pull_scopes` are reader verification that protects the device from the hub (zero trust).
  The business rules `private_refusal` and `user_member` were split off as RV-03 by Review 2.
- adr538: P7
- risk: high

### CR-50  Which scope keys the device keeps and seals under
- where: `src/agent_runner/orgs/keys.py` `store_scope_key` (38), `drop_former_above` (86), `within_bound` (113), `newest_held` (127), `drop_platform_creds` (75)
- names: `agent_runner.orgs.keys:store_scope_key`, `agent_runner.orgs.keys:drop_former_above`, `agent_runner.orgs.keys:within_bound`, `agent_runner.orgs.keys:newest_held`, `agent_runner.orgs.keys:drop_platform_creds`, `agent_runner.orgs.keys:FORMER_AGENT`
- kind: choose, local-state
- decides: a former agent's key is kept only up to the newest epoch from another source and never used for sealing; another source's key replaces it; keys of a decertified wrapper are dropped.
- inputs: `runner.scope_key` on this device.
- hub knows today: the wraps it stores; not which keys a device kept.
- two devices differ: devices hold different epochs and seal the same owner's records under different epochs (CR-06).
- verdict: removed
- why: the runner holds no `cred` or `platform` key after P6 and no `org` or `wg` key after P7.
- adr538: P6, P7
- risk: medium

### CR-51  Signing the device's own join of an organization
- where: `src/agent_runner/platformjoin/reconcile.py` `items` (65), `step` (93), `join_entry` (48)
- names: `agent_runner.platformjoin.reconcile:items`, `agent_runner.platformjoin.reconcile:step`, `agent_runner.platformjoin.reconcile:join_entry`, `agent_runner.platformjoin.reconcile:MAX_JOINS`
- kind: admit, threshold
- decides: of the organizations the hub names, the device signs only for its own valid certification and where its verified copy allows its own join; at most 50 per run; a refusal is skipped until the next state.
- inputs: the hub's `platform_join` list (`agent_hub/platformjoin/device_state.py`), the verified logs, the device clock for `ts`.
- hub knows today: the hub decides which orgs to join and checks the entry (`agent_hub/log/verify.py`).
- two devices differ: none that matters; a wrong signature is refused by the hub.
- verdict: stays
- why: only the device holds its signing key, and its filter is a zero-trust check of what it signs.
- adr538: none
- risk: low

### CR-52  Every certified device hands the platform key and users' keys on
- where: `src/agent_runner/platformkey/sync.py` `plan` (283), `usable` (122), `upload` (328), `memory_for` (96), `step` (351)
- names: `agent_runner.platformkey.sync:plan`, `agent_runner.platformkey.sync:usable`, `agent_runner.platformkey.sync:upload`, `agent_runner.platformkey.sync:Memory`, `agent_runner.platformkey.sync:MAX_UPLOAD`, `agent_runner.platformkey.sync:MAX_PAGES`, `agent_runner.platformkey.sync:REFUSALS`, `agent_runner.platformkey.sync:step`
- kind: choose, elect, retry-policy, local-state, threshold
- decides: the newest usable epoch; for which missing devices it wraps the platform key; which users' `CK` it seals for that epoch; 200 wraps per run; refused requests are halved until isolated; a failing step is skipped.
- inputs: the hub's answer (`missing`, sealed rows; `agent_hub/platformkey/store.py`), the verified platform log, the device's keys, a per-daemon memory of done and refused slots.
- hub knows today: the inputs it serves and the outcome it stores; it checks the wrapper.
- two devices differ: every certified runner does this at once (no election); they upload the same wraps, and a device behind on the log picks an older epoch.
- verdict: removed
- why: from P5 only central executors receive and distribute the central platform key; the platform key of ADR-470 leaves the runners with P6.
- adr538: P5, P6
- risk: medium

### CR-53  Which platform-key and credential-key wraps the device accepts and drops
- where: `src/agent_runner/platformkey/sync.py` `open_key_wrap` (142), `open_cred_wrap` (158), `drop` (196), `_take_cred_wraps` (227), `device_key` (134)
- names: `agent_runner.platformkey.sync:open_key_wrap`, `agent_runner.platformkey.sync:open_cred_wrap`, `agent_runner.platformkey.sync:drop`, `agent_runner.platformkey.sync:_take_key_wraps`, `agent_runner.platformkey.sync:_take_cred_wraps`, `agent_runner.platformkey.sync:device_key`, `agent_runner.platformkey.sync:certificates`
- kind: policy-check
- decides: a wrap counts only from the root or a currently certified platform device with key confirmation; a `CK` whose wrapper was decertified is dropped; a former agent's key is replaced.
- inputs: the verified platform log, the root key, the hub's rows.
- hub knows today: it stores the rows and replaces rows of inactive wrappers.
- two devices differ: a device behind on the platform log keeps a `CK` a decertified device sealed.
- verdict: stays
- why: cryptographic verification that protects the key holder from the hub; it ends on runners with P6 and continues in the central executor.
- adr538: P6
- risk: medium

### CR-54  Enrollment: verification, entitled keys and the device kind
- where: `src/agent_runner/enroll/org.py` `open_invitation` (260), `check_log` (207), `anchor_log` (225), `entitled_keys` (408), `store_enrollment` (426); `src/agent_runner/enroll/platform.py` `enroll_platform` (190); `src/agent_runner/enroll/cli.py` `enroll` (57)
- names: `agent_runner.enroll.org:open_invitation`, `agent_runner.enroll.org:check_log`, `agent_runner.enroll.org:anchor_log`, `agent_runner.enroll.org:entitled_keys`, `agent_runner.enroll.org:store_enrollment`, `agent_runner.enroll.platform:enroll_platform`, `agent_runner.enroll.cli:enroll`, `agent_runner.identity:DEVICE_KINDS`
- kind: policy-check, fallback, local-state
- decides: whether the invitation and log verify (with the unsigned anchoring as a first step when the log names platform devices, fully verified after), which package keys the device keeps, refusal of a non-empty store, `platform_root_mismatch`; and the kind `org` or `platform`, fixed by the operator's flag.
- inputs: the code, the hub's answers, `AGENT_RUNNER_PLATFORM_ROOT_KEY`, the `--platform` flag.
- hub knows today: the enrollment body with the kind; the hub and the operator certify.
- two devices differ: the recorded kind switches whole rule sets elsewhere (CR-27, CR-35, CR-37, CR-26); it never changes after enrollment.
- verdict: stays
- why: only the device creates its own keys and identity; the checks are zero trust towards the hub.
- adr538: none
- risk: low

### CR-55  The rights rule set of the membership and platform logs
- where: `src/agent_runner/crypto/log/state.py` `OrgState` (153); `src/agent_runner/crypto/log/verify.py` `apply` (644), `_apply_type` (638), `platform_join` (537); `src/agent_runner/crypto/log/platform.py` `PlatformState` (94), `apply_platform` (367); `src/agent_runner/crypto/log/rotation.py` `required_set` (30)
- names: `agent_runner.crypto.log.state:OrgState.explicit_access`, `agent_runner.crypto.log.state:OrgState.wg_access`, `agent_runner.crypto.log.state:OrgState.can_write_wg`, `agent_runner.crypto.log.state:OrgState.can_read`, `agent_runner.crypto.log.state:OrgState.assigned`, `agent_runner.crypto.log.state:OrgState.support_writes`, `agent_runner.crypto.log.verify:apply`,
  `agent_runner.crypto.log.verify:platform_join`, `agent_runner.crypto.log.platform:PlatformState.platform_access`, `agent_runner.crypto.log.platform:PlatformState.excluded`, `agent_runner.crypto.log.platform:PlatformState.operator_subscribed`, `agent_runner.crypto.log.platform:PlatformState.policy`, `agent_runner.crypto.log.platform:PlatformState.support_roster`
- kind: policy-check
- decides: who is an admin, who reads and writes which workgroup, which device is assigned, which org has platform access or the operator's subscriptions, who is support - as a state machine over signed entries.
- inputs: the signed log entries only.
- hub knows today: the hub decides the same thing with the original of this code (`src/agent_hub/log/state.py`, `verify.py`, `platform.py`, `rotation.py`); every file here is headed "Copied from src/agent_hub/...".
- two devices differ: two releases with different copies derive different rights from the same log; the platform already has a `peer_outdated` refusal for that case.
- verdict: stays
- why: zero trust - a blind hub must not be the source of rights for the party that holds keys or verifies prompts; the copy must be kept identical by a test or a shared package rather than by hand.
- adr538: P7 reduces what the runner needs it for
- risk: high

### CR-56  The event-kind matrix
- where: `src/agent_runner/crypto/log/events.py` `KIND_RULES` (117), `has_right` (262), `check_event` (316), `check_right_at_head` (341)
- names: `agent_runner.crypto.log.events:KIND_RULES`, `agent_runner.crypto.log.events:has_right`, `agent_runner.crypto.log.events:check_event`, `agent_runner.crypto.log.events:check_right_at_head`, `agent_runner.crypto.log.events:SUPPORT_KINDS`, `agent_runner.crypto.log.events:GRACE`
- kind: policy-check, threshold
- decides: which event kind which kind of author may write with which right; what a support person may write; the 600 s epoch grace (hub only).
- inputs: the event header, the verified log at `lh` and at the head.
- hub knows today: the same matrix (`src/agent_hub/log/events.py`, `contracts/enums/event-kinds.json`); the hub checks at receipt, the device again as reader.
- two devices differ: a new kind is accepted by one release and dropped as `kind_not_allowed` by another; a prompt reaches a session on one device only.
- verdict: stays
- why: the reader's check of a signed event protects the device from the hub; with P7 the reader becomes the guest or the central executor.
- adr538: P7
- risk: high

### CR-57  Who is entitled to which key, and which wraps a holder creates
- where: `src/agent_runner/crypto/log/wraps.py` `cred_readers` (114), `revoked_agents` (74), `anchored` (89), `may_wrap` (144), `may_wrap_cred` (161), `check_wrap` (209); `src/agent_runner/crypto/log/catchup.py` `missing_wraps` (26), `missing_cred_wraps` (77), `catch_up_epochs` (70)
- names: `agent_runner.crypto.log.wraps:cred_readers`, `agent_runner.crypto.log.wraps:revoked_agents`, `agent_runner.crypto.log.wraps:anchored`, `agent_runner.crypto.log.wraps:unconfirmed`, `agent_runner.crypto.log.wraps:may_wrap`, `agent_runner.crypto.log.wraps:may_wrap_cred`, `agent_runner.crypto.log.wraps:check_wrap`, `agent_runner.crypto.log.wraps:check_cred_wrap`,
  `agent_runner.crypto.log.catchup:missing_wraps`, `agent_runner.crypto.log.catchup:missing_cred_wraps`, `agent_runner.crypto.log.catchup:catch_up_epochs`, `agent_runner.crypto.log.catchup:agent_slots`, `agent_runner.crypto.log.catchup:support_slots`
- kind: policy-check, choose, elect
- decides: the readers of every scope key and of a user's credential key (consent, revoked agents, explicit access), and the list of wraps "any key holder" creates for those who lack one.
- inputs: the verified logs, the wraps that exist.
- hub knows today: the same functions (`src/agent_hub/log/wraps.py`, `catchup.py`; "the hub answers the endpoint with the same function"); it stores a wrap only if the rule holds in its state.
- two devices differ: every online holder computes the list, so several devices wrap the same slot; a device with another rule copy hands a key to a recipient the others would not serve.
- verdict: removed
- why: only a key holder can wrap, so this cannot go to the blind hub; it ends on runners when they hold no `cred` key (P6) and no `org` or `wg` key (P7).
- adr538: P6, P7
- risk: high

### CR-58  What counts as the same operation (dedupe fields)
- where: `src/agent_runner/crypto/dedupe.py` `dedupe_fields` (145), `_BUILDERS` (94), `idempotency_fields` (153)
- names: `agent_runner.crypto.dedupe:dedupe_fields`, `agent_runner.crypto.dedupe:DEDUPE_TYPES`, `agent_runner.crypto.dedupe:idempotency_fields`, `agent_runner.crypto.dedupe:dedupe_tag`
- kind: policy-check
- decides: which operation types have duplicate protection and which normalised fields make two requests the same.
- inputs: the operation's plaintext parameters, the workgroup key.
- hub knows today: only the opaque tag, which it compares (`agent_hub/operations/dedupe.py`); the field rules exist in its copy (`agent_hub/crypto/dedupe.py`) but it never sees the fields.
- two devices differ: two releases compute different tags for the same request; a duplicate commit, pull request or merge is then not recognised.
- verdict: moves
- why: the tag must be computed where the plaintext is; with sealed parameters that is the guest or the central executor, one implementation.
- adr538: P7 ("the duplicate join of `test.run` and the formal checks of sealed parameters move with the other checks")
- risk: medium

### CR-59  Hub-side append checks copied onto the device without a caller
- where: `src/agent_runner/crypto/log/batch.py` `check_batch` (63); `src/agent_runner/crypto/log/rotation.py` `lost` (52), `self_owed` (60)
- names: `agent_runner.crypto.log.batch:check_batch`, `agent_runner.crypto.log.rotation:lost`, `agent_runner.crypto.log.rotation:self_owed`, `agent_runner.crypto.log.rotation:losers`
- kind: policy-check
- decides: the rotation obligation and wrap distribution of an append batch - the hub's decision at `POST /v1/orgs/{org}/log`.
- inputs: entries and wraps of a batch.
- hub knows today: the hub decides this itself (`src/agent_hub/log/batch.py`).
- two devices differ: no effect today - nothing in `src/agent_runner` outside `crypto/` imports `batch` (a search found no caller); `rotation.self_owed` and `rotation.lost` are used by `verify` for the state only.
- verdict: removed
- why: a hub rule carried on the device without use; keeping it invites a second, diverging decision.
- adr538: none
- risk: low

### CR-60  An automatic login replaces only a login of the same account
- where: `src/agent_runner/login/requests.py` `own_choice`, `_store`; `src/agent_runner/login/program_login.py` `_login`, `_store`; `src/agent_runner/login/unattended.py`; `src/agent_runner/credentials/subscriptions.py` `check_account`; `src/agent_runner/credentials/program_records.py` `_store_primary`; `src/agent_runner/quota/program_account.py` `other_account`
- names: `agent_runner.login.requests:own_choice` (listed in `tests/platform/runner_decisions/WP-25.json`, `ceiling` 9)
- kind: policy-check
- decides: that a login the automation finished, for which no person named the address, replaces a stored login only of the same account; any other is refused (`token_invalid`) and nothing is stored.
- inputs: who finished the login, the address in the sealed request, the account and address in the stored login and in the new one.
- hub knows today: none of these inputs at the time of the write; request, record and login are sealed for it.
- two devices differ: only when their releases do - the check reads nothing but the request, the record and the login it is about.
- verdict: moves
- why: a business rule applied to content, none of the four necessities of ADR-820 section 3 (`REVIEW.md` "A device decides nothing (E-76)"); the hub must not read that content, so by section 1 the central executor decides it, together with the login of CR-14.
  Added after #3379 (32aeedb0e), which brought the name; the inventory had missed it.
- adr538: P2
- risk: low

## Notes

- **Test vectors.**
  The five `vectors.py` files under `src/agent_runner/crypto/` (about 8 000 lines) are confirmed test-vector generators: each is headed "Copied from src/agent_hub/.../vectors.py", builds deterministic vectors with fixed keys and nonces, and has no importer in `src/agent_runner` outside the vectors modules themselves.
  Their heads and their complete function lists were read, not every line of vector data.
- **Gap in ADR-538.**
  `cfpages` runs `cloudflare.pages_deploy` and `cloudflare.pages_rollback` on the runner with a person's sealed token, but ADR-538 never mentions Cloudflare (a search of the file for "cloudflare" and "pages_deploy" finds nothing).
  Its sections 2 and 4 name only `github.*`, `mail.find` and `dfx.debug`.
  CR-43 to CR-46 therefore have no package; they belong next to `dfx.debug` in P4 and in the removal list of its section 6.
  Whether the kinds `kas` and `personal_rules` in `crypto.credential.KINDS` have executors in other groups was not checked.
- **Not covered by ADR-538 at all** (it is about credentials and content): CR-01, CR-02 (acting user), CR-36 (runtime attribution), CR-37, CR-38 (credit pause and continuation), CR-47 to CR-49, CR-54, CR-59.
  CR-37 and CR-38 are the clearest case of the rule "a device only does what the hub tells it": the hub computes "exhausted" and the device decides everything that follows.
- **"Central" has two meanings here.**
  The hub is blind by design (ADR-003), so a decision that needs plaintext or keys (CR-03, CR-05, CR-08, CR-13, CR-55 to CR-58) cannot go to the hub application; it goes to the central executor or stays as a zero-trust check.
  One exception since rule E-83 (2026-12-14): the hub application reads the pull requests of the core repositories itself with a read-only GitHub App (ADR-1137), and since ADR-1316 D-2 whether a named linked pull request of any repository its installation reaches ended.
  Decisions on metadata the hub already holds (CR-36, CR-37, CR-38, CR-33, the bounds of CR-28) can go to the hub itself.
  A work package should say which of the two it means.
- **Implement together.**
  CR-01, CR-02 and CR-03 are one mechanism (stamp, re-check, use), and CR-36 and CR-38 consume the stamp.
  CR-13 is the base of CR-32, CR-43 and, as the same rule written a second time, CR-40.
  CR-27 to CR-31 are one unit (the issuer).
  CR-14 to CR-25 move as one unit with P2.
  CR-06, CR-12 and CR-50 share the question "which epoch to seal under".
- **Limits meant as global but counted per device.**
  The `dfx.debug` rate (CR-33), the issuer's daily room and key counts (CR-28, CR-29), the mailbox rollback memory (CR-40), the mailbox turn lock (CR-20), the platform-key upload memory (CR-52).
  Each silently multiplies or resets with the number of devices or with a failover.
- **Device clock used for a decision.**
  CR-24 (sign-in mail window), CR-29 (UTC day), CR-36 (billed interval), CR-42 (default `since`), CR-51 and CR-54 (timestamps of signed entries, low).
- **Local inputs that switch behaviour across devices.**
  The device kind (`org` or `platform`, CR-54) and the settings `AGENT_RUNNER_LOGIN_AUTOMATION`, `AGENT_RUNNER_LOGIN_SANDBOX`, `AGENT_RUNNER_GUEST_OPERATOR_ROOT`, `AGENT_RUNNER_DFX_KEY_MAX_*`.
  `GUEST_OPERATOR_ROOT` survives the ADR-538 strip and is the one the hub cannot see today (CR-26).
- **Copied rule code.**
  All of `agent_runner/crypto/` except `storage.py` and `prnotice.py` is a copy of `agent_hub/crypto` and `agent_hub/log`.
  For CR-55 to CR-57 the verdict "stays" or "removed" does not remove the skew risk while the copy exists; whether a test compares the two trees byte for byte was not checked.
- **CR-49 holds two verdicts in one item.**
  Its verdict field says `stays` for the reader verification; `private_refusal` and `user_member` inside it should move (see its `why`).
  A work package may split it.
- **Limits of this reading.**
  Hub files are named from a search of `src/agent_hub` by file name and symbol; the hub modules were not read.
  The package (P1 to P7) of each item is a reading of ADR-538 sections 2, 6 and 7.
  Callers in other groups (`quota.further`, `github.*`, `orchestrator.work`, `model.hosted`, `operations.pipeline`) are named but were not read.

Since WP-00 (2026-12-21, #1966) the settings of `config.MOVED_TO_HUB` named in this group are the hub's `decisions` (`hub.device_decision`, ADR-820); the device reads none of them.
