"""Rights profiles of sessions and the built-in agent roles (ADR-094 sections 1 and 2; `contracts/ops/classes.json`).

A **profile** is an optional restriction of one session: the operation types it may request and the reach of its read
tools (`all` as its human, ADR-089; `workgroup` only its own workgroup; `task` only its own task). No profile means
every right (interpretation A1, rule E-11); nothing here is ever assigned by default.

Every operation type has exactly one **class** (`CLASSES`, a copy of `contracts/ops/classes.json`; a test holds both
equal and refuses a type without a class). The built-in profiles (`BUILTIN`, the roles of Idee 42) are derived from the
classes, so a new type falls into the roles by its class without a list being edited.

A profile also lists **rights** (`RIGHTS`, `contracts/ops/classes.json` `rights`): entries that no session requests as
an operation but that a platform tool needs (the contract's `tools` map). `browser.input` (ADR-912) is the right to act
in the platform browser - click, hover, type, select, press, evaluate, upload, download, answer a dialog - next to
`browser.open`, which opens and reads pages. A right has a class like a type, so the roles get it by their classes;
the hub decides it, and runner and guest only apply the profile they are sent (E-76).

A profile is resolved into a `Profile` **when it is assigned** and stored as a snapshot (`as_json`): a later change of a
definition never widens or narrows a running assignment. `within(child, parent)` is the rule "a child never has more
than its parent"; its one exception is the verdict of a reviewer (`orders_reviews`, `may_start`, `narrowed`).
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, replace
from types import MappingProxyType
from typing import Any

READ, WRITE, RUN, DELEGATE, ASK = "read", "write", "run", "delegate", "ask"
SCAN, REVIEW, MERGE = "scan", "review", "merge"
CLASS_NAMES = (READ, WRITE, RUN, DELEGATE, ASK, SCAN, REVIEW, MERGE)

CLASSES: Mapping[str, str] = MappingProxyType(
    {
        "browser.close": RUN,
        "browser.open": RUN,
        "cloudflare.pages_deploy": MERGE,
        "cloudflare.pages_rollback": MERGE,
        "dfx.debug": READ,
        "github.bundle": READ,
        "github.checkout": READ,
        "github.comment": WRITE,
        "github.commit": WRITE,
        "github.create_branch": WRITE,
        "github.create_issue": WRITE,
        "github.create_pull_request": WRITE,
        "github.get_issue": READ,
        "github.get_pull_request": READ,
        "github.list_identities": READ,
        "github.list_reviews": READ,
        "github.get_checks": READ,
        "github.list_commits": READ,
        "github.get_job_logs": READ,
        "github.rerun": WRITE,
        "github.workflow_dispatch": WRITE,
        "github.merge": MERGE,
        "github.list_issues": READ,
        "github.list_pull_requests": READ,
        "github.list_repositories": READ,
        "github.merge_base": WRITE,
        "github.push": WRITE,
        "github.rebase": WRITE,
        # ADR-4767: a release that lets the hub merge; only the hosted orchestrator (`ORCHESTRATOR_ONLY`)
        "github.release_rules": MERGE,
        "github.request_connection": READ,
        "github.update_issue": WRITE,
        "github.update_pull_request": WRITE,
        "host.applescript": RUN,
        "host.browser.click": RUN,
        "host.browser.evaluate": RUN,
        "host.browser.navigate": RUN,
        "host.browser.screenshot": RUN,
        "host.browser.snapshot": RUN,
        "host.browser.type": RUN,
        "host.exec": RUN,
        "host.file": RUN,
        "human.approval": ASK,
        "human.question": ASK,
        "loki.query": READ,
        "mac.release": RUN,
        "mac.request": RUN,
        "mail.draft": WRITE,
        "mail.find": READ,
        "mail.label": WRITE,
        "mail.send": WRITE,
        # ADR-1049 section 8
        "milestone.link_pr": WRITE,
        "milestone.link_task": WRITE,
        "milestone.list": READ,
        "milestone.show": READ,
        # pull-request-records.md, "The to-do list of a task": every session of the task lists and adds (a review
        # too, so adding is `ask` like a question to the person), a session that writes marks one done
        "task.todo_list": READ,
        "task.todo_add": ASK,
        "task.todo_done": WRITE,
        "task.todo_drop": WRITE,
        "monitor.configure": WRITE,
        "monitor.mute": WRITE,
        "monitor.result": READ,
        "monitor.set_check": WRITE,
        "person.request": ASK,
        # ADR-889: a session that writes runs ended checks of a head again
        "ci.rerun": WRITE,
        # ADR-2925: every session of a task may note what it found about a pull request, a review too
        "pull.note": ASK,
        "pull.note_list": READ,
        "review.verdict": REVIEW,
        "security.report": SCAN,
        "subagent.instruct": DELEGATE,
        "subagent.request": DELEGATE,
        "subagent.stop": DELEGATE,
        "task.capture": ASK,
        "task.complete": ASK,
        "task.mode": WRITE,
        "task.set_title": WRITE,
        "telegram.find": READ,
        "telegram.send": WRITE,
        "test.run": RUN,
        "web.request": WRITE,
        "workvm.release": RUN,
        "workvm.request": RUN,
    }
)
"""The class of every operation type (`contracts/ops/classes.json`)."""

BROWSER_INPUT, BROWSER_OPEN = "browser.input", "browser.open"
RIGHTS: Mapping[str, str] = MappingProxyType({BROWSER_INPUT: RUN})
"""The class of every right that is no operation type (`contracts/ops/classes.json` `rights`, ADR-912)."""
RIGHT_NEEDS: Mapping[str, str] = MappingProxyType({BROWSER_INPUT: BROWSER_OPEN})
"""The type a right is useless without: acting in the browser needs the browser (a profile with the right but not the
type is refused, `invalid_operations`)."""

REACH_ALL, REACH_WORKGROUP, REACH_TASK = "all", "workgroup", "task"
REACHES = (REACH_TASK, REACH_WORKGROUP, REACH_ALL)
"""The reaches of the read tools, narrowest first (`task` ⊂ `workgroup` ⊂ `all`)."""

ROLE_CLASSES: Mapping[str, frozenset[str]] = MappingProxyType(
    {
        "read_only": frozenset({READ, DELEGATE, ASK}),
        "development": frozenset({READ, WRITE, RUN, DELEGATE, ASK}),
        "security": frozenset({READ, RUN, SCAN, DELEGATE, ASK}),
        "review": frozenset({READ, REVIEW, RUN, DELEGATE, ASK}),
        "merge": frozenset({READ, MERGE, DELEGATE, ASK}),
        "analysis": frozenset({READ, DELEGATE, ASK}),
    }
)
"""The built-in roles by the classes they allow (ADR-094 section 2; `analysis`: the process analysis, ADR-097 section
2 - the classes of `read_only`, and the session start names the analysis brief of the harness)."""

ANALYSIS = "analysis"

ORCHESTRATOR = "orchestrator"
"""The built-in profile of the user's hosted orchestrator (ADR-320 section 3, ADR-912, ADR-2807): it captures tasks,
manages other sessions through its agent tool and keeps their pull requests moving, and writes no code, documentation
or review itself. Its own operations are exactly the types of `ORCHESTRATOR_OPERATIONS`."""

ORCHESTRATOR_LOOKUPS = frozenset(
    {
        "browser.close",
        "browser.open",
        "github.checkout",
        "github.get_checks",
        "github.get_issue",
        "github.get_job_logs",
        "github.get_pull_request",
        "github.list_commits",
        "github.list_issues",
        "github.list_pull_requests",
        "github.list_repositories",
        "github.list_reviews",
    }
)
"""What the hosted orchestrator looks up itself, read only (ADR-912): the GitHub reads of code, pull requests, issues,
commits, checks and reviews of the repositories the owner's GitHub connection may read, the checkout of a repository
into its own workspace (read there with `Read`, `Grep`, `Glob`), and the platform browser to open and read pages -
without the right `browser.input`, so runner and guest refuse it every browser tool that acts in a page (the contract's
`tools` map)."""

ORCHESTRATOR_WRITES = frozenset(
    {
        "github.comment",
        "github.create_issue",
        "github.update_issue",
        "github.update_pull_request",
    }
)
"""The coordinating GitHub writes of the hosted orchestrator's mission (ADR-2807 section 2): a comment on an issue or a
pull request that takes no notes, the labels and draft state of a pull request, and issues. None of them changes code
or merges."""

ORCHESTRATOR_NOTES = frozenset({"pull.note", "pull.note_list"})
"""The notes about a pull request (ADR-2925): the hosted orchestrator names a merge blocker in one, because the hub
refuses it as a plain comment (`note_instead`)."""

ORCHESTRATOR_ONLY = frozenset({"github.release_rules"})
"""The types only the hosted orchestrator requests, for the person whose it is (ADR-4767): no built-in role gets them by
its classes, and the hub denies them to every other session whatever its profile (`agent_hub.personacts.rulesops`)."""

ORCHESTRATOR_OPERATIONS = ORCHESTRATOR_LOOKUPS | ORCHESTRATOR_WRITES | ORCHESTRATOR_NOTES | ORCHESTRATOR_ONLY
"""The operation types of the built-in `orchestrator`. Every other type stays refused (ADR-2807 section 3): no commit,
push, branch or pull request, no merge (it asks the hub with `pr merge`), no re-run or start of a workflow of a session,
no review verdict, work VM, test run, scan, mail, `dfx.debug`, `loki.query`, `web.request` with a vault item, subagent,
question as an operation, task title or working mode. `docs/platform/orchestrator-mission.md` names per duty of the
mission what it needs, and a test holds the two together."""

TASK_ORCHESTRATOR = "task_orchestrator"
"""The built-in profile of the main session of a task whose handling is `orchestrator` (ADR-1012 section 2): it
coordinates and writes no code itself. Never assigned: the hub computes it for such a session
(`agent_hub.profiles.store.effective_many`), and its children do not inherit it."""

COORDINATION_WRITES = frozenset(
    {
        "browser.close",
        "browser.open",
        "github.comment",
        "github.create_issue",
        "github.rerun",
        "github.update_issue",
        "github.update_pull_request",
        "task.mode",
        "task.set_title",
    }
)
"""The types of the classes `write` and `run` an orchestrator session keeps (ADR-1012 section 2): comments, issues, the
text and draft state of a pull request, a re-run of checks, its task's title and modes, and the browser to read pages.
Every other type of these classes - commit, push, rebase, merge base, branch, pull request, test run, work VM, Mac,
`web.request`, `telegram.send`, the start of a workflow (`github.workflow_dispatch`, ADR-1259 section 5) and every new
one until it is named here - writes or runs code and stays refused, and so
does the right `browser.input`."""

DEPLOYS = frozenset({"cloudflare.pages_deploy", "cloudflare.pages_rollback"})
"""The deploys of the class `merge`: an orchestrator session deploys nothing (ADR-1012 section 2). It keeps the type
`github.merge` of that class: a session's `github.merge` asks the hub's merge request of its task owner (ADR-1905,
check H3d of `agent_hub.operations.register`); only the hub's executor merges."""

