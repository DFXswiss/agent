"""The CI controller builds the image of each new branch head (`agent_runner.ci.controller`, ADR-865, spec 16 section
18.8): the head of a build rule's branch, one build per rule at a time, a newer head replacing a waiting one, the
registry deciding first after a restart, the build through the runner's op `build`, the check and push of the archive
(`publish.py`, against the registry double), the commit status `agent/image`, the audit rows under the fixed task and
the metrics. The runner's socket and GitHub are the in-memory doubles of `test_controller.py`."""

from __future__ import annotations

import asyncio
import json
import os
import threading
from pathlib import Path
from typing import Any

import pytest

from agent_runner import vm_size
from agent_runner.ci.area import TARGET
from agent_runner.ci.controller import (
    ARCHIVE_KEEP_S,
    LEDGER,
    BuildRule,
    BuildRun,
    Controller,
    Head,
    Run,
    build_target,
)
from agent_runner.ci.definition import Check
from agent_runner.ci.link import LinkDown, LinkRefused
from agent_runner.ci.publish import OCI_MANIFEST, Publisher
from agent_runner.ci.repos import REGISTRY, Repository, parse

from .kit import FIXED, FIXED_TASK, REPO, SHA, config_data
from .oci import IMAGE, facts, image_entries, publisher, registry, write_tar
from .test_controller import FakeGitHub, FakeLink

NEW = "b" * 40
THIRD = "c" * 40
TASK_URL = "https://agent.test/tasks/{task_id}"
RULES = [
    {"branch": "develop", "image": IMAGE, "tag": "beta"},
    {"branch": "staging", "image": "example-org/example-stg", "tag": "stg"},
]


class BuildLink(FakeLink):
    """The runner's CI area with the op `build` (ADR-865)."""

    async def call(self, op: str, **body: Any) -> dict[str, Any]:
        if op != "build":
            return await super().call(op, **body)
        self.calls.append((op, body))
        failing = self.fail.get(op)
        if failing:
            raise failing.pop(0)
        self.next_check += 1
        check_id = f"ck-{self.next_check:012x}"
        self.results[check_id] = {"state": "running"}
        return {"check_id": check_id, "cpus": self.cores(body["build"])}


class BuildGitHub(FakeGitHub):
    def __init__(self, spool: Path) -> None:
        super().__init__(spool)
        self.open = []
        self.heads: dict[str, str | None] = {"develop": SHA}

    async def branch_head(self, repository: Repository, branch: str) -> str | None:
        self._fail("branch")
        return self.heads.get(branch)


class Setup:
    def __init__(self, tmp_path: Path, rules: list[dict[str, Any]] | None = None, **changes: Any) -> None:
        self.spool, self.images = tmp_path / "spool", tmp_path / "images"
        self.spool.mkdir(parents=True, exist_ok=True)
        self.images.mkdir(exist_ok=True)
        data = config_data(spool=str(self.spool), task_url=TASK_URL, images=str(self.images))
        data["repositories"][0].update(builds=rules if rules is not None else RULES[:1], build_cpus=8)
        if "build_size" in changes:  # an older configuration names the former size instead
            del data["repositories"][0]["build_cpus"]
        data["repositories"][0].update(changes)
        data["registries"] = {REGISTRY: {"credential_file": str(tmp_path / "registry.json")}}
        self.config = parse(data)
        self.clock = [100.0]
        self.logs: list[str] = []
        self.link, self.github = BuildLink(), BuildGitHub(self.spool)
        self.registry = registry(IMAGE, "example-org/example-stg")
        self.control = Controller(
            self.config,
            self.link,
            self.github,
            self.logs.append,
            clock=lambda: self.clock[0],
            wall=lambda: 1_000_000.0,
            publisher_for=lambda _registry: publisher(self.registry),
        )

    @property
    def rule(self) -> BuildRule:
        return self.control.build_rules[0]

    def statuses(self) -> list[tuple[str, str, str]]:
        return [
            (sha, state, text) for sha, context, state, text, _url in self.github.statuses if context == "agent/image"
        ]

    def archive(self, **changes: Any) -> dict[str, Any]:
        """A build's image archive in `images`, as the runner reports it."""
        name = f"{os.urandom(12).hex()}.tar"
        path = self.images / name
        write_tar(path, image_entries(**changes)[0])
        size, sha = facts(path)
        return {"name": name, "bytes": size, "sha256": sha}


def active_of(rule: BuildRule) -> BuildRun | None:
    return rule.active


