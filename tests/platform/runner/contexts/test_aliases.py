"""U-RUN-contexts (contracts/changes/PR-LINK-SAME.md): a link and an involvement row name the tag of the pull request
under every other epoch of the workgroup the device holds a key of (`aliases`), so the hub counts a pull request linked
before a rotation of the workgroup key once; an older hub that refuses the field gets the registration without it."""

from __future__ import annotations

from typing import Any

from agent_runner.contexts import involvement, prlinks
from agent_runner.crypto import context as crypto
from agent_runner.orgs.keys import load_scope_key, store_scope_key

from ..prompts.kit import run
from ..reconcile.rig import Rig, scope_key
from ..sessions.kit import WG
from .kit import CKit, ckit
from .test_involvement import op, pull
from .test_wiring import succeeded_pull


def tag(epoch: int, repo: str, number: int) -> str:
    return crypto.pr_link_tag(crypto.pr_link_key(scope_key("wg", WG, epoch)), repo, number)


async def rotated(ck: CKit, *epochs: int) -> None:
    """The device holds the workgroup key of each of `epochs` too (a rotation it took part in)."""
    async with ck.contexts.sessions.transaction() as conn:
        for epoch in epochs:
            slot = ("wg", WG, epoch)
            await store_scope_key(conn, ck.contexts.sessions.storage_key, slot, scope_key(*slot), source="wrap")


def test_a_link_names_its_tags_under_the_other_epochs(rig: Rig) -> None:
    """After two rotations the link is registered under the newest epoch and names the tags under the two before,
    newest first; a device that holds one epoch only names none."""

    async def body(env: Any) -> None:
        ck = await ckit(env)
        await succeeded_pull(env)
        assert await prlinks.round(ck.contexts) == 1
        assert "aliases" not in ck.store.links[-1]
        await rotated(ck, 2, 3)
        await succeeded_pull(env, 2, number=8)
        assert await prlinks.round(ck.contexts) == 1
        sent = ck.store.links[-1]
        assert (sent["epoch"], sent["tag"]) == (3, tag(3, "owner/repo", 8))
        assert sent["aliases"] == [{"epoch": epoch, "tag": tag(epoch, "owner/repo", 8)} for epoch in (2, 1)]

    run(rig, body)


def test_an_epoch_whose_key_does_not_open_is_left_out(rig: Rig, monkeypatch: Any) -> None:
    """A listed epoch whose key the device cannot open (`load_scope_key` answers None) names no alias; the others
    stay."""

    async def without_two(conn: Any, storage_key: bytes, scope: str, scope_id: str, epoch: int) -> bytes | None:
        return None if epoch == 2 else await load_scope_key(conn, storage_key, scope, scope_id, epoch)

    async def body(env: Any) -> None:
        ck = await ckit(env)
        await rotated(ck, 2, 3)
        monkeypatch.setattr("agent_runner.contexts.prlinks.load_scope_key", without_two)
        assert await prlinks.aliases(ck.contexts, WG, 3, "owner/repo", 8) == [
            {"epoch": 1, "tag": tag(1, "owner/repo", 8)}
        ]

    run(rig, body)


def test_an_involvement_row_names_its_tags_under_the_other_epochs(rig: Rig) -> None:
    async def body(env: Any) -> None:
        ck = await ckit(env)
        await rotated(ck, 2)
        resolved = await op(ck, "github.merge_base", pull(), {"branch": "feature/x", "up_to_date": False})
        assert await involvement.round(ck.contexts) == 1
        sent = ck.store.involved[resolved]
        assert (sent["epoch"], sent["tag"]) == (2, tag(2, "owner/repo", 544))
        assert sent["aliases"] == [{"epoch": 1, "tag": tag(1, "owner/repo", 544)}]

    run(rig, body)


def test_an_older_hub_gets_the_registration_without_the_aliases(rig: Rig) -> None:
    """A hub from before PR-LINK-SAME refuses `aliases` at its pointer: the link and the row are sent once more
    without them and are done, as before."""

    async def body(env: Any) -> None:
        ck = await ckit(env)
        await rotated(ck, 2)
        ck.store.without_aliases = True
        await succeeded_pull(env)
        resolved = await op(ck, "github.merge_base", pull(), {"branch": "feature/x", "up_to_date": False})
        assert await prlinks.round(ck.contexts) == 1
        assert await involvement.round(ck.contexts) == 2  # the creation's row and the merge preparation's
        assert [sorted(link) for link in ck.store.links] == [["epoch", "sealed", "session_id", "tag"]]
        assert "aliases" not in ck.store.involved[resolved]
        assert any("pr_link_registered" in line for line in ck.lines)
        assert any(
            f"pr_involvement_registered role=resolved_conflicts operation_id={resolved}" in line for line in ck.lines
        )

    run(rig, body)


def test_a_refusal_at_the_aliases_pointer_is_sent_again_without_them(rig: Rig) -> None:
    """A hub that names `/aliases` itself in its refusal gets the registration once more without them, as for `""`."""

    async def body(env: Any) -> None:
        ck = await ckit(env)
        await rotated(ck, 2)
        ck.store.without_aliases, ck.store.aliases_pointer = True, "/aliases"
        await succeeded_pull(env)
        assert await prlinks.round(ck.contexts) == 1
        assert [sorted(link) for link in ck.store.links] == [["epoch", "sealed", "session_id", "tag"]]
        assert any("pr_link_registered" in line for line in ck.lines)

    run(rig, body)


def test_a_refusal_at_another_pointer_is_not_sent_again(rig: Rig) -> None:
    """A refusal of a registration with `aliases` at any other pointer is no older hub's: nothing is sent again without
    them, and the link is refused as before."""

    async def body(env: Any) -> None:
        ck = await ckit(env)
        await rotated(ck, 2)
        ck.store.without_aliases, ck.store.aliases_pointer = True, "/epoch"
        await succeeded_pull(env)
        await prlinks.round(ck.contexts)
        assert ck.store.links == []
        assert any("pr_link_refused code=request_invalid" in line for line in ck.lines)

    run(rig, body)
