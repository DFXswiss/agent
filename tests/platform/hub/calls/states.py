"""What an endpoint of `lines.py` answers about: one function per `state` of a line, built on the helpers of the suite
of its area. A state may send requests of its own; the measurement takes the newest answer, the one of the line."""

from __future__ import annotations

import secrets
from collections.abc import Callable
from dataclasses import replace
from datetime import timedelta
from typing import Any
from uuid import UUID

from agent_hub.centralbuilds import loop, seams
from agent_hub.centralbuilds import store as build_store
from agent_hub.community import crypto as community_format
from agent_hub.config import LokiLogin
from agent_hub.crypto import context, runlog
from agent_hub.crypto.encoding import b64u_encode, canonical
from agent_hub.loki import client as loki_client
from agent_hub.release import update
from tests.platform.hub.analysis.support import Reads
from tests.platform.hub.attachments.test_attachments import put, seal, upload
from tests.platform.hub.auth import test_approval_passkeys as passkeys
from tests.platform.hub.auth.authenticator import FakeBrowser, seed_invite
from tests.platform.hub.auth.test_passkeys_manage import assertion, proof_begin
from tests.platform.hub.billing.support import Bill
from tests.platform.hub.calls.stage import Stage
from tests.platform.hub.capacity import test_moves as moves
from tests.platform.hub.central import test_central as central
from tests.platform.hub.central import test_minted as minted_tokens
from tests.platform.hub.central import test_renewals as renewals
from tests.platform.hub.centralbuilds import test_routes as builds
from tests.platform.hub.centralbuilds import test_store as build_rules
from tests.platform.hub.ciplace import test_routes as ciplace
from tests.platform.hub.community.conftest import Community
from tests.platform.hub.contexts import test_core_writer_read as core_writers
from tests.platform.hub.contexts import test_mirror_session_checks as mirror_checks
from tests.platform.hub.contexts import test_mirror_session_list as mirror_list
from tests.platform.hub.contexts import test_mirror_session_read as mirror_read
from tests.platform.hub.contexts import test_pr_links as pr_links
from tests.platform.hub.contexts.test_core_local_ci_read import record as local_ci
from tests.platform.hub.contexts.test_core_pull_read import kept
from tests.platform.hub.contexts.test_core_pull_task import SHA, repo
from tests.platform.hub.contexts.test_core_reviews_read import record as review
from tests.platform.hub.contexts.test_pr_involvement import REPO
from tests.platform.hub.costs.support import OPUS, Costs
from tests.platform.hub.credentials.support import Desk as CredentialDesk
from tests.platform.hub.deploy.support import Bench as DeployBench
from tests.platform.hub.ghmirror.support import HEAD as MIRRORED_HEAD
from tests.platform.hub.ghmirror.test_checks import status as check_status
from tests.platform.hub.ghmirror.test_reviews import review as pull_review
from tests.platform.hub.github.support import Studio
from tests.platform.hub.guestlink.support import Bench as GuestBench
from tests.platform.hub.images.support import Bench as ImageBench
from tests.platform.hub.launcher.support import Bench as LauncherBench
from tests.platform.hub.launcher.support import start_params
from tests.platform.hub.loki import support as loki
from tests.platform.hub.loki.support import LogStore
from tests.platform.hub.macbooking import test_booking as mac
from tests.platform.hub.merging import support as merging
from tests.platform.hub.merging.test_merge_conditions import NUMBER, check, decided, facts, rules
from tests.platform.hub.milestones.support import Board
from tests.platform.hub.monitoring.support import insert_sample
from tests.platform.hub.orgs.support import Actor, new_id
from tests.platform.hub.release.canary_support import COMMIT, Release
from tests.platform.hub.reports import support as reports
from tests.platform.hub.repos.test_repos import SEALED as SEALED_WATCH
from tests.platform.hub.sprints import support as sprints
from tests.platform.hub.sprints.support import scrum
from tests.platform.hub.subscriptions import test_org_kas as org_kas
from tests.platform.hub.subscriptions import test_org_owned as org_owned
from tests.platform.hub.usage.support import Meter


