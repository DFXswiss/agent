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
  Amended by [SUBSCRIPTION-ADDRESS](SUBSCRIPTION-ADDRESS.md) (ADR-1892 section 6c): the client names the row by `address`, the e-mail address sealed for one of the caller's organizations, or the reason there is none, never by the owner's member name; only the description of `owner_id` changes with it.
  Amended by ADR-1892 section 3: for a subscription an organization owns `owner_id` is that organization's ID, not a user's; the condition of two active members holds for a person's subscription only.
  An older hub sends none.
  The former invalid
  fixture `shared-with-owner.json` is valid now (`valid/shared-owner.json`); `invalid/shared-owner-not-uuid.json` keeps
  the field an ID, a user's or an organization's.
