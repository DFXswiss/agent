"""Production logs (Loki) for platform sessions through the hub (ADR-775; 03-api.md sections 4.5 and 6.1).

The hub holds the one read login of the platform at the log store (`AGENT_HUB_LOKI_*`, `config.LokiLogin`) and runs
the query of a session's `loki.query` itself (`service`, `client`, `answer`): no runner, VM or session ever holds the
login. The result passes through the hub's memory only; the hub keeps the query's metadata and text (`hub.log_query`)
and the audit row `loki.read`, never a line of the answer. A workgroup's sessions may query only while an admin of its
organization released the workgroup (`release`, `hub.logs_release`).
"""
