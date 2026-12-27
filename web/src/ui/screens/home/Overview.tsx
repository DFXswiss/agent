// The one overview of the situations of the tasks, at the top of their sub-page `/o/:org/situation` (06-web.md section
// 4.0, `core/attention/tiles.ts`; Home shows the five task states instead, `OrgCard.tsx`): over
// every organization of the user and every workgroup they read, one set of tiles with one way of counting – one per
// situation of the open tasks (HOT-53), their sum "open", and beside them "Finished today". As a calm page (ADR-796
// C14) the summary shows the six situations that need a person as figures (the building block `Overview` of
// `ui/calm`); the other situations and "Finished today" stand behind "More situations", none is removed. A tile is a
// switch: the list right below shows exactly its tasks of this org (`?show=`), and the other organizations whose tasks
// it counts are named behind a disclosure, each a link to the same tile there. In the head the link to the dashboard of all tasks, while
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
import '../../../core/i18n/lazy/home';
import { type ReactNode, useEffect } from 'react';
import { Link } from 'react-router-dom';
import { refreshAcross } from '../../../core/attention/load';
import { FIRST_TILE, TILE_FIELD, TILES, type Tile, tileCount, tileSplit } from '../../../core/attention/tiles';
import { formatNumber, type I18n } from '../../../core/i18n';
import type { AttentionAcross, AttentionSummary } from '../../../core/store/slices/attention';
import { orgEntry } from '../../../core/store/slices/orgs';
import { PERSON } from '../../../core/tasks/people';
import { workManagementOn } from '../../../core/work/features';
import { useLiveReload } from '../../hooks/useLiveReload';
import { useStore } from '../../hooks/useStore';
import { Disclosure } from '../../calm/Disclosure';
import { Info } from '../../calm/Info';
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

/** The situations of the summary (ADR-796 C14: at most six figures): the ones that need a person. */
export const SUMMARY_TILES: readonly Tile[] = ['answer', 'person', 'merge', 'decision', 'stuck', 'result'];
/** The other situations and "Finished today": behind the quiet control "More situations", none is removed. */
export const MORE_TILES: readonly Tile[] = TILES.filter((name) => !SUMMARY_TILES.includes(name));
/** Every situation and "Finished today" behind "More situations" of Home, the ones that need a person first. */
const ALL_TILES: readonly Tile[] = [...SUMMARY_TILES, ...MORE_TILES];

interface TileProps {
  readonly name: Tile;
  readonly count: number | null;
  readonly pressed: boolean;
  readonly onShow: (show: Tile) => void;
}

/** The number of a tile: the switch that shows its tasks below (`?show=`), the chosen one pressed. */
function TileCount({ name, count, pressed, onShow }: TileProps) {
  const { t, locale } = useI18n();
  return (
    <button
      type="button"
      // the whole tile is the switch (the design's tile, `ui/calm/Overview.tsx`): the button's hit area covers the tile
      className={`inline-flex min-h-11 min-w-11 items-center rounded text-left after:absolute after:inset-0 after:rounded-lg after:content-[''] focus-visible:outline focus-visible:outline-2 focus-visible:outline-blue-700 md:min-h-0 ${
        pressed ? 'text-blue-800' : ''
      }`}
      aria-pressed={pressed}
      aria-label={`${t(`attention.overview.${name}`)}: ${count === null ? '–' : formatNumber(count, locale)}`}
      onClick={() => onShow(name)}
      data-testid={`overview.count.${name}`}
      data-count={count ?? ''}
    >
      <span data-testid="overview.count.value">{count === null ? '–' : formatNumber(count, locale)}</span>
    </button>
  );
}

/** What a situation means (its hint): the one text of it, behind the (i) of the heading of the shown list and of "More
 *  situations", which names every situation with it. The keys are written out, so the test of the explanations sees that
 *  they stand behind the symbol only. */
const HINTS: Readonly<Record<Tile, string>> = {
  answer: 'attention.overview.hint.answer',
  person: 'attention.overview.hint.person',
  merge: 'attention.overview.hint.merge',
  decision: 'attention.overview.hint.decision',
  stuck: 'attention.overview.hint.stuck',
  paused: 'attention.overview.hint.paused',
  pull: 'attention.overview.hint.pull',
  result: 'attention.overview.hint.result',
  todo: 'attention.overview.hint.todo',
  working: 'attention.overview.hint.working',
  done: 'attention.overview.hint.done',
};
export const tileHint = (t: I18n['t'], name: Tile): string => t(HINTS[name]);

