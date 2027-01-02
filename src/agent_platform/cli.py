"""The command line of `agent-platform` (11-agent-access.md sections 8.1 and 8.4).

Every command prints exactly one JSON object on stdout at its end (`{"ok": true, ...}` or
`{"ok": false, "error", "next", ...}`), exit code 0 or 1; progress goes to stderr without secrets. Argument errors
and `--help` are JSON as well. A top-level handler turns every unexpected failure into `{"ok": false, "error":
"internal"}` without a traceback. Secret inputs (an invitation link, an API key, a request body) come from stdin or
the environment, never from the command line.

In session mode (`AGENT_PLATFORM_RELAY`, `relay.py`) the commands of `relay.refused_in_session` are refused with
`not_in_session` before anything else, and every command runs with the relay as its transport to the hub.
"""

from __future__ import annotations

import argparse
import json
import os
import socket
import sys
from collections.abc import Mapping, Sequence
from typing import Any, TextIO

from agent_platform import (
    __version__,
    alone,
    attention,
    automerge,
    claude,
    coordinatordefault,
    diagnose,
    grouping,
    handling,
    lookup,
    mainagents,
    membership,
    modelaccess,
    monitors,
    names,
    ordertodos,
    orgname,
    orgs,
    ownlogins,
    refusals,
    registry,
    relay,
    remote,
    rules,
    session,
    sessions,
    subscriptions,
    taskci,
    tasks,
    tickets,
    trust,
    upkeep,
    vmsize,
    weblinks,
)
from agent_platform.account import Account
from agent_platform.commands import (
    Context,
    Handler,
    Help,
    Parser,
    Tree,
    Work,
    text_argument,
    trimmed,
    with_account,
)
from agent_platform.credentials import is_email, put_record, valid_body
from agent_platform.creds import subscription_summary
from agent_platform.errors import PlatformError
from agent_platform.pairing import guard_existing, pair, register, replace_options
from agent_platform.state import Home
from agent_platform.subaddresses import OwnAddresses, add_stored, token_address
from agent_runner.crypto.identity import account_code, format_account_code
from agent_runner.quota import program_account
from agent_runner.subscription_kinds import BY_FAMILY, SUBSCRIPTION_KINDS

METHODS = ("GET", "POST", "PUT", "PATCH", "DELETE")
# `claude connect` and `claude sync`: summary, example, search words, next step.
CLAUDE_DOCS = {
    "connect": (
        "store this computer's Claude subscription login for the user's tasks",
        "agent-platform claude connect",
        "abo abonnement anmeldung hinterlegen speichern subscription login store",
        "agent-platform claude service install",
    ),
    "sync": (
        "store the local Claude login again if it changed",
        "agent-platform claude sync",
        "abgleichen aktualisieren erneuern abo refresh update resync subscription",
        "",
    ),
}


# --- commands ---


def _message(args: argparse.Namespace, context: Context, *, stdin_taken: bool = False) -> str | None:
    """`--message <text>` or `--message -` (stdin): the requester's personal message (rule E-28), trimmed; stdin only
    when nothing else is read from it (`invalid_argument`)."""
    if args.message is None:
        return None
    if args.message != "-":
        return str(args.message).strip()
    if stdin_taken:
        raise PlatformError("invalid_argument")
    return context.read_stdin().strip()


def cmd_register(args: argparse.Namespace, context: Context) -> dict[str, Any]:
    from_env = context.environ.get("AGENT_PLATFORM_INVITE", "")
    message = _message(args, context, stdin_taken=not from_env)
    link = from_env or context.read_stdin()
    if not link.strip():
        raise PlatformError("invalid_argument")
    if args.own_account:
        if args.remote or args.replace_pending or message is not None:
            raise PlatformError("invalid_argument")
        return alone.register_own(
            context.home,
            invite=link,
            display_name=args.display_name,
            name=args.name,
            host=args.host,
            root_key=args.platform_root_key,
            replace=args.replace,
            reason=args.reason,
        )
    if args.platform_root_key is not None:
        raise PlatformError("invalid_argument")
    if args.replace_pending and not args.remote:
        raise PlatformError("invalid_argument")
    reason = guard_existing(context.home, args.replace, args.reason)
    if args.remote:
        result = remote.start_register(
            context.home,
            invite=link,
            display_name=args.display_name,
            name=args.name,
            host=args.host,
            replace=args.replace_pending,
            message=message,
            reason=reason,
        )
    else:
        result = register(
            context.home,
            context.environ,
            invite=link,
            display_name=args.display_name,
            name=args.name,
            host=args.host,
            message=message,
            reason=reason,
        )
    return {**result, "display_name": args.display_name.strip()}


def _with_display_name(result: dict[str, Any], context: Context) -> dict[str, Any]:
    account = Account.open(context.home)
    try:
        result["display_name"] = account.display_name()
    except PlatformError as error:
        refusals.not_read("display_name", error)  # the pairing itself is complete
        result["display_name"] = None
    finally:
        account.close()
    return result


def cmd_pair(args: argparse.Namespace, context: Context) -> dict[str, Any]:
    replacing = args.replace or args.reason is not None
    if args.session:
        plain = args.hub is None and not (args.remote or args.replace_pending or args.wait or args.no_browser)
        if not plain or args.return_code is not None or args.message is not None or replacing:
            raise PlatformError("invalid_argument")
        if args.handover:
            return session.handover(context.home, context.read_stdin())
        return session.start(context.home, context.read_stdin())
    if args.handover:
        raise PlatformError("invalid_argument")
    if args.wait:
        if args.hub is not None or args.remote or args.replace_pending or args.message is not None or replacing:
            raise PlatformError("invalid_argument")
        result = remote.wait(context.home, return_code=args.return_code, timeout=args.timeout)
        connected = result["state"] == "connected" and result["kind"] == "pair"
        return _with_display_name(result, context) if connected else result
    if args.hub is None or args.return_code is not None or args.timeout != remote.WAIT_DEFAULT_S:
        raise PlatformError("invalid_argument")
    if (args.remote and args.no_browser) or (args.replace_pending and not args.remote):
        raise PlatformError("invalid_argument")
    # never a silent replacement of this computer's pairing (ADR-082 section 9.14)
    reason = guard_existing(context.home, args.replace, args.reason)
    if args.remote:
        return remote.start_pair(
            context.home,
            hub=args.hub,
            name=args.name,
            host=args.host,
            replace=args.replace_pending,
            message=_message(args, context),
            reason=reason,
        )
    result = pair(
        context.home,
        context.environ,
        hub=args.hub,
        name=args.name,
        host=args.host,
        browser=not args.no_browser,
        message=_message(args, context),
        reason=reason,
    )
    return _with_display_name(result, context)


def _subscription_row(account: Account, record: subscriptions.OwnRecord, addresses: OwnAddresses) -> dict[str, Any]:
    """An own subscription of any registered kind in `status`: what it is, its login (`creds.subscription_summary`) and
    whom it serves; the last two are null for a record that does not open or whose body its kind does not allow
    (`OwnRecord.login`)."""
    header, listed, body = record.header or {}, record.row or {}, record.login()
    row = {
        "id": record.id,
        "kind": record.kind,
        "version": header.get("version", listed.get("version")),
        "epoch": header.get("epoch", listed.get("epoch")),
        "updated_at": listed.get("updated_at"),
        **dict.fromkeys(("token_kind", "expires_at", "email", "use")),
    }
    if body is not None:
        login = subscription_summary(addresses, header, body)
        row |= {"token_kind": login.pop("origin"), **login, "use": record.shown(account)}
    record.clear()
    return row


def cmd_status(account: Account, args: argparse.Namespace, context: Context) -> dict[str, Any]:
    if [args.overview, args.attention, args.steps].count(True) > 1:
        raise PlatformError("invalid_argument")
    if args.overview:
        return attention.overview(account, args.org)
    if args.attention:
        return attention.status(account, args.org)
    if args.org is not None:
        raise PlatformError("invalid_argument")
    if args.steps:
        return attention.steps(account)
    me = account.me()
    credentials = [
        {key: item.get(key) for key in ("kind", "version", "epoch", "updated_at")}
        for item in account.call("GET", "/v1/me/credentials").get("credentials", [])
        if isinstance(item, dict) and item.get("kind") not in SUBSCRIPTION_KINDS
    ]
    stored: dict[str, dict[str, Any]] = {}  # filled by the one read of the list, before the first record
    own, addresses = subscriptions.own_records(account, SUBSCRIPTION_KINDS, stored), OwnAddresses(account, stored)
    credentials += [_subscription_row(account, record, addresses) for record in own]
    devices = account.call("GET", "/v1/me/devices").get("devices", [])
    return {
        "hub": account.origin,
        "agent_id": account.agent_id,
        "identity": account.mode,
        "user_id": account.user_id,
        "account_code": format_account_code(account_code(account.user_id, account.user_pub)),
        "display_name": account.display_name(),
        "settings": me.get("settings"),
        "orgs": orgs.org_list(account)["orgs"],
        # the orgs that wait for the person's confirmation (ADR-082 section 9.1 as amended, `org catch-up --trust`)
        "unconfirmed_orgs": trust.pending(account),
        "credentials": credentials,
        "devices": devices,
    }


