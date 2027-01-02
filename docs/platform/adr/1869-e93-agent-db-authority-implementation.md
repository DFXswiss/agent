# ADR-1869: E-93 part 1 - the hub keeps one stored decision per open pull request, read only from the Agent DB

Status: Proposed (2026-12-22, pull request #1869).
Part 1 of [KONZEPT E-93](../KONZEPT.md#e-93): the stored decision of point 6; the rest of E-93 follows the work packages of [ADR-2032](2032-webhook-deliveries-replace-github-reads.md) (section 4).
It weakens no condition of [ADR-1660](1660-merge-requests-merge-grants-and-one-merge-executor.md) or [ADR-1688](1688-the-merge-executor-decides-with-the-merge-assessment.md) and changes no behaviour while its switch is off.

- [KONZEPT](../KONZEPT.md): [E-93](../KONZEPT.md#e-93), [E-83](../KONZEPT.md#e-83), [E-87](../KONZEPT.md#e-87)
- Deviates from DESIGN.md: no
- Summary: Behind the switch `e93_agent_db_authority` the hub keeps one stored decision per open pull request of the coordinated core repositories in `hub.core_pull_decision`, from the Agent DB only.
  It applies the merge executor's rules of the pull request and its hub-wide gates and re-assesses every open pull request in bounded cycles.
  The conditions of a single merge request are not part of it yet, no consumer reads it, and the inventory and the rest of E-93 are ADR-2032's.

(Numbered after its pull request, `adr/README.md`.)

## 1. Context

- E-93 requires that only the central synchronizer reads GitHub, that the Agent DB is the one source of GitHub data, that every open pull request is re-assessed periodically and on change (point 5), and that the database keeps exactly one stored decision per pull request with the assessed commit, the rule version and every blocker (point 6).
- `develop` already has the central synchronizer of the core repositories (E-83, `agent_hub.pulls`), the kept facts of a head (`hub.core_pull_facts`, built in the reader's job) and the merge assessment that the executor takes from the Agent DB only (`agent_hub.mergepolicy.engine`, ADR-1688).
  It keeps no decision per pull request: the assessment runs per merge request, right before the executor's write, and is not stored.
- The inventory of every request to GitHub and the work packages that replace the reads are [ADR-2032](2032-webhook-deliveries-replace-github-reads.md) and [github-request-inventory.md](../github-request-inventory.md); its section 4.1 keeps "the one stored decision per pull request of E-93 point 6" where it is and lets it read the mirror.

## 2. Decision (part 1)

1. **One stored decision per pull request.**
   Hub migration `20261222132748_e93_pull_decision` adds `hub.core_pull_decision`, one row per pull request by `(repo_id, number)`.
   It holds the head it is for, the head the kept facts named (`assessed_sha`, null when no fresh facts of the head were kept), the verdict in the words of `agent_hub.mergepolicy.contract.VERDICTS` or `ended`, every failing rule in the order of its stage (`blockers`), the policy version the executor pins (`rule_version`, `engine.VERSION`) and the times it read.
   A `merge` must name an assessed head equal to the head and no blocker (a CHECK).
   Since migration `20261227045200_pull_decision_ready` it also names the head it last found ready (`ready_sha`): set by a decision that leaves nothing open but a person's or the hub's merge, kept while the next decisions of the same head only wait for GitHub's state, and cleared by every other one and at the end.
   Only the status of a resting task reads it ([ADR-076](076-situation-view-and-attention-categories.md), rule 6a); no merge depends on it.
   Amended on 2026-12-30 (#4580, migration `20261230223000_pull_decision_shown`): the row also keeps the outcomes of the rules on the newest facts of exactly this head whatever their age (`shown_rules`) and the time of these facts (`shown_facts_built_at`).
   A decision without fresh facts stays `unknown` with the blocker `facts`; before, it overwrote the outcomes as well, and the card of the merge conditions showed almost nothing for 59 of 80 open pull requests.
   Only that card reads the two columns, marked as being read again and never as met (`contracts/changes/HUB-MERGE-REQUESTS.md`); no merge, no Ready and no other decision does.
   Amended on 2026-12-31 (#4664, [E-101](../KONZEPT.md#e-101)): `shown_rules` holds the finished view of that card, made with the decision (`decide.view_of`): the outcomes with their head and base, the flag `refreshing` that the hub reads the facts again, and with that flag every outcome that held as `held` or `unasked`, so the card shows it as running and never as met.
   A decision without fresh facts reads the view stored before by its key and keeps it for the same head and base; a head without any facts gets what its branches and the approval policy answer alone.
   The end of a pull request stores its view as being read again (`decide.end`), so one opened again at the same head never shows old outcomes as current; while it is not open, the request selects the form from before the last reading (`before_refresh`; `ended` in the views #4580 stored).
   The view also holds the entries of Review 1, Review 2 and the reviews of a release, combined by the background from the review columns while `records_decide` is on, with the time it read them (`tree.reviewed`); the request combines no reviews.
   A review record therefore wakes the job after its commit (`decide.again`): the next pass decides its pull request first, and for one that is not open any more writes these entries alone.
   Amended on 2026-12-31 (#4848, [E-105](../KONZEPT.md#e-105)): so does every other event that changes what the view would say: a build of the facts that was kept or failed, a change of the pull request or its checks, its end and its reopening.
   A pass that runs already takes such an event before its next pull request.
   When the stored view or decision then shows something else, the hub sends the live frame `pulls` of the organization after the commit, also for a decision the merge executor stored and for the views the ageing step marked; the same again sends nothing.
   While a pass decides many, one frame names the changes of many pull requests, and one bound holds in every order, also after an error (#5758).
   A stored change is told at the latest when the one step ends, with the look beside it, that runs 0.25 s after the last frame, or after the begin of the pass without one; one stored later than that is told at the end of its own step.
   That is at most 0.7 s after it was stored while a step and a look take at most 0.45 s each, and never the sum of two steps: no look, step or pause begins while a frame is due (`decide._Pass._tell_due`), which `test_no_order_keeps_a_change_from_its_pages` holds over their orders.
   The cycle of 60 s stays as the safety net alone: what it finds changed in a view that called its facts current is logged as a defect of the event path.
   `rules` names the base it judged, so the card counts neither the rules nor the stage of a decision for another base; the merge itself reads none of this.
   Facts built for another base count as none for the view, also fresh ones a new decision was made on: it stores a view without a time of facts then (#4848), and the decision itself stays as it was.
   With them it holds each check the passed rule of all checks excused (`tree.excused`, read by `decide._EXCUSED`), the number of approvals and, with the flag, the entries of the workgroup's green checks and approvals.
   The request only reads these and compares no age or time for them; the background turns the flag.
   A pass of the job begins with an ageing step over all live decisions (`decide.age`): it stores each view whose facts can no longer decide as being read again, and changes neither the verdict nor the blockers.
   A pass begins when the next stored view reaches 600 s, and within 0.25 s after a change or an unreadable repository outdated kept facts (`decide.outdated`), or right after a pass that still runs.
   Amended on 2027-01-01 (#5145): a running pass repeats the ageing step between two decisions once the last one is 0.5 s ago, and the wait for the next expiry counts from the last ageing step, so a view that ages during a pass waits for no interval.
   Amended on 2027-01-01 (#5302): a running pass also repeats the step before its next decision once a stored view reached 600 s since the last one; it asks for that time 0.1 s after a step at the earliest.
   The 0.25 s before the next pass count from the last step too, so the time the decisions took is no wait on top.
   Amended on 2027-01-01 (#5355): the next expiry is compared with the clock after the statement that reads it, in the pass and in the wait after it.
   An expiry that is known stays known for the next pass until the next step, so no pass reads it a second time.
   Amended on 2027-01-01 (#5374): once the last step is 0.35 s ago, a pass that decided something does not run that statement any more: the step comes first, before the next decision or, after the last one, with a pass that begins at once.
   Only a pass that decided nothing still runs it then, unless a known expiry has passed, so that a slow step never brings the next one by itself.
   Amended on 2027-01-01 (#5392): the job knows when each stored view reaches 600 s, and a step no longer ends that knowledge; this replaces the 0.1 s and the 0.35 s above.
   It reads these times of all views in one statement, before the first step of the process and after a pass, and no longer between two decisions.
   Whoever stores a view says its time in memory after the commit (`decide.stored`): the job itself, the merge executor and the job `openpulls.step`; no other process stores views, and a database has one hub process.
   Only while a release replaces it two hubs run side by side (`docs/platform/runbooks/hub-operation.md`, section 3.1): what one of them stores the other learns with its next read or look, within 60 s.
   After each look, decision or statement the job compares the times with the clock, and a view that aged meanwhile is looked at before anything else begins; a job that waits begins its pass at the next time.
   The hand-over of a pass to a worker of the job runner is a wait of its own, and a view waits for it only when it ages while nothing of the job runs (#5517): a pass does not give its worker back while a view is due, it goes on with that look, also after a statement that failed.
   Excepted is a look that failed: its repeat waits for its time without the worker, so the hand-over comes on top then.
   What the looks found or an event named and an error left undecided counts as named from then on, so the same pass or the next one, which begins at once, decides it after one look at most (`decide._take`).
   When an event outdated facts meanwhile, it waits like a name after such an event: for the look at every view, the step back and a second look, at most 1.35 s while each takes at most 0.45 s.
   So from the time a view ages, or from its later commit, to its mark it takes at most the greater of 0.05 s plus the longest single step and 0.25 s plus the hand-over, plus the look that marks it.
   That is 0.95 s while a step and a look take at most 0.45 s each and the hand-over at most 0.25 s, and never the sum of a look, a read, a decision and a wait; `test_no_order_of_events_marks_a_view_a_second_late` holds it over their orders.
   Amended on 2027-01-02 (#5517): no step waits for more than one look, however many views age.
   When views aged during a look, the next look runs beside the next step, on a thread and a connection of its own (`decide._beside`), so what an event named is decided and the bound stays.
   Names go before every step but the step back, also before each decision of what the looks found, which may have no end, and right after a look that ran alone.
   The finds have no end either, so the end of a sweep leaves them after the one during which the batch became due or more were named than are kept (`decide._At.TAIL`).
   The next sweep follows on the same worker and walks over the batch or over every pull request after the names and what its own look found; one find at most goes before each turn of that walk, also before one that is left out, and the rest after it.
   A find that an event named and the pass decided since is not decided a second time, and neither is a pull request of the walk that was decided as a find, by its name or in the batch since the walk began (`decide._Pass.turn`).
   Three keep their turn: one whose decision failed, one whose write stored nothing because its inputs moved on (`superseded`), and one the batch found ended, since the batch does not write its reviews into the view.
   The last decision alone counts: when one that wrote all it had to is followed by one that failed, was `superseded` or could not write the reviews of an ended one, the pull request has its turns again, as a find, in the batch and in the walk (`decide._Pass._count`).
   Whether a turn is left out is decided last, when the names and the look that go before it are done (`decide._Pass._own`): a name that came meanwhile counts with what became of its decision.
   A pull request that is named right then keeps its turn, which answers that name; the name stays when that decision did not write all it had to, also when an error follows it.
   After an error the next batch goes on with the turn that did not come, not behind the page.
   What a look finds while it runs beside the decision of the same pull request is no find when that decision stored a view of facts that can decide (`decide._Pass.seen`).
   The walk over every pull request reads a page of 100 and decides it before the next one, so it keeps no list of all keys.
   One find at most goes before each of these reads, so the first one waits for one read at most, and a change goes to the pages before such a read (`decide._Pass.step`).
   Of what was decided by its name, as a find or in the batch since the walk began it keeps an open pull request until the walk over the open ones passed it and an ended one until the walk over the ended ones did, and at most 4,096 of both; one more is decided again at its turn.
   An ended one of the batch is not kept, so its turn among the ended ones comes.
   What is opened meanwhile is named by its own event and decided then, so its turn is left out and it does not prolong the walk.
   When a page of it fails, the walk ends there, and nothing of the other statement runs in that pass; the next one begins with the first page of the open pull requests again, and each one it lists is decided in that walk, at its turn or before it.
   It goes on at no position it kept (#5758): the end of the ended decisions follows a walk in the same pass, so a walk in parts over several passes has to carry over which decisions still have to end, which ones were whole and which turns were missed; for an error that is rare, that saves only decisions that say the same again.
   So a name waits for the step or look that runs and one look more, and behind other names for these and the one step they went ahead of.
   After an event that outdated facts it waits, besides what runs, for the look at every view, the step back and a second look, which runs when a view aged meanwhile or the last look began 0.5 s ago: at most 1.35 s while each takes at most 0.45 s.
   The same holds for a name that comes during the look of the batch, since the step back after that look takes no names.
   What a writer says between the check of the times and their read is not lost: the read replaces only times that were said before the check and had not passed then, and a time that has passed is taken out by a look alone, also when the first read of the process is repeated.
   One function decides the order of looks, named events, decisions, reads and the hand-over from one snapshot, taken in one hold of the lock with what the answer uses up (`decide._next`, `decide._take`).
   What of the bound is enforced, measured and assumed:
   - Enforced by the code and held by tests: the order, so that one step, or the spacing and the hand-over, and one look at most come between the age and the mark, also in a pass over every pull request and with writers that store views during every look.
   - Measured: `test_decide_timing.py` measures whole looks over 5,000 stored views, above the real number.
     One that marks none took at most 18.9 ms, one that marks 100 at most 40.1 ms; both are held to 0.45 s.
     One that marks 2,000 at once took up to 474.1 ms and one that marks all 5,000 up to 1,298.8 ms, which only many views of facts built in the same moment bring.
     In operation the job takes the time from the first known age a look answers to the end of that look, the hand-over with it, and logs `evaluation.decide late` when it is longer than 1 s.
   - Assumed: that no step and no look takes longer than 0.45 s and no hand-over longer than 0.25 s; nothing ends one that does, and then the mark is later and logged.
     A view nobody told the process of is not measured.
   After a failure the bound does not hold: a failed look keeps the known ages, and the next one begins 0.25 s after it began, then after twice as long each time, at most 5 s.
   What such a look marked before one of its statements failed is kept, so the pull requests with newer facts among them are decided at once (`decide.Unfinished`).
   The first read of the ages and a walk over every pull request that failed are repeated in the same way, and a pass that ends with an error still asks for its next one and tells the pages what it stored.
   No event brings one of them forward, so a database that fails is not asked with every wake; what outdated facts meanwhile is kept until the job looks at every view and steps back (`decide._Snapshot.held`).
   A pass that ends before that begins the next one for it, also when the repeated look ran before a decision of its own (`decide._Snapshot.rests_until`).
   Only the batch looks all the same, once in 60 s, and uses up what was kept.
   A pass that only a named pull request begins leaves the step out within 0.25 s of the last one, so a stream of such events costs no walk over the live decisions each.
   An event that names a pull request and outdates facts, such as a change of its checks, begins a pass with that step at once: the 0.25 s hold only between passes that outdated facts alone begin.
   A reconciliation wakes the job right after the commit of its first page (`Reader._write_first`), not at its end.
   After a lost wake or a restart the interval of 60 s finds it.
   When a repository can be read again, the step back (`decide._readable`) stores each view of the very same facts as before its mark, 100 per transaction, so all its pages follow within a second; the decisions follow one after the other.
   It restores only a view whose facts `hubfacts.decidable` accepts again, the decision's own test (#5145), of the present head and base.
   A decision of the pass commits without waiting for the disk (`synchronous_commit` off for its transaction only, #4848), so many of them never add up the waits of a slow one; what a crash of the database loses, the next cycle decides again, and the merge executor's transaction keeps waiting.
   Until then the card may name such facts as current, while every merge still refuses them at once.
   The card always shows the stored time of these facts.
   What the request still puts together from the hub's rows of now, such as the groups, the pull request's own row, the checks, the workgroup's constraints and a link's conditions, is listed in `contracts/changes/HUB-MERGE-REQUESTS.md`.
   An error while the view is built costs only the view (`decide.page_view`): the decision is stored unchanged, the view of before stays as being read again, and the error is logged.
   Without a view of before for this head and base it stores one without a time of facts, unless the kept facts are known to be of this base (#5145): the card then shows nothing of a decision whose facts may be of the base before.
   A row the hub before wrote has no flag and counts as no view until its next decision, so no migration changes it.
   The hub does not delete (E-66): the writer holds no DELETE, `hub.keep_row()` keeps every overwritten row, and a pass that changes only the times keeps no version.
2. **The job `evaluation.decide`** (`agent_hub.evaluation.decide`), every 60 s while the switch is on:
   at most 100 open pull requests of the listed, coordinated core repositories per pass, after the cycle's position on the partial index `core_pull_open_number`, so every open pull request is re-assessed in every cycle, without a selection;
   each by one read by its key and the executor's own `inputs_of`, `assess` and `failing`, so the decision applies exactly the executor's rules of the pull request, with no rule set of its own;
   the hub-wide gates of the executor's assessor that refuse every request whatever the pull request come first among the blockers and turn `merge` and `person` into `blocked` (`decide.gates`, from develop's own switches and `engine.keeps_criteria`):
   `assessment_unavailable` while `merge_executor` is off, and `merge_criteria` while `merge_criteria_hub` is off or the hub has no check of the kept constraints (ADR-1316 D-7);
   missing, stale or failed facts are blockers and never trigger a read (point 4); a failed assessment is `unknown` with `assessment_failed`, a `merge` that names another head or a blocker is `unknown` with `decision_contradictory` (fail closed);
   one write by the key; and at most 100 decisions of pull requests that are no longer open per pass are ended, on the partial index `core_pull_decision_live`.
   Nothing in the job reads GitHub.
   A pass begun between two intervals (decision 1, an event or the ageing step) leaves the batch to the interval.
   It decides only what an event named, what aged beside newer facts the hub already keeps, and the marked views whose facts can decide again because their repository can be read again; it ends decisions only when an event named an ended pull request.
3. **The switch** `e93_agent_db_authority`; its value per environment is in `src/agent_hub/features.json`.
   Off, the job reads and writes nothing; no route and no other job reads the table.
4. **Every statement stays within 100 ms** (E-87, ADR-1191): most are a point read or write by a key, or bounded by `LIMIT` on a partial index, in a transaction of their own pull request.
   The ageing step marks at most 100 views per transaction; its search, the one for views whose facts can decide again and the one for the next expiry walk all live decisions on `core_pull_decision_live`, and the read of the excused checks takes every one of two commits by its key.
   `tests/platform/hub/evaluation/test_decide_timing.py` measures each call at 3 000 open and 20 000 closed pull requests.

## 3. What part 1 does not cover or change

- The decision covers the pull request, not a merge request: the conditions the executor checks per request are not in it.
  These are the request's origin (a person's request, a merge order, the hub's own paths, `engine.passes`), the workgroup's own kept constraints while `merge_criteria_hub` is on (ADR-1316 D-7, `engine.HubAssessor.criteria`) and the grant, freeze, scope and pin checks of the executor (ADR-1660).
  A stored `merge` therefore means "the pull request's own rules pass and no hub-wide gate is closed", never "a request would be merged".
- No consumer reads the decision yet: the executor still assesses every request itself right before its write (ADR-1688), auto-merge, the orchestration and the coordinator decide as before.
- Amendment ([ADR-2363](2363-the-executor-reads-the-stored-decision.md)): while `records_decide` and `e93_agent_db_authority` are on, the decision carries the organization's freeze and the executor passes a request on it instead of an assessment of its own.
  Grant, scope, pin, origin and the workgroup's kept constraints stay request checks of the executor.
- The merge executor is untouched: its look after a write (`merged_at`, `queued`, `dequeue`) still reads GitHub.
- No route of the Agent API is added, and no runner, CLI or guest code changes.

## 4. The rest of E-93

The rest of E-93 follows the work packages S0 to S12 of [ADR-2032](2032-webhook-deliveries-replace-github-reads.md) ([github-request-inventory.md](../github-request-inventory.md) section 8); this ADR plans no later part of its own.
The open points of part 1 map onto them as follows:

- **Success of a merge only through the database (point 8):** package S8, whose merge executor confirms a merge only by the `closed` delivery.
- **The request-level conditions of section 3:** they come before any consumer treats a stored `merge` as mergeable; the hub's consumers move onto the Agent DB with package S8, so no consumer of S8 reads the stored decision as mergeable before it carries them (per origin and per workgroup's kept constraints) or the consumer joins them itself from the Agent DB.
- **Serving the decision through the Agent API within 100 ms:** the read routes of section 4.4 of the inventory read the mirror with package S12; ADR-2032 names no route for the stored decision itself, so such a route is a change of its own on top of S12, with its contract, rights and read log.
  Amendment (#2298): it is served before S12 from `hub.core_pull_decision`, as the field `decision` of `GET /v1/orgs/{org}/pulls/{owner}/{name}/{number}` while `pull_decision_read` and `e93_agent_db_authority` are both on; S12 moves the routes onto the mirror without changing this answer.
- **Runtime enforcement** (a guard that refuses every GitHub call outside the synchronizer and the central executors): no package of ADR-2032 builds it; it stays an open point of E-93 for a decision after S12.

## 5. Rejected alternatives

- **Rules of its own for the decision:** a second rule set beside the executor's assessment would disagree with it on the same data; part 1 calls the executor's assessment.
- **A trigger on `hub.core_pull` that marks a decision stale:** it would run on every write of the reader also while the switch is off; the cycle re-assesses every open pull request instead.
- **Reading the executor's confirmation from columns nothing fills yet:** a merge could never be confirmed, or a queued request could be settled on a stale row; package S8 of ADR-2032 confirms from the stored deliveries instead.
- **A second inventory and a plan of later parts beside ADR-2032:** two lists of the same call sites would drift apart; ADR-2032 is the inventory and the plan.

## 6. Evidence

- `tests/platform/hub/evaluation/test_decide.py`: off reads and writes nothing; the decision equals the executor's assessment with every blocker; missing, stale, failed and contradictory data block; one write per open pull request; the cycle's position; a failing pull request never stops the pass.
  The hub-wide gates follow the executor's switches, and a closed gate never leaves `merge` or `person`.
- `tests/platform/hub/evaluation/test_decide_db.py`: the job with a real pool on the migrated schema - the stored rows, the verdict CHECK, the gate `merge_criteria`, a history version on a verdict change and none on a pass that changes only the times, and the end of the decision of a closed pull request.
- `tests/platform/hub/evaluation/test_decide_timing.py`: every statement within 100 ms per call, on the partial indexes.
- The table is registered in `storage/bounds.py`, `storage/history.py`, `backup/tables.py` and the schema tests; the switch in `features.json`, `features.py`, the config contract and the feature tests.

## 7. Amendment (#4602): what the pages call ready to merge follows the stored decision

- **The defect.**
  The stored `merge_ready` of `hub.core_pull` ([ADR-1137](1137-the-hub-keeps-the-pull-requests-of-the-core-repositories.md) section 5) follows from the row alone: its reviews, its checks and GitHub's merge state.
  The hub's merge knows more, for example that the aggregate status of the light checks judged an earlier definition of the checks (`aggregate_earlier`), so a page and the CLI called a pull request ready to merge that the hub held.
- **The decision.**
  A read answers `merge_ready`, and the class `merge_ready`, only while nothing of the stored decision holds the pull request; otherwise it answers `merge_hold`, the condition that holds it.
  What holds it is stored on the row before a page asks (below), so lists, filters, counts and the task's attention follow the same rule.
- **Nothing holds** a pull request when the decision is of exactly this head, this state of the row and the hub's present merge policy, lets it merge (`merge`, or `person` without a blocker) and rests on facts at most 600 seconds old.
  In addition no freeze and no closed gate holds every merge, no newer check of GitHub's merge commit failed or runs, and the hub's executor can merge for the organization.
- **`merge_hold`** is the entry of the tree of the merge conditions that holds it: its `kind` and what was `found`, the words of the page of the pull request.
  The job `evaluation.decide` stores it with the decision (`rules.hold`), named by the same tree from the decision's first blocker (`agent_hub.mergepolicy.tree.held`).
  Without a decision of this head it says that the commit is not judged yet, with a changed row or older facts that the hub reads it again, and with a failed assessment that it failed.
  A decision on older facts names no blocker of before either, whatever its verdict.
- **Where it is stored (#4878).**
  Four columns of `hub.core_pull` hold it: `decision_hold`, and `merge_hold`, `shown_merge_ready` and `shown_class`, which follow from it and the row (hub migration `20261231145500_core_pull_merge_state`).
  The trigger `core_pull_merge_state` ends a hold in the statement that changes the row, so no page shows a decision of an earlier head or state.
  The job `evaluation.hold` (`agent_hub.evaluation.hold`) stores everything no write of the row says: a new decision, the freeze, the gates, the executor, the merge policy, a check of the merge commit and the age of the facts.
  It begins at once after the events that change its answer, and orders its own pass for the moment facts end; its interval of 5 s is the safety net.
  Rejected: the hold in `hub.core_pull_shown` for every page, since that table holds only the pull requests of one page and follows the row up to 5 s later.
  Rejected: columns of the decision, or a write of the row in the decision's transaction, since both let a writer hold the locks of two tables.
- **A person's merge is no hold:** a `person` without a blocker has every condition met and is still called ready to merge; a blocker only a person can take, such as a protected path, is named.
- **A repository read only for the overview** has no decision and no merge by the hub, so its `merge_ready` stays that of the row.
- **Why the stored decision:** a second derivation could disagree with the merge, and the assessment is too much work for a request; the decision is one row by its primary key.
  The columns `merge_ready` and `class` of `hub.core_pull` stay the facts of the row.
- **The page "Pull Requests"** reads stored rows only ([KONZEPT E-101](../KONZEPT.md#e-101)): the job `coordinator.next_steps` stores the hold in `hub.core_pull_shown.merge_hold` (hub migration `20261231000500_core_pull_shown_merge_hold`), and such a pull request is `waiting`.
- **Evidence:** `tests/platform/hub/evaluation/test_hold.py` (the job and the trigger) and `tests/platform/hub/pulls/routes/test_merge_hold.py` (each condition as every page answers it).
- **Not covered**, as in section 3: the conditions of one merge request, which only its own page shows.
