// U-WEB-ui-merge-rules (ADR-1153, amendment of 2026-12-26): the pages `/o/:org/settings/merge-rules` and `.../all` in
// jsdom against the core task world and a fake hub - the first ten rules, read as ten, with the ways to the full list;
// the full list with search and order and an admin's form of one rule (the stored values of the chosen repository and
// base, both reviews without a rule, `both` for every pull request, the release gate for `main` alone), a refused save, read-only for a member, a failed
// read with "Reload"; the core reads refuse an answer outside the contract. On the landing page also the card of the
// organization's release branches (ADR-3800, amendment of 2026-12-29).
import { act, fireEvent, screen, waitFor } from '@testing-library/react';
import { useState } from 'react';
import { describe, expect, it } from 'vitest';
import { HubError } from '../../src/core/net/signedFetch';
import { loadMergeRules } from '../../src/core/repos/mergeRules';
import { loadReleaseBranches } from '../../src/core/repos/releaseBranches';
import { MergeRulesAllScreen, MergeRulesScreen } from '../../src/ui/screens/merge-rules/MergeRulesScreen';
import { ReleaseBranchesCard } from '../../src/ui/screens/merge-rules/ReleaseBranches';
import { taskWorld } from '../core/tasks/world';
import { mount } from './chat-world';
import { withoutLazyScreens } from './lazy-screens';
import { choose } from './lists/choose';

// the screen is imported and mounted directly: no lazy screen
withoutLazyScreens();

const RULE = {
  repo: 'example-org/agent',
  base: 'develop',
  merge_after: 'review1',
  pulls: 'all',
  repair_ignores: true,
  verified_rows: false,
  database_notice: false,
  merge_result: false,
  set_by: null,
  set_at: '2026-12-26T12:00:00.000Z',
};
const ANSWER = { rules: [RULE], total: 1, repos: ['example-org/agent', 'example-org/app'] };
const RELEASES = { branches: ['main', 'master', 'staging'], set_by: null, set_at: '2026-12-29T12:00:00.000Z' };
const MISSING = { branches: null, set_by: null, set_at: null };

interface Options {
  readonly member?: boolean;
  /** The landing page in place of the full list. */
  readonly landing?: boolean;
  readonly read?: () => unknown;
  readonly save?: (body: unknown) => unknown;
  readonly releases?: () => unknown;
  readonly saveReleases?: (body: unknown) => unknown;
}

async function page(options: Options = {}) {
  const t = await taskWorld({ member: options.member ?? false });
  t.client.on(`GET /v1/orgs/${t.org}/merge-rules`, options.read ?? (() => ANSWER));
  t.client.on(`GET /v1/orgs/${t.org}/merge-rules?limit=10`, options.read ?? (() => ANSWER));
  t.client.on(
    `PUT /v1/orgs/${t.org}/merge-rules`,
    options.save ?? ((body) => ({ ...ANSWER, rules: [{ ...RULE, ...(body as object) }] })),
  );
  t.client.on(`GET /v1/orgs/${t.org}/release-branches`, options.releases ?? (() => RELEASES));
  t.client.on(
    `PUT /v1/orgs/${t.org}/release-branches`,
    options.saveReleases ?? ((body) => ({ ...RELEASES, ...(body as object) })),
  );
  mount(
    t,
    [
      { path: '/o/:org/settings/merge-rules', element: <MergeRulesScreen /> },
      { path: '/o/:org/settings/merge-rules/all', element: <MergeRulesAllScreen /> },
    ],
    `/o/${t.org}/settings/merge-rules${options.landing === true ? '' : '/all'}`,
  );
  return { t, saves: () => t.client.of(`PUT /v1/orgs/${t.org}/merge-rules`).map((call) => call.body) };
}

const field = (name: string) => screen.getByTestId(`merge-rules.${name}`);
const change = (name: string, value: string) => fireEvent.change(field(name), { target: { value } });

