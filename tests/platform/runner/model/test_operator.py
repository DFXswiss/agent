"""U-RUN-model: the operator's pool of a daemon (KOR-69, ADR-538; 05-runner.md sections 1.3, 10.1, 10.2): the format of
an access token, the organizations the verified platform log lets use the pool, and that no representation shows a
token. The pool holds shared subscriptions only: a token file is no entry (ADR-538). It chooses, blocks and defers
nothing (ADR-818 section 10).
"""

from __future__ import annotations

import uuid
from types import SimpleNamespace
from typing import Any, cast

import pytest

from agent_runner.login import setup_token
from agent_runner.model import operator
from agent_runner.model.operator import Entry, Pool

ORG = "0b9c6a52-4a35-4c1e-9d8e-8f3a0e8d5b11"
MARKER = "OPERATORMARKER"


def token(n: int = 1) -> str:
    return operator.TOKEN_PREFIX + "01-" + f"{MARKER}{n:04d}" + "a1B2_c3-D4" * 3


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def test_the_token_format_is_the_one_of_the_subscription_login() -> None:
    assert operator.TOKEN_RE.pattern == setup_token.TOKEN_RE.pattern
    assert operator.parse_token(token().encode() + b"\n") == token()
    assert operator.parse_token(b"  " + token().encode() + b"\r\n") == token()
    for bad in (
        b"",
        b"sk-" + b"ant-ort01-" + b"x" * 40,  # a refresh token is not an access token
        token().encode() + b"\n" + token(2).encode(),  # two lines
        token().encode() + b" trailing",
        token().encode()[:-1] + b"\xff",
        operator.TOKEN_PREFIX.encode() + b"01-" + b"a" * operator.MAX_BYTES,
    ):
        assert operator.parse_token(bad) is None


def test_the_verified_platform_log_alone_decides_who_uses_the_pool() -> None:
    """ADR-079 section 3: the latest `org_operator_subscriptions` of an organization in the verified platform log
    decides; without a verified log or an entry nobody uses the pool, whatever the environment of the device says."""
    pool = Pool()
    granted, revoked = ORG, str(uuid.uuid4())
    assert not pool.allows(granted)  # no verified log yet
    subscribed = {granted: True, revoked: False}
    state = SimpleNamespace(operator_subscribed=lambda org: subscribed.get(org, False))
    pool.platform = lambda: cast(Any, state)
    assert pool.allows(granted)
    assert not pool.allows(revoked)
    assert not pool.allows(None)
    assert not pool.allows(str(uuid.uuid4()))


def test_the_platform_state_comes_from_the_daemons_book(monkeypatch: pytest.MonkeyPatch) -> None:
    assert operator.platform_of(SimpleNamespace())() is None
    state = cast(Any, object())
    monkeypatch.setattr(operator, "book_for", lambda context: SimpleNamespace(platform_state=state))
    assert operator.platform_of(SimpleNamespace(identity=object()))() is state


def test_the_settings_of_the_token_files_make_no_pool() -> None:
    """A device whose environment still names a directory of token files has no pool of its own (ADR-538)."""
    config = SimpleNamespace(operator_subscription_dir="/pool", operator_subscription_orgs=(ORG,))
    context = SimpleNamespace(config=config, identity=object())
    assert operator.pool_for(context) is None
    assert operator.ensure(context) is None
    pool = Pool()
    setattr(context, operator.ATTRIBUTE, pool)
    assert operator.ensure(context) is pool


def test_no_representation_shows_a_token() -> None:
    pool = Pool(shared={"sub-a": Entry((0, 0, 1, 0), token())})
    assert MARKER not in repr(pool) + repr(pool.shared)
    assert "<redacted>" in repr(pool.shared["sub-a"])
