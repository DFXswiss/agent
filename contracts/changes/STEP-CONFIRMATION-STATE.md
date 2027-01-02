# STEP-CONFIRMATION-STATE: the state of one step confirmation (ADR-1750 gap G1)

- New route behind the feature `step_confirmation`: `GET /v1/me/step-confirmations/{confirmation_id}` (`me-step-confirmation.{request,response}.json`), for the person's browser session and every agent of the user, like the list.
- The list names only the open confirmations, so whoever waits for a decision could not tell a confirmed one from a declined or an expired one once it left the list.
- The answer is `{confirmation_id, state, expires_at}` and names nothing of the request.
- `state` is by the hub's clock the first that holds: `used` (it admitted its one request), `expired` (its time is over, whatever the person decided), `confirmed` or `declined` (the person's decision), `open`.
- Another user's confirmation and an unknown one are `404 not_found`.
- New audit action `read.me.step_confirmation`: the read of one confirmation, with an empty detail.
- No existing route, field or error changes.
