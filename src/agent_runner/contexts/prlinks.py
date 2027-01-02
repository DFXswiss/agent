"""Registration of pull requests at the hub (ADR-072 section 8, ADR-084 section 1; decisions/KOR-33.md).

After a `github.create_pull_request` operation of this device succeeded, the hub learns an opaque relation pull
request -> task: `POST /v1/device/pr-links {session_id, epoch, tag, sealed}` (the hub knows the session's task and
workgroup) with `tag = crypto.context.pr_link_tag(WK_e, repo, number)` under the workgroup's current epoch and the
sealed body `crypto.context.seal_pr_link` under the same `WK_e`, bound to the workgroup, epoch, tag, the session's
task and the origin `device:<session_id>` (04-crypto.md section 4.11a). Repository and number never leave the device
in clear. A pull request the operation found open already (`result.existing`, adopted instead of created) is sealed
with `adopted` true: the task still learns its link, but no reader takes the session for its creator (CI-02); it is
registered `store.ADOPTED_WAIT_S` after the operation at the earliest, so the link of a creating session of the same
task, maybe registered late from another device, reaches the hub first (spec 16 section 18.6); the task has its link
long before, by the involvement row the hub gets at once (`contexts.involvement`). Within that time a
find that another session of this device may have opened becomes the creation it is once that session is excluded
(`operations.creations.settle`, when the other operation ends and first in every round), and its link is sealed as
created; decided later than that, it is registered again. An
operation that found open a pull request its own session created is no adoption: it is settled `done` without a
registration (`store.settle_own_adoptions`), so the creation's link stays sealed as created. Such a
registration is `done` only once the hub's device read (`GET /v1/device/pr-links/{wg}/{epoch}/{tag}`) answers the body
sealed as adopted, or a link another session of the task (or a person) holds - the task has the link, and that body
is not this session's to seal; a hub from before CI-02 has no such route and keeps an older body on a replay, so the
registration stays due with backoff (`adopted_unconfirmed`) until the hub is updated. An older hub refuses the
unknown field (`request_invalid` whose pointers name `/sealed`); the registration is then sent once more without it,
so the link exists ("details unavailable") instead of failing.

Every registration also names `aliases` (contracts/changes/PR-LINK-SAME.md): the tag of the pull request under every
other epoch of the workgroup the device holds a key of (`aliases`, at most `orgs.pull_tags.OTHERS_MAX`), so the hub
marks a link stored under an older epoch and this one as one pull request and counts it once. The involvement rows send
them too (`contexts.involvement`). An older hub refuses the field (`request_invalid` at the body's pointer
`""`); the request is then sent once more without it (`send`).

The operations are read from `runner.operation` (`store.pr_link_work`), not from the single `op_finished` notifier of
RUN-14 (which pings sessions and is only called for answers that came after the MCP call returned `pending`): every
succeeded operation is registered exactly once, also after a restart, a hub outage or an operation that finished in
time. An accepted registration is `done` and keeps its epoch and tag (`runner.context_pr_link`, HOT-53: the outcomes of
`contexts.outcomes` name the link by them); a transport failure, `not_found` (a hub without the endpoint, or one where
an adoption holds the link until the creation's involvement row comes) or `unavailable`/`rate_limited` is retried with
backoff, and so is `id_conflict` to a creation whose row the hub has not taken yet (contracts/changes/
PR-LINK-CREATOR.md); any other refusal is `refused` (log line). The row makes the link due at once
(`contexts.involvement._registered`).
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from agent_runner.contexts import store
from agent_runner.contexts.checkpoint import RETRY_CODES, current_key, retry_delay
from agent_runner.contexts.env import ContextEnv
from agent_runner.contexts.store import PullRequest
from agent_runner.crypto import context as crypto
from agent_runner.crypto.errors import CryptoError
from agent_runner.operations import creations
from agent_runner.orgs import pull_tags
from agent_runner.sync.http import HubRefusal, HubTransportError

TARGET = "/v1/device/pr-links"


async def aliases(env: ContextEnv, wg_id: str, epoch: int, repo: str, number: int) -> list[dict[str, object]]:
    """`aliases` of a registration (contracts/changes/PR-LINK-SAME.md): the tag of the pull request under every other
    epoch of the workgroup this device holds a key of (`agent_runner.orgs.pull_tags.others`), as `contexts.outcomes`
    names a link under every epoch. The hub marks the links of one pull request with the oldest one, so its open list
    counts the pull request once after a rotation of the workgroup key; this device only computes the tags."""
    async with env.sessions.transaction() as conn:
        return await pull_tags.others(conn, env.sessions.storage_key, wg_id, epoch, repo=repo, number=number)


async def send(env: ContextEnv, target: str, body: dict[str, object]) -> None:
    """`POST target` with `body`; once more without `aliases` when an older hub refuses the field, so the registration
    is stored as before: `request_invalid` whose pointers name the body itself (`""`, the pointer a hub gives an unknown
    top-level field, `agent_hub.http.handlers.pointers`) or `/aliases`. Likewise without `pull.id` (GitHub's ID of the
    pull request of a creation or adoption, `contexts.involvement`, ADR-695 addendum of 2026-12-31) when the hub refuses
    `pull` (`/pull`, the pointer of an unknown field of it) or `/pull/id`; a refusal that stays is the row's own."""
    try:
        await env.hub.request("POST", target, body)
    except HubRefusal as refused:
        pull = body.get("pull")
        if isinstance(pull, dict) and "id" in pull and (names(refused, "/pull") or names(refused, "/pull/id")):
            await send(env, target, {**body, "pull": {key: value for key, value in pull.items() if key != "id"}})
            return
        if "aliases" not in body or not (names(refused, "") or names(refused, "/aliases")):
            raise
        await env.hub.request("POST", target, {key: value for key, value in body.items() if key != "aliases"})


