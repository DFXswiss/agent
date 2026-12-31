"""The review facts of a merged pull request and the instruction of a merge obligation (ADR-1153; 03-api.md section
6.1 `POST /v1/device/pr-outcomes`, `agent_hub.tasks.obligations`).

A merge never waives Review 2 or its fixes. The hub decides whether a merge of a task's pull request left an
obligation, which facts are read and who is instructed (E-76: this device measures and carries out the hub's order):

- **Facts** (`facts_of`, `item_fields`): every merged item of a report carries `reviews` - the A38 review facts at the
  merged head the device read where the hub's newest answer asked for them (`read_reviews`), else `unread`; a merged
  item is never reported without them, so the hub never takes a fact that was not read for clean reviews. The facts
  are read as every merge reads them (`agent_runner.github.review_rule`): the pull request's head and base, the rule of
  its base in the approval policy, then Review 1 and Review 2 of that head - two words, never a comment. A base whose
  rule asks no A38 reviews is reported as it is (both words `none`); the hub decides what that means. The head, the
  base and its rule are read once per merged head (`merged_of`, `Kept.merged`; a policy that did not load is read
  again): a repeated `read_reviews` reads only Review 1 and Review 2 again, which the hub asks for while an obligation
  waits for them. The repository's rule is read once per round and identity for all merged pull requests of the round
  (`Kept.rules`). For a link whose outcome the hub covers (ADR-2032), the head and base are those the hub named
  (`agent_runner.github.watch.covered_pull`), and for any other merged pull request the hub keeps current those of its
  answer (`outcomes._merged_pull`), so its pull request is not read at GitHub; with the review records
  deciding, the two words come from the hub as well, and only the rule of the base is read at GitHub, at most once per
  round and identity.
- **Instruction** (`instruct`): while the hub answers `instruct` with a session (`session_id`), the device hands that
  session the platform's instruction (`text`, sender line `speaker.PLATFORM_OBLIGATION`) as a notice of the platform
  (`notify`, the former branch keeper's way: a suspended session is resumed, a person's waiting prompt goes first), with
  a stable prompt ID per obligation (`prompt_id`), and names the obligation `instructed` in its next report. A session
  that cannot take it now gets it in a later round, while the hub still orders it.
- **Core pull requests** (`remember_core`, `item_fields`): the hub keeps the pull requests of the core repositories
  itself (ADR-1137) and opens an obligation from its own state of them too. Its answer names the core repositories
  (`core_repos`), every answer the whole list of the device's organizations, so the newest one is kept; a merged pull
  request of one of them is named in the clear (`pull`, as the involvement of ADR-1137 section 6 does), so the hub
  attaches the link to that obligation and one merge has one obligation. The pull request
  of any other repository never leaves the device.

What the device keeps is the hub's newest answer per pull request and the facts it read, in memory (`kept`): after a
restart its first report carries `unread` facts and the hub asks again for what it still needs.

**Review records** (docs/platform/pull-request-records.md, switch `records_decide`): `read` hands the hub's review
facts of a head (`review_records.read` with the runner's context) to `facts_of`, so while the hub answers that the
review records decide for the repository the two words are the hub's count of the records of the merged head
(`review_rule.from_records`) and no comment is read; a read of the hub that failed is `unread`. The instruction then
asks for `review.verdict` at the merged head instead of review comments (`TEXT_RECORDS`, `Kept.recorded`).
"""

from __future__ import annotations

import asyncio
import hashlib
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field, replace
from typing import Any

from agent_runner.billing import pause as credit
from agent_runner.credentials import acting
from agent_runner.crypto.ids import uuid7
from agent_runner.errors import RunnerError
from agent_runner.github import approval_policy, ops, review_records, review_rule
from agent_runner.github.client import GitHubClient
from agent_runner.guestlink.errors import GuestError
from agent_runner.prompts import queue, speaker
from agent_runner.prompts.deliver import HOLD_S
from agent_runner.prompts.resume import vm_running
from agent_runner.prompts.wake import wake_aside
from agent_runner.sessions import records
from agent_runner.sessions.env import SessionEnv

