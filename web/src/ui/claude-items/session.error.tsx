// Claude Code item `session.error` (ADR-064 section 5): an error the guest reported for the session, with the text of
// its code from the closed list (`chat-items/session.error.tsx` `GUEST_ERROR_CODES`; an unknown code is shown as
// such, never as free text), drawn as Claude Code draws an API error: `●` and the text in its warning colour.
import { isRecord } from '../../core/registry';
import type { TimelineItem } from '../../core/chat/timeline';
import type { ChatItem, ChatItemProps } from '../registries/chat-items';
import { GUEST_ERROR_CODES } from '../chat-items/session.error';
import { useI18n } from '../i18n';
import { Bullet, Meta } from '../task-tabs/terminal/look';
import { CLAUDE } from '../task-tabs/terminal/theme';
import '../../core/i18n/lazy/guest-error';

const CODE_RE = /^[a-z][a-z0-9_]{0,63}$/;

function GuestError({ item }: ChatItemProps) {
  const { at, body, source } = item as TimelineItem;
  const { t } = useI18n();
  const raw = isRecord(body) && typeof body.code === 'string' && CODE_RE.test(body.code) ? body.code : 'unknown';
  const text = GUEST_ERROR_CODES.has(raw) ? t(`guest-error.${raw}`) : t('guest-error.unknown', { code: raw });
  return (
    <div data-testid="chat.guest-error" data-code={raw} data-source={source}>
      <Meta at={at} who={null} />
      <Bullet color={CLAUDE.warning}>
        <span style={{ color: CLAUDE.warning }}>{`${t('guest-error.prefix')} ${text}`}</span>
      </Bullet>
    </div>
  );
}

export const claudeItem: ChatItem = { kind: 'session.error', Component: GuestError };