def names(refused: HubRefusal, pointer: str) -> bool:
    pointers = refused.detail.get("pointers")
    return refused.code == "request_invalid" and isinstance(pointers, list) and pointer in pointers


async def register(env: ContextEnv, pull: PullRequest) -> str:
    """`done`, `retry` or `refused`."""
    async with env.sessions.transaction() as conn:
        key = await current_key(conn, env.sessions.storage_key, pull.wg_id)
        # read before the link is sent: whatever the hub stores of the row after this, its answer may be older
        early = not pull.adopted and await store.involvement_open(conn, pull.operation_id)
    if key is None:
        return await _retry(env, pull, "key_missing")
    epoch, workgroup_key = key
    try:
        others = await aliases(env, pull.wg_id, epoch, pull.repo, pull.number)
        tag = crypto.pr_link_tag(crypto.pr_link_key(workgroup_key), pull.repo, pull.number)
        sealed = crypto.seal_pr_link(
            crypto.pr_link_body_key(workgroup_key),
            wg_id=pull.wg_id,
            epoch=epoch,
            tag=tag,
            task_id=pull.task_id,
            origin=f"device:{pull.session_id}",
            repo=pull.repo,
            number=pull.number,
            adopted=pull.adopted,
        )
    except CryptoError:
        return await _state(env, pull, "refused", "pr_link_refused code=params_invalid")
    body: dict[str, object] = {"session_id": pull.session_id, "epoch": epoch, "tag": tag}
    if others:
        body["aliases"] = others
    why: str | None = None
    try:
        await _post(env, body, sealed)
    except HubTransportError as failed:
        why = failed.describe()
    except HubRefusal as refused:
        # an adoption of another task may hold the link until the hub has this creation's row, which takes it over
        # (contracts/changes/PR-LINK-CREATOR.md): a conflict before that is not the hub's last word
        if refused.code not in RETRY_CODES and not (early and refused.code == "id_conflict"):
            return await _state(env, pull, "refused", f"pr_link_refused code={refused.code}")
        why = f"code={refused.code}"
    if why is None and pull.adopted and not await _stored_adopted(env, pull, epoch, tag, workgroup_key):
        why = "adopted_unconfirmed"
    if why is not None:
        return await _retry(env, pull, why)
    return await _state(env, pull, "done", "pr_link_registered", link=(epoch, tag))