def community(stage: Stage) -> None:
    """A member who holds the community's key."""
    stage.clients["member"] = Community(stage.hub).founder().client


def community_empty(stage: Stage) -> None:
    """A member of a community without a key, and the first key it makes."""
    found, key = Community(stage.hub).member(), secrets.token_bytes(32)
    stage.clients["member"] = found.client
    stage.values["body"] = {**found.self_wrap(key), "key_check": b64u_encode(community_format.key_check(key, 1))}


def pull(stage: Stage) -> None:
    """A pull request of a core repository as the hub's reader keeps it, with its records and one change."""
    repo_id = repo(stage.ops, REPO.lower())
    stage.core_org()
    kept(stage.ops, repo_id)
    for run in (1, 2):
        review(stage.ops, repo_id, SHA, run)
    stage.outbox.desk.execute(
        "INSERT INTO hub.core_pull_change (id, org_id, repo_id, number, at, kind, to_value, cause)"
        " VALUES (%s, %s, %s, 7, %s, 'ci', 'success', 'reconcile')",
        new_id(),
        stage.scene.org,
        repo_id,
        stage.hub.clock(),
    )
    owner, name = REPO.split("/")
    stage.values.update(owner=owner, name=name, number="7", head=SHA, repo=repo_id)


def core_writer(stage: Stage) -> None:
    """A core repository the platform's GitHub App writes, with an open pull request from a fork whose branch name a
    task wrote in the repository as well."""
    repo_id = repo(stage.ops, REPO.lower())
    stage.core_org()
    core_writers.reach(stage.ops, REPO.lower())
    core_writers.pulled(stage.ops, repo_id, fork=True)
    core_writers.wrote(stage.ops, repo_id, stage.values["task"])
    core_writers.record(stage.ops)
    owner, name = REPO.split("/")
    stage.values.update(owner=owner, name=name)


def noted(stage: Stage) -> None:
    """The pull request of `pull` with one note of a task about it (ADR-2925)."""
    pull(stage)
    stage.outbox.desk.execute(
        "INSERT INTO hub.pull_note (id, org_id, wg_id, repo_id, number, class, head_sha, session_id, task_id, at)"
        " VALUES (%s, %s, %s, %s, 7, 'hint', %s, %s, %s, %s)",
        new_id(),
        stage.scene.org,
        stage.scene.wg,
        stage.values["repo"],
        SHA,
        stage.values["session"],
        stage.values["task"],
        stage.hub.clock(),
    )


def mirrored(stage: Stage) -> None:
    """A pull request of a core repository both the reader and the mirror hold, with a comment and a review, and an
    operation of the session that reads it."""
    stage.core_org()
    with stage.hub.app.state.hub.pool.connection() as connection:
        connection.autocommit = True
        found = mirror_list.Listing(stage.ops, connection, connection)
        found.deliver(found.comment(901), pull_review(found.double, "submitted", found.second))
        for asking in (found.reads, found.lists):
            found.bind(asking, "number", mirror_read.NUMBER)
        found.bind(found.asks, "repository", "")
        connection.autocommit = False
    found.reader(comments=1)
    owner, name = mirror_read.NAME.split("/")
    values = {
        "number": str(mirror_read.NUMBER),
        "session": found.session,
        "operation": found.reads,
        "listing": found.lists,
        "pulls": found.asks,
    }
    stage.values.update(owner=owner, name=name, **values)


