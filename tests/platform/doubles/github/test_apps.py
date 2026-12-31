"""U-DBL-github (ADR-681): GitHub Apps of organizations in the double - the App's JWT (RS256, checked with the standard
library), `GET /app`, the App's installations, installation tokens narrowed to repositories and permissions, the bot
user, commits GitHub signs for the App, pull requests and comments of the bot, the workflow gate, and every refusal.

The App's key pair is generated per test session (a test-only key, never a real one)."""

from __future__ import annotations

import base64
import json
from collections.abc import Callable
from typing import Any

import pytest
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa

from agent_doubles.github import appjwt
from agent_doubles.github.repos import SeedError, World
from agent_runner.github import rebase

from .conftest import TOKEN

KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
OTHER_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
PUBLIC = KEY.public_key().public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo)
PKCS1 = KEY.public_key().public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.PKCS1)
NOW = 1_800_000_000
APP_ID = 77
CLIENT = "Iv23.octo"
SLUG = "octo-agent"
BOT = f"{SLUG}[bot]"
BOT_ID = 4242
REPO = "octo-org/hello"


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def jwt(
    *,
    iss: object = CLIENT,
    iat: object = NOW - 60,
    exp: object = NOW + 540,
    key: rsa.RSAPrivateKey = KEY,
    alg: str = "RS256",
) -> str:
    header = _b64(json.dumps({"alg": alg, "typ": "JWT"}).encode())
    claims = _b64(json.dumps({"iat": iat, "exp": exp, "iss": iss}).encode())
    signature = key.sign(f"{header}.{claims}".encode(), padding.PKCS1v15(), hashes.SHA256())
    return f"{header}.{claims}.{_b64(signature)}"


def app_seed(base: dict[str, Any], **app: Any) -> dict[str, Any]:
    """`base` with the App `octo-agent` installed on `octo-org` for `hello` and `second` (installation 41)."""
    return {
        **base,
        "apps": [
            {
                "id": APP_ID,
                "slug": SLUG,
                "name": "Octo agent",
                "client_id": CLIENT,
                "owner": "octo-org",
                "bot_id": BOT_ID,
                "public_key": PUBLIC.decode(),
                **app,
            }
        ],
        "installations": [
            *base["installations"],
            {"id": 41, "account": "octo-org", "app_id": APP_ID, "repositories": [REPO, "octo-org/second"]},
        ],
    }


@pytest.fixture
def gh(start_github: Callable[..., Any], seed: Callable[[], dict[str, Any]]) -> Any:
    return start_github(app_seed(seed()))


def token_of(gh: Any, body: Any = None, installation: int = 41) -> str:
    answer = gh.api("POST", f"/app/installations/{installation}/access_tokens", body, token=jwt())
    assert answer.status == 201, answer.body
    token: str = answer.json()["token"]
    return token


# --- the JWT ----------------------------------------------------------------------------------------------


def test_public_numbers_reads_both_pem_forms_and_refuses_anything_else() -> None:
    numbers = KEY.public_key().public_numbers()
    assert appjwt.public_numbers(PUBLIC.decode()) == (numbers.n, numbers.e)
    assert appjwt.public_numbers(PKCS1.decode()) == (numbers.n, numbers.e)

    def pem(der_hex: str) -> str:
        encoded = base64.b64encode(bytes.fromhex(der_hex)).decode()
        return f"-----BEGIN PUBLIC KEY-----\n{encoded}\n-----END PUBLIC KEY-----"

    bad = {
        "no key": "no PEM public key",
        "-----BEGIN PUBLIC KEY-----\nA\n-----END PUBLIC KEY-----": "bad base64",
        pem("020101"): "not a sequence",  # an INTEGER
        pem("3000"): "truncated",  # an empty SEQUENCE
        pem("30"): "truncated",
        pem("3080"): "bad length",  # an indefinite length
        pem("30850000000000"): "bad length",  # a length of five bytes
        pem("308201"): "bad length",  # a long form cut off
        pem("3005"): "truncated",  # longer than the data
        "-----BEGIN RSA PUBLIC KEY-----\nMAYEAQEEAQE=\n-----END RSA PUBLIC KEY-----": "not an RSA key",  # OCTET STRINGs
        pem("30073002060003010000"): "not an RSA key",  # another algorithm (an empty OID)
        pem("3010300b06092a864886f70d010101030101"): "not an RSA key",  # a bit string with unused bits
        pem("3012300b06092a864886f70d010101030300020000"): "not a sequence",  # a bit string without a SEQUENCE
    }
    for text, reason in bad.items():
        with pytest.raises(appjwt.KeyInvalid, match=reason):
            appjwt.public_numbers(text)


def test_signature_valid_refuses_a_wrong_length_and_a_value_above_the_modulus() -> None:
    numbers = KEY.public_key().public_numbers()
    signed = b"data"
    good = KEY.sign(signed, padding.PKCS1v15(), hashes.SHA256())
    assert appjwt.signature_valid(numbers.n, numbers.e, signed, good)
    assert not appjwt.signature_valid(numbers.n, numbers.e, b"other", good)
    assert not appjwt.signature_valid(numbers.n, numbers.e, signed, good[1:])
    assert not appjwt.signature_valid(numbers.n, numbers.e, signed, b"\xff" * len(good))


