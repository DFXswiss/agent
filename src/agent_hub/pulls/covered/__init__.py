"""The pull requests of every repository of a GitHub owner whose webhook posts to the hub (ADR-4518).

The core repositories keep their list, tables and reader (ADR-1137). Every other repository of an owner with an active
owner webhook (`hub.github_hook`) is covered here, in tables of its own that only the display reads:

- `repos`: which repositories are covered, and why one cannot be read (`hub.covered_repo`, job `pulls.covered_repos`);
- `store`: the state of their pull requests (`hub.covered_pull`), its facts in the order of `agent_hub.pulls.shown`;
- `delivery`: what a stored webhook delivery says of them, handed on by `agent_hub.webhooks.relay`;
- `reader`: the reads of GitHub, in lanes and within the budget of each installation (job `pulls.covered_read`);
- `created`: the pull requests the platform created, kept in every repository, also in one of an owner without a webhook
  (ADR-4675, job `pulls.covered_created`).

No merge, Ready, review, record, release or CI start takes anything from here.
"""
