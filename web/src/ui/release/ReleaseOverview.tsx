// What a release brings, shown before the one release click, and what locks that click (ADR-1821 section 12;
// `core/release/overview.ts`): the commit, the pull requests it contains, the checks of the head by name with GitHub's
// page of each run, the migrations and the feature switches that go on in production, and when the hub read them. All of
// it is the hub's answer for exactly the current head; while the hub has not read it, the page says so and shows
// nothing older.
//
// - `useReleaseOverview` reads it on mount, every `EVERY_MS` while the page is visible and on every reconnect.
// - Each part shows its first ten entries, which is all the page reads of it, and one link with the hub's total to the
//   list page of everything the release brings (`ReleaseListAll.tsx`), filtered to that part.
// - Of the checks the list names the ones that hold the release (failed, missing, running); a person who may except them
//   releases in spite of them on the page of the approval (`ReleaseSign.tsx`), never here. The link names every check of the
//   commit, also the skipped ones, which GitHub takes as passed, and the passed ones.
// - `RequiredChecks`: the checks GitHub itself requires and that did not pass, for which no exception is possible.
// - `OpenChecks`: the checks a person releases in spite of, named as a warning beside the enabled button that does it.
// - `LockedApproval`: the locked button, beside the sentence that names its one reason; never where an exception opens it.
import { type ComponentType, useCallback, useEffect, useRef, useState } from 'react';
import { type AddressChanges, addressWith } from '../../core/calm/query';
import {
  checkUrl,
  loadOverview,
  type Migration,
  type Part as ReleasePart,
  type ReleaseCheck,
  type ReleasePullItem,
  type ShownOverview,
} from '../../core/release/overview';
import { RELEASE_REPOSITORY } from '../../core/release/releaseText';
import { OVERVIEW_LIMIT, Overview, OverviewList } from '../calm/Overview';
import { StateLabel } from '../calm/StateLabel';
import { TimeLabel } from '../calm/TimeLabel';
import { useFreshReload } from '../hooks/useFreshReload';
import { useI18n } from '../i18n';
import type { RowProps } from '../lists/WindowedList';
import { PRIMARY as KIT_PRIMARY } from '../screens/members/ActionDialog';
import { useAppEnv } from '../shell/context';
import '../../core/i18n/lazy/release';

/** How often the page reads the overview again while it is visible: the pace of the hub's own background read. */
export const EVERY_MS = 30_000;
const LINK = 'text-blue-800 underline focus-visible:outline focus-visible:outline-2 focus-visible:outline-blue-700';
const TERM = 'text-xs font-medium text-gray-600';
/** The filter of the list page: the part of the release it shows. */
export const PART_KEY = 'part';

export interface OverviewState {
  /** The newest answer, null before the first one and after a failed read: nothing old is offered for a click. */
  readonly overview: ShownOverview | null;
  readonly failed: boolean;
  readonly reload: () => void;
}

/** `load`: how it is read, one of the module's own functions (`loadSigned` for the page of the approval). */
export function useReleaseOverview(wg: string, number: number, load = loadOverview): OverviewState {
  const { app } = useAppEnv();
  const [state, setState] = useState<Pick<OverviewState, 'overview' | 'failed'>>({ overview: null, failed: false });
  // the newest read alone counts: an older answer that arrives late never replaces a newer one
  const newest = useRef(0);
  const reload = useCallback(() => {
    newest.current += 1;
    const mine = newest.current;
    load(app.tasks, wg, number, OVERVIEW_LIMIT).then(
      (overview) => mine === newest.current && setState({ overview, failed: false }),
      () => mine === newest.current && setState({ overview: null, failed: true }),
    );
  }, [app, wg, number, load]);
  useEffect(() => {
    reload();
    return () => {
      newest.current += 1;
    };
  }, [reload]);
  useFreshReload(app.store, reload, EVERY_MS);
  return { ...state, reload };
}

