// The start page's one overview of all tasks (06-web.md section 4.0, `core/attention/tiles.ts`): the three open-task
// buckets, whose sum is every open task, and "Finished today" beside them. A tile selects the one list immediately
// below; the same tiles remain visible in the person view and return to the situation view when selected. The user's
// subscriptions that need their owner count in "Needs a decision", but not in the open-task sum.
//
// The shown org follows its live channel. Other orgs are refreshed when shown, after reconnects and every
// `OTHER_ORGS_MS` because the live channel runs for one org at a time (03-api.md section 5).
import { useEffect, useMemo } from 'react';
import { Link } from 'react-router-dom';
import { meOrgs } from '../../../core/account/session';
import { refreshSummary } from '../../../core/attention/load';
import { OPEN_TILES, openCount, TILE_FIELD, type Tile, tileCounts } from '../../../core/attention/tiles';
import { formatNumber } from '../../../core/i18n';
import { orgEntry } from '../../../core/store/slices/orgs';
import { KpiButton } from '../../design/KpiToggle';
import { useLiveReload } from '../../hooks/useLiveReload';
import { useStore } from '../../hooks/useStore';
import { useI18n } from '../../i18n';
import { useAppEnv } from '../../shell/context';
import { useDirectory } from '../tasks/hooks';
import { useSummary } from './hooks';

/** The counters of the other orgs are loaded again this often. */
export const OTHER_ORGS_MS = 30_000;

/** The grouping of the list below the overview (`?by=person`; anything else is "by situation"). */
export type GroupBy = 'situation' | 'person';

/** Every org of the user, the shown one first. */
export function useOrgs(org: string): readonly string[] {
  const { app } = useAppEnv();
  const profile = useStore((state) => state.me.profile, app.store);
  return useMemo(
    () => [org, ...meOrgs(profile).map((item) => item.org_id)].filter((id, at, all) => all.indexOf(id) === at),
    [org, profile],
  );
}

function OrgName({ org }: { readonly org: string }) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const verified = useStore((state) => orgEntry(state.orgs, org).log !== null, app.store);
  const directory = useDirectory(org, verified);
  return <>{directory.orgName ?? t('attention.overview.org.unnamed')}</>;
}

interface TileButtonProps {
  readonly name: Tile;
  readonly count: number | null;
  readonly pressed: boolean;
  readonly onShow: (show: Tile) => void;
  readonly note?: string | undefined;
}

function TileButton({ name, count, pressed, onShow, note }: TileButtonProps) {
  const { t, locale } = useI18n();
  return (
    <KpiButton
      variant="tile"
      active={pressed}
      onClick={() => onShow(name)}
      testId={`overview.count.${name}`}
      dataCount={count ?? ''}
    >
      <b data-testid="overview.count.value">{count === null ? '–' : formatNumber(count, locale)}</b>
      <span>{t(`attention.overview.${name}`)}</span>
      <span>{t(`attention.overview.hint.${name}`)}</span>
      {note !== undefined && <span data-testid={`overview.count.${name}.note`}>{note}</span>}
    </KpiButton>
  );
}

export interface OverviewProps {
  /** The shown org (its counters are kept live by the page). */
  readonly org: string;
  /** The tile whose tasks are shown. */
  readonly show: Tile;
  readonly onShow: (show: Tile) => void;
  readonly by: GroupBy;
  /** The user's subscriptions that need their owner: counted in "Needs a decision", not in the sum of the open tasks. */
  readonly requests?: number;
}

export function Overview({ org, show, onShow, by, requests = 0 }: OverviewProps) {
  const { app } = useAppEnv();
  const { t, locale } = useI18n();
  const orgs = useOrgs(org);
  const others = useMemo(() => orgs.slice(1), [orgs]);
  const summaries = useStore((state) => state.attention.summaries, app.store);
  useSummary(org);
  useEffect(() => {
    const load = () => {
      for (const other of others) refreshSummary(app.tasks, other);
    };
    load();
    const timer = setInterval(load, OTHER_ORGS_MS);
    return () => clearInterval(timer);
  }, [app, others]);
  useLiveReload(app.store, () => {
    for (const other of others) refreshSummary(app.tasks, other);
  });
  const counts = tileCounts(orgs, summaries);
  // The person list is for this org, so another org is named with all of its open tasks in that view.
  const elsewhere = others
    .filter((other) => other in summaries)
    .map((other) => {
      const summary = summaries[other]!;
      return { org: other, count: by === 'person' ? openCount(summary) : summary[TILE_FIELD[show]] };
    })
    .filter((item) => item.count > 0);
  const pressed = (name: Tile) => by === 'situation' && show === name;

  return (
    <section className="flex flex-col gap-3" aria-labelledby="home-overview-title" data-testid="overview">
      <div className="flex flex-wrap items-start justify-between gap-x-4 gap-y-2">
        <div className="flex flex-col">
          <h2 id="home-overview-title" className="text-xl font-semibold">
            {t('attention.overview.label')}
          </h2>
          <p className="text-sm text-gray-700" data-testid="overview.total" data-count={counts?.open ?? ''}>
            {counts === null
              ? t('attention.overview.scope')
              : t('attention.overview.total', { count: formatNumber(counts.open, locale) })}
          </p>
        </div>
        <Link
          className="flex min-h-11 items-center text-sm text-blue-800 underline"
          to={`/o/${encodeURIComponent(org)}/tasks`}
          data-testid="home.dashboard"
        >
          {t('home.dashboard')}
        </Link>
      </div>
      <div role="group" aria-label={t('attention.overview.label')} className="dw-kpis" data-testid="overview.counts">
        <div className="contents" role="group" aria-label={t('attention.overview.open')} data-testid="overview.open">
          {OPEN_TILES.map((name) => (
            <TileButton
              key={name}
              name={name}
              count={counts === null ? null : counts[name] + (name === 'waiting' ? requests : 0)}
              pressed={pressed(name)}
              onShow={onShow}
              note={name === 'no_agent' ? stuck : undefined}
            />
          ))}
        </div>
        <TileButton name="done" count={counts?.done ?? null} pressed={pressed('done')} onShow={onShow} />
      </div>
      {elsewhere.length > 0 && (
        <ul className="flex flex-col text-sm" data-testid="overview.elsewhere">
          {elsewhere.map((item) => (
            <li key={item.org}>
              <Link
                className="flex min-h-11 items-center gap-1 underline"
                to={
                  by === 'person'
                    ? `/o/${encodeURIComponent(item.org)}`
                    : `/o/${encodeURIComponent(item.org)}?show=${show}`
                }
                data-testid="overview.elsewhere.org"
                data-org={item.org}
                data-count={item.count}
              >
                {t('attention.overview.other', { count: formatNumber(item.count, locale) })}: <OrgName org={item.org} />
              </Link>
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}