async def _stored_adopted(env: ContextEnv, pull: PullRequest, epoch: int, tag: str, workgroup_key: bytes) -> bool:
    """Whether the hub's link is settled for an adopted pull request (`GET /v1/device/pr-links/{wg}/{epoch}/{tag}`,
    CI-02): a link another session of the task (or a person) holds is settled - the task has the link and the body is
    not this session's to seal; a link of this session is settled once its body opens as adopted. A hub from before
    CI-02 has no such route (404) and keeps an older body on a replay, so the registration stays due."""
    try:
        row = await env.hub.request("GET", f"{TARGET}/{pull.wg_id}/{epoch}/{tag}")
    except (HubRefusal, HubTransportError):
        return False
    if row.get("session_id") != pull.session_id:
        return True
    try:
        _repo, _number, adopted = crypto.open_pr_link_body(
            crypto.pr_link_body_key(workgroup_key),
            crypto.pr_link_key(workgroup_key),
            wg_id=pull.wg_id,
            epoch=epoch,
            tag=tag,
            task_id=pull.task_id,
            origin=f"device:{pull.session_id}",
            sealed=row.get("sealed"),
        )
    except CryptoError:
        return False
    return adopted


async def _post(env: ContextEnv, body: dict[str, object], sealed: str) -> None:
    """The registration with its sealed body; once more without it when an older hub refuses the field (and without
    `aliases` when it refuses those, `send`)."""
    try:
        await send(env, TARGET, {**body, "sealed": sealed})
    except HubRefusal as refused:
        if not names(refused, "/sealed"):
            raise
        await send(env, TARGET, body)


async def _state(
    env: ContextEnv, pull: PullRequest, state: str, line: str, *, link: tuple[int, str] | None = None
) -> str:
    async with env.sessions.transaction() as conn:
        again = await _decided(conn, pull)
        await store.pr_link_state(conn, pull.operation_id, "pending" if again else state, link=link)
    if again:
        env.wake.set()
    env.line(f"{line} operation_id={pull.operation_id}")
    return state


async def _retry(env: ContextEnv, pull: PullRequest, why: str) -> str:
    """Due again after the backoff; at once as the creation it is where it was decided meanwhile (`_decided`): the
    backoff of an adoption nobody asks for any more never delays it."""
    next_at = env.now() + timedelta(seconds=retry_delay(pull.attempts))
    async with env.sessions.transaction() as conn:
        again = await _decided(conn, pull)
        await store.pr_link_state(conn, pull.operation_id, "pending", next_at=None if again else next_at)
    if again:
        env.wake.set()
    env.line(f"pr_link_retry operation_id={pull.operation_id} {why}")
    return "retry"


async def _decided(conn: Any, pull: PullRequest) -> bool:
    """Whether the adoption this registration sent was decided to be the session's creation while it was on its way
    (`operations.creations`): whatever the hub answered, it is due again, sealed as created."""
    return pull.adopted and not await store.still_adopted(conn, pull.operation_id)


async def round(env: ContextEnv) -> int:
    async with env.sessions.transaction() as conn:
        decided = await creations.settle(conn)
        settled = await store.settle_own_adoptions(conn)
        work = await store.pr_link_work(conn, env.now())
    if decided:
        env.involved.set()  # this round tells the links, the other one who took part
        env.line(f"pr_link_creations_decided count={decided}")
    if settled:
        env.line(f"pr_link_own_adoptions_settled count={settled}")
    for pull in work:
        await register(env, pull)
    if work:
        env.wake.set()  # more may be due than one round takes; what failed waits for its own time, so this ends
    return len(work)
