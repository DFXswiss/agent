"""The REST surface of the GitHub App "DFX Agent" as GitHub answers it (standard library only).

`CiGitHub.handle(method, path, headers, query="", body=b"")` answers `(status, headers, body)`:

- `POST /app/installations/{id}/access_tokens`: needs `Authorization: Bearer <app JWT>` - three base64url parts, header
  `{"alg": "RS256"}`, claims `iss` = the app's client ID, `exp - iat` at most 600 s (GitHub's limit). The signature
  is not checked here (the controller's tests verify it with the public key); an unknown installation is `404`, a bad
  JWT `401 A JSON web token could not be decoded`. Answers `201 {token, expires_at, permissions}` with the
  installation's permissions.
- `GET /app`: the same app JWT (`401` otherwise); answers `200 {id, slug, client_id}` with `slug`.
- The repository routes need an installation token of an installation that holds the repository (`404` otherwise)
  and the permission (`403 Resource not accessible by integration` otherwise):
  - `GET /repos/{owner}/{repo}/pulls` (`pull_requests: read`): the open pull requests (`pulls`), as given;
  - `GET /repos/{owner}/{repo}/pulls/{number}/files` (`pull_requests: read`): the files of `pull_files`, as given (one
    page; HOT-54);
  - `GET /repos/{owner}/{repo}/issues/{number}/comments` (`pull_requests: read`, as GitHub grants it for a pull
    request): the comments of `comments`, as given (one page; spec 16 section 18.6);
  - `GET /repos/{owner}/{repo}/pulls/{number}` (`pull_requests: read`) and `GET /repos/{owner}/{repo}/commits/{sha}`
    (`contents: read`): one pull request of `pull_details` and the committer date of `commits`, else `404` - what the
    A38 guard's check reads besides the files and `REVIEW.md` (spec 16 section 18.6);
  - `GET /repos/{owner}/{repo}/contents/{path}?ref=<sha or branch>` (`contents: read`): a file of `files`
    base64-encoded, else the listing of a directory of `directories` (`[{name, path, type: "file"}]`), else `404`;
  - `GET /repos/{owner}/{repo}/git/blobs/{sha}` (`contents: read`): a blob of `blobs` base64-encoded, else `404`
    (ADR-504 section 6);
  - `GET /repos/{owner}/{repo}/tarball/{sha}` (`contents: read`): `302` to `<origin>/codeload/{owner}/{repo}/
    legacy.tar.gz/{sha}`, which answers the archive of `archives` without any credential (a request that carries
    one is `400`);
  - `POST /repos/{owner}/{repo}/statuses/{sha}` (`statuses: write`): the status is kept in `statuses`, `201`;
  - `POST /repos/{owner}/{repo}/check-runs` (`checks: write`, ADR-871 section 10): a new check run of `name` and
    `head_sha` kept in `check_runs` by its new ID, `201` with `{id}`; `422` without `name` or `head_sha`;
  - `PATCH /repos/{owner}/{repo}/check-runs/{id}` (`checks: write`): the fields of the body replace those of the run,
    `200`; `404` for an ID it does not keep; `422` for a completed run asked back to `queued` or `in_progress`, as
    GitHub refuses it;
  - `GET /repos/{owner}/{repo}/commits/{sha}/check-runs` (`checks: read`): the check runs of the commit, newest first,
    all of them or those of `check_name` (one page; every run, as with `filter=all`), each with its `id` and the app;
  - `GET /repos/{owner}/{repo}/commits/{sha}/statuses` (`statuses: read`): the statuses of the commit, newest first,
    created by the app's bot (one page);
  - `GET /repos/{owner}/{repo}/compare/{base}...{head}` (`contents: read`) of two branches of `branches`: `status`,
    `ahead_by` (the commits of the head the base lacks) and `behind_by`; `404` when a branch does not exist;
  - `POST /repos/{owner}/{repo}/pulls` (`pull_requests: write`) with `title`, `head`, `base` and `body`: the pull
    request from the repository's own branch is added to `pulls` (head label `<owner>:<head>`, both repository IDs
    `repo_id`, the app's bot as `user`) and answered `201`. As GitHub does, `422 Validation Failed` when a branch does
    not exist, when an open pull request of the same head label and base exists ("A pull request already exists for
    <owner>:<head>.") or when the head has no commit the base lacks ("No commits between <base> and <head>").

`faults` lists one-shot answers by route key (`token`, `pulls`, `comments`, `pull`, `commits`, `contents`, `blobs`,
`tarball`, `statuses`, `check_runs`, `check_run`, `commit_runs`, `commit_statuses`, `compare`, `open`, or a path):
`(status, body)` returned once instead of the normal answer (e.g. `(500, {...})`, `(200, "not json")`). Every request
is journaled as `(method, path)`.
"""

