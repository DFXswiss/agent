"""The review subagent of the second program for a task of the first program (ADR-1882 section 4; rule E-76).

ADR-1027 section 6 pins every session of a task to the task's combination: a subagent runs the task's program, family
and access kind. ADR-1882 makes one narrow exception, for Review 2 only: once a base's preferred Review 2 model is in
effect (`agent_hub.automerge.rules.policy.in_effect`: the release accepts its program, `agent_hub.agents.acceptance`,
and every device the hub gives gate work takes the decision, ADR-1932 section 2), a `subagent.request` of a session
of a first-program task that asks for exactly that model with the rights profile `review` gets a child that runs the
second program with its own combination (`hub.session_combination`), while the task and every other session of it
keep the task's pin.

`decide` (check H4b of `agent_hub.operations.register`, before any child or device) answers, for such a request:

- None - not such a request: the profile is not `review`, it names no model or a model that is no base's preferred
  Review 2 model, that model is not in effect - the release does not accept its program, or a device the hub gives
  gate work does not take the decision (ADR-1932 section 2 as amended on 2026-12-22,
  `agent_hub.automerge.rules.policy.in_effect`; then the hub
  decides the base's `review2_model` for Review 2, `policy.decide`, and the request takes the ordinary path, which
  refuses a model outside the task's pin) -, the switch `multi_agent` is off, or the task is pinned to another program
  than the first one (whose own subagents need no exception);
- `Refused` - such a request the hub refuses with `combination_unavailable`: the task has read production logs (ADR-775
  section 3: its sessions stay with Anthropic, so it gets no session of another provider, also not as a reviewer), or
  neither the task's organization holds a subscription of the family nor the task owner an own record of it
  (`openai_subscription`, else `openai_api_key`): nothing falls back to another model, program or credential
  (ADR-1027 decision 6);
- the `Combination` of the child: the program, its family and the access kind - the subscription where the task's
  organization holds one of the family (ADR-1882 as amended on 2026-12-21: the organization's `openai_subscription`,
  held like its Claude subscriptions, ADR-1892) - for an admin's private organization also where an organization it
  is served for holds one (ADR-1907, while the switch `admin_private_accesses` is on) - or the owner holds an own one,
  else the owner's API key.

The child is otherwise an ordinary subagent of the task (`agent_hub.operations.children.create_child`): its session's
`requested_model` is the model, the hub records it (`session.model_id`), and the review record names it (KONZEPT E-80,
`agent_runner.github.a38_models`). `pin` writes its combination in the same transaction; every place that decides for a
session reads it before the task's pin (`SESSION_PIN`): the access decision and the quota keys
(`agent_hub.models.access`, `agent_hub.models.limits`), the device state (`agent_hub.sessions.device_state`), the relay
(`agent_hub.central.relay`), the outside claims of production logs (`agent_hub.loki.service`), and the placement of the
child, which goes only to another device than its parent's that announces the program's runtime and `capacity.move`
(`agent_hub.operations.placement.device_for`, ADR-1882 amendment of 2026-12-21).
The child sees only what its parent hands it in the prompt and what its `review` profile reads; it opens no record of
the parent's family and copies no credential: its access is the organization's subscription of the family, else the
owner's own record of it, opened like that of any session of the program (`agent_hub.models.access.org_program_step`,
`program_step`).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.agents import combinations
from agent_hub.agents.combinations import Combination
from agent_hub.features import ADMIN_PRIVATE_ACCESSES, MULTI_AGENT, Switches

Connection = psycopg.Connection[Any]
PROFILE = "review"
"""The rights profile of a review subagent (`agent_hub.profiles.model.ROLE_CLASSES`)."""
FAMILY_OF = {combinations.CODEX: combinations.OPENAI}
"""The provider family of each program a preferred Review 2 model may name (`approval_policy.PREFERRED_PROGRAMS`)."""
LOGS_READ = (
    "SELECT EXISTS (SELECT 1 FROM hub.log_query q WHERE q.task_id = %s AND (q.outcome = 'ok' OR q.outcome IS NULL))"
)
"""The task has read production logs (the rule of `agent_hub.models.access.LOGS_READ`)."""
SESSION_PIN = " LEFT JOIN hub.session_combination sc ON sc.session_id = s.id"
"""The own combination of a session `s` as `sc` (module docstring): read before the task's pin."""


@dataclass(frozen=True)
class Refused:
    """A review request the hub refuses (module docstring): `combination_unavailable` with its `detail`."""

    detail: str


LOGS, CREDENTIAL = "logs_read", combinations.CREDENTIAL


_PREFERRED: dict[int, dict[str, str]] = {}
"""The preferred Review 2 models of the shipped policy with their programs, per shipped policy (`preferred_program`)."""