def test_verify_answers_the_app_or_githubs_refusal() -> None:
    world = World()
    app_spec = {"id": APP_ID, "slug": SLUG, "owner": "octo-org", "client_id": CLIENT, "public_key": PUBLIC.decode()}
    world.seed({"apps": [app_spec]})
    find = world.app_for_issuer
    app = world.apps[APP_ID]
    assert appjwt.verify(jwt(), find, NOW) is app
    assert appjwt.verify(jwt(iss=APP_ID), find, NOW) is app
    assert appjwt.verify(jwt(iss=str(APP_ID)), find, NOW) is app
    assert appjwt.verify(jwt(iss=True), find, NOW) == appjwt.UNDECODABLE
    assert appjwt.verify(jwt(iss="Iv23.unknown"), find, NOW) == appjwt.UNDECODABLE
    assert appjwt.verify(jwt(key=OTHER_KEY), find, NOW) == appjwt.UNDECODABLE
    assert appjwt.verify(jwt(alg="HS256"), find, NOW) == appjwt.UNDECODABLE
    assert appjwt.verify("a.b.c", find, NOW) == appjwt.UNDECODABLE
    assert appjwt.verify("a.b", find, NOW) == appjwt.UNDECODABLE
    listed = _b64(b"[]")
    assert appjwt.verify(f"{listed}.{listed}.{listed}", find, NOW) == appjwt.UNDECODABLE
    assert appjwt.verify(jwt(iat=NOW + 61), find, NOW) == appjwt.NOT_ISSUED
    assert appjwt.verify(jwt(iat="now"), find, NOW) == appjwt.NOT_ISSUED
    assert appjwt.verify(jwt(exp=NOW), find, NOW) == appjwt.EXPIRED
    assert appjwt.verify(jwt(exp=None), find, NOW) == appjwt.EXPIRED
    assert appjwt.verify(jwt(iat=NOW - 60, exp=NOW + 541), find, NOW) == appjwt.TOO_LONG
    assert appjwt.looks_like(jwt())
    assert not appjwt.looks_like("ghs_token")


# --- seeding ----------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("app", "message"),
    [
        ({"slug": "Bad_Slug"}, "invalid or taken"),
        ({"owner_type": "Team"}, "app.owner_type must be one of"),
        ({"public_key": "no key"}, "app.public_key must be an RSA public key in PEM"),
        ({"permissions": {"contents": "admin"}}, "app.permissions.contents must be read or write"),
        ({"unknown": 1}, "app: unknown keys"),
    ],
)
def test_a_bad_app_seed_is_refused_and_leaves_nothing(
    seed: Callable[[], dict[str, Any]], app: dict[str, Any], message: str
) -> None:
    world = World()
    with pytest.raises(SeedError, match=message):
        world.seed(app_seed(seed(), **app))
    assert (world.apps, world.users, world.installations) == ({}, {}, {})


def test_an_app_seeded_twice_and_an_installation_of_an_unknown_app_are_refused(
    seed: Callable[[], dict[str, Any]],
) -> None:
    world = World()
    world.seed(app_seed(seed()))
    with pytest.raises(SeedError, match="invalid or taken"):
        world.seed({"apps": [{"id": APP_ID, "slug": "other", "owner": "octo-org", "public_key": PUBLIC.decode()}]})
    with pytest.raises(SeedError, match="invalid or taken"):
        world.seed({"apps": [{"slug": SLUG, "owner": "octo-org", "public_key": PUBLIC.decode()}]})
    with pytest.raises(SeedError, match="installation app 99 is not seeded"):
        world.seed({"installations": [{"id": 51, "account": "octo-org", "app_id": 99}]})
    with pytest.raises(SeedError, match="installation app True is not seeded"):
        world.seed({"installations": [{"id": 51, "account": "octo-org", "app_id": True}]})
    defaulted = World()
    defaulted.seed({"apps": [{"slug": "plain", "owner": "octo-org", "public_key": PKCS1.decode()}]})
    [app] = defaulted.apps.values()
    assert (app.name, app.client_id, app.owner_type, defaulted.users["plain[bot]"].type) == (
        "plain",
        f"Iv23.double{app.id}",
        "Organization",
        "Bot",
    )


def test_an_app_installation_is_never_visible_to_a_user_token(gh: Any) -> None:
    listed = gh.get("/user/installations")["installations"]
    assert [item["id"] for item in listed] == [31]
    assert gh.api("GET", "/user/installations/41/repositories").status == 404


# --- routes of the JWT ------------------------------------------------------------------------------------


def test_the_app_routes_answer_the_jwt(gh: Any) -> None:
    app = gh.get("/app", token=jwt())
    assert (app["id"], app["slug"], app["client_id"], app["owner"]["login"]) == (APP_ID, SLUG, CLIENT, "octo-org")
    assert app["html_url"].endswith(f"/apps/{SLUG}")
    listed = gh.get("/app/installations", token=jwt())
    assert [(item["id"], item["app_id"], item["app_slug"]) for item in listed] == [(41, APP_ID, SLUG)]
    one = gh.get("/app/installations/41", token=jwt())
    assert (one["id"], one["client_id"], one["permissions"]["contents"]) == (41, CLIENT, "write")
    assert gh.api("GET", "/app/installations/31", token=jwt()).status == 404  # the platform App's
    assert gh.api("GET", "/app/installations/99", token=jwt()).status == 404
    assert gh.get(f"/repos/{REPO}/installation", token=jwt())["id"] == 41
    assert gh.api("GET", "/repos/octo-org/hidden/installation", token=jwt()).status == 404
    assert gh.api("GET", "/repos/octo-org/nothing/installation", token=jwt()).status == 404


