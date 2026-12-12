"""Replies, media, service messages, channel posts, totals and marked IDs, through the real Telethon client."""

from __future__ import annotations

import pytest
from telethon import errors, types, utils

from .conftest import World, run


def test_replies_media_service_messages_and_channel_posts(world: World) -> None:
    double, account = world.double, world.account
    question = double.add_message(account, world.bob, "Question line", date=100)
    double.add_message(account, world.bob, "Answer line", date=200, reply_to=question.id, media=True)
    double.add_message(account, world.bob, "Third line", date=300)
    double.add_message(account, world.group, "Renamed club", date=150, from_id=501, service=True)
    double.add_message(account, world.news, "Channel post", date=160)

    async def scenario() -> None:
        client = world.client()
        await client.connect()
        bob = await client.get_input_entity("bob_example")
        third, answer, first = await client.get_messages(bob, limit=5)
        assert (answer.reply_to_msg_id, answer.media) == (question.id, types.MessageMediaUnsupported())
        assert (first.reply_to_msg_id, first.media, third.reply_to_msg_id) == (None, None, None)
        [service] = await client.get_messages(types.InputPeerChat(601), limit=5)
        assert isinstance(service, types.MessageService)
        assert (service.action, service.sender_id) == (types.MessageActionChatEditTitle("Renamed club"), 501)
        assert list(await client.get_messages(types.InputPeerChat(601), limit=5, search="Renamed")) == []
        news = await client.get_input_entity("news_example")
        [post] = await client.get_messages(news, limit=5)
        assert (post.message, post.from_id, post.sender_id) == ("Channel post", None, double.peer_id(world.news))
        # A search together with an offset: only matches older than the offset.
        found = await client.get_messages(bob, limit=5, search="line", offset_id=third.id)
        assert [m.id for m in found] == [answer.id, first.id]
        assert found.total == 3

        reply = await client.send_message(bob, "Reply text", reply_to=question.id, link_preview=False, parse_mode=None)
        # Telethon builds the returned message from updateShortSentMessage with the request's InputReplyToMessage,
        # which reply_to_msg_id does not read; the stored message carries the messageReplyHeader.
        assert reply.reply_to == types.InputReplyToMessage(question.id)
        assert reply.reply_to_msg_id is None
        [stored] = await client.get_messages(bob, limit=1)
        assert (stored.id, stored.reply_to_msg_id) == (reply.id, question.id)
        await client.send_message(bob, "Plain text", link_preview=False, parse_mode=None)
        for wrong in (999, 4):  # unknown, and an ID of another chat (the service message of the group)
            with pytest.raises(errors.BadRequestError) as refused:
                await client.send_message(bob, "Lost reply", reply_to=wrong, link_preview=False, parse_mode=None)
            assert refused.value.message == "REPLY_MESSAGE_ID_INVALID"
        await client.disconnect()

    run(scenario())
    assert [(s["text"], s["reply_to"]) for s in double.sent(account)] == [
        ("Reply text", question.id),
        ("Plain text", None),
    ]


def test_totals_tell_whether_more_exist(world: World) -> None:
    double, account = world.double, world.account
    for n in range(5):
        double.add_message(account, world.bob, f"Bob {n}", date=10 + n)
    for n in range(3):
        double.add_message(account, world.news, f"Post {n}", date=20 + n)

    async def scenario() -> None:
        client = world.client()
        await client.connect()
        few = await client.get_dialogs(limit=2)
        assert (len(few), few.total) == (2, 4)
        everything = await client.get_dialogs(limit=100)
        assert (len(everything), everything.total) == (4, 4)
        bob = await client.get_input_entity("bob_example")
        part = await client.get_messages(bob, limit=2)
        assert (len(part), part.total) == (2, 5)
        whole = await client.get_messages(bob, limit=10)
        assert (len(whole), whole.total) == (5, 5)
        news = await client.get_input_entity("news_example")
        post = await client.get_messages(news, limit=1)  # channels answer channelMessages
        assert (len(post), post.total) == (1, 3)
        posts = await client.get_messages(news, limit=10)
        assert (len(posts), posts.total) == (3, 3)
        await client.disconnect()

    run(scenario())


def test_marked_ids_resolve_after_get_dialogs(world: World) -> None:
    double = world.double
    marked = {
        "user": double.peer_id(world.bob),
        "chat": double.peer_id(world.group),
        "channel": double.peer_id(world.news),
    }
    assert marked == {
        "user": utils.get_peer_id(types.PeerUser(501)),
        "chat": utils.get_peer_id(types.PeerChat(601)),
        "channel": utils.get_peer_id(types.PeerChannel(701)),
    }
    assert marked["channel"] == -1000000000701

    async def scenario() -> None:
        client = world.client()
        await client.connect()
        # Unknown before get_dialogs: Telethon asks with access hash 0 and gets nothing (users.getUsers) or
        # CHANNEL_INVALID (channels.getChannels). A basic group needs no access hash: Telethon builds its input
        # peer without asking, so it never raises there.
        for unknown in (marked["user"], marked["channel"]):
            with pytest.raises(ValueError, match="input entity"):
                await client.get_input_entity(unknown)
            with pytest.raises(ValueError, match="input entity"):
                await client.get_entity(unknown)
        assert await client.get_input_entity(marked["chat"]) == types.InputPeerChat(601)
        with pytest.raises(errors.PeerIdInvalidError):
            await client.get_entity(-999)

        await client.get_dialogs(limit=100)
        user = await client.get_input_entity(marked["user"])
        assert user == types.InputPeerUser(501, world.bob.access_hash)
        channel = await client.get_input_entity(marked["channel"])
        assert channel == types.InputPeerChannel(701, world.news.access_hash)
        entities = [await client.get_entity(marked[kind]) for kind in ("user", "chat", "channel")]
        assert [(type(e).__name__, utils.get_peer_id(e)) for e in entities] == [
            ("User", marked["user"]),
            ("Chat", marked["chat"]),
            ("Channel", marked["channel"]),
        ]
        await client.disconnect()

    run(scenario())
    journal = double.journal()
    assert {"users.getUsers", "messages.getChats", "channels.getChannels"} <= set(journal)
