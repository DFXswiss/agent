"""The parity cases of the guard: the steps the person and each of the person's agents play (`route_parity_stage.py`).

A case prepares what it needs with the clients of the scene and acts with `stage.actor` alone, which signs what it sends
with its own identity: the person's, or the agent's (ADR-082). The routes it calls are those of its row in
`route_parity_table.CASES`. `test_agent_person_parity_routes.py` plays each case on fresh hubs. The cases of the steps
the hub still keeps for the person are in `route_parity_kept.py`.
"""

from __future__ import annotations

import secrets
from collections.abc import Callable
from dataclasses import dataclass
from datetime import timedelta
from typing import Any
from uuid import UUID

from agent_core.signing import b64url_encode
from agent_hub.crypto import agent as agent_format
from agent_hub.crypto.bundle import passkey_slot, seal_bundle
from agent_hub.crypto.encoding import format_time
from agent_hub.crypto.ids import uuid7
from agent_hub.device.features import LOG_POLICY
from tests.platform.hub import subscription_addresses
from tests.platform.hub.agents import own
from tests.platform.hub.agents import test_orchestrator as orchestrator_suite
from tests.platform.hub.agents.route_parity_stage import Side, Stage
from tests.platform.hub.agents.route_parity_table import Role
from tests.platform.hub.agents.support import (
    Handover,
    TestAgent,
    certificate,
    gesture_client,
    handover,
    new_agent,
    stored_agent,
)
from tests.platform.hub.automation import support as automation
from tests.platform.hub.cistart import support as checks
from tests.platform.hub.community.conftest import Member
from tests.platform.hub.credentials import test_rotate as rotate_suite
from tests.platform.hub.directmessages.conftest import Scene as Messages
from tests.platform.hub.invites.support import create_invitation, revoke_invitation
from tests.platform.hub.mailboxes import test_writing as mailbox_suite
from tests.platform.hub.merging import support as merging
from tests.platform.hub.merging import test_merge_constraints as merge_constraints_suite
from tests.platform.hub.merging.test_executor_workflows import kept
from tests.platform.hub.milestones.support import Board
from tests.platform.hub.model_credentials import test_store as model_credentials_suite
from tests.platform.hub.orchestration.support import PATH as ORCHESTRATION
from tests.platform.hub.orgs.appointing import Appointment
from tests.platform.hub.orgs.support import SESSION_VM_CPUS, Actor, new_id
from tests.platform.hub.personacts.support import Acts, right
from tests.platform.hub.release.canary_support import Release
from tests.platform.hub.release.test_release_reviews import Page
from tests.platform.hub.stepconfirm.test_step_confirmation import (
    Person,
    approval_key_path,
    required,
    step_proof,
    victim,
)
from tests.platform.hub.subscriptions import test_org_kas as org_kas_suite
from tests.platform.hub.subscriptions import test_org_owned as org_owned_suite
from tests.platform.hub.subscriptions import test_org_rotation_parts as rotation_suite
from tests.platform.hub.tasks.support import Desk as Tasks
from tests.platform.hub.vault import test_telegram as telegram_suite
from tests.platform.hub.vault import test_vault as vault_suite
from tests.platform.hub.worklogs.support import logged

SUBSCRIPTION = org_owned_suite.KIND
WORKED_AT = "2026-11-20T08:00:00.000Z"
"""A start of work before the hub's fixed clock."""


@dataclass(frozen=True)
class Case:
    """The steps, the person who plays them, the side the agents are compared with, whether each request is one the
    agent of an ordinary session is refused, and the two kinds of tables that need care (`case`)."""

    play: Callable[[Stage], None]
    by: Role
    apart: frozenset[str]
    own: frozenset[str]
    session_refused: bool
    like: Side


CASES: dict[str, Case] = {}


def case(
    by: Role,
    *,
    apart: frozenset[str] = frozenset(),
    own: frozenset[str] = frozenset(),
    session_refused: bool = False,
    like: Side = "person",
) -> Callable[[Callable[[Stage], None]], None]:
    """Register the steps under the name of the function, for the person `by`. `apart` names tables the sides fill
    differently by design, `own` tables whose rows stand for the caller itself, so the agent's ID is read there as its
    person's and the rest of the row is compared (say why at the case). `session_refused`: no request of the steps
    passes for the agent of an ordinary session (rule E-72). `like` is `local` only where no browser is served
    (`route_parity_table.LAPTOP`)."""

    def register(play: Callable[[Stage], None]) -> None:
        CASES[play.__name__] = Case(play, by, apart, own, session_refused, like)

    return register


