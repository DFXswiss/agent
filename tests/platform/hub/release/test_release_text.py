"""U-HUB-release (ADR-1821 section 3): the release text parses strictly, as the target's gate parses it; anything else
is `request_invalid`."""

from __future__ import annotations

import hashlib
from datetime import UTC, datetime, timedelta

import pytest

from agent_hub import repo_names
from agent_hub.errors import HubError
from agent_hub.release import text

ISSUED = datetime(2026, 12, 19, 9, 0, 0, tzinfo=UTC)
SAMPLE = (
    "dfx-agent-release-v1\n"
    "repository DFXswiss/agent\n"
    "environment prd\n"
    "target agent-core/agent-hub\n"
    "pull 1830\n"
    "branch main\n"
    "base 0123456789abcdef0123456789abcdef01234567\n"
    "head-branch staging\n"
    "head fedcba9876543210fedcba9876543210fedcba98\n"
    "tree 89abcdef0123456789abcdef0123456789abcdef\n"
    "artifact source\n"
    "issued 2026-12-19T09:00:00Z\n"
    "not-after 2026-12-19T21:00:00Z\n"
    "nonce 9f1c2a7e5b3d4c6a8e0f1a2b3c4d5e6f\n"
)


def test_the_example_of_the_adr_parses_with_its_request_id() -> None:
    found = text.parse(SAMPLE)
    assert (found.pull, found.base[:4], found.head[:4], found.tree[:4]) == (1830, "0123", "fedc", "89ab")
    assert (found.issued, found.not_after) == (ISSUED, ISSUED + timedelta(hours=12))
    assert found.request_id == hashlib.sha256(SAMPLE.encode("ascii")).hexdigest()
    rendered = text.render(
        pull=1830,
        base=found.base,
        head=found.head,
        tree=found.tree,
        issued=found.issued,
        not_after=found.not_after,
        nonce=found.nonce,
    )
    assert rendered == SAMPLE


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ("repository DFXswiss/agent", "repository dfxswiss/agent"),
        ("environment prd", "environment stg"),
        ("target agent-core/agent-hub", "target other/agent-hub"),
        ("branch main", "branch develop"),
        ("head-branch staging", "head-branch develop"),
        ("artifact source", "artifact image"),
        ("pull 1830", "pull 01830"),
        ("pull 1830", "pull 0"),
        ("pull 1830", "pull -1"),
        ("pull 1830", "pull 99999999999"),
        ("base 0123456789abcdef", "base 0123456789ABCDEF"),
        ("head fedcba9876543210fedcba9876543210fedcba98", "head 0123456789abcdef0123456789abcdef01234567"),
        ("tree 89abcdef0123456789abcdef0123456789abcdef", "tree 89abcdef"),
        ("issued 2026-12-19T09:00:00Z", "issued 2026-12-19T09:00:00.000Z"),
        ("issued 2026-12-19T09:00:00Z", "issued 2026-02-30T09:00:00Z"),
        ("not-after 2026-12-19T21:00:00Z", "not-after 2026-12-19T09:00:00Z"),
        ("not-after 2026-12-19T21:00:00Z", "not-after 2026-12-20T09:00:01Z"),
        ("nonce 9f1c2a7e5b3d4c6a8e0f1a2b3c4d5e6f", "nonce 9F1C2A7E5B3D4C6A8E0F1A2B3C4D5E6F"),
        ("nonce 9f1c2a7e5b3d4c6a8e0f1a2b3c4d5e6f", "nonce 9f1c2a7e"),
        ("pull 1830\nbranch main", "branch main\npull 1830"),
        ("pull 1830", "pull  1830"),
        ("dfx-agent-release-v1", "dfx-deploy-approval-v1"),
        ("nonce 9f1c2a7e5b3d4c6a8e0f1a2b3c4d5e6f\n", "nonce 9f1c2a7e5b3d4c6a8e0f1a2b3c4d5e6f"),
        ("nonce 9f1c2a7e5b3d4c6a8e0f1a2b3c4d5e6f\n", "nonce 9f1c2a7e5b3d4c6a8e0f1a2b3c4d5e6f\nextra 1\n"),
        ("\n", "\r\n"),
        ("environment prd", "environment pré"),
    ],
)
def test_every_other_text_is_refused(old: str, new: str) -> None:
    changed = SAMPLE.replace(old, new, 1)
    assert changed != SAMPLE
    with pytest.raises(HubError) as refused:
        text.parse(changed)
    assert (refused.value.code, refused.value.detail) == ("request_invalid", {"pointers": ["/text"]})


def test_exactly_24_hours_is_the_longest_validity_and_the_size_is_bounded() -> None:
    assert text.parse(SAMPLE.replace("not-after 2026-12-19T21:00:00Z", "not-after 2026-12-20T09:00:00Z"))
    with pytest.raises(HubError):
        text.parse(SAMPLE + " " * 1024)


def test_only_main_of_this_repository_is_the_release() -> None:
    assert text.governs("DFXswiss/agent", "main")
    assert text.governs("dfxswiss/agent", "MAIN")
    assert not text.governs("dfxswiss/agent", "staging")
    assert not text.governs("dfxswiss/app", "main")
    assert text.opens("DFXswiss/agent", "main", "staging")
    assert not text.opens("dfxswiss/agent", "MAIN", "staging")
    assert not text.opens("dfxswiss/agent", "main", "Staging")
    assert not text.opens("dfxswiss/agent", "main", "hotfix")
    assert not text.opens("dfxswiss/app", "main", "staging")


def test_the_release_approval_follows_the_repository_under_every_name(monkeypatch: pytest.MonkeyPatch) -> None:
    now, later = "dfxswiss/platform", "dfxswiss/between"
    rows = (repo_names.Former(text.REPO, now, ISSUED), repo_names.Former(later, now, ISSUED))
    monkeypatch.setattr(repo_names._Known, "rows", rows)
    assert text.repo_now() == now
    for name in ("DFXswiss/Platform", "DFXswiss/agent", later):
        assert text.governs(name, "main")
        assert text.opens(name, "main", "staging")
        with pytest.raises(HubError) as refused:
            text.refuse_unapproved(name, "main", "person")
        assert refused.value.detail == {"reason": "release_approval_required"}
        text.refuse_unapproved(name, "main", text.ORIGIN)
    # another repository that took the name is another one
    taken = repo_names.Former(text.REPO, now, ISSUED, ISSUED + timedelta(days=1))
    monkeypatch.setattr(repo_names._Known, "rows", (taken,))
    assert (text.governs(now, "main"), text.governs(text.REPO, "main")) == (True, False)
