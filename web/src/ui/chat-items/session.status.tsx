// Chat item `session.status` (06-web.md section 5.2): system rows – session errors (`session.status` events with the
// failure reason from the catalog; a local session that was not taken over, `local: not_adopted` in its `details`, with its own
// text and `details.cause`), the transitions `suspended`/`stopped`/`failed` and the close of the task. A valid
// `waiting` event (KOR-25) is the waiting card (`waiting/WaitingCard.tsx`); a `waiting` body the contract does not allow
// stays a neutral row that shows nothing of it. A `skills` event (ADR-433 section 5) names the organization's skill
// source of this start and the commit it was pinned to, or the error that stopped the start.
import { isRecord } from '../../core/registry';
import type { TimelineItem } from '../../core/chat/timeline';
import type { ChatItem, ChatItemProps } from '../registries/chat-items';
import { useI18n } from '../i18n';
import { EventTime } from '../task-tabs/chat/EventTime';
import { WaitingCard } from './waiting/WaitingCard';

const PLAIN = new Set(['suspended', 'stopped', 'closed']);

type Translate = (key: string, params?: Record<string, string | number>) => string;

/** The line of a `skills` status: the source with the pinned commit and the number of skills, or the error. */
export function skillsText(body: Record<string, unknown>, t: Translate): string {
  const text = (name: string): string => (typeof body[name] === 'string' ? (body[name] as string) : '');
  const source = { repo: text('repo'), ref: text('ref') };
  if (body.outcome === 'loaded') {
    const count = Array.isArray(body.skills) ? body.skills.length : 0;
    return t('task.chat.status.skills.loaded', { ...source, sha: text('sha').slice(0, 12), count });
  }
  return t('task.chat.status.skills.failed', { ...source, error: text('error') });
}

function Status({ item }: ChatItemProps) {
  const { at, body, source, waiting } = item as TimelineItem;
  const { t, error } = useI18n();
  if (waiting !== undefined) return <WaitingCard item={item as TimelineItem} card={waiting} />;
  const state = isRecord(body) && typeof body.state === 'string' ? body.state : '';
  const reason = isRecord(body) && typeof body.reason === 'string' ? body.reason : null;
  // a local session the bridge on the person's computer did not take over (ADR-308): Claude Code may run on there
  const details = isRecord(body) && isRecord(body.details) ? body.details : null;
  const local = details?.local === 'not_adopted';
  const cause = local && typeof details?.cause === 'string' ? details.cause : 'unknown';
  let text: string;
  if (state === 'skills' && isRecord(body)) text = skillsText(body, t);
  else if (state === 'failed' && local) text = t('task.chat.status.local_not_adopted', { cause });
  else if (state === 'failed') text = t('task.chat.status.failed', { reason: error(reason ?? 'unavailable').title });
  else if (PLAIN.has(state)) text = t(`task.chat.status.${state}`);
  else text = t('task.chat.status.other', { state });
  return (
    <p
      className={`text-center text-xs ${state === 'failed' ? 'text-red-800' : 'text-gray-600'}`}
      data-testid="chat.status"
      data-state={state}
      data-source={source}
    >
      {text} <EventTime at={at} />
    </p>
  );
}

export const chatItem: ChatItem = { kind: 'session.status', Component: Status };