def mirrored_checks(stage: Stage) -> None:
    """The same with a failed job of a workflow run and a status of the pull request's head."""
    stage.core_org()
    with stage.hub.app.state.hub.pool.connection() as connection:
        connection.autocommit = True
        found = mirror_checks.Checks(stage.ops, connection, connection)
        found.send(
            mirror_checks.flow(900, 501, conclusion="failure"),
            mirror_checks.job(11, 501, "failure"),
            ("status", check_status(21, "success", 1)),
        )
        found.agree()
        for asking in found.asking.values():
            found.bind(asking, "number", mirror_read.NUMBER)
        connection.autocommit = False
    owner, name = mirror_read.NAME.split("/")
    values = {
        "number": str(mirror_read.NUMBER),
        "head": MIRRORED_HEAD,
        "session": found.session,
        "operation": found.asking["checks"],
        "listing": found.asking["runs"],
    }
    stage.values.update(owner=owner, name=name, **values)


def checked(stage: Stage) -> None:
    pull(stage)
    local_ci(stage.ops, stage.values["repo"])


def ignored(stage: Stage) -> None:
    pull(stage)
    path = f"/v1/orgs/{stage.scene.org}/pulls/ignores"
    answer = stage.scene.writer.browser.post(path, json={"repo": REPO, "number": 7})
    assert answer.status_code == 200, answer.text
    stage.values["id"] = answer.json()["id"]


def merge(stage: Stage) -> None:
    """A pull request with the hub's stored decision, its facts and a finished check."""
    merging.pull(stage.checkpoints, NUMBER, task=stage.values["task"])
    decided(stage.checkpoints, rules())
    facts(stage.checkpoints)
    check(stage.checkpoints, "check", 1)
    stage.values.update(owner="DFXswiss", name="agent", number=str(NUMBER))


def attachment(stage: Stage) -> None:
    file = seal()
    upload(stage.scene.writer.browser, stage.scene.wg, file)
    stage.values.update(object=file.object_id, index="0")


def samples(stage: Stage) -> None:
    """A session of five minutes ago with its use, an operation, an audit row and a monitoring sample."""
    reads = Reads(stage.scene, stage.fleet)
    at = reads.ago(minutes=5)
    task = reads.task(at)
    session = reads.session(task, at)
    reads.usage(session, 3, 1000, 1500)
    reads.operation(session, at)
    reads.audit("operation.accepted", at, task=task, session=session)
    stage.values["session"] = session
    insert_sample(stage.hub, "session", session, at, stage.scene.device.id, cpu_ratio=0.25)


def guest(stage: Stage) -> None:
    bench = GuestBench.build(stage.world, stage.fleet)
    bench.enrolled()
    stage.clients["platform"] = bench.client


def launcher(stage: Stage) -> None:
    bench = LauncherBench.build(stage.world, stage.fleet)
    bench.enqueue("start", start_params())
    stage.clients["platform"] = bench.client


def images_built(stage: Stage) -> None:
    """A published image and a build of the next one, placed on the device."""
    bench = ImageBench.build(stage.world, stage.fleet)
    bench.publish()
    bench.place(bench.order(commit="b" * 40)["build"]["id"])
    stage.clients["platform"] = bench.client


def ok(answer: Any) -> Any:
    assert answer.status_code == 200, answer.text
    return answer.json()


def pinned(stage: Stage) -> None:
    ok(stage.scene.writer.browser.put(f"/v1/tasks/{stage.values['task']}/pin", json={}))


def member(stage: Stage) -> None:
    """A person signed in with a passkey, and the proof that begins the registration of an approval passkey."""
    browser = FakeBrowser(stage.hub)
    account = browser.register(seed_invite(stage.hub))
    client = browser.client(browser.login(account))
    stage.clients["member"] = client
    stage.values["proof"] = assertion(browser, account.credential_id, proof_begin(client))


def approval_begun(stage: Stage) -> None:
    browser = FakeBrowser(stage.hub)
    account = browser.register(seed_invite(stage.hub))
    client = browser.client(browser.login(account))
    begun = ok(passkeys.begin(browser, client, account))
    stage.clients["member"] = client
    stage.values["body"] = {
        "ceremony_id": begun["ceremony_id"],
        "credential": browser.authenticator.create(begun["options"]),
    }