LINE = speaker.check(speaker.PLATFORM_OBLIGATION)
CAUSE = "branch"
"""The cause of the instruction's stored platform prompt (`acting.continue_turn`): a notice about the task's branches,
as the conflict watch's."""
ACTIVE = frozenset({"idle", "suspended"})
"""The states in which a session takes the instruction (resumed when suspended); in a turn it waits for a later
round."""
UNREAD = review_rule.report(review_rule.UNREAD_FACTS)
"""The facts of a merged item the device has not read (module docstring, "Facts")."""
EXEMPT = {"review1": review_rule.NONE, "review2": review_rule.NONE}
"""The facts of a merge into a base whose rule asks no A38 reviews."""
TEXT = (
    "A merge never waives Review 2 or its fixes (ADR-1153). Pull request {repo}#{number} of this task was merged at"
    " head {head} into {base} without complete and clean A38 reviews of that head (Review 1: {review1}, Review 2:"
    " {review2}). Run the missing review(s) at exactly the merged head {head} and post them as A38 review comments on"
    " the merged pull request #{number}; fix every defect Review 2 names in a follow-up pull request of this task into"
    " {base}. This task is not done until the reviews are posted and every fix is merged."
)
TEXT_RECORDS = (
    "A merge never waives Review 2 or its fixes (ADR-1153). Pull request {repo}#{number} of this task was merged at"
    " head {head} into {base} without complete and clean review records of that head (Review 1: {review1}, Review 2:"
    " {review2}). Run the missing review(s) at exactly the merged head {head} and give each with review.verdict for"
    " the merged pull request #{number}; fix every defect Review 2 names in a follow-up pull request of this task into"
    " {base}. This task is not done until the review records are given and every fix is merged."
)
"""The instruction while the review records decide for the repository (module docstring, "Review records")."""


@dataclass
class Owed:
    """The hub's newest answer about one pull request (`answer` of the report): its obligation, the session to
    instruct and whether the facts are to be read; and the merged head and base the facts were read at."""

    id: str | None = None
    state: str | None = None
    instruct: bool = False
    instructed: bool = False
    """The instruction reached the session; the next report names it (`instructed`)."""
    session: str | None = None
    read: bool = False
    """The hub asked for the facts of the pull request (`read_reviews`)."""
    head: str = ""
    base: str = ""
    fallback: str | None = None
    """The model a Review 2 may name for a link whose task fell back, as the hub's answer names it
    (`review2_fallback`, ADR-1882 amendment of 2026-12-23); the device decides nothing of it."""


@dataclass
class Kept:
    """What this daemon keeps per pull request (by its operation ID): `owed` from the hub's answers, `facts` read;
    and the core repositories the hub named in its newest answer (`core`)."""

    owed: dict[str, Owed] = field(default_factory=dict)
    facts: dict[str, dict[str, str]] = field(default_factory=dict)
    core: frozenset[str] = frozenset()
    recorded: set[str] = field(default_factory=set)
    """The pull requests (by operation ID) whose facts the hub's review records gave (module docstring, "Review
    records"): their instruction asks for `review.verdict`."""
    merged: dict[str, Merged] = field(default_factory=dict)
    """The merged head and base of each pull request (by operation ID) and the rule of that base, read once per merged
    head (module docstring, "Facts", `merged_of`)."""
    rules: dict[tuple[str, str], Any] = field(default_factory=dict)
    """The repositories' rules this round read, by repository and identity (`review_rule.requirement`): read once per
    round for all its merged pull requests, and again in the next round (`new_round`)."""


@dataclass(frozen=True)
class Merged:
    """The merged head and base of a pull request and the rule of its base (`review_rule.requirement`): `need` None for
    a base whose rule asks no A38 reviews; `loaded` False for a policy that did not load, which is read again."""

    head: str
    base: str
    need: review_rule.Requirement | None
    loaded: bool = True


ATTRIBUTE = "merge_obligations"


