"""Journal kind `usage` -> outbox `usage` delta (05-runner.md section 10.4, 03-api.md sections 6.1 and 7.2; ADR-010,
ADR-025).

The guest model gateway writes one `usage` record per model request (tokens from the stream, OpenRouter's
`usage.cost` and `provider`, the catalog context window of the model). For a session this device runs on that VM the
handler turns it into the body of an outbox item `usage` and merges it into the session's pending item in the journal
page's transaction (`model.merge`: one item per session and 10 s, totals unchanged; KOR-35):

- `delta`: one request and the token counts of the record; `cost_micro_usd` by the cost basis of the session's access
  kind (the recorded `model_access` of the local session):
  * `platform`: OpenRouter's `usage.cost` (`cost_basis: provider`); a response without cost (refused or failed
    request) costs 0;
  * `api_key`: catalog list price of the record's model times its tokens (`list_price`), priced per request, so a
    model's higher price of long requests holds for exactly those;
  * `subscription`: the same list price as an equivalent (`subscription_equivalent`), alike for every agent program;
  Claude Code's own cost figures are never used (they price unknown models as Opus, Spike C).
- `context_used_tokens` = `input + cache_read + cache_write` of the latest request and `context_window_tokens` =
  the catalog window the gateway used. A request that carried no context (a refusal before the upstream, a failed
  request: no input tokens or no window) keeps the last figures of the session, so the context fill does not drop
  to 0 because a request was refused. The last figures are kept per daemon in memory (`ContextMemory`, one small entry
  per session of the daemon's lifetime; updated before the page commits, so a rolled-back page can leave a figure
  that the replayed page writes again).
- `last_provider`: the record's `provider` (OpenRouter only).
- Billing (KOR-31, ADR-062, AUD-04 W10), only towards a hub whose device state has `billing.api`: `model` (the
  record's model), `access_origin` (`platform`, `operator` or `own`, `agent_runner.billing.state.origin`) and `at` (the
  record's time) - the hub charges `platform` and `operator`. An older hub refuses unknown fields, so they are left
  out there.
- `triggered_by` (ADR-083 section 2), only towards a hub whose device state has the section `prompt_queue`: the person
  whose instruction the request follows from, `credentials.acting.stamp` when the record is handled (a main session:
  the acting user of its turn; a child: the acting user of its `subagent.request`); null when unknown.
- `subscription_id` (ADR-103), only towards a hub whose device state has `subscriptions.api >= 2`: the
  subscription record that served the request (`model.served.of_request`): the one the guest's record names, for an
  older guest the only one the session ever held, except in the relay form - never the one the session runs on when the
  record is handled -, else null; `subscription_unknown: true` beside a null where a subscription may have served it,
  only towards a hub with `subscriptions.usage_unknown`.
- `parts`, only towards a hub with `subscriptions.usage_parts`: the requests a merged item adds up, each with its time
  and delta (`model.merge`), where the hub charges by the use of the subscription (`_judged_each`).
- `cache`, only towards a hub with `subscriptions.usage_cache`: the prompt cache measurement of the requests (guest
  change `CACHE-LIFETIME`, `cache_row`). A record that carries `gap` and `cache_ttl` - a request the provider accepted,
  of a guest with the change - becomes one row `{gap, subscription_changed, cache_ttl, requests: 1, cache_read_tokens,
  cache_write_tokens, cache_write_5m_tokens, cache_write_1h_tokens}`: `subscription_changed` null where the guest does
  not say it, the writes of a lifetime 0 where the provider's answer did not split them (they are then only part of
  `cache_write_tokens`). Every other record adds no row, so nothing is said of a request that was not measured; one
  whose measurement is outside the contract adds none either, with a fact line, and its tokens are counted. The
  runner only carries these facts: it computes and judges nothing of them, and `delta`, the cost and the charge are
  untouched.

**The hub keeps the limits** (KONZEPT E-73, ADR-818 section 6): this device marks no access used up, blocked or
deferred and moves no session - the pool's refusals and the exhaustion check, which did that here until ADR-818, are
removed. What the provider answered goes to the hub as the outbox item `access_observation`
(`model.orders.observed`: `401`, `403`, `429`, `402` or `model_not_in_plan` with the model, under the `seq` of the
order the session's gateway holds; only towards a hub that sends orders); a success needs no item, the hub takes it
from the `usage` item. A record the gateway answered itself (`gateway_refusal`: its turn gate's `403`, its budget's
`429`, a missing credential, a model off the allow-list, a provider it could not reach) is no answer of the provider:
it becomes no `access_observation` and starts no quota read; it still counts as a request, and the gateway's
`model_not_allowed` still marks a foreign model (below). The record of a main session on a `subscription` access also
goes to `model.revocation.observe` (HOT-26): it holds the prompts of a session whose access was refused (`401`, or
`model_not_in_plan` for its own model) until its gateway holds a valid one - which the renewed record or the hub's
next order brings - and decides nothing about the access. The same record goes to `quota.after_limit.observe`: after
a `429` the quota of that access is read at once and reported with the items of the quota polls - measurement, which
stays on this device until ADR-538 P2 (ADR-818 section 10); it marks nothing either. A `400` for a model of another
provider family than the session's access (the gateway's `model_not_allowed`, ADR-791 section 5) marks the session;
the renewal ends it with `model_not_allowed` (`model.gateways.misbound`) - the runner's own check of what it serves,
no choice of an access.

A `provider` outside the catalog allow-list (the gateway flags `provider_outside_allowlist`) also writes the audit
`model.provider_outside_allowlist` (metadata: provider and model), a fact line and counts it in the daemon counter
`provider_outside_allowlist` (`counters`; 08-monitoring.md names no metric for it, so it is not exported); the request
was not blocked.

A record with `context_answered` (the session's first accepted request of the agent's own loop after a
`context_overflow` or a restart of the guest's API process) also becomes the outbox audit `session.context_fact
{fact: "answered", at}` (`agent_runner.sessions.journal.context_fact`, ADR-064 section 1a): the hub's
`agent_hub.sessions.overflow` ends no session whose conversation fit again after its newest overflow.

A record that cannot be turned into an item raises `JournalRecordInvalid` (skipped with a fact line by the journal
loop).
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from psycopg import AsyncConnection

from agent_runner.billing import state as billing
from agent_runner.credentials import acting
from agent_runner.guestlink.client import JournalRecord
from agent_runner.model import access, merge, operator, orders, relay, retry, revocation, served
from agent_runner.prompts import hub_queue
from agent_runner.quota import after_limit
from agent_runner.sessions.journal import ANSWERED, MAX_COUNT, JournalRecordInvalid, context_fact
from agent_runner.sessions.records import LocalSession

USAGE_COUNTS = ("input_tokens", "output_tokens", "cache_read_tokens", "cache_write_tokens", "thinking_tokens")
GAPS = ("first", "lt5m", "5m_60m", "gt60m")
"""The classes of `gap` of a `usage` record (`contracts/guest/journal/record.json`)."""
LIFETIMES = ("none", "5m", "1h", "mixed")
"""The values of `cache_ttl` of a `usage` record."""
CACHE_COUNTS = ("cache_read_tokens", "cache_write_tokens", "cache_write_5m_tokens", "cache_write_1h_tokens")
"""The token counters of a row of `cache` (`cache_row`); the last two are absent from a record whose answer did not
split its cache writes."""
COST_BASIS = {"platform": "provider", "api_key": "list_price", "subscription": "subscription_equivalent"}
OUTSIDE_COUNTER = "provider_outside_allowlist"
ATTRIBUTE = "model_context_memory"
COUNTERS_ATTRIBUTE = "model_counters"
_LABEL_RE = re.compile(r"^[ -~]{1,64}$")
_TIME_RE = re.compile(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}\.[0-9]{3}Z$")
_MODEL_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/@+-]{0,127}$")


@dataclass
class ContextMemory:
    """Session ID -> (context used, context window) of its latest request with context."""

    last: dict[str, tuple[int, int]] = field(default_factory=dict)


def _holder(journal: Any) -> Any:
    """The daemon context when the session env has one, else the env (tests without a daemon context)."""
    env = journal.env
    return env.context if env.context is not None else env


def memory(journal: Any) -> ContextMemory:
    holder = _holder(journal)
    found = getattr(holder, ATTRIBUTE, None)
    if isinstance(found, ContextMemory):
        return found
    created = ContextMemory()
    setattr(holder, ATTRIBUTE, created)
    return created


def counters(holder: Any) -> Counter[str]:
    """Counters of the model area of a daemon context (`provider_outside_allowlist`)."""
    found = getattr(holder, COUNTERS_ATTRIBUTE, None)
    if isinstance(found, Counter):
        return found
    created: Counter[str] = Counter()
    setattr(holder, COUNTERS_ATTRIBUTE, created)
    return created


def _count(value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= MAX_COUNT:
        raise JournalRecordInvalid("usage")
    return value


def _provider_cost(body: Mapping[str, Any]) -> int:
    cost = body.get("cost_usd")
    if cost is None:
        return 0
    if isinstance(cost, bool) or not isinstance(cost, (int, float)) or not 0 <= cost < 1e9:
        raise JournalRecordInvalid("usage")
    return round(cost * 1_000_000)


def _order_of(env: Any, session_id: str) -> int | None:
    """The `seq` of the access order a request of the session was sent under: the order its gateway holds, else - the
    gateway holds none known to this daemon, e.g. after a restart until the next provisioning - the session's newest
    order the device state lists; None when neither is known (the provider's wait is then never released early,
    `model.retry._released`)."""
    held = None if env.context is None else orders.memory(env.context).held.get(session_id)
    if held is not None or not orders.obeys(env.desired):
        return held
    listed = orders.listed(env.desired).get(session_id)
    return None if listed is None else listed.seq


def usage_item(session: LocalSession, body: Mapping[str, Any], catalog: Any, last: tuple[int, int] | None) -> Any:
    """The outbox body of one `usage` record of `session` (module docstring); `last` = the session's latest context."""
    model, provider = body.get("model"), body.get("provider")
    if not isinstance(model, str) or not _MODEL_RE.fullmatch(model):
        raise JournalRecordInvalid("usage")
    if provider is not None and (not isinstance(provider, str) or not _LABEL_RE.fullmatch(provider)):
        raise JournalRecordInvalid("usage")
    counts = {name: _count(body.get(name)) for name in USAGE_COUNTS}
    window = _count(body.get("context_window_tokens"))
    basis = COST_BASIS.get(session.model_access or "platform", "provider")
    if basis == "provider":
        cost = _provider_cost(body)
    else:
        _provider_cost(body)  # still checked: a malformed record is refused whatever the access
        cost = min(catalog.list_cost_micro_usd(model, counts), MAX_COUNT)
    used = min(counts["input_tokens"] + counts["cache_read_tokens"] + counts["cache_write_tokens"], MAX_COUNT)
    context = (used, window) if used > 0 and window > 0 else (last or (0, window))
    return {
        "session_id": session.id,
        "delta": {"requests": 1, **counts, "cost_micro_usd": cost},
        "cost_basis": basis,
        "context_used_tokens": context[0],
        "context_window_tokens": context[1],
        "last_provider": provider,
    }


