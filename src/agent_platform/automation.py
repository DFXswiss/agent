"""Automation rules in the agent tool (ADR-906 section 8; work package WM-14): `automation catalog`, `automation list`,
`automation show`, `automation save`, `automation switch`, `automation archive`, `automation runs`, and on a task
`task rule-runs`,
`task offers` and `task offer-answer`.

Every command belongs to work management and asks the hub's switch first (`agent_platform.work`). The hub holds a
rule in codes and IDs and runs it (a device decides nothing, E-76); the name and the description of a rule are the
sealed `rule.profile` of the organization, which this tool seals and opens on its computer.

- **`automation catalog`** answers the triggers, actions and fields a rule takes and the three rules the order names,
  ready to save (`--template` of `automation save`).
- **`automation list`** the rules of the organization with their names (`names_locked`: the newest profile cannot be
  opened here), `--topic` those of one topic and of the whole organization, `--archived` the archived ones; with the
  hub's figures of that scope (`figures`: switched on, switched off, archived, and `live`, the number not archived -
  null from a hub of before it; a figure out of form, outside 0 to 2001, is null too) and `full` (the organization
  holds as many rules as it may, so a new one is refused) with `full_reason` (`live`: 200 not archived, archiving one
  frees a place; `stored`: 2000 in all, which archiving cannot free); null from a hub of before them.
- **`automation show`** one rule with its name and description.
- **`automation save`** creates a rule (an admin of the organization) or replaces it (`--rule`): `--template`, or
  `--trigger` (with `--field` for `field_changed`), `--where` (the hub part of a query as JSON, `query_node`),
  `--actor`, and `--action` once per action as JSON (`{"kind": "status", "status": "completed"}`); `--topic`,
  `--disabled`, `--name` and `--description` (sealed). The rule acts with your rights; the hub checks them at every
  run. `--expected-version` names the version you read (`automation show`): a save over a newer one is the hub's
  `version_conflict` (409, `detail.expected` the stored version) and writes nothing; without it the tool sends 0 for
  a new rule and the version it reads right before the save for `--rule`.
- **`automation switch`** switches a rule alone, `--state on|off` (`POST …/switch`): nothing else of the rule is
  sent or checked again, so a rule naming a person who is no longer a member is switched like any other, and the rule
  keeps its saver. `--expected-version` as for a save; without it the version read right before the switch.
- **`automation archive`** archives a rule; it runs no more.
- **`automation runs`** the runs of a rule on the tasks of one workgroup you read (`--workgroup`), newest first, with
  the hub's `total` of them (10001: more than 10000; null from a hub of before it or out of form);
  **`task rule-runs`** those on a task.
  The history of a task names a change a rule made by the rule and the run (`agent_platform.taskhistory`).
- **`task offers`** the offers to start an agent on a task; **`task offer-answer`** answers one (`taken` - then start
  the agent with a prompt - or `dismissed`). The hub never starts an agent from a rule.

The hub's refusals of these routes keep their form (`hub_refused` with `hub_error`).
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from typing import Any
from urllib.parse import urlencode

from agent_platform import work
from agent_platform.account import Account, unverified
from agent_platform.commands import Tree
from agent_platform.errors import PlatformError
from agent_platform.eventio import open_item, post_event, seal, uuid_argument
from agent_platform.hub import segment
from agent_platform.reader import scope_events
from agent_runner.crypto.ids import uuid7
from agent_runner.crypto.log.state import ORG

KIND = "rule.profile"
NAME_RE = re.compile("[^\r\n]{1,100}")
DESCRIPTION_MAX = 2000
PAGES_MAX = 50
TRIGGERS = (
    "task_created",
    "status_changed",
    "field_changed",
    "children_done",
    "pull_opened",
    "pull_merged",
    "due_reached",
)
"""The triggers of a rule (`agent_hub.automation.catalog.TRIGGERS`; a test compares them)."""
VERSION_MAX = 1_000_000
"""The highest version of a rule (`agent_hub.automation.store.VERSION_MAX`, the CHECK `automation_rule_version` and
`expected_version` of `org-rule-put` and `org-rule-switch`; a test compares them). A topic's list of types has its own
bound (`agent_platform.issuetypes.VERSION_MAX`)."""
FULL_REASONS = ("live", "stored")
"""The bounds the hub names as `full_reason` of the rules list (`org-rules.response.json`); another value is none."""
FIGURES = ("enabled", "disabled", "archived", "live")
"""The figures of the rules list (`org-rules.response.json`, `figures`)."""
FIGURE_MAX = 2001
"""The most of each figure: the hub's `STORED_MAX` + 1, the most rows its count reads (`agent_hub.automation.store`,
the contract's `maximum`; a test compares them)."""
RUNS_TOTAL_MAX = 10_001
"""The most the hub's total of a rule's runs may be: its `RUNS_TOTAL_MAX` + 1, the most runs its count reads, which
means more than that bound (`agent_hub.automation.store`, the contract's `maximum`; a test compares them)."""


