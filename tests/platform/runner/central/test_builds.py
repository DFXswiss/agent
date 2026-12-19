"""The central executor's steps of the image builds (ADR-538 section 4c points 1, 2, 4 and 5;
`agent_runner.central.builds`): the rule's version, the head, judge, fetch and publish, the forward-only channel tag,
the failures and the spool."""

from __future__ import annotations

import asyncio
import threading
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest

from agent_runner.central import builds, handover
from agent_runner.ci import publish
from agent_runner.ci.build import inputs
from agent_runner.crypto.errors import CryptoError

from ..ci.oci import facts, image_entries, publisher, registry, write_tar

HEAD, OLDER, NEWER, ELSEWHERE = "a" * 40, "b" * 40, "c" * 40, "d" * 40
BUILD_ID = "01a27e33-0000-7000-8000-0000000000b1"
RULE = {"repo": "example-org/api", "branch": "develop", "image": "example-org/api", "tag": "beta"}


def item(version: int = 1, *, removed: bool = False, label: str = "api-beta") -> dict[str, Any]:
    return {"label": label, "version": version, "removed": removed, "rule": None if removed else RULE}


@dataclass
class Reads:
    """GitHub of the rule: the branch's head and the comparisons `(base, head) -> status`."""

    current: str | None = HEAD
    statuses: dict[tuple[str, str], str] = field(default_factory=dict)
    refusal: str | None = None
    fetched: list[str] = field(default_factory=list)

    async def head(self, repo: str, branch: str) -> str | None:
        if self.refusal is not None:
            raise builds.Refused(self.refusal)
        return self.current

    async def compare(self, repo: str, base: str, head: str) -> str | None:
        return self.statuses.get((base, head))

    async def tarball(self, repo: str, sha: str, target: Path, limit: int) -> int:
        self.fetched.append(sha)
        target.write_bytes(b"head")
        if sha == ELSEWHERE:
            raise builds.Refused("unreachable")
        return 4

    changes: dict[tuple[str, str], tuple[str, list[str]] | None] = field(default_factory=dict)
    """The comparisons with their changed files (`Reads.changed`), for a rule's `paths`."""
    files: dict[str, bytes] = field(default_factory=dict)
    """The files at the head (`Reads.file`), for a rule's version file."""
    read: list[tuple[str, str]] = field(default_factory=list)

    async def changed(self, repo: str, base: str, head: str) -> tuple[str, list[str]] | None:
        self.read.append(("changed", base))
        return self.changes.get((base, head))

    async def file(self, repo: str, sha: str, path: str, limit: int) -> bytes | None:
        self.read.append(("file", path))
        found = self.files.get(path)
        return None if found is None or len(found) > limit else found


@dataclass
class Registry:
    found: str = publish.BUILD
    tagged: str | None = None
    calls: list[tuple[Any, ...]] = field(default_factory=list)
    failure: publish.PublishError | None = None
    states: dict[str, str] = field(default_factory=dict)
    """The state of a tag other than the channel tag (a version tag); absent: `found`."""

    looked: list[tuple[str, str]] = field(default_factory=list)
    """The registry reads `state` and `labels` with the reference they read."""

    def state(self, image: str, sha: str, tag: str) -> str:
        self.looked.append(("state", tag))
        if self.failure is not None:
            raise self.failure
        return self.states.get(tag, self.found)

    def retag(self, image: str, sha: str, tag: str) -> None:
        self.calls.append(("retag", sha, tag))

    def publish(self, image: str, archive: Path, checked: publish.Image, sha: str, tag: str, *, channel: bool) -> None:
        self.calls.append(("publish", sha, tag, channel))

    def revision(self, image: str, tag: str) -> str | None:
        return self.tagged

    built: dict[str, str] | None = None
    """The labels of the image of the commit tag (`labels`)."""

    def labels(self, image: str, tag: str) -> dict[str, str] | None:
        self.looked.append(("labels", tag))
        return self.built


def steps(tmp_path: Path, reads: Reads, registry: Registry) -> builds.Steps:
    def verify(found: Mapping[str, Any]) -> Mapping[str, Any]:
        if found.get("label") == "forged":
            raise ValueError("signature_invalid")
        return found

    return builds.Steps(
        rules=builds.Rules(verify),
        spool=builds.Spool(tmp_path),
        reads=lambda rule: reads,
        registry=lambda rule: registry,
    )


