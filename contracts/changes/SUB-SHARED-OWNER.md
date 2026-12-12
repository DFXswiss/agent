# SUB-SHARED-OWNER – contract changes

ADR-027 section 3 (additive).
ADR-754: a subscription another member releases for an organization names its owner to
the other active members of that organization; the operator's pool stays without owner.

## API
- `GET /v1/me/subscriptions` (`api/subscriptions-list.response.json`): `objects.json#/$defs/shared_subscription_row`
  gets the optional `owner_id` - the owner's user ID when `via.orgs` names an organization (the caller and the owner
  are both active members of it), null when only the operator's pool makes the subscription usable.
  The client shows
  the owner's member name of that organization; the hub sends no name.
  An older hub sends none.
  The former invalid
  fixture `shared-with-owner.json` is valid now (`valid/shared-owner.json`); `invalid/shared-owner-not-uuid.json` keeps
  the field a user ID.
