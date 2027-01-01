// The full lists of the records of one pull request in one organization (docs/platform/pull-request-records.md, "The
// page"; calm pages C4), on the sub-page of its page (`/github/:owner/:repo/pull/:number/all`), whose section shows the
// first ten of each (`PullRecords.tsx`):
//
// - `RecordsAll` (`?list=records&org=`): every record of its earlier heads, the newest or the oldest first as the
//   hub orders them (`useHubView`), read in pages while scrolling, with a search over the kind and the head.
// - `FindingsAll` (`?list=findings&org=&record=`): every finding of one review (at most 50), merge blockers first or in
//   the order of the review, both made by the hub (`order`), with a search over the class, the harm and the position.
// - `BlockersAll` (`?list=blockers&org=`): everything the stored decision of the head names as missing, in the hub's
//   order or by the words (`?sort=`), with a search over them.
//
// An address without a valid organization or record says that there is none and reads nothing.
import '../../core/i18n/lazy/pulls';
import '../../core/i18n/lazy/records';
import { useCallback, useMemo } from 'react';
import { SORT_KEY } from '../../core/calm/query';
import { type PullRef, pullLabel } from '../../core/pulls/address';
import { deepLinkPath } from '../../core/pulls/deeplink';
import { type FindingOrder, readFindings, readPull, readRecords, type RecordRow } from '../../core/records/api';
import { blockerWords, type Finding, isUuid } from '../../core/records/model';
import { ColumnRow } from '../calm/ColumnRow';
import { FullListPage, type SortDef } from '../calm/FullListPage';
import { asGiven, byText } from '../calm/orders';
import { useHubView } from '../calm/useHubView';
import { useQueryParam } from '../calm/useQuery';
import { useI18n } from '../i18n';
import type { RowProps } from '../lists/WindowedList';
import { useHubPages } from '../merges/pages';
import { ListState } from '../merges/parts';
import { useAppEnv } from '../shell/context';
import {
  findingAttributes,
  type FindingItem,
  findingKey,
  recordAttributes,
  type RecordItem,
  recordKey,
  useFindingColumns,
  useKindLabel,
  useRecordColumns,
} from './PullRecords';

function RecordLine({ item }: RowProps<RecordItem>) {
  const columns = useRecordColumns(true);
  return <ColumnRow item={{ row: item, columns }} />;
}

export function RecordsAll({ pull }: { readonly pull: PullRef }) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const kind = useKindLabel();
  const [org] = useQueryParam('org');
  const known = isUuid(org);
  const { view, took, controls } = useHubView<RecordItem>();
  const read = useHubPages<{ readonly rows: readonly RecordRow[]; readonly next: string | null }>(
    `records ${org} ${view.sort}`,
    known
      ? async (before) => {
          const page = took(await readRecords(app.tasks, org, pull, before, { earlier: true, view }));
          return { rows: page.rows, next: page.nextCursor };
        }
      : null,
  );
  const items = useMemo(() => read.pages.flatMap((page) => page.rows.map((row) => ({ org, row }))), [read.pages, org]);
  const name = pullLabel(pull);
  return (
    <FullListPage<RecordItem>
      title={t('records.earlier.all.title', { name })}
      back={{ to: deepLinkPath(pull), label: t('pulls.deeplink.all.back', { name }) }}
      listId="pulls.deeplink"
      items={items}
      getKey={recordKey}
      Row={RecordLine}
      rowAttributes={recordAttributes}
      text={({ row }) => `${kind(row)} ${row.record.head_sha}`}
      searchLabel={t('records.earlier.all.search')}
      searchPlaceholder={t('records.earlier.all.search')}
      {...(controls.sorts !== undefined && { sorts: controls.sorts })}
      sortStays
      ready={read.status === 'ready'}
      hasMore={read.hasMore}
      loading={read.loading}
      failed={read.failed}
      onLoadMore={read.loadMore}
      testId="records.earlier.all"
      empty={
        <ListState
          on
          read={known ? read : { status: 'ready', code: null }}
          words={{ loading: 'records.loading', failed: 'records.failed', none: 'records.earlier.none' }}
          testId="records.earlier.all"
        />
      }
    />
  );
}

function FindingLine({ item }: RowProps<FindingItem>) {
  const columns = useFindingColumns();
  return <ColumnRow item={{ row: item, columns }} />;
}

