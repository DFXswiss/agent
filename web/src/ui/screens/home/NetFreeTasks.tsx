// The overview of the tasks on the start page of net free (06-web.md section 4.0, ADR-1189 addendum 2026-12-15; the
// owner: "die übersicht über die tasks fehlt, die muss wieder hin, aber ohne einzelne tasks"): the summary of the
// situation view of before (`Overview.tsx`) as figures only, no task and no list.
//
// - The heading "All tasks" and, in its line, the sentence with the hub's number of every open task over every
//   organization of the user ("45 open – across all your organizations and workgroups", as on the page of before);
// - the first five of the six situations that need a person (`START_TILES`) as the figures of the building block
//   `Overview` of `ui/calm`: with the figure "Net free (DFX Workspace)" above them the page opens with six figures
//   (ADR-796 C14, `OVERVIEW_FIGURES`); the sixth, "Result ready", leads the other situations and "Finished today"
//   behind the one quiet control "More situations" (`START_MORE`), each with what it means, in the list of the page of
//   before (`MoreTiles`) – no situation is left out;
// - every number is a link to the sub-page of its situation (`/o/:org/situation?show=<tile>`), where its tasks are
//   listed; the number itself says the situation's name to a screen reader.
//
// Every number is the hub's, from the route the page of before read for its tiles (`GET /v1/me/attention/summary`,
// `useAcross`, kept current as there), shown by `tileCount` as there: "Needs a decision" with the hub's number of the
// user's subscriptions that need their owner (`subscription_requests`); nothing is counted in the browser.
import { useId } from 'react';
import { Link } from 'react-router-dom';
import { type Tile, tileCount } from '../../../core/attention/tiles';
import { formatNumber } from '../../../core/i18n';
import { Disclosure } from '../../calm/Disclosure';
import { Overview as CalmOverview, OVERVIEW_FIGURES } from '../../calm/Overview';
import { useI18n } from '../../i18n';
import { MORE_TILES, MoreTiles, SUMMARY_TILES, useAcross } from './Overview';

/** The situations the start page of net free shows as figures: as many of the summary of the situation view as fit
 *  beside the one figure of net free into the six of a summary (C14) – the first five, in their order. */
export const START_TILES: readonly Tile[] = SUMMARY_TILES.slice(0, OVERVIEW_FIGURES - 1);
/** The situations behind "More situations" on the start page of net free: the ones of the summary left out first, then
 *  the other situations and "Finished today" as on the page of before. */
export const START_MORE: readonly Tile[] = [...SUMMARY_TILES.slice(OVERVIEW_FIGURES - 1), ...MORE_TILES];

/** The number of a situation as the link to its sub-page; '–' while the hub's counters are not there. */
function TileLink({ org, name, count }: { readonly org: string; readonly name: Tile; readonly count: number | null }) {
  const { t, locale } = useI18n();
  const shown = count === null ? '–' : formatNumber(count, locale);
  return (
    <Link
      className="-my-1 inline-flex min-h-11 min-w-11 items-center rounded px-2 underline decoration-gray-400 underline-offset-4"
      to={`/o/${encodeURIComponent(org)}/situation?show=${name}`}
      aria-label={`${t(`attention.overview.${name}`)}: ${shown}`}
      data-testid="home.netfree.tasks.link"
      data-tile={name}
      data-count={count ?? ''}
    >
      {shown}
    </Link>
  );
}

export function NetFreeTasks({ org }: { readonly org: string }) {
  const { t, locale } = useI18n();
  const titleId = useId();
  const across = useAcross();
  const counts = across?.total ?? null;
  const requests = across?.subscription_requests ?? 0;
  const link = (name: Tile) => <TileLink org={org} name={name} count={tileCount(name, counts, requests)} />;
  return (
    <section className="flex min-w-0 flex-col gap-2" aria-labelledby={titleId} data-testid="home.netfree.tasks">
      <div className="flex min-w-0 flex-wrap items-baseline gap-x-3">
        <h2 id={titleId} className="text-lg font-semibold">
          {t('attention.overview.label')}
        </h2>
        <p
          className="text-sm text-gray-700"
          data-testid="home.netfree.tasks.total"
          data-count={counts?.open_total ?? ''}
        >
          {counts === null
            ? t('attention.overview.scope')
            : t('attention.overview.total', { count: formatNumber(counts.open_total, locale) })}
        </p>
      </div>
      <CalmOverview
        testId="home.netfree.tasks.overview"
        figures={START_TILES.map((name) => ({ id: name, label: t(`attention.overview.${name}`), value: link(name) }))}
      />
      <div className="flex min-w-0 flex-wrap items-center gap-x-4 gap-y-1">
        <Disclosure inline summary={t('attention.overview.more')} testId="home.netfree.tasks.more">
          <MoreTiles tiles={START_MORE} value={link} />
        </Disclosure>
      </div>
    </section>
  );
}
