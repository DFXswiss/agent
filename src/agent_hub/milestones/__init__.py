"""Milestones (ADR-1049): a dated goal of an organization, optionally of one workgroup, decided by pull requests and
checklist items, with its tasks and a responsible person.

- `state`: the one function that computes the state of a milestone (`evaluate`) and its due time (`due_at`);
- `service`: the reads and writes of the hub API, the evaluation and the transitions with their notifications;
- `routes`: the hub API (`/v1/orgs/{org}/milestones…`, feature `milestones`);
- `jobs`: `milestones.evaluate`, every 60 seconds, idle while the feature is off;
- `operations`: the work of the session operations `milestone.*` when the hub accepts their registration.
"""