async def settle(control: Controller) -> None:
    """Wait for the registry work of every rule (in its thread)."""
    for rule in control.build_rules:
        for run in (rule.active, rule.queued):
            if run is not None and run.task is not None:
                await asyncio.wait([run.task])


async def tick(control: Controller, *, poll: bool = False) -> None:
    if poll:
        await control.poll()
    await control.advance()
    await settle(control)


def test_a_new_head_is_built_published_and_its_channel_tag_moved(tmp_path: Path) -> None:
    setup = Setup(tmp_path)
    control, link, github = setup.control, setup.link, setup.github
    held = threading.Event()
    judge = Publisher.state

    def state(self: Publisher, image: str, sha: str, tag: str) -> str:
        held.wait(10)
        return judge(self, image, sha, tag)

    async def main() -> None:
        await control.poll()
        assert setup.rule.queued is not None
        assert setup.rule.queued.sha == SHA
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(Publisher, "state", state)
            await control.advance()  # the registry is asked in a thread
            await control.advance()  # still asking: nothing else happens
            assert setup.rule.active is not None
            assert setup.rule.active.phase == "judging"
            held.set()
            await settle(control)
        await control.advance()  # nothing at the registry: it builds
        assert setup.rule.active.phase == "running"
        body = link.ops("build")[0]
        assert body == {
            "owner": FIXED.body(),
            "archive": body["archive"],
            "key": f"{REPO}/build/develop@{SHA}",
            "build": {
                "repo": REPO,
                "branch": "develop",
                "sha": SHA,
                "cpus": 8,
                "timeout_seconds": 3600,
                "max_bytes": 8 * 1024**3,
            },
        }
        assert (setup.spool / body["archive"]).exists()
        assert setup.statuses() == [(SHA, "pending", "building")]
        link.finish("ck-000000000001", image=setup.archive())
        await tick(control)  # the archive is checked and pushed in a task
        await control.advance()

    asyncio.run(main())
    assert setup.registry.tags[(IMAGE, SHA)] == setup.registry.tags[(IMAGE, "beta")]
    assert setup.statuses()[-1] == (SHA, "success", f"published {IMAGE}:{SHA[:12]} and :beta")
    assert github.statuses[-1][4] == f"https://agent.test/tasks/{FIXED_TASK}"  # the fixed task
    assert list(setup.images.iterdir()) == []  # the archive is deleted
    assert [path.name for path in setup.spool.iterdir()] == [LEDGER]  # and the head's archive; the ledger stays
    audits = link.audits
    target = build_target(control.audit_key, REPO.lower(), "develop", SHA)
    assert TARGET.fullmatch(target)
    assert [(audit["task_id"], audit["target_id"], audit["result"]) for audit in audits] == [
        (FIXED_TASK, target, "ok"),
        (FIXED_TASK, target, "ok"),
    ]
    assert audits[0]["detail"] == {
        "stage": "accepted",
        "event": "push",
        "basis": "repository_task",
        "reason": None,
        "result": None,
        "cpus": 8,
        "duration_ms": None,
        "workvm_id": None,
    }
    assert audits[1]["detail"] == {
        **audits[0]["detail"],
        "stage": "ended",
        "result": "published",
        "duration_ms": 125_000,
        "workvm_id": "wvm-0000000a",
        "job_id": "j-00000000000a",  # JOB-TIMELINE: the build command's job names its timeline, as for a check
    }
    assert control.metrics.builds == {"published": 1}
    assert not any(IMAGE in line or ":beta" in line for line in setup.logs)  # log lines name the rule's index
    assert setup.rule.judged == {SHA}
    asyncio.run(tick(control, poll=True))  # the same head again: nothing
    assert setup.rule.queued is None
    assert setup.rule.active is None
    text = control.metrics.render([], 200.0, control.build_rules)
    assert 'agent_ci_builds_total{outcome="published"} 1' in text
    lines = text.splitlines()
    assert any(line.startswith("agent_ci_build_seconds_sum 0") for line in lines)
    assert any(line.startswith("agent_ci_builds_waiting 0") for line in lines)


