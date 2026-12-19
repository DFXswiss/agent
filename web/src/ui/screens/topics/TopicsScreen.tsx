// The list of topics (ADR-906 section 10, "Sidebar"; work package WM-18): the landing page `/o/:org/topics`, a page of
// the category "Tasks", with the first ten topics by name and "Show all topics", and its full list `/o/:org/topics/all`
// in the shared sub-page shell with a search over name and key prefix (calm pages C3 and C4, ADR-796). A topic leads to
// its shell (`TopicShell.tsx`). The sidebar shows the first eight topics and the open one from `lg`
// (`ui/work/SidebarTopics.tsx`); this page is the one place of the list, also on a phone and on the icon rail.
//
// A topic is a sealed object of the organization: the hub can neither order, count nor search it (ADR-046), so the
// client orders the topics by name as the agent tool does and the full list counts and searches what the reader opened
// (D-906-11, cases 2 and 5). The landing page states no number. A new topic is created in the capture form, as today
// ("New topic" of `TicketForm.tsx`); the empty state says so.
import { useState } from 'react';
import { Link, useParams } from 'react-router-dom';
import type { Topic } from '../../../core/tasks/tickets';
import { FullListPage } from '../../calm/FullListPage';
import { OVERVIEW_LIMIT, OverviewList } from '../../calm/Overview';
import { Page, PageHead } from '../../calm/Page';
import { useI18n } from '../../i18n';
import type { RowProps } from '../../lists/WindowedList';
import { topicPath } from '../../work/topicViews';
import { usePrefixes, useTopicList, type TopicList } from './hooks';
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

/** What the page shows without a topic: loading, a failed pull with "Try again", or the empty state. */
function NoTopics({ list }: { readonly list: TopicList & { readonly retry: () => void } }) {
  const { t, error } = useI18n();
  // the failure a retry answers: "Try again" stays (focusable, ignoring activation) while the topics are pulled again,
  // so its focus never falls to the page's body
  const [retried, setRetried] = useState<string | null>(null);
  const failed = list.status === 'error' ? list.code : list.status === 'loading' ? retried : null;
  if (list.status === 'loading' && failed === null) {
    return (
      <p className="text-sm text-theme-text-muted" role="status" data-testid="topics.loading">
        {t('worknav.topics.loading')}
      </p>
    );
  }
  if (failed !== null) {
    const busy = list.status === 'loading';
    return (
      <p className="flex flex-wrap items-center gap-2 text-sm text-theme-danger-text" role="alert" data-code={failed}>
        <span data-testid="topics.failed">{t('worknav.topics.failed', { reason: error(failed).title })}</span>
        <button
          type="button"
          className="min-h-11 rounded border border-theme-border px-4 text-theme-text aria-disabled:cursor-progress"
          aria-disabled={busy || undefined}
          onClick={() => {
            if (busy) return;
            setRetried(failed);
            list.retry();
          }}
          data-testid="topics.retry"
        >
          {t('worknav.retry')}
        </button>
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
  const { t } = useI18n();
  const { list, items } = useItems(org);
  return (
    <Page
      head={<PageHead title={t('worknav.topics.title')} testId="topics.head" />}
      testId="topics"
      data={{ 'data-read': String(list.status === 'ready') }}
    >
      <p className="text-sm text-theme-text-body">{t('worknav.topics.intro')}</p>
      {items.length === 0 ? (
        <NoTopics list={list} />
      ) : (
        <>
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
              {t('worknav.topics.show-all')}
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
      // the mark that this visit's read is back (06-web.md section 12.2a); it shows nothing
      intro={<span hidden data-testid="topics.page.read" data-read={list.status === 'ready'} />}
      rowAttributes={(item) => ({ 'data-testid': 'topics.item', 'data-topic': item.id })}
      empty={<NoTopics list={list} />}
    />
  );
}