@case("writer")
def task(stage: Stage) -> None:
    """A task from its first prompt to its end."""
    tasks, actor, ident = Tasks(stage.scene), stage.actor, new_id()
    tasks.create(actor, ident)
    event = tasks.prompt_event(actor, ident)
    tasks.prompt(actor, ident, event)
    actor.browser.post(f"/v1/tasks/{ident}/prompts/{event['header']['id']}/withdraw", json={})
    actor.browser.put(f"/v1/tasks/{ident}/fields", json={"urgency": "high"})
    actor.browser.post(f"/v1/tasks/{ident}/close", json={})


@case("writer")
def automation_actor(stage: Stage) -> None:
    """Rules that ask who made a change: the creation, a field and the close of a task are the person's (ADR-906
    section 8), so the rules that act on the person and those that wait for nobody run alike."""
    tasks, actor = Tasks(stage.scene), stage.actor
    to_actor = {"kind": "assign", "to": "actor"}
    points = {"kind": "field", "field": "points", "value": 5}
    for who in ("person", "nobody", stage.person.id):
        automation.rule(tasks, automation.spec("task_created", points if who == "nobody" else to_actor, actor=who))
        automation.rule(
            tasks, automation.spec("field_changed", {"kind": "watch", "who": "actor"}, field="urgency", actor=who)
        )
        automation.rule(tasks, automation.spec("status_changed", {"kind": "notify", "to": "assignee"}, actor=who))
    ident = automation.capture(tasks, actor)
    automation.run(tasks)
    automation.fields(tasks, ident, {"urgency": "high"}, actor)
    automation.run(tasks)
    actor.browser.post(f"/v1/tasks/{ident}/close", json={})
    automation.run(tasks)


@case("writer", session_refused=True)
def release_review(stage: Stage) -> None:
    """The review of a release the person starts on its page (docs/platform/pull-request-records.md)."""
    page = Page.opened(stage.checkpoints)
    page.post(page.body(page.asked(), stage.actor), stage.actor)


@case("writer", session_refused=True)
def release_canary(stage: Stage) -> None:
    """The canary task of a release the person approved (ADR-1821 section 13)."""
    release = Release.approved(stage.checkpoints)
    stage.actor.browser.post("/v1/tasks", json=release.body(stage.actor))


@case("writer")
def work(stage: Stage) -> None:
    """Time and todos of a task."""
    actor, ident, worklog, todo = stage.actor, stage.scene.new_task(), new_id(), new_id()
    logged(actor, ident, worklog_id=worklog, started_at=WORKED_AT)
    actor.browser.post(f"/v1/tasks/{ident}/worklogs/{worklog}/void", json={})
    actor.browser.post(f"/v1/tasks/{ident}/todos", json={"todo_id": todo})
    actor.browser.post(f"/v1/tasks/{ident}/todos/{todo}/drop", json={})
    actor.browser.post(f"/v1/tasks/{ident}/todos/{todo}/reopen", json={})


@case("admin")
def events(stage: Stage) -> None:
    """Sealed settings and profiles of the workgroup and of the organization."""
    scene, actor = stage.scene, stage.actor
    named = merge_constraints_suite.ref_of(merge_constraints_suite.body())
    scene.post(actor, scene.wg_event(actor, "settings.workgroup", ref=named))
    scene.post(actor, scene.org_event(actor, "wg.profile", wg=scene.wg), scene.org_event(actor, "org.profile"))


@case("writer")
def merge_constraints(stage: Stage) -> None:
    """The settings of a workgroup saved as every client saves them: the sealed event, then the constraints the hub
    applies to its own merges. Then the constraints of settings the person saved with another client."""
    scene, actor, suite = stage.scene, stage.actor, merge_constraints_suite
    for author, criteria in ((actor, {"checks_green": True}), (stage.person, {"github_approvals": 1})):
        event = scene.wg_event(author, "settings.workgroup", ref=suite.ref_of(suite.body(merge_criteria=criteria)))
        scene.post(author, event)
        ident = event["header"]["id"]
        [(seq,)] = scene.rows("SELECT scope_seq FROM hub.event WHERE id = %s", ident)
        suite.publish(stage.checkpoints, suite.body(seq, ident, merge_criteria=criteria), actor)


@case("admin")
def merge_grant(stage: Stage) -> None:
    checkpoints, client = stage.checkpoints, stage.actor.browser
    path = merging.grants_path(checkpoints)
    body = {"person_id": stage.scene.writer.id, "repo": merging.REPO, "base": "develop"}
    made = client.post(path, json=body).json()
    client.post(f"{path}/{made.get('id')}/revoke", json={})


@case("writer")
def merge_request(stage: Stage) -> None:
    checkpoints, client = stage.checkpoints, stage.actor.browser
    merging.pull(checkpoints, 7, task=stage.scene.new_task())
    status, granted = merging.grant(checkpoints, stage.person.id)
    assert status == 200, granted
    _status, made = merging.ask(checkpoints, stage.actor, 7, key="parity-case")
    client.post(f"{merging.requests_path(checkpoints)}/{made.get('id')}/cancel", json={})