from __future__ import annotations

import base64
import json
import re
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import parse_qs

Answer = tuple[int, dict[str, str], bytes]
TOKEN = re.compile(r"/app/installations/(\d+)/access_tokens")
REPO = r"/repos/([^/]+/[^/]+)"
PULLS = re.compile(REPO + r"/pulls")
PULL_FILES = re.compile(REPO + r"/pulls/(\d+)/files")
COMMENTS = re.compile(REPO + r"/issues/(\d+)/comments")
PULL = re.compile(REPO + r"/pulls/(\d+)")
COMMITS = re.compile(REPO + r"/commits/([0-9a-f]{40}|[0-9a-f]{64})")
CONTENTS = re.compile(REPO + r"/contents/(.+)")
TARBALL = re.compile(REPO + r"/tarball/([0-9a-f]{40}|[0-9a-f]{64})")
BLOBS = re.compile(REPO + r"/git/blobs/([0-9a-f]{40}|[0-9a-f]{64})")
STATUSES = re.compile(REPO + r"/statuses/([0-9a-f]{40}|[0-9a-f]{64})")
CHECK_RUNS = re.compile(REPO + r"/check-runs")
CHECK_RUN = re.compile(REPO + r"/check-runs/(\d+)")
COMMIT_RUNS = re.compile(REPO + r"/commits/([0-9a-f]{40}|[0-9a-f]{64})/check-runs")
COMMIT_STATUSES = re.compile(REPO + r"/commits/([0-9a-f]{40}|[0-9a-f]{64})/statuses")
COMPARE = re.compile(REPO + r"/compare/(.+?)\.\.\.(.+)")
BOT = {"login": "agent-ci[bot]", "id": 9000, "type": "Bot"}
CODELOAD = re.compile(r"/codeload/([^/]+/[^/]+)/legacy\.tar\.gz/([0-9a-f]{40}|[0-9a-f]{64})")
NOT_ACCESSIBLE = {"message": "Resource not accessible by integration"}
NOT_FOUND = {"message": "Not Found"}
LEVELS = {"read": 1, "write": 2}


PAGE = 100
"""Pull requests of one page (`GET .../pulls` of `pulls` has one; the GraphQL query pages by it)."""


def _part(value: object, name: str) -> Any:
    return value.get(name) if isinstance(value, dict) else None


def _node(item: dict[str, Any]) -> dict[str, Any]:
    """A stored pull request object as GitHub's GraphQL node of the query `CiOpenPulls`."""
    head, base, labels = item.get("head"), item.get("base"), item.get("labels")
    head_repo, ident = _part(head, "repo"), item.get("id")
    return {
        "number": item.get("number"),
        "fullDatabaseId": str(ident) if type(ident) is int else None,  # GraphQL's BigInt is a decimal text
        "title": item.get("title"),
        "isDraft": item.get("draft") is True,
        "createdAt": item.get("created_at"),
        "headRefName": _part(head, "ref"),
        "headRefOid": _part(head, "sha"),
        "baseRefName": _part(base, "ref"),
        "headRepository": {"databaseId": _part(head_repo, "id")} if isinstance(head_repo, dict) else None,
        "labels": {
            "pageInfo": {"hasNextPage": False},
            "nodes": [{"name": label.get("name")} for label in labels if isinstance(label, dict)]
            if isinstance(labels, list)
            else [],
        },
    }


