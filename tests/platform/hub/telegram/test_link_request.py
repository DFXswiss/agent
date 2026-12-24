"""ADR-706 section 3: the device request `telegram.link` - sent by the owner's browser, the owner's own agent or, since
ADR-1528, the owner's hosted orchestrator for the owner, to the
device of the newest main session of the user's hosted orchestrator (ADR-763, `GET /v1/me/orchestrator`
`orchestrator`, also when closed), stored with the owner as its slot (a new link replaces the open one), expiring after
10 minutes, and the only request that lets a device write the owner's `telegram_bot` record. Refused: another device
(also an eligible one, or that of an older main session of the hosted orchestrator), an owner
without a hosted orchestrator or whose session has no device yet."""

from __future__ import annotations

import uuid
from datetime import timedelta

from agent_hub.agents import hosted
from agent_hub.crypto.encoding import format_time
from agent_hub.device.features import TELEGRAM
from agent_hub.requests import store as requests_store
from agent_hub.stream.publish import MemoryPublisher
from tests.platform.hub.agents.own import agent_actor, own_agent
from tests.platform.hub.agents.support import stored_agent
from tests.platform.hub.agents.test_orchestrator import execute, insert_session, orchestrator_of, refused
from tests.platform.hub.device.support import Fleet
from tests.platform.hub.orgs.support import World
from tests.platform.hub.telegram.support import LINK, NO_CONTRACT, Bot, announce


def test_the_owner_links_through_the_device_of_its_hosted_orchestrator(bot: Bot, published: MemoryPublisher) -> None:
    published.clear()
    now = bot.hub.clock()
    envelope = bot.link()
    response = bot.send(envelope)
    assert response.status_code == 200, response.text
    request_id = envelope["header"]["id"]
    assert response.json() == {"request_id": request_id, "state": "pending"}
    assert bot.rows("SELECT kind, slot::text, expires_at FROM hub.device_request WHERE id = %s", request_id) == [
        (LINK, bot.user.id, now + timedelta(minutes=10))
    ]
    hints = [item.data for item in published.items() if item.audience.kind == "device" and item.frame == "request"]
    assert hints == [{"request_id": request_id}]
    view = bot.user.browser.get(f"/v1/device-requests/{request_id}").json()
    assert (view["kind"], view["expires_at"]) == (LINK, format_time(now + timedelta(minutes=10)))
    # the device fetches it; the hub never sees the code (only its sealed hash travels)
    fetched = bot.client().get(f"/v1/device/requests/{request_id}")
    assert fetched.json() == {"envelope": envelope}
    # a new link replaces the open one (one slot per owner), even without a slot in the body
    second = bot.link()
    assert bot.send(second).status_code == 200
    assert bot.rows("SELECT state FROM hub.device_request WHERE id = %s", request_id) == [("failed",)]
    # the same request again is a repetition
    assert bot.send(second).json()["replayed"] is True


def test_a_link_expires_after_ten_minutes(bot: Bot) -> None:
    record = bot.created()
    request_id = bot.linked()
    assert requests_store.TTL_BY_KIND[LINK] == timedelta(minutes=10)
    assert requests_store.CREDENTIAL_KINDS[LINK] == frozenset({"telegram_bot"})
    bot.hub.clock.advance(10 * 60)
    view = bot.user.browser.get(f"/v1/device-requests/{request_id}").json()
    assert view["state"] == "expired"
    written = bot.record(version=2, record_id=record["header"]["id"], author=bot.device)
    refused(bot.device_put(written, 1, request_id), 403, "forbidden")


def test_only_the_device_of_the_hosted_orchestrator_serves_the_link(bot: Bot) -> None:
    # another device the owner may address otherwise (eligible) and one it may not
    for device in (bot.other_device(), bot.other_device(assigned=False)):
        refused(bot.send(bot.link(device)), 403, "device_not_assigned")
    # a newer main session on the other device moves the link there
    moved = bot.other_device()
    bot.hub.clock.advance(1)
    insert_session(bot.hub, bot.scene.draft, bot.user, moved, task=bot.scene.task)
    refused(bot.send(bot.link()), 403, "device_not_assigned")
    assert bot.send(bot.link(moved)).status_code == 200
    # a newer session that has no device yet moves nothing: the device of the one before keeps the bot
    bot.hub.clock.advance(1)
    insert_session(bot.hub, bot.scene.draft, bot.user, None, task=bot.scene.task, state="requested")
    with bot.hub.pool.connection() as connection:
        assert hosted.newest_main_device(connection, uuid.UUID(bot.user.id)) == uuid.UUID(moved.id)
    refused(bot.send(bot.link()), 403, "device_not_assigned")
    assert bot.send(bot.link(moved)).status_code == 200
    assert bot.rows("SELECT count(*) FROM hub.device_request WHERE user_id = %s", bot.user.id) == [(2,)]