def invalid(reason: str, **fields: Any) -> PlatformError:
    return PlatformError("invalid_argument", reason=reason, **fields)


def _object(value: object) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise unverified("response_invalid")
    return value


def _path(org: str, *parts: str) -> str:
    return "/".join((f"/v1/orgs/{segment(uuid_argument(org))}", *parts))


# --- the sealed profiles ---


def _is_profile(body: object) -> bool:
    if not isinstance(body, dict) or not set(body) <= {"name", "description"}:
        return False
    name, description = body.get("name"), body.get("description", "x")
    return (
        isinstance(name, str)
        and NAME_RE.fullmatch(name) is not None
        and isinstance(description, str)
        and 1 <= len(description) <= DESCRIPTION_MAX
    )


def profiles(account: Account, org: str) -> dict[str, dict[str, Any] | None]:
    """Rule ID -> the body of its newest `rule.profile`; None: that event cannot be opened here, or its body does not
    fit the contract."""
    ring = account.keys(org)
    found: dict[str, dict[str, Any] | None] = {}
    for item in scope_events(account, org, {"kinds": KIND}):
        opened = open_item(account, org, (ORG, org), item, ring=ring)
        if opened is None:
            continue
        body = opened.get("body")
        found[str(opened["ref"])] = body if opened.get("locked") is not True and _is_profile(body) else None
    return found


def named(rule: Mapping[str, Any], found: Mapping[str, dict[str, Any] | None]) -> dict[str, Any]:
    ref = str(rule.get("rule_id"))
    body = found.get(ref)
    return {
        **rule,
        "name": None if body is None else body.get("name"),
        "description": None if body is None else body.get("description"),
        "names_locked": ref in found and body is None,
    }


# --- rules ---


def catalog(account: Account, org: str) -> dict[str, Any]:
    """`automation catalog` (module docstring)."""
    return {"org_id": org, "catalog": _object(account.call("GET", _path(org, "rule-catalog")).get("catalog"))}


def _figures(figures: dict[str, Any]) -> dict[str, Any]:
    """The hub's figures as given, each (`FIGURES`) only as a count from 0 to `FIGURE_MAX`: null when it is out of
    form, and `live`, the number of the scope's live rules, also null from a hub of before that number - never the sum
    of the tool's own."""

    def known(value: object) -> bool:
        return isinstance(value, int) and not isinstance(value, bool) and 0 <= value <= FIGURE_MAX

    return {**figures, **{name: figures.get(name) if known(figures.get(name)) else None for name in FIGURES}}


