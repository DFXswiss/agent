# ADR-1104: Referral credit – 10 % of a referred customer's purchased VM charges, as platform credit, without a time limit

Status: Accepted (2026-12-14; decision of the owner).
Behind the feature switch `referral` (ADR-906 §11), on in `dev` and `local`, off in `stg` and `prd`.
Supersedes nothing; builds on ADR-062 (prepaid credit and usage billing), ADR-026 (private organizations from a platform invitation) and ADR-005 (platform invitations).

- [KONZEPT](../KONZEPT.md): [E-84](../KONZEPT.md#e-84), [E-14](../KONZEPT.md#e-14), [E-16](../KONZEPT.md#e-16), [E-17](../KONZEPT.md#e-17), [E-58](../KONZEPT.md#e-58), [E-66](../KONZEPT.md#e-66), [E-77](../KONZEPT.md#e-77)
- Deviates from DESIGN.md: no
- Summary: Whoever brought a customer to the platform receives 10 % of the part of every VM charge of that customer that purchased credit paid, as platform credit, without a time limit.
  The hub keeps per organization the purchased and the other credit in a fixed order, records the split of every settled charge once and books the referral credit in the same settle, once per source charge.
  Token charges, operator credit and referral credit earn nothing; nothing is credited while the switch is off, while billing is inactive or for charges before the relation.

(Numbered after its pull request, `adr/README.md`.)

## Context

The owner decided on 2026-12-14: „wir zahlen 10% Refferal“ and „10% auf jeden umsatz, unbefristet, als guthaben“.
Credit is the prepaid credit of rule E-14: it arises bought or handed out by the operator, and there is no payment path in the interface.
Until this change the hub knew only the kinds `start`, `grant`, `set` and `manual` of a credit entry, so it could not tell credit that was bought from credit that was handed out.

What exists and is built on:

- Existing: the prepaid credit of an organization: `hub.credit_account`, the history `hub.credit_entry` with its CHF equivalent and the audit row `credit.changed`, the charges `hub.charge` and the settle of the pending charges `hub.charge_pending`
  - Where: `agent_hub.billing.credit` (`settle`, `grant`, `set_balance`, `_entry`), the job `billing.settle`
  - What the referral takes from it: the settle is the one place where a charge leaves `charge_pending`, so the split of the charge and the referral credit are decided there, in the same transaction and under the lock of the organization's account; the referral credit is one more booking through `_entry`
- Existing: platform user invitations and the private organization they create
  - Where: `agent_hub.platform.invites` (`created_by` = the inviter), `agent_hub.orgs.genesis` (`private: true` consumes the invitation, `used_by` = the new user)
  - What the referral takes from it: who referred whom
- Existing: the feature switches of the hub
  - Where: `agent_hub.features`, `features.json`
  - What the referral takes from it: the switch `referral`
- Added: the referral relation, the purchased and other credit of an organization, the split of every charge, the referral credit and the credit kinds `purchase` and `referral`
  - Where: `agent_hub.billing.referral`, hub migration `20261214090514_referral_credit`
  - Why nothing existing does the job: no existing table tells bought from handed-out credit or records which part of a charge which credit paid

## Decision

### 1. The base: the purchased part of VM charges

Revenue is what the referred customer is really charged for capacity: the runtime charges (`hub.charge.kind = 'runtime'`) of every VM kind the meter bills - session, work, test, browser and CI VMs - and of the dedicated Mac.
Token charges (`kind = 'tokens'`) earn nothing.
Reason: the token price list holds purchase prices and the factor of the platform access only covers the fee of the credit provider (12-billing.md section 2; the owner: „daran verdienen wir nichts“), so 10 % of a token charge would be paid from cost.
The referral works on booked amounts and does not read the price list or the VM sizes, so a change of the price list format leaves it as it is.

### 2. No loop: only purchased credit earns, in a fixed order

Only credit the referred customer bought earns referral credit.
The operator records a purchase with `agent-hub billing credit --org ID --purchase USD --reason TEXT` (kind `purchase`, positive only, one organization): rule E-14 keeps the payment outside the platform, and this is the one way bought credit enters the books.
Every other credit - start credit, operator credit (`grant`, `set`), a balance set by hand (`manual`) and referral credit - is other credit and earns nothing, so a referral credit never earns a further one, at any depth of a chain.

`hub.credit_origin` keeps per organization the purchased credit, the other credit and the deficit (charges no credit covered), and the newest credit entry they include.
The settle of an organization first takes its new credit entries in their order:

1. a positive amount pays the deficit first, the rest adds to the purchased credit (kind `purchase`) or to the other credit (every other kind);
2. a negative amount takes the other credit first, then the purchased credit, and the rest becomes deficit.

Then it takes the charges it settled, oldest first (`at`, then ID): each is covered by the purchased credit first, then by the other credit, and the rest becomes deficit.
The split is one row of `hub.charge_cover` per charge, so it can be audited and recomputed from `credit_entry` and `charge` alone.
`purchased + other - deficit` is the settled balance.
Reason for this order: it is deterministic and simple to check; purchased credit first gives the referrer the credit as soon as the customer spends bought money, and an operator correction (a negative amount) takes back operator credit before bought credit.
Over the whole life of a customer who spends all credit, the order changes only when the referral credit arrives, not how much.
The part of a purchase that pays a deficit earns nothing: the charges it pays were settled before as uncovered.

### 3. Who refers whom

A platform user invitation lets a new user register and create a private organization: that organization is the referred customer, the billing unit the invitation created (`hub.referral.org_id`).
The referral credit goes to the private organization of the user who created the invitation (`referrer_org_id`).
Reason: the invitation names a person, and the one billing unit that belongs to that person alone is the private organization; an organization the inviter is a member of is the business of its admins.
An invitation of the operator (no creator) or of a user without a private organization refers nobody: the platform itself brought that customer.
An organization invitation brings a person into an organization that is a customer already and refers nobody, and neither does an organization the invited user founds later.
The relation is recorded at the genesis of the private organization, whatever the switch, because it is a fact of the invitation.

### 4. Existing customers

The migration takes the relations of the organizations that exist from their stored invitations with the same rule, with `since` = the time of the migration.
A charge measured before `since` earns nothing, and a charge settled while the switch is off earns nothing, also after the switch is turned on: no retroactive credit.
The credit of every existing account counts as other credit: before this change no purchase existed (E-14).

### 5. The booking

While the switch is on and billing is active (a price list is in force), a runtime charge of a referred organization measured at or after `since` whose purchased part is above 0 gives the referrer `round_half_even(purchased part × 10 / 100)` micro-USD; none when that rounds to 0.
It is one credit entry of kind `referral` in the referrer's history (USD, with its CHF equivalent at the rate of its day, actor `hub`), one audit row `credit.changed` with the source charge (`charge_id`) and one row of `hub.referral_credit`, whose key is the source charge: a charge credits at most once.
The account of the referrer moves by the same amount in both columns, like every booking of the platform.
The referrer sees the entry in the credit history of the page "Credit and usage" and of `agent-platform billing --org` with the invitation its user created (`referral.invite_id`, the one the user sees in the own list of platform invitations), never the referred organization, its members or its consumption (the hub answers it, rule E-58).
Lock order: the settle locks the referred organization's account and then updates the referrer's; a referrer's private organization is created before every organization it refers, so two settles never wait for each other in a circle.

### 6. The rate

The rate is the hub constant `agent_hub.billing.referral.RATE_PERCENT = 10`, pinned by `tests/platform/hub/billing/test_referral.py`, and each `referral_credit` row records the rate it was booked with.
Reason: the price list is the place of prices that change with the market (E-15), while the rate is a rule of the owner (E-84); a change of the rule is a change of this ADR and of the constant.

### 7. The switch

New features ship behind a feature switch in the versioned file (E-77, ADR-906 §11): `referral` is on in `dev` and `local`, off in `stg` and `prd`.
The switch gates the booking only; the relation and the split of every charge are recorded whatever the switch, like `hub.token_usage`, so a period switched on later already knows what was bought.

## Consequences

- New tables: `hub.referral` [AO], `hub.credit_origin`, `hub.charge_cover` [AO], `hub.referral_credit` [AO]; `credit_entry.kind` gains `purchase` and `referral`.
- Nothing is deleted (E-66): the record tables refuse every change, `credit_origin` is only updated.
- The export for the books lists purchase and referral entries like every credit entry.

## Open points

- A payment path does not exist (E-14); until it does, the operator records every purchase as kind `purchase`.
  Credit the operator granted before this change for money received stays other credit; the operator can correct it with a negative `grant` and a `purchase` of the same amount.
- An inviter who wants another organization than the private one to receive the credit has no setting; it would be a decision of the owner.
