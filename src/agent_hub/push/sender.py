"""Push notifications to the installed web app (ADR-456, extends ADR-020): which notifications are pushed and
how they are sent.

`deliver(rows)` is called by `agent_hub.notifications.rules.publish_rows` after the commit, for every notification row
the hub publishes. Only the kinds of `VARIANTS` are pushed - a task is done, failed, waits for an answer or a decision,
is blocked, was assigned to a person, got a reply on an assigned task, a session waits for the owner's laptop, a
direct message arrived (ADR-1050), no subscription of the organization is usable, or a deploy request waits for the
person's approval (`deploy.attention`, ADR-849 section 7) - and
only to subscriptions of the row's
recipient. The work runs on a thread of its own (the push services are on the internet; a slow one never delays the
notification worker or a request).

The payload holds no content (the hub sees no task titles or texts in plaintext, and the push service sees nothing at
all: the payload is encrypted for the browser, RFC 8291): `v`, the notification `kind`, a `variant` the service worker
turns into a fixed sentence in the subscription's language, the in-app path `url` (`/o/<org>/t/<task>`, with the unique
name of the organization in place of its ID where the recipient's client can resolve it, ADR-2813; the approval page
`/deploy/<target>/<request>` for `deploy.attention`; else `/notifications`), a `tag` (`<kind>:<task>`, so a newer
notification of the task replaces the older one), the `notification_id`, `lang` and the recipient's unread count
`unread` (the app badge: the number `publish_rows` read after the commit, which the row's stream frame carries as
well).

A push service that answers 404 or 410 no longer knows the subscription: it is deleted. Every other failure is logged
with the subscription ID and the status only (an endpoint is an address anybody could send to and is never logged) and
not retried: the notification itself stays in the app.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Iterable, Mapping
from concurrent.futures import Future, ThreadPoolExecutor
from typing import Any
from uuid import UUID

import httpx

from agent_hub import links
from agent_hub.attention.derive import ASSIGNED, BLOCKED, NEEDS_DECISION
from agent_hub.db.pool import transaction
from agent_hub.http import timing
from agent_hub.notifications import view
from agent_hub.orgs import unique_name
from agent_hub.push import store, webpush

LOG = logging.getLogger("agent_hub.push")
TTL_SECONDS = 24 * 3600
"""How long a push service keeps a message for a browser that is offline."""
SEND_TIMEOUT_SECONDS = 10.0
ANSWER_REASONS = frozenset({"question", "approval"})
DEPLOY_ATTENTION = "deploy.attention"
COMPLETED_REF = "completed"
"""The `ref` of the `task.reply` row written when an assigned task is closed (`agent_hub.notifications.rules`)."""
VARIANTS = {
    "task.idle": "done",
    "task.failed": "failed",
    "task.attention": None,
    "task.reply": "reply",
    "host.waiting": "laptop",
    "message.direct": "message",
    "model.access_none": "no_access",
    "deploy.attention": "deploy",
}
"""The pushed kinds and their variant (`task.attention`: by its reference, `variant`); `host.waiting`: a session waits
for the owner's laptop (ADR-904 stage S4b); `model.access_none`: no subscription of the organization is usable
(2026-12-14, to its admins, once per outage); `deploy.attention`: a deploy request waits for the person's approval
(ADR-849 section 7), pushed as the variant `deploy` (its own sentence, urgent like a decision) with the URL of its
approval page. A direct message
(ADR-1050 C5) is pushed as the variant `message` with the URL `/notifications`: the payload names neither its sender
nor its text (the row's `ref` with the sender's ID is not part of it)."""
_context: dict[str, Any] = {}
_worker = ThreadPoolExecutor(max_workers=1, thread_name_prefix="push")
_pending: list[Future[None]] = []


def bind(context: Any, transport: httpx.BaseTransport | None = None) -> None:
    """Remember the hub context (and, in tests, the HTTP transport) the sender uses."""
    _context["hub"] = context
    _context["transport"] = transport


def variant(kind: str, ref: str | None) -> str | None:
    """The variant of a notification, None for a notification that is not pushed."""
    if kind not in VARIANTS:
        return None
    if kind == "task.reply" and ref == COMPLETED_REF:
        return "done"  # the close of an assigned task reaches the other party: the task is done (ADR-351)
    fixed = VARIANTS[kind]
    return fixed if fixed is not None else _attention_variant(ref)


def _attention_variant(ref: str | None) -> str | None:
    """The variant of a `task.attention` row by its `ref` `<category>:<reason>:<seq or wg>`."""
    category, _, rest = (ref or "").partition(":")
    reason = rest.partition(":")[0]
    if category == BLOCKED:
        return "blocked"
    if category != NEEDS_DECISION:
        return None
    if reason == ASSIGNED[1]:
        return "assigned"
    return "answer" if reason in ANSWER_REASONS else "decision"


NO_NAMES: Mapping[tuple[UUID, UUID], str] = {}


def payload(row: Any, lang: str, unread: int, names: Mapping[tuple[UUID, UUID], str] = NO_NAMES) -> bytes:
    """The plaintext of the message of a notification row (module docstring); `names` holds the unique names by
    organization and recipient (`agent_hub.orgs.unique_name.readable`), a link without its name carries the ID."""
    org, task = row.org_id, row.task_id
    url = "/notifications"
    if org is not None and task is not None:
        url = links.task_page(org, names.get((org, row.recipient_id)), task)
    deploy = view.detail(row.kind, row.ref) if row.kind == DEPLOY_ATTENTION else None
    if deploy is not None:  # the approval page of the request (ADR-849 section 7)
        url = f"/deploy/{deploy['target']}/{deploy['request']}"
    body = {
        "v": 1,
        "kind": row.kind,
        "variant": variant(row.kind, row.ref),
        "url": url,
        "tag": f"{row.kind}:{task if task is not None else row.id}",
        "notification_id": str(row.id),
        "lang": lang,
        "unread": unread,
    }
    return json.dumps(body, separators=(",", ":"), sort_keys=True).encode("utf-8")


def _urgency(kind_variant: str) -> str:
    urgent = ("answer", "decision", "assigned", "failed", "blocked", "laptop", "deploy")
    return "high" if kind_variant in urgent else "normal"


def send(context: Any, rows: list[Any], client: httpx.Client) -> int:
    """Send the messages of `rows` (pushed kinds only) to their recipients' subscriptions; the number accepted."""
    rows = [row for row in rows if variant(row.kind, row.ref) is not None]
    if not rows:
        return 0
    with transaction(context.pool) as connection:
        private, _public = store.key(connection, context.clock())
        targets = store.targets(connection, [row.recipient_id for row in rows])
        linked = [row for row in rows if row.org_id is not None and row.task_id is not None]
        names = unique_name.readable(connection, (row.org_id for row in linked), (row.recipient_id for row in linked))
    signer = webpush.private_key(private)
    subject = context.config.public.origin
    accepted = 0
    for row in rows:
        kind_variant = variant(row.kind, row.ref)
        for target in (target for target in targets if target.user_id == row.recipient_id):
            # the count `publish_rows` read after the commit, the same number as the row's stream frame
            body = webpush.encrypt(payload(row, target.lang, row.unread, names), target.p256dh, target.auth)
            vapid = webpush.vapid_header(target.endpoint, signer, subject)
            status = _post(client, target, body, str(kind_variant), vapid)
            accepted += _settle(context, target, status)
    return accepted


