"""The one time bound of a pull-request link that arrives late (spec 16 section 18.6), shared by the CI controller and
the runner's registration of pull-request links without an import between them: this module imports nothing."""

from __future__ import annotations

LINK_WAIT_S = 1800.0
"""How long a link may come late. The creating device registers its hub link within seconds, after a hub outage with
a backoff of 5 s doubling (`contexts.checkpoint.retry_delay`), which reaches a registration after an outage of up to
about 20 minutes within this bound. The controller asks again for a missing owner on every poll for this long after a
pull request was opened (`ci.controller`); the runner registers an adopted pull request no earlier than this long after
its operation, so a late creator's link reaches the hub first (`contexts.store.ADOPTED_WAIT_S`)."""