def test_the_installation_of_a_former_name_redirects_only_where_the_app_is_installed(gh: Any) -> None:
    world = gh.double.world
    for name in (REPO, "octo-org/hidden"):
        repo = world.repo(*name.split("/"))
        world.rename(repo, f"{repo.name}-new")
    moved = gh.api("GET", f"/repos/{REPO}/installation", token=jwt())
    assert (moved.status, moved.json()["message"]) == (301, "Moved Permanently")
    assert gh.get(f"/repos/{REPO}-new/installation", token=jwt())["id"] == 41
    assert gh.api("GET", "/repos/octo-org/hidden/installation", token=jwt()).status == 404


def test_a_jwt_reaches_nothing_else_and_a_bad_one_is_refused(gh: Any) -> None:
    refused = gh.api("GET", "/user", token=jwt())
    assert (refused.status, refused.json()["message"]) == (403, "Resource not accessible by integration")
    assert gh.api("GET", f"/repos/{REPO}", token=jwt()).status == 403
    expired = gh.api("GET", "/app", token=jwt(exp=NOW - 1))
    assert (expired.status, expired.json()["message"]) == (401, appjwt.EXPIRED)
    assert gh.api("GET", "/app", token=jwt(key=OTHER_KEY)).json()["message"] == appjwt.UNDECODABLE
    user_token = gh.api("GET", "/app")  # a user token on an App route
    assert (user_token.status, user_token.json()["message"]) == (401, appjwt.UNDECODABLE)


def test_access_tokens_are_narrowed_to_repositories_and_permissions(gh: Any) -> None:
    whole = gh.api("POST", "/app/installations/41/access_tokens", token=jwt())
    assert whole.status == 201
    body = whole.json()
    assert body["token"].startswith("ghs_")
    assert body["expires_at"] == "2027-01-15T09:00:00Z"  # one hour after the double's clock
    assert (body["repository_selection"], "repositories" in body) == ("all", False)
    assert body["permissions"] == {"contents": "write", "issues": "write", "metadata": "read", "pull_requests": "write"}
    narrowed = gh.api(
        "POST",
        "/app/installations/41/access_tokens",
        {"repositories": ["Hello"], "permissions": {"contents": "read", "metadata": "read"}},
        token=jwt(),
    ).json()
    assert [repo["full_name"] for repo in narrowed["repositories"]] == [REPO]
    assert (narrowed["repository_selection"], narrowed["permissions"]) == (
        "selected",
        {"contents": "read", "metadata": "read"},
    )
    token = narrowed["token"]
    assert gh.get(f"/repos/{REPO}", token=token)["permissions"]["push"] is False
    assert gh.api("GET", "/repos/octo-org/hidden", token=token).status == 404  # private, not named in the token
    # a public repository not named in the token: its data is read like by anyone, a write is not found
    assert gh.get("/repos/octo-org/second/git/ref/heads/main", token=token)["ref"] == "refs/heads/main"
    blob = {"content": "x", "encoding": "utf-8"}
    assert gh.api("POST", "/repos/octo-org/second/git/blobs", blob, token=token).status == 404
    write = gh.api("POST", f"/repos/{REPO}/git/blobs", blob, token=token)
    assert (write.status, write.json()["message"]) == (403, "Resource not accessible by integration")


@pytest.mark.parametrize(
    ("body", "status", "message"),
    [
        ({"repositories": ["hidden"]}, 422, "There is at least one repository"),
        ({"permissions": {"administration": "read"}}, 422, "The permissions requested are not granted"),
        ({"permissions": {"metadata": "write"}}, 422, "The permissions requested are not granted"),
        ({"permissions": {"contents": "admin"}}, 422, "The permissions requested are not granted"),
        ({"repositories": "hello"}, 422, "properties/repositories"),
        ({"repositories": [1]}, 422, "properties/repositories"),
        ({"permissions": ["contents"]}, 422, "properties/permissions"),
        ({"permissions": {"contents": 1}}, 422, "properties/permissions"),
    ],
)
def test_an_access_token_beyond_the_installation_is_refused(gh: Any, body: Any, status: int, message: str) -> None:
    answer = gh.api("POST", "/app/installations/41/access_tokens", body, token=jwt())
    assert answer.status == status
    assert message in answer.json()["message"]


def test_an_installation_token_acts_as_the_bot_and_expires(gh: Any) -> None:
    token = token_of(gh)
    refused = gh.api("GET", "/user", token=token)
    assert (refused.status, refused.json()["message"]) == (403, "Resource not accessible by integration")
    assert gh.api("GET", "/user/repos", token=token).status == 403
    bot = gh.get(f"/users/{BOT}", token=token)
    assert (bot["login"], bot["id"], bot["type"]) == (BOT, BOT_ID, "Bot")
    assert gh.get("/users/octo-user", token=token)["type"] == "User"
    assert gh.api("GET", "/users/nobody", token=token).status == 404
    listed = gh.get("/installation/repositories", token=token)
    assert [repo["full_name"] for repo in listed["repositories"]] == [REPO, "octo-org/second"]
    assert listed["repository_selection"] == "selected"
    assert listed["repositories"][0]["permissions"]["push"] is True
    other = gh.api("GET", "/installation/repositories")  # a user token
    assert (other.status, "installation access token" in other.json()["message"]) == (403, True)
    assert gh.api("GET", "/repos/octo-org/hidden", token=token).status == 404
    gh.clock.now += 3600
    assert gh.api("GET", f"/repos/{REPO}", token=token).status == 401