export function FindingsAll({ pull }: { readonly pull: PullRef }) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const [org] = useQueryParam('org');
  const [record] = useQueryParam('record');
  const [sort] = useQueryParam(SORT_KEY);
  const order: FindingOrder = sort === 'position' ? 'position' : 'class';
  const known = isUuid(org) && isUuid(record);
  const read = useHubPages<{ readonly findings: readonly Finding[]; readonly next: null }>(
    `findings ${org} ${record} ${order}`,
    known ? async () => ({ findings: await readFindings(app.tasks, org, record, order), next: null }) : null,
  );
  const items = useMemo(
    () => read.pages.flatMap((page) => page.findings.map((finding): FindingItem => ({ finding }))),
    [read.pages],
  );
  // the hub makes both orders: the rows stay as it answered them
  const sorts = useMemo<readonly SortDef<FindingItem>[]>(
    () => [
      { id: 'class', label: t('records.findings.all.sort.class'), compare: asGiven },
      { id: 'position', label: t('records.findings.all.sort.position'), compare: asGiven },
    ],
    [t],
  );
  const text = useCallback(
    ({ finding }: FindingItem) =>
      [
        t('records.finding.position', { position: String(finding.position) }),
        t(`records.class.${finding.class}`),
        finding.harm === null ? '' : t(`records.harm.${finding.harm}`),
      ].join(' '),
    [t],
  );
  const name = pullLabel(pull);
  return (
    <FullListPage<FindingItem>
      title={t('records.findings.all.title', { name })}
      back={{ to: deepLinkPath(pull), label: t('pulls.deeplink.all.back', { name }) }}
      listId="pulls.deeplink"
      items={items}
      getKey={findingKey}
      Row={FindingLine}
      rowAttributes={findingAttributes}
      text={text}
      searchLabel={t('records.findings.all.search')}
      searchPlaceholder={t('records.findings.all.search')}
      sorts={sorts}
      ready={read.status === 'ready'}
      testId="records.findings.all"
      empty={
        <ListState
          on
          read={known ? read : { status: 'ready', code: null }}
          words={{ loading: 'records.loading', failed: 'records.failed', none: 'records.findings.none' }}
          testId="records.findings.all"
        />
      }
    />
  );
}

/** One blocker of the stored decision; a code may stand more than once, so its place tells it apart. */
interface BlockerItem {
  readonly code: string;
  readonly place: number;
}

const blockerKey = ({ code, place }: BlockerItem): string => `${place} ${code}`;
const blockerAttributes = ({ code }: BlockerItem) => ({
  'data-testid': 'records.decision.blocker',
  'data-reason': code,
});

function BlockerLine({ item: { code } }: RowProps<BlockerItem>) {
  const { t } = useI18n();
  return (
    <p className="m-0 min-w-0 text-sm text-gray-900 [overflow-wrap:anywhere] first-letter:uppercase">
      {t(blockerWords(code), { code })}
    </p>
  );
}

export function BlockersAll({ pull }: { readonly pull: PullRef }) {
  const { app } = useAppEnv();
  const { t, locale } = useI18n();
  const [org] = useQueryParam('org');
  const known = isUuid(org);
  const read = useHubPages<{ readonly codes: readonly string[]; readonly next: null }>(
    `blockers ${org}`,
    known ? async () => ({ codes: (await readPull(app.tasks, org, pull)).decision?.blockers ?? [], next: null }) : null,
  );
  const items = useMemo(
    () => read.pages.flatMap(({ codes }) => codes.map((code, place): BlockerItem => ({ code, place }))),
    [read.pages],
  );
  const text = useCallback(({ code }: BlockerItem) => t(blockerWords(code), { code }), [t]);
  const sorts = useMemo<readonly SortDef<BlockerItem>[]>(
    () => [
      { id: 'given', label: t('records.decision.blockers.all.sort.given'), compare: asGiven },
      { id: 'name', label: t('records.decision.blockers.all.sort.name'), compare: byText(text, locale) },
    ],
    [t, text, locale],
  );
  const name = pullLabel(pull);
  return (
    <FullListPage<BlockerItem>
      title={t('records.decision.blockers.all.title', { name })}
      back={{ to: deepLinkPath(pull), label: t('pulls.deeplink.all.back', { name }) }}
      listId="pulls.deeplink"
      items={items}
      getKey={blockerKey}
      Row={BlockerLine}
      rowAttributes={blockerAttributes}
      text={text}
      searchLabel={t('records.decision.blockers.all.search')}
      searchPlaceholder={t('records.decision.blockers.all.search')}
      sorts={sorts}
      ready={read.status === 'ready'}
      testId="records.decision.blockers.all"
      empty={
        <ListState
          on
          read={known ? read : { status: 'ready', code: null }}
          words={{ loading: 'records.loading', failed: 'records.failed', none: 'records.decision.blockers.none' }}
          testId="records.decision.blockers.all"
        />
      }
    />
  );
}