/**
 * How the list of a situation in `org` relates to the number of its tile (06-web.md section 4.0), as the hub counted
 * them: `line` splits the tile's number into this org, the others and the sum where the others have some (the
 * subscriptions that need their owner count on both sides of "Needs a decision", as in its tile), else null; `here` is
 * the hub's number of the situation's tasks in `org` (null while unknown). The start page names both at its list – the
 * line below the heading, the number in "Show all {n}" – and, while the start page of net free is on (ADR-1189), the
 * sub-page of the situation, where no tile stands: there `tileless` words the line without the tile.
 */
export function tileScope(
  t: I18n['t'],
  locale: I18n['locale'],
  show: Tile,
  org: string,
  across: AttentionAcross | null,
  tileless = false,
): { readonly line: string | null; readonly here: number | null } {
  const lead = show === 'decision' ? (across?.subscription_requests ?? 0) : 0;
  const split = tileSplit(show, org, across, lead);
  return {
    line:
      split !== null && split.total > split.here
        ? t(tileless ? 'attention.overview.list.split' : 'attention.overview.list.scope', {
            here: formatNumber(split.here, locale),
            other: formatNumber(split.total - split.here, locale),
            total: formatNumber(split.total, locale),
          })
        : null,
    here: tileSplit(show, org, across)?.here ?? null,
  };
}

/** The situations behind "More situations" (`tiles`, here `MORE_TILES`; the start page of net free puts the one of the
 *  summary it leaves out first, ADR-1189 §9): per situation its number (`value`: the switch of its list here, the link
 *  to its sub-page on the start page of net free) and its name, one line each. */
