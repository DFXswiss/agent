// The waiting card (KOR-25, ADR-066; `chat-items/waiting/WaitingCard.tsx`) in the tab "Claude Code": a held operation
// that waits for a person is the platform's own; it is drawn as Claude Code draws a notification that needs attention –
// `●` in its warning colour with the title, the `⎿` lines of what waits and until when, and for the addressee the same
// controls as the chat's card (connect GitHub or the one next step). Once it is done or expired it is a dim `✻` line.
import '../../../core/i18n/lazy/github';
import type { WaitingCard as Card } from '../../../core/github/waiting';
import type { TimelineItem } from '../../../core/chat/timeline';
import type { TaskRow } from '../../../core/store/slices/tasks';
import { useI18n } from '../../i18n';
import { GithubConnect } from '../../settings/sections/github/Connect';
import { AccessStep, useWaiting, useWaitingTask } from '../../chat-items/waiting/WaitingCard';
import { useTypeLabel } from '../../chat-items/operation/Card';
import { Branch, Bullet, CLAUDE_LINES, ClaudeLine } from '../../task-tabs/terminal/look';
import { CLAUDE } from '../../task-tabs/terminal/theme';

function Open({ card, task }: { readonly card: Card; readonly task: TaskRow }) {
  const { t } = useI18n();
  const typeLabel = useTypeLabel();
  const { status, access, kind, isOwner, ownerName, stale, now } = useWaiting(card, task);
  if (status !== 'open')
    return (
      <div role="status" data-testid="waiting.card" data-reason={card.reason} data-status={status}>
        <ClaudeLine dim>
          <span aria-hidden="true">{'✻ '}</span>
          {t(`github.waiting.${status}.${kind}`)}
        </ClaudeLine>
      </div>
    );
  return (
    <section
      aria-label={t('github.waiting.label')}
      data-testid="waiting.card"
      data-reason={card.reason}
      data-status={status}
      data-owner={isOwner}
    >
      <Bullet color={CLAUDE.warning}>
        <b data-testid="waiting.title">{t(`github.waiting.${kind}.title`)}</b>
      </Bullet>
      <Branch testId={isOwner ? undefined : 'waiting.other'}>
        {isOwner ? t(`github.waiting.${kind}.body`) : t(`github.waiting.other.${kind}`, { owner: ownerName })}
      </Branch>
      <Branch first={false} color={CLAUDE.inactive}>
        {`${t('github.waiting.operation')}: `}
        <span data-testid="waiting.operation" data-type={card.operationType}>
          {typeLabel(card.operationType)}
        </span>
        {card.repo !== null && (
          <>
            {` · ${t('github.waiting.repo')}: `}
            <span data-testid="waiting.repo">{card.repo}</span>
          </>
        )}
      </Branch>
      <Branch first={false} color={CLAUDE.inactive} testId="waiting.until">
        {card.operations.length > 1 && `${t('github.waiting.count', { count: card.operations.length })} `}
        {t('github.waiting.until', { minutes: Math.max(1, Math.ceil((card.until - now) / 60_000)) })}
      </Branch>
      {isOwner && (
        <div className={`flex flex-col gap-2 pl-[5ch] pt-2 ${CLAUDE_LINES}`}>
          {access && card.next !== null && <AccessStep step={card.next} releaseWg={task.wg_id} />}
          {!access && stale && <p data-testid="waiting.reconnect">{t('github.waiting.connection.reconnect')}</p>}
          {!access && <GithubConnect releaseWg={task.wg_id} />}
        </div>
      )}
    </section>
  );
}

export function ClaudeWaiting({ item, card }: { readonly item: TimelineItem; readonly card: Card }) {
  const task = useWaitingTask(item);
  return task === undefined ? null : <Open card={card} task={task} />;
}