def test_a_check_run_of_an_installation_token_names_its_app_and_the_list_filters_by_name(gh: Any) -> None:
    """GitHub records the App whose installation token created a check run and lists it with `app.id` and `app.slug`
    (ADR-871: auto-merge counts only `agent/approval` of the App `check_app_id`), and `check_name` lists only the runs
    of exactly that name. The double also takes a run of a person's token (GitHub refuses it), which names no App:
    such a run never counts for the App."""
    head = gh.get(f"/repos/{REPO}/git/ref/heads/main")["object"]["sha"]
    token = token_of(gh)
    by_app = gh.api(
        "POST",
        f"/repos/{REPO}/check-runs",
        {"name": "agent/approval", "head_sha": head, "conclusion": "success"},
        token=token,
    )
    assert by_app.status == 201
    assert by_app.json()["app"] == {"id": APP_ID, "slug": SLUG}
    by_person = gh.api("POST", f"/repos/{REPO}/check-runs", {"name": "agent/approval", "head_sha": head})
    assert "app" not in by_person.json()
    gh.api("POST", f"/repos/{REPO}/check-runs", {"name": "lint", "head_sha": head, "conclusion": "success"})
    named = gh.get(f"/repos/{REPO}/commits/{head}/check-runs?check_name=agent/approval&filter=all")["check_runs"]
    assert [(run["name"], run.get("app")) for run in named] == [
        ("agent/approval", {"id": APP_ID, "slug": SLUG}),
        ("agent/approval", None),
    ]
    assert gh.get(f"/repos/{REPO}/commits/{head}/check-runs?check_name=none")["check_runs"] == []


def test_a_public_profile_is_answered_without_a_credential(gh: Any) -> None:
    """`GET /users/{login}` is public at GitHub (`agent-platform github connect --app-id` reads the bot user so): no
    credential, no failure; an unknown login is `404`; a bad credential stays `401`, and other routes still need one."""
    bot = gh.api("GET", f"/users/{BOT}", token=None)
    assert bot.status == 200
    found = bot.json()
    assert (found["login"], found["id"], found["type"]) == (BOT, BOT_ID, "Bot")
    assert "notification_email" not in found  # private, never in the public profile
    person = gh.get("/users/octo-user", token=None)
    assert (person["login"], person["id"], person["type"]) == ("octo-user", 101, "User")
    assert gh.api("GET", "/users/nobody", token=None).status == 404
    assert gh.api("GET", f"/users/{BOT}", token="unknown-token").status == 401
    assert gh.double.failures == []
    assert gh.api("GET", "/user", token=None).status == 401
    assert gh.double.failures == ["GET /user: request without credentials"]


def test_an_installation_token_reads_only_with_its_read_permissions(gh: Any) -> None:
    """GitHub checks the read permission of a route too (ADR-681): a token narrowed without `contents` reads no git
    data and fetches nothing, one without `pull_requests` lists no pull request, the comments of an issue take either
    `issues` or `pull_requests`, and `metadata` (the repository itself) every installation token holds."""
    pulls = token_of(gh, {"permissions": {"pull_requests": "read"}})
    assert gh.api("GET", f"/repos/{REPO}", token=pulls).status == 200  # metadata
    refused = gh.api("GET", f"/repos/{REPO}/git/ref/heads/main", token=pulls)
    assert (refused.status, refused.json()["message"]) == (403, "Resource not accessible by integration")
    assert gh.api("GET", f"/repos/{REPO}/pulls", token=pulls).status == 200
    assert gh.api("GET", f"/repos/{REPO}/issues/1/comments", token=pulls).status != 403  # either permission
    contents = token_of(gh, {"permissions": {"contents": "read"}})
    assert gh.api("GET", f"/repos/{REPO}/git/ref/heads/main", token=contents).status == 200
    assert gh.api("GET", f"/repos/{REPO}/pulls", token=contents).status == 403
    assert gh.api("GET", f"/repos/{REPO}/issues", token=contents).status == 403
    assert gh.api("GET", f"/repos/{REPO}/commits/main/check-runs", token=contents).status == 403
    assert gh.api("GET", f"/repos/{REPO}/commits/main/status", token=contents).status == 403
    secret = base64.b64encode(f"x-access-token:{pulls}".encode()).decode()
    fetch = {"authorization": f"Basic {secret}", "git-protocol": "version=2"}
    fetched = gh.client.request("POST", f"/{REPO}.git/git-upload-pack", b"0000", fetch)
    assert fetched.status == 404  # a Git fetch needs `contents` too


