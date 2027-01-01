"""What single commands of `refusal_cases.WRITES` need on top of the prepared account of `refusing.seeded`: an owed
rotation, a stored subscription, a deploy request, a file of this computer. `refusing.World.prepared` runs the
preparation of the command, takes the result as the start of every run of it and puts the account back afterwards, so
nothing here reaches another command (an owed rotation would add its writes to every one of them).

A preparation answers the further `{names}` of the command's arguments. It makes its objects with the helpers of the
suites that test the command itself."""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any

from agent_hub.deploy import sshsig
from agent_runner.crypto.credential import new_header, seal_credential
from agent_runner.crypto.encoding import b64u_encode, body_json
from agent_runner.crypto.ids import uuid7
from agent_runner.crypto.keys import Identity, ed25519_public_raw, x25519_public_raw
from agent_runner.crypto.log.wraps import CRED, WrapSlot

from . import test_deploy_sign as deploys
from . import test_identities as identities
from . import test_optimize as analyses
from . import test_pr_merge as merges
from . import test_subscriptions as subscriptions
from .fakes.identities import ORG, add_record
from .fakes.programs import runs_both
from .fakes.pulls import index, listed
from .fakes.relay import relay
from .fakes.repo_overview import repos
from .fakes.subscriptions import add, state_of
from .hubfake import Json, now_ms_text
from .refusing import World, ran
from .test_devicereq import device_record

Values = dict[str, str]
LOGIN = "claude.login"


def _answers(world: World, method: str, pattern: str, answer: Callable[[str], Json]) -> None:
    """A route the fake lacks: every request to it succeeds with `answer(ref)`, `ref` the last part of the path."""
    world.fake.add_route(
        method, pattern, lambda request, _body, **_names: (200, answer(str(request.path).rsplit("/", 1)[-1]))
    )


# --- organizations and keys ---


def second_org(world: World) -> Values:
    """An organization of Ada that Bob, whose identity is anchored, is no member of."""
    return {"board": str(ran(world.tool, "org", "create", "--session-vm-cpus", "4", "--name", "Board")["org_id"])}


def member_left(world: World) -> Values:
    """Bob left, so every key he held is to be rotated."""
    ran(world.second_tool, "org", "leave", "--org", world.values["org"])
    return {}


def device_without_keys(world: World) -> Values:
    """The device has none of its keys, so each of them is missing."""
    wraps = world.fake.wraps
    wraps[:] = [wrap for wrap in wraps if wrap["recipient_id"] != world.values["device"]]
    return {}


def company_records(world: World) -> Values:
    """Two company accounts too large for one request, so the rotation of their key goes in parts and an end."""
    fake, ada, org = world.fake, world.ada, world.values["org"]
    key = b"c" * 32
    fake.add_wrap(ada, WrapSlot(CRED, org, 1, ada.id), ada.identity.kem_public(), key)
    for _ in range(2):
        fields = new_header(id=uuid7(), owner=org, kind="github", version=1, epoch=1, author=ada.id, ts=now_ms_text())
        add_record(fake, org, ORG, seal_credential(key, fields, body_json({"pad": "x" * 600_000}), ada.identity.sig))
    _answers(world, "GET", rf"/v1/orgs/{org}/subscriptions", lambda _ref: {"subscriptions": [], "records": []})
    _answers(world, "POST", rf"/v1/orgs/{org}/credentials/rotations/[0-9a-f-]+/(records|finish)", lambda _ref: {})
    return {}


def older_accounts(world: World) -> Values:
    """Two further GitHub accounts still sealed under the key before the newest one."""
    ran(world.tool, "credentials", "rotate", "--force")
    for login in ("octo-one", "octo-two"):
        identities.further(world.fake, world.ada, {**identities.BODY, "login": login})
    return {}


def stored_github(world: World) -> Values:
    device_record(world.fake, world.ada, world.values["device"], "github", identities.BODY)
    return {}


# --- subscriptions ---


def login_device(world: World, *answers: list[tuple[object, bool]]) -> Values:
    """The device runs the logins and answers the next ones with `answers`."""
    state_of(world.fake).announce = True
    runs_both(world.fake, world.values["device"])
    relay(world.fake).script[LOGIN] = list(answers)
    return {}


def logins(world: World) -> Values:
    """Two logins that complete, each storing its subscription, whose use is written after it."""
    done = subscriptions.completes(world.fake, world.ada)
    return login_device(world, [(done, True)], [(done, True)])


def subscription(world: World) -> Values:
    """A stored subscription, and the device that logs it in again."""
    login_device(world, [({"step": "done", "email": "team@example.com"}, True)])
    record = subscriptions.sealed(world.fake, world.ada, subscriptions.body(name="Team"))
    return {"subscription": add(world.fake, world.ada.id, record)}


def running_login(world: World) -> Values:
    """A login the device has not answered yet."""
    login_device(world, [])
    return {"request": str(ran(world.tool, "subscriptions", "add", "--name", "Team", "--wait", "0")["request_id"])}


# --- deployments ---


def deploy_keys(_world: World) -> Values:
    """The two lines of a target's device as its installer prints them."""
    device = Identity.generate()
    return {
        "device_sig": sshsig.ed25519_key_line(ed25519_public_raw(device.sig)),
        "device_kem": b64u_encode(x25519_public_raw(device.kem)),
    }


def deploy_request(world: World) -> Values:
    """A target with an open request, the person's key and a terminal on which the person confirms."""
    device = deploys.Device(world.tool, world.fake, world.ada)
    key = deploys.make_key(world.tool.root)
    world.terminal = True
    return {"target": device.id, "request": device.propose(deploys.request_text()), "key": str(key)}


