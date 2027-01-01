"""The merge base of a head with its base branch, as the checks of the hub's own queue get it beside the head (spec 16
section 18.1c). The hub reads only the commit; the device downloads its code by a link, as it does with the head."""

from __future__ import annotations

import re
from typing import Any

from agent_hub.cicontrol.definition import OPERATION, ROLE
from agent_hub.measuring.writer import Access, NotWritten

PLAIN = re.compile(r"[A-Za-z0-9._/-]+")
"""A branch name that goes into the address of a request as it is; the provider takes no escaped one."""
SHA = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")
ONE_COMMIT = {"per_page": 1}
"""The first page of the comparison with one commit, as every other reader of a merge base asks for it: GitHub's
documentation promises the merge base on no later page."""


class MergeBases(Access):
    def of(self, org: str, repo: str, base: str, tip: str | None, head: str) -> str:
        """The merge base of `head` with the branch `base`, or with `tip`, the commit the hub knows it at, when its name
        is no `PLAIN` one. `NotWritten` or `DfxAppError` when GitHub names none."""
        branch = base if PLAIN.fullmatch(base) is not None else tip
        if branch is None:
            raise NotWritten("merge_base_branch_unknown")
        client = self.client(org, repo, ROLE, OPERATION)
        answer = client.request("GET", f"/repos/{repo}/compare/{branch}...{head}", params=ONE_COMMIT)
        commit = answer.data.get("merge_base_commit") if isinstance(answer.data, dict) else None
        sha = commit.get("sha") if isinstance(commit, dict) else None
        if answer.status != 200 or not isinstance(sha, str) or SHA.fullmatch(sha) is None:
            raise NotWritten(f"merge_base_http_{answer.status}")
        return sha


READER: list[Any] = [MergeBases()]
"""The job's reader (tests set a double)."""