/** A list with its count: the first rows as the hub gives them, and the link to all of them. */
function Part<T>({
  name,
  items,
  total,
  allTo,
  getKey,
  Row,
}: {
  readonly name: Exclude<ReleasePart, 'checks'>;
  readonly items: readonly T[];
  /** How many there are, as the hub counts them. */
  readonly total: number;
  readonly allTo: string;
  readonly getKey: (item: T) => string;
  readonly Row: ComponentType<RowProps<T>>;
}) {
  const { t } = useI18n();
  const label = t(`release.overview.${name}`, { count: String(total) });
  const testId = `release.overview.${name}`;
  return (
    <div className="flex min-w-0 flex-col gap-1" data-testid={testId} data-count={total}>
      <span className={TERM}>{label}</span>
      {items.length > 0 && (
        <Overview total={total} allTo={allTo} filters={{ [PART_KEY]: name }} testId={`${testId}.first`}>
          <OverviewList items={items} getKey={getKey} Row={Row} label={label} testId={`${testId}.list`} />
        </Overview>
      )}
    </div>
  );
}

const pullKey = (item: ReleasePullItem): string => String(item.number);

export function PullRow({ item }: RowProps<ReleasePullItem>) {
  return (
    <span className="flex min-w-0 flex-wrap gap-x-2 text-sm" data-testid="release.overview.pull">
      <a
        className={LINK}
        href={`https://github.com/${RELEASE_REPOSITORY}/pull/${item.number}`}
        target="_blank"
        rel="noopener noreferrer"
      >
        #{item.number}
      </a>
      <span className="min-w-0 [overflow-wrap:anywhere]">{item.title ?? ''}</span>
    </span>
  );
}

const RING = { failed: 'bad', missing: 'wait', running: 'work', skipped: 'cancel', passed: 'ok' } as const;
export const checkKey = (item: ReleaseCheck): string => item.name;

export function CheckRow({ item }: RowProps<ReleaseCheck>) {
  const { t } = useI18n();
  return (
    <span className="flex min-w-0 flex-wrap items-baseline gap-x-4 text-sm" data-testid="release.overview.check">
      <StateLabel label={t(`release.overview.check.${item.state}`)} ring={RING[item.state]} code={item.state} />
      {item.run === null ? (
        <span className="min-w-0 [overflow-wrap:anywhere]">{item.name}</span>
      ) : (
        <a
          className={`${LINK} min-w-0 [overflow-wrap:anywhere]`}
          href={checkUrl(item.run)}
          target="_blank"
          rel="noopener noreferrer"
        >
          {item.name}
        </a>
      )}
    </span>
  );
}

const migrationKey = (item: Migration): string => `${item.series} ${item.name}`;

export function MigrationRow({ item }: RowProps<Migration>) {
  return (
    <span className="flex min-w-0 flex-wrap gap-x-2 font-mono text-xs" data-testid="release.overview.migration">
      <span className="text-gray-600">{item.series}</span>
      <span className="min-w-0 [overflow-wrap:anywhere]">{item.name}</span>
    </span>
  );
}

export const nameKey = (item: string): string => item;

export function NameRow({ item }: RowProps<string>) {
  return <span className="font-mono text-xs [overflow-wrap:anywhere]">{item}</span>;
}

/** The checks that hold the release, the first of them, and one link with the number of all checks to their list. */
function ChecksPart({ overview, allTo }: { readonly overview: ShownOverview; readonly allTo: string }) {
  const { t } = useI18n();
  const { checks, open, totals } = overview;
  // where every check passed or was skipped, the skipped ones an exception must name hold it
  const held = totals.notPassed > 0 ? totals.notPassed : totals.open;
  const holding = checks.filter(
    (check) => (check.state !== 'skipped' && check.state !== 'passed') || open.includes(check.name),
  );
  const label = t('release.overview.checks', { count: String(held) });
  return (
    <div className="flex min-w-0 flex-col gap-1" data-testid="release.overview.checks" data-count={held}>
      <span className={TERM}>{label}</span>
      {totals.checks > 0 && (
        <Overview
          remainder={{
            label: t('release.overview.checks.all', { count: String(totals.checks) }),
            to: addressWith(allTo, { [PART_KEY]: 'checks' }),
          }}
          testId="release.overview.checks.first"
        >
          {holding.length > 0 && (
            <OverviewList
              items={holding}
              getKey={checkKey}
              Row={CheckRow}
              label={label}
              testId="release.overview.checks.list"
            />
          )}
        </Overview>
      )}
    </div>
  );
}