def order(step: str, **over: Any) -> dict[str, Any]:
    return {"build_id": BUILD_ID, "rule": item(), "head": HEAD, "state": step, "step": step, **over}


def run(found: builds.Steps, value: Mapping[str, Any]) -> tuple[str, str | None]:
    return asyncio.run(found.run(value))


def test_a_rule_is_refused_when_it_does_not_verify_or_is_stale(tmp_path: Path) -> None:
    found = steps(tmp_path, Reads(), Registry())
    assert run(found, order("judge", rule={**item(), "label": "forged"})) == ("error", builds.RULE_INVALID)
    assert run(found, order("judge", rule=item(2))) == ("build", None)
    assert run(found, order("judge", rule=item(1))) == ("error", builds.RULE_STALE)  # a replaced version
    assert run(found, order("judge", rule=item(3, removed=True))) == ("error", builds.RULE_STALE)
    assert run(found, order("judge", rule=item(3))) == ("error", builds.RULE_STALE)  # its label was removed
    assert run(found, order("judge", rule=item(4))) == ("build", None)  # the rule came back


def test_the_versions_are_kept_in_the_local_store_and_the_rules_checked(tmp_path: Path) -> None:
    """A restarted executor reads the highest versions before its first order, so a removal stays a removal; a rule the
    content check refuses or that conflicts with a held rule of another label is refused with their code."""
    path = tmp_path / "rules.json"
    first = builds.Rules(lambda item: item, path=path)
    first.check(item(2))
    with pytest.raises(builds.Refused, match="rule_stale"):
        first.check(item(3, removed=True))
    again = builds.Rules(lambda item: item, path=path)  # a restart
    assert again.seen["api-beta"]["removed"] is True
    with pytest.raises(builds.Refused, match="rule_stale"):
        again.check(item(3))
    assert not path.with_suffix(".part").exists()

    def refusal(rule: Mapping[str, Any]) -> str | None:
        return "build_branch_production" if rule["branch"] == "main" else None

    def conflict(rule: Mapping[str, Any], others: list[Mapping[str, Any]]) -> str | None:
        return "build_rule_conflict" if any(other["image"] == rule["image"] for other in others) else None

    checked = builds.Rules(lambda item: item, refusal=refusal, conflict=conflict)
    checked.listing([item(label="api-stg"), item(label="api-beta")])
    with pytest.raises(builds.Refused, match="build_rule_conflict"):
        checked.check(item(label="api-beta"))  # the same image as the listed rule api-stg
    with pytest.raises(builds.Refused, match="build_branch_production"):
        checked.check({**item(label="api-web"), "rule": {**RULE, "branch": "main", "image": "example-org/web"}})
    assert builds._no_refusal(RULE) is None


def test_a_removal_or_a_new_version_the_executor_was_not_ordered_for_no_longer_blocks_a_rule(tmp_path: Path) -> None:
    """The listing of every rule (`central.build_rules`) reaches the executor without an order: a rule whose conflict
    was removed or moved to another tag is no longer refused, and a label the listing no longer names counts for none;
    an item that does not verify is left out, and an older version of the listing does not replace a kept one."""

    def verify(found: Mapping[str, Any]) -> Mapping[str, Any]:
        if found.get("label") == "forged":
            raise ValueError("signature_invalid")
        return found

    def conflict(rule: Mapping[str, Any], others: list[Mapping[str, Any]]) -> str | None:
        same = any((other["image"], other["tag"]) == (rule["image"], rule["tag"]) for other in others)
        return "build_rule_conflict" if same else None

    path = tmp_path / "rules.json"
    rules = builds.Rules(verify, path=path, conflict=conflict)
    rules.check(item(label="api-beta"))  # ordered once, while it was the only rule
    rules.listing([item(label="api-beta"), item(label="api-beta2")])
    with pytest.raises(builds.Refused, match="build_rule_conflict"):
        rules.check(item(label="api-beta2"))  # the same image and tag as api-beta
    rules.listing([item(2, removed=True, label="api-beta"), item(label="api-beta2"), {"label": "forged"}])
    assert rules.check(item(label="api-beta2"))["label"] == "api-beta2"  # api-beta's removal was never ordered
    assert rules.listed == {"api-beta", "api-beta2"}
    with pytest.raises(builds.Refused, match="rule_stale"):
        rules.check(item(2, label="api-beta"))  # the removal is kept as from an order
    assert builds.Rules(verify, path=path).seen["api-beta"]["removed"] is True  # and in the local store
    rules.listing([item(label="api-beta"), item(label="api-stg")])  # an older version of api-beta: not taken
    assert rules.seen["api-beta"]["version"] == 2
    with pytest.raises(builds.Refused, match="build_rule_conflict"):
        rules.check(item(label="api-beta2"))  # api-stg has the same image and tag
    moved = {**item(2, label="api-stg"), "rule": {**RULE, "tag": "stg"}}
    rules.listing([moved, item(label="api-beta2")])  # api-stg moved to another tag
    assert rules.check(item(label="api-beta2"))["label"] == "api-beta2"
    rules.listing([moved])  # api-beta2 is kept but no longer listed: it counts for no conflict
    assert rules.check(item(label="api-beta4"))["label"] == "api-beta4"


