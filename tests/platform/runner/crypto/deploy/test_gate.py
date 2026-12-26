"""Copied from tests/platform/hub/deploy/test_gate.py.

The port of the gate's parser (`agent_hub.deploy.gate`, ADR-849 section 3.3) against the cases of the gate's own
tests (`ParseTests` and `ReleaseParseTests` of the gate's test suite): the same texts are accepted, and every refused
text is refused with the gate's message."""

from __future__ import annotations

import hashlib
from datetime import datetime, timedelta

import pytest

from agent_runner.crypto.deploy import gate

NOW = datetime(2026, 12, 15, 12, 0, 0)
COMMITS = ["1" * 40, "2" * 40, "3" * 40]
RELEASE = {"base": "a" * 40, "head": "b" * 40, "tree": "c" * 40}


def ts(moment: datetime) -> str:
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


def text(**over: object) -> str:
    values: dict[str, object] = {
        "repository": "example-org/service",
        "environment": "dev",
        "branch": "develop",
        "target": "host-a/api/service",
        "commit": COMMITS[2],
        "base": COMMITS[1],
        "rollback": "no",
        "artifact": ["source"],
        "issued": ts(NOW - timedelta(hours=1)),
        "not-after": ts(NOW + timedelta(hours=1)),
        "nonce": "0" * 31 + "1",
    }
    values.update(over)
    lines = [gate.VERSION_LINE]
    lines += [f"{key} {values[key]}" for key in gate.ORDER]
    lines += ["artifact " + str(item) for item in values["artifact"]]  # type: ignore[attr-defined]
    lines += [f"{key} {values[key]}" for key in gate.TAIL]
    return "\n".join(lines) + "\n"


def rtext(**over: str) -> str:
    values = {
        "repository": "DFXswiss/agent",
        "environment": "prd",
        "target": "agent-core/agent-hub",
        "pull": "42",
        "branch": "main",
        **RELEASE,
        "head-branch": "staging",
        "artifact": "source",
        "issued": ts(NOW - timedelta(hours=1)),
        "not-after": ts(NOW + timedelta(hours=1)),
        "nonce": "a" * 32,
    }
    values.update(over)
    return gate.RELEASE_LINE + "\n" + "".join(f"{key} {values[key]}\n" for key in gate.RELEASE_ORDER)


def test_valid_source() -> None:
    req = gate.parse_request(text())
    assert (req.commit, req.artifacts, req.rollback, req.release) == (COMMITS[2], ("source",), False, False)
    assert req.namespace == "dfx-deploy-dev"
    assert req.request_id == hashlib.sha256(text().encode()).hexdigest()
    assert gate.format_second(req.not_after) == ts(NOW + timedelta(hours=1))


def test_valid_image_and_npm() -> None:
    assert len(gate.parse_request(text(artifact=["image example/front@sha256:" + "a" * 64])).artifacts) == 1
    req = gate.parse_request(
        text(artifact=["npm @example.org/react@1.2.3-beta.4", "npm @example.org/core@1.0.0"], rollback="yes")
    )
    assert req.rollback


