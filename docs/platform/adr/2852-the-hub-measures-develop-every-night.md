# ADR-2852: The hub measures develop every night

Status: Accepted (2026-12-26), on the owner's order of that day.
It amends points 1 and 2 of [ADR-2559](2559-releases-need-fresh-results-of-the-heavy-tests.md): the measuring run is the one start of heavy tests without a person's order for each time; no push, pull request, label or workflow starts one.
Built in steps: the state of a run, its start and stop by hand, the placement of its VMs, the program they run, its pull request, the nightly start, the entries of repositories and the page are there.
Amended by [ADR-3245](3245-two-branches-never-conflict-in-a-result-list.md) (2026-12-27): the VM that enters the results writes the rows it entered into the file, and a row only an entry has gets its line then.
Amended by [ADR-3765](3765-the-platform-decides-who-reaches-a-repository.md) (2026-12-28, not built yet): from its package RA-07 on, a member reads only the runs of repositories they reach, and an admin of the organization all of them (point 11).
Amended on 2026-12-30 ([#4486](https://github.com/DFXswiss/agent/pull/4486)): a value of production stays only until its row would hold something back (point 18), the hub resolves a conflict of its open pull request itself (point 15), it builds the facts its light checks start on (point 17), and an entry can name the fewest cores of some test runs (point 10).
Amended on 2026-12-30 ([#4536](https://github.com/DFXswiss/agent/pull/4536)): the pull request also carries a line that gives a row nobody measured its value of production back (points 8 and 18), and a refresh of the open pull request that broke off is finished later (point 15).
Amended on 2026-12-31 ([#4596](https://github.com/DFXswiss/agent/pull/4596)): a refresh that broke off is finished from what the hub kept, without a read of GitHub (points 15 and 19), and a duration the VM reported decides whether it was slower, not the verdict beside it (point 18).
Amended on 2026-12-31 ([#4631](https://github.com/DFXswiss/agent/pull/4631)): the provider of the App checks by itself which refresh is still open, a pull request pointed at another branch is not refreshed (point 15), and the text counts an entered response time by its duration.
Amended on 2026-12-31 ([#4652](https://github.com/DFXswiss/agent/pull/4652)): the provider checks that again before each write, and of two passes at once the run keeps only one's commit (point 15).
Amended on 2026-12-31 ([#4683](https://github.com/DFXswiss/agent/pull/4683)): the hub notices a run that stands still, says since when and why, and tells one person (point 20).
Amended on 2026-12-31 ([#4666](https://github.com/DFXswiss/agent/pull/4666)): a line that changes the maximum a person set for its row, or brings a new row a higher one than the default, stays out (point 8).
Amended on 2026-12-31 ([#4771](https://github.com/DFXswiss/agent/pull/4771)): so does a new row without a maximum in a list that has them, and one whose name stands in a line of develop the hub cannot read (point 8).
Amended on 2026-12-31 ([#4689](https://github.com/DFXswiss/agent/pull/4689)): the hub sends each text of its pull request once more, so an older one that arrives late does not stay (point 15).
Amended on 2026-12-31 ([#4740](https://github.com/DFXswiss/agent/pull/4740)): half of the measuring VMs an organization may have are placed also while CI checks and test runs wait, so what waits never stops a run (point 12).
Amended on 2026-12-31 ([#4811](https://github.com/DFXswiss/agent/pull/4811)): a device something waits for gets such a VM only when no measuring VM is there and none ended there within 60 seconds, so two of them never hold it in turns (point 12).
Amended on 2026-12-31 ([#4804](https://github.com/DFXswiss/agent/pull/4804)): a run with a list the hub refused ends at once with a reason of its own (point 1).
Amended on 2026-12-31 ([#4819](https://github.com/DFXswiss/agent/pull/4819)): a row an unreadable line of develop holds back, or that left the list there, is named as not finished with this reason; below an unknown header nothing is entered, a CRLF is an ordinary line end, and only another run makes a row newer on develop (points 7 and 8).
Amended on 2026-12-31 ([#4851](https://github.com/DFXswiss/agent/pull/4851)): the hub also starts a run of the rows that would soon be too old, so no row turns develop red only because time passed ("The renewal between the nights").
Amended on 2027-01-01 ([#5052](https://github.com/DFXswiss/agent/pull/5052)): the VMs of a renewal whose row is soon too old go before waiting test runs, on one device per repository at a time, and a row whose VM no device takes is named (points 3 and 12, "The renewal between the nights").
Amended on 2027-01-01 ([#4984](https://github.com/DFXswiss/agent/pull/4984)): a repository can name a command that says after a red test run whether the VM itself still works, and a failure of the VM is no red result (point 6).
Amended on 2027-01-01 ([#5062](https://github.com/DFXswiss/agent/pull/5062)): the transaction that writes a standstill also sends its frames, every event counts by its own time, the named reason is that of the run itself, and an error while the hub writes one is shown at the run (point 20).
Amended on 2027-01-01 ([#5257](https://github.com/DFXswiss/agent/pull/5257)): a line that no reported duration covers is judged by the maximum it is written with, and the header of a list is no row (point 8).
Amended on 2027-01-01 ([#5325](https://github.com/DFXswiss/agent/pull/5325)): a value without a reported duration enters a line with another maximum only while the row still says the same, and the header of a list is no row (point 8).
Amended on 2027-01-02 ([#5781](https://github.com/DFXswiss/agent/pull/5781)): the admins are told before a row of develop is too old while nobody renews it, also in an organization without a setting ("The warning before a row is too old").

- [KONZEPT](../KONZEPT.md): [E-66](../KONZEPT.md#e-66), [E-67](../KONZEPT.md#e-67), [E-76](../KONZEPT.md#e-76), [E-87](../KONZEPT.md#e-87), [E-88](../KONZEPT.md#e-88)
- Deviates from DESIGN.md: no
- Summary: A measuring run starts every heavy test run and measures every endpoint of a core repository at one commit of develop, and opens one pull request with the new values.
  The hub leads it from start to end; no session and no model takes part.

(Numbered after its pull request, `adr/README.md`.)

## Context

- A release needs every row of the two lists of a repository renewed within 72 hours ([ADR-2559](2559-releases-need-fresh-results-of-the-heavy-tests.md)).
  Pull requests renew only the rows they touch, and the rest was run one by one by sessions.
- The hub already gives runner devices work without a session: the central builds ([ADR-538](538-a-runner-is-only-hardware.md) section 4c).

## Decision

1. A run belongs to one core repository and one commit: the head of develop at the start, as the hub last read it together with its two lists.
   The hub plans the run right after the start from the lists of exactly this commit: a run whose lists the hub does not hold within 15 minutes, or whose lists changed on develop before the plan, fails and says so.
   A run with a list the hub refused, because it does not know its form or the list is too long, fails at once with the reason `lists_refused` (amendment of 2026-12-31, [#4804](https://github.com/DFXswiss/agent/pull/4804)).
   The hub does not read that file again until a push changes it or a release of the hub reads by other rules ([ADR-2784](2784-the-hub-reads-the-lists-of-test-runs-and-response-times.md) point 7), so waiting changes nothing.
   The night still waits until 04:45 for a push that repairs the file (point 2), and a night without a run keeps `lists_not_read` for it.
   At most one run per repository is under way; a second start joins it.
2. The hub's clock starts one run per repository and night, from 02:00 in Europe/Zurich (`agent_hub.measuring.night`), a person any number after each other.
   It starts and plans the run in one step, only while it holds the lists of the newest head, so a push at that hour costs no night; until 05:00 it tries again every minute, and from 04:45 the night gets its run all the same, which ends with its reason on the page.
   A repository whose develop the hub never read has no commit to name, so its night has no run and is kept as a night without one.
   A run by hand that is under way holds the night back; when it is still going at 05:00, that night has no run of its own.
   A hub that restarts at that hour, as during a release, starts the run when it is back, and a change of the clocks gives neither two runs nor none.
   Only the hub of production has a night: one fixed line of the code names the environment, no switch.
   Every night that passes without a run of a measured repository is kept with one reason of a fixed list and shown on the page and by `measure list` (`agent_hub.measuring.nights`), also for an organization that has not set the task of its runs.
   The reasons are `no_task` (no task is set), `run_under_way` (another run of the repository had not ended), `not_read` (the hub did not know develop, its lists or a repository beside it), `lists_not_read` and `lists_moved` (the hub did not hold the lists of the newest head at the last pass), `start_failed` (an error of the hub) and `no_pass` (the hub did not look within the window).
   The job opens the row of the coming night of each measured repository beforehand, so after an outage every night the hub was down is named too, the oldest first, at most 30 per repository and call of `nights.keep`; a pass calls it once, and one that makes up for earlier ones more often ("What a pass could not record").
   A pass starts the runs before it records anything: a record that fails is logged, takes no start away and is made up for by a later pass ("What a pass could not record").
   A night begins with that row: the nights before a repository was measured, and those before this rule was built, are not named, because the hub kept no reason for them.
   A repository that leaves the measured ones before a night and is back only after its window has no such night: the pass that finds it gone keeps the time with the coming night, and only a pass that finds it back before the window ended takes that away.
   A night whose run failed or was stopped has a run and is no night without one; an environment without a night keeps none.
3. A run is a list of jobs, and a job is one VM: one per test run, one per batch of endpoints, and the last ones enter the results.
   The hub plans them from the two lists of develop it holds itself ([ADR-2784](2784-the-hub-reads-the-lists-of-test-runs-and-response-times.md)), so no VM reads a list.
   One VM renews or enters at most 200 rows, so that its report stays below 100 ms ([E-87](../KONZEPT.md#e-87)).
   The urgent VMs of the renewals are placed first (point 12), then the VM that enters the results, then the longest job.
4. The repository's own scripts run, measure and enter.
   The hub keeps the line a script printed for a row and gives it back to the script that enters it; it knows no format of a repository beyond that.
5. The device reports the finished rows of a VM when it ends, also when it was lost; the hub keeps them at once, so a restart of the hub loses none.
6. A red test run and an endpoint over its maximum are results and are never repeated.
   A VM the platform lost gave no result for its open rows: its job is placed once more for them, and after a second loss they stay as they were and are named as not finished.
   A VM a device refused before it existed ran nothing, so it costs no repetition.
   A test run can also end red because its VM failed, not the repository (amendment of 2027-01-01, [#4984](https://github.com/DFXswiss/agent/pull/4984)).
   So `.agent/measuring.json` may name a command `ready`, which the VM runs once after a red test run, for at most 30 seconds.
   When it fails or takes longer, the row gets no result and the VM counts as lost with the reason `setup_failed`, so the rule above for a lost VM holds, with no count of its own.
   When it passes, or the repository names none, the red result stands; a green test run and an endpoint are never asked.
   So a `ready` that always fails, or a test run that breaks its own VM every time, never gives a red row: the row stays as it was and is named as not finished.
7. A run with at least one result opens a pull request; a run without any, or whose rows are all newer on develop by then or stay out (point 8), fails and opens none.
   The latter has one reason for all of these causes, `nothing_changed`, and the page's sentence for it names each of them.
   It is ready for the person who merges it from the start, and its text comes from a template that names rows and values of the two lists alone.
   A repository has one branch for it, `measuring/results`, and at most one open pull request.
   While one is open, the next run writes a new commit to it that merges develop, never by force, and it then holds the newest result per row of its last five runs, beside which the renewals between the nights do not count.
8. The hub keeps the names, results and times of the rows, and never a file or an output.
   They are the next values of exactly the two lists the owner's exception to [E-67](../KONZEPT.md#e-67) covers ([ADR-2784](2784-the-hub-reads-the-lists-of-test-runs-and-response-times.md) point 6).
   The VM that enters the results reports each line it changed, as it was and as it is, and the hub carries those lines into the lists of the newest head of develop.
   A line that is not the assigned row with the result its VM reported stays out, and the row is named as not finished; the one exception is a value of production a row takes back (point 18).
   So does a line that sets or extends an ignore, or whose good result did not end one.
   So does a line that changes, adds or drops the maximum of its row or the reason of it (`max_ms`, `max_reason`), which a person sets; the hub compares the two as they are written, with their quotes, and judges a response time by the maximum.
   Below a header with the maxima, a row that gets its first line in the file has a maximum of at most 500 ms there, the default of the owner's rule of 2026-12-30, and no reason: a person writes the reason a higher one needs, and the pull request of a run does not run the check of the lists that asks for it (point 17).
   Such a first line without a maximum stays out, because the repositories' checks of the lists are red for it; below a header without the maxima none is needed.
   A line of develop the hub cannot read counts as the line of every row whose name stands in it, so no row gets a second line.
   A row without a readable line there stays out, is named as not finished with the reason that the line needs repair, and is not counted as entered: nobody renewed it, so it is not named as newer on develop.
   Below a header that is none the hub knows for the list, by its columns and their order, nothing can be compared: no line is entered, and every row of the run there is named in the same way, none as newer on develop or as gone.
   A row that left the list on develop while the run went on does not come back; it is named as not finished with this reason, not as newer on develop.
   The end of a line, LF or CRLF, is no part of it and makes neither a line nor a header unreadable; a list keeps the line ends it has.
   A line that says more, or has more columns than the header on develop, stays out, and its row is named as not finished and not counted as entered.
   A line is exactly one readable record without a line break or another control character; the hub keeps no other one.
   The ignore a row had is the one of develop's list with its entries, because an entry may set one or take it back beside the line of the file ([ADR-3245](3245-two-branches-never-conflict-in-a-result-list.md)).
   An ignore somebody sets or extends while the run measures takes no result away: the line comes with the ignore it had and lengthens none.
   A line somebody renewed on develop meanwhile stays, so the commit never takes a newer result back.
   A row counts as renewed there only when a column of the run differs from the line as it was: `duration_ms` and `measured_at` of a response time, `last_run`, `duration_seconds`, `cpu_cores` and `result` of a test run.
   When anything else of the line changed on develop, such as new columns of the list, the new values of the run enter develop's line, which keeps its name, its maximum with the reason and its number of columns.
   A duration the VM reported is then judged by the maximum of develop's line.
   That maximum also decides whether a line enters that no reported duration covers: an endpoint whose VM reported a verdict alone is within or over it as the verdict says, and a value of production a row takes back (point 18) is over it; else the row is not finished.
   Such a line also enters only while the row is good or not good as in the VM's own line; else the line stays out and the row is named as not finished.
   The header of a list is no row and never the line of one, also not for a test run named like its first column.
   A good result ends the ignore of that line; with any other one a list without entries keeps the ignore of develop's line, and a list with them takes that of the new line, because an entry may have taken back what develop's line still says.
   The hub judges the line as it enters it: one with an ignore the row does not have on develop, or with a later end, stays out, and the row is named as not finished.
   Beside entries it knows the ignores from its last reading of the list; where develop's files are others by now, every line with an ignore stays out.
   The hub reads the two files from GitHub for that moment and keeps neither.
9. Only the hub of production opens a real pull request, the first one from a run an administrator starts by hand (owner's decision).
   No other environment gets a real credential for it: there a run ends with its results and the reason `github_not_configured`, at once, and only tests write against the stand-in for GitHub.
10. A repository joins by its entry in `src/agent_hub/measuring/repositories.json` and by nothing else.
    A repository is entered once its develop says how it is measured (`.agent/measuring.json`), so that no run starts that cannot end.
    The VM of a test run has the cores of the row's last run, but never fewer than the entry names for the repository (`least_cores`) or for the runs whose name begins with a text (`least_cores_of`).
    A row may come from a run on GitHub, where 4 cores have 16 GB, while a VM of 4 cores has 8 GiB: without the least a run that needs more memory would fail there every night and its row would never be renewed (amendment of 2026-12-30, [#4486](https://github.com/DFXswiss/agent/pull/4486)).
11. An administrator of the organization starts a run for one repository or for all, and stops one; every member reads the runs.
    A run whose results are entered cannot be stopped any more: the hub writes its pull request outside of any transaction, and a stop in between would leave one without its run.
    A start writes only the run and answers at once, and a job of the hub plans the VMs.
12. The VMs belong to a fixed task the administrator names, as the scheduled runs have one (D-12 of [16-ci-runners.md](../spec/16-ci-runners.md)), and run on the platform's runner devices that serve its workgroup.
    People come first: a share of every device's VM memory the administrator sets stays free.
    A VM that takes the whole memory of its device goes only to a device without any VM.
    A run never takes the capacity of the CI: the setting also bounds how many measuring VMs are placed at the same time and how many cores they have together (`agent_hub.measuring.settings.Bounds`).
    One device holds at most 2 of them with 4 cores, a third of the cores of the smallest device class, whichever organization they belong to; an organization has at most 8 with 24 cores in all, as many cores as two such devices have.
    These defaults hold for every setting that names no other bound; an administrator can set others, for one device at most 4 VMs and 6 cores, half of that class, and in all at most 32 VMs and 64 cores.
    The cores in all are never fewer than 16, those of the largest VM a run may need: the VMs of an organization never have more cores together than its setting says, not even a single one, so with fewer the rows of such a VM would never be renewed.
    When a device hosts the VMs of several organizations, the strictest of their settings and of the one whose VM comes next holds there.
    The bounds count every kind of measuring VM, and they are the same by day and by night: a run the night did not finish goes on as slowly as before.
    A VM with more cores than one device may give by the setting of its own organization is still measured, because its row would otherwise never be renewed: alone among the measuring VMs of its device, on at most two devices of the platform at a time, and counted in full in all.
    A second one is placed only while a further online device that serves the workgroup and takes CI checks and test runs hosts no such VM.
    The same holds for every VM of the largest size of its device's class, which leaves nothing of the device to others, and at most one of these runs at a time: a run never takes the only device of the CI whole.
    A VM the hub gave up, by a stop or because its device was offline, counts within every bound until its device has written that it ended, at most two hours after its start: no VM lives longer.
    CI checks and test runs go first: while one waits for a device, no measuring VM is placed on a device that could run it, whatever room it has now, and the VMs that already run stay (`agent_hub.measuring.precedence`).
    A check no device has room for waits at its CI controller, which asks the hub for room again every few seconds; the hub keeps for 60 seconds that it answered no (`hub.ci_wait`), so it knows of that check as well.
    An urgent renewal goes before the test runs (amendment of 2027-01-01, [#5052](https://github.com/DFXswiss/agent/pull/5052)): on that day about 30 test runs waited, some for more than an hour, and behind them a renewal could end too late for its row.
    Urgent is a VM of a renewal between the nights that measures or enters a row which is too old within the lead time; the row that is too old first comes first, also over several repositories.
    Only a row without a result counts: a VM repeated after a loss for rows that merely came along waits behind the test runs ([#5130](https://github.com/DFXswiss/agent/pull/5130)).
    While no device nothing waits for takes such a VM, it goes to one that test runs alone wait for, without the 60 seconds and beyond the share described below.
    That is one device per repository at a time: the one its run has its VMs on, any one while it has none, and no further one while its VMs are on two.
    The share stays open to a renewal as to every run, so a second device can still take a VM of it by that rule.
    A CI check keeps its turn before it, because a pull request waits for its checks, and the run of the night and one by hand keep their place behind the test runs.
    Only a VM of that share is placed beside a waiting check, for a renewal as for every run: without it the run of the night would go before an urgent renewal there.
    The hub asks once more under the placement lock whether a VM is still urgent, and leaves one that is not to the next pass (amendment of 2027-01-01, [#5422](https://github.com/DFXswiss/agent/pull/5422)).
    It lifts nothing else: the free share for people, every bound, the device that stays for the CI, the low load for endpoints and the room of the device hold for it, and nothing that runs is ended for it.
    A guaranteed share keeps a run going whatever waits (amendment of 2026-12-31, [#4740](https://github.com/DFXswiss/agent/pull/4740)): while an organization has fewer placed measuring VMs than half of those its setting allows in all, rounded up, the next one is placed although a check or a test run waits.
    That is 4 of the default 8 VMs, and the setting moves it: no number of its own is set.
    Before, one check or test run without room held every device that could run it, without an end, so on a day with something always waiting a run got no VM for hours.
    A VM of the share takes a device nothing waits for when one has room, and only else one that is waited for.
    It takes one that is waited for only while no measuring VM of any organization is there and none ended there within the last 60 seconds (amendment of 2026-12-31, [#4811](https://github.com/DFXswiss/agent/pull/4811)).
    Without that, two small VMs that end one after the other would refill each other's place for as long as the run has jobs, and a check that needs the whole device would never get it.
    So the measuring VMs of such a device leave it together, and what waits then has 60 seconds to take it: the hub tries a waiting start again every 3 seconds, and a CI controller asks every few seconds.
    In two cases the pause is shorter or missing.
    The first loss of a VM, whoever reports it, leaves none while rows of its job are open: the job waits again, without a device.
    When the hub gives up a VM that may still run, by a stop or a second loss, the 60 seconds count from then; its device counts as taken until the VM has ended.
    A device nothing waits for is refilled at once, also with two at a time.
    The share lifts this one precedence alone: the free share for people, the bounds, the device that stays for the CI, the low load for endpoints and the room of the device hold for it as for every measuring VM.
    So the share gives a run its turn and never room that is not there: while no device has room beside the free share, nothing is placed, and the limits below end the run with their reason.
    A VM no device took within 12 hours stays not finished when no device started a VM of its organization within the same time: one that waits for its turn within the bounds is still measured, and a placement a device refused or never started is no such turn.
    A VM that started and was lost later is one.
    A run always ends: a VM that measures and still waits 20 hours after the start of its run stays not finished, whatever else goes on, and one that enters the results after 24 hours.
    That holds before every placement, also for the VMs a run gets only then, as after an outage of the hub.
    The statement that places a VM asks for the limit itself, at the time of its own transaction: a run that passes it while the hub waits for a lock, or whose VM a device gives back at that moment, gets no VM any more, and the next pass ends the job.
    The job keeps the reason, `no_room` or `too_late`, and the pull request names it beside each row that was not finished.
    A placement holds the task and session it was made for; when the task changes before the device starts the VM, the VM is placed again.
13. A device only hosts a VM: the hub chooses it, names the commit and the rows, and judges every end (E-76).
    The order carries no command; the repository describes at the commit how a row is measured and entered.
14. A VM that measures endpoints is the only measuring VM of its device and goes to a device with a low load.
    The device stays open to the work of people, so the VM checks itself for a disturbance and reports a disturbed row as not finished.
15. The hub writes the commit and the pull request itself, with DFX Agent's App and the operation `measuring.results` ([ADR-1759](1759-one-github-app-for-dfx-agent.md) section 3).
    The operation can write only the two list files, only to the branch of point 7 and only a pull request from there into develop.
    Every ID it sends is one GitHub gave the same client: the head of develop, the tree and the verified commit it made, and the open pull request of that branch (`agent_hub.dfx_app.results.Seen`); only a refresh that broke off is finished, and a text sent once more, with the commit and the pull request the hub kept of it.
    The commit names no author, so GitHub makes it the App's and signs it; one GitHub did not verify never reaches the branch.
    The hub keeps the ID of its commit before the branch moves there, so a repeated pass takes up only a commit the hub wrote and never one that looks like it.
    A pass that fails is repeated; six hours after its last VM the run fails with the reason, and at once when no further pass could change it.
    When GitHub reports the open pull request in conflict, because somebody renewed one of its rows on develop, the hub writes its commit anew on the newest develop, where develop's row stays (amendment of 2026-12-30, [#4486](https://github.com/DFXswiss/agent/pull/4486)): else nobody could merge it before the next night.
    It does so for 72 hours after the run, at most every ten minutes within one running process of the hub, and only while its own commit is the head, never onto a commit of somebody else.
    It keeps the ID of that commit before the branch moves too, and with it the head that commit follows: when a pass breaks off in between, that head is still the branch's, and a later pass moves the branch to the kept commit.
    So the conflict, the head and whose commit it is come from the hub's own rows, which the central synchronizer fills, and the hub asks GitHub for no commit for it (amendment of 2026-12-30, [#4536](https://github.com/DFXswiss/agent/pull/4536)).
    What it still reads there for a new commit is what the write needs at that moment: the two heads, the open pull request and the lists.
    It also keeps the finished text of the new commit before the branch moves: a pass that broke off in between is finished within the same limits, also when the conflict is gone by then.
    That later pass reads nothing at GitHub ([E-93](../KONZEPT.md#e-93), amendment of 2026-12-31, [#4596](https://github.com/DFXswiss/agent/pull/4596)): the pull request and its head are those the central synchronizer read, the commit and the text those the hub kept.
    It sends two writes: the branch to the kept commit, never by force, which changes nothing when it is there already, so the checks of that head stay, and then the text.
    GitHub refuses the first when somebody added a commit the hub did not read yet or the branch is gone, and then no text is sent.
    The provider of the App finds the commit and the pull request in the hub's record by itself and refuses any other (`agent_hub.dfx_app.pending`, amendment of 2026-12-31, [#4631](https://github.com/DFXswiss/agent/pull/4631)).
    It looks again before each of the two writes, also for a refresh that did not break off, so a pass that another one overtook before that look sends no further write (amendment of 2026-12-31, [#4652](https://github.com/DFXswiss/agent/pull/4652)).
    Between the look and the request to GitHub a short moment remains: the older text of a pass overtaken in it can arrive after the newest one, but such a pass cannot take the branch back, because GitHub moves that only forward.
    So an older text is replaced again (amendment of 2026-12-31, [#4689](https://github.com/DFXswiss/agent/pull/4689)): the hub keeps every text it wrote, also that of a new run, and sends it once more when no older request can still be under way.
    That second send is due ten minutes after GitHub took the text; it is made by a later pass of the job `measuring.publish`, so not at that very moment, and only while the hub's own commit is still the head of the pull request (corrected on 2027-01-02, [#5483](https://github.com/DFXswiss/agent/pull/5483)).
    A send that fails is tried again by a later pass, for 72 hours after the run.
    One running process of the hub waits ten minutes between two attempts for the same run; it keeps the time of the last one in memory alone (`publish.ASKED`), so after a restart, or in another process, the next attempt may come sooner.
    After the 72 hours, or while a commit of somebody else is the head, an older text stays until the hub writes the text of a later commit.
    A time that an earlier version of the hub left beside the text of a newer commit, as after a rollback, neither holds that text back nor replaces its second send (amendment of 2027-01-01, [#4828](https://github.com/DFXswiss/agent/pull/4828)).
    It does so whether an older text arrived or not, because it keeps no texts of pull requests to compare and reads none at GitHub for it (E-93), and because an overtaken pass that ended could not tell.
    It sends the same two writes as for a refresh that broke off, within the same limits; what a person changed in the text in these minutes is written over.
    Of two passes that write a new commit on the same head at once, the run keeps only the first commit, and the other pass ends before it moves the branch.
    A pull request that somebody pointed at another branch than develop is not refreshed, and a refresh of it that broke off is not finished: neither sends it a commit or a text.
    That holds for the refresh and its recovery alone: the next night's run still moves `measuring/results`, so the head of that pull request moves with it, and opens a pull request of its own into develop (amendment of 2026-12-31, [#4652](https://github.com/DFXswiss/agent/pull/4652)).
    The text is not made again, because a row renewed on develop since could take a line out of it that the commit holds.
    A refresh that a version of the hub before this one left open has no kept text: its text comes with the next commit, at the latest that of the next night.
16. A person merges the pull request.
    The hub orders no review and no fix for it, never takes it out of draft and never asks for its merge, because those need a model or a person's decision (`agent_hub.prflow.measured`).
    It knows the pull request by its own row of the finished run alone: repository, number and head.
    No title, label, branch or author makes another pull request one, and a commit somebody adds ends the exemption.
17. The light checks of such a head start without a review, by the hub's own dispatch, so they can turn green while every model provider is down.
    The hub builds the facts the dispatch decides on for every pull request a measuring run wrote (amendment of 2026-12-30, [#4486](https://github.com/DFXswiss/agent/pull/4486)): before, only a task, a review, a merge request or a release made them due, so no check ever started.
    A start that has not left the hub two minutes after it became possible is an error the hub logs and records as `light_not_started` (`agent_hub.prflow.start`), as for a head with a clean Review 1: before, nothing said that it was missing.
    That holds for checks that are workflows on GitHub.
    The platform's own CI checks of a repository (`.agent/ci.json`) belong to pull requests of a session, so this pull request gets none of them.
    Such a repository needs no exemption: GitHub demands none of these checks for a merge, and the person who merges sees the results in the text.
18. A value of production over the maximum of its endpoint stays when the VM was faster, together with its ignore: the repository's script leaves the row as it was, and the text names it under "Slow value kept" with both values.
    A value of the volume scenes stays the same way, and the hub does not know which of the two a row holds, so the text names neither (amendment of 2026-12-30, [#4536](https://github.com/DFXswiss/agent/pull/4536)).
    It stays only while its row holds nothing back until the values of the next night can be merged: its ignore still holds 48 hours ahead, or the value is at most 24 hours old.
    After that the script enters the VM's value (amendment of 2026-12-30, [#4486](https://github.com/DFXswiss/agent/pull/4486)): merging the pull request has to be enough, and no run and no person renewed a kept row, so it would have turned develop and the release red for good.
    The value of production is not lost: `production-values.csv` keeps it, and the check of the response times names it.
    A script may also give a row nobody measured, such as one that left the list and came back, its value of production back before it enters a faster result, and the pull request carries that line (amendment of 2026-12-30, [#4536](https://github.com/DFXswiss/agent/pull/4536)): left out, the row would hold no run and be due again every night.
    Nobody measured a row whose line in the file holds no run, or whose row in develop's list with its entries holds none: after the row left the list and came back, its line may still hold the run from before ([ADR-3245](3245-two-branches-never-conflict-in-a-result-list.md) point 3).
    The hub reads no `production-values.csv` for it and knows the line by what no result of the run can be: nobody measured the row, its new value is over the maximum of its endpoint and from before the run began, and the VM was not slower.
    Whether it was says the duration it reported; its verdict says so only when it reported none (amendment of 2026-12-31, [#4596](https://github.com/DFXswiss/agent/pull/4596)).
    Such a line only makes a row worse than its VM found it, so it hides nothing, and the text names it under "Slow value kept" as well.
19. A VM downloads its source itself: the measured commit and, when it measures, the repositories its entry names in `beside`, each at the head of develop at the start of the run.
    Those stand in directories of their own at the root of the VM, `/<alias>` or `/<name>`, so a page can be measured with the backend it calls.
    The device asks for the links once the VM is there, and a job of the hub gets them from GitHub with the App's operation `measuring.source`, which only reads: no request waits for GitHub, and no link is old when the VM uses it.
    This is a read of GitHub outside the central synchronizer, as are the reads of `measuring.publish` before it writes a commit: both are gaps of [E-93](../KONZEPT.md#e-93), listed under its [open deviations](../KONZEPT.md#d-offen), and no exception.
    A link of a private repository lets whoever holds it download that commit for some minutes, so only the device that started the VM gets it, the hub empties it after two minutes, and neither its history, its export nor a log holds it.
    A hub without the App, as every one but production, gives the public address of a repository and none for one it knows by an alias alone.
20. A run under way that nothing moved for 2 hours and 15 minutes stands still, and the hub says so (`agent_hub.measuring.standstill`).
    A run moves with its start, its plan, and every VM of it that is there, ends after its start or is lost.
    While it measures or enters its results, a VM of any run of its organization moves it as well: it waits for its turn within the bounds of point 12.
    A VM is there once its device asked for its source (point 19), which it does only from the VM it obtained; `hub.measuring_source` keeps that request.
    The claim before it moves nothing, because the device can still refuse the VM for lack of room; neither does a placement that a device refused or never started, nor a VM given up without a start, nor one whose run was stopped between the claim and the VM.
    Only a run that waits for its pull request also counts from the end of a VM given up without a start: that end moved it on, so an older standstill is over and the time before says nothing about the pull request.
    A loss and an end count from their own time, whichever run of the organization the VM belongs to and however long ago it started: after a long outage the hub finds VMs lost whose start is many hours old.
    The time is the longest a sound run can be without such an event: a VM ends or is lost within 2 hours, and one nobody starts is given back after 15 minutes.
    The run keeps since when, when the hub noticed and why, as far as the hub's own rows show it; the page and `measure list` show them beside the counts of the waiting VMs.
    The first of these that holds is the reason: the hub did not plan the VMs or write the pull request, a VM of the run is there and has reported nothing since, the task is not named or has no session, no online device hosts measuring VMs, a device had a VM of the run for 15 minutes and did not start it, or a VM of the run was given back since it last moved.
    The last refusal says why: the hub had no order for the VM (`no_order`), or its device did not start it.
    VMs of other runs are the reason only where they fill the guaranteed share of point 12 or are on every device that hosts such VMs, or where a device gave one of them back since the run last moved (`not_started`); else the hub placed none of this run.
    That the hub had no order for the VM of another repository says nothing about this run.
    A VM placed just before the look is no reason: it kept nothing from moving.
    An error while the hub looks for the reason leaves the reason `unknown` and takes no notice away.
    The assignee of the organization's task (point 12), else its owner, gets one notice per standstill, while that person reads its workgroup: the VMs belong to that task and are billed to it.
    Without a setting there is no such person, and the page alone says it.
    Whoever got that notice gets one more when the standstill is over, because the run moved again or ended, so nobody has to watch the page; it comes from the transaction that ends the standstill (amendment of 2027-01-01, [#5183](https://github.com/DFXswiss/agent/pull/5183)).
    A standstill ends once the run moves again, which the audit holds as its begin, or with the run, whose row keeps it; a second one is told again.
    The begin is a time that passed, so the job `measuring.night` finds it, once a minute as its last step.
    The end is an event the hub stores itself, so the hub judges the runs of the organization right after the commit of each such event, on its notification worker (signal `measuring.moved`), and the job is only the safety net.
    The job leaves a movement younger than 15 seconds to that look, which may still be about to run.
    Each end the job still finds after that is logged as a defect of the event path, with the ID of the run alone (`agent_measuring_standstill_missed_total`).
    An event that commits while the job writes a begin finds no standstill to end, so the job judges the organization once more right after that commit.
    A device's request only sends that signal: it waits for no judgement and fails with none.
    A begin and an end go to the open pages as the frame `pulls` with `measuring` ([E-105](../KONZEPT.md#e-105)).
    The transaction that writes them sends this frame and that of the notice by `NOTIFY` (`agent_hub.stream.bus.tell`), also the one that ends a run that stands still.
    PostgreSQL delivers them with the commit to every hub process that listens, and a process that listens again after a gap has all its pages read anew; so nothing is left to send after the commit, also when the process stops there, and nothing has to be tried again.
    The unread count of the notice is read anew by each hub process that delivers it, after the commit: the transaction itself sees neither a notice nor a marking that commits beside it.
    A change that cannot be told is not written: the next look does both again, and the error is at the run.
    A look of the job is one statement over the runs under way, and one after an event is one statement while no run of the organization stands still or has an error kept, both without a lock and without a write.
    Only a begin or an end is written, in a transaction of its own that waits for no lock: a run or the audit chain another transaction holds is tried again for half a second after an event, and is left to the next minute then.
    An error while the hub writes the standstill of one run is logged and holds no other run; the job looks at that run again a minute later.
    The run keeps the kind of the error and since when it happens (`stands_failed`), which the page and `measure list` show until a look works again; the text of the error stays in the log.
    It is written without the notice, and the transaction that writes or empties it sends the frame of the page.
    When that fails, the kind is written without the frame, so it stands there also when the frames themselves fail; the next look of that hub tells the page then, once.
    Where another hub replaced that error and put it back meanwhile the page hears of it twice, and reads the same again.
    After it kept the error of a begin the hub looks once more, for a movement that committed beside it; a run another transaction holds is tried again after an event, as for an end.
    The hub writes either only while nothing of the run changed since that look read it, so it never covers a newer kind of another hub and none comes back after a movement.
    An event that moves the run takes the kind back at once as well, also where the standstill was never written.
    Which runs still wait for that frame the hub process knows alone, as no column says what was told ("Alternatives considered"); one that stops in between leaves it to the next change.
    It is never emptied without the frame: the next look does both again.
    It starts no session, no model and no VM, and sends nothing to a device: a person decides what to do.
    The notice has no preference and no push variant, as the first step.

### The rows of the nights

A pass of the job `measuring.night` meets a row of `hub.measuring_night` in one of these states, also one an earlier version of the hub wrote or a rollback left (point 2).
The window is ahead until 05:00 of the night, so a night that is under way counts as ahead.
"Closed" stands for a closed row with or without `reason` and with or without `left_at`.
"Away" is a repository this pass does not find among the measured ones.

| Window | Row | Repository | What the pass does |
|---|---|---|---|
| ahead | none | measured | opens the row |
| ahead | none | away | nothing |
| ahead | open | measured | nothing |
| ahead | open | away | sets `left_at` |
| ahead | open, `left_at` | measured | empties `left_at` |
| ahead | open, `left_at` | away | nothing |
| ahead | closed | measured | opens it, empties `reason` and `left_at` |
| ahead | closed | away | nothing |
| passed | none, after an open row without `left_at` | measured | adds it, 30 per call of `nights.keep` |
| passed | none, any other | any | nothing |
| passed | open, the night had a run | any | closes it without a reason |
| passed | open | measured | closes it with `waits`, else `no_pass` |
| passed | open, a later row exists | away | closes it with `waits`, else `no_pass` |
| passed | open, no later row | away | closes it with `waits`, else without a reason |
| passed | open, `left_at` | any | closes it with `waits`, else without a reason |
| passed | closed | any | nothing |
| passed, ahead for a kept pass | any | as the kept pass saw it | first the lines "ahead" for the kept pass, then the lines "passed" |
| any, a kept pass cannot be written | any | any | nothing |

A pass within the window also writes why no run of a measured repository began to `waits` of its open row, in place of what stood there.
While more than 30 nights are missing, the newest one a pass adds stays open for the next pass.

### What a pass could not record

A pass that cannot record what it saw keeps it in the process, and every later pass writes what is kept before its own, the oldest night first (`agent_hub.measuring.observed`).
Such a write does what the pass would have done at its time, so only it may still write a night that has passed, and only with what a pass saw before 05:00 of that night.
While a kept pass is not written, no later one is: a night is named later, never lost or closed without what was seen of it.
Of the passes between two ends of a window the hub keeps the repositories they found measured and the newest reason of each, for at most 31 nights.
Of a repository they missed later it keeps the time of the first pass that did since the last one that found it, so `left_at` is that time and not the one of the write.

- Reading the measured repositories fails: the pass saw nothing and starts nothing, as if it had not been.
- A start fails: the reason is `start_failed`; when its run exists all the same, the night closes without a reason.
- A record fails, at a lock or with any other error: it is kept and written by a later pass.
- The answer to the commit of a record is lost: it is written once more.
  That changes no closed night and leaves the coming night as it was, also the time its repository left.
  Only a gap of missed nights that is still being filled goes on: every call of `nights.keep` adds at most 30 nights per repository, and the write of one kept night calls it at most three times, so its repetition adds at most 3 × 30 = 90 nights a later pass would have added.
  One pass writes at most 31 kept nights, its own among them, so it adds at most 31 × 90 = 2,790 nights per repository.
- The process ends: what is kept is lost.
  A night with a row then closes with the reason recorded before or with `no_pass`, and without a reason when it had a run; one without a row is added when an open row before it exists.
  A repository whose every pass was lost before its first row begins with the night after, and a night closed too early by the hub before `left_at` keeps its reason once its window has passed.
- More than 31 nights are kept: the log names what was seen of the oldest one, which then ends as after the end of the process.

### The renewal between the nights

A row of develop turns the branch red 72 hours after its run, although nothing changed (amendment of 2026-12-31, [#4851](https://github.com/DFXswiss/agent/pull/4851)).
On 2026-12-31 the row `repository/contracts` was too old at 01:20 in Zurich, 40 minutes before the window of the night opened, and no part of the hub looked at the age of a row to start a run.
The job `measuring.renew` does so every five minutes (`agent_hub.measuring.renewal`), because no event says that time passed ([E-105](../KONZEPT.md#e-105)).

- The run is one like that of the night: the same start, plan, bounds and pull request, only with fewer rows; its urgent VMs are placed before waiting test runs (point 12).
  It has neither a night nor a person, by which the hub and the pages know it, and only the hub of production starts it, as it does the nights.
- It starts when a row in order would be too old within the lead time, and takes along the rows that follow within 6 hours, so that rows of the same night give one run.
  The hub takes the maximum age from the rule of the branch (`agent_hub.pulls.owner.MAX_AGE`), and an ignored row is due only once its ignore ends as well.
  A red row, also a response time over its maximum, one nobody measured and one the hub cannot read stay with the night: they are not red for their age.
- The lead time is a number of the setting, `renew_hours`, from 4 to 48 and 24 at first.
  A person merges the pull request (point 16), so the lead time has to leave that person a part of a working day, whatever the hour of the expiry.
  With 12 hours the run for a row that expires in the morning would begin in the evening, and its pull request would have to be merged at night.
  With 24 hours a whole day and night lie before the expiry, of which a small run and its pull request take about 2 hours (an assumption).
  The pages still mark a row as soon too old from 12 hours before its end on.
- Nothing starts for a row that is renewed already: while a run of the repository is under way, while the run of an open window is still to start, while its fresh result stands in an open pull request of a run or in one merged within the last hour, and while an open pull request is named as its repair.
- A row is left to the coming night only when it ends at least 36 hours after the window opens: the last limit of a run, 24 hours, within which its results are entered however slow the devices are, and 12 hours for the merge.
  So at the default no row is left to a night that has not begun; that needs a lead time above 36 hours.
- From 04:45 on the night takes over from a renewal that still runs: it ends that run and measures its rows with all the others, once its own run can start, and the run it ended counts as no try of its rows.
  The same transaction writes the audit row `measuring_run.stop` of the hub with the reason `night_began`.
  A run by hand and a renewal whose pull request the hub is writing go on, and hold the night back as before.
- A row gets at most three runs per expiry, each at the earliest one hour after the last one ended.
  The hub counts them from the runs it keeps: those of this job that measured the row and began within the lead time of its present expiry, so no counter can be lost and a new result begins a new count.
  After the third, or when a person stopped one, no further run starts for the row by itself.
  A start that cannot begin, because no task is set or the hub does not hold the lists, costs no try.
- The page and `measure list` name every row within the lead time, or too old already, that needs a person (`given_up`).
  One whose new result waits in an open pull request of any measuring run has the reason `to_merge`, the pull request and the time by which it has to be merged, before and after the expiry.
  One the hub starts no further run for has the reason of the last one.
  One that is due while the hub does not hold the lists of develop has `lists_refused` at once, when the hub refused a list, or `lists_not_read` after 15 minutes: after every push the hub reads the lists again, and that takes no person.
  One whose renewal is under way while its VM is not there for an hour has `not_placed` (amendment of 2027-01-01, [#5052](https://github.com/DFXswiss/agent/pull/5052)): the hub goes on trying, and a person can make room or measure the row in time.
  The VM is there once its device asked for its source (point 20), so a device that takes it and gives it back, however often, leaves the row named ([#5130](https://github.com/DFXswiss/agent/pull/5130)).
  Once the hub gave up that VM, the row has the reason of that end, `no_room` or `too_late`, while the other VMs of the run go on.
  Such a reason goes before `to_merge`: the run measures only rows whose open result is too old soon as well.
  It is the reason a run that stands still has for the same cause (point 20), but it comes after one hour and for the row, while VMs of other runs may still start.
- The hub stores these rows and how many they are in `measuring_setting.given_up`, and a request only reads one page of them ([E-101](../KONZEPT.md#e-101)).
  Every row is stored: each is a row of a list of develop, of which the hub takes at most 5,000 per list, and one takes about 0.2 KB (calculated).
  The history of the setting (`hub.row_history`) leaves them out, because they follow from the lists, the runs and the pull requests, which keep a history of their own, and every change would copy all of them.
  The page of the runs shows the first three and leads to the list page of every one with the hub's number.
- They are stored in the transaction of the event that changes them ([E-105](../KONZEPT.md#e-105)): the end or the stop of a run, a VM the hub gives up, its pull request opened, merged, closed, opened again or moved to another base, a list of develop read, refused or changed by a push, a repository that joins or leaves the list of the organization, and another lead time.
  The first request of a VM a named row waited for stores them right after its own transaction, on the worker of the signal `measuring.moved`.
  The job keeps only what the passing of time changes, as when a row enters the lead time or its VM is not there for an hour, and logs every other row it has to correct as a defect of the event path.
  It tells them apart by what the same data gave when the hub last looked (`given_up_at`), so an outage of hours logs no defect.
- A change sends the browsers of the organization one frame `pulls` with `measuring` after the commit, and the open pages read the rows again; an unchanged answer and a rollback send none.
- The rows are only shown, so they are stored in a savepoint: an error in it is logged, leaves the work of the event as it is, and the next pass of the job stores the rows.
- One transaction per repository takes the lock of its starts first and then reads, starts and plans, and writes the audit row `measuring_run.start` with the reason `renewal`.
  So two hubs at once start one run, and a hub that ends in between leaves a planned run with its audit row or nothing.
- The pull request of the branch `measuring/results` still holds the newest results of its last five whole runs, and the renewals since then beside them: a run of a few rows pushes no row of a night out.

For a row that ends at each hour of a day this gives, with the time in Zurich (`test_a_row_that_expires_at_any_hour_of_a_day_gets_its_run`, which also walks over the two nights in which the clocks change):

| Lead time | The row ends from 02:00 to 05:00 | It ends at another hour |
|---|---|---|
| 4 hours | a run of its own 4 hours before, at night | a run of its own 4 hours before; one that would begin in the window of the night waits for the night's run |
| 24 hours | it enters the lead time in the window of the night, and that night's run renews it | a run of its own 24 hours before |
| 48 hours | as with 24 hours, two days before | from 14:00 to 02:00 it is left to the coming night, else a run of its own 48 hours before |

A row can still turn develop red by its age:

- Nobody merges the pull request in time; the page names it with its deadline.
- All three runs failed, or a person stopped one; the page names the reason.
- No device has room for its VM beside the free share; the page names it after an hour.
- It enters the lead time while a run of the repository is under way, and that one ends late.
  With 24 hours this is a row that ends from 02:00 on and that the night before did not renew either: the run of the night ends in the evening as a rule and within 24 hours at the latest, so little time or none stays for the merge.
  A lead time of 48 hours leaves a day more, and with 4 hours the same holds for every row that ends from 06:00 on.
- The night took over from its renewal, and the row waits for the end of the whole run.
- Nothing can start or end: no task is set, the hub, every device or GitHub is down, or the hub does not hold the lists of develop or refused one; the page names the rows of the last two cases.

### The warning before a row is too old

A row nobody renews turned develop red without a word before: the rows that need a person stood on a page alone, and an organization without a setting had not even these (amendment of 2027-01-02, [#5781](https://github.com/DFXswiss/agent/pull/5781)).
So each pass of `measuring.renew` ends with a look at every repository whose lists of develop the hub reads, also of an organization without a setting, and tells the admins (`agent_hub.measuring.expiry`, kind `branch.expiring`, preference `branches`).

- **Where**: the repositories the pull reader follows and whose develop has a list (`hub.core_list`, `agent_hub.pulls.lists.specs`), with no list of its own.
  One that is not in `measuring/repositories.json` is covered as well: nothing renews its rows there, and the notice says so.
- **The warning time** is 12 hours (`owner.SOON`), or half of `renew_hours` where that is shorter.
  A renewal begins 24 hours ahead at the default, and its three tries of some hours with their pauses are over by about then, so an earlier notice would tell of what the hub still repairs; the pages call a row soon too old from the same moment on.
  Twelve hours still hold a working person's evening or morning, and a run with its merge takes about two.
  With a shorter lead time no renewal begins earlier, so it has the first half and a person the other; else each of its runs would be told as soon as it is planned.
- **What counts**: a row that is in order but for its age, as for the renewal, and that nothing renews in time.
  Only two things hold the warning back: a VM that measures or enters the row now and has ended before the row is too old, taken at the 2 hours after which the hub gives it up (`rules.SILENT`), and a pull request with its result that was merged into develop within the hour.
  A run that is planned, waits for a device or ended without a result renews nothing, nor does a next try or the night to come: on 2027-01-02 develop of another repository turned red while a run of the night existed and measured none of its rows.
  An open pull request that renews a row or is named to repair it (`hub.entry_repair`) has its time until the warning time begins; then the notice names it, as the hub merges none (point 16).
- **An ignored row that is red for another reason than its age** counts too: a failed run, a time over its maximum, one nobody measured and one the hub cannot read turn develop red when their ignore ends, and no renewal is for them.
  The end of the ignore is their time, and the reason is `ignore_ends`, or `to_merge` while an open pull request repairs them.
  A new run that failed again repairs nothing, because its line keeps the ignore and its end.
- **At once** ([E-105](../KONZEPT.md#e-105)): what begins with an event is told right after its commit, on the notification worker: a VM that ended, was lost or was refused by its device, a run that ended, a list of develop read or refused, a pull request of a run that moved, another lead time (signals `measuring.moved` and `measuring.rows`).
  So is an episode nobody could be told of, once a person becomes an admin (`log.appended`) or switches the preference on (`notifications.preferences`).
  A burst of events gives one look after the last one; only what the time alone begins waits for the job.
  The look waits at most 320 ms for the lock of the starts of one repository, ends there and comes again behind the other notifications, with that repository last.
  So it holds them up for one such wait, however many repositories are held.
  The job judges what it knows now at the time of the last look: a warning that had begun by then is one an event brought.
  It leaves that one to the event path for 15 seconds, then tells it and logs it as a defect of that path, with the ID of the repository alone (`agent_measuring_expiry_missed_total`).
  A hub process that has not looked yet takes the time of the pass before, so it also logs what began while no hub ran.
- **One notice per episode**: it names the repository, how many rows end within the warning time and the 6 hours after it (`TOGETHER`, or as long again as a shorter warning time), when the first one ends, and every reason.
  The reasons are `ignore_ends`, `not_measured`, `no_task`, `to_merge`, `tries_spent`, `stopped`, `no_device`, `stands_still`, `no_result`, `lists_refused`, `lists_not_read`, `run_under_way` and `not_started`.
  While a row that ends up to the last moment the notice covers is neither renewed nor too old, none of these rows is told again.
  A row that ends after that moment is told when its own warning time begins, in a notice that counts only such rows, so it never waits for the end of the episode.
  So an organization where nothing is renewed hears of it again at most every 6 hours, each time of other rows, and a row nobody ever renews silences no later one.
- **Nothing new is stored**: the reference of the newest notice carries that last moment, and the rest follows from the lists.
  Two hubs at once take turns under the lock of the starts.
- **Its limits**: a pull request that renews a row by hand is known only once it is named as the row's repair; until then the notice has another reason.
  A notice keeps the reasons of its moment: what changes within the episode, such as a result that then waits for its merge, is told by no second one.
  A row already too old is not told here: the branch is red then, which `branch.red` tells ([ADR-4979](4979-the-responsible-people-hear-once-of-a-red-branch.md)).
  The lists of a branch other than develop have no warning.
  Who becomes an admin or switches the preference on while an episode was told to others hears only of the next one.

## Consequences

- A night adds one row per test run and endpoint of every repository, about 1,900 at the five repositories of today; no row is deleted (E-66).
- A run whose results cannot be entered fails, although its results are kept.
- A run of many VMs takes hours, and longer while CI checks wait.
  The figures below come from the lists of four of the five repositories on 2026-12-30: per row its newest duration and cores with its entries, the cores rounded up to a size of VM and half an hour for a row without a duration, as the hub plans them; the VMs then start longest first under the default bounds.
  The set-up of a VM stands in no list, so 5 minutes for each are an assumption, and devices without room or with waiting checks are left out.

  | Lists | VMs | Core hours | VMs with more than 4 cores | These one after the other |
  |---|---|---|---|---|
  | this repository | 278 | 84.1 | 71 | 5.2 h |
  | all four | 413 | 132.3 | 139 | 10.3 h |

  | Devices with a VM of more than 4 cores | This repository | with set-up | All four | with set-up |
  |---|---|---|---|---|
  | 1 | 5.2 h | 11.1 h | 10.3 h | 21.8 h |
  | 2 | 3.9 h | 9.0 h | 6.6 h | 15.0 h |
  | 3 | 3.6 h | 8.5 h | 5.7 h | 13.4 h |

  With one such device the four alone would reach the last limit and leave no time for the fifth repository, so there are two; a third one would save little and take one more device.
- On a day on which something always waits, a run has its guaranteed share alone (point 12).
  The figures come from this repository's lists on 2026-12-31, 1,171 rows in 275 VMs with 92.6 core hours, by the same calculation and with the same 5 minutes of set-up:

  | VMs at a time | Hours | with set-up |
  |---|---|---|
  | 2 | 10.5 | 22.0 |
  | 3 | 7.0 | 14.7 |
  | 4, the share of the default | 5.3 | 11.0 |
  | 8, all of the default | 4.4 | 9.3 |

  The hours hold only while that many VMs find a device: one that is waited for takes one at a time, so 4 at a time need 4 devices that can each take one.
  Up to about 65 seconds between two VMs on such a device come on top, the 60 seconds and the 5 until the next pass of the placement: with 4 at a time about 75 minutes over the 275 VMs, so about 12.2 hours with set-up.
  So with 4 the run ends within its limit of 20 hours also when it never gets more, and with 2 it would not.
  The four repositories of the first table together take about 16.0 hours with 4, estimated for the other three from their sums in that table, and about 17.9 hours with the 65 seconds after each of their 413 VMs.
  Devices without room are left out here as well: they make a run longer, and the share does not change that.
- The share of one organization costs the CI at most the room of 4 VMs with 24 cores at a time, two of 8 cores and two of 4, on average 18 cores in this calculation, and never more than the bounds allowed before.
  These are the defaults of one organization and no bound of all devices together: every organization that measures has a share of its own.
- On a device that is waited for no measuring VM is placed while another one is there.
  So the measuring VMs hold it at most until the last of those that were there has ended: a placed VM starts within 15 minutes and ends at most 2 hours after its start.
  Then the device stays free of measuring VMs for 60 seconds, but for the two cases point 12 names.
  Whether what waits gets the device then depends on everything else there, so this is no bound on how long a check or a test run waits.
- An urgent renewal is next among the measuring VMs, but the hub keeps no device free for it.
  A waiting test run is tried every 3 seconds and needs no free share, the renewal every 5 seconds and beside it, so on a full fleet a test run can still take room that comes free first.
  What the rule takes from the test runs is at most one device per repository that renews, and there never more than the bounds allow.
  On that device its VMs follow one another without the 60 seconds, so a test run that needs the whole device can wait there as long as the renewal has VMs to place: at most 20 hours after the start of the run for those that measure and 24 hours for the one that enters, and then until the last of them has ended.
  It costs no further statement per pass: the one that reads the waiting VMs also reads the rows of the renewals under way.
  Each placement of an urgent VM asks that once more for this VM.
- The last limit of 20 hours leaves about 5 hours beside the 15.0 hours of the four for the fifth repository, whose list these figures do not hold, and for waiting.
  The VMs of a run of 02:00 that still wait at 22:00 end then; one placed just before starts within 15 minutes and lasts at most 2 hours, so the last results are entered from 00:15 on, and the VMs that enter them have ended by 04:15, before the start of the next night closes at 05:00.
- In the night to 2026-12-31 two runs had every VM waiting from 02:00 on, and nobody was told before the limits of 12 and 20 hours; such a night is told at 04:15 (point 20).
- Waiting CI checks alone stop no run, so they are no reason of a standstill: a device without a measuring VM takes one of the guaranteed share all the same, at most 60 seconds after the last one ended there (point 12).
  Where they hold back the VMs beyond that share, the placed VMs that are not there are the reason.
- With a single online device for the CI, or while many checks wait, a night may not finish: its open rows stay as they were, are named with their reason and are due again in the next night.
  A repeated VM waits again, so this holds for it as well.
- A renewal costs no night: from 04:45 on the night takes over from it, and what it had measured by then is measured again.
  Only one whose pull request the hub is writing until 05:00, as while GitHub does not answer, leaves that night without a run, which is named with `run_under_way`.
- In normal operation no renewal starts: a row reaches the lead time of 24 hours 48 hours after its run, and by then a night has renewed it or carries its result in an open pull request.
  One failed night starts none either, because the next one is under way when its rows get there; two in a row do, with at most three runs per row and expiry.
  So 24 hours instead of 12 make the same runs begin 12 hours earlier; the number of runs changes only for a row that a pull request would have renewed in these 12 hours.
- Develop stays green only when a person merges the pull request of a renewal in time; the hub merges none (point 16).

## Alternatives considered

- **A standstill counted per run alone**: with 8 VMs at a time a run waits hours for its turn behind another one, and every such night would be reported.
- **The claim of a VM as progress**: a device claims a VM before it obtains it, so each refusal for lack of room would end the standstill and begin and tell the same one again.
- **The judgement inside the transaction of the event**: a device's request would wait for it and could fail with it.
- **A kept announcement with tries of its own**: a column that says what was told, a pass that sends the rest and a last try that is logged; the frames sent by the transaction itself leave no moment in which something is written and not told.
- **The check inside `measuring.place`**: an error of that job is one of the reasons a run stands still, so it would not be told, and it would look every 5 seconds for something that takes hours.
- **A job of its own**: `measuring.night` runs every minute already and places nothing, so one more job would only add its own ticks.
- **A session per run**: it needs a model, and the run has to work while every model provider is down.
- **An earlier or a second night**: rows get old at every hour, because pull requests renew them all day, and a night that fails would still leave them to turn red.
- **A table with the tries of each row**: a second record of what the runs already say, which could differ from them.
  The stored rows that need a person are only shown; no start is decided from them.
- **A merge by the hub**: point 16 leaves every merge of these pull requests to a person, so the lead time and the named deadline give that person the time instead.
- **A whole run instead of the due rows**: hours of test VMs for a handful of rows, by day beside the work of people.
- **A schedule of GitHub Actions**: a second clock beside the hub's, on runners that are not ours.
- **A device closed to other work while it measures endpoints**: people would wait for the measuring run, against the owner's order.
- **Larger bounds at night**: a run that ends late or a morning with many checks would meet a full fleet, and a bound that holds at every hour needs no clock.
- **A bound on the time a waiting check goes first**: with many checks a day another one is always new, so a run would still wait without an end.
- **A share of its own in the setting**: one more number to keep right, while half of the bound in all follows it.
- **A share of cores instead of VMs**: the small VMs would fill it again and again, and a VM of 8 cores would wait until none of them is left.
- **Ending a running measuring VM for a waiting check**: its work would be lost and repeated, and the bounds already leave most of every device to others.
- **A device kept free for an urgent renewal**: test runs would wait beside free room, and it needs a mark every start of a VM has to read.
- **An urgent renewal before CI checks**: a pull request and a release wait for a check, and a check no device has room for would wait behind a VM of up to two hours.
- **One row per run with its results as one document**: every finished result would rewrite it, and two results at the same moment would wait for each other.
