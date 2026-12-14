"""The review facts of a merged pull request and the instruction of a merge obligation (ADR-1153; 03-api.md section
6.1 `POST /v1/device/pr-outcomes`, `agent_hub.tasks.obligations`).

A merge never waives Review 2 or its fixes. The hub decides whether a merge of a task's pull request left an obligation
(E-76: this device measures and carries out); the device reads what the hub needs and hands over what the hub orders:

- **Facts** (`facts_of`): for a merged pull request of the work (`outcomes.WORK`) the A38 review facts at its merged
  head, read as every merge reads them (`agent_runner.github.review_rule`: the pull request's head and base, whether
  its base asks for the reviews, then Review 1 and Review 2 of that head) - two words, never a comment. A base without
  the rule gives no facts, and none is reported. They are read when the device has no answer of the hub for the pull
  request yet in this run of the daemon, and again each round while the hub answers its obligation is not `met`
  (`Kept`); a pull request without an obligation, or a met one, is not read again.
- **Instruction** (`instruct`): while the hub answers `instruct`, the device hands the task's newest main session on
  this device the platform's instruction (`text`, sender line `speaker.PLATFORM_OBLIGATION`) through the branch
  keeper's way of handing a notice (`keeper.notify`: a suspended session is resumed, a person's waiting prompt goes
  first), with a stable prompt ID per obligation (`prompt_id`), and names the obligation `instructed` in its next
  report. A session that cannot take it now gets it in a later round.
- **Core pull requests** (`remember_core`, `item_fields`): the hub keeps the pull requests of the core repositories
  itself (ADR-1137) and opens an obligation from its own state of them too. Its answer names the core repositories
  (`core_repos`); with the facts of a merged pull request of one of them the device names the pull request in the
  clear (`pull`, as the involvement of ADR-1137 section 6 does), so the hub attaches the link to that obligation and
  one merge has one obligation. Facts are read only after the hub answered a report of this daemon, so the device knows
  the list before it reports facts; the pull request of any other repository never leaves the device.

What the device keeps is the hub's newest answer per pull request, in memory (`kept`): after a restart the facts are
read once more and the hub answers again.
"""

from __future__ import annotations

import hashlib
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import Any

from agent_runner.crypto.ids import uuid7
from agent_runner.github import approval_policy, keeper, ops, review_rule
from agent_runner.github.client import GitHubClient
from agent_runner.prompts import speaker

LINE = speaker.check(speaker.PLATFORM_OBLIGATION)
OPEN = ("review", "fix")
TEXT = (
    "A merge never waives Review 2 or its fixes (ADR-1153). Pull request {repo}#{number} of this task was merged at"
    " head {head} into {base} without complete and clean A38 reviews of that head (Review 1: {review1}, Review 2:"
    " {review2}). Run the missing review(s) at exactly the merged head {head} and post them as A38 review comments on"
    " the merged pull request #{number}; fix every defect Review 2 names in a follow-up pull request of this task into"
    " {base}. This task is not done until the reviews are posted and every fix is merged."
)


@dataclass
class Owed:
    """The hub's newest answer about the obligation of one pull request (`answer` of the report), and the merged head
    and base the facts were read at."""

    id: str | None = None
    state: str | None = None
    instruct: bool = False
    instructed: bool = False
    """The instruction reached the session; the next report names it (`instructed`)."""
    head: str = ""
    base: str = ""
    answered: bool = False
    """The hub answered about this pull request in this run of the daemon."""


@dataclass
class Kept:
    """What this daemon keeps per pull request (by its operation ID): `owed` from the hub's answers, `facts` read;
    and the core repositories the hub named in its newest answer (`core`, None before the first answer)."""

    owed: dict[str, Owed] = field(default_factory=dict)
    facts: dict[str, dict[str, str]] = field(default_factory=dict)
    core: frozenset[str] | None = None
    read: set[str] = field(default_factory=set)
    """The pull requests whose facts this daemon read at least once."""


ATTRIBUTE = "merge_obligations"


def kept(env: Any) -> Kept:
    found = getattr(env, ATTRIBUTE, None)
    if isinstance(found, Kept):
        return found
    made = Kept()
    setattr(env, ATTRIBUTE, made)
    return made


def wanted(env: Any, operation_id: str) -> bool:
    """Whether the facts of a merged pull request are read this round (module docstring, "Facts"): only once the hub
    answered a report of this daemon and so named its core repositories ("Core pull requests")."""
    if kept(env).core is None:
        return False
    if operation_id not in kept(env).read:
        return True  # the hub's answers so far knew no facts of it
    owed = kept(env).owed.get(operation_id)
    return owed is None or not owed.answered or owed.state in OPEN


def remember_core(env: Any, answer: Any) -> None:
    """The core repositories the hub's answer names (module docstring, "Core pull requests"); none named is none."""
    found = answer.get("core_repos") if isinstance(answer, dict) else None
    names = found if isinstance(found, list) else []
    kept(env).core = frozenset(str(name).lower() for name in names if isinstance(name, str))