def test_a_rule_relabelled_after_its_removal_is_built(tmp_path: Path) -> None:
    """The same branch, image and tag under a new label after the old label's removal: while the old label is in force
    the new one conflicts, after a removal the executor was never ordered for it does not, also after a restart."""

    def conflict(rule: Mapping[str, Any], others: list[Mapping[str, Any]]) -> str | None:
        return "build_rule_conflict" if any(other == rule for other in others) else None

    path = tmp_path / "rules.json"
    rules = builds.Rules(lambda item: item, path=path, conflict=conflict)
    rules.listing([item(label="api-beta")])
    assert rules.check(item(label="api-beta"))["label"] == "api-beta"
    rules.listing([item(label="api-beta"), item(label="api-develop")])
    with pytest.raises(builds.Refused, match="build_rule_conflict"):
        rules.check(item(label="api-develop"))  # the same rule under a new label while api-beta is in force
    relabelled = [item(2, removed=True, label="api-beta"), item(label="api-develop")]
    rules.listing(relabelled)
    assert rules.check(item(label="api-develop"))["rule"] == RULE
    restarted = builds.Rules(lambda item: item, path=path, conflict=conflict)
    restarted.listing([item(label="api-beta"), item(label="api-develop")])  # a replay of the old listing
    assert restarted.check(item(label="api-develop"))["rule"] == RULE  # the kept removal still counts
    with pytest.raises(builds.Refused, match="rule_stale"):
        restarted.check(item(label="api-beta"))


def test_judge(tmp_path: Path) -> None:
    reads, registry = Reads(), Registry()
    found = steps(tmp_path, reads, registry)
    assert run(found, order("judge")) == ("build", None)
    registry.found = publish.UNCHANGED
    assert run(found, order("judge")) == ("unchanged", None)
    registry.found = publish.RETAG
    assert run(found, order("judge")) == ("retagged", None)
    assert registry.calls == [("retag", HEAD, "beta")]
    reads.current = NEWER  # the branch moved on and no longer contains the head: no retag
    assert run(found, order("judge")) == (builds.HEAD_MOVED, None)
    assert run(found, order("judge", head=NEWER)) == ("retagged", None)


@dataclass
class Moving(Reads):
    """A branch that is reset away between the head check and the retag."""

    heads: list[str] = field(default_factory=lambda: [HEAD, NEWER])

    async def head(self, repo: str, branch: str) -> str | None:
        return self.heads.pop(0)


def test_judge_does_not_retag_a_head_the_branch_left_meanwhile(tmp_path: Path) -> None:
    registry = Registry(found=publish.RETAG)
    found = steps(tmp_path, Moving(statuses={(NEWER, HEAD): "diverged"}), registry)
    assert run(found, order("judge")) == (builds.HEAD_MOVED, None)
    assert registry.calls == []


def test_the_head_and_the_failures_of_a_step(tmp_path: Path) -> None:
    reads, registry = Reads(current=NEWER), Registry()
    found = steps(tmp_path, reads, registry)
    assert run(found, order("fetch")) == (builds.HEAD_MOVED, None)
    reads.current = None
    assert run(found, order("judge")) == (builds.HEAD_MOVED, None)  # the branch is gone
    reads.refusal = "server_error"
    assert run(found, order("judge")) == (builds.UNREACHABLE, None)
    reads.refusal, reads.current = "forbidden", HEAD
    assert run(found, order("judge")) == ("error", "forbidden")
    reads.refusal = None
    registry.failure = publish.PublishError("state", "unreachable")
    assert run(found, order("judge")) == (builds.UNREACHABLE, None)
    registry.failure = publish.PublishError("state", "forbidden")
    assert run(found, order("judge")) == ("error", "state_forbidden")