describe('the full list of the rules', () => {
  it('shows the stored rules and starts the form with the stored values', async () => {
    await page();
    expect(await screen.findByTestId('merge-rules.row')).toHaveTextContent('example-org/agent');
    expect(field('repo')).toHaveValue('example-org/agent');
    expect(field('base')).toHaveValue('develop');
    expect(field('merge')).toHaveValue('review1');
    expect(field('pulls')).toHaveValue('all');
    expect(field('ignores')).toHaveValue('on');
    expect(field('row')).toHaveTextContent('Name their repair');
    // without a rule of this repository or base both reviews hold, for every pull request
    change('repo', 'example-org/app');
    expect(field('merge')).toHaveValue('both');
    expect(field('pulls')).toBeDisabled();
    expect(field('ignores')).toHaveValue('off');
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
    expect(saves()).toEqual([
      {
        repo: 'example-org/app',
        base: 'develop',
        merge_after: 'review1',
        pulls: 'admins',
        repair_ignores: false,
        verified_rows: false,
        database_notice: false,
        merge_result: false,
      },
    ]);
    expect(field('row')).toHaveTextContent('example-org/app');
    expect(field('pulls')).toHaveValue('admins');
  });

  it('searches the repository of the rule among more than ten', async () => {
    const repos = Array.from({ length: 12 }, (_, index) => `example-org/repo-${index}`);
    const { saves } = await page({ read: () => ({ ...ANSWER, repos }) });
    await screen.findByTestId('merge-rules.form');
    expect(field('repo')).toHaveAttribute('role', 'combobox');
    expect(field('repo')).toHaveValue('example-org/repo-0');
    choose(field('repo'), 'example-org/repo-11');
    expect(field('repo')).toHaveValue('example-org/repo-11');
    fireEvent.click(field('save'));
    await waitFor(() =>
      expect(saves()).toEqual([
        {
          repo: 'example-org/repo-11',
          base: 'develop',
          merge_after: 'both',
          pulls: 'all',
          repair_ignores: false,
          verified_rows: false,
          database_notice: false,
          merge_result: false,
        },
      ]),
    );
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
      expect(saves()).toEqual([
        {
          repo: 'example-org/agent',
          base: 'develop',
          merge_after: 'both',
          pulls: 'all',
          repair_ignores: true,
          verified_rows: false,
          database_notice: false,
          merge_result: false,
        },
      ]),
    );
  });

  it('saves whether an ignored test run names its repair', async () => {
    const { saves } = await page();
    await screen.findByTestId('merge-rules.form');
    change('ignores', 'off');
    expect(field('merge')).toHaveValue('review1');
    fireEvent.click(field('save'));
    expect(await screen.findByTestId('merge-rules.saved')).toBeInTheDocument();
    expect(saves()).toEqual([
      {
        repo: 'example-org/agent',
        base: 'develop',
        merge_after: 'review1',
        pulls: 'all',
        repair_ignores: false,
        verified_rows: false,
        database_notice: false,
        merge_result: false,
      },
    ]);
    expect(field('row')).toHaveTextContent('No condition');
  });

  it('saves whether the hub judges the database change notice', async () => {
    const { saves } = await page();
    await screen.findByTestId('merge-rules.form');
    expect(field('notice')).toHaveValue('off');
    expect(field('row')).toHaveTextContent('Not judged');
    change('notice', 'on');
    expect(field('merge')).toHaveValue('review1');
    fireEvent.click(field('save'));
    expect(await screen.findByTestId('merge-rules.saved')).toBeInTheDocument();
    expect(saves()).toEqual([
      {
        repo: 'example-org/agent',
        base: 'develop',
        merge_after: 'review1',
        pulls: 'all',
        repair_ignores: true,
        verified_rows: false,
        database_notice: true,
        merge_result: false,
      },
    ]);
    expect(field('row')).toHaveTextContent('Judged by the hub');
    expect(field('notice')).toHaveValue('on');
  });

  it('saves whether the light checks run on the merge result', async () => {
    const { saves } = await page();
    await screen.findByTestId('merge-rules.form');
    expect(field('result')).toHaveValue('off');
    expect(field('row')).toHaveTextContent('Not checked');
    change('result', 'on');
    expect(field('merge')).toHaveValue('review1');
    fireEvent.click(field('save'));
    expect(await screen.findByTestId('merge-rules.saved')).toBeInTheDocument();
    expect(saves()).toEqual([
      {
        repo: 'example-org/agent',
        base: 'develop',
        merge_after: 'review1',
        pulls: 'all',
        repair_ignores: true,
        verified_rows: false,
        database_notice: false,
        merge_result: true,
      },
    ]);
    expect(field('row')).toHaveTextContent('Checked before the merge');
    expect(field('result')).toHaveValue('on');
  });

  it('saves whether the light checks judge the test rows', async () => {
    const { saves } = await page();
    await screen.findByTestId('merge-rules.form');
    expect(field('rows')).toHaveValue('off');
    change('rows', 'on');
    expect(field('ignores')).toHaveValue('on');
    fireEvent.click(field('save'));
    expect(await screen.findByTestId('merge-rules.saved')).toBeInTheDocument();
    expect(saves()).toEqual([
      {
        repo: 'example-org/agent',
        base: 'develop',
        merge_after: 'review1',
        pulls: 'all',
        repair_ignores: true,
        verified_rows: true,
        database_notice: false,
        merge_result: false,
      },
    ]);
    expect(field('row')).toHaveTextContent('Judged by the light checks');
  });

  it('offers the release gate for main alone, for every pull request', async () => {
    const { saves } = await page();
    await screen.findByTestId('merge-rules.form');
    const offered = () => [...field('merge').querySelectorAll('option')].map((option) => option.value);
    expect(offered()).toEqual(['review1', 'both']);
    change('base', 'main');
    expect(offered()).toEqual(['both', 'release_gate']);
    expect(field('merge')).toHaveValue('both');
    expect(field('ignores')).toBeDisabled();
    expect(field('rows')).toBeDisabled();
    expect(field('notice')).toBeDisabled();
    expect(field('result')).toBeDisabled();
    change('merge', 'release_gate');
    expect(field('pulls')).toHaveValue('all');
    expect(field('pulls')).toBeDisabled();
    fireEvent.click(field('save'));
    expect(await screen.findByTestId('merge-rules.saved')).toBeInTheDocument();
    expect(saves()).toEqual([
      {
        repo: 'example-org/agent',
        base: 'main',
        merge_after: 'release_gate',
        pulls: 'all',
        repair_ignores: false,
        verified_rows: false,
        database_notice: false,
        merge_result: false,
      },
    ]);
    expect(field('row')).toHaveTextContent('After the release gate');
  });

  it('says a refused save and keeps the choices', async () => {
    await page({
      save: () => {
        throw new HubError('params_invalid', 400, { pointers: ['/base'] });
      },
    });
    await screen.findByTestId('merge-rules.form');
    change('base', 'staging');
    change('merge', 'review1');
    fireEvent.click(field('save'));
    expect(await screen.findByTestId('merge-rules.failed')).toHaveAttribute('data-code', 'params_invalid');
    expect(field('base')).toHaveValue('staging');
    expect(field('merge')).toHaveValue('review1');
    expect(screen.queryByTestId('merge-rules.saved')).toBeNull();
  });

  it('searches and orders every rule', async () => {
    const rules = Array.from({ length: 12 }, (_, index) => ({
      ...RULE,
      base: `base-${index}`,
      set_at: `2026-12-${10 + index}T12:00:00.000Z`,
    }));
    await page({ read: () => ({ ...ANSWER, rules, total: 12 }) });
    expect(await screen.findAllByTestId('merge-rules.row')).toHaveLength(12);
    expect(screen.getAllByTestId('merge-rules.row')[0]).toHaveTextContent('base-0');
    change('all.sort', 'newest');
    expect(screen.getAllByTestId('merge-rules.row')[0]).toHaveTextContent('base-11');
    fireEvent.change(screen.getByRole('searchbox'), { target: { value: 'base-7' } });
    await waitFor(() => expect(screen.getAllByTestId('merge-rules.row')).toHaveLength(1));
    expect(field('row')).toHaveTextContent('base-7');
  });

  it('says that no rule is set', async () => {
    await page({ read: () => ({ ...ANSWER, rules: [], total: 0 }) });
    expect(await screen.findByTestId('merge-rules.none')).toBeInTheDocument();
    expect(field('form')).toBeInTheDocument();
  });

  it('has no form for a member', async () => {
    await page({ member: true });
    expect(await screen.findByTestId('merge-rules.row')).toBeInTheDocument();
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
    expect(await screen.findByTestId('merge-rules.row')).toBeInTheDocument();
  });
});

