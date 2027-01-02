// Volume gate (ADR-086 §4): the open pull request overview of the volume org and its setting (ADR-1516), since the
// owner's decision of 2026-12-19 the landing page of the one entry "Pull Requests". The seed gives the volume org a
// setting of the most repositories it may hold (`pull_overview` of `scripts/hub_test_volume.py`), and the lane runs no
// GitHub reader, so most repositories are uncounted: the landing page with its bars per responsible person (ADR-1516
// section 16), which add up to its total and span their card at every width, and its chart over time (section 17), the
// sub-page with the whole
// table, the open pull requests of the first repository (the core repository, whose read the seed keeps current: more
// than one page), the former addresses that lead there and the setting page with the long list, beside the org's
// membership, workgroups and devices at volume.
// The hubs of the end-to-end suites run with every feature on, so `/o/:org/pulls` is the overview of ADR-1516 section 15
// (the feature `pulls_one_page`): figures that lead to the lists, no pull request itself. Every repository the hub
// counts stands at `/o/:org/pulls/repos` (`list:open-pulls.all`) and every open pull request of them at
// `/o/:org/pulls/open` (`list:open-pulls.every`, `list:open-pulls.every.release`).
// The tests run in this order in the project's one worker.
import { expect } from '@playwright/test';
import { layoutProblems } from '../helpers/layout-checks.ts';
import { orgPath, test } from './fixtures.ts';
import { openView, type ViewSpec } from './views.ts';

export const COVERS = [
  'route:/o/:org/pulls',
  'route:/o/:org/pulls/open',
  'route:/o/:org/pulls/repos',
  'list:open-pulls.all',
  'route:/o/:org/pulls/repos/:owner/:name',
  'list:open-pulls.every',
  'list:open-pulls.every.release',
  'route:/o/:org/open-pulls',
  'route:/o/:org/open-pulls/all',
  'route:/o/:org/settings/pull-overview',
  'route:/o/:org/settings/merge-rules',
  'route:/o/:org/settings/merge-rules/all',
  'list:merge-rules',
];

/** Both filters of the one page on "All": without them the page starts with the reader's own pull requests older than 24
 *  hours (ADR-1516 section 9), and the gate would measure a part of the volume. The list pages have no
 *  defaults. */
const EVERYTHING = '?person=all&age=all';

const landing: Pick<ViewSpec, 'primary' | 'ready'> = {
  primary: (page) => page.getByTestId('open-pulls.title'),
  // the hub's stored figures are there
  ready: (page) => page.locator('[data-testid="pulls.one.figures"][data-counted="true"]'),
};

const all: Pick<ViewSpec, 'primary' | 'ready'> = {
  primary: (page) => page.getByTestId('open-pulls.all.back'),
  ready: (page) => page.getByTestId('open-pulls.all.row').first(),
};

/** The finding on the bell of the header alone (`ui/shell/bell/Bell.tsx`), which is no part of these pages. */
const BELL = 'label-content-name-mismatch (serious): .max-md\\:hidden';

test('route:/o/:org/pulls', async ({ volume }, info) => {
  await openView(volume, info, {
    id: 'route:/o/:org/pulls',
    path: orgPath(volume.data, `/pulls${EVERYTHING}`),
    ...landing,
  });
  // figures only, no pull request; the seed's two open release pull requests are the core repository's, and they are in
  // no other figure (ADR-1516 section 18), so the card "Who acts next" has no entry for them
  const page = volume.page;
  const next = page.getByTestId('pulls.one.next').locator('[data-testid="pulls.count"]');
  await expect(next).toHaveCount(6);
  await expect(page.getByTestId('pulls.one.next').locator('[data-id="release"]')).toHaveCount(0);
  const releases = page.getByTestId('pulls.one.kinds').locator('[data-testid="pulls.count"][data-id="release"]');
  await expect(releases).toHaveAttribute('data-count', '2');
  await expect(page.getByTestId('pulls.every.row')).toHaveCount(0);
  await expect(page.getByTestId('pulls.item')).toHaveCount(0);
  // the bars add up to the one total: those linked to the big task alone, since the two release pull requests without a
  // task do not count
  const bars = page.getByTestId('pulls.one.bar');
  await expect(bars).toHaveCount(1);
  await expect(bars.first()).not.toHaveAttribute('data-person', 'none');
  const count = (await bars.first().getAttribute('data-count'))!;
  await expect(page.getByTestId('pulls.one.total')).toHaveAttribute('data-count', count);
  // the chart over time stands below the bars once the hub counted the past (section 17)
  const history = page.getByTestId('open-pulls.history');
  await expect(history).toHaveAttribute('data-state', 'ready', { timeout: 60_000 });
  // the chart library draws on a wide screen only, below it an SVG (`ui/charts/Chart.tsx`)
  const plot = history.locator('.uplot, [data-testid="monitoring.chart.sparkline"] svg').first();
  await expect(plot).toBeVisible();
  // on a phone, a tablet and a desktop the bars span their card, each with its number inside it (ADR-3757)
  const before = page.viewportSize()!;
  for (const width of [360, 735, 1280]) {
    await page.setViewportSize({ width, height: before.height });
    await expect(async () => {
      const card = (await page.getByTestId('pulls.one.bars').boundingBox())!;
      for (const box of await Promise.all([bars.first().boundingBox(), bars.last().boundingBox()])) {
        expect(Math.abs(box!.x - card.x - (card.x + card.width - box!.x - box!.width))).toBeLessThanOrEqual(2);
        expect(box!.width).toBeGreaterThan(card.width - 48);
      }
      const number = (await bars.first().locator('.tabular-nums').boundingBox())!;
      expect(number.x + number.width).toBeLessThanOrEqual(card.x + card.width);
      // the chart spans the page as the bars do, below them and with a readable height (ADR-3670)
      const chart = (await history.boundingBox())!;
      const line = (await plot.boundingBox())!;
      expect(line.y).toBeGreaterThan(card.y + card.height);
      expect(line.width).toBeGreaterThan(chart.width - 48);
      expect(line.height).toBeGreaterThanOrEqual(width < 861 ? 64 : 120);
    }).toPass();
    // the bell of the header alone is left out: with this seed it shows "99+" and names the exact number
    const found = await layoutProblems(page);
    expect(found.filter((problem) => problem !== BELL)).toEqual([]);
  }
  await page.setViewportSize(before);
});