def cmd_api(account: Account, args: argparse.Namespace, context: Context) -> dict[str, Any]:
    method = args.method.upper()
    if method not in METHODS or not args.path.startswith("/"):
        raise PlatformError("invalid_argument")
    body: object | None = None
    if args.body is not None:
        text = context.read_stdin() if args.body == "-" else args.body
        try:
            body = json.loads(text)
        except ValueError:
            raise PlatformError("invalid_argument") from None
    return {"answer": account.call(method, args.path, body)}


def cmd_guide(args: argparse.Namespace, context: Context) -> dict[str, Any]:
    return lookup.guide(args.topic)


def cmd_search(args: argparse.Namespace, context: Context) -> dict[str, Any]:
    return lookup.search(build_parser(), " ".join(args.query))


def cmd_claude_connect(account: Account, args: argparse.Namespace, context: Context) -> dict[str, Any]:
    return claude.connect(account, context.environ, replace=args.replace, only_changed=False)


def cmd_claude_sync(account: Account, args: argparse.Namespace, context: Context) -> dict[str, Any]:
    return claude.connect(account, context.environ, replace=args.replace, only_changed=True)


def cmd_claude_watch(args: argparse.Namespace, context: Context) -> dict[str, Any]:
    if args.interval < 1 or (args.iterations is not None and args.iterations < 1):
        raise PlatformError("invalid_argument")

    def round_upkeep(account: Account) -> None:
        upkeep.sync(account)
        # the personal rules of the Claude Code sessions of this computer follow the stored ones (ADR-344)
        rules.refresh(account, context.environ)

    return claude.watch(
        lambda: context.account(args),
        context.environ,
        interval=args.interval,
        iterations=args.iterations,
        upkeep=round_upkeep,
    )


def cmd_service_install(args: argparse.Namespace, context: Context) -> dict[str, Any]:
    account = context.account(args)
    try:
        claude.preflight(account, context.environ)  # HOT-39: no service for an organization's subscription
    finally:
        account.close()
    return claude.install_service(context.environ, args.interval, not args.no_load)


def cmd_service_remove(args: argparse.Namespace, context: Context) -> dict[str, Any]:
    return claude.remove_service(context.environ, not args.no_load)


def cmd_setup_token(account: Account, args: argparse.Namespace, context: Context) -> dict[str, Any]:
    return claude.setup_token(account, context.environ, context.home, args.email)


def cmd_settings_set(account: Account, args: argparse.Namespace, context: Context) -> dict[str, Any]:
    """`settings set`: `PUT /v1/me/settings` with the given options over the stored settings. `--theme` is the
    theme of the web client (ADR-906 section 10, work package WM-04): the hub takes it whether its feature
    `work_management` is on or off (owner decision of 2026-12-18), so the tool asks for no switch; a hub from before
    that decision refuses it while the feature is off (the hub's `400 request_invalid` at `/theme`). Without
    the option the body names no theme and the hub keeps the stored one. `--subagent-model <model-id|default>` is the
    model of the person's subagents (ADR-1032, `modelaccess.subagent_body`): `default` clears it (like the main
    agent), without the option the hub keeps the stored one; a model the hub does not offer for the access preference
    is `invalid_argument` `model_unknown`, whose next step names `agent-platform models`."""
    subagents = modelaccess.subagent_body(args.subagent_model)
    current = account.me().get("settings")
    settings = dict(current) if isinstance(current, dict) else {}
    body: dict[str, Any] = {
        "model_access": args.model_access or settings.get("model_access") or "auto",
        "model_id": settings.get("model_id") if args.model is None else (args.model or None),
        "locale": args.locale or settings.get("locale") or "en",
    }
    fallback = modelaccess.fallback_body(settings, args.fallback, args.fallback_platform)
    if fallback is not None:
        body["fallback"] = fallback
    if args.theme is not None:
        body["theme"] = args.theme
    body.update(subagents)
    try:
        return {"settings": account.call("PUT", "/v1/me/settings", body)}
    except PlatformError as error:
        raise modelaccess.model_refusal(error, modelaccess.SUBAGENT_POINTER) from None


API_KEY_KINDS = {"claude": "anthropic_api_key", "openai": "openai_api_key"}
"""The own API key record of each provider family `credentials set-api-key --family` stores: the first program's and
the second program's, both under the owner's `CK` (the owner decision of 2026-12-14, ADR-1027)."""


def _printable(text: str) -> str:
    """A key or token read from stdin: printable ASCII without spaces, 1 to 4096 characters."""
    value = text.strip()
    if not value or not all("!" <= char <= "~" for char in value) or len(value) > 4096:
        raise PlatformError("invalid_argument")
    return value


def cmd_set_api_key(account: Account, args: argparse.Namespace, context: Context) -> dict[str, Any]:
    kind = API_KEY_KINDS[getattr(args, "family", None) or "claude"]
    key = _printable(context.read_stdin())
    return {**put_record(account, kind, {"key": key}), "kind": kind}


def cmd_set_subscription(account: Account, args: argparse.Namespace, context: Context) -> dict[str, Any]:
    """`credentials set-subscription`: the token of a subscription login (stdin) as the owner's primary record of its
    provider, `--family` (`TOKEN_WRITERS`), or without one in the own record of the same account
    (`agent_platform.ownlogins`)."""
    kind = BY_FAMILY[args.family].kind
    try:
        return {**TOKEN_WRITERS[args.family](account, args, context), "kind": kind}
    except PlatformError as error:
        add_stored(error, kind=kind)  # the login is stored when only addresses are due
        raise


def _set_long_token(account: Account, args: argparse.Namespace, context: Context) -> dict[str, Any]:
    """The first agent program's long-lived token, as `claude setup-token` stores the one it makes: it names no account
    and no expiry, so `--email` is required and `--expires-at` refused."""
    if args.expires_at is not None:
        raise PlatformError("invalid_argument", reason="token_expiry")
    return claude.store_token(account, context.environ, args.email, lambda: _printable(context.read_stdin()))


def _set_program_token(account: Account, args: argparse.Namespace, context: Context) -> dict[str, Any]:
    """The token of the second agent program's login, with
    `--expires-at` when the login names an expiry, as the owner's `openai_subscription` record under `CK`. The token
    names its account's address; `--email` names it for a token that does not, and without both nothing is sent
    (`email_required`, ADR-1892 section 6e). Without a primary record it goes into the own record of the same account,
    as one of the first program (`ownlogins.store_token`). The account the token names goes with it (`account_ref`,
    `agent_runner.quota.program_account.ref_of`), so the hub refuses one that already is a subscription of the user's
    organization, as for the first program; a hub from before 2026-12-27 takes the field for the first program alone,
    and the token is then stored without it. The answer names the record and whom it serves by the body this write
    sealed (`credentials.Told`), as the one of every other provider."""
    kind = "openai_subscription"
    body: dict[str, Any] = {"token": _printable(context.read_stdin())}
    if args.expires_at is not None:
        body["expires_at"] = args.expires_at
    if not valid_body(kind, body):
        raise PlatformError("invalid_argument")
    if args.email is not None and not is_email(args.email):
        raise PlatformError("invalid_argument", reason="email")
    if token_address(body["token"]) is None:
        if args.email is None:
            raise PlatformError("invalid_argument", reason="email_required")
        body["email"] = args.email
    ref = program_account.ref_of(body)
    try:
        return ownlogins.store_token(account, kind, body, account_ref=ref, verified="email" not in body)
    except PlatformError as error:
        if error.fields.get("hub_error") == claude.DUPLICATE:
            raise PlatformError(claude.DUPLICATE) from None
        raise


TOKEN_WRITERS: dict[str, Work] = {"claude": _set_long_token, "openai": _set_program_token}
"""What stores a token entered by hand, by the provider family of the registry (`agent_runner.subscription_kinds`)."""


def cmd_org_list(account: Account, args: argparse.Namespace, context: Context) -> dict[str, Any]:
    return orgs.org_list(account)


def cmd_org_create(account: Account, args: argparse.Namespace, context: Context) -> dict[str, Any]:
    return orgs.org_create(account, args.name, args.display_name, args.session_vm_cpus)


def cmd_org_show(account: Account, args: argparse.Namespace, context: Context) -> dict[str, Any]:
    # opening an org writes the user's own name into it if it has none there (ADR-073); a refused write leaves the view
    # whole and is named in `refused`
    try:
        own_name = names.ensure_own_name(account, args.org)
    except PlatformError as error:
        refusals.refuse("own_name", error, org_id=args.org)
        own_name = "failed"
    # an admin's opening names a default workgroup still called "Default" like the org, and a private org still called
    # "Private" (or after a new own name) "Privat <own name>", once (orgname.py)
    try:
        org_names = orgname.ensure_names(account, args.org)
    except PlatformError as error:
        refusals.refuse("org_names", error, org_id=args.org)
        org_names = "failed"
    shown = orgs.org_show(account, args.org)
    unique = orgs.name_fields(orgs.own_entry(account, args.org) or {})  # the name of its links (ADR-2813)
    return {**shown, **unique, "own_name": own_name, "org_names": org_names}


