"""U-RUN-prompts (files into the window, ADR-544 section "Files into the window"): the files a person dragged or pasted
into the window of a main session are fetched from the hub, checked, opened with the key of the session's workgroup
and imported into `attachments/window-<follow-up id>/` of its workspace, like the files of a prompt; their paths in the
session's sandbox are the answer. A file that does not verify, a VM that does not run and an unknown session place
nothing."""

from __future__ import annotations

import pytest

from agent_runner.crypto.ids import uuid7
from agent_runner.errors import RunnerError
from agent_runner.guestlink.errors import GuestUnreachable
from agent_runner.prompts.verify import PromptRefused

from ..reconcile.rig import Env, Rig
from .kit import run
from .test_attachments import LOG, PNG, Hub, ready, sealed

DIRECTORY = "attachments/window-0193a000-0000-7000-8000-00000000f001"


def test_the_files_go_into_the_workspace_and_their_sandbox_paths_are_answered(rig: Rig) -> None:
    async def body(env: Env) -> None:
        hub = Hub()
        s = await ready(env, hub)
        shot = sealed(hub, PNG, "Bildschirmfoto 2026-12-04 um 10.15.png", "image/png")
        log = sealed(hub, LOG, "server.log", "text/plain")
        paths = await s.pk.deliverer.place_files(s.sid, DIRECTORY, [shot, log])
        names = ["1-Bildschirmfoto_2026-12-04_um_10.15.png", "2-server.log"]
        assert paths == [f"/srv/sessions/{s.sid}/work/{DIRECTORY}/{name}" for name in names]
        # byte-identical in the workspace, nothing typed or registered: the window types the paths itself
        assert s.guest.imports() == [(s.sid, DIRECTORY, {names[0]: PNG, names[1]: LOG}, True)]
        assert s.guest.sent() == []
        assert any(f"window_files_imported session_id={s.sid} files=2" in line for line in s.pk.lines)
        assert not any("server.log" in line or "Bildschirmfoto" in line for line in s.pk.lines)

    run(rig, body)


def test_a_file_that_does_not_verify_is_not_placed(rig: Rig) -> None:
    async def body(env: Env) -> None:
        hub = Hub()
        s = await ready(env, hub)
        ref = sealed(hub, LOG, "a.txt", "text/plain")
        del hub.chunks[str(ref["object"])]  # not complete at the hub
        with pytest.raises(PromptRefused):
            await s.pk.deliverer.place_files(s.sid, DIRECTORY, [ref])
        other = sealed(hub, LOG, "b.txt", "text/plain", epoch=7)  # an epoch of which this device holds no key
        with pytest.raises(PromptRefused):
            await s.pk.deliverer.place_files(s.sid, DIRECTORY, [other])
        assert s.guest.imports() == []

    run(rig, body)


def test_without_its_vm_or_its_session_nothing_is_placed(rig: Rig) -> None:
    async def body(env: Env) -> None:
        hub = Hub()
        s = await ready(env, hub)
        ref = sealed(hub, PNG, "a.png", "image/png")
        with pytest.raises(RunnerError) as unknown:
            await s.pk.deliverer.place_files(str(uuid7()), DIRECTORY, [ref])
        assert unknown.value.code == "vm_not_running"
        gone = await s.pk.add_session(2, vm_id=str(uuid7()))  # its VM is not there (any more)
        with pytest.raises(RunnerError) as stopped:
            await s.pk.deliverer.place_files(gone, DIRECTORY, [ref])
        assert stopped.value.code == "vm_not_running"
        s.pk.deliverer.attachments = None  # a deliverer without a hub client
        with pytest.raises(RunnerError) as unavailable:
            await s.pk.deliverer.place_files(s.sid, DIRECTORY, [ref])
        assert unavailable.value.code == "attachment_unavailable"
        assert s.guest.imports() == []

    run(rig, body)


def test_a_guest_that_cannot_be_reached_places_nothing(rig: Rig) -> None:
    async def body(env: Env) -> None:
        hub = Hub()
        s = await ready(env, hub)
        s.guest.fail["import_files"] = GuestUnreachable("files_import")
        with pytest.raises(GuestUnreachable):
            await s.pk.deliverer.place_files(s.sid, DIRECTORY, [sealed(hub, PNG, "a.png", "image/png")])

    run(rig, body)