/** The overview of the release (module comment). */
export function ReleaseOverview({
  state,
  allTo,
}: {
  readonly state: OverviewState;
  /** The list page of everything the release brings. */
  readonly allTo: string;
}) {
  const { t } = useI18n();
  const { overview, failed } = state;
  if (overview === null) {
    return (
      <p
        role={failed ? 'alert' : 'status'}
        className={`m-0 text-sm ${failed ? 'text-red-800' : 'text-gray-600'}`}
        data-testid="release.overview.unread"
        data-failed={String(failed)}
      >
        {t(failed ? 'release.overview.failed' : 'release.overview.loading')}
      </p>
    );
  }
  const { brings, head, totals } = overview;
  return (
    <div className="flex min-w-0 flex-col gap-4" data-testid="release.overview" data-head={head}>
      <div className="flex min-w-0 flex-wrap items-baseline gap-x-4 gap-y-1 text-sm">
        <span>
          <span className={TERM}>{t('release.overview.commit')}</span>{' '}
          <a
            className={`${LINK} font-mono text-xs`}
            href={`https://github.com/${RELEASE_REPOSITORY}/commit/${head}`}
            target="_blank"
            rel="noopener noreferrer"
            title={head}
            data-testid="release.overview.commit"
          >
            {head.slice(0, 12)}
          </a>
        </span>
        {brings !== null && (
          <span className="inline-flex items-baseline gap-x-1">
            <span className={TERM}>{t('release.overview.read')}</span>
            <TimeLabel at={Date.parse(brings.readAt)} testId="release.overview.read" />
          </span>
        )}
      </div>
      <ChecksPart overview={overview} allTo={allTo} />
      {brings === null ? (
        <p className="m-0 text-sm text-gray-700" data-testid="release.overview.missing">
          {t('release.overview.missing')}
        </p>
      ) : (
        <>
          <Part
            name="pulls"
            items={brings.pulls}
            total={brings.pullsTotal}
            allTo={allTo}
            getKey={pullKey}
            Row={PullRow}
          />
          <Part
            name="migrations"
            items={brings.migrations}
            total={totals.migrations}
            allTo={allTo}
            getKey={migrationKey}
            Row={MigrationRow}
          />
          <Part
            name="switches"
            items={brings.switches}
            total={totals.switches}
            allTo={allTo}
            getKey={nameKey}
            Row={NameRow}
          />
        </>
      )}
    </div>
  );
}

/** The checks GitHub itself requires and that did not pass (module comment). */
export function RequiredChecks({
  names,
  total,
  allTo,
  filters,
}: {
  /** The first of them, at most as many as the page reads. */
  readonly names: readonly string[];
  /** How many there are, as the hub counts them. */
  readonly total: number;
  readonly allTo: string;
  readonly filters: AddressChanges;
}) {
  const { t } = useI18n();
  return (
    <Overview total={total} allTo={allTo} filters={filters} testId="release.exception.required.first">
      <OverviewList
        items={names}
        getKey={nameKey}
        Row={NameRow}
        label={t('release.exception.required')}
        testId="release.exception.required"
      />
    </Overview>
  );
}

/** The open checks the enabled button releases in spite of (module comment); more than ten lead to all of them. */
export function OpenChecks({ overview, allTo }: { readonly overview: ShownOverview; readonly allTo: string }) {
  const { t } = useI18n();
  const { open, totals } = overview;
  const label = t('release.exception.warning');
  return (
    <div className="flex min-w-0 flex-col gap-2 text-sm text-red-800" data-testid="release.exception.warning">
      <p className="m-0">{label}</p>
      <Overview total={totals.open} allTo={allTo} testId="release.exception.checks">
        <OverviewList
          items={overview.checks.filter((check) => open.includes(check.name))}
          getKey={checkKey}
          Row={CheckRow}
          label={label}
          testId="release.exception.list"
        />
      </Overview>
    </div>
  );
}

/** What the button that releases in spite of `count` open checks says. */
export function useDespite(): (count: number) => string {
  const { t } = useI18n();
  return (count) => t(count === 1 ? 'release.exception.give.one' : 'release.exception.give', { count: String(count) });
}

/** The locked approval; the page says the one reason (`code`) in a sentence of its own beside it. */
export function LockedApproval({ code }: { readonly code: string }) {
  const { t } = useI18n();
  return (
    <button
      type="button"
      className={`${KIT_PRIMARY} self-start disabled:opacity-50`}
      disabled
      data-testid="release.locked"
      data-reason={code}
    >
      {t('release.lock.button')}
    </button>
  );
}