@case("admin")
def merge_settings(stage: Stage) -> None:
    """What the hub merges and repairs by itself: rules, owners, orders, the hub's lead, and one pull request."""
    checkpoints, client, scene = stage.checkpoints, stage.actor.browser, stage.scene
    organization, workgroup = f"/v1/orgs/{scene.org}", f"/v1/workgroups/{scene.wg}"
    ident = scene.new_task()
    merging.pull(checkpoints, 7, task=ident)
    link = merging.own(checkpoints, 7, ident)
    rule = {"repo": merging.REPO, "base": "develop", "merge_after": "both", "pulls": "all"}
    client.put(f"{organization}/merge-rules", json=rule)
    client.put(f"{organization}/merge-owners", json={"person_id": stage.person.id, "merges": True})
    client.put(f"{workgroup}/hub-leads", json={"enabled": True})
    order = client.post(f"{workgroup}/merge-orders", json={"person_id": stage.person.id, "repo": merging.REPO}).json()
    client.post(f"{workgroup}/merge-orders/{order.get('id')}/end", json={})
    for setting in ("off", "on"):
        client.put(f"{workgroup}/pr-links/1/{link}/auto-merge", json={"setting": setting})
        client.put(f"{organization}/pulls/{merging.REPO}/7/auto-fix", json={"setting": setting})


@case("admin", session_refused=True)
def merge_release(stage: Stage) -> None:
    """One pull request and one task released to merge after a clean Review 1, then taken back (ADR-1153)."""
    client, ident = stage.actor.browser, stage.scene.new_task()
    merging.pull(stage.checkpoints, 7, task=ident)
    for wanted in ("review1", "inherit"):
        body = {"merge_after": wanted}
        client.put(f"/v1/orgs/{stage.scene.org}/pulls/{merging.REPO}/7/merge-release", json=body)
        client.put(f"/v1/tasks/{ident}/merge-release", json=body)


@case("writer")
def ci_start(stage: Stage) -> None:
    """The checks of a reviewed pull request, asked for by the person."""
    checkpoints = stage.checkpoints
    merging.pull(checkpoints, 7, task=stage.scene.new_task())
    checks.review_row(checkpoints, 7)
    merging.set_pull(checkpoints, 7, review1_result="no_defect", review1_head_sha=merging.HEAD, review1_count=1)
    checks.ask(checkpoints, stage.actor, 7)


@case("admin")
def release_branches(stage: Stage) -> None:
    path = f"/v1/orgs/{stage.scene.org}/release-branches"
    stage.actor.browser.put(path, json={"branches": ["main", "trunk"]})


@case("writer")
def task_modes(stage: Stage) -> None:
    path = f"/v1/tasks/{stage.scene.new_task()}/modes/auto_merge"
    stage.actor.browser.put(path, json={})
    stage.actor.browser.delete(path)


def lead(stage: Stage, task: str) -> None:
    """A further agent of the person, which calls itself `release-lead`, leads the task (ADR-2807)."""
    holder = stored_agent(stage.hub, UUID(stage.person.id)).client(stage.hub)
    until = format_time(stage.hub.clock() + timedelta(hours=1))
    body = {"action": "set", "target": {"task_id": task}, "until": until}
    led = holder.post(f"{ORCHESTRATION}/leads", headers={"Agent-Lead": "release-lead"}, json=body)
    assert led.status_code == 200, led.text


@case("writer")
def orchestration(stage: Stage) -> None:
    """What the person tells the own orchestrators: tasks to watch, and the end of a lead one of them holds."""
    client, ident = stage.actor.browser, stage.scene.new_task()
    lead(stage, ident)
    client.post(f"{ORCHESTRATION}/leads", json={"action": "end", "target": {"task_id": ident}, "force": True})
    for action in ("add", "remove"):
        client.post(f"{ORCHESTRATION}/watched", json={"action": action, "task_id": ident})


@case("writer", session_refused=True)
def laptop_release(stage: Stage) -> None:
    """The person's laptop released to a workgroup of the person's private organization and taken back."""
    for enabled in (True, False):
        stage.actor.browser.put(f"/v1/workgroups/{stage.private.default_wg}/host", json={"enabled": enabled})


@case("writer")
def github_account(stage: Stage) -> None:
    """The account of the person's own GitHub record, and a pull request the person names to the hub."""
    client = stage.actor.browser
    client.put("/v1/me/github-account", json={"account_id": 101})
    client.post(f"/v1/orgs/{stage.scene.org}/person-pulls", json={"repo": "DFXswiss/example", "number": 41})


