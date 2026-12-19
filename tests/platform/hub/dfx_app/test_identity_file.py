"""U-HUB-dfx-app (ADR-1759 sections 1 and 3): the versioned identity of the one GitHub App of DFX Agent and its
least-privilege operations (`agent_hub/dfx_app/dfx_app.json`)."""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

import pytest

from agent_hub.dfx_app import identity
from agent_hub.dfx_app.identity import IdentityInvalid, parse
from agent_hub.dfx_app.provider import MUTATIONS, WRITES


def _shipped() -> dict[str, Any]:
    return dict(json.loads(identity.PATH.read_text()))


def test_the_shipped_file_names_the_one_app_dfx_agent_and_no_organization() -> None:
    found = identity.load()
    assert (found.app_id, found.slug) == (6080269, "dfx-agent")
    assert found.approval_names == frozenset({"agent/approval"})
    # access is the organization's decision (ADR-1759 section 1): no owner, account, repository or host in the file
    text = identity.PATH.read_text().lower()
    for word in ("dfxswiss", "owner", "account", "repositor", "origin", "https://"):
        assert word not in text, word


def test_only_the_approval_role_writes_checks_and_no_writer_writes_statuses() -> None:
    found = identity.load()
    for operation in found.operations.values():
        writes = {name for name, level in operation.permissions.items() if level == "write"}
        assert ("checks" in writes) == (operation.role == "approval"), operation.name
        if operation.role == "writer":
            assert writes <= {"contents", "pull_requests", "workflows"}, operation.name
            assert operation.protected
        if operation.role == "reader":
            assert not writes


def test_every_operation_that_writes_has_its_write_paths_or_mutations_and_no_other_does() -> None:
    found = identity.load()
    writing = {name for name, operation in found.operations.items() if "write" in operation.permissions.values()}
    assert set(WRITES) | set(MUTATIONS) == writing
    assert set(MUTATIONS) <= {name for name, operation in found.operations.items() if operation.graphql}


def test_no_write_path_or_mutation_moves_a_ref_outside_the_authorized_merge() -> None:
    for name, paths in WRITES.items():
        for _method, pattern in paths:
            for ref_update in ("git/refs", "git/refs/heads/develop", "merges", "contents/README.md"):
                assert pattern.fullmatch(ref_update) is None, name
    for texts in MUTATIONS.values():
        for text in texts:
            for name in ("updateRef", "createRef", "createCommitOnBranch", "mergePullRequest", "mergeBranch"):
                assert name not in text
    holders = {
        name
        for name, operation in identity.load().operations.items()
        if operation.permissions.get("contents") == "write"
    }
    assert holders == {"merge", "merge.workflows", "pull.lifecycle"}
    assert "pull.lifecycle" not in WRITES


def test_no_operation_asks_for_an_organization_or_administrative_permission() -> None:
    for operation in identity.load().operations.values():
        assert set(operation.permissions) <= identity.PERMISSIONS
        assert operation.permissions["metadata"] == "read"


def _with(change: dict[str, Any]) -> dict[str, Any]:
    document = copy.deepcopy(_shipped())
    for path, value in change.items():
        target = document
        *steps, last = path.split(".")
        for step in steps:
            target = target[step]
        target[last] = value
    return document


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"schema": "dfx-app/v3"}, "schema"),
        ({"app.id": "6080269"}, "app.id"),
        ({"app.id": 0}, "app.id"),
        ({"approval_names": []}, "approval_names"),
        ({"operations": {}}, "operations"),
        ({"operations.merge.role": "admin"}, "role"),
        ({"operations.merge.permissions": {"metadata": "read", "administration": "write"}}, "administration"),
        ({"operations.merge.permissions": {"metadata": "read", "organization_secrets": "read"}}, "organization"),
        ({"operations.merge.permissions": {"metadata": "read", "contents": "admin"}}, "read or write"),
        ({"operations.merge.permissions": {"contents": "write"}}, "metadata: read"),
        ({"operations.merge.permissions": {"metadata": "read", "checks": "write"}}, "approval forgery"),
        ({"operations.merge.permissions": {"metadata": "read", "statuses": "write"}}, "a writer writes only"),
        ({"operations.merge.protected": False}, "protected"),
    ],
)
def test_a_file_out_of_form_or_beyond_least_privilege_is_refused(change: dict[str, Any], message: str) -> None:
    with pytest.raises(IdentityInvalid, match=message):
        parse(_with(change))


@pytest.mark.parametrize(
    ("operation", "change", "message"),
    [
        ("pulls.read", {"permissions": {"metadata": "read", "contents": "write"}}, "a reader never writes"),
        ("status.hub", {"permissions": {"metadata": "read", "checks": "write"}}, "approval forgery"),
        ("status.hub", {"protected": True}, "protected"),
        ("pull.comment", {"graphql": "yes"}, "true or false"),
        ("approval.check", {"extra": 1}, "keys"),
    ],
)
def test_an_operation_beyond_its_role_is_refused(operation: str, change: dict[str, Any], message: str) -> None:
    document = copy.deepcopy(_shipped())
    document["operations"][operation].update(change)
    with pytest.raises(IdentityInvalid, match=message):
        parse(document)


def test_a_repeated_key_or_a_file_that_is_no_json_is_refused(tmp_path: Path) -> None:
    repeated = tmp_path / "repeated.json"
    repeated.write_text('{"schema": "dfx-app/v1", "schema": "dfx-app/v1"}')
    with pytest.raises(IdentityInvalid, match="repeated"):
        identity.load(repeated)
    broken = tmp_path / "broken.json"
    broken.write_bytes(b"\xff")
    with pytest.raises(IdentityInvalid, match="UTF-8 JSON"):
        identity.load(broken)
