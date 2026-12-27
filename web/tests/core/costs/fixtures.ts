// Answers of the hub's cost monitoring as 03-api.md section 4.11b specifies them (ADR-1010), for the tests of
// `core/costs` and of the pages. Every figure is the fixture's own: the client computes none of them.
export const ORG = '0190f000-0000-7000-8000-0000000000c1';
export const WG = '0190f000-0000-7000-8000-0000000000c2';
export const ADA = '0190f000-0000-7000-8000-0000000000a1';
export const BOB = '0190f000-0000-7000-8000-0000000000b1';
export const TASK_A = '0190f000-0000-7000-8000-0000000000d1';
export const TASK_B = '0190f000-0000-7000-8000-0000000000d2';
export const FROM = '2026-12-05T00:00:00.000Z';
export const TO = '2026-12-12T00:00:00.000Z';

const computedSplit = (base: number) => ({
  tokens: base * 6,
  vcpu: base * 5,
  memory: base * 4,
  disk: base * 3,
  mac: base * 2,
  egress: base,
});

export const marketPrice = (resource: string, id: number) => ({
  price_id: id,
  resource,
  unit: resource === 'vcpu' ? 'vcpu_hour' : 'gib_hour',
  price_usd: '0.0400',
  source: { provider: 'Hetzner', product: `CCX ${resource}`, region: 'fsn1', url: 'https://example.com/prices' },
  read_on: '2026-12-01',
  valid_from: '2026-12-01T00:00:00.000Z',
  created_at: '2026-12-01T00:00:00.000Z',
});

export const person = (user: string, real: number, computed: number, tasks: number) => ({
  user_id: user,
  real_micro_usd: real,
  computed_micro_usd: computed,
  real_share: 0.25,
  computed_share: 0.5,
  tasks,
  computed: computedSplit(1),
  real: { tokens: real, runtime: 0 },
});

export const topTask = (task: string, number: number, readable: boolean, responsible: string) => ({
  task_id: task,
  number,
  wg_id: WG,
  readable,
  responsible_id: responsible,
  real_micro_usd: 1_500_000,
  computed_micro_usd: 7_250_000,
});

/** A task of one person; one the caller does not read carries its figures, but neither state nor status. */
export const personTask = (task: string, number: number, readable: boolean, state = 'idle') =>
  readable
    ? {
        task_id: task,
        number,
        wg_id: WG,
        readable,
        state,
        real_micro_usd: 2_000_000,
        computed_micro_usd: 3_000_000,
        computed: computedSplit(10),
        real: { tokens: 2_000_000, runtime: 0 },
        held_ms: 3_600_000,
        tokens: 120_000,
      }
    : {
        task_id: task,
        number,
        wg_id: WG,
        readable,
        real_micro_usd: 10,
        computed_micro_usd: 20,
        computed: computedSplit(0),
        real: { tokens: 10, runtime: 0 },
        held_ms: 0,
        tokens: 5,
      };

