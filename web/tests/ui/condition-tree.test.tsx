// The tree of the merge conditions in jsdom (`ui/merges/ConditionTree.tsx`): one answer first with a segment per point,
// everything closed at the start, three levels opened by a click or the arrow keys, the single fact at the lowest one,
// the opened entry in the address, "Only open ones", and a changed state marked for a moment.
import { act, fireEvent, render, screen, within } from '@testing-library/react';
import { Link, MemoryRouter, useLocation } from 'react-router-dom';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { createI18n } from '../../src/core/i18n';
import { treeOf } from '../../src/core/merges/tree';
import { I18nProvider } from '../../src/ui/i18n';
import { ConditionTree, MARK_MS } from '../../src/ui/merges/ConditionTree';
import {
  blockedReview,
  check,
  checks,
  group,
  leaf,
  metPoints,
  mixedChecks,
  pointsWith,
  type RawEntry,
  READ_AT,
  treeAnswer,
} from '../core/merges/tree-answers';

const PLACE = { org: 'org-1', wg: 'wg-1', repo: 'dfxswiss/agent', number: 42 };

function Address() {
  return <output data-testid="address">{useLocation().search}</output>;
}

const view = (points: readonly RawEntry[], changes: Record<string, unknown> = {}) => (
  <I18nProvider value={createI18n('en')}>
    <ConditionTree tree={treeOf(treeAnswer(points, changes), PLACE.repo, PLACE.number)!} place={PLACE} />
    <Address />
  </I18nProvider>
);

const show = (points: readonly RawEntry[], address = '/', changes: Record<string, unknown> = {}) =>
  render(view(points, changes), {
    wrapper: ({ children }) => <MemoryRouter initialEntries={[address]}>{children}</MemoryRouter>,
  });

const item = (path: string) =>
  screen.getAllByTestId('merge.condition').find((one) => one.dataset.path === path) as HTMLElement;
const row = (path: string) => within(item(path)).getAllByTestId('merge.condition.toggle')[0]!;
const isOpen = (path: string) => row(path).getAttribute('aria-expanded') === 'true';
const short = (path: string) => within(row(path)).getByTestId('merge.condition.short').textContent;
const reachable = () =>
  screen
    .getAllByTestId('merge.condition.toggle')
    .filter((one) => one.closest('[data-fold="closed"]') === null)
    .map((one) => one.dataset.treeRow);

afterEach(() => vi.useRealTimers());

