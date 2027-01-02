// The operations sources (06-web.md section 7.7, ADR-4755; right platform:admin): every result of every registered
// source, a hub environment or the live tests, in one list - the source and what was measured, its state as a ring with
// its word, the measured values and when they were measured. The page shows what the hub stored and contacts no
// environment; a result is grey from the moment its `stale_at` passes (`shownResult`). The single tests a run named are
// rows of the same list below their result: the failed ones always, the passed ones once its button asks for them.
// Sources are registered and retired with a command, so the page has no form and says so with the way to the guide
// (06-web.md section 12.3c C11).
import '../../../core/i18n/lazy/platform-ops-sources';
import { type ReactNode, useCallback, useMemo, useState } from 'react';
import { formatNumber } from '../../../core/i18n';
import { type HubClock, hubTime, isAhead, steadyNow } from '../../../core/platform/hub-clock';
import {
  type Colour,
  type OpsResult,
  type OpsSource,
  OUTDATED,
  type ResultState,
  shownResult,
  type SingleTest,
} from '../../../core/platform/ops-sources';
import { type ColumnItem, ColumnRow } from '../../calm/ColumnRow';
import { DisclosureTrigger } from '../../calm/Disclosure';
import { FullListPage } from '../../calm/FullListPage';
import { Info } from '../../calm/Info';
import { ReadState, type ReadStateProps, StaleFailure } from '../../calm/ReadState';
import type { Column } from '../../calm/ResponsiveTable';
import { StateLabel } from '../../calm/StateLabel';
import { CLOCK_MS, TimeLabel, type TimeLabelProps } from '../../calm/TimeLabel';
import { TimeSentence } from '../../calm/TimeSentence';
import type { Tone } from '../../calm/tone';
import { useNow } from '../../countdown/useNow';
import { useI18n } from '../../i18n';
import { NotAvailable } from '../errors/pages';
import { sameValue } from '../members/lists';
import { usePlatformAdmin } from '../platform-fleet/usePlatformAdmin';
import { useOpsSources } from './useOpsSources';

/** How sources are registered and retired and what reports to them, on GitHub. */
export const SOURCES_GUIDE =
  'https://github.com/DFXswiss/agent/blob/develop/docs/platform/runbooks/hub-operation.md#27-the-operations-sources-adr-4755';

const TONE: Readonly<Record<Colour, Tone>> = { green: 'good', yellow: 'warn', red: 'bad', grey: 'neutral' };

/** One result of one source as a row, or with `test` one single test of that result. */
interface Row {
  readonly source: OpsSource;
  readonly item: OpsResult;
  /** The hub's clock, which its ages count to. */
  readonly clock: HubClock;
  readonly state: ResultState;
  readonly colour: Colour;
  /** The passed tests of the source stand below its result. */
  readonly open: boolean;
  readonly test?: SingleTest;
  /** What tells the tests of a result apart: two of them may have the same name. */
  readonly testKey?: string;
}

type Item = ColumnItem<Row>;

const itemKey = ({ row }: Item) => `${row.source.id}/${row.item.kind}/${row.testKey ?? ''}`;
const itemAttributes = ({ row }: Item) => ({
  'data-testid': row.test === undefined ? 'platform-ops-sources.item' : 'platform-ops-sources.test',
  'data-kind': row.item.kind,
  'data-state': row.state,
  'data-colour': row.colour,
});

/** The rows of one result: the result, its failed tests and, asked for, its passed ones. The tests of a result that is
 *  out of date are out of date as well. */
function rowsOf(of: Pick<Row, 'source' | 'item' | 'clock' | 'open'>, now: number): readonly Row[] {
  const { item, open } = of;
  const shown = shownResult(item, now);
  const tests = (list: readonly SingleTest[], state: ResultState, colour: Colour) =>
    list.map((test, index): Row => ({
      ...of,
      test,
      testKey: `${state}-${index}`,
      ...(shown.state === OUTDATED ? shown : { state, colour }),
    }));
  return [
    { ...of, ...shown },
    ...tests(item.failedTests, 'failed', 'red'),
    ...(open ? tests(item.passedTests, 'passed', 'green') : []),
  ];
}

/** How a time of the hub is shown: how long ago it was on the hub's clock, for this browser's may be wrong and may be set
 *  while the page stands open. One in the hub's future has no age, so it stands as the exact time it names. */
function useAge(at: number, clock: HubClock): Pick<TimeLabelProps, 'at' | 'now' | 'variant'> {
  const now = hubTime(clock, useNow(true, CLOCK_MS, steadyNow));
  return { at, now, variant: isAhead(at, now) ? 'exact' : 'relative' };
}

interface AgeProps {
  readonly at: number;
  readonly clock: HubClock;
}

function Measured({ at, clock }: AgeProps) {
  return <TimeLabel {...useAge(at, clock)} testId="platform-ops-sources.item.measured" />;
}

function LastGood({ at, clock }: AgeProps) {
  const { t } = useI18n();
  const text = (time: string) => t('platform-ops-sources.value.backup', { time });
  return <TimeSentence text={text} {...useAge(at, clock)} testId="platform-ops-sources.item.backup" />;
}

/** The measured values of a result in words, null where it has none; of a backup the age of the last good one; of a
 *  single test how long it took. */