def approval_key(stage: Stage) -> None:
    browser = FakeBrowser(stage.hub)
    account = browser.register(seed_invite(stage.hub))
    client = browser.client(browser.login(account))
    stage.clients["member"] = client
    stage.values["credential_id"] = passkeys.register(browser, client, account)


def milestone(stage: Stage) -> None:
    """A milestone with an item, a task and a pull request, and what the calls add to it."""
    board, admin = Board(stage.scene), stage.scene.admin
    found, item = board.created(), new_id()
    added = ok(board.add_pr(admin, found, board.link(number=1)))
    task = ok(board.add_task(admin, found, board.task()))
    stage.values.update(
        milestone=found,
        item=board.item(admin, found),
        pull_link=added["pr"]["id"],
        task_link=task["task"]["id"],
        new_pull=board.link(number=2).body(),
        new_item={"id": item, "event": board.event(admin, "milestone.item", item)},
    )
    fresh = new_id()
    stage.values["new_milestone"] = {
        "id": fresh,
        "responsible_id": admin.id,
        "target": {"day": "2026-12-31", "zone": "UTC"},
        "event": board.event(admin, "milestone.profile", fresh),
    }


def sprint(stage: Stage) -> None:
    stage.values["board"], _topic = scrum(stage.outbox.desk)
    stage.values["sprint"] = new_id()


def sprint_planned(stage: Stage) -> None:
    desk = stage.outbox.desk
    stage.values["board"], stage.values["topic"] = scrum(desk)
    stage.values["sprint"] = sprints.sprint_of(desk, stage.values["board"])


def sprint_archived(stage: Stage) -> None:
    sprint_planned(stage)
    ok(sprints.act(stage.outbox.desk, stage.values["sprint"], "archive"))


def sprint_running(stage: Stage) -> None:
    """A started sprint with two of its topic's three tasks, and the reports built from them."""
    desk = stage.outbox.desk
    sprint_planned(stage)
    tasks = sprints.in_topic(desk, stage.values["topic"], 3)
    for task in tasks[:2]:
        sprints.planned(desk, task, stage.values["sprint"])
    sprints.start(desk, stage.values["sprint"])
    reports.project(desk)


def sprint_completed(stage: Stage) -> None:
    """The running sprint completed, and the reports built from it."""
    sprint_running(stage)
    desk = stage.outbox.desk
    ok(sprints.act(desk, stage.values["sprint"], "complete"))
    reports.project(desk)


def kanban(stage: Stage) -> None:
    """A board by urgency whose first column holds two tasks."""
    desk = stage.outbox.desk
    topic, column = sprints.topic(desk), new_id()
    sprints.in_topic(desk, topic, 2)
    shown = sprints.column(column, "todo", "inProgress", "completed")
    board, _stored = sprints.board_of(desk, topic, shown, swimlane="urgency")
    stage.values.update(board=board, column=column)


def link(stage: Stage) -> None:
    """A pull request the session registered."""
    assert pr_links.post(stage.checkpoints, stage.values["session"])[0] == 200
    stage.values.update(epoch="1", tag=pr_links.TAG)


def upload_begun(stage: Stage) -> None:
    """An attachment and a checkpoint whose chunks are stored, and a further attachment without one."""
    file, fresh = seal(), seal()
    ok(put(stage.scene.writer.browser, stage.scene.wg, file, 0))
    saved = stage.checkpoints.seal(stage.values["task"], stage.values["session"])
    stage.checkpoints.upload(saved, stage.values["session"])
    stage.values.update(
        object=file.object_id,
        fresh=fresh.object_id,
        index="0",
        chunk=b64u_encode(fresh.chunks[0]),
        file=file.values,
        checkpoint=saved.object_id,
        manifest=saved.manifest,
        sig=saved.sig,
    )


def piece(stage: Stage) -> None:
    """A piece of a new checkpoint, the largest the hub takes (2 MiB and the 28 bytes of nonce and tag)."""
    ct = secrets.token_bytes(context.CHUNK_CT_BYTES)
    stage.values.update(object=new_id(), index="0", ct=b64u_encode(ct), size=len(ct))


