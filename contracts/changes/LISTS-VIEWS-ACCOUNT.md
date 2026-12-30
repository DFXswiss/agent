# LISTS-VIEWS-ACCOUNT – the hub orders the lists of an account and of a member's access

The second part of [LISTS-VIEWS](LISTS-VIEWS.md): four more list pages get the order of the hub, by a stored value (KONZEPT E-101).

Additive contract change (ADR-027 section 3) without a feature switch.
A request without the new parameter gets exactly the answer of before.

## Changed

- `api/me-passkeys.request.json` (`GET /v1/me/passkeys`): optional `sort`, by `passkey.created_at`.
- `api/push-subscriptions-list.request.json` (`GET /v1/me/push-subscriptions`): optional `sort`, by `push_subscription.created_at`.
- `api/me-agents-list.request.json` (`GET /v1/me/agents`): optional `sort`, by `agent.created_at`, also with `state`.
- `api/org-access-entries.request.json` (`GET /v1/orgs/{org}/access/{user}/entries`): optional `sort`, by the beginning of the entry: the creation of a passkey or an agent, the start of a session.
- No response gets a new field.

## Meaning

- `sort` is `newest` or `oldest` first; any other value is `400 request_invalid` at `/sort`.
- For the agents and the push subscriptions `sort` asks for the answer with a page, as `limit` does; alone it takes the default limit.
- Without `sort` a list keeps its own order: the passkeys, the agents and, with a parameter, the push subscriptions newest first.
  Of the access of a member the passkeys and agents stand oldest first, the order of their numbers, and the sessions newest first.
- A cursor belongs to its order; with another one it is `400 request_invalid` at `/before`.
  The cursor of the list's own order is the one of before, so a request may name that order in the middle of the list.
  A cursor of the other order also belongs to the `state` of the agents and to the `kind` of the access: with another one it is refused in the same way, because it would skip rows without a word.
  The cursor of the own order names neither, as before.
- `total` is the one of the list: an order changes no number.

## Who sees which field

- Passkeys, push subscriptions and agents: the person reads the own rows alone, with every time the order uses.
- Access of a member: an admin of the organization, who sees the number of every entry.
  `newest` and `oldest` are the order of these places forwards or backwards, so they tell nothing the numbers do not say.
  The hub withholds the times of another member (`restricted`), so there is no order by `last_used_at`, `activated_at` or `expires_at`, neither for that member nor for the own access: the order alone would tell of them.

## Not offered

- The order by a last use: the hub writes it at every use, so the pages of a list would move while they are read, and no index holds it.
- A search: a passkey, a push device and an entry of the access have no text the hub shows, and the label of an agent is sealed.
  The client searches and orders the agents by name over the whole list (KONZEPT E-58, E-101).
- Mailboxes and the workgroups of a mailbox: their names are sealed as well, so the client orders them by name over the whole list, and the hub gets no parameter.

## Compatibility

- An older client works with a newer hub: it never sends `sort`.
- An older hub refuses it with `400 request_invalid`; the web client then reads the list as before and shows no order (LISTS-VIEWS, section "Compatibility").

## Hub

- `agent_hub.events.views` gives the names of the orders and the cursors; `agent_hub.events.totals` reads its list in either order, `agent_hub.orgs.access_entries` turns the places of its lists round.
- No migration for these lists: `agent_user`, `agent_user_live` and the bounded lists of one account are read forwards or backwards.
- Tests: `tests/platform/hub/agents/test_listing.py`, `tests/platform/hub/me/test_me.py`, `tests/platform/hub/push/test_push_routes.py`, `tests/platform/hub/orgs/test_access.py`.

## Fixtures

- The requests of the four lists: `valid/oldest.json`, `invalid/sort-last-use.json`.