@case("writer", session_refused=True)
def rules_release(stage: Stage) -> None:
    """The release of a pull request that changes rules documents (ADR-4767) by an admin of its repository on GitHub,
    then the same release again, which answers the kept one."""
    checkpoints, number = stage.checkpoints, 61
    acts = Acts(checkpoints, sealer=stage.desk)
    right(checkpoints, "admin", name=merging.REPO.lower())
    merging.pull(checkpoints, number)
    kept(checkpoints, number, {"rules_files": "only"})
    path = f"/v1/orgs/{acts.org}/pulls/{merging.REPO}/{number}/rules-release"
    for _ in range(2):
        stage.actor.browser.post(path, json={"head_sha": merging.HEAD})


@case("writer")
def operations_source(stage: Stage) -> None:
    """A source of the operations page (ADR-4755), registered and retired by a platform operator. The source is the
    person's (`created_by`), and its token is answered to whoever registered it."""
    platform = stage.desk.fleet.platform
    stage.desk.fleet.execute("UPDATE hub.device SET features = array_append(features, %s)", LOG_POLICY)
    platform.ensure_root()
    platform.post({"type": "role_grant", "subject": stage.person.id, "role": "operator"})
    client, path = stage.actor.browser, "/v1/platform/ops-sources"
    body = {"kind": "hub_env", "name": "hub-env-a", "origin": "https://hub-a.example"}
    made = client.post(path, json=body).json()
    client.post(f"{path}/{made.get('id')}/retire", json={})


@case("admin")
def milestone(stage: Stage) -> None:
    """A milestone from its creation to its end. One item stays open, since a milestone whose items are all done is
    reached and takes no change any more."""
    board, actor = Board(stage.scene), stage.actor
    ident, item, base = new_id(), new_id(), board.base()
    board.create(actor, milestone=ident, responsible=stage.person)
    board.edit(actor, ident, {"event": board.event(actor, "milestone.profile", ident)})
    board.edit(actor, ident, {"target": {"day": "2027-02-01", "zone": "UTC"}})
    board.add_task(actor, ident, stage.scene.new_task())
    [link] = [row[0] for row in stage.world.rows("SELECT id::text FROM hub.milestone_task")] or ["none"]
    actor.browser.post(f"{base}/{ident}/tasks/{link}/end", json={})
    board.add_item(actor, ident, new_id())
    board.add_item(actor, ident, item)
    board.tick(actor, ident, item)
    board.end_item(actor, ident, item)
    board.cancel(actor, ident)


@case("admin")
def organization_log(stage: Stage) -> None:
    """A new workgroup and a member's access to it; its key wrapped for everybody who reads it."""
    draft, actor, wg = stage.scene.draft, stage.actor, new_id()
    draft.add("wg_create", actor, wg=wg, epoch=1)
    draft.post(actor, draft.wraps(actor, "wg", wg, 1, [stage.person, stage.agent]))
    draft.add("grant", actor, subject=stage.scene.reader.id, wg=wg, access="read")
    draft.post(actor)
    actor.browser.post("/v1/wraps", json={"wraps": [draft.wrap(actor, "wg", wg, 1, stage.scene.reader)]})


@case("admin", apart=frozenset({"key_wrap"}))
def organization_new(stage: Stage) -> None:
    """A new organization of the person. The agent puts itself into the log it founds, with its own copies of the two
    keys, which the person's other clients do afterwards (`key_wrap`)."""
    person, actor = stage.person, stage.actor
    draft = stage.world.org(person)
    if not stage.as_agent:
        actor.browser.post("/v1/orgs", json=draft.create_body())
        return
    [joined] = [
        entry["body"]
        for entry in stage.scene.draft.entries
        if entry["body"]["type"] == "agent_add" and entry["body"]["subject"] == actor.id
    ]
    certified = {name: joined[name] for name in ("pub", "gen", "cert", "alongside", "access")}
    member = {"id": actor.id, **certified}
    draft.add(
        "genesis",
        person,
        signer=actor.identity,
        subject=person.id,
        pub=person.pub,
        default_wg=draft.default_wg,
        private=False,
        agent=member,
    )
    keys = (("org", draft.id), ("wg", draft.default_wg))
    body = {
        "genesis": draft.entries[0],
        "wraps": [draft.wrap(actor, scope, ident, 1, reader) for scope, ident in keys for reader in (person, actor)],
        "events": [
            draft.event(actor, "org.profile", lh=0),
            draft.event(actor, "wg.profile", lh=0, wg=draft.default_wg),
            draft.event(actor, "member.profile", lh=0, ref=person.id),
        ],
        "session_vm_cpus": SESSION_VM_CPUS,
    }
    actor.browser.post("/v1/orgs", json=body)


@case("admin")
def invitation(stage: Stage) -> None:
    draft = stage.scene.draft
    made = create_invitation(draft, by=stage.actor)
    revoke_invitation(draft, made, by=stage.actor)