def piece_stored(stage: Stage) -> None:
    """A committed checkpoint of one piece, the largest the hub takes."""
    task, session = stage.values["task"], stage.values["session"]
    saved = stage.checkpoints.saved(task, session, [secrets.token_bytes(context.CHUNK_BYTES)])
    stage.values.update(object=saved.object_id, index="0")


def log_piece_stored(stage: Stage) -> None:
    """A complete log of one piece, the largest of a log (256 KiB), whose bytes lie in the hub's store."""
    task, session = stage.values["task"], stage.values["session"]
    log = stage.checkpoints.outside(stage.checkpoints.logged(task, session, secrets.token_bytes(runlog.CHUNK_BYTES)))
    stage.values.update(object=log.object_id, index="0")


def watched(stage: Stage) -> None:
    body = {"id": new_id(), "wg_id": stage.scene.wg, "epoch": 1, "sealed": SEALED_WATCH}
    stage.values["id"] = ok(stage.scene.admin.browser.post(f"/v1/orgs/{stage.scene.org}/repo-watches", json=body))["id"]


def merge_open(stage: Stage) -> None:
    """An open merge request of the writer, a merge manager and a merge order."""
    merging.pull(stage.checkpoints, NUMBER, task=stage.values["task"])
    assert merging.grant(stage.checkpoints, stage.scene.writer.id)[0] == 200
    status, request = merging.ask(stage.checkpoints, stage.scene.writer, NUMBER)
    assert status == 200, request
    stage.values.update(
        request=request["id"],
        manager=merging.manage(stage.checkpoints)["id"],
        order=merging.open_order(stage.checkpoints),
    )


def deploy(stage: Stage) -> None:
    """A deploy target whose device signs its status and its proposal itself."""
    bench = DeployBench(credentials(stage))
    target, device = bench.created()
    stage.values.update(id=target, body=bench.status(target, device), proposal=bench.proposal(target, device)[0])

    class Signed:
        def request(self, method: str, path: str, *, json: Any) -> Any:
            return bench.device(method, path, device, target, body=canonical(json))

    stage.clients["deploy"] = Signed()


def credentials(stage: Stage) -> CredentialDesk:
    """The scene as the credentials suites use it: the people's keys on top."""
    desk = CredentialDesk(stage.world, stage.fleet, stage.scene)
    for user in (stage.scene.admin, stage.scene.writer, stage.scene.reader, stage.scene.stranger):
        desk.ck(user, 1)
    return desk


def kas(stage: Stage) -> None:
    """An admin's own login from before, sealed again for the organization."""
    studio, admin = Studio(credentials(stage)), stage.scene.admin
    org_owned._first_key(studio)
    own = org_kas._own(studio, admin)
    record = org_kas._org_record(studio, own["header"]["id"], 2, admin, body=org_kas.OWN_BODY)
    stage.values["body"] = {"record": record, "expected_version": 1}


def kas_stored(stage: Stage) -> None:
    """The organization's login, stored by the admin."""
    studio = Studio(credentials(stage))
    org_owned._first_key(studio)
    stage.values["record"] = org_kas._stored(studio)


def costs(stage: Stage) -> None:
    """A task of the writer whose session used tokens of a model."""
    found = Costs(Bill(Meter(stage.ops)))
    found.bill.platform()
    found.bill.add_prices()
    _task, session = found.session(model=OPUS)
    found.usage(session, OPUS, input_tokens=1000, output_tokens=500, cost_micro_usd=5000)
    found.hub.clock.advance(1)  # the period ends at the clock: the use lies before it