NAME_RE = re.compile(r"[a-z][a-z0-9_-]{0,39}")
SCOPE_BUILTIN, SCOPE_ORG, SCOPE_WG = "builtin", "org", "wg"


@dataclass(frozen=True)
class Profile:
    """A resolved profile: its name, the operation types it allows and the reach of its reads."""

    name: str
    operations: frozenset[str]
    reads: str

    def allows(self, op_type: str) -> bool:
        return op_type in self.operations

    def as_json(self) -> dict[str, Any]:
        """The stored snapshot `{name, operations (sorted), reads}`."""
        return {"name": self.name, "operations": sorted(self.operations), "reads": self.reads}


def of_classes(classes: Iterable[str]) -> frozenset[str]:
    """Every operation type and every right whose class is one of `classes`, without the types only the hosted
    orchestrator requests (`ORCHESTRATOR_ONLY`)."""
    wanted = frozenset(classes)
    return frozenset(name for name, found in {**CLASSES, **RIGHTS}.items() if found in wanted) - ORCHESTRATOR_ONLY


BUILTIN: Mapping[str, Profile] = MappingProxyType(
    {
        **{name: Profile(name, of_classes(classes), REACH_ALL) for name, classes in ROLE_CLASSES.items()},
        ORCHESTRATOR: Profile(ORCHESTRATOR, ORCHESTRATOR_OPERATIONS, REACH_ALL),
        TASK_ORCHESTRATOR: Profile(
            TASK_ORCHESTRATOR,
            (of_classes((READ, DELEGATE, ASK, REVIEW, MERGE)) - DEPLOYS) | COORDINATION_WRITES,
            REACH_ALL,
        ),
    }
)
ASSIGNED_ONLY_BY_THE_PLATFORM = frozenset({ORCHESTRATOR, TASK_ORCHESTRATOR})
"""The built-in profiles no person and no `subagent.request` assigns: the hosted orchestrator's (its creation gives it,
ADR-320 section 3) and the orchestrator session's (its task's handling gives it, ADR-1012 section 2)."""