def rule_list(account: Account, org: str, *, topic: str | None = None, archived: bool = False) -> dict[str, Any]:
    """`automation list` (module docstring): every rule the filters select, newest first, with the hub's figures of
    the scope, its `full` and `full_reason` of the first page (the hub names the same on every page)."""
    params: dict[str, str] = {"limit": "200"}
    if topic is not None:
        params["topic"] = uuid_argument(topic)
    if archived:
        params["archived"] = "true"
    found: list[Any] = []
    first: dict[str, Any] | None = None
    for _ in range(PAGES_MAX):
        page = _object(account.call("GET", _path(org, "rules") + "?" + urlencode(params)))
        first = page if first is None else first
        found += [_object(item) for item in page.get("rules") or []]
        before = page.get("next_before")
        if not isinstance(before, str):
            break
        params["before"] = before
    names = profiles(account, org)
    # a hub of before the figures (a rolling deploy) names none: null, never a count of the tool's own
    told = first or {}
    figures, full, reason = told.get("figures"), told.get("full"), told.get("full_reason")
    return {
        "org_id": org,
        "figures": _figures(figures) if isinstance(figures, dict) else None,
        "full": full if isinstance(full, bool) else None,
        "full_reason": reason if reason in FULL_REASONS else None,
        "rules": [named(item, names) for item in found],
    }


def rule_show(account: Account, org: str, rule: str) -> dict[str, Any]:
    """`automation show` (module docstring)."""
    found = _object(account.call("GET", _path(org, "rules", segment(uuid_argument(rule)))).get("rule"))
    return {"org_id": org, "rule": named(found, profiles(account, org))}


def _version(account: Account, org: str, rule: str) -> int:
    """The stored version of a rule, for a save or switch without `--expected-version`: a stored rule holds 1 to
    `VERSION_MAX`, so any other answer is `response_invalid`."""
    found = _object(account.call("GET", _path(org, "rules", segment(rule))).get("rule")).get("version")
    if not isinstance(found, int) or isinstance(found, bool) or not 1 <= found <= VERSION_MAX:
        raise unverified("response_invalid")
    return found


def _json(text: str, option: str) -> Any:
    try:
        return json.loads(text)
    except (ValueError, RecursionError):
        raise invalid("json_invalid", option=option) from None


def _spec(
    account: Account,
    org: str,
    *,
    template: str | None,
    trigger: str | None,
    field: str | None,
    where: str | None,
    actor: str | None,
    actions: list[str] | None,
) -> dict[str, Any]:
    """The rule a save sends: a template of the hub's catalog, or the options."""
    if template is not None:
        templates = catalog(account, org)["catalog"].get("templates") or []
        chosen = [item for item in templates if isinstance(item, dict) and item.get("template") == template]
        if not chosen:
            raise invalid("template_unknown", template=template)
        return dict(_object(chosen[0].get("rule")))
    if trigger is None or not actions:
        raise invalid("rule_needs_trigger_and_action")
    kind: dict[str, Any] = {"kind": trigger}
    if field is not None:
        kind["field"] = field
    condition: dict[str, Any] = {}
    if where is not None:
        condition["where"] = _json(where, "--where")
    if actor is not None:
        condition["actor"] = actor
    return {"trigger": kind, "condition": condition, "actions": [_json(item, "--action") for item in actions]}


def _profile(account: Account, org: str, rule: str, name: str | None, description: str | None) -> None:
    """Seal the rule's name and description; a description alone keeps the stored name."""
    if name is None and description is None:
        return
    stored = profiles(account, org).get(rule) if name is None else None
    if name is None:
        if stored is None:
            raise invalid("rule_name_required")
        name = str(stored["name"])
    if NAME_RE.fullmatch(name) is None:
        raise invalid("rule_name")
    body: dict[str, Any] = {"name": name}
    if description is not None:
        if not 1 <= len(description) <= DESCRIPTION_MAX:
            raise invalid("rule_description")
        body["description"] = description
    post_event(account, seal(account, org, (ORG, org), KIND, body, ref=rule))