def test_a_former_build_size_goes_to_the_runner_as_its_name(tmp_path: Path) -> None:
    """Review 1 of #1085 (ADR-1085 D4): the CI device of this repository is of class M5, where `xlarge` is 16 cores;
    the controller reads `build_size` by the class sold as 12, so it sends the name - to `capacity` and `build` - and
    the runner reads it by its own class; the audit rows record the 16 cores the runner reported."""
    setup = Setup(tmp_path, build_size="xlarge")
    control, link = setup.control, setup.link
    link.vm_class = vm_size.M5
    assert (setup.rule.repository.build_cpus, setup.rule.repository.build_size) == (12, "xlarge")

    async def main() -> None:
        await control.poll()
        await control.advance()
        await settle(control)
        await control.advance()
        assert setup.rule.active is not None
        assert setup.rule.active.phase == "running"
        link.finish("ck-000000000001", image=setup.archive())
        await tick(control)
        await control.advance()

    asyncio.run(main())
    assert link.ops("capacity") == [{"size": "xlarge"}]
    (body,) = link.ops("build")
    assert (body["build"].get("size"), "cpus" in body["build"]) == ("xlarge", False)
    ended = [audit["detail"] for audit in link.audits if audit["detail"]["stage"] == "ended"]
    assert [detail["cpus"] for detail in ended] == [16]


def test_a_poll_serves_pull_requests_and_build_rules_together(tmp_path: Path) -> None:
    """One controller with an open pull request and a build rule: the poll accepts the pull request's head and settles
    the ledger (`Controller._settle`) as well as it queues the branch's head; a build's own methods
    (`_settle_build`, `_supersede_build`) never take a pull request's place."""
    setup = Setup(tmp_path)
    setup.github.open = FakeGitHub(setup.spool).open  # pull request 7 at `SHA` into develop
    setup.github.heads["develop"] = NEW
    asyncio.run(tick(setup.control, poll=True))
    assert [head.number for head in setup.control.heads.values()] == [7]
    assert setup.rule.active is not None
    assert setup.rule.active.sha == NEW
    setup.github.heads["develop"] = THIRD  # a newer branch head while the first is judged or waits
    asyncio.run(tick(setup.control, poll=True))
    assert [head.number for head in setup.control.heads.values()] == [7]
    assert setup.rule.queued is not None
    assert setup.rule.queued.sha == THIRD


def test_after_a_restart_the_registry_decides_first(tmp_path: Path) -> None:
    setup = Setup(tmp_path, rules=RULES)
    setup.github.heads["staging"] = NEW
    double = setup.registry
    for name, sha in ((IMAGE, SHA), ("example-org/example-stg", NEW)):
        for blob in image_entries()[0]:
            if blob[1] is not None and blob[0].startswith("blobs/sha256/"):
                double.blobs[(name, "sha256:" + blob[0].rsplit("/", 1)[1])] = blob[1]
        double.tag(name, sha, OCI_MANIFEST, image_entries()[1])
    double.tag(IMAGE, "beta", OCI_MANIFEST, image_entries()[1])  # develop: both tags name the head
    asyncio.run(tick(setup.control, poll=True))
    asyncio.run(tick(setup.control))  # staging: the commit tag only, moved
    asyncio.run(tick(setup.control))
    assert setup.control.metrics.builds == {"unchanged": 1, "retagged": 1}
    assert setup.link.ops("build") == []
    assert double.tags[("example-org/example-stg", "stg")] == double.tags[("example-org/example-stg", NEW)]
    assert setup.statuses() == [(NEW, "success", f"published example-org/example-stg:{NEW[:12]} and :stg")]
    assert setup.link.audits == []  # no build: no audit row


def test_two_rules_of_one_image_on_the_same_head_build_it_once(tmp_path: Path) -> None:
    """`develop` and `staging` on one commit (after a release): the second rule waits until the first ended, then only
    moves its own channel tag - the commit tag is written once."""
    rules = [
        {"branch": "develop", "image": IMAGE, "tag": "beta"},
        {"branch": "staging", "image": IMAGE, "tag": "stg"},
    ]
    setup = Setup(tmp_path, rules=rules)
    setup.github.heads["staging"] = SHA
    control, link = setup.control, setup.link
    asyncio.run(tick(control, poll=True))
    second = control.build_rules[1]
    assert second.active is not None
    assert (second.active.phase, second.active.task) == ("queued", None)  # waits for the first
    asyncio.run(tick(control))
    assert len(link.ops("build")) == 1
    link.finish("ck-000000000001", image=setup.archive())
    for _ in range(4):
        asyncio.run(tick(control))
    assert len(link.ops("build")) == 1
    assert control.metrics.builds == {"published": 1, "retagged": 1}
    tags = setup.registry.tags
    assert tags[(IMAGE, SHA)] == tags[(IMAGE, "beta")] == tags[(IMAGE, "stg")]
    puts = [path for method, _host, path in setup.registry.journal if method == "PUT" and "/manifests/" in path]
    assert puts.count(f"/v2/{IMAGE}/manifests/{SHA}") == 1