@case("writer")
def credentials(stage: Stage) -> None:
    """The person's own sealed records, written and removed."""
    desk, studio, person, actor = stage.desk, stage.studio, stage.person, stage.actor
    client, wg = actor.browser, stage.scene.wg
    desk.put(actor, desk.record(person, author=actor), 0)
    client.delete("/v1/me/credentials/github")
    rules = desk.record(person, "personal_rules", author=actor, body={"text": "", "wg": wg})
    path = f"/v1/personal-rules/{rules['header']['id']}"
    client.put(path, json={"record": rules, "expected_version": 0, "wg": wg})
    client.delete(path)
    identity = studio.personal(person, author=actor)
    studio.put(actor, identity, 0)
    client.delete(f"/v1/github-identities/{identity['header']['id']}")
    mailbox = desk.record(person, "mailbox", author=actor)
    path = f"/v1/mailboxes/{mailbox['header']['id']}"
    client.put(path, json={"record": mailbox, "expected_version": 0, "use": {"wgs": [wg]}})
    client.delete(path)
    subscription = desk.record(person, SUBSCRIPTION, author=actor, body=org_owned_suite._body())
    org_owned_suite._put(actor, subscription, 0)
    client.delete(f"/v1/subscriptions/{subscription['header']['id']}")
    desk.send(actor, desk.request(actor, stage.scene.device, "claude.login"))


@case("writer")
def vault(stage: Stage) -> None:
    actor, wg = stage.actor, stage.scene.wg
    record = vault_suite._record(actor, "wg", wg)
    ident = record["header"]["id"]
    vault_suite._put(actor, record)
    vault_suite._policy(actor, ident, [wg])
    actor.browser.post(f"/v1/vault/items/{ident}/revoke", json={})


@case("writer")
def model_credential(stage: Stage) -> None:
    suite, desk, actor = model_credentials_suite, stage.desk, stage.actor
    central = suite.executor(desk)
    suite.put(actor, suite.record(desk, stage.person, [central], author=actor), 0)
    actor.browser.delete(f"/v1/me/model-credentials/{suite.KIND}")


@case("admin")
def company_account(stage: Stage) -> None:
    """The organization's own GitHub account, with the first key of the organization's records."""
    studio, actor = stage.studio, stage.actor
    record = studio.company(author=actor)
    studio.put_company(record, 0, caller=actor, key=studio.key(1, wrapper=actor))
    actor.browser.delete(f"/v1/github-identities/{record['header']['id']}")


@case("admin", session_refused=True)
def organization_login(stage: Stage) -> None:
    """The organization's one provider login: stored, removed, and moved from the person's own record."""
    suite, studio, actor = org_kas_suite, stage.studio, stage.actor
    org_owned_suite._first_key(studio, stage.agent)
    suite._put(actor, studio, suite._org_record(studio, uuid7(), 1, actor), 0)
    suite._delete(actor, studio)
    own = suite._own(studio, stage.person)
    moved = suite._org_record(studio, own["header"]["id"], 2, actor, body=suite.OWN_BODY)
    actor.browser.post(suite._url(studio, "/move"), json={"record": moved, "expected_version": 1})


@case("admin")
def organization_key(stage: Stage) -> None:
    """An organization's record and its address, and the organization's key replaced: at once and in parts."""
    studio, actor, scene, ident = stage.studio, stage.actor, stage.scene, uuid7()
    org_owned_suite._first_key(studio, stage.agent)
    readers = [scene.device, scene.other_device, stage.person, stage.agent]
    record = org_owned_suite._org_record(studio, ident, 1, actor)
    org_owned_suite._put(actor, record, 0, org=studio.org)
    address = subscription_addresses.org_address(studio.org, 1)
    actor.browser.put(
        f"/v1/subscriptions/{ident}/addresses", json={"version": 1, "sig": record["sig"], "addresses": [address]}
    )
    rotated = {
        "epoch": 2,
        "wraps": [studio.wrap(actor, 2, reader) for reader in readers],
        "records": [rotation_suite._again(studio, ident, 2, 2, by=actor)],
    }
    actor.browser.post(f"/v1/orgs/{studio.org}/credentials/rotate", json=rotated)
    rotation = str(uuid7())
    rotation_suite._upload(studio, rotation, [rotation_suite._again(studio, ident, 3, 3, by=actor)], 3, by=actor)
    rotation_suite._finish(studio, rotation, 3, by=actor, readers=readers)


@case("admin")
def subscription_transfer(stage: Stage) -> None:
    """The person's own subscription handed to the organization."""
    suite, studio, actor, ident, job = org_owned_suite, stage.studio, stage.actor, uuid7(), uuid7()
    suite._first_key(studio, stage.agent)
    own = stage.desk.record(stage.person, SUBSCRIPTION, record_id=ident, author=actor, body=suite._body())
    suite._put(actor, own, 0)
    path = f"/v1/orgs/{studio.org}/subscription-transfers"
    actor.browser.post(path, json={"id": job, "direction": "to_org", "filter": "", "subscriptions": [ident]})
    moved = suite._org_record(studio, ident, 2, actor)
    actor.browser.put(f"{path}/{job}/items/{ident}", json={"record": moved, "expected_version": 1})


