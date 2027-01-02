"""U-HUB-merging (ADR-1660 section 4, "The merge result is checked"): the calls that build a group through the shared
provider, in their order, whom a conflict leaves out, and what fails the build. Without a database."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any
from uuid import UUID

import pytest

from agent_hub.dfx_app.provider import DfxAppError
from agent_hub.merging import check_writer
from agent_hub.merging.mergecheck import BuildFailed, Built, Member, Order

REPO = "dfxswiss/agent"
ORG = "0197a2ce-0000-7000-8000-000000000001"
TIP = "b" * 40
MEMBERS = tuple(Member(UUID(int=number), number, f"{number:040x}") for number in (41, 42, 43))
ORDER = Order(ORG, REPO, "develop", TIP, MEMBERS)
AT = f"/repos/{REPO}"


class Provider:
    """The shared provider: `answers` the status of each call in order after which every one succeeds, a failure of the
    request instead of a status, or `refuse` that of the client."""

    def __init__(self, *answers: int | DfxAppError, refuse: DfxAppError | None = None) -> None:
        self.answers, self.refuse = list(answers), refuse
        self.sent: list[tuple[str, str, str, Any]] = []
        self.named = True
        self.before: Any = TIP
        """The newest commit of the branch, the first parent of the next merge."""

    def role(self, role: str) -> Any:
        def client(operation: str, repo: str, *, tenant: str) -> Any:
            assert (role, repo, tenant) == ("coordinator", REPO, ORG)
            if self.refuse is not None:
                raise self.refuse
            return SimpleNamespace(
                request=lambda method, path, json=None: self._answer(operation, method, path, json),
            )

        return SimpleNamespace(client=client)

    def _answer(self, operation: str, method: str, path: str, json: Any) -> Any:
        self.sent.append((operation, method, path.removeprefix(AT), json))
        usual = 204 if method == "DELETE" or path.endswith("/dispatches") else 201
        answer = self.answers.pop(0) if self.answers else usual
        if isinstance(answer, DfxAppError):
            raise answer
        made = None
        if answer == 201 and self.named:
            made = {"sha": f"{len(self.sent):040x}", "parents": [{"sha": self.before}, {"sha": "a" * 40}]}
            self.before = made["sha"] if path.endswith("/merges") else self.before
        return SimpleNamespace(status=answer, data=made)


def _build(provider: Provider | None, *, decides: bool = True, reaches: bool = True) -> Built:
    seen = SimpleNamespace(decides=lambda _repo: decides, reaches=lambda _repo: reaches)
    scope: Any = SimpleNamespace(seen=lambda: seen)
    return check_writer.builder(lambda: provider, scope)(ORDER)


def test_the_branch_begins_anew_at_the_base_and_each_light_workflow_runs_once_on_all_members() -> None:
    provider = Provider()
    built = _build(provider)
    commit = f"{5:040x}"  # the answer to the last merge, the fifth call
    assert built == Built(commit, MEMBERS)
    merges = [
        (
            "merge.check",
            "POST",
            "/merges",
            {
                "base": "merge-check/develop",
                "head": each.head,
                "commit_message": f"Merge result of #{each.number} [skip ci]",
            },
        )
        for each in MEMBERS
    ]
    assert provider.sent == [
        ("merge.check", "DELETE", "/git/refs/heads/merge-check/develop", None),
        ("merge.check", "POST", "/git/refs", {"ref": "refs/heads/merge-check/develop", "sha": TIP}),
        *merges,
        *(
            (
                "actions.dispatch",
                "POST",
                f"/actions/workflows/{name}/dispatches",
                {"ref": "merge-check/develop", "inputs": {"head": commit}},
            )
            for name in ("platform-pr-check.yml", "platform-static.yml")
        ),
    ]


@pytest.mark.parametrize("gone", [404, 422])
def test_a_branch_that_is_not_there_yet_is_created(gone: int) -> None:
    assert _build(Provider(gone)).members == MEMBERS


def test_a_conflict_leaves_its_member_out_and_only_the_first_one_conflicts_with_the_base() -> None:
    provider = Provider(204, 201, 409, 201, 409)
    first, second, third = MEMBERS
    assert _build(provider) == Built(f"{4:040x}", (second,), (first, third), (first,))
    assert [call[0] for call in provider.sent].count("actions.dispatch") == 2


@pytest.mark.parametrize("status", [403, 404, 422])
def test_a_member_github_refuses_is_left_out_and_the_others_are_built(status: int) -> None:
    provider = Provider(204, 201, 201, status, 201)
    first, second, third = MEMBERS
    assert _build(provider) == Built(f"{5:040x}", (first, third), refused=(second,))
    assert [call[0] for call in provider.sent].count("actions.dispatch") == 2


def test_a_branch_another_process_created_anew_fails_the_build() -> None:
    provider = Provider()
    provider.before = "c" * 40
    with pytest.raises(BuildFailed, match="branch_moved"):
        _build(provider)


@pytest.mark.parametrize(
    "answers", [(409, 409, 409), (204, 204, 204), (404, 404, 404)], ids=["all conflict", "all contained", "all refused"]
)
def test_without_a_merge_no_workflow_starts(answers: tuple[int, ...]) -> None:
    provider = Provider(204, 201, *answers)
    assert _build(provider).commit is None
    assert all(call[0] == "merge.check" for call in provider.sent)


@pytest.mark.parametrize(
    ("answers", "code"),
    [
        ((403,), "github_403"),
        ((204, 422), "github_422"),
        ((204, 201, 401), "github_401"),
        ((204, 201, 201, 500), "github_500"),
        ((204, 201, 201, 201, 201, 422), "github_422"),
        ((204, DfxAppError("timeout")), "timeout"),
    ],
)
def test_any_other_answer_fails_the_build(answers: tuple[Any, ...], code: str) -> None:
    with pytest.raises(BuildFailed, match=code):
        _build(Provider(*answers))


def test_an_answer_without_its_commit_fails_the_build() -> None:
    provider = Provider()
    provider.named = False
    with pytest.raises(BuildFailed, match="invalid_answer"):
        _build(provider)


def test_without_a_provider_its_scope_or_a_client_nothing_is_sent() -> None:
    provider = Provider(refuse=DfxAppError("permission_missing"))
    for found, scope, code in (
        (None, {}, "no_provider"),
        (provider, {"decides": False}, "no_provider"),
        (provider, {"reaches": False}, "not_found"),
        (provider, {}, "permission_missing"),
    ):
        with pytest.raises(BuildFailed, match=code):
            _build(found, **scope)
    assert provider.sent == []