def test_a_registry_that_does_not_answer_is_asked_again_from_the_next_poll(tmp_path: Path) -> None:
    setup = Setup(tmp_path)
    setup.registry.faults["token"] = [(503, {})]
    asyncio.run(tick(setup.control, poll=True))
    asyncio.run(tick(setup.control))
    run = setup.rule.active
    assert run is not None
    assert (run.phase, run.retry_at) == ("queued", 160.0)
    assert setup.control.metrics.publish_errors == {"token": 1}
    asyncio.run(tick(setup.control))
    assert run.task is None  # not before the next poll
    setup.clock[0] = 160.0
    asyncio.run(tick(setup.control))
    asyncio.run(tick(setup.control))
    assert run.phase == "running"
    assert any("ci.publish_failed rule=0 call=token reason=server" in line for line in setup.logs)


def test_a_retag_that_fails_ends_the_head_error(tmp_path: Path) -> None:
    setup = Setup(tmp_path)
    double = setup.registry
    for name, data in image_entries()[0]:
        if data is not None and name.startswith("blobs/"):
            double.blobs[(IMAGE, "sha256:" + name.rsplit("/", 1)[1])] = data
    double.tag(IMAGE, SHA, OCI_MANIFEST, image_entries()[1])
    asyncio.run(tick(setup.control, poll=True))
    double.faults["manifest_put"] = [(500, {})]
    asyncio.run(tick(setup.control))
    asyncio.run(tick(setup.control))
    assert setup.control.metrics.builds == {"error": 1}
    assert setup.statuses() == [(SHA, "error", "error (publish_channel)")]


def test_a_newer_head_replaces_a_waiting_one_and_never_a_running_one(tmp_path: Path) -> None:
    setup = Setup(tmp_path)
    control, link, github = setup.control, setup.link, setup.github
    link.fits[8] = False
    asyncio.run(tick(control, poll=True))
    asyncio.run(control.advance())  # to build, but no room: it waits
    assert setup.rule.active is not None
    assert setup.rule.active.phase == "ready"
    assert any(
        line.startswith("agent_ci_builds_waiting 1")
        for line in control.metrics.render([], 1.0, control.build_rules).splitlines()
    )
    github.heads["develop"] = NEW
    asyncio.run(control.poll())
    assert control.metrics.builds["superseded"] == 1  # the waiting one goes, it never builds
    assert active_of(setup.rule) is None  # through a call: no narrowing, the ticks below change it
    assert setup.rule.queued is not None
    assert setup.rule.queued.sha == NEW
    link.fits[8] = True
    asyncio.run(tick(control))
    asyncio.run(tick(control))
    assert setup.rule.active is not None
    assert setup.rule.active.phase == "running"
    github.heads["develop"] = THIRD
    asyncio.run(control.poll())
    github.heads["develop"] = "d" * 40
    asyncio.run(control.poll())
    assert control.metrics.builds["superseded"] == 2  # the queued one goes, the running one stays
    assert setup.rule.active.sha == NEW
    assert setup.rule.queued is not None
    assert setup.rule.queued.sha == "d" * 40
    link.finish("ck-000000000001", "failed")
    asyncio.run(tick(control))
    assert setup.statuses()[-1] == (NEW, "failure", "failed")
    assert link.audits[-1]["detail"]["result"] == "failed"
    assert link.audits[-1]["result"] == "failed"
    asyncio.run(tick(control))
    assert setup.rule.active is not None
    assert setup.rule.active.sha == "d" * 40


def test_a_branch_that_is_missing_or_unreadable(tmp_path: Path) -> None:
    setup = Setup(tmp_path)
    setup.github.heads = {}
    asyncio.run(setup.control.poll())
    asyncio.run(setup.control.poll())
    assert setup.logs.count("ci.build_branch_missing rule=0") == 1
    setup.github.fail["branch"] = ["server_error"]
    asyncio.run(setup.control.poll())
    assert setup.control.metrics.github["branch"] == 1
    setup.github.heads = {"develop": SHA}
    asyncio.run(setup.control.poll())
    assert setup.rule.missing is False
    assert setup.rule.queued is not None
    asyncio.run(setup.control.poll())  # the same head: queued once
    assert setup.logs.count("ci.build_queued rule=0") == 1