@pytest.mark.parametrize(
    ("fault", "outcome"), [((503, {}), (builds.UNREACHABLE, None)), ((403, {}), ("error", "state_denied"))]
)
def test_a_registry_that_does_not_answer_is_ordered_again(
    tmp_path: Path, fault: tuple[int, Any], outcome: tuple[str, str | None]
) -> None:
    """With the registry double: a 5xx (`server`) is a call that did not answer, a refusal is an error."""
    double = registry(RULE["image"])
    double.faults["manifest_head"] = [fault]
    found = builds.Steps(
        rules=builds.Rules(lambda item: item),
        spool=builds.Spool(tmp_path),
        reads=lambda rule: Reads(),
        registry=lambda rule: publisher(double),
    )
    assert run(found, order("judge")) == outcome


def test_fetch_writes_the_head_into_the_spool(tmp_path: Path) -> None:
    reads = Reads()
    found = steps(tmp_path, reads, Registry())
    assert run(found, order("fetch")) == ("fetched", None)
    assert (tmp_path / f"{BUILD_ID}.head").read_bytes() == b"head"
    reads.current = ELSEWHERE
    assert run(found, order("fetch", head=ELSEWHERE)) == (builds.UNREACHABLE, None)
    assert not (tmp_path / f"{BUILD_ID}.head").exists()  # a partial head is removed


def _image(tmp_path: Path, labels: dict[str, str] | None = None) -> tuple[int, str]:
    path = tmp_path / f"{BUILD_ID}.image"
    entries, _raw = image_entries(labels=labels)
    write_tar(path, entries)
    return facts(path)


def test_publish(tmp_path: Path) -> None:
    reads, registry = Reads(), Registry()
    found = steps(tmp_path, reads, registry)
    assert run(found, order("publish", state="upload")) == (builds.WAITING, None)  # still uploading
    assert run(found, order("publish", state="publish")) == ("error", "image_missing")
    size, sha = _image(tmp_path)
    assert run(found, order("publish", state="upload", size=size, sha256=sha)) == ("received", None)
    done = order("publish", state="publish", size=size, sha256=sha)
    assert run(found, done) == ("published", None)
    assert registry.calls[-1] == ("publish", HEAD, "beta", True)
    reads.current = NEWER  # force-pushed away: only the commit tag
    assert run(found, done) == (builds.HEAD_MOVED, None)
    assert registry.calls[-1] == ("publish", HEAD, "beta", False)
    assert run(found, {**done, "sha256": "0" * 64}) == ("failed", "archive_mismatch")


@pytest.mark.parametrize(
    ("current", "tagged", "statuses", "moves"),
    [
        (HEAD, None, {}, True),  # no image under the tag yet
        (HEAD, HEAD, {}, True),
        (NEWER, None, {(NEWER, HEAD): "behind"}, True),  # the branch moved on and contains the head
        (NEWER, None, {(NEWER, HEAD): "diverged"}, False),  # reset away
        (HEAD, OLDER, {(HEAD, OLDER): "behind"}, True),  # the tag names an older commit
        (HEAD, NEWER, {(HEAD, NEWER): "ahead"}, True),  # a newer commit, but none of the branch
        (NEWER, NEWER, {(NEWER, HEAD): "behind", (HEAD, NEWER): "ahead", (NEWER, NEWER): "identical"}, False),
        (None, None, {}, False),
    ],
)
def test_the_channel_tag_moves_only_forward(
    tmp_path: Path, current: str | None, tagged: str | None, statuses: dict[tuple[str, str], str], moves: bool
) -> None:
    found = steps(tmp_path, Reads(current=current, statuses=statuses), Registry(tagged=tagged))
    assert asyncio.run(found.may_move(RULE, HEAD)) is moves


PATHS_RULE = {**RULE, "context": "deploy/server", "paths": ["deploy/server", "shared"]}
VERSION_RULE = {**RULE, "context": "deploy/server", "version_file": "build.conf", "version_key": "IMAGE"}
CONF = b"TAG=1.2.3\nIMAGE=example/server:1.2.3-a2732768\n"
VERSION = "1.2.3-a2732768"
LABELS = inputs("deploy/server", None)
"""The build-input labels of an image of a rule with the context `deploy/server`."""


