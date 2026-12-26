"""GitHub's webhooks on the central executor (ADR-798 A1.3 and A1.4; hub side `agent_hub.webhooks`).

GitHub tells the hub when something changes; the hub keeps each delivery's routed fields sealed for the platform key
and sends the platform devices the content-free hint `github_events`. This module reads them and routes them to whoever
waits, so nothing polls GitHub while it waits.

**Sealed fields** (`opened`): an event's repository, head commit, pull request number and state come sealed for the
platform key of its `epoch` (`platformkey.open_github_delivery`, 04-crypto.md section 4.15); the device opens them with
the key it holds (`platform_key`, from `platformkey.sync`). An event that names nothing sealed is routed as it is; one
whose fields do not open here (no key of that epoch, a refused ciphertext) is logged (`open_failed`) and changes
nothing - the slow fallback poll covers it, as for a delivery that never came.

**The feed** (`pull`): `GET /v1/device/github-events?after=<seq>` page by page until `more` is false, on every hint and
at least every `PULL_S` (`run`, a daemon task; a hint may be lost, the hub never queues one). The first read of a daemon
names no `after` and starts at the current end: what happened before the start is in no kept answer of this daemon
(its response cache starts empty). An organization's device gets `403` (the feed is for platform devices, ADR-538):
it stops asking for `REFUSED_S` and keeps polling as before. A hub that cannot be reached ends the pull; the next one
goes on from the same `after`.

**Liveness**: each answer names the GitHub owners whose hooks are active; those whose hook GitHub delivered to at least
once (`delivered_at`: a hook not yet set up at GitHub, or with a wrong secret, never is) count as live until
`LIVE_S` after the answer (`quota.ResponseCache.set_live`) - but only while this device can route what comes (`opens`):
the answer names the epoch the hub seals for (none while no epoch is certified, and a hub of before names none), the
device holds its key, and every event of the answer opened. Otherwise deliveries arrive that route nothing, and the
fallback stays ADR-798's minute. (The hub, updated first, names the last delivery `delivered_at`; a runner of before
reads `last_delivery_at` and so is never live against a sealing hub.) While live, the fresh windows of the repository
and of the checks of a commit are `quota.FRESH_LIVE_S` (10 minutes, the slow fallback); once the feed stops answering
they fall back to ADR-798's windows within `LIVE_S`. A pull request gets no fresh window (its `mergeable_state`
changes with every check of its head, and no event names the pull request reliably).

**Routing an event** (`apply`): it ends exactly the kept answers it can change (`quota.ResponseCache.touch`) and wakes
the waits for the checks of its commit (`Waiters`):

- `check_run` `created`, `rerequested`, or `completed` with a conclusion that is no success; `check_suite` and
  `workflow_run` (every action); `status`: ends the checks of its commit, wakes their waits;
- `check_run` otherwise (`in_progress`, `completed` with `success`, `neutral`, `skipped`): nothing - the state of the
  commit's checks stays what it was;
- `push`: ends everything of the repository but its own answer (`GET /repos/{r}`, `quota.REPO_SCOPE`): GitHub
  changes that answer with every push, but none of the fields its readers take (`quota` module docstring, "Fresh
  answers");
- an event about the repository's settings (`SETTINGS_EVENTS`): ends the repository's own answer. The hub's feed brings
  none of them today (`agent_hub.webhooks.deliveries.EVENTS`), so that answer ends by its window and by this daemon's
  own writes that are no writes of content;
- `pull_request`, `pull_request_review`, `issue_comment`: nothing is kept fresh that they change.

So the one state a session reads (`merge.checks_state`: pending, failure, success) is never older than the event that
changed it; the single runs' details may lag by up to the window. `push` and `pull_request` events also start the
next tick of the conflict watch early (`keeper_pause`: `KEEPER_MIN_S` after the event; the names are the former
branch keeper's, whose tick this was).

**Waiting for checks** (`wait`): `github.get_checks` with `wait_seconds` (`merge.get_checks`) waits on `Waiters` for an
event of its commit, at most until its fallback time (`fallback_s`: `quota.FRESH_LIVE_S` while live, else
`quota.FRESH_CHECKS_S`) and at most `DRAIN_CHECK_S` at a time, so a planned restart's drain never waits for it
(`operations.drain`).

The meter counts `events` applied (those that name a repository once opened) and the waits woken by an event
(`woken_event`) or by their fallback time (`woken_poll`, `quota.Meter.webhook`).
"""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from agent_runner.crypto import platformkey
from agent_runner.crypto.errors import CryptoError
from agent_runner.github import client as github_client
from agent_runner.github import quota
from agent_runner.orgs.db import session
from agent_runner.orgs.keys import load_scope_key
from agent_runner.platformkey.sync import SCOPE as PLATFORM_SCOPE
from agent_runner.platformkey.sync import SCOPE_ID as PLATFORM_SCOPE_ID
from agent_runner.sync.hints import at_once
from agent_runner.sync.http import HubRefusal, HubTransportError
from agent_runner.sync.runtime import runtime