@pytest.mark.parametrize(
    ("answer", "outcome", "status"),
    [
        ({"state": "timed_out"}, "failed", ("failure", "failed (timed_out)")),
        ({"state": "cancelled", "reason": "credit_exhausted"}, "error", ("error", "error (credit_exhausted)")),
        ({"state": "error", "reason": "image_too_large"}, "error", ("error", "error (image_too_large)")),
        ({"state": "passed", "image": {"name": "../x.tar", "bytes": 1, "sha256": "0" * 64}}, "error", None),
        ({"state": "passed", "image": {"name": "a" * 24 + ".tar", "bytes": True, "sha256": "0" * 64}}, "error", None),
        ({"state": "passed", "image": {"name": "a" * 24 + ".tar", "bytes": 1, "sha256": "x"}}, "error", None),
        ({"state": "passed", "image": None}, "error", ("error", "error (image_missing)")),
    ],
)
def test_a_build_that_does_not_pass(
    tmp_path: Path, answer: dict[str, Any], outcome: str, status: tuple[str, str] | None
) -> None:
    setup = Setup(tmp_path)
    asyncio.run(tick(setup.control, poll=True))
    asyncio.run(tick(setup.control))
    setup.link.results["ck-000000000001"] = {**answer, "duration_ms": "x", "workvm_id": 5, "job_id": 6}
    asyncio.run(tick(setup.control))
    assert setup.control.metrics.builds == {outcome: 1}
    if status is not None:
        assert setup.statuses()[-1] == (SHA, *status)
    assert setup.link.audits[-1]["detail"]["duration_ms"] is None
    assert setup.link.audits[-1]["detail"]["workvm_id"] is None
    assert "job_id" not in setup.link.audits[-1]["detail"]  # no job named: no key (an older area refuses it)


def test_an_archive_that_fails_its_checks_or_its_push(tmp_path: Path) -> None:
    setup = Setup(tmp_path)
    setup.github.heads["develop"] = SHA
    asyncio.run(tick(setup.control, poll=True))
    asyncio.run(tick(setup.control))
    setup.link.finish("ck-000000000001", image=setup.archive(architecture="amd64"))
    asyncio.run(tick(setup.control))
    asyncio.run(tick(setup.control))
    assert setup.statuses()[-1] == (SHA, "failure", "failed (archive_platform)")
    setup.github.heads["develop"] = NEW
    asyncio.run(tick(setup.control, poll=True))
    asyncio.run(tick(setup.control))
    setup.registry.faults["manifest_put"] = [(500, {})]
    setup.link.finish("ck-000000000002", image=setup.archive())
    asyncio.run(tick(setup.control))
    asyncio.run(tick(setup.control))
    assert setup.statuses()[-1] == (NEW, "error", "error (publish_manifest)")
    assert setup.control.metrics.publish_errors == {"manifest": 1}
    assert (IMAGE, "beta") not in setup.registry.tags
    assert list(setup.images.iterdir()) == []


def test_a_publication_that_fails_unexpectedly(tmp_path: Path) -> None:
    setup = Setup(tmp_path)

    class Broken:
        def state(self, image: str, sha: str, tag: str) -> str:
            return "build"

        def publish(self, *args: Any) -> None:
            raise RuntimeError("bug")

    setup.control.publisher_for = lambda _registry: Broken()  # type: ignore[assignment,return-value]
    asyncio.run(tick(setup.control, poll=True))
    asyncio.run(tick(setup.control))
    setup.link.finish("ck-000000000001", image=setup.archive())
    asyncio.run(tick(setup.control))
    asyncio.run(tick(setup.control))
    assert setup.statuses()[-1] == (SHA, "error", "error (publish_unknown)")
    assert "ci.publish_failed rule=0 error=RuntimeError" in setup.logs


