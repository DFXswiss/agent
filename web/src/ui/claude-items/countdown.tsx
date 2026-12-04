// Claude Code item `countdown` (06-web.md sections 4.4 and 5.2; reference Claude Code 2.1.330): the start of a main
// session, drawn as Claude Code's own header when it starts – its logo in the accent colour, "Claude Code v2.1.330"
// (the version the session runs), the model and its access ("Opus 5.5 · Claude subscription") and the working
// directory (a local session's lies on its starter's computer and is not named). The start of the current main
// session runs below the conversation (`TerminalStart`); an earlier one that did not start says so in a red `⎿` line.
import type { ReactNode } from 'react';
import type { TimelineItem } from '../../core/chat/timeline';
import { modelName } from '../../core/chat/claude';
import { countdown } from '../../core/tasks/countdown';
import type { ChatItem, ChatItemProps } from '../registries/chat-items';
import { useNow } from '../countdown/useNow';
import { useStore } from '../hooks/useStore';
import { useI18n } from '../i18n';
import { useAppEnv } from '../shell/context';
import { Branch } from '../task-tabs/terminal/look';
import { CLAUDE } from '../task-tabs/terminal/theme';
import '../../core/i18n/lazy/claude';
import '../../core/i18n/lazy/countdown';

/** The access kinds the header names (`claude.header.access.*`). A session's `subscription` is the owner's own one or
 *  one of the organization's (the row does not tell them apart), so the header says "Claude subscription" as Claude
 *  Code does, not the "own subscription" of a model switch (`notifications.access.*`). */
const ACCESS = new Set(['subscription', 'api_key', 'platform']);
/** The black of the logo's eyes. */
const EYES = { background: '#000000' };

/** One row of the header: a part of the logo (eleven columns) and the text beside it. */
function Row({
  logo,
  children,
  testId,
}: {
  readonly logo: ReactNode;
  readonly children: ReactNode;
  readonly testId: string;
}) {
  return (
    <div className="flex" data-testid={testId}>
      <span aria-hidden="true" className="w-[11ch] shrink-0 whitespace-pre" style={{ color: CLAUDE.claude }}>
        {logo}
      </span>
      <div className="min-w-0 flex-1 whitespace-pre-wrap [overflow-wrap:anywhere]">{children}</div>
    </div>
  );
}

function Countdown({ item }: ChatItemProps) {
  const { sessionId, body } = item as TimelineItem;
  const taskId = (body as { readonly task: string }).task;
  const { app } = useAppEnv();
  const { t, error } = useI18n();
  const now = useNow(false);
  const session = useStore((state) => state.tasks.sessions[sessionId!] ?? null, app.store);
  const task = useStore((state) => state.tasks.tasks[taskId] ?? null, app.store);
  if (task === null || session === null) return null;
  const { row } = session;
  const model = [
    row.model_id == null ? null : modelName(row.model_id),
    row.model_access != null && ACCESS.has(row.model_access) ? t(`claude.header.access.${row.model_access}`) : null,
  ]
    .filter((part): part is string => part !== null)
    .join(' · ');
  const view =
    task.main_session_id === sessionId ? null : countdown({ task, session, launch: null, hubOffsetMs: null, now });
  return (
    <div data-testid="claude.header" data-session={sessionId}>
      <Row
        testId="claude.header.name"
        logo={
          <>
            {' ▐'}
            <span style={EYES}>▛███▛█</span>
          </>
        }
      >
        <b>{t('claude.header.name')}</b>
        {row.agent_version == null ? null : (
          <>
            {' '}
            <span style={{ color: CLAUDE.inactive }}>{t('claude.header.version', { version: row.agent_version })}</span>
          </>
        )}
      </Row>
      <Row
        testId="claude.header.model"
        logo={
          <>
            {'▝▜'}
            <span style={EYES}>█████</span>
            {'█▀'}
          </>
        }
      >
        <span style={{ color: CLAUDE.inactive }}>{model}</span>
      </Row>
      <Row testId="claude.header.directory" logo={' ▝▝   ▝▝ '}>
        <span style={{ color: CLAUDE.inactive }}>{`/srv/sessions/${row.session_id}/work`}</span>
      </Row>
      {view?.phase === 'failed' && (
        <Branch color={CLAUDE.error} testId="chat.countdown.summary">
          {t('task.chat.countdown.failed', { reason: error(view.reason ?? 'unavailable').title })}
        </Branch>
      )}
    </div>
  );
}

export const claudeItem: ChatItem = { kind: 'countdown', Component: Countdown };