def cache_row(body: Mapping[str, Any]) -> dict[str, Any] | None:
    """The row of `cache` of one `usage` record (module docstring); None for a record without the measurement, and for
    one that names only one of `gap` and `cache_ttl` or a value outside the contract, which an explicit null for
    `subscription_changed` is too (not known is the field left out): the measurement stands beside the billing, so the
    tokens of such a record are counted as if it had none."""
    gap, lifetime, changed = body.get("gap"), body.get("cache_ttl"), body.get("subscription_changed")
    if gap not in GAPS or lifetime not in LIFETIMES:
        return None
    if "subscription_changed" in body and not isinstance(changed, bool):
        return None
    try:
        counts = {name: _count(body.get(name, 0)) for name in CACHE_COUNTS}
    except JournalRecordInvalid:
        return None
    return {"gap": gap, "subscription_changed": changed, "cache_ttl": lifetime, "requests": 1, **counts}


def _measurement(env: Any, session_id: str, body: Mapping[str, Any]) -> dict[str, Any] | None:
    """`cache_row`, with a fact line for a record whose measurement is outside the contract."""
    row = cache_row(body)
    if row is None and ("gap" in body or "cache_ttl" in body):
        env.log(f"runner.model cache_measurement_malformed session_id={session_id}")
    return row


