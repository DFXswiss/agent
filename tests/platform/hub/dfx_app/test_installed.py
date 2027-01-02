"""What the installation the organization chose reaches, as GitHub reports it to the provider (ADR-1778): the merge
writer's side of the organization's scope (`DfxAppProvider.installed_repositories`, `HubTokens.installed`). GitHub is
the inert double of `support.py`; nothing here is a list of the hub."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import pytest
from cryptography.hazmat.primitives.asymmetric import rsa

from agent_hub.dfx_app.provider import RepositoryFacts
from agent_hub.dfx_app.tokens import HubTokens
from agent_hub.github_budgets import hub_meter
from tests.platform.hub.dfx_app.support import (
    ACCOUNT_ID,
    FULL,
    INSTALLATION,
    Bindings,
    GitHub,
    installation_of,
    iso,
    provider,
)


@pytest.fixture(scope="module")
def key() -> rsa.RSAPrivateKey:
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


def test_the_selection_of_the_chosen_installation_with_a_metadata_token(key: rsa.RSAPrivateKey) -> None:
    github = GitHub(selected=frozenset({"agent", "app"}))
    made = provider(github, key)
    found = HubTokens(lambda: made).installed()
    assert found == frozenset({"dfxswiss/agent", "dfxswiss/app"})
    (mint,) = github.mints()
    assert mint.body == {"permissions": {"metadata": "read"}}  # metadata only, for this read alone
    assert made.kept_keys() == frozenset()  # never kept or handed out
    (listing,) = github.requests()
    assert (listing.method, listing.path) == ("GET", "/installation/repositories")
    assert listing.authorization.startswith("token ghs_")


def test_a_repository_of_another_account_counts_not(key: rsa.RSAPrivateKey) -> None:
    github = GitHub()
    github.answers[("GET", "/installation/repositories")] = (
        200,
        {"repositories": [{"full_name": "DFXswiss/agent"}, {"full_name": "other-org/agent"}, {"name": "x"}]},
        {},
    )
    assert provider(github, key).installed_repositories() == frozenset({"dfxswiss/agent"})


def test_the_app_s_jwt_answers_count_in_the_app_s_bucket_not_the_installation_s(
    key: rsa.RSAPrivateKey, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADR-1914 section 2a (review finding 1 of afe40ae): the provider's requests with the App's JWT - its reads of
    `/app...` and the token mint - count in the App's own bucket (`app:<id>`), its read with the installation token
    in the installation's; the installation's word is the one its own answer named. Red before: every answer of the
    provider was the installation's."""
    meter = hub_meter.Meter()
    monkeypatch.setattr(hub_meter, "METER", meter)
    github = GitHub()
    listed = github._default("GET", "/installation/repositories")
    rate = {"x-ratelimit-limit": "15000", "x-ratelimit-remaining": "14000", "x-ratelimit-reset": "1800000600"}
    github.answers[("GET", "/installation/repositories")] = (listed[0], listed[1], rate)
    made = provider(github, key)
    assert made.installed_repositories() is not None
    found = {item.identity: item for item in meter.drain()}
    own_identity, app_identity = made.meter_identity, made.app_meter_identity
    assert own_identity is not None
    assert app_identity is not None
    assert set(found) == {own_identity, app_identity}
    own = found[own_identity]
    assert (own.limit, own.remaining, dict(own.counted)) == (15000, 14000, {"read": 1})
    jwt_calls = [call for call in github.calls if call.path.startswith("/app")]
    assert dict(found[app_identity].counted) == {"read": len(jwt_calls)}
    assert found[app_identity].limit is None  # the double names no rate of the App: none taken over


@pytest.mark.parametrize("status", [401, 404, 502])
def test_no_complete_answer_is_none(key: rsa.RSAPrivateKey, status: int) -> None:
    github = GitHub()
    github.answers[("GET", "/installation/repositories")] = (status, {"message": "no"}, {})
    assert provider(github, key).installed_repositories() is None