def cmd_org_rename(account: Account, args: argparse.Namespace, context: Context) -> dict[str, Any]:
    return orgname.org_rename(account, args.org, args.name)


def cmd_org_invite(account: Account, args: argparse.Namespace, context: Context) -> dict[str, Any]:
    if args.name is not None:
        orgs.display_name(args.name)
    wgs = orgs.parse_wgs(args.wg)
    created = orgs.org_invite(account, args.org, args.role, wgs, args.expires_hours, message=_message(args, context))
    return names.invite_named(account, args.org, created, args.name)


def cmd_org_join(account: Account, args: argparse.Namespace, context: Context) -> dict[str, Any]:
    link = context.environ.get("AGENT_PLATFORM_INVITE", "") or context.read_stdin()
    if not link.strip():
        raise PlatformError("invalid_argument")
    return orgs.org_join(account, link, args.display_name)


def cmd_wg_list(account: Account, args: argparse.Namespace, context: Context) -> dict[str, Any]:
    return orgs.wg_list(account, args.org)


def cmd_wg_create(account: Account, args: argparse.Namespace, context: Context) -> dict[str, Any]:
    return orgs.wg_create(account, args.org, args.name, args.session_vm_cpus)


def cmd_org_admit(account: Account, args: argparse.Namespace, context: Context) -> dict[str, Any]:
    return names.admit_named(account, args.org, args.user, role=args.role, wgs=orgs.parse_wgs(args.wg), name=args.name)


def cmd_org_member_name(account: Account, args: argparse.Namespace, context: Context) -> dict[str, Any]:
    return names.member_name(account, args.org, args.user, args.name)


def cmd_org_invitees(account: Account, args: argparse.Namespace, context: Context) -> dict[str, Any]:
    return orgs.org_invitees(account, args.org)


def cmd_wg_grant(account: Account, args: argparse.Namespace, context: Context) -> dict[str, Any]:
    return membership.wg_grant(account, args.wg, args.user, args.access, args.history)


def cmd_wg_placement(account: Account, args: argparse.Namespace, context: Context) -> dict[str, Any]:
    per_task = None if args.vm_per_task is None else args.vm_per_task == "on"
    return orgs.wg_placement(account, args.wg, args.auto, vm_per_task=per_task, session_vm_cpus=args.session_vm_cpus)


def cmd_wg_logs(account: Account, args: argparse.Namespace, context: Context) -> dict[str, Any]:
    enabled = True if args.on else False if args.off else None
    return orgs.wg_logs(account, args.wg, enabled, args.before, args.limit)


def cmd_wg_agent_default(account: Account, args: argparse.Namespace, context: Context) -> dict[str, Any]:
    """`wg agent-default show|set` (ADR-1027, `orgs.wg_agent_default`): `set` names the combination, `show` none."""
    return orgs.wg_agent_default(
        account,
        args.wg,
        program=getattr(args, "program", None),
        family=getattr(args, "family", None),
        access=getattr(args, "access", None),
        model=getattr(args, "model", None),
    )


def cmd_device_assign(account: Account, args: argparse.Namespace, context: Context) -> dict[str, Any]:
    if args.org is not None:
        return orgs.device_assign_org(account, args.org, args.device)
    if args.device is not None:
        raise PlatformError("invalid_argument")
    return orgs.device_assign(account, args.wg)


def _list_query(args: argparse.Namespace) -> tasks.ListQuery:
    """The state, ticket filters, order and title search of `task list`."""
    return tasks.ListQuery(
        state=args.state,
        filters=sessions.dashboard_filters(args),
        order=args.order or "activity",
        search=args.search or "",
    )


def cmd_task_list(account: Account, args: argparse.Namespace, context: Context) -> dict[str, Any]:
    query = _list_query(args)
    if args.org is not None and (args.state in attention.CATEGORIES or args.state in attention.OVERVIEWS):
        # the org's situation view by attention category (KOR-39), or one overview of its open tasks (HOME-COUNTS)
        if args.by_person or args.group_by or query != tasks.ListQuery(state=args.state):
            raise PlatformError("invalid_argument")
        limit = attention.LIST_DEFAULT if args.limit is None else args.limit
        return attention.task_list(account, args.org, args.state, mine=args.mine, limit=limit)
    if args.mine or (args.by_person and (args.org is not None or args.group_by)):
        raise PlatformError("invalid_argument")
    listed = _task_list(account, args, query)
    # `--org` answers with the resolved organizations of the dashboard, `--wg` with the org of its workgroup
    orgs_of = [str(org) for org in listed.get("organizations") or [listed["org_id"]]]
    how = grouping.grouping(account, orgs_of, args.group_by, args.topic)
    return grouping.grouped(account, listed, how)


def _task_list(account: Account, args: argparse.Namespace, query: tasks.ListQuery) -> dict[str, Any]:
    """`task list --org` (the dashboard of one organization) or `task list --wg`."""
    if args.org is not None:
        # every readable workgroup of the org with the filters: the task dashboard of one org (ADR-108)
        dashboard = sessions.Dashboard(
            org=args.org,
            state=query.state,
            search=query.search,
            filters=query.filters,
            order=query.order,
        )
        return sessions.task_overview(account, dashboard)
    listed = tasks.task_list(account, args.wg, query)
    return mainagents.by_person(account, listed) if args.by_person else listed


def _mode_arguments(sub: argparse.ArgumentParser) -> None:
    """`--mode` and `--no-coordinator` of `task create` (ADR-098 section 3, ADR-1417 addendum "The chosen default")."""
    sub.add_argument(
        "--mode",
        action="append",
        help="a working mode to switch on with the task (`modes list`), repeatable; none by default, except"
        " coordinator while the organization's setting names it (`org task-handling`, default_modes;"
        " --no-coordinator leaves it out)",
    )
    sub.add_argument(
        "--no-coordinator",
        action="store_true",
        help="leave out the mode coordinator that task create names while the organization's default_modes has it"
        " (ADR-1417)",
    )


def cmd_task_create(account: Account, args: argparse.Namespace, context: Context) -> dict[str, Any]:
    """`task create`; with `--id` (the `task_id` a failed attempt names) a repetition never creates a second task: the
    hub refuses the new sealing under a known ID (`id_conflict`), and the task an earlier attempt created is the
    answer (`tasks.existing_task`). `--monitor [INTERVAL]` is `--mode monitor`, and its interval, checked before
    anything is sent, is set once the task exists (`monitors.set_interval`, ADR-940 section 1). `--handling`
    (ADR-1012) is checked, and the hub's switch asked, before anything is written (`handling.chosen`); without it no
    handling is sent, and the hub applies the organization's preselection. `--todo` (repeatable) names the task's first
    to-dos, checked and with the hub's switch `task_todos` asked before anything is written (`ordertodos.chosen`)."""
    modes = args.mode
    interval = None
    if args.monitor is not None:
        modes = monitors.with_monitor(args.mode)
        interval = monitors.interval_seconds(args.monitor) if args.monitor else None
    listed = ordertodos.chosen(account, args.todo)  # checked, then the switch asked, before anything is written
    chosen = handling.chosen(account, args.handling, handling.STARTED)
    given = automerge.with_auto_merge(modes, args.auto_merge)
    try:
        named = coordinatordefault.with_coordinator(account, args.wg, given, args.no_coordinator)
        created = tasks.task_create(
            account,
            args.wg,
            text_argument(args, context),
            args.device,
            args.vm,
            auto=args.auto,
            github_identity=args.github_identity,
            modes=named.modes,
            task=args.id,
            model_id=args.model,
            blobs=tasks.attached(account, args.attach) if args.attach else None,
            handling=chosen,
            early_compaction=not args.no_early_compaction,
            # the coordinator default never fails a creation that succeeds without it (`coordinatordefault`)
            optional_mode=coordinatordefault.optional(given, named.modes),
            todos=listed,
        )
        created = coordinatordefault.warned(created, named)
    except PlatformError as error:
        created = _created_before(account, args, error)
    return created if interval is None else monitors.set_interval(account, created, interval)


def _created_before(account: Account, args: argparse.Namespace, error: PlatformError) -> dict[str, Any]:
    """A refused `task create` / `task capture` with `--id`: on `id_conflict` (an earlier attempt created the task, its
    answer was lost) the task that exists (`tasks.existing_task`); every other failure stands."""
    if args.id is None or error.fields.get("hub_error") != "id_conflict":
        raise error
    refusals.settled(error)  # the task exists: the act was done by the earlier attempt
    return tasks.existing_task(account, args.wg, args.id)