FILE_WRITE_TOOLS = ("Edit", "NotebookEdit", "Write")
"""The agent's own tools that write files (`contracts/common.json#/$defs/device_agent_profile` `withheld_tools`)."""
BRIEF_ORCHESTRATOR_SESSION = "orchestrator_session"
"""The brief of the section "Orchestrator session" of the rules (`device_agent_profile` `brief`, ADR-1012 section 2)."""


@dataclass(frozen=True)
class Applied:
    """What a device applies to a session of a profile beyond its types and reach (rule E-76: the hub decides, runner
    and guest apply it without knowing the profile's name): `withheld_tools`, the agent's own tools the guest neither
    offers nor allows; `brief`, the brief of the rules the guest gives a main session; `children_at_hub`, the runner
    leaves the check of a child profile to the hub, which checks it against the task's ceiling (ADR-1012 section 2)."""

    withheld_tools: tuple[str, ...] = ()
    brief: str | None = None
    children_at_hub: bool = False

    def as_json(self) -> dict[str, Any]:
        """The fields of `device_agent_profile` beyond `agent_profile`, each only when it is set."""
        found: dict[str, Any] = {}
        if self.withheld_tools:
            found["withheld_tools"] = list(self.withheld_tools)
        if self.brief is not None:
            found["brief"] = self.brief
        if self.children_at_hub:
            found["children_at_hub"] = True
        return found