def with_rule(rule: Mapping[str, Any], label: str = "api-beta", version: int = 1) -> dict[str, Any]:
    return {**item(version, label=label), "rule": dict(rule)}


def test_a_rule_without_the_optional_fields_reads_nothing_more(tmp_path: Path) -> None:
    """ADR-865 section 7: judge and publish of a rule without the optional fields write exactly the tags of before
    and make no comparison of changed files and no file read; judge reads one more thing, the labels of the commit's
    image, so an image of an older rule version with a context is built again."""
    reads, registry = Reads(), Registry(found=publish.RETAG)
    found = steps(tmp_path, reads, registry)
    assert run(found, order("judge")) == ("retagged", None)
    assert registry.looked == [("state", "beta"), ("labels", HEAD)]  # the commit tag's image, not the channel's
    size, sha = _image(tmp_path)
    assert run(found, order("publish", state="publish", size=size, sha256=sha)) == ("published", None)
    assert registry.calls == [("retag", HEAD, "beta"), ("publish", HEAD, "beta", True)]
    assert reads.read == []


@pytest.mark.parametrize(
    ("tagged", "changes", "outcome"),
    [
        (OLDER, {(OLDER, HEAD): ("ahead", ["README.md", "web/app.ts"])}, ("unchanged", builds.PATHS_UNCHANGED)),
        (OLDER, {(OLDER, HEAD): ("ahead", ["deploy/server-old/x"])}, ("unchanged", builds.PATHS_UNCHANGED)),  # a prefix
        (OLDER, {(OLDER, HEAD): ("ahead", [])}, ("unchanged", builds.PATHS_UNCHANGED)),
        (OLDER, {(OLDER, HEAD): ("ahead", ["deploy/server/Dockerfile"])}, ("build", None)),  # below a path
        (OLDER, {(OLDER, HEAD): ("ahead", ["shared"])}, ("build", None)),  # the path itself
        (OLDER, {(OLDER, HEAD): ("ahead", ["docs/a.md", "shared/lib/b.py"])}, ("build", None)),
        (OLDER, {(OLDER, HEAD): ("diverged", ["README.md"])}, ("build", None)),  # not ahead of the tagged commit
        (OLDER, {(OLDER, HEAD): ("behind", [])}, ("build", None)),
        (OLDER, {(OLDER, HEAD): None}, ("build", None)),  # a list that may be cut, or no commit of the repository
        (OLDER, {}, ("build", None)),
        (None, {}, ("build", None)),  # no image under the channel tag yet
    ],
)
def test_the_path_filter_of_judge(
    tmp_path: Path,
    tagged: str | None,
    changes: dict[tuple[str, str], tuple[str, list[str]] | None],
    outcome: tuple[str, str | None],
) -> None:
    """ADR-865 section 7: a head that changed no file at or below the rule's paths since the commit the channel tag
    names is not built; every case the filter cannot decide is built as without it."""
    reads, registry = Reads(changes=changes), Registry(tagged=tagged, built=LABELS)
    found = steps(tmp_path, reads, registry)
    assert run(found, order("judge", rule=with_rule(PATHS_RULE))) == outcome
    assert registry.calls == []  # the channel tag stays where it is


@pytest.mark.parametrize("built", [None, {}, inputs("deploy/other", None)])
def test_the_path_filter_builds_when_the_tagged_image_has_other_inputs(
    tmp_path: Path, built: dict[str, str] | None
) -> None:
    """A new rule version that changes only the context is built even when the head changed nothing under the paths:
    the image the channel tag names was built from other inputs."""
    changes: dict[tuple[str, str], tuple[str, list[str]] | None] = {(OLDER, HEAD): ("ahead", ["README.md"])}
    registry = Registry(tagged=OLDER, built=built)
    found = steps(tmp_path, Reads(changes=changes), registry)
    assert run(found, order("judge", rule=with_rule(PATHS_RULE))) == ("build", None)


def test_the_path_filter_leaves_the_tagged_head_to_the_registry(tmp_path: Path) -> None:
    """The channel tag names the head already: the filter compares nothing and the registry judges as before."""
    reads, registry = Reads(), Registry(found=publish.UNCHANGED, tagged=HEAD, built=LABELS)
    found = steps(tmp_path, reads, registry)
    assert run(found, order("judge", rule=with_rule(PATHS_RULE))) == ("unchanged", None)
    assert reads.read == []


