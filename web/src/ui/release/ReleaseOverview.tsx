// What a release brings, shown before the one release click, and what locks that click (ADR-1821 section 12;
// `core/release/overview.ts`): the commit, the pull requests it contains, the checks of the head by name with GitHub's
// page of each run, the migrations and the feature switches that go on in production, and when the hub read them. All of
// it is the hub's answer for exactly the current head; while the hub has not read it, the page says so and shows
// nothing older.
//
// - `useReleaseOverview` reads it on mount, every `EVERY_MS` while the page is visible and on every reconnect.
// - The checks that did not pass are listed once: a plain list, or, for a person who may except them (`Confirm`), the
//   same list with the confirmation beside it (`OpenChecks`), the one box that releases in spite of them. It names each
//   with its state (failed, missing, running); the approval then carries exactly these names and states, and the hub
//   logs them. Skipped checks, which GitHub takes as passed, are folded away like the passed ones.
// - `RequiredChecks`: the checks GitHub itself requires and that did not pass, for which no exception is possible.
// - `LockedApproval`: the locked button, beside the sentence that names its one reason.
import { type ComponentType, useCallback, useEffect, useId, useRef, useState } from 'react';
import {
  checkUrl,
  covers,
  type Exception,
  loadOverview,
  type Migration,
  openChecks,
  type ReleaseCheck,
  type ReleaseOverview as Overview,
  type ReleasePullItem,
} from '../../core/release/overview';
import { RELEASE_REPOSITORY } from '../../core/release/releaseText';
import { Disclosure } from '../calm/Disclosure';
import { OVERVIEW_LIMIT, OverviewList } from '../calm/Overview';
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

export interface OverviewState {
  /** The newest answer, null before the first one and after a failed read: nothing old is offered for a click. */
  readonly overview: Overview | null;
  readonly failed: boolean;
  readonly reload: () => void;
}

export function useReleaseOverview(wg: string, number: number): OverviewState {
  const { app } = useAppEnv();
  const [state, setState] = useState<Pick<OverviewState, 'overview' | 'failed'>>({ overview: null, failed: false });
  // the newest read alone counts: an older answer that arrives late never replaces a newer one
  const newest = useRef(0);
  const reload = useCallback(() => {
    newest.current += 1;
    const mine = newest.current;
    loadOverview(app.tasks, wg, number).then(
      (overview) => mine === newest.current && setState({ overview, failed: false }),
      () => mine === newest.current && setState({ overview: null, failed: true }),
    );
  }, [app, wg, number]);
  useEffect(() => {
    reload();
    return () => {
      newest.current += 1;
    };
  }, [reload]);
  useFreshReload(app.store, reload, EVERY_MS);
  return { ...state, reload };
}

/** A list with its count: the first rows, the others behind one line. */
function Part<T>({
  name,
  items,
  total = items.length,
  getKey,
  Row,
}: {
  readonly name: 'pulls' | 'checks' | 'migrations' | 'switches';
  readonly items: readonly T[];
  readonly total?: number;
  readonly getKey: (item: T) => string;
  readonly Row: ComponentType<RowProps<T>>;
}) {
  const { t } = useI18n();
  const rest = items.slice(OVERVIEW_LIMIT);
  const label = t(`release.overview.${name}`, { count: String(total) });
  const testId = `release.overview.${name}`;
  return (
    <div className="flex min-w-0 flex-col gap-1" data-testid={testId} data-count={total}>
      <span className={TERM}>{label}</span>
      {items.length > 0 && (
        <OverviewList items={items} getKey={getKey} Row={Row} label={label} testId={`${testId}.list`} />
      )}
      {rest.length > 0 && (
        <Disclosure summary={t('release.overview.more', { count: String(rest.length) })} testId={`${testId}.more`}>
          <OverviewList
            items={rest}
            getKey={getKey}
            Row={Row}
            label={label}
            limit={rest.length}
            testId={`${testId}.rest`}
          />
        </Disclosure>
      )}
      {total > items.length && (
        <p className="m-0 text-xs text-gray-600" data-testid={`${testId}.cut`}>
          {t('release.overview.cut', { count: String(items.length) })}
        </p>
      )}
    </div>
  );
}

const pullKey = (item: ReleasePullItem): string => String(item.number);