def test_a_pull_request_reads_with_pull_requests_and_an_issue_with_issues(gh: Any) -> None:
    """As GitHub enforces it on a private repository: `GET /pulls/{n}` needs pull requests read (GitHub refused it to a
    token with contents alone, although its list names contents as well); `GET /issues/{n}` needs issues read for an
    issue and pull requests read for a pull request's number (GitHub refused issues alone there)."""
    token = token_of(gh)
    number = gh.api(
        "POST", f"/repos/{REPO}/pulls", {"title": "Change", "head": "feature", "base": "main"}, token=token
    ).json()["number"]
    other = gh.api("POST", f"/repos/{REPO}/issues", {"title": "A bug"}, token=token).json()["number"]
    pulls = token_of(gh, {"permissions": {"pull_requests": "read"}})
    contents = token_of(gh, {"permissions": {"contents": "read"}})
    issues = token_of(gh, {"permissions": {"issues": "read"}})
    assert gh.api("GET", f"/repos/{REPO}/pulls/{number}", token=pulls).status == 200
    refused = gh.api("GET", f"/repos/{REPO}/pulls/{number}", token=contents)
    assert (refused.status, refused.json()["message"]) == (403, "Resource not accessible by integration")
    assert gh.api("GET", f"/repos/{REPO}/pulls/{number}", token=issues).status == 403
    assert gh.api("GET", f"/repos/{REPO}/issues/{number}", token=pulls).status == 200
    assert gh.api("GET", f"/repos/{REPO}/issues/{number}", token=issues).status == 403
    assert gh.api("GET", f"/repos/{REPO}/issues/{other}", token=issues).status == 200
    assert gh.api("GET", f"/repos/{REPO}/issues/{other}", token=pulls).status == 403
    assert gh.api("GET", f"/repos/{REPO}/pulls/{number}/files", token=contents).status == 403


def test_a_draft_change_needs_pull_requests_and_contents_write(gh: Any) -> None:
    """GitHub answers the draft mutations `FORBIDDEN` to an installation token without `contents: write`, also when it
    holds `pull_requests: write` (ready for review of a pull request of the App)."""
    token = token_of(gh)
    opened = {"title": "Change", "head": "feature", "base": "main", "draft": True}
    pull = gh.api("POST", f"/repos/{REPO}/pulls", opened, token=token).json()
    mutation = "markPullRequestReadyForReview(input: {pullRequestId: $id}) { pullRequest { isDraft } }"
    ready = {"query": f"mutation($id: ID!) {{ {mutation} }}", "variables": {"id": pull["node_id"]}}
    pulls_only = token_of(gh, {"permissions": {"pull_requests": "write", "contents": "read"}})
    refused = gh.api("POST", "/graphql", ready, token=pulls_only).json()["errors"][0]
    assert (refused["type"], refused["message"]) == ("FORBIDDEN", "Resource not accessible by integration")
    contents_only = token_of(gh, {"permissions": {"contents": "write"}})
    assert gh.api("POST", "/graphql", ready, token=contents_only).json()["errors"][0]["type"] == "FORBIDDEN"
    both = token_of(gh, {"permissions": {"pull_requests": "write", "contents": "write"}})
    done = gh.api("POST", "/graphql", ready, token=both).json()
    assert done["data"]["markPullRequestReadyForReview"]["pullRequest"]["isDraft"] is False


def test_update_refs_needs_contents_write_and_a_fork(gh: Any) -> None:
    """The mutation is part of the double for the branch of a fork, where GitHub takes no push of the runner."""
    node = gh.get(f"/repos/{REPO}", token=token_of(gh))["node_id"]
    head = gh.get(f"/repos/{REPO}/git/ref/heads/main", token=token_of(gh))["object"]["sha"]
    values = {"repository": node, "name": "refs/heads/main", "before": head, "after": head}
    body = {"query": rebase.MOVE, "variables": values}
    reads = token_of(gh, {"permissions": {"contents": "read"}})
    assert gh.api("POST", "/graphql", body, token=reads).json()["errors"][0]["type"] == "FORBIDDEN"
    writes = token_of(gh, {"permissions": {"contents": "write"}})
    assert gh.api("POST", "/graphql", body, token=writes).json()["errors"][0]["type"] == "UNPROCESSABLE"


def test_a_tree_made_from_another_keeps_its_empty_directories(gh: Any) -> None:
    """As git does: an empty directory stays until an entry removes, fills or replaces it."""

    def tree(entries: list[dict[str, Any]], base: str | None = None) -> str:
        body = {"tree": entries, **({} if base is None else {"base_tree": base})}
        made = gh.api("POST", f"/repos/{REPO}/git/trees", body)
        assert made.status == 201, made.body
        return str(made.json()["sha"])

    def paths(sha: str) -> list[str]:
        return [item["path"] for item in gh.get(f"/repos/{REPO}/git/trees/{sha}?recursive=1")["tree"]]

    folder: dict[str, Any] = {"mode": "040000", "type": "tree"}
    file = {"mode": "100644", "type": "blob", "content": "x"}
    base = tree([{"path": "f", **file}, {"path": "d/void", **folder, "sha": tree([])}])
    assert paths(base) == ["d", "d/void", "f"]
    assert paths(tree([{"path": "g", **file}], base)) == ["d", "d/void", "f", "g"]
    assert paths(tree([{"path": "d/void/x", **file}], base)) == ["d", "d/void", "d/void/x", "f"]
    assert paths(tree([{"path": "d/void", **folder, "sha": None}], base)) == ["f"]
    assert paths(tree([{"path": "e", **folder, "sha": base}])) == ["e", "e/d", "e/d/void", "e/f"]