def rule_save(
    account: Account,
    org: str,
    *,
    rule: str | None = None,
    template: str | None = None,
    topic: str | None = None,
    trigger: str | None = None,
    field: str | None = None,
    where: str | None = None,
    actor: str | None = None,
    actions: list[str] | None = None,
    disabled: bool = False,
    name: str | None = None,
    description: str | None = None,
    expected_version: int | None = None,
) -> dict[str, Any]:
    """`automation save` (module docstring): a new rule needs a name. The save names the version it replaces
    (`expected_version`): the given one, else 0 for a new rule, else the rule's version read right before the save;
    another stored version is the hub's `version_conflict` and nothing is written."""
    if rule is None and name is None:
        raise invalid("rule_name_required")
    if expected_version is not None and not 0 <= expected_version <= VERSION_MAX:
        raise invalid("expected_version")
    ref = uuid_argument(rule) if rule is not None else uuid7()
    body = _spec(
        account, org, template=template, trigger=trigger, field=field, where=where, actor=actor, actions=actions
    )
    body["topic_id"] = None if topic is None else uuid_argument(topic)
    body["enabled"] = not disabled
    if expected_version is None:
        expected_version = 0 if rule is None else _version(account, org, ref)
    body["expected_version"] = expected_version
    found = _object(account.call("PUT", _path(org, "rules", segment(ref)), body).get("rule"))
    _profile(account, org, ref, name, description)
    return {"org_id": org, "rule": named(found, profiles(account, org))}


def rule_switch(
    account: Account, org: str, rule: str, *, enabled: bool, expected_version: int | None = None
) -> dict[str, Any]:
    """`automation switch` (module docstring): the rule's switch alone, under the version given or read right before
    the switch; nothing else of the rule is sent, so a rule naming a person who left is switched like any other."""
    if expected_version is not None and not 1 <= expected_version <= VERSION_MAX:
        raise invalid("expected_version")
    ref = uuid_argument(rule)
    if expected_version is None:
        expected_version = _version(account, org, ref)
    body = {"enabled": enabled, "expected_version": expected_version}
    found = _object(account.call("POST", _path(org, "rules", segment(ref), "switch"), body).get("rule"))
    return {"org_id": org, "rule": named(found, profiles(account, org))}


def rule_archive(account: Account, org: str, rule: str) -> dict[str, Any]:
    found = account.call("POST", _path(org, "rules", segment(uuid_argument(rule)), "archive"), {})
    return {"org_id": org, "rule": named(_object(_object(found).get("rule")), profiles(account, org))}


def _pages(account: Account, path: str, key: str, **fixed: str) -> list[Any]:
    params: dict[str, str] = {**fixed, "limit": "200"}
    found: list[Any] = []
    for _ in range(PAGES_MAX):
        page = _object(account.call("GET", path + "?" + urlencode(params)))
        found += [_object(item) for item in page.get(key) or []]
        before = page.get("next_before")
        if not isinstance(before, str):
            break
        params["before"] = before
    return found


def _runs_total(value: object) -> int | None:
    """The hub's total of a rule's runs as given, only as a count from 0 to `RUNS_TOTAL_MAX`: null when it is out of
    form or from a hub of before it - never a count of the tool's own."""
    if isinstance(value, int) and not isinstance(value, bool) and 0 <= value <= RUNS_TOTAL_MAX:
        return value
    return None


def rule_runs(account: Account, org: str, rule: str, workgroup: str) -> dict[str, Any]:
    """`automation runs`: the runs of a rule on the tasks of one workgroup you read, newest first, with the hub's
    total of them of the first page (the hub names the same on every page)."""
    path = _path(org, "rules", segment(uuid_argument(rule)), "runs")
    params: dict[str, str] = {"workgroup": uuid_argument(workgroup), "limit": "200"}
    found: list[Any] = []
    first: dict[str, Any] | None = None
    for _ in range(PAGES_MAX):
        page = _object(account.call("GET", path + "?" + urlencode(params)))
        first = page if first is None else first
        found += [_object(item) for item in page.get("runs") or []]
        before = page.get("next_before")
        if not isinstance(before, str):
            break
        params["before"] = before
    total = _runs_total((first or {}).get("total"))
    return {"org_id": org, "rule_id": rule, "workgroup_id": workgroup, "total": total, "runs": found}


def task_runs(account: Account, task: str) -> dict[str, Any]:
    """`task rule-runs`: the runs of every rule on a task, newest first."""
    ref = segment(uuid_argument(task))  # a key was turned into its ID before the command ran (`taskkeys.accept`)
    return {"task_id": task, "runs": _pages(account, f"/v1/tasks/{ref}/rule-runs", "runs")}