def mac_booked(stage: Stage) -> None:
    """A Mac the workgroup booked for one session, its minimum period over, and a second session."""
    bill = Bill(Meter(stage.ops))
    mac.scene(bill)
    operation, asked = mac.ask(stage.ops, bill.meter.session()[1])
    stage.ops.finish(operation)
    booking = asked["mac_booking"]["booking_id"]
    passed = stage.hub.clock() - timedelta(seconds=1)
    bill.execute("UPDATE hub.mac_booking SET minimum_until = %s WHERE id = %s", passed, booking)
    stage.values.update(booking=booking, session=bill.meter.session()[1])


def pair(stage: Stage, desk: CredentialDesk, function: str) -> tuple[Actor, Actor]:
    """A device of the platform and a central executor that takes `function`."""
    runner, executor = desk.fleet.platform_device()[0], desk.fleet.platform_device()[0]
    for device in (runner, executor):
        central.join(desk, device)
    ok(central.post(desk, central.certificate(desk, executor)))
    central.features(desk, executor, function)
    stage.clients["executor"] = desk.client(executor)
    return runner, executor


def renewal(stage: Stage) -> None:
    desk = credentials(stage)
    runner, executor = pair(stage, desk, renewals.MEASUREMENT)
    record = renewals.further(desk, stage.scene.writer)
    ok(renewals.hand(desk, runner, record, [renewals.sealed(desk, runner, executor, record)]))
    [listed] = central.central_state(desk, executor)["renewals"]
    stage.values["handover"] = listed["handover_id"]


def minted(stage: Stage) -> None:
    desk = credentials(stage)
    runner, executor = pair(stage, desk, minted_tokens.REVOCATION)
    writer = stage.scene.writer
    ok(minted_tokens.hand(desk, runner, writer, [minted_tokens.sealed(desk, runner, executor, writer)]))
    [listed] = central.central_state(desk, executor)["minted"]
    stage.values["handover"] = listed["handover_id"]


def central_build(stage: Stage, state: str, runner: Actor | None = None) -> CredentialDesk:
    """A build of a central rule in `state`, with its executor."""
    desk = credentials(stage)
    executor: Actor = desk.fleet.platform_device()[0]
    ok(central.post(desk, central.certificate(desk, executor)))
    central.features(desk, executor, build_store.FEATURE)
    renewals.online(desk, executor)
    stage.monkeypatch.setattr(seams, "rules", lambda connection: [build_rules.item()])
    stage.monkeypatch.setattr(seams, "channel", lambda connection, device: build_rules.CHANNEL)
    device = None if runner is None else runner.id
    stage.values["build"] = builds._waiting(desk, executor, state=state, device=device)
    stage.clients["executor"] = desk.client(executor)
    return desk


def judged(stage: Stage) -> None:
    central_build(stage, loop.JUDGE)


def building(stage: Stage) -> None:
    runner: Actor = stage.fleet.platform_device()[0]
    desk = central_build(stage, loop.BUILDING, runner)
    central.features(desk, runner, build_store.DEVICE_FEATURE)
    with stage.hub.pool.connection() as connection, connection.transaction():
        build_rules._fixed_task(connection)
    stage.clients["platform"] = desk.client(runner)


def placement(stage: Stage) -> None:
    """A CI check a session's device asked to place, placed on the other device."""
    desk = stage.outbox.desk
    for device in (desk.scene.device, desk.scene.other_device):
        desk.online(device, moves.ROOM)
    scene = moves.Moves(desk, stage.fleet)
    session = ciplace.linked(scene)
    placed = ciplace.placed(scene, session, cpus=1)
    assert placed["state"] == "placed", placed
    target = next(d for d in (scene.short, scene.room) if d.id == placed["target_id"])
    stage.clients["target"] = stage.fleet.client(target)
    stage.values.update(session=session, id=placed["id"])