def _post(client: httpx.Client, target: store.Target, body: bytes, kind_variant: str, vapid: str) -> int | None:
    headers = {
        "Authorization": vapid,
        "Content-Encoding": "aes128gcm",
        "Content-Type": "application/octet-stream",
        "TTL": str(TTL_SECONDS),
        "Urgency": _urgency(kind_variant),
    }
    try:
        return client.post(target.endpoint, content=body, headers=headers).status_code
    except Exception as error:  # one subscription never stops the others (an address httpx refuses, a broken socket)
        LOG.warning("push_failed subscription=%s error=%s", target.id, type(error).__name__)
        return None


def _settle(context: Any, target: store.Target, status: int | None) -> int:
    if status is None:
        return 0
    if 200 <= status < 300:
        with transaction(context.pool) as connection:
            store.used(connection, target.id, context.clock())
        return 1
    if status in (404, 410):
        with transaction(context.pool) as connection:
            store.gone(connection, target.id, target.endpoint)
        LOG.info("push_gone subscription=%s status=%s", target.id, status)
        return 0
    LOG.warning("push_refused subscription=%s status=%s", target.id, status)
    return 0


def _run(rows: list[Any]) -> None:
    context = _context.get("hub")
    if context is None or context.pool.closed:
        return
    try:
        timeout = httpx.Timeout(SEND_TIMEOUT_SECONDS)
        with httpx.Client(timeout=timeout, follow_redirects=False, transport=_context.get("transport")) as client:
            send(context, rows, client)
    except Exception:
        LOG.error("push work failed", exc_info=True)


def deliver(rows: Iterable[Any]) -> None:
    """Queue the messages of the pushed rows among `rows` (after the commit; nothing before a context is bound)."""
    pushed = [row for row in rows if variant(row.kind, row.ref) is not None]
    if not pushed or _context.get("hub") is None:
        return
    _pending[:] = [future for future in _pending if not future.done()]
    # the worker thread carries no context: its statements count under `signal push` (agent_hub.http.timing)
    _pending.append(_worker.submit(timing.owned("signal", "push", _run), pushed))


def wait() -> None:
    """Wait until every queued message was sent (tests, shutdown)."""
    while _pending:
        _pending.pop(0).result()