def _ticket(args: argparse.Namespace, context: Context) -> tickets.Ticket:
    """The ticket fields of `task capture` / `task edit`; `--description -` reads stdin."""
    description = None if args.description is None else text_argument(args, context, "description")
    return tickets.Ticket(
        title=args.title,
        description=description,
        github_org=args.github_org,
        github_repo=args.repo,
        urgency=args.urgency,
        assignee=args.assignee,
        topic=args.topic,
        new_topic=args.new_topic,
        status=getattr(args, "status", None),
        fields=tuple(args.field or ()),
        labels=tuple(args.label or ()),
        unlabels=tuple(getattr(args, "unlabel", None) or ()),
    )


def cmd_task_capture(account: Account, args: argparse.Namespace, context: Context) -> dict[str, Any]:
    """`task capture`; with `--id` a repetition never captures a second task, as `task create --id`. `--handling` takes
    only `todo` (ADR-1012), checked with the hub's switch before anything is written; without it nothing is sent (the
    hub stores a captured task as `todo`). `--todo` as with `task create` (`ordertodos.chosen`)."""
    listed = ordertodos.chosen(account, args.todo)
    chosen = handling.chosen(account, args.handling, handling.CAPTURED)
    try:
        return tickets.task_capture(
            account,
            args.wg,
            _ticket(args, context),
            args.id,
            chosen,
            todos=listed,
            early_compaction=not args.no_early_compaction,
        )
    except PlatformError as error:
        return _created_before(account, args, handling.refusal(error))


def cmd_task_edit(account: Account, args: argparse.Namespace, context: Context) -> dict[str, Any]:
    return tickets.task_edit(account, args.task, _ticket(args, context))


def cmd_task_start(account: Account, args: argparse.Namespace, context: Context) -> dict[str, Any]:
    chosen = handling.chosen(account, args.handling, handling.STARTED)
    text = None if args.text is None else text_argument(args, context)
    return tickets.task_start(account, args.task, text, args.model, chosen)


def cmd_task_replies(account: Account, args: argparse.Namespace, context: Context) -> dict[str, Any]:
    return tickets.task_replies(account, args.task, args.after, args.wait)


def cmd_topic_list(account: Account, args: argparse.Namespace, context: Context) -> dict[str, Any]:
    return tickets.topic_list(account, args.org)


def cmd_topic_create(account: Account, args: argparse.Namespace, context: Context) -> dict[str, Any]:
    return tickets.topic_create(account, args.org, args.name, args.topic)


def cmd_task_prompt(account: Account, args: argparse.Namespace, context: Context) -> dict[str, Any]:
    if args.cancel is not None:
        if args.text is not None or args.approve or args.decline or args.file or args.attach:
            raise PlatformError("invalid_argument")
        return tasks.prompt_withdraw(account, args.task, args.cancel)
    decision = "approve" if args.approve else "decline" if args.decline else None
    text = None if args.text is None else text_argument(args, context)
    blobs = tasks.attached(account, args.attach) if args.attach else None
    return tasks.task_prompt(account, args.task, tasks.answer_text(decision, text), args.file, blobs)


def cmd_task_attachment(account: Account, args: argparse.Namespace, context: Context) -> dict[str, Any]:
    return tasks.task_attachment(account, args.task, args.object, args.output)


def cmd_task_queue(account: Account, args: argparse.Namespace, context: Context) -> dict[str, Any]:
    return tasks.task_queue(account, args.task)


def cmd_task_show(account: Account, args: argparse.Namespace, context: Context) -> dict[str, Any]:
    return tasks.task_show(account, args.task, args.limit, args.before)


def cmd_task_follow(account: Account, args: argparse.Namespace, context: Context) -> dict[str, Any]:
    return tasks.task_follow(account, args.task, args.after, args.wait)


def cmd_task_ci(account: Account, args: argparse.Namespace, context: Context) -> dict[str, Any]:
    return taskci.task_ci(
        account, args.task, job=args.job, run=args.run, log=args.log, limit=args.limit, before=args.before
    )


def cmd_task_wait(account: Account, args: argparse.Namespace, context: Context) -> dict[str, Any]:
    return tasks.task_wait(account, args.task, args.timeout)


def cmd_diagnose(account: Account, args: argparse.Namespace, context: Context) -> dict[str, Any]:
    return diagnose.diagnose(account, args.task)


# --- parser ---


def writing(work: Work) -> Handler:
    """A command that writes into an org or stores a credential (and `status`): inside `upkeep.around`."""
    return with_account(work, upkeep.around)


MESSAGE_HELP = "a personal message shown where the request is approved (one line, up to 500 characters), or - for stdin"
SESSION_VM_CPUS_HELP = (
    "the cores of the workgroup's session VM, one of " + ", ".join(str(cpus) for cpus in vmsize.SIZES) + " (ADR-1085)"
)
MODEL_HELP = (
    "the task's model, a model ID of `agent-platform models` (default: the organization's role model of the task's"
    " handling while task handling is on, else the model of your settings)"
)
STARTED_HELP = (
    "how the task is handled: session (one session works on it) or orchestrator (a main session that writes no code"
    " and coordinates subagents); default: the hub applies the organization's (`org task-handling`)"
)


def _credential_commands(tree: Tree) -> None:
    """The group `credentials`: the own API key and the token of the subscription login of each provider family, records
    under the owner's `CK`."""
    credentials = tree.group("credentials", "credential records")
    sub = tree.add(
        credentials,
        "set-api-key",
        writing(cmd_set_api_key),
        "store an API key (stdin): Anthropic's, or with --family openai OpenAI's",
        example="printf '%s' \"$KEY\" | agent-platform credentials set-api-key",
        words="anthropic-schlüssel schlüssel hinterlegen speichern store openai codex",
    )
    sub.add_argument(
        "--family",
        choices=sorted(API_KEY_KINDS),
        default="claude",
        help="the provider family of the key: claude (Anthropic, default) or openai (OpenAI)",
    )
    sub = tree.add(
        credentials,
        "set-subscription",
        writing(cmd_set_subscription),
        "store the token of your Claude or ChatGPT subscription login (stdin)",
        example=(
            "printf '%s' \"$TOKEN\" | agent-platform credentials set-subscription --family claude "
            "--email me@example.com"
        ),
        words="abo anmeldung login token hinterlegen speichern store anthropic claude openai codex chatgpt",
    )
    sub.add_argument(
        "--family",
        choices=sorted(TOKEN_WRITERS),
        required=True,
        help="the provider family of the login: claude (a token of `claude setup-token`) or openai (ChatGPT)",
    )
    sub.add_argument(
        "--expires-at", help="the token's expiry (YYYY-MM-DDTHH:MM:SS.mmmZ) when a ChatGPT login names one"
    )
    sub.add_argument(
        "--email", help="the account's e-mail address; required for claude and when a ChatGPT token names none"
    )


