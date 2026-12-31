"""The webhook of a GitHub App in the double: its deliveries, their list and their redelivery (ADR-2032 S1a, S1c).

GitHub keeps for every webhook the list of its delivery attempts (`GET /app/hook/deliveries` with the App's JWT) and
sends one again on request (`POST /app/hook/deliveries/{id}/attempts`). The double keeps one `AppHook` per App
(`HookLedger`):

- `configure`: the hook's URL, the secret it signs with and whether it is active; a deactivated hook sends nothing and
  lists nothing new (GitHub has no event for a deactivation; plan section 5.2 assumes that it lists nothing, which the
  double models).
- `send`: one delivery of `event` (`agent_doubles.github.webhooks.deliver`, signed with the hook's secret or another
  one a test names), posted to the hook's URL through the double's `sink`; the attempt records the status the receiver
  answered (0 when nothing answered). `drop` records a failed attempt without posting (GitHub tried and failed);
  `listed` false keeps an attempt out of the list until `publish` (GitHub lists a delivery minutes after it was sent).
- `page`: the attempts newest first, at most `per_page`, from `cursor` on, only those of the past `WINDOW_SECONDS`
  (GitHub's three days); the cursor of the next page or None. Every attempt has its own ID and the delivery ID
  (`guid`).
- `redeliver`: send the delivery of one listed attempt again, as GitHub does: the same delivery ID and body, signed
  with the hook's current secret, posted through the sink and recorded as a new attempt marked `redelivery`; `202`,
  or `404` for an attempt the hook does not list (unknown, or older than the three days) and `422` while the hook is
  not active. `refuse` makes the next redeliveries answer that status instead (a test's refusal), `requests` counts
  every redelivery asked.
- `content`: one listed attempt with the request GitHub sent (`GET /app/hook/deliveries/{id}`, ADR-2032 amendment of
  2026-12-31): the fields of the list, the headers and the payload as JSON; `404` for an attempt the hook does not list.

The sink is a function `(url, headers, body) -> status` (`http_sink` posts with the standard library; a test passes
one that posts to the hub it runs in process).
"""

from __future__ import annotations

import json
import threading
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from agent_doubles.github import webhooks

WINDOW_SECONDS = 3 * 86_400
"""GitHub lists the deliveries of the past three days."""
Sink = Callable[[str, Mapping[str, str], bytes], int]


def http_sink(url: str, headers: Mapping[str, str], body: bytes) -> int:
    """Post a delivery as GitHub does; the receiver's status, 0 when none answered."""
    request = urllib.request.Request(url, data=body, headers=dict(headers), method="POST")
    try:
        with urllib.request.urlopen(request, timeout=10) as answer:
            return int(answer.status)
    except urllib.error.HTTPError as refused:
        return int(refused.code)
    except (urllib.error.URLError, OSError):
        return 0