def test_a_link_after_a_move_ends_the_former_devices_link_and_its_write(bot: Bot) -> None:
    """One open link per owner on any device (ADR-706 section 3): after the orchestrator moved to another device the
    former device's open link no longer writes the record, and a link to the new device ends it."""
    record_id = bot.created()["header"]["id"]
    first = bot.linked()
    moved = bot.other_device()
    bot.hub.clock.advance(1)
    insert_session(bot.hub, bot.scene.draft, bot.user, moved, task=bot.scene.task)
    # still pending, but the former device does not serve the owner any more: its write is refused
    assert bot.rows("SELECT state FROM hub.device_request WHERE id = %s", first) == [("pending",)]
    written = bot.record(version=2, record_id=record_id, author=bot.device)
    refused(bot.device_put(written, 1, first), 403, "forbidden")
    second = bot.link(moved)
    response = bot.send(second)
    assert response.status_code == 200, response.text
    assert bot.rows("SELECT state FROM hub.device_request WHERE id = %s", first) == [("failed",)]
    open_links = bot.rows(
        "SELECT device_id::text FROM hub.device_request WHERE user_id = %s AND state = 'pending'", bot.user.id
    )
    assert open_links == [(moved.id,)]
    # the device that serves now writes with its own link
    moved_write = bot.record(version=2, record_id=record_id, author=moved)
    accepted = bot.device_put(moved_write, 1, second["header"]["id"], device=moved)
    assert (accepted.status_code, accepted.json()) == (200, {"version": 2})


def test_the_hosted_orchestrator_the_hub_names_serves_the_link(bot: Bot) -> None:
    """The link goes to the device of the newest main session of the user's one hosted orchestrator, which `GET
    /v1/me/orchestrator` names (ADR-763), also when its task is closed (a prompt reopens it)."""
    # a newer main session of the same task on another device: its device serves
    newer = bot.other_device()
    bot.hub.clock.advance(1)
    insert_session(bot.hub, bot.scene.draft, bot.user, newer, task=bot.scene.task)
    with bot.hub.pool.connection() as connection:
        assert hosted.newest_main_device(connection, uuid.UUID(bot.user.id)) == uuid.UUID(newer.id)
    refused(bot.send(bot.link()), 403, "device_not_assigned")
    assert bot.send(bot.link(newer)).status_code == 200
    # the user's only task closes: the hub still names it, and the device of its newest main session serves
    execute(bot.hub, "UPDATE hub.task SET state = 'closed', closed_at = state_at WHERE id = %s", bot.scene.task)
    with bot.hub.pool.connection() as connection:
        assert hosted.newest_main_device(connection, uuid.UUID(bot.user.id)) == uuid.UUID(newer.id)
    refused(bot.send(bot.link()), 403, "device_not_assigned")
    assert bot.send(bot.link(newer)).status_code == 200


def test_a_device_whose_runner_has_no_telegram_bridge_is_named_outdated(bot: Bot) -> None:
    """Production 2026-12-10: the hub served the Telegram routes while the device of the hosted orchestrator still ran a
    runner without the bridge; it answered each link `failed upstream_error` 0.25 s after its creation (no handler for
    the kind) and never checked the bot. The hub sends a link only to a device that announced `telegram` and names any
    other one (`409 peer_outdated`), nothing stored; once its runner announces it, the link goes through."""
    announce(bot.hub, bot.device, "log.admit", "task.model")  # a runner of before the bridge
    response = bot.send(bot.link())
    refused(response, 409, "peer_outdated")
    assert response.json()["detail"] == {"devices": [bot.device.id]}
    assert bot.rows("SELECT count(*) FROM hub.device_request WHERE user_id = %s", bot.user.id) == [(0,)]
    # its other requests are unchanged
    assert bot.send(bot.link(kind="credential.check"), extensions=NO_CONTRACT).status_code == 200
    announce(bot.hub, bot.device, "log.admit", "task.model", TELEGRAM)
    assert bot.send(bot.link()).status_code == 200


