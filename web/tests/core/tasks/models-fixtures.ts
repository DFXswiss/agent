// The answer of `GET /v1/orgs/{org}/models` (contracts/api/org-models.response.json; ADR-641 section 4) for the tests
// of the model of a task: one model each that an access offers now, whose quota is used up (with and without a
// release), that the person has no access for and that no access offers, and the two withheld reasons. The labels
// are the hub's: the client holds no list of its own.

export const UNTIL = '2026-11-21T15:30:00.000Z';
export const LATER = '2026-11-22T09:00:00.000Z';

type Kind = 'subscription' | 'operator' | 'api_key' | 'platform';
type Reason = 'not_offered' | 'no_access' | 'quota_used_up' | 'not_preferred' | 'dfx_setting' | null;

/** One access entry. */
export const access = (kind: Kind, reason: Reason, until: string | null = null) => ({
  kind,
  available: reason === null,
  reason,
  until,
});

const PRICE = { input: 5, output: 25, cache_read: 0.5, cache_write: 6.25 };

type State = 'available' | 'quota_used_up' | 'dfx_setting' | 'not_preferred' | 'no_access' | 'not_offered';

/** The hub's result for a picker: `state`, `until` and `selectable` (contract). */
export const summary = (state: State, until: string | null = null) => ({
  state,
  until,
  selectable: state === 'available' || state === 'quota_used_up',
});

/** One model row; `accesses` in the order of the contract, the hub's summary `available` unless `overrides` names it. */
export const model = (
  id: string,
  label: string,
  accesses: ReturnType<typeof access>[],
  overrides: Record<string, unknown> = {},
) => ({
  model_id: id,
  label,
  retires: null,
  context_window: 200000,
  max_output: 64000,
  price_per_mtok: PRICE,
  available: accesses.some((item) => item.available),
  ...summary('available'),
  access: accesses,
  ...overrides,
});

export const MODELS = {
  default: { model_access: 'subscription', model_id: null },
  models: [
    model('claude-opus-5-5', 'Opus 5.5', [
      access('subscription', null),
      access('operator', 'no_access'),
      access('api_key', 'no_access'),
      access('platform', 'not_offered'),
    ]),
    model(
      'claude-fable-5-2',
      'Fable 5.2',
      [
        access('subscription', 'quota_used_up', LATER),
        access('operator', 'quota_used_up', UNTIL),
        access('api_key', 'no_access'),
        access('platform', 'not_offered'),
      ],
      summary('quota_used_up', UNTIL),
    ),
    model(
      'claude-sonnet-4-6',
      'Sonnet 4.6',
      [
        access('subscription', 'quota_used_up'),
        access('operator', 'not_offered'),
        access('api_key', 'no_access'),
        access('platform', 'not_offered'),
      ],
      { retires: '2027-02-15', ...summary('quota_used_up') },
    ),
    model(
      'claude-haiku-4-5',
      'Haiku 4.5',
      [
        access('subscription', 'not_offered'),
        access('operator', 'not_offered'),
        access('api_key', 'no_access'),
        access('platform', 'not_offered'),
      ],
      summary('no_access'),
    ),
    model(
      'claude-opus-4-5',
      'Opus 4.5',
      [
        access('subscription', 'not_offered'),
        access('operator', 'not_offered'),
        access('api_key', 'not_offered'),
        access('platform', 'not_offered'),
      ],
      summary('not_offered'),
    ),
  ],
  withheld: [
    { model_id: 'claude-mythos-1', label: 'Mythos 1', reason: 'verified_organizations_only' },
    { model_id: 'claude-opus-4-1', label: 'Opus 4.1', reason: 'retired' },
  ],
};