def _account_commands(tree: Tree) -> None:
    sub = tree.add(
        tree.commands,
        "pair",
        cmd_pair,
        "connect this agent to the user's account (--remote: from another computer, e.g. over SSH)",
        common=False,
        example='agent-platform pair --hub https://agent.dfx.swiss --name "Claude Code"',
        words=(
            "koppeln verbinden anmelden konto login connect link account remote ssh server anderer computer fern "
            "another"
        ),
        then="agent-platform status",
    )
    sub.add_argument("--hub")
    sub.add_argument("--name", default="Claude Code")
    sub.add_argument("--host", default=(socket.gethostname().split(".")[0] or "computer")[:64])
    sub.add_argument("--no-browser", action="store_true")
    sub.add_argument("--remote", action="store_true", help="the agent runs on another computer than the browser")
    sub.add_argument("--replace-pending", action="store_true", help="delete a pending remote pairing first")
    replace_options(sub)
    sub.add_argument("--wait", action="store_true", help="finish the pending remote pairing")
    sub.add_argument("--return-code", help="with --wait: the code the page showed the user")
    sub.add_argument("--timeout", type=int, default=remote.WAIT_DEFAULT_S, help="with --wait: seconds (0-600)")
    sub.add_argument("--message", help=MESSAGE_HELP)
    sub.add_argument("--session", action="store_true", help=argparse.SUPPRESS)
    sub.add_argument("--handover", action="store_true", help=argparse.SUPPRESS)
    sub = tree.add(
        tree.commands,
        "register",
        cmd_register,
        "a new account through an invitation (link on stdin)",
        common=False,
        example='printf \'%s\' "<invitation link>" | agent-platform register --display-name "<your user\'s name>" '
        '--name "Claude Code"',
        words=(
            "registrieren konto einladungslink allein ohne mensch eigenes signup sign up new account invitation own "
            "alone"
        ),
        then="agent-platform status",
    )
    sub.add_argument("--display-name", required=True)
    sub.add_argument("--name", default="Claude Code")
    sub.add_argument("--host", default=(socket.gethostname().split(".")[0] or "computer")[:64])
    sub.add_argument("--remote", action="store_true", help="the agent runs on another computer than the browser")
    sub.add_argument("--replace-pending", action="store_true", help="delete a pending remote pairing first")
    replace_options(sub)
    sub.add_argument("--message", help=MESSAGE_HELP)
    sub.add_argument("--own-account", action="store_true", help="an account of this agent alone: no user, no passkey")
    sub.add_argument("--platform-root-key", help="with --own-account: platform root key (b64u) instead of the hub's")
    sub = tree.add(
        tree.commands,
        "status",
        writing(cmd_status),
        "the account as the agent sees it",
        example="agent-platform status",
        words=(
            "zustand konto überblick lage entscheidung offene tasks anzahl in arbeit wartet frage kein agent account"
            " overview whoami state situation attention decision open count in progress waiting no agent"
            " mir zugewiesene tasks offene schritte tasks assigned to me open steps"
        ),
        then="agent-platform org list",
    )
    sub.add_argument("--attention", action="store_true", help="the situation: counters, decisions and stuck tasks")
    sub.add_argument(
        "--overview",
        action="store_true",
        help="the open tasks in three numbers: in progress, waiting for a person, no agent (every organization)",
    )
    sub.add_argument(
        "--steps",
        action="store_true",
        help="the tasks assigned to your user, the most urgent and longest waiting first",
    )
    sub.add_argument("--org", help="with --attention or --overview: only this organization")
    sub = tree.add(
        tree.commands,
        "api",
        with_account(cmd_api),
        "a signed request to any route",
        example="agent-platform api GET /v1/me",
        words="schnittstelle anfrage route request endpoint http raw call",
    )
    sub.add_argument("method")
    sub.add_argument("path")
    sub.add_argument("--body", help="JSON body, or - to read it from stdin")
    sub = tree.add(
        tree.commands,
        "guide",
        cmd_guide,
        "the short start for AI agents, or one topic of the full guide",
        common=False,
        example="agent-platform guide --topic connect",
        words="anleitung hilfe einstieg handbuch thema help manual topic start docs documentation",
        then="agent-platform search <word>",
    )
    sub.add_argument("--topic", help="a topic of the full guide (see topics), or all")
    sub = tree.add(
        tree.commands,
        "search",
        cmd_search,
        "find the command for a task: purpose, call, example and next step of the best matches",
        common=False,
        example='agent-platform search "invite a person"',
        words="suchen finden nachschlagen befehl wie find lookup command how which",
    )
    sub.add_argument("query", nargs="+", help="words in English or German")
    settings = tree.group("settings", "user settings")
    sub = tree.add(
        settings,
        "set",
        with_account(cmd_settings_set),
        "PUT /v1/me/settings",
        example="agent-platform settings set --model-access subscription",
        words=(
            "einstellungen modell sprache abo ausweichen erschöpft dfx-zugang immer so preferences model language "
            "locale configure fallback exhausted darstellung design hell dunkel dunkelmodus theme appearance light "
            "dark mode subagent subagenten hauptagent subagents main agent"
        ),
    )
    sub.add_argument(
        "--theme",
        choices=["system", "light", "dark"],
        help="the theme of the web client: light, dark, or system (follow the device)",
    )
    sub.add_argument("--model-access", choices=["auto", "subscription", "api_key", "platform"])
    sub.add_argument("--model", help="model ID of the main agent ('' clears it)")
    sub.add_argument(
        "--subagent-model",
        metavar="MODEL|default",
        help="model ID for the subagents your main agents start without a model of their own, or default (like them)",
    )
    sub.add_argument("--locale", choices=["de", "en"])
    sub.add_argument(
        "--fallback",
        choices=["on", "off"],
        help="when the own subscription is used up, continue on DFX access (charged; default off, ADR-081)",
    )
    sub.add_argument(
        "--fallback-platform",
        choices=["on", "off"],
        help="when the organization's subscriptions are used up, continue on DFX access over OpenRouter (default on)",
    )
    _credential_commands(tree)
    sub = tree.add(
        tree.commands,
        "diagnose",
        with_account(cmd_diagnose),
        "why a task does not start",
        example="agent-platform diagnose --task <task_id>",
        words="fehlersuche warum startet nicht problem hängt debug why stuck troubleshoot",
    )
    sub.add_argument("--task")


def _attach_argument(sub: argparse.ArgumentParser) -> None:
    """`--attach REF` of `task create` and `task prompt` (ADR-908, `tasks.attached`)."""
    sub.add_argument(
        "--attach",
        action="append",
        metavar="REF",
        help="pass on a file attached to a prompt: its path attachments/<event_id>/<n>-<name> as the receiving session"
        " sees it (default: of the hosted orchestrator's own task, e.g. a picture sent over Telegram), or"
        " <task_id>:attachments/<event_id>/<n>; repeatable, at most 10 in all",
    )


def _task_commands(tree: Tree) -> None:
    group = tree.group("task", "tasks (sealed and opened on this computer)")
    sub = tree.add(
        group,
        "list",
        with_account(Account.keeping(Account.reading(cmd_task_list))),
        "tasks of a workgroup, or of an org by attention",
        example="agent-platform task list --wg <wg_id> [--state open|closed]",
        words=(
            "aufgabenliste aufgaben liste arbeitsgruppe titel hängt läuft nach person verantwortlich tasks all stuck"
            " running needs-decision by person responsible"
        ),
        then="agent-platform task show --task <task_id>",
        trim="first",
    )
    where = sub.add_mutually_exclusive_group(required=True)
    where.add_argument("--wg", help="the tasks of a workgroup (--state open|closed)")
    where.add_argument(
        "--org",
        help="every readable workgroup of the org with the filters, or one category of its situation view"
        " (--state needs-decision|...|waiting|no-agent)",
    )
    sub.add_argument("--state", choices=[*tasks.STATES, *attention.CATEGORIES, *attention.OVERVIEWS])
    sub.add_argument(
        "--mine", action="store_true", help="with --org and a category or overview: only tasks the user owns"
    )
    sub.add_argument("--by-person", action="store_true", help="with --wg: grouped by the responsible person")
    _filter_arguments(sub)
    _ticket_commands(tree, group)
    sub = tree.add(
        group,
        "create",
        writing(cmd_task_create),
        "a new task with its first prompt",
        example="agent-platform task create --wg <wg_id> --text -  < prompt.txt",
        words="beauftragen aufgabe auftrag starten anlegen neu start job new order",
        then=f"agent-platform task follow --task <task_id> {weblinks.REPORT}",
    )
    sub.add_argument("--wg", required=True, help="the workgroup ID (`wg list --org <org_id>`, `status`)")
    sub.add_argument("--text", required=True, help="the prompt, or - to read it from stdin")
    choice = sub.add_mutually_exclusive_group()
    choice.add_argument(
        "--device", help="platform operators only: prefer this device (another one when it cannot take the task)"
    )
    choice.add_argument("--auto", action="store_true", help="let the platform choose (the default)")
    sub.add_argument("--vm", help="platform operators only: and this VM of the workgroup there (needs --device)")
    sub.add_argument("--github-identity", help="the task's GitHub identity (from `github accounts`; default automatic)")
    _mode_arguments(sub)
    sub.add_argument(
        "--auto-merge",
        action="store_true",
        help="short for --mode auto_merge: the platform merges the task's pull requests once every condition holds"
        " (only when your user asks for it; never into staging or main, never a protected path)",
    )
    sub.add_argument(
        "--monitor",
        nargs="?",
        const="",
        metavar="INTERVAL",
        help="makes the new task a monitor (= --mode monitor, ADR-940); INTERVAL sets how often its check runs:"
        " seconds or 90s, 5m, 1h (60 s to 24 h; default the platform's 3 min)",
    )
    sub.add_argument("--model", help=MODEL_HELP)
    sub.add_argument("--handling", choices=handling.VALUES, help=STARTED_HELP)
    _creation_arguments(sub)
    _attach_argument(sub)
    sub = tree.add(
        group,
        "prompt",
        writing(cmd_task_prompt),
        "a further prompt, an answer or an approval",
        example='agent-platform task prompt --task <task_id> --text "…"',
        words="nachfragen anweisung nachricht antworten freigeben ablehnen schreiben message reply send follow-up"
        " approve decline",
        then="agent-platform task follow --task <task_id>",
    )
    sub.add_argument("--task", required=True)
    sub.add_argument("--text", help="the prompt (with --approve/--decline the comment), or - to read it from stdin")
    decision = sub.add_mutually_exclusive_group()
    decision.add_argument("--approve", action="store_true", help="answer an approval: Approved.")
    decision.add_argument("--decline", action="store_true", help="answer an approval: Declined.")
    sub.add_argument("--cancel", metavar="EVENT_ID", help="withdraw one's own waiting prompt (instead of --text)")
    sub.add_argument(
        "--file",
        action="append",
        metavar="PATH",
        help="attach this file or image (repeatable, at most 10; sealed here before the prompt names it)",
    )
    _attach_argument(sub)
    sub = tree.add(
        group,
        "attachment",
        with_account(cmd_task_attachment),
        "save a file attached to one of the task's prompts",
        example="agent-platform task attachment --task <task_id> --object <object_id> --output report.pdf",
        words="anhang datei bild herunterladen speichern attachment file image download save",
    )
    sub.add_argument("--task", required=True)
    sub.add_argument("--object", required=True, help="the attachment's `object` (from `task show`)")
    sub.add_argument("--output", required=True, help="the file to write (created or replaced, mode 0600)")
    sub = tree.add(
        group,
        "queue",
        with_account(cmd_task_queue),
        "the task's waiting prompts and withdrawals",
        example="agent-platform task queue --task <task_id>",
        words="warteschlange wartend zurückziehen absender queue waiting withdraw sender",
    )
    sub.add_argument("--task", required=True)
    sub = tree.add(
        group,
        "show",
        with_account(Account.keeping(cmd_task_show)),
        "a task and its chat, opened and verified",
        example="agent-platform task show --task <task_id>",
        words="gespräch chat verlauf ergebnis antwort ansehen lesen conversation result answer output read view",
        then="agent-platform task show --task <task_id> --before <next_before>",
        trim="last",
    )
    sub.add_argument("--task", required=True)
    sub.add_argument(
        "--before",
        type=int,
        help=f"next_before of the previous call: older chat events (default: the newest {tasks.SHOW_DEFAULT})",
    )
    sub = tree.add(
        group,
        "follow",
        with_account(cmd_task_follow),
        "new chat events after a position (waits)",
        example="agent-platform task follow --task <task_id> [--after <next_after>] [--wait 60]",
        words="mitverfolgen neue antworten warten live beobachten watch wait stream updates",
        then="agent-platform task follow --task <task_id> --after <next_after>",
        trim="first",
    )
    sub.add_argument("--task", required=True)
    sub.add_argument("--after", type=int, default=0, help="next_after of the previous call (0: from the start)")
    sub.add_argument("--wait", type=int, default=60, help="seconds to wait for the first new event (0-600)")
    sub = tree.add(
        group,
        "wait",
        with_account(cmd_task_wait),
        "wait until the task no longer works: its answer and pull requests in one result",
        example="agent-platform task wait --task <task_id> [--timeout 600]",
        words="abwarten fertig blockieren ergebnis abholen bis antwort da block until done finished result pull",
        then="agent-platform task follow --task <task_id> --after <next_after>",
    )
    sub.add_argument("--task", required=True)
    sub.add_argument(
        "--timeout", type=int, default=tasks.WAIT_DEFAULT_S, help="seconds to wait at most (0-3600, default 600)"
    )


