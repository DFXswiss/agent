# Decisions on the device: inventory and moves

Status: working basis, 2026-12-08, read at `develop` c8fe593; the change of the device code up to `develop` d20d3fd
(#797: a checkpoint leaves out the agent program's file history) was read as well and added (CT-08, GU-35). Line
numbers in the items refer to c8fe593, except CT-08, CT-09 and GU-35, which refer to d20d3fd, SE-37, which
refers to fc9d22e (#778 replaced the method it named), and the items of
`additions-develop.md` and `additions-review.md`, which refer to the merged head of this pull request. The device modules `develop` added up to fc9d22e (the skill sets of
ADR-433, the continuation after a model limit) were read and added as well
([additions-develop.md](runner-logic-inventory/additions-develop.md), AD-01 to AD-04); changes of `develop` to modules
that existed before were checked by the guard's scan. The Telegram channel of the hosted orchestrator that `develop`
added up to ffdd2a3 (#706, `src/agent_runner/telegram/`) was read completely and added
([additions-telegram.md](runner-logic-inventory/additions-telegram.md), TG-01 to TG-14, package WP-34); the other device code it changed up to then is in [additions-develop-2.md](runner-logic-inventory/additions-develop-2.md) (DV-01 to DV-06, mostly the model binding of #791). The device code `develop` changed up to ceded4c (the GitHub webhooks of #808 and #838, the CI order of #817 and ten more pull requests) was read as well ([additions-develop-3.md](runner-logic-inventory/additions-develop-3.md), DW-01 to DW-05, and the existing items it extends), and so was the device code it changed up to 20cb08e (the subagent on another device of #675, #857 and #561; [additions-develop-4.md](runner-logic-inventory/additions-develop-4.md), DX-01) and up to 57c8c4a (the migration check and the merge lock of #855; [additions-develop-5.md](runner-logic-inventory/additions-develop-5.md), DY-01 and DY-02) and up to 35e617f (the handover of #674, the task wipe of #776, the approval gate of #871, the production logs of #775 and #874, the voice messages of #835 and six more pull requests; [additions-develop-6.md](runner-logic-inventory/additions-develop-6.md), EA-01 to EA-06, EB-01 to EB-07, EC-01 to EC-04), and the 13 device modules five pull requests merged next to the guard of #820 added up to bfd6583 (#883, #886, #819, #384, #882; [additions-develop-7.md](runner-logic-inventory/additions-develop-7.md), ED-01 and ED-02). Owner's decision [E-76](KONZEPT.md#e-76) (2026-12-08):
a device of the platform contains no logic beyond carrying out what the hub gives it. Every choice, ranking, estimate,
fallback, retry policy, admission by a rule of its own, schedule, election and policy threshold is made centrally and
sent as a result; the device measures and reports, executes and reports back
([ADR-820](adr/820-a-device-decides-nothing.md)). This is the counterpart of
[frontend-logic-inventory.md](frontend-logic-inventory.md) (rule [E-58](KONZEPT.md#e-58), the clients) for the
devices, and it extends [ADR-538](adr/538-a-runner-is-only-hardware.md) (rule [E-62](KONZEPT.md#e-62), credentials and
session content) to decisions.

"Device" is the code that runs on a device: the runner `src/agent_runner` on its host (also the CI controller
`agent-ci` and the Mac controller) and the guest agent `src/agent_guest` in each of its VMs, with the legacy modules the
runner imports (`agent_cli.pg`, `keys`, `account_login`, `store`, `a38_review`, `a38_errors`, `local_ci`) and the two
`a38_review` and `local_ci` call (`readme_only`, `object_ids`) and the three the approval gate of #871 calls (`a38_guard`,
`pr_guard_config`, `a38`, with the six modules of `a38_job_adapters` whose config parsers `a38` runs); the modules `account_login` imports for its sign-in
(`ai_accounts`, `drivers`, `private_file`, `token_keepalive`) are loaded but never called by the runner. The agent
tool `src/agent_platform` is installed in each VM as well (`/opt/agent-orch`), where the guest runs it for a hosted
orchestrator; it acts there as the user's client of the hub and falls under rule E-58 and
[frontend-logic-inventory.md](frontend-logic-inventory.md), not under this inventory (ADR-820 section 1, open
decision D-820-6). `src/agent_doubles` (test doubles) does not run on a device in production.

Every module of the runner and the guest was read completely, by area; each area has its own file with every item in
full (where, the names that carry it, kind, what it decides, inputs, what the hub knows today, the consequence when two
devices decide differently, verdict with its reason, the ADR-538 package that already moves it, risk). A second, fresh
reading of a random sample of the modules marked "no decision" and a classification of every name the guard flags
added what the first reading missed (the `additions-*` files):

- **Sample check** ([additions-sample.md](runner-logic-inventory/additions-sample.md)): 45 modules drawn at random
  (seed 20261208) from those marked "no decision" were read completely by a session that had not written the
  inventory, and gave no new item; 10 more modules it chose as the most likely to hide a decision gave three (AS-01 to
  AS-03), each a small rule inside a module whose line named only its mechanics.
- **Names the guard flags** ([additions-runner.md](runner-logic-inventory/additions-runner.md),
  [additions-guest.md](runner-logic-inventory/additions-guest.md)): every flagged name that no item named was judged
  on its definition and every use; nine carried a decision no item covered (AR-01 to AR-05, AG-01 to AG-04; AR-05,
  the writer window of a typed turn of #636, was added after it, with line numbers of e5d951d).
- **Settings** ([additions-settings.md](runner-logic-inventory/additions-settings.md)): the eight runner settings no
  item named (provider endpoints, login programs, the platform model key) are AM-01.

## Verdicts

- **moves**: the hub decides and sends the result (or, for content the hub must not read, the central executor of
  ADR-538); the device carries it out and fails visibly with `decision_missing <field>` when the value is missing.
- **removed**: not needed once the hub decides (a second copy of a hub rule, a local cache of a decision, a
  device-side election).
- **stays**: a physical necessity of the device (ADR-820 §3): its own hypervisor, hardware and processes; the
  mechanics of reaching the hub, a VM or a process; a cryptographic check that protects the device from a dishonest hub;
  a last-line interlock that refuses a physically impossible instruction loudly.

| Risk | moves | removed | stays | total |
|---|---|---|---|---|
| high | 138 | 10 | 4 | 152 |
| medium | 198 | 22 | 13 | 233 |
| low | 92 | 22 | 78 | 192 |
| total | 428 | 54 | 95 | 577 |

577 items in 815 modules; 347 modules decide nothing (their line in the module table names why).

## The five highest risks

1. MI-31 - a desired state without the section `agent_profiles` deletes the stored profiles on the device, which means every right for every session: a missing field widens the rights of review, read-only and orchestrator sessions instead of failing closed (WP-09).
2. GA-47 - the merge gate judges verdicts and separation of duties from the operation rows of one device, so a `rejected` verdict given on another device is not seen and the merge goes through: the release rule of the platform depends on where a session happens to run (WP-29, with MI-33 and MQ-15).
3. CT-05 - each device decides from its own ledger whether a VM may be replaced, so one device replaces a VM whose session has no usable checkpoint and the work of that session is lost for good (WP-11, with VM-33 and VM-39).
4. MQ-40 - each device adds only its own uncounted cost to the platform budget, so several devices of one organization overshoot the day's budget together, and the same pattern lets a device with an older desired state cross to a billed access without consent (MQ-22): real money is spent by a per-device estimate (WP-21, WP-SUB).
5. CR-01 - the acting person of a turn is worked out and kept on the device, so after a move an operation is attributed to nobody or to another person: rights, GitHub identity, commit author and billing all hang on that one local stamp (WP-15).

## Work packages

Every item with the verdict "moves" or "removed" is in exactly one package, and no file belongs to two packages, so
separate sessions can implement them in parallel. The packages with their files, what the hub decides instead,
acceptance criteria and dependencies are in [work-packages.md](runner-logic-inventory/work-packages.md). Two packages
are their own tasks already and only referenced here.

| Package | Title | Items | Depends on | State |
|---|---|---|---|---|
| [WP-00](runner-logic-inventory/work-packages.md) | Foundation: the `decisions` of the desired state, and the device settings that become its fields | 9 | none | planned |
| [WP-01](runner-logic-inventory/work-packages.md) | The hub names the VM of a session and orders the life cycle of session VMs | 19 | WP-00, WP-LOAD | planned |
| [WP-02](runner-logic-inventory/work-packages.md) | The hub names the image version, orders golden switches and updates of the device | 11 | WP-00, WP-01 | planned |
| [WP-03](runner-logic-inventory/work-packages.md) | Work VMs: the hub owns the queue, the sizes, the scope and the life cycle | 21 | WP-00, WP-04, WP-LOAD | planned |
| [WP-04](runner-logic-inventory/work-packages.md) | Browser VMs and screen connections: start, idle time, restart and record limits from the hub | 6 | WP-00, ADR-538 P7 (WV-33) | planned |
| [WP-05](runner-logic-inventory/work-packages.md) | Dedicated Macs: the hub holds the stock, the queue and every release | 12 | WP-00, ADR-538 P4 (VM-48, VM-50, VM-55) | planned |
| [WP-06](runner-logic-inventory/work-packages.md) | Session start, failure classes and recovery are decided by the hub | 15 | WP-00, WP-01, WP-SUB, ADR-538 P3 (SE-21), ADR-538 P4 (SE-11, MI-30), ADR-538 P7 (SE-22) | planned |
| [WP-07](runner-logic-inventory/work-packages.md) | Prompt order, idle suspend, resume and subagents follow the hub's orders | 22 | WP-00, WP-01, WP-06, WP-SUB, ADR-538 P3 (SE-28), ADR-538 P7 (SE-32, SE-59, AS-01) | planned |
| [WP-08](runner-logic-inventory/work-packages.md) | Operations: checks, settings, expiry and retry schedule arrive with the operation | 15 | WP-00, WP-07, ADR-538 P1 (SE-42, SE-64), ADR-538 P4 (SE-40, SE-43, SE-44, SE-46), ADR-538 P7 (SE-41, SE-50, CR-58) | planned |
| [WP-09](runner-logic-inventory/work-packages.md) | Rights profiles: the hub sends the effective profile, a missing one fails closed | 3 | WP-00, ADR-538 P7 (MI-32) | planned |
| [WP-10](runner-logic-inventory/work-packages.md) | The guest takes its tools, rights, limits and rules from the session start | 15 | WP-00, WP-06, WP-09, ADR-538 P4 (GU-22, GU-24), ADR-538 P7 (GU-06, GU-07, AG-01) | planned |
| [WP-11](runner-logic-inventory/work-packages.md) | Checkpoints and restores: the hub holds the ledger and names the object | 20 | WP-06, WP-00, ADR-538 P4 (CT-24), ADR-538 P7 (CT-07, CT-08, CT-09, CT-11, CT-17, CT-18, CT-20) | planned |
| [WP-12](runner-logic-inventory/work-packages.md) | Working-mode drivers and pings run at the hub | 7 | WP-00, WP-07, ADR-538 P4 (MI-26), ADR-538 P7 (MI-28) | planned |
| [WP-13](runner-logic-inventory/work-packages.md) | Hosted orchestrator: the hub judges every relayed request and owns the pairing's exemptions | 7 | WP-00, ADR-538 P4 (MI-22, MI-24) | planned |
| [WP-14](runner-logic-inventory/work-packages.md) | Billing: the hub attributes runtime and orders every credit stop | 5 | WP-00 | planned |
| [WP-15](runner-logic-inventory/work-packages.md) | The acting person of a turn is stamped by the party that verifies the prompt | 5 | WP-00, WP-07 (AR-05), ADR-538 P4 (CR-03, CR-04), ADR-538 P7 (the prompt is verified centrally) | planned |
| [WP-16](runner-logic-inventory/work-packages.md) | Telemetry: the device reports raw measurements, the hub judges them | 6 | WP-00, ADR-538 P6 (CT-37) | planned |
| [WP-17](runner-logic-inventory/work-packages.md) | Outbox and sync: the hub orders every repair; sealing remnants leave the device | 9 | WP-00, WP-11, ADR-538 P4 and P6 (CT-32), ADR-538 P7 (CT-10, CT-29, CT-30) | planned |
| [WP-18](runner-logic-inventory/work-packages.md) | Platform read tools: scope, projection and limits are decided centrally | 7 | WP-00, ADR-538 P7 | planned |
| [WP-19](runner-logic-inventory/work-packages.md) | Checks of work VM content: the declared size and the test-run holds are reported as metadata | 4 | WP-00, WP-03, ADR-538 P7 | planned |
| [WP-20](runner-logic-inventory/work-packages.md) | CI: the central side holds the open heads and hands a device single jobs | 22 | WP-00, WP-LOAD, ADR-538 P4, ADR-538 P7 (MQ-03, MQ-04, MQ-05, MQ-07) | planned |
| [WP-21](runner-logic-inventory/work-packages.md) | Model relay: one central table of limits, exhaustion, budget, catalogue and prices | 23 | WP-25, WP-06, WP-00, WP-22, WP-SUB, WP-31, ADR-538 P3 | planned |
| [WP-22](runner-logic-inventory/work-packages.md) | Pausing, continuing and retrying a session for model reasons is ordered by the hub | 4 | WP-00, WP-SUB, ADR-538 P3 (MQ-36), ADR-538 P7 (MQ-35) | planned |
| [WP-23](runner-logic-inventory/work-packages.md) | DFX keys: no device elects itself issuer | 5 | WP-00, ADR-538 P3 | planned |
| [WP-24](runner-logic-inventory/work-packages.md) | Quota measurement, renewal and the credential caches: the hub names who measures and when | 11 | WP-00, WP-21, WP-26, ADR-538 P2, ADR-538 P5 (MQ-52, CR-12), ADR-538 P6 (CR-07, CR-09) | planned |
| [WP-25](runner-logic-inventory/work-packages.md) | Logins: program, sandbox, mailbox, time limits and checks are parameters of the request | 15 | WP-00, WP-31, ADR-538 P2, ADR-538 P6 (CR-17, CR-21, CR-26) | planned |
| [WP-26](runner-logic-inventory/work-packages.md) | GitHub identity and connection: one resolution, made centrally | 31 | WP-00, ADR-538 P4, ADR-538 P5 (GA-34), ADR-538 P6 (GA-26, GA-33, GB-09, GB-10, GB-11) | planned |
| [WP-27](runner-logic-inventory/work-packages.md) | GitHub workspace transfers: commit, checkout, merge preparation, push and rebase under one rule set | 36 | WP-00, WP-26, WP-28, WP-29, ADR-538 P4, ADR-538 P7 (GA-10) | planned |
| [WP-28](runner-logic-inventory/work-packages.md) | Branch keeper, conflict watch, moved-target check, outcomes and pull-request links run centrally | 27 | WP-00, WP-07, WP-11, ADR-538 P4 | planned |
| [WP-29](runner-logic-inventory/work-packages.md) | Merge gate and text rules: the hub holds verdicts, criteria and the rule texts | 15 | WP-00, WP-19, WP-20, WP-28, ADR-538 P4, ADR-538 P7 (GU-31) | planned |
| [WP-30](runner-logic-inventory/work-packages.md) | GitHub request budget and answer cache are held once per account | 9 | WP-00, WP-29, WP-27, ADR-538 P4, ADR-538 P6 (GA-15) | planned |
| [WP-31](runner-logic-inventory/work-packages.md) | Mail, debug sign-in, Pages deployments and released credentials: one central release check | 12 | WP-00, ADR-538 P4, ADR-538 P7 (CR-34, CR-46) | planned |
| [WP-32](runner-logic-inventory/work-packages.md) | Key, wrap and setting remnants that leave the device with the strip | 8 | WP-16, WP-02, WP-00, ADR-538 P5 (CR-52), ADR-538 P6, ADR-538 P7 (CR-50, CR-57, SE-61) | planned |
| [WP-33](runner-logic-inventory/work-packages.md) | Organization skill sets: the source, the pin and the read are decided centrally | 3 | WP-00, WP-26, ADR-538 P4, ADR-538 P7 | planned |
| [WP-34](runner-logic-inventory/work-packages.md) | Telegram bridge: the hub names the server of a bot, the central executor admits, links, delivers and mirrors | 16 | WP-00, WP-07, WP-13, WP-17, WP-24, ADR-538 P4, ADR-538 P6 (TG-05, TG-12), ADR-538 P7 (TG-06, TG-07, TG-08, TG-13, TG-14) | planned |
| [WP-LOAD](runner-logic-inventory/work-packages.md) | One load score per device | 16 | - | own task, pull request #819 |
| [WP-SUB](runner-logic-inventory/work-packages.md) | The hub chooses the subscription of a session | 11 | - | own task, pull request #818 |

Each package removes its names from its own allow-list file (`tests/platform/runner_decisions/<package>.json`) and
lowers that file's `ceiling` in the same pull request.

## The guard

`tests/platform/test_runner_decisions.py` keeps this picture true (ADR-820 §6):

- every module of `src/agent_runner`, `src/agent_guest` and the eighteen legacy modules of ADR-820 section 1 has a line in
  the module table below, and that line names every item the allow-list gives the module's names;
- every name of the device code with the shape of a decision (a function named after a choice, ranking, estimate,
  fallback, retry, admission, schedule, election or policy; a numeric module or class constant named after a time
  limit, interval, retry, hold, window, share or threshold (also in the plural), also one bound by tuple unpacking,
  derived from other names (`3 * POLL_S`) or holding a schedule of them (a tuple, list, set or dict, or the `len` or
  `sum` of a name); a `min`/`max` with
  `key=`; a call of `random`) and every runner setting is listed in one file of `tests/platform/runner_decisions/` -
  759 names and every setting today: `not-decisions.json` with the reason why it decides nothing (`transport`,
  `bound`, `physics`, `format`, `crypto`, `test`), `stays.json` with an item of the verdict "stays", or the file of
  the work package of its item (`WP-00.json` ... `WP-SUB.json`) for the verdicts "moves" and "removed"; a runner
  setting of a moved or removed item is listed in `WP-00.json`, which removes it from `config.py`, or in `WP-32.json`
  for the credential settings ADR-538 refuses at the strip (the four settings of MI-02 stay with `WP-LOAD.json`);
- a listed name the scan no longer finds fails (the lists shrink), and each package file holds exactly as many entries
  as its `ceiling` (456 together today), which only goes down: against the merge base with `origin/develop` an
  item may have no more entries in all package files together than before (a rename, a move between packages and a
  stricter verdict for a name of `stays.json` or `not-decisions.json` keep the count; a new package file counts too),
  except for a decision the inventory had missed (an entry whose item is new). Each package edits only its own file, so
  parallel packages never touch the same file or line of the guard; the figures of this document are those of its
  date and are not updated by the packages.

The scan is a net: a decision with an innocent name is not found by it, and `REVIEW.md` ("A device decides nothing")
covers that.

## Summary, sorted by risk

| ID | Risk | Verdict | Kind | Where | Decides | Package |
|---|---|---|---|---|---|---|
| CR-01 | high | moves | local-state, policy-check | `src/agent_runner/credentials/acting.py` `prompt_accepted` (162), `instruction_accepted` (267), `turn_ended` (284), `stamp` (288), `continuation` (185); `src/agent_runner/credentials/session_state.py` `observe` (20) | which person an operation, a runtime item or a platform-written continuation acts for; a second prompt by another author in an open turn makes it nobody. | WP-15 |
| CR-02 | high | moves | policy-check | `src/agent_runner/credentials/acting.py` `still_acting` (245) | whether a continuation or background GitHub work still acts for the remembered person (`wg:write`, or support with a `write` release) or for nobody. | WP-15 |
| CR-03 | high | moves | choose, policy-check | `src/agent_runner/credentials/acting.py` `identity_user` (141), `needs` (157), `opened` (315), `opened_identity` (331), `primary_record_id` (348), `cached_version` (305) | that a `github.*` operation uses only the task owner's records, and only while an acting user is known; refuses `no_actor`, `not_actor`, `shared` (foreign copy of the operator token), `app_form`. | WP-15 |
| CR-08 | high | moves | policy-check | `src/agent_runner/credentials/identities.py` `_author_key` (175), `verify` (201) | that an organization's record is usable only when its author is an active admin (or a non-revoked agent of one); a revoked author gives `author_revoked`. | WP-26 |
| CR-13 | high | moves | policy-check | `src/agent_runner/credentials/released.py` `open_released` (57), `released_to` (50) | that only the task owner's own instruction uses the owner's record, that the sealed `use.wgs` names the session's workgroup, and that the owner has explicit access there now. | WP-31 |
| CR-27 | high | moves | elect, local-state | `src/agent_runner/dfxkeys/issuer.py` `Issuer.observe` (229), `issuer_for` (545), `fallback_api` (107); `src/agent_runner/dfxkeys/reconcile.py` `step` (18) | that this device is an issuer candidate (platform kind and a usable management key file) and announces it; the hub then elects. | WP-23 |
| CR-28 | high | moves | admit, threshold, local-state | `src/agent_runner/dfxkeys/issuer.py` `Issuer.requests` (274), `Issuer.refusal` (307), `Issuer.issue` (345) | refusal with `no_headroom`, `device_has_key`, `org_limit` (50), `issuer_limit` (1000), `day_limit`; the key's limit is `min(headroom, cap 5 USD, room left today)`. | WP-23 |
| CR-29 | high | moves | threshold, local-state, measure-decide | `src/agent_runner/dfxkeys/issuer.py` `Issuer.granted` (320), `Issuer.day_left` (331), `Issuer.count` (336) | how much key limit may be granted per UTC day (500 USD by default) by this issuer. | WP-23 |
| CR-36 | high | moves | measure-decide, policy-check | `src/agent_runner/billing/meter.py` `measure` (143), `session_vms` (105), `split` (81), `pieces` (87) | who pays: an even split between the sessions in a holding state, an unheld VM is free, a first-seen VM starts now, a stopped VM's gap is free, and `triggered_by` from CR-01. | WP-14 |
| CR-37 | high | moves | admit, policy-check, retry-policy, local-state | `src/agent_runner/billing/pause.py` `stop_for_credit` (172), `_pause` (160), `charged` (87), `deferred` (93), `credit_holds` (100), `guest_control` (117) | which sessions the credit rule touches (all on a platform device, only `platform` access on an org device), interrupt and suspend for main sessions, stop for subagents, no prompt delivery meanwhile, credit before model pause, ten suspend attempts. | WP-14 |
| CR-38 | high | moves | schedule, policy-check, local-state | `src/agent_runner/billing/pause.py` `continue_after_credit` (199), `_continue` (219), `prompt_id` (111) | that an interrupted session is resumed and gets a prompt the device writes itself, for which person (CR-02), and that a model pause ends with it. | WP-14 |
| CR-43 | high | moves | policy-check | `src/agent_runner/cfpages/access.py` `token_for` (86), `_listed` (72), `_token` (77) | after CR-13, that the project is on the owner's sealed list and the token and account ID have the right form. | WP-31 |
| CT-03 | high | moves | threshold, local-state, admit | `src/agent_runner/contexts/checkpoint.py` `Checkpointer._export` (338), `_checkpoint` (241); `src/agent_runner/contexts/restore.py` `Restorer._limits` (615); `src/agent_runner/contexts/archive.py` `limits_for` (141) | up to which size a workspace is saved (else `omitted_too_large`), up to which transcript size a session can be saved at all (else `impossible`), and which archive a restore accepts. | WP-11 |
| CT-05 | high | moves | admit, policy-check, local-state | `src/agent_runner/contexts/checkpoint.py` `_ended` (172), `Checkpointer._drop` (412), `flush_vm` (457), `vm_pending` (468); `src/agent_runner/contexts/store.py` `drop_due` (221), `checkpoint_holds` (258), `_hold` (284), `fallback_times` (300); `src/agent_runner/contexts/vm_retire.py` `RETIRE_HOOKS` (50) | whether a failed checkpoint means "nothing to save", "impossible on this VM" or "dropped", and from that whether a VM is held back from a golden switch or `vm replace` (`checkpoint_due`, `checkpoint_missing`, `workspace_incomplete`, `checkpoint_impossible`). | WP-11 |
| CT-14 | high | moves | schedule, threshold, fallback | `src/agent_runner/contexts/restore.py` `Restorer.amend` (353-396), `wait_final` (466), `_settled` (483), `_wait_hub` (495) | how long a starting session waits for the last checkpoint of the session it continues (default 180 s), polling the local store or `GET /v1/device/state`, and that it continues "stale" when the wait runs out; no wait after a device failure. | WP-11 |
| CT-15 | high | moves | choose, rank | `src/agent_runner/contexts/restore.py` `order_key` (246), `choose` (254), `Restorer.amend` (369-396), `candidates` (512); `src/agent_runner/contexts/store.py` `objects_of_task` (476) | which checkpoint a session restores: it ranks its own cached objects (also ones the hub refused or never got) against the hub's `context` (own session, then source, then by session time), and after a hub `context_refused` may still pick a local-only object. | WP-11 |
| CT-23 | high | moves | schedule, rank, admit, choose, threshold | `src/agent_runner/contexts/outcomes.py` `WORK` (66), `due` (120), `_read` (142), `_links` (210), `_store_answer` (251), `round` (308); `src/agent_runner/contexts/tasks.py` `loop` (72) | which pull requests are read at GitHub and when (every 5 min, each at most every 15 min, 20 per round, oldest check first, never while a session of the task works here), with whose identity and whether that person may still act, and when a task's reports end. | WP-28 |
| CT-38 | high | moves | policy-check, admit | `src/agent_runner/queries/rights.py` `decide` (109), `ReadScope.outside_reach` (148), `require_org` (155), `readable` (178), `read_scope` (195); `src/agent_runner/queries/common.py` `workgroup` (57), `known_task` (104); `src/agent_runner/queries/device_api.py` `task` (207-223) | for every platform read whether the session may read the organization level, its own or another workgroup, or a task: owner and instructing person must both have access, the profile's reach and the "figures only" rule of an analysis apply, and the device must serve the workgroup. | WP-18 |
| CT-39 | high | moves | local-state, policy-check, threshold | `src/agent_runner/queries/consumers.py` `keep_read_event` (22); `src/agent_runner/queries/projection.py` `keepable` (93), `messages` (170), `_replay` (224), `_first_with_id` (238), `entries` (251) | what a session sees as a task's chat and as a whiteboard: replayed from the events this device happened to receive and can open, with its own rules for which entry wins, withdrawn prompts, cuts at 768 KiB, 1000 entries and text lengths. | WP-18 |
| DV-01 | high | moves | local-state, choose, fallback | `src/agent_runner/model/access.py` `binding` (319), `bound` (331), `_remember` (706), `walk` (597), `BINDING_SQL` (295) | that a session's binding is what this device stored at its first resolution (`runner.session.bound_family`, `bound_model_id`) and only otherwise the binding the hub sent (`Desired.bound_family`); that the first resolution binds the session to the family of the access the device's own walk picked and to the model it chose; and that a bound session runs that model as a required model whatever its entry says now. | WP-21 |
| DV-03 | high | moves | policy-check, admit, local-state, schedule | `src/agent_runner/model/gateways.py` `misbound` (327), `_ended_misbound` (340), `check_binding` (356), `refresh` (367), `refresh_all` (408, 423), `CHECKED` (105); `src/agent_runner/model/usage.py` `_foreign` (161), `REFUSED_MODEL` (157); `src/agent_runner/model/access.py` `Provisions.refused` (137), `bound` (340-341), `NOT_ALLOWED` (292) | at every renewal run, also for suspended sessions, that a session fails with `model_not_allowed` and its guest session is stopped when its gateway answered `400` for a model the device's catalog classes as another family, when its binding names another family than its access, or when its bound model is of the other family; a start or resume with such a binding is refused the same way. | WP-21 |
| EB-01 | high | moves | policy-check, admit, choose | `src/agent_runner/github/approval_gate.py` `evaluate` (177), `waived` (289), `reviews_sync` (311), `assess_sync` (374), `read_facts` (459), `publish` (646), `withdraw` (669), `withdraw_repo` (683), `release` (698), `judge` (736), `rule_of` (772), `apps` (799), `app_for` (822); `src/agent_runner/github/approval_policy.py` `Rule.head_allowed` (87), `Policy.serves` (129), `load` (228), `override` (252); `src/agent_runner/github/approval-policy.json`; the A38 guard's assessment it calls: `src/agent_cli/a38_guard.py` `assess_pull`, `collect_comments`, `fetch_pull`, `resolve_trusted_guard_config`, `select_gate_report` (3419), `choose_author_report` (671), `check_workflows_against_policy` (2133), `load_base_policy` (2973), `_active_policy` (3400); `src/agent_cli/a38.py` `load_policy` (296), `verify_report`, `MAX_TIMEOUT_S` (77); `src/agent_cli/pr_guard_config.py` `one_review_for` | whether a pull request gets the `agent/approval` check run `success` (open, no draft, a policy base, a head the release rule allows, no change under `.github/workflows/` or `.github/actions/`, no shared head, `mergeable` true, every required check present and green, the A38 review rule passed or waived by the owner's line); when a success is withdrawn; when held fork runs are approved; how far a repository's override may narrow the rule; and which App record acts. | WP-29 |
| EB-02 | high | moves | elect, local-state, choose | `src/agent_runner/github/approval_gate.py` `placed` (959), `run` (966); `src/agent_runner/github/approval_policy.py` `environment_of` (285), `Policy.enabled` (125); `src/agent_runner/config.py` `APPROVAL_GATE` (78, 302, 444-448, 626); `src/agent_runner/github/tasks.py` `TaskSpec("github_approval_gate")` (49) | that this device runs the gate when its operator set `APPROVAL_GATE=on` on a platform device (refused on an organization's device); that the environment is `dev` or `stg` by a `dev-` or `stg-` prefix of the hub host's first label and `prd` otherwise, an IP or `localhost` hub never running it; and that the policy's switch for that environment turns the gate on or off. | WP-29 |
| EB-06 | high | moves | choose, fallback, local-state, policy-check | `src/agent_runner/model/access.py` `ClaimUnanswered` (133), `CLAIM_UNANSWERED` (141), `anthropic` (563), `logs_read` (569), `kept` (582), `_claimed` (591), `refusal`, `resolve`; `src/agent_runner/model/policy.py` `logs_read` (119); `src/agent_runner/loki/reads.py` `READ_STATES` (34), `task_read` (40); `src/agent_runner/loki/claims.py` `needed` (34), `claim` (39) | that once the task has read logs (the hub's `logs_read` mark, or a `loki.query` of the task executing or succeeded on this device) the walk leaves out the `platform` step for every start, resume and fallback; that a session left with no other step waits, ends as a subagent with `LOGS`, or fails `model_quota_exhausted` or `model_access_unavailable`; and that while the hub sends `outside_claims` a platform step is first claimed with the outbox position, a `read` answer skipping it and an unanswered claim aborting the walk. | WP-21 |
| GA-01 | high | moves | policy-check, admit, threshold | `src/agent_runner/github/a38.py` `check` (136), `poster_id` (122), `GuardApi` (58); `src/agent_runner/github/comments.py` `comment` (17) | whether a comment counts as an A38 review comment (`text_rules.kind`) and, if so, whether it may be posted at all, by running the guard parser shipped with this runner; it fails closed when the posting account cannot be read. | WP-29 |
| GA-04 | high | moves | choose, policy-check | `src/agent_runner/github/app.py` `WANTED` (119), `wanted` (210), `narrowed` (224), `reads_of` (259), `scope_of` (278), `widened` (303), `reading` (294) | which repository and which permission set an installation token of a company App gets for an operation, and when it is widened by `workflows: write`. | WP-26 |
| GA-10 | high | moves | measure-decide, local-state | `src/agent_runner/github/checkout.py` `check` (84-85); `src/agent_runner/github/bundle.py` `check` (86-87); `src/agent_runner/github/merge_base.py` `check` (363-366) | records in the operation's pre-check data whether a repository is public; `workvm/public_ci.py` (other group) later refuses `test.run` and `agent a38 run` from this local record. | WP-27 |
| GA-12 | high | moves | admit, schedule, retry-policy, threshold, measure-decide, local-state | `src/agent_runner/github/client.py` `GitHubClient._gate_wait` (469), `_note_limit` (477), `_admit` (520), `_refusal` (547), `_ask` (626-674), `RateGate` (215), constants (82-84) | whether a request is sent now, waited for (up to 60 s), or failed `rate_limited` with a hold time; which failures are retryable; the lane admission of `quota.Budget.hold` (writes always, background above 30 %, reads above 5 %). | WP-30 |
| GA-16 | high | moves | policy-check, admit, choose | `src/agent_runner/github/commit.py` `commit_identity` (559), `_person` (391), `_company` (454), `_is_company` (446), `_co_authors` (530) | whether the named identities may be used, the company-account rules (same record, always signed, acting person as first co-author), who may be a co-author (a human who instructed the task, from prompts stored on this device), and that `signing: none` needs the workgroup setting. | WP-27 |
| GA-18 | high | moves | policy-check, threshold | `src/agent_runner/github/commit.py` `new_tree` (237), `file_mode` (227), `finish` (267), `scan` (312), `_check` (735-742), constants (162-164) | which workspace files become additions, modifications or deletions (protected names and skipped paths stay), the 500 files / 10 MiB / 50 MiB limits, the secret patterns, `no_changes` versus `allow_empty`, and which mode a file gets. | WP-27 |
| GA-30 | high | moves | choose, rank, fallback, local-state | `src/agent_runner/github/identity.py` `resolve` (685), `_explicit` (418), `_default` (439), `primary` (460), `resolved` (761) | which identity acts: parameter, session choice, task choice, workgroup default, organization default, signing-first preference, own primary, operator's account; and which failures hold the operation versus fail it. | WP-26 |
| GA-31 | high | moves | policy-check, admit | `src/agent_runner/github/identity.py` `usable` (360), `usable_in` (377), `private` (354), `member` (349), `valid_body` (395), `company_app` (389), `signer_owners` (511) | own record, enabled company record of the task's organization, or the operator organization's record; nothing but the own record in a private organization (also while its log is not loaded); a person's token stored as company account never acts. | WP-26 |
| GA-32 | high | moves | choose, rank, measure-decide | `src/agent_runner/github/identity.py` `_preferred` (665), `keyed_writer` (606), `keyed` (521), `may_write` (556), `app_writes` (580), `own_signs` (640), `signs_for` (589), `PREFERRING` (651), `SCANS` (601) | for branch-writing types, replaces the owner's primary record by the first cached record (owners in order, then by ID) that holds a key and whose token may push; cached records first, hub lists only when none qualifies. | WP-26 |
| GA-33 | high | moves | fallback, choose, local-state | `src/agent_runner/github/identity.py` `_operator` (481), `opens` (404) | when nothing else resolves, acts with the newest record (header time) of the device's `OPERATOR_GITHUB_ORG` whose body is the operator's token. | WP-26 |
| GA-38 | high | moves | schedule, elect, local-state | `src/agent_runner/github/keeper.py` `run_once` (1484), `candidates` (392), `CANDIDATES` (289), `FORK_CANDIDATES` (300), `TICK_S` (201), `_one` (1461), `running` (1450); scheduled by `src/agent_runner/github/tasks.py` `run_keeper` | a round every 120 s after the previous one ended; candidates are the pull requests whose `github.create_pull_request` succeeded on this device and whose task has a live main session here, plus the hub's assignment (`watch.extra`). | WP-28 |
| GA-40 | high | moves | choose, policy-check, admit | `src/agent_runner/github/keeper.py` `act` (726), `told_only` (712), `_write` (795), `_merged` (815), `workspace_is_head` (487), `signer_of` (562), `merge_commit` (583), `compute` (464), `read` (442) | conflict → notice; clean without findings → nothing; findings without renames → notice; renames and a clean workspace and a signer → the keeper commits a merge, moves the branch ref and replaces the workspace; otherwise `behind`. | WP-28 |
| GA-41 | high | moves | choose, admit, policy-check | `src/agent_runner/github/keeper.py` `keep` (1134-1149), `_client_data` (1105), `owner_writes` (1120), `Stand` (355), `_keep` (1409) | the acting person is the author of the session's last turn while that person still writes in the workgroup; the task owner must still write there; the repository must be on the workgroup's list; a protected head branch is never touched; the identity is resolved as for a `github.push`. | WP-28 |
| GA-42 | high | moves | local-state, schedule, admit, policy-check | `src/agent_runner/github/keeper.py` `notify` (937), `_notice_vm` (917), `_hand_over` (1084), `notice_of` (1054), `prompt_id` (400), `_settled` (1296), `_late` (1346), `findings_told` (1226), `_untold_merge` (1380), `seen` (383), `quiet_heads` (1241), `TEXTS` (240), `NAMED_MAX` (202) | what a session is told and when: one notice per base tip, older conflict notices dropped, findings told once, a suspended session resumed (a VM start) for a notice, which rounds are skipped from memory (`Seen`, `quiet_heads`). | WP-28 |
| GA-45 | high | moves | choose, policy-check, measure-decide, threshold | `src/agent_runner/github/keeper_migrations.py` `check` (386), `_numbered_renames` (310), `_id_renames` (333), `rivals` (241), `apply` (513), `stamp` (236), constants (102-106) | which migrations of a branch get which new number or ID (IDs from the device's clock and the other open pull requests it read), which references are rewritten, when nothing is renamed (`held`, repair branch), and what the note says. | WP-28 |
| GA-47 | high | moves | admit, policy-check, local-state | `src/agent_runner/github/merge.py` `_decide` (199), `merge_check` (417), `merge` (448), `list_reviews` (177-191) | whether a pull request may be merged: open, exact head, base not protected, the workgroup's criteria (passed verdicts, green checks, GitHub approvals) and separation of duties; using the platform verdicts and committers **this device knows**. | WP-29 |
| GA-48 | high | moves | admit, policy-check, local-state | `src/agent_runner/github/merge.py` `gate_of` (373), `required_checks` (267), `green_of` (313), `earlier_of` (330), `_decide` (229-263), `AGGREGATE` (347) | whether a repository's merge additionally needs green `agent/<name>` statuses of the app "agent CI": only when this device's home names the repository as gated, with the app login this device's CI controller named. | WP-29 |
| GA-49 | high | moves | admit, policy-check | `src/agent_runner/github/merge.py` `guarded_push` (390) | refuses `github.push` to the repository's default branch while any merge criterion is active. | WP-29 |
| GB-04 | high | moves | policy-check, rank, choose | `src/agent_runner/github/migration_numbers.py` `assess`, `settle`, `_numbered`, `_with_ids`, `_repairs`, `overlaps`, `describe`, `Reader.inputs` (424-686, 837-872); `src/agent_runner/github/pull_status.py` `_migrations` (274-303) | whether a pull request is blocked for its migrations, which number or ID each file must take (`free`), which pull request keeps a shared ID (lowest number), and whether a rename is an allowed repair. | WP-28 |
| GB-13 | high | moves | choose, policy-check, fallback | `src/agent_runner/github/ops.py` `data_client`, `_body`, `identity_body`, `identity_client`, `actor_client`, `client_of` (82-104, 201-257) | whether the operation acts with the resolved identity or the task owner's primary record, and refuses when the primary record or its owner changed since the pre-check. | WP-26 |
| GB-28 | high | moves | admit, schedule, rank, measure-decide, threshold, local-state | `src/agent_runner/github/quota.py` `Budget.hold`, `Budget.low`, `Budget.fair`, `Budget.behind`, `Budget.spend`, `lane_of` (160-168, 202-276) | which request goes now and which waits: writes always, background work not below 30 %, reads not below 5 %, and below 50 % a session over its even share waits. | WP-30 |
| GB-34 | high | moves | elect, policy-check, local-state, retry-policy | `src/agent_runner/github/revoke.py` `remember`, `_skipped`, `revoke`, `subscribe` (56-116); `src/agent_runner/github/reconcile.py` `step` (20-21, 31) | whether a token is revoked at GitHub when its record is deleted: only by the device that minted it, only while that device is an eligible reader, never the operator's token or an App; a failed revocation is not retried (the hash is forgotten first). | WP-26 |
| GB-35 | high | moves | local-state, fallback, choose | `src/agent_runner/github/selection.py` `store`, `enabled`, `choices`, `_task_choice`, `_child_choice`, `defaults` (97-197); `src/agent_runner/github/reconcile.py` `selection_step` (24-28, 31) | which identity a session acts with when the hub's last answer does not say: the stored answer stays without a desired state; an unlisted main session takes the task's identity from another session; an unlisted subagent takes the identity of its `subagent.request` or its parent's, else waits; a company record counts as enabled for every workgroup while the hub never sent the enablement list. | WP-26 |
| GB-39 | high | moves | policy-check | `src/agent_runner/github/tarsafe.py` `protected`, `repack`, `_info` (100-102, 201-254) | which repository files are withheld from a session's workspace (the agent's instruction and configuration file names of `PROTECTED_SEGMENTS`, and `.gitconfig`) and kept unchanged by commits; links are skipped; modes are reduced to 0600/0700. | WP-27 |
| GB-43 | high | moves | policy-check | `src/agent_runner/github/vendor_names.py` `findings`, `normalised`, `first_refusal`, `outgoing` (177-351); `src/agent_runner/github/text_gate.py` `vendor_free`, `issue_checked`, `TEXT_FIELDS` (50-82) | which words, footers and trailers make a text refused, in which parameters and in which outgoing GitHub requests. | WP-29 |
| GB-48 | high | moves | choose, policy-check | `src/agent_runner/github/watch.py` `_scope`, `_reader`, `_actor`, `_acting`, `_sealed_actor` (622-639, 732-740, 933-954, 1116-1127) | which person a read and a notice act for (the last turn's person while still a writer, else the person sealed into a relayed notice, else nobody: `actor_gone`), that the task owner must still write (`owner_gone`), and that a repository outside the workgroup's list is not read. | WP-28 |
| GU-01 | high | moves | policy-check, local-state | `src/agent_guest/policy.py` `Policy.evaluate` (353); `src/agent_guest/driver.py` `ClaudeCodeDriver.argv` (97); `src/agent_guest/sandbox/settings.py` `build_settings` (179); `src/agent_guest/harness.py` `TOOLS` (104) | which tools a session is offered and which calls the PreToolUse hook allows (rules 1 and 2). | WP-10 |
| GU-03 | high | moves | policy-check, local-state | `src/agent_guest/profiles.py` `disallowed_tools` (57), `writes_files` (45); `src/agent_guest/harness.py` `render` (274-277); `src/agent_guest/control_routes/hooks.py` `pre_tool_use` (202) | what the profiles named `analysis` and `orchestrator` may not do (no web search, no file tools, only five read tools), which tool prefix stands for which operation type, and which extra block the harness file gets. | WP-10 |
| GU-10 | high | moves | estimate, measure-decide, admit, local-state | `src/agent_guest/catalog.py` `ModelPolicy.within_budget` (47); `src/agent_guest/gateway_credentials.py` `_renewed` (177), `CredentialStore.charge` (208); `src/agent_guest/gateway.py` `Gateway._admit` (463), `_drain` (640) | whether the organization's daily budget is used up (`429 budget_exceeded`), from `spent_usd` of the last provisioning plus the cost this API process observed since, with a carry rule across renewals; and that an abandoned platform answer is read to its end so its cost counts. | WP-21 |
| GU-24 | high | moves | local-state, fallback | `src/agent_guest/harness.py` `load_rules` (227), `render` (260); `src/agent_guest/sessions.py` `SessionManager._prepare` (534), `_note` (1441), `notice_keys` (1448) | which platform rules (`/opt/agent-guest/harness/RULES.md` of the image) and which tool descriptions a session is started with; which sentence a resumed or restored session is told when the runner sent none. | WP-10 |
| MI-01 | high | moves | choose, local-state, fallback | `src/agent_runner/config.py` `_INTEGERS` (142-144), `load_config` (444-446); used in `vm/pool.py` (199-201), `vm/cli.py` (151-153), `vm/capacity.py` (162-177), `billing/meter.py` (99-116), `enroll/org.py` (332), `enroll/platform.py` (152) | The CPUs, memory and disk of every new workgroup VM (`VM_CPUS` 4, `VM_MEMORY_MIB` 8192, `VM_DISK_GIB` 20, or whatever the device's `runner.env` says). | WP-00 |
| MI-02 | high | moves | threshold, measure-decide, admit, local-state | `src/agent_runner/config.py` `_OPTIONAL_INTEGERS` (183-188), `_INTEGERS` (146-148), `VM_DISK_FREE_MIN_MIB_DEFAULT` (132); used in `admission.py` (588), `vm/tasks.py` (127-129), `vm/pool.py` (186, 203, 422), `workvm/service.py` (666, 693), `metrics/sampler.py` (151) | How much memory the host keeps, how busy the cores may be, and up to which load and free disk a running VM takes one more session. | WP-LOAD |
| MI-03 | high | moves | threshold, schedule, local-state | `src/agent_runner/config.py` `_INTEGERS` (149-153, 173, 176, 178); used in `prompts/deliver.py` (1103), `subagents/controller.py` (951), `vm/lifecycle.py` (1465, 1646), `vm/pool.py` (188, 204), `workvm/service.py` (137, 707, 713), `mac/service.py` (135, 137) | After how long an idle session is suspended, an idle VM stopped, an idle work VM stopped and a stopped one deleted, a browser torn down, and a dedicated Mac released or declared lost. | WP-00 |
| MI-06 | high | moves | admit, threshold, local-state | `src/agent_runner/config.py` `_workvm` (542-544), `WORKVM_SIZES` (193), `_INTEGERS` `WORKVM_DISK_QUOTA_GIB` (155); used in `workvm/service.py` (706, 712) | Which work VM sizes the device accepts (`standard`, `large`, `xlarge`; default up to `large`) and how much disk all work VMs may hold together (0 = no quota). | WP-00 |
| MI-07 | high | moves | schedule, threshold, local-state | `src/agent_runner/config.py` `_INTEGERS` (162-166); used in `contexts/env.py` (111-115) | How often a working session is checkpointed, above which size a workspace is left out or a transcript cannot be saved, how large the local cache is, and how long a restore waits for the final checkpoint. | WP-00 |
| MI-09 | high | moves | choose, local-state, fallback | `src/agent_runner/config.py` `load_config` (456); used in `sessions/service.py` (434), `login/requests.py` (527) | Which model catalogue the device uses: the file named in `MODEL_CATALOG`, else the packaged default. | WP-21 |
| MI-10 | high | moves | fallback, choose, local-state | `src/agent_runner/config.py` `load_config` (431-439); `src/agent_runner/cli.py` `CommandContext.config` (89-103), `_cmd_service_install` (166); used in `vm/pool.py` (193, 205), `login/profile.py` (106) | Whether the runner account gets root in the guest VMs and whether the mailbox automation runs, by default `on` for a platform device and `off` otherwise, each overridable in the device's environment. | WP-00 |
| MI-12 | high | moves | admit, policy-check, local-state | `src/agent_runner/config.py` `load_config` (512), `_user_ids` (863); used in `mac/requests.py` (35) | Which users may send the device request `mac.restore`. | WP-05 |
| MI-22 | high | moves | local-state, choose, measure-decide | `src/agent_runner/orchestrator/moves.py` `step` (168), `save` (114), `restore` (139), `_newest_cred` (62), `vouches` (194); `src/agent_runner/orchestrator/vm_retire.py` `flush` (24), `checkpoints` (48) | When the claimed orchestrator's keys are read from a guest and kept, under which credential key epoch (the newest the device holds), when they are put into another VM, and that a paused orchestrator session without a checkpoint may still be moved by the golden switch because its state is kept here. | WP-13 |
| MI-30 | high | moves | fallback, threshold, policy-check, local-state | `src/agent_runner/rules/session_request.py` `personal_rules` (71), `amend` (100), `quoted` (93), `usable` (53) | Whether a session starts with its owner's personal rules: not when the record is not cached and the hub does not answer within 0.5 s, not when the key is missing here, not when the text would pass the older guest's context bound. | WP-06 |
| MI-31 | high | moves | fallback, local-state, choose | `src/agent_runner/profiles/state.py` `effective` (80), `store` (51), `remember_child` (66), `named` (102); `src/agent_runner/profiles/reconcile.py` `step` (13) | Which profile a session works under: the hub's entry, else the answer remembered for a child, else the parent's (walked up the local session rows), else none; and that a desired state without the section deletes the stored profiles, which means every right for every session. | WP-09 |
| MI-32 | high | moves | policy-check, admit | `src/agent_runner/profiles/check.py` `operation` (43), `tool` (61), `read_refusal` (84), `read_profile` (77); `src/agent_runner/profiles/model.py` `allows` (55), `within` (59), `tool_type` (65) | Whether an operation type, a child's profile, a work VM or browser tool call, or a read beyond the session's reach is refused, including the mapping of tools to operation types and the list of workgroup-wide reads. | WP-09 |
| MI-33 | high | moves | policy-check, admit, local-state | `src/agent_runner/reviews/criteria.py` `refusal` (59), `counted` (43), `active` (38), `approvals_of` (87); `src/agent_runner/reviews/store.py` `verdicts` (69), `committers` (64), `session_commits` (59); `src/agent_runner/reviews/op_prechecks.py` `verdict_check` (21), `report_check` (30); `src/agent_runner/reviews/executors.py` `verdict` (21); called from `github/merge.py` (183-250, 395) | Whether a pull request may be merged (enough passed verdicts of the right profile on the head, none rejected, checks green, approvals), whether a session may give a verdict on a head it wrote, and whether a `security.report` names a known test run, all from `runner.operation` of this device ("found on this device"). | WP-29 |
| MQ-02 | high | moves | local-state, choose, policy-check | `src/agent_runner/ci/repos.py` `Repository` (98), `CiConfig` (136), `_repository` (182), `releases_of` (213); `src/agent_runner/ci/install.py` `repository_option` (480), `configuration` (641) | the set of repositories with CI, the task and session that are billed for release checks, the default VM size, which commit statuses are written, and which branch pairs are release rules. | WP-20 |
| MQ-03 | high | moves | admit, policy-check, local-state | `src/agent_runner/ci/attribution.py` `attribute` (57), `release_attribution` (68); `src/agent_runner/ci/controller.py` `Controller._pull` (633), `Controller._accept` (691) | a head runs only when a platform session created the pull request or a release rule names it; otherwise it is refused and remembered in memory. | WP-20 |
| MQ-04 | high | moves | choose, rank, fallback | `src/agent_runner/ci/area.py` `Area.pull` (318); `src/agent_runner/ci/links.py` `HubPulls.find` (123), `HubPulls._owner` (99) | the task, workgroup and session that bear the checks' runtime: the newest local `github.create_pull_request` row, else the first link in the order of the device's assignments and key epochs whose session is not marked adopted. | WP-20 |
| MQ-07 | high | moves | admit, policy-check, fallback, schedule | `src/agent_runner/ci/controller.py` `Controller._reviewed` (788), `Controller.advance` (772-784); `src/agent_runner/ci/github.py` `AppGitHub.first_review` (330), `_block_ok` (120); `src/agent_runner/ci/area.py` `Area.review` (345) | a head's checks start only after the defect-free first-run Review 1 comment of that head: the runner's own record first, else GitHub's comments at most once per `poll_seconds`; a release-rule head is exempt. | WP-20 |
| MQ-08 | high | moves | admit, schedule, measure-decide, elect | `src/agent_runner/ci/controller.py` `Controller._start` (814), `Controller.advance` (770-784); `src/agent_runner/ci/area.py` `Area.capacity` (352), `Area._run` (439) | a check starts when `WorkVms.can_start(size, kind=CI)` says a CI VM fits now, in the insertion order of the controller's heads and their checks; always on the device where the controller is installed. | WP-20 |
| MQ-11 | high | moves | policy-check | `src/agent_runner/ci/aggregate.py` `aggregate` (39); `src/agent_runner/ci/controller.py` `STATUS_OF` (152), `describe` (387), `Controller._post` (898) | the GitHub state of each check and of `agent/ci` (fail-closed aggregate), and which of them are posted (`statuses` of MQ-02). | WP-20 |
| MQ-13 | high | moves | choose, schedule | `src/agent_runner/ci/controller.py` `Controller._releases` (524), `release_title` (185), `release_body` (190); `src/agent_runner/ci/github.py` `AppGitHub.ahead` (389), `AppGitHub.open_release` (410) | opens a pull request at GitHub by itself when a release rule has none open and the head branch is ahead. | WP-20 |
| MQ-14 | high | moves | policy-check, rank, local-state | `src/agent_runner/ci/migrations.py` `MigrationGate.poll` (100), `MigrationGate._assess` (187), `MigrationGate._post` (240) | `agent/migrations` `success`/`failure` per head, including the tie-break between open pull requests (`migration_numbers.settle`, outside this group) and which pull requests are left unassessed after a failed read. | WP-20 |
| MQ-15 | high | moves | policy-check, local-state | `src/agent_runner/ci/tasks.py` `gated` (95), `checks_login` (101), `settings` (77); `src/agent_runner/ci/area.py` `Area.app` (358) | the merge gate is on for a repository when this device's `ci/area.json` lists it (written by hand); the account whose statuses count is whatever the local controller named, kept in memory. | WP-20 |
| MQ-21 | high | moves | choose, rank, fallback | `src/agent_runner/model/access.py` `_select` (282); `src/agent_runner/model/selection.py` `select` (139) | the order between own subscription, own API key, operator pool and platform key and the choice among them are made by the hub (ADR-818, `agent_hub.models.access`); what is left on the device is the model of the session on the access kind the hub ordered (`select` with the ordered kind as the only preference). | WP-SUB |
| MQ-22 | high | moves | policy-check, fallback | `src/agent_runner/model/access.py` `_steps` (576-588), `_offered` (467); `src/agent_runner/model/policy.py` `settings` (117), `preference` (91), `task_model` (104) | a DFX access is taken only with `own_to_dfx` or the task's consent, `platform` after a used-up pool only with `operator_to_platform`; missing values default to off/on/off. | WP-SUB |
| MQ-23 | high | moves | measure-decide, threshold, local-state | `src/agent_runner/model/access.py` `owner_status` (212), `_opened` (224), `_own_step` (358), `duplicate` (505); `src/agent_runner/model/provision.py` `further` (127), `owner_secret` (133); `src/agent_runner/model/limits.py` `Limits.recheck` (111) | the owner "belongs to own" when a record exists; a record this device cannot open makes the access unusable for 300 s; a record with the body of a further subscription counts as missing. | WP-21 |
| MQ-24 | high | moves | admit, policy-check, local-state | `src/agent_runner/model/operator.py` `Pool.allows` (346), `Pool.allowed` (294), `Pool._sealed` (314), `Pool._listed` (310), `Pool.former` (303), `Pool.ended` (323), `Pool.unsettled` (336), `configured` (578) | an organization gets token files by the verified platform log, else by the device's `AGENT_RUNNER_OPERATOR_SUBSCRIPTION_ORGS`; a shared subscription by the hub's `orgs` row and the record's sealed `use`; when a release has ended. | WP-21 |
| MQ-25 | high | moves | choose, rank, estimate, local-state | `src/agent_runner/model/operator.py` `bind` (443) | the choice of the pool entry (the subscription with the most free quota) is made by the hub (ADR-818, `agent_hub.models.access`); the device only binds the session to the entry the hub ordered and estimates nothing. | WP-SUB |
| MQ-26 | high | moves | measure-decide, threshold, local-state | `src/agent_runner/model/operator.py` `Pool.state` (346) | the blocks and deferrals of an entry after `401`, `403` and `429` are kept by the hub (`agent_hub.models.limits`); the device reports what it observed (`access_observation`) and only knows whether a token file is usable or ignored. | WP-21 |
| MQ-28 | high | moves | measure-decide, threshold, local-state | `src/agent_runner/quota/after_limit.py` `observe` (87), `schedule` (98), `measure` (148), `recheck` (163), `CHECK_S`, `REPEAT_S`; `src/agent_runner/model/limits.py` `PROBE_S`; `src/agent_runner/quota/subscription.py` `SubscriptionPoller.answer` | whether an access is exhausted is decided by the hub (`agent_hub.models.limits`); the device reads the quota of a subscription at once after a `429`, at most once per `CHECK_S` per access, and asks again until an answer or `REPEAT_S` after the first `429` - its own timing of a measurement. | WP-21 |
| MQ-29 | high | moves | policy-check, estimate | `src/agent_runner/model/limits.py` `model_week_until` (277), `family` (271), `Limits.week_until` (140), `Limits.used_up` (148); `src/agent_runner/model/access.py` `_week` (352); `src/agent_runner/model/gateways.py` `required_week` (157) | a session with a required model skips or leaves a subscription whose `weekly:<family>` window is full; a window without reset counts for `fetched_at + 900 s`. | WP-21 |
| MQ-30 | high | moves | choose, fallback, local-state, policy-check | `src/agent_runner/model/selection.py` `choose_model` (88), `platform_env` (94); `src/agent_runner/model/access.py` `serves` (474), `refusal` (483); `src/agent_runner/model/catalog.py` `load_catalog` (166); `src/agent_runner/model/provision.py` `platform_credential` (99), `_models` (118) | the owner's model when the device's catalog allows it for the access kind, else silently the kind's default; the allowed models, context limits and provider allow-list given to the gateway. | WP-21 |
| MQ-31 | high | moves | estimate | `src/agent_runner/model/usage.py` `usage_item` (128), `COST_BASIS` (71); `src/agent_runner/model/catalog.py` `Catalog.list_cost_micro_usd` (88) | `cost_micro_usd` of every request: the provider's cost for `platform`, else tokens times the list price of the device's catalog; a model without price costs 0. | WP-21 |
| MQ-33 | high | moves | choose, schedule, admit | `src/agent_runner/model/ordered.py` `attempt` (251), `resolve` (297), `_waits` (335), `TRIES`, `NEXT_S`, `POLL_S`; `src/agent_runner/model/session_request.py` `amend` (22) | the access and the wait of a start are the hub's order (ADR-818); the device's own rules left: after its check refused an order it takes the hub's next order for up to `NEXT_S`, fails the session after `TRIES` refused orders, and polls for the next order every `POLL_S`; the first prompt of a waiting main session is held back. | WP-SUB |
| MQ-34 | high | moves | schedule, fallback, choose, local-state | `src/agent_runner/model/fallback.py` `run_once` (516), `_run` (528), `check` (233), `_used_up` (212), `carry_on` (332), `_continue` (284), `_pause_guest` (189); `src/agent_runner/model/tasks.py` `run_fallback` (63) | every 5 s: interrupt a running turn and suspend the session, switch it to another access kind, stop a subagent, or end a pause and resume; "credit first" and "no flapping" are its own rules. | WP-SUB |
| MQ-40 | high | moves | admit, estimate, local-state | `src/agent_runner/model/provision.py` `platform_budget` (78), `budget_exhausted` (168); `src/agent_runner/model/access.py` `_platform_step` (434), `platform_body` (261); `src/agent_runner/model/uncounted.py` `budget` (124), `uncounted_micro` (95), `Marks.keep` (55); `src/agent_runner/model/gateways.py` `platform_budget_spent` (424) | refuses a platform session or subagent when the day's budget is spent; adds its own not yet counted cost to the hub's amount and never lets the amount fall within a day; a malformed budget counts as spent. | WP-21 |
| MQ-42 | high | moves | choose, rank | `src/agent_runner/model/hosted.py` `pool_org_of` (70), `org_for` (102); `src/agent_runner/model/access.py` `_hosted_step` (513) | the orchestrator's session uses the pool of the first organization by ID in which this device acts, the owner is a member and the pool serves. | WP-SUB |
| MQ-48 | high | moves | schedule, measure-decide, local-state | `src/agent_runner/quota/operator.py` `OperatorPoller.tick` (41) | reads the usage endpoint of each token file and shared entry every 900 s and reports it (`operator_quota`); the hub decides exhaustion and choice on it (ADR-818), the device uses the reading for nothing else. | WP-24 |
| MQ-50 | high | moves | schedule, retry-policy, choose | `src/agent_runner/quota/further.py` `FurtherPoller.attend` (272), `FurtherPoller.harvest` (240), `FurtherPoller.can_sign_in` (228) | logs a subscription in again without a person when it has a need and a mailbox, one login per record, again after 1 h or 6 h by blocker. | WP-24 |
| MQ-51 | high | moves | schedule, retry-policy, choose, local-state | `src/agent_runner/quota/renewal.py` `Renewer.renew` (220), `Renewer._exchange` (258), `flush` (155), `_rebase` (188), `Renewer._refused` (308), `_fields` (346); `src/agent_runner/quota/further.py` `FurtherPoller.renew_due` (147); `src/agent_runner/model/gateways.py` `hand_over` (406) | renews 1800 s before expiry or at once after a `401`; keeps the new refresh token in `runner.subscription_renewal` until the hub confirmed it; on a conflict decides whose tokens win; marks a record "log in again"; gives its own sessions the new token before the hub has it. | WP-24 |
| RV-02 | high | moves | choose, schedule | `src/agent_runner/workvm/capacity.py` `reclaim` (37), `RECLAIM` (44) | that a workgroup VM that needs memory gets it at once from the warm pool and the idle work VMs, which are stopped for it. | WP-03 |
| RV-03 | high | moves | policy-check | `src/agent_runner/orgs/book.py` `user_member` (404), `private_refusal` (411) | whether an org is the private org of its only active user (the gate of the main orchestrator's keys and of the hosted orchestrator's model access) and whether a person is an active user member of another org whose pool or identity may then be used. | WP-13 |
| SE-01 | high | moves | admit, measure-decide | `src/agent_runner/admission.py` `Admission.judge` / `Admission._judge` / `Admission.short` (501-540) | whether a session, work, browser, test or CI VM may start on this device now, and with which refusal reason (`cpu`, `memory`, `disk`, `macos`, `turn`). | WP-LOAD |
| SE-04 | high | moves | threshold, measure-decide, fallback, local-state | `src/agent_runner/admission.py` `host_cpu_sample` (124-148), `Admission.cpu_numbers` / `cpu_ok` (470-495), `cpu_load_max` (571) | how many idle cores a start needs, how long a booting VM counts (1 core for 30 s), the reserve work VMs leave for sessions, and which CPU source is used (`top`, else cores less the 1-minute load). | WP-LOAD |
| SE-08 | high | moves | choose, fallback | `src/agent_runner/sessions/start.py` `Starter._ensure_vm` (392-421), `Starter._origin_vm` (383) | on which VM the session runs: the hub's `vm_id_pref`, then the VM of the parent or `resume_from` session, then the VM manager's order (running VM with room, stopped one, pool, clone). | WP-06 |
| SE-09 | high | moves | threshold, measure-decide, fallback, retry-policy, choose, local-state | `src/agent_runner/startguard/reconcile.py` `agent_start_timeout`, `_start_again`, `_reason`; `src/agent_runner/sessions/start.py` `Starter.restart` (317-354) | when a start counts as stalled (120 s without CPU progress, 1800 s in all), that it is set up once more on another VM chosen by the device, and with which reason it ends otherwise (`capacity_exhausted` for a main session so that the hub retries, `agent_start_failed` for a subagent). | WP-06 |
| SE-10 | high | moves | choose, fallback, local-state | `src/agent_runner/sessions/start.py` `Starter._model` (485); wiring in `src/agent_runner/sessions/service.py` `build_env` | the access kind, model and credential of a session come from the hub's access order (`model.ordered.resolve`, MQ-33, ADR-818); the device provisions them and chooses none. | WP-SUB |
| SE-16 | high | moves | fallback, policy-check | `src/agent_runner/sessions/service.py` `vm_unreachable`, `vm_lost`, `vms_lost`, `vms_stopped` (262-329) | the fate of each session when its VM is unreachable, gone or found stopped: `suspended` (to continue from a checkpoint) or `failed` with `guest_unreachable` / `device_shutdown`, by state and depth. | WP-06 |
| SE-35 | high | moves | choose, admit, fallback | `src/agent_runner/prompts/resume.py` `Resumer._place` (289-298), `_resume_once` (226-243) | whether a suspended session resumes on its own VM, moves to another VM of the workgroup (when its checkpoint is complete), or waits without any transition because its VM is full (`vm_full`). | WP-07 |
| SE-40 | high | moves | policy-check, threshold, fallback | `src/agent_runner/operations/pipeline.py` `Pipeline._check` (500-540); `src/agent_runner/operations/checks.py` `check`, `effective`, `TYPES` (236-729); `src/agent_runner/operations/rules.py`; `src/agent_runner/subagents/target_checks.py` | whether a requested operation is valid at all: parameter rules per type, the workgroup's repository allow-list, protected branches, no author trailers in a commit message, a push only of the task's own commit, a subagent's model against the device's model catalog, the target of `subagent.instruct`/`stop`; it also fills defaults (`draft` from the settings). | WP-08 |
| SE-52 | high | moves | choose | `src/agent_runner/subagents/controller.py` `Subagents.start_child` (313-356), `_in_task_vm` (367) | that the child runs on the device that executed the `subagent.request`, with the parent's VM as first preference and otherwise by the device's VM rules; a child of a test workgroup stays in the task's own VM. | WP-07 |
| TG-01 | high | moves | elect, choose, rank, local-state | `src/agent_runner/telegram/bridge.py` `hosted` (134), `targets` (145), `candidates` (172), `following` (181), `_send_locked` (524), `Bridge.align` (701); `src/agent_runner/telegram/store.py` `serve` (103), `retire` (246); `src/agent_runner/telegram/reconcile.py` `step` (13) | which owners this device starts a poller and a mirror for (every owner with a cached bot record and a local main session it judges to be a hosted orchestrator), which local session it offers the hub (the newest first), and after a `403` which candidate it offers next (round robin over its own list); the session a Telegram text goes to is the one in its row `runner.telegram_poll`. | WP-34 |
| TG-06 | high | moves | admit, policy-check, fallback | `src/agent_runner/telegram/inbound.py` `classify` (217), `_act` (518), `handle` (530); `src/agent_runner/telegram/bridge.py` `_long_poll` (337), `_skip` (362); `src/agent_runner/telegram/client.py` `ALLOWED_UPDATES` (77) | that only a text of a person in a private chat whose user and chat are a linked account becomes a prompt, that forwarded, edited and non-text messages get the text-only answer, that service messages are ignored, that every other sender is refused and counted, and that an update too large to read is confirmed unread without telling its sender. | WP-34 |
| TG-07 | high | moves | retry-policy, threshold, fallback, local-state | `src/agent_runner/telegram/inbound.py` `_prompt` (401), `_not_ready` (420), `_hand_over` (464), `_refused` (483), `_hold` (497); `src/agent_runner/telegram/bridge.py` `_settle_updates` (245); `src/agent_runner/telegram/store.py` `mark` (285) | that a text waits while the session is paused, starting or on an older guest, that it is offered again every 5 s and at most 60 times, which refusals keep it and which end it, that an unknown outcome is handed over again, and that one waiting update stops the batch behind it. | WP-34 |
| TG-11 | high | moves | admit, threshold, local-state, policy-check | `src/agent_runner/telegram/linking.py` `handle` (112), `_record_missing` (132), `start_argument` (144), `on_start` (174), `with_account` (219) | that a `/start` whose code hash matches the open request links the sender's account and chat, that a sender is barred after five wrong codes, that 1 000 senders are counted per request and further strangers are barred at once, that at most ten accounts are linked, and that the open request and its misses live in memory. | WP-34 |
| TG-13 | high | moves | choose, schedule, policy-check, local-state | `src/agent_runner/telegram/mirror.py` `_due` (102), `_output` (151), `pending` (162), `mirror_once` (291), `_mirror` (317) | that only assistant text of the served session is mirrored, to every linked chat from its link time on, that a chat's later messages wait behind one that waits, that nothing goes out before the hub took a status and `getMe` confirmed the version, and how far back the drafts are read (a high-water mark in memory). | WP-34 |
| VM-01 | high | moves | threshold, measure-decide, admit, local-state | `src/agent_runner/vm/capacity.py` `compute` (158), constants (56-62, 289-304) | how much RAM a new VM may take now (overcommit x2, host reserve 4 GiB or `AGENT_RUNNER_MEMORY_RESERVE_MIB`, 208 MiB per VM, "low" below 10 %). | WP-LOAD |
| VM-03 | high | moves | threshold, fallback, measure-decide | `src/agent_runner/vm/capacity.py` `host_cpu_ratio` (313), `cpu_percents` (329); `src/agent_runner/vm/lifecycle.py` `VmManager.report` (379) | the load per core up to which VMs start when `CPU_LOAD_MAX_PERCENT` is unset; and it clamps `cpu_load_pct` and zeroes `room`/`vm_slots_free` so that the hub arrives at the device's own verdict. | WP-LOAD |
| VM-05 | high | moves | admit, measure-decide, schedule | `src/agent_runner/vm/lifecycle.py` `VmManager._take_slot` (1411), `_free_slot` (1373), `_refuse` (1403), `_slot` (1323) | whether a clone or restart is refused `capacity_exhausted` for `cpu`, `disk` (free < `VM_DISK_GIB`), `turn` (requests of another kind go first) or `memory`. | WP-LOAD |
| VM-06 | high | moves | choose, rank, fallback | `src/agent_runner/vm/lifecycle.py` `VmManager._make_room` (1446), `_give_room` (1388); `src/agent_runner/vm/capacity.py` `lru_victim` (358); `src/agent_runner/vm/records.py` `usage` (248) | the order pool VM, then idle work VMs, then the least recently used idle VM of another workgroup, and which VM is that victim. | WP-01 |
| VM-08 | high | moves | admit, measure-decide, local-state | `src/agent_runner/vm/lifecycle.py` `VmManager._host_gate` (573), `ensure_vm` (490-492); `src/agent_runner/vm/records.py` `refused_before` (312) | that a new main session is refused while the host is over its CPU bound or has less than 10 % really free RAM, unless the local store shows this device refused the previous attempt, which it reads as the hub's last resort. | WP-01 |
| VM-09 | high | moves | choose, rank, fallback | `src/agent_runner/vm/lifecycle.py` `VmManager._choose_once` (749), `_preferred` (885), `_from_stopped_or_new` (836), `_room_on` (822), `_new_vm` (1134) | the order preferred VM, running VM with room (smallest ID first), stopped VM (restart or replace), new VM, and which candidates are passed over (`full`, `disk`, `unmeasured`, `size`, `golden`, `cordoned`). | WP-01 |
| VM-10 | high | moves | admit, choose, policy-check | `src/agent_runner/vm/lifecycle.py` `Bond` (291), `VmManager._stays` (994), `_takes_running` (936), `_choose` (652); `src/agent_runner/vm/room.py` `Room.takes_resume` (136) | whether a resumed session is tied to its VM (subagent, incomplete checkpoint, task active), may leave with its checkpoint, or is refused `vm_full` and waits. | WP-01 |
| VM-12 | high | moves | measure-decide, estimate, threshold, fallback | `src/agent_runner/vm/room.py` `judge` (221), `measure` (284), `checker` (298), constants (79-105) | whether one more task fits on a VM: it estimates the new task as large as the largest one there, keeps a reserve (25 % or 2 GiB), bars on pressure, swap > 256 MiB, load > `VM_LOAD_MAX_PERCENT`, free disk < `VM_DISK_FREE_MIN_MIB`; an unanswered guest (2 s) has no room. | WP-01 |
| VM-14 | high | moves | choose, local-state, threshold | `src/agent_runner/vm/pool.py` `VmSettings` (182), `VmSettings.current_size` (208), `Provisioner._provision` (577); `src/agent_runner/vm/lifecycle.py` `idle_pass` (1647), `_from_stopped_or_new` (869) | CPUs, memory and disk of every new VM (`AGENT_RUNNER_VM_CPUS`, `VM_MEMORY_MIB`, `VM_DISK_GIB`), and that a VM of another size takes no new session, is replaced or is stopped once empty. | WP-01 |
| VM-17 | high | moves | local-state, policy-check | `src/agent_runner/vm/pool.py` `VmEnv.guest_params` (317), `VmEnv.operator_root_stale` (342), `Pool.purge` (657), `Pool.take` (744) | whether the runner account has root in every guest (`AGENT_RUNNER_GUEST_OPERATOR_ROOT`, default on for platform devices and off for own devices), and that a pool VM booted with the other value is deleted. | WP-01 |
| VM-30 | high | moves | choose, local-state | `src/agent_runner/vm/records.py` `ready_golden` (263); `src/agent_runner/vm/golden.py` `Builder.build` (515), `Builder.adopt` (768), `Builder.retire` (816), `load_source` (196); `src/agent_runner/vm/cli.py` `cmd_build` (140) | the newest locally built `ready` golden is the one for all new VMs; its content (the pinned agent CLI version, guest version, image digest) comes from the release installed on the device or from `AGENT_RUNNER_GOLDEN_TEMPLATE`; an operator's local build or retire changes it. | WP-02 |
| VM-32 | high | moves | schedule, choose, admit, policy-check | `src/agent_runner/vm/golden_switch.py` `judge` (188), `GoldenSwitch.run_pass` (249), `GoldenSwitch._switch` (337), `_pause` (425), `_release` (431), `_replace` (474); `src/agent_runner/vm/lifecycle.py` `replacement` (1143); `src/agent_runner/prompts/deliver.py` `Deliverer.pause` | which outdated VM moves when; that idle main sessions are paused for it (the hosted orchestrator's main session only when the hub marks it `orchestrator_kept` and its state is kept here, 2026-12-10), that resting subagents are ended, that a stopped VM is started for fresh checkpoints, and the order (requested VMs first, then by ID). | WP-02 |
| VM-33 | high | moves | policy-check, fallback, local-state | `src/agent_runner/vm/golden_switch.py` `GoldenSwitch.forced` (302), `GoldenSwitch.outgrown` (316), `covered` (332); `src/agent_runner/vm/reconcile.py` `step` (25) | that a session continues without the state of its old VM - when a request by hand came after the hold was reported, or by itself when the guest is below the runner's minimum and an older checkpoint exists. | WP-02 |
| VM-44 | high | moves | admit, policy-check | `src/agent_runner/mac/service.py` `macs_for` (147-149); `src/agent_runner/mac/manager.py` `Macs.request` (188), `idle_pass` (591); `src/agent_runner/mac/reconcile.py` `step` (20-22) | that a request is refused and an assigned Mac released (and its box erased) when the organization's credit is used up - only on a device of kind `platform`. | WP-05 |
| VM-45 | high | moves | schedule, threshold, measure-decide, local-state | `src/agent_runner/mac/manager.py` `Macs.idle_pass` (584); `src/agent_runner/mac/tasks.py` `run_mac` (18) | every 30 s: release at `until`, after `MAC_IDLE_SECONDS` (3600) without call and running job, or after `MAC_LOST_SECONDS` (300) unreachable; every release erases the box. | WP-05 |
| VM-46 | high | moves | admit, schedule, measure-decide | `src/agent_runner/mac/manager.py` `Macs.session_ended` (615), `Macs.reconcile` (636), `_held` (647); `src/agent_runner/mac/session_state.py` `observe` (22); `src/agent_runner/mac/records.py` `task_active` (272) | that a task Mac is released and erased when no other session of the task is active in the local store, at a session's end and after a restart. | WP-05 |
| VM-52 | high | moves | policy-check, local-state | `src/agent_runner/mac/requests.py` `restore` (34-38) | that only the users of `AGENT_RUNNER_MAC_OPERATORS` of this device may ask for a DFU restore. | WP-05 |
| VM-53 | high | moves | choose, estimate | `src/agent_runner/mac/billing_vms.py` `macs` (19) | that a task Mac is borne evenly by the task's sessions in a holding state on this device, else by the requesting session; the erase is not billed. | WP-14 |
| WV-02 | high | moves | admit, threshold, local-state | `src/agent_runner/workvm/manager.py` `WorkVms.check_new` (1200), `WorkVms.size_for` (1126), `sizes_fit` (4389); `service.py` `workvms_for` (706) | refuses (`limit_exceeded` / `params_invalid`) every VM above the device's configured largest size. | WP-03 |
| WV-06 | high | moves | admit, choose, local-state | `src/agent_runner/workvm/manager.py` `WorkVms._call_vm` (3546), `WorkVms._implicit` (3594), `WorkVms._begin` (3654), `WorkVms._start` (3685), `WorkVms._start_done` (3665) | that `workvm_exec` or `workvm_browse` without a VM starts one on this device with no operation at the hub, joins a start in flight, and answers a kept failure once. | WP-03 |
| WV-07 | high | moves | schedule, rank | `src/agent_runner/workvm/manager.py` `WorkVms._queued` (1412), `WorkVms._turn` (1646), `WorkVms._obtain` (1281, 1311) | who gets the next free room on this device: FIFO by the place's age, stopped VMs waiting for their own slot do not block, and the admission ranks kinds (`agent_runner.admission`, other group). | WP-03 |
| WV-10 | high | moves | admit, measure-decide, threshold | `src/agent_runner/workvm/manager.py` `WorkVms._fits` (1726), `WorkVms._disk_fits` (2005), `WorkVms.can_start` (1714), `WorkVms._obtain.attempt` (1311), `WorkVms._resume_queued.attempt` (2573); `service.py` `workvms_for.free_memory_mib` (686) | whether a VM may start now: RAM above the reserve with overcommit, the CPU bound, the disk quota, a free slot. | WP-LOAD |
| WV-12 | high | moves | rank, choose, measure-decide | `src/agent_runner/workvm/manager.py` `WorkVms._free_a_slot` (1399), `WorkVms._make_room` (1686), `WorkVms._drop_one_stopped` (1705), `WorkVms._drop_one_pooled` (2012), `WorkVms._drop_pooled_in` (2668), `WorkVms.give_way` (2461), `WorkVms.idle` (2485), `WorkVms._unused` (2502) | which other task's VM is stopped (least recently used idle one) and which stopped VM's disk is deleted (the oldest, when the disk quota is short) so the current request fits. | WP-03 |
| WV-15 | high | moves | threshold, schedule, local-state | `src/agent_runner/workvm/manager.py` `WorkVms.idle_pass` (2723), `WorkVms._idle_one` (2745), `WorkVms.stop` (2509) | stops a VM after `WORKVM_IDLE_SECONDS` (600) without a call or job and deletes a stopped VM with its disk after `WORKVM_KEEP_STOPPED_SECONDS` (86400). | WP-03 |
| WV-17 | high | moves | admit, policy-check | `src/agent_runner/workvm/manager.py` `WorkVms._check_credit` (1191), `WorkVms._call_vm` (3537); `reconcile.py` `credit_pass` (50); `testrun.py` `TestRuns._stop_reason` (482); `browser.py` `Browsers.credit_pass` (726); `service.py` `workvms_for` (763) | refuses new VMs and resumes, stops running VMs, cancels test runs and closes browsers of an organization without credit, and only when `device_kind == "platform"`. | WP-03 |
| WV-36 | high | moves | policy-check, choose | `src/agent_runner/workvm/billing_vms.py` `work_vms` (35) | that a task VM's interval is split among the task's sessions in a holding state on this device, else borne by the requesting session; that a CI VM is billed as `ci` to the session of its row; that a login VM is not billed. | WP-14 |
| WV-38 | high | moves | policy-check, admit | `src/agent_runner/workvm/public_ci.py` `decide` (231), `visibility` (217), `is_a38_run` (183), `concerned` (168); `op_prechecks.py` `run_check` (19); `manager.py` `WorkVms._public_a38` (3441) | refuses `test.run` (`repo_not_allowed`) and `workvm_exec` of `agent a38 run` for a public repository. | WP-19 |
| WV-39 | high | moves | policy-check, admit | `src/agent_runner/workvm/full_suite.py` `refusal` (125), `reviewed` (85), `bundle_heads` (70), `targets` (110), `is_full_suite` (65); `op_prechecks.py` `run_check` (26); `manager.py` `WorkVms._public_a38` (3455) | refuses `agent a38 run` / `agent a38 job` until a defect-free Review 1 comment of the bundle's head was posted "in any task of this runner". | WP-19 |
| WV-40 | high | moves | policy-check, admit | `src/agent_runner/workvm/journal.py` `workvm_call` (444), `Calls._answer` (353) | whether a session's rights profile allows a work VM or browser tool (`forbidden` otherwise). | WP-09 |
| CR-57 | high | removed | policy-check, choose, elect | `src/agent_runner/crypto/log/wraps.py` `cred_readers` (114), `revoked_agents` (74), `anchored` (89), `may_wrap` (144), `may_wrap_cred` (161), `check_wrap` (209); `src/agent_runner/crypto/log/catchup.py` `missing_wraps` (26), `missing_cred_wraps` (77), `catch_up_epochs` (70) | the readers of every scope key and of a user's credential key (consent, revoked agents, explicit access), and the list of wraps "any key holder" creates for those who lack one. | WP-32 |
| DV-02 | high | removed | policy-check, fallback, rank | `src/agent_runner/model/access.py` `FAMILY_OF` (287), `KINDS_OF` (290), `family_serves` (298), `foreign` (303), `family_kinds` (310), `serves` (533-534); `src/agent_runner/sessions/desired.py` `FAMILIES` (72) | which access kind belongs to which provider family, whether a model is one of another family (the device's catalog allows it only for access kinds of other families), that a bound session walks only the kinds of its family, and that when the owner's preference names no kind of that family the session walks every kind of the family in the device's own `AUTO_ORDER`. | WP-21 |
| DV-04 | high | removed | admit, policy-check, local-state, fallback | `src/agent_runner/contexts/restore.py` `Restorer._refuse` (592), `Restorer.restore` (618), `Restorer.amend` (408-424), `Restorer.fallback` (490-491), `_family` (821), `_crossed_unbound` (830), `refused_reason` (839), `MODEL_FAMILY_LINE` (144); `src/agent_runner/contexts/store.py` `crossed` (440), `access_of` (426); `src/agent_runner/sessions/events.py` `fail` (78-79), `CROSSED_REASON` (33) | that a checkpoint is not restored when its session failed with `model_not_allowed` on this device (the local mark `model_crossed`), when that session ran before the binding existed on a model of the other family than its access, or when its family (the local row, else the family the hub named) differs from the restoring session's; that after the hub's `context_refused` with reason `model_family` a cached checkpoint may still be chosen; and that the session then starts a new conversation with a harness line worded on the device. | WP-11 |
| GA-26 | high | removed | admit, policy-check, local-state | `src/agent_runner/github/device_flow.py` `connect` (483-496), `_check_org` (380), `_operator_account` (318), `_connected` (467-468) | that a user listed in the device's `OPERATOR_GITHUB_USERS` is connected with the operator's token file instead of a device flow; that a company connect is answered only for the device's `OPERATOR_GITHUB_ORG` and only for an admin of an organization this device serves; that such a user gets no signing key. | WP-26 |
| GA-34 | high | removed | admit, measure-decide, local-state | `src/agent_runner/github/identity.py` `resolve` (709-713), `waiting_helps` (294), `receives` (302), `_refreshed` (321), `available` (786), `KEY_ABSENT` (200) | `github_not_connected` (held, waits for a key or a connect) versus `identity_unavailable` (final) from whether this device can ever receive the owner's credential key; the formal check's cheap "any identity may exist here". | WP-26 |
| GB-09 | high | removed | choose, local-state, policy-check | `src/agent_runner/github/operator.py` `approved`, `for_org` (73-92) | whether a `github.connect` stores the operator's token as the user's or organization's credential instead of running the device flow. | WP-26 |
| GB-11 | high | removed | policy-check, local-state | `src/agent_runner/github/operator.py` `foreign_copy` (171-184) | that a user's `github` credential equal to the operator's token is never used when the user is not the operator's user. | WP-26 |
| MI-11 | high | removed | choose, admit, threshold, local-state | `src/agent_runner/config.py` `load_config` (417-430, 458-478, 493-496), `_operator` (779), `_operator_github` (819), `_URL_DEFAULTS` (194), `_usd_micro` (760); listed in `doctor/checks.py` `CREDENTIAL_SETTINGS` (168) | Which provider endpoints and credentials the device uses, which organizations and users may use the operator's subscriptions and GitHub token, and the spend caps of DFX keys (5 USD headroom, 50 per organization, 1000 keys, 500 USD per day). | WP-32 |
| MQ-27 | high | removed | local-state, threshold, retry-policy, fallback | `src/agent_runner/model/operator.py` `Pool.scan` (365), `Pool._entry` (409), `_stale` (908), `_fetch` (918), `_shared_entry` (943), `_expired` (987), `refresh_shared` (996), `ensure` (880); `src/agent_runner/model/access.py` `upstream_anthropic` (182) | which files are tokens, when the device's copy of a shared record is too old to hand out (60 s margin, one fetch per 60 s), and to which upstream URL the credential goes (the device's upstream setting, else the default). | WP-21 |
| MQ-38 | high | removed | choose, fallback, schedule, admit | `src/agent_runner/model/gateways.py` `refresh_all` (356), `refresh` (316), `target` (114), `owner_target` (137), `operator_target` (175), `withdraw` (255), `_moved` (278), `on_purge` (380); `src/agent_runner/model/tasks.py` `tick` (37) | every 2 s and on every desired state: keep, re-provision, move the session to another pool entry, or take the access away and fail the session with `model_access_unavailable`. | WP-21 |
| CR-49 | high | stays | policy-check | `src/agent_runner/orgs/book.py` `OrgBook.author_may_write` (267), `OrgBook.assigned_at` (272), `OrgBook.pull_scopes` (252), `OrgBook.assignments` (241), `user_member` (404), `private_refusal` (411) | whether a prompt's author may write and which scopes the device pulls, from its verified log copy. | - |
| CR-55 | high | stays | policy-check | `src/agent_runner/crypto/log/state.py` `OrgState` (153); `src/agent_runner/crypto/log/verify.py` `apply` (644), `_apply_type` (638), `platform_join` (537); `src/agent_runner/crypto/log/platform.py` `PlatformState` (94), `apply_platform` (367); `src/agent_runner/crypto/log/rotation.py` `required_set` (30) | who is an admin, who reads and writes which workgroup, which device is assigned, which org has platform access or the operator's subscriptions, who is support - as a state machine over signed entries. | - |
| CR-56 | high | stays | policy-check, threshold | `src/agent_runner/crypto/log/events.py` `KIND_RULES` (117), `has_right` (262), `check_event` (316), `check_right_at_head` (341) | which event kind which kind of author may write with which right; what a support person may write; the 600 s epoch grace (hub only). | - |
| CT-27 | high | stays | admit, local-state | `src/agent_runner/sync/push.py` `Pusher._fail` (338), `_prepare` (302), `run` (625); `src/agent_runner/sync/outbox.py` `sync_fatal` (383), `clear_fatal` (388) | that the device stops sending anything to the hub (stored flag, survives restarts) until an operator clears it on the device, while its sessions keep running. | - |
| AD-01 | medium | moves | retry-policy, schedule, threshold | `src/agent_runner/model/retry.py` `backoff` (98), `align` (145) | that after the three continuations of MQ-37 a turn a rate limit ended is tried again every `limits.PROBE_S` until about eight days (`LIMIT_WAIT_S`) have passed, that the time of a waiting continuation follows the release of the used-up access, and when the device gives up and leaves the turn to the person (develop's extension of MQ-37). | WP-22 |
| AD-02 | medium | moves | retry-policy, threshold, policy-check, local-state | `src/agent_runner/skills/fetch.py` `load` (280), `pin` (141), `_take` (175), `trim` (222); `src/agent_runner/skills/manifest.py` `plan` (225), `check_skill` (299), `fits_guest` (316) | that the set is pinned and read with the task owner's own GitHub connection, how long one request, one attempt and the whole load may take (30, 300, 480 s), that `source_unreachable` is tried again after 5 and 20 s, which files of the repository form a valid set (the manifest's limits and checks), and which sets the device keeps per commit. | WP-33 |
| AD-03 | medium | moves | choose, admit, threshold | `src/agent_runner/skills/session_request.py` `amend` (131), `_caught_up` (52); `src/agent_runner/skills/settings.py` `load` (86) | the source of a session (the workgroup's override, else the organization's source), how long the device catches up on the settings before it fails the start `settings_unreadable` (20 s), and that a start fails `skills_unavailable` or `guest_outdated` instead of starting without the set. | WP-33 |
| AS-01 | medium | moves | choose, fallback, threshold | `src/agent_runner/subagents/results.py` `final` (102), `_outputs` (76), `_same_message` (55), `drafts` (44) | that the result of an instruction is the newest message of a transcript turn at or above its `turn_floor` and below its `turn_ceiling`, else the child's newest message when the next prompt was accepted, else the newest message at all, joined from the records of that message and cut to 64 KiB; drafts older than the child's creation minus one minute are not read. | WP-07 |
| CR-04 | medium | moves | local-state, choose | `src/agent_runner/credentials/acting.py` `attribution` (365), `instructors` (376) | the list and order of humans offered as co-authors and whether a person's account may be named. | WP-15 |
| CR-06 | medium | moves | choose, retry-policy | `src/agent_runner/credentials/cache.py` `put` (387), `newest_epoch` (345), `current_slot` (352), `_transient` (371) | under which `CK` epoch a record is sealed (the newest this device holds), that an unverifiable current record may be replaced, and three attempts on `version_conflict`. | WP-24 |
| CR-11 | medium | moves | policy-check, retry-policy | `src/agent_runner/credentials/subscriptions.py` `store_login` (294), `KEPT` (60) | which body fields survive a re-login, that the primary record and another owner's record are refused, and up to three attempts. | WP-24 |
| CR-14 | medium | moves | choose, fallback, local-state, policy-check | `src/agent_runner/login/requests.py` `claude_login` (495), `_login` (439), `_plan` (414), `_stored` (207), `_store` (382) | full login or setup-token relay by `subscription_id`; whether the automation runs (`AGENT_RUNNER_LOGIN_AUTOMATION`); the address to sign in with (request, then record, then mailbox); that an agent's consents are ignored; fall-back to the relay on any automation failure. | WP-25 |
| CR-17 | medium | moves | choose, local-state | `src/agent_runner/login/requests.py` `_sandbox` (334); `src/agent_runner/login/sandbox.py` `vm_sandbox` (137), `ProcessSandbox.start` (212) | a login VM or a browser process on the host (`AGENT_RUNNER_LOGIN_SANDBOX`), and `no_sandbox` when the device has no work VMs; the picture quality ladder `QUALITIES` and `CALL_TIMEOUT` of the sandbox are mechanics. | WP-25 |
| CR-20 | medium | moves | local-state, schedule, policy-check, threshold | `src/agent_runner/login/automation.py` `Driver` (143), `Driver.register` (296), `Driver.hold` (221), `mail_lock` (70), `authorize` (334) | at most 16 page steps; that logins sharing one mailbox take turns; that a consent box is ticked exactly when the owner consented (`consent_missing`, `account_missing` otherwise). | WP-25 |
| CR-23 | medium | moves | choose, fallback, local-state | `src/agent_runner/login/unattended.py` `login` (87), `mailbox_of` (58), `_run` (105) | mailbox and address of the re-login, that it needs `LOGIN_AUTOMATION` on this device, that a check for humans is given up at once, and the outcome class (`renewed`, `human_check`, `login_failed`, `mailbox_missing`). | WP-25 |
| CR-24 | medium | moves | policy-check, threshold, measure-decide | `src/agent_runner/login/mailcode.py` `_newest` (96), `sender_domain` (81), `code_in` (55) | INBOX only, sender exactly at `mail_from`, received after "address sent" minus 5 s, newest first, bounded count and size. | WP-25 |
| CR-26 | medium | moves | local-state, choose | `src/agent_runner/login/profile.py` `apply` (77) | per device whether the login automation is on and whether the runner account gets root in every guest VM; an explicit `AGENT_RUNNER_*` wins; without a profile the device kind decides. | WP-25 |
| CR-30 | medium | moves | schedule, threshold, policy-check | `src/agent_runner/dfxkeys/issuer.py` `Issuer.poll_keys` (402), `Issuer.poll` (416), `Issuer.adjust` (451); `src/agent_runner/dfxkeys/tasks.py` `run` (19) | every key is read every 60 s; its limit becomes spend plus `min(headroom, cap)`; a key not named `dfx-...` is never touched; a revoked key's last spend is repeated. | WP-23 |
| CR-31 | medium | moves | schedule, threshold | `src/agent_runner/dfxkeys/issuer.py` `Issuer.sweep` (478), `Issuer.prune` (506) | that a `dfx-...` key neither listed nor requested for 10 minutes is deleted at the provider, and that rows of keys the provider no longer has are dropped. | WP-23 |
| CR-33 | medium | moves | admit, threshold, local-state | `src/agent_runner/dfxdebug/limits.py` `check` (59) | at most 2 open queries and 20 per minute per sign-in owner - counted over the sessions of that owner on this device. | WP-31 |
| CR-39 | medium | moves | local-state, policy-check | `src/agent_runner/billing/state.py` `origin` (62) | `platform`, `operator` or `own` for the usage item's cost basis; an unrecorded access counts as `platform`. | WP-21 |
| CR-40 | medium | moves | policy-check, local-state | `src/agent_runner/mail/mailboxes.py` `released` (69), `_mailbox` (50), `_newest` (106) | a mailbox counts when its sealed `use.wgs` names the workgroup, its owner has explicit access now and its version is not older than the newest this device has seen. | WP-31 |
| CR-45 | medium | moves | retry-policy, threshold | `src/agent_runner/cfpages/executors.py` `failure` (111), `lost` (158), `unexpected` (171), `_unsettled` (297); `src/agent_runner/cfpages/client.py` `Api.settled` (278), `Api._assets` (208), `smoke` (395), `_read` (350) | a failure is retryable only before the create or rollback request left the device; 60 status reads 2 s apart; 12 smoke tries 5 s apart; one repeat with a new upload JWT after 401/403; redirects only to `https` on the same host. | WP-31 |
| CR-58 | medium | moves | policy-check | `src/agent_runner/crypto/dedupe.py` `dedupe_fields` (145), `_BUILDERS` (94), `idempotency_fields` (153) | which operation types have duplicate protection and which normalised fields make two requests the same. | WP-08 |
| CT-01 | medium | moves | schedule, threshold, local-state | `src/agent_runner/contexts/session_state.py` `observe` (31); `src/agent_runner/contexts/store.py` `mark_due` (99), `mark_periodic` (124); `src/agent_runner/contexts/checkpoint.py` `Checkpointer.round` (606); `src/agent_runner/contexts/env.py` `ContextEnv.interval_s` (49) | which session states make a checkpoint due, that a working session is saved every `CONTEXT_INTERVAL_SECONDS` (default 600), and that an orchestrator session or an "impossible" session is never due. | WP-11 |
| CT-04 | medium | moves | retry-policy, threshold | `src/agent_runner/contexts/checkpoint.py` `retry_delay` (124), `Checkpointer._postpone` (427), `_take_safely` (436); `src/agent_runner/contexts/store.py` `postpone` (318) | that a failed export is retried 5 s doubling to 1 h and dropped for good after 8 attempts. | WP-11 |
| CT-07 | medium | moves | measure-decide, local-state | `src/agent_runner/contexts/checkpoint.py` `Checkpointer._watch_turn` (300), `_missed_end` (314); `src/agent_runner/contexts/archive.py` `_line_facts` (220) | that a `working` session whose conversation ended with a final answer and did not change between two exports is probably idle, and sends the guest the control action `end_turn`. | WP-11 |
| CT-08 | medium | moves | policy-check, choose | `src/agent_runner/contexts/gitpart.py` `HISTORY` (67), `REBUILDABLE` (69), `_scan` (307), `_rebuildable` (343), `_decide` (353), `reduce` (408); `src/agent_runner/contexts/checkpoint.py` `Checkpointer._checkpoint` (269) | which files are not stored in a checkpoint: files equal to the pushed commit, untracked directories named `node_modules`, `.venv`, `__pycache__` and five more, and - since develop d20d3fd (#797), for every archive, also one without a base - the agent program's file history (`HISTORY`, `transcript/file-history/`). | WP-11 |
| CT-12 | medium | moves | retry-policy, fallback | `src/agent_runner/contexts/checkpoint.py` `_expired` (189), `Checkpointer.upload` (476), `Checkpointer._expired` (510), `_retry` (543), `upload_round` (550); `src/agent_runner/contexts/store.py` `uploads` (490) | from error codes and JSON pointers whether an upload is retried, whether the hub "expired" it (then a new checkpoint is taken), or whether the object is `refused` for good and stays only on this device; 8 uploads per pass, oldest first. | WP-11 |
| CT-13 | medium | moves | threshold, local-state, schedule | `src/agent_runner/contexts/checkpoint.py` `Checkpointer.evict` (563) | that the newest object per task is always kept, older ones go once they are no longer uploading, and above `CONTEXT_CACHE_MIB` (default 20 480) the oldest non-newest objects go whatever their state, also ones not uploaded yet. | WP-11 |
| CT-17 | medium | moves | policy-check | `src/agent_runner/contexts/restore.py` `compatible` (264), `Restorer.restore` (572-575) | that a checkpoint is refused (`version_incompatible`, fresh start) when the VM's agent is older than the highest version written in the transcript. | WP-11 |
| CT-18 | medium | moves | fallback, policy-check | `src/agent_runner/contexts/restore.py` `Restorer.fallback` (449), `restored_line` (297), `fit_note` (196), `pending_text` (173), `Restorer._where` (431) | that on any restore failure the session starts fresh with an instruction to read the task's messages, and which sentence the agent gets about where it continues, what is missing and what was cut. | WP-11 |
| CT-21 | medium | moves | policy-check, schedule, fallback, retry-policy | `src/agent_runner/contexts/prlinks.py` `register` (44), `_stored_adopted` (83), `_post` (110), `round` (138); `src/agent_runner/contexts/store.py` `settle_own_adoptions` (570), `pr_link_work` (595) | whether a session counts as creator or adopter of a pull request, that an adoption is registered only after `LINK_WAIT_S`, that an own re-adoption is settled without registration, and that the link is sent without its sealed body when the hub refuses the field. | WP-28 |
| CT-22 | medium | moves | policy-check, choose, schedule, retry-policy | `src/agent_runner/contexts/involvement.py` `target` (80), `register` (118), `_retry` (181); `src/agent_runner/contexts/store.py` `pull_of_branch` (688), `read_before` (725), `involvement_work` (670) | the role of each operation (`created`, `adopted`, `pushed`, `reviewed`, `read` once per session, ...), which pull request a push or rebase of a branch belongs to (the task's own, after 2 days the nearest in time of another task), and when to give up as `skipped`. | WP-28 |
| CT-26 | medium | moves | fallback, threshold, local-state | `src/agent_runner/sync/push.py` `Pusher._gap` (347), `_realign` (366), `_conflict` (391), `_conflict_reason` (421); `src/agent_runner/sync/outbox.py` `realign` (482), `adopt_after_loss` (525), `rewind` (472) | after `origin_seq_gap` or `origin_seq_conflict` whether the device renumbers its items and gives pruned ones up as lost, whether a conflict is a "lost tail" after a power cut (only before the first answered push of the process, at most 500 items ahead) or real. | WP-17 |
| CT-34 | medium | moves | measure-decide, threshold, local-state | `src/agent_runner/metrics/memory.py` `reserve_mib` (148), `judge` (159), `OomTracker.recent` (189), `Watch.judge` (215); `src/agent_runner/metrics/sampler.py` `Sampler._vm_entry` (147); `src/agent_runner/metrics/workvm.py` `entries` (187) | the reserve of a VM (10 % of its RAM), and from it whether the VM is `ok`, `tight` or `full` with the alarms `reserve`, `pressure`, `oom`; "recent" OOM is kept in memory for 15 minutes. | WP-16 |
| CT-35 | medium | moves | threshold, local-state, measure-decide | `src/agent_runner/metrics/vmdisk.py` `judge` (38), `Watch.judge` (52); `src/agent_runner/metrics/sampler.py` `Sampler._vm_entry` (150) | below which free disk a workgroup VM counts as "low" (alert `vm_disk_low`); the same setting makes the placement pass the VM over. | WP-16 |
| CT-40 | medium | moves | policy-check, threshold | `src/agent_runner/queries/tools/list_members.py` `list_members` (42-87), `within_budget` (28); `src/agent_runner/queries/tools/list_workgroups.py` `my_access` (22), `list_workgroups` (30) | who is listed as member (agents, decertified devices and inherited admin read left out), which workgroups are listed (archived left out) with which access, in which order, and where the list is cut without paging. | WP-18 |
| CT-41 | medium | moves | policy-check, threshold, fallback | `src/agent_runner/queries/analysis_api.py` `period` (174), `checked` (238), `audit_row` (299), `_page` (317), `_groups` (326), `_fetch` (333); `src/agent_runner/queries/device_api.py` `task_row` (98), `tasks` (140), `_session` (177), `_operation` (194) | the longest period (92 days), most points and groups, which audit rows and detail values reach the model ("no free text through the audit"), that unknown error codes and model IDs become null, and that a hub `403`/`404` is shown as an empty list. | WP-18 |
| CT-42 | medium | moves | local-state | `src/agent_runner/queries/tools/list_operations.py` `list_operations` (64-91); `src/agent_runner/queries/tools/get_operation.py` `get_operation` (33-36) | that `list_operations` and `get_operation` know only operations this device registered; one registered on another device is absent or `not_found`. | WP-18 |
| DV-05 | medium | moves | choose, fallback, local-state | `src/agent_runner/subagents/controller.py` `inherited` (236), `Subagents` start of a child (346-348) | that a child which names no model, in a task without a required model, is bound to its parent's family and model, read from the device's row of the parent and only otherwise from the hub's binding of the parent; a child of an unbound parent is left to bind itself at its first resolution (DV-01). | WP-07 |
| DW-01 | medium | moves | rank, schedule, policy-check | `src/agent_runner/ci/controller.py` `PRIORITY_RELEASE`, `PRIORITY_UNBLOCKS`, `PRIORITY_OTHER` (163), `UNBLOCKS_LABEL` (165), `UNBLOCKS_TITLE` (166), `priority_of` (170), `Head.order` (288), `Controller.advance` (830-856), `Controller._advance_runs` (858-874), `Controller._review` (877), `Controller._start` (909); `src/agent_runner/ci/github.py` `Pull.title`, `Pull.labels` (103-106), `_labels` (109) | the order in which reviewed heads take free CI room: a release-rule head first, then a head whose title starts with "Unblocks develop" or that carries the label `unblocks-develop`, then every other head; within a rank, the head whose Review 1 comment this controller found first; once a head finds no room, no later head starts in that tick. | WP-20 |
| DY-01 | medium | moves | policy-check, admit, choose | `src/agent_runner/github/merge.py` `migration_refusal` (592), `_assessed` (580), `_declares` (572), `merge_check` (621, 637), `merge` (666, 703), `MIGRATION_READS` (490, 614-616), `_own_permissions` (723, 740); `src/agent_runner/github/keeper_migrations.py` `merge_refusal` (772-797), `_renumbered` (330); `src/agent_runner/github/migration_numbers.py` `requirements_only` (787, called at 783), `REPAIR_TEXT` (117) | that `github.merge`, in the pre-check and again right before the merge call, refuses `merge_outdated` with the number to take when the pull request's new or changed migrations, read against the current tip of the base, take a number the base took meanwhile, take one twice, leave a gap or change a base migration; that a base without a declaration that fits checks nothing; that a rename which keeps the file's bytes and belongs to a repair the review decides (`REPAIR_TEXT`), or in an ID series changes only its `-- requires:` lines, does not block the merge, although the status `agent/migrations` stays red for it; that for a declaring base the merge's App token is widened to `pull_requests: read` (`MIGRATION_READS`) and the reading scope emptied around the merge call (`_own_permissions`); and what the refusal says. | WP-29 |
| DY-02 | medium | moves | schedule, threshold, local-state | `src/agent_runner/github/merge.py` `serialised` (529), `lock_key` (509), `LOCK_WAIT_S` (497), `LOCK_POLL_S` (499), `BUSY` (500), `RETARGETED` (85), `merge` (666-703) | that on a base that declares migration series this device merges one pull request at a time per repository and base, under an in-process lock and an advisory lock of its own store; that a merge waits at most 120 s for the one before it and then fails `timeout`, retryable; and that a base that changed while the merge waited is refused `merge_outdated`. | WP-29 |
| EA-01 | medium | moves | admit, measure-decide, choose | `src/agent_runner/handover/runs.py` `copy_for` (131), `_copy` (152-166); `src/agent_runner/operations/pipeline.py` `Pipeline._copy` (967), the registration (`workspace_copy`, 950-953) | that a `test.run` that passed its checks is offered for handover only while the hub sends `capacity_move` and the device's own admission (`WorkVms.can_start`, WV-10) would not start the VM now at the size the device chose (`TestRuns.choose`, WV-03); otherwise, or on any failure of export, pack, key or upload, the run stays here; the hub picks a target only for a run whose registration carries `workspace_copy`. | WP-08 |
| EA-03 | medium | moves | admit, measure-decide, threshold, local-state, choose | `src/agent_runner/ci/area.py` `DEFERRED` (161), `DEFER_S` (163), `Area._held` (487), `Area._check` (550), `Area._hand` (579-635), `Area._resume` (637), `Area.result` (644-663), `Area.cancel` (665); `src/agent_runner/ci/controller.py` (946-948) | that a check is handed only when `can_start` says no for its size and the hub sends `capacity_move`, never when its owner's session is not in this device's `runner.session`; that after the hub refuses, the size counts as not fitting for 300 s unless the hint `handover_room` comes on again; and that a check that is `gone` without `started_at` is taken back and starts here once `can_start` holds. | WP-20 |
| ED-01 | medium | moves | schedule, threshold, admit, local-state | `src/agent_runner/pings/wake.py` `FREE` (58), `WINDOW_S` (59), `_CANDIDATES` (84), `expect` (123), `_due` (136), `hand_over` (156), `run_once` (187); `src/agent_runner/prompts/wake.py` `instruction_waits` (23), `wake_vm` (36); `src/agent_runner/pings/note.py` `noted` (41) | that a stored `subagent.finished` or `operation.finished` ping wakes its session only while it is younger than 3600 s, only for an `idle` or `suspended` main session, never for an operation of the class `ask` or one a working mode's driver wakes for itself; that a waiting instruction of a person, a credit or model pause or a VM that cannot take it defers the wake; and that the answers of `get_operation` and `get_subagent_result` carry the wake note only where such a wake follows. | WP-12 |
| EA-05 | medium | moves | schedule, local-state, policy-check | `src/agent_runner/taskwipe/wipe.py` `SWEEP_S` (157), `SWEEP_BATCH` (159), `HELD` (161), `Wiper.note` (704), `Wiper.sweep` (747-781), `Wiper.naming` (791); `src/agent_runner/taskwipe/hubstate.py` `task_state` (21-32); `src/agent_runner/taskwipe/reconcile.py` `step` (70) | that every 600 s the device asks the hub about up to 20 tasks it holds rows or keys of that the desired state does not list, in turn by task ID; that `closed`, and also `gone` (a `404`), records the task for an irreversible wipe; and that a task learned closed and no longer named is asked about again before each audit. | WP-17 |
| EB-03 | medium | moves | schedule, threshold, local-state | `src/agent_runner/github/approval_gate.py` `SWEEP_S` (84), `REJUDGE_S` (86), `EVENT_MIN_S` (88), `QUIET_S` (90), `Gate` (572), `wake` (609), `targets_of` (830), `_swept` (857), `pause` (949), `run` (985-992) | that a round runs 10 s after the first event of a burst; that a `check_suite` event on a commit the gate published on less than 60 s ago waits until that window ends; that a sweep runs every 600 s only over repositories an event named since the daemon started and re-judges a head only after 3600 s; and that a withdrawal is possible only for heads the daemon itself remembers having published. | WP-29 |
| EC-03 | medium | moves | retry-policy, schedule, threshold, fallback, local-state | `src/agent_runner/telegram/inbound.py` `VOICE_HOLD_S` (206), `VOICE_HOLD_MAX_S` (212), `MAX_VOICE_HOLDS` (219), `MAX_UNAVAILABLE_HOLDS` (225), `_VoiceWait` (276), `voice_wait` (340), `_voice_audio` (737), `_audio` (756), `_voice_busy` (784), `_hold_voice` (824), `_unavailable` (893), `_count_pass` (929), `_voice_prompt` (1001); `src/agent_runner/telegram/bridge.py` `_settle_updates` (287, 326); `src/agent_runner/telegram/store.py` `count_pass` (331) | that a voice message is downloaded and handed over again at most every 30 s; that while the guest still transcribes it or another one it is kept for up to `VOICE_TIMEOUT_S` + 30 s, outside the 60 passes of TG-07; that five `transcriber_unavailable` answers in a row end it with "not delivered"; that 81 stored passes end it whatever the memory says, a pass being counted before the download; that a `400`, a `404` or a missing `file_path` is "could not be fetched" or "too large", an unreachable Telegram kept and spaced; and that a fixed text held back for the bot's pause is owed and sent alone at the next pass. | WP-34 |
| GA-02 | medium | moves | admit, policy-check, fallback, local-state | `src/agent_runner/github/actions.py` `rerun_check` (288), `_own_pull` (271), `rerun` (319) | that a run may be re-run only when it belongs to a pull request of the session's own task and has finished; it looks at this device's operation records first and asks the hub's registrations only when none matches. | WP-27 |
| GA-05 | medium | moves | choose, fallback, retry-policy, local-state, threshold | `src/agent_runner/github/app.py` `AppTokens.installation` (343), `AppTokens.first` (380), `AppTokens.every` (395), `AppTokens.grant` (407), `refusal` (461), constants (95-96) | the installation of a repository (record entry, else GitHub lookup; "first" installation for a use without repository), how long installations and granted permissions are trusted (1 h), when a token is renewed (5 min before expiry), and one retry of a refused mint with fresh data. | WP-26 |
| GA-06 | medium | moves | local-state, threshold, schedule | `src/agent_runner/github/archives.py` `plain` (130), `trim` (111), `name_of` (67), constants (40-43) | whether a commit's tarball is downloaded or taken from the device's kept copy, which kept files are evicted (LRU above 8 GiB), and the 512 MiB / 100 000 members refusal (`size_exceeded`). | WP-27 |
| GA-07 | medium | moves | policy-check | `src/agent_runner/github/artefacts.py` `artefact` (27), `untracked` (36), constants (19-24) | which new workspace paths are silently left out of every commit and of the dirty check. | WP-27 |
| GA-11 | medium | moves | local-state, fallback | `src/agent_runner/github/checkout.py` `modes_kept` (94), `base_sha` (110), `keeps_modes` (88), `checkout` (205-211), `import_tar` (158), `CHANGES_REFUSALS` (155) | the parent of a commit on a new branch (the session's latest checkout on this device), whether the workspace directory "holds git's modes", and the fallback from an import of changes to a whole-tree import when the guest refuses. | WP-27 |
| GA-13 | medium | moves | local-state, threshold | `src/agent_runner/github/client.py` `GitHubClient.request` (593-624), `_cache_key` (497), `GitHubSettings` (252) | when a kept answer is given again as fresh (`quota.fresh_for` windows), when it is revalidated with `If-None-Match`, and when concurrent reads are joined. | WP-30 |
| GA-14 | medium | moves | policy-check | `src/agent_runner/github/client.py` `GitHubClient.request` (578-583), `TextRefused` (173); `src/agent_runner/github/commit.py` `trailers` (663), `check` (687) | that a write request, commit message or co-author trailer is refused before it is sent (`vendor_names.outgoing`, ADR-657). | WP-30 |
| GA-15 | medium | moves | local-state | `src/agent_runner/github/client.py` `settings_for` (302), `GitHubSettings` (252) | which GitHub host a device talks to and which OAuth App / GitHub App it offers and links to. | WP-30 |
| GA-17 | medium | moves | choose, rank, fallback | `src/agent_runner/github/commit.py` `account_signer` (483), `_keyed` (467), `_next_step` (606), `signing_seed` (903) | picks another record of the same GitHub account whose key signs (primary first, then cached records of user, task organization, operator organization; the hub's lists only when the cache yields none), and which identity the refusal message recommends. | WP-27 |
| GA-19 | medium | moves | fallback, local-state | `src/agent_runner/github/commit.py` `_parent` (323), `_check` (703-713) | takes the branch head at GitHub now (in the fork when routed), else the commit of the session's latest checkout on this device. | WP-27 |
| GA-20 | medium | moves | admit, local-state, policy-check | `src/agent_runner/github/commit.py` `_prepared` (621), `_check` (711-712), `_marked` (636) | `merge_pending` for a normal commit while a merge preparation exists, `merge_outdated` when the preparation does not match the head, and the conflict-marker check of a merge commit. | WP-27 |
| GA-22 | medium | moves | measure-decide | `src/agent_runner/github/commit.py` `_attributed` (927); `src/agent_runner/github/keeper.py` `merge_commit` (619), `act` (757); `src/agent_runner/github/device_flow.py` `_signing` (397), `_body` (423); `src/agent_runner/github/app_form.py` `app_jwt` (40); `src/agent_runner/github/a38.py` `check` (146) | commit author and committer time, the key title's date, a record's `created_at`, the JWT validity window, the guard's `posted_at`, and the first migration ID of a restamp (GA-45): all from the device's wall clock. | WP-27 |
| GA-23 | medium | moves | choose, fallback, retry-policy | `src/agent_runner/github/connect_store.py` `store` (205), `_carry` (118), `put_identity` (138), `_again` (57) | update the named record, replace the primary record (same account, or it cannot be opened on this device, or operator copy), or create a new record; whether the old signing key is carried over; the retry counts for hub writes. | WP-26 |
| GA-24 | medium | moves | local-state, retry-policy | `src/agent_runner/github/connection.py` `execute` (27) | `github_not_connected` versus the login, and that an unreachable hub is a retryable `upstream_error`. | WP-26 |
| GA-25 | medium | moves | choose, fallback, local-state | `src/agent_runner/github/device_flow.py` `flow_app` (135), `_device_flow` (335), `OAUTH_SCOPES` (130) | prefers the OAuth App when this device has its client ID, else the GitHub App; `flow_unavailable` when the asked one is not set up here; the scopes requested. | WP-26 |
| GA-28 | medium | moves | policy-check, local-state | `src/agent_runner/github/device_flow.py` `_token` (362-377), `_signing` (393), `_store` (448-449), `REPO_SCOPES` (256) | a classic token without `repo` / `public_repo` is `scope_missing`; how a refused key registration is classified; that only the device which minted a token remembers it for revocation (`runner.github_minted`). | WP-26 |
| GA-29 | medium | moves | choose, fallback, retry-policy, threshold | `src/agent_runner/github/fork.py` `route` (230), `pull_route` (253), `find` (171), `ensure` (291), `_ready` (277), `sync` (310), `may_push` (107), `READY_DELAYS` (52) | whether a write goes to the repository or to a fork, which fork (by relation, whatever its name), whether a fork is created, how long its creation is waited for (1+2+4+8 s), that a diverged fork branch is left alone, and that `repo_read_only` is final. | WP-27 |
| GA-39 | medium | moves | admit, schedule, measure-decide, local-state | `src/agent_runner/github/keeper.py` `keep` (1128-1149), `_interrupted` (679), `_switch` (696), `_marker` (670), `_github_waiting` (1372), `_keep` (1399-1400), `_settled` (1341), `ACTIVE` (203) | act only for `idle` / `suspended` sessions, give way to any person's prompt, never while a credit or model pause holds the session, skip while the account's budget is low or pipeline operations wait for GitHub. | WP-28 |
| GA-44 | medium | moves | local-state, fallback | `src/agent_runner/github/keeper.py` `_open` (1014), `_moved` (859), `opened_merge` (1003), `settle` (988), `drop` (996) | after a crash, whether the branch holds the keeper's merge (then `stale`, the session must check out again) or nothing happened (row dropped). | WP-28 |
| GA-46 | medium | moves | local-state, policy-check | `src/agent_runner/github/listing.py` `execute` (111), `check` (56), `_entry` (65), `MAX_ENTRIES` (53) | the list is what this device knows (its cache, the choices and defaults, hub lists read now), filtered by GA-31; `signing` per entry; co-authors are the instructors stored on this device. | WP-26 |
| GA-50 | medium | moves | policy-check, threshold | `src/agent_runner/github/merge.py` `checks_state` (123), `checks_of` (136), constants (61-68) | which conclusions count as failure, pending or success, and that a commit with more than 1000 check runs is an invalid answer. | WP-29 |
| GA-51 | medium | moves | choose, policy-check, threshold | `src/agent_runner/github/merge3.py` `merge_entries` (129), `_both_changed` (92), `_types` (115), `merge_text` (239), `_sync_regions` (163), `has_markers` (267), `TEXT_LIMIT` (56) | which side wins without asking (modes, modify/delete, links, protected names, file against directory: the head), when a text merge is trusted (unique anchors, same result reversed), the 1 MiB text limit, what counts as a leftover marker. | WP-27 |
| GA-52 | medium | moves | admit, policy-check, local-state | `src/agent_runner/github/merge_base.py` `check` (346), `_protect` (314), `_pushed` (305), `_pull` (125) | `merge_unsupported` (closed, fork), `branch_protected`, `up_to_date`, and `workspace_dirty` unless the export equals the head or the state the runner remembered (and its commit is pushed); `discard` skips it. | WP-27 |
| GA-54 | medium | moves | fallback, local-state | `src/agent_runner/github/merge_base.py` `import_merged` (534), `write_changes` (503), `merge_base` (808-829) | tries an import of changes and falls back to replacing the whole directory when the guest refuses; stores the preparation and the clean digest on this device. | WP-27 |
| GB-01 | medium | moves | policy-check, threshold | `src/agent_runner/github/merge_commit.py` `plan`, `unresolved`, `_apply`, `marked` (100-215) | whether a `github.commit` with `merge: true` is accepted (tree matches the stored preparation and decisions, no conflict markers) and which paths count against the commit limits. | WP-27 |
| GB-02 | medium | moves | local-state, policy-check | `src/agent_runner/github/merge_prep.py` `save`, `latest`, `committed`, `pushed`, `end`, `remember`, `remembered`, `matches`, `digest` (64-191) | whether a normal commit is refused (`merge_pending`), whether a merge commit has a preparation to verify against, and whether a workspace counts as dirty for `github.merge_base`. | WP-27 |
| GB-05 | medium | moves | policy-check, measure-decide, fallback | `src/agent_runner/github/moved_target.py` `reason`, `_excuse`, `_held`, `legitimate`, `state_of`, `conflicted`, `_github`, `check`, `_new_case` (374-411, 512-725) | whether a session's turn end is a forbidden "waiting for the target branch" case that is counted, reported and answered. | WP-28 |
| GB-07 | medium | moves | admit, local-state | `src/agent_runner/github/moved_target.py` `CANDIDATES`, `run_once` (805-824) | that only main sessions of tasks whose pull request was opened on this device are checked (subagents and pull requests opened elsewhere never). | WP-28 |
| GB-08 | medium | moves | schedule, admit, retry-policy | `src/agent_runner/github/moved_target.py` `_free`, `_answer`, `_register`, `_accepted` (742-802) | when the platform answer is given to the session (not while a person's prompt waits or a credit/model pause holds it), that a suspended session is resumed for it (a VM start), and for which person the turn acts. | WP-28 |
| GB-14 | medium | moves | choose, fallback | `src/agent_runner/github/ops.py` `app_client`, `on_repo`, `widened_client`, `app_installation_lists`, `quota_owner` (72-198) | which repository and permissions an installation token is minted for, when it is widened, that a `401` drops the cached token, and which rate gate (account, installation, App) a client counts against. | WP-26 |
| GB-15 | medium | moves | retry-policy, fallback | `src/agent_runner/github/ops.py` `failure`, `_github_failure`, `executor`, `_refused`, `not_installed` (260-315) | which GitHub failure is retryable with which `retry_after`, which ends the operation, and which becomes `repo_not_accessible` with a next step. | WP-26 |
| GB-18 | medium | moves | policy-check, local-state, fallback | `src/agent_runner/github/people.py` `account`, `operator_account_id`, `login_of` (32-71) | that a person whose identity is the operator's account is not named as co-author; a failed lookup of the operator's account ID counts as unknown and is not remembered. | WP-26 |
| GB-19 | medium | moves | admit, choose, retry-policy | `src/agent_runner/github/precheck.py` `repo_access`, `connection`, `list_repositories` (45-109) | whether an operation is admitted, held (`repo_not_accessible`, `github_not_connected`) or rejected (`upstream_error`, "a pre-check is not retried"), and whether a write goes to the repository or the identity's fork. | WP-26 |
| GB-20 | medium | moves | admit, measure-decide | `src/agent_runner/github/precheck.py` `verified_connection` (56-76) | whether `github.request_connection` is held until the owner connects or ends at once with `identity_unavailable` (this device can never read the connection), and whether the record's account is the one GitHub names. | WP-26 |
| GB-21 | medium | moves | policy-check, local-state, threshold | `src/agent_runner/github/pull_status.py` `_writer`, `_known_task`, `_pull_state`, `parse_request` (147-197, 253-271) | whether the requester may read (device assigned to the workgroup, requester can read it), whether the task belongs to the workgroup, and that a repository outside the workgroup's list is not read. | WP-28 |
| GB-22 | medium | moves | choose, fallback | `src/agent_runner/github/pull_status.py` `_identity`, `Reader`, `Scope`, `_read` (101-129, 200-217, 306-331) | that a writer reads with the identity the task's resolution picks (the task's choice only when this device knows the task) and a reader only with the own primary record; no usable identity is `github_not_connected`. | WP-28 |
| GB-24 | medium | moves | measure-decide, threshold, local-state, fallback | `src/agent_runner/github/pulls.py` `_own`, `_earlier_span`, `_open_pull`, `create_pull_request` (244-328) | whether an open pull request for the same head and base is the session's own creation or `existing` (adopted), and that a `422` "already exists" is answered with the existing one. | WP-27 |
| GB-26 | medium | moves | choose, fallback, threshold | `src/agent_runner/github/push.py` `check`, `_workflows`, `workflows_between`, `app_widens`, `app_widens_new_ref`, `execute` (56-111, 256-262) | whether a ref move by a company App asks for `workflows: write`; no base, an unanswerable compare or 300 listed files count as "yes". | WP-27 |
| GB-27 | medium | moves | policy-check, fallback | `src/agent_runner/github/push.py` `push`, `_fast_forward`, `_settled`, `head`, `_commit`, `verification` (118-234) | that a branch moves only fast-forward (never forced), that a refused write counts as success when the branch is at the commit, and that an unreadable commit is reported `unknown` instead of failing; it also marks the local preparation `pushed` and records the push for checkpoints. | WP-27 |
| GB-29 | medium | moves | threshold, local-state, measure-decide | `src/agent_runner/github/quota.py` `fresh_for`, `keeps`, `ResponseCache.fresh`, `ResponseCache.written` (178-199, 404-417) | that the repository's answer is reused for 300 s and check runs for 60 s unless this daemon wrote to the repository; a merge's gates always ask. | WP-30 |
| GB-30 | medium | moves | retry-policy, threshold | `src/agent_runner/github/quota.py` `Note`, `noted`, `unavailable`, `wrote`, `DEFAULT_WAIT_S` (85-87, 279-317) | the seconds the pipeline holds an operation (60 s when GitHub names none), that a transient failure holds a pre-check instead of rejecting it, and that a step that began writing is never held. | WP-30 |
| GB-31 | medium | moves | choose, local-state, admit | `src/agent_runner/github/reach.py` `next_step`, `_missing`, `_token_step`, `_approval_url`, `check_write`, `_installed`, `fine_grained_url`, `classic_url` (104-216) | which step the person is told (connect, install the App, approve the OAuth App, authorise SSO, new token, check access), with which pre-filled permissions and lifetime, and whether a write is refused because no installation covers the repository. | WP-26 |
| GB-32 | medium | moves | admit, policy-check, fallback, measure-decide | `src/agent_runner/github/rebase.py` `check`, `_upstream_tip` (99-154) | that only a fork's branch whose head this task created is rebased, onto the fork's parent when it is on the workgroup's list, under the lease; fixes the upstream tip and the committer time (`github.wall()`, the device's clock) for every attempt; an App not installed on the upstream falls back to the operation's own client. | WP-27 |
| GB-37 | medium | moves | policy-check, threshold, retry-policy | `src/agent_runner/github/snapshot.py` `take`, `read_export`, `_manifest`, `_file`, `trim`, `guest_code` (180-330) | how large a commit's export may be (1 GiB stream, 512 MiB per file, 100 000 files), that it must match its manifest exactly, and which guest failure is retryable. | WP-27 |
| GB-40 | medium | moves | schedule | `src/agent_runner/github/tasks.py` `run_keeper`, `_watch` (20-43) | that every 120 s after the previous tick ended, each enrolled device runs the conflict watch, then the keeper's round, then the moved-target check, for its own sessions; a failing part is logged and the loop goes on. | WP-28 |
| GB-41 | medium | moves | policy-check, choose, fallback, admit | `src/agent_runner/github/text_gate.py` `checked`, `judge`, `binding_rule`, `base_ref`, `contributing` (85-173) | whether a comment or pull request text is refused (`params_invalid`), and which rule judges it: the repository's `Visible summary:` line at the base branch (three paths in order), else the team rule; an unreadable rule is `upstream_error`. | WP-29 |
| GB-42 | medium | moves | policy-check, threshold | `src/agent_runner/github/text_rules.py` `summary`, `sections`, `shape`, `pull_shape`, `repo_rule`, `kind`, `visible`, `sentences`, `reports_review` (229-722) | what counts as visible, as a sentence, as an allowed section, as a review comment or a local CI report, and the limits (one English sentence, six lines per section, label up to 60 characters). | WP-29 |
| GB-44 | medium | moves | choose, local-state, threshold, fallback | `src/agent_runner/github/watch.py` `local_links`, `LOCAL`, `extra`, `run_once` (232-243, 305-366, 1175-1208) | that besides the hub's assignment the device watches up to 200 pull requests its own journal shows a task merged its base into, never reported to the hub; that assigned links become keeper candidates (the keeper merges into them); that without an answer of the hub the keeper has no assigned candidates this tick. | WP-28 |
| GB-45 | medium | moves | measure-decide, local-state, fallback, admit | `src/agent_runner/github/watch.py` `_mergeable`, `_paths`, `_unconfirmed`, `_ended`, `_link_round` (465-531, 969-1027) | the state reported for a link (`conflict`, `clean`, `checking`, `merged`, `closed`); that a conflict GitHub reports but the keeper's merge does not find is believed only in the second round on the same tip and head; that a merge too large to compute is told without files; that a low quota skips the link. | WP-28 |
| GB-46 | medium | moves | policy-check, local-state, measure-decide | `src/agent_runner/github/watch.py` `_conflict_row`, `_row`, `_clean_since`, `_knows`, `_held` (540-619, 759-811, 957-966) | whether a conflict is told (again): same files on a new head is the same conflict, a conflict after a clean read is new, a keeper notice not handed yet goes first, a merge in progress is left alone. | WP-28 |
| GB-47 | medium | moves | schedule, admit, threshold, retry-policy, choose | `src/agent_runner/github/watch.py` `_watch_tells`, `_deliver`, `_hand`, `_ready`, `_waits`, `_lost`, `relayed` (398-459, 723-730, 814-930, 1080-1113) | whether the watch or the keeper hands the notice, that a suspended session is resumed for it (a VM start), that a person's prompt goes first, that a pause holds it, that a working session gets it held by the guest, that a notice untaken for 600 s is handed again, and that an ended session's notice goes sealed to the hub. | WP-28 |
| GU-02 | medium | moves | policy-check, choose | `src/agent_guest/policy.py` `WEB_SEARCH_ACCESS` (120); `src/agent_guest/driver.py` `ClaudeCodeDriver.argv` (101); `src/agent_guest/control_routes/hooks.py` `_web_search` (136) | whether a session gets the agent program's own web search (access `api_key` or `subscription` yes, `platform` no). | WP-10 |
| GU-06 | medium | moves | policy-check, admit, local-state | `src/agent_guest/mcp_tools/request_operation.py` `local_check` (65), `request_operation` (110-113); `src/agent_guest/mcp_tools/dfx_debug.py` `dfx_debug` (76); `src/agent_guest/control_routes/pending.py` `create` (55-68); `src/agent_guest/profiles.py` `refusal` (76) | that an operation is rejected (`unknown_type`, `params_invalid`, `rights_denied`) before the hub sees it as a request; the module text calls this "binding for the runner", which records it as rejected and never executes it. | WP-10 |
| GU-07 | medium | moves | admit, threshold | `src/agent_guest/mcp.py` `ReadLimiter.take` (151), `McpServer.call` (405) | how many platform reads a session may make (burst 120, then 2 per second) and when a read is refused `rate_limited`. | WP-10 |
| GU-11 | medium | moves | policy-check | `src/agent_guest/gateway.py` `refusal_of` (204), `UsageMeter.finish` (252) | that a provider error whose message contains one of five phrases means the subscription does not cover the model (not a used-up quota). | WP-21 |
| GU-12 | medium | moves | policy-check | `src/agent_guest/gateway.py` `Gateway._call` (438), `Gateway._send` (470); `src/agent_guest/gateway_credentials.py` `Credential.upstream_headers` (97), `parse_credential` (123); `src/agent_guest/api_routes/model.py` `count_tokens` (47) | which body fields and query parameters a session may not send (provider routing), which headers are removed, that a subscription gets an extra beta header, and that `count_tokens` writes no usage. | WP-21 |
| GU-15 | medium | moves | measure-decide, threshold | `src/agent_guest/sessions.py` `SessionManager._ended` (1004-1044), `LinuxSystem.oom_killed` (275), `LinuxSystem.vm_out_of_memory` (297) | the reason of a failed session: `sandbox_failed` (exit 126), `oom`, `agent_start_failed` (ended within 10 s), `agent_exited`; and that a kill for a memory shortage of the whole VM counts as `agent_exited`. | WP-10 |
| GU-16 | medium | moves | retry-policy, threshold, local-state | `src/agent_guest/delivery.py` `Delivery._watch` (716), `Delivery._tools_missing` (732); `src/agent_guest/config.py` `load_config` (137); `src/agent_guest/sessions.py` `SessionManager.restart` (837) | after 25 s without the agent's `tools/list` the agent is started again with a new token, at most twice; then the session ends `agent_start_failed`. | WP-10 |
| GU-20 | medium | moves | schedule, threshold, measure-decide, local-state | `src/agent_guest/sessions.py` `SessionManager.cleanup` (1278), `released_at` (1254), `short_of_disk` (1269), `saved` (1233), `cleanup_loop` (1354); `src/agent_guest/control_routes/context.py` `export_context` (65, 76) | when the directories, user and harness file of an ended session are removed: a subagent at once; a main session 1 h after an export that began after its end, 15 min under disk pressure (below 30 % free), 7 days in any case; every minute. | WP-10 |
| GU-22 | medium | moves | measure-decide, local-state | `src/agent_guest/draftpr.py` `observe` (154), `event` (178), `_first` (141), `checkout_repo` (87); `src/agent_guest/hook_addons/draft_pr.py` `written` (39); `src/agent_guest/mcp_tools/request_operation.py` `draft_kind` (127) | whether a write or commit is the first change of a repository without a known pull request of the task, and then tells the session and journals `session.pr_missing`. | WP-10 |
| GU-31 | medium | moves | policy-check, measure-decide | `src/agent_cli/a38_review.py` `check_comment` (2375), `select_review_comment` (1710), `second_run_status` (1624), `_covering_review_heads` (2073), `review_rules_bound` (1976), `parse_review_block` (177); `src/agent_cli/readme_only.py` `pull_is_markdown_only` (the markdown-only rule); reached from `src/agent_runner/github/a38.py`, `src/agent_runner/ci/github.py` `_block_ok`, `src/agent_runner/workvm/full_suite.py`, `src/agent_runner/github/text_rules.py` | whether a review comment would count for the A38 guard (author, posted after the head commit, lanes, prompt sentence, markdown-only rule, covered head) before `github.comment` posts it; and, through `parse_review_block`, which head a comment names for the holds in the runner. | WP-29 |
| GU-34 | medium | moves | threshold, retry-policy, admit | `src/agent_guest/delivery.py` `Delivery.deliver` (424), `Delivery._wait_ready` (526), `Delivery._refuse` (659) | how long a prompt waits for a starting session (120 s) and for the agent program to accept it, how often typing is retried (3), and that the prompt is refused `delivery_failed` after that. | WP-10 |
| GU-35 | medium | moves | policy-check, choose | `src/agent_guest/contexts.py` `_transcript` (423) | which files of the agent program's directory go into a checkpoint: the conversation, its companion directory and its todos, but not the agent program's file history (since develop d20d3fd, #797), and never settings, credentials or hooks. | WP-11 |
| MI-04 | medium | moves | threshold, admit | `src/agent_runner/config.py` `_INTEGERS` (156, 177); used in `workvm/service.py` (708), `mac/service.py` (136) | After how many seconds a `workvm.request` or `mac.request` that found no room fails instead of waiting. | WP-00 |
| MI-05 | medium | moves | choose, schedule, local-state | `src/agent_runner/config.py` `POOL_SIZE` (39), `Config.pool_size` (365), `_INTEGERS` `WORKVM_POOL_SIZE` (154), `TEST_POOL_EMPTY` (407-409); used in `vm/pool.py` (189-202, 635, 655), `vm/lifecycle.py` (1608), `workvm/service.py` (711), `workvm/manager.py` (333, 1873-1982), `lifecycle.py` (120) | How many ready session VMs (fixed 1) and ready work VMs (0-16, default 1) the device keeps prepared without an order. | WP-00 |
| MI-08 | medium | moves | threshold, choose, local-state | `src/agent_runner/config.py` `_INTEGERS` (160, 174), `_search_url` (680); used in `workvm/service.py` (112, 137, 145, 195), `mac/service.py` (83) | How many bytes of a test or job log are kept, the bandwidth cap of the live browser picture, and whether and with which search engine `browser_navigate {query}` works. | WP-00 |
| MI-14 | medium | moves | choose, local-state, fallback | `src/agent_runner/config.py` `load_config` (482-484), `_workvm` (545); used in `vm/cli.py` (144, 219), `workvm/service.py` (751, 772), `workvm/cli.py` (686, 710), `install/runnerctl.py` (36) | Which template file (and so which pinned versions) the golden image and the work image of this device are built from: the configured path, else the packaged one. | WP-00 |
| MI-17 | medium | moves | local-state, schedule | `src/agent_runner/pings/op_finished.py` `notify` (16); `src/agent_runner/pings/subagent_finished.py` `notify` (13); `src/agent_runner/pings/send.py` `Pinger.deliver` (123), `Pinger.flush` (147), `stable_ping_id` (49) | That a session is told "operation finished" or "subagent finished", with a ping that exists only in `runner.ping` of this device, and when an unsent ping is retried or dropped (an hour after the session ended). | WP-12 |
| MI-24 | medium | moves | local-state, schedule | `src/agent_runner/orchestrator/work.py` `sweep` (289), `revoked` (280); `src/agent_runner/orchestrator/store.py` `forget` (71), `session_ids` (79), `RELAYING` (15) | That a session with an orchestrator row of any state is never suspended when idle and never checkpointed (a due checkpoint is cleared), and when the row and the guest's orchestrator are ended (session ended, or the hub listed `revoked`). | WP-13 |
| MI-25 | medium | moves | schedule, choose, local-state, fallback, policy-check | `src/agent_runner/modes/drivers.py` `run_once` (328), `_one` (346), `_current` (163), `_main_session` (154), `request` (182), `_report` (306), `_stop_others` (321), `TestDriver.step` (117), `DRIVERS` (124); `src/agent_runner/modes/reconcile.py` `drivers_step` (21) | Which step a mode's driver takes next and when (`next_at`), which operations it requests in the name of the person who chose the mode, which session of the task is "the main session" (the last live one), that a mode is held while its chooser no longer writes in the workgroup, and that an unreachable hub counts as "mode still on". | WP-12 |
| MI-26 | medium | moves | threshold, local-state, schedule | `src/agent_runner/modes/drivers.py` `Budget.take` (134), `_one` (354-358) | That all drivers of this device together take at most 600 GitHub reads per identity and hour, and that a step without a unit waits for the next window. | WP-12 |
| MI-27 | medium | moves | schedule, local-state, policy-check | `src/agent_runner/modes/drivers.py` `wake` (205), `_instruction_waits` (245), `_instruction_first` (259), `_wake_vm` (271), `_wake_due` (286) | That a person's waiting instruction goes first and the wake waits, that a suspended session is resumed for the wake, that the wake is held (stored for nobody) while the chooser no longer writes in the workgroup, and the wake's text. | WP-12 |
| MI-28 | medium | moves | policy-check, admit | `src/agent_runner/modes/quote.py` `instructed` (31), `fold` (26); `src/agent_runner/modes/op_prechecks.py` `mode_check` (23) | Whether a session may switch a mode on: only when the quote (at least 3 characters, white space and case folded) is part of the newest accepted prompt of the acting person in this main session. | WP-12 |
| MI-35 | medium | moves | schedule, admit, threshold, retry-policy, local-state, measure-decide, fallback | `src/agent_runner/install/update.py` `check` (237), `_feed` (217), `due` (75), `resume` (185), `wait_healthy` (174), `healthy` (160), `rollback` (132); `src/agent_runner/install/runnerctl.py` `status` (103); `src/agent_runner/install/state.py` `Maintenance` (45) | Which runner version the device runs and from when: it reads the feed hourly, installs between 02:00 and 05:00 local time or after 7 days, only while no session is busy, rolls back when no new hub connection appears within 10 minutes, and never tries a version again that failed twice. | WP-02 |
| MI-36 | medium | moves | schedule, choose, measure-decide | `src/agent_runner/install/root.py` `maintain` (539), `ensure_golden` (445), `ensure_work_image` (462), `ensure_watcher` (498), `_started_status` (215), `postinstall` (230), `prune_versions` (129); `src/agent_runner/install/daemons.py` `maintenance_plist` (54) | Every 15 minutes: build a golden when no ready one has the installed pins (an own device only once a session needed one), build a work image when the newest is not from the installed sources, load the network-boundary watcher again when it does not run, and remove the whole installation when the runner's status says the hub removed the device. | WP-02 |
| MQ-01 | medium | moves | schedule, threshold, local-state | `src/agent_runner/ci/controller.py` `serve` (1069), `Controller.poll` (503), `Controller.advance` (755); `src/agent_runner/ci/repos.py` `parse` (245) | when the open pull requests are read (every `poll_seconds` of the device's file, at most 10 pages) and when queued checks are advanced (every 10 s). | WP-20 |
| MQ-06 | medium | moves | policy-check, fallback, threshold | `src/agent_runner/ci/definition.py` `parse` (103), `_check` (62); `src/agent_runner/ci/area.py` `spec_of` (203) | which definition is accepted, the default size (the repository's device setting) and timeout (3600 s), and the digest that stamps every status. | WP-20 |
| MQ-09 | medium | moves | local-state, retry-policy | `src/agent_runner/ci/area.py` `Area.check` (386-413), `Area._prune` (371); `src/agent_runner/ci/controller.py` `Controller._follow` (852) | a second request with the same key joins a check for 3600 s unless it was superseded; after a runner restart every check is gone and ends `error runner_restarted`, never repeated. | WP-20 |
| MQ-12 | medium | moves | schedule, retry-policy, threshold, fallback, local-state | `src/agent_runner/ci/controller.py` `Controller._pull` (636-644), `Controller._close_gone` (563), `Controller._end_head` (574), `Controller._flush` (928), `Controller._report` (978) | cancels checks when the head moved, the pull request closed or the base changed the definition; re-posts a superseded head's last status for at most 1 h / 200 entries; re-asks reports for 900 s; falls back to the task link when the runner knows no `report`. | WP-20 |
| MQ-16 | medium | moves | elect, local-state | `src/agent_runner/ci/tasks.py` `run_ci` (124), `AREA_FILE` (47); `src/agent_runner/ci/install.py` `plan_install` (1143-1155) | the CI area exists on a device exactly when the operator installed the file there. | WP-20 |
| MQ-32 | medium | moves | measure-decide, threshold, local-state | `src/agent_runner/model/revocation.py` `_model_refused` (135); `src/agent_runner/model/limits.py` `Limits.refuse_model` (127), `Limits.refuses` (132) | an access that answered "model not in plan" is left out for that model for 6 h, in memory only. | WP-21 |
| MQ-35 | medium | moves | policy-check, choose | `src/agent_runner/model/fallback.py` `sentence` (144), `prompt_id` (155), `_continue` (305-326), `_renewed` (463); `src/agent_runner/model/retry.py` `_continue` (139) | the text of a platform instruction, and for which person the continued turn acts (`acting.still_acting`, outside this group). | WP-22 |
| MQ-37 | medium | moves | retry-policy, schedule, local-state | `src/agent_runner/model/retry.py` `observe` (82), `run_once` (123), `_continue` (139) | an idle main session with `rate_limit`, `overloaded` or `server_error` is continued after 10 (60 until 2026-12-11), 180 and 600 s, never before the provider's `Retry-After` of the turn's last refusal (a later answered request of the session - status below 400, no `Retry-After` - forgets the noted wait, `retry.answered`; otherwise it is kept until the turn ends), at most three times; dropped when a person's prompt waits. Since 2026-12-11 the device reports the time it continues (`session_wait` cause `model_retry`): a report, no new decision. | WP-22 |
| MQ-43 | medium | moves | local-state | `src/agent_runner/model/access.py` `Provisions` (129), `_remember` (644), `stored_access` (654), `_audit` (687) | from memory and `runner.session.model_label`/`model_key`: whether a switch is reported and with which cause, and whether a running session changes its model at its next turn (unknown after a daemon restart, so it keeps its model until the next resume). | WP-SUB |
| MQ-46 | medium | moves | estimate, fallback | `src/agent_runner/model/served.py` `subscription` (88), `_own_access` (66); `src/agent_runner/model/usage.py` `handle` (155-170) | the `subscription_id` (and through `billing.origin`, outside this group, the `access_origin`) of a usage item, with fallbacks for sessions without binding or label. | WP-21 |
| MQ-47 | medium | moves | schedule, threshold, retry-policy, local-state | `src/agent_runner/quota/tasks.py` `run` (57), `tick` (36); `src/agent_runner/quota/subscription.py` `SubscriptionPoller.tick` (160), `SubscriptionPoller.eligible` (110); `src/agent_runner/quota/further.py` `FurtherPoller.due` (306), `FurtherPoller.again` (335); `src/agent_runner/quota/reader.py` `backoff` (57); `src/agent_runner/quota/openrouter.py` `SpendPoller.tick` (53) | every 900 s per owner, record or key; 24 h silence after `401`/`403`; at least 300 s after `429`; early retries of a new version; all schedules in memory. | WP-24 |
| MQ-49 | medium | moves | policy-check, estimate | `src/agent_runner/quota/need.py` `cause` (102), `judge` (117), `judge_primary` (126); `src/agent_runner/quota/further.py` `FurtherPoller.need_of` (264); `src/agent_runner/quota/subscription.py` `SubscriptionPoller.with_need` (284) | the cause and blocker shown to the person (expiring within 6 h, expired, refused, renewal failed; mailbox missing, human check, login failed, manual). | WP-24 |
| RV-01 | medium | moves | fallback | `src/agent_runner/sync/lease.py` `failover_seconds` (27), `DEFAULT_FAILOVER_SECONDS` (23) | that the lease lasts 300 s when the desired state names no `failover_seconds`, a malformed one, or before the first desired state. | WP-17 |
| RV-05 | medium | moves | threshold, measure-decide | `src/agent_runner/doctor/checks.py` `MAX_SKEW_S` (152), `check_hub` (616), `check_workvm_queue` (286), `check_guest_stand` (435) | that a clock skew of 5 s or more is `fail`, a work VM request waiting longer than `SLOW_QUEUE_SECONDS` is `stuck`, and VMs below the runner's minimum guest stand are `guest_unsupported`. | WP-16 |
| SE-02 | medium | moves | rank, schedule | `src/agent_runner/admission.py` `Admission.ahead_mib`, `Admission.reserving` (404-452) | which waiting request goes first when session, work and CI VMs compete (fewest active instances of its kind on this device, then the older ticket), and how much RAM a new request must leave for those ahead. | WP-LOAD |
| SE-11 | medium | moves | threshold, fallback, local-state | `src/agent_runner/sessions/start.py` `Starter._context` / `_request` (439-491); `src/agent_runner/sessions/harness.py` `MAIN_LIMITS` (62), `session_context` (135) | the limits of every session (4 GiB, 200 % CPU, 256 tasks, 8 h runtime), and what the agent is told about its context: names shown as `unknown` when the profile event has not arrived within 0.5 s, the owner's rights, the GitHub line from the locally cached credential. | WP-06 |
| SE-13 | medium | moves | fallback, threshold, policy-check | `src/agent_runner/sessions/start.py` `Starter._failed` (356), `_check_guest` (423), `_ensure_vm` (407-413); `src/agent_runner/sessions/journal.py` `session_state` (177-199); `src/agent_runner/prompts/session_state.py` `_failed`; `src/agent_runner/sessions/events.py` `fail` | which closed failure reason a failed step becomes (any unexpected error is `agent_start_failed`, an unreadable guest report is `guest_unreachable`, a refused first prompt in the start chain fails the whole session `delivery_failed`), and that a failed start marks its checkpoint as not to be restored again. | WP-06 |
| SE-15 | medium | moves | fallback, threshold, local-state | `src/agent_runner/sessions/service.py` `_interrupted` (236), `store_lost` (205); `src/agent_runner/subagents/controller.py` `Subagents.reconcile`, `_orphan`, `_interrupted` (846-918) | that a start interrupted by a daemon restart fails `device_shutdown` (it is never taken up again), that a session the hub lists but the store does not know is reported `failed` or `stopped`, that an unstarted child fails `agent_start_failed`, and that a child the hub does not list yet is not stopped for 60 s. | WP-07 |
| SE-17 | medium | moves | measure-decide, threshold, schedule | `src/agent_runner/startguard/liveness.py` `run_once`, `_end` | that a session ends `failed` / `agent_exited` when its agent unit is absent at 3 reads 10 s apart. | WP-06 |
| SE-20 | medium | moves | policy-check, local-state | `src/agent_runner/sessions/journal.py` `turn_reason`, `platform_prompt`, `_apply_state` (213-318) | the reason of each `working` transition (`platform_prompt`, `typed_prompt` or none), and that a session woken for a terminal becomes `idle` instead of entering the start chain. | WP-06 |
| SE-25 | medium | moves | schedule, rank, threshold, policy-check, local-state | `src/agent_runner/prompts/deliver.py` `Deliverer.advance`, `_head`, `_checked_prompt` (550-640); `src/agent_runner/prompts/queue.py` `route`, `adopt_delivered`, `handed_after`, `earlier_unrouted` | which routed prompt is handed over next (strict `scope_seq` order), that a prompt waits up to 60 s for an earlier one that is stored but not routed, that a prompt older than one already handed over is refused as stale, that a row stays with its old session until that session ended, and that the hub's "delivered" list does not override a local `pending`. | WP-07 |
| SE-27 | medium | moves | schedule, threshold, local-state | `src/agent_runner/prompts/deliver.py` `Deliverer.suspend_idle`, `_suspend_held` (895-970); `src/agent_runner/subagents/controller.py` `Subagents._full` (488); `src/agent_runner/subagents/turns.py` `Turns.due`, `_suspend`; `src/agent_runner/terminal/attached.py` | that a main session or subagent idle for `AGENT_RUNNER_SESSION_IDLE_SECONDS` (default 1800) is suspended, with exceptions (open prompt, the orchestrator's session, an attached terminal, an older guest). | WP-07 |
| SE-28 | medium | moves | choose, local-state, fallback | `src/agent_runner/prompts/deliver.py` `Deliverer._new_model`, `_switch_target`, `_send_ready` (642-710) | that an idle session is suspended and resumed on another model when the task's model changed or was cleared, and which model that is. | WP-07 |
| SE-31 | medium | moves | admit | `src/agent_runner/prompts/deliver.py` `_resume_then_send` (729), `_send` (747), `wake_session` (983); `src/agent_runner/subagents/turns.py` `wake_child` | that a prompt is not handed over and a session is not woken while `billing.pause.deferred` says the credit is used up (the rule itself is in the billing area, other group). | WP-07 |
| SE-32 | medium | moves | policy-check, local-state | `src/agent_runner/prompts/speaker.py` `for_prompt`, `person_line`, `previous_author`, `name_shared`, `imitates`, `for_child` | what the session is told about who speaks: the name, "another member uses the same name", "the person instructing you changed" and the imitation warning. | WP-07 |
| SE-34 | medium | moves | policy-check | `src/agent_runner/prompts/release.py` `READ_TYPES`, `START_TYPES` (112-135), `Releaser._effect_operations` (579); `src/agent_runner/sessions/moving.py` `NO_EFFECT_TOOLS`, `effect_of` | which operation types and work VM tools make a turn uncuttable because it may have changed something outside (every type not in the list counts as an effect). | WP-07 |
| SE-36 | medium | moves | retry-policy, threshold, local-state | `src/agent_runner/prompts/resume.py` `Resumer._resume_once` (258-277), `_store_busy` (209) | that a resume whose guest is unreachable is tried 10 times and then fails the session with that reason; any other failure fails it at once. | WP-07 |
| SE-37 | medium | moves | fallback, choose | `src/agent_runner/prompts/resume.py` `desired_of` (118-145), `child_model` (148, at fc9d22e; #778 replaced `Resumer._child_model`), called from `Resumer._resume_once` (243) and from `src/agent_runner/startguard/reconcile.py` `_start_again` (160) | which access preference and model a resumed session takes when the desired state has no entry for it: that of another entry of the same task and owner, else the recorded access, else `auto`; a child keeps the model its request named as a required model. | WP-SUB |
| SE-38 | medium | moves | fallback, policy-check, local-state | `src/agent_runner/prompts/resume.py` `Resumer._resume` (300-348), `restarted` (382-394) | that a session resumed on another VM is restored from a checkpoint by the amenders (or gets the emergency line "read the earlier messages"), that a child never moves (`vm_start_failed`), and whether a new session counts as "restarted" (from `resume_from`, or from the prompts stored on this device). | WP-07 |
| SE-41 | medium | moves | rank, fallback, threshold | `src/agent_runner/operations/settings.py` `keep`, `load`, `signed_in_time`, `DEFAULTS`, `UNREADABLE`; `src/agent_runner/operations/consumers.py` `keep_settings` | which `settings.workgroup` event is the current one (latest signed time, then event ID; an event signed more than 120 s after the hub received it is refused), and what holds without one (every repository, no protected branch, pull requests as drafts) or with an unreadable one (no repository). | WP-08 |
| SE-42 | medium | moves | admit, local-state | `src/agent_runner/operations/pipeline.py` `Pipeline.enabled` (419), `_check` (523, 537); `src/agent_runner/operations/extensions.py` `NEEDS_PRECHECK`; `src/agent_runner/requests/service.py` `RequestService.start` (587-591) | that an operation type without an executor (or required pre-check) on this device is rejected `unknown_type`, that a request kind without a handler is answered `upstream_error`, and that an error code unknown here becomes `upstream_error`. | WP-08 |
| SE-43 | medium | moves | schedule, threshold, admit, local-state | `src/agent_runner/operations/pipeline.py` `Pipeline._hold`, `_start_hold`, `_waiting`, `_hold_reason`, `_access_wait` (645-819) | that a `github.*` operation whose check fails for a missing connection or access is held unregistered for 15 minutes, at most 3 per session, announced at most once a minute, checked again every 30 s or when a credential arrives on this device. | WP-08 |
| SE-44 | medium | moves | retry-policy, schedule, threshold, local-state | `src/agent_runner/operations/pipeline.py` `Pipeline._noted_check` (597-627), `_quota_wait` (653), `_attempts` (1153-1166), `github_waiting` (823) | that an operation waits up to 2 hours for the quota's reset (not counted as an attempt), is checked again 30 s after GitHub failed, and that the branch keeper leaves GitHub alone meanwhile. | WP-08 |
| SE-45 | medium | moves | threshold | `src/agent_runner/operations/pipeline.py` `Pipeline._register` (942-959), `_expire` (1064), `_accepted_age` (631), `process` (487) | that an operation without a hub decision after 10 minutes ends `expired` / `hub_unreachable`, and that an accepted one older than 29 minutes is not executed any more. | WP-08 |
| SE-46 | medium | moves | retry-policy, threshold | `src/agent_runner/operations/pipeline.py` `Pipeline._attempts` (1119-1171) | that a retryable failure is tried 3 more times after 2 s, 8 s and 30 s, and not at all when the service asks for more than 60 s. | WP-08 |
| SE-47 | medium | moves | fallback, policy-check | `src/agent_runner/operations/pipeline.py` `_interrupted` (179), `process` (491) | that such an operation ends `failed` / `timeout` and is never run twice, retryable for most types and not retryable for the types of a fixed list (the Pages deploy and rollback types). | WP-08 |
| SE-50 | medium | moves | policy-check, local-state, threshold | `src/agent_runner/operations/register.py` `build` (230-239); `src/agent_runner/operations/records.py` `key_conflict` (219); `src/agent_runner/operations/dedupe.py` `WINDOWS` | that a request is rejected `params_invalid` when the task used the same key for another request of the type within the type's window, and which fields form the dedupe tag. | WP-08 |
| SE-51 | medium | moves | local-state, schedule, threshold | `src/agent_runner/operations/drain.py` `hold`, `holding`, `begin`, `end`; `src/agent_runner/operations/cli.py` `cmd_drain`, `cmd_resume`; `src/agent_runner/operations/pipeline.py` `Pipeline._execute` (1104-1114) | that no executor starts on this device while a marker in its store is younger than 20 minutes; an operator sets and removes it with `agent-runner operations drain\|resume` on the device. | WP-08 |
| SE-53 | medium | moves | choose, fallback | `src/agent_runner/subagents/controller.py` `child_desired` (200-230), `model_refusal` (233-242) | the child's access preference (the parent's entry in the desired state, else the parent's recorded access) and model (the requested one as required, else the task's, else the parent's), and refuses the request when no access on this device serves the model. | WP-SUB |
| SE-58 | medium | moves | policy-check, schedule | `src/agent_runner/subagents/turns.py` `Turns.parent_ended`, `rests`, `_rests`, `release`, `_release`, `kept_parents` (96-370); `src/agent_runner/subagents/vm_retire.py` | that a child is stopped once its parent ended, and that a suspended child of a resting parent is ended for good when its VM is switched to a new golden (it has no checkpoint and cannot move). | WP-07 |
| TG-03 | medium | moves | measure-decide, local-state, admit | `src/agent_runner/telegram/bridge.py` `_with_record` (211), `_checked_bot` (224), `_pass` (283), `_reportable` (652); `src/agent_runner/telegram/store.py` `set_record` (116) | that `getMe` is asked once per record version and daemon start, that another ID or a non-bot is `mismatch`, that `mismatch` and `token_revoked` end polling and sending until the record changes, that another bot resets offset, counters and update rows, and which states are withheld from the hub (`unchecked`, a state of another record, `ok` without a confirmed version). | WP-34 |
| TG-08 | medium | moves | choose, admit, local-state | `src/agent_runner/telegram/inbound.py` `_resume` (437) | that a paused session is resumed for a waiting text, not during the device's backoff, not while a credit or model pause holds it, and a `resuming` session only while the resumer's in-memory count names a failed attempt. | WP-34 |
| TG-12 | medium | moves | retry-policy, choose, fallback | `src/agent_runner/telegram/linking.py` `_send` (229), `_prepared` (244), `add_account` (277) | that the record's next version is sealed under the newest key epoch the device knows, that a `version_conflict` is read and written again a fixed number of times, that a write lost in transport is repeated on the delays of the request service, and that every failure is answered `upstream_error`. | WP-34 |
| TG-14 | medium | moves | retry-policy, threshold, fallback | `src/agent_runner/telegram/mirror.py` `_gaps` (200), `_retry_at` (238), `send` (249), `_deliver` (301); `src/agent_runner/telegram/receipts.py` `mark`, `answered`, `clear_owed`; `src/agent_runner/telegram/store.py` `open_out` (351), `OUT_RETAIN_S` (371), `prune_out` (377) | that a server error or timeout is retried with backoff until the draft is gone, that a wrong-form answer or a conflict fails the message at the eighth attempt, that a `400` fails it at once (except Telegram's "can't parse entities", after which the part goes again as written, the owner's order of 2026-12-10) and a `403` marks the chat blocked, that the receipt reaction of a prompt is set once and taken off after the next answer without a retry of its own (ADR-706 §12), that a message whose draft is gone becomes a gap with one gap text per chat, and that mirror rows and the read window end after seven days. | WP-34 |
| VM-02 | medium | moves | fallback, local-state, threshold | `src/agent_runner/vm/capacity.py` `measured_used_mib` (236), `plausible_used_mib` (252) | that a failed or implausible `vm_stat` reading is replaced by the last reading for 120 s and then by the promised memory. | WP-LOAD |
| VM-04 | medium | moves | admit, measure-decide | `src/agent_runner/vm/lifecycle.py` `VmManager.report` (397-399), `VmManager._golden_awaited` (425) | that a device without ready golden reports `vm_slots_free: 0` (so nothing is placed), except an own device without demand, which reports its room to attract the placement. | WP-LOAD |
| VM-11 | medium | moves | fallback | `src/agent_runner/vm/lifecycle.py` `VmManager._size_fallback` (696), `_closed_fallback` (708), `_stay` (733), `_choose_once` (796-809) | that after `capacity_exhausted` a VM of an older size, an older golden or a cordoned VM is taken after all. | WP-01 |
| VM-13 | medium | moves | local-state, estimate, threshold | `src/agent_runner/vm/room.py` `held` (324), `judge` (246-260); `src/agent_runner/vm/lifecycle.py` `VmManager._release` (542), `ensure_vm` (527) | how much room each placement in flight reserves (512 MiB, 0.5 load, 300 s) so that a burst does not land on one VM. | WP-01 |
| VM-15 | medium | moves | local-state, admit, schedule | `src/agent_runner/vm/cli_cordon.py` `cmd_cordon` (45), `cmd_uncordon` (55); `src/agent_runner/vm/cli_replace.py` `cmd_replace` (107), `operator_vm` (77); `src/agent_runner/vm/records.py` `cordoned` (545); `src/agent_runner/vm/lifecycle.py` `replace_pass` (1518) | that a VM takes no new session and when it is replaced, from rows only this device holds (`runner.vm_cordon`, `runner.vm_replace_request`). | WP-01 |
| VM-16 | medium | moves | local-state, fallback, admit | `src/agent_runner/vm/lifecycle.py` `VmManager._restart_failed` (1249), `_set_aside` (1265), `_unless_aside` (1015), `_replacement_of_lost` (1025); `src/agent_runner/vm/records.py` `mark_broken` (497) | that such a VM never gets a session again, keeps its disk, and that the request goes on with another or a new VM. | WP-01 |
| VM-21 | medium | moves | schedule, threshold, measure-decide | `src/agent_runner/vm/pool.py` `Pool.missing` (630), `Pool.refill` (666), `Pool.purge` (647); `src/agent_runner/vm/lifecycle.py` `VmManager.refill` (1604) | that every device keeps one warm VM (0 with `TEST_POOL_EMPTY`), fills at most two at once, only on idle CPU and into room nobody waits for, and deletes pool VMs of another golden or size. | WP-01 |
| VM-24 | medium | moves | schedule, threshold | `src/agent_runner/vm/lifecycle.py` `VmManager.idle_pass` (1642); `src/agent_runner/vm/tasks.py` `run_idle` (200) | that a VM without active session is stopped after `AGENT_RUNNER_VM_IDLE_SECONDS` (default 1800), checked every 60 s; a VM of an older size as soon as it is empty. | WP-01 |
| VM-25 | medium | moves | measure-decide, retry-policy, local-state | `src/agent_runner/vm/lifecycle.py` `VmManager.health_pass` (1675), `_unhealthy` (1707); `src/agent_runner/vm/tasks.py` (51) | after three failed probes (5 s apart) the VM's sessions are failed `guest_unreachable` and the VM restarted once; a second time it is stopped. | WP-01 |
| VM-27 | medium | moves | schedule, local-state | `src/agent_runner/vm/lifecycle.py` `VmManager._refused` (1383), `ensure_vm` (494, 533) | that a refused session keeps its place and its RAM in the device's start queue while the hub places its next attempt. | WP-LOAD |
| VM-34 | medium | moves | retry-policy, threshold, local-state | `src/agent_runner/vm/golden_switch.py` `retry_delay` (131), `_held` (438), `_refresh` (457), `_failed` (495), `_still_free` (406-411) | 5 min doubling to 1 h between attempts, at most three starts for fresh checkpoints, and that after three unreadable passes the VM is stopped on the store's judgement alone. | WP-02 |
| VM-38 | medium | moves | policy-check, admit | `src/agent_runner/vm/guest_stand.py` `Stand.unsupported` (69), `Stand.enforced` (65), `below` (48); `src/agent_runner/vm/lifecycle.py` `VmManager._supported` (1038) | that no session starts or resumes on a VM whose guest is below the runner's built-in minimum, but only while this device's newest golden reaches the minimum. | WP-02 |
| VM-39 | medium | moves | threshold, fallback, policy-check | `src/agent_runner/vm/extensions.py` `Retire.flush` (115), `Retire.checkpoints` (141), `Retire.pending` (132) | that the retire hooks get 120 s together and the VM is stopped or deleted in either case; that a session no hook vouches for is held; that a failing hook counts as "nothing pending". | WP-02 |
| VM-41 | medium | moves | choose | `src/agent_runner/mac/records.py` `allocate` (170) | the free box added first, whatever its model, chip or memory. | WP-05 |
| VM-42 | medium | moves | schedule, local-state, threshold | `src/agent_runner/mac/manager.py` `Macs._wait_for_box` (236), `_wait_reason` (266) | FIFO order of waiting requests in memory, a poll every 5 s and a time-out after `AGENT_RUNNER_MAC_QUEUE_SECONDS` (default 3600). | WP-05 |
| VM-43 | medium | moves | fallback, policy-check | `src/agent_runner/mac/manager.py` `Macs.request` (167-187), `Macs.release` (303) | 240 minutes when the operation names none; scope `task`, but always `session` for a subagent; a repeated request extends `until`. | WP-05 |
| VM-48 | medium | moves | fallback, choose | `src/agent_runner/mac/manager.py` `Macs._start_erase` (344), `_fall_back` (378), `_prepare` (274), `erase_pass` (397); `src/agent_runner/mac/service.py` `build_erasers` (51) | the box's own method first; a failed MDM erase of a cabled box becomes a DFU restore; a box that cannot be prepared is erased at once. | WP-05 |
| VM-55 | medium | moves | local-state | `src/agent_runner/mac/cli.py` `cmd_add` (118), `cmd_erase` (156), `cmd_retire` (161), `cmd_restore` (166), `cmd_ready` (150); `src/agent_runner/mac/manager.py` `Macs.retire` (570), `Macs.erase` (558) | which boxes exist, with which model, chip, CPUs, memory and erase method (typed by the operator), and when one is erased or retired. | WP-05 |
| WV-01 | medium | moves | choose, fallback, threshold | `src/agent_runner/workvm/manager.py` module constants (144-152), `WorkVms.request` (1075), `WorkVms._row` (1786), `WorkVms._sets` (1818); `testrun.py` `TestRuns.execute` (268); `browser.py` `Browsers._create` (580) | what `standard`, `large` and `xlarge` mean in CPU, RAM and disk, and that a request without `size`, every browser VM, every login VM and every implicit VM is `standard`. | WP-03 |
| WV-03 | medium | moves | choose, policy-check | `src/agent_runner/workvm/resources.py` `declared` (916), `_Resolver` (616), `choose` (934), `smallest` (925); `manager.py` `WorkVms._declared` (1167), `WorkVms._call` (3385); `testrun.py` `TestRuns._choice` (320) | which script a command runs, what it declares and the smallest size that gives it; an invalid declaration refuses the call. | WP-19 |
| WV-04 | medium | moves | choose, local-state | `src/agent_runner/workvm/manager.py` `WorkVms.request` (1093-1100), `WorkVms._replace` (1138), `WorkVms._call` (3394-3410), `WorkVms._implicit` (3615-3622), `WorkVms._exec` (3806-3814) | deletes the existing VM of the scope and starts a larger one, never shrinks, backs off while a job runs, cancels a smaller start in flight, and forces a workspace mirror for the first job. | WP-03 |
| WV-05 | medium | moves | choose, policy-check | `src/agent_runner/workvm/manager.py` `WorkVms.request` (1085-1091), `WorkVms.release` (2083), `WorkVms._vm_of` (3560), `WorkVms._own_scope` (3567), `WorkVms._scoped_vm` (3580), `_start_key` (4198), `_place_key` (4192); `records.py` `for_session` (93) | that a subagent always gets and releases only its own session VM whatever `scope` it names, that a main session uses its own VM before the task VM, and that a tool call never names its VM. | WP-03 |
| WV-09 | medium | moves | threshold, retry-policy, estimate | `src/agent_runner/workvm/manager.py` `WorkVms._queued` (1428, 1460-1474), `WorkVms._wait_text` (1608), `WorkVms._starting_answer` (3717), `ASK_AGAIN_S` (157) | after how long a waiting request fails `timeout`, when the session should ask again, and the turn estimate told to the session (from the device's own start rate, `Admission.estimate_s`). | WP-03 |
| WV-14 | medium | moves | estimate, measure-decide | `src/agent_runner/workvm/capacity.py` `usage` (21); `manager.py` `WorkVms.idle` (2485) | which VMs count as giving their room back at once (pool entries; VMs idle for `WORKVM_IDLE_SECONDS` or without a working session, jobs not asked). | WP-LOAD |
| WV-23 | medium | moves | policy-check, choose | `src/agent_runner/workvm/manager.py` `WorkVms.reconcile` (3124), `WorkVms._take_up` (3189), `WorkVms._adoptable` (3225), `WorkVms._adopt` (3229); `testrun.py` `TestRuns.reconcile` (579), `TestRuns._salvage` (645) | after a restart, task and session VMs are taken up again; run, browser, login and CI VMs are deleted; every running test run ends `error` (`restart`) and is never run again; waiting requests are dropped. | WP-03 |
| WV-24 | medium | moves | policy-check, choose | `src/agent_runner/workvm/manager.py` `WorkVms.session_ended` (2967), `WorkVms.pause` (2429), `WorkVms._release_unneeded` (2843), `WorkVms._needed` (2887), `WorkVms.slot_pass` (2780); `session_state.py` `observe` (34) | on a final or suspended state the guest journals, deletes the session VM, deletes the task VM "when no other session of the task is active on this device", stops VMs of a paused session unless a job runs, cancels its test runs and closes its browser; the slot pass deletes VMs whose local sessions all ended. | WP-03 |
| WV-26 | medium | moves | fallback, retry-policy, threshold, local-state | `src/agent_runner/workvm/manager.py` `WorkVms._boot` (1838), `WorkVms._start_stopped` (2615), `WorkVms._keep_stopped` (2653), `WorkVms._wait_ready` (2022), `WorkVms.stop` (2531-2535), `WorkVms._settle_slot` (2850) | a stopped VM that fails to start is kept three times for a transient reason and then deleted with its disk; any other failure deletes it at once and the caller silently gets a new empty VM; a failed `limactl stop` deletes the VM; ready within 60 s or failed. | WP-03 |
| WV-27 | medium | moves | threshold, fallback, local-state | `src/agent_runner/workvm/testrun.py` `DEFAULT_TIMEOUT` (87), `LOST_SECONDS` (91), `TestRuns._follow` (391), `TestRuns._unanswered` (440), `TestRuns._keep` (487); `service.py` `runs_of` (112), `Capturer.__call__` (195) | a run without `timeout_seconds` gets 3600 s; a silent VM ends the run `vm_lost` after 900 s; at most `LOG_MAX_MIB` (256) of a log is kept. | WP-03 |
| WV-28 | medium | moves | choose, local-state, fallback | `src/agent_runner/workvm/records.py` `ready_image` (323); `manager.py` `WorkVms.image_check` (2033); `image.py` `freshness` (147), `own_tag` (154), `retire_superseded` (360), `Builder.build` (236); `service.py` `Bases` (440), `default_template` (538) | clones from the newest `ready` image of the device's own registry, uses an outdated image "all the same" with only an alarm, takes the content from the device's own `images/` tree or `WORKVM_TEMPLATE`, and keeps the two newest. | WP-03 |
| WV-30 | medium | moves | admit, fallback, threshold, schedule | `src/agent_runner/workvm/browser.py` `Browsers.call` (327-333), `Browsers._open` (256), `Browsers.idle_pass` (733) | a browser tool without an open browser opens one (a new VM) with no operation at the hub; a browser without its own `idle_seconds` gets the device's default (600) and is closed by the device's clock. | WP-04 |
| WV-32 | medium | moves | fallback, retry-policy, threshold | `src/agent_runner/workvm/browser.py` `Browsers._run` (470), `Browsers._ensure` (653), `Browsers._start_vm` (617), `Browsers._lose` (674), `Browsers.sweep` (769); `browser_live.py` `LiveStreams._stream` (171) | a helper that fails its probe (10 s) or answers outside the schema loses its VM with all cookies and sign-ins; the next call starts a fresh VM by itself; a start is probed twice at 45 s. | WP-04 |
| WV-33 | medium | moves | policy-check, threshold | `src/agent_runner/workvm/browser.py` `redact_url` (109), `picture` (202), `Browsers._action_event` (538) | which URL parameters are redacted (`code`, `state`), that typed text of a password field is masked, and when the picture is left out. | WP-04 |
| WV-42 | medium | moves | policy-check, local-state, threshold | `src/agent_runner/workvm/sync.py` `plan_push` (402), `merge_from_vm` (663), `_scan_pack` (578); `manager.py` `WorkVms._exec` (3806), `WorkVms._push_within` (3841), `WorkVms._sync` (4119), `UNCLAIMED_SECONDS` (213) | which files are deleted in the VM, which workspace files are dropped or kept when files come back, that the VM wins a collision, that protected names and `.git` never come back, and that a repeated command within 120 s runs on the earlier mirror. | WP-19 |
| AM-01 | medium | removed | local-state, choose | `src/agent_runner/config.py` `load` (settings `OPENROUTER_KEY_FILE`, `MODEL_UPSTREAM_ANTHROPIC`, `MODEL_UPSTREAM_OPENROUTER`, `ANTHROPIC_USAGE_URL`, `LOGIN_ARGV`, `SUBSCRIPTION_LOGIN_ARGV`, `CLAUDE_TOKEN_URL`, `CLAUDE_OAUTH_CLIENT_ID`) | which provider endpoints the device calls, which login programs it runs and which key file of the platform's model access it reads, each from a setting of its own with a default in the code. | WP-32 |
| CR-07 | medium | removed | local-state, fallback | `src/agent_runner/credentials/cache.py` `fetch` (257), `purge` (190), `_before_purge` (170), `opened` (312), `_store` (161) | that a 404 deletes the cached record and triggers the before-purge listeners (revoking a minted token at GitHub), that an older version is refused, and that a missing record is fetched on demand. | WP-24 |
| CR-50 | medium | removed | choose, local-state | `src/agent_runner/orgs/keys.py` `store_scope_key` (38), `drop_former_above` (86), `within_bound` (113), `newest_held` (127), `drop_platform_creds` (75) | a former agent's key is kept only up to the newest epoch from another source and never used for sealing; another source's key replaces it; keys of a decertified wrapper are dropped. | WP-32 |
| CR-52 | medium | removed | choose, elect, retry-policy, local-state, threshold | `src/agent_runner/platformkey/sync.py` `plan` (283), `usable` (122), `upload` (328), `memory_for` (96), `step` (351) | the newest usable epoch; for which missing devices it wraps the platform key; which users' `CK` it seals for that epoch; 200 wraps per run; refused requests are halved until isolated; a failing step is skipped. | WP-32 |
| CT-09 | medium | removed | fallback, local-state, threshold | `src/agent_runner/contexts/gitpart.py` `Blobs.evict` (209), `expand` (579), `_expand` (601), `_moved` (640); `src/agent_runner/contexts/env.py` `ContextEnv.blobs` (66) | that committed files left out of a checkpoint are restored only from this device's own encrypted copies, and that a repository with a missing copy is restored as "pending" (changes under `restore-pending/`, the agent must check out itself). | WP-11 |
| CT-11 | medium | removed | fallback | `src/agent_runner/contexts/logs.py` `store_log` (41, 47-49) | that the kept output of a test run or work VM job is not stored at all when the workgroup key is missing at that moment. | WP-11 |
| CT-16 | medium | removed | local-state, admit, threshold | `src/agent_runner/contexts/store.py` `restore_failures` (393), `restore_refused` (403), `mark_restore_failed` (377); `src/agent_runner/contexts/restore.py` `Restorer.restore` (558), `observe` (767) | that a checkpoint is skipped at the next start after a failed start from it and never used again after 2 such failures on this device. | WP-11 |
| CT-30 | medium | removed | policy-check, admit | `src/agent_runner/sync/reconcile.py` `discardable` (42), `discard` (58), `step` (77) | from its own copy of the membership log that unsent events of a scope are deleted for good. | WP-17 |
| CT-32 | medium | removed | local-state | `src/agent_runner/sync/ws.py` `features` (112), `FEATURES` (61) | which GitHub connect ways the web offers for this device, from whether `github_oauth_client_id`, `github_client_id` and `operator_github_token_file` are set locally. | WP-17 |
| DW-02 | medium | removed | schedule, retry-policy, threshold, local-state, policy-check | `src/agent_runner/github/events.py` `PULL_S` (74), `LIVE_S` (75), `REFUSED_S` (76), `KEEPER_MIN_S` (77), `apply` (150), `opens` (209), `route` (217), `pull` (248), `run` (306), `keeper_pause` (318); `src/agent_runner/github/quota.py` `ResponseCache.set_live` (479), `ResponseCache.is_live` (484), `ResponseCache.touch` (466); `src/agent_runner/github/client.py` `GitHubClient._fresh` (577) | that the feed is read on every hint and at least every 60 s, from the feed's current end at a daemon's first read, and not for 3600 s after a `403`; that an owner's hooks count as live for 180 s after an answer, only while this device holds the key of the epoch the hub names and every event of that answer opened (then the fresh windows of GB-29 grow to 600 s); which kept answers an event ends (a `push` all of the repository, a failed or new check event the commit's checks, a successful or running one nothing); and that a `push` or `pull_request` starts the keeper round early, at least 15 s after the event (GB-40). | WP-30 |
| GA-43 | medium | removed | measure-decide, schedule | `src/agent_runner/github/keeper.py` `watch` (1168), `_tell_conflict` (1189) | reads GitHub's `mergeable` each round and tells the conflict once per base tip; never merges into a fork. | WP-28 |
| MI-21 | medium | removed | policy-check, admit | `src/agent_runner/orchestrator/scope.py` `relay_allowed` (31), `ORCHESTRATION_WRITES` (19), `AGENT_ROUTES` (28); called in `src/agent_runner/orchestrator/journal.py` `hub_relay` (270-284) | Which HTTP requests of a session with the profile `orchestrator` are forwarded to the hub at all (every GET, the agent routes, seven named writes); anything else is answered `refused` on the device. | WP-13 |
| MI-39 | medium | removed | choose, schedule | `src/agent_runner/install/hosttools.py` `ensure` (45); called from `install/root.py` `postinstall` (249), `maintain` (561) | That the host gets the login program binary pinned in the signed manifest, fetched at installation and checked every maintenance run. | WP-32 |
| MQ-20 | medium | removed | local-state, choose | `src/agent_runner/ci/install.py` `_source` (933), `_program_steps` (990-1028) | the commit or checkout the controller is built from, per device, by the operator's `--source`. | WP-20 |
| MQ-36 | medium | removed | retry-policy, threshold, local-state | `src/agent_runner/model/fallback.py` `renew` (378), `_model_refused` (400), `_give_up` (428); `src/agent_runner/model/revocation.py` `observe` (106), `renewed` (163), `settle` (171) | after a `401` the session's prompts are held, it is continued up to 3 times once a new credential is there, and given up after 300 s; all marks are memory only. | WP-22 |
| MQ-44 | medium | removed | fallback | `src/agent_runner/model/access.py` `_steps` (553-559); `src/agent_runner/model/policy.py` `kin` (72) | a subagent started before the next desired state takes preference, settings and required model from its parent's or another session's entry of the same task and owner. | WP-SUB |
| SE-03 | medium | removed | local-state, threshold | `src/agent_runner/admission.py` `Admission.refused`, `Admission.hold`, `Admission.placed` (301-342) | that the RAM of a refused session start stays reserved for that task for `REFUSAL_HOLD_S`, in case the hub's next attempt comes back to this device. | WP-LOAD |
| SE-18 | medium | removed | policy-check | `src/agent_runner/sessions/records.py` `allowed` (126), `check_reason` (218), `FAILURE_REASONS` (49) | which state changes are transitions at all and which failure reasons exist; anything else is dropped locally and never reaches the hub. | WP-06 |
| SE-54 | medium | removed | admit, policy-check, local-state | `src/agent_runner/subagents/op_prechecks.py` `limits`; `src/agent_runner/subagents/limits.py` `depth_refusal`, `total_refusal`; `src/agent_runner/subagents/store.py` `counts`; `src/agent_runner/subagents/controller.py` `start_child` (320) | that a `subagent.request` is rejected locally (`limit_exceeded`) for depth or for the number of children of the task known on this device, and (`budget_exceeded`) when the device thinks the daily platform budget is spent. | WP-07 |
| TG-05 | medium | removed | fallback, retry-policy, local-state | `src/agent_runner/telegram/bridge.py` `_behind_link` (392), `_fetch_newer` (579), `_replaced` (611) | when a refused status makes it fetch the record again, that a record of another ID at a lower version replaces the cached one although the cache's rollback guard refused it, which refusals are tried again and which are remembered, and that polling waits while its own link write is not cached. | WP-34 |
| VM-07 | medium | removed | retry-policy, threshold | `src/agent_runner/vm/lifecycle.py` `VmManager.ensure_vm` (512-540) | that a refusal for `cpu`, `disk` or `turn` is retried every 2 s for 60 s before the session is refused. | WP-LOAD |
| WV-08 | medium | removed | local-state, schedule, threshold | `src/agent_runner/workvm/manager.py` `Place` (397), `WorkVms._place` (1538), `WorkVms._keep_place` (1556), `WorkVms._kept_seconds` (1565), `WorkVms._renew_place` (1573), `WorkVms.forget_places` (1603) | that a timed-out request keeps its age for `2 x WORKVM_QUEUE_SECONDS + 61 s` and that a parallel request of the same key gets a place of its own. | WP-03 |
| CR-05 | medium | stays | policy-check | `src/agent_runner/credentials/cache.py` `author_key` (216), `eligible` (208), `verify_record` (241) | that a record counts only when authored by the owner, the owner's active agent, an eligible device or a certified platform device. | - |
| CR-47 | medium | stays | admit, local-state | `src/agent_runner/orgs/book.py` `OrgBook.certified` (157), `OrgBook.member` (192), `OrgBook.acting` (208), `OrgBook.stop` (394), `OrgBook.ensure_loaded` (121) | the device acts for an org only while the verified logs certify its own keys and make it a member; a rollback or fork stops the org, persisted until an operator clears it. | - |
| CR-48 | medium | stays | admit, policy-check | `src/agent_runner/orgs/book.py` `OrgBook.extend_org` (351), `OrgBook._relevant` (308), `OrgBook._clashes` (322), `_founder` (77) | a new copy is stored (founder key pinned on first use) only when it assigns this device under its own certification and the org has platform access; a copy that claims IDs or keys of another copy is refused. | - |
| CR-53 | medium | stays | policy-check | `src/agent_runner/platformkey/sync.py` `open_key_wrap` (142), `open_cred_wrap` (158), `drop` (196), `_take_cred_wraps` (227), `device_key` (134) | a wrap counts only from the root or a currently certified platform device with key confirmation; a `CK` whose wrapper was decertified is dropped; a former agent's key is replaced. | - |
| CT-31 | medium | stays | admit, measure-decide | `src/agent_runner/sync/lease.py` `failover_seconds` (27), `held` (35) | that `workvm_exec` and `workvm_browse` are refused when the last verified hub answer is older than the failover time the hub sent. | - |
| MI-16 | medium | stays | policy-check, admit, local-state | `src/agent_runner/inbox/pull.py` `Inbox._check` (266), `Inbox._refresh_log` (236), `Inbox._verify` (318), `Inbox.remember` (230), `Inbox._page` (175) | Whether an event of the hub is accepted, rejected (audited, cursor advances), held (key not here yet), skipped (`key_missing`: an epoch before the device's assignment) or whether the whole organization is stopped on this device (`log_fork`). | - |
| MI-20 | medium | stays | admit, policy-check | `src/agent_runner/orchestrator/work.py` `fit` (111), `_shape` (92), `_org` (100), `org_reason` (106), `keys` (147), `handover` (207), `_verified` (230) | Whether the device draws and signs orchestrator keys and passes the handover: only for a running main session on a platform device, in a private organization whose owner is its only active user, with a handover signed by the task owner's key from the verified log. | - |
| MI-40 | medium | stays | measure-decide, threshold | `src/agent_runner/doctor/checks.py` all `check_*` functions (286-761); `src/agent_runner/doctor/cli.py` `cmd_doctor` (379), `cmd_status` (174), `workvm_slots` (345) | nothing the daemon acts on: it measures the host, store, images, open files and what of a credential function is left (`hardware_only`), and prints the result to the person at the terminal. | - |
| MI-41 | medium | stays | local-state | `src/agent_runner/doctor/cli.py` `_clear` (322); `src/agent_runner/doctor/checks.py` `clearable` (764), `clear_marker` (769), `check_sync` (749) | That the device stays stopped for an organization, for the platform log or for sync (`org_stopped_<id>`, `platform_stopped`, `sync_fatal` in `runner.sync_state`) until someone runs `agent-runner doctor --clear` on it and restarts the daemon. | - |
| SE-33 | medium | stays | admit, policy-check, local-state, threshold | `src/agent_runner/prompts/release.py` `Releaser._release`, `_between_turns`, `_cut`, `_cuttable`, `_take`, `_leave` (334-650); `src/agent_runner/sessions/moving.py` `Moves` | whether a main session can leave this device now without losing work, and from then on refuses new calls and operations of the leaving sessions. | - |
| WV-13 | medium | stays | measure-decide | `src/agent_runner/workvm/manager.py` `WorkVms.pressure_pass` (1692) | that idle work VMs are stopped when the host's really free memory falls below the reserve. | - |
| WV-19 | medium | stays | admit, measure-decide, threshold | `src/agent_runner/workvm/manager.py` `WorkVms._availability` (850), `WorkVms._ready_image` (864), `WorkVms._volume_back` (881) | refuses every start (`workvm_unavailable`) without slots, a ready image, the volume or the boundary, and waits up to 90 s for the volume. | - |
| WV-21 | medium | stays | policy-check, threshold | `src/agent_runner/workvm/firewall.py` `BLOCKED_V4` (157), `BLOCKED_V6` (181), `resolvers` (197), `_render` (276), `watch_script` (343); `service.py` `BANDWIDTH_MBIT` (81) | what a work VM may reach: only the tunnel interface, never private or special ranges, never port 25, fixed public resolvers, fixed state limits; the watcher kills the slot accounts' processes without the hook. | - |
| AD-04 | low | moves | policy-check | `src/agent_guest/skills.py` `check` (106), `imitates` (89) | that the guest refuses a set with duplicate names or paths, a protected path segment, content that is not canonical, files or a set over the size bounds, or a `SKILL.md` that imitates a line only the platform writes. | WP-33 |
| AG-01 | low | moves | threshold, fallback | `src/agent_guest/mcp.py` `forward_query` (200); `src/agent_guest/mcp_tools/_forward/__init__.py` `read` (71), `waiting_read` (129), `workvm` (162); `src/agent_guest/mcp_tools/request_operation.py` `wait_for` (80), `ask` (87); `src/agent_guest/control_routes/pending.py` `wait` (72) | after how many seconds without the runner's answer a read tool ends with the tool error `timeout` (10 s, 20 s without a named wait, at most 33 s), a work VM or browser tool ends with `timeout` (the call's `wait_seconds`, 30 s when it names none, at most 33 s), and `request_operation` answers `pending` instead of the result (20 s, for `mail.find` up to 320 s). | WP-10 |
| AG-02 | low | moves | retry-policy | `src/agent_guest/mcp.py` `McpServer.tools_listed` (339), `McpServer._report_again` (354) | that a report the control process could not take (`unavailable`) is repeated every second, at most 30 times, and then dropped; without the report the watcher of GU-16 counts the tools as missing and starts the agent again. | WP-10 |
| AR-02 | low | moves | schedule | `src/agent_runner/sync/ws.py` `WsClient._next_beat` (286), `HEARTBEAT_S` (136) | that the heartbeat frame with the capacity, the sessions and the VMs is sent every 15 s, and earlier only when a VM changed its state. | WP-17 |
| AR-03 | low | moves | schedule | `src/agent_runner/metrics/tasks.py` `run` (51), `INTERVAL_S` (30) | that one round of measurements is taken every 15 s, whatever the hub connection does, and with it how many samples reach the outbox and the hub. | WP-16 |
| AR-04 | low | moves | threshold, local-state | `src/agent_runner/subagents/store.py` `children` (24), `RECENT_S` (20); `src/agent_runner/subagents/turns.py` `Turns.ping_earlier` (462); `src/agent_runner/subagents/controller.py` `Subagents._prune` (506) | that a subagent is watched for 3600 s after it ended (the finished ping, the settling of its final text, the pings of earlier turns) and that after this time the device forgets it and tells the parent nothing more about it. | WP-07 |
| AR-05 | low | moves | threshold, local-state | `src/agent_runner/terminal/attached.py` `writer` (88), `GRACE_SECONDS` (50); `src/agent_runner/credentials/session_state.py` `observe` (22) | that the one person attached to write into a session's pane is still named as the writer of a typed turn for 120 s after their last write connection ended, so a turn the guest journals a moment after the keys is attributed to them (KONZEPT E-72, ADR-636 point 5). | WP-15 |
| AS-02 | low | moves | fallback, local-state | `src/agent_runner/sessions/stop.py` `_control_stop` (23), `stop_session` (65), `_stopped` (53) | that a session whose VM row is not `running`, or whose guest answers `not_found`, becomes `stopped` at once; that a guest which refuses or cannot be reached leaves it `stopping` until a later round tries again, with no limit of rounds. | WP-06 |
| AS-03 | low | moves | policy-check | `src/agent_runner/session_api/journal.py` `parse_refused` (79), `platform_refused` (120), `_audit` (97) | that a refused call of a read tool is audited as `read.session.<tool>` with result `rejected` and count 0, while every other refusal (a refused `request_operation`, a protocol error, an unknown tool or method, a body over the limit) gets only a line in the device log and no audit row and no event. | WP-18 |
| CR-10 | low | moves | local-state, measure-decide | `src/agent_runner/credentials/identities.py` `generation` (371), `GENERATION_SQL` (359) | when a held operation's refused check is repeated (whenever a hash over the device's local GitHub tables changes). | WP-26 |
| CR-12 | low | moves | choose, schedule | `src/agent_runner/credentials/subscriptions.py` `reseal` (328) | that a further subscription under an older epoch is written again under the newest epoch this device holds. | WP-24 |
| CR-15 | low | moves | policy-check | `src/agent_runner/login/requests.py` `_target` (183), `_account` (169), `_label` (165) | which bodies are refused as `upstream_error` (unknown field, bad label, email or account outside `automatic`). | WP-25 |
| CR-16 | low | moves | policy-check, threshold | `src/agent_runner/login/requests.py` `HumanCheck` (223), `HumanCheck.click` (261), `HumanCheck.wait` (299) | that only the owner (never an agent) clicks a check; at most 80 pictures; give up after `verify_wait` without a click; the VNC offer. | WP-25 |
| CR-18 | low | moves | fallback, threshold | `src/agent_runner/login/requests.py` `_probe` (533), `_model` (525), `credential_check` (562) | the probe's model (the device's catalog default, else the fixed name in `CHECK_MODEL`) and that 2xx is valid and 401/403 is not valid. | WP-25 |
| CR-19 | low | moves | choose | `src/agent_runner/login/requests.py` `_mailbox` (157), `_legacy_mailbox` (149), `mailbox_check` (596) | the mailbox: the one sealed into the request, else the subscription's own, else the user's single one. | WP-25 |
| CR-21 | low | moves | threshold | `src/agent_runner/login/relay.py` `LoginOptions` (61), `LoginSession._complete` (202) | `url_wait` 30 s, `prompt_wait` 30 s, `token_wait` 60 s, `code_margin` 5 s, `page_timeout` 30 s, `mail_poll` 5 s, `mail_wait` 600 s, `mail_turn_hold` 11 s, `mail_from`, `verify_wait` 180 s, and the mapping of the program's outcome to `timeout`, `code_invalid`, `login_cli_failed`, `token_invalid`. | WP-25 |
| CR-22 | low | moves | policy-check | `src/agent_runner/login/full_login.py` `read_login` (204) | `scope_missing` without `user:profile` and `user:inference`; `token_invalid` when the program reports no address or another address than the automation signed in with. | WP-25 |
| CR-25 | low | moves | policy-check | `src/agent_runner/login/pages.py` `CLASSIFY` (46), `parse` (230) | what is a check for humans, which widget counts as solved, which checkbox is a `terms`, `age` or `marketing` consent. | WP-25 |
| CR-32 | low | moves | policy-check | `src/agent_runner/dfxdebug/access.py` `signin_for` (84), `_sign_in` (74) | after CR-13, that the body's API URL is `https` and address and signature are printable; otherwise `rights_denied`. | WP-31 |
| CR-34 | low | moves | retry-policy, threshold, policy-check | `src/agent_runner/dfxdebug/executors.py` `failure` (69), `answer` (85); `src/agent_runner/dfxdebug/dto.py` `where` (124) | which endpoint refusals are retryable (429, 5xx, timeout), truncation at 200 KiB, the formal bounds of the WHERE tree. | WP-31 |
| CR-41 | low | moves | choose | `src/agent_runner/mail/mailboxes.py` `choose` (114) | the mailbox whose ID or name matches; two of one name are refused, naming the IDs. | WP-31 |
| CR-42 | low | moves | schedule, threshold, fallback, measure-decide | `src/agent_runner/mail/executors.py` `find` (139), `query` (51), `answer` (96); `src/agent_runner/mail/reader.py` `_look` (288), `_folders` (268) | a look every 5 s; without `since` only mails of the last 120 s before the request count; default limit 5; which failures are retryable; text and link bounds. | WP-31 |
| CR-44 | low | moves | choose | `src/agent_runner/cfpages/executors.py` `deploy` (334), `_address` (145), `_probe` (202), `_named_probe` (188) | production when the branch equals the project's production branch; the address tested (first custom domain, else the subdomain; a preview's alias, else its URL); the probe (the named file, else the first new non-HTML file). | WP-31 |
| CR-46 | low | moves | policy-check, threshold | `src/agent_runner/cfpages/files.py` `plan` (252), `_functions` (218), `_assets` (175), `content_type` (119) | refusal of a wrangler configuration, a `_worker.js`, an incomplete pack; at most 20 000 assets of 25 MiB; which paths are skipped; each asset's content type. | WP-31 |
| CT-20 | low | moves | policy-check | `src/agent_runner/contexts/archive.py` `_checked_place` (323), `_link_ok` (297), `inspect` (335, 377) | that an archive with a protected workspace name, a link leaving the workspace or a conversation without a complete turn (`context_incomplete`) is never sealed or restored. | WP-11 |
| CT-43 | low | moves | fallback, policy-check | `src/agent_runner/queries/tools/get_context.py` `agent_fields` (43), `get_context` (79-123) | the agent's name (an automatic name computed from the title when the device holds no `task.agent_name` event), handles from the hub's number and paths, names shown as IDs without the organization level, and limits adapted to the guest's version. | WP-18 |
| DW-03 | low | moves | schedule, threshold, fallback, measure-decide | `src/agent_runner/github/merge.py` `get_checks` (207-246), `_read_checks` (249), `_draining` (199); `src/agent_runner/github/events.py` `fallback_s` (327), `DRAIN_CHECK_S` (78), `wait` (357), `generation` (334), `sha_generation` (341) | that a waiting `get_checks` reads the checks again after an event of the commit or else after 600 s while the owner is live and 60 s otherwise; that one wait lasts at most 30 s, so a planned restart's drain ends it; that a branch's wait follows a new head when a later read names another commit; and that a commit without checks is `no_checks` only after one read made after the fallback time. | WP-30 |
| DW-04 | low | moves | local-state, policy-check | `src/agent_runner/github/keeper.py` `moved` (1250), `MOVED` (1243), `watch` (1204-1240); `src/agent_runner/github/watch.py` the link round (1026-1030) | that the conflict of a pull request from a fork is no longer told (the link is reported `checking`) once this device holds a succeeded `github.create_branch` of the task in the repository itself at the pull request's head commit; a new head counts as the old pull request again. | WP-28 |
| DW-05 | low | moves | admit, local-state, fallback | `src/agent_runner/contexts/checkpoint.py` `_object_limit` (208), `Checkpointer.upload` (490-498), `Checkpointer._send` (531-533); `src/agent_runner/contexts/env.py` `ContextEnv.object_limits` (63) | that after a `quota_exceeded` of scope `object` naming `detail.quota.limit`, every later checkpoint of the same session with a larger sealed size is not sent and ends `refused` (`upload_skipped`), staying only on this device; the first oversized checkpoint of every other session is still sent. | WP-11 |
| DX-01 | low | moves | threshold, admit, retry-policy, local-state | `src/agent_runner/subagents/remote.py` `PARAMS_WAIT_S` (154), `PARAMS_CEILING_S` (161), `MISSING_CODE` (150), `Remote._start` (909-911, 947-948), `Remote._overdue` (987-997), `Remote._late` (999), `Remote._deliver` (1027-1039); `src/agent_runner/subagents/controller.py` `Subagents.orphan` (944) | that a child the hub placed on this device is failed `agent_start_failed` (which releases the hub's booking and fails the parent's `subagent.request`) when the parent's sealed request has not arrived 600 s after a pull drained the workgroup's scope, or 3600 s after the device first saw the child; that a further instruction whose params did not arrive within the same bounds is refused with `timeout`; that a hand-over to the child that failed with a retryable error is tried again at the next reconcile (`Remote._deliver`, 1062-1063); and that a child the hub still lists `requested` is started again at the next reconcile (`Remote._start`, 947-948). | WP-07 |
| EA-02 | low | moves | threshold, schedule | `src/agent_runner/operations/pipeline.py` `REMOTE_PULL_S` (220), `HUB_ENDED` (222), `Pipeline._remote` (1313-1369), the branch in `_advance` (504); `src/agent_runner/handover/runs.py` `REMOTE_SLACK_S` (47), `LOST` (50), `wait_limit` (91) | that a handed run waits for the target's `operation.result` for its time limit plus 7200 s and then ends `failed` (`timeout`, retryable) with `LOST`; that the device pulls the inbox at most every 30 s meanwhile; and that a run the hub lists as ended without a result is mapped to `timeout` or the hub's code with this device's message. | WP-08 |
| EA-06 | low | moves | retry-policy, threshold, schedule | `src/agent_runner/taskwipe/wipe.py` `WAIT_S` (131), `RETRY_S` (133), `RETRY_MAX_S` (134), `HOLD_MAX_S` (135), `retry_delay` (658), `Wiper.attempt` (805-836), `Wiper._wait` (903), `Wiper._fail` (912); `src/agent_runner/taskwipe/guest.py` `purge` (41) | that a waiting wipe checks its preconditions every 30 s; that a precondition still holding 86 400 s after the close counts as a failed attempt (`held_<gate>`); that a failed attempt waits `30 s x 2^(attempts-1)`, at most 3600 s, and is retried forever; and that the audit is written only on the first failure and on each new reason. | WP-17 |
| EB-07 | low | moves | retry-policy | `src/agent_runner/sessions/start.py` `CLAIM_ATTEMPTS` (95), `CLAIM_PAUSE_S` (96), `_final` (139), the start loop (285-305), `Starter._claim_again` (394) | that an unanswered claim (EB-06) is taken up 4 times, after pauses of 3, 6 and 9 s inside the start queue's turn, and the start then fails `model_access_unavailable` without reporting `claim_unanswered`; the count is kept apart from `STORE_ATTEMPTS`. | WP-06 |
| ED-02 | low | moves | threshold | `src/agent_runner/ci/repos.py` `BUILD_SIZE_DEFAULT` (112), `BUILD_TIMEOUT_DEFAULT`, `BUILD_TIMEOUT_MIN`, `BUILD_TIMEOUT_MAX` (115), `_repository` (301-303); `src/agent_runner/ci/controller.py` (2157) | that an image build of a build rule runs for at most 3600 s unless the controller's configuration names `build_timeout_seconds`, which is refused outside 60 to 21 600 s, at the size `large` unless it names another. | WP-20 |
| EC-01 | low | moves | threshold, admit, policy-check | `src/agent_runner/telegram/media.py` `VOICE_MAX_SECONDS` (32), `too_long_or_large` (68); `src/agent_guest/transcribe.py` `MAX_SECONDS` (87), `LinuxTranscriber.argv` (373), `EXIT_TOO_LONG` (143) | that a voice message longer than 600 s by Telegram's `duration` is answered "too long" at once and never downloaded, one above Telegram's download bound "too large", and audio whose Ogg or decoded length is above 600 s is refused `voice_too_long` in the guest with a text to the person. | WP-34 |
| EC-02 | low | moves | threshold, measure-decide | `src/agent_guest/transcribe.py` `TIMEOUT_SECONDS` (92), `THREADS` (105), `CPU_MAX_PERCENT` (107), `LinuxTranscriber.argv` (334), `LinuxTranscriber.transcribe` (400, `ran_out` 447) | that a transcription may take 420 s and 2 of the VM's CPUs, and that a unit that ran its whole time is final (`untranscribable`, the person is asked to send again) while an earlier failure is `transcriber_unavailable` and the runner hands the message over again. | WP-13 |
| EC-04 | low | moves | local-state, threshold | `src/agent_guest/orchestrator.py` `TRANSCRIPTS_MAX` (120), `TRANSCRIPT_KEEP_MAX_S` (125), `SETTLING_REFUSALS` (138), `Orchestrator._telegram_voice` (626), `_kept_transcript` (668), `_keep_transcript` (676), `_expire_transcripts` (690), `_forget_transcripts` (827) | that a transcript is reused for a repeat of the same `prompt_id` and audio for 3600 s, at most 8 are kept (oldest dropped first), and one is dropped after `id_conflict` or `request_invalid` or when the orchestrator ends or is replaced. | WP-13 |
| GA-03 | low | moves | threshold, choose | `src/agent_runner/github/actions.py` `get_job_logs` (233), `_failed` (195), constants (75-80); `src/agent_runner/github/joblogs.py` `MARKERS` (64), `Excerpt` (161), constants (38-46) | which runs, jobs and log lines are shown (failure markers, window sizes, byte budgets, which jobs are skipped). | WP-27 |
| GA-08 | low | moves | retry-policy, fallback | `src/agent_runner/github/branches.py` `create_branch` (54), `resolve` (36) | that `branch_exists` becomes success when this is attempt > 1 and the branch points at the resolved commit; how `from` is read (full SHA as is, short SHA, branch name); creation in the fork with a sync first. | WP-27 |
| GA-09 | low | moves | fallback | `src/agent_runner/github/checkout.py` `check` (66-74); `src/agent_runner/github/bundle.py` `check` (76-84) | that an absent `ref` means the repository's default branch, and resolves branch, tag or short SHA to one commit that becomes the dedupe field. | WP-27 |
| GA-21 | low | moves | choose, fallback, threshold | `src/agent_runner/github/commit.py` `_upload` (809), `inline_text` (775), `INLINE_BYTES` (201) | which files go inline into the tree request (up to 2 MiB) and the fallback to blobs when GitHub refuses or builds another tree. | WP-27 |
| GA-27 | low | moves | retry-policy, threshold, schedule | `src/agent_runner/github/device_flow.py` `start` (168), `poll` (220), `_device_code` (193), constants (120-128) | three attempts for the device code (2 s, 8 s), five unreachable polls in a row, the poll interval and its growth, the flow's end. | WP-26 |
| GA-35 | low | moves | policy-check, local-state | `src/agent_runner/github/identity.py` `check_account` (717), `same_account` (751), `CHECKED` (164) | that a token must name the record's account (`GET /user`, or `GET /app` for an App) and that a passed check is not repeated for the record version in this daemon. | WP-26 |
| GA-36 | low | moves | measure-decide | `src/agent_runner/github/identity.py` `foreign` (266), `foreign_counts` (253) | nothing beyond the refusal of GA-31; it counts and logs per daemon (the exemption for `own_read` is a rule). | WP-26 |
| GA-37 | low | moves | threshold, policy-check, fallback | `src/agent_runner/github/issues.py` `list_issues` (154), `update_issue` (253-258), constants (49-53) | defaults (`open`, `created`, `desc`, 30), at most 10 GitHub pages per operation, what is cut, and that `update_issue` never edits a pull request. | WP-27 |
| GA-53 | low | moves | threshold, choose | `src/agent_runner/github/merge_base.py` `fill` (598), `_merge` (770), `_read_blobs` (582), constants (91-97) | a merge fails after 600 s, after more than 1000 single reads; archives instead of blobs above 20 missing contents; 8 reads at once. | WP-27 |
| GB-06 | low | moves | threshold, local-state, retry-policy | `src/agent_runner/github/moved_target.py` `MAX_ANSWERS`, `store`, `stored`, `settled`, `turn_start`, `answer_id` (98, 454-509, 626) | that a session gets at most 2 answers in a row, that a turn end is judged once, and that an unfinished check is repeated every tick. | WP-28 |
| GB-16 | low | moves | policy-check | `src/agent_runner/github/ops.py` `text`, `integer`, `obj`, `flag` and the patterns (48-57, 318-343) | that an answer outside the result contract is `upstream_error` instead of being passed on. | WP-26 |
| GB-17 | low | moves | threshold, rank, fallback | `src/agent_runner/github/pages.py` `fit`, `next_page` (39-54); `src/agent_runner/github/pulls.py` `fit`, `get_pull_request` (163-218); `src/agent_runner/github/pull_list.py` `list_pull_requests` (56-79); `src/agent_runner/github/repos.py` `list_repositories` (72-88); `src/agent_runner/github/push.py` `brought`, `list_commits` (205-247) | what is dropped first when a result is too large (newest comments, then body, files, title; patches by a 1 MiB total), the list defaults when a parameter is absent (`open`, `created`, `desc`, 30, page 1), and how many entries a result names. | WP-27 |
| GB-23 | low | moves | retry-policy, threshold | `src/agent_runner/github/pulls.py` `read_pull` (142-152) | that an open pull request whose `mergeable` is null is read again after 1 s and 2 s, then null is passed on. | WP-27 |
| GB-25 | low | moves | fallback | `src/agent_runner/github/pulls.py` `_brief` (331-348) | that a lasting refusal of the checks reads returns the answer without `checks`, while rate limits, `401` and SSO fail the read. | WP-27 |
| GB-33 | low | moves | threshold, policy-check, fallback | `src/agent_runner/github/rebase.py` `_line`, `_Reads.blob`, `_merged`, `written_before`, `_replay`, `_move`, `rebase` (162-416) | at most 100 commits and 1000 blob reads, only a linear line, any conflict stops with nothing moved, an already-applied commit is dropped, an earlier attempt's commits are reused, and the forced move is settled like a push. | WP-27 |
| GB-36 | low | moves | fallback | `src/agent_runner/github/repos.py` `_lists`, `list_repositories` (51-88) | that a token GitHub refuses at the App endpoints lists `/user/repos` instead, and that data without `restricted` counts as restricted when its list is not empty. | WP-27 |
| GB-49 | low | moves | fallback, threshold | `src/agent_runner/github/watch.py` `_notice`, `_sealed`, `_seal`, `report`, `_unread`, `run_once` (641-720, 1046-1062, 1151-1158, 1196) | that a notice too long to seal is replaced by a short one without files, that a sealed notice is built once per conflict, row and person, that 8 links are read at a time, and that an unreadable link is reported `checking`. | WP-28 |
| GU-13 | low | moves | retry-policy, threshold | `src/agent_guest/gateway.py` `Gateway._await_credential` (494), `Gateway._take_over` (518) | how long a model request is held without a credential (22 s), how often `credential_missing` is reported (every 10.5 s) and how many requests may wait (4) before `503`. | WP-21 |
| GU-25 | low | moves | fallback, threshold | `src/agent_guest/sandbox/unit.py` `properties` (180), `RESOURCES` (78); `src/agent_guest/sessions.py` `SessionManager._command` (771-779) | memory 4G, CPU 200 %, 256 tasks and runtime 8 h / 30 min as defaults (the request's `limits` override them in `_command`); and, never sent, the swap bound of 512M, three retries of the agent program against the gateway and the stop timeout of 10 s. | WP-10 |
| GU-32 | low | moves | choose, threshold | `src/agent_cli/account_login.py` `_junk_folder` (207), `_link_in` (166); reached from `src/agent_runner/mail/reader.py`, `src/agent_runner/login/mailcode.py`, `src/agent_runner/login/automation.py`, `src/agent_runner/login/requests.py` | the folder with the `\Junk` flag, else the first one named spam / junk / junk e-mail; at most 10 messages of at most 1 MiB; a message dated more than 5 s before the start is too old. | WP-25 |
| GU-36 | low | moves | threshold | `src/agent_cli/account_login.py` `MAIL_WAIT_SECONDS` (43), `FINISH_WAIT_SECONDS` (44), `URL_WAIT_SECONDS` (45); reached from `src/agent_runner/login/automation.py` | that a login gives up when the login program opens no page within 30 s, when no sign-in mail arrives within 600 s, or when the program does not finish within 600 s. | WP-25 |
| MI-29 | low | moves | fallback, local-state | `src/agent_runner/modes/state.py` `store` (67); `src/agent_runner/modes/reconcile.py` `modes_step` (14) | That a desired state without the section switches every mode off on the device, and that without any desired state the stored modes stay and the drivers keep running on them. | WP-12 |
| MI-37 | low | moves | admit, threshold | `src/agent_runner/install/preflight.py` `run_checks` (48) | Whether a Mac qualifies: macOS 14 or later, Apple silicon, virtualization, at least 16 GiB memory and 50 GiB free. | WP-02 |
| MQ-17 | low | moves | admit, threshold, policy-check | `src/agent_runner/ci/area.py` `Area._fixed_session` (570), `Area.browser` (589); `src/agent_runner/ci/setup.py` `AppSetup._person` (267), `person_needed` (144), `manifest` (120), `stored_state` (406) | the local controller may act in the platform browser only of a fixed task's open main session; the app's permissions and visibility; 30 minutes of waiting for a person. | WP-20 |
| MQ-18 | low | moves | local-state, policy-check | `src/agent_runner/ci/controller.py` `target_of` (375), `Controller.audit_key` (448) | audit targets are HMACs under a random key that is new with every controller start, so the hub can neither name the pull request nor join rows across restarts or devices. | WP-20 |
| MQ-52 | low | moves | schedule | `src/agent_runner/quota/further.py` `FurtherPoller.tick` (178-181) | before a measurement, re-seals a further subscription under the newest `CK` epoch the device holds, one try per 900 s. | WP-24 |
| RV-04 | low | moves | policy-check, choose | `src/agent_runner/mac/manager.py` `Macs.mac_of` (794) | that a subagent reaches only the Mac of its own session, and a main session its own, else the task's. | WP-05 |
| RV-07 | low | moves | local-state, admit | `src/agent_guest/orchestrator.py` `Orchestrator.ended` (489), `Orchestrator.check` (506) | that the tool is stopped and its key deleted when the session is stopped or failed, or when a control process starts and the session does not run; that a claimed one of a paused session is kept. | WP-13 |
| RV-08 | low | moves | measure-decide, fallback | `src/agent_guest/sessions.py` `SessionManager.reattach` (1233) | that a `sandbox_ready` session whose pending start was lost fails with `agent_start_failed`. | WP-10 |
| RV-10 | low | moves | threshold | `src/agent_runner/workvm/manager.py` `BROWSE_TIMEOUT` (266), used at 3913 | that a `workvm_browse` call is ended after 120 s. | WP-03 |
| RV-11 | low | moves | fallback | `src/agent_guest/profiler.py` `DEFAULT_SECONDS` (48), `DEFAULT_RATE` (50), applied in `parse_options` (117) | that a record request that names no `seconds` or `rate` runs 30 s at 100 samples per second. | WP-16 |
| RV-12 | low | moves | threshold, fallback | `src/agent_runner/workvm/browser_helper.py` `STREAM_FPS` (40), `STREAM_QUALITY` (41), `STREAM_WIDTH` (42), `stream_argv` (56); `src/agent_runner/workvm/browser_live.py` `MAX_FPS` (49), `DEFAULT_KBPS` (52) | that the live picture is captured at 5 frames per second, JPEG quality 60 and width 1280, posted at most 5 times per second, and paced at 1000 kbit/s until the hub's first answer names a rate. | WP-04 |
| SE-05 | low | moves | estimate | `src/agent_runner/admission.py` `Admission.estimate_s` (362) | the predicted wait of a queued request, extrapolated from this device's admissions of the last 30 minutes. | WP-LOAD |
| SE-19 | low | moves | policy-check | `src/agent_runner/sessions/journal.py` `_state_fields` (158-174) | that a guest's `failed` report is accepted only with a reason of a closed list; a guest claiming `capacity_exhausted` or the like is refused (and the session then fails `guest_unreachable`). | WP-06 |
| SE-22 | low | moves | threshold, policy-check | `src/agent_runner/sessions/clip.py` `cap`, `clip` | that tool input, result and file patches keep at most 8192 characters, and how an oversized body is cut to fit the 256 KiB event bound. | WP-06 |
| SE-23 | low | moves | threshold, measure-decide | `src/agent_runner/sessions/readwatch.py` `ReadWatch._observe` | that a call picked up or answered after more than 30 s is an alert, audited at most once per session in 10 minutes. | WP-06 |
| SE-30 | low | moves | policy-check, local-state, threshold | `src/agent_runner/prompts/deliver.py` `Deliverer.interrupts` (436-460) | that an `interrupt_at` of the desired state is skipped when this daemon interrupted the session since, the guest accepted a prompt since (within the accepted clock skew), or the session no longer works. | WP-07 |
| SE-39 | low | moves | schedule, threshold, choose | `src/agent_runner/terminal/requests.py` `ready`, `wake`, `_attach` (145-187, 410); `src/agent_runner/prompts/deliver.py` `wake_session` (972) | that a suspended session is resumed (with the VM choice of SE-35) when a person's window asks for it, how long its pane is awaited (180 s), and that it goes back to `suspended` when the wake could not be sent. | WP-07 |
| SE-56 | low | moves | policy-check, threshold, fallback | `src/agent_runner/subagents/controller.py` `Subagents._finish` (521); `src/agent_runner/subagents/turns.py` `Turns._turn_ended` (425) | that a child on an older guest is stopped 2 s after its first turn ended, and that any child whose turn ended with `StopFailure` is failed `agent_exited`; also when a turn counts as settled (2 s, at most 30 s). | WP-07 |
| SE-59 | low | moves | admit, threshold | `src/agent_runner/subagents/controller.py` `Subagents._query`, `_enter`, `_admit`, `_place` (672-764) | that a session has 4 places for reads (a fifth waits 5 s, then is refused) and 16 for waiting reads. | WP-07 |
| SE-64 | low | moves | admit, rank, threshold, local-state | `src/agent_runner/requests/service.py` `RequestService.start` (570-596), `listed` (327), `process` (377-380) | that at most one flow per owner, kind and slot runs (the newer request replaces the older, an older one is answered `busy`), that at most 200 flows of one owner and kind run, that a flow is abandoned when the hub did not list it twice in a row, and that a request active before a daemon restart is answered `device_shutdown`. | WP-08 |
| TG-02 | low | moves | schedule, retry-policy, threshold | `src/agent_runner/telegram/bridge.py` `_failed` (194), `poll_once` (418), `serving` (678), `Bridge.mirror_pass` (735), `Bridge.loop` (750), `Bridge.run` (773), `_command_menu` (300); `src/agent_runner/telegram/mirror.py` `_typing` (427); `src/agent_runner/telegram/tasks.py` `run_bridge` (12) | that owners are looked at every 5 s, that a retired, revoked or mismatched owner is asked again every 30 s, that the mirror runs every 2 s, that "typing…" is renewed while a turn runs (every 4 s at that pass, from Telegram's 5 s; a chat that answered `403` not again in the turn) and the command menu set once per record version, and that a conflict, an unreachable Bot API or an unreachable hub waits the device's own backoff. | WP-34 |
| TG-04 | low | moves | threshold, schedule, local-state | `src/agent_runner/telegram/bridge.py` `outgoing` (456), `_send_locked` (524); `src/agent_runner/telegram/forms.py` `COUNTER_WINDOW_S` (39) | that higher `refused` and `blocked` counters alone reach the hub at most once per 300 s and that the last reported values are sent in between. | WP-34 |
| TG-09 | low | moves | choose, retry-policy, policy-check | `src/agent_runner/telegram/inbound.py` `send_fixed` (252), `_fixed` (285), `_final` (305), `_uncertain` (311), `_start` (328), `_linked` (381), `_status`; `src/agent_runner/telegram/texts.py` `ALL` (52) | which of the fixed texts (17 since ADR-706 §12, with `/help` and the four `/status` texts) answers which outcome, which `/status` text the session's local state gets, that an update with an unknown hand-over only ever gets "may not have arrived", that a failed fixed text is never sent again except after a rate limit, that the end-to-end notice goes once per account, and the wording. | WP-34 |
| TG-10 | low | moves | fallback, threshold, local-state | `src/agent_runner/telegram/client.py` `Pause` (175), `TelegramClient._call` (343), `TelegramClient._retry_after` (406); `src/agent_runner/telegram/bot.py` `pause_of` (123); `src/agent_runner/telegram/bridge.py` `_settle_updates` (245) | that a `429` without a named wait pauses the bot 30 s, that no wait exceeds one hour, and that the pause covers poller, mirror and fixed texts of one bot in this daemon's memory only. | WP-34 |
| VM-18 | low | moves | choose, schedule, threshold | `src/agent_runner/vm/lifecycle.py` `VmManager._dedicated` (615), `dedicated_pass` (1616); `src/agent_runner/vm/records.py` `dedicated_done` (331) | which VM a session of a test workgroup gets, and that the VM is deleted once no session lives on it for 300 s. | WP-01 |
| VM-19 | low | moves | retry-policy | `src/agent_runner/vm/pool.py` `Provisioner.create` (538); `src/agent_runner/vm/lifecycle.py` `VmManager._start_assigned` (1288) | one retry under a new name for a clone, one retry for a restart, then `vm_start_failed`. | WP-01 |
| VM-26 | low | moves | fallback, schedule, local-state | `src/agent_runner/vm/lifecycle.py` `VmManager._lost` (1503), `rebuild_pass` (1543), `_restart_failed` (1252) | that a fresh VM is made for the workgroup when its instance vanished, unless another VM exists; the list of VMs to rebuild is in memory. | WP-01 |
| VM-31 | low | moves | schedule, local-state, measure-decide | `src/agent_runner/vm/on_demand.py` `OnDemand.want` (61), `OnDemand.clean_pass` (69); `src/agent_runner/vm/demand.py` `mark` (23); `src/agent_runner/vm/tasks.py` `build_manager` (132-135), `start_build` (139) | by the device kind `org` and a marker file whether a golden is built at all, when the build starts, and that pool VMs and goldens nobody asked for are deleted. | WP-02 |
| VM-36 | low | moves | schedule, choose | `src/agent_runner/vm/golden_cleanup.py` `GoldenCleanup.run_pass` (61), `GoldenCleanup.unused` (80) | every 10 min the retired goldens no VM uses are deleted, except the current and the previous one. | WP-02 |
| VM-50 | low | moves | threshold, policy-check, schedule | `src/agent_runner/mac/mdm.py` `MdmEraser.start` (306), `MdmEraser.after_erase` (337), `_enrolling` (352), `_package` (360), `EnrollmentSettings` (64) | the steps and failures of an MDM erase (Activation Lock, `EraseDevice`, re-enrollment within 2 h, the agent package). | WP-05 |
| VM-56 | low | moves | threshold | `src/agent_runner/vnc/requests.py` `VncOptions` (61), `serve` (159), `_join` (188) | a connection ends after 120 s without input, 120 s without a client, and the offer is rechecked every 5 s. | WP-04 |
| WV-16 | low | moves | schedule, estimate, threshold, fallback | `src/agent_runner/workvm/manager.py` `WorkVms.pool_pass` (1939), `WorkVms._from_pool` (1859) | how many speculative standard VMs are kept booted, that none is started while a request waits or into the RAM of the last free standard VM, and that an unhealthy entry falls back to a cold clone. | WP-03 |
| WV-31 | low | moves | local-state, policy-check | `src/agent_runner/workvm/browser.py` `Browsers._search` (465) | whether `browser_navigate {query}` works and which search engine it opens. | WP-04 |
| WV-44 | low | moves | threshold, measure-decide | `src/agent_runner/workvm/manager.py` `WorkVms.unheard` (2904), `WorkVms.health_pass` (2922), `WorkVms._measured` (1376), `WorkVms._slow_start` (1379) | when a silent VM (120 s) or a waiting start (60 s) becomes an alarm, and skips asking an alarmed VM at teardown. | WP-03 |
| CR-09 | low | removed | fallback | `src/agent_runner/credentials/identities.py` `sync_owner` (282), `known` (306), `refresh` (317); `src/agent_runner/credentials/subscriptions.py` `sync_owner` (193) | what is purged and fetched; without a list nothing is purged and every cached record is re-read by ID. | WP-24 |
| CR-59 | low | removed | policy-check | `src/agent_runner/crypto/log/batch.py` `check_batch` (63); `src/agent_runner/crypto/log/rotation.py` `lost` (52), `self_owed` (60) | the rotation obligation and wrap distribution of an append batch - the hub's decision at `POST /v1/orgs/{org}/log`. | WP-32 |
| CT-10 | low | removed | choose, local-state | `src/agent_runner/contexts/checkpoint.py` `current_key` (129); `src/agent_runner/sync/seal.py` `StoreSealer.seal` (74) | that checkpoints, logs, pull-request links and events are sealed with the highest epoch key this device holds (for events: at or above the epoch the hub refused). | WP-17 |
| CT-24 | low | removed | local-state, schedule | `src/agent_runner/contexts/gittree.py` `record_checkout` (67), `record_commit` (73), `record_push` (103), `bases` (113), `prune` (129) | which commit counts as the base of a repository directory (the newest pushed one this device recorded), and that the record is deleted after 30 days untouched. | WP-11 |
| CT-29 | low | removed | schedule, local-state | `src/agent_runner/sync/push.py` `Pusher._release` (245), `_hold` (269), `_walk` (280); `src/agent_runner/sync/outbox.py` `hold` (668), `release` (745), `_queue_of` (172) | that an event without a usable key leaves the numbered stream with all later items of its scope and is appended again later, so items of other scopes overtake it. | WP-17 |
| CT-37 | low | removed | local-state, schedule | `src/agent_runner/metrics/sampler.py` `Sampler.operator` (241), `Sampler.tick` (258-262); `src/agent_runner/metrics/textfile.py` `_operator` (470), `_unmeasurable` (536), `_device` (241); `src/agent_runner/metrics/counters.py` `_operator_connects` (135) | every 15 s to scan the operator's token directory (`pool.scan()`), and to export the platform key's spend, unmeasurable subscriptions and operator GitHub connects from this device. | WP-16 |
| EA-04 | low | removed | local-state, threshold, retry-policy | `src/agent_runner/handover/ci.py` `KEPT_S` (75), `UNASKED_S` (81), `GIVEN_UP` (72), `Kept` (122), `CiHandover.repeat` (182), `CiHandover._send` (193), `CiHandover.waiting` (239), `CiHandover.room` (296), `CiHandover._resend_cancels` (324), `CiHandover._list_kept` (372-396) | that a handover whose answer was lost is kept in memory per check key, sent again by the next `check`, and counted as fitting meanwhile; that it is dropped when a device state received 3600 s after the last lost send does not list it; that once listed open it is cancelled `superseded` when no `check` of its key came for 600 s; that a repeat refused with `4xx` is cancelled; and that every forwarded cancel is sent again on each reconcile until the hub takes it. | WP-20 |
| EB-04 | low | removed | admit, policy-check, local-state | `src/agent_runner/loki/access.py` `ANTHROPIC_ACCESS` (27), `anthropic` (39), `check` (44); `src/agent_runner/loki/op_prechecks.py` `loki_check` (18); `src/agent_runner/loki/executors.py` `query` (57-61); `src/agent_runner/loki/reads.py` `RESUMING` (36), `task_outside` (49) | `rights_denied` before registration and again before relaying, unless the session runs on `api_key` or `subscription` and no non-final session of the task on this device runs outside Anthropic, on an unknown access, or is resuming. | WP-31 |
| EB-05 | low | removed | threshold, admit | `src/agent_runner/loki/window.py` `FUTURE_SECONDS` (25), `MAX_SPAN_SECONDS` (26), `MAX_AGE_DAYS` (28), `_bad` (49), `check` (75); `src/agent_runner/operations/checks.py` `window.check` (730) | `params_invalid` unless exactly one form is given (`since_minutes`, or `start` with `end`), `end` is at most 60 s ahead of now, `start` at most 30 days back, and the span at most 24 h. | WP-08 |
| GB-03 | low | removed | threshold, schedule | `src/agent_runner/github/merge_prep.py` `prune` (194-204) | that a preparation or digest older than 7 days is deleted (in the daemon task `retention`). | WP-27 |
| GB-10 | low | removed | policy-check, local-state | `src/agent_runner/github/operator.py` `_read`, `_check`, `_check_directory`, `read_token`, `token`, `check` (95-196) | whether the token file is usable (owner, mode, directory, format) and so whether the operator path works on this device at all. | WP-26 |
| GB-12 | low | removed | schedule, local-state | `src/agent_runner/github/operator_audit.py` `audit` (38-62); `src/agent_runner/github/tasks.py` `TASKS` (43) | that the configured list is compared and audited once at each daemon start, against the list this device audited last. | WP-28 |
| MQ-05 | low | removed | threshold, measure-decide | `src/agent_runner/ci/bounds.py` (6); `src/agent_runner/ci/controller.py` `Controller._link_may_come` (676) | a pull request without owner is asked again for 1800 s after GitHub's `created_at`, then refused. | WP-20 |
| MQ-39 | low | removed | retry-policy, threshold | `src/agent_runner/model/gateways.py` `credential_missing` (456), `reprovision` (477) | a gateway that lost its credential gets it again at once, at most every 10 s. | WP-21 |
| RV-06 | low | removed | threshold, schedule | `src/agent_runner/github/snapshot.py` `sweep` (105), `SCRATCH_MAX_AGE_S` (46) | that a scratch directory older than 2 h is removed, before every new snapshot, checkout, bundle or merge preparation. | WP-27 |
| RV-09 | low | removed | schedule, local-state | `src/agent_runner/subagents/turns.py` `TASK_LOCK` (82), used in `Turns._hand_over` (226) and the wake of a child (528) | that resumes and wakes of the children of one task run one after another on this device. | WP-07 |
| SE-21 | low | removed | fallback | `src/agent_runner/sessions/journal.py` `guest_error` (379-391) | that on the guest error `credential_missing` the session's credential is put into the VM again without asking anyone. | WP-06 |
| SE-61 | low | removed | choose, schedule, retry-policy, local-state | `src/agent_runner/catchup/plan.py` `plan`, `Memory`; `src/agent_runner/catchup/reconcile.py` `catch_up`, `upload` | for which recipients and epochs this device wraps the keys it holds (at most 200 per run), and when a slot the hub refused is offered again (15 minutes or a new log head). | WP-32 |
| VM-29 | low | removed | estimate, local-state | `src/agent_runner/vm/lifecycle.py` `VmManager._slot` (1344-1355), `ensure_vm` (520-526) | that every start in flight counts as one busy core and one VM of RAM for the next admission. | WP-LOAD |
| VM-37 | low | removed | schedule | `src/agent_runner/vm/tasks.py` `run_pool` (181), constants (50-52) | that refill, switch, clean-up, test-VM deletion, replace and rebuild run every 60 s and after each assignment, in this order. | WP-01 |
| VM-57 | low | removed | threshold, measure-decide | `src/agent_runner/threads.py` `Watch.check` (125) | that an alert line is written above 2048 threads and re-armed below 1536. | WP-01 |
| WV-37 | low | removed | choose | `src/agent_runner/workvm/manager.py` `WorkVms._start` (3691-3692) | which user an implicitly started VM is attributed to: the session's acting user at that moment, read on the device. | WP-03 |
| AG-03 | low | stays | schedule | `src/agent_guest/control_routes/journal_checkpoint.py` `tick` (26), `startup` (36) | that the journal's write-ahead log is copied into the database every 5 s, which bounds the journal records (events and operation requests of the sessions) a crash of the VM's kernel can take with it. | - |
| AG-04 | low | stays | choose | `src/agent_guest/transcript.py` `TranscriptFollower._candidates` (495), `TranscriptFollower._choose` (508), `TranscriptFollower.step` (539) | which conversation file of the session's project directory is read and reported as the session's conversation ID: at first the one of the stored ID, otherwise the regular file of the session user with the newest change time; a newer file replaces the current one after that was read to its end. | - |
| AR-01 | low | stays | schedule | `src/agent_runner/inbox/pull.py` `Inbox.loop` (373), `PERIOD_S` (57) | that the inbound events are pulled every 30 s, besides every pull a hint or a reconnect asks for, and that a failed pull is tried again only after that period. | - |
| CR-35 | low | stays | schedule, local-state | `src/agent_runner/billing/meter.py` `metering` (204), `tick` (210), `run` (235) | that a platform device meters while the hub bills, any device meters towards `billing.api >= 2`, every 5 s; when not metering it forgets where it stood. | - |
| CR-51 | low | stays | admit, threshold | `src/agent_runner/platformjoin/reconcile.py` `items` (65), `step` (93), `join_entry` (48) | of the organizations the hub names, the device signs only for its own valid certification and where its verified copy allows its own join; at most 50 per run; a refusal is skipped until the next state. | - |
| CR-54 | low | stays | policy-check, fallback, local-state | `src/agent_runner/enroll/org.py` `open_invitation` (260), `check_log` (207), `anchor_log` (225), `entitled_keys` (408), `store_enrollment` (426); `src/agent_runner/enroll/platform.py` `enroll_platform` (190); `src/agent_runner/enroll/cli.py` `enroll` (57) | whether the invitation and log verify (with the unsigned anchoring as a first step when the log names platform devices, fully verified after), which package keys the device keeps, refusal of a non-empty store, `platform_root_mismatch`; and the kind `org` or `platform`, fixed by the operator's flag. | - |
| CT-02 | low | stays | schedule, threshold | `src/agent_runner/contexts/checkpoint.py` `Checkpointer.take_all` (445); `src/agent_runner/contexts/offload.py` `pool` (58); `src/agent_runner/contexts/tasks.py` `loop` (52); `src/agent_runner/contexts/store.py` `due` (156) | at most 4 exports and 2 archive walks at once, 16 due checkpoints per pass oldest first, a pass every 15 s. | - |
| CT-06 | low | stays | measure-decide, local-state | `src/agent_runner/contexts/checkpoint.py` `Checkpointer._checkpoint` (251) | that an archive whose content hash equals the last one is not sealed and uploaded again. | - |
| CT-19 | low | stays | retry-policy, fallback | `src/agent_runner/contexts/restore.py` `Restorer._hub` (632), `restore_with_retry` (541) | that a transient hub failure is retried 1 s doubling to 15 s until the deadline of CT-14, and that a cached copy that fails its checks is fetched once more from the hub. | - |
| CT-25 | low | stays | schedule, measure-decide, threshold | `src/agent_runner/sync/push.py` `Pusher._rate_limit` (328), `hedge_after` (460), `_may_hedge` (468), `_post` (473), `run` (614) | batch size, one push per 100 ms start to start, and that an unanswered push is sent once more after three times the median answer time of the last 16 pushes. | - |
| CT-28 | low | stays | schedule, threshold, policy-check | `src/agent_runner/sync/outbox.py` `prune` (643), `purge_recordings` (588); `src/agent_runner/sync/tasks.py` `purge_recordings` (51) | that acknowledged items are kept for 1 hour, and that unsent `session.terminal` events are deleted before the first push (rule E-46). | - |
| CT-33 | low | stays | measure-decide, threshold, local-state | `src/agent_runner/store/pool.py` `store_size` (418), `session_connections` (407), `read_connections` (413), `open_store` (444), `StorePool.putconn` (355); `src/agent_runner/store/cluster.py` `ensure_connections` (429), `ensure_files` (466), `ensure_durable` (410) | the number of database connections from the host's memory (or `STORE_CONNECTIONS`), the read lane's share, how long a request waits, when a connection is retired, and the cluster's durability and file limits. | - |
| CT-36 | low | stays | admit, threshold, schedule | `src/agent_runner/metrics/outbox.py` `OutboxSink.offer` (195) | that samples wait while the WebSocket is closed or the outbox backlog is 1000 or more (other items go first), and that samples older than 48 h are deleted. | - |
| DV-06 | low | stays | admit, policy-check | `src/agent_guest/orchestrator.py` `Orchestrator.telegram` (520), `TELEGRAM_COMMAND` (104), `TELEGRAM_REFUSALS` (105), `CAUSE_RE` (112); `src/agent_guest/control_routes/orchestrator.py` `telegram` (87) | that a text is handed to the orchestrator's tool only for the session the guest holds as claimed orchestrator, in a running state and with a known task; and which control code each refusal of the tool becomes (`state_conflict`, `request_invalid`, `id_conflict`, everything else `unavailable` = outcome unknown), which the runner uses to keep, drop or repeat the text (TG-07). | - |
| GB-38 | low | stays | local-state | `src/agent_runner/github/snapshot.py` `fresh`, `remove` (85-102) | that an operation works in an empty scratch directory of its own and removes it when it ends. | - |
| GU-04 | low | stays | policy-check | `src/agent_guest/policy.py` `Policy._paths` (373), `Policy._check_write` (405); `src/agent_guest/files.py` `path_ok` (165); `src/agent_guest/sandbox/settings.py` `EDIT_DENIED_PATHS` (105) | whether a file tool call stays inside the workspace, and which names (the agent program's instruction and configuration files, `.git`, `.gitconfig`) are never written, imported or exported. | - |
| GU-05 | low | stays | policy-check | `src/agent_guest/control_routes/hooks.py` `pre_tool_use` (206-215), `_ask` (152); `src/agent_guest/policy.py` `question_text` (201) | that a main session's `AskUserQuestion` is denied and turned into an operation request; a subagent's call is only denied. | - |
| GU-08 | low | stays | threshold, admit | `src/agent_guest/authguard.py` `AuthGuard.fail` (57); `src/agent_guest/control.py` `_resolve` (198) | after 10 failed token checks of one UID in 60 s every further one is answered `429`. | - |
| GU-09 | low | stays | admit | `src/agent_guest/gateway.py` `Gateway._admit` (453), `Gateway._confirmed` (443), `can_act` (310); `src/agent_guest/control_routes/turns.py` `check` (34) | refuses a model outside the list sent (`model_not_allowed`) and a tool-capable request outside a confirmed turn (`turn_unconfirmed`). | - |
| GU-14 | low | stays | measure-decide, admit | `src/agent_guest/capacity.py` `connections` (52); `src/agent_guest/gateway.py` `Gateway.forward` (368); `src/agent_guest/server.py` `ApiHttpServer.process_request` (71); `src/agent_guest/hooks.py` `handle` (633); `src/agent_guest/routing.py` `parse_json` (186) | how many connections, handlers, model requests and large parses the process takes; beyond them a request gets `529` or the closed hook answer. | - |
| GU-17 | low | stays | retry-policy, threshold, policy-check, fallback | `src/agent_guest/delivery.py` `Delivery.deliver` (424), `Delivery._wait_ready` (526), `Delivery._drop` (499), `Delivery._refuse` (659), `deliverable` (251) | the terminal mechanics of a delivery: that text starting with `!` or `/name` or holding control characters cannot be typed into the agent program, the settle time after an interrupt, and that a prompt held for a session that was suspended meanwhile is withdrawn so the runner hands it over again. The waits, the retry count and the refusal after them are GU-34. | - |
| GU-18 | low | stays | admit | `src/agent_guest/prompts.py` `PromptRegistry.decide` (107-151); `src/agent_guest/control_routes/prompts.py` `check` (58) | whether a submitted prompt starts a turn: a registered one with its author; any other text as a turn of no platform prompt (KONZEPT E-52); refused only while the guest itself types or for a just-failed prompt. | - |
| GU-19 | low | stays | threshold, retry-policy, fallback | `src/agent_guest/hooks.py` `handle` (618), `_Answer.take` (573), `_hook_failed` (227), `_late` (686), `_again` (412); `src/agent_guest/control_routes/turns.py` `hook_failed` (42); `src/agent_guest/sessions.py` `SessionManager.fail_running` (1046) | that a hook decision not ready in 8 s is answered closed (deny / block), and that a decision hook whose state is unknown ends the session `failed` with `hook_unavailable`. | - |
| GU-21 | low | stays | schedule, threshold | `src/agent_guest/journal.py` `Journal.prune` (353), `Journal.prune_pending` (361); `src/agent_guest/control.py` `ControlService._prune_loop` (363); `src/agent_guest/contexts.py` `prune` (573) | acknowledged journal records leave after 24 h; a pending call unanswered for 1 h is expired (`pending_expired`, a later answer is refused `not_found`); a staged context unused for 6 h is deleted. | - |
| GU-23 | low | stays | schedule | `src/agent_guest/waiting.py` `notice` (64); `src/agent_guest/hook_addons/instruction_waiting.py` `handle` (17) | that a working main session with an unused prompt registration is told to end its turn, again every 60 s; a subagent is never told. | - |
| GU-26 | low | stays | threshold, schedule, local-state | `src/agent_guest/limits.py` `FileLimits` (34), `HookLimits` (27); `src/agent_guest/scanner.py` `WorkspaceScanner._bounded` (774), `excluded_dir` (185); `src/agent_guest/control_routes/capture.py` `Capture._scan_pass` (368); `src/agent_guest/config.py` `load_config` (140) | which file changes are reported singly, summarised or not at all (dependency directories, files over 10 MiB), how hook records are bundled (10 s), how long texts are cut, how often the workspace is walked (300 s, a device setting), and the size bounds of imports and exports. | - |
| GU-27 | low | stays | measure-decide, admit | `src/agent_guest/contexts.py` `settle` (396), `has_turn` (315), `waits_for_input` (343); `src/agent_guest/control_routes/control.py` `end_turn` (110), `interrupt` (81), `suspend` (97) | that an export waits for a quiet transcript and refuses one without a complete turn; that `end_turn` is carried out only when the conversation was quiet for 60 s and the pane shows an input box; that a second interrupt within 2 s sends no key; that `suspend` works only from `idle` or `prompt_delivering`. | - |
| GU-28 | low | stays | admit, local-state, schedule | `src/agent_guest/orchestrator.py` `Orchestrator.keys` (366), `ended` (489), `check` (506), `_reload_when_idle` (427), `relay` (457) | one orchestrator per VM, only for a running main session; that a stale record of another session is ended on the spot; when the agent is reloaded with the second tool server (once idle, for at most 24 h). | - |
| GU-29 | low | stays | local-state | `src/agent_guest/config.py` `load_config` (120); `src/agent_guest/peer.py` `peer_uid` (60); `src/agent_guest/fault.py` `fault_mode` (35) | an empty `AGENT_GUEST_PEER_TABLE` switches the binding of a session token to its UID off; `AGENT_GUEST_FAULT_HOOKS=open` in a TEST_MODE golden suppresses the fail-closed reaction. | - |
| GU-30 | low | stays | choose, admit | `src/agent_guest/sessions.py` `SessionManager.create` (460), `free_uid` (337) | the lowest free UID of 20000-29999; that a repeated create with other values is `id_conflict` and one for an ended session `state_conflict`. | - |
| GU-33 | low | stays | choose, local-state | `src/agent_cli/pg.py` `_bin` (84), `extra_pg_bin_dirs` (57), `_free_port` (118), `wait_ready` (272); reached from `src/agent_runner/store/cluster.py`, `src/agent_runner/enroll/org.py`, `src/agent_runner/vm/cli.py` | the first executable found in `AGENT_PG_BIN`, the `PATH`, four fixed directories or the newest Postgres.app version; a free loopback port; 10 s wait for readiness. | - |
| MI-13 | low | stays | local-state | `src/agent_runner/config.py` `load_config` (406-411, 441, 451, 455, 486), `_workvm` (539-541), `_INTEGERS` `WORKVM_SSH_PORT_BASE` (158), `_OPTIONAL_INTEGERS` `STORE_CONNECTIONS` (191), `RETIRED_NAMES` (42), `REMOVED_CAPACITY_SETTINGS` (123); used in `store/pool.py` (44-94), `workvm/service.py` (667, 709, 716), `metrics/sampler.py` (251) | Where the device keeps its data, which hub and root key it trusts, its Lima name prefix, its SSH port range, its store pool size, and whether test mode relaxes the URL and slot checks. | - |
| MI-15 | low | stays | estimate, measure-decide, threshold | `src/agent_runner/files.py` `need` (67), `limit_for` (72), `raise_limit` (103), `start` (126), `Watch.check` (171) | How many open files the daemon asks the system for, and when it writes the 70 % alarm. | - |
| MI-18 | low | stays | policy-check, admit | `src/agent_runner/profiling/requests.py` `is_operator` (70), `_capture` (136) | Whether a `process.profile` request is served: only the user's own request (no agent) of a user with the platform role `operator` in the verified platform log, and only one capture per target at a time. | - |
| MI-19 | low | stays | schedule, threshold | `src/agent_runner/retention/tasks.py` `run_retention` (57), `prune_all` (42), `PRUNERS` (29) | every 10 minutes the device runs its four pruners in batches, and prompt events whose delivery is final for a day are deleted (their delivery rows stay). | - |
| MI-23 | low | stays | admit, threshold, retry-policy | `src/agent_runner/orchestrator/journal.py` `Relays._answer` (174), `forward` (222), `Relays.spawn` (144) | That at most 16 relays of one session run at once (more are refused), bodies above 2 MiB and answers above 8 MiB are refused, and an answer to the guest is tried three times. | - |
| MI-34 | low | stays | fallback, choose | `src/agent_runner/profiles/session_request.py` `amend` (43), `knows_profiles` (29); `src/agent_runner/rules/session_request.py` `amend` (100-112) | Whether the guest gets the field `profile` (guest 0.4.0 and later) and `harness.personal_rules` (0.17.0 and later), or the older form (a harness line only; the rules quoted in the context). | - |
| MI-38 | low | stays | choose, fallback | `src/agent_runner/install/owner.py` `resolve` (100), `lookup` (48); `src/agent_runner/install/runnerctl.py` `runner_env` (28); `src/agent_runner/install/root.py` `enroll_pending` (191), `context` (224) | Which local account owns the runner (the recorded one, else the one of the request file, else the user at the screen), and the fixed settings of an own device: hub and root key from the signed manifest, `LOGIN_AUTOMATION=off`, `VM_PREFIX=dfx-`, `TEST_MODE=1` for an `http://` hub. | - |
| MI-42 | low | stays | measure-decide, threshold, local-state, retry-policy | `src/agent_runner/selfcheck/check.py` `SelfCheck.look` (238), `SelfCheck._decide` (267), `SelfCheck._threads` (232), `probe` (165); `src/agent_runner/selfcheck/tasks.py` `watch` (71), `_restart` (57) | That the daemon ends itself for a restart when it cannot start a thread or open a file, or holds more than 4 GiB, for a minute; at most three times an hour. | - |
| MQ-10 | low | stays | threshold, measure-decide | `src/agent_runner/ci/area.py` `Area._execute` (463-525), `Area._finish` (553) | kills the job when `timeout_seconds` passed, when the organization's credit is exhausted or on cancel; maps the exit to `passed`/`failed`/`timed_out`/`cancelled`/`error`; always deletes the VM. | - |
| MQ-19 | low | stays | choose, fallback, retry-policy | `src/agent_runner/ci/install.py` `_python` (918), `_free_id` (590), `_program_steps` (966), `_prune_steps` (1031), `_bootstrap` (1192) | the interpreter, the account ID, which program environments are kept, and the launchd reload retries. | - |
| MQ-41 | low | stays | admit, policy-check | `src/agent_runner/model/dfxkey.py` `verify_envelope` (172), `open_envelope` (199), `accept` (283), `org_key` (317), `platform_key` (337) | an envelope is taken only when it names this device and its KEM key, an organization it serves, and is signed by a platform device certified now. | - |
| MQ-45 | low | stays | schedule, threshold | `src/agent_runner/model/merge.py` `add` (86), `flush` (109), `mergeable` (69) | one usage item per session and 10 s, split at a change of model, origin, person, subscription or UTC day; `at` is the newest request's time. | - |
| SE-06 | low | stays | threshold, admit | `src/agent_runner/admission.py` `Admission.short` (532-540) | that a third macOS VM is refused (`macos`). | - |
| SE-07 | low | stays | retry-policy, threshold | `src/agent_runner/supervisor.py` `Supervisor._keep` (210-264), `SupervisorPolicy` (64-76) | when a failing daemon task is restarted (1 s doubling to 30 s), when the alarm `task_failing` is raised, and that the daemon ends itself for a new process when its own limits refuse it. | - |
| SE-12 | low | stays | fallback, choose | `src/agent_runner/subagents/guest_features.py` `current_guest`, `answer_for` (143-165, 356); `src/agent_runner/sessions/start.py` `without_speaker` (99); `src/agent_runner/prompts/speaker.py` `register` (328) | which form of a request or answer the guest of a VM gets, by the guest version of the VM's golden (for example a request once more without the sender line, an answer without newer fields, no hand-over while working). | - |
| SE-14 | low | stays | policy-check, admit | `src/agent_runner/sessions/service.py` `SessionService.reconcile`, `_owner_member`, `_refuse_owner` (145-203); `src/agent_runner/terminal/requests.py` `readable` (129) | that a session the hub lists is not started when the workgroup is not assigned to this device or the owner has no explicit access in the verified membership log, and that a terminal request is refused for a person who cannot read the workgroup. | - |
| SE-24 | low | stays | schedule, retry-policy | `src/agent_runner/sessions/gate.py` `StartGate.turn`; `src/agent_runner/sessions/lookahead.py` `Lookahead.look` / `dispatch`; `src/agent_runner/sessions/start.py` `Starter._start` (270-289) | that starts and resumes run all at once (a bound exists only as a brake, unset), that calls a session waits for overtake the rest of the VM's journal, and that a start is taken up again 3 times when the store gave no connection. | - |
| SE-26 | low | stays | policy-check | `src/agent_runner/prompts/verify.py` `check_route`, `open_prompt`; `src/agent_runner/prompts/consumers.py` `keep_prompt`; `src/agent_runner/prompts/deliver.py` `route_one`, `_unverified` (328-409) | that a prompt reaches a session only when the stored event is signed by an author with `wg:write`, addresses the task, and the hub's routing names a main session of exactly that task, workgroup and position. | - |
| SE-29 | low | stays | retry-policy, fallback | `src/agent_runner/prompts/deliver.py` `Deliverer.backoff` (261, renamed by develop #706, which also calls it from `telegram.inbound`), `_head` (596-602), `_guest_refused` (877), `loop` (1065) | when a hand-over is sent again (1-30 s backoff, again after 150 s without a result) and what the guest's refusal means (`state_conflict` kept, `not_found` routable again, anything else refused for good as `prompt_guest_refused`). | - |
| SE-48 | low | stays | policy-check | `src/agent_runner/operations/pipeline.py` `Pipeline._contradicted` (1048); `src/agent_runner/operations/executors.py` `ask_person`, `book_done`; `src/agent_runner/operations/results.py` `original_outcome`, `_attested_results`; `src/agent_runner/operations/consumers.py` `keep_result` | that an operation registered as rejected is never executed even when the hub answers `accepted`, that a subagent may not ask a person or book the task even when the hub accepted it, and that a duplicate's original or another device's commit counts only with the matching dedupe tag and the signed result event. | - |
| SE-49 | low | stays | retry-policy, threshold | `src/agent_runner/operations/pipeline.py` `Pipeline._deliver`, `_gone` (1289-1351), `_duplicate` (1252) | how long and how often an answer is offered to the guest, and when it is given up (VM not running, session ended or moved, guest unreachable for 120 s). | - |
| SE-55 | low | stays | threshold, schedule | `src/agent_runner/subagents/controller.py` `Subagents.tick`, `_runtime_exceeded` (459-519); `src/agent_runner/subagents/rules.py` `child_limits` | that a child running longer than the hub's `subagent_max_runtime_seconds` since its creation is failed `runtime_exceeded` and stopped; the unit's own `RuntimeMaxSec` is the second line. | - |
| SE-57 | low | stays | schedule | `src/agent_runner/subagents/turns.py` `Turns.instruct`, `_hand_over` (182-262); `src/agent_runner/subagents/instructions.py` `ahead`, `LIVE` | that instructions are handed over one per turn in the order their operations were created, and that a suspended child is resumed first (placement: SE-35). | - |
| SE-60 | low | stays | policy-check, threshold | `src/agent_runner/assignments/teardown.py` `removals`, `stale_keys`, `apply_assignments`, `revoke`; `src/agent_runner/assignments/tasks.py` `run_revocation`; `src/agent_runner/assignments/reconcile.py` `gate` | that sessions are stopped, VMs deleted and keys removed only when the verified log shows the unassignment, archive, removal or decertification, or when the hub refused the device's key for at least 60 s of repeated probes. | - |
| SE-62 | low | stays | policy-check, threshold | `src/agent_runner/reconcile/logs.py` `sync_logs`, `refresh_org`, `_divergence`; `src/agent_runner/reconcile/wraps.py` `check`, `sync_wraps`; `src/agent_runner/requests/service.py` `RequestService.verify`, `judge` (383-548) | that an org stops acting on a log rollback or fork, that a wrap or request is refused unless the verified log entitles its author and this device, and that a request older than its life (15 minutes; 12 hours for a terminal) or more than 120 s in the future is refused. | - |
| SE-63 | low | stays | schedule | `src/agent_runner/reconcile/engine.py` `Engine.loop`, `Engine.run_once` | that the desired state is fetched every 30 s, on every hint and after every reconnect, and in which order the steps run (a failed step halts the run). | - |
| VM-20 | low | stays | retry-policy, threshold | `src/agent_runner/vm/lima.py` `Lima.start` (352), `starts_at_once` (114) | at most one `limactl start` per CPU at once; three attempts when Lima's host agent came up late or exited. | - |
| VM-22 | low | stays | choose, fallback | `src/agent_runner/vm/pool.py` `Pool.take` (730); `src/agent_runner/vm/records.py` `take_pool` (213); `src/agent_runner/vm/lifecycle.py` `_new_vm` (1134) | the oldest pool VM first; one that does not answer in 2 s is deleted and the next tried; without one, a clone. | - |
| VM-23 | low | stays | policy-check | `src/agent_runner/vm/pool.py` `Provisioner._selftest` (591) | that a pool VM whose sandbox self-test fails or is missing after 300 s is deleted. | - |
| VM-28 | low | stays | local-state, policy-check | `src/agent_runner/vm/lifecycle.py` `VmManager.reconcile` (1739), `ensure_vm` (484) | rows without instance become `deleted`, half-made and non-running pool VMs and unknown `arp-` instances are deleted; a session start that waits 60 s for it fails. | - |
| VM-35 | low | stays | measure-decide | `src/agent_runner/vm/golden_switch.py` `GoldenSwitch._still_free` (389); `src/agent_runner/vm/lifecycle.py` `VmManager.active_agents` (445) | that a VM in which an agent unit of a live session runs is not stopped. | - |
| VM-40 | low | stays | policy-check | `src/agent_runner/vm/golden.py` `Builder._provision_and_check` (606), `Builder._smoke` (684), `Builder._wait_healthy` (737); `src/agent_runner/vm/lima.py` `Lima.check_version` (327) | that a build is refused for Lima < 2.3.0, Landlock ABI < 4, an agent CLI version other than the pin, automatic updates on, or a failed self-test or TUI start. | - |
| VM-47 | low | stays | choose, policy-check | `src/agent_runner/mac/manager.py` `Macs.mac_of` (794), `Macs.call` (763) | that a tool call with `target: "mac"` is resolved from the session that carried it, never from its arguments. | - |
| VM-49 | low | stays | policy-check | `src/agent_runner/mac/manager.py` `Macs.verify` (450), `Macs.ready` (524), `_await_confirmation` (502); `src/agent_runner/mac/records.py` `erased_since_use` (336) | a box becomes `free` only with a new host key the operator confirmed, a new generation, no account but the controller's, no `/workspace`, the helper present, screen sharing on loopback, and an erase its source confirmed since the last task. | - |
| VM-51 | low | stays | retry-policy, threshold | `src/agent_runner/mac/restore.py` `DfuRestore.start` (99), `DfuRestore.status` (116), `_restoring` (129) | waits 90 s for the ECID, ends a restore after 2 h, and starts a restore again that was lost in a restart. | - |
| VM-54 | low | stays | policy-check | `src/agent_runner/vnc/requests.py` `vnc_open` (212), `session_offer` (108); `src/agent_runner/mac/screen.py` `mac_offer` (90); `src/agent_runner/vnc/screens.py` `Screens.find` (49) | that only the owner's own identity (never an agent) and only the owner of the session's task gets a screen. | - |
| WV-11 | low | stays | choose | `src/agent_runner/workvm/manager.py` `WorkVms._free_slot` (1741) | which free slot account (Lima home) a new VM uses: the one with the fewest stopped VMs. | - |
| WV-18 | low | stays | admit, measure-decide | `src/agent_runner/workvm/manager.py` `WorkVms._check_lease` (3554); `service.py` `workvms_for` (767) | refuses `workvm_exec` and `workvm_browse` while the device has not reached the hub for longer than the failover time. | - |
| WV-20 | low | stays | measure-decide, threshold | `src/agent_runner/workvm/service.py` `Boundary` (347), `boundary_status` (323); `manager.py` `WorkVms.guard_pass` (2947); `firewall.py` `check` (601) | deletes every VM and pool entry when the host filter does not hold, and bears a missing watcher alone for 180 s. | - |
| WV-22 | low | stays | measure-decide, fallback, retry-policy | `src/agent_runner/workvm/service.py` `VolumeCheck` (561); `volume.py` `keep_in_place` (218); `manager.py` `WorkVms.volume_gone` (932), `WorkVms.instance_gone` (983); `shell.py` `_without_home` (129) | mounts the slot-home volume back, and holds every deletion decided on "absent" evidence until a fresh look. | - |
| WV-25 | low | stays | admit, measure-decide | `src/agent_runner/workvm/manager.py` `WorkVms._held_by` (2104), `WorkVms.release` (2092-2100), `WorkVms._delete` (2196) | answers `released: false, in_use` when a call, a start in flight or another live session's job uses the task VM. | - |
| WV-29 | low | stays | estimate, threshold | `src/agent_runner/workvm/accounts.py` `slot_count` (102); `service.py` `installed_slots` (485), `retired_slots` (512), `workvms_for` (666); `cli.py` `_retired` (546), `cmd_install` (518-523) | how many isolation accounts exist (RAM above the reserve times the overcommit, at most 250) and which accounts are retired; install kills their processes. | - |
| WV-34 | low | stays | threshold | `src/agent_runner/workvm/browser.py` `UPLOAD_BYTES` (101), `Browsers._upload` (528); `manager.py` `SYNC_LIMIT` (173); `sync.py` `MAX_BYTES` (83), `MAX_ENTRIES` (82) | 100 MiB per browser upload, 512 MiB and 100000 entries per workspace transfer. | - |
| WV-35 | low | stays | threshold, local-state | `src/agent_runner/workvm/browser_live.py` `LiveStreams._pace` (174), `LiveStreams._post` (225), `LiveStreams._stream` (154) | the byte budget as `min(hub kbps, BROWSER_LIVE_MAX_KBPS)`, the keepalive post every 10 s, and giving up after 30 s without a successful post; the frame rate, quality, width and the starting rate are RV-12. | - |
| WV-41 | low | stays | threshold, admit, local-state | `src/agent_runner/workvm/journal.py` `MAX_CALLS_PER_SESSION` (63), `Calls.spawn` (317-318) | refuses the 17th concurrent work VM or browser call of a session. | - |
| WV-43 | low | stays | local-state | `src/agent_runner/workvm/manager.py` `WorkVms.call` (3371-3378), `WorkVms._end` (2405), `WorkVms._settle_runs` (2388) | whether `workvm_output` of a job that died with its VM answers the reason or "no such job", and that a job the daemon does not know (after a restart) gets no final `workvm.run` event. | - |
| WV-45 | low | stays | schedule | `src/agent_runner/workvm/tasks.py` `run_workvm` (62), `run_workvm_health` (99), `INTERVAL` (31), `HEALTH_INTERVAL` (96) | that guard, browser idle, idle, pressure, slot, sweep and pool passes run every 60 s in that order, and health every 30 s. | - |
| WV-47 | low | stays | policy-check, local-state | `src/agent_runner/workvm/manager.py` `WorkVms.vault_items`, `WorkVms._vault`, `OLD_HELPER`; `src/agent_runner/workvm/testrun.py` `TestRuns._open_vault`; `src/agent_runner/workvm/jobs.py` `VAULT_HELPER`, `SSH_HELPER`, `helper_version`; `WorkVms._helper_at_least`, `WorkVms._ssh`, `OLD_SSH_HELPER` (ADR-904 stage S1d) | that vault items go only into a VM whose job helper places and masks them (helper version 6), and SSH keys only to a job whose helper relays an agent socket (helper version 7): a property of the VM on this device, read from the VM itself. | - |

## Areas

| Area | File | Items |
|---|---|---|
| CI, model access and quota | [ci-model-quota.md](runner-logic-inventory/ci-model-quota.md) | 52 |
| configuration, installation and small modules | [config-install.md](runner-logic-inventory/config-install.md) | 42 |
| contexts, sync, store, metrics and queries | [contexts.md](runner-logic-inventory/contexts.md) | 43 |
| credentials, logins, keys and organizations | [credentials.md](runner-logic-inventory/credentials.md) | 59 |
| GitHub, part A | [github-a.md](runner-logic-inventory/github-a.md) | 54 |
| GitHub, part B | [github-b.md](runner-logic-inventory/github-b.md) | 49 |
| guest agent and legacy modules | [guest.md](runner-logic-inventory/guest.md) | 36 |
| sessions, subagents, prompts and operations | [sessions.md](runner-logic-inventory/sessions.md) | 64 |
| VMs, Macs, screens and host | [vm-host.md](runner-logic-inventory/vm-host.md) | 57 |
| work VMs | [workvm.md](runner-logic-inventory/workvm.md) | 45 |
| additions for device code develop changed up to ffdd2a3 | [additions-develop-2.md](runner-logic-inventory/additions-develop-2.md) | 6 |
| additions for device code develop changed up to ceded4c | [additions-develop-3.md](runner-logic-inventory/additions-develop-3.md) | 5 |
| additions for device code develop changed up to 20cb08e | [additions-develop-4.md](runner-logic-inventory/additions-develop-4.md) | 1 |
| additions for device code develop changed up to 57c8c4a | [additions-develop-5.md](runner-logic-inventory/additions-develop-5.md) | 2 |
| additions for device code develop changed up to 35e617f | [additions-develop-6.md](runner-logic-inventory/additions-develop-6.md) | 17 |
| additions for device code develop added up to bfd6583 | [additions-develop-7.md](runner-logic-inventory/additions-develop-7.md) | 2 |
| additions for device code develop brought after the inventory | [additions-develop.md](runner-logic-inventory/additions-develop.md) | 4 |
| additions for the names the guard flags (guest) | [additions-guest.md](runner-logic-inventory/additions-guest.md) | 4 |
| additions of Review 2 | [additions-review.md](runner-logic-inventory/additions-review.md) | 12 |
| additions for the names the guard flags (runner) | [additions-runner.md](runner-logic-inventory/additions-runner.md) | 5 |
| additions of the sample check | [additions-sample.md](runner-logic-inventory/additions-sample.md) | 3 |
| additions for the runner settings | [additions-settings.md](runner-logic-inventory/additions-settings.md) | 1 |
| additions for the Telegram bridge | [additions-telegram.md](runner-logic-inventory/additions-telegram.md) | 14 |

## Modules

| Module | Items |
|---|---|
| `src/agent_cli/a38.py` | EB-01 |
| `src/agent_cli/a38_errors.py` | none - exception types only |
| `src/agent_cli/a38_guard.py` | EB-01 |
| `src/agent_cli/a38_job_adapters/__init__.py` | none - format: the names of the job adapters |
| `src/agent_cli/a38_job_adapters/commands.py` | none - format: validates the config of a commands job |
| `src/agent_cli/a38_job_adapters/common.py` | EB-01 |
| `src/agent_cli/a38_job_adapters/compose.py` | none - format: validates the config of a compose job |
| `src/agent_cli/a38_job_adapters/http_smoke.py` | none - format: validates the config of an HTTP smoke job |
| `src/agent_cli/a38_job_adapters/immutable.py` | none - format: validates the config of an immutable job |
| `src/agent_cli/a38_review.py` | GU-31 |
| `src/agent_cli/account_login.py` | GU-32, GU-36 |
| `src/agent_cli/keys.py` | none - signed text formats |
| `src/agent_cli/local_ci.py` | none - report block parsing |
| `src/agent_cli/object_ids.py` | none - format: the shape of a commit ID |
| `src/agent_cli/pg.py` | GU-33 |
| `src/agent_cli/pr_guard_config.py` | EB-01 |
| `src/agent_cli/readme_only.py` | GU-31 |
| `src/agent_cli/store.py` | none - exception type only |
| `src/agent_guest/__init__.py` | none - version constant only |
| `src/agent_guest/__main__.py` | none - command line entry |
| `src/agent_guest/api_routes/__init__.py` | none - empty file |
| `src/agent_guest/api_routes/health.py` | none - reachability probe |
| `src/agent_guest/api_routes/hooks.py` | none - route table only |
| `src/agent_guest/api_routes/mcp.py` | GU-07 |
| `src/agent_guest/api_routes/model.py` | GU-12 |
| `src/agent_guest/api_routes/orchestrator_mcp.py` | none - forwards to tool |
| `src/agent_guest/apisock.py` | none - local socket transport |
| `src/agent_guest/attach.py` | none - ssh/tmux mechanics |
| `src/agent_guest/authguard.py` | GU-08 |
| `src/agent_guest/capacity.py` | GU-14 |
| `src/agent_guest/catalog.py` | GU-09, GU-10 |
| `src/agent_guest/clock.py` | none - time and IDs |
| `src/agent_guest/config.py` | GU-16, GU-26, GU-29 |
| `src/agent_guest/contexts.py` | GU-21, GU-27, GU-35 |
| `src/agent_guest/contract_version.py` | none - version from files |
| `src/agent_guest/control.py` | GU-08, GU-21 |
| `src/agent_guest/control_routes/__init__.py` | none - empty file |
| `src/agent_guest/control_routes/assign.py` | none - carries out assignment |
| `src/agent_guest/control_routes/capture.py` | GU-26 |
| `src/agent_guest/control_routes/context.py` | GU-20, GU-27 |
| `src/agent_guest/control_routes/control.py` | GU-27 |
| `src/agent_guest/control_routes/credential.py` | none - hand-off slot only |
| `src/agent_guest/control_routes/draft_pr.py` | GU-22 |
| `src/agent_guest/control_routes/files.py` | none - carries out import/export |
| `src/agent_guest/control_routes/health.py` | none - reports state |
| `src/agent_guest/control_routes/hook_summary.py` | GU-26 |
| `src/agent_guest/control_routes/hooks.py` | GU-02, GU-03, GU-05 |
| `src/agent_guest/control_routes/journal.py` | none - journal transport |
| `src/agent_guest/control_routes/journal_checkpoint.py` | AG-03 |
| `src/agent_guest/control_routes/metrics.py` | none - reports metrics |
| `src/agent_guest/control_routes/notice.py` | none - hands out notice |
| `src/agent_guest/control_routes/orchestrator.py` | GU-28 |
| `src/agent_guest/control_routes/pending.py` | AG-01, GU-06 |
| `src/agent_guest/control_routes/pings.py` | none - stores hub pings |
| `src/agent_guest/control_routes/profile.py` | none - carries out request |
| `src/agent_guest/control_routes/prompts.py` | GU-18 |
| `src/agent_guest/control_routes/purge.py` | none - carries out the runner's `purge` of an ended session; `503` while journal records are not acknowledged protects data the runner still needs |
| `src/agent_guest/control_routes/sessions.py` | none - routes to manager |
| `src/agent_guest/control_routes/tools.py` | none - records a fact |
| `src/agent_guest/control_routes/turns.py` | GU-09, GU-19 |
| `src/agent_guest/control_routes/waiting.py` | GU-23 |
| `src/agent_guest/delivery.py` | GU-16, GU-17, GU-34 |
| `src/agent_guest/draftpr.py` | GU-22 |
| `src/agent_guest/driver.py` | GU-01, GU-02 |
| `src/agent_guest/fault.py` | GU-29 |
| `src/agent_guest/files.py` | GU-04, GU-26 |
| `src/agent_guest/fscrypt.py` | none - fscrypt v2 policies and keys of the session folders, carried out as the runner sends them (crypto) |
| `src/agent_guest/gateway.py` | GU-09, GU-10, GU-11, GU-12, GU-13, GU-14 |
| `src/agent_guest/gateway_credentials.py` | GU-10, GU-12 |
| `src/agent_guest/harness.py` | GU-01, GU-03, GU-24 |
| `src/agent_guest/hook_addons/__init__.py` | none - empty file |
| `src/agent_guest/hook_addons/draft_pr.py` | GU-22 |
| `src/agent_guest/hook_addons/file_changes.py` | none - reports written file |
| `src/agent_guest/hook_addons/idle.py` | none - reports turn end |
| `src/agent_guest/hook_addons/instruction_waiting.py` | GU-23 |
| `src/agent_guest/hook_addons/notice.py` | none - hands out notice |
| `src/agent_guest/hook_addons/pings.py` | none - hands out notice |
| `src/agent_guest/hook_summary.py` | GU-26 |
| `src/agent_guest/hooks.py` | GU-14, GU-19 |
| `src/agent_guest/journal.py` | GU-21 |
| `src/agent_guest/journalseal.py` | none - seals the guest journal's content under the session's journal key (crypto, format) |
| `src/agent_guest/limits.py` | GU-26 |
| `src/agent_guest/mcp.py` | AG-01, AG-02, GU-07 |
| `src/agent_guest/mcp_tools/__init__.py` | none - empty file |
| `src/agent_guest/mcp_tools/_forward/__init__.py` | AG-01 |
| `src/agent_guest/mcp_tools/browser_click.py` | none - one-line browser forwarder |
| `src/agent_guest/mcp_tools/browser_dialog.py` | none - one-line browser forwarder |
| `src/agent_guest/mcp_tools/browser_download.py` | none - one-line browser forwarder |
| `src/agent_guest/mcp_tools/browser_evaluate.py` | none - one-line browser forwarder |
| `src/agent_guest/mcp_tools/browser_hover.py` | none - one-line browser forwarder |
| `src/agent_guest/mcp_tools/browser_navigate.py` | none - one-line browser forwarder |
| `src/agent_guest/mcp_tools/browser_press.py` | none - one-line browser forwarder |
| `src/agent_guest/mcp_tools/browser_screenshot.py` | none - one-line browser forwarder |
| `src/agent_guest/mcp_tools/browser_scroll.py` | none - one-line browser forwarder |
| `src/agent_guest/mcp_tools/browser_select.py` | none - one-line browser forwarder |
| `src/agent_guest/mcp_tools/browser_snapshot.py` | none - one-line browser forwarder |
| `src/agent_guest/mcp_tools/browser_tabs.py` | none - one-line browser forwarder |
| `src/agent_guest/mcp_tools/browser_type.py` | none - one-line browser forwarder |
| `src/agent_guest/mcp_tools/browser_upload.py` | none - one-line browser forwarder |
| `src/agent_guest/mcp_tools/browser_wait.py` | none - one-line browser forwarder |
| `src/agent_guest/mcp_tools/dfx_debug.py` | GU-06 |
| `src/agent_guest/mcp_tools/get_context.py` | none - one-line read forwarder |
| `src/agent_guest/mcp_tools/get_metrics.py` | none - one-line read forwarder |
| `src/agent_guest/mcp_tools/get_notifications.py` | none - reads stored pings |
| `src/agent_guest/mcp_tools/get_operation.py` | none - forwards a read |
| `src/agent_guest/mcp_tools/get_subagent_result.py` | none - forwards a read |
| `src/agent_guest/mcp_tools/get_task.py` | none - forwards a read |
| `src/agent_guest/mcp_tools/get_task_messages.py` | none - one-line read forwarder |
| `src/agent_guest/mcp_tools/get_usage.py` | none - one-line read forwarder |
| `src/agent_guest/mcp_tools/get_whiteboard.py` | none - forwards a read |
| `src/agent_guest/mcp_tools/list_audit.py` | none - one-line read forwarder |
| `src/agent_guest/mcp_tools/list_members.py` | none - forwards a read |
| `src/agent_guest/mcp_tools/list_operations.py` | none - one-line read forwarder |
| `src/agent_guest/mcp_tools/list_tasks.py` | none - one-line read forwarder |
| `src/agent_guest/mcp_tools/list_workgroup_operations.py` | none - one-line read forwarder |
| `src/agent_guest/mcp_tools/list_workgroups.py` | none - one-line read forwarder |
| `src/agent_guest/mcp_tools/request_operation.py` | AG-01, GU-06, GU-22 |
| `src/agent_guest/mcp_tools/workvm_browse.py` | none - one-line work-VM forwarder |
| `src/agent_guest/mcp_tools/workvm_exec.py` | none - one-line work-VM forwarder |
| `src/agent_guest/mcp_tools/workvm_kill.py` | none - one-line work-VM forwarder |
| `src/agent_guest/mcp_tools/workvm_output.py` | none - one-line work-VM forwarder |
| `src/agent_guest/mcp_tools/workvm_status.py` | none - one-line work-VM forwarder |
| `src/agent_guest/mcp_tools/workvm_sync.py` | none - one-line work-VM forwarder |
| `src/agent_guest/memory.py` | none - own process memory |
| `src/agent_guest/metrics.py` | none - measures and reports |
| `src/agent_guest/ogg.py` | none - format: an Ogg page parser that reads the audio's length; `MAX_CRC_CANDIDATES` only bounds its CPU |
| `src/agent_guest/orchestrator.py` | DV-06, EC-04, GU-28, RV-07 |
| `src/agent_guest/peer.py` | none - socket owner lookup |
| `src/agent_guest/pings.py` | none - stores hub pings |
| `src/agent_guest/policy.py` | GU-01, GU-02, GU-04, GU-05 |
| `src/agent_guest/profiler.py` | RV-11 |
| `src/agent_guest/profiles.py` | GU-03, GU-06 |
| `src/agent_guest/prompts.py` | GU-18 |
| `src/agent_guest/registry.py` | none - module discovery only |
| `src/agent_guest/routing.py` | GU-14 |
| `src/agent_guest/sandbox/__init__.py` | none - empty file |
| `src/agent_guest/sandbox/landlock.py` | none - own kernel enforcement |
| `src/agent_guest/sandbox/probe.py` | none - self-test probe |
| `src/agent_guest/sandbox/selftest.py` | none - self-test, reports |
| `src/agent_guest/sandbox/settings.py` | GU-01, GU-04, GU-19 |
| `src/agent_guest/sandbox/unit.py` | GU-25 |
| `src/agent_guest/scanner.py` | GU-26 |
| `src/agent_guest/schema.py` | none - schema validator only |
| `src/agent_guest/server.py` | GU-14 |
| `src/agent_guest/sessions.py` | GU-15, GU-20, GU-24, GU-25, GU-30, RV-08 |
| `src/agent_guest/skills.py` | AD-04 |
| `src/agent_guest/state.py` | none - carries out assignment |
| `src/agent_guest/ticker.py` | none - thread scheduling mechanic |
| `src/agent_guest/tmux.py` | none - tmux mechanics |
| `src/agent_guest/toolsready.py` | none - records a fact |
| `src/agent_guest/transcribe.py` | EC-01, EC-02 |
| `src/agent_guest/transcript.py` | AG-04, GU-26 |
| `src/agent_guest/waiting.py` | GU-23 |
| `src/agent_runner/__init__.py` | none - version constant only |
| `src/agent_runner/__main__.py` | none - entry point only |
| `src/agent_runner/admission.py` | SE-01, SE-02, SE-03, SE-04, SE-05, SE-06 |
| `src/agent_runner/assignments/__init__.py` | none - empty |
| `src/agent_runner/assignments/reconcile.py` | SE-60 |
| `src/agent_runner/assignments/tasks.py` | SE-60 |
| `src/agent_runner/assignments/teardown.py` | SE-60 |
| `src/agent_runner/billing/__init__.py` | none - empty package marker |
| `src/agent_runner/billing/meter.py` | CR-35, CR-36 |
| `src/agent_runner/billing/pause.py` | CR-37, CR-38 |
| `src/agent_runner/billing/reconcile.py` | CR-37 |
| `src/agent_runner/billing/state.py` | CR-39 |
| `src/agent_runner/billing/tasks.py` | CR-35 |
| `src/agent_runner/bulkio.py` | none - process thread mechanics |
| `src/agent_runner/catchup/__init__.py` | none - empty |
| `src/agent_runner/catchup/plan.py` | SE-61 |
| `src/agent_runner/catchup/reconcile.py` | SE-61 |
| `src/agent_runner/cfpages/__init__.py` | none - docstring only |
| `src/agent_runner/cfpages/access.py` | CR-43 |
| `src/agent_runner/cfpages/blake3.py` | none - hash function only |
| `src/agent_runner/cfpages/client.py` | CR-45 |
| `src/agent_runner/cfpages/executors.py` | CR-44, CR-45 |
| `src/agent_runner/cfpages/files.py` | CR-46 |
| `src/agent_runner/cfpages/op_prechecks.py` | CR-43 |
| `src/agent_runner/ci/__init__.py` | none - docstring only |
| `src/agent_runner/ci/aggregate.py` | MQ-11 |
| `src/agent_runner/ci/area.py` | EA-03, MQ-04, MQ-07, MQ-08, MQ-09, MQ-10, MQ-15, MQ-16, MQ-17 |
| `src/agent_runner/ci/attribution.py` | MQ-03 |
| `src/agent_runner/ci/bounds.py` | MQ-05 |
| `src/agent_runner/ci/build.py` | none - the one fixed build command of ADR-865 section 3 (format) |
| `src/agent_runner/ci/controller.py` | DW-01, MQ-01, MQ-03, MQ-05, MQ-06, MQ-07, MQ-08, MQ-09, MQ-11, MQ-12, MQ-13, MQ-18 |
| `src/agent_runner/ci/definition.py` | MQ-06 |
| `src/agent_runner/ci/github.py` | DW-01, MQ-01, MQ-07, MQ-13 |
| `src/agent_runner/ci/install.py` | MQ-19, MQ-20 |
| `src/agent_runner/ci/link.py` | none - local socket transport |
| `src/agent_runner/ci/links.py` | MQ-04 |
| `src/agent_runner/ci/migrations.py` | MQ-14 |
| `src/agent_runner/ci/publish.py` | none - checks the format of an image archive and pushes it by the registry protocol (format, transport) |
| `src/agent_runner/ci/repos.py` | ED-02, MQ-01, MQ-02 |
| `src/agent_runner/ci/setup.py` | MQ-17 |
| `src/agent_runner/ci/tasks.py` | MQ-15, MQ-16 |
| `src/agent_runner/cli.py` | MI-10 |
| `src/agent_runner/config.py` | AM-01, CR-27, CR-28, CR-29, CT-37, EB-02, GA-15, GA-26, MI-01, MI-02, MI-03, MI-04, MI-05, MI-06, MI-07, MI-08, MI-09, MI-10, MI-11, MI-12, MI-13, MI-14, MQ-24, VM-50 |
| `src/agent_runner/contexts/__init__.py` | none - empty file |
| `src/agent_runner/contexts/archive.py` | CT-07, CT-20 |
| `src/agent_runner/contexts/cache.py` | none - file I/O only |
| `src/agent_runner/contexts/checkpoint.py` | CT-01, CT-02, CT-03, CT-04, CT-05, CT-06, CT-07, CT-10, CT-12, CT-13, DW-05 |
| `src/agent_runner/contexts/env.py` | CT-01, CT-03, CT-13, CT-14, DW-05 |
| `src/agent_runner/contexts/gitpart.py` | CT-08, CT-09 |
| `src/agent_runner/contexts/gittree.py` | CT-24 |
| `src/agent_runner/contexts/involvement.py` | CT-22 |
| `src/agent_runner/contexts/logs.py` | CT-10, CT-11 |
| `src/agent_runner/contexts/offload.py` | CT-02 |
| `src/agent_runner/contexts/outcomes.py` | CT-23 |
| `src/agent_runner/contexts/prlinks.py` | CT-21 |
| `src/agent_runner/contexts/restore.py` | CT-14, CT-15, CT-16, CT-17, CT-18, CT-19, DV-04 |
| `src/agent_runner/contexts/session_request.py` | none - registers the amender |
| `src/agent_runner/contexts/session_state.py` | CT-01, CT-16 |
| `src/agent_runner/contexts/shutdown.py` | none - ends own workers |
| `src/agent_runner/contexts/store.py` | CT-01, CT-04, CT-05, CT-12, CT-15, CT-16, CT-21, CT-22, DV-04 |
| `src/agent_runner/contexts/tasks.py` | CT-02, CT-23 |
| `src/agent_runner/contexts/vm_retire.py` | CT-05 |
| `src/agent_runner/credentials/__init__.py` | none - empty package marker |
| `src/agent_runner/credentials/acting.py` | CR-01, CR-02, CR-03, CR-04 |
| `src/agent_runner/credentials/cache.py` | CR-05, CR-06, CR-07 |
| `src/agent_runner/credentials/hints.py` | none - carries hub hint |
| `src/agent_runner/credentials/identities.py` | CR-08, CR-09, CR-10 |
| `src/agent_runner/credentials/reconcile.py` | none - carries `credentials_changed` |
| `src/agent_runner/credentials/released.py` | CR-13 |
| `src/agent_runner/credentials/session_state.py` | CR-01 |
| `src/agent_runner/credentials/subscriptions.py` | CR-09, CR-11, CR-12 |
| `src/agent_runner/crypto/__init__.py` | none - docstring only |
| `src/agent_runner/crypto/accesskey.py` | none - format and signatures |
| `src/agent_runner/crypto/aead.py` | none - AES-GCM primitive |
| `src/agent_runner/crypto/agent.py` | none - format and signatures |
| `src/agent_runner/crypto/agents/__init__.py` | none - docstring only |
| `src/agent_runner/crypto/agents/vectors.py` | none - test vectors only |
| `src/agent_runner/crypto/attachment.py` | none - format, contract bounds |
| `src/agent_runner/crypto/browserframe.py` | none - format, contract bounds |
| `src/agent_runner/crypto/bundle.py` | none - format only |
| `src/agent_runner/crypto/central.py` | none - crypto: byte copy of the hub's central-certificate check (ADR-538 P1), no caller on the device |
| `src/agent_runner/crypto/context.py` | none - format, contract bounds |
| `src/agent_runner/crypto/contexts/__init__.py` | none - empty package marker |
| `src/agent_runner/crypto/contexts/vectors.py` | none - test vectors only |
| `src/agent_runner/crypto/credential.py` | none - format (`KINDS` list) |
| `src/agent_runner/crypto/dedupe.py` | CR-58 |
| `src/agent_runner/crypto/encoding.py` | none - encodings only |
| `src/agent_runner/crypto/enroll.py` | none - signed text only |
| `src/agent_runner/crypto/errors.py` | none - error codes |
| `src/agent_runner/crypto/event.py` | none - format, contract bounds |
| `src/agent_runner/crypto/fields.py` | none - field checks |
| `src/agent_runner/crypto/hpke.py` | none - HPKE primitive |
| `src/agent_runner/crypto/identity.py` | none - proof and code format |
| `src/agent_runner/crypto/ids.py` | none - UUIDv7 only |
| `src/agent_runner/crypto/invite.py` | none - code and package format |
| `src/agent_runner/crypto/kdf.py` | none - key derivations |
| `src/agent_runner/crypto/keys.py` | none - key formats, verification |
| `src/agent_runner/crypto/log/__init__.py` | none - docstring only |
| `src/agent_runner/crypto/log/batch.py` | CR-59 |
| `src/agent_runner/crypto/log/catchup.py` | CR-57 |
| `src/agent_runner/crypto/log/entries.py` | none - entry formats, hashes |
| `src/agent_runner/crypto/log/events.py` | CR-56 |
| `src/agent_runner/crypto/log/platform.py` | CR-55 |
| `src/agent_runner/crypto/log/rotation.py` | CR-55, CR-59 |
| `src/agent_runner/crypto/log/state.py` | CR-55 |
| `src/agent_runner/crypto/log/vectors.py` | none - test vectors only |
| `src/agent_runner/crypto/log/verify.py` | CR-55 |
| `src/agent_runner/crypto/log/wraps.py` | CR-57 |
| `src/agent_runner/crypto/method.py` | none - signed text only |
| `src/agent_runner/crypto/methods/__init__.py` | none - docstring only |
| `src/agent_runner/crypto/methods/vectors.py` | none - test vectors only |
| `src/agent_runner/crypto/opaque.py` | none - OPAQUE protocol wrapper |
| `src/agent_runner/crypto/platformkey.py` | CR-52, CR-53 |
| `src/agent_runner/crypto/prnotice.py` | none - sealed notice format |
| `src/agent_runner/crypto/recovery.py` | none - code and proof format |
| `src/agent_runner/crypto/request.py` | none - envelope format |
| `src/agent_runner/crypto/runlog.py` | none - format, contract bounds |
| `src/agent_runner/crypto/signed.py` | none - sealed object shape |
| `src/agent_runner/crypto/storage.py` | none - local sealing only |
| `src/agent_runner/crypto/vault.py` | none - copy of the hub's vault item record format (crypto, format) |
| `src/agent_runner/crypto/vectors.py` | none - test vectors only |
| `src/agent_runner/crypto/wrap.py` | none - wrap format only |
| `src/agent_runner/dfxdebug/__init__.py` | none - docstring only |
| `src/agent_runner/dfxdebug/access.py` | CR-32 |
| `src/agent_runner/dfxdebug/client.py` | none - transport, 30 s timeout |
| `src/agent_runner/dfxdebug/dto.py` | CR-34 |
| `src/agent_runner/dfxdebug/executors.py` | CR-34 |
| `src/agent_runner/dfxdebug/limits.py` | CR-33 |
| `src/agent_runner/dfxdebug/op_prechecks.py` | CR-32, CR-33 |
| `src/agent_runner/dfxkeys/__init__.py` | none - docstring only |
| `src/agent_runner/dfxkeys/issuer.py` | CR-27, CR-28, CR-29, CR-30, CR-31 |
| `src/agent_runner/dfxkeys/openrouter.py` | CR-31 |
| `src/agent_runner/dfxkeys/reconcile.py` | CR-27 |
| `src/agent_runner/dfxkeys/tasks.py` | CR-30 |
| `src/agent_runner/doctor/__init__.py` | none - empty file |
| `src/agent_runner/doctor/checks.py` | MI-40, MI-41, RV-05 |
| `src/agent_runner/doctor/cli.py` | MI-40, MI-41 |
| `src/agent_runner/encoding.py` | none - base64url coding only |
| `src/agent_runner/enroll/__init__.py` | none - empty package marker |
| `src/agent_runner/enroll/cli.py` | CR-54 |
| `src/agent_runner/enroll/org.py` | CR-54 |
| `src/agent_runner/enroll/platform.py` | CR-54 |
| `src/agent_runner/errors.py` | none - error type only |
| `src/agent_runner/failplace.py` | none - log and alarm formatting (`PassAlarm.CLEAN_PASSES` only debounces a log alarm) |
| `src/agent_runner/files.py` | MI-15 |
| `src/agent_runner/github/__init__.py` | none - empty file |
| `src/agent_runner/github/a38.py` | GA-01 |
| `src/agent_runner/github/access.py` | GA-30, GA-29 |
| `src/agent_runner/github/actions.py` | GA-02, GA-03 |
| `src/agent_runner/github/app.py` | GA-04, GA-05 |
| `src/agent_runner/github/app_form.py` | GA-22 |
| `src/agent_runner/github/approval_gate.py` | EB-01, EB-02, EB-03 |
| `src/agent_runner/github/approval_policy.py` | EB-01, EB-02 |
| `src/agent_runner/github/archives.py` | GA-06 |
| `src/agent_runner/github/artefacts.py` | GA-07 |
| `src/agent_runner/github/branches.py` | GA-08 |
| `src/agent_runner/github/bundle.py` | GA-09, GA-10 |
| `src/agent_runner/github/checkout.py` | GA-09, GA-10, GA-11 |
| `src/agent_runner/github/client.py` | DW-02, GA-12, GA-13, GA-14, GA-15 |
| `src/agent_runner/github/comments.py` | GA-01 |
| `src/agent_runner/github/commit.py` | GA-16, GA-17, GA-18, GA-19, GA-20, GA-21, GA-22 |
| `src/agent_runner/github/connect_store.py` | GA-23 |
| `src/agent_runner/github/connection.py` | GA-24 |
| `src/agent_runner/github/device_flow.py` | GA-25, GA-26, GA-27, GA-28 |
| `src/agent_runner/github/events.py` | DW-02, DW-03 |
| `src/agent_runner/github/executors.py` | none - registry table only (it fixes which `github.*` types this device executes; the routing is ADR-538 P1/P4) |
| `src/agent_runner/github/fork.py` | GA-29 |
| `src/agent_runner/github/gitobj.py` | none - hashing and parsing |
| `src/agent_runner/github/gitwire.py` | none - wire parsing only |
| `src/agent_runner/github/heavy.py` | none - docstring only, removed |
| `src/agent_runner/github/hints.py` | none - routes the content-free hint `github_events` to the feed task |
| `src/agent_runner/github/identity.py` | GA-30, GA-31, GA-32, GA-33, GA-34, GA-35, GA-36 |
| `src/agent_runner/github/issues.py` | GA-37 |
| `src/agent_runner/github/joblogs.py` | GA-03 |
| `src/agent_runner/github/keeper.py` | DW-04, GA-38, GA-39, GA-40, GA-41, GA-42, GA-43, GA-44 |
| `src/agent_runner/github/keeper_migrations.py` | DY-01, GA-45 |
| `src/agent_runner/github/listing.py` | GA-46 |
| `src/agent_runner/github/merge.py` | DW-03, DY-01, DY-02, GA-47, GA-48, GA-49, GA-50 |
| `src/agent_runner/github/merge3.py` | GA-51 |
| `src/agent_runner/github/merge_base.py` | GA-52, GA-53, GA-54 |
| `src/agent_runner/github/merge_commit.py` | GB-01 |
| `src/agent_runner/github/merge_prep.py` | GB-02, GB-03 |
| `src/agent_runner/github/migration_numbers.py` | DY-01, GB-04 |
| `src/agent_runner/github/moved_target.py` | GB-05, GB-06, GB-07, GB-08 |
| `src/agent_runner/github/op_prechecks.py` | none - registry table only |
| `src/agent_runner/github/operator.py` | GB-09, GB-10, GB-11 |
| `src/agent_runner/github/operator_audit.py` | GB-12 |
| `src/agent_runner/github/ops.py` | GB-13, GB-14, GB-15, GB-16 |
| `src/agent_runner/github/pages.py` | GB-17 |
| `src/agent_runner/github/people.py` | GB-18 |
| `src/agent_runner/github/precheck.py` | GB-19, GB-20 |
| `src/agent_runner/github/pull_list.py` | GB-17 |
| `src/agent_runner/github/pull_status.py` | GB-04, GB-21, GB-22 |
| `src/agent_runner/github/pull_update.py` | none - carries out parameters |
| `src/agent_runner/github/pullbatch.py` | none - batches the keeper's GitHub reads, transport |
| `src/agent_runner/github/pulls.py` | GB-17, GB-23, GB-24, GB-25 |
| `src/agent_runner/github/push.py` | GB-17, GB-26, GB-27 |
| `src/agent_runner/github/quota.py` | DW-02, GB-28, GB-29, GB-30 |
| `src/agent_runner/github/reach.py` | GB-31 |
| `src/agent_runner/github/rebase.py` | GB-32, GB-33 |
| `src/agent_runner/github/reconcile.py` | GB-34, GB-35 |
| `src/agent_runner/github/repos.py` | GB-17, GB-36 |
| `src/agent_runner/github/requests.py` | none - handler registry only |
| `src/agent_runner/github/revoke.py` | GB-34 |
| `src/agent_runner/github/selection.py` | GB-35 |
| `src/agent_runner/github/signing.py` | none - cryptography and formatting |
| `src/agent_runner/github/snapshot.py` | GB-37, GB-38, RV-06 |
| `src/agent_runner/github/tarsafe.py` | GB-39 |
| `src/agent_runner/github/tasks.py` | GB-12, GB-40 |
| `src/agent_runner/github/text_gate.py` | GB-41, GB-43 |
| `src/agent_runner/github/text_rules.py` | GB-42 |
| `src/agent_runner/github/vendor_names.py` | GB-43 |
| `src/agent_runner/github/watch.py` | DW-04, GB-44, GB-45, GB-46, GB-47, GB-48, GB-49 |
| `src/agent_runner/guestlink/__init__.py` | none - docstring only |
| `src/agent_runner/guestlink/client.py` | none - transport and parsing |
| `src/agent_runner/guestlink/cursor.py` | none - cursor persistence only |
| `src/agent_runner/guestlink/errors.py` | none - error classes only |
| `src/agent_runner/guestlink/reader.py` | none - transport loop only |
| `src/agent_runner/handover/__init__.py` | none - package docstring only |
| `src/agent_runner/handover/ci.py` | EA-04 |
| `src/agent_runner/handover/objects.py` | none - packs, seals and verifies the handed object (format, crypto) |
| `src/agent_runner/handover/reconcile.py` | none - routes the hub's `handed_runs` and `ci_handovers` to the take and the CI handover; a device without a CI area reports `gone` (physics) |
| `src/agent_runner/handover/runs.py` | EA-01, EA-02, SE-45 |
| `src/agent_runner/hardware.py` | none - reports name proposal |
| `src/agent_runner/host.py` | none - host injection seams |
| `src/agent_runner/httpshare.py` | none - shared transport (`GUEST_TRANSPORTS` is a memory bound) |
| `src/agent_runner/identity.py` | CR-54 |
| `src/agent_runner/inbox/__init__.py` | none - empty file |
| `src/agent_runner/inbox/connect.py` | none - connect hook only |
| `src/agent_runner/inbox/dispatch.py` | none - consumer registry only |
| `src/agent_runner/inbox/hints.py` | none - wakes pull loop |
| `src/agent_runner/inbox/pull.py` | AR-01, MI-16 |
| `src/agent_runner/inbox/tasks.py` | none - starts pull loop |
| `src/agent_runner/install/__init__.py` | none - docstring only |
| `src/agent_runner/install/admin.py` | none - fixed administrator script |
| `src/agent_runner/install/build.py` | none - release build tool (runs at the release operator, not in the daemon) |
| `src/agent_runner/install/daemons.py` | MI-36 |
| `src/agent_runner/install/hosttools.py` | MI-39 |
| `src/agent_runner/install/layout.py` | none - path constants only |
| `src/agent_runner/install/owner.py` | MI-38 |
| `src/agent_runner/install/preflight.py` | MI-37 |
| `src/agent_runner/install/release.py` | none - signature and manifest checks (`FEED_MAX_DAYS` is part of the signed-feed check, zero trust) |
| `src/agent_runner/install/release_keys.py` | none - trust anchor list (zero trust, stays) |
| `src/agent_runner/install/root.py` | MI-36, MI-38 |
| `src/agent_runner/install/runnerctl.py` | MI-35, MI-38 |
| `src/agent_runner/install/state.py` | MI-35 |
| `src/agent_runner/install/system.py` | none - host calls (`RUN_TIMEOUT_S`, `FETCH_TIMEOUT_S` are transport) |
| `src/agent_runner/install/update.py` | MI-35 |
| `src/agent_runner/lifecycle.py` | none - own process lifecycle |
| `src/agent_runner/login/__init__.py` | none - empty package marker |
| `src/agent_runner/login/automation.py` | CR-20 |
| `src/agent_runner/login/capture.py` | none - helper script only |
| `src/agent_runner/login/full_login.py` | CR-22 |
| `src/agent_runner/login/mailcode.py` | CR-24 |
| `src/agent_runner/login/pages.py` | CR-25 |
| `src/agent_runner/login/profile.py` | CR-26 |
| `src/agent_runner/login/pty.py` | none - PTY process mechanics |
| `src/agent_runner/login/relay.py` | CR-21 |
| `src/agent_runner/login/requests.py` | CR-14, CR-15, CR-16, CR-17, CR-18, CR-19 |
| `src/agent_runner/login/sandbox.py` | CR-17 |
| `src/agent_runner/login/screen.py` | none - terminal emulation only |
| `src/agent_runner/login/setup_token.py` | none - screen parsing only |
| `src/agent_runner/login/unattended.py` | CR-23 |
| `src/agent_runner/logstamp.py` | none - log transport (`MAX_PENDING`, `CLOSE_S` only protect memory and exit) |
| `src/agent_runner/loki/__init__.py` | none - package docstring only |
| `src/agent_runner/loki/access.py` | EB-04 |
| `src/agent_runner/loki/claims.py` | EB-06 |
| `src/agent_runner/loki/executors.py` | EB-04 |
| `src/agent_runner/loki/op_prechecks.py` | EB-04 |
| `src/agent_runner/loki/reads.py` | EB-04, EB-06 |
| `src/agent_runner/loki/window.py` | EB-05 |
| `src/agent_runner/mac/__init__.py` | none - docstring only |
| `src/agent_runner/mac/billing_vms.py` | VM-53 |
| `src/agent_runner/mac/box.py` | none - SSH transport, parsing |
| `src/agent_runner/mac/capacity.py` | none - reports counters only |
| `src/agent_runner/mac/cli.py` | VM-49, VM-55 |
| `src/agent_runner/mac/erase.py` | none - protocol and dataclass |
| `src/agent_runner/mac/executors.py` | none - carries out operation |
| `src/agent_runner/mac/manager.py` | RV-04, VM-41, VM-42, VM-43, VM-44, VM-45, VM-46, VM-47, VM-48, VM-49 |
| `src/agent_runner/mac/mdm.py` | VM-50 |
| `src/agent_runner/mac/reconcile.py` | VM-44, VM-46 |
| `src/agent_runner/mac/records.py` | VM-41, VM-46, VM-49 |
| `src/agent_runner/mac/requests.py` | VM-52 |
| `src/agent_runner/mac/restore.py` | VM-48, VM-51 |
| `src/agent_runner/mac/screen.py` | VM-54 |
| `src/agent_runner/mac/service.py` | VM-44, VM-48 |
| `src/agent_runner/mac/session_state.py` | VM-46 |
| `src/agent_runner/mac/tasks.py` | VM-45 |
| `src/agent_runner/mail/__init__.py` | none - docstring only |
| `src/agent_runner/mail/executors.py` | CR-42 |
| `src/agent_runner/mail/mailboxes.py` | CR-40, CR-41 |
| `src/agent_runner/mail/reader.py` | CR-42 |
| `src/agent_runner/metrics/__init__.py` | none - empty file |
| `src/agent_runner/metrics/counters.py` | CT-37 |
| `src/agent_runner/metrics/cpu.py` | none - measures the CPU of every VM and reports it (physics, format) |
| `src/agent_runner/metrics/device.py` | none - measures own host |
| `src/agent_runner/metrics/loopwatch.py` | none - watches own process |
| `src/agent_runner/metrics/memory.py` | CT-34 |
| `src/agent_runner/metrics/outbox.py` | CT-36 |
| `src/agent_runner/metrics/parsers.py` | none - parsing only |
| `src/agent_runner/metrics/probes.py` | none - runs probe commands |
| `src/agent_runner/metrics/sampler.py` | CT-34, CT-35, CT-37 |
| `src/agent_runner/metrics/session.py` | none - measuring and reporting |
| `src/agent_runner/metrics/snapshot.py` | none - data classes only |
| `src/agent_runner/metrics/tasks.py` | AR-03 |
| `src/agent_runner/metrics/textfile.py` | CT-37 |
| `src/agent_runner/metrics/vm.py` | none - measures own VMs |
| `src/agent_runner/metrics/vmdisk.py` | CT-35 |
| `src/agent_runner/metrics/workvm.py` | CT-34 |
| `src/agent_runner/model/__init__.py` | none - empty file |
| `src/agent_runner/model/access.py` | DV-01, DV-02, DV-03, EB-06, MQ-21, MQ-22, MQ-23, MQ-27, MQ-30, MQ-33, MQ-38, MQ-40, MQ-43, MQ-44 |
| `src/agent_runner/model/catalog.py` | MQ-30, MQ-31 |
| `src/agent_runner/model/dfxkey.py` | MQ-41 |
| `src/agent_runner/model/fallback.py` | MQ-34, MQ-35, MQ-36 |
| `src/agent_runner/model/gateways.py` | DV-03, MQ-29, MQ-38, MQ-39, MQ-40, MQ-51 |
| `src/agent_runner/model/hosted.py` | MQ-42 |
| `src/agent_runner/model/journal.py` | none - handler registration only |
| `src/agent_runner/model/limits.py` | MQ-23, MQ-28, MQ-29, MQ-32 |
| `src/agent_runner/model/merge.py` | MQ-45 |
| `src/agent_runner/model/operator.py` | MQ-24, MQ-25, MQ-26, MQ-27 |
| `src/agent_runner/model/ordered.py` | MQ-33 |
| `src/agent_runner/model/orders.py` | none - parsing of the hub's access order |
| `src/agent_runner/model/pauses.py` | MQ-33, MQ-34 |
| `src/agent_runner/model/policy.py` | EB-06, MQ-22, MQ-44 |
| `src/agent_runner/model/provision.py` | MQ-23, MQ-30, MQ-40 |
| `src/agent_runner/model/reconcile.py` | MQ-34, MQ-38 |
| `src/agent_runner/model/retry.py` | AD-01, MQ-35, MQ-37 |
| `src/agent_runner/model/revocation.py` | MQ-32, MQ-36 |
| `src/agent_runner/model/selection.py` | MQ-21, MQ-30 |
| `src/agent_runner/model/served.py` | MQ-46 |
| `src/agent_runner/model/session_request.py` | MQ-33 |
| `src/agent_runner/model/session_state.py` | MQ-37 |
| `src/agent_runner/model/tasks.py` | MQ-34, MQ-37, MQ-38 |
| `src/agent_runner/model/uncounted.py` | MQ-40 |
| `src/agent_runner/model/usage.py` | DV-03, MQ-31, MQ-46 |
| `src/agent_runner/modes/__init__.py` | none - docstring only |
| `src/agent_runner/modes/drivers.py` | MI-25, MI-26, MI-27 |
| `src/agent_runner/modes/executors.py` | none - forwards outcome to hub (maps the hub's refusals) |
| `src/agent_runner/modes/op_prechecks.py` | MI-28 |
| `src/agent_runner/modes/quote.py` | MI-28 |
| `src/agent_runner/modes/reconcile.py` | MI-25, MI-29 |
| `src/agent_runner/modes/session_request.py` | none - formats hub's modes |
| `src/agent_runner/modes/state.py` | MI-29 |
| `src/agent_runner/operations/__init__.py` | none - empty |
| `src/agent_runner/operations/checks.py` | SE-40 |
| `src/agent_runner/operations/cli.py` | SE-51 |
| `src/agent_runner/operations/consumers.py` | SE-41, SE-48 |
| `src/agent_runner/operations/dedupe.py` | SE-50 |
| `src/agent_runner/operations/drain.py` | SE-51 |
| `src/agent_runner/operations/executors.py` | SE-48 |
| `src/agent_runner/operations/extensions.py` | SE-42 |
| `src/agent_runner/operations/journal.py` | SE-33 |
| `src/agent_runner/operations/pipeline.py` | EA-02, SE-40, SE-42, SE-43, SE-44, SE-45, SE-46, SE-47, SE-48, SE-49, SE-51 |
| `src/agent_runner/operations/records.py` | SE-50 |
| `src/agent_runner/operations/register.py` | SE-50 |
| `src/agent_runner/operations/results.py` | SE-48 |
| `src/agent_runner/operations/rules.py` | SE-40 |
| `src/agent_runner/operations/settings.py` | SE-41 |
| `src/agent_runner/operations/stored.py` | none - crypto only |
| `src/agent_runner/operations/tasks.py` | none - listener wiring only |
| `src/agent_runner/orchestrator/__init__.py` | none - docstring only |
| `src/agent_runner/orchestrator/env.py` | none - collaborators (`RELAY_TIMEOUT_S` is a transport timeout) |
| `src/agent_runner/orchestrator/hints.py` | none - wakes reconcile only |
| `src/agent_runner/orchestrator/journal.py` | MI-21, MI-23 |
| `src/agent_runner/orchestrator/moves.py` | MI-22 |
| `src/agent_runner/orchestrator/reconcile.py` | none - runs hub's items in order |
| `src/agent_runner/orchestrator/scope.py` | MI-21 |
| `src/agent_runner/orchestrator/store.py` | MI-24 |
| `src/agent_runner/orchestrator/vm_retire.py` | MI-22 |
| `src/agent_runner/orchestrator/work.py` | MI-20, MI-24 |
| `src/agent_runner/orgs/__init__.py` | none - empty package marker |
| `src/agent_runner/orgs/audit.py` | none - reports refusals only |
| `src/agent_runner/orgs/book.py` | CR-47, CR-48, CR-49, RV-03 |
| `src/agent_runner/orgs/db.py` | none - store session helper |
| `src/agent_runner/orgs/keys.py` | CR-50 |
| `src/agent_runner/pings/__init__.py` | none - empty file |
| `src/agent_runner/pings/hints.py` | none - wakes reconcile only |
| `src/agent_runner/pings/journal.py` | none - records delivery, audits |
| `src/agent_runner/pings/note.py` | ED-01 |
| `src/agent_runner/pings/op_finished.py` | MI-17 |
| `src/agent_runner/pings/reconcile.py` | none - stores hub's pings (the scope filter to own live sessions is carrying out) |
| `src/agent_runner/pings/send.py` | MI-17 |
| `src/agent_runner/pings/subagent_finished.py` | MI-17 |
| `src/agent_runner/pings/wake.py` | ED-01 |
| `src/agent_runner/platformjoin/__init__.py` | none - docstring only |
| `src/agent_runner/platformjoin/reconcile.py` | CR-51 |
| `src/agent_runner/platformkey/__init__.py` | none - empty package marker |
| `src/agent_runner/platformkey/reconcile.py` | CR-52 |
| `src/agent_runner/platformkey/sync.py` | CR-52, CR-53 |
| `src/agent_runner/procmem.py` | none - measures only |
| `src/agent_runner/profiles/__init__.py` | none - empty file |
| `src/agent_runner/profiles/check.py` | MI-32 |
| `src/agent_runner/profiles/model.py` | MI-32 |
| `src/agent_runner/profiles/reconcile.py` | MI-31 |
| `src/agent_runner/profiles/session_request.py` | MI-34 |
| `src/agent_runner/profiles/state.py` | MI-31 |
| `src/agent_runner/profiling/__init__.py` | none - docstring only |
| `src/agent_runner/profiling/host.py` | none - runs fixed wrapper (`STOP_SECONDS` is process mechanics) |
| `src/agent_runner/profiling/install.py` | none - installs pinned py-spy (the pin `VERSION`/`WHEEL_SHA256` is release content) |
| `src/agent_runner/profiling/requests.py` | MI-18 |
| `src/agent_runner/prompts/__init__.py` | none - empty |
| `src/agent_runner/prompts/attachments.py` | none - crypto and transport |
| `src/agent_runner/prompts/consumers.py` | SE-26 |
| `src/agent_runner/prompts/deliver.py` | SE-25, SE-26, SE-27, SE-28, SE-29, SE-30, SE-31, SE-39 |
| `src/agent_runner/prompts/first.py` | none - wiring only |
| `src/agent_runner/prompts/hints.py` | none - parsing hub hints |
| `src/agent_runner/prompts/hub_queue.py` | none - parsing hub answer |
| `src/agent_runner/prompts/queue.py` | SE-25 |
| `src/agent_runner/prompts/reconcile.py` | none - step wiring only |
| `src/agent_runner/prompts/release.py` | SE-33, SE-34 |
| `src/agent_runner/prompts/resume.py` | SE-35, SE-36, SE-37, SE-38 |
| `src/agent_runner/prompts/retention.py` | MI-19 |
| `src/agent_runner/prompts/session_prompt.py` | none - wiring only |
| `src/agent_runner/prompts/session_state.py` | SE-13 |
| `src/agent_runner/prompts/speaker.py` | SE-12, SE-32 |
| `src/agent_runner/prompts/tasks.py` | none - task wiring only |
| `src/agent_runner/prompts/verify.py` | SE-26 |
| `src/agent_runner/prompts/vm_retire.py` | none - hook wiring only |
| `src/agent_runner/prompts/wake.py` | ED-01 |
| `src/agent_runner/queries/__init__.py` | none - empty file |
| `src/agent_runner/queries/analysis_api.py` | CT-41 |
| `src/agent_runner/queries/common.py` | CT-38, CT-41 |
| `src/agent_runner/queries/consumers.py` | CT-39 |
| `src/agent_runner/queries/device_api.py` | CT-38, CT-41 |
| `src/agent_runner/queries/projection.py` | CT-39 |
| `src/agent_runner/queries/query_tools.py` | none - registry list only |
| `src/agent_runner/queries/refetch.py` | CT-39 |
| `src/agent_runner/queries/rights.py` | CT-38 |
| `src/agent_runner/queries/tools/__init__.py` | none - docstring only |
| `src/agent_runner/queries/tools/get_context.py` | CT-43 |
| `src/agent_runner/queries/tools/get_metrics.py` | CT-38, CT-41 |
| `src/agent_runner/queries/tools/get_operation.py` | CT-42 |
| `src/agent_runner/queries/tools/get_task.py` | CT-38, CT-41 |
| `src/agent_runner/queries/tools/get_task_messages.py` | CT-38, CT-39 |
| `src/agent_runner/queries/tools/get_usage.py` | CT-38, CT-41 |
| `src/agent_runner/queries/tools/get_whiteboard.py` | CT-38, CT-39 |
| `src/agent_runner/queries/tools/list_audit.py` | CT-38, CT-41 |
| `src/agent_runner/queries/tools/list_members.py` | CT-40 |
| `src/agent_runner/queries/tools/list_operations.py` | CT-42 |
| `src/agent_runner/queries/tools/list_tasks.py` | CT-38, CT-41 |
| `src/agent_runner/queries/tools/list_workgroup_operations.py` | CT-38, CT-41 |
| `src/agent_runner/queries/tools/list_workgroups.py` | CT-40 |
| `src/agent_runner/quota/__init__.py` | none - empty file |
| `src/agent_runner/quota/account.py` | none - measuring and hashing |
| `src/agent_runner/quota/after_limit.py` | MQ-28 |
| `src/agent_runner/quota/further.py` | MQ-47, MQ-49, MQ-50, MQ-51, MQ-52 |
| `src/agent_runner/quota/need.py` | MQ-49 |
| `src/agent_runner/quota/openrouter.py` | MQ-47 |
| `src/agent_runner/quota/operator.py` | MQ-48 |
| `src/agent_runner/quota/parsers.py` | none - parsing only |
| `src/agent_runner/quota/reader.py` | MQ-47 |
| `src/agent_runner/quota/renewal.py` | MQ-51 |
| `src/agent_runner/quota/subscription.py` | MQ-28, MQ-47, MQ-49 |
| `src/agent_runner/quota/tasks.py` | MQ-47 |
| `src/agent_runner/reconcile/__init__.py` | none - empty |
| `src/agent_runner/reconcile/connect.py` | none - connect hook wiring |
| `src/agent_runner/reconcile/engine.py` | SE-63 |
| `src/agent_runner/reconcile/hints.py` | none - wakes engine only |
| `src/agent_runner/reconcile/logs.py` | SE-62 |
| `src/agent_runner/reconcile/reconcile.py` | none - step wiring only |
| `src/agent_runner/reconcile/state.py` | none - fetches desired state |
| `src/agent_runner/reconcile/tasks.py` | none - task wiring only |
| `src/agent_runner/reconcile/wire.py` | none - parsing hub answers |
| `src/agent_runner/reconcile/wraps.py` | SE-62 |
| `src/agent_runner/registry.py` | none - extension discovery only (the reconcile step order is a code constant, the same on every device of one release) |
| `src/agent_runner/requests/__init__.py` | none - empty |
| `src/agent_runner/requests/hints.py` | none - parsing hub hint |
| `src/agent_runner/requests/reconcile.py` | none - step wiring only |
| `src/agent_runner/requests/service.py` | SE-42, SE-62, SE-64 |
| `src/agent_runner/requests/tasks.py` | none - task wiring only |
| `src/agent_runner/retention/__init__.py` | none - empty file |
| `src/agent_runner/retention/tasks.py` | MI-19 |
| `src/agent_runner/reviews/__init__.py` | none - empty file |
| `src/agent_runner/reviews/criteria.py` | MI-33 |
| `src/agent_runner/reviews/executors.py` | MI-33 |
| `src/agent_runner/reviews/gate_facts.py` | GA-47, MI-33 |
| `src/agent_runner/reviews/op_prechecks.py` | MI-33 |
| `src/agent_runner/reviews/store.py` | MI-33 |
| `src/agent_runner/rules/__init__.py` | none - empty file |
| `src/agent_runner/rules/session_request.py` | MI-30, MI-34 |
| `src/agent_runner/sealfile.py` | none - sealed scratch file format (crypto, format) |
| `src/agent_runner/selfcheck/__init__.py` | none - docstring only |
| `src/agent_runner/selfcheck/check.py` | MI-42 |
| `src/agent_runner/selfcheck/tasks.py` | MI-42 |
| `src/agent_runner/service.py` | none - launchd plist only |
| `src/agent_runner/session_api/__init__.py` | none - docstring only |
| `src/agent_runner/session_api/journal.py` | AS-03 |
| `src/agent_runner/sessions/__init__.py` | none - empty |
| `src/agent_runner/sessions/agent_name.py` | none - formatting rule only |
| `src/agent_runner/sessions/clip.py` | SE-22 |
| `src/agent_runner/sessions/consume.py` | SE-24 |
| `src/agent_runner/sessions/consumers.py` | none - verified event storage |
| `src/agent_runner/sessions/desired.py` | DV-02, SE-08 |
| `src/agent_runner/sessions/env.py` | none - collaborator bundle |
| `src/agent_runner/sessions/events.py` | DV-04, SE-13 |
| `src/agent_runner/sessions/extensions.py` | none - registry discovery only |
| `src/agent_runner/sessions/failover.py` | none - parsing hub answer |
| `src/agent_runner/sessions/failure.py` | none - formatting failure details |
| `src/agent_runner/sessions/gate.py` | SE-24 |
| `src/agent_runner/sessions/harness.py` | SE-11 |
| `src/agent_runner/sessions/heartbeat.py` | none - reports own state |
| `src/agent_runner/sessions/journal.py` | SE-13, SE-18, SE-19, SE-20, SE-21 |
| `src/agent_runner/sessions/lookahead.py` | SE-24 |
| `src/agent_runner/sessions/moving.py` | SE-33, SE-34 |
| `src/agent_runner/sessions/profiles.py` | none - crypto and parsing |
| `src/agent_runner/sessions/readwatch.py` | SE-23 |
| `src/agent_runner/sessions/reconcile.py` | none - hands desired state on |
| `src/agent_runner/sessions/records.py` | SE-18 |
| `src/agent_runner/sessions/sealed.py` | none - opens sealed guest journal records with the key the task key derives (crypto) |
| `src/agent_runner/sessions/service.py` | SE-14, SE-15, SE-16 |
| `src/agent_runner/sessions/start.py` | EB-07, SE-08, SE-09, SE-10, SE-11, SE-12, SE-13, SE-24 |
| `src/agent_runner/sessions/stop.py` | AS-02 |
| `src/agent_runner/sessions/tasks.py` | none - task wiring only |
| `src/agent_runner/skills/__init__.py` | none - package marker |
| `src/agent_runner/skills/consumers.py` | none - verifies and keeps signed settings |
| `src/agent_runner/skills/fetch.py` | AD-02 |
| `src/agent_runner/skills/manifest.py` | AD-02 |
| `src/agent_runner/skills/session_request.py` | AD-03 |
| `src/agent_runner/skills/settings.py` | AD-03 |
| `src/agent_runner/spawner.py` | none - process start mechanics |
| `src/agent_runner/startguard/__init__.py` | none - docstring only |
| `src/agent_runner/startguard/counts.py` | none - metric counter only |
| `src/agent_runner/startguard/liveness.py` | SE-17 |
| `src/agent_runner/startguard/reconcile.py` | SE-09, SE-37 |
| `src/agent_runner/startguard/tasks.py` | none - task wiring only |
| `src/agent_runner/store/__init__.py` | none - empty file |
| `src/agent_runner/store/cluster.py` | CT-33 |
| `src/agent_runner/store/migrate.py` | none - own schema migration |
| `src/agent_runner/store/migration_files.py` | none - parsing only |
| `src/agent_runner/store/pool.py` | CT-33 |
| `src/agent_runner/store/tasks.py` | none - restarts own database |
| `src/agent_runner/subagents/__init__.py` | none - empty |
| `src/agent_runner/subagents/consumers.py` | none - registers the inbox consumer of the subagent area |
| `src/agent_runner/subagents/controller.py` | DV-05, SE-15, SE-27, SE-52, SE-53, SE-55, SE-56, SE-59 |
| `src/agent_runner/subagents/executors.py` | none - executor wiring only |
| `src/agent_runner/subagents/extensions.py` | none - registry discovery only |
| `src/agent_runner/subagents/guest_features.py` | SE-12 |
| `src/agent_runner/subagents/instructions.py` | SE-57 |
| `src/agent_runner/subagents/journal.py` | none - parsing guest record |
| `src/agent_runner/subagents/limits.py` | SE-12, SE-54 |
| `src/agent_runner/subagents/op_prechecks.py` | SE-54 |
| `src/agent_runner/subagents/query_tools.py` | none - tool wiring only |
| `src/agent_runner/subagents/reconcile.py` | none - step wiring only |
| `src/agent_runner/subagents/remote.py` | AR-04, AS-01, DV-05, DX-01, MI-19, SE-15, SE-37, SE-40, SE-53, SE-54, SE-56 |
| `src/agent_runner/subagents/results.py` | AS-01 |
| `src/agent_runner/subagents/rules.py` | SE-11, SE-55 |
| `src/agent_runner/subagents/session_request.py` | none - amender wiring only |
| `src/agent_runner/subagents/session_state.py` | none - bookkeeping of turns |
| `src/agent_runner/subagents/store.py` | AR-04, SE-54 |
| `src/agent_runner/subagents/target_checks.py` | SE-40 |
| `src/agent_runner/subagents/tasks.py` | none - task wiring only |
| `src/agent_runner/subagents/texts.py` | none - message texts shared by the subagent modules |
| `src/agent_runner/subagents/turns.py` | RV-09, SE-27, SE-31, SE-56, SE-57, SE-58 |
| `src/agent_runner/subagents/vm_retire.py` | SE-58 |
| `src/agent_runner/supervisor.py` | SE-07 |
| `src/agent_runner/sync/__init__.py` | none - empty file |
| `src/agent_runner/sync/backoff.py` | none - transport reconnect backoff |
| `src/agent_runner/sync/codes.py` | none - copied closed lists |
| `src/agent_runner/sync/extensions.py` | none - registry discovery only |
| `src/agent_runner/sync/hints.py` | SE-30 |
| `src/agent_runner/sync/http.py` | none - signing, verification, transport |
| `src/agent_runner/sync/lease.py` | CT-31, RV-01 |
| `src/agent_runner/sync/outbox.py` | CT-26, CT-27, CT-28, CT-29, CT-30 |
| `src/agent_runner/sync/push.py` | CT-25, CT-26, CT-27, CT-29 |
| `src/agent_runner/sync/reconcile.py` | CT-30 |
| `src/agent_runner/sync/resync.py` | none - reports own state |
| `src/agent_runner/sync/runtime.py` | none - wiring only |
| `src/agent_runner/sync/seal.py` | CT-10 |
| `src/agent_runner/sync/shutdown.py` | none - flush on stop |
| `src/agent_runner/sync/tasks.py` | CT-28 |
| `src/agent_runner/sync/ws.py` | AR-02, CT-32 |
| `src/agent_runner/taskkeys.py` | none - per-task key for crypto-shredding at rest (crypto) |
| `src/agent_runner/taskseal.py` | none - seals event copies with the task key; the outbox tag is a digest (crypto, format) |
| `src/agent_runner/taskwipe/__init__.py` | none - package docstring only |
| `src/agent_runner/taskwipe/folders.py` | none - derives the folder and volume keys from the task key (crypto) |
| `src/agent_runner/taskwipe/guest.py` | EA-06 |
| `src/agent_runner/taskwipe/hubstate.py` | EA-05 |
| `src/agent_runner/taskwipe/reconcile.py` | EA-05 |
| `src/agent_runner/taskwipe/session_request.py` | none - carries the folder key with every start and resume (crypto, format) |
| `src/agent_runner/taskwipe/wipe.py` | EA-05, EA-06 |
| `src/agent_runner/telegram/__init__.py` | none - package marker |
| `src/agent_runner/telegram/bot.py` | TG-10 |
| `src/agent_runner/telegram/bridge.py` | EC-03, TG-01, TG-02, TG-03, TG-04, TG-05, TG-06, TG-07, TG-10 |
| `src/agent_runner/telegram/client.py` | TG-06, TG-10 |
| `src/agent_runner/telegram/forms.py` | TG-04, TG-11 |
| `src/agent_runner/telegram/inbound.py` | EC-03, TG-06, TG-07, TG-08, TG-09 |
| `src/agent_runner/telegram/linking.py` | TG-11, TG-12 |
| `src/agent_runner/telegram/markup.py` | none - a format: Markdown as Telegram HTML and its parts within Telegram's bound of a message, no rule of its own |
| `src/agent_runner/telegram/media.py` | EC-01, TG-06 |
| `src/agent_runner/telegram/mirror.py` | TG-02, TG-13, TG-14 |
| `src/agent_runner/telegram/receipts.py` | TG-14 |
| `src/agent_runner/telegram/reconcile.py` | TG-01 |
| `src/agent_runner/telegram/requests.py` | none - handler table of the device request `telegram.link`, no rule of its own |
| `src/agent_runner/telegram/store.py` | TG-01, TG-03, TG-07, TG-14 |
| `src/agent_runner/telegram/tasks.py` | TG-02 |
| `src/agent_runner/telegram/texts.py` | TG-09 |
| `src/agent_runner/terminal/__init__.py` | none - docstring only |
| `src/agent_runner/terminal/attached.py` | AR-05, SE-27, SE-33 |
| `src/agent_runner/terminal/requests.py` | SE-14, SE-39 |
| `src/agent_runner/threads.py` | VM-57 |
| `src/agent_runner/vaultuse/__init__.py` | none - package docstring only |
| `src/agent_runner/vaultuse/executors.py` | none - carries out `web.request`; the hub decides the use of the item (`vault.use`, rule E-76), retries of GET/HEAD are the pipeline's transport |
| `src/agent_runner/vaultuse/item.py` | none - asks the hub for the item and verifies the sealed record (crypto, format); the hub's refusals are passed on |
| `src/agent_runner/vaultuse/vm.py` | none - asks the hub for each vault item of a job and carries its answer out (the hub decides the use, the release and the kinds: `vault.use`, reasons `vm` and `kind`, rule E-71); the formal checks of a job's items are format and bound - distinct names, none also in `env`, at most `journal.MAX_VAULT_ITEMS` (16) in `workvm/journal.py` `_vault`, none on a dedicated Mac (`mac/manager.py` `NO_VAULT`) |
| `src/agent_runner/vaultuse/ssh.py` | none - asks the hub for each SSH key of a job and again before a message of an agent connection is answered once the hub's last decision ran out, and carries its answer out (the hub decides the use, the release, the kind, the owner's confirmation, `session_vm_only` and how long its decision holds, `valid_seconds`: `vault.use`, reasons `vm`, `kind`, `confirm`, rule E-71; `still_allowed` refuses a key whose answer says `session_vm_only` outside the session's own VM or lacks `valid_seconds`, `decision_missing`); answers the SSH agent protocol and carries out the owner's host entries of the item (crypto: a host's signature over the bound session verified, as `web.py` carries out the item's `url`); `MAX_MESSAGE`, `MAX_BINDS`, `MAX_SESSION_ID` (OpenSSH's own bounds of the protocol), `MAX_KEYS` and `MAX_HOSTS` answer bounds |
| `src/agent_runner/vaultuse/web.py` | none - places the secret where the item's owner named it, masks the answer and keeps the device's own network out of reach (format, bound); `DEFAULT_TIMEOUT` transport, `MAX_TIMEOUT` bound |
| `src/agent_runner/vm/__init__.py` | none - empty file |
| `src/agent_runner/vm/capacity.py` | VM-01, VM-02, VM-03, VM-06 |
| `src/agent_runner/vm/cli.py` | VM-30 |
| `src/agent_runner/vm/cli_cordon.py` | VM-15 |
| `src/agent_runner/vm/cli_pool.py` | none - status display only |
| `src/agent_runner/vm/cli_replace.py` | VM-15 |
| `src/agent_runner/vm/demand.py` | VM-31 |
| `src/agent_runner/vm/extensions.py` | VM-39 |
| `src/agent_runner/vm/golden.py` | VM-30, VM-40 |
| `src/agent_runner/vm/golden_cleanup.py` | VM-36 |
| `src/agent_runner/vm/golden_switch.py` | VM-32, VM-33, VM-34, VM-35 |
| `src/agent_runner/vm/guest_stand.py` | VM-38 |
| `src/agent_runner/vm/heartbeat.py` | none - reports capacity only |
| `src/agent_runner/vm/hostload.py` | none - measures the device's CPU and RAM use; the hub computes the score (physics) |
| `src/agent_runner/vm/lifecycle.py` | VM-03, VM-04, VM-05, VM-06, VM-07, VM-08, VM-09, VM-10, VM-11, VM-13, VM-14, VM-15, VM-16, VM-18, VM-19, VM-24, VM-25, VM-26, VM-27, VM-28, VM-29, VM-35 |
| `src/agent_runner/vm/lima.py` | VM-19, VM-20 |
| `src/agent_runner/vm/on_demand.py` | VM-31 |
| `src/agent_runner/vm/pool.py` | VM-14, VM-17, VM-19, VM-20, VM-21, VM-22, VM-23 |
| `src/agent_runner/vm/reconcile.py` | VM-33 |
| `src/agent_runner/vm/records.py` | VM-05, VM-06, VM-09, VM-15, VM-16, VM-22, VM-24, VM-27, VM-30 |
| `src/agent_runner/vm/room.py` | VM-12, VM-13 |
| `src/agent_runner/vm/tasks.py` | VM-24, VM-25, VM-31, VM-37 |
| `src/agent_runner/vm/uninstall.py` | none - operator removes instances |
| `src/agent_runner/vnc/__init__.py` | none - docstring only |
| `src/agent_runner/vnc/requests.py` | VM-54, VM-56 |
| `src/agent_runner/vnc/screen.py` | none - helper calls, password |
| `src/agent_runner/vnc/screens.py` | VM-54 |
| `src/agent_runner/vnc/tunnel.py` | none - cryptography and transport |
| `src/agent_runner/workvm/__init__.py` | none - empty file |
| `src/agent_runner/workvm/accounts.py` | WV-29 |
| `src/agent_runner/workvm/billing_vms.py` | WV-36 |
| `src/agent_runner/workvm/browser.py` | WV-01, WV-17, WV-30, WV-31, WV-32, WV-33, WV-34 |
| `src/agent_runner/workvm/browser_helper.py` | RV-12 |
| `src/agent_runner/workvm/browser_live.py` | RV-12, WV-32, WV-35 |
| `src/agent_runner/workvm/browser_records.py` | none - store rows only |
| `src/agent_runner/workvm/capacity.py` | RV-02, WV-13, WV-14 |
| `src/agent_runner/workvm/cli.py` | WV-28, WV-29 |
| `src/agent_runner/workvm/executors.py` | none - forwards registered operations |
| `src/agent_runner/workvm/firewall.py` | WV-20, WV-21 |
| `src/agent_runner/workvm/full_suite.py` | WV-39 |
| `src/agent_runner/workvm/hints.py` | none - carries out the hub's hint |
| `src/agent_runner/workvm/image.py` | WV-28 |
| `src/agent_runner/workvm/jobmemory.py` | none - reads the memory timeline of an ended job and checks its format (physics, format) |
| `src/agent_runner/workvm/jobs.py` | WV-47 |
| `src/agent_runner/workvm/journal.py` | WV-40, WV-41 |
| `src/agent_runner/workvm/manager.py` | RV-10, WV-01, WV-02, WV-03, WV-04, WV-05, WV-06, WV-07, WV-08, WV-09, WV-10, WV-11, WV-12, WV-13, WV-14, WV-15, WV-16, WV-17, WV-18, WV-19, WV-20, WV-22, WV-23, WV-24, WV-25, WV-26, WV-27, WV-28, WV-34, WV-37, WV-38, WV-39, WV-42, WV-43, WV-44, WV-47 |
| `src/agent_runner/workvm/op_prechecks.py` | WV-38, WV-39 |
| `src/agent_runner/workvm/public_ci.py` | WV-38 |
| `src/agent_runner/workvm/reconcile.py` | WV-17, WV-24 |
| `src/agent_runner/workvm/records.py` | WV-05, WV-28 |
| `src/agent_runner/workvm/resources.py` | WV-03 |
| `src/agent_runner/workvm/service.py` | WV-02, WV-10, WV-17, WV-18, WV-20, WV-22, WV-27, WV-28, WV-29 |
| `src/agent_runner/workvm/session_state.py` | WV-24 |
| `src/agent_runner/workvm/shell.py` | WV-22 |
| `src/agent_runner/workvm/shutdown.py` | none - ends own processes |
| `src/agent_runner/workvm/sshagent.py` | WV-47 - relays a job's agent connection and ends it with the job on every path; the hub decides each key again before a message of a new or open connection is answered once its last decision ran out - how long a decision holds is the hub's (`valid_seconds` of its answer), the device only keeps the time (`vaultuse.ssh.still_allowed`, rule E-71), also its `session_vm_only` for the forwarding's VM; after a hub out of reach, the hub's `Retry-After`, else `sync.backoff.Backoff` (transport, ADR-820 section 3.2): new connections and messages that need a fresh decision are closed without asking the hub until then; `READY_SECONDS` and `STOP_WAIT` transport, `MAX_CHANNELS` an answer bound, `MAX_PER_VM` a bound of the device's own relay processes; carries out the hub's `session_vm_only` (`manager.WorkVms._ssh`) and tells the job's end from a VM that went by the job's state in the VM (`WorkVms._job_over`) |
| `src/agent_runner/workvm/sync.py` | WV-34, WV-42 |
| `src/agent_runner/workvm/tasks.py` | WV-45 |
| `src/agent_runner/workvm/testrun.py` | WV-01, WV-03, WV-17, WV-23, WV-27, WV-47 |
| `src/agent_runner/workvm/volume.py` | WV-22 |