test('route:/o/:org/pulls/open', async ({ volume }, info) => {
  await openView(volume, info, {
    id: 'route:/o/:org/pulls/open',
    path: orgPath(volume.data, '/pulls/open'),
    primary: (page) => page.getByTestId('pulls.open.back'),
    ready: (page) => page.getByTestId('pulls.every.row').first(),
    also: ['list:open-pulls.every'],
  });
  // the filter "Repository" offers every repository the hub counts, so many that it is a searched field; the bar shows
  // its first filters, the others stand behind "More filters"
  await volume.page.getByTestId('calm.filter.more').click();
  await expect(volume.page.locator('input[data-key="orepo"]')).toHaveCount(1);
});

// the release pull requests are the same page with `?kind=release`: the seed's two
test('list:open-pulls.every.release', async ({ volume }, info) => {
  await openView(volume, info, {
    id: 'list:open-pulls.every.release',
    path: orgPath(volume.data, '/pulls/open?kind=release'),
    primary: (page) => page.getByTestId('pulls.open.back'),
    ready: (page) => page.getByTestId('pulls.every.row').first(),
  });
});

test('route:/o/:org/pulls/repos', async ({ volume }, info) => {
  await openView(volume, info, {
    id: 'route:/o/:org/pulls/repos',
    path: orgPath(volume.data, '/pulls/repos'),
    ...all,
    also: ['list:open-pulls.all'],
  });
});

// the former page of one repository leads to the list of the open pull requests with the repository as its filter
test('route:/o/:org/pulls/repos/:owner/:name', async ({ volume }, info) => {
  await openView(volume, info, {
    id: 'route:/o/:org/pulls/repos/:owner/:name',
    path: orgPath(volume.data, '/pulls/repos/DFXswiss/agent'),
    primary: (page) => page.getByTestId('pulls.open.back'),
    // its open pull requests: the list must show rows (the seed keeps the repository's read current)
    ready: (page) => page.getByTestId('pulls.every.row').first(),
  });
  // the hub's count: of the seed's `core_pulls` every third one is merged, and the seed's two open release pull requests
  // (`develop` -> `staging` and `staging` -> `main`, the newest of all) are not counted and not in this list
  const page = volume.page;
  const pulls = volume.data.counts.core_pulls ?? 0;
  const open = pulls - Math.floor(pulls / 3);
  await expect(page).toHaveURL(/\/pulls\/open\?.*orepo=DFXswiss%2Fagent/);
  await expect(page.getByTestId('pulls.open.total')).toHaveAttribute('data-total', String(open));
  await expect(page.getByTestId('pulls.every.row').first().getByTestId('pulls.every.pull-title')).not.toHaveText(
    /^Release: /,
  );
  await expect(page.getByTestId('pulls.open.empty')).toHaveCount(0);
});

// the former addresses are replaced by the ones above
test('route:/o/:org/open-pulls', async ({ volume }, info) => {
  await openView(volume, info, {
    id: 'route:/o/:org/open-pulls',
    path: orgPath(volume.data, `/open-pulls${EVERYTHING}`),
    ...landing,
  });
});

test('route:/o/:org/open-pulls/all', async ({ volume }, info) => {
  await openView(volume, info, {
    id: 'route:/o/:org/open-pulls/all',
    path: orgPath(volume.data, '/open-pulls/all'),
    ...all,
  });
});

test('route:/o/:org/settings/pull-overview', async ({ volume }, info) => {
  await openView(volume, info, {
    id: 'route:/o/:org/settings/pull-overview',
    path: orgPath(volume.data, '/settings/pull-overview'),
    primary: (page) => page.getByTestId('pull-overview.title'),
    ready: (page) => page.getByTestId('pull-overview.stored'),
  });
});

// when the hub merges (ADR-1153, amendment of 2026-12-26): the most rules an organization may hold (`merge_rules` of the
// seed), ten on the landing page and every one in the full list with the admin's form
test('route:/o/:org/settings/merge-rules', async ({ volume }, info) => {
  await openView(volume, info, {
    id: 'route:/o/:org/settings/merge-rules',
    path: orgPath(volume.data, '/settings/merge-rules'),
    primary: (page) => page.getByTestId('merge-rules.title'),
    ready: (page) => page.getByTestId('merge-rules.table'),
  });
  await expect(volume.page.getByTestId('merge-rules.table')).toContainText('volume-org/volume-repo-0');
  await expect(volume.page.getByTestId('merge-rules.overview.show-all')).toHaveAttribute('data-total', '100');
});

test('route:/o/:org/settings/merge-rules/all', async ({ volume }, info) => {
  await openView(volume, info, {
    id: 'route:/o/:org/settings/merge-rules/all',
    path: orgPath(volume.data, '/settings/merge-rules/all'),
    primary: (page) => page.getByTestId('merge-rules.all.title'),
    ready: (page) => page.getByTestId('merge-rules.row').first(),
    also: ['list:merge-rules'],
  });
});
