# LIST-SIG – contract changes

ADR-027 section 3 (additive).

- `objects.json#/$defs/subscription_meta`: optional `sig`, in every row of `GET /v1/device/subscriptions`: the signature of the stored record, as `record.sig` of `GET /v1/device/subscriptions/{id}`.
  A record deleted and stored again under its ID may have the same version, never the same signature.
- A runner that holds a listed record with the same version, signature and primary mark does not read it, also after a change notice of its owner.
  Before, one changed record made every device read every record of its owner.
- Towards a hub that sends no `sig` a runner reads as before; a runner that does not know the field ignores it.