async def read(env: Any, operation_id: str, client: GitHubClient, repo: str, number: int) -> None:
    """Read the facts of a merged pull request (`facts_of`) and keep them with its head and base for the report."""
    facts, head, base = await facts_of(client, repo, number)
    found = kept(env)
    found.read.add(operation_id)
    owed = found.owed.setdefault(operation_id, Owed())
    owed.head, owed.base = head, base
    if facts is None:
        found.facts.pop(operation_id, None)
    else:
        found.facts[operation_id] = facts


async def facts_of(client: GitHubClient, repo: str, number: int) -> tuple[dict[str, str] | None, str, str]:
    """The review facts at the merged head of a pull request (module docstring), with that head and base; no facts for
    a base without the rule. A policy that does not load is `unread` facts (the hub keeps the obligation it has)."""
    data = ops.obj((await client.request("GET", f"/repos/{repo}/pulls/{number}")).data)
    head = ops.text(ops.obj(data.get("head")).get("sha"), ops.SHA_RE)
    base = str(ops.obj(data.get("base")).get("ref"))
    try:
        need = await review_rule.requirement(client, repo, base)
    except approval_policy.PolicyInvalid:
        return review_rule.report(review_rule.UNREAD_FACTS), head, base
    if need is None:
        return None, head, base
    return review_rule.report(await review_rule.facts(client, repo, number, head, need)), head, base


def remember(env: Any, operation_id: str, answer: Any) -> None:
    """The obligation the hub's answer names for a pull request (none: the pull request owes nothing)."""
    found = answer.get("obligation") if isinstance(answer, dict) else None
    previous = kept(env).owed.get(operation_id) or Owed()
    if not isinstance(found, dict):
        kept(env).owed[operation_id] = Owed(head=previous.head, base=previous.base, answered=True)
        return
    ident = str(found.get("id"))
    ordered = found.get("instruct") is True
    # handed before and the hub has not recorded it yet: named again, never handed twice
    handed = previous.instructed and previous.id == ident and ordered
    kept(env).owed[operation_id] = Owed(
        ident, str(found.get("state")), ordered and not handed, handed, previous.head, previous.base, True
    )


def item_fields(env: Any, operation_id: str, repo: str, number: int) -> dict[str, Any]:
    """What a report item carries of the obligation of its pull request: the facts read this round (`reviews`), for a
    core repository the pull request in the clear (`pull`, "Core pull requests") and the obligation whose instruction
    reached the session (`instructed`)."""
    found: dict[str, Any] = {}
    facts = kept(env).facts.get(operation_id)
    if facts is not None:
        found["reviews"] = facts
        if repo.lower() in (kept(env).core or ()):
            found["pull"] = {"repo": repo, "number": number}
    owed = kept(env).owed.get(operation_id)
    if owed is not None and owed.instructed and owed.id is not None:
        found["instructed"] = owed.id
    return found


def text(repo: str, number: int, owed: Owed, facts: dict[str, str] | None) -> str:
    """The instruction (module docstring, "Instruction"): repository data on one line each (`speaker.inline`)."""
    words = facts or {"review1": "unknown", "review2": "unknown"}
    return TEXT.format(
        repo=speaker.inline(repo),
        number=number,
        head=owed.head or "unknown",
        base=speaker.inline(owed.base or "the base branch"),
        review1=words["review1"],
        review2=words["review2"],
    )


def prompt_id(obligation_id: str) -> str:
    """The stable prompt ID of the instruction of one obligation: the time of the obligation's own ID (a UUIDv7 of the
    hub), the rest from its digest."""
    seed = hashlib.sha256(f"obligation:{obligation_id}".encode()).digest()
    return uuid7(int(obligation_id.replace("-", "")[:12], 16), seed[:10])


async def main_session(env: Any, task_id: str) -> str | None:
    """The task's newest main session on this device, None without one."""
    async with env.sessions.transaction() as conn:
        cur = await conn.execute(
            "SELECT id::text FROM runner.session WHERE task_id = %s AND depth = 0 ORDER BY created_at DESC, id DESC"
            " LIMIT 1",
            (task_id,),
        )
        row = await cur.fetchone()
    return None if row is None else str(row[0])


async def instruct(env: Any, deliverer_of: Callable[[], Any], pulls: Sequence[Any]) -> int:
    """Hand the instruction of every obligation the hub orders to its task's main session (module docstring); the
    number handed. `deliverer_of` gives the daemon's deliverer (None while the device is not enrolled), asked only
    when an instruction is ordered."""
    handed = 0
    for pull in pulls:
        owed = kept(env).owed.get(pull.operation_id)
        if owed is None or not owed.instruct or owed.id is None:
            continue
        deliverer = deliverer_of()
        if deliverer is None:
            continue
        session = await main_session(env, pull.task_id)
        if session is None:
            continue
        body = text(pull.repo, pull.number, owed, kept(env).facts.get(pull.operation_id))
        if await keeper.notify(deliverer, session, prompt_id(owed.id), body, line=LINE):
            owed.instruct, owed.instructed = False, True
            handed += 1
            env.line(f"obligation_instructed operation_id={pull.operation_id} session_id={session}")
    return handed
