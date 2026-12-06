"""Probe of a GitHub App as company identity for an admin (ADR-681 section 8; `probelib.github_app`).

Never part of `make platform-ci`; run once after the merge, on any machine with network access to GitHub, with a test
App installed on a test repository:

    python scripts/probes/probe_github_app.py --app-id ID --private-key FILE --repo OWNER/NAME \
        --other-repo OWNER/NAME --co-author LOGIN:ID [--client-id ID] [--api URL]

`--private-key` holds the App's private key (PEM, mode 0600; it is never printed, nor the JWT or the installation
token). `--other-repo` names a repository of the installation's account the narrowed token must not reach,
`--co-author` the person named in the `Co-authored-by` trailer (login and numeric ID). The App needs the repository
permissions Contents, Pull requests and Issues (read and write). The result is printed as JSON; exit code 0 when every
request the probe needed succeeded, 1 otherwise, 2 for invalid arguments.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from probelib.github_app import run, senders
from probelib.github_identity import Account


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--app-id", required=True, type=int)
    parser.add_argument("--private-key", required=True, type=Path)
    parser.add_argument("--repo", required=True)
    parser.add_argument("--other-repo", required=True)
    parser.add_argument("--co-author", required=True, help="LOGIN:ID of the person")
    parser.add_argument("--client-id", default=None)
    parser.add_argument("--api", default="https://api.github.com")
    args = parser.parse_args(argv)
    login, _, number = str(args.co_author).partition(":")
    if not login or not number.isdigit():
        parser.error("--co-author must be LOGIN:ID")
    key = args.private_key.read_bytes()
    try:
        report = run(
            senders(args.api),
            args.repo,
            app_id=args.app_id,
            key_pem=key,
            other_repo=args.other_repo,
            co_author=Account(login, int(number)),
            client_id=args.client_id,
        )
    except (RuntimeError, ValueError) as error:
        print(json.dumps({"error": str(error)}))
        return 1
    print(json.dumps(report.json(), indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