def test_a_commit_of_the_app_without_author_is_signed_by_github_and_with_one_unsigned(gh: Any) -> None:
    token = token_of(gh)
    head = gh.get(f"/repos/{REPO}/git/ref/heads/main", token=token)["object"]["sha"]
    tree = gh.get(f"/repos/{REPO}/git/commits/{head}", token=token)["tree"]["sha"]
    message = "Change.\n\nCo-authored-by: octo-user <101+octo-user@users.noreply.github.com>\n"
    plain = {"message": message, "tree": tree, "parents": [head]}
    made = gh.api("POST", f"/repos/{REPO}/git/commits", plain, token=token)
    assert made.status == 201
    body = made.json()
    email = f"{BOT_ID}+{BOT}@users.noreply.github.com"
    assert (body["author"]["name"], body["author"]["email"]) == (BOT, email)
    assert (body["committer"]["name"], body["committer"]["email"]) == (BOT, email)
    assert body["message"] == message
    assert (body["verification"]["verified"], body["verification"]["reason"]) == (True, "valid")
    assert body["verification"]["signature"].startswith("-----BEGIN PGP SIGNATURE-----")
    rest = gh.get(f"/repos/{REPO}/commits/{body['sha']}", token=token)
    assert (rest["author"]["login"], rest["author"]["type"]) == (BOT, "Bot")
    again = gh.api("POST", f"/repos/{REPO}/git/commits", plain, token=token)
    assert again.json()["sha"] != body["sha"]  # GitHub's time of the commit moved on: another object
    author = {"name": "x", "email": "x@example.invalid"}
    custom = {"message": "Other.", "tree": tree, "parents": [head], "author": author}
    unsigned = gh.api("POST", f"/repos/{REPO}/git/commits", custom, token=token).json()
    assert (unsigned["verification"]["verified"], unsigned["verification"]["reason"]) == (False, "unsigned")


def test_pull_requests_and_comments_of_the_app_are_the_bots(gh: Any) -> None:
    token = token_of(gh)
    pull = gh.api(
        "POST", f"/repos/{REPO}/pulls", {"title": "Change", "head": "feature", "base": "main"}, token=token
    ).json()
    assert (pull["user"]["login"], pull["user"]["type"]) == (BOT, "Bot")
    comment = gh.api("POST", f"/repos/{REPO}/issues/{pull['number']}/comments", {"body": "Done."}, token=token).json()
    assert (comment["user"]["login"], comment["user"]["type"]) == (BOT, "Bot")
    narrowed = token_of(gh, {"permissions": {"contents": "read", "pull_requests": "read", "issues": "read"}})
    refused = gh.api("POST", f"/repos/{REPO}/issues/{pull['number']}/comments", {"body": "No."}, token=narrowed)
    assert refused.status == 403
    # a merge needs `contents: write` (GitHub refuses it with pull requests alone)
    pulls_only = token_of(gh, {"permissions": {"contents": "read", "pull_requests": "write"}})
    merge = gh.api("PUT", f"/repos/{REPO}/pulls/{pull['number']}/merge", {}, token=pulls_only)
    assert (merge.status, merge.json()["message"]) == (403, "Resource not accessible by integration")
    merged = gh.api("PUT", f"/repos/{REPO}/pulls/{pull['number']}/merge", {}, token=token)
    assert merged.status != 403  # with `contents: write` the merge reaches the double's own answer


def test_the_review_threads_of_a_pull_request_need_pull_requests_read(gh: Any) -> None:
    """The A38 guard's GraphQL query of a pull request's review threads: one empty page for a token that reads pull
    requests; `FORBIDDEN` for an installation token without, `NOT_FOUND` for a pull request that does not exist."""
    token = token_of(gh)
    number = gh.api(
        "POST", f"/repos/{REPO}/pulls", {"title": "Change", "head": "feature", "base": "main"}, token=token
    ).json()["number"]
    owner, name = REPO.split("/")
    query = "query($owner: String!) { repository { pullRequest { reviewThreads { nodes { isResolved } } } } }"

    def threads(variables: dict[str, Any], with_token: str) -> Any:
        return gh.api("POST", "/graphql", {"query": query, "variables": variables}, token=with_token).json()

    pull = {"owner": owner, "name": name, "number": number}
    found = threads(pull, token_of(gh, {"permissions": {"pull_requests": "read"}}))
    assert found["data"]["repository"]["pullRequest"]["reviewThreads"]["nodes"] == []
    refused = threads(pull, token_of(gh, {"permissions": {"contents": "read"}}))
    assert refused["errors"][0]["type"] == "FORBIDDEN"
    assert threads({"owner": owner, "name": name, "number": 999}, token)["errors"][0]["type"] == "NOT_FOUND"


