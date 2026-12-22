// The shell of an open topic (ADR-906 section 10, "Sidebar"; work package WM-18): route `/o/:org/topics/:topic` with
// the topic's views below it (`ui/work/topicViews.tsx`). The shell finds the topic of the route among the
// organization's topics (`useTopicList`) and renders the view of the address with the topic as its context
// (`useTopicView` of `context.ts`). Below `lg`, where the sidebar shows no tree, the views of the topic are the page bar
// above the view - the look of the sub-navigation of a category (`shell/CategoryNav.tsx`) -, so a phone reaches every
// view; from `lg` the sidebar shows them below the topic (`ui/work/SidebarTopics.tsx`).
//
// Calm (E-70): while the topics are pulled the page shows its frame (`ScreenLoading`), never an empty page; a topic the
// reader's organization does not hold - an unknown ID, a mistyped address - is said in words with the way to the list
// of topics, and a failed read is said with its reason and "Reload" (`ReadState`), never as "no such topic"; a failed
// read while the topic is known from an earlier read is said above the view, whose topic stays (`StaleFailure`). Each
// topic is a visit of its own: going
// from one topic to another reads the topics again. A reader who cannot open the organization's sealed events has no
// topic (invariant 16) and is told that the organization has no such topic.
import { useRef } from 'react';
import { Link, Outlet, useLocation, useParams } from 'react-router-dom';
import { featureCheck } from '../../../core/work/features';
import { Page } from '../../calm/Page';
import { ReadState, StaleFailure } from '../../calm/ReadState';
import { useStore } from '../../hooks/useStore';
import { useI18n } from '../../i18n';
import { ScreenLoading } from '../../lazy/screen';
import { useAppEnv } from '../../shell/context';
import { currentView, servedViews, topicPath, topicViews, type TopicView } from '../../work/topicViews';
import { SCROLL_CUE, TONES, useScrollCue } from '../task/Tabs';
import type { TopicViewContext } from './context';
import { readView, usePrefixes, useTopicList } from './hooks';
import '../../../core/i18n/lazy/worknav';

const VIEWS = topicViews();

/** The views of a topic the hub serves (every view whose feature is on). */
export function useServedViews(views: readonly TopicView[] = VIEWS): readonly TopicView[] {
  const { app } = useAppEnv();
  const config = useStore((state) => state.config.config, app.store);
  return servedViews(views, featureCheck(config));
}

/** The page bar of the views of a topic below `lg` (module comment). */
export function TopicViewsBar({
  context,
  views,
}: {
  readonly context: TopicViewContext;
  readonly views: readonly TopicView[];
}) {
  const { t } = useI18n();
  const { pathname } = useLocation();
  const bar = useRef<HTMLElement>(null);
  const more = useScrollCue(bar, pathname);
  const current = currentView(pathname, views);
  const look = TONES.light;
  return (
    <nav
      ref={bar}
      aria-label={t('worknav.views.label', { topic: context.name })}
      className={`${look.bar} bg-theme-surface px-4 lg:hidden ${SCROLL_CUE}`}
      data-more={more}
      data-testid="topic.views"
    >
      {views.map((view) => (
        <Link
          key={view.id}
          to={topicPath(context.org, context.topic, view.path)}
          aria-current={view === current ? 'page' : undefined}
          className={`${look.tab} ${view === current ? look.active : look.other}`}
          data-testid={`topic.views.${view.id}`}
        >
          {t(view.labelKey)}
        </Link>
      ))}
    </nav>
  );
}

export function TopicShell() {
  const { org, topic } = useParams() as { readonly org: string; readonly topic: string };
  // another topic is a visit of its own: the shell starts anew and reads the topics again (06-web.md section 12.2a)
  return <TopicPage key={`${org} ${topic}`} org={org} topic={topic} />;
}

function TopicPage({ org, topic }: { readonly org: string; readonly topic: string }) {
  const { t } = useI18n();
  const list = useTopicList(org, true, topic);
  const read = readView(list);
  const prefixes = usePrefixes(org);
  const views = useServedViews();
  const found = list.topics.find((item) => item.id === topic) ?? null;
  if (found !== null) {
    const context: TopicViewContext = { org, topic, name: found.name, prefix: prefixes.get(topic) ?? null };
    return (
      <div
        className="flex min-w-0 flex-col"
        data-testid="topic.shell"
        data-topic={topic}
        // the topics and their prefixes of this visit are read (06-web.md section 12.2a)
        data-read={list.status === 'ready'}
      >
        <TopicViewsBar context={context} views={views} />
        {/* a failed read of this visit: the topic of the earlier read stays, said as such */}
        {read.error !== null && (
          <div className="px-4 pt-4 md:px-6 lg:px-8">
            <StaleFailure
              read={read}
              failed="worknav.topics.stale"
              loading="worknav.topics.loading"
              testId="topic.shell.stale"
            />
          </div>
        )}
        <Outlet context={context} />
      </div>
    );
  }
  if (list.status === 'loading') return <ScreenLoading />;
  const back = (
    <Link
      className="inline-flex min-h-11 items-center self-start text-theme-accent-text underline"
      to={`/o/${encodeURIComponent(org)}/topics`}
      data-testid="topic.shell.back"
    >
      {t('worknav.topic.back')}
    </Link>
  );
  if (read.error !== null) {
    return (
      <Page testId="topic.shell.failed" data={{ 'data-code': read.error }}>
        <ReadState
          read={read}
          failed="worknav.topics.failed"
          loading="worknav.topics.loading"
          testId="topic.shell.failure"
        />
        {back}
      </Page>
    );
  }
  return (
    <Page testId="topic.shell.unknown">
      <p role="status">{t('worknav.topic.unknown')}</p>
      {back}
    </Page>
  );
}
