// The one overview of the tasks at the top of the start page (06-web.md section 4.0, `core/attention/tiles.ts`): over
// every organization of the user and every workgroup they read, one set of tiles with one way of counting – "Needs a
// decision", "No agent" (of which stuck), "Running", their sum "open", and beside them "Finished today". A tile is a
// switch: the list right below shows exactly its tasks of this org (`?show=`), and the other organizations whose tasks
// it counts are named, each a link to the same tile there. In the head the link to the dashboard of all tasks and the
// switch "By situation | By person" (section 4.0a) of the same overview. "Needs a decision" also counts the user's
// subscriptions that need their owner (`requests`, 2026-12-01); the sum "open" counts only tasks.
//
// The counters of the shown org follow its live channel (`useSummary`, after every batch of `attention` frames and
// every reconnect); those of the other orgs are loaded when shown, after every reconnect and every `OTHER_ORGS_MS`
// (the live channel runs for one org at a time, 03-api.md section 5).
import { useEffect, useMemo } from 'react';
import { Link } from 'react-router-dom';
import { meOrgs } from '../../../core/account/session';
import { refreshSummary } from '../../../core/attention/load';
import { OPEN_TILES, openCount, TILE_FIELD, type Tile, tileCounts } from '../../../core/attention/tiles';
import { formatNumber } from '../../../core/i18n';
import { orgEntry } from '../../../core/store/slices/orgs';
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

function GroupSwitch({ by, onChange }: { readonly by: GroupBy; readonly onChange: (by: GroupBy) => void }) {
  const { t } = useI18n();
  return (
    <div
      role="group"
      aria-label={t('mainagent.switch.label')}
      className="flex self-start rounded border border-gray-300"
      data-testid="agents.switch"
      data-by={by}
    >
      {(['situation', 'person'] as const).map((value) => (
        <button
          key={value}
          type="button"
          className={`min-h-11 px-4 text-sm ${by === value ? 'bg-blue-700 text-white' : 'text-gray-800'}`}
          aria-pressed={by === value}
          onClick={() => onChange(value)}
          data-testid={`agents.switch.${value}`}
        >
          {t(`mainagent.switch.${value}`)}
        </button>
      ))}
    </div>
  );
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
    <button
      type="button"
      className={`flex min-h-11 w-full flex-row items-center gap-3 rounded border px-3 py-2 text-left sm:flex-col sm:items-start sm:gap-0 ${
        pressed ? 'border-blue-700 bg-blue-50' : 'border-gray-200 hover:border-blue-700'
      }`}
      aria-pressed={pressed}
      onClick={() => onShow(name)}
      data-testid={`overview.count.${name}`}
      data-count={count ?? ''}
    >
      <span className="min-w-10 text-3xl font-semibold" data-testid="overview.count.value">
        {count === null ? '–' : formatNumber(count, locale)}
      </span>
      <span className="flex flex-col">
        <span className="font-medium">{t(`attention.overview.${name}`)}</span>
        <span className="text-sm text-gray-700">{t(`attention.overview.hint.${name}`)}</span>
        {note !== undefined && (
          <span className="text-sm text-gray-700" data-testid={`overview.count.${name}.note`}>
            {note}
          </span>
        )}
      </span>
    </button>
  );
}

export interface OverviewProps {
  /** The shown org (its counters are kept live by the page). */
  readonly org: string;
  /** The tile whose tasks are shown. */
  readonly show: Tile;
  readonly onShow: (show: Tile) => void;
  readonly by: GroupBy;
  readonly onBy: (by: GroupBy) => void;
  /** The user's subscriptions that need their owner: counted in "Needs a decision", not in the sum of the open tasks. */
  readonly requests?: number;
}

export function Overview({ org, show, onShow, by, onBy, requests = 0 }: OverviewProps) {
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
  // the other orgs whose counters are known; by person (the list shows the people of this org) named for the open tasks
  const elsewhere = others
    .filter((other) => other in summaries)
    .map((other) => {
      const summary = summaries[other]!;
      return { org: other, count: by === 'person' ? openCount(summary) : summary[TILE_FIELD[show]] };
    })
    .filter((item) => item.count > 0);
  const stuck =
    counts !== null && counts.blocked > 0
      ? t('attention.overview.stuck', { count: formatNumber(counts.blocked, locale) })
      : undefined;
  const pressed = (name: Tile) => by === 'situation' && show === name;
  return (
    <section className="flex flex-col gap-3" aria-labelledby="home-overview-title" data-testid="overview">
      <div className="flex flex-wrap items-start justify-between gap-x-4 gap-y-2">
        <div className="flex flex-col">
          <h1 id="home-overview-title" className="text-xl font-semibold">
            {t('attention.overview.label')}
          </h1>
          <p className="text-sm text-gray-700" data-testid="overview.total" data-count={counts?.open ?? ''}>
            {counts === null
              ? t('attention.overview.scope')
              : t('attention.overview.total', { count: formatNumber(counts.open, locale) })}
          </p>
        </div>
        {/* the task dashboard with every task of every organization, one click away (ADR-108) */}
        <Link
          className="flex min-h-11 items-center text-sm text-blue-800 underline"
          to={`/o/${encodeURIComponent(org)}/tasks`}
          data-testid="home.dashboard"
        >
          {t('home.dashboard')}
        </Link>
      </div>
      <div className="grid grid-cols-1 gap-2 sm:grid-cols-4" data-testid="overview.counts">
        <ul
          className="grid grid-cols-1 gap-2 sm:col-span-3 sm:grid-cols-3"
          aria-label={t('attention.overview.open')}
          data-testid="overview.open"
        >
          {OPEN_TILES.map((name) => (
            <li key={name} className="flex">
              <TileButton
                name={name}
                count={counts === null ? null : counts[name] + (name === 'waiting' ? requests : 0)}
                pressed={pressed(name)}
                onShow={onShow}
                note={name === 'no_agent' ? stuck : undefined}
              />
            </li>
          ))}
        </ul>
        <div className="flex border-t border-gray-200 pt-2 sm:border-l sm:border-t-0 sm:pl-2 sm:pt-0">
          <TileButton name="done" count={counts?.done ?? null} pressed={pressed('done')} onShow={onShow} />
        </div>
      </div>
      <GroupSwitch by={by} onChange={onBy} />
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