/** What both answers share; `real` and `computed` name the two headline totals. */
export function shared(real = 12_340_000, computed = 56_780_000, overview = true) {
  return {
    org_id: ORG,
    currency: 'USD',
    at: TO,
    period: '7d',
    from: FROM,
    to: TO,
    bucket: 'day',
    time_zone: 'UTC',
    recorded_since: '2026-12-08T00:00:00.000Z',
    egress_through: '2026-12-11T18:00:00.000Z',
    totals: {
      real_micro_usd: real,
      computed_micro_usd: computed,
      real: { tokens_micro_usd: real, runtime_micro_usd: 0 },
      computed: {
        tokens_micro_usd: 30_000_000,
        vcpu_micro_usd: 10_000_000,
        memory_micro_usd: 8_000_000,
        disk_micro_usd: 4_000_000,
        mac_micro_usd: 3_000_000,
        egress_micro_usd: 1_780_000,
        spread_micro_usd: 2_000_000,
      },
      held_ms: 7_200_000,
      tokens: 4_500_000,
      unpriced: ['egress'],
      tasks: 12,
      ...(overview && {
        people: 7,
        without_task: { real_micro_usd: 340_000, charges: 3 },
      }),
    },
    by_type: {
      computed: [
        {
          type: 'tokens',
          amount_micro_usd: 30_000_000,
          share: 0.53,
          quantity: 4_500_000,
          unit: 'tokens',
          unpriced_quantity: 0,
        },
        {
          type: 'vcpu',
          amount_micro_usd: 10_000_000,
          share: 0.18,
          quantity: 250.5,
          unit: 'vcpu_hour',
          unpriced_quantity: 0,
        },
        {
          type: 'egress',
          amount_micro_usd: 1_780_000,
          share: 0.03,
          quantity: 20,
          unit: 'gib',
          unpriced_quantity: 5.5,
        },
      ],
      real: [
        { type: 'tokens', amount_micro_usd: real, share: 1, quantity: 4_000_000, unit: 'tokens' },
        { type: 'runtime', amount_micro_usd: 0, share: 0, quantity: 0, unit: 'hour' },
      ],
    },
    models: [
      { model_id: 'model-large', tokens: 4_000_000, computed_micro_usd: 25_000_000, share: 0.83, real_micro_usd: real },
      { model_id: null, tokens: 500_000, computed_micro_usd: 5_000_000, share: 0.17, real_micro_usd: 0 },
    ],
    models_count: 2,
    limits: { people: 10_000, tasks: 1_000, models: 1_000 },
    series: {
      buckets: ['2026-12-10T00:00:00.000Z', '2026-12-11T00:00:00.000Z'],
      computed: {
        tokens: [10_000_000, 20_000_000],
        vcpu: [5_000_000, 5_000_000],
        memory: [4_000_000, 4_000_000],
        disk: [2_000_000, 2_000_000],
        mac: [0, 3_000_000],
        egress: [780_000, 1_000_000],
      },
      real: { tokens: [6_000_000, 6_340_000], runtime: [0, 0] },
    },
    rates: {
      market_prices: [marketPrice('vcpu', 1), marketPrice('memory', 2)],
      token_bases: ['provider', 'list_price'],
      price_list_versions: [3],
    },
  };
}

/** The fields of a whole answer an answer to `?part=` keeps. */
const SPAN = [
  'org_id',
  'user_id',
  'currency',
  'at',
  'period',
  'from',
  'to',
  'bucket',
  'time_zone',
  'recorded_since',
  'egress_through',
];
/** The names the cost monitoring's overview gives the rows of a part. */
const OVERVIEW_NAMES: Readonly<Record<string, string>> = { people: 'by_person', tasks: 'top_tasks' };

/** What the hub answers at `target`: the whole answer `body`, or for `?part=` the one page of that list, its rows and
 *  its cursor (`next`) taken from `body`. */
export function answered(target: string, body: unknown): unknown {
  const part = new URL(target, 'https://hub.example').searchParams.get('part');
  if (part === null || typeof body !== 'object' || body === null) return body;
  const whole = body as Record<string, unknown>;
  const key = OVERVIEW_NAMES[part] ?? part;
  const name = key in whole ? key : part;
  const rows = whole[name];
  return {
    ...Object.fromEntries(SPAN.filter((field) => field in whole).map((field) => [field, whole[field]])),
    part,
    [name]: rows,
    next_before: whole.next ?? null,
    total: Array.isArray(rows) ? rows.length : 0,
  };
}

/** The overview answer (`people`, `topTasks` replace its lists). */
export function overview(
  options: {
    readonly real?: number;
    readonly computed?: number;
    readonly people?: readonly unknown[];
    readonly topTasks?: readonly unknown[];
    readonly peopleMore?: number;
    readonly tasksMore?: number;
    readonly extra?: Record<string, unknown>;
  } = {},
) {
  return {
    ...shared(options.real, options.computed),
    by_person: options.people ?? [person(ADA, 9_000_000, 40_000_000, 3), person(BOB, 3_000_000, 16_780_000, 1)],
    people_more: options.peopleMore ?? 0,
    top_tasks: options.topTasks ?? [topTask(TASK_A, 41, true, ADA), topTask(TASK_B, 42, false, BOB)],
    tasks_more: options.tasksMore ?? 0,
    ...options.extra,
  };
}

/** The answer of one person's tasks (it names no rates). */
export function personAnswer(user: string, tasks: readonly unknown[], next: string | null = null) {
  const body: Record<string, unknown> = {
    ...shared(1_000_000, 2_000_000, false),
    user_id: user,
    tasks,
    next,
    // the caps of a person's answer: its tasks per page and its models
    limits: { tasks: 50, models: 1_000 },
  };
  delete body.rates;
  return body;
}