describe('the page "When the hub merges"', () => {
  it('reads and shows ten rules and leads to every one of them', async () => {
    const rules = Array.from({ length: 10 }, (_, index) => ({ ...RULE, base: `base-${index}` }));
    const { t } = await page({ landing: true, read: () => ({ ...ANSWER, rules, total: 12 }) });
    expect(await screen.findAllByTestId('merge-rules.table.row')).toHaveLength(10);
    // never the whole list
    const reads = t.client.of(`GET /v1/orgs/${t.org}/merge-rules`).map((call) => call.target);
    expect(reads).toEqual([`/v1/orgs/${t.org}/merge-rules?limit=10`]);
    expect(field('table.card.count')).toHaveTextContent('12');
    expect(field('overview.show-all')).toHaveTextContent('Show all 12');
    expect(field('overview.show-all')).toHaveAttribute('href', `/o/${t.org}/settings/merge-rules/all`);
    expect(screen.queryByTestId('merge-rules.form')).toBeNull();
  });

  it('leads an admin to the form', async () => {
    await page({ landing: true });
    await screen.findByTestId('merge-rules.table');
    expect(screen.queryByTestId('merge-rules.overview.show-all')).toBeNull();
    fireEvent.click(field('set'));
    expect(await screen.findByTestId('merge-rules.form')).toBeInTheDocument();
  });

  it('is read-only for a member', async () => {
    await page({ landing: true, member: true });
    expect(await screen.findByTestId('merge-rules.readonly')).toBeInTheDocument();
    expect(field('table')).toHaveTextContent('example-org/agent');
    expect(screen.queryByTestId('merge-rules.set')).toBeNull();
  });

  it('says a failed read', async () => {
    await page({
      landing: true,
      read: () => {
        throw new HubError('unavailable', 503);
      },
    });
    expect(await screen.findByTestId('merge-rules.load-failed')).toHaveAttribute('data-code', 'unavailable');
  });
});

