// The list of topics (ADR-906 section 10, "Sidebar"; work package WM-18): the landing page `/o/:org/topics`, a page of
// the category "Tasks", with the first ten topics by name and "Show all {n}", and its full list `/o/:org/topics/all`
// in the shared sub-page shell with a search over name and key prefix (calm pages C3 and C4, ADR-796). A topic leads to
// its shell (`TopicShell.tsx`). The sidebar shows the first eight topics and the open one from `lg`
// (`ui/work/SidebarTopics.tsx`); this page is the one place of the list, also on a phone and on the icon rail.
//
// A topic is a sealed object of the organization: the hub can neither order, count nor search it (ADR-046), so the
// client orders the topics by name as the agent tool does, and the landing page's "Show all {n}" and the full list count
// and search what the reader opened (D-906-11, cases 2 and 5, recommendation (a)). A new topic is created in the capture form, as today
// ("New topic" of `TicketForm.tsx`); the empty state says so.
import { Link, useParams } from 'react-router-dom';
import { formatNumber } from '../../../core/i18n';
import type { Topic } from '../../../core/tasks/tickets';
import { FullListPage } from '../../calm/FullListPage';
import { OVERVIEW_LIMIT, OverviewList } from '../../calm/Overview';
import { Page, PageHead } from '../../calm/Page';
import { useI18n } from '../../i18n';
import type { RowProps } from '../../lists/WindowedList';
import { topicPath } from '../../work/topicViews';
import { usePrefixes, useTopicList, type TopicList } from './hooks';
import { type Failure, ReadFailed, useFailure } from './ReadFailed';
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

/** What the page shows without a topic: loading, a failed read with "Try again", or the empty state (also for a reader
 *  who cannot open the organization's sealed events, who has no topic: invariant 16). */
function NoTopics({ list, failure }: { readonly list: TopicList; readonly failure: Failure }) {
  const { t } = useI18n();
  if (failure.failed !== null) return <ReadFailed failure={failure} kept={false} testId="topics.failed" />;
  if (list.status === 'loading') {
    return (
      <p className="text-sm text-theme-text-muted" role="status" data-testid="topics.loading">
        {t('worknav.topics.loading')}
      </p>
    );
  }
  return (
    <p className="text-sm text-theme-text-body" data-testid="topics.empty">
      {t('worknav.topics.empty')}
    </p>
  );
}

/** The landing page `/o/:org/topics` (module comment). */
export function TopicsScreen() {
  const { org } = useParams() as { readonly org: string };
  const { t, locale } = useI18n();
  const { list, items } = useItems(org);
  const failure = useFailure(list);
  return (
    <Page
      head={<PageHead title={t('worknav.topics.title')} testId="topics.head" />}
      testId="topics"
      data={{ 'data-read': String(list.status === 'ready') }}
    >
      <p className="text-sm text-theme-text-body">{t('worknav.topics.intro')}</p>
      {items.length === 0 ? (
        <NoTopics list={list} failure={failure} />
      ) : (
        <>
          {/* a failed read of this visit: said above the topics of the earlier read, which stay */}
          <ReadFailed failure={failure} kept testId="topics.stale" />
          <OverviewList<TopicItem>
            items={items}
            getKey={keyOf}
            Row={TopicRow}
            label={t('worknav.topics.title')}
            testId="topics.list"
          />
          {items.length > OVERVIEW_LIMIT && (
            <Link
              className="inline-flex min-h-11 items-center self-start text-sm text-theme-accent-text underline"
              to={`/o/${encodeURIComponent(org)}/topics/all`}
              data-testid="topics.show-all"
            >
              {t('calm.overview.show-all', { count: formatNumber(items.length, locale) })}
            </Link>
          )}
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
  const failure = useFailure(list);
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
      ready={list.status === 'ready' || items.length > 0}
      testId="topics.page"
      // the mark that this visit's read is back (06-web.md section 12.2a), and a failed read above the topics of the
      // earlier read, which stay
      intro={
        <>
          <span hidden data-testid="topics.page.read" data-read={list.status === 'ready'} />
          {items.length > 0 && <ReadFailed failure={failure} kept testId="topics.stale" />}
        </>
      }
      rowAttributes={(item) => ({ 'data-testid': 'topics.item', 'data-topic': item.id })}
      empty={<NoTopics list={list} failure={failure} />}
    />
  );
}
