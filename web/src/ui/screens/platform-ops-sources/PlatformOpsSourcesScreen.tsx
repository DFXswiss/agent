// The operations sources (06-web.md section 7.7, ADR-4755; right platform:admin): every result of every registered
// source, a hub environment or the live tests, in one list - the source and what was measured, its state as a ring with
// its word, the measured values and when they were measured. The page shows what the hub stored and contacts no
// environment; a result is grey from the moment its `stale_at` passes (`shownResult`). Sources are registered and
// retired with a command, so the page has no form and says so with the way to the guide (06-web.md section 12.3c C11).
import '../../../core/i18n/lazy/platform-ops-sources';
import { type ReactNode, useMemo } from 'react';
import { formatNumber } from '../../../core/i18n';
import {
  type Colour,
  type OpsResult,
  type OpsSource,
  type ResultState,
  shownResult,
} from '../../../core/platform/ops-sources';
import { type ColumnItem, ColumnRow } from '../../calm/ColumnRow';
import { FullListPage } from '../../calm/FullListPage';
import { Info } from '../../calm/Info';
import { ReadState, type ReadStateProps, StaleFailure } from '../../calm/ReadState';
import type { Column } from '../../calm/ResponsiveTable';
import { StateLabel } from '../../calm/StateLabel';
import { TimeLabel } from '../../calm/TimeLabel';
import { TimeSentence } from '../../calm/TimeSentence';
import type { Tone } from '../../calm/tone';
import { useI18n } from '../../i18n';
import { NotAvailable } from '../errors/pages';
import { sameValue } from '../members/lists';
import { usePlatformAdmin } from '../platform-fleet/usePlatformAdmin';
import { useOpsSources } from './useOpsSources';

/** How sources are registered and retired and what reports to them, on GitHub. */
export const SOURCES_GUIDE =
  'https://github.com/DFXswiss/agent/blob/develop/docs/platform/runbooks/hub-operation.md#27-the-operations-sources-adr-4755';

const TONE: Readonly<Record<Colour, Tone>> = { green: 'good', yellow: 'warn', red: 'bad', grey: 'neutral' };

/** One result of one source as a row. */
interface Row {
  readonly source: OpsSource;
  readonly item: OpsResult;
  readonly state: ResultState;
  readonly colour: Colour;
}

type Item = ColumnItem<Row>;

const itemKey = ({ row }: Item) => `${row.source.id}/${row.item.kind}`;
const itemAttributes = ({ row }: Item) => ({
  'data-testid': 'platform-ops-sources.item',
  'data-kind': row.item.kind,
  'data-state': row.state,
  'data-colour': row.colour,
});

/** The measured values of a result in words, null where it has none; of a backup the age of the last good one, which
 *  the time label counts on in the browser from the stored time. */
function useValue(): (item: OpsResult) => ReactNode {
  const { t, locale } = useI18n();
  return useMemo(() => {
    const numbers = (value: OpsResult['value'], ...keys: readonly string[]) => {
      const found = keys.map((key) => value[key]);
      return found.every((each) => typeof each === 'number')
        ? Object.fromEntries(keys.map((key, index) => [key, formatNumber(found[index] as number, locale)]))
        : null;
    };
    return ({ kind, value }) => {
      if (kind === 'backup') {
        const last = typeof value.last_success_at === 'string' ? Date.parse(value.last_success_at) : Number.NaN;
        return Number.isNaN(last) ? null : (
          <TimeSentence
            text={(time) => t('platform-ops-sources.value.backup', { time })}
            at={last}
            testId="platform-ops-sources.item.backup"
          />
        );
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

function useColumns(): readonly Column<Row>[] {
  const { t } = useI18n();
  const value = useValue();
  return useMemo(
    (): readonly Column<Row>[] => [
      {
        id: 'result',
        header: t('platform-ops-sources.column.result'),
        kind: 'title',
        cell: ({ source, item }) => `${source.name} · ${t(`platform-ops-sources.kind.${item.kind}`)}`,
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
        cell: ({ item }) => value(item),
      },
      {
        id: 'measured',
        header: t('platform-ops-sources.column.measured'),
        kind: 'time',
        cell: ({ item }) =>
          item.measuredAt === null ? null : (
            <TimeLabel at={item.measuredAt} testId="platform-ops-sources.item.measured" />
          ),
      },
    ],
    [t, value],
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
  const { sources, error, now, reload } = useOpsSources(admin === true);
  const columns = useColumns();
  const items = useMemo(
    () =>
      (sources ?? []).flatMap((source) =>
        source.items.map((item): Item => ({ row: { source, item, ...shownResult(item, now) }, columns })),
      ),
    [sources, now, columns],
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
