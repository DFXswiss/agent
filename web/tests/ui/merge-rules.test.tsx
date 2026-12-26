// U-WEB-ui-merge-rules (ADR-1153, amendment of 2026-12-26): the page `/o/:org/settings/merge-rules` in jsdom against the
// core task world and a fake hub - the stored rules in one table, an admin's form of one rule (the stored values of the
// chosen repository and base, both reviews without a rule, `both` for every pull request), a refused save, read-only for
// a member, a failed read with "Reload"; the core reads refuse an answer outside the contract.
import { fireEvent, screen, waitFor } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { HubError } from '../../src/core/net/signedFetch';
import { loadMergeRules } from '../../src/core/repos/mergeRules';
import { MergeRulesScreen } from '../../src/ui/screens/merge-rules/MergeRulesScreen';
import { taskWorld } from '../core/tasks/world';
import { mount } from './chat-world';
import { withoutLazyScreens } from './lazy-screens';

// the screen is imported and mounted directly: no lazy screen
withoutLazyScreens();

const RULE = {
  repo: 'example-org/agent',
  base: 'develop',
  merge_after: 'review1',
  pulls: 'all',
  set_by: null,
  set_at: '2026-12-26T12:00:00.000Z',
};
const ANSWER = { rules: [RULE], repos: ['example-org/agent', 'example-org/app'] };

interface Options {
  readonly member?: boolean;
  readonly read?: () => unknown;
  readonly save?: (body: unknown) => unknown;
}

async function page(options: Options = {}) {
  const t = await taskWorld({ member: options.member ?? false });
  t.client.on(`GET /v1/orgs/${t.org}/merge-rules`, options.read ?? (() => ANSWER));
  t.client.on(
    `PUT /v1/orgs/${t.org}/merge-rules`,
    options.save ?? ((body) => ({ ...ANSWER, rules: [{ ...RULE, ...(body as object) }] })),
  );
  mount(
    t,
    [{ path: '/o/:org/settings/merge-rules', element: <MergeRulesScreen /> }],
    `/o/${t.org}/settings/merge-rules`,
  );
  return { t, saves: () => t.client.of(`PUT /v1/orgs/${t.org}/merge-rules`).map((call) => call.body) };
}

const field = (name: string) => screen.getByTestId(`merge-rules.${name}`);
const change = (name: string, value: string) => fireEvent.change(field(name), { target: { value } });

describe('the page "When the hub merges"', () => {
  it('shows the stored rules and starts the form with the stored values', async () => {
    await page();
    expect(await screen.findByTestId('merge-rules.table')).toHaveTextContent('example-org/agent');
    expect(field('repo')).toHaveValue('example-org/agent');
    expect(field('base')).toHaveValue('develop');
    expect(field('merge')).toHaveValue('review1');
    expect(field('pulls')).toHaveValue('all');
    // without a rule of this repository or base both reviews hold, for every pull request
    change('repo', 'example-org/app');
    expect(field('merge')).toHaveValue('both');
    expect(field('pulls')).toBeDisabled();
    change('repo', 'example-org/agent');
    change('base', 'next');
    expect(field('merge')).toHaveValue('both');
  });

  it('saves one rule and shows it as the hub stored it', async () => {
    const { saves } = await page();
    await screen.findByTestId('merge-rules.form');
    change('repo', 'example-org/app');
    change('merge', 'review1');
    change('pulls', 'admins');
    fireEvent.click(field('save'));
    expect(await screen.findByTestId('merge-rules.saved')).toBeInTheDocument();
    expect(saves()).toEqual([{ repo: 'example-org/app', base: 'develop', merge_after: 'review1', pulls: 'admins' }]);
    expect(field('table')).toHaveTextContent('example-org/app');
    expect(field('pulls')).toHaveValue('admins');
  });

  it('takes both reviews for every pull request only', async () => {
    const { saves } = await page();
    await screen.findByTestId('merge-rules.form');
    change('pulls', 'admins');
    change('merge', 'both');
    expect(field('pulls')).toHaveValue('all');
    expect(field('pulls')).toBeDisabled();
    fireEvent.click(field('save'));
    await waitFor(() =>
      expect(saves()).toEqual([{ repo: 'example-org/agent', base: 'develop', merge_after: 'both', pulls: 'all' }]),
    );
  });

  it('says a refused save and keeps the choices', async () => {
    await page({
      save: () => {
        throw new HubError('params_invalid', 400, { pointers: ['/base'] });
      },
    });
    await screen.findByTestId('merge-rules.form');
    change('base', 'main');
    change('merge', 'review1');
    fireEvent.click(field('save'));
    expect(await screen.findByTestId('merge-rules.failed')).toHaveAttribute('data-code', 'params_invalid');
    expect(field('base')).toHaveValue('main');
    expect(field('merge')).toHaveValue('review1');
    expect(screen.queryByTestId('merge-rules.saved')).toBeNull();
  });

  it('shows ten rules and the rest on request', async () => {
    const rules = Array.from({ length: 12 }, (_, index) => ({ ...RULE, base: `base-${index}` }));
    await page({ read: () => ({ ...ANSWER, rules }) });
    expect(await screen.findAllByTestId('merge-rules.table.row')).toHaveLength(10);
    expect(field('table.card.count')).toHaveTextContent('12');
    expect(field('all')).toHaveTextContent('Show all 12 rules');
  });

  it('is read-only for a member', async () => {
    await page({ member: true });
    expect(await screen.findByTestId('merge-rules.readonly')).toBeInTheDocument();
    expect(field('table')).toHaveTextContent('example-org/agent');
    expect(screen.queryByTestId('merge-rules.form')).toBeNull();
  });

  it('says a failed read and reads again on request', async () => {
    let fail = true;
    await page({
      read: () => {
        if (fail) throw new HubError('unavailable', 503);
        return ANSWER;
      },
    });
    expect(await screen.findByTestId('merge-rules.load-failed')).toHaveAttribute('data-code', 'unavailable');
    fail = false;
    fireEvent.click(field('reload'));
    expect(await screen.findByTestId('merge-rules.table')).toBeInTheDocument();
  });
});

describe('the core read of the rules', () => {
  it('refuses an answer outside the contract', async () => {
    const t = await taskWorld();
    const answers: unknown[] = [
      null,
      { rules: [] },
      { rules: 'x', repos: [] },
      { rules: [], repos: [1] },
      { rules: [{ ...RULE, merge_after: 'review2' }], repos: [] },
      { rules: [{ ...RULE, pulls: 'nobody' }], repos: [] },
      { rules: [{ ...RULE, set_at: null }], repos: [] },
    ];
    for (const answer of answers) {
      t.client.on(`GET /v1/orgs/${t.org}/merge-rules`, () => answer);
      await expect(loadMergeRules(t.context, t.org)).rejects.toThrow('response_invalid');
    }
  });
});