@pytest.mark.parametrize(
    ("found", "match"),
    [
        ("x" * 1100, "larger"),
        (text().replace("dev\n", "dév\n", 1), "printable"),
        (text().replace("\n", "\r\n"), "printable"),
        (text()[:-1], "line feed"),
        ("dfx-deploy-approval-v2\n", "first line"),
        (gate.VERSION_LINE + "\n", "line 2"),
        (text().replace("branch develop", "branche develop"), "line 4"),
        (text() + "extra\n", "unexpected line"),
        (text(repository="bad repo"), "bad repository"),
        (text(branch="main"), "environment and branch"),
        (text(environment="test"), "environment and branch"),
        (text(target="Bad/Target"), "bad target"),
        (text(target="a/b__c"), "bad target"),
        (text(commit="abc"), "commit is not"),
        (text(base="abc"), "base is neither"),
        (text(rollback="maybe"), "rollback is neither"),
        (text(artifact=[]), "bad artifact"),
        (text(artifact=["source", "source"]), "bad artifact"),
        (text(artifact=["image example/x:latest"]), "bad artifact"),
        (text(artifact=["npm a@1.0.0", "npm a@1.0.0"]), "bad artifact"),
        (text(artifact=["npm @example.org/core@1.0.0", "npm @example.org/core@2.0.0"]), "bad artifact"),
        (text(issued="2026-12-12"), "bad issued"),
        (text(issued="2026-02-30T00:00:00Z"), "bad issued"),
        (text(issued="2026-13-01T00:00:00Z"), "bad issued"),
        (text(**{"not-after": "2026-12-12T25:00:00Z"}), "bad not-after"),
        (text(**{"not-after": "tomorrow"}), "bad not-after"),
        (text(nonce="xyz"), "nonce is not"),
    ],
)
def test_rejects(found: str, match: str) -> None:
    with pytest.raises(gate.Rejected, match=match):
        gate.parse_request(found)


def test_time() -> None:
    gate.check_time(gate.parse_request(text()), NOW)
    for over, match in (
        ({"not-after": ts(NOW - timedelta(hours=2))}, "before issued"),
        ({"issued": ts(NOW - timedelta(hours=1)), "not-after": ts(NOW + timedelta(hours=24))}, "longer than 24"),
        ({"issued": ts(NOW + timedelta(minutes=10)), "not-after": ts(NOW + timedelta(hours=2))}, "future"),
        ({"issued": ts(NOW - timedelta(hours=3)), "not-after": ts(NOW - timedelta(hours=2))}, "expired"),
    ):
        with pytest.raises(gate.Rejected, match=match):
            gate.check_time(gate.parse_request(text(**over)), NOW)


def test_release_valid() -> None:
    req = gate.parse_any(rtext(), release=True)
    assert (req.release, req.rollback, req.commit) == (True, False, "")
    assert (req.pull, req.base, req.head, req.tree) == (42, RELEASE["base"], RELEASE["head"], RELEASE["tree"])
    assert (req.namespace, req.artifacts) == ("dfx-deploy-prd", ("source",))
    assert not gate.parse_any(text(), release=True).release


@pytest.mark.parametrize(
    ("found", "match"),
    [
        (rtext() + "extra\n", "unexpected line"),
        (rtext().replace("pull 42\n", ""), "line 5"),
        ("dfx-agent-release-v2\n", "first line"),
        (rtext()[:-1], "line feed"),
        (rtext(repository="example-org/other"), "repository is not DFXswiss/agent"),
        (rtext(environment="dev"), "environment is not prd"),
        (rtext(target="agent-core/other"), "target is not agent-core/agent-hub"),
        (rtext(branch="staging"), "branch is not main"),
        (rtext(**{"head-branch": "develop"}), "head-branch is not staging"),
        (rtext(artifact="image example/x@sha256:" + "a" * 64), "artifact is not source"),
        (rtext(pull="042"), "pull is not"),
        (rtext(pull="0"), "pull is not"),
        (rtext(pull="-1"), "pull is not"),
        (rtext(base="ABC"), "base is not 40"),
        (rtext(head="x" * 40), "head is not 40"),
        (rtext(tree=RELEASE["tree"].upper()), "tree is not 40"),
        (rtext(head=RELEASE["base"]), "base and head are the same"),
        (rtext(issued="2026-12-12"), "bad issued"),
        (rtext(issued="2026-02-30T00:00:00Z"), "bad issued"),
        (rtext(**{"not-after": "2026-12-12T25:00:00Z"}), "bad not-after"),
        (rtext(nonce="A" * 32), "nonce is not"),
    ],
)
def test_release_rejects(found: str, match: str) -> None:
    with pytest.raises(gate.Rejected, match=match):
        gate.parse_release(found)


def test_release_not_enabled() -> None:
    with pytest.raises(gate.Rejected, match="not enabled on this device"):
        gate.parse_any(rtext(), release=False)
