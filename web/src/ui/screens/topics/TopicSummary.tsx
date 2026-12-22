// The summary of a topic (ADR-906 section 10; work package WM-18): the index of the topic shell, route
// `/o/:org/topics/:topic`, the first view of the topic in the sidebar and the page bar. It names the topic and its key
// prefix and leads to the one place of the topic's tasks - the task overview with the topic's filter (`?topic=`), whose
// list, table and board stay the one view of tasks (E-61). "Create" in the header captures a task into this topic
// (`capturePreset` of `core/work/capture.ts`). The views later packages add (board, backlog, timeline, reports, settings) stand beside
// this one in the sidebar and the page bar; this page repeats none of them.
import { Link } from 'react-router-dom';
import { Page, PageHead } from '../../calm/Page';
import { useI18n } from '../../i18n';
import { useTopicView } from './context';
import '../../../core/i18n/lazy/worknav';

export function TopicSummary() {
  const { t } = useI18n();
  const { org, topic, name, prefix } = useTopicView();
  return (
    <Page head={<PageHead title={name} testId="topic.summary.head" />} testId="topic.summary">
      <dl
        className="grid min-w-0 grid-cols-[auto_minmax(0,1fr)] gap-x-4 gap-y-2 text-sm"
        data-testid="topic.summary.facts"
      >
        <dt className="text-theme-text-muted">{t('worknav.topic.prefix')}</dt>
        <dd className="font-semibold tabular-nums" data-testid="topic.summary.prefix" data-set={prefix !== null}>
          {prefix ?? t('worknav.topic.no-prefix')}
        </dd>
      </dl>
      <Link
        className="inline-flex min-h-11 items-center self-start text-theme-accent-text underline"
        to={`/o/${encodeURIComponent(org)}/tasks?topic=${encodeURIComponent(topic)}`}
        data-testid="topic.summary.tasks"
      >
        {t('worknav.topic.tasks')}
      </Link>
    </Page>
  );
}