describe('the tree of the merge conditions', () => {
  it('answers first how many points hold and which are missing, and starts closed', () => {
    show(pointsWith(mixedChecks(), blockedReview()));
    expect(screen.getByTestId('merge.conditions.head')).toHaveTextContent('8 of 10 met – missing: Review 2, Checks');
    expect(screen.getAllByTestId('merge.conditions.segment').map((one) => one.dataset.state)).toEqual([
      ...Array<string>(5).fill('met'),
      'open',
      'open',
      ...Array<string>(3).fill('met'),
    ]);
    expect(reachable()).toEqual(metPoints().map((point) => point.key));
    expect(reachable().some((path) => isOpen(path!))).toBe(false);
    // the state is a word as well as a symbol
    expect(within(row('checks')).getByTestId('merge.met')).toHaveTextContent('Not met');
    expect(short('checks')).toBe('1 of 4 green');
    // a group that does not hold says why, one that holds only how many
    expect(short('review2')).toBe('Recorded, with a merge blocker · 1 of 3');
    expect(short('review1')).toBe('3 of 3');
  });

  it('says that every point holds, and counts the names beyond four', () => {
    const { unmount } = show(metPoints());
    expect(screen.getByTestId('merge.conditions.head')).toHaveTextContent('All 10 points met');
    unmount();
    const unknown = metPoints().map((point) => ({ ...point, state: 'unknown', children: [] }));
    show(unknown, '/', { judged: false, facts_built_at: null });
    expect(screen.getByTestId('merge.conditions.head')).toHaveTextContent(
      '0 of 10 met – missing: Open and ready, Source and target, No conflict, Title and text and 6 more',
    );
    expect(screen.getByTestId('merge.conditions.unjudged')).toBeVisible();
    expect(screen.queryByTestId('merge.conditions.facts')).toBeNull();
  });

  it('always says when the data shown was read, whether the hub reads it again or not', () => {
    const readAt = '2026-12-18T17:00:00.000Z';
    const time = () => screen.getByTestId('merge.conditions.facts_at').querySelector('time');
    const { unmount } = show(metPoints(), '/', { facts_built_at: readAt });
    expect(screen.getByTestId('merge.conditions.facts')).toHaveTextContent('State read by the hub:');
    expect(time()).toHaveAttribute('datetime', readAt);
    unmount();
    show(metPoints(), '/', { facts_built_at: readAt, facts_outdated: true });
    expect(screen.getByTestId('merge.conditions.facts')).toHaveTextContent('Shown is the last state it read:');
    expect(time()).toHaveAttribute('datetime', readAt);
  });

  it.each(['closed', 'merged'])('says of a pull request that is %s that its last state is shown', (state) => {
    show(metPoints(), '/', { state });
    expect(screen.getByTestId('merge.conditions.facts')).toHaveTextContent(
      'The pull request has ended. Shown is the last state the hub read:',
    );
    expect(screen.getByTestId('merge.conditions.facts_at').querySelector('time')).toHaveAttribute('datetime', READ_AT);
    expect(screen.queryByText(/State read by the hub/)).toBeNull();
  });

  it('says what the hub reads again by the stored flag, with its time, and counts none of it', () => {
    const text = leaf('text', 'running', 'text_ok', { refreshing: true });
    const files = group('files', [
      leaf('migrations', 'running', 'migrations_ok', { refreshing: true }),
      leaf('protected_paths', 'open', 'paths_protected', { refreshing: true }),
    ]);
    const { unmount } = show(pointsWith(text), '/?merge=text', { facts_outdated: true });
    expect(screen.getByTestId('merge.conditions.head')).toHaveTextContent(
      '9 of 10 met – open or being refreshed: Title and text',
    );
    expect(within(row('text')).getByTestId('merge.met')).toHaveTextContent('Being refreshed');
    expect(short('text')).not.toBe('');
    expect(within(item('text')).getByTestId('merge.condition.read_at')).toBeVisible();
    // what "Being refreshed" means stands behind the (i) beside the time, and nowhere on the page before
    expect(screen.queryByText(/does not count as met/)).toBeNull();
    fireEvent.click(within(item('text')).getByTestId('merge.condition.refreshing'));
    expect(screen.getByTestId('merge.condition.refreshing.text')).toHaveTextContent('it does not count as met');
    fireEvent.click(screen.getByTestId('merge.condition.refreshing.close'));
    expect(isOpen('text')).toBe(true);
    expect(screen.getByTestId('merge.conditions.facts_at')).toBeVisible();
    expect(screen.queryByTestId('merge.conditions.unjudged')).toBeNull();
    unmount();
    // the head names every point that does not hold and says no number but the one the hub counted
    show(pointsWith(text, files), '/', { facts_outdated: true });
    expect(screen.getByTestId('merge.conditions.head')).toHaveTextContent(
      '8 of 10 met – open or being refreshed: Title and text, Changed files',
    );
    expect(within(row('files')).getByTestId('merge.met')).toHaveTextContent('Not met');
  });

  it('shows the number of met points and the flags as the hub sent them, also where the entries say another thing', () => {
    // a count or a flag worked out here would answer 9 points and an entry without the word
    const text = leaf('text', 'running', 'text_ok', { refreshing: true });
    show(pointsWith(text), '/', { facts_outdated: true, done: 3 });
    expect(screen.getByTestId('merge.conditions.head')).toHaveTextContent('3 of 10 met');
    expect(screen.getByTestId('merge.conditions.head').textContent).not.toMatch(/\d+ being refreshed/);
    // a group has no flag of its own: it runs although all below it is read again
    const files = group('files', [leaf('migrations', 'running', 'migrations_ok', { refreshing: true })]);
    show(pointsWith(files), '/', { facts_outdated: true });
    const last = screen.getAllByTestId('merge.condition').filter((one) => one.dataset.path === 'files')[1]!;
    expect(within(last).getAllByTestId('merge.met')[0]).toHaveTextContent('Running');
  });

  it('says that a check runs although other entries of its group are read again', () => {
    const running = check(1, 'unit tests', 'running', 'check_running');
    const rule = leaf('all_checks', 'running', 'checks_green', { refreshing: true });
    show(pointsWith(checks(rule, [running])), '/', { facts_outdated: true });
    expect(within(row('checks')).getByTestId('merge.met')).toHaveTextContent('Running');
    expect(within(row('checks.all_checks')).getByTestId('merge.met')).toHaveTextContent('Being refreshed');
  });

  it('says the finding that holds a group', () => {
    const frozen = group('hub', [leaf('no_freeze', 'open', 'frozen'), leaf('assessor', 'met', 'assessor_ready')]);
    show(pointsWith(frozen));
    expect(short('hub')).toBe('Merges are stopped · 1 of 2');
  });

  it('opens level by level down to the single fact, and keeps the opened entry in the address', () => {
    show(pointsWith(blockedReview()));
    fireEvent.click(row('review2'));
    fireEvent.click(row('review2.review2_blockers'));
    fireEvent.click(row('review2.review2_blockers.blocker'));
    expect(screen.getByTestId('address')).toHaveTextContent('?merge=review2.review2_blockers.blocker');
    const detail = within(item('review2.review2_blockers.blocker'));
    expect(detail.getByTestId('merge.condition.asked')).toHaveTextContent('The finding is fixed');
    expect(detail.getByTestId('merge.condition.found')).toHaveTextContent('An amount becomes wrong');
    expect(detail.getByTestId('merge.condition.read_at')).toBeInTheDocument();
    expect(detail.getByTestId('merge.condition.link')).toHaveTextContent('To the record of review 2');
    // closing the point closes what was open below it
    fireEvent.click(row('review2'));
    expect(screen.getByTestId('address').textContent).toBe('');
    fireEvent.click(row('review2'));
    expect(isOpen('review2.review2_blockers')).toBe(false);
  });

  it('goes up by one level in the address when an entry below a point is closed', () => {
    show(pointsWith(blockedReview()), '/?merge=review2.review2_blockers.blocker');
    fireEvent.click(row('review2.review2_blockers'));
    expect(screen.getByTestId('address')).toHaveTextContent('?merge=review2');
    expect(isOpen('review2')).toBe(true);
    expect(isOpen('review2.review2_blockers')).toBe(false);
  });

  it('opens the entry of a link followed on the page, and keeps what was open', () => {
    render(
      <MemoryRouter>
        {view(pointsWith(mixedChecks()))}
        <Link to="/?merge=checks.check-0000000003">To the check</Link>
      </MemoryRouter>,
    );
    fireEvent.click(row('hub'));
    expect(isOpen('checks')).toBe(false);
    fireEvent.click(screen.getByRole('link', { name: 'To the check' }));
    expect(isOpen('checks')).toBe(true);
    expect(isOpen('checks.check-0000000003')).toBe(true);
    expect(isOpen('hub')).toBe(true);
  });

  it('opens the entry a shared address names, and none for an address it does not know', () => {
    const { unmount } = show(pointsWith(mixedChecks()), '/?merge=checks.check-0000000003');
    expect(isOpen('checks')).toBe(true);
    expect(isOpen('checks.check-0000000003')).toBe(true);
    unmount();
    show(metPoints(), '/?merge=nothing.like.this');
    expect(reachable()).toHaveLength(10);
  });

  it('says a running, a failed and a never started check apart, each with its link', () => {
    show(pointsWith(mixedChecks()), '/?merge=checks.check-0000000003');
    expect(short('checks.check-0000000003')).toBe('Running for 4 min, usually about 5 min');
    expect(within(row('checks.check-0000000003')).getByTestId('merge.met')).toHaveTextContent('Running');
    expect(within(item('checks.check-0000000003')).getByTestId('merge.condition.link')).toHaveAttribute(
      'href',
      'https://github.com/dfxswiss/agent/runs/103',
    );
    expect(short('checks.check-0000000001')).toBe('Not passed');
    expect(short('checks.check-0000000002')).toContain('Not started');
    expect(within(item('checks.check-0000000002')).getByTestId('merge.condition.link')).toHaveAttribute(
      'href',
      'https://github.com/dfxswiss/agent/pull/42/checks',
    );
  });

  it('shows forty checks in groups of at most ten', () => {
    const passed = (from: number, count: number) =>
      group(
        'checks_passed',
        Array.from({ length: count }, (_, index) =>
          check(from + index, `check ${from + index}`, 'met', 'check_passed'),
        ),
        {
          key: from === 1 ? 'checks_passed' : `checks_passed-${Math.ceil(from / 10)}`,
          found: { code: 'part', values: { done: count, total: count, from, to: from + count - 1, of: 40 } },
        },
      );
    const many = checks(
      leaf('all_checks', 'met', 'checks_green'),
      [1, 11, 21, 31].map((from) => passed(from, 10)),
    );
    show(pointsWith(many), '/?merge=checks.checks_passed-3');
    expect(row('checks.checks_passed-3')).toHaveTextContent('Passed 21–30');
    expect(within(item('checks.checks_passed-3')).getAllByTestId('merge.condition')).toHaveLength(10);
  });

  it('hides what holds behind the switch "Only open ones" on every level', () => {
    const { unmount } = show(pointsWith(mixedChecks()));
    const only = screen.getByRole('switch', { name: 'Only open ones' });
    fireEvent.click(only);
    expect(only).toHaveAttribute('aria-checked', 'true');
    expect(reachable()).toEqual(['checks']);
    fireEvent.click(row('checks'));
    expect(reachable()).not.toContain('checks.check-0000000004');
    unmount();
    show(metPoints());
    fireEvent.click(screen.getByRole('switch'));
    expect(screen.getByTestId('merge.conditions.none_open')).toHaveTextContent('Nothing is open.');
  });

  it('moves with the arrow keys as in a tree', () => {
    show(pointsWith(mixedChecks()));
    const press = (key: string, changes: Record<string, unknown> = {}) =>
      fireEvent.keyDown(document.activeElement!, { key, ...changes });
    const focused = () => (document.activeElement as HTMLElement).dataset.treeRow;
    act(() => row('review2').focus());
    press('ArrowDown');
    expect(focused()).toBe('checks');
    press('ArrowRight');
    expect(isOpen('checks')).toBe(true);
    press('ArrowRight');
    expect(focused()).toBe('checks.all_checks');
    press('ArrowLeft');
    expect(focused()).toBe('checks');
    press('ArrowLeft');
    expect(isOpen('checks')).toBe(false);
    // at the first level there is nothing above, and a lowest entry opened has no row below
    press('ArrowLeft');
    expect(focused()).toBe('checks');
    press('Home');
    expect(focused()).toBe('ready');
    press('ArrowUp');
    expect(focused()).toBe('ready');
    press('End');
    expect(focused()).toBe('hub');
    act(() => row('text').focus());
    press('ArrowRight');
    press('ArrowRight');
    expect(focused()).toBe('text');
    // another key and a chord keep their default
    expect(press('a')).toBe(true);
    expect(press('ArrowDown', { ctrlKey: true })).toBe(true);
    expect(focused()).toBe('text');
  });

  it('opens a point from its segment, which a screen reader does not meet', () => {
    show(pointsWith(mixedChecks()));
    expect(screen.getByTestId('merge.conditions.bar')).toHaveAttribute('aria-hidden', 'true');
    fireEvent.click(screen.getAllByTestId('merge.conditions.segment')[6]!);
    expect(isOpen('checks')).toBe(true);
    expect(document.activeElement).toBe(row('checks'));
  });

  it('marks what changed since the last answer for a moment', () => {
    vi.useFakeTimers();
    const { rerender } = show(pointsWith(mixedChecks()));
    expect(document.querySelector('[data-changed]')).toBeNull();
    rerender(view(metPoints()));
    expect(item('checks')).toHaveAttribute('data-changed');
    expect(item('hub')).not.toHaveAttribute('data-changed');
    act(() => vi.advanceTimersByTime(MARK_MS));
    expect(document.querySelector('[data-changed]')).toBeNull();
  });

  it('leads to the settings of the workgroup and to the record on the page, never back to the page itself', () => {
    show(pointsWith(blockedReview()));
    fireEvent.click(row('workgroup'));
    fireEvent.click(row('workgroup.switch'));
    expect(within(item('workgroup.switch')).getByTestId('merge.condition.link')).toHaveAttribute(
      'href',
      '/o/org-1/w/wg-1/settings',
    );
    expect(within(item('text')).queryByTestId('merge.condition.link')).toBeNull();
    const records = document.createElement('div');
    records.dataset.testid = 'records.section';
    records.dataset.org = 'org-1';
    records.innerHTML = '<div data-testid="records.review" data-run="2" tabindex="-1"></div>';
    document.body.append(records);
    fireEvent.click(within(item('review2.review2_given')).getByTestId('merge.condition.link'));
    expect(document.activeElement).toBe(records.firstElementChild);
    records.remove();
  });

  it('says why the last merge failed in words', () => {
    const failed = leaf('last_attempt', 'open', 'attempt_failed', {
      found: { code: 'attempt_failed', values: { reason: 'github_refused' } },
    });
    show(pointsWith(group('hub', [failed])));
    expect(short('hub')).toBe('GitHub refused the merge. · 0 of 1');
  });

  it('says "Another reason" for a failed merge without a named one', () => {
    show(pointsWith(group('hub', [leaf('last_attempt', 'open', 'attempt_failed')])));
    expect(short('hub')).toBe('Another reason · 0 of 1');
  });

  it('keeps the count of a group whose state none of its entries has', () => {
    show(pointsWith(group('hub', [leaf('assessor', 'met', 'assessor_ready')], { state: 'open' })));
    expect(short('hub')).toBe('1 of 1 met');
  });

  it('names a protection rule the hub does not know', () => {
    const failed = leaf('last_attempt', 'open', 'attempt_failed', {
      found: { code: 'attempt_failed', values: { reason: 'rule_required_signatures' } },
    });
    show(pointsWith(group('hub', [failed])));
    expect(short('hub')).toContain('(required_signatures)');
  });

  it('says in words that a release waits for its GitHub approval', () => {
    const waits = leaf('last_attempt', 'running', 'attempt_waits', {
      found: { code: 'attempt_waits', values: { reason: 'github_approval_pending' } },
    });
    show(pointsWith(group('hub', [waits])));
    expect(short('hub')).toBe('The release waits for the GitHub approval of its commit. · 0 of 1');
  });
});