TARGET = "/v1/device/github-events"
ATTRIBUTE = "github_events"
PULL_S = 60.0
LIVE_S = 180.0
REFUSED_S = 3600.0
KEEPER_MIN_S = 15.0
TICK_S = 120.0
"""The tick of the daemon task `github_pr_watch` (`tasks.run_watch`: the conflict watch; the moved-target check that
ran after it left with ADR-1316 P9b; `keeper_pause` waits it, the name kept from the branch keeper, which left the
runner with ADR-1316 P9a) and the fallback of the fetches that wait for a hint (`autofix.run`,
`notices.delivery.run`)."""
DRAIN_CHECK_S = 30.0
MAX_PAGES = 20
GOOD_CONCLUSIONS = frozenset({"success", "neutral", "skipped"})
RUN_TOUCH_ACTIONS = frozenset({"created", "rerequested"})
CHECK_EVENTS = frozenset({"check_suite", "workflow_run", "status"})
SETTINGS_EVENTS = frozenset(
    {"repository", "member", "membership", "team", "team_add", "public", "installation_repositories", "fork"}
)
"""GitHub's events that may change the repository's own answer (its settings, name, visibility, default branch, the
rights of its accounts and teams, an installation's repositories, its forks): each ends that answer (`apply`)."""


@dataclass
class Waiters:
    """The waits for the checks of a commit, by `(repository path, sha)` (`quota.repo_of` form, lower case)."""

    waiting: dict[tuple[str, str], set[asyncio.Event]] = field(default_factory=dict)
    changes: dict[str, int] = field(default_factory=dict)
    """Events that changed the checks of any commit, per repository: a read of a branch, whose commit is known only
    after it, compares them before and after to see whether an event came for a commit it did not know yet."""

    def changed(self, path: str) -> int:
        return self.changes.get(path, 0)

    def add(self, key: tuple[str, str]) -> asyncio.Event:
        event = asyncio.Event()
        self.waiting.setdefault(key, set()).add(event)
        return event

    def release(self, key: tuple[str, str], event: asyncio.Event) -> None:
        found = self.waiting.get(key)
        if found is not None:
            found.discard(event)
            if not found:
                del self.waiting[key]

    def wake(self, key: tuple[str, str]) -> int:
        found = self.waiting.get(key, set())
        for event in found:
            event.set()
        return len(found)


@dataclass
class Feed:
    """The daemon's state of the feed (module docstring)."""

    after: int | None = None
    refused_until: float = 0.0
    waiters: Waiters = field(default_factory=Waiters)
    keeper: asyncio.Event = field(default_factory=asyncio.Event)
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    wake: asyncio.Event = field(default_factory=asyncio.Event)
    """Set by the hint: the daemon task pulls at once."""
    keys: dict[int, bytes] = field(default_factory=dict)
    """The opened platform keys by epoch this daemon has used for the sealed fields (`platform_key`)."""


def feed_for(context: Any) -> Feed:
    found = getattr(context, ATTRIBUTE, None)
    if isinstance(found, Feed):
        return found
    made = Feed()
    setattr(context, ATTRIBUTE, made)
    return made


def _line(context: Any, text: str) -> None:
    context.log.write(f"runner.github_events {text}\n")
    context.log.flush()


def repo_path(repo: str) -> str:
    """`owner/name` of the feed as `quota.repo_of` names a repository: `/repos/owner/name`, lower case."""
    return f"/repos/{repo.lower()}"


