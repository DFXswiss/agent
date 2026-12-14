"""U-GST-sessions: the boot key in the session start answer (ADR-538 section 3, step P3; 03-api.md section 7.1).

Every answer of ``POST /v1/sessions`` names the public key of the boot key the control process holds, so a central
party can seal an item to this guest; neither key is written to a file of the guest.
"""

from __future__ import annotations

import os
from pathlib import Path

from agent_guest import sessions
from agent_guest.config import GuestConfig
from agent_guest.control import ControlContext
from agent_guest.schema import SchemaSet
from agent_runner.crypto import hpke
from agent_runner.crypto.encoding import b64u_decode
from tests.platform.guest.conftest import ControlClient
from tests.platform.guest.sessions.conftest import request

INFO = b"agent.dfx.swiss/v1/test-item\x00"
OTHER = "01a1ee56-5e00-7003-8f1b-340691d99f77"


def test_every_session_start_answer_names_the_key_of_this_control_process(
    manager: sessions.SessionManager, control_client: ControlClient, schemas: SchemaSet, context: ControlContext
) -> None:
    first = control_client.request("POST", "/v1/sessions", request())
    assert (first.status, first.json()) == (200, {"state": "sandbox_ready", "boot_key": context.boot_key.public_text})
    assert schemas.errors("guest/sessions-create.response.json", first.json()) == []
    # another session of the same guest gets the same key: it is the guest's, not the session's
    second = control_client.request("POST", "/v1/sessions", request(session_id=OTHER))
    assert (second.status, second.json()["boot_key"]) == (200, first.json()["boot_key"])
    # what a sender seals to the key of the answer, this guest opens
    public = b64u_decode(first.json()["boot_key"], 32)
    assert context.boot_key.open(INFO, hpke.seal(public, INFO, b"for this guest")) == b"for this guest"


def test_a_refused_session_start_names_no_key(
    manager: sessions.SessionManager, control_client: ControlClient, context: ControlContext
) -> None:
    reply = control_client.request("POST", "/v1/sessions", {**request(), "extra": 1})
    assert reply.status == 400
    assert "boot_key" not in reply.json()
    assert context.boot_key.public_text.encode() not in reply.body


def test_the_boot_key_is_written_nowhere(
    manager: sessions.SessionManager,
    control_client: ControlClient,
    context: ControlContext,
    guest_config: GuestConfig,
    tmp_path: Path,
) -> None:
    """Neither key reaches a file of the guest (journal, session directories, harness and meta files); the public key
    leaves only in the session start answer."""
    assert control_client.request("POST", "/v1/sessions", request()).status == 200
    secret = vars(context.boot_key)["_private"].private_bytes_raw()
    needles = [secret, secret.hex().encode(), context.boot_key.public, context.boot_key.public_text.encode()]
    roots = {tmp_path, Path(guest_config.journal).parent, Path(guest_config.control_socket).parent}
    seen = 0
    for root in sorted(roots):
        for directory, _dirs, files in os.walk(root):
            for name in files:
                path = Path(directory) / name
                if path.is_symlink() or not path.is_file():
                    continue
                data = path.read_bytes()
                seen += 1
                for needle in needles:
                    assert needle not in data, path
    assert seen > 0