@dataclass
class Attempt:
    """One delivery attempt of a hook."""

    id: int
    delivery: webhooks.Delivery
    delivered_at: int
    redelivery: bool
    status_code: int
    action: str | None
    installation_id: int | None
    repository_id: int | None
    listed: bool = True

    def item(self) -> dict[str, Any]:
        """The attempt as GitHub lists it."""
        return {
            "id": self.id,
            "guid": self.delivery.delivery_id,
            "delivered_at": datetime.fromtimestamp(self.delivered_at, UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "redelivery": self.redelivery,
            "duration": 0.01,
            "status": "OK" if 200 <= self.status_code <= 299 else f"Invalid HTTP Response: {self.status_code}",
            "status_code": self.status_code,
            "event": self.delivery.event,
            "action": self.action,
            "installation_id": self.installation_id,
            "repository_id": self.repository_id,
            "throttled_at": None,
        }


@dataclass
class AppHook:
    """The webhook of one App (module docstring)."""

    url: str
    secret: bytes
    active: bool = True
    attempts: list[Attempt] = field(default_factory=list)


class HookLedger:
    """The webhooks of the double's Apps (module docstring); safe for the server's threads."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._hooks: dict[int, AppHook] = {}
        self._next = 1
        self.refuse: int | None = None
        """While set, every redelivery answers this status and sends nothing."""
        self.requests = 0
        """Redeliveries asked of the double."""

    def configure(self, app_id: int, url: str, secret: bytes, *, active: bool = True) -> None:
        with self._lock:
            found = self._hooks.get(app_id)
            if found is None:
                self._hooks[app_id] = AppHook(url, secret, active)
            else:
                found.url, found.secret, found.active = url, secret, active

    def reset(self) -> None:
        with self._lock:
            self._hooks.clear()
            self._next = 1
            self.refuse, self.requests = None, 0

    def hook(self, app_id: int) -> AppHook | None:
        with self._lock:
            return self._hooks.get(app_id)

    def _record(self, hook: AppHook, attempt: Attempt) -> Attempt:
        with self._lock:
            attempt.id = self._next
            self._next += 1
            hook.attempts.append(attempt)
            return attempt

    def send(
        self,
        app_id: int,
        event: str,
        payload: Mapping[str, Any],
        *,
        sink: Sink,
        now: int,
        drop: bool = False,
        listed: bool = True,
        secret: bytes | None = None,
    ) -> Attempt | None:
        """One delivery of `event` through the hook of `app_id` (module docstring); None while it is not active."""
        hook = self.hook(app_id)
        if hook is None or not hook.active:
            return None
        delivery = webhooks.deliver(event, payload, hook.secret if secret is None else secret)
        status = 0 if drop else sink(hook.url, delivery.headers, delivery.body)
        return self._record(hook, self._attempt(delivery, payload, now, status, listed=listed))

    def _listed(self, hook: AppHook | None, attempt_id: int, now: int) -> Attempt | None:
        """The attempt `attempt_id` while the hook lists it; the caller holds the lock."""
        attempts = [] if hook is None else hook.attempts
        since = now - WINDOW_SECONDS
        return next((a for a in attempts if a.id == attempt_id and a.listed and a.delivered_at >= since), None)

    def content(self, app_id: int, attempt_id: int, now: int) -> dict[str, Any] | None:
        """The listed attempt `attempt_id` with its content (module docstring), None for `404`."""
        hook = self.hook(app_id)
        with self._lock:
            found = self._listed(hook, attempt_id, now)
        if hook is None or found is None:
            return None
        sent = {"headers": dict(found.delivery.headers), "payload": json.loads(found.delivery.body)}
        return {**found.item(), "url": hook.url, "request": sent, "response": {"headers": {}, "payload": ""}}

    def redeliver(self, app_id: int, attempt_id: int, *, sink: Sink, now: int, drop: bool = False) -> int:
        """Send the delivery of the listed attempt `attempt_id` again (module docstring); GitHub's status. `drop`
        records the new attempt as failed without posting."""
        hook = self.hook(app_id)
        with self._lock:
            self.requests += 1
            refused = self.refuse
            found = self._listed(hook, attempt_id, now)
        if refused is not None:
            return refused
        if hook is None or found is None:
            return 404
        if not hook.active:
            return 422
        payload = json.loads(found.delivery.body)
        delivery = webhooks.deliver(found.delivery.event, payload, hook.secret, delivery_id=found.delivery.delivery_id)
        status = 0 if drop else sink(hook.url, delivery.headers, delivery.body)
        attempt = self._attempt(delivery, payload, now, status)
        attempt.redelivery = True
        self._record(hook, attempt)
        return 202

    @staticmethod
    def _attempt(
        delivery: webhooks.Delivery,
        payload: Mapping[str, Any],
        now: int,
        status: int,
        *,
        listed: bool = True,
    ) -> Attempt:
        installation = payload.get("installation")
        repository = payload.get("repository")
        action = payload.get("action")
        return Attempt(
            0,
            delivery,
            now,
            False,
            status,
            action if isinstance(action, str) else None,
            installation.get("id") if isinstance(installation, dict) else None,
            repository.get("id") if isinstance(repository, dict) else None,
            listed,
        )

    def publish(self, app_id: int) -> None:
        """List every attempt of the hook that was kept out of the list (`send` with `listed` false)."""
        hook = self.hook(app_id)
        with self._lock:
            for attempt in [] if hook is None else hook.attempts:
                attempt.listed = True

    def page(self, app_id: int, cursor: str | None, per_page: int, now: int) -> tuple[list[dict[str, Any]], str | None]:
        """The listed attempts of the past three days, newest first, from `cursor` on (module docstring)."""
        hook = self.hook(app_id)
        with self._lock:
            found = sorted(
                (
                    a
                    for a in ([] if hook is None else hook.attempts)
                    if a.listed and a.delivered_at >= now - WINDOW_SECONDS
                ),
                key=lambda a: a.id,
                reverse=True,
            )
        if cursor is not None:
            below = int(cursor.removeprefix("v1_"))
            found = [a for a in found if a.id < below]
        page = found[:per_page]
        following = f"v1_{page[-1].id}" if len(found) > per_page else None
        return [a.item() for a in page], following