# --- work management ---


def analysis(world: World) -> Values:
    _org, _wg, task, write = analyses.analysis_task(world.tool, world.fake, world.ada)
    write("session.output", analyses.output("The report", 1))
    return {"analysis": task}


def saved_structures(world: World) -> Values:
    """The routes of the workflows, boards, sprints and resolutions, and a workflow file."""
    for plural, name in (("workflows", "workflow"), ("boards", "board"), ("sprints", "sprint")):
        _answers(world, "PUT", rf"/v1/orgs/[0-9a-f-]+/{plural}/[0-9a-f-]+", _structure(name))
    _answers(world, "PUT", r"/v1/orgs/[0-9a-f-]+/resolutions/[0-9a-f-]+", _structure("resolution"))
    spec = {"name": "Flow", "statuses": [{"name": "Open", "category": "todo", "default": True}], "transitions": []}
    return {"file": _file(world, "workflow.json", spec)}


def _structure(name: str) -> Callable[[str], Json]:
    return lambda ref: {name: {f"{name}_id": ref}}


def _file(world: World, name: str, content: object) -> str:
    path = world.tool.root / name
    path.write_text(json.dumps(content))
    return str(path)


def import_file(world: World) -> Values:
    """Two rows: a plain one, and one with a field, a label the organization lacks and an end."""
    full = {"title": "Second", "Severity": 5, "labels": ["imported"], "status": "completed"}
    return {"file": _file(world, "tasks.json", [{"title": "First"}, full])}


def milestone(world: World) -> Values:
    """A milestone that holds the linked pull request in two rows and the task in one."""
    fake, org, found = world.fake, world.values["org"], uuid7()
    link = index(fake).rows[0]
    stone: Json = {
        "id": found,
        "org_id": org,
        "wg_id": None,
        "responsible_id": world.ada.id,
        "target": {"day": "2027-01-15", "time": None, "zone": "UTC"},
        "state": "open",
        "reasons": [],
        "figures": {},
    }
    place = {name: link[name] for name in ("epoch", "tag", "task_id")}
    answer: Json = {
        "milestone": stone,
        "prs": [{"id": uuid7(), "wg_id": link["wg"], **place, "link": listed(link)} for _ in range(2)],
        "tasks": [{"id": uuid7(), "task_id": world.values["task"]}],
        "items": [],
        "hidden": {"prs": 0, "tasks": 0},
        "missing": {"prs": [], "items": []},
        "profiles": {found: None},
        "item_texts": {},
    }
    path = f"/v1/orgs/{org}/milestones/{found}"
    fake.add_route("GET", path, lambda _request, _body: (200, answer))
    fake.add_route("PUT", path, lambda _request, _body: (200, {"milestone": stone}))
    _answers(world, "POST", rf"{path}/.+", lambda _ref: {"milestone": stone})
    return {"milestone": found}


def core_pulls(world: World) -> Values:
    """Two pull requests the hub keeps."""
    for number in (7, 8):
        pull: dict[str, Any] = {"repo": "octo-org/demo", "alias": None, "number": number, "title": "Add the login"}
        repos(world.fake).core.append({"id": uuid7(), **pull, "state": "open"})
    return {}


def ignored_pulls(world: World) -> Values:
    """Two pull requests the person ignores."""
    core_pulls(world)
    ran(world.tool, "repo", "ignore", "add", "--org", world.values["org"], "octo-org/demo#7", "octo-org/demo#8")
    return {}


def rules_pull(world: World) -> Values:
    """An open pull request of a kept repository, whose release the hub stores."""
    fake, org = world.fake, world.values["org"]
    reader = {"state": "ok", "reconcile_seconds": 60, "reset_at": None}
    kept = {"repo": "octo-org/demo", "reader": reader, "read_error": None, "read_at": merges.TIME}
    repos(fake).summaries[org] = {"repos": [kept], "totals": {}, "blocked": 0, "ignored": 0}
    path = f"/v1/orgs/{org}/pulls/octo-org/demo/7"
    released = {"release": {"number": 7, "head_sha": merges.HEAD, "released_at": merges.TIME}}
    fake.hooks[("GET", path)] = lambda _body, _request: (200, merges.row(7, repo="octo-org/demo"))
    fake.hooks[("POST", f"{path}/rules-release")] = lambda _body, _request: (200, released)
    return {}


PREPARED: dict[str, Callable[[World], Values]] = {
    "org admit": second_org,
    "org rotate": member_left,
    "org catch-up": device_without_keys,
    "github rewrap": older_accounts,
    "credentials release-github": stored_github,
    "subscriptions add": logins,
    "subscriptions add-many": logins,
    "subscriptions login": subscription,
    "subscriptions check": running_login,
    "subscriptions mailbox": subscription,
    "subscriptions rename": subscription,
    "subscriptions note": subscription,
    "subscriptions logout": subscription,
    "subscriptions use": subscription,
    "subscriptions org-rotate": company_records,
    "deploy target-add": deploy_keys,
    "deploy sign": deploy_request,
    "deploy target-ask": deploy_request,
    "deploy target-retire": deploy_request,
    "optimize adopt": analysis,
    "workflow save": saved_structures,
    "board save": saved_structures,
    "sprint save": saved_structures,
    "resolution save": saved_structures,
    "task import": import_file,
    "milestone edit": milestone,
    "milestone item add": milestone,
    "milestone link-pr": milestone,
    "milestone unlink-pr": milestone,
    "milestone unlink-task": milestone,
    "pr release-rules": rules_pull,
    "repo ignore add": core_pulls,
    "repo ignore remove": ignored_pulls,
}
"""The commands of `refusal_cases.WRITES` that need more than the prepared account."""