COMMUNITY_OWN = frozenset({"audit", "community_member", "community_request", "community_wrap"})
"""An agent is a community author of its own, with its own copy of the key (ADR-082 section 1): these rows name who
holds the key, and the audit rows of the community name that holder as the target."""


@case("writer", own=COMMUNITY_OWN)
def community_founder(stage: Stage) -> None:
    """The first member of the community: its key, the wrap for the next member, a message and its removal."""
    founder, other = Member(stage.hub, stage.actor), Member(stage.hub, stage.scene.stranger)
    founder.client.post("/v1/community/join", json={})
    founder.create_epoch()
    other.join()
    assert other.request().status_code == 200
    founder.serve()
    message = founder.message()
    founder.post(message)
    founder.client.delete(f"/v1/community/messages/{message['header']['id']}")


@case("writer", own=COMMUNITY_OWN)
def community_member(stage: Stage) -> None:
    """A later member asks for the key and keeps it."""
    founder, member = Member(stage.hub, stage.scene.stranger), Member(stage.hub, stage.actor)
    founder.join()
    assert founder.create_epoch().status_code == 200
    member.client.post("/v1/community/join", json={})
    member.request()
    assert founder.serve().status_code == 200
    member.open_request()


@case("writer")
def community_read(stage: Stage) -> None:
    """The messages of the community the person joined, marked as read, and one the person wrote, taken back."""
    founder, member = Member(stage.hub, stage.scene.stranger), Member(stage.hub, stage.person)
    founder.join()
    assert founder.create_epoch().status_code == 200
    member.join()
    assert member.request().status_code == 200
    assert founder.serve().status_code == 200
    member.open_request()
    assert founder.post().status_code == 200
    written = member.message()
    assert member.post(written).status_code == 200
    stage.actor.browser.put("/v1/community/read", json={"seq": 1})
    stage.actor.browser.delete(f"/v1/community/messages/{written['header']['id']}")


@case("writer")
def direct_messages(stage: Stage) -> None:
    scene, person, actor = stage.scene, stage.person, stage.actor
    messages = Messages(
        stage.world, scene.draft, person, scene.reader, scene.admin, scene.stranger, {person.id: [stage.agent]}
    )
    messages.send(actor, messages.seal(actor, scene.reader, sender=person))
    reply = messages.seal(scene.reader, person)
    assert messages.send(scene.reader, reply).status_code == 200
    until = reply["header"]["id"]
    actor.browser.put("/v1/direct-messages/read", json={"org": scene.org, "with": scene.reader.id, "until": until})


# --- agents, sign-in and keys (ADR-5003) ------------------------------------------------------------------------------


GENERATION = 2
"""The generation of a further agent: the stage's agent has the first."""


def confirmation(stage: Stage, agent: TestAgent, by: Actor, access: str = "full") -> Handover:
    """The confirmation of a further agent of the person by `by`, the person or the person's agent with its own
    certificate and chain (ADR-5003), for the kind of access the hub gives it: the agent enters the log of each
    organization of the person, with its copies of the keys."""
    person, recipient, acting = stage.person, own.agent_actor(stage.hub, agent), None
    if by.kind == "agent":
        [joined] = [
            entry["body"]
            for entry in stage.scene.draft.entries
            if entry["body"]["type"] == "agent_add" and entry["body"]["subject"] == by.id
        ]
        link = {"cert": joined["cert"], "gen": joined["gen"], "id": by.id, "pub": by.pub}
        acting = own.Confirming(by, [link])
        cert = acting.certificate(agent, person.id, GENERATION, access)
    else:
        cert = certificate(agent, person.id, person.identity, GENERATION, access=access)
    batches = [
        own.add_batch(draft, person, agent, gen=GENERATION, cert=cert, access=access, by=acting)
        for draft in (stage.scene.draft, stage.private)
    ]
    wraps = [stage.desk.wrap(by, person, 1, recipient)]
    return handover(agent, person.id, person.identity, gen=GENERATION, cert=cert, batches=batches, cred_wraps=wraps)


def everywhere(stage: Stage) -> None:
    """The person's client adds the person's agent to the private organization as well, as it does by itself
    (`web/src/core/jobs/agents.ts`): the scene's agent was confirmed before that organization existed."""
    [joined] = [
        {name: entry["body"][name] for name in ("subject", "user", "pub", "gen", "cert", "alongside", "access")}
        for entry in stage.scene.draft.entries
        if entry["body"]["type"] == "agent_add" and entry["body"]["subject"] == stage.agent.id
    ]
    draft = stage.private
    draft.add("agent_add", stage.person, **joined)
    wraps = [draft.wrap(stage.person, *slot, stage.agent) for slot in own.readable(draft)]
    draft.append(stage.person, wraps)


