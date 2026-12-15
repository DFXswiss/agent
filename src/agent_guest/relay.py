"""Which agent program a session runs and what its model access may be (ADR-1027, ADR-538 section 3).

ADR-1027 admits two agent programs next to the first one: ``codex-app-server`` (provider family ``openai``) and
``antigravity-cli`` (family ``google``). Owner decision of 2026-12-14 (ADR-1027 and ADR-538 as amended): the second
program runs exactly like the first - its gateway takes the relay form where the runner provisions it and otherwise
the direct form, a plaintext credential of its family that the gateway injects on the program's route
(``relay_gateway``); the key or login token never reaches the program's sandbox. ``antigravity-cli`` stays relay-only.
This module holds the guest's rules of that choice of form (the runner and the hub choose; the guest only checks):

* ``PROGRAMS`` - program -> ``Program`` (family, relay-only, the wire of its direct form); ``program_of(name)`` raises
  ``RelayError("request_invalid")`` for an unknown name: a session never runs another program than it was started
  with (no fallback, ADR-1027).
* ``refuse_plaintext(family, body)`` - a relay-only family takes only the relay form of the provisioning (``relay``,
  the session grant sealed to the boot key, ``relay_grant``): every field of a plaintext provider credential
  (``PLAINTEXT_FIELDS``) and a body without ``relay`` is refused (``RelayError("plaintext_refused")``). A plaintext
  body of any other family must name exactly that family's wire (``wire``: none for the first program,
  ``openai-responses`` for the second), so a credential of one family never reaches another family's route: a key of
  the second program's family is never sent to the first program's upstream and the other way round
  (``RelayError("wire_mismatch")``).
* ``access_check(program, access)`` - a relay-only program with access kind ``subscription`` is
  ``combination_unavailable`` detail ``relay``; every relay-only program is the same while the gateway has no relay
  upstream (``relay_upstream``). A program with a direct form starts with either access kind: its subscription token
  stays with the gateway like the first program's (security exception kept, owner decision of 2026-12-14).

Pure module, standard library only.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

CLAUDE_CODE = "claude-code"
CODEX_APP_SERVER = "codex-app-server"
ANTIGRAVITY_CLI = "antigravity-cli"
UNAVAILABLE = "combination_unavailable"
"""The failure of a session whose combination cannot run here (ADR-1027): detail ``device_runtime``, ``credential``,
``relay`` or ``feature_off``."""
DETAIL_RELAY = "relay"
DETAIL_DEVICE_RUNTIME = "device_runtime"
DETAIL_SUBAGENTS, DETAIL_PROFILE, DETAIL_RESTORE = "subagents", "profile", "restore"
"""What a further program does not run yet (ADR-1027 section 13, the hub's ``combinations.limit``)."""
PLAINTEXT_FIELDS = frozenset({"upstream_base_url", "auth_header", "auth_value", "extra_headers", "wire"})
"""Fields of a plaintext provider credential (``guest/session-credential.request.json``)."""
OPENAI_RESPONSES = "openai-responses"
"""The wire of the second program's direct form (``wires.WIRES["openai"]``)."""


class RelayError(ValueError):
    """A program or provisioning the guest refuses; ``code`` and, for ``combination_unavailable``, ``detail``."""

    def __init__(self, code: str, detail: str | None = None) -> None:
        super().__init__(code if detail is None else f"{code}:{detail}")
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class Program:
    name: str
    family: str
    relay_only: bool
    wire: str | None = None
    """The wire a plaintext provisioning of the program's direct form names (None: the first program's, which names
    none)."""


PROGRAMS: Mapping[str, Program] = {
    CLAUDE_CODE: Program(CLAUDE_CODE, "claude", relay_only=False),
    CODEX_APP_SERVER: Program(CODEX_APP_SERVER, "openai", relay_only=False, wire=OPENAI_RESPONSES),
    ANTIGRAVITY_CLI: Program(ANTIGRAVITY_CLI, "google", relay_only=True),
}
RELAY_FAMILIES = frozenset(program.family for program in PROGRAMS.values() if program.relay_only)
DIRECT_WIRES: Mapping[str, str | None] = {
    program.family: program.wire for program in PROGRAMS.values() if not program.relay_only
}
"""Family -> the wire its plaintext provisioning names (``refuse_plaintext``)."""


def program_of(name: object) -> Program:
    """The program of a session; absent (``None``) is the first program, anything unknown is refused."""
    if name is None:
        return PROGRAMS[CLAUDE_CODE]
    found = PROGRAMS.get(name) if isinstance(name, str) else None
    if found is None:
        raise RelayError("request_invalid")
    return found


def refuse_plaintext(family: str, body: Mapping[str, Any]) -> None:
    """``plaintext_refused`` for a provisioning of a relay-only family that is not the relay form (module docstring):
    any plaintext credential field, and a body without ``relay`` (the session grant of ``relay_grant``);
    ``wire_mismatch`` for a plaintext body of another family that does not name exactly its family's wire."""
    if family in RELAY_FAMILIES and (PLAINTEXT_FIELDS & set(body) or "relay" not in body):
        raise RelayError("plaintext_refused")
    if "relay" in body and PLAINTEXT_FIELDS & set(body):
        raise RelayError("plaintext_refused")  # the relay form carries no provider credential, for any family
    if "relay" not in body and body.get("wire") != DIRECT_WIRES.get(family):
        raise RelayError("wire_mismatch")


def relay_upstream() -> bool:
    """The gateway of this guest has the central relay as upstream (``relay_gateway.FORWARD``, the relay form of
    ``relay_grant``): always, since the relay of ADR-538 section 3a is part of this guest."""
    return True


def access_check(program: Program, access: str) -> None:
    """``combination_unavailable`` detail ``relay`` for a relay-only program that cannot reach its model through the
    relay here (module docstring); nothing for the first program."""
    if not program.relay_only:
        return
    if access == "subscription" or not relay_upstream():
        raise RelayError(UNAVAILABLE, DETAIL_RELAY)
