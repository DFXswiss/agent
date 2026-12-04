"""Git object ids of SHA-1 and SHA-256 repositories in the agent tool: the shared patterns accept exactly 40 or 64
hex digits, and every check of the tool that expects a full object id takes them."""

from __future__ import annotations

import hashlib

import pytest

from agent_cli import (
    a38_guard,
    a38_review,
    allow,
    coordinator_common,
    dispatch,
    github_act,
    ingest,
    local_ci,
    object_ids,
    pr_guard_config,
    runner_worker,
    small_change,
)
from agent_cli.a38_job_adapters import common

SHA1 = "0123456789abcdef0123456789abcdef01234567"
SHA256 = "183fecd6233aa3b17a0e6046f9a087d1ff3abb34b4c3e05509e7244c52181508"
NOT_FULL = ["a" * 39, "a" * 41, "a" * 63, "a" * 65, "g" * 40, "", "0123456"]


@pytest.mark.parametrize("value", [SHA1, SHA256])
def test_full_lower_case_ids_of_both_formats(value: str) -> None:
    assert object_ids.FULL_RE.fullmatch(value)
    assert object_ids.FULL_ANY_CASE_RE.fullmatch(value)
    assert object_ids.FULL_ANY_CASE_RE.fullmatch(value.upper())
    assert object_ids.SHORT_RE.fullmatch(value)
    assert not object_ids.FULL_RE.fullmatch(value.upper())


@pytest.mark.parametrize("value", NOT_FULL)
def test_no_other_length_is_a_full_id(value: str) -> None:
    assert not object_ids.FULL_RE.fullmatch(value)
    assert not object_ids.FULL_ANY_CASE_RE.fullmatch(value)


def test_short_ids_are_7_to_64_lower_case_digits() -> None:
    assert object_ids.SHORT_RE.fullmatch("a" * 7)
    assert object_ids.SHORT_RE.fullmatch("a" * 41)
    assert not object_ids.SHORT_RE.fullmatch("a" * 6)
    assert not object_ids.SHORT_RE.fullmatch("a" * 65)
    assert not object_ids.SHORT_RE.fullmatch("A" * 7)


def test_find_full_takes_a_whole_sha256_id_and_keeps_sha1_finds() -> None:
    assert object_ids.find_full(f"head {SHA256} passes") == [SHA256]
    assert object_ids.find_full(f"head {SHA1} passes") == [SHA1]
    assert object_ids.find_full(f"{SHA1} and {SHA256}") == [SHA1, SHA256]
    assert object_ids.find_full("short 0123456 only") == []


def test_blob_id_hashes_in_the_format_of_the_id() -> None:
    data = b"hello\n"
    assert object_ids.blob_id(data, SHA1) == "ce013625030ba8dba906f756967f9e9ca394464a"
    assert object_ids.blob_id(data, SHA256) == hashlib.sha256(b"blob 6\0hello\n").hexdigest()
    assert object_ids.blob_id(data, SHA256) == "2cf8d83d9ee29543b34a87727421fdecb7e3f3a183d337639025de576db9ebb4"


@pytest.mark.parametrize(
    "pattern",
    [
        a38_guard.HEAD_SHA_RE,
        a38_review._SHA,
        allow._FULL_SHA,
        common.COMMIT_RE,
        coordinator_common._SHA_RE,
        dispatch._HEAD_SHA,
        ingest._HEAD_SHA,
        local_ci.HEAD_RE,
        pr_guard_config._SHA_RE,
        runner_worker._LOWER_SHA_RE,
        small_change._FULL_SHA,
        github_act._FULL_SHA_RE,
    ],
)
def test_every_head_check_of_the_tool_takes_both_formats(pattern: object) -> None:
    import re

    assert isinstance(pattern, re.Pattern)
    assert pattern.fullmatch(SHA1)
    assert pattern.fullmatch(SHA256)
    for value in NOT_FULL:
        assert not pattern.fullmatch(value), value


def test_review_evidence_and_second_review_heads_name_sha256_ids() -> None:
    found = a38_review._NA_EVIDENCE.fullmatch(f"markdown-only rebase, previously approved at {SHA256}")
    assert found is not None and found.group(1) == SHA256
    head = allow._EXTERNAL_SECOND_REVIEW_HEAD.search(f"external second review by x at {SHA256}")
    assert head is not None and head.group(1) == SHA256
    head = allow._EXTERNAL_SECOND_REVIEW_HEAD.search(f"external second review by x at {SHA1}")
    assert head is not None and head.group(1) == SHA1
