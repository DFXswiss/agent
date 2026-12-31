// Answers of `GET /v1/workgroups/{wg}/pulls/{owner}/{name}/{number}/merge-conditions` for the tests of the tree of the
// merge conditions, in the form of the hub's contract (`agent_hub.mergepolicy.tree`).

export interface RawEntry {
  readonly key: string;
  readonly kind: string;
  readonly state: string;
  readonly name: string | null;
  readonly found: { readonly code: string; readonly values: Readonly<Record<string, string | number>> };
  readonly read_at: string | null;
  readonly refreshing: boolean;
  readonly link: Readonly<Record<string, string | number>> | null;
  readonly children: readonly RawEntry[];
}

export const READ_AT = '2026-12-18T17:00:00.000Z';
const DONE = ['met', 'not_needed'];

/** One lowest entry. */
export const leaf = (kind: string, state: string, code: string, changes: Partial<RawEntry> = {}): RawEntry => ({
  key: kind,
  kind,
  state,
  name: null,
  found: { code, values: {} },
  read_at: READ_AT,
  refreshing: false,
  link: null,
  children: [],
  ...changes,
});

/** A group with the state the hub gives it for what stands below it. */
export function group(kind: string, children: readonly RawEntry[], changes: Partial<RawEntry> = {}): RawEntry {
  const states = children.map((child) => child.state);
  const state = states.every((one) => DONE.includes(one))
    ? 'met'
    : ['open', 'running', 'unknown'].find((one) => states.includes(one))!;
  const done = states.filter((one) => DONE.includes(one)).length;
  const found = { code: 'part', values: { done, total: children.length } };
  const refreshing = children.some((child) => child.refreshing);
  return leaf(kind, state, 'part', { found, read_at: null, refreshing, children, ...changes });
}

/** A check of the head. */
export const check = (
  index: number,
  name: string,
  state: string,
  code: string,
  values: Readonly<Record<string, string | number>> = {},
): RawEntry =>
  leaf('check', state, code, {
    key: `check-${String(index).padStart(10, '0')}`,
    name,
    found: { code, values },
    link: code.startsWith('not_started') ? { kind: 'checks' } : { kind: 'run', id: 100 + index },
  });

/** The point of the checks: the rule's own entry and the single checks. */
export function checks(rule: RawEntry, single: readonly RawEntry[]): RawEntry {
  const values = { done: single.filter((one) => one.state === 'met').length, total: single.length };
  return group('checks', [rule, ...single], { found: { code: 'checks_part', values } });
}

const review = (run: 1 | 2): RawEntry =>
  group(`review${run}`, [
    leaf(`review${run}_given`, 'met', 'review_clean', { link: { kind: 'review', run } }),
    leaf(`review${run}_blockers`, 'met', 'no_blockers', { link: { kind: 'review', run } }),
    run === 1
      ? leaf('verdict', 'not_needed', 'verdict_by_reviews', { link: { kind: 'pull' } })
      : leaf('no_changes_requested', 'met', 'no_changes_requested', { link: { kind: 'pull' } }),
  ]);

const settings = { link: { kind: 'settings' } } as const;