def preferred_program(model: str) -> str | None:
    """The program of `model` when it is the preferred Review 2 model of a base of the shipped policy, else None. The
    map is read once per shipped policy (a fact of the release, ADR-1191: no request parses the policy again); a policy
    that does not load names none."""
    from agent_hub.automerge.rules import policy  # noqa: PLC0415 - the policy module reads the GitHub app's errors

    key = id(policy.SHIPPED)
    found = _PREFERRED.get(key)
    if found is None:
        try:
            bases = list(policy.load().rule.bases.values())
        except ValueError:
            bases = []
        found = {
            base.review2_preferred: base.review2_program
            for base in bases
            if base.review2_preferred is not None and base.review2_program is not None
        }
        _PREFERRED.clear()  # one release has one map: a test's other policy replaces it
        _PREFERRED[key] = found
    return found.get(model)


def decide(
    connection: Connection,
    *,
    task_id: UUID,
    owner: UUID,
    held: Combination | None,
    profile: str | None,
    model: str | None,
    features: Switches,
    org: UUID | None = None,
) -> Combination | Refused | None:
    """The decision for a `subagent.request` (module docstring); `held` is the task's effective pin, `org` the task's
    organization, whose subscription of the family comes first (`access.org_record`)."""
    from agent_hub.automerge.rules import policy  # noqa: PLC0415 - the policy module reads the GitHub app's errors

    if profile != PROFILE or model is None or not features.enabled(MULTI_AGENT):
        return None
    program = preferred_program(model)
    if program is None or not policy.in_effect(program) or program not in FAMILY_OF:
        return None
    if held is not None and held.program != combinations.CLAUDE_CODE:
        return None
    row = connection.execute(LOGS_READ, (task_id,)).fetchone()
    if row is not None and row[0]:
        return Refused(LOGS)
    admin_on = features.enabled(ADMIN_PRIVATE_ACCESSES)
    found = _held(connection, program, FAMILY_OF[program], owner, org, admin_on=admin_on)
    return Refused(CREDENTIAL) if found is None else found


def _held(
    connection: Connection, program: str, family: str, owner: UUID, org: UUID | None, *, admin_on: bool = False
) -> Combination | None:
    """The combination of the access the reviewer runs on (module docstring): the subscription of the family when the
    task's organization holds one (ADR-1882 as amended, `access.org_record`) - for an admin's private organization
    also when an organization it is served for holds one (ADR-1907: `shared.admin_orgs` without a device, the reading
    of the views, while `admin_on`, the switch `admin_private_accesses` of the request's configuration, is on) - or the
    owner holds an own one, else the owner's API key of it; None without any of them."""
    from agent_hub.models import access  # noqa: PLC0415 - the access module imports this package
    from agent_hub.subscriptions import shared  # noqa: PLC0415 - its imports reach this package

    subscription = combinations.find(program, family, combinations.SUBSCRIPTION)
    if subscription is not None and org is not None:
        if access.org_record(connection, org, subscription.credential_kind) is not None:
            # the organization's subscription of the family, held like its Claude subscriptions (ADR-1882 as amended)
            return subscription
        admin = shared.admin_orgs(connection, org, owner, on=admin_on)
        if admin and connection.execute(access.ORG_RECORDS, (admin, subscription.credential_kind)).fetchone():
            # that of an organization the admin's private organization is served for (ADR-1907)
            return subscription
    for kind in (combinations.SUBSCRIPTION, combinations.API_KEY):
        found = combinations.find(program, family, kind)
        if found is not None and access.has_record(connection, owner, found.credential_kind):
            return found
    return None


SCOPE = frozenset(
    {
        "github.get_pull_request",
        "github.get_issue",
        "github.list_issues",
        "github.list_pull_requests",
        "github.list_commits",
        "github.list_reviews",
        "github.get_checks",
        "github.get_job_logs",
        "github.bundle",
        "github.checkout",
        "review.verdict",
        "workvm.request",
        "workvm.release",
    }
)
"""The operations a review child may register (module docstring): it reads the pull request and its code, reviews it in
a work VM and gives its verdict - nothing else. No production data (`loki.query`, `dfx.debug`), no mailbox, chat,
vault or web request, no laptop, no subagent, no write on GitHub: the profile `review` already writes nothing, and this
scope also keeps every read of production or personal data from a session of another provider (ADR-775 section 3)."""


def out_of_scope(connection: Connection, session: UUID | str, operation_type: str) -> bool:
    """Whether `session` is a review child and `operation_type` lies outside its `SCOPE` (the registration refuses it
    `rights_denied`); one lookup of the session's key, and none for a type of the scope."""
    return operation_type not in SCOPE and of_session(connection, session) is not None


def pin(connection: Connection, session: UUID, combination: Combination, model: str, now: datetime) -> None:
    """Write the child's own combination (`hub.session_combination`), once, in the transaction that creates it."""
    connection.execute(
        "INSERT INTO hub.session_combination (session_id, agent_program, provider_family, access_kind, model_id,"
        " created_at) VALUES (%s, %s, %s, %s, %s, %s)",
        (session, combination.program, combination.family, combination.kind, model, now),
    )


def of_session(connection: Connection, session: UUID | str) -> Combination | None:
    """The own combination of a session, None for every session but such a review child."""
    row = connection.execute(
        "SELECT agent_program, provider_family, access_kind FROM hub.session_combination WHERE session_id = %s",
        (session,),
    ).fetchone()
    return None if row is None else combinations.find(row[0], row[1], row[2])