def _task_ci_command(tree: Tree) -> None:
    """`task ci` (`agent_platform.taskci`; ADR-080 clarification of 2026-12-16), in the group of `_task_commands`."""
    sub = tree.add(
        tree.group("task", "tasks (sealed and opened on this computer)"),
        "ci",
        with_account(cmd_task_ci),
        "the platform's CI checks of the task's pull requests: state, exit code, failure tail",
        example="agent-platform task ci --task <task_id> --log",
        words="ci checks prüfung fehlgeschlagen rot log ausgabe warum failed red output why job check status",
        then="agent-platform task ci --task <task_id> --job <check_id>",
    )
    sub.add_argument("--task", required=True)
    sub.add_argument("--job", help="a check (ck-<12 hex>, the check_id of a ci.job audit row) or its job (j-<12 hex>)")
    sub.add_argument("--run", help="only this run (one head as the CI controller followed it)")
    sub.add_argument("--log", action="store_true", help="add the failure tail of each red check (last 8 KiB, masked)")
    sub.add_argument("--limit", type=int, help=f"ci.check events to read from the newest (default {taskci.LIMIT})")
    sub.add_argument("--before", type=int, help="next_before of the previous call: older checks")


def _creation_arguments(sub: Parser) -> None:
    """`--id`, `--todo` and `--no-early-compaction` of `task create` and `task capture`: the ID a repetition takes, the
    first to-dos of the new task (`agent_platform.ordertodos`), and the choice of its earlier compaction (ADR-5798)."""
    sub.add_argument(
        "--id",
        help="the task ID to use (a UUIDv7): the `task_id` a failed attempt names; again with it, no second task",
    )
    sub.add_argument("--todo", action="append", metavar="TEXT", help=ordertodos.TODO_HELP)
    sub.add_argument(
        "--no-early-compaction",
        action="store_true",
        help="the task's sessions compact their conversation only when their agent program does by itself, not earlier;"
        " chosen here only, kept for the whole task, and followed by its subagents (the main session of an"
        " orchestrator never compacts earlier)",
    )


def _filter_arguments(sub: Parser) -> None:
    """The filters, order and search of `task list` and `task overview` (ADR-107, ADR-108)."""
    sub.add_argument("--status", choices=tickets.STATUSES, help="only tasks with this status")
    sub.add_argument("--urgency", choices=tickets.URGENCIES, help="only tasks with this urgency (prio)")
    sub.add_argument("--assignee", help="only tasks of this person (a user ID, me, or none)")
    sub.add_argument("--topic", help="only tasks of this topic (from `topic list`, or none)")
    sub.add_argument("--github-org", help="only tasks of this GitHub organisation")
    sub.add_argument("--repo", help="only tasks of this repository (owner/name)")
    sub.add_argument("--label", help="only tasks with this label (its name or ID, `label list`)")
    sub.add_argument("--field", action="append", metavar="NAME=VALUE", help=sessions.FIELD_FILTER_HELP)
    sub.add_argument("--not-unique", action="store_true", help=sessions.NOT_UNIQUE_HELP)
    sub.add_argument("--group-by", metavar="GROUP", help=sessions.GROUP_HELP)
    sub.add_argument("--overview", choices=tickets.LIST_OVERVIEWS, help=sessions.LIST_OVERVIEW_HELP)
    sub.add_argument("--search", help="only tasks whose title contains this text (any case)")
    sub.add_argument("--order", choices=tickets.ORDERS, help="activity (default), created or urgency")


def _ticket_arguments(sub: Parser, *, edit: bool) -> None:
    """The ticket fields of `task capture` and `task edit` (ADR-107)."""
    sub.add_argument("--title", required=not edit, help="one line, at most 120 characters")
    sub.add_argument("--description", help="free text, or - to read it from stdin" + (" ('' clears)" if edit else ""))
    sub.add_argument(
        "--assignee", help="the responsible person: a user ID of the org or me" + (", none" if edit else "")
    )
    topic = sub.add_mutually_exclusive_group()
    topic.add_argument("--topic", help="a topic ID (`topic list`)" + (", or none" if edit else ""))
    topic.add_argument("--new-topic", metavar="NAME", help="create this topic and use it")
    sub.add_argument("--github-org", help="the GitHub organisation or account" + (" ('' clears)" if edit else ""))
    sub.add_argument("--repo", help="the repository owner/name" + (" ('' clears)" if edit else ""))
    sub.add_argument("--urgency", choices=tickets.URGENCIES, help="default normal" if not edit else None)
    sub.add_argument(
        "--field",
        action="append",
        metavar="NAME=VALUE",
        help="a custom field of the topic (`topic field list`), repeatable; an empty value clears it",
    )
    sub.add_argument("--label", action="append", metavar="NAME", help="add this label (`label list`), repeatable")
    if edit:
        sub.add_argument("--unlabel", action="append", metavar="NAME", help="remove this label, repeatable")
        sub.add_argument(
            "--status", choices=tickets.STATUSES, help="completed closes the task; todo/inProgress reopen it"
        )