def test_judge_writes_the_version_tag_with_the_channel_tag(tmp_path: Path) -> None:
    """ADR-865 section 7: the version tag is read at the head in the context and written after the channel tag, and
    where the channel tag names the head already but the version tag does not."""
    reads = Reads(files={"deploy/server/build.conf": CONF})
    registry = Registry(found=publish.RETAG, built=LABELS)
    found = steps(tmp_path, reads, registry)
    assert run(found, order("judge", rule=with_rule(VERSION_RULE))) == ("retagged", None)
    assert registry.calls == [("retag", HEAD, "beta"), ("retag", HEAD, VERSION)]
    assert ("file", "deploy/server/build.conf") in reads.read
    registry.calls.clear()
    registry.found = publish.UNCHANGED  # the channel tag names the head
    registry.states = {VERSION: publish.RETAG}  # the version tag does not
    assert run(found, order("judge", rule=with_rule(VERSION_RULE))) == ("retagged", None)
    assert registry.calls == [("retag", HEAD, VERSION)]
    registry.calls.clear()
    registry.states = {}  # both name it
    assert run(found, order("judge", rule=with_rule(VERSION_RULE))) == ("unchanged", None)
    assert registry.calls == []
    registry.found = publish.BUILD
    assert run(found, order("judge", rule=with_rule(VERSION_RULE))) == ("build", None)
    assert registry.calls == []


def test_the_version_file_without_a_context_is_read_at_the_root(tmp_path: Path) -> None:
    rule = {key: value for key, value in VERSION_RULE.items() if key != "context"}
    reads, registry = Reads(files={"build.conf": CONF}), Registry(found=publish.RETAG)
    assert run(steps(tmp_path, reads, registry), order("judge", rule=with_rule(rule))) == ("retagged", None)
    assert registry.calls[-1] == ("retag", HEAD, VERSION)


def test_publish_writes_the_version_tag_only_with_the_channel_tag(tmp_path: Path) -> None:
    reads, registry = Reads(files={"deploy/server/build.conf": CONF}), Registry()
    found = steps(tmp_path, reads, registry)
    size, sha = _image(tmp_path, LABELS)
    done = order("publish", state="publish", size=size, sha256=sha, rule=with_rule(VERSION_RULE))
    assert run(found, done) == ("published", None)
    assert registry.calls == [("publish", HEAD, "beta", True), ("retag", HEAD, VERSION)]
    registry.calls.clear()
    reads.current = NEWER  # force-pushed away: only the commit tag, no version tag either
    assert run(found, done) == (builds.HEAD_MOVED, None)
    assert registry.calls == [("publish", HEAD, "beta", False)]


@pytest.mark.parametrize(
    "files",
    [
        {},  # no such file
        {"deploy/server/build.conf": b"TAG=1.2.3\n"},  # no such key
        {"deploy/server/build.conf": b"IMAGE=example/server:latest\n"},
        {"deploy/server/build.conf": b"IMAGE=" + b"a" * 40 + b"\n"},
        {"deploy/server/build.conf": b"IMAGE=1\nIMAGE=2\n"},
        {"deploy/server/build.conf": b"IMAGE=\xff\xfe\n"},  # no UTF-8
        {"deploy/server/build.conf": b"IMAGE=1.2.3\n" + b"#" * builds.VERSION_BYTES},  # above the bound
        {"build.conf": CONF},  # outside the context
    ],
)
def test_a_version_file_that_names_no_tag_pushes_nothing(tmp_path: Path, files: dict[str, bytes]) -> None:
    reads, registry = Reads(files=files), Registry(found=publish.RETAG)
    found = steps(tmp_path, reads, registry)
    assert run(found, order("judge", rule=with_rule(VERSION_RULE))) == ("error", builds.VERSION_INVALID)
    size, sha = _image(tmp_path, LABELS)
    done = order("publish", state="publish", size=size, sha256=sha, rule=with_rule(VERSION_RULE))
    assert run(found, done) == ("error", builds.VERSION_INVALID)
    assert registry.calls == []