def test_the_runner_refuses_restarts_or_is_away(tmp_path: Path) -> None:
    setup = Setup(tmp_path)
    control, link = setup.control, setup.link
    asyncio.run(tick(control, poll=True))
    link.fail["build"] = [LinkDown("away"), LinkRefused("builds_unavailable")]
    asyncio.run(tick(control))
    assert setup.rule.active is not None
    assert setup.rule.active.phase == "ready"
    asyncio.run(tick(control))
    assert control.metrics.builds == {"error": 1}
    assert setup.statuses() == [(SHA, "error", "error (builds_unavailable)")]
    assert link.audits == []  # its VM was never asked for
    setup.github.heads["develop"] = NEW
    asyncio.run(tick(control, poll=True))
    asyncio.run(tick(control))
    link.fail["result"] = [LinkDown("away"), LinkRefused("not_found")]
    asyncio.run(tick(control))
    assert setup.rule.active is not None
    assert setup.rule.active.phase == "running"
    asyncio.run(tick(control))
    assert setup.statuses()[-1] == (NEW, "error", "error (runner_restarted)")
    setup.github.heads["develop"] = THIRD
    asyncio.run(tick(control, poll=True))
    asyncio.run(tick(control))
    link.fail["result"] = [LinkRefused("request_invalid")]
    asyncio.run(tick(control))
    assert setup.statuses()[-1] == (THIRD, "error", "error (request_invalid)")


def test_a_build_takes_room_first_and_waits_for_it(tmp_path: Path) -> None:
    """A build ranks with the release pull requests: one that finds no room holds every later rank in that tick, a
    second rule's build too; capacity the runner cannot tell is no room."""
    setup = Setup(tmp_path, rules=RULES)
    setup.github.heads["staging"] = NEW
    control, link = setup.control, setup.link
    asyncio.run(tick(control, poll=True))
    link.fits[8] = False
    check = Run(Check("unit", "pytest", 4, 600), 100.0)
    head = Head(control.config.repositories[0], 7, "f" * 40, None, runs=[check], reviewed=True, reviewed_at=500.0)
    head.archive = setup.spool / "x.tar.gz"
    control.heads[(REPO.lower(), 7)] = head
    asyncio.run(tick(control))
    assert link.ops("build") == []
    assert link.ops("check") == []
    assert control.metrics.deferred == 1  # the check behind the builds
    waiting = control.metrics.render([], 200.0, control.build_rules).splitlines()
    assert any(line.startswith("agent_ci_builds_waiting 2") for line in waiting)
    link.fits.clear()
    link.fail["capacity"] = [LinkDown("away")]
    asyncio.run(control.advance())
    assert link.ops("build") == []  # a runner that does not answer has no room
    setup.github.fail["archive"] = ["server_error"]
    asyncio.run(control.advance())
    assert control.metrics.github["archive"] == 1  # the first rule's archive: asked again on the next tick
    assert len(link.ops("build")) == 1  # the second rule takes the room meanwhile
    asyncio.run(control.advance())
    assert len(link.ops("build")) == 2


def test_statuses_github_does_not_take_are_posted_again(tmp_path: Path) -> None:
    setup = Setup(tmp_path)
    setup.github.fail["status"] = ["server_error", "unprocessable"]
    asyncio.run(tick(setup.control, poll=True))
    asyncio.run(tick(setup.control))
    assert setup.statuses() == []
    assert setup.rule.statuses == [(SHA, "pending", "building")]
    asyncio.run(tick(setup.control))  # GitHub refuses it for good: dropped
    assert setup.rule.statuses == []


def test_the_spool_and_the_images_are_swept(tmp_path: Path) -> None:
    setup = Setup(tmp_path)
    old = setup.images / f"{'0' * 24}.tar"
    held = setup.images / f"{'1' * 24}.tar"
    for path in (old, held):
        path.write_bytes(b"x")
        os.utime(path, (1_000_000.0 - ARCHIVE_KEEP_S, 1_000_000.0 - ARCHIVE_KEEP_S))
    setup.rule.active = BuildRun(SHA, 0.0, phase="publishing", image=held.name)
    setup.control.sweep_spool()
    assert not old.exists()
    assert held.exists()


def test_the_publisher_of_a_registry_is_made_once_from_the_credential_file(tmp_path: Path) -> None:
    setup = Setup(tmp_path)
    setup.control.publisher_for = None
    found = setup.control._publisher(setup.rule.build)
    assert (found.host, found.token_host) == (REGISTRY, REGISTRY)
    assert setup.control._publisher(setup.rule.build) is found
    (tmp_path / "registry.json").write_text(json.dumps({"username": "u", "token": "t"}))
    assert found.credential() == ("u", "t")
    rules = [BuildRule(setup.config.repositories[0], 0, setup.rule.build)]
    control = Controller(setup.config, setup.link, setup.github, setup.logs.append, build_rules=rules)
    assert control.build_rules is rules
    assert BuildRule(setup.config.repositories[0], 0, setup.rule.build).order == (0, 0.0)
