// The operations page (06-web.md section 7.7, route `/platform/operations`, right platform:admin; ADR-4753): the state of
// every item the hub stores at a glance - the numbers per colour as the hub keeps them, then the ten worst items
// (`operations-list.tsx`) with the way to all of them (`PlatformOperationsAllScreen.tsx`). Without an item it shows one
// sentence. Anyone but a platform admin gets the neutral "not available" page (06-web.md section 12.6), and nothing is
// asked for.
import '../../../core/i18n/lazy/platform-operations';
import { formatNumber } from '../../../core/i18n';
import { COLOURS, isOld, type Operations } from '../../../core/platform/operations';
import { Card } from '../../calm/Card';
import { type Figure, Overview, OVERVIEW_LIMIT } from '../../calm/Overview';
import { Page, PageHead } from '../../calm/Page';
import { ReadState, StaleFailure } from '../../calm/ReadState';
import { ResponsiveTable } from '../../calm/ResponsiveTable';
import { useI18n } from '../../i18n';
import { NotAvailable } from '../errors/pages';
import { usePlatformAdmin } from '../platform-fleet/usePlatformAdmin';
import {
  COLOUR_TONE,
  OperationsInfo,
  operationsRows,
  rowAttributes,
  rowKey,
  useOperationsColumns,
} from './operations-list';
import { OPERATIONS_ALL_PATH } from './paths';
import { useOperations } from './useOperations';

const TEXTS = {
  failed: 'platform-operations.failed',
  loading: 'platform-operations.loading',
  testId: 'platform-operations',
} as const;

/** The numbers per colour and the ten worst items, as the hub gave them. */
function Items({ answer, now }: { readonly answer: Operations; readonly now: number }) {
  const { t, locale } = useI18n();
  const columns = useOperationsColumns();
  // numbers whose time has ended speak of old data: a dash, never a number the page counts itself (E-101)
  const summary = answer.summary !== null && !isOld(answer.summary, now) ? answer.summary : null;
  const figures = COLOURS.map(
    (colour): Figure => ({
      id: colour,
      label: t(`platform-operations.colour.${colour}`),
      value: summary === null ? '–' : formatNumber(summary[colour], locale),
      ring: COLOUR_TONE[colour],
    }),
  );
  return (
    <Overview
      figures={figures}
      total={summary?.total ?? null}
      more={answer.truncated}
      allTo={OPERATIONS_ALL_PATH}
      testId="platform-operations.overview"
    >
      {/* no number beside the card's title: the link below the card names the hub's total (rule E-58) */}
      <Card title={t('platform-operations.worst')} testId="platform-operations.list">
        <ResponsiveTable
          label={t('platform-operations.worst')}
          columns={columns}
          rows={operationsRows(answer.items, now)}
          getKey={rowKey}
          rowAttributes={rowAttributes}
          testId="platform-operations.table"
        />
      </Card>
    </Overview>
  );
}

export function PlatformOperationsScreen() {
  const { t } = useI18n();
  const admin = usePlatformAdmin();
  const read = useOperations(admin === true, 'state', OVERVIEW_LIMIT);
  if (admin === false) return <NotAvailable testId="platform-operations.forbidden" />;
  return (
    <Page
      head={
        <PageHead title={t('platform-operations.title')} info={<OperationsInfo />} testId="platform-operations.head" />
      }
      testId="platform-operations.screen"
    >
      {read.answer === null ? (
        <ReadState read={read} {...TEXTS} />
      ) : (
        <>
          <StaleFailure read={read} {...TEXTS} />
          {read.answer.items.length === 0 ? (
            <p className="text-sm text-gray-600" data-testid="platform-operations.empty">
              {t('platform-operations.empty')}
            </p>
          ) : (
            <Items answer={read.answer} now={read.now} />
          )}
        </>
      )}
    </Page>
  );
}
