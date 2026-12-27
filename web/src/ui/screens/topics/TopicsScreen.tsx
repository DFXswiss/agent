// The list of topics (ADR-906 section 10, "Sidebar"; work package WM-18): the landing page `/o/:org/topics`, a page of
// the category "Tasks", with the first ten topics by name and "Show all {n}", and its full list `/o/:org/topics/all`
// in the shared sub-page shell with a search over name and key prefix (calm pages C3 and C4, ADR-796). A topic leads to
// its shell (`TopicShell.tsx`). The sidebar shows the first eight topics and the open one from `lg`
// (`ui/work/SidebarTopics.tsx`); this page is the one place of the list, also on a phone and on the icon rail.
//
// A topic is a sealed object of the organization: the hub can neither order, count nor search it (ADR-046), so the
// client orders the topics by name as the agent tool does, and the landing page's "Show all {n}" and the full list count
// and search what the reader opened (D-906-11, cases 2 and 5, recommendation (a)). A new topic is created in the capture form, as today
// ("New topic" of `TicketForm.tsx`); the empty state says so. The full list orders by name (the default) or by key
// prefix. A failed read is said by the calm read state (`ReadState`, and `StaleFailure` above the topics of an earlier
// read, which stay).
import { useMemo } from 'react';
import { Link, useParams } from 'react-router-dom';
import type { Topic } from '../../../core/tasks/tickets';
import { FullListPage, type SortDef } from '../../calm/FullListPage';
import { Overview, OverviewList } from '../../calm/Overview';
import { Info } from '../../calm/Info';
import { Page, PageHead } from '../../calm/Page';
import { ReadState, StaleFailure } from '../../calm/ReadState';
import { useI18n } from '../../i18n';
import type { RowProps } from '../../lists/WindowedList';
import { topicPath } from '../../work/topicViews';
import { readView, usePrefixes, useTopicList, type TopicList } from './hooks';
import '../../../core/i18n/lazy/worknav';

/** A topic with its key prefix, as a row shows it. */
interface TopicItem extends Topic {
  readonly org: string;
  readonly prefix: string | null;
}

/** One topic: its name as the link to its shell, its key prefix beside it. */
function TopicRow({ item }: RowProps<TopicItem>) {
  return (
    <Link
      className="flex min-h-11 min-w-0 items-center gap-2 text-theme-accent-text underline [overflow-wrap:anywhere]"
      to={topicPath(item.org, item.id)}
      data-testid="topics.link"
      data-topic={item.id}
    >
      <span className="min-w-0">{item.name}</span>
      {item.prefix !== null && (
        <span className="shrink-0 font-mono text-xs text-theme-text-muted no-underline" data-testid="topics.prefix">
          {item.prefix}
        </span>
      )}
    </Link>
  );
}

const keyOf = (item: TopicItem): string => item.id;

/** Two topics by their key prefixes in code-point order (as their names are ordered), a topic without one last. */
function byPrefix(a: { readonly prefix: string | null }, b: { readonly prefix: string | null }): number {
  if (a.prefix === b.prefix) return 0;
  if (a.prefix === null) return 1;
  if (b.prefix === null) return -1;
  return a.prefix < b.prefix ? -1 : 1;
}

/** The topics of the route's organization with their key prefixes. */
function useItems(org: string): {
  readonly list: TopicList & { readonly retry: () => void };
  readonly items: TopicItem[];
} {
  // the topics and their prefixes are read again at every visit (06-web.md section 12.2a)
  const list = useTopicList(org, true);
  const prefixes = usePrefixes(org);
  return { list, items: list.topics.map((topic) => ({ ...topic, org, prefix: prefixes.get(topic.id) ?? null })) };
}

/** The calm read state of the topics: loading, or a failed read with its reason and "Reload" (`testId` the prefix of
 *  its test IDs). */