def kept(env: Any) -> Kept:
    found = getattr(env, ATTRIBUTE, None)
    if isinstance(found, Kept):
        return found
    made = Kept()
    setattr(env, ATTRIBUTE, made)
    return made


def new_round(env: Any) -> None:
    """Forget the repositories' rules of the round before (`Kept.rules`)."""
    kept(env).rules.clear()


def wanted(env: Any, operation_id: str) -> bool:
    """Whether the hub's newest answer asked for the facts of the pull request (module docstring, "Facts")."""
    owed = kept(env).owed.get(operation_id)
    return owed is not None and owed.read


def merged_known(env: Any, operation_id: str) -> bool:
    """Whether the merged head, the base and its rule are kept already (`Kept.merged`), so they are read nowhere."""
    merged = kept(env).merged.get(operation_id)
    return merged is not None and merged.loaded


def remember_core(env: Any, answer: Any) -> None:
    """The core repositories the hub's answer names (module docstring, "Core pull requests"); none named is none."""
    found = answer.get("core_repos") if isinstance(answer, dict) else None
    names = found if isinstance(found, list) else []
    kept(env).core = frozenset(str(name).lower() for name in names if isinstance(name, str))


async def read(
    env: Any, operation_id: str, client: GitHubClient, repo: str, number: int, *, pulled: tuple[str, str] | None = None
) -> None:
    """Read the facts of a merged pull request (`facts_at`) and keep them with its head and base for the report. The
    head, base and rule of the base are read once per merged head (`merged_of`, `Kept.merged`); `pulled`, the merged
    head and base the hub named (ADR-2032), stands in for GitHub's pull request."""
    found = kept(env)
    owed = found.owed.setdefault(operation_id, Owed())
    context = getattr(getattr(env, "sessions", None), "context", None)
    decided: list[bool] = []

    async def reviews(name: str, head: str, number: int) -> review_records.Reviews:
        answer = await review_records.read(context, name, head, number)
        decided.append(answer.records)
        return answer

    named: dict[str, Any] = {} if context is None else {"reviews": reviews}  # no runner context: the comments
    merged = found.merged.get(operation_id)
    if merged is None or not merged.loaded or (pulled is not None and pulled[0] != merged.head):
        merged = await merged_of(client, repo, number, pulled, rules=found.rules)
        found.merged[operation_id] = merged
    facts = await facts_at(client, repo, number, merged, fallback=owed.fallback, **named)
    owed.head, owed.base, owed.read = merged.head, merged.base, False
    found.facts[operation_id] = facts
    if any(decided):
        found.recorded.add(operation_id)
    else:
        found.recorded.discard(operation_id)


async def facts_of(
    client: GitHubClient,
    repo: str,
    number: int,
    *,
    fallback: str | None = None,
    reviews: review_rule.ReviewFacts | None = None,
) -> tuple[dict[str, str], str, str]:
    """The review facts at the merged head of a pull request (module docstring, "Facts"), with that head and base:
    `none` for a base whose rule asks no A38 reviews, `unread` for a policy that does not load. `fallback`: the model
    the hub's answer names for a link whose task fell back (`Owed.fallback`), which a Review 2 may name as well.
    `reviews`: the hub's review facts of a head (module docstring, "Review records"); None: the comments."""
    merged = await merged_of(client, repo, number)
    return await facts_at(client, repo, number, merged, fallback=fallback, reviews=reviews), merged.head, merged.base


async def merged_of(
    client: GitHubClient,
    repo: str,
    number: int,
    pulled: tuple[str, str] | None = None,
    *,
    rules: dict[tuple[str, str], Any] | None = None,
) -> Merged:
    """The merged head and base of a pull request - GitHub's pull request, or `pulled`, what the hub named of it - and
    the rule of that base (`review_rule.requirement`; module docstring, "Facts"), taken from `rules` where the round
    read it already (`Kept.rules`)."""
    if pulled is None:
        data = ops.obj((await client.request("GET", f"/repos/{repo}/pulls/{number}")).data)
        head = ops.text(ops.obj(data.get("head")).get("sha"), ops.SHA_RE)
        base = str(ops.obj(data.get("base")).get("ref"))
    else:
        head, base = pulled
    try:
        need = await review_rule.requirement(client, repo, base, rules=rules)
    except approval_policy.PolicyInvalid:
        return Merged(head, base, None, loaded=False)
    return Merged(head, base, need)


