# ADR-4749 – the live channel names a moved read position of the community

- `ws/sse/objects.json`, `data_community`: `change` gains the value `read`.
  The hub sends `community {change: "read", seq}` to the person whose read position moved, `seq` being the newest message.
  It does so after `PUT /v1/community/read` of the person and of an agent of the person with full access, when the position moved.
  A move by the agent of a session moves its own position alone and sends nothing.
- Fixture: `fixtures/ws/sse/community/valid/read.json`.

Rollout: in any order.
A web client of before ignores the unknown value and shows the position after its next read of `GET /v1/community`, as it did.
No request and no answer changes its form.