function TopicsRead({
  list,
  stale,
  testId,
}: {
  readonly list: TopicList & { readonly retry: () => void };
  /** Above the topics of an earlier read (`StaleFailure`), else in their place (`ReadState`). */
  readonly stale: boolean;
  readonly testId: string;
}) {
  const props = {
    read: readView(list),
    failed: stale ? 'worknav.topics.stale' : 'worknav.topics.failed',
    loading: 'worknav.topics.loading',
    testId,
  };
  return stale ? <StaleFailure {...props} /> : <ReadState {...props} />;
}

/** What the page shows without a topic: loading, a failed read, or the empty state (also for a reader who cannot open
 *  the organization's sealed events, who has no topic: invariant 16). */
function NoTopics({ list }: { readonly list: TopicList & { readonly retry: () => void } }) {
  const { t } = useI18n();
  if (list.status !== 'ready') return <TopicsRead list={list} stale={false} testId="topics" />;
  return (
    <p className="text-sm text-theme-text-body" data-testid="topics.empty">
      {t('worknav.topics.empty')}
    </p>
  );
}

/** The landing page `/o/:org/topics` (module comment). */
export function TopicsScreen() {
  const { org } = useParams() as { readonly org: string };
  const { t } = useI18n();
  const { list, items } = useItems(org);
  return (
    <Page
      head={
        <PageHead
          title={t('worknav.topics.title')}
          info={
            <Info topic={t('worknav.topics.title')} testId="topics.info">
              {t('worknav.topics.intro')}
            </Info>
          }
          testId="topics.head"
        />
      }
      testId="topics"
      data={{ 'data-read': String(list.status === 'ready') }}
    >
      {items.length === 0 ? (
        <NoTopics list={list} />
      ) : (
        <>
          {/* a failed read of this visit: said above the topics of the earlier read, which stay */}
          <TopicsRead list={list} stale testId="topics.stale" />
          {/* the first ten and "Show all {n}" to the full list with more (C3) */}
          <Overview total={items.length} allTo={`/o/${encodeURIComponent(org)}/topics/all`} testId="topics.overview">
            <OverviewList<TopicItem>
              items={items}
              getKey={keyOf}
              Row={TopicRow}
              label={t('worknav.topics.title')}
              testId="topics.list"
            />
          </Overview>
        </>
      )}
    </Page>
  );
}

/** The full list `/o/:org/topics/all` (module comment). */
export function TopicsAllScreen() {
  const { org } = useParams() as { readonly org: string };
  const { t } = useI18n();
  const { list, items } = useItems(org);
  const sorts = useMemo<readonly SortDef<TopicItem>[]>(
    () => [
      // by name: the order the topics come in (`selectTopics`)
      { id: 'name', label: t('worknav.topics.sort.name'), compare: () => 0 },
      { id: 'key', label: t('worknav.topics.sort.key'), compare: byPrefix },
    ],
    [t],
  );
  return (
    <FullListPage<TopicItem>
      title={t('worknav.topics.all')}
      back={{ to: `/o/${encodeURIComponent(org)}/topics`, label: t('worknav.topics.back') }}
      searchLabel={t('worknav.topics.search')}
      searchPlaceholder={t('worknav.topics.search')}
      listId="topics"
      items={items}
      getKey={keyOf}
      Row={TopicRow}
      text={(item) => `${item.prefix ?? ''} ${item.name}`}
      sorts={sorts}
      ready={list.status === 'ready' || items.length > 0}
      testId="topics.page"
      // the mark that this visit's read is back (06-web.md section 12.2a), and a failed read above the topics of the
      // earlier read, which stay
      intro={
        <>
          <span hidden data-testid="topics.page.read" data-read={list.status === 'ready'} />
          {items.length > 0 && <TopicsRead list={list} stale testId="topics.stale" />}
        </>
      }
      rowAttributes={(item) => ({ 'data-testid': 'topics.item', 'data-topic': item.id })}
      empty={<NoTopics list={list} />}
    />
  );
}
