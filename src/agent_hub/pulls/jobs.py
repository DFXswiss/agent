"""The jobs of the pulls area (ADR-1137 section 1; ADR-027 section 4 `<area>/jobs.py:JOBS`).

`pulls.sync_repos` writes the list of the core repositories into the hub's tables at start (`at_start`: the reader of
ADR-1137 sections 2 and 3 finds the list before the first request) and every 10 minutes (`agent_hub.pulls.sync`).
`pulls.sync_overview` writes that list every second once it lags the overview setting of the core organization
(ADR-1516 section 2, `agent_hub.pulls.sync.sync_overview`): the save of the setting no longer writes it (ADR-1191 V51).
`pulls.read` is the pull reader (ADR-1137 sections 2 and 3, `agent_hub.pulls.reader`): one pass every second.
`pulls.reconcile` reconciles the repositories apart from it, in the mirror process or in a lane of the hub (ADR-4716,
`agent_hub.pulls.reconciler`).
`pulls.ready` builds the facts a merge waits for beside it, at once by the event (ADR-2939, `agent_hub.pulls.ready`).

`pulls.merge_obligations` reads every minute the merges of core pull requests the hub recorded and the core pull
requests whose merge obligation is open, and opens, updates and closes their obligations from the hub's own review
state (ADR-1153, `agent_hub.tasks.obligations.sweep_job`).

`pulls.open_history` takes the snapshot of the open pull requests of every organization's overview setting once per
slot of 30 minutes, the history of the chart of the Pull Requests page (`agent_hub.pulls.history`); it looks every
minute for a slot without its row.

`pulls.linked` reads every minute the state of the linked pull requests of closed tasks that the hub's reader does not
hold current and settles the links whose pull request ended (ADR-1316 D-2, `agent_hub.pulls.linked`).

`pulls.page_link` puts the address of a pull request's page first in the text of a pull request opened or edited on
GitHub itself, from the noted `pull_request` deliveries, every `page_link.INTERVAL_SECONDS` while the switch
`pull_page_link` is on (PR-2319, `agent_hub.pulls.page_link`).

`pulls.skips` looks every 30 seconds for a core repository whose head moved since the hub counted the tests its
code skips, and reads one (ADR-3234, `agent_hub.pulls.skips`).

`pulls.covered_repos` keeps every minute which repositories of the owners of active webhooks are covered beside the core
repositories, and `pulls.covered_read` reads their open pull requests, one pass every five seconds, in lanes and within
the budget of each installation (ADR-4518, `agent_hub.pulls.covered`).

`pulls.lives` reads, within the same budget, when the pull requests of the counted repositories were open, and
`pulls.course` counts from it the course of the open ones over time for the page Pull Requests. Both are woken by the
event, and look every five seconds as the safety net whether there is something to do (ADR-1516 section 17,
`agent_hub.pulls.lives`, `agent_hub.pulls.course`).

`pulls.counts` counts the open pull requests of each core repository for the summary, the page of a GitHub owner and the
totals of the list, at once after an event, every five seconds as the safety net (KONZEPT E-101,
`agent_hub.pulls.counts`).

`pulls.red_branches` judges the listed branches from the stored checks and lists, at once after an event, with a
sweep every minute behind it: which one is red, since when and why (ADR-4679, `agent_hub.pulls.redbranch`).

`pulls.covered_created` takes every pull request the platform created outside the core repositories into the same state,
in whatever repository, as soon as its creation is registered, and wakes `pulls.covered_read` for it. It is woken too
when a link's outcome is stored or a repository can no longer be read (ADR-4675, `agent_hub.pulls.covered.created`).
"""

from __future__ import annotations

from agent_hub.jobs import Job
from agent_hub.pulls import counts, course, frames, history, linked, lives, page_link, ready, reconciler, skips
from agent_hub.pulls.covered import created as covered_created
from agent_hub.pulls.covered import reader as covered_reader
from agent_hub.pulls.covered import repos as covered_repos
from agent_hub.pulls.reader import PASS_SECONDS, read_pulls
from agent_hub.pulls.redbranch import jobs as redbranch
from agent_hub.pulls.sync import sync_overview, sync_repos
from agent_hub.tasks.obligations import sweep_job

SYNC_INTERVAL_SECONDS = 600.0
OVERVIEW_INTERVAL_SECONDS = 1.0
"""How often `pulls.sync_overview` asks whether the list lags the setting (one statement while it does not)."""
OBLIGATION_INTERVAL_SECONDS = 60.0

JOBS = (
    Job(
        "pulls.sync_repos",
        SYNC_INTERVAL_SECONDS,
        sync_repos,
        initial_delay_seconds=SYNC_INTERVAL_SECONDS,
        at_start=True,
    ),
    Job("pulls.read", PASS_SECONDS, read_pulls, initial_delay_seconds=PASS_SECONDS),
    reconciler.JOB,
    ready.JOB,
    Job("pulls.merge_obligations", OBLIGATION_INTERVAL_SECONDS, sweep_job, wakeable=True),
    Job(
        "pulls.sync_overview",
        OVERVIEW_INTERVAL_SECONDS,
        sync_overview,
        initial_delay_seconds=OVERVIEW_INTERVAL_SECONDS,
    ),
    Job("pulls.open_history", history.PASS_SECONDS, history.run_job),
    Job(
        linked.JOB,
        linked.PASS_SECONDS,
        linked.run_job,
        initial_delay_seconds=linked.PASS_SECONDS,
        wakeable=True,
        spacing_seconds=1.0,
    ),
    Job("pulls.page_link", page_link.INTERVAL_SECONDS, page_link.run_job),
    skips.JOB,
    Job("pulls.covered_repos", covered_repos.PASS_SECONDS, covered_repos.run_job),
    Job(
        covered_created.READ_JOB,
        covered_reader.PASS_SECONDS,
        covered_reader.run_job,
        initial_delay_seconds=covered_reader.PASS_SECONDS,
        wakeable=True,
    ),
    Job(covered_created.JOB, covered_created.PASS_SECONDS, covered_created.run_job, wakeable=True),
    Job(lives.JOB, lives.PASS_SECONDS, lives.run_job, initial_delay_seconds=lives.PASS_SECONDS, wakeable=True),
    Job(frames.COURSE, course.PASS_SECONDS, course.run_job, initial_delay_seconds=course.PASS_SECONDS, wakeable=True),
    counts.JOB,
    redbranch.JOB,
)