CONVERSION = re.compile(r"/app-manifests/([A-Za-z0-9_-]+)/conversions")
ORG = re.compile(r"/orgs/([A-Za-z0-9-]+)")


@dataclass
class Installation:
    repos: set[str]
    permissions: dict[str, str]
    account: str = ""


@dataclass
class CiGitHub:
    client_id: str
    installations: dict[int, Installation] = field(default_factory=dict)
    orgs: dict[str, int] = field(default_factory=dict)
    """`organisation login (lower case) -> ID`."""
    pem: str = ""
    """The private key the manifest conversion hands out (a test key)."""
    codes: dict[str, dict[str, Any]] = field(default_factory=dict)
    """One-time codes of created apps -> the app (`create_app`)."""
    app: dict[str, Any] | None = None
    slug: str = "agent-ci"
    """The app's slug (`GET /app`; `create_app` sets it)."""
    slugs: dict[str, str] = field(default_factory=dict)
    """The slug GitHub gives an app of this name (GitHub chooses it; without an entry: the name in lower case with
    hyphens)."""
    origin: str = "https://api.github.test"
    """The double's own origin (API and codeload)."""
    pulls: dict[str, list[Any]] = field(default_factory=dict)
    """`repo (lower case) -> [pull request objects]` (the open ones)."""
    files: dict[tuple[str, str, str], bytes] = field(default_factory=dict)
    """`(repo, sha, path) -> content`."""
    directories: dict[tuple[str, str, str], list[str]] = field(default_factory=dict)
    """`(repo, ref, path) -> file names` of a directory."""
    pull_files: dict[tuple[str, int], list[Any]] = field(default_factory=dict)
    """`(repo, number) -> [file objects]` of `GET .../pulls/{number}/files`."""
    comments: dict[tuple[str, int], list[Any]] = field(default_factory=dict)
    """`(repo, number) -> [issue comment objects]` of `GET .../issues/{number}/comments` (spec 16 section 18.6)."""
    pull_details: dict[tuple[str, int], Any] = field(default_factory=dict)
    """`(repo, number) -> pull request object` of `GET .../pulls/{number}` (the A38 guard's read)."""
    commits: dict[tuple[str, str], str] = field(default_factory=dict)
    """`(repo, sha) -> committer date` of `GET .../commits/{sha}` (the A38 guard's read)."""
    archives: dict[tuple[str, str], bytes] = field(default_factory=dict)
    """`(repo, sha) -> tar.gz`."""
    blobs: dict[tuple[str, str], bytes] = field(default_factory=dict)
    """`(repo, blob sha) -> content` of `GET .../git/blobs/{sha}`."""
    statuses: list[tuple[str, str, dict[str, Any]]] = field(default_factory=list)
    """`(repo, sha, body)` of every status posted, in order."""
    check_runs: dict[int, dict[str, Any]] = field(default_factory=dict)
    """`id -> check run` (its body's fields and `repo`) of every check run created, updated in place."""
    run_writes: list[tuple[str, int, dict[str, Any]]] = field(default_factory=list)
    """`(method, id, body)` of every write of a check run, in order."""
    last_run: int = 0
    """The ID of the newest check run: IDs only rise and none is given twice, also after a run is gone."""
    branches: dict[tuple[str, str], list[str]] = field(default_factory=dict)
    """`(repo, branch) -> commit SHAs, oldest first` (compare and the pull requests the app opens)."""
    repo_id: int = 501
    """GitHub's numeric ID of every repository of the double (head and base of a pull request the app opens)."""
    next_number: int = 100
    """The number of the next pull request the app opens."""
    expires_at: str = "2026-11-27T12:00:00Z"
    faults: dict[str, list[tuple[int, Any]]] = field(default_factory=dict)
    graphql: bool = True
    """Whether `POST /graphql` answers the query of the open pull requests (`_graphql`; False: `UNSUPPORTED`, so the
    controller reads REST's pages)."""
    journal: list[tuple[str, str]] = field(default_factory=list)
    tokens: dict[str, int] = field(default_factory=dict)

    @staticmethod
    def _json(status: int, body: Any) -> Answer:
        data = body.encode() if isinstance(body, str) else json.dumps(body).encode()
        return status, {"content-type": "application/json"}, data

    def _fault(self, key: str) -> Answer | None:
        queued = self.faults.get(key)
        return self._json(*queued.pop(0)) if queued else None

    def _claims(self, authorization: str) -> dict[str, Any] | None:
        token = authorization.removeprefix("Bearer ")
        parts = token.split(".")
        if len(parts) != 3:
            return None
        try:
            header, claims = (json.loads(base64.urlsafe_b64decode(part + "=" * (-len(part) % 4))) for part in parts[:2])
        except ValueError:
            return None
        if not isinstance(header, dict) or header.get("alg") != "RS256" or not isinstance(claims, dict):
            return None
        iat, exp = claims.get("iat"), claims.get("exp")
        if not isinstance(iat, int) or not isinstance(exp, int) or not 0 < exp - iat <= 600:
            return None
        return claims

    def _installation(self, headers: dict[str, str], repo: str, permission: str, level: str = "read") -> Answer | None:
        """None when the token holds `permission` at `level` for `repo`, else GitHub's refusal."""
        found = self.tokens.get(headers.get("authorization", "").removeprefix("Bearer "))
        if found is None:
            return self._json(401, {"message": "Bad credentials"})
        installation = self.installations[found]
        if repo.lower() not in installation.repos:
            return self._json(404, NOT_FOUND)
        if LEVELS.get(installation.permissions.get(permission, ""), 0) < LEVELS[level]:
            return self._json(403, NOT_ACCESSIBLE)
        return None

    # -- the app-manifest flow (the web side is `agent_doubles.ci.web`) ----------------------------------------------

    def create_app(self, owner: str, manifest: dict[str, Any]) -> str:
        """GitHub creates the app of `manifest` in `owner` and hands out a one-time code."""
        code = f"code{len(self.codes) + 1:04d}x"
        name = str(manifest["name"])
        slug = self.slugs.get(name, name.lower().replace(" ", "-"))
        self.slug = slug
        self.app = {"id": 4242, "slug": slug, "client_id": "Iv23-created", "owner": owner, "manifest": manifest}
        self.codes[code] = self.app
        return code

    def install(self, org_id: int) -> int:
        """The app is installed in the organisation with this ID."""
        assert self.app is not None
        login = next(name for name, ident in self.orgs.items() if ident == org_id)
        ident = 7000 + len(self.installations)
        self.installations[ident] = Installation(set(), dict(self.app["manifest"]["default_permissions"]), login)
        return ident

    def _app_routes(  # noqa: PLR0911 - one return per answer
        self, method: str, path: str, lowered: dict[str, str]
    ) -> Answer | None:
        if method == "POST" and (match := CONVERSION.fullmatch(path)):
            if "authorization" in lowered:
                return self._json(400, {"message": "the conversion takes no credential"})
            app = self.codes.pop(match.group(1), None)
            if app is None:
                return self._json(404, NOT_FOUND)
            self.client_id = app["client_id"]
            return self._json(
                201,
                {
                    "id": app["id"],
                    "slug": app["slug"],
                    "client_id": app["client_id"],
                    "pem": self.pem,
                    "client_secret": "not-kept",
                    "webhook_secret": None,
                    "owner": {"login": app["owner"]},
                },
            )
        if method == "GET" and (match := ORG.fullmatch(path)):
            ident = self.orgs.get(match.group(1).lower())
            return self._json(404, NOT_FOUND) if ident is None else self._json(200, {"id": ident})
        if method == "GET" and path in ("/app", "/app/installations"):
            claims = self._claims(lowered.get("authorization", ""))
            if claims is None or claims.get("iss") != self.client_id:
                return self._json(401, {"message": "A JSON web token could not be decoded"})
            if path == "/app":
                return self._json(200, {"id": 4242, "slug": self.slug, "client_id": self.client_id})
            return self._json(
                200, [{"id": ident, "account": {"login": item.account}} for ident, item in self.installations.items()]
            )
        return None

    def _token(self, number: int, lowered: dict[str, str]) -> Answer:
        fault = self._fault("token")
        if fault is not None:
            return fault
        installation = self.installations.get(number)
        if installation is None:
            return self._json(404, NOT_FOUND)
        claims = self._claims(lowered.get("authorization", ""))
        if claims is None or claims.get("iss") != self.client_id:
            return self._json(401, {"message": "A JSON web token could not be decoded"})
        token = f"ghs_double{len(self.tokens) + 1:04d}"
        self.tokens[token] = number
        return self._json(201, {"token": token, "expires_at": self.expires_at, "permissions": installation.permissions})

    def _repo_route(  # noqa: PLR0911, PLR0912 - one return per route and answer
        self, method: str, path: str, lowered: dict[str, str], query: str, body: bytes
    ) -> Answer | None:
        routes: list[tuple[str, re.Pattern[str], str, str, str]] = [
            ("GET", PULLS, "pulls", "pull_requests", "read"),
            ("GET", PULL_FILES, "files", "pull_requests", "read"),
            ("GET", COMMENTS, "comments", "pull_requests", "read"),
            ("GET", PULL, "pull", "pull_requests", "read"),
            ("GET", COMMITS, "commits", "contents", "read"),
            ("GET", CONTENTS, "contents", "contents", "read"),
            ("GET", BLOBS, "blobs", "contents", "read"),
            ("GET", TARBALL, "tarball", "contents", "read"),
            ("POST", STATUSES, "statuses", "statuses", "write"),
            ("POST", CHECK_RUNS, "check_runs", "checks", "write"),
            ("PATCH", CHECK_RUN, "check_run", "checks", "write"),
            ("GET", COMMIT_RUNS, "commit_runs", "checks", "read"),
            ("GET", COMMIT_STATUSES, "commit_statuses", "statuses", "read"),
            ("GET", COMPARE, "compare", "contents", "read"),
            ("POST", PULLS, "open", "pull_requests", "write"),
        ]
        for verb, pattern, key, permission, level in routes:
            match = pattern.fullmatch(path)
            if method != verb or match is None:
                continue
            repo = match.group(1).lower()
            refused = self._installation(lowered, repo, permission, level)
            if refused is not None:
                return refused
            fault = self._fault(key)
            if fault is not None:
                return fault
            if key == "pulls":
                return self._json(200, self.pulls.get(repo, []))
            if key == "files":
                return self._json(200, self.pull_files.get((repo, int(match.group(2))), []))
            if key == "comments":
                return self._json(200, self.comments.get((repo, int(match.group(2))), []))
            if key == "pull":
                found = self.pull_details.get((repo, int(match.group(2))))
                return self._json(404, NOT_FOUND) if found is None else self._json(200, found)
            if key == "commits":
                date = self.commits.get((repo, match.group(2)))
                if date is None:
                    return self._json(404, NOT_FOUND)
                return self._json(200, {"sha": match.group(2), "commit": {"committer": {"date": date}}})
            if key == "contents":
                ref = parse_qs(query).get("ref", [""])[0]
                content = self.files.get((repo, ref, match.group(2)))
                if content is None:
                    names = self.directories.get((repo, ref, match.group(2)))
                    if names is None:
                        return self._json(404, NOT_FOUND)
                    listing = [{"name": name, "path": f"{match.group(2)}/{name}", "type": "file"} for name in names]
                    return self._json(200, listing)
                encoded = base64.b64encode(content).decode()
                return self._json(200, {"type": "file", "encoding": "base64", "content": encoded})
            if key == "blobs":
                blob = self.blobs.get((repo, match.group(2)))
                if blob is None:
                    return self._json(404, NOT_FOUND)
                return self._json(200, {"encoding": "base64", "content": base64.b64encode(blob).decode()})
            if key == "tarball":
                if (repo, match.group(2)) not in self.archives:
                    return self._json(404, NOT_FOUND)
                location = f"{self.origin}/codeload/{repo}/legacy.tar.gz/{match.group(2)}"
                return 302, {"location": location}, b""
            if key == "commit_runs":
                return self._json(200, self._commit_runs(repo, match.group(2), parse_qs(query)))
            if key == "commit_statuses":
                bot = {**BOT, "login": f"{self.slug}[bot]"}
                posted = [item for where, sha, item in self.statuses if (where, sha) == (repo, match.group(2))]
                return self._json(200, [{**item, "creator": bot} for item in reversed(posted)])
            if key == "compare":
                return self._compare(repo, match.group(2), match.group(3))
            if key == "open":
                return self._open(repo, body)
            if key in ("check_runs", "check_run"):
                return self._check_run(repo, key, match, json.loads(body))
            self.statuses.append((repo, match.group(2), json.loads(body)))
            return self._json(201, {"state": json.loads(body).get("state")})
        return None

    def _commit_runs(self, repo: str, sha: str, query: dict[str, list[str]]) -> dict[str, Any]:
        """`GET .../commits/{sha}/check-runs` (module docstring)."""
        name = query.get("check_name", [None])[0]
        found = [
            {"app": {"slug": self.slug}, **run, "id": number}
            for number, run in sorted(self.check_runs.items(), reverse=True)
            if (run["repo"], run["head_sha"]) == (repo, sha) and name in (None, run["name"])
        ]
        return {"total_count": len(found), "check_runs": found}

    def _check_run(self, repo: str, key: str, match: re.Match[str], data: dict[str, Any]) -> Answer:
        """`POST .../check-runs` and `PATCH .../check-runs/{id}` (module docstring)."""
        if key == "check_runs":
            if not isinstance(data.get("name"), str) or not isinstance(data.get("head_sha"), str):
                return self._json(422, {"message": "Invalid request."})
            number = self.last_run = max(self.last_run, *self.check_runs, 0) + 1
            self.check_runs[number] = {**data, "repo": repo}
            self.run_writes.append(("POST", number, data))
            return self._json(201, {"id": number})
        number = int(match.group(2))
        found = self.check_runs.get(number)
        if found is None or found["repo"] != repo:
            return self._json(404, NOT_FOUND)
        if found.get("status") == "completed" and data.get("status") not in (None, "completed"):
            # GitHub does not move a completed check run back to queued or in progress
            return self._json(422, {"message": "Invalid request."})
        found.update(data)
        self.run_writes.append(("PATCH", number, data))
        return self._json(200, {"id": number})

    def _compare(self, repo: str, base: str, head: str) -> Answer:
        """`GET .../compare/{base}...{head}` of two branches (module docstring)."""
        base_commits, head_commits = self.branches.get((repo, base)), self.branches.get((repo, head))
        if base_commits is None or head_commits is None:
            return self._json(404, NOT_FOUND)
        ahead = [sha for sha in head_commits if sha not in base_commits]
        behind = [sha for sha in base_commits if sha not in head_commits]
        status = {(False, False): "identical", (True, False): "ahead", (False, True): "behind"}.get(
            (bool(ahead), bool(behind)), "diverged"
        )
        return self._json(200, {"status": status, "ahead_by": len(ahead), "behind_by": len(behind), "commits": []})

    @staticmethod
    def _invalid(**error: str) -> Answer:
        return CiGitHub._json(422, {"message": "Validation Failed", "errors": [{"resource": "PullRequest", **error}]})

    def _open(self, repo: str, body: bytes) -> Answer:
        """`POST .../pulls` from a branch of the repository itself (module docstring)."""
        data = json.loads(body) if body else None
        if not isinstance(data, dict) or not all(isinstance(data.get(key), str) for key in ("title", "head", "base")):
            return self._invalid(code="missing_field")
        head, base = str(data["head"]), str(data["base"])
        head_commits, base_commits = self.branches.get((repo, head)), self.branches.get((repo, base))
        if not head_commits:
            return self._invalid(field="head", code="invalid")
        if base_commits is None:
            return self._invalid(field="base", code="invalid")
        owner = repo.split("/", maxsplit=1)[0]
        label = f"{owner}:{head}"
        for item in self.pulls.get(repo, []):
            parts = (item.get("head"), item.get("base")) if isinstance(item, dict) else (None, None)
            if (
                isinstance(parts[0], dict)
                and isinstance(parts[1], dict)
                and str(parts[0].get("label", "")).lower() == label
                and parts[1].get("ref") == base
            ):
                return self._invalid(code="custom", message=f"A pull request already exists for {label}.")
        if all(sha in base_commits for sha in head_commits):
            return self._invalid(code="custom", message=f"No commits between {base} and {head}")
        number, self.next_number = self.next_number, self.next_number + 1
        item = {
            "number": number,
            "state": "open",
            "draft": data.get("draft") is True,  # GitHub opens a pull request without `draft: true` as ready
            "title": data["title"],
            "body": data.get("body"),
            "user": dict(BOT),
            "head": {"sha": head_commits[-1], "ref": head, "label": label, "repo": {"id": self.repo_id}},
            "base": {"ref": base, "label": f"{owner}:{base}", "repo": {"id": self.repo_id}},
        }
        self.pulls.setdefault(repo, []).append(item)
        return self._json(201, item)

    def _graphql(self, headers: dict[str, str], body: bytes) -> Answer:
        """`POST /graphql` (`graphql`): the query `CiOpenPulls` of the open pull requests of a repository
        (`agent_runner.ci.github.open_pulls_query`), one page of `PAGE` by the cursor (the index of the next one), each
        stored pull request object as GitHub's node of it; any other query, `graphql` False or a fault queued for
        `pulls` (the controller then reads REST's list, which answers the fault) is `UNSUPPORTED`. The
        token needs `pull_requests: read` on the repository (`NOT_FOUND` or `FORBIDDEN` otherwise, as GitHub answers
        GraphQL with `200`)."""
        try:
            request = json.loads(body)
        except ValueError:
            return self._json(400, {"message": "Problems parsing JSON"})
        query = request.get("query") if isinstance(request, dict) else None
        variables = request.get("variables") if isinstance(request, dict) else None
        unsupported = not self.graphql or self.faults.get("pulls")  # a fault of the list is REST's: read it there
        if unsupported or not isinstance(query, str) or not query.startswith("query CiOpenPulls("):
            return self._json(200, {"errors": [{"type": "UNSUPPORTED", "message": "not answered by the double"}]})
        assert isinstance(variables, dict)
        repo = f"{variables['owner']}/{variables['name']}".lower()
        refused = self._installation(headers, repo, "pull_requests")
        if refused is not None:
            kind = "FORBIDDEN" if refused[0] == 403 else "NOT_FOUND"
            return self._json(200, {"data": {"repository": None}, "errors": [{"type": kind, "message": "refused"}]})
        listed = [item for item in self.pulls.get(repo, []) if isinstance(item, dict)]
        after = variables.get("after")
        start = int(after) if isinstance(after, str) else 0
        more = start + PAGE < len(listed)
        nodes = [_node(item) for item in listed[start : start + PAGE]]
        info = {"hasNextPage": more, "endCursor": str(start + PAGE) if more else None}
        found = {"databaseId": self.repo_id, "pullRequests": {"pageInfo": info, "nodes": nodes}}
        return self._json(200, {"data": {"repository": found}})

    def handle(  # noqa: PLR0911 - one return per route and answer
        self, method: str, path: str, headers: dict[str, str], query: str = "", body: bytes = b""
    ) -> Answer:
        self.journal.append((method, path))
        lowered = {key.lower(): value for key, value in headers.items()}
        fault = self._fault(path)
        if fault is not None:
            return fault
        answer = self._app_routes(method, path, lowered)
        if answer is not None:
            return answer
        if method == "POST" and (match := TOKEN.fullmatch(path)):
            return self._token(int(match.group(1)), lowered)
        if method == "POST" and path == "/graphql":
            return self._graphql(lowered, body)
        if method == "GET" and (match := CODELOAD.fullmatch(path)):
            if "authorization" in lowered:
                return self._json(400, {"message": "codeload takes no credential"})
            archive = self.archives.get((match.group(1).lower(), match.group(2)))
            if archive is None:
                return self._json(404, NOT_FOUND)
            return 200, {"content-type": "application/x-gzip"}, archive
        answer = self._repo_route(method, path, lowered, query, body)
        return answer if answer is not None else self._json(404, NOT_FOUND)