@pytest.mark.parametrize(
    "case",
    [
        "widened",
        "widened-all",
        "no-permissions",
        "no-expiry",
        "expired",
        "within-margin",
        "bad-expiry",
        "personal-token",
    ],
)
def test_a_token_that_is_not_exactly_metadata_read_is_never_used(key: rsa.RSAPrivateKey, case: str) -> None:
    """GitHub's answer must echo exactly the asked permission and a valid expiry, as for every token of the provider:
    a widened token, one without its permissions or expiry, an expired one or no installation token is never used -
    no read of the installation's repositories is sent, and the scope stays unknown (None)."""
    github = GitHub()

    def mint(body: dict[str, Any], token: str) -> tuple[int, dict[str, Any]]:
        answer: dict[str, Any] = {
            "token": token,
            "expires_at": iso(github.clock[0] + 3600),
            "permissions": dict(body["permissions"]),
            "repository_selection": "selected",
        }
        if case.startswith("widened"):
            answer["permissions"] = {"contents": "write", "metadata": "read"}
            if case == "widened-all":
                answer["repository_selection"] = "all"
        changes: dict[str, dict[str, Any]] = {
            "no-expiry": {"expires_at": None},
            "expired": {"expires_at": iso(github.clock[0] - 1)},
            "within-margin": {"expires_at": iso(github.clock[0] + 120)},  # inside RENEW_MARGIN_SECONDS (300 s)
            "bad-expiry": {"expires_at": "soon"},
            "personal-token": {"token": "ghp_" + "x" * 36},
        }
        answer.update(changes.get(case, {}))
        if case == "no-permissions":
            del answer["permissions"]
        return 201, answer

    github.mint = mint
    assert provider(github, key).installed_repositories() is None
    assert len(github.mints()) == 1
    assert github.requests() == []  # no GET /installation/repositories with that token


def test_a_refused_or_missing_provider_reads_nothing(key: rsa.RSAPrivateKey) -> None:
    github = GitHub()
    unbound = provider(github, key, binding=Bindings(bound={}))
    assert unbound.installed_repositories() is None
    assert github.calls == []
    assert HubTokens(lambda: None).installed() is None


@pytest.mark.parametrize(
    ("granted", "writes"),
    [
        ({}, True),
        ({"pull_requests": "read"}, False),
        ({"contents": "read"}, False),
        ({"pull_requests": None}, False),
        ({"workflows": None, "checks": "read"}, True),
    ],
)
def test_the_answer_says_whether_the_installation_may_write_what_it_reaches(
    key: rsa.RSAPrivateKey, granted: dict[str, str | None], writes: bool
) -> None:
    """Review 2 of #4995: an installation lists its repositories whatever its account granted, so the right to write
    contents and pull requests comes from its verification, with the answer that names them."""
    permissions = {name: level for name, level in {**FULL, **granted}.items() if level is not None}
    github = GitHub(
        installation=installation_of(INSTALLATION, "DFXswiss", ACCOUNT_ID, permissions), selected=frozenset({"agent"})
    )
    answer = provider(github, key).reach_answer()
    assert answer is not None
    assert {name: fact.writes for name, fact in answer.facts.items()} == {"dfxswiss/agent": writes}


def test_the_facts_of_the_reached_repositories_come_with_the_same_answer(key: rsa.RSAPrivateKey) -> None:
    """ADR-4518: GitHub's ID, visibility, archive mark and default branch of each reached repository, beside a set that
    is the same with and without them; a value of another form is none. They are part of the answer that names the
    repositories (`reach_answer`) and the provider keeps none beside it: an ask without an answer has no facts."""
    path = ("GET", "/installation/repositories")
    facts = {"id": 7, "private": True, "archived": True, "default_branch": "trunk"}
    odd = {"id": "7", "private": "no", "archived": "yes", "default_branch": "x" * 256}
    github = GitHub()
    listed = [
        {"full_name": "DFXswiss/Agent", **facts},
        {"full_name": "DFXswiss/odd", **odd},
        {"full_name": "DFXswiss/bare", "id": 0, "default_branch": ""},
        {"full_name": "other-org/agent", **facts},
    ]
    github.answers[path] = (200, {"repositories": listed}, {})
    made = provider(github, key)
    assert not hasattr(made, "repository_facts")  # no facts of the provider's own that an unaccepted ask could change
    assert made.installed_repositories() == frozenset({"dfxswiss/agent", "dfxswiss/odd", "dfxswiss/bare"})
    known = {
        "dfxswiss/agent": RepositoryFacts(7, True, True, "trunk"),
        "dfxswiss/odd": RepositoryFacts(None, None, False, None),
        "dfxswiss/bare": RepositoryFacts(None, None, False, None),
    }
    answer = made.reach_answer()
    assert answer is not None
    assert (answer.repos, answer.partial, dict(answer.facts)) == (frozenset(known), False, known)
    assert made.reach() == (frozenset(known), False)
    asked = {fact.asked_at for fact in answer.facts.values()}
    assert asked == {datetime.fromtimestamp(github.clock[0], UTC)}  # when this very ask began
    with pytest.raises(TypeError):
        answer.facts["dfxswiss/agent"] = RepositoryFacts(7, True, False, "trunk")  # type: ignore[index]
    github.answers[path] = (502, {"message": "no"}, {})
    assert made.reach_answer() is None
    github.answers[path] = (200, {"repositories": []}, {})
    answer = made.reach_answer()
    assert answer is not None
    assert answer[:4] == (frozenset(), False, {}, frozenset())
