# PULLS-LINKS-FRAME – the lists and figures of the linked pull requests follow a stored change at once

A follow-up of PULLS-LINK-STATES.md.
The hub stores the states and figures of a workgroup's linked pull requests, and a client learned of a stored change only by a time of its own.
By KONZEPT E-105 no path of an event may wait for an interval, so the hub now says when it has stored something new.

There is no feature switch.

## Frame `pr_links` of `GET /v1/stream`

`{org_id, wg_id}`, content-free, only to the browsers whose user reads the workgroup.

It says that a list or a figure of `GET /v1/workgroups/{wg}/pr-links` answers something else than before: another state, another member of a list, another person, age class or auto-merge of a link, or another number.
It is sent after the commit that stored this, so a read that begins with the frame answers the new state:

- by the job `contexts.link_states`, after each transaction of a pass that changed a list or a figure;
- by a member's change of a link that is stored in its own transaction: a link made or removed, its person, links marked same, the auto-merge switch and the merge account of the workgroup;
- by a named pull request, a link's auto-merge setting and a device's report of outcomes, once their states are stored.

A pass that changed nothing sends none, and neither does one that only took over a newer check of the same conflict watch.
The kept state of the watch and `untold` of a row reach the client in the frame `pr_watch`, as before.

## What begins a pass

The job no longer depends on its interval for what an event says.
Besides a member's request and a device's report, these begin a pass at once, after their own commit:

- a delivery of GitHub that opened, closed or reopened a pull request, of a listed repository or of one a link names;
- a read of the hub that found a pull request new, ended or open again;
- the hub's own read of a named pull request, and the jobs that settle or audit a conflict watch;
- a kept decision of the hub about an auto-merge.

The interval of 10 s stays for what time alone changes, such as an age class.

## Clients

- The web client reads the lists and figures it shows again at the frame: the first read at once, and what arrives while it runs as one more read after it.
  It does the same after every new connection of the stream, because it may have missed frames while it had none.
- A client of before ignores the frame and goes on as it did.

## Fixtures

- `ws/sse/pr_links`: `valid/basic.json`, `invalid/extra-field.json`.
- `ws/sse/frame`: `valid/pr-links.json`, `invalid/pr-links-without-wg.json`.