APPLIED: Mapping[str, Applied] = MappingProxyType(
    {TASK_ORCHESTRATOR: Applied(FILE_WRITE_TOOLS, BRIEF_ORCHESTRATOR_SESSION, children_at_hub=True)}
)
"""What a device applies beyond the types, by the built-in profile the hub resolved or computed (ADR-1012 section 2: the
orchestrator session writes no file, gets its brief and starts children with the rights of the task). Only built-in
names are keys: no own profile takes such a name, and nobody assigns these. The name an effective profile carries is
its innermost snapshot's (`store.intersect`), so only the session the hub computed `task_orchestrator` for gets it -
never one of its children."""


def applied(profile: Profile) -> Applied:
    """What a device applies to a session of `profile` beyond its types (`APPLIED`; for a profile that orders reviews
    `children_at_hub` alone: its runner would compare a reviewer with `within` and refuse it; nothing for any other)."""
    found = APPLIED.get(profile.name, Applied())
    return replace(found, children_at_hub=True) if orders_reviews(profile) else found


def analysis(reads: str) -> Profile:
    """The snapshot an analysis task gets at its creation (ADR-097 section 2): the built-in `analysis` with the reach
    `reads` (`all` for an analysis of the organization, `workgroup` for one of the task's workgroup)."""
    return Profile(ANALYSIS, BUILTIN[ANALYSIS].operations, reads)


def from_json(value: Mapping[str, Any] | None) -> Profile | None:
    """The profile of a stored snapshot (None for none)."""
    if value is None:
        return None
    return Profile(str(value["name"]), frozenset(str(item) for item in value["operations"]), str(value["reads"]))


def allows(profile: Profile | None, op_type: str) -> bool:
    """True when a session with `profile` may request `op_type` (no profile: every type, A1)."""
    return profile is None or profile.allows(op_type)


def within(child: Profile, parent: Profile | None) -> bool:
    """True when `child` allows nothing its parent does not (ADR-094 section 1)."""
    if parent is None:
        return True
    return child.operations <= parent.operations and REACHES.index(child.reads) <= REACHES.index(parent.reads)


REVIEWER = "review"
"""The built-in profile of a review subagent; the name is reserved, so no own profile carries it."""
VERDICT = "review.verdict"
STARTS_A_CHILD = "subagent.request"
CHANGES_A_PULL = frozenset({"github.create_pull_request", "github.push", "github.rebase"})
"""The types that open a pull request or change its head."""


def orders_reviews(profile: Profile) -> bool:
    """Whether a session with `profile` may start a reviewer although it may give no verdict itself (ADR-094 section 1,
    amendment of 2027-01-02): it may open or change a pull request, whose two reviews its task has to order."""
    return STARTS_A_CHILD in profile.operations and not CHANGES_A_PULL.isdisjoint(profile.operations)


def may_start(child: Profile, parent: Profile | None) -> bool:
    """Whether a session with `parent` may start a child with the profile `child`: one within its own, or a reviewer of
    its pull requests, who gets no more than `narrowed` leaves."""
    return within(child, parent) or (child.name == REVIEWER and parent is not None and orders_reviews(parent))


def narrowed(own: Profile, above: Profile | None) -> Profile:
    """What a session with the snapshot `own` has below `above`, the effective profile of its parent or its task: the
    types both allow and the narrower reach, under its own name. A reviewer below a profile that orders reviews keeps
    the verdict as well, and nothing else that profile lacks."""
    if above is None:
        return own
    operations = own.operations & above.operations
    if own.name == REVIEWER and orders_reviews(above):
        operations |= own.operations & {VERDICT}
    return Profile(own.name, operations, min(own.reads, above.reads, key=REACHES.index))


def invalid_operations(operations: Iterable[str]) -> list[int]:
    """The indexes of entries that are no known operation type or right, and of a right whose type the list lacks
    (`RIGHT_NEEDS`: `browser.input` without `browser.open`)."""
    items = list(operations)
    return [
        index
        for index, item in enumerate(items)
        if (item not in CLASSES and item not in RIGHTS) or RIGHT_NEEDS.get(item, item) not in items
    ]
