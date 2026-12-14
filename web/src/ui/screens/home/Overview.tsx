// The one overview of the tasks at the top of the start page (06-web.md section 4.0, `core/attention/tiles.ts`): over
// every organization of the user and every workgroup they read, one set of tiles with one way of counting – one per
// situation of the open tasks (HOT-53), their sum "open", and beside them "Finished today". A tile is a
// switch: the list right below shows exactly its tasks of this org (`?show=`), and the other organizations whose tasks
// it counts are named, each a link to the same tile there. In the head the link to the dashboard of all tasks, while
// the hub has work management on the link to the same dashboard grouped by responsible person with only the open tasks
// (section 5.1a: every open task, also one without an agent), and the switch "By situation | By person" (section 4.0a:
// the open main agents per owner) of the same overview. "Needs a decision" also counts the user's
// subscriptions that need their owner (`requests`, 2026-12-01); the sum "open" counts only tasks.
//
// Every number is the hub's (`GET /v1/me/attention/summary`, HOME-TOTALS, rule E-58: the sums over the orgs,
// `open_total` and each org's counters); the overview shows them and adds nothing up but the subscriptions above.
// They are loaded when shown, after every batch of `attention` frames of the shown org's live channel, after every
// reconnect and every `OTHER_ORGS_MS` for the other orgs (the live channel runs for one org at a time, 03-api.md
// section 5) – at most once a second (`refreshAcross`).
import { useEffect } from 'react';
import { Link } from 'react-router-dom';
import { refreshAcross } from '../../../core/attention/load';
import { OPEN_TILES, TILE_FIELD, type Tile } from '../../../core/attention/tiles';
import { formatNumber } from '../../../core/i18n';
import { orgEntry } from '../../../core/store/slices/orgs';
import { PERSON } from '../../../core/tasks/people';
import { workManagementOn } from '../../../core/work/features';
import { useLiveReload } from '../../hooks/useLiveReload';
import { useStore } from '../../hooks/useStore';
import { useI18n } from '../../i18n';
import { ToggleGroup } from '../../responsive/ToggleGroup';
import { useAppEnv } from '../../shell/context';
import { useDirectory } from '../tasks/hooks';

/** The counters of the other orgs are loaded again this often. */
export const OTHER_ORGS_MS = 30_000;

/** The grouping of the list below the overview (`?by=person`; anything else is "by situation"). */
export type GroupBy = 'situation' | 'person';

function OrgName({ org }: { readonly org: string }) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const verified = useStore((state) => orgEntry(state.orgs, org).log !== null, app.store);
  const directory = useDirectory(org, verified);
  return <>{directory.orgName ?? t('attention.overview.org.unnamed')}</>;
}

const GROUP_BYS: readonly GroupBy[] = ['situation', 'person'];

function GroupSwitch({ by, onChange }: { readonly by: GroupBy; readonly onChange: (by: GroupBy) => void }) {
  const { t } = useI18n();
  return (
    <ToggleGroup
      value={by}
      values={GROUP_BYS}
      label={t('mainagent.switch.label')}
      text={(value) => t(`mainagent.switch.${value}`)}
      onChange={onChange}
      testId="agents.switch"
      data={{ 'data-by': by }}
    />
  );
}

interface TileButtonProps {
  readonly name: Tile;
  readonly count: number | null;
  readonly pressed: boolean;
  readonly onShow: (show: Tile) => void;
}

function TileButton({ name, count, pressed, onShow }: TileButtonProps) {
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
  const across = useStore((state) => state.attention.across, app.store);
  const people = useStore(workManagementOn, app.store);
  const changes = useStore((state) => state.attention.changes, app.store);
  useEffect(() => {
    refreshAcross(app.tasks);
  }, [app, changes]);
  useEffect(() => {
    const timer = setInterval(() => refreshAcross(app.tasks), OTHER_ORGS_MS);
    return () => clearInterval(timer);
  }, [app]);
  useLiveReload(app.store, () => refreshAcross(app.tasks));
  const counts = across?.total ?? null;
  // the other orgs with tasks of the tile; by person (the list shows the people of this org) named for the open tasks
  const elsewhere = (across?.orgs ?? [])
    .filter((entry) => entry.org_id !== org)
    .map((entry) => ({
      org: entry.org_id,
      count: by === 'person' ? entry.summary.open_total : entry.summary[TILE_FIELD[show]],
    }))
    .filter((item) => item.count > 0);
  const pressed = (name: Tile) => by === 'situation' && show === name;
  return (
    <section className="flex flex-col gap-3" aria-labelledby="home-overview-title" data-testid="overview">
      <div className="flex flex-wrap items-start justify-between gap-x-4 gap-y-2">
        <div className="flex flex-col">
          <h1 id="home-overview-title" className="text-xl font-semibold">
            {t('attention.overview.label')}
          </h1>
          <p className="text-sm text-gray-700" data-testid="overview.total" data-count={counts?.open_total ?? ''}>
            {counts === null
              ? t('attention.overview.scope')
              : t('attention.overview.total', { count: formatNumber(counts.open_total, locale) })}
          </p>
        </div>
        <div className="flex flex-col items-start">
          {/* the task dashboard with every task of every organization, one click away (ADR-108) */}
          <Link
            className="flex min-h-11 items-center text-sm text-blue-800 underline"
            to={`/o/${encodeURIComponent(org)}/tasks`}
            data-testid="home.dashboard"
          >
            {t('home.dashboard')}
          </Link>
          {/* the same dashboard grouped by responsible person with only the open tasks (06-web.md section 5.1a) */}
          {people && (
            <Link
              className="flex min-h-11 items-center text-sm text-blue-800 underline"
              to={`/o/${encodeURIComponent(org)}/tasks?group=${PERSON}`}
              data-testid="home.dashboard.people"
            >
              {t('home.dashboard.people')}
            </Link>
          )}
        </div>
      </div>
      <div className="grid grid-cols-1 gap-2 sm:grid-cols-4" data-testid="overview.counts">
        <ul
          className="grid grid-cols-1 gap-2 sm:col-span-3 sm:grid-cols-2 lg:grid-cols-4"
          aria-label={t('attention.overview.open')}
          data-testid="overview.open"
        >
          {OPEN_TILES.map((name) => (
            <li key={name} className="flex">
              <TileButton
                name={name}
                count={counts === null ? null : counts[TILE_FIELD[name]] + (name === 'decision' ? requests : 0)}
                pressed={pressed(name)}
                onShow={onShow}
              />
            </li>
          ))}
        </ul>
        <div className="flex border-t border-gray-200 pt-2 sm:border-l sm:border-t-0 sm:pl-2 sm:pt-0">
          <TileButton name="done" count={counts?.closed_since ?? null} pressed={pressed('done')} onShow={onShow} />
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
