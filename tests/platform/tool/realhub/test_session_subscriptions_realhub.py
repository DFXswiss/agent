"""Which Claude subscription served each session, with the agent tool on the real hub (ADR-103 section 5; the owner's
bug of 2026-12-04): `session show` and `task usage` name the own subscription that served a session as `subscriptions
list` names it, another person's by its owner, and `none` with the access for a session on no subscription;
`subscriptions usage` lists every session per person with its task's title and narrows to one session or task; a
person who does not read the task gets nothing of it."""

from __future__ import annotations

from datetime import timedelta

from agent_hub.subscriptions.outbox import slot_of
from tests.platform.hub.orgs.support import new_id
from tests.platform.hub.subscriptions.outcome_support import seen

from .support import RealHub, pair, person, run_ok
from .test_replaced_agent_realhub import account_of, further_subscription


def _session(real: RealHub, task: str, access: str, tokens: int) -> str:
    """A session of the task on `access` with usage counters of `tokens` input tokens."""
    session, now = new_id(), real.harness.clock()
    with real.harness.pool.connection() as connection, connection.transaction():
        connection.execute(
            "INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, depth, state, created_at, model_access)"
            " SELECT %s, id, org_id, wg_id, owner_id, 0, 'working', %s, %s FROM hub.task WHERE id = %s",
            (session, now - timedelta(minutes=30), access, task),
        )
        connection.execute(
            "INSERT INTO hub.usage_counter (session_id, requests, input_tokens, cost_micro_usd, cost_basis,"
            " updated_at) VALUES (%s, 1, %s, 0, 'subscription_equivalent', %s)",
            (session, tokens, now),
        )
    return session


def _served(real: RealHub, record: str, *, owner: str, user: str, session: str, tokens: int) -> None:
    """`tokens` input tokens of `user` on `record` in `session` in the current five-minute slot (as the outbox
    handler adds them, `agent_hub.subscriptions.outbox`)."""
    with real.harness.pool.connection() as connection, connection.transaction():
        connection.execute(
            "INSERT INTO hub.subscription_usage (credential_id, owner_id, user_id, org_id, session_id, slot, requests,"
            " input_tokens, output_tokens, cache_read_tokens, cache_write_tokens) SELECT %s, %s, %s, org_id, id,"
            " %s, 1, %s, 0, 0, 0 FROM hub.session WHERE id = %s",
            (record, owner, user, slot_of(real.harness.clock()), tokens, session),
        )


def test_every_session_names_its_subscriptions(real: RealHub) -> None:
    ada = person(real, "Ada")
    pair(real, ada)
    org = str(
        run_ok(ada.tool, "org", "create", "--session-vm-cpus", "4", "--name", "Acme", "--display-name", "Ada")["org_id"]
    )
    account = account_of(ada)
    try:
        team = further_subscription(account, "for the reviews")  # its address is sealed for the organization as well
    finally:
        account.close()
    seen(real.harness)  # no device measures it here, and only a record with an outcome is listed
    wg = str(run_ok(ada.tool, "wg", "create", "--session-vm-cpus", "4", "--org", org, "--name", "Research")["wg_id"])
    task = str(run_ok(ada.tool, "task", "capture", "--wg", wg, "--title", "Quota study")["task_id"])
    ada_id = ada.id
    on_team = _session(real, task, "subscription", 1000)
    _served(real, team, owner=ada_id, user=ada_id, session=on_team, tokens=800)
    on_key = _session(real, task, "api_key", 50)

    shown = run_ok(ada.tool, "session", "show", "--session", on_team)["subscriptions"]
    assert (shown["access"], shown["unattributed_tokens"]) == ("subscription", 200)
    assert (shown["now"]["subscription_id"], shown["now"]["name"], shown["now"]["own"]) == (team, "Team", True)
    [served] = shown["served"]
    assert (served["name"], served["tokens"], served["token_share"], served["requests"]) == ("Team", 800, 0.8, 1)
    other = run_ok(ada.tool, "session", "show", "--session", on_key)["subscriptions"]
    assert (other["now"], other["access"], other["served"], other["unattributed_tokens"]) == ("none", "api_key", [], 50)

    usage = run_ok(ada.tool, "task", "usage", "--task", task)
    rows = {row["session_id"]: row["subscriptions"] for row in usage["sessions"]}
    # the decision of the model access is the session's alone (ADR-818 section 8): the hub never decided for these
    # sessions, so `session show` says none, and the rows of the task's usage carry no such field
    assert shown["decision"] is None
    assert rows[on_team] == {key: value for key, value in shown.items() if key != "decision"}
    assert rows[on_key]["now"] == "none"

    overview = run_ok(ada.tool, "subscriptions", "usage", "--period", "week")
    [entry] = [item for item in overview["subscriptions"] if item["subscription_id"] == team]
    # the sessions come for one subscription, never for all of them at once (ADR-103 section 8)
    assert (entry["people"][0]["sessions"], entry["people"][0]["by_session"]) == (1, None)
    [entry] = run_ok(ada.tool, "subscriptions", "usage", "--period", "week", "--subscription", team)["subscriptions"]
    [mine] = entry["people"]
    [row] = mine["by_session"]
    assert (row["session_id"], row["task_id"], row["readable"], row["title"], row["tokens"]) == (
        on_team,
        task,
        True,
        "Quota study",
        800,
    )
    narrowed = run_ok(ada.tool, "subscriptions", "usage", "--period", "week", "--task", task, "--session", on_team)
    assert [item["subscription_id"] for item in narrowed["subscriptions"]] == [team]
    elsewhere = run_ok(ada.tool, "subscriptions", "usage", "--period", "week", "--session", on_key)
    assert elsewhere["subscriptions"] == []

    bob = person(real, "Bob")
    pair(real, bob)
    code, refused = bob.tool.run("session", "show", "--session", on_team)
    assert (code, refused.get("hub_error")) == (1, "not_found")
    assert run_ok(bob.tool, "subscriptions", "usage", "--period", "week", "--session", on_team)["subscriptions"] == []
