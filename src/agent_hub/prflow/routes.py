"""The release chain of a repository, from its listed branches (ADR-1661 §4).

The hub keeps the branches of every core repository in the order `core_repos.json` lists them
(`agent_hub.pulls.core_repos`, `hub.core_branch`): `develop`, `staging`, `main` for a repository with the full release
path, `develop`, `main` for one without `staging`, and `main` alone for a repository that works on its default branch
directly. The chain is that list, read from the integration branch to production:

- `integration`: the first branch, the base of every ordinary pull request.
- a **release step** is a pull request from one branch of the chain to the next one, from the repository itself
  (never a fork). Its merge is a release: the hub never merges it on its own; it routes it to the person or the
  explicit policy of the executor (`Step.needs_person`).
- every other pull request into a later branch of the chain is no route at all (`off_route`): the hub plans nothing
  for it but an explanation, as the check `release source branch` refuses it today. So is a pull request of this
  repository from a branch of the chain into the integration branch (a back-merge); a fork's branch of the same name
  is the fork's own and stays `ordinary`, and the planner gives a fork no CI. A pull request into a base outside the
  chain (a stacked pull request into another feature branch) is `off_route` as well: its process starts once it
  targets the integration branch.

Branch names are compared with case, as the light jobs' first steps do; a case variant of a chain branch is
`off_route` (CONTRIBUTING.md, "Branch names must therefore not be a case variant").
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal

Kind = Literal["ordinary", "release", "off_route"]


@dataclass(frozen=True)
class Chain:
    branches: tuple[str, ...]

    @classmethod
    def of(cls, branches: Sequence[str]) -> Chain:
        listed = tuple(branches)
        if not listed or len(set(listed)) != len(listed):
            raise ValueError("a release chain names each branch once and at least one")
        return cls(listed)

    @property
    def integration(self) -> str:
        return self.branches[0]

    def is_long_lived(self, ref: str) -> bool:
        """A branch of the chain, or a case variant of one: never a feature branch."""
        return ref.lower() in {branch.lower() for branch in self.branches}


@dataclass(frozen=True)
class Step:
    kind: Kind
    needs_person: bool
    explanation: str


def classify(chain: Chain, *, head_ref: str, base: str, fork: bool) -> Step:
    """What a pull request from `head_ref` into `base` is on `chain` (module docstring)."""
    branches = chain.branches
    if base == chain.integration:
        if fork or not chain.is_long_lived(head_ref):
            return Step("ordinary", False, "ordinary")
        return Step("off_route", False, "back_merge_of_long_lived_branch")
    if not fork and head_ref in branches and base in branches:
        position = branches.index(head_ref)
        if position + 1 < len(branches) and branches[position + 1] == base:
            return Step("release", True, f"release_{head_ref}_to_{base}")
    return Step("off_route", False, "not_a_route_of_the_chain")