def _ticket_commands(tree: Tree, group: Any) -> None:
    """`task capture`, `task edit`, `task start`, `topic list` and `topic create` (E-41, ADR-107)."""
    sub = tree.add(
        group,
        "capture",
        writing(Account.reading(cmd_task_capture)),
        "capture a task like a ticket, without starting an agent",
        example='agent-platform task capture --wg <wg_id> --title "Look at topic xy" --assignee me --urgency high',
        words=(
            "erfassen ticket jira notieren vormerken thema zuordnen person dringlichkeit ohne agent später capture"
            " backlog todo note assign urgency later"
        ),
        then=f"agent-platform task start --task <task_id> {weblinks.REPORT}",
    )
    sub.add_argument("--wg", required=True, help="the workgroup ID (`wg list --org <org_id>`, `status`)")
    sub.add_argument(
        "--handling",
        choices=handling.VALUES,
        help="todo: a captured task is only the task, nothing starts (the only one)",
    )
    _creation_arguments(sub)
    _ticket_arguments(sub, edit=False)
    sub = tree.add(
        group,
        "edit",
        writing(Account.reading(cmd_task_edit)),
        "change a task's status, urgency, person, topic, title, description, GitHub organisation, repository, custom"
        " fields or labels",
        example="agent-platform task edit --task <task_id> --status completed",
        words=(
            "ändern bearbeiten status erledigt zuweisen umhängen dringlichkeit thema repository feld label edit change"
            " assign done complete reopen urgency field label"
        ),
        then="agent-platform task show --task <task_id>",
    )
    sub.add_argument("--task", required=True)
    _ticket_arguments(sub, edit=True)
    sub = tree.add(
        group,
        "start",
        writing(cmd_task_start),
        "start the agent of a captured task (its first prompt; default title and description)",
        example="agent-platform task start --task <task_id>",
        words="starten agent beginnen loslegen übergeben ausführen start agent run begin hand over",
        then=f"agent-platform task follow --task <task_id> {weblinks.REPORT}",
    )
    sub.add_argument("--task", required=True)
    sub.add_argument("--text", help="the first prompt instead of title and description, or - to read it from stdin")
    sub.add_argument("--model", help=MODEL_HELP)
    sub.add_argument(
        "--handling",
        choices=handling.VALUES,
        help="session or orchestrator, changed before the start (default: the task's handling; a to-do starts as"
        " session)",
    )
    sub = tree.add(
        group,
        "replies",
        with_account(cmd_task_replies),
        "the answers on a task captured for a person: its whiteboard messages and status (waits with --wait)",
        example="agent-platform task replies --task <task_id> --after <next_after> --wait 600",
        words=(
            "antwort rückfrage person kollege absprache nachricht abwarten erreichen fragen reply answer person"
            " colleague ask agreement message wait reach"
        ),
        then="agent-platform whiteboard add --org <org_id> --task <task_id> --text -",
    )
    sub.add_argument("--task", required=True)
    sub.add_argument("--after", help="next_after of the previous call: only newer messages (default: all)")
    sub.add_argument(
        "--wait", type=int, default=0, help="seconds to wait for an answer of someone else or the close (0-3600)"
    )
    topics = tree.group("topic", "topics of captured tasks")
    sub = tree.add(
        topics,
        "list",
        with_account(cmd_topic_list),
        "the topics of an organization",
        example="agent-platform topic list --org <org_id>",
        words="themen thema liste kategorien topics topic categories labels",
        then="agent-platform task list --wg <wg_id> --topic <topic_id>",
    )
    sub.add_argument("--org", required=True)
    sub = tree.add(
        topics,
        "create",
        writing(cmd_topic_create),
        "a new topic of an organization, or a new name of one (--topic)",
        example='agent-platform topic create --org <org_id> --name "Payments"',
        words="thema anlegen umbenennen kategorie topic create rename category label",
        then="agent-platform task capture --wg <wg_id> --title … --topic <topic_id>",
    )
    sub.add_argument("--org", required=True)
    sub.add_argument("--name", required=True, help="one line, at most 100 characters")
    sub.add_argument("--topic", help="rename this topic instead of creating one")


def _claude_commands(tree: Tree) -> None:
    group = tree.group("claude", "the Claude subscription")
    for name, handler in (("connect", cmd_claude_connect), ("sync", cmd_claude_sync)):
        summary, example, words, then = CLAUDE_DOCS[name]
        sub = tree.add(group, name, writing(handler), summary, example=example, words=words, then=then)
        sub.add_argument("--replace", action="store_true", help="also replace a setup-token record")
    sub = tree.add(
        group,
        "watch",
        cmd_claude_watch,
        "sync in a loop",
        example="agent-platform claude watch [--interval 300]",
        words="schleife dauernd überwachen abo loop repeat periodic subscription",
    )
    sub.add_argument("--interval", type=int, default=claude.WATCH_INTERVAL_S)
    sub.add_argument("--iterations", type=int, help=argparse.SUPPRESS)
    service = tree.group("service", "the background sync service", group)
    sub = tree.add(
        service,
        "install",
        cmd_service_install,
        "install the user-level service",
        example="agent-platform claude service install",
        words="hintergrunddienst dienst automatisch einrichten hintergrund background daemon launchd systemd autostart",
    )
    sub.add_argument("--interval", type=int, default=claude.WATCH_INTERVAL_S)
    sub.add_argument("--no-load", action="store_true")
    sub = tree.add(
        service,
        "remove",
        cmd_service_remove,
        "remove the user-level service",
        common=False,
        example="agent-platform claude service remove",
        words="deinstallieren hintergrunddienst dienst entfernen uninstall background daemon stop",
    )
    sub.add_argument("--no-load", action="store_true")
    sub = tree.add(
        group,
        "setup-token",
        writing(cmd_setup_token),
        "run `claude setup-token` and store the token",
        example="agent-platform claude setup-token --email me@example.com",
        words="langzeittoken abo hinterlegen jahr long lived subscription year",
    )
    sub.add_argument("--email", help="required: the account's e-mail address (nothing names it for such a token)")


def _wg_create_command(tree: Tree, group: Any) -> None:
    """`wg create`: `--session-vm-cpus` is checked by the command itself (`vm_size_invalid` when it is missing or no
    size on offer, ADR-1085 D5), not by argparse."""
    sub = tree.add(
        group,
        "create",
        writing(cmd_wg_create),
        "create a workgroup",
        example='agent-platform wg create --org <org_id> --name "Research" --session-vm-cpus 4',
        words="projektgruppe arbeitsgruppe gruppe anlegen neu projekt group new project",
        then="agent-platform device assign --wg <wg_id>",
    )
    sub.add_argument("--org", required=True)
    sub.add_argument("--name", required=True)
    sub.add_argument("--session-vm-cpus", help=SESSION_VM_CPUS_HELP)


def _placement_arguments(sub: Parser) -> None:
    """The options of `wg placement`."""
    sub.add_argument("--wg", required=True)
    sub.add_argument(
        "--auto", action="store_true", help="clear an old default device (no default device is applied any more)"
    )
    sub.add_argument(
        "--vm-per-task",
        choices=["on", "off"],
        help="test workgroup: every task runs in a fresh VM of its own, deleted after the task (ADR-112)",
    )
    sub.add_argument("--session-vm-cpus", help=f"change: {SESSION_VM_CPUS_HELP} (admins of the organization)")