def test_a_version_tag_that_is_another_rules_channel_tag_is_refused(tmp_path: Path) -> None:
    """The version tag may not move the channel of another rule in force of the same image; a rule of another image or
    one no longer listed does not count."""
    reads = Reads(files={"deploy/server/build.conf": b"IMAGE=example/server:stg\n"})
    registry = Registry(found=publish.RETAG, built=LABELS)
    found = steps(tmp_path, reads, registry)
    staging = {**RULE, "branch": "staging", "tag": "stg"}
    found.rules.listing([with_rule(VERSION_RULE), with_rule(staging, label="api-stg")])
    assert run(found, order("judge", rule=with_rule(VERSION_RULE))) == ("error", builds.VERSION_TAKEN)
    assert registry.calls == []
    web = with_rule({**staging, "image": "example-org/web"}, label="api-stg", version=2)  # moved to another image
    found.rules.listing([with_rule(VERSION_RULE), web])
    assert run(found, order("judge", rule=with_rule(VERSION_RULE))) == ("retagged", None)
    assert found.rules.channel_tags("example-org/api", "api-beta") == set()


@pytest.mark.parametrize(
    ("labels", "outcome"),
    [
        (LABELS, ("published", None)),
        (None, ("failed", builds.ARCHIVE_INPUTS)),  # built from the head's root
        (inputs("deploy/other", None), ("failed", builds.ARCHIVE_INPUTS)),  # the hub named another context
        (inputs("deploy/server", "Dockerfile.evil"), ("failed", builds.ARCHIVE_INPUTS)),  # or another Dockerfile
    ],
)
def test_publish_takes_only_an_image_built_from_the_signed_context(
    tmp_path: Path, labels: dict[str, str] | None, outcome: tuple[str, str | None]
) -> None:
    """The device builds from the paths of the hub's unsigned order; the executor publishes only an image whose
    build-input labels are those of the signed rule, so the hub cannot choose the Dockerfile of the head."""
    registry = Registry()
    found = steps(tmp_path, Reads(), registry)
    size, sha = _image(tmp_path, labels)
    rule = with_rule({**RULE, "context": "deploy/server"})
    assert run(found, order("publish", state="publish", size=size, sha256=sha, rule=rule)) == outcome
    if outcome[0] == "failed":
        assert registry.calls == []  # nothing pushed


def test_publish_of_a_rule_without_a_context_refuses_an_image_with_input_labels(tmp_path: Path) -> None:
    registry = Registry()
    size, sha = _image(tmp_path, LABELS)  # a hub named a context for a rule that names none
    assert run(steps(tmp_path, Reads(), registry), order("publish", state="publish", size=size, sha256=sha)) == (
        "failed",
        builds.ARCHIVE_INPUTS,
    )
    assert registry.calls == []


@pytest.mark.parametrize("state", [publish.UNCHANGED, publish.RETAG])
def test_judge_builds_again_when_the_commits_image_has_other_inputs(tmp_path: Path, state: str) -> None:
    """A new rule version that changes only the context (or another rule of the image at the same commit) is not
    served the image of the old Dockerfile: the commit's image carries other build-input labels, so it is built."""
    registry = Registry(found=state, built={})  # the image of the commit was built from the head's root
    found = steps(tmp_path, Reads(), registry)
    assert run(found, order("judge", rule=with_rule({**RULE, "context": "deploy/server"}, version=2))) == (
        "build",
        None,
    )
    assert registry.calls == []
    registry.built = LABELS  # a rule without a context does not take the image of a context either
    assert run(found, order("judge", rule=item(3))) == ("build", None)
    registry.built = None  # no labels to read: the rule of today
    assert run(found, order("judge", rule=item(4)))[0] in ("unchanged", "retagged")


DEVICE = "01a27e33-0000-7000-8000-0000000000f2"


def test_the_archive_channel_kinds_of_a_build() -> None:
    data = b"x" * 3000
    sha = handover.digest(data)
    head = builds.build_header(kind="ci_head", build_id=BUILD_ID, device=DEVICE, size=len(data), parts=1, sha256=sha)
    assert (head["direction"], head["kind"], head["operation_id"], head["session_id"]) == (
        "down",
        "ci_head",
        BUILD_ID,
        DEVICE,
    )
    key = handover.new_key()
    parts = handover.seal_parts(key, head, [data])
    assert handover.open_parts(key, head, parts) == data
    image = builds.build_header(kind="ci_image", build_id=BUILD_ID, device=DEVICE, size=len(data), parts=1, sha256=sha)
    assert image["direction"] == "up"
    with pytest.raises(CryptoError):  # a part of the head does not open as a part of the image
        handover.open_parts(key, image, parts)
    large = 600 * 1024 * 1024  # above the head archive's 512 MiB, within an image's 64 GiB
    assert builds.build_header(kind="ci_image", build_id=BUILD_ID, device=DEVICE, size=large, parts=600, sha256=sha)
    with pytest.raises(CryptoError):
        builds.build_header(kind="ci_head", build_id=BUILD_ID, device=DEVICE, size=large, parts=600, sha256=sha)


