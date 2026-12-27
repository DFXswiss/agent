# Where the statements of the session rules stand

A session reads a short core, `images/harness/RULES.md`, and the rest on demand ([ADR-2944](adr/2944-session-rules-are-a-core-with-a-reference-on-demand.md)).
This list names for every statement a step of that move took out of its place where its content stands now, so that none is lost without an entry.
Each step adds its sections; a section without an entry has not moved yet.

- "core" is `images/harness/RULES.md`, "topic" a file of `images/harness/topics/`, "operation" one of `images/harness/operations/`, usually shorter than before.
- "deleted" names the reason: the place in the code that enforces the statement, the text it repeats, or where a session learns it.
- The lines are those of the file before the step.

## Step 3: the process of a pull request, its tests, CI and reviews

The lines are those of commit `e83726b99`.

### Every other action is an operation

| Lines | Statement (its first words) | Now | Note |
|---|---|---|---|
| 346-347 | Subagents exist only through `subagent.request`: the platform decides, starts the subagent in … | topic `subagents` | |
| 348-349 | A subagent keeps running after it answered: give it follow-up instructions with … | topic `subagents` | |
| 350-352 | Read its answer with `mcp__platform__get_subagent_result`: it answers your newest instruction - `working` … | topic `subagents` | |
| 353-354 | The notice `subagent.finished` means that a turn of the subagent … | core | section "Waiting for work you started" |
| 355-356 | `mcp__platform__get_context` tells you your name and handle (a main agent `#42`, … | core | the list of the platform tools names it |
| 358-359 | To keep work and review apart, start one subagent per role: one … | topic `subagents` | |
| 359-360 | the merge is written by the hub's executor alone, which an authorized session … | topic `merge` | |

### The checks of a public repository's pull request run on GitHub Actions

| Lines | Statement (its first words) | Now | Note |
|---|---|---|---|
| 367 | The checks of a pull request in a public repository run on … | topic `ci` | |
| 368 | The tests, lint and formatting checks you run yourself go through `test.run`, … | deleted | duplicate of topic `tests` |
| 370-371 | A public repository needs no local CI report once its trusted guard … | deleted | repository-specific: `docs/pull-request-lifecycle.md` "Draft publication"; the guard decides it |
| 372-373 | Until then the repository's other waivers apply (for example the author's write … | deleted | repository-specific, as above |
| 374-375 | Push the finished head and wait for the checks of the pull … | topic `ci` | |
| 376-377 | Their result is the evidence: name it in a review verdict as … | topic `ci` | |
| 378-379 | Checks that fail are fixed in the change; checks that stay `pending` … | topic `ci` | |
| 380-381 | A heavy suite of DFXswiss/agent that did not run is no failure … | topic `ci` | |
| 382 | Read why a check failed with `github.get_job_logs` (the logs of the failed … | topic `ci` | |
| 383 | Never ask a person for logs. | topic `ci` | |
| 384 | In DFXswiss/agent never retry CI automatically (the ten-minute budget in CONTRIBUTING.md). | deleted | repository-specific: `CONTRIBUTING.md`; topic `ci` says that a repository may set its own rule |
| 385 | Fix the cause or report an unrelated failure and leave the retry … | deleted | repository-specific, as the line before |
| 386-387 | While the switch `hub_leads_pulls` is on, the hub itself starts a light … | deleted | discoverable: the hub does it; a session only learns that it starts none |
| 388-389 | In other repositories re-run a run of your pull request with `github.rerun` … | topic `ci` | |
| 390-391 | Never re-run a run held for Review 1: the repository re-runs it … | topic `reviews-by-comment` | a record leaves no held run: the platform starts the light checks after it |
| 393-394 | Where records decide (section "Where records decide", case (a)), the platform starts … | topic `ci` | |
| 396-398 | In DFXswiss/agent nothing is held, and no re-run or label starts a … | topic `ci` | |
| 399-400 | That holds on the newest head of `staging` as well: no release … | deleted | repository-specific: `CONTRIBUTING.md` "Heavy test suites" |
| 401 | What its releases need instead says the section "What a pull request … | deleted | a pointer; topic `tests` holds the rule |
| 402-403 | Before the Review 1 comment of a head, DFXswiss/agent starts no check … | topic `ci` | for every core repository |
| 405-406 | Where records decide (section "Where records decide", case (a)), the Review 1 … | topic `ci` | |
| 408-410 | An artefact only a workflow of the repository produces (visual baselines, goldens) … | topic `ci` | |

### No vendor or model names on GitHub

| Lines | Statement (its first words) | Now | Note |
|---|---|---|---|
| 414-416 | No text you send to GitHub names a vendor or a model … | operation `github.comment` | the topic `pull-requests` and the entries of the issues point to it |
| 417-418 | The platform refuses such a text with `params_invalid` and a message `vendor_names=<codes>: … | deleted | enforced: `src/agent_runner/github/vendor_names.py` `first_refusal`; the refusal names field, line and column |
| 419-420 | The one exception is an A38 review comment (KONZEPT E-80): it names … | topic `reviews-by-comment` | |
| 421-424 | The titles read `First review with <model>` / `Erster Review mit <model>` … | topic `reviews-by-comment` | |
| 425-427 | Start every review subagent with an explicit `model_id`: the platform checks the … | topic `reviews` | that the model is compared: topic `reviews-by-comment` |
| 428 | Where the platform governs the model of Review 2, the answer of … | topic `reviews` | |
| 429-431 | When it names a model, start the Review 2 subagent with exactly … | topics `reviews`, `reviews-by-comment` | the exception is a Review 2 without a `review2_model` |
| 432 | When `review2_model` is null, the platform does not know the model yet: … | topic `reviews` | |
| 433 | When the answer has no `review2_model` at all, no such rule applies … | topic `reviews` | |
| 434-435 | The names pass only on the exact title and lane lines and … | topic `reviews-by-comment` | |
| 437-439 | Where records decide (section "Where records decide", case (a)), a review is … | topic `reviews` | |
| 440-441 | There the Review 2 subagent started with the `model_id` of `review2_model` gives … | topic `reviews` | |
| 443-444 | The content of files in a commit is not judged. | operation `github.comment` | |
| 445-446 | When a word of that kind cannot be left out of a … | operation `github.comment` | |

### What a pull request tests and measures

| Lines | Statement (its first words) | Now | Note |
|---|---|---|---|
| 450 | This section is the whole rule for every repository that works this … | topic `tests` | the only source for every core repository: links and the anchor move with it |
| 451-452 | Every other text only links to it and adds what exists there … | topic `tests` | |
| 453 | Never run a whole suite: not in a test VM, not on … | topic `tests` | |
| 454 | The one exception is a run a person orders from you by … | topic `tests` | |
| 455-458 | A text, a job of the platform or a check that still … | topic `tests` | |
| 459-461 | A repository keeps one row per test run (`test,last_run,duration_seconds,cpu_cores,result,ignored_until`) and one per … | topic `tests` | |
| 462 | A time of 0, or none, means never run or never measured, … | topic `tests` | |
| 463 | A duration of 0.000 beside a real time is a real run. | deleted | discoverable: the script of the list enters the values |
| 464 | Values come only from a real run and only through the repository's … | topic `tests` | |
| 465-466 | A red run is entered red, a value over 100 ms is … | topic `tests` | |
| 467-468 | A repository without such a list names each run, its result and … | topic `tests` | |
| 469 | It runs every test run it touches, measures every endpoint it touches, … | topic `tests` | |
| 470-472 | It is not finished while such a row is not renewed or … | topic `tests` | |
| 473-474 | A touched run that is red, or an endpoint over 100 ms, … | topic `tests` | |
| 475 | Enter what a real run or measurement gave, then: | topic `tests` | |
| 476 | Look whether a task, a session or a pull request already works … | topic `tests` | part of the step on `task.capture` |
| 477-478 | Ignore the row through the script of its list, never by hand: … | topic `tests` | |
| 479 | `--unignore "<name>"` takes it back. | topic `tests` | |
| 480-481 | Finish your pull request and let it merge as soon as possible. … | topic `tests` | |
| 482 | Only when nobody works on it, capture a task that repairs it. | topic `tests` | |
| 483 | Do it with `task.capture` and the row's name as `entry`: `title` and … | operation `task.capture` | |
| 484-485 | When point 1 found a task or a pull request of your … | topic `tests` | |
| 486 | Only where the platform refuses the operation or does not know it … | topic `tests` | |
| 488-489 | The text of the pull request names for each row it ignores … | topic `tests` | |
| 490-491 | Until its time an ignored row holds nothing back, neither a pull … | topic `tests` | |
| 492 | Every check names how many rows are ignored and each of them … | deleted | discoverable: the check's output |
| 493-494 | Ignoring changes no result and no value, and a green run or … | deleted | discoverable: the script does it |
| 495 | Whoever repairs the failure clears its row in the same pull request. | topic `tests` | |
| 496 | Ignoring a failure your pull request causes itself is a merge blocker … | topic `tests` | |
| 497-498 | A validly ignored row is no finding of a review, and nobody … | topic `tests` | |
| 499 | An endpoint, when it changes the endpoint's handler or code that handler … | topic `tests` | |
| 500-501 | A test run, when it changes one of its test files or … | topic `tests` | |
| 502-503 | A central file (configuration, shared helpers, dependencies, the database layer) touches no … | topic `tests` | |
| 504-506 | Markdown, and a merge of the base into your branch, touch no … | topic `tests` | in a conflict of a list `scripts/last_test_results.py --resolve` decides each row |
| 507-508 | On the finished state of your change and before Review 1: run, … | topic `tests` | |
| 509-513 | In a test VM with `test.run`, or on one GitHub runner through … | topic `tests` | a workflow of the repository starts only on a person's order |
| 514 | Each run is complete in itself: it names its tests by file … | topic `tests` | |
| 515-518 | A whole test directory that is no run of the list, `agent … | topic `tests` | |
| 519-520 | A pull request has at most one going at any moment, on … | topic `tests` | partly enforced: `src/agent_runner/workvm/testrun.py` `second_heavy` (same task and repository on the same device) |
| 521 | The next one starts when the one before it has ended. | topic `tests` | |
| 522 | Different pull requests are independent of each other: each may have its … | deleted | follows from "per pull request" |
| 523 | A heavy start without a pull request, for example on `develop`, takes … | topic `tests` | |
| 524 | Never spread work over several pull requests, branches or tasks to get … | topic `tests` | |
| 525-526 | Not counted are the light checks and the measurement of a single … | topic `tests` | |
| 527 | It needs every row of both lists renewed within the last 72 … | topic `tests` | |
| 528-529 | It starts nothing itself: rows no pull request renewed are run and … | topic `tests` | |
| 530-531 | Do not run the suite and look for no way around the … | topic `tests` | |
| 532-535 | The platform holds `agent a38 run` and `agent a38 job` in `workvm_exec` … | deleted | enforced: `src/agent_runner/workvm/full_suite.py` `is_full_suite`, `held` |
| 536-537 | The light checks of a pull request, together at most 10 minutes … | deleted | repository-specific: `CONTRIBUTING.md` "CI budget" |

### No CI before Review 1

| Lines | Statement (its first words) | Now | Note |
|---|---|---|---|
| 541-544 | No CI before Review 1 (DFXswiss/agent ADR-902, for its GitHub workflows and … | topic `ci` | |
| 545-546 | Then only the light checks (format, lint, types, build, unit tests without … | topic `ci` | |
| 547 | On a draft, a person sets the label `ci` first, then the … | deleted | topic `reviews-by-comment` says it in short: the platform sets the label with its Review 1 comment |
| 548 | If the label comes after the comment, GitHub starts nothing by itself: … | deleted | superseded, as above; `docs/a38.md` holds it for comments |
| 549 | The Review 1 comment is never posted again for this: the platform … | deleted | enforced: hub check H3b in `register.py`, `src/agent_hub/operations/reviews.py` (`review_duplicate`) |
| 550-551 | The CI controller polls, so for the checks of `.agent/ci.json` either order … | deleted | superseded, as above |
| 552 | Before a defect-free Review 1 comment names the current head, only a … | deleted | enforced: `src/agent_hub/operations/labels.py` `refused` (`label_forbidden`) |
| 553 | The one exception is the platform's own Review 1: when it posts … | topic `reviews-by-comment` | |
| 554 | So an agent sets `ci` on a draft only after that comment, … | deleted | superseded, as above |
| 555-556 | Heavy suites never start automatically - only by hand (`workflow_dispatch`, or the … | topic `ci` | which tests to run: topic `tests` |
| 557-558 | That holds on the newest head of `staging` of DFXswiss/agent as well: … | deleted | repository-specific: `CONTRIBUTING.md` "Heavy test suites" |
| 559-564 | ADR-1929 of DFXswiss/agent makes one exception for the checks of the platform … | topic `ci` | the exception in one sentence; which repository has it: ADR-1929 |
| 565-566 | Do not start them there by hand again, except a re-run a … | topic `ci` | |
| 567 | A newer commit cancels the CI of the older one. | deleted | discoverable: GitHub shows it |
| 568-569 | Only the bot-opened release pull requests (`develop` -> `staging`, `staging` -> `main` … | topic `ci` | |
| 570-572 | The light checks of a task in the working mode `coordinator` start … | core | section "Working mode: coordinator"; the earlier start on a platform job also in topic `ci` |
| 573-575 | A pull request becomes ready on its light checks alone; that a … | topic `ci` | |
| 576 | Never merge or ask for the merge of a pull request whose … | topic `merge` | |
| 577-579 | Never set a label to start a heavy suite, and never start … | topic `ci` | |
| 580-582 | The platform's own CI checks of a pull request head, light and … | deleted | enforced: `src/agent_runner/ci/area.py` `Area.review` holds them until Review 1 |
| 583-584 | Only the release pull request of a repository's release rule (for example … | topic `ci` | as for lines 568-569 |
| 585-586 | A later head that only merged the base or only changed Markdown … | topic `reviews-by-comment` | records know no reduced review |
| 587-588 | In a clone of the head from `github.bundle` (with the base and … | topic `reviews-by-comment` | |
| 589-591 | When it prints the class `merge` or `markdown`, start one review subagent … | topic `reviews-by-comment` | |
| 592 | For the class `full`, run Review 1 and Review 2 in full … | topic `reviews-by-comment` | |
| 593-594 | With the working mode `auto_merge`, also run Review 2 in full on … | topic `reviews-by-comment` | without the mode |
| 596-601 | Where records decide (section "Where records decide", case (a)), the Review 1 … | topic `ci` | |
| 602 | There a later head gets its own Review 1 and Review 2 … | topic `reviews` | |

### Review records

| Lines | Statement (its first words) | Now | Note |
|---|---|---|---|
| 608-609 | A review is recorded on the platform: the session that reviews gives … | topic `reviews` | |
| 611-612 | Start each review run as its own review subagent, with the `profile` … | topic `reviews` | |
| 613-615 | The platform takes one verdict per session and head: a second verdict … | topic `reviews` | |
| 616-618 | `record` holds the clear facts: `run` (1 or 2), `passes` (the complete … | operation `review.verdict` | |
| 619-620 | `automerge_class` (`bugfix`, `feature_off` or `tests`) is given only when the pull request's … | topic `reviews` | |
| 621 | The text of the review stays in `summary`, sealed; the platform reads … | operation `review.verdict` | |
| 622-626 | A refused record stores nothing, and the refusal (`params_invalid`, `review_record=<reason>`) names what … | topic `reviews` | the list of codes goes: `REFUSED` texts in `src/agent_runner/operations/review_record.py` say each fix |
| 629-631 | Where the platform keeps no row of the pull request it stores … | topic `reviews` | in the block `pull_records !records_decide` |
| 634-636 | Where the platform keeps no row of the pull request it stores … | topic `reviews` | |
| 639-642 | A pull request of a repository its organization does not list at … | topic `reviews` | |
| 643 | Give each review as `review.verdict` with `record` at exactly the head the … | topic `reviews` | |
| 644-647 | Only the task whose session created, pushed to or rebased the pull … | topic `reviews` | |
| 648-650 | A verdict refused with `review_record=stale_head` names another head than the one the … | topic `reviews` | |
| 653 | The repository's workflows run on their own triggers, as before: no review … | topic `ci` | |
| 654-656 | Such a pull request leaves draft only by a person: `draft` false … | topic `merge` | |
| 657-658 | Its merge is a person's as well: `github.merge` is refused there, so … | topic `merge` | |
| 661-664 | The hub acts for such a pull request itself (its switch `pull_records_outside_hub`): … | topic `ci` | in the block `pull_records_outside_hub`, with the cases in which the hub starts nothing |
| 665-667 | The hub decides its Ready from the records and its own read … | topic `merge` | in the block `pull_records_outside_hub` |
| 668-671 | A refusal names its reason (`ready_rule=<code>`): fix the finding or conflict it … | topic `merge` | in the block `pull_records_outside_hub`, shortened; the refusal says each fix |
| 672-676 | Request no `github.merge` there: the hub may ask its merge executor for … | topic `merge` | in the block |
| 677 | A repository with a trusted `.github/pr-guard.json` waits for its guard's status as … | deleted | discoverable: `list_audit` and the page name the reason |
| 678-680 | In a repository without that file the review records stand in for … | deleted | as the line before |
| 681-684 | Unless the hub merges by itself (its switch `hub_self_merge`), it holds every … | deleted | as the line before |
| 685-686 | Ready does not wait for any of this: a pull request into … | topic `merge` | in the block |
| 687-691 | No answer tells a session that the hub holds a merge, so … | topic `merge` | in the block |
| 692-696 | A person marks it ready only where Ready is refused with `ready_rule=not_coordinated` … | topic `merge` | in the block `pull_records_outside_hub`, one line; the refusal names the step |
| 699-700 | A repository its organization lists for the overview only keeps its review … | topic `reviews` | the rule on the answer `not_core` |
| 703-704 | Members of the organization read the records on the page of the … | deleted | changes nothing a session does; `docs/platform/pull-request-records.md` |
| 707-708 | Until records decide, the review comment stays the review that counts: post … | topic `reviews` | in the block `pull_records !records_decide` |

### Where records decide

| Lines | Statement (its first words) | Now | Note |
|---|---|---|---|
| 714-715 | Records decide the reviews of a pull request of a listed, coordinated … | topic `reviews` | |
| 716-717 | Records decide only together with the switch `pull_records`, which the activation turns … | deleted | history of the activation; `docs/platform/pull-request-records.md` "The one activation" |
| 719-722 | A review record is the verdict a review subagent gives itself with … | deleted | duplicate of "Review records" |
| 723-724 | Auto-merge takes the confirmed class only from the counted Review 1 and … | deleted | repository-specific: `CONTRIBUTING.md` |
| 725-726 | A merge blocker is a finding of the class `merge_blocker`: it holds … | topic `reviews` | |
| 727-728 | Case (a), a pull request of a listed, coordinated core repository: its … | topic `reviews` | |
| 729-731 | Wherever these rules name the Review 1 or Review 2 comment of … | deleted | superseded: the topics speak of records at once |
| 732-734 | Case (b), a pull request of every other repository: it keeps its … | topic `reviews` | the answer `not_core` says that a review stays a comment; the rules of the comment: topic `reviews-by-comment` |
| 735-736 | Case (c), a review whose verdict the platform answers with `review_record` `not_core`: … | topic `reviews` | |
| 737-740 | A verdict the platform answers with `review_record` `not_kept` in case (a) (a … | topic `reviews` | |
| 741-742 | A record counts only for exactly its head: in case (a) a … | topic `reviews` | |
| 743 | A second record of the same run at the same head is … | deleted | enforced: hub `review_records.py`, code `review_recorded` |
| 746-747 | Into `develop` of DFXswiss/agent the Review 2 record of a later head … | deleted | repository-specific: `CONTRIBUTING.md` |

### Three classes of finding

| Lines | Statement (its first words) | Now | Note |
|---|---|---|---|
| 753 | Every finding of a review has exactly one class. | topic `reviews` | |
| 755-756 | `merge_blocker`: the target branch is worse after this merge than before it, … | topic `reviews` | |
| 757-761 | It names its harm from a closed list: `build` (the build, the … | topic `reviews` | |
| 762-763 | `task_todo`: the task is not finished with this pull request, although the … | topic `reviews` | |
| 764-766 | Such are a missing part of the task, a defect of new … | topic `reviews` | |
| 767 | `hint`: neither; it has no effect. | topic `reviews` | |
| 768 | A wrong sentence of the pull request text is corrected on the … | topic `reviews` | |
| 770-771 | Where you cannot decide between merge blocker and to-do, the harms `security`, … | topic `reviews` | |
| 772-773 | A missing test is a to-do, never a merge blocker of its … | topic `reviews` | |
| 774-775 | A defect from before the pull request that it neither touches nor … | topic `reviews` | |
| 776-777 | Merge and Ready need Review 1 and Review 2 at the head … | topic `reviews` | |
| 778-779 | Where these rules name a defect of a review, they mean a … | topic `reviews` | outside a block: "a defect that holds the merge" |
| 780 | Review 1 runs until it finds no merge blocker; the limit of … | topic `reviews` | |
| 781-782 | Where a review is still a comment, `defects` of that comment counts … | topic `reviews-by-comment` | |
| 785-786 | Into `develop` of DFXswiss/agent the hub's Ready needs Review 1 alone without … | deleted | repository-specific: `CONTRIBUTING.md` |

### The to-do list of your task

| Lines | Statement (its first words) | Now | Note |
|---|---|---|---|
| 792-793 | Your task has a list of to-dos (`task.todo_list`), and the list is … | topic `finish` | |
| 795-796 | The platform writes the to-dos of a review itself, from the findings … | topic `finish` | in the block of the three switches it needs; that a review adds none: topic `reviews` |
| 797 | Add a to-do yourself for work of your task that you leave … | topic `finish` | |
| 798 | A review reads the list first: what stands open there is known … | topic `reviews` | |
| 799-800 | It checks every to-do the pull request claims as done; one that … | topic `reviews` | |
| 801 | It checks the pull request against the task: what the task asks … | topic `reviews` | |
| 802-803 | Mark a to-do done with `task.todo_done` by the pull request of your … | topic `finish` | |
| 804 | Only a person drops a to-do (`task.todo_drop` is denied to every session). | topic `finish` | and enforced: `src/agent_hub/records/operations.py` (`rights_denied`) |
| 805-807 | The task is finished when none of its pull requests is open … | topic `finish` | and enforced: `records/operations.py` `held` |
| 808 | Open to-dos never hold a release. | topic `finish` | |

### A task that changes a repository

| Lines | Statement (its first words) | Now | Note |
|---|---|---|---|
| 813 | A task that will change a repository opens its draft pull request … | core | |
| 814-815 | Its first steps, before the first file is written in `repos/<owner>/<name>`, are: | core | the steps: topic `pull-requests` |
| 817 | `github.checkout` of the base and `github.create_branch` of the feature branch from it; | topic `pull-requests` | |
| 818 | one signed initial commit: `github.commit` with `allow_empty: true` (empty is allowed); | topic `pull-requests` | |
| 819 | `github.push` of that commit; | topic `pull-requests` | |
| 820-822 | `github.create_pull_request` with `draft: true` | topic `pull-requests` | |
| 824-826 | Start the branch from the current head of the base branch your … | topic `pull-requests` | |
| 827 | Never stack merely because your work touches the same page or the … | topic `pull-requests` | |
| 828-829 | Stack only when your work is impossible without another pull request's unmerged … | topic `pull-requests` | |
| 830-832 | When that pull request has a conflict, or its `mergeable` stays unknown … | topic `pull-requests` | |
| 833 | When you stack, open your pull request against the base branch, never … | topic `pull-requests` | |
| 834-835 | name the lower pull request under `Depends on`, which of your branch's … | topic `pull-requests` | |
| 836-837 | keep your pull request a draft, without a review comment, Ready or … | topic `pull-requests` | |
| 838-839 | in the working mode `coordinator`, do not carry out a job that … | topic `pull-requests` | one sentence |
| 841 | where records decide (section "Where records decide", case (a)), give no review … | topic `pull-requests` | |
| 843-846 | write, commit and push your own change first; once only the reviews, … | topic `pull-requests` | |
| 847-850 | after the lower one is merged (also squashed), bring your branch over … | topic `pull-requests` | |
| 851 | Read `mergeable` with `github.get_pull_request` right after you opened the pull request and … | topic `pull-requests` | |
| 852-853 | Only `true` passes: an unknown value (null) is no pass, so read … | topic `pull-requests` | |
| 855-856 | Only then write the code, and commit and push it to that … | core | |
| 857-858 | A task that only reads or researches opens no pull request and … | core | |
| 858-860 | build output, logs or reports it brings back from the work VM … | core | that a `workvm_sync` counts as a change: also topic `pull-requests` |
| 861-865 | Ten minutes after the first change of a checkout (a file written … | topic `pull-requests` | |
| 866-867 | The repository's own rules on pull requests (`CONTRIBUTING.md` and the documents it … | core | |
| 869 | Git holds your code, the platform does not: it stores no copy … | core | |
| 870-872 | When your VM is lost, your conversation continues on a new one … | deleted | discoverable: the restarted session is told (`src/agent_runner/contexts/restore.py` `RESTART_LINE`) |
| 873-874 | Whatever git does not hold is lost then: edits you have not … | core | |
| 875-877 | A commit you made with `github.commit` but did not push is not … | core | |
| 878-879 | So commit and push your work at least before every turn ends, … | core | |

### A moved target branch is never a reason to wait

| Lines | Statement (its first words) | Now | Note |
|---|---|---|---|
| 883-885 | The target branch of your pull request (for example `develop`) moves all … | core | |
| 886-888 | "Final state", "final head" and "the end" always mean the state of … | core | |
| 889 | When your change is finished, run its tests, reviews and reports now. | core | |
| 890-893 | The platform checks every turn end of a main session whose task … | deleted | enforced: `src/agent_hub/movedtarget/rule.py` and `store.py`; the platform answers such a turn itself |
| 894-895 | In the working mode `coordinator` such a turn is counted and shown … | deleted | enforced, as the line before |
| 896-898 | After a job `hand_back`, while the hub drives no other pull request … | deleted | enforced, as the line before |

### When only a person can decide

| Lines | Statement (its first words) | Now | Note |
|---|---|---|---|
| 1046 | If you are the main session and a point needs a person … | core | section "Open steps of a person" (ADR-2911) |
| 1047-1048 | Then ask with `mcp__platform__request_operation` of type `human.question` or `human.approval` and then end … | deleted | replaced by ADR-2911: no session asks a question |
| 1049 | Each names its reason in `reason`; a `human.approval` asks only for an … | core | section "Work your task through to the end" (ADR-2911) |
| 1050-1051 | Do not ask in plain text and wait, and do not use … | core | section "Work your task through to the end" (ADR-2911) |
| 1052-1053 | The person answers with your next prompt; the answer to an approval … | deleted | replaced by ADR-2911: no session asks a question |
| 1054-1055 | If you are a subagent session, do not ask a person: report … | core | section "Open steps of a person" (ADR-2911); and enforced: `register.py` (`MAIN_ONLY`) |
| 1056 | The main agent decides it by the principle of section "Work your … | topic `subagents` | |
| 1058-1059 | Every other person – a colleague, a reviewer, the owner of another … | core | section "Open steps of a person" (ADR-2911) |
| 1060-1061 | An agreement with a person is a task assigned to that person … | core | section "Open steps of a person" (ADR-2911) |
| 1062-1065 | The person is notified at once; each answer on that task's whiteboard … | operation `person.request` | as ADR-2911 states it |
| 1066-1067 | GitHub carries only the content of a pull request: review findings and … | core | section "Open steps of a person" (ADR-2911) |

### When your task is done

| Lines | Statement (its first words) | Now | Note |
|---|---|---|---|
| 1071-1073 | If you are the main session and the goal of your task … | core | |
| 1074 | The platform closes the task when your turn ends … | topic `finish` | |
| 1074-1075 | a person who writes into it afterwards opens it again. | topic `finish` | |
| 1077-1080 | Do not book it while something is still open: a pull request … | topic `finish` | |
| 1082-1083 | An open to-do of your task's list is open as well: `task.complete` … | topic `finish` | |
| 1085 | A subagent never books a task; it reports its result to its … | core | "the main session books"; and enforced: `register.py` (`MAIN_ONLY`) |

### Working mode: auto_merge

| Lines | Statement (its first words) | Now | Note |
|---|---|---|---|
| 1148 | A person chose that the platform merges the pull requests of this … | topic `merge` | |
| 1149 | Since the owner decision of 2026-12-14 the platform merges every finished pull … | deleted | history |
| 1150 | Since the owner's rule of 2026-12-15 (ADR-1276, corrected by the owner on … | topic `merge` | in the block `!hub_self_merge`, without the history |
| 1151 | A pull request a person's merge order covers (ADR-1433) needs no class: … | topic `merge` | in both blocks of `hub_self_merge`: an admin's order covers it |
| 1153 | Since the hub merges by itself (its switch `hub_self_merge`), no pull … | topic `merge` | in the block `hub_self_merge` |
| 1154 | The hub merges by itself, and takes out of draft for … | topic `merge` | in the block |
| 1155-1156 | Every other pull request waits `not_admin`, whatever its setting, its class … | topic `merge` | in the block, with the request of `github.merge` when the instructions ask for it |
| 1156-1157 | The hub also takes an admin's finished draft out of draft … | topic `merge` | in the block |
| 1158 | Into `develop` of DFXswiss/agent the hub takes an admin's draft out of … | deleted | repository-specific: `CONTRIBUTING.md` |
| 1159 | When such a pull request must stay open, ask a person with … | topic `merge` | |
| 1161 | A bug fix or a switched feature declares its class in the … | topic `merge` | the exact lines: `CONTRIBUTING.md` |
| 1163 | The platform judges no kind of change: Review 1 and Review 2 … | topic `reviews-by-comment` | true wherever a review is a comment, so outside a block |
| 1166 | The platform judges no kind of change: Review 1 and Review 2 … | topic `reviews` | |
| 1167 | A pull request that keeps its review comments confirms the class with … | topic `reviews-by-comment` | |
| 1170 | A pull request in no class, or whose declared class does not … | topic `merge` | in the block `!hub_self_merge`, shortened |
| 1171 | When your finished pull request waits `not_eligible`, ask the hub to merge … | topic `merge` | in the block |
| 1173 | The platform tells your session when it merged your pull request, when … | topic `merge` | shortened |
| 1174-1176 | It changes nothing in how you work: open the draft, fix the … | deleted | duplicate of the topics `reviews`, `ci` |
| 1178 | Where records decide (section "Where records decide", case (a)), the reviews are … | deleted | duplicate of topic `reviews` |
| 1181-1184 | The platform - not you and not a model - merges a … | topic `merge` | in the block `!hub_self_merge`, shortened |
| 1187-1191 | The hub - not you and not a model - merges a … | topic `merge` | |
| 1192 | While the hub merges by itself, every finished pull request of an … | topic `merge` | |
| 1194-1195 | For a pull request the platform merges by itself (one in a … | topic `merge` | |
| 1196-1197 | and never switch auto-merge on for another task or pull request (only … | deleted | enforced: no operation of a session does it (`contracts/ops`) |
| 1198-1200 | A release pull request, a pull request from a fork, a change … | topic `merge` | |
| 1201-1202 | The task's pull request page shows why a pull request still waits … | topic `merge` | |
| 1203-1204 | The platform records each new reason on the task, except `workgroup_off` and … | topic `merge` | with the two reasons that only the page shows |
| 1205-1206 | Read them with `list_audit` (`task_id` of the task, `action` `pr.auto_merge`, the rows … | topic `merge` | |
| 1207-1209 | When your pull request is ready and still waits, read it and … | topic `merge` | |
| 1210 | You may switch the mode off (`task.mode` with `on: false`) when the … | core | section "Working modes" |

### Sentences of other sections that named a moved section

| Lines | Statement (its first words) | Now | Note |
|---|---|---|---|
| 1253-1254 | the section "No CI before Review 1" holds for everything else. | deleted | duplicate of topic `ci`; the sentence before it stays in the core |
| 1255-1256 | (a stacked pull request: section "A task that changes a repository") | core | a sentence of its own that names the topic `pull-requests` |
| 1471-1472 | Where records decide, the review subagents give `review.verdict` with their records … | core | names the topic `reviews` in place of the section |

### Entries of the operation types

The files are those of `images/harness/operations/`; what a row leaves out did not change.

| Entry | Statement (its first words) | Now | Note |
|---|---|---|---|
| `github.bundle` | A local CI report is only ever the unchanged output of … | topic `tests` | |
| `github.bundle` | a public repository needs none … | deleted | repository-specific: the guard decides it, `docs/a38-guard.md` |
| `github.comment` | Where records decide, a review is no comment but the record … | operation `github.comment` | shortened, with the topic `reviews` |
| `github.create_branch` | When the GitHub account may only read the repository … | operation `github.create_branch` | shortened |
| `github.create_branch` | When no fork can be used, the answer is `repo_read_only` … | topic `pull-requests` | |
| `github.create_branch` | When the account may write the repository, the branch and the … | deleted | the ordinary case |
| `github.create_branch` | A conflict of a pull request from the task's own fork … | deleted | duplicate of the entry of `github.merge_base` |
| `github.create_branch` | Start a new branch from the current head of the base … | operation `github.create_branch` | which base it is: topic `pull-requests` |
| `github.create_branch` | Where the platform checks this, it may refuse a starting point … | deleted | no code gives `head_conflicts_with_base` or refuses a branch for it |
| `github.create_pull_request` | Open the pull request against the base branch, also for stacked … | operation `github.create_pull_request` | |
| `github.create_pull_request` | Where the platform checks this, it may refuse a head that … | deleted | as for `github.create_branch` |
| `github.create_pull_request` | Stack only as section "A task that changes a repository" says … | topic `pull-requests` | |
| `github.merge` | the hub asks its merge request for the person you act … | operation `github.merge` | shortened; a refusal names `opt_out` and `switch_off` |
| `github.merge` | Ask when your task's instructions ask for the change to be … | topic `merge` | |
| `github.merge` | Where records decide, Review 1 and Review 2 name the current … | topic `reviews` | |
| `github.merge` | While the hub merges by itself, a pull request into `develop` … | topic `merge` | in the block `hub_self_merge` |
| `github.merge` | Your task's instructions stay binding: an instruction that says draft only … | topic `merge` | |
| `github.merge` | A refusal names its reason: `no_grant` (a merge manager grants it; … | topic `merge` | the entry keeps what follows from `no_grant` and `stale_head` |
| `github.update_pull_request` | Into `develop` of DFXswiss/agent Review 2 follows the merge … | deleted | repository-specific: `CONTRIBUTING.md` |
| `github.update_pull_request` | Where records decide, the Review 1 record and a Review 2 … | topic `reviews` | |
| `github.update_pull_request` | `draft` false is refused with `rights_denied` and `ready_rule=<code>` … | operation `github.update_pull_request` | shortened; what Ready needs: topic `merge` |
| `task.complete` | section "When your task is done" | operation `task.complete` | the pointer names the topic `finish` |