describe('the core read of the rules', () => {
  it('refuses an answer outside the contract', async () => {
    const t = await taskWorld();
    const answers: unknown[] = [
      null,
      { rules: [], total: 0 },
      { rules: [], repos: [] },
      { rules: 'x', total: 0, repos: [] },
      { rules: [], total: 0, repos: [1] },
      { rules: [{ ...RULE, merge_after: 'review2' }], total: 1, repos: [] },
      { rules: [{ ...RULE, pulls: 'nobody' }], total: 1, repos: [] },
      { rules: [{ ...RULE, set_at: null }], total: 1, repos: [] },
      { rules: [{ ...RULE, repair_ignores: 'on' }], total: 1, repos: [] },
      { rules: [{ ...RULE, verified_rows: 'on' }], total: 1, repos: [] },
      { rules: [{ ...RULE, database_notice: 'on' }], total: 1, repos: [] },
      { rules: [{ ...RULE, merge_result: 'on' }], total: 1, repos: [] },
    ];
    for (const answer of answers) {
      t.client.on(`GET /v1/orgs/${t.org}/merge-rules`, () => answer);
      await expect(loadMergeRules(t.context, t.org)).rejects.toThrow('response_invalid');
    }
  });
});

/** The card of one organization, then of another. */
function Switching({ from, to }: { readonly from: string; readonly to: string }) {
  const [org, setOrg] = useState(from);
  return (
    <>
      <button type="button" onClick={() => setOrg(to)} data-testid="switch" />
      <ReleaseBranchesCard org={org} admin />
    </>
  );
}