REFUSED_MODEL = 400
"""The status of the gateway's refusal `model_not_allowed` (the model is not on the provisioned allow-list)."""


def _foreign(env: Any, session: LocalSession, status: object, model: object) -> None:
    """A `400` for a model of another provider family than the session's access (ADR-791 section 5): the conversation
    asks for a model its access cannot serve, and every further turn would end the same way. The session is marked
    (`access.Provisions.refused`); the renewal ends it with `model_not_allowed` outside this transaction. A refusal of
    a model of the same family (one the catalog does not list) is left as it is."""
    kind = session.model_access
    if env.context is None or status != REFUSED_MODEL or kind not in access.FAMILY_OF:
        return
    if access.foreign(env.catalog, access.FAMILY_OF[kind], model):
        access.provisions(env.context).refused.add(session.id)
        env.log(f"runner.model model_foreign session_id={session.id} access={kind} model={model}")


def _judged_each(desired: Mapping[str, Any] | None, item: Mapping[str, Any]) -> bool:
    """The hub charges the request unless its subscription was its owner's own at that time, so a merged item has to
    name it: a subscription record served it, the reported access is charged, and the hub takes the `parts`."""
    charged = item.get("access_origin") in ("operator", "platform")
    return charged and bool(item.get("subscription_id")) and "at" in item and served.takes_parts(desired)


