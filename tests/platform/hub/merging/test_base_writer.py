"""U-HUB-merging (ADR-1660 section 4, "The base is taken in"): the one call of the base merge through the shared
provider, what each answer of GitHub says, and which failures provably wrote nothing. Without a database."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import pytest

from agent_hub.dfx_app.provider import DfxAppError
from agent_hub.merging import base_writer
from agent_hub.merging.basetake import MOVED, REFUSED, UNSENT, UNWRITABLE, Call
from agent_hub.merging.policy import ProofLost

REPO = "invented-org/invented-core"
ORG = "0197a2ce-0000-7000-8000-000000000001"
HEAD, TIP = "a" * 40, "b" * 40
CALL = Call(UUID(ORG), ORG, REPO, 41, HEAD, TIP, 1, datetime(2026, 12, 31, tzinfo=UTC), UUID(ORG))


class Provider:
    """The shared provider: `answer` a status or the failure of the request, `refuse` that of the client."""

    def __init__(self, answer: int | DfxAppError = 202, refuse: DfxAppError | None = None) -> None:
        self.answer, self.refuse = answer, refuse
        self.message: str | None = None
        self.sent: list[tuple[Any, ...]] = []

    def role(self, role: str) -> Any:
        def client(operation: str, repo: str, *, tenant: str) -> Any:
            if self.refuse is not None:
                raise self.refuse
            self.sent.append((role, operation, repo, tenant))
            return SimpleNamespace(request=self.request)

        return SimpleNamespace(client=client)

    def request(self, method: str, path: str, *, json: Any, check: Callable[[], None]) -> Any:
        check()
        self.sent.append((method, path, json))
        if isinstance(self.answer, DfxAppError):
            raise self.answer
        return SimpleNamespace(status=self.answer, message=self.message)


def _holds() -> None:
    """The check of an order that still holds."""


def _send(
    provider: Provider | None, *, decides: bool = True, reaches: bool = True, check: Callable[[], None] = _holds
) -> str | None:
    seen = SimpleNamespace(decides=lambda _repo: decides, reaches=lambda _repo: reaches)
    scope: Any = SimpleNamespace(seen=lambda: seen)
    return base_writer.sender(lambda: provider, scope)(CALL, check)


def test_an_order_that_holds_no_more_is_not_sent_and_the_caller_learns_why() -> None:
    provider = Provider()

    def lost() -> None:
        raise ProofLost("base_mismatch")

    with pytest.raises(ProofLost, match="base_mismatch"):
        _send(provider, check=lost)
    assert provider.sent == [("coordinator", "pull.base", REPO, ORG)]  # the client alone, no request


def test_the_one_call_pins_the_judged_head() -> None:
    provider = Provider()
    assert _send(provider) is None
    assert provider.sent == [
        ("coordinator", "pull.base", REPO, ORG),
        ("PUT", f"/repos/{REPO}/pulls/41/update-branch", {"expected_head_sha": HEAD}),
    ]


@pytest.mark.parametrize(
    ("status", "said"),
    [
        *((200, None), (202, None), (500, None), (502, None)),
        *((403, UNWRITABLE), (404, UNWRITABLE), (422, REFUSED)),
        *((401, UNSENT), (409, UNSENT), (429, UNSENT)),
    ],
)
def test_what_githubs_answer_says(status: int, said: str | None) -> None:
    assert _send(Provider(status)) == said


@pytest.mark.parametrize(
    ("status", "message", "said"),
    [
        (422, "expected head sha didn't match current head ref.", MOVED),
        (422, "merge conflict between base and head", REFUSED),
        (403, "expected head sha didn't match current head ref.", UNWRITABLE),
    ],
)
def test_a_head_that_moved_is_told_from_a_conflict_by_githubs_message(status: int, message: str, said: str) -> None:
    provider = Provider(status)
    provider.message = message
    assert _send(provider) == said


@pytest.mark.parametrize(
    ("failure", "said"),
    [
        (DfxAppError("timeout"), None),
        (DfxAppError("unreachable"), None),
        (DfxAppError("invalid_answer"), None),
        (DfxAppError("rate_limited", 403), UNSENT),
        (DfxAppError("rate_limited", 429), UNSENT),
        (DfxAppError("unauthorized", 401), UNSENT),
        (DfxAppError("timeout", unsent=True), UNSENT),
        (DfxAppError("throttled", unsent=True), UNSENT),
        (DfxAppError("permission_missing", unsent=True), UNWRITABLE),
    ],
)
def test_only_a_call_that_provably_wrote_nothing_is_tried_again(failure: DfxAppError, said: str | None) -> None:
    assert _send(Provider(failure)) == said


@pytest.mark.parametrize(("code", "said"), [("throttled", UNSENT), ("permission_missing", UNWRITABLE)])
def test_a_client_that_is_refused_sent_nothing(code: str, said: str) -> None:
    provider = Provider(refuse=DfxAppError(code))
    assert _send(provider) == said
    assert provider.sent == []


def test_a_provider_or_scope_that_is_not_there_yet_is_asked_again_and_one_out_of_reach_is_not() -> None:
    provider = Provider()
    assert _send(None) == UNSENT
    assert _send(provider, decides=False) == UNSENT
    assert _send(provider, reaches=False) == UNWRITABLE
    assert provider.sent == []