def test_an_owner_without_a_hosted_orchestrator_cannot_link(bot: Bot) -> None:
    bot.forget()
    with bot.hub.pool.connection() as connection:
        assert hosted.newest_main_device(connection, uuid.UUID(bot.user.id)) is None
    refused(bot.send(bot.link()), 403, "device_not_assigned")
    # its other requests to the same device are unchanged
    assert bot.send(bot.link(kind="credential.check"), extensions=NO_CONTRACT).status_code == 200


def test_the_owners_own_agent_and_its_hosted_orchestrator_link_for_the_owner(bot: Bot) -> None:
    """`agent-platform telegram link` of the owner's own agent (ADR-706 section 7) is stored as the owner's link; since
    ADR-1528 the hosted orchestrator's agent links for its user as well, signing the envelope as itself: stored in the
    owner's slot, the new link replacing the open one, and audited with the orchestrator's agent; an envelope it sends
    signed with the owner's key does not verify (`401 signature_invalid`)."""
    # the confirmations below carry no wrap of the owner's `CK`: the scene's bare epoch row is not needed for a link
    execute(bot.hub, "DELETE FROM hub.scope_epoch WHERE scope = 'cred' AND scope_id = %s", bot.user.id)
    hosted_agent = orchestrator_of(bot.scene)
    orchestrator = agent_actor(bot.hub, hosted_agent)
    own = own_agent(bot.hub, bot.user, [bot.scene.draft], gen=2)
    envelope = bot.link(sender=own.actor)
    response = bot.send(envelope, own.actor.client)
    assert response.status_code == 200, response.text
    request_id = envelope["header"]["id"]
    assert bot.rows("SELECT user_id::text, kind, slot::text FROM hub.device_request WHERE id = %s", request_id) == [
        (bot.user.id, LINK, bot.user.id)
    ]
    # the hosted orchestrator's agent, signing as itself: the owner's link, in the owner's slot, replacing the open one
    envelope = bot.link(sender=orchestrator)
    response = bot.send(envelope, orchestrator.client)
    assert response.status_code == 200, response.text
    previous = envelope["header"]["id"]
    stored = "SELECT user_id::text, kind, slot::text, state FROM hub.device_request WHERE id = %s"
    assert bot.rows(stored, previous) == [(bot.user.id, LINK, bot.user.id, "pending")]
    assert bot.rows("SELECT state FROM hub.device_request WHERE id = %s", request_id) == [("failed",)]
    # the link's own audit row names the user as the actor and the orchestrator's agent (the setup's `agent.claim` row
    # with the same agent is no proof of the link)
    audited = (
        "SELECT actor_id::text, agent_id::text FROM hub.audit WHERE action = 'device_request.pending' AND agent_id = %s"
    )
    assert bot.rows(audited, hosted_agent.agent_id) == [(bot.user.id, str(hosted_agent.agent_id))]
    # an envelope it sends signed with the owner's key instead of its own does not verify, and nothing is stored
    refused(bot.send(bot.link(), orchestrator.client), 401, "signature_invalid")
    assert bot.rows("SELECT count(*) FROM hub.device_request WHERE user_id = %s", bot.user.id) == [(2,)]
    # an agent of the owner in the older form (it holds the owner's identity and signs as the owner) links as well; the
    # new link replaces the open one (one slot per owner)
    older = stored_agent(bot.hub, uuid.UUID(bot.user.id))
    assert bot.send(bot.link(), older.client(bot.hub)).status_code == 200
    assert bot.rows("SELECT state FROM hub.device_request WHERE id = %s", previous) == [("failed",)]


def test_other_users_and_devices_cannot_send_or_read_the_link(world: World, fleet: Fleet, bot: Bot) -> None:
    request_id = bot.linked()
    other = Bot.build(world, fleet)
    # another user can neither read it nor address the owner's device with its own link
    refused(other.user.browser.get(f"/v1/device-requests/{request_id}"), 404, "not_found")
    refused(other.send(other.link(bot.device)), 403, "device_not_assigned")
    # another device does not see it
    refused(other.client().get(f"/v1/device/requests/{request_id}"), 404, "not_found")
    assert bot.rows("SELECT count(*) FROM hub.device_request WHERE user_id = %s", other.user.id) == [(0,)]
