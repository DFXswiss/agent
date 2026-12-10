"""Request amender of the taskwipe area (`sessions.extensions`, `<area>/session_request.py:AMENDERS`; ADR-776 section
4): every start and resume of a session - also on its own VM after a restart, when the guest's kernel lost the key
(`on_resume`) - carries the session's folder key (`fs_key`, `taskwipe.folders`) to a guest that encrypts session
folders."""

from __future__ import annotations

from typing import Any

from agent_runner.sessions.extensions import RequestAmender
from agent_runner.sessions.records import LocalSession
from agent_runner.taskwipe import folders


async def amend(context: Any, session: LocalSession, request: dict[str, Any]) -> None:
    found = await folders.folder_key(context.pool, session)
    if found is not None:
        request["fs_key"] = found


AMENDERS = [RequestAmender("taskwipe.folder_key", amend, on_resume=True)]