def queue_placed(stage: Stage) -> None:
    """A check of the hub's own queue on a device: the placement of `placement`, ordered by a head of the hub."""
    placement(stage)
    desk, now, head, of_head = stage.outbox.desk, stage.hub.clock(), new_id(), new_id()
    desk.execute(
        "INSERT INTO hub.ci_head (id, org_id, repo_id, number, head_sha, base, digest, wg_id, task_id, session_id,"
        " priority, state, post_after, created_at) SELECT %s, org_id, %s, 7, %s, 'develop', '0123456789ab', wg_id,"
        " task_id, id, 2, 'open', %s, %s FROM hub.session WHERE id = %s",
        head,
        repo(stage.ops, REPO.lower()),
        SHA,
        now,
        now,
        stage.values["session"],
    )
    desk.execute(
        "INSERT INTO hub.ci_check (id, head_id, org_id, name, place, command, cwd, cpus, timeout_seconds, n, attempt,"
        " held, state, not_before, created_at) VALUES (%s, %s, %s, 'lint', 0, 'make lint', '.', 1, 600, 1, 1, false,"
        " 'queued', %s, %s)",
        of_head,
        head,
        stage.scene.org,
        now,
        now,
    )
    desk.execute(
        "UPDATE hub.ci_placement SET check_id = %s, source_id = NULL, ticket = NULL, epoch = NULL, order_sealed = NULL"
        " WHERE id = %s",
        of_head,
        stage.values["id"],
    )


def image_placed(stage: Stage) -> None:
    bench = ImageBench.build(stage.world, stage.fleet)
    build = bench.order()["build"]["id"]
    bench.place(build)
    stage.clients["platform"] = bench.client
    stage.values["id"] = build


def image_task(stage: Stage) -> None:
    stage.values["task"] = str(ImageBench.build(stage.world, stage.fleet).task)


def guest_waiting(stage: Stage) -> None:
    """A guest with its single-use code, and one that signed in."""
    bench = GuestBench.build(stage.world, stage.fleet)
    stage.clients["platform"] = bench.client
    stage.values["health"] = bench.enrolled("wvm-0a1b2c3e").health_body(stage.hub)
    stage.values["enroll"] = bench.linked().enroll_body()


def release_update(stage: Stage) -> None:
    """A device a production rollout closed, with the update the rollout ordered."""
    release = Release.approved(stage.checkpoints)
    release.merge()
    release.close()
    now, online = stage.hub.clock(), stage.hub.app.state.hub.config.device_online_seconds
    with stage.hub.pool.connection() as connection, connection.transaction():
        device = UUID(release.device.id)
        assert update.run(connection, device, COMMIT, release.request, now=now, online=online).running
    stage.clients["platform"] = stage.checkpoints.client(release.device)
    stage.values["request"] = release.request


def logs(stage: Stage) -> None:
    """A released workgroup and an accepted query. The log store is a double that answers at once: the value is the
    hub's own share, not the time of the log store."""
    store = LogStore()
    stage.monkeypatch.setattr(loki_client, "transport", store.transport())
    state = stage.hub.app.state
    login = LokiLogin(loki.URL, loki.USER, loki.PASSWORD)
    state.hub = replace(state.hub, config=replace(state.hub.config, loki=login))
    found = loki.Logs(stage.ops, store)
    found.released()
    _task, session = found.session()
    stage.values.update(session=session, operation=found.accepted(session))


STATES: dict[str, Callable[[Stage], None]] = {
    prepare.__name__: prepare
    for prepare in (
        approval_begun,
        approval_key,
        attachment,
        building,
        checked,
        community,
        community_empty,
        core_writer,
        costs,
        deploy,
        guest,
        guest_waiting,
        ignored,
        image_placed,
        image_task,
        images_built,
        judged,
        kanban,
        kas,
        kas_stored,
        launcher,
        link,
        log_piece_stored,
        logs,
        mac_booked,
        member,
        merge,
        merge_open,
        milestone,
        minted,
        mirrored,
        mirrored_checks,
        noted,
        piece,
        piece_stored,
        pinned,
        placement,
        pull,
        queue_placed,
        release_update,
        renewal,
        samples,
        sprint,
        sprint_archived,
        sprint_completed,
        sprint_planned,
        sprint_running,
        upload_begun,
        watched,
    )
}
