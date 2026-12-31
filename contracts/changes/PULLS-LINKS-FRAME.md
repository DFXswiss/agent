# PULLS-LINKS-FRAME – the lists and figures of the linked pull requests follow a stored change at once

A follow-up of PULLS-LINK-STATES.md.
The hub stores the states and figures of a workgroup's linked pull requests, and a client learned of a stored change only by a time of its own.
The hub now says when it has stored something new, and the events named below begin the pass that stores it at once (KONZEPT E-105).

There is no feature switch.

## Frame `pr_links` of `GET /v1/stream`

`{org_id, wg_id}`, content-free, only to the browsers whose user reads the workgroup.

It says that a list or a figure of `GET /v1/workgroups/{wg}/pr-links` answers something else than before: another state, another member of a list, another person, age class or auto-merge of a link, or another number.
It is sent after the commit that stored this, so a read that begins with the frame answers the new state:

- by the job `contexts.link_states`, after each transaction of a pass that changed a list or a figure;
- by a member's change of a link that is stored in its own transaction: a link made or removed, its person, links marked same, the auto-merge switch and the merge account of the workgroup;
- by a named pull request and a link's auto-merge setting, once their states are stored and only when these changed a list or a figure;
- by a device that seals the body of its link again, which the rows carry;
- by a device's report of outcomes, once their states are stored: each of its links has another outcome, which its row names.

A request that changed nothing sends none, such as a person set who was set already.
A pass that changed nothing sends none, and neither does one that only took over a newer check of the same conflict watch.
The kept state of the watch and `untold` of a row reach the client in the frame `pr_watch`, as before.

## What begins a pass

These events begin a pass at once, after their own commit:

- a link made or removed, its person, links marked same (also by a device that registers its link again), a named pull request, a link's auto-merge setting, and the auto-merge switch and merge account of the workgroup;
- a device's report of an outcome, of a conflict watch, of who took part or of an auto-merge attempt, where it changed something of a link;
- a task closed or opened again, by whomever, and another responsible person of a task;
- a person who asks a task to work on a pull request (`POST /v1/workgroups/{wg}/pr-involvement`), once the row is stored: an open task may watch the link of a closed one from then on;
- another list of the workgroups a company account of GitHub is enabled for (`PUT /v1/github-identities/{id}/workgroups`): the account may be the merge account of one of them;
- a merge obligation opened, moved on or settled, by a device's report or by the hub;
- an outcome the hub books itself;
- a merge order given or ended;
- a delivery of GitHub that opened, closed or reopened a pull request, of a listed repository or of one a link names;
- a read of the hub's reader that found a pull request new, ended or open again;
- the hub's own read of a named pull request that says anything new or whose failure appeared, changed or went away, and the jobs that settle or audit a conflict watch;
- a decision of the hub after which the auto-merge of a link shows another state or reason.

The hub's own reads of named pull requests begin it after the commit of each repository, before the next one is read.
A pass works out every link that goes on or owes an obligation.

Every other input of a link's stored row follows at the next pass of the interval of 10 s, whether it is named here or not.
Known ones are:

- what time alone changes, such as an age class and the bound after which a conflict counts as not told;
- a repository that is listed or no longer listed, or whose reader fails or works again;
- what a pass left that failed or could not run;
- the main session of the watching task and the presence of its device, which decide the reason of `untold`: they change too often to begin a pass.

A change on a link that is stored as ended follows in the walk over the ended links, 1,000 of them in a pass, also when one of the events above made it.

## Clients

- The web client reads the lists and figures it shows again at the frame: the first read at once, and what arrives while it runs as one more read after it.
  It does the same after every new connection of the stream, because it may have missed frames while it had none.
- A client of before ignores the frame and goes on as it did.

## Fixtures

- `ws/sse/pr_links`: `valid/basic.json`, `invalid/extra-field.json`.
- `ws/sse/frame`: `valid/pr-links.json`, `invalid/pr-links-without-wg.json`.