def _org_commands(tree: Tree) -> None:
    group = tree.group("org", "organizations")
    tree.add(
        group,
        "list",
        with_account(cmd_org_list),
        "organizations of the user",
        example="agent-platform org list",
        words="organisationen firmen teams meine organizations companies mine",
        then="agent-platform org show --org <org_id>",
        trim="first",
    )
    sub = tree.add(
        group,
        "create",
        writing(cmd_org_create),
        "create a team organization",
        example='agent-platform org create --name "Acme" --session-vm-cpus 4',
        words="gründen organisation firma anlegen neu found company new",
        then='agent-platform wg create --org <org_id> --name "Research" --session-vm-cpus 4',
    )
    sub.add_argument("--name", required=True)
    sub.add_argument("--display-name")
    sub.add_argument("--session-vm-cpus", help=SESSION_VM_CPUS_HELP)
    sub = tree.add(
        group,
        "show",
        with_account(cmd_org_show),
        "members, workgroups, invitations and their state",
        example="agent-platform org show --org <org_id>",
        words="einladungen mitglieder arbeitsgruppen details status organisation members invitations",
        trim="first",
    )
    sub.add_argument("--org", required=True)
    sub = tree.add(
        group,
        "rename",
        writing(cmd_org_rename),
        "rename an organization (admins); its default workgroup follows unless it was named otherwise",
        example='agent-platform org rename --org <org_id> --name "Acme Labs"',
        words="umbenennen organisation firma name rename organization company",
    )
    sub.add_argument("--org", required=True)
    sub.add_argument("--name", required=True)
    sub = tree.add(
        group,
        "invite",
        writing(cmd_org_invite),
        "invite a user (prints invite_link once)",
        example="agent-platform org invite --org <org_id>",
        words="einladen einladung person kollege hinzufügen add colleague link",
        then="agent-platform org show --org <org_id>",
    )
    sub.add_argument("--org", required=True)
    sub.add_argument("--role", choices=["admin", "member"], default="member")
    sub.add_argument("--wg", action="append", default=[], help="<wg_id>[:read|write], repeatable")
    sub.add_argument("--expires-hours", type=int, default=72)
    sub.add_argument("--message", help=MESSAGE_HELP)
    sub.add_argument("--name", help="the invited person's name, shown in the invitation list (ADR-073)")
    sub = tree.add(
        group,
        "admit",
        writing(cmd_org_admit),
        "admit an existing account directly (no step on its side)",
        example='agent-platform org admit --org <org_id> --user <account_code> --name "<name>" [--role admin]',
        words="aufnehmen direkt hinzufügen kontocode person add directly account code",
    )
    sub.add_argument("--org", required=True)
    sub.add_argument("--user", required=True, help="user ID or account code (XXXX-XXXX-XXXX)")
    sub.add_argument("--role", choices=["admin", "member"], default="member")
    sub.add_argument("--wg", action="append", default=[], help="<wg_id>[:read|write], repeatable")
    sub.add_argument("--name", required=True, help="the person's name: every member sees it until their own one")
    sub = tree.add(
        group,
        "member-name",
        writing(cmd_org_member_name),
        "give or change the provisional name of a member or an invitation (admins)",
        example=(
            'agent-platform org member-name --org <org_id> --user=<user_id|account code|invite_id> --name "Bob Example"'
        ),
        words="umbenennen vorläufiger name mitglied rename member provisional name",
    )
    sub.add_argument("--org", required=True)
    sub.add_argument("--user", required=True, help="user ID, account code (XXXX-XXXX-XXXX) or invitation ID")
    sub.add_argument("--name", required=True)
    sub = tree.add(
        group,
        "invitees",
        with_account(cmd_org_invitees),
        "accounts registered through your platform invitations",
        example="agent-platform org invitees [--org <org_id>]",
        words="eingeladene registriert angemeldet wer invited registered signed up who",
        then="agent-platform org admit --org <org_id> --user <account_code>",
        trim="first",
    )
    sub.add_argument("--org", help="only those that can be admitted to this organization")
    sub = tree.add(
        group,
        "join",
        writing(cmd_org_join),
        "accept an org invitation (link on stdin)",
        example="printf '%s' \"<invitation link>\" | agent-platform org join",
        words="beitreten annehmen einladung akzeptieren organisation accept invitation enter",
    )
    sub.add_argument("--display-name")
    group = tree.group("wg", "workgroups")
    sub = tree.add(
        group,
        "list",
        with_account(cmd_wg_list),
        "workgroups of an organization",
        example="agent-platform wg list --org <org_id>",
        words="arbeitsgruppen gruppen arbeitsgruppe id zugriff projekte workgroups workgroup groups access projects",
        then="agent-platform task list --wg <wg_id>",
        trim="first",
    )
    sub.add_argument("--org", required=True)
    _wg_create_command(tree, group)
    sub = tree.add(
        group,
        "grant",
        writing(cmd_wg_grant),
        "give a member access to a workgroup",
        example="agent-platform wg grant --wg <wg_id> --user <user_id> [--access read] [--history]",
        words="freigeben zugriff berechtigung mitglied gewähren arbeitsgruppe permission share give",
    )
    sub.add_argument("--wg", required=True)
    sub.add_argument("--user", required=True)
    sub.add_argument("--access", choices=["read", "write"], default="write")
    sub.add_argument("--history", action="store_true")
    sub = tree.add(
        group,
        "logs",
        writing(cmd_wg_logs),
        "production logs: release the workgroup (--on/--off, admins) and its sessions' log queries",
        example="agent-platform wg logs --wg <wg_id> --on",
        words="loki logs produktionslogs protokolle freigabe freigeben production logs release audit queries abfragen",
        then="agent-platform wg logs --wg <wg_id> --before <next_before>",
    )
    sub.add_argument("--wg", required=True)
    switch = sub.add_mutually_exclusive_group()
    switch.add_argument("--on", action="store_true", help="release the workgroup's sessions to query production logs")
    switch.add_argument("--off", action="store_true", help="withdraw the release")
    sub.add_argument("--before", help="next_before of the previous call: older log queries")
    sub.add_argument("--limit", type=int, help=f"log queries per page (default {orgs.LOGS_PAGE}, at most 200)")
    _placement_commands(tree, group)


def _agent_default_commands(tree: Tree, wg_group: Any) -> None:
    """`wg agent-default show|set` (ADR-1027): the default combination new tasks of a workgroup take."""
    group = tree.group("agent-default", "the agent program, provider family and access kind of new tasks", wg_group)
    sub = tree.add(
        group,
        "show",
        with_account(cmd_wg_agent_default),
        "the workgroup's default combination and the allowed combinations",
        example="agent-platform wg agent-default show --wg <wg_id>",
        words="agent programm anbieter familie zugang standard vorgabe kombination program provider family access"
        " default combination",
        then="agent-platform wg agent-default set --wg <wg_id> --program <program> --family <family> --access <kind>",
    )
    sub.add_argument("--wg", required=True)
    sub = tree.add(
        group,
        "set",
        writing(cmd_wg_agent_default),
        "set the default combination new tasks of the workgroup take (admins)",
        example="agent-platform wg agent-default set --wg <wg_id> --program claude-code --family claude"
        " --access subscription",
        words="agent programm anbieter zugang vorgabe setzen ändern program provider access default set change",
        then="agent-platform task create --wg <wg_id> --text -",
    )
    sub.add_argument("--wg", required=True)
    sub.add_argument("--program", required=True, help="the agent program (`agent_combinations` of `show`)")
    sub.add_argument("--family", required=True, help="the provider family")
    sub.add_argument("--access", required=True, help="the access kind")
    sub.add_argument("--model", help="the model (default: the program's default model)")


def _placement_commands(tree: Tree, wg_group: Any) -> None:
    """`wg placement` and `device assign` (ADR-075 sections 5 and 6), and `wg agent-default` (ADR-1027)."""
    _agent_default_commands(tree, wg_group)
    group = wg_group
    sub = tree.add(
        group,
        "placement",
        writing(cmd_wg_placement),
        "the workgroup's placement: automatic, and whether it is a test workgroup",
        example="agent-platform wg placement --wg <wg_id>",
        words="standard gerät vm vorgabe wählen automatisch default device choose pin placement test-workgroup"
        " eigene vm je aufgabe test workgroup own vm per task",
        then="agent-platform task create --wg <wg_id> --text -",
    )
    _placement_arguments(sub)
    group = tree.group("device", "execution devices")
    sub = tree.add(
        group,
        "assign",
        writing(cmd_device_assign),
        "assign a device to a workgroup or the whole organization",
        example="agent-platform device assign --wg <wg_id>",
        words="zuweisen gerät rechner ausführung arbeitsgruppe organisation computer execution attach organization",
        then="agent-platform task create --wg <wg_id> --text -",
    )
    target = sub.add_mutually_exclusive_group(required=True)
    target.add_argument("--wg", help="a platform device for this workgroup")
    target.add_argument("--org", help="a device for every workgroup of this organization (it holds all their keys)")
    sub.add_argument("--device", help="the device (with --org; default: the first candidate)")


def build_parser() -> Parser:
    parser = Parser(prog="agent-platform", description="The agent tool of agent.dfx.swiss (one JSON object per run).")
    parser.add_argument("--version", action="store_true", help="print the version")
    tree = Tree(parser.add_subparsers(dest="command", parser_class=Parser), upkeep.around)
    _account_commands(tree)
    _claude_commands(tree)
    _org_commands(tree)
    _task_commands(tree)
    _task_ci_command(tree)
    for module in registry.MODULES:
        module(tree)
    return parser


# --- running ---


def emit(stream: TextIO, document: Mapping[str, Any]) -> None:
    stream.write(json.dumps(document, ensure_ascii=False, sort_keys=True) + "\n")
    stream.flush()


def keys_of(environ: Mapping[str, str], agent_id: str) -> dict[str, str]:
    """`keys`: where this computer keeps the private keys of the agent a command names, when it is the connected one
    (after `pair`, `register`, `recover`, and in `status`; KOR-67)."""
    home = Home.from_env(environ)
    try:
        state = home.load()
    except (PlatformError, OSError):
        return {}
    where = home.keys_at(state.get("key_store")) if state.get("agent_id") == agent_id else None
    return {} if where is None else {"keys": where}


def execute(argv: Sequence[str], environ: Mapping[str, str], stdin: TextIO) -> dict[str, Any]:
    if environ.get(relay.RELAY_ENV) and relay.refused_in_session(argv, environ.get(relay.STAGE_ENV) or None):
        raise PlatformError("not_in_session")
    parser = build_parser()
    try:
        args = parser.parse_args(list(argv))
    except Help as shown:
        return {"ok": True, "help": shown.text}
    if args.version:
        return {"ok": True, "version": __version__}
    handler = getattr(args, "handler", None)
    if handler is None:
        return {"ok": True, "help": parser.format_help()}
    with relay.session_mode(environ), refusals.running() as ledger:
        result = handler(args, Context(environ, stdin))
    if isinstance(result.get("agent_id"), str):
        result = {**result, **keys_of(environ, result["agent_id"])}
    if args.trim is not None:
        result = trimmed(result, args.limit, args.fields, args.trim)
    return ledger.close(result)  # `ok: false` when a part of the effect was refused, whatever `--limit` cut


def run(
    argv: Sequence[str],
    environ: Mapping[str, str] | None = None,
    stdin: TextIO | None = None,
    stdout: TextIO | None = None,
) -> int:
    """Run one command; prints one JSON object and returns the exit code."""
    out = sys.stdout if stdout is None else stdout
    try:
        document = execute(argv, os.environ if environ is None else environ, sys.stdin if stdin is None else stdin)
    except PlatformError as error:
        document = error.to_json()
    except KeyboardInterrupt:
        document = PlatformError("internal", reason="interrupted").to_json()
    except Exception:
        document = PlatformError("internal").to_json()
    emit(out, document)
    return 0 if document["ok"] else 1
