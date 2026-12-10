"""U-HUB-loki (ADR-775 section 2): the Cloudflare Access service token in front of the log store.

`AGENT_HUB_LOKI_ACCESS_CLIENT_ID` and `AGENT_HUB_LOKI_ACCESS_CLIENT_SECRET` come together or not at all, and only with
the login at the log store; with them every request of `loki.query` carries `CF-Access-Client-Id` and
`CF-Access-Client-Secret`, without them none does. Neither value is printed, named in an error or stored by the hub.
"""

from __future__ import annotations

import json
from dataclasses import replace

import pytest

from agent_hub.config import ConfigError, LokiAccess, LokiLogin, load_config
from tests.platform.hub.conftest import hub_environ
from tests.platform.hub.loki.support import PASSWORD, URL, USER, Logs, LogStore

CLIENT_ID = "0123456789abcdef0123456789abcdef.access"
CLIENT_SECRET = "double-secret-of-the-access-token-5b1e"
LOGIN = {"AGENT_HUB_LOKI_URL": "https://logs.example.com", "AGENT_HUB_LOKI_PASSWORD": "p"}


def run_one_query(logs: Logs) -> dict[str, str]:
    """A released workgroup, an accepted query of a session and its one request to the store: the request's headers."""
    logs.released()
    _, session = logs.session()
    operation = logs.accepted(session)
    assert logs.answer(operation, session)["outcome"] == "ok"
    [(_, _, _, headers)] = logs.store.requests
    return headers


def stored(logs: Logs) -> str:
    """Everything the hub keeps of a query: its audit, its row in hub.log_query and the operation."""
    return json.dumps(
        logs.desk.rows(
            "SELECT (SELECT json_agg(a) FROM hub.audit a), (SELECT json_agg(q) FROM hub.log_query q),"
            " (SELECT json_agg(o) FROM hub.operation o)"
        ),
        default=str,
    )


def test_without_the_token_no_access_header(logs: Logs, store: LogStore) -> None:
    # both settings unset (the login of the fixture has no token): today's request, no Access header
    headers = run_one_query(logs)
    assert "cf-access-client-id" not in headers
    assert "cf-access-client-secret" not in headers
    assert headers["accept"] == "application/json"


def test_with_the_token_every_request_carries_both_headers(logs: Logs, store: LogStore) -> None:
    state = logs.ops.hub.app.state
    access = LokiAccess(client_id=CLIENT_ID, client_secret=CLIENT_SECRET)
    state.hub = replace(state.hub, config=replace(state.hub.config, loki=LokiLogin(URL, USER, PASSWORD, access)))
    headers = run_one_query(logs)
    assert headers["cf-access-client-id"] == CLIENT_ID
    assert headers["cf-access-client-secret"] == CLIENT_SECRET
    assert headers["authorization"].startswith("Basic ")
    # neither value is stored: not in the audit, the query's row or the operation
    kept = stored(logs)
    assert CLIENT_ID not in kept
    assert CLIENT_SECRET not in kept


def test_a_refusal_of_the_store_hides_the_token(logs: Logs, store: LogStore) -> None:
    # a store (or the proxy in front of it) that echoes the token in a 400: the session reads the message without it
    state = logs.ops.hub.app.state
    access = LokiAccess(client_id=CLIENT_ID, client_secret=CLIENT_SECRET)
    state.hub = replace(state.hub, config=replace(state.hub.config, loki=LokiLogin(URL, USER, PASSWORD, access)))
    store.status = 400
    store.body = f"parse error, headers {CLIENT_ID} {CLIENT_SECRET}".encode()
    logs.released()
    _, session = logs.session()
    operation = logs.accepted(session)
    found = logs.answer(operation, session)
    assert found["outcome"] == "failed"
    assert found["code"] == "params_invalid"
    assert CLIENT_ID not in found["message"]
    assert CLIENT_SECRET not in found["message"]
    assert "[hidden] [hidden]" in found["message"]
    kept = stored(logs)
    assert CLIENT_ID not in kept
    assert CLIENT_SECRET not in kept


def test_the_token_settings() -> None:
    found = load_config(
        hub_environ(
            None,
            **LOGIN,
            AGENT_HUB_LOKI_ACCESS_CLIENT_ID=CLIENT_ID,
            AGENT_HUB_LOKI_ACCESS_CLIENT_SECRET=CLIENT_SECRET,
        )
    ).loki
    assert found is not None
    assert found.access == LokiAccess(client_id=CLIENT_ID, client_secret=CLIENT_SECRET)
    for value in (CLIENT_ID, CLIENT_SECRET):
        assert value not in repr(found)
        assert value not in repr(found.access)
    plain = load_config(hub_environ(None, **LOGIN)).loki
    assert plain is not None
    assert plain.access is None


@pytest.mark.parametrize(
    ("overrides", "message"),
    [
        ({**LOGIN, "AGENT_HUB_LOKI_ACCESS_CLIENT_ID": CLIENT_ID}, "must be set together"),
        ({**LOGIN, "AGENT_HUB_LOKI_ACCESS_CLIENT_SECRET": CLIENT_SECRET}, "must be set together"),
        (
            {"AGENT_HUB_LOKI_ACCESS_CLIENT_ID": CLIENT_ID, "AGENT_HUB_LOKI_ACCESS_CLIENT_SECRET": CLIENT_SECRET},
            "need AGENT_HUB_LOKI_URL and AGENT_HUB_LOKI_PASSWORD",
        ),
        (
            {
                **LOGIN,
                "AGENT_HUB_LOKI_ACCESS_CLIENT_ID": "id with space",
                "AGENT_HUB_LOKI_ACCESS_CLIENT_SECRET": CLIENT_SECRET,
            },
            "AGENT_HUB_LOKI_ACCESS_CLIENT_ID must be 1 to 256 printable ASCII characters without spaces",
        ),
        (
            {
                **LOGIN,
                "AGENT_HUB_LOKI_ACCESS_CLIENT_ID": CLIENT_ID,
                "AGENT_HUB_LOKI_ACCESS_CLIENT_SECRET": "secret\n",
            },
            "AGENT_HUB_LOKI_ACCESS_CLIENT_SECRET must be 1 to 256 printable ASCII characters without spaces",
        ),
    ],
)
def test_token_settings_the_hub_refuses(overrides: dict[str, str], message: str) -> None:
    # exactly one of the pair, the pair without a login, or a value that cannot travel in a header: the hub does not
    # start, and the error names the variables and the rule, never a value
    with pytest.raises(ConfigError, match=message) as error:
        load_config(hub_environ(None, **overrides))
    for value in (CLIENT_ID, CLIENT_SECRET, "id with space", "secret\n"):
        assert value not in str(error.value)
