"""U-RUN-contexts (ADR-081 section 4 point 10, ADR-072 section 7): a new main session that continues the conversation
from a checkpoint runs on the transcript's model unless it gets `--model`. A transcript that last ran the platform
model, restored for a session on a subscription or an API key, therefore gets an allowed model explicitly; one that
stayed on its access keeps Claude Code's default. The model is the one of the conversation's last assistant record
that names one (`archive.Context.last_model`): side chains and Claude Code's synthetic error records do not count."""

from __future__ import annotations

import io
import json
from dataclasses import replace
from typing import Any

import pytest

from agent_runner.contexts import archive as archive_format
from agent_runner.model import access
from agent_runner.model.selection import Choice

from ..prompts.kit import run
from ..reconcile.rig import Rig
from ..sessions.kit import session_id
from .kit import CWD, archive
from .test_restore import checkpointed, forget_cache, name_context, start

FLASH = "deepseek/deepseek-v4.1-flash-1017"
OPUS = "claude-opus-5-5"


def record(kind: str, model: str | None = None, **extra: Any) -> bytes:
    message: dict[str, Any] = {"role": kind, "content": [{"type": "text", "text": "x"}]}
    if model is not None:
        message["model"] = model
    line: dict[str, Any] = {"type": kind, "message": message, **extra}
    if kind == "user":
        line["cwd"] = CWD
    return json.dumps(line).encode() + b"\n"


def transcript(*models: str | None) -> bytes:
    """One turn per model, then a refused turn as Claude Code writes it (a synthetic error record)."""
    lines = b"".join(record("user") + record("assistant", model) for model in models)
    return lines + record("user") + record("assistant", "<synthetic>", isApiErrorMessage=True)


def inspected(data: bytes) -> archive_format.Context:
    return archive_format.inspect(io.BytesIO(data), archive_format.limits_for(10**7, 10**7))


def test_the_model_of_the_restored_conversation() -> None:
    assert inspected(archive(transcript=transcript(OPUS, FLASH))).last_model == FLASH
    assert inspected(archive(transcript=transcript(None))).last_model is None
    # a side chain (a subagent's record in the same file) and a record without a model ID change nothing
    side = record("assistant", OPUS, isSidechain=True) + record("assistant", "")
    assert inspected(archive(transcript=transcript(FLASH) + side)).last_model == FLASH


def on_subscription(monkeypatch: pytest.MonkeyPatch) -> None:
    """The new session's access is a subscription (catalog default `null`); which one does not matter here, the walk
    over the accesses has its own suites (`tests/platform/runner/model`)."""
    resolve = access.resolve

    async def subscription(env: Any, desired: Any) -> access.Resolved:
        found = await resolve(env, desired)
        return replace(found, choice=Choice(access="subscription", model_id=None))

    monkeypatch.setattr(access, "resolve", subscription)


def test_a_successor_restored_from_a_platform_conversation_names_an_allowed_model(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def body(env: Any) -> None:
        on_subscription(monkeypatch)
        ck, object_id = await checkpointed(env, archive(transcript=transcript(OPUS, FLASH)))
        await forget_cache(ck)  # on another device: only the transcript tells which model the conversation ran
        name_context(ck, 2, object_id)
        request = await start(ck)
        assert request["restore"]["object_id"] == object_id
        assert request["model"] == {"access": "subscription", "model_id": OPUS, "env": {}}
        stored = await ck.pk.kit.stored(session_id(2))
        assert (stored.model_access, stored.model_id) == ("subscription", OPUS)
        named = f"model_named session_id={session_id(2)} access=subscription from={FLASH} to={OPUS} reason=carried"
        assert named in str(ck.pk.kit.lines)

    run(rig, body)


def test_a_successor_of_a_conversation_that_stayed_on_its_access_keeps_the_default(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def body(env: Any) -> None:
        on_subscription(monkeypatch)
        ck, object_id = await checkpointed(env, archive(transcript=transcript(FLASH, OPUS)))
        name_context(ck, 2, object_id)
        request = await start(ck)
        assert request["restore"]["object_id"] == object_id
        assert request["model"] == {"access": "subscription", "model_id": None, "env": {}}
        assert (await ck.pk.kit.stored(session_id(2))).model_id is None

    run(rig, body)
