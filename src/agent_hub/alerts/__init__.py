"""The platform's alert rules, evaluated and shown by the hub (ADR-4754).

The rules are those `deploy/monitoring/alerting/` provisions for the operator's monitoring, which alone delivers an
alert: this area evaluates them again in the background (`agent_hub.alerts.jobs`), stores one state per rule and per
series that is not in order (`hub.alert_state`) and answers them to platform admins (`agent_hub.alerts.routes`). It
sends nothing.
"""
