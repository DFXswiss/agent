"""A certified platform device serves every organization with platform access (ADR-471, rule E-50).

- `store`: which organizations a platform device may still join (`joinable`) and the join itself (`join`): the
  device's own signed `device_assign_org` (`agent_hub.log.verify.platform_join`) through the normal append
  (`agent_hub.orgs.append.append_batch`), without wraps - the keys reach the device by catch-up (04-crypto.md
  section 5.11) from every holder of the organization;
- `device_state`: the field `platform_join` of `GET /v1/device/state` (the organizations the device may join, with the
  head its entry must extend);
- `routes`: `POST /v1/device/platform-join`;
- `sql`: the hub's condition "joined the organization by itself", the `self_joined` of the verifiers.
"""