def task_offers(account: Account, task: str) -> dict[str, Any]:
    """`task offers`: the offers to start an agent on a task, newest first."""
    ref = segment(uuid_argument(task))
    return {"task_id": task, "offers": _pages(account, f"/v1/tasks/{ref}/offers", "offers")}


def offer_answer(account: Account, task: str, offer: str, answer: str) -> dict[str, Any]:
    """`task offer-answer`: `taken` or `dismissed`; the hub starts nothing - after `taken` start the agent with a
    prompt (`agent-platform task prompt`)."""
    ref = segment(uuid_argument(task))
    path = f"/v1/tasks/{ref}/offers/{segment(uuid_argument(offer))}/answer"
    found = _object(account.call("POST", path, {"answer": answer}))
    return {"task_id": task, "offer": _object(found.get("offer"))}


# --- the commands ---


def _command(tree: Tree, group: Any, name: str, run: Any, text: str, **options: Any) -> Any:
    return tree.command(group, name, Account.reading(work.command(run)), text, **options)


def register(tree: Tree) -> None:
    group = tree.group("automation", "the automation rules of an organization (work management)")
    sub = _command(
        tree,
        group,
        "catalog",
        lambda account, args, _context: catalog(account, args.org),
        "the triggers, actions and fields a rule takes, and three ready rules",
        example="agent-platform automation catalog --org <org_id>",
        words="automation catalog rule regel trigger aktion vorlage template",
        then="agent-platform automation save --org <org_id> --template pull_merged_task_done --name Done",
    )
    sub.add_argument("--org", required=True)
    sub = _command(
        tree,
        group,
        "list",
        lambda account, args, _context: rule_list(account, args.org, topic=args.topic, archived=args.archived),
        "the rules of the organization with their names",
        example="agent-platform automation list --org <org_id>",
        words="automation list rules regeln liste",
        then="agent-platform automation show --org <org_id> --rule <rule_id>",
    )
    sub.add_argument("--org", required=True)
    sub.add_argument("--topic", help="the rules of one topic and those of the whole organization")
    sub.add_argument("--archived", action="store_true", help="the archived rules")
    sub = _command(
        tree,
        group,
        "show",
        lambda account, args, _context: rule_show(account, args.org, args.rule),
        "one rule with its name and description",
        example="agent-platform automation show --org <org_id> --rule <rule_id>",
        words="automation show rule regel zeigen",
        then="agent-platform automation runs --org <org_id> --rule <rule_id>",
    )
    sub.add_argument("--org", required=True)
    sub.add_argument("--rule", required=True)
    sub = _command(
        tree,
        group,
        "save",
        lambda account, args, _context: rule_save(
            account,
            args.org,
            rule=args.rule,
            template=args.template,
            topic=args.topic,
            trigger=args.trigger,
            field=args.field,
            where=args.where,
            actor=args.actor,
            actions=args.action,
            disabled=args.disabled,
            name=args.name,
            description=args.description,
            expected_version=args.expected_version,
        ),
        "create or replace a rule (an admin); it acts with your rights",
        writes=True,
        example=(
            "agent-platform automation save --org <org_id> --topic <topic_id> --trigger status_changed"
            ' --action \'{"kind":"notify","to":"watchers"}\' --name "Tell the watchers"'
        ),
        words="automation save rule regel anlegen ändern create change",
        then="agent-platform automation list --org <org_id>",
    )
    sub.add_argument("--org", required=True)
    sub.add_argument("--rule", help="the rule to replace; without it a new one is created")
    sub.add_argument("--template", help="a ready rule of the catalog")
    sub.add_argument("--topic", help="a rule of one topic; without it of the whole organization")
    sub.add_argument("--trigger", choices=TRIGGERS)
    sub.add_argument("--field", help="the field whose change the trigger field_changed watches")
    sub.add_argument("--where", help="the condition, the hub part of a query as JSON")
    sub.add_argument("--actor", help="who caused the change: person, nobody or a user ID")
    sub.add_argument("--action", action="append", help="one action as JSON, in order; repeat it")
    sub.add_argument("--disabled", action="store_true", help="save it without running it")
    sub.add_argument("--name", help="1-100 characters, sealed")
    sub.add_argument("--description", help="1-2000 characters, sealed")
    sub.add_argument(
        "--expected-version",
        type=int,
        help="the version of the rule you read (automation show); a newer one refuses the save (version_conflict);"
        " without it the version read right before the save",
    )
    sub = _command(
        tree,
        group,
        "switch",
        lambda account, args, _context: rule_switch(
            account, args.org, args.rule, enabled=args.state == "on", expected_version=args.expected_version
        ),
        "switch a rule on or off alone (an admin); its people are not checked again",
        writes=True,
        example="agent-platform automation switch --org <org_id> --rule <rule_id> --state off",
        words="automation switch rule regel einschalten ausschalten on off",
        then="agent-platform automation show --org <org_id> --rule <rule_id>",
    )
    sub.add_argument("--org", required=True)
    sub.add_argument("--rule", required=True)
    sub.add_argument("--state", required=True, choices=("on", "off"))
    sub.add_argument(
        "--expected-version",
        type=int,
        help="the version of the rule you read (automation show); a newer one refuses the switch (version_conflict);"
        " without it the version read right before the switch",
    )
    sub = _command(
        tree,
        group,
        "archive",
        lambda account, args, _context: rule_archive(account, args.org, args.rule),
        "archive a rule; it runs no more",
        writes=True,
        example="agent-platform automation archive --org <org_id> --rule <rule_id>",
        words="automation archive rule regel archivieren",
        then="agent-platform automation list --org <org_id> --archived",
    )
    sub.add_argument("--org", required=True)
    sub.add_argument("--rule", required=True)
    sub = _command(
        tree,
        group,
        "runs",
        lambda account, args, _context: rule_runs(account, args.org, args.rule, args.workgroup),
        "the runs of a rule on the tasks of one workgroup you read",
        example="agent-platform automation runs --org <org_id> --rule <rule_id> --workgroup <wg_id>",
        words="automation runs ausführungen log history",
        then="agent-platform task rule-runs --task <task_id>",
    )
    sub.add_argument("--org", required=True)
    sub.add_argument("--rule", required=True)
    sub.add_argument("--workgroup", required=True, help="a workgroup you read")
    tasks = tree.group("task", "tasks")
    sub = _command(
        tree,
        tasks,
        "rule-runs",
        lambda account, args, _context: task_runs(account, args.task),
        "the runs of the automation rules on a task",
        example="agent-platform task rule-runs --task SEC-12",
        words="task rule runs automation regel",
        then="agent-platform task history --task SEC-12",
    )
    sub.add_argument("--task", required=True, help="the task's ID or key")
    sub = _command(
        tree,
        tasks,
        "offers",
        lambda account, args, _context: task_offers(account, args.task),
        "the offers to start an agent on a task",
        example="agent-platform task offers --task SEC-12",
        words="task offers angebot agent starten",
        then="agent-platform task offer-answer --task SEC-12 --offer <offer_id> --answer taken",
    )
    sub.add_argument("--task", required=True, help="the task's ID or key")
    sub = _command(
        tree,
        tasks,
        "offer-answer",
        lambda account, args, _context: offer_answer(account, args.task, args.offer, args.answer),
        "answer an offer to start an agent: taken (then start it with a prompt) or dismissed",
        writes=True,
        example="agent-platform task offer-answer --task SEC-12 --offer <offer_id> --answer taken",
        words="task offer answer angebot annehmen ablehnen",
        then="agent-platform task offers --task SEC-12",
    )
    sub.add_argument("--task", required=True, help="the task's ID or key")
    sub.add_argument("--offer", required=True)
    sub.add_argument("--answer", required=True, choices=("taken", "dismissed"))