@case("writer", session_refused=True, apart=frozenset({"membership_entry"}))
def agent_connect(stage: Stage) -> None:
    """A further agent of the person. The entry of an agent that confirms it carries the chain to the person's
    signature (`membership_entry`); everything else the hub keeps is the same."""
    everywhere(stage)
    agent = own.paired(stage.hub)
    made = confirmation(stage, agent, stage.actor)
    client = stage.client
    if not stage.as_agent:
        # the person's fresh sign-in for exactly this pairing; the agent signs with its own key
        client = stage.also(gesture_client(stage.hub, UUID(stage.person.id), agent.agent_id))
    client.post("/v1/me/agents", json=made.body)


def made_orchestrator(stage: Stage, access: str = "session") -> tuple[orchestrator_suite.Scene, TestAgent, Any]:
    """A session of the person's private organization made an orchestrator by the one who acts, up to the handover."""
    everywhere(stage)
    person, client = stage.person, stage.actor.browser
    device = stage.world.device("platform")
    task, session = orchestrator_suite.insert_session(stage.hub, stage.private, person, device)
    scene = orchestrator_suite.Scene(stage.world, stage.desk.fleet, person, stage.private, device, task, session)
    client.post(scene.path, json={})
    agent = new_agent(stage.hub)
    keys = scene.device_client().post(
        "/v1/device/orchestrator-pairings", json=orchestrator_suite.registration(scene, agent)
    )
    assert keys.status_code == 200, keys.text
    made = confirmation(stage, agent, stage.actor, access)
    if not stage.as_agent:
        client = stage.also(gesture_client(stage.hub, UUID(person.id), agent.agent_id))
    client.post("/v1/me/agents", json=made.body)
    return scene, agent, made


@case("writer", session_refused=True, apart=frozenset({"membership_entry"}))
def orchestrator_make(stage: Stage) -> None:
    """A session made an orchestrator, and its handover, signed by the one who confirmed it. The entry carries the
    chain of an agent's confirmation as in `agent_connect`."""
    scene, agent, made = made_orchestrator(stage)
    body = orchestrator_suite.handover_body(scene, agent, made.secret, signer=stage.actor.identity)
    stage.actor.browser.post(f"/v1/agent-pairings/{agent.agent_id}/orchestrator-handover", json=body)


@case("writer", session_refused=True)
def agent_revoke(stage: Stage) -> None:
    """One agent, then every agent of the person."""
    client = stage.actor.browser
    client.delete(victim(stage.hub, stage.person.id))
    client.delete("/v1/me/agents")


@case("writer")
def agent_renewal(stage: Stage) -> None:
    """The renewal of an agent's full access as the person's identity signed it: no agent can sign one (ADR-4880), and
    whoever of the person hands it over, the hub stores the same."""
    agent, now, gen = stored_agent(stage.hub, UUID(stage.person.id)), stage.hub.clock(), 9
    stage.desk.fleet.execute(
        "UPDATE hub.agent SET own_identity = true, gen = %s, cert = %s, user_ct = %s, bundle_ct = NULL WHERE id = %s",
        gen,
        bytes(64),
        bytes(140),
        agent.agent_id,
    )
    signed = agent_format.sign_fresh(
        stage.person.identity.sig,
        agent_id=str(agent.agent_id),
        agent_sig=agent.identity.sig_public(),
        gen=gen,
        issued_at=now,
        user_id=stage.person.id,
    )
    stage.actor.browser.put(f"/v1/me/agents/{agent.agent_id}/renewal", json=signed)


@case("writer", session_refused=True)
def passkey_remove(stage: Stage) -> None:
    key = Person(stage.hub, stage.person.id, stage.person.browser)
    stage.actor.browser.delete(f"/v1/passkeys/{b64url_encode(key.credential_id)}")


@case("writer", session_refused=True, apart=frozenset({"agent_passkey", "audit", "ceremony", "row_history"}))
def passkey_add(stage: Stage) -> None:
    """A passkey added. The person's gesture comes first and is audited; the agent's own signature is its request, and
    the passkey becomes the agent's own (ADR-5003 section 8, `test_key_forms.py`)."""
    client, key = stage.actor.browser, Person(stage.hub, stage.person.id, stage.person.browser)
    asked = {"add": True} if stage.as_agent else {"add": True, "assertion": key.assertion()}
    begun = client.post("/v1/passkeys/register/begin", json=asked).json()
    made = key.authenticator.create(begun["options"])
    client.post("/v1/passkeys/register/finish", json={"ceremony_id": begun["ceremony_id"], "credential": made})