describe('the release branches', () => {
  const part = (name: string) => screen.getByTestId(`release-branches.${name}`);
  const sent = (t: Awaited<ReturnType<typeof page>>['t']) =>
    t.client.of(`PUT /v1/orgs/${t.org}/release-branches`).map((call) => call.body);

  it('shows the stored list and saves the whole of it', async () => {
    const { t } = await page({ landing: true });
    expect(await screen.findByTestId('release-branches.stored')).toHaveTextContent('main, master, staging');
    expect(part('names')).toHaveValue('main, master, staging');
    fireEvent.change(part('names'), { target: { value: ' main,trunk  staging ' } });
    fireEvent.click(part('save'));
    expect(await screen.findByTestId('release-branches.saved')).toBeInTheDocument();
    expect(sent(t)).toEqual([{ branches: ['main', 'trunk', 'staging'] }]);
    expect(part('stored')).toHaveTextContent('main, trunk, staging');
  });

  it('saves an empty list only once it is confirmed and says what still counts', async () => {
    const { t } = await page({ landing: true });
    await screen.findByTestId('release-branches.form');
    expect(screen.queryByTestId('release-branches.empty')).toBeNull();
    fireEvent.change(part('names'), { target: { value: ' , ' } });
    expect(part('save')).toBeDisabled();
    fireEvent.click(part('empty'));
    // another line asks again
    fireEvent.change(part('names'), { target: { value: '' } });
    expect(part('empty')).not.toBeChecked();
    fireEvent.click(part('empty'));
    fireEvent.click(part('save'));
    expect(await screen.findByTestId('release-branches.none')).toBeInTheDocument();
    expect(sent(t)).toEqual([{ branches: [] }]);
  });

  it('says a refused save and keeps the line', async () => {
    await page({
      landing: true,
      saveReleases: () => {
        throw new HubError('params_invalid', 400, { pointers: ['/branches/1'] });
      },
    });
    await screen.findByTestId('release-branches.form');
    fireEvent.change(part('names'), { target: { value: 'main, MAIN' } });
    fireEvent.click(part('save'));
    expect(await screen.findByTestId('release-branches.failed')).toHaveAttribute('data-code', 'params_invalid');
    expect(part('names')).toHaveValue('main, MAIN');
  });

  it('keeps the list of another organization when a save of the first one ends late', async () => {
    const t = await taskWorld();
    const other = '0190f000-0000-7000-8000-0000000000b2';
    let release: () => void = () => undefined;
    const held = new Promise<void>((resolve) => (release = resolve));
    t.client.on(`GET /v1/orgs/${t.org}/release-branches`, () => RELEASES);
    t.client.on(`GET /v1/orgs/${other}/release-branches`, () => ({ ...RELEASES, branches: ['trunk'] }));
    t.client.on(`PUT /v1/orgs/${t.org}/release-branches`, async (body) => {
      await held;
      return { ...RELEASES, ...(body as object) };
    });
    mount(t, [{ path: '/', element: <Switching from={t.org} to={other} /> }], '/');
    await screen.findByTestId('release-branches.form');
    fireEvent.change(part('names'), { target: { value: 'main' } });
    fireEvent.click(part('save'));
    fireEvent.click(screen.getByTestId('switch'));
    expect(await screen.findByTestId('release-branches.stored')).toHaveTextContent('trunk');
    await act(async () => {
      release();
      await new Promise<void>((resolve) => setTimeout(resolve, 0));
    });
    expect(sent(t)).toEqual([{ branches: ['main'] }]);
    expect(part('stored')).toHaveTextContent('trunk');
    expect(part('names')).toHaveValue('trunk');
    expect(screen.queryByTestId('release-branches.saved')).toBeNull();
  });

  it('is read-only for a member', async () => {
    await page({ landing: true, member: true });
    expect(await screen.findByTestId('release-branches.readonly')).toBeInTheDocument();
    expect(screen.queryByTestId('release-branches.form')).toBeNull();
  });

  it('says that every branch counts without a setting, and stores no empty list with one click', async () => {
    const { t } = await page({ landing: true, releases: () => MISSING });
    expect(await screen.findByTestId('release-branches.missing')).toBeInTheDocument();
    expect(part('names')).toHaveValue('');
    expect(part('save')).toBeDisabled();
    fireEvent.submit(part('form'));
    expect(part('missing')).toBeInTheDocument();
    expect(sent(t)).toEqual([]);
    fireEvent.click(part('empty'));
    fireEvent.click(part('save'));
    expect(await screen.findByTestId('release-branches.none')).toBeInTheDocument();
    expect(sent(t)).toEqual([{ branches: [] }]);
  });

  it('says a failed read and reads again', async () => {
    let reads = 0;
    await page({
      landing: true,
      releases: () => {
        reads += 1;
        if (reads === 1) throw new HubError('unavailable', 503);
        return RELEASES;
      },
    });
    expect(await screen.findByTestId('release-branches.load-failed')).toHaveAttribute('data-code', 'unavailable');
    // what is stored is not known: there is nothing to save
    expect(screen.queryByTestId('release-branches.form')).toBeNull();
    fireEvent.click(part('reload'));
    expect(await screen.findByTestId('release-branches.stored')).toBeInTheDocument();
  });

  it.each([null, {}, { ...RELEASES, branches: [1] }, { ...RELEASES, branches: null }, { ...RELEASES, set_at: null }])(
    'refuses the answer %j outside the contract',
    async (answer) => {
      const t = await taskWorld({ member: false });
      t.client.on(`GET /v1/orgs/${t.org}/release-branches`, () => answer);
      await expect(loadReleaseBranches(t.context, t.org)).rejects.toThrow('response_invalid');
    },
  );
});
