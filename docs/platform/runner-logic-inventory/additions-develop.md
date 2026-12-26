# Runner logic inventory: additions for device code develop brought after the inventory

The inventory was read at `develop` c8fe593.
When this pull request merged `develop` again (fc9d22e), the guard found
eight new device modules (the organization skill sets of ADR-433 and the GraphQL batch reads of ADR-809) and seven new
decision-shaped names, five of them in the skill modules and two in `model/retry.py`, where `develop` extended the continuation of a turn a model limit ended
(MQ-37).
They exist on `develop` already, so they are recorded here (ADR-820
section 6, the exception for a decision the inventory missed).
Line numbers refer to fc9d22e.

## Modules

`src/agent_runner/github/pullbatch.py` | none - batches the conflict watch's GitHub reads (the keeper's too until ADR-1316 P9a), transport
`src/agent_runner/model/retry.py` | AD-01
`src/agent_runner/skills/__init__.py` | none - package marker
`src/agent_runner/skills/consumers.py` | none - verifies and keeps signed settings
`src/agent_runner/skills/fetch.py` | AD-02
`src/agent_runner/skills/manifest.py` | AD-02
`src/agent_runner/skills/session_request.py` | AD-03
`src/agent_runner/skills/settings.py` | AD-03
`src/agent_guest/skills.py` | AD-04
`src/agent_guest/control_routes/skills.py` | none - answers a page of the installed skills and journals it
`src/agent_guest/mcp_tools/read_skill.py` | none - asks control for a page of the installed skills

## Items