async def handle(journal: Any, conn: AsyncConnection[Any], record: JournalRecord) -> None:
    session = await journal.session(conn, record)
    if session is None:
        return
    remembered = memory(journal)
    body = record.body
    item = usage_item(session, body, journal.env.catalog, remembered.last.get(session.id))
    measured = _measurement(journal.env, session.id, body)
    if billing.api(journal.env.desired):
        item.update(model=body["model"], access_origin=await billing.origin(conn, session))
        if _TIME_RE.fullmatch(record.ts):
            item["at"] = record.ts
    if hub_queue.api(journal.env.desired):
        item["triggered_by"] = await acting.stamp(conn, session)
    served_by = await served.of_request(conn, journal.env.desired, session, body)
    if served.api(journal.env.desired):
        item.update(served_by)
    if _judged_each(journal.env.desired, item):
        item["parts"] = [{"at": item["at"], "delta": item["delta"]}]
    if measured is not None and served.takes_cache(journal.env.desired):
        item["cache"] = [measured]
    await merge.add(conn, journal.env, item)
    remembered.last[session.id] = (item["context_used_tokens"], item["context_window_tokens"])
    _foreign(journal.env, session, body.get("status"), body.get("model"))
    if body.get("context_answered") is True:
        # a fact for the hub (ADR-064 section 1a): the conversation fit again; the runner only carries it
        await context_fact(journal, conn, session, ANSWERED, record)
    # through the central model relay the status is the relay's answer as the guest saw it - also the relay's own
    # refusal of an ended grant -, never a fact about the owner's access: only the relay reports (ADR-538 section 3a).
    # What counts is what the gateway holds: one that kept its direct credential reports as before
    relayed = relay.relayed(journal.env.context, session.id)
    # the hub keeps the limits (ADR-818 section 6): the fact goes to it, and this device marks nothing
    if not relayed:
        await orders.observed(journal.env, conn, session.id, body, record.ts)
    # the provider's own time for a request it refused: the turn it ends is not continued before it while the session
    # stays on the access of the order the gateway holds (`model.retry`); an answered request after it shows that the
    # refusal did not end the turn, and its time is forgotten
    retry.note(journal.env, session.id, body.get("retry_after"), _order_of(journal.env, session.id))
    retry.answered(journal.env, session.id, body.get("status"), body.get("retry_after"))
    # measurement only: after a `429` the quota of the subscription that served this request - not of what the session
    # runs on by now (`model.served`) - is read at once and reported (ADR-818 section 10); the gateway's own `429` of
    # the daily budget is no limit of the provider, so no read is brought forward for it
    if not relayed and body.get(orders.GATEWAY_REFUSAL) is not True:
        after_limit.observe(journal.env, body.get("status"), after_limit.key_of(served_by[served.FIELD]))
    if session.model_access == "subscription" and not relayed:
        context = journal.env.context
        stamp = access.provisions(context).stamps.get(session.id) if context is not None else None
        # the binding only names the entry the session's gateway was provisioned from
        bound = await operator.bound(context, session.id, conn)
        label = "subscription" if bound is None else access.OPERATOR
        seen = revocation.Seen(body.get("status"), stamp, label, body.get("refusal"), body.get("model"))
        revocation.observe(journal.env, session, seen)
    provider = item["last_provider"]
    if body.get("provider_outside_allowlist") is True and provider is not None:
        audit = {
            "action": "model.provider_outside_allowlist",
            "result": "ok",
            "task_id": session.task_id,
            "session_id": session.id,
            "target_kind": "session",
            "target_id": session.id,
            "detail": {"provider": provider, "model": body["model"]},
        }
        await journal.env.outbox.enqueue(conn, "audit", audit)
        counters(_holder(journal))[OUTSIDE_COUNTER] += 1
        journal.env.log(f"runner.model provider_outside_allowlist session_id={session.id} provider={provider}")
