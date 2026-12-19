// Claude Code item `mac.state` (17-dedicated-mac.md section 8, ADR-325): the dedicated Mac of a session, in the form
// Claude Code gives a tool call – `● Title(purpose)`, the bullet green while the Mac is assigned and dim otherwise –
// with `⎿` lines: the box with its model and chip, until when it is reserved, its runtime and that it is erased. A body
// that does not follow the contract is a dim line with the code. The detailed transcript (Ctrl+O) puts the time above
// it.
import { logTime } from '../../core/calm/time';
import type { TimelineItem } from '../../core/chat/timeline';
import { formatRuntime } from '../../core/chat/workvm';
import { localTimeZone } from '../../core/i18n';
import { parseTime } from '../../core/encoding/time';
import { macTitleKey, parseMacState } from '../../core/mac/state';
import type { ChatItem, ChatItemProps } from '../registries/chat-items';
import { useNow } from '../countdown/useNow';
import { useI18n } from '../i18n';
import { Branch, Bullet, Meta } from '../task-tabs/terminal/look';
import { CLAUDE } from '../task-tabs/terminal/theme';
import { ClaudeInvalid } from './workvm.run';
import '../../core/i18n/lazy/mac';

function State({ item }: ChatItemProps) {
  const { at, body } = item as TimelineItem;
  const { t, locale } = useI18n();
  const now = useNow(false);
  const mac = parseMacState(body);
  if (mac === null) return <ClaudeInvalid />;
  const reason = mac.reason === null ? '' : t(`mac.reason.${mac.reason}`);
  const released = mac.state === 'released' && mac.box !== null;
  const lines = [
    ...(mac.box === null ? [] : [t('mac.box', { box: mac.box, model: mac.model ?? '', chip: mac.chip ?? '' })]),
    ...(mac.state === 'assigned' && mac.until !== null
      ? [`${t('mac.until')} ${logTime(parseTime(mac.until), { locale, timeZone: localTimeZone(), now })}`]
      : []),
    ...(released ? [t('mac.runtime', { runtime: formatRuntime(mac.runtime_ms) }), t('mac.erase')] : []),
  ];
  return (
    <div data-testid="chat.mac.state" data-state={mac.state} data-mac={mac.mac_id}>
      <Meta at={at} who={null} />
      <Bullet color={mac.state === 'assigned' ? CLAUDE.success : CLAUDE.inactive}>
        <b data-testid="chat.mac.state.title">
          {t(`mac.${macTitleKey(mac)}`, { reason, position: mac.position ?? 0 })}
        </b>
        <span data-testid="chat.mac.state.purpose">{`(${mac.purpose})`}</span>
      </Bullet>
      {lines.map((line, index) => (
        <Branch key={line} first={index === 0} color={CLAUDE.inactive}>
          {line}
        </Branch>
      ))}
    </div>
  );
}

export const claudeItem: ChatItem = { kind: 'mac.state', Component: State };