### AD-01  The device keeps continuing a rate-limited turn for up to eight days
- where: `src/agent_runner/model/retry.py` `backoff` (98), `align` (145)
- names: `agent_runner.model.retry:backoff`, `agent_runner.model.retry:LIMIT_WAIT_S`, `agent_runner.model.retry:LIMIT_ATTEMPTS`, `agent_runner.model.retry:align`
- kind: retry-policy, schedule, threshold
- decides: that after the three continuations of MQ-37 a turn a rate limit ended is tried again every `limits.PROBE_S` until about eight days (`LIMIT_WAIT_S`) have passed, that the time of a waiting continuation follows the release of the used-up access, and when the device gives up and leaves the turn to the person (develop's extension of MQ-37).
- inputs: the guest's `stop_error` of the turn, the attempts in the device's table `runner.turn_retry`, the device's clock, the session state and the prompts waiting on the device.
- hub knows today: since 2026-12-11 the time of each scheduled continuation (`session_wait` with the cause `model_retry`, `hub.session.retry_wait_until`), only to show it in the task (`working/model_retry`), not to decide; besides it sees the continuation prompt and the outcome, and a model pause's `session_wait`.
- two devices differ: a turn that ended the same way is continued after its first wait (the provider's `Retry-After`, at least 10 s; one minute before 2026-12-11) on one device and given up on another of an older version; a session that moves to another device loses its count and starts the schedule again.
- verdict: moves
- why: when and how often the platform continues a person's turn is policy for every session alike (ADR-820 section 2: retry-policy); the hub keeps the count with the session and orders each continuation as it orders the other continuations of the platform (WP-22), the device delivers it.
- adr538: none
- risk: medium

### AD-02  The device reads an organization's skill set from GitHub with its own time limits and retries
- where: `src/agent_runner/skills/fetch.py` `load` (287), `pin` (144), `_take` (178), `trim` (225); `src/agent_runner/skills/manifest.py` `plan` (229), `check_skill` (282), `fits_guest` (294), `fits_pasting_guest` (303)
- names: `agent_runner.skills.fetch:load`, `agent_runner.skills.fetch:REQUEST_TIMEOUT_S`, `agent_runner.skills.fetch:LOAD_TIMEOUT_S`, `agent_runner.skills.fetch:TOTAL_TIMEOUT_S`, `agent_runner.skills.fetch:MIN_ATTEMPT_S`, `agent_runner.skills.fetch:RETRY_DELAYS_S`, `agent_runner.skills.fetch:CACHE_BYTES`, `agent_runner.skills.manifest:plan`, `agent_runner.skills.manifest:check_skill`,
  `agent_runner.skills.manifest:fits_guest`, `agent_runner.skills.manifest:fits_pasting_guest`, `agent_runner.skills.manifest:PASTED_BLOCK_CHARS`, `agent_runner.skills.manifest:PASTED_BACKTICKS`
- kind: retry-policy, threshold, policy-check, local-state
- decides: that the set is pinned and read with the task owner's own GitHub connection, how long one request, one attempt and the whole load may take (30, 300, 480 s), that `source_unreachable` is tried again after 5 and 20 s, which files of the repository form a valid set (the manifest's limits and checks), and which sets the device keeps per commit.
  Also which valid set is too large for a guest that pastes every `SKILL.md` into the harness (a block over 57 344 characters or more than 64 backticks in a row).
- inputs: the source of the setting, the owner's cached `github` record, GitHub's answers, the device's clock and its cache directory.
- hub knows today: the outcome per start (`session.skills` audit row: outcome, origin, SHA, number of skills, error).
- two devices differ: the same start succeeds on one device and fails `source_unreachable` on another with other limits or an older version; a device with a kept set answers from its cache while another reads GitHub; a different version accepts a different set.
- verdict: moves
- why: the read with a person's GitHub connection is a credential function that ADR-538 P4 moves to the central executor; rule E-76 adds that the central executor pins and checks the set once for the session and hands it sealed to the guest, with the time limits and the retry of the platform, instead of each device deciding them.
- adr538: P4
- risk: medium

### AD-03  Which skill source applies to a start, how long the device waits for it, and that the start fails without it
- where: `src/agent_runner/skills/session_request.py` `amend` (136), `_caught_up` (57); `src/agent_runner/skills/settings.py` `load` (86)
- names: `agent_runner.skills.session_request:amend`, `agent_runner.skills.session_request:CATCH_UP_S`, `agent_runner.skills.session_request:_caught_up`, `agent_runner.skills.settings:load`
- kind: choose, admit, threshold
- decides: the source of a session (the workgroup's override, else the organization's source), how long the device catches up on the settings before it fails the start `settings_unreadable` (20 s), and that a start fails `skills_unavailable` or `guest_outdated` instead of starting without the set.
  A set over the bounds of `fits_pasting_guest` (AD-02) is `guest_outdated` as well on a guest without `ADR-433-on-demand`.
- inputs: the verified `settings.skills` events the device kept, its inbox state, a probe of the hub, the guest's features.
- hub knows today: the settings events (sealed) and the outcome of each start; it does not decide which source applies.
- two devices differ: a device that has not caught up fails the start that another device makes; a device of another version resolves an override differently.
- verdict: moves
- why: which source applies to a session is a rule of the platform that the party which reads the workgroup's settings decides once (the hub from metadata, or the central executor for the sealed setting, ADR-538 section 4a) and sends with the session start; the device installs what it gets and fails visibly with `decision_missing` when it gets nothing.
  Refusing a start without the set stays the platform's rule; only where it is decided moves.
- adr538: P7
- risk: medium

### AD-04  The guest's last check of the skill set it installs
- where: `src/agent_guest/skills.py` `check` (168), `imitates` (111)
- names: `agent_guest.skills:check`, `agent_guest.skills:imitates`, `agent_guest.skills:MAX_FILE_BYTES`, `agent_guest.skills:MAX_SET_BYTES`, `agent_guest.skills:MAX_BLOCK_CHARS`,
  `agent_guest.skills:MAX_DESCRIPTION`, `agent_guest.skills:MAX_PATHS_BYTES`
- kind: policy-check
- decides: that the guest refuses a set with duplicate names or paths, a protected path segment, content that is not canonical, files, a set, a description, the paths of a skill or the harness block over the bounds, or a `SKILL.md` that imitates a line only the platform writes.
- inputs: the `harness.skills` of the session request.
- hub knows today: the outcome of the start.
- two devices differ: guests of different goldens refuse different sets, so a set starts on one VM and fails on another.
- verdict: moves
- why: the checks are a rule on content (`policy-check`), not a physical necessity of ADR-820 section 3: the rule and its bounds are the sender's (`skills.manifest`, WP-33), so the hub - for the sealed set the central executor - checks a set once and sends the rule's parameters (protected segments, platform lines, size bounds) with it;
  the guest applies what it is sent (ADR-820 section 1, D-820-5), refuses loudly where it is missing and decides nothing of its own.
- adr538: none
- risk: low