def apply(cache: quota.ResponseCache, waiters: Waiters, item: Mapping[str, Any]) -> tuple[bool, bool]:
    """Route one event of the feed (module docstring, table): `(woke a wait, wakes the keeper)`."""
    event, repo = item.get("event"), item.get("repo")
    if not isinstance(event, str) or not isinstance(repo, str):
        return False, False
    path = repo_path(repo)
    sha = item.get("head_sha") if isinstance(item.get("head_sha"), str) else None
    action, state = item.get("action"), item.get("state")
    if event == "push":
        cache.touch(path)  # not the repository's own answer: a push changes none of the fields its readers take
        return False, True
    if event in SETTINGS_EVENTS:
        cache.touch(path, quota.REPO_SCOPE)
        return False, False
    checks = event in CHECK_EVENTS or (
        event == "check_run"
        and (action in RUN_TOUCH_ACTIONS or (action == "completed" and state not in GOOD_CONCLUSIONS))
    )
    if not checks or sha is None:
        return False, event == "pull_request"
    cache.touch(path, f"sha:{sha}")
    waiters.changes[path] = waiters.changed(path) + 1
    return waiters.wake((path, sha)) > 0, False


async def platform_key(context: Any, storage_key: bytes, feed: Feed, epoch: int) -> bytes | None:
    """The opened platform key of `epoch` this device holds (`platformkey.sync`), kept in `Feed.keys` once found;
    None when the device holds none (yet) or its row does not open."""
    found = feed.keys.get(epoch)
    if found is not None:
        return found
    pool = getattr(context, "pool", None)
    if pool is None:
        return None
    try:
        async with session(pool) as conn:
            found = await load_scope_key(conn, storage_key, PLATFORM_SCOPE, PLATFORM_SCOPE_ID, epoch)
    except CryptoError:
        found = None
    if found is not None:
        feed.keys[epoch] = found
    return found


async def opened(context: Any, storage_key: bytes, feed: Feed, item: Mapping[str, Any]) -> Mapping[str, Any] | None:
    """The event with its routed fields opened (module docstring, "Sealed fields"); the event as it is when it names
    nothing sealed; None when its sealed fields do not open here."""
    sealed, epoch, seq = item.get("sealed"), item.get("epoch"), item.get("seq")
    if sealed is None and epoch is None:
        return item
    if not isinstance(sealed, str) or not isinstance(epoch, int) or not isinstance(seq, int):
        return None
    key = await platform_key(context, storage_key, feed, epoch)
    if key is None:
        return None
    try:
        fields = platformkey.open_github_delivery(key, epoch=epoch, seq=seq, sealed=sealed)
    except CryptoError:
        return None
    return {**item, **{name: value for name, value in fields.items() if value is not None}}


async def opens(context: Any, storage_key: bytes, feed: Feed, epoch: object) -> bool:
    """Whether this device opens what the hub seals now: the feed names the epoch (`epoch`, absent while none is
    certified) and the device holds its key (`platform_key`)."""
    if not isinstance(epoch, int) or isinstance(epoch, bool):
        return False
    return await platform_key(context, storage_key, feed, epoch) is not None


async def route(
    context: Any, storage_key: bytes, feed: Feed, settings: github_client.GitHubSettings, answer: Mapping[str, Any]
) -> int:
    """Route the events of one answer of the feed (its `events` and `hooks` are lists, `pull`) and mark its owners
    live while this device can route what comes (module docstring, "Liveness"); the number of events applied (those
    that name a repository)."""
    # approval_gate reads checks through merge -> events
    from agent_runner.github import approval_gate  # noqa: PLC0415

    events: list[Any] = answer["events"]
    hooks: list[Any] = answer["hooks"]
    routable = await opens(context, storage_key, feed, answer.get("epoch"))
    applied = 0
    for item in events:
        found = await opened(context, storage_key, feed, item) if isinstance(item, dict) else None
        if found is None:
            _line(context, f"open_failed seq={item.get('seq') if isinstance(item, dict) else None}")
            routable = False
            continue
        _, keeper = apply(settings.cache, feed.waiters, found)
        if keeper:
            feed.keeper.set()
        approval_gate.wake(context, found)
        if isinstance(found.get("repo"), str):
            applied += 1
    if routable:
        owners = [
            str(item["owner"])
            for item in hooks
            if isinstance(item, dict) and isinstance(item.get("owner"), str) and item.get("delivered_at")
        ]
        settings.cache.set_live(owners, settings.wall() + LIVE_S)
    return applied