@case("writer", session_refused=True)
def recovery_begin(stage: Stage) -> None:
    """A new recovery code begun."""
    stage.actor.browser.post("/v1/me/recovery/begin", json={})


@case("writer", session_refused=True, apart=frozenset({"audit", "bundle_stage", "identity_bundle", "row_history"}))
def bundle_replace(stage: Stage) -> None:
    """The person's identity sealed for one of the person's passkeys: the person's client writes it, the agent's bundle
    waits beside the stored one until that client proved it (ADR-5003 section 8, `test_key_forms.py`)."""
    person = stage.person
    slot = passkey_slot(Person(stage.hub, person.id, person.browser).credential_id)
    sealed = seal_bundle(secrets.token_bytes(32), person.id, slot, person.identity)
    stage.actor.browser.put(f"/v1/me/bundles/{slot}", json={"bundle_ct": sealed})


@case("writer", session_refused=True, apart=frozenset({"ceremony", "row_history", "step_confirmation"}))
def step_confirm(stage: Stage) -> None:
    """A step the gate holds, confirmed and then taken: the person gives the passkey gesture for a request of the
    agent, the agent the proof of its own key for its own request (ADR-5003 section 8, `test_agent_proof.py`)."""
    asking = stage.agent.browser
    key = Person(stage.hub, stage.person.id, stage.person.browser)
    path = approval_key_path(stage.checkpoints, stage.person.id)
    ident = required(asking.delete(path), proof=True)
    gesture = {"assertion": key.assertion()}  # made on both sides and sent by the person alone: an agent has none
    answer = {"proof": step_proof(asking, ident)} if stage.as_agent else gesture
    stage.actor.browser.post(f"/v1/me/step-confirmations/{ident}/confirm", json=answer)
    taken = asking.delete(path)
    assert taken.status_code == 200, taken.text


@case("writer", session_refused=True)
def credentials_rotate(stage: Stage) -> None:
    """The person's credential key replaced, with every record sealed again."""
    suite, desk, actor, person = rotate_suite, stage.desk, stage.actor, stage.person
    _writer, stored = suite._setup(desk)
    records = [
        desk.record(
            person,
            kind,
            version=record["header"]["version"] + 1,
            epoch=2,
            author=actor,
            record_id=record["header"]["id"],
            key=desk.key_only(person, 2),
        )
        for kind, record in sorted(stored.items())
    ]
    readers = [person, stage.agent, stage.scene.device, stage.scene.other_device]
    suite._rotate(actor, 2, [desk.wrap(actor, person, 2, reader) for reader in readers], records)


@case("admin", session_refused=True)
def admin_appoint(stage: Stage) -> None:
    Appointment(stage.checkpoints, "role", by=stage.actor).send(stage.actor.browser)


@case("admin", session_refused=True)
def admin_invite(stage: Stage) -> None:
    Appointment(stage.checkpoints, "invite", by=stage.actor).send(stage.actor.browser)


@case("admin", session_refused=True)
def organization_trust(stage: Stage) -> None:
    """The person confirms the membership log of the organization."""
    stage.desk.fleet.execute("UPDATE hub.device SET features = array_append(features, 'log.trust')")
    draft = stage.scene.draft
    draft.add("trust", stage.actor, subject=stage.person.id)
    draft.post(stage.actor)


@case("writer", session_refused=True)
def message_confirm(stage: Stage) -> None:
    """A message a session of the person holds back until the person allows it."""
    suite, desk = telegram_suite, stage.desk
    scene = suite._scene(desk, stage.private)
    assert suite._send(stage.person, scene.item, True).status_code == 200
    operation = suite._operation(desk, scene.session)
    held, _again = suite._held(suite._use(desk, scene.own.device, scene.item, scene.session, operation))
    assert held is not None
    suite._decide(stage.actor, scene.item, operation, True)


@case("writer", session_refused=True)
def session_confirm(stage: Stage) -> None:
    """A session that wants to use an SSH key of the person."""
    suite = vault_suite
    scene = suite._ssh(stage.desk, stage.private)
    released = suite._vm(stage.person, scene.key, scene.task, minutes=60, confirm=True)
    assert released.status_code == 200, released.text
    suite._confirm(stage.actor, scene.key, scene.session)


@case("writer", session_refused=True)
def confirmation_settings(stage: Stage) -> None:
    """Whether the person is asked: per item in a work VM, per message and per mail."""
    desk, private = stage.desk, stage.private
    ssh, telegram = vault_suite._ssh(desk, private), telegram_suite._scene(desk, private)
    mailbox = mailbox_suite._mailbox(stage.desk, stage.person, [stage.scene.wg])
    vault_suite._vm(stage.actor, ssh.token, ssh.task, minutes=60)
    telegram_suite._send(stage.actor, telegram.item, True)
    mailbox_suite._write(stage.actor, mailbox)
