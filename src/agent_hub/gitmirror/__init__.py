"""The hub's side of the Git mirror (ADR-4717): a read-only copy of the covered repositories' Git objects, served by a
service of its own (`agent_gitmirror`) in the local network of the runner devices.

The hub holds no code and reaches no repository for it (KONZEPT E-67). It does two things, both only while
`AGENT_HUB_GIT_MIRROR_ORIGIN` is set (`agent_hub.config.GitMirror`):

- it signs a short ticket for one read, in the answer of a registration every checkout already makes (`grant`,
  `ticket`);
- it tells the service that GitHub reported a change of a covered repository (`signal`).

It is not `agent_hub.ghmirror`, which keeps the state of pull requests.
"""
