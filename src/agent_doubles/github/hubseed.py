"""The seed of a DEV or STG organization's GitHub double for the hub (ADR-1778 section 5).

A DEV or STG hub holds no real DFX access. Its organization gets an installation of its own on this double instead:
an App with the public key of a key pair the operator generates for that hub (never a real App's key), installed on
an account of synthetic repositories, each with `main` and `develop` and one open pull request. The hub's reader, its
merge executor's token source and every other GitHub path then run the same code as on PRD against the double, with
`AGENT_HUB_GITHUB_API_URL` pointing to it.

    python -m agent_doubles.github.hubseed --public-key app.pub --account synthetic-org \\
        --repo synthetic-org/alpha --repo synthetic-org/beta > seed.json
    python -m agent_doubles.github --seed seed.json --host 127.0.0.1 --port 8790

The repository names are the operator's choice: they are labels of synthetic data on the double, never repositories
on GitHub. A name may match an entry of `core_repos.json` so that the organization's own core list admits it; the
merge path admits it like any other repository of the organization's scope, kept, listed and coordinated
(`merging.requests.PULL`); the data behind it is still synthetic.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Sequence
from typing import Any

APP_ID = 4242
INSTALLATION_ID = 77
SLUG = "hub-fixture"
PERSON = "synthetic-dev"
PERMISSIONS = {
    "metadata": "read",
    "contents": "write",
    "pull_requests": "write",
    "checks": "read",
    "statuses": "read",
    "actions": "read",
    "issues": "read",
}
"""The installation's permissions: the reader's reads and the merge executor's writes (contents and pull requests)."""


def world(
    public_key: str,
    *,
    account: str,
    repos: Sequence[str],
    app_id: int = APP_ID,
    installation_id: int = INSTALLATION_ID,
) -> dict[str, Any]:
    """The seed (format of `agent_doubles.github.repos`) of one installation on synthetic repositories."""
    repositories = []
    for full_name in repos:
        repositories.append(
            {
                "full_name": full_name,
                "private": True,
                "branches": [
                    {"name": "main", "commits": [{"message": "Synthetic start.", "files": {"README.md": "fixture\n"}}]},
                    {"name": "develop", "from": "main", "commits": []},
                    {"name": "feature", "from": "develop", "commits": [{"files": {"src/change.txt": "synthetic\n"}}]},
                ],
                "pulls": [
                    {
                        "title": "01a2ffff - A synthetic change",
                        "head": "feature",
                        "base": "develop",
                        "draft": False,
                        "user": PERSON,
                    }
                ],
            }
        )
    return {
        "users": [{"login": PERSON, "id": 9001, "name": "Synthetic Dev", "email": None, "tokens": []}],
        "repositories": repositories,
        "apps": [
            {
                "id": app_id,
                "slug": SLUG,
                "name": "Hub fixture",
                "owner": account,
                "owner_type": "Organization",
                "bot_id": app_id + 1,
                "public_key": public_key,
                "permissions": {key: level for key, level in PERMISSIONS.items() if key != "metadata"},
            }
        ],
        "installations": [
            {
                "id": installation_id,
                "app_id": app_id,
                "account": account,
                "account_type": "Organization",
                "repositories": list(repos),
                "permissions": {key: level for key, level in PERMISSIONS.items() if key != "metadata"},
            }
        ],
    }


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m agent_doubles.github.hubseed", description=__doc__.split("\n")[0])
    parser.add_argument("--public-key", required=True, help="PEM file of the App key's public key")
    parser.add_argument("--account", required=True, help="the synthetic organization account on the double")
    parser.add_argument("--repo", action="append", required=True, help="owner/name of a synthetic repository")
    parser.add_argument("--app-id", type=int, default=APP_ID)
    parser.add_argument("--installation-id", type=int, default=INSTALLATION_ID)
    args = parser.parse_args(argv)
    with open(args.public_key, encoding="ascii") as handle:
        public = handle.read()
    seed = world(
        public, account=args.account, repos=args.repo, app_id=args.app_id, installation_id=args.installation_id
    )
    json.dump(seed, sys.stdout, indent=1, sort_keys=True)
    sys.stdout.write("\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