async def pull(context: Any) -> int:
    """Read the feed to its end and route every event (module docstring); the number of events applied (those that
    name a repository)."""
    feed = feed_for(context)
    settings = github_client.settings_for(context)
    if settings.wall() < feed.refused_until:
        return 0
    sync = runtime(context)
    if sync is None:
        return 0
    applied = 0
    async with feed.lock:
        for _ in range(MAX_PAGES):
            target = TARGET if feed.after is None else f"{TARGET}?after={feed.after}"
            try:
                answer = await sync.client.request("GET", target)
            except HubRefusal as refused:
                if refused.status == 403:
                    feed.refused_until = settings.wall() + REFUSED_S
                _line(context, f"pull_refused status={refused.status}")
                break
            except HubTransportError:
                _line(context, "pull_failed")
                break
            events, following = answer.get("events"), answer.get("next")
            hooks = answer.get("hooks")
            if not isinstance(events, list) or not isinstance(following, int) or not isinstance(hooks, list):
                _line(context, "pull_invalid")
                break
            applied += await route(context, sync.storage_key, feed, settings, answer)
            feed.after = following
            if answer.get("more") is not True:
                break
    if applied:
        settings.meter.webhook("events", applied)
    return applied


@at_once
async def hint(context: Any, _hint: Mapping[str, object]) -> None:
    """The hint `github_events`: the daemon task pulls at once."""
    feed_for(context).wake.set()


async def until(context: Any, event: asyncio.Event, seconds: float) -> bool:
    """Wait for `event` at most `seconds` of the daemon's clock (`context.host.sleep`); whether it was set."""
    if event.is_set():
        return True
    waiter = asyncio.ensure_future(event.wait())
    sleeper = asyncio.ensure_future(context.host.sleep(max(seconds, 0.0)))
    try:
        await asyncio.wait({waiter, sleeper}, return_when=asyncio.FIRST_COMPLETED)
    finally:
        for task in (waiter, sleeper):
            task.cancel()
        await asyncio.gather(waiter, sleeper, return_exceptions=True)
    return event.is_set()


async def run(context: Any) -> None:
    """The daemon task: pull on every hint and at least every `PULL_S`."""
    feed = feed_for(context)
    while not context.stopping.is_set():
        try:
            await pull(context)
        except Exception as exc:
            _line(context, f"pull_crashed error={type(exc).__name__}")
        await until(context, feed.wake, PULL_S)
        feed.wake.clear()


async def keeper_pause(context: Any, seconds: float) -> None:
    """The conflict watch's pause between two ticks: `seconds`, or until a `push` or `pull_request` event asked for a
    round - then `KEEPER_MIN_S` more, so a burst of events never runs rounds back to back (module docstring)."""
    feed = feed_for(context)
    if await until(context, feed.keeper, seconds):
        feed.keeper.clear()
        await context.host.sleep(min(KEEPER_MIN_S, seconds))


def fallback_s(context: Any, repo: str) -> float:
    """How long a wait for the checks of `repo` (`owner/name`) waits for an event before it reads again."""
    settings = github_client.settings_for(context)
    live = settings.cache.is_live(repo_path(repo), settings.wall())
    return quota.FRESH_LIVE_S if live else quota.FRESH_CHECKS_S


def generation(context: Any, repo: str) -> int:
    """The events so far that changed the checks of any commit of `repo` (`Waiters.changes`; a `push` is none of them).
    Taken before a read - also of a branch, whose commit the read only names -, it tells the `wait` after the read
    whether such an event came while it ran."""
    return feed_for(context).waiters.changed(repo_path(repo))


def sha_generation(context: Any, repo: str, sha: str) -> int:
    """The events so far that changed the checks of `sha` in `repo` (the scope's part of
    `quota.ResponseCache.touched`)."""
    return github_client.settings_for(context).cache.touched(repo_path(repo), f"sha:{sha.lower()}")[1]


@dataclass(frozen=True)
class Since:
    """What a wait compares before it sleeps: the repository's `generation` before the last read (only for the first
    wait after it: an event for the commit it read, known only after it, may have come while it ran) and the commit's
    `sha_generation` after it (any later step: only an event of this commit counts)."""

    repo: int | None
    sha: int


async def wait(context: Any, repo: str, sha: str, seconds: float, since: Since | None = None) -> bool:
    """Wait at most `seconds` for an event that changed the checks of `sha` in `repo`; whether one came - at once when
    one came since `since`, so none between the last read and this wait is missed (the caller reads once more)."""
    feed = feed_for(context)
    key = (repo_path(repo), sha.lower())
    event = feed.waiters.add(key)
    try:
        if since is not None and (
            (since.repo is not None and generation(context, repo) != since.repo)
            or sha_generation(context, repo, sha) != since.sha
        ):
            return True
        return await until(context, event, seconds)
    finally:
        feed.waiters.release(key, event)
