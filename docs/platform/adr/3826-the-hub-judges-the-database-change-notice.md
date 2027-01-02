# ADR-3826: The hub judges the database change notice and requires the aggregate of the platform's light checks

Status: Accepted (2026-12-28), on the task order of that day: the hub merges finished pull requests of the private API repository by itself.
It amends the facts of auto-merge of [ADR-1316](1316-hub-work-runs-only-on-the-hub.md) P5 for the repositories whose light checks the platform runs itself.

- [KONZEPT](../KONZEPT.md): [E-88](../KONZEPT.md#e-88), [E-93](../KONZEPT.md#e-93)
- Deviates from DESIGN.md: no
- Summary: For the private API repository the hub decides the check `Database change notice` itself from the pull request text and its changed files, with a copy of that repository's rule.
  A head of a repository whose light checks the platform runs needs the aggregate status `agent/ci` passed on the head.

(Numbered after its pull request, `adr/README.md`.)

## Context

- The trusted `.github/pr-guard.json` of the private API repository requires its workflow of the notice with the check `Database change notice`.
- The platform runs the light checks of that repository itself (`agent_hub.coordinator.light.PLATFORM`: the statuses `agent/format`, `agent/checks` and their aggregate `agent/ci`).
  The hub dispatches no GitHub workflow of such a repository, and no runner takes its jobs.
- So the workflow never ran, and the hub's facts of every head said `checks` `failure` and `light_missing`.
  No finished pull request of the repository was ever merged by the hub, also one with both reviews clean and its three `agent/*` statuses green.
- Until now that missing run alone kept a head from merging whose light checks had not begun or had posted only a part.

## Decision

1. **The hub judges the control check.**
   `agent_hub.automerge.rules.database_notice` is a copy of the rule of the private API repository's notice script and of the workflow's treatment of a cut file list, in Python.
   A changed `migration/<name>.js` directly in `migration/`, not below `migration/seed/`, requires the exact line `⚠️ 🗄️ Attention: database change` in the visible text of the pull request; a rename counts under its old name too.
   A list of changed files that may be cut or did not read requires it as well.
   Text inside `<details>`, HTML comments, fenced, indented and inline code, an HTML tag's attributes and an image's alt text does not count, and the variation selector 16 is left out on both sides.
   A pull request into another base than `develop` passes, as the workflow passes it.
   The copy keeps JavaScript's behaviour exactly (its whitespace, `trim`, `.`, `$` and ASCII-only `/i`), and every case of that repository's test of the rule stands in its test, on synthetic fixtures with invented names.
   The expressions that could backtrack over a whole text are written out as scans, so a text of 64 KiB is judged in linear time.
2. **Where it applies.**
   `database_notice.CHECKS` names the repository, the workflow path and the check name; today the private API repository alone.
   The build of the facts judges the check for such a repository on every head from the text and the files it read itself, whether or not the trusted file still requires the workflow (a companion change of that repository takes it out of the required ones after the rollout).
   It needs no read of GitHub beyond those of the build.
3. **What a failed judgement does.**
   It is a failed check of the head, as a red run of that name would be: `checks` is `failure`, `red_checks` true, and the triage of a coordinated task says so, without a run to start again.
   The tree of the merge conditions names it with the reason `notice_missing`, and the job that fixes red checks tells the session to put the line into the text.
   What the light checks alone say stays beside it (`check_details.light`), so their start and their state never follow from the judgement.
4. **What a passed judgement does.**
   While the workflow has no run on the head, the judgement stands in for that run and its named check wherever the lifecycle is read: the required state, `light_missing`, `lifecycle_open`, the checks not started, `checks_running`, the triage and the light-check rule of the gate (`gate.light_passes` with `judged`).
   A failed judgement stands in for the run as well, as a red one.
   A run of the workflow that exists on the head decides as before; the judgement never lifts it.
   The judgement alone is no check that ran: a head with nothing else has the checks `none`.
5. **The aggregate of the platform's light checks.**
   A head of a repository of `light.PLATFORM` needs the status `agent/ci` (`light.STATUS`) on the head itself, whatever its lifecycle requires, also when that requires nothing.
   Without it `checks` does not pass, `light_missing` is true, and it is named as not started; pending or failed, it counts like every status.
   The names of the single checks (`agent/format`, `agent/checks`) are not required as well.
   `agent/ci` passes only when at least one check ran and every check of the head passed (`agent_runner.ci.aggregate`), and a check of the base that is renamed, or the setting `statuses` `aggregate`, would hold a required single name for ever.
   A repository in the setting `statuses` `checks` posts no aggregate: its heads stay held and named, which fails closed.
6. **Nothing new is dispatched.**
   `light_missing` was true on every head of the private API repository before; every reader of it already leaves a repository whose light checks the platform runs out of any start on GitHub (`agent_hub.prflow.plan`, `agent_hub.prflow.start`, `agent_hub.prflow.facts`), and the coordinator reads that repository's light checks from `agent/ci` (`coordinator.store.light_absent`).

## Consequences

- A finished head of the private API repository with `agent/ci` passed and no migration, or a migration with the line in its text, has `checks` `success`, and the hub's decision orders its merge.
- An edit of the pull request text changes GitHub's `updated_at` of the pull request, which moves `hub.core_pull.changed_at`, so the kept facts are stale and built again with the new text.
- When the private API repository changes its rule, this copy changes in the same way; its test holds the cases of the repository's test.

## Amendment of 2026-12-28: a merge rule, the controller's own aggregate and nothing in the request

On the findings of Review 2 of its pull request.
Points 2, 3, 4 and 5 of the decision change as follows and point 6 is new; the rest stands.

1. **Where it applies is a merge rule (replaces point 2).**
   Whether the hub judges the notice is the field `database_notice` of the organization's merge rule per repository and base (`hub.core_merge_rule`, [ADR-1153](1153-a-merge-never-waives-review-2-or-its-fixes.md)), no constant of the code.
   It is a policy setting, no feature switch: false without a row, kept by a save that does not name it, refused for `main`, audited in `org.merge_rule` with the values before and after, and set on the page "When the hub merges" and with `agent-platform repo merge-rule set --database-notice on|off`.
   The build reads the bases of the repository once when it is taken (`mergerules.noticing`); a pull request into another base of a repository with such a rule passes, as the workflow passes it.
   The facts, the light-check rule of the gate and the coordinator read that one selection: the build judges from it, the gate gets the workflow path only with it, and the coordinator's job names the step of the line only when the kept facts hold a failed judgement (`Facts.notice`, `Order.notice`), never by the name of a repository.
   The migration `20261228201500_merge_rule_database_notice` seeds `develop` of the private API repository, so the judgement holds from the first start.
   It names that repository because the database holds nothing it could be derived from: the trusted file that requires the workflow lives in the repository and is read per head, kept facts name the check only for a pull request built recently, and the companion change of that repository takes the workflow out of its trusted file after the rollout.
   The judgement is right in both states of that file: while it still requires the workflow with exactly that one check, the judgement stands in for the missing run; once the workflow is taken out, nothing waits for a run and the judgement alone holds a migration without the line.
2. **The stand-in only for exactly the implemented check (amends point 4).**
   The judgement lifts the workflow and stands in for its run only where the lifecycle names exactly the one check the judgement implements for that workflow (`database_notice.stands_for`); a workflow that requires more, or names its checks otherwise, stays required with its run, in the facts, the lifecycle and `gate.light_passes` alike.
3. **The aggregate counts only from the CI controller (amends point 5).**
   Of the statuses `agent/ci` of the head only the newest one of the CI controller's account counts (the account of the platform's GitHub App, `light.controller`), and only when its description carries the digest of the base's current `.agent/ci.json` (`gate.version_in`, `gate.version_of`, as the controller stamps it).
   A status of another account, one of an earlier definition and a list, definition or account that does not read count none: the head stays held and the tree names why (`aggregate_foreign`, `aggregate_earlier`, `aggregate_unread`).
   A finished head is not held for ever: when the base's definition changes, the controller ends the head's checks with `new_definition` and attributes the head anew on its next poll (`agent_runner.ci.controller._followed`), so a new aggregate under the new digest follows without anybody starting it.
   The build judges one consistent state, and a build whose evidence does not agree is neither counted nor remembered:
   - the definition is read at the base's SHA that the build's own answer of the pull request names (`hubfacts._definition`), never by the base's name, whose answer the builds of a pass share for up to 30 seconds;
   - GitHub's list of the head's statuses is read newest first, page by page and only until the controller's newest status of the context is found, within ten pages (`hubfacts._newest_own`); GitHub documents that order, and the build checks it: every ID falls below the one before, across pages too, else nothing counts;
   - that check alone does not prove that no status is left out: each page is asked only after the one before it was answered, so a status posted in between shows an item twice and breaks the order; no page after the first is asked ahead (`hubfacts._ahead`, `learn` keeps none for `warm`), as one answered early could miss the item a newer status pushed down;
   - the newest status of the context in that list must be the one the head's combined status shows, or the hub's mirror in its place, by GitHub's ID and state (`hubfacts._agrees`); where they disagree the head counts no better than the worst of them, is held as unread, and the build notes the fault `disagreed`, so it is not remembered and is built again at the waits of a passing failure;
   - an aggregate that did not read (the controller's account, the definition, the list or its order) notes the fault `aggregate_unread` (`hubfacts.UNREAD`) likewise, so the head is not held by a remembered build after the cause is gone, and a lasting cause costs only the waits of `told.AGAIN_S` (0, 4, 15 and 60 seconds), no loop of builds.
4. **Nothing is computed in the request (amends point 3).**
   The failed judgement and the reasons of the aggregate stand in the kept facts where the refused rows of the list of test runs stand (`check_details.HELD`), so the merge conditions read them as they read those rows; `GET …/merge-conditions` and the tree are as before this decision but for the four words of the tree.
   The link of each held entry is chosen by the fixed map `tree.HELD_LINKS` from its stored word alone: `notice_missing` to the pull request, whose text is repaired, every `aggregate_*` to its checks, and a row of the list of test runs to its files as before; a lookup, nothing counted or judged in the request.
   A failed judgement keeps the triage's runs to start again and whether a check still runs.
5. **The last read decides (new).**
   The build raises `Moved` when its last read of the pull request shows another head, text, base or number of changed files than it began with, so no kept judgement stands on a text that changed during the build; the next build reads the new state, and an edit delivered during a build whose answer the deliveries proved makes the facts due again.
   A build that judged the notice or the aggregate asks GitHub for that last read whatever the deliveries prove (`hubfacts._last_read`): the deliveries prove that the pull request is open at the same head, not its text or the SHA of its base.
   Such a build also compares GitHub's figures of the files, and where the base moved during the build it reads the definition at the new SHA: a different definition raises `Moved`, the same one keeps the build, so a busy `develop` starves no build (`hubfacts._tip_judged`).
   A build of any other repository asks nothing more than before.
6. **Every stored rule counts (new).**
   An admin's save leaves an organization at most 100 rules, but a migration that seeds a rule adds it whatever was stored, so an organization at the bound holds more.
   The readers of one repository's rules that a build enforces (`mergerules.gated`, `repairing`, `noticing`) take no bound; every read of all rules is bounded by `mergerules.STORED_MAX`, the 100 and the at most 10 rules the migrations seed, which a test counts from the migrations.

## Amendment of 2026-12-29: unproven evidence, a moved merge base and kept facts of an earlier judgement

On the findings of Review 2 of #3884.
Points 3 and 5 of the amendment of 2026-12-28 change as follows, and point 7 is new; the rest stands.

1. **An entry whose creator does not read is unproven (amends point 3).**
   In GitHub's list of the head's statuses, an entry of the context `agent/ci` above the CI controller's newest one whose creator does not read (no `creator`, no login, or a login that is no text) may be the controller's own newer failure.
   It is no longer passed over: the list answers nothing (`hubfacts._newest_own`), the head is held as `aggregate_unread` and the build notes that fault, so it is neither counted nor remembered.
   An entry that reads as another account's is passed over and never counts, as before.
2. **A moved base proves the judged files (amends point 5).**
   GitHub lists the files of a pull request since the merge base of its base and its head.
   A base that moves during a build can bring another merge base, with an ordinary file swapped for a migration while the number of files, the added and deleted lines and the definition of the checks stay the same.
   A build whose base the notice's rule selects therefore compares, where its last read names another base SHA than its first, the new base's SHA with the head (`GET …/compare/{base}...{head}`) and raises `Moved` unless that comparison names exactly the files it judged, by name, old name and state (`hubfacts._files_moved`).
   A comparison that does not read, names another number of files or cannot name them all on its one page (300 counted files or 300 entries or more, third amendment) moves the build as well; the next build reads the new list.
   The comparison of two SHAs is kept for good (`SETTLED`), so it costs one request per new base and head, and only such a build asks it: a base that did not move, a cut list (judged as the worst case already) and every other build read nothing more.
3. **Kept facts carry the version of the judged evidence (new, point 7).**
   Facts that a hub before the current judgement kept as green may say green where the current build holds the head.
   Every build that judges the aggregate or the notice keeps the version of that judgement (`hubfacts.EVIDENCE_CHECK`, `EVIDENCE_VERSION`), following the precedent of the state of the rows of the heavy runs ([ADR-3478](3478-review-1-then-the-light-checks-then-the-heavy-runs.md)).
   No decision takes facts of another version, nor facts without one of a repository whose light checks the platform runs (`hubfacts.fresh`, `decidable`, `evidenced`).
   Every deciding reader therefore names the pull request's repository: `kept_many`, the merge executor and its assessment, the constraints, the hub's own path for pull requests without a link, the coordinator, and the assessor of Ready and the pull request flow (`agent_hub.prflow.facts`).
   `due` builds such facts at once, ranked like aged ones (`hubfacts._UNNAMED`), so after a deployment that changes the version the facts of the hub before it are rebuilt in the first passes instead of standing until they age.
   The version is no part of the facts key, so no attempt is ordered again for it alone.
   A change of what the judgement accepts takes a new version.

## Second amendment of 2026-12-29: forms of a login and of a file entry, and the repositories of the notice

On the findings of Review 2 of #4212.
Points 1, 2 and 3 of the amendment above change as follows; the rest stands.

1. **A login no account can have is no login (amends point 1).**
   A creator login that is only whitespace, holds a space or another sign or letter, or is longer than 39 characters can be no GitHub account (`agent_hub.automerge.rules.reviews.LOGIN_RE`, the form the hub reads logins by elsewhere).
   Such an entry above the controller's newest status reads as an unidentified creator: the list answers nothing and the head is held as `aggregate_unread`.
   A login of that form, a bot's `name[bot]` included, still reads as another account's; a hyphen at its start or end is kept as such, since the hub does not know every login GitHub allowed in the past.
2. **An entry out of form proves no file (amends point 2).**
   A file entry that is no object, has no name or state as a text that is not empty, or has an old name of another kind proves nothing (`hubfacts._formed`).
   One in the comparison of the moved base, or in the judged list, moves the build, also where both sides name the same one.
   A build whose own list has such an entry judges the notice as for a cut list and compares nothing at its last read (`_judged_files`), as for a list that does not read, so the same answer never moves the build again and again.
3. **A repository the notice selects owes the mark (amends point 3).**
   Every build of a repository a rule with `database_notice` selects judges the notice and keeps the mark, so facts without it there are of a hub before the mark or of a build before the rule.
   Each deciding statement adds the rule as it is now to the facts it reads (`mergerules.NOTICE_OWED`, through `holds.FACTS` or `mergerules.with_notice`): the few rules of the notice and their repositories, read once per statement and probed for each row, in the statement it already runs.
   `hubfacts.evidenced` refuses facts without the mark there as for the platform's repositories, and `due` makes them due at once (`hubfacts._OWED` with `mergerules.NOTICED`, the rules read once per statement).
   Facts of every other repository stay as they are, and the fact is no part of the facts key.
   The merge outside the core repositories asks `evidenced` as well (`records.outside_merge.facts_of`); such a repository takes no rule of the notice, so it refuses only another version.
   The view of the merge conditions now carries what `fresh` reads of the facts (the state of the rows, the mark and the notice); without them it never held kept facts fresh.
4. **A new version.**
   The judgement accepts less than before, so the version is new (`login-form-formed-files` after `unidentified-creator-moved-files`): facts marked with the earlier one are due at once and decide nothing until they are rebuilt.

## Third amendment of 2026-12-29: the states of a changed file, and the view of the conditions

On the findings of Review 2 of #4245, Reviews 1 and 2 of #4264 and Review 1 of #4277.
Points 2, 3 and 4 of the second amendment change as follows; the rest stands.

1. **A file proves itself only in a form GitHub sends (amends point 2).**
   GitHub's diff entry names one of seven states (`added`, `removed`, `modified`, `renamed`, `copied`, `changed`, `unchanged`) and an old name (`previous_filename`) for a renamed or copied file only.
   An entry proves its file only as such: a name that is a text and not empty, a documented state, and an old name as such a text exactly where the state is `renamed` or `copied` (`hubfacts._formed`, `MOVED_STATES`, `PLACED_STATES`).
   A renamed or copied file without its old name (absent, null, empty or of another kind) may hide a migration renamed away, since the notice reads the old name too; before, a missing key read as an old name and both sides of the comparison proved the files.
   An old name on another state, and an unknown state, say what GitHub does not and prove nothing either; the hub keeps a key of a file only where GitHub sent it, so a form GitHub sends is never held.
   A list that names a path twice proves no file, since GitHub lists each path once (`_formed_files`); a new file at the old path of a renamed one is two paths and proves its files.
   The one exception is a type change (a regular file to a symbolic link or back): git splits it into a removal and an addition of the same path, and GitHub lists both entries while `changed_files` counts the path once (`TYPE_CHANGED`).
   GitHub's documentation does not state this; it is observed on 2026-12-29 by GitHub's public API.
   pingdotgg/t3code#7171 has `changed_files` 1 with two entries, `removed` and `added` of one path, in its file list and in the comparison of its base and head.
   yotamleo-org/Himmel#3867 has `changed_files` 52 with 55 entries for 52 paths in both.
   In both, the added and deleted lines of the entries add up to the pull request's figures.
   A type change combined with a rename, such as a symbolic link replaced by the content of a deleted file, comes as the removal of the path and a rename (or copy) onto it (`_remade`).
   So a path may stand twice exactly when one entry is `removed` and the other `added`, `renamed` or `copied` to it; every other repetition (the same state twice, three entries, a pair with another state) stays out of form.
   The hub facts count the observed pair of `removed` and `added` as one file (`_file_count`) in three places that set a list against `changed_files`: the read of `GET /pulls/{n}/files` (`changed_files`), the comparison that stands in for it (`_file_facts`), and the comparison of a moved base (`_files_moved`), where the same pair keeps the build and a file more or less moves it.
   How GitHub counts a removal with a rename or copy onto the same path is not observed: the read of the list counts it as two, so neither answer makes a complete list look cut, and the comparison of a moved base accepts one or two for it (`_remade_count`), so a count that differs only there does not move the build.
   A comparison of `COMPARE_FILES` (300) or more entries proves no completeness, whatever it holds: its full page may be cut, even between the two entries of a pair, and still agree with GitHub's count.
   It never stands in for the paginated list, and it moves a build whose base moved, as elsewhere in the repository.
   A pull request of 300 counted files or more asks no comparison for its files; one of fewer whose comparison has 300 entries or more (a type change is two entries and one file) asks it and then falls back; both are read page by page.
   The comparison of the same pair asked only for the merge base (`declared.merge_base`) takes no file from its page and is asked whatever the count.
   Not covered: `rules/pull_text.markdown_only` still compares the plain length, since it must give the device's answer for the same input (`test_text_parity`); there a type change makes the list look one entry longer, which holds no pull request.
   The notice judges both entries, so a type change of a migration needs the line.
   A renamed or copied entry whose old name is its own name says what no rename or copy is and is out of form (`_formed`).
   The entries of a list are not judged against each other: git's detection of renames and copies lists a file split in two as two renames from one path, files swapped as crossing renames, a chain of renames, a new file or a symbolic link at the old path of a renamed one, and a copy of a file that is changed as well.
   Both sides are compared entry by entry and the notice reads every name, so no rule between entries adds safety.
   A build whose own list is out of form judges the notice as for a cut list and compares nothing at its last read, as before, so it never loops.
2. **The view reads the facts as the enforcement does (amends point 3).**
   The view of the merge conditions takes each key of the kept facts it reads (`merging.conditions.VIEWED`) exactly as the facts have it: absent where they lack it, a JSON null as null.
   The enforcement reads a key with null as present, so dropped nulls showed constraints as held that the enforcement refuses.
3. **A new version (amends point 4).**
   The judgement accepts less than before, so the version is new (`login-form-file-states` after `login-form-formed-files`): facts marked with the earlier one are due at once and decide nothing until they are rebuilt.
   The type change of point 1 takes one more (`login-form-type-changes`): a list one file short behind the second entry of a type change was read before and is cut now, so the judgement accepts less there as well.
   The full comparison page of point 1 takes another (`login-form-full-pages`): a page of 300 entries or more stood in for the list before and proves nothing now.

## Amendment of 2026-12-30: the definition at the tip of the base branch

On the defect #4579 repairs.
Points 3 and 5 of the amendment of 2026-12-28 change as follows, with a new version of the evidence; the rest stands.

1. **The hub judges by the definition the controller stamps (amends point 3).**
   The CI controller reads `.agent/ci.json` at the tip of the base branch, by its name.
   The hub read it at the base's SHA of GitHub's answer of the pull request, which GitHub does not move with a push to the base.
   So after a change of the file every open head whose recorded base was older was held as `aggregate_earlier` for good, whatever the controller posted, and a green result of the old definition still counted there.
   The build now asks GitHub for the tip of the base branch itself (`GET …/git/ref/heads/{base}`, `hubfacts._tip`) and reads the definition at exactly that SHA.
   The tip is always asked and never shared between builds (`AppRead.fresh`), and the file is still never read by the base's name, whose shared answer could be of before a push.
   An aggregate stamped under any other definition than the one at the tip never counts.
   A tip that does not read holds the head as `aggregate_unread`, as a definition that does not read does; the hub never falls back to GitHub's recorded base.
2. **The last read asks for the tip again (amends point 5).**
   Whether the definition changed during the build is judged by the tip read at first and the tip read at last (`hubfacts._tip_judged`), not by the bases GitHub records in its two answers.
   A tip that moved with the same definition keeps the build; another definition, or one that does not read at the new tip, raises `Moved`.
   The comparison of the judged files still follows GitHub's recorded base, since GitHub lists the files of a pull request from it.
3. **A push to the base and a merge of the hub outdate the kept facts (new).**
   A push that takes the merge state of an open pull request from current to not current moves its `changed_at`, so its facts are built again at once.
   A push while the merge state is not current changed nothing, so facts built since the push before could decide under the old definition until the queued read.
   For a repository whose light checks the platform runs, such a push now moves `changed_at` as well (`agent_hub.pulls.handoff`), whatever files it changes, since a delivery's list of files may be cut.
   A merge of the hub in such a repository does the same at once for every other open pull request of the base (`agent_hub.merging.executor._base_moved`), before the next request of that base runs, so none merges under the definition the merge replaced while the push event is on its way.
   A remembered build stands on the proven tip of its base, so a push never renews it.
   A push whose delivery is lost shows with the reader's reconciliation (second amendment, point 1), and facts older than `MAX_AGE_S` decide nothing in any case.
4. **A new version (`definition-at-base-tip` after `login-form-full-pages`).**
   Facts kept by the hub before may hold a head wrongly or pass one wrongly, so they decide nothing and are due at once after the deployment.
   The heads held until then are judged anew without a push of their own.

## Second amendment of 2026-12-30: a merge decision is bound to the tip and to the facts it judged

On the findings of the reviews of #4579, which #4601 repairs.
Point 3 of the amendment above is extended, and points 2 to 6 are new; the rest stands.

1. **A lost delivery and an unlisted base outdate the facts as well (extends point 3).**
   The reader's reconciliation moved the kept head of a branch without touching the open pull requests into it, so facts judged at the old head stayed usable after a lost delivery.
   Where a read finds a listed branch at another head than the kept one, the merge state of every open pull request into it is no longer current and its `changed_at` moves (`agent_hub.pulls.store.write_branch`).
   This holds in every repository, since GitHub computed the merge state for the old head too; each of these pull requests is read once more, as after a delivered push.
   A delivered push now does the same for a base the hub does not list (`agent_hub.pulls.handoff._push`): the merge state and the definition are those of the base's tip, whether the hub lists the branch or not.
2. **The facts name the tip they were judged at (new).**
   In a repository whose light checks the platform runs, the build keeps the tip it read last as the fact `base_tip` (`hubfacts.BASE_TIP`), null where the definition did not read.
   In any other repository only a build that left out a skipped run of a deleted workflow keeps it ([ADR-695](695-auto-merge-per-task-and-pull-request.md), addendum of 2026-12-31).
   The merge executor writes no merge while that tip differs from the head the hub keeps of the listed base (`hubfacts.at_tip`); such a request waits for the next build, without an attempt.
   The fact is no part of the facts key.
   A base the hub does not list has no kept head, so there the delivered push, a merge of the hub and the age of the facts end them.
3. **The executor writes only on exactly the facts it assessed (new).**
   GitHub's merge write pins the head of the pull request, not its base, so a push between the assessment and the write was not noticed.
   The assessment names the generation of the kept facts it judged, the times of the build and of the read it followed (`merging.policy.Assessment.generation`).
   The last check before the write, and again the check right before every send, ask whether the same generation is kept, still decides and stands on the kept tip (`merging.executor._facts_moved`).
   Otherwise nothing is written and the request goes back to `queued` with the reason `facts_pending`; beyond `FACTS_WAIT_SECONDS` it ends as a request whose facts never came.
   A merge a person makes on GitHub is not concerned.
4. **A missing definition is final only when GitHub said so twice (new).**
   Right after a push GitHub may answer `404` for a file that is there.
   The first `404` of `.agent/ci.json` at a SHA therefore proves nothing: the head is held as `aggregate_unread`, and for `DEFINITION_SETTLES_S` (30 seconds) no request is sent (`hubfacts.AppRead._defines`).
   Then GitHub is asked once more: a file heals the read, a second `404` is kept for good.
   A repository without the file pays at most two requests for the file and one for the commit for each tip, never one for each build.
5. **Other uses of GitHub's recorded base as the tip (new).**
   The review rules bind by `REVIEW.md` at the tip where the build knows it (`rules.guard.guarded` with `rules_at`); the history of a reviewed head stays compared with the recorded base, after which every commit of the pull request is.
   Where the tip answers `404` for `REVIEW.md`, the recorded base decides (`guard_reviews.guard_reviews`), since that answer may be GitHub's lag right after a push and is kept for the commit; so it never lifts the rules by itself.
   The price is that rules the base removed bind until GitHub's recorded base moves, as before this amendment, and that a lagging answer for a file the push added leaves the rules unbound until the next push to the base.
   The rule of two answers of point 4 is not taken here: a clean review would read as missing for its 30 seconds after each push to the base of a repository without the file.
   The pull request watch names the kept tip of the listed base as the `base_sha` of a conflict (`agent_hub.contexts.watch`), so a conflict with a moved base is noticed while the head stays.
   Its `text_mark` keeps GitHub's recorded base, since a push to the base changes no title or text and would make those of every open pull request into it due again.
   Auto-fix takes the listed tip for the base a current merge state holds for ([ADR-1088](1088-the-hub-orders-the-fix-of-a-conflict-as-priority-1.md)).
   The names of the heavy checks, whose leftover statuses count nowhere ([ADR-4552](4552-no-heavy-check-runs-in-the-ci.md)), come from the definition at the tip too (`hubfacts._heavy`): at the recorded base, a check the base names heavy only since then would hold every open head by its leftover for good.
   A heavy check the base removed since would do the same at the tip alone, because no controller posts on its context any more.
   So where a status or a check run of the platform's App that did not pass stands on a name the tip does not define, the definition at the recorded base is read as well, and what it names heavy is left out too.
   A check the tip defines as light always counts, and where the tip defines no check every status counts.
   A build that read the recorded base is not remembered, as before this amendment, and is built again at its ordinary time.
6. **The version of the evidence stays.**
   What the judgement accepts did not change, and facts without `base_tip` write no merge into a listed base until their ordinary rebuild.

## Third amendment of 2026-12-31: an answer the base moved under is no merge state, and one lock order

On the findings of the second review of #4601, which #4721 repairs.
Points 1 and 3 of the second amendment are extended; the rest stands.

1. **A read is bound to the base it began at (extends point 1).**
   A push could outdate the merge state while GitHub's answer, computed for the tip before, was on its way, and the write of that answer made the merge state current again.
   Before the first request the reader notes what the hub knows of the bases (`agent_hub.pulls.store.Seen`).
   Of a listed branch these are the kept head, the head of the newest delivered push and the start of its unbroken chain, so a forced push back to the same head shows as well.
   Of an unlisted base it is the pull request's own row, its base, whether its merge state is current and its `changed_at`.
   So a push to an unlisted base now moves `changed_at` in every repository, not only where the platform runs the light checks.
   Where the base moved until the write, the last known merge state stays and is not current, and the pull request is read again after two seconds, like one whose merge state GitHub still computes.
   Any other change of a pull request into an unlisted base counts as a move too, and so does its first read; each costs one read more.
   So does every delivery of a check of its head or of a review that arrives during the read, since it moves `changed_at` as well.
   The merge state is then not current for these two seconds and current again with the next read, and the facts are built twice instead of once.
   That is the price of a base without a row of its own; a listed base does not pay it.
2. **One lock order for the writers of a repository's heads (new).**
   The reconciliation locked the pull requests into a moved branch and then wrote the checks of the next branch.
   The delivery of a check locks the check first and then, by a trigger, the pull requests of its head, so the two could wait for each other.
   The trigger runs between two checks of one writer, so no order of the rows alone serves all of them.
   The reconciliation's first page, the read of a pull request, the hand-off of a push and that of a check now take one advisory lock of the repository before those rows (`agent_hub.pulls.locks`, which names the whole order).
   The locks of the commits whose checks one of them writes (`agent_hub.pulls.sync.lock_head`, #4628) come before the row of the repository, and the lock of the heads after it.
   The reconciliation also locks every pull request it may write before the first one, in the order of their numbers, as the merge executor locks those of a base.
   It locks the row of the repository in a mode the foreign keys of other writers' rows pass.
   All four run in the background and in short transactions without a request to GitHub; no route takes the lock.
   Some routes take the claim lock of the repository, which the read of a pull request takes too: a device's involvement row and a task that is created, closed or opened again.
   So the lock of the heads comes before the claim lock, and nobody waits for the heads while a route waits for that one.
   The list's sync locks its rows of `core_repo` before the claim locks for the same reason (`agent_hub.pulls.sync`).
   Those routes also write rows of `core_pull`, which a push or a reconciliation holds until its end.
   The hand-off of a push therefore writes the open pull requests into the moved base in at most four statements, no longer in up to four for each.
   `tests/platform/hub/contexts/test_heads_lock_timing.py` measures the longest holds and the routes behind them against the maximum of an endpoint.
3. **The generation is that of the decision's own read (extends point 3).**
   The executor's assessor reads the request first, and the stored decision then reads the facts itself.
   The assessment named the generation of the first read: none where a build was kept only between the two, and then no later check asked about the facts.
   The decision now carries the generation of the row it was taken on (`agent_hub.evaluation.decide.Decision.generation`), so every assessment that passes on kept facts names one.

## Fourth amendment of 2026-12-31: every move of a base counts forward, and every writer of several rows locks them in one order

On the findings of the second review of #4721, which #4884 repairs.
Point 1 of the third amendment is replaced, its point 2 is extended; the rest stands.

1. **A move is a number that only goes up (replaces point 1).**
   The third amendment compared what the hub knew of a base before and after GitHub's answer.
   That missed a branch the reconciliation found elsewhere and back again, and a push to an unlisted base while the hub held the pull request as closed or on another base.
   It also took every change of a pull request into an unlisted base for a move, so a definite answer to its first read waited two seconds, and reviews arriving during each read could keep the merge state from ever being current.
   Now `hub.core_base_move` keeps the number of the newest move of each branch of a core repository, listed or not (`agent_hub.pulls.moves`).
   A delivered push gives the next number, and so does a head the reconciliation finds elsewhere, both under the lock of the repository's heads.
   A read notes the largest number of the repository before it asks GitHub; its answer is the merge state of the base's tip only while the base has no larger one.
   A push is numbered also while the repository is not listed, because a read that asked before may write after it is listed again.
   Nothing else counts as a move: no review, no check, no first read, and no listing or unlisting.
   A push whose transaction is still open when the read notes the number gets a larger one, so it costs a read more and never a stale state.
   - **No wait on the healthy path** ([KONZEPT E-105](../KONZEPT.md#e-105)).
     A definite answer is current at once, also the first one of a pull request the hub did not know.
     An answer the base moved under is asked again at once in the same read, up to three answers in all (`reader.OVERTAKEN_READS`), because GitHub has the new tip already.
     A base that moved under all three puts the pull request back into the queue without a delay, so other reads go on.
     The waits of 2 to 30 seconds stay for the one case they were made for: GitHub answers `UNKNOWN` because it still computes.
   - **A late page takes no move back.**
     The reconciliation notes the number before its first page too.
     Where a listed branch moved since and the page names another head than the row or none, the page may be the one of before: the row keeps its head, the branch is read again, its lists of that page are not kept and the reconciliation is not marked (`store.BranchWritten.older`, #4838).
     The number replaces the comparison of the branch's head, last push, chain and count of delivered pushes that #4838 and its follow-up made for this, because it also tells a branch that two reads moved away and back.
     It also replaces the times a branch was listed and unlisted, which #5195, #5265 and #5321 added to that comparison: they stood for a push to an unlisted branch, which has its own number here.
   - **A reopened or retargeted pull request.**
     A push outdates the open pull requests into the branch alone, so nothing marked the state of one that was closed or stood on another base.
     A reopen therefore makes the merge state not current, as a new head or base does, and an answer `UNKNOWN` keeps the last state current only for a pull request that was open on the same base before.
   - A push to an unlisted base moves `changed_at` only where the platform runs the light checks again, as in the second amendment: it no longer has to tell a read of the push.
2. **Several pull requests are locked in the order of their numbers, by every writer (extends point 2).**
   The order held for the statements of the hub's code, not for its triggers.
   A read held its pull request and then asked, through the trigger of a changed check, for a lower number with the same head, while the hub's merge held that one and asked for the first.
   The triggers of a task (closed, opened again or created) and of a repository's `coordinated`, and the count of the release pull requests, updated their rows in the order of the plan.
   A read now locks its own row and those of the same head together before it writes, and hub migration `20261231205001_core_pull_lock_order` lets the trigger functions lock the rows they write in the order of repository and number.
   The trigger of a check locks the pull requests of its head, but updates them only when one of them is due, so the many checks of one read cost one update.
   A delivery that gives a pull request a head takes the lock of that commit first, so none joins the pull requests of a head whose checks another writer writes.
   `tests/platform/hub/pulls/test_lock_order.py` proves it with transactions that wait for each other on a real PostgreSQL, the locks of the triggers included.
3. **The rows of several repositories are locked in the order of their IDs (new).**
   The sync of the list and the states of the reader's pass took them in the order of the listing, the signs of the ancestry in that of the IDs.
   All take that of the IDs now, and the pass writes its signs and its states in two transactions, since two ordered statements in one are not ordered together.
4. **The waits behind these holds are measured work.**
   A route that takes the claim lock waits for the end of a push, a reconciliation or a read, so its time contains the length of that hold.
   The test of it judged the maximum of an endpoint, 500 ms, but ran only in a measuring run, which then failed every statement over a flat 100 ms; a wait for a lock is one, so the test could never end green.
   Since then every endpoint has its own maximum and a statement that of its request (`agent_hub.http.maximum`), so both judge these waits by the same 500 ms, and no statement is taken out of the count.
   The figures are the row `WORK core_heads.routes_beside_holders` of the response times now, like the other reads beside a held lock, and that list judges them.
   The test runs in every run and prints each figure with whether it is within the maximum; it fails for it in a measuring run alone (ADR-3753).
5. **A hold writes each row once and the checks of a head in one statement (new).**
   The routes of point 4 exceeded 500 ms at the volume of the test, 1,000 open pull requests, about three times the most the hub's own repository had.
   The hold was the cause: a moved base wrote each of its open pull requests twice, first the merge state and then the time of the change, and each write runs the triggers and the history of the table.
   A reconciliation and a read also sent one statement for each check, 300 for the page of the test, while they held those rows.
   - The merge state, what follows from it and the time of the change are one write now, in the hand-off of a push (`handoff.NOT_CURRENT`) and in the reconciliation (`store.BASE_UNKNOWN`).
     For that hub migration `20270101031900_core_pull_own_change` lets the trigger keep a time the writer names where it is later than any the trigger would give.
   - All checks of a head are one statement (`store.WRITE_CHECKS`).
   - **Measured** on 2027-01-01 in one run in a test VM of 2 cores, each version with its own code, the slowest of 10 rounds in ms.
     The last version ran three times, and the slowest of its 30 rounds counts.
     The creation and the reopening of a task wait longest, since they also wait for each other and for the other two.
     The time of each ends with its answer, as at a caller in production: the test client does not wait for the scheduler, which places the session after the answer.

     | Version | Hold of a push | Longest wait behind it | Hold of a reconciliation | Longest wait behind it | Hold of a read | Longest wait behind it |
     | --- | --- | --- | --- | --- | --- | --- |
     | before #4628 | 1,583 | 1,762 | 286 | 416 | 58 | 217 |
     | before #4721 | 1,612 | 1,755 | 307 | 458 | 67 | 230 |
     | after #4721 | 313 | 467 | 356 | 506 | 77 | 249 |
     | with points 1 to 3 | 353 | 608 | 413 | 647 | 75 | 252 |
     | with this point | 189 | 343 | 165 | 315 | 40 | 292 |

     The slowest statement beside the last version took 245 ms, and three measuring runs of it gave 373, 335 and 304 ms as their slowest wait.
     Two more, after later changes of `develop` were merged, gave 424 and 483 ms; the list holds the newest.

## Fifth amendment of 2027-01-02: every push has its number whichever hub takes it, and the waits behind it are shorter

On the findings of the second review of #4884, which #5668 repairs.
Points 1, 2 and 5 of the fourth amendment are extended; the rest stands.

1. **The database numbers a delivered push (extends point 1).**
   The hand-off of the new hub gave the number, so a push that a hub of the version before took during a rolling start had none, and an answer of before it could pass as the current merge state until the next reconciliation.
   Every hub since hub migration `20270101060000_core_branch_place` writes the place of the pushed branch first (`handoff.PLACE`), for each row of the repository's name, listed or not.
   Hub migration `20270102043552_core_branch_place_move` gives the number there, by a trigger that takes the lock of the repository's heads before it, so the numbers still become visible in their order.
   The reconciliation of the hub before writes a head it found elsewhere without a number, so a read also notes the kept heads of the branches before it asks GitHub, and one that is another by the write counts as a move (`moves.Mark`, `moves.since`).
   Two such finds, away and back, lie a whole period of the reconciliation apart, longer than an answer is under way.
   No switch turns this on: the trigger comes with the migration, which runs before the new hub starts.
2. **The waits behind a hold are shorter (extends point 5).**
   The creation of a task behind a push exceeded 500 ms in two of three measurements, 502.7 and 512.7 ms.
   It waits for the rows of the moved base, and three parts of that wait were longer than they had to be.
   - The history of the rows compared every column of each pull request a push makes not current.
     Hub migration `20270102044800_row_history_merge_state` gives a change of the merge state alone a short way through `hub.keep_row()`, which keeps the same old values.
   - The holder kept its rows while its commit waited for the disk.
     The step of the relay (`webhooks.store.RELAY_LOCK`) and the first page of a reconciliation (`pulls.reader.FIRST_PAGE`) commit without that wait.
     A crash of the database can lose the last of them and loses nothing for good: the delivery is on the disk since its route answered and is relayed again, and the next reconciliation reads the page again.
     The routes themselves still wait for the disk, since a caller was told what they wrote.
   - The test measured connections that had planned none of their statements, which the served hub prepares before it uses a connection (`configure_warm`); it prepares them the same way now.

   `moves.OUTDATE` is now the one write `store.BASE_UNKNOWN` was.
   **Measured** on 2027-01-02 in one test VM of 2 cores, `develop` at `2dabaa60` and this change by turns, five times 10 rounds each, the slowest request of each time in ms (`tr-e7cd0ba57ec2`).

   | Version | 1 | 2 | 3 | 4 | 5 |
   | --- | --- | --- | --- | --- | --- |
   | before | 487.5 | 512.7 | 465.5 | 502.4 | 551.7 |
   | with this point | 370.0 | 378.1 | 367.9 | 396.1 | 364.0 |

   The median hold of a push fell from 175 to 187 ms to 131 to 148 ms.
   A test VM whose host stalls the disk still adds that stall to the commit of the route itself: an earlier state of this change, without the second part, gave up to 748 ms on such a host.
3. **A push to a repository that is not listed also makes its rows not current.**
   It had a number, which keeps out an answer of before, but an answer `UNKNOWN` after the repository was listed again kept the clean state of before the push.
   The push now outdates the open pull requests into the branch in every kept row of the repository's name (`handoff._outdate_beside`).
4. **A merge the hub completed is a move of its base.**
   The merge executor numbers it in the transaction that makes the facts of the base old (`merging.executor._base_moved`), so an answer of before the merge is refused also where the push event comes later.
   It gives the number alone: the rows are marked by the push event or the reconciliation, as for every other push, so an `UNKNOWN` answer between the merge and that event keeps the last state for that time.
   To mark them at the merge would also make the facts old in repositories whose light checks the platform does not run.
5. **A hand-off that fails keeps what the push proved.**
   The number is given in the savepoint of the signs, which an error of the rest does not roll back, and the merge states into the branch are made not current in a savepoint of their own after the failure (`handoff._outdate_failed`).
6. **A reconciliation writes the pull requests it locked, and no other.**
   It locks them in the order of their numbers, but a delivery could then reopen a lower one on the same base, which the reconciliation asked for while it held the higher ones.
   It now writes only those it locked (`store.lock_pulls`, `write_branch` with `reached`); one that joins meanwhile was written by its delivery, whose reopening makes the merge state not current by itself.
7. **The writers of several branches lock them in the order of their names (new).**
   The first page of a reconciliation, a check of a commit that is the head of several branches and the sync of the list took them in the order of the page, the plan and the list (`locks.lock_branches`).
   The sync takes no lock of the heads, so that lock did not keep them apart.