async def facts_at(
    client: GitHubClient,
    repo: str,
    number: int,
    merged: Merged,
    *,
    fallback: str | None = None,
    reviews: review_rule.ReviewFacts | None = None,
) -> dict[str, str]:
    """The review facts at the merged head `merged` (`facts_of`): `unread` for a policy that did not load, `none` for a
    base whose rule asks no A38 reviews, else Review 1 and Review 2 of that head."""
    need = merged.need
    if not merged.loaded:
        return dict(UNREAD)
    if need is None:
        return dict(EXEMPT)
    if fallback is not None and need.model is not None:
        need = replace(need, fallback=fallback)
    named: dict[str, Any] = {} if reviews is None else {"reviews": reviews}
    found = await review_rule.facts(client, repo, number, merged.head, need, **named)
    return review_rule.report(found)


def remember(env: Any, operation_id: str, answer: Any) -> None:
    """What the hub's answer names for a pull request: its obligation (none: it owes nothing), the session to instruct
    and whether its facts are to be read."""
    found = answer.get("obligation") if isinstance(answer, dict) else None
    read_facts = isinstance(answer, dict) and answer.get("read_reviews") is True
    named = answer.get("review2_fallback") if isinstance(answer, dict) else None
    fallback = named if isinstance(named, str) and approval_policy.MODEL_RE.fullmatch(named) else None
    previous = kept(env).owed.get(operation_id) or Owed()
    if not isinstance(found, dict):
        kept(env).owed[operation_id] = Owed(read=read_facts, head=previous.head, base=previous.base, fallback=fallback)
        return
    ident = str(found.get("id"))
    session = found.get("session_id")
    ordered = found.get("instruct") is True
    # handed before and the hub has not recorded it yet: named again, never handed twice
    handed = previous.instructed and previous.id == ident and ordered
    kept(env).owed[operation_id] = Owed(
        id=ident,
        state=str(found.get("state")),
        instruct=ordered and not handed,
        instructed=handed,
        session=session if isinstance(session, str) else None,
        read=read_facts,
        head=previous.head,
        base=previous.base,
        fallback=fallback,
    )


def item_fields(env: Any, operation_id: str, repo: str, number: int) -> dict[str, Any]:
    """What a merged item carries of the obligation of its pull request: the facts read, else `unread` (`reviews`,
    module docstring, "Facts"), for a core repository the pull request in the clear (`pull`, "Core pull requests") and
    the obligation whose instruction reached the session (`instructed`)."""
    found: dict[str, Any] = {"reviews": dict(kept(env).facts.get(operation_id) or UNREAD)}
    if repo.lower() in kept(env).core:
        found["pull"] = {"repo": repo, "number": number}
    owed = kept(env).owed.get(operation_id)
    if owed is not None and owed.instructed and owed.id is not None:
        found["instructed"] = owed.id
    return found