def test_an_issue_write_on_a_pull_request_needs_pull_requests_write(gh: Any) -> None:
    """GitHub decides "Update an issue" and "Create an issue comment" by `pull_requests: write` when the number is a
    pull request (its labels, its comments) and refuses `issues: write` alone there; on an issue it decides them by
    `issues: write`."""
    token = token_of(gh)
    pull = gh.api("POST", f"/repos/{REPO}/pulls", {"title": "Change", "head": "feature", "base": "main"}, token=token)
    issue = gh.api("POST", f"/repos/{REPO}/issues", {"title": "A bug"}, token=token)
    number, other = pull.json()["number"], issue.json()["number"]
    pulls_only = token_of(gh, {"permissions": {"pull_requests": "write"}})
    issues_only = token_of(gh, {"permissions": {"issues": "write"}})
    labels = {"labels": ["ready"]}
    assert gh.api("PATCH", f"/repos/{REPO}/issues/{number}", labels, token=pulls_only).status == 200
    assert gh.api("POST", f"/repos/{REPO}/issues/{number}/comments", {"body": "Done."}, token=pulls_only).status == 201
    assert gh.api("PATCH", f"/repos/{REPO}/issues/{other}", labels, token=pulls_only).status == 403
    assert gh.api("POST", f"/repos/{REPO}/issues/{other}/comments", {"body": "No."}, token=pulls_only).status == 403
    for path, body in ((f"issues/{number}", labels), (f"issues/{number}/comments", {"body": "No."})):
        method = "PATCH" if body is labels else "POST"
        refused = gh.api(method, f"/repos/{REPO}/{path}", body, token=issues_only)
        assert (refused.status, refused.json()["message"]) == (403, "Resource not accessible by integration")
    assert gh.api("PATCH", f"/repos/{REPO}/issues/{other}", labels, token=issues_only).status == 200
    assert gh.api("POST", f"/repos/{REPO}/issues/{other}/comments", {"body": "Yes."}, token=issues_only).status == 201


def test_a_merge_of_a_workflow_change_needs_the_workflows_permission(
    start_github: Callable[..., Any], seed: Callable[[], dict[str, Any]]
) -> None:
    """GitHub refuses an App's merge of a pull request whose changes reach below `.github/workflows/` without
    `workflows: write` (ADR-681); with it the merge goes through."""
    granted = {
        "id": 41,
        "account": "octo-org",
        "app_id": APP_ID,
        "repositories": [REPO],
        "permissions": {"workflows": "write"},
    }
    gh = start_github({**app_seed(seed()), "installations": [*seed()["installations"], granted]})
    token = token_of(gh)
    head = gh.get(f"/repos/{REPO}/git/ref/heads/feature", token=token)["object"]["sha"]
    change = _workflow_commit(gh, token, head, ".github/workflows/ci.yml")
    assert gh.api("PATCH", f"/repos/{REPO}/git/refs/heads/feature", {"sha": change}, token=token).status == 200
    pull = gh.api("POST", f"/repos/{REPO}/pulls", {"title": "CI", "head": "feature", "base": "main"}, token=token)
    number = pull.json()["number"]
    narrowed = token_of(gh, {"permissions": {"contents": "write", "pull_requests": "write"}})
    refused = gh.api("PUT", f"/repos/{REPO}/pulls/{number}/merge", {}, token=narrowed)
    assert refused.status == 403
    assert "without `workflows` permission" in refused.json()["message"]
    assert gh.api("PUT", f"/repos/{REPO}/pulls/{number}/merge", {}, token=token).status == 200


def _workflow_commit(gh: Any, token: str, parent: str, path: str) -> str:
    blob = gh.api("POST", f"/repos/{REPO}/git/blobs", {"content": "on: push\n", "encoding": "utf-8"}, token=token)
    tree = gh.get(f"/repos/{REPO}/git/commits/{parent}", token=token)["tree"]["sha"]
    item = {"path": path, "mode": "100644", "type": "blob", "sha": blob.json()["sha"]}
    made_tree = gh.api("POST", f"/repos/{REPO}/git/trees", {"base_tree": tree, "tree": [item]}, token=token)
    commit = {"message": "Workflow.", "tree": made_tree.json()["sha"], "parents": [parent]}
    sha: str = gh.api("POST", f"/repos/{REPO}/git/commits", commit, token=token).json()["sha"]
    return sha


def test_a_tree_with_a_workflow_entry_needs_the_workflows_permission(
    gh: Any, start_github: Callable[..., Any], seed: Any
) -> None:
    """GitHub refuses `POST /git/trees` with an entry below `.github/workflows/` to an App token without `workflows:
    write` (`403 Resource not accessible by integration`, before any ref moves); a tree without such an entry, a user's
    token and an App token with `workflows: write` are answered."""
    token = token_of(gh)
    head = gh.get(f"/repos/{REPO}/git/ref/heads/main", token=token)["object"]["sha"]
    base = gh.get(f"/repos/{REPO}/git/commits/{head}", token=token)["tree"]["sha"]
    workflow = {"path": ".github/workflows/ci.yml", "mode": "100644", "type": "blob", "content": "on: push\n"}
    plain = {**workflow, "path": "docs/ci.yml"}
    refused = gh.api("POST", f"/repos/{REPO}/git/trees", {"base_tree": base, "tree": [plain, workflow]}, token=token)
    assert (refused.status, refused.json()["message"]) == (403, "Resource not accessible by integration")
    assert gh.api("POST", f"/repos/{REPO}/git/trees", {"base_tree": base, "tree": [plain]}, token=token).status == 201
    assert gh.api("POST", f"/repos/{REPO}/git/trees", {"base_tree": base, "tree": [workflow]}).status == 201  # a user
    allowed = start_github(
        {
            **app_seed(seed()),
            "installations": [
                *seed()["installations"],
                {"id": 41, "account": "octo-org", "app_id": APP_ID, "repositories": [REPO], "permissions": WORKFLOWS},
            ],
        }
    )
    granted = token_of(allowed, {"permissions": {"contents": "write", "workflows": "write"}})
    made = allowed.api("POST", f"/repos/{REPO}/git/trees", {"base_tree": base, "tree": [workflow]}, token=granted)
    assert made.status == 201


WORKFLOWS = {"workflows": "write"}