def test_the_archive_channel_serves_only_the_current_placement() -> None:
    other = "01a27e33-0000-7000-8000-0000000000f3"
    orders = [
        {"build_id": BUILD_ID, "device": DEVICE, "state": "building", "placement": 2},
        {"build_id": "b2", "device": DEVICE, "state": "upload", "placement": 1},
    ]
    assert builds.placed(orders, BUILD_ID, DEVICE, "ci_head")["placement"] == 2
    assert builds.placed(orders, "b2", DEVICE, "ci_image")["placement"] == 1
    for build, device, kind in (
        (BUILD_ID, other, "ci_head"),  # another device than the placement's
        (BUILD_ID, DEVICE, "ci_image"),  # the build does not upload yet
        ("b2", DEVICE, "ci_head"),  # it uploads: no head any more
        ("b3", DEVICE, "ci_head"),  # not ordered
    ):
        with pytest.raises(builds.Refused, match="not_placed"):
            builds.placed(orders, build, device, kind)
    header = builds.placement_header(orders[0], "ci_head", size=4, parts=1, sha256=handover.digest(b"head"))
    assert (header["operation_id"], header["session_id"]) == (BUILD_ID, DEVICE)


def test_the_spool(tmp_path: Path) -> None:
    spool = builds.Spool(tmp_path)
    assert builds.received(spool, BUILD_ID, [b"ab", b"cd"], size=4, limit=4) == 4
    assert spool.image(BUILD_ID).read_bytes() == b"abcd"
    assert not spool.partial(BUILD_ID).exists()
    spool.image(BUILD_ID).unlink()
    with pytest.raises(builds.Refused, match="oversized"):
        builds.received(spool, BUILD_ID, [b"abc", b"de"], size=5, limit=4)
    with pytest.raises(builds.Refused, match="image_incomplete"):
        builds.received(spool, BUILD_ID, [b"ab"], size=4, limit=4)  # the channel ended before the last part
    assert not spool.image(BUILD_ID).exists()
    assert not spool.partial(BUILD_ID).exists()
    spool.head(BUILD_ID).write_bytes(b"x")
    spool.partial(BUILD_ID).write_bytes(b"x")
    (tmp_path / "old.image").write_bytes(b"x")
    (tmp_path / "dir").mkdir()
    assert spool.keep([BUILD_ID]) == ["old.image"]
    assert spool.keep([]) == [f"{BUILD_ID}.head", f"{BUILD_ID}.image.part"]


def test_a_pass_during_the_upload_waits_for_the_last_part(tmp_path: Path) -> None:
    """A pass while the archive is still arriving finds only its part file: it waits and reports nothing."""
    found = steps(tmp_path, Reads(), Registry())
    spool = builds.Spool(tmp_path)

    def arriving() -> Iterator[bytes]:
        yield b"ab"
        assert run(found, order("publish", state="upload")) == (builds.WAITING, None)
        yield b"cd"

    builds.received(spool, BUILD_ID, arriving(), size=4, limit=4)
    assert run(found, order("publish", state="upload")) == ("received", None)


def test_the_steps_never_block_the_event_loop(tmp_path: Path) -> None:
    """The registry's calls and the archive check run in threads: another task of the loop runs meanwhile."""
    ticks: list[int] = []
    gate = threading.Event()

    class Slow(Registry):
        def state(self, image: str, sha: str, tag: str) -> str:
            assert gate.wait(5)  # released only by a task of the event loop
            return publish.BUILD

    async def both() -> tuple[str, str | None]:
        found = steps(tmp_path, Reads(), Slow())

        async def ticking() -> None:
            ticks.append(1)
            gate.set()

        outcome, _ = await asyncio.gather(found.run(order("judge")), ticking())
        return outcome

    assert asyncio.run(both()) == ("build", None)
    assert ticks == [1]
