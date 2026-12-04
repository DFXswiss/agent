// Chat item `session.status` (06-web.md section 5.2): system rows – session errors (`session.status` events with the
// failure reason from the catalog; a local session that was not taken over, `local: not_adopted` in its `details`, with its own
// text and `details.cause`), the transitions `suspended`/`stopped`/`failed` and the close of the task. A valid
// `waiting` event (KOR-25) is the waiting card (`waiting/WaitingCard.tsx`); a `waiting` body the contract does not allow
// stays a neutral row that shows nothing of it. A `failed` event of the runner may say why in `details` (what the VM
// refused and at which field, the saved state the start restored): a sentence in the reader's language follows the
// reason, so the cause of a failed start is readable at the task and not only the closed code (`sandbox_failed`).
import { isRecord } from '../../core/registry';
import type { TimelineItem } from '../../core/chat/timeline';
import type { ChatItem, ChatItemProps } from '../registries/chat-items';
import { useI18n } from '../i18n';
import { EventTime } from '../task-tabs/chat/EventTime';
import { WaitingCard } from './waiting/WaitingCard';

const PLAIN = new Set(['suspended', 'stopped', 'closed']);
const STEPS = new Set(['create_session', 'credential']);
const TEXT_MAX = 256;

/** A text of the details (printable ASCII up to the contract's 256 characters), null otherwise. */
function text(value: unknown): string | null {
  return typeof value === 'string' && value !== '' && value.length <= TEXT_MAX && /^[ -~]+$/.test(value) ? value : null;
}

type Translate = (key: string, values?: Record<string, string>) => string;

/** Why a start failed, in the reader's language from the runner's `details` (what the VM refused, at which fields,
 * the saved state it restored); the runner's English `cause` only when the details name no guest error; else null.
 * The tab "Claude Code" draws it below its failure line too (`ui/claude-items/session.status.tsx`). */
export function failureCause(body: unknown, t: Translate): string | null {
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
  const state = isRecord(body) && typeof body.state === 'string' ? body.state : '';
  const reason = isRecord(body) && typeof body.reason === 'string' ? body.reason : null;
  // a local session the bridge on the person's computer did not take over (ADR-308): Claude Code may run on there
  const details = isRecord(body) && isRecord(body.details) ? body.details : null;
  const local = details?.local === 'not_adopted';
  const localCause = local && typeof details?.cause === 'string' ? details.cause : 'unknown';
  let line: string;
  if (state === 'failed' && local) line = t('task.chat.status.local_not_adopted', { cause: localCause });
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