export function MoreTiles({
  value,
  tiles = MORE_TILES,
}: {
  readonly value: (name: Tile) => ReactNode;
  readonly tiles?: readonly Tile[];
}) {
  const { t } = useI18n();
  return (
    <ul className="grid min-w-0 grid-cols-1 gap-x-6 sm:grid-cols-2" aria-label={t('attention.overview.more')}>
      {tiles.map((name) => (
        <li key={name} className="relative flex min-w-0 flex-wrap items-center gap-x-4">
          <span className="text-xl font-semibold tabular-nums">{value(name)}</span>
          <span className="font-medium">{t(`attention.overview.${name}`)}</span>
        </li>
      ))}
    </ul>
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
  /** Further links of the head (the page's link to the user's AI subscriptions). */
  readonly links?: ReactNode;
  /** The situations stand open (their own sub-page, where they are the switch of its list). */
  readonly open?: boolean;
}

/**
 * The hub's counters over every org of the user (`attention.across`), kept current: read when shown, after every batch
 * of `attention` frames of the shown org's live channel, after every reconnect and every `OTHER_ORGS_MS` for the other
 * orgs – at most once a second (`refreshAcross`). The overview on the sub-page of the situations reads them, and the
 * organization card of Home its number of open tasks (`OrgCard.tsx`).
 */
export function useAcross(): AttentionAcross | null {
  const { app } = useAppEnv();
  const changes = useStore((state) => state.attention.changes, app.store);
  useEffect(() => {
    refreshAcross(app.tasks);
  }, [app, changes]);
  useEffect(() => {
    const timer = setInterval(() => refreshAcross(app.tasks), OTHER_ORGS_MS);
    return () => clearInterval(timer);
  }, [app]);
  useLiveReload(app.store, () => refreshAcross(app.tasks));
  return useStore((state) => state.attention.across, app.store);
}

/**
 * The other organizations whose tasks a number counts (a detail of the summary, C6): behind one closed control, each
 * with the hub's number of it (`count` of its counters; none listed at 0) as a link (`to`) to the same view there.
 */
export function ElsewhereList({
  org,
  across,
  count,
  to,
}: {
  readonly org: string;
  readonly across: AttentionAcross | null;
  readonly count: (summary: AttentionSummary) => number;
  readonly to: (org: string) => string;
}) {
  const { t, locale } = useI18n();
  const elsewhere = (across?.orgs ?? [])
    .filter((entry) => entry.org_id !== org)
    .map((entry) => ({ org: entry.org_id, count: count(entry.summary) }))
    .filter((item) => item.count > 0);
  if (elsewhere.length === 0) return null;
  return (
    <Disclosure
      summary={t('attention.overview.elsewhere', { count: formatNumber(elsewhere.length, locale) })}
      testId="overview.elsewhere"
    >
      <ul className="flex flex-col text-sm" data-testid="overview.elsewhere.list">
        {elsewhere.map((item) => (
          <li key={item.org}>
            <Link
              className="flex min-h-11 items-center gap-1 underline"
              to={to(item.org)}
              data-testid="overview.elsewhere.org"
              data-org={item.org}
              data-count={item.count}
            >
              {t('attention.overview.other', { count: formatNumber(item.count, locale) })}: <OrgName org={item.org} />
            </Link>
          </li>
        ))}
      </ul>
    </Disclosure>
  );
}

/**
 * The situations of the open tasks at the top of their sub-page (`HomeSituationScreen`; Home shows the five task states
 * of the organization card instead, `OrgCard.tsx`, and links this page once): one quiet line with the switch "By
 * situation | By person", every situation with the hub's number in "More situations" (each number the switch of the
 * list below; open there, `open`), the link to the task dashboard, the link to the open tasks by responsible person
 * while the hub has work management on and the page's further links, then the other organizations of the shown one.
 */
export function Overview({ org, show, onShow, by, onBy, requests = 0, links, open = false }: OverviewProps) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const across = useAcross();
  const people = useStore(workManagementOn, app.store);
  const counts = across?.total ?? null;
  const pressed = (name: Tile) => by === 'situation' && show === name;
  const countOf = (name: Tile): number | null => tileCount(name, counts, requests);
  const tile = (name: Tile): TileProps => ({ name, count: countOf(name), pressed: pressed(name), onShow });
  // "More situations" stands open while a situation other than the first one is shown
  const opened = open || (by === 'situation' && show !== FIRST_TILE);
  return (
    <section className="flex min-w-0 flex-col gap-2" aria-label={t('attention.overview.label')} data-testid="overview">
      <div className="flex min-w-0 flex-wrap items-center gap-x-4 gap-y-1" data-testid="overview.counts">
        <GroupSwitch by={by} onChange={onBy} />
        <Disclosure
          key={String(opened)}
          inline
          summary={t('attention.overview.more')}
          defaultOpen={opened}
          testId="overview.more"
        >
          <MoreTiles tiles={ALL_TILES} value={(name) => <TileCount {...tile(name)} />} />
        </Disclosure>
        <Info topic={t('attention.overview.more')} testId="overview.more.info">
          {ALL_TILES.map((name) => `${t(`attention.overview.${name}`)}: ${tileHint(t, name)}`)}
        </Info>
        {/* the task dashboard with every task of every organization, one click away (ADR-108) */}
        <Link
          className="flex min-h-11 items-center text-sm text-blue-800 hover:underline"
          to={`/o/${encodeURIComponent(org)}/tasks`}
          data-testid="home.dashboard"
        >
          {t('home.all-tasks')}
        </Link>
        {/* the same dashboard grouped by responsible person with only the open tasks (06-web.md section 5.1a) */}
        {people && (
          <Link
            className="flex min-h-11 items-center text-sm text-blue-800 hover:underline"
            to={`/o/${encodeURIComponent(org)}/tasks/all?group=${PERSON}`}
            data-testid="home.dashboard.people"
          >
            {t('home.dashboard.people')}
          </Link>
        )}
        {links}
      </div>
      {/* the other organizations whose tasks the numbers count: a detail of the summary (C6); by person (the list shows
          the people of this org) named for the open tasks */}
      <ElsewhereList
        org={org}
        across={across}
        count={(summary) => (by === 'person' ? summary.open_total : summary[TILE_FIELD[show]])}
        to={(other) =>
          by === 'person'
            ? `/o/${encodeURIComponent(other)}/people`
            : `/o/${encodeURIComponent(other)}/situation?show=${show}`
        }
      />
    </section>
  );
}