/** The ten points of a pull request into `develop` whose every condition holds. */
export const metPoints = (): RawEntry[] => [
  group('ready', [
    leaf('open', 'met', 'open', { link: { kind: 'pull' } }),
    leaf('no_draft', 'met', 'no_draft', { link: { kind: 'pull' } }),
    leaf('no_hold', 'met', 'not_held', { link: { kind: 'pull' } }),
    leaf('no_person_wait', 'met', 'waits_for_nobody', { link: { kind: 'pull' } }),
    leaf('earlier_done', 'met', 'none_earlier', { link: { kind: 'pull' } }),
  ]),
  group('target', [
    leaf('own_branch', 'met', 'own_branch', { link: { kind: 'pull' } }),
    leaf('base_allowed', 'met', 'base_allowed', { found: { code: 'base_allowed', values: { base: 'develop' } } }),
    leaf('no_release', 'met', 'no_release', { found: { code: 'no_release', values: { base: 'develop' } } }),
    leaf('path', 'met', 'on_path', { found: { code: 'on_path', values: { base: 'develop' } } }),
  ]),
  group('conflict', [
    leaf('no_conflict', 'met', 'no_conflict', { found: { code: 'no_conflict', values: { base: 'develop' } } }),
    leaf('method', 'met', 'method_squash'),
  ]),
  leaf('text', 'met', 'text_ok', { link: { kind: 'pull' } }),
  review(1),
  review(2),
  checks(leaf('all_checks', 'met', 'checks_green', { link: { kind: 'checks' } }), [
    check(1, 'format', 'met', 'check_passed'),
    check(2, 'lint', 'met', 'check_passed'),
    check(3, 'types', 'met', 'check_passed'),
  ]),
  group('files', [
    leaf('migrations', 'not_needed', 'migrations_untouched', { link: { kind: 'files' } }),
    leaf('protected_paths', 'met', 'paths_free', { link: { kind: 'files' } }),
    leaf('rules_alone', 'met', 'rules_apart', { link: { kind: 'files' } }),
    leaf('rules_released', 'not_needed', 'rules_untouched', { link: { kind: 'files' } }),
    leaf('change_class', 'met', 'class_bugfix', { link: { kind: 'files' } }),
  ]),
  group('workgroup', [
    group('criteria', [
      leaf('criteria_kept', 'met', 'criteria_kept', settings),
      leaf('base_free', 'met', 'base_free', { ...settings, found: { code: 'base_free', values: { base: 'develop' } } }),
      leaf('verdicts', 'not_needed', 'not_asked', settings),
      leaf('duties', 'not_needed', 'not_asked', settings),
      leaf('green_checks', 'met', 'checks_green', settings),
      leaf('github_approvals', 'not_needed', 'not_asked', settings),
    ]),
    leaf('switch', 'met', 'switch_on', settings),
    leaf('by_admin', 'met', 'from_admin'),
    leaf('account', 'met', 'account_set', settings),
    leaf('not_set_off', 'met', 'not_set_off'),
    group('extra', [
      leaf('extra_approvals', 'not_needed', 'not_asked'),
      leaf('extra_checks', 'not_needed', 'not_asked'),
      leaf('extra_quiet', 'not_needed', 'not_asked'),
    ]),
  ]),
  group('hub', [
    leaf('no_freeze', 'met', 'not_frozen'),
    leaf('fresh_facts', 'met', 'facts_fresh'),
    leaf('same_commit', 'met', 'same_commit'),
    leaf('same_policy', 'met', 'policy_current'),
    leaf('assessor', 'met', 'assessor_ready'),
    leaf('base_idle', 'met', 'base_idle'),
    leaf('last_attempt', 'met', 'no_failed_attempt'),
    leaf('driver', 'not_needed', 'driver_none'),
  ]),
];

/** The ten points with some replaced by kind. */
export const pointsWith = (...replaced: readonly RawEntry[]): RawEntry[] =>
  metPoints().map((point) => replaced.find((one) => one.kind === point.kind) ?? point);

/** The point of the checks while one runs, one failed and one never started. */
export const mixedChecks = (): RawEntry =>
  checks(leaf('all_checks', 'open', 'checks_failed', { link: { kind: 'checks' } }), [
    check(1, 'unit tests', 'open', 'check_failed'),
    check(2, 'report', 'open', 'not_started_step'),
    check(3, 'types', 'running', 'check_running_usual', { minutes: 4, usual: 5 }),
    check(4, 'lint', 'met', 'check_passed'),
  ]);

/** Review 2 with one merge blocker. */
export const blockedReview = (): RawEntry =>
  group('review2', [
    leaf('review2_given', 'open', 'review_blocked', { link: { kind: 'review', run: 2 } }),
    leaf('review2_blockers', 'open', 'blockers', {
      found: { code: 'blockers', values: { count: 1 } },
      link: { kind: 'review', run: 2 },
      children: [
        leaf('blocker', 'open', 'harm_money', {
          found: { code: 'harm_money', values: { position: 1 } },
          link: { kind: 'review', run: 2 },
        }),
      ],
    }),
    leaf('no_changes_requested', 'met', 'no_changes_requested', { link: { kind: 'pull' } }),
  ]);

/** The answer of the hub with `points`. */
export const treeAnswer = (
  points: readonly RawEntry[] = metPoints(),
  changes: Readonly<Record<string, unknown>> = {},
): Record<string, unknown> => ({
  repo: 'dfxswiss/agent',
  number: 42,
  head_sha: 'a'.repeat(40),
  base: 'develop',
  state: 'open',
  stage: 'feature',
  judged: true,
  assessed_at: READ_AT,
  facts_built_at: READ_AT,
  facts_outdated: false,
  done: points.filter((point) => DONE.includes(point.state)).length,
  points,
  ...changes,
});