def test_a_workflow_change_needs_the_workflows_permission(gh: Any, start_github: Callable[..., Any], seed: Any) -> None:
    token = token_of(gh)
    head = gh.get(f"/repos/{REPO}/git/ref/heads/main", token=token)["object"]["sha"]
    workflow = _workflow_commit(gh, TOKEN, head, ".github/workflows/ci.yml")  # a user writes the objects
    plain = _workflow_commit(gh, token, head, "docs/ci.yml")
    refused = gh.api("PATCH", f"/repos/{REPO}/git/refs/heads/main", {"sha": workflow}, token=token)
    assert refused.status == 403
    assert "without `workflows` permission" in refused.json()["message"]
    created = gh.api("POST", f"/repos/{REPO}/git/refs", {"ref": "refs/heads/wf", "sha": workflow}, token=token)
    assert created.status == 403
    plain_ref = {"ref": "refs/heads/plain", "sha": plain}
    assert gh.api("POST", f"/repos/{REPO}/git/refs", plain_ref, token=token).status == 201
    widened = start_github(app_seed(seed(), permissions={"workflows": "write"}))
    asked = {"permissions": {"contents": "write", "workflows": "write"}}
    granted_installation = widened.api("POST", "/app/installations/41/access_tokens", asked, token=jwt())
    assert granted_installation.status == 422  # the installation (seeded with defaults) does not grant workflows
    allowed = start_github(
        {
            **app_seed(seed()),
            "installations": [
                *seed()["installations"],
                {
                    "id": 41,
                    "account": "octo-org",
                    "app_id": APP_ID,
                    "repositories": [REPO],
                    "permissions": {"workflows": "write"},
                },
            ],
        }
    )
    granted = token_of(allowed, {"permissions": {"contents": "write", "workflows": "write"}})
    base = allowed.get(f"/repos/{REPO}/git/ref/heads/main", token=granted)["object"]["sha"]
    change = _workflow_commit(allowed, granted, base, ".github/workflows/ci.yml")
    moved = allowed.api("PATCH", f"/repos/{REPO}/git/refs/heads/main", {"sha": change}, token=granted)
    assert moved.status == 200
    plain_token = token_of(allowed)
    tree = allowed.get(f"/repos/{REPO}/git/commits/{base}", token=plain_token)["tree"]["sha"]
    orphan_body = {"message": "Orphan.", "tree": tree, "parents": []}
    orphan = allowed.api("POST", f"/repos/{REPO}/git/commits", orphan_body, token=plain_token).json()["sha"]
    ref = {"ref": "refs/heads/orphan", "sha": orphan}
    # no common history with main: every file of the commit counts, and none is a workflow
    assert allowed.api("POST", f"/repos/{REPO}/git/refs", ref, token=plain_token).status == 201


def test_a_ref_behind_a_workflow_change_of_the_default_branch_needs_the_workflows_permission(
    start_github: Callable[..., Any], seed: Any
) -> None:
    """GitHub compares the new commit's workflow files with the default branch's: once `main` changed one, a ref at a
    commit from before is refused without `workflows` (`403 Resource not accessible by integration`), also when the move
    itself changes no workflow. A file only `main` holds refuses nothing."""
    data = app_seed(seed())
    granted = {"id": 41, "account": "octo-org", "app_id": APP_ID, "repositories": [REPO], "permissions": WORKFLOWS}
    gh = start_github({**data, "installations": [*seed()["installations"], granted]})
    narrow = token_of(gh, {"permissions": {"contents": "write"}})
    wide = token_of(gh, {"permissions": {"contents": "write", "workflows": "write"}})

    def ref(method: str, name: str, sha: str, token: str) -> Any:
        if method == "PATCH":
            return gh.api("PATCH", f"/repos/{REPO}/git/refs/heads/{name}", {"sha": sha}, token=token)
        return gh.api("POST", f"/repos/{REPO}/git/refs", {"ref": f"refs/heads/{name}", "sha": sha}, token=token)

    first = gh.get(f"/repos/{REPO}/git/ref/heads/main", token=wide)["object"]["sha"]
    old = _workflow_commit(gh, wide, first, ".github/workflows/ci.yml")
    assert ref("POST", "before", first, narrow).status == 201
    assert ref("PATCH", "main", old, wide).status == 200
    assert ref("POST", "none", first, narrow).status == 201  # only `main` holds the workflow
    assert ref("POST", "work", old, narrow).status == 201  # the same workflow files as `main`
    tree = [{"path": ".github/workflows/ci.yml", "mode": "100644", "type": "blob", "content": "on: pull_request\n"}]
    base = gh.get(f"/repos/{REPO}/git/commits/{old}", token=wide)["tree"]["sha"]
    made = gh.api("POST", f"/repos/{REPO}/git/trees", {"base_tree": base, "tree": tree}, token=wide).json()["sha"]
    commit = {"message": "CI.", "tree": made, "parents": [old]}
    changed = gh.api("POST", f"/repos/{REPO}/git/commits", commit, token=wide).json()["sha"]
    assert ref("PATCH", "main", changed, wide).status == 200
    plain = _workflow_commit(gh, narrow, old, "docs/ci.yml")
    for refused in (ref("PATCH", "work", plain, narrow), ref("POST", "old", old, narrow)):
        assert (refused.status, refused.json()["message"]) == (403, "Resource not accessible by integration")
    assert ref("PATCH", "work", plain, wide).status == 200
    assert ref("POST", "old", old, wide).status == 201