def text(repo: str, number: int, owed: Owed, facts: dict[str, str] | None, *, records: bool = False) -> str:
    """The instruction (module docstring, "Instruction"): repository data on one line each (`speaker.inline`);
    `records`: the review records gave the facts (module docstring, "Review records")."""
    words = facts or {"review1": "unknown", "review2": "unknown"}
    return (TEXT_RECORDS if records else TEXT).format(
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


async def instruct(env: Any, deliverer_of: Callable[[], Any], pulls: Sequence[Any]) -> int:
    """Hand the instruction of every obligation the hub orders to the session it names (module docstring); the number
    handed. `deliverer_of` gives the daemon's deliverer (None while the device is not enrolled), asked only when an
    instruction is ordered."""
    handed = 0
    for pull in pulls:
        owed = kept(env).owed.get(pull.operation_id)
        if owed is None or not owed.instruct or owed.id is None or owed.session is None:
            continue
        deliverer = deliverer_of()
        if deliverer is None:
            continue
        records = pull.operation_id in kept(env).recorded
        body = text(pull.repo, pull.number, owed, kept(env).facts.get(pull.operation_id), records=records)
        if await notify(deliverer, owed.session, prompt_id(owed.id), body):
            owed.instruct, owed.instructed = False, True
            handed += 1
            env.line(f"obligation_instructed operation_id={pull.operation_id} session_id={owed.session}")
    return handed


# -- handing the instruction over ------------------------------------------------------------------------------------


async def _waits(deliverer: Any, session_id: str) -> bool:
    """A prompt of a person comes first: one waits for the session - wanted by the deliverer, routed to it, or stored
    for its task and not routed yet (its routing follows within `HOLD_S`) -, or the session is no longer live on this
    device in `ACTIVE`."""
    env: SessionEnv = deliverer.env
    if session_id in deliverer.wanted:
        return True
    async with env.transaction() as conn:
        session = await records.get(conn, session_id)
        rows = await queue.open_rows(conn, session_id)
        coming = session is not None and await queue.unrouted_recent(conn, session.task_id, HOLD_S)
    return session is None or session.state not in ACTIVE or bool(rows) or coming


async def _vm(deliverer: Any, session_id: str) -> Any:
    """The running VM of the session when the instruction may be handed over now - resumed for it when it was
    suspended, and `notify` hands a session it resumed nothing before it is `idle` (`prompts.wake.wake_aside`) -, else
    None: a session not `idle` or `suspended`, one a credit or model pause holds, one whose refused
    turn the platform still continues (`queue.continuation_due`), or a person's waiting prompt (the delivery resumes
    the session for it and hands it over first; the instruction follows in a later round)."""
    env: SessionEnv = deliverer.env
    async with env.transaction() as conn:
        session = await records.get(conn, session_id)
        refused = await queue.continuation_due(conn, session_id)
    if session is None or session.state not in ACTIVE or refused or credit.deferred(env, session):
        return None
    if await _waits(deliverer, session_id):
        return None
    # the resume (a VM start) runs without the session's lock: an instruction never waits for it
    if session.state == "suspended" and not await wake_aside(deliverer, session):
        return None
    async with env.transaction() as conn:
        current = await records.get(conn, session_id)
    return None if current is None else await vm_running(env, current)


async def notify(deliverer: Any, session_id: str, notice_id: str, body: str) -> bool:
    """Hand the instruction to the session (module docstring, "Instruction") with the sender line `LINE`, stored with
    the person of the session's last turn (`acting.continue_turn`, cause `CAUSE`), under the deliverer's lock of the
    session only while nobody waits for it - never waiting for the lock -; False when it must wait for a later round.
    This was the branch keeper's way of handing a notice (`keeper.notify`), which left the runner with ADR-1316 P9a."""
    env: SessionEnv = deliverer.env
    row = await _vm(deliverer, session_id)
    if row is None:
        return False
    lock: asyncio.Lock = deliverer.lock(session_id)
    if lock.locked() or await _waits(deliverer, session_id):
        return False
    # checked again with no await before the acquire: a delivery that took or queued for the lock meanwhile comes first
    if lock.locked() or session_id in deliverer.wanted:
        return False
    try:
        async with lock:
            if await _waits(deliverer, session_id):
                return False
            async with env.transaction() as conn:
                await acting.continue_turn(env.context, conn, session_id=session_id, prompt_id=notice_id, cause=CAUSE)
            async with await env.client(row) as guest:
                await speaker.register(
                    env, guest, vm_id=row.id, session_id=session_id, prompt_id=notice_id, text=body, line=LINE
                )
    except (GuestError, RunnerError) as exc:
        env.log(f"runner.contexts obligation_notice_failed session_id={session_id} code={exc.code}")
        return False
    return True
