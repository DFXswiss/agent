// The operations sources (06-web.md section 7.7, ADR-4755; right platform:admin): every result of every registered
// source, a hub environment or the live tests, in one list - the source and what was measured, its state as a ring with
// its word, the measured values and when they were measured. The page shows what the hub stored and contacts no
// environment; a result is grey from the moment its `stale_at` passes (`shownResult`). Sources are registered and
// retired with the command of the runbook, so the page has no form.
import '../../../core/i18n/lazy/platform-ops-sources';
import { useMemo } from 'react';
import { exactTime } from '../../../core/calm/time';
import { formatNumber, localTimeZone } from '../../../core/i18n';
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
import { ReadState } from '../../calm/ReadState';
import type { Column } from '../../calm/ResponsiveTable';
import { StateLabel } from '../../calm/StateLabel';
import { TimeLabel } from '../../calm/TimeLabel';
import type { Tone } from '../../calm/tone';
import { useI18n } from '../../i18n';
import { NotAvailable } from '../errors/pages';
import { sameValue } from '../members/lists';
import { usePlatformAdmin } from '../platform-fleet/usePlatformAdmin';
import { useOpsSources } from './useOpsSources';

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

/** The measured values of a result in words, null where it has none. */
function useValue(): (item: OpsResult) => string | null {
  const { t, locale } = useI18n();
  return useMemo(() => {
    const options = { locale, timeZone: localTimeZone() };
    const numbers = (value: OpsResult['value'], ...keys: readonly string[]) => {
      const found = keys.map((key) => value[key]);
      return found.every((each) => typeof each === 'number')
        ? Object.fromEntries(keys.map((key, index) => [key, formatNumber(found[index] as number, locale)]))
        : null;
    };
    return ({ kind, value }) => {
      if (kind === 'backup') {
        const last = typeof value.last_success_at === 'string' ? Date.parse(value.last_success_at) : Number.NaN;
        return Number.isNaN(last)
          ? null
          : t('platform-ops-sources.value.backup', { time: exactTime(last, { ...options, now: Date.now() }) });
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
  const state = (
    <ReadState
      read={{ answer: sources, error, reload }}
      failed="platform-ops-sources.failed"
      loading="platform-ops-sources.loading"
      testId="platform-ops-sources"
    />
  );
  return (
    <FullListPage<Item>
      listId="platform.ops-sources"
      title={t('platform-ops-sources.title')}
      info={
        <Info topic={t('platform-ops-sources.title')} testId="platform-ops-sources.info">
          {t('platform-ops-sources.info')}
        </Info>
      }
      // a failed re-read stands above the results read before
      {...(sources !== null && error !== null && { intro: state })}
      items={items}
      getKey={itemKey}
      Row={ColumnRow}
      same={sameValue}
      rowAttributes={itemAttributes}
      uncounted
      ready={sources !== null}
      empty={
        sources === null ? (
          state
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
