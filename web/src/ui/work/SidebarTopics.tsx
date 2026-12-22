// The topics in the sidebar from `lg` (ADR-906 section 10, "Sidebar"; work package WM-18): in the navigation tree of
// ADR-642, below the workgroups of the active organization, the first `SIDEBAR_TOPICS` topics by name, and below the
// open topic its views (`ui/work/topicViews.tsx`) as a further level; "All topics" leads to the one place of the list
// (`/o/:org/topics`). The open topic stays in the list also when it is not among the first ones. The top level of the
// tree does not change. Loaded on first use only while the hub has work management on (`shell/Nav.tsx`), so the first
// load of the app carries none of it.
//
// The rows are those of the workgroups above (32 px, indented in line with the labels of the entries); the view of the
// address is the current page (`aria-current="page"`), the open topic the current item of its list
// (`aria-current="true"`). A topic's name is sealed and opened by the reader's client; a reader who cannot open the
// organization's sealed events has no topic (invariant 16) and sees only "All topics".
import { useId } from 'react';
import { Link, matchPath, useLocation } from 'react-router-dom';
import { orgScope } from '../../core/work/names';
import { useStore } from '../hooks/useStore';
import { useI18n } from '../i18n';
import { useAppEnv } from '../shell/context';
import { useServedViews } from '../screens/topics/TopicShell';
import { usePrefixes, useTopicList } from '../screens/topics/hooks';
import { currentView, topicPath } from './topicViews';
import '../../core/i18n/lazy/worknav';

/** The topics the sidebar lists before "All topics" (calm pages C3: a bounded beginning, the list one step away). */
export const SIDEBAR_TOPICS = 8;

const ROW =
  'flex min-h-8 min-w-0 items-center gap-2 rounded pr-4 font-medium text-theme-text-muted hover:text-theme-text ' +
  'aria-[current=page]:bg-theme-accent-surface aria-[current=page]:text-theme-accent-text';

export default function SidebarTopics({ org }: { readonly org: string }) {
  const { t } = useI18n();
  const { app } = useAppEnv();
  const ids = useId();
  const { pathname } = useLocation();
  const list = useTopicList(org);
  const scope = useStore(orgScope(org), app.store);
  const prefixes = usePrefixes(org);
  const views = useServedViews();
  const open = matchPath('/o/:org/topics/:topic/*', pathname)?.params.topic ?? null;
  const first = list.topics.slice(0, SIDEBAR_TOPICS);
  const openTopic = list.topics.find((topic) => topic.id === open);
  const shown = openTopic !== undefined && !first.includes(openTopic) ? [...first, openTopic] : first;
  const view = currentView(pathname, views);
  // a reader without the organization's scope has no topic and no page of them (invariant 16): no section
  if (scope === 'none') return null;
  return (
    <section aria-labelledby={`${ids}-heading`} className="flex flex-col" data-testid="shell.sidebar.topics">
      <h2 id={`${ids}-heading`} className="px-4 pb-2 pt-4 text-xs font-normal text-theme-text-muted">
        {t('worknav.sidebar.topics')}
      </h2>
      <ul>
        {shown.map((topic) => {
          const isOpen = topic.id === openTopic?.id;
          const prefix = prefixes.get(topic.id);
          return (
            <li key={topic.id}>
              <Link
                className={`${ROW} pl-12 aria-[current=true]:text-theme-text`}
                to={topicPath(org, topic.id)}
                aria-current={isOpen ? 'true' : undefined}
                data-testid="shell.sidebar.topic"
                data-topic={topic.id}
              >
                <span className="min-w-0 truncate">{topic.name}</span>
                {prefix !== undefined && (
                  <span className="ml-auto shrink-0 font-mono text-[11px] text-theme-text-subtle">{prefix}</span>
                )}
              </Link>
              {isOpen && views.length > 0 && (
                <ul aria-label={t('worknav.views.label', { topic: topic.name })} data-testid="shell.sidebar.views">
                  {views.map((item) => (
                    <li key={item.id}>
                      <Link
                        className={`${ROW} pl-16`}
                        to={topicPath(org, topic.id, item.path)}
                        aria-current={item === view ? 'page' : undefined}
                        data-testid={`shell.sidebar.view.${item.id}`}
                      >
                        {t(item.labelKey)}
                      </Link>
                    </li>
                  ))}
                </ul>
              )}
            </li>
          );
        })}
        <li>
          <Link
            className={`${ROW} pl-12`}
            to={`/o/${encodeURIComponent(org)}/topics`}
            aria-current={pathname === `/o/${encodeURIComponent(org)}/topics` ? 'page' : undefined}
            data-testid="shell.sidebar.topics.all"
          >
            {t('worknav.sidebar.all')}
          </Link>
        </li>
      </ul>
    </section>
  );
}
