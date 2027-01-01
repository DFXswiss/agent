"""The Git mirror: a read-only copy of covered repositories in the local network, asked for commits by their SHA.

GitHub stays the only source. The service keeps bare repositories, fetches them from the upstream and serves Git's
smart HTTP protocol version 2 (`command=fetch` only) against a ticket of the hub. It has no forge, no web interface,
no accounts and no push; no hook or other code of a repository ever runs. A lost data directory is rebuilt by fetching.

- `settings`: the environment `AGENT_GITMIRROR_*`;
- `ticket`: the form of the tickets and their verification;
- `wire`: the request of a fetch, read strictly;
- `git`: every call of the `git` binary, hardened;
- `store`: the bare repositories: a full fetch, a missing commit, the maintenance;
- `schedule`: when a repository is fetched and maintained;
- `apptoken`: the installation token of a GitHub App, in memory only;
- `metrics`: the figures of `GET /metrics`;
- `server`: the two HTTP listeners;
- `service`: all of it put together, started by `python -m agent_gitmirror`.

It uses the standard library, the `git` binary and `cryptography`, and imports no other package of this repository.
"""

__version__ = "0.1.0"
