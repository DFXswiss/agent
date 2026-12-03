// Chat item `session.status` (06-web.md section 5.2): system rows – session errors (`session.status` events with the
// failure reason from the catalog; a local session that was not taken over, `local: not_adopted` in its `details`, with its own
// text and `details.cause`), the transitions `suspended`/`stopped`/`failed` and the close of the task. A valid
// `waiting` event (KOR-25) is the waiting card (`waiting/WaitingCard.tsx`); a `waiting` body the contract does not allow
// stays a neutral row that shows nothing of it. A `failed` event of the runner may say why in `details` (what the VM
// refused and at which field, the saved state the start restored): a sentence in the reader's language follows the
// reason, so the cause of a failed start is readable at the task and not only the closed code (`sandbox_failed`). A
// `skills` event (ADR-433 section 5) names the organization's skill source of this start and the commit it was pinned
// to, or the error that stopped the start.
import { isRecord } from '../../core/registry';
import type { TimelineItem } from '../../core/chat/timeline';
import type { ChatItem, ChatItemProps } from '../registries/chat-items';
import { useI18n } from '../i18n';
import { EventTime } from '../task-tabs/chat/EventTime';
import { WaitingCard } from './waiting/WaitingCard';

const PLAIN = new Set(['suspended', 'stopped', 'closed']);
const STEPS = new Set(['create_session', 'credential']);
const TEXT_MAX = 256;

type Translate = (key: string, values?: Record<string, string | number>) => string;

/** The line of a `skills` status: the source with the pinned commit and the number of skills, or the error. */
export function skillsText(body: Record<string, unknown>, t: Translate): string {
  const value = (name: string): string => (typeof body[name] === 'string' ? (body[name] as string) : '');
  const source = { repo: value('repo'), ref: value('ref') };
  if (body.outcome === 'loaded') {
    const count = Array.isArray(body.skills) ? body.skills.length : 0;
    return t('task.chat.status.skills.loaded', { ...source, sha: value('sha').slice(0, 12), count });
  }
  // a setting this device cannot read names no source (`repo` null, `settings_unreadable`)
  if (!source.repo) return t('task.chat.status.skills.unreadable', { error: value('error') });
  return t('task.chat.status.skills.failed', { ...source, error: value('error') });
}

/** A text of the details (printable ASCII up to the contract's 256 characters), null otherwise. */
function text(value: unknown): string | null {
  return typeof value === 'string' && value !== '' && value.length <= TEXT_MAX && /^[ -~]+$/.test(value) ? value : null;
}

/** Why a start failed, in the reader's language from the runner's `details` (what the VM refused, at which fields,
 * the saved state it restored); the runner's English `cause` only when the details name no guest error; else null. */
function failureCause(body: unknown, t: Translate): string | null {
  if (!isRecord(body) || !isRecord(body.details)) return null;
  const details = body.details;
  const code = text(details.guest_error);
  if (code === null) return text(details.cause);
  const step = text(details.step);
  const values = {
    step: t(`task.chat.status.cause.step.${step !== null && STEPS.has(step) ? step : 'other'}`),
    code: typeof details.guest_status === 'number' ? `HTTP ${details.guest_status} ${code}` : code,
  };
  const fields = text(details.fields);
  let found =
    fields === null ? t('task.chat.status.cause', values) : t('task.chat.status.cause.fields', { ...values, fields });
  const restored = text(details.restored_from);
  if (restored !== null) found += ` ${t('task.chat.status.cause.restored', { object: restored })}`;
  return found;
}

function Status({ item }: ChatItemProps) {
  const { at, body, source, waiting } = item as TimelineItem;
  const { t, error } = useI18n();
  if (waiting !== undefined) return <WaitingCard item={item as TimelineItem} card={waiting} />;
  const fields = isRecord(body) ? body : {};
  const state = typeof fields.state === 'string' ? fields.state : '';
  const reason = typeof fields.reason === 'string' ? fields.reason : null;
  // a local session the bridge on the person's computer did not take over (ADR-308): Claude Code may run on there
  const details = isRecord(body) && isRecord(body.details) ? body.details : null;
  const local = details?.local === 'not_adopted';
  const localCause = local && typeof details?.cause === 'string' ? details.cause : 'unknown';
  let line: string;
  if (state === 'skills') line = skillsText(fields, t);
  else if (state === 'failed' && local) line = t('task.chat.status.local_not_adopted', { cause: localCause });
  else if (state === 'failed') line = t('task.chat.status.failed', { reason: error(reason ?? 'unavailable').title });
  else if (PLAIN.has(state)) line = t(`task.chat.status.${state}`);
  else line = t('task.chat.status.other', { state });
  // the cause of a failed start; a local session that was not taken over names its own in the line above
  const cause = state === 'failed' && !local ? failureCause(body, t) : null;
  return (
    <p
      className={`text-center text-xs ${state === 'failed' ? 'text-red-800' : 'text-gray-600'}`}
      data-testid="chat.status"
      data-state={state}
      data-source={source}
    >
      {line}
      {cause !== null && (
        <span className="block" data-testid="chat.status.cause">
          {cause}
        </span>
      )}{' '}
      <EventTime at={at} />
    </p>
  );
}

export const chatItem: ChatItem = { kind: 'session.status', Component: Status };