function useValue(): (row: Row) => ReactNode {
  const { t, locale } = useI18n();
  return useMemo(() => {
    const numbers = (value: OpsResult['value'], ...keys: readonly string[]) => {
      const found = keys.map((key) => value[key]);
      return found.every((each) => typeof each === 'number')
        ? Object.fromEntries(keys.map((key, index) => [key, formatNumber(found[index] as number, locale)]))
        : null;
    };
    return ({ test, clock, item: { kind, value } }) => {
      if (test !== undefined)
        return t('platform-ops-sources.value.test', {
          seconds: formatNumber(Math.round(test.durationMs / 10) / 100, locale),
        });
      if (kind === 'backup') {
        const last = typeof value.last_success_at === 'string' ? Date.parse(value.last_success_at) : Number.NaN;
        return Number.isNaN(last) ? null : <LastGood at={last} clock={clock} />;
      }
      if (kind === 'host') {
        const used = numbers(value, 'cpu_percent', 'mem_percent', 'disk_percent');
        return used === null ? null : t('platform-ops-sources.value.host', used);
      }
      const tests = kind === 'live_tests' ? numbers(value, 'passed', 'failed') : null;
      return tests === null ? null : t('platform-ops-sources.value.live_tests', tests);
    };
  }, [t, locale]);
}

function useColumns(toggle: (source: string) => void): readonly Column<Row>[] {
  const { t } = useI18n();
  const value = useValue();
  return useMemo(
    (): readonly Column<Row>[] => [
      {
        id: 'result',
        header: t('platform-ops-sources.column.result'),
        kind: 'title',
        cell: ({ source, item, test }) =>
          test === undefined
            ? `${source.name} · ${t(`platform-ops-sources.kind.${item.kind}`)}`
            : `${source.name} · ${test.group} · ${test.name}`,
      },
      {
        id: 'state',
        header: t('platform-ops-sources.column.state'),
        kind: 'status',
        cell: ({ state, colour }) => (
          <StateLabel
            label={t(`platform-ops-sources.state.${state}`)}
            tone={TONE[colour]}
            code={state}
            wrap
            testId="platform-ops-sources.item.state"
          />
        ),
      },
      {
        id: 'value',
        header: t('platform-ops-sources.column.value'),
        cell: value,
      },
      {
        id: 'measured',
        header: t('platform-ops-sources.column.measured'),
        kind: 'time',
        cell: ({ item, clock, test }) =>
          item.measuredAt === null || test !== undefined ? null : <Measured at={item.measuredAt} clock={clock} />,
      },
      {
        id: 'tests',
        header: t('platform-ops-sources.column.tests'),
        cell: ({ source, item, test, open }) =>
          item.passedTests.length === 0 || test !== undefined ? null : (
            <DisclosureTrigger
              open={open}
              onToggle={() => toggle(source.id)}
              testId="platform-ops-sources.item.tests"
              summary={t('platform-ops-sources.tests.passed')}
            />
          ),
      },
    ],
    [t, value, toggle],
  );
}

/** How a source comes and goes: the page has no control for it (module comment). */
function Manage() {
  const { t } = useI18n();
  return (
    <p className="text-sm text-gray-600" data-testid="platform-ops-sources.manage">
      {t('platform-ops-sources.manage')}{' '}
      <a
        className="inline-flex min-h-11 items-center text-blue-800 underline md:min-h-8"
        href={SOURCES_GUIDE}
        target="_blank"
        rel="noopener noreferrer"
        data-testid="platform-ops-sources.guide"
      >
        {t('platform-ops-sources.guide')}
      </a>
    </p>
  );
}

export function PlatformOpsSourcesScreen() {
  const { t } = useI18n();
  const admin = usePlatformAdmin();
  const { sources, clock, error, now, reload } = useOpsSources(admin === true);
  const [opened, setOpened] = useState<readonly string[]>([]);
  const toggle = useCallback(
    (source: string) =>
      setOpened((ids) => (ids.includes(source) ? ids.filter((id) => id !== source) : [...ids, source])),
    [],
  );
  const columns = useColumns(toggle);
  const items = useMemo(
    () =>
      clock === null || sources === null
        ? []
        : sources.flatMap((source) =>
            source.items
              .flatMap((item) => rowsOf({ source, item, clock, open: opened.includes(source.id) }, now))
              .map((row): Item => ({ row, columns })),
          ),
    [sources, clock, now, opened, columns],
  );
  if (admin === null)
    return (
      <p className="p-4" data-testid="platform-ops-sources.waiting">
        {t('platform-ops-sources.loading')}
      </p>
    );
  if (!admin) return <NotAvailable testId="platform-ops-sources.forbidden" />;
  const state: ReadStateProps = {
    read: { answer: sources, error, reload },
    failed: 'platform-ops-sources.failed',
    loading: 'platform-ops-sources.loading',
    testId: 'platform-ops-sources',
  };
  return (
    <FullListPage<Item>
      listId="platform.ops-sources"
      title={t('platform-ops-sources.title')}
      info={
        <Info topic={t('platform-ops-sources.title')} testId="platform-ops-sources.info">
          {t('platform-ops-sources.info')}
        </Info>
      }
      intro={
        <>
          <Manage />
          {/* a failed re-read stands above the results read before */}
          <StaleFailure {...state} />
        </>
      }
      items={items}
      getKey={itemKey}
      Row={ColumnRow}
      same={sameValue}
      rowAttributes={itemAttributes}
      uncounted
      ready={sources !== null}
      empty={
        sources === null ? (
          <ReadState {...state} />
        ) : (
          <p className="text-gray-600" data-testid="platform-ops-sources.empty">
            {t('platform-ops-sources.empty')}
          </p>
        )
      }
      testId="platform-ops-sources.list"
    />
  );
}