function PullRow({ item }: RowProps<ReleasePullItem>) {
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
const checkKey = (item: ReleaseCheck): string => item.name;

function CheckRow({ item }: RowProps<ReleaseCheck>) {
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

function MigrationRow({ item }: RowProps<Migration>) {
  return (
    <span className="flex min-w-0 flex-wrap gap-x-2 font-mono text-xs" data-testid="release.overview.migration">
      <span className="text-gray-600">{item.series}</span>
      <span className="min-w-0 [overflow-wrap:anywhere]">{item.name}</span>
    </span>
  );
}

const nameKey = (item: string): string => item;

function NameRow({ item }: RowProps<string>) {
  return <span className="font-mono text-xs [overflow-wrap:anywhere]">{item}</span>;
}

/** The checks that hold nothing, behind one line with their count; nothing without any. */
function Folded({ name, items }: { readonly name: 'skipped' | 'passed'; readonly items: readonly ReleaseCheck[] }) {
  const { t } = useI18n();
  if (items.length === 0) return null;
  const label = t(`release.overview.${name}`, { count: String(items.length) });
  return (
    <Disclosure summary={label} testId={`release.overview.${name}.all`}>
      <OverviewList
        items={items}
        getKey={checkKey}
        Row={CheckRow}
        label={label}
        limit={items.length}
        testId={`release.overview.${name}.list`}
      />
    </Disclosure>
  );
}

/** The exception a person may give for the open checks now: what they confirmed so far, and the box's own state. */
export interface Confirm {
  readonly exception: Exception | null;
  readonly disabled: boolean;
  readonly onTick: (exception: Exception | null) => void;
}

/** The overview of the release (module comment); `confirm` null: this person excepts nothing now. */
export function ReleaseOverview({
  state,
  confirm,
}: {
  readonly state: OverviewState;
  readonly confirm: Confirm | null;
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
  const { brings, checks, head } = overview;
  const passed = checks.filter((item) => item.state === 'passed');
  const skipped = checks.filter((item) => item.state === 'skipped' && !overview.open.includes(item.name));
  const open = checks.filter((item) => item.state !== 'passed' && !skipped.includes(item));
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
      {confirm === null ? (
        <Part name="checks" items={open} getKey={checkKey} Row={CheckRow} />
      ) : (
        <OpenChecks overview={overview} confirm={confirm} />
      )}
      <Folded name="skipped" items={skipped} />
      <Folded name="passed" items={passed} />
      {brings === null ? (
        <p className="m-0 text-sm text-gray-700" data-testid="release.overview.missing">
          {t('release.overview.missing')}
        </p>
      ) : (
        <>
          <Part name="pulls" items={brings.pulls} total={brings.pullsTotal} getKey={pullKey} Row={PullRow} />
          <Part name="migrations" items={brings.migrations} getKey={migrationKey} Row={MigrationRow} />
          <Part name="switches" items={brings.switches} getKey={nameKey} Row={NameRow} />
        </>
      )}
    </div>
  );
}

/** The box that releases in spite of the open checks it names, and the one list of them (module comment). */
function OpenChecks({ overview, confirm }: { readonly overview: Overview; readonly confirm: Confirm }) {
  const { t } = useI18n();
  const id = useId();
  const { exception, disabled, onTick } = confirm;
  const ticked = covers(exception, overview);
  const items = overview.checks.filter((item) => overview.open.includes(item.name));
  return (
    <div className="flex min-w-0 flex-col gap-2" data-testid="release.exception" data-ticked={String(ticked)}>
      <label htmlFor={id} className="flex min-h-11 min-w-0 items-start gap-2 text-sm text-red-800">
        <input
          id={id}
          type="checkbox"
          className="mt-1 h-4 w-4 shrink-0"
          checked={ticked}
          disabled={disabled}
          onChange={(event) =>
            onTick(event.target.checked ? { head: overview.head, checks: openChecks(overview) } : null)
          }
          data-testid="release.exception.tick"
        />
        <span className="min-w-0">{t('release.exception.tick', { count: String(overview.open.length) })}</span>
      </label>
      <OverviewList
        items={items}
        getKey={checkKey}
        Row={CheckRow}
        label={t('release.exception.names')}
        limit={items.length}
        testId="release.exception.names"
      />
    </div>
  );
}

/** The checks GitHub itself requires and that did not pass (module comment). */
export function RequiredChecks({ names }: { readonly names: readonly string[] }) {
  const { t } = useI18n();
  return (
    <OverviewList
      items={names}
      getKey={nameKey}
      Row={NameRow}
      label={t('release.exception.required')}
      limit={names.length}
      testId="release.exception.required"
    />
  );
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
