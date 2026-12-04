// Claude Code item `session.status` (06-web.md section 5.2): the platform's session rows in Claude Code's manner. A
// failed session is `●` and its reason in Claude Code's red (a local session that was not taken over with its own
// text, ADR-308), and the cause of a failed start the runner names (`failureCause` of the chat's row) a `⎿` line below
// it in red, as Claude Code writes the error of a call; suspended, ended, a closed task and every other state are dim
// `✻` lines, as Claude Code shows its own status lines; a `waiting` event is the waiting card (`parts/Waiting.tsx`).
// The detailed transcript (Ctrl+O) puts the time above it.
import { isRecord } from '../../core/registry';
import type { TimelineItem } from '../../core/chat/timeline';
import type { ChatItem, ChatItemProps } from '../registries/chat-items';
import { failureCause } from '../chat-items/session.status';
import { useI18n } from '../i18n';
import { Branch, Bullet, ClaudeLine, Meta } from '../task-tabs/terminal/look';
import { CLAUDE } from '../task-tabs/terminal/theme';
import { ClaudeWaiting } from './parts/Waiting';

const PLAIN = new Set(['suspended', 'stopped', 'closed']);

function Status({ item }: ChatItemProps) {
  const timeline = item as TimelineItem;
  const { at, body, source, waiting } = timeline;
  const { t, error } = useI18n();
  if (waiting !== undefined) return <ClaudeWaiting item={timeline} card={waiting} />;
  const state = isRecord(body) && typeof body.state === 'string' ? body.state : '';
  const reason = isRecord(body) && typeof body.reason === 'string' ? body.reason : null;
  const details = isRecord(body) && isRecord(body.details) ? body.details : null;
  const local = details?.local === 'not_adopted';
  const cause = local && typeof details?.cause === 'string' ? details.cause : 'unknown';
  const meta = <Meta at={at} who={null} />;
  if (state === 'failed') {
    // the cause of a failed start; a local session that was not taken over names its own in the line above
    const started = local ? null : failureCause(body, t);
    return (
      <div data-testid="chat.status" data-state={state} data-source={source}>
        {meta}
        <Bullet color={CLAUDE.error}>
          <span style={{ color: CLAUDE.error }}>
            {local
              ? t('task.chat.status.local_not_adopted', { cause })
              : t('task.chat.status.failed', { reason: error(reason ?? 'unavailable').title })}
          </span>
        </Bullet>
        {started !== null && (
          <Branch color={CLAUDE.error} testId="chat.status.cause">
            {started}
          </Branch>
        )}
      </div>
    );
  }
  return (
    <div data-testid="chat.status" data-state={state} data-source={source}>
      {meta}
      <ClaudeLine dim>
        <span aria-hidden="true">{'✻ '}</span>
        {PLAIN.has(state) ? t(`task.chat.status.${state}`) : t('task.chat.status.other', { state })}
      </ClaudeLine>
    </div>
  );
}

export const claudeItem: ChatItem = { kind: 'session.status', Component: Status };
